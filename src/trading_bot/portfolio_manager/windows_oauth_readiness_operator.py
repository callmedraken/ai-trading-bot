"""Stage 1 explicit owner OAuth readiness contract and operator CLI.

Import and --help are inert. Executing OAuth requires --execute-oauth-readiness
and explicit owner consent. Stage 1 runs outside the single-process native
metadata Job Object, reserves a create-once attempt directory, performs at most
one bounded initialize-only MCP challenge (zero tools/list, zero tools/call),
verifies actual protocol response and stored token/client-info availability
through the reviewed Windows Credential Manager storage interface, persists
sanitized create-once evidence, and never claims external browser termination.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import sys
import sysconfig
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Final, TextIO
from urllib.parse import urlsplit

from trading_bot.portfolio_manager.qualification_attempt import (
    PM2AMetadataPreparationStatus,
    _resolve_attempt_root,
    prepare_pm2a_metadata_cold_source,
)
from trading_bot.portfolio_manager.windows_metadata_native import (
    WindowsPythonRuntimeIdentity,
)
from trading_bot.portfolio_manager.windows_metadata_supervisor import (
    PREPARATION_TOTAL_NS,
)
from trading_bot.portfolio_manager.windows_metadata_transport import (
    LoopbackEndpoint,
    MetadataTransportRejected,
    read_windows_credential_last_written_utc,
)

OAUTH_READINESS_SCHEMA: Final = "arch152-pm2a-stage1-oauth-readiness/v2"
OAUTH_ATTEMPT_SCHEMA: Final = "arch152-pm2a-stage1-oauth-attempt/v1"
OAUTH_ATTEMPT_PREFIX: Final = "arch152-pm-oauth-readiness-"
OAUTH_READINESS_DEADLINE_SECONDS: Final = 120.0
OAUTH_CALLBACK_TIMEOUT_SECONDS: Final = 120.0
ROBINHOOD_MCP_ORIGIN: Final = "https://agent.robinhood.com/mcp/trading"
REVIEWED_TOKEN_TARGET: Final = "AITradingBot/Brokerage/Robinhood/MCP/OAuthTokens/v1"
REVIEWED_CLIENT_INFO_TARGET: Final = (
    "AITradingBot/Brokerage/Robinhood/MCP/OAuthClientInfo/v1"
)
_ALLOWED_OAUTH_HOSTS: Final = frozenset(
    {
        "agent.robinhood.com",
        "api.robinhood.com",
        "auth.robinhood.com",
        "robinhood.com",
    }
)
_ATTEMPT_ID = re.compile(r"[0-9a-f]{32}\Z")
_OBJECT_ID = re.compile(r"[0-9a-f]{40}\Z")


class OAuthReadinessStatus(StrEnum):
    READY = "READY"
    CONSENT_REQUIRED = "CONSENT_REQUIRED"
    SOURCE_AUTHORITY_BLOCKED = "SOURCE_AUTHORITY_BLOCKED"
    ATTEMPT_ALREADY_CONSUMED = "ATTEMPT_ALREADY_CONSUMED"
    OAUTH_CANCELLED = "OAUTH_CANCELLED"
    OAUTH_FAILED = "OAUTH_FAILED"
    CREDENTIAL_STORAGE_FAILED = "CREDENTIAL_STORAGE_FAILED"
    DEADLINE_EXCEEDED = "DEADLINE_EXCEEDED"
    AMBIGUOUS = "AMBIGUOUS"


@dataclass(frozen=True, slots=True)
class OAuthChallengeObservation:
    """Sanitized result of one initialize-only OAuth challenge + storage check."""

    initialize_protocol_verified: bool
    protocol_version: str | None
    token_stored: bool
    client_info_stored: bool
    token_expires_in_seconds: int | None
    credential_last_written_utc: str | None
    freshness_basis: str
    refresh_token_present: bool


@dataclass(frozen=True, slots=True)
class OAuthReadinessResult:
    """Sanitized Stage 1 OAuth readiness result; never contains tokens/secrets."""

    status: OAuthReadinessStatus
    reason: str
    attempt_id: str
    expected_source_head: str
    expected_source_tree: str
    source_certification_run_id: int
    runtime_fingerprint: str
    mcp_endpoint: str
    loopback_redirect_uri: str
    token_target: str
    client_info_target: str
    challenge_attempts: int
    tools_list_calls: int
    tools_call_attempts: int
    initialize_protocol_verified: bool
    protocol_version: str | None
    token_stored: bool
    client_info_stored: bool
    token_expires_in_seconds: int | None
    credential_last_written_utc: str | None
    freshness_basis: str
    ambiguous_effect_possible: bool
    partial_credential_write_possible: bool
    browser_termination: str
    observed_at_utc: str
    attempt_file: Path | None = None
    attempt_sha256: str | None = None
    evidence_file: Path | None = None
    evidence_sha256: str | None = None

    def to_sanitized_dict(self) -> dict[str, object]:
        return {
            "schema": OAUTH_READINESS_SCHEMA,
            "stage": "STAGE_1_OWNER_OAUTH_READINESS",
            "status": self.status.value,
            "reason": self.reason,
            "attempt_id": self.attempt_id,
            "expected_source_head": self.expected_source_head,
            "expected_source_tree": self.expected_source_tree,
            "source_certification_run_id": self.source_certification_run_id,
            "runtime_fingerprint": self.runtime_fingerprint,
            "mcp_endpoint": self.mcp_endpoint,
            "loopback_redirect_uri": self.loopback_redirect_uri,
            "credential_targets": {
                "token_target": self.token_target,
                "client_info_target": self.client_info_target,
            },
            "effects": {
                "challenge_attempts": self.challenge_attempts,
                "tools_list_calls": self.tools_list_calls,
                "tools_call_attempts": self.tools_call_attempts,
            },
            "initialize_protocol_verified": self.initialize_protocol_verified,
            "protocol_version": self.protocol_version,
            "token_stored": self.token_stored,
            "client_info_stored": self.client_info_stored,
            "token_expires_in_seconds": self.token_expires_in_seconds,
            "credential_last_written_utc": self.credential_last_written_utc,
            "freshness_basis": self.freshness_basis,
            "ambiguous_effect_possible": self.ambiguous_effect_possible,
            "partial_credential_write_possible": self.partial_credential_write_possible,
            "retry_policy": "NO_AUTOMATIC_RETRY",
            "browser_termination": self.browser_termination,
            "observed_at_utc": self.observed_at_utc,
            "attempt_file": str(self.attempt_file)
            if self.attempt_file is not None
            else None,
            "attempt_sha256": self.attempt_sha256,
            "evidence_file": str(self.evidence_file)
            if self.evidence_file is not None
            else None,
            "evidence_sha256": self.evidence_sha256,
        }


def _write_json_once(path: Path, payload: dict[str, object]) -> tuple[Path, str]:
    raw = (
        json.dumps(
            payload,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n"
    ).encode("ascii")
    with path.open("xb") as handle:
        handle.write(raw)
        handle.flush()
    return path, hashlib.sha256(raw).hexdigest()


def _parse_initialize_protocol_response(response: object) -> str | None:
    """Require HTTP 200 and a valid JSON-RPC 2.0 initialize result."""
    if getattr(response, "status_code", None) != 200:
        return None
    raw_content = getattr(response, "content", None)
    if isinstance(raw_content, (bytes, bytearray)):
        text = raw_content.decode("utf-8", errors="strict")
    else:
        text = getattr(response, "text", None)
        if not isinstance(text, str):
            return None
    stripped = text.strip()
    if not stripped:
        return None
    candidate_json: str | None = None
    if stripped.startswith("{"):
        candidate_json = stripped
    else:
        for line in stripped.splitlines():
            if line.startswith("data:"):
                data_part = line[5:].strip()
                if data_part.startswith("{"):
                    candidate_json = data_part
                    break
    if candidate_json is None:
        return None
    try:
        payload = json.loads(candidate_json)
    except ValueError:
        return None
    if (
        not isinstance(payload, dict)
        or payload.get("jsonrpc") != "2.0"
        or payload.get("id") != 1
        or "error" in payload
    ):
        return None
    result = payload.get("result")
    if not isinstance(result, dict):
        return None
    protocol_version = result.get("protocolVersion")
    if type(protocol_version) is not str or not protocol_version.strip():
        return None
    return protocol_version


def _stage1_initialize_only_request_hook(
    mcp_endpoint: str,
    *,
    allowed_oauth_hosts: frozenset[str] = _ALLOWED_OAUTH_HOSTS,
) -> Callable[[object], object]:
    """Allow only Robinhood HTTPS OAuth flows and MCP initialize (no tools/*)."""
    mcp_parts = urlsplit(mcp_endpoint)

    async def _before_request(request: object) -> None:
        url = getattr(request, "url", None)
        parts = urlsplit(str(url))
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" or host not in allowed_oauth_hosts:
            raise MetadataTransportRejected(
                f"stage 1 unapproved destination rejected: {parts.scheme}://{host}"
            )
        if host == (mcp_parts.hostname or "").lower() and parts.path == mcp_parts.path:
            method = str(getattr(request, "method", "")).upper()
            if method != "POST":
                raise MetadataTransportRejected(
                    "stage 1 MCP endpoint allows POST initialize only"
                )
            content = getattr(request, "content", b"")
            if isinstance(content, str):
                content = content.encode("utf-8")
            try:
                body = json.loads(bytes(content).decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                raise MetadataTransportRejected(
                    "stage 1 MCP request must be valid JSON-RPC initialize"
                ) from None
            if (
                not isinstance(body, dict)
                or body.get("jsonrpc") != "2.0"
                or body.get("method") != "initialize"
            ):
                raise MetadataTransportRejected(
                    "stage 1 MCP request restricted strictly to initialize"
                )

    return _before_request


def _default_initialize_only_oauth_challenge(
    *,
    mcp_endpoint: str,
    loopback_endpoint: LoopbackEndpoint,
    timeout_seconds: float,
    oauth_factory_builder: Callable[..., Callable[[], object]] | None = None,
    storage_factory: Callable[[], object] | None = None,
    http_client_factory: Callable[..., object] | None = None,
    browser_opener: Callable[[str], object] | None = None,
    last_written_reader: Callable[[str], datetime | None] | None = None,
) -> OAuthChallengeObservation:
    """Run one initialize-only MCP challenge via create_windows_robinhood_oauth_factory.

    Verifies both the JSON-RPC initialize protocol response and actual stored
    token + client_info availability through the reviewed storage interface.
    """
    if mcp_endpoint != ROBINHOOD_MCP_ORIGIN:
        raise ValueError("unapproved MCP origin rejected")

    async def _execute() -> OAuthChallengeObservation:
        import httpx2

        from trading_bot.robinhood_mcp.windows_oauth import (
            WindowsOAuthStorage,
            create_windows_robinhood_oauth_factory,
        )

        builder = (
            create_windows_robinhood_oauth_factory
            if oauth_factory_builder is None
            else oauth_factory_builder
        )
        factory_kwargs: dict[str, object] = {
            "redirect_uri": loopback_endpoint.redirect_uri,
            "timeout_seconds": timeout_seconds,
        }
        if browser_opener is not None:
            factory_kwargs["browser_opener"] = browser_opener
        factory = builder(**factory_kwargs)
        oauth_auth = factory()
        init_payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {
                    "name": "ai-trading-bot-pm2a-stage1-oauth",
                    "version": "1.0",
                },
            },
        }
        client_cls = (
            httpx2.AsyncClient if http_client_factory is None else http_client_factory
        )
        wire_hook = _stage1_initialize_only_request_hook(mcp_endpoint)
        async with client_cls(
            auth=oauth_auth,
            timeout=timeout_seconds,
            follow_redirects=False,
            event_hooks={"request": [wire_hook]},
        ) as client:
            response = await client.post(
                mcp_endpoint,
                json=init_payload,
                headers={"Accept": "application/json, text/event-stream"},
            )
        protocol_version = _parse_initialize_protocol_response(response)
        if protocol_version is None:
            return OAuthChallengeObservation(
                initialize_protocol_verified=False,
                protocol_version=None,
                token_stored=False,
                client_info_stored=False,
                token_expires_in_seconds=None,
                credential_last_written_utc=None,
                freshness_basis="INITIALIZE_PROTOCOL_RESPONSE_INVALID",
                refresh_token_present=False,
            )

        storage = (
            WindowsOAuthStorage() if storage_factory is None else storage_factory()
        )
        tokens = await storage.get_tokens()
        client_info = await storage.get_client_info()
        access_token = (
            getattr(tokens, "access_token", None) if tokens is not None else None
        )
        token_type = getattr(tokens, "token_type", None) if tokens is not None else None
        token_valid = (
            type(access_token) is str
            and bool(access_token.strip())
            and not any(ch in access_token for ch in "\r\n\x00")
            and type(token_type) is str
            and token_type.lower() == "bearer"
        )
        expires_in_raw = (
            getattr(tokens, "expires_in", None) if tokens is not None else None
        )
        if expires_in_raw is not None and (
            type(expires_in_raw) is not int or expires_in_raw <= 0
        ):
            token_valid = False
            expires_in_seconds: int | None = None
        else:
            expires_in_seconds = expires_in_raw
        client_info_stored = client_info is not None
        reader = (
            read_windows_credential_last_written_utc
            if last_written_reader is None
            else last_written_reader
        )
        last_written = reader(REVIEWED_TOKEN_TARGET) if token_valid else None
        last_written_iso = (
            last_written.astimezone(UTC).isoformat()
            if isinstance(last_written, datetime)
            else None
        )
        if not token_valid or not client_info_stored:
            freshness_basis = "STORAGE_VERIFICATION_INCOMPLETE"
        elif expires_in_seconds is not None and last_written_iso is not None:
            freshness_basis = "WINDOWS_CREDENTIAL_LAST_WRITTEN_PLUS_EXPIRES_IN"
        elif expires_in_seconds is not None:
            freshness_basis = "RELATIVE_EXPIRES_IN_ONLY_NO_LAST_WRITTEN_TIMESTAMP"
        else:
            freshness_basis = "NO_EXPIRES_IN_REPORTED_SERVER_401_403_AUTHORITATIVE"
        return OAuthChallengeObservation(
            initialize_protocol_verified=True,
            protocol_version=protocol_version,
            token_stored=token_valid,
            client_info_stored=client_info_stored,
            token_expires_in_seconds=expires_in_seconds,
            credential_last_written_utc=last_written_iso,
            freshness_basis=freshness_basis,
            refresh_token_present=bool(
                getattr(tokens, "refresh_token", None) if tokens is not None else False
            ),
        )

    return asyncio.run(_execute())


def run_oauth_readiness(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    runtime: WindowsPythonRuntimeIdentity,
    loopback_endpoint: LoopbackEndpoint,
    owner_consent: bool,
    cold_source_check: Callable[..., object] | None = None,
    oauth_challenge_runner: Callable[..., object] | None = None,
    monotonic_ns: Callable[[], int] = time.monotonic_ns,
) -> OAuthReadinessResult:
    """Execute one bounded, create-once, non-retrying Stage 1 OAuth readiness flow."""
    if (
        type(attempt_id) is not str
        or _ATTEMPT_ID.fullmatch(attempt_id) is None
        or type(expected_source_head) is not str
        or _OBJECT_ID.fullmatch(expected_source_head) is None
        or type(expected_source_tree) is not str
        or _OBJECT_ID.fullmatch(expected_source_tree) is None
        or type(source_certification_run_id) is not int
        or source_certification_run_id <= 0
        or type(runtime) is not WindowsPythonRuntimeIdentity
        or type(loopback_endpoint) is not LoopbackEndpoint
        or type(owner_consent) is not bool
        or not callable(monotonic_ns)
    ):
        raise ValueError("Stage 1 OAuth readiness inputs rejected")

    attempt_dir: Path | None = None
    attempt_file: Path | None = None
    attempt_sha256: str | None = None

    def _result(
        status: OAuthReadinessStatus,
        reason: str,
        *,
        challenge_attempts: int = 0,
        initialize_protocol_verified: bool = False,
        protocol_version: str | None = None,
        token_stored: bool = False,
        client_info_stored: bool = False,
        token_expires_in_seconds: int | None = None,
        credential_last_written_utc: str | None = None,
        freshness_basis: str = "NOT_EVALUATED",
        ambiguous_effect_possible: bool = False,
        partial_credential_write_possible: bool = False,
        persist_evidence: bool = False,
    ) -> OAuthReadinessResult:
        res = OAuthReadinessResult(
            status=status,
            reason=reason,
            attempt_id=attempt_id,
            expected_source_head=expected_source_head,
            expected_source_tree=expected_source_tree,
            source_certification_run_id=source_certification_run_id,
            runtime_fingerprint=runtime.fingerprint,
            mcp_endpoint=ROBINHOOD_MCP_ORIGIN,
            loopback_redirect_uri=loopback_endpoint.redirect_uri,
            token_target=REVIEWED_TOKEN_TARGET,
            client_info_target=REVIEWED_CLIENT_INFO_TARGET,
            challenge_attempts=challenge_attempts,
            tools_list_calls=0,
            tools_call_attempts=0,
            initialize_protocol_verified=initialize_protocol_verified,
            protocol_version=protocol_version,
            token_stored=token_stored,
            client_info_stored=client_info_stored,
            token_expires_in_seconds=token_expires_in_seconds,
            credential_last_written_utc=credential_last_written_utc,
            freshness_basis=freshness_basis,
            ambiguous_effect_possible=ambiguous_effect_possible,
            partial_credential_write_possible=partial_credential_write_possible,
            browser_termination="NOT_CLAIMED",
            observed_at_utc=datetime.now(UTC).isoformat(),
            attempt_file=attempt_file,
            attempt_sha256=attempt_sha256,
        )
        if persist_evidence and attempt_dir is not None:
            try:
                ev_path, ev_sha = _write_json_once(
                    attempt_dir / "evidence.json",
                    res.to_sanitized_dict(),
                )
            except Exception:
                return replace(
                    res,
                    status=OAuthReadinessStatus.AMBIGUOUS,
                    reason="EVIDENCE_PERSISTENCE_FAILED",
                    ambiguous_effect_possible=True,
                    partial_credential_write_possible=True,
                )
            return replace(
                res,
                evidence_file=ev_path,
                evidence_sha256=ev_sha,
            )
        return res

    if not owner_consent:
        return _result(
            OAuthReadinessStatus.CONSENT_REQUIRED,
            "EXPLICIT_OWNER_CONSENT_REQUIRED",
        )

    prep_started = monotonic_ns()
    if type(prep_started) is not int or prep_started < 0:
        raise ValueError("monotonic clock result rejected")
    try:
        checker = (
            prepare_pm2a_metadata_cold_source
            if cold_source_check is None
            else cold_source_check
        )
        cold = checker(
            attempt_id=attempt_id,
            expected_source_head=expected_source_head,
            expected_source_tree=expected_source_tree,
            source_certification_run_id=source_certification_run_id,
            preparation_deadline_monotonic_ns=prep_started + PREPARATION_TOTAL_NS,
            monotonic_ns=monotonic_ns,
        )
    except KeyboardInterrupt:
        return _result(OAuthReadinessStatus.OAUTH_CANCELLED, "OWNER_CANCELLED")
    except Exception:
        return _result(
            OAuthReadinessStatus.SOURCE_AUTHORITY_BLOCKED,
            "SOURCE_AUTHORITY_BLOCKED",
        )
    if (
        getattr(cold, "status", None) is not PM2AMetadataPreparationStatus.READY
        or getattr(cold, "session", None) is None
    ):
        return _result(
            OAuthReadinessStatus.SOURCE_AUTHORITY_BLOCKED,
            str(getattr(cold, "reason", "SOURCE_AUTHORITY_BLOCKED")),
        )

    # Create-once attempt custody before any OAuth challenge or browser launch.
    try:
        root = _resolve_attempt_root()
        attempt_dir = root / f"{OAUTH_ATTEMPT_PREFIX}{attempt_id}"
        attempt_dir.mkdir(exist_ok=False)
        attempt_file, attempt_sha256 = _write_json_once(
            attempt_dir / "attempt.json",
            {
                "schema": OAUTH_ATTEMPT_SCHEMA,
                "attempt_id": attempt_id,
                "expected_source_head": expected_source_head,
                "expected_source_tree": expected_source_tree,
                "source_certification_run_id": source_certification_run_id,
                "runtime_fingerprint": runtime.fingerprint,
                "mcp_endpoint": ROBINHOOD_MCP_ORIGIN,
                "loopback_redirect_uri": loopback_endpoint.redirect_uri,
                "consumption": "CONSUMED_ON_RESERVATION",
                "reserved_at_utc": datetime.now(UTC).isoformat(),
            },
        )
    except FileExistsError:
        return _result(
            OAuthReadinessStatus.ATTEMPT_ALREADY_CONSUMED,
            "ATTEMPT_ALREADY_CONSUMED",
        )
    except Exception:
        return _result(
            OAuthReadinessStatus.AMBIGUOUS,
            "ATTEMPT_RESERVATION_FAILED",
            ambiguous_effect_possible=True,
        )

    runner = (
        _default_initialize_only_oauth_challenge
        if oauth_challenge_runner is None
        else oauth_challenge_runner
    )
    deadline_ns = monotonic_ns() + int(OAUTH_READINESS_DEADLINE_SECONDS * 1_000_000_000)
    try:
        outcome = runner(
            mcp_endpoint=ROBINHOOD_MCP_ORIGIN,
            loopback_endpoint=loopback_endpoint,
            timeout_seconds=OAUTH_CALLBACK_TIMEOUT_SECONDS,
        )
    except (KeyboardInterrupt, asyncio.CancelledError):
        return _result(
            OAuthReadinessStatus.OAUTH_CANCELLED,
            "OWNER_CANCELLED",
            challenge_attempts=1,
            ambiguous_effect_possible=True,
            partial_credential_write_possible=True,
            persist_evidence=True,
        )
    except TimeoutError:
        return _result(
            OAuthReadinessStatus.DEADLINE_EXCEEDED,
            "OAUTH_CALLBACK_OR_CHALLENGE_TIMED_OUT",
            challenge_attempts=1,
            ambiguous_effect_possible=True,
            partial_credential_write_possible=True,
            persist_evidence=True,
        )
    except Exception as exc:
        from trading_bot.robinhood_mcp.windows_oauth import WindowsOAuthStorageError

        if isinstance(exc, WindowsOAuthStorageError) or (
            "Credential" in type(exc).__name__ or "Storage" in type(exc).__name__
        ):
            return _result(
                OAuthReadinessStatus.CREDENTIAL_STORAGE_FAILED,
                "CREDENTIAL_STORAGE_FAILED",
                challenge_attempts=1,
                ambiguous_effect_possible=True,
                partial_credential_write_possible=True,
                persist_evidence=True,
            )
        return _result(
            OAuthReadinessStatus.OAUTH_FAILED,
            "OAUTH_CHALLENGE_OR_EXCHANGE_FAILED",
            challenge_attempts=1,
            ambiguous_effect_possible=True,
            partial_credential_write_possible=True,
            persist_evidence=True,
        )

    if isinstance(outcome, OAuthChallengeObservation):
        obs = outcome
    elif outcome is True:
        # Backward-compatible injected bool runner cannot prove storage freshness.
        obs = OAuthChallengeObservation(
            initialize_protocol_verified=True,
            protocol_version="INJECTED_RUNNER",
            token_stored=True,
            client_info_stored=True,
            token_expires_in_seconds=None,
            credential_last_written_utc=None,
            freshness_basis="INJECTED_TEST_RUNNER_ONLY",
            refresh_token_present=False,
        )
    else:
        return _result(
            OAuthReadinessStatus.OAUTH_FAILED,
            "OAUTH_TOKEN_NOT_ESTABLISHED",
            challenge_attempts=1,
            ambiguous_effect_possible=True,
            partial_credential_write_possible=True,
            persist_evidence=True,
        )

    if monotonic_ns() >= deadline_ns:
        return _result(
            OAuthReadinessStatus.DEADLINE_EXCEEDED,
            "OAUTH_READINESS_DEADLINE_EXCEEDED",
            challenge_attempts=1,
            initialize_protocol_verified=obs.initialize_protocol_verified,
            protocol_version=obs.protocol_version,
            token_stored=obs.token_stored,
            client_info_stored=obs.client_info_stored,
            token_expires_in_seconds=obs.token_expires_in_seconds,
            credential_last_written_utc=obs.credential_last_written_utc,
            freshness_basis=obs.freshness_basis,
            ambiguous_effect_possible=True,
            partial_credential_write_possible=True,
            persist_evidence=True,
        )
    if not obs.initialize_protocol_verified:
        return _result(
            OAuthReadinessStatus.OAUTH_FAILED,
            "INITIALIZE_PROTOCOL_RESPONSE_INVALID",
            challenge_attempts=1,
            initialize_protocol_verified=False,
            token_stored=obs.token_stored,
            client_info_stored=obs.client_info_stored,
            freshness_basis=obs.freshness_basis,
            ambiguous_effect_possible=True,
            partial_credential_write_possible=True,
            persist_evidence=True,
        )
    if not (obs.token_stored and obs.client_info_stored):
        return _result(
            OAuthReadinessStatus.AMBIGUOUS,
            "TOKEN_OR_CLIENT_INFO_MISSING_AFTER_INITIALIZE",
            challenge_attempts=1,
            initialize_protocol_verified=True,
            protocol_version=obs.protocol_version,
            token_stored=obs.token_stored,
            client_info_stored=obs.client_info_stored,
            token_expires_in_seconds=obs.token_expires_in_seconds,
            credential_last_written_utc=obs.credential_last_written_utc,
            freshness_basis=obs.freshness_basis,
            ambiguous_effect_possible=True,
            partial_credential_write_possible=True,
            persist_evidence=True,
        )
    return _result(
        OAuthReadinessStatus.READY,
        "OAUTH_TOKEN_READY_FOR_STAGE_2",
        challenge_attempts=1,
        initialize_protocol_verified=True,
        protocol_version=obs.protocol_version,
        token_stored=True,
        client_info_stored=True,
        token_expires_in_seconds=obs.token_expires_in_seconds,
        credential_last_written_utc=obs.credential_last_written_utc,
        freshness_basis=obs.freshness_basis,
        ambiguous_effect_possible=False,
        partial_credential_write_possible=False,
        persist_evidence=True,
    )


def run_operator(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    runtime: WindowsPythonRuntimeIdentity,
    loopback_endpoint: LoopbackEndpoint,
    owner_consent: bool,
    readiness_runner: Callable[..., OAuthReadinessResult] = run_oauth_readiness,
    stream: TextIO | None = None,
) -> int:
    out = sys.stdout if stream is None else stream
    result = readiness_runner(
        attempt_id=attempt_id,
        expected_source_head=expected_source_head,
        expected_source_tree=expected_source_tree,
        source_certification_run_id=source_certification_run_id,
        runtime=runtime,
        loopback_endpoint=loopback_endpoint,
        owner_consent=owner_consent,
    )
    print(json.dumps(result.to_sanitized_dict(), sort_keys=True), file=out, flush=True)
    return 0 if result.status is OAuthReadinessStatus.READY else 2


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute-oauth-readiness", action="store_true")
    parser.add_argument("--owner-consent", action="store_true")
    parser.add_argument("--attempt-id", required=True)
    parser.add_argument("--expected-source-head", required=True)
    parser.add_argument("--expected-source-tree", required=True)
    parser.add_argument("--source-certification-run-id", type=int, required=True)
    parser.add_argument("--callback-port", type=int, default=8765)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_argument_parser()
    args = parser.parse_args(argv)
    if not args.execute_oauth_readiness or sys.platform != "win32":
        parser.error("explicit Windows OAuth readiness flag required")
    source = Path(__file__).resolve().parents[3]
    stdlib = Path(sysconfig.get_path("stdlib")).resolve(strict=True)
    dlls = Path(sys.base_prefix, "DLLs")
    roots = [str(source / "src"), str(stdlib)]
    if dlls.is_dir() and dlls.resolve(strict=True) != stdlib:
        roots.append(str(dlls.resolve(strict=True)))
    runtime = WindowsPythonRuntimeIdentity.from_current_process(
        source_root=str(source), trusted_import_roots=roots
    )
    return run_operator(
        attempt_id=args.attempt_id,
        expected_source_head=args.expected_source_head,
        expected_source_tree=args.expected_source_tree,
        source_certification_run_id=args.source_certification_run_id,
        runtime=runtime,
        loopback_endpoint=LoopbackEndpoint(
            address="127.0.0.1", port=args.callback_port, path="/robinhood/callback"
        ),
        owner_consent=bool(args.owner_consent),
    )


if __name__ == "__main__":
    raise SystemExit(main())
