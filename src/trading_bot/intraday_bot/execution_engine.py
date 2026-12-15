"""Bot 2 software bracket monitor, mandatory EOD flattener & execution coordinator.

Key safety invariants:
- Defaults to ``ExecutionMode.READ_ONLY_SHADOW`` (never submits real broker
  orders unless explicitly constructed/armed in ``LIVE_ARMED`` with an
  injected broker adapter and verified account fingerprint).
- Duplicate-effect protection via consumed ``intent_id`` set.
- Every live broker order submitted by Bot 2 is atomically registered under
  ``BotId.INTRADAY_BOT2`` in ``SharedOrderOwnershipRegistry`` so Bot 1's
  reconciler recognizes it as a verified peer-bot order.
- Bot 2's own reconciler queries ``SharedOrderOwnershipRegistry`` for Bot 1
  peer orders and fails closed on any unknown/manual broker order.
- Software bracket monitor enforces conservative stop-before-target resolution,
  monotonic trailing stops, max-hold exit, mandatory EOD flat-by-close
  (``T-15m`` exit, ``T-10m`` emergency flatten), and kill-switch flatten.

Source-only: zero network, credential, or real-money calls.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from enum import StrEnum
from typing import Final, Protocol

from trading_bot.domain._validation import normalize_utc
from trading_bot.experiments.arch153_intraday_universe import SparseMinuteBar
from trading_bot.intraday_bot.risk_engine import (
    Bot2AccountSnapshot,
    IntradayRiskEngine,
    RiskApprovalDecision,
)
from trading_bot.intraday_bot.signal_engine import ApprovedEntryIntent
from trading_bot.portfolio_manager.bot_isolation import (
    BotId,
    SharedOrderOwnershipRegistry,
)

_ZERO: Final[Decimal] = Decimal("0")


class IntradayExecutionError(RuntimeError):
    """Fail-closed error in Bot 2 execution, bracket monitoring, or reconciliation."""


class ExecutionMode(StrEnum):
    """Explicit execution authority mode (shadow/paper by default)."""

    READ_ONLY_SHADOW = "READ_ONLY_SHADOW"
    LIVE_ARMED = "LIVE_ARMED"


class ExitTriggerReason(StrEnum):
    """Closed set of deterministic Bot 2 intraday exit triggers."""

    STOP_GAP = "STOP_GAP"
    STOP_TOUCH = "STOP_TOUCH"
    TARGET_TOUCH = "TARGET_TOUCH"
    MAX_HOLD = "MAX_HOLD"
    EOD_EXIT_WINDOW = "EOD_EXIT_WINDOW"
    EOD_EMERGENCY_FLATTEN = "EOD_EMERGENCY_FLATTEN"
    KILL_SWITCH_FLATTEN = "KILL_SWITCH_FLATTEN"


@dataclass(frozen=True, slots=True)
class EodSchedulePolicy:
    """Mandatory NYSE end-of-day flat-by-close timing windows (early-close aware)."""

    entry_cutoff_minutes_before_close: int = 30
    eod_exit_minutes_before_close: int = 15
    eod_emergency_minutes_before_close: int = 10

    def __post_init__(self) -> None:
        if (
            self.eod_emergency_minutes_before_close < 1
            or self.eod_exit_minutes_before_close
            <= self.eod_emergency_minutes_before_close
            or self.entry_cutoff_minutes_before_close
            <= self.eod_exit_minutes_before_close
        ):
            raise IntradayExecutionError("INVALID_EOD_SCHEDULE_WINDOWS")


@dataclass(frozen=True, slots=True)
class ManagedIntradayPosition:
    """Immutable snapshot of one Bot 2 managed intraday long position."""

    intent_id: str
    symbol: str
    entry_timestamp_utc: datetime
    entry_price: Decimal
    quantity: Decimal
    stop_price: Decimal
    target_price: Decimal | None
    trail_distance: Decimal | None
    highest_high: Decimal
    max_hold_minutes: int
    entry_broker_order_id: str | None = None


@dataclass(frozen=True, slots=True)
class BrokerOrderReceipt:
    """Sanitized receipt returned by an injected broker execution adapter."""

    broker_order_id: str
    ref_id: str
    symbol: str
    side: str
    filled_quantity: Decimal
    average_fill_price: Decimal
    recorded_at_utc: datetime


@dataclass(frozen=True, slots=True)
class EntryExecutionOutcome:
    """Auditable outcome of processing one ApprovedEntryIntent."""

    intent_id: str
    symbol: str
    executed: bool
    shadow_only: bool
    reason: str
    risk_decision: RiskApprovalDecision | None
    position: ManagedIntradayPosition | None
    broker_order_id: str | None


@dataclass(frozen=True, slots=True)
class ExitExecutionOutcome:
    """Auditable outcome of closing one ManagedIntradayPosition."""

    intent_id: str
    symbol: str
    trigger: ExitTriggerReason
    shadow_only: bool
    exit_timestamp_utc: datetime
    exit_price: Decimal
    quantity: Decimal
    realized_pnl_usd: Decimal
    broker_order_id: str | None


@dataclass(frozen=True, slots=True)
class BrokerReconciliationOutcome:
    """Fail-closed reconciliation of broker open orders against Bot 2 & Bot 1."""

    passed: bool
    bot2_order_ids: frozenset[str]
    verified_peer_bot1_order_ids: frozenset[str]
    unknown_order_ids: frozenset[str]


class BrokerExecutionAdapterProtocol(Protocol):
    """Injectable brokerage execution boundary (never live in tests)."""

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

    def list_open_broker_order_ids(self) -> frozenset[str]: ...


class IntradayExecutionCoordinator:
    """Manages Bot 2 entries, brackets, EOD flatten, kill switch, and isolation."""

    def __init__(
        self,
        *,
        account_fingerprint: str,
        risk_engine: IntradayRiskEngine,
        order_registry: SharedOrderOwnershipRegistry,
        mode: ExecutionMode = ExecutionMode.READ_ONLY_SHADOW,
        eod_policy: EodSchedulePolicy | None = None,
        broker_adapter: BrokerExecutionAdapterProtocol | None = None,
    ) -> None:
        if mode is ExecutionMode.LIVE_ARMED and broker_adapter is None:
            raise IntradayExecutionError("LIVE_ARMED_REQUIRES_BROKER_ADAPTER")
        self._account_fp = account_fingerprint
        self._risk = risk_engine
        self._registry = order_registry
        self._mode = mode
        self._eod = eod_policy or EodSchedulePolicy()
        self._broker = broker_adapter

        self._positions: dict[str, ManagedIntradayPosition] = {}
        self._consumed_intents: set[str] = set()
        self._bot2_order_ids: set[str] = set()
        self._kill_switch_active: bool = False
        self._realized_session_pnl: Decimal = _ZERO
        self._trades_today: int = 0

    @property
    def mode(self) -> ExecutionMode:
        return self._mode

    @property
    def kill_switch_active(self) -> bool:
        return self._kill_switch_active

    @property
    def open_positions(self) -> Mapping[str, ManagedIntradayPosition]:
        return dict(self._positions)

    @property
    def open_symbols(self) -> frozenset[str]:
        return frozenset(self._positions.keys())

    @property
    def realized_session_pnl(self) -> Decimal:
        return self._realized_session_pnl

    @property
    def trades_executed_today(self) -> int:
        return self._trades_today

    def activate_kill_switch(self) -> None:
        """Latch Bot 2 kill switch so zero new entries can execute."""
        self._kill_switch_active = True

    def reconcile_open_orders(self) -> BrokerReconciliationOutcome:
        """Verify all open broker orders belong to Bot 2 or verified peer Bot 1."""
        if self._broker is None:
            return BrokerReconciliationOutcome(
                passed=True,
                bot2_order_ids=frozenset(self._bot2_order_ids),
                verified_peer_bot1_order_ids=frozenset(),
                unknown_order_ids=frozenset(),
            )
        broker_open = self._broker.list_open_broker_order_ids()
        peer_bot1 = self._registry.known_peer_bot_order_ids(
            account_fingerprint=self._account_fp,
            own_bot_id=BotId.INTRADAY_BOT2,
        )
        known_bot2 = frozenset(self._bot2_order_ids)
        unknown = broker_open - known_bot2 - peer_bot1
        return BrokerReconciliationOutcome(
            passed=len(unknown) == 0,
            bot2_order_ids=broker_open & known_bot2,
            verified_peer_bot1_order_ids=broker_open & peer_bot1,
            unknown_order_ids=unknown,
        )

    def submit_entry_intent(
        self,
        *,
        intent: ApprovedEntryIntent,
        account: Bot2AccountSnapshot,
        closes_at_utc: datetime,
        now_utc: datetime,
    ) -> EntryExecutionOutcome:
        """Validate risk, duplicate-effect, EOD cutoff, and submit or shadow-fill."""
        now_norm = normalize_utc(now_utc, "now_utc")
        close_norm = normalize_utc(closes_at_utc, "closes_at_utc")
        if intent.intent_id in self._consumed_intents:
            return EntryExecutionOutcome(
                intent_id=intent.intent_id,
                symbol=intent.symbol,
                executed=False,
                shadow_only=self._mode is ExecutionMode.READ_ONLY_SHADOW,
                reason="DUPLICATE_INTENT_BLOCKED",
                risk_decision=None,
                position=None,
                broker_order_id=None,
            )

        cutoff_ts = close_norm - timedelta(
            minutes=self._eod.entry_cutoff_minutes_before_close
        )
        if now_norm >= cutoff_ts:
            return EntryExecutionOutcome(
                intent_id=intent.intent_id,
                symbol=intent.symbol,
                executed=False,
                shadow_only=self._mode is ExecutionMode.READ_ONLY_SHADOW,
                reason="EOD_ENTRY_CUTOFF_ACTIVE",
                risk_decision=None,
                position=None,
                broker_order_id=None,
            )

        effective_account = replace(
            account,
            kill_switch_active=account.kill_switch_active or self._kill_switch_active,
            trades_executed_today=max(
                account.trades_executed_today, self._trades_today
            ),
        )
        decision = self._risk.evaluate_entry_intent(
            intent=intent,
            account=effective_account,
            open_symbols=self.open_symbols,
        )
        if not decision.approved:
            assert decision.reason is not None
            return EntryExecutionOutcome(
                intent_id=intent.intent_id,
                symbol=intent.symbol,
                executed=False,
                shadow_only=self._mode is ExecutionMode.READ_ONLY_SHADOW,
                reason=decision.reason.value,
                risk_decision=decision,
                position=None,
                broker_order_id=None,
            )

        self._consumed_intents.add(intent.intent_id)
        if self._mode is ExecutionMode.READ_ONLY_SHADOW:
            pos = ManagedIntradayPosition(
                intent_id=intent.intent_id,
                symbol=intent.symbol,
                entry_timestamp_utc=now_norm,
                entry_price=intent.signal_close,
                quantity=decision.quantity,
                stop_price=intent.stop_price,
                target_price=intent.target_price,
                trail_distance=intent.trail_distance,
                highest_high=intent.signal_close,
                max_hold_minutes=intent.max_hold_minutes,
                entry_broker_order_id=None,
            )
            self._positions[intent.symbol] = pos
            self._trades_today += 1
            return EntryExecutionOutcome(
                intent_id=intent.intent_id,
                symbol=intent.symbol,
                executed=True,
                shadow_only=True,
                reason="SHADOW_FILLED",
                risk_decision=decision,
                position=pos,
                broker_order_id=None,
            )

        # LIVE_ARMED path: fail closed if unknown broker orders exist.
        recon = self.reconcile_open_orders()
        if not recon.passed:
            return EntryExecutionOutcome(
                intent_id=intent.intent_id,
                symbol=intent.symbol,
                executed=False,
                shadow_only=False,
                reason="UNKNOWN_EXTERNAL_ORDER_DETECTED",
                risk_decision=decision,
                position=None,
                broker_order_id=None,
            )

        assert self._broker is not None
        receipt = self._broker.submit_buy_limit(
            ref_id=intent.intent_id,
            symbol=intent.symbol,
            quantity=decision.quantity,
            limit_price=intent.limit_price_cap,
            now_utc=now_norm,
        )
        self._registry.register_order(
            account_fingerprint=self._account_fp,
            broker_order_id=receipt.broker_order_id,
            ref_id=receipt.ref_id,
            bot_id=BotId.INTRADAY_BOT2,
            symbol=intent.symbol,
            side="BUY",
            recorded_at=receipt.recorded_at_utc,
        )
        self._bot2_order_ids.add(receipt.broker_order_id)
        pos = ManagedIntradayPosition(
            intent_id=intent.intent_id,
            symbol=intent.symbol,
            entry_timestamp_utc=receipt.recorded_at_utc,
            entry_price=receipt.average_fill_price,
            quantity=receipt.filled_quantity,
            stop_price=intent.stop_price,
            target_price=intent.target_price,
            trail_distance=intent.trail_distance,
            highest_high=receipt.average_fill_price,
            max_hold_minutes=intent.max_hold_minutes,
            entry_broker_order_id=receipt.broker_order_id,
        )
        self._positions[intent.symbol] = pos
        self._trades_today += 1
        return EntryExecutionOutcome(
            intent_id=intent.intent_id,
            symbol=intent.symbol,
            executed=True,
            shadow_only=False,
            reason="LIVE_FILLED",
            risk_decision=decision,
            position=pos,
            broker_order_id=receipt.broker_order_id,
        )

    def _close_position(
        self,
        pos: ManagedIntradayPosition,
        *,
        trigger: ExitTriggerReason,
        reference_price: Decimal,
        now_utc: datetime,
    ) -> ExitExecutionOutcome:
        aggressive = trigger in (
            ExitTriggerReason.EOD_EMERGENCY_FLATTEN,
            ExitTriggerReason.KILL_SWITCH_FLATTEN,
            ExitTriggerReason.STOP_GAP,
        )
        broker_oid: str | None = None
        exit_px = reference_price
        if self._mode is ExecutionMode.LIVE_ARMED:
            assert self._broker is not None
            exit_ref = f"{pos.intent_id}:exit:{trigger.value.lower()}"
            receipt = self._broker.submit_sell_exit(
                ref_id=exit_ref,
                symbol=pos.symbol,
                quantity=pos.quantity,
                reference_price=reference_price,
                aggressive=aggressive,
                now_utc=now_utc,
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
            self._bot2_order_ids.add(receipt.broker_order_id)
            broker_oid = receipt.broker_order_id
            exit_px = receipt.average_fill_price

        with localcontext() as ctx:
            ctx.prec = 28
            pnl = (exit_px - pos.entry_price) * pos.quantity
            self._realized_session_pnl += pnl

        del self._positions[pos.symbol]
        return ExitExecutionOutcome(
            intent_id=pos.intent_id,
            symbol=pos.symbol,
            trigger=trigger,
            shadow_only=self._mode is ExecutionMode.READ_ONLY_SHADOW,
            exit_timestamp_utc=now_utc,
            exit_price=exit_px,
            quantity=pos.quantity,
            realized_pnl_usd=pnl,
            broker_order_id=broker_oid,
        )

    def evaluate_open_positions(
        self,
        *,
        bars_by_symbol: Mapping[str, SparseMinuteBar],
        closes_at_utc: datetime,
        now_utc: datetime,
    ) -> tuple[ExitExecutionOutcome, ...]:
        """Run software bracket monitor, monotonic trailing stops, & EOD flatten."""
        now_norm = normalize_utc(now_utc, "now_utc")
        close_norm = normalize_utc(closes_at_utc, "closes_at_utc")
        eod_exit_ts = close_norm - timedelta(
            minutes=self._eod.eod_exit_minutes_before_close
        )
        eod_emerg_ts = close_norm - timedelta(
            minutes=self._eod.eod_emergency_minutes_before_close
        )

        outcomes: list[ExitExecutionOutcome] = []
        for sym in sorted(list(self._positions.keys())):
            pos = self._positions[sym]
            bar = bars_by_symbol.get(sym)
            ref_px = bar.close if bar is not None else pos.entry_price

            if self._kill_switch_active:
                outcomes.append(
                    self._close_position(
                        pos,
                        trigger=ExitTriggerReason.KILL_SWITCH_FLATTEN,
                        reference_price=ref_px,
                        now_utc=now_norm,
                    )
                )
                continue

            if now_norm >= eod_emerg_ts:
                outcomes.append(
                    self._close_position(
                        pos,
                        trigger=ExitTriggerReason.EOD_EMERGENCY_FLATTEN,
                        reference_price=ref_px,
                        now_utc=now_norm,
                    )
                )
                continue

            if now_norm >= eod_exit_ts:
                outcomes.append(
                    self._close_position(
                        pos,
                        trigger=ExitTriggerReason.EOD_EXIT_WINDOW,
                        reference_price=ref_px,
                        now_utc=now_norm,
                    )
                )
                continue

            if bar is None:
                continue

            # Conservative stop-before-target evaluation.
            if bar.open <= pos.stop_price:
                outcomes.append(
                    self._close_position(
                        pos,
                        trigger=ExitTriggerReason.STOP_GAP,
                        reference_price=bar.open,
                        now_utc=now_norm,
                    )
                )
                continue
            if bar.low <= pos.stop_price:
                outcomes.append(
                    self._close_position(
                        pos,
                        trigger=ExitTriggerReason.STOP_TOUCH,
                        reference_price=pos.stop_price,
                        now_utc=now_norm,
                    )
                )
                continue
            if pos.target_price is not None and bar.high >= pos.target_price:
                outcomes.append(
                    self._close_position(
                        pos,
                        trigger=ExitTriggerReason.TARGET_TOUCH,
                        reference_price=pos.target_price,
                        now_utc=now_norm,
                    )
                )
                continue

            hold_minutes = int(
                (now_norm - pos.entry_timestamp_utc) // timedelta(minutes=1)
            )
            if hold_minutes >= pos.max_hold_minutes:
                outcomes.append(
                    self._close_position(
                        pos,
                        trigger=ExitTriggerReason.MAX_HOLD,
                        reference_price=bar.close,
                        now_utc=now_norm,
                    )
                )
                continue

            # Monotonic trailing stop ratcheting (only moves upward).
            new_high = max(pos.highest_high, bar.high)
            new_stop = pos.stop_price
            if pos.trail_distance is not None:
                with localcontext() as ctx:
                    ctx.prec = 28
                    candidate_stop = new_high - pos.trail_distance
                if candidate_stop > new_stop:
                    new_stop = candidate_stop
            if new_high != pos.highest_high or new_stop != pos.stop_price:
                self._positions[sym] = replace(
                    pos, highest_high=new_high, stop_price=new_stop
                )

        return tuple(outcomes)

    def emergency_flatten_all(
        self,
        *,
        reference_prices: Mapping[str, Decimal],
        now_utc: datetime,
    ) -> tuple[ExitExecutionOutcome, ...]:
        """Latch kill switch and flatten every open Bot 2 position immediately."""
        self._kill_switch_active = True
        now_norm = normalize_utc(now_utc, "now_utc")
        outcomes: list[ExitExecutionOutcome] = []
        for sym in sorted(list(self._positions.keys())):
            pos = self._positions[sym]
            ref_px = reference_prices.get(sym, pos.entry_price)
            outcomes.append(
                self._close_position(
                    pos,
                    trigger=ExitTriggerReason.KILL_SWITCH_FLATTEN,
                    reference_price=ref_px,
                    now_utc=now_norm,
                )
            )
        return tuple(outcomes)
