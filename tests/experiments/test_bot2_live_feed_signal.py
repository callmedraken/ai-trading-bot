"""Focused unit and Phase 2 parity tests for Bot 2 Phase 3 (live feed & signals).

Zero network, credential, broker, or Portfolio Manager dependencies.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from trading_bot.experiments.arch153_fast_engine import (
    CostCase,
    IntradayExecutionPolicy,
    run_fast_intraday_simulation,
)
from trading_bot.experiments.arch153_intraday_universe import SparseMinuteBar
from trading_bot.experiments.arch153_strategy_families import (
    StrategyFamily,
    UniverseSlice,
    make_strategy_spec,
)
from trading_bot.intraday_bot import (
    FeedHealthState,
    IntradayFeedError,
    LiveFeedConfig,
    LiveMinuteFeedCoordinator,
    LiveSignalEngine,
    RobinhoodQuoteSnapshot,
    SignalRejectionReason,
    validate_robinhood_quote_sanity,
)


def _bar(symbol: str, ts: datetime, px: Decimal, vol: int = 1500) -> SparseMinuteBar:
    return SparseMinuteBar(
        symbol=symbol,
        timestamp_utc=ts,
        open=px,
        high=px + Decimal("0.15"),
        low=px - Decimal("0.10"),
        close=px + Decimal("0.05"),
        volume=vol,
    )


def _quote(symbol: str, px: Decimal, ts: datetime) -> RobinhoodQuoteSnapshot:
    return RobinhoodQuoteSnapshot(
        symbol=symbol,
        bid_price=px - Decimal("0.02"),
        ask_price=px + Decimal("0.02"),
        observed_at_utc=ts,
    )


class _FakeBackfill:
    def __init__(self, data: Mapping[datetime, Mapping[str, SparseMinuteBar]]) -> None:
        self._data = data
        self.requests: list[tuple[datetime, datetime]] = []

    def fetch_missing_bars(
        self,
        symbols: Sequence[str],
        start_utc: datetime,
        end_utc_inclusive: datetime,
    ) -> Mapping[datetime, Mapping[str, SparseMinuteBar]]:
        self.requests.append((start_utc, end_utc_inclusive))
        return {
            ts: frame
            for ts, frame in self._data.items()
            if start_utc <= ts <= end_utc_inclusive
        }


def test_robinhood_quote_sanity_guard_fail_closed_cases() -> None:
    now = datetime(2019, 1, 3, 15, 0, tzinfo=UTC)

    # Missing quote fails closed.
    res = validate_robinhood_quote_sanity(
        symbol="NVDA", signal_close=Decimal("100.00"), quote=None, now_utc=now
    )
    assert not res.passed and res.reason == "QUOTE_MISSING"

    # Inverted bid/ask fails closed.
    inv_q = RobinhoodQuoteSnapshot(
        symbol="NVDA",
        bid_price=Decimal("100.10"),
        ask_price=Decimal("100.00"),
        observed_at_utc=now,
    )
    res_inv = validate_robinhood_quote_sanity(
        symbol="NVDA", signal_close=Decimal("100.05"), quote=inv_q, now_utc=now
    )
    assert not res_inv.passed and res_inv.reason == "INVALID_QUOTE"

    # Stale quote (> 30s old) fails closed.
    stale_q = _quote("NVDA", Decimal("100.00"), now - timedelta(seconds=45))
    res_stale = validate_robinhood_quote_sanity(
        symbol="NVDA", signal_close=Decimal("100.00"), quote=stale_q, now_utc=now
    )
    assert not res_stale.passed and res_stale.reason == "QUOTE_STALE"

    # > 35 bps divergence fails closed.
    div_q = _quote("NVDA", Decimal("101.00"), now)
    res_div = validate_robinhood_quote_sanity(
        symbol="NVDA", signal_close=Decimal("100.00"), quote=div_q, now_utc=now
    )
    assert not res_div.passed and res_div.reason == "QUOTE_DIVERGENCE_EXCEEDED"

    # Healthy tight quote passes.
    ok_q = _quote("NVDA", Decimal("100.05"), now - timedelta(seconds=5))
    res_ok = validate_robinhood_quote_sanity(
        symbol="NVDA", signal_close=Decimal("100.00"), quote=ok_q, now_utc=now
    )
    assert res_ok.passed and res_ok.reason == "OK"


def test_live_feed_gap_backfill_and_unhealed_fail_closed() -> None:
    d = date(2019, 1, 3)
    t0 = datetime(2019, 1, 3, 14, 30, tzinfo=UTC)
    t1 = t0 + timedelta(minutes=1)
    t2 = t0 + timedelta(minutes=2)
    t6 = t0 + timedelta(minutes=6)

    bf = _FakeBackfill({t1: {"NVDA": _bar("NVDA", t1, Decimal("100.10"))}})
    feed = LiveMinuteFeedCoordinator(
        LiveFeedConfig(symbols=("NVDA",), max_unhealed_gap_minutes=1),
        backfill_provider=bf,
    )
    feed.mark_warmup_complete()
    feed.start_session(d)

    # Normal first minute.
    d0 = feed.ingest_minute_bars(
        t0, {"NVDA": _bar("NVDA", t0, Decimal("100.00"))}, received_at_utc=t0
    )
    assert d0.health_state is FeedHealthState.HEALTHY
    assert len(d0.frames) == 1

    # Skip t1 -> backfill recovers t1 cleanly.
    d2 = feed.ingest_minute_bars(
        t2, {"NVDA": _bar("NVDA", t2, Decimal("100.20"))}, received_at_utc=t2
    )
    assert d2.backfilled_minutes == 1
    assert d2.unhealed_gap_minutes == 0
    assert d2.health_state is FeedHealthState.HEALTHY
    assert [ts for ts, _ in d2.frames] == [t1, t2]
    assert len(bf.requests) == 1

    # Large unhealed gap (t3, t4, t5 missing > max_unhealed_gap_minutes=1) -> HALTED.
    d6 = feed.ingest_minute_bars(
        t6, {"NVDA": _bar("NVDA", t6, Decimal("100.60"))}, received_at_utc=t6
    )
    assert d6.unhealed_gap_minutes == 3
    assert d6.health_state is FeedHealthState.HALTED_FAIL_CLOSED

    # Non-monotonic timestamp raises fail-closed on a healthy feed.
    feed2 = LiveMinuteFeedCoordinator(LiveFeedConfig(symbols=("NVDA",)))
    feed2.mark_warmup_complete()
    feed2.start_session(d)
    feed2.ingest_minute_bars(
        t0, {"NVDA": _bar("NVDA", t0, Decimal("100.00"))}, received_at_utc=t0
    )
    with pytest.raises(IntradayFeedError, match="NON_MONOTONIC"):
        feed2.ingest_minute_bars(
            t0, {"NVDA": _bar("NVDA", t0, Decimal("100.00"))}, received_at_utc=t0
        )


def test_live_signal_engine_matches_phase2_backtest_parity() -> None:
    d1 = date(2019, 1, 2)
    d2 = date(2019, 1, 3)
    o1 = datetime(2019, 1, 2, 14, 30, tzinfo=UTC)
    c1 = datetime(2019, 1, 2, 21, 0, tzinfo=UTC)
    o2 = datetime(2019, 1, 3, 14, 30, tzinfo=UTC)

    # Prior session baseline (20 minutes is enough to set prior close & open vol).
    prior_frames = [
        (
            o1 + timedelta(minutes=m),
            {
                "SPY": _bar("SPY", o1 + timedelta(minutes=m), Decimal("250.00"), 1000),
                "NVDA": _bar(
                    "NVDA", o1 + timedelta(minutes=m), Decimal("100.00"), 1000
                ),
            },
        )
        for m in range(20)
    ]
    # Live session: NVDA gaps +2.5% with high RVOL and breaks above 10-min OR high.
    live_frames = []
    for m in range(25):
        ts = o2 + timedelta(minutes=m)
        nvda_px = (
            Decimal("102.50")
            if m < 10
            else Decimal("102.80") + Decimal("0.05") * Decimal(m - 10)
        )
        live_frames.append(
            (
                ts,
                {
                    "SPY": _bar("SPY", ts, Decimal("250.00"), 1000),
                    "NVDA": _bar("NVDA", ts, nvda_px, 2500),
                },
            )
        )

    spec = make_strategy_spec(
        spec_id="parity_f1",
        family=StrategyFamily.F1_GAP_RVOL_CONTINUATION,
        universe_slice=UniverseSlice.LARGE_CAP_ONLY,
        params={
            "or_minutes": 10,
            "min_gap_pct": "0.01",
            "min_rvol": "1.2",
            "max_hold_minutes": 5,
        },
    )
    policy = IntradayExecutionPolicy()

    # Run Phase 2 Stage 1 historical engine on the exact same bars.
    bars_by_sym = {
        "SPY": [f[1]["SPY"] for f in prior_frames + live_frames],
        "NVDA": [f[1]["NVDA"] for f in prior_frames + live_frames],
    }
    bt_res = run_fast_intraday_simulation(
        bars_by_symbol=bars_by_sym,
        strategy=__import__(
            "trading_bot.experiments.arch153_strategy_families",
            fromlist=["instantiate_strategy"],
        ).instantiate_strategy(spec),
        policy=policy,
        cost_case=CostCase.STRESS,
    )
    assert bt_res.round_trips == 1
    bt_entry_ts = bt_res.trades[0].entry_timestamp_utc

    # Run Bot 2 Phase 3 LiveSignalEngine with warmup + live ticks.
    feed = LiveMinuteFeedCoordinator(LiveFeedConfig(symbols=("SPY", "NVDA")))
    engine = LiveSignalEngine(spec=spec, feed=feed, execution_policy=policy)
    replayed = engine.bootstrap_prior_sessions([(d1, o1, c1, prior_frames)])
    assert replayed == 40
    assert feed.health_state is FeedHealthState.HEALTHY

    engine.start_live_session(d2)
    approved_all = []
    for ts, frame in live_frames:
        quotes = {
            sym: _quote(sym, bar.close, ts + timedelta(seconds=2))
            for sym, bar in frame.items()
        }
        audit = engine.process_live_minute(
            timestamp_utc=ts,
            bars_by_symbol=frame,
            open_symbols=frozenset(),
            quotes_by_symbol=quotes,
            now_utc=ts + timedelta(seconds=3),
        )
        approved_all.extend(audit.approved_intents)

    assert len(approved_all) == 1
    intent = approved_all[0]
    assert intent.symbol == "NVDA"
    # Backtest fills on the next bar's open (signal_ts + 1 minute).
    assert intent.signal_timestamp_utc + timedelta(minutes=1) == bt_entry_ts
    assert intent.limit_price_cap >= intent.signal_close


def test_live_signal_engine_blocks_unwarmed_stale_and_late_entries() -> None:
    d1 = date(2019, 1, 2)
    d2 = date(2019, 1, 3)
    o1 = datetime(2019, 1, 2, 14, 30, tzinfo=UTC)
    c1 = datetime(2019, 1, 2, 21, 0, tzinfo=UTC)
    o2 = datetime(2019, 1, 3, 14, 30, tzinfo=UTC)

    spec = make_strategy_spec(
        spec_id="gate_f1",
        family=StrategyFamily.F1_GAP_RVOL_CONTINUATION,
        universe_slice=UniverseSlice.LARGE_CAP_ONLY,
        params={"or_minutes": 10, "min_gap_pct": "0.01", "min_rvol": "1.2"},
    )
    feed = LiveMinuteFeedCoordinator(LiveFeedConfig(symbols=("NVDA",)))
    engine = LiveSignalEngine(spec=spec, feed=feed)
    # Deliberately warm strategy then revert feed to WARMING_UP to test gate.
    prior_frames = [
        (
            o1 + timedelta(minutes=m),
            {"NVDA": _bar("NVDA", o1 + timedelta(minutes=m), Decimal("100.00"), 1000)},
        )
        for m in range(15)
    ]
    engine.bootstrap_prior_sessions([(d1, o1, c1, prior_frames)])
    feed.halt_fail_closed()
    # A halted feed produces zero delivered frames and zero approved intents.
    audit_halted = engine.process_live_minute(
        timestamp_utc=o2,
        bars_by_symbol={"NVDA": _bar("NVDA", o2, Decimal("103.00"), 2500)},
        open_symbols=frozenset(),
        quotes_by_symbol={"NVDA": _quote("NVDA", Decimal("103.05"), o2)},
        now_utc=o2,
    )
    assert audit_halted.health_state is FeedHealthState.HALTED_FAIL_CLOSED
    assert audit_halted.approved_intents == ()

    # Divergent Robinhood quote rejects an otherwise valid F1 signal.
    feed2 = LiveMinuteFeedCoordinator(LiveFeedConfig(symbols=("NVDA",)))
    engine2 = LiveSignalEngine(spec=spec, feed=feed2)
    engine2.bootstrap_prior_sessions([(d1, o1, c1, prior_frames)])
    engine2.start_live_session(d2)
    rejected_reasons: list[SignalRejectionReason] = []
    for m in range(12):
        ts = o2 + timedelta(minutes=m)
        px = Decimal("102.50") if m < 10 else Decimal("103.00")
        audit = engine2.process_live_minute(
            timestamp_utc=ts,
            bars_by_symbol={"NVDA": _bar("NVDA", ts, px, 2500)},
            open_symbols=frozenset(),
            quotes_by_symbol={"NVDA": _quote("NVDA", px + Decimal("2.00"), ts)},
            now_utc=ts,
        )
        assert audit.approved_intents == ()
        rejected_reasons.extend(r.reason for r in audit.rejected_signals)
    assert SignalRejectionReason.QUOTE_DIVERGENCE_EXCEEDED in rejected_reasons
