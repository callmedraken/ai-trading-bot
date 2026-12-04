"""Synthetic-only A149 strategy composition for the Portfolio Manager.

The operational fixture runs the accepted Architecture 149 replay over the
existing generated 2016-2023 history, adapts one dated target, admits its
synthetic score facts to a PM research snapshot, and composes account-aware
recommendations through the existing PM risk and preview planner.  It has no
provider, credential, file-input, account, order, or live-trading capability.

The completed-years V2 confirmation evaluator is exposed as a separate
synthetic in-memory orchestration boundary.  Its classification is candidate
screening only.  No exact approved real-input packet or independent source
custody verifier exists in this module, so real confirmation remains
unavailable.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal, localcontext
from enum import StrEnum
from functools import lru_cache
from typing import Final
from uuid import UUID
from zoneinfo import ZoneInfo

from trading_bot.domain import Bar, Symbol
from trading_bot.domain._validation import normalize_utc
from trading_bot.experiments.arch149_monthly_defensive_rotation import (
    CASH,
    STRATEGY_ID,
    MonthlyTarget,
    TargetResolution,
    monthly_rotation_identity,
    replay_monthly_defensive_rotation,
)
from trading_bot.experiments.arch149_monthly_defensive_rotation_confirmation import (
    CONFIRMATION_END,
    CONFIRMATION_START,
    ConfirmationClassification,
    ConfirmationDataset,
    ConfirmationEvidenceReport,
    evaluate_monthly_defensive_rotation_confirmation,
)
from trading_bot.experiments.filtered_trend_campaign import (
    ALLOCATION,
    BASE_COSTS,
    CONTEXT,
)
from trading_bot.experiments.filtered_trend_data import (
    UNIVERSE,
    MultiAssetDataset,
)
from trading_bot.portfolio_manager.ai_strategy import (
    AIResearchStrategy,
    FakeStructuredProposalProvider,
    StructuredStrategyProposal,
)
from trading_bot.portfolio_manager.application_service import (
    PipelineEvaluation,
)
from trading_bot.portfolio_manager.arch149_adapter import (
    Arch149EvidenceStatus,
    Arch149SignalBatch,
    adapt_arch149_replay,
)
from trading_bot.portfolio_manager.arch149_demo import (
    synthetic_arch149_dataset,
)
from trading_bot.portfolio_manager.arch149_market_inputs import (
    MarketInputBinding,
    MarketInputPanel,
    MarketInputSeries,
    bind_synthetic_session_shape,
)
from trading_bot.portfolio_manager.decision import (
    Action,
    MarketSignal,
)
from trading_bot.portfolio_manager.decision_composition import (
    DecisionCompositionPipeline,
    DecisionCompositionResult,
    InjectedDirective,
    InjectedDirectiveAction,
)
from trading_bot.portfolio_manager.historical_research import (
    HistoricalPriceBasis,
)
from trading_bot.portfolio_manager.market_data import XNYS_REGULAR_CLOSE_LOCAL
from trading_bot.portfolio_manager.models import (
    ObservationCoverage,
    ObservationProvenance,
    OrderCoverage,
    PortfolioObservation,
    PositionObservation,
    PositionType,
    canonical_decimal,
)
from trading_bot.portfolio_manager.research_catalog import (
    CatalogEntry,
    EntryKind,
    EvidenceBasis,
    ResearchCatalog,
    ValueKind,
    ValueSpec,
)
from trading_bot.portfolio_manager.research_evidence import (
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
from trading_bot.portfolio_manager.risk import RiskPolicy
from trading_bot.portfolio_manager.synthetic_demo import synthetic_account_binding

_NEW_YORK = ZoneInfo("America/New_York")
_SYNTHETIC_EQUITY: Final = Decimal("100000")
_PM_STRATEGY_VERSION: Final = "PM_OPERATIONAL_SYNTHETIC_ADAPTER_V1"
_PM_RESEARCH_CATALOG_VERSION: Final = "pm-operational-a149-synthetic-v1"
_SCORE_ENTRY_KEY: Final = "raw.arch149.monthly_momentum_score"
_MEMBERSHIP_ENTRY_KEY: Final = "raw.arch149.frozen_universe"
_WARMUP_IDENTITY: Final = "d5aa8ed7-b5cd-53a3-8671-5370f976e8e3"
_WARMUP_SHA256: Final = (
    "ebe1839d510db0f24f58f9ebe02b7efb09221d4b8c06c23122f84912c3225214"
)
_PRODUCTION_UNAVAILABLE: Final = "UNAVAILABLE_EXACT_APPROVED_PACKET_REQUIRED"
_SIZING_POLICY: Final = (
    "Synthetic whole-share target is capped at the lesser of frozen A149 95% "
    "replay allocation and unchanged PM maximum-position weight 25%; this is "
    "a capped PM fixture and does not reproduce A149 replay sizing."
)


class OperationalStrategyError(ValueError):
    """A synthetic A149 target or PM operational fixture is invalid."""


class ConfirmationRunStatus(StrEnum):
    """Candidate screening disposition, distinct from production approval."""

    UNAVAILABLE = "UNAVAILABLE"
    ACCEPTED_CANDIDATE_ONLY = "ACCEPTED_CANDIDATE_ONLY"
    REJECTED = "REJECTED"


class ProductionAvailability(StrEnum):
    """Real-input production availability until a reviewed packet exists."""

    UNAVAILABLE_EXACT_APPROVED_PACKET_REQUIRED = (
        "UNAVAILABLE_EXACT_APPROVED_PACKET_REQUIRED"
    )


@dataclass(frozen=True, slots=True)
class ConfirmationResearchResult:
    """Deterministic V2 report wrapper with a permanently separate ceiling."""

    status: ConfirmationRunStatus
    reason: str
    evidence_report: ConfirmationEvidenceReport | None = None
    production_availability: ProductionAvailability = (
        ProductionAvailability.UNAVAILABLE_EXACT_APPROVED_PACKET_REQUIRED
    )

    def __post_init__(self) -> None:
        if not isinstance(self.status, ConfirmationRunStatus):
            raise TypeError("status must be ConfirmationRunStatus")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError("reason must be nonblank")
        if not isinstance(self.production_availability, ProductionAvailability):
            raise TypeError("production_availability must be ProductionAvailability")
        if (
            self.production_availability
            is not ProductionAvailability.UNAVAILABLE_EXACT_APPROVED_PACKET_REQUIRED
        ):
            raise ValueError("this source path cannot enable production data")
        if self.evidence_report is None:
            if self.status is not ConfirmationRunStatus.UNAVAILABLE:
                raise ValueError("a classified result requires an evidence report")
        else:
            if type(self.evidence_report) is not ConfirmationEvidenceReport:
                raise TypeError("evidence_report must be ConfirmationEvidenceReport")
            expected = (
                ConfirmationRunStatus.ACCEPTED_CANDIDATE_ONLY
                if self.evidence_report.classification
                is ConfirmationClassification.CONFIRMATION_CANDIDATE_ONLY
                else ConfirmationRunStatus.REJECTED
            )
            if self.status is not expected:
                raise ValueError("status differs from frozen V2 classification")

    @property
    def operating_approval(self) -> bool:
        """V2 candidate classification never grants operating approval."""

        return False

    def to_dict(self) -> dict[str, object]:
        comparison_binding = (
            None
            if self.evidence_report is None
            else self.evidence_report.input_bindings[1]
        )
        return {
            "schema": "pm-operational-confirmation-result/v1",
            "status": self.status.value,
            "reason": self.reason,
            "classification": (
                None
                if self.evidence_report is None
                else self.evidence_report.classification.value
            ),
            "evidence_report": (
                None if self.evidence_report is None else self.evidence_report.to_dict()
            ),
            "required_warmup": {
                "dataset_identity": _WARMUP_IDENTITY,
                "sha256": _WARMUP_SHA256,
            },
            "confirmation_interval": {
                "start": CONFIRMATION_START.isoformat(),
                "end_exclusive": CONFIRMATION_END.isoformat(),
            },
            "descriptive_benchmarks": {
                "SPY_QQQ": {
                    "status": (
                        "UNAVAILABLE_NO_ADMITTED_CONFIRMATION_DIGEST"
                        if comparison_binding is None
                        else "DESCRIPTIVE_ONLY_BOUND_TO_CONFIRMATION_INPUT"
                    ),
                    "input_dataset_identity": (
                        None
                        if comparison_binding is None
                        else comparison_binding.dataset_identity
                    ),
                    "input_sha256": (
                        None
                        if comparison_binding is None
                        else comparison_binding.sha256
                    ),
                    "start": CONFIRMATION_START.isoformat(),
                    "end_exclusive": CONFIRMATION_END.isoformat(),
                },
                "SPTR": {
                    "status": "UNAVAILABLE_INDEPENDENT_CUSTODY_AND_APPROVAL_REQUIRED"
                },
            },
            "production_availability": self.production_availability.value,
            "operating_approval": False,
            "source_acquisition_count": 0,
            "provider_request_count": 0,
            "broker_effect_count": 0,
            "real_order_count": 0,
        }

    def to_json(self) -> str:
        return json.dumps(
            self.to_dict(),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )


def evaluate_synthetic_confirmation(
    warmup_dataset: MultiAssetDataset | None,
    confirmation_dataset: ConfirmationDataset | None,
    *,
    source_head: str,
    source_tree: str,
) -> ConfirmationResearchResult:
    """Evaluate already-held in-memory inputs through the unchanged A149 V2 evaluator.

    This function never opens input paths or acquires data.  The warmup must
    pass the evaluator's original immutable A147 identity and SHA checks; this
    wrapper does not substitute a caller-provided eligibility flag or
    reassign the pinned warmup identity.
    """

    if warmup_dataset is None or confirmation_dataset is None:
        return ConfirmationResearchResult(
            ConfirmationRunStatus.UNAVAILABLE,
            "Exact immutable warmup and complete 2024-2025 confirmation "
            "inputs are required.",
        )
    try:
        report = evaluate_monthly_defensive_rotation_confirmation(
            warmup_dataset,
            confirmation_dataset,
            source_head=source_head,
            source_tree=source_tree,
        )
    except (TypeError, ValueError) as error:
        # Keep the report deterministic while avoiding raw input/error content.
        return ConfirmationResearchResult(
            ConfirmationRunStatus.UNAVAILABLE,
            f"Exact V2 input admission failed: {type(error).__name__}.",
        )
    status = (
        ConfirmationRunStatus.ACCEPTED_CANDIDATE_ONLY
        if report.classification
        is ConfirmationClassification.CONFIRMATION_CANDIDATE_ONLY
        else ConfirmationRunStatus.REJECTED
    )
    return ConfirmationResearchResult(
        status,
        "Frozen V2 candidate screen completed; this classification is not "
        "operating approval.",
        report,
    )


def unavailable_confirmation_result() -> ConfirmationResearchResult:
    """Return the source-only CLI state without reading local or provider data."""

    return ConfirmationResearchResult(
        ConfirmationRunStatus.UNAVAILABLE,
        "No independently approved exact input packet or custody verifier is "
        "available; no confirmation data was opened.",
    )


@dataclass(frozen=True, slots=True)
class ResearchLineage:
    """Typed proposal-to-decision provenance safe for serialized PM audit."""

    status: str
    evidence_status: str
    source_kind: str
    strategy_id: str
    source_replay_id: str
    target_sequence_identity: str
    target_identity: str
    signal_date: date
    effective_session: date
    target_symbol: str
    ranked_scores: tuple[tuple[str, str], ...]
    snapshot_admission_status: str
    market_input_binding_id: str
    market_input_session: date
    proposal_ids: tuple[str, ...]
    evaluation_id: str
    research_snapshot_id: str
    research_decision_batch_id: str
    decision_batch_id: str
    decision_composition_id: str
    confirmation_report_id: str | None
    confirmation_classification: str | None
    sizing_policy: str
    order_authority: bool = False
    production_status: str = _PRODUCTION_UNAVAILABLE

    def __post_init__(self) -> None:
        for name in (
            "status",
            "evidence_status",
            "source_kind",
            "strategy_id",
            "source_replay_id",
            "target_sequence_identity",
            "target_identity",
            "snapshot_admission_status",
            "market_input_binding_id",
            "evaluation_id",
            "research_snapshot_id",
            "research_decision_batch_id",
            "decision_batch_id",
            "decision_composition_id",
            "sizing_policy",
            "production_status",
        ):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be nonblank")
        if self.status != "SYNTHETIC_CANDIDATE_ONLY":
            raise ValueError("operational fixture status is synthetic candidate-only")
        if self.evidence_status != Arch149EvidenceStatus.UNADMITTED.value:
            raise ValueError("Arch149 replay facts remain UNADMITTED")
        if self.snapshot_admission_status != "ADMITTED_SYNTHETIC_FIXTURE":
            raise ValueError("PM snapshot admission must remain synthetic-only")
        if self.source_kind != "SYNTHETIC_IN_MEMORY_A149_REPLAY":
            raise ValueError("source kind must remain synthetic in-memory replay")
        if self.production_status != _PRODUCTION_UNAVAILABLE:
            raise ValueError("operational lineage cannot qualify real production data")
        if self.order_authority is not False:
            raise ValueError("research lineage cannot grant order authority")
        if (
            type(self.signal_date) is not date
            or type(self.effective_session) is not date
        ):
            raise TypeError("signal and effective session must be dates")
        if type(self.market_input_session) is not date:
            raise TypeError("market_input_session must be a date")
        if self.effective_session <= self.signal_date:
            raise ValueError("effective session must follow the signal date")
        if self.market_input_session != self.effective_session:
            raise ValueError("market input must bind the target effective session")
        if not isinstance(self.target_symbol, str) or not self.target_symbol.strip():
            raise ValueError("target_symbol must be nonblank")
        scores = tuple(self.ranked_scores)
        if scores != tuple(
            sorted(
                scores, key=lambda item: (-Decimal(item[1]), UNIVERSE.index(item[0]))
            )
        ):
            raise ValueError("ranked_scores must retain the frozen A149 ordering")
        if any(symbol not in UNIVERSE for symbol, _ in scores):
            raise ValueError("ranked_scores must use the frozen universe")
        object.__setattr__(self, "ranked_scores", scores)
        proposals = tuple(self.proposal_ids)
        if not proposals or any(
            not isinstance(item, str) or not item for item in proposals
        ):
            raise ValueError("proposal_ids must be nonempty string IDs")
        object.__setattr__(self, "proposal_ids", proposals)
        for name in ("confirmation_report_id", "confirmation_classification"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"{name} must be nonblank or None")

    def to_dict(self) -> dict[str, object]:
        return {
            "schema": "pm-operational-research-lineage/v1",
            "status": self.status,
            "evidence_status": self.evidence_status,
            "source_kind": self.source_kind,
            "strategy_id": self.strategy_id,
            "source_replay_id": self.source_replay_id,
            "target_sequence_identity": self.target_sequence_identity,
            "target_identity": self.target_identity,
            "signal_date": self.signal_date.isoformat(),
            "effective_session": self.effective_session.isoformat(),
            "target_symbol": self.target_symbol,
            "ranked_scores": [
                {"symbol": symbol, "score": score}
                for symbol, score in self.ranked_scores
            ],
            "snapshot_admission_status": self.snapshot_admission_status,
            "market_input_binding_id": self.market_input_binding_id,
            "market_input_session": self.market_input_session.isoformat(),
            "proposal_ids": list(self.proposal_ids),
            "evaluation_id": self.evaluation_id,
            "research_snapshot_id": self.research_snapshot_id,
            "research_decision_batch_id": self.research_decision_batch_id,
            "decision_batch_id": self.decision_batch_id,
            "decision_composition_id": self.decision_composition_id,
            "confirmation_report_id": self.confirmation_report_id,
            "confirmation_classification": self.confirmation_classification,
            "sizing_policy": self.sizing_policy,
            "order_authority": False,
            "production_status": self.production_status,
        }


@dataclass(frozen=True, slots=True)
class SyntheticA149OperationalFixture:
    """One generated A149 target, matching one-session panel, and fake account."""

    market_binding: MarketInputBinding
    signal_batch: Arch149SignalBatch
    target: MonthlyTarget
    session_date: date
    session_close: datetime
    target_quantity: Decimal
    observation: PortfolioObservation
    pipeline: A149OperationalStrategyPipeline

    def __post_init__(self) -> None:
        if type(self.market_binding) is not MarketInputBinding:
            raise TypeError("market_binding must be MarketInputBinding")
        if type(self.signal_batch) is not Arch149SignalBatch:
            raise TypeError("signal_batch must be Arch149SignalBatch")
        if type(self.target) is not MonthlyTarget:
            raise TypeError("target must be MonthlyTarget")
        if (
            type(self.session_date) is not date
            or self.session_date != self.target.next_session
        ):
            raise ValueError(
                "fixture session must be the target's next qualified session"
            )
        if type(
            self.session_close
        ) is not datetime or self.session_close != _session_close(self.session_date):
            raise ValueError(
                "session_close must equal the published XNYS 16:00 ET close"
            )
        if type(self.target_quantity) is not Decimal or self.target_quantity < 0:
            raise TypeError("target_quantity must be a nonnegative Decimal")
        if type(self.observation) is not PortfolioObservation:
            raise TypeError("observation must be PortfolioObservation")
        if not isinstance(self.pipeline, A149OperationalStrategyPipeline):
            raise TypeError("pipeline must be A149OperationalStrategyPipeline")
        if self.market_binding.signal_panel.sessions != (self.session_date,):
            raise ValueError("market binding must cover exactly the target session")
        if self.pipeline.target.identity != self.target.identity:
            raise ValueError("pipeline target differs from fixture target")


@dataclass(frozen=True, slots=True)
class _SyntheticFixtureBase:
    market_binding: MarketInputBinding
    signal_batch: Arch149SignalBatch
    target: MonthlyTarget
    session_date: date
    session_close: datetime
    target_quantity: Decimal
    pipeline: A149OperationalStrategyPipeline


def _session_close(session_date: date) -> datetime:
    return datetime.combine(
        session_date,
        XNYS_REGULAR_CLOSE_LOCAL,
        tzinfo=_NEW_YORK,
    ).astimezone(UTC)


def _whole_share_target(equity: Decimal, price: Decimal) -> Decimal:
    policy = RiskPolicy()
    fraction = min(ALLOCATION, policy.maximum_position_weight)
    with localcontext(CONTEXT):
        return (equity * fraction / price).to_integral_value(rounding=ROUND_FLOOR)


@lru_cache(maxsize=len(UNIVERSE) + 1)
def _synthetic_fixture_base(target_symbol: str | None) -> _SyntheticFixtureBase:
    if target_symbol is not None and target_symbol not in UNIVERSE:
        raise ValueError("target_symbol must be in the frozen A149 universe or None")
    dataset = synthetic_arch149_dataset(target_symbol=target_symbol)
    replay = replay_monthly_defensive_rotation(dataset, costs=BASE_COSTS)
    batch = adapt_arch149_replay(replay)
    executable_targets = tuple(
        item
        for item in batch.targets
        if item.next_session is not None
        and item.resolution is not TargetResolution.MISSING_INPUT
    )
    if not executable_targets:
        raise OperationalStrategyError("generated A149 replay did not resolve a target")
    target = executable_targets[-1]
    if (
        target.resolution is TargetResolution.MISSING_INPUT
        or target.next_session is None
        or target.target not in (*UNIVERSE, CASH)
        or batch.target_for(target.signal_date) != target
    ):
        raise OperationalStrategyError("synthetic target failed frozen replay checks")
    series_by_symbol = {item.symbol: item for item in dataset.datasets}
    bars: list[tuple[Symbol, tuple[Bar, ...]]] = []
    for symbol in UNIVERSE:
        candidates = tuple(
            bar
            for bar in series_by_symbol[symbol].bars
            if bar.timestamp.astimezone(_NEW_YORK).date() == target.next_session
        )
        if len(candidates) != 1:
            raise OperationalStrategyError("target next-session source bar is missing")
        bars.append((Symbol(symbol), candidates))
    signal_panel = MarketInputPanel(
        HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL,
        tuple(MarketInputSeries(symbol, values) for symbol, values in bars),
    )
    execution_panel = MarketInputPanel(
        HistoricalPriceBasis.EXECUTION_RAW,
        tuple(MarketInputSeries(symbol, values) for symbol, values in bars),
    )
    binding = bind_synthetic_session_shape(signal_panel, execution_panel)
    raw_close_by_symbol = {
        series.symbol.value: series.bars[0].close for series in execution_panel.series
    }
    target_quantity = (
        Decimal(0)
        if target.target == CASH
        else _whole_share_target(
            _SYNTHETIC_EQUITY,
            raw_close_by_symbol[target.target],
        )
    )
    pipeline = A149OperationalStrategyPipeline(binding, batch, target)
    return _SyntheticFixtureBase(
        binding,
        batch,
        target,
        target.next_session,
        _session_close(target.next_session),
        target_quantity,
        pipeline,
    )


def _synthetic_observation(
    binding: MarketInputBinding,
    session_close: datetime,
    held_positions: tuple[tuple[str, Decimal], ...],
) -> PortfolioObservation:
    if type(held_positions) is not tuple:
        raise TypeError("held_positions must be an immutable tuple")
    if any(type(item) is not tuple or len(item) != 2 for item in held_positions):
        raise TypeError("held positions must be (symbol, quantity) tuples")
    if len({item[0] for item in held_positions}) != len(held_positions):
        raise ValueError("held position symbols must be unique")
    raw_close = {
        series.symbol.value: series.bars[0].close
        for series in binding.execution_panel.series
    }
    positions: list[PositionObservation] = []
    position_value = Decimal(0)
    for item in held_positions:
        symbol, quantity = item
        if symbol not in UNIVERSE:
            raise ValueError("held position is outside the frozen A149 universe")
        if type(quantity) is not Decimal or not quantity.is_finite() or quantity < 0:
            raise ValueError("held quantity must be a nonnegative finite Decimal")
        if quantity == 0:
            continue
        mark = raw_close[symbol]
        position_value += quantity * mark
        positions.append(
            PositionObservation(
                Symbol(symbol),
                quantity,
                quantity,
                mark,
                mark,
                session_close,
                supported=True,
                position_type=PositionType.LONG,
            )
        )
    cash = _SYNTHETIC_EQUITY - position_value
    if cash < 0:
        raise ValueError("synthetic positions cannot exceed fixture equity")
    account = synthetic_account_binding()
    return PortfolioObservation(
        observed_at=session_close,
        account_fingerprint=account.fingerprint,
        observed_account_fingerprint=account.fingerprint,
        broker_reported_equity=_SYNTHETIC_EQUITY,
        broker_reported_position_value=position_value,
        cash=cash,
        buying_power=cash,
        unleveraged_buying_power=cash,
        positions=tuple(positions),
        orders=(),
        coverage=ObservationCoverage(
            account_bound=True,
            portfolio_complete=True,
            positions_complete=True,
            quotes_complete=True,
            pagination_complete=True,
            order_scope=OrderCoverage.SYNTHETIC_COMPLETE,
        ),
        provenance=ObservationProvenance.SYNTHETIC,
    )


def build_synthetic_a149_operational_fixture(
    *,
    target_symbol: str | None = "SPY",
    held_positions: tuple[tuple[str, Decimal], ...] = (),
) -> SyntheticA149OperationalFixture:
    """Build a deterministic account-aware fixture from the frozen A149 replay.

    ``target_symbol`` shapes generated synthetic returns only; the replay still
    computes the actual monthly target.  ``None`` creates a zero-momentum CASH
    target.  The 25% PM policy cap applies only to this preview fixture and does
    not alter A149's historical 95% whole-share replay contract.
    """

    base = _synthetic_fixture_base(target_symbol)
    observation = _synthetic_observation(
        base.market_binding,
        base.session_close,
        held_positions,
    )
    return SyntheticA149OperationalFixture(
        base.market_binding,
        base.signal_batch,
        base.target,
        base.session_date,
        base.session_close,
        base.target_quantity,
        observation,
        base.pipeline,
    )


def _catalog_entries() -> tuple[CatalogEntry, CatalogEntry]:
    membership = CatalogEntry(
        _PM_RESEARCH_CATALOG_VERSION,
        _MEMBERSHIP_ENTRY_KEY,
        "1",
        "a149-membership",
        EntryKind.RAW,
        value_spec=ValueSpec(ValueKind.IDENTIFIER_VECTOR),
        basis=EvidenceBasis("XNYS", data_basis="synthetic-a149-replay"),
    )
    score = CatalogEntry(
        _PM_RESEARCH_CATALOG_VERSION,
        _SCORE_ENTRY_KEY,
        "1",
        "a149-momentum-score",
        EntryKind.RAW,
        value_spec=ValueSpec(ValueKind.DECIMAL, "fraction"),
        basis=EvidenceBasis(
            "XNYS", data_basis="synthetic-a149-adjusted-month-end-close"
        ),
    )
    return membership, score


def _research_snapshot(
    signal_batch: Arch149SignalBatch,
    target: MonthlyTarget,
    observation: PortfolioObservation,
    decision_at: datetime,
) -> tuple[ResearchSnapshot, tuple[UUID, ...]]:
    stamp = normalize_utc(decision_at, "decision_at")
    signal_close = _session_close(target.signal_date)
    membership_entry, score_entry = _catalog_entries()
    membership_subject = EvidenceSubject(
        scope="a149-universe",
        security_id=signal_batch.target_sequence_identity,
    )
    membership_fact = SourceFact(
        membership_entry,
        membership_subject,
        "SYNTHETIC_A149_REPLAY",
        "monthly-defensive-rotation-v1",
        EvidenceOutcome(AvailabilityStatus.AVAILABLE, UNIVERSE),
        EvidenceTimeframe(EvidenceTimeframeKind.INSTANT, signal_close),
        signal_close,
        signal_close,
        signal_close,
        source_record_id=f"a149-membership:{signal_batch.target_sequence_identity}",
        source_content_digest=hashlib.sha256(
            (
                signal_batch.source_replay_id + signal_batch.target_sequence_identity
            ).encode()
        ).hexdigest(),
    )
    score_facts: list[SourceFact] = []
    score_subjects: list[EvidenceSubject] = []
    for symbol, score in target.ranked_scores:
        subject = EvidenceSubject(symbol=Symbol(symbol), share_class="ETF")
        fact = SourceFact(
            score_entry,
            subject,
            "SYNTHETIC_A149_REPLAY",
            "monthly-defensive-rotation-v1",
            EvidenceOutcome(AvailabilityStatus.AVAILABLE, score),
            EvidenceTimeframe(
                EvidenceTimeframeKind.SESSION,
                signal_close,
                signal_close,
                anchor="MONTH_END_SIGNAL_CLOSE",
            ),
            signal_close,
            signal_close,
            signal_close,
            source_record_id=f"a149-score:{target.identity}:{symbol}",
            source_content_digest=hashlib.sha256(
                f"{target.identity}:{symbol}:{canonical_decimal(score)}".encode()
            ).hexdigest(),
        )
        score_facts.append(fact)
        score_subjects.append(subject)
    graph = EvidenceGraph(
        ResearchCatalog(_PM_RESEARCH_CATALOG_VERSION, (membership_entry, score_entry)),
        (membership_fact, *score_facts),
    )
    snapshot = ResearchSnapshot.admit(
        graph=graph,
        decision_cutoff=stamp,
        mode=SnapshotMode.OPERATIONAL,
        universe=UNIVERSE,
        membership=MembershipBinding(
            membership_entry,
            membership_subject,
            membership_fact.evidence_id,
            membership_fact.source_version,
            signal_close,
            UNIVERSE,
        ),
        slots=tuple(
            SnapshotSlotRequest(score_entry, subject, evidence_id=fact.evidence_id)
            for subject, fact in zip(score_subjects, score_facts, strict=True)
        ),
        portfolio_observation=observation,
    )
    return snapshot, tuple(item.evidence_id for item in score_facts)


def _action_for_proposal(
    action: InjectedDirectiveAction,
) -> Action:
    if action in (InjectedDirectiveAction.SELL, InjectedDirectiveAction.CASH):
        return Action.SELL
    if action is InjectedDirectiveAction.BUY:
        return Action.BUY
    if action is InjectedDirectiveAction.REBALANCE:
        return Action.REBALANCE
    return Action.HOLD


def _directives_for_target(
    target: MonthlyTarget,
    observation: PortfolioObservation,
    binding: MarketInputBinding,
    target_quantity: Decimal,
) -> tuple[InjectedDirective, ...]:
    held = {item.symbol.value: item.quantity for item in observation.positions}
    rationale = (
        f"Frozen {STRATEGY_ID} synthetic target from signal date "
        f"{target.signal_date.isoformat()} is {target.target}; research-only PM "
        "preview, subject to unchanged PM risk checks."
    )
    actions: list[InjectedDirective] = []
    if target.target == CASH:
        return tuple(
            InjectedDirective(Symbol(symbol), InjectedDirectiveAction.CASH, rationale)
            for symbol in UNIVERSE
        )
    raw_close = {
        series.symbol.value: series.bars[0].close
        for series in binding.execution_panel.series
    }
    if target.target not in raw_close:
        raise OperationalStrategyError("A149 target is outside the frozen universe")
    equity = observation.locally_computed_equity
    assert equity is not None  # validated by compose
    target_quantity = min(
        target_quantity, _whole_share_target(equity, raw_close[target.target])
    )
    for symbol in UNIVERSE:
        current = held.get(symbol, Decimal(0))
        if symbol != target.target:
            action = (
                InjectedDirectiveAction.SELL
                if current > 0
                else InjectedDirectiveAction.HOLD
            )
            actions.append(InjectedDirective(Symbol(symbol), action, rationale))
        elif current == target_quantity:
            actions.append(
                InjectedDirective(
                    Symbol(symbol), InjectedDirectiveAction.HOLD, rationale
                )
            )
        elif current == 0 and target_quantity > 0:
            actions.append(
                InjectedDirective(
                    Symbol(symbol),
                    InjectedDirectiveAction.BUY,
                    rationale,
                    target_quantity,
                )
            )
        elif target_quantity == 0:
            actions.append(
                InjectedDirective(
                    Symbol(symbol), InjectedDirectiveAction.SELL, rationale
                )
            )
        else:
            actions.append(
                InjectedDirective(
                    Symbol(symbol),
                    InjectedDirectiveAction.REBALANCE,
                    rationale,
                    target_quantity,
                )
            )
    return tuple(actions)


def _ai_proposals(
    directives: tuple[InjectedDirective, ...],
    evidence_ids: tuple[UUID, ...],
    target: MonthlyTarget,
    observation: PortfolioObservation,
) -> tuple[StructuredStrategyProposal, ...]:
    score_by_symbol = dict(target.ranked_scores)
    held = {item.symbol: item.quantity for item in observation.positions}
    proposals: list[StructuredStrategyProposal] = []
    for directive in directives:
        action = _action_for_proposal(directive.action)
        target_quantity = directive.target_quantity
        if directive.action is InjectedDirectiveAction.CASH:
            if held.get(directive.symbol, Decimal(0)) > 0:
                action = Action.SELL
                target_quantity = Decimal(0)
            else:
                action = Action.HOLD
                target_quantity = None
        elif directive.action is InjectedDirectiveAction.SELL:
            target_quantity = Decimal(0)
        proposals.append(
            StructuredStrategyProposal(
                symbol=directive.symbol,
                action=action,
                target_quantity=target_quantity,
                rationale=directive.rationale,
                evidence_ids=(evidence_ids[UNIVERSE.index(directive.symbol.value)],),
                expected_return=score_by_symbol[directive.symbol.value],
                evidence_available=True,
            )
        )
    return tuple(proposals)


class A149OperationalStrategyPipeline:
    """Compose a frozen A149 target with current synthetic account context."""

    __slots__ = ("_binding", "_signal_batch", "_target", "_target_quantity")

    def __init__(
        self,
        binding: MarketInputBinding,
        signal_batch: Arch149SignalBatch,
        target: MonthlyTarget,
    ) -> None:
        if type(binding) is not MarketInputBinding:
            raise TypeError("binding must be MarketInputBinding")
        if type(signal_batch) is not Arch149SignalBatch:
            raise TypeError("signal_batch must be Arch149SignalBatch")
        if type(target) is not MonthlyTarget:
            raise TypeError("target must be MonthlyTarget")
        if (
            binding.purpose.value != "SESSION_SHAPED_SYNTHETIC"
            or binding.real_source_eligible is not False
            or signal_batch.evidence_status is not Arch149EvidenceStatus.UNADMITTED
            or signal_batch.order_authority
            or signal_batch.performance_evidence_available
            or signal_batch.target_for(target.signal_date) != target
            or target.next_session is None
            or binding.signal_panel.sessions != (target.next_session,)
        ):
            raise OperationalStrategyError(
                "A149 target or synthetic binding failed exact checks"
            )
        raw_prices = {
            series.symbol.value: series.bars[0].close
            for series in binding.execution_panel.series
        }
        target_quantity = (
            Decimal(0)
            if target.target == CASH
            else _whole_share_target(_SYNTHETIC_EQUITY, raw_prices[target.target])
        )
        self._binding = binding
        self._signal_batch = signal_batch
        self._target = target
        self._target_quantity = target_quantity

    @property
    def binding(self) -> MarketInputBinding:
        return self._binding

    @property
    def target(self) -> MonthlyTarget:
        return self._target

    @property
    def target_quantity(self) -> Decimal:
        return self._target_quantity

    def __call__(
        self, observation: PortfolioObservation, *, decision_at: datetime
    ) -> PipelineEvaluation:
        return self.compose(observation, decision_at=decision_at).pipeline_evaluation

    def compose(
        self, observation: PortfolioObservation, *, decision_at: datetime
    ) -> DecisionCompositionResult:
        _validate_operational_observation(self._binding, observation, decision_at)
        directives = _directives_for_target(
            self._target,
            observation,
            self._binding,
            self._target_quantity,
        )
        snapshot, evidence_ids = _research_snapshot(
            self._signal_batch,
            self._target,
            observation,
            decision_at,
        )
        score_by_symbol = dict(self._target.ranked_scores)
        signals = tuple(
            MarketSignal(
                Symbol(symbol),
                score_by_symbol[symbol],
                (
                    f"A149 momentum score for {self._target.signal_date}; "
                    "synthetic fixture only."
                ),
                evidence_available=True,
            )
            for symbol in UNIVERSE
        )
        proposals = _ai_proposals(directives, evidence_ids, self._target, observation)
        proposal_provider = FakeStructuredProposalProvider(
            proposals,
            provider_id="SYNTHETIC_A149_TARGET_ADAPTER",
            provider_version="v1",
        )
        ai_evaluation = AIResearchStrategy(
            proposal_provider,
            strategy_id=STRATEGY_ID,
            strategy_version=_PM_STRATEGY_VERSION,
        ).evaluate(
            snapshot,
            observation=observation,
            decision_at=decision_at,
        )
        if len(ai_evaluation.decision_batch.recommendations) != len(UNIVERSE):
            raise OperationalStrategyError(
                "synthetic A149 evidence did not bind all proposals"
            )
        composition = DecisionCompositionPipeline(
            self._binding,
            directives,
            strategy_id=STRATEGY_ID,
            strategy_version=_PM_STRATEGY_VERSION,
            research_provider_id=proposal_provider.provider_id,
            research_provider_version=proposal_provider.provider_version,
            market_signals=signals,
        ).compose(observation, decision_at=decision_at)
        _verify_ai_composition(ai_evaluation, composition)
        lineage = _research_lineage(
            self._signal_batch,
            self._target,
            self._binding,
            ai_evaluation,
            composition,
        )
        evaluation = composition.pipeline_evaluation
        semantic_inputs = {
            **evaluation.semantic_inputs,
            "research_lineage": lineage.to_dict(),
            "proposal_evaluation": {
                "proposal_ids": [
                    str(item.proposal_id) for item in ai_evaluation.proposals
                ],
                "evaluation_id": str(ai_evaluation.evaluation_id),
                "snapshot_id": str(ai_evaluation.research_snapshot_id),
                "decision_batch_id": str(
                    ai_evaluation.decision_batch.decision_batch_id
                ),
            },
        }
        audit_payload = {
            **evaluation.audit_payload,
            "research": {
                "provider_id": ai_evaluation.research_input.provider_id,
                "provider_version": ai_evaluation.research_input.provider_version,
                "evidence_available": ai_evaluation.research_input.evidence_available,
                "input_id": str(ai_evaluation.research_input.research_input_id),
                "snapshot_id": str(ai_evaluation.research_snapshot_id),
                "signals": [
                    {
                        "symbol": str(item.symbol),
                        "score": None
                        if item.score is None
                        else canonical_decimal(item.score),
                        "rationale": item.rationale,
                    }
                    for item in ai_evaluation.research_input.signals
                ],
            },
            "research_snapshot": {
                "snapshot_id": str(ai_evaluation.research_snapshot_id),
                "catalog_version": snapshot.catalog_version,
                "catalog_id": str(snapshot.catalog_id),
                "slots": [
                    {
                        "slot_key": item.slot_key,
                        "symbol": item.subject.symbol.value,
                        "status": item.status.value,
                        "evidence_id": None
                        if item.evidence_id is None
                        else str(item.evidence_id),
                    }
                    for item in snapshot.slots
                ],
            },
            "research_lineage": lineage.to_dict(),
            "proposal_evaluation": {
                "proposal_ids": [
                    str(item.proposal_id) for item in ai_evaluation.proposals
                ],
                "evaluation_id": str(ai_evaluation.evaluation_id),
                "snapshot_id": str(ai_evaluation.research_snapshot_id),
                "decision_batch_id": str(
                    ai_evaluation.decision_batch.decision_batch_id
                ),
                "diagnostics": [item.code for item in ai_evaluation.diagnostics],
            },
        }
        pipeline_evaluation = replace(
            evaluation,
            semantic_inputs=semantic_inputs,
            audit_payload=audit_payload,
        )
        return replace(composition, pipeline_evaluation=pipeline_evaluation)


def _validate_operational_observation(
    binding: MarketInputBinding,
    observation: PortfolioObservation,
    decision_at: datetime,
) -> None:
    if type(observation) is not PortfolioObservation:
        raise TypeError("observation must be PortfolioObservation")
    if observation.provenance is not ObservationProvenance.SYNTHETIC:
        raise OperationalStrategyError(
            "A149 PM composition accepts synthetic observation only"
        )
    account = synthetic_account_binding()
    if (
        observation.account_fingerprint != account.fingerprint
        or observation.observed_account_fingerprint != account.fingerprint
        or observation.coverage.account_bound is not True
        or observation.coverage.portfolio_complete is not True
        or observation.coverage.positions_complete is not True
        or observation.coverage.quotes_complete is not True
        or observation.coverage.pagination_complete is not True
        or observation.coverage.order_scope is not OrderCoverage.SYNTHETIC_COMPLETE
        or observation.orders
        or observation.conditions
        or observation.cash is None
        or observation.buying_power is None
        or observation.unleveraged_buying_power is None
        or observation.broker_reported_equity is None
        or not Decimal(0) < observation.broker_reported_equity <= _SYNTHETIC_EQUITY
        or observation.broker_reported_equity != observation.locally_computed_equity
    ):
        raise OperationalStrategyError(
            "synthetic account coverage or identity is incomplete"
        )
    session = binding.signal_panel.sessions[0]
    close_at = _session_close(session)
    stamp = normalize_utc(decision_at, "decision_at")
    if (
        observation.observed_at < close_at
        or observation.observed_at > close_at + timedelta(minutes=5)
        or stamp < close_at
        or stamp > close_at + timedelta(minutes=5)
        or stamp < observation.observed_at
    ):
        raise OperationalStrategyError(
            "observation or decision is outside the fixed five-minute session window"
        )
    raw_prices = {
        series.symbol: series.bars[0].close for series in binding.execution_panel.series
    }
    for item in observation.positions:
        if (
            item.symbol not in raw_prices
            or item.quantity < 0
            or item.position_type not in {PositionType.LONG, PositionType.FLAT}
            or item.supported is not True
            or item.current_price != raw_prices[item.symbol]
            or item.price_observed_at != close_at
        ):
            raise OperationalStrategyError(
                "position is short, unsupported, or mis-marked"
            )


def _verify_ai_composition(
    ai_evaluation: object,
    composition: DecisionCompositionResult,
) -> None:
    from trading_bot.portfolio_manager.ai_strategy import AIStrategyEvaluation

    if type(ai_evaluation) is not AIStrategyEvaluation:
        raise TypeError("ai_evaluation must be AIStrategyEvaluation")
    ai_by_symbol = {
        item.symbol: item for item in ai_evaluation.decision_batch.recommendations
    }
    composition_by_symbol = {
        item.symbol: item for item in composition.decision_batch.recommendations
    }
    if set(ai_by_symbol) != set(composition_by_symbol):
        raise OperationalStrategyError("AI and composition decision symbols differ")
    for symbol, proposed in ai_by_symbol.items():
        composed = composition_by_symbol[symbol]
        if (
            proposed.action is not composed.action
            or proposed.target_quantity != composed.target_quantity
        ):
            raise OperationalStrategyError(
                "composed decision differs from admitted proposal"
            )


def _research_lineage(
    signal_batch: Arch149SignalBatch,
    target: MonthlyTarget,
    binding: MarketInputBinding,
    ai_evaluation: object,
    composition: DecisionCompositionResult,
) -> ResearchLineage:
    from trading_bot.portfolio_manager.ai_strategy import AIStrategyEvaluation

    if type(ai_evaluation) is not AIStrategyEvaluation:
        raise TypeError("ai_evaluation must be AIStrategyEvaluation")
    composition_id = monthly_rotation_identity(
        "pm-operational-decision-composition/v1",
        (
            binding.identity,
            target.identity,
            str(ai_evaluation.evaluation_id),
            str(composition.decision_batch.decision_batch_id),
            str(composition.order_plan.plan_id),
        ),
    )
    return ResearchLineage(
        status="SYNTHETIC_CANDIDATE_ONLY",
        evidence_status=signal_batch.evidence_status.value,
        source_kind="SYNTHETIC_IN_MEMORY_A149_REPLAY",
        strategy_id=signal_batch.strategy_id,
        source_replay_id=signal_batch.source_replay_id,
        target_sequence_identity=signal_batch.target_sequence_identity,
        target_identity=target.identity,
        signal_date=target.signal_date,
        effective_session=target.next_session,
        target_symbol=target.target or "UNAVAILABLE",
        ranked_scores=tuple(
            (symbol, canonical_decimal(score)) for symbol, score in target.ranked_scores
        ),
        snapshot_admission_status="ADMITTED_SYNTHETIC_FIXTURE",
        market_input_binding_id=binding.identity,
        market_input_session=binding.signal_panel.sessions[0],
        proposal_ids=tuple(str(item.proposal_id) for item in ai_evaluation.proposals),
        evaluation_id=str(ai_evaluation.evaluation_id),
        research_snapshot_id=str(ai_evaluation.research_snapshot_id),
        research_decision_batch_id=str(ai_evaluation.decision_batch.decision_batch_id),
        decision_batch_id=str(composition.decision_batch.decision_batch_id),
        decision_composition_id=composition_id,
        confirmation_report_id=None,
        confirmation_classification=None,
        sizing_policy=_SIZING_POLICY,
    )


def run_synthetic_cli_report() -> dict[str, object]:
    """Create a deterministic readiness report without opening any input source."""

    result = unavailable_confirmation_result()
    return {
        **result.to_dict(),
        "report_kind": "READINESS",
        "confirmation_replay_performed": False,
    }


def main() -> int:
    print(
        json.dumps(
            run_synthetic_cli_report(),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
    )
    return 0


__all__ = [
    "A149OperationalStrategyPipeline",
    "ConfirmationResearchResult",
    "ConfirmationRunStatus",
    "OperationalStrategyError",
    "ProductionAvailability",
    "ResearchLineage",
    "SyntheticA149OperationalFixture",
    "build_synthetic_a149_operational_fixture",
    "evaluate_synthetic_confirmation",
    "main",
    "run_synthetic_cli_report",
    "unavailable_confirmation_result",
]


if __name__ == "__main__":
    raise SystemExit(main())
