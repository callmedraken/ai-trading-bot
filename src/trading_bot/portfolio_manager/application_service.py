"""Cached, synthetic Portfolio Manager application service and workers."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal
from enum import StrEnum
from pathlib import Path
from threading import Condition, Event, Lock
from time import monotonic
from typing import TYPE_CHECKING, Protocol
from uuid import UUID

from trading_bot.domain._validation import normalize_utc
from trading_bot.live_prototype.application_service import DesktopWorkers
from trading_bot.portfolio_manager.account_reconciliation import (
    DurableFakeReconciliationBook,
    SyntheticReconciliationRequest,
    restore_retained_reconciliation,
)
from trading_bot.portfolio_manager.brokerage import ReconciliationResult
from trading_bot.portfolio_manager.models import (
    AccountBinding,
    PortfolioObservation,
    canonical_decimal,
)
from trading_bot.portfolio_manager.operational_composition import (
    ExecutionAuthorizationDisplay,
    OperatingCompositionEntry,
    OperatingMode,
    ResearchLineageDisplay,
    execution_authorization_display,
    operating_composition,
    research_lineage_display,
)
from trading_bot.portfolio_manager.store import (
    PortfolioManagerStore,
    PortfolioManagerStoreError,
    StoredOutcome,
)
from trading_bot.portfolio_manager.strategy_pivot import PivotAssessment
from trading_bot.portfolio_manager.supervised_execution import (
    KillSwitchState,
    SupervisedExecutionCoordinator,
)
from trading_bot.portfolio_manager.trading_window import (
    TradingWindowAssessment,
    TradingWindowError,
    TradingWindowEvaluator,
)

if TYPE_CHECKING:
    from trading_bot.portfolio_manager.execution_simulation import (
        SimulatedExecutionResult,
        SimulationRecoveryFact,
        SimulationStatusProjection,
    )
    from trading_bot.portfolio_manager.simulated_pilot import (
        SyntheticPilotAuthorization,
        SyntheticPilotDispatchResult,
        SyntheticPilotPreview,
    )

_HISTORY_LIMIT = 100
_SENSITIVE_KEY_PARTS = (
    "account_number",
    "credential",
    "password",
    "secret",
    "oauth",
    "token",
    "cookie",
)


class ServiceLifecycle(StrEnum):
    STOPPED = "STOPPED"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    STOPPING = "STOPPING"
    BLOCKED = "BLOCKED"


class WorkerHealth(StrEnum):
    STOPPED = "STOPPED"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    STOPPING = "STOPPING"
    FAILED = "FAILED"


class ResearchRunStatus(StrEnum):
    """Cached state of the process-local research worker."""

    IDLE = "IDLE"
    WAITING = "WAITING"
    RUNNING = "RUNNING"
    COMPLETE = "COMPLETE"
    UNAVAILABLE = "UNAVAILABLE"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class ResearchProgress:
    """Small, JSON-free progress record safe for the Qt thread to read."""

    status: ResearchRunStatus
    generation: int = 0
    completed: int = 0
    total: int = 1
    message: str = ""
    started_at: datetime | None = None
    completed_at: datetime | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.status, ResearchRunStatus):
            raise TypeError("status must be ResearchRunStatus")
        for name in ("generation", "completed", "total"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a nonnegative integer")
        if self.total == 0:
            raise ValueError("total must be positive")
        if not isinstance(self.message, str):
            raise TypeError("message must be a string")
        for name in ("started_at", "completed_at"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, normalize_utc(value, name))


@dataclass(frozen=True, slots=True)
class FreshnessDisplay:
    """Observation freshness derived from the injected service clock."""

    status: str
    observed_at: datetime | None
    age_seconds: float | None
    maximum_age_seconds: float

    def __post_init__(self) -> None:
        if self.status not in {"UNKNOWN", "FRESH", "STALE"}:
            raise ValueError("unsupported freshness status")
        if self.observed_at is not None:
            object.__setattr__(
                self, "observed_at", normalize_utc(self.observed_at, "observed_at")
            )
        if self.age_seconds is not None and self.age_seconds < 0:
            raise ValueError("age_seconds must be nonnegative")
        if self.maximum_age_seconds <= 0:
            raise ValueError("maximum_age_seconds must be positive")


@dataclass(frozen=True, slots=True)
class UnavailabilityDisplay:
    """A sanitized reason why a research slot or proposal is unavailable."""

    scope: str
    code: str
    message: str

    def __post_init__(self) -> None:
        for name in ("scope", "code", "message"):
            if (
                not isinstance(getattr(self, name), str)
                or not getattr(self, name).strip()
            ):
                raise ValueError(f"{name} must be nonblank")


@dataclass(frozen=True, slots=True)
class ResearchView:
    """Presentation-only research facts extracted from an admitted evaluation."""

    provider_id: str
    provider_version: str
    evidence_available: bool
    symbols: tuple[str, ...] = ()
    unavailable: tuple[UnavailabilityDisplay, ...] = ()
    snapshot_id: str | None = None
    lineage: ResearchLineageDisplay | None = None

    def __post_init__(self) -> None:
        for name in ("provider_id", "provider_version"):
            if (
                not isinstance(getattr(self, name), str)
                or not getattr(self, name).strip()
            ):
                raise ValueError(f"{name} must be nonblank")
        if not isinstance(self.evidence_available, bool):
            raise TypeError("evidence_available must be a bool")
        symbols = tuple(self.symbols)
        if any(not isinstance(value, str) or not value.strip() for value in symbols):
            raise TypeError("symbols must contain nonblank strings")
        unavailable = tuple(self.unavailable)
        if any(not isinstance(value, UnavailabilityDisplay) for value in unavailable):
            raise TypeError("unavailable must contain UnavailabilityDisplay values")
        object.__setattr__(self, "symbols", symbols)
        object.__setattr__(self, "unavailable", unavailable)
        if self.lineage is not None and not isinstance(
            self.lineage, ResearchLineageDisplay
        ):
            raise TypeError("lineage must be ResearchLineageDisplay or None")


@dataclass(frozen=True, slots=True)
class AllocationDisplay:
    """Descriptive current holdings allocation; no target is inferred."""

    symbol: str
    quantity: str
    market_value: str | None
    weight: str | None

    def __post_init__(self) -> None:
        if not isinstance(self.symbol, str) or not self.symbol.strip():
            raise ValueError("symbol must be nonblank")
        if not isinstance(self.quantity, str) or not self.quantity.strip():
            raise ValueError("quantity must be nonblank")


@dataclass(frozen=True, slots=True)
class PerformanceDisplay:
    """Optional descriptive performance/benchmark facts supplied by a pipeline."""

    benchmark: str
    portfolio_return: str
    benchmark_return: str
    excess_return: str | None = None
    period: str | None = None

    def __post_init__(self) -> None:
        for name in ("benchmark", "portfolio_return", "benchmark_return"):
            if (
                not isinstance(getattr(self, name), str)
                or not getattr(self, name).strip()
            ):
                raise ValueError(f"{name} must be nonblank")


@dataclass(frozen=True, slots=True)
class ReconciliationDisplay:
    """Sanitized status of the synthetic, disarmed reconciliation path."""

    status: str
    cumulative_filled_quantity: str
    fact_count: int
    recovery_required: bool
    reason: str | None = None

    def __post_init__(self) -> None:
        for name in ("status", "cumulative_filled_quantity"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be nonblank")
        if type(self.fact_count) is not int or self.fact_count < 0:
            raise ValueError("fact_count must be a nonnegative integer")
        if not isinstance(self.recovery_required, bool):
            raise TypeError("recovery_required must be bool")
        if self.reason is not None and (
            not isinstance(self.reason, str) or not self.reason.strip()
        ):
            raise ValueError("reason must be nonblank or None")


@dataclass(frozen=True, slots=True)
class RiskSummary:
    """Aggregated display facts; deterministic risk remains owned by ``risk.py``."""

    approved: int
    blocked: int
    unavailable: int
    reasons: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if any(
            type(value) is not int or value < 0
            for value in (self.approved, self.blocked, self.unavailable)
        ):
            raise ValueError("risk counts must be nonnegative integers")
        reasons = tuple(self.reasons)
        if any(not isinstance(value, str) or not value.strip() for value in reasons):
            raise TypeError("reasons must contain nonblank strings")
        object.__setattr__(self, "reasons", reasons)


class ObservationSource(Protocol):
    """One injected observation source; PM1 composes only synthetic fakes."""

    def observe(self) -> PortfolioObservation: ...


class EvaluationPipeline(Protocol):
    """Decision, deterministic risk, and preview-only planning boundary."""

    def __call__(
        self, observation: PortfolioObservation, *, decision_at: datetime
    ) -> PipelineEvaluation: ...


class SyntheticPilotController(Protocol):
    """Explicit fake-only action surface, separate from worker evaluation."""

    @property
    def last_preview(self) -> SyntheticPilotPreview | None: ...

    @property
    def last_authorization(self) -> SyntheticPilotAuthorization | None: ...

    @property
    def last_dispatch_result(self) -> SyntheticPilotDispatchResult | None: ...

    def preview(self, *, decision_at: datetime) -> SyntheticPilotPreview: ...

    def authorize(
        self, preview: SyntheticPilotPreview, *, approved_at: datetime
    ) -> SyntheticPilotAuthorization: ...

    def dispatch(
        self,
        preview: SyntheticPilotPreview,
        authorization: SyntheticPilotAuthorization,
        *,
        decision_at: datetime,
    ) -> SyntheticPilotDispatchResult: ...

    def recover(self, fact: SimulationRecoveryFact) -> SimulatedExecutionResult: ...


SimulationStatusReader = Callable[[], tuple["SimulationStatusProjection", ...]]
SimulationStatusExporter = Callable[[Path], Path]


@dataclass(frozen=True, slots=True)
class DecisionDisplay:
    symbol: str
    action: str
    target_quantity: str | None
    rationale: str
    evidence_available: bool
    provider_diagnostics: tuple[str, ...]
    risk_status: str
    risk_reasons: tuple[str, ...]
    recommendation_id: str

    def __post_init__(self) -> None:
        for name in (
            "symbol",
            "action",
            "rationale",
            "risk_status",
            "recommendation_id",
        ):
            if (
                not isinstance(getattr(self, name), str)
                or not getattr(self, name).strip()
            ):
                raise ValueError(f"{name} must be nonblank")
        if not isinstance(self.evidence_available, bool):
            raise TypeError("evidence_available must be a bool")
        provider_diagnostics = tuple(self.provider_diagnostics)
        if any(
            not isinstance(item, str) or not item.strip()
            for item in provider_diagnostics
        ):
            raise TypeError("provider_diagnostics must contain nonblank strings")
        object.__setattr__(self, "provider_diagnostics", provider_diagnostics)
        if self.target_quantity is not None and not isinstance(
            self.target_quantity, str
        ):
            raise TypeError("target_quantity must be string or None")
        reasons = tuple(self.risk_reasons)
        if any(not isinstance(reason, str) or not reason.strip() for reason in reasons):
            raise TypeError("risk_reasons must contain nonblank strings")
        object.__setattr__(self, "risk_reasons", reasons)


@dataclass(frozen=True, slots=True)
class PreviewLegDisplay:
    symbol: str
    side: str
    quantity: str
    reference_price: str | None
    status: str
    reasons: tuple[str, ...]

    def __post_init__(self) -> None:
        for name in ("symbol", "side", "quantity", "status"):
            if (
                not isinstance(getattr(self, name), str)
                or not getattr(self, name).strip()
            ):
                raise ValueError(f"{name} must be nonblank")
        if self.reference_price is not None and not isinstance(
            self.reference_price, str
        ):
            raise TypeError("reference_price must be string or None")
        reasons = tuple(self.reasons)
        if any(not isinstance(reason, str) or not reason.strip() for reason in reasons):
            raise TypeError("reasons must contain nonblank strings")
        object.__setattr__(self, "reasons", reasons)


@dataclass(frozen=True, slots=True)
class Arch149DiagnosticLegDisplay:
    """A hypothetical A149 step, kept outside Recommendation and OrderPlan."""

    symbol: str
    side: str
    quantity: str
    reference_price: str
    estimated_fill_price: str
    estimated_commission: str
    cost_case: str
    status: str
    rationale: str

    def __post_init__(self) -> None:
        for name in (
            "symbol",
            "side",
            "quantity",
            "reference_price",
            "estimated_fill_price",
            "estimated_commission",
            "cost_case",
            "status",
            "rationale",
        ):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be nonblank")
        if self.side not in {"BUY", "SELL"}:
            raise ValueError("side must be BUY or SELL")


@dataclass(frozen=True, slots=True)
class Arch149PreviewDisplay:
    """Persisted research-only target facts and hypothetical rebalance notes."""

    strategy_id: str
    classification: str
    evidence_status: str
    authority_status: str
    source_replay_id: str
    historical_evidence_summary: str
    input_source: str
    input_status: str
    input_as_of: str | None
    signal_date: str | None
    next_session: str | None
    selected_target: str | None
    ranked_scores: tuple[tuple[str, str], ...]
    account_value: str | None
    current_allocation: str
    target_allocation: str
    status: str
    reasons: tuple[str, ...]
    data_checks: tuple[str, ...]
    risk_status: str
    risk_reasons: tuple[str, ...]
    legs: tuple[Arch149DiagnosticLegDisplay, ...] = ()

    def __post_init__(self) -> None:
        for name in (
            "strategy_id",
            "classification",
            "evidence_status",
            "authority_status",
            "source_replay_id",
            "historical_evidence_summary",
            "input_source",
            "input_status",
            "current_allocation",
            "target_allocation",
            "status",
            "risk_status",
        ):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be nonblank")
        for name in (
            "input_as_of",
            "signal_date",
            "next_session",
            "selected_target",
            "account_value",
        ):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"{name} must be nonblank text or None")
        scores = tuple(tuple(item) for item in self.ranked_scores)
        if any(
            len(item) != 2
            or any(not isinstance(value, str) or not value.strip() for value in item)
            for item in scores
        ):
            raise ValueError("ranked_scores must contain symbol and score text")
        if len({symbol for symbol, _ in scores}) != len(scores):
            raise ValueError("ranked score symbols must be unique")
        object.__setattr__(self, "ranked_scores", scores)
        for name in ("reasons", "data_checks", "risk_reasons"):
            values = tuple(getattr(self, name))
            if any(not isinstance(value, str) or not value.strip() for value in values):
                raise ValueError(f"{name} must contain nonblank strings")
            object.__setattr__(self, name, values)
        legs = tuple(self.legs)
        if any(not isinstance(item, Arch149DiagnosticLegDisplay) for item in legs):
            raise TypeError("legs must contain Arch149DiagnosticLegDisplay values")
        object.__setattr__(self, "legs", legs)

    @property
    def order_authority(self) -> bool:
        return False

    @property
    def performance_evidence_available(self) -> bool:
        return False


@dataclass(frozen=True, slots=True)
class OutcomePresentation:
    portfolio_snapshot_id: UUID
    research_input_id: UUID
    decision_batch_id: UUID
    strategy_id: str
    strategy_version: str
    decision_at: datetime
    decisions: tuple[DecisionDisplay, ...]
    preview_legs: tuple[PreviewLegDisplay, ...]
    diagnostics: tuple[str, ...] = ()
    arch149_preview: Arch149PreviewDisplay | None = None

    def __post_init__(self) -> None:
        for name in (
            "portfolio_snapshot_id",
            "research_input_id",
            "decision_batch_id",
        ):
            if not isinstance(getattr(self, name), UUID):
                raise TypeError(f"{name} must be UUID")
        for name in ("strategy_id", "strategy_version"):
            if (
                not isinstance(getattr(self, name), str)
                or not getattr(self, name).strip()
            ):
                raise ValueError(f"{name} must be nonblank")
        object.__setattr__(
            self, "decision_at", normalize_utc(self.decision_at, "decision_at")
        )
        decisions = tuple(self.decisions)
        preview_legs = tuple(self.preview_legs)
        diagnostics = tuple(self.diagnostics)
        if any(not isinstance(item, DecisionDisplay) for item in decisions):
            raise TypeError("decisions must contain DecisionDisplay values")
        if any(not isinstance(item, PreviewLegDisplay) for item in preview_legs):
            raise TypeError("preview_legs must contain PreviewLegDisplay values")
        if any(not isinstance(item, str) or not item.strip() for item in diagnostics):
            raise TypeError("diagnostics must contain nonblank strings")
        if self.arch149_preview is not None and not isinstance(
            self.arch149_preview, Arch149PreviewDisplay
        ):
            raise TypeError("arch149_preview must be Arch149PreviewDisplay or None")
        object.__setattr__(self, "decisions", decisions)
        object.__setattr__(self, "preview_legs", preview_legs)
        object.__setattr__(self, "diagnostics", diagnostics)


@dataclass(frozen=True, slots=True)
class PipelineEvaluation:
    """One pure domain result plus stable inputs and audit-only facts.

    ``semantic_inputs`` omits polling timestamps and generated IDs. It binds
    stable source/model/risk inputs so repeated synthetic polling or process
    restart cannot create another record for the same semantic evaluation.
    ``audit_payload`` preserves the fuller research, risk, and preview result.
    """

    presentation: OutcomePresentation
    semantic_inputs: dict[str, object]
    audit_payload: dict[str, object]
    reconciliation_request: SyntheticReconciliationRequest | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.presentation, OutcomePresentation):
            raise TypeError("presentation must be OutcomePresentation")
        if self.reconciliation_request is not None and not isinstance(
            self.reconciliation_request, SyntheticReconciliationRequest
        ):
            raise TypeError(
                "reconciliation_request must be SyntheticReconciliationRequest or None"
            )
        for name in ("semantic_inputs", "audit_payload"):
            value = getattr(self, name)
            if not isinstance(value, dict):
                raise TypeError(f"{name} must be a JSON object")
            copied = _json_copy(value)
            _reject_sensitive_keys(copied)
            object.__setattr__(self, name, copied)


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    stored: StoredOutcome
    presentation: OutcomePresentation
    research: ResearchView | None = None
    performance: PerformanceDisplay | None = None


@dataclass(frozen=True, slots=True)
class SyntheticPilotState:
    """Authoritative effective state of the current synthetic pilot preview/approval."""

    preview_consumed: bool = False
    preview_expired: bool = False
    preview_ready: bool = False
    authorization_bound: bool = False
    authorization_expired: bool = False
    effective_authorized: bool = False


@dataclass(frozen=True, slots=True)
class PortfolioManagerSnapshot:
    lifecycle: ServiceLifecycle
    account_fingerprint: str
    observation: PortfolioObservation | None
    latest: OutcomePresentation | None
    history: tuple[HistoryEntry, ...]
    monitor_health: WorkerHealth
    research_health: WorkerHealth
    diagnostic: str | None = None
    mode: str = "SYNTHETIC / DISARMED"
    progress: ResearchProgress = ResearchProgress(ResearchRunStatus.IDLE)
    freshness: FreshnessDisplay = FreshnessDisplay("UNKNOWN", None, None, 300.0)
    research: ResearchView | None = None
    allocation: tuple[AllocationDisplay, ...] = ()
    risk: RiskSummary = RiskSummary(0, 0, 0)
    performance: PerformanceDisplay | None = None
    unavailable: tuple[UnavailabilityDisplay, ...] = ()
    reconciliation: ReconciliationDisplay | None = None
    operating_mode: OperatingMode = OperatingMode.RESEARCH
    qualification: tuple[OperatingCompositionEntry, ...] = ()
    execution_authorization: ExecutionAuthorizationDisplay = (
        ExecutionAuthorizationDisplay()
    )
    synthetic_pilot_preview: SyntheticPilotPreview | None = None
    synthetic_pilot_authorization: SyntheticPilotAuthorization | None = None
    synthetic_pilot_result: SyntheticPilotDispatchResult | None = None
    synthetic_pilot_state: SyntheticPilotState = SyntheticPilotState()
    kill_switch_engaged: bool = False
    kill_switch_reason: str | None = None
    oauth_expiry_status: str | None = None
    oauth_expiry_detail: str | None = None
    equity_curve_points: tuple[tuple[str, float, float | None], ...] = ()
    trading_window: TradingWindowAssessment | None = None
    strategy_pivot: PivotAssessment | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.lifecycle, ServiceLifecycle):
            raise TypeError("lifecycle must be ServiceLifecycle")
        AccountBinding(self.account_fingerprint)
        if self.observation is not None and not isinstance(
            self.observation, PortfolioObservation
        ):
            raise TypeError("observation must be PortfolioObservation or None")
        if self.latest is not None and not isinstance(self.latest, OutcomePresentation):
            raise TypeError("latest must be OutcomePresentation or None")
        history = tuple(self.history)
        if any(not isinstance(item, HistoryEntry) for item in history):
            raise TypeError("history must contain HistoryEntry values")
        if not isinstance(self.monitor_health, WorkerHealth):
            raise TypeError("monitor_health must be WorkerHealth")
        if not isinstance(self.research_health, WorkerHealth):
            raise TypeError("research_health must be WorkerHealth")
        if not isinstance(self.progress, ResearchProgress):
            raise TypeError("progress must be ResearchProgress")
        if not isinstance(self.freshness, FreshnessDisplay):
            raise TypeError("freshness must be FreshnessDisplay")
        if self.research is not None and not isinstance(self.research, ResearchView):
            raise TypeError("research must be ResearchView or None")
        allocation = tuple(self.allocation)
        if any(not isinstance(item, AllocationDisplay) for item in allocation):
            raise TypeError("allocation must contain AllocationDisplay values")
        if not isinstance(self.risk, RiskSummary):
            raise TypeError("risk must be RiskSummary")
        if self.performance is not None and not isinstance(
            self.performance, PerformanceDisplay
        ):
            raise TypeError("performance must be PerformanceDisplay or None")
        if self.reconciliation is not None and not isinstance(
            self.reconciliation, ReconciliationDisplay
        ):
            raise TypeError("reconciliation must be ReconciliationDisplay or None")
        if not isinstance(self.operating_mode, OperatingMode):
            raise TypeError("operating_mode must be OperatingMode")
        qualification = tuple(self.qualification)
        if any(
            not isinstance(item, OperatingCompositionEntry) for item in qualification
        ):
            raise TypeError(
                "qualification must contain OperatingCompositionEntry values"
            )
        if not isinstance(self.execution_authorization, ExecutionAuthorizationDisplay):
            raise TypeError(
                "execution_authorization must be ExecutionAuthorizationDisplay"
            )
        if not isinstance(self.synthetic_pilot_state, SyntheticPilotState):
            raise TypeError("synthetic_pilot_state must be SyntheticPilotState")
        if type(self.kill_switch_engaged) is not bool:
            raise TypeError("kill_switch_engaged must be a bool")
        if self.kill_switch_reason is not None and (
            not isinstance(self.kill_switch_reason, str)
            or not self.kill_switch_reason.strip()
        ):
            raise ValueError("kill_switch_reason must be nonblank or None")
        if self.oauth_expiry_status is not None and self.oauth_expiry_status not in {
            "FRESH",
            "EXPIRING_SOON",
            "EXPIRED",
        }:
            raise ValueError(
                "oauth_expiry_status must be FRESH, EXPIRING_SOON, EXPIRED, or None"
            )
        if self.oauth_expiry_detail is not None and (
            not isinstance(self.oauth_expiry_detail, str)
            or not self.oauth_expiry_detail.strip()
        ):
            raise ValueError("oauth_expiry_detail must be nonblank or None")
        equity_curve_points = tuple(self.equity_curve_points)
        if self.trading_window is not None and not isinstance(
            self.trading_window, TradingWindowAssessment
        ):
            raise TypeError("trading_window must be TradingWindowAssessment or None")
        if self.strategy_pivot is not None and not isinstance(
            self.strategy_pivot, PivotAssessment
        ):
            raise TypeError("strategy_pivot must be PivotAssessment or None")
        unavailable = tuple(self.unavailable)
        if any(not isinstance(item, UnavailabilityDisplay) for item in unavailable):
            raise TypeError("unavailable must contain UnavailabilityDisplay values")
        object.__setattr__(self, "history", history)
        object.__setattr__(self, "allocation", allocation)
        object.__setattr__(self, "unavailable", unavailable)
        object.__setattr__(self, "qualification", qualification)
        object.__setattr__(self, "equity_curve_points", equity_curve_points)

    @property
    def research_progress(self) -> ResearchProgress:
        """Compatibility spelling for presentation consumers."""
        return self.progress

    @property
    def observation_freshness(self) -> FreshnessDisplay:
        """Compatibility spelling for presentation consumers."""
        return self.freshness

    @property
    def research_view(self) -> ResearchView | None:
        return self.research

    @property
    def allocation_view(self) -> tuple[AllocationDisplay, ...]:
        return self.allocation

    @property
    def risk_summary(self) -> RiskSummary:
        return self.risk

    @property
    def performance_view(self) -> PerformanceDisplay | None:
        return self.performance

    @property
    def unavailability(self) -> tuple[UnavailabilityDisplay, ...]:
        return self.unavailable


class PortfolioManagerApplicationService:
    """Manually started pair of independent workers with cached GUI facts.

    The monitor publishes adopted observations. The research worker consumes
    those observations and composes the injected decision/risk/preview pipeline.
    It has no execution interface. Stop sets a cooperative event and returns
    without joining a worker, calling a provider, or waiting for SQLite.
    """

    def __init__(
        self,
        *,
        account_binding: AccountBinding,
        state_root: str | Path,
        observation_source: ObservationSource,
        pipeline: EvaluationPipeline,
        monitoring_interval: float = 1.0,
        research_interval: float = 0.0,
        freshness_limit: float = 300.0,
        clock: Callable[[], datetime] | None = None,
        state_store: PortfolioManagerStore | None = None,
        simulation_status_reader: SimulationStatusReader | None = None,
        simulation_status_exporter: SimulationStatusExporter | None = None,
        operating_mode: OperatingMode = OperatingMode.RESEARCH,
        synthetic_pilot_controller: SyntheticPilotController | None = None,
        shadow_observation_attested: bool = False,
        shadow_market_inputs_admitted: bool = False,
        supervised_coordinator: SupervisedExecutionCoordinator | None = None,
        oauth_expires_at_utc: datetime | None = None,
        trading_window_evaluator: TradingWindowEvaluator | None = None,
        strategy_pivot: PivotAssessment | None = None,
    ) -> None:
        if not isinstance(account_binding, AccountBinding):
            raise TypeError("an explicit AccountBinding is required")
        if not isinstance(state_root, (str, Path)) or not str(state_root).strip():
            raise ValueError("state_root must be a nonblank path")
        if not callable(getattr(observation_source, "observe", None)):
            raise TypeError("observation_source must implement observe()")
        if not callable(pipeline):
            raise TypeError("pipeline must be callable")
        if (
            isinstance(monitoring_interval, bool)
            or not isinstance(monitoring_interval, (int, float))
            or not 0.01 <= monitoring_interval <= 3600
        ):
            raise ValueError("monitoring_interval must be from 0.01 to 3600 seconds")
        if (
            isinstance(research_interval, bool)
            or not isinstance(research_interval, (int, float))
            or not 0 <= research_interval <= 3600
        ):
            raise ValueError("research_interval must be from 0 to 3600 seconds")
        if (
            isinstance(freshness_limit, bool)
            or not isinstance(freshness_limit, (int, float))
            or not 0.01 <= freshness_limit <= 86400
        ):
            raise ValueError("freshness_limit must be from 0.01 to 86400 seconds")
        if clock is not None and not callable(clock):
            raise TypeError("clock must be callable")
        if state_store is not None and not isinstance(
            state_store, PortfolioManagerStore
        ):
            raise TypeError("state_store must be PortfolioManagerStore or None")
        if simulation_status_reader is not None and not callable(
            simulation_status_reader
        ):
            raise TypeError("simulation_status_reader must be callable or None")
        if simulation_status_exporter is not None and not callable(
            simulation_status_exporter
        ):
            raise TypeError("simulation_status_exporter must be callable or None")
        if not isinstance(operating_mode, OperatingMode):
            raise TypeError("operating_mode must be OperatingMode")
        if not isinstance(shadow_observation_attested, bool):
            raise TypeError("shadow_observation_attested must be bool")
        if not isinstance(shadow_market_inputs_admitted, bool):
            raise TypeError("shadow_market_inputs_admitted must be bool")
        if synthetic_pilot_controller is not None and any(
            not callable(getattr(synthetic_pilot_controller, name, None))
            for name in ("preview", "authorize", "dispatch")
        ):
            raise TypeError("synthetic_pilot_controller has an invalid action surface")
        if (
            state_store is not None
            and state_store.account_fingerprint != account_binding.fingerprint
        ):
            raise ValueError("state_store account does not match AccountBinding")
        if supervised_coordinator is not None and not isinstance(
            supervised_coordinator, SupervisedExecutionCoordinator
        ):
            raise TypeError(
                "supervised_coordinator must be SupervisedExecutionCoordinator or None"
            )
        if (
            supervised_coordinator is not None
            and supervised_coordinator.account_binding.fingerprint
            != account_binding.fingerprint
        ):
            raise ValueError(
                "supervised_coordinator account does not match AccountBinding"
            )
        if oauth_expires_at_utc is not None:
            oauth_expires_at_utc = normalize_utc(
                oauth_expires_at_utc, "oauth_expires_at_utc"
            )
        if trading_window_evaluator is not None and not isinstance(
            trading_window_evaluator, TradingWindowEvaluator
        ):
            raise TypeError(
                "trading_window_evaluator must be TradingWindowEvaluator or None"
            )
        if strategy_pivot is not None and not isinstance(
            strategy_pivot, PivotAssessment
        ):
            raise TypeError("strategy_pivot must be PivotAssessment or None")
        self._binding = account_binding
        self._source = observation_source
        self._pipeline = pipeline
        self._interval = float(monitoring_interval)
        self._research_interval = float(research_interval)
        self._freshness_limit = float(freshness_limit)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._store = state_store or PortfolioManagerStore(
            state_root, account_binding.fingerprint
        )
        self._simulation_status_reader = simulation_status_reader
        self._simulation_status_exporter = simulation_status_exporter
        self._synthetic_pilot_controller = synthetic_pilot_controller
        self._supervised_coordinator = supervised_coordinator
        self._oauth_expires_at_utc = oauth_expires_at_utc
        self._trading_window_evaluator = (
            trading_window_evaluator
            if trading_window_evaluator is not None
            else TradingWindowEvaluator()
        )
        self._strategy_pivot = strategy_pivot
        self._operating_mode = operating_mode
        self._shadow_observation_attested = shadow_observation_attested
        self._shadow_market_inputs_admitted = shadow_market_inputs_admitted
        self._shadow_ready = (
            shadow_observation_attested
            and shadow_market_inputs_admitted
            and synthetic_pilot_controller is None
        )
        self._synthetic_pilot_authorized = False
        self._synthetic_pilot_preview: SyntheticPilotPreview | None = None
        self._synthetic_pilot_authorization: SyntheticPilotAuthorization | None = None
        self._synthetic_pilot_result: SyntheticPilotDispatchResult | None = None
        self._synthetic_pilot_admission = Event()
        self._synthetic_pilot_epoch = 0
        self._synthetic_pilot_preview_epoch = 0
        self._synthetic_pilot_authorization_epoch = 0
        self._synthetic_pilot_calls = 0
        self._lock = Lock()
        self._condition = Condition(self._lock)
        # Shared only by monitor publication and worker-side DB admission. Stop
        # never acquires this lock, so UI responsiveness is independent of I/O.
        self._preview_admission = Lock()
        self._desktop_workers = DesktopWorkers()
        self._stop = self._desktop_workers.stop_event
        self._last_research_monotonic: float | None = None
        self._generation = 0
        self._observation_revision = 0
        self._manual_request_seq = 0
        self._manual_observed_seq = 0
        self._manual_research_ready_seq = 0
        self._manual_research_consumed_seq = 0
        initial_kill_switch = (
            None
            if self._supervised_coordinator is None
            else self._supervised_coordinator.store.kill_switch_state()
        )
        self._cached_kill_switch_state: KillSwitchState | None = initial_kill_switch
        oauth_expiry_status, oauth_expiry_detail = self._oauth_expiry_fields()
        self._snapshot = PortfolioManagerSnapshot(
            lifecycle=ServiceLifecycle.STOPPED,
            account_fingerprint=account_binding.fingerprint,
            observation=None,
            latest=None,
            history=(),
            monitor_health=WorkerHealth.STOPPED,
            research_health=WorkerHealth.STOPPED,
            freshness=FreshnessDisplay("UNKNOWN", None, None, self._freshness_limit),
            operating_mode=operating_mode,
            qualification=operating_composition(
                operating_mode,
                synthetic_pilot_available=synthetic_pilot_controller is not None,
                shadow_observation_attested=self._shadow_observation_attested,
                shadow_market_inputs_admitted=self._shadow_market_inputs_admitted,
            ),
            execution_authorization=execution_authorization_display(
                mode=operating_mode,
                synthetic_pilot_available=synthetic_pilot_controller is not None,
                synthetic_pilot_authorized=False,
                shadow_ready=self._shadow_ready,
            ),
            kill_switch_engaged=(
                False if initial_kill_switch is None else initial_kill_switch.engaged
            ),
            kill_switch_reason=(
                None if initial_kill_switch is None else initial_kill_switch.reason
            ),
            oauth_expiry_status=oauth_expiry_status,
            oauth_expiry_detail=oauth_expiry_detail,
            strategy_pivot=self._strategy_pivot,
        )

    @property
    def state_path(self) -> Path:
        """Expose only the selected PM account's durable namespace path."""
        return self._store.path

    def simulation_status(self) -> tuple[SimulationStatusProjection, ...]:
        """Return an optional synthetic simulation status projection."""
        reader = self._simulation_status_reader
        return () if reader is None else tuple(reader())

    def export_simulation_status(self, destination: str | Path) -> Path:
        """Export optional synthetic simulation status to an explicit path."""
        exporter = self._simulation_status_exporter
        if exporter is None:
            raise RuntimeError("simulation status export is unavailable")
        target = Path(destination).expanduser()
        if not target.is_absolute():
            raise ValueError("simulation status export path must be absolute")
        result = exporter(target)
        if not isinstance(result, Path):
            raise TypeError("simulation status exporter must return a Path")
        return result

    @property
    def research_interval(self) -> float:
        """Current in-process cadence; no OS scheduler is installed or changed."""
        return self._research_interval

    @property
    def schedule_interval(self) -> float:
        """Alias emphasizing that this is process-local scheduling only."""
        return self.research_interval

    def set_research_interval(self, seconds: float) -> None:
        """Change the process-local cadence for subsequent research runs."""
        if (
            isinstance(seconds, bool)
            or not isinstance(seconds, (int, float))
            or not 0 <= seconds <= 3600
        ):
            raise ValueError("research interval must be from 0 to 3600 seconds")
        with self._condition:
            self._research_interval = float(seconds)
            self._condition.notify_all()

    def set_schedule_interval(self, seconds: float) -> None:
        self.set_research_interval(seconds)

    def set_operating_mode(self, mode: OperatingMode) -> None:
        """Select a desktop composition while stopped; gated modes stay gated."""
        if not isinstance(mode, OperatingMode):
            raise TypeError("mode must be OperatingMode")
        if mode is OperatingMode.SYNTHETIC_SIMULATION and (
            self._synthetic_pilot_controller is None
        ):
            raise ValueError(
                "the explicit synthetic simulation composition is unavailable"
            )
        with self._condition:
            self._refresh_lifecycle_locked()
            if (
                self._workers_alive_locked()
                or self._synthetic_pilot_calls
                or self._snapshot.lifecycle
                not in {
                    ServiceLifecycle.STOPPED,
                    ServiceLifecycle.BLOCKED,
                }
            ):
                raise RuntimeError("stop workers before changing the operating mode")
            self._synthetic_pilot_epoch += 1
            self._synthetic_pilot_admission.clear()
            self._operating_mode = mode
            self._synthetic_pilot_authorized = False
            self._synthetic_pilot_preview = None
            self._synthetic_pilot_preview_epoch = 0
            self._synthetic_pilot_authorization = None
            self._synthetic_pilot_authorization_epoch = 0
            self._synthetic_pilot_result = None
            self._snapshot = replace(
                self._snapshot,
                operating_mode=mode,
            )
            self._publish_synthetic_pilot_snapshot_locked()
            self._condition.notify_all()

    def preview_synthetic_pilot(
        self, *, decision_at: datetime | None = None
    ) -> SyntheticPilotPreview:
        """Build a fresh synthetic proposal through the controller boundary."""
        controller, epoch = self._begin_synthetic_pilot_call()
        try:
            preview = controller.preview(
                decision_at=normalize_utc(
                    self._clock() if decision_at is None else decision_at,
                    "decision_at",
                )
            )
            with self._condition:
                if not self._synthetic_pilot_call_is_current_locked(epoch):
                    raise RuntimeError(
                        "synthetic preview completed after Stop; result held"
                    )
                self._synthetic_pilot_preview = preview
                self._synthetic_pilot_preview_epoch = epoch
                self._synthetic_pilot_authorization = None
                self._synthetic_pilot_authorization_epoch = 0
                self._synthetic_pilot_authorized = False
                self._synthetic_pilot_result = None
                self._publish_synthetic_pilot_snapshot_locked()
            return preview
        finally:
            self._finish_synthetic_pilot_call()

    def authorize_synthetic_pilot(
        self, *, preview_id: UUID, approved_at: datetime | None = None
    ) -> SyntheticPilotAuthorization:
        """Authorize one exact fresh preview for fake-only simulation."""
        controller, epoch = self._begin_synthetic_pilot_call()
        try:
            with self._condition:
                preview = self._synthetic_pilot_preview
            if preview is None or preview.preview_id != preview_id:
                raise RuntimeError("the requested synthetic preview is not current")
            authorization = controller.authorize(
                preview,
                approved_at=normalize_utc(
                    self._clock() if approved_at is None else approved_at,
                    "approved_at",
                ),
            )
            if authorization.preview_id != preview_id:
                raise RuntimeError(
                    "synthetic authorization did not bind the exact preview"
                )
            with self._condition:
                if not self._synthetic_pilot_call_is_current_locked(epoch):
                    raise RuntimeError(
                        "authorization completed after Stop; result held"
                    )
                if (
                    self._synthetic_pilot_preview is None
                    or self._synthetic_pilot_preview.preview_id != preview_id
                ):
                    raise RuntimeError(
                        "synthetic preview changed before authorization completed"
                    )
                self._synthetic_pilot_authorization = authorization
                self._synthetic_pilot_authorization_epoch = epoch
                self._synthetic_pilot_authorized = True
                self._publish_synthetic_pilot_snapshot_locked()
            return authorization
        finally:
            self._finish_synthetic_pilot_call()

    def dispatch_synthetic_pilot(
        self,
        *,
        preview_id: UUID,
        authorization_id: UUID,
        decision_at: datetime | None = None,
    ) -> SyntheticPilotDispatchResult:
        """Dispatch only an exact, manually authorized fake simulation preview."""
        controller, _epoch = self._begin_synthetic_pilot_call()
        try:
            with self._condition:
                preview = self._synthetic_pilot_preview
                authorization = self._synthetic_pilot_authorization
            if preview is None or preview.preview_id != preview_id:
                raise RuntimeError("the requested synthetic preview is not current")
            if (
                authorization is None
                or authorization.authorization_id != authorization_id
            ):
                raise RuntimeError(
                    "the requested synthetic authorization is not current"
                )
            result = controller.dispatch(
                preview,
                authorization,
                decision_at=normalize_utc(
                    self._clock() if decision_at is None else decision_at,
                    "decision_at",
                ),
            )
            with self._condition:
                self._synthetic_pilot_result = result
                if self._synthetic_pilot_admission.is_set() and (
                    self._snapshot.lifecycle is ServiceLifecycle.RUNNING
                ):
                    self._synthetic_pilot_authorized = False
                    self._synthetic_pilot_authorization = None
                    self._synthetic_pilot_authorization_epoch = 0
                else:
                    self._synthetic_pilot_authorized = False
                self._publish_synthetic_pilot_snapshot_locked()
            return result
        finally:
            self._finish_synthetic_pilot_call()

    def recover_synthetic_pilot(
        self, fact: SimulationRecoveryFact
    ) -> SimulatedExecutionResult:
        """Resolve one typed synthetic fact while stopped; no GUI override path."""
        controller = self._synthetic_pilot_controller
        if (
            controller is None
            or self._operating_mode is not OperatingMode.SYNTHETIC_SIMULATION
        ):
            raise RuntimeError("the explicit synthetic simulation mode is not selected")
        with self._condition:
            self._refresh_lifecycle_locked()
            if (
                self._synthetic_pilot_admission.is_set()
                or self._workers_alive_locked()
                or self._snapshot.lifecycle is not ServiceLifecycle.STOPPED
            ):
                raise RuntimeError("stop the synthetic simulation before recovery")
            self._synthetic_pilot_calls += 1
        try:
            return controller.recover(fact)
        finally:
            self._finish_synthetic_pilot_call()

    def synthetic_pilot_remaining_validity(self) -> tuple[float | None, float | None]:
        """Return remaining preview and authorization validity in seconds."""
        with self._condition:
            controller = self._synthetic_pilot_controller
            preview = self._synthetic_pilot_preview
            authorization = self._synthetic_pilot_authorization
        if controller is None:
            return None, None
        checker = getattr(controller, "remaining_validity_seconds", None)
        if not callable(checker):
            return None, None
        return checker(preview=preview, authorization=authorization)

    def _begin_synthetic_pilot_call(self) -> tuple[SyntheticPilotController, int]:
        with self._condition:
            controller = self._synthetic_pilot_controller
            if (
                controller is None
                or self._operating_mode is not OperatingMode.SYNTHETIC_SIMULATION
            ):
                raise RuntimeError(
                    "the explicit synthetic simulation mode is not selected"
                )
            if not self._synthetic_pilot_admission.is_set():
                raise RuntimeError(
                    "synthetic simulation is stopped or closing admission"
                )
            if self._snapshot.lifecycle is not ServiceLifecycle.RUNNING:
                raise RuntimeError("start the synthetic simulation before acting")
            self._synthetic_pilot_calls += 1
            return controller, self._synthetic_pilot_epoch

    def _finish_synthetic_pilot_call(self) -> None:
        with self._condition:
            self._synthetic_pilot_calls -= 1
            self._condition.notify_all()

    def _synthetic_pilot_call_is_current_locked(self, epoch: int) -> bool:
        return (
            epoch == self._synthetic_pilot_epoch
            and self._synthetic_pilot_admission.is_set()
            and self._snapshot.lifecycle is ServiceLifecycle.RUNNING
        )

    def _effective_synthetic_pilot_state_locked(self) -> SyntheticPilotState:
        controller = self._synthetic_pilot_controller
        preview = self._synthetic_pilot_preview
        authorization = self._synthetic_pilot_authorization
        result = self._synthetic_pilot_result
        matching_result = (
            result
            if (
                preview is not None
                and result is not None
                and result.preview_id == preview.preview_id
            )
            else None
        )
        preview_consumed = matching_result is not None
        preview_remaining: float | None = None
        auth_remaining: float | None = None
        if controller is not None:
            checker = getattr(controller, "remaining_validity_seconds", None)
            if callable(checker):
                preview_remaining, auth_remaining = checker(
                    preview=preview, authorization=authorization
                )
        raw_status = None if preview is None else getattr(preview, "status", "UNKNOWN")
        preview_status = (
            "UNAVAILABLE"
            if preview is None
            else str(getattr(raw_status, "value", raw_status))
        )
        preview_epoch_ok = (
            preview is not None
            and self._synthetic_pilot_preview_epoch == self._synthetic_pilot_epoch
        )
        preview_expired = (
            preview is not None
            and not preview_consumed
            and preview_remaining is not None
            and preview_remaining <= 0.0
        )
        preview_ready = (
            preview_epoch_ok
            and not preview_consumed
            and preview_status == "READY"
            and not preview_expired
        )
        auth_epoch_ok = (
            authorization is not None
            and self._synthetic_pilot_authorization_epoch == self._synthetic_pilot_epoch
        )
        authorization_bound = (
            preview_epoch_ok
            and auth_epoch_ok
            and not preview_consumed
            and preview is not None
            and authorization is not None
            and authorization.preview_id == preview.preview_id
            and authorization.request_id == preview.request_id
            and authorization.preview_digest == preview.preview_digest
        )
        authorization_expired = (
            authorization is not None
            and not preview_consumed
            and auth_remaining is not None
            and auth_remaining <= 0.0
        )
        effective_authorized = (
            self._operating_mode is OperatingMode.SYNTHETIC_SIMULATION
            and controller is not None
            and self._snapshot.lifecycle is ServiceLifecycle.RUNNING
            and self._synthetic_pilot_admission.is_set()
            and self._synthetic_pilot_authorized
            and preview_ready
            and authorization_bound
            and not authorization_expired
        )
        return SyntheticPilotState(
            preview_consumed=preview_consumed,
            preview_expired=preview_expired,
            preview_ready=preview_ready,
            authorization_bound=authorization_bound,
            authorization_expired=authorization_expired,
            effective_authorized=effective_authorized,
        )

    def _publish_synthetic_pilot_snapshot_locked(self) -> None:
        state = self._effective_synthetic_pilot_state_locked()
        if self._synthetic_pilot_authorized and not state.effective_authorized:
            self._synthetic_pilot_authorized = False
        auth_expired_display = (
            self._synthetic_pilot_authorization is not None
            and not state.preview_consumed
            and (state.authorization_expired or state.preview_expired)
        )
        qualification = operating_composition(
            self._operating_mode,
            synthetic_pilot_available=(self._synthetic_pilot_controller is not None),
            synthetic_pilot_authorized=state.effective_authorized,
            shadow_observation_attested=self._shadow_observation_attested,
            shadow_market_inputs_admitted=self._shadow_market_inputs_admitted,
        )
        execution_authorization = execution_authorization_display(
            mode=self._operating_mode,
            synthetic_pilot_available=(self._synthetic_pilot_controller is not None),
            synthetic_pilot_authorized=state.effective_authorized,
            synthetic_pilot_expired=auth_expired_display,
            shadow_ready=self._shadow_ready,
        )
        if (
            self._snapshot.qualification != qualification
            or self._snapshot.execution_authorization != execution_authorization
            or self._snapshot.synthetic_pilot_preview != self._synthetic_pilot_preview
            or self._snapshot.synthetic_pilot_authorization
            != self._synthetic_pilot_authorization
            or self._snapshot.synthetic_pilot_result != self._synthetic_pilot_result
            or self._snapshot.synthetic_pilot_state != state
        ):
            self._snapshot = replace(
                self._snapshot,
                qualification=qualification,
                execution_authorization=execution_authorization,
                synthetic_pilot_preview=self._synthetic_pilot_preview,
                synthetic_pilot_authorization=self._synthetic_pilot_authorization,
                synthetic_pilot_result=self._synthetic_pilot_result,
                synthetic_pilot_state=state,
            )

    def refresh(self) -> bool:
        """Request an immediate observation without blocking the caller/UI thread."""
        with self._condition:
            if self._snapshot.lifecycle not in {
                ServiceLifecycle.STARTING,
                ServiceLifecycle.RUNNING,
            }:
                return False
            self._manual_request_seq += 1
            if self._snapshot.progress.status not in {
                ResearchRunStatus.RUNNING,
            }:
                self._snapshot = replace(
                    self._snapshot,
                    progress=replace(
                        self._snapshot.progress,
                        status=ResearchRunStatus.WAITING,
                        message="Manual refresh requested",
                    ),
                )
            self._condition.notify_all()
            return True

    def request_refresh(self) -> bool:
        """Named alias for callers that treat refresh as a queued request."""
        return self.refresh()

    def _now(self) -> datetime:
        return normalize_utc(self._clock(), "now")

    def _oauth_expiry_fields(self) -> tuple[str | None, str | None]:
        if self._oauth_expires_at_utc is None:
            return (None, None)
        remaining_seconds = int(
            (self._oauth_expires_at_utc - self._now()).total_seconds()
        )
        cutoff = self._oauth_expires_at_utc.isoformat()
        if remaining_seconds <= 0:
            return (
                "EXPIRED",
                f"OAuth token EXPIRED at {cutoff} — re-run Stage 1 OAuth.",
            )
        if remaining_seconds <= 86400:
            hours = remaining_seconds // 3600
            return (
                "EXPIRING_SOON",
                f"OAuth token expires soon ({hours}h remaining; cutoff {cutoff}).",
            )
        days = remaining_seconds // 86400
        hours = (remaining_seconds % 86400) // 3600
        return (
            "FRESH",
            f"OAuth token fresh ({days}d {hours}h remaining; cutoff {cutoff}).",
        )

    def kill_switch_state(self) -> KillSwitchState | None:
        """Return cached kill-switch state without touching SQLite on the UI thread."""
        with self._condition:
            return self._cached_kill_switch_state

    def refresh_kill_switch_state(self) -> KillSwitchState | None:
        """Explicitly reload durable kill-switch state from SQLite and update cache."""
        coordinator = self._supervised_coordinator
        if coordinator is None:
            return None
        state = coordinator.store.kill_switch_state()
        with self._condition:
            self._cached_kill_switch_state = state
            if (
                self._snapshot.kill_switch_engaged != state.engaged
                or self._snapshot.kill_switch_reason != state.reason
            ):
                self._snapshot = replace(
                    self._snapshot,
                    kill_switch_engaged=state.engaged,
                    kill_switch_reason=state.reason,
                )
            self._condition.notify_all()
        return state

    def engage_kill_switch(
        self, reason: str, *, actor: str = "owner"
    ) -> KillSwitchState:
        """Engage the durable supervised kill switch and stop running workers."""
        coordinator = self._supervised_coordinator
        if coordinator is None:
            raise RuntimeError("SUPERVISED_COORDINATOR_NOT_ATTACHED")
        state = coordinator.engage_kill_switch(reason, actor=actor, at=self._now())
        with self._condition:
            self._cached_kill_switch_state = state
            self._refresh_lifecycle_locked()
            should_stop = (
                self._snapshot.lifecycle
                in {
                    ServiceLifecycle.STARTING,
                    ServiceLifecycle.RUNNING,
                }
                or self._workers_alive_locked()
            )
            self._snapshot = replace(
                self._snapshot,
                kill_switch_engaged=state.engaged,
                kill_switch_reason=state.reason,
            )
            self._condition.notify_all()
        if should_stop:
            self.stop()
        return state

    def evaluate_trading_window(self) -> TradingWindowAssessment:
        """Evaluate the current service clock against the NYSE trading window."""
        return self._trading_window_evaluator.evaluate(
            normalize_utc(self._clock(), "now_utc")
        )

    def _safe_trading_window(self, now_utc: datetime) -> TradingWindowAssessment | None:
        try:
            return self._trading_window_evaluator.evaluate(
                normalize_utc(now_utc, "now_utc")
            )
        except TradingWindowError:
            return None

    def snapshot(self) -> PortfolioManagerSnapshot:
        with self._condition:
            self._refresh_lifecycle_locked()
            self._publish_synthetic_pilot_snapshot_locked()
            now = self._clock()
            freshness = _freshness(
                self._snapshot.observation, now, self._freshness_limit
            )
            trading_window = self._safe_trading_window(now)
            oauth_expiry_status, oauth_expiry_detail = self._oauth_expiry_fields()
            kill_switch = self._cached_kill_switch_state
            updates: dict[str, object] = {}
            if self._snapshot.freshness != freshness:
                updates["freshness"] = freshness
            if self._snapshot.trading_window != trading_window:
                updates["trading_window"] = trading_window
            if self._snapshot.oauth_expiry_status != oauth_expiry_status:
                updates["oauth_expiry_status"] = oauth_expiry_status
            if self._snapshot.oauth_expiry_detail != oauth_expiry_detail:
                updates["oauth_expiry_detail"] = oauth_expiry_detail
            if kill_switch is not None and (
                self._snapshot.kill_switch_engaged != kill_switch.engaged
                or self._snapshot.kill_switch_reason != kill_switch.reason
            ):
                updates["kill_switch_engaged"] = kill_switch.engaged
                updates["kill_switch_reason"] = kill_switch.reason
            if updates:
                self._snapshot = replace(self._snapshot, **updates)
            return self._snapshot

    def start(self) -> bool:
        with self._condition:
            self._refresh_lifecycle_locked()
            if (
                self._synthetic_pilot_calls
                or self._snapshot.lifecycle
                in {
                    ServiceLifecycle.STARTING,
                    ServiceLifecycle.RUNNING,
                    ServiceLifecycle.STOPPING,
                }
                or self._workers_alive_locked()
            ):
                return False
            if self._operating_mode is OperatingMode.QUALIFIED_SUPERVISED_EXECUTION:
                self._snapshot = replace(
                    self._snapshot,
                    diagnostic="BROKERAGE_EXECUTION_QUALIFICATION_MISSING",
                )
                return False
            if self._operating_mode is OperatingMode.READ_ONLY_SHADOW:
                if not self._shadow_observation_attested:
                    self._snapshot = replace(
                        self._snapshot,
                        diagnostic="READ_ONLY_BROKERAGE_OBSERVATION_NOT_QUALIFIED",
                    )
                    return False
                if not self._shadow_market_inputs_admitted:
                    self._snapshot = replace(
                        self._snapshot,
                        diagnostic="SHADOW_MARKET_INPUTS_NOT_ADMITTED",
                    )
                    return False
                if self._synthetic_pilot_controller is not None:
                    self._snapshot = replace(
                        self._snapshot,
                        diagnostic="SYNTHETIC_PILOT_FORBIDDEN_IN_SHADOW_MODE",
                    )
                    return False
            if (
                self._operating_mode is OperatingMode.SYNTHETIC_SIMULATION
                and self._synthetic_pilot_controller is None
            ):
                self._snapshot = replace(
                    self._snapshot,
                    diagnostic="SYNTHETIC_SIMULATION_COMPOSITION_NOT_SELECTED",
                )
                return False
            if (
                self._cached_kill_switch_state is not None
                and self._cached_kill_switch_state.engaged
            ):
                reason = self._cached_kill_switch_state.reason or "ENGAGED"
                self._snapshot = replace(
                    self._snapshot,
                    kill_switch_engaged=True,
                    kill_switch_reason=self._cached_kill_switch_state.reason,
                    diagnostic=f"KILL_SWITCH_ENGAGED: {reason}",
                )
                return False
            oauth_expiry_status, oauth_expiry_detail = self._oauth_expiry_fields()
            if oauth_expiry_status == "EXPIRED":
                self._snapshot = replace(
                    self._snapshot,
                    oauth_expiry_status=oauth_expiry_status,
                    oauth_expiry_detail=oauth_expiry_detail,
                    diagnostic="OAUTH_TOKEN_EXPIRED",
                )
                return False
            self._generation = 0
            self._synthetic_pilot_epoch += 1
            self._synthetic_pilot_admission.clear()
            self._synthetic_pilot_authorized = False
            self._synthetic_pilot_preview = None
            self._synthetic_pilot_preview_epoch = 0
            self._synthetic_pilot_authorization = None
            self._synthetic_pilot_authorization_epoch = 0
            self._observation_revision = 0
            self._manual_request_seq = 0
            self._manual_observed_seq = 0
            self._manual_research_ready_seq = 0
            self._manual_research_consumed_seq = 0
            self._last_research_monotonic = None
            self._snapshot = replace(
                self._snapshot,
                lifecycle=ServiceLifecycle.STARTING,
                observation=None,
                latest=None,
                monitor_health=WorkerHealth.STARTING,
                research_health=WorkerHealth.STARTING,
                diagnostic=None,
                progress=ResearchProgress(ResearchRunStatus.WAITING),
                freshness=FreshnessDisplay(
                    "UNKNOWN", None, None, self._freshness_limit
                ),
                research=None,
                allocation=(),
                risk=RiskSummary(0, 0, 0),
                performance=None,
                unavailable=(),
                reconciliation=None,
            )
            try:
                self._notify_pipeline_lifecycle("on_start")
                self._notify_synthetic_pilot_lifecycle("on_start")
                if self._operating_mode is OperatingMode.SYNTHETIC_SIMULATION:
                    self._synthetic_pilot_admission.set()
                else:
                    self._synthetic_pilot_admission.clear()
                started, _ = self._desktop_workers.start_workers(
                    (
                        (
                            "portfolio-manager-monitor",
                            self._monitor_loop,
                            (self._stop,),
                        ),
                        (
                            "portfolio-manager-research",
                            self._research_loop,
                            (self._stop,),
                        ),
                    )
                )
            except Exception:
                started = False
            if not started:
                self._stop.set()
                self._snapshot = replace(
                    self._snapshot,
                    lifecycle=ServiceLifecycle.BLOCKED,
                    monitor_health=WorkerHealth.FAILED,
                    research_health=WorkerHealth.FAILED,
                    diagnostic="WORKER_START_FAILED",
                )
                self._condition.notify_all()
                return False
            self._snapshot = replace(self._snapshot, lifecycle=ServiceLifecycle.RUNNING)
            self._publish_synthetic_pilot_snapshot_locked()
            self._condition.notify_all()
            return True

    def stop(self) -> None:
        """Prevent new preview admissions; worker reconciliation remains async."""
        with self._condition:
            # The shared stop event is set under the same short state lock as
            # Start's worker handoff, preventing Stop from racing with reset.
            self._synthetic_pilot_epoch += 1
            self._synthetic_pilot_admission.clear()
            self._synthetic_pilot_authorized = False
            self._synthetic_pilot_preview = None
            self._synthetic_pilot_preview_epoch = 0
            self._synthetic_pilot_authorization = None
            self._synthetic_pilot_authorization_epoch = 0
            try:
                self._notify_pipeline_lifecycle("on_stop")
                self._notify_synthetic_pilot_lifecycle("on_stop")
            finally:
                self._stop.set()
            self._publish_synthetic_pilot_snapshot_locked()
            if self._snapshot.lifecycle not in {
                ServiceLifecycle.BLOCKED,
                ServiceLifecycle.STOPPED,
            }:
                self._snapshot = replace(
                    self._snapshot,
                    lifecycle=ServiceLifecycle.STOPPING,
                    monitor_health=(
                        WorkerHealth.STOPPING
                        if self._snapshot.monitor_health is WorkerHealth.RUNNING
                        else self._snapshot.monitor_health
                    ),
                    research_health=(
                        WorkerHealth.STOPPING
                        if self._snapshot.research_health is WorkerHealth.RUNNING
                        else self._snapshot.research_health
                    ),
                )
            self._condition.notify_all()
            self._refresh_lifecycle_locked()

    def _notify_pipeline_lifecycle(self, method_name: str) -> None:
        callback = getattr(self._pipeline, method_name, None)
        if callable(callback):
            callback()

    def _notify_synthetic_pilot_lifecycle(self, method_name: str) -> None:
        controller = self._synthetic_pilot_controller
        callback = (
            None if controller is None else getattr(controller, method_name, None)
        )
        if callable(callback):
            callback()

    def shutdown_complete(self) -> bool:
        """Poll worker termination without joining on the caller's thread."""
        with self._condition:
            self._refresh_lifecycle_locked()
            return not self._workers_alive_locked() and self._synthetic_pilot_calls == 0

    def _monitor_loop(self, stop: Event) -> None:
        self._set_worker_health("monitor_health", WorkerHealth.RUNNING)
        try:
            first_observation = True
            while not stop.is_set():
                with self._condition:
                    request_seq_at_start = self._manual_request_seq
                    if (
                        not first_observation
                        and request_seq_at_start == self._manual_observed_seq
                    ):
                        deadline = monotonic() + self._interval
                        while (
                            not stop.is_set()
                            and request_seq_at_start == self._manual_request_seq
                        ):
                            remaining = deadline - monotonic()
                            if remaining <= 0:
                                break
                            self._condition.wait(timeout=min(remaining, 0.5))
                        if stop.is_set():
                            break
                first_observation = False
                observation = self._source.observe()
                if not isinstance(observation, PortfolioObservation):
                    raise TypeError("observation source returned an invalid value")
                with self._preview_admission:
                    with self._condition:
                        if stop.is_set():
                            break
                        current = self._snapshot.observation
                        same_snapshot = (
                            current is not None
                            and current.snapshot_id == observation.snapshot_id
                        )
                        same_financial_facts = (
                            current is not None
                            and _stable_observation_record(current)
                            == _stable_observation_record(observation)
                        )
                        manual_refresh_requested = (
                            request_seq_at_start > self._manual_observed_seq
                        )
                        if manual_refresh_requested:
                            self._manual_observed_seq = request_seq_at_start
                            self._manual_research_ready_seq = request_seq_at_start
                        if not same_snapshot:
                            self._observation_revision += 1
                            if not same_financial_facts:
                                self._generation += 1
                            diagnostic = _account_diagnostic(
                                observation, self._binding.fingerprint
                            )
                            self._snapshot = replace(
                                self._snapshot,
                                observation=observation,
                                latest=(
                                    self._snapshot.latest
                                    if same_financial_facts
                                    else None
                                ),
                                allocation=_allocation_display(observation),
                                freshness=_freshness(
                                    observation,
                                    self._clock(),
                                    self._freshness_limit,
                                ),
                                diagnostic=diagnostic,
                                unavailable=(
                                    self._snapshot.unavailable
                                    if same_financial_facts
                                    else (
                                        ()
                                        if diagnostic is None
                                        else (
                                            UnavailabilityDisplay(
                                                "observation",
                                                diagnostic,
                                                (
                                                    "Observation is not eligible "
                                                    "for research"
                                                ),
                                            ),
                                        )
                                    )
                                ),
                            )
                        if manual_refresh_requested:
                            self._snapshot = replace(
                                self._snapshot,
                                progress=ResearchProgress(
                                    ResearchRunStatus.WAITING,
                                    generation=self._generation,
                                    message="Manual refresh queued for research",
                                ),
                            )
                        self._condition.notify_all()
        except Exception:
            self._fail("PORTFOLIO_OBSERVATION_FAILED", "monitor_health")
            return
        finally:
            self._set_worker_health("monitor_health", WorkerHealth.STOPPED)
            with self._condition:
                self._refresh_lifecycle_locked()

    def _research_loop(self, stop: Event) -> None:
        self._set_worker_health("research_health", WorkerHealth.RUNNING)
        try:
            try:
                history = self._load_history()
            except Exception:
                self._fail("DURABLE_HISTORY_FAILED", "research_health")
                return
            with self._condition:
                self._snapshot = replace(self._snapshot, history=history)
                self._condition.notify_all()
            consumed_generation = 0
            retry_after_stale_completion = False
            while not stop.is_set():
                with self._condition:
                    manual_seq: int | None = None
                    while not stop.is_set():
                        periodic_due = (
                            self._research_interval > 0
                            and self._last_research_monotonic is not None
                            and monotonic() - self._last_research_monotonic
                            >= self._research_interval
                        )
                        if (
                            self._manual_research_ready_seq
                            > self._manual_research_consumed_seq
                        ):
                            manual_seq = self._manual_research_ready_seq
                        if retry_after_stale_completion:
                            break
                        if self._generation > consumed_generation:
                            break
                        if manual_seq is not None:
                            break
                        if periodic_due:
                            break
                        timeout = 0.5
                        if (
                            self._research_interval > 0
                            and self._last_research_monotonic is not None
                        ):
                            timeout = min(
                                timeout,
                                max(
                                    0.0,
                                    self._research_interval
                                    - (monotonic() - self._last_research_monotonic),
                                ),
                            )
                        self._condition.wait(timeout=timeout)
                    if stop.is_set():
                        break
                    retry_after_stale_completion = False
                    generation = self._generation
                    observation_revision = self._observation_revision
                    observation = self._snapshot.observation
                if observation is None:
                    continue
                if generation > consumed_generation:
                    consumed_generation = generation
                diagnostic = _account_diagnostic(observation, self._binding.fingerprint)
                if diagnostic is not None:
                    with self._condition:
                        self._snapshot = replace(
                            self._snapshot,
                            diagnostic=diagnostic,
                            progress=ResearchProgress(
                                ResearchRunStatus.UNAVAILABLE,
                                generation=generation,
                                completed=0,
                                message=diagnostic,
                            ),
                            unavailable=(
                                UnavailabilityDisplay(
                                    "observation",
                                    diagnostic,
                                    "Observation is not eligible for research",
                                ),
                            ),
                        )
                        if manual_seq is not None:
                            self._manual_research_consumed_seq = max(
                                self._manual_research_consumed_seq, manual_seq
                            )
                    continue

                if (
                    self._research_interval > 0
                    and self._last_research_monotonic is not None
                ):
                    remaining = self._research_interval - (
                        monotonic() - self._last_research_monotonic
                    )
                    if remaining > 0 and stop.wait(remaining):
                        break

                started_at = normalize_utc(self._clock(), "research_started_at")
                with self._condition:
                    self._snapshot = replace(
                        self._snapshot,
                        progress=ResearchProgress(
                            ResearchRunStatus.RUNNING,
                            generation=generation,
                            completed=0,
                            message="Evaluating admitted research inputs",
                            started_at=started_at,
                        ),
                    )

                try:
                    from trading_bot.portfolio_manager.live_shadow_capture import (
                        align_decision_clock_for_broker_skew,
                    )

                    decision_at = align_decision_clock_for_broker_skew(
                        normalize_utc(self._clock(), "decision_at"),
                        (
                            observation.observed_at,
                            *(
                                pos.price_observed_at
                                for pos in observation.positions
                                if pos.quantity > 0
                            ),
                        ),
                    )
                    evaluation = self._pipeline(observation, decision_at=decision_at)
                except Exception:
                    with self._condition:
                        self._snapshot = replace(
                            self._snapshot,
                            progress=ResearchProgress(
                                ResearchRunStatus.FAILED,
                                generation=generation,
                                message="PORTFOLIO_RESEARCH_FAILED",
                                started_at=started_at,
                                completed_at=normalize_utc(
                                    self._clock(), "research_completed_at"
                                ),
                            ),
                        )
                    self._fail("PORTFOLIO_RESEARCH_FAILED", "research_health")
                    return
                if not isinstance(evaluation, PipelineEvaluation):
                    self._fail("PORTFOLIO_RESEARCH_FAILED", "research_health")
                    return
                if (
                    evaluation.presentation.portfolio_snapshot_id
                    != observation.snapshot_id
                ):
                    self._fail("PORTFOLIO_RESEARCH_FAILED", "research_health")
                    return
                request = evaluation.reconciliation_request
                if request is not None and (
                    request.proposal.account_fingerprint != self._binding.fingerprint
                    or request.proposal.snapshot_id != observation.snapshot_id
                    or request.proposal.snapshot_id
                    != evaluation.presentation.portfolio_snapshot_id
                    or request.proposal.decision_batch_id
                    != evaluation.presentation.decision_batch_id
                    or request.as_of != evaluation.presentation.decision_at
                ):
                    self._fail("PORTFOLIO_RESEARCH_FAILED", "research_health")
                    return
                if stop.is_set():
                    break

                intent_key = _intent_key(
                    self._binding.fingerprint,
                    _stable_observation_record(observation),
                    evaluation.semantic_inputs,
                )
                semantic_digest = _semantic_digest(evaluation.presentation)
                # This is the commit linearization boundary. A monitor update
                # and a preview transaction cannot cross it at the same time.
                with self._preview_admission:
                    with self._condition:
                        current = self._snapshot.observation
                        if (
                            stop.is_set()
                            or generation != self._generation
                            or observation_revision != self._observation_revision
                            or current is None
                            or current.snapshot_id != observation.snapshot_id
                            or _stable_observation_record(current)
                            != _stable_observation_record(observation)
                        ):
                            retry_after_stale_completion = True
                            continue
                    try:
                        current_reconciliation: ReconciliationResult | None = None

                        def restore_retained(stored, events) -> None:
                            nonlocal current_reconciliation
                            payload = json.loads(stored.payload_json)
                            audit = payload.get("audit")
                            brokerage = (
                                audit.get("brokerage")
                                if isinstance(audit, dict)
                                else None
                            )
                            reconciliation = (
                                brokerage.get("reconciliation")
                                if isinstance(brokerage, dict)
                                else None
                            )
                            if (
                                payload.get("account_fingerprint")
                                != self._binding.fingerprint
                                or not isinstance(brokerage, dict)
                                or not isinstance(reconciliation, dict)
                                or not isinstance(brokerage.get("proposal_id"), str)
                            ):
                                raise PortfolioManagerStoreError(
                                    "retained reconciliation binding is malformed"
                                )
                            current_reconciliation = restore_retained_reconciliation(
                                events,
                                self._binding.fingerprint,
                                proposal_id=UUID(brokerage["proposal_id"]),
                                reconciliation=reconciliation,
                            )

                        if request is not None:
                            durable_book = DurableFakeReconciliationBook(self._store)

                            def build_payload(
                                events,
                                append,
                                request=request,
                                evaluation=evaluation,
                                observation=observation,
                                durable_book=durable_book,
                            ):
                                nonlocal current_reconciliation
                                primary_results, replay_results = (
                                    durable_book.apply_many_in_transaction(
                                        request.proposal,
                                        request.facts,
                                        as_of=request.as_of,
                                        maximum_age=request.maximum_age,
                                        recovery=False,
                                        events=events,
                                        append=append,
                                    )
                                )
                                primary_result = primary_results[-1]
                                replay_result = replay_results[-1]
                                current_reconciliation = primary_result
                                audit_payload = deepcopy(evaluation.audit_payload)
                                brokerage = audit_payload.get("brokerage")
                                if not isinstance(brokerage, dict):
                                    raise ValueError(
                                        "reconciliation requires brokerage audit data"
                                    )
                                brokerage["reconciliation"] = {
                                    "durability": "DURABLE_SYNTHETIC",
                                    "status": primary_result.status.value,
                                    "fact_ids": [
                                        str(item) for item in primary_result.fact_ids
                                    ],
                                    "recovery_required": (
                                        primary_result.recovery_required
                                    ),
                                    "reason": primary_result.reason,
                                    "cumulative_filled_quantity": canonical_decimal(
                                        primary_result.cumulative_filled_quantity
                                    ),
                                }
                                brokerage["replay"] = replay_result.status.value
                                return {
                                    "schema": "portfolio-manager-outcome/v1",
                                    "account_fingerprint": self._binding.fingerprint,
                                    "observation": _observation_record(observation),
                                    "audit": audit_payload,
                                    "presentation": _presentation_record(
                                        evaluation.presentation
                                    ),
                                }

                            stored, inserted = (
                                self._store.record_outcome_with_reconciliation(
                                    intent_key=intent_key,
                                    snapshot_id=observation.snapshot_id,
                                    semantic_digest=semantic_digest,
                                    recorded_at=evaluation.presentation.decision_at,
                                    build_payload=build_payload,
                                    restore_retained=restore_retained,
                                )
                            )
                        else:
                            payload = {
                                "schema": "portfolio-manager-outcome/v1",
                                "account_fingerprint": self._binding.fingerprint,
                                "observation": _observation_record(observation),
                                "audit": evaluation.audit_payload,
                                "presentation": _presentation_record(
                                    evaluation.presentation
                                ),
                            }
                            stored, inserted = self._store.record_outcome(
                                intent_key=intent_key,
                                snapshot_id=observation.snapshot_id,
                                semantic_digest=semantic_digest,
                                recorded_at=evaluation.presentation.decision_at,
                                payload=payload,
                                restore_retained=restore_retained,
                            )
                    except PortfolioManagerStoreError:
                        self._fail("DURABLE_HISTORY_FAILED", "research_health")
                        return
                    except Exception:
                        self._fail("DURABLE_HISTORY_FAILED", "research_health")
                        return
                    presentation = (
                        evaluation.presentation
                        if inserted
                        else _presentation_from_stored(stored)
                    )
                    retained_payload = json.loads(stored.payload_json)
                    retained_audit = retained_payload.get("audit")
                    if not isinstance(retained_audit, dict):
                        self._fail("DURABLE_HISTORY_FAILED", "research_health")
                        return
                    evaluation = replace(
                        evaluation,
                        presentation=presentation,
                        audit_payload=retained_audit,
                    )
                    entry = HistoryEntry(
                        stored,
                        presentation,
                        _research_view_from_payload(
                            evaluation.audit_payload, presentation
                        ),
                        _performance_display(evaluation.audit_payload),
                    )
                    with self._condition:
                        existing = next(
                            (
                                item
                                for item in self._snapshot.history
                                if item.stored.intent_key == intent_key
                            ),
                            None,
                        )
                        history = self._snapshot.history
                        if existing is None:
                            history = history + (entry,)
                        if manual_seq is not None:
                            self._manual_research_consumed_seq = max(
                                self._manual_research_consumed_seq, manual_seq
                            )
                        self._snapshot = replace(
                            self._snapshot,
                            latest=presentation,
                            history=history[-_HISTORY_LIMIT:],
                            diagnostic=None,
                            progress=ResearchProgress(
                                ResearchRunStatus.COMPLETE,
                                generation=generation,
                                completed=1,
                                message="Research and preview complete",
                                started_at=started_at,
                                completed_at=normalize_utc(
                                    self._clock(), "research_completed_at"
                                ),
                            ),
                            research=_research_view_from_payload(
                                evaluation.audit_payload,
                                evaluation.presentation,
                            ),
                            allocation=_allocation_display(observation),
                            risk=_risk_summary(evaluation.presentation),
                            performance=_performance_display(evaluation.audit_payload),
                            reconciliation=_reconciliation_display_from_result(
                                current_reconciliation
                            ),
                            unavailable=_unavailable_from_evaluation(
                                evaluation.audit_payload,
                                evaluation.presentation,
                            ),
                        )
                        self._last_research_monotonic = monotonic()
                        self._condition.notify_all()
        except Exception:
            self._fail("PORTFOLIO_RESEARCH_FAILED", "research_health")
            return
        finally:
            self._set_worker_health("research_health", WorkerHealth.STOPPED)
            with self._condition:
                self._refresh_lifecycle_locked()

    def _load_history(self) -> tuple[HistoryEntry, ...]:
        try:
            stored_outcomes = self._store.load_recent(limit=_HISTORY_LIMIT)
        except Exception:
            raise
        entries = []
        for stored in stored_outcomes:
            try:
                presentation = _presentation_from_stored(stored)
                payload = json.loads(stored.payload_json)
                audit = payload.get("audit", {})
                entries.append(
                    HistoryEntry(
                        stored,
                        presentation,
                        _research_view_from_payload(audit, presentation),
                        _performance_display(audit),
                    )
                )
            except Exception:
                raise
        return tuple(entries)

    def _set_worker_health(self, field: str, health: WorkerHealth) -> None:
        with self._condition:
            current = getattr(self._snapshot, field)
            if current is not WorkerHealth.FAILED or health is WorkerHealth.FAILED:
                self._snapshot = replace(self._snapshot, **{field: health})
            self._condition.notify_all()

    def _fail(self, diagnostic: str, field: str) -> None:
        self._stop.set()
        with self._condition:
            self._synthetic_pilot_epoch += 1
            self._synthetic_pilot_admission.clear()
            self._synthetic_pilot_authorized = False
            self._snapshot = replace(
                self._snapshot,
                lifecycle=ServiceLifecycle.BLOCKED,
                diagnostic=diagnostic,
                reconciliation=None,
                progress=ResearchProgress(
                    ResearchRunStatus.FAILED,
                    generation=self._generation,
                    message=diagnostic,
                ),
                **{field: WorkerHealth.FAILED},
            )
            self._publish_synthetic_pilot_snapshot_locked()
            self._condition.notify_all()

    def _workers_alive_locked(self) -> bool:
        return self._desktop_workers.any_active()

    def _refresh_lifecycle_locked(self) -> None:
        if (
            self._snapshot.lifecycle is ServiceLifecycle.STOPPING
            and not self._workers_alive_locked()
        ):
            self._snapshot = replace(self._snapshot, lifecycle=ServiceLifecycle.STOPPED)


def _freshness(
    observation: PortfolioObservation | None,
    now: datetime,
    maximum_age_seconds: float,
) -> FreshnessDisplay:
    if observation is None:
        return FreshnessDisplay("UNKNOWN", None, None, maximum_age_seconds)
    observed_at = normalize_utc(observation.observed_at, "observed_at")
    now_utc = normalize_utc(now, "freshness_now")
    age = max(0.0, (now_utc - observed_at).total_seconds())
    return FreshnessDisplay(
        "FRESH" if age <= maximum_age_seconds else "STALE",
        observed_at,
        age,
        maximum_age_seconds,
    )


def _allocation_display(
    observation: PortfolioObservation | None,
) -> tuple[AllocationDisplay, ...]:
    if observation is None:
        return ()
    equity = observation.broker_reported_equity or observation.locally_computed_equity
    rows: list[AllocationDisplay] = []
    for position in observation.positions:
        market_value = position.market_value
        weight = None
        if market_value is not None and equity is not None and equity > 0:
            # This is descriptive UI arithmetic, not an optimizer input.
            weight = _display_number(_decimal_ratio(market_value, equity))
        rows.append(
            AllocationDisplay(
                str(position.symbol),
                _display_number(position.quantity),
                None if market_value is None else _display_number(market_value),
                weight,
            )
        )
    return tuple(rows)


def _research_view_from_payload(
    payload: dict[str, object], presentation: OutcomePresentation
) -> ResearchView | None:
    raw = payload.get("research")
    if not isinstance(raw, dict):
        return None
    provider_id = raw.get("provider_id", "UNKNOWN_RESEARCH")
    provider_version = raw.get("provider_version", "UNKNOWN")
    if not isinstance(provider_id, str) or not provider_id.strip():
        provider_id = "UNKNOWN_RESEARCH"
    if not isinstance(provider_version, str) or not provider_version.strip():
        provider_version = "UNKNOWN"
    symbols: list[str] = []
    for collection_name in ("quotes", "signals"):
        collection = raw.get(collection_name, ())
        if isinstance(collection, list):
            for item in collection:
                if isinstance(item, dict) and isinstance(item.get("symbol"), str):
                    symbol = item["symbol"]
                    if symbol not in symbols:
                        symbols.append(symbol)
    snapshot = payload.get("research_snapshot")
    snapshot_id = raw.get("snapshot_id")
    if isinstance(snapshot, dict):
        candidate_id = snapshot.get("snapshot_id") or snapshot.get("id")
        if candidate_id is not None:
            snapshot_id = candidate_id
        slots = snapshot.get("slots", ())
        if isinstance(slots, list):
            for slot in slots:
                if not isinstance(slot, dict):
                    continue
                symbol = slot.get("symbol") or slot.get("subject")
                if isinstance(symbol, str) and symbol.strip() and symbol not in symbols:
                    symbols.append(symbol)
    unavailable = _unavailable_records(payload.get("unavailable"))
    return ResearchView(
        provider_id,
        provider_version,
        bool(raw.get("evidence_available", False)),
        tuple(symbols),
        unavailable,
        str(snapshot_id)
        if snapshot_id is not None
        else (
            str(raw.get("input_id"))
            if raw.get("input_id") is not None
            else str(presentation.research_input_id)
        ),
        research_lineage_display(payload),
    )


def _unavailable_records(value: object) -> tuple[UnavailabilityDisplay, ...]:
    if not isinstance(value, list):
        return ()
    records: list[UnavailabilityDisplay] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        symbol = item.get("symbol", "research")
        code = item.get("code", "UNAVAILABLE")
        message = item.get("message", "Research input unavailable")
        if all(
            isinstance(value, str) and value.strip()
            for value in (symbol, code, message)
        ):
            records.append(UnavailabilityDisplay(symbol, code, message))
    return tuple(records)


def _unavailable_from_evaluation(
    payload: dict[str, object], presentation: OutcomePresentation
) -> tuple[UnavailabilityDisplay, ...]:
    records = list(_unavailable_records(payload.get("unavailable")))
    for decision in presentation.decisions:
        if decision.risk_status != "UNAVAILABLE":
            continue
        code = decision.risk_reasons[0] if decision.risk_reasons else "UNAVAILABLE"
        candidate = UnavailabilityDisplay(
            decision.symbol,
            code,
            decision.rationale,
        )
        if candidate not in records:
            records.append(candidate)
    return tuple(records)


def _risk_summary(presentation: OutcomePresentation) -> RiskSummary:
    approved = sum(
        item.risk_status == "PREVIEW_ONLY" for item in presentation.decisions
    )
    blocked = sum(item.risk_status == "BLOCKED" for item in presentation.decisions)
    unavailable = sum(
        item.risk_status == "UNAVAILABLE" for item in presentation.decisions
    )
    reasons: list[str] = []
    for item in presentation.decisions:
        for reason in item.risk_reasons:
            if reason not in reasons:
                reasons.append(reason)
    for item in presentation.preview_legs:
        for reason in item.reasons:
            if reason not in reasons:
                reasons.append(reason)
    return RiskSummary(approved, blocked, unavailable, tuple(reasons))


def _reconciliation_display_from_result(
    result: ReconciliationResult | None,
) -> ReconciliationDisplay | None:
    if result is None:
        return None
    return ReconciliationDisplay(
        result.status.value,
        canonical_decimal(result.cumulative_filled_quantity),
        len(result.fact_ids),
        result.recovery_required,
        result.reason,
    )


def _performance_display(payload: dict[str, object]) -> PerformanceDisplay | None:
    raw = payload.get("performance")
    if not isinstance(raw, dict):
        return None
    benchmark = raw.get("benchmark")
    portfolio_return = raw.get("portfolio_return")
    benchmark_return = raw.get("benchmark_return")
    if not all(
        isinstance(value, str) and value.strip()
        for value in (benchmark, portfolio_return, benchmark_return)
    ):
        return None
    excess = raw.get("excess_return")
    period = raw.get("period")
    return PerformanceDisplay(
        benchmark,
        portfolio_return,
        benchmark_return,
        excess if isinstance(excess, str) else None,
        period if isinstance(period, str) else None,
    )


def _display_number(value: object) -> str:
    if value is None:
        return "Unknown"
    if hasattr(value, "is_finite") and not value.is_finite():
        return "Unknown"
    rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered or "0"


def _decimal_ratio(numerator: Decimal, denominator: Decimal) -> Decimal:
    """Compute a display ratio with an explicit, stable arithmetic context."""
    context = Context(prec=28, rounding=ROUND_HALF_EVEN)
    return context.divide(numerator, denominator)


def _account_diagnostic(
    observation: PortfolioObservation, expected_fingerprint: str
) -> str | None:
    if observation.account_fingerprint != expected_fingerprint:
        return "ACCOUNT_BINDING_MISMATCH"
    observed_fingerprint = observation.observed_account_fingerprint
    if (
        observed_fingerprint is not None
        and observed_fingerprint != expected_fingerprint
    ):
        return "ACCOUNT_BINDING_MISMATCH"
    return None


def _intent_key(
    account_fingerprint: str,
    stable_observation: dict[str, object],
    semantic_inputs: dict[str, object],
) -> str:
    return _sha256_json(
        {
            "schema": "portfolio-manager-preview-intent/v1",
            "account_fingerprint": account_fingerprint,
            "observation": stable_observation,
            "semantic_inputs": semantic_inputs,
        }
    )


def _semantic_digest(presentation: OutcomePresentation) -> str:
    return _sha256_json(
        {
            "strategy_id": presentation.strategy_id,
            "strategy_version": presentation.strategy_version,
            "decisions": [
                {
                    "symbol": item.symbol,
                    "action": item.action,
                    "target_quantity": item.target_quantity,
                    "rationale": item.rationale,
                    "evidence_available": item.evidence_available,
                    "provider_diagnostics": list(item.provider_diagnostics),
                    "risk_status": item.risk_status,
                    "risk_reasons": list(item.risk_reasons),
                }
                for item in presentation.decisions
            ],
            "preview_legs": [
                {
                    "symbol": item.symbol,
                    "side": item.side,
                    "quantity": item.quantity,
                    "reference_price": item.reference_price,
                    "status": item.status,
                    "reasons": list(item.reasons),
                }
                for item in presentation.preview_legs
            ],
            "diagnostics": list(presentation.diagnostics),
            **(
                {
                    "arch149_preview": _arch149_preview_record(
                        presentation.arch149_preview
                    )
                }
                if presentation.arch149_preview is not None
                else {}
            ),
        }
    )


def _stable_observation_record(observation: PortfolioObservation) -> dict[str, object]:
    record = _observation_record(observation)
    record.pop("snapshot_id", None)
    record.pop("observed_at", None)
    for position in record["positions"]:
        position.pop("price_observed_at", None)
    for order in record["orders"]:
        order.pop("created_at", None)
    return record


def _observation_record(observation: PortfolioObservation) -> dict[str, object]:
    coverage = observation.coverage
    return {
        "snapshot_id": str(observation.snapshot_id),
        "observed_at": observation.observed_at.isoformat(),
        "account_fingerprint": observation.account_fingerprint,
        "observed_account_fingerprint": observation.observed_account_fingerprint,
        "broker_reported_equity": _decimal_text(observation.broker_reported_equity),
        "broker_reported_position_value": _decimal_text(
            observation.broker_reported_position_value
        ),
        "local_equity": _decimal_text(observation.locally_computed_equity),
        "cash": _decimal_text(observation.cash),
        "buying_power": _decimal_text(observation.buying_power),
        "unleveraged_buying_power": _decimal_text(observation.unleveraged_buying_power),
        "coverage": {
            "account_bound": coverage.account_bound,
            "portfolio_complete": coverage.portfolio_complete,
            "positions_complete": coverage.positions_complete,
            "quotes_complete": coverage.quotes_complete,
            "pagination_complete": coverage.pagination_complete,
            "order_scope": coverage.order_scope.value,
        },
        "provenance": observation.provenance.value,
        "conditions": [condition.value for condition in observation.conditions],
        "positions": [
            {
                "symbol": str(position.symbol),
                "quantity": canonical_decimal(position.quantity),
                "available_to_sell": canonical_decimal(position.available_to_sell),
                "average_cost": _decimal_text(position.average_cost),
                "current_price": _decimal_text(position.current_price),
                "price_observed_at": (
                    None
                    if position.price_observed_at is None
                    else position.price_observed_at.isoformat()
                ),
                "market_value": _decimal_text(position.market_value),
                "unrealized_pnl": _decimal_text(position.unrealized_pnl),
                "supported": position.supported,
                "position_type": position.position_type.value,
            }
            for position in observation.positions
        ],
        "orders": [
            {
                "order_fingerprint": hashlib.sha256(
                    order.order_id.encode("utf-8")
                ).hexdigest(),
                "symbol": str(order.symbol),
                "side": order.side.casefold(),
                "state": order.state.casefold(),
                "quantity": _decimal_text(order.quantity),
                "filled_quantity": canonical_decimal(order.filled_quantity),
                "created_at": order.created_at.isoformat(),
                "ownership": order.ownership.value,
            }
            for order in observation.orders
        ],
    }


def _arch149_preview_record(
    preview: Arch149PreviewDisplay | None,
) -> dict[str, object] | None:
    if preview is None:
        return None
    return {
        "strategy_id": preview.strategy_id,
        "classification": preview.classification,
        "evidence_status": preview.evidence_status,
        "authority_status": preview.authority_status,
        "source_replay_id": preview.source_replay_id,
        "historical_evidence_summary": preview.historical_evidence_summary,
        "input_source": preview.input_source,
        "input_status": preview.input_status,
        "input_as_of": preview.input_as_of,
        "signal_date": preview.signal_date,
        "next_session": preview.next_session,
        "selected_target": preview.selected_target,
        "ranked_scores": [list(item) for item in preview.ranked_scores],
        "account_value": preview.account_value,
        "current_allocation": preview.current_allocation,
        "target_allocation": preview.target_allocation,
        "status": preview.status,
        "reasons": list(preview.reasons),
        "data_checks": list(preview.data_checks),
        "risk_status": preview.risk_status,
        "risk_reasons": list(preview.risk_reasons),
        "legs": [
            {
                "symbol": item.symbol,
                "side": item.side,
                "quantity": item.quantity,
                "reference_price": item.reference_price,
                "estimated_fill_price": item.estimated_fill_price,
                "estimated_commission": item.estimated_commission,
                "cost_case": item.cost_case,
                "status": item.status,
                "rationale": item.rationale,
            }
            for item in preview.legs
        ],
    }


def _arch149_preview_from_record(value: object) -> Arch149PreviewDisplay | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("stored A149 preview is malformed")
    return Arch149PreviewDisplay(
        strategy_id=value["strategy_id"],
        classification=value["classification"],
        evidence_status=value["evidence_status"],
        authority_status=value["authority_status"],
        source_replay_id=value["source_replay_id"],
        historical_evidence_summary=value["historical_evidence_summary"],
        input_source=value["input_source"],
        input_status=value["input_status"],
        input_as_of=value["input_as_of"],
        signal_date=value["signal_date"],
        next_session=value["next_session"],
        selected_target=value["selected_target"],
        ranked_scores=tuple(tuple(item) for item in value["ranked_scores"]),
        account_value=value["account_value"],
        current_allocation=value["current_allocation"],
        target_allocation=value["target_allocation"],
        status=value["status"],
        reasons=tuple(value["reasons"]),
        data_checks=tuple(value["data_checks"]),
        risk_status=value["risk_status"],
        risk_reasons=tuple(value["risk_reasons"]),
        legs=tuple(
            Arch149DiagnosticLegDisplay(
                symbol=item["symbol"],
                side=item["side"],
                quantity=item["quantity"],
                reference_price=item["reference_price"],
                estimated_fill_price=item["estimated_fill_price"],
                estimated_commission=item["estimated_commission"],
                cost_case=item["cost_case"],
                status=item["status"],
                rationale=item["rationale"],
            )
            for item in value["legs"]
        ),
    )


def _presentation_record(presentation: OutcomePresentation) -> dict[str, object]:
    return {
        "portfolio_snapshot_id": str(presentation.portfolio_snapshot_id),
        "research_input_id": str(presentation.research_input_id),
        "decision_batch_id": str(presentation.decision_batch_id),
        "strategy_id": presentation.strategy_id,
        "strategy_version": presentation.strategy_version,
        "decision_at": presentation.decision_at.isoformat(),
        "decisions": [
            {
                "symbol": item.symbol,
                "action": item.action,
                "target_quantity": item.target_quantity,
                "rationale": item.rationale,
                "evidence_available": item.evidence_available,
                "provider_diagnostics": list(item.provider_diagnostics),
                "risk_status": item.risk_status,
                "risk_reasons": list(item.risk_reasons),
                "recommendation_id": item.recommendation_id,
            }
            for item in presentation.decisions
        ],
        "preview_legs": [
            {
                "symbol": item.symbol,
                "side": item.side,
                "quantity": item.quantity,
                "reference_price": item.reference_price,
                "status": item.status,
                "reasons": list(item.reasons),
            }
            for item in presentation.preview_legs
        ],
        "diagnostics": list(presentation.diagnostics),
        **(
            {"arch149_preview": _arch149_preview_record(presentation.arch149_preview)}
            if presentation.arch149_preview is not None
            else {}
        ),
    }


def _presentation_from_stored(stored: StoredOutcome) -> OutcomePresentation:
    try:
        payload = json.loads(stored.payload_json)
        value = payload["presentation"]
        return OutcomePresentation(
            portfolio_snapshot_id=UUID(value["portfolio_snapshot_id"]),
            research_input_id=UUID(value["research_input_id"]),
            decision_batch_id=UUID(value["decision_batch_id"]),
            strategy_id=value["strategy_id"],
            strategy_version=value["strategy_version"],
            decision_at=datetime.fromisoformat(value["decision_at"]),
            decisions=tuple(
                DecisionDisplay(
                    symbol=item["symbol"],
                    action=item["action"],
                    target_quantity=item["target_quantity"],
                    rationale=item["rationale"],
                    evidence_available=item["evidence_available"],
                    provider_diagnostics=tuple(item["provider_diagnostics"]),
                    risk_status=item["risk_status"],
                    risk_reasons=tuple(item["risk_reasons"]),
                    recommendation_id=item["recommendation_id"],
                )
                for item in value["decisions"]
            ),
            preview_legs=tuple(
                PreviewLegDisplay(
                    symbol=item["symbol"],
                    side=item["side"],
                    quantity=item["quantity"],
                    reference_price=item["reference_price"],
                    status=item["status"],
                    reasons=tuple(item["reasons"]),
                )
                for item in value["preview_legs"]
            ),
            diagnostics=tuple(value["diagnostics"]),
            arch149_preview=_arch149_preview_from_record(value.get("arch149_preview")),
        )
    except Exception:
        raise ValueError("stored presentation is malformed") from None


def _decimal_text(value) -> str | None:
    return None if value is None else canonical_decimal(value)


def _sha256_json(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


def _json_copy(value: dict[str, object]) -> dict[str, object]:
    try:
        encoded = json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
        decoded = json.loads(encoded)
    except (TypeError, ValueError):
        raise ValueError("pipeline audit facts must be JSON-safe") from None
    if not isinstance(decoded, dict):
        raise ValueError("pipeline audit facts must be a JSON object")
    return deepcopy(decoded)


def _reject_sensitive_keys(value: object) -> None:
    if isinstance(value, dict):
        for key, nested in value.items():
            lowered = str(key).casefold()
            if any(part in lowered for part in _SENSITIVE_KEY_PARTS):
                raise ValueError("pipeline audit payload contains a prohibited field")
            _reject_sensitive_keys(nested)
    elif isinstance(value, list):
        for nested in value:
            _reject_sensitive_keys(nested)
