"""Architecture 153 two-stage deterministic intraday backtest & parity engine.

Implements:
- Stage 1 (``run_fast_intraday_simulation``): high-throughput float64 multi-symbol
  intraday screening engine supporting ``LIMITED_MARGIN_NO_PDT`` cash-bounded
  sequential recycling, ``ZERO`` / ``BASE`` (2 bps) / ``STRESS`` (5 bps) adverse
  fill costs, Robinhood marketable-limit entry collar fillability (unfilled
  entries expire without chasing), conservative stop-before-target resolution,
  monotonic trailing stops, daily loss circuit breaker, NYSE early-close-aware
  mandatory flat-by-close liquidation, and side-by-side ETF vs. Large-Cap
  attribution.
- Stage 2 (``run_decimal_parity_simulation`` & ``verify_stage_parity``): exact
  fixed-precision ``Decimal`` (``localcontext(prec=28)``) event-driven verifier
  proving trade-for-trade and equity parity with Stage 1.

Source-only: performs zero network, credential, provider, or broker calls.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
from enum import StrEnum
from typing import Final, Protocol
from zoneinfo import ZoneInfo

from trading_bot.experiments.arch150_intraday_data import (
    HistoricalIntradaySessionAuthority,
    published_session_authority,
)
from trading_bot.experiments.arch153_intraday_universe import (
    ARCH153_SYMBOL_TO_INSTRUMENT,
    AssetClass,
    SparseMinuteBar,
    assert_development_session_date,
)

_BPS_DIVISOR_DEC: Final[Decimal] = Decimal("10000")
_HUNDRED_DEC: Final[Decimal] = Decimal("100")
_ZERO_DEC: Final[Decimal] = Decimal("0")
_ONE_DEC: Final[Decimal] = Decimal("1")
_NEW_YORK: Final[ZoneInfo] = ZoneInfo("America/New_York")


class Arch153EngineError(RuntimeError):
    """Fail-closed error in Arch 153 intraday simulation or parity verification."""


class CostCase(StrEnum):
    """Adverse per-fill cost scenarios (in basis points per fill)."""

    ZERO = "ZERO"
    BASE = "BASE"
    STRESS = "STRESS"

    @property
    def bps_per_fill(self) -> Decimal:
        if self is CostCase.ZERO:
            return Decimal("0")
        if self is CostCase.BASE:
            return Decimal("2")
        return Decimal("5")


class ExitReason(StrEnum):
    """Closed set of deterministic intraday position exit reasons."""

    STOP_GAP = "STOP_GAP"
    STOP_TOUCH = "STOP_TOUCH"
    TARGET_TOUCH = "TARGET_TOUCH"
    MAX_HOLD = "MAX_HOLD"
    EOD_FLAT = "EOD_FLAT"


@dataclass(frozen=True, slots=True)
class IntradayExecutionPolicy:
    """Frozen execution and risk parameters for Arch 153 simulation."""

    initial_equity: Decimal = Decimal("100000")
    max_concurrent_positions: int = 2
    position_fraction: Decimal = Decimal("0.50")
    earliest_entry_minutes_after_open: int = 5
    entry_cutoff_minutes_before_close: int = 30
    mandatory_flat_minutes_before_close: int = 15
    entry_limit_collar_bps: Decimal = Decimal("5")
    max_trades_per_session: int = 4
    daily_loss_breaker_pct: Decimal = Decimal("2.0")

    def __post_init__(self) -> None:
        if (
            not isinstance(self.initial_equity, Decimal)
            or not self.initial_equity.is_finite()
            or self.initial_equity <= _ZERO_DEC
        ):
            raise Arch153EngineError("INVALID_INITIAL_EQUITY")
        if type(self.max_concurrent_positions) is not int or not (
            1 <= self.max_concurrent_positions <= 10
        ):
            raise Arch153EngineError("INVALID_MAX_CONCURRENT_POSITIONS")
        if (
            not isinstance(self.position_fraction, Decimal)
            or not self.position_fraction.is_finite()
            or self.position_fraction <= _ZERO_DEC
            or self.position_fraction > _ONE_DEC
        ):
            raise Arch153EngineError("INVALID_POSITION_FRACTION")
        with localcontext() as ctx:
            ctx.prec = 28
            if (
                Decimal(self.max_concurrent_positions) * self.position_fraction
                > _ONE_DEC
            ):
                raise Arch153EngineError("UNLEVERAGED_GROSS_EXPOSURE_EXCEEDED")
        if (
            type(self.earliest_entry_minutes_after_open) is not int
            or self.earliest_entry_minutes_after_open < 1
        ):
            raise Arch153EngineError("INVALID_EARLIEST_ENTRY_OFFSET")
        if (
            type(self.entry_cutoff_minutes_before_close) is not int
            or type(self.mandatory_flat_minutes_before_close) is not int
            or self.mandatory_flat_minutes_before_close < 1
            or self.entry_cutoff_minutes_before_close
            <= self.mandatory_flat_minutes_before_close
        ):
            raise Arch153EngineError("INVALID_CLOSE_CUTOFF_WINDOWS")
        if (
            not isinstance(self.entry_limit_collar_bps, Decimal)
            or not self.entry_limit_collar_bps.is_finite()
            or self.entry_limit_collar_bps < _ZERO_DEC
        ):
            raise Arch153EngineError("INVALID_ENTRY_LIMIT_COLLAR_BPS")
        if type(self.max_trades_per_session) is not int or not (
            1 <= self.max_trades_per_session <= 20
        ):
            raise Arch153EngineError("INVALID_MAX_TRADES_PER_SESSION")
        if (
            not isinstance(self.daily_loss_breaker_pct, Decimal)
            or not self.daily_loss_breaker_pct.is_finite()
            or self.daily_loss_breaker_pct <= _ZERO_DEC
            or self.daily_loss_breaker_pct > Decimal("50")
        ):
            raise Arch153EngineError("INVALID_DAILY_LOSS_BREAKER_PCT")


@dataclass(frozen=True, slots=True)
class IntradayEntrySignal:
    """Causal long-only entry signal emitted on a completed 1-minute bar."""

    symbol: str
    signal_timestamp_utc: datetime
    signal_close: Decimal
    stop_price: Decimal
    target_price: Decimal | None
    trail_distance: Decimal | None
    max_hold_minutes: int

    def __post_init__(self) -> None:
        if self.symbol not in ARCH153_SYMBOL_TO_INSTRUMENT:
            raise Arch153EngineError(f"UNKNOWN_SIGNAL_SYMBOL:{self.symbol}")
        if self.signal_close <= _ZERO_DEC or self.stop_price <= _ZERO_DEC:
            raise Arch153EngineError("INVALID_SIGNAL_PRICE")
        if self.stop_price >= self.signal_close:
            raise Arch153EngineError("STOP_MUST_BE_BELOW_SIGNAL_CLOSE")
        if self.target_price is not None and self.target_price <= self.signal_close:
            raise Arch153EngineError("TARGET_MUST_BE_ABOVE_SIGNAL_CLOSE")
        if self.trail_distance is not None and self.trail_distance <= _ZERO_DEC:
            raise Arch153EngineError("INVALID_TRAIL_DISTANCE")
        if type(self.max_hold_minutes) is not int or self.max_hold_minutes < 1:
            raise Arch153EngineError("INVALID_MAX_HOLD_MINUTES")


class IntradayStrategyProtocol(Protocol):
    """Causal multi-symbol strategy interface shared by Stage 1 & Stage 2."""

    def on_session_start(
        self, session_date: date, opens_at_utc: datetime, closes_at_utc: datetime
    ) -> None: ...

    def on_minute(
        self,
        timestamp_utc: datetime,
        bars_by_symbol: Mapping[str, SparseMinuteBar],
        open_symbols: frozenset[str],
    ) -> Sequence[IntradayEntrySignal]: ...


@dataclass(frozen=True, slots=True)
class CompletedIntradayTrade:
    """Immutable record of one completed intraday round trip."""

    symbol: str
    asset_class: AssetClass
    session_date: date
    entry_timestamp_utc: datetime
    exit_timestamp_utc: datetime
    entry_price: Decimal
    exit_price: Decimal
    shares: Decimal
    net_pnl: Decimal
    hold_minutes: int
    exit_reason: ExitReason


@dataclass(frozen=True, slots=True)
class AssetClassAttribution:
    """Side-by-side attribution metrics for ETFs vs. Large-Cap Equities."""

    asset_class: AssetClass
    round_trips: int
    winning_trades: int
    total_net_pnl: Decimal
    win_rate: Decimal | None
    profit_factor: Decimal | None


@dataclass(frozen=True, slots=True)
class IntradaySimulationResult:
    """Complete deterministic output from Stage 1 or Stage 2 simulation."""

    stage_name: str
    cost_case: CostCase
    initial_equity: Decimal
    final_equity: Decimal
    net_return: Decimal
    max_drawdown: Decimal
    profit_factor: Decimal | None
    win_rate: Decimal | None
    round_trips: int
    active_sessions: int
    total_sessions: int
    unfilled_limit_entries: int
    eod_flattens: int
    daily_breaker_trips: int
    trades: tuple[CompletedIntradayTrade, ...]
    daily_returns: tuple[tuple[date, Decimal], ...]
    etf_attribution: AssetClassAttribution
    equity_attribution: AssetClassAttribution


@dataclass(frozen=True, slots=True)
class ParityVerificationReport:
    """Result of comparing Stage 1 (fast float64) against Stage 2 (exact Decimal)."""

    passed: bool
    trade_count_match: bool
    timestamps_and_reasons_match: bool
    max_equity_rel_diff: Decimal
    max_return_abs_diff: Decimal
    tolerance: Decimal
    mismatches: tuple[str, ...]


def _group_bars_by_session(
    bars_by_symbol: Mapping[str, Sequence[SparseMinuteBar]],
    authority: HistoricalIntradaySessionAuthority,
) -> list[tuple[date, datetime, datetime, dict[datetime, dict[str, SparseMinuteBar]]]]:
    sessions_map: dict[date, dict[datetime, dict[str, SparseMinuteBar]]] = {}
    for symbol in sorted(bars_by_symbol.keys()):
        if symbol not in ARCH153_SYMBOL_TO_INSTRUMENT:
            raise Arch153EngineError(f"UNKNOWN_UNIVERSE_SYMBOL:{symbol}")
        for bar in bars_by_symbol[symbol]:
            if bar.symbol != symbol:
                raise Arch153EngineError("MIXED_SYMBOL_BAR")
            s_date = bar.timestamp_utc.astimezone(_NEW_YORK).date()
            assert_development_session_date(s_date)
            schedule = authority.schedule_for(s_date)
            if schedule is None:
                raise Arch153EngineError(f"OFF_SCHEDULE_SESSION:{s_date.isoformat()}")
            if not (
                schedule.opens_at
                <= bar.timestamp_utc
                <= schedule.closes_at - timedelta(minutes=1)
            ):
                raise Arch153EngineError("OFF_REGULAR_SESSION_BAR")
            by_ts = sessions_map.setdefault(s_date, {})
            by_ts.setdefault(bar.timestamp_utc, {})[symbol] = bar

    ordered: list[
        tuple[date, datetime, datetime, dict[datetime, dict[str, SparseMinuteBar]]]
    ] = []
    for s_date in sorted(sessions_map.keys()):
        schedule = authority.schedule_for(s_date)
        assert schedule is not None
        ordered.append(
            (s_date, schedule.opens_at, schedule.closes_at, sessions_map[s_date])
        )
    return ordered


def _compute_attribution(
    trades: Sequence[CompletedIntradayTrade], asset_class: AssetClass
) -> AssetClassAttribution:
    subset = [t for t in trades if t.asset_class is asset_class]
    if not subset:
        return AssetClassAttribution(
            asset_class=asset_class,
            round_trips=0,
            winning_trades=0,
            total_net_pnl=_ZERO_DEC,
            win_rate=None,
            profit_factor=None,
        )
    with localcontext() as ctx:
        ctx.prec = 28
        wins = [t.net_pnl for t in subset if t.net_pnl > _ZERO_DEC]
        losses = [-t.net_pnl for t in subset if t.net_pnl < _ZERO_DEC]
        total_pnl = sum((t.net_pnl for t in subset), _ZERO_DEC)
        win_rate = Decimal(len(wins)) / Decimal(len(subset))
        gross_win = sum(wins, _ZERO_DEC)
        gross_loss = sum(losses, _ZERO_DEC)
        if gross_loss > _ZERO_DEC:
            pf: Decimal | None = gross_win / gross_loss
        elif gross_win > _ZERO_DEC:
            pf = Decimal("Infinity")
        else:
            pf = None
        return AssetClassAttribution(
            asset_class=asset_class,
            round_trips=len(subset),
            winning_trades=len(wins),
            total_net_pnl=total_pnl,
            win_rate=win_rate,
            profit_factor=pf,
        )


def _summarize_result(
    *,
    stage_name: str,
    cost_case: CostCase,
    initial_equity: Decimal,
    final_equity: Decimal,
    trades: Sequence[CompletedIntradayTrade],
    daily_returns: Sequence[tuple[date, Decimal]],
    active_sessions: int,
    unfilled_limit_entries: int,
    eod_flattens: int,
    daily_breaker_trips: int,
) -> IntradaySimulationResult:
    with localcontext() as ctx:
        ctx.prec = 28
        net_return = (final_equity / initial_equity) - _ONE_DEC
        # Compute max drawdown over chronological session equity curve.
        eq = initial_equity
        peak = initial_equity
        max_dd = _ZERO_DEC
        for _, dr in daily_returns:
            eq = eq * (_ONE_DEC + dr)
            if eq > peak:
                peak = eq
            dd = (peak - eq) / peak if peak > _ZERO_DEC else _ZERO_DEC
            if dd > max_dd:
                max_dd = dd

        wins = [t.net_pnl for t in trades if t.net_pnl > _ZERO_DEC]
        losses = [-t.net_pnl for t in trades if t.net_pnl < _ZERO_DEC]
        win_rate = Decimal(len(wins)) / Decimal(len(trades)) if trades else None
        gross_win = sum(wins, _ZERO_DEC)
        gross_loss = sum(losses, _ZERO_DEC)
        if gross_loss > _ZERO_DEC:
            pf: Decimal | None = gross_win / gross_loss
        elif gross_win > _ZERO_DEC:
            pf = Decimal("Infinity")
        else:
            pf = None

    return IntradaySimulationResult(
        stage_name=stage_name,
        cost_case=cost_case,
        initial_equity=initial_equity,
        final_equity=final_equity,
        net_return=net_return,
        max_drawdown=max_dd,
        profit_factor=pf,
        win_rate=win_rate,
        round_trips=len(trades),
        active_sessions=active_sessions,
        total_sessions=len(daily_returns),
        unfilled_limit_entries=unfilled_limit_entries,
        eod_flattens=eod_flattens,
        daily_breaker_trips=daily_breaker_trips,
        trades=tuple(trades),
        daily_returns=tuple(daily_returns),
        etf_attribution=_compute_attribution(trades, AssetClass.SECTOR_FACTOR_ETF),
        equity_attribution=_compute_attribution(trades, AssetClass.LARGE_CAP_EQUITY),
    )


@dataclass(slots=True)
class _FloatPosition:
    symbol: str
    entry_ts: datetime
    entry_exec_price: float
    shares: float
    cash_spent: float
    stop_price: float
    target_price: float | None
    trail_distance: float | None
    highest_high: float
    max_hold_minutes: int


@dataclass(slots=True)
class _PendingEntry:
    signal: IntradayEntrySignal
    expected_fill_ts: datetime


def run_fast_intraday_simulation(
    *,
    bars_by_symbol: Mapping[str, Sequence[SparseMinuteBar]],
    strategy: IntradayStrategyProtocol,
    policy: IntradayExecutionPolicy | None = None,
    cost_case: CostCase = CostCase.STRESS,
    authority: HistoricalIntradaySessionAuthority | None = None,
) -> IntradaySimulationResult:
    """Stage 1: Fast float64 deterministic multi-symbol intraday simulator."""
    pol = policy or IntradayExecutionPolicy()
    auth = authority or published_session_authority()
    sessions = _group_bars_by_session(bars_by_symbol, auth)

    cost_rate = float(cost_case.bps_per_fill / _BPS_DIVISOR_DEC)
    collar_rate = float(pol.entry_limit_collar_bps / _BPS_DIVISOR_DEC)
    pos_frac = float(pol.position_fraction)
    breaker_ratio = float(pol.daily_loss_breaker_pct / _HUNDRED_DEC)

    cash = float(pol.initial_equity)
    trades: list[CompletedIntradayTrade] = []
    daily_returns: list[tuple[date, Decimal]] = []
    active_sessions = 0
    unfilled_entries = 0
    eod_flattens = 0
    daily_breaker_trips = 0

    for session_date, opens_at, closes_at, by_ts in sessions:
        session_open_equity = cash
        earliest_entry_ts = opens_at + timedelta(
            minutes=pol.earliest_entry_minutes_after_open
        )
        entry_cutoff_ts = closes_at - timedelta(
            minutes=pol.entry_cutoff_minutes_before_close
        )
        eod_flat_ts = closes_at - timedelta(
            minutes=pol.mandatory_flat_minutes_before_close
        )

        strategy.on_session_start(session_date, opens_at, closes_at)
        positions: dict[str, _FloatPosition] = {}
        pending: list[_PendingEntry] = []
        last_close: dict[str, float] = {}
        trades_today = 0
        breaker_tripped = False

        for ts in sorted(by_ts.keys()):
            minute_bars = by_ts[ts]
            for sym, b in minute_bars.items():
                last_close[sym] = float(b.close)

            # 1. Process exits on existing open positions.
            for sym in sorted(list(positions.keys())):
                bar = minute_bars.get(sym)
                if bar is None:
                    continue
                pos = positions[sym]
                b_open = float(bar.open)
                b_high = float(bar.high)
                b_low = float(bar.low)
                elapsed_min = int((ts - pos.entry_ts).total_seconds() // 60)

                exit_price: float | None = None
                reason: ExitReason | None = None
                if ts >= eod_flat_ts:
                    exit_price = b_open
                    reason = ExitReason.EOD_FLAT
                elif b_open <= pos.stop_price:
                    exit_price = b_open
                    reason = ExitReason.STOP_GAP
                elif b_low <= pos.stop_price:
                    exit_price = pos.stop_price
                    reason = ExitReason.STOP_TOUCH
                elif pos.target_price is not None and b_high >= pos.target_price:
                    exit_price = pos.target_price
                    reason = ExitReason.TARGET_TOUCH
                elif elapsed_min >= pos.max_hold_minutes:
                    exit_price = b_open
                    reason = ExitReason.MAX_HOLD

                if exit_price is not None and reason is not None:
                    exec_exit = exit_price * (1.0 - cost_rate)
                    proceeds = pos.shares * exec_exit
                    cash += proceeds
                    net_pnl = proceeds - pos.cash_spent
                    if reason is ExitReason.EOD_FLAT:
                        eod_flattens += 1
                    trades.append(
                        CompletedIntradayTrade(
                            symbol=sym,
                            asset_class=ARCH153_SYMBOL_TO_INSTRUMENT[sym].asset_class,
                            session_date=session_date,
                            entry_timestamp_utc=pos.entry_ts,
                            exit_timestamp_utc=ts,
                            entry_price=Decimal(str(pos.entry_exec_price)),
                            exit_price=Decimal(str(exec_exit)),
                            shares=Decimal(str(pos.shares)),
                            net_pnl=Decimal(str(net_pnl)),
                            hold_minutes=elapsed_min,
                            exit_reason=reason,
                        )
                    )
                    del positions[sym]
                else:
                    # Monotonic trailing stop takes effect prospectively.
                    if pos.trail_distance is not None and b_high > pos.highest_high:
                        pos.highest_high = b_high
                        candidate_stop = pos.highest_high - pos.trail_distance
                        if candidate_stop > pos.stop_price:
                            pos.stop_price = candidate_stop

            # 2. Fill pending entries scheduled for this exact minute.
            next_pending: list[_PendingEntry] = []
            for pend in pending:
                if ts < pend.expected_fill_ts:
                    next_pending.append(pend)
                    continue
                if ts > pend.expected_fill_ts:
                    # Expected entry minute was absent -> expire without chasing.
                    unfilled_entries += 1
                    continue
                sig = pend.signal
                bar = minute_bars.get(sig.symbol)
                if (
                    bar is None
                    or ts >= eod_flat_ts
                    or breaker_tripped
                    or sig.symbol in positions
                    or len(positions) >= pol.max_concurrent_positions
                    or trades_today >= pol.max_trades_per_session
                ):
                    unfilled_entries += 1
                    continue

                limit_price = float(sig.signal_close) * (1.0 + collar_rate)
                b_open = float(bar.open)
                b_low = float(bar.low)
                b_high = float(bar.high)
                if b_open <= limit_price:
                    raw_fill = b_open
                elif b_low <= limit_price:
                    raw_fill = limit_price
                else:
                    unfilled_entries += 1
                    continue

                # Cash-bounded unleveraged sizing (instant limited-margin recycling).
                current_equity = cash + sum(
                    p.shares * last_close.get(s, p.entry_exec_price)
                    for s, p in positions.items()
                )
                alloc = min(cash, current_equity * pos_frac)
                if alloc <= 0.0:
                    unfilled_entries += 1
                    continue

                exec_entry = raw_fill * (1.0 + cost_rate)
                shares = alloc / exec_entry
                cash -= alloc
                trades_today += 1

                stop_px = float(sig.stop_price)
                target_px = (
                    float(sig.target_price) if sig.target_price is not None else None
                )
                trail_dist = (
                    float(sig.trail_distance)
                    if sig.trail_distance is not None
                    else None
                )

                # Conservative same-minute stop check on entry bar.
                if b_low <= stop_px:
                    exec_exit = stop_px * (1.0 - cost_rate)
                    proceeds = shares * exec_exit
                    cash += proceeds
                    trades.append(
                        CompletedIntradayTrade(
                            symbol=sig.symbol,
                            asset_class=ARCH153_SYMBOL_TO_INSTRUMENT[
                                sig.symbol
                            ].asset_class,
                            session_date=session_date,
                            entry_timestamp_utc=ts,
                            exit_timestamp_utc=ts,
                            entry_price=Decimal(str(exec_entry)),
                            exit_price=Decimal(str(exec_exit)),
                            shares=Decimal(str(shares)),
                            net_pnl=Decimal(str(proceeds - alloc)),
                            hold_minutes=0,
                            exit_reason=ExitReason.STOP_TOUCH,
                        )
                    )
                else:
                    positions[sig.symbol] = _FloatPosition(
                        symbol=sig.symbol,
                        entry_ts=ts,
                        entry_exec_price=exec_entry,
                        shares=shares,
                        cash_spent=alloc,
                        stop_price=stop_px,
                        target_price=target_px,
                        trail_distance=trail_dist,
                        highest_high=b_high,
                        max_hold_minutes=sig.max_hold_minutes,
                    )
            pending = next_pending

            # 3. Evaluate intraday daily loss circuit breaker.
            if not breaker_tripped and session_open_equity > 0.0:
                mtm_equity = cash + sum(
                    p.shares * last_close.get(s, p.entry_exec_price)
                    for s, p in positions.items()
                )
                if (
                    session_open_equity - mtm_equity
                ) / session_open_equity >= breaker_ratio:
                    breaker_tripped = True
                    daily_breaker_trips += 1

            # 4. Invoke strategy for causal signals on completed bars.
            emitted = strategy.on_minute(ts, minute_bars, frozenset(positions.keys()))
            if (
                not breaker_tripped
                and earliest_entry_ts <= ts < entry_cutoff_ts
                and trades_today < pol.max_trades_per_session
                and len(positions) + len(pending) < pol.max_concurrent_positions
            ):
                for sig in emitted:
                    if sig.signal_timestamp_utc != ts:
                        raise Arch153EngineError("SIGNAL_TIMESTAMP_MISMATCH")
                    if sig.symbol in positions or any(
                        p.signal.symbol == sig.symbol for p in pending
                    ):
                        continue
                    if len(positions) + len(pending) >= pol.max_concurrent_positions:
                        break
                    pending.append(
                        _PendingEntry(
                            signal=sig,
                            expected_fill_ts=ts + timedelta(minutes=1),
                        )
                    )

        # Unfilled pending orders at end of session expire.
        unfilled_entries += len(pending)
        if positions:
            raise Arch153EngineError(
                f"UNRESOLVED_MANDATORY_EOD_FLATTEN:{session_date.isoformat()}"
            )
        if trades_today > 0:
            active_sessions += 1
        s_ret = (
            Decimal(str((cash / session_open_equity) - 1.0))
            if session_open_equity > 0.0
            else _ZERO_DEC
        )
        daily_returns.append((session_date, s_ret))

    return _summarize_result(
        stage_name="STAGE1_FAST_FLOAT64",
        cost_case=cost_case,
        initial_equity=pol.initial_equity,
        final_equity=Decimal(str(cash)),
        trades=trades,
        daily_returns=daily_returns,
        active_sessions=active_sessions,
        unfilled_limit_entries=unfilled_entries,
        eod_flattens=eod_flattens,
        daily_breaker_trips=daily_breaker_trips,
    )


@dataclass(slots=True)
class _DecimalPosition:
    symbol: str
    entry_ts: datetime
    entry_exec_price: Decimal
    shares: Decimal
    cash_spent: Decimal
    stop_price: Decimal
    target_price: Decimal | None
    trail_distance: Decimal | None
    highest_high: Decimal
    max_hold_minutes: int


def run_decimal_parity_simulation(
    *,
    bars_by_symbol: Mapping[str, Sequence[SparseMinuteBar]],
    strategy: IntradayStrategyProtocol,
    policy: IntradayExecutionPolicy | None = None,
    cost_case: CostCase = CostCase.STRESS,
    authority: HistoricalIntradaySessionAuthority | None = None,
) -> IntradaySimulationResult:
    """Stage 2: Exact fixed-precision Decimal (prec=28) parity verifier."""
    pol = policy or IntradayExecutionPolicy()
    auth = authority or published_session_authority()
    sessions = _group_bars_by_session(bars_by_symbol, auth)

    with localcontext() as ctx:
        ctx.prec = 28
        cost_rate = cost_case.bps_per_fill / _BPS_DIVISOR_DEC
        collar_rate = pol.entry_limit_collar_bps / _BPS_DIVISOR_DEC
        pos_frac = pol.position_fraction
        breaker_ratio = pol.daily_loss_breaker_pct / _HUNDRED_DEC

        cash = pol.initial_equity
        trades: list[CompletedIntradayTrade] = []
        daily_returns: list[tuple[date, Decimal]] = []
        active_sessions = 0
        unfilled_entries = 0
        eod_flattens = 0
        daily_breaker_trips = 0

        for session_date, opens_at, closes_at, by_ts in sessions:
            session_open_equity = cash
            earliest_entry_ts = opens_at + timedelta(
                minutes=pol.earliest_entry_minutes_after_open
            )
            entry_cutoff_ts = closes_at - timedelta(
                minutes=pol.entry_cutoff_minutes_before_close
            )
            eod_flat_ts = closes_at - timedelta(
                minutes=pol.mandatory_flat_minutes_before_close
            )

            strategy.on_session_start(session_date, opens_at, closes_at)
            positions: dict[str, _DecimalPosition] = {}
            pending: list[_PendingEntry] = []
            last_close: dict[str, Decimal] = {}
            trades_today = 0
            breaker_tripped = False

            for ts in sorted(by_ts.keys()):
                minute_bars = by_ts[ts]
                for sym, b in minute_bars.items():
                    last_close[sym] = b.close

                # 1. Exits.
                for sym in sorted(list(positions.keys())):
                    bar = minute_bars.get(sym)
                    if bar is None:
                        continue
                    pos = positions[sym]
                    elapsed_min = int((ts - pos.entry_ts).total_seconds() // 60)

                    exit_price: Decimal | None = None
                    reason: ExitReason | None = None
                    if ts >= eod_flat_ts:
                        exit_price = bar.open
                        reason = ExitReason.EOD_FLAT
                    elif bar.open <= pos.stop_price:
                        exit_price = bar.open
                        reason = ExitReason.STOP_GAP
                    elif bar.low <= pos.stop_price:
                        exit_price = pos.stop_price
                        reason = ExitReason.STOP_TOUCH
                    elif pos.target_price is not None and bar.high >= pos.target_price:
                        exit_price = pos.target_price
                        reason = ExitReason.TARGET_TOUCH
                    elif elapsed_min >= pos.max_hold_minutes:
                        exit_price = bar.open
                        reason = ExitReason.MAX_HOLD

                    if exit_price is not None and reason is not None:
                        exec_exit = exit_price * (_ONE_DEC - cost_rate)
                        proceeds = pos.shares * exec_exit
                        cash += proceeds
                        net_pnl = proceeds - pos.cash_spent
                        if reason is ExitReason.EOD_FLAT:
                            eod_flattens += 1
                        trades.append(
                            CompletedIntradayTrade(
                                symbol=sym,
                                asset_class=ARCH153_SYMBOL_TO_INSTRUMENT[
                                    sym
                                ].asset_class,
                                session_date=session_date,
                                entry_timestamp_utc=pos.entry_ts,
                                exit_timestamp_utc=ts,
                                entry_price=pos.entry_exec_price,
                                exit_price=exec_exit,
                                shares=pos.shares,
                                net_pnl=net_pnl,
                                hold_minutes=elapsed_min,
                                exit_reason=reason,
                            )
                        )
                        del positions[sym]
                    else:
                        if (
                            pos.trail_distance is not None
                            and bar.high > pos.highest_high
                        ):
                            pos.highest_high = bar.high
                            candidate_stop = pos.highest_high - pos.trail_distance
                            if candidate_stop > pos.stop_price:
                                pos.stop_price = candidate_stop

                # 2. Pending entries.
                next_pending: list[_PendingEntry] = []
                for pend in pending:
                    if ts < pend.expected_fill_ts:
                        next_pending.append(pend)
                        continue
                    if ts > pend.expected_fill_ts:
                        unfilled_entries += 1
                        continue
                    sig = pend.signal
                    bar = minute_bars.get(sig.symbol)
                    if (
                        bar is None
                        or ts >= eod_flat_ts
                        or breaker_tripped
                        or sig.symbol in positions
                        or len(positions) >= pol.max_concurrent_positions
                        or trades_today >= pol.max_trades_per_session
                    ):
                        unfilled_entries += 1
                        continue

                    limit_price = sig.signal_close * (_ONE_DEC + collar_rate)
                    if bar.open <= limit_price:
                        raw_fill = bar.open
                    elif bar.low <= limit_price:
                        raw_fill = limit_price
                    else:
                        unfilled_entries += 1
                        continue

                    current_equity = cash + sum(
                        (
                            p.shares * last_close.get(s, p.entry_exec_price)
                            for s, p in positions.items()
                        ),
                        _ZERO_DEC,
                    )
                    alloc = min(cash, current_equity * pos_frac)
                    if alloc <= _ZERO_DEC:
                        unfilled_entries += 1
                        continue

                    exec_entry = raw_fill * (_ONE_DEC + cost_rate)
                    shares = alloc / exec_entry
                    cash -= alloc
                    trades_today += 1

                    if bar.low <= sig.stop_price:
                        exec_exit = sig.stop_price * (_ONE_DEC - cost_rate)
                        proceeds = shares * exec_exit
                        cash += proceeds
                        trades.append(
                            CompletedIntradayTrade(
                                symbol=sig.symbol,
                                asset_class=ARCH153_SYMBOL_TO_INSTRUMENT[
                                    sig.symbol
                                ].asset_class,
                                session_date=session_date,
                                entry_timestamp_utc=ts,
                                exit_timestamp_utc=ts,
                                entry_price=exec_entry,
                                exit_price=exec_exit,
                                shares=shares,
                                net_pnl=proceeds - alloc,
                                hold_minutes=0,
                                exit_reason=ExitReason.STOP_TOUCH,
                            )
                        )
                    else:
                        positions[sig.symbol] = _DecimalPosition(
                            symbol=sig.symbol,
                            entry_ts=ts,
                            entry_exec_price=exec_entry,
                            shares=shares,
                            cash_spent=alloc,
                            stop_price=sig.stop_price,
                            target_price=sig.target_price,
                            trail_distance=sig.trail_distance,
                            highest_high=bar.high,
                            max_hold_minutes=sig.max_hold_minutes,
                        )
                pending = next_pending

                # 3. Daily loss breaker.
                if not breaker_tripped and session_open_equity > _ZERO_DEC:
                    mtm_equity = cash + sum(
                        (
                            p.shares * last_close.get(s, p.entry_exec_price)
                            for s, p in positions.items()
                        ),
                        _ZERO_DEC,
                    )
                    if (
                        session_open_equity - mtm_equity
                    ) / session_open_equity >= breaker_ratio:
                        breaker_tripped = True
                        daily_breaker_trips += 1

                # 4. Causal strategy signals.
                emitted = strategy.on_minute(
                    ts, minute_bars, frozenset(positions.keys())
                )
                if (
                    not breaker_tripped
                    and earliest_entry_ts <= ts < entry_cutoff_ts
                    and trades_today < pol.max_trades_per_session
                    and len(positions) + len(pending) < pol.max_concurrent_positions
                ):
                    for sig in emitted:
                        if sig.signal_timestamp_utc != ts:
                            raise Arch153EngineError("SIGNAL_TIMESTAMP_MISMATCH")
                        if sig.symbol in positions or any(
                            p.signal.symbol == sig.symbol for p in pending
                        ):
                            continue
                        if (
                            len(positions) + len(pending)
                            >= pol.max_concurrent_positions
                        ):
                            break
                        pending.append(
                            _PendingEntry(
                                signal=sig,
                                expected_fill_ts=ts + timedelta(minutes=1),
                            )
                        )

            unfilled_entries += len(pending)
            if positions:
                raise Arch153EngineError(
                    f"UNRESOLVED_MANDATORY_EOD_FLATTEN:{session_date.isoformat()}"
                )
            if trades_today > 0:
                active_sessions += 1
            s_ret = (
                (cash / session_open_equity) - _ONE_DEC
                if session_open_equity > _ZERO_DEC
                else _ZERO_DEC
            )
            daily_returns.append((session_date, s_ret))

    return _summarize_result(
        stage_name="STAGE2_EXACT_DECIMAL",
        cost_case=cost_case,
        initial_equity=pol.initial_equity,
        final_equity=cash,
        trades=trades,
        daily_returns=daily_returns,
        active_sessions=active_sessions,
        unfilled_limit_entries=unfilled_entries,
        eod_flattens=eod_flattens,
        daily_breaker_trips=daily_breaker_trips,
    )


def verify_stage_parity(
    stage1: IntradaySimulationResult,
    stage2: IntradaySimulationResult,
    *,
    tolerance: Decimal = Decimal("0.000001"),
) -> ParityVerificationReport:
    """Prove Stage 1 (fast float64) matches Stage 2 (exact Decimal) within tolerance."""
    mismatches: list[str] = []
    trade_count_match = stage1.round_trips == stage2.round_trips
    if not trade_count_match:
        mismatches.append(
            f"TRADE_COUNT_MISMATCH:{stage1.round_trips}!={stage2.round_trips}"
        )

    timestamps_match = trade_count_match
    if trade_count_match:
        for idx, (t1, t2) in enumerate(zip(stage1.trades, stage2.trades, strict=True)):
            if (
                t1.symbol != t2.symbol
                or t1.entry_timestamp_utc != t2.entry_timestamp_utc
                or t1.exit_timestamp_utc != t2.exit_timestamp_utc
                or t1.exit_reason is not t2.exit_reason
            ):
                timestamps_match = False
                mismatches.append(f"TRADE_MISMATCH_AT_INDEX:{idx}")
                break

    with localcontext() as ctx:
        ctx.prec = 28
        eq_rel_diff = (
            abs(stage1.final_equity - stage2.final_equity) / stage2.final_equity
            if stage2.final_equity > _ZERO_DEC
            else abs(stage1.final_equity - stage2.final_equity)
        )
        ret_abs_diff = abs(stage1.net_return - stage2.net_return)
        if eq_rel_diff > tolerance:
            mismatches.append(f"EQUITY_DIFF_EXCEEDS_TOLERANCE:{eq_rel_diff}")
        if ret_abs_diff > tolerance:
            mismatches.append(f"RETURN_DIFF_EXCEEDS_TOLERANCE:{ret_abs_diff}")

    return ParityVerificationReport(
        passed=(len(mismatches) == 0),
        trade_count_match=trade_count_match,
        timestamps_and_reasons_match=timestamps_match,
        max_equity_rel_diff=eq_rel_diff,
        max_return_abs_diff=ret_abs_diff,
        tolerance=tolerance,
        mismatches=tuple(mismatches),
    )
