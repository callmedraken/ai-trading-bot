"""Bot 2 live Alpaca SIP 1-minute feed coordinator, gap guard & quote sanity check.

Source-only & side-effect-free on import. All network/REST backfill adapters are
injected via ``BackfillProviderProtocol`` in tests. Completely isolated from
Bot 1 (``src/trading_bot/portfolio_manager/``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext
from enum import StrEnum
from typing import Final, Protocol
from zoneinfo import ZoneInfo

from trading_bot.domain._validation import normalize_utc
from trading_bot.experiments.arch150_intraday_data import (
    HistoricalIntradaySessionAuthority,
    published_session_authority,
)
from trading_bot.experiments.arch153_intraday_universe import (
    ARCH153_SYMBOL_TO_INSTRUMENT,
    SparseMinuteBar,
)

_ZERO: Final[Decimal] = Decimal("0")
_TWO: Final[Decimal] = Decimal("2")
_BPS_DIV: Final[Decimal] = Decimal("10000")
_NEW_YORK: Final[ZoneInfo] = ZoneInfo("America/New_York")


class IntradayFeedError(RuntimeError):
    """Fail-closed error in Bot 2 live market-data feed or quote validation."""


class FeedHealthState(StrEnum):
    """Explicit fail-closed health states for Bot 2 live bar ingestion."""

    WARMING_UP = "WARMING_UP"
    HEALTHY = "HEALTHY"
    GAP_BACKFILLING = "GAP_BACKFILLING"
    DEGRADED_STALE = "DEGRADED_STALE"
    HALTED_FAIL_CLOSED = "HALTED_FAIL_CLOSED"


@dataclass(frozen=True, slots=True)
class LiveFeedConfig:
    """Frozen configuration for Bot 2 live 1-minute SIP ingestion & guards."""

    symbols: tuple[str, ...]
    stale_bar_threshold_seconds: int = 90
    max_quote_age_seconds: int = 30
    max_quote_deviation_bps: Decimal = Decimal("35")
    max_unhealed_gap_minutes: int = 2

    def __post_init__(self) -> None:
        if not self.symbols:
            raise IntradayFeedError("EMPTY_FEED_SYMBOLS")
        if len(self.symbols) != len(set(self.symbols)):
            raise IntradayFeedError("DUPLICATE_FEED_SYMBOLS")
        for sym in self.symbols:
            if sym not in ARCH153_SYMBOL_TO_INSTRUMENT:
                raise IntradayFeedError(f"UNKNOWN_UNIVERSE_SYMBOL:{sym}")
        if (
            type(self.stale_bar_threshold_seconds) is not int
            or self.stale_bar_threshold_seconds < 10
        ):
            raise IntradayFeedError("INVALID_STALE_BAR_THRESHOLD")
        if (
            type(self.max_quote_age_seconds) is not int
            or self.max_quote_age_seconds < 1
        ):
            raise IntradayFeedError("INVALID_MAX_QUOTE_AGE")
        if (
            not isinstance(self.max_quote_deviation_bps, Decimal)
            or not self.max_quote_deviation_bps.is_finite()
            or self.max_quote_deviation_bps <= _ZERO
        ):
            raise IntradayFeedError("INVALID_MAX_QUOTE_DEVIATION_BPS")
        if (
            type(self.max_unhealed_gap_minutes) is not int
            or self.max_unhealed_gap_minutes < 0
        ):
            raise IntradayFeedError("INVALID_MAX_UNHEALED_GAP_MINUTES")


@dataclass(frozen=True, slots=True)
class RobinhoodQuoteSnapshot:
    """Point-in-time Robinhood NBBO/quote snapshot for cross-provider sanity."""

    symbol: str
    bid_price: Decimal
    ask_price: Decimal
    observed_at_utc: datetime

    def __post_init__(self) -> None:
        if self.symbol not in ARCH153_SYMBOL_TO_INSTRUMENT:
            raise IntradayFeedError(f"UNKNOWN_QUOTE_SYMBOL:{self.symbol}")
        ts = normalize_utc(self.observed_at_utc, "observed_at_utc")
        object.__setattr__(self, "observed_at_utc", ts)

    @property
    def midpoint(self) -> Decimal:
        with localcontext() as ctx:
            ctx.prec = 28
            return (self.bid_price + self.ask_price) / _TWO


@dataclass(frozen=True, slots=True)
class QuoteSanityResult:
    """Outcome of cross-checking an Alpaca signal close against Robinhood NBBO."""

    passed: bool
    reason: str
    deviation_bps: Decimal | None
    quote_age_seconds: int | None


def validate_robinhood_quote_sanity(
    *,
    symbol: str,
    signal_close: Decimal,
    quote: RobinhoodQuoteSnapshot | None,
    now_utc: datetime,
    max_quote_age_seconds: int = 30,
    max_quote_deviation_bps: Decimal = Decimal("35"),
) -> QuoteSanityResult:
    """Fail-closed cross-provider sanity guard (Alpaca bar vs. Robinhood quote)."""
    if quote is None:
        return QuoteSanityResult(
            passed=False,
            reason="QUOTE_MISSING",
            deviation_bps=None,
            quote_age_seconds=None,
        )
    if quote.symbol != symbol:
        return QuoteSanityResult(
            passed=False,
            reason="QUOTE_SYMBOL_MISMATCH",
            deviation_bps=None,
            quote_age_seconds=None,
        )
    if (
        not quote.bid_price.is_finite()
        or not quote.ask_price.is_finite()
        or quote.bid_price <= _ZERO
        or quote.ask_price <= _ZERO
        or quote.ask_price < quote.bid_price
    ):
        return QuoteSanityResult(
            passed=False,
            reason="INVALID_QUOTE",
            deviation_bps=None,
            quote_age_seconds=None,
        )
    now_norm = normalize_utc(now_utc, "now_utc")
    age_sec = int((now_norm - quote.observed_at_utc).total_seconds())
    if age_sec < -5 or age_sec > max_quote_age_seconds:
        return QuoteSanityResult(
            passed=False,
            reason="QUOTE_STALE",
            deviation_bps=None,
            quote_age_seconds=age_sec,
        )
    with localcontext() as ctx:
        ctx.prec = 28
        mid = quote.midpoint
        deviation_bps = (abs(signal_close - mid) / mid) * _BPS_DIV
    if deviation_bps > max_quote_deviation_bps:
        return QuoteSanityResult(
            passed=False,
            reason="QUOTE_DIVERGENCE_EXCEEDED",
            deviation_bps=deviation_bps,
            quote_age_seconds=age_sec,
        )
    return QuoteSanityResult(
        passed=True,
        reason="OK",
        deviation_bps=deviation_bps,
        quote_age_seconds=age_sec,
    )


class BackfillProviderProtocol(Protocol):
    """Injectable REST backfill boundary for healing missing live 1-min bars."""

    def fetch_missing_bars(
        self,
        symbols: Sequence[str],
        start_utc: datetime,
        end_utc_inclusive: datetime,
    ) -> Mapping[datetime, Mapping[str, SparseMinuteBar]]: ...


@dataclass(frozen=True, slots=True)
class MinuteBatchDelivery:
    """Ordered 1-minute bar frames delivered to the live causal signal engine."""

    frames: tuple[tuple[datetime, dict[str, SparseMinuteBar]], ...]
    backfilled_minutes: int
    unhealed_gap_minutes: int
    health_state: FeedHealthState


class LiveMinuteFeedCoordinator:
    """Tracks session schedule, monotonic bar ingestion, gap backfill & staleness."""

    def __init__(
        self,
        config: LiveFeedConfig,
        *,
        backfill_provider: BackfillProviderProtocol | None = None,
        authority: HistoricalIntradaySessionAuthority | None = None,
    ) -> None:
        self._config = config
        self._allowed = frozenset(config.symbols)
        self._backfill = backfill_provider
        self._authority = authority or published_session_authority()

        self._health: FeedHealthState = FeedHealthState.WARMING_UP
        self._active_session_date: date | None = None
        self._opens_at_utc: datetime | None = None
        self._closes_at_utc: datetime | None = None
        self._last_delivered_ts_utc: datetime | None = None
        self._last_received_wall_utc: datetime | None = None
        self._warmup_completed: bool = False

    @property
    def config(self) -> LiveFeedConfig:
        return self._config

    @property
    def health_state(self) -> FeedHealthState:
        return self._health

    @property
    def active_session_date(self) -> date | None:
        return self._active_session_date

    @property
    def opens_at_utc(self) -> datetime | None:
        return self._opens_at_utc

    @property
    def closes_at_utc(self) -> datetime | None:
        return self._closes_at_utc

    def start_session(
        self,
        session_date: date,
        *,
        opens_at_utc: datetime | None = None,
        closes_at_utc: datetime | None = None,
    ) -> tuple[datetime, datetime]:
        """Bind regular-session open/close timestamps (published XNYS or explicit)."""
        if opens_at_utc is not None and closes_at_utc is not None:
            o_utc = normalize_utc(opens_at_utc, "opens_at_utc")
            c_utc = normalize_utc(closes_at_utc, "closes_at_utc")
            if c_utc <= o_utc:
                raise IntradayFeedError("INVALID_SESSION_WINDOW")
        else:
            schedule = self._authority.schedule_for(session_date)
            if schedule is None:
                raise IntradayFeedError(
                    f"NOT_A_REGULAR_XNYS_SESSION:{session_date.isoformat()}"
                )
            o_utc = schedule.opens_at
            c_utc = schedule.closes_at
        self._active_session_date = session_date
        self._opens_at_utc = o_utc
        self._closes_at_utc = c_utc
        self._last_delivered_ts_utc = None
        self._health = (
            FeedHealthState.HEALTHY
            if self._warmup_completed
            else FeedHealthState.WARMING_UP
        )
        return o_utc, c_utc

    def mark_warmup_complete(self) -> None:
        """Transition feed from WARMING_UP to HEALTHY once prior bars are loaded."""
        self._warmup_completed = True
        if self._health is FeedHealthState.WARMING_UP:
            self._health = FeedHealthState.HEALTHY

    def halt_fail_closed(self) -> None:
        """Manually latch feed into HALTED_FAIL_CLOSED."""
        self._health = FeedHealthState.HALTED_FAIL_CLOSED

    def check_staleness(self, now_utc: datetime) -> FeedHealthState:
        """Transition to DEGRADED_STALE if bar arrival exceeds threshold."""
        if self._health is FeedHealthState.HALTED_FAIL_CLOSED:
            return self._health
        if not self._warmup_completed:
            return FeedHealthState.WARMING_UP
        now_norm = normalize_utc(now_utc, "now_utc")
        if self._last_received_wall_utc is None:
            if (
                self._opens_at_utc is not None
                and (now_norm - self._opens_at_utc).total_seconds()
                > self._config.stale_bar_threshold_seconds
            ):
                self._health = FeedHealthState.DEGRADED_STALE
            return self._health
        lag = (now_norm - self._last_received_wall_utc).total_seconds()
        if lag > self._config.stale_bar_threshold_seconds:
            self._health = FeedHealthState.DEGRADED_STALE
        return self._health

    def ingest_minute_bars(
        self,
        timestamp_utc: datetime,
        bars_by_symbol: Mapping[str, SparseMinuteBar],
        *,
        received_at_utc: datetime | None = None,
    ) -> MinuteBatchDelivery:
        """Validate monotonic 1-min bar frame, heal gaps via backfill if needed."""
        if self._health is FeedHealthState.HALTED_FAIL_CLOSED:
            return MinuteBatchDelivery((), 0, 0, self._health)
        if (
            self._active_session_date is None
            or self._opens_at_utc is None
            or self._closes_at_utc is None
        ):
            raise IntradayFeedError("SESSION_NOT_STARTED")

        ts = normalize_utc(timestamp_utc, "timestamp_utc")
        if ts.second != 0 or ts.microsecond != 0:
            raise IntradayFeedError("NON_MINUTE_ALIGNED_TIMESTAMP")
        if not (self._opens_at_utc <= ts <= self._closes_at_utc - timedelta(minutes=1)):
            raise IntradayFeedError(f"BAR_OUTSIDE_REGULAR_SESSION:{ts.isoformat()}")
        if (
            self._last_delivered_ts_utc is not None
            and ts <= self._last_delivered_ts_utc
        ):
            raise IntradayFeedError(f"NON_MONOTONIC_LIVE_BAR:{ts.isoformat()}")

        cleaned: dict[str, SparseMinuteBar] = {}
        for sym, bar in bars_by_symbol.items():
            if sym not in self._allowed:
                continue
            if bar.symbol != sym or bar.timestamp_utc != ts:
                raise IntradayFeedError(f"MALFORMED_LIVE_BAR:{sym}")
            cleaned[sym] = bar

        frames: list[tuple[datetime, dict[str, SparseMinuteBar]]] = []
        backfilled_minutes = 0
        unhealed_gaps = 0

        if self._last_delivered_ts_utc is not None:
            expected_next = self._last_delivered_ts_utc + timedelta(minutes=1)
            if ts > expected_next:
                gap_end = ts - timedelta(minutes=1)
                expected_missing = int((ts - expected_next) // timedelta(minutes=1))
                self._health = FeedHealthState.GAP_BACKFILLING
                recovered: Mapping[datetime, Mapping[str, SparseMinuteBar]] = {}
                if self._backfill is not None:
                    recovered = self._backfill.fetch_missing_bars(
                        self._config.symbols, expected_next, gap_end
                    )
                cur = expected_next
                while cur <= gap_end:
                    rec_frame = recovered.get(cur)
                    if rec_frame:
                        rec_clean = {
                            s: b
                            for s, b in rec_frame.items()
                            if s in self._allowed
                            and b.symbol == s
                            and b.timestamp_utc == cur
                        }
                        if rec_clean:
                            frames.append((cur, rec_clean))
                            backfilled_minutes += 1
                    cur += timedelta(minutes=1)
                unhealed_gaps = expected_missing - backfilled_minutes

        frames.append((ts, cleaned))
        self._last_delivered_ts_utc = ts
        wall_now = (
            normalize_utc(received_at_utc, "received_at_utc")
            if received_at_utc is not None
            else datetime.now(UTC)
        )
        self._last_received_wall_utc = wall_now

        if unhealed_gaps > self._config.max_unhealed_gap_minutes:
            self._health = FeedHealthState.HALTED_FAIL_CLOSED
        elif self._warmup_completed:
            self._health = FeedHealthState.HEALTHY
        else:
            self._health = FeedHealthState.WARMING_UP

        return MinuteBatchDelivery(
            frames=tuple(frames),
            backfilled_minutes=backfilled_minutes,
            unhealed_gap_minutes=unhealed_gaps,
            health_state=self._health,
        )
