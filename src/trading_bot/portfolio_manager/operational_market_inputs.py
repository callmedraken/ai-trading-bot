"""Operational dual-basis Alpaca market inputs for read-only shadow previews.

Acquires and offline-admits current operational daily bars from Alpaca Market
Data (`GET /v2/stocks/bars`) in two strictly separated price bases for the
default Architecture 149 eight-ETF universe or a validated custom balanced
equity/ETF universe (up to `MAX_OPERATIONAL_UNIVERSE_SIZE` symbols):

- Signal basis:    `ALPACA_ALL_ADJUSTED_PRICE_V1` (`adjustment=all`) spanning
  at least 253 completed NYSE sessions up to and including the latest completed
  month-end `signal_date`, continuing through `valuation_session`.
- Execution basis: `ALPACA_RAW_PRICE_V1` (`adjustment=raw`) for the exact
  single `valuation_session`.

Uses `NYSEMarketCalendar` (`trading_bot.market_calendar.nyse`) rather than
`published_historical_session_authority()` so 2026+ sessions resolve
deterministically without historical cutoff ceilings.

Import and `--help` perform zero I/O. Acquisition reserves a create-once output
directory and writes `acquisition-request.json` before credential access or
network dispatch, always closes `ScopedAlpacaSecrets` on success, error, or
cancellation, retains no raw HTTP response bytes, performs zero automatic
retries, and never grants live-trading authority.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Context, Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Final, TextIO
from urllib.parse import quote
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

from trading_bot.domain._validation import normalize_utc
from trading_bot.domain.market import Symbol
from trading_bot.market_calendar.exceptions import (
    CalendarDateOutOfRangeError,
    InvalidCalendarInputError,
)
from trading_bot.market_calendar.nyse import NYSEMarketCalendar
from trading_bot.market_data.alpaca_http import (
    ALPACA_DATA_HOST,
    AlpacaHistoricalBarsRequest,
    AlpacaHistoricalBarsTransport,
    AlpacaHttpResponse,
    AlpacaHttpStatusError,
    AlpacaTransportError,
    StdlibAlpacaHistoricalBarsTransport,
)
from trading_bot.portfolio_manager.market_data import XNYS_REGULAR_CLOSE_LOCAL
from trading_bot.portfolio_manager.trading_window import (
    TradingWindowError,
    resolve_latest_settled_session,
)
from trading_bot.review_paper.alpaca_windows_credentials import (
    AlpacaCredentialReadError,
    ScopedAlpacaSecrets,
    read_current_product_alpaca_secrets,
)

OPERATIONAL_MARKET_INPUTS_SCHEMA: Final[str] = "arch152-pm-operational-market-inputs/v1"
OPERATIONAL_REQUEST_SCHEMA: Final[str] = (
    "arch152-pm-operational-market-inputs-request/v1"
)
OPERATIONAL_OUTCOME_SCHEMA: Final[str] = (
    "arch152-pm-operational-market-inputs-outcome/v1"
)
OPERATIONAL_DATASET_SCHEMA: Final[str] = (
    "arch152-pm-operational-market-inputs-dataset/v1"
)
OPERATIONAL_SIGNAL_PRICE_BASIS: Final[str] = "ALPACA_ALL_ADJUSTED_PRICE_V1"
OPERATIONAL_EXECUTION_PRICE_BASIS: Final[str] = "ALPACA_RAW_PRICE_V1"
OPERATIONAL_UNIVERSE: Final[tuple[str, ...]] = (
    "SPY",
    "QQQ",
    "IWM",
    "EFA",
    "EEM",
    "TLT",
    "GLD",
    "PDBC",
)
MAX_OPERATIONAL_UNIVERSE_SIZE: Final[int] = 20
MIN_SIGNAL_SESSIONS: Final[int] = 253
CAPTURE_VINTAGE: Final[str] = "CAPTURE_TIME_REVISED_NO_PIT_VINTAGE"
RAW_RESPONSE_CUSTODY_POLICY: Final[str] = (
    "NORMALIZED_DATASET_AND_RAW_RESPONSE_DIGESTS_ONLY_RAW_BYTES_NOT_RETAINED"
)
LOCAL_INTEGRITY_LIMITATION: Final[str] = (
    "LOCAL_HASHES_ESTABLISH_INTEGRITY_AND_REPRODUCIBILITY_ONLY_"
    "NOT_PROVIDER_SIGNATURE_OR_ADVERSARIAL_TAMPER_RESISTANCE"
)

_MAX_PAGES_PER_SYMBOL: Final[int] = 16
_MAX_RESPONSE_BYTES: Final[int] = 4 * 1024 * 1024
_MAX_PAGE_TOKEN_LENGTH: Final[int] = 4096
_MAX_DECIMAL_TEXT_LENGTH: Final[int] = 100
_MAX_VOLUME: Final[int] = (1 << 63) - 1

_ALPACA_TIMEFRAME: Final[str] = "1Day"
_ALPACA_LIMIT: Final[int] = 10000
_ALPACA_FEED: Final[str] = "sip"
_ALPACA_CURRENCY: Final[str] = "USD"
_ALPACA_ASOF: Final[str] = "-"
_ALPACA_SORT: Final[str] = "asc"
_SIGNAL_ADJUSTMENT: Final[str] = "all"
_EXECUTION_ADJUSTMENT: Final[str] = "raw"

_NEW_YORK: Final[ZoneInfo] = ZoneInfo("America/New_York")
_NAMESPACE: Final[UUID] = UUID("7b2a9b41-4c8d-5f32-9a10-2e6f8c3d5b71")
_FIXED_DECIMAL_CONTEXT: Final[Context] = Context(prec=50)
_HEX64: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_REQUEST_ID_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[!-~]{1,256}$")
_PROVIDER_TS_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$"
)


class OperationalMarketInputError(RuntimeError):
    """Fail-closed error for operational market-input scope, fetch, or admission."""


def _require_canonical_symbol(value: object, label: str) -> str:
    if type(value) is not str or not value.strip():
        raise OperationalMarketInputError(f"{label} symbol must be a nonblank string")
    try:
        normalized = Symbol(value).value
    except (TypeError, ValueError) as exc:
        raise OperationalMarketInputError(f"{label} symbol invalid: {exc}") from exc
    if normalized != value:
        raise OperationalMarketInputError(
            f"{label} symbol must be normalized uppercase without whitespace"
        )
    return normalized


def validate_operational_universe(
    symbols: Sequence[str] | None,
) -> tuple[str, ...]:
    """Validate and normalize an ordered equity/ETF universe for operational inputs."""
    if symbols is None:
        return OPERATIONAL_UNIVERSE
    if isinstance(symbols, (str, bytes, bytearray)) or not isinstance(
        symbols, Sequence
    ):
        raise OperationalMarketInputError(
            "universe must be a non-string Sequence of ticker symbols"
        )
    if not symbols:
        raise OperationalMarketInputError("universe must not be empty")
    if len(symbols) > MAX_OPERATIONAL_UNIVERSE_SIZE:
        raise OperationalMarketInputError(
            f"universe size {len(symbols)} exceeds maximum "
            f"{MAX_OPERATIONAL_UNIVERSE_SIZE}"
        )
    normalized_out: list[str] = []
    seen: set[str] = set()
    for item in symbols:
        if type(item) is not str or not item.strip():
            raise OperationalMarketInputError(
                "universe symbol must be a nonblank string"
            )
        try:
            normalized = Symbol(item).value
        except (TypeError, ValueError) as exc:
            raise OperationalMarketInputError(
                f"invalid universe symbol {item!r}: {exc}"
            ) from exc
        if normalized in seen:
            raise OperationalMarketInputError(
                f"duplicate universe symbol: {normalized}"
            )
        seen.add(normalized)
        normalized_out.append(normalized)
    return tuple(normalized_out)


def _require_utc(value: object, field_name: str) -> datetime:
    if type(value) is not datetime:
        raise OperationalMarketInputError(f"{field_name} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise OperationalMarketInputError(f"{field_name} must be timezone-aware UTC")
    if value.utcoffset() != timedelta(0):
        raise OperationalMarketInputError(f"{field_name} must have UTC offset +00:00")
    try:
        return normalize_utc(value, field_name)
    except (TypeError, ValueError) as exc:
        raise OperationalMarketInputError(str(exc)) from exc


def _require_date(value: object, field_name: str) -> date:
    if type(value) is not date:
        raise OperationalMarketInputError(f"{field_name} must be a date")
    return value


def _ny_noon_utc(session_date: date) -> datetime:
    return datetime.combine(session_date, time(12, 0), tzinfo=_NEW_YORK).astimezone(UTC)


def _session_close_utc(
    session_date: date,
    calendar: NYSEMarketCalendar,
) -> datetime:
    custom = getattr(calendar, "session_close_utc", None)
    if callable(custom):
        return _require_utc(custom(session_date), "session_close_utc")
    return datetime.combine(
        session_date,
        XNYS_REGULAR_CLOSE_LOCAL,
        tzinfo=_NEW_YORK,
    ).astimezone(UTC)


def _canonical_positive_decimal(value: object, field_name: str) -> str:
    if type(value) is not Decimal or not value.is_finite() or value <= 0:
        raise OperationalMarketInputError(
            f"{field_name} must be a finite positive Decimal"
        )
    parts = value.as_tuple()
    if (
        len(parts.digits) > _MAX_DECIMAL_TEXT_LENGTH
        or abs(parts.exponent) > _MAX_DECIMAL_TEXT_LENGTH
    ):
        raise OperationalMarketInputError(f"{field_name} exceeds canonical bound")
    with localcontext(_FIXED_DECIMAL_CONTEXT):
        rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    if not rendered or len(rendered) > _MAX_DECIMAL_TEXT_LENGTH:
        raise OperationalMarketInputError(f"{field_name} exceeds canonical bound")
    return rendered


def _timestamp_utc_z(value: datetime) -> str:
    return (
        value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    )


def _canonical_json(payload: dict[str, object]) -> bytes:
    try:
        return (
            json.dumps(
                payload,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
            + "\n"
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise OperationalMarketInputError("payload is not canonical JSON") from exc


def _strict_load_json(raw: bytes, label: str) -> object:
    if type(raw) is not bytes or not raw:
        raise OperationalMarketInputError(f"{label} is empty or not bytes")
    if raw.startswith(b"\xef\xbb\xbf"):
        raise OperationalMarketInputError(f"{label} must not contain a UTF-8 BOM")

    def _reject_dups(pairs: list[tuple[str, object]]) -> dict[str, object]:
        out: dict[str, object] = {}
        for key, value in pairs:
            if key in out:
                raise OperationalMarketInputError(
                    f"duplicate JSON key in {label}: {key}"
                )
            out[key] = value
        return out

    def _reject_const(_: str) -> None:
        raise OperationalMarketInputError(f"non-finite JSON constant in {label}")

    try:
        return json.loads(
            raw.decode("utf-8"),
            parse_float=Decimal,
            parse_int=int,
            object_pairs_hook=_reject_dups,
            parse_constant=_reject_const,
        )
    except OperationalMarketInputError:
        raise
    except (UnicodeDecodeError, ValueError, TypeError, RecursionError) as exc:
        raise OperationalMarketInputError(f"invalid JSON in {label}") from exc


def _frame_identity(value: object) -> str:
    if value is None:
        return "n"
    if type(value) is bool:
        return "b1" if value else "b0"
    if type(value) is int:
        return f"i{value};"
    if type(value) is str:
        encoded = value.encode("utf-8")
        return f"s{len(encoded)}:{value}"
    if type(value) in (tuple, list):
        return f"a{len(value)}:" + "".join(_frame_identity(item) for item in value)
    if type(value) is dict:
        items = sorted(value.items(), key=lambda pair: str(pair[0]))
        return f"d{len(items)}:" + "".join(
            _frame_identity(str(k)) + _frame_identity(v) for k, v in items
        )
    raise OperationalMarketInputError(
        f"unsupported identity material type: {type(value).__name__}"
    )


def _derive_uuid5(kind: str, material: object) -> str:
    return str(
        uuid5(
            _NAMESPACE,
            _frame_identity((OPERATIONAL_MARKET_INPUTS_SCHEMA, kind, material)),
        )
    )


def _write_bytes_once(path: Path, body: bytes) -> str:
    if path.exists() or path.is_symlink():
        raise OperationalMarketInputError(f"create-once destination exists: {path}")
    with path.open("xb") as handle:
        handle.write(body)
        handle.flush()
        os.fsync(handle.fileno())
    if path.read_bytes() != body:
        raise OperationalMarketInputError(f"readback verification failed: {path}")
    return hashlib.sha256(body).hexdigest()


@dataclass(frozen=True, slots=True)
class OperationalDailyBar:
    """One validated daily OHLCV bar for an operational market-input series."""

    symbol: str
    session_date: date
    timestamp: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int

    def __post_init__(self) -> None:
        _require_canonical_symbol(self.symbol, "bar")
        _require_date(self.session_date, "session_date")
        ts = _require_utc(self.timestamp, "timestamp")
        object.__setattr__(self, "timestamp", ts)
        if ts.astimezone(_NEW_YORK).date() != self.session_date:
            raise OperationalMarketInputError(
                "bar timestamp NY date disagrees with session_date"
            )
        for name in ("open", "high", "low", "close"):
            _canonical_positive_decimal(getattr(self, name), name)
        if self.high < self.low:
            raise OperationalMarketInputError("bar high cannot be below low")
        if self.high < self.open or self.high < self.close:
            raise OperationalMarketInputError("bar high must be >= open and close")
        if self.low > self.open or self.low > self.close:
            raise OperationalMarketInputError("bar low must be <= open and close")
        if type(self.volume) is not int or not 0 <= self.volume <= _MAX_VOLUME:
            raise OperationalMarketInputError("bar volume must be a bounded int >= 0")

    def to_dict(self) -> dict[str, object]:
        return {
            "t": _timestamp_utc_z(self.timestamp),
            "d": self.session_date.isoformat(),
            "o": _canonical_positive_decimal(self.open, "open"),
            "h": _canonical_positive_decimal(self.high, "high"),
            "l": _canonical_positive_decimal(self.low, "low"),
            "c": _canonical_positive_decimal(self.close, "close"),
            "v": self.volume,
        }


@dataclass(frozen=True, slots=True)
class OperationalSymbolSeries:
    """One ordered symbol bar series bound to an explicit price basis."""

    symbol: str
    price_basis: str
    bars: tuple[OperationalDailyBar, ...]

    def __post_init__(self) -> None:
        _require_canonical_symbol(self.symbol, "series")
        if self.price_basis not in (
            OPERATIONAL_SIGNAL_PRICE_BASIS,
            OPERATIONAL_EXECUTION_PRICE_BASIS,
        ):
            raise OperationalMarketInputError("unsupported operational price basis")
        bars = tuple(self.bars)
        if not bars:
            raise OperationalMarketInputError(f"empty bar series for {self.symbol}")
        prev_date: date | None = None
        prev_ts: datetime | None = None
        for bar in bars:
            if type(bar) is not OperationalDailyBar or bar.symbol != self.symbol:
                raise OperationalMarketInputError("series contains mismatched bar")
            if prev_date is not None and bar.session_date <= prev_date:
                raise OperationalMarketInputError(
                    "series session dates must be strictly increasing"
                )
            if prev_ts is not None and bar.timestamp <= prev_ts:
                raise OperationalMarketInputError(
                    "series timestamps must be strictly increasing"
                )
            prev_date = bar.session_date
            prev_ts = bar.timestamp
        object.__setattr__(self, "bars", bars)


@dataclass(frozen=True, slots=True)
class OperationalPageReceipt:
    """Nonsecret receipt for one Alpaca GET response; raw bytes are discarded."""

    basis: str
    adjustment: str
    symbol: str
    page_index: int
    request_target: str
    http_status: int
    request_id: str
    media_type: str
    body_byte_length: int
    body_sha256: str
    bar_count: int
    has_next_page: bool

    def __post_init__(self) -> None:
        expected_adj = (
            _SIGNAL_ADJUSTMENT
            if self.basis == OPERATIONAL_SIGNAL_PRICE_BASIS
            else _EXECUTION_ADJUSTMENT
            if self.basis == OPERATIONAL_EXECUTION_PRICE_BASIS
            else None
        )
        if expected_adj is None or self.adjustment != expected_adj:
            raise OperationalMarketInputError("receipt basis/adjustment mismatch")
        _require_canonical_symbol(self.symbol, "receipt")
        if (
            type(self.page_index) is not int
            or not 1 <= self.page_index <= _MAX_PAGES_PER_SYMBOL
        ):
            raise OperationalMarketInputError("receipt page_index out of bounds")
        if type(self.request_target) is not str or not self.request_target.startswith(
            "/v2/stocks/bars?"
        ):
            raise OperationalMarketInputError("receipt request_target invalid")
        if type(self.http_status) is not int or self.http_status != 200:
            raise OperationalMarketInputError("receipt http_status must be 200")
        if (
            type(self.request_id) is not str
            or _REQUEST_ID_PATTERN.fullmatch(self.request_id) is None
        ):
            raise OperationalMarketInputError("receipt request_id invalid")
        if self.media_type != "application/json":
            raise OperationalMarketInputError(
                "receipt media_type must be application/json"
            )
        if (
            type(self.body_byte_length) is not int
            or not 0 < self.body_byte_length <= _MAX_RESPONSE_BYTES
        ):
            raise OperationalMarketInputError("receipt body_byte_length out of bounds")
        if (
            type(self.body_sha256) is not str
            or _HEX64.fullmatch(self.body_sha256) is None
        ):
            raise OperationalMarketInputError("receipt body_sha256 invalid")
        if type(self.bar_count) is not int or self.bar_count < 0:
            raise OperationalMarketInputError("receipt bar_count invalid")
        if type(self.has_next_page) is not bool:
            raise OperationalMarketInputError("receipt has_next_page must be bool")

    def to_dict(self) -> dict[str, object]:
        return {
            "basis": self.basis,
            "adjustment": self.adjustment,
            "symbol": self.symbol,
            "page_index": self.page_index,
            "request_target": self.request_target,
            "http_status": self.http_status,
            "request_id": self.request_id,
            "media_type": self.media_type,
            "body_byte_length": self.body_byte_length,
            "body_sha256": self.body_sha256,
            "bar_count": self.bar_count,
            "has_next_page": self.has_next_page,
        }


@dataclass(frozen=True, slots=True)
class OperationalMarketInputScope:
    """Resolved NYSE session scope for dual-basis operational market inputs."""

    valuation_session: date
    signal_date: date
    signal_start_session: date
    as_of_utc: datetime
    expected_signal_sessions: tuple[date, ...]
    expected_execution_sessions: tuple[date, ...]

    def __post_init__(self) -> None:
        _require_date(self.valuation_session, "valuation_session")
        _require_date(self.signal_date, "signal_date")
        _require_date(self.signal_start_session, "signal_start_session")
        as_of = _require_utc(self.as_of_utc, "as_of_utc")
        object.__setattr__(self, "as_of_utc", as_of)
        sig = tuple(self.expected_signal_sessions)
        exe = tuple(self.expected_execution_sessions)
        if any(type(d) is not date for d in sig) or any(
            type(d) is not date for d in exe
        ):
            raise OperationalMarketInputError("expected sessions must be dates")
        if exe != (self.valuation_session,):
            raise OperationalMarketInputError(
                "expected_execution_sessions must contain only (valuation_session,)"
            )
        if not sig or sig != tuple(sorted(set(sig))):
            raise OperationalMarketInputError(
                "expected_signal_sessions must be nonempty and strictly increasing"
            )
        if sig[0] != self.signal_start_session or sig[-1] != self.valuation_session:
            raise OperationalMarketInputError(
                "expected_signal_sessions bounds must match start and valuation_session"
            )
        if self.signal_date > self.valuation_session or self.signal_date not in sig:
            raise OperationalMarketInputError(
                "signal_date must be present in expected_signal_sessions"
            )
        if sig.index(self.signal_date) + 1 < MIN_SIGNAL_SESSIONS:
            raise OperationalMarketInputError(
                f"signal window requires at least {MIN_SIGNAL_SESSIONS} sessions "
                "through signal_date"
            )
        object.__setattr__(self, "expected_signal_sessions", sig)
        object.__setattr__(self, "expected_execution_sessions", exe)


def resolve_operational_market_input_scope(
    *,
    valuation_session: date,
    as_of_utc: datetime,
    calendar: NYSEMarketCalendar | None = None,
) -> OperationalMarketInputScope:
    """Resolve the closed NYSE signal and execution session windows.

    Fails closed if `valuation_session` is not a valid NYSE trading session or
    has not closed by `as_of_utc`. Uses `NYSEMarketCalendar` so 2026+ dates
    work deterministically without historical authority cutoffs.
    """
    _require_date(valuation_session, "valuation_session")
    as_of = _require_utc(as_of_utc, "as_of_utc")
    cal = NYSEMarketCalendar() if calendar is None else calendar
    if not isinstance(cal, NYSEMarketCalendar):
        raise OperationalMarketInputError("calendar must be NYSEMarketCalendar or None")

    try:
        is_session = cal.is_trading_session(_ny_noon_utc(valuation_session))
    except (CalendarDateOutOfRangeError, InvalidCalendarInputError) as exc:
        raise OperationalMarketInputError(str(exc)) from exc
    if not is_session:
        raise OperationalMarketInputError(
            f"valuation_session {valuation_session.isoformat()} is not an "
            "NYSE trading day"
        )

    close_utc = _session_close_utc(valuation_session, cal)
    if as_of < close_utc:
        raise OperationalMarketInputError(
            f"valuation_session {valuation_session.isoformat()} has not closed at "
            f"{as_of.isoformat()} (close is {close_utc.isoformat()})"
        )

    try:
        next_after_valuation = cal.next_session(
            _ny_noon_utc(valuation_session)
        ).session_date
        if (next_after_valuation.year, next_after_valuation.month) != (
            valuation_session.year,
            valuation_session.month,
        ):
            signal_date = valuation_session
        else:
            first_of_month = date(valuation_session.year, valuation_session.month, 1)
            signal_date = cal.previous_session(
                _ny_noon_utc(first_of_month)
            ).session_date

        pre_signal: list[date] = []
        cursor = signal_date
        for _ in range(MIN_SIGNAL_SESSIONS - 1):
            cursor = cal.previous_session(_ny_noon_utc(cursor)).session_date
            pre_signal.append(cursor)
        pre_signal.reverse()

        tail: list[date] = [signal_date]
        cursor = signal_date
        while cursor < valuation_session:
            cursor = cal.next_session(_ny_noon_utc(cursor)).session_date
            tail.append(cursor)
    except (CalendarDateOutOfRangeError, InvalidCalendarInputError) as exc:
        raise OperationalMarketInputError(str(exc)) from exc

    if tail[-1] != valuation_session:
        raise OperationalMarketInputError("calendar traversal missed valuation_session")
    expected_signal = tuple(pre_signal + tail)
    return OperationalMarketInputScope(
        valuation_session=valuation_session,
        signal_date=signal_date,
        signal_start_session=expected_signal[0],
        as_of_utc=as_of,
        expected_signal_sessions=expected_signal,
        expected_execution_sessions=(valuation_session,),
    )


def _derive_dataset_identity(
    price_basis: str,
    series: tuple[OperationalSymbolSeries, ...],
) -> str:
    material = (
        OPERATIONAL_DATASET_SCHEMA,
        price_basis,
        tuple(
            (
                item.symbol,
                tuple(
                    (
                        bar.session_date.isoformat(),
                        _timestamp_utc_z(bar.timestamp),
                        _canonical_positive_decimal(bar.open, "open"),
                        _canonical_positive_decimal(bar.high, "high"),
                        _canonical_positive_decimal(bar.low, "low"),
                        _canonical_positive_decimal(bar.close, "close"),
                        bar.volume,
                    )
                    for bar in item.bars
                ),
            )
            for item in series
        ),
    )
    return _derive_uuid5("dataset", material)


def _derive_packet_identity(
    *,
    scope: OperationalMarketInputScope,
    manifest_identity: str,
    signal_dataset_identity: str,
    execution_dataset_identity: str,
    universe: tuple[str, ...] = OPERATIONAL_UNIVERSE,
) -> str:
    if universe == OPERATIONAL_UNIVERSE:
        material: tuple[object, ...] = (
            scope.valuation_session.isoformat(),
            scope.signal_date.isoformat(),
            scope.signal_start_session.isoformat(),
            manifest_identity,
            signal_dataset_identity,
            execution_dataset_identity,
        )
    else:
        material = (
            scope.valuation_session.isoformat(),
            scope.signal_date.isoformat(),
            scope.signal_start_session.isoformat(),
            universe,
            manifest_identity,
            signal_dataset_identity,
            execution_dataset_identity,
        )
    return _derive_uuid5("dual-basis-packet", material)


@dataclass(frozen=True, slots=True)
class OperationalDualBasisPacket:
    """Immutable verified dual-basis operational market-input packet."""

    packet_identity: str
    manifest_identity: str
    scope: OperationalMarketInputScope
    signal_bars: tuple[OperationalSymbolSeries, ...]
    execution_bars: tuple[OperationalSymbolSeries, ...]
    signal_dataset_identity: str
    signal_dataset_sha256: str
    execution_dataset_identity: str
    execution_dataset_sha256: str
    manifest_sha256: str

    def __post_init__(self) -> None:
        for name in (
            "packet_identity",
            "manifest_identity",
            "signal_dataset_identity",
            "execution_dataset_identity",
        ):
            try:
                UUID(getattr(self, name))
            except (TypeError, ValueError):
                raise OperationalMarketInputError(f"{name} must be a UUID") from None
        for name in (
            "signal_dataset_sha256",
            "execution_dataset_sha256",
            "manifest_sha256",
        ):
            value = getattr(self, name)
            if type(value) is not str or _HEX64.fullmatch(value) is None:
                raise OperationalMarketInputError(f"{name} must be 64 lowercase hex")
        if type(self.scope) is not OperationalMarketInputScope:
            raise OperationalMarketInputError(
                "scope must be OperationalMarketInputScope"
            )
        sig = tuple(self.signal_bars)
        exe = tuple(self.execution_bars)
        if any(type(item) is not OperationalSymbolSeries for item in sig) or any(
            item.price_basis != OPERATIONAL_SIGNAL_PRICE_BASIS for item in sig
        ):
            raise OperationalMarketInputError(
                "signal_bars must contain OperationalSymbolSeries with "
                "adjustment=all basis"
            )
        if any(type(item) is not OperationalSymbolSeries for item in exe) or any(
            item.price_basis != OPERATIONAL_EXECUTION_PRICE_BASIS for item in exe
        ):
            raise OperationalMarketInputError(
                "execution_bars must contain OperationalSymbolSeries with "
                "adjustment=raw basis"
            )
        sig_universe = validate_operational_universe(tuple(item.symbol for item in sig))
        exe_universe = validate_operational_universe(tuple(item.symbol for item in exe))
        if sig_universe != exe_universe:
            raise OperationalMarketInputError(
                "signal_bars and execution_bars must have identical ordered universe"
            )
        for item in sig:
            if tuple(bar.session_date for bar in item.bars) != (
                self.scope.expected_signal_sessions
            ):
                raise OperationalMarketInputError(
                    f"signal_bars session dates mismatch for {item.symbol}"
                )
        for item in exe:
            if tuple(bar.session_date for bar in item.bars) != (
                self.scope.expected_execution_sessions
            ):
                raise OperationalMarketInputError(
                    f"execution_bars session dates mismatch for {item.symbol}"
                )
        if _derive_dataset_identity(OPERATIONAL_SIGNAL_PRICE_BASIS, sig) != (
            self.signal_dataset_identity
        ):
            raise OperationalMarketInputError("signal_dataset_identity mismatch")
        if _derive_dataset_identity(OPERATIONAL_EXECUTION_PRICE_BASIS, exe) != (
            self.execution_dataset_identity
        ):
            raise OperationalMarketInputError("execution_dataset_identity mismatch")
        expected_packet_id = _derive_packet_identity(
            scope=self.scope,
            manifest_identity=self.manifest_identity,
            signal_dataset_identity=self.signal_dataset_identity,
            execution_dataset_identity=self.execution_dataset_identity,
            universe=sig_universe,
        )
        if self.packet_identity != expected_packet_id:
            raise OperationalMarketInputError("packet_identity mismatch")
        object.__setattr__(self, "signal_bars", sig)
        object.__setattr__(self, "execution_bars", exe)

    @property
    def universe(self) -> tuple[str, ...]:
        return tuple(item.symbol for item in self.signal_bars)

    def signal_series_for(self, symbol: str) -> OperationalSymbolSeries:
        for item in self.signal_bars:
            if item.symbol == symbol:
                return item
        raise OperationalMarketInputError(f"unknown signal symbol: {symbol}")

    def execution_bar_for(self, symbol: str) -> OperationalDailyBar:
        for item in self.execution_bars:
            if item.symbol == symbol:
                return item.bars[0]
        raise OperationalMarketInputError(f"unknown execution symbol: {symbol}")


@dataclass(frozen=True, slots=True)
class OperationalMarketInputAdmission:
    """Explicit offline admission record for shadow-only market inputs."""

    shadow_market_inputs_admitted: bool
    valuation_session: date
    signal_date: date
    as_of_utc: datetime
    signal_dataset_identity: str
    signal_dataset_sha256: str
    execution_dataset_identity: str
    execution_dataset_sha256: str
    manifest_identity: str
    manifest_sha256: str
    packet_identity: str
    live_trading_approved: bool = False
    provider_signature_claimed: bool = False
    capture_vintage: str = CAPTURE_VINTAGE
    corporate_actions_included: bool = False
    local_integrity_limitation: str = field(default=LOCAL_INTEGRITY_LIMITATION)

    def __post_init__(self) -> None:
        if self.shadow_market_inputs_admitted is not True:
            raise OperationalMarketInputError(
                "shadow_market_inputs_admitted must be True"
            )
        if self.live_trading_approved is not False:
            raise OperationalMarketInputError(
                "operational market inputs cannot approve live trading"
            )
        if self.provider_signature_claimed is not False:
            raise OperationalMarketInputError(
                "provider_signature_claimed must remain False"
            )
        if self.capture_vintage != CAPTURE_VINTAGE:
            raise OperationalMarketInputError("capture_vintage must be exact")
        if self.corporate_actions_included is not False:
            raise OperationalMarketInputError(
                "corporate_actions_included must remain False"
            )
        _require_date(self.valuation_session, "valuation_session")
        _require_date(self.signal_date, "signal_date")
        if self.signal_date > self.valuation_session:
            raise OperationalMarketInputError(
                "signal_date cannot follow valuation_session"
            )
        object.__setattr__(self, "as_of_utc", _require_utc(self.as_of_utc, "as_of_utc"))
        for name in (
            "signal_dataset_identity",
            "execution_dataset_identity",
            "manifest_identity",
            "packet_identity",
        ):
            try:
                UUID(getattr(self, name))
            except (TypeError, ValueError):
                raise OperationalMarketInputError(f"{name} must be a UUID") from None
        for name in (
            "signal_dataset_sha256",
            "execution_dataset_sha256",
            "manifest_sha256",
        ):
            value = getattr(self, name)
            if type(value) is not str or _HEX64.fullmatch(value) is None:
                raise OperationalMarketInputError(f"{name} must be 64 lowercase hex")

    def to_dict(self) -> dict[str, object]:
        return {
            "schema": OPERATIONAL_MARKET_INPUTS_SCHEMA,
            "shadow_market_inputs_admitted": self.shadow_market_inputs_admitted,
            "live_trading_approved": self.live_trading_approved,
            "provider_signature_claimed": self.provider_signature_claimed,
            "capture_vintage": self.capture_vintage,
            "corporate_actions_included": self.corporate_actions_included,
            "local_integrity_limitation": self.local_integrity_limitation,
            "valuation_session": self.valuation_session.isoformat(),
            "signal_date": self.signal_date.isoformat(),
            "as_of_utc": self.as_of_utc.isoformat(),
            "signal_dataset_identity": self.signal_dataset_identity,
            "signal_dataset_sha256": self.signal_dataset_sha256,
            "execution_dataset_identity": self.execution_dataset_identity,
            "execution_dataset_sha256": self.execution_dataset_sha256,
            "manifest_identity": self.manifest_identity,
            "manifest_sha256": self.manifest_sha256,
            "packet_identity": self.packet_identity,
        }


def _build_alpaca_target(
    *,
    symbol: str,
    start_session: date,
    end_session: date,
    adjustment: str,
    page_token: str | None = None,
) -> str:
    params: list[tuple[str, str]] = [
        ("symbols", symbol),
        ("timeframe", _ALPACA_TIMEFRAME),
        ("start", f"{start_session.isoformat()}T00:00:00Z"),
        ("end", f"{end_session.isoformat()}T23:59:59.999999Z"),
        ("limit", str(_ALPACA_LIMIT)),
        ("adjustment", adjustment),
        ("asof", _ALPACA_ASOF),
        ("feed", _ALPACA_FEED),
        ("currency", _ALPACA_CURRENCY),
        ("sort", _ALPACA_SORT),
    ]
    if page_token is not None:
        params.append(("page_token", page_token))
    query = "&".join(f"{k}={quote(v, safe=':-TZ.')}" for k, v in params)
    return f"/v2/stocks/bars?{query}"


def _parse_json_price(value: object, field_name: str) -> Decimal:
    if type(value) is Decimal:
        parsed = value
    elif type(value) is int:
        parsed = Decimal(value)
    else:
        raise OperationalMarketInputError(f"{field_name} must be a JSON number")
    _canonical_positive_decimal(parsed, field_name)
    return parsed


def _parse_alpaca_page(
    *,
    symbol: str,
    body: bytes,
    start_session: date,
    end_session: date,
) -> tuple[tuple[OperationalDailyBar, ...], str | None]:
    if type(body) is not bytes or not body or len(body) > _MAX_RESPONSE_BYTES:
        raise OperationalMarketInputError("Alpaca response body size is invalid")
    root = _strict_load_json(body, f"alpaca-page:{symbol}")
    if type(root) is not dict or "bars" not in root:
        raise OperationalMarketInputError("Alpaca response missing bars object")
    allowed_root = {"bars", "next_page_token", "currency"}
    if not set(root) <= allowed_root:
        raise OperationalMarketInputError("Alpaca response contains unexpected fields")
    if "currency" in root and root["currency"] != _ALPACA_CURRENCY:
        raise OperationalMarketInputError("Alpaca response currency must be USD")
    bars_map = root["bars"]
    if type(bars_map) is not dict:
        raise OperationalMarketInputError("Alpaca bars field must be an object")
    if set(bars_map) - {symbol}:
        raise OperationalMarketInputError("Alpaca response returned unexpected symbol")
    raw_bars = bars_map.get(symbol, [])
    if type(raw_bars) is not list:
        raise OperationalMarketInputError("Alpaca symbol bars must be a list")

    next_token = root.get("next_page_token")
    if next_token is not None and (
        type(next_token) is not str
        or not next_token
        or len(next_token) > _MAX_PAGE_TOKEN_LENGTH
    ):
        raise OperationalMarketInputError("invalid next_page_token")

    required_bar = {"t", "o", "h", "l", "c", "v"}
    allowed_bar = required_bar | {"n", "vw"}
    parsed: list[OperationalDailyBar] = []
    for item in raw_bars:
        if (
            type(item) is not dict
            or not required_bar <= set(item)
            or not set(item) <= allowed_bar
        ):
            raise OperationalMarketInputError("Alpaca bar fields invalid")
        ts_raw = item["t"]
        if type(ts_raw) is not str or _PROVIDER_TS_PATTERN.fullmatch(ts_raw) is None:
            raise OperationalMarketInputError("Alpaca bar timestamp format invalid")
        try:
            ts = datetime.fromisoformat(ts_raw[:-1] + "+00:00").astimezone(UTC)
        except ValueError as exc:
            raise OperationalMarketInputError("Alpaca bar timestamp invalid") from exc
        bar_date = ts.astimezone(_NEW_YORK).date()
        if bar_date > end_session:
            raise OperationalMarketInputError(
                f"future or post-valuation bar rejected for {symbol}: "
                f"{bar_date.isoformat()}"
            )
        if bar_date < start_session:
            raise OperationalMarketInputError(
                f"pre-window bar rejected for {symbol}: {bar_date.isoformat()}"
            )
        volume = item["v"]
        if type(volume) is not int or not 0 <= volume <= _MAX_VOLUME:
            raise OperationalMarketInputError("Alpaca bar volume invalid")
        if "n" in item and (
            type(item["n"]) is not int or not 0 <= item["n"] <= _MAX_VOLUME
        ):
            raise OperationalMarketInputError("Alpaca bar trade count invalid")
        if "vw" in item:
            _parse_json_price(item["vw"], "vw")
        parsed.append(
            OperationalDailyBar(
                symbol=symbol,
                session_date=bar_date,
                timestamp=ts,
                open=_parse_json_price(item["o"], "open"),
                high=_parse_json_price(item["h"], "high"),
                low=_parse_json_price(item["l"], "low"),
                close=_parse_json_price(item["c"], "close"),
                volume=volume,
            )
        )
    return tuple(parsed), next_token


def _execute_authenticated_request(
    transport: AlpacaHistoricalBarsTransport,
    http_req: AlpacaHistoricalBarsRequest,
    secrets: ScopedAlpacaSecrets,
) -> AlpacaHttpResponse:
    captured_error: list[Exception] = []

    def _consume(api_key_id: str, api_secret_key: str) -> AlpacaHttpResponse | None:
        try:
            return transport.execute(
                http_req,
                api_key_id=api_key_id,
                api_secret_key=api_secret_key,
            )
        except (AlpacaHttpStatusError, AlpacaTransportError) as exc:
            captured_error.append(exc)
            return None

    response = secrets.use(_consume)
    if captured_error:
        err = captured_error[0]
        if isinstance(err, AlpacaHttpStatusError):
            raise OperationalMarketInputError(
                f"Alpaca HTTP error status={err.status}"
            ) from None
        raise OperationalMarketInputError(
            f"Alpaca HTTPS transport failed: {err}"
        ) from None
    if type(response) is not AlpacaHttpResponse:
        raise OperationalMarketInputError("transport returned non-AlpacaHttpResponse")
    return response


def _fetch_symbol_series(
    *,
    symbol: str,
    price_basis: str,
    adjustment: str,
    expected_sessions: tuple[date, ...],
    transport: AlpacaHistoricalBarsTransport,
    secrets: ScopedAlpacaSecrets,
    counters: dict[str, int],
    partial_receipts: list[OperationalPageReceipt],
) -> OperationalSymbolSeries:
    start_session = expected_sessions[0]
    end_session = expected_sessions[-1]
    all_bars: list[OperationalDailyBar] = []
    seen_tokens: set[str] = set()
    page_token: str | None = None

    for page_index in range(1, _MAX_PAGES_PER_SYMBOL + 1):
        target = _build_alpaca_target(
            symbol=symbol,
            start_session=start_session,
            end_session=end_session,
            adjustment=adjustment,
            page_token=page_token,
        )
        http_req = AlpacaHistoricalBarsRequest(
            method="GET",
            host=ALPACA_DATA_HOST,
            target=target,
            public_headers=(("Accept", "application/json"),),
        )
        counters["attempted"] += 1
        response = _execute_authenticated_request(transport, http_req, secrets)
        if response.body_byte_length > _MAX_RESPONSE_BYTES or (
            len(response.body) > _MAX_RESPONSE_BYTES
        ):
            raise OperationalMarketInputError("Alpaca response exceeds 4 MiB cap")
        if response.body_byte_length != len(response.body):
            raise OperationalMarketInputError("response body_byte_length mismatch")
        if response.body_sha256 != hashlib.sha256(response.body).hexdigest():
            raise OperationalMarketInputError("response body_sha256 mismatch")

        page_bars, next_token = _parse_alpaca_page(
            symbol=symbol,
            body=response.body,
            start_session=start_session,
            end_session=end_session,
        )
        counters["completed"] += 1
        all_bars.extend(page_bars)
        receipt = OperationalPageReceipt(
            basis=price_basis,
            adjustment=adjustment,
            symbol=symbol,
            page_index=page_index,
            request_target=target,
            http_status=response.status,
            request_id=response.request_id,
            media_type=response.media_type,
            body_byte_length=response.body_byte_length,
            body_sha256=response.body_sha256,
            bar_count=len(page_bars),
            has_next_page=next_token is not None,
        )
        partial_receipts.append(receipt)
        if next_token is None:
            break
        if next_token in seen_tokens:
            raise OperationalMarketInputError(
                f"pagination cycle detected for {symbol} ({adjustment})"
            )
        seen_tokens.add(next_token)
        page_token = next_token
    else:
        raise OperationalMarketInputError(
            f"pagination exceeded {_MAX_PAGES_PER_SYMBOL} pages for {symbol}"
        )

    observed_dates = tuple(bar.session_date for bar in all_bars)
    if observed_dates != expected_sessions:
        raise OperationalMarketInputError(
            f"exact NYSE session coverage mismatch for {symbol} ({adjustment}): "
            f"got {len(observed_dates)} sessions, expected {len(expected_sessions)}"
        )
    return OperationalSymbolSeries(
        symbol=symbol,
        price_basis=price_basis,
        bars=tuple(all_bars),
    )


def _serialize_dataset(
    *,
    price_basis: str,
    adjustment: str,
    dataset_identity: str,
    start_session: date,
    end_session: date,
    series: tuple[OperationalSymbolSeries, ...],
    universe: tuple[str, ...] | None = None,
) -> bytes:
    active_universe = (
        tuple(item.symbol for item in series) if universe is None else universe
    )
    if tuple(item.symbol for item in series) != active_universe:
        raise OperationalMarketInputError("dataset series universe mismatch")
    payload: dict[str, object] = {
        "schema": OPERATIONAL_DATASET_SCHEMA,
        "dataset_identity": dataset_identity,
        "price_basis": price_basis,
        "adjustment": adjustment,
        "universe": list(active_universe),
        "start_session": start_session.isoformat(),
        "end_session": end_session.isoformat(),
        "series": [
            {
                "symbol": item.symbol,
                "bars": [bar.to_dict() for bar in item.bars],
            }
            for item in series
        ],
    }
    return _canonical_json(payload)


def _deserialize_dataset(
    raw_bytes: bytes,
    *,
    expected_price_basis: str,
    expected_adjustment: str,
    expected_sessions: tuple[date, ...],
    label: str,
    expected_universe: tuple[str, ...] = OPERATIONAL_UNIVERSE,
) -> tuple[str, tuple[OperationalSymbolSeries, ...]]:
    root = _strict_load_json(raw_bytes, label)
    if type(root) is not dict:
        raise OperationalMarketInputError(f"{label} root must be an object")
    raw_universe = root.get("universe")
    if (
        root.get("schema") != OPERATIONAL_DATASET_SCHEMA
        or root.get("price_basis") != expected_price_basis
        or root.get("adjustment") != expected_adjustment
        or type(raw_universe) is not list
        or tuple(raw_universe) != expected_universe
        or root.get("start_session") != expected_sessions[0].isoformat()
        or root.get("end_session") != expected_sessions[-1].isoformat()
    ):
        raise OperationalMarketInputError(f"{label} metadata mismatch")
    raw_series = root.get("series")
    if type(raw_series) is not list or len(raw_series) != len(expected_universe):
        raise OperationalMarketInputError(f"{label} series count mismatch")
    parsed_series: list[OperationalSymbolSeries] = []
    for idx, entry in enumerate(raw_series):
        if type(entry) is not dict:
            raise OperationalMarketInputError(f"{label} series entry must be an object")
        symbol = entry.get("symbol")
        if symbol != expected_universe[idx]:
            raise OperationalMarketInputError(f"{label} symbol ordering mismatch")
        raw_bars = entry.get("bars")
        if type(raw_bars) is not list:
            raise OperationalMarketInputError(f"{label} bars must be a list")
        bars: list[OperationalDailyBar] = []
        for raw_bar in raw_bars:
            if type(raw_bar) is not dict:
                raise OperationalMarketInputError(f"{label} bar must be an object")
            ts_text = raw_bar.get("t")
            d_text = raw_bar.get("d")
            if type(ts_text) is not str or not ts_text.endswith("Z"):
                raise OperationalMarketInputError(f"{label} bar timestamp invalid")
            if type(d_text) is not str:
                raise OperationalMarketInputError(f"{label} bar date invalid")
            try:
                ts = datetime.fromisoformat(ts_text[:-1] + "+00:00").astimezone(UTC)
                sess_date = date.fromisoformat(d_text)
                o = Decimal(str(raw_bar["o"]))
                h = Decimal(str(raw_bar["h"]))
                lo = Decimal(str(raw_bar["l"]))
                c = Decimal(str(raw_bar["c"]))
            except (KeyError, ValueError, InvalidOperation) as exc:
                raise OperationalMarketInputError(f"{label} bar parse failed") from exc
            vol = raw_bar.get("v")
            bars.append(
                OperationalDailyBar(
                    symbol=symbol,
                    session_date=sess_date,
                    timestamp=ts,
                    open=o,
                    high=h,
                    low=lo,
                    close=c,
                    volume=vol,
                )
            )
        series_obj = OperationalSymbolSeries(
            symbol=symbol,
            price_basis=expected_price_basis,
            bars=tuple(bars),
        )
        if tuple(b.session_date for b in series_obj.bars) != expected_sessions:
            raise OperationalMarketInputError(
                f"{label} session coverage mismatch for {symbol}"
            )
        parsed_series.append(series_obj)
    series_tuple = tuple(parsed_series)
    recomputed = _derive_dataset_identity(expected_price_basis, series_tuple)
    if root.get("dataset_identity") != recomputed:
        raise OperationalMarketInputError(f"{label} dataset_identity mismatch")
    return recomputed, series_tuple


def _write_terminal_outcome(
    output_dir: Path,
    *,
    valuation_session: date,
    signal_date: date,
    as_of_utc: datetime,
    status: str,
    reason: str,
    requests_attempted: int,
    requests_completed: int,
    partial_receipts: list[OperationalPageReceipt],
    admitted: bool,
) -> Path:
    outcome_path = output_dir / "acquisition-outcome.json"
    if outcome_path.exists():
        return outcome_path
    _write_bytes_once(
        outcome_path,
        _canonical_json(
            {
                "schema": OPERATIONAL_OUTCOME_SCHEMA,
                "valuation_session": valuation_session.isoformat(),
                "signal_date": signal_date.isoformat(),
                "as_of_utc": as_of_utc.isoformat(),
                "status": status,
                "reason": reason,
                "requests_attempted": requests_attempted,
                "requests_completed": requests_completed,
                "partial_receipt_count": len(partial_receipts),
                "partial_receipts": [r.to_dict() for r in partial_receipts],
                "admitted": admitted,
                "live_trading_approved": False,
                "raw_responses_retained": False,
                "raw_response_custody": RAW_RESPONSE_CUSTODY_POLICY,
                "retry_policy": "NO_AUTOMATIC_RETRY",
            }
        ),
    )
    return outcome_path


def acquire_operational_dual_basis_market_inputs(
    *,
    output_dir: Path,
    valuation_session: date,
    as_of_utc: datetime,
    owner_consent: bool,
    agreement_acknowledged: bool,
    universe: Sequence[str] | None = None,
    secrets_factory: Callable[
        [], ScopedAlpacaSecrets
    ] = read_current_product_alpaca_secrets,
    transport_factory: Callable[
        [], AlpacaHistoricalBarsTransport
    ] = StdlibAlpacaHistoricalBarsTransport,
    calendar: NYSEMarketCalendar | None = None,
) -> dict[str, object]:
    """Acquire create-once dual-basis Alpaca daily bars for shadow previews.

    Reserves `output_dir` and writes `acquisition-request.json` BEFORE reading
    credentials or invoking transport. Always closes `ScopedAlpacaSecrets` in
    `finally` (including on `KeyboardInterrupt`).
    """
    if owner_consent is not True or agreement_acknowledged is not True:
        raise OperationalMarketInputError(
            "explicit owner_consent=True and agreement_acknowledged=True required"
        )
    if not isinstance(output_dir, Path):
        raise OperationalMarketInputError("output_dir must be a Path")
    active_universe = validate_operational_universe(universe)
    if output_dir.exists() or output_dir.is_symlink():
        raise OperationalMarketInputError(
            f"output_dir must not already exist (create-once): {output_dir}"
        )

    scope = resolve_operational_market_input_scope(
        valuation_session=valuation_session,
        as_of_utc=as_of_utc,
        calendar=calendar,
    )

    # Reserve create-once directory and request scope BEFORE credentials or network.
    output_dir.mkdir(parents=True, exist_ok=False)
    request_path = output_dir / "acquisition-request.json"
    _write_bytes_once(
        request_path,
        _canonical_json(
            {
                "schema": OPERATIONAL_REQUEST_SCHEMA,
                "provider_origin": f"https://{ALPACA_DATA_HOST}",
                "endpoint_path": "/v2/stocks/bars",
                "http_method": "GET",
                "universe": list(active_universe),
                "signal_price_basis": OPERATIONAL_SIGNAL_PRICE_BASIS,
                "execution_price_basis": OPERATIONAL_EXECUTION_PRICE_BASIS,
                "signal_adjustment": _SIGNAL_ADJUSTMENT,
                "execution_adjustment": _EXECUTION_ADJUSTMENT,
                "timeframe": _ALPACA_TIMEFRAME,
                "limit": _ALPACA_LIMIT,
                "feed": _ALPACA_FEED,
                "currency": _ALPACA_CURRENCY,
                "asof": _ALPACA_ASOF,
                "sort": _ALPACA_SORT,
                "valuation_session": scope.valuation_session.isoformat(),
                "signal_date": scope.signal_date.isoformat(),
                "signal_start_session": scope.signal_start_session.isoformat(),
                "as_of_utc": scope.as_of_utc.isoformat(),
                "expected_signal_sessions_per_symbol": len(
                    scope.expected_signal_sessions
                ),
                "expected_execution_sessions_per_symbol": len(
                    scope.expected_execution_sessions
                ),
                "capture_vintage": CAPTURE_VINTAGE,
                "corporate_actions_included": False,
                "raw_responses_retained": False,
                "raw_response_custody": RAW_RESPONSE_CUSTODY_POLICY,
                "retry_policy": "NO_AUTOMATIC_RETRY",
                "live_trading_approved": False,
            }
        ),
    )

    counters = {"attempted": 0, "completed": 0}
    partial_receipts: list[OperationalPageReceipt] = []
    signal_series: list[OperationalSymbolSeries] = []
    execution_series: list[OperationalSymbolSeries] = []
    secrets: ScopedAlpacaSecrets | None = None
    try:
        transport = transport_factory()
        secrets = secrets_factory()
        with secrets:
            for symbol in active_universe:
                signal_series.append(
                    _fetch_symbol_series(
                        symbol=symbol,
                        price_basis=OPERATIONAL_SIGNAL_PRICE_BASIS,
                        adjustment=_SIGNAL_ADJUSTMENT,
                        expected_sessions=scope.expected_signal_sessions,
                        transport=transport,
                        secrets=secrets,
                        counters=counters,
                        partial_receipts=partial_receipts,
                    )
                )
            for symbol in active_universe:
                execution_series.append(
                    _fetch_symbol_series(
                        symbol=symbol,
                        price_basis=OPERATIONAL_EXECUTION_PRICE_BASIS,
                        adjustment=_EXECUTION_ADJUSTMENT,
                        expected_sessions=scope.expected_execution_sessions,
                        transport=transport,
                        secrets=secrets,
                        counters=counters,
                        partial_receipts=partial_receipts,
                    )
                )
    except KeyboardInterrupt:
        _write_terminal_outcome(
            output_dir,
            valuation_session=scope.valuation_session,
            signal_date=scope.signal_date,
            as_of_utc=scope.as_of_utc,
            status="CANCELLED_AMBIGUOUS",
            reason="OWNER_CANCELLED_DURING_ACQUISITION",
            requests_attempted=counters["attempted"],
            requests_completed=counters["completed"],
            partial_receipts=partial_receipts,
            admitted=False,
        )
        raise
    except AlpacaCredentialReadError:
        _write_terminal_outcome(
            output_dir,
            valuation_session=scope.valuation_session,
            signal_date=scope.signal_date,
            as_of_utc=scope.as_of_utc,
            status="FAILED",
            reason="CREDENTIAL_ACCESS_FAILED",
            requests_attempted=counters["attempted"],
            requests_completed=counters["completed"],
            partial_receipts=partial_receipts,
            admitted=False,
        )
        raise OperationalMarketInputError("Alpaca credential access failed") from None
    except Exception as exc:
        _write_terminal_outcome(
            output_dir,
            valuation_session=scope.valuation_session,
            signal_date=scope.signal_date,
            as_of_utc=scope.as_of_utc,
            status="FAILED",
            reason=type(exc).__name__,
            requests_attempted=counters["attempted"],
            requests_completed=counters["completed"],
            partial_receipts=partial_receipts,
            admitted=False,
        )
        if isinstance(exc, OperationalMarketInputError):
            raise
        raise OperationalMarketInputError(str(exc)) from None
    finally:
        if secrets is not None:
            secrets.close()

    signal_tuple = tuple(signal_series)
    execution_tuple = tuple(execution_series)
    signal_dataset_identity = _derive_dataset_identity(
        OPERATIONAL_SIGNAL_PRICE_BASIS, signal_tuple
    )
    execution_dataset_identity = _derive_dataset_identity(
        OPERATIONAL_EXECUTION_PRICE_BASIS, execution_tuple
    )

    signal_bytes = _serialize_dataset(
        price_basis=OPERATIONAL_SIGNAL_PRICE_BASIS,
        adjustment=_SIGNAL_ADJUSTMENT,
        dataset_identity=signal_dataset_identity,
        start_session=scope.signal_start_session,
        end_session=scope.valuation_session,
        series=signal_tuple,
        universe=active_universe,
    )
    execution_bytes = _serialize_dataset(
        price_basis=OPERATIONAL_EXECUTION_PRICE_BASIS,
        adjustment=_EXECUTION_ADJUSTMENT,
        dataset_identity=execution_dataset_identity,
        start_session=scope.valuation_session,
        end_session=scope.valuation_session,
        series=execution_tuple,
        universe=active_universe,
    )
    signal_dataset_sha256 = hashlib.sha256(signal_bytes).hexdigest()
    execution_dataset_sha256 = hashlib.sha256(execution_bytes).hexdigest()

    manifest_material: dict[str, object] = {
        "schema": OPERATIONAL_MARKET_INPUTS_SCHEMA,
        "provider_origin": f"https://{ALPACA_DATA_HOST}",
        "endpoint_path": "/v2/stocks/bars",
        "http_method": "GET",
        "transport_security": "HTTPS_STANDARD_CERT_VERIFICATION",
        "authenticated_request": True,
        "credential_boundary": "AITradingBot/MarketData/Alpaca/v3",
        "agreement_acknowledged": True,
        "provider_signature_claimed": False,
        "raw_responses_retained": False,
        "raw_response_custody": RAW_RESPONSE_CUSTODY_POLICY,
        "local_integrity_limitation": LOCAL_INTEGRITY_LIMITATION,
        "capture_vintage": CAPTURE_VINTAGE,
        "corporate_actions_included": False,
        "live_trading_approved": False,
        "universe": list(active_universe),
        "signal_price_basis": OPERATIONAL_SIGNAL_PRICE_BASIS,
        "execution_price_basis": OPERATIONAL_EXECUTION_PRICE_BASIS,
        "signal_adjustment": _SIGNAL_ADJUSTMENT,
        "execution_adjustment": _EXECUTION_ADJUSTMENT,
        "timeframe": _ALPACA_TIMEFRAME,
        "limit": _ALPACA_LIMIT,
        "feed": _ALPACA_FEED,
        "currency": _ALPACA_CURRENCY,
        "asof": _ALPACA_ASOF,
        "sort": _ALPACA_SORT,
        "valuation_session": scope.valuation_session.isoformat(),
        "signal_date": scope.signal_date.isoformat(),
        "signal_start_session": scope.signal_start_session.isoformat(),
        "as_of_utc": scope.as_of_utc.isoformat(),
        "signal_sessions_per_symbol": len(scope.expected_signal_sessions),
        "execution_sessions_per_symbol": len(scope.expected_execution_sessions),
        "signal_dataset_file": "signal-dataset.json",
        "signal_dataset_identity": signal_dataset_identity,
        "signal_dataset_sha256": signal_dataset_sha256,
        "signal_dataset_byte_length": len(signal_bytes),
        "execution_dataset_file": "execution-dataset.json",
        "execution_dataset_identity": execution_dataset_identity,
        "execution_dataset_sha256": execution_dataset_sha256,
        "execution_dataset_byte_length": len(execution_bytes),
        "requests_attempted": counters["attempted"],
        "requests_completed": counters["completed"],
        "total_pages": len(partial_receipts),
        "page_receipts": [r.to_dict() for r in partial_receipts],
    }
    manifest_identity = _derive_uuid5("manifest", manifest_material)
    packet_identity = _derive_packet_identity(
        scope=scope,
        manifest_identity=manifest_identity,
        signal_dataset_identity=signal_dataset_identity,
        execution_dataset_identity=execution_dataset_identity,
        universe=active_universe,
    )
    manifest_payload = {
        **manifest_material,
        "manifest_identity": manifest_identity,
        "packet_identity": packet_identity,
    }
    manifest_bytes = _canonical_json(manifest_payload)

    signal_dataset_path = output_dir / "signal-dataset.json"
    execution_dataset_path = output_dir / "execution-dataset.json"
    manifest_path = output_dir / "operational-market-inputs-manifest.json"
    _write_bytes_once(signal_dataset_path, signal_bytes)
    _write_bytes_once(execution_dataset_path, execution_bytes)
    manifest_sha256 = _write_bytes_once(manifest_path, manifest_bytes)
    outcome_path = _write_terminal_outcome(
        output_dir,
        valuation_session=scope.valuation_session,
        signal_date=scope.signal_date,
        as_of_utc=scope.as_of_utc,
        status="COMPLETED",
        reason="ACQUISITION_COMPLETE_PENDING_SHADOW_ADMISSION",
        requests_attempted=counters["attempted"],
        requests_completed=counters["completed"],
        partial_receipts=partial_receipts,
        admitted=False,
    )
    return {
        "schema": OPERATIONAL_MARKET_INPUTS_SCHEMA,
        "output_dir": str(output_dir),
        "request_file": str(request_path),
        "outcome_file": str(outcome_path),
        "signal_dataset_file": str(signal_dataset_path),
        "execution_dataset_file": str(execution_dataset_path),
        "manifest_file": str(manifest_path),
        "universe": list(active_universe),
        "valuation_session": scope.valuation_session.isoformat(),
        "signal_date": scope.signal_date.isoformat(),
        "signal_start_session": scope.signal_start_session.isoformat(),
        "as_of_utc": scope.as_of_utc.isoformat(),
        "signal_sessions_per_symbol": len(scope.expected_signal_sessions),
        "execution_sessions_per_symbol": len(scope.expected_execution_sessions),
        "signal_dataset_identity": signal_dataset_identity,
        "signal_dataset_sha256": signal_dataset_sha256,
        "execution_dataset_identity": execution_dataset_identity,
        "execution_dataset_sha256": execution_dataset_sha256,
        "manifest_identity": manifest_identity,
        "manifest_sha256": manifest_sha256,
        "packet_identity": packet_identity,
        "requests_attempted": counters["attempted"],
        "requests_completed": counters["completed"],
        "total_pages": len(partial_receipts),
        "raw_responses_retained": False,
        "provider_signature_claimed": False,
        "capture_vintage": CAPTURE_VINTAGE,
        "corporate_actions_included": False,
        "admitted": False,
        "live_trading_approved": False,
    }


def _validate_manifest_receipts(
    receipts: object,
    *,
    expected_signal_count: int,
    expected_execution_count: int,
    expected_total_pages: object,
    expected_universe: tuple[str, ...] = OPERATIONAL_UNIVERSE,
) -> None:
    if (
        type(receipts) is not list
        or type(expected_total_pages) is not int
        or len(receipts) != expected_total_pages
        or len(receipts) < len(expected_universe) * 2
    ):
        raise OperationalMarketInputError("manifest page_receipts count invalid")

    parsed: list[OperationalPageReceipt] = []
    for item in receipts:
        if type(item) is not dict:
            raise OperationalMarketInputError("page receipt entry must be an object")
        try:
            receipt = OperationalPageReceipt(
                basis=item["basis"],
                adjustment=item["adjustment"],
                symbol=item["symbol"],
                page_index=item["page_index"],
                request_target=item["request_target"],
                http_status=item["http_status"],
                request_id=item["request_id"],
                media_type=item["media_type"],
                body_byte_length=item["body_byte_length"],
                body_sha256=item["body_sha256"],
                bar_count=item["bar_count"],
                has_next_page=item["has_next_page"],
            )
        except (KeyError, TypeError) as exc:
            raise OperationalMarketInputError("malformed page receipt") from exc
        if (
            f"adjustment={receipt.adjustment}" not in receipt.request_target
            or f"feed={_ALPACA_FEED}" not in receipt.request_target
            or f"currency={_ALPACA_CURRENCY}" not in receipt.request_target
            or f"asof={_ALPACA_ASOF}" not in receipt.request_target
            or f"sort={_ALPACA_SORT}" not in receipt.request_target
            or f"timeframe={_ALPACA_TIMEFRAME}" not in receipt.request_target
        ):
            raise OperationalMarketInputError(
                "page receipt request_target violates pinned query contract"
            )
        parsed.append(receipt)

    def _verify_basis_group(
        group: list[OperationalPageReceipt], expected_bars: int
    ) -> None:
        by_symbol_order: list[str] = []
        counts: dict[str, int] = {}
        next_expected_page: dict[str, int] = {}
        closed: set[str] = set()
        for receipt in group:
            sym = receipt.symbol
            if sym in closed:
                raise OperationalMarketInputError(
                    f"extra receipt after final page for {sym}"
                )
            if sym not in next_expected_page:
                by_symbol_order.append(sym)
                next_expected_page[sym] = 1
                counts[sym] = 0
            if receipt.page_index != next_expected_page[sym]:
                raise OperationalMarketInputError(
                    f"non-contiguous page_index for {sym}"
                )
            next_expected_page[sym] += 1
            counts[sym] += receipt.bar_count
            if not receipt.has_next_page:
                closed.add(sym)
        if tuple(by_symbol_order) != expected_universe:
            raise OperationalMarketInputError(
                "page receipts do not cover expected universe in exact order"
            )
        if closed != set(expected_universe):
            raise OperationalMarketInputError("incomplete pagination in page receipts")
        for sym in expected_universe:
            if counts[sym] != expected_bars:
                raise OperationalMarketInputError(
                    f"receipt bar_count mismatch for {sym}"
                )

    signal_receipts = [r for r in parsed if r.basis == OPERATIONAL_SIGNAL_PRICE_BASIS]
    execution_receipts = [
        r for r in parsed if r.basis == OPERATIONAL_EXECUTION_PRICE_BASIS
    ]
    if signal_receipts + execution_receipts != parsed:
        raise OperationalMarketInputError(
            "page receipts must list signal basis before execution basis"
        )
    _verify_basis_group(signal_receipts, expected_signal_count)
    _verify_basis_group(execution_receipts, expected_execution_count)


def _check_freshness(
    *,
    valuation_session: date,
    as_of_utc: datetime,
    max_age_sessions: int,
    calendar: NYSEMarketCalendar,
) -> None:
    as_of_ny_date = as_of_utc.astimezone(_NEW_YORK).date()
    try:
        if calendar.is_trading_session(_ny_noon_utc(as_of_ny_date)) and (
            as_of_utc >= _session_close_utc(as_of_ny_date, calendar)
        ):
            latest_completed = as_of_ny_date
        else:
            latest_completed = calendar.previous_session(
                _ny_noon_utc(as_of_ny_date)
            ).session_date
    except (CalendarDateOutOfRangeError, InvalidCalendarInputError) as exc:
        raise OperationalMarketInputError(str(exc)) from exc

    elapsed = 0
    cursor = valuation_session
    while cursor < latest_completed:
        try:
            cursor = calendar.next_session(_ny_noon_utc(cursor)).session_date
        except (CalendarDateOutOfRangeError, InvalidCalendarInputError) as exc:
            raise OperationalMarketInputError(str(exc)) from exc
        elapsed += 1
        if elapsed > max_age_sessions:
            raise OperationalMarketInputError(
                f"operational market inputs are stale: valuation_session "
                f"{valuation_session.isoformat()} is more than {max_age_sessions} "
                f"completed NYSE session(s) behind {latest_completed.isoformat()}"
            )


def admit_operational_market_input_packet(
    packet_dir: Path,
    *,
    as_of_utc: datetime,
    max_age_sessions: int = 1,
    calendar: NYSEMarketCalendar | None = None,
    expected_universe: Sequence[str] | None = None,
    allow_custom_universe: bool = False,
) -> tuple[OperationalMarketInputAdmission, OperationalDualBasisPacket]:
    """Offline-verify and admit an on-disk dual-basis packet for shadow previews."""
    if not isinstance(packet_dir, Path):
        raise OperationalMarketInputError("packet_dir must be a Path")
    as_of = _require_utc(as_of_utc, "as_of_utc")
    if type(max_age_sessions) is not int or max_age_sessions < 0:
        raise OperationalMarketInputError("max_age_sessions must be an int >= 0")
    if type(allow_custom_universe) is not bool:
        raise OperationalMarketInputError("allow_custom_universe must be a bool")
    resolved_expected_universe = (
        validate_operational_universe(expected_universe)
        if expected_universe is not None
        else None
    )
    cal = NYSEMarketCalendar() if calendar is None else calendar
    if not isinstance(cal, NYSEMarketCalendar):
        raise OperationalMarketInputError("calendar must be NYSEMarketCalendar or None")

    request_file = packet_dir / "acquisition-request.json"
    outcome_file = packet_dir / "acquisition-outcome.json"
    manifest_file = packet_dir / "operational-market-inputs-manifest.json"
    signal_file = packet_dir / "signal-dataset.json"
    execution_file = packet_dir / "execution-dataset.json"
    for required in (outcome_file, manifest_file, signal_file, execution_file):
        if not required.is_file():
            raise OperationalMarketInputError(
                f"missing required packet file: {required.name}"
            )

    outcome = _strict_load_json(outcome_file.read_bytes(), "acquisition-outcome.json")
    if (
        type(outcome) is not dict
        or outcome.get("schema") != OPERATIONAL_OUTCOME_SCHEMA
        or outcome.get("status") != "COMPLETED"
        or outcome.get("raw_responses_retained") is not False
        or outcome.get("live_trading_approved") is not False
    ):
        raise OperationalMarketInputError(
            "acquisition-outcome.json must have status COMPLETED"
        )

    manifest_raw_bytes = manifest_file.read_bytes()
    manifest_sha256 = hashlib.sha256(manifest_raw_bytes).hexdigest()
    manifest = _strict_load_json(
        manifest_raw_bytes, "operational-market-inputs-manifest.json"
    )
    if (
        type(manifest) is not dict
        or manifest.get("schema") != OPERATIONAL_MARKET_INPUTS_SCHEMA
        or manifest.get("provider_origin") != f"https://{ALPACA_DATA_HOST}"
        or manifest.get("endpoint_path") != "/v2/stocks/bars"
        or manifest.get("http_method") != "GET"
        or manifest.get("transport_security") != "HTTPS_STANDARD_CERT_VERIFICATION"
        or manifest.get("authenticated_request") is not True
        or manifest.get("agreement_acknowledged") is not True
        or manifest.get("provider_signature_claimed") is not False
        or manifest.get("raw_responses_retained") is not False
        or manifest.get("raw_response_custody") != RAW_RESPONSE_CUSTODY_POLICY
        or manifest.get("capture_vintage") != CAPTURE_VINTAGE
        or manifest.get("corporate_actions_included") is not False
        or manifest.get("live_trading_approved") is not False
        or manifest.get("signal_price_basis") != OPERATIONAL_SIGNAL_PRICE_BASIS
        or manifest.get("execution_price_basis") != OPERATIONAL_EXECUTION_PRICE_BASIS
        or manifest.get("signal_adjustment") != _SIGNAL_ADJUSTMENT
        or manifest.get("execution_adjustment") != _EXECUTION_ADJUSTMENT
        or manifest.get("timeframe") != _ALPACA_TIMEFRAME
        or manifest.get("limit") != _ALPACA_LIMIT
        or manifest.get("feed") != _ALPACA_FEED
        or manifest.get("currency") != _ALPACA_CURRENCY
        or manifest.get("asof") != _ALPACA_ASOF
        or manifest.get("sort") != _ALPACA_SORT
        or manifest.get("signal_dataset_file") != "signal-dataset.json"
        or manifest.get("execution_dataset_file") != "execution-dataset.json"
    ):
        raise OperationalMarketInputError("operational market-inputs manifest rejected")

    raw_manifest_universe = manifest.get("universe")
    if type(raw_manifest_universe) is not list:
        raise OperationalMarketInputError("manifest universe must be a list")
    if resolved_expected_universe is not None:
        if tuple(raw_manifest_universe) != resolved_expected_universe:
            raise OperationalMarketInputError(
                "manifest universe does not match expected_universe"
            )
        active_universe = resolved_expected_universe
    elif allow_custom_universe:
        active_universe = validate_operational_universe(raw_manifest_universe)
        if tuple(raw_manifest_universe) != active_universe:
            raise OperationalMarketInputError(
                "manifest universe must contain normalized uppercase symbols"
            )
    else:
        if tuple(raw_manifest_universe) != OPERATIONAL_UNIVERSE:
            raise OperationalMarketInputError(
                "manifest universe must match default OPERATIONAL_UNIVERSE"
            )
        active_universe = OPERATIONAL_UNIVERSE

    declared_manifest_id = manifest.get("manifest_identity")
    declared_packet_id = manifest.get("packet_identity")
    manifest_material = {
        k: v
        for k, v in manifest.items()
        if k not in ("manifest_identity", "packet_identity")
    }
    expected_manifest_id = _derive_uuid5("manifest", manifest_material)
    if declared_manifest_id != expected_manifest_id:
        raise OperationalMarketInputError("manifest_identity mismatch")

    try:
        valuation_session = date.fromisoformat(str(manifest.get("valuation_session")))
        declared_signal_date = date.fromisoformat(str(manifest.get("signal_date")))
        declared_start = date.fromisoformat(str(manifest.get("signal_start_session")))
    except ValueError as exc:
        raise OperationalMarketInputError("invalid session dates in manifest") from exc

    scope = resolve_operational_market_input_scope(
        valuation_session=valuation_session,
        as_of_utc=as_of,
        calendar=cal,
    )
    if (
        declared_signal_date != scope.signal_date
        or declared_start != scope.signal_start_session
        or manifest.get("signal_sessions_per_symbol")
        != len(scope.expected_signal_sessions)
        or manifest.get("execution_sessions_per_symbol")
        != len(scope.expected_execution_sessions)
    ):
        raise OperationalMarketInputError(
            "manifest session scope disagrees with NYSEMarketCalendar resolution"
        )

    _check_freshness(
        valuation_session=valuation_session,
        as_of_utc=as_of,
        max_age_sessions=max_age_sessions,
        calendar=cal,
    )

    if (
        outcome.get("valuation_session") != valuation_session.isoformat()
        or outcome.get("signal_date") != scope.signal_date.isoformat()
        or outcome.get("requests_attempted") != manifest.get("requests_attempted")
        or outcome.get("requests_completed") != manifest.get("requests_completed")
        or manifest.get("requests_attempted") != manifest.get("requests_completed")
        or outcome.get("partial_receipt_count") != manifest.get("total_pages")
    ):
        raise OperationalMarketInputError(
            "acquisition outcome disagrees with manifest request counts"
        )

    if request_file.exists() or request_file.is_symlink():
        if not request_file.is_file():
            raise OperationalMarketInputError(
                "acquisition-request.json must be a regular file"
            )
        request_doc = _strict_load_json(
            request_file.read_bytes(), "acquisition-request.json"
        )
        if (
            type(request_doc) is not dict
            or request_doc.get("schema") != OPERATIONAL_REQUEST_SCHEMA
            or type(request_doc.get("universe")) is not list
            or tuple(request_doc["universe"]) != active_universe
            or request_doc.get("valuation_session") != valuation_session.isoformat()
            or request_doc.get("signal_date") != scope.signal_date.isoformat()
            or request_doc.get("signal_start_session")
            != scope.signal_start_session.isoformat()
        ):
            raise OperationalMarketInputError(
                "acquisition-request.json disagrees with manifest scope or universe"
            )

    _validate_manifest_receipts(
        manifest.get("page_receipts"),
        expected_signal_count=len(scope.expected_signal_sessions),
        expected_execution_count=len(scope.expected_execution_sessions),
        expected_total_pages=manifest.get("total_pages"),
        expected_universe=active_universe,
    )

    signal_bytes = signal_file.read_bytes()
    signal_sha256 = hashlib.sha256(signal_bytes).hexdigest()
    if signal_sha256 != manifest.get("signal_dataset_sha256") or len(
        signal_bytes
    ) != manifest.get("signal_dataset_byte_length"):
        raise OperationalMarketInputError(
            "signal-dataset.json digest or byte length differs from manifest"
        )
    signal_identity, signal_series = _deserialize_dataset(
        signal_bytes,
        expected_price_basis=OPERATIONAL_SIGNAL_PRICE_BASIS,
        expected_adjustment=_SIGNAL_ADJUSTMENT,
        expected_sessions=scope.expected_signal_sessions,
        label="signal-dataset.json",
        expected_universe=active_universe,
    )
    if signal_identity != manifest.get("signal_dataset_identity"):
        raise OperationalMarketInputError("signal_dataset_identity mismatch")

    execution_bytes = execution_file.read_bytes()
    execution_sha256 = hashlib.sha256(execution_bytes).hexdigest()
    if execution_sha256 != manifest.get("execution_dataset_sha256") or len(
        execution_bytes
    ) != manifest.get("execution_dataset_byte_length"):
        raise OperationalMarketInputError(
            "execution-dataset.json digest or byte length differs from manifest"
        )
    execution_identity, execution_series = _deserialize_dataset(
        execution_bytes,
        expected_price_basis=OPERATIONAL_EXECUTION_PRICE_BASIS,
        expected_adjustment=_EXECUTION_ADJUSTMENT,
        expected_sessions=scope.expected_execution_sessions,
        label="execution-dataset.json",
        expected_universe=active_universe,
    )
    if execution_identity != manifest.get("execution_dataset_identity"):
        raise OperationalMarketInputError("execution_dataset_identity mismatch")

    expected_packet_id = _derive_packet_identity(
        scope=scope,
        manifest_identity=expected_manifest_id,
        signal_dataset_identity=signal_identity,
        execution_dataset_identity=execution_identity,
        universe=active_universe,
    )
    if declared_packet_id != expected_packet_id:
        raise OperationalMarketInputError("packet_identity mismatch")

    packet = OperationalDualBasisPacket(
        packet_identity=expected_packet_id,
        manifest_identity=expected_manifest_id,
        scope=scope,
        signal_bars=signal_series,
        execution_bars=execution_series,
        signal_dataset_identity=signal_identity,
        signal_dataset_sha256=signal_sha256,
        execution_dataset_identity=execution_identity,
        execution_dataset_sha256=execution_sha256,
        manifest_sha256=manifest_sha256,
    )
    admission = OperationalMarketInputAdmission(
        shadow_market_inputs_admitted=True,
        live_trading_approved=False,
        provider_signature_claimed=False,
        capture_vintage=CAPTURE_VINTAGE,
        corporate_actions_included=False,
        valuation_session=scope.valuation_session,
        signal_date=scope.signal_date,
        as_of_utc=as_of,
        signal_dataset_identity=signal_identity,
        signal_dataset_sha256=signal_sha256,
        execution_dataset_identity=execution_identity,
        execution_dataset_sha256=execution_sha256,
        manifest_identity=expected_manifest_id,
        manifest_sha256=manifest_sha256,
        packet_identity=expected_packet_id,
    )
    return admission, packet


def _parse_iso_utc(raw: str) -> datetime:
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise OperationalMarketInputError(f"invalid ISO UTC timestamp: {raw}") from exc
    return _require_utc(parsed, "as_of_utc")


def _parse_cli_universe(raw: str | None) -> tuple[str, ...] | None:
    if raw is None:
        return None
    parts = [part.strip() for part in raw.split(",")]
    return validate_operational_universe(parts)


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Acquire or offline-admit dual-basis operational Alpaca market inputs "
            "for read-only Portfolio Manager shadow previews."
        )
    )
    parser.add_argument("--execute-alpaca-acquisition", action="store_true")
    parser.add_argument("--owner-consent", action="store_true")
    parser.add_argument("--agreement-acknowledged", action="store_true")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument(
        "--valuation-session",
        help=(
            "Target NYSE valuation session ISO date (YYYY-MM-DD), or 'auto' to "
            "resolve the latest UTC-settled NYSE session as of --as-of-utc"
        ),
    )
    parser.add_argument("--admit-dir", type=Path)
    parser.add_argument("--as-of-utc")
    parser.add_argument("--max-age-sessions", type=int, default=1)
    parser.add_argument(
        "--universe",
        help=(
            "Optional comma-separated ticker symbols "
            "(default: 8-ETF OPERATIONAL_UNIVERSE)"
        ),
    )
    parser.add_argument(
        "--allow-custom-universe",
        action="store_true",
        help="Allow admitting a validated non-default universe from packet manifest",
    )
    return parser


def main(
    argv: list[str] | None = None,
    *,
    stream: TextIO | None = None,
    secrets_factory: Callable[
        [], ScopedAlpacaSecrets
    ] = read_current_product_alpaca_secrets,
    transport_factory: Callable[
        [], AlpacaHistoricalBarsTransport
    ] = StdlibAlpacaHistoricalBarsTransport,
    calendar: NYSEMarketCalendar | None = None,
) -> int:
    parser = build_argument_parser()
    args = parser.parse_args(argv)
    out = sys.stdout if stream is None else stream

    if bool(args.execute_alpaca_acquisition) == (args.admit_dir is not None):
        parser.error(
            "specify exactly one of --execute-alpaca-acquisition or --admit-dir"
        )

    try:
        parsed_universe = _parse_cli_universe(args.universe)
    except OperationalMarketInputError as exc:
        parser.error(str(exc))

    if args.execute_alpaca_acquisition:
        if args.allow_custom_universe:
            parser.error("--allow-custom-universe is only valid with --admit-dir")
        if not (
            args.owner_consent
            and args.agreement_acknowledged
            and args.output_dir is not None
            and args.valuation_session
            and args.as_of_utc
        ):
            parser.error(
                "--execute-alpaca-acquisition requires --owner-consent, "
                "--agreement-acknowledged, --output-dir, --valuation-session, "
                "and --as-of-utc"
            )
        try:
            as_of = _parse_iso_utc(args.as_of_utc)
            if args.valuation_session.strip().lower() == "auto":
                valuation = resolve_latest_settled_session(as_of, calendar=calendar)
            else:
                valuation = date.fromisoformat(args.valuation_session)
        except (ValueError, OperationalMarketInputError, TradingWindowError) as exc:
            parser.error(str(exc))
        summary = acquire_operational_dual_basis_market_inputs(
            output_dir=args.output_dir,
            valuation_session=valuation,
            as_of_utc=as_of,
            owner_consent=True,
            agreement_acknowledged=True,
            universe=parsed_universe,
            secrets_factory=secrets_factory,
            transport_factory=transport_factory,
            calendar=calendar,
        )
        print(
            json.dumps(summary, sort_keys=True, ensure_ascii=True),
            file=out,
            flush=True,
        )
        return 0

    if not args.as_of_utc:
        parser.error("--admit-dir requires --as-of-utc")
    try:
        as_of = _parse_iso_utc(args.as_of_utc)
    except OperationalMarketInputError as exc:
        parser.error(str(exc))
    admission, _ = admit_operational_market_input_packet(
        args.admit_dir,
        as_of_utc=as_of,
        max_age_sessions=args.max_age_sessions,
        calendar=calendar,
        expected_universe=parsed_universe,
        allow_custom_universe=args.allow_custom_universe,
    )
    print(
        json.dumps(admission.to_dict(), sort_keys=True, ensure_ascii=True),
        file=out,
        flush=True,
    )
    return 0


__all__ = [
    "CAPTURE_VINTAGE",
    "LOCAL_INTEGRITY_LIMITATION",
    "MAX_OPERATIONAL_UNIVERSE_SIZE",
    "MIN_SIGNAL_SESSIONS",
    "OPERATIONAL_DATASET_SCHEMA",
    "OPERATIONAL_EXECUTION_PRICE_BASIS",
    "OPERATIONAL_MARKET_INPUTS_SCHEMA",
    "OPERATIONAL_OUTCOME_SCHEMA",
    "OPERATIONAL_REQUEST_SCHEMA",
    "OPERATIONAL_SIGNAL_PRICE_BASIS",
    "OPERATIONAL_UNIVERSE",
    "RAW_RESPONSE_CUSTODY_POLICY",
    "OperationalDailyBar",
    "OperationalDualBasisPacket",
    "OperationalMarketInputAdmission",
    "OperationalMarketInputError",
    "OperationalMarketInputScope",
    "OperationalPageReceipt",
    "OperationalSymbolSeries",
    "acquire_operational_dual_basis_market_inputs",
    "admit_operational_market_input_packet",
    "build_argument_parser",
    "main",
    "resolve_operational_market_input_scope",
    "validate_operational_universe",
]


if __name__ == "__main__":
    raise SystemExit(main())
