from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, time
from decimal import ROUND_FLOOR, Decimal, localcontext
from zoneinfo import ZoneInfo

import pytest

from trading_bot.domain import Bar, Symbol
from trading_bot.experiments.arch149_monthly_defensive_rotation import (
    STRATEGY_ID,
    replay_monthly_defensive_rotation,
    verify_rotation_replay_identity,
)
from trading_bot.experiments.filtered_trend_campaign import (
    ALLOCATION,
    BASE_COSTS,
    STRESS_COSTS,
)
from trading_bot.experiments.filtered_trend_data import (
    UNIVERSE,
    MultiAssetDataset,
    ProviderProvenance,
    SymbolDataset,
)
from trading_bot.experiments.historical_research_sessions import (
    published_historical_session_authority,
)
from trading_bot.portfolio_manager.arch149_adapter import (
    Arch149AuthorityStatus,
    Arch149EvidenceStatus,
    adapt_arch149_replay,
)
from trading_bot.portfolio_manager.arch149_demo import (
    Arch149DemoObservationSource,
    Arch149DemoPipeline,
    Arch149DemoScenario,
    _a149_diagnostic_risk_policy,
    build_arch149_demo_inputs,
    build_arch149_preview,
)
from trading_bot.portfolio_manager.models import (
    ObservationCondition,
    canonical_decimal,
)
from trading_bot.portfolio_manager.risk import RiskPolicy
from trading_bot.portfolio_manager.synthetic_demo import synthetic_account_binding

_NEW_YORK = ZoneInfo("America/New_York")


def _synthetic_arch149_dataset() -> MultiAssetDataset:
    """Construct fake in-memory prices on the frozen 2016–2023 session calendar."""
    sessions = tuple(
        session
        for session in published_historical_session_authority().sessions
        if date(2016, 1, 1) <= session < date(2024, 1, 1)
    )
    provenance = ProviderProvenance()
    datasets = []
    for symbol_index, symbol in enumerate(UNIVERSE):
        slope = Decimal(symbol_index) / Decimal(1000)
        bars = []
        for index, session in enumerate(sessions):
            close = Decimal(100) + slope * index
            timestamp = datetime.combine(session, time.min, _NEW_YORK).astimezone(UTC)
            bars.append(
                Bar(
                    Symbol(symbol),
                    timestamp,
                    close,
                    close + Decimal(1),
                    close - Decimal(1),
                    close,
                    1000,
                )
            )
        datasets.append(SymbolDataset(symbol, tuple(bars), provenance))
    return MultiAssetDataset(tuple(datasets))


def test_synthetic_arch149_targets_adapt_as_unadmitted_research_only_signals() -> None:
    replay = replay_monthly_defensive_rotation(
        _synthetic_arch149_dataset(), costs=BASE_COSTS
    )
    batch = adapt_arch149_replay(replay)
    repeated = adapt_arch149_replay(replay)

    assert verify_rotation_replay_identity(replay)
    assert batch.strategy_id == STRATEGY_ID
    assert batch.source_replay_id == replay.identity
    assert batch.target_sequence_identity == replay.target_sequence_identity
    assert batch.targets == replay.targets
    assert batch.identity == repeated.identity
    assert batch.evidence_status is Arch149EvidenceStatus.UNADMITTED
    assert (
        batch.authority_status
        is Arch149AuthorityStatus.RESEARCH_SIGNAL_ONLY_NO_ORDER_AUTHORITY
    )
    assert batch.performance_evidence_available is False
    assert batch.order_authority is False
    assert not hasattr(batch, "fills")
    assert not hasattr(batch, "daily_marks")

    first = batch.targets[0]
    assert first.target == "PDBC"
    assert batch.target_for(first.signal_date) == first
    signals = batch.market_signals_for(first.signal_date)
    assert tuple(signal.symbol.value for signal in signals) == UNIVERSE
    expected_scores = dict(first.ranked_scores)
    assert tuple((signal.symbol.value, signal.score) for signal in signals) == tuple(
        (symbol, expected_scores[symbol]) for symbol in UNIVERSE
    )
    assert all(signal.evidence_available is False for signal in signals)
    assert all("cannot authorize an order" in signal.rationale for signal in signals)


def test_arch149_adapter_rejects_untyped_replay_input() -> None:
    with pytest.raises(TypeError, match="exact RotationReplay"):
        adapt_arch149_replay(object())  # type: ignore[arg-type]


@pytest.fixture(scope="module")
def _switch_inputs():  # type: ignore[no-untyped-def]
    return build_arch149_demo_inputs(Arch149DemoScenario.SWITCH)


def test_arch149_demo_targets_and_uncertainty_are_diagnostic_only(_switch_inputs):
    inputs = _switch_inputs
    observation = Arch149DemoObservationSource(inputs).observe()
    evaluation = Arch149DemoPipeline(
        inputs, account_binding=synthetic_account_binding()
    )(observation, decision_at=datetime(2026, 12, 1, tzinfo=UTC))
    preview = evaluation.presentation.arch149_preview

    assert preview is not None
    assert preview.selected_target == "SPY"
    assert preview.signal_date is not None and preview.next_session is not None
    assert preview.evidence_status == "UNADMITTED"
    assert preview.risk_status == "A149_SYNTHETIC_DIAGNOSTIC_ONLY"
    assert any("95%" in check for check in preview.data_checks)
    assert any(
        "Projected post-trade position and total exposure" in reason
        for reason in preview.risk_reasons
    )
    assert evaluation.presentation.decisions == ()
    assert evaluation.presentation.preview_legs == ()
    assert set(evaluation.audit_payload) == {"arch149_synthetic_demo"}
    assert evaluation.reconciliation_request is None
    assert preview.order_authority is False
    assert preview.performance_evidence_available is False
    assert RiskPolicy().maximum_position_weight == Decimal("0.25")
    assert RiskPolicy().maximum_total_exposure_weight == Decimal("0.75")
    a149_policy = _a149_diagnostic_risk_policy(inputs)
    assert a149_policy.maximum_position_weight == ALLOCATION
    assert a149_policy.maximum_total_exposure_weight == ALLOCATION
    assert a149_policy.minimum_cash_reserve_weight == Decimal("0.05")

    hold = build_arch149_preview(
        replace(inputs, scenario=Arch149DemoScenario.HOLD),
        Arch149DemoObservationSource(
            replace(inputs, scenario=Arch149DemoScenario.HOLD)
        ).observe(),
    )
    assert hold.status == "UNCHANGED_TARGET"
    assert hold.legs == ()

    cash_inputs = build_arch149_demo_inputs(Arch149DemoScenario.CASH)
    cash_preview = build_arch149_preview(
        cash_inputs, Arch149DemoObservationSource(cash_inputs).observe()
    )
    assert cash_preview.selected_target == "CASH"
    assert tuple(leg.side for leg in cash_preview.legs) == ("SELL",)

    missing_inputs = build_arch149_demo_inputs(Arch149DemoScenario.MISSING_INPUT)
    missing = build_arch149_preview(
        missing_inputs, Arch149DemoObservationSource(missing_inputs).observe()
    )
    assert missing.status == "UNAVAILABLE"
    assert missing.legs == ()
    assert missing.reasons

    stale_inputs = replace(
        inputs,
        scenario=Arch149DemoScenario.STALE_INPUT,
        input_status="STALE",
        input_reason="test stale input",
    )
    stale = build_arch149_preview(
        stale_inputs, Arch149DemoObservationSource(stale_inputs).observe()
    )
    assert stale.status == "BLOCKED_STALE_INPUT"
    assert stale.legs == ()
    assert "test stale input" in stale.reasons

    for scenario, expected in (
        (Arch149DemoScenario.UNKNOWN_ACCOUNT, "BLOCKED_ACCOUNT_UNCERTAINTY"),
        (
            Arch149DemoScenario.UNRESOLVED_ORDER,
            "BLOCKED_RECONCILIATION_UNCERTAINTY",
        ),
    ):
        uncertain_inputs = replace(inputs, scenario=scenario)
        uncertain = build_arch149_preview(
            uncertain_inputs,
            Arch149DemoObservationSource(uncertain_inputs).observe(),
        )
        assert uncertain.status == expected
        assert uncertain.legs == ()
        assert uncertain.reasons


def test_arch149_preview_blocks_insufficient_unleveraged_buying_power(
    _switch_inputs,
):
    inputs = _switch_inputs
    observation = Arch149DemoObservationSource(inputs).observe()
    constrained = replace(observation, unleveraged_buying_power=Decimal(0))

    preview = build_arch149_preview(inputs, constrained)

    assert preview.status == "RISK_BLOCKED_DIAGNOSTIC"
    assert preview.risk_status == "BLOCKED_INSUFFICIENT_BUYING_POWER"
    assert tuple(leg.side for leg in preview.legs) == ("SELL", "BUY")
    assert all("PM_RISK_BLOCKED" in leg.status for leg in preview.legs)
    assert any(
        "above projected unleveraged buying power" in reason
        for reason in preview.risk_reasons
    )
    assert preview.order_authority is False


def test_arch149_unknown_buying_power_is_not_inferred_from_sale_proceeds(
    _switch_inputs,
):
    inputs = _switch_inputs
    observation = Arch149DemoObservationSource(inputs).observe()
    unknown = replace(observation, unleveraged_buying_power=None)

    preview = build_arch149_preview(inputs, unknown)

    assert ObservationCondition.MISSING_UNLEVERAGED_BUYING_POWER in unknown.conditions
    assert not unknown.preview_eligible
    assert preview.status == "BLOCKED_RECONCILIATION_UNCERTAINTY"
    assert preview.risk_status == "BLOCKED_RECONCILIATION_UNCERTAINTY"
    assert preview.legs == ()
    assert preview.order_authority is False


def test_arch149_preview_reports_exposure_conflict_without_resizing(
    _switch_inputs, monkeypatch
):
    import trading_bot.portfolio_manager.arch149_demo as arch149_demo

    inputs = _switch_inputs
    observation = Arch149DemoObservationSource(inputs).observe()
    baseline = build_arch149_preview(inputs, observation)
    monkeypatch.setattr(
        arch149_demo,
        "_a149_diagnostic_risk_policy",
        lambda _inputs: RiskPolicy(
            maximum_position_weight=Decimal("0.50"),
            maximum_total_exposure_weight=Decimal("0.50"),
            minimum_cash_reserve_weight=Decimal("0.05"),
            estimated_commission=BASE_COSTS.commission,
            slippage_bps=BASE_COSTS.slippage_bps,
        ),
    )

    preview = build_arch149_preview(inputs, observation)

    assert preview.status == "RISK_BLOCKED_DIAGNOSTIC"
    assert preview.risk_status == "BLOCKED_A149_PROJECTED_EXPOSURE_LIMIT"
    assert tuple(leg.quantity for leg in preview.legs) == tuple(
        leg.quantity for leg in baseline.legs
    )
    assert all("PM_RISK_BLOCKED" in leg.status for leg in preview.legs)
    assert any("quantity is unchanged" in reason for reason in preview.risk_reasons)
    assert preview.order_authority is False


def test_arch149_risk_limits_pass_at_exact_95_percent_and_5_percent_boundaries(
    _switch_inputs, monkeypatch
):
    import trading_bot.portfolio_manager.arch149_demo as arch149_demo

    inputs = replace(
        _switch_inputs,
        next_open_prices=tuple((symbol, Decimal("1")) for symbol in UNIVERSE),
    )
    generated = Arch149DemoObservationSource(inputs).observe()
    observation = replace(
        generated,
        positions=(),
        cash=Decimal("1821.06"),
        buying_power=Decimal("1821.06"),
        unleveraged_buying_power=Decimal("1821.06"),
        broker_reported_equity=Decimal("1821.06"),
        broker_reported_position_value=Decimal(0),
    )

    exact_policy = RiskPolicy(
        maximum_position_weight=Decimal("0.95"),
        maximum_total_exposure_weight=Decimal("0.95"),
        minimum_cash_reserve_weight=Decimal("0.05"),
        estimated_commission=Decimal("1.06"),
        slippage_bps=Decimal(0),
    )
    monkeypatch.setattr(
        arch149_demo, "_a149_diagnostic_risk_policy", lambda _inputs: exact_policy
    )
    preview = build_arch149_preview(inputs, observation)

    assert preview.status == "HYPOTHETICAL_ONLY"
    assert preview.risk_status == "A149_SYNTHETIC_DIAGNOSTIC_ONLY"
    assert tuple(
        Decimal(leg.quantity) for leg in preview.legs if leg.side == "BUY"
    ) == (Decimal(1729),)
    assert any(
        "exposure are 95% and 95% of $1820 projected net equity" in reason
        for reason in preview.risk_reasons
    )
    assert any("minimum cash reserve $91" in reason for reason in preview.risk_reasons)
    assert any("remaining cash is $91" in reason for reason in preview.risk_reasons)

    monkeypatch.setattr(
        arch149_demo,
        "_a149_diagnostic_risk_policy",
        lambda _inputs: replace(
            exact_policy, maximum_position_weight=Decimal("0.9499")
        ),
    )
    position_block = build_arch149_preview(inputs, observation)
    assert position_block.risk_status == "BLOCKED_A149_PROJECTED_EXPOSURE_LIMIT"
    assert tuple(
        Decimal(leg.quantity) for leg in position_block.legs if leg.side == "BUY"
    ) == (Decimal(1729),)

    monkeypatch.setattr(
        arch149_demo,
        "_a149_diagnostic_risk_policy",
        lambda _inputs: replace(
            exact_policy, minimum_cash_reserve_weight=Decimal("0.0501")
        ),
    )
    reserve_block = build_arch149_preview(inputs, observation)
    assert reserve_block.risk_status == "BLOCKED_A149_CASH_RESERVE"
    assert tuple(
        Decimal(leg.quantity) for leg in reserve_block.legs if leg.side == "BUY"
    ) == (Decimal(1729),)


def test_arch149_cost_aware_whole_share_boundary_preserves_completed_sell(
    _switch_inputs,
):
    inputs = _switch_inputs
    base_prices = tuple((symbol, Decimal("100")) for symbol in UNIVERSE)
    inputs = replace(inputs, next_open_prices=base_prices)
    observation = Arch149DemoObservationSource(inputs).observe()
    generated_observation = observation
    old = observation.positions[0]
    observation = replace(
        observation,
        positions=(
            replace(
                old,
                quantity=Decimal(2),
                available_to_sell=Decimal(2),
                average_cost=Decimal(100),
                current_price=Decimal(100),
            ),
        ),
        cash=Decimal("11.5"),
        buying_power=Decimal("11.5"),
        unleveraged_buying_power=Decimal("11.5"),
        broker_reported_equity=Decimal("211.5"),
        broker_reported_position_value=Decimal(200),
    )

    base_preview = build_arch149_preview(inputs, observation)
    assert tuple(leg.side for leg in base_preview.legs) == ("SELL", "BUY")
    sell, buy = base_preview.legs
    assert Decimal(sell.reference_price) == Decimal(100)
    assert Decimal(sell.estimated_fill_price) == Decimal("99.95")
    assert Decimal(buy.reference_price) == Decimal(100)
    assert Decimal(buy.estimated_fill_price) == Decimal("100.05")
    assert buy.estimated_commission == canonical_decimal(BASE_COSTS.commission)
    assert buy.cost_case == "BASE"
    assert Decimal(buy.quantity) == Decimal(1)
    assert any(
        "Cash before BUY is $210.4" in reason
        and "estimated BUY execution cost including commission is $1.05" in reason
        and "slippage $0.05 plus commission $1" in reason
        and "remaining cash is $109.35" in reason
        for reason in base_preview.risk_reasons
    )
    assert any(
        "Position value uses the conservative raw next-session OPEN: $100" in reason
        and "$209.35 projected net equity" in reason
        for reason in base_preview.risk_reasons
    )

    with localcontext() as decimal_context:
        decimal_context.prec = 4
        constrained_observation = Arch149DemoObservationSource(inputs).observe()
        constrained_preview = build_arch149_preview(inputs, observation)
    assert constrained_observation.cash == generated_observation.cash
    assert (
        constrained_observation.broker_reported_equity
        == generated_observation.broker_reported_equity
    )
    assert constrained_preview.legs == base_preview.legs
    gross_equity_quantity = int(
        (Decimal("211.5") * ALLOCATION / Decimal(100)).to_integral_value(
            rounding=ROUND_FLOOR
        )
    )
    assert gross_equity_quantity == 2

    stress_inputs = replace(inputs, costs=STRESS_COSTS, cost_case="STRESS")
    stress = build_arch149_preview(stress_inputs, observation)
    stress_sell, stress_buy = stress.legs
    assert Decimal(stress_sell.estimated_fill_price) == Decimal("99.9")
    assert Decimal(stress_buy.estimated_fill_price) == Decimal("100.1")
    assert stress_buy.cost_case == "STRESS"
    assert Decimal(stress_buy.quantity) == Decimal(1)

    one_share = replace(
        observation.positions[0],
        quantity=Decimal(1),
        available_to_sell=Decimal(1),
    )
    low_cash = replace(
        observation,
        positions=(one_share,),
        cash=Decimal(0),
        buying_power=Decimal(0),
        unleveraged_buying_power=Decimal(0),
        broker_reported_equity=Decimal(100),
        broker_reported_position_value=Decimal(100),
    )
    sell_only = build_arch149_preview(inputs, low_cash)
    assert sell_only.status == "SELL_ONLY_INSUFFICIENT_TARGET_SHARES"
    assert tuple(leg.side for leg in sell_only.legs) == ("SELL",)
    assert Decimal(sell_only.legs[0].quantity) == Decimal(1)
