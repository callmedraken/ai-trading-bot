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
