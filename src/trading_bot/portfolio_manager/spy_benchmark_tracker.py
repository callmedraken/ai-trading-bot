"""Cash-flow-aware Portfolio Manager vs. SPY Buy-and-Hold comparison tracker.

Pure, deterministic ``Decimal`` accounting that answers:
"If every dollar deployed into Portfolio Manager had instead been used to buy
and hold SPY at the same session price, what would it be worth today?"

Also provides a shared Robinhood MCP observation SPY quote extractor supporting
both the live ``arch152-pm-shadow-account-scope-observation/v1``
(``market_quote_payloads`` / ``quote_payloads``) and legacy ``quotes`` schemas.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Context, Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Final

from trading_bot.portfolio_manager.autonomous_runtime import EquityCurvePoint
from trading_bot.portfolio_manager.gui_preferences import resolve_data_dirs
from trading_bot.portfolio_manager.models import canonical_decimal

_FIXED_DECIMAL_CONTEXT: Final[Context] = Context(prec=28, rounding=ROUND_HALF_UP)
_ZERO: Final[Decimal] = Decimal("0")
_ONE: Final[Decimal] = Decimal("1")
_HUNDRED: Final[Decimal] = Decimal("100")
_CENT: Final[Decimal] = Decimal("0.01")
_MIN_FLOW_USD: Final[Decimal] = Decimal("25.00")
_CASH_FLOW_MIN_RATIO: Final[Decimal] = Decimal("0.15")
_EQUITY_ONLY_FLOW_MIN_RATIO: Final[Decimal] = Decimal("0.20")
_MARKET_DRIFT_TOLERANCE_RATIO: Final[Decimal] = Decimal("0.08")
_MARKET_DRIFT_TOLERANCE_USD: Final[Decimal] = Decimal("5.00")


def _positive_decimal(raw: object) -> Decimal | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = Decimal(str(raw))
    except InvalidOperation:
        return None
    return val if val.is_finite() and val > _ZERO else None


def extract_spy_price_from_observation_payload(
    payload: Mapping[str, object],
) -> Decimal | None:
    """Extract a positive SPY price from a decoded observation payload."""
    # 1. Live Robinhood MCP observation format: market_quote_payloads / quote_payloads
    for list_key in ("market_quote_payloads", "quote_payloads"):
        blocks = payload.get(list_key)
        if not isinstance(blocks, list):
            continue
        for block in blocks:
            if not isinstance(block, Mapping):
                continue
            data = block.get("data")
            results = data.get("results") if isinstance(data, Mapping) else None
            if not isinstance(results, list):
                results = (
                    block.get("results")
                    if isinstance(block.get("results"), list)
                    else None
                )
            if not isinstance(results, list):
                continue
            for entry in results:
                if not isinstance(entry, Mapping):
                    continue
                quote = entry.get("quote")
                close_obj = entry.get("close")
                sym = ""
                if isinstance(quote, Mapping) and quote.get("symbol"):
                    sym = str(quote.get("symbol", "")).upper()
                elif isinstance(close_obj, Mapping) and close_obj.get("symbol"):
                    sym = str(close_obj.get("symbol", "")).upper()
                elif entry.get("symbol"):
                    sym = str(entry.get("symbol", "")).upper()
                if sym != "SPY":
                    continue
                if isinstance(quote, Mapping):
                    for key in (
                        "last_trade_price",
                        "last_non_reg_trade_price",
                        "last_extended_hours_trade_price",
                        "adjusted_previous_close",
                        "previous_close",
                        "ask_price",
                        "bid_price",
                    ):
                        dec = _positive_decimal(quote.get(key))
                        if dec is not None:
                            return dec
                if isinstance(close_obj, Mapping):
                    dec = _positive_decimal(close_obj.get("price"))
                    if dec is not None:
                        return dec
                for key in ("last_trade_price", "price", "bid_price", "ask_price"):
                    dec = _positive_decimal(entry.get(key))
                    if dec is not None:
                        return dec

    # 2. Legacy / simplified test observation format: payload["quotes"]
    quotes = payload.get("quotes")
    if isinstance(quotes, Mapping):
        raw = quotes.get("SPY")
        if isinstance(raw, Mapping):
            for key in ("last_trade_price", "price", "bid_price", "ask_price"):
                dec = _positive_decimal(raw.get(key))
                if dec is not None:
                    return dec
        else:
            dec = _positive_decimal(raw)
            if dec is not None:
                return dec
    elif isinstance(quotes, list):
        for item in quotes:
            if not isinstance(item, Mapping):
                continue
            if str(item.get("symbol", "")).upper() != "SPY":
                continue
            for key in ("last_trade_price", "price", "bid_price", "ask_price"):
                dec = _positive_decimal(item.get(key))
                if dec is not None:
                    return dec
    return None


def extract_spy_benchmark_price(observation_file: str | Path) -> Decimal | None:
    """Extract a positive SPY quote price from an observation JSON file."""
    path = Path(observation_file)
    if not path.exists() or not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, Mapping):
        return None
    return extract_spy_price_from_observation_payload(payload)


@dataclass(frozen=True, slots=True)
class SpyBenchmarkPoint:
    """One session's comparison of Portfolio Manager vs. virtual SPY Buy-and-Hold."""

    observed_at_utc: datetime
    session_date: date
    portfolio_equity: Decimal
    spy_price: Decimal
    net_contributed_capital: Decimal
    virtual_spy_shares: Decimal
    spy_hold_value: Decimal
    portfolio_return_pct: Decimal
    spy_hold_return_pct: Decimal
    dollar_edge_vs_spy: Decimal
    pct_edge_vs_spy: Decimal
    detected_cash_flow: Decimal = _ZERO


@dataclass(frozen=True, slots=True)
class SpyBenchmarkSummary:
    """Full cash-flow-aware comparison series between Portfolio Manager and SPY."""

    points: tuple[SpyBenchmarkPoint, ...]
    latest: SpyBenchmarkPoint
    sessions_compared: int
    total_net_contributed: Decimal
    summary_text: str


def _infer_external_cash_flow(
    prev: EquityCurvePoint,
    curr: EquityCurvePoint,
) -> Decimal:
    """Conservatively infer a net deposit/withdrawal between consecutive snapshots."""
    prev_eq = prev.portfolio_equity
    if prev_eq <= _ZERO:
        return _ZERO
    eq_delta = curr.portfolio_equity - prev_eq
    cash_delta = curr.cash - prev.cash
    abs_eq = abs(eq_delta)
    if abs_eq < _MIN_FLOW_USD:
        return _ZERO

    # Case 1: Cash and equity moved in the same direction by a deposit/withdrawal size,
    # and the difference between eq_delta and cash_delta is within normal market drift.
    same_sign = (eq_delta > _ZERO and cash_delta > _ZERO) or (
        eq_delta < _ZERO and cash_delta < _ZERO
    )
    if same_sign and abs(cash_delta) >= _MIN_FLOW_USD:
        cash_ratio = abs(cash_delta) / prev_eq
        market_tol = max(
            _MARKET_DRIFT_TOLERANCE_USD, _MARKET_DRIFT_TOLERANCE_RATIO * prev_eq
        )
        if (
            cash_ratio >= _CASH_FLOW_MIN_RATIO
            and abs(eq_delta - cash_delta) <= market_tol
        ):
            return cash_delta

    # Case 2: Large equity jump (>= 20% and >= $25) where cash was immediately deployed
    # into ETFs before the snapshot was recorded.
    if (abs_eq / prev_eq) >= _EQUITY_ONLY_FLOW_MIN_RATIO:
        return eq_delta

    return _ZERO


def _format_summary_text(latest: SpyBenchmarkPoint, sessions_compared: int) -> str:
    with localcontext(_FIXED_DECIMAL_CONTEXT):
        pm_val = latest.portfolio_equity.quantize(_CENT)
        spy_val = latest.spy_hold_value.quantize(_CENT)
        edge_val = latest.dollar_edge_vs_spy.quantize(_CENT)
        pm_pct = latest.portfolio_return_pct.quantize(_CENT)
        spy_pct = latest.spy_hold_return_pct.quantize(_CENT)
        edge_pct = latest.pct_edge_vs_spy.quantize(_CENT)
    edge_sign = "+" if edge_val >= _ZERO else "-"
    return (
        f"Portfolio Manager: ${pm_val:,.2f} ({pm_pct:+.2f}%)  |  "
        f"If SPY Buy & Hold: ${spy_val:,.2f} ({spy_pct:+.2f}%)  |  "
        f"Edge vs SPY: {edge_sign}${abs(edge_val):,.2f} ({edge_pct:+.2f}%)  ·  "
        f"{sessions_compared} session(s)"
    )


def compute_spy_benchmark_comparison(
    points: Sequence[EquityCurvePoint],
    *,
    external_cash_flows: Mapping[date, Decimal] | None = None,
    detect_external_cash_flows: bool = True,
) -> SpyBenchmarkSummary | None:
    """Compute a deterministic cash-flow-aware Portfolio Manager vs. SPY-Hold series.

    Returns ``None`` when no persisted point has a valid positive ``SPY`` price.
    """
    spy_points = [
        pt
        for pt in points
        if pt.benchmark_symbol is not None
        and pt.benchmark_symbol.upper() == "SPY"
        and pt.benchmark_close is not None
        and pt.benchmark_close > _ZERO
        and pt.portfolio_equity > _ZERO
    ]
    if not spy_points:
        return None

    results: list[SpyBenchmarkPoint] = []
    with localcontext(_FIXED_DECIMAL_CONTEXT):
        first = spy_points[0]
        assert first.benchmark_close is not None
        net_contributed = first.portfolio_equity
        virtual_spy_shares = net_contributed / first.benchmark_close
        applied_explicit_dates: set[date] = set()

        for idx, pt in enumerate(spy_points):
            assert pt.benchmark_close is not None
            spy_px = pt.benchmark_close
            flow = _ZERO
            if idx > 0:
                prev = spy_points[idx - 1]
                if (
                    external_cash_flows is not None
                    and pt.session_date in external_cash_flows
                    and pt.session_date not in applied_explicit_dates
                ):
                    flow = external_cash_flows[pt.session_date]
                    applied_explicit_dates.add(pt.session_date)
                elif detect_external_cash_flows:
                    flow = _infer_external_cash_flow(prev, pt)

                if flow != _ZERO:
                    net_contributed = max(_CENT, net_contributed + flow)
                    virtual_spy_shares = max(
                        _ZERO, virtual_spy_shares + (flow / spy_px)
                    )

            spy_hold_value = virtual_spy_shares * spy_px
            pm_ret_pct = ((pt.portfolio_equity / net_contributed) - _ONE) * _HUNDRED
            spy_ret_pct = ((spy_hold_value / net_contributed) - _ONE) * _HUNDRED
            dollar_edge = pt.portfolio_equity - spy_hold_value
            pct_edge = pm_ret_pct - spy_ret_pct
            results.append(
                SpyBenchmarkPoint(
                    observed_at_utc=pt.observed_at_utc,
                    session_date=pt.session_date,
                    portfolio_equity=pt.portfolio_equity,
                    spy_price=spy_px,
                    net_contributed_capital=net_contributed,
                    virtual_spy_shares=virtual_spy_shares,
                    spy_hold_value=spy_hold_value,
                    portfolio_return_pct=pm_ret_pct,
                    spy_hold_return_pct=spy_ret_pct,
                    dollar_edge_vs_spy=dollar_edge,
                    pct_edge_vs_spy=pct_edge,
                    detected_cash_flow=flow,
                )
            )

    latest = results[-1]
    return SpyBenchmarkSummary(
        points=tuple(results),
        latest=latest,
        sessions_compared=len(results),
        total_net_contributed=latest.net_contributed_capital,
        summary_text=_format_summary_text(latest, len(results)),
    )


def backfill_spy_benchmarks_from_runs(
    data_root: str | Path,
    account_fingerprint: str,
) -> int:
    """Backfill missing SPY benchmark prices in ``equity-curve.sqlite3`` from runs.

    Only updates rows where ``benchmark_symbol IS NULL AND benchmark_close IS NULL``;
    never modifies equity, cash, timestamps, or existing benchmark values.
    Returns the number of rows updated.
    """
    dirs = resolve_data_dirs(data_root)
    db_path = dirs.state_dir / account_fingerprint / "equity-curve.sqlite3"
    if not db_path.exists() or not dirs.runs_dir.exists():
        return 0

    # Index SPY prices by session date (from observed_at) across saved observation JSONs
    price_by_date: dict[str, Decimal] = {}
    for obs_file in sorted(dirs.runs_dir.rglob("*observation*.json")):
        try:
            payload = json.loads(obs_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(payload, Mapping):
            continue
        obs_at = str(payload.get("observed_at", ""))
        day_key = obs_at[:10]
        if len(day_key) != 10:
            continue
        spy_px = extract_spy_price_from_observation_payload(payload)
        if spy_px is not None:
            price_by_date[day_key] = spy_px

    if not price_by_date:
        return 0

    updated = 0
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "SELECT sequence, observed_at_utc, session_date "
            "FROM equity_curve_points "
            "WHERE benchmark_symbol IS NULL AND benchmark_close IS NULL"
        ).fetchall()
        for seq, obs_utc, sess_date in rows:
            obs_day = str(obs_utc)[:10]
            spy_px = price_by_date.get(obs_day) or price_by_date.get(str(sess_date))
            if spy_px is not None:
                conn.execute(
                    "UPDATE equity_curve_points "
                    "SET benchmark_symbol = ?, benchmark_close = ? "
                    "WHERE sequence = ?",
                    ("SPY", canonical_decimal(spy_px), seq),
                )
                updated += 1
        if updated > 0:
            conn.commit()
    finally:
        conn.close()
    return updated


__all__ = [
    "SpyBenchmarkPoint",
    "SpyBenchmarkSummary",
    "backfill_spy_benchmarks_from_runs",
    "compute_spy_benchmark_comparison",
    "extract_spy_benchmark_price",
    "extract_spy_price_from_observation_payload",
]
