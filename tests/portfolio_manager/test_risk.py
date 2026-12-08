from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from trading_bot.domain import Symbol
from trading_bot.portfolio_manager.decision import (
    Action,
    DecisionBatch,
    InvestmentHorizon,
    MarketQuote,
    Recommendation,
)
from trading_bot.portfolio_manager.risk import (
    RiskCode,
    RiskDisposition,
    RiskPolicy,
    evaluate_recommendations,
)

from .conftest import ACCOUNT_FP, NOW, make_observation, make_position, make_research


def _buy_batch(
    observation_id,
    research_id,
    *,
    symbol: str = "AAPL",
    target_quantity: str = "2",
) -> DecisionBatch:
    recommendation = Recommendation(
        symbol=Symbol(symbol),
        action=Action.BUY,
        portfolio_snapshot_id=observation_id,
        account_fingerprint=ACCOUNT_FP,
        research_input_id=research_id,
        strategy_id="test-risk-price-divergence",
        strategy_version="v1",
        decision_at=NOW,
        investment_horizon=InvestmentHorizon("swing", 20),
        target_quantity=Decimal(target_quantity),
        rationale="Add to existing position",
        evidence_available=True,
    )
    return DecisionBatch(
        portfolio_snapshot_id=observation_id,
        account_fingerprint=ACCOUNT_FP,
        research_input_id=research_id,
        strategy_id="test-risk-price-divergence",
        strategy_version="v1",
        decision_at=NOW,
        recommendations=(recommendation,),
        unavailable=(),
    )


def test_risk_policy_validates_max_price_source_divergence_bps() -> None:
    assert RiskPolicy().max_price_source_divergence_bps is None
    assert RiskPolicy(
        max_price_source_divergence_bps=Decimal("0")
    ).max_price_source_divergence_bps == Decimal("0")
    assert RiskPolicy(
        max_price_source_divergence_bps=Decimal("250")
    ).max_price_source_divergence_bps == Decimal("250")

    for bad_value in (Decimal("-1"), Decimal("NaN"), Decimal("Infinity"), 250, "250"):
        with pytest.raises(ValueError, match="max_price_source_divergence_bps"):
            RiskPolicy(max_price_source_divergence_bps=bad_value)  # type: ignore[arg-type]


def test_default_policy_blocks_price_or_timestamp_mismatch() -> None:
    position = make_position("AAPL", quantity="1", price="100.00", price_at=NOW)
    observation = make_observation(positions=(position,), cash="10000")

    # Price mismatch with identical timestamp -> PRICE_SOURCE_CONFLICT
    research_price_diff = make_research(
        observation,
        quote_overrides=(
            MarketQuote(Symbol("AAPL"), Decimal("100.50"), NOW, "alpaca"),
        ),
    )
    batch_price_diff = _buy_batch(
        observation.snapshot_id, research_price_diff.research_input_id
    )
    eval_price_diff = evaluate_recommendations(
        observation,
        research_price_diff,
        batch_price_diff,
        RiskPolicy(),
        decision_at=NOW,
    )
    assert len(eval_price_diff) == 1
    assert eval_price_diff[0].disposition is RiskDisposition.BLOCKED
    assert RiskCode.PRICE_SOURCE_CONFLICT in eval_price_diff[0].codes

    # Timestamp mismatch with identical price -> PRICE_SOURCE_CONFLICT
    research_ts_diff = make_research(
        observation,
        quote_overrides=(
            MarketQuote(
                Symbol("AAPL"),
                Decimal("100.00"),
                NOW - timedelta(seconds=30),
                "alpaca",
            ),
        ),
    )
    batch_ts_diff = _buy_batch(
        observation.snapshot_id, research_ts_diff.research_input_id
    )
    eval_ts_diff = evaluate_recommendations(
        observation,
        research_ts_diff,
        batch_ts_diff,
        RiskPolicy(),
        decision_at=NOW,
    )
    assert len(eval_ts_diff) == 1
    assert eval_ts_diff[0].disposition is RiskDisposition.BLOCKED
    assert RiskCode.PRICE_SOURCE_CONFLICT in eval_ts_diff[0].codes


def test_divergence_tolerance_accepts_within_threshold_and_blocks_above() -> None:
    # Robinhood mark at $100.00 at NOW; Alpaca close at $102.50 observed 2m earlier.
    # Divergence = |102.50 - 100.00| * 10000 / 100.00 = 250 bps (within threshold).
    position = make_position("AAPL", quantity="1", price="100.00", price_at=NOW)
    observation = make_observation(positions=(position,), cash="10000")
    policy = RiskPolicy(max_price_source_divergence_bps=Decimal("250"))

    research_within = make_research(
        observation,
        quote_overrides=(
            MarketQuote(
                Symbol("AAPL"),
                Decimal("102.50"),
                NOW - timedelta(minutes=2),
                "alpaca",
            ),
        ),
    )
    batch_within = _buy_batch(
        observation.snapshot_id, research_within.research_input_id
    )
    eval_within = evaluate_recommendations(
        observation,
        research_within,
        batch_within,
        policy,
        decision_at=NOW,
    )
    assert len(eval_within) == 1
    assert eval_within[0].disposition is RiskDisposition.PREVIEW_APPROVED
    assert eval_within[0].codes == ()
    assert eval_within[0].price == Decimal("100.00")

    # Divergence = |102.51 - 100.00| * 10000 / 100.00 = 251 bps > 250 bps -> BLOCKED
    research_exceeds = make_research(
        observation,
        quote_overrides=(
            MarketQuote(
                Symbol("AAPL"),
                Decimal("102.51"),
                NOW - timedelta(minutes=2),
                "alpaca",
            ),
        ),
    )
    batch_exceeds = _buy_batch(
        observation.snapshot_id, research_exceeds.research_input_id
    )
    eval_exceeds = evaluate_recommendations(
        observation,
        research_exceeds,
        batch_exceeds,
        policy,
        decision_at=NOW,
    )
    assert len(eval_exceeds) == 1
    assert eval_exceeds[0].disposition is RiskDisposition.BLOCKED
    assert RiskCode.PRICE_SOURCE_CONFLICT in eval_exceeds[0].codes
