from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from trading_bot.domain import Symbol
from trading_bot.market_data import Timeframe
from trading_bot.portfolio.mean_cvar import (
    MeanCvarOptimizationParameters,
    MeanCvarOptimizationRequest,
    MeanCvarOptimizationResult,
)
from trading_bot.portfolio.models import (
    AllocationSource,
    ExpectedReturn,
    ForecastHorizon,
    OptimizationStatus,
    PortfolioConstraints,
    PortfolioOptimizationRequest,
    PortfolioOptimizationResult,
    PortfolioPositionState,
    PortfolioState,
    TargetAllocation,
    TargetPortfolio,
)
from trading_bot.portfolio.scenarios import ReturnScenario, ReturnScenarioSet
from trading_bot.portfolio_manager.ai_strategy import (
    AIResearchStrategy,
    BenchmarkAdjustmentBasis,
    FakeStructuredProposalProvider,
    QualifiedBenchmarkEvidence,
    StructuredStrategyProposal,
    build_explicit_target,
    optimize_target_from_mean_cvar,
)
from trading_bot.portfolio_manager.decision import Action
from trading_bot.portfolio_manager.research_catalog import (
    AdjustmentBasis,
    CatalogEntry,
    EntryKind,
    EvidenceBasis,
    ResearchCatalog,
    ValueKind,
    ValueSpec,
)
from trading_bot.portfolio_manager.research_evidence import (
    AvailabilityReason,
    AvailabilityStatus,
    EvidenceGraph,
    EvidenceOutcome,
    EvidenceSubject,
    EvidenceTimeframe,
    EvidenceTimeframeKind,
    SnapshotMode,
    SourceFact,
)
from trading_bot.portfolio_manager.research_snapshot import (
    MembershipBinding,
    ResearchSnapshot,
    SnapshotSlotRequest,
)
from trading_bot.portfolio_manager.risk import (
    RiskDisposition,
    RiskPolicy,
    evaluate_recommendations,
)

from .conftest import make_observation, make_position

CUTOFF = datetime(2026, 11, 26, 20, tzinfo=UTC)
BEFORE = CUTOFF - timedelta(hours=1)


def _snapshot(
    *, observation=None, available: bool = True
) -> tuple[ResearchSnapshot, UUID | None, CatalogEntry, EvidenceSubject]:
    membership_entry = CatalogEntry(
        "v1",
        "raw.classification.membership",
        "1",
        "membership",
        EntryKind.RAW,
        value_spec=ValueSpec(ValueKind.IDENTIFIER_VECTOR),
        basis=EvidenceBasis("PIT", data_basis="synthetic"),
    )
    score_entry = CatalogEntry(
        "v1",
        "raw.benchmark.total_return",
        "1",
        "benchmark",
        EntryKind.RAW,
        value_spec=ValueSpec(ValueKind.DECIMAL, "score"),
        basis=EvidenceBasis(
            "XNYS", AdjustmentBasis.TOTAL_RETURN, data_basis="synthetic"
        ),
    )
    membership_subject = EvidenceSubject(scope="benchmark", security_id="universe-v1")
    symbol_subject = EvidenceSubject(scope="benchmark", security_id="SPY")
    membership = SourceFact(
        membership_entry,
        membership_subject,
        "SYNTHETIC_MEMBERSHIP",
        "v1",
        EvidenceOutcome(AvailabilityStatus.AVAILABLE, ("SPY",)),
        EvidenceTimeframe(EvidenceTimeframeKind.INSTANT, BEFORE),
        BEFORE,
        BEFORE,
        BEFORE,
        source_record_id="membership-v1",
        source_content_digest="membership-digest-v1",
    )
    score = SourceFact(
        score_entry,
        symbol_subject,
        "SYNTHETIC_SCORE",
        "v1",
        EvidenceOutcome(
            AvailabilityStatus.AVAILABLE,
            Decimal("0.12"),
        )
        if available
        else EvidenceOutcome(
            AvailabilityStatus.MISSING,
            reasons=(AvailabilityReason.MISSING_REQUIRED_INPUT,),
        ),
        EvidenceTimeframe(EvidenceTimeframeKind.SESSION, BEFORE, BEFORE),
        BEFORE if available else None,
        BEFORE if available else None,
        BEFORE,
        source_record_id="score-v1",
        source_content_digest="score-digest-v1",
    )
    catalog = ResearchCatalog("v1", (membership_entry, score_entry))
    graph = EvidenceGraph(catalog, (membership, score))
    snapshot = ResearchSnapshot.admit(
        graph=graph,
        decision_cutoff=CUTOFF,
        mode=SnapshotMode.OPERATIONAL,
        universe=("SPY",),
        membership=MembershipBinding(
            membership_entry,
            membership_subject,
            membership.evidence_id,
            "v1",
            BEFORE,
            ("SPY",),
        ),
        slots=(
            SnapshotSlotRequest(
                score_entry,
                symbol_subject,
                evidence_id=score.evidence_id,
            )
            if available
            else SnapshotSlotRequest(
                score_entry,
                symbol_subject,
                missing_outcome=score.outcome,
            ),
        ),
        portfolio_observation=observation,
    )
    return (
        snapshot,
        score.evidence_id if available else None,
        score_entry,
        symbol_subject,
    )


def test_fake_structured_strategy_emits_snapshot_bound_decision_and_benchmark_context():
    observation = make_observation((make_position("SPY", price="100"),), cash="9000")
    snapshot, evidence_id, benchmark_entry, benchmark_subject = _snapshot(
        observation=observation
    )
    assert evidence_id is not None
    provider = FakeStructuredProposalProvider(
        (
            StructuredStrategyProposal(
                Symbol("SPY"),
                Action.HOLD,
                None,
                "Explicit synthetic evidence is neutral; retain the holding.",
                (evidence_id,),
                expected_return=Decimal("0.01"),
            ),
        )
    )
    benchmark = QualifiedBenchmarkEvidence(
        snapshot.snapshot_id,
        benchmark_entry,
        benchmark_subject,
        "S&P 500",
        BenchmarkAdjustmentBasis.TOTAL_RETURN,
        (evidence_id,),
        BEFORE,
        CUTOFF,
        CUTOFF,
        return_value=Decimal("0.12"),
        source_version="synthetic-sp500-v1",
    )
    first = AIResearchStrategy(provider).evaluate(
        snapshot, observation=observation, benchmark=benchmark
    )
    second = AIResearchStrategy(provider).evaluate(
        snapshot, observation=observation, benchmark=benchmark
    )
    assert first.decision_batch.recommendations[0].action is Action.HOLD
    assert (
        first.decision_batch.recommendations[0].portfolio_snapshot_id
        == observation.snapshot_id
    )
    assert first.research_snapshot_id == snapshot.snapshot_id
    assert (
        first.decision_batch.recommendations[0].account_fingerprint
        == observation.account_fingerprint
    )
    assert first.evaluation_id == second.evaluation_id
    assert first.benchmark is benchmark
    assert any(
        item.code == "FAKE_STRUCTURED_PROPOSAL"
        for item in first.recommendations[0].diagnostics
    )
    assert "outperformance" not in first.recommendations[0].rationale.casefold()


def test_unavailable_or_unbound_snapshot_evidence_never_becomes_a_recommendation():
    observation = make_observation((make_position("SPY"),), cash="9000")
    snapshot, _, _, _ = _snapshot(observation=observation, available=False)
    fake_id = UUID("00000000-0000-0000-0000-000000000001")
    provider = FakeStructuredProposalProvider(
        (
            StructuredStrategyProposal(
                Symbol("SPY"),
                Action.BUY,
                Decimal("2"),
                "Do not use missing data.",
                (fake_id,),
            ),
        )
    )
    result = AIResearchStrategy(provider).evaluate(snapshot, observation=observation)
    assert not result.recommendations
    assert result.decision_batch.unavailable[0].code == "EVIDENCE_NOT_ADMITTED"


def test_missing_observation_emits_no_account_bound_recommendation():
    snapshot, evidence_id, _, _ = _snapshot()
    assert evidence_id is not None
    provider = FakeStructuredProposalProvider(
        (
            StructuredStrategyProposal(
                Symbol("SPY"),
                Action.BUY,
                Decimal("1"),
                "Synthetic proposal.",
                (evidence_id,),
            ),
        )
    )
    result = AIResearchStrategy(provider).evaluate(snapshot)
    assert not result.recommendations
    assert result.decision_batch.account_fingerprint is None
    assert (
        result.decision_batch.unavailable[0].code == "PORTFOLIO_OBSERVATION_UNAVAILABLE"
    )


def test_buy_recommendation_remains_blocked_by_independent_risk_without_price():
    observation = make_observation((make_position("SPY", quantity="1"),), cash="9000")
    snapshot, evidence_id, _, _ = _snapshot(observation=observation)
    assert evidence_id is not None
    result = AIResearchStrategy(
        FakeStructuredProposalProvider(
            (
                StructuredStrategyProposal(
                    Symbol("SPY"),
                    Action.BUY,
                    Decimal("2"),
                    "Synthetic buy proposal for risk-boundary testing.",
                    (evidence_id,),
                ),
            )
        )
    ).evaluate(snapshot, observation=observation)
    risk = evaluate_recommendations(
        observation,
        result.research_input,
        result.decision_batch,
        RiskPolicy(),
        decision_at=CUTOFF,
    )
    assert risk[0].disposition is RiskDisposition.PREVIEW_APPROVED
    assert risk[0].estimated_commission == Decimal("1")
    assert risk[0].estimated_slippage == Decimal("0.05")
    assert risk[0].preview_only is True
    assert risk[0].dispatch_authorized is False


def test_benchmark_requires_exact_sp500_total_return_basis():
    benchmark_entry = CatalogEntry(
        "v1",
        "raw.benchmark.total_return",
        "1",
        "benchmark",
        EntryKind.RAW,
        value_spec=ValueSpec(ValueKind.DECIMAL, "return"),
        basis=EvidenceBasis("XNYS", AdjustmentBasis.TOTAL_RETURN),
    )
    benchmark_subject = EvidenceSubject(scope="benchmark", security_id="SPY")
    with pytest.raises(ValueError, match="S&P 500"):
        QualifiedBenchmarkEvidence(
            UUID(int=1),
            benchmark_entry,
            benchmark_subject,
            "S&P 500 PRICE",
            "TOTAL_RETURN",
            (UUID(int=1),),
            BEFORE,
            CUTOFF,
            CUTOFF,
        )
    with pytest.raises(ValueError, match="TOTAL_RETURN"):
        QualifiedBenchmarkEvidence(
            UUID(int=1),
            benchmark_entry,
            benchmark_subject,
            "S&P 500",
            "SPLIT_ONLY",
            (UUID(int=1),),
            BEFORE,
            CUTOFF,
            CUTOFF,
        )


def test_explicit_target_uses_existing_target_boundary_and_constraints():
    observation = make_observation(
        (make_position("SPY", price="100"), make_position("QQQ", price="50")),
        cash="5000",
    )
    snapshot, _, _, _ = _snapshot(observation=observation)
    state = PortfolioState(
        observation.observed_at,
        (
            PortfolioPositionState(
                Symbol("SPY"), Decimal("1"), Decimal("90"), Decimal("100")
            ),
            PortfolioPositionState(
                Symbol("QQQ"), Decimal("1"), Decimal("45"), Decimal("50")
            ),
        ),
        Decimal("5000"),
        Decimal("5150"),
    )
    target = build_explicit_target(
        snapshot,
        state,
        {Symbol("SPY"): Decimal("0.4"), Symbol("QQQ"): Decimal("0.4")},
        cash_weight=Decimal("0.2"),
        constraints=PortfolioConstraints(maximum_position_weight=Decimal("0.5")),
    )
    assert target.symbols == state.symbols
    assert target.cash_weight == Decimal("0.2")
    assert target.metadata[0].value == str(snapshot.snapshot_id)
    assert target.source_name == "PM_AI_STRUCTURED_STRATEGY"


def test_target_rejects_missing_state_symbols_instead_of_inventing_weights():
    observation = make_observation((make_position("SPY", price="100"),), cash="9000")
    snapshot, _, _, _ = _snapshot(observation=observation)
    state = PortfolioState(
        observation.observed_at,
        (
            PortfolioPositionState(
                Symbol("SPY"), Decimal("1"), Decimal("90"), Decimal("100")
            ),
        ),
        Decimal("9000"),
        Decimal("9100"),
    )
    with pytest.raises(ValueError, match="exact state universe"):
        build_explicit_target(snapshot, state, {}, cash_weight=Decimal("1"))


def test_mean_cvar_adapter_certifies_existing_target_and_account_state():
    observation = make_observation((make_position("SPY", price="100"),), cash="9000")
    snapshot, _, _, _ = _snapshot(observation=observation)
    state = PortfolioState(
        observation.observed_at,
        (
            PortfolioPositionState(
                Symbol("SPY"), Decimal("1"), Decimal("90"), Decimal("100")
            ),
        ),
        Decimal("9000"),
        Decimal("9100"),
    )
    horizon = ForecastHorizon(1, Timeframe.DAY_1)
    base = PortfolioOptimizationRequest(
        UUID(int=300),
        state,
        PortfolioConstraints(),
        (ExpectedReturn(Symbol("SPY"), Decimal("0.01")),),
        horizon,
        Decimal("1"),
    )
    scenarios = ReturnScenarioSet(
        UUID(int=301),
        state.as_of,
        horizon,
        (Symbol("SPY"),),
        (ReturnScenario(UUID(int=302), (Decimal("0.01"),), Decimal("1")),),
    )
    request = MeanCvarOptimizationRequest(
        base,
        scenarios,
        MeanCvarOptimizationParameters(Decimal("0.75")),
    )

    class _FakeOptimizer:
        def optimize(self, supplied):
            target = TargetPortfolio(
                UUID(int=303),
                state.as_of,
                (TargetAllocation(Symbol("SPY"), Decimal("0.8")),),
                Decimal("0.2"),
                AllocationSource.OPTIMIZER,
                "FAKE_MEAN_CVAR",
            )
            portfolio_result = PortfolioOptimizationResult(
                UUID(int=304),
                supplied.base_request,
                OptimizationStatus.OPTIMAL,
                "FAKE_MEAN_CVAR",
                target,
                Decimal("0"),
            )
            return MeanCvarOptimizationResult(
                supplied,
                portfolio_result,
                Decimal("0.01"),
                Decimal("0.02"),
            )

    result = optimize_target_from_mean_cvar(
        snapshot,
        request,
        _FakeOptimizer(),
        observation=observation,
    )
    assert result.target.source is AllocationSource.OPTIMIZER
    assert result.target.source_name == "FAKE_MEAN_CVAR"
    assert result.target.allocations[0].weight == Decimal("0.8")

    mismatched = make_observation((make_position("SPY", price="101"),), cash="9000")
    with pytest.raises(ValueError, match="exact snapshot portfolio context"):
        optimize_target_from_mean_cvar(
            snapshot,
            request,
            _FakeOptimizer(),
            observation=mismatched,
        )
