"""Path A (`E1c_All24`) daily + 15:50 ET intraday snapshot builder & SIP fetcher.

Builds deterministic ``PathASymbolSnapshot`` objects from completed intraday
bars (09:30..15:49 ET) and prior-session daily highs, with optional Robinhood
live quote sanity cross-checks. Live Alpaca SIP fetches exclusively consume
Windows Credential Manager via ``read_current_product_alpaca_secrets()``.
"""

from __future__ import annotations

import http.client
import json
import urllib.parse
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Final

from trading_bot.domain._validation import normalize_utc
from trading_bot.experiments.arch153_data_operator import ALPACA_DATA_HOST
from trading_bot.intraday_bot.path_a_strategy import (
    PATH_A_UNIVERSE,
    PathASymbolSnapshot,
)
from trading_bot.intraday_bot.robinhood_path_a_adapter import PathAQuoteSnapshot
from trading_bot.review_paper.alpaca_windows_credentials import (
    read_current_product_alpaca_secrets,
)

DEFAULT_QUOTE_SANITY_MAX_DRIFT_BPS: Final[Decimal] = Decimal("50")


class PathADataError(RuntimeError):
    """Fail-closed market data error for Bot 2 Path A."""


def build_path_a_snapshots(
    *,
    session_date: date,
    intraday_bars_by_symbol: Mapping[str, Sequence[Mapping[str, object]]],
    prior_day_high_by_symbol: Mapping[str, Decimal],
    as_of_utc: datetime,
    robinhood_quotes: Mapping[str, PathAQuoteSnapshot] | None = None,
    max_quote_drift_bps: Decimal = DEFAULT_QUOTE_SANITY_MAX_DRIFT_BPS,
    symbols: Sequence[str] = PATH_A_UNIVERSE,
) -> dict[str, PathASymbolSnapshot]:
    """Aggregate completed 1-minute intraday bars into Path A snapshots.

    Fail-closed: raises ``PathADataError`` if any required symbol has no
    intraday bars, missing prior-day high, or fails Robinhood quote sanity.
    """
    obs_utc = normalize_utc(as_of_utc, "as_of_utc")
    snapshots: dict[str, PathASymbolSnapshot] = {}
    for sym in symbols:
        bars = intraday_bars_by_symbol.get(sym)
        if not bars:
            raise PathADataError(f"MISSING_INTRADAY_BARS:{sym}")
        prior_high = prior_day_high_by_symbol.get(sym)
        if prior_high is None:
            raise PathADataError(f"MISSING_PRIOR_DAY_HIGH:{sym}")

        day_open = Decimal(str(bars[0]["o"]))
        day_high = max(Decimal(str(b["h"])) for b in bars)
        day_low = min(Decimal(str(b["l"])) for b in bars)
        current_price = Decimal(str(bars[-1]["c"]))

        bid_px: Decimal | None = None
        ask_px: Decimal | None = None
        if robinhood_quotes is not None and sym in robinhood_quotes:
            rh_quote = robinhood_quotes[sym]
            mid = rh_quote.midpoint
            if mid <= Decimal("0") or current_price <= Decimal("0"):
                raise PathADataError(
                    f"ROBINHOOD_QUOTE_SANITY_FAILED:{sym}:NON_POSITIVE"
                )
            drift_bps = (abs(mid - current_price) / current_price) * Decimal("10000")
            if drift_bps > max_quote_drift_bps:
                raise PathADataError(
                    f"ROBINHOOD_QUOTE_SANITY_FAILED:{sym}:{drift_bps:.2f}bps"
                )
            bid_px = rh_quote.bid_price
            ask_px = rh_quote.ask_price

        snapshots[sym] = PathASymbolSnapshot(
            symbol=sym,
            session_date=session_date,
            day_open=day_open,
            day_high=day_high,
            day_low=day_low,
            current_price=current_price,
            prior_day_high=prior_high,
            as_of_utc=obs_utc,
            bid_price=bid_px,
            ask_price=ask_px,
        )
    return snapshots


class AlpacaPathASnapshotFetcher:
    """Live Alpaca SIP fetcher for Bot 2 Path A's 15:50 ET decision window."""

    def __init__(
        self,
        *,
        symbols: Sequence[str] = PATH_A_UNIVERSE,
        timeout_seconds: float = 20.0,
    ) -> None:
        self._symbols = tuple(symbols)
        self._timeout = timeout_seconds

    def fetch_snapshots(
        self,
        *,
        session_date: date,
        now_utc: datetime,
        robinhood_quotes: Mapping[str, PathAQuoteSnapshot] | None = None,
    ) -> dict[str, PathASymbolSnapshot]:
        """Fetch prior daily highs and today's 1Min SIP bars via Cred Manager."""
        obs_utc = normalize_utc(now_utc, "now_utc")
        secrets = read_current_product_alpaca_secrets()
        conn: http.client.HTTPSConnection | None = None
        try:

            def _get(path_q: str) -> dict[str, object]:
                nonlocal conn

                def _send(api_key: str, api_secret: str) -> dict[str, object]:
                    nonlocal conn
                    if conn is None:
                        conn = http.client.HTTPSConnection(
                            ALPACA_DATA_HOST, timeout=self._timeout
                        )
                    headers = {
                        "APCA-API-KEY-ID": api_key,
                        "APCA-API-SECRET-KEY": api_secret,
                        "Accept": "application/json",
                    }
                    conn.request("GET", path_q, headers=headers)
                    resp = conn.getresponse()
                    body = resp.read()
                    if resp.status != 200:
                        raise PathADataError(f"ALPACA_SIP_HTTP_{resp.status}")
                    parsed = json.loads(body.decode("utf-8"))
                    if not isinstance(parsed, dict):
                        raise PathADataError("ALPACA_SIP_INVALID_JSON")
                    return parsed

                return secrets.use(_send)

            sym_csv = ",".join(self._symbols)
            # 1. Prior completed daily high (10d lookback covers holidays)
            prior_start = (session_date - timedelta(days=10)).isoformat()
            prior_end = (session_date - timedelta(days=1)).isoformat()
            daily_q = urllib.parse.urlencode(
                {
                    "symbols": sym_csv,
                    "timeframe": "1Day",
                    "start": f"{prior_start}T00:00:00Z",
                    "end": f"{prior_end}T23:59:59Z",
                    "adjustment": "all",
                    "feed": "sip",
                    "limit": "1000",
                    "sort": "asc",
                }
            )
            daily_payload = _get(f"/v2/stocks/bars?{daily_q}")
            daily_bars_map = daily_payload.get("bars")
            if not isinstance(daily_bars_map, Mapping):
                raise PathADataError("ALPACA_DAILY_BARS_MISSING")
            prior_highs: dict[str, Decimal] = {}
            for sym in self._symbols:
                sym_bars = daily_bars_map.get(sym)
                if not isinstance(sym_bars, list) or not sym_bars:
                    raise PathADataError(f"MISSING_PRIOR_DAILY_BAR:{sym}")
                prior_highs[sym] = Decimal(str(sym_bars[-1]["h"]))

            # 2. Today's 1Min SIP bars up to obs_utc (09:30..15:49 ET)
            day_start_utc = datetime(
                session_date.year,
                session_date.month,
                session_date.day,
                13,
                30,
                tzinfo=UTC,
            )
            intra_q = urllib.parse.urlencode(
                {
                    "symbols": sym_csv,
                    "timeframe": "1Min",
                    "start": day_start_utc.isoformat().replace("+00:00", "Z"),
                    "end": obs_utc.isoformat().replace("+00:00", "Z"),
                    "adjustment": "all",
                    "feed": "sip",
                    "limit": "10000",
                    "sort": "asc",
                }
            )
            intra_payload = _get(f"/v2/stocks/bars?{intra_q}")
            intra_bars_map = intra_payload.get("bars")
            if not isinstance(intra_bars_map, Mapping):
                raise PathADataError("ALPACA_INTRADAY_BARS_MISSING")
            return build_path_a_snapshots(
                session_date=session_date,
                intraday_bars_by_symbol=intra_bars_map,
                prior_day_high_by_symbol=prior_highs,
                as_of_utc=obs_utc,
                robinhood_quotes=robinhood_quotes,
                symbols=self._symbols,
            )
        finally:
            if conn is not None:
                conn.close()
            secrets.close()
