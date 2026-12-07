"""Private, one-shot bootstrap for the contained PM metadata worker.

The module is inert when imported.  The Windows parent launches it by absolute
interpreter and script paths with a two-handle inheritance allowlist.
"""

from __future__ import annotations

import asyncio
import ctypes
import hashlib
import json
import logging
import os
import sys
import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

_ARGUMENTS: Final = {
    "--request-handle",
    "--reply-handle",
    "--source-root",
    "--entry-sha256",
    "--executable-sha256",
    "--runtime-fingerprint",
    "--launcher-executable",
    "--python-version",
    "--deadline-monotonic-ns",
    "--loopback-redirect-uri",
    "--trusted-import-root",
}
_FLAG_ARGUMENTS: Final = {
    "--no-loopback-listener",
    "--stage2-metadata-operation",
    "--account-scope-operation",
}
_REQUIRED_ARGUMENTS = _ARGUMENTS - {"--trusted-import-root", "--loopback-redirect-uri"}
_CHILD_IO_QUARANTINE: list[tuple[object, ...]] = []
_STAGE2_ALLOWED_THIRD_PARTY: Final = frozenset(
    {
        "_cffi_backend",
        "_win32sysloader",
        "annotated_types",
        "anyio",
        "attr",
        "attrs",
        "click",
        "cryptography",
        "h11",
        "httpcore2",
        "httpx2",
        "idna",
        "jsonschema",
        "jsonschema_specifications",
        "jwt",
        "mcp",
        "mcp_types",
        "opentelemetry",
        "pydantic",
        "pydantic_core",
        "python_multipart",
        "pywin32_system32",
        "pywintypes",
        "referencing",
        "rpds",
        "sse_starlette",
        "starlette",
        "truststore",
        "typing_extensions",
        "typing_inspection",
        "tzdata",
        "uvicorn",
        "win32api",
        "win32con",
        "win32file",
        "win32job",
        "win32process",
    }
)


class _WorkerEntryError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class _ValidatedRuntimeIdentity:
    source_root: str
    trusted_import_roots: tuple[str, ...]
    runtime_fingerprint: str
    entry_sha256: str
    executable_sha256: str


def build_stage2_metadata_worker_operation(
    *,
    storage_factory=None,
    session_opener=None,
    last_written_reader=None,
    now_utc=None,
    monotonic_ns=time.monotonic_ns,
):
    """Build the reservation-bound Stage 2 callback-free metadata operation.

    Connects reviewed WindowsOAuthStorage -> Stage2TokenOnlyAuth (refresh
    disabled) -> open_guarded_robinhood_client -> run_pm2a_metadata_worker_operation
    in callback-free mode (loopback_redirect_uri=None).
    """

    def _operation(reservation, deadline_monotonic_ns, source_witness):
        from trading_bot.portfolio_manager.metadata_observation import (
            run_pm2a_metadata_worker_operation,
        )
        from trading_bot.portfolio_manager.windows_metadata_transport import (
            MetadataCredentialRejected,
            Stage2TokenOnlyAuth,
            open_guarded_robinhood_client,
        )
        from trading_bot.robinhood_mcp.windows_oauth import (
            WindowsOAuthStorage,
            WindowsOAuthStorageError,
        )

        def _oauth_factory():
            try:
                storage = (
                    WindowsOAuthStorage()
                    if storage_factory is None
                    else storage_factory()
                )
            except (WindowsOAuthStorageError, OSError):
                raise MetadataCredentialRejected(
                    "stage 2 credential store unavailable"
                ) from None
            return Stage2TokenOnlyAuth(
                storage,
                last_written_reader=last_written_reader,
                now_utc=now_utc,
            )

        opener = (
            open_guarded_robinhood_client if session_opener is None else session_opener
        )
        return run_pm2a_metadata_worker_operation(
            reservation,
            deadline_monotonic_ns,
            loopback_redirect_uri=None,
            source_witness=source_witness,
            oauth_factory=_oauth_factory,
            session_opener=opener,
            monotonic_ns=monotonic_ns,
        )

    return _operation


def build_account_scope_worker_operation(
    *,
    storage_factory=None,
    session_opener=None,
    last_written_reader=None,
    now_utc=None,
    monotonic_ns=time.monotonic_ns,
):
    """Build the isolated selected-account read-only worker operation."""

    def _operation(reservation, deadline_monotonic_ns, source_witness):
        from trading_bot.portfolio_manager.account_scope_observation import (
            AccountScopeObservationError,
            account_scope_next_cursor,
            observe_account_scope,
            position_page_symbols,
            select_account,
        )
        from trading_bot.portfolio_manager.qualification_attempt import (
            PMAccountScopeAttemptOutcome,
            PMAccountScopeAttemptReservation,
            account_scope_schema_facts_compatible,
            account_scope_schema_fingerprints_match,
        )
        from trading_bot.portfolio_manager.windows_metadata_transport import (
            AccountScopeTransportRejected,
            AccountScopeWireGuard,
            Stage2TokenOnlyAuth,
            open_account_scope_robinhood_client,
        )
        from trading_bot.portfolio_manager.windows_metadata_worker import (
            _valid_account_scope_worker_source_witness,
        )
        from trading_bot.robinhood_mcp.current_read_schema_qualification import (
            SchemaQualificationStatus,
            qualify_current_read_schemas,
        )
        from trading_bot.robinhood_mcp.windows_oauth import (
            WindowsOAuthStorage,
            WindowsOAuthStorageError,
        )

        try:
            operation_now = monotonic_ns()
        except Exception:
            operation_now = None
        if (
            type(reservation) is not PMAccountScopeAttemptReservation
            or not _valid_account_scope_worker_source_witness(
                reservation, source_witness
            )
            or source_witness.deadline_monotonic_ns != deadline_monotonic_ns
            or type(operation_now) is not int
            or operation_now < 0
            or operation_now >= deadline_monotonic_ns
        ):
            return _empty_account_scope_outcome(
                PMAccountScopeAttemptOutcome,
                status="AMBIGUOUS",
                reason=(
                    "ACCOUNT_SCOPE_DEADLINE_EXCEEDED"
                    if type(operation_now) is int
                    and operation_now >= deadline_monotonic_ns
                    else "WORKER_RESULT_INVALID"
                ),
                source_stable=False,
            )

        guard = AccountScopeWireGuard(
            deadline_monotonic_ns=deadline_monotonic_ns,
            monotonic_ns=monotonic_ns,
        )
        account_summary = [0, 0]
        opener = (
            open_account_scope_robinhood_client
            if session_opener is None
            else session_opener
        )
        previous_disable = logging.root.manager.disable
        logging.disable(logging.CRITICAL)
        try:
            storage = (
                WindowsOAuthStorage() if storage_factory is None else storage_factory()
            )
            oauth = Stage2TokenOnlyAuth(
                storage,
                last_written_reader=last_written_reader,
                now_utc=now_utc,
            )
            outcome = asyncio.run(
                _observe_account_scope_session(
                    oauth,
                    opener,
                    guard,
                    reservation.selected_account_fingerprint,
                    deadline_monotonic_ns,
                    monotonic_ns,
                    now_utc,
                    SchemaQualificationStatus,
                    qualify_current_read_schemas,
                    account_scope_schema_fingerprints_match,
                    account_scope_schema_facts_compatible,
                    observe_account_scope,
                    AccountScopeObservationError,
                    AccountScopeTransportRejected,
                    select_account,
                    account_scope_next_cursor,
                    position_page_symbols,
                    PMAccountScopeAttemptOutcome,
                    account_summary,
                )
            )
            return outcome
        except (WindowsOAuthStorageError, OSError):
            guard.fail("ACCOUNT_SCOPE_CREDENTIAL_REJECTED")
            outcome = _empty_account_scope_outcome(
                PMAccountScopeAttemptOutcome,
                status="AMBIGUOUS",
                reason="ACCOUNT_SCOPE_CREDENTIAL_REJECTED",
                source_stable=True,
            )
            return _with_account_scope_guard_counts(outcome, guard)
        except Exception:
            reason = guard.failure_reason or "ACCOUNT_SCOPE_SESSION_FAILED"
            outcome = _empty_account_scope_outcome(
                PMAccountScopeAttemptOutcome,
                status="AMBIGUOUS",
                reason=reason,
                source_stable=True,
            )
            return _with_account_scope_guard_counts(outcome, guard)
        finally:
            logging.disable(previous_disable)

    return _operation


async def _observe_account_scope_session(
    oauth,
    session_opener,
    guard,
    selected_account_fingerprint,
    deadline_monotonic_ns,
    monotonic_ns,
    now_utc,
    schema_status_type,
    qualify_schemas,
    fingerprints_match,
    facts_compatible,
    observe,
    observation_error_type,
    transport_error_type,
    select_account_fn,
    next_cursor_fn,
    position_symbols_fn,
    outcome_type,
    account_summary,
):
    from collections.abc import Mapping

    schema_result = None
    raw_tools: dict[str, object] = {}
    account_result = None
    schema_matched = False
    schema_fingerprint_matched = False
    failure_status = "AMBIGUOUS"
    failure_reason = "ACCOUNT_SCOPE_SESSION_FAILED"
    quote_batch_size = 20
    try:
        async with session_opener(oauth, guard) as client:
            list_tools = getattr(client, "list_tools", None)
            call_tool = getattr(client, "call_tool", None)
            if not callable(list_tools) or not callable(call_tool):
                raise transport_error_type("ACCOUNT_SCOPE_SESSION_FAILED")

            async def _list_tools(*, cursor=None):
                timeout_seconds = guard.bounded_list_call(cursor)
                try:
                    async with asyncio.timeout(timeout_seconds):
                        page = (
                            list_tools(cursor=cursor)
                            if cursor is not None
                            else list_tools()
                        )
                        if hasattr(page, "__await__"):
                            page = await page
                except TimeoutError:
                    guard.fail(
                        "ACCOUNT_SCOPE_SESSION_FAILED",
                        stage="RESPONSE_BODY_READ",
                        detail="RESPONSE_TIMEOUT",
                    )
                    raise transport_error_type("ACCOUNT_SCOPE_SESSION_FAILED") from None
                entries = _account_scope_field(page, "tools")
                if isinstance(entries, (list, tuple)):
                    for entry in entries:
                        name = _account_scope_field(entry, "name")
                        if type(name) is str and name in {
                            "get_accounts",
                            "get_portfolio",
                            "get_equity_positions",
                            "get_equity_orders",
                            "get_equity_quotes",
                        }:
                            if name in raw_tools:
                                raw_tools[name] = None
                            else:
                                raw_tools[name] = entry
                return page

            schema_result = await qualify_schemas(_list_tools)
            schema_fingerprint_matched = (
                schema_result.status is schema_status_type.COMPLETE
                and fingerprints_match(schema_result)
            )
            schema_shape_compatible = (
                schema_result.status is schema_status_type.COMPLETE
                and facts_compatible(schema_result)
                and _account_scope_raw_schema_facts(raw_tools)
            )
            schema_matched = schema_fingerprint_matched and schema_shape_compatible
            if schema_result.status is schema_status_type.MALFORMED:
                failure_status = "SCHEMA_MALFORMED"
                failure_reason = "PROVIDER_SCHEMA_MALFORMED"
            elif schema_result.status is schema_status_type.INCOMPLETE:
                failure_status = "SCHEMA_INCOMPLETE"
                failure_reason = "PROVIDER_SCHEMA_INCOMPLETE"
            elif not schema_fingerprint_matched:
                failure_status = "SCHEMA_MISMATCH"
                failure_reason = "APPROVED_SCHEMA_FINGERPRINT_MISMATCH"
            elif not schema_shape_compatible:
                failure_status = "SCHEMA_MISMATCH"
                failure_reason = "ACCOUNT_SCOPE_SCHEMA_INCOMPATIBLE"
            else:
                quote_batch_size = _account_scope_quote_batch_size(raw_tools)
                guard.enable_read_tools(quote_batch_size=quote_batch_size)

                async def _call_tool(name, arguments):
                    timeout_seconds = guard.reserve_tool_call(name, arguments)
                    try:
                        async with asyncio.timeout(timeout_seconds):
                            result = call_tool(name, arguments=dict(arguments))
                            if hasattr(result, "__await__"):
                                result = await result
                    except TimeoutError:
                        guard.fail(
                            "ACCOUNT_SCOPE_SESSION_FAILED",
                            stage="RESPONSE_BODY_READ",
                            detail="RESPONSE_TIMEOUT",
                        )
                        raise transport_error_type(
                            "ACCOUNT_SCOPE_SESSION_FAILED"
                        ) from None
                    payload = _account_scope_field(result, "structured_content")
                    if payload is None:
                        payload = _account_scope_field(result, "structuredContent")
                    if not isinstance(payload, Mapping):
                        raise transport_error_type(
                            "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED"
                        )
                    next_cursor = None
                    symbols = ()
                    record_count = 0
                    if name in {"get_equity_positions", "get_equity_orders"}:
                        data = payload.get("data")
                        raw_next = (
                            data["next"]
                            if isinstance(data, Mapping) and "next" in data
                            else _MISSING_ACCOUNT_SCOPE_VALUE
                        )
                        allow_missing = _account_scope_cursor_omission_allowed(
                            raw_tools[name]
                        )
                        if raw_next is _MISSING_ACCOUNT_SCOPE_VALUE:
                            if not allow_missing:
                                raise observation_error_type("CURSOR_FIELD_MISSING")
                        elif not _account_scope_cursor_value_allowed(
                            raw_tools[name], raw_next
                        ):
                            raise observation_error_type("CURSOR_INVALID")
                        next_cursor = next_cursor_fn(
                            payload, allow_missing=allow_missing
                        )
                    if name == "get_equity_positions":
                        symbols = position_symbols_fn(
                            payload,
                            allow_missing_cursor=_account_scope_cursor_omission_allowed(
                                raw_tools[name]
                            ),
                        )
                        record_count = len(symbols)
                    elif name == "get_equity_orders":
                        root = payload.get("data")
                        rows = root.get("orders") if isinstance(root, Mapping) else None
                        if not isinstance(rows, list):
                            raise observation_error_type("ORDER_COLLECTION_INVALID")
                        record_count = len(rows)
                    guard.complete_tool_call(
                        name,
                        arguments,
                        payload,
                        next_cursor=next_cursor,
                        position_symbols=symbols,
                        record_count=record_count,
                    )
                    if name == "get_accounts":
                        raw_account_number, _count, _eligible = select_account_fn(
                            payload, selected_account_fingerprint
                        )
                        account_summary[:] = [_count, _eligible]
                        guard.bind_selected_account(raw_account_number)
                    return payload

                try:
                    now_fn = datetime.now if now_utc is None else now_utc
                    account_result = await observe(
                        _call_tool,
                        selected_account_fingerprint=selected_account_fingerprint,
                        quote_batch_size=quote_batch_size,
                        now_utc=lambda: now_fn(UTC) if now_utc is None else now_fn(),
                        allow_missing_position_cursor=(
                            _account_scope_cursor_omission_allowed(
                                raw_tools["get_equity_positions"]
                            )
                        ),
                        allow_missing_order_cursor=(
                            _account_scope_cursor_omission_allowed(
                                raw_tools["get_equity_orders"]
                            )
                        ),
                    )
                    failure_status = "CAPTURED_FOR_REVIEW"
                    failure_reason = "ACCOUNT_SCOPE_OBSERVATION_COMPLETE"
                except observation_error_type as error:
                    failure_status = "AMBIGUOUS"
                    failure_reason = error.reason
                except transport_error_type as error:
                    failure_status = "AMBIGUOUS"
                    failure_reason = error.reason
    except transport_error_type as error:
        failure_status = "AMBIGUOUS"
        failure_reason = error.reason
    except Exception:
        failure_status = "AMBIGUOUS"
        failure_reason = guard.failure_reason or "ACCOUNT_SCOPE_SESSION_FAILED"

    try:
        final_now = monotonic_ns()
    except Exception:
        final_now = None
    if (
        type(final_now) is not int
        or final_now < 0
        or final_now >= deadline_monotonic_ns
    ):
        failure_status = "AMBIGUOUS"
        failure_reason = "ACCOUNT_SCOPE_DEADLINE_EXCEEDED"
    if guard.failure_reason is not None:
        failure_status = "AMBIGUOUS"
        failure_reason = guard.failure_reason
    outcome = _empty_account_scope_outcome(
        outcome_type,
        status=failure_status,
        reason=failure_reason,
        source_stable=True,
        schema_result=schema_result,
        schema_matched=schema_matched,
        observation=account_result,
        account_summary=account_summary,
    )
    return _with_account_scope_guard_counts(outcome, guard)


def _account_scope_field(value, name):
    if isinstance(value, dict):
        aliases = {
            "structured_content": "structuredContent",
            "input_schema": "inputSchema",
            "output_schema": "outputSchema",
            "next_cursor": "nextCursor",
        }
        for key in (name, aliases.get(name)):
            if key is not None and key in value:
                return value[key]
        return None
    return getattr(value, name, None)


_MISSING_ACCOUNT_SCOPE_VALUE = object()


def _account_scope_cursor_terminal_sentinels_from_schema(
    schema: object,
) -> tuple[bool, bool] | None:
    if not isinstance(schema, dict):
        return None
    if "pattern" in schema or "format" in schema:
        return None
    raw_types = schema.get("type")
    if type(raw_types) is str:
        types = {raw_types}
    elif (
        type(raw_types) is list
        and raw_types
        and all(type(item) is str for item in raw_types)
        and len(set(raw_types)) == len(raw_types)
    ):
        types = set(raw_types)
    else:
        return None
    if not types.issubset({"string", "null"}) or "string" not in types:
        return None
    minimum = schema.get("minLength", 0)
    maximum = schema.get("maxLength")
    if (
        type(minimum) is not int
        or minimum < 0
        or (maximum is not None and (type(maximum) is not int or maximum < minimum))
    ):
        return None
    enum = schema.get("enum")
    if enum is not None and type(enum) is not list:
        return None
    has_const = "const" in schema
    const = schema.get("const")
    null_allowed = "null" in types and (
        enum is None or any(item is None for item in enum)
    )
    empty_allowed = (
        minimum == 0
        and "string" in types
        and (enum is None or any(item == "" and type(item) is str for item in enum))
        and (not has_const or (type(const) is str and const == ""))
    )
    if has_const and const is None:
        empty_allowed = False
        null_allowed = "null" in types and (enum is None or const in enum)
    elif has_const and type(const) is str:
        null_allowed = False
        empty_allowed = minimum == 0 and const == "" and (enum is None or const in enum)
    elif has_const:
        return None
    if not null_allowed and not empty_allowed:
        return None
    return null_allowed, empty_allowed


def _account_scope_cursor_omission_allowed(tool) -> bool:
    """Return True only when a closed outputSchema makes data.next optional."""
    output = _account_scope_field(tool, "output_schema")
    if not isinstance(output, dict) or output.get("additionalProperties") is not False:
        return False
    output_properties = output.get("properties")
    data = (
        output_properties.get("data") if isinstance(output_properties, dict) else None
    )
    if not isinstance(data, dict) or data.get("additionalProperties") is not False:
        return False
    data_properties = data.get("properties")
    if not isinstance(data_properties, dict) or "next" not in data_properties:
        return False
    required = data.get("required")
    if required is None:
        return True
    if not isinstance(required, list) or not all(
        type(item) is str for item in required
    ):
        return False
    return "next" not in required


def _account_scope_cursor_value_allowed(tool, value: object) -> bool:
    if value is _MISSING_ACCOUNT_SCOPE_VALUE:
        return _account_scope_cursor_omission_allowed(tool)
    output = _account_scope_field(tool, "output_schema")
    output_properties = output.get("properties") if isinstance(output, dict) else None
    data = (
        output_properties.get("data") if isinstance(output_properties, dict) else None
    )
    data_properties = data.get("properties") if isinstance(data, dict) else None
    cursor_schema = (
        data_properties.get("next") if isinstance(data_properties, dict) else None
    )
    sentinels = _account_scope_cursor_terminal_sentinels_from_schema(cursor_schema)
    if sentinels is None:
        return False
    if value is None:
        return sentinels[0]
    if type(value) is not str:
        return False
    minimum = cursor_schema.get("minLength", 0)
    maximum = cursor_schema.get("maxLength")
    if (
        len(value) < minimum
        or (maximum is not None and len(value) > maximum)
        or len(value.encode("utf-8")) > 4096
    ):
        return False
    enum = cursor_schema.get("enum")
    if enum is not None and value not in enum:
        return False
    if "const" in cursor_schema and cursor_schema["const"] != value:
        return False
    return True


def _account_scope_cursor_continuation_possible(schema: object) -> bool:
    if not isinstance(schema, dict):
        return False
    enum = schema.get("enum")
    minimum = schema.get("minLength", 0)
    maximum = schema.get("maxLength")
    if enum is not None:
        return type(enum) is list and any(
            type(value) is str
            and value != ""
            and len(value) >= minimum
            and (maximum is None or len(value) <= maximum)
            for value in enum
        )
    if "const" in schema:
        return type(schema["const"]) is str and schema["const"] != ""
    return maximum is None or maximum >= 1


def _account_scope_raw_schema_facts(tools):
    from collections.abc import Mapping

    if set(tools) != {
        "get_accounts",
        "get_portfolio",
        "get_equity_positions",
        "get_equity_orders",
        "get_equity_quotes",
    } or any(tool is None for tool in tools.values()):
        return False

    def input_schema(name):
        value = _account_scope_field(tools[name], "input_schema")
        return value if isinstance(value, Mapping) else None

    def output_schema(name):
        value = _account_scope_field(tools[name], "output_schema")
        return value if isinstance(value, Mapping) else None

    def type_set(node):
        raw = node.get("type") if isinstance(node, Mapping) else None
        if isinstance(raw, str):
            return {raw}
        if (
            isinstance(raw, list)
            and raw
            and all(type(item) is str for item in raw)
            and len(set(raw)) == len(raw)
        ):
            return set(raw)
        return set()

    def object_properties(node, *, allow_null=False):
        allowed = {"object", "null"} if allow_null else {"object"}
        props = node.get("properties") if isinstance(node, Mapping) else None
        return (
            isinstance(props, Mapping)
            and "object" in type_set(node)
            and type_set(node).issubset(allowed)
            and node.get("additionalProperties") is False
        )

    def field(node, name, accepted, *, optional=False, allow_null=False):
        props = node.get("properties") if isinstance(node, Mapping) else None
        value = props.get(name) if isinstance(props, Mapping) else None
        if value is None:
            return optional
        types = type_set(value)
        allowed = set(accepted)
        if allow_null:
            allowed.add("null")
        return bool(types & set(accepted)) and types.issubset(allowed)

    def array_items(node, name):
        props = node.get("properties") if isinstance(node, Mapping) else None
        schema = props.get(name) if isinstance(props, Mapping) else None
        types = type_set(schema)
        if "array" not in types or not types.issubset({"array", "null"}):
            return None
        items = schema.get("items") if isinstance(schema, Mapping) else None
        if not object_properties(items, allow_null=True):
            return None
        return items

    def page_cursor(data):
        props = data.get("properties")
        if not isinstance(props, Mapping):
            return False
        cursor = props.get("next")
        types = type_set(cursor)
        if (
            not cursor
            or "string" not in types
            or not types.issubset({"string", "null"})
        ):
            return False
        if _account_scope_cursor_terminal_sentinels_from_schema(
            cursor
        ) is None or not _account_scope_cursor_continuation_possible(cursor):
            return False
        return True

    def data_object(name):
        output = output_schema(name)
        if not object_properties(output):
            return None
        data = output["properties"].get("data")
        return data if object_properties(data) else None

    accounts_data = data_object("get_accounts")
    accounts = None if accounts_data is None else array_items(accounts_data, "accounts")
    if (
        accounts_data is None
        or accounts is None
        or not field(accounts, "account_number", {"string"})
        or not field(accounts, "agentic_allowed", {"boolean"})
    ):
        return False

    portfolio_data = data_object("get_portfolio")
    if portfolio_data is None or not field(
        portfolio_data, "account_number", {"string"}, optional=True, allow_null=True
    ):
        return False
    for name in ("currency", "total_value", "cash", "equity_value"):
        accepted = {"string"} if name != "currency" else {"string"}
        if not field(
            portfolio_data,
            name,
            accepted,
            optional=True,
            allow_null=True,
        ):
            return False
    portfolio_props = portfolio_data.get("properties")
    power = (
        portfolio_props.get("buying_power")
        if isinstance(portfolio_props, Mapping)
        else None
    )
    if power is not None:
        if not object_properties(power, allow_null=True):
            return False
        for name in ("display_currency", "buying_power", "unleveraged_buying_power"):
            if not field(power, name, {"string"}, optional=True, allow_null=True):
                return False

    positions_data = data_object("get_equity_positions")
    orders_data = data_object("get_equity_orders")
    for data, row_name in (
        (positions_data, "positions"),
        (orders_data, "orders"),
    ):
        if (
            data is None
            or not page_cursor(data)
            or not field(
                data, "account_number", {"string"}, optional=True, allow_null=True
            )
        ):
            return False
        items = array_items(data, row_name)
        if items is None:
            return False
        if not field(
            items, "account_number", {"string"}, optional=True, allow_null=True
        ):
            return False
        if row_name == "positions":
            required = {
                "symbol": {"string"},
                "quantity": {"string"},
                "shares_available_for_sells": {"string"},
                "type": {"string"},
            }
            optional = {
                "average_buy_price": {"string"},
                "asset_type": {"string"},
                "asset_class": {"string"},
                "instrument_type": {"string"},
            }
            if any(
                not field(items, key, kinds, allow_null=key == "average_buy_price")
                for key, kinds in required.items()
            ):
                return False
            if any(
                not field(items, key, kinds, optional=True, allow_null=True)
                for key, kinds in optional.items()
            ):
                return False
        else:
            order_required = {
                "id": {"string"},
                "symbol": {"string"},
                "side": {"string"},
                "state": {"string"},
                "placed_agent": {"string"},
                "created_at": {"string"},
                "market_hours": {"string"},
                "time_in_force": {"string"},
                "type": {"string"},
                "trigger": {"string"},
                "cumulative_quantity": {"string"},
                "fees": {"string"},
                "instrument_id": {"string"},
            }
            if any(
                not field(items, key, kinds) for key, kinds in order_required.items()
            ):
                return False
            optional_order_types = {
                "agent_initiated": {"boolean"},
                "last_transaction_at": {"string"},
                "quantity": {"string"},
                "average_price": {"string"},
                "price": {"string"},
                "stop_price": {"string"},
                "ref_id": {"string"},
                "reject_reason": {"string"},
            }
            if any(
                not field(items, key, kinds, optional=True, allow_null=True)
                for key, kinds in optional_order_types.items()
            ):
                return False
            dollar_amount = items.get("properties", {}).get("dollar_based_amount")
            if "executions" not in items.get("properties", {}) or not (
                "quantity" in items.get("properties", {}) or dollar_amount is not None
            ):
                return False
            execution_schema = items.get("properties", {}).get("executions")
            if execution_schema is None:
                return False
            if dollar_amount is not None and (
                "object" not in type_set(dollar_amount)
                or not type_set(dollar_amount).issubset({"object", "null"})
                or not object_properties(dollar_amount, allow_null=True)
                or not field(dollar_amount, "amount", {"string"})
                or not field(dollar_amount, "currency_code", {"string"})
            ):
                return False
            types = type_set(execution_schema)
            execution_items = (
                execution_schema.get("items")
                if isinstance(execution_schema, Mapping)
                else None
            )
            if (
                "array" not in types
                or not types.issubset({"array", "null"})
                or not object_properties(execution_items, allow_null=True)
                or any(
                    not field(execution_items, key, {"string"})
                    for key in ("id", "fees", "price", "quantity", "timestamp")
                )
            ):
                return False

    quote_input = input_schema("get_equity_quotes")
    input_props = quote_input.get("properties") if quote_input is not None else None
    symbols = input_props.get("symbols") if isinstance(input_props, Mapping) else None
    symbols_types = type_set(symbols)
    if (
        not isinstance(symbols, Mapping)
        or "array" not in symbols_types
        or not symbols_types.issubset({"array", "null"})
        or not isinstance(symbols.get("items"), Mapping)
        or type_set(symbols["items"]) != {"string"}
        or "symbols" not in quote_input.get("required", [])
    ):
        return False
    maximum = symbols.get("maxItems", 20)
    minimum = symbols.get("minItems", 1)
    if not (
        type(maximum) is int
        and 1 <= maximum
        and type(minimum) is int
        and 0 <= minimum <= 1
        and minimum <= min(maximum, 20)
    ):
        return False

    quotes_data = data_object("get_equity_quotes")
    quote_rows = None if quotes_data is None else array_items(quotes_data, "results")
    if quote_rows is None:
        return False
    quote_schema = quote_rows.get("properties", {}).get("quote")
    if (
        quote_schema is None
        or "object" not in type_set(quote_schema)
        or not type_set(quote_schema).issubset({"object", "null"})
        or not object_properties(quote_schema, allow_null=True)
    ):
        return False
    quote_required = {
        "symbol": {"string"},
        "has_traded": {"boolean"},
        "adjusted_previous_close": {"string"},
        "ask_price": {"string"},
        "bid_price": {"string"},
        "last_trade_price": {"string"},
        "previous_close": {"string"},
        "state": {"string"},
        "venue_ask_time": {"string"},
        "venue_bid_time": {"string"},
        "venue_last_trade_time": {"string"},
    }
    if any(
        not field(quote_schema, key, kinds) for key, kinds in quote_required.items()
    ):
        return False
    quote_optional = {
        "last_non_reg_trade_price": {"string"},
        "previous_close_date": {"string"},
        "venue_last_non_reg_trade_time": {"string"},
    }
    if any(
        not field(quote_schema, key, kinds, optional=True, allow_null=True)
        for key, kinds in quote_optional.items()
    ):
        return False
    return True


def _account_scope_quote_batch_size(tools):
    quote_input = _account_scope_field(tools["get_equity_quotes"], "input_schema")
    symbols = quote_input["properties"]["symbols"]
    maximum = symbols.get("maxItems", 20)
    if type(maximum) is not int or maximum <= 0:
        return 0
    return min(20, maximum)


def _empty_account_scope_outcome(
    outcome_type,
    *,
    status,
    reason,
    source_stable,
    schema_result=None,
    schema_matched=False,
    observation=None,
    account_summary=(0, 0),
):
    schema_pages = getattr(schema_result, "tools_list_pages", 0)
    schema_tool_count = sum(
        1 for item in getattr(schema_result, "read_tools", ()) if item.advertised
    )
    return outcome_type(
        status=status,
        reason=reason,
        source_stable=source_stable,
        schema_status=(
            "NOT_ATTEMPTED"
            if schema_result is None
            else "MATCHED"
            if schema_matched or status == "CAPTURED_FOR_REVIEW"
            else "INCOMPLETE"
            if schema_result.status.value == "INCOMPLETE"
            else "MALFORMED"
            if schema_result.status.value == "MALFORMED"
            else "MISMATCH"
        ),
        schema_pages=schema_pages,
        schema_tool_count=schema_tool_count,
        tools_list_call_attempts=0,
        schema_counts_exact=False,
        account_selection_bound=False,
        raw_response_correlation_status="NOT_ESTABLISHED",
        account_call_attempts=0,
        account_responses=0,
        portfolio_call_attempts=0,
        portfolio_responses=0,
        position_call_attempts=0,
        position_responses=0,
        order_call_attempts=0,
        order_responses=0,
        quote_call_attempts=0,
        quote_responses=0,
        read_tool_call_count=0,
        read_tool_response_count=0,
        request_counts_exact=False,
        account_bound_call_count=0,
        account_count=getattr(observation, "account_count", account_summary[0]),
        eligible_account_count=getattr(
            observation, "eligible_account_count", account_summary[1]
        ),
        position_pages=getattr(observation, "position_pages", 0),
        position_count=getattr(observation, "position_count", 0),
        order_pages=getattr(observation, "order_pages", 0),
        order_count=getattr(observation, "order_count", 0),
        quote_call_count=getattr(observation, "quote_call_count", 0),
        portfolio_values_available=getattr(
            observation, "portfolio_values_available", None
        ),
        quotes_fresh=getattr(observation, "quotes_fresh", None),
        portfolio_echo_observed=getattr(observation, "portfolio_echo_observed", None),
        position_echo_observed=getattr(observation, "position_echo_observed", None),
        order_echo_observed=getattr(observation, "order_echo_observed", None),
        position_feed_complete=status == "CAPTURED_FOR_REVIEW",
        order_feed_complete=status == "CAPTURED_FOR_REVIEW",
        containment=None,
    )


def _with_account_scope_guard_counts(outcome, guard):
    return replace(
        outcome,
        tools_list_call_attempts=guard.tools_list_attempts,
        schema_counts_exact=True,
        account_selection_bound=guard.account_selection_bound,
        raw_response_correlation_status=guard.raw_response_correlation_status,
        account_call_attempts=guard.tool_call_attempts("get_accounts"),
        account_responses=guard.tool_responses("get_accounts"),
        portfolio_call_attempts=guard.tool_call_attempts("get_portfolio"),
        portfolio_responses=guard.tool_responses("get_portfolio"),
        position_call_attempts=guard.tool_call_attempts("get_equity_positions"),
        position_responses=guard.tool_responses("get_equity_positions"),
        order_call_attempts=guard.tool_call_attempts("get_equity_orders"),
        order_responses=guard.tool_responses("get_equity_orders"),
        quote_call_attempts=guard.tool_call_attempts("get_equity_quotes"),
        quote_responses=guard.tool_responses("get_equity_quotes"),
        read_tool_call_count=guard.read_tool_call_count,
        read_tool_response_count=guard.read_tool_response_count,
        request_counts_exact=True,
        account_bound_call_count=guard.account_bound_call_count,
        position_pages=guard.position_pages,
        position_count=guard.position_count,
        order_pages=guard.order_pages,
        order_count=guard.order_count,
        quote_call_count=guard.quote_call_count,
        position_feed_complete=guard.position_feed_complete,
        order_feed_complete=guard.order_feed_complete,
        transport_diagnostics=guard.transport_diagnostics,
    )


def main(argv: list[str] | None = None) -> int:
    try:
        args = _parse_arguments(sys.argv[1:] if argv is None else argv)
        identity = _validate_runtime(args)
        sys.path[:] = list(identity.trusted_import_roots)
        operation = None
        account_scope = args.get("--account-scope-operation") is True
        if args.get("--stage2-metadata-operation") is True and account_scope:
            return 2
        if args.get("--stage2-metadata-operation") is True:
            if args.get("--loopback-redirect-uri") is not None:
                return 2
            install_stage2_import_closure_guard(identity.trusted_import_roots)
            operation = build_stage2_metadata_worker_operation()
        elif account_scope:
            if args.get("--loopback-redirect-uri") is not None:
                return 2
            install_stage2_import_closure_guard(identity.trusted_import_roots)
            operation = build_account_scope_worker_operation()
        return _run_worker(
            args,
            runtime_identity=identity,
            operation=operation,
            account_scope=account_scope,
        )
    except Exception:
        return 2


def _parse_arguments(argv: list[str]) -> dict[str, object]:
    if type(argv) is not list or len(argv) < len(_REQUIRED_ARGUMENTS) * 2 + 1:
        raise _WorkerEntryError("worker arguments rejected")
    parsed: dict[str, object] = {}
    roots: list[str] = []
    no_listener = False
    stage2_operation = False
    account_scope_operation = False
    index = 0
    while index < len(argv):
        key = argv[index]
        if key in _FLAG_ARGUMENTS:
            if key == "--no-loopback-listener":
                if no_listener:
                    raise _WorkerEntryError("duplicate worker argument")
                no_listener = True
            elif key == "--stage2-metadata-operation":
                if stage2_operation:
                    raise _WorkerEntryError("duplicate worker argument")
                stage2_operation = True
            elif key == "--account-scope-operation":
                if account_scope_operation:
                    raise _WorkerEntryError("duplicate worker argument")
                account_scope_operation = True
            index += 1
            continue
        if key not in _ARGUMENTS or index + 1 >= len(argv):
            raise _WorkerEntryError("worker arguments rejected")
        value = argv[index + 1]
        if type(value) is not str or not value or "\x00" in value:
            raise _WorkerEntryError("worker arguments rejected")
        if key == "--trusted-import-root":
            roots.append(value)
        elif key in parsed:
            raise _WorkerEntryError("duplicate worker argument")
        else:
            parsed[key] = value
        index += 2
    has_redirect = "--loopback-redirect-uri" in parsed
    if has_redirect == no_listener:
        raise _WorkerEntryError("loopback listener mode ambiguous")
    if stage2_operation and not no_listener:
        raise _WorkerEntryError(
            "stage 2 metadata operation requires callback-free mode"
        )
    if account_scope_operation and (not no_listener or stage2_operation):
        raise _WorkerEntryError(
            "account-scope operation requires its isolated callback-free mode"
        )
    expected_keys = (
        _REQUIRED_ARGUMENTS | {"--loopback-redirect-uri"}
        if has_redirect
        else _REQUIRED_ARGUMENTS
    )
    if set(parsed) != expected_keys or not roots:
        raise _WorkerEntryError("worker arguments incomplete")
    if no_listener:
        parsed["--loopback-redirect-uri"] = None
    parsed["--stage2-metadata-operation"] = stage2_operation
    parsed["--account-scope-operation"] = account_scope_operation
    try:
        request_handle = int(parsed["--request-handle"])
        reply_handle = int(parsed["--reply-handle"])
        deadline = int(parsed["--deadline-monotonic-ns"])
    except (TypeError, ValueError):
        raise _WorkerEntryError("worker numeric argument rejected") from None
    if (
        request_handle <= 0
        or reply_handle <= 0
        or request_handle == reply_handle
        or deadline <= 0
    ):
        raise _WorkerEntryError("worker handle or deadline rejected")
    parsed["--request-handle"] = request_handle
    parsed["--reply-handle"] = reply_handle
    parsed["--deadline-monotonic-ns"] = deadline
    parsed["--trusted-import-roots"] = tuple(roots)
    return parsed


def install_stage2_import_closure_guard(
    trusted_import_roots: tuple[str, ...],
) -> object:
    """Restrict third-party imports to the reviewed Stage 2 dependency closure
    and verify resolved module origins remain inside trusted roots.

    Also registers pywin32_system32 via os.add_dll_directory when present inside
    a trusted site-packages root so pywintypes loads under python -I -S -B.
    """
    import importlib.abc
    import importlib.machinery

    canonical_roots: list[str] = []
    site_roots: list[Path] = []
    for root in trusted_import_roots:
        p = Path(root)
        resolved = str(p.resolve(strict=True))
        canonical_roots.append(os.path.normcase(resolved))
        if p.name.casefold() == "site-packages" or (p / "pywin32_system32").is_dir():
            dll_dir = p / "pywin32_system32"
            if (
                dll_dir.is_dir()
                and not dll_dir.is_symlink()
                and hasattr(os, "add_dll_directory")
            ):
                resolved_dll = str(dll_dir.resolve(strict=True))
                os.add_dll_directory(resolved_dll)
                canonical_roots.append(os.path.normcase(resolved_dll))
            site_roots.append(p)
        elif p.name.casefold() in {"win32", "lib"} and p.parent.name.casefold() in {
            "site-packages",
            "win32",
        }:
            site_roots.append(p)

    def _within_trusted_roots(raw_path: str) -> bool:
        try:
            resolved = os.path.normcase(str(Path(raw_path).resolve(strict=True)))
        except OSError:
            return False
        for root_norm in canonical_roots:
            if resolved == root_norm or resolved.startswith(root_norm + os.sep):
                return True
        return False

    class _Stage2ClosureGuard(importlib.abc.MetaPathFinder):
        def __init__(self) -> None:
            self._active: set[str] = set()
            self.verified_origins: dict[str, str] = {}

        def find_spec(self, fullname: str, path, target=None):
            del target
            if fullname in self._active:
                return None
            top = fullname.split(".", 1)[0]
            allowed = (
                top in sys.stdlib_module_names
                or top == "trading_bot"
                or top in _STAGE2_ALLOWED_THIRD_PARTY
            )
            if not allowed:
                for sp in site_roots:
                    if (
                        (sp / top).exists()
                        or (sp / f"{top}.py").exists()
                        or any(sp.glob(f"{top}.*.pyd"))
                        or (sp / f"{top}.pyd").exists()
                    ):
                        raise ModuleNotFoundError(
                            f"blocked non-allowlisted third-party module: {top}",
                            name=fullname,
                        )
                raise ModuleNotFoundError(
                    f"blocked non-allowlisted module outside Stage 2 closure: {top}",
                    name=fullname,
                )
            self._active.add(fullname)
            try:
                spec = importlib.machinery.PathFinder.find_spec(fullname, path)
            finally:
                self._active.discard(fullname)
            if spec is None:
                return None
            origin = getattr(spec, "origin", None)
            if isinstance(origin, str) and origin not in {"built-in", "frozen"}:
                if not _within_trusted_roots(origin):
                    raise ImportError(
                        f"module origin outside trusted Stage 2 roots: {fullname}"
                    )
                self.verified_origins[fullname] = os.path.normcase(
                    str(Path(origin).resolve(strict=True))
                )
            locations = getattr(spec, "submodule_search_locations", None)
            if locations is not None:
                for loc in locations:
                    if not _within_trusted_roots(str(loc)):
                        raise ImportError(
                            "package location outside trusted Stage 2 roots: "
                            f"{fullname}"
                        )
            return spec

    guard = _Stage2ClosureGuard()
    sys.meta_path.insert(0, guard)
    return guard


def _validate_runtime(args: dict[str, object]) -> _ValidatedRuntimeIdentity:
    roots_value = args["--trusted-import-roots"]
    assert type(roots_value) is tuple
    roots = tuple(_canonical_directory(value) for value in roots_value)
    normalized_roots = tuple(os.path.normcase(value) for value in roots)
    source_root = _canonical_directory(args["--source-root"])
    expected_entry = (
        Path(source_root)
        / "src"
        / "trading_bot"
        / "portfolio_manager"
        / "windows_metadata_worker_entry.py"
    ).resolve(strict=True)
    actual_entry = Path(__file__).resolve(strict=True)
    if (
        expected_entry != actual_entry
        or roots[0] != _canonical_directory(str(Path(source_root) / "src"))
        or len(set(normalized_roots)) != len(roots)
        or os.path.normcase(str(actual_entry.parents[3]))
        != os.path.normcase(source_root)
    ):
        raise _WorkerEntryError("worker source identity rejected")
    if (
        _sha256_file(actual_entry) != args["--entry-sha256"]
        or not Path(sys.executable).is_absolute()
        or os.path.normcase(str(Path(sys.executable).resolve(strict=True)))
        != os.path.normcase(str(Path(sys._base_executable).resolve(strict=True)))
        or _sha256_file(Path(sys.executable)) != args["--executable-sha256"]
        or ".".join(str(value) for value in sys.version_info[:3])
        != args["--python-version"]
    ):
        raise _WorkerEntryError("worker interpreter identity rejected")
    identity_material = {
        "direct_executable": os.path.normcase(
            str(Path(sys.executable).resolve(strict=True))
        ),
        "launcher_executable": os.path.normcase(
            str(Path(args["--launcher-executable"]).resolve(strict=True))
        ),
        "executable_sha256": args["--executable-sha256"],
        "python_version": args["--python-version"],
        "source_root": os.path.normcase(source_root),
        "trusted_import_roots": [os.path.normcase(path) for path in roots],
    }
    fingerprint = hashlib.sha256(
        (
            json.dumps(
                identity_material,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
        ).encode("ascii")
    ).hexdigest()
    if fingerprint != args["--runtime-fingerprint"]:
        raise _WorkerEntryError("worker runtime fingerprint rejected")
    return _ValidatedRuntimeIdentity(
        source_root=source_root,
        trusted_import_roots=roots,
        runtime_fingerprint=fingerprint,
        entry_sha256=_sha256_file(actual_entry),
        executable_sha256=args["--executable-sha256"],
    )


def _run_worker(
    args: dict[str, object],
    *,
    runtime_identity: _ValidatedRuntimeIdentity | None = None,
    operation=None,
    read_frame=None,
    write_frame=None,
    monotonic_ns=time.monotonic_ns,
    account_scope: bool = False,
) -> int:
    # The private bootstrap intentionally has no production OAuth/provider
    # composition. Without an explicitly supplied operation it exits before
    # touching the inherited handles, credential store, or network.
    if not callable(operation):
        return 2
    if (
        os.name != "nt"
        or type(runtime_identity) is not _ValidatedRuntimeIdentity
        or not callable(monotonic_ns)
    ):
        return 2
    if read_frame is None:
        read_frame = _read_single_frame
    if write_frame is None:
        write_frame = _write_one_frame
    if not callable(read_frame) or not callable(write_frame):
        return 2
    deadline = args["--deadline-monotonic-ns"]
    request_handle = args["--request-handle"]
    reply_handle = args["--reply-handle"]
    raw_request = read_frame(request_handle, 4096, deadline)
    if account_scope:
        if args.get("--account-scope-operation") is not True:
            return 2
        from trading_bot.portfolio_manager.windows_metadata_worker import (
            decode_account_scope_worker_request,
            encode_account_scope_worker_reply,
            execute_account_scope_worker_request_from_parent_witness,
        )

        request = decode_account_scope_worker_request(raw_request)
        if request.deadline_monotonic_ns != deadline:
            raise _WorkerEntryError("parent account-scope request identity rejected")
        reply = execute_account_scope_worker_request_from_parent_witness(
            request,
            operation=operation,
            monotonic_ns=monotonic_ns,
            source_root=runtime_identity.source_root,
            runtime_fingerprint=runtime_identity.runtime_fingerprint,
            entry_sha256=runtime_identity.entry_sha256,
            executable_sha256=runtime_identity.executable_sha256,
        )
        encode_reply = encode_account_scope_worker_reply
    else:
        if args.get("--stage2-metadata-operation") is not True:
            return 2
        from trading_bot.portfolio_manager.windows_metadata_worker import (
            _execute_metadata_worker_request_from_parent_witness,
            decode_metadata_worker_request,
            encode_metadata_worker_reply,
        )

        request = decode_metadata_worker_request(raw_request)
        if (
            request.deadline_monotonic_ns != deadline
            or request.loopback_redirect_uri != args["--loopback-redirect-uri"]
        ):
            raise _WorkerEntryError("parent request identity rejected")
        reply = _execute_metadata_worker_request_from_parent_witness(
            request,
            operation=operation,
            monotonic_ns=monotonic_ns,
            source_root=runtime_identity.source_root,
            runtime_fingerprint=runtime_identity.runtime_fingerprint,
            entry_sha256=runtime_identity.entry_sha256,
            executable_sha256=runtime_identity.executable_sha256,
        )
        encode_reply = encode_metadata_worker_reply
    if reply is None:
        return 2
    payload = encode_reply(reply)
    write_frame(reply_handle, payload, 16_384, deadline)
    return 0


def _read_single_frame(handle: int, max_bytes: int, deadline_ns: int) -> bytes:
    frame = bytearray()
    saw_newline = False
    while True:
        capacity = 1 if saw_newline else min(1024, max_bytes + 1 - len(frame))
        chunk = _transfer(handle, capacity, None, deadline_ns)
        if not chunk:
            if not saw_newline:
                raise _WorkerEntryError("request frame ended early")
            return bytes(frame)
        frame.extend(chunk)
        if len(frame) > max_bytes:
            raise _WorkerEntryError("request frame exceeded its bound")
        if b"\n" in frame:
            if frame.count(b"\n") != 1 or not frame.endswith(b"\n"):
                raise _WorkerEntryError("request trailing frame rejected")
            saw_newline = True


def _write_one_frame(
    handle: int, payload: bytes, max_bytes: int, deadline_ns: int
) -> None:
    if (
        type(payload) is not bytes
        or not payload.endswith(b"\n")
        or len(payload) > max_bytes
    ):
        raise _WorkerEntryError("reply frame rejected")
    count = _transfer(handle, len(payload), payload, deadline_ns)
    if count != len(payload):
        raise _WorkerEntryError("reply write incomplete")


def _transfer(
    handle: int, size: int, payload: bytes | None, deadline_ns: int
) -> bytes | int:
    if type(handle) is not int or handle <= 0 or size <= 0:
        raise _WorkerEntryError("pipe transfer arguments rejected")
    from ctypes import wintypes

    class OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_size_t),
            ("InternalHigh", ctypes.c_size_t),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateEventW.argtypes = [
        wintypes.LPVOID,
        wintypes.BOOL,
        wintypes.BOOL,
        wintypes.LPCWSTR,
    ]
    kernel32.CreateEventW.restype = wintypes.HANDLE
    kernel32.ReadFile.argtypes = [
        wintypes.HANDLE,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(OVERLAPPED),
    ]
    kernel32.ReadFile.restype = wintypes.BOOL
    kernel32.WriteFile.argtypes = kernel32.ReadFile.argtypes
    kernel32.WriteFile.restype = wintypes.BOOL
    kernel32.GetOverlappedResult.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(OVERLAPPED),
        ctypes.POINTER(wintypes.DWORD),
        wintypes.BOOL,
    ]
    kernel32.GetOverlappedResult.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(OVERLAPPED)]
    kernel32.CancelIoEx.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    event = kernel32.CreateEventW(None, True, False, None)
    if not event:
        raise _WorkerEntryError("pipe event unavailable")
    overlapped = OVERLAPPED()
    overlapped.hEvent = event
    if payload is None:
        buffer = ctypes.create_string_buffer(size)
    else:
        buffer = ctypes.create_string_buffer(len(payload))
        buffer.raw = payload
    transferred = wintypes.DWORD()
    if payload is None:
        started = kernel32.ReadFile(
            wintypes.HANDLE(handle),
            buffer,
            size,
            ctypes.byref(transferred),
            ctypes.byref(overlapped),
        )
    else:
        started = kernel32.WriteFile(
            wintypes.HANDLE(handle),
            buffer,
            size,
            ctypes.byref(transferred),
            ctypes.byref(overlapped),
        )
    error = ctypes.get_last_error() if not started else 0
    if not started and error != 997:
        kernel32.CloseHandle(event)
        if error == 109 and payload is None:
            return b""
        raise _WorkerEntryError("pipe transfer did not start")
    if not started:
        remaining_ms = _remaining_ms(deadline_ns)
        if remaining_ms <= 0 or kernel32.WaitForSingleObject(event, remaining_ms) != 0:
            kernel32.CancelIoEx(wintypes.HANDLE(handle), ctypes.byref(overlapped))
            _CHILD_IO_QUARANTINE.append(
                (kernel32, handle, event, overlapped, buffer, payload)
            )
            os._exit(2)
        if not kernel32.GetOverlappedResult(
            wintypes.HANDLE(handle),
            ctypes.byref(overlapped),
            ctypes.byref(transferred),
            False,
        ):
            error = ctypes.get_last_error()
            kernel32.CloseHandle(event)
            if error == 109 and payload is None:
                return b""
            raise _WorkerEntryError("pipe transfer completion failed")
    count = int(transferred.value)
    kernel32.CloseHandle(event)
    if count > size:
        raise _WorkerEntryError("pipe transfer count rejected")
    return bytes(buffer.raw[:count]) if payload is None else count


def _remaining_ms(deadline_ns: int) -> int:
    remaining = deadline_ns - time.monotonic_ns()
    if remaining <= 0:
        return 0
    return max(1, min(0xFFFFFFFE, (remaining + 999_999) // 1_000_000))


def _canonical_directory(value: object) -> str:
    if type(value) is not str or not Path(value).is_absolute():
        raise _WorkerEntryError("worker directory rejected")
    path = Path(value)
    if path.is_symlink() or not path.is_dir():
        raise _WorkerEntryError("worker directory rejected")
    return str(path.resolve(strict=True))


def _sha256_file(value: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(value).open("rb") as stream:
        while chunk := stream.read(1_048_576):
            digest.update(chunk)
    return digest.hexdigest()


if __name__ == "__main__":
    raise SystemExit(main())
