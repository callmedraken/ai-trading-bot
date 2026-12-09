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
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Final, Self, cast

from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio_manager.account_scope_observation import (
    AccountScopeObservationError,
    account_scope_next_cursor,
)
from trading_bot.portfolio_manager.models import AccountBinding
from trading_bot.portfolio_manager.shadow_preview import (
    _SHADOW_JSON_SCHEMA,
    ShadowObservationAttestation,
    ShadowPreviewError,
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

DEFAULT_REDIRECT_URI: Final[str] = "http://127.0.0.1:8765/robinhood/callback"
DEFAULT_MAX_PAGES: Final[int] = 20

READ_ONLY_CAPTURE_TOOLS: Final[frozenset[str]] = frozenset(
    {
        "get_accounts",
        "get_portfolio",
        "get_equity_positions",
        "get_equity_orders",
    }
)
_ORDERED_READ_ONLY_TOOLS: Final[tuple[str, ...]] = (
    "get_accounts",
    "get_portfolio",
    "get_equity_positions",
    "get_equity_orders",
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


def capture_live_shadow_observation_json(
    *,
    output_file: str | Path,
    transport: RobinhoodReadOnlyShadowTransport,
    attestation: ShadowObservationAttestation | None = None,
    observed_at: datetime | None = None,
    max_pages: int = DEFAULT_MAX_PAGES,
) -> LiveShadowCaptureSummary:
    """Capture a read-only live shadow observation, write atomically, and validate."""
    if not isinstance(transport, RobinhoodReadOnlyShadowTransport):
        raise TypeError("transport must be a RobinhoodReadOnlyShadowTransport")
    if not isinstance(output_file, (str, Path)) or not str(output_file).strip():
        raise LiveShadowCaptureError("OUTPUT_FILE_INVALID")
    if type(max_pages) is not int or max_pages <= 0:
        raise LiveShadowCaptureError("MAX_PAGES_INVALID")

    active_attestation = (
        q6_accepted_account_scope_attestation() if attestation is None else attestation
    )
    if not isinstance(active_attestation, ShadowObservationAttestation):
        raise LiveShadowCaptureError("ATTESTATION_INVALID")

    stamp = normalize_utc(
        datetime.now(UTC) if observed_at is None else observed_at,
        "observed_at",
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

    observed_at_iso = stamp.isoformat().replace("+00:00", "Z")
    artifact: dict[str, object] = {
        "schema": _SHADOW_JSON_SCHEMA,
        "observed_at": observed_at_iso,
        "account_fingerprint": active_attestation.account_fingerprint,
        "account_payload": account_payload,
        "portfolio_payload": portfolio_payload,
        "position_pages": position_pages,
        "order_pages": order_pages,
        "quote_payloads": [],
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

    return LiveShadowCaptureSummary(
        schema=_SHADOW_JSON_SCHEMA,
        output_file=str(out_path),
        observed_at=observed_at_iso,
        account_fingerprint=active_attestation.account_fingerprint,
        positions_count=len(observation.positions),
        orders_count=len(observation.orders),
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
    "READ_ONLY_CAPTURE_TOOLS",
    "LiveShadowCaptureError",
    "LiveShadowCaptureSummary",
    "RobinhoodReadOnlyShadowTransport",
    "capture_live_shadow_observation_json",
    "main",
]

if __name__ == "__main__":
    raise SystemExit(main())
