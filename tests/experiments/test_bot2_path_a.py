"""Focused unit, isolation, adapter, and UI tests for Bot 2 Path A (`E1c_All24`).

Zero live network or broker calls. Verifies:
- Pure deterministic IBS <= 0.20 ranking, exits-first, sizing, and Decimal isolation
- Multi-day WAL SQLite lot ledger & daily idempotency
- Robinhood shared-account isolation against Bot 1 PM (35.7% symbol overlap)
- Fail-closed reconciliation on unknown broker orders & lot shortfall
- RobinhoodPathAAdapter review-before-place contract & snapshot quote sanity
- Standalone PySide6 Path A desktop window & effect-free CLI `--check`
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Context, Decimal, localcontext
from pathlib import Path

import pytest

from trading_bot.intraday_bot import (
    PATH_A_UNIVERSE,
    ExecutionMode,
    IntradayStateStore,
    PathAConfig,
    PathADailyRunner,
    PathADashboardSnapshot,
    PathADataError,
    PathADesktopController,
    PathAExitReason,
    PathAOpenPosition,
    PathAQuoteSnapshot,
    PathARunnerError,
    PathASymbolSnapshot,
    RobinhoodPathAAdapter,
    RobinhoodPathAAdapterError,
    build_path_a_snapshots,
    compute_path_a_countdown,
    create_path_a_window,
    evaluate_path_a_decision,
    next_path_a_decision_window,
)
from trading_bot.intraday_bot.desktop_app import main as desktop_main
from trading_bot.portfolio_manager.bot_isolation import (
    BotId,
    SharedOrderOwnershipRegistry,
)

_UTC = UTC
_ACCT_FP = "a" * 64


def _snap(
    symbol: str,
    *,
    session_date: date,
    low: str,
    high: str,
    price: str,
    prior_high: str,
    bid: str | None = None,
    ask: str | None = None,
) -> PathASymbolSnapshot:
    return PathASymbolSnapshot(
        symbol=symbol,
        session_date=session_date,
        day_open=Decimal(price),
        day_high=Decimal(high),
        day_low=Decimal(low),
        current_price=Decimal(price),
        prior_day_high=Decimal(prior_high),
        as_of_utc=datetime(
            session_date.year, session_date.month, session_date.day, 20, 50, tzinfo=_UTC
        ),
        bid_price=Decimal(bid) if bid is not None else None,
        ask_price=Decimal(ask) if ask is not None else None,
    )


def _universe_snapshots(
    session_date: date,
    overrides: Mapping[str, PathASymbolSnapshot] | None = None,
) -> dict[str, PathASymbolSnapshot]:
    snaps: dict[str, PathASymbolSnapshot] = {}
    for sym in PATH_A_UNIVERSE:
        snaps[sym] = _snap(
            sym,
            session_date=session_date,
            low="100.00",
            high="110.00",
            price="106.00",  # IBS = 0.60 (not qualifying)
            prior_high="112.00",
        )
    if overrides:
        snaps.update(overrides)
    return snaps


class _FakeRobinhoodTransport:
    """In-memory stand-in for RobinhoodCurrentLiveTransport."""

    def __init__(
        self,
        *,
        equity: str = "100000.00",
        positions: list[dict[str, object]] | None = None,
        open_orders: list[dict[str, object]] | None = None,
        reject_review: bool = False,
    ) -> None:
        self.equity = equity
        self.positions = list(positions or [])
        self.open_orders = list(open_orders or [])
        self.reject_review = reject_review
        self.calls: list[tuple[str, dict[str, object]]] = []
        self._seq = 0

    def get_portfolio(self, arguments: Mapping[str, object]) -> Mapping[str, object]:
        self.calls.append(("get_portfolio", dict(arguments)))
        return {"equity": self.equity}

    def get_equity_positions(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]:
        self.calls.append(("get_equity_positions", dict(arguments)))
        return {"positions": list(self.positions)}

    def get_equity_quotes(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]:
        self.calls.append(("get_equity_quotes", dict(arguments)))
        syms = arguments.get("symbols") or []
        return {
            "quotes": [
                {
                    "symbol": str(s),
                    "last_trade_price": "101.00",
                    "bid_price": "100.99",
                    "ask_price": "101.01",
                }
                for s in syms
            ]
        }

    def get_equity_orders(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]:
        self.calls.append(("get_equity_orders", dict(arguments)))
        return {"orders": list(self.open_orders)}

    def review_equity_order(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]:
        self.calls.append(("review_equity_order", dict(arguments)))
        return {"valid": not self.reject_review, "rejected": self.reject_review}

    def place_equity_order(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]:
        self.calls.append(("place_equity_order", dict(arguments)))
        self._seq += 1
        return {"order_id": f"rh-ord-{self._seq}"}


def test_path_a_strategy_exits_first_ibs_ranking_and_decimal_determinism() -> None:
    d1 = date(2026, 6, 10)
    ts = datetime(2026, 6, 10, 20, 50, tzinfo=_UTC)
    snaps = _universe_snapshots(
        d1,
        {
            # Open positions: SMH breaks prior_day_high; QQQ hits max_hold=5
            "SMH": _snap(
                "SMH",
                session_date=d1,
                low="200.00",
                high="210.00",
                price="209.50",
                prior_high="208.00",
            ),
            "QQQ": _snap(
                "QQQ",
                session_date=d1,
                low="400.00",
                high="410.00",
                price="401.00",
                prior_high="415.00",
            ),
            # Qualifying IBS <= 0.20 candidates:
            "XLE": _snap(
                "XLE",
                session_date=d1,
                low="90.00",
                high="100.00",
                price="90.50",
                prior_high="105.00",
            ),  # IBS=0.05
            "TLT": _snap(
                "TLT",
                session_date=d1,
                low="90.00",
                high="100.00",
                price="91.00",
                prior_high="105.00",
            ),  # IBS=0.10
            "GLD": _snap(
                "GLD",
                session_date=d1,
                low="90.00",
                high="100.00",
                price="91.00",
                prior_high="105.00",
            ),  # IBS=0.10 (beats TLT alphabetically)
            "XBI": _snap(
                "XBI",
                session_date=d1,
                low="90.00",
                high="100.00",
                price="91.50",
                prior_high="105.00",
                bid="91.00",
                ask="92.00",
            ),  # wide spread -> rejected
        },
    )
    open_pos = (
        PathAOpenPosition(
            "pos-smh", "SMH", 10, date(2026, 6, 8), Decimal("201.00"), None, 2, True
        ),
        PathAOpenPosition(
            "pos-qqq", "QQQ", 5, date(2026, 6, 3), Decimal("405.00"), None, 5, True
        ),
    )
    cfg = PathAConfig(account_allocation_fraction=Decimal("0.50"), max_positions=4)

    with localcontext(Context(prec=12)):
        plan_a = evaluate_path_a_decision(
            session_date=d1,
            evaluated_at_utc=ts,
            account_equity_usd=Decimal("100000.00"),
            snapshots_by_symbol=snaps,
            open_positions=open_pos,
            config=cfg,
        )
    with localcontext(Context(prec=50)):
        plan_b = evaluate_path_a_decision(
            session_date=d1,
            evaluated_at_utc=ts,
            account_equity_usd=Decimal("100000.00"),
            snapshots_by_symbol=snaps,
            open_positions=open_pos,
            config=cfg,
        )

    assert plan_a == plan_b
    assert plan_a.allocated_budget_usd == Decimal("50000.00")
    assert plan_a.slot_budget_usd == Decimal("12500.00")
    assert [(e.symbol, e.reason) for e in plan_a.exit_intents] == [
        ("QQQ", PathAExitReason.MAX_HOLD_EXPIRED),
        ("SMH", PathAExitReason.PRIOR_DAY_HIGH_BREAK),
    ]
    # Lowest IBS first, alphabetical tie-break (GLD < TLT), XBI rejected for spread
    assert [e.symbol for e in plan_a.entry_intents] == ["XLE", "GLD", "TLT"]
    assert any(
        r.symbol == "XBI" and "SPREAD_TOO_WIDE" in r.reason
        for r in plan_a.rejected_candidates
    )


def test_path_a_robinhood_live_lot_isolation_and_bot1_overlap(tmp_path: Path) -> None:
    """Bot 1 PM holds 20 SMH + 1 open order; Bot 2 buys/exits ONLY its own lot."""
    db_path = tmp_path / "bot2.sqlite3"
    registry = SharedOrderOwnershipRegistry(tmp_path / "order_ownership.sqlite3")
    registry.register_order(
        account_fingerprint=_ACCT_FP,
        broker_order_id="rh-bot1-open-order",
        ref_id="bot1-pm-ref-1",
        bot_id=BotId.PORTFOLIO_MANAGER_BOT1,
        symbol="QQQ",
        side="BUY",
        recorded_at=datetime(2026, 6, 15, 14, 0, tzinfo=_UTC),
    )
    transport = _FakeRobinhoodTransport(
        equity="40000.00",
        positions=[{"symbol": "SMH", "quantity": "20"}],  # Bot 1 PM's 20 shares
        open_orders=[{"order_id": "rh-bot1-open-order", "state": "confirmed"}],
    )
    adapter = RobinhoodPathAAdapter(transport=transport, account_number="RH-12345")

    with IntradayStateStore(db_path) as store:
        runner = PathADailyRunner(
            account_fingerprint=_ACCT_FP,
            state_store=store,
            order_registry=registry,
            config=PathAConfig(
                account_allocation_fraction=Decimal("0.50"),
                hard_capital_cap_usd=Decimal("10000.00"),
                max_positions=4,
            ),
            mode=ExecutionMode.LIVE_ARMED,
            broker_adapter=adapter,
        )

        # Day 1: SMH IBS=0.05 -> Bot 2 buys ~$2,500 slot (~12 shares @ $200.50)
        d1 = date(2026, 6, 15)
        snaps_d1 = _universe_snapshots(
            d1,
            {
                "SMH": _snap(
                    "SMH",
                    session_date=d1,
                    low="200.00",
                    high="210.00",
                    price="200.50",
                    prior_high="212.00",
                ),
            },
        )
        rep1 = runner.run_daily_cycle(
            session_date=d1,
            now_utc=datetime(2026, 6, 15, 20, 50, tzinfo=_UTC),
            account_equity_usd=adapter.fetch_account_equity_usd(),
            snapshots_by_symbol=snaps_d1,
        )
        assert rep1.status == "COMPLETED"
        assert rep1.reconciliation is not None and rep1.reconciliation.passed
        assert rep1.reconciliation.verified_peer_bot1_order_ids == frozenset(
            {"rh-bot1-open-order"}
        )
        assert rep1.entries_executed == 1
        bot2_shares = rep1.open_positions_after[0].shares
        assert bot2_shares == 12

        # Idempotency check: re-running same day does nothing
        rep1_dup = runner.run_daily_cycle(
            session_date=d1,
            now_utc=datetime(2026, 6, 15, 20, 51, tzinfo=_UTC),
            account_equity_usd=Decimal("40000.00"),
            snapshots_by_symbol=snaps_d1,
        )
        assert rep1_dup.status == "ALREADY_COMPLETED"

        # Broker now shows 20 (Bot 1 PM) + 12 (Bot 2) = 32 shares of SMH
        transport.positions = [{"symbol": "SMH", "quantity": str(20 + bot2_shares)}]

        # Day 2: SMH breaks prior_day_high (210.00) -> Bot 2 sells STRICTLY 12 shares!
        d2 = date(2026, 6, 16)
        snaps_d2 = _universe_snapshots(
            d2,
            {
                "SMH": _snap(
                    "SMH",
                    session_date=d2,
                    low="205.00",
                    high="215.00",
                    price="212.00",
                    prior_high="210.00",
                ),
            },
        )
        rep2 = runner.run_daily_cycle(
            session_date=d2,
            now_utc=datetime(2026, 6, 16, 20, 50, tzinfo=_UTC),
            account_equity_usd=Decimal("40000.00"),
            snapshots_by_symbol=snaps_d2,
        )
        assert rep2.status == "COMPLETED"
        assert rep2.exits_executed == 1
        assert rep2.open_positions_after == ()
        sell_calls = [
            args
            for name, args in transport.calls
            if name == "place_equity_order" and args.get("side") == "sell"
        ]
        assert len(sell_calls) == 1
        assert sell_calls[0]["symbol"] == "SMH"
        assert sell_calls[0]["quantity"] == str(bot2_shares)


def test_path_a_fails_closed_on_unknown_order_and_lot_shortfall(tmp_path: Path) -> None:
    registry = SharedOrderOwnershipRegistry(tmp_path / "order_ownership_fail.sqlite3")
    transport = _FakeRobinhoodTransport(
        open_orders=[{"order_id": "unknown-manual-order", "state": "queued"}]
    )
    adapter = RobinhoodPathAAdapter(transport=transport, account_number="RH-12345")
    d1 = date(2026, 6, 17)

    with IntradayStateStore(tmp_path / "recon.sqlite3") as store:
        runner = PathADailyRunner(
            account_fingerprint=_ACCT_FP,
            state_store=store,
            order_registry=registry,
            mode=ExecutionMode.LIVE_ARMED,
            broker_adapter=adapter,
        )
        rep = runner.run_daily_cycle(
            session_date=d1,
            now_utc=datetime(2026, 6, 17, 20, 50, tzinfo=_UTC),
            account_equity_usd=Decimal("50000.00"),
            snapshots_by_symbol=_universe_snapshots(d1),
        )
        assert rep.status == "HALTED_RECONCILIATION"
        latched, reason = store.get_kill_switch_latched()
        assert latched is True
        assert "UNKNOWN_OPEN_BROKER_ORDERS" in reason

    # Lot shortfall: Bot 2 tracks 10 shares, broker has 4 -> fail closed
    transport2 = _FakeRobinhoodTransport(
        positions=[{"symbol": "SPY", "quantity": "4"}],
        open_orders=[],
    )
    adapter2 = RobinhoodPathAAdapter(transport=transport2, account_number="RH-12345")
    with IntradayStateStore(tmp_path / "shortfall.sqlite3") as store2:
        store2.open_path_a_position(
            PathAOpenPosition(
                "pos-spy",
                "SPY",
                10,
                date(2026, 6, 15),
                Decimal("500.00"),
                "ord-1",
                1,
                False,
            )
        )
        runner2 = PathADailyRunner(
            account_fingerprint=_ACCT_FP,
            state_store=store2,
            order_registry=registry,
            mode=ExecutionMode.LIVE_ARMED,
            broker_adapter=adapter2,
        )
        snaps = _universe_snapshots(
            d1,
            {
                "SPY": _snap(
                    "SPY",
                    session_date=d1,
                    low="505.00",
                    high="520.00",
                    price="518.00",
                    prior_high="515.00",
                )
            },
        )
        with pytest.raises(PathARunnerError, match="BOT2_LOT_SHORTFALL"):
            runner2.run_daily_cycle(
                session_date=d1,
                now_utc=datetime(2026, 6, 17, 20, 50, tzinfo=_UTC),
                account_equity_usd=Decimal("50000.00"),
                snapshots_by_symbol=snaps,
            )
        latched2, _ = store2.get_kill_switch_latched()
        assert latched2 is True


def test_robinhood_adapter_review_rejection_and_snapshot_builder() -> None:
    transport = _FakeRobinhoodTransport(reject_review=True)
    adapter = RobinhoodPathAAdapter(transport=transport, account_number="RH-999")
    with pytest.raises(
        RobinhoodPathAAdapterError, match="ROBINHOOD_ORDER_REVIEW_REJECTED"
    ):
        adapter.submit_buy_limit(
            ref_id="ref-1",
            symbol="SPY",
            quantity=Decimal("5"),
            limit_price=Decimal("500.00"),
            now_utc=datetime(2026, 6, 17, 20, 50, tzinfo=_UTC),
        )
    # Must never call place_equity_order when review fails
    assert all(name != "place_equity_order" for name, _ in transport.calls)

    d1 = date(2026, 6, 17)
    obs = datetime(2026, 6, 17, 20, 50, tzinfo=_UTC)
    bars = {
        "SPY": [
            {"o": 500.0, "h": 505.0, "l": 499.0, "c": 502.0},
            {"o": 502.0, "h": 503.0, "l": 498.0, "c": 499.0},
        ]
    }
    good_quote = {
        "SPY": PathAQuoteSnapshot(
            symbol="SPY",
            last_price=Decimal("499.05"),
            bid_price=Decimal("499.00"),
            ask_price=Decimal("499.10"),
            observed_at_utc=obs,
        )
    }
    snaps = build_path_a_snapshots(
        session_date=d1,
        intraday_bars_by_symbol=bars,
        prior_day_high_by_symbol={"SPY": Decimal("504.00")},
        as_of_utc=obs,
        robinhood_quotes=good_quote,
        symbols=("SPY",),
    )
    assert snaps["SPY"].day_high == Decimal("505.0")
    assert snaps["SPY"].day_low == Decimal("498.0")
    assert snaps["SPY"].current_price == Decimal("499.0")

    bad_quote = {
        "SPY": PathAQuoteSnapshot(
            symbol="SPY",
            last_price=Decimal("530.00"),  # huge divergence
            bid_price=Decimal("529.90"),
            ask_price=Decimal("530.10"),
            observed_at_utc=obs,
        )
    }
    with pytest.raises(PathADataError, match="ROBINHOOD_QUOTE_SANITY_FAILED"):
        build_path_a_snapshots(
            session_date=d1,
            intraday_bars_by_symbol=bars,
            prior_day_high_by_symbol={"SPY": Decimal("504.00")},
            as_of_utc=obs,
            robinhood_quotes=bad_quote,
            symbols=("SPY",),
        )


def test_path_a_desktop_window_and_cli_check(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    assert app is not None

    countdown = compute_path_a_countdown(
        now_utc=datetime(2026, 6, 17, 19, 20, tzinfo=_UTC),
        decision_at_utc=datetime(2026, 6, 17, 19, 50, tzinfo=_UTC),
    )
    assert "00:30:00" in countdown

    latched_flag: list[bool] = []
    snap = PathADashboardSnapshot(
        execution_mode=ExecutionMode.READ_ONLY_SHADOW,
        kill_switch_active=False,
        kill_switch_reason="",
        session_date_iso="2026-06-17",
        account_equity_usd=Decimal("50000.00"),
        allocated_budget_usd=Decimal("25000.00"),
        allocation_pct=Decimal("50"),
        max_positions=4,
        countdown_text=countdown,
        open_positions=(
            PathAOpenPosition(
                "p1", "SMH", 12, date(2026, 6, 16), Decimal("200.50"), None, 1, True
            ),
        ),
        watchlist_ibs=(("XLE", Decimal("0.08")), ("TLT", Decimal("0.15"))),
        recent_alert_headlines=("[BOT 2] Path A ready",),
    )
    win = create_path_a_window(
        initial_snapshot=snap,
        on_kill_switch=lambda: latched_flag.append(True),
    )
    assert "READ_ONLY_SHADOW" in win.mode_banner.text()  # type: ignore[attr-defined]
    assert win.slots_label.text() == "Slots: 1/4"  # type: ignore[attr-defined]
    assert win.positions_table.rowCount() == 1  # type: ignore[attr-defined]
    win.kill_switch_button.click()  # type: ignore[attr-defined]
    assert latched_flag == [True]
    win.close()  # type: ignore[attr-defined]

    rc = desktop_main(["--check", "--strategy", "path_a", "--data-root", str(tmp_path)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "strategy=path_a" in out
    assert "READ_ONLY_SHADOW" in out


def test_path_a_desktop_controller_schedule_refresh_and_buttons(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    assert app is not None

    # Saturday -> next decision window is Monday 15:50 ET
    sat_utc = datetime(2026, 6, 20, 18, 0, tzinfo=_UTC)
    nxt_date, dec_utc, _ = next_path_a_decision_window(sat_utc)
    assert nxt_date == date(2026, 6, 22)
    assert dec_utc == datetime(2026, 6, 22, 19, 50, tzinfo=_UTC)

    # Monday 15:50 ET -> scheduled cycle triggers once when loop is running
    mon = date(2026, 6, 22)
    mon_1550_utc = datetime(2026, 6, 22, 19, 50, 5, tzinfo=_UTC)
    snaps = _universe_snapshots(
        mon,
        {
            "XLE": _snap(
                "XLE",
                session_date=mon,
                low="90.00",
                high="100.00",
                price="90.50",
                prior_high="105.00",
            )
        },
    )
    ctrl = PathADesktopController(
        data_root=tmp_path / "bot2_ctrl",
        shadow_account_equity_usd=Decimal("20000.00"),
        snapshot_fetcher=lambda _sd, _ts: snaps,
    )
    try:
        # Before manual Start -> scheduled cycle must NOT execute
        assert ctrl.maybe_run_scheduled_cycle(mon_1550_utc) is None

        # Refresh watchlist populates IBS table even while stopped
        snap_before = ctrl.refresh_watchlist(mon_1550_utc)
        assert snap_before.allocated_budget_usd == Decimal("10000.00")
        assert snap_before.watchlist_ibs[0][0] == "XLE"

        # Interactive window wired to controller
        win = create_path_a_window(controller=ctrl)
        win.start_stop_button.click()  # type: ignore[attr-defined]
        assert ctrl.loop_running is True

        rep = ctrl.maybe_run_scheduled_cycle(mon_1550_utc)
        assert rep is not None
        assert rep.status == "COMPLETED"
        assert rep.entries_executed == 1

        # Second call same day is idempotent -> returns None
        assert ctrl.maybe_run_scheduled_cycle(mon_1550_utc) is None

        # Kill switch button latches & flattens Bot 2 shadow lot
        win.kill_switch_button.click()  # type: ignore[attr-defined]
        assert ctrl.loop_running is False
        assert ctrl.store.list_open_path_a_positions(shadow_only=True) == ()
        assert win.clear_kill_button.isEnabled() is True  # type: ignore[attr-defined]
        win.clear_kill_button.click()  # type: ignore[attr-defined]
        assert ctrl.store.get_kill_switch_latched()[0] is False
        win.close()  # type: ignore[attr-defined]
    finally:
        ctrl.close()
