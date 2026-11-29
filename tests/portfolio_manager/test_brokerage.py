from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from trading_bot.domain import Symbol
from trading_bot.portfolio import AllocationSource, TargetAllocation, TargetPortfolio
from trading_bot.portfolio_manager.brokerage import (
    AdoptionStatus,
    BrokerageBindingError,
    BrokerageDisarmedError,
    BrokerOrderFact,
    DisarmedBrokerageSimulator,
    FactCertainty,
    FakeReconciliationBook,
    ProposalStatus,
    ReconciliationStatus,
    adopt_observation,
    approve_preview,
    bind_order_plan,
    propose_target,
)
from trading_bot.portfolio_manager.decision import (
    Action,
    DecisionBatch,
    InvestmentHorizon,
    Recommendation,
)
from trading_bot.portfolio_manager.models import AccountBinding, OrderCoverage
from trading_bot.portfolio_manager.risk import RiskPolicy, evaluate_recommendations

from .conftest import ACCOUNT_FP, NOW, make_observation, make_position, make_research


def _target(observation):  # type: ignore[no-untyped-def]
    return TargetPortfolio(
        target_id=UUID("11111111-1111-4111-8111-111111111111"),
        as_of=observation.observed_at,
        allocations=(TargetAllocation(Symbol("SPY"), Decimal("0.5")),),
        cash_weight=Decimal("0.5"),
        source=AllocationSource.MANUAL,
    )


def _adoption(observation=None):  # type: ignore[no-untyped-def]
    observation = observation or make_observation(
        (make_position("SPY", "10", price="100"),), cash="500"
    )
    return adopt_observation(
        observation,
        AccountBinding(ACCOUNT_FP),
        as_of=NOW,
    )


def test_target_adoption_is_exact_and_produces_a_disarmed_preview():
    adoption = _adoption()
    assert adoption.status is AdoptionStatus.ACCEPTED
    assert adoption.usable

    proposal = propose_target(adoption, _target(adoption.observation))
    repeated = propose_target(adoption, _target(adoption.observation))
    assert proposal == repeated
    assert proposal.status is ProposalStatus.READY
    assert proposal.preview_only and not proposal.dispatch_authorized
    assert proposal.trades[0].side.value == "SELL"
    assert proposal.trades[0].quantity == Decimal("2.5")

    approval = approve_preview(
        proposal,
        intent_id=proposal.intent_id,
        approved_at=NOW,
    )
    assert approval.preview_digest == proposal.preview_digest
    assert not approval.dispatch_authorized


@pytest.mark.parametrize(
    "observation,as_of,reason",
    [
        (None, NOW + timedelta(minutes=6), "STALE_OBSERVATION"),
        (
            make_observation(
                (make_position("SPY", "10"),),
                account_fingerprint=ACCOUNT_FP,
                observed_account_fingerprint="a" * 64,
            ),
            NOW,
            "ACCOUNT_BINDING_MISMATCH",
        ),
        (
            make_observation(
                (make_position("SPY", "10"),),
                order_scope=OrderCoverage.ROBINHOOD_AGENTIC_BOUNDED,
            ),
            NOW,
            "OBSERVATION_NOT_STRICTLY_VALUED",
        ),
    ],
)
def test_stale_mismatched_or_bounded_observations_never_adopt(
    observation,
    as_of,
    reason,  # type: ignore[no-untyped-def]
):
    adoption = adopt_observation(
        observation or make_observation((make_position("SPY", "10"),), cash="500"),
        AccountBinding(ACCOUNT_FP),
        as_of=as_of,
    )
    assert adoption.status is AdoptionStatus.BLOCKED
    assert reason in adoption.reasons
    assert adoption.state is None


def test_manual_approval_and_fact_intent_must_match_exact_plan():
    observation = make_observation(
        (make_position("SPY", "1", price="100"),), cash="9900"
    )
    adoption = _adoption(observation)
    research = make_research(observation, opportunity_quotes=(("GLD", "100"),))
    recommendation = Recommendation(
        symbol=Symbol("GLD"),
        action=Action.BUY,
        portfolio_snapshot_id=observation.snapshot_id,
        account_fingerprint=ACCOUNT_FP,
        research_input_id=research.research_input_id,
        strategy_id="SYNTHETIC_TEST",
        strategy_version="v1",
        decision_at=NOW,
        investment_horizon=InvestmentHorizon("90D", 90),
        target_quantity=Decimal("1"),
        rationale="Bounded fake recommendation.",
        evidence_available=True,
    )
    batch = DecisionBatch(
        portfolio_snapshot_id=observation.snapshot_id,
        account_fingerprint=ACCOUNT_FP,
        research_input_id=research.research_input_id,
        strategy_id="SYNTHETIC_TEST",
        strategy_version="v1",
        decision_at=NOW,
        recommendations=(recommendation,),
        unavailable=(),
    )
    evaluated = evaluate_recommendations(
        observation, research, batch, policy=RiskPolicy(), decision_at=NOW
    )
    from trading_bot.portfolio_manager.planning import plan_preview

    plan = plan_preview(observation, batch, evaluated)
    proposal = bind_order_plan(adoption, batch, plan)
    assert proposal.status is ProposalStatus.READY
    with pytest.raises(BrokerageBindingError):
        approve_preview(proposal, intent_id=UUID(int=0), approved_at=NOW)

    approval = approve_preview(proposal, intent_id=proposal.intent_id, approved_at=NOW)
    assert approval.intent_id == proposal.intent_id


def test_fake_reconciliation_is_per_leg_idempotent_and_recovery_bound():
    adoption = _adoption()
    proposal = propose_target(adoption, _target(adoption.observation))
    trade = proposal.trades[0]
    partial = BrokerOrderFact(
        fact_id=UUID("22222222-2222-4222-8222-222222222222"),
        provider_order_id="fake-order-1",
        intent_id=proposal.intent_id,
        account_fingerprint=ACCOUNT_FP,
        symbol=trade.symbol,
        side=trade.side,
        requested_quantity=trade.quantity,
        filled_quantity=Decimal("1"),
        certainty=FactCertainty.PARTIAL,
        observed_at=NOW,
    )
    book = FakeReconciliationBook()
    first = book.apply(proposal, partial, as_of=NOW)
    assert first.status is ReconciliationStatus.PARTIAL
    assert first.cumulative_filled_quantity == Decimal("1")
    assert (
        book.apply(proposal, partial, as_of=NOW).status is ReconciliationStatus.REPLAY
    )

    unknown = BrokerOrderFact(
        fact_id=UUID("33333333-3333-4333-8333-333333333333"),
        provider_order_id="fake-order-1",
        intent_id=proposal.intent_id,
        account_fingerprint=ACCOUNT_FP,
        symbol=trade.symbol,
        side=trade.side,
        requested_quantity=trade.quantity,
        filled_quantity=Decimal("1"),
        certainty=FactCertainty.UNKNOWN,
        observed_at=NOW,
    )
    assert (
        book.apply(proposal, unknown, as_of=NOW).status is ReconciliationStatus.UNKNOWN
    )
    confirmed = BrokerOrderFact(
        fact_id=UUID("44444444-4444-4444-8444-444444444444"),
        provider_order_id="fake-order-1",
        intent_id=proposal.intent_id,
        account_fingerprint=ACCOUNT_FP,
        symbol=trade.symbol,
        side=trade.side,
        requested_quantity=trade.quantity,
        filled_quantity=trade.quantity,
        certainty=FactCertainty.CONFIRMED,
        observed_at=NOW,
        terminal=True,
    )
    blocked = book.apply(proposal, confirmed, as_of=NOW)
    assert blocked.status is ReconciliationStatus.UNKNOWN
    assert blocked.recovery_required
    recovered = book.apply(proposal, confirmed, as_of=NOW, recovery=True)
    assert recovered.status is ReconciliationStatus.CONFIRMED
    assert (
        book.recover().apply(proposal, confirmed, as_of=NOW).status
        is ReconciliationStatus.REPLAY
    )


def test_dispatch_is_hard_disarmed_even_after_approval():
    simulator = DisarmedBrokerageSimulator()
    assert simulator.mode == "SIMULATION / DISARMED"
    assert simulator.dispatch_authorized is False
    with pytest.raises(BrokerageDisarmedError):
        simulator.dispatch(object())


def test_provider_order_id_cannot_bind_two_preview_legs():
    observation = make_observation(
        (
            make_position("SPY", "10", price="100"),
            make_position("IWM", "10", price="20"),
        ),
        cash="500",
    )
    adoption = _adoption(observation)
    target = TargetPortfolio(
        target_id=UUID("55555555-5555-4555-8555-555555555555"),
        as_of=NOW,
        allocations=(
            TargetAllocation(Symbol("SPY"), Decimal("0.4")),
            TargetAllocation(Symbol("IWM"), Decimal("0.3")),
        ),
        cash_weight=Decimal("0.3"),
        source=AllocationSource.MANUAL,
    )
    proposal = propose_target(adoption, target)
    assert len(proposal.trades) == 2
    first, second = proposal.trades

    def fact(trade, number):  # type: ignore[no-untyped-def]
        return BrokerOrderFact(
            fact_id=UUID(
                f"{number:08d}-{number:04d}-{number:04d}-8{number:03d}-{number:012d}"
            ),
            provider_order_id="shared-provider-id",
            intent_id=proposal.intent_id,
            account_fingerprint=ACCOUNT_FP,
            symbol=trade.symbol,
            side=trade.side,
            requested_quantity=trade.quantity,
            filled_quantity=Decimal("0"),
            certainty=FactCertainty.PARTIAL,
            observed_at=NOW,
        )

    book = FakeReconciliationBook()
    assert (
        book.apply(proposal, fact(first, 1), as_of=NOW).status
        is ReconciliationStatus.PARTIAL
    )
    collision = book.apply(proposal, fact(second, 2), as_of=NOW)
    assert collision.status is ReconciliationStatus.REPLAY_REJECTED
    assert collision.recovery_required
