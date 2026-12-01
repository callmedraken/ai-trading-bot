from __future__ import annotations

import os
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Event, Lock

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


class _ControlledClock:
    def __init__(self, value: datetime) -> None:
        self._value = value
        self._lock = Lock()

    def advance_to(self, value: datetime) -> None:
        with self._lock:
            self._value = value

    def __call__(self) -> datetime:
        with self._lock:
            return self._value


def _wait_for_service_snapshot(service, predicate, timeout: float = 2.0) -> bool:
    # Observe the service's condition-protected publication/commit state.
    with service._condition:
        return service._condition.wait_for(
            lambda: predicate(service._snapshot), timeout=timeout
        )


def test_happy_path_consumes_exact_bytes_to_witnessed_preview_and_replay():
    pipeline = CampaignPipeline()
    evaluation = pipeline(_observation(), decision_at=NOW + timedelta(minutes=1))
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


def test_historical_fixture_provenance_is_stable_across_evaluation_times():
    first_at = NOW
    second_at = NOW + timedelta(days=30)
    first = compose_campaign(
        CampaignObservationSource(clock=lambda: first_at).observe(),
        decision_at=first_at,
    )
    second = compose_campaign(
        CampaignObservationSource(clock=lambda: second_at).observe(),
        decision_at=second_at,
    )

    first_revenue = first.graph.node_for(first.financial_fact_ids[0])
    second_revenue = second.graph.node_for(second.financial_fact_ids[0])
    assert first_revenue.timeframe == second_revenue.timeframe
    assert first_revenue.timeframe.start == datetime(2024, 1, 1, tzinfo=UTC)
    assert first_revenue.timeframe.end == datetime(2024, 12, 31, tzinfo=UTC)
    assert first_revenue.source_version == second_revenue.source_version
    assert first_revenue.source_record_id == second_revenue.source_record_id
    assert first_revenue.source_content_digest == second_revenue.source_content_digest
    assert first_revenue.available_at == second_revenue.available_at
    assert first_revenue.effective_at == second_revenue.effective_at
    assert first_revenue.observed_at != second_revenue.observed_at

    first_benchmark = first.graph.node_for(first.snapshot.slots[2].evidence_id)
    second_benchmark = second.graph.node_for(second.snapshot.slots[2].evidence_id)
    assert first_benchmark.timeframe == second_benchmark.timeframe
    assert first_benchmark.timeframe.start == datetime(2026, 11, 24, tzinfo=UTC)
    assert first_benchmark.timeframe.end == datetime(2026, 11, 26, tzinfo=UTC)
    assert first_benchmark.source_version == second_benchmark.source_version
    assert first_benchmark.available_at == second_benchmark.available_at
    assert first_benchmark.observed_at != second_benchmark.observed_at
    first_membership = first.graph.node_for(first.snapshot.membership.evidence_id)
    second_membership = second.graph.node_for(second.snapshot.membership.evidence_id)
    assert first_membership.effective_at == second_membership.effective_at
    assert first_membership.effective_at == datetime(2026, 11, 24, tzinfo=UTC)
    assert first_membership.available_at == second_membership.available_at
    assert first_membership.observed_at != second_membership.observed_at
    assert first.evaluation.audit_payload["performance"]["period"] == (
        "XNYS 2026-11-24 -> 2026-11-25"
    )
    assert second.evaluation.audit_payload["performance"]["period"] == (
        "XNYS 2026-11-24 -> 2026-11-25"
    )

    first_feature = first.graph.node_for(first.financial_feature_id)
    second_feature = second.graph.node_for(second.financial_feature_id)
    assert first_feature.calculated_at == first_at
    assert second_feature.calculated_at == second_at
    assert first_feature.calculated_at != second_feature.calculated_at
    assert first.evaluation.audit_payload["campaign"]["source_status"] == (
        "SYNTHETIC_HISTORICAL_FIXTURE"
    )
    assert first.evaluation.audit_payload["campaign"]["observation_at"] == (
        first_at.isoformat()
    )
    assert first.evaluation.audit_payload["campaign"]["calculation_at"] == (
        first_at.isoformat()
    )


def test_staggered_current_read_receipt_is_explicit_and_does_not_rewrite_history():
    first_observed_at = NOW
    first_decision_at = NOW + timedelta(minutes=2)
    second_observed_at = NOW + timedelta(days=30)
    second_decision_at = second_observed_at + timedelta(minutes=2)
    first = compose_campaign(
        CampaignObservationSource(clock=lambda: first_observed_at).observe(),
        decision_at=first_decision_at,
    )
    second = compose_campaign(
        CampaignObservationSource(clock=lambda: second_observed_at).observe(),
        decision_at=second_decision_at,
    )

    first_revenue = first.graph.node_for(first.financial_fact_ids[0])
    second_revenue = second.graph.node_for(second.financial_fact_ids[0])
    assert first.snapshot.decision_cutoff == first_observed_at
    assert first_revenue.observed_at == first_decision_at
    assert second_revenue.observed_at == second_decision_at
    assert first.graph.node_for(first.financial_feature_id).calculated_at == (
        first_decision_at
    )
    assert second.graph.node_for(second.financial_feature_id).calculated_at == (
        second_decision_at
    )
    assert first.financial_fact_ids == second.financial_fact_ids
    assert first.technical_fact_ids == second.technical_fact_ids
    assert first.graph.node_for(first.technical_fact_ids[1]).observed_at == (
        first_decision_at
    )
    assert first.graph.node_for(first.snapshot.slots[3].evidence_id).observed_at == (
        first_decision_at
    )
    assert first.snapshot.version_witness_ids == second.snapshot.version_witness_ids
    assert first_revenue.as_of_witness == second_revenue.as_of_witness
    assert first.evaluation.audit_payload["campaign"]["observation_at"] == (
        first_observed_at.isoformat()
    )
    assert first.evaluation.audit_payload["campaign"]["calculation_at"] == (
        first_decision_at.isoformat()
    )


def test_fixture_before_publication_is_typed_unavailable_without_values():
    before_publication = datetime(2026, 11, 26, 17, tzinfo=UTC)
    run = compose_campaign(
        CampaignObservationSource(clock=lambda: before_publication).observe(),
        decision_at=before_publication,
    )

    assert [slot.status.value for slot in run.snapshot.slots] == [
        "NOT_YET_AVAILABLE",
        "NOT_YET_AVAILABLE",
        "NOT_YET_AVAILABLE",
        "NOT_YET_AVAILABLE",
    ]
    assert all(slot.value is None for slot in run.snapshot.slots)
    assert run.evaluation.audit_payload["performance"] is None
    assert run.plan.legs == ()
    assert run.reconciliation is None


def test_rejected_allocation_cannot_emit_order_recommendation_or_reconcile():
    run = compose_campaign(
        _observation(),
        decision_at=NOW,
        scenario=CampaignScenario(target_quantity=Decimal("4.5")),
    )

    assert run.allocation_proposal is not None
    assert run.allocation_proposal.status is ProposalStatus.BLOCKED
    assert "TARGET_CONSTRAINTS_REJECTED" in run.allocation_proposal.reasons
    assert run.evaluation.presentation.preview_legs == ()
    assert run.plan.legs == ()
    assert not run.proposal.ready_for_manual_approval
    assert run.reconciliation is None
    assert all(
        item.action == "UNAVAILABLE" for item in run.evaluation.presentation.decisions
    )
    assert "ALLOCATION_REJECTED" in run.evaluation.presentation.diagnostics
    assert run.evaluation.audit_payload["allocation"]["diagnostics"] == [
        "ALLOCATION_REJECTED",
        "TARGET_CONSTRAINTS_REJECTED",
    ]


def test_fake_reconciliation_facts_are_leg_bound_and_truthful_about_fills():
    confirmed = compose_campaign(_observation(), decision_at=NOW)
    assert confirmed.reconciliation is not None
    assert confirmed.reconciliation.status is ReconciliationStatus.CONFIRMED

    partial = compose_campaign(
        _observation(),
        decision_at=NOW,
        scenario=CampaignScenario(reconciliation_certainty=FactCertainty.PARTIAL),
    )
    assert partial.reconciliation is not None
    assert partial.reconciliation.status is ReconciliationStatus.PARTIAL
    assert partial.reconciliation.cumulative_filled_quantity > Decimal("0")
    assert partial.reconciliation.cumulative_filled_quantity < Decimal(
        "2499999538461538461538461538e-27"
    )

    unknown = compose_campaign(
        _observation(),
        decision_at=NOW,
        scenario=CampaignScenario(reconciliation_certainty=FactCertainty.UNKNOWN),
    )
    assert unknown.reconciliation is not None
    assert unknown.reconciliation.status is ReconciliationStatus.UNKNOWN
    assert unknown.reconciliation.cumulative_filled_quantity == Decimal("0")
    assert unknown.reconciliation.recovery_required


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
    assert rejected.plan.legs == ()
    assert not rejected.proposal.ready_for_manual_approval
    assert rejected.reconciliation is None
    assert "ALLOCATION_REJECTED" in rejected.evaluation.presentation.diagnostics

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


def test_campaign_service_rejects_stale_refresh_before_disarmed_durable_preview(
    tmp_path,
):  # type: ignore[no-untyped-def]
    initial_observed_at = NOW
    first_decision_at = NOW + timedelta(seconds=1)
    refreshed_observed_at = NOW + timedelta(seconds=2)
    refreshed_decision_at = NOW + timedelta(seconds=3)
    initial = CampaignObservationSource(clock=lambda: initial_observed_at).observe()
    refreshed = replace(initial, observed_at=refreshed_observed_at)
    clock = _ControlledClock(first_decision_at)
    refresh_ready = Event()
    allow_refresh = Event()
    first_started = Event()
    release_first = Event()
    evaluations = []
    completed_runs = []

    class SequenceSource:
        calls = 0

        def observe(self):  # type: ignore[no-untyped-def]
            self.calls += 1
            if self.calls == 1:
                return initial
            refresh_ready.set()
            allow_refresh.wait()
            return refreshed

    binding = AccountBinding(initial.account_fingerprint)
    campaign_pipeline = CampaignPipeline(account_binding=binding)

    class BlockFirstCampaignPipeline:
        calls = 0

        def __call__(self, observation, *, decision_at):  # type: ignore[no-untyped-def]
            self.calls += 1
            evaluation = campaign_pipeline(observation, decision_at=decision_at)
            evaluations.append((observation.snapshot_id, decision_at))
            run = campaign_pipeline.last_run
            assert run is not None
            completed_runs.append(run)
            if self.calls == 1:
                first_started.set()
                release_first.wait()
            return evaluation

    pipeline = BlockFirstCampaignPipeline()
    service = PortfolioManagerApplicationService(
        account_binding=binding,
        state_root=tmp_path / "state",
        observation_source=SequenceSource(),
        pipeline=pipeline,
        monitoring_interval=0.02,
        research_interval=0.0,
        clock=clock,
    )
    try:
        assert service.start()
        assert first_started.wait(timeout=2)
        assert _wait_for_service_snapshot(
            service,
            lambda snapshot: (
                snapshot.observation is not None
                and snapshot.observation.snapshot_id == initial.snapshot_id
            ),
        )
        with service._condition:
            initial_generation = service._generation
            initial_revision = service._observation_revision
        assert refresh_ready.wait(timeout=2)
        clock.advance_to(refreshed_decision_at)
        allow_refresh.set()
        assert _wait_for_service_snapshot(
            service,
            lambda snapshot: (
                snapshot.observation is not None
                and snapshot.observation.snapshot_id == refreshed.snapshot_id
            ),
        )
        with service._condition:
            assert service._generation == initial_generation
            assert service._observation_revision == initial_revision + 1

        release_first.set()
        assert _wait_for_service_snapshot(
            service,
            lambda snapshot: (
                snapshot.latest is not None
                and snapshot.latest.portfolio_snapshot_id == refreshed.snapshot_id
                and snapshot.progress.status is ResearchRunStatus.COMPLETE
                and len(snapshot.history) == 1
            ),
        )

        snapshot = service.snapshot()
        assert pipeline.calls == 2
        assert len(snapshot.history) == 1
        assert snapshot.history[0].stored.snapshot_id == refreshed.snapshot_id
        assert evaluations == [
            (initial.snapshot_id, first_decision_at),
            (refreshed.snapshot_id, refreshed_decision_at),
        ]
        durable = service._store.load_recent(limit=10)
        assert len(durable) == 1
        assert durable[0].snapshot_id == refreshed.snapshot_id
        assert service.state_path.exists()

        assert len(completed_runs) == 2
        assert (
            completed_runs[0].evaluation.presentation.portfolio_snapshot_id
            == initial.snapshot_id
        )
        refreshed_run = completed_runs[1]
        assert (
            refreshed_run.evaluation.presentation.portfolio_snapshot_id
            == refreshed.snapshot_id
        )
        assert refreshed_run.evaluation.presentation.preview_legs
        assert refreshed_run.proposal.preview_only
        assert not refreshed_run.proposal.dispatch_authorized
        assert refreshed_run.reconciliation is not None
        assert refreshed_run.reconciliation.status is ReconciliationStatus.CONFIRMED
    finally:
        allow_refresh.set()
        release_first.set()
        service.stop()
        assert _wait_for(service.shutdown_complete)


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
        previews = window.findChild(QTableWidget, "portfolioManagerPlanPreview")
        assert previews is not None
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
