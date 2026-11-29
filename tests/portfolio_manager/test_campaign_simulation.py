from __future__ import annotations

import os
import time
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from trading_bot.portfolio_manager.application_service import (
    PortfolioManagerApplicationService,
    ResearchRunStatus,
)
from trading_bot.portfolio_manager.brokerage import (
    FactCertainty,
    ProposalStatus,
    ReconciliationStatus,
)
from trading_bot.portfolio_manager.campaign_simulation import (
    CampaignObservationSource,
    CampaignPipeline,
    CampaignScenario,
    CampaignStatus,
    compose_campaign,
)
from trading_bot.portfolio_manager.models import AccountBinding

# ruff: noqa: E501

NOW = datetime(2026, 11, 26, 20, tzinfo=UTC)


def _observation():  # type: ignore[no-untyped-def]
    return CampaignObservationSource(clock=lambda: NOW).observe()


def _wait_for(condition, timeout: float = 4.0) -> bool:  # type: ignore[no-untyped-def]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return bool(condition())


def test_happy_path_consumes_exact_bytes_to_witnessed_preview_and_replay():
    pipeline = CampaignPipeline()
    evaluation = pipeline(_observation(), decision_at=NOW)
    run = pipeline.last_run
    assert run is not None
    assert evaluation.presentation.preview_legs
    assert run.snapshot.version_witness_ids
    assert run.snapshot.slots[0].status.value == "AVAILABLE"
    assert run.snapshot.slots[1].status.value == "AVAILABLE"
    assert run.snapshot.slots[3].status.value == "AVAILABLE"
    assert (
        run.snapshot.slots[3].subject.portfolio_account_id
        == _observation().account_fingerprint
    )
    assert run.proposal.status is ProposalStatus.READY
    assert run.allocation_target is not None
    assert run.allocation_proposal is not None
    assert run.allocation_proposal.status is ProposalStatus.READY
    assert run.proposal.preview_only and not run.proposal.dispatch_authorized
    assert run.reconciliation is not None
    assert run.reconciliation.status is ReconciliationStatus.CONFIRMED
    assert run.replay_reconciliation is not None
    assert run.replay_reconciliation.status is ReconciliationStatus.REPLAY
    assert (
        run.evaluation.audit_payload["performance"]["benchmark"]
        == "S&P 500 TOTAL_RETURN"
    )
    assert run.evaluation.audit_payload["performance"]["portfolio_return"] == "5e-2"
    assert run.evaluation.audit_payload["performance"]["excess_return"] == "2e-2"
    assert (
        run.evaluation.audit_payload["performance"]["period"]
        == "XNYS 2026-11-24 -> 2026-11-25"
    )


def test_changed_valid_fixture_bytes_change_derived_outputs():
    observation = _observation()
    baseline = CampaignPipeline()
    changed_financial = baseline.financial_bytes.replace(b">100<", b">200<")
    changed_market = b"SPY|500|530|SP500|100|103"
    first = compose_campaign(
        observation,
        decision_at=NOW,
        financial_bytes=baseline.financial_bytes,
        market_bytes=baseline.market_bytes,
    )
    second = compose_campaign(
        observation,
        decision_at=NOW,
        financial_bytes=changed_financial,
        market_bytes=changed_market,
    )
    assert first.financial_digest != second.financial_digest
    assert first.market_digest != second.market_digest
    assert first.snapshot.slots[0].value != second.snapshot.slots[0].value
    assert first.snapshot.slots[1].value != second.snapshot.slots[1].value
    assert (
        first.evaluation.audit_payload["performance"]["portfolio_return"]
        == second.evaluation.audit_payload["performance"]["portfolio_return"]
        == "5e-2"
    )
    assert (
        first.evaluation.audit_payload["performance"]["excess_return"]
        == second.evaluation.audit_payload["performance"]["excess_return"]
        == "2e-2"
    )


@pytest.mark.parametrize(
    ("field", "status"),
    [
        ("financial_status", CampaignStatus.MISSING),
        ("financial_status", CampaignStatus.CONFLICTED),
        ("technical_status", CampaignStatus.STALE),
        ("technical_status", CampaignStatus.UNSUPPORTED),
    ],
)
def test_unavailable_and_conflicted_facts_remain_typed(field, status):  # type: ignore[no-untyped-def]
    scenario = CampaignScenario(**{field: status})
    run = compose_campaign(_observation(), decision_at=NOW, scenario=scenario)
    slot = run.snapshot.slots[0 if field == "financial_status" else 1]
    assert slot.status.value == status.value
    assert slot.value is None
    assert run.reconciliation is None


def test_fabricated_ai_references_are_rejected_without_a_preview():
    run = compose_campaign(
        _observation(),
        decision_at=NOW,
        scenario=CampaignScenario(fabricated_ai_references=True),
    )
    assert run.plan.legs == ()
    assert any(
        item.action == "UNAVAILABLE" for item in run.evaluation.presentation.decisions
    )
    assert any(
        item["code"] == "EVIDENCE_NOT_ADMITTED"
        for item in run.evaluation.audit_payload["strategy"]["diagnostics"]
    )


def test_risk_rejection_wrong_account_and_fake_fact_certainty_are_contained():
    rejected = compose_campaign(
        _observation(),
        decision_at=NOW,
        scenario=CampaignScenario(target_quantity=Decimal("4.5")),
    )
    assert rejected.plan.blocked
    assert rejected.proposal.status is ProposalStatus.BLOCKED
    assert "PLAN_HAS_BLOCKED_RECOMMENDATIONS" in rejected.proposal.reasons

    wrong_account = compose_campaign(
        _observation(), decision_at=NOW, account_binding=AccountBinding("a" * 64)
    )
    assert wrong_account.adoption.status.value == "BLOCKED"
    assert wrong_account.proposal.status is ProposalStatus.BLOCKED

    partial = compose_campaign(
        _observation(),
        decision_at=NOW,
        scenario=CampaignScenario(reconciliation_certainty=FactCertainty.PARTIAL),
    )
    assert partial.reconciliation is not None
    assert partial.reconciliation.status is ReconciliationStatus.PARTIAL

    uncertain = compose_campaign(
        _observation(),
        decision_at=NOW,
        scenario=CampaignScenario(reconciliation_certainty=FactCertainty.UNKNOWN),
    )
    assert uncertain.reconciliation is not None
    assert uncertain.reconciliation.status is ReconciliationStatus.UNKNOWN
    assert uncertain.reconciliation.recovery_required


def test_malformed_bytes_never_become_fixture_values():
    run = compose_campaign(
        _observation(),
        decision_at=NOW,
        financial_bytes=b"not-xbrl",
        market_bytes=b"not-bars",
        portfolio_bytes=b"not-nav",
    )
    assert run.snapshot.slots[0].status.value == "INVALID"
    assert run.snapshot.slots[1].status.value == "INVALID"
    assert run.snapshot.slots[0].value is None
    assert run.snapshot.slots[1].value is None
    assert run.snapshot.slots[3].status.value == "INVALID"
    assert run.snapshot.slots[3].value is None
    assert run.evaluation.audit_payload["performance"] is None


def test_missing_portfolio_nav_leaves_performance_unavailable():
    run = compose_campaign(_observation(), decision_at=NOW, portfolio_bytes=None)
    assert run.snapshot.slots[3].status.value == "MISSING"
    assert run.snapshot.slots[3].value is None
    assert run.evaluation.audit_payload["performance"] is None


def test_application_refresh_cadence_and_restart_keep_unchanged_holdings_deduplicated(
    tmp_path,
):  # type: ignore[no-untyped-def]
    source = CampaignObservationSource(clock=lambda: NOW)
    service = PortfolioManagerApplicationService(
        account_binding=AccountBinding(source.observe().account_fingerprint),
        state_root=tmp_path / "state",
        observation_source=source,
        pipeline=CampaignPipeline(),
        monitoring_interval=0.01,
        research_interval=0.02,
        clock=lambda: NOW,
    )
    assert service.start()
    assert _wait_for(
        lambda: service.snapshot().progress.status is ResearchRunStatus.COMPLETE
    )
    assert service.refresh()
    assert _wait_for(
        lambda: service.snapshot().progress.status is ResearchRunStatus.COMPLETE
    )
    service.stop()
    assert _wait_for(service.shutdown_complete)
    assert len(service.snapshot().history) == 1

    assert service.start()
    assert _wait_for(
        lambda: service.snapshot().progress.status is ResearchRunStatus.COMPLETE
    )
    service.stop()
    assert _wait_for(service.shutdown_complete)
    assert len(service.snapshot().history) == 1


def test_build_synthetic_service_desktop_smoke_renders_campaign_values(tmp_path):  # type: ignore[no-untyped-def]
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QTableWidget

    from trading_bot.portfolio_manager.application import build_synthetic_service
    from trading_bot.portfolio_manager.window import PortfolioManagerWindow

    application = QApplication.instance() or QApplication([])
    service = build_synthetic_service(state_root=tmp_path, research_interval=0.0)
    window = PortfolioManagerWindow(service, refresh_ms=50)
    window.show()

    def pump_until(condition, timeout: float = 5.0) -> bool:  # type: ignore[no-untyped-def]
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            application.processEvents()
            if condition():
                return True
            time.sleep(0.005)
        application.processEvents()
        return bool(condition())

    try:
        safety = window.findChild(QLabel, "portfolioManagerSafetyBanner")
        start = window.findChild(QPushButton, "portfolioManagerStart")
        research = window.findChild(QLabel, "portfolioManagerResearchView")
        performance = window.findChild(QLabel, "portfolioManagerPerformance")
        assert safety is not None and "SYNTHETIC / DISARMED" in safety.text()
        assert start is not None and research is not None and performance is not None

        start.click()
        assert pump_until(
            lambda: (
                service.snapshot().latest is not None
                and "evidence AVAILABLE" in research.text()
                and "S&P 500 TOTAL_RETURN" in performance.text()
                and "portfolio 5e-2" in performance.text()
            )
        )
        assert service.snapshot().latest is not None
        previews = window.findChildren(QTableWidget)[2]
        assert previews.rowCount() > 0
        assert any(
            item.text() == "PREVIEW_ONLY"
            for item in previews.findItems("PREVIEW_ONLY", Qt.MatchFlag.MatchExactly)
        )
        assert any(
            item.text() == "SPY"
            for item in window._recommendations.findItems(
                "SPY", Qt.MatchFlag.MatchExactly
            )
        )
    finally:
        window.close()
        application.processEvents()
        service.stop()
        assert pump_until(service.shutdown_complete)
