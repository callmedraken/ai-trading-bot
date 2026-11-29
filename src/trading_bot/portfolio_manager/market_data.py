"""Source-only PM2 market-data contracts.

This module is the small bridge between the provider-neutral daily market-data
contracts and the PM2C research evidence contracts.  It deliberately accepts
already observed, synthetic values only.  There is no HTTP client, credential
lookup, clock, provider session, adjustment calculation, or trading authority
here.

The three price bases are intentionally separate facts.  A raw regular-session
close is not a split-adjusted close, and neither is a total-return series.  A
corporate-action record is also not an adjusted price.  Callers must provide
the exact source version, publication/availability time, and local receipt
time; a later receipt never gets rewritten as a historical availability time.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Final
from zoneinfo import ZoneInfo

from trading_bot.domain import Symbol
from trading_bot.domain._validation import normalize_utc
from trading_bot.market_calendar import NYSEMarketCalendar, TradingSession
from trading_bot.portfolio_manager.models import canonical_decimal
from trading_bot.portfolio_manager.research_catalog import (
    AdjustmentBasis,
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
    AvailabilityReason,
    AvailabilityStatus,
    EvidenceContractError,
    EvidenceOutcome,
    EvidenceSubject,
    EvidenceTimeframe,
    EvidenceTimeframeKind,
    SnapshotMode,
    SourceFact,
    VersionAsOfWitness,
)
from trading_bot.portfolio_manager.research_snapshot import MembershipBinding

MARKET_DATA_CATALOG_FAMILY: Final[str] = "market_data"
MARKET_DATA_ENTRY_VERSION: Final[str] = "1"
XNYS_CALENDAR_ID: Final[str] = "XNYS"
ALPACA_SIP_DATA_BASIS: Final[str] = "ALPACA_SIP_DAILY_BAR"
BENCHMARK_MEMBERSHIP_DATA_BASIS: Final[str] = "BENCHMARK_MEMBERSHIP"
XNYS_REGULAR_CLOSE_LOCAL: Final[time] = time(16, 0)

_NEW_YORK: Final[ZoneInfo] = ZoneInfo("America/New_York")
_MISSING_CLOSE: Final[object] = object()


class MarketPriceBasis(StrEnum):
    """The only price bases this source boundary can name."""

    RAW = "RAW"
    SPLIT_ADJUSTED_PRICE = "SPLIT_ADJUSTED_PRICE"
    TOTAL_RETURN = "TOTAL_RETURN"


class MarketDataFreshness(StrEnum):
    """Typed freshness of a supplied source observation."""

    CURRENT = "CURRENT"
    STALE = "STALE"
    MISSING = "MISSING"
    INCOMPLETE = "INCOMPLETE"
    NOT_YET_AVAILABLE = "NOT_YET_AVAILABLE"
    INVALID = "INVALID"


class CorporateActionKind(StrEnum):
    """Small vocabulary for normalized synthetic action records."""

    SPLIT = "SPLIT"
    DIVIDEND = "DIVIDEND"
    SPINOFF = "SPINOFF"
    OTHER = "OTHER"


RAW_PRICE_CLOSE_KEY: Final[str] = "raw.price.close.unadjusted"
SPLIT_ADJUSTED_PRICE_KEY: Final[str] = "raw.price.close.split_adjusted"
TOTAL_RETURN_PRICE_KEY: Final[str] = "raw.price.close.total_return"
SPLIT_ACTION_KEY: Final[str] = "raw.price.action.split"
TOTAL_RETURN_ACTION_KEY: Final[str] = "raw.price.action.total_return"
BENCHMARK_MEMBERSHIP_KEY: Final[str] = "raw.classification.membership"


@dataclass(frozen=True, slots=True)
class CorporateActionRecord:
    """Normalized action metadata retained as an immutable source value.

    The PM2C value contract intentionally admits only immutable scalar tuples,
    so :func:`corporate_action_source_fact` renders this record into a fixed
    identifier vector while the typed record remains available to callers.
    ``announced_at`` is distinct from ``effective_at`` and publication is
    supplied separately to the source-fact constructor.
    """

    action_id: str
    action_kind: CorporateActionKind
    effective_at: datetime
    announced_at: datetime | None = None
    ratio_numerator: Decimal | None = None
    ratio_denominator: Decimal | None = None
    cash_amount: Decimal | None = None
    currency: str | None = None

    def __post_init__(self) -> None:
        _opaque(self.action_id, "action_id")
        if not isinstance(self.action_kind, CorporateActionKind):
            raise TypeError("action_kind must be CorporateActionKind")
        object.__setattr__(
            self, "effective_at", normalize_utc(self.effective_at, "effective_at")
        )
        if self.announced_at is not None:
            object.__setattr__(
                self,
                "announced_at",
                normalize_utc(self.announced_at, "announced_at"),
            )
        for name in ("ratio_numerator", "ratio_denominator", "cash_amount"):
            value = getattr(self, name)
            if value is not None:
                if type(value) is not Decimal or not value.is_finite() or value <= 0:
                    raise ValueError(f"{name} must be a finite positive Decimal")
        if (self.ratio_numerator is None) != (self.ratio_denominator is None):
            raise ValueError(
                "ratio numerator and denominator must be supplied together"
            )
        if self.currency is not None:
            if (
                type(self.currency) is not str
                or len(self.currency) != 3
                or not self.currency.isascii()
                or not self.currency.isalpha()
                or self.currency != self.currency.upper()
            ):
                raise ValueError("currency must be a three-letter uppercase code")
        if self.cash_amount is not None and self.currency is None:
            raise ValueError("cash_amount requires currency")

    @property
    def value(self) -> tuple[str, ...]:
        """Return the fixed PM2C immutable representation of this action."""

        return (
            f"id-{self.action_id}",
            f"kind-{self.action_kind.value}",
            f"effective-{_timestamp_token(self.effective_at)}",
            "announced-none"
            if self.announced_at is None
            else f"announced-{_timestamp_token(self.announced_at)}",
            "ratio-numerator-none"
            if self.ratio_numerator is None
            else f"ratio-numerator-{canonical_decimal(self.ratio_numerator)}",
            "ratio-denominator-none"
            if self.ratio_denominator is None
            else f"ratio-denominator-{canonical_decimal(self.ratio_denominator)}",
            "cash-none"
            if self.cash_amount is None
            else f"cash-{canonical_decimal(self.cash_amount)}",
            "currency-none" if self.currency is None else f"currency-{self.currency}",
        )


@dataclass(frozen=True, slots=True)
class MarketPriceSource:
    """Typed view over one PM2C raw price ``SourceFact``.

    ``source_fact`` remains the authority.  This wrapper keeps the session,
    named basis, freshness and session-completeness declaration together for
    source-boundary callers without adding a second price identity.
    """

    source_fact: SourceFact
    symbol: Symbol
    session: TradingSession
    basis: MarketPriceBasis
    freshness: MarketDataFreshness
    session_complete: bool
    benchmark: str | None = None

    def __post_init__(self) -> None:
        if type(self.source_fact) is not SourceFact:
            raise TypeError("source_fact must be SourceFact")
        if type(self.symbol) is not Symbol:
            raise TypeError("symbol must be Symbol")
        if type(self.session) is not TradingSession:
            raise TypeError("session must be TradingSession")
        if not isinstance(self.basis, MarketPriceBasis):
            raise TypeError("basis must be MarketPriceBasis")
        if not isinstance(self.freshness, MarketDataFreshness):
            raise TypeError("freshness must be MarketDataFreshness")
        if type(self.session_complete) is not bool:
            raise TypeError("session_complete must be bool")
        if self.benchmark is not None:
            _opaque(self.benchmark, "benchmark")
        expected_key = _price_key(self.basis)
        if self.source_fact.entry.key != expected_key:
            raise ValueError("source fact key does not match price basis")
        if self.source_fact.subject.symbol != self.symbol:
            raise ValueError("source fact subject does not match symbol")
        if self.source_fact.timeframe != _session_timeframe(self.session):
            raise ValueError("source fact timeframe does not match session")
        if (
            self.session_complete is False
            and self.source_fact.status is AvailabilityStatus.AVAILABLE
        ):
            raise ValueError("an incomplete session cannot expose an available close")

    @property
    def value(self) -> Decimal | None:
        """Return the close only when the source fact is available."""

        return (
            self.source_fact.value
            if self.source_fact.status is AvailabilityStatus.AVAILABLE
            else None
        )  # type: ignore[return-value]

    @property
    def status(self) -> AvailabilityStatus:
        return self.source_fact.status


def market_raw_catalog_entries(catalog_version: str) -> tuple[CatalogEntry, ...]:
    """Return the exact PM2 market RAW catalog entries.

    This helper does not create a :class:`ResearchCatalog`; callers can append
    the returned entries to other PM2C entries before constructing one.  Every
    entry is RAW and has no provider or executable formula dependency.
    """

    _opaque(catalog_version, "catalog_version")
    return (
        _price_entry(catalog_version, RAW_PRICE_CLOSE_KEY, AdjustmentBasis.UNADJUSTED),
        _price_entry(
            catalog_version,
            SPLIT_ADJUSTED_PRICE_KEY,
            AdjustmentBasis.SPLIT_ONLY,
        ),
        _price_entry(
            catalog_version,
            TOTAL_RETURN_PRICE_KEY,
            AdjustmentBasis.TOTAL_RETURN,
        ),
        _action_entry(
            catalog_version,
            SPLIT_ACTION_KEY,
            AdjustmentBasis.SPLIT_ONLY,
        ),
        _action_entry(
            catalog_version,
            TOTAL_RETURN_ACTION_KEY,
            AdjustmentBasis.TOTAL_RETURN,
        ),
        CatalogEntry(
            catalog_version=catalog_version,
            key=BENCHMARK_MEMBERSHIP_KEY,
            version=MARKET_DATA_ENTRY_VERSION,
            family=MARKET_DATA_CATALOG_FAMILY,
            kind=EntryKind.RAW,
            value_spec=ValueSpec(
                ValueKind.IDENTIFIER_VECTOR,
                unit="security_id",
                element_kind=ValueKind.IDENTIFIER,
                validation_rules=("ordered_unique_members",),
            ),
            scope=ScopeSpec("benchmark"),
            period_basis=PeriodSpec("effective_membership", anchor="effective_at"),
            window=WindowSpec("membership_interval", calendar=XNYS_CALENDAR_ID),
            basis=EvidenceBasis(
                calendar=XNYS_CALENDAR_ID,
                adjustment=AdjustmentBasis.UNADJUSTED,
                data_basis=BENCHMARK_MEMBERSHIP_DATA_BASIS,
            ),
            availability_rules=(
                "exact_publication_witness_required",
                "complete_membership_required",
            ),
            domain_rules=(
                "benchmark_role_explicit",
                "effective_time_distinct_from_publication",
                "current_membership_not_projected_backward",
            ),
        ),
    )


def market_research_catalog(catalog_version: str) -> ResearchCatalog:
    """Build a standalone catalog containing only market RAW entries."""

    return ResearchCatalog(catalog_version, market_raw_catalog_entries(catalog_version))


def make_market_price_source(
    *,
    entry: CatalogEntry,
    symbol: Symbol,
    session: TradingSession,
    basis: MarketPriceBasis,
    close: Decimal | None,
    source_identity: str,
    source_version: str,
    available_at: datetime | None,
    observed_at: datetime | None,
    source_record_id: str,
    source_content_digest: str,
    freshness: MarketDataFreshness = MarketDataFreshness.CURRENT,
    session_complete: bool = True,
    benchmark: str | None = None,
    session_close_at: datetime | None = None,
    as_of_witness: VersionAsOfWitness | None = None,
    revision_id: str | None = None,
    revision_predecessor=None,
    revision_predecessor_available_at: datetime | None = None,
) -> MarketPriceSource:
    """Create one typed synthetic/fake price source fact.

    A non-current, missing, stale, invalid, or incomplete observation carries
    no numeric substitute.  ``available_at`` is source publication/availability
    and ``observed_at`` is local receipt; they are intentionally independent.
    This validates only the supplied session-completeness declaration and exact
    session/timing shape. It does not qualify provider pagination, selected
    symbol coverage, correction retention, or source rights.
    """

    if type(symbol) is not Symbol:
        raise TypeError("symbol must be Symbol")
    if type(session) is not TradingSession:
        raise TypeError("session must be TradingSession")
    _require_nyse_session(session)
    if not isinstance(basis, MarketPriceBasis):
        raise TypeError("basis must be MarketPriceBasis")
    if not isinstance(freshness, MarketDataFreshness):
        raise TypeError("freshness must be MarketDataFreshness")
    if type(session_complete) is not bool:
        raise TypeError("session_complete must be bool")
    _require_exact_entry(entry, _price_key(basis))
    if benchmark is not None:
        _opaque(benchmark, "benchmark")

    session_close = _session_close_at(session, session_close_at)
    timing_invalid = (
        freshness is MarketDataFreshness.CURRENT
        and close is not None
        and (
            available_at is None
            or normalize_utc(available_at, "available_at") < session_close
        )
    )
    effective_freshness = MarketDataFreshness.INVALID if timing_invalid else freshness
    outcome = _price_outcome(
        close,
        effective_freshness,
        session_complete,
        timing_invalid=timing_invalid,
    )
    fact = _make_fact(
        entry=entry,
        subject=EvidenceSubject(symbol=symbol),
        outcome=outcome,
        source_identity=source_identity,
        source_version=source_version,
        timeframe=_session_timeframe(session),
        available_at=available_at,
        observed_at=observed_at,
        source_record_id=source_record_id,
        source_content_digest=source_content_digest,
        as_of_witness=as_of_witness,
        revision_id=revision_id,
        revision_predecessor=revision_predecessor,
        revision_predecessor_available_at=revision_predecessor_available_at,
    )
    return MarketPriceSource(
        source_fact=fact,
        symbol=symbol,
        session=session,
        basis=basis,
        freshness=effective_freshness,
        session_complete=session_complete,
        benchmark=benchmark,
    )


def validate_market_price_at_cutoff(
    source: MarketPriceSource,
    cutoff: datetime,
    mode: SnapshotMode,
    *,
    witness: VersionAsOfWitness | None = None,
) -> None:
    """Validate the source fact's timing at an operational or historical cutoff.

    This validates one already-built source fact and its declared session
    completeness; it does not discover missing symbols, call a provider, or
    qualify the provider's broader coverage.  Available facts use PM2C's exact
    receipt/publication firewall.  Unavailable facts remain unavailable and
    are not turned into a numeric fallback.
    """

    if type(source) is not MarketPriceSource:
        raise TypeError("source must be MarketPriceSource")
    if not source.session_complete:
        raise EvidenceContractError("an incomplete market session cannot be admitted")
    if source.source_fact.status is AvailabilityStatus.AVAILABLE:
        source.source_fact.validate_cutoff(cutoff, mode, witness=witness)
        return
    normalized_cutoff = normalize_utc(cutoff, "cutoff")
    fact = source.source_fact
    if fact.available_at is not None and fact.available_at > normalized_cutoff:
        if fact.status is not AvailabilityStatus.NOT_YET_AVAILABLE:
            raise EvidenceContractError(
                "late market-data publication must be typed NOT_YET_AVAILABLE"
            )
    if (
        mode is SnapshotMode.OPERATIONAL
        and fact.observed_at is not None
        and fact.observed_at > normalized_cutoff
        and fact.status is not AvailabilityStatus.NOT_YET_AVAILABLE
    ):
        raise EvidenceContractError(
            "late market-data receipt must remain typed NOT_YET_AVAILABLE"
        )


def make_corporate_action_source_fact(
    *,
    entry: CatalogEntry,
    symbol: Symbol,
    action: CorporateActionRecord,
    basis: MarketPriceBasis,
    source_identity: str,
    source_version: str,
    available_at: datetime,
    observed_at: datetime,
    source_record_id: str,
    source_content_digest: str,
    as_of_witness: VersionAsOfWitness | None = None,
    revision_id: str | None = None,
    revision_predecessor=None,
    revision_predecessor_available_at: datetime | None = None,
) -> SourceFact:
    """Create one synthetic/fake corporate-action RAW ``SourceFact``.

    The requested basis selects the exact action key.  A split action cannot
    accidentally satisfy a total-return action entry, and publication/receipt
    are kept independent from the action effective time.
    The caller supplies already-normalized action semantics; this constructor
    does not qualify provider action completeness or revision retention.
    """

    if type(symbol) is not Symbol:
        raise TypeError("symbol must be Symbol")
    if type(action) is not CorporateActionRecord:
        raise TypeError("action must be CorporateActionRecord")
    if basis not in (
        MarketPriceBasis.SPLIT_ADJUSTED_PRICE,
        MarketPriceBasis.TOTAL_RETURN,
    ):
        raise ValueError(
            "corporate actions require SPLIT_ADJUSTED_PRICE or TOTAL_RETURN basis"
        )
    entry_key = (
        SPLIT_ACTION_KEY
        if basis is MarketPriceBasis.SPLIT_ADJUSTED_PRICE
        else TOTAL_RETURN_ACTION_KEY
    )
    _require_exact_entry(entry, entry_key)
    outcome = EvidenceOutcome(AvailabilityStatus.AVAILABLE, action.value)
    fact = _make_fact(
        entry=entry,
        subject=EvidenceSubject(symbol=symbol),
        outcome=outcome,
        source_identity=source_identity,
        source_version=source_version,
        timeframe=EvidenceTimeframe(EvidenceTimeframeKind.INSTANT, action.effective_at),
        available_at=available_at,
        observed_at=observed_at,
        effective_at=action.effective_at,
        source_record_id=source_record_id,
        source_content_digest=source_content_digest,
        as_of_witness=as_of_witness,
        revision_id=revision_id,
        revision_predecessor=revision_predecessor,
        revision_predecessor_available_at=revision_predecessor_available_at,
    )
    return fact


def make_benchmark_membership_source_fact(
    *,
    entry: CatalogEntry,
    benchmark: str,
    members: tuple[str, ...],
    effective_at: datetime,
    available_at: datetime | None,
    observed_at: datetime | None,
    source_identity: str,
    source_version: str,
    source_record_id: str,
    source_content_digest: str,
    effective_until: datetime | None = None,
    as_of_witness: VersionAsOfWitness | None = None,
    revision_id: str | None = None,
    revision_predecessor=None,
    revision_predecessor_available_at: datetime | None = None,
) -> SourceFact:
    """Create an explicit benchmark membership source fact.

    Membership is never inferred from current classification metadata.  The
    caller supplies the ordered member set, effective interval, and exact
    source version/provenance.
    This validates the ordered set only; it does not independently prove
    benchmark archive coverage.
    """

    _require_exact_entry(entry, BENCHMARK_MEMBERSHIP_KEY)
    _opaque(benchmark, "benchmark")
    normalized_members = _members(members)
    effective_at = normalize_utc(effective_at, "effective_at")
    if effective_until is not None:
        effective_until = normalize_utc(effective_until, "effective_until")
        if effective_until <= effective_at:
            raise ValueError("effective_until must follow effective_at")
    outcome = EvidenceOutcome(AvailabilityStatus.AVAILABLE, normalized_members)
    return _make_fact(
        entry=entry,
        subject=EvidenceSubject(scope=f"benchmark:{benchmark}"),
        outcome=outcome,
        source_identity=source_identity,
        source_version=source_version,
        timeframe=EvidenceTimeframe(
            EvidenceTimeframeKind.PERIOD,
            effective_at,
            effective_until or datetime.max.replace(tzinfo=UTC),
            anchor=f"{benchmark}:{effective_at.date().isoformat()}",
        ),
        available_at=available_at,
        observed_at=observed_at,
        effective_at=effective_at,
        source_record_id=source_record_id,
        source_content_digest=source_content_digest,
        as_of_witness=as_of_witness,
        revision_id=revision_id,
        revision_predecessor=revision_predecessor,
        revision_predecessor_available_at=revision_predecessor_available_at,
    )


def membership_binding_from_source_fact(fact: SourceFact) -> MembershipBinding:
    """Convert one available benchmark membership fact into PM2C binding."""

    if type(fact) is not SourceFact or fact.entry.key != BENCHMARK_MEMBERSHIP_KEY:
        raise TypeError("fact must be a benchmark membership SourceFact")
    if fact.status is not AvailabilityStatus.AVAILABLE:
        raise ValueError("benchmark membership must be available")
    if fact.effective_at is None or not isinstance(fact.value, tuple):
        raise ValueError("benchmark membership lacks effective time or members")
    return MembershipBinding(
        entry=fact.entry,
        subject=fact.subject,
        evidence_id=fact.evidence_id,
        version=fact.source_version,
        effective_at=fact.effective_at,
        members=tuple(fact.value),
    )


def _price_entry(
    catalog_version: str, key: str, adjustment: AdjustmentBasis
) -> CatalogEntry:
    return CatalogEntry(
        catalog_version=catalog_version,
        key=key,
        version=MARKET_DATA_ENTRY_VERSION,
        family=MARKET_DATA_CATALOG_FAMILY,
        kind=EntryKind.RAW,
        value_spec=ValueSpec(
            ValueKind.DECIMAL,
            unit="USD/share",
            currency="USD",
            validation_rules=("finite_positive", "exact_session_close"),
        ),
        scope=ScopeSpec("security"),
        period_basis=PeriodSpec(
            "trading_session", relation="regular_session", anchor="session"
        ),
        window=WindowSpec("one_session", length=1, calendar=XNYS_CALENDAR_ID),
        basis=EvidenceBasis(
            calendar=XNYS_CALENDAR_ID,
            adjustment=adjustment,
            data_basis=ALPACA_SIP_DATA_BASIS,
        ),
        availability_rules=(
            "exact_source_version_required",
            "complete_session_required",
            "receipt_time_separate_from_publication",
        ),
        domain_rules=(
            "regular_session_close_only",
            "no_basis_alias",
            "missing_is_not_zero",
        ),
    )


def _action_entry(
    catalog_version: str, key: str, adjustment: AdjustmentBasis
) -> CatalogEntry:
    return CatalogEntry(
        catalog_version=catalog_version,
        key=key,
        version=MARKET_DATA_ENTRY_VERSION,
        family=MARKET_DATA_CATALOG_FAMILY,
        kind=EntryKind.RAW,
        value_spec=ValueSpec(
            ValueKind.IDENTIFIER_VECTOR,
            unit="corporate_action_record_v1",
            element_kind=ValueKind.IDENTIFIER,
            validation_rules=("fixed_action_record",),
        ),
        scope=ScopeSpec("security"),
        period_basis=PeriodSpec("effective_action", anchor="effective_at"),
        window=WindowSpec("one_action", length=1, calendar=XNYS_CALENDAR_ID),
        basis=EvidenceBasis(
            calendar=XNYS_CALENDAR_ID,
            adjustment=adjustment,
            data_basis="ALPACA_CORPORATE_ACTION",
        ),
        availability_rules=(
            "exact_source_version_required",
            "publication_time_required",
            "receipt_time_separate_from_publication",
        ),
        domain_rules=(
            "effective_time_distinct_from_publication",
            "action_revision_append_only",
            "split_and_total_return_separate",
        ),
    )


def _price_key(basis: MarketPriceBasis) -> str:
    return {
        MarketPriceBasis.RAW: RAW_PRICE_CLOSE_KEY,
        MarketPriceBasis.SPLIT_ADJUSTED_PRICE: SPLIT_ADJUSTED_PRICE_KEY,
        MarketPriceBasis.TOTAL_RETURN: TOTAL_RETURN_PRICE_KEY,
    }[basis]


def _require_exact_entry(entry: CatalogEntry, expected_key: str) -> None:
    if type(entry) is not CatalogEntry:
        raise TypeError("entry must be CatalogEntry")
    if entry.kind is not EntryKind.RAW or entry.key != expected_key:
        raise ValueError(f"entry must be the exact RAW market entry {expected_key!r}")
    expected = next(
        item
        for item in market_raw_catalog_entries(entry.catalog_version)
        if item.key == expected_key
    )
    if entry != expected:
        raise ValueError("entry is not the exact market catalog declaration")


def _price_outcome(
    close: Decimal | None,
    freshness: MarketDataFreshness,
    session_complete: bool,
    *,
    timing_invalid: bool = False,
) -> EvidenceOutcome[Decimal]:
    if type(close) is not Decimal and close is not None:
        return EvidenceOutcome(
            AvailabilityStatus.INVALID,
            reasons=(AvailabilityReason.INVALID_TYPE,),
        )
    if not session_complete:
        return EvidenceOutcome(
            AvailabilityStatus.MISSING,
            reasons=(AvailabilityReason.MISSING_COVERAGE,),
        )
    if timing_invalid:
        return EvidenceOutcome(
            AvailabilityStatus.INVALID,
            reasons=(AvailabilityReason.INVALID_TIMING,),
        )
    if freshness is MarketDataFreshness.CURRENT:
        if close is None:
            return EvidenceOutcome(
                AvailabilityStatus.MISSING,
                reasons=(AvailabilityReason.MISSING_REQUIRED_INPUT,),
            )
        if not close.is_finite() or close <= 0:
            return EvidenceOutcome(
                AvailabilityStatus.INVALID,
                reasons=(AvailabilityReason.INVALID_MALFORMED,),
            )
        return EvidenceOutcome(AvailabilityStatus.AVAILABLE, close)
    if freshness is MarketDataFreshness.STALE:
        return EvidenceOutcome(
            AvailabilityStatus.STALE,
            reasons=(AvailabilityReason.STALE_NAMED_RULE,),
            freshness_rule="market-data-session-freshness-v1",
        )
    if freshness is MarketDataFreshness.NOT_YET_AVAILABLE:
        return EvidenceOutcome(
            AvailabilityStatus.NOT_YET_AVAILABLE,
            reasons=(AvailabilityReason.NOT_YET_AVAILABLE_PUBLICATION,),
        )
    if freshness is MarketDataFreshness.INCOMPLETE:
        return EvidenceOutcome(
            AvailabilityStatus.MISSING,
            reasons=(AvailabilityReason.MISSING_COVERAGE,),
        )
    if freshness is MarketDataFreshness.INVALID:
        return EvidenceOutcome(
            AvailabilityStatus.INVALID,
            reasons=(AvailabilityReason.INVALID_MALFORMED,),
        )
    return EvidenceOutcome(
        AvailabilityStatus.MISSING,
        reasons=(AvailabilityReason.MISSING_REQUIRED_INPUT,),
    )


def _make_fact(
    *,
    entry: CatalogEntry,
    subject: EvidenceSubject,
    outcome: EvidenceOutcome,
    source_identity: str,
    source_version: str,
    timeframe: EvidenceTimeframe,
    available_at: datetime | None,
    observed_at: datetime | None,
    source_record_id: str,
    source_content_digest: str,
    effective_at: datetime | None = None,
    as_of_witness: VersionAsOfWitness | None = None,
    revision_id: str | None = None,
    revision_predecessor=None,
    revision_predecessor_available_at: datetime | None = None,
) -> SourceFact:
    """Build a fact, then attach a witness in a second pass to avoid a cycle."""

    if type(timeframe) is not EvidenceTimeframe:
        raise TypeError("timeframe must be EvidenceTimeframe")
    base = SourceFact(
        entry=entry,
        subject=subject,
        source_identity=source_identity,
        source_version=source_version,
        outcome=outcome,
        timeframe=timeframe,
        available_at=available_at,
        observed_at=observed_at,
        effective_at=effective_at,
        revision_id=revision_id,
        revision_predecessor=revision_predecessor,
        revision_predecessor_available_at=revision_predecessor_available_at,
        source_record_id=source_record_id,
        source_content_digest=source_content_digest,
    )
    if as_of_witness is None:
        return base
    if as_of_witness.source_fact_id != base.evidence_id:
        raise ValueError("as_of_witness source_fact_id does not match source fact")
    return SourceFact(
        entry=entry,
        subject=subject,
        source_identity=source_identity,
        source_version=source_version,
        outcome=outcome,
        timeframe=timeframe,
        available_at=available_at,
        observed_at=observed_at,
        effective_at=effective_at,
        revision_id=revision_id,
        revision_predecessor=revision_predecessor,
        revision_predecessor_available_at=revision_predecessor_available_at,
        source_record_id=source_record_id,
        source_content_digest=source_content_digest,
        as_of_witness=as_of_witness,
    )


def _session_timeframe(session: TradingSession) -> EvidenceTimeframe:
    start_local = datetime.combine(session.session_date, time.min, tzinfo=_NEW_YORK)
    end_local = start_local + timedelta(days=1)
    return EvidenceTimeframe(
        EvidenceTimeframeKind.SESSION,
        start_local.astimezone(_NEW_YORK),
        end_local.astimezone(_NEW_YORK),
        anchor=f"{XNYS_CALENDAR_ID}:{session.session_date.isoformat()}",
    )


def _require_nyse_session(session: TradingSession) -> None:
    local_noon = datetime.combine(session.session_date, time(12), tzinfo=_NEW_YORK)
    if not NYSEMarketCalendar().is_trading_session(local_noon):
        raise ValueError(f"{session.session_date.isoformat()} is not an XNYS session")


def _session_close_at(session: TradingSession, supplied: datetime | None) -> datetime:
    """Return a NYSE close bound to the supplied session date.

    The current reusable calendar exposes session dates, not early-close
    metadata.  Callers handling an early close may provide its exact local
    close timestamp; otherwise the conservative regular-session 16:00 ET
    boundary is used.  This is only a timing sanity check, not provider
    qualification.
    """

    if supplied is None:
        local = datetime.combine(
            session.session_date, XNYS_REGULAR_CLOSE_LOCAL, tzinfo=_NEW_YORK
        )
        return local.astimezone(UTC)
    normalized = normalize_utc(supplied, "session_close_at")
    if normalized.astimezone(_NEW_YORK).date() != session.session_date:
        raise ValueError("session_close_at must be on the supplied NYSE session date")
    return normalized


def _members(members: tuple[str, ...]) -> tuple[str, ...]:
    values = tuple(members)
    if not values or any(
        type(value) is not str or not value.strip() for value in values
    ):
        raise ValueError("members must be a nonempty tuple of nonblank IDs")
    if len(set(values)) != len(values):
        raise ValueError("members must be unique and preserve caller order")
    for value in values:
        _opaque(value, "member")
    return values


def _opaque(value: str, name: str) -> None:
    if (
        type(value) is not str
        or not value.strip()
        or any(character.isspace() or character in "/\\" for character in value)
    ):
        raise ValueError(f"{name} must be a nonblank canonical opaque ID")


def _timestamp_token(value: datetime) -> str:
    """Render UTC time without ``+`` so it fits PM2C identifier tokens."""

    return normalize_utc(value, "timestamp").isoformat().replace("+00:00", "Z")


__all__ = [
    "ALPACA_SIP_DATA_BASIS",
    "BENCHMARK_MEMBERSHIP_DATA_BASIS",
    "BENCHMARK_MEMBERSHIP_KEY",
    "MARKET_DATA_CATALOG_FAMILY",
    "MARKET_DATA_ENTRY_VERSION",
    "CorporateActionKind",
    "CorporateActionRecord",
    "MarketDataFreshness",
    "MarketPriceBasis",
    "MarketPriceSource",
    "RAW_PRICE_CLOSE_KEY",
    "SPLIT_ACTION_KEY",
    "SPLIT_ADJUSTED_PRICE_KEY",
    "TOTAL_RETURN_ACTION_KEY",
    "TOTAL_RETURN_PRICE_KEY",
    "XNYS_CALENDAR_ID",
    "XNYS_REGULAR_CLOSE_LOCAL",
    "make_benchmark_membership_source_fact",
    "make_corporate_action_source_fact",
    "make_market_price_source",
    "market_raw_catalog_entries",
    "market_research_catalog",
    "membership_binding_from_source_fact",
    "validate_market_price_at_cutoff",
]
