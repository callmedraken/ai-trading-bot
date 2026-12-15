"""Continuous multi-session shadow supervisor, equity persistence, and backups.

Implements Phase 1 (``PM-AUTONOMOUS-LOOP-Q1``) of the Architecture 147
long-running desktop Portfolio Manager:
- Continuous multi-session read-only shadow loop (User Start -> unattended
  multi-day/multi-month operation -> User Stop) with strict per-session
  deduplication across PC sleep/wake and restarts.
- Fail-closed halt on durable kill switch, auth/OAuth errors, or reconciliation
  blockers, with bounded exponential backoff only for transient network errors.
- Automatic persistence of live shadow observations into account-namespaced
  ``EquityCurveStore`` SQLite so the Overview performance chart populates
  automatically over time.
- Automatic post-session read-only SQLite backups (with ``PRAGMA integrity_check``)
  and bounded retention pruning of old ``backups/`` and ``runs/`` directories.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from threading import Event, Lock
from typing import Final
from uuid import uuid4

from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio_manager.autonomous_runtime import (
    AutonomousRuntimeError,
    EquityCurvePoint,
    EquityCurveStore,
    verify_state_backup_integrity,
)
from trading_bot.portfolio_manager.gui_auto_refresh import (
    AutoRefreshResult,
    format_countdown,
)
from trading_bot.portfolio_manager.gui_preferences import resolve_data_dirs
from trading_bot.portfolio_manager.research_daemon import (
    ResearchDaemonError,
    run_after_hours_research,
)
from trading_bot.portfolio_manager.supervised_execution import SupervisedExecutionStore
from trading_bot.portfolio_manager.trading_window import (
    TradingWindowAssessment,
    TradingWindowEvaluator,
)

DEFAULT_MAX_BACKUPS: Final[int] = 30
DEFAULT_MAX_RUN_DIRS: Final[int] = 30
DEFAULT_MAX_TRANSIENT_RETRIES: Final[int] = 3
DEFAULT_RETRY_BACKOFF_SECONDS: Final[tuple[float, ...]] = (10.0, 30.0, 90.0)
_HEX64: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_FATAL_ERROR_TOKENS: Final[tuple[str, ...]] = (
    "401",
    "403",
    "UNAUTHORIZED",
    "FORBIDDEN",
    "EXPIRED",
    "OAUTH",
    "KILL_SWITCH",
    "KILL SWITCH",
    "RECONCILIATION",
    "FINGERPRINT",
    "NONZERO_ORDERS",
)


class ContinuousLoopError(RuntimeError):
    """Fail-closed error in the continuous shadow supervisor."""


class ContinuousLoopState(StrEnum):
    """Lifecycle states for the unattended multi-session shadow supervisor."""

    STOPPED = "STOPPED"
    WAITING_FOR_OPEN = "WAITING_FOR_OPEN"
    RUNNING_SESSION = "RUNNING_SESSION"
    POST_CLOSE_MAINTENANCE = "POST_CLOSE_MAINTENANCE"
    HALTED_KILL_SWITCH = "HALTED_KILL_SWITCH"
    HALTED_ERROR = "HALTED_ERROR"


@dataclass(frozen=True, slots=True)
class ContinuousLoopSnapshot:
    """Immutable UI-facing snapshot of the continuous shadow supervisor."""

    state: ContinuousLoopState
    message: str
    sessions_completed: int = 0
    last_completed_session: date | None = None
    next_window_open_utc: datetime | None = None
    seconds_until_open: int | None = None
    latest_refresh: AutoRefreshResult | None = None
    last_backup_file_count: int | None = None
    pruned_run_dirs: int = 0
    consecutive_errors: int = 0
    error: str | None = None


def is_fatal_auth_or_safety_error(exc: BaseException) -> bool:
    """Return True if ``exc`` must halt immediately without transient retries."""
    text = f"{type(exc).__name__}: {exc}".upper()
    return any(token in text for token in _FATAL_ERROR_TOKENS)


def _extract_spy_benchmark_price(observation_file: Path) -> Decimal | None:
    """Extract a positive SPY quote price from a shadow observation JSON file."""
    if not observation_file.exists() or not observation_file.is_file():
        return None
    try:
        payload = json.loads(observation_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    quotes = payload.get("quotes")
    if isinstance(quotes, dict):
        raw = quotes.get("SPY")
        if isinstance(raw, dict):
            for key in ("last_trade_price", "price", "bid_price", "ask_price"):
                val = raw.get(key)
                if val is not None:
                    try:
                        dec = Decimal(str(val))
                        if dec.is_finite() and dec > 0:
                            return dec
                    except InvalidOperation:
                        continue
        elif raw is not None:
            try:
                dec = Decimal(str(raw))
                if dec.is_finite() and dec > 0:
                    return dec
            except InvalidOperation:
                return None
    elif isinstance(quotes, list):
        for item in quotes:
            if not isinstance(item, dict):
                continue
            if str(item.get("symbol", "")).upper() != "SPY":
                continue
            for key in ("last_trade_price", "price", "bid_price", "ask_price"):
                val = item.get(key)
                if val is not None:
                    try:
                        dec = Decimal(str(val))
                        if dec.is_finite() and dec > 0:
                            return dec
                    except InvalidOperation:
                        continue
    return None


def _parse_session_date(raw_session: str, fallback_utc: datetime) -> date:
    try:
        return date.fromisoformat(raw_session)
    except ValueError:
        return fallback_utc.date()


def _extract_equity_and_cash_from_observation_file(
    observation_file: Path,
) -> tuple[Decimal | None, Decimal | None]:
    """Fallback equity/cash reader when service snapshot has not observed yet."""
    if not observation_file.exists() or not observation_file.is_file():
        return None, None
    try:
        payload = json.loads(observation_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None
    if not isinstance(payload, dict):
        return None, None
    portfolio_data = payload.get("portfolio_payload")
    if isinstance(portfolio_data, dict) and isinstance(
        portfolio_data.get("data"), dict
    ):
        portfolio_data = portfolio_data["data"]
    if not isinstance(portfolio_data, dict):
        return None, None

    def _dec(raw: object) -> Decimal | None:
        if raw is None or isinstance(raw, bool):
            return None
        try:
            val = Decimal(str(raw))
        except InvalidOperation:
            return None
        return val if val.is_finite() else None

    equity = (
        _dec(portfolio_data.get("equity"))
        or _dec(portfolio_data.get("market_value"))
        or _dec(portfolio_data.get("last_core_equity"))
    )
    cash = (
        _dec(portfolio_data.get("cash"))
        or _dec(portfolio_data.get("portfolio_cash"))
        or _dec(portfolio_data.get("buying_power"))
    )
    if cash is None and equity is not None:
        # Check accounts payload for cash/buying_power if portfolio_payload omitted it
        acct_payload = payload.get("account_payload")
        if isinstance(acct_payload, dict) and isinstance(
            acct_payload.get("data"), dict
        ):
            accounts = acct_payload["data"].get("accounts")
            if isinstance(accounts, list):
                for acct in accounts:
                    if isinstance(acct, dict) and acct.get("agentic_allowed") is True:
                        cash = (
                            _dec(acct.get("cash"))
                            or _dec(acct.get("portfolio_cash"))
                            or _dec(acct.get("buying_power"))
                        )
                        break
    return equity, cash


def record_shadow_equity_point(
    data_root: str | Path,
    result: AutoRefreshResult,
) -> tuple[EquityCurvePoint, ...]:
    """Persist one live shadow observation into ``EquityCurveStore`` if valid.

    Returns the full persisted equity curve for the account (or ``()`` if the
    account fingerprint or equity values are unavailable).
    """
    fingerprint = result.account_fingerprint
    if _HEX64.fullmatch(fingerprint) is None:
        return ()
    dirs = resolve_data_dirs(data_root)
    dirs.ensure_exists()
    store = EquityCurveStore(dirs.state_dir, fingerprint)

    snapshot = result.service.snapshot()
    obs = snapshot.observation
    if obs is not None:
        equity = (
            obs.broker_reported_equity
            if obs.broker_reported_equity is not None
            else obs.locally_computed_equity
        )
        cash = obs.cash
    else:
        equity, cash = _extract_equity_and_cash_from_observation_file(
            result.observation_file
        )
    if equity is None or equity <= Decimal("0") or cash is None or cash < Decimal("0"):
        return store.list_points()

    session_date = _parse_session_date(
        result.valuation_session, result.refreshed_at_utc
    )
    spy_price = _extract_spy_benchmark_price(result.observation_file)
    benchmark_symbol = "SPY" if spy_price is not None else None

    try:
        store.record_snapshot(
            observed_at_utc=result.refreshed_at_utc,
            session_date=session_date,
            portfolio_equity=equity,
            cash=cash,
            benchmark_symbol=benchmark_symbol,
            benchmark_close=spy_price,
        )
    except AutonomousRuntimeError as exc:
        # Non-monotonic duplicate timestamp on immediate re-read: preserve existing.
        if "strictly greater than prior snapshot" not in str(exc):
            raise
    return store.list_points()


def load_persisted_equity_curve(
    data_root: str | Path,
    account_fingerprint: str,
) -> tuple[EquityCurvePoint, ...]:
    """Read-only load of persisted equity curve points for ``account_fingerprint``."""
    if (
        not isinstance(account_fingerprint, str)
        or _HEX64.fullmatch(account_fingerprint) is None
    ):
        return ()
    dirs = resolve_data_dirs(data_root)
    store = EquityCurveStore(dirs.state_dir, account_fingerprint)
    try:
        return store.list_points()
    except AutonomousRuntimeError:
        return ()


def _prune_oldest_subdirs(
    parent: Path,
    *,
    prefix: str,
    keep_count: int,
) -> int:
    """Safely prune oldest non-symlink subdirectories matching ``prefix``."""
    if keep_count < 1 or not parent.exists() or not parent.is_dir():
        return 0
    candidates = [
        entry
        for entry in parent.iterdir()
        if entry.is_dir() and not entry.is_symlink() and entry.name.startswith(prefix)
    ]
    if len(candidates) <= keep_count:
        return 0
    candidates.sort(key=lambda item: (item.stat().st_mtime_ns, item.name))
    to_remove = candidates[: len(candidates) - keep_count]
    removed = 0
    for entry in to_remove:
        shutil.rmtree(entry)
        removed += 1
    return removed


def run_post_session_maintenance(
    data_root: str | Path,
    *,
    account_fingerprint: str | None = None,
    now_utc: datetime | None = None,
    max_backups: int = DEFAULT_MAX_BACKUPS,
    max_run_dirs: int = DEFAULT_MAX_RUN_DIRS,
) -> dict[str, int]:
    """Run read-only SQLite backup + integrity check and bounded disk retention."""
    dirs = resolve_data_dirs(data_root)
    dirs.ensure_exists()
    ts = normalize_utc(
        datetime.now(UTC) if now_utc is None else now_utc,
        field_name="now_utc",
    )

    backup_file_count = 0
    if (
        isinstance(account_fingerprint, str)
        and _HEX64.fullmatch(account_fingerprint) is not None
        and (dirs.state_dir / account_fingerprint).is_dir()
    ):
        stamp = ts.strftime("%Y%m%dT%H%M%SZ")
        backup_dir = dirs.backups_dir / f"backup-{stamp}-{uuid4().hex[:8]}"
        manifest = verify_state_backup_integrity(
            state_root=dirs.state_dir,
            account_fingerprint=account_fingerprint,
            backup_dir=backup_dir,
        )
        backup_file_count = int(manifest.get("file_count", 0))

    pruned_backups = _prune_oldest_subdirs(
        dirs.backups_dir, prefix="backup-", keep_count=max_backups
    )
    pruned_run_dirs = _prune_oldest_subdirs(
        dirs.runs_dir, prefix="shadow-refresh-", keep_count=max_run_dirs
    )
    return {
        "backup_file_count": backup_file_count,
        "pruned_backups": pruned_backups,
        "pruned_run_dirs": pruned_run_dirs,
    }


def _check_durable_kill_switch(data_root: str | Path) -> tuple[bool, str | None]:
    """Check if any supervised execution store has its kill switch engaged."""
    dirs = resolve_data_dirs(data_root)
    if not dirs.state_dir.exists() or not dirs.state_dir.is_dir():
        return False, None
    for child in sorted(dirs.state_dir.iterdir(), key=lambda p: p.name):
        if not child.is_dir() or child.is_symlink():
            continue
        if _HEX64.fullmatch(child.name) is None:
            continue
        db_path = child / "supervised-execution.sqlite3"
        if not db_path.exists():
            continue
        try:
            store = SupervisedExecutionStore(dirs.state_dir, child.name)
            state = store.kill_switch_state()
            if state.engaged:
                return True, state.reason
        except Exception:  # noqa: BLE001
            # Fail closed if a supervised execution store cannot be read.
            return True, "SUPERVISED_STORE_UNREADABLE"
    return False, None


class ContinuousShadowController:
    """Multi-session unattended read-only shadow supervisor (Architecture 147).

    Runs continuously from User Start until User Stop (or fail-closed halt):
    - Never places live or paper orders (``orders_placed == 0`` enforced).
    - Sleeps cleanly outside NYSE trading hours and deduplicates sessions so
      each NYSE session executes at most once even across PC sleep/wake.
    - Persists live equity points to ``EquityCurveStore`` and runs post-session
      SQLite backups + bounded disk retention after each completed session.
    """

    def __init__(
        self,
        *,
        data_root: str | Path,
        refresh_fn: Callable[[], AutoRefreshResult],
        open_buffer_minutes: int = 5,
        close_buffer_minutes: int = 5,
        poll_interval_seconds: float = 30.0,
        max_transient_retries: int = DEFAULT_MAX_TRANSIENT_RETRIES,
        retry_backoff_seconds: tuple[float, ...] = DEFAULT_RETRY_BACKOFF_SECONDS,
        max_backups: int = DEFAULT_MAX_BACKUPS,
        max_run_dirs: int = DEFAULT_MAX_RUN_DIRS,
        clock: Callable[[], datetime] | None = None,
        kill_switch_checker: Callable[[], tuple[bool, str | None]] | None = None,
        on_update: Callable[[ContinuousLoopSnapshot], None] | None = None,
        max_sessions: int | None = None,
        active_strategy: str = "low_turn_dual_trend",
    ) -> None:
        self._data_root = Path(data_root)
        self._active_strategy = str(active_strategy)
        self._refresh_fn = refresh_fn
        self._evaluator = TradingWindowEvaluator(
            open_buffer_minutes=open_buffer_minutes,
            close_buffer_minutes=close_buffer_minutes,
        )
        self._poll_interval_seconds = float(poll_interval_seconds)
        self._max_transient_retries = max(0, int(max_transient_retries))
        self._retry_backoff_seconds = tuple(float(x) for x in retry_backoff_seconds)
        self._max_backups = int(max_backups)
        self._max_run_dirs = int(max_run_dirs)
        self._clock = (lambda: datetime.now(UTC)) if clock is None else clock
        self._kill_switch_checker = (
            (lambda: _check_durable_kill_switch(self._data_root))
            if kill_switch_checker is None
            else kill_switch_checker
        )
        self._on_update = on_update
        self._max_sessions = max_sessions
        self._stop_event = Event()
        self._lock = Lock()
        self._snapshot = ContinuousLoopSnapshot(
            state=ContinuousLoopState.STOPPED,
            message="Continuous shadow supervisor stopped.",
        )

    def snapshot(self) -> ContinuousLoopSnapshot:
        with self._lock:
            return self._snapshot

    def stop(self) -> None:
        self._stop_event.set()

    def _publish(self, snapshot: ContinuousLoopSnapshot) -> ContinuousLoopSnapshot:
        with self._lock:
            self._snapshot = snapshot
        if self._on_update is not None:
            self._on_update(snapshot)
        return snapshot

    def _assess_window(self, now_utc: datetime) -> TradingWindowAssessment:
        return self._evaluator.evaluate(normalize_utc(now_utc, field_name="now_utc"))

    def _execute_refresh_with_retries(
        self,
        *,
        sessions_completed: int,
        last_completed_session: date | None,
    ) -> tuple[AutoRefreshResult | None, ContinuousLoopSnapshot | None]:
        """Run ``refresh_fn`` with bounded retries; halt on fatal errors."""
        attempt = 0
        while True:
            if self._stop_event.is_set():
                return None, self._publish(
                    ContinuousLoopSnapshot(
                        state=ContinuousLoopState.STOPPED,
                        message="Continuous shadow supervisor stopped by operator.",
                        sessions_completed=sessions_completed,
                        last_completed_session=last_completed_session,
                    )
                )
            try:
                result = self._refresh_fn()
                if result.orders_placed != 0:
                    raise ContinuousLoopError(
                        "CONTINUOUS_SHADOW_REPORTED_NONZERO_ORDERS"
                    )
                return result, None
            except Exception as exc:  # noqa: BLE001
                if is_fatal_auth_or_safety_error(exc):
                    return None, self._publish(
                        ContinuousLoopSnapshot(
                            state=ContinuousLoopState.HALTED_ERROR,
                            message=(
                                "Continuous shadow halted (auth/safety error — "
                                f"reconnect or inspect diagnostics): {exc}"
                            ),
                            sessions_completed=sessions_completed,
                            last_completed_session=last_completed_session,
                            consecutive_errors=attempt + 1,
                            error=str(exc),
                        )
                    )
                if attempt >= self._max_transient_retries:
                    return None, self._publish(
                        ContinuousLoopSnapshot(
                            state=ContinuousLoopState.HALTED_ERROR,
                            message=(
                                f"Continuous shadow halted after {attempt + 1} "
                                f"failed attempt(s): {exc}"
                            ),
                            sessions_completed=sessions_completed,
                            last_completed_session=last_completed_session,
                            consecutive_errors=attempt + 1,
                            error=str(exc),
                        )
                    )
                backoff = (
                    self._retry_backoff_seconds[
                        min(attempt, len(self._retry_backoff_seconds) - 1)
                    ]
                    if self._retry_backoff_seconds
                    else 10.0
                )
                attempt += 1
                self._publish(
                    ContinuousLoopSnapshot(
                        state=ContinuousLoopState.RUNNING_SESSION,
                        message=(
                            f"Transient refresh error (retry {attempt}/"
                            f"{self._max_transient_retries} in {int(backoff)}s): {exc}"
                        ),
                        sessions_completed=sessions_completed,
                        last_completed_session=last_completed_session,
                        consecutive_errors=attempt,
                        error=str(exc),
                    )
                )
                if self._stop_event.wait(timeout=max(0.01, backoff)):
                    return None, self._publish(
                        ContinuousLoopSnapshot(
                            state=ContinuousLoopState.STOPPED,
                            message="Continuous shadow supervisor stopped by operator.",
                            sessions_completed=sessions_completed,
                            last_completed_session=last_completed_session,
                        )
                    )

    def run_forever(self) -> ContinuousLoopSnapshot:
        """Run unattended multi-session loop until stopped or fail-closed halt."""
        sessions_completed = 0
        last_completed_session: date | None = None
        last_backup_files: int | None = None
        last_pruned_runs = 0
        latest_refresh: AutoRefreshResult | None = None

        while True:
            if self._stop_event.is_set():
                return self._publish(
                    ContinuousLoopSnapshot(
                        state=ContinuousLoopState.STOPPED,
                        message=(
                            "Continuous shadow stopped "
                            f"({sessions_completed} session(s) completed)."
                        ),
                        sessions_completed=sessions_completed,
                        last_completed_session=last_completed_session,
                        latest_refresh=latest_refresh,
                        last_backup_file_count=last_backup_files,
                        pruned_run_dirs=last_pruned_runs,
                    )
                )

            engaged, reason = self._kill_switch_checker()
            if engaged:
                return self._publish(
                    ContinuousLoopSnapshot(
                        state=ContinuousLoopState.HALTED_KILL_SWITCH,
                        message=(
                            "Continuous shadow halted: kill switch engaged"
                            f"{f' ({reason})' if reason else ''}."
                        ),
                        sessions_completed=sessions_completed,
                        last_completed_session=last_completed_session,
                        latest_refresh=latest_refresh,
                        last_backup_file_count=last_backup_files,
                        pruned_run_dirs=last_pruned_runs,
                        error=reason or "KILL_SWITCH_ENGAGED",
                    )
                )

            now_utc = normalize_utc(self._clock(), field_name="now_utc")
            assessment = self._assess_window(now_utc)
            current_session = assessment.session_date

            should_run_now = (
                assessment.is_within_trading_window
                and current_session is not None
                and current_session != last_completed_session
            )

            if not should_run_now:
                next_open = assessment.next_window_open_utc
                seconds_until = (
                    max(0, int((next_open - now_utc).total_seconds()))
                    if next_open is not None
                    else None
                )
                if (
                    assessment.is_within_trading_window
                    and current_session == last_completed_session
                ):
                    msg = (
                        f"Continuous shadow active · session "
                        f"{current_session.isoformat()} completed "
                        f"({sessions_completed} total); waiting for next NYSE session."
                    )
                    wait_seconds = self._poll_interval_seconds
                else:
                    countdown = format_countdown(seconds_until)
                    next_open_text = (
                        next_open.strftime("%Y-%m-%d %H:%M UTC")
                        if next_open is not None
                        else "next NYSE session"
                    )
                    msg = (
                        f"Continuous shadow waiting ({assessment.state.value}): "
                        f"next open in {countdown} ({next_open_text}) · "
                        f"{sessions_completed} session(s) completed."
                    )
                    wait_seconds = self._poll_interval_seconds
                    if seconds_until is not None and seconds_until > 0:
                        wait_seconds = min(wait_seconds, float(seconds_until))

                self._publish(
                    ContinuousLoopSnapshot(
                        state=ContinuousLoopState.WAITING_FOR_OPEN,
                        message=msg,
                        sessions_completed=sessions_completed,
                        last_completed_session=last_completed_session,
                        next_window_open_utc=next_open,
                        seconds_until_open=seconds_until,
                        latest_refresh=latest_refresh,
                        last_backup_file_count=last_backup_files,
                        pruned_run_dirs=last_pruned_runs,
                    )
                )
                if self._stop_event.wait(timeout=max(0.01, wait_seconds)):
                    return self._publish(
                        ContinuousLoopSnapshot(
                            state=ContinuousLoopState.STOPPED,
                            message=(
                                "Continuous shadow stopped "
                                f"({sessions_completed} session(s) completed)."
                            ),
                            sessions_completed=sessions_completed,
                            last_completed_session=last_completed_session,
                            latest_refresh=latest_refresh,
                            last_backup_file_count=last_backup_files,
                            pruned_run_dirs=last_pruned_runs,
                        )
                    )
                continue

            # Inside NYSE trading window for a new session
            self._publish(
                ContinuousLoopSnapshot(
                    state=ContinuousLoopState.RUNNING_SESSION,
                    message=(
                        f"NYSE session {current_session.isoformat()} open — "
                        "refreshing live Alpaca & Robinhood shadow data (0 orders)..."
                    ),
                    sessions_completed=sessions_completed,
                    last_completed_session=last_completed_session,
                    latest_refresh=latest_refresh,
                )
            )
            result, terminal = self._execute_refresh_with_retries(
                sessions_completed=sessions_completed,
                last_completed_session=last_completed_session,
            )
            if terminal is not None:
                return terminal
            assert result is not None
            latest_refresh = result

            # Persist equity curve point + post-session backup/retention
            self._publish(
                ContinuousLoopSnapshot(
                    state=ContinuousLoopState.POST_CLOSE_MAINTENANCE,
                    message=(
                        f"Session {current_session.isoformat()} refreshed — "
                        "persisting equity curve and verifying SQLite backup..."
                    ),
                    sessions_completed=sessions_completed,
                    last_completed_session=last_completed_session,
                    latest_refresh=latest_refresh,
                )
            )
            try:
                record_shadow_equity_point(self._data_root, result)
                maint = run_post_session_maintenance(
                    self._data_root,
                    account_fingerprint=result.account_fingerprint,
                    now_utc=result.refreshed_at_utc,
                    max_backups=self._max_backups,
                    max_run_dirs=self._max_run_dirs,
                )
                last_backup_files = maint["backup_file_count"]
                last_pruned_runs = maint["pruned_run_dirs"]
                try:
                    run_after_hours_research(
                        self._data_root,
                        packet_dir=result.packet_dir,
                        active_strategy=self._active_strategy,
                    )
                except ResearchDaemonError:
                    # Skip advisory research if packet lacks sufficient bars.
                    pass
            except Exception as exc:  # noqa: BLE001
                return self._publish(
                    ContinuousLoopSnapshot(
                        state=ContinuousLoopState.HALTED_ERROR,
                        message=(
                            "Continuous shadow halted during equity/backup "
                            f"maintenance: {exc}"
                        ),
                        sessions_completed=sessions_completed,
                        last_completed_session=last_completed_session,
                        latest_refresh=latest_refresh,
                        consecutive_errors=1,
                        error=str(exc),
                    )
                )

            sessions_completed += 1
            last_completed_session = current_session

            done_snapshot = self._publish(
                ContinuousLoopSnapshot(
                    state=ContinuousLoopState.WAITING_FOR_OPEN,
                    message=(
                        f"Continuous shadow completed session "
                        f"{current_session.isoformat()} ({sessions_completed} total, "
                        f"{result.quotes_count} quote(s), backup verified "
                        f"[{last_backup_files} DB(s)], 0 orders placed)."
                    ),
                    sessions_completed=sessions_completed,
                    last_completed_session=last_completed_session,
                    latest_refresh=latest_refresh,
                    last_backup_file_count=last_backup_files,
                    pruned_run_dirs=last_pruned_runs,
                )
            )

            if (
                self._max_sessions is not None
                and sessions_completed >= self._max_sessions
            ):
                return done_snapshot


__all__ = [
    "ContinuousLoopError",
    "ContinuousLoopSnapshot",
    "ContinuousLoopState",
    "ContinuousShadowController",
    "DEFAULT_MAX_BACKUPS",
    "DEFAULT_MAX_RUN_DIRS",
    "DEFAULT_MAX_TRANSIENT_RETRIES",
    "DEFAULT_RETRY_BACKOFF_SECONDS",
    "is_fatal_auth_or_safety_error",
    "load_persisted_equity_curve",
    "record_shadow_equity_point",
    "run_post_session_maintenance",
]
