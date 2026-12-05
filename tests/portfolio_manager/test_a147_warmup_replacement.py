from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

import pytest

from trading_bot.experiments.filtered_trend_data import UNIVERSE
from trading_bot.portfolio_manager.a147_warmup_replacement import (
    A147WarmupPacket,
    AuthenticatedResponseReceipt,
    WarmupEvidenceKind,
    WarmupEvidenceReference,
    WarmupReadiness,
    WarmupReplacementError,
    a147_request_descriptors,
    a147_warmup_requests,
    a147_warmup_scope_identity,
    compose_a147_warmup_packet,
    write_a147_warmup_manifest,
)
from trading_bot.portfolio_manager.historical_research import (
    HistoricalBarsDataset,
    HistoricalPriceBasis,
    HistoricalResponseReceipt,
    SymbolBars,
    expected_session_dates,
    parse_alpaca_page,
)

_NEW_YORK = ZoneInfo("America/New_York")


def _provider_timestamp(session) -> str:
    return (
        datetime.combine(session, time.min, tzinfo=_NEW_YORK)
        .astimezone(UTC)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def _raw_packet_parts():
    requests = a147_warmup_requests()
    descriptors = a147_request_descriptors()
    bodies: list[bytes] = []
    response_receipts: list[HistoricalResponseReceipt] = []
    authenticated: list[AuthenticatedResponseReceipt] = []
    for index, (request, descriptor) in enumerate(
        zip(requests, descriptors, strict=True)
    ):
        rows = [
            {
                "t": _provider_timestamp(session),
                "o": 100,
                "h": 101,
                "l": 99,
                "c": 100,
                "v": 1000,
            }
            for session in expected_session_dates()
        ]
        body = json.dumps(
            {"bars": {request.symbol.value: rows}, "next_page_token": None},
            separators=(",", ":"),
        ).encode()
        digest = hashlib.sha256(body).hexdigest()
        request_id = f"synthetic-{index}"
        receipt = HistoricalResponseReceipt(
            request.basis,
            request.symbol,
            str(descriptor.target),
            200,
            request_id,
            "application/json",
            digest,
            len(body),
        )
        bodies.append(body)
        response_receipts.append(receipt)
        authenticated.append(
            AuthenticatedResponseReceipt(
                request.symbol.value,
                receipt.request_target,
                receipt.request_id,
                receipt.body_sha256,
                receipt.body_byte_length,
                "test-signature-placeholder",
                "test-key-v1",
                base64.b64encode(b"not-verified-test-signature").decode(),
            )
        )
    return requests, tuple(bodies), tuple(response_receipts), tuple(authenticated)


def _packet():
    requests, bodies, receipts, authenticated = _raw_packet_parts()
    pages = tuple(
        parse_alpaca_page(body, request)
        for request, body in zip(requests, bodies, strict=True)
    )
    dataset = HistoricalBarsDataset(
        HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL,
        tuple(
            SymbolBars(request.symbol, request.basis, page.bars)
            for request, page in zip(requests, pages, strict=True)
        ),
    )
    scope = a147_warmup_scope_identity(dataset)
    evidence = tuple(
        WarmupEvidenceReference(
            kind,
            hashlib.sha256(kind.value.encode()).hexdigest(),
            "owner-evidence-v1",
            scope,
        )
        for kind in WarmupEvidenceKind
    )
    return compose_a147_warmup_packet(bodies, receipts, authenticated, evidence)


def test_proposed_warmup_has_exact_adjusted_only_request_and_manifest_scope() -> None:
    packet = _packet()
    manifest = packet.manifest.to_dict()

    assert tuple(request.symbol.value for request in a147_warmup_requests()) == UNIVERSE
    assert all(
        request.basis is HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL
        for request in a147_warmup_requests()
    )
    assert all("adjustment=all" in item.target for item in a147_request_descriptors())
    assert all(
        "adjustment=raw" not in item.target for item in a147_request_descriptors()
    )
    assert manifest["universe"] == list(UNIVERSE)
    assert manifest["basis"] == HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL.value
    assert manifest["raw_execution_data_included"] is False
    assert manifest["status"] == WarmupReadiness.STRUCTURALLY_VALID_UNVERIFIED.value
    assert manifest["verifier_status"] == "UNAVAILABLE_NO_INDEPENDENT_TRUST_ROOT"
    assert packet.real_source_eligible is False
    assert packet.readiness is WarmupReadiness.UNAVAILABLE_INDEPENDENT_VERIFIER_REQUIRED
    assert manifest["historical_warmup_pin_preserved"] == {
        "dataset_identity": "d5aa8ed7-b5cd-53a3-8671-5370f976e8e3",
        "sha256": "ebe1839d510db0f24f58f9ebe02b7efb09221d4b8c06c23122f84912c3225214",
    }


def test_raw_responses_must_match_exact_request_receipts_and_evidence_scope() -> None:
    requests, bodies, receipts, authenticated = _raw_packet_parts()
    altered_bodies = (bodies[0] + b" ", *bodies[1:])
    with pytest.raises(WarmupReplacementError, match="does not match"):
        compose_a147_warmup_packet(
            altered_bodies,
            receipts,
            authenticated,
            (),
        )

    wrong_receipt = replace(receipts[0], request_target="/v2/stocks/bars?symbols=QQQ")
    with pytest.raises(WarmupReplacementError, match="request receipt"):
        compose_a147_warmup_packet(
            bodies,
            (wrong_receipt, *receipts[1:]),
            authenticated,
            (),
        )


def test_manifest_writer_is_create_once(tmp_path) -> None:
    packet = _packet()
    destination = tmp_path / "warmup-manifest.json"
    write_a147_warmup_manifest(destination, packet.manifest)
    assert destination.read_bytes() == packet.manifest.to_json()
    with pytest.raises(WarmupReplacementError, match="create-only"):
        write_a147_warmup_manifest(destination, packet.manifest)


def test_evidence_references_cannot_be_rebound_to_another_dataset() -> None:
    packet = _packet()
    wrong_scope = replace(
        packet.evidence_references[0],
        exact_scope_identity="00000000-0000-0000-0000-000000000000",
    )
    with pytest.raises(WarmupReplacementError, match="exact normalized warmup scope"):
        A147WarmupPacket(
            packet.dataset,
            packet.response_receipts,
            packet.authenticated_receipts,
            (wrong_scope, *packet.evidence_references[1:]),
        )


def test_direct_manifest_construction_validates_receipts_and_evidence() -> None:
    from trading_bot.portfolio_manager.a147_warmup_replacement import (
        A147WarmupManifest,
    )

    packet = _packet()
    m = packet.manifest
    # Mismatched authenticated receipt count rejected.
    with pytest.raises(ValueError, match="authenticated response receipts"):
        A147WarmupManifest(
            packet_identity=m.packet_identity,
            dataset_identity=m.dataset_identity,
            normalized_content_sha256=m.normalized_content_sha256,
            normalized_byte_length=m.normalized_byte_length,
            request_descriptors=m.request_descriptors,
            response_receipts=m.response_receipts,
            authenticated_receipts=m.authenticated_receipts[:-1],
            evidence_references=m.evidence_references,
        )

    # Mismatched response receipt target rejected.
    wrong_receipt = replace(
        m.response_receipts[0], request_target="/v2/stocks/bars?symbols=QQQ"
    )
    with pytest.raises(ValueError, match="differs from frozen scope"):
        A147WarmupManifest(
            packet_identity=m.packet_identity,
            dataset_identity=m.dataset_identity,
            normalized_content_sha256=m.normalized_content_sha256,
            normalized_byte_length=m.normalized_byte_length,
            request_descriptors=m.request_descriptors,
            response_receipts=(wrong_receipt, *m.response_receipts[1:]),
            authenticated_receipts=m.authenticated_receipts,
            evidence_references=m.evidence_references,
        )

    # Missing evidence kind rejected.
    with pytest.raises(ValueError, match="entitlement, internal research use"):
        A147WarmupManifest(
            packet_identity=m.packet_identity,
            dataset_identity=m.dataset_identity,
            normalized_content_sha256=m.normalized_content_sha256,
            normalized_byte_length=m.normalized_byte_length,
            request_descriptors=m.request_descriptors,
            response_receipts=m.response_receipts,
            authenticated_receipts=m.authenticated_receipts,
            evidence_references=m.evidence_references[:-1],
        )


def test_practical_alpaca_provenance_manifest_is_reproducibility_only_and_create_once(
    tmp_path,
) -> None:
    from trading_bot.portfolio_manager.a147_warmup_replacement import (
        PRACTICAL_PROVENANCE_SCHEMA,
        PRACTICAL_PROVENANCE_SCOPE,
        PracticalAlpacaProvenanceManifest,
        write_practical_alpaca_provenance_manifest,
    )

    packet = _packet()
    m = packet.manifest
    prov = PracticalAlpacaProvenanceManifest(
        dataset_identity=m.dataset_identity,
        normalized_content_sha256=m.normalized_content_sha256,
        normalized_byte_length=m.normalized_byte_length,
        acquired_at_utc="2026-12-05T23:00:00Z",
        request_descriptors=m.request_descriptors,
        response_receipts=m.response_receipts,
        agreement_references=m.evidence_references,
    )
    as_dict = prov.to_dict()
    assert as_dict["schema"] == PRACTICAL_PROVENANCE_SCHEMA
    assert as_dict["provenance_scope"] == PRACTICAL_PROVENANCE_SCOPE
    assert as_dict["provider_signature_claimed"] is False
    assert as_dict["real_source_eligible"] is False
    assert as_dict["operating_approval"] is False
    assert as_dict["historical_warmup_pin_preserved"] == {
        "dataset_identity": "d5aa8ed7-b5cd-53a3-8671-5370f976e8e3",
        "sha256": "ebe1839d510db0f24f58f9ebe02b7efb09221d4b8c06c23122f84912c3225214",
    }

    dest = tmp_path / "practical-provenance.json"
    write_practical_alpaca_provenance_manifest(dest, prov)
    assert dest.read_bytes() == prov.to_json()
    with pytest.raises(WarmupReplacementError, match="create-only"):
        write_practical_alpaca_provenance_manifest(dest, prov)

    with pytest.raises(ValueError, match="ISO-8601 UTC"):
        PracticalAlpacaProvenanceManifest(
            dataset_identity=m.dataset_identity,
            normalized_content_sha256=m.normalized_content_sha256,
            normalized_byte_length=m.normalized_byte_length,
            acquired_at_utc="2026-12-05 23:00:00",
            request_descriptors=m.request_descriptors,
            response_receipts=m.response_receipts,
            agreement_references=m.evidence_references,
        )
