from __future__ import annotations

import hashlib
import http.client
import json
import socket
import subprocess
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from scripts.current_source_authority import PublicationRange

from scripts import checkpoint_runner as runner
from trading_bot.portfolio_manager import sec_document_acquisition as sec
from trading_bot.portfolio_manager import sec_native_observation as native_sec
from trading_bot.portfolio_manager.sec_native_observation import (
    SECSourceAdmission,
    validate_sec_source_admission_record_bytes,
)

NOW = datetime(2026, 11, 28, 20, 0, tzinfo=UTC)
HEAD = "1" * 40
TREE = "2" * 40
CIK = "0000320193"
ACCESSION = "0000320193-26-000026"
ARCHIVE = "https://www.sec.gov/Archives/edgar/data/320193/000032019326000026"


def _plan(**changes: object) -> sec.SECDocumentAcquisitionPlan:
    values: dict[str, object] = {
        "expected_source_head": HEAD,
        "expected_source_tree": TREE,
        "issuer_cik": CIK,
        "accession": ACCESSION,
        "filing_form": "10-K",
        "filing_date": datetime(2026, 11, 3).date(),
        "period_end": datetime(2026, 9, 26).date(),
        "index_url": f"{ARCHIVE}/{ACCESSION}-index.htm",
        "original_document_name": "aapl-20260926.htm",
        "original_document_sequence": "1",
        "original_document_type": "10-K",
        "original_document_description": "10-K",
        "original_document_url": f"{ARCHIVE}/aapl-20260926.htm",
        "instance_document_name": "aapl-20260926_htm.xml",
        "instance_document_sequence": "109",
        "instance_document_type": "XML",
        "instance_document_description": "EXTRACTED XBRL INSTANCE DOCUMENT",
        "instance_document_url": f"{ARCHIVE}/aapl-20260926_htm.xml",
        "instance_document_size_bytes": 7,
        "user_agent": "AI Trading Bot research contact@example.com",
    }
    values.update(changes)
    return sec.SECDocumentAcquisitionPlan(**values)  # type: ignore[arg-type]


def _index(
    plan: sec.SECDocumentAcquisitionPlan,
    *,
    cik: str | None = CIK,
    form: str | None = "10-K",
    accession: str = ACCESSION,
    filing_date: str = "2026-11-03",
    period_end: str = "2026-09-26",
    generated_href: str | None = None,
    generated_description: str | None = None,
    generated_name: str | None = None,
    filer_ciks: tuple[str, ...] | None = None,
    form_headers: tuple[str, ...] | None = None,
    legacy_cik: str | None = None,
    legacy_form: str | None = None,
) -> bytes:
    generated_href = generated_href or plan.instance_document_url
    generated_description = generated_description or plan.instance_document_description
    generated_name = generated_name or plan.instance_document_name
    if filer_ciks is None:
        filer_ciks = (cik,) if cik is not None else ()
    if form_headers is None:
        form_headers = (form,) if form is not None else ()
    accession_path = plan.accession.replace("-", "")
    original_viewer_href = (
        f"/ix?doc=/Archives/edgar/data/320193/{accession_path}/"
        f"{plan.original_document_name}"
    )
    form_markup = "\n".join(
        f'<div id="formName"><strong>Form {value}</strong> - Annual report: </div>'
        for value in form_headers
    )
    filer_markup = "\n".join(
        '<span class="companyName">Apple Inc. (Filer) '
        '<acronym title="Central Index Key">CIK</acronym>: '
        f'<a href="/cgi-bin/browse-edgar?CIK={value}">'
        f"{value} (see all company filings)</a></span>"
        for value in filer_ciks
    )
    legacy_metadata = "\n".join(
        value
        for value in (
            (
                f'<div class="formLabel">CIK</div>'
                f'<div class="formValue">{legacy_cik}</div>'
            )
            if legacy_cik is not None
            else "",
            (
                f'<div class="formLabel">Form</div>'
                f'<div class="formValue">{legacy_form}</div>'
            )
            if legacy_form is not None
            else "",
        )
        if value
    )
    body = f"""<!doctype html>
<html><body>
{form_markup}
<div class="formLabel">Accession Number</div><div class="formValue">{accession}</div>
<div class="infoHead">Filing Date</div><div class="info">{filing_date}</div>
<div class="infoHead">Period of Report</div><div class="info">{period_end}</div>
<div class="infoHead">Accepted</div><div class="info">2026-11-03 08:05:15</div>
{filer_markup}
{legacy_metadata}
<table class="tableFile" summary="Document Format Files">
<tr><th>Seq</th><th>Description</th><th>Document</th><th>Type</th><th>Size</th></tr>
<tr><td>1</td><td>{plan.original_document_description}</td>
<td><a href="{original_viewer_href}">{plan.original_document_name}</a></td>
<td>{plan.original_document_type}</td><td>2,147,001</td></tr>
</table>
<table class="tableFile" summary="Data Files">
<tr><th>Seq</th><th>Description</th><th>Document</th><th>Type</th><th>Size</th></tr>
<tr><td>{plan.instance_document_sequence}</td><td>{generated_description}</td>
<td><a href="{generated_href}">{generated_name}</a></td>
<td>XML</td><td>{plan.instance_document_size_bytes:,}</td></tr>
</table>
</body></html>"""
    return body.encode("utf-8")


def _admission(plan: sec.SECDocumentAcquisitionPlan) -> SECSourceAdmission:
    evidence = b"synthetic source admission record"
    return SECSourceAdmission(
        source_head=plan.expected_source_head,
        source_tree=plan.expected_source_tree,
        feature="PASS",
        prospective_develop="PASS",
        evidence_sha256=hashlib.sha256(evidence).hexdigest(),
        evidence_path="synthetic-admission.json",
        evidence_bytes=evidence,
    )


def _authorization(
    plan: sec.SECDocumentAcquisitionPlan,
    admission: SECSourceAdmission,
    *,
    expires_at: datetime | None = None,
) -> sec.SECDocumentAuthorization:
    evidence = b"synthetic effect review record"
    return sec.SECDocumentAuthorization(
        authorization_id="test-review-1",
        approved_plan_id=plan.plan_id,
        approved_source_head=plan.expected_source_head,
        approved_source_tree=plan.expected_source_tree,
        approved_attempt_id=plan.attempt_id,  # type: ignore[arg-type]
        source_admission_sha256=admission.evidence_sha256,
        reviewed_by="test-reviewer",
        issued_at=NOW - timedelta(minutes=1),
        expires_at=expires_at or NOW + timedelta(minutes=10),
        review_record_sha256=hashlib.sha256(evidence).hexdigest(),
        authorization_record_path="synthetic-effect-authorization.json",
        authorization_record_bytes=evidence,
    )


def _response(
    url: str, body: bytes, content_type: str, received_at: datetime = NOW
) -> sec.SECDocumentTransportResponse:
    return sec.SECDocumentTransportResponse(
        status_code=200,
        content_type=content_type,
        content_encoding="identity",
        body=body,
        final_url=url,
        received_at=received_at,
        declared_content_length=str(len(body)),
        body_complete=True,
    )


def _open_wire_response(
    wire_bytes: bytes, *, close_peer: bool = True
) -> tuple[http.client.HTTPResponse, socket.socket, socket.socket]:
    client, peer = socket.socketpair()
    connection = http.client.HTTPConnection("inert.invalid")
    connection.sock = client
    connection.putrequest("GET", "/")
    connection.putheader("Connection", "close")
    connection.endheaders()
    peer.recv(64 * 1024)
    peer.sendall(wire_bytes)
    if close_peer:
        peer.close()
    response = connection.getresponse()
    return response, client, peer


def _read_wire_response(
    response: http.client.HTTPResponse,
    *,
    max_bytes: int = 100,
    timeout_seconds: int = 1,
    total_time_limit_seconds: float = 1.0,
    read_chunk_size: int = 64 * 1024,
) -> bytes:
    declared_length = response.getheader("Content-Length")
    return sec.read_bounded_sec_document_response_body(
        response,
        timeout_seconds=timeout_seconds,
        deadline=time.monotonic() + total_time_limit_seconds,
        max_bytes=max_bytes,
        declared_content_length=(
            int(declared_length) if declared_length is not None else None
        ),
        response_metadata={"status_code": response.status},
        read_chunk_size=read_chunk_size,
    )


class _ControlledMonotonic:
    def __init__(self, current: float = 0.0) -> None:
        self.current = current

    def __call__(self) -> float:
        return self.current


class _InertReadSocket:
    def __init__(self) -> None:
        self.timeouts: list[float | None] = []

    def settimeout(self, value: float | None) -> None:
        self.timeouts.append(value)


class _ScriptedResponse:
    def __init__(
        self,
        response_socket: _InertReadSocket,
        read_actions: list[object],
        *,
        length: int = 4,
    ) -> None:
        self.fp = SimpleNamespace(raw=SimpleNamespace(_sock=response_socket))
        self.length = length
        self.read_actions = list(read_actions)
        self.read_sizes: list[int] = []

    def isclosed(self) -> bool:
        return False

    def read(self, size: int) -> bytes:
        self.read_sizes.append(size)
        action = self.read_actions.pop(0)
        if callable(action):
            action = action()
        if isinstance(action, BaseException):
            raise action
        assert isinstance(action, bytes)
        return action


def _read_scripted_response(
    response: _ScriptedResponse,
    *,
    timeout_seconds: int,
    deadline: float,
) -> bytes:
    return sec.read_bounded_sec_document_response_body(
        response,  # type: ignore[arg-type]
        timeout_seconds=timeout_seconds,
        deadline=deadline,
        max_bytes=4,
        declared_content_length=4,
        response_metadata={"status_code": 200},
    )


def _use_controlled_clock(
    monkeypatch: pytest.MonkeyPatch, clock: _ControlledMonotonic
) -> None:
    monkeypatch.setattr(sec, "time", SimpleNamespace(monotonic=clock))


def test_bounded_http_response_reader_completes_content_length_close_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timeout_calls: list[int] = []
    settimeout = socket.socket.settimeout

    def record_settimeout(sock: socket.socket, value: float | None) -> None:
        timeout_calls.append(sock.fileno())
        settimeout(sock, value)

    monkeypatch.setattr(socket.socket, "settimeout", record_settimeout)
    response, client, peer = _open_wire_response(
        b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\nConnection: close\r\n\r\nabc"
    )
    try:
        assert _read_wire_response(response, max_bytes=3) == b"abc"
        assert response.isclosed()
        assert len(timeout_calls) == 1
    finally:
        response.close()
        client.close()
        peer.close()


def test_bounded_http_response_reader_supports_multiple_content_length_reads() -> None:
    response, client, peer = _open_wire_response(
        b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nConnection: close\r\n\r\nabcde"
    )
    try:
        assert _read_wire_response(response, max_bytes=5, read_chunk_size=2) == b"abcde"
        assert response.isclosed()
    finally:
        response.close()
        client.close()
        peer.close()


def test_bounded_http_response_reader_completes_valid_chunked_response() -> None:
    response, client, peer = _open_wire_response(
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
        b"2\r\nab\r\n3\r\ncde\r\n0\r\n\r\n"
    )
    try:
        assert _read_wire_response(response, max_bytes=5, read_chunk_size=2) == b"abcde"
        assert response.isclosed()
    finally:
        response.close()
        client.close()
        peer.close()


def test_bounded_http_response_reader_accepts_bounded_close_delimited_response() -> (
    None
):
    response, client, peer = _open_wire_response(
        b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\nabc"
    )
    try:
        assert _read_wire_response(response, max_bytes=3) == b"abc"
        assert response.isclosed()
    finally:
        response.close()
        client.close()
        peer.close()


def test_bounded_http_response_reader_rejects_already_closed_response() -> None:
    response, client, peer = _open_wire_response(
        b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\nabc"
    )
    response.close()
    try:
        with pytest.raises(sec.SECDocumentTransportFailure) as error:
            _read_wire_response(response)
        assert error.value.reason_code == "HTTP_RESPONSE_CLOSED_BEFORE_BODY_COMPLETION"
        assert error.value.partial_body == b""
        assert error.value.response_bytes_received == 0
    finally:
        response.close()
        client.close()
        peer.close()


def test_bounded_http_response_reader_rejects_response_over_byte_limit() -> None:
    response, client, peer = _open_wire_response(
        b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\nabcd"
    )
    try:
        with pytest.raises(sec.SECDocumentTransportFailure) as error:
            _read_wire_response(response, max_bytes=3)
        assert error.value.reason_code == "RESPONSE_BYTES_EXCEED_PLAN_BOUND"
        assert error.value.partial_body == b"abcd"
        assert error.value.response_bytes_received == 4
    finally:
        response.close()
        client.close()
        peer.close()


def test_bounded_http_response_reader_rejects_truncated_content_length() -> None:
    response, client, peer = _open_wire_response(
        b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\nConnection: close\r\n\r\nabc"
    )
    try:
        with pytest.raises(sec.SECDocumentTransportFailure) as error:
            _read_wire_response(response)
        assert error.value.reason_code == "CONTENT_LENGTH_MISMATCH"
        assert error.value.partial_body == b"abc"
        assert error.value.response_bytes_received == 3
    finally:
        response.close()
        client.close()
        peer.close()


@pytest.mark.parametrize(
    "chunked_body",
    [b"Z\r\ninvalid\r\n0\r\n\r\n", b"3\r\nab"],
)
def test_bounded_http_response_reader_rejects_malformed_or_truncated_chunked_body(
    chunked_body: bytes,
) -> None:
    response, client, peer = _open_wire_response(
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
        + chunked_body
    )
    try:
        with pytest.raises(sec.SECDocumentTransportFailure):
            _read_wire_response(response)
    finally:
        response.close()
        client.close()
        peer.close()


def test_bounded_http_response_reader_preserves_bytes_before_socket_timeout() -> None:
    response, client, peer = _open_wire_response(
        b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\nConnection: close\r\n\r\nab",
        close_peer=False,
    )
    try:
        with pytest.raises(sec.SECDocumentTransportFailure) as error:
            _read_wire_response(
                response,
                timeout_seconds=0.05,
                total_time_limit_seconds=2.0,
                read_chunk_size=2,
            )
        assert error.value.reason_code in {
            "SOCKET_READ_TIMEOUT",
            "TOTAL_TIME_LIMIT_REACHED_DURING_BODY_READ",
        }
        assert error.value.partial_body == b"ab"
        assert error.value.response_bytes_received == 2
    finally:
        response.close()
        client.close()
        peer.close()


def test_bounded_http_response_reader_rejects_deadline_before_first_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _ControlledMonotonic(5.0)
    _use_controlled_clock(monkeypatch, clock)
    response_socket = _InertReadSocket()
    response = _ScriptedResponse(response_socket, [b"abcd"])

    with pytest.raises(sec.SECDocumentTransportFailure) as error:
        _read_scripted_response(response, timeout_seconds=10, deadline=5.0)

    assert error.value.reason_code == "TOTAL_TIME_LIMIT_REACHED_DURING_BODY_READ"
    assert error.value.partial_body == b""
    assert error.value.response_bytes_received == 0
    assert response_socket.timeouts == []
    assert response.read_sizes == []


@pytest.mark.parametrize(
    (
        "timeout_seconds",
        "deadline",
        "handled_at",
        "expected_reason",
        "expected_socket_timeout",
    ),
    [
        (10, 2.0, 1.999, "TOTAL_TIME_LIMIT_REACHED_DURING_BODY_READ", 2.0),
        (10, 2.0, 2.0, "TOTAL_TIME_LIMIT_REACHED_DURING_BODY_READ", 2.0),
        (10, 2.0, 2.001, "TOTAL_TIME_LIMIT_REACHED_DURING_BODY_READ", 2.0),
        (1, 5.0, 0.5, "SOCKET_READ_TIMEOUT", 1.0),
        (1, 5.0, 5.0, "TOTAL_TIME_LIMIT_REACHED_DURING_BODY_READ", 1.0),
        (1, 5.0, 5.001, "TOTAL_TIME_LIMIT_REACHED_DURING_BODY_READ", 1.0),
        (1, 1.0, 0.5, "TOTAL_TIME_LIMIT_REACHED_DURING_BODY_READ", 1.0),
    ],
)
def test_bounded_http_response_reader_timeout_uses_selected_bound_and_handler_clock(
    monkeypatch: pytest.MonkeyPatch,
    timeout_seconds: int,
    deadline: float,
    handled_at: float,
    expected_reason: str,
    expected_socket_timeout: float,
) -> None:
    clock = _ControlledMonotonic()

    def timeout_after_partial() -> BaseException:
        clock.current = handled_at
        error = TimeoutError("inert timeout")
        error.partial = b"c"  # type: ignore[attr-defined]
        return error

    _use_controlled_clock(monkeypatch, clock)
    response_socket = _InertReadSocket()
    response = _ScriptedResponse(response_socket, [b"ab", timeout_after_partial])

    with pytest.raises(sec.SECDocumentTransportFailure) as error:
        _read_scripted_response(
            response,
            timeout_seconds=timeout_seconds,
            deadline=deadline,
        )

    assert error.value.reason_code == expected_reason
    assert error.value.partial_body == b"abc"
    assert error.value.response_bytes_received == 3
    assert response_socket.timeouts == [
        expected_socket_timeout,
        expected_socket_timeout,
    ]
    assert response.read_sizes == [5, 3]
    assert response.read_actions == []


def test_bounded_http_response_reader_preserves_partial_bytes_on_socket_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _ControlledMonotonic()
    _use_controlled_clock(monkeypatch, clock)
    response_socket = _InertReadSocket()
    failure = OSError("inert socket failure")
    failure.partial = b"bc"  # type: ignore[attr-defined]
    response = _ScriptedResponse(response_socket, [b"a", failure])

    with pytest.raises(sec.SECDocumentTransportFailure) as error:
        _read_scripted_response(response, timeout_seconds=1, deadline=5.0)

    assert error.value.reason_code == "SOCKET_READ_FAILED"
    assert error.value.partial_body == b"abc"
    assert error.value.response_bytes_received == 3
    assert response_socket.timeouts == [1, 1]
    assert response.read_sizes == [5, 4]
    assert response.read_actions == []


def test_bounded_http_response_reader_rejects_successful_read_crossing_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _ControlledMonotonic()

    def successful_read_after_deadline() -> bytes:
        clock.current = 1.0
        return b"ab"

    _use_controlled_clock(monkeypatch, clock)
    response_socket = _InertReadSocket()
    response = _ScriptedResponse(response_socket, [successful_read_after_deadline])

    with pytest.raises(sec.SECDocumentTransportFailure) as error:
        _read_scripted_response(response, timeout_seconds=10, deadline=1.0)

    assert error.value.reason_code == "TOTAL_TIME_LIMIT_REACHED_DURING_BODY_READ"
    assert error.value.partial_body == b"ab"
    assert error.value.response_bytes_received == 2
    assert response_socket.timeouts == [1.0]
    assert response.read_sizes == [5]
    assert response.read_actions == []


def test_plan_uses_canonical_identity_and_distinguishes_generated_instance() -> None:
    plan = _plan()
    manifest = plan.to_manifest()
    assert manifest["plan_id"] == plan.plan_id
    assert manifest["request_count"] == 2
    assert plan.requested_endpoints == (plan.index_url, plan.instance_document_url)
    assert manifest["original_document"]["provenance"] == (
        "ORIGINAL_FILER_SUBMITTED_INLINE_XBRL_DOCUMENT"
    )
    assert manifest["generated_instance"]["artifact_kind"] == (
        "SEC_GENERATED_EXTRACTED_XBRL_INSTANCE"
    )
    assert manifest["generated_instance"]["provenance"] == (
        "SEC_GENERATED_EXTRACTED_INSTANCE_NOT_ORIGINAL_EX101_INS"
    )
    assert plan.attempt_id == sec.canonical_sec_document_attempt_id(plan)


def test_custody_output_override_cannot_change_canonical_attempt_identity(
    tmp_path: Path,
) -> None:
    plan = _plan()
    first = sec.SECDocumentFileEvidenceStore(plan, root_override=tmp_path / "first")
    second = sec.SECDocumentFileEvidenceStore(plan, root_override=tmp_path / "second")

    assert first.attempt_root != second.attempt_root
    assert plan.attempt_id == sec.canonical_sec_document_attempt_id(plan)
    assert plan.plan_id == _plan().plan_id
    assert not sec.is_valid_sec_document_production_boundary(plan, first)
    assert sec.is_valid_sec_document_production_boundary(
        plan, sec.SECDocumentFileEvidenceStore(plan)
    )


def test_plan_accepts_exact_10q_document_pair() -> None:
    plan = _plan(
        filing_form="10-Q",
        original_document_name="aapl-20260627.htm",
        original_document_type="10-Q",
        original_document_description="10-Q",
        original_document_url=f"{ARCHIVE}/aapl-20260627.htm",
        instance_document_name="aapl-20260627_htm.xml",
        instance_document_url=f"{ARCHIVE}/aapl-20260627_htm.xml",
    )
    assert plan.filing_form == "10-Q"


def test_index_verification_proves_exact_original_and_generated_rows() -> None:
    plan = _plan()
    verification = sec.verify_sec_filing_index(_index(plan), plan)
    assert verification["issuer_cik"] == CIK
    assert verification["accession"] == ACCESSION
    assert verification["filing_form"] == "10-K"
    assert verification["index_header"]["issuer_cik_source"] == "SEC_FILER_IDENTITY"
    assert verification["index_header"]["filing_form_source"] == "SEC_FILING_HEADER"
    assert verification["index_header"]["accession_source"] == "SEC_INDEX_HEADER"
    assert verification["index_header"]["accepted_raw"] == "2026-11-03 08:05:15"
    assert verification["index_header"]["accepted_is_publication_time"] is False
    assert verification["generated_instance"]["sequence"] == "109"
    assert verification["generated_instance"]["artifact_kind"] == (
        "SEC_GENERATED_EXTRACTED_XBRL_INSTANCE"
    )
    assert verification["generated_instance"]["provenance"] == (
        "SEC_GENERATED_EXTRACTED_INSTANCE_NOT_ORIGINAL_EX101_INS"
    )
    assert verification["verified_before_instance_request_intent"] is True


@pytest.mark.parametrize(
    ("kwargs", "expected_code"),
    [
        ({"cik": "0000320194"}, "INDEX_HEADER_CIK_MISMATCH"),
        ({"form": "10-Q"}, "INDEX_HEADER_FORM_MISMATCH"),
        ({"accession": "0000320193-26-000027"}, "INDEX_HEADER_ACCESSION_MISMATCH"),
        ({"filing_date": "2026-11-04"}, "INDEX_HEADER_FILING_DATE_MISMATCH"),
        ({"period_end": "2026-09-27"}, "INDEX_HEADER_PERIOD_MISMATCH"),
        (
            {"generated_description": "EX-101.INS"},
            "EXACT_DOCUMENT_ROWS_NOT_UNIQUE",
        ),
        (
            {"generated_href": f"{ARCHIVE}/other-accession/aapl-20260926_htm.xml"},
            "GENERATED_INSTANCE_PATH_MISMATCH",
        ),
    ],
)
def test_index_verification_rejects_wrong_header_or_document_row(
    kwargs: dict[str, str], expected_code: str
) -> None:
    plan = _plan()
    with pytest.raises(sec.SECDocumentAcquisitionError, match=expected_code):
        sec.verify_sec_filing_index(_index(plan, **kwargs), plan)


@pytest.mark.parametrize(
    ("kwargs", "expected_code"),
    [
        ({"cik": None, "legacy_cik": CIK}, "INDEX_FILER_CIK_MISSING"),
        ({"filer_ciks": (CIK, CIK)}, "INDEX_FILER_CIK_NOT_UNIQUE"),
        (
            {"filer_ciks": (CIK, "0000320194")},
            "INDEX_FILER_CIK_NOT_UNIQUE",
        ),
        (
            {"legacy_cik": "0000320194"},
            "INDEX_CIK_METADATA_CONFLICT",
        ),
        ({"form_headers": ()}, "INDEX_FILING_HEADER_FORM_MISSING"),
        (
            {"form_headers": ("10-K", "10-K")},
            "INDEX_FILING_HEADER_FORM_NOT_UNIQUE",
        ),
        (
            {"legacy_form": "10-Q"},
            "INDEX_FORM_METADATA_CONFLICT",
        ),
        (
            {"form_headers": (), "legacy_form": "10-K"},
            "INDEX_FILING_HEADER_FORM_MISSING",
        ),
    ],
)
def test_index_verification_requires_unique_filer_and_filing_header_metadata(
    kwargs: dict[str, object], expected_code: str
) -> None:
    plan = _plan()
    with pytest.raises(sec.SECDocumentAcquisitionError, match=expected_code):
        sec.verify_sec_filing_index(_index(plan, **kwargs), plan)


def test_successful_synthetic_path_custodies_exactly_two_gets(
    tmp_path: Path,
) -> None:
    plan = _plan()
    admission = _admission(plan)
    authorization = _authorization(plan, admission)
    index_body = _index(plan)
    instance_body = b"<xbrl/>"
    transport = sec.SECInertDocumentFakeTransport(
        plan,
        (
            _response(plan.index_url, index_body, "text/html; charset=utf-8"),
            _response(plan.instance_document_url, instance_body, "application/xml"),
        ),
    )
    store = sec.SECDocumentFileEvidenceStore(plan, root_override=tmp_path / "custody")

    result = sec.acquire_sec_documents_synthetically(
        plan, admission, authorization, transport, store, now=lambda: NOW
    )

    assert (
        result.outcome
        is sec.SECDocumentAcquisitionOutcome.DOCUMENTS_ACQUIRED_FOR_REVIEW
    )
    assert result.mode == "FAKE"
    assert [call["url"] for call in transport.calls] == [
        plan.index_url,
        plan.instance_document_url,
    ]
    assert all(call["url"] != plan.original_document_url for call in transport.calls)
    assert result.counters.provider_invocations == 2
    assert result.counters.request_intents == 2
    assert result.counters.response_documents == 2
    assert result.counters.response_bytes == len(index_body) + len(instance_body)
    assert result.counters.response_bytes_received == len(index_body) + len(
        instance_body
    )
    assert result.counters.source_facts_created == 0
    assert result.source_fact_created is False
    assert result.public_availability_witness == "UNPROVEN"
    assert result.security_identity_witness == "UNPROVEN"
    assert len(result.requests) == 2
    for request in result.requests:
        folder = Path(request.intent_path).parent
        assert Path(request.intent_path).is_file()
        assert Path(request.raw_path).is_file()
        assert Path(request.receipt_path).is_file()
        assert Path(request.terminal_path).is_file()
        assert (
            request.response_sha256
            == hashlib.sha256(Path(request.raw_path).read_bytes()).hexdigest()
        )
        assert (
            json.loads(Path(request.receipt_path).read_text())["receipt_semantics"]
            == "LOCAL_FIRST_RECEIPT_NOT_PUBLICATION_TIME"
        )
        assert json.loads(Path(request.terminal_path).read_text())["mode"] == "FAKE"
        assert folder.is_dir()
    plan_record = json.loads((Path(result.attempt_root) / "plan.json").read_text())
    manifest_record = json.loads(
        (Path(result.attempt_root) / "manifest-verification.json").read_text()
    )
    terminal_record = json.loads(
        (Path(result.attempt_root) / "terminal.json").read_text()
    )
    assert plan_record["mode"] == "FAKE"
    assert (
        manifest_record["index_response_sha256"]
        == hashlib.sha256(index_body).hexdigest()
    )
    assert terminal_record["outcome"] == result.outcome.value
    assert (
        result.manifest_verification_sha256
        == hashlib.sha256(
            (Path(result.attempt_root) / "manifest-verification.json").read_bytes()
        ).hexdigest()
    )


def test_mismatched_index_stops_before_second_intent_or_get(tmp_path: Path) -> None:
    plan = _plan()
    admission = _admission(plan)
    transport = sec.SECInertDocumentFakeTransport(
        plan,
        (
            _response(
                plan.index_url,
                _index(plan, generated_href=f"{ARCHIVE}/wrong.xml"),
                "text/html",
            ),
            _response(plan.instance_document_url, b"<xbrl/>", "application/xml"),
        ),
    )
    store = sec.SECDocumentFileEvidenceStore(plan, root_override=tmp_path / "custody")

    result = sec.acquire_sec_documents_synthetically(
        plan,
        admission,
        _authorization(plan, admission),
        transport,
        store,
        now=lambda: NOW,
    )

    assert result.outcome is sec.SECDocumentAcquisitionOutcome.MANIFEST_REJECTED
    assert result.counters.provider_invocations == 1
    assert result.counters.request_intents == 1
    assert len(transport.calls) == 1
    assert (Path(result.attempt_root) / "requests" / "02-instance").exists() is False
    request_terminal = json.loads(Path(result.requests[0].terminal_path).read_text())
    assert request_terminal["status"] == sec.SECRequestStatus.RESPONSE_REJECTED.value


def test_redirect_or_bad_index_response_has_no_fallback_request(
    tmp_path: Path,
) -> None:
    plan = _plan()
    admission = _admission(plan)
    transport = sec.SECInertDocumentFakeTransport(
        plan,
        (
            sec.SECDocumentTransportResponse(
                status_code=302,
                content_type="text/html",
                content_encoding="identity",
                body=b"redirect body",
                final_url="https://www.sec.gov/redirect-target",
                received_at=NOW,
                declared_content_length="13",
                body_complete=True,
            ),
            _response(plan.instance_document_url, b"<xbrl/>", "application/xml"),
        ),
    )
    store = sec.SECDocumentFileEvidenceStore(plan, root_override=tmp_path / "custody")

    result = sec.acquire_sec_documents_synthetically(
        plan,
        admission,
        _authorization(plan, admission),
        transport,
        store,
        now=lambda: NOW,
    )

    assert result.outcome is sec.SECDocumentAcquisitionOutcome.INDEX_REJECTED
    assert result.reason_code == "FINAL_URL_MISMATCH_OR_REDIRECT"
    assert result.counters.provider_invocations == 1
    assert len(transport.calls) == 1


def test_instance_response_over_limit_is_bounded_and_never_retried(
    tmp_path: Path,
) -> None:
    plan = _plan(max_instance_bytes=20)
    admission = _admission(plan)
    instance_body = b"<xbrl>" + b"x" * 17
    assert len(instance_body) == 23
    transport = sec.SECInertDocumentFakeTransport(
        plan,
        (
            _response(plan.index_url, _index(plan), "text/html"),
            _response(plan.instance_document_url, instance_body, "application/xml"),
        ),
    )
    store = sec.SECDocumentFileEvidenceStore(plan, root_override=tmp_path / "custody")

    result = sec.acquire_sec_documents_synthetically(
        plan,
        admission,
        _authorization(plan, admission),
        transport,
        store,
        now=lambda: NOW,
    )

    assert result.outcome is sec.SECDocumentAcquisitionOutcome.INSTANCE_REJECTED
    assert result.reason_code == "RESPONSE_BYTES_OUTSIDE_PLAN_BOUND"
    assert result.counters.provider_invocations == 2
    assert result.counters.response_bytes == len(_index(plan))
    assert result.counters.response_bytes_received == len(_index(plan)) + len(
        instance_body
    )
    stored_instance = Path(result.requests[1].raw_path).read_bytes()
    assert len(stored_instance) == plan.max_instance_bytes + 1
    assert len(transport.calls) == 2


def test_total_time_limit_stops_before_the_first_durable_intent(
    tmp_path: Path,
) -> None:
    plan = _plan(total_time_limit_seconds=1)
    admission = _admission(plan)
    transport = sec.SECInertDocumentFakeTransport(
        plan, (_response(plan.index_url, _index(plan), "text/html"),)
    )
    store = sec.SECDocumentFileEvidenceStore(plan, root_override=tmp_path / "custody")
    ticks = iter((0.0, 1.1))

    result = sec.acquire_sec_documents_synthetically(
        plan,
        admission,
        _authorization(plan, admission),
        transport,
        store,
        now=lambda: NOW,
        monotonic=lambda: next(ticks),
    )

    assert result.outcome is sec.SECDocumentAcquisitionOutcome.PROVIDER_FAILED
    assert result.reason_code == "TOTAL_TIME_LIMIT_REACHED_BEFORE_NEXT_REQUEST"
    assert result.counters.request_intents == 0
    assert result.counters.provider_invocations == 0
    assert transport.calls == ()


def test_expired_authorization_after_index_creates_no_second_provider_call(
    tmp_path: Path,
) -> None:
    plan = _plan()
    admission = _admission(plan)
    transport = sec.SECInertDocumentFakeTransport(
        plan,
        (
            _response(plan.index_url, _index(plan), "text/html"),
            _response(plan.instance_document_url, b"<xbrl/>", "application/xml"),
        ),
    )
    store = sec.SECDocumentFileEvidenceStore(plan, root_override=tmp_path / "custody")
    calls = 0

    def shifting_clock() -> datetime:
        nonlocal calls
        calls += 1
        return NOW if calls <= 7 else NOW + timedelta(minutes=2)

    result = sec.acquire_sec_documents_synthetically(
        plan,
        admission,
        _authorization(plan, admission, expires_at=NOW + timedelta(seconds=1)),
        transport,
        store,
        now=shifting_clock,
    )

    assert (
        result.outcome is sec.SECDocumentAcquisitionOutcome.EFFECT_AUTHORIZATION_FAILED
    )
    assert result.counters.provider_invocations == 1
    assert result.counters.request_intents == 2
    assert len(transport.calls) == 1
    second_receipt = json.loads(Path(result.requests[1].receipt_path).read_text())
    second_terminal = json.loads(Path(result.requests[1].terminal_path).read_text())
    assert second_receipt["not_dispatched"] is True
    assert second_terminal["status"] == sec.SECRequestStatus.NOT_DISPATCHED.value


def test_already_expired_authorization_has_no_custody_or_transport_call(
    tmp_path: Path,
) -> None:
    plan = _plan()
    admission = _admission(plan)
    transport = sec.SECInertDocumentFakeTransport(
        plan, (_response(plan.index_url, _index(plan), "text/html"),)
    )
    store = sec.SECDocumentFileEvidenceStore(plan, root_override=tmp_path / "custody")
    authorization = _authorization(
        plan, admission, expires_at=NOW - timedelta(seconds=1)
    )

    result = sec.acquire_sec_documents_synthetically(
        plan, admission, authorization, transport, store, now=lambda: NOW
    )

    assert (
        result.outcome is sec.SECDocumentAcquisitionOutcome.EFFECT_AUTHORIZATION_FAILED
    )
    assert result.counters.provider_invocations == 0
    assert result.counters.request_intents == 0
    assert transport.calls == ()
    assert Path(result.attempt_root).exists() is False


def test_source_admission_bytes_use_the_current_strict_source_owned_contract() -> None:
    plan = _plan()
    state = {
        "head": plan.expected_source_head,
        "tree": plan.expected_source_tree,
        "branch": "feature/robinhood-portfolio-manager-current",
        "porcelain": "",
    }
    report = {
        "schema": "ai-trading-bot-checkpoint-runner/v1",
        "kind": "source_gate",
        "checkpoint": "arch132-r3n-prepublication-admission",
        "mode": "FULL",
        "phase": "all",
        "status": "PASS",
        "authority_checked": True,
        "authority_failures": [],
        "identity_stable": True,
        "started_from": state,
        "finished_at": state,
        "feature_publication_range": {
            "base": "3" * 40,
            "head": HEAD,
            "tree": TREE,
            "branch": "feature/robinhood-portfolio-manager-current",
            "source": "LOCAL_LIVE_FEATURE",
            "changed_paths": [runner.ARCH152_PM2D_B1_SOURCE_PATHS[0]],
        },
        "commands": [
            {"name": name, "exit_code": 0}
            for name in (
                "git_diff_check",
                "ruff_check",
                "ruff_format",
                "pytest",
            )
        ],
        "production_effects": "NOT_RUN",
        "provider_effects": "NOT_RUN",
        "scheduler_mutation": "NOT_RUN",
        "broker_live_effects": "NOT_RUN",
    }
    raw = json.dumps(report, separators=(",", ":")).encode()

    admission = validate_sec_source_admission_record_bytes(raw, plan)

    assert admission.source_head == plan.expected_source_head
    assert admission.source_tree == plan.expected_source_tree
    assert admission.evidence_bytes == raw
    assert admission.evidence_sha256 == hashlib.sha256(raw).hexdigest()
    assert admission.publication_range is not None
    assert admission.publication_range.changed_paths == (
        runner.ARCH152_PM2D_B1_SOURCE_PATHS[0],
    )


@pytest.mark.parametrize(
    "mutation",
    ["missing", "head", "tree", "branch", "base", "paths", "duplicate", "source"],
)
def test_source_admission_rejects_substituted_or_stale_publication_range(mutation):
    plan = _plan()
    state = {
        "head": plan.expected_source_head,
        "tree": plan.expected_source_tree,
        "branch": "feature/robinhood-portfolio-manager-current",
        "porcelain": "",
    }
    route = {
        "base": "3" * 40,
        "head": plan.expected_source_head,
        "tree": plan.expected_source_tree,
        "branch": "feature/robinhood-portfolio-manager-current",
        "source": "LOCAL_LIVE_FEATURE",
        "changed_paths": [runner.ARCH152_PM2D_B1_SOURCE_PATHS[0]],
    }
    if mutation == "missing":
        route = None
    elif mutation == "head":
        route["head"] = "4" * 40
    elif mutation == "tree":
        route["tree"] = "4" * 40
    elif mutation == "branch":
        route["branch"] = "feature/other"
    elif mutation == "base":
        route["base"] = plan.expected_source_head
    elif mutation == "paths":
        route["changed_paths"] = ["README.md"]
    elif mutation == "duplicate":
        route["changed_paths"].append(route["changed_paths"][0])
    else:
        route["source"] = {"invalid": True}
    report = {
        "schema": "ai-trading-bot-checkpoint-runner/v1",
        "kind": "source_gate",
        "checkpoint": "arch132-r3n-prepublication-admission",
        "mode": "FULL",
        "phase": "all",
        "status": "PASS",
        "authority_checked": True,
        "authority_failures": [],
        "identity_stable": True,
        "started_from": state,
        "finished_at": state,
        "feature_publication_range": route,
        "commands": [
            {"name": name, "exit_code": 0}
            for name in ("git_diff_check", "ruff_check", "ruff_format", "pytest")
        ],
        "production_effects": "NOT_RUN",
        "provider_effects": "NOT_RUN",
        "scheduler_mutation": "NOT_RUN",
        "broker_live_effects": "NOT_RUN",
    }
    with pytest.raises(native_sec.SECObservationError):
        validate_sec_source_admission_record_bytes(
            json.dumps(report, separators=(",", ":")).encode(), plan
        )


def test_two_request_effect_authorization_bytes_are_exact_plan_bound() -> None:
    plan = _plan()
    admission = _admission(plan)
    record = {
        "schema": "arch152-pm2d-b1-a-sec-document-effect-authorization/v1",
        "decision": "APPROVED",
        "authorization_id": "review-123",
        "plan_id": plan.plan_id,
        "approved_source_head": plan.expected_source_head,
        "approved_source_tree": plan.expected_source_tree,
        "approved_attempt_id": str(plan.attempt_id),
        "source_admission_sha256": admission.evidence_sha256,
        "reviewed_by": "reviewer-123",
        "issued_at": (NOW - timedelta(minutes=1)).isoformat(),
        "expires_at": (NOW + timedelta(minutes=10)).isoformat(),
        "max_requests": 2,
        "max_requests_per_endpoint": 1,
        "automatic_retry": False,
    }
    raw = json.dumps(record, sort_keys=True, separators=(",", ":")).encode()

    authorization = sec.validate_sec_document_effect_authorization_record_bytes(
        raw, plan, admission, NOW
    )

    assert authorization.matches(plan, admission, NOW)
    assert authorization.authorization_record_bytes == raw
    assert authorization.review_record_sha256 == hashlib.sha256(raw).hexdigest()
    bad_record = dict(record, max_requests=1)
    with pytest.raises(sec.SECDocumentAcquisitionError):
        sec.validate_sec_document_effect_authorization_record_bytes(
            json.dumps(bad_record).encode(), plan, admission, NOW
        )


@pytest.mark.parametrize("develop_head_matches", [True, False])
@pytest.mark.parametrize("feature_route_matches", [True, False])
def test_real_source_gate_can_require_exact_integrated_develop(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    develop_head_matches: bool,
    feature_route_matches: bool,
) -> None:
    hosted_checkout = tmp_path / "independent-hosted-checkout"
    native_module_path = (
        hosted_checkout
        / "src"
        / "trading_bot"
        / "portfolio_manager"
        / "sec_native_observation.py"
    )
    monkeypatch.setattr(native_sec, "__file__", str(native_module_path))
    expected_root = Path(native_sec.__file__).resolve().parents[3]
    monkeypatch.setattr(native_sec, "_EXPECTED_WORKTREE", expected_root)

    plan = _plan()
    route = PublicationRange(
        base="3" * 40,
        head=HEAD,
        tree=TREE,
        branch="feature/robinhood-portfolio-manager-current",
        source="LOCAL_LIVE_FEATURE",
        changed_paths=(runner.ARCH152_PM2D_B1_SOURCE_PATHS[0],),
    )
    admission = SECSourceAdmission(
        HEAD,
        TREE,
        "PASS",
        "PASS",
        "d" * 64,
        publication_range=route,
    )
    develop_head = HEAD if develop_head_matches else "3" * 40
    git_operations: list[str] = []

    def fake_git(
        command: tuple[str, ...], **_: object
    ) -> subprocess.CompletedProcess[str]:
        operation = command[3]
        git_operations.append(operation)
        assert Path(command[2]) == expected_root
        if operation == "rev-parse":
            output = HEAD
        elif operation == "show":
            output = TREE
        elif operation == "branch":
            output = "feature/robinhood-portfolio-manager-current"
        elif operation == "remote":
            output = "https://github.com/callmedraken/ai-trading-bot.git"
        elif operation == "status":
            output = ""
        elif operation == "ls-remote":
            output = (
                f"{HEAD}\trefs/heads/feature/robinhood-portfolio-manager-current\n"
                f"{develop_head}\trefs/heads/develop\n"
            )
        elif operation == "merge-base":
            return subprocess.CompletedProcess(command, 0, "", "")
        else:
            raise AssertionError(f"unexpected git command: {command}")
        return subprocess.CompletedProcess(command, 0, output, "")

    monkeypatch.setattr(native_sec.subprocess, "run", fake_git)
    from scripts import current_source_authority

    authority_module_path = hosted_checkout / "scripts" / "current_source_authority.py"
    monkeypatch.setattr(
        current_source_authority, "__file__", str(authority_module_path)
    )

    evaluated_contexts: list[object] = []
    evaluated_sessions: list[object] = []

    def fake_evaluate(*_args: object, **kwargs: object) -> SimpleNamespace:
        evaluated_contexts.append(kwargs["publication_context"])
        evaluated_sessions.append(kwargs["session"])
        if (
            kwargs["publication_context"]
            is current_source_authority.PublicationContext.FEATURE
        ):
            assert kwargs["changed_paths"] == route.changed_paths
            assert kwargs["publication_range_record"] == route.to_record()
            return SimpleNamespace(
                passed=feature_route_matches,
                head=HEAD,
                tree=TREE,
                publication_range=(
                    route if feature_route_matches else replace(route, base="4" * 40)
                ),
            )
        else:
            assert "changed_paths" not in kwargs
            assert "publication_range_record" not in kwargs
        return SimpleNamespace(passed=True, head=HEAD, tree=TREE)

    monkeypatch.setattr(
        current_source_authority,
        "evaluate_source_authority",
        fake_evaluate,
    )

    assert native_sec.sec_source_is_currently_admitted(
        plan, require_integrated_develop=True, admission=admission
    ) is (develop_head_matches and feature_route_matches)
    expected_git_operations = [
        "rev-parse",
        "show",
        "branch",
        "remote",
        "status",
        "ls-remote",
    ]
    if develop_head_matches:
        expected_git_operations.append("ls-remote")
    assert git_operations == expected_git_operations
    expected_contexts = (
        [
            current_source_authority.PublicationContext.FEATURE,
            current_source_authority.PublicationContext.PROSPECTIVE_DEVELOP,
        ]
        if develop_head_matches
        else []
    )
    assert evaluated_contexts == expected_contexts
    if develop_head_matches:
        assert evaluated_sessions[0] is evaluated_sessions[1]


def test_real_source_gate_rejects_unexpected_worktree_before_git_or_authority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import current_source_authority

    git_calls: list[tuple[str, ...]] = []
    evaluated_contexts: list[object] = []

    def fake_git(
        command: tuple[str, ...], **_: object
    ) -> subprocess.CompletedProcess[str]:
        git_calls.append(command)
        raise AssertionError("unexpected worktree must be rejected before Git")

    def fake_evaluate(*_args: object, **kwargs: object) -> SimpleNamespace:
        evaluated_contexts.append(kwargs["publication_context"])
        raise AssertionError("unexpected worktree must be rejected before authority")

    expected_root = Path(native_sec.__file__).resolve().parents[3]
    monkeypatch.setattr(native_sec, "_EXPECTED_WORKTREE", expected_root / "unexpected")
    monkeypatch.setattr(native_sec.subprocess, "run", fake_git)
    monkeypatch.setattr(
        current_source_authority,
        "evaluate_source_authority",
        fake_evaluate,
    )

    assert (
        native_sec.sec_source_is_currently_admitted(
            _plan(), require_integrated_develop=True
        )
        is False
    )
    assert git_calls == []
    assert evaluated_contexts == []


def test_fake_transport_cannot_be_replaced_by_a_network_capable_protocol(
    tmp_path: Path,
) -> None:
    plan = _plan()
    admission = _admission(plan)
    transport = object()
    store = sec.SECDocumentFileEvidenceStore(plan, root_override=tmp_path / "custody")

    result = sec.acquire_sec_documents_synthetically(
        plan,
        admission,
        _authorization(plan, admission),
        transport,  # type: ignore[arg-type]
        store,
        now=lambda: NOW,
    )

    assert (
        result.outcome is sec.SECDocumentAcquisitionOutcome.EFFECT_AUTHORIZATION_FAILED
    )
    assert result.counters.provider_invocations == 0
    assert Path(result.attempt_root).exists() is False


def test_custody_store_refuses_instance_intent_before_manifest_verification(
    tmp_path: Path,
) -> None:
    plan = _plan()
    store = sec.SECDocumentFileEvidenceStore(plan, root_override=tmp_path / "custody")
    assert store.reserve_attempt(plan, mode="FAKE") is True

    with pytest.raises(
        ValueError, match="outside the two-request plan|exact index verification"
    ):
        store.write_request_intent(
            2,
            "instance",
            {
                "plan_id": plan.plan_id,
                "attempt_id": str(plan.attempt_id),
                "mode": "FAKE",
                "ordinal": 2,
                "label": "instance",
                "method": "GET",
                "endpoint": plan.instance_document_url,
                "accept_header": "application/xml",
                "accept_encoding": "identity",
                "request_parameters": [],
                "automatic_retry": False,
                "max_request_attempts_for_endpoint": 1,
                "manifest_verification_sha256": None,
            },
        )
