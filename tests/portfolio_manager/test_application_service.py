from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from threading import Event, Lock, get_ident
from time import monotonic, sleep
from uuid import NAMESPACE_URL, uuid5

import pytest

from trading_bot.portfolio_manager.account_reconciliation import (
    DurableFakeReconciliationBook,
)
from trading_bot.portfolio_manager.application import (
    PM1_STATE_ROOT,
    _parser,
    build_application_service,
    build_synthetic_service,
)
from trading_bot.portfolio_manager.application import (
    main as application_main,
)
from trading_bot.portfolio_manager.application_service import (
    PipelineEvaluation,
    PortfolioManagerApplicationService,
    ResearchRunStatus,
    ServiceLifecycle,
    WorkerHealth,
    _intent_key,
    _observation_record,
    _presentation_record,
    _semantic_digest,
    _stable_observation_record,
)
from trading_bot.portfolio_manager.brokerage import FactCertainty
from trading_bot.portfolio_manager.campaign_simulation import (
    CampaignObservationSource,
    CampaignPipeline,
    CampaignScenario,
)
from trading_bot.portfolio_manager.models import PortfolioObservation
from trading_bot.portfolio_manager.store import PortfolioManagerStore
from trading_bot.portfolio_manager.synthetic_demo import (
    SyntheticDemoObservationSource,
    SyntheticPortfolioPipeline,
    synthetic_account_binding,
)
from trading_bot.portfolio_manager.trading_window import (
    TradingWindowError,
    TradingWindowEvaluator,
    TradingWindowState,
)


def _wait_for(condition, timeout: float = 4.0) -> bool:
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if condition():
            return True
        sleep(0.005)
    return condition()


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
    # The service notifies this condition after publishing snapshots and
    # committing outcomes, so tests synchronize on the actual linearized state.
    with service._condition:
        return service._condition.wait_for(
            lambda: predicate(service._snapshot), timeout=timeout
        )


def _service(state_root, *, clock=None, source=None, pipeline=None, interval=0.05):
    return PortfolioManagerApplicationService(
        account_binding=synthetic_account_binding(),
        state_root=state_root,
        observation_source=source or SyntheticDemoObservationSource(clock=clock),
        pipeline=pipeline or SyntheticPortfolioPipeline(),
        monitoring_interval=interval,
        clock=clock,
    )


def test_default_application_builder_remains_the_pm1_campaign():
    service = build_synthetic_service(research_interval=3600)

    assert isinstance(service._pipeline, CampaignPipeline)
    assert service.state_path.is_relative_to(PM1_STATE_ROOT)
    assert not hasattr(service, "place_order")
    assert not hasattr(service, "submit_order")
    assert not hasattr(service, "cancel_order")
    decision_at = datetime(2026, 11, 26, 20, 0, tzinfo=UTC)
    observation = CampaignObservationSource(clock=lambda: decision_at).observe()
    presentation = service._pipeline(observation, decision_at=decision_at).presentation
    assert "arch149_preview" not in _presentation_record(presentation)


def test_a149_cli_rejects_state_outside_f_temp_before_starting(capsys):
    result = application_main(["--demo", "a149", "--state-root", str(PM1_STATE_ROOT)])

    assert result == 2
    assert "must be a child of F:\\AI\\temp" in capsys.readouterr().err


def test_start_stop_uses_independent_cached_workers_and_preserves_holdings(tmp_path):
    now = datetime(2026, 11, 26, 20, 0, tzinfo=UTC)
    service = _service(tmp_path, clock=lambda: now)
    assert not service.state_path.exists()
    assert service.snapshot().lifecycle is ServiceLifecycle.STOPPED

    try:
        assert service.start()
        assert not service.start()
        assert _wait_for(lambda: service.snapshot().latest is not None)
        before = service.snapshot()
        assert before.observation is not None
        assert before.monitor_health is WorkerHealth.RUNNING
        assert before.research_health is WorkerHealth.RUNNING
        assert before.observation.coverage.order_scope.value == "SYNTHETIC_COMPLETE"
        assert len(before.observation.positions) == 2
        assert before.history
        assert service.state_path.exists()

        service.stop()
        assert _wait_for(service.shutdown_complete)
        after = service.snapshot()
        assert after.lifecycle is ServiceLifecycle.STOPPED
        assert after.observation is not None
        assert after.observation.positions == before.observation.positions
    finally:
        service.stop()
        assert _wait_for(service.shutdown_complete)


def test_stop_drops_analysis_that_has_not_reached_preview_admission(tmp_path):
    started = Event()
    release = Event()

    class DelayedPipeline:
        def __call__(self, observation, *, decision_at) -> PipelineEvaluation:
            started.set()
            release.wait(timeout=3)
            return SyntheticPortfolioPipeline()(observation, decision_at=decision_at)

    service = _service(tmp_path, pipeline=DelayedPipeline())
    try:
        assert service.start()
        assert started.wait(timeout=2)
        before = monotonic()
        service.stop()
        assert monotonic() - before < 0.5
        assert not service.shutdown_complete()
        release.set()
        assert _wait_for(service.shutdown_complete)
        assert service.snapshot().history == ()
    finally:
        release.set()
        service.stop()
        assert _wait_for(service.shutdown_complete)


def test_newer_monitor_snapshot_discards_stale_pipeline_completion(tmp_path):
    now = datetime(2026, 11, 26, 20, 0, tzinfo=UTC)
    initial = CampaignObservationSource(clock=lambda: now).observe()
    first_decision_at = now + timedelta(seconds=1)
    newer_observed_at = now + timedelta(seconds=2)
    newer_decision_at = now + timedelta(seconds=3)
    clock = _ControlledClock(first_decision_at)
    first_started = Event()
    release_first = Event()
    refresh_ready = Event()
    allow_refresh = Event()

    newer = replace(initial, observed_at=newer_observed_at)

    class SequenceSource:
        calls = 0

        def observe(self) -> PortfolioObservation:
            self.calls += 1
            if self.calls == 1:
                return initial
            refresh_ready.set()
            allow_refresh.wait()
            return newer

    class BlockFirstPipeline:
        calls = 0

        def __call__(self, observation, *, decision_at) -> PipelineEvaluation:
            self.calls += 1
            evaluation = campaign_pipeline(observation, decision_at=decision_at)
            evaluations.append((observation.snapshot_id, decision_at))
            reconciliation_requests.append(evaluation.reconciliation_request)
            if self.calls == 1:
                first_started.set()
                release_first.wait()
            return evaluation

    source = SequenceSource()
    pipeline = BlockFirstPipeline()
    evaluations = []
    reconciliation_requests = []
    binding = synthetic_account_binding()
    store = PortfolioManagerStore(tmp_path, binding.fingerprint)
    campaign_pipeline = CampaignPipeline(
        account_binding=binding,
        reconciliation_store=store,
    )
    service = PortfolioManagerApplicationService(
        account_binding=binding,
        state_root=tmp_path,
        observation_source=source,
        pipeline=pipeline,
        monitoring_interval=0.02,
        clock=clock,
        state_store=store,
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
        clock.advance_to(newer_decision_at)
        allow_refresh.set()
        assert _wait_for_service_snapshot(
            service,
            lambda snapshot: (
                snapshot.observation is not None
                and snapshot.observation.snapshot_id == newer.snapshot_id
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
                and snapshot.latest.portfolio_snapshot_id == newer.snapshot_id
                and len(snapshot.history) == 1
            ),
        )
        snapshot = service.snapshot()
        assert len(snapshot.history) == 1
        assert snapshot.history[0].stored.snapshot_id == newer.snapshot_id
        assert snapshot.history[0].stored.snapshot_id != initial.snapshot_id
        assert evaluations == [
            (initial.snapshot_id, first_decision_at),
            (newer.snapshot_id, newer_decision_at),
        ]
        durable = service._store.load_recent(limit=10)
        assert len(durable) == 1
        assert durable[0].snapshot_id == newer.snapshot_id
        reconciliation_events = store.with_reconciliation_transaction(
            lambda events, _append: [event for _, event in events]
        )
        requested_intents = {event["intent_id"] for event in reconciliation_events}
        new_request = campaign_pipeline.last_run.evaluation.reconciliation_request
        assert new_request is not None
        stale_request = reconciliation_requests[0]
        assert stale_request is not None
        assert stale_request.proposal.intent_id != new_request.proposal.intent_id
        assert requested_intents == {str(new_request.proposal.intent_id)}
    finally:
        allow_refresh.set()
        release_first.set()
        service.stop()
        assert _wait_for(service.shutdown_complete)


def test_restart_same_financial_input_does_not_duplicate_a_completed_intent(tmp_path):
    first_time = datetime(2026, 11, 26, 20, 0, tzinfo=UTC)
    second_time = first_time + timedelta(minutes=1)
    first = _service(tmp_path, clock=lambda: first_time)
    second = _service(tmp_path, clock=lambda: second_time)
    try:
        assert first.start()
        assert _wait_for(lambda: first.snapshot().latest is not None)
        first_result = first.snapshot().history[0].stored
        first.stop()
        assert _wait_for(first.shutdown_complete)

        assert second.start()
        assert _wait_for(lambda: second.snapshot().latest is not None)
        after_restart = second.snapshot()
        assert len(after_restart.history) == 1
        assert after_restart.history[0].stored == first_result
        assert after_restart.history[0].stored.intent_key == first_result.intent_key
    finally:
        first.stop()
        second.stop()
        assert _wait_for(first.shutdown_complete)
        assert _wait_for(second.shutdown_complete)


def test_campaign_restart_does_not_append_for_retained_semantic_intent(tmp_path):
    first_time = datetime(2026, 11, 26, 20, 0, tzinfo=UTC)
    second_time = first_time + timedelta(seconds=10)
    binding = synthetic_account_binding()
    store = PortfolioManagerStore(tmp_path, binding.fingerprint)

    def campaign_service(at):
        return PortfolioManagerApplicationService(
            account_binding=binding,
            state_root=tmp_path,
            observation_source=CampaignObservationSource(clock=lambda: at),
            pipeline=CampaignPipeline(
                account_binding=binding,
                reconciliation_store=store,
            ),
            monitoring_interval=0.02,
            clock=lambda: at,
            state_store=store,
        )

    first = campaign_service(first_time)
    second = campaign_service(second_time)
    try:
        assert first.start()
        assert _wait_for(lambda: len(first.snapshot().history) == 1)
        first_snapshot = first.snapshot()
        assert first_snapshot.reconciliation is not None
        assert first_snapshot.reconciliation.status == "CONFIRMED"
        assert not first_snapshot.reconciliation.recovery_required
        retained_outcome = first.snapshot().history[0].stored
        retained_audit = json.loads(retained_outcome.payload_json)["audit"]
        first_events = store.with_reconciliation_transaction(
            lambda events, _append: events
        )
        assert first_events
        first.stop()
        assert _wait_for(first.shutdown_complete)

        assert second.start()
        assert _wait_for(
            lambda: (
                second.snapshot().progress.status is ResearchRunStatus.COMPLETE
                and second.snapshot().observation is not None
                and second.snapshot().observation.observed_at == second_time
            )
        )
        second_snapshot = second.snapshot()
        assert second_snapshot.history[0].stored == retained_outcome
        assert second_snapshot.reconciliation == first_snapshot.reconciliation
        assert json.loads(second_snapshot.history[0].stored.payload_json)["audit"] == (
            retained_audit
        )
        second_events = store.with_reconciliation_transaction(
            lambda events, _append: events
        )
        assert second_events == first_events
    finally:
        first.stop()
        second.stop()
        assert _wait_for(first.shutdown_complete)
        assert _wait_for(second.shutdown_complete)


def _campaign_service_with_store(tmp_path, binding, store, at):
    pipeline = CampaignPipeline(
        account_binding=binding,
        reconciliation_store=store,
    )
    service = PortfolioManagerApplicationService(
        account_binding=binding,
        state_root=tmp_path,
        observation_source=CampaignObservationSource(clock=lambda: at),
        pipeline=pipeline,
        monitoring_interval=0.02,
        clock=lambda: at,
        state_store=store,
    )
    return service, pipeline


def _exercise_retained_reconciliation_restart(
    tmp_path, fault, *, suppress_request=False
):
    first_time = datetime(2026, 11, 26, 20, 0, tzinfo=UTC)
    second_time = first_time + timedelta(seconds=10)
    binding = synthetic_account_binding()
    store = PortfolioManagerStore(tmp_path, binding.fingerprint)
    first, first_pipeline = _campaign_service_with_store(
        tmp_path, binding, store, first_time
    )
    second_pipeline = CampaignPipeline(
        account_binding=binding,
        reconciliation_store=store,
    )
    if suppress_request:

        class NoRequestPipeline:
            def __call__(self, observation, *, decision_at):
                evaluation = second_pipeline(observation, decision_at=decision_at)
                return replace(evaluation, reconciliation_request=None)

        pipeline = NoRequestPipeline()
    else:
        pipeline = second_pipeline
    second = PortfolioManagerApplicationService(
        account_binding=binding,
        state_root=tmp_path,
        observation_source=CampaignObservationSource(clock=lambda: second_time),
        pipeline=pipeline,
        monitoring_interval=0.02,
        clock=lambda: second_time,
        state_store=store,
    )
    try:
        assert first.start()
        assert _wait_for(
            lambda: (
                first.snapshot().reconciliation is not None
                and first.snapshot().progress.status is ResearchRunStatus.COMPLETE
            )
        )
        first_snapshot = first.snapshot()
        assert first_snapshot.reconciliation is not None
        assert first_snapshot.reconciliation.status == "CONFIRMED"
        assert not first_snapshot.reconciliation.recovery_required
        original_reconciliation = first_snapshot.reconciliation
        retained_outcome = first_snapshot.history[0].stored
        retained_payload = retained_outcome.payload_json
        retained_audit = json.loads(retained_payload)["audit"]
        reconciliation_audit = retained_audit["brokerage"]["reconciliation"]
        retained_fact_ids = set(reconciliation_audit["fact_ids"])
        assert retained_fact_ids
        initial_event_count = store.with_reconciliation_transaction(
            lambda events, _append: len(events)
        )
        first_run = first_pipeline.last_run
        assert first_run is not None
        request = first_run.evaluation.reconciliation_request
        assert request is not None
        first.stop()
        assert _wait_for(first.shutdown_complete)

        expected_event_count = initial_event_count
        if fault in {"later_hold", "missing_hold_event"}:
            original_fact = request.facts[0]
            hold_fact = replace(
                original_fact,
                fact_id=uuid5(
                    NAMESPACE_URL,
                    f"pm-par3-c1-later-stale:{request.proposal.intent_id}",
                ),
                provider_order_id=(
                    f"pm-par3-c1-later-stale:{request.proposal.intent_id}"
                ),
                observed_at=first_time + timedelta(seconds=1),
            )
            held = DurableFakeReconciliationBook(store).apply(
                request.proposal,
                hold_fact,
                as_of=first_time + timedelta(minutes=10),
            )
            assert held.recovery_required
            assert held.status.value == "UNKNOWN"
            assert held.reason == "STALE_RECONCILIATION_FACT"
            expected_event_count += 1
            if fault == "missing_hold_event":
                with sqlite3.connect(store.path) as connection:
                    last_sequence = connection.execute(
                        "SELECT max(sequence) FROM reconciliation_events"
                    ).fetchone()[0]
                    connection.execute(
                        "DELETE FROM reconciliation_events WHERE sequence = ?",
                        (last_sequence,),
                    )
                expected_event_count -= 1
        elif fault == "cross_intent_hold":
            other_time = first_time + timedelta(seconds=20)
            other_observation = CampaignObservationSource(
                clock=lambda: other_time
            ).observe()
            other_pipeline = CampaignPipeline(
                account_binding=binding,
                reconciliation_store=store,
            )
            other_pipeline(other_observation, decision_at=other_time)
            other_run = other_pipeline.last_run
            assert other_run is not None
            other_request = other_run.evaluation.reconciliation_request
            assert other_request is not None
            original_fact = request.facts[0]
            conflicting_fact = replace(
                other_request.facts[0],
                provider_order_id=original_fact.provider_order_id,
            )
            assert conflicting_fact.intent_id != original_fact.intent_id
            held = DurableFakeReconciliationBook(store).apply(
                other_request.proposal,
                conflicting_fact,
                as_of=other_time,
            )
            assert held.status.value == "REPLAY_REJECTED"
            assert held.recovery_required
            expected_event_count += 1
        elif fault == "conflicting_preview_hold":
            alternative = replace(
                request.proposal,
                snapshot_id=uuid5(
                    NAMESPACE_URL,
                    f"pm-par3-c1-alternative-preview:{request.proposal.intent_id}",
                ),
            )
            assert alternative.intent_id == request.proposal.intent_id
            assert alternative.preview_digest != request.proposal.preview_digest
            conflict_fact = replace(
                request.facts[0],
                fact_id=uuid5(
                    NAMESPACE_URL,
                    f"pm-par3-c1-alternative-fact:{request.proposal.intent_id}",
                ),
                provider_order_id=(
                    f"pm-par3-c1-alternative-order:{request.proposal.intent_id}"
                ),
                observed_at=first_time + timedelta(seconds=1),
            )
            held = DurableFakeReconciliationBook(store).apply(
                alternative,
                conflict_fact,
                as_of=first_time + timedelta(seconds=2),
            )
            assert held.status.value == "REPLAY_REJECTED"
            assert held.reason == "INTENT_ID_BOUND_TO_DIFFERENT_PREVIEW"
            assert held.recovery_required
            expected_event_count += 1
        else:
            with sqlite3.connect(store.path) as connection:
                rows = connection.execute(
                    "SELECT sequence, event_digest, payload_json "
                    "FROM reconciliation_events ORDER BY sequence"
                ).fetchall()
                matching = next(
                    (
                        (sequence, event_digest, payload_text)
                        for sequence, event_digest, payload_text in rows
                        if json.loads(payload_text)["fact"]["fact_id"]
                        in retained_fact_ids
                    ),
                    None,
                )
                assert matching is not None
                sequence, event_digest, payload_text = matching
                if fault == "checksum_corruption":
                    connection.execute(
                        "UPDATE reconciliation_events SET event_digest = ? "
                        "WHERE sequence = ?",
                        ("0" * 64, sequence),
                    )
                elif fault == "checksum_valid_inconsistency":
                    payload = json.loads(payload_text)
                    payload["outcome"]["fact_ids"] = []
                    inconsistent_text = json.dumps(
                        payload,
                        sort_keys=True,
                        separators=(",", ":"),
                        ensure_ascii=True,
                        allow_nan=False,
                    )
                    connection.execute(
                        "UPDATE reconciliation_events "
                        "SET event_digest = ?, payload_json = ? WHERE sequence = ?",
                        (
                            sha256(inconsistent_text.encode("ascii")).hexdigest(),
                            inconsistent_text,
                            sequence,
                        ),
                    )
                elif fault == "missing_required_event":
                    connection.execute(
                        "DELETE FROM reconciliation_events WHERE sequence = ?",
                        (sequence,),
                    )
                    expected_event_count -= 1
                else:
                    raise AssertionError(f"unexpected fault: {fault}")

        with sqlite3.connect(store.path) as connection:
            event_count_before_restart = connection.execute(
                "SELECT count(*) FROM reconciliation_events"
            ).fetchone()[0]
        assert event_count_before_restart == expected_event_count

        assert second.start()
        assert _wait_for(
            lambda: (
                second.snapshot().progress.status
                in {ResearchRunStatus.COMPLETE, ResearchRunStatus.FAILED}
            )
        )
        second_snapshot = second.snapshot()
        assert second_snapshot.history
        assert second_snapshot.history[0].stored == retained_outcome
        assert second_snapshot.history[0].stored.payload_json == retained_payload
        assert json.loads(second_snapshot.history[0].stored.payload_json)["audit"] == (
            retained_audit
        )
        if fault in {
            "later_hold",
            "cross_intent_hold",
            "conflicting_preview_hold",
        }:
            assert second_snapshot.reconciliation is not None
            assert second_snapshot.reconciliation.status == "UNKNOWN"
            assert second_snapshot.reconciliation.recovery_required
            assert (
                second_snapshot.reconciliation.cumulative_filled_quantity
                == original_reconciliation.cumulative_filled_quantity
            )
            assert (
                second_snapshot.reconciliation.fact_count
                == original_reconciliation.fact_count
            )
        else:
            assert second_snapshot.diagnostic == "DURABLE_HISTORY_FAILED"
            assert second_snapshot.reconciliation is None
        with sqlite3.connect(store.path) as connection:
            assert (
                connection.execute("SELECT count(*) FROM outcomes").fetchone()[0] == 1
            )
            assert (
                connection.execute(
                    "SELECT count(*) FROM reconciliation_events"
                ).fetchone()[0]
                == event_count_before_restart
            )
    finally:
        first.stop()
        second.stop()
        assert _wait_for(first.shutdown_complete)
        assert _wait_for(second.shutdown_complete)


def test_campaign_restart_displays_later_persistent_hold_for_retained_intent(
    tmp_path,
):
    _exercise_retained_reconciliation_restart(tmp_path, "later_hold")


def test_campaign_restart_displays_cross_intent_recovery_hold(tmp_path):
    _exercise_retained_reconciliation_restart(tmp_path, "cross_intent_hold")


def test_campaign_restart_uses_original_preview_projection_for_intent(tmp_path):
    _exercise_retained_reconciliation_restart(tmp_path, "conflicting_preview_hold")


def test_campaign_no_request_restart_validates_retained_durable_reconciliation(
    tmp_path,
):
    _exercise_retained_reconciliation_restart(
        tmp_path, "later_hold", suppress_request=True
    )


def test_retained_replay_outcome_validates_its_original_fact_projection(tmp_path):
    first_time = datetime(2026, 11, 26, 20, 0, tzinfo=UTC)
    second_time = first_time + timedelta(seconds=10)
    binding = synthetic_account_binding()
    store = PortfolioManagerStore(tmp_path, binding.fingerprint)
    first_observation = CampaignObservationSource(clock=lambda: first_time).observe()
    first_pipeline = CampaignPipeline(
        account_binding=binding,
        reconciliation_store=store,
    )
    first_evaluation = first_pipeline(first_observation, decision_at=first_time)
    request = first_evaluation.reconciliation_request
    assert request is not None
    admitted, _replays = DurableFakeReconciliationBook(store).apply_many(
        request.proposal,
        request.facts,
        as_of=request.as_of,
    )
    assert admitted[-1].status.value == "CONFIRMED"
    initial_events = store.with_reconciliation_transaction(
        lambda events, _append: events
    )
    first, _ = _campaign_service_with_store(tmp_path, binding, store, first_time)
    second, _ = _campaign_service_with_store(tmp_path, binding, store, second_time)
    try:
        assert first.start()
        assert _wait_for(
            lambda: (
                first.snapshot().progress.status is ResearchRunStatus.COMPLETE
                and first.snapshot().reconciliation is not None
            )
        )
        first_snapshot = first.snapshot()
        retained = first_snapshot.history[0].stored
        retained_audit = json.loads(retained.payload_json)["audit"]
        assert retained_audit["brokerage"]["reconciliation"]["status"] == "REPLAY"
        assert first_snapshot.reconciliation.status == "REPLAY"
        first.stop()
        assert _wait_for(first.shutdown_complete)

        assert second.start()
        assert _wait_for(
            lambda: (
                second.snapshot().progress.status is ResearchRunStatus.COMPLETE
                and second.snapshot().reconciliation is not None
            )
        )
        second_snapshot = second.snapshot()
        assert second_snapshot.history[0].stored == retained
        assert json.loads(retained.payload_json)["audit"] == retained_audit
        assert second_snapshot.reconciliation.status == "CONFIRMED"
        assert not second_snapshot.reconciliation.recovery_required
        assert (
            store.with_reconciliation_transaction(lambda events, _append: events)
            == initial_events
        )
    finally:
        first.stop()
        second.stop()
        assert _wait_for(first.shutdown_complete)
        assert _wait_for(second.shutdown_complete)


def test_retained_partial_projection_stays_partial_after_restart(tmp_path):
    first_time = datetime(2026, 11, 26, 20, 0, tzinfo=UTC)
    second_time = first_time + timedelta(seconds=10)
    binding = synthetic_account_binding()
    store = PortfolioManagerStore(tmp_path, binding.fingerprint)
    scenario = CampaignScenario(reconciliation_certainty=FactCertainty.PARTIAL)

    def campaign_service(at):
        return PortfolioManagerApplicationService(
            account_binding=binding,
            state_root=tmp_path,
            observation_source=CampaignObservationSource(clock=lambda: at),
            pipeline=CampaignPipeline(
                scenario=scenario,
                account_binding=binding,
                reconciliation_store=store,
            ),
            monitoring_interval=0.02,
            clock=lambda: at,
            state_store=store,
        )

    first = campaign_service(first_time)
    second = campaign_service(second_time)
    try:
        assert first.start()
        assert _wait_for(
            lambda: (
                first.snapshot().progress.status is ResearchRunStatus.COMPLETE
                and first.snapshot().reconciliation is not None
            )
        )
        first_snapshot = first.snapshot()
        assert first_snapshot.reconciliation.status == "PARTIAL"
        assert not first_snapshot.reconciliation.recovery_required
        retained = first_snapshot.history[0].stored
        events = store.with_reconciliation_transaction(lambda items, _append: items)
        first.stop()
        assert _wait_for(first.shutdown_complete)

        assert second.start()
        assert _wait_for(
            lambda: (
                second.snapshot().progress.status is ResearchRunStatus.COMPLETE
                and second.snapshot().reconciliation is not None
            )
        )
        second_snapshot = second.snapshot()
        assert second_snapshot.reconciliation.status == "PARTIAL"
        assert not second_snapshot.reconciliation.recovery_required
        assert second_snapshot.history[0].stored == retained
        assert (
            store.with_reconciliation_transaction(lambda items, _append: items)
            == events
        )
    finally:
        first.stop()
        second.stop()
        assert _wait_for(first.shutdown_complete)
        assert _wait_for(second.shutdown_complete)


def test_checksum_valid_confirmation_cannot_override_partial_retained_fact(tmp_path):
    at = datetime(2026, 11, 26, 20, 0, tzinfo=UTC)
    binding = synthetic_account_binding()
    store = PortfolioManagerStore(tmp_path, binding.fingerprint)
    scenario = CampaignScenario(reconciliation_certainty=FactCertainty.PARTIAL)

    def campaign_service(stamp):
        pipeline = CampaignPipeline(
            scenario=scenario,
            account_binding=binding,
            reconciliation_store=store,
        )
        service = PortfolioManagerApplicationService(
            account_binding=binding,
            state_root=tmp_path,
            observation_source=CampaignObservationSource(clock=lambda: stamp),
            pipeline=pipeline,
            monitoring_interval=0.02,
            clock=lambda: stamp,
            state_store=store,
        )
        return service, pipeline

    first, first_pipeline = campaign_service(at)
    second, _second_pipeline = campaign_service(at + timedelta(seconds=10))
    try:
        assert first.start()
        assert _wait_for(
            lambda: (
                first.snapshot().progress.status is ResearchRunStatus.COMPLETE
                and first.snapshot().reconciliation is not None
            )
        )
        first_snapshot = first.snapshot()
        assert first_snapshot.reconciliation.status == "PARTIAL"
        retained = first_snapshot.history[0].stored
        first_run = first_pipeline.last_run
        assert first_run is not None
        request = first_run.evaluation.reconciliation_request
        assert request is not None
        first.stop()
        assert _wait_for(first.shutdown_complete)

        next_fact = replace(
            request.facts[0],
            fact_id=uuid5(
                NAMESPACE_URL,
                f"pm-par3-c1-later-partial:{request.proposal.intent_id}",
            ),
            observed_at=at + timedelta(seconds=1),
        )
        later = DurableFakeReconciliationBook(store).apply(
            request.proposal,
            next_fact,
            as_of=at + timedelta(seconds=1),
        )
        assert later.status.value == "PARTIAL"
        assert not later.recovery_required

        with sqlite3.connect(store.path) as connection:
            sequence, payload_text = connection.execute(
                "SELECT sequence, payload_json FROM reconciliation_events "
                "ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            payload = json.loads(payload_text)
            assert payload["outcome"]["status"] == "PARTIAL"
            payload["outcome"]["status"] = "CONFIRMED"
            inconsistent_text = json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
                allow_nan=False,
            )
            connection.execute(
                "UPDATE reconciliation_events "
                "SET event_digest = ?, payload_json = ? WHERE sequence = ?",
                (
                    sha256(inconsistent_text.encode("ascii")).hexdigest(),
                    inconsistent_text,
                    sequence,
                ),
            )
            event_count = connection.execute(
                "SELECT count(*) FROM reconciliation_events"
            ).fetchone()[0]

        assert second.start()
        assert _wait_for(
            lambda: (
                second.snapshot().progress.status
                in {ResearchRunStatus.COMPLETE, ResearchRunStatus.FAILED}
            )
        )
        after = second.snapshot()
        assert after.diagnostic == "DURABLE_HISTORY_FAILED"
        assert after.reconciliation is None
        assert after.history[0].stored == retained
        with sqlite3.connect(store.path) as connection:
            assert (
                connection.execute("SELECT count(*) FROM outcomes").fetchone()[0] == 1
            )
            assert (
                connection.execute(
                    "SELECT count(*) FROM reconciliation_events"
                ).fetchone()[0]
                == event_count
            )
    finally:
        first.stop()
        second.stop()
        assert _wait_for(first.shutdown_complete)
        assert _wait_for(second.shutdown_complete)


@pytest.mark.parametrize(
    "fault",
    (
        "checksum_corruption",
        "checksum_valid_inconsistency",
        "missing_required_event",
        "missing_hold_event",
    ),
)
def test_campaign_restart_fails_closed_on_invalid_retained_reconciliation(
    tmp_path, fault
):
    _exercise_retained_reconciliation_restart(tmp_path, fault)


def test_campaign_same_process_integrity_failure_clears_current_reconciliation(
    tmp_path,
):
    now = datetime(2026, 11, 26, 20, 0, tzinfo=UTC)
    binding = synthetic_account_binding()
    store = PortfolioManagerStore(tmp_path, binding.fingerprint)
    service, _pipeline = _campaign_service_with_store(tmp_path, binding, store, now)
    try:
        assert service.start()
        assert _wait_for(
            lambda: (
                service.snapshot().progress.status is ResearchRunStatus.COMPLETE
                and service.snapshot().reconciliation is not None
            )
        )
        before = service.snapshot()
        assert before.reconciliation is not None
        assert before.reconciliation.status == "CONFIRMED"
        assert before.history
        retained_outcome = before.history[0].stored
        with sqlite3.connect(store.path) as connection:
            sequence = connection.execute(
                "SELECT sequence FROM reconciliation_events ORDER BY sequence LIMIT 1"
            ).fetchone()[0]
            connection.execute(
                "UPDATE reconciliation_events SET event_digest = ? WHERE sequence = ?",
                ("0" * 64, sequence),
            )
            event_count = connection.execute(
                "SELECT count(*) FROM reconciliation_events"
            ).fetchone()[0]

        assert service.refresh()
        assert _wait_for(
            lambda: (
                service.snapshot().progress.status
                in {ResearchRunStatus.COMPLETE, ResearchRunStatus.FAILED}
            )
        )
        after = service.snapshot()
        assert after.diagnostic == "DURABLE_HISTORY_FAILED"
        assert after.reconciliation is None
        assert after.history[0].stored == retained_outcome
        assert after.history[0].stored.payload_json == retained_outcome.payload_json
        with sqlite3.connect(store.path) as connection:
            assert (
                connection.execute("SELECT count(*) FROM outcomes").fetchone()[0] == 1
            )
            assert (
                connection.execute(
                    "SELECT count(*) FROM reconciliation_events"
                ).fetchone()[0]
                == event_count
            )
    finally:
        service.stop()
        assert _wait_for(service.shutdown_complete)


def test_legacy_campaign_outcome_is_preserved_without_durable_recon_claim(tmp_path):
    at = datetime(2026, 11, 26, 20, 0, tzinfo=UTC)
    observation = CampaignObservationSource(clock=lambda: at).observe()
    binding = synthetic_account_binding()
    store = PortfolioManagerStore(tmp_path, binding.fingerprint)
    legacy_evaluation = CampaignPipeline(account_binding=binding)(
        observation, decision_at=at
    )
    legacy_semantic_inputs = {
        **legacy_evaluation.semantic_inputs,
        "semantic_key_version": "PM-PAR2-LEGACY/v1",
        "snapshot_id": "legacy-time-bound-research-snapshot",
    }
    legacy_key = _intent_key(
        binding.fingerprint,
        _stable_observation_record(observation),
        legacy_semantic_inputs,
    )
    legacy_audit = json.loads(json.dumps(legacy_evaluation.audit_payload))
    assert legacy_audit["brokerage"]["reconciliation"].get("durability") is None
    legacy_payload = {
        "schema": "portfolio-manager-outcome/v1",
        "account_fingerprint": binding.fingerprint,
        "observation": _observation_record(observation),
        "audit": legacy_audit,
        "presentation": _presentation_record(legacy_evaluation.presentation),
    }
    legacy_outcome, inserted = store.record_outcome(
        intent_key=legacy_key,
        snapshot_id=observation.snapshot_id,
        semantic_digest=_semantic_digest(legacy_evaluation.presentation),
        recorded_at=at,
        payload=legacy_payload,
    )
    assert inserted

    service = PortfolioManagerApplicationService(
        account_binding=binding,
        state_root=tmp_path,
        observation_source=CampaignObservationSource(clock=lambda: at),
        pipeline=CampaignPipeline(
            account_binding=binding,
            reconciliation_store=store,
        ),
        monitoring_interval=0.02,
        clock=lambda: at,
        state_store=store,
    )
    try:
        assert service.start()
        assert _wait_for(
            lambda: (
                service.snapshot().progress.status is ResearchRunStatus.COMPLETE
                and len(service.snapshot().history) == 2
            )
        )
        history = service.snapshot().history
        assert history[0].stored == legacy_outcome
        old_audit = json.loads(history[0].stored.payload_json)["audit"]
        new_audit = json.loads(history[1].stored.payload_json)["audit"]
        assert old_audit["brokerage"]["reconciliation"].get("durability") is None
        assert new_audit["brokerage"]["reconciliation"]["durability"] == (
            "DURABLE_SYNTHETIC"
        )
        assert (
            len(store.with_reconciliation_transaction(lambda events, _append: events))
            == 1
        )
    finally:
        service.stop()
        assert _wait_for(service.shutdown_complete)


def test_cached_snapshot_reads_do_not_start_workers_or_create_state(tmp_path):
    calls = {"observe": 0, "pipeline": 0}

    class Source:
        def observe(self):
            calls["observe"] += 1
            return SyntheticDemoObservationSource().observe()

    class Pipeline:
        def __call__(self, observation, *, decision_at):
            calls["pipeline"] += 1
            return SyntheticPortfolioPipeline()(observation, decision_at=decision_at)

    service = _service(tmp_path, source=Source(), pipeline=Pipeline())
    before_thread = get_ident()
    for _ in range(5):
        snapshot = service.snapshot()
        assert snapshot.lifecycle is ServiceLifecycle.STOPPED
    assert calls == {"observe": 0, "pipeline": 0}
    assert not service.state_path.exists()
    assert get_ident() == before_thread


def test_manual_refresh_updates_cached_progress_and_freshness(tmp_path):
    now = datetime(2026, 11, 26, 20, 0, tzinfo=UTC)
    initial = SyntheticDemoObservationSource(clock=lambda: now).observe()
    changed = replace(
        initial,
        positions=(
            replace(
                initial.positions[0],
                quantity=initial.positions[0].quantity + 1,
                available_to_sell=initial.positions[0].available_to_sell + 1,
            ),
            initial.positions[1],
        ),
    )

    class Source:
        calls = 0

        def observe(self):
            self.calls += 1
            return initial if self.calls == 1 else changed

    source = Source()
    service = _service(
        tmp_path,
        clock=lambda: now,
        source=source,
        interval=10.0,
    )
    try:
        assert service.start()
        assert _wait_for(lambda: service.snapshot().latest is not None)
        assert source.calls == 1
        assert service.refresh()
        assert _wait_for(
            lambda: (
                source.calls >= 2
                and service.snapshot().latest is not None
                and service.snapshot().latest.portfolio_snapshot_id
                == changed.snapshot_id
            )
        )
        snapshot = service.snapshot()
        assert snapshot.progress.status.value == "COMPLETE"
        assert snapshot.freshness.status == "FRESH"
        assert snapshot.research is not None
        assert snapshot.allocation
        assert snapshot.risk.reasons
    finally:
        service.stop()
        assert _wait_for(service.shutdown_complete)


def test_process_local_research_schedule_and_unavailability_are_cached(tmp_path):
    now = datetime(2026, 11, 26, 20, 0, tzinfo=UTC)
    initial = SyntheticDemoObservationSource(clock=lambda: now).observe()
    mismatch = replace(
        initial,
        account_fingerprint=sha256(b"different account").hexdigest(),
    )

    class Source:
        def observe(self):
            return mismatch

    service = PortfolioManagerApplicationService(
        account_binding=synthetic_account_binding(),
        state_root=tmp_path,
        observation_source=Source(),
        pipeline=SyntheticPortfolioPipeline(),
        monitoring_interval=0.05,
        research_interval=0.25,
        clock=lambda: now,
    )
    try:
        assert service.research_interval == 0.25
        service.set_research_interval(0.5)
        assert service.research_interval == 0.5
        assert service.start()
        assert _wait_for(
            lambda: service.snapshot().progress.status.value == "UNAVAILABLE"
        )
        snapshot = service.snapshot()
        assert snapshot.unavailable
        assert snapshot.unavailable[0].code == "ACCOUNT_BINDING_MISMATCH"
        assert snapshot.history == ()
    finally:
        service.stop()
        assert _wait_for(service.shutdown_complete)


def test_supplied_benchmark_facts_are_cached_without_becoming_policy(tmp_path):
    now = datetime(2026, 11, 26, 20, 0, tzinfo=UTC)

    class Pipeline:
        def __call__(self, observation, *, decision_at):
            evaluation = SyntheticPortfolioPipeline()(
                observation, decision_at=decision_at
            )
            return replace(
                evaluation,
                audit_payload={
                    **evaluation.audit_payload,
                    "performance": {
                        "benchmark": "SYNTHETIC-SPY",
                        "portfolio_return": "0.042",
                        "benchmark_return": "0.035",
                        "excess_return": "0.007",
                        "period": "2026-Q4",
                    },
                },
            )

    service = _service(tmp_path, clock=lambda: now, pipeline=Pipeline())
    try:
        assert service.start()
        assert _wait_for(lambda: service.snapshot().performance is not None)
        performance = service.snapshot().performance
        assert performance is not None
        assert performance.benchmark == "SYNTHETIC-SPY"
        assert performance.excess_return == "0.007"
        assert service.snapshot().latest is not None
        assert service.snapshot().latest.preview_legs
    finally:
        service.stop()
        assert _wait_for(service.shutdown_complete)


def test_manual_refresh_researches_unchanged_observation_with_new_inputs(tmp_path):
    now = datetime(2026, 11, 26, 20, 0, tzinfo=UTC)
    observation = SyntheticDemoObservationSource(clock=lambda: now).observe()

    class Source:
        def observe(self):
            return observation

    class ChangingResearch:
        calls = 0

        def __call__(self, value, *, decision_at):
            self.calls += 1
            evaluation = SyntheticPortfolioPipeline()(value, decision_at=decision_at)
            return replace(
                evaluation,
                semantic_inputs={
                    **evaluation.semantic_inputs,
                    "synthetic_research_revision": self.calls,
                },
            )

    pipeline = ChangingResearch()
    service = _service(
        tmp_path,
        clock=lambda: now,
        source=Source(),
        pipeline=pipeline,
        interval=10.0,
    )
    try:
        assert service.start()
        assert _wait_for(lambda: pipeline.calls == 1)
        assert _wait_for(lambda: len(service.snapshot().history) == 1)
        assert service.refresh()
        assert _wait_for(lambda: pipeline.calls >= 2)
        assert _wait_for(lambda: len(service.snapshot().history) == 2)
    finally:
        service.stop()
        assert _wait_for(service.shutdown_complete)


def test_periodic_research_runs_for_unchanged_holdings(tmp_path):
    now = datetime(2026, 11, 26, 20, 0, tzinfo=UTC)
    observation = SyntheticDemoObservationSource(clock=lambda: now).observe()

    class Source:
        def observe(self):
            return observation

    class ChangingResearch:
        calls = 0

        def __call__(self, value, *, decision_at):
            self.calls += 1
            evaluation = SyntheticPortfolioPipeline()(value, decision_at=decision_at)
            return replace(
                evaluation,
                semantic_inputs={
                    **evaluation.semantic_inputs,
                    "periodic_synthetic_research_revision": self.calls,
                },
            )

    pipeline = ChangingResearch()
    service = PortfolioManagerApplicationService(
        account_binding=synthetic_account_binding(),
        state_root=tmp_path,
        observation_source=Source(),
        pipeline=pipeline,
        monitoring_interval=10.0,
        research_interval=0.05,
        clock=lambda: now,
    )
    try:
        assert service.start()
        assert _wait_for(lambda: pipeline.calls >= 2)
        assert _wait_for(lambda: len(service.snapshot().history) >= 2)
    finally:
        service.stop()
        assert _wait_for(service.shutdown_complete)


def test_stop_cancels_periodic_research_for_unchanged_holdings(tmp_path):
    now = datetime(2026, 11, 26, 20, 0, tzinfo=UTC)
    observation = SyntheticDemoObservationSource(clock=lambda: now).observe()

    class Source:
        def observe(self):
            return observation

    class CountingResearch:
        calls = 0

        def __call__(self, value, *, decision_at):
            self.calls += 1
            return SyntheticPortfolioPipeline()(value, decision_at=decision_at)

    pipeline = CountingResearch()
    service = PortfolioManagerApplicationService(
        account_binding=synthetic_account_binding(),
        state_root=tmp_path,
        observation_source=Source(),
        pipeline=pipeline,
        monitoring_interval=10.0,
        research_interval=0.05,
        clock=lambda: now,
    )
    assert service.start()
    assert _wait_for(lambda: pipeline.calls == 1)
    service.stop()
    assert _wait_for(service.shutdown_complete)
    calls_after_stop = pipeline.calls
    sleep(0.15)
    assert pipeline.calls == calls_after_stop


def test_stop_restart_resets_periodic_deadline_without_duplicate_history(tmp_path):
    now = datetime(2026, 11, 26, 20, 0, tzinfo=UTC)
    observation = SyntheticDemoObservationSource(clock=lambda: now).observe()

    class Source:
        def observe(self):
            return observation

    class CountingResearch:
        calls = 0

        def __call__(self, value, *, decision_at):
            self.calls += 1
            return SyntheticPortfolioPipeline()(value, decision_at=decision_at)

    pipeline = CountingResearch()
    service = PortfolioManagerApplicationService(
        account_binding=synthetic_account_binding(),
        state_root=tmp_path,
        observation_source=Source(),
        pipeline=pipeline,
        monitoring_interval=10.0,
        research_interval=0.05,
        clock=lambda: now,
    )
    try:
        assert service.start()
        assert _wait_for(lambda: pipeline.calls == 1)
        service.stop()
        assert _wait_for(service.shutdown_complete)
        assert service.start()
        assert _wait_for(lambda: pipeline.calls == 2)
        assert _wait_for(lambda: len(service.snapshot().history) == 1)
    finally:
        service.stop()
        assert _wait_for(service.shutdown_complete)


def test_same_holdings_refresh_revision_retries_stale_research(tmp_path):
    now = datetime(2026, 11, 26, 20, 0, tzinfo=UTC)
    initial = SyntheticDemoObservationSource(clock=lambda: now).observe()
    first_decision_at = now + timedelta(seconds=1)
    refreshed_observed_at = now + timedelta(seconds=2)
    refreshed_decision_at = now + timedelta(seconds=3)
    refreshed = replace(initial, observed_at=refreshed_observed_at)
    clock = _ControlledClock(first_decision_at)
    first_started = Event()
    release_first = Event()
    refresh_ready = Event()
    allow_refresh = Event()
    evaluations = []

    class Source:
        calls = 0

        def observe(self):
            self.calls += 1
            if self.calls == 1:
                return initial
            refresh_ready.set()
            allow_refresh.wait()
            return refreshed

    class Pipeline:
        calls = 0

        def __call__(self, observation, *, decision_at):
            self.calls += 1
            evaluation = SyntheticPortfolioPipeline()(
                observation, decision_at=decision_at
            )
            evaluations.append((observation.snapshot_id, decision_at))
            if self.calls == 1:
                first_started.set()
                release_first.wait()
            return evaluation

    source = Source()
    pipeline = Pipeline()
    service = _service(
        tmp_path,
        clock=clock,
        source=source,
        pipeline=pipeline,
        interval=0.02,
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
    finally:
        allow_refresh.set()
        release_first.set()
        service.stop()
        assert _wait_for(service.shutdown_complete)


@pytest.mark.parametrize(
    ("clock_utc", "expected_state", "expected_open"),
    [
        (
            datetime(2026, 6, 10, 15, 0, tzinfo=UTC),
            TradingWindowState.OPEN_TRADING_WINDOW,
            True,
        ),
        (
            datetime(2026, 6, 10, 12, 0, tzinfo=UTC),
            TradingWindowState.PRE_MARKET,
            False,
        ),
        (
            datetime(2026, 6, 10, 21, 0, tzinfo=UTC),
            TradingWindowState.AFTER_HOURS,
            False,
        ),
        (
            datetime(2026, 6, 13, 15, 0, tzinfo=UTC),
            TradingWindowState.CLOSED_WEEKEND_OR_HOLIDAY,
            False,
        ),
        (
            datetime(2026, 11, 26, 15, 0, tzinfo=UTC),
            TradingWindowState.CLOSED_WEEKEND_OR_HOLIDAY,
            False,
        ),
    ],
)
def test_trading_window_evaluation_and_snapshot_states(
    tmp_path, clock_utc, expected_state, expected_open
):
    clock = _ControlledClock(clock_utc)
    service = _service(tmp_path, clock=clock)

    assessment = service.evaluate_trading_window()
    snapshot = service.snapshot()

    assert assessment.state is expected_state
    assert assessment.is_within_trading_window is expected_open
    assert snapshot.trading_window == assessment


def test_trading_window_evaluator_injection_and_type_validation(tmp_path):
    # 09:35 EDT (13:35 UTC) is open without buffer, but PRE_MARKET with 15m open buffer.
    clock = _ControlledClock(datetime(2026, 6, 10, 13, 35, tzinfo=UTC))
    evaluator = TradingWindowEvaluator(open_buffer_minutes=15)
    service = PortfolioManagerApplicationService(
        account_binding=synthetic_account_binding(),
        state_root=tmp_path,
        observation_source=SyntheticDemoObservationSource(clock=clock),
        pipeline=SyntheticPortfolioPipeline(),
        clock=clock,
        trading_window_evaluator=evaluator,
    )

    assert service.evaluate_trading_window().state is TradingWindowState.PRE_MARKET
    assert service.snapshot().trading_window is not None
    assert service.snapshot().trading_window.state is TradingWindowState.PRE_MARKET

    with pytest.raises(TypeError, match="trading_window_evaluator"):
        PortfolioManagerApplicationService(
            account_binding=synthetic_account_binding(),
            state_root=tmp_path,
            observation_source=SyntheticDemoObservationSource(clock=clock),
            pipeline=SyntheticPortfolioPipeline(),
            clock=clock,
            trading_window_evaluator="invalid",  # type: ignore[arg-type]
        )


def test_trading_window_out_of_range_synthetic_clock_falls_back_on_snapshot(tmp_path):
    clock = _ControlledClock(datetime(1990, 1, 2, 15, 0, tzinfo=UTC))
    service = _service(tmp_path, clock=clock)

    with pytest.raises(TradingWindowError):
        service.evaluate_trading_window()

    snapshot = service.snapshot()
    assert snapshot.trading_window is None


def test_cli_parser_accepts_trading_window_buffer_flags():
    parser = _parser()

    default_args = parser.parse_args([])
    assert default_args.open_buffer_minutes == 0
    assert default_args.close_buffer_minutes == 0

    configured_args = parser.parse_args(
        ["--open-buffer-minutes", "15", "--close-buffer-minutes", "10"]
    )
    assert configured_args.open_buffer_minutes == 15
    assert configured_args.close_buffer_minutes == 10


@pytest.mark.parametrize("mode", ["research", "simulation", "shadow", "supervised"])
def test_build_application_service_wires_trading_window_buffers(tmp_path, mode):
    parser = _parser()
    args = parser.parse_args(
        [
            "--mode",
            mode,
            "--open-buffer-minutes",
            "15",
            "--close-buffer-minutes",
            "10",
        ]
    )

    service = build_application_service(args, state_root_override=tmp_path)

    evaluator = service._trading_window_evaluator
    assert evaluator.open_buffer_minutes == 15
    assert evaluator.close_buffer_minutes == 10


def test_build_application_service_backward_compatible_without_buffer_attrs(tmp_path):
    parser = _parser()
    args = parser.parse_args(["--mode", "research"])
    delattr(args, "open_buffer_minutes")
    delattr(args, "close_buffer_minutes")

    service = build_application_service(args, state_root_override=tmp_path)

    evaluator = service._trading_window_evaluator
    assert evaluator.open_buffer_minutes == 0
    assert evaluator.close_buffer_minutes == 0


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--open-buffer-minutes", "-1"),
        ("--open-buffer-minutes", "180"),
        ("--close-buffer-minutes", "-5"),
        ("--close-buffer-minutes", "180"),
    ],
)
def test_build_application_service_rejects_invalid_trading_window_buffers(
    tmp_path, flag, value
):
    parser = _parser()
    args = parser.parse_args(["--mode", "research", flag, value])

    with pytest.raises(ValueError, match="must be in range"):
        build_application_service(args, state_root_override=tmp_path)


def test_application_main_rejects_invalid_trading_window_buffer_cli(capsys):
    result = application_main(["--mode", "research", "--open-buffer-minutes", "-1"])

    assert result == 2
    assert "open_buffer_minutes" in capsys.readouterr().err


def test_cli_parser_accepts_whole_shares_only_flag():
    parser = _parser()

    default_args = parser.parse_args([])
    assert default_args.whole_shares_only is False

    configured_args = parser.parse_args(["--whole-shares-only"])
    assert configured_args.whole_shares_only is True


@pytest.mark.parametrize("mode", [None, "research", "simulation", "supervised"])
def test_build_application_service_rejects_whole_shares_only_outside_shadow(
    tmp_path, mode
):
    parser = _parser()
    argv = ["--whole-shares-only"]
    if mode is not None:
        argv = ["--mode", mode, *argv]
    args = parser.parse_args(argv)

    with pytest.raises(ValueError, match="--whole-shares-only requires --mode shadow"):
        build_application_service(args, state_root_override=tmp_path)


def test_application_main_rejects_whole_shares_only_outside_shadow_cli(capsys):
    result = application_main(["--mode", "research", "--whole-shares-only"])

    assert result == 2
    assert "--whole-shares-only requires --mode shadow" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("strategy", "pipeline_attr", "eval_attr"),
    [
        (
            "balanced_top3",
            "BalancedTop3ShadowStrategyPipeline",
            "BalancedTop3ShadowEvaluationPipeline",
        ),
        (
            "low_turn_dual_trend",
            "LowTurnDualTrendShadowStrategyPipeline",
            "LowTurnDualTrendShadowEvaluationPipeline",
        ),
        (
            "strategy_k",
            "StrategyKShadowStrategyPipeline",
            "StrategyKShadowEvaluationPipeline",
        ),
    ],
)
@pytest.mark.parametrize(
    ("whole_shares_only", "expected_allow_fractional"),
    [
        (False, True),
        (True, False),
    ],
)
def test_build_application_service_wires_fractional_shares_for_non_a149_shadow(
    tmp_path,
    monkeypatch,
    strategy,
    pipeline_attr,
    eval_attr,
    whole_shares_only,
    expected_allow_fractional,
):
    import inspect

    from trading_bot.portfolio_manager import (
        operational_market_inputs,
        pm_shadow_strategy,
        shadow_preview,
    )

    real_pipeline_cls = getattr(pm_shadow_strategy, pipeline_attr)
    assert (
        "allow_fractional_shares"
        in inspect.signature(real_pipeline_cls.__init__).parameters
    )

    captured: dict[str, object] = {}

    class _FakeStrategyPipeline:
        def __init__(self, *args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs

    class _FakeEvalPipeline:
        def __init__(self, strategy_pipeline, *, account_binding, attestation):
            self.strategy_pipeline = strategy_pipeline
            self.account_binding = account_binding
            self.attestation = attestation

        def __call__(self, observation, *, decision_at):
            raise NotImplementedError

    monkeypatch.setattr(
        operational_market_inputs,
        "admit_operational_market_input_packet",
        lambda *_args, **_kwargs: (object(), object()),
    )
    monkeypatch.setattr(
        shadow_preview,
        "load_shadow_observation_from_json",
        lambda *_args, **_kwargs: object(),
    )
    monkeypatch.setattr(pm_shadow_strategy, pipeline_attr, _FakeStrategyPipeline)
    monkeypatch.setattr(pm_shadow_strategy, eval_attr, _FakeEvalPipeline)

    attestation = shadow_preview.q6_accepted_account_scope_attestation()
    obs_json = tmp_path / "obs.json"
    obs_json.write_text("{}", encoding="utf-8")

    parser = _parser()
    argv = [
        "--mode",
        "shadow",
        "--shadow-strategy",
        strategy,
        "--market-inputs-dir",
        str(tmp_path),
        "--shadow-observation-json",
        str(obs_json),
    ]
    if whole_shares_only:
        argv.append("--whole-shares-only")
    args = parser.parse_args(argv)

    service = build_application_service(
        args,
        state_root_override=tmp_path / "state",
        shadow_clock=lambda: datetime(2026, 6, 10, 15, 0, tzinfo=UTC),
    )

    assert isinstance(service._pipeline, _FakeEvalPipeline)
    assert service._pipeline.attestation == attestation
    assert captured["kwargs"]["allow_fractional_shares"] is expected_allow_fractional


def test_build_application_service_leaves_a149_shadow_without_fractional_kwarg(
    tmp_path, monkeypatch
):
    from trading_bot.portfolio_manager import (
        operational_market_inputs,
        pm_shadow_strategy,
        shadow_preview,
    )

    captured: dict[str, object] = {}

    class _FakeA149StrategyPipeline:
        def __init__(self, *args, **kwargs):
            captured["kwargs"] = kwargs

    class _FakeA149EvalPipeline:
        def __init__(self, strategy_pipeline, *, account_binding, attestation):
            self.strategy_pipeline = strategy_pipeline

        def __call__(self, observation, *, decision_at):
            raise NotImplementedError

    monkeypatch.setattr(
        operational_market_inputs,
        "admit_operational_market_input_packet",
        lambda *_args, **_kwargs: (object(), object()),
    )
    monkeypatch.setattr(
        shadow_preview,
        "load_shadow_observation_from_json",
        lambda *_args, **_kwargs: object(),
    )
    monkeypatch.setattr(
        pm_shadow_strategy, "A149ShadowStrategyPipeline", _FakeA149StrategyPipeline
    )
    monkeypatch.setattr(
        pm_shadow_strategy, "A149ShadowEvaluationPipeline", _FakeA149EvalPipeline
    )

    obs_json = tmp_path / "obs.json"
    obs_json.write_text("{}", encoding="utf-8")

    parser = _parser()
    args = parser.parse_args(
        [
            "--mode",
            "shadow",
            "--shadow-strategy",
            "a149",
            "--market-inputs-dir",
            str(tmp_path),
            "--shadow-observation-json",
            str(obs_json),
        ]
    )

    service = build_application_service(
        args,
        state_root_override=tmp_path / "state",
        shadow_clock=lambda: datetime(2026, 6, 10, 15, 0, tzinfo=UTC),
    )

    assert isinstance(service._pipeline, _FakeA149EvalPipeline)
    assert "allow_fractional_shares" not in captured["kwargs"]


def test_application_service_surfaces_optional_strategy_pivot_on_snapshot(tmp_path):
    from decimal import Decimal

    from trading_bot.portfolio_manager.strategy_pivot import (
        StrategyEvidence,
        evaluate_strategy_pivot,
    )

    default_service = _service(tmp_path / "default")
    assert default_service.snapshot().strategy_pivot is None

    with pytest.raises(TypeError, match="PivotAssessment"):
        PortfolioManagerApplicationService(
            account_binding=synthetic_account_binding(),
            state_root=tmp_path / "bad",
            observation_source=SyntheticDemoObservationSource(),
            pipeline=SyntheticPortfolioPipeline(),
            strategy_pivot="invalid",  # type: ignore[arg-type]
        )

    assessment = evaluate_strategy_pivot(
        StrategyEvidence(
            strategy_id="a149",
            evaluation_window="OOS 2016-01..2026-11",
            cagr=Decimal("0.1100"),
            sharpe=Decimal("0.85"),
            max_drawdown=Decimal("-0.1134"),
            positive_month_fraction=Decimal("0.62"),
            observations=131,
            after_tax=True,
        ),
        [
            StrategyEvidence(
                strategy_id="strategy_k",
                evaluation_window="OOS 2016-01..2026-11",
                cagr=Decimal("0.1350"),
                sharpe=Decimal("1.02"),
                max_drawdown=Decimal("-0.1200"),
                positive_month_fraction=Decimal("0.65"),
                observations=131,
                after_tax=True,
            )
        ],
    )
    service = PortfolioManagerApplicationService(
        account_binding=synthetic_account_binding(),
        state_root=tmp_path / "with_pivot",
        observation_source=SyntheticDemoObservationSource(),
        pipeline=SyntheticPortfolioPipeline(),
        strategy_pivot=assessment,
    )
    assert service.snapshot().strategy_pivot == assessment


def test_cli_pivot_evidence_json_wires_assessment_and_fails_cleanly(tmp_path, capsys):
    evidence_file = tmp_path / "pivot.json"
    evidence_file.write_text(
        json.dumps(
            {
                "schema": "pm-strategy-pivot-evidence/v1",
                "active": {
                    "strategy_id": "a149",
                    "evaluation_window": "OOS 2016-01..2026-11",
                    "cagr": "0.1100",
                    "sharpe": "0.85",
                    "max_drawdown": "-0.1134",
                    "positive_month_fraction": "0.62",
                    "observations": 131,
                    "after_tax": True,
                },
                "candidates": [
                    {
                        "strategy_id": "strategy_k",
                        "evaluation_window": "OOS 2016-01..2026-11",
                        "cagr": "0.1350",
                        "sharpe": "1.02",
                        "max_drawdown": "-0.1200",
                        "positive_month_fraction": "0.65",
                        "observations": 131,
                        "after_tax": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    parser = _parser()
    args = parser.parse_args(
        ["--mode", "research", "--pivot-evidence-json", str(evidence_file)]
    )
    service = build_application_service(args, state_root_override=tmp_path / "state")
    pivot = service.snapshot().strategy_pivot
    assert pivot is not None
    assert pivot.pivot_advisory is True
    assert pivot.recommended_candidate is not None
    assert pivot.recommended_candidate.strategy_id == "strategy_k"

    bad_file = tmp_path / "bad_pivot.json"
    bad_file.write_text('{"schema": "wrong"}', encoding="utf-8")
    exit_code = application_main(
        ["--mode", "research", "--pivot-evidence-json", str(bad_file)]
    )
    assert exit_code == 2
    assert "schema" in capsys.readouterr().err.lower()


def test_shadow_observation_json_wires_market_quotes_when_present(
    tmp_path, monkeypatch
):
    from decimal import Decimal

    from trading_bot.portfolio_manager import (
        operational_market_inputs,
        pm_shadow_strategy,
        shadow_preview,
    )

    captured_calls: list[dict[str, object]] = []

    class _FakeLowTurnStrategyPipeline:
        def __init__(self, *args, **kwargs):
            captured_calls.append(kwargs)

    class _FakeLowTurnEvalPipeline:
        def __init__(self, strategy_pipeline, *, account_binding, attestation):
            self.strategy_pipeline = strategy_pipeline

        def __call__(self, observation, *, decision_at):
            raise NotImplementedError

    monkeypatch.setattr(
        operational_market_inputs,
        "admit_operational_market_input_packet",
        lambda *_args, **_kwargs: (object(), object()),
    )
    monkeypatch.setattr(
        shadow_preview,
        "load_shadow_observation_from_json",
        lambda *_args, **_kwargs: object(),
    )
    monkeypatch.setattr(
        pm_shadow_strategy,
        "LowTurnDualTrendShadowStrategyPipeline",
        _FakeLowTurnStrategyPipeline,
    )
    monkeypatch.setattr(
        pm_shadow_strategy,
        "LowTurnDualTrendShadowEvaluationPipeline",
        _FakeLowTurnEvalPipeline,
    )

    # Case 1: observation JSON with market_quote_payloads
    with_quotes_json = tmp_path / "obs_with_quotes.json"
    with_quotes_json.write_text(
        json.dumps(
            {
                "schema": "arch152-pm-shadow-account-scope-observation/v1",
                "observed_at": "2026-06-10T15:00:00Z",
                "market_quote_payloads": [
                    {
                        "data": {
                            "results": [
                                {
                                    "quote": {
                                        "symbol": "SPY",
                                        "adjusted_previous_close": "540.00",
                                        "ask_price": "542.15",
                                        "bid_price": "542.14",
                                        "has_traded": True,
                                        "last_non_reg_trade_price": None,
                                        "last_trade_price": "542.15",
                                        "previous_close": "540.00",
                                        "previous_close_date": "2026-06-09",
                                        "state": "active",
                                        "venue_ask_time": "2026-06-10T14:59:00Z",
                                        "venue_bid_time": "2026-06-10T14:59:00Z",
                                        "venue_last_non_reg_trade_time": None,
                                        "venue_last_trade_time": "2026-06-10T14:59:00Z",
                                    },
                                    "close": None,
                                }
                            ],
                            "closes_error": None,
                        }
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    parser = _parser()
    args = parser.parse_args(
        [
            "--mode",
            "shadow",
            "--shadow-strategy",
            "low_turn_dual_trend",
            "--market-inputs-dir",
            str(tmp_path),
            "--shadow-observation-json",
            str(with_quotes_json),
        ]
    )
    service = build_application_service(
        args,
        state_root_override=tmp_path / "state1",
        shadow_clock=lambda: datetime(2026, 6, 10, 15, 0, tzinfo=UTC),
    )
    assert isinstance(service._pipeline, _FakeLowTurnEvalPipeline)
    quotes = captured_calls[-1]["market_quotes"]
    assert quotes is not None
    assert len(quotes) == 1
    assert str(quotes[0].symbol) == "SPY"
    assert quotes[0].price == Decimal("542.15")

    # Case 2: legacy observation JSON without market_quote_payloads
    legacy_json = tmp_path / "obs_legacy.json"
    legacy_json.write_text("{}", encoding="utf-8")
    args_legacy = parser.parse_args(
        [
            "--mode",
            "shadow",
            "--shadow-strategy",
            "low_turn_dual_trend",
            "--market-inputs-dir",
            str(tmp_path),
            "--shadow-observation-json",
            str(legacy_json),
        ]
    )
    build_application_service(
        args_legacy,
        state_root_override=tmp_path / "state2",
        shadow_clock=lambda: datetime(2026, 6, 10, 15, 0, tzinfo=UTC),
    )
    assert captured_calls[-1]["market_quotes"] is None
