"""Windows desktop resilience helpers for Bot 2 Path A (matched to Bot 1).

Provides:
- Market-hours-only Windows sleep prevention (``SetThreadExecutionState`` with
  ``ES_CONTINUOUS | ES_SYSTEM_REQUIRED`` during US equity trading hours while
  Bot 2's daily loop is active; released off-hours, on stop, or on exit; clean
  no-op on non-Windows).
- Post-reboot / unclean-shutdown disarmed notice via a lightweight, secret-free
  armed-session marker under ``<data_root>/bot2-live-armed-marker.json``.
  Bot 2 always boots disarmed in ``READ_ONLY_SHADOW``; if an uncleared marker
  is detected at launch, it is cleared and surfaced via Activity Log, SQLite
  lifecycle audit, and ``[BOT 2 INTRADAY]`` Discord ``WARNING`` alert.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final
from zoneinfo import ZoneInfo

from trading_bot.domain._validation import normalize_utc
from trading_bot.intraday_bot.market_schedule import USMarketScheduleProvider

ES_CONTINUOUS: Final[int] = 0x80000000
ES_SYSTEM_REQUIRED: Final[int] = 0x00000001
BOT2_ARMED_MARKER_SCHEMA: Final[str] = "bot2-armed-session-marker/v1"
BOT2_ARMED_MARKER_FILENAME: Final[str] = "bot2-live-armed-marker.json"
_ET: Final[ZoneInfo] = ZoneInfo("America/New_York")
_HEX64: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")


def is_bot2_market_sleep_guard_window(
    now_utc: datetime,
    *,
    schedule: USMarketScheduleProvider | None = None,
) -> bool:
    """Return True if ``now_utc`` falls in US equity market sleep-guard hours.

    Covers ``open - 35m`` (``08:55 ET``) through ``close + 10m`` (``16:10 ET``
    on regular sessions, ``13:10 ET`` on early-close sessions) so Windows never
    sleeps before the daily Path A decision window.
    """
    utc_dt = normalize_utc(now_utc, "now_utc")
    provider = schedule or USMarketScheduleProvider()
    today_et = utc_dt.astimezone(_ET).date()
    sess = provider.session_for_date(today_et, now_utc=utc_dt)
    if sess is None:
        return False
    start_utc = sess.open_utc - timedelta(minutes=35)
    end_utc = sess.close_utc + timedelta(minutes=10)
    return start_utc <= utc_dt <= end_utc


def _default_win32_set_thread_execution_state(flags: int) -> bool:
    if os.name != "nt":
        return False
    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        result = kernel32.SetThreadExecutionState(ctypes.c_uint(flags))
        return bool(result)
    except (AttributeError, OSError):
        return False


class Bot2WindowsSleepGuard:
    """Market-hours-only Windows sleep prevention guard for Bot 2 Path A."""

    def __init__(
        self,
        *,
        set_state_fn: Callable[[int], bool] | None = None,
        schedule: USMarketScheduleProvider | None = None,
    ) -> None:
        self._set_state_fn = (
            _default_win32_set_thread_execution_state
            if set_state_fn is None
            else set_state_fn
        )
        self._schedule = schedule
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

    def sync_for_active_loop(self, now_utc: datetime, *, loop_running: bool) -> bool:
        """Acquire during US market hours while daily loop runs; release else."""
        if loop_running and is_bot2_market_sleep_guard_window(
            now_utc, schedule=self._schedule
        ):
            return self.acquire()
        return self.release()


@dataclass(frozen=True, slots=True)
class Bot2PostRebootDisarmedNotice:
    """Notice surfaced on launch when a prior live-armed session ended abruptly."""

    detected: bool
    message: str
    armed_at_utc: str | None = None
    strategy: str | None = None
    account_fingerprint_prefix: str | None = None


def bot2_armed_marker_path(data_root: str | Path) -> Path:
    """Return the canonical path for Bot 2's non-secret armed-session marker."""
    return Path(data_root) / BOT2_ARMED_MARKER_FILENAME


def write_bot2_armed_marker(
    data_root: str | Path,
    *,
    armed_at_utc: datetime,
    strategy: str,
    account_fingerprint: str,
) -> Path:
    """Atomically write the non-secret armed-session marker under ``data_root``."""
    if (
        not isinstance(account_fingerprint, str)
        or _HEX64.fullmatch(account_fingerprint) is None
    ):
        raise ValueError(
            "account_fingerprint must be a 64-character lowercase hex digest"
        )
    if not isinstance(strategy, str) or not strategy.strip():
        raise ValueError("strategy must be a nonblank string")
    utc_dt = normalize_utc(armed_at_utc, "armed_at_utc")
    root = Path(data_root)
    root.mkdir(parents=True, exist_ok=True)
    target = bot2_armed_marker_path(root)
    payload = {
        "schema": BOT2_ARMED_MARKER_SCHEMA,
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


def clear_bot2_armed_marker(data_root: str | Path) -> bool:
    """Remove the armed-session marker on clean disarm/close."""
    target = bot2_armed_marker_path(data_root)
    try:
        target.unlink()
        return True
    except FileNotFoundError:
        return False


def consume_bot2_unclean_shutdown_notice(
    data_root: str | Path,
) -> Bot2PostRebootDisarmedNotice | None:
    """Detect and clear an uncleared armed marker at Bot 2 launch.

    Always leaves Bot 2 disarmed in ``READ_ONLY_SHADOW``, returning a clear
    operator notice if a previous armed session ended unexpectedly (e.g.,
    Windows Update reboot or power loss).
    """
    target = bot2_armed_marker_path(data_root)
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
    return Bot2PostRebootDisarmedNotice(
        detected=True,
        message=(
            f"Unexpected shutdown detected{detail} — booted safely disarmed "
            "in Read-Only Shadow. Re-arm manually when ready."
        ),
        armed_at_utc=armed_at_str,
        strategy=strategy_str,
        account_fingerprint_prefix=fp_prefix,
    )


__all__ = [
    "BOT2_ARMED_MARKER_FILENAME",
    "BOT2_ARMED_MARKER_SCHEMA",
    "Bot2PostRebootDisarmedNotice",
    "Bot2WindowsSleepGuard",
    "ES_CONTINUOUS",
    "ES_SYSTEM_REQUIRED",
    "bot2_armed_marker_path",
    "clear_bot2_armed_marker",
    "consume_bot2_unclean_shutdown_notice",
    "is_bot2_market_sleep_guard_window",
    "write_bot2_armed_marker",
]
