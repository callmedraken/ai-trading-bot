"""Tests for Phase 4 deterministic after-hours AI Research & Strategy Pivot worker."""

from __future__ import annotations

import json
import os
from argparse import Namespace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from trading_bot.portfolio_manager.gui_preferences import PortfolioManagerPreferences
from trading_bot.portfolio_manager.research_daemon import (
    LATEST_PIVOT_EVIDENCE_FILENAME,
    ResearchDaemonError,
    load_latest_pivot_assessment,
    run_after_hours_research,
)
from trading_bot.portfolio_manager.strategy_pivot import load_pivot_evidence_json


def _write_synthetic_packet(packet_dir: Path, *, num_days: int = 120) -> Path:
    packet_dir.mkdir(parents=True, exist_ok=True)
    bars: list[dict[str, object]] = []
    start = date(2026, 1, 2)
    cur = start
    trading_days: list[date] = []
    while len(trading_days) < num_days:
        if cur.weekday() < 5:
            trading_days.append(cur)
        cur += timedelta(days=1)

    for idx, dt in enumerate(trading_days):
        # Deterministic smooth trends across SPY, QQQ, SHY, IEF
        spy = Decimal("500.00") + Decimal(idx) * Decimal("0.80")
        qqq = Decimal("400.00") + Decimal(idx) * Decimal("1.10")
        shy = Decimal("82.00") + Decimal(idx) * Decimal("0.01")
        ief = Decimal("95.00") + Decimal(idx) * Decimal("0.05")
        for sym, close in (("SPY", spy), ("QQQ", qqq), ("SHY", shy), ("IEF", ief)):
            bars.append(
                {
                    "symbol": sym,
                    "session_date": dt.isoformat(),
                    "close": str(close),
                }
            )

    (packet_dir / "signal-dataset.json").write_text(
        json.dumps({"bars": bars}), encoding="utf-8"
    )
    return packet_dir


def test_after_hours_research_is_deterministic_and_schema_valid(tmp_path: Path) -> None:
    packet_dir = _write_synthetic_packet(
        tmp_path / "runs" / "shadow-refresh-001" / "alpaca-packet",
        num_days=120,
    )
    assert load_latest_pivot_assessment(tmp_path) is None

    res1 = run_after_hours_research(
        tmp_path,
        packet_dir=packet_dir,
        active_strategy="low_turn_dual_trend",
    )
    res2 = run_after_hours_research(
        tmp_path,
        packet_dir=packet_dir,
        active_strategy="low_turn_dual_trend",
    )

    assert res1.advisory_only is True
    assert res1.evidence_file.name == LATEST_PIVOT_EVIDENCE_FILENAME
    assert res1.evidence_sha256 == res2.evidence_sha256
    assert res1.assessment.assessment_id == res2.assessment.assessment_id

    # Strict schema loader round-trip check.
    active, candidates = load_pivot_evidence_json(res1.evidence_file)
    assert active.strategy_id == "low_turn_dual_trend"
    assert len(candidates) == 3
    assert active.observations >= 90

    reloaded = load_latest_pivot_assessment(tmp_path)
    assert reloaded is not None
    assert reloaded.assessment_id == res1.assessment.assessment_id


def test_after_hours_research_fails_closed_when_no_packet_exists(
    tmp_path: Path,
) -> None:
    with pytest.raises(ResearchDaemonError, match="NO_ADMITTED_PACKET_AVAILABLE"):
        run_after_hours_research(tmp_path)


def test_ai_research_tab_loads_persisted_pivot_evidence_and_shows_button(
    tmp_path: Path,
) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QPushButton

    from trading_bot.portfolio_manager.application import build_application_service
    from trading_bot.portfolio_manager.operational_window import PortfolioManagerWindow

    app = QApplication.instance() or QApplication([])
    assert app is not None

    packet_dir = _write_synthetic_packet(
        tmp_path / "runs" / "shadow-refresh-001" / "alpaca-packet",
        num_days=120,
    )
    run_after_hours_research(tmp_path, packet_dir=packet_dir)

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
        btn = window.findChild(QPushButton, "pmRunResearchNow")
        assert btn is not None
        assert btn.text() == "Run research evaluation"
        advisory_text = window._strategy_pivot_advisory.text()
        assert "no candidate evidence supplied" not in advisory_text.lower()
    finally:
        window.close()
        app.processEvents()
