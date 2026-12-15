"""Architecture 153 frozen 28-symbol hybrid intraday universe and sparse custody.

Defines the immutable 28-instrument hybrid universe (12 liquid sector/factor
ETFs + 16 pre-2016 ultra-liquid large-cap equities), strict chronological stage
firewall (2016-2023 development; 2024-2025 holdout and 2026 extension sealed),
prior-trial accounting (61 carried-forward intraday hypotheses), and content-
addressed gzipped-CSV sparse 1-minute bar custody bound to published XNYS
regular-session schedules (including early closes).

Source-only: performs zero network, credential, provider, or broker calls.
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from typing import Final
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

from trading_bot.domain._validation import normalize_utc
from trading_bot.experiments.arch150_intraday_data import (
    HistoricalIntradaySessionAuthority,
    published_session_authority,
)

ARCH153_ROOT_NAMESPACE: Final[UUID] = uuid5(
    NAMESPACE_URL, "urn:ai-trading-bot:arch153:intraday-hybrid-discovery:v1"
)
ARCH153_UNIVERSE_SCHEMA: Final[str] = "arch153-hybrid-intraday-universe/v1"
ARCH153_CUSTODY_MANIFEST_SCHEMA: Final[str] = "arch153-sparse-intraday-custody/v1"

ARCH153_DEV_START: Final[date] = date(2016, 1, 1)
ARCH153_DEV_END_EXCLUSIVE: Final[date] = date(2024, 1, 1)
ARCH153_HOLDOUT_START: Final[date] = date(2024, 1, 1)
ARCH153_HOLDOUT_END_EXCLUSIVE: Final[date] = date(2026, 1, 1)
ARCH153_EXTENSION_START: Final[date] = date(2026, 1, 1)
ARCH153_EXTENSION_END_EXCLUSIVE: Final[date] = date(2026, 11, 1)

# Carried-forward distinct intraday hypotheses for honest DSR accounting:
# 4 (Arch 148 churn) + 1 (Arch 148 late opening drive) + 24 (Arch 150 G1)
# + 32 (Arch 151 E4) = 61 prior intraday trials.
ARCH153_PRIOR_INTRADAY_TRIALS: Final[int] = 61
ARCH153_PRIOR_TRIAL_BREAKDOWN: Final[tuple[tuple[str, int], ...]] = (
    ("arch148_churn", 4),
    ("arch148_late_opening_drive", 1),
    ("arch150_g1", 24),
    ("arch151_e4", 32),
)

_CSV_HEADER: Final[tuple[str, ...]] = (
    "timestamp_utc",
    "open",
    "high",
    "low",
    "close",
    "volume",
)
_ZERO: Final[Decimal] = Decimal("0")
_NEW_YORK: Final[ZoneInfo] = ZoneInfo("America/New_York")


class Arch153UniverseError(ValueError):
    """Fail-closed error in Arch 153 universe, chronology, or sparse custody."""


class AssetClass(StrEnum):
    """Instrument classification for ETF-only vs. Hybrid attribution."""

    SECTOR_FACTOR_ETF = "SECTOR_FACTOR_ETF"
    LARGE_CAP_EQUITY = "LARGE_CAP_EQUITY"


class ResearchPeriodStage(StrEnum):
    """Chronological research stage firewall."""

    DEVELOPMENT = "DEVELOPMENT"
    HOLDOUT_SEALED = "HOLDOUT_SEALED"
    EXTENSION_SEALED = "EXTENSION_SEALED"


@dataclass(frozen=True, slots=True)
class UniverseInstrument:
    """One immutable instrument in the Arch 153 hybrid intraday universe."""

    symbol: str
    asset_class: AssetClass
    sector: str
    pre_2016_listed: bool = True

    def __post_init__(self) -> None:
        if (
            not isinstance(self.symbol, str)
            or not self.symbol.strip()
            or self.symbol != self.symbol.strip().upper()
        ):
            raise Arch153UniverseError("INVALID_SYMBOL")
        if not isinstance(self.asset_class, AssetClass):
            raise Arch153UniverseError("INVALID_ASSET_CLASS")
        if not isinstance(self.sector, str) or not self.sector.strip():
            raise Arch153UniverseError("INVALID_SECTOR")
        if self.pre_2016_listed is not True:
            raise Arch153UniverseError("PRE_2016_LISTING_REQUIRED")


ARCH153_ETFS: Final[tuple[UniverseInstrument, ...]] = (
    UniverseInstrument("SPY", AssetClass.SECTOR_FACTOR_ETF, "US_LARGE_CAP"),
    UniverseInstrument("QQQ", AssetClass.SECTOR_FACTOR_ETF, "NASDAQ_100"),
    UniverseInstrument("IWM", AssetClass.SECTOR_FACTOR_ETF, "US_SMALL_CAP"),
    UniverseInstrument("SMH", AssetClass.SECTOR_FACTOR_ETF, "SEMICONDUCTORS"),
    UniverseInstrument("XLK", AssetClass.SECTOR_FACTOR_ETF, "TECHNOLOGY"),
    UniverseInstrument("XLF", AssetClass.SECTOR_FACTOR_ETF, "FINANCIALS"),
    UniverseInstrument("XLE", AssetClass.SECTOR_FACTOR_ETF, "ENERGY"),
    UniverseInstrument("XBI", AssetClass.SECTOR_FACTOR_ETF, "BIOTECH"),
    UniverseInstrument("XLI", AssetClass.SECTOR_FACTOR_ETF, "INDUSTRIALS"),
    UniverseInstrument("XLV", AssetClass.SECTOR_FACTOR_ETF, "HEALTHCARE"),
    UniverseInstrument("GLD", AssetClass.SECTOR_FACTOR_ETF, "GOLD"),
    UniverseInstrument("TLT", AssetClass.SECTOR_FACTOR_ETF, "LONG_TREASURY"),
)

ARCH153_LARGE_CAP_EQUITIES: Final[tuple[UniverseInstrument, ...]] = (
    UniverseInstrument("NVDA", AssetClass.LARGE_CAP_EQUITY, "SEMICONDUCTORS"),
    UniverseInstrument("TSLA", AssetClass.LARGE_CAP_EQUITY, "AUTOMOTIVE_TECH"),
    UniverseInstrument("AMD", AssetClass.LARGE_CAP_EQUITY, "SEMICONDUCTORS"),
    UniverseInstrument("META", AssetClass.LARGE_CAP_EQUITY, "COMMUNICATION"),
    UniverseInstrument("AMZN", AssetClass.LARGE_CAP_EQUITY, "CONSUMER_DISCRETIONARY"),
    UniverseInstrument("MSFT", AssetClass.LARGE_CAP_EQUITY, "TECHNOLOGY"),
    UniverseInstrument("AAPL", AssetClass.LARGE_CAP_EQUITY, "TECHNOLOGY"),
    UniverseInstrument("GOOGL", AssetClass.LARGE_CAP_EQUITY, "COMMUNICATION"),
    UniverseInstrument("AVGO", AssetClass.LARGE_CAP_EQUITY, "SEMICONDUCTORS"),
    UniverseInstrument("NFLX", AssetClass.LARGE_CAP_EQUITY, "COMMUNICATION"),
    UniverseInstrument("JPM", AssetClass.LARGE_CAP_EQUITY, "FINANCIALS"),
    UniverseInstrument("GS", AssetClass.LARGE_CAP_EQUITY, "FINANCIALS"),
    UniverseInstrument("CRM", AssetClass.LARGE_CAP_EQUITY, "TECHNOLOGY"),
    UniverseInstrument("LLY", AssetClass.LARGE_CAP_EQUITY, "HEALTHCARE"),
    UniverseInstrument("ORCL", AssetClass.LARGE_CAP_EQUITY, "TECHNOLOGY"),
    UniverseInstrument("COST", AssetClass.LARGE_CAP_EQUITY, "CONSUMER_STAPLES"),
)

ARCH153_HYBRID_UNIVERSE: Final[tuple[UniverseInstrument, ...]] = (
    ARCH153_ETFS + ARCH153_LARGE_CAP_EQUITIES
)
ARCH153_SYMBOL_TO_INSTRUMENT: Final[dict[str, UniverseInstrument]] = {
    inst.symbol: inst for inst in ARCH153_HYBRID_UNIVERSE
}
ARCH153_ETF_SYMBOLS: Final[frozenset[str]] = frozenset(
    inst.symbol for inst in ARCH153_ETFS
)
ARCH153_EQUITY_SYMBOLS: Final[frozenset[str]] = frozenset(
    inst.symbol for inst in ARCH153_LARGE_CAP_EQUITIES
)


@dataclass(frozen=True, slots=True)
class WalkForwardFold:
    """One expanding chronological walk-forward fold inside 2016-2023."""

    fold_id: str
    calibration_start: date
    calibration_end_inclusive: date
    scored_year: int
    scored_start: date
    scored_end_inclusive: date

    def __post_init__(self) -> None:
        if self.calibration_end_inclusive >= self.scored_start:
            raise Arch153UniverseError("FOLD_CALIBRATION_OVERLAPS_SCORED")
        if self.scored_end_inclusive >= ARCH153_DEV_END_EXCLUSIVE:
            raise Arch153UniverseError("FOLD_EXCEEDS_DEVELOPMENT_FIREWALL")


ARCH153_WALK_FORWARD_FOLDS: Final[tuple[WalkForwardFold, ...]] = (
    WalkForwardFold(
        "WF1",
        date(2016, 1, 1),
        date(2018, 12, 31),
        2019,
        date(2019, 1, 1),
        date(2019, 12, 31),
    ),
    WalkForwardFold(
        "WF2",
        date(2016, 1, 1),
        date(2019, 12, 31),
        2020,
        date(2020, 1, 1),
        date(2020, 12, 31),
    ),
    WalkForwardFold(
        "WF3",
        date(2016, 1, 1),
        date(2020, 12, 31),
        2021,
        date(2021, 1, 1),
        date(2021, 12, 31),
    ),
    WalkForwardFold(
        "WF4",
        date(2016, 1, 1),
        date(2021, 12, 31),
        2022,
        date(2022, 1, 1),
        date(2022, 12, 31),
    ),
    WalkForwardFold(
        "WF5",
        date(2016, 1, 1),
        date(2022, 12, 31),
        2023,
        date(2023, 1, 1),
        date(2023, 12, 31),
    ),
)


def _canonical_json(payload: object) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def universe_identity() -> tuple[UUID, str]:
    """Return deterministic (UUID5, SHA-256) committing the 28-symbol universe."""
    material = {
        "schema": ARCH153_UNIVERSE_SCHEMA,
        "instruments": [
            {
                "symbol": inst.symbol,
                "asset_class": inst.asset_class.value,
                "sector": inst.sector,
                "pre_2016_listed": inst.pre_2016_listed,
            }
            for inst in ARCH153_HYBRID_UNIVERSE
        ],
        "prior_intraday_trials": ARCH153_PRIOR_INTRADAY_TRIALS,
    }
    text = _canonical_json(material)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return uuid5(ARCH153_ROOT_NAMESPACE, text), digest


def classify_session_stage(session_date: date) -> ResearchPeriodStage:
    """Classify a session date against the frozen Arch 153 chronological firewall."""
    if not isinstance(session_date, date) or isinstance(session_date, datetime):
        raise Arch153UniverseError("INVALID_SESSION_DATE")
    if ARCH153_DEV_START <= session_date < ARCH153_DEV_END_EXCLUSIVE:
        return ResearchPeriodStage.DEVELOPMENT
    if ARCH153_HOLDOUT_START <= session_date < ARCH153_HOLDOUT_END_EXCLUSIVE:
        return ResearchPeriodStage.HOLDOUT_SEALED
    if ARCH153_EXTENSION_START <= session_date < ARCH153_EXTENSION_END_EXCLUSIVE:
        return ResearchPeriodStage.EXTENSION_SEALED
    raise Arch153UniverseError(
        f"SESSION_OUT_OF_ARCH153_RANGE:{session_date.isoformat()}"
    )


def assert_development_session_date(session_date: date) -> None:
    """Fail closed if a session date is outside [2016-01-01, 2024-01-01)."""
    stage = classify_session_stage(session_date)
    if stage is not ResearchPeriodStage.DEVELOPMENT:
        raise Arch153UniverseError(
            f"SEALED_STAGE_VIOLATION:{stage.value}:{session_date.isoformat()}"
        )


@dataclass(frozen=True, slots=True)
class SparseMinuteBar:
    """One validated, sparse regular-session 1-minute bar (no synthesis/fill)."""

    symbol: str
    timestamp_utc: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int

    def __post_init__(self) -> None:
        if self.symbol not in ARCH153_SYMBOL_TO_INSTRUMENT:
            raise Arch153UniverseError(f"UNKNOWN_UNIVERSE_SYMBOL:{self.symbol}")
        ts = normalize_utc(self.timestamp_utc, "timestamp_utc")
        if ts.second != 0 or ts.microsecond != 0:
            raise Arch153UniverseError("NON_MINUTE_ALIGNED_TIMESTAMP")
        object.__setattr__(self, "timestamp_utc", ts)
        for name in ("open", "high", "low", "close"):
            val = getattr(self, name)
            if (
                isinstance(val, bool)
                or not isinstance(val, Decimal)
                or not val.is_finite()
                or val <= _ZERO
            ):
                raise Arch153UniverseError(f"INVALID_BAR_{name.upper()}")
        if self.low > self.open or self.low > self.close or self.low > self.high:
            raise Arch153UniverseError("INVALID_BAR_OHLC_LOW")
        if self.high < self.open or self.high < self.close:
            raise Arch153UniverseError("INVALID_BAR_OHLC_HIGH")
        if type(self.volume) is not int or self.volume < 0:
            raise Arch153UniverseError("INVALID_BAR_VOLUME")


@dataclass(frozen=True, slots=True)
class SparseSymbolCommitment:
    """Immutable SHA-256 and completeness metadata for one symbol's sparse file."""

    symbol: str
    relative_path: str
    gzip_sha256: str
    gzip_bytes: int
    observed_bars: int
    first_timestamp_utc: str | None
    last_timestamp_utc: str | None


@dataclass(frozen=True, slots=True)
class SparseCustodyManifest:
    """Content-addressed manifest committing a sparse Arch 153 development packet."""

    schema: str
    stage: ResearchPeriodStage
    universe_uuid: str
    universe_sha256: str
    symbol_commitments: tuple[SparseSymbolCommitment, ...]
    manifest_sha256: str


def validate_sparse_symbol_bars(
    symbol: str,
    bars: Sequence[SparseMinuteBar],
    *,
    stage: ResearchPeriodStage = ResearchPeriodStage.DEVELOPMENT,
    authority: HistoricalIntradaySessionAuthority | None = None,
) -> tuple[SparseMinuteBar, ...]:
    """Validate exact XNYS regular-session grid, strict ordering, and stage firewall."""
    if symbol not in ARCH153_SYMBOL_TO_INSTRUMENT:
        raise Arch153UniverseError(f"UNKNOWN_UNIVERSE_SYMBOL:{symbol}")
    if stage is not ResearchPeriodStage.DEVELOPMENT:
        raise Arch153UniverseError(f"STAGE_SEALED_NOT_AUTHORIZED:{stage.value}")
    auth = authority or published_session_authority()
    validated: list[SparseMinuteBar] = []
    prev_ts: datetime | None = None

    for bar in bars:
        if not isinstance(bar, SparseMinuteBar):
            raise Arch153UniverseError("INVALID_BAR_TYPE")
        if bar.symbol != symbol:
            raise Arch153UniverseError("MIXED_SYMBOL_BAR_STREAM")
        if prev_ts is not None and bar.timestamp_utc <= prev_ts:
            raise Arch153UniverseError("NON_MONOTONIC_OR_DUPLICATE_BAR")
        session_date = bar.timestamp_utc.astimezone(_NEW_YORK).date()
        assert_development_session_date(session_date)
        schedule = auth.schedule_for(session_date)
        if schedule is None:
            raise Arch153UniverseError(
                f"OFF_SCHEDULE_SESSION:{session_date.isoformat()}"
            )
        # Regular-session 1-minute bars span [opens_at, closes_at - 1m].
        if not (
            schedule.opens_at
            <= bar.timestamp_utc
            <= schedule.closes_at - timedelta(minutes=1)
        ):
            raise Arch153UniverseError(
                f"OFF_REGULAR_SESSION_BAR:{bar.timestamp_utc.isoformat()}"
            )
        prev_ts = bar.timestamp_utc
        validated.append(bar)

    return tuple(validated)


def write_sparse_symbol_gzip_csv(
    *,
    custody_root: Path,
    symbol: str,
    bars: Sequence[SparseMinuteBar],
    authority: HistoricalIntradaySessionAuthority | None = None,
) -> SparseSymbolCommitment:
    """Validate and write deterministic gzipped CSV for one symbol (create-once)."""
    if not isinstance(custody_root, Path) or not custody_root.is_absolute():
        raise Arch153UniverseError("CUSTODY_ROOT_MUST_BE_ABSOLUTE")
    validated = validate_sparse_symbol_bars(
        symbol, bars, stage=ResearchPeriodStage.DEVELOPMENT, authority=authority
    )
    rel_path = f"bars/{symbol}.csv.gz"
    target = custody_root / "bars" / f"{symbol}.csv.gz"
    if target.exists():
        raise Arch153UniverseError(f"CUSTODY_FILE_ALREADY_EXISTS:{rel_path}")
    target.parent.mkdir(parents=True, exist_ok=True)

    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(_CSV_HEADER)
    for bar in validated:
        writer.writerow(
            (
                bar.timestamp_utc.isoformat(),
                format(bar.open, "f"),
                format(bar.high, "f"),
                format(bar.low, "f"),
                format(bar.close, "f"),
                str(bar.volume),
            )
        )
    raw_csv_bytes = buf.getvalue().encode("utf-8")
    # Deterministic gzip header (mtime=0) so identical bars yield identical SHA-256.
    gz_bytes = gzip.compress(raw_csv_bytes, compresslevel=6, mtime=0)
    target.write_bytes(gz_bytes)
    digest = hashlib.sha256(gz_bytes).hexdigest()
    return SparseSymbolCommitment(
        symbol=symbol,
        relative_path=rel_path,
        gzip_sha256=digest,
        gzip_bytes=len(gz_bytes),
        observed_bars=len(validated),
        first_timestamp_utc=(
            validated[0].timestamp_utc.isoformat() if validated else None
        ),
        last_timestamp_utc=(
            validated[-1].timestamp_utc.isoformat() if validated else None
        ),
    )


def read_sparse_symbol_gzip_csv(
    *,
    custody_root: Path,
    commitment: SparseSymbolCommitment,
    authority: HistoricalIntradaySessionAuthority | None = None,
) -> tuple[SparseMinuteBar, ...]:
    """Authenticate SHA-256 and read validated sparse bars for one symbol."""
    target = custody_root / commitment.relative_path
    if not target.is_file():
        raise Arch153UniverseError(f"CUSTODY_FILE_MISSING:{commitment.relative_path}")
    gz_bytes = target.read_bytes()
    if len(gz_bytes) != commitment.gzip_bytes:
        raise Arch153UniverseError(f"CUSTODY_BYTE_LENGTH_MISMATCH:{commitment.symbol}")
    actual_sha = hashlib.sha256(gz_bytes).hexdigest()
    if actual_sha != commitment.gzip_sha256:
        raise Arch153UniverseError(f"CUSTODY_SHA256_MISMATCH:{commitment.symbol}")

    text = gzip.decompress(gz_bytes).decode("utf-8")
    reader = csv.reader(io.StringIO(text, newline=""))
    header = next(reader, None)
    if header is None or tuple(header) != _CSV_HEADER:
        raise Arch153UniverseError(f"CUSTODY_INVALID_CSV_HEADER:{commitment.symbol}")

    bars: list[SparseMinuteBar] = []
    for row in reader:
        if len(row) != 6:
            raise Arch153UniverseError(f"CUSTODY_MALFORMED_ROW:{commitment.symbol}")
        try:
            ts = datetime.fromisoformat(row[0])
            bar = SparseMinuteBar(
                symbol=commitment.symbol,
                timestamp_utc=ts,
                open=Decimal(row[1]),
                high=Decimal(row[2]),
                low=Decimal(row[3]),
                close=Decimal(row[4]),
                volume=int(row[5]),
            )
        except (ValueError, InvalidOperation) as exc:
            raise Arch153UniverseError(
                f"CUSTODY_PARSE_ERROR:{commitment.symbol}:{exc}"
            ) from exc
        bars.append(bar)

    validated = validate_sparse_symbol_bars(
        commitment.symbol,
        bars,
        stage=ResearchPeriodStage.DEVELOPMENT,
        authority=authority,
    )
    if len(validated) != commitment.observed_bars:
        raise Arch153UniverseError(f"CUSTODY_BAR_COUNT_MISMATCH:{commitment.symbol}")
    return validated


def build_sparse_custody_manifest(
    commitments: Iterable[SparseSymbolCommitment],
) -> SparseCustodyManifest:
    """Build deterministic manifest over ordered symbol commitments."""
    ordered = tuple(sorted(commitments, key=lambda c: c.symbol))
    if not ordered:
        raise Arch153UniverseError("EMPTY_CUSTODY_MANIFEST")
    seen: set[str] = set()
    for item in ordered:
        if item.symbol in seen:
            raise Arch153UniverseError(f"DUPLICATE_MANIFEST_SYMBOL:{item.symbol}")
        seen.add(item.symbol)
    u_uuid, u_sha = universe_identity()
    payload = {
        "schema": ARCH153_CUSTODY_MANIFEST_SCHEMA,
        "stage": ResearchPeriodStage.DEVELOPMENT.value,
        "universe_uuid": str(u_uuid),
        "universe_sha256": u_sha,
        "symbols": [
            {
                "symbol": c.symbol,
                "relative_path": c.relative_path,
                "gzip_sha256": c.gzip_sha256,
                "gzip_bytes": c.gzip_bytes,
                "observed_bars": c.observed_bars,
                "first_timestamp_utc": c.first_timestamp_utc,
                "last_timestamp_utc": c.last_timestamp_utc,
            }
            for c in ordered
        ],
    }
    manifest_sha = hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()
    return SparseCustodyManifest(
        schema=ARCH153_CUSTODY_MANIFEST_SCHEMA,
        stage=ResearchPeriodStage.DEVELOPMENT,
        universe_uuid=str(u_uuid),
        universe_sha256=u_sha,
        symbol_commitments=ordered,
        manifest_sha256=manifest_sha,
    )
