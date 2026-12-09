"""Deterministic unit tests for strictly read-only live shadow capture."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from trading_bot.portfolio_manager.live_shadow_capture import (
    READ_ONLY_CAPTURE_TOOLS,
    LiveShadowCaptureError,
    RobinhoodReadOnlyShadowTransport,
    capture_live_shadow_observation_json,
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
    assert summary["orders_placed"] == 0
    assert summary["read_only"] is True
    assert summary["validated"] is True
    assert _RAW_ACCOUNT_NUMBER not in captured.out
