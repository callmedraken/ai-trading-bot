from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from trading_bot.domain import Symbol
from trading_bot.portfolio_manager.research_catalog import (
    CatalogEntry,
    EntryKind,
    EvidenceBasis,
    FormulaRef,
    InputSpec,
    ResearchCatalog,
    ValueKind,
    ValueSpec,
)
from trading_bot.portfolio_manager.research_evidence import (
    AvailabilityReason,
    AvailabilityStatus,
    EvidenceOutcome,
    EvidenceSubject,
    EvidenceTimeframe,
    EvidenceTimeframeKind,
    SourceFact,
)
from trading_bot.portfolio_manager.research_features import (
    EvidenceSeries,
    EvidenceWindow,
    FiscalQuarter,
    ResearchFeatureError,
    build_evidence_graph,
    calculate_correlation,
    calculate_growth,
    calculate_maximum_drawdown,
    calculate_momentum_12m_minus_1m,
    calculate_quarterized_ytd,
    calculate_sample_stddev,
    calculate_sma,
    calculate_ttm,
)

BASE = datetime(2025, 1, 2, 15, tzinfo=UTC)
SUBJECT = EvidenceSubject(
    symbol=Symbol("AAPL"),
    issuer_id="issuer-a",
    security_id="security-a",
    share_class="common",
)
BASIS = EvidenceBasis("XNYS", reporting_basis="synthetic-v1")


def _raw(key: str, *, subject: EvidenceSubject = SUBJECT) -> CatalogEntry:
    return CatalogEntry(
        "v1",
        key,
        "1",
        "synthetic",
        EntryKind.RAW,
        value_spec=ValueSpec(ValueKind.DECIMAL, "amount", "USD"),
        basis=BASIS,
    )


def _derived(
    key: str,
    inputs: tuple[CatalogEntry, ...],
    *,
    kind: ValueKind = ValueKind.DECIMAL,
) -> CatalogEntry:
    return CatalogEntry(
        "v1",
        key,
        "1",
        "synthetic",
        EntryKind.DERIVED,
        FormulaRef(f"formula.{key}", "1"),
        tuple(
            InputSpec(
                entry.key,
                entry.version,
                f"input-{index}",
                allow_repeat=True,
                entry_id=entry.entry_id,
                value_spec=entry.value_spec,
                basis=entry.basis,
            )
            for index, entry in enumerate(inputs)
        ),
        ValueSpec(kind, "fraction" if kind is ValueKind.DECIMAL else None),
        basis=BASIS,
    )


def _fact(
    entry: CatalogEntry, value: Decimal | None, *, quarter: FiscalQuarter
) -> SourceFact:
    timeframe = EvidenceTimeframe(
        EvidenceTimeframeKind.PERIOD,
        datetime(quarter.fiscal_year, quarter.quarter * 3 - 2, 1, tzinfo=UTC),
        datetime(quarter.fiscal_year, quarter.quarter * 3, 28, tzinfo=UTC),
        anchor=f"FY{quarter.fiscal_year}Q{quarter.quarter}",
    )
    if value is None:
        outcome = EvidenceOutcome(
            AvailabilityStatus.MISSING,
            reasons=(AvailabilityReason.MISSING_EXPECTED_QUARTER,),
        )
        available_at = None
        observed_at = None
        record = None
        digest = None
    else:
        outcome = EvidenceOutcome(AvailabilityStatus.AVAILABLE, value)
        available_at = BASE
        observed_at = BASE
        record = f"record-{quarter.fiscal_year}-{quarter.quarter}"
        digest = f"digest-{quarter.fiscal_year}-{quarter.quarter}"
    return SourceFact(
        entry,
        SUBJECT,
        "synthetic-provider",
        "provider-v1",
        outcome,
        timeframe,
        available_at,
        observed_at,
        source_record_id=record,
        source_content_digest=digest,
    )


def test_ttm_requires_four_consecutive_quarters_and_preserves_order() -> None:
    raw = _raw("raw.fiscal.quarter.revenue.discrete")
    ttm = _derived("growth.synthetic.ttm", (raw, raw, raw, raw))
    catalog = ResearchCatalog("v1", (raw, ttm))
    quarters = tuple(FiscalQuarter(2024, quarter) for quarter in range(1, 5))
    facts = tuple(
        _fact(raw, Decimal(str(quarter * 10)), quarter=label)
        for quarter, label in enumerate(quarters, 1)
    )
    series = EvidenceSeries(facts, quarters, SUBJECT, "fiscal-synthetic")

    feature = calculate_ttm(ttm, series)

    assert feature.value == Decimal("100")
    assert tuple(dependency.role for dependency in feature.dependencies) == (
        "input-0",
        "input-1",
        "input-2",
        "input-3",
    )
    assert feature.calculated_at == BASE
    graph = build_evidence_graph(catalog, (*facts, feature))
    assert graph.closure(feature.evidence_id) == (
        feature.evidence_id,
        *(fact.evidence_id for fact in facts),
    )
    assert catalog.lookup(ttm.key, ttm.version) is ttm

    gap = EvidenceSeries(
        facts[:2] + facts[3:],
        (quarters[0], quarters[1], quarters[3]),
        SUBJECT,
        "fiscal-synthetic",
    )
    with pytest.raises(ResearchFeatureError, match="four"):
        calculate_ttm(ttm, gap)


def test_fiscal_labels_must_match_actual_admitted_period_anchors() -> None:
    raw = _raw("raw.fiscal.quarter.revenue.discrete")
    ttm = _derived("growth.synthetic.ttm", (raw, raw, raw, raw))
    facts = tuple(
        _fact(raw, Decimal("10"), quarter=FiscalQuarter(2024, quarter))
        for quarter in range(1, 5)
    )
    forged_periods = tuple(FiscalQuarter(2025, quarter) for quarter in range(1, 5))
    forged = EvidenceSeries(facts, forged_periods, SUBJECT, "fiscal-synthetic")
    with pytest.raises(ResearchFeatureError, match="does not match"):
        calculate_ttm(ttm, forged)

    with pytest.raises(ValueError, match="quarter"):
        FiscalQuarter(2024, True)


def test_quarterization_rejects_missing_or_wrong_same_fiscal_year_component() -> None:
    raw = _raw("raw.fiscal.ytd.revenue")
    quarter = _derived("growth.synthetic.quarter", (raw, raw))
    current = _fact(raw, Decimal("30"), quarter=FiscalQuarter(2024, 2))
    previous = _fact(raw, Decimal("10"), quarter=FiscalQuarter(2023, 4))

    feature = calculate_quarterized_ytd(
        quarter,
        current,
        previous,
        quarter=2,
    )

    assert feature.status is AvailabilityStatus.MISSING
    assert feature.value is None
    assert feature.outcome.reasons == (AvailabilityReason.MISSING_EXPECTED_QUARTER,)


def test_growth_and_momentum_keep_signed_current_values_and_block_bad_prior() -> None:
    raw = _raw("raw.price.close.unadjusted")
    growth = _derived("growth.synthetic", (raw, raw))
    momentum = _derived("momentum.synthetic", (raw, raw))
    current = _fact(raw, Decimal("-10"), quarter=FiscalQuarter(2024, 1))
    prior = _fact(raw, Decimal("20"), quarter=FiscalQuarter(2023, 1))

    result = calculate_growth(growth, current, prior)
    assert result.status is AvailabilityStatus.AVAILABLE
    assert result.value == Decimal("-1.5")

    assert calculate_momentum_12m_minus_1m(momentum, prior, current).value == Decimal(
        "-1.5"
    )
    zero_prior = _fact(raw, Decimal("0"), quarter=FiscalQuarter(2023, 1))
    blocked = calculate_growth(growth, current, zero_prior)
    assert blocked.status is AvailabilityStatus.UNSUPPORTED
    assert blocked.value is None
    assert blocked.outcome.reasons == (AvailabilityReason.UNSUPPORTED_DENOMINATOR,)


def test_unavailable_input_is_propagated_without_zero_substitution() -> None:
    raw = _raw("raw.fiscal.quarter.ocf.discrete")
    ttm = _derived("fcf.synthetic.ttm", (raw, raw, raw, raw))
    quarters = tuple(FiscalQuarter(2024, quarter) for quarter in range(1, 5))
    facts = tuple(
        _fact(raw, None if quarter == 3 else Decimal("10"), quarter=label)
        for quarter, label in enumerate(quarters, 1)
    )

    feature = calculate_ttm(
        ttm,
        EvidenceSeries(facts, quarters, SUBJECT, "fiscal-synthetic"),
    )

    assert feature.status is AvailabilityStatus.MISSING
    assert feature.value is None
    assert feature.outcome.reasons == (AvailabilityReason.MISSING_EXPECTED_QUARTER,)


def test_risk_features_use_ordered_complete_values() -> None:
    raw = _raw("raw.price.total_return.close")
    risk = _derived("risk.synthetic", (raw, raw, raw, raw))
    quarters = tuple(FiscalQuarter(2024, quarter) for quarter in range(1, 5))
    values = (Decimal("100"), Decimal("80"), Decimal("90"), Decimal("70"))
    facts = tuple(
        _fact(value_entry, value, quarter=period)
        for value_entry, value, period in zip((raw,) * 4, values, quarters, strict=True)
    )
    series = EvidenceSeries(facts, quarters, SUBJECT, "fiscal-synthetic")

    drawdown = calculate_maximum_drawdown(risk, series)
    assert drawdown.value == Decimal("0.3")

    volatility = calculate_sample_stddev(risk, series)
    assert volatility.value is not None
    assert volatility.value > Decimal("0")


def test_session_window_requires_matching_session_evidence() -> None:
    raw = _raw("raw.price.split_only.close")
    sma = _derived("trend.synthetic.sma", (raw, raw))
    periods = (FiscalQuarter(2024, 1), FiscalQuarter(2024, 2))
    base_facts = tuple(
        _fact(raw, value, quarter=period)
        for value, period in zip((Decimal("80"), Decimal("100")), periods, strict=True)
    )
    session_facts = tuple(
        replace(
            fact,
            timeframe=EvidenceTimeframe(
                EvidenceTimeframeKind.SESSION,
                datetime(2024, 1, index + 1, tzinfo=UTC),
                datetime(2024, 1, index + 1, 23, 59, tzinfo=UTC),
                anchor=f"session-{index}",
            ),
        )
        for index, fact in enumerate(base_facts)
    )
    window = EvidenceWindow(
        session_facts,
        ("session-0", "session-1"),
        SUBJECT,
        "exchange-synthetic",
    )

    feature = calculate_sma(sma, window, window_length=2)

    assert feature.value == Decimal("90")


def test_correlation_requires_exact_pair_periods_and_rejects_zero_variance() -> None:
    raw = _raw("raw.price.total_return.close")
    correlation = _derived("risk.synthetic.correlation", (raw, raw, raw, raw))
    periods = tuple(FiscalQuarter(2024, quarter) for quarter in range(1, 3))
    left = tuple(
        _fact(raw, Decimal(str(value)), quarter=period)
        for value, period in zip((1, 2), periods, strict=True)
    )
    right = tuple(_fact(raw, Decimal("5"), quarter=period) for period in periods)

    result = calculate_correlation(
        correlation,
        EvidenceSeries(left, periods, SUBJECT, "fiscal-synthetic"),
        EvidenceSeries(right, periods, SUBJECT, "fiscal-synthetic"),
    )

    assert result.status is AvailabilityStatus.UNSUPPORTED
    assert result.outcome.reasons == (AvailabilityReason.UNSUPPORTED_NONAPPLICABLE,)
