"""Synthetic tests for Arch 153 hybrid universe, sparse custody, and parity engine."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
from pathlib import Path

import pytest

from trading_bot.experiments.arch150_intraday_data import published_session_authority
from trading_bot.experiments.arch153_fast_engine import (
    Arch153EngineError,
    CostCase,
    ExitReason,
    IntradayEntrySignal,
    IntradayExecutionPolicy,
    run_decimal_parity_simulation,
    run_fast_intraday_simulation,
    verify_stage_parity,
)
from trading_bot.experiments.arch153_intraday_universe import (
    ARCH153_EQUITY_SYMBOLS,
    ARCH153_ETF_SYMBOLS,
    ARCH153_HYBRID_UNIVERSE,
    ARCH153_PRIOR_INTRADAY_TRIALS,
    ARCH153_PRIOR_TRIAL_BREAKDOWN,
    ARCH153_WALK_FORWARD_FOLDS,
    Arch153UniverseError,
    AssetClass,
    ResearchPeriodStage,
    SparseMinuteBar,
    assert_development_session_date,
    build_sparse_custody_manifest,
    classify_session_stage,
    read_sparse_symbol_gzip_csv,
    universe_identity,
    write_sparse_symbol_gzip_csv,
)


def _make_session_bars(
    symbol: str,
    session_date: date,
    prices: Sequence[tuple[int, str, str, str, str]],
) -> tuple[SparseMinuteBar, ...]:
    """Build valid XNYS regular-session bars at minute offsets from session open."""
    auth = published_session_authority()
    schedule = auth.schedule_for(session_date)
    assert schedule is not None
    result: list[SparseMinuteBar] = []
    for offset_min, o, h, lo, c in prices:
        ts = schedule.opens_at + timedelta(minutes=offset_min)
        result.append(
            SparseMinuteBar(
                symbol=symbol,
                timestamp_utc=ts,
                open=Decimal(o),
                high=Decimal(h),
                low=Decimal(lo),
                close=Decimal(c),
                volume=10_000,
            )
        )
    return tuple(result)


def test_universe_identity_chronology_firewall_and_prior_trials() -> None:
    assert len(ARCH153_HYBRID_UNIVERSE) == 28
    assert len(ARCH153_ETF_SYMBOLS) == 12
    assert len(ARCH153_EQUITY_SYMBOLS) == 16
    assert ARCH153_ETF_SYMBOLS.isdisjoint(ARCH153_EQUITY_SYMBOLS)
    assert sum(count for _, count in ARCH153_PRIOR_TRIAL_BREAKDOWN) == (
        ARCH153_PRIOR_INTRADAY_TRIALS
    )
    assert ARCH153_PRIOR_INTRADAY_TRIALS == 61
    assert len(ARCH153_WALK_FORWARD_FOLDS) == 5

    u1, h1 = universe_identity()
    u2, h2 = universe_identity()
    assert u1 == u2
    assert h1 == h2

    assert classify_session_stage(date(2023, 12, 29)) is ResearchPeriodStage.DEVELOPMENT
    assert (
        classify_session_stage(date(2024, 1, 2)) is ResearchPeriodStage.HOLDOUT_SEALED
    )
    assert (
        classify_session_stage(date(2026, 1, 2)) is ResearchPeriodStage.EXTENSION_SEALED
    )
    with pytest.raises(Arch153UniverseError, match="SEALED_STAGE_VIOLATION"):
        assert_development_session_date(date(2024, 1, 2))


def test_sparse_custody_gzip_roundtrip_and_tamper_rejection(tmp_path: Path) -> None:
    # 2023-11-24 is Black Friday (NYSE early close at 13:00 ET = 210 minutes).
    early_close_date = date(2023, 11, 24)
    bars = _make_session_bars(
        "NVDA",
        early_close_date,
        [
            (0, "480", "482", "479", "481"),
            (5, "481", "483", "480", "482"),
            (209, "482", "484", "481", "483"),  # 12:59 ET (valid last minute)
        ],
    )
    commitment = write_sparse_symbol_gzip_csv(
        custody_root=tmp_path,
        symbol="NVDA",
        bars=bars,
    )
    manifest = build_sparse_custody_manifest([commitment])
    assert manifest.stage is ResearchPeriodStage.DEVELOPMENT

    loaded = read_sparse_symbol_gzip_csv(
        custody_root=tmp_path,
        commitment=commitment,
    )
    assert loaded == bars

    # Create-once protection prevents overwriting.
    with pytest.raises(Arch153UniverseError, match="CUSTODY_FILE_ALREADY_EXISTS"):
        write_sparse_symbol_gzip_csv(custody_root=tmp_path, symbol="NVDA", bars=bars)

    # Tampering bytes fails SHA-256 verification.
    gz_file = tmp_path / commitment.relative_path
    tampered = bytearray(gz_file.read_bytes())
    tampered[-1] ^= 0xFF
    gz_file.write_bytes(bytes(tampered))
    with pytest.raises(Arch153UniverseError, match="CUSTODY_SHA256_MISMATCH"):
        read_sparse_symbol_gzip_csv(custody_root=tmp_path, commitment=commitment)

    # Off-regular-session minute on early close (offset 210 = 13:00 ET) fails closed.
    bad_bars = _make_session_bars(
        "NVDA", early_close_date, [(210, "480", "482", "479", "481")]
    )
    with pytest.raises(Arch153UniverseError, match="OFF_REGULAR_SESSION_BAR"):
        write_sparse_symbol_gzip_csv(
            custody_root=tmp_path / "bad", symbol="NVDA", bars=bad_bars
        )


class _ScriptedStrategy:
    """Deterministic test strategy emitting scripted signals by minute offset."""

    def __init__(
        self,
        signals_by_offset: Mapping[
            int, Sequence[tuple[str, str, str | None, str | None, int]]
        ],
    ) -> None:
        self._signals = signals_by_offset
        self._opens_at: datetime | None = None

    def on_session_start(
        self, session_date: date, opens_at_utc: datetime, closes_at_utc: datetime
    ) -> None:
        self._opens_at = opens_at_utc

    def on_minute(
        self,
        timestamp_utc: datetime,
        bars_by_symbol: Mapping[str, SparseMinuteBar],
        open_symbols: frozenset[str],
    ) -> Sequence[IntradayEntrySignal]:
        assert self._opens_at is not None
        offset = int((timestamp_utc - self._opens_at).total_seconds() // 60)
        specs = self._signals.get(offset, ())
        emitted: list[IntradayEntrySignal] = []
        for sym, stop_s, target_s, trail_s, max_hold in specs:
            bar = bars_by_symbol.get(sym)
            if bar is None:
                continue
            emitted.append(
                IntradayEntrySignal(
                    symbol=sym,
                    signal_timestamp_utc=timestamp_utc,
                    signal_close=bar.close,
                    stop_price=Decimal(stop_s),
                    target_price=Decimal(target_s) if target_s is not None else None,
                    trail_distance=Decimal(trail_s) if trail_s is not None else None,
                    max_hold_minutes=max_hold,
                )
            )
        return emitted


def test_two_stage_engine_parity_attribution_early_close_and_collar() -> None:
    # Black Friday 2023-11-24: 09:30 -> 13:00 ET (210 minutes).
    # Mandatory EOD flatten starts at T-15m = offset 195 (12:45 ET).
    s_date = date(2023, 11, 24)
    nvda_bars = _make_session_bars(
        "NVDA",
        s_date,
        [
            (5, "100", "101", "99.5", "100"),  # Signal emitted at offset 5
            (6, "100", "102", "99.8", "101.5"),  # Fills at 100 (inside 5 bps collar)
            (7, "101.5", "104.5", "101", "104"),  # Hits target 104
            (20, "104", "104.5", "103.5", "104"),  # Signal 2 emitted at offset 20
            (
                21,
                "106",
                "107",
                "105.5",
                "106.5",
            ),  # Gaps above 5 bps collar -> UNFILLED!
        ],
    )
    spy_bars = _make_session_bars(
        "SPY",
        s_date,
        [
            (10, "450", "451", "449.5", "450"),  # Signal emitted at offset 10
            (11, "450", "451", "449.5", "450.5"),  # Fills at 450
            (195, "453", "454", "452", "453.5"),  # 12:45 ET -> mandatory EOD_FLAT
        ],
    )

    strategy_spec = {
        5: [("NVDA", "98", "104", None, 60)],
        10: [("SPY", "445", "460", None, 300)],
        20: [("NVDA", "102", "108", None, 60)],
    }
    policy = IntradayExecutionPolicy(
        initial_equity=Decimal("100000"),
        max_concurrent_positions=2,
        position_fraction=Decimal("0.50"),
        entry_limit_collar_bps=Decimal("5"),
        max_trades_per_session=4,
    )

    stage1 = run_fast_intraday_simulation(
        bars_by_symbol={"NVDA": nvda_bars, "SPY": spy_bars},
        strategy=_ScriptedStrategy(strategy_spec),
        policy=policy,
        cost_case=CostCase.STRESS,
    )
    # Run Stage 2 under degraded ambient precision 8 to prove context independence.
    with localcontext() as ctx:
        ctx.prec = 8
        stage2 = run_decimal_parity_simulation(
            bars_by_symbol={"NVDA": nvda_bars, "SPY": spy_bars},
            strategy=_ScriptedStrategy(strategy_spec),
            policy=policy,
            cost_case=CostCase.STRESS,
        )

    parity = verify_stage_parity(stage1, stage2)
    assert parity.passed is True
    assert parity.trade_count_match is True
    assert parity.timestamps_and_reasons_match is True

    assert stage2.round_trips == 2
    assert stage2.unfilled_limit_entries == 1
    assert stage2.eod_flattens == 1
    assert stage2.trades[0].symbol == "NVDA"
    assert stage2.trades[0].exit_reason is ExitReason.TARGET_TOUCH
    assert stage2.trades[1].symbol == "SPY"
    assert stage2.trades[1].exit_reason is ExitReason.EOD_FLAT

    # Side-by-side ETF vs. Large-Cap Equity attribution.
    assert stage2.equity_attribution.asset_class is AssetClass.LARGE_CAP_EQUITY
    assert stage2.equity_attribution.round_trips == 1
    assert stage2.equity_attribution.total_net_pnl > Decimal("0")
    assert stage2.etf_attribution.asset_class is AssetClass.SECTOR_FACTOR_ETF
    assert stage2.etf_attribution.round_trips == 1
    assert stage2.etf_attribution.total_net_pnl > Decimal("0")


def test_conservative_stop_precedes_target_and_daily_loss_breaker_halts() -> None:
    s_date = date(2023, 11, 22)
    bars = _make_session_bars(
        "TSLA",
        s_date,
        [
            (5, "200", "201", "199", "200"),  # Signal 1
            (6, "200", "201", "199.5", "200.5"),  # Fills at 200
            # Ambiguous bar touching both stop (190) and target (210) -> STOP wins!
            (7, "200", "212", "188", "205"),
            # Loss is -5% * 50% = -2.5% >= 2.0% breaker -> trips breaker!
            (10, "205", "206", "204", "205"),  # Signal 2 must be blocked by breaker
            (11, "205", "207", "204", "206"),
        ],
    )
    strategy_spec = {
        5: [("TSLA", "190", "210", None, 60)],
        10: [("TSLA", "200", "215", None, 60)],
    }
    policy = IntradayExecutionPolicy(
        initial_equity=Decimal("100000"),
        max_concurrent_positions=2,
        position_fraction=Decimal("0.50"),
        daily_loss_breaker_pct=Decimal("2.0"),
    )
    s1 = run_fast_intraday_simulation(
        bars_by_symbol={"TSLA": bars},
        strategy=_ScriptedStrategy(strategy_spec),
        policy=policy,
        cost_case=CostCase.BASE,
    )
    s2 = run_decimal_parity_simulation(
        bars_by_symbol={"TSLA": bars},
        strategy=_ScriptedStrategy(strategy_spec),
        policy=policy,
        cost_case=CostCase.BASE,
    )
    assert verify_stage_parity(s1, s2).passed is True
    assert s2.round_trips == 1
    assert s2.trades[0].exit_reason is ExitReason.STOP_TOUCH
    assert s2.daily_breaker_trips == 1


def test_missing_eod_liquidation_bar_fails_closed() -> None:
    s_date = date(2023, 11, 22)
    bars = _make_session_bars(
        "AMD",
        s_date,
        [
            (5, "120", "121", "119.5", "120"),
            (6, "120", "121", "119.5", "120.5"),  # Enters, then session has no EOD bar
        ],
    )
    with pytest.raises(Arch153EngineError, match="UNRESOLVED_MANDATORY_EOD_FLATTEN"):
        run_fast_intraday_simulation(
            bars_by_symbol={"AMD": bars},
            strategy=_ScriptedStrategy({5: [("AMD", "110", "140", None, 300)]}),
            cost_case=CostCase.STRESS,
        )
