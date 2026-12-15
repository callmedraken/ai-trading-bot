"""Bot 2 live causal signal engine (100% parity with Arch 153 Phase 2 strategies).

Wraps any frozen ``Arch153StrategySpec`` through ``instantiate_strategy`` so
live bar evaluation uses the exact same causal code path as Stage 1 & Stage 2
historical backtesting, guarded by:
1. Warmup completion & ``FeedHealthState.HEALTHY`` gate (fail-closed);
2. Early-close-aware NYSE entry window (``earliest_entry_minutes_after_open``
   through ``entry_cutoff_minutes_before_close``);
3. Cross-provider Robinhood quote sanity guard (staleness + NBBO deviation);
4. Marketable-limit entry collar price cap (never chases);
5. Deterministic UUID5 ``intent_id`` for duplicate-effect protection.

Source-only: zero network, credential, or broker calls. Completely isolated
from Bot 1 (``src/trading_bot/portfolio_manager/``).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
from enum import StrEnum
from typing import Final
from uuid import NAMESPACE_URL, UUID, uuid5

from trading_bot.domain._validation import normalize_utc
from trading_bot.experiments.arch153_fast_engine import (
    IntradayEntrySignal,
    IntradayExecutionPolicy,
)
from trading_bot.experiments.arch153_intraday_universe import SparseMinuteBar
from trading_bot.experiments.arch153_strategy_families import (
    Arch153StrategySpec,
    instantiate_strategy,
)
from trading_bot.intraday_bot.market_feed import (
    FeedHealthState,
    LiveMinuteFeedCoordinator,
    RobinhoodQuoteSnapshot,
    validate_robinhood_quote_sanity,
)

BOT2_INTENT_NAMESPACE: Final[UUID] = uuid5(
    NAMESPACE_URL, "urn:ai-trading-bot:bot2:intraday-entry-intent:v1"
)
_ONE: Final[Decimal] = Decimal("1")
_BPS_DIV: Final[Decimal] = Decimal("10000")


class SignalRejectionReason(StrEnum):
    """Fail-closed reasons an emitted strategy signal is blocked from entry."""

    FEED_NOT_HEALTHY = "FEED_NOT_HEALTHY"
    BEFORE_EARLIEST_ENTRY = "BEFORE_EARLIEST_ENTRY"
    AFTER_ENTRY_CUTOFF = "AFTER_ENTRY_CUTOFF"
    QUOTE_MISSING = "QUOTE_MISSING"
    QUOTE_SYMBOL_MISMATCH = "QUOTE_SYMBOL_MISMATCH"
    INVALID_QUOTE = "INVALID_QUOTE"
    QUOTE_STALE = "QUOTE_STALE"
    QUOTE_DIVERGENCE_EXCEEDED = "QUOTE_DIVERGENCE_EXCEEDED"


@dataclass(frozen=True, slots=True)
class ApprovedEntryIntent:
    """Auditable, duplicate-protected long-only intraday entry intent."""

    intent_id: str
    spec_id: str
    spec_sha256: str
    symbol: str
    signal_timestamp_utc: datetime
    signal_close: Decimal
    limit_price_cap: Decimal
    stop_price: Decimal
    target_price: Decimal | None
    trail_distance: Decimal | None
    max_hold_minutes: int
    quote_deviation_bps: Decimal


@dataclass(frozen=True, slots=True)
class RejectedSignalRecord:
    """Audit record of a raw strategy signal blocked by a fail-closed gate."""

    symbol: str
    signal_timestamp_utc: datetime
    reason: SignalRejectionReason
    detail: str


@dataclass(frozen=True, slots=True)
class SignalEvaluationAudit:
    """Complete deterministic audit of one live 1-minute evaluation cycle."""

    timestamp_utc: datetime
    health_state: FeedHealthState
    backfilled_minutes: int
    unhealed_gap_minutes: int
    raw_signal_count: int
    approved_intents: tuple[ApprovedEntryIntent, ...]
    rejected_signals: tuple[RejectedSignalRecord, ...]


def deterministic_intent_id(
    *,
    spec_sha256: str,
    symbol: str,
    signal_timestamp_utc: datetime,
    signal_close: Decimal,
) -> str:
    """Derive a stable UUID5 intent ID independent of clocks or process state."""
    material = json.dumps(
        {
            "spec_sha256": spec_sha256,
            "symbol": symbol,
            "signal_timestamp_utc": normalize_utc(
                signal_timestamp_utc, "signal_timestamp_utc"
            ).isoformat(),
            "signal_close": format(signal_close, "f"),
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return str(uuid5(BOT2_INTENT_NAMESPACE, material))


class LiveSignalEngine:
    """Drives a frozen Arch 153 strategy over live + warmed-up 1-minute bars."""

    def __init__(
        self,
        *,
        spec: Arch153StrategySpec,
        feed: LiveMinuteFeedCoordinator,
        execution_policy: IntradayExecutionPolicy | None = None,
    ) -> None:
        self._spec = spec
        _, self._spec_sha256 = spec.identity()
        self._feed = feed
        self._policy = execution_policy or IntradayExecutionPolicy()
        self._strategy = instantiate_strategy(spec)

    @property
    def spec(self) -> Arch153StrategySpec:
        return self._spec

    @property
    def spec_sha256(self) -> str:
        return self._spec_sha256

    def bootstrap_prior_sessions(
        self,
        prior_sessions: Sequence[
            tuple[
                date,
                datetime,
                datetime,
                Sequence[tuple[datetime, Mapping[str, SparseMinuteBar]]],
            ]
        ],
    ) -> int:
        """Replay prior completed sessions into the strategy (emitting zero intents)."""
        bars_replayed = 0
        for s_date, o_utc, c_utc, frames in prior_sessions:
            self._strategy.on_session_start(
                s_date,
                normalize_utc(o_utc, "opens_at_utc"),
                normalize_utc(c_utc, "closes_at_utc"),
            )
            for ts_utc, bar_map in frames:
                # Discard any historical signals during warmup; only warm state.
                self._strategy.on_minute(
                    normalize_utc(ts_utc, "timestamp_utc"), bar_map, frozenset()
                )
                bars_replayed += len(bar_map)
        self._feed.mark_warmup_complete()
        return bars_replayed

    def start_live_session(
        self,
        session_date: date,
        *,
        opens_at_utc: datetime | None = None,
        closes_at_utc: datetime | None = None,
    ) -> tuple[datetime, datetime]:
        """Initialize both feed coordinator and strategy for today's regular session."""
        o_utc, c_utc = self._feed.start_session(
            session_date, opens_at_utc=opens_at_utc, closes_at_utc=closes_at_utc
        )
        self._strategy.on_session_start(session_date, o_utc, c_utc)
        return o_utc, c_utc

    def _evaluate_signal_gates(
        self,
        sig: IntradayEntrySignal,
        *,
        health: FeedHealthState,
        quotes_by_symbol: Mapping[str, RobinhoodQuoteSnapshot],
        now_utc: datetime,
    ) -> ApprovedEntryIntent | RejectedSignalRecord:
        if health is not FeedHealthState.HEALTHY:
            return RejectedSignalRecord(
                symbol=sig.symbol,
                signal_timestamp_utc=sig.signal_timestamp_utc,
                reason=SignalRejectionReason.FEED_NOT_HEALTHY,
                detail=health.value,
            )

        assert self._feed.opens_at_utc is not None
        assert self._feed.closes_at_utc is not None
        earliest_ts = self._feed.opens_at_utc + timedelta(
            minutes=self._policy.earliest_entry_minutes_after_open
        )
        cutoff_ts = self._feed.closes_at_utc - timedelta(
            minutes=self._policy.entry_cutoff_minutes_before_close
        )
        if sig.signal_timestamp_utc < earliest_ts:
            return RejectedSignalRecord(
                symbol=sig.symbol,
                signal_timestamp_utc=sig.signal_timestamp_utc,
                reason=SignalRejectionReason.BEFORE_EARLIEST_ENTRY,
                detail=f"earliest={earliest_ts.isoformat()}",
            )
        if sig.signal_timestamp_utc > cutoff_ts:
            return RejectedSignalRecord(
                symbol=sig.symbol,
                signal_timestamp_utc=sig.signal_timestamp_utc,
                reason=SignalRejectionReason.AFTER_ENTRY_CUTOFF,
                detail=f"cutoff={cutoff_ts.isoformat()}",
            )

        quote = quotes_by_symbol.get(sig.symbol)
        sanity = validate_robinhood_quote_sanity(
            symbol=sig.symbol,
            signal_close=sig.signal_close,
            quote=quote,
            now_utc=now_utc,
            max_quote_age_seconds=self._feed.config.max_quote_age_seconds,
            max_quote_deviation_bps=self._feed.config.max_quote_deviation_bps,
        )
        if not sanity.passed or quote is None or sanity.deviation_bps is None:
            return RejectedSignalRecord(
                symbol=sig.symbol,
                signal_timestamp_utc=sig.signal_timestamp_utc,
                reason=SignalRejectionReason(sanity.reason),
                detail=f"deviation_bps={sanity.deviation_bps},age={sanity.quote_age_seconds}",
            )

        with localcontext() as ctx:
            ctx.prec = 28
            ref_px = min(sig.signal_close, quote.ask_price)
            collar_mult = _ONE + (self._policy.entry_limit_collar_bps / _BPS_DIV)
            limit_cap = (ref_px * collar_mult).quantize(Decimal("0.0001"))

        return ApprovedEntryIntent(
            intent_id=deterministic_intent_id(
                spec_sha256=self._spec_sha256,
                symbol=sig.symbol,
                signal_timestamp_utc=sig.signal_timestamp_utc,
                signal_close=sig.signal_close,
            ),
            spec_id=self._spec.spec_id,
            spec_sha256=self._spec_sha256,
            symbol=sig.symbol,
            signal_timestamp_utc=sig.signal_timestamp_utc,
            signal_close=sig.signal_close,
            limit_price_cap=limit_cap,
            stop_price=sig.stop_price,
            target_price=sig.target_price,
            trail_distance=sig.trail_distance,
            max_hold_minutes=sig.max_hold_minutes,
            quote_deviation_bps=sanity.deviation_bps,
        )

    def process_live_minute(
        self,
        *,
        timestamp_utc: datetime,
        bars_by_symbol: Mapping[str, SparseMinuteBar],
        open_symbols: frozenset[str],
        quotes_by_symbol: Mapping[str, RobinhoodQuoteSnapshot],
        now_utc: datetime,
    ) -> SignalEvaluationAudit:
        """Ingest one live minute (plus any backfilled gap), run strategy & gates."""
        delivery = self._feed.ingest_minute_bars(
            timestamp_utc, bars_by_symbol, received_at_utc=now_utc
        )
        health = self._feed.check_staleness(now_utc)

        # Replay any backfilled intermediate frames into strategy state without
        # emitting stale entries on historical backfilled bars; only the latest
        # live frame can produce approved live entry intents.
        raw_signals: list[IntradayEntrySignal] = []
        if delivery.frames:
            for backfilled_ts, backfilled_bars in delivery.frames[:-1]:
                self._strategy.on_minute(backfilled_ts, backfilled_bars, open_symbols)
            live_ts, live_bars = delivery.frames[-1]
            raw_signals = list(
                self._strategy.on_minute(live_ts, live_bars, open_symbols)
            )

        approved: list[ApprovedEntryIntent] = []
        rejected: list[RejectedSignalRecord] = []
        for sig in raw_signals:
            outcome = self._evaluate_signal_gates(
                sig,
                health=health,
                quotes_by_symbol=quotes_by_symbol,
                now_utc=now_utc,
            )
            if isinstance(outcome, ApprovedEntryIntent):
                approved.append(outcome)
            else:
                rejected.append(outcome)

        return SignalEvaluationAudit(
            timestamp_utc=normalize_utc(timestamp_utc, "timestamp_utc"),
            health_state=health,
            backfilled_minutes=delivery.backfilled_minutes,
            unhealed_gap_minutes=delivery.unhealed_gap_minutes,
            raw_signal_count=len(raw_signals),
            approved_intents=tuple(approved),
            rejected_signals=tuple(rejected),
        )
