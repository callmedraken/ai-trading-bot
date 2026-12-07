from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from trading_bot.portfolio_manager import qualification_attempt as custody
from trading_bot.portfolio_manager import windows_metadata_worker as worker_contract
from trading_bot.portfolio_manager import windows_metadata_worker_entry as worker_entry
from trading_bot.portfolio_manager.qualification_attempt import (
    PM2AMetadataAttemptOutcome,
    PM2AMetadataPreparationStatus,
    PMAccountScopeAttemptOutcome,
    claim_pm2a_metadata_worker_attempt,
    pm2a_metadata_worker_claim_sha256,
    prepare_pm2a_metadata_attempt,
)
from trading_bot.portfolio_manager.windows_metadata_worker import (
    MAX_REPLY_FRAME_BYTES,
    MAX_REQUEST_FRAME_BYTES,
    AccountScopeWorkerReply,
    MetadataWorkerProtocolError,
    MetadataWorkerReply,
    MetadataWorkerRequest,
    decode_account_scope_worker_reply,
    decode_metadata_worker_reply,
    decode_metadata_worker_request,
    encode_account_scope_worker_reply,
    encode_metadata_worker_reply,
    encode_metadata_worker_request,
    execute_metadata_worker_request,
)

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


def _install_custody(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(custody, "_resolve_attempt_root", lambda: tmp_path)
    monkeypatch.setattr(
        custody, "_capture_source_identity", lambda *_args, **_kwargs: _source()
    )
    monkeypatch.setattr(custody, "pm2a_metadata_source_is_current", lambda _r: True)


def _prepare(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _install_custody(tmp_path, monkeypatch)
    return prepare_pm2a_metadata_attempt(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
    )


def _request(reservation, deadline: int) -> MetadataWorkerRequest:
    return MetadataWorkerRequest(
        attempt_id=reservation.attempt_id,
        expected_source_head=reservation.expected_source_head,
        expected_source_tree=reservation.expected_source_tree,
        source_certification_run_id=_SOURCE_RUN_ID,
        attempt_record_sha256=reservation.attempt_record_sha256,
        deadline_monotonic_ns=deadline,
        loopback_redirect_uri="http://127.0.0.1:48765/robinhood/callback",
    )


def _outcome() -> PM2AMetadataAttemptOutcome:
    return PM2AMetadataAttemptOutcome(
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


class _Clock:
    def __init__(self, now: int = 10_000) -> None:
        self.now = now

    def __call__(self) -> int:
        return self.now


def test_worker_request_round_trips_only_canonical_bounded_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared = _prepare(tmp_path, monkeypatch)
    assert prepared.status is PM2AMetadataPreparationStatus.READY
    assert prepared.reservation is not None
    request = _request(prepared.reservation, 70_000)

    encoded = encode_metadata_worker_request(request)

    assert len(encoded) < 4096
    assert decode_metadata_worker_request(encoded) == request
    with pytest.raises(MetadataWorkerProtocolError):
        decode_metadata_worker_request(encoded[:-1])
    with pytest.raises(MetadataWorkerProtocolError):
        decode_metadata_worker_request(encoded + b"\n")
    with pytest.raises(MetadataWorkerProtocolError):
        decode_metadata_worker_request(b"x" * (MAX_REQUEST_FRAME_BYTES + 1))
    with pytest.raises(MetadataWorkerProtocolError):
        MetadataWorkerRequest(
            request.attempt_id,
            request.expected_source_head,
            request.expected_source_tree,
            request.source_certification_run_id,
            request.attempt_record_sha256,
            True,
            request.loopback_redirect_uri,
        )


def test_worker_reply_is_one_bounded_sanitized_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared = _prepare(tmp_path, monkeypatch)
    reservation = prepared.reservation
    assert reservation is not None
    reply = MetadataWorkerReply(
        attempt_id=reservation.attempt_id,
        expected_source_head=reservation.expected_source_head,
        expected_source_tree=reservation.expected_source_tree,
        source_certification_run_id=_SOURCE_RUN_ID,
        attempt_record_sha256=reservation.attempt_record_sha256,
        worker_claim_sha256="d" * 64,
        outcome=_outcome(),
    )

    encoded = encode_metadata_worker_reply(reply)

    assert len(encoded) <= MAX_REPLY_FRAME_BYTES
    assert decode_metadata_worker_reply(encoded) == reply
    for invalid in (
        encoded + b"\n",
        b"x" * (MAX_REPLY_FRAME_BYTES + 1),
    ):
        with pytest.raises(MetadataWorkerProtocolError):
            decode_metadata_worker_reply(invalid)


def test_account_scope_reply_identity_is_closed_redacted_and_profile_bound() -> None:
    outcome = worker_entry._empty_account_scope_outcome(
        PMAccountScopeAttemptOutcome,
        status="AMBIGUOUS",
        reason="WORKER_RESULT_INVALID",
        source_stable=False,
    )
    reply = AccountScopeWorkerReply(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        selected_account_fingerprint="e" * 64,
        attempt_record_sha256="f" * 64,
        worker_claim_sha256="1" * 64,
        outcome=outcome,
    )

    encoded = encode_account_scope_worker_reply(reply)
    assert decode_account_scope_worker_reply(encoded) == reply
    with pytest.raises(MetadataWorkerProtocolError) as account_decode_legacy:
        decode_metadata_worker_reply(encoded)
    assert "private-account-id" not in str(account_decode_legacy.value)

    stage2 = MetadataWorkerReply(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        attempt_record_sha256="2" * 64,
        worker_claim_sha256="3" * 64,
        outcome=_outcome(),
    )
    with pytest.raises(MetadataWorkerProtocolError):
        decode_account_scope_worker_reply(encode_metadata_worker_reply(stage2))

    for field, private_value in (
        ("attempt_id", "private-attempt-id"),
        ("selected_account_fingerprint", "private-account-id"),
        ("attempt_record_sha256", "private-attempt-hash"),
        ("worker_claim_sha256", "private-claim"),
    ):
        malformed = replace(reply, **{field: private_value})
        with pytest.raises(MetadataWorkerProtocolError) as rejected:
            encode_account_scope_worker_reply(malformed)
        assert private_value not in str(rejected.value)


def test_worker_claim_is_durable_before_injected_operation_and_create_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared = _prepare(tmp_path, monkeypatch)
    reservation = prepared.reservation
    assert reservation is not None
    request = _request(reservation, 70_000)
    clock = _Clock()
    calls: list[str] = []

    def operation(claimed_reservation, deadline: int):
        calls.append("operation")
        assert (claimed_reservation.attempt_directory / "worker-claim.json").is_file()
        assert deadline == request.deadline_monotonic_ns
        return _outcome()

    reply = execute_metadata_worker_request(
        request, operation=operation, monotonic_ns=clock
    )
    second = execute_metadata_worker_request(
        request, operation=operation, monotonic_ns=clock
    )

    assert reply is not None
    assert second is None
    assert calls == ["operation"]
    assert pm2a_metadata_worker_claim_sha256(reservation) == reply.worker_claim_sha256
    assert (
        claim_pm2a_metadata_worker_attempt(
            attempt_id=reservation.attempt_id,
            expected_source_head=_HEAD,
            expected_source_tree=_TREE,
            source_certification_run_id=_SOURCE_RUN_ID,
            attempt_record_sha256=reservation.attempt_record_sha256,
        )
        is None
    )


def test_expired_request_does_not_create_claim_or_enter_operation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared = _prepare(tmp_path, monkeypatch)
    reservation = prepared.reservation
    assert reservation is not None
    calls: list[str] = []
    request = _request(reservation, 9_999)

    def operation(*_args):
        calls.append("operation")
        return _outcome()

    reply = execute_metadata_worker_request(
        request, operation=operation, monotonic_ns=_Clock()
    )

    assert reply is None
    assert calls == []
    assert not (reservation.attempt_directory / "worker-claim.json").exists()


def test_late_operation_keeps_reservation_consumed_and_nonretryable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared = _prepare(tmp_path, monkeypatch)
    reservation = prepared.reservation
    assert reservation is not None
    request = _request(reservation, 20_000)
    clock = _Clock()
    calls: list[str] = []

    def late_operation(_reservation, _deadline: int):
        calls.append("operation")
        clock.now = request.deadline_monotonic_ns
        return _outcome()

    reply = execute_metadata_worker_request(
        request, operation=late_operation, monotonic_ns=clock
    )

    assert reply is None
    assert calls == ["operation"]
    assert pm2a_metadata_worker_claim_sha256(reservation) is not None
    assert (
        claim_pm2a_metadata_worker_attempt(
            attempt_id=reservation.attempt_id,
            expected_source_head=_HEAD,
            expected_source_tree=_TREE,
            source_certification_run_id=_SOURCE_RUN_ID,
            attempt_record_sha256=reservation.attempt_record_sha256,
        )
        is None
    )


def test_private_parent_witness_claim_is_disk_only_and_create_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared = _prepare(tmp_path, monkeypatch)
    reservation = prepared.reservation
    assert reservation is not None
    request = _request(reservation, 70_000)
    calls: list[object] = []

    def forbidden_subprocess(*_args, **_kwargs):
        pytest.fail("private worker claim must not start Git or another subprocess")

    monkeypatch.setattr(custody.subprocess, "run", forbidden_subprocess)
    monkeypatch.setattr(
        custody,
        "pm2a_metadata_source_is_current",
        lambda *_args: pytest.fail("private worker claim must trust parent witness"),
    )

    def operation(claimed_reservation, deadline, witness):
        calls.append((claimed_reservation, deadline, witness))
        return _outcome()

    kwargs = {
        "operation": operation,
        "monotonic_ns": _Clock(),
        "source_root": reservation.source.repository,
        "runtime_fingerprint": "d" * 64,
        "entry_sha256": "e" * 64,
        "executable_sha256": "f" * 64,
    }
    reply = worker_contract._execute_metadata_worker_request_from_parent_witness(
        request, **kwargs
    )
    second = worker_contract._execute_metadata_worker_request_from_parent_witness(
        request, **kwargs
    )

    assert reply is not None
    assert second is None
    assert len(calls) == 1
    witness = calls[0][2]
    assert witness.parent_source_verified is True
    assert witness.worker_claim_sha256 == reply.worker_claim_sha256
    assert (reservation.attempt_directory / "worker-claim.json").is_file()


def test_account_scope_worker_reply_v2_round_trips_and_rejects_bad_diagnostics() -> (
    None
):
    diag = custody.PMAccountScopeTransportDiagnostics(
        phase="INITIALIZE",
        session_response_validated=False,
        http_status_class="HTTP_200",
        media_type_class="SSE",
        content_encoding_class="IDENTITY",
        validation_stage="JSONRPC_CORRELATION",
        rejection_detail="JSONRPC_ID_MISMATCH",
        count_basis="EXACT_LOCAL_OBSERVED",
        observed_response_bytes=128,
        observed_sse_events=1,
        observed_sse_messages=1,
        json_responses_validated=0,
        sse_responses_validated=0,
    )
    outcome = custody.PMAccountScopeAttemptOutcome(
        status="AMBIGUOUS",
        reason="ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED",
        source_stable=True,
        schema_status="NOT_ATTEMPTED",
        schema_pages=0,
        schema_tool_count=0,
        tools_list_call_attempts=0,
        schema_counts_exact=True,
        account_selection_bound=False,
        raw_response_correlation_status="REJECTED",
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
        request_counts_exact=True,
        account_bound_call_count=0,
        account_count=0,
        eligible_account_count=0,
        position_pages=0,
        position_count=0,
        order_pages=0,
        order_count=0,
        quote_call_count=0,
        portfolio_values_available=None,
        quotes_fresh=None,
        portfolio_echo_observed=None,
        position_echo_observed=None,
        order_echo_observed=None,
        position_feed_complete=False,
        order_feed_complete=False,
        transport_diagnostics=diag,
    )
    reply = worker_contract.AccountScopeWorkerReply(
        attempt_id="a" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        selected_account_fingerprint="b" * 64,
        attempt_record_sha256="c" * 64,
        worker_claim_sha256="d" * 64,
        outcome=outcome,
    )
    raw = worker_contract.encode_account_scope_worker_reply(reply)
    decoded = worker_contract.decode_account_scope_worker_reply(raw)
    assert decoded == reply
    assert b'"schema":"arch152-pm-account-scope-worker-reply/v2"' in raw

    saturated_diag = custody.PMAccountScopeTransportDiagnostics(
        phase="INITIALIZE",
        session_response_validated=False,
        http_status_class="HTTP_200",
        media_type_class="SSE",
        content_encoding_class="IDENTITY",
        validation_stage="RESPONSE_BODY_READ",
        rejection_detail="RESPONSE_BYTES_EXCEEDED",
        count_basis="LOWER_BOUND_SATURATED_LOCAL_OBSERVED",
        observed_response_bytes=2_097_153,
        observed_sse_events=0,
        observed_sse_messages=0,
        json_responses_validated=0,
        sse_responses_validated=0,
    )
    saturated_reply = worker_contract.AccountScopeWorkerReply(
        attempt_id="a" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        selected_account_fingerprint="b" * 64,
        attempt_record_sha256="c" * 64,
        worker_claim_sha256="d" * 64,
        outcome=custody.PMAccountScopeAttemptOutcome(
            **{
                **{
                    k: getattr(outcome, k)
                    for k in outcome.__dataclass_fields__
                    if k != "transport_diagnostics"
                },
                "reason": "ACCOUNT_SCOPE_RESPONSE_TOO_LARGE",
                "transport_diagnostics": saturated_diag,
            }
        ),
    )
    assert (
        worker_contract.decode_account_scope_worker_reply(
            worker_contract.encode_account_scope_worker_reply(saturated_reply)
        )
        == saturated_reply
    )

    bad_diag = custody.PMAccountScopeTransportDiagnostics(
        phase="INITIALIZE",
        rejection_detail="ARBITRARY_SERVER_TEXT",
    )
    bad_reply = worker_contract.AccountScopeWorkerReply(
        attempt_id="a" * 32,
        expected_source_head=_HEAD,
        expected_source_tree=_TREE,
        source_certification_run_id=_SOURCE_RUN_ID,
        selected_account_fingerprint="b" * 64,
        attempt_record_sha256="c" * 64,
        worker_claim_sha256="d" * 64,
        outcome=custody.PMAccountScopeAttemptOutcome(
            **{
                **{
                    k: getattr(outcome, k)
                    for k in outcome.__dataclass_fields__
                    if k != "transport_diagnostics"
                },
                "transport_diagnostics": bad_diag,
            }
        ),
    )
    with pytest.raises(worker_contract.MetadataWorkerProtocolError):
        worker_contract.encode_account_scope_worker_reply(bad_reply)
