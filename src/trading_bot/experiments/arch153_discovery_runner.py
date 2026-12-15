"""Architecture 153 expanding walk-forward DSR discovery runner & parity verifier.

Evaluates bounded generations of ``Arch153StrategySpec`` candidates over
development-stage sparse 1-minute bars (2016-2023, strictly firewalled from
2024+ sealed holdout/extension):
- Stage 1 fast float64 screening across ``ZERO``, ``BASE`` (2 bps), and
  ``STRESS`` (5 bps) cost scenarios;
- Expanding 5-fold chronological walk-forward breakdown (WF1-WF5: 2019-2023);
- Honest Deflated Sharpe Ratio (DSR) accounting for the 61 carried-forward
  prior intraday trials (Arch 148/150/151) plus all current-generation trials;
- Side-by-side ETF vs. Large-Cap attribution and structured failure-mode
  diagnostics for bounded AI hypothesis iteration;
- Mandatory Stage 2 exact ``Decimal`` parity verification on finalists.

Source-only: performs zero network, credential, provider, or broker calls.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
from enum import StrEnum
from typing import Final
from uuid import uuid5

from trading_bot.experiments.arch150_intraday_data import (
    HistoricalIntradaySessionAuthority,
)
from trading_bot.experiments.arch153_fast_engine import (
    AssetClassAttribution,
    CostCase,
    IntradayExecutionPolicy,
    IntradaySimulationResult,
    ParityVerificationReport,
    run_decimal_parity_simulation,
    run_fast_intraday_simulation,
    verify_stage_parity,
)
from trading_bot.experiments.arch153_intraday_universe import (
    ARCH153_PRIOR_INTRADAY_TRIALS,
    ARCH153_ROOT_NAMESPACE,
    ARCH153_WALK_FORWARD_FOLDS,
    SparseMinuteBar,
    WalkForwardFold,
    universe_identity,
)
from trading_bot.experiments.arch153_strategy_families import (
    Arch153StrategySpec,
    instantiate_strategy,
)

ARCH153_DISCOVERY_REPORT_SCHEMA: Final[str] = "arch153-discovery-campaign/v1"
_EULER_MASCHERONI: Final[float] = 0.5772156649015329
_TRADING_DAYS_PER_YEAR: Final[float] = 252.0
_ZERO_DEC: Final[Decimal] = Decimal("0")
_ONE_DEC: Final[Decimal] = Decimal("1")


class Arch153DiscoveryError(ValueError):
    """Fail-closed error in Arch 153 discovery evaluation or gate policy."""


class FailureModeCode(StrEnum):
    """Structured diagnostic labels for bounded hypothesis iteration."""

    SURVIVOR = "SURVIVOR"
    ZERO_TRADES = "ZERO_TRADES"
    NEGATIVE_ZERO_COST = "NEGATIVE_ZERO_COST"
    COST_KILLED_BASE = "COST_KILLED_BASE"
    COST_KILLED_STRESS = "COST_KILLED_STRESS"
    INSUFFICIENT_POSITIVE_FOLDS = "INSUFFICIENT_POSITIVE_FOLDS"
    EXCESSIVE_DRAWDOWN = "EXCESSIVE_DRAWDOWN"
    LOW_DEFLATED_SHARPE = "LOW_DEFLATED_SHARPE"
    PARITY_VERIFICATION_FAILED = "PARITY_VERIFICATION_FAILED"


@dataclass(frozen=True, slots=True)
class SurvivalPolicy:
    """Explicit quantitative promotion gates for Arch 153 development survivors."""

    min_round_trips: int = 30
    min_positive_folds: int = 3
    max_stress_drawdown: Decimal = Decimal("0.20")
    min_stress_dsr: Decimal = Decimal("0.50")
    parity_top_k: int = 3

    def __post_init__(self) -> None:
        if type(self.min_round_trips) is not int or self.min_round_trips < 1:
            raise Arch153DiscoveryError("INVALID_MIN_ROUND_TRIPS")
        if type(self.min_positive_folds) is not int or not (
            0 <= self.min_positive_folds <= len(ARCH153_WALK_FORWARD_FOLDS)
        ):
            raise Arch153DiscoveryError("INVALID_MIN_POSITIVE_FOLDS")
        if (
            not isinstance(self.max_stress_drawdown, Decimal)
            or self.max_stress_drawdown <= _ZERO_DEC
            or self.max_stress_drawdown > _ONE_DEC
        ):
            raise Arch153DiscoveryError("INVALID_MAX_STRESS_DRAWDOWN")
        if (
            not isinstance(self.min_stress_dsr, Decimal)
            or self.min_stress_dsr < _ZERO_DEC
            or self.min_stress_dsr > _ONE_DEC
        ):
            raise Arch153DiscoveryError("INVALID_MIN_STRESS_DSR")
        if type(self.parity_top_k) is not int or self.parity_top_k < 0:
            raise Arch153DiscoveryError("INVALID_PARITY_TOP_K")


@dataclass(frozen=True, slots=True)
class FoldEvaluation:
    """Per-fold (WF1-WF5) out-of-sample scored-year metrics under STRESS cost."""

    fold_id: str
    scored_year: int
    sessions: int
    round_trips: int
    net_return: Decimal
    max_drawdown: Decimal


@dataclass(frozen=True, slots=True)
class DeflatedSharpeMetrics:
    """Honest Deflated Sharpe Ratio accounting for prior + current trials."""

    annualized_sharpe: Decimal
    expected_max_sharpe_null: Decimal
    deflated_sharpe_ratio: Decimal
    sample_sessions: int
    total_trials: int


@dataclass(frozen=True, slots=True)
class CandidateEvaluation:
    """Complete Stage 1 (+ optional Stage 2 parity) evaluation for one spec."""

    spec: Arch153StrategySpec
    spec_uuid: str
    spec_sha256: str
    zero_net_return: Decimal
    base_net_return: Decimal
    stress_net_return: Decimal
    stress_max_drawdown: Decimal
    stress_profit_factor: Decimal | None
    stress_win_rate: Decimal | None
    stress_round_trips: int
    unfilled_limit_entries: int
    eod_flattens: int
    daily_breaker_trips: int
    cost_drag_stress: Decimal
    dsr_stress: DeflatedSharpeMetrics
    fold_results: tuple[FoldEvaluation, ...]
    positive_folds: int
    etf_attribution: AssetClassAttribution
    equity_attribution: AssetClassAttribution
    parity_report: ParityVerificationReport | None
    failure_modes: tuple[FailureModeCode, ...]
    survived: bool


@dataclass(frozen=True, slots=True)
class DiscoveryCampaignReport:
    """Immutable, content-addressed Arch 153 generation discovery report."""

    schema: str
    generation_id: str
    universe_uuid: str
    universe_sha256: str
    prior_trials: int
    current_generation_trials: int
    total_trials: int
    evaluations: tuple[CandidateEvaluation, ...]
    survivor_spec_ids: tuple[str, ...]
    report_uuid: str
    report_sha256: str


def _normal_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _inv_normal_cdf_approx(p: float) -> float:
    """Deterministic Acklam-style inverse standard normal CDF for p in (0, 1)."""
    if not (0.0 < p < 1.0):
        raise Arch153DiscoveryError("INVALID_NORMAL_PROBABILITY")
    # Rational approximation accurate to < 1e-9 across (1e-12, 1 - 1e-12).
    a = (
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    )
    p_low = 0.02425
    p_high = 1.0 - p_low
    if p < p_low:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    if p <= p_high:
        q = p - 0.5
        r = q * q
        return (
            (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q
        ) / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)
    q = math.sqrt(-2.0 * math.log(1.0 - p))
    return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
        (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
    )


def compute_deflated_sharpe_ratio(
    daily_returns: Sequence[tuple[date, Decimal]],
    *,
    total_trials: int,
) -> DeflatedSharpeMetrics:
    """Compute honest Deflated Sharpe Ratio (Bailey & Lopez de Prado 2014)."""
    if type(total_trials) is not int or total_trials < 1:
        raise Arch153DiscoveryError("INVALID_TOTAL_TRIALS")
    n = len(daily_returns)
    if n < 2:
        return DeflatedSharpeMetrics(
            annualized_sharpe=_ZERO_DEC,
            expected_max_sharpe_null=_ZERO_DEC,
            deflated_sharpe_ratio=_ZERO_DEC,
            sample_sessions=n,
            total_trials=total_trials,
        )
    vals = [float(r) for _, r in daily_returns]
    mean = sum(vals) / n
    diffs = [v - mean for v in vals]
    var = sum(d * d for d in diffs) / (n - 1)
    if var <= 0.0:
        return DeflatedSharpeMetrics(
            annualized_sharpe=_ZERO_DEC,
            expected_max_sharpe_null=_ZERO_DEC,
            deflated_sharpe_ratio=_ZERO_DEC,
            sample_sessions=n,
            total_trials=total_trials,
        )
    std = math.sqrt(var)
    sr_daily = mean / std
    sr_ann = sr_daily * math.sqrt(_TRADING_DAYS_PER_YEAR)

    skew = (sum((d / std) ** 3 for d in diffs)) / n
    kurt = (sum((d / std) ** 4 for d in diffs)) / n

    if total_trials <= 1:
        sr_star_daily = 0.0
    else:
        z1 = _inv_normal_cdf_approx(1.0 - 1.0 / total_trials)
        z2 = _inv_normal_cdf_approx(1.0 - 1.0 / (total_trials * math.e))
        # Scale expected maximum Sharpe by daily-Sharpe dispersion (1 / sqrt(n)).
        sr_star_daily = ((1.0 - _EULER_MASCHERONI) * z1 + _EULER_MASCHERONI * z2) / (
            math.sqrt(float(n))
        )
    sr_star_ann = sr_star_daily * math.sqrt(_TRADING_DAYS_PER_YEAR)

    denom_inner = 1.0 - skew * sr_daily + ((kurt - 1.0) / 4.0) * (sr_daily * sr_daily)
    denom_inner = max(denom_inner, 1e-12)
    z_dsr = ((sr_daily - sr_star_daily) * math.sqrt(float(n - 1))) / math.sqrt(
        denom_inner
    )
    dsr_val = _normal_cdf(z_dsr)

    return DeflatedSharpeMetrics(
        annualized_sharpe=Decimal(f"{sr_ann:.6f}"),
        expected_max_sharpe_null=Decimal(f"{sr_star_ann:.6f}"),
        deflated_sharpe_ratio=Decimal(f"{dsr_val:.6f}"),
        sample_sessions=n,
        total_trials=total_trials,
    )


def _compute_fold_breakdown(
    result: IntradaySimulationResult,
    folds: Sequence[WalkForwardFold] = ARCH153_WALK_FORWARD_FOLDS,
) -> tuple[FoldEvaluation, ...]:
    out: list[FoldEvaluation] = []
    for fold in folds:
        fold_returns = [
            r
            for s_date, r in result.daily_returns
            if fold.scored_start <= s_date <= fold.scored_end_inclusive
        ]
        fold_trades = [
            t
            for t in result.trades
            if fold.scored_start <= t.session_date <= fold.scored_end_inclusive
        ]
        with localcontext() as ctx:
            ctx.prec = 28
            eq = _ONE_DEC
            peak = _ONE_DEC
            max_dd = _ZERO_DEC
            for r in fold_returns:
                eq = eq * (_ONE_DEC + r)
                if eq > peak:
                    peak = eq
                dd = (peak - eq) / peak if peak > _ZERO_DEC else _ZERO_DEC
                if dd > max_dd:
                    max_dd = dd
            net_ret = eq - _ONE_DEC
        out.append(
            FoldEvaluation(
                fold_id=fold.fold_id,
                scored_year=fold.scored_year,
                sessions=len(fold_returns),
                round_trips=len(fold_trades),
                net_return=net_ret,
                max_drawdown=max_dd,
            )
        )
    return tuple(out)


def _diagnose_failure_modes(
    *,
    zero_res: IntradaySimulationResult,
    base_res: IntradaySimulationResult,
    stress_res: IntradaySimulationResult,
    dsr: DeflatedSharpeMetrics,
    positive_folds: int,
    parity_report: ParityVerificationReport | None,
    policy: SurvivalPolicy,
) -> tuple[FailureModeCode, ...]:
    modes: list[FailureModeCode] = []
    if stress_res.round_trips < policy.min_round_trips:
        modes.append(FailureModeCode.ZERO_TRADES)
    if zero_res.net_return <= _ZERO_DEC:
        modes.append(FailureModeCode.NEGATIVE_ZERO_COST)
    elif base_res.net_return <= _ZERO_DEC:
        modes.append(FailureModeCode.COST_KILLED_BASE)
    elif stress_res.net_return <= _ZERO_DEC:
        modes.append(FailureModeCode.COST_KILLED_STRESS)
    if positive_folds < policy.min_positive_folds:
        modes.append(FailureModeCode.INSUFFICIENT_POSITIVE_FOLDS)
    if stress_res.max_drawdown > policy.max_stress_drawdown:
        modes.append(FailureModeCode.EXCESSIVE_DRAWDOWN)
    if dsr.deflated_sharpe_ratio < policy.min_stress_dsr:
        modes.append(FailureModeCode.LOW_DEFLATED_SHARPE)
    if parity_report is not None and not parity_report.passed:
        modes.append(FailureModeCode.PARITY_VERIFICATION_FAILED)
    if not modes:
        return (FailureModeCode.SURVIVOR,)
    return tuple(modes)


def run_discovery_campaign(
    *,
    generation_id: str,
    specs: Sequence[Arch153StrategySpec],
    bars_by_symbol: Mapping[str, Sequence[SparseMinuteBar]],
    execution_policy: IntradayExecutionPolicy | None = None,
    survival_policy: SurvivalPolicy | None = None,
    prior_extra_trials: int = 0,
    authority: HistoricalIntradaySessionAuthority | None = None,
) -> DiscoveryCampaignReport:
    """Run Stage 1 screening across all specs and Stage 2 parity on finalists."""
    if not isinstance(generation_id, str) or not generation_id.strip():
        raise Arch153DiscoveryError("INVALID_GENERATION_ID")
    if not specs:
        raise Arch153DiscoveryError("EMPTY_STRATEGY_SPECS")
    if type(prior_extra_trials) is not int or prior_extra_trials < 0:
        raise Arch153DiscoveryError("INVALID_PRIOR_EXTRA_TRIALS")

    exec_pol = execution_policy or IntradayExecutionPolicy()
    surv_pol = survival_policy or SurvivalPolicy()
    prior_trials = ARCH153_PRIOR_INTRADAY_TRIALS + prior_extra_trials
    total_trials = prior_trials + len(specs)

    seen_ids: set[str] = set()
    stage1_records: list[
        tuple[
            Arch153StrategySpec,
            IntradaySimulationResult,
            IntradaySimulationResult,
            IntradaySimulationResult,
            DeflatedSharpeMetrics,
            tuple[FoldEvaluation, ...],
            int,
        ]
    ] = []

    for spec in specs:
        if spec.spec_id in seen_ids:
            raise Arch153DiscoveryError(f"DUPLICATE_SPEC_ID:{spec.spec_id}")
        seen_ids.add(spec.spec_id)
        zero_res = run_fast_intraday_simulation(
            bars_by_symbol=bars_by_symbol,
            strategy=instantiate_strategy(spec),
            policy=exec_pol,
            cost_case=CostCase.ZERO,
            authority=authority,
        )
        base_res = run_fast_intraday_simulation(
            bars_by_symbol=bars_by_symbol,
            strategy=instantiate_strategy(spec),
            policy=exec_pol,
            cost_case=CostCase.BASE,
            authority=authority,
        )
        stress_res = run_fast_intraday_simulation(
            bars_by_symbol=bars_by_symbol,
            strategy=instantiate_strategy(spec),
            policy=exec_pol,
            cost_case=CostCase.STRESS,
            authority=authority,
        )
        dsr = compute_deflated_sharpe_ratio(
            stress_res.daily_returns, total_trials=total_trials
        )
        folds = _compute_fold_breakdown(stress_res)
        pos_folds = sum(1 for f in folds if f.sessions > 0 and f.net_return > _ZERO_DEC)
        stage1_records.append(
            (spec, zero_res, base_res, stress_res, dsr, folds, pos_folds)
        )

    # Identify finalists for Stage 2 exact Decimal parity verification:
    # all Stage 1 survivors plus up to parity_top_k by STRESS net return.
    prelim_survivors: set[str] = set()
    for spec, zero_res, base_res, stress_res, dsr, _, pos_folds in stage1_records:
        prelim_modes = _diagnose_failure_modes(
            zero_res=zero_res,
            base_res=base_res,
            stress_res=stress_res,
            dsr=dsr,
            positive_folds=pos_folds,
            parity_report=None,
            policy=surv_pol,
        )
        if prelim_modes == (FailureModeCode.SURVIVOR,):
            prelim_survivors.add(spec.spec_id)

    ranked_for_parity = sorted(
        stage1_records,
        key=lambda rec: (-rec[3].net_return, rec[0].spec_id),
    )
    parity_targets = set(prelim_survivors)
    for rec in ranked_for_parity[: surv_pol.parity_top_k]:
        parity_targets.add(rec[0].spec_id)

    evaluations: list[CandidateEvaluation] = []
    survivor_ids: list[str] = []

    for spec, zero_res, base_res, stress_res, dsr, folds, pos_folds in stage1_records:
        parity_rep: ParityVerificationReport | None = None
        if spec.spec_id in parity_targets:
            dec_stress = run_decimal_parity_simulation(
                bars_by_symbol=bars_by_symbol,
                strategy=instantiate_strategy(spec),
                policy=exec_pol,
                cost_case=CostCase.STRESS,
                authority=authority,
            )
            parity_rep = verify_stage_parity(stress_res, dec_stress)

        modes = _diagnose_failure_modes(
            zero_res=zero_res,
            base_res=base_res,
            stress_res=stress_res,
            dsr=dsr,
            positive_folds=pos_folds,
            parity_report=parity_rep,
            policy=surv_pol,
        )
        survived = modes == (FailureModeCode.SURVIVOR,)
        if survived:
            survivor_ids.append(spec.spec_id)
        s_uuid, s_sha = spec.identity()
        with localcontext() as ctx:
            ctx.prec = 28
            cost_drag = zero_res.net_return - stress_res.net_return

        evaluations.append(
            CandidateEvaluation(
                spec=spec,
                spec_uuid=str(s_uuid),
                spec_sha256=s_sha,
                zero_net_return=zero_res.net_return,
                base_net_return=base_res.net_return,
                stress_net_return=stress_res.net_return,
                stress_max_drawdown=stress_res.max_drawdown,
                stress_profit_factor=stress_res.profit_factor,
                stress_win_rate=stress_res.win_rate,
                stress_round_trips=stress_res.round_trips,
                unfilled_limit_entries=stress_res.unfilled_limit_entries,
                eod_flattens=stress_res.eod_flattens,
                daily_breaker_trips=stress_res.daily_breaker_trips,
                cost_drag_stress=cost_drag,
                dsr_stress=dsr,
                fold_results=folds,
                positive_folds=pos_folds,
                etf_attribution=stress_res.etf_attribution,
                equity_attribution=stress_res.equity_attribution,
                parity_report=parity_rep,
                failure_modes=modes,
                survived=survived,
            )
        )

    u_uuid, u_sha = universe_identity()
    material = {
        "schema": ARCH153_DISCOVERY_REPORT_SCHEMA,
        "generation_id": generation_id,
        "universe_uuid": str(u_uuid),
        "universe_sha256": u_sha,
        "prior_trials": prior_trials,
        "current_generation_trials": len(specs),
        "total_trials": total_trials,
        "candidates": [
            {
                "spec_id": ev.spec.spec_id,
                "spec_sha256": ev.spec_sha256,
                "stress_net_return": format(ev.stress_net_return, "f"),
                "stress_round_trips": ev.stress_round_trips,
                "dsr": format(ev.dsr_stress.deflated_sharpe_ratio, "f"),
                "survived": ev.survived,
                "failure_modes": [m.value for m in ev.failure_modes],
            }
            for ev in evaluations
        ],
    }
    canonical = json.dumps(
        material, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )
    report_sha = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    report_uuid = str(uuid5(ARCH153_ROOT_NAMESPACE, canonical))

    return DiscoveryCampaignReport(
        schema=ARCH153_DISCOVERY_REPORT_SCHEMA,
        generation_id=generation_id,
        universe_uuid=str(u_uuid),
        universe_sha256=u_sha,
        prior_trials=prior_trials,
        current_generation_trials=len(specs),
        total_trials=total_trials,
        evaluations=tuple(evaluations),
        survivor_spec_ids=tuple(survivor_ids),
        report_uuid=report_uuid,
        report_sha256=report_sha,
    )


def campaign_report_to_dict(report: DiscoveryCampaignReport) -> dict[str, object]:
    """Serialize a DiscoveryCampaignReport into deterministic JSON-ready primitives."""
    return {
        "schema": report.schema,
        "generation_id": report.generation_id,
        "universe_uuid": report.universe_uuid,
        "universe_sha256": report.universe_sha256,
        "prior_trials": report.prior_trials,
        "current_generation_trials": report.current_generation_trials,
        "total_trials": report.total_trials,
        "report_uuid": report.report_uuid,
        "report_sha256": report.report_sha256,
        "survivor_spec_ids": list(report.survivor_spec_ids),
        "evaluations": [
            {
                "spec_id": ev.spec.spec_id,
                "family": ev.spec.family.value,
                "universe_slice": ev.spec.universe_slice.value,
                "spec_uuid": ev.spec_uuid,
                "spec_sha256": ev.spec_sha256,
                "zero_net_return": format(ev.zero_net_return, "f"),
                "base_net_return": format(ev.base_net_return, "f"),
                "stress_net_return": format(ev.stress_net_return, "f"),
                "stress_max_drawdown": format(ev.stress_max_drawdown, "f"),
                "stress_round_trips": ev.stress_round_trips,
                "cost_drag_stress": format(ev.cost_drag_stress, "f"),
                "dsr_stress": format(ev.dsr_stress.deflated_sharpe_ratio, "f"),
                "annualized_sharpe_stress": format(
                    ev.dsr_stress.annualized_sharpe, "f"
                ),
                "positive_folds": ev.positive_folds,
                "etf_round_trips": ev.etf_attribution.round_trips,
                "etf_net_pnl": format(ev.etf_attribution.total_net_pnl, "f"),
                "equity_round_trips": ev.equity_attribution.round_trips,
                "equity_net_pnl": format(ev.equity_attribution.total_net_pnl, "f"),
                "parity_passed": (
                    ev.parity_report.passed if ev.parity_report is not None else None
                ),
                "survived": ev.survived,
                "failure_modes": [m.value for m in ev.failure_modes],
            }
            for ev in report.evaluations
        ],
    }
