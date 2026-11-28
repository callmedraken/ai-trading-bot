"""Manual, separately authorized two-request SEC document observation.

This module is intentionally absent from application, admission, pytest, and
CI import paths. The only entry requires real admission and effect-approval
records, the fixed one-shot evidence root, and a current source recheck before
each request dispatch. Do not invoke during source-only checkpoints.
"""

from __future__ import annotations

import http.client
import ssl
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from trading_bot.portfolio_manager.sec_document_acquisition import (
    SECDocumentAcquisitionOutcome,
    SECDocumentAcquisitionPlan,
    SECDocumentAcquisitionResult,
    SECDocumentFileEvidenceStore,
    SECDocumentTransportFailure,
    SECDocumentTransportResponse,
    dispatch_authorized_sec_document_acquisition,
    is_valid_sec_document_production_boundary,
    load_sec_document_effect_authorization_record,
    sec_document_acquisition_preflight_result,
)
from trading_bot.portfolio_manager.sec_native_observation import (
    load_sec_source_admission_record,
)


def observe_sec_documents_once(
    plan: SECDocumentAcquisitionPlan,
    admission_evidence_path: str | Path,
    effect_authorization_path: str | Path,
) -> SECDocumentAcquisitionResult:
    """Manually invoke the reviewed exact index + generated-instance plan.

    The operator cannot inject a transport, evidence store, fake, or clock.
    Each request is one-shot and requires a fresh live source/effect check.
    """

    if type(plan) is not SECDocumentAcquisitionPlan:
        raise TypeError("the exact immutable SEC document plan is required")
    store: SECDocumentFileEvidenceStore
    try:
        admission = load_sec_source_admission_record(
            admission_evidence_path,
            plan,
        )
    except (OSError, ValueError, RuntimeError, TypeError):
        return sec_document_acquisition_preflight_result(
            plan,
            SECDocumentAcquisitionOutcome.SOURCE_ADMISSION_FAILED,
            "ACTUAL_SUCCESSFUL_FEATURE_AND_PROSPECTIVE_DEVELOP_ADMISSION_REQUIRED",
        )
    try:
        authorization = load_sec_document_effect_authorization_record(
            effect_authorization_path,
            plan,
            admission,
            datetime.now(UTC),
        )
    except (OSError, ValueError, RuntimeError, TypeError):
        return sec_document_acquisition_preflight_result(
            plan,
            SECDocumentAcquisitionOutcome.EFFECT_AUTHORIZATION_FAILED,
            "ACTUAL_CURRENT_TWO_REQUEST_PLAN_BOUND_EFFECT_AUTHORIZATION_REQUIRED",
        )
    store = SECDocumentFileEvidenceStore(plan)
    if not is_valid_sec_document_production_boundary(plan, store):
        return sec_document_acquisition_preflight_result(
            plan,
            SECDocumentAcquisitionOutcome.EFFECT_AUTHORIZATION_FAILED,
            "PRODUCTION_BOUNDARY_STORE_OR_ATTEMPT_ID_MISMATCH",
        )

    def recheck_actual_authority() -> bool:
        current_admission = load_sec_source_admission_record(
            admission_evidence_path,
            plan,
        )
        if current_admission != admission:
            return False
        current_authorization = load_sec_document_effect_authorization_record(
            effect_authorization_path,
            plan,
            current_admission,
            datetime.now(UTC),
        )
        return current_authorization == authorization

    return dispatch_authorized_sec_document_acquisition(
        plan,
        admission,
        authorization,
        _SECReadOnlyDocumentTransport(),
        store,
        authorization_recheck=recheck_actual_authority,
    )


class _SECReadOnlyDocumentTransport:
    """Direct TLS HTTPS with identity encoding, no proxy, redirect, or retry.

    Each socket timeout and body-read timeout is capped at the plan limit; the
    shared deadline is checked before and after transport and on each body
    read. DNS, TLS setup, header parsing, and Python scheduling cannot be
    forcibly cancelled by the standard library, so a blocked setup/header
    phase may overrun the shared deadline before the next check.
    """

    def get(
        self,
        url: str,
        *,
        user_agent: str,
        accept_header: str,
        timeout_seconds: int,
        total_time_limit_seconds: float,
        max_bytes: int,
    ) -> SECDocumentTransportResponse:
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or parsed.netloc != "www.sec.gov"
            or parsed.query
            or parsed.fragment
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in {None, 443}
            or not parsed.path.startswith("/Archives/edgar/data/")
        ):
            raise SECDocumentTransportFailure("REQUEST_URL_OUTSIDE_SEC_BOUNDARY")
        started = time.monotonic()
        deadline = started + total_time_limit_seconds
        connection = http.client.HTTPSConnection(
            "www.sec.gov",
            port=443,
            timeout=min(timeout_seconds, total_time_limit_seconds),
            context=ssl.create_default_context(),
        )
        request_path = parsed.path
        response: http.client.HTTPResponse | None = None
        body = bytearray()
        status: int | None = None
        content_type: str | None = None
        content_encoding: str | None = None
        declared_length: str | None = None
        try:
            connection.request(
                "GET",
                request_path,
                headers={
                    "Accept": accept_header,
                    "Accept-Encoding": "identity",
                    "Connection": "close",
                    "User-Agent": user_agent,
                },
            )
            response = connection.getresponse()
            status = response.status
            content_type = response.getheader("Content-Type", "")
            content_encoding = response.getheader("Content-Encoding", "identity")
            declared_length = response.getheader("Content-Length")
            transfer_encoding = response.getheader("Transfer-Encoding")
            metadata: dict[str, object] = {
                "status_code": status,
                "content_type": content_type,
                "content_encoding": content_encoding,
                "declared_content_length": declared_length,
                "transfer_encoding": transfer_encoding,
                "final_url": url,
            }
            if transfer_encoding and declared_length is not None:
                raise SECDocumentTransportFailure(
                    "CONTRADICTORY_HTTP_FRAMING",
                    response_bytes_received=0,
                    response_metadata=metadata,
                )
            if transfer_encoding and transfer_encoding.strip().lower() != "chunked":
                raise SECDocumentTransportFailure(
                    "TRANSFER_ENCODING_UNSUPPORTED",
                    response_bytes_received=0,
                    response_metadata=metadata,
                )
            if content_encoding.strip().lower() not in {"", "identity"}:
                raise SECDocumentTransportFailure(
                    "CONTENT_ENCODING_NOT_IDENTITY",
                    response_bytes_received=0,
                    response_metadata=metadata,
                )
            if declared_length is not None:
                if not declared_length.isdigit():
                    raise SECDocumentTransportFailure(
                        "CONTENT_LENGTH_INVALID",
                        response_bytes_received=0,
                        response_metadata=metadata,
                    )
                if int(declared_length) > max_bytes:
                    raise SECDocumentTransportFailure(
                        "CONTENT_LENGTH_EXCEEDS_PLAN_BOUND",
                        response_bytes_received=0,
                        response_metadata=metadata,
                    )
            if time.monotonic() >= deadline:
                raise SECDocumentTransportFailure(
                    "TOTAL_TIME_LIMIT_REACHED_BEFORE_BODY_READ",
                    response_bytes_received=0,
                    response_metadata=metadata,
                )
            response_socket = _response_socket(response)
            while len(body) <= max_bytes:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise SECDocumentTransportFailure(
                        "TOTAL_TIME_LIMIT_REACHED_DURING_BODY_READ",
                        partial_body=bytes(body),
                        response_bytes_received=len(body),
                        response_metadata=metadata,
                    )
                response_socket.settimeout(min(timeout_seconds, remaining))
                try:
                    chunk = response.read(min(64 * 1024, max_bytes + 1 - len(body)))
                except (OSError, TimeoutError, http.client.HTTPException) as error:
                    partial = getattr(error, "partial", b"")
                    if isinstance(partial, bytes):
                        body.extend(partial)
                    reason = (
                        "SOCKET_READ_TIMEOUT"
                        if isinstance(error, TimeoutError)
                        else "SOCKET_READ_FAILED"
                    )
                    raise SECDocumentTransportFailure(
                        reason,
                        partial_body=bytes(body),
                        response_bytes_received=len(body),
                        response_metadata=metadata,
                    ) from error
                if not chunk:
                    break
                body.extend(chunk)
                if len(body) > max_bytes:
                    raise SECDocumentTransportFailure(
                        "RESPONSE_BYTES_EXCEED_PLAN_BOUND",
                        partial_body=bytes(body),
                        response_bytes_received=len(body),
                        response_metadata=metadata,
                    )
                if declared_length is not None and len(body) > int(declared_length):
                    raise SECDocumentTransportFailure(
                        "CONTENT_LENGTH_EXCEEDED",
                        partial_body=bytes(body),
                        response_bytes_received=len(body),
                        response_metadata=metadata,
                    )
            if declared_length is not None and len(body) != int(declared_length):
                raise SECDocumentTransportFailure(
                    "CONTENT_LENGTH_MISMATCH",
                    partial_body=bytes(body),
                    response_bytes_received=len(body),
                    response_metadata=metadata,
                )
            return SECDocumentTransportResponse(
                status_code=status,
                content_type=content_type,
                content_encoding=content_encoding,
                body=bytes(body),
                final_url=url,
                received_at=datetime.now(UTC),
                declared_content_length=declared_length,
                body_complete=True,
            )
        except SECDocumentTransportFailure:
            raise
        except (OSError, TimeoutError, http.client.HTTPException) as error:
            reason = (
                "HTTPS_CONNECT_OR_REQUEST_TIMEOUT"
                if isinstance(error, TimeoutError)
                else "HTTPS_CONNECT_OR_REQUEST_FAILED"
            )
            metadata = {
                "status_code": status,
                "content_type": content_type,
                "content_encoding": content_encoding,
                "declared_content_length": declared_length,
                "final_url": url if response is not None else None,
            }
            raise SECDocumentTransportFailure(
                reason,
                partial_body=bytes(body),
                response_bytes_received=(len(body) if response is not None else None),
                response_metadata=metadata,
            ) from error
        finally:
            connection.close()


def _response_socket(response: http.client.HTTPResponse):
    """Find the socket that backs the actual HTTP response body stream."""

    stream = getattr(response, "fp", None)
    raw = getattr(stream, "raw", None)
    sock = getattr(raw, "_sock", None)
    if sock is None:
        nested = getattr(stream, "fp", None)
        raw = getattr(nested, "raw", None)
        sock = getattr(raw, "_sock", None)
    if sock is None:
        raise SECDocumentTransportFailure(
            "BOUNDED_RESPONSE_SOCKET_UNAVAILABLE",
            response_bytes_received=0,
        )
    return sock
