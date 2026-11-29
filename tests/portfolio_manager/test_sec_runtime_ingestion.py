from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from hashlib import sha256

import pytest

from trading_bot.portfolio_manager.sec_financial_evidence import (
    sec_financial_fact_fingerprint,
)
from trading_bot.portfolio_manager.sec_financial_statements import (
    SEC_FINANCIAL_FIELD_NAMESPACE,
    US_GAAP_2025,
    SECFinancialField,
    extract_sec_financial_statement_bytes,
)
from trading_bot.portfolio_manager.sec_runtime_ingestion import (
    SEC_RUNTIME_OPERATIONAL_BRIDGE_NAMESPACE_REASON,
    SECFinancialTarget,
    SECRuntimeIngestionError,
    SECVerifiedFiling,
    SECVerifiedFilingMetadata,
    ingest_verified_sec_filing,
    operational_bridge_limitations,
    select_verified_sec_filing,
)

_XBRLI = "http://www.xbrl.org/2003/instance"
_GAAP = "http://fasb.org/us-gaap/2018-01-31"
_CIK = "0000000001"
_ACCESSION = "0000000001-24-000001"
_PERIOD_END = date(2024, 12, 31)
_PUBLICATION = datetime(2025, 1, 2, 12, tzinfo=UTC)
_CUTOFF = datetime(2025, 1, 3, tzinfo=UTC)


def _document(*, facts: str, namespace: str = _GAAP) -> bytes:
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<xbrli:xbrl xmlns:xbrli="{_XBRLI}"
 xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
 xmlns:iso4217="http://www.xbrl.org/2003/iso4217"
 xmlns:us-gaap="{namespace}">
 <xbrli:context id="annual"><xbrli:entity><xbrli:identifier
 scheme="http://www.sec.gov/CIK">{_CIK}</xbrli:identifier></xbrli:entity>
 <xbrli:period><xbrli:startDate>2024-01-01</xbrli:startDate>
 <xbrli:endDate>2024-12-31</xbrli:endDate></xbrli:period></xbrli:context>
 <xbrli:context id="instant"><xbrli:entity><xbrli:identifier
 scheme="http://www.sec.gov/CIK">{_CIK}</xbrli:identifier></xbrli:entity>
 <xbrli:period><xbrli:instant>2024-12-31</xbrli:instant></xbrli:period></xbrli:context>
 <xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
 {facts}
</xbrli:xbrl>'''.encode()


def _fact(concept: str, context: str, value: str, *, fact_id: str) -> str:
    return (
        f'<us-gaap:{concept} id="{fact_id}" contextRef="{context}" '
        f'unitRef="usd" decimals="-3">{value}</us-gaap:{concept}>'
    )


def _verified(
    raw: bytes,
    *,
    publication_at: datetime | None = _PUBLICATION,
    period_end: date = _PERIOD_END,
    accession: str = _ACCESSION,
    document_name: str = "sample.xml",
) -> SECVerifiedFiling:
    digest = sha256(raw).hexdigest()
    report = extract_sec_financial_statement_bytes(
        raw,
        expected_sha256=digest,
        expected_length=len(raw),
        accession=accession,
        document_name=document_name,
        expected_cik=_CIK,
    )
    return SECVerifiedFiling(
        SECVerifiedFilingMetadata(
            issuer_cik=_CIK,
            accession=accession,
            form="10-K",
            filing_date=date(2025, 1, 1),
            period_end=period_end,
            document_name=document_name,
            document_sha256=digest,
            document_length=len(raw),
            publication_at=publication_at,
        ),
        report,
    )


def _targets() -> tuple[SECFinancialTarget, ...]:
    return (
        SECFinancialTarget(
            SECFinancialField.REVENUE_INCLUDING_ASSESSED_TAX,
            date(2024, 1, 1),
            _PERIOD_END,
        ),
        SECFinancialTarget(SECFinancialField.TOTAL_ASSETS, None, _PERIOD_END),
    )


def test_select_requires_independent_publication_witness() -> None:
    raw = _document(
        facts=_fact(
            "RevenueFromContractWithCustomerIncludingAssessedTax",
            "annual",
            "100",
            fact_id="revenue",
        )
    )
    candidate = _verified(raw, publication_at=None)
    with pytest.raises(
        SECRuntimeIngestionError,
        match="FILING_PUBLICATION_WITNESS_REQUIRED",
    ):
        select_verified_sec_filing(
            (candidate,),
            issuer_cik=_CIK,
            form="10-K",
            period_end=_PERIOD_END,
            cutoff=_CUTOFF,
        )


def test_multitarget_ingestion_preserves_exact_fact_lineage() -> None:
    raw = _document(
        facts="".join(
            (
                _fact(
                    "RevenueFromContractWithCustomerIncludingAssessedTax",
                    "annual",
                    "100.25",
                    fact_id="revenue",
                ),
                _fact("Assets", "instant", "900", fact_id="assets"),
            )
        )
    )
    ingestion = ingest_verified_sec_filing(
        (_verified(raw),),
        issuer_cik=_CIK,
        form="10-K",
        period_end=_PERIOD_END,
        cutoff=_CUTOFF,
        targets=_targets(),
    )
    assert [item.fact.signed_decimal_value for item in ingestion.targets] == [
        100.25,
        900,
    ]
    assert ingestion.fact_fingerprints == tuple(
        sec_financial_fact_fingerprint(item.fact) for item in ingestion.targets
    )
    assert ingestion.targets[0].lineage.context_id == "annual"
    assert ingestion.targets[1].lineage.context_id == "instant"


def test_conflicting_exact_facts_are_rejected() -> None:
    raw = _document(
        facts="".join(
            (
                _fact(
                    "RevenueFromContractWithCustomerIncludingAssessedTax",
                    "annual",
                    "100",
                    fact_id="revenue-a",
                ),
                _fact(
                    "RevenueFromContractWithCustomerIncludingAssessedTax",
                    "annual",
                    "101",
                    fact_id="revenue-b",
                ),
            )
        )
    )
    with pytest.raises(SECRuntimeIngestionError, match="TARGET_FACT_AMBIGUOUS"):
        ingest_verified_sec_filing(
            (_verified(raw),),
            issuer_cik=_CIK,
            form="10-K",
            period_end=_PERIOD_END,
            cutoff=_CUTOFF,
            targets=(_targets()[0],),
        )


def test_modern_namespace_is_offline_supported_but_not_operationally_bridgeable() -> (
    None
):
    raw = _document(
        namespace=US_GAAP_2025,
        facts=_fact(
            "RevenueFromContractWithCustomerIncludingAssessedTax",
            "annual",
            "100",
            fact_id="revenue",
        ),
    )
    target = SECFinancialTarget(
        SECFinancialField.REVENUE_INCLUDING_ASSESSED_TAX,
        date(2024, 1, 1),
        _PERIOD_END,
        expected_namespace=US_GAAP_2025,
    )
    ingestion = ingest_verified_sec_filing(
        (_verified(raw),),
        issuer_cik=_CIK,
        form="10-K",
        period_end=_PERIOD_END,
        cutoff=_CUTOFF,
        targets=(target,),
    )
    assert operational_bridge_limitations(ingestion) == (
        SEC_RUNTIME_OPERATIONAL_BRIDGE_NAMESPACE_REASON,
    )


def test_multiple_cutoff_eligible_filings_are_ambiguous() -> None:
    first_raw = _document(
        facts=_fact(
            "RevenueFromContractWithCustomerIncludingAssessedTax",
            "annual",
            "100",
            fact_id="revenue",
        )
    )
    second_raw = _document(
        facts=_fact(
            "RevenueFromContractWithCustomerIncludingAssessedTax",
            "annual",
            "101",
            fact_id="revenue",
        )
    )
    second = _verified(
        second_raw,
        accession="0000000001-24-000002",
        document_name="sample-2.xml",
        publication_at=_PUBLICATION + timedelta(hours=1),
    )
    with pytest.raises(SECRuntimeIngestionError, match="FILING_SELECTION_AMBIGUOUS"):
        select_verified_sec_filing(
            (_verified(first_raw), second),
            issuer_cik=_CIK,
            form="10-K",
            period_end=_PERIOD_END,
            cutoff=_CUTOFF,
        )


def test_filing_after_cutoff_cannot_supply_targets() -> None:
    raw = _document(
        facts=_fact(
            "RevenueFromContractWithCustomerIncludingAssessedTax",
            "annual",
            "100",
            fact_id="revenue",
        )
    )
    with pytest.raises(
        SECRuntimeIngestionError, match="FILING_NOT_AVAILABLE_AT_CUTOFF"
    ):
        select_verified_sec_filing(
            (_verified(raw, publication_at=_CUTOFF + timedelta(seconds=1)),),
            issuer_cik=_CIK,
            form="10-K",
            period_end=_PERIOD_END,
            cutoff=_CUTOFF,
        )


def test_metadata_must_match_verified_report_source() -> None:
    raw = _document(
        facts=_fact(
            "RevenueFromContractWithCustomerIncludingAssessedTax",
            "annual",
            "100",
            fact_id="revenue",
        )
    )
    digest = sha256(raw).hexdigest()
    report = extract_sec_financial_statement_bytes(
        raw,
        expected_sha256=digest,
        expected_length=len(raw),
        accession=_ACCESSION,
        document_name="sample.xml",
        expected_cik=_CIK,
    )
    with pytest.raises(
        SECRuntimeIngestionError, match="FILING_SOURCE_IDENTITY_MISMATCH"
    ):
        SECVerifiedFiling(
            SECVerifiedFilingMetadata(
                issuer_cik=_CIK,
                accession=_ACCESSION,
                form="10-K",
                filing_date=date(2025, 1, 1),
                period_end=_PERIOD_END,
                document_name="other.xml",
                document_sha256=digest,
                document_length=len(raw),
                publication_at=_PUBLICATION,
            ),
            report,
        )


def test_target_period_must_match_selected_filing() -> None:
    raw = _document(
        facts=_fact(
            "RevenueFromContractWithCustomerIncludingAssessedTax",
            "annual",
            "100",
            fact_id="revenue",
        )
    )
    target = SECFinancialTarget(
        SECFinancialField.REVENUE_INCLUDING_ASSESSED_TAX,
        date(2023, 1, 1),
        date(2023, 12, 31),
    )
    with pytest.raises(
        SECRuntimeIngestionError, match="TARGET_PERIOD_NOT_FILING_PERIOD"
    ):
        ingest_verified_sec_filing(
            (_verified(raw),),
            issuer_cik=_CIK,
            form="10-K",
            period_end=_PERIOD_END,
            cutoff=_CUTOFF,
            targets=(target,),
        )


def test_default_namespace_remains_explicit_2018_contract() -> None:
    target = SECFinancialTarget(
        SECFinancialField.REVENUE_INCLUDING_ASSESSED_TAX,
        date(2024, 1, 1),
        _PERIOD_END,
    )
    assert target.expected_namespace is None
    assert SEC_FINANCIAL_FIELD_NAMESPACE == _GAAP
