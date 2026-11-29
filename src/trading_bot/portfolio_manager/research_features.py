"""Deterministic, provider-neutral PM2E research feature calculations.

This module consumes already admitted :class:`SourceFact` values (and, when a
feature is composed from another feature, :class:`DerivedFeature` values).  It
does not create catalog entries, acquire data, infer periods, choose a source,
or turn a feature into a recommendation.  The caller supplies the exact
derived ``CatalogEntry`` and the final ``EvidenceGraph`` remains the authority
for catalog identity, dependency roles, and snapshot admission.

The small public API is intentionally boring: ``EvidenceSeries`` binds an
ordered set of facts to explicit fiscal-quarter labels, ``calculate_*``
functions emit one immutable ``DerivedFeature``, and ``admit_snapshot`` simply
delegates to ``ResearchSnapshot.admit``.  Missing, stale, future, conflicted,
and invalid inputs are never replaced with a numeric value.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, localcontext
from typing import Final

from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio_manager.models import (
    PortfolioObservation,
    decimal_multiply,
    decimal_subtract,
    decimal_sum,
)
from trading_bot.portfolio_manager.research_catalog import (
    CatalogEntry,
    EntryKind,
    ResearchCatalog,
    ratio,
    simple_return,
)
from trading_bot.portfolio_manager.research_evidence import (
    AvailabilityReason,
    AvailabilityStatus,
    DerivedFeature,
    EvidenceDependency,
    EvidenceGraph,
    EvidenceOutcome,
    EvidenceSubject,
    EvidenceTimeframe,
    EvidenceTimeframeKind,
    SnapshotMode,
    SourceFact,
    VersionAsOfWitness,
)
from trading_bot.portfolio_manager.research_snapshot import (
    MembershipBinding,
    ResearchSnapshot,
    SnapshotSlotRequest,
)

EvidenceNode = SourceFact | DerivedFeature
_ZERO: Final = Decimal("0")
_ONE: Final = Decimal("1")
_QUARTER_KEYS: Final = frozenset({1, 2, 3, 4})


class ResearchFeatureError(ValueError):
    """Raised when a feature request is not an explicit admissible contract."""


@dataclass(frozen=True, slots=True, order=True)
class FiscalQuarter:
    """An explicit issuer fiscal-quarter label.

    Period labels are caller-provided metadata.  The calculator only verifies
    adjacency; it never maps calendar dates to fiscal quarters.
    """

    fiscal_year: int
    quarter: int

    def __post_init__(self) -> None:
        if isinstance(self.fiscal_year, bool) or not isinstance(self.fiscal_year, int):
            raise TypeError("fiscal_year must be an integer")
        if isinstance(self.quarter, bool) or self.quarter not in _QUARTER_KEYS:
            raise ValueError("quarter must be 1, 2, 3, or 4")

    @property
    def anchor(self) -> str:
        return f"FY{self.fiscal_year}Q{self.quarter}"

    def next(self) -> FiscalQuarter:
        if self.quarter == 4:
            return FiscalQuarter(self.fiscal_year + 1, 1)
        return FiscalQuarter(self.fiscal_year, self.quarter + 1)

    def previous(self) -> FiscalQuarter:
        if self.quarter == 1:
            return FiscalQuarter(self.fiscal_year - 1, 4)
        return FiscalQuarter(self.fiscal_year, self.quarter - 1)


@dataclass(frozen=True, slots=True)
class EvidenceSeries:
    """Ordered evidence and explicit fiscal labels for a fixed-window formula."""

    points: tuple[EvidenceNode, ...]
    periods: tuple[FiscalQuarter, ...]
    subject: EvidenceSubject
    calendar: str

    def __post_init__(self) -> None:
        points = tuple(self.points)
        periods = tuple(self.periods)
        if not points:
            raise ResearchFeatureError("an evidence series cannot be empty")
        if len(points) != len(periods):
            raise ResearchFeatureError(
                "series points and periods must have equal length"
            )
        if not all(isinstance(item, (SourceFact, DerivedFeature)) for item in points):
            raise TypeError("series points must be SourceFact or DerivedFeature values")
        if not all(isinstance(item, FiscalQuarter) for item in periods):
            raise TypeError("series periods must be FiscalQuarter values")
        if not isinstance(self.subject, EvidenceSubject):
            raise TypeError("series subject must be EvidenceSubject")
        if not isinstance(self.calendar, str) or not self.calendar.strip():
            raise ValueError("series calendar must be nonblank")
        if any(item.subject != self.subject for item in points):
            raise ResearchFeatureError("series points must share one exact subject")
        bases = tuple(item.entry.basis for item in points)
        if any(item != bases[0] for item in bases[1:]):
            raise ResearchFeatureError("series points must share one exact basis")
        if any(
            points[index].entry.value_spec != points[0].entry.value_spec
            for index in range(1, len(points))
        ):
            raise ResearchFeatureError(
                "series points must share one value specification"
            )
        if len(set(periods)) != len(periods):
            raise ResearchFeatureError("series periods must be unique")
        object.__setattr__(self, "points", points)
        object.__setattr__(self, "periods", periods)

    @property
    def values(self) -> tuple[Decimal, ...] | None:
        """Return values when every point is available, otherwise ``None``."""

        if any(not item.outcome.available for item in self.points):
            return None
        values = tuple(item.value for item in self.points)
        if not all(isinstance(item, Decimal) and item.is_finite() for item in values):
            raise ResearchFeatureError("numeric feature series requires Decimal values")
        return values

    def require_consecutive(self) -> None:
        for point, period in zip(self.points, self.periods, strict=True):
            timeframe = point.timeframe
            if (
                timeframe is None
                or timeframe.kind is not EvidenceTimeframeKind.PERIOD
                or timeframe.anchor != period.anchor
            ):
                raise ResearchFeatureError(
                    "fiscal quarter label does not match the admitted evidence period"
                )
        for previous, current in zip(self.periods, self.periods[1:], strict=False):
            if current != previous.next():
                raise ResearchFeatureError(
                    "series contains a skipped or invalid quarter"
                )
        for previous, current in zip(self.points, self.points[1:], strict=False):
            previous_frame = previous.timeframe
            current_frame = current.timeframe
            assert previous_frame is not None and current_frame is not None
            if current_frame.start <= previous_frame.start:
                raise ResearchFeatureError(
                    "evidence periods are duplicated or out of order"
                )
            if (
                previous_frame.end is not None
                and current_frame.start < previous_frame.end
            ):
                raise ResearchFeatureError("evidence periods overlap")

    def require_same_fiscal_year(self) -> None:
        years = {item.fiscal_year for item in self.periods}
        if len(years) != 1:
            raise ResearchFeatureError(
                "quarterization components must share a fiscal year"
            )


# A short alias is useful to callers that use “fact” rather than “evidence”.
FactSeries = EvidenceSeries


@dataclass(frozen=True, slots=True)
class EvidenceWindow:
    """Ordered non-fiscal-session/window evidence for trend and risk formulas."""

    points: tuple[EvidenceNode, ...]
    anchors: tuple[str, ...]
    subject: EvidenceSubject
    calendar: str
    basis: str | None = None

    def __post_init__(self) -> None:
        points = tuple(self.points)
        anchors = tuple(self.anchors)
        if not points or len(points) != len(anchors):
            raise ResearchFeatureError(
                "window points and anchors must be nonempty and equal"
            )
        if not all(isinstance(item, (SourceFact, DerivedFeature)) for item in points):
            raise TypeError("window points must be SourceFact or DerivedFeature values")
        if any(not isinstance(anchor, str) or not anchor.strip() for anchor in anchors):
            raise ValueError("window anchors must be nonblank")
        if len(set(anchors)) != len(anchors):
            raise ResearchFeatureError("window anchors must be unique")
        if any(item.subject != self.subject for item in points):
            raise ResearchFeatureError("window points must share one exact subject")
        if any(
            item.entry.value_spec != points[0].entry.value_spec for item in points[1:]
        ):
            raise ResearchFeatureError(
                "window points must share one value specification"
            )
        if not isinstance(self.calendar, str) or not self.calendar.strip():
            raise ValueError("window calendar must be nonblank")
        object.__setattr__(self, "points", points)
        object.__setattr__(self, "anchors", anchors)

    @property
    def values(self) -> tuple[Decimal, ...] | None:
        if any(not item.outcome.available for item in self.points):
            return None
        values = tuple(item.value for item in self.points)
        if not all(isinstance(item, Decimal) and item.is_finite() for item in values):
            raise ResearchFeatureError("numeric feature window requires Decimal values")
        return values

    def require_complete(self) -> None:
        previous_start: datetime | None = None
        for point, anchor in zip(self.points, self.anchors, strict=True):
            frame = point.timeframe
            if frame is None or frame.kind not in {
                EvidenceTimeframeKind.SESSION,
                EvidenceTimeframeKind.WINDOW,
            }:
                raise ResearchFeatureError(
                    "window point lacks an admitted session/window timeframe"
                )
            if frame.anchor is not None and frame.anchor != anchor:
                raise ResearchFeatureError(
                    "window anchor does not match admitted evidence"
                )
            if previous_start is not None and frame.start <= previous_start:
                raise ResearchFeatureError(
                    "window points are duplicated or out of order"
                )
            previous_start = frame.start


SeriesLike = EvidenceSeries | EvidenceWindow


def _validate_window(series: SeriesLike) -> None:
    if isinstance(series, EvidenceWindow):
        series.require_complete()


def _decimal(value: object, name: str) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ResearchFeatureError(f"{name} must be a finite Decimal")
    return value


def _divide(left: Decimal, right: Decimal) -> Decimal:
    """Divide in a fixed local context, independent of ambient precision."""

    left = _decimal(left, "left")
    right = _decimal(right, "right")
    if right == _ZERO:
        raise ZeroDivisionError("division by zero")
    with localcontext() as context:
        context.prec = max(
            80, len(left.as_tuple().digits) + len(right.as_tuple().digits) + 24
        )
        return left / right


def _nodes(
    values: Iterable[EvidenceNode], *, require_same_subject: bool = True
) -> tuple[EvidenceNode, ...]:
    result = tuple(values)
    if not result or not all(
        isinstance(item, (SourceFact, DerivedFeature)) for item in result
    ):
        raise ResearchFeatureError("at least one typed evidence node is required")
    subjects = {item.subject for item in result}
    if require_same_subject and len(subjects) != 1:
        raise ResearchFeatureError("feature inputs must share one exact subject")
    return result


def _check_entry_inputs(entry: CatalogEntry, inputs: tuple[EvidenceNode, ...]) -> None:
    if not isinstance(entry, CatalogEntry) or entry.kind is not EntryKind.DERIVED:
        raise TypeError("feature entry must be a DERIVED CatalogEntry")
    if len(entry.inputs) != len(inputs):
        raise ResearchFeatureError("feature input count does not match catalog entry")
    for spec, node in zip(entry.inputs, inputs, strict=True):
        if node.entry.key != spec.key or node.entry.version != spec.version:
            raise ResearchFeatureError(
                f"input role {spec.role!r} is bound to the wrong catalog entry"
            )
        if spec.entry_id is not None and node.entry.entry_id != spec.entry_id:
            raise ResearchFeatureError(
                f"input role {spec.role!r} has the wrong entry ID"
            )
        if spec.value_spec is not None and node.entry.value_spec != spec.value_spec:
            raise ResearchFeatureError(
                f"input role {spec.role!r} has the wrong value specification"
            )
        if spec.basis is not None and node.entry.basis != spec.basis:
            raise ResearchFeatureError(f"input role {spec.role!r} has the wrong basis")
        if spec.subject_id is not None and node.subject.subject_id != spec.subject_id:
            raise ResearchFeatureError(
                f"input role {spec.role!r} has the wrong subject"
            )


def _common_timeframe(
    inputs: tuple[EvidenceNode, ...], entry: CatalogEntry
) -> EvidenceTimeframe | None:
    frames = tuple(item.timeframe for item in inputs)
    if all(frame is not None and frame == frames[0] for frame in frames):
        return frames[0]
    present = tuple(frame for frame in frames if frame is not None)
    if not present:
        return None
    if len(present) != len(frames):
        return None
    return EvidenceTimeframe(
        EvidenceTimeframeKind.WINDOW,
        min(frame.start for frame in present),
        max(frame.end for frame in present),
        entry.window.anchor,
    )


def _unavailable_outcome(
    inputs: tuple[EvidenceNode, ...],
) -> EvidenceOutcome[object] | None:
    for node in inputs:
        if not node.outcome.available:
            return EvidenceOutcome(
                node.status,
                reasons=node.outcome.reasons,
                conflict_candidate_ids=node.outcome.conflict_candidate_ids,
                freshness_rule=node.outcome.freshness_rule,
            )
    return None


def _make_feature(
    entry: CatalogEntry,
    inputs: Iterable[EvidenceNode],
    value: object | None,
    *,
    status: AvailabilityStatus = AvailabilityStatus.AVAILABLE,
    reasons: tuple[AvailabilityReason, ...] = (),
    calculated_at: datetime | None = None,
    timeframe: EvidenceTimeframe | None = None,
    subject: EvidenceSubject | None = None,
    require_same_subject: bool = True,
) -> DerivedFeature:
    dependencies = _nodes(inputs, require_same_subject=require_same_subject)
    _check_entry_inputs(entry, dependencies)
    feature_subject = subject or dependencies[0].subject
    if not isinstance(feature_subject, EvidenceSubject):
        raise TypeError("feature subject must be EvidenceSubject")
    propagated = _unavailable_outcome(dependencies)
    if propagated is not None and status is AvailabilityStatus.AVAILABLE:
        outcome = propagated
    elif status is AvailabilityStatus.AVAILABLE:
        outcome = EvidenceOutcome(status, value)
    else:
        outcome = EvidenceOutcome(status, reasons=reasons)
    available_times = tuple(
        item.available_at for item in dependencies if item.available_at is not None
    )
    available_at = max(available_times) if available_times else None
    if outcome.available and calculated_at is None:
        calculated_at = available_at
    if calculated_at is not None:
        calculated_at = normalize_utc(calculated_at, "calculated_at")
    if outcome.available and calculated_at is None:
        raise ResearchFeatureError(
            "available feature needs an explicit or inferable calculation time"
        )
    return DerivedFeature(
        entry,
        feature_subject,
        tuple(
            EvidenceDependency(node.evidence_id, spec.role)
            for node, spec in zip(dependencies, entry.inputs, strict=True)
        ),
        outcome,
        available_at,
        calculated_at,
        timeframe or _common_timeframe(dependencies, entry),
    )


def _require_available(inputs: tuple[EvidenceNode, ...]) -> tuple[Decimal, ...] | None:
    if any(not item.outcome.available for item in inputs):
        return None
    values = tuple(_decimal(item.value, "feature input") for item in inputs)
    return values


def _unsupported(
    entry: CatalogEntry,
    inputs: Iterable[EvidenceNode],
    reason: AvailabilityReason,
    *,
    calculated_at: datetime | None = None,
    subject: EvidenceSubject | None = None,
    require_same_subject: bool = True,
) -> DerivedFeature:
    return _make_feature(
        entry,
        inputs,
        None,
        status=AvailabilityStatus.UNSUPPORTED,
        reasons=(reason,),
        calculated_at=calculated_at,
        subject=subject,
        require_same_subject=require_same_subject,
    )


def _missing_period(
    entry: CatalogEntry,
    inputs: tuple[EvidenceNode, ...],
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    return _make_feature(
        entry,
        inputs,
        None,
        status=AvailabilityStatus.MISSING,
        reasons=(AvailabilityReason.MISSING_EXPECTED_QUARTER,),
        calculated_at=calculated_at,
    )


def _quarter_label(node: EvidenceNode) -> FiscalQuarter | None:
    timeframe = node.timeframe
    anchor = None if timeframe is None else timeframe.anchor
    if timeframe is None or timeframe.kind is not EvidenceTimeframeKind.PERIOD:
        return None
    if anchor is None or not anchor.startswith("FY") or "Q" not in anchor:
        return None
    year_text, quarter_text = anchor[2:].split("Q", 1)
    if not year_text.isdigit() or not quarter_text.isdigit():
        return None
    try:
        period = FiscalQuarter(int(year_text), int(quarter_text))
    except (TypeError, ValueError):
        return None
    return period if period.anchor == anchor else None


def _invalid(
    entry: CatalogEntry,
    inputs: Iterable[EvidenceNode],
    reason: AvailabilityReason,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    return _make_feature(
        entry,
        inputs,
        None,
        status=AvailabilityStatus.INVALID,
        reasons=(reason,),
        calculated_at=calculated_at,
    )


def calculate_sum(
    entry: CatalogEntry,
    series: EvidenceSeries,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    """Sum an explicit ordered series; no periods are skipped."""

    values = series.values
    if values is None:
        return _make_feature(entry, series.points, None, calculated_at=calculated_at)
    return _make_feature(
        entry, series.points, decimal_sum(values), calculated_at=calculated_at
    )


def calculate_ttm(
    entry: CatalogEntry,
    series: EvidenceSeries,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    """Sum exactly four consecutive discrete fiscal quarters."""

    if len(series.points) != 4:
        raise ResearchFeatureError("TTM requires exactly four discrete quarters")
    series.require_consecutive()
    return calculate_sum(entry, series, calculated_at=calculated_at)


def calculate_quarterized_ytd(
    entry: CatalogEntry,
    current: EvidenceNode,
    previous: EvidenceNode | None = None,
    *,
    quarter: int,
    current_period: FiscalQuarter | None = None,
    previous_period: FiscalQuarter | None = None,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    """Quarterize same-fiscal-year YTD using an explicit prior component.

    Q1 is a direct selection and must have a one-input derived entry.  Q2/Q3
    use current YTD minus prior YTD; Q4 is represented by annual minus nine-
    month YTD.  The caller is responsible for labeling the two source facts;
    this function never guesses fiscal periods from timestamps.
    """

    if isinstance(quarter, bool) or quarter not in _QUARTER_KEYS:
        raise ValueError("quarter must be 1, 2, 3, or 4")
    inputs = (
        (current,)
        if quarter == 1
        else (current, previous)
        if previous is not None
        else ()
    )
    if not inputs:
        raise ResearchFeatureError(
            "non-Q1 quarterization requires an explicit prior component"
        )
    actual_current = _quarter_label(current)
    actual_previous = None if previous is None else _quarter_label(previous)
    if actual_current is None or (quarter == 1 and actual_current.quarter != 1):
        return _missing_period(entry, inputs, calculated_at=calculated_at)
    if current_period is not None and actual_current != current_period:
        return _invalid(
            entry,
            inputs,
            AvailabilityReason.INVALID_MALFORMED,
            calculated_at=calculated_at,
        )
    if quarter > 1:
        expected_previous = actual_current.previous()
        if actual_previous is None or actual_previous != expected_previous:
            return _missing_period(entry, inputs, calculated_at=calculated_at)
        if previous_period is not None and actual_previous != previous_period:
            return _invalid(
                entry,
                inputs,
                AvailabilityReason.INVALID_MALFORMED,
                calculated_at=calculated_at,
            )
        if actual_previous.fiscal_year != actual_current.fiscal_year:
            return _invalid(
                entry,
                inputs,
                AvailabilityReason.INVALID_MALFORMED,
                calculated_at=calculated_at,
            )
    values = _require_available(inputs)
    if values is None:
        return _make_feature(entry, inputs, None, calculated_at=calculated_at)
    value = values[0] if quarter == 1 else decimal_subtract(values[0], values[1])
    return _make_feature(entry, inputs, value, calculated_at=calculated_at)


def calculate_difference(
    entry: CatalogEntry,
    left: EvidenceNode,
    right: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    values = _require_available((left, right))
    if values is None:
        return _make_feature(entry, (left, right), None, calculated_at=calculated_at)
    return _make_feature(
        entry,
        (left, right),
        decimal_subtract(values[0], values[1]),
        calculated_at=calculated_at,
    )


def calculate_product(
    entry: CatalogEntry,
    left: EvidenceNode,
    right: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    values = _require_available((left, right))
    if values is None:
        return _make_feature(entry, (left, right), None, calculated_at=calculated_at)
    return _make_feature(
        entry,
        (left, right),
        decimal_multiply(values[0], values[1]),
        calculated_at=calculated_at,
    )


def calculate_ratio(
    entry: CatalogEntry,
    numerator: EvidenceNode,
    denominator: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
    require_positive_denominator: bool = True,
) -> DerivedFeature:
    """Calculate a context-independent ratio with explicit denominator policy."""

    inputs = (numerator, denominator)
    values = _require_available(inputs)
    if values is None:
        return _make_feature(entry, inputs, None, calculated_at=calculated_at)
    if require_positive_denominator and values[1] <= _ZERO:
        return _unsupported(
            entry,
            inputs,
            AvailabilityReason.UNSUPPORTED_DENOMINATOR,
            calculated_at=calculated_at,
        )
    value = ratio(values[0], values[1])
    if value is None:
        return _unsupported(
            entry,
            inputs,
            AvailabilityReason.UNSUPPORTED_DENOMINATOR,
            calculated_at=calculated_at,
        )
    return _make_feature(entry, inputs, value, calculated_at=calculated_at)


def _positive_product(
    entry: CatalogEntry,
    left: EvidenceNode,
    right: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    inputs = (left, right)
    values = _require_available(inputs)
    if values is None:
        return _make_feature(entry, inputs, None, calculated_at=calculated_at)
    if values[0] <= _ZERO or values[1] <= _ZERO:
        return _invalid(
            entry,
            inputs,
            AvailabilityReason.INVALID_MALFORMED,
            calculated_at=calculated_at,
        )
    return _make_feature(
        entry,
        inputs,
        decimal_multiply(values[0], values[1]),
        calculated_at=calculated_at,
    )


def calculate_pe_ttm(
    entry: CatalogEntry,
    close: EvidenceNode,
    ttm_eps: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    """PIT unadjusted close divided by positive TTM diluted EPS."""

    return calculate_ratio(entry, close, ttm_eps, calculated_at=calculated_at)


def calculate_pe_ntm(
    entry: CatalogEntry,
    close: EvidenceNode,
    fixed_interval_consensus_eps: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    """P/E over an already qualified fixed-interval consensus value."""

    return calculate_ratio(
        entry, close, fixed_interval_consensus_eps, calculated_at=calculated_at
    )


def calculate_earnings_yield_ttm(
    entry: CatalogEntry,
    ttm_eps: EvidenceNode,
    close: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    """Signed TTM EPS yield over a positive point-in-time close."""

    return calculate_ratio(entry, ttm_eps, close, calculated_at=calculated_at)


def calculate_market_cap_common(
    entry: CatalogEntry,
    close: EvidenceNode,
    eligible_common_shares: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    return _positive_product(
        entry, close, eligible_common_shares, calculated_at=calculated_at
    )


def calculate_price_sales_ttm(
    entry: CatalogEntry,
    market_cap: EvidenceNode,
    ttm_revenue: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    return calculate_ratio(entry, market_cap, ttm_revenue, calculated_at=calculated_at)


def calculate_price_book(
    entry: CatalogEntry,
    market_cap: EvidenceNode,
    common_book_equity: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    return calculate_ratio(
        entry, market_cap, common_book_equity, calculated_at=calculated_at
    )


def calculate_growth(
    entry: CatalogEntry,
    current: EvidenceNode,
    prior: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    """Calculate ``(current - prior) / prior`` over the exact two inputs."""

    inputs = (current, prior)
    values = _require_available(inputs)
    if values is None:
        return _make_feature(entry, inputs, None, calculated_at=calculated_at)
    if values[1] <= _ZERO:
        return _unsupported(
            entry,
            inputs,
            AvailabilityReason.UNSUPPORTED_DENOMINATOR,
            calculated_at=calculated_at,
        )
    return _make_feature(
        entry,
        inputs,
        ratio(decimal_subtract(values[0], values[1]), values[1]),
        calculated_at=calculated_at,
    )


def calculate_fcf(
    entry: CatalogEntry,
    ocf: EvidenceNode,
    capex_outflow: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    """OCF minus a separately qualified positive capex outflow."""

    return calculate_difference(entry, ocf, capex_outflow, calculated_at=calculated_at)


def calculate_capex_outflow(
    entry: CatalogEntry,
    raw_capex: EvidenceNode,
    *,
    source_sign: str,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    """Normalize an explicitly declared source sign to positive outflow."""

    if source_sign not in {"negative", "positive"}:
        raise ValueError("source_sign must be 'negative' or 'positive'")
    if not raw_capex.outcome.available:
        return _make_feature(entry, (raw_capex,), None, calculated_at=calculated_at)
    value = _decimal(raw_capex.value, "raw_capex")
    if source_sign == "negative":
        value = value.copy_negate()
    if value < _ZERO:
        return _invalid(
            entry,
            (raw_capex,),
            AvailabilityReason.INVALID_MALFORMED,
            calculated_at=calculated_at,
        )
    return _make_feature(entry, (raw_capex,), value, calculated_at=calculated_at)


def calculate_fcf_margin_ttm(
    entry: CatalogEntry,
    ttm_fcf: EvidenceNode,
    ttm_revenue: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    return calculate_ratio(entry, ttm_fcf, ttm_revenue, calculated_at=calculated_at)


def calculate_fcf_growth_ttm_yoy(
    entry: CatalogEntry,
    current_ttm_fcf: EvidenceNode,
    prior_ttm_fcf: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    return calculate_growth(
        entry, current_ttm_fcf, prior_ttm_fcf, calculated_at=calculated_at
    )


def calculate_fcf_yield_ttm(
    entry: CatalogEntry,
    ttm_fcf: EvidenceNode,
    market_cap: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    return calculate_ratio(entry, ttm_fcf, market_cap, calculated_at=calculated_at)


def calculate_gross_margin_ttm(
    entry: CatalogEntry,
    ttm_revenue: EvidenceNode,
    ttm_cogs: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    inputs = (ttm_revenue, ttm_cogs)
    values = _require_available(inputs)
    if values is None:
        return _make_feature(entry, inputs, None, calculated_at=calculated_at)
    return _make_feature(
        entry,
        inputs,
        ratio(decimal_subtract(values[0], values[1]), values[0]),
        calculated_at=calculated_at,
    )


def calculate_operating_margin_ttm(
    entry: CatalogEntry,
    operating_income: EvidenceNode,
    revenue: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    return calculate_ratio(
        entry, operating_income, revenue, calculated_at=calculated_at
    )


def calculate_net_margin_ttm(
    entry: CatalogEntry,
    attributable_common_income: EvidenceNode,
    revenue: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    return calculate_ratio(
        entry, attributable_common_income, revenue, calculated_at=calculated_at
    )


def calculate_roe_ttm(
    entry: CatalogEntry,
    ttm_attributable_common_income: EvidenceNode,
    equity_at_ttm_end: EvidenceNode,
    equity_four_quarters_prior: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    inputs = (
        ttm_attributable_common_income,
        equity_at_ttm_end,
        equity_four_quarters_prior,
    )
    values = _require_available(inputs)
    if values is None:
        return _make_feature(entry, inputs, None, calculated_at=calculated_at)
    if values[1] <= _ZERO or values[2] <= _ZERO:
        return _unsupported(
            entry,
            inputs,
            AvailabilityReason.UNSUPPORTED_DENOMINATOR,
            calculated_at=calculated_at,
        )
    denominator = _divide(decimal_sum((values[1], values[2])), Decimal("2"))
    return _make_feature(
        entry,
        inputs,
        ratio(values[0], denominator),
        calculated_at=calculated_at,
    )


def calculate_operating_margin_persistence(
    entry: CatalogEntry,
    series: EvidenceSeries,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    """Return the ordered quarterly margins; apply no persistence threshold."""

    values = series.values
    if values is None:
        return _make_feature(entry, series.points, None, calculated_at=calculated_at)
    return _make_feature(entry, series.points, values, calculated_at=calculated_at)


def calculate_net_debt(
    entry: CatalogEntry,
    total_debt: EvidenceNode,
    cash: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    return calculate_difference(entry, total_debt, cash, calculated_at=calculated_at)


def calculate_debt_equity(
    entry: CatalogEntry,
    total_debt: EvidenceNode,
    common_equity: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    return calculate_ratio(
        entry, total_debt, common_equity, calculated_at=calculated_at
    )


def calculate_net_debt_ebitda(
    entry: CatalogEntry,
    net_debt: EvidenceNode,
    ttm_operating_income: EvidenceNode,
    ttm_operating_da: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    inputs = (net_debt, ttm_operating_income, ttm_operating_da)
    values = _require_available(inputs)
    if values is None:
        return _make_feature(entry, inputs, None, calculated_at=calculated_at)
    ebitda = decimal_sum((values[1], values[2]))
    if ebitda <= _ZERO:
        return _unsupported(
            entry,
            inputs,
            AvailabilityReason.UNSUPPORTED_DENOMINATOR,
            calculated_at=calculated_at,
        )
    return _make_feature(
        entry, inputs, ratio(values[0], ebitda), calculated_at=calculated_at
    )


def calculate_interest_coverage(
    entry: CatalogEntry,
    ttm_operating_income: EvidenceNode,
    gross_operating_interest_expense: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    return calculate_ratio(
        entry,
        ttm_operating_income,
        gross_operating_interest_expense,
        calculated_at=calculated_at,
    )


def calculate_pre_tax_operating_roic_ttm(
    entry: CatalogEntry,
    ttm_operating_income: EvidenceNode,
    debt_at_ttm_end: EvidenceNode,
    equity_at_ttm_end: EvidenceNode,
    cash_at_ttm_end: EvidenceNode,
    debt_four_quarters_prior: EvidenceNode,
    equity_four_quarters_prior: EvidenceNode,
    cash_four_quarters_prior: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    """Named pre-tax operating return, not an after-tax ROIC assertion."""

    inputs = (
        ttm_operating_income,
        debt_at_ttm_end,
        equity_at_ttm_end,
        cash_at_ttm_end,
        debt_four_quarters_prior,
        equity_four_quarters_prior,
        cash_four_quarters_prior,
    )
    values = _require_available(inputs)
    if values is None:
        return _make_feature(entry, inputs, None, calculated_at=calculated_at)
    invested_end = decimal_subtract(decimal_sum((values[1], values[2])), values[3])
    invested_prior = decimal_subtract(decimal_sum((values[4], values[5])), values[6])
    if invested_end <= _ZERO or invested_prior <= _ZERO:
        return _unsupported(
            entry,
            inputs,
            AvailabilityReason.UNSUPPORTED_DENOMINATOR,
            calculated_at=calculated_at,
        )
    denominator = _divide(decimal_sum((invested_end, invested_prior)), Decimal("2"))
    return _make_feature(
        entry,
        inputs,
        ratio(values[0], denominator),
        calculated_at=calculated_at,
    )


def calculate_sma(
    entry: CatalogEntry,
    series: SeriesLike,
    *,
    window_length: int,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    """Arithmetic mean over an explicitly complete close window."""

    if isinstance(window_length, bool) or window_length <= 0:
        raise ValueError("window_length must be positive")
    _validate_window(series)
    if len(series.points) != window_length:
        return _missing_period(entry, series.points, calculated_at=calculated_at)
    return calculate_mean(entry, series, calculated_at=calculated_at)


def calculate_distance_to_sma(
    entry: CatalogEntry,
    latest_close: EvidenceNode,
    sma: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    return calculate_growth(entry, latest_close, sma, calculated_at=calculated_at)


def calculate_active_return_3m(
    entry: CatalogEntry,
    symbol_return: EvidenceNode,
    benchmark_return: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    """Descriptive symbol return minus benchmark return on paired anchors."""

    inputs = (symbol_return, benchmark_return)
    values = _require_available(inputs)
    if values is None:
        return _make_feature(
            entry,
            inputs,
            None,
            calculated_at=calculated_at,
            subject=symbol_return.subject,
            require_same_subject=False,
        )
    return _make_feature(
        entry,
        inputs,
        decimal_subtract(values[0], values[1]),
        calculated_at=calculated_at,
        subject=symbol_return.subject,
        require_same_subject=False,
    )


def calculate_simple_return(
    entry: CatalogEntry,
    old: EvidenceNode,
    new: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    inputs = (old, new)
    values = _require_available(inputs)
    if values is None:
        return _make_feature(entry, inputs, None, calculated_at=calculated_at)
    value = simple_return(values[0], values[1])
    if value is None:
        return _unsupported(
            entry,
            inputs,
            AvailabilityReason.UNSUPPORTED_DENOMINATOR,
            calculated_at=calculated_at,
        )
    return _make_feature(entry, inputs, value, calculated_at=calculated_at)


def calculate_momentum_12m_minus_1m(
    entry: CatalogEntry,
    old_12m: EvidenceNode,
    new_1m: EvidenceNode,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    """Use only the named -12m and -1m total-return anchors."""

    return calculate_simple_return(entry, old_12m, new_1m, calculated_at=calculated_at)


def calculate_mean(
    entry: CatalogEntry,
    series: SeriesLike,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    _validate_window(series)
    values = series.values
    if values is None:
        return _make_feature(entry, series.points, None, calculated_at=calculated_at)
    return _make_feature(
        entry,
        series.points,
        ratio(decimal_sum(values), Decimal(len(values))),
        calculated_at=calculated_at,
    )


def calculate_sample_stddev(
    entry: CatalogEntry,
    series: SeriesLike,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    _validate_window(series)
    values = series.values
    if values is None:
        return _make_feature(entry, series.points, None, calculated_at=calculated_at)
    if len(values) < 2:
        return _unsupported(
            entry,
            series.points,
            AvailabilityReason.UNSUPPORTED_NONAPPLICABLE,
            calculated_at=calculated_at,
        )
    mean = _divide(decimal_sum(values), Decimal(len(values)))
    squared = decimal_sum(
        tuple(
            decimal_multiply(
                decimal_subtract(value, mean), decimal_subtract(value, mean)
            )
            for value in values
        )
    )
    variance = _divide(squared, Decimal(len(values) - 1))
    with localcontext() as context:
        context.prec = 50
        deviation = variance.sqrt()
    return _make_feature(entry, series.points, deviation, calculated_at=calculated_at)


def calculate_downside_deviation(
    entry: CatalogEntry,
    series: SeriesLike,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    _validate_window(series)
    values = series.values
    if values is None:
        return _make_feature(entry, series.points, None, calculated_at=calculated_at)
    squares = tuple(
        decimal_multiply(value, value) if value < _ZERO else _ZERO for value in values
    )
    mean_square = ratio(decimal_sum(squares), Decimal(len(squares)))
    assert mean_square is not None
    with localcontext() as context:
        context.prec = 50
        result = mean_square.sqrt()
    return _make_feature(entry, series.points, result, calculated_at=calculated_at)


def calculate_maximum_drawdown(
    entry: CatalogEntry,
    series: SeriesLike,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    _validate_window(series)
    values = series.values
    if values is None:
        return _make_feature(entry, series.points, None, calculated_at=calculated_at)
    if any(value <= _ZERO for value in values):
        return _invalid(
            entry,
            series.points,
            AvailabilityReason.INVALID_MALFORMED,
            calculated_at=calculated_at,
        )
    peak = values[0]
    drawdowns: list[Decimal] = []
    for value in values:
        if value > peak:
            peak = value
        drawdowns.append(_ONE - _divide(value, peak))
    maximum = max(drawdowns)
    return _make_feature(entry, series.points, maximum, calculated_at=calculated_at)


def calculate_correlation(
    entry: CatalogEntry,
    left: SeriesLike,
    right: SeriesLike,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    _validate_window(left)
    _validate_window(right)
    left_anchors = left.periods if isinstance(left, EvidenceSeries) else left.anchors
    right_anchors = (
        right.periods if isinstance(right, EvidenceSeries) else right.anchors
    )
    if left_anchors != right_anchors or left.calendar != right.calendar:
        raise ResearchFeatureError(
            "correlation requires exact paired periods and calendar"
        )
    inputs = (*left.points, *right.points)
    left_values = left.values
    right_values = right.values
    if left_values is None or right_values is None:
        return _make_feature(
            entry,
            inputs,
            None,
            calculated_at=calculated_at,
            subject=left.subject,
            require_same_subject=False,
        )
    if len(left_values) < 2:
        return _unsupported(
            entry,
            inputs,
            AvailabilityReason.UNSUPPORTED_NONAPPLICABLE,
            calculated_at=calculated_at,
            subject=left.subject,
            require_same_subject=False,
        )
    mean_left = _divide(decimal_sum(left_values), Decimal(len(left_values)))
    mean_right = _divide(decimal_sum(right_values), Decimal(len(right_values)))
    covariance = decimal_sum(
        tuple(
            decimal_multiply(
                decimal_subtract(a, mean_left), decimal_subtract(b, mean_right)
            )
            for a, b in zip(left_values, right_values, strict=True)
        )
    )
    var_left = decimal_sum(
        tuple(
            decimal_multiply(
                decimal_subtract(a, mean_left), decimal_subtract(a, mean_left)
            )
            for a in left_values
        )
    )
    var_right = decimal_sum(
        tuple(
            decimal_multiply(
                decimal_subtract(b, mean_right), decimal_subtract(b, mean_right)
            )
            for b in right_values
        )
    )
    if var_left <= _ZERO or var_right <= _ZERO:
        return _unsupported(
            entry,
            inputs,
            AvailabilityReason.UNSUPPORTED_NONAPPLICABLE,
            calculated_at=calculated_at,
        )
    with localcontext() as context:
        context.prec = 50
        value = _divide(covariance, (var_left * var_right).sqrt())
    return _make_feature(
        entry,
        inputs,
        value,
        calculated_at=calculated_at,
        subject=left.subject,
        require_same_subject=False,
    )


def calculate_tracking_error(
    entry: CatalogEntry,
    series: SeriesLike,
    benchmark: SeriesLike,
    *,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    """Sample deviation of paired excess returns on exact ordered sessions."""

    _validate_window(series)
    _validate_window(benchmark)
    series_anchors = (
        series.periods if isinstance(series, EvidenceSeries) else series.anchors
    )
    benchmark_anchors = (
        benchmark.periods
        if isinstance(benchmark, EvidenceSeries)
        else benchmark.anchors
    )
    if series_anchors != benchmark_anchors or series.calendar != benchmark.calendar:
        raise ResearchFeatureError(
            "tracking error requires exact paired periods and calendar"
        )
    values = series.values
    benchmark_values = benchmark.values
    inputs = (*series.points, *benchmark.points)
    if values is None or benchmark_values is None:
        return _make_feature(
            entry,
            inputs,
            None,
            calculated_at=calculated_at,
            subject=series.subject,
            require_same_subject=False,
        )
    excess = tuple(
        decimal_subtract(left, right)
        for left, right in zip(values, benchmark_values, strict=True)
    )
    if len(excess) < 2:
        return _make_feature(
            entry,
            inputs,
            None,
            status=AvailabilityStatus.UNSUPPORTED,
            reasons=(AvailabilityReason.UNSUPPORTED_NONAPPLICABLE,),
            calculated_at=calculated_at,
            subject=series.subject,
            require_same_subject=False,
        )
    mean = _divide(decimal_sum(excess), Decimal(len(excess)))
    squared = decimal_sum(
        tuple(
            decimal_multiply(decimal_subtract(item, mean), decimal_subtract(item, mean))
            for item in excess
        )
    )
    with localcontext() as context:
        context.prec = 50
        value = _divide(squared, Decimal(len(excess) - 1)).sqrt()
    return _make_feature(
        entry,
        inputs,
        value,
        calculated_at=calculated_at,
        subject=series.subject,
        require_same_subject=False,
    )


def calculate_portfolio_exposure(
    entry: CatalogEntry,
    quantity: EvidenceNode,
    mark: EvidenceNode,
    *,
    portfolio_observation: PortfolioObservation | None = None,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    """Calculate quantity × mark; snapshot admission verifies observation binding."""

    _validate_portfolio_observation((quantity, mark), portfolio_observation)
    return calculate_product(entry, quantity, mark, calculated_at=calculated_at)


def calculate_portfolio_weight(
    entry: CatalogEntry,
    exposure: EvidenceNode,
    equity: EvidenceNode,
    *,
    portfolio_observation: PortfolioObservation | None = None,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    _validate_portfolio_observation((exposure, equity), portfolio_observation)
    return calculate_ratio(entry, exposure, equity, calculated_at=calculated_at)


def calculate_symbol_weight(
    entry: CatalogEntry,
    exposure: EvidenceNode,
    broker_equity: EvidenceNode,
    *,
    portfolio_observation: PortfolioObservation | None = None,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    return calculate_portfolio_weight(
        entry,
        exposure,
        broker_equity,
        portfolio_observation=portfolio_observation,
        calculated_at=calculated_at,
    )


def calculate_group_weight(
    entry: CatalogEntry,
    group_exposure: EvidenceNode,
    broker_equity: EvidenceNode,
    *,
    portfolio_observation: PortfolioObservation | None = None,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    return calculate_portfolio_weight(
        entry,
        group_exposure,
        broker_equity,
        portfolio_observation=portfolio_observation,
        calculated_at=calculated_at,
    )


def calculate_unrealized_pnl(
    entry: CatalogEntry,
    quantity: EvidenceNode,
    mark: EvidenceNode,
    average_cost: EvidenceNode,
    *,
    portfolio_observation: PortfolioObservation | None = None,
    calculated_at: datetime | None = None,
) -> DerivedFeature:
    inputs = (quantity, mark, average_cost)
    _validate_portfolio_observation(inputs, portfolio_observation)
    values = _require_available(inputs)
    if values is None:
        return _make_feature(entry, inputs, None, calculated_at=calculated_at)
    return _make_feature(
        entry,
        inputs,
        decimal_multiply(values[0], decimal_subtract(values[1], values[2])),
        calculated_at=calculated_at,
    )


def _validate_portfolio_observation(
    inputs: tuple[EvidenceNode, ...],
    observation: PortfolioObservation | None,
) -> None:
    """Check an optional observation against every portfolio-bound input."""

    if observation is None:
        return
    if not isinstance(observation, PortfolioObservation):
        raise TypeError("portfolio_observation must be PortfolioObservation")
    if (
        observation.account_fingerprint is None
        or not observation.coverage.account_bound
        or observation.observed_account_fingerprint != observation.account_fingerprint
    ):
        raise ResearchFeatureError("portfolio observation is not account-bound")
    for node in inputs:
        subject = node.subject
        if (
            subject.portfolio_account_id != observation.account_fingerprint
            or subject.portfolio_snapshot_id != observation.snapshot_id
        ):
            raise ResearchFeatureError(
                "portfolio evidence is not bound to the supplied observation"
            )


def build_evidence_graph(
    catalog: ResearchCatalog, nodes: Iterable[EvidenceNode]
) -> EvidenceGraph:
    """Construct the canonical graph; all exact entry checks occur there."""

    return EvidenceGraph(catalog, tuple(nodes))


def admit_snapshot(
    *,
    graph: EvidenceGraph,
    decision_cutoff: datetime,
    mode: SnapshotMode,
    universe: tuple[str, ...],
    membership: MembershipBinding,
    slots: tuple[SnapshotSlotRequest, ...],
    portfolio_observation: PortfolioObservation | None = None,
    version_witnesses: tuple[VersionAsOfWitness, ...] = (),
    calculation_audit_at: datetime | None = None,
) -> ResearchSnapshot:
    """Emit a snapshot only through the existing PM2C admission boundary."""

    return ResearchSnapshot.admit(
        graph=graph,
        decision_cutoff=decision_cutoff,
        mode=mode,
        universe=universe,
        membership=membership,
        slots=slots,
        portfolio_observation=portfolio_observation,
        version_witnesses=version_witnesses,
        calculation_audit_at=calculation_audit_at,
    )


__all__ = [
    "EvidenceNode",
    "EvidenceSeries",
    "EvidenceWindow",
    "FactSeries",
    "FiscalQuarter",
    "ResearchFeatureError",
    "admit_snapshot",
    "build_evidence_graph",
    "calculate_active_return_3m",
    "calculate_capex_outflow",
    "calculate_correlation",
    "calculate_debt_equity",
    "calculate_difference",
    "calculate_downside_deviation",
    "calculate_distance_to_sma",
    "calculate_earnings_yield_ttm",
    "calculate_fcf",
    "calculate_fcf_growth_ttm_yoy",
    "calculate_fcf_margin_ttm",
    "calculate_fcf_yield_ttm",
    "calculate_growth",
    "calculate_group_weight",
    "calculate_gross_margin_ttm",
    "calculate_interest_coverage",
    "calculate_market_cap_common",
    "calculate_maximum_drawdown",
    "calculate_mean",
    "calculate_momentum_12m_minus_1m",
    "calculate_net_debt",
    "calculate_net_debt_ebitda",
    "calculate_net_margin_ttm",
    "calculate_operating_margin_persistence",
    "calculate_operating_margin_ttm",
    "calculate_pe_ntm",
    "calculate_pe_ttm",
    "calculate_portfolio_exposure",
    "calculate_portfolio_weight",
    "calculate_pre_tax_operating_roic_ttm",
    "calculate_price_book",
    "calculate_price_sales_ttm",
    "calculate_product",
    "calculate_quarterized_ytd",
    "calculate_ratio",
    "calculate_roe_ttm",
    "calculate_sample_stddev",
    "calculate_sma",
    "calculate_simple_return",
    "calculate_sum",
    "calculate_symbol_weight",
    "calculate_tracking_error",
    "calculate_ttm",
    "calculate_unrealized_pnl",
]
