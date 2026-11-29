from __future__ import annotations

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
    assert run.evaluation.audit_payload["performance"]["excess_return"] == "1e-2"


def test_changed_valid_fixture_bytes_change_derived_outputs():
    observation = _observation()
    baseline = CampaignPipeline()
    changed_financial = baseline.financial_bytes.replace(b">100<", b">200<")
    changed_market = b"SPY|500|530"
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
    )
    assert run.snapshot.slots[0].status.value == "INVALID"
    assert run.snapshot.slots[1].status.value == "INVALID"
    assert run.snapshot.slots[0].value is None
    assert run.snapshot.slots[1].value is None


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
