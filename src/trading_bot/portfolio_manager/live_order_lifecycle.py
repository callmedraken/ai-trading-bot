"""Intraday live order fill monitor, pre-close cancel, and post-trade reconciliation.

Implements Phase 2 (``PM-LIVE-LIFECYCLE-Q1``) of the long-running desktop
Portfolio Manager:
- Polls strictly read-only broker observations after supervised live order
  submission and records monotonic fill progress in ``SupervisedExecutionStore``.
- Automatically cancels unfilled bot limit orders on configurable timeout or
  before the NYSE pre-close cutoff (default: 10 minutes before regular close,
  i.e. ``3:50 PM ET`` — ahead of the ``3:55 PM ET`` close buffer) so zero
  stale limit orders remain open overnight.
- Runs post-trade reconciliation against broker state and automatically engages
  the durable kill switch if reconciliation detects an unexplained discrepancy.
- Provides a read-only audit loader for the desktop GUI Activity tab.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Final
from zoneinfo import ZoneInfo

from trading_bot.domain._validation import normalize_utc
from trading_bot.market_calendar.nyse import NYSEMarketCalendar
from trading_bot.portfolio_manager.gui_preferences import resolve_data_dirs
from trading_bot.portfolio_manager.market_data import XNYS_REGULAR_CLOSE_LOCAL
from trading_bot.portfolio_manager.models import OrderObservation, PortfolioObservation
from trading_bot.portfolio_manager.supervised_execution import (
    StoredExecutionIntent,
    SupervisedExecutionCoordinator,
    SupervisedExecutionError,
    SupervisedExecutionStore,
)

_NEW_YORK: Final[ZoneInfo] = ZoneInfo("America/New_York")
_HEX64: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_OPEN_INTENT_STATUSES: Final[frozenset[str]] = frozenset(
    {"SUBMITTED", "PARTIALLY_FILLED"}
)
_TERMINAL_INTENT_STATUSES: Final[frozenset[str]] = frozenset(
    {"FILLED", "CANCELLED", "REJECTED"}
)


class LiveOrderLifecycleError(RuntimeError):
    """Fail-closed error in intraday live order lifecycle monitoring."""


class OrderLifecycleOutcome(StrEnum):
    """Terminal outcome of monitoring a batch of submitted live bot orders."""

    ALL_FILLED = "ALL_FILLED"
    PARTIALLY_FILLED_AND_CANCELLED = "PARTIALLY_FILLED_AND_CANCELLED"
    CANCELLED_TIMEOUT = "CANCELLED_TIMEOUT"
    CANCELLED_PRE_CLOSE = "CANCELLED_PRE_CLOSE"
    REJECTED_OR_CANCELLED_BY_BROKER = "REJECTED_OR_CANCELLED_BY_BROKER"
    HALTED_KILL_SWITCH = "HALTED_KILL_SWITCH"
    HALTED_RECONCILIATION_MISMATCH = "HALTED_RECONCILIATION_MISMATCH"
    HALTED_POLL_ERROR = "HALTED_POLL_ERROR"


@dataclass(frozen=True, slots=True)
class LiveOrderLifecyclePolicy:
    """Validated bounds for intraday fill polling and pre-close cancellation."""

    poll_interval_seconds: float = 15.0
    order_timeout_seconds: float = 900.0
    pre_close_cutoff_minutes: int = 10
    max_poll_cycles: int = 120

    def __post_init__(self) -> None:
        if (
            isinstance(self.poll_interval_seconds, bool)
            or not isinstance(self.poll_interval_seconds, (int, float))
            or self.poll_interval_seconds <= 0.0
        ):
            raise LiveOrderLifecycleError("INVALID_POLL_INTERVAL_SECONDS")
        if (
            isinstance(self.order_timeout_seconds, bool)
            or not isinstance(self.order_timeout_seconds, (int, float))
            or self.order_timeout_seconds <= 0.0
        ):
            raise LiveOrderLifecycleError("INVALID_ORDER_TIMEOUT_SECONDS")
        if type(self.pre_close_cutoff_minutes) is not int or not (
            1 <= self.pre_close_cutoff_minutes <= 120
        ):
            raise LiveOrderLifecycleError("INVALID_PRE_CLOSE_CUTOFF_MINUTES")
        if type(self.max_poll_cycles) is not int or not (
            1 <= self.max_poll_cycles <= 5000
        ):
            raise LiveOrderLifecycleError("INVALID_MAX_POLL_CYCLES")


@dataclass(frozen=True, slots=True)
class LiveOrderLifecycleReport:
    """Immutable audit summary of one live order lifecycle monitoring run."""

    outcome: OrderLifecycleOutcome
    submitted_count: int
    filled_count: int
    partially_filled_count: int
    cancelled_count: int
    rejected_count: int
    reconciliation_clean: bool
    reconciliation_blockers: tuple[str, ...]
    kill_switch_engaged: bool
    poll_cycles: int
    started_at_utc: datetime
    completed_at_utc: datetime
    intents: tuple[StoredExecutionIntent, ...]
    summary: str

    def to_dict(self) -> dict[str, object]:
        return {
            "outcome": self.outcome.value,
            "submitted_count": self.submitted_count,
            "filled_count": self.filled_count,
            "partially_filled_count": self.partially_filled_count,
            "cancelled_count": self.cancelled_count,
            "rejected_count": self.rejected_count,
            "reconciliation_clean": self.reconciliation_clean,
            "reconciliation_blockers": list(self.reconciliation_blockers),
            "kill_switch_engaged": self.kill_switch_engaged,
            "poll_cycles": self.poll_cycles,
            "started_at_utc": self.started_at_utc.isoformat(),
            "completed_at_utc": self.completed_at_utc.isoformat(),
            "summary": self.summary,
        }


def _session_pre_close_cutoff_utc(
    now_utc: datetime,
    calendar: NYSEMarketCalendar,
    cutoff_minutes: int,
) -> datetime:
    """Return the pre-close cancellation cutoff UTC timestamp for ``now_utc``."""
    ny_date = now_utc.astimezone(_NEW_YORK).date()
    custom = getattr(calendar, "session_close_utc", None)
    if callable(custom):
        close_utc = normalize_utc(custom(ny_date), "session_close_utc")
    else:
        close_utc = datetime.combine(
            ny_date,
            XNYS_REGULAR_CLOSE_LOCAL,
            tzinfo=_NEW_YORK,
        ).astimezone(UTC)
    return close_utc - timedelta(minutes=cutoff_minutes)


def _match_observed_order(
    intent: StoredExecutionIntent,
    orders: Sequence[OrderObservation],
) -> OrderObservation | None:
    """Find the broker ``OrderObservation`` matching ``intent``."""
    for order in orders:
        if (
            intent.provider_order_id is not None
            and order.order_id == intent.provider_order_id
        ):
            return order
        if order.order_id == intent.ref_id:
            return order
    return None


def _map_broker_status(
    observed: OrderObservation,
    stored: StoredExecutionIntent,
) -> tuple[str, int, Decimal | None] | None:
    """Translate ``OrderObservation`` into ``(status, filled_qty, filled_shares)``."""
    raw = observed.state.strip().upper()
    filled_raw = observed.filled_quantity
    filled_shares: Decimal | None = None
    if filled_raw is not None and filled_raw.is_finite() and filled_raw >= Decimal("0"):
        filled_shares = filled_raw
        filled_int = int(filled_raw)
    else:
        filled_int = stored.filled_quantity

    if stored.quantity is not None:
        filled_int = min(filled_int, stored.quantity)
    filled_int = max(filled_int, stored.filled_quantity)

    if raw in {"FILLED", "EXECUTED", "COMPLETE", "COMPLETED"}:
        final_qty = stored.quantity if stored.quantity is not None else filled_int
        return "FILLED", final_qty, filled_shares
    if raw in {"CANCELLED", "CANCELED", "EXPIRED"}:
        return "CANCELLED", filled_int, filled_shares
    if raw in {"REJECTED", "FAILED", "DENIED"}:
        return "REJECTED", filled_int, filled_shares
    if (
        raw in {"PARTIALLY_FILLED", "PARTIAL"}
        or (stored.quantity is not None and 0 < filled_int < stored.quantity)
        or (
            stored.quantity is None
            and filled_shares is not None
            and filled_shares > Decimal("0")
        )
    ):
        return "PARTIALLY_FILLED", filled_int, filled_shares
    if not observed.pending and not observed.state_uncertain:
        if stored.quantity is not None and filled_int == stored.quantity:
            return "FILLED", filled_int, filled_shares
        if (
            stored.quantity is None
            and filled_shares is not None
            and filled_shares > Decimal("0")
        ):
            return "FILLED", filled_int, filled_shares
        return "CANCELLED", filled_int, filled_shares
    return None


class LiveOrderLifecycleMonitor:
    """Monitors submitted live bot orders through fill, cancel, and reconciliation."""

    def __init__(
        self,
        *,
        coordinator: SupervisedExecutionCoordinator,
        observe_fn: Callable[[], PortfolioObservation],
        policy: LiveOrderLifecyclePolicy | None = None,
        clock: Callable[[], datetime] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        calendar: NYSEMarketCalendar | None = None,
    ) -> None:
        if not isinstance(coordinator, SupervisedExecutionCoordinator):
            raise TypeError("coordinator must be SupervisedExecutionCoordinator")
        if not callable(observe_fn):
            raise TypeError("observe_fn must be callable")
        self._coordinator = coordinator
        self._observe_fn = observe_fn
        self._policy = LiveOrderLifecyclePolicy() if policy is None else policy
        self._uses_wall_clock = clock is None
        self._clock = (lambda: datetime.now(UTC)) if clock is None else clock
        self._sleep_fn = time.sleep if sleep_fn is None else sleep_fn
        self._calendar = NYSEMarketCalendar() if calendar is None else calendar

    def _reload_tracked(
        self, keys: Sequence[tuple[str, str]]
    ) -> tuple[StoredExecutionIntent, ...]:
        loaded: list[StoredExecutionIntent] = []
        for intent_id, leg_id in keys:
            item = self._coordinator.store.get_intent(intent_id, leg_id)
            if item is not None:
                loaded.append(item)
        return tuple(loaded)

    def _build_report(
        self,
        *,
        outcome: OrderLifecycleOutcome,
        intents: tuple[StoredExecutionIntent, ...],
        reconciliation_clean: bool,
        reconciliation_blockers: tuple[str, ...],
        kill_switch_engaged: bool,
        poll_cycles: int,
        started_at_utc: datetime,
        completed_at_utc: datetime,
        summary: str,
    ) -> LiveOrderLifecycleReport:
        filled_count = sum(1 for item in intents if item.status == "FILLED")
        partial_count = sum(
            1
            for item in intents
            if item.status == "PARTIALLY_FILLED"
            or (
                item.status == "CANCELLED"
                and item.filled_quantity > 0
                and (item.quantity is None or item.filled_quantity < item.quantity)
            )
        )
        cancelled_count = sum(1 for item in intents if item.status == "CANCELLED")
        rejected_count = sum(1 for item in intents if item.status == "REJECTED")
        return LiveOrderLifecycleReport(
            outcome=outcome,
            submitted_count=len(intents),
            filled_count=filled_count,
            partially_filled_count=partial_count,
            cancelled_count=cancelled_count,
            rejected_count=rejected_count,
            reconciliation_clean=reconciliation_clean,
            reconciliation_blockers=reconciliation_blockers,
            kill_switch_engaged=kill_switch_engaged,
            poll_cycles=poll_cycles,
            started_at_utc=started_at_utc,
            completed_at_utc=completed_at_utc,
            intents=intents,
            summary=summary,
        )

    def monitor_and_reconcile(
        self,
        submitted_intents: Sequence[StoredExecutionIntent],
        *,
        actor: str = "lifecycle-monitor",
    ) -> LiveOrderLifecycleReport:
        """Poll broker state until terminal fills/cancels, then reconcile."""
        started_at = normalize_utc(self._clock(), field_name="started_at_utc")
        keys = tuple((item.intent_id, item.leg_id) for item in submitted_intents)
        poll_cycles = 0
        cancel_reason: OrderLifecycleOutcome | None = None

        while poll_cycles < self._policy.max_poll_cycles:
            now_utc = normalize_utc(self._clock(), field_name="now_utc")
            tracked = self._reload_tracked(keys)
            open_tracked = [
                item for item in tracked if item.status in _OPEN_INTENT_STATUSES
            ]
            if not open_tracked:
                break

            ks = self._coordinator.store.kill_switch_state()
            if ks.engaged:
                self._coordinator.cancel_open_bot_orders(actor=actor, at=now_utc)
                final_intents = self._reload_tracked(keys)
                return self._build_report(
                    outcome=OrderLifecycleOutcome.HALTED_KILL_SWITCH,
                    intents=final_intents,
                    reconciliation_clean=False,
                    reconciliation_blockers=("KILL_SWITCH_ENGAGED",),
                    kill_switch_engaged=True,
                    poll_cycles=poll_cycles,
                    started_at_utc=started_at,
                    completed_at_utc=now_utc,
                    summary=(
                        "Kill switch engaged during fill monitoring; open bot "
                        f"orders cancelled ({ks.reason or 'unspecified'})."
                    ),
                )

            poll_cycles += 1
            try:
                observation = self._observe_fn()
            except Exception as exc:  # noqa: BLE001
                return self._build_report(
                    outcome=OrderLifecycleOutcome.HALTED_POLL_ERROR,
                    intents=tracked,
                    reconciliation_clean=False,
                    reconciliation_blockers=(f"OBSERVATION_ERROR:{exc}",),
                    kill_switch_engaged=False,
                    poll_cycles=poll_cycles,
                    started_at_utc=started_at,
                    completed_at_utc=now_utc,
                    summary=f"Fill monitoring halted on observation error: {exc}",
                )
            if self._uses_wall_clock:
                now_utc = normalize_utc(self._clock(), field_name="now_utc")

            if observation.account_fingerprint != (
                self._coordinator.account_binding.fingerprint
            ):
                self._coordinator.engage_kill_switch(
                    reason="LIFECYCLE_ACCOUNT_FINGERPRINT_MISMATCH",
                    actor=actor,
                    at=now_utc,
                )
                return self._build_report(
                    outcome=OrderLifecycleOutcome.HALTED_RECONCILIATION_MISMATCH,
                    intents=tracked,
                    reconciliation_clean=False,
                    reconciliation_blockers=("ACCOUNT_FINGERPRINT_MISMATCH",),
                    kill_switch_engaged=True,
                    poll_cycles=poll_cycles,
                    started_at_utc=started_at,
                    completed_at_utc=now_utc,
                    summary=(
                        "Account fingerprint mismatch during fill monitoring; "
                        "kill switch engaged."
                    ),
                )

            for item in open_tracked:
                observed_order = _match_observed_order(item, observation.orders)
                if observed_order is None:
                    continue
                mapped = _map_broker_status(observed_order, item)
                if mapped is None:
                    continue
                new_status, new_filled, new_filled_shares = mapped
                if new_status != item.status or new_filled != item.filled_quantity:
                    self._coordinator.store.record_fill_progress(
                        item.intent_id,
                        item.leg_id,
                        filled_quantity=new_filled,
                        filled_shares=new_filled_shares,
                        status=new_status,
                        at=now_utc,
                    )

            tracked = self._reload_tracked(keys)
            open_tracked = [
                item for item in tracked if item.status in _OPEN_INTENT_STATUSES
            ]
            if not open_tracked:
                break

            cutoff_utc = _session_pre_close_cutoff_utc(
                now_utc, self._calendar, self._policy.pre_close_cutoff_minutes
            )
            if now_utc >= cutoff_utc:
                self._coordinator.cancel_open_bot_orders(actor=actor, at=now_utc)
                cancel_reason = OrderLifecycleOutcome.CANCELLED_PRE_CLOSE
                break

            elapsed_seconds = (now_utc - started_at).total_seconds()
            if elapsed_seconds >= self._policy.order_timeout_seconds:
                self._coordinator.cancel_open_bot_orders(actor=actor, at=now_utc)
                cancel_reason = OrderLifecycleOutcome.CANCELLED_TIMEOUT
                break

            if poll_cycles < self._policy.max_poll_cycles:
                self._sleep_fn(self._policy.poll_interval_seconds)

        # If loop exited due to max_poll_cycles with still-open orders, cancel cleanly.
        now_utc = normalize_utc(self._clock(), field_name="now_utc")
        tracked = self._reload_tracked(keys)
        if any(item.status in _OPEN_INTENT_STATUSES for item in tracked):
            self._coordinator.cancel_open_bot_orders(actor=actor, at=now_utc)
            if cancel_reason is None:
                cancel_reason = OrderLifecycleOutcome.CANCELLED_TIMEOUT
            tracked = self._reload_tracked(keys)

        # Post-trade reconciliation against fresh broker observation.
        try:
            final_obs = self._observe_fn()
            if self._uses_wall_clock:
                now_utc = normalize_utc(self._clock(), field_name="now_utc")
            recon = self._coordinator.reconcile_broker_state(final_obs, as_of=now_utc)
        except Exception as exc:  # noqa: BLE001
            self._coordinator.engage_kill_switch(
                reason=f"POST_TRADE_RECONCILIATION_ERROR: {exc}",
                actor=actor,
                at=now_utc,
            )
            return self._build_report(
                outcome=OrderLifecycleOutcome.HALTED_RECONCILIATION_MISMATCH,
                intents=tracked,
                reconciliation_clean=False,
                reconciliation_blockers=(f"RECONCILIATION_ERROR:{exc}",),
                kill_switch_engaged=True,
                poll_cycles=poll_cycles,
                started_at_utc=started_at,
                completed_at_utc=now_utc,
                summary=f"Post-trade reconciliation failed; kill switch engaged: {exc}",
            )

        if not recon.clean:
            unsettled_sell_only = recon.blockers == (
                "UNSETTLED_SELL_PROCEEDS_RISK",
            ) and any(
                item.side == "SELL" and item.status in {"FILLED", "PARTIALLY_FILLED"}
                for item in tracked
            )
            if not unsettled_sell_only:
                blockers_text = ", ".join(recon.blockers) or "UNSPECIFIED"
                self._coordinator.engage_kill_switch(
                    reason=f"POST_TRADE_RECONCILIATION_MISMATCH: {blockers_text}",
                    actor=actor,
                    at=now_utc,
                )
                return self._build_report(
                    outcome=OrderLifecycleOutcome.HALTED_RECONCILIATION_MISMATCH,
                    intents=tracked,
                    reconciliation_clean=False,
                    reconciliation_blockers=recon.blockers,
                    kill_switch_engaged=True,
                    poll_cycles=poll_cycles,
                    started_at_utc=started_at,
                    completed_at_utc=now_utc,
                    summary=(
                        "Post-trade reconciliation blocked; durable kill switch "
                        f"engaged ({blockers_text})."
                    ),
                )

        # Determine clean terminal outcome.
        if tracked and all(item.status == "FILLED" for item in tracked):
            outcome = OrderLifecycleOutcome.ALL_FILLED
            summary = (
                f"All {len(tracked)} live bot order(s) filled; sell proceeds "
                "awaiting settlement (kill switch not engaged)."
                if not recon.clean
                else (
                    f"All {len(tracked)} live bot order(s) filled and post-trade "
                    "reconciliation passed."
                )
            )
        elif cancel_reason is OrderLifecycleOutcome.CANCELLED_PRE_CLOSE:
            outcome = OrderLifecycleOutcome.CANCELLED_PRE_CLOSE
            summary = (
                "Pre-close cutoff reached; remaining unfilled bot order(s) "
                "cancelled cleanly and reconciliation passed."
            )
        elif cancel_reason is OrderLifecycleOutcome.CANCELLED_TIMEOUT:
            if any(item.filled_quantity > 0 for item in tracked):
                outcome = OrderLifecycleOutcome.PARTIALLY_FILLED_AND_CANCELLED
                summary = (
                    "Order timeout reached after partial fill; remaining "
                    "unfilled quantity cancelled and reconciliation passed."
                )
            else:
                outcome = OrderLifecycleOutcome.CANCELLED_TIMEOUT
                summary = (
                    "Order timeout reached with zero fills; unfilled bot "
                    "order(s) cancelled and reconciliation passed."
                )
        else:
            outcome = OrderLifecycleOutcome.REJECTED_OR_CANCELLED_BY_BROKER
            summary = (
                "Broker reported terminal rejected/cancelled status; "
                "post-trade reconciliation passed."
            )

        return self._build_report(
            outcome=outcome,
            intents=tracked,
            reconciliation_clean=recon.clean,
            reconciliation_blockers=recon.blockers,
            kill_switch_engaged=False,
            poll_cycles=poll_cycles,
            started_at_utc=started_at,
            completed_at_utc=now_utc,
            summary=summary,
        )


def load_supervised_execution_history(
    data_root: str | Path,
    account_fingerprint: str,
) -> tuple[StoredExecutionIntent, ...]:
    """Read-only load of persisted supervised live bot orders for the GUI."""
    if (
        not isinstance(account_fingerprint, str)
        or _HEX64.fullmatch(account_fingerprint) is None
    ):
        return ()
    dirs = resolve_data_dirs(data_root)
    db_path = dirs.state_dir / account_fingerprint / "supervised-execution.sqlite3"
    if not db_path.exists():
        return ()
    try:
        store = SupervisedExecutionStore(dirs.state_dir, account_fingerprint)
        return store.list_intents()
    except (SupervisedExecutionError, OSError):
        return ()


__all__ = [
    "LiveOrderLifecycleError",
    "LiveOrderLifecycleMonitor",
    "LiveOrderLifecyclePolicy",
    "LiveOrderLifecycleReport",
    "OrderLifecycleOutcome",
    "load_supervised_execution_history",
]
