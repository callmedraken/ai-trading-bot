"""Advisory-only, deterministic strategy pivot evaluation for Portfolio Manager.

Safety contract (AGENTS.md / Architecture 147):
- Strictly ADVISORY. Never switches the running strategy, never hot-reloads,
  never affects orders, risk limits, or execution authority.
- No inferred winners without an explicit, versioned policy: ``PivotPolicy``
  is the explicit policy.
- Pure, deterministic, Decimal-only, no clocks.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation, localcontext
from pathlib import Path
from uuid import UUID, uuid5

PIVOT_POLICY_VERSION = "pm-strategy-pivot-policy/v1"
PIVOT_EVIDENCE_SCHEMA = "pm-strategy-pivot-evidence/v1"
PIVOT_ASSESSMENT_SCHEMA = "pm-strategy-pivot-assessment/v1"

_PIVOT_NAMESPACE = UUID("8b2d5a4e-6c7f-4b1a-9e3d-2a1c0f8e7d6b")

_EVIDENCE_KEYS = frozenset(
    {
        "strategy_id",
        "evaluation_window",
        "cagr",
        "sharpe",
        "max_drawdown",
        "positive_month_fraction",
        "observations",
        "after_tax",
    }
)
_ROOT_KEYS = frozenset({"schema", "active", "candidates"})


def _canonical_decimal_str(value: Decimal) -> str:
    """Return a normalized fixed-point Decimal string with no scientific notation."""
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("value must be a finite Decimal")
    with localcontext() as ctx:
        ctx.prec = 28
        normalized = value.normalize()
        if normalized == Decimal("0"):
            return "0"
        return format(normalized, "f")


def format_fixed_decimal(
    value: Decimal, places: int = 2, *, signed: bool = False
) -> str:
    """Format a finite Decimal as fixed-point text (never scientific notation)."""
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("value must be a finite Decimal")
    if type(places) is not int or places < 0:
        raise ValueError("places must be a nonnegative integer")
    quant = Decimal(1) if places == 0 else Decimal(10) ** (-places)
    with localcontext() as ctx:
        ctx.prec = 28
        ctx.rounding = ROUND_HALF_EVEN
        quantized = value.quantize(quant)
        if quantized == Decimal("0"):
            quantized = Decimal("0").quantize(quant)
        body = format(quantized, "f")
    if signed and quantized > Decimal("0"):
        return f"+{body}"
    return body


def _require_nonblank_str(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a nonblank string")
    return value


def _require_finite_decimal(value: object, name: str) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"{name} must be a finite Decimal")
    return value


@dataclass(frozen=True, slots=True)
class StrategyEvidence:
    """Immutable, validated out-of-sample performance summary for one strategy."""

    strategy_id: str
    evaluation_window: str
    cagr: Decimal
    sharpe: Decimal
    max_drawdown: Decimal
    positive_month_fraction: Decimal
    observations: int
    after_tax: bool

    def __post_init__(self) -> None:
        _require_nonblank_str(self.strategy_id, "strategy_id")
        _require_nonblank_str(self.evaluation_window, "evaluation_window")
        _require_finite_decimal(self.cagr, "cagr")
        _require_finite_decimal(self.sharpe, "sharpe")
        max_dd = _require_finite_decimal(self.max_drawdown, "max_drawdown")
        if max_dd > Decimal("0") or max_dd < Decimal("-1"):
            raise ValueError("max_drawdown must be in [-1, 0]")
        pos_frac = _require_finite_decimal(
            self.positive_month_fraction, "positive_month_fraction"
        )
        if pos_frac < Decimal("0") or pos_frac > Decimal("1"):
            raise ValueError("positive_month_fraction must be in [0, 1]")
        if type(self.observations) is not int or self.observations <= 0:
            raise ValueError("observations must be a positive integer")
        if type(self.after_tax) is not bool:
            raise TypeError("after_tax must be a bool")


@dataclass(frozen=True, slots=True)
class PivotPolicy:
    """Explicit, versioned advisory policy for strategy pivot review."""

    policy_version: str = PIVOT_POLICY_VERSION
    min_sharpe_improvement: Decimal = Decimal("0.10")
    max_drawdown_tolerance: Decimal = Decimal("0.02")
    min_cagr_improvement: Decimal = Decimal("0")
    min_observations: int = 60
    require_same_window: bool = True
    require_same_tax_basis: bool = True

    def __post_init__(self) -> None:
        _require_nonblank_str(self.policy_version, "policy_version")
        min_sharpe = _require_finite_decimal(
            self.min_sharpe_improvement, "min_sharpe_improvement"
        )
        if min_sharpe < Decimal("0"):
            raise ValueError("min_sharpe_improvement must be nonnegative")
        max_dd_tol = _require_finite_decimal(
            self.max_drawdown_tolerance, "max_drawdown_tolerance"
        )
        if max_dd_tol < Decimal("0"):
            raise ValueError("max_drawdown_tolerance must be nonnegative")
        min_cagr = _require_finite_decimal(
            self.min_cagr_improvement, "min_cagr_improvement"
        )
        if min_cagr < Decimal("0"):
            raise ValueError("min_cagr_improvement must be nonnegative")
        if type(self.min_observations) is not int or self.min_observations <= 0:
            raise ValueError("min_observations must be a positive integer")
        if type(self.require_same_window) is not bool:
            raise TypeError("require_same_window must be a bool")
        if type(self.require_same_tax_basis) is not bool:
            raise TypeError("require_same_tax_basis must be a bool")


@dataclass(frozen=True, slots=True)
class CandidatePivotEvaluation:
    """Per-candidate criterion pass/fail breakdown against the active strategy."""

    candidate: StrategyEvidence
    qualifies: bool
    sharpe_delta: Decimal
    cagr_delta: Decimal
    max_drawdown_delta: Decimal
    passed_criteria: tuple[str, ...]
    failed_reasons: tuple[str, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.candidate, StrategyEvidence):
            raise TypeError("candidate must be StrategyEvidence")
        if type(self.qualifies) is not bool:
            raise TypeError("qualifies must be a bool")
        _require_finite_decimal(self.sharpe_delta, "sharpe_delta")
        _require_finite_decimal(self.cagr_delta, "cagr_delta")
        _require_finite_decimal(self.max_drawdown_delta, "max_drawdown_delta")
        object.__setattr__(self, "passed_criteria", tuple(self.passed_criteria))
        object.__setattr__(self, "failed_reasons", tuple(self.failed_reasons))


@dataclass(frozen=True, slots=True)
class PivotAssessment:
    """Deterministic, advisory-only result of evaluating candidate strategies."""

    assessment_id: UUID
    policy: PivotPolicy
    active: StrategyEvidence
    evaluations: tuple[CandidatePivotEvaluation, ...]
    pivot_advisory: bool
    recommended_candidate: StrategyEvidence | None
    recommended_evaluation: CandidatePivotEvaluation | None
    headline: str
    advisory_only: bool = True
    auto_switch: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.assessment_id, UUID):
            raise TypeError("assessment_id must be a UUID")
        if not isinstance(self.policy, PivotPolicy):
            raise TypeError("policy must be PivotPolicy")
        if not isinstance(self.active, StrategyEvidence):
            raise TypeError("active must be StrategyEvidence")
        evaluations = tuple(self.evaluations)
        if any(not isinstance(ev, CandidatePivotEvaluation) for ev in evaluations):
            raise TypeError("evaluations must contain CandidatePivotEvaluation values")
        object.__setattr__(self, "evaluations", evaluations)
        if type(self.pivot_advisory) is not bool:
            raise TypeError("pivot_advisory must be a bool")
        if self.recommended_candidate is not None and not isinstance(
            self.recommended_candidate, StrategyEvidence
        ):
            raise TypeError("recommended_candidate must be StrategyEvidence or None")
        if self.recommended_evaluation is not None and not isinstance(
            self.recommended_evaluation, CandidatePivotEvaluation
        ):
            raise TypeError(
                "recommended_evaluation must be CandidatePivotEvaluation or None"
            )
        _require_nonblank_str(self.headline, "headline")
        if self.advisory_only is not True:
            raise ValueError("advisory_only must always be True")
        if self.auto_switch is not False:
            raise ValueError("auto_switch must always be False")


def _evidence_canonical_dict(evidence: StrategyEvidence) -> dict[str, object]:
    return {
        "strategy_id": evidence.strategy_id,
        "evaluation_window": evidence.evaluation_window,
        "cagr": _canonical_decimal_str(evidence.cagr),
        "sharpe": _canonical_decimal_str(evidence.sharpe),
        "max_drawdown": _canonical_decimal_str(evidence.max_drawdown),
        "positive_month_fraction": _canonical_decimal_str(
            evidence.positive_month_fraction
        ),
        "observations": evidence.observations,
        "after_tax": evidence.after_tax,
    }


def _policy_canonical_dict(policy: PivotPolicy) -> dict[str, object]:
    return {
        "policy_version": policy.policy_version,
        "min_sharpe_improvement": _canonical_decimal_str(policy.min_sharpe_improvement),
        "max_drawdown_tolerance": _canonical_decimal_str(policy.max_drawdown_tolerance),
        "min_cagr_improvement": _canonical_decimal_str(policy.min_cagr_improvement),
        "min_observations": policy.min_observations,
        "require_same_window": policy.require_same_window,
        "require_same_tax_basis": policy.require_same_tax_basis,
    }


DEFAULT_PIVOT_POLICY = PivotPolicy()


def evaluate_strategy_pivot(
    active: StrategyEvidence,
    candidates: Sequence[StrategyEvidence],
    policy: PivotPolicy = DEFAULT_PIVOT_POLICY,
) -> PivotAssessment:
    """Evaluate candidates against the active strategy under an explicit policy."""
    if not isinstance(active, StrategyEvidence):
        raise TypeError("active must be StrategyEvidence")
    if not isinstance(policy, PivotPolicy):
        raise TypeError("policy must be PivotPolicy")
    candidate_tuple = tuple(candidates)
    if any(not isinstance(item, StrategyEvidence) for item in candidate_tuple):
        raise TypeError("candidates must contain StrategyEvidence values")

    evaluations: list[CandidatePivotEvaluation] = []
    with localcontext() as ctx:
        ctx.prec = 28
        min_allowed_drawdown = active.max_drawdown - policy.max_drawdown_tolerance
        for candidate in candidate_tuple:
            sharpe_delta = candidate.sharpe - active.sharpe
            cagr_delta = candidate.cagr - active.cagr
            max_dd_delta = candidate.max_drawdown - active.max_drawdown

            passed: list[str] = []
            failed: list[str] = []

            if policy.require_same_window:
                if candidate.evaluation_window == active.evaluation_window:
                    passed.append("SAME_EVALUATION_WINDOW")
                else:
                    failed.append("WINDOW_MISMATCH")

            if policy.require_same_tax_basis:
                if candidate.after_tax == active.after_tax:
                    passed.append("SAME_TAX_BASIS")
                else:
                    failed.append("TAX_BASIS_MISMATCH")

            if candidate.observations >= policy.min_observations:
                passed.append("MIN_OBSERVATIONS")
            else:
                failed.append("INSUFFICIENT_OBSERVATIONS")

            if sharpe_delta >= policy.min_sharpe_improvement:
                passed.append("SHARPE_IMPROVEMENT")
            else:
                failed.append("INSUFFICIENT_SHARPE_IMPROVEMENT")

            if cagr_delta >= policy.min_cagr_improvement:
                passed.append("CAGR_IMPROVEMENT")
            else:
                failed.append("INSUFFICIENT_CAGR_IMPROVEMENT")

            if candidate.max_drawdown >= min_allowed_drawdown:
                passed.append("MAX_DRAWDOWN_TOLERANCE")
            else:
                failed.append("EXCESS_DRAWDOWN_DEGRADATION")

            evaluations.append(
                CandidatePivotEvaluation(
                    candidate=candidate,
                    qualifies=len(failed) == 0,
                    sharpe_delta=sharpe_delta,
                    cagr_delta=cagr_delta,
                    max_drawdown_delta=max_dd_delta,
                    passed_criteria=tuple(passed),
                    failed_reasons=tuple(failed),
                )
            )

    qualifying = [ev for ev in evaluations if ev.qualifies]
    if qualifying:
        winner = max(
            enumerate(qualifying),
            key=lambda item: (item[1].sharpe_delta, item[1].cagr_delta, -item[0]),
        )[1]
        pivot_advisory = True
        recommended_candidate = winner.candidate
        recommended_evaluation = winner
        headline = (
            f"Possible strategy pivot: {winner.candidate.strategy_id} "
            "(requires owner review)"
        )
    else:
        pivot_advisory = False
        recommended_candidate = None
        recommended_evaluation = None
        headline = "No strategy pivot: active strategy remains preferred"

    canonical_material = json.dumps(
        {
            "schema": PIVOT_ASSESSMENT_SCHEMA,
            "policy": _policy_canonical_dict(policy),
            "active": _evidence_canonical_dict(active),
            "candidates": [_evidence_canonical_dict(c) for c in candidate_tuple],
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    assessment_id = uuid5(_PIVOT_NAMESPACE, canonical_material)

    return PivotAssessment(
        assessment_id=assessment_id,
        policy=policy,
        active=active,
        evaluations=tuple(evaluations),
        pivot_advisory=pivot_advisory,
        recommended_candidate=recommended_candidate,
        recommended_evaluation=recommended_evaluation,
        headline=headline,
        advisory_only=True,
        auto_switch=False,
    )


def _reject_json_constant(token: str) -> None:
    raise ValueError(f"non-standard JSON constant not allowed: {token}")


def _reject_json_float(token: str) -> None:
    raise ValueError(
        f"JSON floats are not allowed; encode decimals as strings (got {token})"
    )


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _parse_decimal_str(raw: object, field: str) -> Decimal:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{field} must be a nonblank decimal string")
    try:
        value = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError(f"{field} is not a valid Decimal: {raw!r}") from exc
    if not value.is_finite():
        raise ValueError(f"{field} must be a finite Decimal")
    return value


def _parse_evidence_object(raw: object, label: str) -> StrategyEvidence:
    if not isinstance(raw, dict):
        raise ValueError(f"{label} must be a JSON object")
    keys = set(raw.keys())
    if keys != _EVIDENCE_KEYS:
        missing = sorted(_EVIDENCE_KEYS - keys)
        extra = sorted(keys - _EVIDENCE_KEYS)
        parts = []
        if missing:
            parts.append(f"missing keys {missing}")
        if extra:
            parts.append(f"unexpected keys {extra}")
        raise ValueError(f"{label} schema mismatch: {', '.join(parts)}")
    return StrategyEvidence(
        strategy_id=_require_nonblank_str(raw["strategy_id"], f"{label}.strategy_id"),
        evaluation_window=_require_nonblank_str(
            raw["evaluation_window"], f"{label}.evaluation_window"
        ),
        cagr=_parse_decimal_str(raw["cagr"], f"{label}.cagr"),
        sharpe=_parse_decimal_str(raw["sharpe"], f"{label}.sharpe"),
        max_drawdown=_parse_decimal_str(raw["max_drawdown"], f"{label}.max_drawdown"),
        positive_month_fraction=_parse_decimal_str(
            raw["positive_month_fraction"], f"{label}.positive_month_fraction"
        ),
        observations=raw["observations"],  # type: ignore[arg-type]
        after_tax=raw["after_tax"],  # type: ignore[arg-type]
    )


def load_pivot_evidence_json(
    path: str | Path,
) -> tuple[StrategyEvidence, tuple[StrategyEvidence, ...]]:
    """Strictly load active and candidate strategy evidence from a JSON file."""
    file_path = Path(path)
    try:
        raw_text = file_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(
            f"Unable to read pivot evidence JSON '{file_path}': {exc}"
        ) from exc
    try:
        payload = json.loads(
            raw_text,
            parse_constant=_reject_json_constant,
            parse_float=_reject_json_float,
            object_pairs_hook=_reject_duplicate_keys,
        )
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid pivot evidence JSON: {exc}") from exc

    if not isinstance(payload, dict):
        raise ValueError("Pivot evidence JSON root must be an object")
    keys = set(payload.keys())
    if keys != _ROOT_KEYS:
        missing = sorted(_ROOT_KEYS - keys)
        extra = sorted(keys - _ROOT_KEYS)
        parts = []
        if missing:
            parts.append(f"missing keys {missing}")
        if extra:
            parts.append(f"unexpected keys {extra}")
        raise ValueError(
            f"Pivot evidence JSON root schema mismatch: {', '.join(parts)}"
        )
    if payload["schema"] != PIVOT_EVIDENCE_SCHEMA:
        raise ValueError(
            f"Unsupported pivot evidence schema: {payload['schema']!r} "
            f"(expected {PIVOT_EVIDENCE_SCHEMA!r})"
        )
    active = _parse_evidence_object(payload["active"], "active")
    raw_candidates = payload["candidates"]
    if not isinstance(raw_candidates, list):
        raise ValueError("candidates must be a JSON list")
    candidates = tuple(
        _parse_evidence_object(item, f"candidates[{idx}]")
        for idx, item in enumerate(raw_candidates)
    )
    return active, candidates
