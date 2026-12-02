from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from threading import Event, Thread
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from trading_bot.domain import Bar, Symbol
from trading_bot.experiments.filtered_trend_data import UNIVERSE
from trading_bot.portfolio_manager import store as store_module
from trading_bot.portfolio_manager.arch149_market_inputs import (
    MarketInputPanel,
    MarketInputSeries,
    bind_synthetic_session_shape,
)
from trading_bot.portfolio_manager.brokerage import (
    BrokeragePolicy,
    ReconciliationStatus,
    adopt_observation,
    approve_preview,
    bind_order_plan,
)
from trading_bot.portfolio_manager.decision import (
    Action,
    DecisionBatch,
    InvestmentHorizon,
    Recommendation,
)
from trading_bot.portfolio_manager.decision_composition import (
    DecisionCompositionPipeline,
    InjectedDirective,
    InjectedDirectiveAction,
)
from trading_bot.portfolio_manager.execution_simulation import (
    SimulatedDisposition,
    SimulatedExecutionRequest,
    SimulatedOrderResponse,
    SimulatedResponseLost,
    SimulationMode,
    SimulationRecoveryFact,
    SimulationRecoveryState,
    SimulationStatus,
    SimulationStopGate,
    load_simulation_status,
    recover_simulated_intent,
    simulate_leg,
)
from trading_bot.portfolio_manager.historical_research import HistoricalPriceBasis
from trading_bot.portfolio_manager.models import (
    AccountBinding,
    ObservationProvenance,
    canonical_decimal,
)
from trading_bot.portfolio_manager.planning import PreviewSide, plan_preview
from trading_bot.portfolio_manager.risk import RiskPolicy, evaluate_recommendations
from trading_bot.portfolio_manager.store import (
    PortfolioManagerStore,
    PortfolioManagerStoreConflict,
)
from trading_bot.portfolio_manager.synthetic_demo import synthetic_account_binding

from .conftest import ACCOUNT_FP, NOW, make_observation, make_position, make_research

SIMULATION_ACCOUNT_FP = synthetic_account_binding().fingerprint


def _request(
    state_root,
    *,
    action: Action = Action.BUY,
    current_quantity: str = "1",
    target_quantity: str = "2",
    observed_at: datetime = NOW,
    as_of: datetime = NOW,
    cash: str = "10000",
    account: str = SIMULATION_ACCOUNT_FP,
    provenance: ObservationProvenance = ObservationProvenance.SYNTHETIC,
    strategy_version: str = "v1",
    risk_policy: RiskPolicy | None = None,
    symbol: str = "SPY",
):
    positions = (
        (make_position(symbol, current_quantity, price="100", price_at=observed_at),)
        if Decimal(current_quantity) > 0
        else ()
    )
    observation = make_observation(
        positions,
        cash=cash,
        account_fingerprint=account,
        observed_account_fingerprint=account,
        observed_at=observed_at,
        provenance=provenance,
    )
    research = make_research(
        observation,
        opportunity_quotes=((symbol, "100"),) if not positions else (),
        observed_at=observed_at,
    )
    recommendation = Recommendation(
        symbol=Symbol(symbol),
        action=action,
        portfolio_snapshot_id=observation.snapshot_id,
        account_fingerprint=account,
        research_input_id=research.research_input_id,
        strategy_id="SYNTHETIC_TEST_EXECUTION",
        strategy_version=strategy_version,
        decision_at=as_of,
        investment_horizon=InvestmentHorizon("TEST_90D", 90),
        target_quantity=Decimal(target_quantity),
        rationale="Exact fake-only execution fixture.",
        evidence_available=True,
    )
    batch = DecisionBatch(
        portfolio_snapshot_id=observation.snapshot_id,
        account_fingerprint=account,
        research_input_id=research.research_input_id,
        strategy_id="SYNTHETIC_TEST_EXECUTION",
        strategy_version=strategy_version,
        decision_at=as_of,
        recommendations=(recommendation,),
        unavailable=(),
    )
    policy = risk_policy or RiskPolicy()
    risks = evaluate_recommendations(
        observation,
        research,
        batch,
        policy,
        decision_at=as_of,
    )
    plan = plan_preview(observation, batch, risks)
    adoption = adopt_observation(
        observation,
        AccountBinding(account),
        as_of=as_of,
        policy=BrokeragePolicy(maximum_observation_age=policy.maximum_observation_age),
    )
    proposal = bind_order_plan(
        adoption,
        batch,
        plan,
        as_of=as_of,
        maximum_observation_age=policy.maximum_observation_age,
    )
    approval = approve_preview(
        proposal,
        intent_id=proposal.intent_id,
        approved_at=as_of,
    )
    request = SimulatedExecutionRequest(
        mode=SimulationMode.SIMULATION_DISARMED,
        account_binding=AccountBinding(account),
        observation=observation,
        research=research,
        decision_batch=batch,
        risk_policy=policy,
        plan=plan,
        proposal=proposal,
        approval=approval,
        leg_id=plan.legs[0].leg_id,
        as_of=as_of,
    )
    return request, PortfolioManagerStore(state_root, account)


def _response(
    disposition: SimulatedDisposition,
    *,
    quantity: str | None = "1",
    response_at: datetime = NOW + timedelta(seconds=1),
    response_id: int = 1,
) -> SimulatedOrderResponse:
    return SimulatedOrderResponse(
        response_id=UUID(f"{response_id:08x}-1111-4111-8111-{response_id:012x}"),
        disposition=disposition,
        observed_at=response_at,
        filled_quantity=None if quantity is None else Decimal(quantity),
    )


def _recover(request, store, response, *, as_of=None):
    stored = next(
        item
        for item in store.load_simulated_intents()
        if item.intent_id == request.proposal.intent_id
        and item.leg_id == request.leg_id
    )
    return recover_simulated_intent(
        store,
        SimulationRecoveryFact(
            account_fingerprint=request.account_binding.fingerprint,
            intent_id=request.proposal.intent_id,
            leg_id=request.leg_id,
            request_digest=stored.request_digest,
            response=response,
            as_of=response.observed_at if as_of is None else as_of,
            maximum_age=request.risk_policy.maximum_observation_age,
        ),
    )


def _schema(store: PortfolioManagerStore) -> str:
    with sqlite3.connect(store.path) as connection:
        return connection.execute(
            "SELECT value FROM store_metadata WHERE name = 'schema'"
        ).fetchone()[0]


def _table_count(store: PortfolioManagerStore, table: str) -> int:
    with sqlite3.connect(store.path) as connection:
        return connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def _seed_history(store: PortfolioManagerStore, *, with_reconciliation: bool) -> None:
    store.record_outcome(
        intent_key=hashlib.sha256(b"old intent").hexdigest(),
        snapshot_id=UUID("11111111-1111-4111-8111-111111111111"),
        semantic_digest=hashlib.sha256(b"old outcome").hexdigest(),
        recorded_at=NOW,
        payload={"schema": "portfolio-manager-outcome/v1", "audit": {}},
    )
    if with_reconciliation:
        store.with_reconciliation_transaction(lambda _events, _append: None)


@pytest.mark.parametrize("legacy_schema", ["v1", "v2"])
def test_execution_migrates_v1_and_v2_transactionally_and_preserves_history(
    tmp_path, legacy_schema
):
    request, store = _request(tmp_path)
    _seed_history(store, with_reconciliation=legacy_schema == "v2")
    assert _schema(store) == f"portfolio-manager-history/{legacy_schema}"

    result = simulate_leg(
        request,
        store,
        lambda _instruction: _response(SimulatedDisposition.FILLED),
        stop_gate=SimulationStopGate(),
    )

    assert result.status is SimulationStatus.FILLED
    assert _schema(store) == "portfolio-manager-history/v4"
    assert len(store.load_recent()) == 1
    assert len(store.load_simulated_intents()) == 1


@pytest.mark.parametrize("legacy_schema", ["v1", "v2"])
def test_read_only_simulation_projection_does_not_upgrade_legacy_history(
    tmp_path, legacy_schema
):
    _request_value, store = _request(tmp_path)
    _seed_history(store, with_reconciliation=legacy_schema == "v2")

    assert load_simulation_status(store) == ()
    assert _schema(store) == f"portfolio-manager-history/{legacy_schema}"


def test_read_only_v3_status_and_recovery_migrate_without_changing_intent(tmp_path):
    request, store = _request(tmp_path)

    def lose_response(_instruction):
        raise SimulatedResponseLost("fixture only")

    simulate_leg(request, store, lose_response, stop_gate=SimulationStopGate())
    original = store.load_simulated_intents()[0]
    with sqlite3.connect(store.path) as connection:
        connection.execute("DROP TABLE simulation_recovery_events")
        connection.execute(
            "UPDATE store_metadata SET value = ? WHERE name = 'schema'",
            ("portfolio-manager-history/v3",),
        )

    projection = load_simulation_status(store)[0]
    assert projection.status is SimulationStatus.PENDING
    assert _schema(store) == "portfolio-manager-history/v3"

    recovered = _recover(
        request,
        store,
        _response(
            SimulatedDisposition.FILLED,
            response_at=NOW + timedelta(seconds=2),
            response_id=2,
        ),
    )
    retained = store.load_simulated_intents()[0]
    assert recovered.status is SimulationStatus.FILLED
    assert _schema(store) == "portfolio-manager-history/v4"
    assert retained.status == original.status == "PENDING"
    assert retained.response_json is None
    assert original.response_json is None
    assert retained.response_digest is None
    assert original.response_digest is None
    assert _table_count(store, "simulation_recovery_events") == 1


def test_v3_partial_status_uses_canonical_fold_and_duplicate_never_resends(tmp_path):
    request, store = _request(tmp_path)
    simulate_leg(
        request,
        store,
        lambda _instruction: _response(
            SimulatedDisposition.PARTIAL,
            quantity="0.5",
        ),
        stop_gate=SimulationStopGate(),
    )
    with sqlite3.connect(store.path) as connection:
        row = connection.execute(
            "SELECT sequence, response_json FROM simulation_intents"
        ).fetchone()
        legacy_response = json.loads(row[1])
        legacy_response["reconciliation"].pop("cumulative_filled_quantity")
        legacy_json = json.dumps(
            legacy_response,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
        connection.execute(
            "UPDATE simulation_intents SET response_json = ? WHERE sequence = ?",
            (legacy_json, row[0]),
        )
        connection.execute("DROP TABLE simulation_recovery_events")
        connection.execute(
            "UPDATE store_metadata SET value = ? WHERE name = 'schema'",
            ("portfolio-manager-history/v3",),
        )
    original = store.load_simulated_intents()[0]

    before_status = hashlib.sha256(store.path.read_bytes()).digest()
    projection = load_simulation_status(store)[0]
    assert projection.status is SimulationStatus.PARTIAL
    assert projection.cumulative_filled_quantity == Decimal("0.5")
    assert _schema(store) == "portfolio-manager-history/v3"
    assert hashlib.sha256(store.path.read_bytes()).digest() == before_status

    calls = []
    duplicate = simulate_leg(
        request,
        store,
        lambda instruction: calls.append(instruction),
        stop_gate=SimulationStopGate(),
    )
    assert duplicate.status is SimulationStatus.PARTIAL
    assert duplicate.cumulative_filled_quantity == Decimal("0.5")
    assert duplicate.recovery_required
    assert not duplicate.fake_call_made
    assert calls == []

    recovered = _recover(
        request,
        store,
        _response(
            SimulatedDisposition.FILLED,
            response_at=NOW + timedelta(seconds=2),
            response_id=2,
        ),
    )
    retained = store.load_simulated_intents()[0]
    assert recovered.status is SimulationStatus.FILLED
    assert recovered.cumulative_filled_quantity == Decimal("1")
    assert _schema(store) == "portfolio-manager-history/v4"
    assert retained.status == original.status == "PARTIAL"
    assert retained.response_json == original.response_json
    assert retained.response_digest == original.response_digest
    assert _table_count(store, "simulation_recovery_events") == 1


def test_non_synthetic_observation_is_rejected_before_any_store_write(tmp_path):
    request, store = _request(tmp_path)
    request = replace(
        request,
        observation=replace(
            request.observation,
            provenance=ObservationProvenance.ROBINHOOD_READ_ONLY,
        ),
    )
    calls = []

    with pytest.raises(ValueError, match="synthetic observation"):
        simulate_leg(
            request,
            store,
            lambda instruction: calls.append(instruction),
            stop_gate=SimulationStopGate(),
        )

    assert calls == []
    assert not store.path.exists()


def test_non_synthetic_account_binding_is_rejected_before_any_store_write(tmp_path):
    request, store = _request(tmp_path, account=ACCOUNT_FP)

    with pytest.raises(ValueError, match="fixed synthetic account"):
        simulate_leg(
            request,
            store,
            lambda _instruction: pytest.fail("fake call must not run"),
            stop_gate=SimulationStopGate(),
        )

    assert not store.path.exists()


def test_wrong_store_account_is_rejected_before_any_store_write(tmp_path):
    request, _store = _request(tmp_path)
    wrong_store = PortfolioManagerStore(tmp_path, hashlib.sha256(b"other").hexdigest())

    with pytest.raises(ValueError, match="store account"):
        simulate_leg(
            request,
            wrong_store,
            lambda _instruction: pytest.fail("fake call must not run"),
            stop_gate=SimulationStopGate(),
        )

    assert not wrong_store.path.exists()


def test_approval_plan_and_risk_mismatches_fail_before_reservation(tmp_path):
    request, store = _request(tmp_path)
    forged = replace(
        request,
        approval=replace(request.approval, preview_digest="0" * 64),
    )

    with pytest.raises(ValueError, match="approval"):
        simulate_leg(
            forged,
            store,
            lambda _instruction: pytest.fail("fake call must not run"),
            stop_gate=SimulationStopGate(),
        )
    assert not store.path.exists()

    loose_policy = RiskPolicy(maximum_position_weight=Decimal("0.26"))
    loose_request, loose_store = _request(tmp_path / "loose", risk_policy=loose_policy)
    with pytest.raises(ValueError, match="looser"):
        simulate_leg(
            loose_request,
            loose_store,
            lambda _instruction: pytest.fail("fake call must not run"),
            stop_gate=SimulationStopGate(),
        )
    assert not loose_store.path.exists()


@pytest.mark.parametrize(
    ("disposition", "quantity", "expected_status", "expected_reconciliation"),
    [
        (
            SimulatedDisposition.FILLED,
            "1",
            SimulationStatus.FILLED,
            ReconciliationStatus.CONFIRMED,
        ),
        (
            SimulatedDisposition.PARTIAL,
            "0.5",
            SimulationStatus.PARTIAL,
            ReconciliationStatus.PARTIAL,
        ),
        (SimulatedDisposition.REJECTED, "0", SimulationStatus.REJECTED, None),
        (SimulatedDisposition.CANCELLED, "0", SimulationStatus.CANCELLED, None),
        (
            SimulatedDisposition.CANCELLED,
            "0.5",
            SimulationStatus.CANCELLED,
            ReconciliationStatus.PARTIAL,
        ),
        (
            SimulatedDisposition.UNKNOWN,
            None,
            SimulationStatus.UNKNOWN,
            ReconciliationStatus.UNKNOWN,
        ),
    ],
)
def test_typed_fake_dispositions_use_existing_reconciliation_without_coercion(
    tmp_path, disposition, quantity, expected_status, expected_reconciliation
):
    request, store = _request(tmp_path)
    response = _response(disposition, quantity=quantity)

    result = simulate_leg(
        request,
        store,
        lambda _instruction: response,
        stop_gate=SimulationStopGate(),
    )

    assert result.status is expected_status
    assert result.reconciliation_status is expected_reconciliation
    assert result.recovery_required is (
        expected_status in {SimulationStatus.PARTIAL, SimulationStatus.UNKNOWN}
        or (disposition is SimulatedDisposition.CANCELLED and quantity != "0")
    )
    projection = load_simulation_status(store)[0]
    assert projection.status is expected_status
    assert projection.mode is SimulationMode.SIMULATION_DISARMED
    assert projection.requested_quantity == Decimal("1")
    assert projection.recovery_required is result.recovery_required


def test_pending_reservation_precedes_fake_call_and_lost_response_never_resends(
    tmp_path,
):
    request, store = _request(tmp_path)
    calls = []

    def lose_response(_instruction):
        calls.append("called")
        assert store.load_simulated_intents()[0].status == "PENDING"
        raise SimulatedResponseLost("fixture only")

    first = simulate_leg(request, store, lose_response, stop_gate=SimulationStopGate())
    second = simulate_leg(
        request,
        store,
        lambda _instruction: calls.append("resend"),
        stop_gate=SimulationStopGate(),
    )

    assert first.status is SimulationStatus.PENDING
    assert first.recovery_required
    assert first.recovery_state is SimulationRecoveryState.REQUIRED
    assert second.status is SimulationStatus.PENDING
    assert second.recovery_state is SimulationRecoveryState.REQUIRED
    assert not second.fake_call_made
    assert calls == ["called"]


def test_unresolved_hold_is_account_wide_and_blocks_new_intents(tmp_path):
    request, store = _request(tmp_path)
    unknown = _response(SimulatedDisposition.UNKNOWN, quantity=None)
    first = simulate_leg(
        request,
        store,
        lambda _instruction: unknown,
        stop_gate=SimulationStopGate(),
    )
    other_request, other_store = _request(tmp_path, target_quantity="3")
    calls = []

    assert first.status is SimulationStatus.UNKNOWN
    with pytest.raises(PortfolioManagerStoreConflict, match="unresolved"):
        simulate_leg(
            other_request,
            other_store,
            lambda instruction: calls.append(instruction),
            stop_gate=SimulationStopGate(),
        )
    assert calls == []


def test_filled_buy_requires_new_account_observation_and_replan_for_next_leg(
    tmp_path,
):
    first_request, store = _request(tmp_path)
    simulate_leg(
        first_request,
        store,
        lambda _instruction: _response(SimulatedDisposition.FILLED),
        stop_gate=SimulationStopGate(),
    )
    alternate_request, _other_store = _request(
        tmp_path,
        target_quantity="3",
    )
    calls = []

    with pytest.raises(PortfolioManagerStoreConflict, match="newer observation"):
        simulate_leg(
            alternate_request,
            store,
            lambda instruction: calls.append(instruction),
            stop_gate=SimulationStopGate(),
        )
    assert calls == []

    next_at = NOW + timedelta(minutes=2)
    fresh_request, _fresh_store = _request(
        tmp_path,
        current_quantity="2",
        target_quantity="3",
        observed_at=next_at,
        as_of=next_at,
        cash="9800",
    )
    fresh = simulate_leg(
        fresh_request,
        store,
        lambda _instruction: _response(
            SimulatedDisposition.FILLED,
            response_at=next_at + timedelta(seconds=1),
            response_id=2,
        ),
        stop_gate=SimulationStopGate(),
    )
    assert fresh.status is SimulationStatus.FILLED


def test_partial_fill_hold_blocks_new_intents_even_after_restart(tmp_path):
    request, store = _request(tmp_path)
    first = simulate_leg(
        request,
        store,
        lambda _instruction: _response(
            SimulatedDisposition.PARTIAL,
            quantity="0.5",
        ),
        stop_gate=SimulationStopGate(),
    )
    restarted_store = PortfolioManagerStore(tmp_path, SIMULATION_ACCOUNT_FP)
    new_request, _unused_store = _request(tmp_path, target_quantity="3")
    calls = []

    assert first.status is SimulationStatus.PARTIAL
    with pytest.raises(PortfolioManagerStoreConflict, match="unresolved"):
        simulate_leg(
            new_request,
            restarted_store,
            lambda instruction: calls.append(instruction),
            stop_gate=SimulationStopGate(),
        )
    assert calls == []


def test_pending_late_fact_recovery_is_durable_and_never_resends(tmp_path):
    request, store = _request(tmp_path)
    calls = []

    def lose_response(_instruction):
        calls.append("called")
        raise SimulatedResponseLost("fixture only")

    pending = simulate_leg(
        request, store, lose_response, stop_gate=SimulationStopGate()
    )
    original = store.load_simulated_intents()[0]
    assert pending.status is SimulationStatus.PENDING
    assert original.response_json is None
    assert original.recovery_required

    late = _response(
        SimulatedDisposition.FILLED,
        response_at=NOW + timedelta(seconds=2),
        response_id=2,
    )
    recovered = _recover(request, store, late)
    assert recovered.status is SimulationStatus.FILLED
    assert recovered.recovery_state is SimulationRecoveryState.RECOVERED
    assert not recovered.recovery_required
    assert recovered.cumulative_filled_quantity == Decimal("1")
    assert recovered.terminal
    assert store.load_simulated_intents()[0].response_json is None
    assert _table_count(store, "simulation_recovery_events") == 1
    assert _table_count(store, "reconciliation_events") == 1

    restarted_store = PortfolioManagerStore(tmp_path, SIMULATION_ACCOUNT_FP)
    projection = load_simulation_status(restarted_store)[0]
    assert projection.status is SimulationStatus.FILLED
    assert projection.recovery_state is SimulationRecoveryState.RECOVERED
    assert not projection.recovery_required
    duplicate = _recover(request, restarted_store, late)
    assert duplicate.status is SimulationStatus.FILLED
    assert _table_count(restarted_store, "simulation_recovery_events") == 1
    assert _table_count(restarted_store, "reconciliation_events") == 1

    repeated = simulate_leg(
        request,
        restarted_store,
        lambda _instruction: calls.append("resend"),
        stop_gate=SimulationStopGate(),
    )
    assert repeated.status is SimulationStatus.FILLED
    assert not repeated.fake_call_made
    assert calls == ["called"]

    same_snapshot, _same_store = _request(tmp_path, target_quantity="3")
    with pytest.raises(PortfolioManagerStoreConflict, match="newer observation"):
        simulate_leg(
            same_snapshot,
            restarted_store,
            lambda instruction: calls.append(instruction),
            stop_gate=SimulationStopGate(),
        )
    next_at = NOW + timedelta(minutes=2)
    fresh, _fresh_store = _request(
        tmp_path,
        current_quantity="2",
        target_quantity="3",
        observed_at=next_at,
        as_of=next_at,
        cash="9800",
    )
    new_leg = simulate_leg(
        fresh,
        restarted_store,
        lambda instruction: _response(
            SimulatedDisposition.FILLED,
            response_at=next_at + timedelta(seconds=1),
            response_id=3,
        ),
        stop_gate=SimulationStopGate(),
    )
    assert new_leg.status is SimulationStatus.FILLED
    assert calls == ["called"]


def test_unknown_and_partial_late_facts_hold_until_terminal_recovery(tmp_path):
    request, store = _request(tmp_path)
    initial = _response(SimulatedDisposition.UNKNOWN, quantity=None)
    simulate_leg(
        request, store, lambda _instruction: initial, stop_gate=SimulationStopGate()
    )
    original = store.load_simulated_intents()[0]
    unknown = _recover(
        request,
        store,
        _response(
            SimulatedDisposition.PARTIAL,
            quantity="0.5",
            response_at=NOW + timedelta(seconds=2),
            response_id=2,
        ),
    )
    assert unknown.status is SimulationStatus.UNKNOWN
    assert unknown.recovery_required
    assert unknown.recovery_state is SimulationRecoveryState.REQUIRED

    regressive = _recover(
        request,
        store,
        _response(
            SimulatedDisposition.PARTIAL,
            quantity="0.4",
            response_at=NOW + timedelta(seconds=3),
            response_id=3,
        ),
    )
    assert regressive.status is SimulationStatus.UNKNOWN
    assert regressive.recovery_required
    assert regressive.recovery_state is SimulationRecoveryState.BLOCKED

    terminal = _recover(
        request,
        store,
        _response(
            SimulatedDisposition.FILLED,
            response_at=NOW + timedelta(seconds=4),
            response_id=4,
        ),
    )
    assert terminal.status is SimulationStatus.FILLED
    assert terminal.recovery_state is SimulationRecoveryState.RECOVERED
    assert not terminal.recovery_required
    restarted = PortfolioManagerStore(tmp_path, SIMULATION_ACCOUNT_FP)
    projection = load_simulation_status(restarted)[0]
    assert projection.cumulative_filled_quantity == Decimal("1")
    assert projection.recovery_state is SimulationRecoveryState.RECOVERED
    retained = restarted.load_simulated_intents()[0]
    assert retained.status == original.status == "UNKNOWN"
    assert retained.response_json == original.response_json
    assert retained.response_digest == original.response_digest


def test_recovery_rejects_wrong_request_and_quarantines_reused_fact_identity(tmp_path):
    request, store = _request(tmp_path)
    simulate_leg(
        request,
        store,
        lambda _instruction: _response(SimulatedDisposition.UNKNOWN, quantity=None),
        stop_gate=SimulationStopGate(),
    )
    stored = store.load_simulated_intents()[0]
    wrong = SimulationRecoveryFact(
        account_fingerprint=stored.account_fingerprint,
        intent_id=stored.intent_id,
        leg_id=stored.leg_id,
        request_digest="f" * 64,
        response=_response(
            SimulatedDisposition.FILLED,
            response_at=NOW + timedelta(seconds=2),
            response_id=2,
        ),
        as_of=NOW + timedelta(seconds=2),
    )
    with pytest.raises(ValueError, match="request digest"):
        recover_simulated_intent(store, wrong)
    assert _table_count(store, "simulation_recovery_events") == 0

    accepted = _recover(
        request,
        store,
        _response(
            SimulatedDisposition.FILLED,
            response_at=NOW + timedelta(seconds=2),
            response_id=2,
        ),
    )
    assert accepted.status is SimulationStatus.FILLED
    conflicting = _recover(
        request,
        store,
        _response(
            SimulatedDisposition.CANCELLED,
            quantity="0.5",
            response_at=NOW + timedelta(seconds=1),
            response_id=2,
        ),
    )
    assert conflicting.status is SimulationStatus.FILLED
    assert conflicting.recovery_state is SimulationRecoveryState.BLOCKED
    assert conflicting.recovery_required
    restarted = PortfolioManagerStore(tmp_path, SIMULATION_ACCOUNT_FP)
    projection = load_simulation_status(restarted)[0]
    assert projection.status is SimulationStatus.FILLED
    assert projection.recovery_state is SimulationRecoveryState.BLOCKED
    assert projection.account_changed_at == NOW + timedelta(seconds=2)
    assert projection.cumulative_filled_quantity == Decimal("1")
    assert projection.terminal
    calls = []
    repeated = simulate_leg(
        request,
        restarted,
        lambda instruction: calls.append(instruction),
        stop_gate=SimulationStopGate(),
    )
    assert not repeated.fake_call_made
    assert repeated.recovery_required
    assert calls == []


def test_recovery_rolls_back_with_reconciliation_on_interruption(tmp_path, monkeypatch):
    request, store = _request(tmp_path)
    simulate_leg(
        request,
        store,
        lambda _instruction: _response(SimulatedDisposition.UNKNOWN, quantity=None),
        stop_gate=SimulationStopGate(),
    )
    original = store.load_simulated_intents()[0]
    before_reconciliation = _table_count(store, "reconciliation_events")

    def fail_appender(_connection, _count):
        def fail(_event):
            raise RuntimeError("interrupted before recovery journal append")

        return fail

    monkeypatch.setattr(store_module, "_simulation_recovery_appender", fail_appender)
    late = _response(
        SimulatedDisposition.FILLED,
        response_at=NOW + timedelta(seconds=2),
        response_id=2,
    )
    with pytest.raises(RuntimeError, match="interrupted"):
        _recover(request, store, late)

    after = store.load_simulated_intents()[0]
    assert after.response_json == original.response_json
    assert after.response_digest == original.response_digest
    assert _table_count(store, "reconciliation_events") == before_reconciliation
    assert _table_count(store, "simulation_recovery_events") == 0
    projection = load_simulation_status(store)[0]
    assert projection.status is SimulationStatus.UNKNOWN
    assert projection.recovery_required


def test_recovery_wins_inflight_order_and_conflict_does_not_regress_or_unlock(
    tmp_path,
):
    request, store = _request(tmp_path)
    entered = Event()
    release = Event()
    calls = []
    results = []

    def delayed_fake(_instruction):
        calls.append("called")
        entered.set()
        assert release.wait(timeout=2)
        return _response(
            SimulatedDisposition.UNKNOWN,
            quantity=None,
            response_at=NOW + timedelta(seconds=3),
            response_id=1,
        )

    worker = Thread(
        target=lambda: results.append(
            simulate_leg(request, store, delayed_fake, stop_gate=SimulationStopGate())
        )
    )
    worker.start()
    assert entered.wait(timeout=2)
    reserved = store.load_simulated_intents()[0]
    assert reserved.status == "PENDING"

    recovered = _recover(
        request,
        store,
        _response(
            SimulatedDisposition.FILLED,
            response_at=NOW + timedelta(seconds=2),
            response_id=2,
        ),
    )
    assert recovered.status is SimulationStatus.FILLED
    release.set()
    worker.join(timeout=2)
    assert not worker.is_alive()
    assert len(results) == 1

    final = results[0]
    assert final.status is SimulationStatus.FILLED
    assert final.recovery_state is SimulationRecoveryState.BLOCKED
    assert final.recovery_required
    assert final.terminal
    row = store.load_simulated_intents()[0]
    assert row.status == "PENDING"
    assert row.response_json is None
    projection = load_simulation_status(store)[0]
    assert projection.status is SimulationStatus.FILLED
    assert projection.recovery_state is SimulationRecoveryState.BLOCKED
    assert projection.recovery_required

    retry = simulate_leg(
        request,
        store,
        lambda instruction: calls.append(instruction),
        stop_gate=SimulationStopGate(),
    )
    assert retry.status is SimulationStatus.FILLED
    assert retry.recovery_required
    assert not retry.fake_call_made
    assert calls == ["called"]


def test_stop_closes_admission_and_previously_admitted_fake_call_settles(tmp_path):
    request, store = _request(tmp_path)
    gate = SimulationStopGate()
    entered = Event()
    release = Event()
    result_holder = []

    def delayed_fake(_instruction):
        entered.set()
        assert release.wait(timeout=2)
        return _response(SimulatedDisposition.FILLED)

    worker = Thread(
        target=lambda: result_holder.append(
            simulate_leg(request, store, delayed_fake, stop_gate=gate)
        )
    )
    worker.start()
    assert entered.wait(timeout=2)
    gate.stop()
    later_request, _later_store = _request(tmp_path, target_quantity="3")
    later = simulate_leg(
        later_request,
        store,
        lambda _instruction: pytest.fail("Stop must close call admission"),
        stop_gate=gate,
    )
    release.set()
    worker.join(timeout=2)

    assert not worker.is_alive()
    assert gate.wait_until_idle(timeout=0)
    assert later.status is SimulationStatus.STOPPED
    assert result_holder[0].status is SimulationStatus.FILLED


def test_stop_race_after_reservation_leaves_consumed_pending_without_fake_call(
    tmp_path,
):
    request, store = _request(tmp_path)

    class StopBeforeAdmission(SimulationStopGate):
        def admit(self) -> bool:
            self.stop()
            return super().admit()

    calls = []
    result = simulate_leg(
        request,
        store,
        lambda instruction: calls.append(instruction),
        stop_gate=StopBeforeAdmission(),
    )

    assert result.status is SimulationStatus.PENDING
    assert result.reason == "STOPPED_AFTER_RESERVATION"
    assert result.recovery_state is SimulationRecoveryState.REQUIRED
    assert store.load_simulated_intents()[0].status == "PENDING"
    assert calls == []


def test_same_intent_across_store_instances_admits_one_fake_call(tmp_path):
    request, first_store = _request(tmp_path)
    second_store = PortfolioManagerStore(tmp_path, SIMULATION_ACCOUNT_FP)
    entered = Event()
    release = Event()
    calls = []
    first_result = []

    def delayed_fake(_instruction):
        calls.append("first")
        entered.set()
        assert release.wait(timeout=2)
        return _response(SimulatedDisposition.FILLED)

    worker = Thread(
        target=lambda: first_result.append(
            simulate_leg(
                request,
                first_store,
                delayed_fake,
                stop_gate=SimulationStopGate(),
            )
        )
    )
    worker.start()
    assert entered.wait(timeout=2)
    replay = simulate_leg(
        request,
        second_store,
        lambda _instruction: calls.append("duplicate"),
        stop_gate=SimulationStopGate(),
    )
    release.set()
    worker.join(timeout=2)

    assert not worker.is_alive()
    assert first_result[0].status is SimulationStatus.FILLED
    assert replay.status is SimulationStatus.PENDING
    assert not replay.fake_call_made
    assert calls == ["first"]


def test_mixed_rebalance_admits_first_sell_and_requires_fresh_replan_for_buy(
    tmp_path,
):
    request, store = _request(tmp_path)
    research = make_research(
        request.observation,
        opportunity_quotes=(("QQQ", "100"),),
        observed_at=NOW,
    )
    common = {
        "portfolio_snapshot_id": request.observation.snapshot_id,
        "account_fingerprint": SIMULATION_ACCOUNT_FP,
        "research_input_id": research.research_input_id,
        "strategy_id": "SYNTHETIC_TEST_EXECUTION",
        "strategy_version": "v1",
        "decision_at": NOW,
        "investment_horizon": InvestmentHorizon("TEST_90D", 90),
        "rationale": "Exact mixed rebalance fixture.",
        "evidence_available": True,
    }
    batch = DecisionBatch(
        portfolio_snapshot_id=request.observation.snapshot_id,
        account_fingerprint=SIMULATION_ACCOUNT_FP,
        research_input_id=research.research_input_id,
        strategy_id="SYNTHETIC_TEST_EXECUTION",
        strategy_version="v1",
        decision_at=NOW,
        recommendations=(
            Recommendation(
                symbol=Symbol("SPY"),
                action=Action.REBALANCE,
                target_quantity=Decimal("0"),
                **common,
            ),
            Recommendation(
                symbol=Symbol("QQQ"),
                action=Action.REBALANCE,
                target_quantity=Decimal("2"),
                **common,
            ),
        ),
        unavailable=(),
    )
    risks = evaluate_recommendations(
        request.observation,
        research,
        batch,
        request.risk_policy,
        decision_at=NOW,
    )
    plan = plan_preview(request.observation, batch, risks)
    assert tuple(item.side for item in plan.legs) == (
        PreviewSide.SELL,
        PreviewSide.BUY,
    )
    adoption = adopt_observation(
        request.observation,
        request.account_binding,
        as_of=NOW,
        policy=BrokeragePolicy(
            maximum_observation_age=request.risk_policy.maximum_observation_age
        ),
    )
    proposal = bind_order_plan(
        adoption,
        batch,
        plan,
        as_of=NOW,
        maximum_observation_age=request.risk_policy.maximum_observation_age,
    )
    approval = approve_preview(
        proposal,
        intent_id=proposal.intent_id,
        approved_at=NOW,
    )
    sell_request = replace(
        request,
        research=research,
        decision_batch=batch,
        plan=plan,
        proposal=proposal,
        approval=approval,
        leg_id=plan.legs[0].leg_id,
    )
    response = _response(
        SimulatedDisposition.FILLED,
        quantity=canonical_decimal(plan.legs[0].quantity),
        response_id=30,
    )
    admitted = simulate_leg(
        sell_request,
        store,
        lambda instruction: (
            response
            if instruction.side is PreviewSide.SELL
            else pytest.fail("first approved leg must be the SELL")
        ),
        stop_gate=SimulationStopGate(),
    )
    assert admitted.status is SimulationStatus.FILLED

    later_buy_request = replace(sell_request, leg_id=plan.legs[1].leg_id)
    calls = []
    with pytest.raises(ValueError, match="first planned leg"):
        simulate_leg(
            later_buy_request,
            store,
            lambda instruction: calls.append(instruction),
            stop_gate=SimulationStopGate(),
        )
    assert calls == []

    fresh_at = NOW + timedelta(minutes=2)
    fresh_buy_request, _fresh_store = _request(
        tmp_path,
        current_quantity="1",
        target_quantity="2",
        observed_at=fresh_at,
        as_of=fresh_at,
        cash="10000",
        symbol="QQQ",
    )
    fresh = simulate_leg(
        fresh_buy_request,
        store,
        lambda instruction: _response(
            SimulatedDisposition.FILLED,
            quantity=canonical_decimal(instruction.quantity),
            response_at=fresh_at + timedelta(seconds=1),
            response_id=31,
        ),
        stop_gate=SimulationStopGate(),
    )
    assert fresh.status is SimulationStatus.FILLED


def test_d_composed_synthetic_strategy_and_plan_bind_into_e_fake_boundary(tmp_path):
    new_york = ZoneInfo("America/New_York")
    session = date(2025, 1, 2)
    bar_at = datetime.combine(session, time.min, new_york).astimezone(UTC)
    decision_at = datetime.combine(session, time(16, 0), new_york).astimezone(UTC)

    def panel(basis: HistoricalPriceBasis) -> MarketInputPanel:
        series = []
        for offset, symbol in enumerate(UNIVERSE):
            price = Decimal(100 + offset)
            bar = Bar(
                Symbol(symbol),
                bar_at,
                price,
                price + Decimal(1),
                price - Decimal(1),
                price,
                1000 + offset,
            )
            series.append(MarketInputSeries(Symbol(symbol), (bar,)))
        return MarketInputPanel(basis, tuple(series))

    binding = bind_synthetic_session_shape(
        panel(HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL),
        panel(HistoricalPriceBasis.EXECUTION_RAW),
    )
    observation = make_observation(
        (make_position(UNIVERSE[0], quantity="1", price="100", price_at=decision_at),),
        cash="10000",
        observed_at=decision_at,
        account_fingerprint=SIMULATION_ACCOUNT_FP,
        observed_account_fingerprint=SIMULATION_ACCOUNT_FP,
    )
    composition = DecisionCompositionPipeline(
        binding,
        (
            InjectedDirective(
                Symbol(UNIVERSE[0]),
                InjectedDirectiveAction.BUY,
                "D-composed synthetic fixture directive.",
                Decimal("2"),
            ),
        ),
    ).compose(observation, decision_at=decision_at)
    adoption = adopt_observation(
        observation,
        AccountBinding(SIMULATION_ACCOUNT_FP),
        as_of=decision_at,
    )
    proposal = bind_order_plan(
        adoption,
        composition.decision_batch,
        composition.order_plan,
        as_of=decision_at,
    )
    approval = approve_preview(
        proposal,
        intent_id=proposal.intent_id,
        approved_at=decision_at,
    )
    request = SimulatedExecutionRequest(
        mode=SimulationMode.SIMULATION_DISARMED,
        account_binding=AccountBinding(SIMULATION_ACCOUNT_FP),
        observation=observation,
        research=composition.research,
        decision_batch=composition.decision_batch,
        risk_policy=RiskPolicy(),
        plan=composition.order_plan,
        proposal=proposal,
        approval=approval,
        leg_id=composition.order_plan.legs[0].leg_id,
        as_of=decision_at,
    )
    store = PortfolioManagerStore(tmp_path, SIMULATION_ACCOUNT_FP)
    observed_instructions = []

    result = simulate_leg(
        request,
        store,
        lambda instruction: (
            observed_instructions.append(instruction)
            or _response(
                SimulatedDisposition.FILLED,
                quantity=canonical_decimal(instruction.quantity),
                response_at=decision_at + timedelta(seconds=1),
            )
        ),
        stop_gate=SimulationStopGate(),
    )

    assert (
        composition.decision_batch.strategy_id
        == "INJECTED_SYNTHETIC_FIXTURE_DIRECTIVES"
    )
    assert composition.research.provider_id == "SESSION_SHAPED_SYNTHETIC_FIXTURE"
    assert result.status is SimulationStatus.FILLED
    assert observed_instructions[0].quantity == composition.order_plan.legs[0].quantity
