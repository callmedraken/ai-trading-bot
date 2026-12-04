"""Synthetic-only composition of explicit PM decision directives.

This pipeline binds a one-session fixture panel and caller-supplied directives to
an account observation, then reuses the PM1 deterministic risk and preview
planner. Fixture values prove only deterministic composition and fail-closed
behavior; they do not establish provider freshness, data rights, strategy
quality, real-source qualification, or trading readiness. Architecture 149's
UNADMITTED diagnostic remains in its separate existing path.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from zoneinfo import ZoneInfo

from trading_bot.domain import Symbol
from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio_manager.application_service import (
    DecisionDisplay,
    OutcomePresentation,
    PipelineEvaluation,
    PreviewLegDisplay,
)
from trading_bot.portfolio_manager.arch149_market_inputs import (
    MarketInputBinding,
    MarketInputPanel,
    MarketInputPurpose,
    MarketInputQualification,
)
from trading_bot.portfolio_manager.decision import (
    Action,
    DecisionBatch,
    InvestmentHorizon,
    MarketQuote,
    MarketResearchInput,
    MarketSignal,
    Recommendation,
    RecommendationDiagnostic,
    RecommendationDiagnosticKind,
    UnavailableDiagnostic,
)
from trading_bot.portfolio_manager.historical_research import HistoricalPriceBasis
from trading_bot.portfolio_manager.market_data import XNYS_REGULAR_CLOSE_LOCAL
from trading_bot.portfolio_manager.models import (
    ObservationProvenance,
    PortfolioObservation,
    canonical_decimal,
)
from trading_bot.portfolio_manager.planning import (
    OrderPlan,
    plan_preview,
)
from trading_bot.portfolio_manager.risk import (
    RiskDisposition,
    RiskEvaluation,
    RiskPolicy,
    evaluate_recommendations,
)

_NEW_YORK = ZoneInfo("America/New_York")
_ZERO = Decimal("0")
_STRATEGY_ID = "INJECTED_SYNTHETIC_FIXTURE_DIRECTIVES"
_STRATEGY_VERSION = "v1"
_RESEARCH_PROVIDER_ID = "SESSION_SHAPED_SYNTHETIC_FIXTURE"
_RECOMMENDATION_LIMITATION = RecommendationDiagnostic(
    code="SYNTHETIC_FIXTURE_ONLY",
    message=(
        "This explicit directive uses synthetic fixture inputs; it admits no "
        "strategy, provider, or order authority."
    ),
    kind=RecommendationDiagnosticKind.PROVIDER_LIMITATION,
)


class DecisionCompositionError(ValueError):
    """A session-shaped fixture cannot safely compose a preview."""


class InjectedDirectiveAction(StrEnum):
    """Explicit scenario input; these values do not describe a strategy."""

    BUY = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"
    CASH = "CASH"
    REBALANCE = "REBALANCE"


@dataclass(frozen=True, slots=True)
class InjectedDirective:
    """One injected fixture instruction for one symbol.

    BUY and REBALANCE require an explicit ending share quantity. SELL and CASH
    target zero. HOLD carries no target. CASH remains a distinct directive for
    audit and display but is translated to existing SELL/HOLD semantics before
    PM risk evaluation; CASH is not an order action.
    """

    symbol: Symbol
    action: InjectedDirectiveAction
    rationale: str
    target_quantity: Decimal | None = None

    def __post_init__(self) -> None:
        if type(self.symbol) is not Symbol:
            raise TypeError("symbol must be a Symbol")
        if type(self.action) is not InjectedDirectiveAction:
            raise TypeError("action must be an InjectedDirectiveAction")
        if not isinstance(self.rationale, str) or not self.rationale.strip():
            raise ValueError("rationale must be nonblank")
        if self.target_quantity is not None and (
            type(self.target_quantity) is not Decimal
            or not self.target_quantity.is_finite()
            or self.target_quantity < _ZERO
        ):
            raise ValueError(
                "target_quantity must be nonnegative finite Decimal or None"
            )
        requires_target = self.action in {
            InjectedDirectiveAction.BUY,
            InjectedDirectiveAction.REBALANCE,
        }
        if requires_target != (self.target_quantity is not None):
            raise ValueError(
                "BUY and REBALANCE require target_quantity; other directives do not"
            )


@dataclass(frozen=True, slots=True)
class DecisionCompositionResult:
    """Pure domain outputs plus the service-compatible presentation."""

    research: MarketResearchInput
    decision_batch: DecisionBatch
    risk_evaluations: tuple[RiskEvaluation, ...]
    order_plan: OrderPlan
    pipeline_evaluation: PipelineEvaluation

    def __post_init__(self) -> None:
        if not isinstance(self.research, MarketResearchInput):
            raise TypeError("research must be MarketResearchInput")
        if not isinstance(self.decision_batch, DecisionBatch):
            raise TypeError("decision_batch must be DecisionBatch")
        evaluations = tuple(self.risk_evaluations)
        if any(not isinstance(item, RiskEvaluation) for item in evaluations):
            raise TypeError("risk_evaluations must contain RiskEvaluation values")
        if not isinstance(self.order_plan, OrderPlan):
            raise TypeError("order_plan must be OrderPlan")
        if not isinstance(self.pipeline_evaluation, PipelineEvaluation):
            raise TypeError("pipeline_evaluation must be PipelineEvaluation")
        if self.order_plan.dispatch_authorized is not False:
            raise ValueError("fixture decision plans must remain disarmed")
        object.__setattr__(self, "risk_evaluations", evaluations)


def _rebind_fixture(binding: MarketInputBinding) -> MarketInputBinding:
    if type(binding) is not MarketInputBinding:
        raise TypeError("binding must be an exact MarketInputBinding")
    if binding.purpose is not MarketInputPurpose.SESSION_SHAPED_SYNTHETIC:
        raise DecisionCompositionError(
            "decision composition accepts only SESSION_SHAPED_SYNTHETIC input"
        )
    if binding.qualification is not MarketInputQualification.SYNTHETIC_ONLY:
        raise DecisionCompositionError(
            "market input qualification is not synthetic-only"
        )
    if binding.real_source_eligible is not False:
        raise DecisionCompositionError("fixture binding cannot be real-source eligible")
    if binding.warmup_dataset is not None:
        raise DecisionCompositionError(
            "session-shaped input cannot carry warmup history"
        )
    if type(binding.signal_panel) is not MarketInputPanel:
        raise TypeError("signal_panel must be an exact MarketInputPanel")
    if type(binding.execution_panel) is not MarketInputPanel:
        raise TypeError("execution_panel must be an exact MarketInputPanel")
    signal = MarketInputPanel(binding.signal_panel.basis, binding.signal_panel.series)
    execution = MarketInputPanel(
        binding.execution_panel.basis, binding.execution_panel.series
    )
    if signal.identity != binding.signal_panel.identity:
        raise DecisionCompositionError(
            "signal panel identity does not match its content"
        )
    if execution.identity != binding.execution_panel.identity:
        raise DecisionCompositionError(
            "execution panel identity does not match its content"
        )
    if signal.basis is not HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL:
        raise DecisionCompositionError("signal panel basis is not adjustment=all")
    if execution.basis is not HistoricalPriceBasis.EXECUTION_RAW:
        raise DecisionCompositionError("execution panel basis is not adjustment=raw")
    if signal.sessions != execution.sessions or len(signal.sessions) != 1:
        raise DecisionCompositionError(
            "decision composition requires exactly one shared session"
        )
    rebound = MarketInputBinding(
        purpose=binding.purpose,
        signal_panel=signal,
        execution_panel=execution,
    )
    for name in (
        "qualification",
        "signal_sha256",
        "signal_byte_length",
        "execution_sha256",
        "execution_byte_length",
        "custody_identity",
        "identity",
    ):
        if getattr(binding, name) != getattr(rebound, name):
            raise DecisionCompositionError(
                f"market input {name} does not match its bound content"
            )
    if rebound.real_source_eligible is not False:
        raise DecisionCompositionError("synthetic fixture cannot qualify a real source")
    return rebound


def _session_close(session_date: date) -> datetime:
    local = datetime.combine(session_date, XNYS_REGULAR_CLOSE_LOCAL, tzinfo=_NEW_YORK)
    return local.astimezone(UTC)


def _validate_panel_time(binding: MarketInputBinding, close_at: datetime) -> None:
    panels = (binding.signal_panel, binding.execution_panel)
    session_date = binding.signal_panel.sessions[0]
    for panel in panels:
        for series in panel.series:
            for bar in series.bars:
                timestamp = normalize_utc(bar.timestamp, "bar.timestamp")
                if timestamp.astimezone(_NEW_YORK).date() != session_date:
                    raise DecisionCompositionError(
                        "fixture bar timestamp is outside its bound session"
                    )
                if timestamp > close_at:
                    raise DecisionCompositionError(
                        "fixture contains a bar timestamp after the conservative "
                        "16:00 ET session cutoff"
                    )


class DecisionCompositionPipeline:
    """Callable PM EvaluationPipeline for an explicit synthetic fixture.

    Pass this object as the existing PortfolioManagerApplicationService
    pipeline. The separately injected ObservationSource must return a synthetic
    PortfolioObservation whose held-position marks agree with the execution
    panel's raw closes and session-close timestamps. The application's PM1 and
    A149 defaults are not changed by constructing this optional pipeline.
    """

    __slots__ = (
        "_binding",
        "_directives",
        "_policy",
        "_session_date",
        "_close_at",
        "_strategy_id",
        "_strategy_version",
        "_research_provider_id",
        "_research_provider_version",
        "_market_signals",
    )

    def __init__(
        self,
        binding: MarketInputBinding,
        directives: tuple[InjectedDirective, ...],
        *,
        strategy_id: str = _STRATEGY_ID,
        strategy_version: str = _STRATEGY_VERSION,
        research_provider_id: str = _RESEARCH_PROVIDER_ID,
        research_provider_version: str = "v1",
        market_signals: tuple[MarketSignal, ...] = (),
    ) -> None:
        self._binding = _rebind_fixture(binding)
        if type(directives) is not tuple:
            raise TypeError("directives must be an immutable tuple")
        if any(type(item) is not InjectedDirective for item in directives):
            raise TypeError("directives must contain InjectedDirective values")
        if len({item.symbol for item in directives}) != len(directives):
            raise ValueError("directive symbols must be unique")
        symbols = {series.symbol for series in self._binding.signal_panel.series}
        if any(item.symbol not in symbols for item in directives):
            raise DecisionCompositionError(
                "directives must target symbols present in the bound A149 universe"
            )
        self._directives = directives
        for name, value in (
            ("strategy_id", strategy_id),
            ("strategy_version", strategy_version),
            ("research_provider_id", research_provider_id),
            ("research_provider_version", research_provider_version),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be nonblank")
        signals = tuple(market_signals)
        if any(type(item) is not MarketSignal for item in signals):
            raise TypeError("market_signals must contain MarketSignal values")
        if len({item.symbol for item in signals}) != len(signals):
            raise ValueError("market signal symbols must be unique")
        if any(item.symbol not in symbols for item in signals):
            raise DecisionCompositionError(
                "market signals must target symbols in the bound A149 universe"
            )
        self._strategy_id = strategy_id
        self._strategy_version = strategy_version
        self._research_provider_id = research_provider_id
        self._research_provider_version = research_provider_version
        self._market_signals = signals
        self._policy = RiskPolicy()
        self._session_date = self._binding.signal_panel.sessions[0]
        self._close_at = _session_close(self._session_date)
        _validate_panel_time(self._binding, self._close_at)

    @property
    def binding(self) -> MarketInputBinding:
        """Return the immutable synthetic fixture binding used by this pipeline."""

        return self._binding

    @property
    def directives(self) -> tuple[InjectedDirective, ...]:
        """Return the caller-ordered immutable fixture directives."""

        return self._directives

    def __call__(
        self, observation: PortfolioObservation, *, decision_at: datetime
    ) -> PipelineEvaluation:
        return self.compose(observation, decision_at=decision_at).pipeline_evaluation

    def compose(
        self, observation: PortfolioObservation, *, decision_at: datetime
    ) -> DecisionCompositionResult:
        if not isinstance(observation, PortfolioObservation):
            raise TypeError("observation must be PortfolioObservation")
        if observation.provenance is not ObservationProvenance.SYNTHETIC:
            raise DecisionCompositionError(
                "decision composition accepts synthetic observations only"
            )
        stamp = normalize_utc(decision_at, "decision_at")
        if stamp < self._close_at:
            raise DecisionCompositionError(
                "the supplied as-of precedes the conservative 16:00 ET session cutoff"
            )
        research = self._research_input(observation)
        batch = self._decision_batch(observation, research, stamp)
        risk = evaluate_recommendations(
            observation,
            research,
            batch,
            self._policy,
            decision_at=stamp,
        )
        plan = plan_preview(observation, batch, risk)
        presentation = self._presentation(
            observation, research, batch, risk, plan, stamp
        )
        pipeline_evaluation = PipelineEvaluation(
            presentation=presentation,
            semantic_inputs=self._semantic_inputs(observation, research, batch, risk),
            audit_payload=self._audit_payload(
                observation, research, batch, risk, plan, stamp
            ),
        )
        return DecisionCompositionResult(
            research=research,
            decision_batch=batch,
            risk_evaluations=risk,
            order_plan=plan,
            pipeline_evaluation=pipeline_evaluation,
        )

    def _research_input(self, observation: PortfolioObservation) -> MarketResearchInput:
        execution = self._binding.execution_panel
        assert execution is not None
        binding = self._binding
        quote_source = ":".join(
            (
                "SYNTHETIC_FIXTURE",
                binding.identity,
                binding.signal_panel.identity,
                execution.identity,
            )
        )
        quotes = tuple(
            MarketQuote(
                symbol=series.symbol,
                price=series.bars[0].close,
                observed_at=self._close_at,
                source_id=f"{quote_source}:{series.symbol.value}",
            )
            for series in execution.series
        )
        held_mark_conflicts = self._held_mark_conflicts(observation)
        signals = self._market_signals or tuple(
            MarketSignal(
                symbol=symbol,
                score=None,
                rationale=(
                    "Positive held mark is missing or disagrees with the bound raw "
                    "execution close at the session cutoff."
                ),
                evidence_available=False,
            )
            for symbol in held_mark_conflicts
        )
        return MarketResearchInput(
            portfolio_snapshot_id=observation.snapshot_id,
            observed_at=self._close_at,
            quotes=quotes,
            signals=signals,
            provider_id=self._research_provider_id,
            provider_version=":".join(
                (
                    self._research_provider_version,
                    binding.identity,
                    binding.signal_panel.identity,
                    execution.identity,
                    self._session_date.isoformat(),
                )
            ),
            # "Available" means the fixture contains values and all positive held
            # marks agree with its raw execution panel. It does not mean the
            # synthetic source is provider-qualified.
            evidence_available=not held_mark_conflicts,
        )

    def _held_mark_conflicts(
        self, observation: PortfolioObservation
    ) -> tuple[Symbol, ...]:
        execution = self._binding.execution_panel
        assert execution is not None
        close_by_symbol = {
            series.symbol: series.bars[0].close for series in execution.series
        }
        return tuple(
            position.symbol
            for position in observation.positions
            if position.quantity > _ZERO
            and (
                close_by_symbol.get(position.symbol) is None
                or position.current_price != close_by_symbol.get(position.symbol)
                or position.price_observed_at != self._close_at
            )
        )

    def _decision_batch(
        self,
        observation: PortfolioObservation,
        research: MarketResearchInput,
        decision_at: datetime,
    ) -> DecisionBatch:
        if observation.account_fingerprint is None:
            unavailable = tuple(
                UnavailableDiagnostic(
                    item.symbol,
                    "ACCOUNT_NOT_BOUND",
                    (
                        "No account fingerprint is bound; "
                        "the injected directive was withheld."
                    ),
                )
                for item in self._directives
            )
            recommendations: tuple[Recommendation, ...] = ()
        else:
            positions = {item.symbol: item for item in observation.positions}
            values: list[Recommendation] = []
            for directive in self._directives:
                position = positions.get(directive.symbol)
                current_quantity = _ZERO if position is None else position.quantity
                recommendation_action, target = _recommendation_target(
                    directive, current_quantity
                )
                values.append(
                    Recommendation(
                        symbol=directive.symbol,
                        action=recommendation_action,
                        portfolio_snapshot_id=observation.snapshot_id,
                        account_fingerprint=observation.account_fingerprint,
                        research_input_id=research.research_input_id,
                        strategy_id=self._strategy_id,
                        strategy_version=self._strategy_version,
                        decision_at=decision_at,
                        investment_horizon=InvestmentHorizon(
                            "SYNTHETIC_SESSION_PREVIEW", 1
                        ),
                        target_quantity=target,
                        rationale=directive.rationale,
                        evidence_available=True,
                        diagnostics=(_RECOMMENDATION_LIMITATION,),
                    )
                )
            recommendations = tuple(values)
            unavailable = ()
        return DecisionBatch(
            portfolio_snapshot_id=observation.snapshot_id,
            account_fingerprint=observation.account_fingerprint,
            research_input_id=research.research_input_id,
            strategy_id=self._strategy_id,
            strategy_version=self._strategy_version,
            decision_at=decision_at,
            recommendations=recommendations,
            unavailable=unavailable,
        )

    def _presentation(
        self,
        observation: PortfolioObservation,
        research: MarketResearchInput,
        batch: DecisionBatch,
        risk: tuple[RiskEvaluation, ...],
        plan: OrderPlan,
        decision_at: datetime,
    ) -> OutcomePresentation:
        risk_by_id = {item.recommendation_id: item for item in risk}
        directive_by_symbol = {item.symbol: item for item in self._directives}
        decisions = tuple(
            DecisionDisplay(
                symbol=str(item.symbol),
                action=directive_by_symbol[item.symbol].action.value,
                target_quantity=_decimal_display(item.target_quantity),
                rationale=item.rationale,
                evidence_available=item.evidence_available,
                provider_diagnostics=tuple(
                    f"{value.kind.value}:{value.code}:{value.message}"
                    for value in item.diagnostics
                ),
                risk_status=_risk_status(risk_by_id[item.recommendation_id]),
                risk_reasons=tuple(
                    code.value for code in risk_by_id[item.recommendation_id].codes
                ),
                recommendation_id=str(item.recommendation_id),
            )
            for item in batch.recommendations
        )
        unavailable_displays = tuple(
            DecisionDisplay(
                symbol=str(item.symbol),
                action="UNAVAILABLE",
                target_quantity=None,
                rationale=item.message,
                evidence_available=False,
                provider_diagnostics=(f"{item.code}:{item.message}",),
                risk_status="UNAVAILABLE",
                risk_reasons=(item.code,),
                recommendation_id=f"UNAVAILABLE:{item.symbol}:{item.code}",
            )
            for item in batch.unavailable
        )
        previews: list[PreviewLegDisplay] = []
        for leg in plan.legs:
            evaluation = risk_by_id[leg.recommendation_id]
            previews.append(
                PreviewLegDisplay(
                    symbol=str(leg.symbol),
                    side=leg.side.value,
                    quantity=canonical_decimal(leg.quantity),
                    reference_price=canonical_decimal(leg.reference_price),
                    status="PREVIEW_ONLY",
                    reasons=tuple(code.value for code in evaluation.codes),
                )
            )
        for evaluation in plan.blocked:
            directive = directive_by_symbol[evaluation.symbol]
            previews.append(
                PreviewLegDisplay(
                    symbol=str(evaluation.symbol),
                    side=directive.action.value,
                    quantity=canonical_decimal(evaluation.order_quantity),
                    reference_price=_decimal_display(evaluation.price),
                    status="BLOCKED",
                    reasons=tuple(code.value for code in evaluation.codes),
                )
            )
        return OutcomePresentation(
            portfolio_snapshot_id=observation.snapshot_id,
            research_input_id=research.research_input_id,
            decision_batch_id=batch.decision_batch_id,
            strategy_id=batch.strategy_id,
            strategy_version=batch.strategy_version,
            decision_at=decision_at,
            decisions=decisions + unavailable_displays,
            preview_legs=tuple(previews),
            diagnostics=(
                "SYNTHETIC_ONLY: fixture values do not qualify real market data.",
                "A149 remains separate, UNADMITTED, and non-executable.",
                *tuple(
                    f"HELD_MARK_SOURCE_CONFLICT:{symbol}"
                    for symbol in self._held_mark_conflicts(observation)
                ),
            ),
            arch149_preview=None,
        )

    def _semantic_inputs(
        self,
        observation: PortfolioObservation,
        research: MarketResearchInput,
        batch: DecisionBatch,
        risk: tuple[RiskEvaluation, ...],
    ) -> dict[str, object]:
        directive_by_symbol = {item.symbol: item for item in self._directives}
        return {
            "pipeline": "SYNTHETIC_SESSION_DECISION_COMPOSITION_V1",
            "qualification": self._binding.qualification.value,
            "market_input": _binding_semantic_record(self._binding, self._session_date),
            "fixture_limit": (
                "Deterministic composition only; no provider freshness, rights, "
                "strategy quality, real-source qualification, or trading readiness."
            ),
            "a149": "Separate existing UNADMITTED diagnostic path; not replayed here.",
            "portfolio": _observation_semantic_record(observation),
            "research": {
                "provider_id": research.provider_id,
                "provider_version": research.provider_version,
                "evidence_available": research.evidence_available,
                "quotes": [
                    {
                        "symbol": str(item.symbol),
                        "price": canonical_decimal(item.price),
                        "source_id": item.source_id,
                    }
                    for item in research.quotes
                ],
                "signals": [
                    {
                        "symbol": str(item.symbol),
                        "score": _decimal_display(item.score),
                        "rationale": item.rationale,
                        "evidence_available": item.evidence_available,
                    }
                    for item in research.signals
                ],
            },
            "decision_model": {
                "id": batch.strategy_id,
                "version": batch.strategy_version,
                "directives": [_directive_record(item) for item in self._directives],
                "unavailable": [
                    {
                        "symbol": str(item.symbol),
                        "code": item.code,
                        "message": item.message,
                    }
                    for item in batch.unavailable
                ],
            },
            "risk_policy": _risk_policy_semantic_record(self._policy),
            "risk_results": [
                {
                    "symbol": str(recommendation.symbol),
                    "directive": directive_by_symbol[
                        recommendation.symbol
                    ].action.value,
                    "risk_action": recommendation.action.value,
                    "target_quantity": _decimal_display(recommendation.target_quantity),
                    "disposition": evaluation.disposition.value,
                    "codes": [code.value for code in evaluation.codes],
                    "order_side": evaluation.order_side,
                    "order_quantity": canonical_decimal(evaluation.order_quantity),
                    "estimated_gross_notional": canonical_decimal(
                        evaluation.estimated_gross_notional
                    ),
                    "estimated_slippage": canonical_decimal(
                        evaluation.estimated_slippage
                    ),
                    "estimated_commission": canonical_decimal(
                        evaluation.estimated_commission
                    ),
                }
                for recommendation, evaluation in zip(
                    batch.recommendations, risk, strict=True
                )
            ],
        }

    def _audit_payload(
        self,
        observation: PortfolioObservation,
        research: MarketResearchInput,
        batch: DecisionBatch,
        risk: tuple[RiskEvaluation, ...],
        plan: OrderPlan,
        decision_at: datetime,
    ) -> dict[str, object]:
        directive_by_symbol = {item.symbol: item for item in self._directives}
        return {
            "qualification": self._binding.qualification.value,
            "market_input": _binding_record(self._binding, self._session_date),
            "session_close_at": self._close_at.isoformat(),
            "as_of": decision_at.isoformat(),
            "portfolio_snapshot_id": str(observation.snapshot_id),
            "account_fingerprint": observation.account_fingerprint,
            "research_input_id": str(research.research_input_id),
            "research_evidence_available": research.evidence_available,
            "research_signals": [
                {
                    "symbol": str(item.symbol),
                    "score": _decimal_display(item.score),
                    "rationale": item.rationale,
                    "evidence_available": item.evidence_available,
                }
                for item in research.signals
            ],
            "held_mark_conflicts": [
                str(symbol) for symbol in self._held_mark_conflicts(observation)
            ],
            "quotes": [
                {
                    "symbol": str(item.symbol),
                    "price": canonical_decimal(item.price),
                    "observed_at": item.observed_at.isoformat(),
                    "source_id": item.source_id,
                }
                for item in research.quotes
            ],
            "directives": [_directive_record(item) for item in self._directives],
            "recommendations": [
                {
                    "recommendation_id": str(item.recommendation_id),
                    "symbol": str(item.symbol),
                    "directive": directive_by_symbol[item.symbol].action.value,
                    "risk_action": item.action.value,
                    "target_quantity": _decimal_display(item.target_quantity),
                    "evidence_available": item.evidence_available,
                }
                for item in batch.recommendations
            ],
            "risk_evaluations": [
                {
                    "recommendation_id": str(item.recommendation_id),
                    "symbol": str(item.symbol),
                    "disposition": item.disposition.value,
                    "codes": [code.value for code in item.codes],
                    "order_side": item.order_side,
                    "order_quantity": canonical_decimal(item.order_quantity),
                    "estimated_gross_notional": canonical_decimal(
                        item.estimated_gross_notional
                    ),
                    "estimated_slippage": canonical_decimal(item.estimated_slippage),
                    "estimated_commission": canonical_decimal(
                        item.estimated_commission
                    ),
                    "preview_only": item.preview_only,
                    "dispatch_authorized": item.dispatch_authorized,
                }
                for item in risk
            ],
            "order_plan": {
                "plan_id": str(plan.plan_id),
                "leg_ids": [str(item.leg_id) for item in plan.legs],
                "sell_before_buy_dependency": plan.sell_before_buy_dependency,
                "sell_proceeds_assumed_available": canonical_decimal(
                    plan.sell_proceeds_assumed_available
                ),
                "preview_only": plan.preview_only,
                "dispatch_authorized": plan.dispatch_authorized,
            },
            "a149_diagnostic": (
                "Separate existing UNADMITTED path; no A149 replay or admission."
            ),
        }


def _recommendation_target(
    directive: InjectedDirective, current_quantity: Decimal
) -> tuple[Action, Decimal | None]:
    if directive.action is InjectedDirectiveAction.BUY:
        return Action.BUY, directive.target_quantity
    if directive.action is InjectedDirectiveAction.SELL:
        return Action.SELL, _ZERO
    if directive.action is InjectedDirectiveAction.HOLD:
        return Action.HOLD, None
    if directive.action is InjectedDirectiveAction.CASH:
        if current_quantity <= _ZERO:
            return Action.HOLD, None
        return Action.SELL, _ZERO
    if directive.action is InjectedDirectiveAction.REBALANCE:
        return Action.REBALANCE, directive.target_quantity
    raise AssertionError("all injected directive actions must be mapped")


def _risk_status(evaluation: RiskEvaluation) -> str:
    if evaluation.disposition is RiskDisposition.PREVIEW_APPROVED:
        return "PREVIEW_ONLY"
    if evaluation.disposition is RiskDisposition.BLOCKED:
        return "RISK_BLOCKED"
    return "NO_ORDER"


def _decimal_display(value: Decimal | None) -> str | None:
    return None if value is None else canonical_decimal(value)


def _observation_semantic_record(
    observation: PortfolioObservation,
) -> dict[str, object]:
    """Return stable account facts without polling or market observation times."""

    return {
        "account_fingerprint": observation.account_fingerprint,
        "observed_account_fingerprint": observation.observed_account_fingerprint,
        "provenance": observation.provenance.value,
        "broker_reported_equity": _decimal_display(observation.broker_reported_equity),
        "broker_reported_position_value": _decimal_display(
            observation.broker_reported_position_value
        ),
        "cash": _decimal_display(observation.cash),
        "buying_power": _decimal_display(observation.buying_power),
        "unleveraged_buying_power": _decimal_display(
            observation.unleveraged_buying_power
        ),
        "coverage": {
            "account_bound": observation.coverage.account_bound,
            "portfolio_complete": observation.coverage.portfolio_complete,
            "positions_complete": observation.coverage.positions_complete,
            "quotes_complete": observation.coverage.quotes_complete,
            "pagination_complete": observation.coverage.pagination_complete,
            "order_scope": observation.coverage.order_scope.value,
        },
        "conditions": [item.value for item in observation.conditions],
        "positions": [
            {
                "symbol": str(item.symbol),
                "quantity": canonical_decimal(item.quantity),
                "available_to_sell": canonical_decimal(item.available_to_sell),
                "average_cost": _decimal_display(item.average_cost),
                "current_price": _decimal_display(item.current_price),
                "supported": item.supported,
                "position_type": item.position_type.value,
            }
            for item in observation.positions
        ],
        "orders": [
            {
                "order_id": item.order_id,
                "symbol": str(item.symbol),
                "side": item.side.casefold(),
                "state": item.state.casefold(),
                "quantity": _decimal_display(item.quantity),
                "filled_quantity": canonical_decimal(item.filled_quantity),
                "ownership": item.ownership.value,
                "pending": item.pending,
            }
            for item in observation.orders
        ],
    }


def _risk_policy_semantic_record(policy: RiskPolicy) -> dict[str, object]:
    return {
        "maximum_observation_age_seconds": (
            policy.maximum_observation_age.total_seconds()
        ),
        "maximum_quote_age_seconds": policy.maximum_quote_age.total_seconds(),
        "maximum_position_weight": canonical_decimal(policy.maximum_position_weight),
        "maximum_total_exposure_weight": canonical_decimal(
            policy.maximum_total_exposure_weight
        ),
        "minimum_cash_reserve_weight": canonical_decimal(
            policy.minimum_cash_reserve_weight
        ),
        "estimated_commission": canonical_decimal(policy.estimated_commission),
        "slippage_bps": canonical_decimal(policy.slippage_bps),
        "maximum_order_notional": _decimal_display(policy.maximum_order_notional),
    }


def _directive_record(item: InjectedDirective) -> dict[str, object]:
    return {
        "symbol": str(item.symbol),
        "action": item.action.value,
        "target_quantity": _decimal_display(item.target_quantity),
        "rationale": item.rationale,
    }


def _binding_semantic_record(
    binding: MarketInputBinding, session_date: date
) -> dict[str, object]:
    execution = binding.execution_panel
    assert execution is not None
    return {
        "purpose": binding.purpose.value,
        "qualification": binding.qualification.value,
        "identity": binding.identity,
        "session_date": session_date.isoformat(),
        "signal_panel_identity": binding.signal_panel.identity,
        "execution_panel_identity": execution.identity,
    }


def _binding_record(
    binding: MarketInputBinding, session_date: date
) -> dict[str, object]:
    return {
        **_binding_semantic_record(binding, session_date),
        "custody_identity": binding.custody_identity,
        "signal_sha256": binding.signal_sha256,
        "signal_byte_length": binding.signal_byte_length,
        "execution_sha256": binding.execution_sha256,
        "execution_byte_length": binding.execution_byte_length,
    }


__all__ = [
    "DecisionCompositionError",
    "DecisionCompositionPipeline",
    "DecisionCompositionResult",
    "InjectedDirective",
    "InjectedDirectiveAction",
]
