from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from hashlib import sha256
from zoneinfo import ZoneInfo

import pytest

from trading_bot.domain import Bar, Symbol
from trading_bot.experiments.filtered_trend_data import UNIVERSE
from trading_bot.portfolio_manager.arch149_market_inputs import (
    MarketInputPanel,
    MarketInputSeries,
    bind_synthetic_session_shape,
)
from trading_bot.portfolio_manager.decision import Action
from trading_bot.portfolio_manager.decision_composition import (
    DecisionCompositionError,
    DecisionCompositionPipeline,
    InjectedDirective,
    InjectedDirectiveAction,
)
from trading_bot.portfolio_manager.historical_research import HistoricalPriceBasis
from trading_bot.portfolio_manager.models import ObservationProvenance, OrderCoverage
from trading_bot.portfolio_manager.planning import PreviewSide
from trading_bot.portfolio_manager.risk import RiskCode, RiskDisposition

from .conftest import make_observation, make_position

_NEW_YORK = ZoneInfo("America/New_York")
_SESSION = date(2025, 1, 2)
_BAR_TIMESTAMP = datetime.combine(_SESSION, time.min, _NEW_YORK).astimezone(UTC)
_SESSION_CLOSE = datetime.combine(_SESSION, time(16, 0), _NEW_YORK).astimezone(UTC)


def _price(symbol: str) -> Decimal:
    return Decimal(100 + UNIVERSE.index(symbol))


def _panel(
    basis: HistoricalPriceBasis,
    *,
    overrides: dict[str, Decimal] | None = None,
    timestamp: datetime = _BAR_TIMESTAMP,
) -> MarketInputPanel:
    prices = {} if overrides is None else overrides
    series = []
    for offset, symbol in enumerate(UNIVERSE):
        price = prices.get(symbol, _price(symbol))
        bar = Bar(
            Symbol(symbol),
            timestamp,
            price,
            price + Decimal(1),
            price - Decimal(1),
            price,
            1000 + offset,
        )
        series.append(MarketInputSeries(Symbol(symbol), (bar,)))
    return MarketInputPanel(basis, tuple(series))


def _binding(
    *,
    signal_overrides: dict[str, Decimal] | None = None,
    execution_overrides: dict[str, Decimal] | None = None,
    timestamp: datetime = _BAR_TIMESTAMP,
):
    return bind_synthetic_session_shape(
        _panel(
            HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL,
            overrides=signal_overrides,
            timestamp=timestamp,
        ),
        _panel(
            HistoricalPriceBasis.EXECUTION_RAW,
            overrides=execution_overrides,
            timestamp=timestamp,
        ),
    )


def _portfolio(
    positions: tuple[tuple[str, str], ...] = (),
    *,
    observed_at: datetime = _SESSION_CLOSE,
    cash: str = "10000",
    buying_power: str | None = None,
    unleveraged_buying_power: str | None = None,
    order_scope: OrderCoverage = OrderCoverage.SYNTHETIC_COMPLETE,
    provenance: ObservationProvenance = ObservationProvenance.SYNTHETIC,
    account_fingerprint: str | None = None,
    observed_account_fingerprint: str | None = None,
):
    held = tuple(
        make_position(
            symbol,
            quantity,
            price=str(_price(symbol)),
            available=quantity,
            price_at=_SESSION_CLOSE,
        )
        for symbol, quantity in positions
    )
    fingerprint = (
        sha256(b"decision composition synthetic account").hexdigest()
        if account_fingerprint is None
        else account_fingerprint
    )
    observed = (
        fingerprint
        if observed_account_fingerprint is None
        else observed_account_fingerprint
    )
    return make_observation(
        held,
        cash=cash,
        buying_power=buying_power,
        unleveraged_buying_power=unleveraged_buying_power,
        observed_at=observed_at,
        order_scope=order_scope,
        provenance=provenance,
        account_fingerprint=fingerprint,
        observed_account_fingerprint=observed,
    )


def _directive(
    symbol: str,
    action: InjectedDirectiveAction,
    *,
    target: str | None = None,
) -> InjectedDirective:
    return InjectedDirective(
        Symbol(symbol),
        action,
        f"Explicit synthetic fixture directive: {action.value}.",
        None if target is None else Decimal(target),
    )


def test_explicit_buy_composes_with_bound_raw_close_and_remains_disarmed():
    observation = _portfolio()
    pipeline = DecisionCompositionPipeline(
        _binding(),
        (_directive("GLD", InjectedDirectiveAction.BUY, target="4"),),
    )

    result = pipeline.compose(observation, decision_at=_SESSION_CLOSE)

    assert result.research.portfolio_snapshot_id == observation.snapshot_id
    assert result.research.provider_id == "SESSION_SHAPED_SYNTHETIC_FIXTURE"
    quote = result.research.quote_for(Symbol("GLD"))
    assert quote is not None
    assert quote.price == _price("GLD")
    assert quote.observed_at == _SESSION_CLOSE
    assert pipeline.binding.identity in quote.source_id
    assert pipeline.binding.custody_identity not in quote.source_id
    assert pipeline.binding.signal_sha256 not in result.research.provider_version
    assert pipeline.binding.execution_sha256 not in result.research.provider_version
    assert (
        result.pipeline_evaluation.audit_payload["market_input"]["custody_identity"]
        == pipeline.binding.custody_identity
    )
    assert result.decision_batch.recommendations[0].action is Action.BUY
    assert result.risk_evaluations[0].disposition is RiskDisposition.PREVIEW_APPROVED
    assert len(result.order_plan.legs) == 1
    assert result.order_plan.legs[0].side is PreviewSide.BUY
    assert result.order_plan.dispatch_authorized is False
    assert result.order_plan.legs[0].dispatch_authorized is False
    assert result.pipeline_evaluation.presentation.arch149_preview is None
    assert "A149 remains separate" in " ".join(
        result.pipeline_evaluation.presentation.diagnostics
    )
    assert (
        result.pipeline_evaluation.semantic_inputs["qualification"] == "SYNTHETIC_ONLY"
    )
    assert "as_of" not in result.pipeline_evaluation.semantic_inputs
    assert "portfolio_snapshot_id" not in result.pipeline_evaluation.semantic_inputs
    assert "research_input_id" not in result.pipeline_evaluation.semantic_inputs
    assert "decision_batch_id" not in result.pipeline_evaluation.semantic_inputs
    assert (
        result.pipeline_evaluation.audit_payload["order_plan"]["dispatch_authorized"]
        is False
    )


def test_generic_pm1_limits_block_oversized_fixture_buy():
    result = DecisionCompositionPipeline(
        _binding(),
        (_directive("GLD", InjectedDirectiveAction.BUY, target="24"),),
    ).compose(_portfolio(), decision_at=_SESSION_CLOSE)

    evaluation = result.risk_evaluations[0]
    assert evaluation.disposition is RiskDisposition.BLOCKED
    assert RiskCode.MAX_POSITION_WEIGHT in evaluation.codes
    assert result.order_plan.legs == ()
    assert result.order_plan.blocked == (evaluation,)
    assert result.order_plan.dispatch_authorized is False
    assert result.pipeline_evaluation.presentation.decisions[0].action == "BUY"
    assert (
        result.pipeline_evaluation.presentation.decisions[0].risk_status
        == "RISK_BLOCKED"
    )


def test_cash_is_a_distinct_directive_mapped_to_a_zero_target_sell():
    result = DecisionCompositionPipeline(
        _binding(),
        (_directive("SPY", InjectedDirectiveAction.CASH),),
    ).compose(_portfolio((("SPY", "10"),), cash="9000"), decision_at=_SESSION_CLOSE)

    recommendation = result.decision_batch.recommendations[0]
    assert recommendation.action is Action.SELL
    assert recommendation.target_quantity == Decimal("0")
    assert result.pipeline_evaluation.presentation.decisions[0].action == "CASH"
    assert result.risk_evaluations[0].disposition is RiskDisposition.PREVIEW_APPROVED
    assert result.order_plan.legs[0].side is PreviewSide.SELL
    assert result.order_plan.sell_proceeds_assumed_available == 0
    assert result.order_plan.dispatch_authorized is False


def test_cash_for_flat_symbol_is_a_no_order_not_a_synthetic_sell():
    result = DecisionCompositionPipeline(
        _binding(),
        (_directive("GLD", InjectedDirectiveAction.CASH),),
    ).compose(_portfolio(), decision_at=_SESSION_CLOSE)

    assert result.decision_batch.recommendations[0].action is Action.HOLD
    assert result.decision_batch.recommendations[0].target_quantity is None
    assert result.risk_evaluations[0].disposition is RiskDisposition.NO_ORDER
    assert result.order_plan.legs == ()


def test_rebalance_sell_precedes_buy_without_counting_sale_proceeds():
    observation = _portfolio((("SPY", "10"),), cash="9000")
    directives = (
        _directive("SPY", InjectedDirectiveAction.REBALANCE, target="0"),
        _directive("GLD", InjectedDirectiveAction.BUY, target="4"),
    )
    result = DecisionCompositionPipeline(_binding(), directives).compose(
        observation, decision_at=_SESSION_CLOSE
    )

    assert tuple(item.disposition for item in result.risk_evaluations) == (
        RiskDisposition.PREVIEW_APPROVED,
        RiskDisposition.PREVIEW_APPROVED,
    )
    assert tuple(item.side for item in result.order_plan.legs) == (
        PreviewSide.SELL,
        PreviewSide.BUY,
    )
    assert result.order_plan.legs[1].depends_on == (result.order_plan.legs[0].leg_id,)
    assert result.order_plan.sell_before_buy_dependency is True
    assert result.order_plan.sell_proceeds_assumed_available == 0
    assert all(item.dispatch_authorized is False for item in result.order_plan.legs)


def test_actual_zero_buying_power_blocks_buy_even_with_approved_sale():
    observation = _portfolio((("SPY", "100"),), cash="0")
    directives = (
        _directive("SPY", InjectedDirectiveAction.REBALANCE, target="0"),
        _directive("GLD", InjectedDirectiveAction.BUY, target="1"),
    )
    result = DecisionCompositionPipeline(_binding(), directives).compose(
        observation, decision_at=_SESSION_CLOSE
    )

    sell, buy = result.risk_evaluations
    assert sell.disposition is RiskDisposition.PREVIEW_APPROVED
    assert buy.disposition is RiskDisposition.BLOCKED
    assert RiskCode.INSUFFICIENT_CASH in buy.codes
    assert result.order_plan.legs[0].side is PreviewSide.SELL
    assert len(result.order_plan.legs) == 1
    assert result.order_plan.sell_proceeds_assumed_available == 0


def test_missing_unleveraged_buying_power_and_incomplete_scope_fail_closed():
    observation = replace(
        _portfolio(),
        unleveraged_buying_power=None,
    )
    missing_power = DecisionCompositionPipeline(
        _binding(),
        (_directive("GLD", InjectedDirectiveAction.BUY, target="1"),),
    ).compose(observation, decision_at=_SESSION_CLOSE)
    assert missing_power.risk_evaluations[0].disposition is RiskDisposition.BLOCKED
    assert (
        RiskCode.MISSING_UNLEVERAGED_BUYING_POWER
        in missing_power.risk_evaluations[0].codes
    )

    incomplete = _portfolio(order_scope=OrderCoverage.UNKNOWN)
    unresolved = DecisionCompositionPipeline(
        _binding(),
        (_directive("GLD", InjectedDirectiveAction.BUY, target="1"),),
    ).compose(incomplete, decision_at=_SESSION_CLOSE)
    assert unresolved.risk_evaluations[0].disposition is RiskDisposition.BLOCKED
    assert RiskCode.ORDER_SCOPE_INCOMPLETE in unresolved.risk_evaluations[0].codes
    assert RiskCode.INCOMPLETE_OBSERVATION in unresolved.risk_evaluations[0].codes


def test_mismatched_market_mark_account_and_non_synthetic_observations_are_rejected():
    mismatched_mark = _portfolio((("SPY", "1"),), cash="9900")
    result = DecisionCompositionPipeline(
        _binding(execution_overrides={"SPY": Decimal("101")}),
        (_directive("SPY", InjectedDirectiveAction.REBALANCE, target="2"),),
    ).compose(mismatched_mark, decision_at=_SESSION_CLOSE)
    assert result.risk_evaluations[0].disposition is RiskDisposition.BLOCKED
    assert RiskCode.PRICE_SOURCE_CONFLICT in result.risk_evaluations[0].codes

    mismatched_account = _portfolio(
        (("SPY", "1"),),
        cash="9900",
        observed_account_fingerprint=sha256(b"other account").hexdigest(),
    )
    mismatch = DecisionCompositionPipeline(
        _binding(),
        (_directive("SPY", InjectedDirectiveAction.SELL),),
    ).compose(mismatched_account, decision_at=_SESSION_CLOSE)
    assert mismatch.risk_evaluations[0].disposition is RiskDisposition.BLOCKED
    assert RiskCode.ACCOUNT_MISMATCH in mismatch.risk_evaluations[0].codes

    real_observation = _portfolio(
        provenance=ObservationProvenance.ROBINHOOD_READ_ONLY,
    )
    with pytest.raises(DecisionCompositionError, match="synthetic observations only"):
        DecisionCompositionPipeline(
            _binding(),
            (_directive("GLD", InjectedDirectiveAction.HOLD),),
        ).compose(real_observation, decision_at=_SESSION_CLOSE)


def test_unrelated_positive_held_mark_mismatch_blocks_order_previews():
    base = _portfolio((("SPY", "1"),), cash="9900")
    mismatched_position = replace(base.positions[0], current_price=Decimal("101"))
    observation = replace(
        base,
        positions=(mismatched_position,),
        broker_reported_equity=Decimal("10001"),
        broker_reported_position_value=Decimal("101"),
    )
    result = DecisionCompositionPipeline(
        _binding(),
        (_directive("GLD", InjectedDirectiveAction.BUY, target="1"),),
    ).compose(observation, decision_at=_SESSION_CLOSE)

    assert result.research.evidence_available is False
    assert result.research.signals[0].symbol == Symbol("SPY")
    assert result.risk_evaluations[0].disposition is RiskDisposition.BLOCKED
    assert (
        RiskCode.RECOMMENDATION_EVIDENCE_UNAVAILABLE in result.risk_evaluations[0].codes
    )
    assert "HELD_MARK_SOURCE_CONFLICT:SPY" in (
        result.pipeline_evaluation.presentation.diagnostics
    )


def test_preclose_and_postcutoff_timestamps_are_not_accepted_as_fresh_inputs():
    pipeline = DecisionCompositionPipeline(
        _binding(),
        (_directive("GLD", InjectedDirectiveAction.BUY, target="1"),),
    )
    with pytest.raises(DecisionCompositionError, match="as-of precedes"):
        pipeline.compose(
            _portfolio(),
            decision_at=_SESSION_CLOSE - timedelta(microseconds=1),
        )

    stale = pipeline.compose(
        _portfolio(),
        decision_at=_SESSION_CLOSE + timedelta(minutes=6),
    )
    assert stale.risk_evaluations[0].disposition is RiskDisposition.BLOCKED
    assert RiskCode.STALE_PRICE in stale.risk_evaluations[0].codes
    assert RiskCode.STALE_RESEARCH in stale.risk_evaluations[0].codes

    after_close = datetime.combine(_SESSION, time(16, 1), _NEW_YORK).astimezone(UTC)
    with pytest.raises(DecisionCompositionError, match="after the conservative"):
        DecisionCompositionPipeline(
            _binding(timestamp=after_close),
            (_directive("GLD", InjectedDirectiveAction.HOLD),),
        )


def test_poll_timestamps_are_omitted_but_freshness_transitions_are_bound():
    pipeline = DecisionCompositionPipeline(
        _binding(),
        (_directive("GLD", InjectedDirectiveAction.BUY, target="1"),),
    )
    first_observation = _portfolio(observed_at=_SESSION_CLOSE + timedelta(minutes=1))
    second_observation = _portfolio(observed_at=_SESSION_CLOSE + timedelta(minutes=2))
    first = pipeline.compose(
        first_observation, decision_at=_SESSION_CLOSE + timedelta(minutes=1)
    )
    second = pipeline.compose(
        second_observation, decision_at=_SESSION_CLOSE + timedelta(minutes=2)
    )

    assert first.order_plan.legs[0].dispatch_authorized is False
    assert (
        first.decision_batch.decision_batch_id
        != second.decision_batch.decision_batch_id
    )
    assert first.research.research_input_id != second.research.research_input_id
    assert (
        first.pipeline_evaluation.semantic_inputs
        == second.pipeline_evaluation.semantic_inputs
    )

    stale_observation = _portfolio(observed_at=_SESSION_CLOSE + timedelta(minutes=6))
    stale = pipeline.compose(
        stale_observation, decision_at=_SESSION_CLOSE + timedelta(minutes=6)
    )
    assert stale.risk_evaluations[0].disposition is RiskDisposition.BLOCKED
    assert (
        stale.pipeline_evaluation.semantic_inputs
        != first.pipeline_evaluation.semantic_inputs
    )
    assert (
        RiskCode.STALE_RESEARCH in stale.risk_evaluations[0].codes
        or RiskCode.STALE_PRICE in stale.risk_evaluations[0].codes
    )


def test_unbound_account_withholds_recommendations_and_stable_ids_bind_inputs():
    base = _portfolio()
    unbound = replace(
        base,
        account_fingerprint=None,
        observed_account_fingerprint=None,
        coverage=replace(base.coverage, account_bound=False),
    )
    pipeline = DecisionCompositionPipeline(
        _binding(),
        (_directive("GLD", InjectedDirectiveAction.BUY, target="1"),),
    )
    unavailable = pipeline.compose(unbound, decision_at=_SESSION_CLOSE)
    assert unavailable.decision_batch.recommendations == ()
    assert unavailable.decision_batch.unavailable[0].code == "ACCOUNT_NOT_BOUND"
    assert unavailable.risk_evaluations == ()
    assert unavailable.order_plan.legs == ()

    observation = _portfolio()
    first = pipeline.compose(observation, decision_at=_SESSION_CLOSE)
    repeated = pipeline.compose(observation, decision_at=_SESSION_CLOSE)
    assert first.research.research_input_id == repeated.research.research_input_id
    assert (
        first.decision_batch.decision_batch_id
        == repeated.decision_batch.decision_batch_id
    )
    assert first.order_plan.plan_id == repeated.order_plan.plan_id

    changed_signal = DecisionCompositionPipeline(
        _binding(signal_overrides={"SPY": Decimal("999")}),
        pipeline.directives,
    ).compose(observation, decision_at=_SESSION_CLOSE)
    assert changed_signal.research.research_input_id != first.research.research_input_id
    assert (
        changed_signal.decision_batch.decision_batch_id
        != first.decision_batch.decision_batch_id
    )
    assert (
        changed_signal.pipeline_evaluation.audit_payload["market_input"][
            "custody_identity"
        ]
        != first.pipeline_evaluation.audit_payload["market_input"]["custody_identity"]
    )
