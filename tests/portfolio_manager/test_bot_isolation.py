"""Focused tests for multi-bot sleeve isolation & shared order ownership."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from trading_bot.domain import Symbol
from trading_bot.portfolio_manager.bot_isolation import (
    AccountMode,
    BotCapitalSleevePolicy,
    BotId,
    BotIsolationError,
    PeerBotReserveMode,
    SharedOrderOwnershipRegistry,
    build_bot1_sleeve_adjusted_snapshot,
    compute_peer_reserved_cash,
    compute_unallocated_peer_cash,
    default_bot1_core_sleeve,
    default_bot2_micro_pilot_sleeve,
    load_bot2_peer_sleeve_policy,
    resolve_peer_bot_reserve,
    validate_peer_sleeve_isolation,
)
from trading_bot.portfolio_manager.models import (
    AccountBinding,
    ObservationCoverage,
    ObservationProvenance,
    OrderCoverage,
    OrderObservation,
    OrderOwnership,
    PortfolioObservation,
)
from trading_bot.portfolio_manager.supervised_execution import (
    SupervisedExecutionCoordinator,
    SupervisedExecutionPolicy,
    SupervisedExecutionStore,
)

_FP = "a" * 64
_NOW = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)


def test_default_sleeves_enforce_unleveraged_long_only_and_isolation(
    tmp_path: Path,
) -> None:
    bot1 = default_bot1_core_sleeve(state_root=tmp_path / "bot1")
    bot2 = default_bot2_micro_pilot_sleeve(state_root=tmp_path / "bot2")
    validate_peer_sleeve_isolation(bot1, bot2)

    assert bot1.account_mode is AccountMode.LIMITED_MARGIN_NO_PDT
    assert bot2.account_mode is AccountMode.LIMITED_MARGIN_NO_PDT
    assert bot2.instant_intraday_recycling_allowed is True
    assert bot2.borrow_allowed is False
    assert bot2.short_selling_allowed is False
    assert bot2.max_gross_exposure_ratio == Decimal("1")

    # Micro-pilot sleeve ($1,000 cap, 20% equity cap) bounded by buying power.
    assert bot2.compute_effective_sleeve_budget(
        account_equity=Decimal("30000.00"),
        available_buying_power=Decimal("2500.00"),
    ) == Decimal("1000.00")
    assert bot2.compute_effective_sleeve_budget(
        account_equity=Decimal("4000.00"),
        available_buying_power=Decimal("2500.00"),
    ) == Decimal("800.00")
    assert bot2.compute_effective_sleeve_budget(
        account_equity=Decimal("30000.00"),
        available_buying_power=Decimal("350.199"),
    ) == Decimal("350.19")

    # Cash Bot 1 must reserve for Bot 2.
    assert compute_peer_reserved_cash(
        account_equity=Decimal("30000.00"),
        peer_sleeve_policy=bot2,
    ) == Decimal("1000.00")
    assert compute_peer_reserved_cash(
        account_equity=Decimal("3000.00"),
        peer_sleeve_policy=bot2,
    ) == Decimal("600.00")


def test_sleeve_policy_rejects_borrow_short_leverage_and_overlap(
    tmp_path: Path,
) -> None:
    with pytest.raises(BotIsolationError, match="BORROW_NOT_AUTHORIZED"):
        BotCapitalSleevePolicy(
            bot_id=BotId.INTRADAY_BOT2,
            max_sleeve_usd=Decimal("1000"),
            max_sleeve_equity_pct=Decimal("20"),
            state_root=tmp_path / "bot2",
            borrow_allowed=True,
        )

    with pytest.raises(BotIsolationError, match="SHORT_SELLING_NOT_AUTHORIZED"):
        BotCapitalSleevePolicy(
            bot_id=BotId.INTRADAY_BOT2,
            max_sleeve_usd=Decimal("1000"),
            max_sleeve_equity_pct=Decimal("20"),
            state_root=tmp_path / "bot2",
            short_selling_allowed=True,
        )

    with pytest.raises(BotIsolationError, match="LEVERAGE_NOT_AUTHORIZED"):
        BotCapitalSleevePolicy(
            bot_id=BotId.INTRADAY_BOT2,
            max_sleeve_usd=Decimal("1000"),
            max_sleeve_equity_pct=Decimal("20"),
            state_root=tmp_path / "bot2",
            max_gross_exposure_ratio=Decimal("1.5"),
        )

    bot1 = default_bot1_core_sleeve(state_root=tmp_path / "shared")
    bot2_nested = default_bot2_micro_pilot_sleeve(
        state_root=tmp_path / "shared" / "bot2"
    )
    with pytest.raises(BotIsolationError, match="OVERLAPPING_BOT_STATE_ROOTS"):
        validate_peer_sleeve_isolation(bot1, bot2_nested)

    bot2_over = default_bot2_micro_pilot_sleeve(
        state_root=tmp_path / "bot2", max_sleeve_equity_pct=Decimal("25.0")
    )
    with pytest.raises(
        BotIsolationError, match="COMBINED_SLEEVE_EQUITY_PCT_EXCEEDS_100"
    ):
        validate_peer_sleeve_isolation(bot1, bot2_over)


def test_shared_order_ownership_registry_roundtrip_and_conflict(
    tmp_path: Path,
) -> None:
    registry = SharedOrderOwnershipRegistry(tmp_path / "registry")
    assert (
        registry.known_peer_bot_order_ids(
            account_fingerprint=_FP, own_bot_id=BotId.PORTFOLIO_MANAGER_BOT1
        )
        == frozenset()
    )
    assert (
        registry.lookup_owner(account_fingerprint=_FP, broker_order_id="rh-1") is None
    )

    rec1 = registry.register_order(
        account_fingerprint=_FP,
        broker_order_id="rh-bot1-1",
        ref_id="ref-1",
        bot_id=BotId.PORTFOLIO_MANAGER_BOT1,
        symbol="SPY",
        side="BUY",
        recorded_at=_NOW,
    )
    rec2 = registry.register_order(
        account_fingerprint=_FP,
        broker_order_id="rh-bot2-1",
        ref_id="ref-2",
        bot_id=BotId.INTRADAY_BOT2,
        symbol="NVDA",
        side="BUY",
        recorded_at=_NOW,
    )
    assert rec1.bot_id is BotId.PORTFOLIO_MANAGER_BOT1
    assert rec2.bot_id is BotId.INTRADAY_BOT2

    # Idempotent re-registration by the same bot succeeds.
    rec2_again = registry.register_order(
        account_fingerprint=_FP,
        broker_order_id="rh-bot2-1",
        ref_id="ref-2",
        bot_id=BotId.INTRADAY_BOT2,
        symbol="NVDA",
        side="BUY",
        recorded_at=_NOW,
    )
    assert rec2_again == rec2

    # Cross-bot ownership conflict fails closed.
    with pytest.raises(BotIsolationError, match="ORDER_OWNERSHIP_CONFLICT"):
        registry.register_order(
            account_fingerprint=_FP,
            broker_order_id="rh-bot2-1",
            ref_id="ref-2",
            bot_id=BotId.PORTFOLIO_MANAGER_BOT1,
            symbol="NVDA",
            side="BUY",
            recorded_at=_NOW,
        )

    assert (
        registry.lookup_owner(account_fingerprint=_FP, broker_order_id="rh-bot2-1")
        is BotId.INTRADAY_BOT2
    )
    assert registry.known_order_ids_for_bot(
        account_fingerprint=_FP, bot_id=BotId.INTRADAY_BOT2
    ) == frozenset({"rh-bot2-1"})
    assert registry.known_peer_bot_order_ids(
        account_fingerprint=_FP, own_bot_id=BotId.PORTFOLIO_MANAGER_BOT1
    ) == frozenset({"rh-bot2-1"})
    assert registry.known_peer_bot_order_ids(
        account_fingerprint=_FP, own_bot_id=BotId.INTRADAY_BOT2
    ) == frozenset({"rh-bot1-1"})


class _StubTransport:
    def review_equity_order(self, **kwargs: object) -> dict[str, object]:
        return {"ok": True}

    def place_equity_order(self, **kwargs: object) -> dict[str, object]:
        return {"order_id": "stub"}

    def cancel_equity_order(self, **kwargs: object) -> dict[str, object]:
        return {"cancelled": True}


def _make_observation(orders: tuple[OrderObservation, ...]) -> PortfolioObservation:
    return PortfolioObservation(
        account_fingerprint=_FP,
        observed_account_fingerprint=_FP,
        observed_at=_NOW,
        provenance=ObservationProvenance.SYNTHETIC,
        coverage=ObservationCoverage(
            account_bound=True,
            portfolio_complete=True,
            positions_complete=True,
            quotes_complete=True,
            pagination_complete=True,
            order_scope=OrderCoverage.SYNTHETIC_COMPLETE,
        ),
        cash=Decimal("10000.00"),
        buying_power=Decimal("10000.00"),
        unleveraged_buying_power=Decimal("10000.00"),
        broker_reported_equity=Decimal("10000.00"),
        positions=(),
        orders=orders,
    )


def test_reconcile_recognizes_verified_peer_bot_orders_and_blocks_external(
    tmp_path: Path,
) -> None:
    binding = AccountBinding(_FP)
    store = SupervisedExecutionStore(tmp_path / "bot1_state", _FP)
    coordinator = SupervisedExecutionCoordinator(
        account_binding=binding,
        policy=SupervisedExecutionPolicy(
            max_order_notional_usd=Decimal("1000"),
            approved_symbols=frozenset({Symbol("SPY")}),
        ),
        store=store,
        transport=_StubTransport(),
    )
    registry = SharedOrderOwnershipRegistry(tmp_path / "shared_registry")
    registry.register_order(
        account_fingerprint=_FP,
        broker_order_id="rh-bot2-working-1",
        ref_id="ref-b2-1",
        bot_id=BotId.INTRADAY_BOT2,
        symbol="NVDA",
        side="BUY",
        recorded_at=_NOW,
    )
    peer_ids = registry.known_peer_bot_order_ids(
        account_fingerprint=_FP, own_bot_id=BotId.PORTFOLIO_MANAGER_BOT1
    )

    peer_order = OrderObservation(
        order_id="rh-bot2-working-1",
        symbol=Symbol("NVDA"),
        side="BUY",
        quantity=Decimal("1"),
        filled_quantity=Decimal("0.5"),
        created_at=_NOW,
        state="partially_filled",
        ownership=OrderOwnership.UNKNOWN,
    )
    obs_with_peer = _make_observation((peer_order,))

    # Without peer_bot_order_ids, backward-compatible behavior still blocks.
    blocked_default = coordinator.reconcile_broker_state(obs_with_peer, as_of=_NOW)
    assert blocked_default.clean is False
    assert "OUT_OF_BAND_OR_UNKNOWN_ORDERS" in blocked_default.blockers

    # With verified peer_bot_order_ids, peer order is cleanly recognized.
    clean_report = coordinator.reconcile_broker_state(
        obs_with_peer, as_of=_NOW, peer_bot_order_ids=peer_ids
    )
    assert clean_report.clean is True
    assert clean_report.peer_bot_order_ids == ("rh-bot2-working-1",)
    assert clean_report.out_of_band_order_ids == ()

    # Manual/EXTERNAL order MUST still fail closed even if its ID appeared in peer_ids.
    manual_order = OrderObservation(
        order_id="rh-bot2-working-1",
        symbol=Symbol("NVDA"),
        side="BUY",
        quantity=Decimal("1"),
        filled_quantity=Decimal("0"),
        created_at=_NOW,
        state="queued",
        ownership=OrderOwnership.EXTERNAL,
    )
    manual_report = coordinator.reconcile_broker_state(
        _make_observation((manual_order,)),
        as_of=_NOW,
        peer_bot_order_ids=peer_ids,
    )
    assert manual_report.clean is False
    assert "OUT_OF_BAND_OR_UNKNOWN_ORDERS" in manual_report.blockers


def test_peer_bot2_preferences_auto_sync_manual_and_fail_closed(
    tmp_path: Path,
) -> None:
    import json

    from trading_bot.portfolio_manager.gui_preferences import (
        PortfolioManagerPreferences,
        load_preferences,
        save_preferences,
    )

    bot2_root = tmp_path / "bot2-data"
    # Absent bot2_preferences.json -> cleanly reserves $0.00
    assert load_bot2_peer_sleeve_policy(bot2_root) is None
    absent = resolve_peer_bot_reserve(
        account_equity=Decimal("1000.00"),
        mode=PeerBotReserveMode.AUTO_BOT2,
        bot2_data_root=bot2_root,
    )
    assert absent.source == "bot2_preferences_absent"
    assert absent.reserved_cash_usd == Decimal("0.00")
    assert absent.bot1_investable_equity_usd == Decimal("1000.00")

    # Present bot2_preferences.json (20% with $150 hard cap) -> cap-bounded $150.00
    bot2_root.mkdir(parents=True, exist_ok=True)
    prefs_file = bot2_root / "bot2_preferences.json"
    prefs_file.write_text(
        json.dumps(
            {
                "schema": "bot2-path-a-preferences/v1",
                "allocation_pct": "20",
                "hard_cap_usd": "150.00",
            }
        ),
        encoding="utf-8",
    )
    synced = resolve_peer_bot_reserve(
        account_equity=Decimal("1000.00"),
        mode=PeerBotReserveMode.AUTO_BOT2,
        withdrawal_reserve_pct=Decimal("10"),
        bot2_data_root=bot2_root,
    )
    assert synced.source == "bot2_preferences"
    assert synced.reserved_cash_usd == Decimal("150.00")
    assert synced.bot1_sleeve_equity_usd == Decimal("850.00")
    assert synced.withdrawal_reserve_usd == Decimal("85.00")
    assert synced.bot1_investable_equity_usd == Decimal("765.00")

    # Corrupt bot2_preferences.json -> fails closed instead of spending Bot 2 cash
    prefs_file.write_text("{corrupt-json", encoding="utf-8")
    with pytest.raises(BotIsolationError, match="BOT2_PREFERENCES_CORRUPT"):
        resolve_peer_bot_reserve(
            account_equity=Decimal("1000.00"),
            mode=PeerBotReserveMode.AUTO_BOT2,
            bot2_data_root=bot2_root,
        )

    # Manual mode with % and cap
    manual = resolve_peer_bot_reserve(
        account_equity=Decimal("1000.00"),
        mode=PeerBotReserveMode.MANUAL,
        manual_reserve_pct=Decimal("30"),
        manual_reserve_cap_usd=Decimal("500.00"),
        bot2_data_root=bot2_root,
    )
    assert manual.source == "manual"
    assert manual.reserved_cash_usd == Decimal("300.00")
    assert manual.bot1_investable_equity_usd == Decimal("700.00")

    # Off mode ignores corrupt bot2_preferences.json
    off = resolve_peer_bot_reserve(
        account_equity=Decimal("1000.00"),
        mode=PeerBotReserveMode.OFF,
        bot2_data_root=bot2_root,
    )
    assert off.reserved_cash_usd == Decimal("0.00")
    assert off.bot1_investable_equity_usd == Decimal("1000.00")

    # Preferences round-trip + legacy backward compatibility
    pm_root = tmp_path / "pm-data"
    prefs = PortfolioManagerPreferences(
        peer_bot_reserve_mode="manual",
        peer_bot_reserve_pct=Decimal("25"),
        peer_bot_reserve_cap_usd=Decimal("500.00"),
    )
    save_preferences(prefs, pm_root)
    loaded = load_preferences(pm_root)
    assert loaded.peer_bot_reserve_mode == "manual"
    assert loaded.peer_bot_reserve_pct == Decimal("25")
    assert loaded.peer_bot_reserve_cap_usd == Decimal("500.00")


def test_build_bot1_sleeve_adjusted_snapshot_accounts_for_peer_positions() -> None:
    from trading_bot.portfolio_manager.live_shadow_capture import (
        q6_accepted_account_scope_attestation,
    )
    from trading_bot.portfolio_manager.models import PositionObservation
    from trading_bot.portfolio_manager.shadow_preview import adopt_shadow_observation

    att = q6_accepted_account_scope_attestation()
    binding = AccountBinding(att.account_fingerprint)
    # Total account = $1,000: Bot 1 holds $800 SPY, Bot 2 holds $150 NVDA + $50 cash.
    obs = PortfolioObservation(
        account_fingerprint=att.account_fingerprint,
        observed_account_fingerprint=att.account_fingerprint,
        observed_at=_NOW,
        provenance=ObservationProvenance.ROBINHOOD_READ_ONLY,
        cash=Decimal("50.00"),
        buying_power=Decimal("50.00"),
        unleveraged_buying_power=Decimal("50.00"),
        broker_reported_equity=Decimal("1000.00"),
        positions=(
            PositionObservation(
                symbol=Symbol("SPY"),
                quantity=Decimal("2"),
                available_to_sell=Decimal("2"),
                average_cost=Decimal("400.00"),
                current_price=Decimal("400.00"),
                price_observed_at=_NOW,
            ),
            PositionObservation(
                symbol=Symbol("NVDA"),
                quantity=Decimal("1"),
                available_to_sell=Decimal("1"),
                average_cost=Decimal("150.00"),
                current_price=Decimal("150.00"),
                price_observed_at=_NOW,
            ),
        ),
        orders=(),
        coverage=ObservationCoverage(
            account_bound=True,
            portfolio_complete=True,
            positions_complete=True,
            quotes_complete=True,
            pagination_complete=True,
            order_scope=OrderCoverage.ROBINHOOD_ACCOUNT_SCOPE_UNQUALIFIED,
        ),
    )
    unalloc = compute_unallocated_peer_cash(
        reserved_cash_usd=Decimal("200.00"),
        positions=obs.positions,
        bot1_managed_symbols=("SPY", "QQQ", "SHY", "IEF"),
    )
    assert unalloc == Decimal("50.00")

    snap = adopt_shadow_observation(
        obs,
        binding,
        attestation=att,
        as_of=_NOW,
        allow_live_positions=True,
    )
    adj_snap, returned_unalloc = build_bot1_sleeve_adjusted_snapshot(
        snap,
        peer_bot_reserved_cash_usd=Decimal("200.00"),
        bot1_managed_symbols=("SPY", "QQQ", "SHY", "IEF"),
    )
    assert returned_unalloc == Decimal("50.00")
    assert adj_snap.observation.broker_reported_equity == Decimal("800.00")
    assert adj_snap.observation.locally_computed_equity == Decimal("800.00")
    assert adj_snap.observation.cash == Decimal("0.00")
    assert adj_snap.observation.unleveraged_buying_power == Decimal("0.00")


def test_load_bot2_open_lot_quantities_and_shared_symbol_sleeve_isolation(
    tmp_path: Path,
) -> None:
    import sqlite3

    from trading_bot.portfolio_manager.bot_isolation import (
        load_bot2_open_lot_quantities,
    )
    from trading_bot.portfolio_manager.live_shadow_capture import (
        q6_accepted_account_scope_attestation,
    )
    from trading_bot.portfolio_manager.models import PositionObservation
    from trading_bot.portfolio_manager.shadow_preview import adopt_shadow_observation

    bot2_root = tmp_path / "bot2_data"
    bot2_root.mkdir()
    db_path = bot2_root / "intraday_bot.sqlite3"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE path_a_positions ("
            "symbol TEXT, shares REAL, status TEXT, shadow_only INTEGER)"
        )
        conn.executemany(
            "INSERT INTO path_a_positions VALUES (?, ?, ?, ?)",
            [
                ("SMH", 0.70, "OPEN", 0),  # Live Bot 2 lot overlapping Bot 1 universe
                ("GLD", 1.00, "OPEN", 0),  # Live Bot 2 lot outside Bot 1 universe
                ("SMH", 0.50, "OPEN", 1),  # Shadow-only -> must be ignored
                ("TLT", 2.00, "CLOSED", 0),  # Closed -> must be ignored
            ],
        )

    loaded = load_bot2_open_lot_quantities(bot2_root)
    assert loaded == {"SMH": Decimal("0.7"), "GLD": Decimal("1.0")}

    att = q6_accepted_account_scope_attestation()
    binding = AccountBinding(att.account_fingerprint)
    # Account = $1,000 (50% Bot 2 = $500):
    # Broker holds GLD ($200 Bot 2), SMH ($300 = 0.7 sh Bot 2 + 0.3 sh Bot 1), cash $500.
    # Bot 2 has $200 GLD + $210 SMH = $410 invested -> $90 unallocated peer cash.
    # Bot 1 sleeve = $500 ($90 SMH + $410 cash).
    obs = PortfolioObservation(
        account_fingerprint=att.account_fingerprint,
        observed_account_fingerprint=att.account_fingerprint,
        observed_at=_NOW,
        provenance=ObservationProvenance.ROBINHOOD_READ_ONLY,
        cash=Decimal("500.00"),
        buying_power=Decimal("500.00"),
        unleveraged_buying_power=Decimal("500.00"),
        broker_reported_equity=Decimal("1000.00"),
        positions=(
            PositionObservation(
                symbol=Symbol("SMH"),
                quantity=Decimal("1.0"),
                available_to_sell=Decimal("1.0"),
                average_cost=Decimal("300.00"),
                current_price=Decimal("300.00"),
                price_observed_at=_NOW,
            ),
            PositionObservation(
                symbol=Symbol("GLD"),
                quantity=Decimal("1.0"),
                available_to_sell=Decimal("1.0"),
                average_cost=Decimal("200.00"),
                current_price=Decimal("200.00"),
                price_observed_at=_NOW,
            ),
        ),
        orders=(),
        coverage=ObservationCoverage(
            account_bound=True,
            portfolio_complete=True,
            positions_complete=True,
            quotes_complete=True,
            pagination_complete=True,
            order_scope=OrderCoverage.ROBINHOOD_ACCOUNT_SCOPE_UNQUALIFIED,
        ),
    )
    snap = adopt_shadow_observation(
        obs,
        binding,
        attestation=att,
        as_of=_NOW,
        allow_live_positions=True,
    )
    adj_snap, unalloc = build_bot1_sleeve_adjusted_snapshot(
        snap,
        peer_bot_reserved_cash_usd=Decimal("500.00"),
        bot1_managed_symbols=("SPY", "SHY", "XLK", "XLE", "SMH"),
        peer_bot_open_quantities=loaded,
    )
    assert unalloc == Decimal("90.00")
    assert adj_snap.observation.cash == Decimal("410.00")
    assert len(adj_snap.observation.positions) == 1
    assert adj_snap.observation.positions[0].symbol.value == "SMH"
    assert adj_snap.observation.positions[0].quantity == Decimal("0.3")
    assert adj_snap.observation.positions[0].available_to_sell == Decimal("0.3")
