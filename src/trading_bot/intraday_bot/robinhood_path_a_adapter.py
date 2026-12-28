"""Thin Robinhood MCP execution & account adapter for Bot 2 Path A.

Wraps the reviewed ``RobinhoodCurrentLiveTransport`` (never undocumented APIs)
and implements ``BrokerExecutionAdapterProtocol`` plus read-only account equity,
position quantity, and live quote lookups used for Bot 1 / Bot 2 lot isolation.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from typing import Final, Protocol

from trading_bot.domain._validation import normalize_utc
from trading_bot.intraday_bot.execution_engine import BrokerOrderReceipt

DEFAULT_ROBINHOOD_REDIRECT_URI: Final[str] = "http://127.0.0.1:8765/robinhood/callback"
_QUOTE_BATCH_SIZE: Final[int] = 20
_FILLED_ORDER_STATES: Final[frozenset[str]] = frozenset(
    {"filled", "executed", "complete", "completed"}
)
_TERMINAL_UNFILLED_STATES: Final[frozenset[str]] = frozenset(
    {"cancelled", "canceled", "expired", "rejected", "failed", "denied"}
)


@dataclass(frozen=True, slots=True)
class PathAQuoteSnapshot:
    """Live Robinhood NBBO/last quote snapshot for any Path A ETF."""

    symbol: str
    last_price: Decimal
    bid_price: Decimal | None
    ask_price: Decimal | None
    observed_at_utc: datetime

    @property
    def midpoint(self) -> Decimal:
        if self.bid_price is not None and self.ask_price is not None:
            return (self.bid_price + self.ask_price) / Decimal("2")
        return self.last_price


class RobinhoodPathAAdapterError(RuntimeError):
    """Fail-closed adapter error for Robinhood MCP Path A calls."""


class RobinhoodReadTransportProtocol(Protocol):
    """Minimal reviewed read-only subset of Robinhood MCP transport."""

    def get_accounts(self) -> Mapping[str, object]: ...

    def get_portfolio(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]: ...

    def get_equity_positions(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]: ...

    def get_equity_quotes(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]: ...

    def get_equity_orders(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]: ...


class RobinhoodLiveTransportProtocol(RobinhoodReadTransportProtocol, Protocol):
    """Minimal reviewed subset of ``RobinhoodCurrentLiveTransport`` used by Bot 2."""

    def review_equity_order(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]: ...

    def place_equity_order(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]: ...


def compute_account_fingerprint(account_number: str) -> str:
    """Return a deterministic 64-hex SHA-256 fingerprint (never raw account ID)."""
    clean = account_number.strip()
    if not clean:
        raise RobinhoodPathAAdapterError("INVALID_ACCOUNT_NUMBER")
    return hashlib.sha256(clean.encode("utf-8")).hexdigest()


def resolve_primary_robinhood_account(
    transport: RobinhoodReadTransportProtocol,
    *,
    expected_account_fingerprint: str | None = None,
) -> tuple[str, str]:
    """Resolve the active Robinhood Agentic (MCP) account and SHA-256 fingerprint.

    Strictly requires ``agentic_allowed is True`` and rejects inactive or
    deactivated accounts so Bot 2 never binds to a normal non-agentic
    brokerage account. Fails closed if zero or multiple Agentic accounts match
    (unless ``expected_account_fingerprint`` uniquely selects one).
    """
    payload = transport.get_accounts()
    body = _unwrap_data(payload)
    rows = _extract_rows(payload, ("accounts", "results"))
    if not rows and isinstance(body.get("account_number"), str):
        rows = [body]
    if not rows:
        raise RobinhoodPathAAdapterError("ROBINHOOD_ACCOUNT_NUMBER_MISSING")

    candidates: list[tuple[str, str]] = []
    for row in rows:
        if row.get("agentic_allowed") is not True:
            continue
        if row.get("deactivated") is True:
            continue
        raw_state = row.get("state")
        if (
            isinstance(raw_state, str)
            and raw_state.strip()
            and raw_state.strip().lower() != "active"
        ):
            continue
        raw_num = row.get("account_number")
        if isinstance(raw_num, str) and raw_num.strip():
            acct = raw_num.strip()
            candidates.append((acct, compute_account_fingerprint(acct)))

    if expected_account_fingerprint is not None:
        expected = expected_account_fingerprint.strip().lower()
        candidates = [(acct, fp) for acct, fp in candidates if fp == expected]

    if not candidates:
        raise RobinhoodPathAAdapterError("ROBINHOOD_AGENTIC_ACCOUNT_NOT_FOUND")
    if len(candidates) > 1:
        raise RobinhoodPathAAdapterError("ROBINHOOD_AGENTIC_ACCOUNT_AMBIGUOUS")
    return candidates[0]


_OPEN_ORDER_STATES = frozenset(
    {"queued", "unconfirmed", "confirmed", "partially_filled", "pending", "open"}
)


def _parse_optional_utc_timestamp(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return normalize_utc(parsed, "quote_timestamp")


def _select_latest_trade_price(q_row: Mapping[str, object]) -> object | None:
    """Pick whichever of regular vs. extended/24h trade price is more recent."""
    reg_px = q_row.get("last_trade_price")
    non_reg_px = q_row.get("last_non_reg_trade_price")
    if reg_px is not None and non_reg_px is not None:
        reg_ts = _parse_optional_utc_timestamp(q_row.get("venue_last_trade_time"))
        non_reg_ts = _parse_optional_utc_timestamp(
            q_row.get("venue_last_non_reg_trade_time")
        )
        if non_reg_ts is not None and (reg_ts is None or non_reg_ts > reg_ts):
            return non_reg_px
        return reg_px
    return (
        reg_px
        or non_reg_px
        or q_row.get("last_price")
        or q_row.get("mark_price")
        or q_row.get("price")
    )


def _parse_decimal(raw: object, field_name: str) -> Decimal:
    if isinstance(raw, Decimal):
        val = raw
    elif isinstance(raw, (int, float, str)) and not isinstance(raw, bool):
        try:
            val = Decimal(str(raw).strip())
        except InvalidOperation as exc:
            raise RobinhoodPathAAdapterError(f"INVALID_DECIMAL:{field_name}") from exc
    else:
        raise RobinhoodPathAAdapterError(f"MISSING_DECIMAL:{field_name}")
    if not val.is_finite():
        raise RobinhoodPathAAdapterError(f"NON_FINITE_DECIMAL:{field_name}")
    return val


def _unwrap_data(payload: Mapping[str, object]) -> Mapping[str, object]:
    """Unwrap Robinhood MCP ``{"data": {...}}`` envelopes when present."""
    inner = payload.get("data")
    if isinstance(inner, Mapping):
        return inner
    return payload


def _extract_rows(
    payload: Mapping[str, object], keys: Sequence[str]
) -> list[Mapping[str, object]]:
    body = _unwrap_data(payload)
    for key in keys:
        candidate = body.get(key)
        if isinstance(candidate, list):
            return [row for row in candidate if isinstance(row, Mapping)]
    for key in keys:
        candidate = payload.get(key)
        if isinstance(candidate, list):
            return [row for row in candidate if isinstance(row, Mapping)]
    return []


class RobinhoodPathAAdapter:
    """Broker adapter wiring Bot 2 Path A to Robinhood MCP transports."""

    def __init__(
        self,
        *,
        transport: RobinhoodReadTransportProtocol | RobinhoodLiveTransportProtocol,
        account_number: str | None = None,
        read_only: bool = False,
        poll_for_fill: bool = False,
        fill_poll_interval_seconds: float = 1.5,
        fill_timeout_seconds: float = 30.0,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        if account_number is not None:
            if not isinstance(account_number, str) or not account_number.strip():
                raise RobinhoodPathAAdapterError("INVALID_ACCOUNT_NUMBER")
            clean_acct: str | None = account_number.strip()
        else:
            clean_acct = None
        self._transport = transport
        self._account_number = clean_acct
        self._read_only = read_only
        self._poll_for_fill = poll_for_fill
        self._fill_poll_interval_seconds = max(0.05, float(fill_poll_interval_seconds))
        self._fill_timeout_seconds = max(0.1, float(fill_timeout_seconds))
        self._sleep_fn = sleep_fn

    @property
    def read_only(self) -> bool:
        return self._read_only

    def _ensure_account_number(self) -> str:
        if self._account_number is None:
            acct, _ = resolve_primary_robinhood_account(self._transport)
            self._account_number = acct
        return self._account_number

    @property
    def account_number(self) -> str:
        return self._ensure_account_number()

    @property
    def account_fingerprint(self) -> str:
        return compute_account_fingerprint(self._ensure_account_number())

    def fetch_account_equity_usd(self) -> Decimal:
        """Return current total Robinhood account equity in USD."""
        payload = self._transport.get_portfolio(
            {"account_number": self._ensure_account_number()}
        )
        body = _unwrap_data(payload)
        for source in (body, payload):
            for key in (
                "total_value",
                "equity",
                "extended_hours_equity",
                "portfolio_equity",
                "total_equity",
                "equity_value",
                "market_value",
            ):
                if key in source and source[key] is not None:
                    equity = _parse_decimal(source[key], key)
                    if equity <= Decimal("0"):
                        raise RobinhoodPathAAdapterError("NON_POSITIVE_ACCOUNT_EQUITY")
                    return equity
        raise RobinhoodPathAAdapterError("ACCOUNT_EQUITY_MISSING")

    def fetch_available_cash_usd(self) -> Decimal | None:
        """Return available Robinhood cash / buying power in USD if advertised."""
        payload = self._transport.get_portfolio(
            {"account_number": self._ensure_account_number()}
        )
        body = _unwrap_data(payload)
        for source in (body, payload):
            for key in (
                "cash",
                "buying_power",
                "cash_available_for_withdrawal",
                "settled_cash",
            ):
                if key in source and source[key] is not None:
                    val = _parse_decimal(source[key], key)
                    if val >= Decimal("0"):
                        return val
        return None

    def fetch_broker_share_quantities(self) -> dict[str, Decimal]:
        """Return total Robinhood share quantities keyed by uppercase symbol."""
        payload = self._transport.get_equity_positions(
            {"account_number": self._ensure_account_number()}
        )
        rows = _extract_rows(payload, ("positions", "results", "equity_positions"))
        quantities: dict[str, Decimal] = {}
        for row in rows:
            raw_sym = row.get("symbol")
            raw_qty = row.get("quantity")
            if not isinstance(raw_sym, str) or not raw_sym.strip() or raw_qty is None:
                continue
            qty = _parse_decimal(raw_qty, f"position_qty:{raw_sym}")
            if qty > Decimal("0"):
                sym = raw_sym.strip().upper()
                quantities[sym] = quantities.get(sym, Decimal("0")) + qty
        return quantities

    def fetch_live_quotes(
        self,
        symbols: Sequence[str],
        *,
        observed_at_utc: datetime,
    ) -> dict[str, PathAQuoteSnapshot]:
        """Fetch live Robinhood quotes in bounded batches for quote-sanity checks."""
        if not symbols:
            return {}
        obs_utc = normalize_utc(observed_at_utc, "observed_at_utc")
        clean_syms = [s.strip().upper() for s in symbols if s.strip()]
        quotes: dict[str, PathAQuoteSnapshot] = {}
        for idx in range(0, len(clean_syms), _QUOTE_BATCH_SIZE):
            batch = clean_syms[idx : idx + _QUOTE_BATCH_SIZE]
            payload = self._transport.get_equity_quotes({"symbols": batch})
            rows = _extract_rows(payload, ("quotes", "results", "equity_quotes"))
            for row in rows:
                q_row = (
                    row.get("quote") if isinstance(row.get("quote"), Mapping) else row
                )
                assert isinstance(q_row, Mapping)
                raw_sym = q_row.get("symbol") or row.get("symbol")
                if not isinstance(raw_sym, str) or not raw_sym.strip():
                    continue
                sym = raw_sym.strip().upper()
                last_raw = _select_latest_trade_price(q_row)
                if last_raw is None:
                    continue
                bid_raw = q_row.get("bid_price")
                ask_raw = q_row.get("ask_price")
                quotes[sym] = PathAQuoteSnapshot(
                    symbol=sym,
                    last_price=_parse_decimal(last_raw, f"last:{sym}"),
                    bid_price=_parse_decimal(bid_raw, f"bid:{sym}")
                    if bid_raw is not None
                    else None,
                    ask_price=_parse_decimal(ask_raw, f"ask:{sym}")
                    if ask_raw is not None
                    else None,
                    observed_at_utc=obs_utc,
                )
        return quotes

    def list_open_broker_order_ids(self) -> frozenset[str]:
        """Return currently open Robinhood equity order IDs for reconciliation."""
        payload = self._transport.get_equity_orders(
            {"account_number": self._ensure_account_number()}
        )
        rows = _extract_rows(payload, ("orders", "results", "equity_orders"))
        open_ids: set[str] = set()
        for row in rows:
            state = str(row.get("state", "")).strip().lower()
            if state not in _OPEN_ORDER_STATES:
                continue
            order_id = row.get("order_id") or row.get("id")
            if isinstance(order_id, str) and order_id.strip():
                open_ids.add(order_id.strip())
        return frozenset(open_ids)

    def submit_buy_limit(
        self,
        *,
        ref_id: str,
        symbol: str,
        quantity: Decimal,
        limit_price: Decimal,
        now_utc: datetime,
    ) -> BrokerOrderReceipt:
        """Review and submit a regular-hours GFD limit BUY order via Robinhood MCP."""
        return self._submit_limit_order(
            ref_id=ref_id,
            symbol=symbol,
            side="buy",
            quantity=quantity,
            limit_price=limit_price,
            now_utc=now_utc,
        )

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
        """Review and submit a regular-hours GFD limit SELL order via Robinhood MCP."""
        del aggressive
        return self._submit_limit_order(
            ref_id=ref_id,
            symbol=symbol,
            side="sell",
            quantity=quantity,
            limit_price=reference_price,
            now_utc=now_utc,
        )

    def _submit_limit_order(
        self,
        *,
        ref_id: str,
        symbol: str,
        side: str,
        quantity: Decimal,
        limit_price: Decimal,
        now_utc: datetime,
    ) -> BrokerOrderReceipt:
        if self._read_only or not hasattr(self._transport, "place_equity_order"):
            raise RobinhoodPathAAdapterError("READ_ONLY_TRANSPORT_FORBIDS_ORDERS")
        ts_utc = normalize_utc(now_utc, "now_utc")
        qty = _parse_decimal(quantity, "quantity")
        px = _parse_decimal(limit_price, "limit_price")
        if qty <= Decimal("0") or px <= Decimal("0"):
            raise RobinhoodPathAAdapterError("INVALID_ORDER_QTY_OR_PRICE")
        sym = symbol.strip().upper()
        acct = self._ensure_account_number()
        is_whole = qty == qty.to_integral_value()
        base_args: dict[str, object] = {
            "account_number": acct,
            "symbol": sym,
            "side": side,
            "market_hours": "regular_hours",
            "time_in_force": "gfd",
        }
        if is_whole:
            base_args["type"] = "limit"
            base_args["quantity"] = str(int(qty))
            base_args["limit_price"] = format(px, "f")
        else:
            dollar_amt = (qty * px).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
            if dollar_amt < Decimal("1.00"):
                raise RobinhoodPathAAdapterError(
                    f"FRACTIONAL_NOTIONAL_BELOW_ONE_DOLLAR:{sym}"
                )
            base_args["type"] = "market"
            base_args["dollar_amount"] = format(dollar_amt, "f")
        review_resp = _unwrap_data(self._transport.review_equity_order(base_args))  # type: ignore[union-attr]
        if review_resp.get("rejected") is True or review_resp.get("valid") is False:
            raise RobinhoodPathAAdapterError(f"ROBINHOOD_ORDER_REVIEW_REJECTED:{sym}")

        place_args = dict(base_args)
        place_args["ref_id"] = ref_id
        place_resp = _unwrap_data(self._transport.place_equity_order(place_args))  # type: ignore[union-attr]
        nested_order = place_resp.get("order")
        nested_map = nested_order if isinstance(nested_order, Mapping) else {}
        broker_order_id = (
            place_resp.get("order_id")
            or place_resp.get("id")
            or nested_map.get("id")
            or nested_map.get("order_id")
        )
        if not isinstance(broker_order_id, str) or not broker_order_id.strip():
            raise RobinhoodPathAAdapterError(f"ROBINHOOD_ORDER_ID_MISSING:{sym}")
        oid = broker_order_id.strip()
        filled_qty = qty
        fill_px = px
        if self._poll_for_fill:
            filled_qty, fill_px = self._await_order_fill(
                account_number=acct,
                broker_order_id=oid,
                symbol=sym,
                expected_qty=qty,
                fallback_price=px,
            )
        return BrokerOrderReceipt(
            broker_order_id=oid,
            ref_id=ref_id,
            symbol=sym,
            side=side.upper(),
            filled_quantity=filled_qty,
            average_fill_price=fill_px,
            recorded_at_utc=ts_utc,
        )

    def _find_order_row(
        self, account_number: str, broker_order_id: str
    ) -> Mapping[str, object] | None:
        payload = self._transport.get_equity_orders({"account_number": account_number})
        rows = _extract_rows(payload, ("orders", "results", "equity_orders"))
        for row in rows:
            nested = row.get("order")
            cand = nested if isinstance(nested, Mapping) else row
            oid = cand.get("order_id") or cand.get("id") or row.get("id")
            if isinstance(oid, str) and oid.strip() == broker_order_id:
                return cand
        return None

    def _extract_fill_fields(
        self,
        row: Mapping[str, object],
        *,
        expected_qty: Decimal,
        fallback_price: Decimal,
    ) -> tuple[str, Decimal, Decimal]:
        state = str(row.get("state") or row.get("status") or "").strip().lower()
        raw_qty = (
            row.get("cumulative_quantity")
            or row.get("filled_quantity")
            or row.get("executed_quantity")
        )
        filled_qty = (
            _parse_decimal(raw_qty, "filled_quantity")
            if raw_qty not in (None, "")
            else Decimal("0")
        )
        raw_px = (
            row.get("average_price")
            or row.get("avg_fill_price")
            or row.get("average_fill_price")
            or row.get("price")
        )
        fill_px = (
            _parse_decimal(raw_px, "average_price")
            if raw_px not in (None, "")
            else fallback_price
        )
        if state in _FILLED_ORDER_STATES and filled_qty <= Decimal("0"):
            filled_qty = expected_qty
        if fill_px <= Decimal("0"):
            fill_px = fallback_price
        return state, filled_qty, fill_px

    def _await_order_fill(
        self,
        *,
        account_number: str,
        broker_order_id: str,
        symbol: str,
        expected_qty: Decimal,
        fallback_price: Decimal,
    ) -> tuple[Decimal, Decimal]:
        """Poll get_equity_orders until filled or terminal; cancel stale on timeout."""
        max_polls = max(
            1, int(self._fill_timeout_seconds / self._fill_poll_interval_seconds) + 1
        )
        last_state = "unknown"
        last_qty = Decimal("0")
        last_px = fallback_price
        for poll_idx in range(max_polls):
            row = self._find_order_row(account_number, broker_order_id)
            if row is not None:
                last_state, last_qty, last_px = self._extract_fill_fields(
                    row,
                    expected_qty=expected_qty,
                    fallback_price=fallback_price,
                )
                if last_state in _FILLED_ORDER_STATES:
                    return last_qty, last_px
                if last_state in _TERMINAL_UNFILLED_STATES:
                    if last_qty > Decimal("0"):
                        return last_qty, last_px
                    raise RobinhoodPathAAdapterError(
                        f"ROBINHOOD_ORDER_NOT_FILLED:{symbol}:{last_state}"
                    )
            if poll_idx + 1 < max_polls:
                self._sleep_fn(self._fill_poll_interval_seconds)

        # Timed out still open: attempt cancel so zero stale limit orders linger
        try:
            self._transport.cancel_equity_order(  # type: ignore[union-attr]
                {"account_number": account_number, "order_id": broker_order_id}
            )
        except Exception:
            pass
        row = self._find_order_row(account_number, broker_order_id)
        if row is not None:
            _, last_qty, last_px = self._extract_fill_fields(
                row, expected_qty=expected_qty, fallback_price=fallback_price
            )
        if last_qty > Decimal("0"):
            return last_qty, last_px
        raise RobinhoodPathAAdapterError(
            f"ROBINHOOD_ORDER_TIMED_OUT_CANCELLED:{symbol}:{last_state}"
        )


class _Bot2CompositeRobinhoodLiveTransport:
    """Route reads to ReadTransport and orders to Bot 1's live order transport.

    Matches Bot 1's proven live Robinhood MCP architecture: read endpoints use
    ``RobinhoodCurrentReadTransport`` and equity order review/place/cancel use
    ``RobinhoodLimitOrderLiveTransport`` (which validates the current Robinhood
    MCP schema where ``account_number`` is optional in ``required``).
    """

    def __init__(
        self,
        *,
        read_transport: RobinhoodReadTransportProtocol,
        order_transport: object,
    ) -> None:
        self._read = read_transport
        self._order = order_transport

    def get_accounts(self) -> Mapping[str, object]:
        return self._read.get_accounts()

    def get_portfolio(self, arguments: Mapping[str, object]) -> Mapping[str, object]:
        return self._read.get_portfolio(arguments)

    def get_equity_positions(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]:
        return self._read.get_equity_positions(arguments)

    def get_equity_quotes(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]:
        return self._read.get_equity_quotes(arguments)

    def get_equity_orders(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]:
        return self._read.get_equity_orders(arguments)

    def discover_required_capabilities(self) -> tuple[object, ...]:
        return tuple(self._order.discover_required_capabilities())  # type: ignore[attr-defined]

    def review_equity_order(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]:
        return self._order.review_equity_order(arguments)  # type: ignore[attr-defined]

    def place_equity_order(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]:
        return self._order.place_equity_order(arguments)  # type: ignore[attr-defined]

    def cancel_equity_order(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]:
        return self._order.cancel_equity_order(arguments)  # type: ignore[attr-defined]


def build_windows_robinhood_path_a_adapter(
    *,
    live_orders_enabled: bool = False,
    account_number: str | None = None,
    redirect_uri: str = DEFAULT_ROBINHOOD_REDIRECT_URI,
    timeout_seconds: float = 120.0,
) -> RobinhoodPathAAdapter:
    """Inertly compose a Windows-OAuth-backed Robinhood Path A adapter.

    Defaults to ``RobinhoodCurrentReadTransport`` (strictly read-only, zero
    order-mutation methods). Only attaches ``RobinhoodLimitOrderLiveTransport``
    when ``live_orders_enabled=True`` is explicitly passed.
    """
    from trading_bot.robinhood_mcp.current_read_transport import (
        RobinhoodCurrentReadTransport,
    )
    from trading_bot.robinhood_mcp.windows_oauth import (
        create_windows_robinhood_oauth_factory,
    )

    oauth_factory = create_windows_robinhood_oauth_factory(
        redirect_uri=redirect_uri,
        timeout_seconds=timeout_seconds,
    )
    read_transport = RobinhoodCurrentReadTransport(oauth_factory)
    if live_orders_enabled:
        from trading_bot.portfolio_manager.supervised_robinhood_adapter import (
            RobinhoodLimitOrderLiveTransport,
        )

        order_transport = RobinhoodLimitOrderLiveTransport(oauth_factory)
        transport: RobinhoodReadTransportProtocol | RobinhoodLiveTransportProtocol = (
            _Bot2CompositeRobinhoodLiveTransport(
                read_transport=read_transport,
                order_transport=order_transport,
            )
        )
        return RobinhoodPathAAdapter(
            transport=transport,
            account_number=account_number,
            read_only=False,
            poll_for_fill=True,
        )

    return RobinhoodPathAAdapter(
        transport=read_transport,
        account_number=account_number,
        read_only=True,
    )
