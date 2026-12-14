"""Tests for Phase 5 live graduation policy, drawdown breaker, and arming expiry."""

from __future__ import annotations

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
