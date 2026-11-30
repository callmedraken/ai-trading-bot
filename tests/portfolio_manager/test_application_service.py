from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from threading import Event, Lock, get_ident
from time import monotonic, sleep

from trading_bot.portfolio_manager.application_service import (
    PipelineEvaluation,
    PortfolioManagerApplicationService,
    ResearchRunStatus,
    ServiceLifecycle,
    WorkerHealth,
    _intent_key,
    _observation_record,
    _presentation_record,
    _reconciliation_display,
    _semantic_digest,
    _stable_observation_record,
)
from trading_bot.portfolio_manager.campaign_simulation import (
    CampaignObservationSource,
    CampaignPipeline,
)
from trading_bot.portfolio_manager.models import PortfolioObservation
from trading_bot.portfolio_manager.store import PortfolioManagerStore
from trading_bot.portfolio_manager.synthetic_demo import (
    SyntheticDemoObservationSource,
    SyntheticPortfolioPipeline,
    synthetic_account_binding,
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
        retained_outcome = first.snapshot().history[0].stored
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
        assert second.snapshot().history[0].stored == retained_outcome
        second_events = store.with_reconciliation_transaction(
            lambda events, _append: events
        )
        assert second_events == first_events
    finally:
        first.stop()
        second.stop()
        assert _wait_for(first.shutdown_complete)
        assert _wait_for(second.shutdown_complete)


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
    assert _reconciliation_display(legacy_audit) is None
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
        assert _reconciliation_display(old_audit) is None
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
