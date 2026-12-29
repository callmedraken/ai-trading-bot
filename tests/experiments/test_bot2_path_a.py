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
                allow_fractional_shares=False,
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


def test_robinhood_read_only_adapter_batching_and_account_resolution() -> None:
    from trading_bot.intraday_bot.robinhood_path_a_adapter import (
        compute_account_fingerprint,
        resolve_primary_robinhood_account,
    )

    class _ReadOnlyTransport:
        def __init__(self) -> None:
            self.quote_batches: list[list[str]] = []

        def get_accounts(self) -> dict[str, object]:
            return {
                "accounts": [
                    {
                        "account_number": "RH-NORMAL-DEFAULT",
                        "type": "margin",
                        "is_default": True,
                        "agentic_allowed": False,
                        "state": "active",
                    },
                    {
                        "account_number": "RH-ACCT-42",
                        "type": "limited_margin",
                        "nickname": "MCP",
                        "is_default": False,
                        "agentic_allowed": True,
                        "state": "active",
                    },
                ]
            }

        def get_portfolio(self, arguments: dict[str, object]) -> dict[str, object]:
            assert arguments["account_number"] == "RH-ACCT-42"
            return {"equity": "32500.50"}

        def get_equity_positions(
            self, arguments: dict[str, object]
        ) -> dict[str, object]:
            del arguments
            return {"positions": [{"symbol": "SPY", "quantity": "10"}]}

        def get_equity_quotes(self, arguments: dict[str, object]) -> dict[str, object]:
            syms = list(arguments["symbols"])  # type: ignore[arg-type]
            self.quote_batches.append(syms)
            return {
                "quotes": [
                    {
                        "symbol": s,
                        "last_trade_price": "100.00",
                        "bid_price": "99.98",
                        "ask_price": "100.02",
                    }
                    for s in syms
                ]
            }

        def get_equity_orders(self, arguments: dict[str, object]) -> dict[str, object]:
            del arguments
            return {"orders": []}

    transport = _ReadOnlyTransport()
    acct, fp = resolve_primary_robinhood_account(transport)
    assert acct == "RH-ACCT-42"
    assert fp == compute_account_fingerprint("RH-ACCT-42")
    assert len(fp) == 64

    adapter = RobinhoodPathAAdapter(transport=transport, read_only=True)
    assert adapter.fetch_account_equity_usd() == Decimal("32500.50")
    quotes = adapter.fetch_live_quotes(
        PATH_A_UNIVERSE,
        observed_at_utc=datetime(2026, 6, 22, 19, 50, tzinfo=_UTC),
    )
    assert len(quotes) == 24
    # Batched into chunks of 20 -> 20 + 4
    assert [len(b) for b in transport.quote_batches] == [20, 4]

    with pytest.raises(
        RobinhoodPathAAdapterError, match="READ_ONLY_TRANSPORT_FORBIDS_ORDERS"
    ):
        adapter.submit_buy_limit(
            ref_id="ref-ro",
            symbol="SPY",
            quantity=Decimal("1"),
            limit_price=Decimal("100.00"),
            now_utc=datetime(2026, 6, 22, 19, 50, tzinfo=_UTC),
        )


def test_bot2_discord_credential_store_and_runner_alert_delivery(
    tmp_path: Path,
) -> None:
    from trading_bot.intraday_bot.discord_alerts import (
        create_bot2_discord_notifier_from_credential_store,
        delete_bot2_discord_webhook,
        read_bot2_discord_webhook,
        write_bot2_discord_webhook,
    )

    class _MemBackend:
        def __init__(self) -> None:
            self.data: dict[str, str] = {}

        def read_secret(self, target: str) -> str | None:
            return self.data.get(target)

        def write_secret(self, target: str, value: str) -> None:
            self.data[target] = value

        def delete_secret(self, target: str) -> bool:
            return self.data.pop(target, None) is not None

    class _FakeDiscordTransport:
        def __init__(self) -> None:
            self.payloads: list[dict[str, object]] = []

        def post_json(
            self,
            *,
            webhook_url: str,
            payload: object,
            timeout_seconds: float,
        ) -> bool:
            assert webhook_url.startswith("https://discord.com/api/webhooks/")
            assert timeout_seconds > 0
            self.payloads.append(dict(payload))  # type: ignore[arg-type]
            return True

    backend = _MemBackend()
    url = "https://discord.com/api/webhooks/123456789012345678/fake_token_abcdefghijk"
    write_bot2_discord_webhook(url, backend=backend)
    assert read_bot2_discord_webhook(backend=backend) == url

    transport = _FakeDiscordTransport()
    notifier = create_bot2_discord_notifier_from_credential_store(
        backend=backend, transport=transport
    )

    d1 = date(2026, 6, 22)
    snaps = _universe_snapshots(
        d1,
        {
            "KRE": _snap(
                "KRE",
                session_date=d1,
                low="50.00",
                high="55.00",
                price="50.20",
                prior_high="56.00",
            )
        },
    )
    ctrl = PathADesktopController(
        data_root=tmp_path / "bot2_disc",
        shadow_account_equity_usd=Decimal("20000.00"),
        snapshot_fetcher=lambda _sd, _ts: snaps,
        alert_sink=notifier,
        discord_enabled=True,
    )
    try:
        ctrl.start_loop()
        rep = ctrl.maybe_run_scheduled_cycle(
            datetime(2026, 6, 22, 19, 50, 5, tzinfo=_UTC)
        )
        assert rep is not None
        assert rep.entries_executed == 1
        assert len(transport.payloads) == 1
        assert "[BOT 2 INTRADAY]" in str(transport.payloads[0]["content"])

        ctrl.trigger_kill_switch(datetime(2026, 6, 22, 19, 51, tzinfo=_UTC))
        assert len(transport.payloads) == 2
        assert "[CRITICAL]" in str(transport.payloads[1]["content"])
    finally:
        ctrl.close()

    assert delete_bot2_discord_webhook(backend=backend) is True
    assert read_bot2_discord_webhook(backend=backend) is None


def test_live_arm_interlock_and_standalone_packaging(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from trading_bot.intraday_bot.build_standalone import (
        build_pyinstaller_command,
        generate_app_icon,
        write_quick_start_readme,
    )
    from trading_bot.intraday_bot.desktop_app import (
        LIVE_ARM_INTERLOCK_PHRASE,
        build_cli_parser,
        resolve_execution_mode_from_args,
    )
    from trading_bot.intraday_bot.launcher import build_launcher_argv

    parser = build_cli_parser()
    assert (
        resolve_execution_mode_from_args(parser.parse_args([]))
        is ExecutionMode.READ_ONLY_SHADOW
    )
    with pytest.raises(ValueError, match="LIVE_ARMED_REQUIRES_USE_ROBINHOOD"):
        resolve_execution_mode_from_args(parser.parse_args(["--arm-live"]))
    with pytest.raises(ValueError, match="LIVE_ARMED_INTERLOCK_PHRASE_MISMATCH"):
        resolve_execution_mode_from_args(
            parser.parse_args(["--arm-live", "--use-robinhood"])
        )
    assert (
        resolve_execution_mode_from_args(
            parser.parse_args(
                [
                    "--arm-live",
                    "--use-robinhood",
                    "--confirm-live-orders",
                    LIVE_ARM_INTERLOCK_PHRASE,
                ]
            )
        )
        is ExecutionMode.LIVE_ARMED
    )

    argv = build_launcher_argv(data_root=tmp_path / "data")
    assert "--strategy" in argv and "path_a" in argv
    assert "--use-robinhood" in argv
    assert "--arm-live" not in argv

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    ico = generate_app_icon(tmp_path / "IntradayBot.ico")
    assert ico.exists() and ico.stat().st_size > 0
    readme = write_quick_start_readme(tmp_path, tmp_path / "data")
    assert "IntradayBot.exe" in readme.read_text(encoding="utf-8")

    cmd = build_pyinstaller_command(
        python_exe=Path("python.exe"),
        src_root=tmp_path / "src",
        launcher_script=tmp_path / "launcher.py",
        icon_path=ico,
        dist_temp=tmp_path / "dist",
        work_temp=tmp_path / "work",
        spec_temp=tmp_path / "spec",
    )
    assert "IntradayBot" in cmd
    assert "trading_bot.intraday_bot" in cmd


def test_robinhood_mcp_data_envelope_and_gui_settings_tab(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from trading_bot.intraday_bot.gui_preferences import (
        Bot2Preferences,
        load_bot2_preferences,
        save_bot2_preferences,
    )

    # 1. Verify Robinhood MCP {"data": ...} envelope unwrapping
    class _EnvelopeTransport:
        def get_accounts(self) -> dict[str, object]:
            return {
                "data": {
                    "accounts": [
                        {
                            "account_number": "RH-ENV-77",
                            "agentic_allowed": True,
                            "state": "active",
                        }
                    ]
                }
            }

        def get_portfolio(self, arguments: dict[str, object]) -> dict[str, object]:
            assert arguments["account_number"] == "RH-ENV-77"
            return {
                "data": {
                    "total_value": "45123.45",
                    "equity_value": "30000.00",
                    "cash": "15123.45",
                }
            }

        def get_equity_positions(
            self, arguments: dict[str, object]
        ) -> dict[str, object]:
            del arguments
            return {"data": {"results": [{"symbol": "QQQ", "quantity": "8"}]}}

        def get_equity_quotes(self, arguments: dict[str, object]) -> dict[str, object]:
            syms = list(arguments["symbols"])  # type: ignore[arg-type]
            return {
                "data": {
                    "results": [
                        {
                            "quote": {
                                "symbol": s,
                                "last_trade_price": "250.00",
                                "bid_price": "249.95",
                                "ask_price": "250.05",
                            }
                        }
                        for s in syms
                    ]
                }
            }

        def get_equity_orders(self, arguments: dict[str, object]) -> dict[str, object]:
            del arguments
            return {"data": {"results": []}}

    adapter = RobinhoodPathAAdapter(transport=_EnvelopeTransport(), read_only=True)
    assert adapter.fetch_account_equity_usd() == Decimal("45123.45")
    assert adapter.fetch_broker_share_quantities() == {"QQQ": Decimal("8")}
    q = adapter.fetch_live_quotes(
        ("QQQ",), observed_at_utc=datetime(2026, 6, 22, 19, 50, tzinfo=_UTC)
    )
    assert q["QQQ"].last_price == Decimal("250.00")

    # 2. Verify Bot2Preferences round-trip
    prefs_dir = tmp_path / "prefs_data"
    save_bot2_preferences(
        Bot2Preferences(
            theme="light",
            allocation_pct=Decimal("40"),
            hard_cap_usd=Decimal("15000.00"),
            shadow_equity_usd=Decimal("25000.00"),
        ),
        prefs_dir,
    )
    loaded = load_bot2_preferences(prefs_dir)
    assert loaded.theme == "light"
    assert loaded.allocation_pct == Decimal("40")
    assert loaded.hard_cap_usd == Decimal("15000.00")

    # 3. Verify Settings tab Discord + Capital + Theme interactions offscreen
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    assert app is not None

    class _MemBackend:
        def __init__(self) -> None:
            self.data: dict[str, str] = {}

        def read_secret(self, target: str) -> str | None:
            return self.data.get(target)

        def write_secret(self, target: str, value: str) -> None:
            self.data[target] = value

        def delete_secret(self, target: str) -> bool:
            return self.data.pop(target, None) is not None

    class _FakeDiscordTransport:
        def __init__(self) -> None:
            self.sent: list[dict[str, object]] = []

        def post_json(
            self,
            *,
            webhook_url: str,
            payload: object,
            timeout_seconds: float,
        ) -> bool:
            del webhook_url, timeout_seconds
            self.sent.append(dict(payload))  # type: ignore[arg-type]
            return True

    backend = _MemBackend()
    d_transport = _FakeDiscordTransport()
    ctrl = PathADesktopController(
        data_root=tmp_path / "gui_settings_root",
        shadow_account_equity_usd=Decimal("20000.00"),
        snapshot_fetcher=lambda _sd, _ts: {},
    )
    try:
        win = create_path_a_window(
            controller=ctrl,
            theme="dark",
            discord_backend=backend,
            discord_transport=d_transport,
        )
        assert win.tabs.count() == 4  # type: ignore[attr-defined]
        assert win.tabs.tabText(0) == "Dashboard"  # type: ignore[attr-defined]
        assert win.tabs.tabText(1) == "Performance"  # type: ignore[attr-defined]
        assert win.tabs.tabText(2) == "History"  # type: ignore[attr-defined]
        assert win.tabs.tabText(3) == "Settings"  # type: ignore[attr-defined]

        # Save Discord webhook via Settings tab
        url = (
            "https://discord.com/api/webhooks/111111111111111111/secret_token_xyz12345"
        )
        win.discord_webhook_input.setText(url)  # type: ignore[attr-defined]
        win.save_discord_button.click()  # type: ignore[attr-defined]
        assert win.discord_webhook_input.text() == ""  # type: ignore[attr-defined]
        assert ctrl.discord_enabled is True

        # Test Discord alert button
        win.test_discord_button.click()  # type: ignore[attr-defined]
        assert len(d_transport.sent) == 1
        assert "[BOT 2 INTRADAY]" in str(d_transport.sent[0]["content"])

        # Save capital settings + switch theme to Light
        win.allocation_spin.setValue(35.0)  # type: ignore[attr-defined]
        win.hard_cap_input.setText("12000")  # type: ignore[attr-defined]
        win.save_settings_button.click()  # type: ignore[attr-defined]
        assert ctrl.config.account_allocation_fraction == Decimal("0.35")
        assert ctrl.config.hard_capital_cap_usd == Decimal("12000")

        win.theme_combo.setCurrentText("Light")  # type: ignore[attr-defined]
        persisted = load_bot2_preferences(ctrl.data_root)
        assert persisted.theme == "light"

        # Clear Discord webhook
        win.clear_discord_button.click()  # type: ignore[attr-defined]
        assert ctrl.discord_enabled is False
        win.close()  # type: ignore[attr-defined]
    finally:
        ctrl.close()


def test_resolve_robinhood_account_strictly_requires_active_agentic_account() -> None:
    from trading_bot.intraday_bot.robinhood_path_a_adapter import (
        compute_account_fingerprint,
        resolve_primary_robinhood_account,
    )

    class _StubAccountsTransport:
        def __init__(self, accounts: list[dict[str, object]]) -> None:
            self._accounts = accounts

        def get_accounts(self) -> dict[str, object]:
            return {"data": {"accounts": list(self._accounts)}}

        def get_portfolio(
            self, arguments: Mapping[str, object]
        ) -> Mapping[str, object]:
            del arguments
            return {}

        def get_equity_positions(
            self, arguments: Mapping[str, object]
        ) -> Mapping[str, object]:
            del arguments
            return {}

        def get_equity_quotes(
            self, arguments: Mapping[str, object]
        ) -> Mapping[str, object]:
            del arguments
            return {}

        def get_equity_orders(
            self, arguments: Mapping[str, object]
        ) -> Mapping[str, object]:
            del arguments
            return {}

    # Non-agentic default account only -> fail closed
    t_none = _StubAccountsTransport(
        [
            {
                "account_number": "RH-NORMAL-1",
                "is_default": True,
                "agentic_allowed": False,
                "state": "active",
            },
            {
                "account_number": "RH-DEACT-2",
                "agentic_allowed": True,
                "deactivated": True,
                "state": "active",
            },
            {
                "account_number": "RH-INACTIVE-3",
                "agentic_allowed": True,
                "state": "closed",
            },
        ]
    )
    with pytest.raises(
        RobinhoodPathAAdapterError, match="ROBINHOOD_AGENTIC_ACCOUNT_NOT_FOUND"
    ):
        resolve_primary_robinhood_account(t_none)

    # Multiple active agentic accounts -> fail closed unless fingerprint disambiguates
    t_multi = _StubAccountsTransport(
        [
            {
                "account_number": "RH-MCP-A",
                "agentic_allowed": True,
                "state": "active",
            },
            {
                "account_number": "RH-MCP-B",
                "agentic_allowed": True,
                "state": "active",
            },
        ]
    )
    with pytest.raises(
        RobinhoodPathAAdapterError, match="ROBINHOOD_AGENTIC_ACCOUNT_AMBIGUOUS"
    ):
        resolve_primary_robinhood_account(t_multi)

    fp_b = compute_account_fingerprint("RH-MCP-B")
    acct, fp = resolve_primary_robinhood_account(
        t_multi, expected_account_fingerprint=fp_b
    )
    assert acct == "RH-MCP-B"
    assert fp == fp_b


def test_path_a_fractional_shares_small_account_and_robinhood_dollar_amount(
    tmp_path: Path,
) -> None:
    """Default fractional shares work on ~$103 equity and match Robinhood MCP schema."""
    d1 = date(2026, 6, 15)
    d2 = date(2026, 6, 16)
    registry = SharedOrderOwnershipRegistry(tmp_path / "order_ownership_frac.sqlite3")
    transport = _FakeRobinhoodTransport(
        equity="103.07",
        positions=[{"symbol": "KRE", "quantity": "5.000000"}],  # Bot 1 PM's 5 shares
        open_orders=[],
    )
    adapter = RobinhoodPathAAdapter(transport=transport, account_number="RH-MCP-1")

    with IntradayStateStore(tmp_path / "bot2_frac.sqlite3") as store:
        runner = PathADailyRunner(
            account_fingerprint=_ACCT_FP,
            state_store=store,
            order_registry=registry,
            config=PathAConfig(),  # allow_fractional_shares=True by default
            mode=ExecutionMode.LIVE_ARMED,
            broker_adapter=adapter,
        )
        snaps_d1 = _universe_snapshots(
            d1,
            {
                "KRE": _snap(
                    "KRE",
                    session_date=d1,
                    low="58.00",
                    high="62.00",
                    price="58.20",
                    prior_high="63.00",
                ),
            },
        )
        rep1 = runner.run_daily_cycle(
            session_date=d1,
            now_utc=datetime(2026, 6, 15, 20, 50, tzinfo=_UTC),
            account_equity_usd=Decimal("103.07"),
            snapshots_by_symbol=snaps_d1,
        )
        assert rep1.status == "COMPLETED"
        assert rep1.entries_executed == 1
        frac_shares = rep1.open_positions_after[0].shares
        assert Decimal("0") < frac_shares < Decimal("1")

        # Verify Robinhood MCP fractional market dollar_amount payload
        buy_calls = [
            args
            for name, args in transport.calls
            if name == "place_equity_order" and args.get("side") == "buy"
        ]
        assert len(buy_calls) == 1
        assert buy_calls[0]["type"] == "market"
        assert "dollar_amount" in buy_calls[0]
        assert "quantity" not in buy_calls[0]
        assert Decimal(str(buy_calls[0]["dollar_amount"])) >= Decimal("1.00")

        # Broker now holds 5.0 (Bot 1) + frac_shares (Bot 2)
        transport.positions = [
            {"symbol": "KRE", "quantity": format(Decimal("5") + frac_shares, "f")}
        ]
        snaps_d2 = _universe_snapshots(
            d2,
            {
                "KRE": _snap(
                    "KRE",
                    session_date=d2,
                    low="59.00",
                    high="64.00",
                    price="63.50",
                    prior_high="62.00",
                ),
            },
        )
        rep2 = runner.run_daily_cycle(
            session_date=d2,
            now_utc=datetime(2026, 6, 16, 20, 50, tzinfo=_UTC),
            account_equity_usd=Decimal("103.07"),
            snapshots_by_symbol=snaps_d2,
        )
        assert rep2.status == "COMPLETED"
        assert rep2.exits_executed == 1
        assert rep2.open_positions_after == ()
        assert rep2.realized_pnl_usd > Decimal("0")

        # Whole-share order still uses type="limit" + limit_price
        adapter.submit_buy_limit(
            ref_id="ref-whole",
            symbol="SPY",
            quantity=Decimal("2"),
            limit_price=Decimal("500.25"),
            now_utc=datetime(2026, 6, 16, 20, 51, tzinfo=_UTC),
        )
        whole_buy = [
            args
            for name, args in transport.calls
            if name == "place_equity_order" and args.get("symbol") == "SPY"
        ][0]
        assert whole_buy["type"] == "limit"
        assert whole_buy["quantity"] == "2"
        assert whole_buy["limit_price"] == "500.25"

        # Tiny slot budget below $1.00 is rejected cleanly
        tiny_plan = evaluate_path_a_decision(
            session_date=d1,
            evaluated_at_utc=datetime(2026, 6, 15, 20, 50, tzinfo=_UTC),
            account_equity_usd=Decimal("5.00"),  # 50% / 4 = $0.63/slot < $1.00
            snapshots_by_symbol=snaps_d1,
            open_positions=(),
            config=PathAConfig(),
        )
        assert tiny_plan.entry_intents == ()
        assert any(
            r.symbol == "KRE"
            and r.reason == "INSUFFICIENT_SLOT_BUDGET_BELOW_MIN_NOTIONAL"
            for r in tiny_plan.rejected_candidates
        )


def test_path_a_performance_spy_benchmark_and_history_tabs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Multi-day cycles populate Performance (vs. SPY) chart and History tables."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    assert app is not None

    d1 = date(2026, 6, 15)
    d2 = date(2026, 6, 16)
    snaps_by_day = {
        d1: _universe_snapshots(
            d1,
            {
                "SPY": _snap(
                    "SPY",
                    session_date=d1,
                    low="500.00",
                    high="510.00",
                    price="506.00",
                    prior_high="512.00",
                ),
                "KRE": _snap(
                    "KRE",
                    session_date=d1,
                    low="50.00",
                    high="55.00",
                    price="50.25",
                    prior_high="56.00",
                ),
            },
        ),
        d2: _universe_snapshots(
            d2,
            {
                "SPY": _snap(
                    "SPY",
                    session_date=d2,
                    low="505.00",
                    high="515.00",
                    price="511.06",  # +1.00% vs Day 1
                    prior_high="518.00",
                ),
                "KRE": _snap(
                    "KRE",
                    session_date=d2,
                    low="53.00",
                    high="58.00",
                    price="57.00",  # breaks prior_day_high (55.00) -> profitable exit
                    prior_high="55.00",
                ),
            },
        ),
    }
    ctrl = PathADesktopController(
        data_root=tmp_path / "bot2_perf_hist",
        shadow_account_equity_usd=Decimal("1000.00"),
        snapshot_fetcher=lambda sd, _ts: snaps_by_day[sd],
    )
    try:
        ctrl.start_loop()
        rep1 = ctrl.maybe_run_scheduled_cycle(
            datetime(2026, 6, 15, 19, 50, 5, tzinfo=_UTC)
        )
        assert rep1 is not None and rep1.entries_executed == 1

        rep2 = ctrl.maybe_run_scheduled_cycle(
            datetime(2026, 6, 16, 19, 50, 5, tzinfo=_UTC)
        )
        assert rep2 is not None and rep2.exits_executed == 1

        snap = ctrl.build_snapshot(datetime(2026, 6, 16, 19, 51, tzinfo=_UTC))
        assert len(snap.equity_curve) == 2
        assert snap.equity_curve[0].spy_price == Decimal("506.00")
        assert snap.equity_curve[1].spy_price == Decimal("511.06")
        assert len(snap.closed_positions) == 1
        assert snap.closed_positions[0].symbol == "KRE"
        assert snap.closed_positions[0].realized_pnl_usd > Decimal("0")
        assert len(snap.daily_runs) == 2

        win = create_path_a_window(controller=ctrl, initial_snapshot=snap)
        assert "+" in win.perf_bot_ret_label.text()  # type: ignore[attr-defined]
        assert "+1.00%" in win.perf_spy_ret_label.text()  # type: ignore[attr-defined]
        assert "100% (1/1)" in win.perf_stats_label.text()  # type: ignore[attr-defined]
        assert win.closed_trades_table.rowCount() == 1  # type: ignore[attr-defined]
        assert win.daily_runs_table.rowCount() == 2  # type: ignore[attr-defined]

        # Render QPainter chart offscreen in both Dark and Light themes
        win.performance_chart.resize(640, 280)  # type: ignore[attr-defined]
        pm_dark = win.performance_chart.grab()  # type: ignore[attr-defined]
        assert not pm_dark.isNull()
        win.theme_combo.setCurrentText("Light")  # type: ignore[attr-defined]
        pm_light = win.performance_chart.grab()  # type: ignore[attr-defined]
        assert not pm_light.isNull()
        win.close()  # type: ignore[attr-defined]
    finally:
        ctrl.close()


def test_alpaca_fetcher_sip_403_falls_back_to_sip_plus_iex_and_paginates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Free-tier Alpaca SIP 403 triggers delayed SIP + real-time IEX stitching."""
    import json
    import urllib.parse

    from trading_bot.intraday_bot import path_a_data as data_mod

    class _FakeSecrets:
        def use(self, fn: object) -> object:
            return fn("k", "s")  # type: ignore[operator]

        def close(self) -> None:
            pass

    requests_seen: list[dict[str, str]] = []

    class _FakeResp:
        def __init__(self, status: int, payload: dict[str, object]) -> None:
            self.status = status
            self._body = json.dumps(payload).encode("utf-8")

        def read(self) -> bytes:
            return self._body

    class _FakeConn:
        def __init__(self, host: str, timeout: float = 20.0) -> None:
            del host, timeout
            self._last_params: dict[str, str] = {}

        def request(
            self, method: str, path_q: str, headers: dict[str, str] | None = None
        ) -> None:
            del method, headers
            parsed = urllib.parse.urlsplit(path_q)
            self._last_params = dict(urllib.parse.parse_qsl(parsed.query))
            requests_seen.append(dict(self._last_params))

        def getresponse(self) -> _FakeResp:
            p = self._last_params
            if p.get("timeframe") == "1Day":
                return _FakeResp(
                    200,
                    {"bars": {"SPY": [{"h": 510.0}], "KRE": [{"h": 62.0}]}},
                )
            if p.get("feed") == "sip":
                # First recent-SIP call fails with 403; delayed-SIP call paginates
                if p.get("end", "").endswith("20:50:00Z"):
                    return _FakeResp(403, {"message": "recent SIP restricted"})
                if "page_token" not in p:
                    return _FakeResp(
                        200,
                        {
                            "bars": {
                                "SPY": [
                                    {"o": 500.0, "h": 505.0, "l": 499.0, "c": 503.0}
                                ]
                            },
                            "next_page_token": "tok2",
                        },
                    )
                return _FakeResp(
                    200,
                    {"bars": {"KRE": [{"o": 60.0, "h": 61.0, "l": 59.0, "c": 59.5}]}},
                )
            # Real-time IEX tail
            return _FakeResp(
                200,
                {
                    "bars": {
                        "SPY": [{"o": 503.0, "h": 504.0, "l": 502.5, "c": 503.5}],
                        "KRE": [{"o": 59.5, "h": 59.6, "l": 58.8, "c": 58.9}],
                    }
                },
            )

        def close(self) -> None:
            pass

    monkeypatch.setattr(
        data_mod, "read_current_product_alpaca_secrets", lambda: _FakeSecrets()
    )
    monkeypatch.setattr(data_mod.http.client, "HTTPSConnection", _FakeConn)

    fetcher = data_mod.AlpacaPathASnapshotFetcher(symbols=("SPY", "KRE"))
    snaps = fetcher.fetch_snapshots(
        session_date=date(2026, 12, 21),
        now_utc=datetime(2026, 12, 21, 20, 50, tzinfo=_UTC),
    )
    assert snaps["SPY"].day_high == Decimal("505.0")
    assert snaps["SPY"].current_price == Decimal("503.5")
    assert snaps["KRE"].day_low == Decimal("58.8")
    assert snaps["KRE"].current_price == Decimal("58.9")
    assert any(r.get("feed") == "iex" for r in requests_seen)
    assert any(r.get("page_token") == "tok2" for r in requests_seen)


def test_us_market_schedule_all_early_closes_and_special_holidays(
    tmp_path: Path,
) -> None:
    """Verify deterministic early closes, special closures, live calendar & clock."""
    from datetime import time
    from zoneinfo import ZoneInfo

    from trading_bot.intraday_bot import (
        MarketClockStatus,
        MarketSessionSchedule,
        USMarketScheduleProvider,
        deterministic_us_early_close_dates,
        deterministic_us_market_session,
        latest_reference_session_date,
    )

    et = ZoneInfo("America/New_York")

    # 1. All 3 annual early closes (2025: July 3 Thu, Black Friday Nov 28, Dec 24 Wed)
    early_2025 = deterministic_us_early_close_dates(2025)
    assert early_2025 == frozenset(
        {date(2025, 7, 3), date(2025, 11, 28), date(2025, 12, 24)}
    )
    # 2026: July 4 is Saturday -> July 3 is a FULL observed holiday, NOT early close!
    early_2026 = deterministic_us_early_close_dates(2026)
    assert early_2026 == frozenset({date(2026, 11, 27), date(2026, 12, 24)})
    assert deterministic_us_market_session(date(2026, 7, 3)) is None

    # 2. Christmas Eve 2026-12-24 schedules at 12:50 ET (close 13:00 ET)
    xmas_eve_morning = datetime(2026, 12, 24, 10, 0, tzinfo=et).astimezone(_UTC)
    sd, dec_utc, close_utc = next_path_a_decision_window(xmas_eve_morning)
    assert sd == date(2026, 12, 24)
    assert dec_utc.astimezone(et).time() == time(12, 50)
    assert close_utc.astimezone(et).time() == time(13, 0)

    # After 13:00 ET on 2026-12-24 -> skips Christmas (12-25) & weekend -> Mon 12-28
    xmas_eve_after = datetime(2026, 12, 24, 13, 5, tzinfo=et).astimezone(_UTC)
    sd2, dec2_utc, close2_utc = next_path_a_decision_window(xmas_eve_after)
    assert sd2 == date(2026, 12, 28)
    assert dec2_utc.astimezone(et).time() == time(15, 50)
    assert close2_utc.astimezone(et).time() == time(16, 0)

    # 3. Known special closure: 2025-01-09 (Jimmy Carter National Day of Mourning)
    assert deterministic_us_market_session(date(2025, 1, 9)) is None
    mourning_noon = datetime(2025, 1, 9, 12, 0, tzinfo=et).astimezone(_UTC)
    sd_m, _, _ = next_path_a_decision_window(mourning_noon)
    assert sd_m == date(2025, 1, 10)
    assert latest_reference_session_date(mourning_noon) == date(2025, 1, 8)

    # 4. Live exchange calendar catches brand-new unscheduled special closure
    #    & ad-hoc 14:00 ET early close automatically.
    def _live_cal(start: date, end: date) -> dict[date, MarketSessionSchedule]:
        del start, end
        return {
            # Suppose 2027-04-14 is omitted (unscheduled special holiday)
            # and 2027-04-15 has an ad-hoc 14:00 ET close.
            date(2027, 4, 13): MarketSessionSchedule(
                date(2027, 4, 13), time(9, 30), time(16, 0), "ALPACA_LIVE"
            ),
            date(2027, 4, 15): MarketSessionSchedule(
                date(2027, 4, 15), time(9, 30), time(14, 0), "ALPACA_LIVE"
            ),
        }

    live_provider = USMarketScheduleProvider(live_calendar_fetcher=_live_cal)
    unscheduled_day = datetime(2027, 4, 14, 11, 0, tzinfo=et).astimezone(_UTC)
    sd_u, dec_u, close_u = next_path_a_decision_window(
        unscheduled_day, schedule=live_provider
    )
    assert sd_u == date(2027, 4, 15)
    assert dec_u.astimezone(et).time() == time(13, 50)
    assert close_u.astimezone(et).time() == time(14, 0)

    # 5. Live calendar outage cleanly falls back to deterministic layer
    def _failing_cal(start: date, end: date) -> dict[date, MarketSessionSchedule]:
        del start, end
        raise RuntimeError("offline")

    fallback_provider = USMarketScheduleProvider(live_calendar_fetcher=_failing_cal)
    sd_fb, dec_fb, _ = next_path_a_decision_window(
        xmas_eve_morning, schedule=fallback_provider
    )
    assert sd_fb == date(2026, 12, 24)
    assert dec_fb.astimezone(et).time() == time(12, 50)
    assert fallback_provider.last_live_error is not None

    # 6. Live /v2/clock fail-closed guard skips cycle on surprise market halt
    #    & dashboard countdown clearly shows Early Close label.
    halted_provider = USMarketScheduleProvider(
        live_clock_fetcher=lambda: MarketClockStatus(
            is_open=False,
            timestamp_utc=datetime(2026, 12, 24, 12, 51, tzinfo=et).astimezone(_UTC),
        )
    )
    ctrl = PathADesktopController(
        data_root=tmp_path / "bot2_holiday_test",
        snapshot_fetcher=lambda sd, ts: _universe_snapshots(sd),
        schedule_provider=halted_provider,
    )
    try:
        ctrl.start_loop()
        snap = ctrl.build_snapshot(xmas_eve_morning)
        assert "12:50 ET (Early Close)" in snap.countdown_text
        at_early_window = datetime(2026, 12, 24, 12, 51, tzinfo=et).astimezone(_UTC)
        assert ctrl.maybe_run_scheduled_cycle(at_early_window) is None
        assert any(
            "EXCHANGE_CLOCK_CLOSED" in h
            for h in ctrl.build_snapshot(at_early_window).recent_alert_headlines
        )
    finally:
        ctrl.close()


def test_path_a_window_has_b2_icon_and_tray_close_behavior(tmp_path: Path) -> None:
    """Verify Path A window renders B2 badge icon and cleanly handles tray close."""
    from PySide6.QtGui import QCloseEvent
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    del app
    ctrl = PathADesktopController(
        data_root=tmp_path / "bot2_tray_test",
        snapshot_fetcher=lambda sd, ts: _universe_snapshots(sd),
    )
    try:
        win = create_path_a_window(controller=ctrl)
        assert not win.windowIcon().isNull()  # type: ignore[attr-defined]

        # When loop is running and tray is visible, closeEvent minimizes to tray.
        class _FakeTray:
            def __init__(self) -> None:
                self.visible = True
                self.messages: list[tuple[str, str]] = []
                self.tooltip = ""

            def isVisible(self) -> bool:  # noqa: N802
                return self.visible

            def hide(self) -> None:
                self.visible = False

            def showMessage(self, title: str, msg: str, *args: object) -> None:  # noqa: N802
                del args
                self.messages.append((title, msg))

            def setToolTip(self, tip: str) -> None:  # noqa: N802
                self.tooltip = tip

        fake_tray = _FakeTray()
        win.tray_icon = fake_tray  # type: ignore[attr-defined]
        ctrl.start_loop()
        win.apply_snapshot(
            ctrl.build_snapshot(datetime(2026, 12, 23, 15, 0, tzinfo=_UTC))
        )  # type: ignore[attr-defined]
        assert "RUNNING" in fake_tray.tooltip

        ev1 = QCloseEvent()
        win.closeEvent(ev1)  # type: ignore[attr-defined]
        assert not ev1.isAccepted()
        assert len(fake_tray.messages) == 1

        # Stopping loop lets closeEvent accept and hide the tray icon.
        ctrl.stop_loop()
        ev2 = QCloseEvent()
        win.closeEvent(ev2)  # type: ignore[attr-defined]
        assert ev2.isAccepted()
        assert fake_tray.visible is False
    finally:
        ctrl.close()


def test_path_a_controller_supervised_arm_disarm_and_shared_registry(
    tmp_path: Path,
) -> None:
    """Verify fail-closed in-app LIVE arming, disarming, and shared order registry."""
    from trading_bot.intraday_bot.desktop_app import LIVE_ARM_INTERLOCK_PHRASE

    shared_reg_dir = tmp_path / "shared_registry"
    fake_transport = _FakeRobinhoodTransport(equity="105.00")
    live_adapter = RobinhoodPathAAdapter(
        transport=fake_transport, account_number="RH-MCP-001", read_only=False
    )

    ctrl = PathADesktopController(
        data_root=tmp_path / "bot2_arm_test",
        snapshot_fetcher=lambda sd, ts: _universe_snapshots(sd),
        order_registry_root=shared_reg_dir,
        live_adapter_factory=lambda: live_adapter,
        robinhood_status_label="READ_ONLY",
    )
    try:
        assert ctrl.execution_mode is ExecutionMode.READ_ONLY_SHADOW
        assert ctrl.can_arm_live is True
        assert ctrl._registry._db_path == (  # noqa: SLF001
            shared_reg_dir / "shared_order_ownership.sqlite3"
        )

        # Wrong confirmation phrase must fail closed
        ok_bad, _ = ctrl.arm_live_mode(confirmation_phrase="wrong phrase")
        assert ok_bad is False
        assert ctrl.execution_mode is ExecutionMode.READ_ONLY_SHADOW

        # Latched kill switch must block arming
        ctrl.store.set_kill_switch_latched(
            True,
            reason="TEST_LATCH",
            now_utc=datetime(2026, 12, 24, 15, 0, tzinfo=_UTC),
        )
        ok_kill, msg_kill = ctrl.arm_live_mode(
            confirmation_phrase=LIVE_ARM_INTERLOCK_PHRASE
        )
        assert ok_kill is False
        assert "kill switch" in msg_kill.lower()
        ctrl.clear_kill_switch(datetime(2026, 12, 24, 15, 1, tzinfo=_UTC))

        # Exact phrase transitions cleanly to LIVE_ARMED
        ok_live, msg_live = ctrl.arm_live_mode(
            confirmation_phrase=LIVE_ARM_INTERLOCK_PHRASE
        )
        assert ok_live is True
        assert "FP12=" in msg_live
        assert ctrl.execution_mode is ExecutionMode.LIVE_ARMED
        assert ctrl.robinhood_status_label == "LIVE_ARMED"
        snap_live = ctrl.build_snapshot(datetime(2026, 12, 24, 15, 5, tzinfo=_UTC))
        assert snap_live.execution_mode is ExecutionMode.LIVE_ARMED
        assert snap_live.account_equity_usd == Decimal("105.00")

        # Disarming returns safely to READ_ONLY_SHADOW
        ctrl.disarm_to_shadow_mode()
        assert ctrl.execution_mode is ExecutionMode.READ_ONLY_SHADOW
        assert ctrl.robinhood_status_label == "READ_ONLY"

        # GUI Arm Live button uses a Yes/No confirmation modal (matching Bot 1)
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from trading_bot.intraday_bot.desktop_app import create_path_a_window

        _app = QApplication.instance() or QApplication([])
        decisions: list[bool] = [False, True]
        seen_summaries: list[str] = []

        def _confirm(summary: str) -> bool:
            seen_summaries.append(summary)
            return decisions.pop(0)

        win = create_path_a_window(controller=ctrl, confirm_arm_live_fn=_confirm)
        try:
            # First click declines -> remains disarmed
            win.arm_live_button.click()  # type: ignore[attr-defined]
            assert len(seen_summaries) == 1
            assert "LIVE Robinhood orders" in seen_summaries[0]
            assert ctrl.execution_mode is ExecutionMode.READ_ONLY_SHADOW

            # Second click confirms -> transitions to LIVE_ARMED without typing
            win.arm_live_button.click()  # type: ignore[attr-defined]
            assert ctrl.execution_mode is ExecutionMode.LIVE_ARMED
            assert "Disarm" in win.arm_live_button.text()  # type: ignore[attr-defined]
            assert "LIVE_ARMED" in win.mode_banner.text()  # type: ignore[attr-defined]

            # Third click disarms cleanly back to READ_ONLY_SHADOW
            win.arm_live_button.click()  # type: ignore[attr-defined]
            assert ctrl.execution_mode is ExecutionMode.READ_ONLY_SHADOW
            assert "Arm Live" in win.arm_live_button.text()  # type: ignore[attr-defined]
        finally:
            win.close()  # type: ignore[attr-defined]
    finally:
        ctrl.close()


def test_bot2_composite_live_transport_and_nested_order_id() -> None:
    """Verify composite live transport routing and nested order ID unwrapping."""
    from trading_bot.intraday_bot.robinhood_path_a_adapter import (
        _Bot2CompositeRobinhoodLiveTransport,
    )

    read_t = _FakeRobinhoodTransport(equity="2616.50")
    order_calls: list[str] = []

    class _FakeOrderTransport:
        def discover_required_capabilities(self) -> tuple[object, ...]:
            order_calls.append("discover")
            return ()

        def review_equity_order(
            self, arguments: dict[str, object]
        ) -> dict[str, object]:
            order_calls.append(f"review:{arguments['symbol']}")
            return {"data": {"valid": True}}

        def place_equity_order(self, arguments: dict[str, object]) -> dict[str, object]:
            order_calls.append(f"place:{arguments['symbol']}")
            return {"data": {"order": {"id": "rh-nested-order-77"}}}

        def cancel_equity_order(
            self, arguments: dict[str, object]
        ) -> dict[str, object]:
            order_calls.append(f"cancel:{arguments['order_id']}")
            return {"data": {"cancelled": True}}

    composite = _Bot2CompositeRobinhoodLiveTransport(
        read_transport=read_t,
        order_transport=_FakeOrderTransport(),
    )
    adapter = RobinhoodPathAAdapter(
        transport=composite, account_number="RH-MCP-001", read_only=False
    )
    assert adapter.fetch_account_equity_usd() == Decimal("2616.50")
    receipt = adapter.submit_buy_limit(
        symbol="IWM",
        quantity=Decimal("0.50"),
        limit_price=Decimal("265.00"),
        ref_id="ref-nested-1",
        now_utc=datetime(2026, 12, 24, 17, 50, tzinfo=_UTC),
    )
    assert receipt.broker_order_id == "rh-nested-order-77"
    assert order_calls == ["review:IWM", "place:IWM"]


def test_bot2_live_fill_polling_mode_isolation_and_wheel_guard(
    tmp_path: Path,
) -> None:
    """Verify live fill polling, timeout cancel, mode isolation, and wheel guard."""
    import os

    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication

    from trading_bot.intraday_bot.desktop_app import create_path_a_window
    from trading_bot.intraday_bot.gui_preferences import (
        Bot2Preferences,
        install_bot2_startup_shortcut,
        is_bot2_startup_installed,
        load_bot2_preferences,
        remove_bot2_startup_shortcut,
        save_bot2_preferences,
    )

    # 1. Live fill polling records actual filled shares & avg fill price
    poll_count = {"n": 0}
    cancelled_ids: list[str] = []

    class _PollingTransport(_FakeRobinhoodTransport):
        def __init__(self, *, mode: str) -> None:
            super().__init__(equity="2616.50")
            self._mode = mode

        def get_equity_orders(self, arguments: dict[str, object]) -> dict[str, object]:
            del arguments
            poll_count["n"] += 1
            if self._mode == "fill":
                state = "queued" if poll_count["n"] == 1 else "filled"
                return {
                    "data": {
                        "results": [
                            {
                                "id": "rh-poll-1",
                                "state": state,
                                "cumulative_quantity": "0.498123",
                                "average_price": "265.42",
                            }
                        ]
                    }
                }
            return {
                "data": {
                    "results": [
                        {
                            "id": "rh-poll-1",
                            "state": "confirmed",
                            "cumulative_quantity": "0",
                        }
                    ]
                }
            }

        def place_equity_order(self, arguments: dict[str, object]) -> dict[str, object]:
            del arguments
            return {"data": {"order": {"id": "rh-poll-1"}}}

        def cancel_equity_order(
            self, arguments: dict[str, object]
        ) -> dict[str, object]:
            cancelled_ids.append(str(arguments["order_id"]))
            return {"data": {"cancelled": True}}

    fill_adapter = RobinhoodPathAAdapter(
        transport=_PollingTransport(mode="fill"),
        account_number="RH-MCP-001",
        read_only=False,
        poll_for_fill=True,
        fill_poll_interval_seconds=0.05,
        fill_timeout_seconds=0.2,
        sleep_fn=lambda _s: None,
    )
    receipt = fill_adapter.submit_buy_limit(
        symbol="IWM",
        quantity=Decimal("0.50"),
        limit_price=Decimal("265.00"),
        ref_id="ref-poll-1",
        now_utc=datetime(2026, 12, 24, 17, 50, tzinfo=_UTC),
    )
    assert receipt.filled_quantity == Decimal("0.498123")
    assert receipt.average_fill_price == Decimal("265.42")
    assert poll_count["n"] == 2

    # 2. Unfilled timeout cancels stale order and fails closed
    timeout_adapter = RobinhoodPathAAdapter(
        transport=_PollingTransport(mode="timeout"),
        account_number="RH-MCP-001",
        read_only=False,
        poll_for_fill=True,
        fill_poll_interval_seconds=0.05,
        fill_timeout_seconds=0.1,
        sleep_fn=lambda _s: None,
    )
    with pytest.raises(RobinhoodPathAAdapterError, match="TIMED_OUT_CANCELLED"):
        timeout_adapter.submit_buy_limit(
            symbol="IWM",
            quantity=Decimal("0.50"),
            limit_price=Decimal("265.00"),
            ref_id="ref-poll-2",
            now_utc=datetime(2026, 12, 24, 17, 50, tzinfo=_UTC),
        )
    assert cancelled_ids == ["rh-poll-1"]

    # 3. Preferences persistence (whole shares + refresh interval) & startup helper
    prefs_root = tmp_path / "prefs_data"
    save_bot2_preferences(
        Bot2Preferences(
            theme="dark",
            allocation_pct=Decimal("45"),
            hard_cap_usd=Decimal("500.00"),
            shadow_equity_usd=Decimal("2500.00"),
            allow_fractional_shares=False,
            watchlist_refresh_seconds=120,
        ),
        prefs_root,
    )
    loaded = load_bot2_preferences(prefs_root)
    assert loaded.allow_fractional_shares is False
    assert loaded.watchlist_refresh_seconds == 120

    startup_dir = tmp_path / "startup"
    assert not is_bot2_startup_installed(startup_dir)
    script = install_bot2_startup_shortcut(
        data_root=prefs_root, startup_dir=startup_dir
    )
    assert is_bot2_startup_installed(startup_dir)
    assert "--arm-live" not in script.read_text(encoding="utf-8")
    assert remove_bot2_startup_shortcut(startup_dir) is True
    assert not is_bot2_startup_installed(startup_dir)

    # 4. Hover scroll-wheel guard on Settings spinboxes/comboboxes (matching Bot 1)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _app = QApplication.instance() or QApplication([])
    ctrl = PathADesktopController(
        data_root=tmp_path / "bot2_wheel_test",
        snapshot_fetcher=lambda sd, ts: _universe_snapshots(sd),
        order_registry_root=tmp_path / "shared_reg",
    )
    try:
        win = create_path_a_window(controller=ctrl)
        try:
            spin = win.allocation_spin  # type: ignore[attr-defined]
            assert spin.focusPolicy() == Qt.FocusPolicy.StrongFocus
            before = spin.value()
            wheel_ev = QWheelEvent(
                QPointF(5, 5),
                QPointF(5, 5),
                QPointF(0, 0).toPoint(),
                QPointF(0, 120).toPoint(),
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.NoScrollPhase,
                False,
            )
            QApplication.sendEvent(spin, wheel_ev)
            assert spin.value() == before
        finally:
            win.close()  # type: ignore[attr-defined]
    finally:
        ctrl.close()


def test_bot2_post_audit_fixes_discord_mode_idempotency_flatten_and_ui(
    tmp_path: Path,
) -> None:
    """Verify live Discord emit, mode-isolated daily runs, flatten fills, and UI."""
    import os
    import sqlite3

    from PySide6.QtWidgets import QApplication

    from trading_bot.intraday_bot.desktop_app import (
        build_path_a_stylesheet,
        create_path_a_window,
    )
    from trading_bot.intraday_bot.execution_engine import BrokerOrderReceipt
    from trading_bot.intraday_bot.path_a_strategy import PathAOpenPosition
    from trading_bot.intraday_bot.state_store import IntradayStateStore

    # 1. Composite-key DB migration preserves legacy single-column PK rows
    legacy_db = tmp_path / "legacy_bot2.sqlite3"
    conn = sqlite3.connect(str(legacy_db))
    conn.executescript(
        """
        CREATE TABLE path_a_daily_runs (
            session_date TEXT PRIMARY KEY,
            plan_id TEXT NOT NULL,
            execution_mode TEXT NOT NULL,
            executed_at_utc TEXT NOT NULL,
            exits_executed INTEGER NOT NULL DEFAULT 0,
            entries_executed INTEGER NOT NULL DEFAULT 0,
            realized_pnl_usd TEXT NOT NULL DEFAULT '0',
            notes TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE path_a_equity_curve (
            session_date TEXT PRIMARY KEY,
            execution_mode TEXT NOT NULL,
            recorded_at_utc TEXT NOT NULL,
            bot2_equity_usd TEXT NOT NULL,
            spy_price TEXT,
            open_positions_count INTEGER NOT NULL DEFAULT 0,
            cumulative_realized_pnl_usd TEXT NOT NULL DEFAULT '0'
        );
        INSERT INTO path_a_daily_runs VALUES (
            '2026-12-24', 'plan-shadow', 'READ_ONLY_SHADOW',
            '2026-12-24T17:50:00+00:00', 0, 1, '0', 'shadow'
        );
        INSERT INTO path_a_equity_curve VALUES (
            '2026-12-24', 'READ_ONLY_SHADOW', '2026-12-24T17:50:00+00:00',
            '5000.00', '735.00', 1, '0'
        );
        """
    )
    conn.commit()
    conn.close()

    store = IntradayStateStore(legacy_db)
    try:
        assert store.has_completed_path_a_run(
            date(2026, 12, 24), execution_mode=ExecutionMode.READ_ONLY_SHADOW
        )
        assert not store.has_completed_path_a_run(
            date(2026, 12, 24), execution_mode=ExecutionMode.LIVE_ARMED
        )
        # Same calendar date can record LIVE_ARMED without colliding with SHADOW
        store.record_path_a_daily_run(
            session_date=date(2026, 12, 24),
            plan_id="plan-live",
            execution_mode=ExecutionMode.LIVE_ARMED,
            executed_at_utc=datetime(2026, 12, 24, 17, 51, tzinfo=_UTC),
            exits_executed=0,
            entries_executed=2,
            realized_pnl_usd=Decimal("0"),
            notes="live",
        )
        store.record_path_a_equity_point(
            session_date=date(2026, 12, 24),
            execution_mode=ExecutionMode.LIVE_ARMED,
            recorded_at_utc=datetime(2026, 12, 24, 17, 51, tzinfo=_UTC),
            bot2_equity_usd=Decimal("1308.27"),
            spy_price=Decimal("735.00"),
            open_positions_count=2,
            cumulative_realized_pnl_usd=Decimal("0"),
        )
        assert store.has_completed_path_a_run(
            date(2026, 12, 24), execution_mode=ExecutionMode.LIVE_ARMED
        )
        assert (
            len(store.list_path_a_daily_runs(execution_mode=ExecutionMode.LIVE_ARMED))
            == 1
        )
        assert (
            len(
                store.list_path_a_equity_curve(
                    execution_mode=ExecutionMode.READ_ONLY_SHADOW
                )
            )
            == 1
        )
    finally:
        store.close()

    # 2. record_error & pre-decision health check call alert_sink.emit(...)
    emitted: list[tuple[str, str, str]] = []

    class _FakeAlertSink:
        def emit(
            self,
            *,
            event_type: str,
            severity: str,
            summary: str,
            details: dict[str, str] | None = None,
        ) -> bool:
            del details
            emitted.append((event_type, severity, summary))
            return True

    class _FillOverrideBroker:
        def fetch_broker_share_quantities(self) -> dict[str, Decimal]:
            return {"IWM": Decimal("1.50")}

        def list_open_broker_order_ids(self) -> frozenset[str]:
            return frozenset()

        def submit_buy_limit(self, **kwargs: object) -> BrokerOrderReceipt:
            raise AssertionError("not used")

        def submit_sell_exit(
            self,
            *,
            ref_id: str,
            symbol: str,
            quantity: Decimal,
            reference_price: Decimal,
            aggressive: bool,
            now_utc: datetime,
        ) -> BrokerOrderReceipt:
            del quantity, reference_price, aggressive
            return BrokerOrderReceipt(
                broker_order_id="rh-emerg-99",
                ref_id=ref_id,
                symbol=symbol,
                side="SELL",
                filled_quantity=Decimal("1.50"),
                average_fill_price=Decimal("270.00"),
                recorded_at_utc=now_utc,
            )

    def _failing_equity() -> Decimal:
        raise RuntimeError("oauth_expired")

    ctrl = PathADesktopController(
        data_root=tmp_path / "bot2_audit_ctrl",
        mode=ExecutionMode.LIVE_ARMED,
        broker_adapter=_FillOverrideBroker(),
        equity_fetcher=_failing_equity,
        snapshot_fetcher=lambda sd, ts: _universe_snapshots(sd),
        alert_sink=_FakeAlertSink(),
        order_registry_root=tmp_path / "shared_reg_audit",
    )
    try:
        ctrl.start_loop()
        ctrl.record_error("test_live_worker_boom")
        assert any(
            ev[0] == "PATH_A_WORKER_ERROR" and ev[1] == "CRITICAL" for ev in emitted
        )

        # Pre-decision health check on 2026-12-24 at 12:40 ET (10m before 12:50 ET)
        res = ctrl.maybe_run_pre_decision_health_check(
            datetime(2026, 12, 24, 17, 40, tzinfo=_UTC)
        )
        assert res is not None and res[0] is False
        assert any(
            ev[0] == "PATH_A_HEALTH_CHECK" and ev[1] == "WARNING" for ev in emitted
        )

        # 3. Emergency flatten uses actual receipt fill price ($270.00 vs ref $265.00)
        ctrl.store.open_path_a_position(
            PathAOpenPosition(
                position_id="pos-emerg-1",
                symbol="IWM",
                shares=Decimal("1.50"),
                entry_session_date=date(2026, 12, 24),
                entry_price=Decimal("260.00"),
                entry_broker_order_id="rh-buy-1",
                trading_days_held=0,
                shadow_only=False,
            )
        )
        closed_n = ctrl.trigger_kill_switch(datetime(2026, 12, 24, 17, 45, tzinfo=_UTC))
        assert closed_n == 1
        closed_rows = ctrl.store.list_closed_path_a_positions(shadow_only=False)
        assert len(closed_rows) == 1
        assert closed_rows[0].exit_price == Decimal("270.00")
        assert closed_rows[0].realized_pnl_usd == Decimal("15.00")

        # 4. UI polish: Arm Live Trading, QSpinBox QSS, Daily Loop, escaped &&
        assert "QSpinBox" in build_path_a_stylesheet("dark")
        assert "QSpinBox" in build_path_a_stylesheet("light")
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        _app = QApplication.instance() or QApplication([])
        ctrl.disarm_to_shadow_mode()
        win = create_path_a_window(controller=ctrl)
        try:
            assert win.arm_live_button.text() == "Arm Live Trading"  # type: ignore[attr-defined]
            assert win.start_stop_button.text() == "Start Daily Loop"  # type: ignore[attr-defined]
            assert "&&" in win.save_settings_button.text()  # type: ignore[attr-defined]
        finally:
            win.close()  # type: ignore[attr-defined]
    finally:
        ctrl.close()


def test_bot2_windows_resilience_crash_marker_discord_and_sleep_guard(
    tmp_path: Path,
) -> None:
    """Verify armed-session crash marker, post-reboot Discord alert, and sleep guard."""
    from trading_bot.intraday_bot.desktop_app import LIVE_ARM_INTERLOCK_PHRASE
    from trading_bot.intraday_bot.windows_resilience import (
        ES_CONTINUOUS,
        ES_SYSTEM_REQUIRED,
        Bot2WindowsSleepGuard,
        bot2_armed_marker_path,
        is_bot2_market_sleep_guard_window,
    )

    data_root = tmp_path / "bot2_resilience"
    shared_reg = tmp_path / "shared_reg_resilience"
    fake_transport = _FakeRobinhoodTransport(equity="2616.55")
    live_adapter = RobinhoodPathAAdapter(
        transport=fake_transport, account_number="RH-MCP-001", read_only=False
    )

    # 1. Sleep guard acquires during market hours (including early close) & releases off
    flags_seen: list[int] = []
    guard = Bot2WindowsSleepGuard(
        set_state_fn=lambda flags: (flags_seen.append(flags), True)[1]
    )
    # 2026-12-24 10:00 ET (15:00 UTC) -> inside Christmas Eve early-close window
    in_window = datetime(2026, 12, 24, 15, 0, tzinfo=_UTC)
    after_early_close = datetime(2026, 12, 24, 18, 20, tzinfo=_UTC)
    assert is_bot2_market_sleep_guard_window(in_window) is True
    assert is_bot2_market_sleep_guard_window(after_early_close) is False
    assert guard.sync_for_active_loop(in_window, loop_running=True) is True
    assert guard.active is True
    assert flags_seen[-1] == (ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    assert guard.sync_for_active_loop(after_early_close, loop_running=True) is True
    assert guard.active is False
    assert flags_seen[-1] == ES_CONTINUOUS

    # 2. Arming writes atomic marker + lifecycle event; simulated crash leaves marker
    ctrl1 = PathADesktopController(
        data_root=data_root,
        snapshot_fetcher=lambda sd, ts: _universe_snapshots(sd),
        order_registry_root=shared_reg,
        live_adapter_factory=lambda: live_adapter,
        robinhood_status_label="READ_ONLY",
        sleep_guard=guard,
    )
    ok, _ = ctrl1.arm_live_mode(confirmation_phrase=LIVE_ARM_INTERLOCK_PHRASE)
    assert ok is True
    marker = bot2_armed_marker_path(data_root)
    assert marker.exists()
    # Close DB directly without clean ctrl1.close() to simulate Windows reboot/crash
    ctrl1.store.close()
    assert marker.exists()

    # 3. Relaunch in safe default READ_ONLY_SHADOW detects marker, clears it,
    #    records durable audit event, and emits Discord WARNING alert
    emitted: list[tuple[str, str, str]] = []

    class _FakeSink:
        def emit(
            self,
            *,
            event_type: str,
            severity: str,
            summary: str,
            details: dict[str, str] | None = None,
        ) -> bool:
            del details
            emitted.append((event_type, severity, summary))
            return True

    ctrl2 = PathADesktopController(
        data_root=data_root,
        snapshot_fetcher=lambda sd, ts: _universe_snapshots(sd),
        order_registry_root=shared_reg,
        live_adapter_factory=lambda: live_adapter,
        alert_sink=_FakeSink(),
        robinhood_status_label="READ_ONLY",
        sleep_guard=guard,
    )
    try:
        assert ctrl2.execution_mode is ExecutionMode.READ_ONLY_SHADOW
        assert not marker.exists()
        assert ctrl2.unclean_shutdown_notice is not None
        assert ctrl2.unclean_shutdown_notice.detected is True
        assert any(
            ev[0] == "UNEXPECTED_SHUTDOWN_DISARMED" and ev[1] == "WARNING"
            for ev in emitted
        )
        events = ctrl2.store.list_path_a_lifecycle_events()
        ev_types = [e.event_type for e in events]
        assert "UNEXPECTED_SHUTDOWN_DISARMED" in ev_types
        assert "LIVE_ARMED" in ev_types

        # Clean arm -> disarm removes marker cleanly so next launch has no warning
        ok2, _ = ctrl2.arm_live_mode(confirmation_phrase=LIVE_ARM_INTERLOCK_PHRASE)
        assert ok2 is True
        assert marker.exists()
        ctrl2.disarm_to_shadow_mode()
        assert not marker.exists()

        # Early-close regular market hours check: 2026-12-24 closes at 13:00 ET
        assert ctrl2.is_in_regular_market_hours(
            datetime(2026, 12, 24, 17, 50, tzinfo=_UTC)  # 12:50 ET
        )
        assert not ctrl2.is_in_regular_market_hours(
            datetime(2026, 12, 24, 18, 21, tzinfo=_UTC)  # 13:21 ET (post early close)
        )
        assert not ctrl2.is_in_regular_market_hours(
            datetime(2026, 12, 25, 16, 0, tzinfo=_UTC)  # Christmas Day
        )
    finally:
        ctrl2.close()


def test_bot2_current_price_column_and_wall_clock_auto_refresh(
    tmp_path: Path,
) -> None:
    """Verify Current Price column next to Entry Price and wall-clock auto-refresh."""
    import os
    from datetime import timedelta

    from PySide6.QtWidgets import QApplication

    from trading_bot.intraday_bot.desktop_app import create_path_a_window
    from trading_bot.intraday_bot.path_a_strategy import PathAOpenPosition

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _app = QApplication.instance() or QApplication([])

    snaps = _universe_snapshots(date(2026, 12, 24))
    refresh_calls = 0

    def _fetch(sd: date, ts: datetime) -> dict[str, PathASymbolSnapshot]:
        nonlocal refresh_calls
        del sd, ts
        refresh_calls += 1
        return snaps

    ctrl = PathADesktopController(
        data_root=tmp_path / "bot2_cur_px",
        snapshot_fetcher=_fetch,
        order_registry_root=tmp_path / "shared_reg_cur_px",
    )
    try:
        ctrl.store.open_path_a_position(
            PathAOpenPosition(
                position_id="pos-cur-px-1",
                symbol="GLD",
                shares=Decimal("1.0"),
                entry_price=Decimal("95.00"),
                entry_session_date=date(2026, 12, 24),
                trading_days_held=0,
                entry_broker_order_id="shadow-gld-1",
                shadow_only=True,
            )
        )
        ctrl.update_capital_settings(
            allocation_pct=Decimal("50"),
            hard_cap_usd=None,
            shadow_equity_usd=Decimal("10000.00"),
            watchlist_refresh_seconds=60,
        )
        win = create_path_a_window(controller=ctrl)
        try:
            win._timer.stop()  # type: ignore[attr-defined]
            tbl = win.positions_table  # type: ignore[attr-defined]
            headers = [
                tbl.horizontalHeaderItem(c).text() for c in range(tbl.columnCount())
            ]
            assert headers == [
                "Symbol",
                "Bot 2 Shares",
                "Entry Price",
                "Current Price",
                "Entry Date",
                "Days Held",
            ]
            # Before any refresh, Current Price is '--'
            assert tbl.item(0, 2).text() == "$95.00"
            assert tbl.item(0, 3).text() == "--"

            # After watchlist refresh, Current Price populates from snapshot
            snap_after = ctrl.refresh_watchlist(
                datetime(2026, 12, 24, 15, 30, tzinfo=_UTC)
            )
            win.apply_snapshot(snap_after)  # type: ignore[attr-defined]
            expected_gld = snaps["GLD"].current_price
            assert tbl.item(0, 3).text() == f"${expected_gld:.2f}"

            # Header helper shows active interval and live countdown
            win._update_watchlist_header(refresh_s=60, next_in_s=45)  # type: ignore[attr-defined]
            assert "AUTO 60s — NEXT 00:45" in win.watchlist_header_label.text()  # type: ignore[attr-defined]
            win._update_watchlist_header(refresh_s=0)  # type: ignore[attr-defined]
            assert "AUTO" not in win.watchlist_header_label.text()  # type: ignore[attr-defined]

            # Activity log headlines include full YYYY-MM-DD HH:MM:SS ET date stamps
            assert snap_after.recent_alert_headlines
            first_log = snap_after.recent_alert_headlines[0]
            assert first_log.startswith("[20") and " ET] " in first_log

            # Daily cycle history table includes Executed (ET) and Notes columns
            run_tbl = win.daily_runs_table  # type: ignore[attr-defined]
            run_headers = [
                run_tbl.horizontalHeaderItem(c).text()
                for c in range(run_tbl.columnCount())
            ]
            assert run_headers == [
                "Session Date",
                "Executed (ET)",
                "Mode",
                "Exits",
                "Entries",
                "Day PnL",
                "Bot 2 Equity",
                "SPY Price",
                "Notes",
            ]

            # Wall-clock auto-refresh triggers whenever refresh_s > 0 (including
            # off-hours and with loop stopped) and recovers after an overdue tick.
            bg_triggered: list[bool] = []
            win._run_in_background = lambda work: bg_triggered.append(True)  # type: ignore[attr-defined]
            win._last_auto_refresh_utc = datetime.now(_UTC) - timedelta(seconds=65)  # type: ignore[attr-defined]
            win._tick_count = 7  # intentionally NOT divisible by 60  # type: ignore[attr-defined]
            win._on_tick()  # type: ignore[attr-defined]
            assert len(bg_triggered) == 1

            # Next tick immediately after does NOT re-trigger
            win._on_tick()  # type: ignore[attr-defined]
            assert len(bg_triggered) == 1

            # When refresh_s == 0 (manual only), overdue refresh does NOT trigger
            ctrl.update_capital_settings(
                allocation_pct=Decimal("50"),
                hard_cap_usd=None,
                shadow_equity_usd=Decimal("10000.00"),
                watchlist_refresh_seconds=0,
            )
            win._last_auto_refresh_utc = datetime.now(_UTC) - timedelta(seconds=120)  # type: ignore[attr-defined]
            win._on_tick()  # type: ignore[attr-defined]
            assert len(bg_triggered) == 1
        finally:
            win.close()  # type: ignore[attr-defined]
    finally:
        ctrl.close()


def test_bot2_live_robinhood_position_prices_and_extended_hours_quote(
    tmp_path: Path,
) -> None:
    """Verify extended/24h Robinhood quote selection and open-lot price refresh."""
    from datetime import timedelta

    from trading_bot.intraday_bot.path_a_strategy import PathAOpenPosition
    from trading_bot.intraday_bot.robinhood_path_a_adapter import PathAQuoteSnapshot

    class _ExtendedHoursTransport(_FakeRobinhoodTransport):
        def get_equity_quotes(self, arguments: dict[str, object]) -> dict[str, object]:
            del arguments
            return {
                "data": {
                    "results": [
                        {
                            "symbol": "GLD",
                            "quote": {
                                "symbol": "GLD",
                                "last_trade_price": "332.45",
                                "venue_last_trade_time": "2026-12-24T17:59:59Z",
                                "last_non_reg_trade_price": "328.94",
                                "venue_last_non_reg_trade_time": "2026-12-28T03:46:40Z",
                                "bid_price": "328.90",
                                "ask_price": "329.00",
                            },
                        },
                        {
                            "symbol": "SMH",
                            "quote": {
                                "symbol": "SMH",
                                "last_trade_price": "449.10",
                                "venue_last_trade_time": "2026-12-28T15:00:05Z",
                                "last_non_reg_trade_price": "442.50",
                                "venue_last_non_reg_trade_time": "2026-12-28T13:00:00Z",
                                "bid_price": "449.05",
                                "ask_price": "449.15",
                            },
                        },
                    ]
                }
            }

    adapter = RobinhoodPathAAdapter(
        transport=_ExtendedHoursTransport(equity="2616.15"),
        account_number="RH-MCP-001",
        read_only=True,
    )
    now_sunday = datetime(2026, 12, 28, 3, 47, tzinfo=_UTC)
    quotes = adapter.fetch_live_quotes(["GLD", "SMH"], observed_at_utc=now_sunday)
    # GLD non-regular timestamp is newer -> picks extended/24h price 328.94
    assert quotes["GLD"].last_price == Decimal("328.94")
    # SMH regular timestamp is newer -> picks regular trade price 449.10
    assert quotes["SMH"].last_price == Decimal("449.10")

    # Controller refresh_watchlist overlays live Robinhood quotes onto open lots
    # even outside regular market hours (e.g., Sunday evening 24h market).
    snaps = _universe_snapshots(date(2026, 12, 24))
    live_price = {"GLD": Decimal("328.94")}
    ctrl = PathADesktopController(
        data_root=tmp_path / "bot2_live_px",
        snapshot_fetcher=lambda _sd, _ts: snaps,
        quote_fetcher=lambda syms, ts: {
            s: PathAQuoteSnapshot(
                symbol=s,
                last_price=live_price[s],
                bid_price=live_price[s],
                ask_price=live_price[s],
                observed_at_utc=ts,
            )
            for s in syms
            if s in live_price
        },
        order_registry_root=tmp_path / "shared_reg_px",
    )
    try:
        ctrl.store.open_path_a_position(
            PathAOpenPosition(
                position_id="pos-gld-live-px",
                symbol="GLD",
                shares=Decimal("0.984468"),
                entry_price=Decimal("332.23"),
                entry_session_date=date(2026, 12, 24),
                trading_days_held=0,
                entry_broker_order_id="shadow-gld-live-px",
                shadow_only=True,
            )
        )
        snap1 = ctrl.refresh_watchlist(now_sunday)
        assert dict(snap1.current_prices)["GLD"] == Decimal("328.94")

        # Subsequent refresh picks up updated live Robinhood quote
        live_price["GLD"] = Decimal("330.12")
        snap2 = ctrl.refresh_watchlist(now_sunday + timedelta(minutes=5))
        assert dict(snap2.current_prices)["GLD"] == Decimal("330.12")
    finally:
        ctrl.close()


def test_bot2_cycle_fill_details_in_discord_and_daily_run_history(
    tmp_path: Path,
) -> None:
    """Verify BUY and SELL fill prices & quantities appear in Discord & History."""
    from trading_bot.intraday_bot.path_a_runner import PathADailyRunner
    from trading_bot.intraday_bot.state_store import IntradayStateStore
    from trading_bot.portfolio_manager.bot_isolation import (
        SharedOrderOwnershipRegistry,
    )

    alerts: list[str] = []

    class _CaptureSink:
        def emit(
            self,
            *,
            event_type: str,
            severity: str,
            summary: str,
            details: dict[str, object] | None = None,
        ) -> bool:
            del event_type, severity, details
            alerts.append(summary)
            return True

    store = IntradayStateStore(tmp_path / "fill_details.sqlite3")
    reg = SharedOrderOwnershipRegistry(tmp_path / "shared_reg_fills")
    runner = PathADailyRunner(
        account_fingerprint="0" * 64,
        state_store=store,
        order_registry=reg,
        config=PathAConfig(),
        mode=ExecutionMode.READ_ONLY_SHADOW,
        alert_sink=_CaptureSink(),
    )
    try:
        # Day 1: BUY GLD @ $95.00 (IBS <= 0.20)
        d1 = date(2026, 12, 24)
        snaps1 = _universe_snapshots(d1)
        snaps1["GLD"] = _snap(
            "GLD",
            session_date=d1,
            low="94.50",
            high="104.50",
            price="95.00",
            prior_high="105.00",
        )
        rep1 = runner.run_daily_cycle(
            session_date=d1,
            now_utc=datetime(2026, 12, 24, 17, 50, tzinfo=_UTC),
            account_equity_usd=Decimal("2000.00"),
            snapshots_by_symbol=snaps1,
        )
        assert rep1.entries_executed == 1
        assert "BUY " in rep1.notes and " GLD @ $" in rep1.notes
        assert "BUY " in alerts[-1] and " GLD @ $" in alerts[-1]
        runs1 = store.list_path_a_daily_runs(
            execution_mode=ExecutionMode.READ_ONLY_SHADOW
        )
        assert "BUY " in runs1[0].notes and " GLD @ $" in runs1[0].notes

        # Day 2: SELL GLD above prior_day_high -> appears with price & realized PnL
        d2 = date(2026, 12, 28)
        snaps2 = _universe_snapshots(d2)
        gld_s = snaps2["GLD"]
        snaps2["GLD"] = PathASymbolSnapshot(
            symbol="GLD",
            session_date=d2,
            day_open=gld_s.day_open,
            day_high=gld_s.prior_day_high + Decimal("5.00"),
            day_low=gld_s.day_low,
            current_price=gld_s.prior_day_high + Decimal("4.00"),
            prior_day_high=gld_s.prior_day_high,
            as_of_utc=datetime(2026, 12, 28, 20, 50, tzinfo=_UTC),
        )
        rep2 = runner.run_daily_cycle(
            session_date=d2,
            now_utc=datetime(2026, 12, 28, 20, 50, tzinfo=_UTC),
            account_equity_usd=Decimal("2000.00"),
            snapshots_by_symbol=snaps2,
        )
        assert rep2.exits_executed == 1
        assert "SELL " in rep2.notes and " GLD @ $" in rep2.notes and "$+" in rep2.notes
        assert "bps)" in rep2.notes
        assert "SELL " in alerts[-1] and " GLD @ $" in alerts[-1]
        assert "bps)" in alerts[-1]

        # Verify persisted execution fills and slippage summary aggregation
        fills = store.list_path_a_execution_fills(
            execution_mode=ExecutionMode.READ_ONLY_SHADOW
        )
        assert len(fills) == 2
        assert {f.side for f in fills} == {"BUY", "SELL"}
        # Record synthetic live fills: BUY adverse (+2.0 bps) & SELL improved (-1.0 bps)
        store.record_path_a_execution_fill(
            recorded_at_utc=datetime(2026, 12, 24, 17, 50, tzinfo=_UTC),
            session_date=d1,
            execution_mode=ExecutionMode.LIVE_ARMED,
            symbol="GLD",
            side="BUY",
            shares=Decimal("1.0"),
            reference_price=Decimal("100.00"),
            fill_price=Decimal("100.02"),
            slippage_bps=Decimal("2.0"),
            slippage_usd=Decimal("0.02"),
            broker_order_id="rh-slip-1",
        )
        store.record_path_a_execution_fill(
            recorded_at_utc=datetime(2026, 12, 28, 20, 50, tzinfo=_UTC),
            session_date=d2,
            execution_mode=ExecutionMode.LIVE_ARMED,
            symbol="GLD",
            side="SELL",
            shares=Decimal("1.0"),
            reference_price=Decimal("100.00"),
            fill_price=Decimal("100.01"),
            slippage_bps=Decimal("-1.0"),
            slippage_usd=Decimal("-0.01"),
            broker_order_id="rh-slip-2",
        )
        summary = store.get_path_a_slippage_summary(
            execution_mode=ExecutionMode.LIVE_ARMED
        )
        assert summary.fill_count == 2
        assert summary.avg_slippage_bps == Decimal("0.5")
        assert summary.median_slippage_bps == Decimal("0.5")
        assert summary.total_slippage_usd == Decimal("0.01")

        # Verify Performance tab KPI card renders slippage summary
        import os

        from PySide6.QtWidgets import QApplication

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        _app = QApplication.instance() or QApplication([])
        snap_ui = PathADashboardSnapshot(
            execution_mode=ExecutionMode.LIVE_ARMED,
            kill_switch_active=False,
            kill_switch_reason="",
            session_date_iso="2026-12-28",
            account_equity_usd=Decimal("2616.15"),
            allocated_budget_usd=Decimal("1308.08"),
            allocation_pct=Decimal("50"),
            max_positions=4,
            countdown_text="COMPLETED",
            open_positions=(),
            slippage_summary=summary,
        )
        win = create_path_a_window(initial_snapshot=snap_ui)
        try:
            assert "+0.5 bps avg" in win.perf_slippage_label.text()  # type: ignore[attr-defined]
            assert "(2 fills)" in win.perf_slippage_label.text()  # type: ignore[attr-defined]
        finally:
            win.close()  # type: ignore[attr-defined]
    finally:
        store.close()
