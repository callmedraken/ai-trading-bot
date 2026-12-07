from __future__ import annotations

import asyncio
import hashlib
from dataclasses import fields
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid5

import pytest

from trading_bot.portfolio_manager.account_scope_observation import (
    ACCOUNT_SCOPE_OBSERVATION_REASONS,
    AccountScopeObservationError,
    _order_page,
    _position_facts,
    account_scope_next_cursor,
    observe_account_scope,
    position_page_symbols,
    select_account,
)
from trading_bot.portfolio_manager.models import OrderOwnership, PositionType

NOW = datetime(2026, 12, 6, 23, 0, tzinfo=UTC)
ACCOUNT = "SYNTHETIC-ACCOUNT-0001"
OTHER_ACCOUNT = "SYNTHETIC-ACCOUNT-0002"
FINGERPRINT = hashlib.sha256(ACCOUNT.encode("utf-8")).hexdigest()
OTHER_FINGERPRINT = hashlib.sha256(OTHER_ACCOUNT.encode("utf-8")).hexdigest()
_TEST_ID_NAMESPACE = UUID("a501af02-7ded-54ba-a316-81a59cc84e2a")


def _test_uuid(value: str) -> str:
    return str(uuid5(_TEST_ID_NAMESPACE, value))


def _position(symbol: str, *, account_number: str | None = None) -> dict[str, object]:
    row: dict[str, object] = {
        "symbol": symbol,
        "quantity": "2",
        "shares_available_for_sells": "1.5",
        "average_buy_price": "100.25",
        "type": "long",
        "asset_type": "equity",
    }
    if account_number is not None:
        row["account_number"] = account_number
    return row


def _quote(symbol: str, stamp: datetime = NOW) -> dict[str, object]:
    rendered = stamp.isoformat()
    return {
        "quote": {
            "symbol": symbol,
            "state": "active",
            "has_traded": True,
            "adjusted_previous_close": "100.00",
            "previous_close": "100.00",
            "ask_price": "101.00",
            "bid_price": "99.00",
            "last_trade_price": "100.00",
            "last_non_reg_trade_price": None,
            "venue_ask_time": rendered,
            "venue_bid_time": rendered,
            "venue_last_trade_time": rendered,
            "venue_last_non_reg_trade_time": None,
        }
    }


def _execution(
    execution_id: str,
    quantity: str,
    *,
    timestamp: str = "2026-12-06T22:00:01+00:00",
    price: str = "100.00",
) -> dict[str, object]:
    return {
        "fees": "0.01",
        "id": _test_uuid(execution_id),
        "price": price,
        "quantity": quantity,
        "timestamp": timestamp,
    }


def _order(
    order_id: str,
    *,
    state: str = "queued",
    placed_agent: str = "manual",
    quantity: str | None = "5",
    cumulative_quantity: str = "0",
    executions: list[dict[str, object]] | None = None,
    dollar_amount: str | None = None,
    created_at: str = "2026-12-06T22:00:00+00:00",
    last_transaction_at: str | None = None,
    agent_initiated: object = None,
) -> dict[str, object]:
    return {
        "agent_initiated": agent_initiated,
        "average_price": None,
        "created_at": created_at,
        "cumulative_quantity": cumulative_quantity,
        "dollar_based_amount": (
            None
            if dollar_amount is None
            else {"amount": dollar_amount, "currency_code": "USD"}
        ),
        "executions": [] if executions is None else executions,
        "fees": "0.01",
        "id": _test_uuid(order_id),
        "instrument_id": f"instrument-{order_id}",
        "last_transaction_at": last_transaction_at,
        "market_hours": "regular_hours",
        "placed_agent": placed_agent,
        "price": None,
        "quantity": quantity,
        "ref_id": None,
        "reject_reason": None,
        "side": "buy",
        "state": state,
        "stop_price": None,
        "symbol": "SPY",
        "time_in_force": "gfd",
        "trigger": "immediate",
        "type": "market",
    }


def _page(
    key: str, rows: list[object], next_cursor: object = None
) -> dict[str, object]:
    return {"data": {key: rows, "next": next_cursor}}


class FakeTool:
    def __init__(
        self,
        *,
        accounts: list[dict[str, object]] | None = None,
        portfolio: dict[str, object] | None = None,
        position_pages: list[dict[str, object]] | None = None,
        order_pages: list[dict[str, object]] | None = None,
        unavailable_quotes: set[str] | None = None,
        quote_stamps: dict[str, datetime] | None = None,
        echo: bool = False,
    ) -> None:
        self.account_rows = accounts or [
            {"account_number": ACCOUNT, "agentic_allowed": True},
            {"account_number": OTHER_ACCOUNT, "agentic_allowed": True},
        ]
        self.portfolio = portfolio or {
            "data": {
                "total_value": "5000.00",
                "cash": "3000.00",
                "equity_value": "2000.00",
                "currency": "USD",
                "buying_power": {
                    "buying_power": "3000.00",
                    "unleveraged_buying_power": "3000.00",
                    "display_currency": "USD",
                },
            }
        }
        self.position_pages = position_pages or [
            _page("positions", [_position("SPY"), _position("QQQ")])
        ]
        self.order_pages = order_pages or [_page("orders", [])]
        self.unavailable_quotes = unavailable_quotes or set()
        self.quote_stamps = quote_stamps or {}
        self.echo = echo
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.position_index = 0
        self.order_index = 0

    async def __call__(
        self, name: str, arguments: dict[str, object]
    ) -> dict[str, object]:
        self.calls.append((name, dict(arguments)))
        if name == "get_accounts":
            return {"data": {"accounts": self.account_rows}}
        if name == "get_portfolio":
            result = {"data": dict(self.portfolio["data"])}
            if self.echo:
                result["data"]["account_number"] = ACCOUNT
            return result
        if name == "get_equity_positions":
            result = self.position_pages[self.position_index]
            self.position_index += 1
            if self.echo:
                root = dict(result["data"])
                root["account_number"] = ACCOUNT
                result = {"data": root}
            return result
        if name == "get_equity_orders":
            result = self.order_pages[self.order_index]
            self.order_index += 1
            if self.echo:
                root = dict(result["data"])
                root["account_number"] = ACCOUNT
                result = {"data": root}
            return result
        if name == "get_equity_quotes":
            results = [
                _quote(symbol, self.quote_stamps.get(symbol, NOW))
                for symbol in arguments["symbols"]
                if symbol not in self.unavailable_quotes
            ]
            return {"data": {"results": results}}
        raise AssertionError("unexpected tool dispatch")


def _observe(fake: FakeTool, *, batch_size: int = 20, clock=NOW):
    return asyncio.run(
        observe_account_scope(
            fake,
            selected_account_fingerprint=FINGERPRINT,
            quote_batch_size=batch_size,
            now_utc=lambda: clock,
        )
    )


def _reason(callable_):
    with pytest.raises(AccountScopeObservationError) as caught:
        callable_()
    assert caught.value.reason in ACCOUNT_SCOPE_OBSERVATION_REASONS
    assert str(caught.value) == caught.value.reason
    return caught.value.reason


def test_select_account_matches_explicit_fingerprint_with_multiple_eligible_accounts():
    payload = {
        "data": {
            "accounts": [
                {"account_number": ACCOUNT, "agentic_allowed": True},
                {"account_number": OTHER_ACCOUNT, "agentic_allowed": True},
                {"account_number": "SYNTHETIC-INELIGIBLE", "agentic_allowed": False},
            ]
        }
    }
    assert select_account(payload, FINGERPRINT) == (ACCOUNT, 3, 2)


@pytest.mark.parametrize(
    ("payload", "fingerprint", "expected"),
    [
        ({"data": {"accounts": []}}, FINGERPRINT, "ACCOUNT_COLLECTION_INVALID"),
        (
            {
                "data": {
                    "accounts": [{"account_number": ACCOUNT, "agentic_allowed": False}]
                }
            },
            FINGERPRINT,
            "ACCOUNT_NO_ELIGIBLE",
        ),
        (
            {
                "data": {
                    "accounts": [
                        {"account_number": ACCOUNT, "agentic_allowed": False},
                        {"account_number": OTHER_ACCOUNT, "agentic_allowed": True},
                    ]
                }
            },
            FINGERPRINT,
            "ACCOUNT_SELECTED_INELIGIBLE",
        ),
        (
            {
                "data": {
                    "accounts": [
                        {"account_number": OTHER_ACCOUNT, "agentic_allowed": True}
                    ]
                }
            },
            FINGERPRINT,
            "ACCOUNT_SELECTION_UNAVAILABLE",
        ),
        (
            {
                "data": {
                    "accounts": [
                        {"account_number": ACCOUNT, "agentic_allowed": True},
                        {"account_number": ACCOUNT, "agentic_allowed": True},
                    ]
                }
            },
            FINGERPRINT,
            "ACCOUNT_DUPLICATE",
        ),
        (
            {
                "data": {
                    "accounts": [{"account_number": ACCOUNT, "agentic_allowed": True}]
                }
            },
            "A" * 64,
            "FINGERPRINT_INVALID",
        ),
    ],
)
def test_select_account_rejects_missing_duplicate_ineligible_and_malformed(
    payload, fingerprint, expected
):
    assert _reason(lambda: select_account(payload, fingerprint)) == expected


def test_cursor_requires_exact_data_next_and_preserves_opaque_value():
    cursor = "https://cursor.example/path?opaque=1"
    assert account_scope_next_cursor({"data": {"next": cursor}}) == cursor
    assert account_scope_next_cursor({"data": {"next": ""}}) is None
    assert account_scope_next_cursor({"data": {"next": None}}) is None
    assert (
        _reason(lambda: account_scope_next_cursor({"data": {"nextCursor": None}}))
        == "CURSOR_FIELD_MISSING"
    )
    assert (
        _reason(lambda: account_scope_next_cursor({"data": {"next": 3}}))
        == "CURSOR_INVALID"
    )
    assert (
        _reason(lambda: account_scope_next_cursor({"data": {"next": "x" * 4097}}))
        == "CURSOR_INVALID"
    )
    assert account_scope_next_cursor({"data": {"next": "é" * 2048}}) == "é" * 2048
    assert (
        _reason(lambda: account_scope_next_cursor({"data": {"next": "é" * 2049}}))
        == "CURSOR_INVALID"
    )


def test_position_page_symbols_uses_strict_rows_and_explicit_cursor():
    payload = _page(
        "positions", [_position("SPY"), _position("QQQ", account_number=ACCOUNT)]
    )
    assert position_page_symbols(payload) == ("SPY", "QQQ")
    assert (
        _reason(lambda: position_page_symbols({"data": {"positions": []}}))
        == "CURSOR_FIELD_MISSING"
    )
    assert (
        _reason(lambda: position_page_symbols(_page("positions", [None])))
        == "POSITION_RECORD_INVALID"
    )
    unknown_classification = _position("ABC")
    unknown_classification["type"] = "future-position-kind"
    unknown_classification["asset_type"] = "unclassified-instrument"
    assert position_page_symbols(_page("positions", [unknown_classification])) == (
        "ABC",
    )
    known_facts = _position_facts(_position("SPY"))
    assert known_facts[4] is PositionType.LONG
    assert known_facts[5] is True
    unknown_facts = _position_facts(unknown_classification)
    assert unknown_facts[4] is PositionType.UNKNOWN
    assert unknown_facts[5] is False


def test_position_row_page_bound_is_checked_before_rows_are_parsed():
    payload = _page("positions", [None] * 1001)
    assert (
        _reason(lambda: position_page_symbols(payload)) == "POSITION_ROW_LIMIT_EXCEEDED"
    )


def test_complete_observation_is_sequential_scoped_paginated_and_nonadoptable():
    fake = FakeTool(
        position_pages=[
            _page("positions", [_position("SPY")], "position-cursor"),
            _page("positions", [_position("QQQ")]),
        ],
        order_pages=[
            _page(
                "orders", [_order("older-open", placed_agent="manual")], "order-cursor"
            ),
            _page("orders", [_order("agentic-open", placed_agent="agentic")]),
        ],
        echo=False,
    )

    result = _observe(fake, batch_size=1)

    assert [name for name, _ in fake.calls] == [
        "get_accounts",
        "get_portfolio",
        "get_equity_positions",
        "get_equity_positions",
        "get_equity_orders",
        "get_equity_orders",
        "get_equity_quotes",
        "get_equity_quotes",
    ]
    assert fake.calls[1] == ("get_portfolio", {"account_number": ACCOUNT})
    assert fake.calls[2] == ("get_equity_positions", {"account_number": ACCOUNT})
    assert fake.calls[3] == (
        "get_equity_positions",
        {"account_number": ACCOUNT, "cursor": "position-cursor"},
    )
    assert fake.calls[4] == ("get_equity_orders", {"account_number": ACCOUNT})
    assert fake.calls[5] == (
        "get_equity_orders",
        {"account_number": ACCOUNT, "cursor": "order-cursor"},
    )
    assert fake.calls[6:] == [
        ("get_equity_quotes", {"symbols": ["SPY"]}),
        ("get_equity_quotes", {"symbols": ["QQQ"]}),
    ]
    assert result.account_count == 2
    assert result.eligible_account_count == 2
    assert result.position_pages == 2
    assert result.position_count == 2
    assert result.order_pages == 2
    assert result.order_count == 2
    assert result.quote_call_count == 2
    assert result.portfolio_values_available is True
    assert result.quotes_fresh is True
    assert result.portfolio_echo_observed is False
    assert result.position_echo_observed is False
    assert result.order_echo_observed is False
    assert {item.name for item in fields(result)} == {
        "account_count",
        "eligible_account_count",
        "position_pages",
        "position_count",
        "order_pages",
        "order_count",
        "quote_call_count",
        "portfolio_values_available",
        "quotes_fresh",
        "portfolio_echo_observed",
        "position_echo_observed",
        "order_echo_observed",
    }
    assert not hasattr(result, "account_number")
    assert not hasattr(result, "positions")
    assert not hasattr(result, "orders")


def test_echoes_are_reported_separately_and_contradiction_fails_closed():
    fake = FakeTool(echo=True)
    result = _observe(fake)
    assert result.portfolio_echo_observed is True
    assert result.position_echo_observed is True
    assert result.order_echo_observed is True

    mismatch = FakeTool(
        position_pages=[
            _page(
                "positions", [_position("SPY", account_number="OTHER-SECRET-ACCOUNT")]
            )
        ]
    )
    reason = _reason(lambda: _observe(mismatch))
    assert reason == "ACCOUNT_ECHO_MISMATCH"
    assert "OTHER-SECRET-ACCOUNT" not in str(reason)
    assert not any(
        name in {"get_equity_orders", "get_equity_quotes"} for name, _ in mismatch.calls
    )


@pytest.mark.parametrize(
    ("position_page", "order_page", "expected"),
    [
        ({"data": {"next": None}}, _page("orders", []), "POSITION_COLLECTION_INVALID"),
        (
            {"data": {"positions": None, "next": None}},
            _page("orders", []),
            "POSITION_COLLECTION_INVALID",
        ),
        (_page("positions", []), {"data": {"next": None}}, "ORDER_COLLECTION_INVALID"),
        (
            _page("positions", []),
            {"data": {"orders": None, "next": None}},
            "ORDER_COLLECTION_INVALID",
        ),
        (
            _page("positions", [], "p1"),
            _page("orders", []),
            "POSITION_PAGE_LIMIT_EXCEEDED",
        ),
        (
            _page("positions", []),
            _page("orders", [], "o1"),
            "ORDER_PAGE_LIMIT_EXCEEDED",
        ),
    ],
)
def test_missing_null_and_unexhausted_collections_are_not_complete(
    position_page, order_page, expected
):
    if expected == "POSITION_PAGE_LIMIT_EXCEEDED":
        position_pages = [
            _page("positions", [], "p1"),
            _page("positions", [], "p2"),
            _page("positions", [], "p3"),
        ]
    else:
        position_pages = [position_page]
    if expected == "ORDER_PAGE_LIMIT_EXCEEDED":
        order_pages = [
            _page("orders", [], "o1"),
            _page("orders", [], "o2"),
            _page("orders", [], "o3"),
        ]
    else:
        order_pages = [order_page]
    fake = FakeTool(position_pages=position_pages, order_pages=order_pages)
    assert _reason(lambda: _observe(fake)) == expected


def test_account_page_echo_and_order_page_echo_mismatch_do_not_advance():
    bad_portfolio = FakeTool()
    bad_portfolio.portfolio["data"]["account_number"] = "ANOTHER-SECRET-ACCOUNT"
    assert _reason(lambda: _observe(bad_portfolio)) == "ACCOUNT_ECHO_MISMATCH"
    assert not any(name == "get_equity_positions" for name, _ in bad_portfolio.calls)

    bad_order = FakeTool(
        order_pages=[
            {"data": {"orders": [], "next": None, "account_number": OTHER_ACCOUNT}}
        ]
    )
    assert _reason(lambda: _observe(bad_order)) == "ACCOUNT_ECHO_MISMATCH"
    assert not any(name == "get_equity_quotes" for name, _ in bad_order.calls)


def test_unavailable_portfolio_and_quotes_are_false_without_inventing_facts():
    missing_values = {
        "data": {
            "currency": "USD",
            "buying_power": {
                "display_currency": "USD",
                "buying_power": "10.00",
                "unleveraged_buying_power": None,
            },
            "total_value": "10.00",
            "cash": "10.00",
            "equity_value": "0.00",
        }
    }
    fake = FakeTool(portfolio=missing_values, unavailable_quotes={"QQQ"})
    result = _observe(fake)
    assert result.portfolio_values_available is False
    assert result.quotes_fresh is False
    assert result.position_count == 2


def test_quote_freshness_rechecked_at_completion_and_future_quotes_are_not_fresh():
    stale = FakeTool(quote_stamps={"SPY": NOW - timedelta(minutes=6)})
    assert _observe(stale).quotes_fresh is False

    future = FakeTool(quote_stamps={"SPY": NOW + timedelta(seconds=1)})
    assert _observe(future).quotes_fresh is False


def test_quote_call_budget_is_fixed_and_fails_before_partial_quote_reads():
    symbols = [f"A{index:05d}" for index in range(51)]
    fake = FakeTool(
        position_pages=[_page("positions", [_position(item) for item in symbols])]
    )
    assert _reason(lambda: _observe(fake, batch_size=1)) == "QUOTE_BUDGET_EXCEEDED"
    assert not any(name == "get_equity_quotes" for name, _ in fake.calls)


def test_all_order_sources_and_partial_terminal_and_dollar_orders_are_validated():
    orders = [
        _order("manual-open", placed_agent="user", agent_initiated=False),
        _order(
            "agentic-partial",
            state="partially_filled",
            placed_agent="agentic",
            agent_initiated=True,
            cumulative_quantity="2",
            executions=[_execution("execution-agentic", "2")],
            last_transaction_at="2026-12-06T22:00:01+00:00",
        ),
        _order(
            "app-terminal-partial",
            state="canceled",
            placed_agent="app-approved",
            agent_initiated=False,
            cumulative_quantity="1",
            executions=[_execution("execution-app", "1")],
            last_transaction_at="2026-12-06T22:00:01+00:00",
        ),
        _order(
            "recurring-dollar-fill",
            state="filled",
            placed_agent="recurring",
            quantity=None,
            cumulative_quantity="2",
            executions=[_execution("execution-dollar", "2")],
            dollar_amount="250.00",
            last_transaction_at="2026-12-06T22:00:01+00:00",
        ),
        _order("pending-cancelled", state="pending_cancelled", placed_agent="user"),
        _order(
            "rest-cancelled-partial",
            state="partially_filled_rest_cancelled",
            placed_agent="user",
            cumulative_quantity="1",
            executions=[_execution("rest-cancelled-exec", "1")],
            last_transaction_at="2026-12-06T22:00:01+00:00",
        ),
        _order("drip-rejected", state="rejected", placed_agent="drip"),
    ]
    fake = FakeTool(
        position_pages=[_page("positions", [])], order_pages=[_page("orders", orders)]
    )
    result = _observe(fake)
    assert result.order_count == 7
    assert result.order_echo_observed is False
    assert not any("placed_agent" in arguments for _name, arguments in fake.calls)
    assert not any(
        "created_at" in arguments or "state" in arguments
        for _name, arguments in fake.calls
    )


def test_order_duplicate_ids_unknown_states_and_invalid_economics_fail_closed():
    duplicate_id = FakeTool(
        position_pages=[_page("positions", [])],
        order_pages=[_page("orders", [_order("same"), _order("same")])],
    )
    assert _reason(lambda: _observe(duplicate_id)) == "ORDER_ID_DUPLICATE"

    unknown_state = FakeTool(
        position_pages=[_page("positions", [])],
        order_pages=[_page("orders", [_order("unknown", state="working-ish")])],
    )
    assert _reason(lambda: _observe(unknown_state)) == "ORDER_STATE_UNSUPPORTED"

    duplicated_execution = FakeTool(
        position_pages=[_page("positions", [])],
        order_pages=[
            _page(
                "orders",
                [
                    _order(
                        "one",
                        state="filled",
                        quantity="1",
                        cumulative_quantity="1",
                        executions=[_execution("same-exec", "1")],
                        last_transaction_at="2026-12-06T22:00:01+00:00",
                    ),
                    _order(
                        "two",
                        state="filled",
                        quantity="1",
                        cumulative_quantity="1",
                        executions=[_execution("same-exec", "1")],
                        last_transaction_at="2026-12-06T22:00:01+00:00",
                    ),
                ],
            )
        ],
    )
    assert _reason(lambda: _observe(duplicated_execution)) == "EXECUTION_ID_DUPLICATE"

    mismatch = FakeTool(
        position_pages=[_page("positions", [])],
        order_pages=[
            _page(
                "orders",
                [
                    _order(
                        "bad-economics",
                        state="partially_filled",
                        cumulative_quantity="2",
                        executions=[_execution("exec-1", "1")],
                        last_transaction_at="2026-12-06T22:00:01+00:00",
                    )
                ],
            )
        ],
    )
    assert _reason(lambda: _observe(mismatch)) == "ORDER_ECONOMICS_INVALID"

    aliased_order_id = _order("aliased")
    aliased_order_id["id"] = "order-alias"
    invalid_id = FakeTool(
        position_pages=[_page("positions", [])],
        order_pages=[_page("orders", [aliased_order_id])],
    )
    assert _reason(lambda: _observe(invalid_id)) == "ORDER_PARSE_INVALID"

    padded_execution = _order(
        "padded-execution",
        state="filled",
        cumulative_quantity="1",
        executions=[_execution("padded-exec", "1")],
        last_transaction_at="2026-12-06T22:00:01+00:00",
    )
    padded_execution["executions"][0]["id"] = f" {_test_uuid('padded-exec')}"
    invalid_execution_id = FakeTool(
        position_pages=[_page("positions", [])],
        order_pages=[_page("orders", [padded_execution])],
    )
    assert _reason(lambda: _observe(invalid_execution_id)) == "ORDER_PARSE_INVALID"


def test_optional_attribution_is_retained_without_ownership_inference():
    user_order = _order("user-order", placed_agent="user", agent_initiated=False)
    user_order.pop("executions")
    app_order = _order("app-order", placed_agent="app-approved", agent_initiated=None)
    unknown_user = _order("unknown-user", placed_agent="user")
    unknown_user.pop("agent_initiated")
    facts, _cursor, _echo = _order_page(
        _page("orders", [user_order, app_order, unknown_user]), ACCOUNT
    )
    assert [fact.order.placed_agent for fact in facts] == [
        "user",
        "app-approved",
        "user",
    ]
    assert [fact.agent_initiated for fact in facts] == [False, None, None]
    assert [fact.execution_collection_available for fact in facts] == [
        False,
        True,
        True,
    ]
    assert all(fact.ownership is OrderOwnership.UNKNOWN for fact in facts)


def test_missing_and_null_execution_collections_are_unknown_at_zero_fills():
    absent = _order("absent-executions")
    absent.pop("executions")
    explicit_null = _order("null-executions")
    explicit_null["executions"] = None
    facts, _cursor, _echo = _order_page(
        _page("orders", [absent, explicit_null]), ACCOUNT
    )
    assert [fact.execution_collection_available for fact in facts] == [False, False]

    positive = _order(
        "positive-without-executions",
        state="partially_filled",
        cumulative_quantity="1",
    )
    positive.pop("executions")
    assert (
        _reason(lambda: _order_page(_page("orders", [positive]), ACCOUNT))
        == "ORDER_ECONOMICS_INVALID"
    )


def test_malformed_agent_attribution_and_noncanonical_ids_are_rejected():
    malformed = _order("bad-attribution", agent_initiated="true")
    assert (
        _reason(lambda: _order_page(_page("orders", [malformed]), ACCOUNT))
        == "ORDER_ATTRIBUTION_INVALID"
    )

    uppercase_id = _order("uppercase-id")
    uppercase_id["id"] = _test_uuid("uppercase-id").upper()
    fake = FakeTool(
        position_pages=[_page("positions", [])],
        order_pages=[_page("orders", [uppercase_id])],
    )
    assert _reason(lambda: _observe(fake)) == "ORDER_PARSE_INVALID"


def test_execution_array_order_is_not_assumed_but_each_time_is_order_bounded():
    order = _order(
        "reverse-time-executions",
        state="filled",
        quantity="2",
        cumulative_quantity="2",
        executions=[
            _execution("later", "1", timestamp="2026-12-06T22:00:02+00:00"),
            _execution("earlier", "1", timestamp="2026-12-06T22:00:01+00:00"),
        ],
        last_transaction_at="2026-12-06T22:00:03+00:00",
    )
    fake = FakeTool(
        position_pages=[_page("positions", [])], order_pages=[_page("orders", [order])]
    )
    assert _observe(fake).order_count == 1

    malformed_time = _order(
        "outside-order-time",
        state="filled",
        cumulative_quantity="1",
        executions=[
            _execution("outside-exec", "1", timestamp="2026-12-06T22:00:02+00:00")
        ],
        last_transaction_at="2026-12-06T22:00:01+00:00",
    )
    bad_time = FakeTool(
        position_pages=[_page("positions", [])],
        order_pages=[_page("orders", [malformed_time])],
    )
    assert _reason(lambda: _observe(bad_time)) == "ORDER_ECONOMICS_INVALID"


def test_order_numeric_bounds_apply_before_exact_arithmetic_and_errors_redact_ids():
    secret_order_id = "SECRET-ORDER-ID"
    huge = _order(
        secret_order_id,
        state="filled",
        cumulative_quantity="1E+999999",
        executions=[_execution("secret-execution", "1E+999999")],
        last_transaction_at="2026-12-06T22:00:01+00:00",
    )
    fake = FakeTool(
        position_pages=[_page("positions", [])],
        order_pages=[_page("orders", [huge])],
    )
    with pytest.raises(AccountScopeObservationError) as caught:
        _observe(fake)
    assert caught.value.reason == "ORDER_ECONOMICS_INVALID"
    assert secret_order_id not in str(caught.value)
    assert "secret-execution" not in str(caught.value)


@pytest.mark.parametrize("batch_size", [0, -1, 21, True])
def test_quote_batch_size_is_bounded(batch_size):
    fake = FakeTool()
    assert (
        _reason(lambda: _observe(fake, batch_size=batch_size))
        == "QUOTE_BATCH_SIZE_INVALID"
    )


def test_cursor_is_forwarded_only_as_exact_tool_argument():
    opaque = "https://cursor.example/path"
    fake = FakeTool(
        position_pages=[
            _page("positions", [_position("SPY")], opaque),
            _page("positions", []),
        ],
        order_pages=[_page("orders", [], "order-page-next"), _page("orders", [])],
    )
    _observe(fake)
    assert fake.calls[3] == (
        "get_equity_positions",
        {"account_number": ACCOUNT, "cursor": opaque},
    )
    assert fake.calls[5] == (
        "get_equity_orders",
        {"account_number": ACCOUNT, "cursor": "order-page-next"},
    )
    assert all(name != "get_advanced_orders" for name, _ in fake.calls)


def test_only_fixed_reader_reasons_can_escape():
    class BadTool:
        async def __call__(self, name: str, arguments: dict[str, object]) -> Any:
            raise RuntimeError("PRIVATE PROVIDER BODY / SECRET")

    with pytest.raises(AccountScopeObservationError) as caught:
        _observe(BadTool())
    assert caught.value.reason == "TOOL_READ_FAILED"
    assert "PRIVATE PROVIDER BODY" not in str(caught.value)
    assert "SECRET" not in str(caught.value)


def test_observation_requires_utc_clock_when_quotes_need_freshness():
    fake = FakeTool()
    reason = asyncio.run(
        _reason_async(
            observe_account_scope(
                fake,
                selected_account_fingerprint=FINGERPRINT,
                quote_batch_size=20,
                now_utc=lambda: datetime(2026, 12, 6, 23, 0),
            )
        )
    )
    assert reason == "CLOCK_INVALID"


async def _reason_async(awaitable):
    with pytest.raises(AccountScopeObservationError) as caught:
        await awaitable
    assert caught.value.reason in ACCOUNT_SCOPE_OBSERVATION_REASONS
    assert str(caught.value) == caught.value.reason
    return caught.value.reason


def test_cursor_omission_requires_explicit_authorization_and_rejects_alternate_keys():
    omitted = {"data": {"positions": [_position("SPY")]}}
    assert _reason(lambda: account_scope_next_cursor(omitted)) == "CURSOR_FIELD_MISSING"
    assert account_scope_next_cursor(omitted, allow_missing=True) is None
    for alt_key in (
        "nextCursor",
        "next_cursor",
        "cursor",
        "nextPageToken",
        "next_page_token",
    ):
        assert (
            _reason(
                lambda k=alt_key: account_scope_next_cursor(
                    {"data": {k: None}}, allow_missing=True
                )
            )
            == "CURSOR_FIELD_MISSING"
        )

    fake = FakeTool(
        position_pages=[{"data": {"positions": [_position("SPY")]}}],
        order_pages=[{"data": {"orders": []}}],
    )
    assert (
        asyncio.run(
            _reason_async(
                observe_account_scope(
                    fake,
                    selected_account_fingerprint=FINGERPRINT,
                    quote_batch_size=20,
                    now_utc=lambda: NOW,
                )
            )
        )
        == "CURSOR_FIELD_MISSING"
    )
    fake_allowed = FakeTool(
        position_pages=[{"data": {"positions": [_position("SPY")]}}],
        order_pages=[{"data": {"orders": []}}],
    )
    result = asyncio.run(
        observe_account_scope(
            fake_allowed,
            selected_account_fingerprint=FINGERPRINT,
            quote_batch_size=20,
            now_utc=lambda: NOW,
            allow_missing_position_cursor=True,
            allow_missing_order_cursor=True,
        )
    )
    assert result.position_pages == 1
    assert result.position_count == 1
    assert result.order_pages == 1
    assert result.order_count == 0
    assert result.quote_call_count == 1
