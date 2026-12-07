"""Contained, selected-account observation for the PM brokerage qualification."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import NoReturn

from trading_bot.desktop_paper.robinhood_read import decimal_value
from trading_bot.domain import Symbol
from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio_manager import observation as _legacy_observation
from trading_bot.portfolio_manager.models import (
    AccountBindingStatus,
    OrderOwnership,
    PositionType,
    decimal_sum,
)
from trading_bot.robinhood_mcp.models import RobinhoodEquityOrder
from trading_bot.robinhood_mcp.parsing import (
    parse_equity_orders_response,
    parse_equity_quotes_response,
)

_MAX_ACCOUNTS = 100
_MAX_POSITION_PAGES = 3
_MAX_POSITION_ROWS = 1000
_MAX_ORDER_PAGES = 3
_MAX_ORDER_ROWS = 300
_MAX_QUOTE_SYMBOLS_PER_REQUEST = 20
_MAX_QUOTE_CALLS = 50
_MAX_READ_TOOL_CALLS = 58
_MAX_CURSOR_BYTES = 4096
_MAX_ORDER_TEXT = 256
_MAX_QUOTE_AGE = timedelta(minutes=5)
_ALTERNATE_CURSOR_KEYS = frozenset(
    {
        "nextCursor",
        "next_cursor",
        "cursor",
        "nextPageToken",
        "next_page_token",
    }
)
_ACCOUNT_FINGERPRINT = re.compile(r"[0-9a-f]{64}\Z")
_UUID_IDENTIFIER = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z"
)

# Explicit source-supported lifecycle labels. No unrecognized provider state is
# silently treated as open or terminal.
_SUPPORTED_ORDER_STATES = frozenset(
    {
        "queued",
        "unconfirmed",
        "confirmed",
        "pending_new",
        "new",
        "partially_filled",
        "pending_cancelled",
        "partially_filled_rest_cancelled",
        "filled",
        "canceled",
        "cancelled",
        "rejected",
        "failed",
        "expired",
        "voided",
    }
)
_OPEN_ORDER_STATES = frozenset(
    {
        "queued",
        "unconfirmed",
        "confirmed",
        "pending_new",
        "new",
        "partially_filled",
        "pending_cancelled",
    }
)
_TERMINAL_ORDER_STATES = frozenset(
    {
        "filled",
        "canceled",
        "cancelled",
        "partially_filled_rest_cancelled",
        "rejected",
        "failed",
        "expired",
        "voided",
    }
)

ACCOUNT_SCOPE_OBSERVATION_REASONS = frozenset(
    {
        "CALLBACK_INVALID",
        "FINGERPRINT_INVALID",
        "ACCOUNT_COLLECTION_INVALID",
        "ACCOUNT_RECORD_INVALID",
        "ACCOUNT_DUPLICATE",
        "ACCOUNT_RESPONSE_INVALID",
        "ACCOUNT_NO_ELIGIBLE",
        "ACCOUNT_SELECTED_INELIGIBLE",
        "ACCOUNT_SELECTION_UNAVAILABLE",
        "ACCOUNT_SELECTION_AMBIGUOUS",
        "ACCOUNT_ECHO_MISMATCH",
        "RESPONSE_ENVELOPE_INVALID",
        "TOOL_READ_FAILED",
        "TOOL_RESPONSE_INVALID",
        "TOOL_CALL_BUDGET_EXCEEDED",
        "CURSOR_FIELD_MISSING",
        "CURSOR_INVALID",
        "CURSOR_REPEATED",
        "PORTFOLIO_RESPONSE_INVALID",
        "PORTFOLIO_VALUES_INVALID",
        "POSITION_COLLECTION_INVALID",
        "POSITION_RECORD_INVALID",
        "POSITION_PAGE_LIMIT_EXCEEDED",
        "POSITION_ROW_LIMIT_EXCEEDED",
        "POSITION_SYMBOL_DUPLICATE",
        "ORDER_COLLECTION_INVALID",
        "ORDER_RECORD_INVALID",
        "ORDER_PARSE_INVALID",
        "ORDER_ATTRIBUTION_INVALID",
        "ORDER_ID_DUPLICATE",
        "EXECUTION_ID_DUPLICATE",
        "ORDER_ECONOMICS_INVALID",
        "ORDER_STATE_UNSUPPORTED",
        "ORDER_PAGE_LIMIT_EXCEEDED",
        "ORDER_ROW_LIMIT_EXCEEDED",
        "QUOTE_BATCH_SIZE_INVALID",
        "QUOTE_BUDGET_EXCEEDED",
        "QUOTE_RESPONSE_INVALID",
        "QUOTE_SYMBOL_UNEXPECTED",
        "QUOTE_SYMBOL_DUPLICATE",
        "CLOCK_INVALID",
    }
)


class AccountScopeObservationError(ValueError):
    """A fixed, sanitized reason for an incomplete or invalid observation."""

    def __init__(self, reason: str) -> None:
        if reason not in ACCOUNT_SCOPE_OBSERVATION_REASONS:
            raise ValueError("unknown account-scope observation reason")
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class AccountScopeObservationResult:
    """Sanitized counts and classifications; no provider facts are retained."""

    account_count: int
    eligible_account_count: int
    position_pages: int
    position_count: int
    order_pages: int
    order_count: int
    quote_call_count: int
    portfolio_values_available: bool
    quotes_fresh: bool
    portfolio_echo_observed: bool
    position_echo_observed: bool
    order_echo_observed: bool

    def __post_init__(self) -> None:
        for value in (
            self.account_count,
            self.eligible_account_count,
            self.position_pages,
            self.position_count,
            self.order_pages,
            self.order_count,
            self.quote_call_count,
        ):
            if type(value) is not int or value < 0:
                raise ValueError("observation counts must be nonnegative integers")
        if (
            self.account_count > _MAX_ACCOUNTS
            or self.eligible_account_count > self.account_count
            or self.position_pages > _MAX_POSITION_PAGES
            or self.position_count > _MAX_POSITION_ROWS
            or self.order_pages > _MAX_ORDER_PAGES
            or self.order_count > _MAX_ORDER_ROWS
            or self.quote_call_count > _MAX_QUOTE_CALLS
        ):
            raise ValueError("observation counts exceed the source bounds")
        for value in (
            self.portfolio_values_available,
            self.quotes_fresh,
            self.portfolio_echo_observed,
            self.position_echo_observed,
            self.order_echo_observed,
        ):
            if type(value) is not bool:
                raise ValueError("observation classifications must be booleans")


def _fail(reason: str) -> NoReturn:
    raise AccountScopeObservationError(reason) from None


def _data(payload: Mapping[str, object], reason: str) -> Mapping[str, object]:
    if not isinstance(payload, Mapping):
        _fail("RESPONSE_ENVELOPE_INVALID")
    root = payload.get("data")
    if not isinstance(root, Mapping):
        _fail(reason)
    return root


def _fingerprint(value: object) -> str:
    if not isinstance(value, str) or _ACCOUNT_FINGERPRINT.fullmatch(value) is None:
        _fail("FINGERPRINT_INVALID")
    return value


def select_account(
    payload: Mapping[str, object], selected_account_fingerprint: str
) -> tuple[str, int, int]:
    """Return the selected raw account number only for immediate in-memory use."""
    fingerprint = _fingerprint(selected_account_fingerprint)
    try:
        candidates = _legacy_observation.account_candidates(payload)
    except _legacy_observation.PortfolioObservationError as error:
        mapped = {
            "ACCOUNT_COLLECTION_INVALID": "ACCOUNT_COLLECTION_INVALID",
            "ACCOUNT_RECORD_INVALID": "ACCOUNT_RECORD_INVALID",
            "ACCOUNT_DUPLICATE": "ACCOUNT_DUPLICATE",
        }.get(error.code, "ACCOUNT_RESPONSE_INVALID")
        _fail(mapped)
    except Exception:
        _fail("ACCOUNT_RESPONSE_INVALID")

    eligible_count = sum(1 for candidate in candidates if candidate.eligible)
    root = _data(payload, "ACCOUNT_RESPONSE_INVALID")
    accounts = root.get("accounts")
    if not isinstance(accounts, list) or len(accounts) != len(candidates):
        _fail("ACCOUNT_COLLECTION_INVALID")
    selected_numbers: list[str] = []
    selected_is_ineligible = False
    for account in accounts:
        if not isinstance(account, Mapping):
            _fail("ACCOUNT_RECORD_INVALID")
        number = account.get("account_number")
        eligible = account.get("agentic_allowed")
        if not isinstance(number, str) or type(eligible) is not bool:
            _fail("ACCOUNT_RECORD_INVALID")
        if hashlib.sha256(number.encode("utf-8")).hexdigest() == fingerprint:
            if eligible:
                selected_numbers.append(number)
            else:
                selected_is_ineligible = True
    if eligible_count == 0:
        _fail("ACCOUNT_NO_ELIGIBLE")
    try:
        binding_result = _legacy_observation.bind_account(candidates, fingerprint)
    except Exception:
        _fail("ACCOUNT_SELECTION_AMBIGUOUS")
    if binding_result.status is not AccountBindingStatus.BOUND:
        if selected_is_ineligible:
            _fail("ACCOUNT_SELECTED_INELIGIBLE")
        _fail("ACCOUNT_SELECTION_UNAVAILABLE")
    if selected_is_ineligible:
        _fail("ACCOUNT_SELECTED_INELIGIBLE")
    if not selected_numbers:
        _fail("ACCOUNT_SELECTION_UNAVAILABLE")
    if len(selected_numbers) != 1:
        _fail("ACCOUNT_SELECTION_AMBIGUOUS")
    if (
        binding_result.binding is None
        or binding_result.binding.fingerprint != fingerprint
    ):
        _fail("ACCOUNT_SELECTION_UNAVAILABLE")
    return selected_numbers[0], len(candidates), eligible_count


def _cursor_data(payload: Mapping[str, object]) -> Mapping[str, object]:
    return _data(payload, "RESPONSE_ENVELOPE_INVALID")


def account_scope_next_cursor(
    payload: Mapping[str, object], *, allow_missing: bool = False
) -> str | None:
    """Read the exact `data.next` cursor; empty and null are terminal only.

    Omission of `data.next` is accepted as terminal only when explicitly
    authorized by the tool's pinned closed outputSchema (`allow_missing=True`)
    and no alternate cursor-like field is present.
    """
    root = _cursor_data(payload)
    if "next" not in root:
        if not allow_missing or any(key in root for key in _ALTERNATE_CURSOR_KEYS):
            _fail("CURSOR_FIELD_MISSING")
        return None
    cursor = root["next"]
    if cursor is None or cursor == "":
        return None
    if not isinstance(cursor, str):
        _fail("CURSOR_INVALID")
    try:
        cursor_bytes = cursor.encode("utf-8")
    except UnicodeError:
        _fail("CURSOR_INVALID")
    if len(cursor_bytes) > _MAX_CURSOR_BYTES:
        _fail("CURSOR_INVALID")
    return cursor


_PositionFact = tuple[
    Symbol, Decimal, Decimal, Decimal | None, PositionType, bool | None
]


def _position_facts(value: object) -> _PositionFact:
    """Use the legacy strict position parser and retain all parsed facts locally."""
    try:
        return _legacy_observation._position_facts(value)
    except _legacy_observation.PortfolioObservationError:
        _fail("POSITION_RECORD_INVALID")
    except Exception:
        _fail("POSITION_RECORD_INVALID")


def _position_collection(
    payload: Mapping[str, object],
) -> tuple[Mapping[str, object], list[object]]:
    root = _data(payload, "POSITION_COLLECTION_INVALID")
    rows = root.get("positions")
    if not isinstance(rows, list):
        _fail("POSITION_COLLECTION_INVALID")
    if len(rows) > _MAX_POSITION_ROWS:
        _fail("POSITION_ROW_LIMIT_EXCEEDED")
    return root, rows


def _parsed_position_page(
    payload: Mapping[str, object],
    *,
    allow_missing_cursor: bool = False,
) -> tuple[Mapping[str, object], list[object], tuple[_PositionFact, ...], str | None]:
    root, rows = _position_collection(payload)
    cursor = account_scope_next_cursor(payload, allow_missing=allow_missing_cursor)
    facts = tuple(_position_facts(row) for row in rows)
    return root, rows, facts, cursor


def position_page_symbols(
    payload: Mapping[str, object],
    *,
    allow_missing_cursor: bool = False,
) -> tuple[str, ...]:
    """Parse one exact positions page and return its validated symbols."""
    _root, _rows, facts, _cursor = _parsed_position_page(
        payload, allow_missing_cursor=allow_missing_cursor
    )
    return tuple(str(fact[0]) for fact in facts)


def _account_echo(
    container: Mapping[str, object], expected_account_number: str
) -> bool:
    if "account_number" not in container or container["account_number"] is None:
        return False
    echo = container["account_number"]
    if not isinstance(echo, str) or echo != expected_account_number:
        _fail("ACCOUNT_ECHO_MISMATCH")
    return True


def _rows_echo(rows: list[object], expected_account_number: str) -> bool:
    observed = False
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        observed = _account_echo(row, expected_account_number) or observed
    return observed


def _portfolio_values_available(
    payload: Mapping[str, object], expected_account_number: str
) -> tuple[bool, bool]:
    root = _data(payload, "PORTFOLIO_RESPONSE_INVALID")
    echo_observed = _account_echo(root, expected_account_number)
    try:
        values = _legacy_observation._portfolio_values(payload)
    except Exception:
        _fail("PORTFOLIO_VALUES_INVALID")
    return all(value is not None for value in values), echo_observed


@dataclass(frozen=True, slots=True)
class _AccountScopeOrderFact:
    order: RobinhoodEquityOrder
    agent_initiated: bool | None
    ownership: OrderOwnership
    execution_collection_available: bool


def _order_page(
    payload: Mapping[str, object],
    expected_account_number: str,
    *,
    allow_missing_cursor: bool = False,
) -> tuple[list[_AccountScopeOrderFact], str | None, bool]:
    root = _data(payload, "ORDER_COLLECTION_INVALID")
    raw_orders = root.get("orders")
    if not isinstance(raw_orders, list):
        _fail("ORDER_COLLECTION_INVALID")
    cursor = account_scope_next_cursor(payload, allow_missing=allow_missing_cursor)
    echo_observed = _account_echo(root, expected_account_number)
    echo_observed = _rows_echo(raw_orders, expected_account_number) or echo_observed
    if any(not isinstance(row, Mapping) for row in raw_orders):
        _fail("ORDER_RECORD_INVALID")
    try:
        parsed = parse_equity_orders_response(payload)
    except Exception:
        _fail("ORDER_PARSE_INVALID")
    if len(parsed.orders) != len(raw_orders) or any(
        order is None for order in parsed.orders
    ):
        _fail("ORDER_PARSE_INVALID")

    facts: list[_AccountScopeOrderFact] = []
    for raw, parsed_order in zip(raw_orders, parsed.orders, strict=True):
        if not isinstance(raw, Mapping) or parsed_order is None:
            _fail("ORDER_PARSE_INVALID")
        agent_initiated = raw.get("agent_initiated")
        if agent_initiated is not None and type(agent_initiated) is not bool:
            _fail("ORDER_ATTRIBUTION_INVALID")
        executions = raw.get("executions")
        execution_collection_available = isinstance(executions, list)
        if executions is not None and not execution_collection_available:
            _fail("ORDER_PARSE_INVALID")
        if not execution_collection_available and parsed_order.cumulative_quantity > 0:
            _fail("ORDER_ECONOMICS_INVALID")
        facts.append(
            _AccountScopeOrderFact(
                order=parsed_order,
                agent_initiated=agent_initiated,
                ownership=OrderOwnership.UNKNOWN,
                execution_collection_available=execution_collection_available,
            )
        )
    return facts, cursor, echo_observed


def _bounded_order_decimal(value: Decimal) -> Decimal:
    try:
        # This validates coefficient length and exponent before exact arithmetic.
        return decimal_value(value)
    except Exception:
        _fail("ORDER_ECONOMICS_INVALID")


def _validate_order(
    fact: _AccountScopeOrderFact,
    seen_order_ids: set[str],
    seen_execution_ids: set[str],
) -> None:
    order = fact.order
    if (
        _UUID_IDENTIFIER.fullmatch(order.order_id) is None
        or not order.instrument_id
        or len(order.instrument_id) > _MAX_ORDER_TEXT
        or not order.instrument_id.isprintable()
        or not order.placed_agent
        or len(order.placed_agent) > _MAX_ORDER_TEXT
        or not order.placed_agent.isprintable()
        or fact.ownership is not OrderOwnership.UNKNOWN
    ):
        _fail("ORDER_PARSE_INVALID")
    if order.order_id in seen_order_ids:
        _fail("ORDER_ID_DUPLICATE")
    seen_order_ids.add(order.order_id)

    if order.state not in _SUPPORTED_ORDER_STATES:
        _fail("ORDER_STATE_UNSUPPORTED")
    if order.quantity is None and order.dollar_based_amount is None:
        _fail("ORDER_ECONOMICS_INVALID")
    if order.dollar_based_amount is not None and (
        order.dollar_based_amount.currency_code != "USD"
        or order.dollar_based_amount.amount <= 0
    ):
        _fail("ORDER_ECONOMICS_INVALID")

    amounts = [order.cumulative_quantity, order.fees]
    for value in (
        order.quantity,
        order.average_price,
        order.price,
        order.stop_price,
    ):
        if value is not None:
            amounts.append(value)
    if order.dollar_based_amount is not None:
        amounts.append(order.dollar_based_amount.amount)
    for execution in order.executions:
        amounts.extend((execution.fees, execution.price, execution.quantity))
    for amount in amounts:
        _bounded_order_decimal(amount)

    if order.quantity is not None and order.cumulative_quantity > order.quantity:
        _fail("ORDER_ECONOMICS_INVALID")
    if (
        order.last_transaction_at is not None
        and order.last_transaction_at < order.created_at
    ):
        _fail("ORDER_ECONOMICS_INVALID")

    execution_quantities: list[Decimal] = []
    for execution in order.executions:
        if _UUID_IDENTIFIER.fullmatch(execution.execution_id) is None:
            _fail("ORDER_PARSE_INVALID")
        if execution.execution_id in seen_execution_ids:
            _fail("EXECUTION_ID_DUPLICATE")
        seen_execution_ids.add(execution.execution_id)
        if execution.timestamp < order.created_at or (
            order.last_transaction_at is not None
            and execution.timestamp > order.last_transaction_at
        ):
            _fail("ORDER_ECONOMICS_INVALID")
        execution_quantities.append(execution.quantity)

    if fact.execution_collection_available:
        filled_from_executions = decimal_sum(execution_quantities)
        if filled_from_executions != order.cumulative_quantity:
            _fail("ORDER_ECONOMICS_INVALID")
    elif order.cumulative_quantity > 0:
        _fail("ORDER_ECONOMICS_INVALID")

    if order.state == "filled":
        if order.cumulative_quantity <= 0 or (
            order.quantity is not None and order.cumulative_quantity != order.quantity
        ):
            _fail("ORDER_ECONOMICS_INVALID")
    elif order.state in {"partially_filled", "partially_filled_rest_cancelled"}:
        if order.cumulative_quantity <= 0 or (
            order.quantity is not None and order.cumulative_quantity >= order.quantity
        ):
            _fail("ORDER_ECONOMICS_INVALID")
    elif order.state in _OPEN_ORDER_STATES:
        if order.quantity == Decimal("0") and order.cumulative_quantity != 0:
            _fail("ORDER_ECONOMICS_INVALID")
    elif order.state in _TERMINAL_ORDER_STATES:
        # Terminal cancellation/rejection may retain partial executions.
        pass

    # Average-price reconciliation is deliberately left unknown here. Providers
    # may round a weighted average to currency precision; the reader does not
    # promote that rounded value into an exact execution identity.


def _quote_map(
    payload: Mapping[str, object], requested_symbols: tuple[str, ...]
) -> dict[str, object]:
    root = _data(payload, "QUOTE_RESPONSE_INVALID")
    if "results" not in root:
        _fail("QUOTE_RESPONSE_INVALID")
    raw_results = root["results"]
    if raw_results is None:
        return {}
    if not isinstance(raw_results, list):
        _fail("QUOTE_RESPONSE_INVALID")
    try:
        parsed = parse_equity_quotes_response(payload)
    except Exception:
        _fail("QUOTE_RESPONSE_INVALID")
    requested = set(requested_symbols)
    quotes: dict[str, object] = {}
    for item in parsed.results:
        if item is None or item.quote is None:
            continue
        quote = item.quote
        symbol_text = str(quote.symbol)
        if symbol_text not in requested:
            _fail("QUOTE_SYMBOL_UNEXPECTED")
        if symbol_text in quotes:
            _fail("QUOTE_SYMBOL_DUPLICATE")
        quotes[symbol_text] = quote
    return quotes


def _current_utc(now_utc: Callable[[], datetime]) -> datetime:
    try:
        return normalize_utc(now_utc(), "now_utc")
    except Exception:
        _fail("CLOCK_INVALID")


async def observe_account_scope(
    call_tool: Callable[[str, Mapping[str, object]], Awaitable[Mapping[str, object]]],
    *,
    selected_account_fingerprint: str,
    quote_batch_size: int,
    now_utc: Callable[[], datetime],
    allow_missing_position_cursor: bool = False,
    allow_missing_order_cursor: bool = False,
) -> AccountScopeObservationResult:
    """Observe one explicitly selected account through five read-only tools.

    Calls are sequential and bounded. Provider facts stay local to this function;
    only counts and safe availability/echo classifications are returned.
    """
    if not callable(call_tool):
        _fail("CALLBACK_INVALID")
    if not callable(now_utc):
        _fail("CLOCK_INVALID")
    _fingerprint(selected_account_fingerprint)
    if (
        type(quote_batch_size) is not int
        or not 1 <= quote_batch_size <= _MAX_QUOTE_SYMBOLS_PER_REQUEST
    ):
        _fail("QUOTE_BATCH_SIZE_INVALID")

    tool_call_count = 0
    quote_call_count = 0

    async def call(name: str, arguments: Mapping[str, object]) -> Mapping[str, object]:
        nonlocal tool_call_count
        if tool_call_count >= _MAX_READ_TOOL_CALLS:
            _fail("TOOL_CALL_BUDGET_EXCEEDED")
        tool_call_count += 1
        try:
            payload = await call_tool(name, dict(arguments))
        except AccountScopeObservationError:
            raise
        except Exception:
            _fail("TOOL_READ_FAILED")
        if not isinstance(payload, Mapping):
            _fail("TOOL_RESPONSE_INVALID")
        return payload

    accounts_payload = await call("get_accounts", {})
    raw_account_number, account_count, eligible_account_count = select_account(
        accounts_payload, selected_account_fingerprint
    )
    account_arguments = {"account_number": raw_account_number}

    portfolio_payload = await call("get_portfolio", account_arguments)
    portfolio_values_available, portfolio_echo_observed = _portfolio_values_available(
        portfolio_payload, raw_account_number
    )

    position_page_count = 0
    position_count = 0
    parsed_position_facts: list[_PositionFact] = []
    seen_position_symbols: set[str] = set()
    seen_position_cursors: set[str] = set()
    position_echo_observed = False
    position_cursor: str | None = None

    for page_index in range(_MAX_POSITION_PAGES):
        arguments = dict(account_arguments)
        if position_cursor is not None:
            arguments["cursor"] = position_cursor
        payload = await call("get_equity_positions", arguments)
        position_page_count += 1
        root, rows, page_facts, page_cursor = _parsed_position_page(
            payload, allow_missing_cursor=allow_missing_position_cursor
        )
        page_symbols = tuple(str(fact[0]) for fact in page_facts)
        page_echo_observed = _account_echo(root, raw_account_number)
        page_echo_observed = _rows_echo(rows, raw_account_number) or page_echo_observed
        if position_count + len(rows) > _MAX_POSITION_ROWS:
            _fail("POSITION_ROW_LIMIT_EXCEEDED")
        for symbol_text in page_symbols:
            if symbol_text in seen_position_symbols:
                _fail("POSITION_SYMBOL_DUPLICATE")
            seen_position_symbols.add(symbol_text)
        parsed_position_facts.extend(page_facts)
        position_count += len(rows)
        position_echo_observed = page_echo_observed or position_echo_observed
        if page_cursor is None:
            break
        if page_cursor in seen_position_cursors:
            _fail("CURSOR_REPEATED")
        seen_position_cursors.add(page_cursor)
        if page_index == _MAX_POSITION_PAGES - 1:
            _fail("POSITION_PAGE_LIMIT_EXCEEDED")
        position_cursor = page_cursor

    order_page_count = 0
    order_count = 0
    seen_order_cursors: set[str] = set()
    seen_order_ids: set[str] = set()
    seen_execution_ids: set[str] = set()
    parsed_order_facts: list[_AccountScopeOrderFact] = []
    order_echo_observed = False
    order_cursor: str | None = None

    for page_index in range(_MAX_ORDER_PAGES):
        arguments = dict(account_arguments)
        if order_cursor is not None:
            arguments["cursor"] = order_cursor
        payload = await call("get_equity_orders", arguments)
        order_page_count += 1
        root = _data(payload, "ORDER_COLLECTION_INVALID")
        raw_orders = root.get("orders")
        if not isinstance(raw_orders, list):
            _fail("ORDER_COLLECTION_INVALID")
        if order_count + len(raw_orders) > _MAX_ORDER_ROWS:
            _fail("ORDER_ROW_LIMIT_EXCEEDED")
        orders, page_cursor, page_echo_observed = _order_page(
            payload,
            raw_account_number,
            allow_missing_cursor=allow_missing_order_cursor,
        )
        if len(orders) != len(raw_orders):
            _fail("ORDER_PARSE_INVALID")
        for fact in orders:
            _validate_order(fact, seen_order_ids, seen_execution_ids)
        parsed_order_facts.extend(orders)
        order_count += len(orders)
        order_echo_observed = page_echo_observed or order_echo_observed
        if page_cursor is None:
            break
        if page_cursor in seen_order_cursors:
            _fail("CURSOR_REPEATED")
        seen_order_cursors.add(page_cursor)
        if page_index == _MAX_ORDER_PAGES - 1:
            _fail("ORDER_PAGE_LIMIT_EXCEEDED")
        order_cursor = page_cursor

    unique_symbols = tuple(str(fact[0]) for fact in parsed_position_facts)
    required_quote_calls = (
        len(unique_symbols) + quote_batch_size - 1
    ) // quote_batch_size
    if required_quote_calls > _MAX_QUOTE_CALLS:
        _fail("QUOTE_BUDGET_EXCEEDED")

    quote_facts: dict[str, object] = {}
    for offset in range(0, len(unique_symbols), quote_batch_size):
        batch = unique_symbols[offset : offset + quote_batch_size]
        quote_payload = await call("get_equity_quotes", {"symbols": list(batch)})
        quote_call_count += 1
        quote_facts.update(_quote_map(quote_payload, batch))

    quotes_fresh = True
    if unique_symbols:
        completed_at = _current_utc(now_utc)
        for symbol_text in unique_symbols:
            quote = quote_facts.get(symbol_text)
            if quote is None:
                quotes_fresh = False
                continue
            try:
                if quote.state != "active" or quote.has_traded is not True:
                    quotes_fresh = False
                    continue
                price, timestamp = quote.current_trade_candidate()
                if not price.is_finite() or price <= 0:
                    quotes_fresh = False
                    continue
                normalized_timestamp = normalize_utc(timestamp, "quote timestamp")
                if (
                    normalized_timestamp > completed_at
                    or completed_at - normalized_timestamp > _MAX_QUOTE_AGE
                ):
                    quotes_fresh = False
            except Exception:
                _fail("QUOTE_RESPONSE_INVALID")

    return AccountScopeObservationResult(
        account_count=account_count,
        eligible_account_count=eligible_account_count,
        position_pages=position_page_count,
        position_count=position_count,
        order_pages=order_page_count,
        order_count=order_count,
        quote_call_count=quote_call_count,
        portfolio_values_available=portfolio_values_available,
        quotes_fresh=quotes_fresh,
        portfolio_echo_observed=portfolio_echo_observed,
        position_echo_observed=position_echo_observed,
        order_echo_observed=order_echo_observed,
    )
