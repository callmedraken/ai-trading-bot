"""Fake-only one-leg Portfolio Manager execution lifecycle.

This module never contacts a provider or broker. It validates the exact PM
observation, research, decision, risk, plan, proposal and approval, commits a
consumed simulation reservation, and only then calls an injected fake.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from threading import Condition, Lock
from uuid import UUID, uuid5

from trading_bot.domain import Symbol
from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio_manager.account_reconciliation import (
    DurableFakeReconciliationBook,
)
from trading_bot.portfolio_manager.brokerage import (
    BrokeragePolicy,
    BrokerageProposal,
    BrokerOrderFact,
    FactCertainty,
    ManualApproval,
    ProposalStatus,
    ReconciliationResult,
    ReconciliationStatus,
    adopt_observation,
    approve_preview,
    bind_order_plan,
)
from trading_bot.portfolio_manager.decision import (
    DecisionBatch,
    MarketResearchInput,
)
from trading_bot.portfolio_manager.models import (
    AccountBinding,
    ObservationProvenance,
    OrderCoverage,
    PortfolioObservation,
    canonical_decimal,
)
from trading_bot.portfolio_manager.planning import OrderPlan, PreviewSide, plan_preview
from trading_bot.portfolio_manager.risk import RiskPolicy, evaluate_recommendations
from trading_bot.portfolio_manager.store import (
    PortfolioManagerStore,
    StoredSimulationIntent,
)

_NAMESPACE = UUID("ab374e03-68b1-58e2-a96a-2ec3c983dc35")
_BASELINE_RISK = RiskPolicy()
_ZERO = Decimal("0")
_SYNTHETIC_ACCOUNT_FINGERPRINT = hashlib.sha256(
    b"portfolio-manager/synthetic-demo-account/v1"
).hexdigest()
_ALLOWED_SYNTHETIC_BINDINGS = frozenset(
    {
        ("SYNTHETIC_TEST_EXECUTION", "SYNTHETIC_TEST_RESEARCH", "v1"),
        (
            "INJECTED_SYNTHETIC_FIXTURE_DIRECTIVES",
            "SESSION_SHAPED_SYNTHETIC_FIXTURE",
            "v1",
        ),
    }
)


class SimulationMode(StrEnum):
    SIMULATION_DISARMED = "SIMULATION / DISARMED"


class SimulatedDisposition(StrEnum):
    FILLED = "FILLED"
    PARTIAL = "PARTIAL"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class SimulatedExecutionRequest:
    """One exact synthetic PM leg with its complete upstream binding."""

    mode: SimulationMode
    account_binding: AccountBinding
    observation: PortfolioObservation
    research: MarketResearchInput
    decision_batch: DecisionBatch
    risk_policy: RiskPolicy
    plan: OrderPlan
    proposal: BrokerageProposal
    approval: ManualApproval
    leg_id: UUID
    as_of: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.mode, SimulationMode):
            raise TypeError("mode must be an explicit SimulationMode")
        if not isinstance(self.account_binding, AccountBinding):
            raise TypeError("account_binding must be AccountBinding")
        if not isinstance(self.observation, PortfolioObservation):
            raise TypeError("observation must be PortfolioObservation")
        if not isinstance(self.research, MarketResearchInput):
            raise TypeError("research must be MarketResearchInput")
        if not isinstance(self.decision_batch, DecisionBatch):
            raise TypeError("decision_batch must be DecisionBatch")
        if not isinstance(self.risk_policy, RiskPolicy):
            raise TypeError("risk_policy must be RiskPolicy")
        if not isinstance(self.plan, OrderPlan):
            raise TypeError("plan must be OrderPlan")
        if not isinstance(self.proposal, BrokerageProposal):
            raise TypeError("proposal must be BrokerageProposal")
        if not isinstance(self.approval, ManualApproval):
            raise TypeError("approval must be ManualApproval")
        if not isinstance(self.leg_id, UUID):
            raise TypeError("leg_id must be UUID")
        object.__setattr__(self, "as_of", normalize_utc(self.as_of, "as_of"))


@dataclass(frozen=True, slots=True)
class SimulatedOrderInstruction:
    """Minimum exact facts exposed to the in-memory fake response function."""

    mode: SimulationMode
    intent_id: UUID
    proposal_id: UUID
    leg_id: UUID
    preview_digest: str
    account_fingerprint: str
    symbol: Symbol
    side: PreviewSide
    quantity: Decimal
    reference_price: Decimal


@dataclass(frozen=True, slots=True)
class SimulatedOrderResponse:
    """Typed synthetic response; it is not a provider response model."""

    response_id: UUID
    disposition: SimulatedDisposition
    observed_at: datetime
    filled_quantity: Decimal | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.response_id, UUID):
            raise TypeError("response_id must be UUID")
        if not isinstance(self.disposition, SimulatedDisposition):
            raise TypeError("disposition must be SimulatedDisposition")
        object.__setattr__(
            self, "observed_at", normalize_utc(self.observed_at, "observed_at")
        )
        if self.filled_quantity is not None and (
            not isinstance(self.filled_quantity, Decimal)
            or not self.filled_quantity.is_finite()
            or self.filled_quantity < _ZERO
        ):
            raise ValueError("filled_quantity must be a nonnegative finite Decimal")


class SimulationStatus(StrEnum):
    PENDING = "PENDING"
    FILLED = "FILLED"
    PARTIAL = "PARTIAL"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    UNKNOWN = "UNKNOWN"
    STOPPED = "STOPPED"


@dataclass(frozen=True, slots=True)
class SimulatedExecutionResult:
    intent_id: UUID
    leg_id: UUID
    status: SimulationStatus
    reservation_created: bool
    fake_call_made: bool
    recovery_required: bool
    reason: str | None = None
    reconciliation_status: ReconciliationStatus | None = None


@dataclass(frozen=True, slots=True)
class SimulationStatusProjection:
    """Read-only, sanitized journal view for synthetic demo diagnostics."""

    intent_id: UUID
    leg_id: UUID
    plan_id: UUID
    mode: SimulationMode
    status: SimulationStatus
    symbol: Symbol
    side: PreviewSide
    requested_quantity: Decimal
    response_at: datetime | None
    reconciliation_status: ReconciliationStatus | None
    recovery_required: bool


class SimulatedResponseLost(RuntimeError):
    """The fake call returned no retainable response; its reservation is consumed."""


class SimulationStopGate:
    """Linearized no-new-call-after-stop admission for one simulator lifetime."""

    def __init__(self) -> None:
        self._condition = Condition(Lock())
        self._stopped = False
        self._active_calls = 0

    @property
    def stopped(self) -> bool:
        with self._condition:
            return self._stopped

    @property
    def active_calls(self) -> int:
        with self._condition:
            return self._active_calls

    def stop(self) -> None:
        with self._condition:
            self._stopped = True
            self._condition.notify_all()

    def admit(self) -> bool:
        """Atomically admit one call, or reject it after Stop."""
        with self._condition:
            if self._stopped:
                return False
            self._active_calls += 1
            return True

    def release(self) -> None:
        with self._condition:
            if self._active_calls <= 0:
                raise RuntimeError("simulation stop-gate release is unbalanced")
            self._active_calls -= 1
            self._condition.notify_all()

    def wait_until_idle(self, timeout: float | None = None) -> bool:
        """Wait for calls admitted before Stop to settle or leave PENDING state."""
        with self._condition:
            return self._condition.wait_for(
                lambda: self._active_calls == 0, timeout=timeout
            )


FakeResponseFunction = Callable[[SimulatedOrderInstruction], SimulatedOrderResponse]


def simulate_leg(
    request: SimulatedExecutionRequest,
    store: PortfolioManagerStore,
    fake_response: FakeResponseFunction,
    *,
    stop_gate: SimulationStopGate,
) -> SimulatedExecutionResult:
    """Run exactly one admitted preview leg through the local fake boundary.

    The account-scoped PENDING reservation commits before ``fake_response`` is
    called. An exception, malformed response or Stop race leaves that identity
    consumed; an exact duplicate never invokes the fake again.
    """
    if not isinstance(request, SimulatedExecutionRequest):
        raise TypeError("request must be SimulatedExecutionRequest")
    if not isinstance(store, PortfolioManagerStore):
        raise TypeError("store must be PortfolioManagerStore")
    if not callable(fake_response):
        raise TypeError("fake_response must be callable")
    if not isinstance(stop_gate, SimulationStopGate):
        raise TypeError("stop_gate must be SimulationStopGate")

    leg, risk_results = _validate_request(request, store)
    if stop_gate.stopped:
        return SimulatedExecutionResult(
            request.proposal.intent_id,
            leg.leg_id,
            SimulationStatus.STOPPED,
            False,
            False,
            False,
            "STOPPED_BEFORE_RESERVATION",
        )

    request_record = _request_record(request, leg, risk_results)
    request_json = _canonical_json(request_record)
    request_digest = hashlib.sha256(request_json.encode("ascii")).hexdigest()
    reserved, created = store.reserve_simulated_intent(
        intent_id=request.proposal.intent_id,
        leg_id=leg.leg_id,
        account_fingerprint=request.account_binding.fingerprint,
        request_digest=request_digest,
        request=request_record,
        side=leg.side.value,
        plan_id=request.plan.plan_id,
        observation_snapshot_id=request.observation.snapshot_id,
        observation_observed_at=request.observation.observed_at,
        reserved_at=request.as_of,
    )
    if not created:
        return _result_from_stored(reserved, reservation_created=False)
    if not stop_gate.admit():
        return SimulatedExecutionResult(
            request.proposal.intent_id,
            leg.leg_id,
            SimulationStatus.PENDING,
            True,
            False,
            True,
            "STOPPED_AFTER_RESERVATION",
        )

    try:
        instruction = SimulatedOrderInstruction(
            mode=request.mode,
            intent_id=request.proposal.intent_id,
            proposal_id=request.proposal.proposal_id,
            leg_id=leg.leg_id,
            preview_digest=request.proposal.preview_digest,
            account_fingerprint=request.account_binding.fingerprint,
            symbol=leg.symbol,
            side=leg.side,
            quantity=leg.quantity,
            reference_price=leg.reference_price,
        )
        try:
            response = fake_response(instruction)
        except Exception:
            return SimulatedExecutionResult(
                request.proposal.intent_id,
                leg.leg_id,
                SimulationStatus.PENDING,
                True,
                True,
                True,
                "FAKE_RESPONSE_NOT_RETAINED",
            )
        if not isinstance(response, SimulatedOrderResponse):
            return SimulatedExecutionResult(
                request.proposal.intent_id,
                leg.leg_id,
                SimulationStatus.PENDING,
                True,
                True,
                True,
                "FAKE_RESPONSE_INVALID",
            )
        try:
            _validate_response(response, leg, request.as_of)
        except (TypeError, ValueError):
            return SimulatedExecutionResult(
                request.proposal.intent_id,
                leg.leg_id,
                SimulationStatus.PENDING,
                True,
                True,
                True,
                "FAKE_RESPONSE_INVALID",
            )
        fact = _fact_for_response(request, leg, response)
        response_record = {
            "schema": "pm-simulated-response/v1",
            "disposition": response.disposition.value,
            "response_id": str(response.response_id),
            "response_at": response.observed_at.isoformat(),
            "fact_id": None if fact is None else str(fact.fact_id),
        }
        response_digest = hashlib.sha256(
            _canonical_json(response_record).encode("ascii")
        ).hexdigest()
        recovery_required = response.disposition in {
            SimulatedDisposition.PARTIAL,
            SimulatedDisposition.UNKNOWN,
        } or (
            response.disposition is SimulatedDisposition.CANCELLED
            and response.filled_quantity not in (None, _ZERO)
        )

        reconciliation_holder: list[ReconciliationResult] = []
        if fact is not None:
            book = DurableFakeReconciliationBook(store)

            def apply_reconciliation(events, append):
                results, _replays = book.apply_many_in_transaction(
                    request.proposal,
                    (fact,),
                    as_of=response.observed_at,
                    maximum_age=request.risk_policy.maximum_observation_age,
                    recovery=False,
                    events=events,
                    append=append,
                )
                result = results[-1]
                reconciliation_holder.append(result)
                return {
                    "status": result.status.value,
                    "fact_ids": [str(item) for item in result.fact_ids],
                    "recovery_required": result.recovery_required,
                }

            apply_callback = apply_reconciliation
        else:
            apply_callback = None

        finalized, _inserted = store.finalize_simulated_intent_with_reconciliation(
            intent_id=request.proposal.intent_id,
            leg_id=leg.leg_id,
            request_digest=request_digest,
            status=response.disposition.value,
            response_digest=response_digest,
            response=response_record,
            response_at=response.observed_at,
            recovery_required=recovery_required,
            account_changed=(
                fact is not None
                and fact.certainty is not FactCertainty.UNKNOWN
                and fact.filled_quantity > _ZERO
            ),
            apply_reconciliation=apply_callback,
        )
        reconciliation_status = (
            None if not reconciliation_holder else reconciliation_holder[-1].status
        )
        return SimulatedExecutionResult(
            finalized.intent_id,
            finalized.leg_id,
            SimulationStatus(finalized.status),
            True,
            True,
            finalized.recovery_required,
            None,
            reconciliation_status,
        )
    finally:
        stop_gate.release()


def load_simulation_status(
    store: PortfolioManagerStore,
) -> tuple[SimulationStatusProjection, ...]:
    """Return synthetic-only status facts without dispatch or state migration."""
    if not isinstance(store, PortfolioManagerStore):
        raise TypeError("store must be PortfolioManagerStore")
    projections = []
    for stored in store.load_simulated_intents():
        request = json.loads(stored.request_json)
        response_record = (
            {} if stored.response_json is None else json.loads(stored.response_json)
        )
        reconciliation = response_record.get("reconciliation")
        reconciliation_status = None
        if isinstance(reconciliation, dict):
            raw_status = reconciliation.get("status")
            if raw_status is not None:
                reconciliation_status = ReconciliationStatus(str(raw_status))
        projections.append(
            SimulationStatusProjection(
                intent_id=stored.intent_id,
                leg_id=stored.leg_id,
                plan_id=UUID(str(request["plan_id"])),
                mode=SimulationMode(str(request["mode"])),
                status=SimulationStatus(stored.status),
                symbol=Symbol(str(request["symbol"])),
                side=PreviewSide(str(request["side"])),
                requested_quantity=Decimal(str(request["quantity"])),
                response_at=(
                    None
                    if stored.response_at is None
                    else stored.response_at.astimezone(UTC)
                ),
                reconciliation_status=reconciliation_status,
                recovery_required=stored.recovery_required,
            )
        )
    return tuple(projections)


def _validate_request(
    request: SimulatedExecutionRequest,
    store: PortfolioManagerStore,
):
    observation = request.observation
    binding = request.account_binding
    research = request.research
    batch = request.decision_batch
    plan = request.plan
    proposal = request.proposal
    approval = request.approval
    policy = request.risk_policy

    if request.mode is not SimulationMode.SIMULATION_DISARMED:
        raise ValueError("simulation mode is not the explicit disarmed mode")
    if binding.fingerprint != _SYNTHETIC_ACCOUNT_FINGERPRINT:
        raise ValueError("simulation requires the fixed synthetic account binding")
    if observation.provenance is not ObservationProvenance.SYNTHETIC:
        raise ValueError("fake execution requires a synthetic observation")
    if store.account_fingerprint != binding.fingerprint:
        raise ValueError("simulation store account does not match explicit binding")
    if (
        observation.account_fingerprint != binding.fingerprint
        or observation.observed_account_fingerprint != binding.fingerprint
        or not observation.coverage.account_bound
        or not observation.coverage.portfolio_complete
        or not observation.coverage.positions_complete
        or not observation.coverage.quotes_complete
        or not observation.coverage.pagination_complete
        or observation.coverage.order_scope is not OrderCoverage.SYNTHETIC_COMPLETE
        or observation.conditions
        or observation.orders
    ):
        raise ValueError(
            "simulation observation is not complete and exactly account-bound"
        )
    if (
        (batch.strategy_id, research.provider_id, batch.strategy_version)
        not in _ALLOWED_SYNTHETIC_BINDINGS
        or research.portfolio_snapshot_id != observation.snapshot_id
        or batch.portfolio_snapshot_id != observation.snapshot_id
        or batch.account_fingerprint != binding.fingerprint
        or batch.research_input_id != research.research_input_id
        or batch.strategy_version.strip() == ""
        or batch.decision_at > request.as_of
        or approval.approved_at > request.as_of
        or approval.approved_at < batch.decision_at
    ):
        raise ValueError("simulation strategy or decision binding is incomplete")
    if request.as_of < observation.observed_at:
        raise ValueError("simulation observation is from the future")
    if request.as_of - observation.observed_at > policy.maximum_observation_age:
        raise ValueError("simulation observation is stale")
    if request.as_of < research.observed_at:
        raise ValueError("simulation research is from the future")
    if request.as_of - research.observed_at > policy.maximum_observation_age:
        raise ValueError("simulation research is stale")
    if any(
        request.as_of < position.price_observed_at
        or request.as_of - position.price_observed_at > policy.maximum_quote_age
        for position in observation.positions
        if position.price_observed_at is not None
    ):
        raise ValueError("simulation position quote is stale")
    if any(
        request.as_of < quote.observed_at
        or request.as_of - quote.observed_at > policy.maximum_quote_age
        for quote in research.quotes
    ):
        raise ValueError("simulation research quote is stale")
    if not _policy_is_no_looser(policy):
        raise ValueError("simulation risk policy is looser than current PM defaults")

    risks = evaluate_recommendations(
        observation,
        research,
        batch,
        policy,
        decision_at=batch.decision_at,
    )
    expected_plan = plan_preview(observation, batch, risks)
    if expected_plan != plan:
        raise ValueError("simulation plan does not match recomputed risk")
    if not plan.legs or plan.sell_proceeds_assumed_available != _ZERO:
        raise ValueError("simulation requires an exact leg and zero assumed proceeds")
    leg = plan.legs[0]
    if leg.leg_id != request.leg_id:
        raise ValueError("simulation may admit only the first planned leg")
    if leg.side is PreviewSide.BUY and (
        leg.depends_on or any(item.side is PreviewSide.SELL for item in plan.legs)
    ):
        raise ValueError("buy after sell requires a fresh cash observation and replan")

    adoption = adopt_observation(
        observation,
        binding,
        as_of=request.as_of,
        policy=BrokeragePolicy(maximum_observation_age=policy.maximum_observation_age),
    )
    expected_proposal = bind_order_plan(
        adoption,
        batch,
        expected_plan,
        as_of=request.as_of,
        maximum_observation_age=policy.maximum_observation_age,
    )
    if (
        proposal != expected_proposal
        or proposal.status is not ProposalStatus.READY
        or proposal.account_fingerprint != binding.fingerprint
        or proposal.snapshot_id != observation.snapshot_id
        or proposal.order_plan_id != plan.plan_id
        or proposal.decision_batch_id != batch.decision_batch_id
        or not proposal.preview_only
        or proposal.dispatch_authorized
    ):
        raise ValueError("simulation proposal does not match the exact PM preview")
    expected_approval = approve_preview(
        proposal,
        intent_id=proposal.intent_id,
        approved_at=approval.approved_at,
    )
    if approval != expected_approval or approval.dispatch_authorized:
        raise ValueError("simulation approval does not match the exact preview")
    return leg, risks


def _policy_is_no_looser(policy: RiskPolicy) -> bool:
    return (
        policy.maximum_observation_age <= _BASELINE_RISK.maximum_observation_age
        and policy.maximum_quote_age <= _BASELINE_RISK.maximum_quote_age
        and policy.maximum_position_weight <= _BASELINE_RISK.maximum_position_weight
        and policy.maximum_total_exposure_weight
        <= _BASELINE_RISK.maximum_total_exposure_weight
        and policy.minimum_cash_reserve_weight
        >= _BASELINE_RISK.minimum_cash_reserve_weight
        and policy.estimated_commission >= _BASELINE_RISK.estimated_commission
        and policy.slippage_bps >= _BASELINE_RISK.slippage_bps
    )


def _validate_response(
    response: SimulatedOrderResponse,
    leg,
    reserved_at: datetime,
) -> None:
    if response.observed_at < reserved_at:
        raise ValueError("simulated response predates its reservation")
    quantity = response.filled_quantity
    requested = leg.quantity
    if response.disposition is SimulatedDisposition.FILLED:
        if quantity != requested:
            raise ValueError("filled response must match the exact preview quantity")
    elif response.disposition is SimulatedDisposition.PARTIAL:
        if quantity is None or not _ZERO < quantity < requested:
            raise ValueError("partial response requires a known partial fill")
    elif response.disposition is SimulatedDisposition.REJECTED:
        if quantity != _ZERO:
            raise ValueError("rejected response cannot report a fill")
    elif response.disposition is SimulatedDisposition.CANCELLED:
        if quantity is None or not _ZERO <= quantity < requested:
            raise ValueError("cancelled response requires a known terminal quantity")
    elif response.disposition is SimulatedDisposition.UNKNOWN:
        if quantity is not None:
            raise ValueError("unknown response cannot claim a fill quantity")


def _fact_for_response(
    request: SimulatedExecutionRequest,
    leg,
    response: SimulatedOrderResponse,
) -> BrokerOrderFact | None:
    if (
        response.disposition
        in {
            SimulatedDisposition.REJECTED,
            SimulatedDisposition.CANCELLED,
        }
        and response.filled_quantity == _ZERO
    ):
        return None
    if response.disposition is SimulatedDisposition.UNKNOWN:
        certainty = FactCertainty.UNKNOWN
        filled = _ZERO
        terminal = False
    elif response.disposition is SimulatedDisposition.FILLED:
        certainty = FactCertainty.CONFIRMED
        filled = leg.quantity
        terminal = True
    else:
        certainty = FactCertainty.PARTIAL
        filled = response.filled_quantity or _ZERO
        terminal = response.disposition is SimulatedDisposition.CANCELLED
    fact_id = uuid5(
        _NAMESPACE,
        f"pm-execution-simulation/v1:{request.proposal.intent_id}:"
        f"{leg.leg_id}:{response.response_id}",
    )
    return BrokerOrderFact(
        fact_id=fact_id,
        provider_order_id=f"sim-order-{request.proposal.intent_id}-{leg.leg_id}",
        intent_id=request.proposal.intent_id,
        account_fingerprint=request.account_binding.fingerprint,
        symbol=leg.symbol,
        side=leg.side,
        requested_quantity=leg.quantity,
        filled_quantity=filled,
        certainty=certainty,
        observed_at=response.observed_at,
        terminal=terminal,
    )


def _request_record(request, leg, risks) -> dict[str, object]:
    risk_material = [
        {
            "recommendation_id": str(item.recommendation_id),
            "symbol": str(item.symbol),
            "disposition": item.disposition.value,
            "codes": [code.value for code in item.codes],
            "price": None if item.price is None else canonical_decimal(item.price),
            "side": item.order_side,
            "quantity": canonical_decimal(item.order_quantity),
            "gross": canonical_decimal(item.estimated_gross_notional),
            "slippage": canonical_decimal(item.estimated_slippage),
            "commission": canonical_decimal(item.estimated_commission),
        }
        for item in risks
    ]
    policy = request.risk_policy
    policy_material = {
        "maximum_observation_age_seconds": str(
            int(policy.maximum_observation_age.total_seconds())
        ),
        "maximum_quote_age_seconds": str(int(policy.maximum_quote_age.total_seconds())),
        "maximum_position_weight": canonical_decimal(policy.maximum_position_weight),
        "maximum_total_exposure_weight": canonical_decimal(
            policy.maximum_total_exposure_weight
        ),
        "minimum_cash_reserve_weight": canonical_decimal(
            policy.minimum_cash_reserve_weight
        ),
        "estimated_commission": canonical_decimal(policy.estimated_commission),
        "slippage_bps": canonical_decimal(policy.slippage_bps),
        "maximum_order_notional": (
            None
            if policy.maximum_order_notional is None
            else canonical_decimal(policy.maximum_order_notional)
        ),
    }
    return {
        "schema": "pm-simulated-execution/v1",
        "mode": request.mode.value,
        "account_fingerprint": request.account_binding.fingerprint,
        "intent_id": str(request.proposal.intent_id),
        "leg_id": str(leg.leg_id),
        "proposal_id": str(request.proposal.proposal_id),
        "preview_digest": request.proposal.preview_digest,
        "plan_id": str(request.plan.plan_id),
        "observation_snapshot_id": str(request.observation.snapshot_id),
        "observation_observed_at": request.observation.observed_at.astimezone(
            UTC
        ).isoformat(),
        "as_of": request.as_of.astimezone(UTC).isoformat(),
        "decision_batch_id": str(request.decision_batch.decision_batch_id),
        "strategy_id": request.decision_batch.strategy_id,
        "strategy_version": request.decision_batch.strategy_version,
        "research_input_id": str(request.research.research_input_id),
        "risk_digest": _sha256_json(risk_material),
        "policy_digest": _sha256_json(policy_material),
        "approval_id": str(request.approval.approval_id),
        "approved_at": request.approval.approved_at.astimezone(UTC).isoformat(),
        "side": leg.side.value,
        "symbol": str(leg.symbol),
        "quantity": canonical_decimal(leg.quantity),
        "reference_price": canonical_decimal(leg.reference_price),
    }


def _result_from_stored(
    stored: StoredSimulationIntent,
    *,
    reservation_created: bool,
) -> SimulatedExecutionResult:
    status = SimulationStatus(stored.status)
    return SimulatedExecutionResult(
        stored.intent_id,
        stored.leg_id,
        status,
        reservation_created,
        False,
        stored.recovery_required,
        "SIMULATED_INTENT_ALREADY_CONSUMED",
        None,
    )


def _canonical_json(value: object) -> str:
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
    except (TypeError, ValueError):
        raise ValueError(
            "simulation record must contain canonical JSON values"
        ) from None


def _sha256_json(value: object) -> str:
    return hashlib.sha256(_canonical_json(value).encode("ascii")).hexdigest()


__all__ = [
    "FakeResponseFunction",
    "SimulationMode",
    "SimulationStatus",
    "SimulationStopGate",
    "SimulatedDisposition",
    "SimulatedExecutionRequest",
    "SimulatedExecutionResult",
    "SimulatedOrderInstruction",
    "SimulatedOrderResponse",
    "SimulatedResponseLost",
    "SimulationStatusProjection",
    "load_simulation_status",
    "simulate_leg",
]
