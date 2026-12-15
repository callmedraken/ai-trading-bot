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
    SharedOrderOwnershipRegistry,
    compute_peer_reserved_cash,
    default_bot1_core_sleeve,
    default_bot2_micro_pilot_sleeve,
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
