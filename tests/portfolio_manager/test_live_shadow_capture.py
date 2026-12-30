"""Deterministic unit tests for strictly read-only live shadow capture."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from trading_bot.domain import Symbol
from trading_bot.portfolio_manager.live_shadow_capture import (
    READ_ONLY_CAPTURE_TOOLS,
    LiveShadowCaptureError,
    RobinhoodReadOnlyShadowTransport,
    capture_live_shadow_observation_json,
    load_market_quotes_from_capture_json,
    main,
)
from trading_bot.portfolio_manager.models import AccountBinding
from trading_bot.portfolio_manager.shadow_preview import (
    _SHADOW_JSON_SCHEMA,
    ShadowObservationAttestation,
    ShadowObservationSource,
    load_shadow_observation_from_json,
)

_RAW_ACCOUNT_NUMBER = "RH-TEST-SHADOW-123456"
_ACCOUNT_FINGERPRINT = hashlib.sha256(_RAW_ACCOUNT_NUMBER.encode("utf-8")).hexdigest()


def _test_attestation(
    account_fingerprint: str = _ACCOUNT_FINGERPRINT,
) -> ShadowObservationAttestation:
    return ShadowObservationAttestation(
        account_fingerprint=account_fingerprint,
        schema_baseline_attempt_id="a" * 32,
        account_scope_attempt_id="b" * 32,
        account_scope_evidence_sha256="c" * 64,
        account_scope_receipt_sha256="d" * 64,
    )


@dataclass(frozen=True)
class _FakeToolResult:
    structured_content: Mapping[str, object]
    is_error: bool = False


class _FakeMcpClient:
    """In-memory fake MCP client with zero network calls."""

    def __init__(
        self,
        responses: dict[tuple[str, str | None], Mapping[str, object]],
        *,
        calls: list[tuple[str, dict[str, object]]],
    ) -> None:
        self._responses = responses
        self._calls = calls

    async def call_tool(
        self, name: str, arguments: dict[str, object]
    ) -> _FakeToolResult:
        self._calls.append((name, dict(arguments)))
        cursor = arguments.get("cursor")
        key = (name, cursor if isinstance(cursor, str) else None)
        if key not in self._responses:
            raise AssertionError(f"unexpected tool call: {key}")
        return _FakeToolResult(structured_content=self._responses[key], is_error=False)


def _accounts_payload(account_number: str = _RAW_ACCOUNT_NUMBER) -> dict[str, object]:
    return {
        "data": {
            "accounts": [
                {
                    "account_number": account_number,
                    "account_type": "individual",
                    "agentic_allowed": True,
                }
            ]
        }
    }


def _cash_only_portfolio_payload() -> dict[str, object]:
    return {
        "data": {
            "total_value": "1000.00",
            "cash": "1000.00",
            "equity_value": "0.00",
            "currency": "USD",
            "buying_power": {
                "buying_power": "1000.00",
                "unleveraged_buying_power": "1000.00",
                "display_currency": "USD",
            },
        }
    }


def _empty_positions_page(next_cursor: str | None = None) -> dict[str, object]:
    data: dict[str, object] = {"positions": []}
    if next_cursor is not None:
        data["next"] = next_cursor
    return {"data": data}


def _empty_orders_page(next_cursor: str | None = None) -> dict[str, object]:
    data: dict[str, object] = {"orders": []}
    if next_cursor is not None:
        data["next"] = next_cursor
    return {"data": data}


def _order_row(order_id: str, created_at: str) -> dict[str, object]:
    return {
        "agent_initiated": False,
        "average_price": None,
        "created_at": created_at,
        "cumulative_quantity": "0",
        "dollar_based_amount": None,
        "executions": [],
        "fees": "0.00",
        "id": order_id,
        "instrument_id": f"instrument-{order_id}",
        "last_transaction_at": None,
        "market_hours": "regular_hours",
        "placed_agent": "manual",
        "price": None,
        "quantity": "1",
        "ref_id": None,
        "reject_reason": None,
        "side": "buy",
        "state": "queued",
        "stop_price": None,
        "symbol": "AAPL",
        "time_in_force": "gfd",
        "trigger": "immediate",
        "type": "market",
    }


def test_same_task_session_entry_and_exit_invariant(tmp_path: Path) -> None:
    """Verify __aenter__ and __aexit__ execute on the exact same asyncio task."""
    tasks: dict[str, Any] = {}
    calls: list[tuple[str, dict[str, object]]] = []
    responses: dict[tuple[str, str | None], Mapping[str, object]] = {
        ("get_accounts", None): _accounts_payload(),
        ("get_portfolio", None): _cash_only_portfolio_payload(),
        ("get_equity_positions", None): _empty_positions_page(),
        ("get_equity_orders", None): _empty_orders_page(),
    }

    @asynccontextmanager
    async def session_factory():
        tasks["enter"] = asyncio.current_task()
        try:
            yield _FakeMcpClient(responses, calls=calls)
        finally:
            tasks["exit"] = asyncio.current_task()

    transport = RobinhoodReadOnlyShadowTransport.for_test(session_factory)
    out_file = tmp_path / "nested" / "shadow_obs.json"
    summary = capture_live_shadow_observation_json(
        output_file=out_file,
        transport=transport,
        attestation=_test_attestation(),
        observed_at=datetime(2026, 4, 20, 15, 0, 0, tzinfo=UTC),
    )

    assert tasks["enter"] is not None
    assert tasks["enter"] is tasks["exit"]
    assert summary.validated is True
    assert summary.read_only is True
    assert summary.orders_placed == 0


def test_happy_path_capture_round_trip_and_shadow_source(tmp_path: Path) -> None:
    """Verify atomic write, round-trip JSON validation, and ShadowObservationSource."""
    calls: list[tuple[str, dict[str, object]]] = []
    responses: dict[tuple[str, str | None], Mapping[str, object]] = {
        ("get_accounts", None): _accounts_payload(),
        ("get_portfolio", None): _cash_only_portfolio_payload(),
        ("get_equity_positions", None): _empty_positions_page(),
        ("get_equity_orders", None): {
            "data": {
                "orders": [
                    _order_row(
                        "11111111-1111-4111-8111-111111111111",
                        "2026-04-20T14:00:00Z",
                    )
                ]
            }
        },
    }

    @asynccontextmanager
    async def session_factory():
        yield _FakeMcpClient(responses, calls=calls)

    attestation = _test_attestation()
    transport = RobinhoodReadOnlyShadowTransport.for_test(session_factory)
    out_file = tmp_path / "live_shadow.json"
    observed_at = datetime(2026, 4, 20, 15, 30, 0, tzinfo=UTC)

    summary = capture_live_shadow_observation_json(
        output_file=out_file,
        transport=transport,
        attestation=attestation,
        observed_at=observed_at,
    )

    assert out_file.is_file()
    assert summary.schema == _SHADOW_JSON_SCHEMA
    assert summary.account_fingerprint == _ACCOUNT_FINGERPRINT
    assert summary.positions_count == 0
    assert summary.orders_count == 1
    assert summary.orders_placed == 0
    assert summary.read_only is True
    assert summary.validated is True
    assert _RAW_ACCOUNT_NUMBER not in json.dumps(summary.to_dict())

    assert dict(transport.call_counts()) == {
        "get_accounts": 1,
        "get_portfolio": 1,
        "get_equity_positions": 1,
        "get_equity_orders": 1,
        "get_equity_quotes": 0,
    }
    assert all(name in READ_ONLY_CAPTURE_TOOLS for name, _ in calls)

    binding = AccountBinding(_ACCOUNT_FINGERPRINT)
    loaded = load_shadow_observation_from_json(
        out_file, account_binding=binding, attestation=attestation
    )
    assert loaded.account_fingerprint == _ACCOUNT_FINGERPRINT
    assert len(loaded.orders) == 1

    source = ShadowObservationSource(
        account_binding=binding,
        attestation=attestation,
        observation_json_path=out_file,
    )
    observed = source.observe()
    assert observed.account_fingerprint == _ACCOUNT_FINGERPRINT
    assert len(observed.orders) == 1


def test_multipage_pagination_positions_and_orders(tmp_path: Path) -> None:
    """Verify multi-page cursor pagination for both positions and orders."""
    calls: list[tuple[str, dict[str, object]]] = []
    responses: dict[tuple[str, str | None], Mapping[str, object]] = {
        ("get_accounts", None): _accounts_payload(),
        ("get_portfolio", None): _cash_only_portfolio_payload(),
        ("get_equity_positions", None): _empty_positions_page(next_cursor="pos-p2"),
        ("get_equity_positions", "pos-p2"): _empty_positions_page(next_cursor=None),
        ("get_equity_orders", None): {
            "data": {
                "orders": [
                    _order_row(
                        "22222222-2222-4222-8222-222222222222",
                        "2026-04-20T13:00:00Z",
                    )
                ],
                "next": "ord-p2",
            }
        },
        ("get_equity_orders", "ord-p2"): {
            "data": {
                "orders": [
                    _order_row(
                        "33333333-3333-4333-8333-333333333333",
                        "2026-04-20T14:00:00Z",
                    )
                ],
                "next": None,
            }
        },
    }

    @asynccontextmanager
    async def session_factory():
        yield _FakeMcpClient(responses, calls=calls)

    transport = RobinhoodReadOnlyShadowTransport.for_test(session_factory)
    out_file = tmp_path / "paginated.json"
    summary = capture_live_shadow_observation_json(
        output_file=out_file,
        transport=transport,
        attestation=_test_attestation(),
        observed_at=datetime(2026, 4, 20, 15, 0, 0, tzinfo=UTC),
    )

    assert summary.orders_count == 2
    assert dict(transport.call_counts()) == {
        "get_accounts": 1,
        "get_portfolio": 1,
        "get_equity_positions": 2,
        "get_equity_orders": 2,
        "get_equity_quotes": 0,
    }


def test_max_pages_safety_cap_fails_closed(tmp_path: Path) -> None:
    """Verify pagination exceeding max_pages fails closed."""
    calls: list[tuple[str, dict[str, object]]] = []
    responses: dict[tuple[str, str | None], Mapping[str, object]] = {
        ("get_accounts", None): _accounts_payload(),
        ("get_portfolio", None): _cash_only_portfolio_payload(),
        ("get_equity_positions", None): _empty_positions_page(next_cursor="p2"),
        ("get_equity_positions", "p2"): _empty_positions_page(next_cursor="p3"),
    }

    @asynccontextmanager
    async def session_factory():
        yield _FakeMcpClient(responses, calls=calls)

    transport = RobinhoodReadOnlyShadowTransport.for_test(session_factory)
    with pytest.raises(LiveShadowCaptureError, match="POSITION_PAGE_LIMIT_EXCEEDED"):
        capture_live_shadow_observation_json(
            output_file=tmp_path / "capped.json",
            transport=transport,
            attestation=_test_attestation(),
            max_pages=2,
        )


def test_account_fingerprint_mismatch_fails_closed(tmp_path: Path) -> None:
    """Verify missing account fails closed with ACCOUNT_FINGERPRINT_NOT_FOUND."""
    calls: list[tuple[str, dict[str, object]]] = []
    responses: dict[tuple[str, str | None], Mapping[str, object]] = {
        ("get_accounts", None): _accounts_payload(account_number="OTHER-ACCOUNT-999"),
    }

    @asynccontextmanager
    async def session_factory():
        yield _FakeMcpClient(responses, calls=calls)

    transport = RobinhoodReadOnlyShadowTransport.for_test(session_factory)
    out_file = tmp_path / "mismatch.json"
    with pytest.raises(LiveShadowCaptureError, match="ACCOUNT_FINGERPRINT_NOT_FOUND"):
        capture_live_shadow_observation_json(
            output_file=out_file,
            transport=transport,
            attestation=_test_attestation(),
        )
    assert not out_file.exists()


@pytest.mark.parametrize(
    "forbidden_tool",
    [
        "review_equity_order",
        "place_equity_order",
        "cancel_equity_order",
        "place_option_order",
        "arbitrary_tool",
    ],
)
def test_non_allowlisted_or_mutation_tool_rejected(forbidden_tool: str) -> None:
    """Verify any non-allowlisted or mutation tool is rejected before session entry."""
    entered = False

    @asynccontextmanager
    async def session_factory():
        nonlocal entered
        entered = True
        yield _FakeMcpClient({}, calls=[])

    transport = RobinhoodReadOnlyShadowTransport.for_test(session_factory)
    with pytest.raises(LiveShadowCaptureError, match="READ_ONLY_TOOL_REJECTED"):
        transport.call_tool(forbidden_tool, {})
    assert entered is False
    assert all(count == 0 for _, count in transport.call_counts())


@pytest.mark.parametrize(
    ("argv", "expected_error"),
    [
        ([], "MISSING_EXECUTE_READ_ONLY_CAPTURE_FLAG"),
        (
            ["--owner-consent", "--output-file", "x.json"],
            "MISSING_EXECUTE_READ_ONLY_CAPTURE_FLAG",
        ),
        (
            ["--execute-read-only-capture", "--output-file", "x.json"],
            "MISSING_OWNER_CONSENT_FLAG",
        ),
        (["--execute-read-only-capture", "--owner-consent"], "MISSING_OUTPUT_FILE"),
    ],
)
def test_cli_fails_closed_without_required_flags(
    argv: list[str],
    expected_error: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify CLI fails closed when any required safety flag is missing."""
    exit_code = main(argv)
    captured = capsys.readouterr()
    assert exit_code == 2
    payload = json.loads(captured.err)
    assert payload["ok"] is False
    assert payload["error"] == expected_error
    assert payload["read_only"] is True
    assert payload["orders_placed"] == 0


def test_cli_happy_path_prints_redacted_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify CLI prints redacted JSON summary and exits 0 on valid capture."""
    calls: list[tuple[str, dict[str, object]]] = []
    responses: dict[tuple[str, str | None], Mapping[str, object]] = {
        ("get_accounts", None): _accounts_payload(),
        ("get_portfolio", None): _cash_only_portfolio_payload(),
        ("get_equity_positions", None): _empty_positions_page(),
        ("get_equity_orders", None): _empty_orders_page(),
    }

    @asynccontextmanager
    async def session_factory():
        yield _FakeMcpClient(responses, calls=calls)

    monkeypatch.setattr(
        "trading_bot.portfolio_manager.live_shadow_capture.q6_accepted_account_scope_attestation",
        _test_attestation,
    )
    out_file = tmp_path / "cli_out.json"
    exit_code = main(
        [
            "--execute-read-only-capture",
            "--owner-consent",
            "--output-file",
            str(out_file),
        ],
        transport_factory=lambda: RobinhoodReadOnlyShadowTransport.for_test(
            session_factory
        ),
    )
    captured = capsys.readouterr()
    assert exit_code == 0
    summary = json.loads(captured.out)
    assert summary["schema"] == _SHADOW_JSON_SCHEMA
    assert summary["account_fingerprint"] == _ACCOUNT_FINGERPRINT
    assert summary["positions_count"] == 0
    assert summary["orders_count"] == 0
    assert summary["quotes_count"] == 0
    assert summary["orders_placed"] == 0
    assert summary["read_only"] is True
    assert summary["validated"] is True
    assert _RAW_ACCOUNT_NUMBER not in captured.out


def _quote_entry(
    symbol: str,
    price: str,
    timestamp_iso: str,
    *,
    state: str = "active",
    has_traded: bool = True,
) -> dict[str, object]:
    return {
        "quote": {
            "symbol": symbol,
            "adjusted_previous_close": price,
            "ask_price": price,
            "bid_price": price,
            "has_traded": has_traded,
            "last_non_reg_trade_price": None,
            "last_trade_price": price,
            "previous_close": price,
            "previous_close_date": "2026-04-17",
            "state": state,
            "venue_ask_time": timestamp_iso,
            "venue_bid_time": timestamp_iso,
            "venue_last_non_reg_trade_time": None,
            "venue_last_trade_time": timestamp_iso,
        },
        "close": None,
    }


def _quotes_payload(entries: list[dict[str, object]]) -> dict[str, object]:
    return {"data": {"results": entries, "closes_error": None}}


class _SchemaAwareFakeMcpClient(_FakeMcpClient):
    """Fake MCP client that also advertises tools/list and supports per-symbol calls."""

    def __init__(
        self,
        responses: dict[tuple[str, str | None], Mapping[str, object]],
        *,
        calls: list[tuple[str, dict[str, object]]],
        tools_list: list[dict[str, object]] | None = None,
        per_symbol_quotes: dict[str, Mapping[str, object]] | None = None,
    ) -> None:
        super().__init__(responses, calls=calls)
        self._tools_list = tools_list
        self._per_symbol_quotes = per_symbol_quotes or {}

    async def list_tools(self) -> list[dict[str, object]]:
        return list(self._tools_list) if self._tools_list is not None else []

    async def call_tool(
        self, name: str, arguments: dict[str, object]
    ) -> _FakeToolResult:
        if name == "get_equity_quotes" and "symbol" in arguments:
            self._calls.append((name, dict(arguments)))
            sym = str(arguments["symbol"])
            if sym not in self._per_symbol_quotes:
                raise AssertionError(f"unexpected single-symbol quote: {sym}")
            return _FakeToolResult(
                structured_content=self._per_symbol_quotes[sym], is_error=False
            )
        return await super().call_tool(name, arguments)


def test_cash_only_capture_with_symbols_round_trip_and_loader(tmp_path: Path) -> None:
    """Verify cash-only capture writes market_quote_payloads and loads MarketQuotes."""
    calls: list[tuple[str, dict[str, object]]] = []
    quote_ts = "2026-04-20T15:29:55Z"
    responses: dict[tuple[str, str | None], Mapping[str, object]] = {
        ("get_accounts", None): _accounts_payload(),
        ("get_portfolio", None): _cash_only_portfolio_payload(),
        ("get_equity_positions", None): _empty_positions_page(),
        ("get_equity_orders", None): _empty_orders_page(),
        ("get_equity_quotes", None): _quotes_payload(
            [
                _quote_entry("SPY", "512.34", quote_ts),
                _quote_entry("QQQ", "440.10", quote_ts),
                _quote_entry("SHY", "82.15", quote_ts),
                _quote_entry("IEF", "94.50", quote_ts),
            ]
        ),
    }

    @asynccontextmanager
    async def session_factory():
        yield _FakeMcpClient(responses, calls=calls)

    attestation = _test_attestation()
    transport = RobinhoodReadOnlyShadowTransport.for_test(session_factory)
    out_file = tmp_path / "cash_only_with_quotes.json"
    observed_at = datetime(2026, 4, 20, 15, 30, 0, tzinfo=UTC)

    summary = capture_live_shadow_observation_json(
        output_file=out_file,
        transport=transport,
        attestation=attestation,
        observed_at=observed_at,
        symbols=["SPY", "QQQ", "SPY", "SHY", "IEF"],
    )

    assert summary.validated is True
    assert summary.positions_count == 0
    assert summary.quotes_count == 4
    assert dict(transport.call_counts())["get_equity_quotes"] == 1
    quote_call_args = [args for name, args in calls if name == "get_equity_quotes"]
    assert quote_call_args == [{"symbols": ["SPY", "QQQ", "SHY", "IEF"]}]

    raw_json = json.loads(out_file.read_text(encoding="utf-8"))
    assert raw_json["quote_payloads"] == []
    assert len(raw_json["market_quote_payloads"]) == 1

    quotes = load_market_quotes_from_capture_json(
        out_file, expected_symbols=["IEF", "SPY", "QQQ", "SHY"]
    )
    assert [q.symbol for q in quotes] == [
        Symbol("IEF"),
        Symbol("SPY"),
        Symbol("QQQ"),
        Symbol("SHY"),
    ]
    assert quotes[0].price == Decimal("94.50")
    assert quotes[1].price == Decimal("512.34")
    expected_quote_dt = datetime(2026, 4, 20, 15, 29, 55, tzinfo=UTC)
    assert all(q.observed_at == expected_quote_dt for q in quotes)
    assert all((observed_at - q.observed_at).total_seconds() == 5.0 for q in quotes)


def test_quote_missing_symbol_fails_closed(tmp_path: Path) -> None:
    """Verify missing requested symbol fails closed with QUOTE_MISSING:<SYM>."""
    calls: list[tuple[str, dict[str, object]]] = []
    responses: dict[tuple[str, str | None], Mapping[str, object]] = {
        ("get_accounts", None): _accounts_payload(),
        ("get_portfolio", None): _cash_only_portfolio_payload(),
        ("get_equity_positions", None): _empty_positions_page(),
        ("get_equity_orders", None): _empty_orders_page(),
        ("get_equity_quotes", None): _quotes_payload(
            [_quote_entry("SPY", "512.34", "2026-04-20T15:29:55Z")]
        ),
    }

    @asynccontextmanager
    async def session_factory():
        yield _FakeMcpClient(responses, calls=calls)

    transport = RobinhoodReadOnlyShadowTransport.for_test(session_factory)
    out_file = tmp_path / "missing_quote.json"
    with pytest.raises(LiveShadowCaptureError, match="QUOTE_MISSING:QQQ"):
        capture_live_shadow_observation_json(
            output_file=out_file,
            transport=transport,
            attestation=_test_attestation(),
            symbols=["SPY", "QQQ"],
        )
    assert not out_file.exists()


@pytest.mark.parametrize(
    ("bad_symbols", "expected_error"),
    [
        (["spy"], "SYMBOLS_INVALID"),
        ([" SPY"], "SYMBOLS_INVALID"),
        ([""], "SYMBOLS_INVALID"),
        ("SPY", "SYMBOLS_INVALID"),
        ([f"S{i}" for i in range(51)], "SYMBOLS_LIMIT_EXCEEDED"),
    ],
)
def test_invalid_symbols_rejected_before_session(
    tmp_path: Path,
    bad_symbols: Any,
    expected_error: str,
) -> None:
    """Verify invalid or oversized symbol lists fail closed before opening a session."""
    entered = False

    @asynccontextmanager
    async def session_factory():
        nonlocal entered
        entered = True
        yield _FakeMcpClient({}, calls=[])

    transport = RobinhoodReadOnlyShadowTransport.for_test(session_factory)
    with pytest.raises(LiveShadowCaptureError, match=expected_error):
        capture_live_shadow_observation_json(
            output_file=tmp_path / "bad_syms.json",
            transport=transport,
            attestation=_test_attestation(),
            symbols=bad_symbols,
        )
    assert entered is False


def test_quote_schema_mismatch_fails_closed(tmp_path: Path) -> None:
    """Verify advertised quote schema without symbols/symbol fails closed."""
    calls: list[tuple[str, dict[str, object]]] = []
    responses: dict[tuple[str, str | None], Mapping[str, object]] = {
        ("get_accounts", None): _accounts_payload(),
        ("get_portfolio", None): _cash_only_portfolio_payload(),
        ("get_equity_positions", None): _empty_positions_page(),
        ("get_equity_orders", None): _empty_orders_page(),
    }
    tools_list = [
        {
            "name": "get_equity_quotes",
            "inputSchema": {
                "type": "object",
                "properties": {"tickers": {"type": "array"}},
            },
        }
    ]

    @asynccontextmanager
    async def session_factory():
        yield _SchemaAwareFakeMcpClient(responses, calls=calls, tools_list=tools_list)

    transport = RobinhoodReadOnlyShadowTransport.for_test(session_factory)
    with pytest.raises(LiveShadowCaptureError, match="QUOTE_SCHEMA_MISMATCH"):
        capture_live_shadow_observation_json(
            output_file=tmp_path / "schema_mismatch.json",
            transport=transport,
            attestation=_test_attestation(),
            symbols=["SPY"],
        )


def test_quote_schema_single_symbol_fallback(tmp_path: Path) -> None:
    """Verify advertised singular `symbol` schema calls get_equity_quotes per symbol."""
    calls: list[tuple[str, dict[str, object]]] = []
    quote_ts = "2026-04-20T15:29:55Z"
    responses: dict[tuple[str, str | None], Mapping[str, object]] = {
        ("get_accounts", None): _accounts_payload(),
        ("get_portfolio", None): _cash_only_portfolio_payload(),
        ("get_equity_positions", None): _empty_positions_page(),
        ("get_equity_orders", None): _empty_orders_page(),
    }
    tools_list = [
        {
            "name": "get_equity_quotes",
            "inputSchema": {
                "type": "object",
                "properties": {"symbol": {"type": "string"}},
            },
        }
    ]
    per_symbol_quotes: dict[str, Mapping[str, object]] = {
        "SPY": _quotes_payload([_quote_entry("SPY", "510.00", quote_ts)]),
        "QQQ": _quotes_payload([_quote_entry("QQQ", "430.00", quote_ts)]),
    }

    @asynccontextmanager
    async def session_factory():
        yield _SchemaAwareFakeMcpClient(
            responses,
            calls=calls,
            tools_list=tools_list,
            per_symbol_quotes=per_symbol_quotes,
        )

    transport = RobinhoodReadOnlyShadowTransport.for_test(session_factory)
    out_file = tmp_path / "single_sym_quotes.json"
    summary = capture_live_shadow_observation_json(
        output_file=out_file,
        transport=transport,
        attestation=_test_attestation(),
        observed_at=datetime(2026, 4, 20, 15, 30, 0, tzinfo=UTC),
        symbols=["SPY", "QQQ"],
    )
    assert summary.quotes_count == 2
    assert dict(transport.call_counts())["get_equity_quotes"] == 2
    loaded = load_market_quotes_from_capture_json(out_file)
    assert [str(q.symbol) for q in loaded] == ["SPY", "QQQ"]


def test_load_market_quotes_fails_closed_on_duplicate_or_non_positive(
    tmp_path: Path,
) -> None:
    """Verify loader rejects duplicate symbols and non-positive quote prices."""
    quote_ts = "2026-04-20T15:29:55Z"
    dup_path = tmp_path / "dup.json"
    dup_path.write_text(
        json.dumps(
            {
                "schema": _SHADOW_JSON_SCHEMA,
                "observed_at": "2026-04-20T15:30:00Z",
                "market_quote_payloads": [
                    _quotes_payload(
                        [
                            _quote_entry("SPY", "500.00", quote_ts),
                            _quote_entry("SPY", "501.00", quote_ts),
                        ]
                    )
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(LiveShadowCaptureError, match="QUOTE_SYMBOL_DUPLICATE"):
        load_market_quotes_from_capture_json(dup_path)

    zero_path = tmp_path / "zero.json"
    zero_path.write_text(
        json.dumps(
            {
                "schema": _SHADOW_JSON_SCHEMA,
                "observed_at": "2026-04-20T15:30:00Z",
                "market_quote_payloads": [
                    _quotes_payload([_quote_entry("SPY", "0.00", quote_ts)])
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(LiveShadowCaptureError, match="QUOTE_MISSING:SPY"):
        load_market_quotes_from_capture_json(zero_path)


def test_cli_symbols_parsing_and_summary_quotes_count(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify CLI --symbols parses comma-separated tickers and reports quotes_count."""
    calls: list[tuple[str, dict[str, object]]] = []
    quote_ts = "2026-04-20T15:29:55Z"
    responses: dict[tuple[str, str | None], Mapping[str, object]] = {
        ("get_accounts", None): _accounts_payload(),
        ("get_portfolio", None): _cash_only_portfolio_payload(),
        ("get_equity_positions", None): _empty_positions_page(),
        ("get_equity_orders", None): _empty_orders_page(),
        ("get_equity_quotes", None): _quotes_payload(
            [
                _quote_entry("SPY", "512.34", quote_ts),
                _quote_entry("QQQ", "440.10", quote_ts),
                _quote_entry("SHY", "82.15", quote_ts),
                _quote_entry("IEF", "94.50", quote_ts),
            ]
        ),
    }

    @asynccontextmanager
    async def session_factory():
        yield _FakeMcpClient(responses, calls=calls)

    monkeypatch.setattr(
        "trading_bot.portfolio_manager.live_shadow_capture.q6_accepted_account_scope_attestation",
        _test_attestation,
    )
    out_file = tmp_path / "cli_quotes.json"
    exit_code = main(
        [
            "--execute-read-only-capture",
            "--owner-consent",
            "--output-file",
            str(out_file),
            "--symbols",
            "SPY,QQQ,SHY,IEF",
        ],
        transport_factory=lambda: RobinhoodReadOnlyShadowTransport.for_test(
            session_factory
        ),
    )
    captured = capsys.readouterr()
    assert exit_code == 0
    summary = json.loads(captured.out)
    assert summary["quotes_count"] == 4
    assert summary["read_only"] is True
    assert summary["orders_placed"] == 0


def test_capture_fetches_quotes_for_held_peer_bot_symbols_outside_universe(
    tmp_path: Path,
) -> None:
    """Held positions outside Bot 1's universe (e.g. Bot 2 GLD/TLT) are quoted."""
    calls: list[tuple[str, dict[str, object]]] = []
    quote_ts = "2026-04-20T15:29:55Z"
    positions_page: dict[str, object] = {
        "data": {
            "positions": [
                {
                    "symbol": "SHY",
                    "type": "long",
                    "quantity": "1.0",
                    "average_buy_price": "82.00",
                    "shares_available_for_sells": "1.0",
                },
                {
                    "symbol": "GLD",
                    "type": "long",
                    "quantity": "1.0",
                    "average_buy_price": "220.00",
                    "shares_available_for_sells": "1.0",
                },
                {
                    "symbol": "TLT",
                    "type": "long",
                    "quantity": "2.0",
                    "average_buy_price": "90.00",
                    "shares_available_for_sells": "2.0",
                },
            ]
        }
    }
    responses: dict[tuple[str, str | None], Mapping[str, object]] = {
        ("get_accounts", None): _accounts_payload(),
        ("get_portfolio", None): _cash_only_portfolio_payload(),
        ("get_equity_positions", None): positions_page,
        ("get_equity_orders", None): _empty_orders_page(),
        ("get_equity_quotes", None): _quotes_payload(
            [
                _quote_entry("SPY", "512.34", quote_ts),
                _quote_entry("SHY", "82.15", quote_ts),
                _quote_entry("GLD", "225.50", quote_ts),
                _quote_entry("TLT", "91.25", quote_ts),
            ]
        ),
    }

    @asynccontextmanager
    async def session_factory():
        yield _FakeMcpClient(responses, calls=calls)

    transport = RobinhoodReadOnlyShadowTransport.for_test(session_factory)
    out_file = tmp_path / "peer_bot_positions.json"
    summary = capture_live_shadow_observation_json(
        output_file=out_file,
        transport=transport,
        attestation=_test_attestation(),
        observed_at=datetime(2026, 4, 20, 15, 30, 0, tzinfo=UTC),
        symbols=["SPY", "SHY"],
    )
    assert summary.positions_count == 3
    # get_equity_quotes was asked for both universe symbols AND held peer symbols
    quote_calls = [args for name, args in calls if name == "get_equity_quotes"]
    assert len(quote_calls) == 1
    assert set(quote_calls[0]["symbols"]) == {"SPY", "SHY", "GLD", "TLT"}
    # Market quotes stay scoped to requested universe; position quotes cover held
    market_quotes = load_market_quotes_from_capture_json(out_file)
    assert [str(q.symbol) for q in market_quotes] == ["SPY", "SHY"]
    obs = load_shadow_observation_from_json(
        out_file,
        account_binding=AccountBinding(_test_attestation().account_fingerprint),
        attestation=_test_attestation(),
    )
    assert {str(pos.symbol) for pos in obs.positions} == {"SHY", "GLD", "TLT"}
    assert all(pos.market_value is not None for pos in obs.positions)


def test_capture_fetches_quotes_for_held_symbols_when_universe_omitted(
    tmp_path: Path,
) -> None:
    """Held positions are still quoted when caller passes symbols=None."""
    calls: list[tuple[str, dict[str, object]]] = []
    quote_ts = "2026-04-20T15:29:55Z"
    positions_page: dict[str, object] = {
        "data": {
            "positions": [
                {
                    "symbol": "GLD",
                    "type": "long",
                    "quantity": "1.0",
                    "average_buy_price": "220.00",
                    "shares_available_for_sells": "1.0",
                }
            ]
        }
    }
    responses: dict[tuple[str, str | None], Mapping[str, object]] = {
        ("get_accounts", None): _accounts_payload(),
        ("get_portfolio", None): _cash_only_portfolio_payload(),
        ("get_equity_positions", None): positions_page,
        ("get_equity_orders", None): _empty_orders_page(),
        ("get_equity_quotes", None): _quotes_payload(
            [_quote_entry("GLD", "225.50", quote_ts)]
        ),
    }

    @asynccontextmanager
    async def session_factory():
        yield _FakeMcpClient(responses, calls=calls)

    transport = RobinhoodReadOnlyShadowTransport.for_test(session_factory)
    out_file = tmp_path / "held_only.json"
    summary = capture_live_shadow_observation_json(
        output_file=out_file,
        transport=transport,
        attestation=_test_attestation(),
        observed_at=datetime(2026, 4, 20, 15, 30, 0, tzinfo=UTC),
        symbols=None,
    )
    assert summary.positions_count == 1
    assert load_market_quotes_from_capture_json(out_file) == ()
    obs = load_shadow_observation_from_json(
        out_file,
        account_binding=AccountBinding(_test_attestation().account_fingerprint),
        attestation=_test_attestation(),
    )
    assert [str(pos.symbol) for pos in obs.positions] == ["GLD"]
    assert obs.positions[0].market_value == Decimal("225.50")


def test_align_decision_clock_for_broker_skew_bounds() -> None:
    """Small broker-ahead clock skew (<=10s) aligns; >10s stays unaligned."""
    from datetime import timedelta

    from trading_bot.portfolio_manager.live_shadow_capture import (
        align_decision_clock_for_broker_skew,
    )

    local_now = datetime(2026, 12, 30, 14, 35, 42, tzinfo=UTC)
    past = local_now - timedelta(seconds=13)
    minor_ahead = local_now + timedelta(seconds=2)
    large_ahead = local_now + timedelta(seconds=30)

    # Past timestamps leave local_now unchanged.
    assert align_decision_clock_for_broker_skew(local_now, [past, None]) == local_now

    # Minor skew (+2s <= 10s) advances decision clock to broker UTC timestamp.
    assert (
        align_decision_clock_for_broker_skew(local_now, [past, minor_ahead])
        == minor_ahead
    )

    # Large future timestamp (+30s > 10s) is NOT aligned so risk fails closed.
    assert (
        align_decision_clock_for_broker_skew(local_now, [minor_ahead, large_ahead])
        == local_now
    )
