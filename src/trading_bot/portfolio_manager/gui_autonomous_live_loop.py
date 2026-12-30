"""Continuous multi-session armed live supervisor (PM-UNATTENDED-3).

Extends the Architecture 147 single-user Windows desktop Portfolio Manager from
one-shot ``prime-live`` to unattended multi-day / multi-week live operation
while preserving every safety invariant:
- Always requires an explicit operator-armed session start (``armed_at_utc``);
  never auto-arms on launch or PC reboot.
- Enforces an expiring arming window (default: **7 days / weekly check-in**,
  configurable ``1–30`` days via ``LiveGraduationPolicy``). When expired,
  disarms cleanly back to ``READ_ONLY_SHADOW`` without engaging the kill switch.
- Persists completed NYSE session dates in an account-namespaced SQLite ledger
  (``continuous-live-sessions.sqlite3``) so PC sleep/wake or restart never
  double-executes the same trading day.
- Runs a read-only pre-open health check ~30 minutes before NYSE open
  (``9:00 AM ET``) to surface OAuth/API/reconciliation issues before the bell.
- Uses bounded pre-dispatch transient retries (``10s -> 30s -> 90s``) for
  read-only network probes/refreshes, and **never** retries once live order
  dispatch begins.
- Runs post-session equity persistence, high-water-mark drawdown circuit
  breaker evaluation, read-only SQLite backup with ``PRAGMA integrity_check``,
  and advisory after-hours AI Research.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from threading import Event, Lock
from typing import Final
from zoneinfo import ZoneInfo

from trading_bot.domain._validation import normalize_utc
from trading_bot.market_calendar.nyse import NYSEMarketCalendar
from trading_bot.portfolio_manager.autonomous_runtime import (
    AutonomousRuntimeError,
    EquityCurveStore,
)
from trading_bot.portfolio_manager.discord_alerts import (
    AlertCategory,
    AlertEvent,
    AlertSeverity,
    DiscordAlertNotifier,
)
from trading_bot.portfolio_manager.gui_auto_refresh import format_countdown
from trading_bot.portfolio_manager.gui_autonomous_loop import (
    DEFAULT_MAX_BACKUPS,
    DEFAULT_MAX_RUN_DIRS,
    DEFAULT_MAX_TRANSIENT_RETRIES,
    DEFAULT_RETRY_BACKOFF_SECONDS,
    is_fatal_auth_or_safety_error,
    run_post_session_maintenance,
)
from trading_bot.portfolio_manager.gui_desktop_ops import DesktopOperationalLogger
from trading_bot.portfolio_manager.gui_preferences import resolve_data_dirs
from trading_bot.portfolio_manager.live_graduation_policy import (
    DEFAULT_WEEKLY_ARMING_VALIDITY_DAYS,
    LiveGraduationPolicy,
    evaluate_arming_expiry,
    evaluate_drawdown_circuit_breaker,
)
from trading_bot.portfolio_manager.research_daemon import (
    LATEST_PIVOT_EVIDENCE_FILENAME,
    ResearchDaemonError,
    run_after_hours_research,
)
from trading_bot.portfolio_manager.supervised_execution import SupervisedExecutionStore
from trading_bot.portfolio_manager.supervised_pilot_cli import (
    DEFAULT_MIN_TRADE_NOTIONAL,
    VALID_STRATEGIES,
)
from trading_bot.portfolio_manager.trading_window import (
    TradingWindowAssessment,
    TradingWindowEvaluator,
)
from trading_bot.portfolio_manager.windows_resilience import (
    WindowsSleepGuard,
    clear_armed_marker,
    write_armed_marker,
)

DEFAULT_PRE_OPEN_CHECK_MINUTES: Final[int] = 30
LIVE_SESSION_LEDGER_FILENAME: Final[str] = "continuous-live-sessions.sqlite3"
_NEW_YORK: Final[ZoneInfo] = ZoneInfo("America/New_York")
_HEX64: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")


class ContinuousLiveError(RuntimeError):
    """Fail-closed error in the continuous armed live supervisor."""


class ContinuousLiveState(StrEnum):
    """Lifecycle states for the unattended multi-session armed live supervisor."""

    STOPPED = "STOPPED"
    WAITING_FOR_OPEN = "WAITING_FOR_OPEN"
    PRE_OPEN_HEALTH_CHECK = "PRE_OPEN_HEALTH_CHECK"
    RUNNING_LIVE_SESSION = "RUNNING_LIVE_SESSION"
    POST_SESSION_MAINTENANCE = "POST_SESSION_MAINTENANCE"
    DISARMED_ARMING_EXPIRED = "DISARMED_ARMING_EXPIRED"
    HALTED_KILL_SWITCH = "HALTED_KILL_SWITCH"
    HALTED_DRAWDOWN_BREAKER = "HALTED_DRAWDOWN_BREAKER"
    HALTED_ERROR = "HALTED_ERROR"


def _default_weekly_policy() -> LiveGraduationPolicy:
    return LiveGraduationPolicy(
        arming_validity_days=DEFAULT_WEEKLY_ARMING_VALIDITY_DAYS
    )


@dataclass(frozen=True, slots=True)
class ContinuousLiveConfig:
    """Validated configuration for continuous multi-session armed live operation."""

    strategy: str = "strategy_k"
    graduation_policy: LiveGraduationPolicy = field(
        default_factory=_default_weekly_policy
    )
    whole_shares_only: bool = False
    min_trade_notional: Decimal = DEFAULT_MIN_TRADE_NOTIONAL
    open_buffer_minutes: int = 5
    close_buffer_minutes: int = 5
    pre_open_check_minutes: int = DEFAULT_PRE_OPEN_CHECK_MINUTES
    poll_interval_seconds: float = 30.0
    max_transient_retries: int = DEFAULT_MAX_TRANSIENT_RETRIES
    retry_backoff_seconds: tuple[float, ...] = DEFAULT_RETRY_BACKOFF_SECONDS
    max_backups: int = DEFAULT_MAX_BACKUPS
    max_run_dirs: int = DEFAULT_MAX_RUN_DIRS
    actor: str = "owner"
    research_cadence: str = "weekly"
    research_weekday: int = 4  # Friday (0=Mon .. 6=Sun)

    def __post_init__(self) -> None:
        if self.strategy not in VALID_STRATEGIES:
            raise ContinuousLiveError(f"UNSUPPORTED_STRATEGY:{self.strategy}")
        if not isinstance(self.graduation_policy, LiveGraduationPolicy):
            raise ContinuousLiveError("INVALID_GRADUATION_POLICY")
        if type(self.whole_shares_only) is not bool:
            raise ContinuousLiveError("INVALID_WHOLE_SHARES_ONLY")
        if (
            not isinstance(self.min_trade_notional, Decimal)
            or not self.min_trade_notional.is_finite()
            or self.min_trade_notional < Decimal("1.00")
            or self.min_trade_notional > self.graduation_policy.max_order_notional_usd
        ):
            raise ContinuousLiveError("INVALID_MIN_TRADE_NOTIONAL")
        if type(self.open_buffer_minutes) is not int or not (
            0 <= self.open_buffer_minutes <= 179
        ):
            raise ContinuousLiveError("INVALID_OPEN_BUFFER_MINUTES")
        if type(self.close_buffer_minutes) is not int or not (
            0 <= self.close_buffer_minutes <= 179
        ):
            raise ContinuousLiveError("INVALID_CLOSE_BUFFER_MINUTES")
        if type(self.pre_open_check_minutes) is not int or not (
            0 <= self.pre_open_check_minutes <= 120
        ):
            raise ContinuousLiveError("INVALID_PRE_OPEN_CHECK_MINUTES")
        if (
            isinstance(self.poll_interval_seconds, bool)
            or not isinstance(self.poll_interval_seconds, (int, float))
            or self.poll_interval_seconds <= 0.0
        ):
            raise ContinuousLiveError("INVALID_POLL_INTERVAL_SECONDS")
        if type(self.max_transient_retries) is not int or not (
            0 <= self.max_transient_retries <= 10
        ):
            raise ContinuousLiveError("INVALID_MAX_TRANSIENT_RETRIES")
        if not self.actor or not self.actor.strip():
            raise ContinuousLiveError("INVALID_ACTOR")
        if self.research_cadence not in ("weekly", "every_session", "disabled"):
            raise ContinuousLiveError(
                f"INVALID_RESEARCH_CADENCE:{self.research_cadence}"
            )
        if type(self.research_weekday) is not int or not (
            0 <= self.research_weekday <= 6
        ):
            raise ContinuousLiveError("INVALID_RESEARCH_WEEKDAY")


@dataclass(frozen=True, slots=True)
class ContinuousLiveSnapshot:
    """Immutable UI-facing snapshot of the continuous armed live supervisor."""

    state: ContinuousLiveState
    armed: bool
    message: str
    sessions_completed: int = 0
    total_orders_placed: int = 0
    last_completed_session: date | None = None
    arming_expires_at_utc: datetime | None = None
    pre_open_health_ok: bool | None = None
    pre_open_checked_session: date | None = None
    next_window_open_utc: datetime | None = None
    seconds_until_open: int | None = None
    last_backup_file_count: int | None = None
    pruned_run_dirs: int = 0
    last_result: Mapping[str, object] | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class CompletedLiveSessionRecord:
    """Durable record of one completed NYSE live session."""

    session_date: date
    completed_at_utc: datetime
    strategy: str
    orders_placed: int
    outcome: str
    reconciliation_clean: bool


class LiveSessionLedgerStore:
    """Account-namespaced SQLite ledger for at-most-once per-session live runs."""

    __slots__ = ("_db_path",)

    def __init__(self, state_root: str | Path, account_fingerprint: str) -> None:
        if (
            not isinstance(account_fingerprint, str)
            or _HEX64.fullmatch(account_fingerprint) is None
        ):
            raise ContinuousLiveError("INVALID_ACCOUNT_FINGERPRINT")
        acct_dir = Path(state_root) / account_fingerprint
        acct_dir.mkdir(parents=True, exist_ok=True)
        self._db_path = acct_dir / LIVE_SESSION_LEDGER_FILENAME
        self._init_schema()

    @property
    def db_path(self) -> Path:
        return self._db_path

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS completed_live_sessions (
                    session_date TEXT PRIMARY KEY,
                    completed_at_utc TEXT NOT NULL,
                    strategy TEXT NOT NULL,
                    orders_placed INTEGER NOT NULL,
                    outcome TEXT NOT NULL,
                    reconciliation_clean INTEGER NOT NULL
                )
                """
            )
            conn.commit()

    def has_completed_session(self, session_date: date) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM completed_live_sessions WHERE session_date = ?",
                (session_date.isoformat(),),
            ).fetchone()
        return row is not None

    def record_completed_session(
        self,
        *,
        session_date: date,
        completed_at_utc: datetime,
        strategy: str,
        orders_placed: int,
        outcome: str,
        reconciliation_clean: bool,
    ) -> CompletedLiveSessionRecord:
        completed = normalize_utc(completed_at_utc, field_name="completed_at_utc")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO completed_live_sessions (
                    session_date,
                    completed_at_utc,
                    strategy,
                    orders_placed,
                    outcome,
                    reconciliation_clean
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    session_date.isoformat(),
                    completed.isoformat(),
                    strategy,
                    int(orders_placed),
                    str(outcome),
                    1 if reconciliation_clean else 0,
                ),
            )
            conn.commit()
        return CompletedLiveSessionRecord(
            session_date=session_date,
            completed_at_utc=completed,
            strategy=strategy,
            orders_placed=int(orders_placed),
            outcome=str(outcome),
            reconciliation_clean=bool(reconciliation_clean),
        )

    def list_sessions(self) -> tuple[CompletedLiveSessionRecord, ...]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT session_date, completed_at_utc, strategy,
                       orders_placed, outcome, reconciliation_clean
                FROM completed_live_sessions
                ORDER BY session_date ASC
                """
            ).fetchall()
        return tuple(
            CompletedLiveSessionRecord(
                session_date=date.fromisoformat(row[0]),
                completed_at_utc=datetime.fromisoformat(row[1]),
                strategy=str(row[2]),
                orders_placed=int(row[3]),
                outcome=str(row[4]),
                reconciliation_clean=bool(row[5]),
            )
            for row in rows
        )


def _optional_decimal(value: object) -> Decimal | None:
    if value is None:
        return None
    try:
        dec = Decimal(str(value))
    except InvalidOperation:
        return None
    return dec if dec.is_finite() else None


class ContinuousLiveController:
    """Fail-closed unattended multi-session armed live supervisor."""

    def __init__(
        self,
        *,
        data_root: str | Path,
        account_fingerprint: str,
        armed_at_utc: datetime,
        config: ContinuousLiveConfig | None = None,
        execute_session_fn: Callable[[date, datetime], Mapping[str, object]],
        pre_open_check_fn: Callable[[datetime], Mapping[str, object] | None]
        | None = None,
        preflight_fn: Callable[[date, datetime], Mapping[str, object] | None]
        | None = None,
        window_assessor: Callable[[datetime], TradingWindowAssessment] | None = None,
        clock: Callable[[], datetime] | None = None,
        on_update: Callable[[ContinuousLiveSnapshot], None] | None = None,
        max_sessions: int | None = None,
        sleep_guard: WindowsSleepGuard | None = None,
        alert_notifier: DiscordAlertNotifier | None = None,
        manage_armed_marker: bool = True,
    ) -> None:
        if (
            not isinstance(account_fingerprint, str)
            or _HEX64.fullmatch(account_fingerprint) is None
        ):
            raise ContinuousLiveError("INVALID_ACCOUNT_FINGERPRINT")
        self._data_root = Path(data_root)
        self._dirs = resolve_data_dirs(self._data_root)
        self._dirs.ensure_exists()
        self._account_fingerprint = account_fingerprint
        self._armed_at_utc = normalize_utc(armed_at_utc, field_name="armed_at_utc")
        self._config = ContinuousLiveConfig() if config is None else config
        self._execute_session_fn = execute_session_fn
        self._pre_open_check_fn = pre_open_check_fn
        self._preflight_fn = preflight_fn
        self._clock = (lambda: datetime.now(UTC)) if clock is None else clock
        self._on_update = on_update
        self._max_sessions = max_sessions
        self._sleep_guard = WindowsSleepGuard() if sleep_guard is None else sleep_guard
        self._alert_notifier = alert_notifier
        self._manage_armed_marker = bool(manage_armed_marker)

        self._exec_store = SupervisedExecutionStore(
            self._dirs.state_dir, account_fingerprint
        )
        self._session_ledger = LiveSessionLedgerStore(
            self._dirs.state_dir, account_fingerprint
        )
        self._equity_store = EquityCurveStore(self._dirs.state_dir, account_fingerprint)
        if window_assessor is None:
            evaluator = TradingWindowEvaluator(
                open_buffer_minutes=self._config.open_buffer_minutes,
                close_buffer_minutes=self._config.close_buffer_minutes,
            )
            self._assess_window = evaluator.evaluate
        else:
            self._assess_window = window_assessor

        self._stop_event = Event()
        self._lock = Lock()
        self._snapshot = ContinuousLiveSnapshot(
            state=ContinuousLiveState.STOPPED,
            armed=False,
            message="Continuous live supervisor stopped.",
        )

    @property
    def snapshot(self) -> ContinuousLiveSnapshot:
        with self._lock:
            return self._snapshot

    def request_stop(self) -> None:
        """Signal the supervisor loop to stop cleanly without placing orders."""
        self._stop_event.set()

    def _publish(self, snapshot: ContinuousLiveSnapshot) -> ContinuousLiveSnapshot:
        with self._lock:
            self._snapshot = snapshot
        if self._on_update is not None:
            self._on_update(snapshot)
        return snapshot

    def _log_ops(
        self,
        event: str,
        message: str,
        *,
        level: str = "INFO",
        at_utc: datetime | None = None,
    ) -> None:
        """Append a fail-soft entry to portfolio_manager.log for Diagnostics."""
        try:
            logger = DesktopOperationalLogger(self._data_root)
            try:
                logger.log(event, message, level=level, at_utc=at_utc)
            finally:
                logger.close()
        except Exception:  # noqa: BLE001
            pass

    def _should_run_research(self, session_date: date) -> bool:
        cadence = self._config.research_cadence
        if cadence == "disabled":
            return False
        if cadence == "every_session":
            return True
        target_weekday = self._config.research_weekday
        if session_date.weekday() == target_weekday:
            return True
        if session_date.weekday() < target_weekday:
            target_date = session_date + timedelta(
                days=target_weekday - session_date.weekday()
            )
            cal = NYSEMarketCalendar()
            target_noon = datetime.combine(
                target_date, time(12, 0), tzinfo=_NEW_YORK
            ).astimezone(UTC)
            if not cal.is_trading_session(target_noon):
                prev_session = cal.previous_session(target_noon).session_date
                if session_date == prev_session:
                    return True
        evidence_path = self._dirs.state_dir / LATEST_PIVOT_EVIDENCE_FILENAME
        return not evidence_path.exists()

    def _emit_alert(
        self,
        *,
        category: AlertCategory,
        severity: AlertSeverity,
        title: str,
        message: str,
    ) -> None:
        if self._alert_notifier is None:
            return
        self._alert_notifier.send_alert(
            AlertEvent(
                category=category,
                severity=severity,
                title=title,
                message=message,
            )
        )

    def _run_with_pre_dispatch_retries(
        self,
        fn: Callable[[], Mapping[str, object] | None],
        *,
        phase_label: str,
        sessions_completed: int,
        total_orders_placed: int,
        last_completed_session: date | None,
        expires_at_utc: datetime,
    ) -> tuple[Mapping[str, object] | None, ContinuousLiveSnapshot | None]:
        """Run a strictly read-only pre-dispatch probe with bounded retries."""
        attempts = 0
        while True:
            if self._stop_event.is_set():
                return None, self._publish(
                    ContinuousLiveSnapshot(
                        state=ContinuousLiveState.STOPPED,
                        armed=False,
                        message=(
                            "Continuous live stopped "
                            f"({sessions_completed} session(s) completed)."
                        ),
                        sessions_completed=sessions_completed,
                        total_orders_placed=total_orders_placed,
                        last_completed_session=last_completed_session,
                        arming_expires_at_utc=expires_at_utc,
                    )
                )
            try:
                return fn(), None
            except Exception as exc:  # noqa: BLE001
                if (
                    is_fatal_auth_or_safety_error(exc)
                    or attempts >= self._config.max_transient_retries
                ):
                    return None, self._publish(
                        ContinuousLiveSnapshot(
                            state=ContinuousLiveState.HALTED_ERROR,
                            armed=False,
                            message=f"{phase_label} failed (halted): {exc}",
                            sessions_completed=sessions_completed,
                            total_orders_placed=total_orders_placed,
                            last_completed_session=last_completed_session,
                            arming_expires_at_utc=expires_at_utc,
                            pre_open_health_ok=(
                                False if "Pre-open" in phase_label else None
                            ),
                            error=str(exc),
                        )
                    )
                backoff_idx = min(attempts, len(self._config.retry_backoff_seconds) - 1)
                delay = (
                    self._config.retry_backoff_seconds[backoff_idx]
                    if self._config.retry_backoff_seconds
                    else 10.0
                )
                attempts += 1
                if self._stop_event.wait(timeout=max(0.01, float(delay))):
                    return None, self._publish(
                        ContinuousLiveSnapshot(
                            state=ContinuousLiveState.STOPPED,
                            armed=False,
                            message=(
                                "Continuous live stopped during retry backoff "
                                f"({sessions_completed} session(s) completed)."
                            ),
                            sessions_completed=sessions_completed,
                            total_orders_placed=total_orders_placed,
                            last_completed_session=last_completed_session,
                            arming_expires_at_utc=expires_at_utc,
                        )
                    )

    def run_forever(self) -> ContinuousLiveSnapshot:
        """Run the multi-session live loop until stopped, expired, or halted."""
        if self._manage_armed_marker:
            write_armed_marker(
                self._data_root,
                armed_at_utc=self._armed_at_utc,
                strategy=self._config.strategy,
                account_fingerprint=self._account_fingerprint,
            )
        try:
            return self._run_loop_body()
        finally:
            self._sleep_guard.release()
            if self._manage_armed_marker:
                clear_armed_marker(self._data_root)

    def _run_loop_body(self) -> ContinuousLiveSnapshot:
        existing = self._session_ledger.list_sessions()
        sessions_completed = 0
        total_orders_placed = 0
        last_completed_session: date | None = (
            existing[-1].session_date if existing else None
        )
        pre_open_checked_session: date | None = None
        pre_open_health_ok: bool | None = None
        last_backup_files: int | None = None
        last_pruned_runs = 0
        last_result: Mapping[str, object] | None = None

        while True:
            now_utc = normalize_utc(self._clock(), field_name="now_utc")
            self._sleep_guard.sync_for_armed_time(now_utc, armed=True)
            expiry = evaluate_arming_expiry(
                armed_at_utc=self._armed_at_utc,
                now_utc=now_utc,
                policy=self._config.graduation_policy,
            )

            if self._stop_event.is_set():
                return self._publish(
                    ContinuousLiveSnapshot(
                        state=ContinuousLiveState.STOPPED,
                        armed=False,
                        message=(
                            "Continuous live stopped "
                            f"({sessions_completed} session(s) completed)."
                        ),
                        sessions_completed=sessions_completed,
                        total_orders_placed=total_orders_placed,
                        last_completed_session=last_completed_session,
                        arming_expires_at_utc=expiry.expires_at_utc,
                        pre_open_health_ok=pre_open_health_ok,
                        pre_open_checked_session=pre_open_checked_session,
                        last_backup_file_count=last_backup_files,
                        pruned_run_dirs=last_pruned_runs,
                        last_result=last_result,
                    )
                )

            ks_state = self._exec_store.kill_switch_state()
            if ks_state.engaged:
                snap = self._publish(
                    ContinuousLiveSnapshot(
                        state=ContinuousLiveState.HALTED_KILL_SWITCH,
                        armed=False,
                        message=(
                            "Continuous live halted: kill switch engaged"
                            f"{f' ({ks_state.reason})' if ks_state.reason else ''}."
                        ),
                        sessions_completed=sessions_completed,
                        total_orders_placed=total_orders_placed,
                        last_completed_session=last_completed_session,
                        arming_expires_at_utc=expiry.expires_at_utc,
                        last_backup_file_count=last_backup_files,
                        pruned_run_dirs=last_pruned_runs,
                        last_result=last_result,
                        error=ks_state.reason or "KILL_SWITCH_ENGAGED",
                    )
                )
                self._emit_alert(
                    category=AlertCategory.CRITICAL_HALT,
                    severity=AlertSeverity.CRITICAL,
                    title="Kill Switch Engaged — Live Loop Halted",
                    message=snap.message,
                )
                return snap

            if self._exec_store.has_ambiguous_hold():
                snap = self._publish(
                    ContinuousLiveSnapshot(
                        state=ContinuousLiveState.HALTED_ERROR,
                        armed=False,
                        message=(
                            "Continuous live halted: ambiguous broker hold active."
                        ),
                        sessions_completed=sessions_completed,
                        total_orders_placed=total_orders_placed,
                        last_completed_session=last_completed_session,
                        arming_expires_at_utc=expiry.expires_at_utc,
                        error="AMBIGUOUS_HOLD_ACTIVE",
                    )
                )
                self._emit_alert(
                    category=AlertCategory.CRITICAL_HALT,
                    severity=AlertSeverity.CRITICAL,
                    title="Ambiguous Broker Hold — Live Loop Halted",
                    message=snap.message,
                )
                return snap

            if expiry.expired:
                snap = self._publish(
                    ContinuousLiveSnapshot(
                        state=ContinuousLiveState.DISARMED_ARMING_EXPIRED,
                        armed=False,
                        message=(
                            "Weekly live arming window expired; disarmed cleanly to "
                            "READ_ONLY_SHADOW (re-confirm to resume live trading)."
                        ),
                        sessions_completed=sessions_completed,
                        total_orders_placed=total_orders_placed,
                        last_completed_session=last_completed_session,
                        arming_expires_at_utc=expiry.expires_at_utc,
                        pre_open_health_ok=pre_open_health_ok,
                        pre_open_checked_session=pre_open_checked_session,
                        last_backup_file_count=last_backup_files,
                        pruned_run_dirs=last_pruned_runs,
                        last_result=last_result,
                    )
                )
                self._log_ops(
                    "CONTINUOUS_LIVE_EXPIRED",
                    snap.message,
                    level="WARNING",
                    at_utc=now_utc,
                )
                self._emit_alert(
                    category=AlertCategory.ARMING_EXPIRY,
                    severity=AlertSeverity.WARNING,
                    title="Weekly Live Arming Expired — Disarmed Cleanly",
                    message=snap.message,
                )
                return snap

            assessment = self._assess_window(now_utc)
            current_session = assessment.session_date

            already_done = current_session is not None and (
                current_session == last_completed_session
                or self._session_ledger.has_completed_session(current_session)
            )
            should_run_now = (
                assessment.is_within_trading_window
                and current_session is not None
                and not already_done
            )

            if not should_run_now:
                next_open = assessment.next_window_open_utc
                seconds_until = (
                    max(0, int((next_open - now_utc).total_seconds()))
                    if next_open is not None
                    else None
                )
                upcoming_session = (
                    next_open.date() if next_open is not None else current_session
                )

                # 30-minute pre-open OAuth/API/reconciliation health check
                if (
                    self._pre_open_check_fn is not None
                    and self._config.pre_open_check_minutes > 0
                    and seconds_until is not None
                    and 0 < seconds_until <= self._config.pre_open_check_minutes * 60
                    and upcoming_session is not None
                    and pre_open_checked_session != upcoming_session
                ):
                    self._publish(
                        ContinuousLiveSnapshot(
                            state=ContinuousLiveState.PRE_OPEN_HEALTH_CHECK,
                            armed=True,
                            message=(
                                f"Running {self._config.pre_open_check_minutes}-min "
                                "pre-open OAuth & reconciliation health check..."
                            ),
                            sessions_completed=sessions_completed,
                            total_orders_placed=total_orders_placed,
                            last_completed_session=last_completed_session,
                            arming_expires_at_utc=expiry.expires_at_utc,
                            next_window_open_utc=next_open,
                            seconds_until_open=seconds_until,
                        )
                    )
                    pre_check_fn = self._pre_open_check_fn
                    _probe, terminal = self._run_with_pre_dispatch_retries(
                        lambda _fn=pre_check_fn, _now=now_utc: _fn(_now),  # type: ignore[misc]
                        phase_label="Pre-open health check",
                        sessions_completed=sessions_completed,
                        total_orders_placed=total_orders_placed,
                        last_completed_session=last_completed_session,
                        expires_at_utc=expiry.expires_at_utc,
                    )
                    if terminal is not None:
                        if terminal.state != ContinuousLiveState.STOPPED:
                            self._emit_alert(
                                category=AlertCategory.PRE_OPEN_WARNING,
                                severity=AlertSeverity.WARNING,
                                title="Pre-Open Health Check Halted",
                                message=terminal.message,
                            )
                        return terminal
                    pre_open_checked_session = upcoming_session
                    pre_open_health_ok = True

                countdown = format_countdown(seconds_until)
                msg = (
                    f"Continuous live armed · session {current_session.isoformat()} "
                    f"completed ({sessions_completed} total); waiting for next open."
                    if (assessment.is_within_trading_window and current_session)
                    else (
                        f"Continuous live armed ({assessment.state.value}): "
                        f"next open in {countdown} · "
                        f"{sessions_completed} session(s) completed."
                    )
                )
                wait_seconds = self._config.poll_interval_seconds
                if seconds_until is not None and seconds_until > 0:
                    wait_seconds = min(wait_seconds, float(seconds_until))

                self._publish(
                    ContinuousLiveSnapshot(
                        state=ContinuousLiveState.WAITING_FOR_OPEN,
                        armed=True,
                        message=msg,
                        sessions_completed=sessions_completed,
                        total_orders_placed=total_orders_placed,
                        last_completed_session=last_completed_session,
                        arming_expires_at_utc=expiry.expires_at_utc,
                        pre_open_health_ok=pre_open_health_ok,
                        pre_open_checked_session=pre_open_checked_session,
                        next_window_open_utc=next_open,
                        seconds_until_open=seconds_until,
                        last_backup_file_count=last_backup_files,
                        pruned_run_dirs=last_pruned_runs,
                        last_result=last_result,
                    )
                )
                if self._stop_event.wait(timeout=max(0.01, wait_seconds)):
                    return self._publish(
                        ContinuousLiveSnapshot(
                            state=ContinuousLiveState.STOPPED,
                            armed=False,
                            message=(
                                "Continuous live stopped "
                                f"({sessions_completed} session(s) completed)."
                            ),
                            sessions_completed=sessions_completed,
                            total_orders_placed=total_orders_placed,
                            last_completed_session=last_completed_session,
                            arming_expires_at_utc=expiry.expires_at_utc,
                            last_backup_file_count=last_backup_files,
                            pruned_run_dirs=last_pruned_runs,
                            last_result=last_result,
                        )
                    )
                continue

            # Optional read-only preflight with bounded transient retries
            assert current_session is not None
            if self._preflight_fn is not None:
                preflight_fn = self._preflight_fn
                _pre, terminal = self._run_with_pre_dispatch_retries(
                    lambda _fn=preflight_fn, _s=current_session, _n=now_utc: _fn(  # type: ignore[misc]
                        _s, _n
                    ),
                    phase_label="Pre-dispatch refresh/preflight",
                    sessions_completed=sessions_completed,
                    total_orders_placed=total_orders_placed,
                    last_completed_session=last_completed_session,
                    expires_at_utc=expiry.expires_at_utc,
                )
                if terminal is not None:
                    return terminal

            # Execute live session ONCE — NEVER retry post-dispatch!
            self._publish(
                ContinuousLiveSnapshot(
                    state=ContinuousLiveState.RUNNING_LIVE_SESSION,
                    armed=True,
                    message=(
                        f"NYSE session {current_session.isoformat()} open — "
                        f"running bounded live session ({self._config.strategy})..."
                    ),
                    sessions_completed=sessions_completed,
                    total_orders_placed=total_orders_placed,
                    last_completed_session=last_completed_session,
                    arming_expires_at_utc=expiry.expires_at_utc,
                    pre_open_health_ok=pre_open_health_ok,
                    pre_open_checked_session=pre_open_checked_session,
                )
            )
            try:
                session_result = self._execute_session_fn(current_session, now_utc)
            except Exception as exc:  # noqa: BLE001
                snap = self._publish(
                    ContinuousLiveSnapshot(
                        state=ContinuousLiveState.HALTED_ERROR,
                        armed=False,
                        message=f"Live session halted (zero auto-retry): {exc}",
                        sessions_completed=sessions_completed,
                        total_orders_placed=total_orders_placed,
                        last_completed_session=last_completed_session,
                        arming_expires_at_utc=expiry.expires_at_utc,
                        error=str(exc),
                    )
                )
                self._log_ops(
                    "CONTINUOUS_LIVE_HALT",
                    snap.message,
                    level="WARNING",
                    at_utc=now_utc,
                )
                self._emit_alert(
                    category=AlertCategory.CRITICAL_HALT,
                    severity=AlertSeverity.CRITICAL,
                    title="Live Session Error — Halted",
                    message=snap.message,
                )
                return snap

            last_result = dict(session_result)
            status_val = str(session_result.get("status", ""))
            orders_placed = int(session_result.get("orders_placed", 0) or 0)
            total_orders_placed += orders_placed
            recon_clean = bool(session_result.get("reconciliation_clean", True))

            if status_val == "HALT_DRAWDOWN_CIRCUIT_BREAKER":
                snap = self._publish(
                    ContinuousLiveSnapshot(
                        state=ContinuousLiveState.HALTED_DRAWDOWN_BREAKER,
                        armed=False,
                        message=(
                            "Continuous live halted: drawdown circuit breaker tripped "
                            f"({session_result.get('reason', '')})."
                        ),
                        sessions_completed=sessions_completed,
                        total_orders_placed=total_orders_placed,
                        last_completed_session=last_completed_session,
                        arming_expires_at_utc=expiry.expires_at_utc,
                        last_result=last_result,
                        error=str(
                            session_result.get(
                                "reason", "DRAWDOWN_CIRCUIT_BREAKER_TRIPPED"
                            )
                        ),
                    )
                )
                self._emit_alert(
                    category=AlertCategory.CRITICAL_HALT,
                    severity=AlertSeverity.CRITICAL,
                    title="Drawdown Circuit Breaker Tripped",
                    message=snap.message,
                )
                return snap

            if (
                status_val == "HALT_KILL_SWITCH"
                or bool(session_result.get("kill_switch_engaged", False))
                or self._exec_store.kill_switch_state().engaged
            ):
                snap = self._publish(
                    ContinuousLiveSnapshot(
                        state=ContinuousLiveState.HALTED_KILL_SWITCH,
                        armed=False,
                        message=(
                            "Continuous live halted: kill switch engaged during "
                            f"session {current_session.isoformat()}."
                        ),
                        sessions_completed=sessions_completed,
                        total_orders_placed=total_orders_placed,
                        last_completed_session=last_completed_session,
                        arming_expires_at_utc=expiry.expires_at_utc,
                        last_result=last_result,
                        error=str(session_result.get("reason", "KILL_SWITCH_ENGAGED")),
                    )
                )
                self._emit_alert(
                    category=AlertCategory.CRITICAL_HALT,
                    severity=AlertSeverity.CRITICAL,
                    title="Kill Switch Engaged During Session",
                    message=snap.message,
                )
                return snap

            # Post-session equity persistence, drawdown check, backup, research
            self._publish(
                ContinuousLiveSnapshot(
                    state=ContinuousLiveState.POST_SESSION_MAINTENANCE,
                    armed=True,
                    message=(
                        f"Session {current_session.isoformat()} complete "
                        f"({orders_placed} order(s)) — persisting equity & backup..."
                    ),
                    sessions_completed=sessions_completed,
                    total_orders_placed=total_orders_placed,
                    last_completed_session=last_completed_session,
                    arming_expires_at_utc=expiry.expires_at_utc,
                    last_result=last_result,
                )
            )
            post_now = normalize_utc(self._clock(), field_name="post_now")
            observed_equity = _optional_decimal(session_result.get("observed_equity"))
            observed_cash = _optional_decimal(session_result.get("observed_cash"))
            bench_sym_raw = session_result.get("benchmark_symbol")
            bench_sym = (
                str(bench_sym_raw).strip()
                if isinstance(bench_sym_raw, str) and bench_sym_raw.strip()
                else None
            )
            bench_close = _optional_decimal(session_result.get("benchmark_close"))
            if bench_sym is None or bench_close is None or bench_close <= Decimal("0"):
                bench_sym = None
                bench_close = None
            if (
                observed_equity is not None
                and observed_equity > Decimal("0")
                and observed_cash is not None
                and observed_cash >= Decimal("0")
            ):
                try:
                    self._equity_store.record_snapshot(
                        observed_at_utc=post_now,
                        session_date=current_session,
                        portfolio_equity=observed_equity,
                        cash=observed_cash,
                        benchmark_symbol=bench_sym,
                        benchmark_close=bench_close,
                    )
                except AutonomousRuntimeError as exc:
                    if "strictly greater than prior snapshot" not in str(exc):
                        raise
                points = self._equity_store.list_points()
                if points:
                    hwm = max(p.portfolio_equity for p in points)
                    cb = evaluate_drawdown_circuit_breaker(
                        current_equity=observed_equity,
                        high_water_mark_equity=hwm,
                        policy=self._config.graduation_policy,
                    )
                    if cb.tripped:
                        self._exec_store.engage_kill_switch(
                            cb.reason, actor=self._config.actor, at=post_now
                        )
                        snap = self._publish(
                            ContinuousLiveSnapshot(
                                state=ContinuousLiveState.HALTED_DRAWDOWN_BREAKER,
                                armed=False,
                                message=(
                                    "Post-session drawdown circuit breaker tripped; "
                                    f"kill switch engaged ({cb.reason})."
                                ),
                                sessions_completed=sessions_completed,
                                total_orders_placed=total_orders_placed,
                                last_completed_session=current_session,
                                arming_expires_at_utc=expiry.expires_at_utc,
                                last_result=last_result,
                                error=cb.reason,
                            )
                        )
                        self._emit_alert(
                            category=AlertCategory.CRITICAL_HALT,
                            severity=AlertSeverity.CRITICAL,
                            title="Post-Session Drawdown Circuit Breaker Tripped",
                            message=snap.message,
                        )
                        return snap

            try:
                maint = run_post_session_maintenance(
                    self._data_root,
                    account_fingerprint=self._account_fingerprint,
                    now_utc=post_now,
                    max_backups=self._config.max_backups,
                    max_run_dirs=self._config.max_run_dirs,
                )
                last_backup_files = maint["backup_file_count"]
                last_pruned_runs = maint["pruned_run_dirs"]
                packet_dir_raw = session_result.get("packet_dir")
                if (
                    self._should_run_research(current_session)
                    and isinstance(packet_dir_raw, (str, Path))
                    and Path(packet_dir_raw).is_dir()
                ):
                    try:
                        research_res = run_after_hours_research(
                            self._data_root,
                            packet_dir=Path(packet_dir_raw),
                            active_strategy=self._config.strategy,
                        )
                        self._log_ops(
                            "WEEKLY_RESEARCH_DONE",
                            (
                                "Advisory challenger review: "
                                f"{research_res.assessment.headline}"
                            ),
                            at_utc=post_now,
                        )
                        if research_res.assessment.pivot_advisory:
                            self._emit_alert(
                                category=AlertCategory.SESSION_SUMMARY,
                                severity=AlertSeverity.INFO,
                                title=(
                                    "Weekly AI Research — "
                                    "Strategy Pivot Candidate (Advisory)"
                                ),
                                message=(
                                    f"{research_res.assessment.headline} "
                                    "(Advisory only — active strategy unchanged.)"
                                ),
                            )
                    except ResearchDaemonError:
                        pass
            except Exception as exc:  # noqa: BLE001
                return self._publish(
                    ContinuousLiveSnapshot(
                        state=ContinuousLiveState.HALTED_ERROR,
                        armed=False,
                        message=f"Post-session backup/maintenance failed: {exc}",
                        sessions_completed=sessions_completed,
                        total_orders_placed=total_orders_placed,
                        last_completed_session=last_completed_session,
                        arming_expires_at_utc=expiry.expires_at_utc,
                        last_result=last_result,
                        error=str(exc),
                    )
                )

            self._session_ledger.record_completed_session(
                session_date=current_session,
                completed_at_utc=post_now,
                strategy=self._config.strategy,
                orders_placed=orders_placed,
                outcome=status_val or "COMPLETED",
                reconciliation_clean=recon_clean,
            )
            sessions_completed += 1
            last_completed_session = current_session

            blocked_leg_count = int(session_result.get("blocked_leg_count", 0) or 0)
            raw_blocked_reasons = session_result.get("blocked_leg_reasons")
            blocked_reasons = (
                [str(item) for item in raw_blocked_reasons]
                if isinstance(raw_blocked_reasons, (list, tuple))
                else []
            )
            blocked_suffix = (
                f", {blocked_leg_count} order(s) BLOCKED "
                f"[{', '.join(blocked_reasons) or 'RISK_BLOCKED'}]"
                if orders_placed == 0 and blocked_leg_count > 0
                else ""
            )

            done_snapshot = self._publish(
                ContinuousLiveSnapshot(
                    state=ContinuousLiveState.WAITING_FOR_OPEN,
                    armed=True,
                    message=(
                        "Continuous live completed session "
                        f"{current_session.isoformat()} "
                        f"({sessions_completed} total, {orders_placed} order(s)"
                        f"{blocked_suffix}, "
                        f"backup verified [{last_backup_files} DB(s)])."
                    ),
                    sessions_completed=sessions_completed,
                    total_orders_placed=total_orders_placed,
                    last_completed_session=last_completed_session,
                    arming_expires_at_utc=expiry.expires_at_utc,
                    pre_open_health_ok=pre_open_health_ok,
                    pre_open_checked_session=pre_open_checked_session,
                    last_backup_file_count=last_backup_files,
                    pruned_run_dirs=last_pruned_runs,
                    last_result=last_result,
                )
            )
            has_blocked_orders = orders_placed == 0 and blocked_leg_count > 0
            self._log_ops(
                (
                    "CONTINUOUS_LIVE_BLOCKED_ORDERS"
                    if has_blocked_orders
                    else "CONTINUOUS_LIVE_SESSION_DONE"
                ),
                done_snapshot.message,
                level="WARNING" if has_blocked_orders else "INFO",
                at_utc=post_now,
            )
            self._emit_alert(
                category=AlertCategory.SESSION_SUMMARY,
                severity=(
                    AlertSeverity.WARNING if has_blocked_orders else AlertSeverity.INFO
                ),
                title=(
                    f"Session {current_session.isoformat()} Completed (Orders Blocked)"
                    if has_blocked_orders
                    else f"Session {current_session.isoformat()} Completed"
                ),
                message=done_snapshot.message,
            )
            if (
                self._max_sessions is not None
                and sessions_completed >= self._max_sessions
            ):
                return done_snapshot


__all__ = [
    "CompletedLiveSessionRecord",
    "ContinuousLiveConfig",
    "ContinuousLiveController",
    "ContinuousLiveError",
    "ContinuousLiveSnapshot",
    "ContinuousLiveState",
    "DEFAULT_PRE_OPEN_CHECK_MINUTES",
    "LIVE_SESSION_LEDGER_FILENAME",
    "LiveSessionLedgerStore",
]
