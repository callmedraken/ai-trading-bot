"""24/7 Windows desktop resilience helpers (PM-UNATTENDED-4).

Provides:
- Market-hours-only Windows sleep prevention (``SetThreadExecutionState`` with
  ``ES_CONTINUOUS | ES_SYSTEM_REQUIRED`` during NYSE ``08:55–16:10 ET`` while
  armed, released off-hours, on disarm, or on exit; clean no-op on non-Windows).
- Post-reboot / unclean-shutdown disarmed notice via a lightweight, secret-free
  armed-session marker under ``<data_root>/state/``. The application always
  boots disarmed in ``READ_ONLY_SHADOW`` per Architecture 147; if an uncleared
  marker is detected at launch, it is cleared and surfaced to the operator.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time
from pathlib import Path
from typing import Final
from zoneinfo import ZoneInfo

from trading_bot.domain._validation import normalize_utc
from trading_bot.market_calendar.nyse import NYSEMarketCalendar
from trading_bot.portfolio_manager.gui_preferences import resolve_data_dirs
from trading_bot.portfolio_manager.trading_window import is_nyse_early_close

ES_CONTINUOUS: Final[int] = 0x80000000
ES_SYSTEM_REQUIRED: Final[int] = 0x00000001
SLEEP_GUARD_START_ET: Final[time] = time(8, 55)
SLEEP_GUARD_END_ET: Final[time] = time(16, 10)
SLEEP_GUARD_EARLY_CLOSE_END_ET: Final[time] = time(13, 10)
ARMED_MARKER_SCHEMA: Final[str] = "pm-armed-session-marker/v1"
ARMED_MARKER_FILENAME: Final[str] = "continuous-live-armed-marker.json"
_NEW_YORK: Final[ZoneInfo] = ZoneInfo("America/New_York")
_HEX64: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")


def is_market_sleep_guard_window(
    now_utc: datetime,
    *,
    calendar: NYSEMarketCalendar | None = None,
) -> bool:
    """Return True if ``now_utc`` falls in the NYSE market sleep-guard window.

    Uses ``08:55–16:10 ET`` on regular NYSE sessions and ``08:55–13:10 ET`` on
    standard NYSE 13:00 ET early-close sessions.
    """
    utc_dt = normalize_utc(now_utc, field_name="now_utc")
    ny_dt = utc_dt.astimezone(_NEW_YORK)
    cal = NYSEMarketCalendar() if calendar is None else calendar
    if not cal.is_trading_session(utc_dt):
        return False
    local_t = ny_dt.time()
    end_et = (
        SLEEP_GUARD_EARLY_CLOSE_END_ET
        if is_nyse_early_close(ny_dt.date())
        else SLEEP_GUARD_END_ET
    )
    return SLEEP_GUARD_START_ET <= local_t <= end_et


def _default_win32_set_thread_execution_state(flags: int) -> bool:
    if os.name != "nt":
        return False
    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        result = kernel32.SetThreadExecutionState(ctypes.c_uint(flags))
        return bool(result)
    except (AttributeError, OSError):
        return False


class WindowsSleepGuard:
    """Market-hours-only Windows sleep prevention guard.

    Prevents automatic system sleep while the Portfolio Manager is armed during
    NYSE market hours (``08:55–16:10 ET``), and releases the execution-state
    assertion off-hours, when disarmed, or when the process exits.
    """

    def __init__(
        self,
        *,
        set_state_fn: Callable[[int], bool] | None = None,
        calendar: NYSEMarketCalendar | None = None,
    ) -> None:
        self._set_state_fn = (
            _default_win32_set_thread_execution_state
            if set_state_fn is None
            else set_state_fn
        )
        self._calendar = NYSEMarketCalendar() if calendar is None else calendar
        self._active = False

    @property
    def active(self) -> bool:
        """Return True while system-sleep prevention is currently held."""
        return self._active

    def acquire(self) -> bool:
        """Assert ``ES_CONTINUOUS | ES_SYSTEM_REQUIRED`` if not already active."""
        if self._active:
            return True
        ok = bool(self._set_state_fn(ES_CONTINUOUS | ES_SYSTEM_REQUIRED))
        if ok:
            self._active = True
        return ok

    def release(self) -> bool:
        """Release sleep prevention back to ``ES_CONTINUOUS``."""
        if not self._active:
            return True
        ok = bool(self._set_state_fn(ES_CONTINUOUS))
        self._active = False
        return ok

    def sync_for_armed_time(self, now_utc: datetime, *, armed: bool) -> bool:
        """Acquire during armed NYSE market hours; release otherwise."""
        if armed and is_market_sleep_guard_window(now_utc, calendar=self._calendar):
            return self.acquire()
        return self.release()

    def __enter__(self) -> WindowsSleepGuard:
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:  # noqa: ANN001
        self.release()
        return False


@dataclass(frozen=True, slots=True)
class PostRebootDisarmedNotice:
    """Notice surfaced on launch when a prior armed session ended unexpectedly."""

    detected: bool
    message: str
    armed_at_utc: str | None = None
    strategy: str | None = None
    account_fingerprint_prefix: str | None = None


def armed_marker_path(data_root: str | Path) -> Path:
    """Return the canonical path for the non-secret armed-session marker."""
    dirs = resolve_data_dirs(data_root)
    return dirs.state_dir / ARMED_MARKER_FILENAME


def write_armed_marker(
    data_root: str | Path,
    *,
    armed_at_utc: datetime,
    strategy: str,
    account_fingerprint: str,
) -> Path:
    """Atomically write the non-secret armed-session marker under ``state/``."""
    if (
        not isinstance(account_fingerprint, str)
        or _HEX64.fullmatch(account_fingerprint) is None
    ):
        raise ValueError(
            "account_fingerprint must be a 64-character lowercase hex digest"
        )
    if not isinstance(strategy, str) or not strategy.strip():
        raise ValueError("strategy must be a nonblank string")
    utc_dt = normalize_utc(armed_at_utc, field_name="armed_at_utc")
    dirs = resolve_data_dirs(data_root)
    dirs.ensure_exists()
    target = dirs.state_dir / ARMED_MARKER_FILENAME
    payload = {
        "schema": ARMED_MARKER_SCHEMA,
        "armed_at_utc": utc_dt.isoformat(),
        "strategy": strategy.strip(),
        "account_fingerprint": account_fingerprint,
    }
    tmp_path = target.with_suffix(".json.tmp")
    tmp_path.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp_path, target)
    return target


def clear_armed_marker(data_root: str | Path) -> bool:
    """Remove the armed-session marker on clean disarm/stop. Returns True if removed."""
    target = armed_marker_path(data_root)
    try:
        target.unlink()
        return True
    except FileNotFoundError:
        return False


def consume_unclean_shutdown_notice(
    data_root: str | Path,
) -> PostRebootDisarmedNotice | None:
    """Detect and clear an uncleared armed marker at app launch.

    Always leaves the application disarmed in ``READ_ONLY_SHADOW`` per
    Architecture 147, returning a clear operator notice if a previous armed
    session ended unexpectedly (e.g., Windows reboot or power loss).
    """
    target = armed_marker_path(data_root)
    if not target.exists():
        return None
    armed_at_str: str | None = None
    strategy_str: str | None = None
    fp_prefix: str | None = None
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            val_armed = raw.get("armed_at_utc")
            if isinstance(val_armed, str) and val_armed.strip():
                armed_at_str = val_armed.strip()
            val_strat = raw.get("strategy")
            if isinstance(val_strat, str) and val_strat.strip():
                strategy_str = val_strat.strip()
            val_fp = raw.get("account_fingerprint")
            if isinstance(val_fp, str) and _HEX64.fullmatch(val_fp):
                fp_prefix = val_fp[:12]
    except (OSError, ValueError):
        pass
    finally:
        try:
            target.unlink()
        except OSError:
            pass

    detail_parts: list[str] = []
    if strategy_str:
        detail_parts.append(f"strategy={strategy_str}")
    if armed_at_str:
        detail_parts.append(f"armed_at={armed_at_str}")
    detail = f" ({', '.join(detail_parts)})" if detail_parts else ""
    return PostRebootDisarmedNotice(
        detected=True,
        message=(
            f"Previous armed live session ended after reboot or unexpected shutdown"
            f"{detail} — booted safely disarmed in Read-Only Shadow. "
            "Re-arm manually when ready."
        ),
        armed_at_utc=armed_at_str,
        strategy=strategy_str,
        account_fingerprint_prefix=fp_prefix,
    )


__all__ = [
    "ARMED_MARKER_FILENAME",
    "ARMED_MARKER_SCHEMA",
    "ES_CONTINUOUS",
    "ES_SYSTEM_REQUIRED",
    "PostRebootDisarmedNotice",
    "SLEEP_GUARD_EARLY_CLOSE_END_ET",
    "SLEEP_GUARD_END_ET",
    "SLEEP_GUARD_START_ET",
    "WindowsSleepGuard",
    "armed_marker_path",
    "clear_armed_marker",
    "consume_unclean_shutdown_notice",
    "is_market_sleep_guard_window",
    "write_armed_marker",
]
