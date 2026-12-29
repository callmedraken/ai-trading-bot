"""Bot 2 Path A (`E1c_All24`) daily 15:50 ET orchestration runner.

Coordinates one daily decision cycle with strict Bot 1 PM isolation:
1. Checks durable kill switch and daily idempotency (never runs twice/day).
2. Advances multi-day trading_days_held for open Bot 2 slots.
3. Reconciles Robinhood open orders via ``SharedOrderOwnershipRegistry``
   (recognizes verified peer Bot 1 PM orders; fails closed on unknown orders).
4. Evaluates ``evaluate_path_a_decision(...)`` (exits first, entries second).
5. Before any live sell, verifies Robinhood holds ``>= bot2_shares`` so Bot 2
   can never oversell or touch Bot 1 PM's pooled shares on overlapping ETFs.
6. Persists all lots & runs in WAL SQLite and emits ``[BOT 2]`` Discord alerts.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol

from trading_bot.domain._validation import normalize_utc
from trading_bot.intraday_bot.execution_engine import (
    BrokerOrderReceipt,
    BrokerReconciliationOutcome,
    ExecutionMode,
)
from trading_bot.intraday_bot.path_a_strategy import (
    PathAConfig,
    PathADecisionPlan,
    PathAExitReason,
    PathAOpenPosition,
    PathASymbolSnapshot,
    evaluate_path_a_decision,
)
from trading_bot.intraday_bot.session_runner import IntradayAlertSinkProtocol
from trading_bot.intraday_bot.state_store import IntradayStateStore
from trading_bot.portfolio_manager.bot_isolation import (
    BotId,
    SharedOrderOwnershipRegistry,
)

_ZERO = Decimal("0")


class PathARunnerError(RuntimeError):
    """Fail-closed execution or isolation error in Bot 2 Path A daily runner."""


class PathABrokerAdapterProtocol(Protocol):
    """Broker boundary required by ``PathADailyRunner`` when ``LIVE_ARMED``."""

    def fetch_broker_share_quantities(self) -> Mapping[str, Decimal]: ...

    def list_open_broker_order_ids(self) -> frozenset[str]: ...

    def submit_buy_limit(
        self,
        *,
        ref_id: str,
        symbol: str,
        quantity: Decimal,
        limit_price: Decimal,
        now_utc: datetime,
    ) -> BrokerOrderReceipt: ...

    def submit_sell_exit(
        self,
        *,
        ref_id: str,
        symbol: str,
        quantity: Decimal,
        reference_price: Decimal,
        aggressive: bool,
        now_utc: datetime,
    ) -> BrokerOrderReceipt: ...


@dataclass(frozen=True, slots=True)
class PathADailyRunReport:
    """Auditable outcome of one Path A 15:50 ET decision cycle."""

    session_date: date
    executed_at_utc: datetime
    execution_mode: ExecutionMode
    status: str  # COMPLETED | ALREADY_COMPLETED | HALTED_KILL_SWITCH | HALTED_RECON
    plan: PathADecisionPlan | None
    reconciliation: BrokerReconciliationOutcome | None
    exits_executed: int
    entries_executed: int
    realized_pnl_usd: Decimal
    open_positions_after: tuple[PathAOpenPosition, ...]
    notes: str = ""


class PathADailyRunner:
    """Executes Bot 2 Path A once per trading day at 15:50 ET."""

    def __init__(
        self,
        *,
        account_fingerprint: str,
        state_store: IntradayStateStore,
        order_registry: SharedOrderOwnershipRegistry,
        config: PathAConfig | None = None,
        mode: ExecutionMode = ExecutionMode.READ_ONLY_SHADOW,
        broker_adapter: PathABrokerAdapterProtocol | None = None,
        alert_sink: IntradayAlertSinkProtocol | None = None,
    ) -> None:
        if mode is ExecutionMode.LIVE_ARMED and broker_adapter is None:
            raise PathARunnerError("LIVE_ARMED_REQUIRES_BROKER_ADAPTER")
        self._account_fp = account_fingerprint
        self._store = state_store
        self._registry = order_registry
        self._config = config or PathAConfig()
        self._mode = mode
        self._broker = broker_adapter
        self._alerts = alert_sink

    @property
    def mode(self) -> ExecutionMode:
        return self._mode

    @property
    def config(self) -> PathAConfig:
        return self._config

    def _reconcile_live_orders(self) -> BrokerReconciliationOutcome:
        assert self._broker is not None
        open_ids = self._broker.list_open_broker_order_ids()
        peer_bot1 = self._registry.known_peer_bot_order_ids(
            account_fingerprint=self._account_fp,
            own_bot_id=BotId.INTRADAY_BOT2,
        )
        known_bot2 = self._registry.known_peer_bot_order_ids(
            account_fingerprint=self._account_fp,
            own_bot_id=BotId.PORTFOLIO_MANAGER_BOT1,
        )
        unknown = open_ids - known_bot2 - peer_bot1
        return BrokerReconciliationOutcome(
            passed=len(unknown) == 0,
            bot2_order_ids=open_ids & known_bot2,
            verified_peer_bot1_order_ids=open_ids & peer_bot1,
            unknown_order_ids=unknown,
        )

    def run_daily_cycle(
        self,
        *,
        session_date: date,
        now_utc: datetime,
        account_equity_usd: Decimal,
        snapshots_by_symbol: Mapping[str, PathASymbolSnapshot],
    ) -> PathADailyRunReport:
        """Run one deterministic 15:50 ET Path A cycle (shadow or live)."""
        ts_utc = normalize_utc(now_utc, "now_utc")
        shadow_only = self._mode is ExecutionMode.READ_ONLY_SHADOW

        latched, latch_reason = self._store.get_kill_switch_latched()
        if latched:
            return PathADailyRunReport(
                session_date=session_date,
                executed_at_utc=ts_utc,
                execution_mode=self._mode,
                status="HALTED_KILL_SWITCH",
                plan=None,
                reconciliation=None,
                exits_executed=0,
                entries_executed=0,
                realized_pnl_usd=_ZERO,
                open_positions_after=self._store.list_open_path_a_positions(
                    shadow_only=shadow_only
                ),
                notes=latch_reason,
            )

        if self._store.has_completed_path_a_run(
            session_date, execution_mode=self._mode
        ):
            return PathADailyRunReport(
                session_date=session_date,
                executed_at_utc=ts_utc,
                execution_mode=self._mode,
                status="ALREADY_COMPLETED",
                plan=None,
                reconciliation=None,
                exits_executed=0,
                entries_executed=0,
                realized_pnl_usd=_ZERO,
                open_positions_after=self._store.list_open_path_a_positions(
                    shadow_only=shadow_only
                ),
                notes="IDEMPOTENCY_SKIP_ALREADY_RUN",
            )

        recon: BrokerReconciliationOutcome | None = None
        broker_quantities: Mapping[str, Decimal] = {}
        if not shadow_only:
            assert self._broker is not None
            recon = self._reconcile_live_orders()
            if not recon.passed:
                reason = f"UNKNOWN_OPEN_BROKER_ORDERS:{sorted(recon.unknown_order_ids)}"
                self._store.set_kill_switch_latched(True, reason=reason, now_utc=ts_utc)
                self._notify(f"HALTED: {reason}", ts_utc, severity="CRITICAL")
                return PathADailyRunReport(
                    session_date=session_date,
                    executed_at_utc=ts_utc,
                    execution_mode=self._mode,
                    status="HALTED_RECONCILIATION",
                    plan=None,
                    reconciliation=recon,
                    exits_executed=0,
                    entries_executed=0,
                    realized_pnl_usd=_ZERO,
                    open_positions_after=self._store.list_open_path_a_positions(
                        shadow_only=False
                    ),
                    notes=reason,
                )
            broker_quantities = self._broker.fetch_broker_share_quantities()

        # Advance trading_days_held idempotently for lots carried from prior sessions
        self._store.advance_path_a_trading_day(session_date, shadow_only=shadow_only)
        open_positions = self._store.list_open_path_a_positions(shadow_only=shadow_only)

        plan = evaluate_path_a_decision(
            session_date=session_date,
            evaluated_at_utc=ts_utc,
            account_equity_usd=account_equity_usd,
            snapshots_by_symbol=snapshots_by_symbol,
            open_positions=open_positions,
            config=self._config,
        )

        # 1. Execute exits first (strict lot isolation against Bot 1 PM shares)
        def _fmt_shares(qty: Decimal) -> str:
            return (
                str(int(qty))
                if qty == qty.to_integral_value()
                else format(qty.normalize(), "f")
            )

        def _compute_slippage(
            *,
            side: str,
            reference_price: Decimal,
            fill_price: Decimal,
            shares: Decimal,
        ) -> tuple[Decimal, Decimal]:
            """Signed execution slippage: positive = cost, negative = improvement."""
            if reference_price <= _ZERO:
                return _ZERO, _ZERO
            if side == "BUY":
                diff = fill_price - reference_price
            else:
                diff = reference_price - fill_price
            bps = (diff / reference_price) * Decimal("10000")
            usd = diff * shares
            return bps, usd

        exits_done = 0
        realized_pnl = _ZERO
        trade_summaries: list[str] = []
        pos_by_id = {p.position_id: p for p in open_positions}
        for ex in plan.exit_intents:
            pos = pos_by_id[ex.position_id]
            broker_oid: str | None = None
            fill_px = ex.reference_price
            fill_qty = Decimal(ex.shares)
            if not shadow_only:
                assert self._broker is not None
                held_at_broker = broker_quantities.get(ex.symbol, _ZERO)
                if held_at_broker < Decimal(ex.shares):
                    reason = (
                        f"BOT2_LOT_SHORTFALL:{ex.symbol}:"
                        f"broker={held_at_broker}<bot2={ex.shares}"
                    )
                    self._store.set_kill_switch_latched(
                        True, reason=reason, now_utc=ts_utc
                    )
                    self._notify(f"HALTED: {reason}", ts_utc, severity="CRITICAL")
                    raise PathARunnerError(reason)
                receipt = self._broker.submit_sell_exit(
                    ref_id=ex.intent_id,
                    symbol=ex.symbol,
                    quantity=Decimal(ex.shares),
                    reference_price=ex.limit_price,
                    aggressive=False,
                    now_utc=ts_utc,
                )
                self._registry.register_order(
                    account_fingerprint=self._account_fp,
                    broker_order_id=receipt.broker_order_id,
                    ref_id=receipt.ref_id,
                    bot_id=BotId.INTRADAY_BOT2,
                    symbol=ex.symbol,
                    side="SELL",
                    recorded_at=receipt.recorded_at_utc,
                )
                broker_oid = receipt.broker_order_id
                fill_px = receipt.average_fill_price
                fill_qty = receipt.filled_quantity

            pnl = (fill_px - pos.entry_price) * fill_qty
            self._store.close_path_a_position(
                position_id=ex.position_id,
                exit_session_date=session_date,
                exit_price=fill_px,
                exit_reason=ex.reason.value,
                exit_broker_order_id=broker_oid,
                realized_pnl_usd=pnl,
            )
            realized_pnl += pnl
            exits_done += 1
            slip_bps, slip_usd = _compute_slippage(
                side="SELL",
                reference_price=ex.reference_price,
                fill_price=fill_px,
                shares=fill_qty,
            )
            self._store.record_path_a_execution_fill(
                recorded_at_utc=ts_utc,
                session_date=session_date,
                execution_mode=self._mode,
                symbol=ex.symbol,
                side="SELL",
                shares=fill_qty,
                reference_price=ex.reference_price,
                fill_price=fill_px,
                slippage_bps=slip_bps,
                slippage_usd=slip_usd,
                broker_order_id=broker_oid,
            )
            trade_summaries.append(
                f"SELL {_fmt_shares(fill_qty)} {ex.symbol} "
                f"@ ${fill_px:.2f} (${pnl:+.2f}, {slip_bps:+.1f} bps)"
            )

        # 2. Execute entries second (guarded by live available cash when armed)
        available_cash: Decimal | None = None
        if (
            not shadow_only
            and plan.entry_intents
            and hasattr(self._broker, "fetch_available_cash_usd")
        ):
            try:
                available_cash = self._broker.fetch_available_cash_usd()  # type: ignore[union-attr]
            except Exception:
                available_cash = None

        entries_done = 0
        for ent in plan.entry_intents:
            broker_oid = None
            fill_px = ent.reference_price
            fill_shares = ent.shares
            est_notional = ent.shares * ent.limit_price
            if (
                not shadow_only
                and available_cash is not None
                and est_notional > available_cash
            ):
                self._notify(
                    f"SKIPPED BUY {ent.symbol}: notional=${est_notional:.2f} "
                    f"exceeds available cash=${available_cash:.2f}",
                    ts_utc,
                    severity="WARNING",
                )
                continue
            if not shadow_only:
                assert self._broker is not None
                receipt = self._broker.submit_buy_limit(
                    ref_id=ent.intent_id,
                    symbol=ent.symbol,
                    quantity=Decimal(ent.shares),
                    limit_price=ent.limit_price,
                    now_utc=ts_utc,
                )
                self._registry.register_order(
                    account_fingerprint=self._account_fp,
                    broker_order_id=receipt.broker_order_id,
                    ref_id=receipt.ref_id,
                    bot_id=BotId.INTRADAY_BOT2,
                    symbol=ent.symbol,
                    side="BUY",
                    recorded_at=receipt.recorded_at_utc,
                )
                broker_oid = receipt.broker_order_id
                fill_px = receipt.average_fill_price
                fill_shares = receipt.filled_quantity
                if available_cash is not None:
                    available_cash = max(
                        _ZERO, available_cash - (fill_shares * fill_px)
                    )

            self._store.open_path_a_position(
                PathAOpenPosition(
                    position_id=ent.intent_id,
                    symbol=ent.symbol,
                    shares=fill_shares,
                    entry_session_date=session_date,
                    entry_price=fill_px,
                    entry_broker_order_id=broker_oid,
                    trading_days_held=0,
                    shadow_only=shadow_only,
                )
            )
            entries_done += 1
            slip_bps, slip_usd = _compute_slippage(
                side="BUY",
                reference_price=ent.reference_price,
                fill_price=fill_px,
                shares=fill_shares,
            )
            self._store.record_path_a_execution_fill(
                recorded_at_utc=ts_utc,
                session_date=session_date,
                execution_mode=self._mode,
                symbol=ent.symbol,
                side="BUY",
                shares=fill_shares,
                reference_price=ent.reference_price,
                fill_price=fill_px,
                slippage_bps=slip_bps,
                slippage_usd=slip_usd,
                broker_order_id=broker_oid,
            )
            trade_summaries.append(
                f"BUY {_fmt_shares(fill_shares)} {ent.symbol} "
                f"@ ${fill_px:.2f} ({slip_bps:+.1f} bps)"
            )

        trade_detail = ", ".join(trade_summaries)
        run_notes = (
            f"{trade_detail} | budget=${plan.allocated_budget_usd}"
            if trade_detail
            else f"No trades | budget=${plan.allocated_budget_usd}"
        )
        self._store.record_path_a_daily_run(
            session_date=session_date,
            plan_id=plan.plan_id,
            execution_mode=self._mode,
            executed_at_utc=ts_utc,
            exits_executed=exits_done,
            entries_executed=entries_done,
            realized_pnl_usd=realized_pnl,
            notes=run_notes,
        )
        after_positions = self._store.list_open_path_a_positions(
            shadow_only=shadow_only
        )
        cum_realized = self._store.get_cumulative_realized_pnl_usd(
            shadow_only=shadow_only
        )
        unrealized = _ZERO
        for pos in after_positions:
            snap = snapshots_by_symbol.get(pos.symbol)
            if snap is not None:
                unrealized += (snap.current_price - pos.entry_price) * pos.shares
        existing_curve = self._store.list_path_a_equity_curve(execution_mode=self._mode)
        base_budget = (
            existing_curve[0].bot2_equity_usd
            - existing_curve[0].cumulative_realized_pnl_usd
            if existing_curve
            else plan.allocated_budget_usd
        )
        bot2_equity = base_budget + cum_realized + unrealized
        spy_snap = snapshots_by_symbol.get("SPY")
        spy_px = spy_snap.current_price if spy_snap is not None else None
        self._store.record_path_a_equity_point(
            session_date=session_date,
            execution_mode=self._mode,
            recorded_at_utc=ts_utc,
            bot2_equity_usd=bot2_equity,
            spy_price=spy_px,
            open_positions_count=len(after_positions),
            cumulative_realized_pnl_usd=cum_realized,
        )
        notify_msg = (
            f"Path A {session_date.isoformat()} ({self._mode.value}): "
            f"exits={exits_done} entries={entries_done} "
            f"open={len(after_positions)}/{self._config.max_positions} "
            f"pnl=${realized_pnl:.2f}"
        )
        if trade_detail:
            notify_msg = f"{notify_msg} | {trade_detail}"
        self._notify(notify_msg, ts_utc)
        return PathADailyRunReport(
            session_date=session_date,
            executed_at_utc=ts_utc,
            execution_mode=self._mode,
            status="COMPLETED",
            plan=plan,
            reconciliation=recon,
            exits_executed=exits_done,
            entries_executed=entries_done,
            realized_pnl_usd=realized_pnl,
            open_positions_after=after_positions,
            notes=run_notes,
        )

    def trigger_emergency_flatten(
        self,
        *,
        session_date: date,
        now_utc: datetime,
        reference_prices: Mapping[str, Decimal],
        reason: str = "OPERATOR_KILL_SWITCH",
    ) -> int:
        """Latch kill switch and flatten ONLY Bot 2's tracked Path A lots."""
        ts_utc = normalize_utc(now_utc, "now_utc")
        shadow_only = self._mode is ExecutionMode.READ_ONLY_SHADOW
        self._store.set_kill_switch_latched(True, reason=reason, now_utc=ts_utc)
        open_positions = self._store.list_open_path_a_positions(shadow_only=shadow_only)

        broker_quantities: Mapping[str, Decimal] = {}
        if not shadow_only and open_positions:
            assert self._broker is not None
            broker_quantities = self._broker.fetch_broker_share_quantities()

        closed = 0
        for pos in open_positions:
            ref_px = reference_prices.get(pos.symbol, pos.entry_price)
            broker_oid: str | None = None
            fill_px = ref_px
            fill_qty = Decimal(pos.shares)
            if not shadow_only:
                assert self._broker is not None
                held = broker_quantities.get(pos.symbol, _ZERO)
                if held < Decimal(pos.shares):
                    raise PathARunnerError(
                        f"EMERGENCY_FLATTEN_LOT_SHORTFALL:{pos.symbol}:"
                        f"broker={held}<bot2={pos.shares}"
                    )
                receipt = self._broker.submit_sell_exit(
                    ref_id=f"emerg-{pos.position_id}",
                    symbol=pos.symbol,
                    quantity=Decimal(pos.shares),
                    reference_price=ref_px,
                    aggressive=True,
                    now_utc=ts_utc,
                )
                self._registry.register_order(
                    account_fingerprint=self._account_fp,
                    broker_order_id=receipt.broker_order_id,
                    ref_id=receipt.ref_id,
                    bot_id=BotId.INTRADAY_BOT2,
                    symbol=pos.symbol,
                    side="SELL",
                    recorded_at=receipt.recorded_at_utc,
                )
                broker_oid = receipt.broker_order_id
                fill_px = receipt.average_fill_price
                fill_qty = receipt.filled_quantity
            pnl = (fill_px - pos.entry_price) * fill_qty
            self._store.close_path_a_position(
                position_id=pos.position_id,
                exit_session_date=session_date,
                exit_price=fill_px,
                exit_reason=PathAExitReason.EMERGENCY_FLATTEN.value,
                exit_broker_order_id=broker_oid,
                realized_pnl_usd=pnl,
            )
            closed += 1

        self._notify(
            f"EMERGENCY FLATTEN ({reason}): closed {closed} Bot 2 Path A lots",
            ts_utc,
            severity="CRITICAL",
        )
        return closed

    def _notify(
        self,
        message: str,
        ts_utc: datetime,
        *,
        severity: str = "INFO",
    ) -> None:
        if self._alerts is None:
            return
        self._alerts.emit(
            event_type="PATH_A_DAILY_CYCLE",
            severity=severity,
            summary=message,
            details={
                "mode": self._mode.value,
                "recorded_at_utc": ts_utc.isoformat(),
            },
        )
