"""Strictly read-only live Robinhood MCP shadow observation capture.

Captures a fresh `arch152-pm-shadow-account-scope-observation/v1` JSON artifact
using only read-only Robinhood MCP tools, writes it atomically, and round-trip
validates it through `load_shadow_observation_from_json` before returning a
redacted summary.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import TracebackType
from typing import Final, Self, cast

from trading_bot.domain import Symbol
from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio_manager.account_scope_observation import (
    AccountScopeObservationError,
    account_scope_next_cursor,
    position_page_symbols,
)
from trading_bot.portfolio_manager.decision import MarketQuote
from trading_bot.portfolio_manager.models import AccountBinding
from trading_bot.portfolio_manager.shadow_preview import (
    _SHADOW_JSON_SCHEMA,
    ShadowObservationAttestation,
    ShadowPreviewError,
    _load_strict_json_object,
    _parse_iso_utc,
    load_shadow_observation_from_json,
    q6_accepted_account_scope_attestation,
)
from trading_bot.robinhood_mcp._current_session import (
    _RobinhoodSession,
    _RobinhoodSessionCleanupError,
    _RobinhoodSessionError,
    _RobinhoodSessionEventLoopError,
    _RobinhoodSessionScopeError,
    _RobinhoodSessionThreadError,
)
from trading_bot.robinhood_mcp.current_live_transport import open_robinhood_client
from trading_bot.robinhood_mcp.models import RobinhoodMcpSchemaError, RobinhoodQuoteData
from trading_bot.robinhood_mcp.parsing import parse_equity_quotes_response

DEFAULT_REDIRECT_URI: Final[str] = "http://127.0.0.1:8765/robinhood/callback"
DEFAULT_MAX_PAGES: Final[int] = 20
MAX_QUOTE_SYMBOLS: Final[int] = 50
MAX_BROKER_CLOCK_SKEW: Final[timedelta] = timedelta(seconds=10)
_QUOTE_BATCH_SIZE: Final[int] = 20
_ZERO: Final[Decimal] = Decimal("0")
_MARKET_QUOTE_SOURCE_ID: Final[str] = "robinhood_mcp:get_equity_quotes"

READ_ONLY_CAPTURE_TOOLS: Final[frozenset[str]] = frozenset(
    {
        "get_accounts",
        "get_portfolio",
        "get_equity_positions",
        "get_equity_orders",
        "get_equity_quotes",
    }
)
_ORDERED_READ_ONLY_TOOLS: Final[tuple[str, ...]] = (
    "get_accounts",
    "get_portfolio",
    "get_equity_positions",
    "get_equity_orders",
    "get_equity_quotes",
)


class LiveShadowCaptureError(RuntimeError):
    """Fixed sanitized error for read-only live shadow observation capture."""


@dataclass(frozen=True, slots=True)
class LiveShadowCaptureSummary:
    """Redacted summary of a validated read-only shadow observation capture."""

    schema: str
    output_file: str
    observed_at: str
    account_fingerprint: str
    positions_count: int
    orders_count: int
    quotes_count: int = 0
    orders_placed: int = 0
    read_only: bool = True
    validated: bool = True

    def to_dict(self) -> dict[str, object]:
        """Return a redacted JSON-serializable summary."""
        return {
            "schema": self.schema,
            "output_file": self.output_file,
            "observed_at": self.observed_at,
            "account_fingerprint": self.account_fingerprint,
            "positions_count": self.positions_count,
            "orders_count": self.orders_count,
            "quotes_count": self.quotes_count,
            "orders_placed": self.orders_placed,
            "read_only": self.read_only,
            "validated": self.validated,
        }


class RobinhoodReadOnlyShadowTransport:
    """Single-task Robinhood MCP transport restricted to read-only capture tools."""

    __slots__ = (
        "_oauth_factory",
        "_session_factory",
        "_session",
        "_counts",
    )

    def __init__(self, oauth_factory: Callable[[], object]) -> None:
        if not callable(oauth_factory):
            raise TypeError("OAuth factory must be callable")
        self._oauth_factory = oauth_factory
        self._session_factory: Callable[[], object] | None = None
        self._session = _RobinhoodSession(self._new_session)
        self._counts: dict[str, int] = dict.fromkeys(_ORDERED_READ_ONLY_TOOLS, 0)

    @classmethod
    def for_test(
        cls, session_factory: Callable[[], object]
    ) -> RobinhoodReadOnlyShadowTransport:
        """Create a deterministic test transport from a fake async session factory."""
        if not callable(session_factory):
            raise TypeError("session_factory must be callable")
        instance = cls(lambda: None)
        instance._session_factory = session_factory
        return instance

    def call_counts(self) -> tuple[tuple[str, int], ...]:
        """Return read-only tool invocation attempt counts, including failed calls."""
        return tuple(self._counts.items())

    def _new_session(self) -> AbstractAsyncContextManager[object]:
        if self._session_factory is not None:
            return cast(AbstractAsyncContextManager[object], self._session_factory())
        return open_robinhood_client(self._oauth_factory)

    def __enter__(self) -> Self:
        try:
            self._session.start()
        except _RobinhoodSessionEventLoopError:
            raise LiveShadowCaptureError("LIVE_EVENT_LOOP_REJECTED") from None
        except (_RobinhoodSessionScopeError, _RobinhoodSessionThreadError):
            raise LiveShadowCaptureError("LIVE_SESSION_REENTRY_REJECTED") from None
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        del exc, traceback
        if not self._session.in_scope:
            return False
        try:
            self._session.stop()
        except (_RobinhoodSessionCleanupError, _RobinhoodSessionError):
            if exc_type is None:
                raise LiveShadowCaptureError("LIVE_SESSION_CLEANUP_FAILED") from None
        return False

    def call_tool(
        self,
        name: str,
        arguments: Mapping[str, object] | None = None,
    ) -> Mapping[str, object]:
        """Invoke one strictly allowlisted read-only MCP tool."""
        if not isinstance(name, str) or name not in READ_ONLY_CAPTURE_TOOLS:
            raise LiveShadowCaptureError("READ_ONLY_TOOL_REJECTED")
        if arguments is not None and not isinstance(arguments, Mapping):
            raise LiveShadowCaptureError("LIVE_ARGUMENTS_INVALID")
        args_dict = dict(arguments) if arguments is not None else {}
        result = self._run_operation(
            lambda client: self._call(client, name, args_dict),
            "LIVE_REQUEST_FAILED",
        )
        if not isinstance(result, Mapping):
            raise LiveShadowCaptureError("LIVE_RESULT_INVALID")
        return result

    def get_accounts(self) -> Mapping[str, object]:
        """Read accounts via `get_accounts`."""
        return self.call_tool("get_accounts", {})

    def get_portfolio(self, account_number: str) -> Mapping[str, object]:
        """Read portfolio summary via `get_portfolio`."""
        return self.call_tool("get_portfolio", {"account_number": account_number})

    def get_equity_positions(
        self, account_number: str, *, cursor: str | None = None
    ) -> Mapping[str, object]:
        """Read one page of equity positions via `get_equity_positions`."""
        args: dict[str, object] = {"account_number": account_number}
        if cursor is not None:
            args["cursor"] = cursor
        return self.call_tool("get_equity_positions", args)

    def get_equity_orders(
        self, account_number: str, *, cursor: str | None = None
    ) -> Mapping[str, object]:
        """Read one page of equity orders via `get_equity_orders`."""
        args: dict[str, object] = {"account_number": account_number}
        if cursor is not None:
            args["cursor"] = cursor
        return self.call_tool("get_equity_orders", args)

    def get_equity_quotes(self, symbols: Sequence[str]) -> list[dict[str, object]]:
        """Read equity quotes via `get_equity_quotes` with schema validation."""
        normalized = _normalize_symbols(symbols)
        if not normalized:
            return []
        arg_name = self._resolve_quote_argument_name()
        payloads: list[dict[str, object]] = []
        if arg_name == "symbols":
            for offset in range(0, len(normalized), _QUOTE_BATCH_SIZE):
                batch = list(normalized[offset : offset + _QUOTE_BATCH_SIZE])
                payloads.append(
                    dict(self.call_tool("get_equity_quotes", {"symbols": batch}))
                )
        else:
            for sym in normalized:
                payloads.append(
                    dict(self.call_tool("get_equity_quotes", {"symbol": sym}))
                )
        return payloads

    def _resolve_quote_argument_name(self) -> str:
        result = self._run_operation(
            self._inspect_quote_schema,
            "LIVE_REQUEST_FAILED",
        )
        if result not in ("symbols", "symbol"):
            raise LiveShadowCaptureError("QUOTE_SCHEMA_MISMATCH")
        return cast(str, result)

    async def _inspect_quote_schema(self, client: object) -> str:
        list_tools = getattr(client, "list_tools", None)
        if not callable(list_tools):
            return "symbols"
        tools_result = await list_tools()
        tools = getattr(tools_result, "tools", tools_result)
        if not isinstance(tools, Sequence) or isinstance(
            tools, (str, bytes, bytearray)
        ):
            return "symbols"
        for tool in tools:
            tool_name = (
                tool.get("name")
                if isinstance(tool, Mapping)
                else getattr(tool, "name", None)
            )
            if tool_name != "get_equity_quotes":
                continue
            schema = (
                tool.get("inputSchema") or tool.get("input_schema")
                if isinstance(tool, Mapping)
                else (
                    getattr(tool, "inputSchema", None)
                    or getattr(tool, "input_schema", None)
                )
            )
            if isinstance(schema, Mapping):
                props = schema.get("properties")
                if isinstance(props, Mapping):
                    if "symbols" in props:
                        return "symbols"
                    if "symbol" in props:
                        return "symbol"
                    raise LiveShadowCaptureError("QUOTE_SCHEMA_MISMATCH")
        return "symbols"

    def _run_operation(
        self,
        operation: Callable[[object], Awaitable[object]],
        failure_code: str,
    ) -> object:
        if self._session.in_scope:
            return self._run_in_session(operation, failure_code)
        with self:
            return self._run_in_session(operation, failure_code)

    def _run_in_session(
        self,
        operation: Callable[[object], Awaitable[object]],
        failure_code: str,
    ) -> object:
        try:
            return self._session.run(operation)
        except LiveShadowCaptureError:
            raise
        except _RobinhoodSessionEventLoopError:
            raise LiveShadowCaptureError("LIVE_EVENT_LOOP_REJECTED") from None
        except _RobinhoodSessionError:
            raise LiveShadowCaptureError("LIVE_SESSION_FAILED") from None
        except Exception:
            raise LiveShadowCaptureError(failure_code) from None

    async def _call(
        self, client: object, name: str, arguments: dict[str, object]
    ) -> Mapping[str, object]:
        if name not in READ_ONLY_CAPTURE_TOOLS:
            raise LiveShadowCaptureError("READ_ONLY_TOOL_REJECTED")
        self._counts[name] += 1
        result = await client.call_tool(name, arguments)  # type: ignore[attr-defined]
        payload = getattr(result, "structured_content", None)
        if getattr(result, "is_error", None) is not False or not isinstance(
            payload, Mapping
        ):
            raise LiveShadowCaptureError("LIVE_RESULT_INVALID")
        return dict(payload)


def _select_account_number(
    account_payload: Mapping[str, object],
    expected_fingerprint: str,
) -> str:
    """Resolve the raw account_number matching expected_fingerprint in memory only."""
    data = account_payload.get("data")
    if not isinstance(data, Mapping):
        raise LiveShadowCaptureError("ACCOUNT_RESPONSE_INVALID")
    accounts = data.get("accounts")
    if not isinstance(accounts, list):
        raise LiveShadowCaptureError("ACCOUNT_COLLECTION_INVALID")

    matched: list[str] = []
    for entry in accounts:
        if not isinstance(entry, Mapping):
            continue
        raw_number = entry.get("account_number")
        if not isinstance(raw_number, str) or not raw_number:
            continue
        fp = hashlib.sha256(raw_number.encode("utf-8")).hexdigest()
        if fp == expected_fingerprint:
            matched.append(raw_number)

    if not matched:
        raise LiveShadowCaptureError("ACCOUNT_FINGERPRINT_NOT_FOUND")
    if len(matched) != 1:
        raise LiveShadowCaptureError("ACCOUNT_FINGERPRINT_AMBIGUOUS")
    return matched[0]


def _paginate_pages(
    fetch_page: Callable[[str | None], Mapping[str, object]],
    *,
    max_pages: int,
    limit_error_code: str,
) -> list[dict[str, object]]:
    pages: list[dict[str, object]] = []
    seen_cursors: set[str] = set()
    cursor: str | None = None

    for _ in range(max_pages):
        page = fetch_page(cursor)
        if not isinstance(page, Mapping):
            raise LiveShadowCaptureError("LIVE_RESULT_INVALID")
        pages.append(dict(page))
        try:
            next_cursor = account_scope_next_cursor(page, allow_missing=True)
        except AccountScopeObservationError as error:
            raise LiveShadowCaptureError(error.reason) from None
        if next_cursor is None:
            return pages
        if next_cursor in seen_cursors:
            raise LiveShadowCaptureError("CURSOR_REPEATED")
        seen_cursors.add(next_cursor)
        cursor = next_cursor

    raise LiveShadowCaptureError(limit_error_code)


def _atomic_write_json(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except OSError:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise LiveShadowCaptureError("OUTPUT_WRITE_FAILED") from None


def _normalize_symbols(symbols: Sequence[str] | None) -> tuple[str, ...]:
    """Validate uppercase ticker symbols, deduplicate in caller order, cap at 50."""
    if symbols is None:
        return ()
    if not isinstance(symbols, Sequence) or isinstance(
        symbols, (str, bytes, bytearray)
    ):
        raise LiveShadowCaptureError("SYMBOLS_INVALID")
    seen: set[str] = set()
    ordered: list[str] = []
    for raw in symbols:
        if (
            not isinstance(raw, str)
            or not raw
            or raw != raw.strip()
            or raw != raw.upper()
        ):
            raise LiveShadowCaptureError("SYMBOLS_INVALID")
        try:
            validated = str(Symbol(raw))
        except (TypeError, ValueError):
            raise LiveShadowCaptureError("SYMBOLS_INVALID") from None
        if validated != raw:
            raise LiveShadowCaptureError("SYMBOLS_INVALID")
        if validated not in seen:
            seen.add(validated)
            ordered.append(validated)
    if len(ordered) > MAX_QUOTE_SYMBOLS:
        raise LiveShadowCaptureError("SYMBOLS_LIMIT_EXCEEDED")
    return tuple(ordered)


def _parse_cli_symbols(raw: str | None) -> tuple[str, ...] | None:
    """Parse comma-separated CLI --symbols into validated uppercase tickers."""
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise LiveShadowCaptureError("SYMBOLS_INVALID")
    parts = [part.strip() for part in raw.split(",")]
    if any(not part for part in parts):
        raise LiveShadowCaptureError("SYMBOLS_INVALID")
    return _normalize_symbols(parts)


def _validate_usable_quote(
    quote: RobinhoodQuoteData,
) -> tuple[Decimal, datetime | None]:
    if quote.state != "active" or quote.has_traded is not True:
        raise LiveShadowCaptureError(f"QUOTE_MISSING:{quote.symbol}")
    try:
        price, timestamp = quote.current_trade_candidate()
    except Exception:
        raise LiveShadowCaptureError("QUOTE_RESPONSE_INVALID") from None
    if type(price) is not Decimal or not price.is_finite() or price <= _ZERO:
        raise LiveShadowCaptureError(f"QUOTE_MISSING:{quote.symbol}")
    normalized_ts = (
        normalize_utc(timestamp, "quote timestamp") if timestamp is not None else None
    )
    return price, normalized_ts


def _validate_captured_quotes(
    payloads: Sequence[Mapping[str, object]],
    requested_symbols: tuple[str, ...],
) -> dict[str, RobinhoodQuoteData]:
    """Parse and validate captured quote payloads, failing closed on missing symbols."""
    quotes_by_symbol: dict[str, RobinhoodQuoteData] = {}
    for payload in payloads:
        try:
            parsed = parse_equity_quotes_response(payload)
        except (RobinhoodMcpSchemaError, TypeError, ValueError):
            raise LiveShadowCaptureError("QUOTE_RESPONSE_INVALID") from None
        for item in parsed.results:
            if item is None or item.quote is None:
                continue
            quote = item.quote
            sym = str(quote.symbol)
            if sym in quotes_by_symbol:
                raise LiveShadowCaptureError("QUOTE_SYMBOL_DUPLICATE")
            _validate_usable_quote(quote)
            quotes_by_symbol[sym] = quote
    for sym in requested_symbols:
        if sym not in quotes_by_symbol:
            raise LiveShadowCaptureError(f"QUOTE_MISSING:{sym}")
    return quotes_by_symbol


def _filter_quote_payloads_for_symbols(
    payloads: Sequence[Mapping[str, object]],
    allowed_symbols: frozenset[str],
) -> list[dict[str, object]]:
    """Return quote payloads containing only entries for symbols in allowed_symbols."""
    if not allowed_symbols:
        return []
    filtered: list[dict[str, object]] = []
    for payload in payloads:
        data = payload.get("data")
        if not isinstance(data, Mapping):
            continue
        raw_results = data.get("results")
        if not isinstance(raw_results, list):
            continue
        kept_results: list[object] = []
        for entry in raw_results:
            if not isinstance(entry, Mapping):
                continue
            raw_quote = entry.get("quote")
            if not isinstance(raw_quote, Mapping):
                continue
            sym = raw_quote.get("symbol")
            if isinstance(sym, str) and sym in allowed_symbols:
                kept_results.append(dict(entry))
        if kept_results:
            new_data = dict(data)
            new_data["results"] = kept_results
            filtered.append({"data": new_data})
    return filtered


def align_decision_clock_for_broker_skew(
    local_now: datetime,
    timestamps: Iterable[datetime | None],
    *,
    max_skew: timedelta = MAX_BROKER_CLOCK_SKEW,
) -> datetime:
    """Align a local UTC decision clock to minor broker-server clock skew.

    Windows PC clocks commonly drift 1-3 seconds behind Robinhood's market-data
    venue timestamps. Advancing ``decision_at`` by up to ``max_skew`` (default
    10 seconds) prevents false ``STALE_PRICE`` / ``PRICE_SOURCE_CONFLICT``
    blocks without delaying order dispatch, widening limit collars, or relaxing
    staleness bounds. Any timestamp more than ``max_skew`` ahead of
    ``local_now`` is left unaligned so genuine clock corruption still fails
    closed.
    """
    base = normalize_utc(local_now, "local_now")
    latest: datetime | None = None
    for raw_ts in timestamps:
        if raw_ts is None:
            continue
        ts = normalize_utc(raw_ts, "broker_timestamp")
        if latest is None or ts > latest:
            latest = ts
    if latest is not None and latest > base and (latest - base) <= max_skew:
        return latest
    return base


def _extract_provider_quote_timestamps(
    quote_payloads: Sequence[Mapping[str, object]],
) -> tuple[datetime, ...]:
    """Extract valid provider UTC quote timestamps from raw quote payloads."""
    extracted: list[datetime] = []
    for quote_payload in quote_payloads:
        try:
            parsed = parse_equity_quotes_response(quote_payload)
        except (RobinhoodMcpSchemaError, TypeError, ValueError):
            continue
        for entry in parsed.results:
            if entry is None or entry.quote is None:
                continue
            try:
                _, provider_ts = _validate_usable_quote(entry.quote)
            except LiveShadowCaptureError:
                continue
            if provider_ts is not None:
                extracted.append(provider_ts)
    return tuple(extracted)


def load_market_quotes_from_capture_json(
    path: str | Path,
    *,
    expected_symbols: Sequence[str] | None = None,
) -> tuple[MarketQuote, ...]:
    """Load and strictly validate market quotes from a capture JSON artifact.

    Each returned `MarketQuote` uses the quote's provider UTC timestamp
    (`venue_last_trade_time` / `venue_last_non_reg_trade_time` via
    `RobinhoodQuoteData.current_trade_candidate()`), falling back to the
    capture's `observed_at` UTC timestamp only if the provider supplies no
    timestamp. Fails closed on invalid schema, missing/duplicate symbols,
    inactive/untraded quotes, or non-positive/non-finite prices.
    """
    if not isinstance(path, (str, Path)) or not str(path).strip():
        raise LiveShadowCaptureError("CAPTURE_JSON_PATH_INVALID")
    normalized_expected = (
        _normalize_symbols(expected_symbols) if expected_symbols is not None else None
    )
    try:
        payload = _load_strict_json_object(Path(path))
    except ShadowPreviewError as error:
        raise LiveShadowCaptureError(f"CAPTURE_JSON_INVALID:{error}") from None

    if payload.get("schema") != _SHADOW_JSON_SCHEMA:
        raise LiveShadowCaptureError("CAPTURE_JSON_SCHEMA_INVALID")
    try:
        capture_observed_at = _parse_iso_utc(
            payload.get("observed_at"),
            reason="OBSERVED_AT_INVALID",
        )
    except ShadowPreviewError:
        raise LiveShadowCaptureError("OBSERVED_AT_INVALID") from None

    raw_market_payloads = payload.get("market_quote_payloads", ())
    if not isinstance(raw_market_payloads, Sequence) or isinstance(
        raw_market_payloads, (str, bytes, bytearray)
    ):
        raise LiveShadowCaptureError("QUOTE_RESPONSE_INVALID")
    for item in raw_market_payloads:
        if not isinstance(item, Mapping):
            raise LiveShadowCaptureError("QUOTE_RESPONSE_INVALID")

    quotes_by_symbol: dict[str, MarketQuote] = {}
    ordered_symbols: list[str] = []
    for quote_payload in raw_market_payloads:
        try:
            parsed = parse_equity_quotes_response(quote_payload)
        except (RobinhoodMcpSchemaError, TypeError, ValueError):
            raise LiveShadowCaptureError("QUOTE_RESPONSE_INVALID") from None
        for entry in parsed.results:
            if entry is None or entry.quote is None:
                continue
            quote = entry.quote
            sym = str(quote.symbol)
            if sym in quotes_by_symbol:
                raise LiveShadowCaptureError("QUOTE_SYMBOL_DUPLICATE")
            price, provider_ts = _validate_usable_quote(quote)
            quote_observed_at = (
                provider_ts if provider_ts is not None else capture_observed_at
            )
            quotes_by_symbol[sym] = MarketQuote(
                symbol=quote.symbol,
                price=price,
                observed_at=quote_observed_at,
                source_id=_MARKET_QUOTE_SOURCE_ID,
            )
            ordered_symbols.append(sym)

    if normalized_expected is not None:
        result: list[MarketQuote] = []
        for sym in normalized_expected:
            if sym not in quotes_by_symbol:
                raise LiveShadowCaptureError(f"QUOTE_MISSING:{sym}")
            result.append(quotes_by_symbol[sym])
        return tuple(result)

    return tuple(quotes_by_symbol[sym] for sym in ordered_symbols)


def capture_live_shadow_observation_json(
    *,
    output_file: str | Path,
    transport: RobinhoodReadOnlyShadowTransport,
    attestation: ShadowObservationAttestation | None = None,
    observed_at: datetime | None = None,
    max_pages: int = DEFAULT_MAX_PAGES,
    symbols: Sequence[str] | None = None,
) -> LiveShadowCaptureSummary:
    """Capture a read-only live shadow observation, write atomically, and validate."""
    if not isinstance(transport, RobinhoodReadOnlyShadowTransport):
        raise TypeError("transport must be a RobinhoodReadOnlyShadowTransport")
    if not isinstance(output_file, (str, Path)) or not str(output_file).strip():
        raise LiveShadowCaptureError("OUTPUT_FILE_INVALID")
    if type(max_pages) is not int or max_pages <= 0:
        raise LiveShadowCaptureError("MAX_PAGES_INVALID")
    normalized_symbols = _normalize_symbols(symbols)

    active_attestation = (
        q6_accepted_account_scope_attestation() if attestation is None else attestation
    )
    if not isinstance(active_attestation, ShadowObservationAttestation):
        raise LiveShadowCaptureError("ATTESTATION_INVALID")

    stamp = (
        normalize_utc(observed_at, "observed_at") if observed_at is not None else None
    )
    out_path = Path(output_file)

    with transport:
        account_payload = dict(transport.get_accounts())
        raw_account_number = _select_account_number(
            account_payload, active_attestation.account_fingerprint
        )
        portfolio_payload = dict(transport.get_portfolio(raw_account_number))
        position_pages = _paginate_pages(
            lambda cursor: transport.get_equity_positions(
                raw_account_number, cursor=cursor
            ),
            max_pages=max_pages,
            limit_error_code="POSITION_PAGE_LIMIT_EXCEEDED",
        )
        order_pages = _paginate_pages(
            lambda cursor: transport.get_equity_orders(
                raw_account_number, cursor=cursor
            ),
            max_pages=max_pages,
            limit_error_code="ORDER_PAGE_LIMIT_EXCEEDED",
        )
        held_symbols: set[str] = set()
        for page in position_pages:
            try:
                held_symbols.update(
                    position_page_symbols(page, allow_missing_cursor=True)
                )
            except AccountScopeObservationError:
                pass
        all_quote_symbols = tuple(
            dict.fromkeys((*normalized_symbols, *sorted(held_symbols)))
        )
        all_quote_payloads: list[dict[str, object]] = []
        if all_quote_symbols:
            all_quote_payloads = transport.get_equity_quotes(all_quote_symbols)
            _validate_captured_quotes(all_quote_payloads, all_quote_symbols)

    if stamp is None:
        local_now = normalize_utc(datetime.now(UTC), "observed_at")
        stamp = align_decision_clock_for_broker_skew(
            local_now,
            _extract_provider_quote_timestamps(all_quote_payloads),
        )

    market_quote_payloads = _filter_quote_payloads_for_symbols(
        all_quote_payloads, frozenset(normalized_symbols)
    )
    position_quote_payloads = _filter_quote_payloads_for_symbols(
        all_quote_payloads, frozenset(held_symbols)
    )

    observed_at_iso = stamp.isoformat().replace("+00:00", "Z")
    artifact: dict[str, object] = {
        "schema": _SHADOW_JSON_SCHEMA,
        "observed_at": observed_at_iso,
        "account_fingerprint": active_attestation.account_fingerprint,
        "account_payload": account_payload,
        "portfolio_payload": portfolio_payload,
        "position_pages": position_pages,
        "order_pages": order_pages,
        "quote_payloads": position_quote_payloads,
        "market_quote_payloads": market_quote_payloads,
        "allow_missing_position_cursor": True,
        "allow_missing_order_cursor": True,
    }
    _atomic_write_json(out_path, artifact)

    try:
        observation = load_shadow_observation_from_json(
            out_path,
            account_binding=AccountBinding(active_attestation.account_fingerprint),
            attestation=active_attestation,
        )
    except ShadowPreviewError as error:
        raise LiveShadowCaptureError(f"SHADOW_VALIDATION_FAILED:{error}") from None

    if normalized_symbols:
        load_market_quotes_from_capture_json(
            out_path, expected_symbols=normalized_symbols
        )

    return LiveShadowCaptureSummary(
        schema=_SHADOW_JSON_SCHEMA,
        output_file=str(out_path),
        observed_at=observed_at_iso,
        account_fingerprint=active_attestation.account_fingerprint,
        positions_count=len(observation.positions),
        orders_count=len(observation.orders),
        quotes_count=len(normalized_symbols),
        orders_placed=0,
        read_only=True,
        validated=True,
    )


def _build_default_windows_transport(
    *,
    redirect_uri: str = DEFAULT_REDIRECT_URI,
    timeout_seconds: float = 120.0,
) -> RobinhoodReadOnlyShadowTransport:
    from trading_bot.robinhood_mcp.windows_oauth import (
        create_windows_robinhood_oauth_factory,
    )

    oauth_factory = create_windows_robinhood_oauth_factory(
        redirect_uri=redirect_uri,
        timeout_seconds=timeout_seconds,
    )
    return RobinhoodReadOnlyShadowTransport(oauth_factory)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m trading_bot.portfolio_manager.live_shadow_capture",
        description=(
            "Capture a strictly read-only live Robinhood MCP shadow observation "
            "JSON artifact and round-trip validate it."
        ),
    )
    parser.add_argument(
        "--execute-read-only-capture",
        action="store_true",
        default=False,
        help="Required explicit flag authorizing a read-only live MCP capture.",
    )
    parser.add_argument(
        "--owner-consent",
        action="store_true",
        default=False,
        help="Required explicit owner consent flag for live read-only capture.",
    )
    parser.add_argument(
        "--output-file",
        type=str,
        default=None,
        help="Required destination path for the shadow observation JSON artifact.",
    )
    parser.add_argument(
        "--symbols",
        type=str,
        default=None,
        help=(
            "Optional comma-separated uppercase tickers for live quote capture "
            "(e.g. SPY,QQQ,SHY,IEF)."
        ),
    )
    parser.add_argument(
        "--redirect-uri",
        type=str,
        default=DEFAULT_REDIRECT_URI,
        help=f"Loopback OAuth redirect URI (default: {DEFAULT_REDIRECT_URI}).",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=120.0,
        help="OAuth loopback callback timeout in seconds (default: 120.0).",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    transport_factory: Callable[[], RobinhoodReadOnlyShadowTransport] | None = None,
) -> int:
    """CLI entrypoint for strictly read-only live shadow observation capture."""
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if not args.execute_read_only_capture:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "MISSING_EXECUTE_READ_ONLY_CAPTURE_FLAG",
                    "read_only": True,
                    "orders_placed": 0,
                }
            ),
            file=sys.stderr,
        )
        return 2
    if not args.owner_consent:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "MISSING_OWNER_CONSENT_FLAG",
                    "read_only": True,
                    "orders_placed": 0,
                }
            ),
            file=sys.stderr,
        )
        return 2
    if not isinstance(args.output_file, str) or not args.output_file.strip():
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "MISSING_OUTPUT_FILE",
                    "read_only": True,
                    "orders_placed": 0,
                }
            ),
            file=sys.stderr,
        )
        return 2

    try:
        parsed_symbols = _parse_cli_symbols(args.symbols)
        transport = (
            _build_default_windows_transport(
                redirect_uri=args.redirect_uri,
                timeout_seconds=args.timeout_seconds,
            )
            if transport_factory is None
            else transport_factory()
        )
        summary = capture_live_shadow_observation_json(
            output_file=args.output_file,
            transport=transport,
            symbols=parsed_symbols,
        )
    except LiveShadowCaptureError as error:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": str(error),
                    "read_only": True,
                    "orders_placed": 0,
                }
            ),
            file=sys.stderr,
        )
        return 1

    print(json.dumps(summary.to_dict(), indent=2, sort_keys=True))
    return 0


__all__ = [
    "DEFAULT_MAX_PAGES",
    "DEFAULT_REDIRECT_URI",
    "MAX_BROKER_CLOCK_SKEW",
    "MAX_QUOTE_SYMBOLS",
    "READ_ONLY_CAPTURE_TOOLS",
    "LiveShadowCaptureError",
    "LiveShadowCaptureSummary",
    "RobinhoodReadOnlyShadowTransport",
    "align_decision_clock_for_broker_skew",
    "capture_live_shadow_observation_json",
    "load_market_quotes_from_capture_json",
    "main",
]

if __name__ == "__main__":
    raise SystemExit(main())
