"""Offline Architecture 152 portfolio-manager composition campaign.

The campaign is intentionally a pure adapter around the already reviewed PM2
interfaces.  It consumes preserved bytes supplied by the caller, turns those
bytes into typed source facts with exact digests and historical witnesses,
admits a PM2C snapshot, and then composes the fake structured strategy with
the existing deterministic risk, preview, and fake reconciliation boundaries.
There is no provider, credential, network, AI, broker, scheduler, or order
effect in this module.
"""

# The campaign keeps compact fixture declarations and JSON audit records close
# to their source contract; Ruff still checks all non-line-length rules here.
# ruff: noqa: E501

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, localcontext
from enum import StrEnum
from uuid import UUID, uuid5

from trading_bot.domain import Symbol
from trading_bot.domain._validation import normalize_utc
from trading_bot.market_calendar import TradingSession
from trading_bot.market_data import (
    ALPACA_DAILY_SNAPSHOT_DESCRIPTOR,
    XNYS_CALENDAR_DESCRIPTOR,
    DailyBarCandidate,
    DailyProviderRequest,
    DailyProviderResponse,
    DailySnapshotCaptureRequest,
    SourcePayloadEvidence,
)
from trading_bot.portfolio import PortfolioConstraints, TargetPortfolio
from trading_bot.portfolio_manager.account_reconciliation import (
    SyntheticReconciliationRequest,
)
from trading_bot.portfolio_manager.ai_strategy import (
    AIResearchStrategy,
    BenchmarkAdjustmentBasis,
    FakeStructuredProposalProvider,
    QualifiedBenchmarkEvidence,
    StructuredStrategyProposal,
    build_explicit_target,
)
from trading_bot.portfolio_manager.application_service import (
    DecisionDisplay,
    OutcomePresentation,
    PipelineEvaluation,
    PreviewLegDisplay,
)
from trading_bot.portfolio_manager.brokerage import (
    BrokeragePolicy,
    BrokerageProposal,
    BrokerOrderFact,
    FactCertainty,
    FakeReconciliationBook,
    PortfolioAdoption,
    ProposalStatus,
    ReconciliationResult,
    adopt_observation,
    bind_order_plan,
    propose_target,
)
from trading_bot.portfolio_manager.decision import Action
from trading_bot.portfolio_manager.market_data import (
    BENCHMARK_MEMBERSHIP_KEY,
    AlpacaSIPSessionMappingProof,
    MarketDataFreshness,
    MarketPriceBasis,
    make_benchmark_membership_source_fact,
    make_market_price_source,
    make_market_price_sources_from_alpaca_response,
    market_raw_catalog_entries,
    membership_binding_from_source_fact,
    validate_market_price_at_cutoff,
)
from trading_bot.portfolio_manager.models import (
    AccountBinding,
    ObservationCoverage,
    ObservationProvenance,
    OrderCoverage,
    PortfolioObservation,
    PositionObservation,
    canonical_decimal,
    decimal_subtract,
)
from trading_bot.portfolio_manager.planning import OrderPlan, plan_preview
from trading_bot.portfolio_manager.research_catalog import (
    AdjustmentBasis,
    CatalogEntry,
    EntryKind,
    EvidenceBasis,
    FormulaRef,
    InputSpec,
    PeriodSpec,
    ResearchCatalog,
    ScopeSpec,
    ValueKind,
    ValueSpec,
    WindowSpec,
    simple_return,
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
    VersionAsOfWitness,
)
from trading_bot.portfolio_manager.research_features import (
    build_evidence_graph,
    calculate_ratio,
    calculate_simple_return,
)
from trading_bot.portfolio_manager.research_snapshot import (
    ResearchSnapshot,
    SnapshotSlotRequest,
)
from trading_bot.portfolio_manager.risk import (
    RiskEvaluation,
    RiskPolicy,
    evaluate_recommendations,
)
from trading_bot.portfolio_manager.sec_financial_statements import (
    SEC_FINANCIAL_FIELD_NAMESPACE,
    SECFinancialFact,
    SECFinancialField,
    extract_sec_financial_statement_bytes,
)
from trading_bot.portfolio_manager.sec_runtime_ingestion import (
    SECFinancialTarget,
    SECVerifiedFiling,
    SECVerifiedFilingMetadata,
    ingest_verified_sec_filing,
)
from trading_bot.portfolio_manager.store import PortfolioManagerStore

_CATALOG_VERSION = "pm-par2-campaign-v1"
_SOURCE_IDENTITY = "offline-byte-campaign"
_SOURCE_VERSION = "offline-byte-campaign-v1"
_NAMESPACE = UUID("64cb7d73-0b1b-5c32-9a25-d3909d7e5ca2")
_DEFAULT_ACCOUNT = hashlib.sha256(
    b"portfolio-manager/synthetic-demo-account/v1"
).hexdigest()
_ZERO = Decimal("0")
_SPY = Symbol("SPY")
_DEFAULT_TARGET_QUANTITY = Decimal("2.5")
_FIXTURE_SOURCE_STATUS = "SYNTHETIC_HISTORICAL_FIXTURE"
_FIXTURE_PUBLICATION_AT = datetime(2026, 11, 26, 18, tzinfo=UTC)
_FIXTURE_MEMBERSHIP_PUBLICATION_AT = datetime(2025, 11, 26, tzinfo=UTC)
_FIXTURE_PRIOR_SESSION = date(2026, 11, 24)
_FIXTURE_CURRENT_SESSION = date(2026, 11, 25)
_FIXTURE_FISCAL_START = date(2024, 1, 1)
_FIXTURE_FISCAL_END = date(2024, 12, 31)


@dataclass(frozen=True, slots=True)
class _ParsedFinancialFixture:
    """Parsed SEC facts retained with their exact filing/fact lineage."""

    revenue: SECFinancialFact
    income: SECFinancialFact


def _default_financial_bytes() -> bytes:
    """Return the checked-in, offline XBRL fixture consumed by the parser."""

    return b"""<?xml version="1.0" encoding="UTF-8"?>
<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
 xmlns:iso4217="http://www.xbrl.org/2003/iso4217"
 xmlns:us-gaap="http://fasb.org/us-gaap/2018-01-31">
 <xbrli:context id="annual"><xbrli:entity><xbrli:identifier
 scheme="http://www.sec.gov/CIK">0000000001</xbrli:identifier></xbrli:entity>
 <xbrli:period><xbrli:startDate>2024-01-01</xbrli:startDate><xbrli:endDate>2024-12-31</xbrli:endDate></xbrli:period></xbrli:context>
 <xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
 <us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax id="revenue" contextRef="annual" unitRef="usd" decimals="-3">100</us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax>
 <us-gaap:NetIncomeLoss id="income" contextRef="annual" unitRef="usd" decimals="-3">12</us-gaap:NetIncomeLoss>
</xbrli:xbrl>"""


def _default_portfolio_bytes() -> bytes:
    """Return the account-bound, matched-window NAV fixture."""

    return (f"PMNAV|{_DEFAULT_ACCOUNT}|2026-11-24|2026-11-25|10000|10500").encode(
        "ascii"
    )


class CampaignStatus(StrEnum):
    """Typed scenario statuses accepted by the offline fixture adapter."""

    AVAILABLE = "AVAILABLE"
    MISSING = "MISSING"
    STALE = "STALE"
    UNSUPPORTED = "UNSUPPORTED"
    CONFLICTED = "CONFLICTED"
    INVALID = "INVALID"
    NOT_YET_AVAILABLE = "NOT_YET_AVAILABLE"


@dataclass(frozen=True, slots=True)
class CampaignScenario:
    """Pure fixture controls; none grant an external-effect capability."""

    financial_status: CampaignStatus = CampaignStatus.AVAILABLE
    technical_status: CampaignStatus = CampaignStatus.AVAILABLE
    target_quantity: Decimal | None = None
    fabricated_ai_references: bool = False
    reconciliation_certainty: FactCertainty = FactCertainty.CONFIRMED

    def __post_init__(self) -> None:
        for name in ("financial_status", "technical_status"):
            value = getattr(self, name)
            if isinstance(value, str):
                try:
                    value = CampaignStatus(value)
                except ValueError as error:
                    raise ValueError(f"unsupported {name}") from error
                object.__setattr__(self, name, value)
            if not isinstance(value, CampaignStatus):
                raise TypeError(f"{name} must be CampaignStatus")
        if self.target_quantity is not None:
            if (
                not isinstance(self.target_quantity, Decimal)
                or not self.target_quantity.is_finite()
            ):
                raise TypeError("target_quantity must be a finite Decimal or None")
            if self.target_quantity < _ZERO:
                raise ValueError("target_quantity must be nonnegative")
        if not isinstance(self.fabricated_ai_references, bool):
            raise TypeError("fabricated_ai_references must be bool")
        if not isinstance(self.reconciliation_certainty, FactCertainty):
            raise TypeError("reconciliation_certainty must be FactCertainty")


@dataclass(frozen=True, slots=True)
class CampaignArtifacts:
    """All pure intermediate products retained for focused verification."""

    snapshot: ResearchSnapshot
    graph: EvidenceGraph
    financial_fact_ids: tuple[UUID, ...]
    financial_feature_id: UUID
    technical_fact_ids: tuple[UUID, ...]
    technical_feature_id: UUID
    financial_digest: str
    market_digest: str
    portfolio_digest: str | None
    adoption: PortfolioAdoption
    proposal: BrokerageProposal
    allocation_target: TargetPortfolio | None
    allocation_proposal: BrokerageProposal | None
    plan: OrderPlan
    reconciliation: ReconciliationResult | None
    replay_reconciliation: ReconciliationResult | None
    evaluation: PipelineEvaluation


class CampaignPipeline:
    """Callable pipeline consumed by ``PortfolioManagerApplicationService``."""

    def __init__(
        self,
        *,
        scenario: CampaignScenario | None = None,
        account_binding: AccountBinding | None = None,
        financial_bytes: bytes = _default_financial_bytes(),
        market_bytes: bytes = b"SPY|500|520|SP500|100|103",
        portfolio_bytes: bytes | None = _default_portfolio_bytes(),
        reconciliation_store: PortfolioManagerStore | None = None,
    ) -> None:
        self.scenario = scenario or CampaignScenario()
        self.account_binding = account_binding or AccountBinding(_DEFAULT_ACCOUNT)
        if type(financial_bytes) is not bytes or not financial_bytes:
            raise TypeError("financial_bytes must be nonempty bytes")
        if type(market_bytes) is not bytes or not market_bytes:
            raise TypeError("market_bytes must be nonempty bytes")
        if portfolio_bytes is not None and (
            type(portfolio_bytes) is not bytes or not portfolio_bytes
        ):
            raise TypeError("portfolio_bytes must be nonempty bytes or None")
        if reconciliation_store is not None and not isinstance(
            reconciliation_store, PortfolioManagerStore
        ):
            raise TypeError(
                "reconciliation_store must be PortfolioManagerStore or None"
            )
        if (
            reconciliation_store is not None
            and reconciliation_store.account_fingerprint
            != self.account_binding.fingerprint
        ):
            raise ValueError("reconciliation store account does not match campaign")
        self.financial_bytes = financial_bytes
        self.market_bytes = market_bytes
        self.portfolio_bytes = portfolio_bytes
        self.reconciliation_store = reconciliation_store
        self._last_run: CampaignArtifacts | None = None

    @property
    def last_run(self) -> CampaignArtifacts | None:
        return self._last_run

    def __call__(
        self, observation: PortfolioObservation, *, decision_at: datetime
    ) -> PipelineEvaluation:
        run = compose_campaign(
            observation,
            decision_at=decision_at,
            scenario=self.scenario,
            account_binding=self.account_binding,
            financial_bytes=self.financial_bytes,
            market_bytes=self.market_bytes,
            portfolio_bytes=self.portfolio_bytes,
        )
        if (
            self.reconciliation_store is not None
            and run.proposal.ready_for_manual_approval
        ):
            facts = tuple(
                _broker_fact(
                    run.proposal,
                    trade,
                    self.scenario.reconciliation_certainty,
                    observation.observed_at,
                    ordinal=ordinal,
                )
                for ordinal, trade in enumerate(run.proposal.trades)
            )
            evaluation = replace(
                run.evaluation,
                reconciliation_request=SyntheticReconciliationRequest(
                    run.proposal,
                    facts,
                    decision_at,
                ),
            )
            run = replace(run, evaluation=evaluation)
        self._last_run = run
        return run.evaluation


class CampaignObservationSource:
    """Known-complete offline observation used by the composed desktop demo."""

    def __init__(self, *, clock=None) -> None:  # type: ignore[no-untyped-def]
        self._clock = clock or (lambda: datetime.now(UTC))

    def observe(self) -> PortfolioObservation:
        stamp = normalize_utc(self._clock(), "observed_at")
        return PortfolioObservation(
            observed_at=stamp,
            account_fingerprint=_DEFAULT_ACCOUNT,
            observed_account_fingerprint=_DEFAULT_ACCOUNT,
            broker_reported_equity=Decimal("6070"),
            broker_reported_position_value=Decimal("2070"),
            cash=Decimal("4000"),
            buying_power=Decimal("4000"),
            unleveraged_buying_power=Decimal("4000"),
            positions=(
                PositionObservation(
                    symbol=Symbol("SPY"),
                    quantity=Decimal("3.25"),
                    available_to_sell=Decimal("3.25"),
                    average_cost=Decimal("450"),
                    current_price=Decimal("520"),
                    price_observed_at=stamp,
                    supported=True,
                ),
                PositionObservation(
                    symbol=Symbol("TLT"),
                    quantity=Decimal("4"),
                    available_to_sell=Decimal("4"),
                    average_cost=Decimal("90"),
                    current_price=Decimal("95"),
                    price_observed_at=stamp,
                    supported=True,
                ),
            ),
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


def compose_campaign(
    observation: PortfolioObservation,
    *,
    decision_at: datetime,
    scenario: CampaignScenario | None = None,
    account_binding: AccountBinding | None = None,
    financial_bytes: bytes = _default_financial_bytes(),
    market_bytes: bytes = b"SPY|500|520|SP500|100|103",
    portfolio_bytes: bytes | None = _default_portfolio_bytes(),
) -> CampaignArtifacts:
    """Compose one effect-free, snapshot-bound campaign evaluation."""

    if not isinstance(observation, PortfolioObservation):
        raise TypeError("observation must be PortfolioObservation")
    decision_at = normalize_utc(decision_at, "decision_at")
    scenario = scenario or CampaignScenario()
    binding = account_binding or AccountBinding(_DEFAULT_ACCOUNT)
    if type(financial_bytes) is not bytes or not financial_bytes:
        raise TypeError("financial_bytes must be nonempty bytes")
    if type(market_bytes) is not bytes or not market_bytes:
        raise TypeError("market_bytes must be nonempty bytes")
    if portfolio_bytes is not None and (
        type(portfolio_bytes) is not bytes or not portfolio_bytes
    ):
        raise TypeError("portfolio_bytes must be nonempty bytes or None")

    cutoff = observation.observed_at
    financial_digest = hashlib.sha256(financial_bytes).hexdigest()
    market_digest = hashlib.sha256(market_bytes).hexdigest()
    portfolio_digest = (
        None if portfolio_bytes is None else hashlib.sha256(portfolio_bytes).hexdigest()
    )
    catalog, entries = _catalog()
    financial_subject = EvidenceSubject(
        symbol=_SPY,
        issuer_id="offline-issuer-spy",
        security_id="offline-security-spy",
        share_class="common",
    )
    fixture_published = cutoff >= _FIXTURE_PUBLICATION_AT
    parsed_financial = _parse_financial_bytes(
        financial_bytes,
        cutoff if fixture_published else _FIXTURE_PUBLICATION_AT,
    )
    financial_status = (
        CampaignStatus.NOT_YET_AVAILABLE
        if not fixture_published
        and scenario.financial_status is CampaignStatus.AVAILABLE
        and parsed_financial is not None
        else scenario.financial_status
        if parsed_financial is not None
        else CampaignStatus.INVALID
    )
    financial_revenue = _financial_fact(
        entries["revenue"],
        financial_subject,
        None if parsed_financial is None else parsed_financial.revenue,
        status=financial_status,
        digest=financial_digest,
        observed_at=decision_at,
        record_suffix="revenue",
    )
    financial_income = _financial_fact(
        entries["income"],
        financial_subject,
        None if parsed_financial is None else parsed_financial.income,
        status=financial_status,
        digest=financial_digest,
        observed_at=decision_at,
        record_suffix="income",
    )

    session = TradingSession(_FIXTURE_CURRENT_SESSION)
    prior_session = TradingSession(_FIXTURE_PRIOR_SESSION)
    published_at = _FIXTURE_PUBLICATION_AT
    # The account observation remains bound to ``cutoff``. Source receipt is
    # the supplied current read/calculation timestamp, which may legitimately
    # materialize after the historical cutoff.
    received_at = decision_at
    source_publication_at = published_at if fixture_published else None
    prior_market, current_market, benchmark_return = _parse_market_bytes(
        market_bytes,
        entries["market"],
        prior_session,
        session,
        status=scenario.technical_status,
        digest=market_digest,
        published_at=source_publication_at,
        received_at=received_at,
    )
    portfolio_subject = EvidenceSubject(
        portfolio_account_id=observation.account_fingerprint,
        scope="portfolio_nav",
    )
    portfolio_nav = _parse_portfolio_bytes(
        portfolio_bytes,
        entries["portfolio_nav"],
        portfolio_subject,
        expected_account=binding.fingerprint,
        prior_session=prior_session,
        current_session=session,
        digest=portfolio_digest,
        published_at=source_publication_at,
        received_at=received_at,
    )

    membership = make_benchmark_membership_source_fact(
        entry=entries["membership"],
        benchmark="PM-PAR2",
        members=("SPY",),
        effective_at=datetime.combine(_FIXTURE_PRIOR_SESSION, time.min, UTC),
        available_at=_FIXTURE_MEMBERSHIP_PUBLICATION_AT,
        observed_at=received_at,
        source_identity=_SOURCE_IDENTITY,
        source_version=_SOURCE_VERSION,
        source_record_id=f"membership-{market_digest[:16]}",
        source_content_digest=market_digest,
    )
    membership, membership_witness = _attach_witness(
        membership, _FIXTURE_MEMBERSHIP_PUBLICATION_AT
    )
    prior_market = _attach_market_witness(prior_market, source_publication_at)
    current_market = _attach_market_witness(current_market, source_publication_at)

    financial_feature = calculate_ratio(
        entries["financial_margin"],
        financial_income,
        financial_revenue,
        calculated_at=decision_at,
    )
    technical_feature = calculate_simple_return(
        entries["technical_return"],
        prior_market.source_fact,
        current_market.source_fact,
        calculated_at=decision_at,
    )
    benchmark_subject = EvidenceSubject(symbol=_SPY, scope="benchmark")
    benchmark_status = (
        technical_feature.status
        if technical_feature.status is not AvailabilityStatus.AVAILABLE
        else AvailabilityStatus.AVAILABLE
        if benchmark_return is not None
        else AvailabilityStatus.MISSING
    )
    benchmark_fact = _benchmark_fact(
        entries["benchmark"],
        benchmark_subject,
        benchmark_return,
        status=benchmark_status,
        digest=market_digest,
        published_at=published_at,
        received_at=received_at,
        window_start=datetime.combine(_FIXTURE_PRIOR_SESSION, time.min, UTC),
        window_end=datetime.combine(_FIXTURE_CURRENT_SESSION, time.min, UTC)
        + timedelta(days=1),
        unavailable_outcome=(
            technical_feature.outcome
            if technical_feature.status is not AvailabilityStatus.AVAILABLE
            else None
        ),
    )
    benchmark_witness = None
    if benchmark_fact.status is AvailabilityStatus.AVAILABLE:
        benchmark_fact, benchmark_witness = _attach_witness(
            benchmark_fact, published_at
        )
    graph = build_evidence_graph(
        catalog,
        (
            membership,
            financial_revenue,
            financial_income,
            prior_market.source_fact,
            current_market.source_fact,
            portfolio_nav,
            financial_feature,
            technical_feature,
            benchmark_fact,
        ),
    )
    validate_market_price_at_cutoff(
        prior_market,
        cutoff,
        SnapshotMode.HISTORICAL_RECONSTRUCTION,
        witness=prior_market.source_fact.as_of_witness,
    )
    validate_market_price_at_cutoff(
        current_market,
        cutoff,
        SnapshotMode.HISTORICAL_RECONSTRUCTION,
        witness=current_market.source_fact.as_of_witness,
    )
    membership_binding = membership_binding_from_source_fact(membership)
    slots = (
        _slot(entries["financial_margin"], financial_subject, financial_feature),
        _slot(
            entries["technical_return"],
            prior_market.source_fact.subject,
            technical_feature,
        ),
        _slot(entries["benchmark"], benchmark_subject, benchmark_fact),
        _slot(entries["portfolio_nav"], portfolio_subject, portfolio_nav),
    )
    witnesses = tuple(
        witness
        for fact, witness in (
            (membership, membership_witness),
            (financial_revenue, financial_revenue.as_of_witness),
            (financial_income, financial_income.as_of_witness),
            (prior_market.source_fact, prior_market.source_fact.as_of_witness),
            (current_market.source_fact, current_market.source_fact.as_of_witness),
            (portfolio_nav, portfolio_nav.as_of_witness),
            (benchmark_fact, benchmark_witness),
        )
        if witness is not None
        and fact.observed_at is not None
        and fact.observed_at > cutoff
    )
    snapshot = ResearchSnapshot.admit(
        graph=graph,
        decision_cutoff=cutoff,
        mode=SnapshotMode.HISTORICAL_RECONSTRUCTION,
        universe=("SPY",),
        membership=membership_binding,
        slots=slots,
        portfolio_observation=observation,
        version_witnesses=witnesses,
        calculation_audit_at=decision_at,
    )

    adoption = adopt_observation(observation, binding, as_of=decision_at)
    allocation_target = None
    allocation_proposal = None
    allocated_quantity = None
    if (
        adoption.usable
        and financial_feature.status is AvailabilityStatus.AVAILABLE
        and technical_feature.status is AvailabilityStatus.AVAILABLE
    ):
        allocation_target = _deterministic_target(
            snapshot, adoption, scenario.target_quantity
        )
        allocation_proposal = propose_target(
            adoption,
            allocation_target,
            policy=BrokeragePolicy(
                constraints=PortfolioConstraints(
                    maximum_position_weight=Decimal("0.25")
                )
            ),
            as_of=decision_at,
        )
        state = adoption.state
        if state is not None and allocation_proposal.status is ProposalStatus.READY:
            allocated_quantity = next(
                item.weight * state.equity / position.current_price
                for item, position in zip(
                    allocation_target.allocations, state.positions, strict=True
                )
                if item.symbol == _SPY
            )

    actual_refs = (financial_feature.evidence_id, technical_feature.evidence_id)
    refs = (
        (UUID(int=1), UUID(int=2)) if scenario.fabricated_ai_references else actual_refs
    )
    position = next(
        (item for item in observation.positions if item.symbol == _SPY), None
    )
    current_quantity = _ZERO if position is None else position.quantity
    target_quantity = allocated_quantity
    if target_quantity is None:
        target_quantity = current_quantity
    allocation_accepted = (
        allocation_proposal is not None
        and allocation_proposal.status is ProposalStatus.READY
    )
    if not allocation_accepted:
        action = Action.HOLD
        proposal_target = None
    elif target_quantity == current_quantity:
        action = Action.HOLD
        proposal_target = None
    elif target_quantity < current_quantity:
        action = Action.REDUCE
        proposal_target = target_quantity
    else:
        action = Action.BUY
        proposal_target = target_quantity
    evidence_available = (
        allocation_accepted
        and financial_feature.status is AvailabilityStatus.AVAILABLE
        and technical_feature.status is AvailabilityStatus.AVAILABLE
    )
    allocation_diagnostics = _allocation_diagnostics(allocation_proposal)
    if not allocation_accepted:
        rationale = "Allocation was not accepted; no order recommendation was emitted."
    else:
        rationale = (
            "Deterministic fake strategy bound to admitted financial and technical "
            "evidence."
        )
    provider = FakeStructuredProposalProvider(
        (
            StructuredStrategyProposal(
                _SPY,
                action,
                proposal_target,
                rationale,
                refs,
                expected_return=(
                    technical_feature.value
                    if isinstance(technical_feature.value, Decimal)
                    else None
                ),
                evidence_available=evidence_available,
            ),
        )
    )
    benchmark = None
    if benchmark_fact.status is AvailabilityStatus.AVAILABLE:
        benchmark = QualifiedBenchmarkEvidence(
            snapshot.snapshot_id,
            entries["benchmark"],
            benchmark_subject,
            "S&P 500",
            BenchmarkAdjustmentBasis.TOTAL_RETURN,
            (benchmark_fact.evidence_id,),
            datetime.combine(_FIXTURE_PRIOR_SESSION, time.min, UTC),
            datetime.combine(_FIXTURE_CURRENT_SESSION, time.min, UTC)
            + timedelta(days=1),
            cutoff,
            return_value=benchmark_fact.value,
            source_version=_SOURCE_VERSION,
        )
    ai = AIResearchStrategy(provider).evaluate(
        snapshot, observation=observation, benchmark=benchmark, decision_at=decision_at
    )
    risk = evaluate_recommendations(
        observation,
        ai.research_input,
        ai.decision_batch,
        RiskPolicy(),
        decision_at=decision_at,
    )
    plan = plan_preview(observation, ai.decision_batch, risk)
    proposal = bind_order_plan(adoption, ai.decision_batch, plan, as_of=decision_at)
    reconciliation = None
    replay_reconciliation = None
    if proposal.ready_for_manual_approval:
        book = FakeReconciliationBook()
        facts = tuple(
            _broker_fact(
                proposal,
                trade,
                scenario.reconciliation_certainty,
                decision_at,
                ordinal=ordinal,
            )
            for ordinal, trade in enumerate(proposal.trades)
        )
        for fact in facts:
            reconciliation = book.apply(proposal, fact, as_of=decision_at)
        restored = book.recover()
        for fact in facts:
            replay_reconciliation = restored.apply(proposal, fact, as_of=decision_at)
    presentation = _presentation(
        observation,
        ai,
        risk,
        plan,
        allocation_diagnostics=allocation_diagnostics,
    )
    audit = _audit(
        snapshot,
        graph,
        ai,
        risk,
        plan,
        proposal,
        reconciliation,
        replay_reconciliation,
        financial_digest,
        market_digest,
        portfolio_digest,
        allocation_target,
        allocation_proposal,
        allocation_diagnostics,
        observation_at=cutoff,
        calculation_at=decision_at,
    )
    evaluation = PipelineEvaluation(
        presentation=presentation,
        semantic_inputs={
            "campaign": "PM-PAR2-OFFLINE",
            "semantic_key_version": "PM-PAR3-DURABLE-INTENT/v1",
            "catalog_id": str(snapshot.catalog_id),
            "strategy_id": presentation.strategy_id,
            "strategy_version": presentation.strategy_version,
            "financial_digest": financial_digest,
            "market_digest": market_digest,
            "portfolio_digest": portfolio_digest,
            "financial_status": financial_feature.status.value,
            "technical_status": technical_feature.status.value,
            "benchmark_status": benchmark_fact.status.value,
            "benchmark_adjustment_basis": (
                BenchmarkAdjustmentBasis.TOTAL_RETURN.value
                if benchmark_fact.status is AvailabilityStatus.AVAILABLE
                else None
            ),
            "scenario_financial_status": scenario.financial_status.value,
            "scenario_technical_status": scenario.technical_status.value,
            "scenario_fabricated_ai_references": (scenario.fabricated_ai_references),
            "scenario_reconciliation_certainty": (
                scenario.reconciliation_certainty.value
            ),
            "target_quantity": canonical_decimal(target_quantity),
            "allocation_target": None
            if allocation_target is None
            else {
                "allocations": [
                    {
                        "symbol": str(item.symbol),
                        "weight": canonical_decimal(item.weight),
                    }
                    for item in allocation_target.allocations
                ],
                "cash_weight": canonical_decimal(allocation_target.cash_weight),
                "source": allocation_target.source.value,
            },
            "allocation_status": None
            if allocation_proposal is None
            else allocation_proposal.status.value,
            "allocation_diagnostics": list(allocation_diagnostics),
        },
        audit_payload=audit,
    )
    return CampaignArtifacts(
        snapshot=snapshot,
        graph=graph,
        financial_fact_ids=(
            financial_revenue.evidence_id,
            financial_income.evidence_id,
        ),
        financial_feature_id=financial_feature.evidence_id,
        technical_fact_ids=(
            prior_market.source_fact.evidence_id,
            current_market.source_fact.evidence_id,
        ),
        technical_feature_id=technical_feature.evidence_id,
        financial_digest=financial_digest,
        market_digest=market_digest,
        portfolio_digest=portfolio_digest,
        adoption=adoption,
        proposal=proposal,
        plan=plan,
        allocation_target=allocation_target,
        allocation_proposal=allocation_proposal,
        reconciliation=reconciliation,
        replay_reconciliation=replay_reconciliation,
        evaluation=evaluation,
    )


def _parse_financial_bytes(
    raw: bytes, cutoff: datetime
) -> _ParsedFinancialFixture | None:
    """Parse exact supplied XBRL bytes through the offline runtime seam."""

    digest = hashlib.sha256(raw).hexdigest()
    accession = "0000000001-24-000001"
    document_name = "pm-par2-financial.xml"
    try:
        report = extract_sec_financial_statement_bytes(
            raw,
            expected_sha256=digest,
            expected_length=len(raw),
            accession=accession,
            document_name=document_name,
            expected_cik="0000000001",
        )
        publication = _FIXTURE_PUBLICATION_AT
        filing = SECVerifiedFiling(
            SECVerifiedFilingMetadata(
                issuer_cik="0000000001",
                accession=accession,
                form="10-K",
                filing_date=date(2025, 1, 1),
                period_end=_FIXTURE_FISCAL_END,
                document_name=document_name,
                document_sha256=digest,
                document_length=len(raw),
                publication_at=publication,
            ),
            report,
        )
        ingestion = ingest_verified_sec_filing(
            (filing,),
            issuer_cik="0000000001",
            form="10-K",
            period_end=_FIXTURE_FISCAL_END,
            cutoff=cutoff,
            targets=(
                SECFinancialTarget(
                    SECFinancialField.REVENUE_EXCLUDING_ASSESSED_TAX,
                    _FIXTURE_FISCAL_START,
                    _FIXTURE_FISCAL_END,
                    expected_namespace=SEC_FINANCIAL_FIELD_NAMESPACE,
                ),
                SECFinancialTarget(
                    SECFinancialField.NET_INCOME,
                    _FIXTURE_FISCAL_START,
                    _FIXTURE_FISCAL_END,
                    expected_namespace=SEC_FINANCIAL_FIELD_NAMESPACE,
                ),
            ),
        )
        values = tuple(item.fact.signed_decimal_value for item in ingestion.targets)
        if any(not isinstance(value, Decimal) for value in values):
            return None
        return _ParsedFinancialFixture(
            revenue=ingestion.targets[0].fact,
            income=ingestion.targets[1].fact,
        )
    except (TypeError, ValueError):
        # Malformed or unsupported bytes remain unavailable; no fixture values
        # are substituted after the parser rejects the exact input.
        return None


def _parse_market_bytes(
    raw: bytes,
    entry: CatalogEntry,
    prior_session: TradingSession,
    current_session: TradingSession,
    *,
    status: CampaignStatus,
    digest: str,
    published_at: datetime | None,
    received_at: datetime,
):
    """Parse ``SYMBOL|prior_close|current_close`` via the typed market adapter."""

    try:
        fields = raw.decode("ascii").split("|")
        if len(fields) not in {3, 6} or fields[0] != "SPY":
            raise ValueError("market fixture shape")
        prior_value, current_value = (Decimal(fields[1]), Decimal(fields[2]))
        if prior_value <= 0 or current_value <= 0:
            raise ValueError("market fixture prices")
        benchmark_return = None
        if len(fields) == 6:
            if fields[3] != "SP500":
                raise ValueError("benchmark fixture identity")
            benchmark_return = simple_return(Decimal(fields[4]), Decimal(fields[5]))
            if benchmark_return is None:
                raise ValueError("benchmark fixture prices")
        responses = []
        for close, session in (
            (prior_value, prior_session),
            (current_value, current_session),
        ):
            request_at = datetime.combine(
                session.session_date + timedelta(days=1), time.min, UTC
            ).replace(hour=18)
            # A pre-publication fixture is typed NOT_YET_AVAILABLE below. Keep
            # the discarded adapter envelope internally valid without claiming
            # that a source read happened at this synthetic future instant.
            responses.append(
                _market_response(raw, close, session, max(received_at, request_at))
            )
        sources = []
        for response, session in zip(
            responses, (prior_session, current_session), strict=True
        ):
            proof = AlpacaSIPSessionMappingProof(
                proof_id="pm-par2-close-map",
                proof_version="v1",
                source_identity=_SOURCE_IDENTITY,
                source_version=_SOURCE_VERSION,
                payload_sha256=digest,
                session=session,
                symbols=(_SPY,),
                qualified=True,
            )
            sources.extend(
                make_market_price_sources_from_alpaca_response(
                    response,
                    entry=entry,
                    expected_symbols=(_SPY,),
                    expected_session=session,
                    source_identity=_SOURCE_IDENTITY,
                    source_version=_SOURCE_VERSION,
                    publication_at=published_at,
                    mapping_proof=proof,
                )
            )
        prior_source, current_source = sources
        if status is not CampaignStatus.AVAILABLE or published_at is None:
            unavailable_status = (
                status
                if status is not CampaignStatus.AVAILABLE
                else CampaignStatus.NOT_YET_AVAILABLE
            )
            prior_source = _market_unavailable(prior_source, unavailable_status)
            current_source = _market_unavailable(current_source, unavailable_status)
        return prior_source, current_source, benchmark_return
    except (TypeError, ValueError):
        return (
            _market_invalid(entry, prior_session, digest, "prior"),
            _market_invalid(entry, current_session, digest, "current"),
            None,
        )


def _parse_portfolio_bytes(
    raw: bytes | None,
    entry: CatalogEntry,
    subject: EvidenceSubject,
    *,
    expected_account: str,
    prior_session: TradingSession,
    current_session: TradingSession,
    digest: str | None,
    published_at: datetime | None,
    received_at: datetime,
) -> SourceFact:
    """Parse an account-bound NAV total-return fixture for the exact sessions."""

    if raw is None:
        return _portfolio_fact(
            entry,
            subject,
            None,
            status=AvailabilityStatus.MISSING,
            digest=None,
            prior_session=prior_session,
            current_session=current_session,
            published_at=published_at,
            received_at=received_at,
        )
    try:
        fields = raw.decode("ascii").split("|")
        if len(fields) != 6 or fields[0] != "PMNAV":
            raise ValueError("portfolio NAV fixture shape")
        account, start_text, end_text = fields[1:4]
        start_date = date.fromisoformat(start_text)
        end_date = date.fromisoformat(end_text)
        if (
            account != expected_account
            or subject.portfolio_account_id != expected_account
            or start_date != prior_session.session_date
            or end_date != current_session.session_date
        ):
            raise ValueError("portfolio NAV account or window mismatch")
        start_value = Decimal(fields[4])
        end_value = Decimal(fields[5])
        if start_value <= _ZERO or end_value <= _ZERO:
            raise ValueError("portfolio NAV values must be positive")
        value = simple_return(start_value, end_value)
        if value is None:
            raise ValueError("portfolio NAV return unavailable")
        fact = _portfolio_fact(
            entry,
            subject,
            value,
            status=(
                AvailabilityStatus.AVAILABLE
                if published_at is not None
                else AvailabilityStatus.NOT_YET_AVAILABLE
            ),
            digest=digest,
            prior_session=prior_session,
            current_session=current_session,
            published_at=published_at,
            received_at=received_at,
        )
        return (
            _attach_witness(fact, published_at)[0] if published_at is not None else fact
        )
    except (TypeError, ValueError):
        return _portfolio_fact(
            entry,
            subject,
            None,
            status=AvailabilityStatus.INVALID,
            digest=digest,
            prior_session=prior_session,
            current_session=current_session,
            published_at=published_at,
            received_at=received_at,
        )


def _portfolio_fact(
    entry: CatalogEntry,
    subject: EvidenceSubject,
    value: Decimal | None,
    *,
    status: AvailabilityStatus,
    digest: str | None,
    prior_session: TradingSession,
    current_session: TradingSession,
    published_at: datetime | None,
    received_at: datetime,
) -> SourceFact:
    if status is AvailabilityStatus.AVAILABLE:
        outcome = EvidenceOutcome(status, value)
        available_at, observed_at = published_at, received_at
    else:
        reason = (
            AvailabilityReason.MISSING_REQUIRED_INPUT
            if status is AvailabilityStatus.MISSING
            else AvailabilityReason.NOT_YET_AVAILABLE_PUBLICATION
            if status is AvailabilityStatus.NOT_YET_AVAILABLE
            else AvailabilityReason.INVALID_MALFORMED
        )
        outcome = EvidenceOutcome(status, reasons=(reason,))
        available_at = observed_at = None
    return SourceFact(
        entry=entry,
        subject=subject,
        source_identity=_SOURCE_IDENTITY,
        source_version=_SOURCE_VERSION,
        outcome=outcome,
        timeframe=EvidenceTimeframe(
            EvidenceTimeframeKind.SESSION,
            datetime.combine(prior_session.session_date, time.min, UTC),
            datetime.combine(current_session.session_date, time.min, UTC)
            + timedelta(days=1),
            anchor="PM-PAR2-NAV-WINDOW",
        ),
        available_at=available_at,
        observed_at=observed_at,
        effective_at=published_at if status is AvailabilityStatus.AVAILABLE else None,
        source_record_id=f"portfolio-nav-{digest or 'missing'}",
        source_content_digest=digest,
    )


def _market_response(
    raw: bytes, close: Decimal, session: TradingSession, received_at: datetime
) -> DailyProviderResponse:
    capture = DailySnapshotCaptureRequest(
        request_id=uuid5(
            _NAMESPACE,
            f"capture:{hashlib.sha256(raw).hexdigest()}:{session.session_date}",
        ),
        symbols=(_SPY,),
        # The frozen request is made after this exact session's regular close,
        # so the adapter derives this session rather than a later one.
        requested_at=datetime.combine(
            session.session_date + timedelta(days=1), datetime.min.time(), UTC
        ).replace(hour=18),
        calendar=XNYS_CALENDAR_DESCRIPTOR,
    )
    request = DailyProviderRequest(
        capture_request=capture,
        target_session=session,
        provider=ALPACA_DAILY_SNAPSHOT_DESCRIPTOR,
    )
    close_at = datetime.combine(session.session_date, datetime.min.time(), UTC).replace(
        hour=21
    )
    candidate = DailyBarCandidate(
        response_ordinal=0,
        symbol=_SPY,
        session=session,
        timestamp=close_at,
        open=close,
        high=close,
        low=close,
        close=close,
        volume=100,
    )
    return DailyProviderResponse(
        request=request,
        candidates=(candidate,),
        captured_at=received_at,
        provider_as_of=None,
        provider_request_id=f"pm-par2-{session.session_date}",
        source_payload=SourcePayloadEvidence(
            sha256=hashlib.sha256(raw).hexdigest(),
            byte_length=len(raw),
            media_type="application/octet-stream",
        ),
        pagination_complete=True,
    )


def _market_unavailable(source, status: CampaignStatus):
    mapped = {
        CampaignStatus.MISSING: (
            AvailabilityStatus.MISSING,
            (AvailabilityReason.MISSING_REQUIRED_INPUT,),
            None,
        ),
        CampaignStatus.STALE: (
            AvailabilityStatus.STALE,
            (AvailabilityReason.STALE_NAMED_RULE,),
            "campaign-freshness-v1",
        ),
        CampaignStatus.UNSUPPORTED: (
            AvailabilityStatus.UNSUPPORTED,
            (AvailabilityReason.UNSUPPORTED_NONAPPLICABLE,),
            None,
        ),
        CampaignStatus.CONFLICTED: (
            AvailabilityStatus.INVALID,
            (AvailabilityReason.INVALID_MALFORMED,),
            None,
        ),
        CampaignStatus.INVALID: (
            AvailabilityStatus.INVALID,
            (AvailabilityReason.INVALID_MALFORMED,),
            None,
        ),
        CampaignStatus.NOT_YET_AVAILABLE: (
            AvailabilityStatus.NOT_YET_AVAILABLE,
            (AvailabilityReason.NOT_YET_AVAILABLE_PUBLICATION,),
            None,
        ),
    }[status]
    fact = replace(
        source.source_fact,
        outcome=EvidenceOutcome(mapped[0], reasons=mapped[1], freshness_rule=mapped[2]),
        available_at=None,
        observed_at=None,
        as_of_witness=None,
    )
    return replace(
        source,
        source_fact=fact,
        freshness=MarketDataFreshness(
            status.value if status is not CampaignStatus.CONFLICTED else "INVALID"
        ),
    )


def _market_invalid(
    entry: CatalogEntry, session: TradingSession, digest: str, suffix: str
):
    source = make_market_price_source(
        entry=entry,
        symbol=_SPY,
        session=session,
        basis=MarketPriceBasis.RAW,
        close=None,
        source_identity=_SOURCE_IDENTITY,
        source_version=_SOURCE_VERSION,
        available_at=None,
        observed_at=None,
        source_record_id=f"market-{digest[:16]}-{suffix}",
        source_content_digest=digest,
        freshness=MarketDataFreshness.INVALID,
        session_complete=True,
    )
    return source


def _catalog() -> tuple[ResearchCatalog, dict[str, CatalogEntry]]:
    market_entries = {
        item.key: item for item in market_raw_catalog_entries(_CATALOG_VERSION)
    }
    financial_basis = EvidenceBasis(
        "SEC_FISCAL", data_basis="OFFLINE_BYTES", reporting_basis="SYNTHETIC"
    )
    financial_spec = ValueSpec(ValueKind.DECIMAL, "amount", "USD")
    revenue = CatalogEntry(
        _CATALOG_VERSION,
        "raw.financial.revenue",
        "1",
        "campaign_financial",
        EntryKind.RAW,
        value_spec=financial_spec,
        scope=ScopeSpec("security"),
        period_basis=PeriodSpec("annual_fiscal_period", anchor="period_end"),
        window=WindowSpec("one_exact_document"),
        basis=financial_basis,
    )
    income = replace(revenue, key="raw.financial.net_income")
    fraction_spec = ValueSpec(ValueKind.DECIMAL, "fraction")
    margin = CatalogEntry(
        _CATALOG_VERSION,
        "derived.financial.net_margin",
        "1",
        "campaign_financial",
        EntryKind.DERIVED,
        FormulaRef("campaign.ratio", "1"),
        inputs=(
            InputSpec(
                income.key,
                income.version,
                "numerator",
                entry_id=income.entry_id,
                value_spec=income.value_spec,
                basis=income.basis,
            ),
            InputSpec(
                revenue.key,
                revenue.version,
                "denominator",
                entry_id=revenue.entry_id,
                value_spec=revenue.value_spec,
                basis=revenue.basis,
            ),
        ),
        value_spec=fraction_spec,
        scope=ScopeSpec("security"),
        period_basis=PeriodSpec("annual_fiscal_period", anchor="period_end"),
        window=WindowSpec("one_exact_document"),
        basis=financial_basis,
    )
    market = market_entries["raw.price.close.unadjusted"]
    benchmark = CatalogEntry(
        _CATALOG_VERSION,
        "raw.benchmark.total_return",
        "1",
        "campaign_benchmark",
        EntryKind.RAW,
        value_spec=ValueSpec(ValueKind.DECIMAL, "fraction"),
        scope=ScopeSpec("benchmark"),
        period_basis=PeriodSpec("session_window", anchor="session"),
        window=WindowSpec("ordered_sessions", calendar="XNYS"),
        basis=EvidenceBasis(
            "XNYS", adjustment=AdjustmentBasis.TOTAL_RETURN, data_basis="OFFLINE_BYTES"
        ),
    )
    portfolio_nav = CatalogEntry(
        _CATALOG_VERSION,
        "raw.portfolio.nav.total_return",
        "1",
        "campaign_portfolio_nav",
        EntryKind.RAW,
        value_spec=fraction_spec,
        scope=ScopeSpec("portfolio", anchor="account_binding"),
        period_basis=PeriodSpec("session_window", anchor="matched_sessions"),
        window=WindowSpec("two_ordered_sessions", length=2, calendar="XNYS"),
        basis=EvidenceBasis(
            "XNYS",
            adjustment=AdjustmentBasis.TOTAL_RETURN,
            data_basis="OFFLINE_BYTES",
            reporting_basis="SYNTHETIC_ACCOUNT_NAV",
        ),
    )
    technical = CatalogEntry(
        _CATALOG_VERSION,
        "derived.technical.return",
        "1",
        "campaign_technical",
        EntryKind.DERIVED,
        FormulaRef("campaign.simple_return", "1"),
        inputs=(
            InputSpec(
                market.key,
                market.version,
                "prior",
                allow_repeat=True,
                entry_id=market.entry_id,
                value_spec=market.value_spec,
                basis=market.basis,
            ),
            InputSpec(
                market.key,
                market.version,
                "current",
                allow_repeat=True,
                entry_id=market.entry_id,
                value_spec=market.value_spec,
                basis=market.basis,
            ),
        ),
        value_spec=ValueSpec(ValueKind.DECIMAL, "fraction"),
        scope=ScopeSpec("security"),
        period_basis=PeriodSpec("session_window", anchor="session"),
        window=WindowSpec("ordered_sessions", calendar="XNYS"),
        basis=market.basis,
    )
    entries = {
        **market_entries,
        "revenue": revenue,
        "income": income,
        "financial_margin": margin,
        "market": market,
        "membership": market_entries[BENCHMARK_MEMBERSHIP_KEY],
        "technical_return": technical,
        "benchmark": benchmark,
        "portfolio_nav": portfolio_nav,
    }
    catalog_entries = (
        *market_entries.values(),
        revenue,
        income,
        margin,
        technical,
        benchmark,
        portfolio_nav,
    )
    return ResearchCatalog(_CATALOG_VERSION, catalog_entries), entries


def _financial_fact(
    entry: CatalogEntry,
    subject: EvidenceSubject,
    parsed_fact: SECFinancialFact | None,
    *,
    status: CampaignStatus,
    digest: str,
    observed_at: datetime,
    record_suffix: str,
) -> SourceFact:
    published_at = _FIXTURE_PUBLICATION_AT
    value = None if parsed_fact is None else parsed_fact.signed_decimal_value
    if status is CampaignStatus.AVAILABLE:
        if not isinstance(parsed_fact, SECFinancialFact) or not isinstance(
            value, Decimal
        ):
            raise ValueError("available financial facts require parsed SEC metadata")
        outcome = EvidenceOutcome(AvailabilityStatus.AVAILABLE, value)
        available_at = published_at
    else:
        outcome, available_at, observed_at = _unavailable(status, digest, record_suffix)
    period_start = (
        _FIXTURE_FISCAL_START
        if parsed_fact is None or parsed_fact.period_start is None
        else parsed_fact.period_start
    )
    period_end = _FIXTURE_FISCAL_END if parsed_fact is None else parsed_fact.period_end
    source_version = (
        _SOURCE_VERSION
        if parsed_fact is None
        else f"SEC_EDGAR_OFFLINE:{parsed_fact.source.accession}:{parsed_fact.source.sha256}"
    )
    source_record_id = (
        f"financial-{digest[:16]}-{record_suffix}"
        if parsed_fact is None
        else "financial-"
        f"{parsed_fact.source.accession}-{parsed_fact.source_fact_id or record_suffix}"
    )
    base = SourceFact(
        entry,
        subject,
        _SOURCE_IDENTITY,
        source_version,
        outcome,
        EvidenceTimeframe(
            EvidenceTimeframeKind.PERIOD,
            datetime.combine(period_start, time.min, UTC),
            datetime.combine(period_end, time.min, UTC),
            anchor=f"SEC:{parsed_fact.context_id if parsed_fact is not None else 'offline'}",
        ),
        available_at,
        observed_at,
        effective_at=datetime.combine(period_end, time.min, UTC),
        source_record_id=source_record_id,
        source_content_digest=digest,
    )
    return (
        _attach_witness(base, published_at)[0]
        if status is CampaignStatus.AVAILABLE
        else base
    )


def _benchmark_fact(
    entry: CatalogEntry,
    subject: EvidenceSubject,
    value: object,
    *,
    status: AvailabilityStatus,
    digest: str,
    published_at: datetime,
    received_at: datetime,
    window_start: datetime,
    window_end: datetime,
    unavailable_outcome: EvidenceOutcome | None = None,
) -> SourceFact:
    if status is AvailabilityStatus.AVAILABLE and isinstance(value, Decimal):
        outcome = EvidenceOutcome(AvailabilityStatus.AVAILABLE, value)
        available_at, observed_at = published_at, received_at
    else:
        outcome = unavailable_outcome or EvidenceOutcome(
            status,
            reasons=(
                AvailabilityReason.MISSING_REQUIRED_INPUT
                if status is AvailabilityStatus.MISSING
                else AvailabilityReason.STALE_NAMED_RULE
                if status is AvailabilityStatus.STALE
                else AvailabilityReason.UNSUPPORTED_NONAPPLICABLE
                if status is AvailabilityStatus.UNSUPPORTED
                else AvailabilityReason.INVALID_MALFORMED,
            ),
            freshness_rule="campaign-freshness-v1"
            if status is AvailabilityStatus.STALE
            else None,
        )
        available_at = observed_at = None
    return SourceFact(
        entry=entry,
        subject=subject,
        source_identity=_SOURCE_IDENTITY,
        source_version=_SOURCE_VERSION,
        outcome=outcome,
        timeframe=EvidenceTimeframe(
            EvidenceTimeframeKind.SESSION,
            window_start,
            window_end,
            anchor="PM-PAR2-BENCHMARK",
        ),
        available_at=available_at,
        observed_at=observed_at,
        source_record_id=f"benchmark-{digest[:16]}",
        source_content_digest=digest,
    )


def _deterministic_target(
    snapshot: ResearchSnapshot,
    adoption: PortfolioAdoption,
    override_quantity: Decimal | None,
) -> TargetPortfolio:
    """Create an explicit target from a fixed policy, never from AI scores."""

    state = adoption.state
    if state is None:
        raise ValueError("allocation requires a usable adoption")
    requested = (
        _DEFAULT_TARGET_QUANTITY if override_quantity is None else override_quantity
    )
    with localcontext() as context:
        context.prec = 80
        by_symbol = {}
        for position in state.positions:
            quantity = requested if position.symbol == _SPY else position.quantity
            by_symbol[position.symbol] = (
                quantity * position.current_price / state.equity
            ).quantize(Decimal("0.000001"))
        cash = Decimal("1") - sum(by_symbol.values(), start=_ZERO)
    return build_explicit_target(
        snapshot,
        state,
        by_symbol,
        cash_weight=cash,
        source_name="PM_PAR2_DETERMINISTIC_ALLOCATOR",
    )


def _market_source(
    entry: CatalogEntry,
    symbol: Symbol,
    session: TradingSession,
    value: Decimal,
    *,
    status: CampaignStatus,
    digest: str,
    published_at: datetime,
    received_at: datetime,
    record_suffix: str,
    cutoff: datetime,
):
    freshness = {
        CampaignStatus.AVAILABLE: MarketDataFreshness.CURRENT,
        CampaignStatus.MISSING: MarketDataFreshness.MISSING,
        CampaignStatus.STALE: MarketDataFreshness.STALE,
        CampaignStatus.UNSUPPORTED: MarketDataFreshness.UNSUPPORTED,
        CampaignStatus.CONFLICTED: MarketDataFreshness.INVALID,
        CampaignStatus.INVALID: MarketDataFreshness.INVALID,
    }[status]
    source = make_market_price_source(
        entry=entry,
        symbol=symbol,
        session=session,
        basis=MarketPriceBasis.RAW,
        close=value if status is CampaignStatus.AVAILABLE else None,
        source_identity=_SOURCE_IDENTITY,
        source_version=_SOURCE_VERSION,
        available_at=published_at if status is CampaignStatus.AVAILABLE else None,
        observed_at=received_at if status is CampaignStatus.AVAILABLE else None,
        source_record_id=f"market-{digest[:16]}-{record_suffix}",
        source_content_digest=digest,
        freshness=freshness,
        session_complete=True,
        session_close_at=datetime(2026, 11, 25, 21, tzinfo=UTC)
        if session.session_date.day == 25
        else datetime(2026, 11, 24, 21, tzinfo=UTC),
    )
    return source


def _attach_market_witness(source, publication_at: datetime | None):
    if source.source_fact.status is not AvailabilityStatus.AVAILABLE:
        return source
    if publication_at is None:
        raise ValueError("available market source requires publication_at")
    fact, witness = _attach_witness(source.source_fact, publication_at)
    return replace(source, source_fact=fact)


def _attach_witness(
    fact: SourceFact, publication_at: datetime
) -> tuple[SourceFact, VersionAsOfWitness]:
    witness = VersionAsOfWitness(
        source_fact_id=fact.evidence_id,
        source_version=fact.source_version,
        publication_at=publication_at,
        source_record_id=fact.source_record_id or "record",
        source_content_digest=fact.source_content_digest or "digest",
        source_identity=fact.source_identity,
        revision_id=fact.revision_id,
        effective_at=fact.effective_at,
    )
    return replace(fact, as_of_witness=witness), witness


def _unavailable(status: CampaignStatus, digest: str, suffix: str):
    if status is CampaignStatus.MISSING:
        return (
            EvidenceOutcome(
                AvailabilityStatus.MISSING,
                reasons=(AvailabilityReason.MISSING_REQUIRED_INPUT,),
            ),
            None,
            None,
        )
    if status is CampaignStatus.STALE:
        return (
            EvidenceOutcome(
                AvailabilityStatus.STALE,
                reasons=(AvailabilityReason.STALE_NAMED_RULE,),
                freshness_rule="campaign-freshness-v1",
            ),
            None,
            None,
        )
    if status is CampaignStatus.UNSUPPORTED:
        return (
            EvidenceOutcome(
                AvailabilityStatus.UNSUPPORTED,
                reasons=(AvailabilityReason.UNSUPPORTED_NONAPPLICABLE,),
            ),
            None,
            None,
        )
    if status is CampaignStatus.INVALID:
        return (
            EvidenceOutcome(
                AvailabilityStatus.INVALID,
                reasons=(AvailabilityReason.INVALID_MALFORMED,),
            ),
            None,
            None,
        )
    if status is CampaignStatus.NOT_YET_AVAILABLE:
        return (
            EvidenceOutcome(
                AvailabilityStatus.NOT_YET_AVAILABLE,
                reasons=(AvailabilityReason.NOT_YET_AVAILABLE_PUBLICATION,),
            ),
            None,
            None,
        )
    ids = (
        uuid5(_NAMESPACE, f"{digest}:{suffix}:a"),
        uuid5(_NAMESPACE, f"{digest}:{suffix}:b"),
    )
    return (
        EvidenceOutcome(
            AvailabilityStatus.CONFLICTED,
            reasons=(AvailabilityReason.CONFLICT_CANDIDATE_IDENTITIES,),
            conflict_candidate_ids=ids,
        ),
        None,
        None,
    )


def _slot(
    entry: CatalogEntry, subject: EvidenceSubject, feature
) -> SnapshotSlotRequest:
    return (
        SnapshotSlotRequest(entry, subject, evidence_id=feature.evidence_id)
        if feature.status is AvailabilityStatus.AVAILABLE
        else SnapshotSlotRequest(entry, subject, missing_outcome=feature.outcome)
    )


def _broker_fact(
    proposal: BrokerageProposal,
    trade,
    certainty: FactCertainty,
    observed_at: datetime,
    *,
    ordinal: int = 0,
) -> BrokerOrderFact:
    if certainty is FactCertainty.UNKNOWN:
        filled_quantity = _ZERO
    elif certainty is FactCertainty.PARTIAL:
        with localcontext() as context:
            context.prec = 100
            filled_quantity = trade.quantity / Decimal("2")
    else:
        filled_quantity = trade.quantity
    return BrokerOrderFact(
        fact_id=uuid5(
            _NAMESPACE,
            f"broker-fact:{proposal.intent_id}:{trade.leg_id if hasattr(trade, 'leg_id') else trade.source_id}",
        ),
        provider_order_id=(
            f"offline-order-{proposal.proposal_id}-"
            f"{trade.symbol}-{trade.side.value}-{ordinal}-"
            f"{trade.source_id}"
        ),
        intent_id=proposal.intent_id,
        account_fingerprint=proposal.account_fingerprint,
        symbol=trade.symbol,
        side=trade.side,
        requested_quantity=trade.quantity,
        filled_quantity=filled_quantity,
        certainty=certainty,
        observed_at=observed_at,
        terminal=certainty is FactCertainty.CONFIRMED,
    )


def _presentation(
    observation: PortfolioObservation,
    ai,
    risk: tuple[RiskEvaluation, ...],
    plan: OrderPlan,
    *,
    allocation_diagnostics: tuple[str, ...] = (),
) -> OutcomePresentation:
    risk_by_id = {item.recommendation_id: item for item in risk}
    decisions = []
    for recommendation in ai.recommendations:
        evaluation = risk_by_id[recommendation.recommendation_id]
        status = (
            "PREVIEW_ONLY"
            if evaluation.disposition.value == "PREVIEW_APPROVED"
            else "RISK_BLOCKED"
        )
        decisions.append(
            DecisionDisplay(
                symbol=str(recommendation.symbol),
                action=recommendation.action.value,
                target_quantity=None
                if recommendation.target_quantity is None
                else canonical_decimal(recommendation.target_quantity),
                rationale=recommendation.rationale,
                evidence_available=recommendation.evidence_available,
                provider_diagnostics=tuple(
                    f"{item.kind.value}:{item.code}: {item.message}"
                    for item in recommendation.diagnostics
                ),
                risk_status=status,
                risk_reasons=tuple(code.value for code in evaluation.codes),
                recommendation_id=str(recommendation.recommendation_id),
            )
        )
    decisions.extend(
        DecisionDisplay(
            symbol=str(item.symbol),
            action="UNAVAILABLE",
            target_quantity=None,
            rationale=item.message,
            evidence_available=False,
            provider_diagnostics=(f"{item.code}: {item.message}",),
            risk_status="UNAVAILABLE",
            risk_reasons=(item.code,),
            recommendation_id=f"UNAVAILABLE:{item.symbol}:{item.code}",
        )
        for item in ai.decision_batch.unavailable
    )
    recommendations = {item.recommendation_id: item for item in ai.recommendations}
    previews = []
    for leg in plan.legs:
        evaluation = risk_by_id[leg.recommendation_id]
        previews.append(
            PreviewLegDisplay(
                str(leg.symbol),
                leg.side.value,
                canonical_decimal(leg.quantity),
                canonical_decimal(leg.reference_price),
                "PREVIEW_ONLY",
                tuple(code.value for code in evaluation.codes),
            )
        )
    for evaluation in plan.blocked:
        recommendation = recommendations[evaluation.recommendation_id]
        previews.append(
            PreviewLegDisplay(
                str(evaluation.symbol),
                evaluation.order_side or recommendation.action.value,
                canonical_decimal(evaluation.order_quantity),
                None
                if evaluation.price is None
                else canonical_decimal(evaluation.price),
                "BLOCKED",
                tuple(code.value for code in evaluation.codes),
            )
        )
    return OutcomePresentation(
        portfolio_snapshot_id=observation.snapshot_id,
        research_input_id=ai.research_input.research_input_id,
        decision_batch_id=ai.decision_batch.decision_batch_id,
        strategy_id=ai.decision_batch.strategy_id,
        strategy_version=ai.decision_batch.strategy_version,
        decision_at=ai.decision_batch.decision_at,
        decisions=tuple(decisions),
        preview_legs=tuple(previews),
        diagnostics=tuple(
            f"{item.symbol}:{item.code}" for item in ai.decision_batch.unavailable
        )
        + tuple(item.code for item in ai.diagnostics)
        + allocation_diagnostics,
    )


def _allocation_diagnostics(
    allocation_proposal: BrokerageProposal | None,
) -> tuple[str, ...]:
    if allocation_proposal is None:
        return ("ALLOCATION_UNAVAILABLE",)
    if allocation_proposal.status is ProposalStatus.READY:
        return ()
    return ("ALLOCATION_REJECTED", *allocation_proposal.reasons)


def _audit(
    snapshot,
    graph,
    ai,
    risk,
    plan,
    proposal,
    reconciliation,
    replay,
    financial_digest,
    market_digest,
    portfolio_digest,
    allocation_target,
    allocation_proposal,
    allocation_diagnostics,
    *,
    observation_at: datetime,
    calculation_at: datetime,
):
    portfolio_slot = next(
        (
            item
            for item in snapshot.slots
            if item.slot_key == "raw.portfolio.nav.total_return"
        ),
        None,
    )
    benchmark_slot = next(
        (
            item
            for item in snapshot.slots
            if item.slot_key == "raw.benchmark.total_return"
        ),
        None,
    )
    performance = None
    if (
        portfolio_slot is not None
        and benchmark_slot is not None
        and isinstance(portfolio_slot.value, Decimal)
        and isinstance(benchmark_slot.value, Decimal)
    ):
        performance = {
            "benchmark": "S&P 500 TOTAL_RETURN",
            "portfolio_return": canonical_decimal(portfolio_slot.value),
            "benchmark_return": canonical_decimal(benchmark_slot.value),
            "excess_return": canonical_decimal(
                decimal_subtract(portfolio_slot.value, benchmark_slot.value)
            ),
            "period": "XNYS 2026-11-24 -> 2026-11-25",
        }
    return {
        "campaign": {
            "id": "PM-PAR2-OFFLINE",
            "source_status": _FIXTURE_SOURCE_STATUS,
            "source_identity": _SOURCE_IDENTITY,
            "source_version": _SOURCE_VERSION,
            "fixture_publication_at": _FIXTURE_PUBLICATION_AT.isoformat(),
            "observation_at": observation_at.isoformat(),
            "calculation_at": calculation_at.isoformat(),
            "financial_digest": financial_digest,
            "market_digest": market_digest,
            "portfolio_digest": portfolio_digest,
            "snapshot_id": str(snapshot.snapshot_id),
            "catalog_id": str(snapshot.catalog_id),
            "source_fact_ids": [str(item) for item in snapshot.source_fact_ids],
            "derived_feature_ids": [str(item) for item in snapshot.derived_feature_ids],
            "version_witness_ids": [str(item) for item in snapshot.version_witness_ids],
        },
        "research": {
            "provider_id": ai.research_input.provider_id,
            "provider_version": ai.research_input.provider_version,
            "evidence_available": ai.research_input.evidence_available,
            "snapshot_id": str(ai.snapshot_id),
            "financial_feature_id": str(
                graph.node_for(snapshot.slots[0].evidence_id).evidence_id
            )
            if snapshot.slots[0].evidence_id
            else None,
            "technical_feature_id": str(
                graph.node_for(snapshot.slots[1].evidence_id).evidence_id
            )
            if snapshot.slots[1].evidence_id
            else None,
        },
        "performance": performance,
        "strategy": {
            "evaluation_id": str(ai.evaluation_id),
            "decision_batch_id": str(ai.decision_batch.decision_batch_id),
            "diagnostics": [
                {"code": item.code, "message": item.message} for item in ai.diagnostics
            ],
        },
        "risk_evaluations": [
            {
                "recommendation_id": str(item.recommendation_id),
                "symbol": str(item.symbol),
                "disposition": item.disposition.value,
                "codes": [code.value for code in item.codes],
                "preview_only": item.preview_only,
                "dispatch_authorized": item.dispatch_authorized,
            }
            for item in risk
        ],
        "allocation": {
            "target_id": None
            if allocation_target is None
            else str(allocation_target.target_id),
            "proposal_id": None
            if allocation_proposal is None
            else str(allocation_proposal.proposal_id),
            "status": None
            if allocation_proposal is None
            else allocation_proposal.status.value,
            "diagnostics": list(allocation_diagnostics),
        },
        "order_plan": {
            "plan_id": str(plan.plan_id),
            "legs": [str(item.leg_id) for item in plan.legs],
            "blocked": [str(item.recommendation_id) for item in plan.blocked],
            "preview_only": plan.preview_only,
            "dispatch_authorized": plan.dispatch_authorized,
        },
        "brokerage": {
            "proposal_id": str(proposal.proposal_id),
            "status": proposal.status.value,
            "reasons": list(proposal.reasons),
            "preview_only": proposal.preview_only,
            "dispatch_authorized": proposal.dispatch_authorized,
            "reconciliation": None
            if reconciliation is None
            else {
                "status": reconciliation.status.value,
                "fact_ids": [str(item) for item in reconciliation.fact_ids],
                "recovery_required": reconciliation.recovery_required,
                "reason": reconciliation.reason,
                "cumulative_filled_quantity": canonical_decimal(
                    reconciliation.cumulative_filled_quantity
                ),
            },
            "replay": None if replay is None else replay.status.value,
        },
    }


__all__ = [
    "CampaignArtifacts",
    "CampaignObservationSource",
    "CampaignPipeline",
    "CampaignScenario",
    "CampaignStatus",
    "compose_campaign",
]
