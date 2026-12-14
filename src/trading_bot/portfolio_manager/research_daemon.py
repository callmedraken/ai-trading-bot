"""Deterministic after-hours AI Research & Strategy Pivot worker (Phase 4).

Evaluates the active Portfolio Manager strategy head-to-head against registered
challengers using already-admitted Alpaca historical bars on disk (zero network
calls, zero broker mutations, strictly advisory):
- Pure ``Decimal`` arithmetic with explicit ``localcontext(prec=28)``.
- Strict no-look-ahead bias (signal computed through close ``t`` applies to
  return from close ``t`` to close ``t+1``).
- Atomic write of schema-validated ``pm-strategy-pivot-evidence/v1`` JSON to
  ``<data_root>/state/latest_pivot_evidence.json``.
- Never switches the active strategy or touches execution/risk authority.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Final

from trading_bot.portfolio_manager.gui_preferences import resolve_data_dirs
from trading_bot.portfolio_manager.strategy_pivot import (
    DEFAULT_PIVOT_POLICY,
    PIVOT_EVIDENCE_SCHEMA,
    PivotAssessment,
    PivotPolicy,
    StrategyEvidence,
    evaluate_strategy_pivot,
    load_pivot_evidence_json,
)

LATEST_PIVOT_EVIDENCE_FILENAME: Final[str] = "latest_pivot_evidence.json"
REGISTERED_RESEARCH_STRATEGIES: Final[tuple[str, ...]] = (
    "low_turn_dual_trend",
    "strategy_k",
    "balanced_top3",
    "buy_and_hold_spy",
)
_TRADING_DAYS_PER_YEAR: Final[Decimal] = Decimal("252")
_SQRT_252: Final[Decimal] = Decimal("252").sqrt()
_QUANT6: Final[Decimal] = Decimal("0.000001")
_ZERO: Final[Decimal] = Decimal("0")
_ONE: Final[Decimal] = Decimal("1")


class ResearchDaemonError(RuntimeError):
    """Fail-closed error in deterministic after-hours research evaluation."""


@dataclass(frozen=True, slots=True)
class AfterHoursResearchResult:
    """Immutable result of one deterministic after-hours strategy evaluation."""

    evidence_file: Path
    evidence_sha256: str
    assessment: PivotAssessment
    advisory_only: bool = True

    def __post_init__(self) -> None:
        if self.advisory_only is not True:
            raise ResearchDaemonError("RESEARCH_DAEMON_MUST_BE_ADVISORY_ONLY")


def _dec_str(value: Decimal) -> str:
    with localcontext() as ctx:
        ctx.prec = 28
        ctx.rounding = ROUND_HALF_EVEN
        q = value.quantize(_QUANT6)
        if q == _ZERO:
            return "0"
        return format(q.normalize(), "f")


def load_daily_close_series_from_packet(
    packet_dir: str | Path,
) -> dict[str, tuple[tuple[date, Decimal], ...]]:
    """Extract sorted ``(session_date, close)`` series from signal-dataset.json."""
    dataset_path = Path(packet_dir) / "signal-dataset.json"
    if not dataset_path.is_file():
        raise ResearchDaemonError(f"SIGNAL_DATASET_NOT_FOUND:{dataset_path}")
    try:
        payload = json.loads(dataset_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ResearchDaemonError(f"INVALID_SIGNAL_DATASET:{exc}") from exc

    raw_bars = payload.get("bars") if isinstance(payload, dict) else None
    raw_series = payload.get("series") if isinstance(payload, dict) else None
    if not isinstance(raw_bars, list) and not isinstance(raw_series, list):
        raise ResearchDaemonError("SIGNAL_DATASET_MISSING_BARS")

    by_symbol: dict[str, dict[date, Decimal]] = defaultdict(dict)

    def _ingest_bar(sym: str, bar: object) -> None:
        if not isinstance(bar, dict) or not sym:
            return
        raw_date = bar.get("session_date") or bar.get("date") or bar.get("d")
        raw_close = bar.get("close")
        if raw_close is None:
            raw_close = bar.get("c")
        if not raw_date or raw_close is None:
            return
        try:
            session_dt = date.fromisoformat(str(raw_date)[:10])
            close_dec = Decimal(str(raw_close))
        except (ValueError, InvalidOperation):
            return
        if close_dec.is_finite() and close_dec > _ZERO:
            by_symbol[sym][session_dt] = close_dec

    if isinstance(raw_bars, list):
        for bar in raw_bars:
            if not isinstance(bar, dict):
                continue
            sym = str(bar.get("symbol", "")).strip().upper()
            _ingest_bar(sym, bar)

    if isinstance(raw_series, list):
        for entry in raw_series:
            if not isinstance(entry, dict):
                continue
            sym = str(entry.get("symbol", "")).strip().upper()
            entry_bars = entry.get("bars")
            if not sym or not isinstance(entry_bars, list):
                continue
            for bar in entry_bars:
                _ingest_bar(sym, bar)

    if not by_symbol:
        raise ResearchDaemonError("SIGNAL_DATASET_NO_VALID_CLOSES")

    return {
        sym: tuple(sorted(series.items(), key=lambda pair: pair[0]))
        for sym, series in sorted(by_symbol.items())
    }


def _align_common_dates(
    close_series: Mapping[str, Sequence[tuple[date, Decimal]]],
) -> tuple[tuple[date, ...], dict[str, tuple[Decimal, ...]]]:
    """Align all symbols onto their sorted intersection of trading dates."""
    if not close_series:
        raise ResearchDaemonError("EMPTY_CLOSE_SERIES")
    maps = {sym: dict(pairs) for sym, pairs in close_series.items()}
    common: set[date] | None = None
    for sym_map in maps.values():
        keys = set(sym_map.keys())
        common = keys if common is None else (common & keys)
    if not common or len(common) < 25:
        raise ResearchDaemonError("INSUFFICIENT_COMMON_SESSIONS")
    dates = tuple(sorted(common))
    aligned = {sym: tuple(maps[sym][d] for d in dates) for sym in sorted(maps.keys())}
    return dates, aligned


def _trailing_return(prices: Sequence[Decimal], idx: int, lookback: int) -> Decimal:
    start_idx = max(0, idx - lookback)
    p0 = prices[start_idx]
    p1 = prices[idx]
    with localcontext() as ctx:
        ctx.prec = 28
        return (p1 / p0) - _ONE


def _select_weights(
    strategy_id: str,
    idx: int,
    aligned: Mapping[str, Sequence[Decimal]],
) -> dict[str, Decimal]:
    """Pure, no-look-ahead target weights using prices up to index ``idx``."""
    symbols = tuple(sorted(aligned.keys()))
    if strategy_id == "buy_and_hold_spy":
        if "SPY" in aligned:
            return {"SPY": _ONE}
        return {symbols[0]: _ONE}

    if strategy_id == "balanced_top3":
        scored = sorted(
            (
                (_trailing_return(aligned[sym], idx, min(63, idx)), sym)
                for sym in symbols
            ),
            key=lambda pair: (-pair[0], pair[1]),
        )
        chosen = [sym for _ret, sym in scored[: min(3, len(scored))]]
        with localcontext() as ctx:
            ctx.prec = 28
            w = _ONE / Decimal(len(chosen))
        return {sym: w for sym in chosen}

    risk_syms = [s for s in ("SPY", "QQQ") if s in aligned] or list(symbols[:2])
    def_syms = [s for s in ("IEF", "SHY") if s in aligned] or [symbols[-1]]

    if strategy_id == "low_turn_dual_trend":
        lb = min(126, idx)
        cash_ret = (
            _trailing_return(aligned["SHY"], idx, lb) if "SHY" in aligned else _ZERO
        )
        best_risk = max(
            risk_syms,
            key=lambda s: (_trailing_return(aligned[s], idx, lb), s),
        )
        if _trailing_return(aligned[best_risk], idx, lb) > cash_ret:
            return {best_risk: _ONE}
        best_def = max(
            def_syms,
            key=lambda s: (_trailing_return(aligned[s], idx, lb), s),
        )
        return {best_def: _ONE}

    if strategy_id == "strategy_k":

        def _blend_score(sym: str) -> Decimal:
            with localcontext() as ctx:
                ctx.prec = 28
                r1 = _trailing_return(aligned[sym], idx, min(21, idx))
                r2 = _trailing_return(aligned[sym], idx, min(63, idx))
                r3 = _trailing_return(aligned[sym], idx, min(126, idx))
                return (r1 + r2 + r3) / Decimal("3")

        def_set = set(def_syms)
        k_risk_syms = [s for s in symbols if s not in def_set] or risk_syms
        cash_score = _blend_score("SHY") if "SHY" in aligned else _ZERO
        positive_risk = sorted(
            ((_blend_score(s), s) for s in k_risk_syms if _blend_score(s) > cash_score),
            key=lambda pair: (-pair[0], pair[1]),
        )
        if positive_risk:
            top_n = 3 if len(k_risk_syms) > 3 else 1
            chosen = [sym for _score, sym in positive_risk[:top_n]]
            with localcontext() as ctx:
                ctx.prec = 28
                w = _ONE / Decimal(len(chosen))
            return {sym: w for sym in chosen}
        best_def = max(def_syms, key=lambda s: (_blend_score(s), s))
        return {best_def: _ONE}

    raise ResearchDaemonError(f"UNSUPPORTED_RESEARCH_STRATEGY:{strategy_id}")


def evaluate_strategy_on_series(
    strategy_id: str,
    dates: Sequence[date],
    aligned: Mapping[str, Sequence[Decimal]],
    *,
    warmup_days: int = 21,
) -> StrategyEvidence:
    """Deterministically simulate ``strategy_id`` with zero look-ahead bias."""
    if len(dates) <= warmup_days + 2:
        raise ResearchDaemonError("INSUFFICIENT_SESSIONS_AFTER_WARMUP")

    daily_returns: list[tuple[date, Decimal]] = []
    weights = _select_weights(strategy_id, warmup_days, aligned)
    last_rebalance_ym = (dates[warmup_days].year, dates[warmup_days].month)

    with localcontext() as ctx:
        ctx.prec = 28
        for idx in range(warmup_days, len(dates) - 1):
            cur_date = dates[idx]
            ym = (cur_date.year, cur_date.month)
            if ym != last_rebalance_ym:
                weights = _select_weights(strategy_id, idx, aligned)
                last_rebalance_ym = ym
            day_ret = _ZERO
            for sym, w in weights.items():
                p0 = aligned[sym][idx]
                p1 = aligned[sym][idx + 1]
                day_ret += w * ((p1 / p0) - _ONE)
            daily_returns.append((dates[idx + 1], day_ret))

        n = len(daily_returns)
        equity = _ONE
        peak = _ONE
        max_dd = _ZERO
        monthly_comp: dict[tuple[int, int], Decimal] = {}

        for dt, r in daily_returns:
            equity *= _ONE + r
            if equity > peak:
                peak = equity
            dd = (equity / peak) - _ONE
            if dd < max_dd:
                max_dd = dd
            ym = (dt.year, dt.month)
            monthly_comp[ym] = monthly_comp.get(ym, _ONE) * (_ONE + r)

        years = Decimal(n) / _TRADING_DAYS_PER_YEAR
        if equity <= _ZERO:
            cagr = Decimal("-1")
        else:
            # Exact Decimal exponentiation via ln/exp
            cagr = (equity.ln() / years).exp() - _ONE

        mean_r = sum((r for _dt, r in daily_returns), _ZERO) / Decimal(n)
        var_num = sum(((r - mean_r) ** 2 for _dt, r in daily_returns), _ZERO)
        variance = var_num / Decimal(max(1, n - 1))
        if variance > _ZERO:
            sharpe = (mean_r / variance.sqrt()) * _SQRT_252
        else:
            sharpe = _ZERO

        pos_months = sum(1 for val in monthly_comp.values() if val > _ONE)
        pos_frac = (
            Decimal(pos_months) / Decimal(len(monthly_comp)) if monthly_comp else _ZERO
        )

    window_label = f"{dates[warmup_days + 1].isoformat()}..{dates[-1].isoformat()}"
    return StrategyEvidence(
        strategy_id=strategy_id,
        evaluation_window=window_label,
        cagr=cagr.quantize(_QUANT6),
        sharpe=sharpe.quantize(_QUANT6),
        max_drawdown=max(Decimal("-1"), min(_ZERO, max_dd.quantize(_QUANT6))),
        positive_month_fraction=max(_ZERO, min(_ONE, pos_frac.quantize(_QUANT6))),
        observations=n,
        after_tax=False,
    )


def _evidence_to_json_dict(ev: StrategyEvidence) -> dict[str, object]:
    return {
        "strategy_id": ev.strategy_id,
        "evaluation_window": ev.evaluation_window,
        "cagr": _dec_str(ev.cagr),
        "sharpe": _dec_str(ev.sharpe),
        "max_drawdown": _dec_str(ev.max_drawdown),
        "positive_month_fraction": _dec_str(ev.positive_month_fraction),
        "observations": ev.observations,
        "after_tax": ev.after_tax,
    }


def find_latest_admitted_packet_dir(data_root: str | Path) -> Path | None:
    """Locate the most recent ``shadow-refresh-*/alpaca-packet`` directory."""
    dirs = resolve_data_dirs(data_root)
    if not dirs.runs_dir.exists() or not dirs.runs_dir.is_dir():
        return None
    packets: list[Path] = []
    for entry in dirs.runs_dir.iterdir():
        if not entry.is_dir() or entry.is_symlink():
            continue
        candidate = entry / "alpaca-packet"
        if (candidate / "signal-dataset.json").is_file():
            packets.append(candidate)
    if not packets:
        return None
    packets.sort(key=lambda p: (p.stat().st_mtime_ns, p.parent.name))
    return packets[-1]


def run_after_hours_research(
    data_root: str | Path,
    *,
    packet_dir: str | Path | None = None,
    active_strategy: str = "low_turn_dual_trend",
    challengers: Sequence[str] | None = None,
    policy: PivotPolicy | None = None,
) -> AfterHoursResearchResult:
    """Evaluate active vs. challengers on admitted bars and persist pivot JSON."""
    dirs = resolve_data_dirs(data_root)
    dirs.ensure_exists()

    resolved_packet = (
        find_latest_admitted_packet_dir(dirs.root)
        if packet_dir is None
        else Path(packet_dir)
    )
    if resolved_packet is None:
        raise ResearchDaemonError("NO_ADMITTED_PACKET_AVAILABLE")

    series = load_daily_close_series_from_packet(resolved_packet)
    dates, aligned = _align_common_dates(series)

    active_id = (
        active_strategy
        if active_strategy in REGISTERED_RESEARCH_STRATEGIES
        else "low_turn_dual_trend"
    )
    candidate_ids = (
        tuple(s for s in REGISTERED_RESEARCH_STRATEGIES if s != active_id)
        if challengers is None
        else tuple(s for s in challengers if s != active_id)
    )

    active_ev = evaluate_strategy_on_series(active_id, dates, aligned)
    candidate_evs = tuple(
        evaluate_strategy_on_series(cid, dates, aligned) for cid in candidate_ids
    )

    payload = {
        "schema": PIVOT_EVIDENCE_SCHEMA,
        "active": _evidence_to_json_dict(active_ev),
        "candidates": [_evidence_to_json_dict(ev) for ev in candidate_evs],
    }
    canonical_text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    canonical_bytes = canonical_text.encode("utf-8")
    evidence_sha256 = hashlib.sha256(canonical_bytes).hexdigest()

    out_path = dirs.state_dir / LATEST_PIVOT_EVIDENCE_FILENAME
    tmp_path = dirs.state_dir / f".{LATEST_PIVOT_EVIDENCE_FILENAME}.tmp"
    tmp_path.write_bytes(canonical_bytes)
    os.replace(tmp_path, out_path)

    # Validate round-trip through the strict production loader.
    loaded_active, loaded_candidates = load_pivot_evidence_json(out_path)
    effective_policy = DEFAULT_PIVOT_POLICY if policy is None else policy
    assessment = evaluate_strategy_pivot(
        loaded_active, loaded_candidates, policy=effective_policy
    )
    return AfterHoursResearchResult(
        evidence_file=out_path,
        evidence_sha256=evidence_sha256,
        assessment=assessment,
        advisory_only=True,
    )


def load_latest_pivot_assessment(
    data_root: str | Path,
    *,
    policy: PivotPolicy | None = None,
) -> PivotAssessment | None:
    """Read-only load of ``state/latest_pivot_evidence.json`` if present."""
    dirs = resolve_data_dirs(data_root)
    path = dirs.state_dir / LATEST_PIVOT_EVIDENCE_FILENAME
    if not path.is_file():
        return None
    try:
        active, candidates = load_pivot_evidence_json(path)
        effective_policy = DEFAULT_PIVOT_POLICY if policy is None else policy
        return evaluate_strategy_pivot(active, candidates, policy=effective_policy)
    except (ValueError, OSError):
        return None


__all__ = [
    "AfterHoursResearchResult",
    "LATEST_PIVOT_EVIDENCE_FILENAME",
    "REGISTERED_RESEARCH_STRATEGIES",
    "ResearchDaemonError",
    "evaluate_strategy_on_series",
    "find_latest_admitted_packet_dir",
    "load_daily_close_series_from_packet",
    "load_latest_pivot_assessment",
    "run_after_hours_research",
]
