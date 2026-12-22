"""Tests for Phase 2 live order lifecycle monitor and Activity audit trail."""

from __future__ import annotations

import os
from argparse import Namespace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from trading_bot.domain import Symbol
from trading_bot.portfolio_manager.live_order_lifecycle import (
    LiveOrderLifecycleMonitor,
    LiveOrderLifecyclePolicy,
    OrderLifecycleOutcome,
    load_supervised_execution_history,
)
from trading_bot.portfolio_manager.models import (
    AccountBinding,
    ObservationCoverage,
    ObservationProvenance,
    OrderCoverage,
    OrderObservation,
    PortfolioObservation,
)
from trading_bot.portfolio_manager.supervised_execution import (
    StoredExecutionIntent,
    SupervisedExecutionCoordinator,
    SupervisedExecutionPolicy,
    SupervisedExecutionStore,
    SupervisedOrderIntent,
)

_FP = "b" * 64


class _FakeBrokerTransport:
    def __init__(self) -> None:
        self.cancelled_ids: list[str] = []

    def review_equity_order(self, **kwargs: object) -> dict[str, object]:
        return {"ok": True}

    def place_equity_order(self, **kwargs: object) -> dict[str, object]:
        return {"order_id": "rh-ord-001", "status": "SUBMITTED"}

    def cancel_equity_order(
        self, *, account_fingerprint: str, provider_order_id: str
    ) -> dict[str, object]:
        self.cancelled_ids.append(provider_order_id)
        return {"order_id": provider_order_id, "status": "CANCELLED"}


def _make_observation(
    *,
    observed_at: datetime,
    orders: tuple[OrderObservation, ...] = (),
    fingerprint: str = _FP,
    cash: Decimal = Decimal("500.00"),
    equity: Decimal = Decimal("500.00"),
    orders_complete: bool = True,
) -> PortfolioObservation:
    return PortfolioObservation(
        account_fingerprint=fingerprint,
        provenance=ObservationProvenance.ROBINHOOD_READ_ONLY,
        observed_at=observed_at,
        cash=cash,
        buying_power=cash,
        unleveraged_buying_power=cash,
        broker_reported_equity=equity,
        positions=(),
        orders=orders,
        coverage=ObservationCoverage(
            account_bound=True,
            portfolio_complete=True,
            positions_complete=True,
            quotes_complete=True,
            pagination_complete=True,
            order_scope=(
                OrderCoverage.ROBINHOOD_AGENTIC_BOUNDED
                if orders_complete
                else OrderCoverage.NOT_AVAILABLE
            ),
        ),
    )


def _setup_submitted_intent(
    tmp_path: Path,
    *,
    now_utc: datetime,
    quantity: int = 2,
    fingerprint: str = _FP,
) -> tuple[
    SupervisedExecutionCoordinator,
    _FakeBrokerTransport,
    StoredExecutionIntent,
]:
    binding = AccountBinding(fingerprint=fingerprint)
    store = SupervisedExecutionStore(tmp_path / "state", fingerprint)
    transport = _FakeBrokerTransport()
    policy = SupervisedExecutionPolicy(
        max_order_notional_usd=Decimal("250.00"),
        approved_symbols=frozenset({Symbol("SPY"), Symbol("QQQ")}),
    )
    coordinator = SupervisedExecutionCoordinator(
        account_binding=binding,
        store=store,
        transport=transport,
        policy=policy,
    )
    intent = SupervisedOrderIntent(
        intent_id=str(uuid4()),
        leg_id=str(uuid4()),
        account_fingerprint=fingerprint,
        symbol=Symbol("SPY"),
        side="BUY",
        quantity=quantity,
        limit_price=Decimal("50.00"),
        preview_digest="c" * 64,
        observation_snapshot_id=uuid4(),
    )
    store.reserve_intent(intent, at=now_utc)
    stored = store.mark_submitted(
        intent.intent_id,
        intent.leg_id,
        provider_order_id="rh-ord-001",
        at=now_utc,
    )
    return coordinator, transport, stored


def test_lifecycle_monitor_polls_to_full_fill_and_clean_reconciliation(
    tmp_path: Path,
) -> None:
    t0 = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
    coordinator, transport, stored = _setup_submitted_intent(tmp_path, now_utc=t0)

    times = iter(
        [
            t0,
            t0 + timedelta(seconds=10),
            t0 + timedelta(seconds=25),
            t0 + timedelta(seconds=30),
        ]
    )
    last_t = [t0 + timedelta(seconds=30)]

    def fake_clock() -> datetime:
        try:
            v = next(times)
            last_t[0] = v
            return v
        except StopIteration:
            return last_t[0]

    obs_seq = iter(
        [
            # Poll 1: still open/submitted
            _make_observation(
                observed_at=t0 + timedelta(seconds=10),
                orders=(
                    OrderObservation(
                        order_id="rh-ord-001",
                        symbol=Symbol("SPY"),
                        side="BUY",
                        state="confirmed",
                        quantity=Decimal("2"),
                        filled_quantity=Decimal("0"),
                        created_at=t0,
                    ),
                ),
            ),
            # Poll 2: filled!
            _make_observation(
                observed_at=t0 + timedelta(seconds=25),
                orders=(
                    OrderObservation(
                        order_id="rh-ord-001",
                        symbol=Symbol("SPY"),
                        side="BUY",
                        state="filled",
                        quantity=Decimal("2"),
                        filled_quantity=Decimal("2"),
                        created_at=t0,
                    ),
                ),
            ),
            # Final post-trade reconciliation snapshot: no open orders
            _make_observation(
                observed_at=t0 + timedelta(seconds=30),
                orders=(),
            ),
        ]
    )

    monitor = LiveOrderLifecycleMonitor(
        coordinator=coordinator,
        observe_fn=lambda: next(obs_seq),
        policy=LiveOrderLifecyclePolicy(poll_interval_seconds=1.0),
        clock=fake_clock,
        sleep_fn=lambda _s: None,
    )
    report = monitor.monitor_and_reconcile([stored])
    assert report.outcome is OrderLifecycleOutcome.ALL_FILLED
    assert report.filled_count == 1
    assert report.cancelled_count == 0
    assert report.reconciliation_clean is True
    assert report.kill_switch_engaged is False
    assert transport.cancelled_ids == []


def test_lifecycle_monitor_partial_fill_then_timeout_cancels_remainder(
    tmp_path: Path,
) -> None:
    t0 = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
    coordinator, transport, stored = _setup_submitted_intent(
        tmp_path, now_utc=t0, quantity=4
    )

    # First tick is at t0+60s (partial fill 1/4), second tick hits timeout at t0+1000s.
    times = iter(
        [
            t0,
            t0 + timedelta(seconds=60),
            t0 + timedelta(seconds=1000),
            t0 + timedelta(seconds=1005),
        ]
    )
    last_t = [t0 + timedelta(seconds=1005)]

    def fake_clock() -> datetime:
        try:
            v = next(times)
            last_t[0] = v
            return v
        except StopIteration:
            return last_t[0]

    partial_obs = _make_observation(
        observed_at=t0 + timedelta(seconds=60),
        orders=(
            OrderObservation(
                order_id="rh-ord-001",
                symbol=Symbol("SPY"),
                side="BUY",
                state="partially_filled",
                quantity=Decimal("4"),
                filled_quantity=Decimal("1"),
                created_at=t0,
            ),
        ),
    )
    obs_seq = iter(
        [
            partial_obs,
            partial_obs,
            _make_observation(observed_at=t0 + timedelta(seconds=1005), orders=()),
        ]
    )

    monitor = LiveOrderLifecycleMonitor(
        coordinator=coordinator,
        observe_fn=lambda: next(obs_seq),
        policy=LiveOrderLifecyclePolicy(
            poll_interval_seconds=1.0,
            order_timeout_seconds=900.0,
        ),
        clock=fake_clock,
        sleep_fn=lambda _s: None,
    )
    report = monitor.monitor_and_reconcile([stored])
    assert report.outcome is OrderLifecycleOutcome.PARTIALLY_FILLED_AND_CANCELLED
    assert report.cancelled_count == 1
    assert report.partially_filled_count == 1
    assert report.reconciliation_clean is True
    assert transport.cancelled_ids == ["rh-ord-001"]


def test_lifecycle_monitor_cancels_open_order_at_pre_close_cutoff(
    tmp_path: Path,
) -> None:
    # 2026-12-14 is EST (UTC-5): regular close is 21:00 UTC (4:00 PM ET).
    # 20:51 UTC is 3:51 PM ET -> past the 10-minute pre-close cutoff (3:50 PM ET).
    t_near_close = datetime(2026, 12, 14, 20, 51, tzinfo=UTC)
    coordinator, transport, stored = _setup_submitted_intent(
        tmp_path, now_utc=t_near_close
    )

    obs_seq = iter(
        [
            _make_observation(
                observed_at=t_near_close,
                orders=(
                    OrderObservation(
                        order_id="rh-ord-001",
                        symbol=Symbol("SPY"),
                        side="BUY",
                        state="confirmed",
                        quantity=Decimal("2"),
                        filled_quantity=Decimal("0"),
                        created_at=t_near_close,
                    ),
                ),
            ),
            _make_observation(observed_at=t_near_close, orders=()),
        ]
    )

    monitor = LiveOrderLifecycleMonitor(
        coordinator=coordinator,
        observe_fn=lambda: next(obs_seq),
        policy=LiveOrderLifecyclePolicy(
            poll_interval_seconds=1.0,
            order_timeout_seconds=900.0,
            pre_close_cutoff_minutes=10,
        ),
        clock=lambda: t_near_close,
        sleep_fn=lambda _s: None,
    )
    report = monitor.monitor_and_reconcile([stored])
    assert report.outcome is OrderLifecycleOutcome.CANCELLED_PRE_CLOSE
    assert report.cancelled_count == 1
    assert report.reconciliation_clean is True
    assert transport.cancelled_ids == ["rh-ord-001"]


def test_lifecycle_monitor_engages_kill_switch_on_reconciliation_mismatch(
    tmp_path: Path,
) -> None:
    t0 = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
    coordinator, _transport, stored = _setup_submitted_intent(tmp_path, now_utc=t0)

    obs_seq = iter(
        [
            # Order reports filled...
            _make_observation(
                observed_at=t0,
                orders=(
                    OrderObservation(
                        order_id="rh-ord-001",
                        symbol=Symbol("SPY"),
                        side="BUY",
                        state="filled",
                        quantity=Decimal("2"),
                        filled_quantity=Decimal("2"),
                        created_at=t0,
                    ),
                ),
            ),
            # ...but post-trade reconciliation sees an unknown pending order!
            _make_observation(
                observed_at=t0,
                orders=(
                    OrderObservation(
                        order_id="rh-unknown-999",
                        symbol=Symbol("QQQ"),
                        side="BUY",
                        state="confirmed",
                        quantity=Decimal("1"),
                        filled_quantity=Decimal("0"),
                        created_at=t0,
                    ),
                ),
            ),
        ]
    )

    monitor = LiveOrderLifecycleMonitor(
        coordinator=coordinator,
        observe_fn=lambda: next(obs_seq),
        policy=LiveOrderLifecyclePolicy(poll_interval_seconds=1.0),
        clock=lambda: t0,
        sleep_fn=lambda _s: None,
    )
    report = monitor.monitor_and_reconcile([stored])
    assert report.outcome is OrderLifecycleOutcome.HALTED_RECONCILIATION_MISMATCH
    assert report.reconciliation_clean is False
    assert report.kill_switch_engaged is True
    assert coordinator.store.kill_switch_state().engaged is True


def test_lifecycle_monitor_halts_and_cancels_when_kill_switch_engaged(
    tmp_path: Path,
) -> None:
    t0 = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
    coordinator, transport, stored = _setup_submitted_intent(tmp_path, now_utc=t0)
    coordinator.engage_kill_switch(reason="Operator halt", actor="owner", at=t0)

    monitor = LiveOrderLifecycleMonitor(
        coordinator=coordinator,
        observe_fn=lambda: _make_observation(observed_at=t0),
        clock=lambda: t0,
        sleep_fn=lambda _s: None,
    )
    report = monitor.monitor_and_reconcile([stored])
    assert report.outcome is OrderLifecycleOutcome.HALTED_KILL_SWITCH
    assert report.kill_switch_engaged is True
    assert transport.cancelled_ids == ["rh-ord-001"]


def test_activity_tab_renders_supervised_live_bot_orders(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QTableWidget

    from trading_bot.portfolio_manager.application import build_application_service
    from trading_bot.portfolio_manager.gui_preferences import (
        PortfolioManagerPreferences,
    )
    from trading_bot.portfolio_manager.operational_window import PortfolioManagerWindow

    app = QApplication.instance() or QApplication([])
    assert app is not None

    args = Namespace(
        demo="pm1",
        mode="shadow",
        state_root=tmp_path / "state",
        research_interval=0.0,
        theme="dark",
        market_inputs_dir=None,
        shadow_observation_json=None,
        shadow_strategy="low_turn_dual_trend",
        withdrawal_reserve_pct=Decimal("10"),
        universe="SPY,QQQ,SHY,IEF",
        open_buffer_minutes=5,
        close_buffer_minutes=5,
        whole_shares_only=False,
        pivot_evidence_json=None,
    )
    service = build_application_service(args)
    fp = service.snapshot().account_fingerprint

    t0 = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
    coordinator, _transport, stored = _setup_submitted_intent(
        tmp_path, now_utc=t0, fingerprint=fp
    )
    coordinator.store.record_fill_progress(
        stored.intent_id,
        stored.leg_id,
        filled_quantity=2,
        status="FILLED",
        at=t0 + timedelta(seconds=20),
    )

    history = load_supervised_execution_history(tmp_path, fp)
    assert len(history) == 1
    assert history[0].status == "FILLED"

    window = PortfolioManagerWindow(
        service,
        data_root=tmp_path,
        preferences=PortfolioManagerPreferences(),
    )
    try:
        table = window.findChild(QTableWidget, "pmSupervisedOrdersTable")
        assert table is not None
        assert table.rowCount() == 1
        assert table.item(0, 1).text() == "SPY"
        assert table.item(0, 6).text() == "FILLED"
        assert "filled 1" in window._supervised_orders_summary.text()
    finally:
        window.close()
        app.processEvents()


def test_lifecycle_monitor_tracks_fractional_fills_and_persists_decimal_shares(
    tmp_path: Path,
) -> None:
    """Fractional dollar orders (quantity=None) preserve exact Decimal filled_shares."""
    t0 = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
    store = SupervisedExecutionStore(tmp_path / "state", _FP)
    transport = _FakeBrokerTransport()
    policy = SupervisedExecutionPolicy(
        live_order_dispatch_enabled=True,
        max_order_notional_usd=Decimal("100.00"),
        approved_symbols=frozenset({Symbol("SPY")}),
        maximum_observation_age=timedelta(minutes=5),
    )
    coordinator = SupervisedExecutionCoordinator(
        account_binding=AccountBinding(_FP),
        policy=policy,
        store=store,
        transport=transport,
        enforce_trading_window=False,
    )
    obs_init = _make_observation(observed_at=t0)
    intent = SupervisedOrderIntent(
        intent_id="11111111-1111-5111-8111-111111111111",
        leg_id="22222222-2222-5222-8222-222222222222",
        account_fingerprint=_FP,
        symbol=Symbol("SPY"),
        side="BUY",
        quantity=None,
        limit_price=None,
        preview_digest="a" * 64,
        observation_snapshot_id=obs_init.snapshot_id,
        order_type="market",
        dollar_amount=Decimal("45.00"),
    )
    approval = coordinator.authorize_order(
        intent, approved_by="owner", approved_at=t0, approved_monotonic_ns=100
    )
    res = coordinator.dispatch_order(
        approval, obs_init, now_utc=t0, now_monotonic_ns=200
    )
    assert res.status == "SUBMITTED"
    stored = store.get_intent(intent.intent_id, intent.leg_id)
    assert stored is not None

    obs_seq = iter(
        [
            _make_observation(
                observed_at=t0 + timedelta(seconds=5),
                orders=(
                    OrderObservation(
                        order_id="rh-ord-001",
                        symbol=Symbol("SPY"),
                        side="BUY",
                        state="partially_filled",
                        quantity=None,
                        filled_quantity=Decimal("0.03124"),
                        created_at=t0,
                    ),
                ),
            ),
            _make_observation(
                observed_at=t0 + timedelta(seconds=10),
                orders=(
                    OrderObservation(
                        order_id="rh-ord-001",
                        symbol=Symbol("SPY"),
                        side="BUY",
                        state="filled",
                        quantity=None,
                        filled_quantity=Decimal("0.06248"),
                        created_at=t0,
                    ),
                ),
            ),
            _make_observation(observed_at=t0 + timedelta(seconds=12), orders=()),
        ]
    )

    monitor = LiveOrderLifecycleMonitor(
        coordinator=coordinator,
        observe_fn=lambda: next(obs_seq),
        policy=LiveOrderLifecyclePolicy(poll_interval_seconds=1.0),
        clock=lambda: t0 + timedelta(seconds=15),
        sleep_fn=lambda _s: None,
    )
    report = monitor.monitor_and_reconcile([stored])
    assert report.outcome is OrderLifecycleOutcome.ALL_FILLED
    assert report.reconciliation_clean is True

    import json
    import sqlite3

    db_path = tmp_path / "state" / _FP / "supervised-execution.sqlite3"
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT detail_json FROM broker_execution_events "
            "WHERE event_type = 'FILL_PROGRESS' ORDER BY sequence ASC"
        ).fetchall()
    fill_details = [json.loads(r[0]) for r in rows]
    assert len(fill_details) == 2
    assert Decimal(fill_details[0]["filled_shares"]) == Decimal("0.03124")
    assert Decimal(fill_details[1]["filled_shares"]) == Decimal("0.06248")


def test_lifecycle_monitor_unsettled_sell_proceeds_does_not_engage_kill_switch(
    tmp_path: Path,
) -> None:
    """Normal post-SELL unsettled proceeds must not trip a false kill switch."""
    t0 = datetime(2026, 4, 13, 14, 0, tzinfo=UTC)
    store = SupervisedExecutionStore(tmp_path / "state", _FP)
    transport = _FakeBrokerTransport()
    policy = SupervisedExecutionPolicy(
        live_order_dispatch_enabled=True,
        max_order_notional_usd=Decimal("100.00"),
        approved_symbols=frozenset({Symbol("SPY")}),
        maximum_observation_age=timedelta(minutes=5),
    )
    coordinator = SupervisedExecutionCoordinator(
        account_binding=AccountBinding(_FP),
        policy=policy,
        store=store,
        transport=transport,
        enforce_trading_window=False,
    )
    from trading_bot.portfolio_manager.models import PositionObservation

    coverage = ObservationCoverage(
        account_bound=True,
        portfolio_complete=True,
        positions_complete=True,
        quotes_complete=True,
        pagination_complete=True,
        order_scope=OrderCoverage.ROBINHOOD_AGENTIC_BOUNDED,
    )
    sell_obs = PortfolioObservation(
        account_fingerprint=_FP,
        provenance=ObservationProvenance.ROBINHOOD_READ_ONLY,
        observed_at=t0,
        cash=Decimal("0.00"),
        buying_power=Decimal("0.00"),
        unleveraged_buying_power=Decimal("0.00"),
        broker_reported_equity=Decimal("100.00"),
        positions=(
            PositionObservation(
                symbol=Symbol("SPY"),
                quantity=Decimal("0.200000"),
                available_to_sell=Decimal("0.200000"),
                average_cost=Decimal("500.00"),
                current_price=Decimal("500.00"),
                price_observed_at=t0,
            ),
        ),
        orders=(),
        coverage=coverage,
    )
    intent = SupervisedOrderIntent(
        intent_id=str(uuid4()),
        leg_id=str(uuid4()),
        account_fingerprint=_FP,
        symbol=Symbol("SPY"),
        side="SELL",
        quantity=None,
        limit_price=None,
        order_type="market",
        dollar_amount=Decimal("50.00"),
        preview_digest="c" * 64,
        observation_snapshot_id=sell_obs.snapshot_id,
    )
    approval = coordinator.authorize_order(
        intent, approved_by="owner", approved_at=t0, approved_monotonic_ns=100
    )
    dispatch = coordinator.dispatch_order(
        approval, sell_obs, now_utc=t0, now_monotonic_ns=200
    )
    assert dispatch.status == "SUBMITTED"
    stored = coordinator.store.get_intent(intent.intent_id, intent.leg_id)
    assert stored is not None

    # After SELL fills, cash rises to $50 while unleveraged_buying_power is still $0.
    filled_obs = PortfolioObservation(
        account_fingerprint=_FP,
        provenance=ObservationProvenance.ROBINHOOD_READ_ONLY,
        observed_at=t0 + timedelta(seconds=5),
        cash=Decimal("50.00"),
        buying_power=Decimal("0.00"),
        unleveraged_buying_power=Decimal("0.00"),
        broker_reported_equity=Decimal("100.00"),
        positions=(
            PositionObservation(
                symbol=Symbol("SPY"),
                quantity=Decimal("0.100000"),
                available_to_sell=Decimal("0.100000"),
                average_cost=Decimal("500.00"),
                current_price=Decimal("500.00"),
                price_observed_at=t0 + timedelta(seconds=5),
            ),
        ),
        orders=(
            OrderObservation(
                order_id="rh-ord-001",
                symbol=Symbol("SPY"),
                side="SELL",
                state="filled",
                quantity=None,
                filled_quantity=Decimal("0.100000"),
                created_at=t0,
            ),
        ),
        coverage=coverage,
    )
    final_obs = PortfolioObservation(
        account_fingerprint=_FP,
        provenance=ObservationProvenance.ROBINHOOD_READ_ONLY,
        observed_at=t0 + timedelta(seconds=8),
        cash=Decimal("50.00"),
        buying_power=Decimal("0.00"),
        unleveraged_buying_power=Decimal("0.00"),
        broker_reported_equity=Decimal("100.00"),
        positions=filled_obs.positions,
        orders=(),
        coverage=coverage,
    )
    obs_seq = iter([filled_obs, final_obs])
    monitor = LiveOrderLifecycleMonitor(
        coordinator=coordinator,
        observe_fn=lambda: next(obs_seq),
        policy=LiveOrderLifecyclePolicy(poll_interval_seconds=1.0),
        clock=lambda: t0 + timedelta(seconds=10),
        sleep_fn=lambda _s: None,
    )
    report = monitor.monitor_and_reconcile([stored])
    assert report.outcome is OrderLifecycleOutcome.ALL_FILLED
    assert report.kill_switch_engaged is False
    assert report.reconciliation_clean is False
    assert report.reconciliation_blockers == ("UNSETTLED_SELL_PROCEEDS_RISK",)
    assert coordinator.store.kill_switch_state().engaged is False


def test_activity_tables_render_pst_strategy_k_targets_and_bot_ownership(
    tmp_path: Path,
) -> None:
    """Activity tables show PST times, Strategy K targets, and Bot 1/Bot 2 owners."""
    from argparse import Namespace
    from uuid import uuid4

    from PySide6.QtWidgets import QApplication, QTableWidget

    from trading_bot.portfolio_manager.application import (
        build_application_service,
    )
    from trading_bot.portfolio_manager.application_service import (
        DecisionDisplay,
        HistoryEntry,
        OutcomePresentation,
    )
    from trading_bot.portfolio_manager.bot_isolation import (
        BotId,
        SharedOrderOwnershipRegistry,
    )
    from trading_bot.portfolio_manager.gui_preferences import (
        PortfolioManagerPreferences,
    )
    from trading_bot.portfolio_manager.models import OrderOwnership
    from trading_bot.portfolio_manager.operational_window import (
        PortfolioManagerWindow,
    )

    app = QApplication.instance() or QApplication([])
    args = Namespace(
        demo="pm1",
        mode="shadow",
        state_root=tmp_path / "state",
        research_interval=0.0,
        theme="dark",
        market_inputs_dir=None,
        shadow_observation_json=None,
        shadow_strategy="low_turn_dual_trend",
        withdrawal_reserve_pct=Decimal("10"),
        universe="SPY,QQQ,SHY,IEF",
        open_buffer_minutes=5,
        close_buffer_minutes=5,
        whole_shares_only=False,
        pivot_evidence_json=None,
    )
    service = build_application_service(args)
    fp = service.snapshot().account_fingerprint

    t0 = datetime(2026, 12, 22, 17, 2, tzinfo=UTC)
    coordinator, _transport, stored = _setup_submitted_intent(
        tmp_path, now_utc=t0, fingerprint=fp
    )
    coordinator.store.record_fill_progress(
        stored.intent_id,
        stored.leg_id,
        filled_quantity=2,
        status="FILLED",
        at=t0 + timedelta(seconds=20),
    )
    bot1_order_id = stored.provider_order_id
    assert bot1_order_id is not None

    reg = SharedOrderOwnershipRegistry(tmp_path / "state" / "shared-order-registry")
    reg.register_order(
        account_fingerprint=fp,
        broker_order_id="rh-bot2-001",
        ref_id="bot2-ref-1",
        bot_id=BotId.INTRADAY_BOT2,
        symbol="QQQ",
        side="BUY",
        recorded_at=t0,
    )

    window = PortfolioManagerWindow(
        service,
        data_root=tmp_path,
        preferences=PortfolioManagerPreferences(),
    )
    try:
        # 1. Decision and research history
        pres = OutcomePresentation(
            portfolio_snapshot_id=uuid4(),
            research_input_id=uuid4(),
            decision_batch_id=uuid4(),
            strategy_id="DUAL_SLEEVE_TREND_SECTOR_MOMENTUM_V1",
            strategy_version="PM_SHADOW_STRATEGY_K_V1",
            decision_at=t0,
            decisions=(
                DecisionDisplay(
                    symbol="SPY",
                    action="HOLD",
                    target_quantity=None,
                    rationale=(
                        "Strategy K Dual-Sleeve (2026-11-30) selected "
                        "SHY,XLK,XLE,SMH; hold flat on SPY."
                    ),
                    risk_status="APPROVED",
                    risk_reasons=(),
                    recommendation_id="rec-1",
                    evidence_available=True,
                    provider_diagnostics=(),
                ),
            ),
            preview_legs=(),
        )
        from types import SimpleNamespace

        window._render_history(
            (HistoryEntry(stored=SimpleNamespace(), presentation=pres),)  # type: ignore[arg-type]
        )
        hist = window.findChild(QTableWidget, "portfolioManagerHistory")
        assert hist is not None
        assert hist.horizontalHeaderItem(0).text() == "Time (PST)"
        assert hist.horizontalHeaderItem(3).text() == "Target / Signal"
        assert "PST" in hist.item(0, 0).text()
        assert hist.item(0, 1).text() == "Strategy K (Dual-Sleeve)"
        assert hist.item(0, 3).text() == "SHY, XLK, XLE, SMH"
        assert "Signal 2026-11-30" in hist.item(0, 5).text()

        # 2. Observed orders cross-referenced with Bot 1 + Bot 2 ledgers
        obs = PortfolioObservation(
            account_fingerprint=fp,
            provenance=ObservationProvenance.ROBINHOOD_READ_ONLY,
            observed_at=t0,
            cash=Decimal("10.00"),
            buying_power=Decimal("10.00"),
            unleveraged_buying_power=Decimal("10.00"),
            broker_reported_equity=Decimal("100.00"),
            positions=(),
            orders=(
                OrderObservation(
                    order_id=bot1_order_id,
                    symbol=stored.symbol,
                    side="buy",
                    state="filled",
                    quantity=Decimal("2"),
                    filled_quantity=Decimal("2"),
                    created_at=t0,
                    ownership=OrderOwnership.UNKNOWN,
                ),
                OrderObservation(
                    order_id="rh-bot2-001",
                    symbol=Symbol("QQQ"),
                    side="buy",
                    state="filled",
                    quantity=Decimal("0.100000"),
                    filled_quantity=Decimal("0.100000"),
                    created_at=t0,
                    ownership=OrderOwnership.UNKNOWN,
                ),
                OrderObservation(
                    order_id="rh-manual-001",
                    symbol=Symbol("AAPL"),
                    side="sell",
                    state="filled",
                    quantity=Decimal("1"),
                    filled_quantity=Decimal("1"),
                    created_at=t0,
                    ownership=OrderOwnership.UNKNOWN,
                ),
            ),
            coverage=ObservationCoverage(
                account_bound=True,
                portfolio_complete=True,
                positions_complete=True,
                quotes_complete=True,
                pagination_complete=True,
                order_scope=OrderCoverage.ROBINHOOD_ACCOUNT_SCOPE_UNQUALIFIED,
            ),
        )
        window._render_observed_orders(obs)
        obs_table = window.findChild(QTableWidget, "portfolioManagerObservedOrders")
        assert obs_table is not None
        assert obs_table.horizontalHeaderItem(0).text() == "Time (PST)"
        assert obs_table.horizontalHeaderItem(6).text() == "Owner"
        assert "PST" in obs_table.item(0, 0).text()
        assert obs_table.item(0, 1).text() == stored.symbol.value
        assert obs_table.item(0, 2).text() == "BUY"
        assert obs_table.item(0, 3).text() == "Filled"
        assert obs_table.item(0, 6).text() == "Bot 1 (PM)"
        assert obs_table.item(0, 7).text() == f"${stored.order_notional:,.2f}"
        assert obs_table.item(1, 6).text() == "Bot 2 (Intraday)"
        assert obs_table.item(2, 6).text() == "Unattributed"
        assert "Robinhood broker order feed" in window._orders_heading.text()

        # 3. Supervised live bot orders uses PST and _StableTableWidget
        sup_table = window.findChild(QTableWidget, "pmSupervisedOrdersTable")
        assert sup_table is not None
        assert sup_table.horizontalHeaderItem(0).text() == "Time (PST)"
        assert sup_table.rowCount() == 1
        assert "PST" in sup_table.item(0, 0).text()
        assert sup_table.item(0, 1).text() == stored.symbol.value
        assert sup_table.item(0, 2).text() == "BUY"
        assert sup_table.item(0, 6).text() == "FILLED"
    finally:
        window.close()
        app.processEvents()
