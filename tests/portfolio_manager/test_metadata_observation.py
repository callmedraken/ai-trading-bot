from __future__ import annotations

import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from time import sleep
from types import SimpleNamespace

import pytest

from trading_bot.portfolio_manager import metadata_observation as metadata
from trading_bot.portfolio_manager import qualification_attempt as custody
from trading_bot.portfolio_manager import windows_metadata_worker as worker_contract
from trading_bot.robinhood_mcp.current_read_transport import READ_TOOLS
from trading_bot.robinhood_mcp.sdk_transport import ROBINHOOD_TRADING_MCP_URL

_HEAD = "a" * 40
_TREE = "b" * 40
_ATTEMPT_ID = "c" * 32
_SOURCE_RUN_ID = 46582202505
_SOURCE_PROOF = json.dumps(
    {
        "schema": "arch152-pm-par7-retained-source-proof/v1",
        "repository": "callmedraken/ai-trading-bot",
        "repository_id": 1317968317,
        "branch": "feature/robinhood-portfolio-manager-current",
        "run_id": _SOURCE_RUN_ID,
        "run_attempt": 1,
        "artifact_id": 15455437586,
        "checkpoint": "arch152-pm-parallel-portfolio-manager-completion",
        "profile": "full",
        "certified_head": _HEAD,
        "certified_tree": _TREE,
        "publication_range": {
            "base": "f" * 40,
            "head": _HEAD,
            "tree": _TREE,
            "branch": "feature/robinhood-portfolio-manager-current",
            "source": "GITHUB_PUSH",
            "changed_paths": ["src/trading_bot/portfolio_manager/models.py"],
        },
        "current_head": _HEAD,
        "current_tree": _TREE,
        "docs_only_descendants": [],
        "docs_only_path_digest": hashlib.sha256(b"[]").hexdigest(),
    },
    sort_keys=True,
    separators=(",", ":"),
)


def _source() -> custody._SourceIdentity:
    return custody._SourceIdentity(
        repository=r"F:\AI\worktrees\ai-trading-bot-portfolio-manager-current",
        branch="feature/robinhood-portfolio-manager-current",
        head=_HEAD,
        tree=_TREE,
        origin="https://github.com/callmedraken/ai-trading-bot.git",
        remote_feature_head=_HEAD,
        remote_develop_head="d" * 40,
        feature_authority="PASS",
        prospective_develop_authority="PASS",
        source_certification_run_id=_SOURCE_RUN_ID,
        retained_source_proof_json=_SOURCE_PROOF,
    )


def _closed_object(properties: dict[str, object]) -> dict[str, object]:
    return {
        "type": "object",
        "properties": properties,
        "required": [],
        "additionalProperties": False,
    }


def _tool(name: str) -> SimpleNamespace:
    input_properties: dict[str, object] = {}
    required: list[str] = []
    output_data: dict[str, object] = {}
    if name in {"get_portfolio", "get_equity_positions", "get_equity_orders"}:
        input_properties["account_number"] = {"type": "string"}
        required.append("account_number")
    if name in {"get_equity_positions", "get_equity_orders"}:
        input_properties["cursor"] = {"type": "string"}
    if name == "get_equity_orders":
        input_properties["placed_agent"] = {"type": "string"}
        input_properties["created_at_gte"] = {"type": "string"}
    if name == "get_equity_quotes":
        input_properties["symbols"] = {"type": "array", "items": {"type": "string"}}
        required.append("symbols")

    if name == "get_accounts":
        output_data["accounts"] = {
            "type": "array",
            "items": _closed_object({"account_number": {"type": "string"}}),
        }
    elif name == "get_portfolio":
        output_data["equity"] = {"type": "string"}
    elif name == "get_equity_positions":
        output_data["positions"] = {
            "type": "array",
            "items": _closed_object({"symbol": {"type": "string"}}),
        }
        output_data["next"] = {"type": ["string", "null"]}
    elif name == "get_equity_orders":
        output_data["orders"] = {
            "type": "array",
            "items": _closed_object({"id": {"type": "string"}}),
        }
        output_data["next"] = {"type": ["string", "null"]}
    elif name == "get_equity_quotes":
        output_data["quotes"] = {"type": "array", "items": _closed_object({})}

    return SimpleNamespace(
        name=name,
        description="synthetic metadata only",
        input_schema={
            "type": "object",
            "properties": input_properties,
            "required": required,
            "additionalProperties": False,
        },
        output_schema={
            "type": "object",
            "properties": {"data": _closed_object(output_data)},
            "required": ["data"],
            "additionalProperties": False,
        },
    )


def _install_fake_custody(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        custody, "_resolve_attempt_root", lambda: tmp_path.resolve(strict=True)
    )
    monkeypatch.setattr(
        custody,
        "_capture_source_identity",
        lambda _profile, **_kwargs: _source(),
    )
    monkeypatch.setattr(
        custody, "pm2a_metadata_source_is_current", lambda _reservation: True
    )


def _install_fake_session(
    monkeypatch: pytest.MonkeyPatch,
    tools: list[object],
    *,
    delays: dict[str | None, float] | None = None,
    page_cursors: dict[str | None, str | None] | None = None,
    page_tools: dict[str | None, list[object]] | None = None,
    received_cursors: list[str | None] | None = None,
    dispatches: list[int] | None = None,
    open_attempts: list[int] | None = None,
    received_oauth: list[object] | None = None,
    cleanup_failure: str | None = None,
) -> None:
    delays = delays or {}
    page_cursors = page_cursors or {None: None}
    page_tools = page_tools or {}
    received_cursors = received_cursors if received_cursors is not None else []
    dispatches = dispatches if dispatches is not None else []

    class FakeClient:
        async def list_tools(self, *, cursor: str | None) -> object:
            received_cursors.append(cursor)
            delay = delays.get(cursor, 0)
            if delay:
                await asyncio.sleep(delay)
            next_cursor = page_cursors[cursor]
            entries = page_tools.get(cursor, tools)
            return SimpleNamespace(tools=entries, next_cursor=next_cursor)

        async def call_tool(self, *_args: object, **_kwargs: object) -> object:
            dispatches.append(1)
            raise AssertionError("metadata observer must not dispatch provider tools")

    @asynccontextmanager
    async def open_fake(oauth_factory):
        if open_attempts is not None:
            open_attempts.append(1)
        oauth = oauth_factory()
        if received_oauth is not None:
            received_oauth.append(oauth)
        try:
            yield FakeClient()
        finally:
            if cleanup_failure is not None:
                raise RuntimeError(cleanup_failure)

    monkeypatch.setattr(metadata, "open_robinhood_client", open_fake)


def test_metadata_observer_is_write_once_and_classifies_schema_echo_and_cursor(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_custody(tmp_path, monkeypatch)
    tools = [_tool(name) for name in READ_TOOLS]
    tools.append(
        SimpleNamespace(
            name="place_equity_order",
            description="unallowlisted private marker",
            input_schema={"type": "object", "properties": {}},
            output_schema={},
        )
    )
    oauth_calls: list[int] = []
    received_cursors: list[str | None] = []
    dispatches: list[int] = []
    _install_fake_session(
        monkeypatch,
        tools,
        received_cursors=received_cursors,
        dispatches=dispatches,
    )

    result = metadata.run_pm2a_metadata_observation(
        attempt_id="e" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        oauth_factory=lambda: oauth_calls.append(1) or object(),
    )

    assert result.status is metadata.MetadataObservationStatus.CAPTURED_FOR_REVIEW
    assert result.reason == "SCHEMAS_CAPTURED_FOR_REVIEW_ONLY"
    assert result.evidence_file is not None
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    source = evidence["source"]
    retained_source_proof = json.loads(source["retained_source_proof_json"])
    reservation = json.loads(
        (
            tmp_path / f"arch152-pm2a-metadata-attempt-{'e' * 32}" / "attempt.json"
        ).read_text(encoding="ascii")
    )
    classifications = {
        item["tool_name"]: item
        for item in evidence["schema_qualification"]["tool_classifications"]
    }

    assert reservation["schema"] == "arch152-pm2a-metadata-attempt-reservation/v1"
    assert "selected_account_fingerprint" not in reservation
    assert source["source_certification_run_id"] == _SOURCE_RUN_ID
    assert retained_source_proof["artifact_id"] == 15455437586
    assert retained_source_proof["publication_range"]["head"] == _HEAD
    assert len(evidence["attempt_record_sha256"]) == 64
    assert evidence["automatic_retry"] == "FORBIDDEN"
    assert evidence["attempt_consumption"] == "CONSUMED_ON_RESERVATION"
    assert (
        evidence["provider_order_scope"] == "CURRENT_PROVIDER_ORDER_SCOPE_UNQUALIFIED"
    )
    assert evidence["schema_qualification"]["status"] == "COMPLETE"
    assert evidence["schema_qualification"]["pagination_complete"] is True
    assert evidence["schema_qualification"]["quarantined_tool_count"] == 1
    assert classifications["get_accounts"]["account_echo_status"] == "PRESENT"
    assert classifications["get_portfolio"]["account_echo_status"] == "ABSENT"
    for name in ("get_equity_positions", "get_equity_orders"):
        assert classifications[name]["account_echo_status"] == "ABSENT"
        assert classifications[name]["cursor_argument_status"] == "PRESENT"
        assert classifications[name]["cursor_response_status"] == "PRESENT"
    assert evidence["dispatch_attempts"] == {
        "read_tool": 0,
        "account_read": 0,
        "order_read": 0,
        "review": 0,
        "placement": 0,
        "cancellation": 0,
        "other_tool": 0,
    }
    assert evidence["provider_attempts"]["oauth_factory_invocation_attempts"] == 1
    assert evidence["provider_attempts"]["session_contexts_opened"] == 1
    assert evidence["provider_attempts"]["tools_list_call_attempts"] == 1
    assert evidence["provider_attempts"]["tools_list_pages_received"] == 1
    assert oauth_calls == [1]
    assert received_cursors == [None]
    assert dispatches == []
    assert "place_equity_order" not in result.evidence_file.read_text(encoding="ascii")
    assert "private marker" not in result.evidence_file.read_text(encoding="ascii")


def test_metadata_observer_exhausts_list_pages_with_one_session(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_custody(tmp_path, monkeypatch)
    tools = [_tool(name) for name in READ_TOOLS]
    received_cursors: list[str | None] = []
    page_cursors: dict[str | None, str | None] = {None: "page-2", "page-2": None}
    page_tools = {None: tools[:2], "page-2": tools[2:]}
    _install_fake_session(
        monkeypatch,
        tools,
        page_cursors=page_cursors,
        page_tools=page_tools,
        received_cursors=received_cursors,
    )

    result = metadata.run_pm2a_metadata_observation(
        attempt_id="f" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        oauth_factory=lambda: object(),
    )

    assert result.status is metadata.MetadataObservationStatus.CAPTURED_FOR_REVIEW
    assert received_cursors == [None, "page-2"]
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert evidence["provider_attempts"]["session_context_attempts"] == 1
    assert evidence["provider_attempts"]["session_contexts_opened"] == 1
    assert evidence["provider_attempts"]["tools_list_call_attempts"] == 2
    assert evidence["provider_attempts"]["tools_list_pages_received"] == 2


def test_metadata_observer_classifies_repeated_cursor_and_consumes_attempt(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_custody(tmp_path, monkeypatch)
    tools = [_tool(name) for name in READ_TOOLS]
    received_cursors: list[str | None] = []
    _install_fake_session(
        monkeypatch,
        tools,
        page_cursors={None: "repeat", "repeat": "repeat"},
        received_cursors=received_cursors,
    )
    oauth_calls: list[int] = []

    result = metadata.run_pm2a_metadata_observation(
        attempt_id="1" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        oauth_factory=lambda: oauth_calls.append(1) or object(),
    )

    assert result.status is metadata.MetadataObservationStatus.SCHEMA_MALFORMED
    assert received_cursors == [None, "repeat"]
    assert oauth_calls == [1]
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert evidence["automatic_retry"] == "FORBIDDEN"
    assert evidence["provider_attempts"]["tools_list_call_attempts"] == 2

    prepared_again = custody.prepare_pm2a_metadata_attempt(
        attempt_id="1" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
    )
    assert (
        prepared_again.status
        is custody.PM2AMetadataPreparationStatus.ATTEMPT_ALREADY_CONSUMED
    )


@pytest.mark.parametrize(
    ("request_deadline", "total_deadline", "delay", "expected_reason"),
    [
        (0.05, 0.3, 0.2, "TOOLS_LIST_REQUEST_DEADLINE_EXCEEDED"),
        (0.3, 0.05, 0.2, "TOTAL_DEADLINE_EXCEEDED"),
    ],
)
def test_metadata_observer_deadlines_are_bounded_and_ambiguous_no_retry(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    request_deadline: float,
    total_deadline: float,
    delay: float,
    expected_reason: str,
) -> None:
    _install_fake_custody(tmp_path, monkeypatch)
    monkeypatch.setattr(metadata, "METADATA_REQUEST_DEADLINE_SECONDS", request_deadline)
    monkeypatch.setattr(metadata, "METADATA_TOTAL_DEADLINE_SECONDS", total_deadline)
    _install_fake_session(
        monkeypatch,
        [_tool(name) for name in READ_TOOLS],
        delays={None: delay},
    )

    result = metadata.run_pm2a_metadata_observation(
        attempt_id="2" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        oauth_factory=lambda: object(),
    )

    assert result.status is metadata.MetadataObservationStatus.AMBIGUOUS
    assert result.reason == expected_reason
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert evidence["automatic_retry"] == "FORBIDDEN"
    assert evidence["provider_attempts"]["tools_list_call_attempts"] == 1
    assert evidence["provider_attempts"]["tools_list_pages_received"] == 0


def test_schema_page_ceiling_is_twenty_and_unallowlisted_names_are_not_saved(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_custody(tmp_path, monkeypatch)
    received_cursors: list[str | None] = []
    page_cursors: dict[str | None, str | None] = {None: "cursor-1"}
    for index in range(1, metadata.MAX_METADATA_LIST_PAGES):
        page_cursors[f"cursor-{index}"] = f"cursor-{index + 1}"
    _install_fake_session(
        monkeypatch,
        [],
        page_cursors=page_cursors,
        received_cursors=received_cursors,
    )

    result = metadata.run_pm2a_metadata_observation(
        attempt_id="3" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        oauth_factory=lambda: object(),
    )

    assert result.status is metadata.MetadataObservationStatus.SCHEMA_INCOMPLETE
    assert len(received_cursors) == metadata.MAX_METADATA_LIST_PAGES
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert evidence["provider_attempts"]["tools_list_call_attempts"] == 20
    assert evidence["provider_attempts"]["tools_list_pages_received"] == 20
    assert evidence["schema_qualification"]["tools_list_pages"] == 20


def test_late_oauth_factory_does_not_open_session_or_reach_tools_list(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_custody(tmp_path, monkeypatch)
    monkeypatch.setattr(metadata, "METADATA_TOTAL_DEADLINE_SECONDS", 0.05)
    monkeypatch.setattr(metadata, "METADATA_REQUEST_DEADLINE_SECONDS", 0.01)
    list_calls: list[str | None] = []
    _install_fake_session(
        monkeypatch,
        [_tool(name) for name in READ_TOOLS],
        received_cursors=list_calls,
    )
    oauth_calls: list[int] = []

    def late_oauth_factory() -> object:
        oauth_calls.append(1)
        sleep(0.1)
        return object()

    result = metadata.run_pm2a_metadata_observation(
        attempt_id="5" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        oauth_factory=late_oauth_factory,
    )

    assert result.status is metadata.MetadataObservationStatus.AMBIGUOUS
    assert result.reason == "TOTAL_DEADLINE_EXCEEDED"
    assert oauth_calls == [1]
    assert list_calls == []
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert evidence["provider_attempts"]["session_contexts_opened"] == 0
    assert evidence["provider_attempts"]["tools_list_call_attempts"] == 0
    assert evidence["automatic_retry"] == "FORBIDDEN"


def test_async_oauth_factory_timeout_does_not_open_session_or_reach_tools_list(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_custody(tmp_path, monkeypatch)
    monkeypatch.setattr(metadata, "METADATA_TOTAL_DEADLINE_SECONDS", 0.05)
    monkeypatch.setattr(metadata, "METADATA_REQUEST_DEADLINE_SECONDS", 0.01)
    list_calls: list[str | None] = []
    _install_fake_session(
        monkeypatch,
        [_tool(name) for name in READ_TOOLS],
        received_cursors=list_calls,
    )
    oauth_calls: list[int] = []

    async def late_async_oauth_factory() -> object:
        oauth_calls.append(1)
        await asyncio.sleep(0.1)
        return object()

    result = asyncio.run(
        metadata.run_pm2a_metadata_observation_async(
            attempt_id="a" * 32,
            expected_source_head=_HEAD,
            expected_source_tree=_TREE,
            source_certification_run_id=_SOURCE_RUN_ID,
            async_oauth_factory=late_async_oauth_factory,
        )
    )

    assert result.status is metadata.MetadataObservationStatus.AMBIGUOUS
    assert result.reason == "TOTAL_DEADLINE_EXCEEDED"
    assert oauth_calls == [1]
    assert list_calls == []
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert evidence["provider_attempts"]["oauth_factory_invocation_attempts"] == 1
    assert evidence["provider_attempts"]["session_contexts_opened"] == 0
    assert evidence["provider_attempts"]["tools_list_call_attempts"] == 0
    assert evidence["automatic_retry"] == "FORBIDDEN"


def test_async_oauth_factory_builds_auth_before_existing_session(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_custody(tmp_path, monkeypatch)
    received_oauth: list[object] = []
    _install_fake_session(
        monkeypatch,
        [_tool(name) for name in READ_TOOLS],
        received_oauth=received_oauth,
    )
    expected_oauth = object()

    async def build_oauth() -> object:
        await asyncio.sleep(0)
        return expected_oauth

    result = asyncio.run(
        metadata.run_pm2a_metadata_observation_async(
            attempt_id="b" * 32,
            expected_source_head=_HEAD,
            expected_source_tree=_TREE,
            source_certification_run_id=_SOURCE_RUN_ID,
            async_oauth_factory=build_oauth,
        )
    )

    assert result.status is metadata.MetadataObservationStatus.CAPTURED_FOR_REVIEW
    assert received_oauth == [expected_oauth]
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert evidence["provider_attempts"]["oauth_factory_invocation_attempts"] == 1
    assert evidence["provider_attempts"]["session_context_attempts"] == 1
    assert evidence["provider_attempts"]["session_contexts_opened"] == 1
    assert evidence["provider_attempts"]["tools_list_call_attempts"] == 1


def test_async_oauth_factory_cannot_open_session_after_suppressed_timeout_cancel(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_custody(tmp_path, monkeypatch)
    monkeypatch.setattr(metadata, "METADATA_TOTAL_DEADLINE_SECONDS", 0.02)
    monkeypatch.setattr(metadata, "METADATA_REQUEST_DEADLINE_SECONDS", 0.01)
    open_attempts: list[int] = []
    dispatches: list[int] = []
    _install_fake_session(
        monkeypatch,
        [_tool(name) for name in READ_TOOLS],
        open_attempts=open_attempts,
        dispatches=dispatches,
    )
    started = asyncio.Event()

    async def cancellation_suppressing_factory() -> object:
        started.set()
        try:
            await asyncio.sleep(0.2)
        except asyncio.CancelledError:
            await asyncio.sleep(0.05)
            return object()
        raise AssertionError("factory should have reached the total deadline")

    async def invoke() -> metadata.MetadataObservationResult:
        task = asyncio.create_task(
            metadata.run_pm2a_metadata_observation_async(
                attempt_id="d" * 32,
                expected_source_head=_HEAD,
                expected_source_tree=_TREE,
                source_certification_run_id=_SOURCE_RUN_ID,
                async_oauth_factory=cancellation_suppressing_factory,
            )
        )
        await started.wait()
        return await task

    result = asyncio.run(invoke())

    assert result.status is metadata.MetadataObservationStatus.AMBIGUOUS
    assert result.reason == "TOTAL_DEADLINE_EXCEEDED"
    assert open_attempts == []
    assert dispatches == []
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert evidence["provider_attempts"]["oauth_factory_invocation_attempts"] == 1
    assert evidence["provider_attempts"]["session_context_attempts"] == 1
    assert evidence["provider_attempts"]["session_contexts_opened"] == 0
    assert evidence["provider_attempts"]["tools_list_call_attempts"] == 0


def test_async_metadata_observer_cancellation_consumes_attempt_and_cleans_session(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_custody(tmp_path, monkeypatch)
    entered = asyncio.Event()
    release = asyncio.Event()
    closed = asyncio.Event()
    dispatches: list[int] = []

    class BlockingClient:
        async def list_tools(self, *, cursor: str | None) -> object:
            assert cursor is None
            entered.set()
            await release.wait()
            return SimpleNamespace(tools=[], next_cursor=None)

        async def call_tool(self, *_args: object, **_kwargs: object) -> object:
            dispatches.append(1)
            raise AssertionError("metadata observer must not dispatch provider tools")

    @asynccontextmanager
    async def open_fake(oauth_factory):
        oauth_factory()
        try:
            yield BlockingClient()
        finally:
            closed.set()

    monkeypatch.setattr(metadata, "open_robinhood_client", open_fake)

    async def invoke() -> None:
        task = asyncio.create_task(
            metadata.run_pm2a_metadata_observation_async(
                attempt_id="6" * 32,
                expected_source_head=_HEAD,
                expected_source_tree=_TREE,
                source_certification_run_id=_SOURCE_RUN_ID,
                oauth_factory=lambda: object(),
            )
        )
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert closed.is_set()

    asyncio.run(invoke())
    assert dispatches == []
    evidence_file = (
        tmp_path / f"arch152-pm2a-metadata-attempt-{'6' * 32}" / "evidence.json"
    )
    evidence = json.loads(evidence_file.read_text(encoding="ascii"))
    assert evidence["status"] == "AMBIGUOUS"
    assert evidence["reason"] == "OBSERVATION_CANCELLED"
    assert evidence["automatic_retry"] == "FORBIDDEN"
    prepared_again = custody.prepare_pm2a_metadata_attempt(
        attempt_id="6" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
    )
    assert (
        prepared_again.status
        is custody.PM2AMetadataPreparationStatus.ATTEMPT_ALREADY_CONSUMED
    )


def test_metadata_observer_sanitizes_session_cleanup_failure(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_custody(tmp_path, monkeypatch)
    _install_fake_session(
        monkeypatch,
        [_tool(name) for name in READ_TOOLS],
        cleanup_failure="cleanup-token-secret",
    )

    result = metadata.run_pm2a_metadata_observation(
        attempt_id="7" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        oauth_factory=lambda: object(),
    )

    assert result.status is metadata.MetadataObservationStatus.AMBIGUOUS
    assert result.reason == "PROVIDER_SESSION_OR_LIST_FAILED"
    assert result.evidence_file is not None
    raw = result.evidence_file.read_text(encoding="ascii")
    assert "cleanup-token-secret" not in raw
    evidence = json.loads(raw)
    assert evidence["provider_attempts"]["session_contexts_opened"] == 1
    assert evidence["provider_attempts"]["tools_list_call_attempts"] == 1
    assert evidence["dispatch_attempts"]["other_tool"] == 0


def test_metadata_observer_records_source_drift_during_attempt(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_custody(tmp_path, monkeypatch)
    source_checks = iter((True, False))
    monkeypatch.setattr(
        metadata,
        "pm2a_metadata_source_is_current",
        lambda _reservation: next(source_checks),
    )
    _install_fake_session(
        monkeypatch,
        [_tool(name) for name in READ_TOOLS],
    )

    result = metadata.run_pm2a_metadata_observation(
        attempt_id="8" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        oauth_factory=lambda: object(),
    )

    assert (
        result.status
        is metadata.MetadataObservationStatus.SOURCE_CHANGED_DURING_ATTEMPT
    )
    assert result.reason == "SOURCE_CHANGED_DURING_ATTEMPT"
    assert result.evidence_file is not None
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert evidence["source_stable_after_attempt"] is False
    assert evidence["provider_attempts"]["tools_list_call_attempts"] == 1


def test_metadata_observer_reports_evidence_write_failure_without_dispatch(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_custody(tmp_path, monkeypatch)
    dispatches: list[int] = []
    _install_fake_session(
        monkeypatch,
        [_tool(name) for name in READ_TOOLS],
        dispatches=dispatches,
    )
    monkeypatch.setattr(
        metadata,
        "write_pm2a_metadata_evidence",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("write-secret")),
    )

    result = metadata.run_pm2a_metadata_observation(
        attempt_id="9" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        oauth_factory=lambda: object(),
    )

    assert result.status is metadata.MetadataObservationStatus.EVIDENCE_WRITE_FAILURE
    assert result.reason == "EVIDENCE_WRITE_FAILURE"
    assert result.evidence_file is None
    assert dispatches == []


def test_source_mismatch_stops_before_session_or_oauth(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(custody, "_ATTEMPT_ROOT", tmp_path)
    monkeypatch.setattr(
        custody,
        "_capture_source_identity",
        lambda _profile, **_kwargs: _source(),
    )
    oauth_calls: list[int] = []

    result = metadata.run_pm2a_metadata_observation(
        attempt_id="4" * 32,
        expected_source_head="e" * 40,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        oauth_factory=lambda: oauth_calls.append(1) or object(),
    )

    assert result.status is metadata.MetadataObservationStatus.SOURCE_AUTHORITY_BLOCKED
    assert result.reason == "REVIEWED_SOURCE_MISMATCH"
    assert oauth_calls == []
    assert not list(tmp_path.glob("arch152-pm2a-metadata-attempt-*/attempt.json"))


def test_replaced_reservation_stops_before_provider_and_keeps_preprovider_status(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_custody(tmp_path, monkeypatch)
    prepared = custody.prepare_pm2a_metadata_attempt(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
    )
    reservation = prepared.reservation
    assert reservation is not None
    (reservation.attempt_directory / "attempt.json").write_text(
        "{}\n", encoding="ascii"
    )
    monkeypatch.setattr(
        metadata, "prepare_pm2a_metadata_attempt", lambda **_kwargs: prepared
    )
    oauth_calls: list[int] = []
    list_calls: list[str | None] = []
    _install_fake_session(
        monkeypatch,
        [_tool(name) for name in READ_TOOLS],
        received_cursors=list_calls,
    )

    result = metadata.run_pm2a_metadata_observation(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        oauth_factory=lambda: oauth_calls.append(1) or object(),
    )

    assert (
        result.status
        is metadata.MetadataObservationStatus.SOURCE_CHANGED_BEFORE_PROVIDER
    )
    assert result.evidence_file is None
    assert list_calls == []
    assert oauth_calls == []


def test_partial_reservation_failure_remains_consumed_and_nonretryable(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_custody(tmp_path, monkeypatch)
    reserve = custody._reserve_profile_attempt

    def reserve_then_report_failure(**kwargs):
        reserve(**kwargs)
        raise OSError("simulated fsync reporting failure")

    monkeypatch.setattr(
        custody, "_reserve_profile_attempt", reserve_then_report_failure
    )
    prepared = custody.prepare_pm2a_metadata_attempt(
        attempt_id="a" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
    )

    assert (
        prepared.status
        is custody.PM2AMetadataPreparationStatus.ATTEMPT_ALREADY_CONSUMED
    )
    assert prepared.reason == "ATTEMPT_RESERVATION_OUTCOME_UNKNOWN"
    attempt_directory = tmp_path / f"arch152-pm2a-metadata-attempt-{'a' * 32}"
    assert (attempt_directory / "attempt.json").is_file()
    retried = custody.prepare_pm2a_metadata_attempt(
        attempt_id="a" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
    )
    assert (
        retried.status is custody.PM2AMetadataPreparationStatus.ATTEMPT_ALREADY_CONSUMED
    )


def test_parent_persistence_preserves_ambiguity_when_source_changes(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_custody(tmp_path, monkeypatch)
    prepared = custody.prepare_pm2a_metadata_attempt(
        attempt_id="d" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
    )
    reservation = prepared.reservation
    assert reservation is not None
    monkeypatch.setattr(metadata, "pm2a_metadata_source_is_current", lambda _r: False)
    outcome = custody.PM2AMetadataAttemptOutcome(
        status="AMBIGUOUS",
        reason="WORKER_RESULT_INVALID",
        source_stable=True,
        oauth_factory_invocation_attempts=1,
        session_context_attempts=1,
        session_contexts_opened=1,
        tools_list_call_attempts=1,
        tools_list_pages_received=1,
        total_deadline_seconds=60.0,
        per_request_deadline_seconds=10.0,
        schema_qualification=None,
        tool_classifications=(),
    )

    result = metadata.persist_pm2a_metadata_outcome(
        reservation,
        outcome,
        deadline_monotonic_ns=1_000,
        monotonic_ns=lambda: 100,
    )

    assert result.status is metadata.MetadataObservationStatus.AMBIGUOUS
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert evidence["status"] == "AMBIGUOUS"
    assert evidence["reason"] == "WORKER_RESULT_INVALID"
    assert evidence["source_stable_after_attempt"] is False


def test_parent_persistence_rejects_capture_without_parent_facts(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_custody(tmp_path, monkeypatch)
    prepared = custody.prepare_pm2a_metadata_attempt(
        attempt_id="e" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
    )
    reservation = prepared.reservation
    assert reservation is not None
    outcome = custody.PM2AMetadataAttemptOutcome(
        status="CAPTURED_FOR_REVIEW",
        reason="SCHEMAS_CAPTURED_FOR_REVIEW_ONLY",
        source_stable=True,
        oauth_factory_invocation_attempts=1,
        session_context_attempts=1,
        session_contexts_opened=1,
        tools_list_call_attempts=1,
        tools_list_pages_received=1,
        total_deadline_seconds=60.0,
        per_request_deadline_seconds=10.0,
        schema_qualification=None,
        tool_classifications=(),
    )

    result = metadata.persist_pm2a_metadata_outcome(
        reservation,
        outcome,
        deadline_monotonic_ns=1_000,
        monotonic_ns=lambda: 100,
    )

    assert result.status is metadata.MetadataObservationStatus.AMBIGUOUS
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert evidence["status"] == "AMBIGUOUS"
    assert evidence["reason"] == "WORKER_RESULT_INVALID"
    assert evidence["provider_attempts"]["count_basis"] == "LOWER_BOUND"


def test_receipt_write_error_after_deadline_is_consumed_ambiguous(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_custody(tmp_path, monkeypatch)
    prepared = custody.prepare_pm2a_metadata_attempt(
        attempt_id="a" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
    )
    reservation = prepared.reservation
    assert reservation is not None

    class Clock:
        now = 100

        def __call__(self) -> int:
            return self.now

    clock = Clock()
    deadline_ns = 1_000
    evidence_path = reservation.attempt_directory / "evidence.json"
    receipt_path = reservation.attempt_directory / "completion-receipt.json"
    monkeypatch.setattr(
        metadata,
        "write_pm2a_metadata_evidence",
        lambda *_args, **_kwargs: (evidence_path, "b" * 64),
    )

    def receipt_write_expires(*_args, **_kwargs):
        clock.now = deadline_ns
        raise OSError("simulated late receipt flush")

    monkeypatch.setattr(
        metadata, "write_pm2a_metadata_completion_receipt", receipt_write_expires
    )
    outcome = custody.PM2AMetadataAttemptOutcome(
        status="SCHEMA_INCOMPLETE",
        reason="PROVIDER_SCHEMA_INCOMPLETE",
        source_stable=True,
        oauth_factory_invocation_attempts=1,
        session_context_attempts=1,
        session_contexts_opened=1,
        tools_list_call_attempts=1,
        tools_list_pages_received=1,
        total_deadline_seconds=60.0,
        per_request_deadline_seconds=10.0,
        schema_qualification=None,
        tool_classifications=(),
    )

    result = metadata.persist_pm2a_metadata_outcome(
        reservation,
        outcome,
        deadline_monotonic_ns=deadline_ns,
        monotonic_ns=clock,
    )

    assert result.status is metadata.MetadataObservationStatus.AMBIGUOUS
    assert result.reason == "SUPERVISOR_DEADLINE_EXCEEDED"
    assert result.evidence_file == evidence_path
    assert result.completion_receipt_file is None
    assert result.resume_qualified is False
    disk_only = metadata.MetadataObservationResult(
        metadata.MetadataObservationStatus.CAPTURED_FOR_REVIEW,
        "SCHEMAS_CAPTURED_FOR_REVIEW_ONLY",
        evidence_path,
        "b" * 64,
        receipt_path,
        "c" * 64,
    )
    assert disk_only.resume_qualified is False
    assert (reservation.attempt_directory / "attempt.json").is_file()


def test_worker_operation_uses_parent_source_witness_without_git_or_network_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_custody(tmp_path, monkeypatch)
    prepared = custody.prepare_pm2a_metadata_attempt(
        attempt_id="e" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
    )
    reservation = prepared.reservation
    assert reservation is not None
    claimed = custody._claim_pm2a_metadata_worker_attempt_from_parent_witness(
        attempt_id=reservation.attempt_id,
        expected_source_head=reservation.expected_source_head,
        expected_source_tree=reservation.expected_source_tree,
        source_certification_run_id=_SOURCE_RUN_ID,
        attempt_record_sha256=reservation.attempt_record_sha256,
    )
    assert claimed is not None
    _claimed_reservation, claim_digest = claimed
    deadline_ns = 10**12
    endpoint = "http://127.0.0.1:48765/robinhood/callback"
    witness = worker_contract._MetadataWorkerSourceWitness(
        attempt_id=reservation.attempt_id,
        expected_source_head=reservation.expected_source_head,
        expected_source_tree=reservation.expected_source_tree,
        source_certification_run_id=_SOURCE_RUN_ID,
        attempt_record_sha256=reservation.attempt_record_sha256,
        worker_claim_sha256=claim_digest,
        deadline_monotonic_ns=deadline_ns,
        loopback_redirect_uri=endpoint,
        source_root=reservation.source.repository,
        runtime_fingerprint="d" * 64,
        entry_sha256="e" * 64,
        executable_sha256="f" * 64,
        parent_source_verified=True,
        _issuer=worker_contract._WORKER_WITNESS_ISSUER,
    )

    def forbidden_subprocess(*_args, **_kwargs):
        pytest.fail("worker source witness validation must be subprocess-free")

    monkeypatch.setattr(custody.subprocess, "run", forbidden_subprocess)
    monkeypatch.setattr(
        custody,
        "pm2a_metadata_source_is_current",
        lambda *_args: pytest.fail("worker must not repeat parent GitHub proof"),
    )
    monkeypatch.setattr(
        metadata,
        "pm2a_metadata_source_is_current",
        lambda *_args: pytest.fail("worker operation must trust parent proof"),
    )
    oauth_calls: list[object] = []
    session_calls: list[object] = []

    class FakeClient:
        def __init__(self, guard) -> None:
            self.guard = guard

        async def list_tools(self, *, cursor: str | None) -> object:
            self.guard.validate_wire_request(
                "POST",
                ROBINHOOD_TRADING_MCP_URL,
                b'{"id":2,"jsonrpc":"2.0","method":"tools/list","params":{}}',
            )
            return SimpleNamespace(tools=[], next_cursor=None)

    @asynccontextmanager
    async def session_opener(oauth: object, guard):
        session_calls.append((oauth, guard))
        guard.begin_session()
        guard.validate_wire_request(
            "POST",
            ROBINHOOD_TRADING_MCP_URL,
            b'{"id":1,"jsonrpc":"2.0","method":"initialize","params":{}}',
        )
        guard.validate_wire_request(
            "POST",
            ROBINHOOD_TRADING_MCP_URL,
            b'{"jsonrpc":"2.0","method":"notifications/initialized"}',
        )
        try:
            yield FakeClient(guard)
        finally:
            guard.close_session()

    outcome = metadata.run_pm2a_metadata_worker_operation(
        reservation,
        deadline_ns,
        loopback_redirect_uri=endpoint,
        source_witness=witness,
        oauth_factory=lambda: oauth_calls.append(object()) or oauth_calls[-1],
        session_opener=session_opener,
        monotonic_ns=lambda: 100,
    )

    assert outcome.status == "SCHEMA_INCOMPLETE"
    assert outcome.source_stable is True
    assert outcome.oauth_factory_invocation_attempts == 1
    assert outcome.session_contexts_opened == 1
    assert outcome.tools_list_call_attempts == 1
    assert oauth_calls
    assert len(session_calls) == 1


def test_verified_acceptance_is_bound_to_exact_digests_paths_and_deadline(
    tmp_path: Path,
) -> None:
    attempt_id = "f" * 32
    attempt_directory = tmp_path / f"arch152-pm2a-metadata-attempt-{attempt_id}"
    evidence_path = attempt_directory / "evidence.json"
    receipt_path = attempt_directory / "completion-receipt.json"
    evidence_digest = "a" * 64
    receipt_digest = "b" * 64
    acceptance = metadata.VerifiedContemporaneousAcceptance(
        attempt_id=attempt_id,
        evidence_sha256=evidence_digest,
        completion_receipt_sha256=receipt_digest,
        deadline_monotonic_ns=1_000,
        evidence_return_monotonic_ns=400,
        receipt_return_monotonic_ns=400,
        evidence_file=evidence_path,
        completion_receipt_file=receipt_path,
        _issuer=metadata._ACCEPTANCE_ISSUER,
    )
    result = metadata.MetadataObservationResult(
        metadata.MetadataObservationStatus.CAPTURED_FOR_REVIEW,
        "SCHEMAS_CAPTURED_FOR_REVIEW_ONLY",
        evidence_path,
        evidence_digest,
        receipt_path,
        receipt_digest,
        acceptance,
    )

    assert result.resume_qualified
    assert not replace(result, evidence_sha256="c" * 64).resume_qualified
    assert not replace(result, completion_receipt_sha256="c" * 64).resume_qualified
    assert not replace(
        result, evidence_file=tmp_path / "other" / "evidence.json"
    ).resume_qualified
    assert not replace(
        result,
        verified_acceptance=replace(acceptance, receipt_return_monotonic_ns=1_000),
    ).resume_qualified
