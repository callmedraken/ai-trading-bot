"""Focused synthetic tests for Arch 153 strategy families, DSR discovery & operator.

Zero network, credential, broker, or 2024+ data access.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from trading_bot.experiments.arch153_data_operator import (
    ARCH153_ACQUISITION_INTERLOCK,
    ARCH153_HOLDOUT_2026_INTERLOCK,
    ARCH153_HOLDOUT_INTERLOCK,
    AlpacaSipBarsFetcher,
    Arch153DataOperatorError,
    build_acquisition_plan,
    execute_arch153_acquisition,
    execute_arch153_holdout_2026_acquisition,
    execute_arch153_holdout_acquisition,
)
from trading_bot.experiments.arch153_data_operator import (
    main as operator_main,
)
from trading_bot.experiments.arch153_discovery_runner import (
    FailureModeCode,
    SurvivalPolicy,
    campaign_report_to_dict,
    compute_deflated_sharpe_ratio,
    run_discovery_campaign,
)
from trading_bot.experiments.arch153_fast_engine import (
    CostCase,
    IntradayExecutionPolicy,
    run_decimal_parity_simulation,
    run_fast_intraday_simulation,
    verify_stage_parity,
)
from trading_bot.experiments.arch153_intraday_universe import (
    ARCH153_PRIOR_INTRADAY_TRIALS,
    Arch153UniverseError,
    SparseMinuteBar,
    read_sparse_symbol_gzip_csv,
)
from trading_bot.experiments.arch153_strategy_families import (
    StrategyFamily,
    UniverseSlice,
    default_generation1_specs,
    instantiate_strategy,
    make_strategy_spec,
)


def _session_bars(
    symbol: str,
    session_date: date,
    prices: Sequence[Decimal],
    *,
    volumes: Sequence[int] | None = None,
    open_utc_hour: int = 14,
    open_utc_minute: int = 30,
) -> list[SparseMinuteBar]:
    """Build regular-session 1-minute bars starting at 09:30 ET (EST = 14:30 UTC)."""
    start = datetime(
        session_date.year,
        session_date.month,
        session_date.day,
        open_utc_hour,
        open_utc_minute,
        tzinfo=UTC,
    )
    bars: list[SparseMinuteBar] = []
    for idx, px in enumerate(prices):
        vol = volumes[idx] if volumes is not None else 1000
        lo = px - Decimal("0.10")
        hi = px + Decimal("0.15")
        bars.append(
            SparseMinuteBar(
                symbol=symbol,
                timestamp_utc=start + timedelta(minutes=idx),
                open=px,
                high=hi,
                low=lo,
                close=px + Decimal("0.05"),
                volume=vol,
            )
        )
    return bars


def _build_two_session_dataset() -> dict[str, list[SparseMinuteBar]]:
    """Build deterministic 2-session synthetic data (2019-01-02 & 2019-01-03, EST)."""
    d1 = date(2019, 1, 2)
    d2 = date(2019, 1, 3)

    # Session 1: steady baseline (390 minutes: 14:30 to 20:59 UTC).
    spy_d1 = _session_bars("SPY", d1, [Decimal("250.00")] * 390, volumes=[1000] * 390)
    nvda_d1 = _session_bars("NVDA", d1, [Decimal("100.00")] * 390, volumes=[1000] * 390)

    # Session 2: SPY flat, NVDA gaps up +2%, high RVOL, trends up through afternoon.
    spy_d2 = _session_bars("SPY", d2, [Decimal("250.00")] * 390, volumes=[1000] * 390)
    nvda_prices_d2: list[Decimal] = []
    nvda_vols_d2: list[int] = []
    for m in range(390):
        # Gap to 102.50, compress first 15m around 102.50-102.60, then steady rally.
        if m < 15:
            px = Decimal("102.50") + Decimal("0.01") * Decimal(m % 3)
            vol = 2000
        elif m < 60:
            px = Decimal("102.70") + Decimal("0.05") * Decimal(m - 15)
            vol = 3000
        elif m < 100:
            # Brief pullback then recovery.
            px = Decimal("104.90") - Decimal("0.02") * Decimal(m - 60)
            vol = 1500
        else:
            px = Decimal("104.10") + Decimal("0.03") * Decimal(m - 100)
            vol = 2000
        nvda_prices_d2.append(px)
        nvda_vols_d2.append(vol)
    nvda_d2 = _session_bars("NVDA", d2, nvda_prices_d2, volumes=nvda_vols_d2)
    return {
        "SPY": spy_d1 + spy_d2,
        "NVDA": nvda_d1 + nvda_d2,
    }


def test_default_generation1_specs_are_unique_and_deterministic() -> None:
    specs = default_generation1_specs()
    assert len(specs) == 15
    assert len({s.spec_id for s in specs}) == 15
    assert {s.family for s in specs} == set(StrategyFamily)
    assert {s.universe_slice for s in specs} == set(UniverseSlice)
    # Deterministic UUID5/SHA-256 identity across repeated calls.
    specs_again = default_generation1_specs()
    assert [s.identity() for s in specs] == [s.identity() for s in specs_again]


def test_all_five_strategy_families_satisfy_stage1_stage2_parity() -> None:
    dataset = _build_two_session_dataset()
    policy = IntradayExecutionPolicy(
        initial_equity=Decimal("100000"),
        max_concurrent_positions=2,
        position_fraction=Decimal("0.50"),
    )
    specs = (
        make_strategy_spec(
            spec_id="t_f1",
            family=StrategyFamily.F1_GAP_RVOL_CONTINUATION,
            universe_slice=UniverseSlice.HYBRID,
            params={"or_minutes": 10, "min_gap_pct": "0.01", "min_rvol": "1.2"},
        ),
        make_strategy_spec(
            spec_id="t_f2",
            family=StrategyFamily.F2_RELATIVE_STRENGTH_ROTATION,
            universe_slice=UniverseSlice.LARGE_CAP_ONLY,
            params={"warmup_minutes": 30, "min_excess_return": "0.005"},
        ),
        make_strategy_spec(
            spec_id="t_f3",
            family=StrategyFamily.F3_VOL_COMPRESSION_ORB,
            universe_slice=UniverseSlice.HYBRID,
            params={"or_minutes": 15, "max_compression_ratio": "5.0"},
        ),
        make_strategy_spec(
            spec_id="t_f4",
            family=StrategyFamily.F4_TREND_FLUSH_REVERSION,
            universe_slice=UniverseSlice.HYBRID,
            params={"min_flush_pct": "0.0005", "start_minutes": 10},
        ),
        make_strategy_spec(
            spec_id="t_f5",
            family=StrategyFamily.F5_AFTERNOON_DRIFT,
            universe_slice=UniverseSlice.HYBRID,
            params={"min_session_gain": "0.01", "consolidation_lookback_bars": 15},
        ),
    )

    triggered_families = 0
    for spec in specs:
        s1 = run_fast_intraday_simulation(
            bars_by_symbol=dataset,
            strategy=instantiate_strategy(spec),
            policy=policy,
            cost_case=CostCase.STRESS,
        )
        s2 = run_decimal_parity_simulation(
            bars_by_symbol=dataset,
            strategy=instantiate_strategy(spec),
            policy=policy,
            cost_case=CostCase.STRESS,
        )
        parity = verify_stage_parity(s1, s2)
        assert parity.passed, f"Parity failed for {spec.spec_id}: {parity.mismatches}"
        if s1.round_trips > 0:
            triggered_families += 1
            # Verify ETF vs. Large-Cap attribution sums to total round trips.
            assert (
                s1.etf_attribution.round_trips + s1.equity_attribution.round_trips
                == s1.round_trips
            )
    assert triggered_families >= 4


def test_deflated_sharpe_ratio_penalizes_more_trials() -> None:
    daily = [
        (
            date(2019, 1, 2) + timedelta(days=i),
            Decimal("0.0020") if i % 3 != 0 else Decimal("-0.0010"),
        )
        for i in range(60)
    ]
    dsr_small = compute_deflated_sharpe_ratio(daily, total_trials=10)
    dsr_large = compute_deflated_sharpe_ratio(daily, total_trials=200)
    assert dsr_small.annualized_sharpe == dsr_large.annualized_sharpe
    assert dsr_large.expected_max_sharpe_null > dsr_small.expected_max_sharpe_null
    assert dsr_large.deflated_sharpe_ratio < dsr_small.deflated_sharpe_ratio


def test_discovery_campaign_accounts_for_prior_trials_and_runs_parity() -> None:
    dataset = _build_two_session_dataset()
    specs = (
        make_strategy_spec(
            spec_id="gen1_f1_nvda",
            family=StrategyFamily.F1_GAP_RVOL_CONTINUATION,
            universe_slice=UniverseSlice.LARGE_CAP_ONLY,
            params={"or_minutes": 10, "min_gap_pct": "0.01", "min_rvol": "1.2"},
        ),
        make_strategy_spec(
            spec_id="gen1_f1_etf_only",
            family=StrategyFamily.F1_GAP_RVOL_CONTINUATION,
            universe_slice=UniverseSlice.ETF_ONLY,
            params={"or_minutes": 10, "min_gap_pct": "0.01", "min_rvol": "1.2"},
        ),
    )
    report = run_discovery_campaign(
        generation_id="G1_SYNTH",
        specs=specs,
        bars_by_symbol=dataset,
        survival_policy=SurvivalPolicy(
            min_round_trips=1,
            min_positive_folds=1,
            max_stress_drawdown=Decimal("0.20"),
            min_stress_dsr=Decimal("0.0"),
            parity_top_k=2,
        ),
    )
    assert report.prior_trials == ARCH153_PRIOR_INTRADAY_TRIALS
    assert report.total_trials == ARCH153_PRIOR_INTRADAY_TRIALS + 2
    assert len(report.evaluations) == 2

    ev_nvda, ev_etf = report.evaluations
    assert ev_nvda.spec.spec_id == "gen1_f1_nvda"
    assert ev_nvda.stress_round_trips >= 1
    assert ev_nvda.parity_report is not None and ev_nvda.parity_report.passed
    assert ev_nvda.equity_attribution.round_trips == ev_nvda.stress_round_trips
    assert ev_nvda.etf_attribution.round_trips == 0

    # ETF-only slice should not trade NVDA and should diagnose ZERO_TRADES.
    assert ev_etf.stress_round_trips == 0
    assert FailureModeCode.ZERO_TRADES in ev_etf.failure_modes

    # Deterministic serialization & identical report SHA-256 on replay.
    report2 = run_discovery_campaign(
        generation_id="G1_SYNTH",
        specs=specs,
        bars_by_symbol=dataset,
        survival_policy=SurvivalPolicy(
            min_round_trips=1,
            min_positive_folds=1,
            max_stress_drawdown=Decimal("0.20"),
            min_stress_dsr=Decimal("0.0"),
            parity_top_k=2,
        ),
    )
    assert report.report_sha256 == report2.report_sha256
    assert report.report_uuid == report2.report_uuid
    as_dict = campaign_report_to_dict(report)
    assert as_dict["total_trials"] == ARCH153_PRIOR_INTRADAY_TRIALS + 2


class _FakeFetcher:
    def __init__(self, bars_map: dict[str, list[SparseMinuteBar]]) -> None:
        self._bars_map = bars_map
        self.called_symbols: list[str] = []

    def fetch_symbol_bars(
        self, symbol: str, start_date: date, end_date_inclusive: date
    ) -> Sequence[SparseMinuteBar]:
        self.called_symbols.append(symbol)
        return self._bars_map.get(symbol, [])


def test_data_operator_firewall_interlock_reuse_and_custody(tmp_path: Path) -> None:
    custody_root = tmp_path / "arch153_custody"

    # Reject 2024+ sealed holdout dates fail-closed.
    with pytest.raises(Arch153DataOperatorError, match="SEALED_2024_PLUS"):
        build_acquisition_plan(
            custody_root=custody_root,
            symbols=("SPY", "NVDA"),
            start_date=date(2016, 1, 1),
            end_date_inclusive=date(2024, 1, 2),
        )

    # Reject protected repo/worktree custody roots fail-closed.
    with pytest.raises(Arch153DataOperatorError, match="PROTECTED_REPO"):
        build_acquisition_plan(
            custody_root=Path(r"F:\AI\ai-trading-bot\bad_custody"),
            symbols=("SPY",),
        )

    plan = build_acquisition_plan(
        custody_root=custody_root,
        symbols=("SPY", "NVDA"),
        start_date=date(2019, 1, 2),
        end_date_inclusive=date(2019, 1, 2),
        reusable_symbols=("SPY",),
    )
    assert plan.reused_symbols == ("SPY",)
    assert plan.fetch_symbols == ("NVDA",)

    spy_bars = _session_bars("SPY", date(2019, 1, 2), [Decimal("250.00")] * 5)
    # Include a pre-market bar (14:00 UTC = 09:00 ET) that must be filtered out.
    premarket_nvda = SparseMinuteBar(
        symbol="NVDA",
        timestamp_utc=datetime(2019, 1, 2, 14, 0, tzinfo=UTC),
        open=Decimal("100.00"),
        high=Decimal("100.10"),
        low=Decimal("99.90"),
        close=Decimal("100.05"),
        volume=500,
    )
    nvda_bars = [premarket_nvda] + _session_bars(
        "NVDA", date(2019, 1, 2), [Decimal("100.00")] * 5
    )
    fetcher = _FakeFetcher({"NVDA": nvda_bars})

    # Wrong interlock must fail closed.
    with pytest.raises(Arch153DataOperatorError, match="INVALID_ACQUISITION_INTERLOCK"):
        execute_arch153_acquisition(
            interlock="WRONG",
            plan=plan,
            fetcher=fetcher,
            reused_symbol_loader=lambda sym: spy_bars,
        )

    summary = execute_arch153_acquisition(
        interlock=ARCH153_ACQUISITION_INTERLOCK,
        plan=plan,
        fetcher=fetcher,
        reused_symbol_loader=lambda sym: spy_bars,
    )
    # SPY was reused without invoking fetcher; NVDA had its pre-market bar filtered.
    assert fetcher.called_symbols == ["NVDA"]
    assert summary.reused_symbols == ("SPY",)
    assert summary.fetched_symbols == ("NVDA",)
    assert summary.total_observed_bars == 10
    assert summary.manifest_path.is_file()

    # Round-trip authenticate written gzipped CSV custody.
    for comm in summary.manifest.symbol_commitments:
        loaded = read_sparse_symbol_gzip_csv(custody_root=custody_root, commitment=comm)
        assert len(loaded) == 5

    # Pre-2016 UTC-midnight overlap bar (2016-01-01T00:00Z = 2015-12-31 19:00 ET)
    # is ignored rather than failing acquisition, while 2024+ bars fail closed.
    from trading_bot.experiments.arch153_data_operator import (
        filter_regular_session_bars,
    )

    overlap_2015_bar = SparseMinuteBar(
        symbol="SPY",
        timestamp_utc=datetime(2016, 1, 1, 0, 0, tzinfo=UTC),
        open=Decimal("203.00"),
        high=Decimal("203.10"),
        low=Decimal("202.90"),
        close=Decimal("203.05"),
        volume=500,
    )
    filtered_overlap = filter_regular_session_bars(
        "SPY",
        [overlap_2015_bar, spy_bars[0]],
        start_date=date(2016, 1, 1),
        end_date_inclusive=date(2019, 12, 31),
    )
    assert len(filtered_overlap) == 1
    assert filtered_overlap[0].timestamp_utc == spy_bars[0].timestamp_utc

    # If a rogue provider returns a 2024 bar, operator must fail closed.
    bad_root = tmp_path / "arch153_bad_2024"
    bad_plan = build_acquisition_plan(
        custody_root=bad_root,
        symbols=("NVDA",),
        start_date=date(2019, 1, 2),
        end_date_inclusive=date(2019, 1, 2),
    )
    rogue_2024_bar = SparseMinuteBar(
        symbol="NVDA",
        timestamp_utc=datetime(2024, 1, 2, 14, 30, tzinfo=UTC),
        open=Decimal("500.00"),
        high=Decimal("500.10"),
        low=Decimal("499.90"),
        close=Decimal("500.05"),
        volume=100,
    )
    with pytest.raises(Arch153UniverseError, match="SEALED_STAGE_VIOLATION"):
        execute_arch153_acquisition(
            interlock=ARCH153_ACQUISITION_INTERLOCK,
            plan=bad_plan,
            fetcher=_FakeFetcher({"NVDA": [rogue_2024_bar]}),
        )

    # Effect-free CLI plan command exits 0.
    rc = operator_main(["plan", "--custody-root", str(tmp_path / "dry_run_plan")])
    assert rc == 0


def test_alpaca_fetcher_uses_windows_credential_scope_not_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from trading_bot.review_paper.alpaca_windows_credentials import (
        AlpacaCredentialReadError,
        ScopedAlpacaSecrets,
    )

    # Even if env vars are present, fetcher must never consult os.environ.
    monkeypatch.setenv("APCA_API_KEY_ID", "env-key-should-be-ignored")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "env-secret-should-be-ignored")

    def _failing_reader() -> object:
        raise AlpacaCredentialReadError("unavailable")

    with pytest.raises(
        Arch153DataOperatorError, match="ALPACA_WINDOWS_CREDENTIALS_UNAVAILABLE"
    ):
        AlpacaSipBarsFetcher(credential_reader=_failing_reader)

    with pytest.raises(
        Arch153DataOperatorError, match="INVALID_ALPACA_CREDENTIAL_SCOPE"
    ):
        AlpacaSipBarsFetcher(secrets="plain-string-not-allowed")

    created: list[ScopedAlpacaSecrets] = []

    def _valid_reader() -> ScopedAlpacaSecrets:
        s = ScopedAlpacaSecrets("fake-key", "fake-secret")
        created.append(s)
        return s

    with AlpacaSipBarsFetcher(credential_reader=_valid_reader) as fetcher:
        assert fetcher is not None
    # Exiting context closes the owned ScopedAlpacaSecrets immediately.
    with pytest.raises(AlpacaCredentialReadError, match="closed"):
        created[0].use(lambda k, s: (k, s))


def test_frozen_g2_f1_lc_eod_spec_and_holdout_operator(tmp_path: Path) -> None:
    from trading_bot.experiments.arch153_strategy_families import (
        frozen_g2_f1_lc_eod_spec,
        instantiate_strategy,
    )

    spec = frozen_g2_f1_lc_eod_spec()
    u1, h1 = spec.identity()
    u2, h2 = frozen_g2_f1_lc_eod_spec().identity()
    assert spec.spec_id == "g2_f1_lc_eod"
    assert (u1, h1) == (u2, h2)

    # Verify spy_green_filter blocks entry when SPY is red and fires when green.
    strat = instantiate_strategy(spec)
    d1 = date(2019, 1, 2)
    o1 = datetime(2019, 1, 2, 14, 30, tzinfo=UTC)
    c1 = datetime(2019, 1, 2, 21, 0, tzinfo=UTC)
    strat.on_session_start(d1, o1, c1)
    for m in range(15):
        ts = o1 + timedelta(minutes=m)
        strat.on_minute(
            ts,
            {
                "SPY": SparseMinuteBar(
                    "SPY",
                    ts,
                    Decimal("250"),
                    Decimal("251"),
                    Decimal("249"),
                    Decimal("250"),
                    1000,
                ),
                "NVDA": SparseMinuteBar(
                    "NVDA",
                    ts,
                    Decimal("100"),
                    Decimal("100.5"),
                    Decimal("99.5"),
                    Decimal("100"),
                    1000,
                ),
            },
            frozenset(),
        )

    d2 = date(2019, 1, 3)
    o2 = datetime(2019, 1, 3, 14, 30, tzinfo=UTC)
    c2 = datetime(2019, 1, 3, 21, 0, tzinfo=UTC)
    strat.on_session_start(d2, o2, c2)
    for m in range(15):
        ts = o2 + timedelta(minutes=m)
        strat.on_minute(
            ts,
            {
                "SPY": SparseMinuteBar(
                    "SPY",
                    ts,
                    Decimal("250"),
                    Decimal("250.5"),
                    Decimal("249.5"),
                    Decimal("250"),
                    1000,
                ),
                "NVDA": SparseMinuteBar(
                    "NVDA",
                    ts,
                    Decimal("102"),
                    Decimal("102.5"),
                    Decimal("101.8"),
                    Decimal("102.2"),
                    2000,
                ),
            },
            frozenset(),
        )
    # Minute 15: SPY red (249.5 <= 250) -> blocked even though NVDA breaks OR high.
    ts15 = o2 + timedelta(minutes=15)
    sigs_red = strat.on_minute(
        ts15,
        {
            "SPY": SparseMinuteBar(
                "SPY",
                ts15,
                Decimal("249.6"),
                Decimal("249.8"),
                Decimal("249.4"),
                Decimal("249.5"),
                1000,
            ),
            "NVDA": SparseMinuteBar(
                "NVDA",
                ts15,
                Decimal("102.6"),
                Decimal("103.0"),
                Decimal("102.5"),
                Decimal("102.9"),
                2000,
            ),
        },
        frozenset(),
    )
    assert sigs_red == ()

    # Minute 16: SPY green (250.5 > 250) -> fires 1 pure-EOD-hold signal.
    ts16 = o2 + timedelta(minutes=16)
    sigs_green = strat.on_minute(
        ts16,
        {
            "SPY": SparseMinuteBar(
                "SPY",
                ts16,
                Decimal("250.2"),
                Decimal("250.6"),
                Decimal("250.1"),
                Decimal("250.5"),
                1000,
            ),
            "NVDA": SparseMinuteBar(
                "NVDA",
                ts16,
                Decimal("102.9"),
                Decimal("103.2"),
                Decimal("102.8"),
                Decimal("103.1"),
                2000,
            ),
        },
        frozenset(),
    )
    assert len(sigs_green) == 1
    assert sigs_green[0].symbol == "NVDA"
    assert sigs_green[0].target_price is None
    assert sigs_green[0].trail_distance is None

    # Holdout operator rejects wrong interlock and non-2024-2025 dates fail-closed.
    class _FakeHoldoutFetcher:
        def fetch_holdout_symbol_bars(
            self, symbol: str, start_date: date, end_date_inclusive: date
        ) -> tuple[SparseMinuteBar, ...]:
            del start_date, end_date_inclusive
            ts_h = datetime(2024, 1, 2, 14, 30, tzinfo=UTC)
            return (
                SparseMinuteBar(
                    symbol,
                    ts_h,
                    Decimal("100"),
                    Decimal("101"),
                    Decimal("99"),
                    Decimal("100.5"),
                    500,
                ),
            )

    hold_root = tmp_path / "holdout_2024_2025"
    with pytest.raises(Arch153DataOperatorError, match="INVALID_HOLDOUT_INTERLOCK"):
        execute_arch153_holdout_acquisition(
            interlock="WRONG",
            custody_root=hold_root,
            symbols=("SPY",),
            fetcher=_FakeHoldoutFetcher(),  # type: ignore[arg-type]
        )
    res = execute_arch153_holdout_acquisition(
        interlock=ARCH153_HOLDOUT_INTERLOCK,
        custody_root=hold_root,
        symbols=("SPY",),
        fetcher=_FakeHoldoutFetcher(),  # type: ignore[arg-type]
    )
    assert res["total_observed_bars"] == 1
    assert (hold_root / "manifest.json").is_file()


def test_holdout_2026_operator_guards_and_late_2026_fallback(tmp_path: Path) -> None:
    """2026 holdout operator enforces interlock, date bounds, and session filter."""

    class _Fake2026Fetcher:
        def fetch_holdout_2026_symbol_bars(
            self, symbol: str, start_date: date, end_date_inclusive: date
        ) -> tuple[SparseMinuteBar, ...]:
            del start_date, end_date_inclusive
            return (
                # Published early-2026 regular bar (2026-01-02 09:30 ET = 14:30 UTC)
                SparseMinuteBar(
                    symbol,
                    datetime(2026, 1, 2, 14, 30, tzinfo=UTC),
                    Decimal("500"),
                    Decimal("501"),
                    Decimal("499"),
                    Decimal("500.5"),
                    1000,
                ),
                # Late-2026 regular bar beyond published authority (2026-11-10 10:00 ET)
                SparseMinuteBar(
                    symbol,
                    datetime(2026, 11, 10, 15, 0, tzinfo=UTC),
                    Decimal("510"),
                    Decimal("511"),
                    Decimal("509"),
                    Decimal("510.5"),
                    1000,
                ),
                # Thanksgiving 2026 holiday (2026-11-26) -> must be excluded
                SparseMinuteBar(
                    symbol,
                    datetime(2026, 11, 26, 15, 0, tzinfo=UTC),
                    Decimal("510"),
                    Decimal("511"),
                    Decimal("509"),
                    Decimal("510.5"),
                    1000,
                ),
                # After-hours bar on 2026-11-27 early close (14:00 ET) -> excluded
                SparseMinuteBar(
                    symbol,
                    datetime(2026, 11, 27, 19, 0, tzinfo=UTC),
                    Decimal("510"),
                    Decimal("511"),
                    Decimal("509"),
                    Decimal("510.5"),
                    1000,
                ),
            )

    root26 = tmp_path / "holdout_2026"
    with pytest.raises(
        Arch153DataOperatorError, match="INVALID_HOLDOUT_2026_INTERLOCK"
    ):
        execute_arch153_holdout_2026_acquisition(
            interlock="WRONG",
            custody_root=root26,
            symbols=("SPY",),
            fetcher=_Fake2026Fetcher(),  # type: ignore[arg-type]
        )
    with pytest.raises(
        Arch153DataOperatorError, match="INVALID_HOLDOUT_2026_DATE_WINDOW"
    ):
        execute_arch153_holdout_2026_acquisition(
            interlock=ARCH153_HOLDOUT_2026_INTERLOCK,
            custody_root=root26,
            symbols=("SPY",),
            start_date=date(2025, 12, 31),
            fetcher=_Fake2026Fetcher(),  # type: ignore[arg-type]
        )

    res = execute_arch153_holdout_2026_acquisition(
        interlock=ARCH153_HOLDOUT_2026_INTERLOCK,
        custody_root=root26,
        symbols=("SPY",),
        fetcher=_Fake2026Fetcher(),  # type: ignore[arg-type]
    )
    assert res["total_observed_bars"] == 2
    assert (root26 / "manifest.json").is_file()
    with pytest.raises(
        Arch153DataOperatorError, match="HOLDOUT_2026_MANIFEST_ALREADY_EXISTS"
    ):
        execute_arch153_holdout_2026_acquisition(
            interlock=ARCH153_HOLDOUT_2026_INTERLOCK,
            custody_root=root26,
            symbols=("SPY",),
            fetcher=_Fake2026Fetcher(),  # type: ignore[arg-type]
        )
