"""Architecture 153 cost-aware long-only intraday strategy families (F1-F5).

Implements five economically distinct, strictly causal, long-only intraday
strategy families conforming to ``IntradayStrategyProtocol``:
- F1: Overnight Gap + RVOL Continuation
- F2: Cross-Sectional Intraday Relative-Strength Rotation
- F3: Volatility-Compression Opening-Range Breakout
- F4: Daily-Trend-Aligned Intraday Flush Reversion
- F5: Afternoon Drift / Power-Hour Continuation

Every family supports ``HYBRID``, ``ETF_ONLY``, and ``LARGE_CAP_ONLY`` slices
for side-by-side attribution, deterministic UUID5/SHA-256 identity, and exact
Stage 1 / Stage 2 parity (no randomness, clocks, or look-ahead).
"""

from __future__ import annotations

import hashlib
import json
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
from enum import StrEnum
from typing import Final
from uuid import UUID, uuid5

from trading_bot.experiments.arch153_fast_engine import (
    IntradayEntrySignal,
    IntradayStrategyProtocol,
)
from trading_bot.experiments.arch153_intraday_universe import (
    ARCH153_EQUITY_SYMBOLS,
    ARCH153_ETF_SYMBOLS,
    ARCH153_ROOT_NAMESPACE,
    ARCH153_SYMBOL_TO_INSTRUMENT,
    SparseMinuteBar,
)

ARCH153_STRATEGY_SCHEMA: Final[str] = "arch153-intraday-strategy-spec/v1"
_ZERO: Final[Decimal] = Decimal("0")
_ONE: Final[Decimal] = Decimal("1")
_BPS_DIV: Final[Decimal] = Decimal("10000")


class Arch153StrategyError(ValueError):
    """Fail-closed error in Arch 153 strategy specification or instantiation."""


class StrategyFamily(StrEnum):
    """Closed set of five Architecture 153 intraday strategy families."""

    F1_GAP_RVOL_CONTINUATION = "F1_GAP_RVOL_CONTINUATION"
    F2_RELATIVE_STRENGTH_ROTATION = "F2_RELATIVE_STRENGTH_ROTATION"
    F3_VOL_COMPRESSION_ORB = "F3_VOL_COMPRESSION_ORB"
    F4_TREND_FLUSH_REVERSION = "F4_TREND_FLUSH_REVERSION"
    F5_AFTERNOON_DRIFT = "F5_AFTERNOON_DRIFT"


class UniverseSlice(StrEnum):
    """Instrument slice for side-by-side ETF vs. Large-Cap vs. Hybrid scoring."""

    HYBRID = "HYBRID"
    ETF_ONLY = "ETF_ONLY"
    LARGE_CAP_ONLY = "LARGE_CAP_ONLY"

    def allowed_symbols(self) -> frozenset[str]:
        if self is UniverseSlice.ETF_ONLY:
            return ARCH153_ETF_SYMBOLS
        if self is UniverseSlice.LARGE_CAP_ONLY:
            return ARCH153_EQUITY_SYMBOLS
        return frozenset(ARCH153_SYMBOL_TO_INSTRUMENT.keys())


@dataclass(frozen=True, slots=True)
class Arch153StrategySpec:
    """Immutable, content-addressed specification for one intraday candidate."""

    spec_id: str
    family: StrategyFamily
    universe_slice: UniverseSlice
    params: tuple[tuple[str, str], ...]

    def __post_init__(self) -> None:
        if not isinstance(self.spec_id, str) or not self.spec_id.strip():
            raise Arch153StrategyError("INVALID_SPEC_ID")
        if not isinstance(self.family, StrategyFamily):
            raise Arch153StrategyError("INVALID_STRATEGY_FAMILY")
        if not isinstance(self.universe_slice, UniverseSlice):
            raise Arch153StrategyError("INVALID_UNIVERSE_SLICE")
        keys = [k for k, _ in self.params]
        if len(keys) != len(set(keys)) or keys != sorted(keys):
            raise Arch153StrategyError("PARAMS_MUST_BE_UNIQUE_AND_SORTED")
        for key, val in self.params:
            if not isinstance(key, str) or not key or not isinstance(val, str):
                raise Arch153StrategyError("INVALID_PARAM_ENTRY")

    def param_map(self) -> dict[str, str]:
        return dict(self.params)

    def identity(self) -> tuple[UUID, str]:
        """Return deterministic (UUID5, SHA-256) committing this exact candidate."""
        material = {
            "schema": ARCH153_STRATEGY_SCHEMA,
            "spec_id": self.spec_id,
            "family": self.family.value,
            "universe_slice": self.universe_slice.value,
            "params": [[k, v] for k, v in self.params],
        }
        canonical = json.dumps(
            material, sort_keys=True, separators=(",", ":"), ensure_ascii=True
        )
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        return uuid5(ARCH153_ROOT_NAMESPACE, canonical), digest


def make_strategy_spec(
    *,
    spec_id: str,
    family: StrategyFamily,
    universe_slice: UniverseSlice = UniverseSlice.HYBRID,
    params: Mapping[str, str | int | Decimal],
) -> Arch153StrategySpec:
    """Build a canonical Arch153StrategySpec with sorted stringified params."""
    normalized = tuple(
        sorted(
            (str(k), format(v, "f") if isinstance(v, Decimal) else str(v))
            for k, v in params.items()
        )
    )
    return Arch153StrategySpec(
        spec_id=spec_id,
        family=family,
        universe_slice=universe_slice,
        params=normalized,
    )


def _dec(params: Mapping[str, str], key: str, default: str) -> Decimal:
    return Decimal(params.get(key, default))


def _int(params: Mapping[str, str], key: str, default: int) -> int:
    return int(params.get(key, str(default)))


def _bps_offset(price: Decimal, bps: Decimal) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 28
        return (price * bps) / _BPS_DIV


class _BaseIntradayStrategy:
    """Shared causal per-session state (VWAP, open, prior closes, volume)."""

    def __init__(self, allowed_symbols: frozenset[str]) -> None:
        self._allowed = allowed_symbols
        self._session_date: date | None = None
        self._opens_at: datetime | None = None
        self._closes_at: datetime | None = None

        # Cross-session causal history (completed sessions only).
        self._prior_close: dict[str, Decimal] = {}
        self._prior_close_history: dict[str, deque[Decimal]] = {}
        self._prior_range_history: dict[str, deque[Decimal]] = {}
        self._prior_open_vol_history: dict[str, deque[int]] = {}

        # Current-session rolling state (flushed into prior_* on next session start).
        self._sess_open: dict[str, Decimal] = {}
        self._sess_high: dict[str, Decimal] = {}
        self._sess_low: dict[str, Decimal] = {}
        self._sess_last_close: dict[str, Decimal] = {}
        self._sess_pv: dict[str, Decimal] = {}
        self._sess_vol: dict[str, int] = {}
        self._sess_open_window_vol: dict[str, int] = {}
        self._sess_fired: set[str] = set()

    def _flush_completed_session(self) -> None:
        if self._session_date is None:
            return
        for sym, close_px in self._sess_last_close.items():
            self._prior_close[sym] = close_px
            self._prior_close_history.setdefault(sym, deque(maxlen=30)).append(close_px)
            high_px = self._sess_high.get(sym)
            low_px = self._sess_low.get(sym)
            if high_px is not None and low_px is not None and close_px > _ZERO:
                with localcontext() as ctx:
                    ctx.prec = 28
                    rng_pct = (high_px - low_px) / close_px
                self._prior_range_history.setdefault(sym, deque(maxlen=20)).append(
                    rng_pct
                )
            open_vol = self._sess_open_window_vol.get(sym, 0)
            if open_vol > 0:
                self._prior_open_vol_history.setdefault(sym, deque(maxlen=10)).append(
                    open_vol
                )

    def on_session_start(
        self, session_date: date, opens_at_utc: datetime, closes_at_utc: datetime
    ) -> None:
        self._flush_completed_session()
        self._session_date = session_date
        self._opens_at = opens_at_utc
        self._closes_at = closes_at_utc
        self._sess_open.clear()
        self._sess_high.clear()
        self._sess_low.clear()
        self._sess_last_close.clear()
        self._sess_pv.clear()
        self._sess_vol.clear()
        self._sess_open_window_vol.clear()
        self._sess_fired.clear()

    def _update_session_bars(
        self,
        timestamp_utc: datetime,
        bars_by_symbol: Mapping[str, SparseMinuteBar],
        *,
        open_window_minutes: int = 15,
    ) -> int:
        assert self._opens_at is not None
        elapsed = int((timestamp_utc - self._opens_at) // timedelta(minutes=1))
        for sym, bar in bars_by_symbol.items():
            if sym not in self._sess_open:
                self._sess_open[sym] = bar.open
                self._sess_high[sym] = bar.high
                self._sess_low[sym] = bar.low
            else:
                if bar.high > self._sess_high[sym]:
                    self._sess_high[sym] = bar.high
                if bar.low < self._sess_low[sym]:
                    self._sess_low[sym] = bar.low
            self._sess_last_close[sym] = bar.close
            if bar.volume > 0:
                with localcontext() as ctx:
                    ctx.prec = 28
                    typical = (bar.high + bar.low + bar.close) / Decimal("3")
                    self._sess_pv[sym] = self._sess_pv.get(sym, _ZERO) + (
                        typical * Decimal(bar.volume)
                    )
                self._sess_vol[sym] = self._sess_vol.get(sym, 0) + bar.volume
                if elapsed < open_window_minutes:
                    self._sess_open_window_vol[sym] = (
                        self._sess_open_window_vol.get(sym, 0) + bar.volume
                    )
        return elapsed

    def _session_vwap(self, symbol: str) -> Decimal | None:
        vol = self._sess_vol.get(symbol, 0)
        if vol <= 0:
            return None
        with localcontext() as ctx:
            ctx.prec = 28
            return self._sess_pv[symbol] / Decimal(vol)


class GapRvolContinuationStrategy(_BaseIntradayStrategy):
    """F1: Overnight Gap + Opening Relative-Volume Continuation."""

    def __init__(self, spec: Arch153StrategySpec) -> None:
        super().__init__(spec.universe_slice.allowed_symbols())
        p = spec.param_map()
        self._or_minutes = _int(p, "or_minutes", 10)
        self._entry_end_minutes = _int(p, "entry_end_minutes", 60)
        self._min_gap_pct = _dec(p, "min_gap_pct", "0.008")
        self._min_rvol = _dec(p, "min_rvol", "1.3")
        self._stop_bps = _dec(p, "stop_bps", "60")
        self._target_bps = _dec(p, "target_bps", "140")
        self._trail_bps = _dec(p, "trail_bps", "50")
        self._max_hold = _int(p, "max_hold_minutes", 120)
        self._spy_green_filter = p.get("spy_green_filter", "false").lower() == "true"
        self._max_signals_per_bar = _int(p, "max_signals_per_bar", 2)
        self._or_high: dict[str, Decimal] = {}
        self._or_low: dict[str, Decimal] = {}

    def on_session_start(
        self, session_date: date, opens_at_utc: datetime, closes_at_utc: datetime
    ) -> None:
        super().on_session_start(session_date, opens_at_utc, closes_at_utc)
        self._or_high.clear()
        self._or_low.clear()

    def on_minute(
        self,
        timestamp_utc: datetime,
        bars_by_symbol: Mapping[str, SparseMinuteBar],
        open_symbols: frozenset[str],
    ) -> Sequence[IntradayEntrySignal]:
        elapsed = self._update_session_bars(
            timestamp_utc, bars_by_symbol, open_window_minutes=self._or_minutes
        )
        if elapsed < self._or_minutes:
            for sym, bar in bars_by_symbol.items():
                if sym not in self._or_high or bar.high > self._or_high[sym]:
                    self._or_high[sym] = bar.high
                if sym not in self._or_low or bar.low < self._or_low[sym]:
                    self._or_low[sym] = bar.low
            return ()
        if elapsed > self._entry_end_minutes:
            return ()
        if self._spy_green_filter:
            spy_bar = bars_by_symbol.get("SPY")
            spy_open = self._sess_open.get("SPY")
            if spy_bar is None or spy_open is None or spy_bar.close <= spy_open:
                return ()

        ranked: list[tuple[Decimal, str, IntradayEntrySignal]] = []
        for sym in sorted(bars_by_symbol.keys()):
            if (
                sym not in self._allowed
                or sym in open_symbols
                or sym in self._sess_fired
            ):
                continue
            prev_c = self._prior_close.get(sym)
            sess_o = self._sess_open.get(sym)
            or_hi = self._or_high.get(sym)
            vwap = self._session_vwap(sym)
            if prev_c is None or sess_o is None or or_hi is None or vwap is None:
                continue
            bar = bars_by_symbol[sym]
            with localcontext() as ctx:
                ctx.prec = 28
                gap = (sess_o - prev_c) / prev_c
                if gap < self._min_gap_pct:
                    continue
                prior_vols = self._prior_open_vol_history.get(sym)
                if prior_vols:
                    avg_prior_vol = Decimal(sum(prior_vols)) / Decimal(len(prior_vols))
                    curr_open_vol = Decimal(self._sess_open_window_vol.get(sym, 0))
                    if (
                        avg_prior_vol <= _ZERO
                        or (curr_open_vol / avg_prior_vol) < self._min_rvol
                    ):
                        continue
                if bar.close <= or_hi or bar.close <= vwap:
                    continue
                stop_px = bar.close - _bps_offset(bar.close, self._stop_bps)
                target_px = (
                    bar.close + _bps_offset(bar.close, self._target_bps)
                    if self._target_bps > _ZERO
                    else None
                )
                trail_dist = (
                    _bps_offset(bar.close, self._trail_bps)
                    if self._trail_bps > _ZERO
                    else None
                )
                if stop_px <= _ZERO or stop_px >= bar.close:
                    continue
                sig = IntradayEntrySignal(
                    symbol=sym,
                    signal_timestamp_utc=timestamp_utc,
                    signal_close=bar.close,
                    stop_price=stop_px,
                    target_price=target_px,
                    trail_distance=trail_dist,
                    max_hold_minutes=self._max_hold,
                )
                ranked.append((gap, sym, sig))
        ranked.sort(key=lambda item: (-item[0], item[1]))
        signals: list[IntradayEntrySignal] = []
        for _, sym, sig in ranked[: self._max_signals_per_bar]:
            self._sess_fired.add(sym)
            signals.append(sig)
        return tuple(signals)


class RelativeStrengthRotationStrategy(_BaseIntradayStrategy):
    """F2: Cross-Sectional Intraday Relative-Strength Rotation."""

    def __init__(self, spec: Arch153StrategySpec) -> None:
        super().__init__(spec.universe_slice.allowed_symbols())
        p = spec.param_map()
        self._warmup_minutes = _int(p, "warmup_minutes", 30)
        self._entry_end_minutes = _int(p, "entry_end_minutes", 210)
        self._min_excess_ret = _dec(p, "min_excess_return", "0.006")
        self._stop_bps = _dec(p, "stop_bps", "70")
        self._target_bps = _dec(p, "target_bps", "160")
        self._trail_bps = _dec(p, "trail_bps", "60")
        self._max_hold = _int(p, "max_hold_minutes", 180)
        self._rebalance_step = _int(p, "rebalance_step_minutes", 15)

    def on_minute(
        self,
        timestamp_utc: datetime,
        bars_by_symbol: Mapping[str, SparseMinuteBar],
        open_symbols: frozenset[str],
    ) -> Sequence[IntradayEntrySignal]:
        elapsed = self._update_session_bars(timestamp_utc, bars_by_symbol)
        if (
            elapsed < self._warmup_minutes
            or elapsed > self._entry_end_minutes
            or (elapsed - self._warmup_minutes) % self._rebalance_step != 0
        ):
            return ()

        # Compute benchmark session return (SPY if present, else median of observed).
        returns: dict[str, Decimal] = {}
        with localcontext() as ctx:
            ctx.prec = 28
            for sym, bar in bars_by_symbol.items():
                sess_o = self._sess_open.get(sym)
                if sess_o is not None and sess_o > _ZERO:
                    returns[sym] = (bar.close - sess_o) / sess_o
            if not returns:
                return ()
            if "SPY" in returns:
                bench_ret = returns["SPY"]
            else:
                vals = sorted(returns.values())
                bench_ret = vals[len(vals) // 2]

        ranked: list[tuple[Decimal, str, IntradayEntrySignal]] = []
        for sym in sorted(bars_by_symbol.keys()):
            if (
                sym not in self._allowed
                or sym in open_symbols
                or sym in self._sess_fired
            ):
                continue
            ret = returns.get(sym)
            vwap = self._session_vwap(sym)
            if ret is None or vwap is None:
                continue
            bar = bars_by_symbol[sym]
            with localcontext() as ctx:
                ctx.prec = 28
                excess = ret - bench_ret
                if excess < self._min_excess_ret or bar.close <= vwap:
                    continue
                if bar.close < bar.open:
                    continue
                stop_px = bar.close - _bps_offset(bar.close, self._stop_bps)
                target_px = bar.close + _bps_offset(bar.close, self._target_bps)
                trail_dist = _bps_offset(bar.close, self._trail_bps)
                if stop_px <= _ZERO or stop_px >= bar.close:
                    continue
                sig = IntradayEntrySignal(
                    symbol=sym,
                    signal_timestamp_utc=timestamp_utc,
                    signal_close=bar.close,
                    stop_price=stop_px,
                    target_price=target_px,
                    trail_distance=trail_dist,
                    max_hold_minutes=self._max_hold,
                )
                ranked.append((excess, sym, sig))
        ranked.sort(key=lambda item: (-item[0], item[1]))
        signals: list[IntradayEntrySignal] = []
        for _, sym, sig in ranked[:2]:
            self._sess_fired.add(sym)
            signals.append(sig)
        return tuple(signals)


class VolCompressionOrbStrategy(_BaseIntradayStrategy):
    """F3: Volatility-Compression Opening-Range Breakout."""

    def __init__(self, spec: Arch153StrategySpec) -> None:
        super().__init__(spec.universe_slice.allowed_symbols())
        p = spec.param_map()
        self._or_minutes = _int(p, "or_minutes", 15)
        self._entry_end_minutes = _int(p, "entry_end_minutes", 150)
        self._max_compression = _dec(p, "max_compression_ratio", "0.55")
        self._min_vol_mult = _dec(p, "min_bar_vol_mult", "1.2")
        self._min_stop_bps = _dec(p, "min_stop_bps", "45")
        self._reward_risk = _dec(p, "reward_risk_mult", "2.2")
        self._trail_bps = _dec(p, "trail_bps", "55")
        self._max_hold = _int(p, "max_hold_minutes", 150)
        self._or_high: dict[str, Decimal] = {}
        self._or_low: dict[str, Decimal] = {}
        self._or_bar_vol_sum: dict[str, int] = {}
        self._or_bar_count: dict[str, int] = {}

    def on_session_start(
        self, session_date: date, opens_at_utc: datetime, closes_at_utc: datetime
    ) -> None:
        super().on_session_start(session_date, opens_at_utc, closes_at_utc)
        self._or_high.clear()
        self._or_low.clear()
        self._or_bar_vol_sum.clear()
        self._or_bar_count.clear()

    def on_minute(
        self,
        timestamp_utc: datetime,
        bars_by_symbol: Mapping[str, SparseMinuteBar],
        open_symbols: frozenset[str],
    ) -> Sequence[IntradayEntrySignal]:
        elapsed = self._update_session_bars(
            timestamp_utc, bars_by_symbol, open_window_minutes=self._or_minutes
        )
        if elapsed < self._or_minutes:
            for sym, bar in bars_by_symbol.items():
                if sym not in self._or_high or bar.high > self._or_high[sym]:
                    self._or_high[sym] = bar.high
                if sym not in self._or_low or bar.low < self._or_low[sym]:
                    self._or_low[sym] = bar.low
                self._or_bar_vol_sum[sym] = (
                    self._or_bar_vol_sum.get(sym, 0) + bar.volume
                )
                self._or_bar_count[sym] = self._or_bar_count.get(sym, 0) + 1
            return ()
        if elapsed > self._entry_end_minutes:
            return ()

        ranked: list[tuple[Decimal, str, IntradayEntrySignal]] = []
        for sym in sorted(bars_by_symbol.keys()):
            if (
                sym not in self._allowed
                or sym in open_symbols
                or sym in self._sess_fired
            ):
                continue
            or_hi = self._or_high.get(sym)
            or_lo = self._or_low.get(sym)
            vwap = self._session_vwap(sym)
            if or_hi is None or or_lo is None or vwap is None or or_hi <= or_lo:
                continue
            bar = bars_by_symbol[sym]
            if bar.close <= or_hi or bar.close <= vwap:
                continue
            with localcontext() as ctx:
                ctx.prec = 28
                or_width_pct = (or_hi - or_lo) / bar.close
                prior_ranges = self._prior_range_history.get(sym)
                if prior_ranges:
                    avg_range = sum(prior_ranges, _ZERO) / Decimal(len(prior_ranges))
                    if (
                        avg_range > _ZERO
                        and (or_width_pct / avg_range) > self._max_compression
                    ):
                        continue
                or_cnt = self._or_bar_count.get(sym, 0)
                if or_cnt > 0:
                    avg_or_vol = Decimal(self._or_bar_vol_sum.get(sym, 0)) / Decimal(
                        or_cnt
                    )
                    if avg_or_vol > _ZERO and Decimal(bar.volume) < (
                        avg_or_vol * self._min_vol_mult
                    ):
                        continue
                min_stop_dist = _bps_offset(bar.close, self._min_stop_bps)
                or_mid = (or_hi + or_lo) / Decimal("2")
                stop_dist = max(bar.close - or_mid, min_stop_dist)
                stop_px = bar.close - stop_dist
                target_px = bar.close + (stop_dist * self._reward_risk)
                trail_dist = _bps_offset(bar.close, self._trail_bps)
                if stop_px <= _ZERO or stop_px >= bar.close:
                    continue
                breakout_strength = (bar.close - or_hi) / bar.close
                sig = IntradayEntrySignal(
                    symbol=sym,
                    signal_timestamp_utc=timestamp_utc,
                    signal_close=bar.close,
                    stop_price=stop_px,
                    target_price=target_px,
                    trail_distance=trail_dist,
                    max_hold_minutes=self._max_hold,
                )
                ranked.append((breakout_strength, sym, sig))
        ranked.sort(key=lambda item: (-item[0], item[1]))
        signals: list[IntradayEntrySignal] = []
        for _, sym, sig in ranked[:2]:
            self._sess_fired.add(sym)
            signals.append(sig)
        return tuple(signals)


class TrendAlignedFlushReversionStrategy(_BaseIntradayStrategy):
    """F4: Daily-Trend-Aligned Intraday Flush Reversion."""

    def __init__(self, spec: Arch153StrategySpec) -> None:
        super().__init__(spec.universe_slice.allowed_symbols())
        p = spec.param_map()
        self._trend_sessions = _int(p, "trend_sessions", 10)
        self._start_minutes = _int(p, "start_minutes", 20)
        self._entry_end_minutes = _int(p, "entry_end_minutes", 240)
        self._min_flush_pct = _dec(p, "min_flush_pct", "0.008")
        self._min_target_bps = _dec(p, "min_target_bps", "75")
        self._stop_buffer_bps = _dec(p, "stop_buffer_bps", "35")
        self._max_hold = _int(p, "max_hold_minutes", 90)
        self._flush_low: dict[str, Decimal] = {}

    def on_session_start(
        self, session_date: date, opens_at_utc: datetime, closes_at_utc: datetime
    ) -> None:
        super().on_session_start(session_date, opens_at_utc, closes_at_utc)
        self._flush_low.clear()

    def on_minute(
        self,
        timestamp_utc: datetime,
        bars_by_symbol: Mapping[str, SparseMinuteBar],
        open_symbols: frozenset[str],
    ) -> Sequence[IntradayEntrySignal]:
        elapsed = self._update_session_bars(timestamp_utc, bars_by_symbol)
        if elapsed < self._start_minutes or elapsed > self._entry_end_minutes:
            return ()

        ranked: list[tuple[Decimal, str, IntradayEntrySignal]] = []
        for sym in sorted(bars_by_symbol.keys()):
            if (
                sym not in self._allowed
                or sym in open_symbols
                or sym in self._sess_fired
            ):
                continue
            vwap = self._session_vwap(sym)
            if vwap is None or vwap <= _ZERO:
                continue
            bar = bars_by_symbol[sym]
            with localcontext() as ctx:
                ctx.prec = 28
                # Causal daily-trend filter when sufficient history exists.
                hist = self._prior_close_history.get(sym)
                if hist and len(hist) >= self._trend_sessions:
                    recent = list(hist)[-self._trend_sessions :]
                    sma = sum(recent, _ZERO) / Decimal(len(recent))
                    if recent[-1] < sma:
                        continue
                flush_depth = (vwap - bar.low) / vwap
                if flush_depth >= self._min_flush_pct:
                    prev_fl = self._flush_low.get(sym)
                    self._flush_low[sym] = (
                        bar.low if prev_fl is None else min(prev_fl, bar.low)
                    )
                fl_low = self._flush_low.get(sym)
                if fl_low is None:
                    continue
                # Reversal confirmation: bullish bar reclaiming above flush low,
                # still leaving enough room to VWAP (or min_target_bps).
                if bar.close <= bar.open or bar.close <= fl_low:
                    continue
                stop_px = fl_low - _bps_offset(bar.close, self._stop_buffer_bps)
                min_target = bar.close + _bps_offset(bar.close, self._min_target_bps)
                target_px = max(vwap, min_target)
                if stop_px <= _ZERO or stop_px >= bar.close or target_px <= bar.close:
                    continue
                score = (vwap - fl_low) / vwap
                sig = IntradayEntrySignal(
                    symbol=sym,
                    signal_timestamp_utc=timestamp_utc,
                    signal_close=bar.close,
                    stop_price=stop_px,
                    target_price=target_px,
                    trail_distance=None,
                    max_hold_minutes=self._max_hold,
                )
                ranked.append((score, sym, sig))
        ranked.sort(key=lambda item: (-item[0], item[1]))
        signals: list[IntradayEntrySignal] = []
        for _, sym, sig in ranked[:2]:
            self._sess_fired.add(sym)
            signals.append(sig)
        return tuple(signals)


class AfternoonDriftStrategy(_BaseIntradayStrategy):
    """F5: Afternoon Drift / Power-Hour Continuation (early-close aware)."""

    def __init__(self, spec: Arch153StrategySpec) -> None:
        super().__init__(spec.universe_slice.allowed_symbols())
        p = spec.param_map()
        self._window_before_close_start = _int(p, "window_before_close_start", 150)
        self._window_before_close_end = _int(p, "window_before_close_end", 35)
        self._min_session_gain = _dec(p, "min_session_gain", "0.008")
        self._lookback_bars = _int(p, "consolidation_lookback_bars", 45)
        self._stop_bps = _dec(p, "stop_bps", "55")
        self._trail_bps = _dec(p, "trail_bps", "45")
        self._max_hold = _int(p, "max_hold_minutes", 140)
        self._recent_highs: dict[str, deque[Decimal]] = {}

    def on_session_start(
        self, session_date: date, opens_at_utc: datetime, closes_at_utc: datetime
    ) -> None:
        super().on_session_start(session_date, opens_at_utc, closes_at_utc)
        self._recent_highs.clear()

    def on_minute(
        self,
        timestamp_utc: datetime,
        bars_by_symbol: Mapping[str, SparseMinuteBar],
        open_symbols: frozenset[str],
    ) -> Sequence[IntradayEntrySignal]:
        self._update_session_bars(timestamp_utc, bars_by_symbol)
        assert self._closes_at is not None
        mins_to_close = int((self._closes_at - timestamp_utc) // timedelta(minutes=1))

        # Capture prior consolidation highs before updating with current bar.
        prior_consol_high: dict[str, Decimal] = {}
        for sym, bar in bars_by_symbol.items():
            hist = self._recent_highs.setdefault(sym, deque(maxlen=self._lookback_bars))
            if len(hist) >= min(10, self._lookback_bars):
                prior_consol_high[sym] = max(hist)
            hist.append(bar.high)

        if not (
            self._window_before_close_end
            <= mins_to_close
            <= self._window_before_close_start
        ):
            return ()

        ranked: list[tuple[Decimal, str, IntradayEntrySignal]] = []
        for sym in sorted(bars_by_symbol.keys()):
            if (
                sym not in self._allowed
                or sym in open_symbols
                or sym in self._sess_fired
            ):
                continue
            sess_o = self._sess_open.get(sym)
            vwap = self._session_vwap(sym)
            c_hi = prior_consol_high.get(sym)
            if sess_o is None or vwap is None or c_hi is None or sess_o <= _ZERO:
                continue
            bar = bars_by_symbol[sym]
            with localcontext() as ctx:
                ctx.prec = 28
                gain = (bar.close - sess_o) / sess_o
                if (
                    gain < self._min_session_gain
                    or bar.close <= vwap
                    or bar.close <= c_hi
                ):
                    continue
                stop_px = bar.close - _bps_offset(bar.close, self._stop_bps)
                trail_dist = _bps_offset(bar.close, self._trail_bps)
                if stop_px <= _ZERO or stop_px >= bar.close:
                    continue
                sig = IntradayEntrySignal(
                    symbol=sym,
                    signal_timestamp_utc=timestamp_utc,
                    signal_close=bar.close,
                    stop_price=stop_px,
                    target_price=None,
                    trail_distance=trail_dist,
                    max_hold_minutes=self._max_hold,
                )
                ranked.append((gain, sym, sig))
        ranked.sort(key=lambda item: (-item[0], item[1]))
        signals: list[IntradayEntrySignal] = []
        for _, sym, sig in ranked[:2]:
            self._sess_fired.add(sym)
            signals.append(sig)
        return tuple(signals)


def instantiate_strategy(spec: Arch153StrategySpec) -> IntradayStrategyProtocol:
    """Instantiate a fresh stateful causal strategy for the given spec."""
    if spec.family is StrategyFamily.F1_GAP_RVOL_CONTINUATION:
        return GapRvolContinuationStrategy(spec)
    if spec.family is StrategyFamily.F2_RELATIVE_STRENGTH_ROTATION:
        return RelativeStrengthRotationStrategy(spec)
    if spec.family is StrategyFamily.F3_VOL_COMPRESSION_ORB:
        return VolCompressionOrbStrategy(spec)
    if spec.family is StrategyFamily.F4_TREND_FLUSH_REVERSION:
        return TrendAlignedFlushReversionStrategy(spec)
    if spec.family is StrategyFamily.F5_AFTERNOON_DRIFT:
        return AfternoonDriftStrategy(spec)
    raise Arch153StrategyError(f"UNSUPPORTED_FAMILY:{spec.family}")


def default_generation1_specs() -> tuple[Arch153StrategySpec, ...]:
    """Return the bounded 15-candidate Generation 1 grid across F1-F5."""
    specs: list[Arch153StrategySpec] = []
    # F1: 3 variants (Hybrid, Large-Cap, ETF-only)
    for tag, sl, gap, stop_b, tgt_b in (
        ("f1_hybrid_base", UniverseSlice.HYBRID, "0.008", "60", "140"),
        ("f1_largecap_wide", UniverseSlice.LARGE_CAP_ONLY, "0.012", "80", "180"),
        ("f1_etf_base", UniverseSlice.ETF_ONLY, "0.006", "50", "120"),
    ):
        specs.append(
            make_strategy_spec(
                spec_id=tag,
                family=StrategyFamily.F1_GAP_RVOL_CONTINUATION,
                universe_slice=sl,
                params={
                    "or_minutes": 10,
                    "entry_end_minutes": 60,
                    "min_gap_pct": gap,
                    "min_rvol": "1.3",
                    "stop_bps": stop_b,
                    "target_bps": tgt_b,
                    "trail_bps": "50",
                    "max_hold_minutes": 120,
                },
            )
        )
    # F2: 3 variants
    for tag, sl, exc, stop_b, tgt_b in (
        ("f2_hybrid_rs", UniverseSlice.HYBRID, "0.006", "70", "160"),
        ("f2_largecap_rs", UniverseSlice.LARGE_CAP_ONLY, "0.010", "85", "200"),
        ("f2_etf_rs", UniverseSlice.ETF_ONLY, "0.004", "55", "130"),
    ):
        specs.append(
            make_strategy_spec(
                spec_id=tag,
                family=StrategyFamily.F2_RELATIVE_STRENGTH_ROTATION,
                universe_slice=sl,
                params={
                    "warmup_minutes": 30,
                    "entry_end_minutes": 210,
                    "min_excess_return": exc,
                    "stop_bps": stop_b,
                    "target_bps": tgt_b,
                    "trail_bps": "60",
                    "max_hold_minutes": 180,
                    "rebalance_step_minutes": 15,
                },
            )
        )
    # F3: 3 variants
    for tag, sl, or_m, comp in (
        ("f3_hybrid_orb15", UniverseSlice.HYBRID, 15, "0.55"),
        ("f3_largecap_orb15", UniverseSlice.LARGE_CAP_ONLY, 15, "0.60"),
        ("f3_etf_orb30", UniverseSlice.ETF_ONLY, 30, "0.65"),
    ):
        specs.append(
            make_strategy_spec(
                spec_id=tag,
                family=StrategyFamily.F3_VOL_COMPRESSION_ORB,
                universe_slice=sl,
                params={
                    "or_minutes": or_m,
                    "entry_end_minutes": 150,
                    "max_compression_ratio": comp,
                    "min_bar_vol_mult": "1.2",
                    "min_stop_bps": "45",
                    "reward_risk_mult": "2.2",
                    "trail_bps": "55",
                    "max_hold_minutes": 150,
                },
            )
        )
    # F4: 3 variants
    for tag, sl, flush, tgt_b in (
        ("f4_hybrid_flush", UniverseSlice.HYBRID, "0.008", "80"),
        ("f4_largecap_flush", UniverseSlice.LARGE_CAP_ONLY, "0.012", "100"),
        ("f4_etf_flush", UniverseSlice.ETF_ONLY, "0.006", "65"),
    ):
        specs.append(
            make_strategy_spec(
                spec_id=tag,
                family=StrategyFamily.F4_TREND_FLUSH_REVERSION,
                universe_slice=sl,
                params={
                    "trend_sessions": 10,
                    "start_minutes": 20,
                    "entry_end_minutes": 240,
                    "min_flush_pct": flush,
                    "min_target_bps": tgt_b,
                    "stop_buffer_bps": "35",
                    "max_hold_minutes": 90,
                },
            )
        )
    # F5: 3 variants
    for tag, sl, gain, stop_b in (
        ("f5_hybrid_drift", UniverseSlice.HYBRID, "0.008", "55"),
        ("f5_largecap_drift", UniverseSlice.LARGE_CAP_ONLY, "0.012", "70"),
        ("f5_etf_drift", UniverseSlice.ETF_ONLY, "0.005", "45"),
    ):
        specs.append(
            make_strategy_spec(
                spec_id=tag,
                family=StrategyFamily.F5_AFTERNOON_DRIFT,
                universe_slice=sl,
                params={
                    "window_before_close_start": 150,
                    "window_before_close_end": 35,
                    "min_session_gain": gain,
                    "consolidation_lookback_bars": 45,
                    "stop_bps": stop_b,
                    "trail_bps": "45",
                    "max_hold_minutes": 140,
                },
            )
        )
    return tuple(specs)


def frozen_g2_f1_lc_eod_spec() -> Arch153StrategySpec:
    """Return the frozen Generation 2 lead survivor (``g2_f1_lc_eod``).

    2016-2023 development summary (STRESS 5 bps/fill, 88 cumulative trials):
    +81.55% net return, 4.06% max DD, 197 round trips, 56.9% win rate,
    2.06 profit factor, +1.28 Sharpe, 0.93 DSR, 5/5 positive walk-forward folds.
    """
    return make_strategy_spec(
        spec_id="g2_f1_lc_eod",
        family=StrategyFamily.F1_GAP_RVOL_CONTINUATION,
        universe_slice=UniverseSlice.LARGE_CAP_ONLY,
        params={
            "or_minutes": 15,
            "entry_end_minutes": 60,
            "min_gap_pct": "0.015",
            "min_rvol": "1.5",
            "stop_bps": "180",
            "target_bps": "0",
            "trail_bps": "0",
            "max_hold_minutes": 360,
            "spy_green_filter": "true",
            "max_signals_per_bar": 1,
        },
    )
