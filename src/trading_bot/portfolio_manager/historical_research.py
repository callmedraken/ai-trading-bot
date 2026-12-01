"""PM-PAR6 source-only historical daily-bars composition.

This module is deliberately an injected boundary.  It builds the two fixed
Alpaca request families and accepts only caller-supplied, already bounded HTTP
responses.  It has no credential lookup, network client, provider dispatcher,
filesystem writer, or trading authority.

The adjusted series is signal-only (Alpaca ``adjustment=all``); it is not a
dividend-reinvested total-return series.  The raw series is retained for the
execution-price side of a later synthetic replay.  Corporate-action rights,
availability, correction lineage, and benchmark qualification remain separate
custody decisions.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, localcontext
from enum import StrEnum
from functools import lru_cache
from typing import Protocol
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

from trading_bot.domain import Bar, Symbol
from trading_bot.experiments.filtered_trend_data import FilteredTrendDataError
from trading_bot.experiments.filtered_trend_data import (
    HistoricalBarsRequest as PAR5HistoricalBarsRequest,
)
from trading_bot.experiments.filtered_trend_data import (
    build_alpaca_request as build_par5_alpaca_request,
)
from trading_bot.experiments.filtered_trend_data import (
    parse_alpaca_page as parse_par5_alpaca_page,
)
from trading_bot.experiments.historical_research_sessions import (
    published_historical_session_authority,
)
from trading_bot.market_data.alpaca_http import (
    AlpacaHistoricalBarsRequest,
    AlpacaHttpResponse,
)

SCHEMA = "pm-par6-historical-research/v1"
IDENTITY_VERSION = "pm-par6-historical-research-identity/v1"
IDENTITY_NAMESPACE = UUID("b48689ce-a930-5bcf-a4b7-df55cfc4ebcc")
PROVIDER = "alpaca-market-data"
ENDPOINT = "GET /v2/stocks/bars"
TIMEFRAME = "1Day"
FEED = "sip"
CURRENCY = "USD"
ASOF = "-"
SORT = "asc"
SIGNAL_ADJUSTMENT = "all"
EXECUTION_ADJUSTMENT = "raw"
SIGNAL_BASIS = "ALPACA_ALL_ADJUSTED_PRICE_V1"
EXECUTION_BASIS = "ALPACA_RAW_PRICE_V1"
SIGNAL_ADJUSTMENT_SEMANTICS = (
    "SPLIT_PRICE_VOLUME|CASH_DIVIDEND_PRICE|SPIN_OFF_PRICE"
)
EXECUTION_ADJUSTMENT_SEMANTICS = "UNADJUSTED_RAW_OHLCV"
UNIVERSE: tuple[str, ...] = (
    "SPY",
    "QQQ",
    "IWM",
    "EFA",
    "EEM",
    "TLT",
    "GLD",
    "PDBC",
)
DATA_START = datetime(2016, 1, 1, tzinfo=UTC)
DATA_END_EXCLUSIVE = datetime(2024, 1, 1, tzinfo=UTC)
ALPACA_END_INCLUSIVE = datetime(
    2023, 12, 31, 23, 59, 59, 999999, tzinfo=UTC
)
SESSION_COUNT = 2012
BAR_COUNT = SESSION_COUNT * len(UNIVERSE)
REQUEST_COUNT = BAR_COUNT // SESSION_COUNT * 2
MAX_DECIMAL_TEXT_LENGTH = 100

_NEW_YORK = ZoneInfo("America/New_York")

_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_REQUEST_ID_PATTERN = re.compile(r"^[!-~]{1,256}$")


class HistoricalResearchError(ValueError):
    """Closed PM-PAR6 historical-research contract failure."""


class HistoricalPriceBasis(StrEnum):
    """The two deliberately separate price panels."""

    SIGNAL_ADJUSTED_ALL = SIGNAL_BASIS
    EXECUTION_RAW = EXECUTION_BASIS

    @property
    def adjustment(self) -> str:
        return (
            SIGNAL_ADJUSTMENT
            if self is HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL
            else EXECUTION_ADJUSTMENT
        )

    @property
    def semantics(self) -> str:
        return (
            SIGNAL_ADJUSTMENT_SEMANTICS
            if self is HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL
            else EXECUTION_ADJUSTMENT_SEMANTICS
        )


def _canonical_decimal(value: Decimal) -> str:
    if type(value) is not Decimal or not value.is_finite() or value <= 0:
        raise HistoricalResearchError("price must be a finite positive Decimal")
    with localcontext() as context:
        context.prec = 100
        rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    if not rendered or len(rendered) > MAX_DECIMAL_TEXT_LENGTH:
        raise HistoricalResearchError("price exceeds its canonical text bound")
    return rendered


def _timestamp_text(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace(
        "+00:00", "Z"
    )


@lru_cache(maxsize=1)
def expected_session_dates() -> tuple[date, ...]:
    """Return the accepted published XNYS sessions in the PM-PAR6 interval."""

    authority = published_historical_session_authority()
    sessions = tuple(
        session
        for session in authority.sessions
        if DATA_START.date() <= session < DATA_END_EXCLUSIVE.date()
    )
    if len(sessions) != SESSION_COUNT:
        raise HistoricalResearchError("published XNYS session count drifted")
    return sessions


@dataclass(frozen=True, slots=True)
class HistoricalBarsRequest:
    """One fixed, nonsecret, one-page request descriptor."""

    symbol: Symbol
    basis: HistoricalPriceBasis

    def __post_init__(self) -> None:
        if type(self.symbol) is not Symbol:
            raise HistoricalResearchError("request symbol must be a Symbol")
        if type(self.basis) is not HistoricalPriceBasis:
            raise HistoricalResearchError("request basis is unsupported")
        if self.symbol.value not in UNIVERSE:
            raise HistoricalResearchError("request symbol is outside the universe")


def build_alpaca_request(
    request: HistoricalBarsRequest,
) -> AlpacaHistoricalBarsRequest:
    """Build one exact GET; no page token or retry is representable."""

    if type(request) is not HistoricalBarsRequest:
        raise HistoricalResearchError("request must be HistoricalBarsRequest")
    # PAR5's builder owns the accepted provider descriptor.  Reuse its exact
    # query and change only the explicitly frozen price adjustment for the raw
    # execution panel.
    par5 = build_par5_alpaca_request(PAR5HistoricalBarsRequest(request.symbol.value))
    if request.basis is HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL:
        return par5
    target = par5.target.replace("adjustment=all", "adjustment=raw", 1)
    if target == par5.target:
        raise HistoricalResearchError("PAR5 request did not contain adjustment=all")
    return AlpacaHistoricalBarsRequest(
        method=par5.method,
        host=par5.host,
        target=target,
        public_headers=par5.public_headers,
    )


@dataclass(frozen=True, slots=True)
class HistoricalBarsPage:
    """One complete page with continuation permanently disallowed."""

    bars: tuple[Bar, ...]

    def __post_init__(self) -> None:
        if type(self.bars) is not tuple:
            object.__setattr__(self, "bars", tuple(self.bars))
        if any(type(item) is not Bar for item in self.bars):
            raise HistoricalResearchError("page contains a non-Bar value")


def parse_alpaca_page(
    payload: bytes,
    request: HistoricalBarsRequest,
) -> HistoricalBarsPage:
    """Strictly parse one full-range, one-symbol, one-page response."""

    if type(request) is not HistoricalBarsRequest:
        raise HistoricalResearchError("request must be HistoricalBarsRequest")
    try:
        parsed = parse_par5_alpaca_page(
            payload,
            PAR5HistoricalBarsRequest(request.symbol.value),
        )
    except (FilteredTrendDataError, TypeError, ValueError) as error:
        raise HistoricalResearchError(
            "provider response failed strict PAR5 parsing"
        ) from error
    if parsed.next_page_token is not None:
        raise HistoricalResearchError("provider continuation is not permitted")
    return HistoricalBarsPage(parsed.bars)


class HistoricalResponseTransport(Protocol):
    """Injected one-attempt response seam; no default implementation."""

    def send(self, request: AlpacaHistoricalBarsRequest) -> AlpacaHttpResponse: ...


@dataclass(frozen=True, slots=True)
class HistoricalResponseReceipt:
    """Nonsecret receipt for one accepted page; raw bytes are never retained."""

    basis: HistoricalPriceBasis
    symbol: Symbol
    request_target: str
    status: int
    request_id: str
    media_type: str
    body_sha256: str
    body_byte_length: int

    def __post_init__(self) -> None:
        if type(self.basis) is not HistoricalPriceBasis:
            raise HistoricalResearchError("receipt basis is invalid")
        if type(self.symbol) is not Symbol or self.symbol.value not in UNIVERSE:
            raise HistoricalResearchError("receipt symbol is invalid")
        if type(self.request_target) is not str or not self.request_target.startswith(
            "/v2/stocks/bars?"
        ):
            raise HistoricalResearchError("receipt request target is invalid")
        if self.status != 200:
            raise HistoricalResearchError("receipt status must be 200")
        if (
            type(self.request_id) is not str
            or _REQUEST_ID_PATTERN.fullmatch(self.request_id) is None
        ):
            raise HistoricalResearchError("receipt request ID is invalid")
        if self.media_type != "application/json":
            raise HistoricalResearchError("receipt media type is invalid")
        if (
            type(self.body_sha256) is not str
            or _SHA256_PATTERN.fullmatch(self.body_sha256) is None
        ):
            raise HistoricalResearchError("receipt body digest is invalid")
        if type(self.body_byte_length) is not int or self.body_byte_length <= 0:
            raise HistoricalResearchError("receipt body length is invalid")


@dataclass(frozen=True, slots=True)
class SymbolBars:
    """One exact symbol series for one price basis."""

    symbol: Symbol
    basis: HistoricalPriceBasis
    bars: tuple[Bar, ...]

    def __post_init__(self) -> None:
        if type(self.symbol) is not Symbol or self.symbol.value not in UNIVERSE:
            raise HistoricalResearchError("series symbol is invalid")
        if type(self.basis) is not HistoricalPriceBasis:
            raise HistoricalResearchError("series basis is invalid")
        bars = tuple(self.bars)
        if len(bars) != SESSION_COUNT:
            raise HistoricalResearchError("series does not contain 2012 sessions")
        sessions = tuple(bar.timestamp.astimezone(_NEW_YORK).date() for bar in bars)
        if sessions != expected_session_dates():
            raise HistoricalResearchError("series coverage does not match XNYS")
        if any(bar.symbol != self.symbol for bar in bars):
            raise HistoricalResearchError("series bars do not match its symbol")
        object.__setattr__(self, "bars", bars)


def _bar_material(bar: Bar) -> list[object]:
    return [
        bar.symbol.value,
        _timestamp_text(bar.timestamp),
        _canonical_decimal(bar.open),
        _canonical_decimal(bar.high),
        _canonical_decimal(bar.low),
        _canonical_decimal(bar.close),
        bar.volume,
    ]


def _json_bytes(value: object) -> bytes:
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError):
        raise HistoricalResearchError("value is not canonical JSON") from None


@dataclass(frozen=True, slots=True)
class HistoricalBarsDataset:
    """Immutable complete eight-symbol data for one exact price basis."""

    basis: HistoricalPriceBasis
    series: tuple[SymbolBars, ...]
    identity: str = field(init=False)

    def __post_init__(self) -> None:
        if type(self.basis) is not HistoricalPriceBasis:
            raise HistoricalResearchError("dataset basis is invalid")
        series = tuple(self.series)
        if tuple(item.symbol.value for item in series) != UNIVERSE:
            raise HistoricalResearchError("dataset universe/order is not frozen")
        if any(item.basis is not self.basis for item in series):
            raise HistoricalResearchError("dataset series basis mismatch")
        material = {
            "schema": SCHEMA,
            "identity_version": IDENTITY_VERSION,
            "basis": self.basis.value,
            "semantics": self.basis.semantics,
            "universe": list(UNIVERSE),
            "start": _timestamp_text(DATA_START),
            "end_exclusive": _timestamp_text(DATA_END_EXCLUSIVE),
            "calendar": "nyse-published-regular-sessions-2016-2026-v1",
            "sessions": SESSION_COUNT,
            "series": [
                {
                    "symbol": item.symbol.value,
                    "bars": [_bar_material(bar) for bar in item.bars],
                }
                for item in series
            ],
        }
        identity = str(uuid5(IDENTITY_NAMESPACE, _json_bytes(material).decode("utf-8")))
        object.__setattr__(self, "series", series)
        object.__setattr__(self, "identity", identity)

    @property
    def symbols(self) -> tuple[Symbol, ...]:
        return tuple(item.symbol for item in self.series)

    @property
    def bars_by_symbol(self) -> Mapping[Symbol, tuple[Bar, ...]]:
        return {item.symbol: item.bars for item in self.series}

    def to_dict(self) -> dict[str, object]:
        return {
            "schema": SCHEMA,
            "identity": self.identity,
            "price_basis": self.basis.value,
            "adjustment_semantics": self.basis.semantics,
            "universe": list(UNIVERSE),
            "timeframe": TIMEFRAME,
            "currency": CURRENCY,
            "calendar": "nyse-published-regular-sessions-2016-2026-v1",
            "start": _timestamp_text(DATA_START),
            "end_exclusive": _timestamp_text(DATA_END_EXCLUSIVE),
            "session_count_per_symbol": SESSION_COUNT,
            "datasets": [
                {
                    "symbol": item.symbol.value,
                    "bars": [
                        {
                            "symbol": bar.symbol.value,
                            "timestamp": _timestamp_text(bar.timestamp),
                            "open": _canonical_decimal(bar.open),
                            "high": _canonical_decimal(bar.high),
                            "low": _canonical_decimal(bar.low),
                            "close": _canonical_decimal(bar.close),
                            "volume": bar.volume,
                        }
                        for bar in item.bars
                    ],
                }
                for item in self.series
            ],
        }

    def to_json(self) -> bytes:
        return _json_bytes(self.to_dict())


@dataclass(frozen=True, slots=True)
class HistoricalBarsBundle:
    """Both panels and the exact nonsecret response receipts."""

    signal: HistoricalBarsDataset
    execution: HistoricalBarsDataset
    receipts: tuple[HistoricalResponseReceipt, ...]
    identity: str = field(init=False)

    def __post_init__(self) -> None:
        if self.signal.basis is not HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL:
            raise HistoricalResearchError("signal dataset basis is invalid")
        if self.execution.basis is not HistoricalPriceBasis.EXECUTION_RAW:
            raise HistoricalResearchError("execution dataset basis is invalid")
        receipts = tuple(self.receipts)
        expected = tuple(
            (basis, Symbol(symbol))
            for basis in HistoricalPriceBasis
            for symbol in UNIVERSE
        )
        actual = tuple((item.basis, item.symbol) for item in receipts)
        if actual != expected or len(receipts) != REQUEST_COUNT:
            raise HistoricalResearchError(
                "bundle must contain exactly 16 ordered receipts"
            )
        material = {
            "schema": SCHEMA,
            "signal": self.signal.identity,
            "execution": self.execution.identity,
            "receipts": [
                {
                    "basis": item.basis.value,
                    "symbol": item.symbol.value,
                    "target": item.request_target,
                    "status": item.status,
                    "request_id": item.request_id,
                    "media_type": item.media_type,
                    "body_sha256": item.body_sha256,
                    "body_byte_length": item.body_byte_length,
                }
                for item in receipts
            ],
        }
        object.__setattr__(self, "receipts", receipts)
        object.__setattr__(
            self,
            "identity",
            str(uuid5(IDENTITY_NAMESPACE, _json_bytes(material).decode("utf-8"))),
        )


def compose_historical_bundle(
    transport: HistoricalResponseTransport | Callable[
        [AlpacaHistoricalBarsRequest], AlpacaHttpResponse
    ],
) -> HistoricalBarsBundle:
    """Compose the fixed synthetic bundle through exactly 16 injected calls."""

    send = getattr(transport, "send", transport)
    if not callable(send):
        raise HistoricalResearchError("transport must expose one-attempt send")
    datasets: dict[HistoricalPriceBasis, list[SymbolBars]] = {
        basis: [] for basis in HistoricalPriceBasis
    }
    receipts: list[HistoricalResponseReceipt] = []
    for basis in HistoricalPriceBasis:
        for symbol_text in UNIVERSE:
            symbol = Symbol(symbol_text)
            request = HistoricalBarsRequest(symbol, basis)
            http_request = build_alpaca_request(request)
            response = send(http_request)
            if type(response) is not AlpacaHttpResponse:
                raise HistoricalResearchError("transport returned an invalid response")
            page = parse_alpaca_page(response.body, request)
            if len(page.bars) != SESSION_COUNT:
                raise HistoricalResearchError("provider page is not complete")
            datasets[basis].append(SymbolBars(symbol, basis, page.bars))
            receipts.append(
                HistoricalResponseReceipt(
                    basis,
                    symbol,
                    http_request.target,
                    response.status,
                    response.request_id,
                    response.media_type,
                    response.body_sha256,
                    response.body_byte_length,
                )
            )
    return HistoricalBarsBundle(
        HistoricalBarsDataset(
            HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL,
            tuple(datasets[HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL]),
        ),
        HistoricalBarsDataset(
            HistoricalPriceBasis.EXECUTION_RAW,
            tuple(datasets[HistoricalPriceBasis.EXECUTION_RAW]),
        ),
        tuple(receipts),
    )


__all__ = [
    "ALPACA_END_INCLUSIVE",
    "BAR_COUNT",
    "CURRENCY",
    "DATA_END_EXCLUSIVE",
    "DATA_START",
    "ENDPOINT",
    "EXECUTION_BASIS",
    "FEED",
    "HistoricalBarsBundle",
    "HistoricalBarsDataset",
    "HistoricalBarsPage",
    "HistoricalBarsRequest",
    "HistoricalPriceBasis",
    "HistoricalResearchError",
    "HistoricalResponseReceipt",
    "HistoricalResponseTransport",
    "SIGNAL_BASIS",
    "SESSION_COUNT",
    "SymbolBars",
    "TIMEFRAME",
    "UNIVERSE",
    "build_alpaca_request",
    "compose_historical_bundle",
    "expected_session_dates",
    "parse_alpaca_page",
]
