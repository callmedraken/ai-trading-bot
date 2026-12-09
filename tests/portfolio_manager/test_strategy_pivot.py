from __future__ import annotations

import json
from decimal import Decimal, localcontext

import pytest

from trading_bot.portfolio_manager.strategy_pivot import (
    PIVOT_EVIDENCE_SCHEMA,
    PIVOT_POLICY_VERSION,
    PivotAssessment,
    PivotPolicy,
    StrategyEvidence,
    evaluate_strategy_pivot,
    format_fixed_decimal,
    load_pivot_evidence_json,
)


def _evidence(
    strategy_id: str = "a149",
    *,
    evaluation_window: str = "OOS 2016-01..2026-11",
    cagr: Decimal = Decimal("0.1100"),
    sharpe: Decimal = Decimal("0.85"),
    max_drawdown: Decimal = Decimal("-0.1134"),
    positive_month_fraction: Decimal = Decimal("0.62"),
    observations: int = 131,
    after_tax: bool = True,
) -> StrategyEvidence:
    return StrategyEvidence(
        strategy_id=strategy_id,
        evaluation_window=evaluation_window,
        cagr=cagr,
        sharpe=sharpe,
        max_drawdown=max_drawdown,
        positive_month_fraction=positive_month_fraction,
        observations=observations,
        after_tax=after_tax,
    )


def test_evaluate_pivot_qualifying_candidate_sets_advisory_and_invariants():
    active = _evidence("a149", sharpe=Decimal("0.85"), cagr=Decimal("0.1100"))
    candidate = _evidence(
        "strategy_k",
        sharpe=Decimal("1.02"),
        cagr=Decimal("0.1350"),
        max_drawdown=Decimal("-0.1250"),
    )

    assessment = evaluate_strategy_pivot(active, [candidate])

    assert assessment.pivot_advisory is True
    assert assessment.advisory_only is True
    assert assessment.auto_switch is False
    assert assessment.policy.policy_version == PIVOT_POLICY_VERSION
    assert assessment.recommended_candidate == candidate
    assert assessment.recommended_evaluation is not None
    assert assessment.recommended_evaluation.qualifies is True
    assert assessment.recommended_evaluation.failed_reasons == ()
    assert assessment.recommended_evaluation.sharpe_delta == Decimal("0.17")
    assert assessment.recommended_evaluation.cagr_delta == Decimal("0.0250")
    assert assessment.recommended_evaluation.max_drawdown_delta == Decimal("-0.0116")
    assert (
        assessment.headline
        == "Possible strategy pivot: strategy_k (requires owner review)"
    )


def test_evaluate_pivot_per_criterion_failure_reasons():
    active = _evidence(
        "a149",
        evaluation_window="OOS 2016-01..2026-11",
        cagr=Decimal("0.1100"),
        sharpe=Decimal("0.85"),
        max_drawdown=Decimal("-0.1100"),
        observations=131,
        after_tax=True,
    )
    bad_window = _evidence(
        "bad_window",
        evaluation_window="OOS 2018-01..2026-11",
        sharpe=Decimal("1.20"),
        cagr=Decimal("0.1500"),
    )
    bad_tax = _evidence(
        "bad_tax",
        after_tax=False,
        sharpe=Decimal("1.20"),
        cagr=Decimal("0.1500"),
    )
    bad_obs = _evidence(
        "bad_obs",
        observations=59,
        sharpe=Decimal("1.20"),
        cagr=Decimal("0.1500"),
    )
    bad_sharpe = _evidence(
        "bad_sharpe",
        sharpe=Decimal("0.94"),
        cagr=Decimal("0.1500"),
    )
    bad_cagr = _evidence(
        "bad_cagr",
        sharpe=Decimal("1.10"),
        cagr=Decimal("0.1099"),
    )
    bad_dd = _evidence(
        "bad_dd",
        sharpe=Decimal("1.10"),
        cagr=Decimal("0.1500"),
        max_drawdown=Decimal("-0.1301"),
    )

    assessment = evaluate_strategy_pivot(
        active, [bad_window, bad_tax, bad_obs, bad_sharpe, bad_cagr, bad_dd]
    )

    assert assessment.pivot_advisory is False
    assert assessment.recommended_candidate is None
    assert assessment.recommended_evaluation is None
    assert assessment.headline == "No strategy pivot: active strategy remains preferred"
    by_id = {ev.candidate.strategy_id: ev for ev in assessment.evaluations}
    assert by_id["bad_window"].failed_reasons == ("WINDOW_MISMATCH",)
    assert by_id["bad_tax"].failed_reasons == ("TAX_BASIS_MISMATCH",)
    assert by_id["bad_obs"].failed_reasons == ("INSUFFICIENT_OBSERVATIONS",)
    assert by_id["bad_sharpe"].failed_reasons == ("INSUFFICIENT_SHARPE_IMPROVEMENT",)
    assert by_id["bad_cagr"].failed_reasons == ("INSUFFICIENT_CAGR_IMPROVEMENT",)
    assert by_id["bad_dd"].failed_reasons == ("EXCESS_DRAWDOWN_DEGRADATION",)


def test_evaluate_pivot_tie_breaks_by_sharpe_then_cagr_then_caller_order():
    active = _evidence("a149", sharpe=Decimal("0.80"), cagr=Decimal("0.10"))

    # Higher Sharpe wins over higher CAGR
    c_high_cagr = _evidence("c_high_cagr", sharpe=Decimal("1.00"), cagr=Decimal("0.20"))
    c_high_sharpe = _evidence(
        "c_high_sharpe", sharpe=Decimal("1.05"), cagr=Decimal("0.12")
    )
    a1 = evaluate_strategy_pivot(active, [c_high_cagr, c_high_sharpe])
    assert a1.recommended_candidate == c_high_sharpe

    # Equal Sharpe -> higher CAGR wins
    c_low_cagr = _evidence("c_low_cagr", sharpe=Decimal("1.05"), cagr=Decimal("0.12"))
    c_better_cagr = _evidence(
        "c_better_cagr", sharpe=Decimal("1.05"), cagr=Decimal("0.14")
    )
    a2 = evaluate_strategy_pivot(active, [c_low_cagr, c_better_cagr])
    assert a2.recommended_candidate == c_better_cagr

    # Equal Sharpe and equal CAGR -> caller order wins
    c_first = _evidence("c_first", sharpe=Decimal("1.05"), cagr=Decimal("0.14"))
    c_second = _evidence("c_second", sharpe=Decimal("1.05"), cagr=Decimal("0.14"))
    a3 = evaluate_strategy_pivot(active, [c_first, c_second])
    assert a3.recommended_candidate == c_first


def test_assessment_id_is_deterministic_and_context_independent():
    active = _evidence("a149")
    cand = _evidence("strategy_k", sharpe=Decimal("1.10"), cagr=Decimal("0.14"))

    with localcontext() as ctx:
        ctx.prec = 6
        first = evaluate_strategy_pivot(active, [cand])
    with localcontext() as ctx:
        ctx.prec = 50
        second = evaluate_strategy_pivot(active, [cand])

    assert first.assessment_id == second.assessment_id
    assert first == second

    # Changing policy or candidate changes assessment_id
    other_policy = evaluate_strategy_pivot(
        active, [cand], policy=PivotPolicy(min_sharpe_improvement=Decimal("0.20"))
    )
    assert other_policy.assessment_id != first.assessment_id


def test_strategy_evidence_and_assessment_validation():
    with pytest.raises(ValueError, match="max_drawdown"):
        _evidence(max_drawdown=Decimal("0.01"))
    with pytest.raises(ValueError, match="positive_month_fraction"):
        _evidence(positive_month_fraction=Decimal("1.01"))
    with pytest.raises(ValueError, match="observations"):
        _evidence(observations=0)
    with pytest.raises(ValueError, match="finite Decimal"):
        _evidence(sharpe=Decimal("NaN"))

    assessment = evaluate_strategy_pivot(_evidence("a149"), [])
    with pytest.raises(ValueError, match="advisory_only"):
        PivotAssessment(
            assessment_id=assessment.assessment_id,
            policy=assessment.policy,
            active=assessment.active,
            evaluations=(),
            pivot_advisory=False,
            recommended_candidate=None,
            recommended_evaluation=None,
            headline=assessment.headline,
            advisory_only=False,
            auto_switch=False,
        )
    with pytest.raises(ValueError, match="auto_switch"):
        PivotAssessment(
            assessment_id=assessment.assessment_id,
            policy=assessment.policy,
            active=assessment.active,
            evaluations=(),
            pivot_advisory=False,
            recommended_candidate=None,
            recommended_evaluation=None,
            headline=assessment.headline,
            advisory_only=True,
            auto_switch=True,
        )


def test_load_pivot_evidence_json_strict_parsing(tmp_path):
    valid_payload = {
        "schema": PIVOT_EVIDENCE_SCHEMA,
        "active": {
            "strategy_id": "a149",
            "evaluation_window": "OOS 2016-01..2026-11",
            "cagr": "0.1100",
            "sharpe": "0.85",
            "max_drawdown": "-0.1134",
            "positive_month_fraction": "0.62",
            "observations": 131,
            "after_tax": True,
        },
        "candidates": [
            {
                "strategy_id": "strategy_k",
                "evaluation_window": "OOS 2016-01..2026-11",
                "cagr": "0.1350",
                "sharpe": "1.02",
                "max_drawdown": "-0.1200",
                "positive_month_fraction": "0.65",
                "observations": 131,
                "after_tax": True,
            }
        ],
    }
    valid_path = tmp_path / "valid.json"
    valid_path.write_text(json.dumps(valid_payload), encoding="utf-8")

    active, candidates = load_pivot_evidence_json(valid_path)
    assert active.strategy_id == "a149"
    assert len(candidates) == 1
    assert candidates[0].strategy_id == "strategy_k"

    # Reject missing file
    with pytest.raises(ValueError, match="Unable to read"):
        load_pivot_evidence_json(tmp_path / "missing.json")

    # Reject wrong schema
    wrong_schema = tmp_path / "wrong_schema.json"
    wrong_schema.write_text(
        json.dumps({**valid_payload, "schema": "pm-strategy-pivot-evidence/v99"}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Unsupported pivot evidence schema"):
        load_pivot_evidence_json(wrong_schema)

    # Reject JSON float
    float_path = tmp_path / "float.json"
    float_text = json.dumps(valid_payload).replace('"0.85"', "0.85")
    float_path.write_text(float_text, encoding="utf-8")
    with pytest.raises(ValueError, match="JSON floats are not allowed"):
        load_pivot_evidence_json(float_path)

    # Reject NaN constant
    nan_path = tmp_path / "nan.json"
    nan_text = json.dumps(valid_payload).replace('"0.85"', "NaN")
    nan_path.write_text(nan_text, encoding="utf-8")
    with pytest.raises(ValueError, match="non-standard JSON constant"):
        load_pivot_evidence_json(nan_path)

    # Reject duplicate keys
    dup_path = tmp_path / "dup.json"
    dup_path.write_text(
        '{"schema": "pm-strategy-pivot-evidence/v1", '
        '"schema": "pm-strategy-pivot-evidence/v1"}',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duplicate JSON key"):
        load_pivot_evidence_json(dup_path)


def test_format_fixed_decimal_never_uses_scientific_notation():
    assert format_fixed_decimal(Decimal("1E-7"), 8, signed=True) == "+0.00000010"
    assert format_fixed_decimal(Decimal("-0.0000"), 2, signed=True) == "0.00"
