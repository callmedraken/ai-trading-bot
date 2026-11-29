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


def _fact(  # type: ignore[no-untyped-def]
    proposal,
    trade,
    fact_id,
    *,
    provider_order_id="fake-order-1",
    observed_at=NOW,
    filled_quantity="1",
    certainty=FactCertainty.PARTIAL,
    terminal=False,
):
    return BrokerOrderFact(
        fact_id=fact_id,
        provider_order_id=provider_order_id,
        intent_id=proposal.intent_id,
        account_fingerprint=ACCOUNT_FP,
        symbol=trade.symbol,
        side=trade.side,
        requested_quantity=trade.quantity,
        filled_quantity=Decimal(filled_quantity),
        certainty=certainty,
        observed_at=observed_at,
        terminal=terminal,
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
    partial_replay = book.apply(proposal, partial, as_of=NOW)
    assert partial_replay.status is ReconciliationStatus.REPLAY
    assert not partial_replay.recovery_required
    assert partial_replay.cumulative_filled_quantity == Decimal("1")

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
    unknown_replay = book.apply(proposal, unknown, as_of=NOW)
    assert unknown_replay.status is ReconciliationStatus.REPLAY
    assert unknown_replay.recovery_required
    assert unknown_replay.reason == "UNCERTAIN_LEG_REMAINS"
    assert unknown_replay.cumulative_filled_quantity == Decimal("1")
    restored_before_recovery = book.recover()
    restored_unknown_replay = restored_before_recovery.apply(
        proposal, unknown, as_of=NOW
    )
    assert restored_unknown_replay.status is ReconciliationStatus.REPLAY
    assert restored_unknown_replay.recovery_required
    assert restored_unknown_replay.reason == "UNCERTAIN_LEG_REMAINS"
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


def test_unknown_fill_never_promotes_past_confirmed_predecessor_lower_bound():
    adoption = _adoption()
    proposal = propose_target(adoption, _target(adoption.observation))
    trade = proposal.trades[0]
    book = FakeReconciliationBook()
    predecessor = _fact(
        proposal,
        trade,
        UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"),
        filled_quantity="1",
    )
    assert book.apply(
        proposal, predecessor, as_of=NOW
    ).cumulative_filled_quantity == Decimal("1")
    uncertain = _fact(
        proposal,
        trade,
        UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc"),
        filled_quantity="2",
        certainty=FactCertainty.UNKNOWN,
    )
    result = book.apply(proposal, uncertain, as_of=NOW)
    assert result.status is ReconciliationStatus.UNKNOWN
    assert result.recovery_required
    assert result.cumulative_filled_quantity == Decimal("1")


def test_unknown_zero_after_partial_preserves_recovery_across_replay_and_restore():
    adoption = _adoption()
    proposal = propose_target(adoption, _target(adoption.observation))
    trade = proposal.trades[0]
    book = FakeReconciliationBook()
    partial = _fact(
        proposal,
        trade,
        UUID("12121212-1212-4212-8212-121212121212"),
        filled_quantity="1",
    )
    assert (
        book.apply(proposal, partial, as_of=NOW).status is ReconciliationStatus.PARTIAL
    )
    unknown = _fact(
        proposal,
        trade,
        UUID("13131313-1313-4313-8313-131313131313"),
        filled_quantity="0",
        certainty=FactCertainty.UNKNOWN,
    )
    result = book.apply(proposal, unknown, as_of=NOW)
    assert result.status is ReconciliationStatus.UNKNOWN
    assert result.recovery_required
    assert result.cumulative_filled_quantity == Decimal("1")

    replay = book.apply(proposal, unknown, as_of=NOW)
    assert replay.status is ReconciliationStatus.REPLAY
    assert replay.recovery_required
    assert replay.cumulative_filled_quantity == Decimal("1")
    restored_replay = book.recover().apply(proposal, unknown, as_of=NOW)
    assert restored_replay.status is ReconciliationStatus.REPLAY
    assert restored_replay.recovery_required
    assert restored_replay.cumulative_filled_quantity == Decimal("1")


def test_valid_recovery_uses_known_floor_not_higher_unknown_hint():
    adoption = _adoption()
    proposal = propose_target(adoption, _target(adoption.observation))
    trade = proposal.trades[0]
    book = FakeReconciliationBook()
    partial = _fact(
        proposal,
        trade,
        UUID("14141414-1414-4414-8414-141414141414"),
        filled_quantity="1",
    )
    assert (
        book.apply(proposal, partial, as_of=NOW).status is ReconciliationStatus.PARTIAL
    )
    uncertain = _fact(
        proposal,
        trade,
        UUID("15151515-1515-4515-8515-151515151515"),
        filled_quantity="2",
        certainty=FactCertainty.UNKNOWN,
    )
    assert (
        book.apply(proposal, uncertain, as_of=NOW).status
        is ReconciliationStatus.UNKNOWN
    )
    confirmed = _fact(
        proposal,
        trade,
        UUID("16161616-1616-4616-8616-161616161616"),
        filled_quantity="1.5",
        certainty=FactCertainty.CONFIRMED,
        terminal=True,
    )
    recovered = book.apply(proposal, confirmed, as_of=NOW, recovery=True)
    assert recovered.status is ReconciliationStatus.CONFIRMED
    assert not recovered.recovery_required
    assert recovered.cumulative_filled_quantity == Decimal("1.5")


def test_known_fill_regression_remains_rejected_against_known_floor():
    adoption = _adoption()
    proposal = propose_target(adoption, _target(adoption.observation))
    trade = proposal.trades[0]
    book = FakeReconciliationBook()
    established = _fact(
        proposal,
        trade,
        UUID("17171717-1717-4717-8717-171717171717"),
        filled_quantity="2",
    )
    assert (
        book.apply(proposal, established, as_of=NOW).status
        is ReconciliationStatus.PARTIAL
    )
    regressed = _fact(
        proposal,
        trade,
        UUID("18181818-1818-4818-8818-181818181818"),
        filled_quantity="1",
    )
    result = book.apply(proposal, regressed, as_of=NOW)
    assert result.status is ReconciliationStatus.REPLAY_REJECTED
    assert result.reason == "FILLED_QUANTITY_REGRESSED"
    assert result.recovery_required


def test_replay_of_confirmed_other_leg_keeps_mixed_unknown_recovery_required():
    observation = make_observation(
        (
            make_position("SPY", "10", price="100"),
            make_position("IWM", "10", price="20"),
        ),
        cash="500",
    )
    adoption = _adoption(observation)
    target = TargetPortfolio(
        target_id=UUID("dddddddd-dddd-4ddd-8ddd-dddddddddddd"),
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
    uncertain_trade, confirmed_trade = proposal.trades
    uncertain = _fact(
        proposal,
        uncertain_trade,
        UUID("eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"),
        provider_order_id="unknown-leg",
        filled_quantity="1",
        certainty=FactCertainty.UNKNOWN,
    )
    confirmed = _fact(
        proposal,
        confirmed_trade,
        UUID("ffffffff-ffff-4fff-8fff-ffffffffffff"),
        provider_order_id="confirmed-leg",
        filled_quantity=str(confirmed_trade.quantity),
        certainty=FactCertainty.CONFIRMED,
        terminal=True,
    )
    book = FakeReconciliationBook()
    assert (
        book.apply(proposal, uncertain, as_of=NOW).status
        is ReconciliationStatus.UNKNOWN
    )
    second = book.apply(proposal, confirmed, as_of=NOW)
    assert second.status is ReconciliationStatus.UNKNOWN
    assert second.recovery_required
    replay = book.apply(proposal, confirmed, as_of=NOW)
    assert replay.status is ReconciliationStatus.REPLAY
    assert replay.recovery_required
    assert replay.reason == "UNCERTAIN_LEG_REMAINS"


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


def test_exact_leg_provider_identity_and_latest_fact_progression_are_sticky():
    adoption = _adoption()
    proposal = propose_target(adoption, _target(adoption.observation))
    trade = proposal.trades[0]
    book = FakeReconciliationBook()
    first = _fact(
        proposal,
        trade,
        UUID("66666666-6666-4666-8666-666666666666"),
    )
    assert book.apply(proposal, first, as_of=NOW).status is ReconciliationStatus.PARTIAL

    replacement = _fact(
        proposal,
        trade,
        UUID("77777777-7777-4777-8777-777777777777"),
        provider_order_id="replacement-order",
        filled_quantity="2",
    )
    replaced = book.apply(proposal, replacement, as_of=NOW)
    assert replaced.status is ReconciliationStatus.REPLAY_REJECTED
    assert replaced.reason == "PROVIDER_ORDER_ID_REPLACED"

    older = _fact(
        proposal,
        trade,
        UUID("88888888-8888-4888-8888-888888888888"),
        observed_at=NOW - timedelta(seconds=1),
    )
    regressed_time = book.apply(proposal, older, as_of=NOW)
    assert regressed_time.status is ReconciliationStatus.REPLAY_REJECTED
    assert regressed_time.reason == "OBSERVATION_TIME_REGRESSED"

    terminal = _fact(
        proposal,
        trade,
        UUID("99999999-9999-4999-8999-999999999999"),
        filled_quantity=str(trade.quantity),
        certainty=FactCertainty.CONFIRMED,
        terminal=True,
    )
    assert (
        book.apply(proposal, terminal, as_of=NOW).status
        is ReconciliationStatus.CONFIRMED
    )
    conflict = _fact(
        proposal,
        trade,
        UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
        filled_quantity=str(trade.quantity - Decimal("0.1")),
        certainty=FactCertainty.CONFIRMED,
        terminal=True,
    )
    conflicting_terminal = book.apply(proposal, conflict, as_of=NOW)
    assert conflicting_terminal.status is ReconciliationStatus.REPLAY_REJECTED
    assert conflicting_terminal.reason == "TERMINAL_ECONOMICS_CONFLICT"
