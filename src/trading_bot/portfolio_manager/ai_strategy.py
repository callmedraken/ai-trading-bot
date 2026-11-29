"""Source-only AI strategy interpretation for the Portfolio Manager.

This module is the small policy seam after PM2C.  It accepts an already
admitted :class:`ResearchSnapshot` and optional, exactly matching portfolio
observation.  A structured proposal provider can interpret evidence, but it
cannot acquire data, create a registry, or dispatch an order.  Proposals are
accepted only when every referenced evidence ID belongs to an available slot
in the supplied snapshot.

The default provider is deliberately a fake structured provider.  It is useful
for composition and tests, not a claim that a model was called or that a
strategy is profitable.  Risk, costs, slippage, turnover, and any optimizer
remain owned by their existing boundaries.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol
from uuid import UUID, uuid5

from trading_bot.domain import Symbol
from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio.mean_cvar import (
    MeanCvarOptimizationRequest,
    MeanCvarOptimizationResult,
)
from trading_bot.portfolio.models import (
    AllocationSource,
    MetadataEntry,
    PortfolioConstraints,
    PortfolioState,
    TargetAllocation,
    TargetPortfolio,
)
from trading_bot.portfolio.optimized_targets import (
    OptimizedTargetPortfolioFactory,
    OptimizedTargetRequest,
    OptimizedTargetResult,
)
from trading_bot.portfolio_manager.adapters import (
    PortfolioStateAdapterError,
    to_portfolio_state,
)
from trading_bot.portfolio_manager.decision import (
    Action,
    DecisionBatch,
    InvestmentHorizon,
    MarketResearchInput,
    MarketSignal,
    Recommendation,
    RecommendationDiagnostic,
    RecommendationDiagnosticKind,
    UnavailableDiagnostic,
)
from trading_bot.portfolio_manager.models import (
    PortfolioObservation,
    PositionType,
    canonical_decimal,
)
from trading_bot.portfolio_manager.research_catalog import (
    AdjustmentBasis,
    CatalogEntry,
    EntryKind,
    ValueKind,
)
from trading_bot.portfolio_manager.research_evidence import EvidenceSubject
from trading_bot.portfolio_manager.research_snapshot import ResearchSnapshot

_ZERO = Decimal("0")
_ONE = Decimal("1")
_NAMESPACE = UUID("9b449d6e-0fbe-5e78-a8a2-4f119d5ad0b0")
_IDENTITY_VERSION = "portfolio-manager-ai-strategy/v1"
_DEFAULT_STRATEGY_ID = "PM_AI_STRUCTURED_STRATEGY"
_DEFAULT_STRATEGY_VERSION = "v1"
_DEFAULT_PROVIDER_ID = "FAKE_STRUCTURED_PROPOSAL_PROVIDER"
_DEFAULT_PROVIDER_VERSION = "v1"
_DEFAULT_HORIZON = InvestmentHorizon("PM_LONG_HORIZON", 252)


class AIStrategyError(ValueError):
    """Raised when a strategy input violates the source-only boundary."""


class BenchmarkAdjustmentBasis(StrEnum):
    """Allowed benchmark adjustment semantics for this policy seam."""

    TOTAL_RETURN = "TOTAL_RETURN"


class StrategyDiagnosticKind(StrEnum):
    """Classification for non-authorizing strategy diagnostics."""

    EVIDENCE = "EVIDENCE"
    BOUNDARY = "BOUNDARY"
    PROVIDER = "PROVIDER"


def _frame(values: Sequence[str]) -> str:
    return "".join(f"{len(value.encode('utf-8'))}:{value}" for value in values)


def _identity(*values: object) -> UUID:
    material = tuple(str(value) for value in values)
    return uuid5(_NAMESPACE, _frame((_IDENTITY_VERSION, *material)))


def _finite_decimal(value: object, name: str) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise TypeError(f"{name} must be a finite Decimal")
    return _ZERO if value == _ZERO else value


def _symbol(value: Symbol | str, name: str = "symbol") -> Symbol:
    if isinstance(value, Symbol):
        return value
    if isinstance(value, str):
        return Symbol(value)
    raise TypeError(f"{name} must be a Symbol or string")


def _symbols(values: Sequence[Symbol | str], name: str) -> tuple[Symbol, ...]:
    result = tuple(_symbol(value, name) for value in values)
    if not result:
        raise AIStrategyError(f"{name} must not be empty")
    if len(set(result)) != len(result):
        raise AIStrategyError(f"{name} must contain unique symbols")
    return result


@dataclass(frozen=True, slots=True)
class QualifiedBenchmarkEvidence:
    """An optional, caller-qualified benchmark reference.

    The name and basis are intentionally exact.  In particular, a generic
    index close, split-adjusted series, or a different benchmark cannot be
    silently substituted for the S&P 500 total-return comparator.
    """

    snapshot_id: UUID
    benchmark_entry: CatalogEntry
    benchmark_subject: EvidenceSubject
    benchmark_name: str
    adjustment_basis: BenchmarkAdjustmentBasis | str
    evidence_ids: tuple[UUID, ...]
    comparison_start: datetime
    comparison_end: datetime
    decision_cutoff: datetime
    return_value: Decimal | None = None
    numeric_basis: str = "SIMPLE_RETURN"
    source_version: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.snapshot_id, UUID):
            raise TypeError("snapshot_id must be a UUID")
        if not isinstance(self.benchmark_entry, CatalogEntry):
            raise TypeError("benchmark_entry must be a CatalogEntry")
        if not isinstance(self.benchmark_subject, EvidenceSubject):
            raise TypeError("benchmark_subject must be an EvidenceSubject")
        if self.benchmark_entry.kind not in {EntryKind.RAW, EntryKind.DERIVED}:
            raise AIStrategyError("benchmark entry kind is not supported")
        if self.benchmark_entry.value_spec.kind is not ValueKind.DECIMAL:
            raise AIStrategyError("benchmark entry must have a Decimal value")
        if self.benchmark_entry.basis is None or (
            self.benchmark_entry.basis.adjustment is not AdjustmentBasis.TOTAL_RETURN
        ):
            raise AIStrategyError(
                "benchmark entry must declare the TOTAL_RETURN adjustment basis"
            )
        if (
            self.benchmark_subject.scope != "benchmark"
            and "benchmark" not in self.benchmark_entry.key.casefold()
        ):
            raise AIStrategyError(
                "benchmark evidence must use a dedicated benchmark subject or entry"
            )
        if self.benchmark_name != "S&P 500":
            raise AIStrategyError("benchmark_name must be exactly 'S&P 500'")
        basis = self.adjustment_basis
        if isinstance(basis, str):
            try:
                basis = BenchmarkAdjustmentBasis(basis)
            except ValueError as error:
                raise AIStrategyError(
                    "benchmark adjustment_basis must be TOTAL_RETURN"
                ) from error
            object.__setattr__(self, "adjustment_basis", basis)
        if basis is not BenchmarkAdjustmentBasis.TOTAL_RETURN:
            raise AIStrategyError("benchmark adjustment_basis must be TOTAL_RETURN")
        evidence_ids = tuple(self.evidence_ids)
        if not evidence_ids or any(not isinstance(item, UUID) for item in evidence_ids):
            raise TypeError("evidence_ids must contain at least one UUID")
        if len(set(evidence_ids)) != len(evidence_ids):
            raise AIStrategyError("benchmark evidence IDs must be unique")
        object.__setattr__(self, "evidence_ids", evidence_ids)
        for name in ("comparison_start", "comparison_end", "decision_cutoff"):
            object.__setattr__(
                self,
                name,
                normalize_utc(getattr(self, name), name),
            )
        if not self.comparison_start < self.comparison_end:
            raise AIStrategyError("benchmark comparison window must be nonempty")
        if self.comparison_end > self.decision_cutoff:
            raise AIStrategyError("benchmark comparison window must end by cutoff")
        if self.return_value is not None:
            object.__setattr__(
                self, "return_value", _finite_decimal(self.return_value, "return_value")
            )
        if self.numeric_basis != "SIMPLE_RETURN":
            raise AIStrategyError("numeric_basis must be SIMPLE_RETURN")
        if not isinstance(self.source_version, str):
            raise TypeError("source_version must be a string")
        if self.source_version and not self.source_version.strip():
            raise ValueError("source_version must be nonblank when supplied")

    @property
    def benchmark_id(self) -> UUID:
        return _identity(
            "benchmark",
            str(self.snapshot_id),
            str(self.benchmark_entry.entry_id),
            self.benchmark_entry.key,
            self.benchmark_entry.version,
            str(self.benchmark_subject.subject_id),
            self.benchmark_name,
            self.adjustment_basis.value,
            self.comparison_start.isoformat(),
            self.comparison_end.isoformat(),
            self.decision_cutoff.isoformat(),
            self.numeric_basis,
            self.source_version,
            *(str(item) for item in self.evidence_ids),
            (
                "none"
                if self.return_value is None
                else canonical_decimal(self.return_value)
            ),
        )

    @property
    def qualified(self) -> bool:
        """Whether the caller supplied an actual benchmark value."""

        return self.return_value is not None


@dataclass(frozen=True, slots=True)
class StructuredStrategyProposal:
    """One deterministic, typed fake-provider proposal.

    ``evidence_ids`` is mandatory and must be reconciled to available snapshot
    slots before the proposal can become a recommendation.  The provider may
    express an action, but never a price, order, risk approval, or dispatch.
    """

    symbol: Symbol
    action: Action
    target_quantity: Decimal | None
    rationale: str
    evidence_ids: tuple[UUID, ...]
    expected_return: Decimal | None = None
    evidence_available: bool = True
    discovery_proposal_id: str | None = None
    discovery_program_id: str | None = None
    walk_forward_candidate_id: UUID | None = None
    walk_forward_qualification_id: UUID | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.symbol, Symbol):
            raise TypeError("symbol must be a Symbol")
        if not isinstance(self.action, Action):
            raise TypeError("action must be an Action")
        if not isinstance(self.rationale, str) or not self.rationale.strip():
            raise ValueError("rationale must be nonblank")
        evidence_ids = tuple(self.evidence_ids)
        if not evidence_ids or any(not isinstance(item, UUID) for item in evidence_ids):
            raise TypeError("evidence_ids must contain at least one UUID")
        if len(set(evidence_ids)) != len(evidence_ids):
            raise ValueError("proposal evidence IDs must be unique")
        object.__setattr__(self, "evidence_ids", evidence_ids)
        if self.target_quantity is not None:
            quantity = _finite_decimal(self.target_quantity, "target_quantity")
            if quantity < _ZERO:
                raise ValueError("target_quantity must be nonnegative")
            object.__setattr__(self, "target_quantity", quantity)
        needs_target = self.action in {
            Action.BUY,
            Action.SELL,
            Action.REDUCE,
            Action.REBALANCE,
        }
        if needs_target != (self.target_quantity is not None):
            raise ValueError("trade actions require a target_quantity")
        if self.expected_return is not None:
            object.__setattr__(
                self,
                "expected_return",
                _finite_decimal(self.expected_return, "expected_return"),
            )
        if not isinstance(self.evidence_available, bool):
            raise TypeError("evidence_available must be a bool")
        for name in ("discovery_proposal_id", "discovery_program_id"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"{name} must be nonblank when supplied")
        for name in ("walk_forward_candidate_id", "walk_forward_qualification_id"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, UUID):
                raise TypeError(f"{name} must be a UUID or None")

    @property
    def proposal_id(self) -> UUID:
        return _identity(
            "proposal",
            str(self.symbol),
            self.action.value,
            "none"
            if self.target_quantity is None
            else canonical_decimal(self.target_quantity),
            self.rationale,
            *(str(item) for item in self.evidence_ids),
            "none"
            if self.expected_return is None
            else canonical_decimal(self.expected_return),
            str(self.evidence_available),
            self.discovery_proposal_id or "none",
            self.discovery_program_id or "none",
            str(self.walk_forward_candidate_id or "none"),
            str(self.walk_forward_qualification_id or "none"),
        )


def bind_discovery_proposal(
    proposal: object,
    *,
    symbol: Symbol,
    action: Action,
    target_quantity: Decimal | None,
    rationale: str,
    evidence_ids: tuple[UUID, ...],
    expected_return: Decimal | None = None,
) -> StructuredStrategyProposal:
    """Bind an existing discovery proposal without rerunning research.

    The discovery module remains the owner of proposal grammar, visibility,
    semantic program identity, and compilation.  This adapter only retains its
    IDs on a PM proposal; it never opens an artifact, evaluates a trial, or
    consults a sealed/holdout result.
    """

    from trading_bot.experiments.ai_strategy_discovery import (
        ProposalSemanticStatus,
        ResearchProposal,
        compile_generation1_program,
    )

    if not isinstance(proposal, ResearchProposal):
        raise TypeError("proposal must be a ResearchProposal")
    if proposal.semantic_status is not ProposalSemanticStatus.SUPPORTED:
        raise AIStrategyError("unsupported discovery proposal cannot enter PM")
    compile_generation1_program(proposal.strategy_spec)
    return StructuredStrategyProposal(
        symbol=symbol,
        action=action,
        target_quantity=target_quantity,
        rationale=rationale,
        evidence_ids=evidence_ids,
        expected_return=expected_return,
        discovery_proposal_id=proposal.proposal_id,
        discovery_program_id=proposal.semantic_program_id,
    )


def bind_walk_forward_candidate(
    successor: object,
    candidate: object,
    qualification: object,
    *,
    symbol: Symbol,
    action: Action,
    target_quantity: Decimal | None,
    rationale: str,
    evidence_ids: tuple[UUID, ...],
    expected_return: Decimal | None = None,
) -> StructuredStrategyProposal:
    """Bind only an independently verified WALK_FORWARD_PASSED successor."""

    from trading_bot.experiments.research_candidate import ResearchStrategyCandidate
    from trading_bot.experiments.research_candidate_walk_forward import (
        ResearchCandidateWalkForwardQualification,
        ResearchCandidateWalkForwardQualificationStatus,
        WalkForwardPassedResearchStrategyCandidate,
        verify_walk_forward_passed_research_candidate,
    )

    if type(successor) is not WalkForwardPassedResearchStrategyCandidate:
        raise TypeError("successor must be an exact WALK_FORWARD_PASSED candidate")
    if type(candidate) is not ResearchStrategyCandidate:
        raise TypeError("candidate must be an exact ResearchStrategyCandidate")
    if type(qualification) is not ResearchCandidateWalkForwardQualification:
        raise TypeError("qualification must be an exact walk-forward qualification")
    if (
        qualification.status
        is not ResearchCandidateWalkForwardQualificationStatus.PASSED
    ):
        raise AIStrategyError("only PASSED walk-forward evidence can enter PM")
    verify_walk_forward_passed_research_candidate(successor, candidate, qualification)
    return StructuredStrategyProposal(
        symbol=symbol,
        action=action,
        target_quantity=target_quantity,
        rationale=rationale,
        evidence_ids=evidence_ids,
        expected_return=expected_return,
        walk_forward_candidate_id=successor.candidate_id,
        walk_forward_qualification_id=qualification.qualification_id,
    )


class StructuredProposalProvider(Protocol):
    """Pure provider seam for typed proposals; no network/model capability."""

    provider_id: str
    provider_version: str

    def propose(
        self, snapshot: ResearchSnapshot, *, symbols: tuple[Symbol, ...]
    ) -> tuple[StructuredStrategyProposal, ...]: ...


class MeanCvarOptimizer(Protocol):
    """Existing optimizer seam; implementations remain outside this module."""

    def optimize(
        self, request: MeanCvarOptimizationRequest
    ) -> MeanCvarOptimizationResult: ...


class FakeStructuredProposalProvider:
    """A deterministic injected provider used for synthetic composition/tests."""

    def __init__(
        self,
        proposals: tuple[StructuredStrategyProposal, ...] = (),
        *,
        provider_id: str = _DEFAULT_PROVIDER_ID,
        provider_version: str = _DEFAULT_PROVIDER_VERSION,
    ) -> None:
        proposals = tuple(proposals)
        if any(not isinstance(item, StructuredStrategyProposal) for item in proposals):
            raise TypeError("proposals must contain StructuredStrategyProposal values")
        if len({item.symbol for item in proposals}) != len(proposals):
            raise ValueError("proposal symbols must be unique")
        for name, value in (
            ("provider_id", provider_id),
            ("provider_version", provider_version),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be nonblank")
        self._proposals = proposals
        self.provider_id = provider_id
        self.provider_version = provider_version

    @property
    def proposals(self) -> tuple[StructuredStrategyProposal, ...]:
        return self._proposals

    def propose(
        self, snapshot: ResearchSnapshot, *, symbols: tuple[Symbol, ...]
    ) -> tuple[StructuredStrategyProposal, ...]:
        if not isinstance(snapshot, ResearchSnapshot):
            raise TypeError("snapshot must be a ResearchSnapshot")
        _symbols(symbols, "symbols")
        return self._proposals


@dataclass(frozen=True, slots=True)
class StrategyDiagnostic:
    """One descriptive, non-authorizing strategy diagnostic."""

    code: str
    message: str
    kind: StrategyDiagnosticKind
    symbol: Symbol | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.code, str) or not self.code.strip():
            raise ValueError("code must be nonblank")
        if not isinstance(self.message, str) or not self.message.strip():
            raise ValueError("message must be nonblank")
        if not isinstance(self.kind, StrategyDiagnosticKind):
            raise TypeError("kind must be StrategyDiagnosticKind")
        if self.symbol is not None and not isinstance(self.symbol, Symbol):
            raise TypeError("symbol must be a Symbol or None")


@dataclass(frozen=True, slots=True)
class AIStrategyEvaluation:
    """Immutable output of one snapshot-bound strategy interpretation."""

    snapshot_id: UUID
    decision_batch: DecisionBatch
    research_input: MarketResearchInput
    proposals: tuple[StructuredStrategyProposal, ...]
    diagnostics: tuple[StrategyDiagnostic, ...] = ()
    benchmark: QualifiedBenchmarkEvidence | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.snapshot_id, UUID):
            raise TypeError("snapshot_id must be a UUID")
        if not isinstance(self.decision_batch, DecisionBatch):
            raise TypeError("decision_batch must be a DecisionBatch")
        if not isinstance(self.research_input, MarketResearchInput):
            raise TypeError("research_input must be a MarketResearchInput")
        if (
            self.decision_batch.portfolio_snapshot_id
            != self.research_input.portfolio_snapshot_id
        ):
            raise AIStrategyError("decision batch is not bound to research input")
        if (
            self.decision_batch.research_input_id
            != self.research_input.research_input_id
        ):
            raise AIStrategyError("decision batch is not bound to research_input")
        proposals = tuple(self.proposals)
        if any(not isinstance(item, StructuredStrategyProposal) for item in proposals):
            raise TypeError("proposals must contain StructuredStrategyProposal values")
        if len({item.symbol for item in proposals}) != len(proposals):
            raise ValueError("evaluation proposal symbols must be unique")
        diagnostics = tuple(self.diagnostics)
        if any(not isinstance(item, StrategyDiagnostic) for item in diagnostics):
            raise TypeError("diagnostics must contain StrategyDiagnostic values")
        object.__setattr__(self, "proposals", proposals)
        object.__setattr__(self, "diagnostics", diagnostics)
        if self.benchmark is not None and not isinstance(
            self.benchmark, QualifiedBenchmarkEvidence
        ):
            raise TypeError("benchmark must be QualifiedBenchmarkEvidence or None")

    @property
    def evaluation_id(self) -> UUID:
        return _identity(
            "evaluation",
            str(self.snapshot_id),
            str(self.research_input.research_input_id),
            str(self.decision_batch.decision_batch_id),
            *(str(item.proposal_id) for item in self.proposals),
            *(item.code for item in self.diagnostics),
            None if self.benchmark is None else str(self.benchmark.benchmark_id),
        )

    @property
    def recommendations(self) -> tuple[Recommendation, ...]:
        return self.decision_batch.recommendations

    @property
    def research_snapshot_id(self) -> UUID:
        """Exact PM2C snapshot identity retained outside the PM1 context ID."""

        return self.snapshot_id


AIResearchEvaluation = AIStrategyEvaluation


class AIResearchStrategy:
    """Interpret admitted snapshot evidence through a fake structured provider."""

    def __init__(
        self,
        provider: StructuredProposalProvider | None = None,
        *,
        strategy_id: str = _DEFAULT_STRATEGY_ID,
        strategy_version: str = _DEFAULT_STRATEGY_VERSION,
        investment_horizon: InvestmentHorizon = _DEFAULT_HORIZON,
    ) -> None:
        provider = provider or FakeStructuredProposalProvider()
        for name, value in (
            ("strategy_id", strategy_id),
            ("strategy_version", strategy_version),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be nonblank")
        if not isinstance(investment_horizon, InvestmentHorizon):
            raise TypeError("investment_horizon must be InvestmentHorizon")
        if (
            not isinstance(getattr(provider, "provider_id", None), str)
            or not provider.provider_id.strip()
        ):
            raise TypeError("provider must expose a nonblank provider_id")
        if (
            not isinstance(getattr(provider, "provider_version", None), str)
            or not provider.provider_version.strip()
        ):
            raise TypeError("provider must expose a nonblank provider_version")
        self.provider = provider
        self.strategy_id = strategy_id
        self.strategy_version = strategy_version
        self.investment_horizon = investment_horizon

    def evaluate(
        self,
        snapshot: ResearchSnapshot,
        *,
        observation: PortfolioObservation | None = None,
        benchmark: QualifiedBenchmarkEvidence | None = None,
        decision_at: datetime | None = None,
    ) -> AIStrategyEvaluation:
        """Evaluate one admitted snapshot without provider or execution effects."""

        if not isinstance(snapshot, ResearchSnapshot):
            raise TypeError("snapshot must be a ResearchSnapshot")
        if observation is not None and not isinstance(
            observation, PortfolioObservation
        ):
            raise TypeError("observation must be a PortfolioObservation or None")
        if benchmark is not None and not isinstance(
            benchmark, QualifiedBenchmarkEvidence
        ):
            raise TypeError("benchmark must be QualifiedBenchmarkEvidence or None")
        stamp = normalize_utc(
            snapshot.decision_cutoff if decision_at is None else decision_at,
            "decision_at",
        )
        symbols = _symbols(snapshot.universe, "snapshot.universe")
        proposals = tuple(self.provider.propose(snapshot, symbols=symbols))
        if any(not isinstance(item, StructuredStrategyProposal) for item in proposals):
            raise TypeError("provider must return StructuredStrategyProposal values")
        if len({item.symbol for item in proposals}) != len(proposals):
            raise AIStrategyError("provider returned duplicate proposal symbols")
        universe = set(symbols)
        if any(item.symbol not in universe for item in proposals):
            raise AIStrategyError(
                "provider proposed a symbol outside the snapshot universe"
            )

        available_ids = {
            item.evidence_id
            for item in snapshot.available_slots
            if item.evidence_id is not None
        }
        if benchmark is not None:
            closure_ids = set(snapshot.source_fact_ids) | set(
                snapshot.derived_feature_ids
            )
            if benchmark.snapshot_id != snapshot.snapshot_id:
                raise AIStrategyError("benchmark is not bound to the exact snapshot")
            if benchmark.decision_cutoff != snapshot.decision_cutoff:
                raise AIStrategyError("benchmark cutoff must equal snapshot cutoff")
            if not set(benchmark.evidence_ids).issubset(closure_ids):
                raise AIStrategyError(
                    "benchmark evidence must be in the admitted snapshot closure"
                )
            if not set(benchmark.evidence_ids).intersection(available_ids):
                raise AIStrategyError(
                    "benchmark evidence must bind an available snapshot slot"
                )
            benchmark_slots = tuple(
                slot
                for slot in snapshot.available_slots
                if slot.entry_id == benchmark.benchmark_entry.entry_id
                and slot.slot_key == benchmark.benchmark_entry.key
                and slot.subject.subject_id == benchmark.benchmark_subject.subject_id
                and slot.evidence_id in benchmark.evidence_ids
            )
            if not benchmark_slots:
                raise AIStrategyError(
                    "benchmark evidence does not bind its exact catalog entry "
                    "and subject"
                )
            if benchmark.return_value is not None:
                numeric_values = tuple(
                    slot.value
                    for slot in benchmark_slots
                    if isinstance(slot.value, Decimal)
                )
                if benchmark.return_value not in numeric_values:
                    raise AIStrategyError(
                        "benchmark return must equal an admitted numeric slot value"
                    )
        proposal_by_symbol = {item.symbol: item for item in proposals}
        portfolio_snapshot_id = (
            snapshot.snapshot_id if observation is None else observation.snapshot_id
        )
        research = MarketResearchInput(
            portfolio_snapshot_id=portfolio_snapshot_id,
            observed_at=snapshot.decision_cutoff,
            quotes=(),
            signals=tuple(
                MarketSignal(
                    symbol=item.symbol,
                    score=item.expected_return,
                    rationale=item.rationale,
                    evidence_available=item.evidence_available,
                )
                for item in proposals
            ),
            provider_id=self.provider.provider_id,
            provider_version=self.provider.provider_version,
            evidence_available=bool(proposals)
            and all(item.evidence_available for item in proposals),
        )

        unavailable: list[UnavailableDiagnostic] = []
        recommendations: list[Recommendation] = []
        diagnostics: list[StrategyDiagnostic] = []
        held = (
            {}
            if observation is None
            else {item.symbol: item for item in observation.positions}
        )
        account_fp = None if observation is None else observation.account_fingerprint
        observation_bound = (
            observation is not None
            and snapshot.portfolio_observation_id == observation.snapshot_id
            and snapshot.portfolio_account_fingerprint == account_fp
        )
        for symbol in symbols:
            proposal = proposal_by_symbol.get(symbol)
            if observation is None:
                unavailable.append(
                    UnavailableDiagnostic(
                        symbol,
                        "PORTFOLIO_OBSERVATION_UNAVAILABLE",
                        (
                            "No exact portfolio observation was supplied; no "
                            "recommendation was emitted."
                        ),
                    )
                )
                continue
            if not observation_bound:
                unavailable.append(
                    UnavailableDiagnostic(
                        symbol,
                        "PORTFOLIO_SNAPSHOT_MISMATCH",
                        (
                            "The observation is not the exact portfolio context "
                            "admitted by the snapshot."
                        ),
                    )
                )
                continue
            if account_fp is None:
                unavailable.append(
                    UnavailableDiagnostic(
                        symbol,
                        "ACCOUNT_NOT_BOUND",
                        "No selected account fingerprint is bound to the observation.",
                    )
                )
                continue
            position = held.get(symbol)
            if position is not None and (
                position.supported is False
                or position.position_type in {PositionType.SHORT, PositionType.UNKNOWN}
                or position.quantity < _ZERO
            ):
                unavailable.append(
                    UnavailableDiagnostic(
                        symbol,
                        "UNSUPPORTED_HOLDING",
                        (
                            "Unsupported, short, unknown, or negative holdings "
                            "are blocked."
                        ),
                    )
                )
                continue
            if proposal is None:
                unavailable.append(
                    UnavailableDiagnostic(
                        symbol,
                        "NO_STRUCTURED_PROPOSAL",
                        "The provider returned no explicit proposal for this symbol.",
                    )
                )
                continue
            if not proposal.evidence_available:
                unavailable.append(
                    UnavailableDiagnostic(
                        symbol,
                        "PROPOSAL_EVIDENCE_UNAVAILABLE",
                        (
                            "The structured proposal marked its bound evidence "
                            "unavailable."
                        ),
                    )
                )
                continue
            if not set(proposal.evidence_ids).issubset(available_ids):
                unavailable.append(
                    UnavailableDiagnostic(
                        symbol,
                        "EVIDENCE_NOT_ADMITTED",
                        (
                            "Every proposal evidence ID must refer to an available "
                            "snapshot slot."
                        ),
                    )
                )
                diagnostics.append(
                    StrategyDiagnostic(
                        "EVIDENCE_NOT_ADMITTED",
                        (
                            "A proposal was rejected because its evidence was "
                            "unavailable or unbound."
                        ),
                        StrategyDiagnosticKind.EVIDENCE,
                        symbol,
                    )
                )
                continue
            recommendation_diagnostics = [
                RecommendationDiagnostic(
                    "FAKE_STRUCTURED_PROPOSAL",
                    (
                        "Fake structured proposal; no model call or profitability "
                        "claim was made."
                    ),
                    RecommendationDiagnosticKind.PROVIDER_LIMITATION,
                )
            ]
            if benchmark is not None:
                recommendation_diagnostics.append(
                    RecommendationDiagnostic(
                        "BENCHMARK_CONTEXT_DESCRIPTIVE",
                        (
                            "S&P 500 TOTAL_RETURN context is descriptive and does "
                            "not imply outperformance."
                        ),
                        RecommendationDiagnosticKind.UNCERTAINTY,
                    )
                )
            recommendations.append(
                Recommendation(
                    symbol=symbol,
                    action=proposal.action,
                    portfolio_snapshot_id=portfolio_snapshot_id,
                    account_fingerprint=account_fp,
                    research_input_id=research.research_input_id,
                    strategy_id=self.strategy_id,
                    strategy_version=self.strategy_version,
                    decision_at=stamp,
                    investment_horizon=self.investment_horizon,
                    target_quantity=proposal.target_quantity,
                    rationale=proposal.rationale,
                    evidence_available=True,
                    diagnostics=tuple(recommendation_diagnostics),
                )
            )

        if benchmark is None:
            diagnostics.append(
                StrategyDiagnostic(
                    "BENCHMARK_UNAVAILABLE",
                    (
                        "No qualified S&P 500 TOTAL_RETURN evidence was supplied; "
                        "no benchmark comparison was inferred."
                    ),
                    StrategyDiagnosticKind.EVIDENCE,
                )
            )
        elif not benchmark.qualified:
            diagnostics.append(
                StrategyDiagnostic(
                    "BENCHMARK_VALUE_UNAVAILABLE",
                    (
                        "The exact S&P 500 TOTAL_RETURN identity was supplied "
                        "without a return value."
                    ),
                    StrategyDiagnosticKind.EVIDENCE,
                )
            )
        batch = DecisionBatch(
            portfolio_snapshot_id=portfolio_snapshot_id,
            account_fingerprint=account_fp,
            research_input_id=research.research_input_id,
            strategy_id=self.strategy_id,
            strategy_version=self.strategy_version,
            decision_at=stamp,
            recommendations=tuple(recommendations),
            unavailable=tuple(unavailable),
        )
        return AIStrategyEvaluation(
            snapshot_id=snapshot.snapshot_id,
            decision_batch=batch,
            research_input=research,
            proposals=proposals,
            diagnostics=tuple(diagnostics),
            benchmark=benchmark,
        )


def optimize_target_from_mean_cvar(
    snapshot: ResearchSnapshot,
    request: MeanCvarOptimizationRequest,
    optimizer: MeanCvarOptimizer,
    *,
    observation: PortfolioObservation | None = None,
) -> OptimizedTargetResult:
    """Run an existing Mean-CVaR optimizer through the canonical target gate.

    The request already owns explicit expected returns, scenarios, horizon,
    risk aversion, and constraints.  This adapter neither derives those values
    from AI output nor changes their costs/turnover semantics.  When an exact
    observation is supplied, its account binding and full valued state must
    match the optimizer request before the returned target is accepted.
    """

    if not isinstance(snapshot, ResearchSnapshot):
        raise TypeError("snapshot must be a ResearchSnapshot")
    if not isinstance(request, MeanCvarOptimizationRequest):
        raise TypeError("request must be a MeanCvarOptimizationRequest")
    if not hasattr(optimizer, "optimize"):
        raise TypeError("optimizer must provide optimize")
    state = request.base_request.state
    if observation is not None:
        if not isinstance(observation, PortfolioObservation):
            raise TypeError("observation must be a PortfolioObservation or None")
        if (
            snapshot.portfolio_observation_id != observation.snapshot_id
            or snapshot.portfolio_account_fingerprint != observation.account_fingerprint
        ):
            raise AIStrategyError(
                "optimizer observation is not the exact snapshot portfolio context"
            )
        try:
            observed_state = to_portfolio_state(observation)
        except (PortfolioStateAdapterError, TypeError, ValueError) as error:
            raise AIStrategyError(
                "optimizer observation is not a complete valued account state"
            ) from error
        if observed_state != state:
            raise AIStrategyError(
                "optimizer request state does not equal the exact account state"
            )
    result = optimizer.optimize(request)
    if not isinstance(result, MeanCvarOptimizationResult):
        raise TypeError("optimizer must return a MeanCvarOptimizationResult")
    if result.request != request:
        raise AIStrategyError("optimizer result is bound to a different request")
    target_request = OptimizedTargetRequest(
        request_id=request.base_request.request_id,
        optimization_result=result,
        state=state,
        metadata=(
            MetadataEntry("research_snapshot_id", str(snapshot.snapshot_id)),
            MetadataEntry("strategy_boundary", "SOURCE_ONLY"),
        ),
    )
    return OptimizedTargetPortfolioFactory().create(target_request)


def build_explicit_target(
    snapshot: ResearchSnapshot,
    state: PortfolioState,
    allocations: Mapping[Symbol | str, Decimal] | Sequence[TargetAllocation],
    *,
    cash_weight: Decimal,
    constraints: PortfolioConstraints | None = None,
    source_name: str = _DEFAULT_STRATEGY_ID,
) -> TargetPortfolio:
    """Adapt explicit caller weights to the existing canonical target type.

    This function never derives weights from a proposal, price, factor, or
    benchmark.  The caller must provide every state symbol in exact order; an
    optional existing ``PortfolioConstraints`` instance performs the existing
    turnover and concentration checks.
    """

    if not isinstance(snapshot, ResearchSnapshot):
        raise TypeError("snapshot must be a ResearchSnapshot")
    if not isinstance(state, PortfolioState):
        raise TypeError("state must be a PortfolioState")
    cash_weight = _finite_decimal(cash_weight, "cash_weight")
    if not _ZERO <= cash_weight <= _ONE:
        raise AIStrategyError("cash_weight must be between zero and one")
    if not isinstance(source_name, str) or not source_name.strip():
        raise ValueError("source_name must be nonblank")
    if isinstance(allocations, Mapping):
        by_symbol = {
            _symbol(key): _finite_decimal(value, "allocation weight")
            for key, value in allocations.items()
        }
        if set(by_symbol) != set(state.symbols):
            raise AIStrategyError(
                "explicit allocations must match exact state universe"
            )
        ordered = tuple(
            TargetAllocation(symbol, by_symbol[symbol])
            for symbol in state.symbols
            if symbol in by_symbol
        )
    else:
        ordered = tuple(allocations)
        if any(not isinstance(item, TargetAllocation) for item in ordered):
            raise TypeError("allocations must contain TargetAllocation values")
    if tuple(item.symbol for item in ordered) != state.symbols:
        raise AIStrategyError(
            "explicit allocations must match the exact state universe order"
        )
    total = cash_weight + sum((item.weight for item in ordered), start=_ZERO)
    if total != _ONE:
        raise AIStrategyError("cash and symbol weights must total exactly one")
    target_id = _identity(
        "target",
        str(snapshot.snapshot_id),
        state.as_of.isoformat(),
        source_name,
        canonical_decimal(cash_weight),
        *(f"{item.symbol}:{canonical_decimal(item.weight)}" for item in ordered),
    )
    target = TargetPortfolio(
        target_id=target_id,
        as_of=state.as_of,
        allocations=ordered,
        cash_weight=cash_weight,
        source=AllocationSource.IMPORTED,
        source_name=source_name,
        metadata=(
            MetadataEntry("research_snapshot_id", str(snapshot.snapshot_id)),
            MetadataEntry("strategy_boundary", "SOURCE_ONLY"),
        ),
    )
    if constraints is not None:
        if not isinstance(constraints, PortfolioConstraints):
            raise TypeError("constraints must be PortfolioConstraints or None")
        constraints.validate_target(state, target)
    return target


__all__ = [
    "AIResearchEvaluation",
    "AIResearchStrategy",
    "AIStrategyError",
    "AIStrategyEvaluation",
    "BenchmarkAdjustmentBasis",
    "FakeStructuredProposalProvider",
    "MeanCvarOptimizer",
    "QualifiedBenchmarkEvidence",
    "StrategyDiagnostic",
    "StrategyDiagnosticKind",
    "StructuredProposalProvider",
    "StructuredStrategyProposal",
    "bind_discovery_proposal",
    "bind_walk_forward_candidate",
    "build_explicit_target",
    "optimize_target_from_mean_cvar",
]
