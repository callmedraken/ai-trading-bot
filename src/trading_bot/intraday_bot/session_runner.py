"""Bot 2 end-to-end shadow & live session orchestrator.

Wires together:
- ``LiveMinuteFeedCoordinator`` + ``LiveSignalEngine`` (Phase 3)
- ``IntradayRiskEngine`` + ``IntradayExecutionCoordinator`` (Phase 4)
- ``IntradayStateStore`` (Phase 5 SQLite WAL persistence)
- Optional ``IntradayAlertSinkProtocol`` (Phase 6 ``[BOT 2 INTRADAY]`` alerts)

Defaults to disarmed ``ExecutionMode.READ_ONLY_SHADOW``. Persists kill-switch
latches across restarts. Completely isolated from Bot 1
(``src/trading_bot/portfolio_manager/``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal, localcontext
from typing import Final, Protocol

from trading_bot.domain._validation import normalize_utc
from trading_bot.experiments.arch153_intraday_universe import SparseMinuteBar
from trading_bot.intraday_bot.execution_engine import (
    EntryExecutionOutcome,
    ExecutionMode,
    ExitExecutionOutcome,
    IntradayExecutionCoordinator,
)
from trading_bot.intraday_bot.market_feed import (
    FeedHealthState,
    LiveMinuteFeedCoordinator,
    RobinhoodQuoteSnapshot,
)
from trading_bot.intraday_bot.risk_engine import Bot2AccountSnapshot
from trading_bot.intraday_bot.signal_engine import (
    LiveSignalEngine,
    SignalEvaluationAudit,
)
from trading_bot.intraday_bot.state_store import (
    BurnInSessionSummary,
    IntradayStateStore,
)

_ZERO: Final[Decimal] = Decimal("0")
_DEFAULT_MAX_PARITY_DRIFT_BPS: Final[Decimal] = Decimal("5")


class IntradaySessionRunnerError(RuntimeError):
    """Fail-closed orchestration error in Bot 2 session runner."""


class IntradayAlertSinkProtocol(Protocol):
    """Injectable alert sink (implemented by Phase 6 Discord notifier)."""

    def emit(
        self,
        *,
        event_type: str,
        severity: str,
        summary: str,
        details: Mapping[str, str] | None = None,
    ) -> bool: ...


@dataclass(frozen=True, slots=True)
class MinuteStepReport:
    """Complete auditable output of one orchestrated Bot 2 1-minute cycle."""

    session_date: date
    timestamp_utc: datetime
    health_state: FeedHealthState
    signal_audit: SignalEvaluationAudit
    entry_outcomes: tuple[EntryExecutionOutcome, ...]
    exit_outcomes: tuple[ExitExecutionOutcome, ...]
    open_position_count: int
    realized_session_pnl_usd: Decimal
    kill_switch_active: bool


class IntradaySessionRunner:
    """Orchestrates one Bot 2 intraday session with durable SQLite auditing."""

    def __init__(
        self,
        *,
        feed: LiveMinuteFeedCoordinator,
        signal_engine: LiveSignalEngine,
        execution: IntradayExecutionCoordinator,
        state_store: IntradayStateStore,
        alert_sink: IntradayAlertSinkProtocol | None = None,
        max_parity_drift_bps: Decimal = _DEFAULT_MAX_PARITY_DRIFT_BPS,
    ) -> None:
        self._feed = feed
        self._signal_engine = signal_engine
        self._execution = execution
        self._store = state_store
        self._alerts = alert_sink
        self._max_parity_drift_bps = max_parity_drift_bps

        # Restore durable kill-switch latch across restarts.
        latched, _ = self._store.get_kill_switch_latched()
        if latched:
            self._execution.activate_kill_switch()

        self._active_session_date: date | None = None
        self._opens_at_utc: datetime | None = None
        self._closes_at_utc: datetime | None = None
        self._bars_processed: int = 0
        self._backfilled_minutes: int = 0
        self._unhealed_gap_minutes: int = 0
        self._raw_signals: int = 0
        self._approved_intents: int = 0
        self._rejected_signals: int = 0
        self._entries_executed: int = 0
        self._exits_executed: int = 0
        self._kill_switch_triggered_in_session: bool = latched

    @property
    def execution_mode(self) -> ExecutionMode:
        return self._execution.mode

    @property
    def active_session_date(self) -> date | None:
        return self._active_session_date

    @property
    def closes_at_utc(self) -> datetime | None:
        return self._closes_at_utc

    def _notify(
        self,
        event_type: str,
        severity: str,
        summary: str,
        details: Mapping[str, str] | None = None,
    ) -> None:
        if self._alerts is not None:
            self._alerts.emit(
                event_type=event_type,
                severity=severity,
                summary=summary,
                details=details,
            )

    def start_session(
        self,
        session_date: date,
        *,
        now_utc: datetime,
        opens_at_utc: datetime | None = None,
        closes_at_utc: datetime | None = None,
    ) -> tuple[datetime, datetime]:
        """Start a regular XNYS session across feed, strategy, and SQLite store."""
        o_utc, c_utc = self._signal_engine.start_live_session(
            session_date, opens_at_utc=opens_at_utc, closes_at_utc=closes_at_utc
        )
        self._active_session_date = session_date
        self._opens_at_utc = o_utc
        self._closes_at_utc = c_utc
        self._bars_processed = 0
        self._backfilled_minutes = 0
        self._unhealed_gap_minutes = 0
        self._raw_signals = 0
        self._approved_intents = 0
        self._rejected_signals = 0
        self._entries_executed = 0
        self._exits_executed = 0
        self._kill_switch_triggered_in_session = self._execution.kill_switch_active

        self._store.record_session_start(
            session_date=session_date,
            execution_mode=self._execution.mode,
            spec_id=self._signal_engine.spec.spec_id,
            spec_sha256=self._signal_engine.spec_sha256,
            opens_at_utc=o_utc,
            closes_at_utc=c_utc,
            started_at_utc=now_utc,
        )
        self._notify(
            "SESSION_START",
            "INFO",
            (
                f"Session {session_date.isoformat()} started "
                f"({self._execution.mode.value})"
            ),
            {
                "spec_id": self._signal_engine.spec.spec_id,
                "opens_at_utc": o_utc.isoformat(),
                "closes_at_utc": c_utc.isoformat(),
            },
        )
        return o_utc, c_utc

    def process_minute(
        self,
        *,
        timestamp_utc: datetime,
        bars_by_symbol: Mapping[str, SparseMinuteBar],
        quotes_by_symbol: Mapping[str, RobinhoodQuoteSnapshot],
        account: Bot2AccountSnapshot,
        now_utc: datetime,
    ) -> MinuteStepReport:
        """Execute one full 1-minute cycle: brackets -> signals -> entries -> store."""
        if self._active_session_date is None or self._closes_at_utc is None:
            raise IntradaySessionRunnerError("SESSION_NOT_STARTED")

        ts_norm = normalize_utc(timestamp_utc, "timestamp_utc")
        now_norm = normalize_utc(now_utc, "now_utc")
        s_date = self._active_session_date

        # 1. Evaluate open positions (brackets, trailing stop, EOD & kill switch).
        exit_outcomes = self._execution.evaluate_open_positions(
            bars_by_symbol=bars_by_symbol,
            closes_at_utc=self._closes_at_utc,
            now_utc=now_norm,
        )
        for ex in exit_outcomes:
            self._store.record_exit(outcome=ex)
            self._exits_executed += 1
            self._notify(
                "POSITION_EXIT",
                "WARNING"
                if "EMERGENCY" in ex.trigger.value or "KILL" in ex.trigger.value
                else "INFO",
                f"Exit {ex.symbol} ({ex.trigger.value}) PnL={ex.realized_pnl_usd}",
                {
                    "intent_id": ex.intent_id,
                    "exit_price": format(ex.exit_price, "f"),
                    "shadow_only": str(ex.shadow_only),
                },
            )

        # 2. Run causal signal engine over live 1-minute bar frame.
        audit = self._signal_engine.process_live_minute(
            timestamp_utc=ts_norm,
            bars_by_symbol=bars_by_symbol,
            open_symbols=self._execution.open_symbols,
            quotes_by_symbol=quotes_by_symbol,
            now_utc=now_norm,
        )
        self._store.record_signal_audit(session_date=s_date, audit=audit)
        self._bars_processed += 1
        self._backfilled_minutes += audit.backfilled_minutes
        self._unhealed_gap_minutes += audit.unhealed_gap_minutes
        self._raw_signals += audit.raw_signal_count
        self._approved_intents += len(audit.approved_intents)
        self._rejected_signals += len(audit.rejected_signals)

        if audit.health_state in (
            FeedHealthState.DEGRADED_STALE,
            FeedHealthState.HALTED_FAIL_CLOSED,
        ):
            self._notify(
                "FEED_DEGRADED",
                "CRITICAL",
                f"Market feed health is {audit.health_state.value}",
                {
                    "unhealed_gap_minutes": str(audit.unhealed_gap_minutes),
                    "timestamp_utc": ts_norm.isoformat(),
                },
            )

        # 3. Submit approved entry intents through risk & execution coordinator.
        entry_outcomes: list[EntryExecutionOutcome] = []
        for intent in audit.approved_intents:
            with localcontext() as ctx:
                ctx.prec = 28
                open_notional = sum(
                    (p.entry_price * p.quantity)
                    for p in self._execution.open_positions.values()
                )
            eff_account = replace(
                account,
                open_positions_notional_usd=open_notional,
                realized_session_pnl_usd=self._execution.realized_session_pnl,
                trades_executed_today=self._execution.trades_executed_today,
                kill_switch_active=(
                    account.kill_switch_active or self._execution.kill_switch_active
                ),
            )
            outcome = self._execution.submit_entry_intent(
                intent=intent,
                account=eff_account,
                closes_at_utc=self._closes_at_utc,
                now_utc=now_norm,
            )
            entry_outcomes.append(outcome)
            if outcome.executed:
                self._store.record_entry(session_date=s_date, outcome=outcome)
                self._entries_executed += 1
                self._notify(
                    "POSITION_ENTRY",
                    "INFO",
                    f"Entry {outcome.symbol} ({outcome.reason})",
                    {
                        "intent_id": outcome.intent_id,
                        "shadow_only": str(outcome.shadow_only),
                    },
                )
            elif outcome.reason == "DAILY_LOSS_BREAKER_TRIPPED":
                self._notify(
                    "DAILY_LOSS_BREAKER",
                    "CRITICAL",
                    f"Daily loss breaker blocked entry for {outcome.symbol}",
                    {"realized_pnl_usd": format(self._execution.realized_session_pnl)},
                )

        return MinuteStepReport(
            session_date=s_date,
            timestamp_utc=ts_norm,
            health_state=audit.health_state,
            signal_audit=audit,
            entry_outcomes=tuple(entry_outcomes),
            exit_outcomes=exit_outcomes,
            open_position_count=len(self._execution.open_positions),
            realized_session_pnl_usd=self._execution.realized_session_pnl,
            kill_switch_active=self._execution.kill_switch_active,
        )

    def trigger_kill_switch(
        self,
        *,
        reason: str,
        reference_prices: Mapping[str, Decimal],
        now_utc: datetime,
    ) -> tuple[ExitExecutionOutcome, ...]:
        """Durably latch Bot 2 kill switch and flatten all open Bot 2 positions."""
        now_norm = normalize_utc(now_utc, "now_utc")
        self._kill_switch_triggered_in_session = True
        self._store.set_kill_switch_latched(True, reason=reason, now_utc=now_norm)
        exits = self._execution.emergency_flatten_all(
            reference_prices=reference_prices,
            now_utc=now_norm,
        )
        for ex in exits:
            self._store.record_exit(outcome=ex)
            self._exits_executed += 1
        self._notify(
            "KILL_SWITCH_LATCHED",
            "CRITICAL",
            f"Bot 2 kill switch latched: {reason} (flattened {len(exits)} positions)",
            {"reason": reason, "flattened_count": str(len(exits))},
        )
        return exits

    def close_session(
        self,
        *,
        now_utc: datetime,
        parity_drift_bps: Decimal | None = None,
        notes: str = "",
    ) -> BurnInSessionSummary:
        """Finalize session metrics, verify EOD flat status, and persist summary."""
        if self._active_session_date is None:
            raise IntradaySessionRunnerError("SESSION_NOT_STARTED")
        s_date = self._active_session_date
        eod_flat = len(self._execution.open_positions) == 0
        drift_ok = (
            parity_drift_bps is None or parity_drift_bps <= self._max_parity_drift_bps
        )
        clean = (
            eod_flat
            and self._unhealed_gap_minutes == 0
            and not self._kill_switch_triggered_in_session
            and drift_ok
        )
        summary = self._store.record_session_close(
            session_date=s_date,
            closed_at_utc=now_utc,
            bars_processed=self._bars_processed,
            backfilled_minutes=self._backfilled_minutes,
            unhealed_gap_minutes=self._unhealed_gap_minutes,
            raw_signals=self._raw_signals,
            approved_intents=self._approved_intents,
            rejected_signals=self._rejected_signals,
            entries_executed=self._entries_executed,
            exits_executed=self._exits_executed,
            realized_pnl_usd=self._execution.realized_session_pnl,
            eod_flat_verified=eod_flat,
            kill_switch_triggered=self._kill_switch_triggered_in_session,
            parity_drift_bps=parity_drift_bps,
            clean_session=clean,
            notes=notes,
        )
        self._notify(
            "SESSION_CLOSE",
            "INFO" if clean else "WARNING",
            f"Session {s_date.isoformat()} closed (clean={clean}, "
            f"PnL={summary.realized_pnl_usd})",
            {
                "eod_flat_verified": str(eod_flat),
                "unhealed_gap_minutes": str(self._unhealed_gap_minutes),
                "entries": str(self._entries_executed),
                "exits": str(self._exits_executed),
            },
        )
        self._active_session_date = None
        return summary
