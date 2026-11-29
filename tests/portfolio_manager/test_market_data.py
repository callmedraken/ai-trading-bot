"""Focused synthetic tests for the PM2 market-data source boundary."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from trading_bot.domain import Symbol
from trading_bot.market_calendar import TradingSession
from trading_bot.portfolio_manager.market_data import (
    BENCHMARK_MEMBERSHIP_KEY,
    RAW_PRICE_CLOSE_KEY,
    SPLIT_ACTION_KEY,
    SPLIT_ADJUSTED_PRICE_KEY,
    TOTAL_RETURN_ACTION_KEY,
    TOTAL_RETURN_PRICE_KEY,
    CorporateActionKind,
    CorporateActionRecord,
    MarketDataFreshness,
    MarketPriceBasis,
    make_benchmark_membership_source_fact,
    make_corporate_action_source_fact,
    make_market_price_source,
    market_raw_catalog_entries,
    market_research_catalog,
    membership_binding_from_source_fact,
    validate_market_price_at_cutoff,
)
from trading_bot.portfolio_manager.research_catalog import AdjustmentBasis
from trading_bot.portfolio_manager.research_evidence import (
    AvailabilityReason,
    AvailabilityStatus,
    SnapshotMode,
    VersionAsOfWitness,
)

CATALOG_VERSION = "pm2-market-test-v1"
SESSION = TradingSession(datetime(2026, 11, 25, tzinfo=UTC).date())
PUBLISHED = datetime(2026, 11, 25, 22, 0, tzinfo=UTC)
RECEIVED = datetime(2026, 11, 25, 22, 3, tzinfo=UTC)


def _entry(key: str):
    return next(
        item for item in market_raw_catalog_entries(CATALOG_VERSION) if item.key == key
    )


def _price(*, basis: MarketPriceBasis, **kwargs):
    values = {
        "entry": _entry(
            {
                MarketPriceBasis.RAW: RAW_PRICE_CLOSE_KEY,
                MarketPriceBasis.SPLIT_ADJUSTED_PRICE: SPLIT_ADJUSTED_PRICE_KEY,
                MarketPriceBasis.TOTAL_RETURN: TOTAL_RETURN_PRICE_KEY,
            }[basis]
        ),
        "symbol": Symbol("AAPL"),
        "session": SESSION,
        "basis": basis,
        "close": Decimal("275.25"),
        "source_identity": "fake-alpaca-sip",
        "source_version": "response-v1",
        "available_at": PUBLISHED,
        "observed_at": RECEIVED,
        "source_record_id": "bar-aapl-2026-11-25",
        "source_content_digest": "digest-aapl-2026-11-25",
    }
    values.update(kwargs)
    return make_market_price_source(**values)


def test_market_catalog_keeps_price_action_and_membership_roles_distinct():
    entries = market_raw_catalog_entries(CATALOG_VERSION)
    assert [item.key for item in entries] == [
        RAW_PRICE_CLOSE_KEY,
        SPLIT_ADJUSTED_PRICE_KEY,
        TOTAL_RETURN_PRICE_KEY,
        SPLIT_ACTION_KEY,
        TOTAL_RETURN_ACTION_KEY,
        BENCHMARK_MEMBERSHIP_KEY,
    ]
    assert all(item.kind.value == "RAW" for item in entries)
    assert _entry(RAW_PRICE_CLOSE_KEY).basis.adjustment is AdjustmentBasis.UNADJUSTED
    assert (
        _entry(SPLIT_ADJUSTED_PRICE_KEY).basis.adjustment is AdjustmentBasis.SPLIT_ONLY
    )
    assert (
        _entry(TOTAL_RETURN_PRICE_KEY).basis.adjustment is AdjustmentBasis.TOTAL_RETURN
    )
    assert market_research_catalog(CATALOG_VERSION).lookup(BENCHMARK_MEMBERSHIP_KEY)


def test_current_close_preserves_session_basis_and_separate_receipt_time():
    source = _price(basis=MarketPriceBasis.RAW, benchmark="SP500")

    assert source.source_fact.status is AvailabilityStatus.AVAILABLE
    assert source.source_fact.value == Decimal("275.25")
    assert source.source_fact.available_at == PUBLISHED
    assert source.source_fact.observed_at == RECEIVED
    assert source.source_fact.timeframe.anchor == "XNYS:2026-11-25"
    assert source.benchmark == "SP500"
    assert source.session_complete is True


def test_stale_and_incomplete_closes_are_typed_unavailable_not_zero():
    stale = _price(basis=MarketPriceBasis.RAW, freshness=MarketDataFreshness.STALE)
    incomplete = _price(
        basis=MarketPriceBasis.RAW,
        freshness=MarketDataFreshness.CURRENT,
        session_complete=False,
    )

    assert stale.value is None
    assert stale.status is AvailabilityStatus.STALE
    assert (
        stale.source_fact.outcome.freshness_rule == "market-data-session-freshness-v1"
    )
    assert incomplete.value is None
    assert incomplete.status is AvailabilityStatus.MISSING
    assert incomplete.source_fact.outcome.reasons == (
        AvailabilityReason.MISSING_COVERAGE,
    )


def test_late_receipt_can_be_bound_to_exact_historical_version_witness():
    without_witness = _price(basis=MarketPriceBasis.RAW)
    fact = without_witness.source_fact
    witness = VersionAsOfWitness(
        source_fact_id=fact.evidence_id,
        source_version=fact.source_version,
        publication_at=fact.available_at,
        source_record_id=fact.source_record_id,
        source_content_digest=fact.source_content_digest,
        source_identity=fact.source_identity,
    )
    historical = _price(basis=MarketPriceBasis.RAW, as_of_witness=witness)

    assert historical.source_fact.observed_at > historical.source_fact.available_at
    assert historical.source_fact.as_of_witness == witness
    assert witness.proves(historical.source_fact, PUBLISHED)


def test_available_close_cannot_precede_the_session_close_boundary():
    source = _price(
        basis=MarketPriceBasis.RAW,
        available_at=datetime(2026, 11, 25, 20, 0, tzinfo=UTC),
    )

    assert source.freshness is MarketDataFreshness.INVALID
    assert source.status is AvailabilityStatus.INVALID
    assert source.source_fact.outcome.reasons == (AvailabilityReason.INVALID_TIMING,)


def test_price_source_reuses_nyse_session_calendar_for_session_identity():
    with pytest.raises(ValueError, match="not an XNYS session"):
        make_market_price_source(
            entry=_entry(RAW_PRICE_CLOSE_KEY),
            symbol=Symbol("AAPL"),
            session=TradingSession(datetime(2026, 11, 28, tzinfo=UTC).date()),
            basis=MarketPriceBasis.RAW,
            close=Decimal("275.25"),
            source_identity="fake-alpaca-sip",
            source_version="response-v1",
            available_at=PUBLISHED,
            observed_at=RECEIVED,
            source_record_id="bar-aapl-weekend",
            source_content_digest="digest-aapl-weekend",
        )


def test_cutoff_validation_checks_receipt_without_rewriting_publication():
    source = _price(basis=MarketPriceBasis.TOTAL_RETURN)

    validate_market_price_at_cutoff(source, RECEIVED, SnapshotMode.OPERATIONAL)
    assert source.source_fact.available_at == PUBLISHED
    assert source.source_fact.observed_at == RECEIVED


def test_price_basis_cannot_be_satisfied_by_another_entry():
    with pytest.raises(ValueError, match="exact RAW market entry"):
        make_market_price_source(
            entry=_entry(TOTAL_RETURN_PRICE_KEY),
            symbol=Symbol("AAPL"),
            session=SESSION,
            basis=MarketPriceBasis.RAW,
            close=Decimal("1"),
            source_identity="fake",
            source_version="v1",
            available_at=PUBLISHED,
            observed_at=RECEIVED,
            source_record_id="record",
            source_content_digest="digest",
        )


def test_corporate_actions_are_versioned_events_not_adjusted_prices():
    action = CorporateActionRecord(
        action_id="split-event-1",
        action_kind=CorporateActionKind.SPLIT,
        effective_at=datetime(2026, 11, 24, 5, 0, tzinfo=UTC),
        announced_at=datetime(2026, 11, 20, 14, 0, tzinfo=UTC),
        ratio_numerator=Decimal("2"),
        ratio_denominator=Decimal("1"),
    )
    fact = make_corporate_action_source_fact(
        entry=_entry(SPLIT_ACTION_KEY),
        symbol=Symbol("AAPL"),
        action=action,
        basis=MarketPriceBasis.SPLIT_ADJUSTED_PRICE,
        source_identity="fake-actions",
        source_version="actions-v1",
        available_at=PUBLISHED,
        observed_at=RECEIVED,
        source_record_id="action-record-1",
        source_content_digest="action-digest-1",
    )

    assert fact.entry.key == SPLIT_ACTION_KEY
    assert fact.entry.basis.adjustment is AdjustmentBasis.SPLIT_ONLY
    assert fact.value == action.value
    assert fact.effective_at == action.effective_at
    assert fact.observed_at != fact.effective_at


def test_benchmark_membership_is_explicit_and_can_bind_snapshot_membership():
    fact = make_benchmark_membership_source_fact(
        entry=_entry(BENCHMARK_MEMBERSHIP_KEY),
        benchmark="SP500",
        members=("AAPL", "MSFT"),
        effective_at=datetime(2026, 11, 1, tzinfo=UTC),
        available_at=PUBLISHED,
        observed_at=RECEIVED,
        source_identity="fake-membership",
        source_version="membership-v1",
        source_record_id="membership-record-1",
        source_content_digest="membership-digest-1",
    )
    binding = membership_binding_from_source_fact(fact)

    assert fact.subject.scope == "benchmark:SP500"
    assert binding.members == ("AAPL", "MSFT")
    assert binding.version == "membership-v1"
    assert binding.evidence_id == fact.evidence_id
