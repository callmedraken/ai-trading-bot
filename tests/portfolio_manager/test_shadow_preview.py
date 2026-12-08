from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from pathlib import Path
from uuid import UUID, uuid5

import pytest

from trading_bot.domain import Symbol
from trading_bot.portfolio_manager.adapters import (
    PortfolioStateAdapterError,
    to_portfolio_state,
)
from trading_bot.portfolio_manager.brokerage import (
    AdoptionStatus,
    BrokerageProposal,
    ManualApproval,
    ProposalStatus,
    ProposalTrade,
    adopt_observation,
)
from trading_bot.portfolio_manager.decision import (
    Action,
    DecisionBatch,
    InvestmentHorizon,
    MarketQuote,
    Recommendation,
)
from trading_bot.portfolio_manager.execution_simulation import (
    SimulatedExecutionRequest,
    SimulationMode,
    SimulationStopGate,
    simulate_leg,
)
from trading_bot.portfolio_manager.models import (
    AccountBinding,
    ObservationCondition,
    ObservationProvenance,
    OrderCoverage,
    OrderOwnership,
)
from trading_bot.portfolio_manager.planning import PreviewSide
from trading_bot.portfolio_manager.risk import (
    RiskCode,
    RiskDisposition,
    RiskPolicy,
    evaluate_recommendations,
)
from trading_bot.portfolio_manager.shadow_preview import (
    SHADOW_ATTESTED_CAVEATS,
    ShadowObservationAttestation,
    ShadowObservationSource,
    ShadowPreviewError,
    adopt_shadow_observation,
    build_shadow_observation_from_account_scope_payloads,
    evaluate_shadow_recommendations,
    load_shadow_observation_from_json,
    q6_accepted_account_scope_attestation,
)
from trading_bot.portfolio_manager.state_maintenance import (
    OPERATIONAL_SHADOW_STATE_ROOT,
)
from trading_bot.portfolio_manager.store import PortfolioManagerStore

from .conftest import NOW, make_observation, make_position, make_research

RAW_ACCOUNT = "SYNTHETIC-SHADOW-ACCOUNT-0001"
OTHER_RAW_ACCOUNT = "SYNTHETIC-SHADOW-ACCOUNT-0002"
ACCOUNT_FINGERPRINT = hashlib.sha256(RAW_ACCOUNT.encode("utf-8")).hexdigest()
OTHER_FINGERPRINT = hashlib.sha256(OTHER_RAW_ACCOUNT.encode("utf-8")).hexdigest()
_TEST_NS = UUID("8b7d4c19-9431-58b7-b84c-11de5f90a214")


def _test_uuid(label: str) -> str:
    return str(uuid5(_TEST_NS, label))


def _attestation(
    *,
    account_fingerprint: str = ACCOUNT_FINGERPRINT,
    schema_baseline_attempt_id: str = "41396c3bfff9422ab9a31de38172396e",
    account_scope_attempt_id: str = "14caf747bc4c4c94a6c6122b3bf19fc6",
    account_scope_evidence_sha256: str = (
        "ffc42e6cebf9b6063e59f4d2bc805f90b2fc6e7e6be829de2e9dfbf98971bb1d"
    ),
    account_scope_receipt_sha256: str = (
        "57900e82953253e9f871aa4d76f437892947a1dbc0e5e20a0ba40aa595f5aaa5"
    ),
) -> ShadowObservationAttestation:
    return ShadowObservationAttestation(
        account_fingerprint=account_fingerprint,
        schema_baseline_attempt_id=schema_baseline_attempt_id,
        account_scope_attempt_id=account_scope_attempt_id,
        account_scope_evidence_sha256=account_scope_evidence_sha256,
        account_scope_receipt_sha256=account_scope_receipt_sha256,
    )


def _accounts_payload() -> dict[str, object]:
    return {
        "data": {
            "accounts": [
                {"account_number": RAW_ACCOUNT, "agentic_allowed": True},
                {"account_number": OTHER_RAW_ACCOUNT, "agentic_allowed": True},
            ]
        }
    }


def _portfolio_payload(
    *,
    total_value: str | None = "10000.00",
    cash: str | None = "10000.00",
    equity_value: str | None = "0.00",
    buying_power: str | None = "10000.00",
    unleveraged_buying_power: str | None = "10000.00",
    account_number: str | None = None,
) -> dict[str, object]:
    data: dict[str, object] = {
        "total_value": total_value,
        "cash": cash,
        "equity_value": equity_value,
        "currency": "USD",
        "buying_power": {
            "buying_power": buying_power,
            "unleveraged_buying_power": unleveraged_buying_power,
            "display_currency": "USD",
        },
    }
    if account_number is not None:
        data["account_number"] = account_number
    return {"data": data}


def _position_row(
    symbol: str,
    *,
    quantity: str = "10",
    available: str = "10",
    average_buy_price: str = "95.00",
    asset_type: str = "equity",
    position_type: str = "long",
    account_number: str | None = None,
) -> dict[str, object]:
    row: dict[str, object] = {
        "symbol": symbol,
        "quantity": quantity,
        "shares_available_for_sells": available,
        "average_buy_price": average_buy_price,
        "type": position_type,
        "asset_type": asset_type,
    }
    if account_number is not None:
        row["account_number"] = account_number
    return row


def _quote_payload(
    symbols_and_prices: tuple[tuple[str, str], ...],
    *,
    stamp: datetime = NOW,
    account_number: str | None = None,
) -> dict[str, object]:
    rendered = stamp.isoformat()
    results = [
        {
            "quote": {
                "symbol": symbol,
                "state": "active",
                "has_traded": True,
                "adjusted_previous_close": price,
                "previous_close": price,
                "ask_price": price,
                "bid_price": price,
                "last_trade_price": price,
                "last_non_reg_trade_price": None,
                "venue_ask_time": rendered,
                "venue_bid_time": rendered,
                "venue_last_trade_time": rendered,
                "venue_last_non_reg_trade_time": None,
            }
        }
        for symbol, price in symbols_and_prices
    ]
    data: dict[str, object] = {"results": results}
    if account_number is not None:
        data["account_number"] = account_number
    return {"data": data}


def _order_row(
    label: str,
    *,
    symbol: str = "GLD",
    side: str = "buy",
    state: str = "queued",
    placed_agent: str = "manual",
    quantity: str = "5",
    cumulative_quantity: str = "0",
    agent_initiated: bool | None = None,
    account_number: str | None = None,
) -> dict[str, object]:
    row: dict[str, object] = {
        "agent_initiated": agent_initiated,
        "average_price": None,
        "created_at": (NOW - timedelta(minutes=2)).isoformat(),
        "cumulative_quantity": cumulative_quantity,
        "dollar_based_amount": None,
        "executions": [],
        "fees": "0.00",
        "id": _test_uuid(label),
        "instrument_id": f"instrument-{label}",
        "last_transaction_at": None,
        "market_hours": "regular_hours",
        "placed_agent": placed_agent,
        "price": None,
        "quantity": quantity,
        "ref_id": None,
        "reject_reason": None,
        "side": side,
        "state": state,
        "stop_price": None,
        "symbol": symbol,
        "time_in_force": "gfd",
        "trigger": "immediate",
        "type": "market",
    }
    if account_number is not None:
        row["account_number"] = account_number
    return row


def _batch(
    observation,
    research,
    *specs: tuple[str, Action, Decimal | None],
    decision_at: datetime = NOW,
) -> DecisionBatch:
    recommendations = tuple(
        Recommendation(
            symbol=Symbol(symbol),
            action=action,
            portfolio_snapshot_id=observation.snapshot_id,
            account_fingerprint=observation.account_fingerprint,
            research_input_id=research.research_input_id,
            strategy_id="SHADOW_TEST_STRATEGY",
            strategy_version="v1",
            decision_at=decision_at,
            investment_horizon=InvestmentHorizon("SHADOW_90D", 90),
            target_quantity=target,
            rationale="Bounded shadow test recommendation.",
            evidence_available=True,
        )
        for symbol, action, target in specs
    )
    return DecisionBatch(
        portfolio_snapshot_id=observation.snapshot_id,
        account_fingerprint=observation.account_fingerprint,
        research_input_id=research.research_input_id,
        strategy_id="SHADOW_TEST_STRATEGY",
        strategy_version="v1",
        decision_at=decision_at,
        recommendations=recommendations,
        unavailable=(),
    )


def test_q6_accepted_attestation_fields_and_sanitized_to_dict():
    attestation = q6_accepted_account_scope_attestation()
    assert attestation.account_fingerprint == (
        "f377529245bd1682f382d17b22ac8d55362f7138a4f7fc307593c16847e551cf"
    )
    assert attestation.schema_baseline_attempt_id == "41396c3bfff9422ab9a31de38172396e"
    assert attestation.account_scope_attempt_id == "14caf747bc4c4c94a6c6122b3bf19fc6"
    assert attestation.account_scope_evidence_sha256 == (
        "ffc42e6cebf9b6063e59f4d2bc805f90b2fc6e7e6be829de2e9dfbf98971bb1d"
    )
    assert attestation.account_scope_receipt_sha256 == (
        "57900e82953253e9f871aa4d76f437892947a1dbc0e5e20a0ba40aa595f5aaa5"
    )
    assert attestation.allow_unqualified_order_scope is True
    assert attestation.allow_absent_account_echo is True
    assert attestation.shadow_only is True
    assert attestation.dispatch_authorized is False

    rendered = attestation.to_dict()
    assert json.loads(json.dumps(rendered)) == rendered
    assert rendered["shadow_only"] is True
    assert rendered["dispatch_authorized"] is False


@pytest.mark.parametrize(
    "overrides",
    [
        {"account_fingerprint": "F" * 64},
        {"account_fingerprint": "a" * 63},
        {"schema_baseline_attempt_id": "a" * 31},
        {"schema_baseline_attempt_id": "A" * 32},
        {"account_scope_attempt_id": "g" * 32},
        {"account_scope_evidence_sha256": "a" * 65},
        {"account_scope_receipt_sha256": "z" * 64},
        {"allow_unqualified_order_scope": False},
        {"allow_absent_account_echo": False},
        {"shadow_only": False},
        {"dispatch_authorized": True},
        {"shadow_only": 1},
        {"dispatch_authorized": 0},
    ],
)
def test_attestation_rejects_invalid_hex_and_unsafe_flags(overrides: dict[str, object]):
    base = q6_accepted_account_scope_attestation().to_dict()
    base.update(overrides)
    with pytest.raises(ShadowPreviewError):
        ShadowObservationAttestation(**base)  # type: ignore[arg-type]


@pytest.mark.parametrize("equity_value", ["0.00", None])
def test_q6_cash_only_payloads_end_to_end_shadow_preview(equity_value: str | None):
    attestation = _attestation()
    observation = build_shadow_observation_from_account_scope_payloads(
        account_payload=_accounts_payload(),
        portfolio_payload=_portfolio_payload(
            total_value="10000.00",
            cash="10000.00",
            equity_value=equity_value,
            buying_power="10000.00",
            unleveraged_buying_power="10000.00",
        ),
        position_pages=[{"data": {"positions": []}}],
        order_pages=[{"data": {"orders": []}}],
        quote_payloads=(),
        selected_account_fingerprint=ACCOUNT_FINGERPRINT,
        observed_at=NOW,
        attestation=attestation,
    )
    assert RAW_ACCOUNT not in repr(observation)
    assert observation.provenance is ObservationProvenance.ROBINHOOD_READ_ONLY
    assert (
        observation.coverage.order_scope
        is OrderCoverage.ROBINHOOD_ACCOUNT_SCOPE_UNQUALIFIED
    )
    assert observation.coverage.account_bound is True
    assert observation.coverage.portfolio_complete is True
    assert observation.coverage.positions_complete is True
    assert observation.coverage.quotes_complete is True
    assert observation.coverage.pagination_complete is True
    assert observation.conditions == (ObservationCondition.ORDER_SCOPE_INCOMPLETE,)
    assert observation.preview_eligible is False

    binding = AccountBinding(ACCOUNT_FINGERPRINT)
    snapshot = adopt_shadow_observation(
        observation,
        binding,
        attestation=attestation,
        as_of=NOW + timedelta(seconds=30),
    )
    assert snapshot.shadow_only is True
    assert snapshot.dispatch_authorized is False
    assert snapshot.attested_scope_caveats == SHADOW_ATTESTED_CAVEATS
    assert RAW_ACCOUNT not in repr(snapshot)

    research = make_research(observation, opportunity_quotes=(("GLD", "100"),))
    batch = _batch(observation, research, ("GLD", Action.BUY, Decimal("10")))
    preview = evaluate_shadow_recommendations(
        snapshot,
        research,
        batch,
        RiskPolicy(),
        decision_at=NOW,
    )
    assert preview.shadow_only is True
    assert preview.preview_only is True
    assert preview.dispatch_authorized is False
    assert preview.attested_scope_caveats == SHADOW_ATTESTED_CAVEATS
    assert preview.evaluations[0].disposition is RiskDisposition.PREVIEW_APPROVED
    assert preview.evaluations[0].order_side == "BUY"
    assert preview.evaluations[0].order_quantity == Decimal("10")
    assert preview.order_plan.preview_only is True
    assert preview.order_plan.dispatch_authorized is False
    assert len(preview.order_plan.legs) == 1
    assert preview.order_plan.legs[0].side is PreviewSide.BUY
    assert preview.order_plan.portfolio_snapshot_id == observation.snapshot_id
    assert preview.shadow_snapshot.observation.provenance is (
        ObservationProvenance.ROBINHOOD_READ_ONLY
    )


def test_positive_positions_with_fresh_quotes_and_rebalance_dependency():
    attestation = _attestation()
    observation = build_shadow_observation_from_account_scope_payloads(
        account_payload=_accounts_payload(),
        portfolio_payload=_portfolio_payload(
            total_value="12000.00",
            cash="9000.00",
            equity_value="3000.00",
            buying_power="9000.00",
            unleveraged_buying_power="9000.00",
        ),
        position_pages=[
            {
                "data": {
                    "positions": [
                        _position_row("SPY", quantity="10", available="10"),
                        _position_row("QQQ", quantity="10", available="10"),
                    ]
                }
            }
        ],
        order_pages=[{"data": {"orders": []}}],
        quote_payloads=[_quote_payload((("SPY", "100.00"), ("QQQ", "200.00")))],
        selected_account_fingerprint=ACCOUNT_FINGERPRINT,
        observed_at=NOW,
        attestation=attestation,
    )
    assert observation.locally_computed_equity == Decimal("12000.00")
    assert observation.conditions == (ObservationCondition.ORDER_SCOPE_INCOMPLETE,)

    snapshot = adopt_shadow_observation(
        observation,
        AccountBinding(ACCOUNT_FINGERPRINT),
        attestation=attestation,
        as_of=NOW,
    )
    research = make_research(observation, opportunity_quotes=(("GLD", "100"),))
    batch = _batch(
        observation,
        research,
        ("SPY", Action.SELL, Decimal("0")),
        ("GLD", Action.BUY, Decimal("10")),
        ("QQQ", Action.REBALANCE, Decimal("10")),
    )
    preview = evaluate_shadow_recommendations(
        snapshot,
        research,
        batch,
        RiskPolicy(),
        decision_at=NOW,
    )
    assert [item.disposition for item in preview.evaluations] == [
        RiskDisposition.PREVIEW_APPROVED,
        RiskDisposition.PREVIEW_APPROVED,
        RiskDisposition.NO_ORDER,
    ]
    assert [leg.side for leg in preview.order_plan.legs] == [
        PreviewSide.SELL,
        PreviewSide.BUY,
    ]
    assert preview.order_plan.sell_before_buy_dependency is True
    assert preview.order_plan.legs[1].depends_on == (preview.order_plan.legs[0].leg_id,)
    assert preview.order_plan.sell_proceeds_assumed_available == Decimal("0")

    # Blocked sell under REBALANCE must block dependent buys.
    blocked_obs = build_shadow_observation_from_account_scope_payloads(
        account_payload=_accounts_payload(),
        portfolio_payload=_portfolio_payload(
            total_value="12000.00",
            cash="9000.00",
            equity_value="3000.00",
            buying_power="9000.00",
            unleveraged_buying_power="9000.00",
        ),
        position_pages=[
            {
                "data": {
                    "positions": [
                        _position_row("SPY", quantity="10", available="0"),
                        _position_row("QQQ", quantity="10", available="10"),
                    ]
                }
            }
        ],
        order_pages=[{"data": {"orders": []}}],
        quote_payloads=[_quote_payload((("SPY", "100.00"), ("QQQ", "200.00")))],
        selected_account_fingerprint=ACCOUNT_FINGERPRINT,
        observed_at=NOW,
        attestation=attestation,
    )
    blocked_snap = adopt_shadow_observation(
        blocked_obs,
        AccountBinding(ACCOUNT_FINGERPRINT),
        attestation=attestation,
        as_of=NOW,
    )
    blocked_research = make_research(blocked_obs, opportunity_quotes=(("GLD", "100"),))
    blocked_batch = _batch(
        blocked_obs,
        blocked_research,
        ("SPY", Action.SELL, Decimal("0")),
        ("GLD", Action.BUY, Decimal("5")),
        ("QQQ", Action.REBALANCE, Decimal("10")),
    )
    blocked_preview = evaluate_shadow_recommendations(
        blocked_snap,
        blocked_research,
        blocked_batch,
        RiskPolicy(),
        decision_at=NOW,
    )
    assert RiskCode.AVAILABLE_TO_SELL in blocked_preview.evaluations[0].codes
    assert RiskCode.REBALANCE_DEPENDENCY_BLOCKED in blocked_preview.evaluations[1].codes
    assert blocked_preview.order_plan.legs == ()


@pytest.mark.parametrize(
    "mismatch_location",
    [
        "portfolio_root",
        "position_root",
        "position_row",
        "order_root",
        "order_row",
        "quote_root",
    ],
)
def test_present_but_mismatched_account_echo_fails_closed(mismatch_location: str):
    attestation = _attestation()
    portfolio = _portfolio_payload(
        total_value="1000.00",
        cash="0.00",
        equity_value="1000.00",
        buying_power="0.00",
        unleveraged_buying_power="0.00",
        account_number=(
            OTHER_RAW_ACCOUNT if mismatch_location == "portfolio_root" else None
        ),
    )
    pos_row = _position_row(
        "SPY",
        account_number=OTHER_RAW_ACCOUNT
        if mismatch_location == "position_row"
        else None,
    )
    pos_page: dict[str, object] = {"data": {"positions": [pos_row]}}
    if mismatch_location == "position_root":
        pos_page["data"]["account_number"] = OTHER_RAW_ACCOUNT  # type: ignore[index]

    ord_row = _order_row(
        "ord-echo",
        account_number=OTHER_RAW_ACCOUNT if mismatch_location == "order_row" else None,
    )
    ord_page: dict[str, object] = {"data": {"orders": [ord_row]}}
    if mismatch_location == "order_root":
        ord_page["data"]["account_number"] = OTHER_RAW_ACCOUNT  # type: ignore[index]

    quote = _quote_payload(
        (("SPY", "100.00"),),
        account_number=OTHER_RAW_ACCOUNT if mismatch_location == "quote_root" else None,
    )

    with pytest.raises(ShadowPreviewError, match="ACCOUNT_ECHO_MISMATCH") as caught:
        build_shadow_observation_from_account_scope_payloads(
            account_payload=_accounts_payload(),
            portfolio_payload=portfolio,
            position_pages=[pos_page],
            order_pages=[ord_page],
            quote_payloads=[quote],
            selected_account_fingerprint=ACCOUNT_FINGERPRINT,
            observed_at=NOW,
            attestation=attestation,
        )
    assert RAW_ACCOUNT not in str(caught.value)
    assert OTHER_RAW_ACCOUNT not in str(caught.value)


def test_matching_account_echo_is_accepted():
    attestation = _attestation()
    observation = build_shadow_observation_from_account_scope_payloads(
        account_payload=_accounts_payload(),
        portfolio_payload=_portfolio_payload(account_number=RAW_ACCOUNT),
        position_pages=[{"data": {"positions": [], "account_number": RAW_ACCOUNT}}],
        order_pages=[{"data": {"orders": [], "account_number": RAW_ACCOUNT}}],
        quote_payloads=(),
        selected_account_fingerprint=ACCOUNT_FINGERPRINT,
        observed_at=NOW,
        attestation=attestation,
    )
    snapshot = adopt_shadow_observation(
        observation,
        AccountBinding(ACCOUNT_FINGERPRINT),
        attestation=attestation,
        as_of=NOW,
    )
    assert snapshot.shadow_only is True


def test_stale_observation_future_observation_and_stale_quote_fail_closed():
    attestation = _attestation()
    binding = AccountBinding(ACCOUNT_FINGERPRINT)
    observation = build_shadow_observation_from_account_scope_payloads(
        account_payload=_accounts_payload(),
        portfolio_payload=_portfolio_payload(),
        position_pages=[{"data": {"positions": []}}],
        order_pages=[{"data": {"orders": []}}],
        selected_account_fingerprint=ACCOUNT_FINGERPRINT,
        observed_at=NOW,
        attestation=attestation,
    )

    with pytest.raises(ShadowPreviewError, match="STALE_OBSERVATION"):
        adopt_shadow_observation(
            observation,
            binding,
            attestation=attestation,
            as_of=NOW + timedelta(minutes=5, seconds=1),
        )

    with pytest.raises(ShadowPreviewError, match="OBSERVATION_FROM_FUTURE"):
        adopt_shadow_observation(
            observation,
            binding,
            attestation=attestation,
            as_of=NOW - timedelta(seconds=1),
        )

    with pytest.raises(ShadowPreviewError, match="AS_OF_INVALID"):
        adopt_shadow_observation(
            observation,
            binding,
            attestation=attestation,
            as_of=datetime(2026, 11, 26, 20, 0),  # naive datetime
        )

    snapshot = adopt_shadow_observation(
        observation,
        binding,
        attestation=attestation,
        as_of=NOW,
    )
    stale_decision_time = NOW + timedelta(minutes=6)
    research = make_research(
        observation,
        opportunity_quotes=(("GLD", "100"),),
        observed_at=stale_decision_time,
    )
    batch = _batch(
        observation,
        research,
        ("GLD", Action.BUY, Decimal("1")),
        decision_at=stale_decision_time,
    )
    with pytest.raises(ShadowPreviewError, match="STALE_OBSERVATION"):
        evaluate_shadow_recommendations(
            snapshot,
            research,
            batch,
            RiskPolicy(maximum_observation_age=timedelta(minutes=5)),
            decision_at=stale_decision_time,
        )

    stale_quote_obs = build_shadow_observation_from_account_scope_payloads(
        account_payload=_accounts_payload(),
        portfolio_payload=_portfolio_payload(
            total_value="1000.00",
            cash="0.00",
            equity_value="1000.00",
            buying_power="0.00",
            unleveraged_buying_power="0.00",
        ),
        position_pages=[{"data": {"positions": [_position_row("SPY")]}}],
        order_pages=[{"data": {"orders": []}}],
        quote_payloads=[
            _quote_payload((("SPY", "100.00"),), stamp=NOW - timedelta(minutes=6))
        ],
        selected_account_fingerprint=ACCOUNT_FINGERPRINT,
        observed_at=NOW,
        attestation=attestation,
    )
    assert ObservationCondition.STALE_PRICE in stale_quote_obs.conditions
    with pytest.raises(ShadowPreviewError, match="STALE_PRICE"):
        adopt_shadow_observation(
            stale_quote_obs,
            binding,
            attestation=attestation,
            as_of=NOW,
        )


def test_broker_equity_mismatch_negative_cash_and_missing_buying_power_fail_closed():
    attestation = _attestation()
    binding = AccountBinding(ACCOUNT_FINGERPRINT)

    cases = [
        # broker_equity != cash
        _portfolio_payload(
            total_value="10500.00",
            cash="10000.00",
            equity_value="0.00",
            buying_power="10000.00",
            unleveraged_buying_power="10000.00",
        ),
        # cash-only with non-zero broker_reported_position_value
        _portfolio_payload(
            total_value="10000.00",
            cash="10000.00",
            equity_value="50.00",
            buying_power="10000.00",
            unleveraged_buying_power="10000.00",
        ),
        # negative cash
        _portfolio_payload(
            total_value="-100.00",
            cash="-100.00",
            equity_value="0.00",
            buying_power="0.00",
            unleveraged_buying_power="0.00",
        ),
        # missing buying power
        _portfolio_payload(
            total_value="10000.00",
            cash="10000.00",
            equity_value="0.00",
            buying_power=None,
            unleveraged_buying_power="10000.00",
        ),
        # missing unleveraged buying power
        _portfolio_payload(
            total_value="10000.00",
            cash="10000.00",
            equity_value="0.00",
            buying_power="10000.00",
            unleveraged_buying_power=None,
        ),
    ]

    for payload in cases:
        obs = build_shadow_observation_from_account_scope_payloads(
            account_payload=_accounts_payload(),
            portfolio_payload=payload,
            position_pages=[{"data": {"positions": []}}],
            order_pages=[{"data": {"orders": []}}],
            selected_account_fingerprint=ACCOUNT_FINGERPRINT,
            observed_at=NOW,
            attestation=attestation,
        )
        with pytest.raises(ShadowPreviewError):
            adopt_shadow_observation(
                obs,
                binding,
                attestation=attestation,
                as_of=NOW,
            )

    # Incomplete pagination (trailing cursor on last page) must fail closed.
    incomplete_pagination_obs = build_shadow_observation_from_account_scope_payloads(
        account_payload=_accounts_payload(),
        portfolio_payload=_portfolio_payload(),
        position_pages=[{"data": {"positions": [], "next": "cursor-more"}}],
        order_pages=[{"data": {"orders": []}}],
        selected_account_fingerprint=ACCOUNT_FINGERPRINT,
        observed_at=NOW,
        attestation=attestation,
    )
    assert (
        ObservationCondition.PAGINATION_INCOMPLETE
        in incomplete_pagination_obs.conditions
    )
    with pytest.raises(ShadowPreviewError, match="PAGINATION_INCOMPLETE"):
        adopt_shadow_observation(
            incomplete_pagination_obs,
            binding,
            attestation=attestation,
            as_of=NOW,
        )


def test_pending_orders_conflict_and_unknown_owner_fails_closed():
    attestation = _attestation()
    binding = AccountBinding(ACCOUNT_FINGERPRINT)

    # Unfiltered manual open order on GLD triggers PENDING_ORDER_CONFLICT.
    observation = build_shadow_observation_from_account_scope_payloads(
        account_payload=_accounts_payload(),
        portfolio_payload=_portfolio_payload(),
        position_pages=[{"data": {"positions": []}}],
        order_pages=[
            {
                "data": {
                    "orders": [
                        _order_row(
                            "manual-open-gld",
                            symbol="GLD",
                            state="queued",
                            placed_agent="manual",
                        )
                    ]
                }
            }
        ],
        selected_account_fingerprint=ACCOUNT_FINGERPRINT,
        observed_at=NOW,
        attestation=attestation,
    )
    assert len(observation.orders) == 1
    assert observation.orders[0].ownership is OrderOwnership.EXTERNAL
    assert observation.orders[0].pending is True
    assert observation.conditions == (ObservationCondition.ORDER_SCOPE_INCOMPLETE,)

    snapshot = adopt_shadow_observation(
        observation,
        binding,
        attestation=attestation,
        as_of=NOW,
    )
    research = make_research(
        observation,
        opportunity_quotes=(("GLD", "100"), ("TLT", "100")),
    )
    batch = _batch(
        observation,
        research,
        ("GLD", Action.BUY, Decimal("5")),
        ("TLT", Action.BUY, Decimal("5")),
    )
    preview = evaluate_shadow_recommendations(
        snapshot,
        research,
        batch,
        RiskPolicy(),
        decision_at=NOW,
    )
    assert preview.evaluations[0].disposition is RiskDisposition.BLOCKED
    assert RiskCode.PENDING_ORDER_CONFLICT in preview.evaluations[0].codes
    assert preview.evaluations[1].disposition is RiskDisposition.PREVIEW_APPROVED
    assert len(preview.order_plan.legs) == 1
    assert preview.order_plan.legs[0].symbol == Symbol("TLT")

    # Agentic/unknown-owner order must fail closed at adoption (UNKNOWN_ORDER_OWNER).
    unknown_owner_obs = build_shadow_observation_from_account_scope_payloads(
        account_payload=_accounts_payload(),
        portfolio_payload=_portfolio_payload(),
        position_pages=[{"data": {"positions": []}}],
        order_pages=[
            {
                "data": {
                    "orders": [
                        _order_row(
                            "agentic-open-gld",
                            symbol="GLD",
                            state="queued",
                            placed_agent="agentic",
                        )
                    ]
                }
            }
        ],
        selected_account_fingerprint=ACCOUNT_FINGERPRINT,
        observed_at=NOW,
        attestation=attestation,
    )
    assert ObservationCondition.UNKNOWN_ORDER_OWNER in unknown_owner_obs.conditions
    with pytest.raises(ShadowPreviewError, match="UNKNOWN_ORDER_OWNER"):
        adopt_shadow_observation(
            unknown_owner_obs,
            binding,
            attestation=attestation,
            as_of=NOW,
        )

    # Uncertain nonterminal order state must fail closed (UNKNOWN_ORDER_STATE).
    uncertain_state_obs = build_shadow_observation_from_account_scope_payloads(
        account_payload=_accounts_payload(),
        portfolio_payload=_portfolio_payload(),
        position_pages=[{"data": {"positions": []}}],
        order_pages=[
            {
                "data": {
                    "orders": [
                        _order_row(
                            "manual-uncertain-gld",
                            symbol="GLD",
                            state="pending_new",
                            placed_agent="manual",
                        )
                    ]
                }
            }
        ],
        selected_account_fingerprint=ACCOUNT_FINGERPRINT,
        observed_at=NOW,
        attestation=attestation,
    )
    assert ObservationCondition.UNKNOWN_ORDER_STATE in uncertain_state_obs.conditions
    with pytest.raises(ShadowPreviewError, match="UNKNOWN_ORDER_STATE"):
        adopt_shadow_observation(
            uncertain_state_obs,
            binding,
            attestation=attestation,
            as_of=NOW,
        )


def test_real_risk_codes_are_preserved_in_shadow_preview():
    attestation = _attestation()
    binding = AccountBinding(ACCOUNT_FINGERPRINT)

    # 1. Cash reserve & unleveraged buying power & max notional & concentration
    cash_obs = make_observation(
        cash="10000",
        buying_power="10000",
        unleveraged_buying_power="4000",
        account_fingerprint=ACCOUNT_FINGERPRINT,
        order_scope=OrderCoverage.ROBINHOOD_ACCOUNT_SCOPE_UNQUALIFIED,
        provenance=ObservationProvenance.ROBINHOOD_READ_ONLY,
    )
    cash_snap = adopt_shadow_observation(
        cash_obs, binding, attestation=attestation, as_of=NOW
    )
    research = make_research(cash_obs, opportunity_quotes=(("GLD", "100"),))
    # Breaches unleveraged buying power, concentration, exposure, and max notional.
    policy = RiskPolicy(
        maximum_position_weight=Decimal("0.25"),
        maximum_total_exposure_weight=Decimal("0.50"),
        minimum_cash_reserve_weight=Decimal("0.10"),
        maximum_order_notional=Decimal("1000"),
    )
    batch = _batch(cash_obs, research, ("GLD", Action.BUY, Decimal("60")))
    preview = evaluate_shadow_recommendations(
        cash_snap, research, batch, policy, decision_at=NOW
    )
    codes = preview.evaluations[0].codes
    assert RiskCode.MAX_ORDER_NOTIONAL in codes
    assert RiskCode.INSUFFICIENT_UNLEVERAGED_BUYING_POWER in codes
    assert RiskCode.MAX_POSITION_WEIGHT in codes
    assert RiskCode.MAX_TOTAL_EXPOSURE_WEIGHT in codes

    # Pure cash reserve breach (projected_reserved <= available_cash, > buy_budget)
    reserve_policy = RiskPolicy(
        maximum_position_weight=Decimal("0.99"),
        maximum_total_exposure_weight=Decimal("0.99"),
        minimum_cash_reserve_weight=Decimal("0.20"),
    )
    reserve_obs = make_observation(
        cash="10000",
        buying_power="10000",
        unleveraged_buying_power="10000",
        account_fingerprint=ACCOUNT_FINGERPRINT,
        order_scope=OrderCoverage.ROBINHOOD_ACCOUNT_SCOPE_UNQUALIFIED,
        provenance=ObservationProvenance.ROBINHOOD_READ_ONLY,
    )
    reserve_snap = adopt_shadow_observation(
        reserve_obs, binding, attestation=attestation, as_of=NOW
    )
    reserve_research = make_research(reserve_obs, opportunity_quotes=(("GLD", "100"),))
    reserve_batch = _batch(
        reserve_obs, reserve_research, ("GLD", Action.BUY, Decimal("90"))
    )
    reserve_preview = evaluate_shadow_recommendations(
        reserve_snap, reserve_research, reserve_batch, reserve_policy, decision_at=NOW
    )
    assert RiskCode.INSUFFICIENT_CASH in reserve_preview.evaluations[0].codes
    assert RiskCode.CASH_RESERVE in reserve_preview.evaluations[0].codes

    # 2. Price source conflict, stale price, price unavailable, and sell cost floor
    pos = make_position(
        "SPY",
        "0.001",
        price="10",
        available="0.001",
        price_at=NOW - timedelta(minutes=2),
    )
    held_obs = make_observation(
        (pos,),
        cash="9999.99",
        account_fingerprint=ACCOUNT_FINGERPRINT,
        order_scope=OrderCoverage.ROBINHOOD_ACCOUNT_SCOPE_UNQUALIFIED,
        provenance=ObservationProvenance.ROBINHOOD_READ_ONLY,
    )
    held_snap = adopt_shadow_observation(
        held_obs, binding, attestation=attestation, as_of=NOW
    )
    conflict_research = make_research(
        held_obs,
        quote_overrides=(
            MarketQuote(Symbol("SPY"), Decimal("11"), NOW, "conflict-source"),
        ),
    )
    conflict_batch = _batch(
        held_obs,
        conflict_research,
        ("SPY", Action.SELL, Decimal("0")),
        ("QQQ", Action.BUY, Decimal("1")),
    )
    tight_quote_policy = RiskPolicy(maximum_quote_age=timedelta(minutes=1))
    conflict_preview = evaluate_shadow_recommendations(
        held_snap,
        conflict_research,
        conflict_batch,
        tight_quote_policy,
        decision_at=NOW,
    )
    assert RiskCode.PRICE_SOURCE_CONFLICT in conflict_preview.evaluations[0].codes
    assert RiskCode.STALE_PRICE in conflict_preview.evaluations[0].codes
    assert RiskCode.PRICE_UNAVAILABLE in conflict_preview.evaluations[1].codes

    # Sell cost floor with matching fresh quote
    clean_research = make_research(held_obs)
    floor_batch = _batch(held_obs, clean_research, ("SPY", Action.SELL, Decimal("0")))
    floor_preview = evaluate_shadow_recommendations(
        held_snap, clean_research, floor_batch, RiskPolicy(), decision_at=NOW
    )
    assert RiskCode.SELL_COST_FLOOR in floor_preview.evaluations[0].codes


def test_tampered_or_mismatched_attestation_and_snapshot_fail_closed():
    attestation = _attestation()
    wrong_attestation = _attestation(account_fingerprint=OTHER_FINGERPRINT)

    with pytest.raises(ShadowPreviewError, match="ATTESTATION_ACCOUNT_MISMATCH"):
        build_shadow_observation_from_account_scope_payloads(
            account_payload=_accounts_payload(),
            portfolio_payload=_portfolio_payload(),
            position_pages=[{"data": {"positions": []}}],
            order_pages=[{"data": {"orders": []}}],
            selected_account_fingerprint=ACCOUNT_FINGERPRINT,
            observed_at=NOW,
            attestation=wrong_attestation,
        )

    obs = make_observation(
        cash="10000",
        account_fingerprint=ACCOUNT_FINGERPRINT,
        order_scope=OrderCoverage.ROBINHOOD_ACCOUNT_SCOPE_UNQUALIFIED,
        provenance=ObservationProvenance.ROBINHOOD_READ_ONLY,
    )

    with pytest.raises(ShadowPreviewError, match="ACCOUNT_BINDING_MISMATCH"):
        adopt_shadow_observation(
            obs,
            AccountBinding(OTHER_FINGERPRINT),
            attestation=attestation,
            as_of=NOW,
        )

    with pytest.raises(ShadowPreviewError, match="OBSERVATION_ACCOUNT_MISMATCH"):
        adopt_shadow_observation(
            obs,
            AccountBinding(OTHER_FINGERPRINT),
            attestation=wrong_attestation,
            as_of=NOW,
        )

    synthetic_obs = make_observation(
        cash="10000",
        account_fingerprint=ACCOUNT_FINGERPRINT,
        order_scope=OrderCoverage.ROBINHOOD_ACCOUNT_SCOPE_UNQUALIFIED,
        provenance=ObservationProvenance.SYNTHETIC,
    )
    with pytest.raises(ShadowPreviewError, match="SHADOW_PROVENANCE_INVALID"):
        adopt_shadow_observation(
            synthetic_obs,
            AccountBinding(ACCOUNT_FINGERPRINT),
            attestation=attestation,
            as_of=NOW,
        )

    bounded_obs = make_observation(
        cash="10000",
        account_fingerprint=ACCOUNT_FINGERPRINT,
        order_scope=OrderCoverage.ROBINHOOD_AGENTIC_BOUNDED,
        provenance=ObservationProvenance.ROBINHOOD_READ_ONLY,
    )
    with pytest.raises(ShadowPreviewError, match="SHADOW_ORDER_SCOPE_INVALID"):
        adopt_shadow_observation(
            bounded_obs,
            AccountBinding(ACCOUNT_FINGERPRINT),
            attestation=attestation,
            as_of=NOW,
        )

    valid_snapshot = adopt_shadow_observation(
        obs,
        AccountBinding(ACCOUNT_FINGERPRINT),
        attestation=attestation,
        as_of=NOW,
    )
    with pytest.raises(ShadowPreviewError):
        replace(valid_snapshot, shadow_only=False)
    with pytest.raises(ShadowPreviewError):
        replace(valid_snapshot, dispatch_authorized=True)
    with pytest.raises(ShadowPreviewError):
        replace(valid_snapshot, snapshot_id=str(uuid5(_TEST_NS, "tampered")))
    with pytest.raises(ShadowPreviewError):
        replace(valid_snapshot, attested_scope_caveats=())

    research = make_research(obs, opportunity_quotes=(("GLD", "100"),))
    batch = _batch(obs, research, ("GLD", Action.BUY, Decimal("5")))
    valid_preview = evaluate_shadow_recommendations(
        valid_snapshot, research, batch, RiskPolicy(), decision_at=NOW
    )
    with pytest.raises(ShadowPreviewError):
        replace(valid_preview, shadow_only=False)
    with pytest.raises(ShadowPreviewError):
        replace(valid_preview, preview_only=False)
    with pytest.raises(ShadowPreviewError):
        replace(valid_preview, dispatch_authorized=True)
    with pytest.raises(ShadowPreviewError):
        replace(valid_preview, preview_id=str(uuid5(_TEST_NS, "tampered")))


def test_deterministic_uuid5_stability_and_decimal_context_independence():
    attestation = _attestation()
    binding = AccountBinding(ACCOUNT_FINGERPRINT)
    obs = build_shadow_observation_from_account_scope_payloads(
        account_payload=_accounts_payload(),
        portfolio_payload=_portfolio_payload(),
        position_pages=[{"data": {"positions": []}}],
        order_pages=[{"data": {"orders": []}}],
        selected_account_fingerprint=ACCOUNT_FINGERPRINT,
        observed_at=NOW,
        attestation=attestation,
    )
    snap_a = adopt_shadow_observation(obs, binding, attestation=attestation, as_of=NOW)
    snap_b = adopt_shadow_observation(
        obs,
        binding,
        attestation=attestation,
        as_of=NOW + timedelta(seconds=45),
    )
    assert snap_a.snapshot_id == snap_b.snapshot_id
    assert UUID(snap_a.snapshot_id).version == 5

    # Changing attestation receipt changes snapshot_id deterministically.
    other_attestation = _attestation(account_scope_receipt_sha256="b" * 64)
    snap_c = adopt_shadow_observation(
        obs, binding, attestation=other_attestation, as_of=NOW
    )
    assert snap_c.snapshot_id != snap_a.snapshot_id

    research = make_research(obs, opportunity_quotes=(("GLD", "100.12345"),))
    batch = _batch(obs, research, ("GLD", Action.BUY, Decimal("3.25")))
    preview_a = evaluate_shadow_recommendations(
        snap_a, research, batch, RiskPolicy(), decision_at=NOW
    )
    with localcontext() as ctx:
        ctx.prec = 4
        preview_b = evaluate_shadow_recommendations(
            snap_b, research, batch, RiskPolicy(), decision_at=NOW
        )
    assert preview_a.preview_id == preview_b.preview_id
    assert UUID(preview_a.preview_id).version == 5
    assert preview_a.order_plan.plan_id == preview_b.order_plan.plan_id


def test_pm1_pm2a_and_simulation_boundaries_still_reject_unqualified_observation(
    tmp_path,
):
    attestation = _attestation()
    binding = AccountBinding(ACCOUNT_FINGERPRINT)
    obs = build_shadow_observation_from_account_scope_payloads(
        account_payload=_accounts_payload(),
        portfolio_payload=_portfolio_payload(
            total_value="10000.00",
            cash="9000.00",
            equity_value="1000.00",
            buying_power="9000.00",
            unleveraged_buying_power="9000.00",
        ),
        position_pages=[{"data": {"positions": [_position_row("SPY")]}}],
        order_pages=[{"data": {"orders": []}}],
        quote_payloads=[_quote_payload((("SPY", "100.00"),))],
        selected_account_fingerprint=ACCOUNT_FINGERPRINT,
        observed_at=NOW,
        attestation=attestation,
    )

    # 1. Strict adapter rejects ROBINHOOD_ACCOUNT_SCOPE_UNQUALIFIED.
    with pytest.raises(
        PortfolioStateAdapterError, match="OBSERVATION_NOT_STRICTLY_VALUED"
    ):
        to_portfolio_state(obs)

    # 2. PM2A adopt_observation blocks ROBINHOOD_ACCOUNT_SCOPE_UNQUALIFIED.
    adoption = adopt_observation(obs, binding, as_of=NOW)
    assert adoption.status is AdoptionStatus.BLOCKED
    assert adoption.state is None
    assert adoption.usable is False
    assert adoption.usable_for_order_preview is False

    # 3. Unmodified PM1 evaluate_recommendations blocks it.
    research = make_research(obs, opportunity_quotes=(("GLD", "100"),))
    batch = _batch(obs, research, ("GLD", Action.BUY, Decimal("5")))
    pm1_eval = evaluate_recommendations(
        obs, research, batch, RiskPolicy(), decision_at=NOW
    )
    assert pm1_eval[0].disposition is RiskDisposition.BLOCKED
    assert RiskCode.ORDER_SCOPE_INCOMPLETE in pm1_eval[0].codes
    assert RiskCode.INCOMPLETE_OBSERVATION in pm1_eval[0].codes

    # 4. Shadow preview produces a disarmed OrderPlan, but SimulatedExecutionRequest
    #    cannot execute or simulate against this observation.
    snapshot = adopt_shadow_observation(
        obs, binding, attestation=attestation, as_of=NOW
    )
    preview = evaluate_shadow_recommendations(
        snapshot, research, batch, RiskPolicy(), decision_at=NOW
    )
    leg = preview.order_plan.legs[0]
    from trading_bot.portfolio_manager import brokerage as brokerage_module

    fake_proposal_id = uuid5(_TEST_NS, "forced-proposal")
    forced_proposal = BrokerageProposal(
        proposal_id=fake_proposal_id,
        intent_id=brokerage_module._id("intent", fake_proposal_id),
        account_fingerprint=ACCOUNT_FINGERPRINT,
        adoption_id=adoption.adoption_id,
        snapshot_id=obs.snapshot_id,
        target_id=None,
        decision_batch_id=batch.decision_batch_id,
        order_plan_id=preview.order_plan.plan_id,
        trades=(
            ProposalTrade(
                symbol=leg.symbol,
                side=leg.side,
                current_quantity=Decimal("0"),
                target_quantity=leg.quantity,
                quantity=leg.quantity,
                reference_price=leg.reference_price,
                source_id=leg.leg_id,
            ),
        ),
        status=ProposalStatus.READY,
    )
    forced_approval = ManualApproval(
        approval_id=uuid5(_TEST_NS, "forced-approval"),
        intent_id=forced_proposal.intent_id,
        proposal_id=forced_proposal.proposal_id,
        account_fingerprint=ACCOUNT_FINGERPRINT,
        snapshot_id=obs.snapshot_id,
        preview_digest=forced_proposal.preview_digest,
        approved_at=NOW,
    )
    request = SimulatedExecutionRequest(
        mode=SimulationMode.SIMULATION_DISARMED,
        account_binding=binding,
        observation=obs,
        research=research,
        decision_batch=batch,
        risk_policy=RiskPolicy(),
        plan=preview.order_plan,
        proposal=forced_proposal,
        approval=forced_approval,
        leg_id=leg.leg_id,
        as_of=NOW,
    )
    store = PortfolioManagerStore(tmp_path / "pm-state", ACCOUNT_FINGERPRINT)
    called = False

    def fake_response(_instruction):
        nonlocal called
        called = True
        raise AssertionError("fake_response must never be called")

    with pytest.raises(ValueError):
        simulate_leg(
            request,
            store,
            fake_response,
            stop_gate=SimulationStopGate(),
        )
    assert called is False


def _shadow_json_bundle(
    *,
    account_number: str = RAW_ACCOUNT,
    observed_at: datetime = NOW,
    schema: str = "arch152-pm-shadow-account-scope-observation/v1",
) -> dict[str, object]:
    return {
        "schema": schema,
        "account_payload": {
            "data": {
                "accounts": [
                    {"account_number": account_number, "agentic_allowed": True}
                ]
            }
        },
        "portfolio_payload": _portfolio_payload(
            total_value="10000.00",
            cash="10000.00",
            equity_value="0.00",
            buying_power="10000.00",
            unleveraged_buying_power="10000.00",
        ),
        "position_pages": [{"data": {"positions": []}}],
        "order_pages": [{"data": {"orders": []}}],
        "observed_at": observed_at.isoformat(),
    }


def test_operational_shadow_state_root_export():
    from trading_bot.portfolio_manager import state_maintenance

    assert "OPERATIONAL_SHADOW_STATE_ROOT" in state_maintenance.__all__
    assert OPERATIONAL_SHADOW_STATE_ROOT == Path(
        r"F:\AI\portfolio-manager-state\operational-shadow"
    )


def test_load_shadow_observation_from_json_happy_path_and_fail_closed(tmp_path):
    attestation = _attestation()
    binding = AccountBinding(ACCOUNT_FINGERPRINT)
    json_path = tmp_path / "shadow_observation.json"
    json_path.write_text(json.dumps(_shadow_json_bundle()), encoding="utf-8")

    loaded = load_shadow_observation_from_json(
        json_path,
        account_binding=binding,
        attestation=attestation,
    )
    assert loaded.provenance is ObservationProvenance.ROBINHOOD_READ_ONLY
    assert loaded.account_fingerprint == ACCOUNT_FINGERPRINT
    assert loaded.cash == Decimal("10000.00")
    assert loaded.conditions == (ObservationCondition.ORDER_SCOPE_INCOMPLETE,)
    assert RAW_ACCOUNT not in repr(loaded)

    # Unknown schema fails closed.
    bad_schema_path = tmp_path / "bad_schema.json"
    bad_schema_path.write_text(
        json.dumps(_shadow_json_bundle(schema="arch152-unknown/v0")),
        encoding="utf-8",
    )
    with pytest.raises(ShadowPreviewError, match="OBSERVATION_JSON_SCHEMA_INVALID"):
        load_shadow_observation_from_json(
            bad_schema_path,
            account_binding=binding,
            attestation=attestation,
        )

    # Duplicate JSON keys fail closed.
    dup_path = tmp_path / "duplicate_keys.json"
    dup_path.write_text(
        '{"schema": "arch152-pm-shadow-account-scope-observation/v1", '
        '"schema": "arch152-pm-shadow-account-scope-observation/v1"}',
        encoding="utf-8",
    )
    with pytest.raises(ShadowPreviewError, match="OBSERVATION_JSON_DUPLICATE_KEY"):
        load_shadow_observation_from_json(
            dup_path,
            account_binding=binding,
            attestation=attestation,
        )

    # NaN / Infinity constants fail closed.
    nan_path = tmp_path / "nan_constant.json"
    raw_with_nan = json.dumps(_shadow_json_bundle()).replace('"10000.00"', "NaN", 1)
    nan_path.write_text(raw_with_nan, encoding="utf-8")
    with pytest.raises(ShadowPreviewError, match="OBSERVATION_JSON_CONSTANT_INVALID"):
        load_shadow_observation_from_json(
            nan_path,
            account_binding=binding,
            attestation=attestation,
        )

    # Non-object JSON fails closed.
    array_path = tmp_path / "array.json"
    array_path.write_text("[]", encoding="utf-8")
    with pytest.raises(ShadowPreviewError, match="OBSERVATION_JSON_OBJECT_REQUIRED"):
        load_shadow_observation_from_json(
            array_path,
            account_binding=binding,
            attestation=attestation,
        )

    # Missing required field fails closed.
    missing_field = _shadow_json_bundle()
    del missing_field["observed_at"]
    missing_path = tmp_path / "missing_observed_at.json"
    missing_path.write_text(json.dumps(missing_field), encoding="utf-8")
    with pytest.raises(
        ShadowPreviewError, match="OBSERVATION_JSON_FIELD_MISSING:observed_at"
    ):
        load_shadow_observation_from_json(
            missing_path,
            account_binding=binding,
            attestation=attestation,
        )

    # Mismatched account binding vs attestation fails closed.
    with pytest.raises(ShadowPreviewError, match="ACCOUNT_BINDING_MISMATCH"):
        load_shadow_observation_from_json(
            json_path,
            account_binding=AccountBinding(OTHER_FINGERPRINT),
            attestation=attestation,
        )

    # Mismatched account in JSON payload fails closed without leaking raw account.
    other_acct_path = tmp_path / "other_account.json"
    other_acct_path.write_text(
        json.dumps(_shadow_json_bundle(account_number=OTHER_RAW_ACCOUNT)),
        encoding="utf-8",
    )
    with pytest.raises(ShadowPreviewError) as caught:
        load_shadow_observation_from_json(
            other_acct_path,
            account_binding=binding,
            attestation=attestation,
        )
    assert RAW_ACCOUNT not in str(caught.value)
    assert OTHER_RAW_ACCOUNT not in str(caught.value)


def test_shadow_observation_source_modes_and_fail_closed_guards(tmp_path):
    attestation = _attestation()
    binding = AccountBinding(ACCOUNT_FINGERPRINT)
    obs = build_shadow_observation_from_account_scope_payloads(
        account_payload=_accounts_payload(),
        portfolio_payload=_portfolio_payload(),
        position_pages=[{"data": {"positions": []}}],
        order_pages=[{"data": {"orders": []}}],
        selected_account_fingerprint=ACCOUNT_FINGERPRINT,
        observed_at=NOW,
        attestation=attestation,
    )
    snapshot = adopt_shadow_observation(
        obs, binding, attestation=attestation, as_of=NOW
    )

    # 1. Snapshot mode + read-only properties.
    snap_source = ShadowObservationSource(
        account_binding=binding,
        attestation=attestation,
        snapshot=snapshot,
    )
    assert snap_source.account_binding == binding
    assert snap_source.attestation == attestation
    assert snap_source.observe() == obs
    with pytest.raises(AttributeError):
        snap_source.account_binding = binding  # type: ignore[misc]
    with pytest.raises(AttributeError):
        snap_source.attestation = attestation  # type: ignore[misc]

    # 2. JSON path mode.
    json_path = tmp_path / "source_observation.json"
    json_path.write_text(json.dumps(_shadow_json_bundle()), encoding="utf-8")
    json_source = ShadowObservationSource(
        account_binding=binding,
        attestation=attestation,
        observation_json_path=json_path,
    )
    assert json_source.observe().account_fingerprint == ACCOUNT_FINGERPRINT

    # 3. Default Q6 attestation when attestation=None.
    q6 = q6_accepted_account_scope_attestation()
    q6_binding = AccountBinding(q6.account_fingerprint)
    q6_obs = make_observation(
        cash="10000",
        account_fingerprint=q6.account_fingerprint,
        order_scope=OrderCoverage.ROBINHOOD_ACCOUNT_SCOPE_UNQUALIFIED,
        provenance=ObservationProvenance.ROBINHOOD_READ_ONLY,
    )
    q6_snap = adopt_shadow_observation(q6_obs, q6_binding, attestation=q6, as_of=NOW)
    q6_source = ShadowObservationSource(account_binding=q6_binding, snapshot=q6_snap)
    assert q6_source.attestation == q6
    assert q6_source.observe() == q6_obs

    # 4. Provider callback mode: NOT invoked in __init__, validated in observe().
    call_count = 0

    def obs_callback():
        nonlocal call_count
        call_count += 1
        return obs

    cb_source = ShadowObservationSource(
        account_binding=binding,
        attestation=attestation,
        provider_callback=obs_callback,
        clock=lambda: NOW + timedelta(seconds=30),
    )
    assert call_count == 0
    observed = cb_source.observe()
    assert call_count == 1
    assert observed == obs

    # Provider callback returning ShadowPortfolioSnapshot also works and validates.
    snap_cb_source = ShadowObservationSource(
        account_binding=binding,
        attestation=attestation,
        provider_callback=lambda: snapshot,
    )
    assert snap_cb_source.observe() == obs

    # Stale callback observation fails closed against clock.
    stale_cb_source = ShadowObservationSource(
        account_binding=binding,
        attestation=attestation,
        provider_callback=lambda: obs,
        clock=lambda: NOW + timedelta(minutes=6),
        maximum_observation_age=timedelta(minutes=5),
    )
    with pytest.raises(ShadowPreviewError, match="STALE_OBSERVATION"):
        stale_cb_source.observe()

    # 5. Fail-closed: 0 or 2 sources rejected.
    with pytest.raises(ShadowPreviewError, match="SHADOW_OBSERVATION_SOURCE_INVALID"):
        ShadowObservationSource(account_binding=binding, attestation=attestation)
    with pytest.raises(ShadowPreviewError, match="SHADOW_OBSERVATION_SOURCE_INVALID"):
        ShadowObservationSource(
            account_binding=binding,
            attestation=attestation,
            snapshot=snapshot,
            observation_json_path=json_path,
        )

    # 6. Fail-closed: callback returning SYNTHETIC observation is rejected.
    synthetic_obs = make_observation(
        cash="10000",
        account_fingerprint=ACCOUNT_FINGERPRINT,
        order_scope=OrderCoverage.ROBINHOOD_ACCOUNT_SCOPE_UNQUALIFIED,
        provenance=ObservationProvenance.SYNTHETIC,
    )
    bad_prov_source = ShadowObservationSource(
        account_binding=binding,
        attestation=attestation,
        provider_callback=lambda: synthetic_obs,
        clock=lambda: NOW,
    )
    with pytest.raises(ShadowPreviewError, match="SHADOW_PROVENANCE_INVALID"):
        bad_prov_source.observe()

    # 7. Fail-closed: attestation mismatch with account_binding is rejected.
    with pytest.raises(ShadowPreviewError, match="ACCOUNT_BINDING_MISMATCH"):
        ShadowObservationSource(
            account_binding=AccountBinding(OTHER_FINGERPRINT),
            attestation=attestation,
            snapshot=snapshot,
        )


def test_known_bot_broker_order_ids_ownership_classification() -> None:
    bot_order_id = _test_uuid("known-bot-order-1")
    manual_order_id = _test_uuid("manual-order-1")
    unknown_order_id = _test_uuid("unknown-agent-order-1")

    order_page = {
        "data": {
            "orders": [
                _order_row(
                    "known-bot-order-1",
                    symbol="AAPL",
                    placed_agent="agentic",
                    agent_initiated=True,
                ),
                _order_row(
                    "manual-order-1",
                    symbol="MSFT",
                    placed_agent="manual",
                    agent_initiated=False,
                ),
                _order_row(
                    "unknown-agent-order-1",
                    symbol="NVDA",
                    placed_agent="agentic",
                    agent_initiated=True,
                ),
            ]
        }
    }

    # Without known_bot_broker_order_ids: manual -> EXTERNAL, others -> UNKNOWN.
    obs_default = build_shadow_observation_from_account_scope_payloads(
        account_payload=_accounts_payload(),
        portfolio_payload=_portfolio_payload(),
        position_pages=({"data": {"positions": []}},),
        order_pages=(order_page,),
        selected_account_fingerprint=ACCOUNT_FINGERPRINT,
        observed_at=NOW,
        attestation=_attestation(),
    )
    default_ownership = {item.order_id: item.ownership for item in obs_default.orders}
    assert default_ownership == {
        bot_order_id: OrderOwnership.UNKNOWN,
        manual_order_id: OrderOwnership.EXTERNAL,
        unknown_order_id: OrderOwnership.UNKNOWN,
    }

    # With known_bot_broker_order_ids including bot_order_id and manual_order_id:
    # - non-manual matching order -> BOT
    # - manual order -> still EXTERNAL (never BOT)
    # - unmatched non-manual order -> still UNKNOWN
    obs_verified = build_shadow_observation_from_account_scope_payloads(
        account_payload=_accounts_payload(),
        portfolio_payload=_portfolio_payload(),
        position_pages=({"data": {"positions": []}},),
        order_pages=(order_page,),
        selected_account_fingerprint=ACCOUNT_FINGERPRINT,
        observed_at=NOW,
        attestation=_attestation(),
        known_bot_broker_order_ids={bot_order_id, manual_order_id},
    )
    verified_ownership = {item.order_id: item.ownership for item in obs_verified.orders}
    assert verified_ownership == {
        bot_order_id: OrderOwnership.BOT,
        manual_order_id: OrderOwnership.EXTERNAL,
        unknown_order_id: OrderOwnership.UNKNOWN,
    }
