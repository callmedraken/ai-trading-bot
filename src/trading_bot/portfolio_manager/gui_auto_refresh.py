"""Strictly read-only GUI auto-refresh and off-hours standby dry-run controller.

Powers one-click data refresh and in-app off-hours priming for the Portfolio
Manager desktop application without requiring manual PowerShell commands:
- Fetches latest settled Alpaca dual-basis market inputs (``valuation_session="auto"``).
- Admits the packet deterministically.
- Captures strictly read-only Robinhood account balances, positions, open orders,
  and live ETF quotes (``orders_placed = 0`` always).
- Builds a fresh disarmed ``READ_ONLY_SHADOW`` application service.
- Provides a cancellable standby controller (``PrimeReviewController``) that waits
  for the next NYSE trading window and triggers one read-only refresh on open.
"""

from __future__ import annotations

import shutil
from argparse import Namespace
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from threading import Event, Lock
from typing import Final
from uuid import uuid4

from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio_manager.application import build_application_service
from trading_bot.portfolio_manager.application_service import (
    PortfolioManagerApplicationService,
)
from trading_bot.portfolio_manager.gui_preferences import (
    PortfolioManagerPreferences,
    resolve_data_dirs,
)
from trading_bot.portfolio_manager.trading_window import (
    TradingWindowAssessment,
    TradingWindowEvaluator,
)

DEFAULT_OAUTH_REDIRECT_URI: Final[str] = "http://127.0.0.1:8765/robinhood/callback"
DEFAULT_OAUTH_TIMEOUT_SECONDS: Final[float] = 120.0
DEFAULT_SHADOW_REFRESH_RETENTION: Final[int] = 20


def _prune_old_shadow_refresh_runs(
    runs_dir: Path,
    *,
    keep: int = DEFAULT_SHADOW_REFRESH_RETENTION,
) -> int:
    """Remove oldest ``shadow-refresh-*`` directories beyond ``keep`` (best-effort)."""
    if keep < 1 or not runs_dir.exists():
        return 0
    try:
        candidates = [
            entry
            for entry in runs_dir.iterdir()
            if entry.is_dir() and entry.name.startswith("shadow-refresh-")
        ]
    except OSError:
        return 0
    if len(candidates) <= keep:
        return 0

    def _mtime(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0

    candidates.sort(key=_mtime, reverse=True)
    removed = 0
    for stale_dir in candidates[keep:]:
        try:
            shutil.rmtree(stale_dir)
            removed += 1
        except OSError:
            continue
    return removed


class GuiAutoRefreshError(RuntimeError):
    """Fail-closed error during read-only GUI refresh or standby priming."""


class StandbyPrimeState(StrEnum):
    """Lifecycle states for the in-app read-only off-hours standby loop."""

    IDLE = "IDLE"
    WAITING_FOR_OPEN = "WAITING_FOR_OPEN"
    REFRESHING = "REFRESHING"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class AutoRefreshResult:
    """Redacted result of one strictly read-only live shadow data refresh."""

    packet_dir: Path
    observation_file: Path
    refreshed_at_utc: datetime
    valuation_session: str
    account_fingerprint: str
    quotes_count: int
    orders_placed: int
    service: PortfolioManagerApplicationService

    def __post_init__(self) -> None:
        if self.orders_placed != 0:
            raise GuiAutoRefreshError("READ_ONLY_AUTO_REFRESH_MUST_PLACE_ZERO_ORDERS")


@dataclass(frozen=True, slots=True)
class StandbyPrimeSnapshot:
    """Immutable UI-facing snapshot of the in-app standby dry-run controller."""

    state: StandbyPrimeState
    message: str
    next_window_open_utc: datetime | None = None
    seconds_until_open: int | None = None
    waited_cycles: int = 0
    refresh_result: AutoRefreshResult | None = None
    error: str | None = None


def format_countdown(seconds: int | float | None) -> str:
    """Format a nonnegative second count into a concise human countdown."""
    if seconds is None:
        return "unknown"
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours}h {minutes}m"
    if hours > 0:
        return f"{hours}h {minutes}m"
    if minutes > 0:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def _default_acquire_alpaca(
    *,
    output_dir: Path,
    as_of_utc: datetime,
    universe: tuple[str, ...],
) -> dict[str, object]:
    from trading_bot.portfolio_manager.operational_market_inputs import (
        acquire_operational_dual_basis_market_inputs,
    )
    from trading_bot.portfolio_manager.trading_window import (
        resolve_latest_settled_session,
    )

    valuation_session = resolve_latest_settled_session(as_of_utc)
    return acquire_operational_dual_basis_market_inputs(
        output_dir=output_dir,
        valuation_session=valuation_session,
        as_of_utc=as_of_utc,
        owner_consent=True,
        agreement_acknowledged=True,
        universe=universe,
    )


def _default_admit_alpaca(
    *,
    packet_dir: Path,
    as_of_utc: datetime,
    universe: tuple[str, ...],
) -> dict[str, object]:
    from trading_bot.portfolio_manager.operational_market_inputs import (
        admit_operational_market_input_packet,
    )

    admission, _packet = admit_operational_market_input_packet(
        packet_dir,
        as_of_utc=as_of_utc,
        max_age_sessions=1,
        expected_universe=universe,
        allow_custom_universe=True,
    )
    return {
        "shadow_market_inputs_admitted": True,
        "valuation_session": admission.valuation_session.isoformat(),
    }


def _default_capture_robinhood(
    *,
    output_file: Path,
    symbols: tuple[str, ...],
    redirect_uri: str,
    timeout_seconds: float,
) -> dict[str, object]:
    from trading_bot.portfolio_manager.live_shadow_capture import (
        _build_default_windows_transport,
        capture_live_shadow_observation_json,
    )

    transport = _build_default_windows_transport(
        redirect_uri=redirect_uri,
        timeout_seconds=timeout_seconds,
    )
    summary = capture_live_shadow_observation_json(
        output_file=output_file,
        transport=transport,
        symbols=symbols,
    )
    return {
        "account_fingerprint": summary.account_fingerprint,
        "observed_at": summary.observed_at,
        "positions_count": summary.positions_count,
        "orders_count": summary.orders_count,
        "quotes_count": summary.quotes_count,
        "orders_placed": summary.orders_placed,
        "read_only": summary.read_only,
        "validated": summary.validated,
    }


def refresh_live_shadow_inputs(
    *,
    data_root: str | Path,
    preferences: PortfolioManagerPreferences,
    clock: Callable[[], datetime] | None = None,
    acquire_fn: Callable[..., dict[str, object]] | None = None,
    admit_fn: Callable[..., dict[str, object]] | None = None,
    capture_fn: Callable[..., dict[str, object]] | None = None,
    service_builder: Callable[..., PortfolioManagerApplicationService] | None = None,
    redirect_uri: str = DEFAULT_OAUTH_REDIRECT_URI,
    timeout_seconds: float = DEFAULT_OAUTH_TIMEOUT_SECONDS,
) -> AutoRefreshResult:
    """Run one strictly read-only live Alpaca + Robinhood shadow refresh.

    Never places or dispatches any broker order.
    """
    if not isinstance(preferences, PortfolioManagerPreferences):
        raise TypeError("preferences must be PortfolioManagerPreferences")
    now_utc = normalize_utc(
        datetime.now(UTC) if clock is None else clock(),
        field_name="now_utc",
    )
    dirs = resolve_data_dirs(data_root)
    dirs.ensure_exists()

    run_id = uuid4().hex
    run_dir = dirs.runs_dir / f"shadow-refresh-{run_id}"
    packet_dir = run_dir / "alpaca-packet"
    observation_file = run_dir / "rh-shadow-observation.json"
    run_dir.mkdir(parents=True, exist_ok=True)

    acquire = _default_acquire_alpaca if acquire_fn is None else acquire_fn
    admit = _default_admit_alpaca if admit_fn is None else admit_fn
    capture = _default_capture_robinhood if capture_fn is None else capture_fn
    builder = build_application_service if service_builder is None else service_builder

    acq_summary = acquire(
        output_dir=packet_dir,
        as_of_utc=now_utc,
        universe=preferences.universe,
    )
    admit_summary = admit(
        packet_dir=packet_dir,
        as_of_utc=now_utc,
        universe=preferences.universe,
    )
    capture_summary = capture(
        output_file=observation_file,
        symbols=preferences.universe,
        redirect_uri=redirect_uri,
        timeout_seconds=timeout_seconds,
    )
    if int(capture_summary.get("orders_placed", 0)) != 0:
        raise GuiAutoRefreshError("READ_ONLY_CAPTURE_REPORTED_NONZERO_ORDERS")

    # Re-read the clock after Alpaca + Robinhood network I/O completes so
    # ``shadow_clock`` is never frozen behind ``observation.observed_at``
    # (which would otherwise fail research with OBSERVATION_FROM_FUTURE).
    refreshed_utc = normalize_utc(
        datetime.now(UTC) if clock is None else clock(),
        field_name="refreshed_utc",
    )

    effective_reserve = (
        preferences.withdrawal_reserve_pct
        if preferences.shadow_strategy in ("low_turn_dual_trend", "strategy_k")
        else Decimal("0")
    )
    args = Namespace(
        demo="pm1",
        mode="shadow",
        state_root=dirs.state_dir,
        research_interval=preferences.research_interval_seconds,
        theme=preferences.theme,
        market_inputs_dir=packet_dir,
        shadow_observation_json=observation_file,
        shadow_strategy=preferences.shadow_strategy,
        withdrawal_reserve_pct=effective_reserve,
        universe=preferences.universe_csv,
        open_buffer_minutes=preferences.open_buffer_minutes,
        close_buffer_minutes=preferences.close_buffer_minutes,
        whole_shares_only=preferences.whole_shares_only,
        pivot_evidence_json=None,
    )
    service = builder(
        args,
        shadow_clock=clock,
    )
    valuation_session = str(
        admit_summary.get("valuation_session")
        or acq_summary.get("valuation_session")
        or "unknown"
    )
    account_fingerprint = str(capture_summary.get("account_fingerprint", "unknown"))
    quotes_count = int(capture_summary.get("quotes_count", 0))
    _prune_old_shadow_refresh_runs(dirs.runs_dir)

    return AutoRefreshResult(
        packet_dir=packet_dir,
        observation_file=observation_file,
        refreshed_at_utc=refreshed_utc,
        valuation_session=valuation_session,
        account_fingerprint=account_fingerprint,
        quotes_count=quotes_count,
        orders_placed=0,
        service=service,
    )


def reconnect_robinhood_read_only(
    *,
    data_root: str | Path,
    symbols: tuple[str, ...],
    redirect_uri: str = DEFAULT_OAUTH_REDIRECT_URI,
    timeout_seconds: float = DEFAULT_OAUTH_TIMEOUT_SECONDS,
    capture_fn: Callable[..., dict[str, object]] | None = None,
) -> dict[str, object]:
    """Trigger a strictly read-only Robinhood OAuth capture to refresh login."""
    dirs = resolve_data_dirs(data_root)
    dirs.ensure_exists()
    out_file = dirs.runs_dir / f"oauth-reconnect-{uuid4().hex}.json"
    capture = _default_capture_robinhood if capture_fn is None else capture_fn
    summary = capture(
        output_file=out_file,
        symbols=symbols,
        redirect_uri=redirect_uri,
        timeout_seconds=timeout_seconds,
    )
    if int(summary.get("orders_placed", 0)) != 0:
        raise GuiAutoRefreshError("OAUTH_RECONNECT_REPORTED_NONZERO_ORDERS")
    return {
        "connected": True,
        "read_only": True,
        "orders_placed": 0,
        "account_fingerprint": str(summary.get("account_fingerprint", "unknown")),
        "observed_at": str(summary.get("observed_at", "")),
        "quotes_count": int(summary.get("quotes_count", 0)),
    }


class PrimeReviewController:
    """Cancellable in-app standby controller for read-only off-hours priming.

    Waits until the NYSE regular trading window opens (respecting configured
    open/close buffers), then runs a single strictly read-only live shadow
    refresh and stops. Never dispatches live orders.
    """

    def __init__(
        self,
        *,
        refresh_fn: Callable[[], AutoRefreshResult],
        open_buffer_minutes: int = 5,
        close_buffer_minutes: int = 5,
        poll_interval_seconds: float = 30.0,
        clock: Callable[[], datetime] | None = None,
        on_update: Callable[[StandbyPrimeSnapshot], None] | None = None,
    ) -> None:
        self._refresh_fn = refresh_fn
        self._evaluator = TradingWindowEvaluator(
            open_buffer_minutes=open_buffer_minutes,
            close_buffer_minutes=close_buffer_minutes,
        )
        self._poll_interval_seconds = float(poll_interval_seconds)
        self._clock = (lambda: datetime.now(UTC)) if clock is None else clock
        self._on_update = on_update
        self._cancel_event = Event()
        self._lock = Lock()
        self._snapshot = StandbyPrimeSnapshot(
            state=StandbyPrimeState.IDLE,
            message="Standby idle.",
        )

    def snapshot(self) -> StandbyPrimeSnapshot:
        with self._lock:
            return self._snapshot

    def cancel(self) -> None:
        self._cancel_event.set()

    def _publish(self, snapshot: StandbyPrimeSnapshot) -> StandbyPrimeSnapshot:
        with self._lock:
            self._snapshot = snapshot
        if self._on_update is not None:
            self._on_update(snapshot)
        return snapshot

    def _assess_window(self, now_utc: datetime) -> TradingWindowAssessment:
        return self._evaluator.evaluate(normalize_utc(now_utc, field_name="now_utc"))

    def run_until_open(self) -> StandbyPrimeSnapshot:
        """Block cleanly until NYSE open (or cancel), then execute one refresh."""
        waited_cycles = 0
        while True:
            if self._cancel_event.is_set():
                return self._publish(
                    StandbyPrimeSnapshot(
                        state=StandbyPrimeState.CANCELLED,
                        message="Standby dry-run cancelled by operator.",
                        waited_cycles=waited_cycles,
                    )
                )
            now_utc = normalize_utc(self._clock(), field_name="now_utc")
            assessment = self._assess_window(now_utc)
            if assessment.is_within_trading_window:
                break
            next_open = assessment.next_window_open_utc
            seconds_until = (
                max(0, int((next_open - now_utc).total_seconds()))
                if next_open is not None
                else None
            )
            countdown = format_countdown(seconds_until)
            next_open_text = (
                next_open.strftime("%Y-%m-%d %H:%M UTC")
                if next_open is not None
                else "next NYSE session"
            )
            self._publish(
                StandbyPrimeSnapshot(
                    state=StandbyPrimeState.WAITING_FOR_OPEN,
                    message=(
                        f"Standby ({assessment.state.value}): opens in "
                        f"{countdown} ({next_open_text})."
                    ),
                    next_window_open_utc=next_open,
                    seconds_until_open=seconds_until,
                    waited_cycles=waited_cycles,
                )
            )
            wait_seconds = self._poll_interval_seconds
            if seconds_until is not None and seconds_until > 0:
                wait_seconds = min(wait_seconds, float(seconds_until))
            waited_cycles += 1
            if self._cancel_event.wait(timeout=max(0.01, wait_seconds)):
                return self._publish(
                    StandbyPrimeSnapshot(
                        state=StandbyPrimeState.CANCELLED,
                        message="Standby dry-run cancelled by operator.",
                        waited_cycles=waited_cycles,
                    )
                )

        if self._cancel_event.is_set():
            return self._publish(
                StandbyPrimeSnapshot(
                    state=StandbyPrimeState.CANCELLED,
                    message="Standby dry-run cancelled by operator.",
                    waited_cycles=waited_cycles,
                )
            )

        self._publish(
            StandbyPrimeSnapshot(
                state=StandbyPrimeState.REFRESHING,
                message=(
                    "NYSE window open — refreshing live Alpaca and "
                    "Robinhood shadow data..."
                ),
                waited_cycles=waited_cycles,
            )
        )
        try:
            result = self._refresh_fn()
        except Exception as exc:  # noqa: BLE001
            return self._publish(
                StandbyPrimeSnapshot(
                    state=StandbyPrimeState.FAILED,
                    message=f"Standby dry-run refresh failed: {exc}",
                    waited_cycles=waited_cycles,
                    error=str(exc),
                )
            )

        return self._publish(
            StandbyPrimeSnapshot(
                state=StandbyPrimeState.COMPLETED,
                message=(
                    f"Primed dry-run complete (session {result.valuation_session}, "
                    f"{result.quotes_count} live quote(s), 0 orders placed)."
                ),
                waited_cycles=waited_cycles,
                refresh_result=result,
            )
        )


__all__ = [
    "AutoRefreshResult",
    "DEFAULT_OAUTH_REDIRECT_URI",
    "DEFAULT_OAUTH_TIMEOUT_SECONDS",
    "GuiAutoRefreshError",
    "PrimeReviewController",
    "StandbyPrimeSnapshot",
    "StandbyPrimeState",
    "format_countdown",
    "reconnect_robinhood_read_only",
    "refresh_live_shadow_inputs",
]
