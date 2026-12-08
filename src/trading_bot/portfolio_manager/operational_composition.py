"""Fail-closed operating modes presented by the Portfolio Manager desktop."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from trading_bot.portfolio_manager.brokerage_readiness import (
    brokerage_qualification_path,
)


class OperatingMode(StrEnum):
    """Explicit desktop composition; selecting a mode grants no authority."""

    RESEARCH = "research"
    SYNTHETIC_SIMULATION = "simulation"
    READ_ONLY_SHADOW = "shadow"
    QUALIFIED_SUPERVISED_EXECUTION = "supervised"


class CompositionStatus(StrEnum):
    AVAILABLE = "AVAILABLE"
    ACTIVE = "ACTIVE"
    GATED = "GATED"


@dataclass(frozen=True, slots=True)
class OperatingCompositionEntry:
    """One mode's current evidence and effect ceiling for the desktop."""

    mode: OperatingMode
    label: str
    status: CompositionStatus
    selected: bool
    summary: str
    reasons: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.mode, OperatingMode):
            raise TypeError("mode must be OperatingMode")
        if not isinstance(self.status, CompositionStatus):
            raise TypeError("status must be CompositionStatus")
        for name in ("label", "summary"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be nonblank")
        if not isinstance(self.selected, bool):
            raise TypeError("selected must be bool")
        reasons = tuple(self.reasons)
        if any(not isinstance(item, str) or not item.strip() for item in reasons):
            raise TypeError("reasons must contain nonblank strings")
        object.__setattr__(self, "reasons", reasons)


@dataclass(frozen=True, slots=True)
class ExecutionAuthorizationDisplay:
    """Current exact-preview authorization; never a brokerage authority claim."""

    status: str = "DISARMED"
    authorized: bool = False
    reason: str = "No qualified brokerage execution path is enabled."

    def __post_init__(self) -> None:
        if not isinstance(self.status, str) or not self.status.strip():
            raise ValueError("status must be nonblank")
        if not isinstance(self.authorized, bool):
            raise TypeError("authorized must be bool")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError("reason must be nonblank")


@dataclass(frozen=True, slots=True)
class ResearchLineageDisplay:
    """Typed, sanitized research origin facts suitable for the Qt layer."""

    status: str
    evidence_status: str
    source_kind: str
    strategy_id: str
    source_replay_id: str
    target_symbol: str
    signal_date: str
    effective_session: str
    market_input_binding_id: str
    market_input_session: str
    sizing_policy: str
    order_authority: bool
    production_status: str
    ranked_scores: tuple[tuple[str, str], ...] = ()
    target_sequence_identity: str | None = None
    target_identity: str | None = None
    confirmation_report_id: str | None = None
    confirmation_classification: str | None = None
    evaluation_id: str | None = None
    research_snapshot_id: str | None = None
    decision_batch_id: str | None = None
    decision_composition_id: str | None = None

    def __post_init__(self) -> None:
        for name in (
            "status",
            "evidence_status",
            "source_kind",
            "strategy_id",
            "source_replay_id",
            "target_symbol",
            "signal_date",
            "effective_session",
            "market_input_binding_id",
            "market_input_session",
            "sizing_policy",
            "production_status",
        ):
            if not isinstance(getattr(self, name), str):
                raise TypeError(f"{name} must be a string")
        if not isinstance(self.order_authority, bool):
            raise TypeError("order_authority must be bool")
        ranked = tuple(tuple(item) for item in self.ranked_scores)
        if any(
            len(item) != 2 or any(not isinstance(part, str) for part in item)
            for item in ranked
        ):
            raise TypeError("ranked_scores must contain symbol/score strings")
        object.__setattr__(self, "ranked_scores", ranked)


def research_lineage_display(value: object) -> ResearchLineageDisplay | None:
    """Project B's typed lineage or serialized record without inventing data."""

    raw = value
    if isinstance(value, Mapping) and "research_lineage" in value:
        raw = value["research_lineage"]
    elif hasattr(value, "audit_payload"):
        payload = value.audit_payload
        raw = payload.get("research_lineage") if isinstance(payload, Mapping) else None
    if raw is None:
        return None

    def field(name: str) -> object | None:
        if isinstance(raw, Mapping):
            return raw.get(name)
        return getattr(raw, name, None)

    status = field("status")
    order_authority = field("order_authority")
    production_status = field("production_status")
    if status is None or order_authority is None or production_status is None:
        return None

    def first(*names: str, default: str = "Not supplied") -> str:
        for name in names:
            candidate = field(name)
            if candidate is not None:
                return str(candidate)
        return default

    evidence = field("evidence_status")
    if evidence is None:
        evidence = (
            f"source batch {first('source_batch_status')} · "
            f"snapshot admission {first('snapshot_admission_status')}"
        )
    ranked = field("ranked_scores") or ()
    ranked_scores: list[tuple[str, str]] = []
    for item in ranked:
        if isinstance(item, Mapping):
            symbol, score = item.get("symbol"), item.get("score")
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            symbol, score = item
        else:
            continue
        if symbol is not None and score is not None:
            ranked_scores.append((str(symbol), str(score)))
    return ResearchLineageDisplay(
        status=str(status),
        evidence_status=str(evidence),
        source_kind=first("source_kind", default="Synthetic operational fixture"),
        strategy_id=first("strategy_id"),
        source_replay_id=first("source_replay_id"),
        target_symbol=first("target_symbol"),
        signal_date=first("signal_date"),
        effective_session=first("effective_session", "session_date"),
        market_input_binding_id=first("market_input_binding_id", "market_binding_id"),
        market_input_session=first("market_input_session", "session_date"),
        sizing_policy=first("sizing_policy"),
        order_authority=order_authority is True,
        production_status=str(production_status),
        ranked_scores=tuple(ranked_scores),
        target_sequence_identity=_optional_string(field("target_sequence_identity")),
        target_identity=_optional_string(
            field("target_identity") or field("target_id")
        ),
        confirmation_report_id=_optional_string(
            field("confirmation_report_id") or field("confirmation_run_id")
        ),
        confirmation_classification=_optional_string(
            field("confirmation_classification")
        ),
        evaluation_id=_optional_string(field("evaluation_id")),
        research_snapshot_id=_optional_string(field("research_snapshot_id")),
        decision_batch_id=_optional_string(
            field("decision_batch_id") or field("ai_decision_batch_id")
        ),
        decision_composition_id=_optional_string(
            field("decision_composition_id") or field("composition_id")
        ),
    )


def _optional_string(value: object | None) -> str | None:
    return None if value is None else str(value)


def operating_composition(
    selected: OperatingMode,
    *,
    synthetic_pilot_available: bool,
    synthetic_pilot_authorized: bool = False,
    shadow_observation_attested: bool = False,
    shadow_market_inputs_admitted: bool = False,
) -> tuple[OperatingCompositionEntry, ...]:
    """Describe supported modes without inferring qualification from source."""

    if not isinstance(selected, OperatingMode):
        raise TypeError("selected must be OperatingMode")
    if not isinstance(synthetic_pilot_available, bool):
        raise TypeError("synthetic_pilot_available must be bool")
    if not isinstance(synthetic_pilot_authorized, bool):
        raise TypeError("synthetic_pilot_authorized must be bool")
    if not isinstance(shadow_observation_attested, bool):
        raise TypeError("shadow_observation_attested must be bool")
    if not isinstance(shadow_market_inputs_admitted, bool):
        raise TypeError("shadow_market_inputs_admitted must be bool")

    simulation_status = (
        CompositionStatus.ACTIVE
        if selected is OperatingMode.SYNTHETIC_SIMULATION and synthetic_pilot_available
        else CompositionStatus.AVAILABLE
        if synthetic_pilot_available
        else CompositionStatus.GATED
    )
    simulation_reasons = (
        ()
        if synthetic_pilot_available
        else ("SYNTHETIC_SIMULATION_COMPOSITION_NOT_SELECTED",)
    )
    research_status = (
        CompositionStatus.ACTIVE
        if selected is OperatingMode.RESEARCH
        else CompositionStatus.AVAILABLE
    )
    stages = brokerage_qualification_path()
    if shadow_observation_attested and shadow_market_inputs_admitted:
        shadow_status = (
            CompositionStatus.ACTIVE
            if selected is OperatingMode.READ_ONLY_SHADOW
            else CompositionStatus.AVAILABLE
        )
        shadow_summary = (
            "Attested read-only shadow preview with admitted dual-basis market "
            "inputs; disarmed."
        )
        shadow_reasons: tuple[str, ...] = ()
    elif shadow_observation_attested or shadow_market_inputs_admitted:
        shadow_status = CompositionStatus.GATED
        shadow_summary = (
            "Read-only shadow preview requires attested account observation and "
            "admitted dual-basis market inputs."
        )
        missing_shadow_gates: list[str] = []
        if not shadow_observation_attested:
            missing_shadow_gates.append("SHADOW_ACCOUNT_OBSERVATION_NOT_ATTESTED")
        if not shadow_market_inputs_admitted:
            missing_shadow_gates.append("SHADOW_MARKET_INPUTS_NOT_ADMITTED")
        shadow_reasons = tuple(missing_shadow_gates)
    else:
        shadow_status = CompositionStatus.GATED
        shadow_summary = "No real-account observation source is connected."
        shadow_reasons = tuple(step.blocker for step in stages[:-1])
    supervised_reasons = (
        *(step.blocker for step in stages),
        "OPERATOR_AUTHORITY_NOT_QUALIFIED",
        "LIVE_OR_PAPER_ORDER_DISPATCH_DISABLED",
    )
    return (
        OperatingCompositionEntry(
            OperatingMode.RESEARCH,
            "Research",
            research_status,
            selected is OperatingMode.RESEARCH,
            "Research and decision previews only; synthetic fixture provenance is "
            "shown.",
        ),
        OperatingCompositionEntry(
            OperatingMode.SYNTHETIC_SIMULATION,
            "Synthetic simulation",
            simulation_status,
            selected is OperatingMode.SYNTHETIC_SIMULATION,
            "Optional fake-only lifecycle with a separate durable state namespace.",
            simulation_reasons,
        ),
        OperatingCompositionEntry(
            OperatingMode.READ_ONLY_SHADOW,
            "Read-only / shadow",
            shadow_status,
            selected is OperatingMode.READ_ONLY_SHADOW,
            shadow_summary,
            shadow_reasons,
        ),
        OperatingCompositionEntry(
            OperatingMode.QUALIFIED_SUPERVISED_EXECUTION,
            "Qualified supervised execution",
            CompositionStatus.GATED,
            selected is OperatingMode.QUALIFIED_SUPERVISED_EXECUTION,
            "Disarmed until brokerage, reconciliation, and operator gates are "
            "accepted.",
            supervised_reasons,
        ),
    )


def execution_authorization_display(
    *,
    mode: OperatingMode,
    synthetic_pilot_available: bool,
    synthetic_pilot_authorized: bool,
    synthetic_pilot_expired: bool = False,
    shadow_ready: bool = False,
) -> ExecutionAuthorizationDisplay:
    """Return a status that cannot imply real order authority."""

    if not isinstance(shadow_ready, bool):
        raise TypeError("shadow_ready must be bool")
    if mode is OperatingMode.READ_ONLY_SHADOW and shadow_ready:
        return ExecutionAuthorizationDisplay(
            status="READ-ONLY SHADOW — DISARMED",
            authorized=False,
            reason=(
                "Read-only shadow preview is active; live and paper order "
                "dispatch remain permanently disabled."
            ),
        )
    if (
        mode is OperatingMode.SYNTHETIC_SIMULATION
        and synthetic_pilot_available
        and synthetic_pilot_authorized
    ):
        return ExecutionAuthorizationDisplay(
            status="ONE SYNTHETIC PREVIEW AUTHORIZED",
            authorized=True,
            reason="Authorization is exact-preview-bound and fake-only.",
        )
    if (
        mode is OperatingMode.SYNTHETIC_SIMULATION
        and synthetic_pilot_available
        and synthetic_pilot_expired
    ):
        return ExecutionAuthorizationDisplay(
            status="AUTHORIZATION EXPIRED — DISARMED",
            authorized=False,
            reason=(
                "Synthetic preview or approval expired; build a fresh preview and "
                "explicitly authorize again."
            ),
        )
    if mode is OperatingMode.SYNTHETIC_SIMULATION and synthetic_pilot_available:
        return ExecutionAuthorizationDisplay(
            status="SIMULATION READY — DISARMED",
            authorized=False,
            reason="A preview must be reviewed and explicitly authorized first.",
        )
    return ExecutionAuthorizationDisplay()


__all__ = [
    "CompositionStatus",
    "ExecutionAuthorizationDisplay",
    "OperatingCompositionEntry",
    "OperatingMode",
    "ResearchLineageDisplay",
    "execution_authorization_display",
    "operating_composition",
    "research_lineage_display",
]
