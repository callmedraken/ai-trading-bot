"""Stage 1 explicit owner OAuth readiness contract and operator CLI.

Import and --help are inert. Executing OAuth requires --execute-oauth-readiness
and explicit owner consent. Stage 1 runs outside the single-process native
metadata Job Object, performs at most one bounded initialize-only MCP challenge
(zero tools/list, zero tools/call), stores tokens only in the reviewed Windows
Credential Manager targets, and never claims external browser termination.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import sysconfig
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Final, TextIO

from trading_bot.portfolio_manager.qualification_attempt import (
    PM2AMetadataPreparationStatus,
    prepare_pm2a_metadata_cold_source,
)
from trading_bot.portfolio_manager.windows_metadata_native import (
    WindowsPythonRuntimeIdentity,
)
from trading_bot.portfolio_manager.windows_metadata_supervisor import (
    PREPARATION_TOTAL_NS,
)
from trading_bot.portfolio_manager.windows_metadata_transport import LoopbackEndpoint

OAUTH_READINESS_SCHEMA: Final = "arch152-pm2a-stage1-oauth-readiness/v1"
OAUTH_READINESS_DEADLINE_SECONDS: Final = 120.0
OAUTH_CALLBACK_TIMEOUT_SECONDS: Final = 120.0
ROBINHOOD_MCP_ORIGIN: Final = "https://agent.robinhood.com/mcp/trading"
REVIEWED_TOKEN_TARGET: Final = "AITradingBot/Brokerage/Robinhood/MCP/OAuthTokens/v1"
REVIEWED_CLIENT_INFO_TARGET: Final = (
    "AITradingBot/Brokerage/Robinhood/MCP/OAuthClientInfo/v1"
)
_ATTEMPT_ID = re.compile(r"[0-9a-f]{32}\Z")
_OBJECT_ID = re.compile(r"[0-9a-f]{40}\Z")


class OAuthReadinessStatus(StrEnum):
    READY = "READY"
    CONSENT_REQUIRED = "CONSENT_REQUIRED"
    SOURCE_AUTHORITY_BLOCKED = "SOURCE_AUTHORITY_BLOCKED"
    OAUTH_CANCELLED = "OAUTH_CANCELLED"
    OAUTH_FAILED = "OAUTH_FAILED"
    CREDENTIAL_STORAGE_FAILED = "CREDENTIAL_STORAGE_FAILED"
    DEADLINE_EXCEEDED = "DEADLINE_EXCEEDED"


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
    token_stored: bool
    browser_termination: str
    observed_at_utc: str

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
            "token_stored": self.token_stored,
            "browser_termination": self.browser_termination,
            "observed_at_utc": self.observed_at_utc,
        }


def run_oauth_readiness(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    runtime: WindowsPythonRuntimeIdentity,
    loopback_endpoint: LoopbackEndpoint,
    owner_consent: bool,
    cold_source_check: Callable[..., object] = prepare_pm2a_metadata_cold_source,
    oauth_challenge_runner: Callable[..., object] | None = None,
    monotonic_ns: Callable[[], int] = time.monotonic_ns,
) -> OAuthReadinessResult:
    """Execute one bounded, non-retrying Stage 1 OAuth readiness flow."""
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

    def _result(
        status: OAuthReadinessStatus,
        reason: str,
        *,
        challenge_attempts: int = 0,
        token_stored: bool = False,
    ) -> OAuthReadinessResult:
        return OAuthReadinessResult(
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
            token_stored=token_stored,
            browser_termination="NOT_CLAIMED",
            observed_at_utc=datetime.now(UTC).isoformat(),
        )

    if not owner_consent:
        return _result(
            OAuthReadinessStatus.CONSENT_REQUIRED,
            "EXPLICIT_OWNER_CONSENT_REQUIRED",
        )

    prep_started = monotonic_ns()
    if type(prep_started) is not int or prep_started < 0:
        raise ValueError("monotonic clock result rejected")
    try:
        cold = cold_source_check(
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
    except KeyboardInterrupt:
        return _result(
            OAuthReadinessStatus.OAUTH_CANCELLED,
            "OWNER_CANCELLED",
            challenge_attempts=1,
        )
    except TimeoutError:
        return _result(
            OAuthReadinessStatus.DEADLINE_EXCEEDED,
            "OAUTH_CALLBACK_OR_CHALLENGE_TIMED_OUT",
            challenge_attempts=1,
        )
    except Exception as exc:
        name = type(exc).__name__
        if "Credential" in name or "Storage" in name:
            return _result(
                OAuthReadinessStatus.CREDENTIAL_STORAGE_FAILED,
                "CREDENTIAL_STORAGE_FAILED",
                challenge_attempts=1,
            )
        return _result(
            OAuthReadinessStatus.OAUTH_FAILED,
            "OAUTH_CHALLENGE_OR_EXCHANGE_FAILED",
            challenge_attempts=1,
        )

    if monotonic_ns() >= deadline_ns:
        return _result(
            OAuthReadinessStatus.DEADLINE_EXCEEDED,
            "OAUTH_READINESS_DEADLINE_EXCEEDED",
            challenge_attempts=1,
            token_stored=bool(outcome is True),
        )
    if outcome is not True:
        return _result(
            OAuthReadinessStatus.OAUTH_FAILED,
            "OAUTH_TOKEN_NOT_ESTABLISHED",
            challenge_attempts=1,
        )
    return _result(
        OAuthReadinessStatus.READY,
        "OAUTH_TOKEN_READY_FOR_STAGE_2",
        challenge_attempts=1,
        token_stored=True,
    )


def _default_initialize_only_oauth_challenge(
    *,
    mcp_endpoint: str,
    loopback_endpoint: LoopbackEndpoint,
    timeout_seconds: float,
) -> bool:
    """Run one initialize-only MCP challenge via OAuthClientProvider (no tools/*)."""
    if mcp_endpoint != ROBINHOOD_MCP_ORIGIN:
        raise ValueError("unapproved MCP origin rejected")

    async def _execute() -> bool:
        import httpx2

        from trading_bot.robinhood_mcp.windows_oauth import (
            create_windows_robinhood_oauth_factory,
        )

        factory = create_windows_robinhood_oauth_factory(
            redirect_uri=loopback_endpoint.redirect_uri,
            callback_timeout_seconds=timeout_seconds,
        )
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
        async with httpx2.AsyncClient(
            auth=oauth_auth,
            timeout=timeout_seconds,
        ) as client:
            response = await client.post(
                mcp_endpoint,
                json=init_payload,
                headers={"Accept": "application/json, text/event-stream"},
            )
            return response.status_code == 200

    return asyncio.run(_execute())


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute-oauth-readiness", action="store_true")
    parser.add_argument("--owner-consent", action="store_true")
    parser.add_argument("--attempt-id", required=True)
    parser.add_argument("--expected-source-head", required=True)
    parser.add_argument("--expected-source-tree", required=True)
    parser.add_argument("--source-certification-run-id", type=int, required=True)
    parser.add_argument("--callback-port", type=int, default=8765)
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
