"""Guarded Architecture 153 2016-2023 Alpaca SIP 1-minute data operator.

Import and help are strictly effect-free. Real acquisition requires the exact
owner interlock and writes exclusively to an external custody root outside the
repository and worktrees (default: ``F:\\AI\\research-data\\arch153-intraday-custody``).

Key invariants:
- Enforces the 2016-2023 development firewall fail-closed (rejects any 2024+
  start/end date or returned bar).
- Reuses verified Arch 150 D1R ``SPY`` / ``QQQ`` custody when available instead
  of re-fetching those symbols from Alpaca.
- Filters bars strictly to published XNYS regular-session minutes (including
  NYSE early closes) via ``published_session_authority()``.
- Never hard-codes, logs, prints, or serializes API credentials.
- Tests inject the bar fetcher and never perform network or credential calls.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import http.client
import io
import json
import urllib.parse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from time import sleep
from typing import Final, Protocol
from zoneinfo import ZoneInfo

from trading_bot.experiments.arch150_intraday_data import (
    HistoricalIntradaySessionAuthority,
    published_session_authority,
)
from trading_bot.experiments.arch153_intraday_universe import (
    ARCH153_DEV_END_EXCLUSIVE,
    ARCH153_DEV_START,
    ARCH153_EQUITY_SYMBOLS,
    ARCH153_HYBRID_UNIVERSE,
    ARCH153_SYMBOL_TO_INSTRUMENT,
    SparseCustodyManifest,
    SparseMinuteBar,
    SparseSymbolCommitment,
    assert_development_session_date,
    build_sparse_custody_manifest,
    write_sparse_symbol_gzip_csv,
)

DEFAULT_ARCH153_CUSTODY_ROOT: Final[Path] = Path(
    r"F:\AI\research-data\arch153-intraday-custody"
)
DEFAULT_ARCH153_HOLDOUT_ROOT: Final[Path] = Path(
    r"F:\AI\research-data\arch153-holdout-2024-2025"
)
DEFAULT_ARCH153_HOLDOUT_2026_ROOT: Final[Path] = Path(
    r"F:\AI\research-data\arch153-holdout-2026"
)
DEFAULT_ARCH150_REUSE_ROOT: Final[Path] = Path(
    r"F:\AI\research-data\arch150-intraday-data-custody"
)
ARCH153_ACQUISITION_INTERLOCK: Final[str] = (
    "ACQUIRE ARCH153 HYBRID 28-SYMBOL 1MIN 2016-2023 DEV ONLY"
)
ARCH153_HOLDOUT_INTERLOCK: Final[str] = (
    "ACQUIRE ARCH153 SEALED HOLDOUT 2024-2025 ONE-SHOT ONLY"
)
ARCH153_HOLDOUT_2026_INTERLOCK: Final[str] = (
    "ACQUIRE ARCH153 SEALED HOLDOUT 2026 ONE-SHOT ONLY"
)
ARCH153_HOLDOUT_START: Final[date] = date(2024, 1, 1)
ARCH153_HOLDOUT_END_INCLUSIVE: Final[date] = date(2025, 12, 31)
ARCH153_HOLDOUT_2026_START: Final[date] = date(2026, 1, 1)
ARCH153_HOLDOUT_2026_END_INCLUSIVE: Final[date] = date(2026, 12, 31)
_LATE_2026_NYSE_HOLIDAYS: Final[frozenset[date]] = frozenset(
    {date(2026, 11, 26), date(2026, 12, 25)}
)
_LATE_2026_NYSE_EARLY_CLOSES: Final[frozenset[date]] = frozenset(
    {date(2026, 11, 27), date(2026, 12, 24)}
)
DEFAULT_HOLDOUT_SYMBOLS: Final[tuple[str, ...]] = ("SPY",) + tuple(
    sorted(ARCH153_EQUITY_SYMBOLS)
)
ALPACA_DATA_HOST: Final[str] = "data.alpaca.markets"
ALPACA_BARS_BASE_URL: Final[str] = "https://data.alpaca.markets/v2/stocks"
_PROTECTED_ROOTS: Final[tuple[Path, ...]] = (
    Path(r"F:\AI\ai-trading-bot"),
    Path(r"F:\AI\worktrees"),
)
_NEW_YORK: Final[ZoneInfo] = ZoneInfo("America/New_York")
_DEFAULT_RATE_LIMIT_SECONDS: Final[float] = 0.35


class Arch153DataOperatorError(RuntimeError):
    """Fail-closed stop error in the Arch 153 historical data operator."""


class SymbolBarsFetcher(Protocol):
    """Injectable provider boundary returning raw 1-minute bars for one symbol."""

    def fetch_symbol_bars(
        self,
        symbol: str,
        start_date: date,
        end_date_inclusive: date,
    ) -> Sequence[SparseMinuteBar]: ...


@dataclass(frozen=True, slots=True)
class Arch153AcquisitionPlan:
    """Validated, effect-free plan showing symbols to reuse vs. fetch."""

    custody_root: Path
    start_date: date
    end_date_inclusive: date
    target_symbols: tuple[str, ...]
    reused_symbols: tuple[str, ...]
    fetch_symbols: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Arch153AcquisitionSummary:
    """Deterministic summary produced after writing sparse Arch 153 custody."""

    custody_root: Path
    manifest_path: Path
    manifest: SparseCustodyManifest
    reused_symbols: tuple[str, ...]
    fetched_symbols: tuple[str, ...]
    total_observed_bars: int


def _assert_safe_custody_root(custody_root: Path) -> Path:
    if not isinstance(custody_root, Path) or not custody_root.is_absolute():
        raise Arch153DataOperatorError("CUSTODY_ROOT_MUST_BE_ABSOLUTE")
    resolved = custody_root.resolve()
    for protected in _PROTECTED_ROOTS:
        p_res = protected.resolve()
        if resolved == p_res or p_res in resolved.parents:
            raise Arch153DataOperatorError("CUSTODY_ROOT_INSIDE_PROTECTED_REPO")
    return resolved


def validate_development_window(start_date: date, end_date_inclusive: date) -> None:
    """Fail closed if the requested acquisition window violates 2016-2023."""
    if not isinstance(start_date, date) or isinstance(start_date, datetime):
        raise Arch153DataOperatorError("INVALID_START_DATE")
    if not isinstance(end_date_inclusive, date) or isinstance(
        end_date_inclusive, datetime
    ):
        raise Arch153DataOperatorError("INVALID_END_DATE")
    if start_date > end_date_inclusive:
        raise Arch153DataOperatorError("START_DATE_AFTER_END_DATE")
    if start_date < ARCH153_DEV_START:
        raise Arch153DataOperatorError("START_DATE_BEFORE_2016")
    if end_date_inclusive >= ARCH153_DEV_END_EXCLUSIVE:
        raise Arch153DataOperatorError("SEALED_2024_PLUS_WINDOW_FORBIDDEN")
    assert_development_session_date(start_date)
    assert_development_session_date(end_date_inclusive)


def build_acquisition_plan(
    *,
    custody_root: Path = DEFAULT_ARCH153_CUSTODY_ROOT,
    symbols: Sequence[str] | None = None,
    start_date: date = date(2016, 1, 1),
    end_date_inclusive: date = date(2023, 12, 31),
    reusable_symbols: Sequence[str] = (),
) -> Arch153AcquisitionPlan:
    """Build an effect-free acquisition plan enforcing universe and stage rules."""
    safe_root = _assert_safe_custody_root(custody_root)
    validate_development_window(start_date, end_date_inclusive)
    if symbols is None:
        ordered_targets = tuple(inst.symbol for inst in ARCH153_HYBRID_UNIVERSE)
    else:
        if not symbols:
            raise Arch153DataOperatorError("EMPTY_TARGET_SYMBOLS")
        seen: set[str] = set()
        normalized: list[str] = []
        for sym in symbols:
            if sym not in ARCH153_SYMBOL_TO_INSTRUMENT:
                raise Arch153DataOperatorError(f"UNKNOWN_UNIVERSE_SYMBOL:{sym}")
            if sym in seen:
                raise Arch153DataOperatorError(f"DUPLICATE_TARGET_SYMBOL:{sym}")
            seen.add(sym)
            normalized.append(sym)
        ordered_targets = tuple(normalized)

    reusable_set = set(reusable_symbols)
    reused = tuple(sym for sym in ordered_targets if sym in reusable_set)
    to_fetch = tuple(sym for sym in ordered_targets if sym not in reusable_set)
    return Arch153AcquisitionPlan(
        custody_root=safe_root,
        start_date=start_date,
        end_date_inclusive=end_date_inclusive,
        target_symbols=ordered_targets,
        reused_symbols=reused,
        fetch_symbols=to_fetch,
    )


def filter_regular_session_bars(
    symbol: str,
    raw_bars: Sequence[SparseMinuteBar],
    *,
    start_date: date,
    end_date_inclusive: date,
    authority: HistoricalIntradaySessionAuthority | None = None,
) -> tuple[SparseMinuteBar, ...]:
    """Keep strictly ordered XNYS regular-session bars within [start, end]."""
    validate_development_window(start_date, end_date_inclusive)
    auth = authority or published_session_authority()
    by_ts: dict[datetime, SparseMinuteBar] = {}
    for bar in raw_bars:
        if bar.symbol != symbol:
            raise Arch153DataOperatorError(f"MIXED_SYMBOL_BAR:{bar.symbol}")
        s_date = bar.timestamp_utc.astimezone(_NEW_YORK).date()
        # Fail closed on any 2024+ bar returned by an upstream provider.
        if s_date >= ARCH153_DEV_END_EXCLUSIVE:
            assert_development_session_date(s_date)
        if not (start_date <= s_date <= end_date_inclusive):
            continue
        assert_development_session_date(s_date)
        schedule = auth.schedule_for(s_date)
        if schedule is None:
            continue
        if not (
            schedule.opens_at
            <= bar.timestamp_utc
            <= schedule.closes_at - timedelta(minutes=1)
        ):
            continue
        by_ts[bar.timestamp_utc] = bar
    return tuple(by_ts[ts] for ts in sorted(by_ts.keys()))


class AlpacaSipBarsFetcher:
    """Lazy production Alpaca SIP 1-minute bar fetcher (never invoked in tests).

    Reads Alpaca Market Data credentials exclusively from Windows Credential
    Manager via ``read_current_product_alpaca_secrets()`` (matching Portfolio
    Manager and Architecture 150) and never consults process environment
    variables.
    """

    def __init__(
        self,
        *,
        secrets: object | None = None,
        credential_reader: Callable[[], object] | None = None,
        rate_limit_seconds: float = _DEFAULT_RATE_LIMIT_SECONDS,
        sleep_fn: Callable[[float], None] = sleep,
    ) -> None:
        from trading_bot.review_paper.alpaca_windows_credentials import (
            AlpacaCredentialReadError,
            ScopedAlpacaSecrets,
            read_current_product_alpaca_secrets,
        )

        self._owns_secrets = secrets is None
        if secrets is not None:
            if type(secrets) is not ScopedAlpacaSecrets:
                raise Arch153DataOperatorError("INVALID_ALPACA_CREDENTIAL_SCOPE")
            scoped = secrets
        else:
            reader = credential_reader or read_current_product_alpaca_secrets
            try:
                loaded = reader()
            except AlpacaCredentialReadError:
                raise Arch153DataOperatorError(
                    "ALPACA_WINDOWS_CREDENTIALS_UNAVAILABLE"
                ) from None
            if type(loaded) is not ScopedAlpacaSecrets:
                raise Arch153DataOperatorError("INVALID_ALPACA_CREDENTIAL_SCOPE")
            scoped = loaded
        self._secrets: ScopedAlpacaSecrets = scoped
        self._rate_limit_seconds = rate_limit_seconds
        self._sleep = sleep_fn
        self._conn: http.client.HTTPSConnection | None = None

    def __enter__(self) -> AlpacaSipBarsFetcher:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None
        if self._owns_secrets:
            self._secrets.close()

    def _fetch_page(self, path_and_query: str) -> dict[str, object]:
        def _send(api_key: str, api_secret: str) -> dict[str, object]:
            headers = {
                "APCA-API-KEY-ID": api_key,
                "APCA-API-SECRET-KEY": api_secret,
                "Accept": "application/json",
                "Connection": "keep-alive",
            }
            for attempt in range(2):
                if self._conn is None:
                    self._conn = http.client.HTTPSConnection(
                        ALPACA_DATA_HOST, timeout=30
                    )
                try:
                    self._conn.request("GET", path_and_query, headers=headers)
                    resp = self._conn.getresponse()
                    raw = resp.read()
                    if resp.status != 200:
                        raise Arch153DataOperatorError(
                            f"ALPACA_HTTP_STATUS:{resp.status}"
                        )
                    return dict(json.loads(raw.decode("utf-8")))
                except (http.client.HTTPException, OSError):
                    try:
                        self._conn.close()
                    except Exception:
                        pass
                    self._conn = None
                    if attempt == 1:
                        raise
            raise Arch153DataOperatorError("ALPACA_FETCH_RETRY_EXHAUSTED")

        return self._secrets.use(_send)

    def _fetch_bars_unvalidated_dates(
        self,
        symbol: str,
        start_date: date,
        end_date_inclusive: date,
    ) -> tuple[SparseMinuteBar, ...]:
        if symbol not in ARCH153_SYMBOL_TO_INSTRUMENT:
            raise Arch153DataOperatorError(f"UNKNOWN_UNIVERSE_SYMBOL:{symbol}")
        start_iso = f"{start_date.isoformat()}T09:00:00Z"
        end_iso = f"{end_date_inclusive.isoformat()}T23:59:59Z"
        page_token: str | None = None
        collected: list[SparseMinuteBar] = []

        while True:
            query: dict[str, str] = {
                "timeframe": "1Min",
                "start": start_iso,
                "end": end_iso,
                "adjustment": "all",
                "feed": "sip",
                "limit": "10000",
                "sort": "asc",
            }
            if page_token is not None:
                query["page_token"] = page_token
            path_q = (
                f"/v2/stocks/{urllib.parse.quote(symbol)}/bars?"
                + urllib.parse.urlencode(query)
            )
            payload = self._fetch_page(path_q)

            bars_raw = payload.get("bars")
            if isinstance(bars_raw, list):
                for item in bars_raw:
                    ts = datetime.fromisoformat(str(item["t"]).replace("Z", "+00:00"))
                    ts_utc = ts.astimezone(UTC)
                    collected.append(
                        SparseMinuteBar(
                            symbol=symbol,
                            timestamp_utc=ts_utc,
                            open=Decimal(str(item["o"])),
                            high=Decimal(str(item["h"])),
                            low=Decimal(str(item["l"])),
                            close=Decimal(str(item["c"])),
                            volume=int(item["v"]),
                        )
                    )
            next_tok = payload.get("next_page_token")
            page_token = str(next_tok) if next_tok else None
            if not page_token:
                break
            if self._rate_limit_seconds > 0:
                self._sleep(self._rate_limit_seconds)
        return tuple(collected)

    def fetch_symbol_bars(
        self,
        symbol: str,
        start_date: date,
        end_date_inclusive: date,
    ) -> tuple[SparseMinuteBar, ...]:
        validate_development_window(start_date, end_date_inclusive)
        return self._fetch_bars_unvalidated_dates(
            symbol, start_date, end_date_inclusive
        )

    def fetch_holdout_symbol_bars(
        self,
        symbol: str,
        start_date: date = ARCH153_HOLDOUT_START,
        end_date_inclusive: date = ARCH153_HOLDOUT_END_INCLUSIVE,
    ) -> tuple[SparseMinuteBar, ...]:
        if (
            start_date < ARCH153_HOLDOUT_START
            or end_date_inclusive > ARCH153_HOLDOUT_END_INCLUSIVE
            or start_date > end_date_inclusive
        ):
            raise Arch153DataOperatorError("INVALID_HOLDOUT_DATE_WINDOW")
        return self._fetch_bars_unvalidated_dates(
            symbol, start_date, end_date_inclusive
        )

    def fetch_holdout_2026_symbol_bars(
        self,
        symbol: str,
        start_date: date = ARCH153_HOLDOUT_2026_START,
        end_date_inclusive: date = ARCH153_HOLDOUT_2026_END_INCLUSIVE,
    ) -> tuple[SparseMinuteBar, ...]:
        if (
            start_date < ARCH153_HOLDOUT_2026_START
            or end_date_inclusive > ARCH153_HOLDOUT_2026_END_INCLUSIVE
            or start_date > end_date_inclusive
        ):
            raise Arch153DataOperatorError("INVALID_HOLDOUT_2026_DATE_WINDOW")
        return self._fetch_bars_unvalidated_dates(
            symbol, start_date, end_date_inclusive
        )


def execute_arch153_acquisition(
    *,
    interlock: str,
    plan: Arch153AcquisitionPlan,
    fetcher: SymbolBarsFetcher,
    reused_symbol_loader: Callable[[str], Sequence[SparseMinuteBar]] | None = None,
    authority: HistoricalIntradaySessionAuthority | None = None,
    verbose: bool = False,
) -> Arch153AcquisitionSummary:
    """Execute one guarded 2016-2023 acquisition and write content-addressed custody."""
    if interlock != ARCH153_ACQUISITION_INTERLOCK:
        raise Arch153DataOperatorError("INVALID_ACQUISITION_INTERLOCK")
    safe_root = _assert_safe_custody_root(plan.custody_root)
    validate_development_window(plan.start_date, plan.end_date_inclusive)
    manifest_path = safe_root / "manifest.json"
    if manifest_path.exists():
        raise Arch153DataOperatorError("CUSTODY_MANIFEST_ALREADY_EXISTS")

    commitments: list[SparseSymbolCommitment] = []
    reused_done: list[str] = []
    fetched_done: list[str] = []
    total_bars = 0

    total_syms = len(plan.target_symbols)
    for idx, symbol in enumerate(plan.target_symbols, start=1):
        if verbose:
            print(
                f"[{idx}/{total_syms}] Processing {symbol} "
                f"({plan.start_date.isoformat()}..{plan.end_date_inclusive.isoformat()})...",
                flush=True,
            )
        if symbol in plan.reused_symbols:
            if reused_symbol_loader is None:
                raise Arch153DataOperatorError(f"REUSED_SYMBOL_LOADER_MISSING:{symbol}")
            raw_bars = reused_symbol_loader(symbol)
            reused_done.append(symbol)
        else:
            raw_bars = fetcher.fetch_symbol_bars(
                symbol, plan.start_date, plan.end_date_inclusive
            )
            fetched_done.append(symbol)

        filtered = filter_regular_session_bars(
            symbol,
            raw_bars,
            start_date=plan.start_date,
            end_date_inclusive=plan.end_date_inclusive,
            authority=authority,
        )
        commitment = write_sparse_symbol_gzip_csv(
            custody_root=safe_root,
            symbol=symbol,
            bars=filtered,
            authority=authority,
        )
        commitments.append(commitment)
        total_bars += commitment.observed_bars
        if verbose:
            print(
                f"[{idx}/{total_syms}] Wrote {symbol}: "
                f"{commitment.observed_bars:,} bars ({commitment.gzip_bytes:,} bytes)",
                flush=True,
            )

    manifest = build_sparse_custody_manifest(commitments)
    manifest_payload = {
        "schema": manifest.schema,
        "stage": manifest.stage.value,
        "universe_uuid": manifest.universe_uuid,
        "universe_sha256": manifest.universe_sha256,
        "manifest_sha256": manifest.manifest_sha256,
        "reused_symbols": reused_done,
        "fetched_symbols": fetched_done,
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
            for c in manifest.symbol_commitments
        ],
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest_payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return Arch153AcquisitionSummary(
        custody_root=safe_root,
        manifest_path=manifest_path,
        manifest=manifest,
        reused_symbols=tuple(reused_done),
        fetched_symbols=tuple(fetched_done),
        total_observed_bars=total_bars,
    )


def operator_help() -> str:
    """Return effect-free Arch 153 data operator guidance."""
    return (
        "Architecture 153 guarded 2016-2023 Alpaca SIP 1-minute data operator. "
        "Import and help are effect-free. Acquisition requires the exact owner "
        "interlock and enforces the 2024+ sealed-holdout firewall fail-closed."
    )


def execute_arch153_holdout_acquisition(
    *,
    interlock: str,
    custody_root: Path = DEFAULT_ARCH153_HOLDOUT_ROOT,
    symbols: Sequence[str] = DEFAULT_HOLDOUT_SYMBOLS,
    start_date: date = ARCH153_HOLDOUT_START,
    end_date_inclusive: date = ARCH153_HOLDOUT_END_INCLUSIVE,
    fetcher: AlpacaSipBarsFetcher,
    authority: HistoricalIntradaySessionAuthority | None = None,
    verbose: bool = False,
) -> dict[str, object]:
    """Execute one-shot guarded 2024-2025 sealed holdout acquisition."""
    if interlock != ARCH153_HOLDOUT_INTERLOCK:
        raise Arch153DataOperatorError("INVALID_HOLDOUT_INTERLOCK")
    if (
        start_date < ARCH153_HOLDOUT_START
        or end_date_inclusive > ARCH153_HOLDOUT_END_INCLUSIVE
        or start_date > end_date_inclusive
    ):
        raise Arch153DataOperatorError("INVALID_HOLDOUT_DATE_WINDOW")
    safe_root = _assert_safe_custody_root(custody_root)
    manifest_path = safe_root / "manifest.json"
    if manifest_path.exists():
        raise Arch153DataOperatorError("HOLDOUT_MANIFEST_ALREADY_EXISTS")

    auth = authority or published_session_authority()
    symbol_entries: list[dict[str, object]] = []
    total_bars = 0
    ordered_syms = tuple(symbols)
    total_syms = len(ordered_syms)

    for idx, symbol in enumerate(ordered_syms, start=1):
        if verbose:
            print(
                f"[{idx}/{total_syms}] Holdout {symbol} "
                f"({start_date.isoformat()}..{end_date_inclusive.isoformat()})...",
                flush=True,
            )
        raw_bars = fetcher.fetch_holdout_symbol_bars(
            symbol, start_date, end_date_inclusive
        )
        by_ts: dict[datetime, SparseMinuteBar] = {}
        for bar in raw_bars:
            s_date = bar.timestamp_utc.astimezone(_NEW_YORK).date()
            if not (start_date <= s_date <= end_date_inclusive):
                continue
            schedule = auth.schedule_for(s_date)
            if schedule is None:
                continue
            if not (
                schedule.opens_at
                <= bar.timestamp_utc
                <= schedule.closes_at - timedelta(minutes=1)
            ):
                continue
            by_ts[bar.timestamp_utc] = bar
        ordered = [by_ts[ts] for ts in sorted(by_ts.keys())]
        buf = io.StringIO()
        buf.write("timestamp_utc,open,high,low,close,volume\n")
        for b in ordered:
            buf.write(
                f"{b.timestamp_utc.isoformat()},{format(b.open, 'f')},"
                f"{format(b.high, 'f')},{format(b.low, 'f')},"
                f"{format(b.close, 'f')},{b.volume}\n"
            )
        gz_bytes = gzip.compress(buf.getvalue().encode("utf-8"), mtime=0)
        rel_path = f"bars/{symbol}.csv.gz"
        out_file = safe_root / rel_path
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_bytes(gz_bytes)
        gz_sha = hashlib.sha256(gz_bytes).hexdigest()
        total_bars += len(ordered)
        symbol_entries.append(
            {
                "symbol": symbol,
                "relative_path": rel_path,
                "gzip_sha256": gz_sha,
                "gzip_bytes": len(gz_bytes),
                "observed_bars": len(ordered),
                "first_timestamp_utc": (
                    ordered[0].timestamp_utc.isoformat() if ordered else ""
                ),
                "last_timestamp_utc": (
                    ordered[-1].timestamp_utc.isoformat() if ordered else ""
                ),
            }
        )
        if verbose:
            print(
                f"[{idx}/{total_syms}] Wrote holdout {symbol}: "
                f"{len(ordered):,} bars ({len(gz_bytes):,} bytes)",
                flush=True,
            )

    manifest_body = {
        "schema": "arch153-sparse-intraday-custody/v1",
        "stage": "SEALED_HOLDOUT",
        "start_date": start_date.isoformat(),
        "end_date_inclusive": end_date_inclusive.isoformat(),
        "symbols": symbol_entries,
    }
    canon = json.dumps(manifest_body, sort_keys=True, separators=(",", ":"))
    manifest_sha = hashlib.sha256(canon.encode("utf-8")).hexdigest()
    manifest_body["manifest_sha256"] = manifest_sha
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest_body, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return {
        "manifest_path": str(manifest_path),
        "manifest_sha256": manifest_sha,
        "total_observed_bars": total_bars,
        "symbol_count": len(symbol_entries),
    }


def _in_2026_regular_session(
    ts_utc: datetime,
    auth: HistoricalIntradaySessionAuthority,
) -> bool:
    dt_et = ts_utc.astimezone(_NEW_YORK)
    s_date = dt_et.date()
    schedule = auth.schedule_for(s_date)
    if schedule is not None:
        return schedule.opens_at <= ts_utc <= schedule.closes_at - timedelta(minutes=1)
    # Fallback only for late-2026 dates beyond published_session_authority coverage.
    if s_date <= date(2026, 10, 23):
        return False
    if s_date.weekday() >= 5 or s_date in _LATE_2026_NYSE_HOLIDAYS:
        return False
    close_hour = 13 if s_date in _LATE_2026_NYSE_EARLY_CLOSES else 16
    open_et = datetime(s_date.year, s_date.month, s_date.day, 9, 30, tzinfo=_NEW_YORK)
    close_et = datetime(
        s_date.year, s_date.month, s_date.day, close_hour, 0, tzinfo=_NEW_YORK
    )
    return open_et <= dt_et <= close_et - timedelta(minutes=1)


def execute_arch153_holdout_2026_acquisition(
    *,
    interlock: str,
    custody_root: Path = DEFAULT_ARCH153_HOLDOUT_2026_ROOT,
    symbols: Sequence[str] = DEFAULT_HOLDOUT_SYMBOLS,
    start_date: date = ARCH153_HOLDOUT_2026_START,
    end_date_inclusive: date = ARCH153_HOLDOUT_2026_END_INCLUSIVE,
    fetcher: AlpacaSipBarsFetcher,
    authority: HistoricalIntradaySessionAuthority | None = None,
    verbose: bool = False,
) -> dict[str, object]:
    """Execute one-shot guarded 2026 sealed holdout acquisition."""
    if interlock != ARCH153_HOLDOUT_2026_INTERLOCK:
        raise Arch153DataOperatorError("INVALID_HOLDOUT_2026_INTERLOCK")
    if (
        start_date < ARCH153_HOLDOUT_2026_START
        or end_date_inclusive > ARCH153_HOLDOUT_2026_END_INCLUSIVE
        or start_date > end_date_inclusive
    ):
        raise Arch153DataOperatorError("INVALID_HOLDOUT_2026_DATE_WINDOW")
    safe_root = _assert_safe_custody_root(custody_root)
    manifest_path = safe_root / "manifest.json"
    if manifest_path.exists():
        raise Arch153DataOperatorError("HOLDOUT_2026_MANIFEST_ALREADY_EXISTS")

    auth = authority or published_session_authority()
    symbol_entries: list[dict[str, object]] = []
    total_bars = 0
    ordered_syms = tuple(symbols)
    total_syms = len(ordered_syms)

    for idx, symbol in enumerate(ordered_syms, start=1):
        if verbose:
            print(
                f"[{idx}/{total_syms}] Holdout 2026 {symbol} "
                f"({start_date.isoformat()}..{end_date_inclusive.isoformat()})...",
                flush=True,
            )
        raw_bars = fetcher.fetch_holdout_2026_symbol_bars(
            symbol, start_date, end_date_inclusive
        )
        by_ts: dict[datetime, SparseMinuteBar] = {}
        for bar in raw_bars:
            s_date = bar.timestamp_utc.astimezone(_NEW_YORK).date()
            if not (start_date <= s_date <= end_date_inclusive):
                continue
            if not _in_2026_regular_session(bar.timestamp_utc, auth):
                continue
            by_ts[bar.timestamp_utc] = bar
        ordered = [by_ts[ts] for ts in sorted(by_ts.keys())]
        buf = io.StringIO()
        buf.write("timestamp_utc,open,high,low,close,volume\n")
        for b in ordered:
            buf.write(
                f"{b.timestamp_utc.isoformat()},{format(b.open, 'f')},"
                f"{format(b.high, 'f')},{format(b.low, 'f')},"
                f"{format(b.close, 'f')},{b.volume}\n"
            )
        gz_bytes = gzip.compress(buf.getvalue().encode("utf-8"), mtime=0)
        rel_path = f"bars/{symbol}.csv.gz"
        out_file = safe_root / rel_path
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_bytes(gz_bytes)
        gz_sha = hashlib.sha256(gz_bytes).hexdigest()
        total_bars += len(ordered)
        symbol_entries.append(
            {
                "symbol": symbol,
                "relative_path": rel_path,
                "gzip_sha256": gz_sha,
                "gzip_bytes": len(gz_bytes),
                "observed_bars": len(ordered),
                "first_timestamp_utc": (
                    ordered[0].timestamp_utc.isoformat() if ordered else ""
                ),
                "last_timestamp_utc": (
                    ordered[-1].timestamp_utc.isoformat() if ordered else ""
                ),
            }
        )
        if verbose:
            print(
                f"[{idx}/{total_syms}] Wrote holdout 2026 {symbol}: "
                f"{len(ordered):,} bars ({len(gz_bytes):,} bytes)",
                flush=True,
            )

    manifest_body = {
        "schema": "arch153-sparse-intraday-custody/v1",
        "stage": "SEALED_HOLDOUT_2026",
        "start_date": start_date.isoformat(),
        "end_date_inclusive": end_date_inclusive.isoformat(),
        "symbols": symbol_entries,
    }
    canon = json.dumps(manifest_body, sort_keys=True, separators=(",", ":"))
    manifest_sha = hashlib.sha256(canon.encode("utf-8")).hexdigest()
    manifest_body["manifest_sha256"] = manifest_sha
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest_body, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return {
        "manifest_path": str(manifest_path),
        "manifest_sha256": manifest_sha,
        "total_observed_bars": total_bars,
        "symbol_count": len(symbol_entries),
    }


def main(argv: list[str] | None = None) -> int:
    """Effect-free CLI supporting dry-run plan, dev acquire, and holdout acquire."""
    parser = argparse.ArgumentParser(description=operator_help())
    sub = parser.add_subparsers(dest="action")

    plan_cmd = sub.add_parser("plan", help="print effect-free 2016-2023 plan")
    plan_cmd.add_argument(
        "--custody-root",
        type=Path,
        default=DEFAULT_ARCH153_CUSTODY_ROOT,
    )
    plan_cmd.add_argument("--start-date", default="2016-01-01")
    plan_cmd.add_argument("--end-date", default="2023-12-31")

    acq_cmd = sub.add_parser("acquire", help="run interlocked 2016-2023 acquisition")
    acq_cmd.add_argument("--interlock", required=True)
    acq_cmd.add_argument(
        "--custody-root",
        type=Path,
        default=DEFAULT_ARCH153_CUSTODY_ROOT,
    )
    acq_cmd.add_argument("--start-date", default="2016-01-01")
    acq_cmd.add_argument("--end-date", default="2023-12-31")

    hold_cmd = sub.add_parser(
        "acquire-holdout",
        help="run one-shot interlocked 2024-2025 sealed holdout acquisition",
    )
    hold_cmd.add_argument("--interlock", required=True)
    hold_cmd.add_argument(
        "--custody-root",
        type=Path,
        default=DEFAULT_ARCH153_HOLDOUT_ROOT,
    )
    hold_cmd.add_argument("--start-date", default="2024-01-01")
    hold_cmd.add_argument("--end-date", default="2025-12-31")

    hold26_cmd = sub.add_parser(
        "acquire-holdout-2026",
        help="run one-shot interlocked 2026 sealed holdout acquisition",
    )
    hold26_cmd.add_argument("--interlock", required=True)
    hold26_cmd.add_argument(
        "--custody-root",
        type=Path,
        default=DEFAULT_ARCH153_HOLDOUT_2026_ROOT,
    )
    hold26_cmd.add_argument("--start-date", default="2026-01-01")
    hold26_cmd.add_argument("--end-date", default="2026-12-31")

    args = parser.parse_args(argv)
    if args.action is None:
        parser.print_help()
        return 0
    try:
        start_d = date.fromisoformat(args.start_date)
        end_d = date.fromisoformat(args.end_date)
        if args.action == "acquire-holdout":
            with AlpacaSipBarsFetcher(rate_limit_seconds=0.15) as fetcher:
                hold_summary = execute_arch153_holdout_acquisition(
                    interlock=args.interlock,
                    custody_root=args.custody_root,
                    start_date=start_d,
                    end_date_inclusive=end_d,
                    fetcher=fetcher,
                    verbose=True,
                )
            print(json.dumps(hold_summary, sort_keys=True))
            return 0
        if args.action == "acquire-holdout-2026":
            with AlpacaSipBarsFetcher(rate_limit_seconds=0.15) as fetcher:
                hold26_summary = execute_arch153_holdout_2026_acquisition(
                    interlock=args.interlock,
                    custody_root=args.custody_root,
                    start_date=start_d,
                    end_date_inclusive=end_d,
                    fetcher=fetcher,
                    verbose=True,
                )
            print(json.dumps(hold26_summary, sort_keys=True))
            return 0
        plan = build_acquisition_plan(
            custody_root=args.custody_root,
            start_date=start_d,
            end_date_inclusive=end_d,
        )
        if args.action == "plan":
            print(
                json.dumps(
                    {
                        "custody_root": str(plan.custody_root),
                        "start_date": plan.start_date.isoformat(),
                        "end_date_inclusive": plan.end_date_inclusive.isoformat(),
                        "target_count": len(plan.target_symbols),
                        "fetch_count": len(plan.fetch_symbols),
                    },
                    sort_keys=True,
                )
            )
            return 0
        with AlpacaSipBarsFetcher(rate_limit_seconds=0.15) as fetcher:
            summary = execute_arch153_acquisition(
                interlock=args.interlock,
                plan=plan,
                fetcher=fetcher,
                verbose=True,
            )
        print(
            json.dumps(
                {
                    "manifest_path": str(summary.manifest_path),
                    "manifest_sha256": summary.manifest.manifest_sha256,
                    "total_observed_bars": summary.total_observed_bars,
                },
                sort_keys=True,
            )
        )
        return 0
    except Exception as exc:
        print(f"BLOCKED {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
