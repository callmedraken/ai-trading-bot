"""Live desktop controller & 15:50 ET NYSE scheduler for Bot 2 Path A.

Architecture 147 runtime model:
- Manual Start -> unattended daily 15:50 ET cycles -> manual Stop.
- Always boots disarmed in ``ExecutionMode.READ_ONLY_SHADOW``.
- Never touches ``src/trading_bot/portfolio_manager/``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from trading_bot.domain._validation import normalize_utc
from trading_bot.intraday_bot.desktop_app import (
    PathADashboardSnapshot,
    compute_path_a_countdown,
)
from trading_bot.intraday_bot.execution_engine import ExecutionMode
from trading_bot.intraday_bot.market_schedule import (
    AlpacaMarketCalendarClient,
    MarketSessionSchedule,
    USMarketScheduleProvider,
)
from trading_bot.intraday_bot.path_a_data import AlpacaPathASnapshotFetcher
from trading_bot.intraday_bot.path_a_runner import (
    PathABrokerAdapterProtocol,
    PathADailyRunner,
    PathADailyRunReport,
)
from trading_bot.intraday_bot.path_a_strategy import (
    PATH_A_STRATEGY_ID,
    PathAConfig,
    PathASymbolSnapshot,
    compute_allocated_budget,
    evaluate_path_a_decision,
)
from trading_bot.intraday_bot.robinhood_path_a_adapter import PathAQuoteSnapshot
from trading_bot.intraday_bot.session_runner import IntradayAlertSinkProtocol
from trading_bot.intraday_bot.state_store import (
    DEFAULT_BOT2_DATA_ROOT,
    IntradayStateStore,
    default_bot2_db_path,
)
from trading_bot.intraday_bot.windows_resilience import (
    Bot2PostRebootDisarmedNotice,
    Bot2WindowsSleepGuard,
    clear_bot2_armed_marker,
    consume_bot2_unclean_shutdown_notice,
    write_bot2_armed_marker,
)
from trading_bot.market_calendar import NYSEMarketCalendar
from trading_bot.portfolio_manager.bot_isolation import (
    SHARED_ORDER_REGISTRY_ROOT,
    SharedOrderOwnershipRegistry,
)

_ET = ZoneInfo("America/New_York")
_DEFAULT_SHADOW_ACCOUNT_FP = "0" * 64


def _minutes_before_close(hour_et: int, minute_et: int) -> int:
    return max(1, (16 * 60) - (hour_et * 60 + minute_et))


def resolve_next_path_a_session(
    now_utc: datetime,
    *,
    calendar: NYSEMarketCalendar | None = None,
    schedule: USMarketScheduleProvider | None = None,
) -> MarketSessionSchedule:
    """Return active or next open US equity session (early-close & holiday aware)."""
    provider = schedule or USMarketScheduleProvider(calendar=calendar)
    now_norm = normalize_utc(now_utc, "now_utc")
    today_et = now_norm.astimezone(_ET).date()
    today_sess = provider.session_for_date(today_et, now_utc=now_norm)
    if today_sess is not None and now_norm < today_sess.close_utc:
        return today_sess
    return provider.next_session(today_et, now_utc=now_norm)


def next_path_a_decision_window(
    now_utc: datetime,
    *,
    hour_et: int = 15,
    minute_et: int = 50,
    calendar: NYSEMarketCalendar | None = None,
    schedule: USMarketScheduleProvider | None = None,
) -> tuple[date, datetime, datetime]:
    """Return ``(session_date, decision_at_utc, close_at_utc)`` for next decision.

    Automatically adjusts to ``close - 10 min`` (e.g. ``12:50 ET``) on US equity
    early-close days (July 3, Black Friday, Christmas Eve, or exchange-announced
    half-days) and skips all annual & special/unscheduled market closures.
    """
    sess = resolve_next_path_a_session(now_utc, calendar=calendar, schedule=schedule)
    lead_min = _minutes_before_close(hour_et, minute_et)
    return (
        sess.session_date,
        sess.decision_utc(minutes_before_close=lead_min),
        sess.close_utc,
    )


def latest_reference_session_date(
    now_utc: datetime,
    *,
    calendar: NYSEMarketCalendar | None = None,
    schedule: USMarketScheduleProvider | None = None,
) -> date:
    """Return today's date if market has opened today, else prior open session."""
    provider = schedule or USMarketScheduleProvider(calendar=calendar)
    now_norm = normalize_utc(now_utc, "now_utc")
    today_et = now_norm.astimezone(_ET).date()
    today_sess = provider.session_for_date(today_et, now_utc=now_norm)
    if today_sess is not None and now_norm >= today_sess.open_utc + timedelta(
        minutes=1
    ):
        return today_et
    return provider.previous_session(today_et, now_utc=now_norm).session_date


class PathADesktopController:
    """Coordinates Path A state, live SIP refreshes, and daily 15:50 ET runs."""

    def __init__(
        self,
        *,
        data_root: Path = DEFAULT_BOT2_DATA_ROOT,
        config: PathAConfig | None = None,
        mode: ExecutionMode = ExecutionMode.READ_ONLY_SHADOW,
        shadow_account_equity_usd: Decimal = Decimal("10000.00"),
        account_fingerprint: str = _DEFAULT_SHADOW_ACCOUNT_FP,
        broker_adapter: PathABrokerAdapterProtocol | None = None,
        equity_fetcher: Callable[[], Decimal] | None = None,
        quote_fetcher: Callable[
            [Sequence[str], datetime], Mapping[str, PathAQuoteSnapshot]
        ]
        | None = None,
        snapshot_fetcher: Callable[[date, datetime], Mapping[str, PathASymbolSnapshot]]
        | None = None,
        alert_sink: IntradayAlertSinkProtocol | None = None,
        calendar: NYSEMarketCalendar | None = None,
        schedule_provider: USMarketScheduleProvider | None = None,
        order_registry_root: Path | None = None,
        live_adapter_factory: Callable[[], object] | None = None,
        robinhood_status_label: str = "OFF",
        discord_enabled: bool = False,
        sleep_guard: Bot2WindowsSleepGuard | None = None,
    ) -> None:
        self._data_root = data_root
        self._config = config or PathAConfig()
        self._mode = mode
        self._shadow_equity = shadow_account_equity_usd
        self._account_fingerprint = account_fingerprint
        self._broker_adapter = broker_adapter
        self._live_adapter_factory = live_adapter_factory
        self._alert_sink = alert_sink
        self._equity_fetcher = equity_fetcher
        self._quote_fetcher = quote_fetcher
        self._calendar = calendar or NYSEMarketCalendar()
        if schedule_provider is not None:
            self._schedule = schedule_provider
        elif snapshot_fetcher is None:
            cal_client = AlpacaMarketCalendarClient()
            self._schedule = USMarketScheduleProvider(
                calendar=self._calendar,
                live_calendar_fetcher=cal_client.fetch_calendar,
                live_clock_fetcher=cal_client.fetch_clock,
            )
        else:
            self._schedule = USMarketScheduleProvider(calendar=self._calendar)
        self._store = IntradayStateStore(default_bot2_db_path(data_root))
        reg_root = (
            order_registry_root
            if order_registry_root is not None
            else (
                SHARED_ORDER_REGISTRY_ROOT
                if snapshot_fetcher is None
                else data_root / "shared_order_registry"
            )
        )
        self._registry = SharedOrderOwnershipRegistry(reg_root)
        self._runner = PathADailyRunner(
            account_fingerprint=account_fingerprint,
            state_store=self._store,
            order_registry=self._registry,
            config=self._config,
            mode=mode,
            broker_adapter=broker_adapter,
            alert_sink=alert_sink,
        )
        if snapshot_fetcher is not None:
            self._snapshot_fetcher = snapshot_fetcher
        else:
            alpaca = AlpacaPathASnapshotFetcher(symbols=self._config.universe)

            def _fetch_combined(
                sd: date, ts: datetime
            ) -> dict[str, PathASymbolSnapshot]:
                rh_quotes: Mapping[str, PathAQuoteSnapshot] | None = None
                now_utc = datetime.now(UTC)
                sess = self._schedule.session_for_date(sd, now_utc=now_utc)
                in_regular_hours = (
                    sess is not None and sess.open_utc <= now_utc < sess.close_utc
                )
                if self._quote_fetcher is not None and in_regular_hours:
                    try:
                        rh_quotes = self._quote_fetcher(self._config.universe, ts)
                    except Exception:
                        if self._mode is ExecutionMode.LIVE_ARMED:
                            raise
                        self._append_headline(
                            "Robinhood quote cross-check unavailable; using Alpaca SIP"
                        )
                return alpaca.fetch_snapshots(
                    session_date=sd,
                    now_utc=ts,
                    robinhood_quotes=rh_quotes,
                )

            self._snapshot_fetcher = _fetch_combined

        self._loop_running = False
        self._last_equity = shadow_account_equity_usd
        self._robinhood_status_label = robinhood_status_label
        self._discord_enabled = discord_enabled
        self._last_watchlist: tuple[tuple[str, Decimal], ...] = ()
        self._last_prices: dict[str, Decimal] = {}
        self._watchlist_refresh_seconds = 0
        self._last_health_check_date: date | None = None
        self._sleep_guard = sleep_guard or Bot2WindowsSleepGuard(
            schedule=self._schedule
        )
        self._unclean_shutdown_notice: Bot2PostRebootDisarmedNotice | None = None
        discord_tag = "ON" if discord_enabled else "OFF"
        now_init = datetime.now(UTC)
        init_stamp = now_init.astimezone(_ET).strftime("%Y-%m-%d %H:%M:%S ET")
        self._headlines: list[str] = [
            f"[{init_stamp}] Initialized Path A ({mode.value}) | "
            f"RH={robinhood_status_label} | Discord={discord_tag} | "
            f"DB={self._store.db_path}"
        ]
        if mode is ExecutionMode.READ_ONLY_SHADOW:
            notice = consume_bot2_unclean_shutdown_notice(data_root)
            if notice is not None and notice.detected:
                self._unclean_shutdown_notice = notice
                self._append_headline(notice.message)
                self._store.record_path_a_lifecycle_event(
                    event_type="UNEXPECTED_SHUTDOWN_DISARMED",
                    execution_mode=ExecutionMode.READ_ONLY_SHADOW,
                    summary=notice.message,
                    recorded_at_utc=now_init,
                )
                if alert_sink is not None:
                    try:
                        alert_sink.emit(
                            event_type="UNEXPECTED_SHUTDOWN_DISARMED",
                            severity="WARNING",
                            summary=notice.message,
                            details={
                                "mode": ExecutionMode.READ_ONLY_SHADOW.value,
                                "recorded_at_utc": now_init.isoformat(),
                            },
                        )
                    except Exception:
                        pass
        else:
            try:
                write_bot2_armed_marker(
                    data_root,
                    armed_at_utc=now_init,
                    strategy=PATH_A_STRATEGY_ID,
                    account_fingerprint=account_fingerprint,
                )
            except Exception:
                pass
            self._store.record_path_a_lifecycle_event(
                event_type="LIVE_ARMED",
                execution_mode=ExecutionMode.LIVE_ARMED,
                summary=f"Booted LIVE_ARMED (FP12={account_fingerprint[:12]})",
                recorded_at_utc=now_init,
            )

    @property
    def data_root(self) -> Path:
        return self._data_root

    @property
    def config(self) -> PathAConfig:
        return self._config

    @property
    def shadow_equity(self) -> Decimal:
        return self._shadow_equity

    @property
    def discord_enabled(self) -> bool:
        return self._discord_enabled

    @property
    def robinhood_status_label(self) -> str:
        return self._robinhood_status_label

    @property
    def loop_running(self) -> bool:
        return self._loop_running

    @property
    def execution_mode(self) -> ExecutionMode:
        return self._mode

    @property
    def can_arm_live(self) -> bool:
        return (
            self._live_adapter_factory is not None or self._broker_adapter is not None
        )

    @property
    def store(self) -> IntradayStateStore:
        return self._store

    @property
    def watchlist_refresh_seconds(self) -> int:
        return self._watchlist_refresh_seconds

    @property
    def unclean_shutdown_notice(self) -> Bot2PostRebootDisarmedNotice | None:
        return self._unclean_shutdown_notice

    @property
    def sleep_guard(self) -> Bot2WindowsSleepGuard:
        return self._sleep_guard

    def is_in_regular_market_hours(self, now_utc: datetime) -> bool:
        """Return True only while today's US equity session is actively open."""
        now_norm = normalize_utc(now_utc, "now_utc")
        today_et = now_norm.astimezone(_ET).date()
        sess = self._schedule.session_for_date(today_et, now_utc=now_norm)
        return sess is not None and sess.open_utc <= now_norm < sess.close_utc

    def arm_live_mode(
        self,
        *,
        confirmation_phrase: str,
        expected_phrase: str = "ARM BOT2 PATH A LIVE ROBINHOOD ORDERS",
    ) -> tuple[bool, str]:
        """Fail-closed transition from READ_ONLY_SHADOW to LIVE_ARMED."""
        if confirmation_phrase.strip() != expected_phrase:
            return False, "Confirmation phrase did not match."
        latched, reason = self._store.get_kill_switch_latched()
        if latched:
            return False, f"Cannot arm while kill switch is latched ({reason})."
        if self._mode is ExecutionMode.LIVE_ARMED:
            return True, "Already armed in LIVE_ARMED mode."
        adapter: object | None = self._broker_adapter
        if adapter is None:
            if self._live_adapter_factory is None:
                return False, "Robinhood live adapter unavailable (offline mode)."
            try:
                adapter = self._live_adapter_factory()
            except Exception as exc:
                msg = f"Live Robinhood arming failed: {type(exc).__name__}: {exc}"
                self._append_headline(msg)
                return False, msg
        try:
            equity = adapter.fetch_account_equity_usd()  # type: ignore[attr-defined]
            acct_fp = str(adapter.account_fingerprint)  # type: ignore[attr-defined]
        except Exception as exc:
            msg = f"Live Robinhood pre-check failed: {type(exc).__name__}: {exc}"
            self._append_headline(msg)
            return False, msg

        self._broker_adapter = adapter  # type: ignore[assignment]
        self._account_fingerprint = acct_fp
        self._last_equity = equity
        self._equity_fetcher = adapter.fetch_account_equity_usd  # type: ignore[attr-defined]
        if hasattr(adapter, "fetch_live_quotes"):
            self._quote_fetcher = lambda syms, ts: adapter.fetch_live_quotes(  # noqa: E731
                syms, observed_at_utc=ts
            )  # type: ignore[attr-defined]
        self._mode = ExecutionMode.LIVE_ARMED
        self._robinhood_status_label = "LIVE_ARMED"
        self._runner = PathADailyRunner(
            account_fingerprint=acct_fp,
            state_store=self._store,
            order_registry=self._registry,
            config=self._config,
            mode=ExecutionMode.LIVE_ARMED,
            broker_adapter=self._broker_adapter,
            alert_sink=self._runner._alerts,  # noqa: SLF001
        )
        allocated, _ = compute_allocated_budget(
            account_equity_usd=equity, config=self._config
        )
        fp12 = acct_fp[:12]
        now_armed = datetime.now(UTC)
        try:
            write_bot2_armed_marker(
                self._data_root,
                armed_at_utc=now_armed,
                strategy=PATH_A_STRATEGY_ID,
                account_fingerprint=acct_fp,
            )
        except Exception:
            pass
        arm_summary = (
            f"LIVE ARMED on Robinhood MCP (FP12={fp12}) | "
            f"Budget=${allocated:,.2f} (of ${equity:,.2f})"
        )
        self._store.record_path_a_lifecycle_event(
            event_type="LIVE_ARMED",
            execution_mode=ExecutionMode.LIVE_ARMED,
            summary=arm_summary,
            recorded_at_utc=now_armed,
        )
        self._append_headline(arm_summary)
        return True, f"Armed LIVE on Robinhood MCP (FP12={fp12})"

    def disarm_to_shadow_mode(self) -> None:
        """Safely disarm from LIVE_ARMED back to READ_ONLY_SHADOW."""
        if self._mode is ExecutionMode.READ_ONLY_SHADOW:
            return
        self._mode = ExecutionMode.READ_ONLY_SHADOW
        self._broker_adapter = None
        self._robinhood_status_label = (
            "READ_ONLY" if self._equity_fetcher is not None else "OFF"
        )
        self._runner = PathADailyRunner(
            account_fingerprint=self._account_fingerprint,
            state_store=self._store,
            order_registry=self._registry,
            config=self._config,
            mode=ExecutionMode.READ_ONLY_SHADOW,
            broker_adapter=None,
            alert_sink=self._runner._alerts,  # noqa: SLF001
        )
        clear_bot2_armed_marker(self._data_root)
        self._store.record_path_a_lifecycle_event(
            event_type="DISARMED",
            execution_mode=ExecutionMode.READ_ONLY_SHADOW,
            summary="DISARMED back to READ_ONLY_SHADOW (zero live orders)",
            recorded_at_utc=datetime.now(UTC),
        )
        self._append_headline("DISARMED back to READ_ONLY_SHADOW (zero live orders)")

    def update_capital_settings(
        self,
        *,
        allocation_pct: Decimal,
        hard_cap_usd: Decimal | None,
        shadow_equity_usd: Decimal,
        allow_fractional_shares: bool | None = None,
        watchlist_refresh_seconds: int | None = None,
    ) -> None:
        """Apply updated capital & execution settings live without restart."""
        frac = (
            self._config.allow_fractional_shares
            if allow_fractional_shares is None
            else bool(allow_fractional_shares)
        )
        self._config = PathAConfig(
            account_allocation_fraction=allocation_pct / Decimal("100"),
            hard_capital_cap_usd=hard_cap_usd,
            allow_fractional_shares=frac,
        )
        self._runner._config = self._config  # noqa: SLF001
        self._shadow_equity = shadow_equity_usd
        if self._equity_fetcher is None:
            self._last_equity = shadow_equity_usd
        if watchlist_refresh_seconds is not None:
            self._watchlist_refresh_seconds = max(0, int(watchlist_refresh_seconds))
        cap_str = f"${hard_cap_usd:.2f}" if hard_cap_usd is not None else "None"
        frac_str = "fractional" if frac else "whole-only"
        self._append_headline(
            f"Settings updated: allocation={allocation_pct:.0f}% | "
            f"cap={cap_str} | {frac_str} | "
            f"refresh={self._watchlist_refresh_seconds}s"
        )

    def reconnect_robinhood_oauth(self) -> tuple[bool, str]:
        """Trigger a read-only Robinhood OAuth login/refresh (0 orders)."""
        from trading_bot.intraday_bot.robinhood_path_a_adapter import (
            build_windows_robinhood_path_a_adapter,
        )

        try:
            adapter = build_windows_robinhood_path_a_adapter(live_orders_enabled=False)
            equity = adapter.fetch_account_equity_usd()
            fp12 = adapter.account_fingerprint[:12]
            self._equity_fetcher = adapter.fetch_account_equity_usd
            self._quote_fetcher = lambda syms, ts: adapter.fetch_live_quotes(  # noqa: E731
                syms, observed_at_utc=ts
            )
            self._last_equity = equity
            if self._mode is ExecutionMode.READ_ONLY_SHADOW:
                self._robinhood_status_label = "READ_ONLY"
            self._append_headline(
                f"Robinhood OAuth reconnected (FP12={fp12}, equity=${equity:,.2f})"
            )
            return True, f"Reconnected (FP12={fp12}) — Equity: ${equity:,.2f}"
        except Exception as exc:
            code = f"{type(exc).__name__}: {exc}"
            self._append_headline(f"Robinhood OAuth reconnect failed: {code}")
            return False, f"Reconnect failed ({type(exc).__name__})"

    def reload_discord_notifier(
        self,
        notifier: IntradayAlertSinkProtocol | None,
        *,
        enabled: bool,
    ) -> None:
        """Hot-swap the Discord alert sink after Settings tab changes."""
        self._runner._alerts = notifier if enabled else None  # noqa: SLF001
        self._discord_enabled = enabled
        state = "ENABLED" if enabled else "DISABLED"
        self._append_headline(f"Discord alerts {state} (Credential Manager)")

    def test_robinhood_connection(self) -> tuple[bool, str]:
        """Run a read-only Robinhood equity probe and return sanitized status."""
        if self._equity_fetcher is None:
            return False, "Robinhood MCP disabled (launched without --use-robinhood)"
        try:
            equity = self._equity_fetcher()
            self._last_equity = equity
            self._append_headline(
                f"Robinhood read-only probe OK: equity=${equity:,.2f}"
            )
            return True, f"Connected (Read-Only) — Equity: ${equity:,.2f}"
        except Exception as exc:
            code = type(exc).__name__
            self._append_headline(f"Robinhood probe failed ({code})")
            return False, f"Unavailable ({code})"

    def close(self) -> None:
        self._sleep_guard.release()
        clear_bot2_armed_marker(self._data_root)
        self._store.close()

    def start_loop(self) -> None:
        self._loop_running = True
        self._sleep_guard.sync_for_active_loop(datetime.now(UTC), loop_running=True)
        self._append_headline("Daily loop STARTED (manual Start)")

    def stop_loop(self) -> None:
        self._loop_running = False
        self._sleep_guard.release()
        self._append_headline("Daily loop STOPPED (manual Stop)")

    def clear_kill_switch(self, now_utc: datetime) -> None:
        self._store.set_kill_switch_latched(
            False, reason="OPERATOR_CLEARED", now_utc=now_utc
        )
        self._store.record_path_a_lifecycle_event(
            event_type="KILL_SWITCH_CLEARED",
            execution_mode=self._mode,
            summary="Kill switch cleared by operator",
            recorded_at_utc=now_utc,
        )
        self._append_headline("Kill switch cleared by operator")

    def _append_headline(self, text: str) -> None:
        stamp = datetime.now(UTC).astimezone(_ET).strftime("%Y-%m-%d %H:%M:%S ET")
        self._headlines.insert(0, f"[{stamp}] {text}")
        del self._headlines[100:]

    def record_error(self, message: str) -> None:
        """Persist a sanitized worker error and alert Discord if LIVE_ARMED."""
        self._append_headline(message)
        if self._mode is ExecutionMode.LIVE_ARMED and self._runner._alerts is not None:  # noqa: SLF001
            try:
                self._runner._alerts.emit(  # noqa: SLF001
                    event_type="PATH_A_WORKER_ERROR",
                    severity="CRITICAL",
                    summary=f"LIVE WORKER ERROR: {message}",
                    details={
                        "mode": self._mode.value,
                        "recorded_at_utc": datetime.now(UTC).isoformat(),
                    },
                )
            except Exception:
                pass

    def maybe_run_pre_decision_health_check(
        self, now_utc: datetime
    ) -> tuple[bool, str] | None:
        """Run one pre-decision health probe ~15m before daily execution."""
        if not self._loop_running:
            return None
        now_norm = normalize_utc(now_utc, "now_utc")
        if not self._schedule.is_trading_day(now_norm):
            return None
        session_date, decision_utc, _ = next_path_a_decision_window(
            now_norm,
            hour_et=self._config.decision_hour_et,
            minute_et=self._config.decision_minute_et,
            calendar=self._calendar,
            schedule=self._schedule,
        )
        if self._last_health_check_date == session_date:
            return None
        if not (decision_utc - timedelta(minutes=15) <= now_norm < decision_utc):
            return None
        self._last_health_check_date = session_date
        issues: list[str] = []
        if self._equity_fetcher is not None:
            try:
                self._last_equity = self._equity_fetcher()
            except Exception as exc:
                issues.append(f"Robinhood OAuth/equity ({type(exc).__name__})")
        if issues:
            msg = f"Pre-decision health warning ({session_date}): {', '.join(issues)}"
            self._append_headline(msg)
            if self._runner._alerts is not None:  # noqa: SLF001
                try:
                    self._runner._alerts.emit(  # noqa: SLF001
                        event_type="PATH_A_HEALTH_CHECK",
                        severity="WARNING",
                        summary=msg,
                        details={
                            "mode": self._mode.value,
                            "session_date": session_date.isoformat(),
                            "recorded_at_utc": now_norm.isoformat(),
                        },
                    )
                except Exception:
                    pass
            return False, msg
        msg = f"Pre-decision health OK ({session_date.isoformat()})"
        self._append_headline(msg)
        return True, msg

    def _resolve_equity(self) -> Decimal:
        if self._equity_fetcher is not None:
            try:
                self._last_equity = self._equity_fetcher()
            except Exception:
                if self._mode is ExecutionMode.LIVE_ARMED:
                    raise
                self._append_headline(
                    "Robinhood equity fetch unavailable; using shadow equity fallback"
                )
        return self._last_equity

    def build_snapshot(self, now_utc: datetime) -> PathADashboardSnapshot:
        """Build an immutable dashboard snapshot without blocking on network I/O."""
        now_norm = normalize_utc(now_utc, "now_utc")
        self._sleep_guard.sync_for_active_loop(
            now_norm, loop_running=self._loop_running
        )
        lead_min = _minutes_before_close(
            self._config.decision_hour_et, self._config.decision_minute_et
        )
        sess = resolve_next_path_a_session(
            now_norm, calendar=self._calendar, schedule=self._schedule
        )
        session_date = sess.session_date
        decision_utc = sess.decision_utc(minutes_before_close=lead_min)
        decision_label = sess.decision_label_et(minutes_before_close=lead_min)
        shadow_only = self._mode is ExecutionMode.READ_ONLY_SHADOW
        open_pos = self._store.list_open_path_a_positions(shadow_only=shadow_only)
        latched, latch_reason = self._store.get_kill_switch_latched()
        allocated, _ = compute_allocated_budget(
            account_equity_usd=self._last_equity,
            config=self._config,
        )
        if self._store.has_completed_path_a_run(
            session_date, execution_mode=self._mode
        ):
            countdown = f"{session_date.isoformat()} {decision_label} Cycle: COMPLETED"
        else:
            prefix = "[RUNNING] " if self._loop_running else "[STOPPED] "
            countdown = prefix + compute_path_a_countdown(
                now_utc=now_norm,
                decision_at_utc=decision_utc,
                decision_label=decision_label,
            )
        return PathADashboardSnapshot(
            execution_mode=self._mode,
            kill_switch_active=latched,
            kill_switch_reason=latch_reason,
            session_date_iso=session_date.isoformat(),
            account_equity_usd=self._last_equity,
            allocated_budget_usd=allocated,
            allocation_pct=self._config.account_allocation_fraction * Decimal("100"),
            max_positions=self._config.max_positions,
            countdown_text=countdown,
            open_positions=open_pos,
            watchlist_ibs=self._last_watchlist,
            current_prices=tuple(sorted(self._last_prices.items())),
            recent_alert_headlines=tuple(self._headlines),
            equity_curve=self._store.list_path_a_equity_curve(
                execution_mode=self._mode
            ),
            closed_positions=self._store.list_closed_path_a_positions(
                shadow_only=shadow_only
            ),
            daily_runs=self._store.list_path_a_daily_runs(execution_mode=self._mode),
            slippage_summary=self._store.get_path_a_slippage_summary(
                execution_mode=self._mode
            ),
        )

    def refresh_watchlist(self, now_utc: datetime) -> PathADashboardSnapshot:
        """Fetch latest 24-ETF SIP snapshots (read-only) and update IBS watchlist."""
        now_norm = normalize_utc(now_utc, "now_utc")
        ref_date = latest_reference_session_date(
            now_norm, calendar=self._calendar, schedule=self._schedule
        )
        ref_sess = self._schedule.session_for_date(ref_date, now_utc=now_norm)
        ref_close_utc = (
            ref_sess.close_utc
            if ref_sess is not None
            else datetime.combine(ref_date, time(16, 0), tzinfo=_ET).astimezone(UTC)
        )
        query_end = (
            min(now_norm, ref_close_utc)
            if ref_date == now_norm.astimezone(_ET).date()
            else ref_close_utc
        )
        equity = self._resolve_equity()
        snapshots = self._snapshot_fetcher(ref_date, query_end)
        self._last_prices = {s: snap.current_price for s, snap in snapshots.items()}
        shadow_only = self._mode is ExecutionMode.READ_ONLY_SHADOW
        open_pos = self._store.list_open_path_a_positions(shadow_only=shadow_only)
        if self._quote_fetcher is not None and open_pos:
            open_syms = tuple(dict.fromkeys(p.symbol for p in open_pos))
            try:
                live_quotes = self._quote_fetcher(open_syms, now_norm)
                for sym, quote in live_quotes.items():
                    if quote.last_price > Decimal("0"):
                        self._last_prices[sym] = quote.last_price
            except Exception:
                pass
        plan = evaluate_path_a_decision(
            session_date=ref_date,
            evaluated_at_utc=now_norm,
            account_equity_usd=equity,
            snapshots_by_symbol=snapshots,
            open_positions=open_pos,
            config=self._config,
        )
        self._last_watchlist = plan.watchlist_ibs
        qual_count = sum(
            1
            for _, ibs in plan.watchlist_ibs
            if ibs <= self._config.ibs_entry_threshold
        )
        self._append_headline(
            f"Watchlist refreshed ({ref_date.isoformat()}): "
            f"{qual_count} ETFs with IBS <= {self._config.ibs_entry_threshold}"
        )
        return self.build_snapshot(now_norm)

    def maybe_run_scheduled_cycle(
        self, now_utc: datetime
    ) -> PathADailyRunReport | None:
        """Execute today's decision cycle if loop is running and inside window."""
        if not self._loop_running:
            return None
        now_norm = normalize_utc(now_utc, "now_utc")
        if not self._schedule.is_trading_day(now_norm):
            return None
        session_date, decision_utc, close_utc = next_path_a_decision_window(
            now_norm,
            hour_et=self._config.decision_hour_et,
            minute_et=self._config.decision_minute_et,
            calendar=self._calendar,
            schedule=self._schedule,
        )
        if not (decision_utc <= now_norm < close_utc - timedelta(seconds=30)):
            return None
        if self._store.has_completed_path_a_run(
            session_date, execution_mode=self._mode
        ):
            return None
        is_open, clock_reason = self._schedule.verify_market_open_for_execution(
            require_live_clock=self._mode is ExecutionMode.LIVE_ARMED,
        )
        if not is_open:
            self._append_headline(
                f"Cycle {session_date.isoformat()} SKIPPED ({clock_reason})"
            )
            return None

        equity = self._resolve_equity()
        snapshots = self._snapshot_fetcher(session_date, now_norm)
        self._last_prices = {s: snap.current_price for s, snap in snapshots.items()}
        report = self._runner.run_daily_cycle(
            session_date=session_date,
            now_utc=now_norm,
            account_equity_usd=equity,
            snapshots_by_symbol=snapshots,
        )
        if report.plan is not None:
            self._last_watchlist = report.plan.watchlist_ibs
        headline = (
            f"Cycle {session_date.isoformat()} {report.status}: "
            f"exits={report.exits_executed} entries={report.entries_executed} "
            f"open={len(report.open_positions_after)}/{self._config.max_positions}"
        )
        if report.notes:
            headline = f"{headline} | {report.notes}"
        self._append_headline(headline)
        return report

    def trigger_kill_switch(self, now_utc: datetime) -> int:
        """Latch kill switch, stop loop, and flatten ONLY Bot 2's tracked lots."""
        now_norm = normalize_utc(now_utc, "now_utc")
        self._loop_running = False
        self._sleep_guard.release()
        clear_bot2_armed_marker(self._data_root)
        ref_date = latest_reference_session_date(
            now_norm, calendar=self._calendar, schedule=self._schedule
        )
        prices = dict(self._last_prices)
        if self._mode is ExecutionMode.LIVE_ARMED and self._quote_fetcher is not None:
            open_live = self._store.list_open_path_a_positions(shadow_only=False)
            if open_live:
                try:
                    fresh = self._quote_fetcher(
                        tuple(p.symbol for p in open_live), now_norm
                    )
                    for sym, q in fresh.items():
                        prices[sym] = q.last_price
                except Exception:
                    pass
        closed = self._runner.trigger_emergency_flatten(
            session_date=ref_date,
            now_utc=now_norm,
            reference_prices=prices,
            reason="OPERATOR_KILL_SWITCH",
        )
        self._store.record_path_a_lifecycle_event(
            event_type="KILL_SWITCH_LATCHED",
            execution_mode=self._mode,
            summary=f"KILL SWITCH LATCHED: flattened {closed} Bot 2 Path A lots",
            recorded_at_utc=now_norm,
        )
        self._append_headline(
            f"KILL SWITCH LATCHED: flattened {closed} Bot 2 Path A lots"
        )
        return closed
