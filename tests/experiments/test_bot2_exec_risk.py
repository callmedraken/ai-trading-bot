"""Focused unit tests for Bot 2 Phase 4 (risk engine, brackets, EOD & isolation).

Zero network, credential, real-money, or Portfolio Manager modifications.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from trading_bot.experiments.arch153_intraday_universe import SparseMinuteBar
from trading_bot.intraday_bot import (
    ApprovedEntryIntent,
    Bot2AccountSnapshot,
    BrokerOrderReceipt,
    EodSchedulePolicy,
    ExecutionMode,
    ExitTriggerReason,
    IntradayExecutionCoordinator,
    IntradayRiskEngine,
    IntradayRiskPolicy,
    RiskRejectionReason,
)
from trading_bot.portfolio_manager.bot_isolation import (
    BotId,
    SharedOrderOwnershipRegistry,
)

_ACCOUNT_FP = "a" * 64


def _intent(
    symbol: str = "NVDA",
    intent_id: str = "intent-001",
    px: Decimal = Decimal("100.00"),
    stop: Decimal = Decimal("99.00"),
    target: Decimal | None = Decimal("102.00"),
    trail: Decimal | None = Decimal("0.80"),
    max_hold: int = 60,
    ts: datetime | None = None,
) -> ApprovedEntryIntent:
    now = ts or datetime(2019, 1, 3, 15, 0, tzinfo=UTC)
    return ApprovedEntryIntent(
        intent_id=intent_id,
        spec_id="f1_test",
        spec_sha256="b" * 64,
        symbol=symbol,
        signal_timestamp_utc=now,
        signal_close=px,
        limit_price_cap=px + Decimal("0.05"),
        stop_price=stop,
        target_price=target,
        trail_distance=trail,
        max_hold_minutes=max_hold,
        quote_deviation_bps=Decimal("2.0"),
    )


def _bar(
    symbol: str,
    ts: datetime,
    o: Decimal,
    h: Decimal,
    low: Decimal,
    c: Decimal,
) -> SparseMinuteBar:
    return SparseMinuteBar(
        symbol=symbol,
        timestamp_utc=ts,
        open=o,
        high=h,
        low=low,
        close=c,
        volume=1000,
    )


class _FakeBrokerAdapter:
    def __init__(self) -> None:
        self._seq = 0
        self.open_orders: set[str] = set()
        self.submitted_buys: list[str] = []
        self.submitted_sells: list[tuple[str, bool]] = []

    def submit_buy_limit(
        self,
        *,
        ref_id: str,
        symbol: str,
        quantity: Decimal,
        limit_price: Decimal,
        now_utc: datetime,
    ) -> BrokerOrderReceipt:
        self._seq += 1
        oid = f"rh-buy-{self._seq}"
        self.submitted_buys.append(oid)
        return BrokerOrderReceipt(
            broker_order_id=oid,
            ref_id=ref_id,
            symbol=symbol,
            side="BUY",
            filled_quantity=quantity,
            average_fill_price=limit_price,
            recorded_at_utc=now_utc,
        )

    def submit_sell_exit(
        self,
        *,
        ref_id: str,
        symbol: str,
        quantity: Decimal,
        reference_price: Decimal,
        aggressive: bool,
        now_utc: datetime,
    ) -> BrokerOrderReceipt:
        self._seq += 1
        oid = f"rh-sell-{self._seq}"
        self.submitted_sells.append((oid, aggressive))
        return BrokerOrderReceipt(
            broker_order_id=oid,
            ref_id=ref_id,
            symbol=symbol,
            side="SELL",
            filled_quantity=quantity,
            average_fill_price=reference_price,
            recorded_at_utc=now_utc,
        )

    def list_open_broker_order_ids(self) -> frozenset[str]:
        return frozenset(self.open_orders)


def test_risk_engine_cash_bounded_sleeve_and_breakers() -> None:
    engine = IntradayRiskEngine(IntradayRiskPolicy())
    intent = _intent()
    healthy_acct = Bot2AccountSnapshot(
        account_equity_usd=Decimal("10000.00"),
        available_buying_power_usd=Decimal("5000.00"),
        open_positions_notional_usd=Decimal("0.00"),
        realized_session_pnl_usd=Decimal("0.00"),
        unrealized_session_pnl_usd=Decimal("0.00"),
        trades_executed_today=0,
    )
    dec = engine.evaluate_entry_intent(
        intent=intent, account=healthy_acct, open_symbols=frozenset()
    )
    assert dec.approved
    assert dec.effective_sleeve_budget_usd == Decimal("1000.00")
    assert dec.allocated_notional_usd <= Decimal("250.00")
    assert dec.daily_loss_limit_usd == Decimal("20.00")

    # Kill switch rejects fail-closed.
    dec_ks = engine.evaluate_entry_intent(
        intent=intent,
        account=Bot2AccountSnapshot(
            account_equity_usd=Decimal("10000.00"),
            available_buying_power_usd=Decimal("5000.00"),
            open_positions_notional_usd=Decimal("0.00"),
            realized_session_pnl_usd=Decimal("0.00"),
            unrealized_session_pnl_usd=Decimal("0.00"),
            trades_executed_today=0,
            kill_switch_active=True,
        ),
        open_symbols=frozenset(),
    )
    assert (
        not dec_ks.approved and dec_ks.reason is RiskRejectionReason.KILL_SWITCH_ACTIVE
    )

    # Daily loss breaker (-$20 on $1000 micro-pilot sleeve) rejects fail-closed.
    dec_loss = engine.evaluate_entry_intent(
        intent=intent,
        account=Bot2AccountSnapshot(
            account_equity_usd=Decimal("10000.00"),
            available_buying_power_usd=Decimal("5000.00"),
            open_positions_notional_usd=Decimal("0.00"),
            realized_session_pnl_usd=Decimal("-15.00"),
            unrealized_session_pnl_usd=Decimal("-6.00"),
            trades_executed_today=1,
        ),
        open_symbols=frozenset(),
    )
    assert (
        not dec_loss.approved
        and dec_loss.reason is RiskRejectionReason.DAILY_LOSS_BREAKER_TRIPPED
    )

    # Max concurrent positions (1) rejects a second open position.
    dec_conc = engine.evaluate_entry_intent(
        intent=_intent(symbol="MSFT", intent_id="intent-002"),
        account=healthy_acct,
        open_symbols=frozenset({"NVDA"}),
    )
    assert (
        not dec_conc.approved
        and dec_conc.reason is RiskRejectionReason.MAX_CONCURRENT_POSITIONS_REACHED
    )


def test_shadow_brackets_trailing_stop_and_eod_flatten(tmp_path: Path) -> None:
    registry = SharedOrderOwnershipRegistry(tmp_path / "shared_reg")
    coord = IntradayExecutionCoordinator(
        account_fingerprint=_ACCOUNT_FP,
        risk_engine=IntradayRiskEngine(IntradayRiskPolicy()),
        order_registry=registry,
        mode=ExecutionMode.READ_ONLY_SHADOW,
        eod_policy=EodSchedulePolicy(),
    )
    closes_at = datetime(2019, 1, 3, 21, 0, tzinfo=UTC)
    t0 = datetime(2019, 1, 3, 15, 0, tzinfo=UTC)
    acct = Bot2AccountSnapshot(
        account_equity_usd=Decimal("10000.00"),
        available_buying_power_usd=Decimal("5000.00"),
        open_positions_notional_usd=Decimal("0.00"),
        realized_session_pnl_usd=Decimal("0.00"),
        unrealized_session_pnl_usd=Decimal("0.00"),
        trades_executed_today=0,
    )

    # Entry fills in shadow mode; duplicate intent is blocked.
    intent = _intent(
        symbol="NVDA",
        intent_id="shadow-1",
        px=Decimal("100.00"),
        stop=Decimal("99.00"),
        target=Decimal("105.00"),
        trail=Decimal("0.80"),
        ts=t0,
    )
    out = coord.submit_entry_intent(
        intent=intent, account=acct, closes_at_utc=closes_at, now_utc=t0
    )
    assert out.executed and out.shadow_only and out.position is not None
    dup = coord.submit_entry_intent(
        intent=intent, account=acct, closes_at_utc=closes_at, now_utc=t0
    )
    assert not dup.executed and dup.reason == "DUPLICATE_INTENT_BLOCKED"

    # Price rallies to 101.50 -> trailing stop ratchets upward from 99.00 to 100.70.
    t1 = t0 + timedelta(minutes=1)
    ex1 = coord.evaluate_open_positions(
        bars_by_symbol={
            "NVDA": _bar(
                "NVDA",
                t1,
                Decimal("100.50"),
                Decimal("101.50"),
                Decimal("100.40"),
                Decimal("101.20"),
            )
        },
        closes_at_utc=closes_at,
        now_utc=t1,
    )
    assert ex1 == ()
    assert coord.open_positions["NVDA"].stop_price == Decimal("100.70")

    # Pullback touches 100.60 -> STOP_TOUCH exit at ratcheted 100.70 (positive PnL!).
    t2 = t0 + timedelta(minutes=2)
    ex2 = coord.evaluate_open_positions(
        bars_by_symbol={
            "NVDA": _bar(
                "NVDA",
                t2,
                Decimal("101.00"),
                Decimal("101.10"),
                Decimal("100.60"),
                Decimal("100.80"),
            )
        },
        closes_at_utc=closes_at,
        now_utc=t2,
    )
    assert len(ex2) == 1
    assert ex2[0].trigger is ExitTriggerReason.STOP_TOUCH
    assert ex2[0].exit_price == Decimal("100.70")
    assert ex2[0].realized_pnl_usd > Decimal("0")
    assert coord.open_positions == {}

    # EOD entry cutoff (T-30m = 20:30 UTC) blocks new entries.
    late_t = closes_at - timedelta(minutes=25)
    late_out = coord.submit_entry_intent(
        intent=_intent(symbol="SPY", intent_id="shadow-late", ts=late_t),
        account=acct,
        closes_at_utc=closes_at,
        now_utc=late_t,
    )
    assert not late_out.executed and late_out.reason == "EOD_ENTRY_CUTOFF_ACTIVE"

    # Open a second position before cutoff, then hit T-15m -> EOD_EXIT_WINDOW.
    t3 = closes_at - timedelta(minutes=45)
    out2 = coord.submit_entry_intent(
        intent=_intent(symbol="SPY", intent_id="shadow-2", ts=t3),
        account=acct,
        closes_at_utc=closes_at,
        now_utc=t3,
    )
    assert out2.executed
    eod_t = closes_at - timedelta(minutes=15)
    ex_eod = coord.evaluate_open_positions(
        bars_by_symbol={
            "SPY": _bar(
                "SPY",
                eod_t,
                Decimal("100.10"),
                Decimal("100.20"),
                Decimal("100.00"),
                Decimal("100.15"),
            )
        },
        closes_at_utc=closes_at,
        now_utc=eod_t,
    )
    assert len(ex_eod) == 1 and ex_eod[0].trigger is ExitTriggerReason.EOD_EXIT_WINDOW
    assert coord.open_positions == {}


def test_live_armed_shared_registry_and_peer_order_isolation(tmp_path: Path) -> None:
    registry = SharedOrderOwnershipRegistry(tmp_path / "shared_reg")
    t0 = datetime(2019, 1, 3, 15, 0, tzinfo=UTC)
    closes_at = datetime(2019, 1, 3, 21, 0, tzinfo=UTC)

    # Bot 1 (Portfolio Manager) has an open order registered in the shared registry.
    registry.register_order(
        account_fingerprint=_ACCOUNT_FP,
        broker_order_id="rh-bot1-order-99",
        ref_id="pm-ref-99",
        bot_id=BotId.PORTFOLIO_MANAGER_BOT1,
        symbol="SPY",
        side="BUY",
        recorded_at=t0,
    )
    broker = _FakeBrokerAdapter()
    broker.open_orders.add("rh-bot1-order-99")

    coord = IntradayExecutionCoordinator(
        account_fingerprint=_ACCOUNT_FP,
        risk_engine=IntradayRiskEngine(IntradayRiskPolicy()),
        order_registry=registry,
        mode=ExecutionMode.LIVE_ARMED,
        broker_adapter=broker,
    )
    # Reconciler recognizes Bot 1 peer order cleanly.
    recon = coord.reconcile_open_orders()
    assert recon.passed
    assert recon.verified_peer_bot1_order_ids == frozenset({"rh-bot1-order-99"})
    assert recon.unknown_order_ids == frozenset()

    acct = Bot2AccountSnapshot(
        account_equity_usd=Decimal("10000.00"),
        available_buying_power_usd=Decimal("5000.00"),
        open_positions_notional_usd=Decimal("0.00"),
        realized_session_pnl_usd=Decimal("0.00"),
        unrealized_session_pnl_usd=Decimal("0.00"),
        trades_executed_today=0,
    )
    out = coord.submit_entry_intent(
        intent=_intent(symbol="NVDA", intent_id="live-1", ts=t0),
        account=acct,
        closes_at_utc=closes_at,
        now_utc=t0,
    )
    assert out.executed and not out.shadow_only and out.broker_order_id == "rh-buy-1"

    # Bot 1's reconciler can now see Bot 2's order as a verified peer order.
    bot1_peers = registry.known_peer_bot_order_ids(
        account_fingerprint=_ACCOUNT_FP,
        own_bot_id=BotId.PORTFOLIO_MANAGER_BOT1,
    )
    assert "rh-buy-1" in bot1_peers

    # Emergency flatten closes all open positions aggressively and latches kill switch.
    flat = coord.emergency_flatten_all(
        reference_prices={"NVDA": Decimal("100.50")},
        now_utc=t0 + timedelta(minutes=5),
    )
    assert len(flat) == 1
    assert flat[0].trigger is ExitTriggerReason.KILL_SWITCH_FLATTEN
    assert broker.submitted_sells == [("rh-sell-2", True)]
    assert coord.kill_switch_active
    assert coord.open_positions == {}

    # An unknown manual broker order fails closed during reconciliation.
    broker.open_orders.add("rh-unknown-manual-777")
    recon_bad = coord.reconcile_open_orders()
    assert not recon_bad.passed
    assert recon_bad.unknown_order_ids == frozenset({"rh-unknown-manual-777"})
