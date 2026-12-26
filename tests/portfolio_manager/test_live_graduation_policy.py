"""Tests for Phase 5 live graduation policy, drawdown breaker, and arming expiry."""

from __future__ import annotations

import json
import os
from argparse import Namespace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from trading_bot.portfolio_manager.gui_preferences import PortfolioManagerPreferences
from trading_bot.portfolio_manager.live_graduation_policy import (
    LiveGraduationPolicy,
    LiveGraduationPolicyError,
    LivePolicyTier,
    evaluate_arming_expiry,
    evaluate_drawdown_circuit_breaker,
    load_graduation_policy,
    resolve_effective_session_caps,
    save_graduation_policy,
)


def test_graduation_policy_tier_bounds_and_persistence(tmp_path: Path) -> None:
    # Default loads MICRO_PILOT safely when file absent.
    default_pol = load_graduation_policy(tmp_path)
    assert default_pol.tier is LivePolicyTier.MICRO_PILOT
    assert default_pol.max_order_notional_usd == Decimal("50.00")

    # Micro-pilot rejects order cap above $250 hard ceiling.
    with pytest.raises(
        LiveGraduationPolicyError, match="MAX_ORDER_NOTIONAL_OUT_OF_BOUNDS"
    ):
        LiveGraduationPolicy(
            tier=LivePolicyTier.MICRO_PILOT,
            max_order_notional_usd=Decimal("300.00"),
            max_session_notional_usd=Decimal("400.00"),
        )

    # Scaled portfolio persists and reloads cleanly.
    scaled = LiveGraduationPolicy(
        tier=LivePolicyTier.SCALED_PORTFOLIO,
        max_order_notional_usd=Decimal("5000.00"),
        max_session_notional_usd=Decimal("10000.00"),
        max_orders_per_session=4,
        max_order_equity_pct=Decimal("20.0"),
        max_daily_turnover_pct=Decimal("40.0"),
        drawdown_circuit_breaker_pct=Decimal("8.0"),
        arming_validity_days=7,
    )
    saved = save_graduation_policy(scaled, tmp_path)
    assert saved.is_file()
    reloaded = load_graduation_policy(tmp_path)
    assert reloaded == scaled


def test_effective_session_caps_scale_with_equity_and_respect_dollar_ceiling() -> None:
    scaled = LiveGraduationPolicy(
        tier=LivePolicyTier.SCALED_PORTFOLIO,
        max_order_notional_usd=Decimal("5000.00"),
        max_session_notional_usd=Decimal("10000.00"),
        max_order_equity_pct=Decimal("25.0"),
        max_daily_turnover_pct=Decimal("50.0"),
    )
    # On $10,000 equity: 25% = $2,500 order cap, 50% = $5,000 session cap.
    caps_small = resolve_effective_session_caps(Decimal("10000.00"), scaled)
    assert caps_small.effective_order_cap_usd == Decimal("2500.00")
    assert caps_small.effective_session_cap_usd == Decimal("5000.00")

    # On $100,000 equity: bounded by owner's hard $5,000 / $10,000 ceiling!
    caps_large = resolve_effective_session_caps(Decimal("100000.00"), scaled)
    assert caps_large.effective_order_cap_usd == Decimal("5000.00")
    assert caps_large.effective_session_cap_usd == Decimal("10000.00")


def test_drawdown_circuit_breaker_and_arming_expiry() -> None:
    policy = LiveGraduationPolicy(
        drawdown_circuit_breaker_pct=Decimal("10.0"),
        arming_validity_days=7,
    )
    ok_eval = evaluate_drawdown_circuit_breaker(
        current_equity=Decimal("950.00"),
        high_water_mark_equity=Decimal("1000.00"),
        policy=policy,
    )
    assert ok_eval.tripped is False
    assert ok_eval.drawdown_pct == Decimal("5.00")

    tripped_eval = evaluate_drawdown_circuit_breaker(
        current_equity=Decimal("895.00"),
        high_water_mark_equity=Decimal("1000.00"),
        policy=policy,
    )
    assert tripped_eval.tripped is True
    assert tripped_eval.drawdown_pct == Decimal("10.50")

    armed_at = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
    active = evaluate_arming_expiry(
        armed_at_utc=armed_at,
        now_utc=armed_at + timedelta(days=3),
        policy=policy,
    )
    assert active.expired is False
    assert active.remaining_seconds > 0

    expired = evaluate_arming_expiry(
        armed_at_utc=armed_at,
        now_utc=armed_at + timedelta(days=7, seconds=1),
        policy=policy,
    )
    assert expired.expired is True
    assert expired.remaining_seconds == 0


def test_risk_page_saves_graduation_policy_to_data_root(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import (
        QApplication,
        QComboBox,
        QDoubleSpinBox,
        QPushButton,
        QSpinBox,
    )

    from trading_bot.portfolio_manager.application import build_application_service
    from trading_bot.portfolio_manager.operational_window import PortfolioManagerWindow

    app = QApplication.instance() or QApplication([])
    assert app is not None

    args = Namespace(
        demo="pm1",
        mode="shadow",
        state_root=tmp_path / "state",
        research_interval=0.0,
        theme="dark",
        market_inputs_dir=None,
        shadow_observation_json=None,
        shadow_strategy="low_turn_dual_trend",
        withdrawal_reserve_pct=Decimal("10"),
        universe="SPY,QQQ,SHY,IEF",
        open_buffer_minutes=5,
        close_buffer_minutes=5,
        whole_shares_only=False,
        pivot_evidence_json=None,
    )
    service = build_application_service(args)
    window = PortfolioManagerWindow(
        service,
        data_root=tmp_path,
        preferences=PortfolioManagerPreferences(),
    )
    try:
        tier_combo = window.findChild(QComboBox, "pmGradTierCombo")
        breaker_spin = window.findChild(QDoubleSpinBox, "pmGradBreakerSpin")
        days_spin = window.findChild(QSpinBox, "pmGradArmingDaysSpin")
        save_btn = window.findChild(QPushButton, "pmSaveGraduationPolicy")
        assert tier_combo is not None
        assert breaker_spin is not None
        assert days_spin is not None
        assert save_btn is not None

        idx = tier_combo.findData(LivePolicyTier.SCALED_PORTFOLIO.value)
        tier_combo.setCurrentIndex(idx)
        breaker_spin.setValue(12.0)
        days_spin.setValue(14)
        save_btn.click()
        app.processEvents()

        reloaded = load_graduation_policy(tmp_path)
        assert reloaded.tier is LivePolicyTier.SCALED_PORTFOLIO
        assert reloaded.drawdown_circuit_breaker_pct == Decimal("12.0")
        assert reloaded.arming_validity_days == 14
    finally:
        window.close()
        app.processEvents()


def test_scaled_portfolio_caps_roundtrip_strategy_k_8_orders_and_prod_ui(
    tmp_path: Path,
) -> None:
    """SCALED_PORTFOLIO persists custom caps and flows into prime-live & UI."""
    from argparse import Namespace

    from PySide6.QtWidgets import (
        QApplication,
        QCheckBox,
        QComboBox,
        QDoubleSpinBox,
        QFrame,
        QLabel,
        QPushButton,
        QSpinBox,
        QTableWidget,
    )

    from trading_bot.portfolio_manager.application import build_application_service
    from trading_bot.portfolio_manager.discord_alerts import (
        AlertCategory,
        AlertEvent,
        AlertSeverity,
        DiscordAlertNotifier,
    )
    from trading_bot.portfolio_manager.gui_preferences import (
        PortfolioManagerPreferences,
    )
    from trading_bot.portfolio_manager.live_graduation_policy import (
        DEFAULT_WEEKLY_ARMING_VALIDITY_DAYS,
        GRADUATION_POLICY_FILENAME,
        GRADUATION_POLICY_SCHEMA,
    )
    from trading_bot.portfolio_manager.operational_window import PortfolioManagerWindow

    # 1. Missing arming_validity_days falls back to 7 (weekly), not 1
    cfg_dir = tmp_path / "fallback_test" / "config"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / GRADUATION_POLICY_FILENAME).write_text(
        json.dumps(
            {
                "schema": GRADUATION_POLICY_SCHEMA,
                "tier": "MICRO_PILOT",
                "max_order_notional_usd": "50.00",
                "max_session_notional_usd": "100.00",
            }
        ),
        encoding="utf-8",
    )
    assert (
        load_graduation_policy(tmp_path / "fallback_test").arming_validity_days
        == DEFAULT_WEEKLY_ARMING_VALIDITY_DAYS
    )

    # 2. Discord alerts carry [BOT 1 PM] tag for Bot 1 / Bot 2 coexistence
    content = DiscordAlertNotifier().format_content(
        AlertEvent(
            category=AlertCategory.SESSION_SUMMARY,
            severity=AlertSeverity.INFO,
            title="Session Completed",
            message="All clean.",
        )
    )
    assert content.startswith("**[BOT 1 PM] [INFO | SESSION_SUMMARY]")

    app = QApplication.instance() or QApplication([])
    assert app is not None

    args = Namespace(
        demo="pm1",
        mode="shadow",
        state_root=tmp_path / "state",
        research_interval=0.0,
        theme="dark",
        market_inputs_dir=None,
        shadow_observation_json=None,
        shadow_strategy="strategy_k",
        withdrawal_reserve_pct=Decimal("10"),
        universe="SPY,QQQ,SHY,IEF",
        open_buffer_minutes=5,
        close_buffer_minutes=5,
        whole_shares_only=False,
        pivot_evidence_json=None,
    )
    service = build_application_service(args)
    window = PortfolioManagerWindow(
        service,
        data_root=tmp_path,
        preferences=PortfolioManagerPreferences(shadow_strategy="strategy_k"),
    )
    try:
        tier_combo = window.findChild(QComboBox, "pmGradTierCombo")
        turnover_spin = window.findChild(QDoubleSpinBox, "pmGradTurnoverPctSpin")
        order_spin = window.findChild(QDoubleSpinBox, "pmPilotMaxOrder")
        session_spin = window.findChild(QDoubleSpinBox, "pmPilotMaxSession")
        orders_spin = window.findChild(QSpinBox, "pmPilotMaxOrders")
        strat_combo = window.findChild(QComboBox, "pmPilotStrategy")
        save_btn = window.findChild(QPushButton, "pmSaveGraduationPolicy")
        holdings_tbl = window.findChild(QTableWidget, "portfolioManagerHoldings")
        discord_card = window.findChild(QFrame, "pmDiscordAlertCard")
        startup_chk = window.findChild(QCheckBox, "pmStartupToggle")
        dd_label = window.findChild(QLabel, "pmGradBreakerLiveStatus")

        assert tier_combo is not None and turnover_spin is not None
        assert order_spin is not None and session_spin is not None
        assert orders_spin is not None and strat_combo is not None
        assert save_btn is not None and holdings_tbl is not None
        assert discord_card is not None and startup_chk is not None
        assert dd_label is not None

        # Holdings table now includes Market value & Weight columns (8 total)
        assert holdings_tbl.columnCount() == 8
        assert holdings_tbl.horizontalHeaderItem(5).text() == "Market value"
        assert holdings_tbl.horizontalHeaderItem(6).text() == "Weight"

        # Switch to SCALED_PORTFOLIO: spinbox ceilings widen immediately
        tier_combo.setCurrentIndex(
            tier_combo.findData(LivePolicyTier.SCALED_PORTFOLIO.value)
        )
        app.processEvents()
        assert order_spin.maximum() >= 100000.0
        assert orders_spin.maximum() == 10

        # Selecting strategy_k in SCALED_PORTFOLIO recommends 8 orders (4+4)
        strat_combo.setCurrentIndex(strat_combo.findData("low_turn_dual_trend"))
        strat_combo.setCurrentIndex(strat_combo.findData("strategy_k"))
        app.processEvents()
        assert orders_spin.value() == 8

        # Set custom scaled caps and save
        order_spin.setValue(1500.0)
        session_spin.setValue(6000.0)
        turnover_spin.setValue(75.0)
        save_btn.click()
        app.processEvents()

        reloaded = load_graduation_policy(tmp_path)
        assert reloaded.tier is LivePolicyTier.SCALED_PORTFOLIO
        assert reloaded.max_order_notional_usd == Decimal("1500.00")
        assert reloaded.max_session_notional_usd == Decimal("6000.00")
        assert reloaded.max_orders_per_session == 8
        assert reloaded.max_daily_turnover_pct == Decimal("75.0")

        # One-shot _build_pilot_gui_config carries graduation_policy & scaled caps
        gui_cfg = window._build_pilot_gui_config()
        assert gui_cfg.graduation_policy is not None
        assert gui_cfg.graduation_policy.tier is LivePolicyTier.SCALED_PORTFOLIO
        assert gui_cfg.max_order_notional == Decimal("1500.00")
        assert gui_cfg.max_session_notional == Decimal("6000.00")
        assert gui_cfg.max_orders_per_session == 8
    finally:
        window.close()
        app.processEvents()

    # Re-opening the window restores persisted SCALED_PORTFOLIO caps cleanly
    window2 = PortfolioManagerWindow(
        service,
        data_root=tmp_path,
        preferences=PortfolioManagerPreferences(shadow_strategy="strategy_k"),
    )
    try:
        assert window2.findChild(QDoubleSpinBox, "pmPilotMaxOrder").value() == 1500.0
        assert window2.findChild(QDoubleSpinBox, "pmPilotMaxSession").value() == 6000.0
        assert window2.findChild(QSpinBox, "pmPilotMaxOrders").value() == 8

        # Live execution controls' own Save caps button persists updates too
        window2.findChild(QDoubleSpinBox, "pmPilotMaxOrder").setValue(2500.0)
        pilot_save_btn = window2.findChild(QPushButton, "pmPilotSaveCaps")
        assert pilot_save_btn is not None and pilot_save_btn.isEnabled()
        pilot_save_btn.click()
        app.processEvents()
        assert load_graduation_policy(tmp_path).max_order_notional_usd == Decimal(
            "2500.00"
        )
    finally:
        window2.close()
        app.processEvents()


def test_all_portfolio_manager_direct_calls_match_signatures() -> None:
    """AST invariant: direct calls to trading_bot callables match signatures."""
    import ast
    import importlib
    import inspect

    import trading_bot.portfolio_manager as pm_pkg

    pm_dir = Path(pm_pkg.__file__).resolve().parent
    mismatches: list[tuple[str, int, str, str]] = []
    checked = 0
    for py_path in sorted(pm_dir.glob("*.py")):
        if py_path.stem == "__init__":
            continue
        mod = importlib.import_module(f"trading_bot.portfolio_manager.{py_path.stem}")
        tree = ast.parse(py_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
                continue
            fn = getattr(mod, node.func.id, None)
            if not (
                callable(fn)
                and getattr(fn, "__module__", "").startswith("trading_bot.")
            ):
                continue
            if any(isinstance(a, ast.Starred) for a in node.args) or any(
                k.arg is None for k in node.keywords
            ):
                continue
            try:
                sig = inspect.signature(fn)
            except (ValueError, TypeError):
                continue
            checked += 1
            pos = [object() for _ in node.args]
            kw = {k.arg: object() for k in node.keywords if k.arg is not None}
            try:
                sig.bind(*pos, **kw)
            except TypeError as exc:
                mismatches.append((py_path.name, node.lineno, node.func.id, str(exc)))
    assert checked > 100
    assert mismatches == [], f"Call-signature mismatches found: {mismatches}"


def test_pre_open_health_check_uses_keyword_only_refresh_and_live_prefs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pre-open health check calls keyword-only refresh_live_shadow_inputs."""
    from argparse import Namespace
    from types import SimpleNamespace

    from PySide6.QtWidgets import QApplication, QMessageBox

    import trading_bot.portfolio_manager.operational_window as ow
    from trading_bot.portfolio_manager.application import build_application_service
    from trading_bot.portfolio_manager.gui_autonomous_live_loop import (
        ContinuousLiveSnapshot,
        ContinuousLiveState,
    )
    from trading_bot.portfolio_manager.gui_preferences import (
        PortfolioManagerPreferences,
    )
    from trading_bot.portfolio_manager.operational_window import (
        PortfolioManagerWindow,
    )

    app = QApplication.instance() or QApplication([])
    initial_prefs = PortfolioManagerPreferences(
        shadow_strategy="strategy_k",
        withdrawal_reserve_pct=Decimal("10.0"),
    )

    captured: dict[str, object] = {}

    class _DummyController:
        def __init__(self, **kwargs: object) -> None:
            captured["pre_open_check_fn"] = kwargs["pre_open_check_fn"]
            self.snapshot = ContinuousLiveSnapshot(
                state=ContinuousLiveState.WAITING_FOR_OPEN,
                armed=True,
                message="armed",
            )

        def run_forever(self) -> None:
            return None

        def request_stop(self) -> None:
            return None

    refresh_calls: list[dict[str, object]] = []

    def _strict_kwonly_refresh(
        *, data_root: Path, preferences: PortfolioManagerPreferences
    ) -> SimpleNamespace:
        refresh_calls.append({"data_root": data_root, "preferences": preferences})
        return SimpleNamespace(quotes_count=14, valuation_session="2026-12-23")

    monkeypatch.setattr(ow, "ContinuousLiveController", _DummyController)
    monkeypatch.setattr(ow, "refresh_live_shadow_inputs", _strict_kwonly_refresh)
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(lambda *args, **kwargs: QMessageBox.StandardButton.Yes),
    )

    args = Namespace(
        demo="pm1",
        mode="shadow",
        state_root=tmp_path / "state",
        research_interval=0.0,
        theme="dark",
        market_inputs_dir=None,
        shadow_observation_json=None,
        shadow_strategy="strategy_k",
        withdrawal_reserve_pct=Decimal("10"),
        universe="SPY,QQQ,SHY,IEF",
        open_buffer_minutes=5,
        close_buffer_minutes=5,
        whole_shares_only=False,
        pivot_evidence_json=None,
    )
    service = build_application_service(args)
    window = PortfolioManagerWindow(
        service,
        data_root=tmp_path,
        preferences=initial_prefs,
        auto_refresh_fn=None,
    )
    try:
        window._toggle_continuous_live()
        app.processEvents()
        pre_open_fn = captured["pre_open_check_fn"]
        assert callable(pre_open_fn)

        # Update live preferences after arming and verify pre-open uses them
        window._preferences = PortfolioManagerPreferences(
            shadow_strategy="strategy_k",
            withdrawal_reserve_pct=Decimal("2.0"),
        )

        result = pre_open_fn(datetime(2026, 12, 24, 14, 0, tzinfo=UTC))
        assert result == {
            "ok": True,
            "kill_switch_engaged": False,
            "quotes_count": 14,
            "valuation_session": "2026-12-23",
        }
        assert len(refresh_calls) == 1
        assert refresh_calls[0]["data_root"] == tmp_path
        assert refresh_calls[0]["preferences"].withdrawal_reserve_pct == Decimal("2.0")
    finally:
        window.close()
        app.processEvents()


def test_local_ui_poll_interval_persists_across_replace_service_and_restart(
    tmp_path: Path,
) -> None:
    """Setting Local UI poll interval persists across refresh and restart."""
    from argparse import Namespace

    from PySide6.QtWidgets import QApplication, QDoubleSpinBox

    from trading_bot.portfolio_manager.application import build_application_service
    from trading_bot.portfolio_manager.gui_preferences import (
        PortfolioManagerPreferences,
        load_preferences,
    )
    from trading_bot.portfolio_manager.operational_window import PortfolioManagerWindow

    app = QApplication.instance() or QApplication([])
    args = Namespace(
        demo="pm1",
        mode="shadow",
        state_root=tmp_path / "state",
        research_interval=0.0,
        theme="dark",
        market_inputs_dir=None,
        shadow_observation_json=None,
        shadow_strategy="strategy_k",
        withdrawal_reserve_pct=Decimal("10"),
        universe="SPY,QQQ,SHY,IEF",
        open_buffer_minutes=5,
        close_buffer_minutes=5,
        whole_shares_only=False,
        pivot_evidence_json=None,
    )
    service1 = build_application_service(args)
    window1 = PortfolioManagerWindow(
        service1,
        data_root=tmp_path,
        preferences=PortfolioManagerPreferences(shadow_strategy="strategy_k"),
    )
    try:
        spin = window1.findChild(QDoubleSpinBox, "portfolioManagerResearchInterval")
        assert spin is not None
        spin.setValue(45.0)
        app.processEvents()
        assert service1.research_interval == 45.0
        assert load_preferences(tmp_path).research_interval_seconds == 45.0

        # Swapping in a fresh service (like Refresh live data) preserves interval
        service2 = build_application_service(args)
        assert service2.research_interval == 0.0
        window1.replace_service(service2, start_immediately=False)
        assert service2.research_interval == 45.0
        assert spin.value() == 45.0
    finally:
        window1.close()
        app.processEvents()

    # Re-opening window restores persisted interval instead of resetting to 0
    reloaded_prefs = load_preferences(tmp_path)
    service3 = build_application_service(args)
    window2 = PortfolioManagerWindow(
        service3,
        data_root=tmp_path,
        preferences=reloaded_prefs,
    )
    try:
        spin2 = window2.findChild(QDoubleSpinBox, "portfolioManagerResearchInterval")
        assert spin2 is not None
        assert spin2.value() == 45.0
        assert service3.research_interval == 45.0
        assert window2._live_poll_timer.isActive()
        assert window2._live_poll_timer.interval() == 45000
    finally:
        window2.close()
        app.processEvents()


def test_live_poll_timer_triggers_auto_refresh_and_respects_guards(
    tmp_path: Path,
) -> None:
    """Live UI poll timer fires read-only refresh and skips during live execution."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from argparse import Namespace

    from PySide6.QtWidgets import QApplication, QDoubleSpinBox, QLabel

    from trading_bot.portfolio_manager.application import build_application_service
    from trading_bot.portfolio_manager.gui_autonomous_live_loop import (
        ContinuousLiveSnapshot,
        ContinuousLiveState,
    )
    from trading_bot.portfolio_manager.gui_preferences import (
        PortfolioManagerPreferences,
    )
    from trading_bot.portfolio_manager.operational_window import (
        PortfolioManagerWindow,
    )

    app = QApplication.instance() or QApplication([])
    args = Namespace(
        demo="pm1",
        mode="shadow",
        state_root=tmp_path / "state",
        research_interval=0.0,
        theme="dark",
        market_inputs_dir=None,
        shadow_observation_json=None,
        shadow_strategy="strategy_k",
        withdrawal_reserve_pct=Decimal("0"),
        universe="SPY,QQQ,SHY,IEF",
        open_buffer_minutes=5,
        close_buffer_minutes=5,
        whole_shares_only=False,
        pivot_evidence_json=None,
    )
    service = build_application_service(args)
    triggered: list[str] = []
    window = PortfolioManagerWindow(
        service,
        data_root=tmp_path,
        preferences=PortfolioManagerPreferences(
            shadow_strategy="strategy_k",
            research_interval_seconds=0.0,
        ),
    )
    window._trigger_auto_refresh = lambda: triggered.append("refresh")  # type: ignore[method-assign]
    try:
        assert not window._live_poll_timer.isActive()
        spin = window.findChild(QDoubleSpinBox, "portfolioManagerResearchInterval")
        status_label = window.findChild(QLabel, "pmLivePollStatus")
        assert spin is not None
        assert status_label is not None
        assert "off" in status_label.text().lower()

        # Values below 30s clamp to the 30s production floor
        spin.setValue(5.0)
        app.processEvents()
        assert window._live_poll_timer.isActive()
        assert window._live_poll_timer.interval() == 30000
        assert "30 s" in status_label.text()

        # Value >= 30s uses the exact requested cadence
        spin.setValue(300.0)
        app.processEvents()
        assert window._live_poll_timer.isActive()
        assert window._live_poll_timer.interval() == 300000
        assert "300 s" in status_label.text()

        # Tick triggers auto-refresh when idle or WAITING_FOR_OPEN
        window._continuous_live_snapshot = ContinuousLiveSnapshot(
            state=ContinuousLiveState.WAITING_FOR_OPEN,
            armed=True,
            message="waiting",
        )
        window._on_live_poll_tick()
        assert len(triggered) == 1

        # Tick skips during active live execution or pre-open/post-session work
        for busy_state in (
            ContinuousLiveState.PRE_OPEN_HEALTH_CHECK,
            ContinuousLiveState.RUNNING_LIVE_SESSION,
            ContinuousLiveState.POST_SESSION_MAINTENANCE,
        ):
            window._continuous_live_snapshot = ContinuousLiveSnapshot(
                state=busy_state,
                armed=True,
                message="busy",
            )
            window._on_live_poll_tick()
        assert len(triggered) == 1

        # Tick skips if a live refresh is already in flight
        window._continuous_live_snapshot = None
        window._busy.add("live-shadow-refresh")
        window._on_live_poll_tick()
        assert len(triggered) == 1
        window._busy.discard("live-shadow-refresh")

        # Setting back to 0 stops the timer
        spin.setValue(0.0)
        app.processEvents()
        assert not window._live_poll_timer.isActive()
        assert "off" in status_label.text().lower()
    finally:
        window.close()
        app.processEvents()


def test_prune_old_shadow_refresh_runs_keeps_newest_and_preserves_other_dirs(
    tmp_path: Path,
) -> None:
    """Pruning removes oldest shadow-refresh-* dirs without touching other runs."""
    from trading_bot.portfolio_manager.gui_auto_refresh import (
        _prune_old_shadow_refresh_runs,
    )

    runs_dir = tmp_path / "runs"
    runs_dir.mkdir(parents=True)
    preserved = runs_dir / "pilot-live-2026-12-24"
    preserved.mkdir()
    (preserved / "audit.json").write_text("{}", encoding="utf-8")

    created: list[Path] = []
    for idx in range(5):
        d = runs_dir / f"shadow-refresh-{idx:02d}"
        d.mkdir()
        (d / "obs.json").write_text("{}", encoding="utf-8")
        ts = 1_700_000_000 + idx * 10
        os.utime(d, (ts, ts))
        created.append(d)

    removed = _prune_old_shadow_refresh_runs(runs_dir, keep=2)
    assert removed == 3
    assert preserved.exists()
    assert not created[0].exists()
    assert not created[1].exists()
    assert not created[2].exists()
    assert created[3].exists()
    assert created[4].exists()


def test_holiday_trading_window_none_session_date_does_not_break_refresh_or_polling(
    tmp_path: Path,
) -> None:
    """Weekend/holiday TradingWindowAssessment with session_date=None must not crash."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import time
    from argparse import Namespace
    from dataclasses import replace

    from PySide6.QtWidgets import QApplication

    from trading_bot.portfolio_manager.application import build_application_service
    from trading_bot.portfolio_manager.gui_preferences import (
        PortfolioManagerPreferences,
    )
    from trading_bot.portfolio_manager.operational_window import (
        PortfolioManagerWindow,
    )
    from trading_bot.portfolio_manager.trading_window import TradingWindowEvaluator

    app = QApplication.instance() or QApplication([])
    args = Namespace(
        demo="pm1",
        mode="shadow",
        state_root=tmp_path / "state",
        research_interval=0.0,
        theme="dark",
        market_inputs_dir=None,
        shadow_observation_json=None,
        shadow_strategy="strategy_k",
        withdrawal_reserve_pct=Decimal("0"),
        universe="SPY,QQQ,SHY,IEF",
        open_buffer_minutes=5,
        close_buffer_minutes=5,
        whole_shares_only=False,
        pivot_evidence_json=None,
    )
    service = build_application_service(args)
    # Christmas Day 2026 -> CLOSED_WEEKEND_OR_HOLIDAY with session_date=None
    holiday_tw = TradingWindowEvaluator().evaluate(
        datetime(2026, 12, 25, 16, 0, tzinfo=UTC)
    )
    assert holiday_tw.session_date is None
    orig_snapshot = service.snapshot
    service.snapshot = lambda: replace(orig_snapshot(), trading_window=holiday_tw)  # type: ignore[method-assign]

    calls: list[int] = []

    def _fake_refresh(_prefs: PortfolioManagerPreferences) -> object:
        calls.append(1)
        raise RuntimeError("expected_test_stop")

    window = PortfolioManagerWindow(
        service,
        data_root=tmp_path,
        preferences=PortfolioManagerPreferences(
            shadow_strategy="strategy_k",
            research_interval_seconds=300.0,
        ),
        auto_refresh_fn=_fake_refresh,  # type: ignore[arg-type]
    )
    try:
        assert "CLOSED_WEEKEND_OR_HOLIDAY" in window._trading_window_label.text()
        window._on_live_poll_tick()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and (
            not calls or "live-shadow-refresh" in window._busy
        ):
            app.processEvents()
            time.sleep(0.02)
        assert len(calls) == 1
        assert "live-shadow-refresh" not in window._busy
        assert "expected_test_stop" in window._live_refresh_status
    finally:
        window.close()
        app.processEvents()
