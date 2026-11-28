from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from trading_bot.domain import Symbol
from trading_bot.portfolio_manager import sec_document_acquisition as acquisition
from trading_bot.portfolio_manager import sec_document_evidence as evidence
from trading_bot.portfolio_manager.research_catalog import (
    CatalogEntry,
    EntryKind,
    EvidenceBasis,
    PeriodSpec,
    ResearchCatalog,
    ScopeSpec,
    ValueKind,
    ValueSpec,
    WindowSpec,
)
from trading_bot.portfolio_manager.research_evidence import (
    AvailabilityStatus,
    EvidenceGraph,
    EvidenceOutcome,
    EvidenceSubject,
    EvidenceTimeframe,
    EvidenceTimeframeKind,
    SourceFact,
)
from trading_bot.portfolio_manager.research_snapshot import MembershipBinding
from trading_bot.portfolio_manager.sec_financial_statements import (
    US_GAAP_2025,
    US_GAAP_2026,
    SECFinancialField,
    SECFinancialFieldStatus,
    extract_sec_financial_statement_bytes,
    financial_field_definition,
    select_fact,
)
from trading_bot.portfolio_manager.sec_native_observation import SECSourceAdmission

NOW = datetime(2026, 11, 28, 20, 0, tzinfo=UTC)
HEAD = "1" * 40
TREE = "2" * 40
CIK = "0000320193"
ACCESSION = "0000320193-26-000026"
FILING_DATE = date(2026, 11, 3)
PERIOD_END = date(2026, 9, 26)
FY_START = date(2025, 9, 28)
NAMESPACE = US_GAAP_2026
ARCHIVE = "https://www.sec.gov/Archives/edgar/data/320193/000032019326000026"
REVIEW_SCHEMA = "arch152-pm2d-b1-a-sec-document-fact-review/v1"
MAPPING_SCHEMA = "arch152-pm2d-b1-a-sec-security-mapping/v1"
_BUNDLE_FILES = (
    "plan.json",
    "authorities/source-admission.json",
    "authorities/effect-authorization.json",
    "manifest-verification.json",
    "terminal.json",
    "requests/01-index/intent.json",
    "requests/01-index/raw.bin",
    "requests/01-index/receipt.json",
    "requests/01-index/terminal.json",
    "requests/02-instance/intent.json",
    "requests/02-instance/raw.bin",
    "requests/02-instance/receipt.json",
    "requests/02-instance/terminal.json",
)


def _xml_instance(namespace: str = NAMESPACE) -> bytes:
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<xbrli:xbrl
    xmlns:xbrli="http://www.xbrl.org/2003/instance"
    xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
    xmlns:iso4217="http://www.xbrl.org/2003/iso4217"
    xmlns:us-gaap="{namespace}">
  <xbrli:context id="FY2026">
    <xbrli:entity>
      <xbrli:identifier scheme="http://www.sec.gov/CIK">{CIK}</xbrli:identifier>
    </xbrli:entity>
    <xbrli:period>
      <xbrli:startDate>{FY_START}</xbrli:startDate>
      <xbrli:endDate>{PERIOD_END}</xbrli:endDate>
    </xbrli:period>
  </xbrli:context>
  <xbrli:context id="BS2026">
    <xbrli:entity>
      <xbrli:identifier scheme="http://www.sec.gov/CIK">{CIK}</xbrli:identifier>
    </xbrli:entity>
    <xbrli:period><xbrli:instant>{PERIOD_END}</xbrli:instant></xbrli:period>
  </xbrli:context>
  <xbrli:context id="FY2026SEG">
    <xbrli:entity>
      <xbrli:identifier scheme="http://www.sec.gov/CIK">{CIK}</xbrli:identifier>
      <xbrli:segment>
        <xbrldi:explicitMember dimension="us-gaap:ProductOrServiceAxis">
          us-gaap:ProductCategoryMember
        </xbrldi:explicitMember>
      </xbrli:segment>
    </xbrli:entity>
    <xbrli:period>
      <xbrli:startDate>{FY_START}</xbrli:startDate>
      <xbrli:endDate>{PERIOD_END}</xbrli:endDate>
    </xbrli:period>
  </xbrli:context>
  <xbrli:unit id="USD"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
  <us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax
      id="f-revenue" contextRef="FY2026" unitRef="USD" decimals="-6">
    416161000000
  </us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax>
  <us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax
      id="f-segment-revenue" contextRef="FY2026SEG" unitRef="USD" decimals="-6">
    250000000000
  </us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax>
  <us-gaap:OperatingIncomeLoss
      id="f-operating-income" contextRef="FY2026" unitRef="USD" decimals="-6">
    132000000000
  </us-gaap:OperatingIncomeLoss>
  <us-gaap:Assets id="f-assets" contextRef="BS2026" unitRef="USD" decimals="-6">
    359241000000
  </us-gaap:Assets>
</xbrli:xbrl>'''.encode()


def _xml_quarter_instance() -> bytes:
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<xbrli:xbrl
    xmlns:xbrli="http://www.xbrl.org/2003/instance"
    xmlns:iso4217="http://www.xbrl.org/2003/iso4217"
    xmlns:us-gaap="{NAMESPACE}">
  <xbrli:context id="Q2-2026">
    <xbrli:entity>
      <xbrli:identifier scheme="http://www.sec.gov/CIK">{CIK}</xbrli:identifier>
    </xbrli:entity>
    <xbrli:period>
      <xbrli:startDate>2025-12-28</xbrli:startDate>
      <xbrli:endDate>2026-03-28</xbrli:endDate>
    </xbrli:period>
  </xbrli:context>
  <xbrli:context id="YTD-Q2-2026">
    <xbrli:entity>
      <xbrli:identifier scheme="http://www.sec.gov/CIK">{CIK}</xbrli:identifier>
    </xbrli:entity>
    <xbrli:period>
      <xbrli:startDate>{FY_START}</xbrli:startDate>
      <xbrli:endDate>2026-03-28</xbrli:endDate>
    </xbrli:period>
  </xbrli:context>
  <xbrli:context id="BS-Q2-2026">
    <xbrli:entity>
      <xbrli:identifier scheme="http://www.sec.gov/CIK">{CIK}</xbrli:identifier>
    </xbrli:entity>
    <xbrli:period><xbrli:instant>2026-03-28</xbrli:instant></xbrli:period>
  </xbrli:context>
  <xbrli:unit id="USD"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
  <us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax
      id="q2-revenue" contextRef="Q2-2026" unitRef="USD" decimals="-6">
    128000000000
  </us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax>
  <us-gaap:OperatingIncomeLoss
      id="ytd-operating-income" contextRef="YTD-Q2-2026" unitRef="USD" decimals="-6">
    50000000000
  </us-gaap:OperatingIncomeLoss>
  <us-gaap:Assets id="q2-assets" contextRef="BS-Q2-2026" unitRef="USD" decimals="-6">
    350000000000
  </us-gaap:Assets>
</xbrli:xbrl>'''.encode()


def _plan(instance_bytes: bytes) -> acquisition.SECDocumentAcquisitionPlan:
    instance_name = "aapl-20260926_htm.xml"
    return acquisition.SECDocumentAcquisitionPlan(
        expected_source_head=HEAD,
        expected_source_tree=TREE,
        issuer_cik=CIK,
        accession=ACCESSION,
        filing_form="10-K",
        filing_date=FILING_DATE,
        period_end=PERIOD_END,
        index_url=f"{ARCHIVE}/{ACCESSION}-index.htm",
        original_document_name="aapl-20260926.htm",
        original_document_sequence="1",
        original_document_type="10-K",
        original_document_description="10-K",
        original_document_url=f"{ARCHIVE}/aapl-20260926.htm",
        instance_document_name=instance_name,
        instance_document_sequence="109",
        instance_document_type="XML",
        instance_document_description="EXTRACTED XBRL INSTANCE DOCUMENT",
        instance_document_url=f"{ARCHIVE}/{instance_name}",
        instance_document_size_bytes=len(instance_bytes),
        user_agent="AI Trading Bot research contact@example.com",
    )


def _quarter_plan(instance_bytes: bytes) -> acquisition.SECDocumentAcquisitionPlan:
    accession = "0000320193-26-000020"
    archive = (
        f"https://www.sec.gov/Archives/edgar/data/320193/{accession.replace('-', '')}"
    )
    instance_name = "aapl-20260328_htm.xml"
    return acquisition.SECDocumentAcquisitionPlan(
        expected_source_head=HEAD,
        expected_source_tree=TREE,
        issuer_cik=CIK,
        accession=accession,
        filing_form="10-Q",
        filing_date=date(2026, 4, 30),
        period_end=date(2026, 3, 28),
        index_url=f"{archive}/{accession}-index.htm",
        original_document_name="aapl-20260328.htm",
        original_document_sequence="1",
        original_document_type="10-Q",
        original_document_description="10-Q",
        original_document_url=f"{archive}/aapl-20260328.htm",
        instance_document_name=instance_name,
        instance_document_sequence="109",
        instance_document_type="XML",
        instance_document_description="EXTRACTED XBRL INSTANCE DOCUMENT",
        instance_document_url=f"{archive}/{instance_name}",
        instance_document_size_bytes=len(instance_bytes),
        user_agent="AI Trading Bot research contact@example.com",
    )


def _index(plan: acquisition.SECDocumentAcquisitionPlan) -> bytes:
    accession_path = plan.accession.replace("-", "")
    inline_href = (
        f"/ix?doc=/Archives/edgar/data/320193/{accession_path}/"
        f"{plan.original_document_name}"
    )
    body = f'''<!doctype html>
<html><body>
<div id="formName"><strong>Form {plan.filing_form}</strong> - Filing report: </div>
<div class="infoHead">Accession Number</div><div class="info">{plan.accession}</div>
<div class="infoHead">Filing Date</div><div class="info">{plan.filing_date}</div>
<div class="infoHead">Period of Report</div><div class="info">{plan.period_end}</div>
<div class="infoHead">Accepted</div><div class="info">2026-11-03 08:05:15</div>
<span class="companyName">Apple Inc. (Filer)
<acronym title="Central Index Key">CIK</acronym>:
<a href="/cgi-bin/browse-edgar?CIK={plan.issuer_cik}">
{plan.issuer_cik} (see all company filings)</a></span>
<table class="tableFile" summary="Document Format Files">
<tr><th>Seq</th><th>Description</th><th>Document</th><th>Type</th><th>Size</th></tr>
<tr><td>{plan.original_document_sequence}</td>
<td>{plan.original_document_description}</td>
<td><a href="{inline_href}">{plan.original_document_name}</a></td>
<td>{plan.original_document_type}</td><td>2,147,001</td></tr>
</table>
<table class="tableFile" summary="Data Files">
<tr><th>Seq</th><th>Description</th><th>Document</th><th>Type</th><th>Size</th></tr>
<tr><td>{plan.instance_document_sequence}</td>
<td>{plan.instance_document_description}</td>
<td><a href="{plan.instance_document_url}">{plan.instance_document_name}</a></td>
<td>{plan.instance_document_type}</td><td>{plan.instance_document_size_bytes:,}</td></tr>
</table>
</body></html>'''
    return body.encode("utf-8")


def _admission(plan: acquisition.SECDocumentAcquisitionPlan) -> SECSourceAdmission:
    raw = b"synthetic source admission receipt"
    return SECSourceAdmission(
        source_head=plan.expected_source_head,
        source_tree=plan.expected_source_tree,
        feature="PASS",
        prospective_develop="PASS",
        evidence_sha256=hashlib.sha256(raw).hexdigest(),
        evidence_path="synthetic-source-admission.json",
        evidence_bytes=raw,
    )


def _authorization(
    plan: acquisition.SECDocumentAcquisitionPlan,
    admission: SECSourceAdmission,
) -> acquisition.SECDocumentAuthorization:
    raw = b"synthetic effect authorization record"
    return acquisition.SECDocumentAuthorization(
        authorization_id="synthetic-review-1",
        approved_plan_id=plan.plan_id,
        approved_source_head=plan.expected_source_head,
        approved_source_tree=plan.expected_source_tree,
        approved_attempt_id=plan.attempt_id,  # type: ignore[arg-type]
        source_admission_sha256=admission.evidence_sha256,
        reviewed_by="synthetic-reviewer",
        issued_at=NOW,
        expires_at=NOW + timedelta(hours=1),
        review_record_sha256=hashlib.sha256(raw).hexdigest(),
        authorization_record_path="synthetic-effect-authorization.json",
        authorization_record_bytes=raw,
    )


def _run_fake_acquisition(
    plan: acquisition.SECDocumentAcquisitionPlan,
    index_body: bytes,
    instance_body: bytes,
    root: Path,
) -> acquisition.SECDocumentAcquisitionResult:
    admission = _admission(plan)
    responses = (
        acquisition.SECDocumentTransportResponse(
            200,
            "text/html; charset=utf-8",
            "identity",
            index_body,
            plan.index_url,
            NOW + timedelta(seconds=5),
            str(len(index_body)),
        ),
        acquisition.SECDocumentTransportResponse(
            200,
            "application/xml",
            "identity",
            instance_body,
            plan.instance_document_url,
            NOW + timedelta(seconds=10),
            str(len(instance_body)),
        ),
    )
    fake = acquisition.SECInertDocumentFakeTransport(plan, responses)
    store = acquisition.SECDocumentFileEvidenceStore(
        plan, root_override=root / "custody"
    )
    result = acquisition.acquire_sec_documents_synthetically(
        plan,
        admission,
        _authorization(plan, admission),
        fake,
        store,
        now=lambda: NOW + timedelta(seconds=5),
    )
    assert (
        result.outcome
        is acquisition.SECDocumentAcquisitionOutcome.DOCUMENTS_ACQUIRED_FOR_REVIEW
    )
    assert result.mode == "FAKE"
    assert result.counters.provider_invocations == 2
    assert result.counters.source_facts_created == 0
    return result


def _financial_requests(
    instance_bytes: bytes, plan: acquisition.SECDocumentAcquisitionPlan
):
    report = extract_sec_financial_statement_bytes(
        instance_bytes,
        expected_sha256=hashlib.sha256(instance_bytes).hexdigest(),
        expected_length=len(instance_bytes),
        accession=plan.accession,
        document_name=plan.instance_document_name,
        expected_cik=plan.issuer_cik,
        expected_us_gaap_namespace=NAMESPACE,
    )
    scopes = (
        (
            SECFinancialField.REVENUE_EXCLUDING_ASSESSED_TAX,
            evidence.SECFinancialGrain.ANNUAL,
            FY_START,
            "FY2026",
        ),
        (
            SECFinancialField.OPERATING_INCOME,
            evidence.SECFinancialGrain.ANNUAL,
            FY_START,
            "FY2026",
        ),
        (
            SECFinancialField.TOTAL_ASSETS,
            evidence.SECFinancialGrain.INSTANT,
            None,
            "BS2026",
        ),
    )
    requests: list[evidence.SECFinancialFactRequest] = []
    for field, grain, period_start, context_id in scopes:
        selected = select_fact(
            report,
            field,
            period_start=period_start,
            period_end=PERIOD_END,
            dimensions=(),
        )
        assert selected.status is SECFinancialFieldStatus.AVAILABLE
        assert len(selected.facts) == 1
        fact = selected.facts[0]
        requests.append(
            evidence.SECFinancialFactRequest(
                field=field,
                namespace=NAMESPACE,
                filing_form="10-K",
                grain=grain,
                fiscal_year=2026,
                fiscal_year_start=FY_START,
                period_start=period_start,
                period_end=PERIOD_END,
                expected_context_id=context_id,
                expected_fingerprint=evidence.sec_document_fact_fingerprint(fact),
            )
        )
    return tuple(requests), report


def _quarter_financial_requests(
    instance_bytes: bytes, plan: acquisition.SECDocumentAcquisitionPlan
):
    report = extract_sec_financial_statement_bytes(
        instance_bytes,
        expected_sha256=hashlib.sha256(instance_bytes).hexdigest(),
        expected_length=len(instance_bytes),
        accession=plan.accession,
        document_name=plan.instance_document_name,
        expected_cik=plan.issuer_cik,
        expected_us_gaap_namespace=NAMESPACE,
    )
    quarter_end = date(2026, 3, 28)
    fiscal_year_start = FY_START
    scopes = (
        (
            SECFinancialField.REVENUE_EXCLUDING_ASSESSED_TAX,
            evidence.SECFinancialGrain.DISCRETE_QUARTER,
            date(2025, 12, 28),
            "Q2-2026",
            2,
        ),
        (
            SECFinancialField.OPERATING_INCOME,
            evidence.SECFinancialGrain.CUMULATIVE_YTD,
            fiscal_year_start,
            "YTD-Q2-2026",
            2,
        ),
        (
            SECFinancialField.TOTAL_ASSETS,
            evidence.SECFinancialGrain.INSTANT,
            None,
            "BS-Q2-2026",
            None,
        ),
    )
    requests = []
    for field, grain, period_start, context_id, quarter in scopes:
        selected = select_fact(
            report,
            field,
            period_start=period_start,
            period_end=quarter_end,
            dimensions=(),
        )
        assert selected.status is SECFinancialFieldStatus.AVAILABLE
        assert len(selected.facts) == 1
        fact = selected.facts[0]
        requests.append(
            evidence.SECFinancialFactRequest(
                field=field,
                namespace=NAMESPACE,
                filing_form="10-Q",
                grain=grain,
                fiscal_year=2026,
                fiscal_year_start=fiscal_year_start,
                period_start=period_start,
                period_end=quarter_end,
                fiscal_quarter=quarter,
                expected_context_id=context_id,
                expected_fingerprint=evidence.sec_document_fact_fingerprint(fact),
            )
        )
    return tuple(requests), report


def _membership(catalog: ResearchCatalog):
    entry = catalog.lookup("raw.classification.membership", "1")
    subject = EvidenceSubject(scope="peer-panel", security_id="synthetic-panel")
    effective_at = datetime(2026, 10, 1, tzinfo=UTC)
    fact = SourceFact(
        entry=entry,
        subject=subject,
        source_identity="SYNTHETIC_MEMBERSHIP",
        source_version="membership-v1",
        outcome=EvidenceOutcome(AvailabilityStatus.AVAILABLE, ("SYN",)),
        timeframe=EvidenceTimeframe(EvidenceTimeframeKind.INSTANT, effective_at),
        available_at=effective_at,
        observed_at=effective_at,
        effective_at=effective_at,
        source_record_id="membership-record-v1",
        source_content_digest="membership-digest-v1",
    )
    binding = MembershipBinding(
        entry=entry,
        subject=subject,
        evidence_id=fact.evidence_id,
        version=fact.source_version,
        effective_at=effective_at,
        members=("SYN",),
    )
    return EvidenceGraph(catalog, (fact,)), binding


def _write_canonical(path: Path, value: object) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    path.write_bytes(raw)
    return raw


def _prepare(tmp_path: Path, *, wrong_fingerprint: bool = False):
    instance = _xml_instance()
    plan = _plan(instance)
    requests, _report = _financial_requests(instance, plan)
    return _prepare_with_document(
        tmp_path, plan, instance, requests, wrong_fingerprint=wrong_fingerprint
    )


def _prepare_with_document(
    tmp_path: Path,
    plan: acquisition.SECDocumentAcquisitionPlan,
    instance: bytes,
    requests: tuple[evidence.SECFinancialFactRequest, ...],
    *,
    wrong_fingerprint: bool = False,
):
    index = _index(plan)
    acquisition_result = _run_fake_acquisition(
        plan, index, instance, tmp_path / "evidence"
    )
    membership_key = CatalogEntry(
        catalog_version="sec-document-evidence-v1",
        key="raw.classification.membership",
        version="1",
        family="relative_classification",
        kind=EntryKind.RAW,
        value_spec=ValueSpec(ValueKind.IDENTIFIER_VECTOR),
        scope=ScopeSpec("peer_panel"),
        period_basis=PeriodSpec("point_in_time"),
        window=WindowSpec("one_membership_observation"),
        basis=EvidenceBasis("PIT", data_basis="synthetic_membership"),
    )
    entries = evidence.sec_document_catalog_entries(
        "sec-document-evidence-v1",
        requests,
        mode=evidence.SECDocumentMode.SYNTHETIC,
    )
    catalog = ResearchCatalog("sec-document-evidence-v1", (*entries, membership_key))
    membership_graph, membership = _membership(catalog)
    attempt_root = Path(acquisition_result.attempt_root)
    custody_digests = {
        relative: hashlib.sha256((attempt_root / relative).read_bytes()).hexdigest()
        for relative in _BUNDLE_FILES
    }
    facts = []
    for request in requests:
        fingerprint = request.expected_fingerprint
        assert fingerprint is not None
        if wrong_fingerprint and len(facts) == 0:
            fingerprint = "00000000-0000-5000-8000-000000000001"
        facts.append(
            {
                "field": request.field.value,
                "namespace": request.namespace,
                "filing_form": request.filing_form,
                "grain": request.grain.value,
                "fiscal_year": request.fiscal_year,
                "fiscal_year_start": request.fiscal_year_start.isoformat(),
                "fiscal_quarter": request.fiscal_quarter,
                "period_start": (
                    request.period_start.isoformat()
                    if request.period_start is not None
                    else None
                ),
                "period_end": request.period_end.isoformat(),
                "dimensions": [],
                "context_id": request.expected_context_id,
                "fingerprint": fingerprint,
            }
        )
    manifest_digest = hashlib.sha256(
        (attempt_root / "manifest-verification.json").read_bytes()
    ).hexdigest()
    entry_ids = {entry.key: str(entry.entry_id) for entry in entries}
    review = {
        "schema": REVIEW_SCHEMA,
        "mode": evidence.SECDocumentMode.SYNTHETIC.value,
        "plan_id": plan.plan_id,
        "attempt_id": str(plan.attempt_id),
        "catalog_version": catalog.version,
        "catalog_id": str(catalog.catalog_id),
        "catalog_entry_ids": entry_ids,
        "manifest_verification_sha256": manifest_digest,
        "security_mapping_sha256": None,
        "verified_at": (NOW + timedelta(minutes=1)).isoformat(),
        "custody_sha256": custody_digests,
        "facts": facts,
    }
    review_path = tmp_path / "trusted-review" / "facts.json"
    review_bytes = _write_canonical(review_path, review)
    anchors = evidence.SECDocumentTrustAnchors(
        fact_review=evidence.SECTrustedRecordAnchor(
            review_path, hashlib.sha256(review_bytes).hexdigest()
        )
    )
    synthetic_subject = EvidenceSubject(
        symbol=Symbol("SYN"),
        issuer_id=f"CIK:{CIK}",
        security_id="SYN-COMMON",
        share_class="COMMON",
    )
    return {
        "acquisition": acquisition_result,
        "plan": plan,
        "instance": instance,
        "requests": requests,
        "catalog": catalog,
        "membership_graph": membership_graph,
        "membership": membership,
        "anchors": anchors,
        "subject": synthetic_subject,
        "review_path": review_path,
        "review": review,
        "attempt_root": attempt_root,
    }


def _admit(prepared: dict[str, object], *, cutoff: datetime):
    return evidence.admit_sec_document_snapshot(
        acquisition=prepared["acquisition"],  # type: ignore[arg-type]
        plan=prepared["plan"],  # type: ignore[arg-type]
        trust_anchors=prepared["anchors"],  # type: ignore[arg-type]
        catalog=prepared["catalog"],  # type: ignore[arg-type]
        membership_graph=prepared["membership_graph"],  # type: ignore[arg-type]
        membership=prepared["membership"],  # type: ignore[arg-type]
        decision_cutoff=cutoff,
        synthetic_subject=prepared["subject"],  # type: ignore[arg-type]
    )


def test_fake_custody_reextracts_multiple_fields_into_exact_pm2c_snapshot(
    tmp_path: Path,
) -> None:
    prepared = _prepare(tmp_path)

    result = _admit(prepared, cutoff=NOW + timedelta(minutes=2))

    assert result.mode is evidence.SECDocumentMode.SYNTHETIC
    assert result.snapshot.mode.value == "OPERATIONAL"
    assert len(result.facts) == 3
    assert {item.request.field for item in result.facts} == {
        SECFinancialField.REVENUE_EXCLUDING_ASSESSED_TAX,
        SECFinancialField.OPERATING_INCOME,
        SECFinancialField.TOTAL_ASSETS,
    }
    assert all(
        item.source_fact.available_at == NOW + timedelta(seconds=10)
        for item in result.facts
    )
    assert all(
        item.source_fact.observed_at == NOW + timedelta(minutes=1)
        for item in result.facts
    )
    assert all(
        item.source_fact.entry.basis.data_basis == "SEC_SYNTHETIC_FIXTURE"
        and item.source_fact.as_of_witness is None
        for item in result.facts
    )
    assert result.snapshot.version_witness_ids == ()
    assert {slot.entry_id: slot.outcome.value for slot in result.snapshot.slots} == {
        item.source_fact.entry.entry_id: item.source_fact.value for item in result.facts
    }
    assert all(
        item.source_fact.effective_at.date() == PERIOD_END for item in result.facts
    )


def test_fake_10q_snapshot_preserves_discrete_ytd_and_instant_grains(
    tmp_path: Path,
) -> None:
    instance = _xml_quarter_instance()
    plan = _quarter_plan(instance)
    requests, _report = _quarter_financial_requests(instance, plan)
    prepared = _prepare_with_document(tmp_path, plan, instance, requests)

    result = _admit(prepared, cutoff=NOW + timedelta(minutes=2))

    facts_by_field = {item.request.field: item for item in result.facts}
    assert result.mode is evidence.SECDocumentMode.SYNTHETIC
    assert len(result.snapshot.slots) == 3
    assert facts_by_field[
        SECFinancialField.REVENUE_EXCLUDING_ASSESSED_TAX
    ].request.grain is (evidence.SECFinancialGrain.DISCRETE_QUARTER)
    assert facts_by_field[
        SECFinancialField.REVENUE_EXCLUDING_ASSESSED_TAX
    ].source_fact.value == Decimal("128000000000")
    assert facts_by_field[
        SECFinancialField.REVENUE_EXCLUDING_ASSESSED_TAX
    ].request.period_start == date(2025, 12, 28)
    assert facts_by_field[SECFinancialField.OPERATING_INCOME].request.grain is (
        evidence.SECFinancialGrain.CUMULATIVE_YTD
    )
    assert (
        facts_by_field[SECFinancialField.OPERATING_INCOME].request.period_start
        == FY_START
    )
    assert facts_by_field[
        SECFinancialField.OPERATING_INCOME
    ].source_fact.value == Decimal("50000000000")
    assert facts_by_field[SECFinancialField.TOTAL_ASSETS].request.grain is (
        evidence.SECFinancialGrain.INSTANT
    )
    assert facts_by_field[SECFinancialField.TOTAL_ASSETS].request.period_start is None
    assert facts_by_field[SECFinancialField.TOTAL_ASSETS].source_fact.value == Decimal(
        "350000000000"
    )
    assert all(
        item.request.period_end == date(2026, 3, 28) for item in facts_by_field.values()
    )


def test_early_operational_cutoff_is_rejected_from_verified_receipt(
    tmp_path: Path,
) -> None:
    prepared = _prepare(tmp_path)
    with pytest.raises(
        evidence.SECDocumentEvidenceError,
        match="SNAPSHOT_CUTOFF_PRECEDES_DOCUMENT_RECEIPT",
    ):
        _admit(prepared, cutoff=NOW + timedelta(seconds=9))


def test_exact_pm2c_membership_binding_remains_mandatory(tmp_path: Path) -> None:
    prepared = _prepare(tmp_path)
    membership = prepared["membership"]
    assert isinstance(membership, MembershipBinding)
    prepared["membership"] = MembershipBinding(
        entry=membership.entry,
        subject=membership.subject,
        evidence_id=membership.evidence_id,
        version=membership.version,
        effective_at=membership.effective_at,
        members=("OTHER",),
    )
    with pytest.raises(ValueError, match="membership evidence must admit"):
        _admit(prepared, cutoff=NOW + timedelta(minutes=2))


def test_tampered_instance_bytes_fail_before_pm2c_admission(tmp_path: Path) -> None:
    prepared = _prepare(tmp_path)
    instance_path = (
        Path(prepared["attempt_root"]) / "requests/02-instance/raw.bin"  # type: ignore[arg-type]
    )
    instance_path.write_bytes(instance_path.read_bytes() + b"<!--tamper-->")

    with pytest.raises(evidence.SECDocumentEvidenceError):
        _admit(prepared, cutoff=NOW + timedelta(minutes=2))


def test_anchored_but_forged_fact_fingerprint_cannot_mint_a_source_fact(
    tmp_path: Path,
) -> None:
    prepared = _prepare(tmp_path, wrong_fingerprint=True)

    with pytest.raises(
        evidence.SECDocumentEvidenceError,
        match="EXACT_REVIEWED_FACT_NOT_REPRODUCED",
    ):
        _admit(prepared, cutoff=NOW + timedelta(minutes=2))


def test_partial_fact_review_record_is_rejected_even_with_its_new_digest(
    tmp_path: Path,
) -> None:
    prepared = _prepare(tmp_path)
    review = dict(prepared["review"])  # type: ignore[arg-type]
    review.pop("facts")
    raw = _write_canonical(prepared["review_path"], review)  # type: ignore[arg-type]
    prepared["anchors"] = evidence.SECDocumentTrustAnchors(
        fact_review=evidence.SECTrustedRecordAnchor(
            prepared["review_path"],
            hashlib.sha256(raw).hexdigest(),  # type: ignore[arg-type]
        )
    )

    with pytest.raises(
        evidence.SECDocumentEvidenceError, match="FACT_REVIEW_RECORD_BINDING_MISMATCH"
    ):
        _admit(prepared, cutoff=NOW + timedelta(minutes=2))


def test_fake_acquisition_cannot_be_relabelled_as_operational_evidence(
    tmp_path: Path,
) -> None:
    prepared = _prepare(tmp_path)
    mapping_path = tmp_path / "trusted-mapping" / "mapping.json"
    mapping_record = {
        "schema": MAPPING_SCHEMA,
        "issuer_cik": CIK,
        "symbol": "AAPL",
        "security_id": "AAPL-COMMON",
        "share_class": "COMMON",
        "verified_at": (NOW + timedelta(minutes=1)).isoformat(),
    }
    mapping_bytes = _write_canonical(mapping_path, mapping_record)
    prepared["anchors"] = evidence.SECDocumentTrustAnchors(
        fact_review=prepared["anchors"].fact_review,  # type: ignore[union-attr]
        security_mapping=evidence.SECTrustedRecordAnchor(
            mapping_path, hashlib.sha256(mapping_bytes).hexdigest()
        ),
    )

    with pytest.raises(
        evidence.SECDocumentEvidenceError,
        match="SYNTHETIC_MAPPING_MUST_NOT_CLAIM_REAL_IDENTITY",
    ):
        _admit(prepared, cutoff=NOW + timedelta(minutes=2))


def test_consolidated_fact_is_selected_and_dimensional_fact_stays_separate(
    tmp_path: Path,
) -> None:
    instance = _xml_instance()
    plan = _plan(instance)
    report = extract_sec_financial_statement_bytes(
        instance,
        expected_sha256=hashlib.sha256(instance).hexdigest(),
        expected_length=len(instance),
        accession=plan.accession,
        document_name=plan.instance_document_name,
        expected_cik=plan.issuer_cik,
        expected_us_gaap_namespace=NAMESPACE,
    )
    consolidated = select_fact(
        report,
        SECFinancialField.REVENUE_EXCLUDING_ASSESSED_TAX,
        period_start=FY_START,
        period_end=PERIOD_END,
        dimensions=(),
    )
    assert consolidated.status is SECFinancialFieldStatus.AVAILABLE
    assert len(consolidated.facts) == 1
    assert consolidated.facts[0].signed_decimal_value == Decimal("416161000000")
    axis = (NAMESPACE, "ProductOrServiceAxis")
    member = (NAMESPACE, "ProductCategoryMember")
    dimensional = select_fact(
        report,
        SECFinancialField.REVENUE_EXCLUDING_ASSESSED_TAX,
        period_start=FY_START,
        period_end=PERIOD_END,
        dimensions=((axis, member),),
    )
    assert dimensional.status is SECFinancialFieldStatus.AVAILABLE
    assert len(dimensional.facts) == 1
    assert dimensional.facts[0].signed_decimal_value == Decimal("250000000000")
    with pytest.raises(ValueError, match="consolidated and dimension-free"):
        evidence.SECFinancialFactRequest(
            field=SECFinancialField.REVENUE_EXCLUDING_ASSESSED_TAX,
            namespace=NAMESPACE,
            filing_form="10-K",
            grain=evidence.SECFinancialGrain.ANNUAL,
            fiscal_year=2026,
            fiscal_year_start=FY_START,
            period_start=FY_START,
            period_end=PERIOD_END,
            dimensions=((axis, member),),
        )


def test_reviewed_taxonomy_versions_are_exact_and_unknown_version_fails_closed() -> (
    None
):
    assert (
        financial_field_definition(
            SECFinancialField.OPERATING_INCOME, namespace=US_GAAP_2025
        ).namespace
        == US_GAAP_2025
    )
    assert (
        financial_field_definition(
            SECFinancialField.OPERATING_INCOME, namespace=US_GAAP_2026
        ).namespace
        == US_GAAP_2026
    )
    with pytest.raises(ValueError, match="explicitly supported US GAAP version"):
        evidence.SECFinancialFactRequest(
            field=SECFinancialField.OPERATING_INCOME,
            namespace="http://fasb.org/us-gaap/2030",
            filing_form="10-K",
            grain=evidence.SECFinancialGrain.ANNUAL,
            fiscal_year=2026,
            fiscal_year_start=FY_START,
            period_start=FY_START,
            period_end=PERIOD_END,
        )


def test_q1_discrete_and_ytd_same_dates_have_distinct_catalog_entries() -> None:
    q1_end = date(2025, 12, 27)
    q1 = evidence.SECFinancialFactRequest(
        field=SECFinancialField.REVENUE_EXCLUDING_ASSESSED_TAX,
        namespace=NAMESPACE,
        filing_form="10-Q",
        grain=evidence.SECFinancialGrain.DISCRETE_QUARTER,
        fiscal_year=2026,
        fiscal_year_start=FY_START,
        fiscal_quarter=1,
        period_start=FY_START,
        period_end=q1_end,
    )
    ytd_q1 = evidence.SECFinancialFactRequest(
        field=SECFinancialField.REVENUE_EXCLUDING_ASSESSED_TAX,
        namespace=NAMESPACE,
        filing_form="10-Q",
        grain=evidence.SECFinancialGrain.CUMULATIVE_YTD,
        fiscal_year=2026,
        fiscal_year_start=FY_START,
        fiscal_quarter=1,
        period_start=FY_START,
        period_end=q1_end,
    )
    entries = evidence.sec_document_catalog_entries(
        "sec-q1-test-v1",
        (q1, ytd_q1),
        mode=evidence.SECDocumentMode.OPERATIONAL,
    )
    assert q1.period_start == ytd_q1.period_start
    assert q1.period_end == ytd_q1.period_end
    assert q1.catalog_key != ytd_q1.catalog_key
    assert len(entries) == 2
    assert entries[0].entry_id != entries[1].entry_id
    assert all(
        entry.basis is not None
        and entry.basis.data_basis == "SEC_GENERATED_EXTRACTED_XBRL"
        for entry in entries
    )


def test_ytd_span_is_checked_against_quarter_anchor() -> None:
    with pytest.raises(ValueError, match="cumulative YTD"):
        evidence.SECFinancialFactRequest(
            field=SECFinancialField.OPERATING_INCOME,
            namespace=NAMESPACE,
            filing_form="10-Q",
            grain=evidence.SECFinancialGrain.CUMULATIVE_YTD,
            fiscal_year=2026,
            fiscal_year_start=FY_START,
            fiscal_quarter=2,
            period_start=FY_START,
            period_end=FY_START + timedelta(days=100),
        )
    q2_ytd = evidence.SECFinancialFactRequest(
        field=SECFinancialField.OPERATING_INCOME,
        namespace=NAMESPACE,
        filing_form="10-Q",
        grain=evidence.SECFinancialGrain.CUMULATIVE_YTD,
        fiscal_year=2026,
        fiscal_year_start=FY_START,
        fiscal_quarter=2,
        period_start=FY_START,
        period_end=FY_START + timedelta(days=180),
    )
    assert q2_ytd.grain is evidence.SECFinancialGrain.CUMULATIVE_YTD


def test_owner_digest_anchor_must_match_actual_external_record_bytes(
    tmp_path: Path,
) -> None:
    prepared = _prepare(tmp_path)
    anchor = prepared["anchors"].fact_review  # type: ignore[union-attr]
    prepared["anchors"] = evidence.SECDocumentTrustAnchors(
        fact_review=evidence.SECTrustedRecordAnchor(anchor.record_path, "0" * 64)
    )
    with pytest.raises(
        evidence.SECDocumentEvidenceError, match="TRUSTED_RECORD_DIGEST_MISMATCH"
    ):
        _admit(prepared, cutoff=NOW + timedelta(minutes=2))
