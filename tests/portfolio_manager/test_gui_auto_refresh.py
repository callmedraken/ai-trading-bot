"""Unit and headless Qt tests for PM-GUI-AUTO-REFRESH-Q1."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from trading_bot.portfolio_manager.application import (
    _parser,
    build_application_window,
    build_synthetic_service,
)
from trading_bot.portfolio_manager.gui_auto_refresh import (
    AutoRefreshResult,
    GuiAutoRefreshError,
    PrimeReviewController,
    StandbyPrimeState,
    format_countdown,
    reconnect_robinhood_read_only,
    refresh_live_shadow_inputs,
)
from trading_bot.portfolio_manager.gui_preferences import (
    DEFAULT_PM_DATA_ROOT,
    PREFERENCES_SCHEMA,
    GuiPreferencesError,
    PortfolioManagerPreferences,
    load_preferences,
    parse_universe_text,
    resolve_data_dirs,
    save_preferences,
)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_preferences_defaults_save_and_round_trip(tmp_path: Path) -> None:
    assert DEFAULT_PM_DATA_ROOT == Path(r"F:\AI\PortfolioManagerData")
    dirs = resolve_data_dirs(tmp_path)
    assert dirs.preferences_file == tmp_path / "config" / "user_preferences.json"

    default_prefs = load_preferences(tmp_path)
    assert default_prefs.theme == "dark"
    assert default_prefs.shadow_strategy == "low_turn_dual_trend"
    assert default_prefs.universe == ("SPY", "QQQ", "SHY", "IEF")
    assert default_prefs.withdrawal_reserve_pct == Decimal("10")
    assert default_prefs.whole_shares_only is False

    custom = PortfolioManagerPreferences(
        theme="light",
        shadow_strategy="strategy_k",
        universe=("SPY", "QQQ", "TLT"),
        withdrawal_reserve_pct=Decimal("15.5"),
        open_buffer_minutes=10,
        close_buffer_minutes=10,
        whole_shares_only=True,
        poll_interval_seconds=15.0,
    )
    saved = save_preferences(custom, tmp_path)
    assert saved.exists()
    raw = json.loads(saved.read_text(encoding="utf-8"))
    assert raw["schema"] == PREFERENCES_SCHEMA
    assert load_preferences(tmp_path) == custom


def test_preferences_validation_and_corrupted_file_fail_closed(tmp_path: Path) -> None:
    assert parse_universe_text(" spy, qqq , SPY , shy ") == ("SPY", "QQQ", "SHY")
    with pytest.raises(GuiPreferencesError, match="UNIVERSE_EMPTY"):
        parse_universe_text(" , ")
    with pytest.raises(GuiPreferencesError, match="INVALID_UNIVERSE_SYMBOL"):
        parse_universe_text("SPY,bad symbol!")
    with pytest.raises(
        GuiPreferencesError, match="WITHDRAWAL_RESERVE_PCT_OUT_OF_RANGE"
    ):
        PortfolioManagerPreferences(withdrawal_reserve_pct=Decimal("55"))
    with pytest.raises(GuiPreferencesError, match="INVALID_THEME"):
        PortfolioManagerPreferences(theme="neon")

    dirs = resolve_data_dirs(tmp_path)
    dirs.ensure_exists()
    dirs.preferences_file.write_text("{bad json", encoding="utf-8")
    with pytest.raises(GuiPreferencesError, match="PREFERENCES_READ_FAILED"):
        load_preferences(tmp_path)


def test_refresh_live_shadow_inputs_read_only_pipeline(tmp_path: Path) -> None:
    prefs = PortfolioManagerPreferences(
        theme="dark",
        shadow_strategy="low_turn_dual_trend",
        universe=("SPY", "QQQ", "SHY", "IEF"),
        withdrawal_reserve_pct=Decimal("10"),
    )
    calls: list[str] = []
    fake_service = build_synthetic_service(state_root=tmp_path / "svc")

    def fake_acquire(
        *, output_dir: Path, as_of_utc: datetime, universe: tuple[str, ...]
    ):
        calls.append("acquire")
        output_dir.mkdir(parents=True, exist_ok=True)
        return {"valuation_session": "2026-12-11", "universe": list(universe)}

    def fake_admit(*, packet_dir: Path, as_of_utc: datetime, universe: tuple[str, ...]):
        calls.append("admit")
        return {
            "shadow_market_inputs_admitted": True,
            "valuation_session": "2026-12-11",
        }

    def fake_capture(*, output_file: Path, symbols: tuple[str, ...], **_kwargs):
        calls.append("capture")
        output_file.write_text("{}", encoding="utf-8")
        return {
            "account_fingerprint": "a" * 64,
            "quotes_count": len(symbols),
            "orders_placed": 0,
        }

    def fake_builder(args, **_kwargs):
        calls.append("build")
        assert args.mode == "shadow"
        assert args.shadow_strategy == "low_turn_dual_trend"
        assert args.withdrawal_reserve_pct == Decimal("10")
        assert args.universe == "SPY,QQQ,SHY,IEF"
        assert args.whole_shares_only is False
        return fake_service

    result = refresh_live_shadow_inputs(
        data_root=tmp_path,
        preferences=prefs,
        clock=lambda: datetime(2026, 12, 14, 15, 0, tzinfo=UTC),
        acquire_fn=fake_acquire,
        admit_fn=fake_admit,
        capture_fn=fake_capture,
        service_builder=fake_builder,
    )
    assert calls == ["acquire", "admit", "capture", "build"]
    assert result.orders_placed == 0
    assert result.valuation_session == "2026-12-11"
    assert result.quotes_count == 4
    assert result.service is fake_service


def test_refresh_and_reconnect_fail_closed_on_nonzero_orders(tmp_path: Path) -> None:
    prefs = PortfolioManagerPreferences()
    with pytest.raises(GuiAutoRefreshError, match="NONZERO_ORDERS"):
        refresh_live_shadow_inputs(
            data_root=tmp_path,
            preferences=prefs,
            clock=lambda: datetime(2026, 12, 14, 15, 0, tzinfo=UTC),
            acquire_fn=lambda **_kw: {"valuation_session": "2026-12-11"},
            admit_fn=lambda **_kw: {"valuation_session": "2026-12-11"},
            capture_fn=lambda **_kw: {"orders_placed": 1},
            service_builder=lambda *_a, **_kw: build_synthetic_service(
                state_root=tmp_path / "svc"
            ),
        )
    with pytest.raises(GuiAutoRefreshError, match="NONZERO_ORDERS"):
        reconnect_robinhood_read_only(
            data_root=tmp_path,
            symbols=("SPY",),
            capture_fn=lambda **_kw: {"orders_placed": 1},
        )


def test_prime_review_controller_waits_then_refreshes_on_open(tmp_path: Path) -> None:
    assert format_countdown(90061) == "1d 1h 1m"
    assert format_countdown(3665) == "1h 1m"
    assert format_countdown(125) == "2m 5s"
    assert format_countdown(9) == "9s"

    # Tick 1: Monday 2026-12-14 14:20 UTC (9:20 AM ET -> pre-market, closed)
    # Tick 2: Monday 2026-12-14 14:40 UTC (9:40 AM ET -> open with 5m buffer)
    ticks = iter(
        [
            datetime(2026, 12, 14, 14, 20, tzinfo=UTC),
            datetime(2026, 12, 14, 14, 40, tzinfo=UTC),
        ]
    )
    fake_service = build_synthetic_service(state_root=tmp_path / "svc")
    updates = []

    def fake_refresh() -> AutoRefreshResult:
        return AutoRefreshResult(
            packet_dir=tmp_path / "pkt",
            observation_file=tmp_path / "obs.json",
            refreshed_at_utc=datetime(2026, 12, 14, 14, 40, tzinfo=UTC),
            valuation_session="2026-12-11",
            account_fingerprint="b" * 64,
            quotes_count=4,
            orders_placed=0,
            service=fake_service,
        )

    controller = PrimeReviewController(
        refresh_fn=fake_refresh,
        open_buffer_minutes=5,
        close_buffer_minutes=5,
        poll_interval_seconds=0.02,
        clock=lambda: next(ticks),
        on_update=updates.append,
    )
    final = controller.run_until_open()
    assert final.state is StandbyPrimeState.COMPLETED
    assert final.waited_cycles == 1
    assert final.refresh_result is not None
    assert final.refresh_result.orders_placed == 0
    assert any(u.state is StandbyPrimeState.WAITING_FOR_OPEN for u in updates)


def test_prime_review_controller_cancel_stops_immediately() -> None:
    called = False

    def should_not_run() -> AutoRefreshResult:
        nonlocal called
        called = True
        raise AssertionError("refresh should not run when cancelled")

    controller = PrimeReviewController(
        refresh_fn=should_not_run,
        poll_interval_seconds=5.0,
        clock=lambda: datetime(2026, 12, 13, 18, 0, tzinfo=UTC),
    )
    controller.cancel()
    final = controller.run_until_open()
    assert final.state is StandbyPrimeState.CANCELLED
    assert called is False


def test_operational_window_auto_refresh_preferences_prime_and_oauth(
    tmp_path: Path,
) -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QThreadPool
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    initial_service = build_synthetic_service(state_root=tmp_path / "svc1")
    refreshed_service = build_synthetic_service(state_root=tmp_path / "svc2")
    refresh_calls: list[PortfolioManagerPreferences] = []
    oauth_calls: list[PortfolioManagerPreferences] = []

    def fake_auto_refresh(prefs: PortfolioManagerPreferences) -> AutoRefreshResult:
        refresh_calls.append(prefs)
        return AutoRefreshResult(
            packet_dir=tmp_path / "pkt",
            observation_file=tmp_path / "obs.json",
            refreshed_at_utc=datetime(2026, 12, 14, 15, 0, tzinfo=UTC),
            valuation_session="2026-12-11",
            account_fingerprint="c" * 64,
            quotes_count=len(prefs.universe),
            orders_placed=0,
            service=refreshed_service,
        )

    def fake_oauth_reconnect(prefs: PortfolioManagerPreferences) -> dict[str, object]:
        oauth_calls.append(prefs)
        return {
            "connected": True,
            "read_only": True,
            "orders_placed": 0,
            "quotes_count": len(prefs.universe),
        }

    window = build_application_window(
        initial_service,
        demo_mode=None,
        theme="dark",
        data_root=tmp_path,
        preferences=PortfolioManagerPreferences(
            theme="dark", poll_interval_seconds=1.0
        ),
        auto_refresh_fn=fake_auto_refresh,
        oauth_reconnect_fn=fake_oauth_reconnect,
        standby_clock=lambda: datetime(2026, 12, 14, 15, 0, tzinfo=UTC),
    )
    try:
        assert window._auto_refresh_button is not None
        assert window._prime_dry_run_button is not None
        assert window._reconnect_robinhood_button is not None

        # 1. Save preferences via Settings UI
        window._pref_universe.setText("SPY, QQQ")
        window._save_preferences_button.click()
        persisted = load_preferences(tmp_path)
        assert persisted.universe == ("SPY", "QQQ")
        assert "Preferences saved:" in window._preferences_status.text()

        # 2. Trigger one-click live shadow refresh (strictly read-only)
        window._auto_refresh_button.click()
        assert QThreadPool.globalInstance().waitForDone(5000)
        app.processEvents()
        assert len(refresh_calls) == 1
        assert refresh_calls[0].universe == ("SPY", "QQQ")
        assert window._service is refreshed_service
        assert "0 orders placed" in window._standby_status_label.text()

        # 3. Trigger in-app prime dry-run (immediately open on mock clock)
        window._prime_dry_run_button.click()
        assert QThreadPool.globalInstance().waitForDone(5000)
        app.processEvents()
        assert len(refresh_calls) == 2
        assert window._prime_dry_run_button.text() == "Prime dry-run"
        assert "Primed dry-run complete" in window._standby_status_label.text()

        # 4. Trigger Diagnostics Reconnect Robinhood (read-only)
        window._reconnect_robinhood_button.click()
        assert QThreadPool.globalInstance().waitForDone(5000)
        app.processEvents()
        assert len(oauth_calls) == 1
        assert window._oauth_reconnect_label is not None
        assert "0 orders placed" in window._oauth_reconnect_label.text()
    finally:
        window.close()
        app.processEvents()
        initial_service.stop()
        refreshed_service.stop()


def test_cli_parser_accepts_data_root() -> None:
    parsed = _parser().parse_args(
        ["--mode", "shadow", "--data-root", r"F:\AI\PortfolioManagerData"]
    )
    assert parsed.data_root == Path(r"F:\AI\PortfolioManagerData")


def test_default_adapters_match_real_function_signatures(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from datetime import date
    from types import SimpleNamespace

    from trading_bot.portfolio_manager import (
        gui_auto_refresh,
        live_shadow_capture,
        operational_market_inputs,
    )

    seen: dict[str, object] = {}

    def fake_acquire(**kwargs):
        seen["acquire"] = kwargs
        return {"valuation_session": kwargs["valuation_session"].isoformat()}

    def fake_admit(packet_dir, **kwargs):
        seen["admit"] = (packet_dir, kwargs)
        return SimpleNamespace(valuation_session=date(2026, 12, 11)), object()

    def fake_capture(**kwargs):
        seen["capture"] = kwargs
        return SimpleNamespace(
            account_fingerprint="a" * 64,
            observed_at="2026-12-13T20:00:00Z",
            positions_count=0,
            orders_count=0,
            quotes_count=4,
            orders_placed=0,
            read_only=True,
            validated=True,
        )

    monkeypatch.setattr(
        operational_market_inputs,
        "acquire_operational_dual_basis_market_inputs",
        fake_acquire,
    )
    monkeypatch.setattr(
        operational_market_inputs,
        "admit_operational_market_input_packet",
        fake_admit,
    )
    monkeypatch.setattr(
        live_shadow_capture,
        "_build_default_windows_transport",
        lambda **_kw: "FAKE_TRANSPORT",
    )
    monkeypatch.setattr(
        live_shadow_capture,
        "capture_live_shadow_observation_json",
        fake_capture,
    )

    as_of = datetime(2026, 12, 13, 22, 0, tzinfo=UTC)
    acq = gui_auto_refresh._default_acquire_alpaca(
        output_dir=tmp_path / "pkt",
        as_of_utc=as_of,
        universe=("SPY", "QQQ", "SHY", "IEF"),
    )
    assert isinstance(seen["acquire"]["valuation_session"], date)
    assert acq["valuation_session"] == "2026-12-11"

    adm = gui_auto_refresh._default_admit_alpaca(
        packet_dir=tmp_path / "pkt",
        as_of_utc=as_of,
        universe=("SPY", "QQQ", "SHY", "IEF"),
    )
    assert seen["admit"][1]["expected_universe"] == ("SPY", "QQQ", "SHY", "IEF")
    assert adm["valuation_session"] == "2026-12-11"

    cap = gui_auto_refresh._default_capture_robinhood(
        output_file=tmp_path / "obs.json",
        symbols=("SPY", "QQQ", "SHY", "IEF"),
        redirect_uri="http://127.0.0.1:8765/robinhood/callback",
        timeout_seconds=120.0,
    )
    assert seen["capture"]["transport"] == "FAKE_TRANSPORT"
    assert cap["orders_placed"] == 0
    assert cap["quotes_count"] == 4
