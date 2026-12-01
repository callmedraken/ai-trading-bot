import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime, time
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import pytest

from trading_bot.domain import Symbol
from trading_bot.market_data import AlpacaHttpResponse
from trading_bot.portfolio_manager.historical_research import (
    DATA_END_EXCLUSIVE,
    DATA_START,
    EXECUTION_BASIS,
    SIGNAL_BASIS,
    UNIVERSE,
    HistoricalBarsRequest,
    HistoricalPriceBasis,
    HistoricalResearchError,
    build_alpaca_request,
    compose_historical_bundle,
    expected_session_dates,
    parse_alpaca_page,
)

_NEW_YORK = ZoneInfo("America/New_York")


def _timestamp(session) -> str:
    return (
        datetime.combine(session, time.min, tzinfo=_NEW_YORK)
        .astimezone(UTC)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def _body(symbol: str, *, basis: str, continuation: str | None = None) -> bytes:
    offset = 100 if basis == "all" else 200
    bars = []
    for ordinal, session in enumerate(expected_session_dates()):
        close = offset + ordinal
        bars.append(
            {
                "t": _timestamp(session),
                "o": close - 1,
                "h": close + 1,
                "l": close - 2,
                "c": close,
                "v": 1000 + ordinal,
            }
        )
    return json.dumps(
        {
            "bars": {symbol: bars},
            "currency": "USD",
            "next_page_token": continuation,
        },
        separators=(",", ":"),
    ).encode("utf-8")


def _response(body: bytes, request_number: int) -> AlpacaHttpResponse:
    return AlpacaHttpResponse(
        status=200,
        headers=(("Content-Type", "application/json"),),
        body=body,
        body_sha256=hashlib.sha256(body).hexdigest(),
        body_byte_length=len(body),
        request_id=f"pm-par6-{request_number}",
        media_type="application/json",
    )


class _FakeTransport:
    def __init__(
        self,
        *,
        continuation: str | None = None,
        mutate: Callable[[bytes], bytes] | None = None,
    ) -> None:
        self.calls = []
        self.continuation = continuation
        self.mutate = mutate

    def send(self, request):
        self.calls.append(request)
        query = parse_qs(urlparse(request.target).query)
        symbol = query["symbols"][0]
        basis = query["adjustment"][0]
        body = _body(symbol, basis=basis, continuation=self.continuation)
        if self.mutate is not None:
            body = self.mutate(body)
        return _response(body, len(self.calls))


def _rewrite_body(
    payload: bytes, rewrite: Callable[[dict[str, object]], None]
) -> bytes:
    value = json.loads(payload)
    rewrite(value)
    return json.dumps(value, separators=(",", ":")).encode("utf-8")


def _missing_session(value: dict[str, object]) -> None:
    bars = value["bars"]
    assert isinstance(bars, dict)
    rows = bars["SPY"]
    assert isinstance(rows, list)
    rows.pop(0)


def _duplicate_session(value: dict[str, object]) -> None:
    bars = value["bars"]
    assert isinstance(bars, dict)
    rows = bars["SPY"]
    assert isinstance(rows, list)
    rows.insert(0, rows[0])


def _reordered_session(value: dict[str, object]) -> None:
    bars = value["bars"]
    assert isinstance(bars, dict)
    rows = bars["SPY"]
    assert isinstance(rows, list)
    rows[0], rows[1] = rows[1], rows[0]


def _unexpected_symbol(value: dict[str, object]) -> None:
    bars = value["bars"]
    assert isinstance(bars, dict)
    bars["NOT-IN-UNIVERSE"] = bars.pop("SPY")


def _unexpected_date(value: dict[str, object]) -> None:
    bars = value["bars"]
    assert isinstance(bars, dict)
    rows = bars["SPY"]
    assert isinstance(rows, list)
    first = rows[0]
    assert isinstance(first, dict)
    first["t"] = "2016-01-03T05:00:00.000000Z"


def _invalid_price(value: dict[str, object]) -> None:
    bars = value["bars"]
    assert isinstance(bars, dict)
    rows = bars["SPY"]
    assert isinstance(rows, list)
    first = rows[0]
    assert isinstance(first, dict)
    first["c"] = -1


def _malformed_price(value: dict[str, object]) -> None:
    bars = value["bars"]
    assert isinstance(bars, dict)
    rows = bars["SPY"]
    assert isinstance(rows, list)
    first = rows[0]
    assert isinstance(first, dict)
    first["c"] = "not-a-price"


def test_request_contract_has_exact_all_and_raw_one_page_queries() -> None:
    adjusted = build_alpaca_request(
        HistoricalBarsRequest(
            Symbol("SPY"), HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL
        )
    )
    raw = build_alpaca_request(
        HistoricalBarsRequest(Symbol("SPY"), HistoricalPriceBasis.EXECUTION_RAW)
    )
    assert "adjustment=all" in adjusted.target
    assert "adjustment=raw" in raw.target
    assert "limit=10000" in adjusted.target
    assert "page_token" not in adjusted.target
    assert "start=2016-01-01T00%3A00%3A00Z" in adjusted.target
    assert "end=2023-12-31T23%3A59%3A59.999999Z" in adjusted.target
    assert DATA_START.isoformat() == "2016-01-01T00:00:00+00:00"
    assert DATA_END_EXCLUSIVE.isoformat() == "2024-01-01T00:00:00+00:00"


def test_compose_fixed_bundle_is_ordered_complete_and_deterministic() -> None:
    first_transport = _FakeTransport()
    first = compose_historical_bundle(first_transport)
    second = compose_historical_bundle(_FakeTransport())

    assert len(first_transport.calls) == 16
    assert [
        parse_qs(urlparse(item.target).query)["symbols"][0]
        for item in first_transport.calls
    ] == [*UNIVERSE, *UNIVERSE]
    assert [
        parse_qs(urlparse(item.target).query)["adjustment"][0]
        for item in first_transport.calls
    ] == ["all"] * 8 + ["raw"] * 8
    assert first.signal.identity == second.signal.identity
    assert first.execution.identity == second.execution.identity
    assert first.identity == second.identity
    assert len(first.signal.series) == len(first.execution.series) == 8
    assert all(len(item.bars) == 2012 for item in first.signal.series)
    assert all(len(item.bars) == 2012 for item in first.execution.series)
    assert (
        first.signal.series[0].bars[0].close
        != first.execution.series[0].bars[0].close
    )
    assert first.signal.to_dict()["price_basis"] == SIGNAL_BASIS
    assert first.execution.to_dict()["price_basis"] == EXECUTION_BASIS


def test_parser_and_composition_reject_continuation_immediately() -> None:
    request = HistoricalBarsRequest(
        Symbol("SPY"), HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL
    )
    with pytest.raises(HistoricalResearchError, match="continuation"):
        parse_alpaca_page(_body("SPY", basis="all", continuation="next"), request)

    transport = _FakeTransport(continuation="next")
    with pytest.raises(HistoricalResearchError, match="continuation"):
        compose_historical_bundle(transport)
    assert len(transport.calls) == 1


@pytest.mark.parametrize(
    ("failure", "rewrite"),
    [
        ("missing XNYS session", _missing_session),
        ("duplicate XNYS session", _duplicate_session),
        ("reordered XNYS session", _reordered_session),
        ("unexpected symbol", _unexpected_symbol),
        ("unexpected date", _unexpected_date),
        ("invalid price", _invalid_price),
        ("malformed price", _malformed_price),
    ],
)
def test_composition_rejects_bad_first_page_without_retry(
    failure: str,
    rewrite: Callable[[dict[str, object]], None],
) -> None:
    transport = _FakeTransport(
        mutate=lambda payload: _rewrite_body(payload, rewrite),
    )

    with pytest.raises(HistoricalResearchError, match="provider|coverage|series"):
        compose_historical_bundle(transport)
    assert failure
    assert len(transport.calls) == 1
