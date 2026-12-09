from __future__ import annotations

import io
import json
import ssl
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest

from trading_bot.market_calendar.nyse import NYSEMarketCalendar
from trading_bot.market_data.alpaca_http import (
    ALPACA_DATA_HOST,
    ALPACA_HTTPS_PORT,
    StdlibAlpacaHistoricalBarsTransport,
)
from trading_bot.portfolio_manager import operational_market_inputs as omi
from trading_bot.review_paper.alpaca_windows_credentials import (
    AlpacaCredentialReadError,
    ScopedAlpacaSecrets,
)

_NY = ZoneInfo("America/New_York")
_FAKE_KEY = "PKOPSTESTKEY1234567890"
_FAKE_SECRET = "SUPERSECRETOPSALPACAKEY9876543210"


def _bar_dict(
    session_date: date,
    base_price: Decimal,
    step: int,
    *,
    raw_offset: Decimal = Decimal("0"),
) -> dict[str, object]:
    ts_utc = datetime(
        session_date.year, session_date.month, session_date.day, 0, 0, tzinfo=_NY
    ).astimezone(UTC)
    open_p = (base_price + raw_offset + Decimal(step) * Decimal("0.05")).quantize(
        Decimal("0.01")
    )
    close_p = (open_p + Decimal("0.20")).quantize(Decimal("0.01"))
    return {
        "t": ts_utc.isoformat().replace("+00:00", "Z"),
        "o": float(open_p),
        "h": float(close_p + Decimal("0.40")),
        "l": float(open_p - Decimal("0.20")),
        "c": float(close_p),
        "v": 500_000 + step,
    }


class _FakeHttpsResponse:
    def __init__(self, status: int, body: bytes, request_id: str) -> None:
        self.status = status
        self._body = body
        self._pos = 0
        self._headers = [
            ("Content-Type", "application/json; charset=utf-8"),
            ("Content-Length", str(len(body))),
            ("X-Request-ID", request_id),
        ]

    def getheaders(self) -> list[tuple[str, str]]:
        return list(self._headers)

    def read(self, amount: int | None = None) -> bytes:
        if amount is None:
            chunk = self._body[self._pos :]
            self._pos = len(self._body)
            return chunk
        chunk = self._body[self._pos : self._pos + amount]
        self._pos += len(chunk)
        return chunk


class _FakeOperationalAlpacaHarness:
    """Fake HTTPSConnection under real StdlibAlpacaHistoricalBarsTransport."""

    def __init__(
        self,
        scope: omi.OperationalMarketInputScope,
        *,
        universe: tuple[str, ...] = omi.OPERATIONAL_UNIVERSE,
        paginate_symbol: str | None = None,
        cycle_symbol: str | None = None,
        drop_last_signal_for: str | None = None,
        inject_future_bar_for: str | None = None,
        bad_ohlc_for: str | None = None,
        fail_on_call: int | None = None,
        fail_kind: str = "http429",
    ) -> None:
        self._scope = scope
        self._universe = universe
        self._paginate_symbol = paginate_symbol
        self._cycle_symbol = cycle_symbol
        self._drop_last_signal_for = drop_last_signal_for
        self._inject_future_bar_for = inject_future_bar_for
        self._bad_ohlc_for = bad_ohlc_for
        self._fail_on_call = fail_on_call
        self._fail_kind = fail_kind
        self.calls: list[dict[str, object]] = []
        self.closed_connections = 0

    def __call__(
        self,
        host: str,
        port: int,
        *,
        timeout: float,
        context: ssl.SSLContext,
    ) -> object:
        assert host == ALPACA_DATA_HOST
        assert port == ALPACA_HTTPS_PORT
        assert timeout > 0
        assert isinstance(context, ssl.SSLContext)
        harness = self

        class _Conn:
            def __init__(self) -> None:
                self._response: _FakeHttpsResponse | None = None

            def request(
                self,
                method: str,
                url: str,
                body: bytes | None = None,
                headers: dict[str, str] | None = None,
            ) -> None:
                assert method == "GET"
                assert body is None
                assert headers is not None
                assert headers["APCA-API-KEY-ID"] == _FAKE_KEY
                assert headers["APCA-API-SECRET-KEY"] == _FAKE_SECRET
                call_num = len(harness.calls) + 1
                qs = parse_qs(urlsplit(url).query)
                harness.calls.append({"url": url, "qs": qs})

                if harness._fail_on_call == call_num:
                    if harness._fail_kind == "interrupt":
                        raise KeyboardInterrupt
                    err_body = b'{"code":42910000,"message":"rate limit"}'
                    self._response = _FakeHttpsResponse(
                        429, err_body, f"req-err-{call_num}"
                    )
                    return

                symbol = qs["symbols"][0]
                adjustment = qs["adjustment"][0]
                page_token = qs.get("page_token", [None])[0]
                sym_idx = harness._universe.index(symbol)
                base_price = Decimal("60.00") + Decimal(sym_idx * 15)

                if adjustment == "all":
                    sessions = list(harness._scope.expected_signal_sessions)
                    if harness._drop_last_signal_for == symbol:
                        sessions = sessions[:-1]
                    if harness._inject_future_bar_for == symbol:
                        sessions.append(
                            harness._scope.valuation_session + timedelta(days=1)
                        )
                    raw_offset = Decimal("0")
                else:
                    assert adjustment == "raw"
                    sessions = list(harness._scope.expected_execution_sessions)
                    raw_offset = Decimal("1.50")

                if harness._cycle_symbol == symbol and adjustment == "all":
                    chunk = sessions[:10]
                    next_token = "loop-token-1"
                    offset = 0
                elif harness._paginate_symbol == symbol and adjustment == "all":
                    mid = len(sessions) // 2
                    if page_token is None:
                        chunk = sessions[:mid]
                        next_token = f"{symbol}-page-2"
                        offset = 0
                    else:
                        assert page_token == f"{symbol}-page-2"
                        chunk = sessions[mid:]
                        next_token = None
                        offset = mid
                else:
                    chunk = sessions
                    next_token = None
                    offset = 0

                bars = [
                    _bar_dict(d, base_price, offset + i, raw_offset=raw_offset)
                    for i, d in enumerate(chunk)
                ]
                if harness._bad_ohlc_for == symbol and bars:
                    bars[0]["h"] = 1.0
                    bars[0]["l"] = 999.0

                raw = json.dumps(
                    {
                        "bars": {symbol: bars},
                        "next_page_token": next_token,
                        "currency": "USD",
                    },
                    separators=(",", ":"),
                ).encode("utf-8")
                req_id = f"req-{adjustment}-{symbol}-{call_num}"
                self._response = _FakeHttpsResponse(200, raw, req_id)

            def getresponse(self) -> _FakeHttpsResponse:
                assert self._response is not None
                return self._response

            def close(self) -> None:
                harness.closed_connections += 1

        return _Conn()


def test_resolve_scope_2026_post_october_dates_and_cutoffs() -> None:
    # 2026-12-07 (Monday) is well past the historical 2026-10-24 cutoff.
    # 2026-12-07 16:00 EST == 2026-12-07 21:00:00 UTC.
    as_of_closed = datetime(2026, 12, 7, 21, 0, 0, tzinfo=UTC)
    scope = omi.resolve_operational_market_input_scope(
        valuation_session=date(2026, 12, 7),
        as_of_utc=as_of_closed,
    )
    assert scope.valuation_session == date(2026, 12, 7)
    assert scope.signal_date == date(2026, 11, 30)
    assert scope.expected_execution_sessions == (date(2026, 12, 7),)
    assert scope.expected_signal_sessions[0] == scope.signal_start_session
    assert scope.expected_signal_sessions[-1] == date(2026, 12, 7)
    assert scope.expected_signal_sessions.index(date(2026, 11, 30)) == 252
    assert len(scope.expected_signal_sessions) == 253 + 5  # Dec 1, 2, 3, 4, 7

    # Month-end valuation session (2026-11-30 is last NYSE trading day of Nov 2026).
    month_end_scope = omi.resolve_operational_market_input_scope(
        valuation_session=date(2026, 11, 30),
        as_of_utc=datetime(2026, 11, 30, 21, 30, 0, tzinfo=UTC),
    )
    assert month_end_scope.signal_date == date(2026, 11, 30)
    assert len(month_end_scope.expected_signal_sessions) == omi.MIN_SIGNAL_SESSIONS

    # Unclosed / early-cutoff rejection (1 second before 16:00 EST).
    with pytest.raises(omi.OperationalMarketInputError, match="has not closed"):
        omi.resolve_operational_market_input_scope(
            valuation_session=date(2026, 12, 7),
            as_of_utc=datetime(2026, 12, 7, 20, 59, 59, tzinfo=UTC),
        )

    # Custom early-close calendar support (13:00 EST == 18:00 UTC on 2026-11-27).
    class _EarlyCloseCalendar(NYSEMarketCalendar):
        def session_close_utc(self, session_date: date) -> datetime:
            if session_date == date(2026, 11, 27):
                return datetime(2026, 11, 27, 18, 0, 0, tzinfo=UTC)
            return datetime.combine(session_date, time(16, 0), tzinfo=_NY).astimezone(
                UTC
            )

    early_scope = omi.resolve_operational_market_input_scope(
        valuation_session=date(2026, 11, 27),
        as_of_utc=datetime(2026, 11, 27, 18, 0, 0, tzinfo=UTC),
        calendar=_EarlyCloseCalendar(),
    )
    assert early_scope.valuation_session == date(2026, 11, 27)
    with pytest.raises(omi.OperationalMarketInputError, match="has not closed"):
        omi.resolve_operational_market_input_scope(
            valuation_session=date(2026, 11, 27),
            as_of_utc=datetime(2026, 11, 27, 17, 59, 59, tzinfo=UTC),
            calendar=_EarlyCloseCalendar(),
        )


def test_resolve_scope_rejects_non_trading_days_and_non_utc() -> None:
    # Sunday
    with pytest.raises(
        omi.OperationalMarketInputError, match="not an NYSE trading day"
    ):
        omi.resolve_operational_market_input_scope(
            valuation_session=date(2026, 12, 6),
            as_of_utc=datetime(2026, 12, 6, 22, 0, 0, tzinfo=UTC),
        )
    # Christmas holiday (2026-12-25 is Friday)
    with pytest.raises(
        omi.OperationalMarketInputError, match="not an NYSE trading day"
    ):
        omi.resolve_operational_market_input_scope(
            valuation_session=date(2026, 12, 25),
            as_of_utc=datetime(2026, 12, 25, 22, 0, 0, tzinfo=UTC),
        )
    # Naive datetime
    with pytest.raises(omi.OperationalMarketInputError, match="timezone-aware UTC"):
        omi.resolve_operational_market_input_scope(
            valuation_session=date(2026, 12, 7),
            as_of_utc=datetime(2026, 12, 7, 22, 0, 0),
        )
    # Non-UTC offset
    with pytest.raises(omi.OperationalMarketInputError, match="UTC offset"):
        omi.resolve_operational_market_input_scope(
            valuation_session=date(2026, 12, 7),
            as_of_utc=datetime(2026, 12, 7, 17, 0, 0, tzinfo=_NY),
        )


def test_dual_basis_acquisition_request_order_pagination_and_offline_admission(
    tmp_path: Path,
) -> None:
    valuation = date(2026, 12, 7)
    as_of = datetime(2026, 12, 7, 22, 0, 0, tzinfo=UTC)
    scope = omi.resolve_operational_market_input_scope(
        valuation_session=valuation, as_of_utc=as_of
    )
    harness = _FakeOperationalAlpacaHarness(scope, paginate_symbol="SPY")
    created_secrets: list[ScopedAlpacaSecrets] = []
    request_existed_before_creds = False
    out_dir = tmp_path / "ops-packet-2026-12-07"

    def _secrets_factory() -> ScopedAlpacaSecrets:
        nonlocal request_existed_before_creds
        request_existed_before_creds = (out_dir / "acquisition-request.json").is_file()
        s = ScopedAlpacaSecrets(_FAKE_KEY, _FAKE_SECRET)
        created_secrets.append(s)
        return s

    summary = omi.acquire_operational_dual_basis_market_inputs(
        output_dir=out_dir,
        valuation_session=valuation,
        as_of_utc=as_of,
        owner_consent=True,
        agreement_acknowledged=True,
        secrets_factory=_secrets_factory,
        transport_factory=lambda: StdlibAlpacaHistoricalBarsTransport(
            connection_factory=harness
        ),
    )

    assert request_existed_before_creds is True
    assert len(created_secrets) == 1
    assert created_secrets[0]._closed is True
    assert created_secrets[0]._key == "" and created_secrets[0]._secret == ""

    # 8 signal symbols (SPY paginated into 2 pages -> 9 calls) + 8 raw -> 17 calls.
    assert len(harness.calls) == 17
    assert summary["requests_attempted"] == 17
    assert summary["requests_completed"] == 17
    assert summary["total_pages"] == 17
    assert summary["admitted"] is False
    assert summary["live_trading_approved"] is False
    assert summary["raw_responses_retained"] is False

    # Verify exact request order & pinned query params.
    signal_calls = harness.calls[:9]
    exec_calls = harness.calls[9:]
    assert [c["qs"]["symbols"][0] for c in signal_calls] == [
        "SPY",
        "SPY",
        "QQQ",
        "IWM",
        "EFA",
        "EEM",
        "TLT",
        "GLD",
        "PDBC",
    ]
    assert [c["qs"]["symbols"][0] for c in exec_calls] == list(omi.OPERATIONAL_UNIVERSE)
    for call in signal_calls:
        qs = call["qs"]
        assert qs["adjustment"] == ["all"]
        assert qs["feed"] == ["sip"]
        assert qs["currency"] == ["USD"]
        assert qs["asof"] == ["-"]
        assert qs["sort"] == ["asc"]
        assert qs["limit"] == ["10000"]
        assert qs["timeframe"] == ["1Day"]
        assert qs["start"] == [f"{scope.signal_start_session.isoformat()}T00:00:00Z"]
        assert qs["end"] == ["2026-12-07T23:59:59.999999Z"]
    for call in exec_calls:
        qs = call["qs"]
        assert qs["adjustment"] == ["raw"]
        assert qs["start"] == ["2026-12-07T00:00:00Z"]
        assert qs["end"] == ["2026-12-07T23:59:59.999999Z"]

    # Ensure secrets are never written to any packet file.
    for path in out_dir.iterdir():
        text = path.read_text(encoding="utf-8")
        assert _FAKE_KEY not in text and _FAKE_SECRET not in text

    # Create-once destination rejects overwrite.
    with pytest.raises(omi.OperationalMarketInputError, match="create-once"):
        omi.acquire_operational_dual_basis_market_inputs(
            output_dir=out_dir,
            valuation_session=valuation,
            as_of_utc=as_of,
            owner_consent=True,
            agreement_acknowledged=True,
            secrets_factory=_secrets_factory,
            transport_factory=lambda: StdlibAlpacaHistoricalBarsTransport(
                connection_factory=harness
            ),
        )

    # Offline admission succeeds and preserves dual-basis separation.
    admission, packet = omi.admit_operational_market_input_packet(
        out_dir,
        as_of_utc=datetime(
            2026, 12, 8, 15, 0, 0, tzinfo=UTC
        ),  # Tue morning before close
    )
    assert admission.shadow_market_inputs_admitted is True
    assert admission.live_trading_approved is False
    assert admission.provider_signature_claimed is False
    assert admission.capture_vintage == "CAPTURE_TIME_REVISED_NO_PIT_VINTAGE"
    assert admission.corporate_actions_included is False
    assert admission.valuation_session == valuation
    assert admission.signal_date == date(2026, 11, 30)
    assert (
        admission.packet_identity
        == packet.packet_identity
        == summary["packet_identity"]
    )
    assert (
        admission.manifest_identity
        == packet.manifest_identity
        == summary["manifest_identity"]
    )
    assert (
        packet.execution_bar_for("SPY").close
        != packet.signal_series_for("SPY").bars[-1].close
    )

    # Freshness: 1 completed session later (Tue after close) passes with
    # default max_age_sessions=1, but fails with max_age_sessions=0.
    omi.admit_operational_market_input_packet(
        out_dir,
        as_of_utc=datetime(2026, 12, 8, 21, 30, 0, tzinfo=UTC),
        max_age_sessions=1,
    )
    with pytest.raises(omi.OperationalMarketInputError, match="stale"):
        omi.admit_operational_market_input_packet(
            out_dir,
            as_of_utc=datetime(2026, 12, 8, 21, 30, 0, tzinfo=UTC),
            max_age_sessions=0,
        )
    # 2 completed sessions later (Wed after close) fails default max_age_sessions=1.
    with pytest.raises(omi.OperationalMarketInputError, match="stale"):
        omi.admit_operational_market_input_packet(
            out_dir,
            as_of_utc=datetime(2026, 12, 9, 21, 30, 0, tzinfo=UTC),
        )


def test_secrets_cleanup_on_errors_and_keyboard_interrupt(tmp_path: Path) -> None:
    valuation = date(2026, 12, 7)
    as_of = datetime(2026, 12, 7, 22, 0, 0, tzinfo=UTC)
    scope = omi.resolve_operational_market_input_scope(
        valuation_session=valuation, as_of_utc=as_of
    )

    # 1. Credential failure writes request first + FAILED outcome.
    dir_cred = tmp_path / "fail-cred"
    with pytest.raises(omi.OperationalMarketInputError, match="credential"):
        omi.acquire_operational_dual_basis_market_inputs(
            output_dir=dir_cred,
            valuation_session=valuation,
            as_of_utc=as_of,
            owner_consent=True,
            agreement_acknowledged=True,
            secrets_factory=lambda: (_ for _ in ()).throw(
                AlpacaCredentialReadError("missing")
            ),
            transport_factory=StdlibAlpacaHistoricalBarsTransport,
        )
    assert (dir_cred / "acquisition-request.json").is_file()
    out_cred = json.loads((dir_cred / "acquisition-outcome.json").read_text("utf-8"))
    assert out_cred["status"] == "FAILED"
    assert out_cred["admitted"] is False
    assert out_cred["requests_attempted"] == 0

    # 2. HTTP 429 mid-run closes secrets and writes FAILED outcome.
    secret_429 = ScopedAlpacaSecrets(_FAKE_KEY, _FAKE_SECRET)
    harness_429 = _FakeOperationalAlpacaHarness(
        scope, fail_on_call=3, fail_kind="http429"
    )
    dir_429 = tmp_path / "fail-429"
    with pytest.raises(omi.OperationalMarketInputError, match="429"):
        omi.acquire_operational_dual_basis_market_inputs(
            output_dir=dir_429,
            valuation_session=valuation,
            as_of_utc=as_of,
            owner_consent=True,
            agreement_acknowledged=True,
            secrets_factory=lambda: secret_429,
            transport_factory=lambda: StdlibAlpacaHistoricalBarsTransport(
                connection_factory=harness_429
            ),
        )
    assert secret_429._closed is True
    assert secret_429._key == "" and secret_429._secret == ""
    out_429 = json.loads((dir_429 / "acquisition-outcome.json").read_text("utf-8"))
    assert out_429["status"] == "FAILED"
    assert out_429["requests_attempted"] == 3
    assert out_429["requests_completed"] == 2
    assert out_429["admitted"] is False

    # 3. KeyboardInterrupt mid-run closes secrets and writes CANCELLED_AMBIGUOUS.
    secret_int = ScopedAlpacaSecrets(_FAKE_KEY, _FAKE_SECRET)
    harness_int = _FakeOperationalAlpacaHarness(
        scope, fail_on_call=2, fail_kind="interrupt"
    )
    dir_int = tmp_path / "fail-interrupt"
    with pytest.raises(KeyboardInterrupt):
        omi.acquire_operational_dual_basis_market_inputs(
            output_dir=dir_int,
            valuation_session=valuation,
            as_of_utc=as_of,
            owner_consent=True,
            agreement_acknowledged=True,
            secrets_factory=lambda: secret_int,
            transport_factory=lambda: StdlibAlpacaHistoricalBarsTransport(
                connection_factory=harness_int
            ),
        )
    assert secret_int._closed is True
    assert secret_int._key == "" and secret_int._secret == ""
    out_int = json.loads((dir_int / "acquisition-outcome.json").read_text("utf-8"))
    assert out_int["status"] == "CANCELLED_AMBIGUOUS"
    assert out_int["requests_attempted"] == 2
    assert out_int["requests_completed"] == 1
    assert out_int["admitted"] is False


def test_pagination_cycle_missing_session_future_bar_and_bad_ohlc_fail_closed(
    tmp_path: Path,
) -> None:
    valuation = date(2026, 12, 7)
    as_of = datetime(2026, 12, 7, 22, 0, 0, tzinfo=UTC)
    scope = omi.resolve_operational_market_input_scope(
        valuation_session=valuation, as_of_utc=as_of
    )

    cases = [
        ("cycle", {"cycle_symbol": "QQQ"}, "pagination cycle"),
        ("missing", {"drop_last_signal_for": "IWM"}, "session coverage mismatch"),
        ("future", {"inject_future_bar_for": "EFA"}, "future or post-valuation"),
        ("ohlc", {"bad_ohlc_for": "TLT"}, "high cannot be below low"),
    ]
    for name, kwargs, pattern in cases:
        harness = _FakeOperationalAlpacaHarness(scope, **kwargs)
        sec = ScopedAlpacaSecrets(_FAKE_KEY, _FAKE_SECRET)
        with pytest.raises(omi.OperationalMarketInputError, match=pattern):
            omi.acquire_operational_dual_basis_market_inputs(
                output_dir=tmp_path / f"case-{name}",
                valuation_session=valuation,
                as_of_utc=as_of,
                owner_consent=True,
                agreement_acknowledged=True,
                secrets_factory=lambda s=sec: s,
                transport_factory=lambda h=harness: StdlibAlpacaHistoricalBarsTransport(
                    connection_factory=h
                ),
            )
        assert sec._closed is True


def test_offline_admission_tamper_checks(tmp_path: Path) -> None:
    valuation = date(2026, 12, 7)
    as_of = datetime(2026, 12, 7, 22, 0, 0, tzinfo=UTC)
    scope = omi.resolve_operational_market_input_scope(
        valuation_session=valuation, as_of_utc=as_of
    )

    def _make_packet(name: str) -> Path:
        p = tmp_path / name
        harness = _FakeOperationalAlpacaHarness(scope)
        omi.acquire_operational_dual_basis_market_inputs(
            output_dir=p,
            valuation_session=valuation,
            as_of_utc=as_of,
            owner_consent=True,
            agreement_acknowledged=True,
            secrets_factory=lambda: ScopedAlpacaSecrets(_FAKE_KEY, _FAKE_SECRET),
            transport_factory=lambda: StdlibAlpacaHistoricalBarsTransport(
                connection_factory=harness
            ),
        )
        return p

    # 1. Tampered signal-dataset.json
    p_sig = _make_packet("tamper-signal")
    sig_path = p_sig / "signal-dataset.json"
    sig_path.write_text(sig_path.read_text("utf-8") + " ", encoding="utf-8")
    with pytest.raises(omi.OperationalMarketInputError, match="signal-dataset.json"):
        omi.admit_operational_market_input_packet(p_sig, as_of_utc=as_of)

    # 2. Tampered execution-dataset.json
    p_exe = _make_packet("tamper-exec")
    exe_path = p_exe / "execution-dataset.json"
    exe_path.write_text(exe_path.read_text("utf-8") + " ", encoding="utf-8")
    with pytest.raises(omi.OperationalMarketInputError, match="execution-dataset.json"):
        omi.admit_operational_market_input_packet(p_exe, as_of_utc=as_of)

    # 3. Tampered manifest_identity
    p_man = _make_packet("tamper-manifest")
    man_path = p_man / "operational-market-inputs-manifest.json"
    man = json.loads(man_path.read_text("utf-8"))
    man["manifest_identity"] = "00000000-0000-0000-0000-000000000000"
    man_path.write_text(json.dumps(man), encoding="utf-8")
    with pytest.raises(omi.OperationalMarketInputError, match="manifest_identity"):
        omi.admit_operational_market_input_packet(p_man, as_of_utc=as_of)

    # 4. Non-COMPLETED acquisition-outcome.json
    p_out = _make_packet("tamper-outcome")
    out_path = p_out / "acquisition-outcome.json"
    out = json.loads(out_path.read_text("utf-8"))
    out["status"] = "FAILED"
    out_path.write_text(json.dumps(out), encoding="utf-8")
    with pytest.raises(omi.OperationalMarketInputError, match="COMPLETED"):
        omi.admit_operational_market_input_packet(p_out, as_of_utc=as_of)


def test_cli_help_inert_and_admit_dir_offline(tmp_path: Path) -> None:
    # --help exits cleanly with 0 and performs zero I/O.
    with pytest.raises(SystemExit) as exc_info:
        omi.main(["--help"])
    assert exc_info.value.code == 0

    # Missing consent flags fails closed.
    with pytest.raises(SystemExit) as exc_err:
        omi.main(
            [
                "--execute-alpaca-acquisition",
                "--output-dir",
                str(tmp_path / "blocked"),
                "--valuation-session",
                "2026-12-07",
                "--as-of-utc",
                "2026-12-07T22:00:00Z",
            ]
        )
    assert exc_err.value.code != 0
    assert not (tmp_path / "blocked").exists()

    # Full CLI execute + offline --admit-dir roundtrip.
    valuation = date(2026, 12, 7)
    as_of = datetime(2026, 12, 7, 22, 0, 0, tzinfo=UTC)
    scope = omi.resolve_operational_market_input_scope(
        valuation_session=valuation, as_of_utc=as_of
    )
    harness = _FakeOperationalAlpacaHarness(scope)
    pkt_dir = tmp_path / "cli-pkt"
    out_acq = io.StringIO()
    code_acq = omi.main(
        [
            "--execute-alpaca-acquisition",
            "--owner-consent",
            "--agreement-acknowledged",
            "--output-dir",
            str(pkt_dir),
            "--valuation-session",
            "2026-12-07",
            "--as-of-utc",
            "2026-12-07T22:00:00Z",
        ],
        stream=out_acq,
        secrets_factory=lambda: ScopedAlpacaSecrets(_FAKE_KEY, _FAKE_SECRET),
        transport_factory=lambda: StdlibAlpacaHistoricalBarsTransport(
            connection_factory=harness
        ),
    )
    assert code_acq == 0
    acq_json = json.loads(out_acq.getvalue())
    assert acq_json["admitted"] is False

    out_admit = io.StringIO()
    code_admit = omi.main(
        [
            "--admit-dir",
            str(pkt_dir),
            "--as-of-utc",
            "2026-12-07T22:00:00Z",
        ],
        stream=out_admit,
    )
    assert code_admit == 0
    admit_json = json.loads(out_admit.getvalue())
    assert admit_json["shadow_market_inputs_admitted"] is True
    assert admit_json["live_trading_approved"] is False
    assert admit_json["packet_identity"] == acq_json["packet_identity"]


def test_validate_operational_universe_defaults_normalization_and_rejections() -> None:
    assert omi.MAX_OPERATIONAL_UNIVERSE_SIZE == 20
    assert omi.validate_operational_universe(None) == omi.OPERATIONAL_UNIVERSE
    assert omi.validate_operational_universe([" spy ", "aapl", "BRK.B", "msft"]) == (
        "SPY",
        "AAPL",
        "BRK.B",
        "MSFT",
    )

    invalid_inputs: list[object] = [
        "SPY,AAPL",
        b"SPY",
        {"SPY", "AAPL"},
        [],
        (),
        [f"SYM{i}" for i in range(omi.MAX_OPERATIONAL_UNIVERSE_SIZE + 1)],
        ["SPY", "spy"],
        ["AAPL", "AAPL"],
        ["", "SPY"],
        ["   ", "SPY"],
        ["SPY/USD"],
        ["BAD$TICK"],
        ["TOOLONGTICKER"],
        [123],
    ]
    for bad in invalid_inputs:
        with pytest.raises(omi.OperationalMarketInputError):
            omi.validate_operational_universe(bad)  # type: ignore[arg-type]


def test_custom_universe_acquisition_admission_and_cli_roundtrip(
    tmp_path: Path,
) -> None:
    custom_universe = ("SPY", "AAPL", "MSFT", "NVDA", "GLD", "TLT")
    valuation = date(2026, 12, 7)
    as_of = datetime(2026, 12, 7, 22, 0, 0, tzinfo=UTC)
    scope = omi.resolve_operational_market_input_scope(
        valuation_session=valuation, as_of_utc=as_of
    )
    harness = _FakeOperationalAlpacaHarness(scope, universe=custom_universe)
    out_dir = tmp_path / "custom-6-pkt"

    summary = omi.acquire_operational_dual_basis_market_inputs(
        output_dir=out_dir,
        valuation_session=valuation,
        as_of_utc=as_of,
        owner_consent=True,
        agreement_acknowledged=True,
        universe=custom_universe,
        secrets_factory=lambda: ScopedAlpacaSecrets(_FAKE_KEY, _FAKE_SECRET),
        transport_factory=lambda: StdlibAlpacaHistoricalBarsTransport(
            connection_factory=harness
        ),
    )

    assert len(harness.calls) == 12
    assert summary["universe"] == list(custom_universe)
    assert [c["qs"]["symbols"][0] for c in harness.calls[:6]] == list(custom_universe)
    assert [c["qs"]["symbols"][0] for c in harness.calls[6:]] == list(custom_universe)

    for fname in (
        "acquisition-request.json",
        "signal-dataset.json",
        "execution-dataset.json",
        "operational-market-inputs-manifest.json",
    ):
        doc = json.loads((out_dir / fname).read_text(encoding="utf-8"))
        assert doc["universe"] == list(custom_universe)

    # Default admission rejects non-OPERATIONAL_UNIVERSE fail-closed.
    with pytest.raises(omi.OperationalMarketInputError, match="OPERATIONAL_UNIVERSE"):
        omi.admit_operational_market_input_packet(out_dir, as_of_utc=as_of)

    # Wrong expected_universe order fails closed.
    with pytest.raises(omi.OperationalMarketInputError, match="expected_universe"):
        omi.admit_operational_market_input_packet(
            out_dir,
            as_of_utc=as_of,
            expected_universe=("SPY", "AAPL", "MSFT", "NVDA", "TLT", "GLD"),
        )

    # Admission with explicit expected_universe succeeds.
    adm_exp, pkt_exp = omi.admit_operational_market_input_packet(
        out_dir,
        as_of_utc=as_of,
        expected_universe=custom_universe,
    )
    assert pkt_exp.universe == custom_universe
    assert (
        adm_exp.packet_identity == pkt_exp.packet_identity == summary["packet_identity"]
    )
    assert (
        pkt_exp.execution_bar_for("NVDA").close
        != pkt_exp.signal_series_for("NVDA").bars[-1].close
    )

    # Admission with allow_custom_universe=True succeeds identically.
    adm_auto, pkt_auto = omi.admit_operational_market_input_packet(
        out_dir,
        as_of_utc=as_of,
        allow_custom_universe=True,
    )
    assert pkt_auto.universe == custom_universe
    assert adm_auto.packet_identity == adm_exp.packet_identity

    # Tampered acquisition-request.json universe fails closed.
    req_path = out_dir / "acquisition-request.json"
    orig_req = req_path.read_text(encoding="utf-8")
    req_obj = json.loads(orig_req)
    req_obj["universe"] = list(omi.OPERATIONAL_UNIVERSE)
    req_path.write_text(json.dumps(req_obj), encoding="utf-8")
    with pytest.raises(
        omi.OperationalMarketInputError, match="acquisition-request.json"
    ):
        omi.admit_operational_market_input_packet(
            out_dir, as_of_utc=as_of, allow_custom_universe=True
        )
    req_path.write_text(orig_req, encoding="utf-8")

    # CLI roundtrip with --universe and --allow-custom-universe.
    cli_dir = tmp_path / "cli-custom-6"
    cli_harness = _FakeOperationalAlpacaHarness(scope, universe=custom_universe)
    out_acq = io.StringIO()
    code_acq = omi.main(
        [
            "--execute-alpaca-acquisition",
            "--owner-consent",
            "--agreement-acknowledged",
            "--output-dir",
            str(cli_dir),
            "--valuation-session",
            "2026-12-07",
            "--as-of-utc",
            "2026-12-07T22:00:00Z",
            "--universe",
            "SPY,AAPL,MSFT,NVDA,GLD,TLT",
        ],
        stream=out_acq,
        secrets_factory=lambda: ScopedAlpacaSecrets(_FAKE_KEY, _FAKE_SECRET),
        transport_factory=lambda: StdlibAlpacaHistoricalBarsTransport(
            connection_factory=cli_harness
        ),
    )
    assert code_acq == 0
    acq_json = json.loads(out_acq.getvalue())
    assert acq_json["universe"] == list(custom_universe)

    out_admit_exp = io.StringIO()
    assert (
        omi.main(
            [
                "--admit-dir",
                str(cli_dir),
                "--as-of-utc",
                "2026-12-07T22:00:00Z",
                "--universe",
                "SPY,AAPL,MSFT,NVDA,GLD,TLT",
            ],
            stream=out_admit_exp,
        )
        == 0
    )
    assert (
        json.loads(out_admit_exp.getvalue())["packet_identity"]
        == acq_json["packet_identity"]
    )

    out_admit_custom = io.StringIO()
    assert (
        omi.main(
            [
                "--admit-dir",
                str(cli_dir),
                "--as-of-utc",
                "2026-12-07T22:00:00Z",
                "--allow-custom-universe",
            ],
            stream=out_admit_custom,
        )
        == 0
    )
    assert (
        json.loads(out_admit_custom.getvalue())["packet_identity"]
        == acq_json["packet_identity"]
    )

    # CLI rejects invalid --universe and misused --allow-custom-universe.
    with pytest.raises(SystemExit):
        omi.main(
            [
                "--admit-dir",
                str(cli_dir),
                "--as-of-utc",
                "2026-12-07T22:00:00Z",
                "--universe",
                "SPY,SPY",
            ]
        )
    with pytest.raises(SystemExit):
        omi.main(
            [
                "--execute-alpaca-acquisition",
                "--owner-consent",
                "--agreement-acknowledged",
                "--output-dir",
                str(tmp_path / "cli-rejected"),
                "--valuation-session",
                "2026-12-07",
                "--as-of-utc",
                "2026-12-07T22:00:00Z",
                "--allow-custom-universe",
            ]
        )


def test_default_operational_universe_identity_determinism_and_symbol_guards(
    tmp_path: Path,
) -> None:
    valuation = date(2026, 12, 7)
    as_of = datetime(2026, 12, 7, 22, 0, 0, tzinfo=UTC)
    scope = omi.resolve_operational_market_input_scope(
        valuation_session=valuation, as_of_utc=as_of
    )
    harness = _FakeOperationalAlpacaHarness(scope)
    pkt_dir = tmp_path / "default-det"
    summary = omi.acquire_operational_dual_basis_market_inputs(
        output_dir=pkt_dir,
        valuation_session=valuation,
        as_of_utc=as_of,
        owner_consent=True,
        agreement_acknowledged=True,
        secrets_factory=lambda: ScopedAlpacaSecrets(_FAKE_KEY, _FAKE_SECRET),
        transport_factory=lambda: StdlibAlpacaHistoricalBarsTransport(
            connection_factory=harness
        ),
    )
    admission, packet = omi.admit_operational_market_input_packet(
        pkt_dir, as_of_utc=as_of
    )
    assert packet.universe == omi.OPERATIONAL_UNIVERSE
    expected_legacy_packet_id = omi._derive_uuid5(
        "dual-basis-packet",
        (
            scope.valuation_session.isoformat(),
            scope.signal_date.isoformat(),
            scope.signal_start_session.isoformat(),
            admission.manifest_identity,
            admission.signal_dataset_identity,
            admission.execution_dataset_identity,
        ),
    )
    assert (
        admission.packet_identity
        == expected_legacy_packet_id
        == summary["packet_identity"]
    )

    # OperationalDailyBar/Series accept valid equity tickers and reject bad ones.
    ts = datetime(2026, 12, 7, 5, 0, 0, tzinfo=UTC)
    bar_aapl = omi.OperationalDailyBar(
        symbol="AAPL",
        session_date=valuation,
        timestamp=ts,
        open=Decimal("200"),
        high=Decimal("205"),
        low=Decimal("199"),
        close=Decimal("203"),
        volume=1000,
    )
    assert bar_aapl.symbol == "AAPL"
    series_aapl = omi.OperationalSymbolSeries(
        symbol="AAPL",
        price_basis=omi.OPERATIONAL_EXECUTION_PRICE_BASIS,
        bars=(bar_aapl,),
    )
    assert series_aapl.symbol == "AAPL"

    with pytest.raises(omi.OperationalMarketInputError):
        omi.OperationalDailyBar(
            symbol="BAD!",
            session_date=valuation,
            timestamp=ts,
            open=Decimal("200"),
            high=Decimal("205"),
            low=Decimal("199"),
            close=Decimal("203"),
            volume=1000,
        )
    with pytest.raises(omi.OperationalMarketInputError):
        omi.OperationalDailyBar(
            symbol="aapl",
            session_date=valuation,
            timestamp=ts,
            open=Decimal("200"),
            high=Decimal("205"),
            low=Decimal("199"),
            close=Decimal("203"),
            volume=1000,
        )

    # OperationalDualBasisPacket rejects mismatched signal/execution symbol order.
    with pytest.raises(
        omi.OperationalMarketInputError, match="identical ordered universe"
    ):
        omi.OperationalDualBasisPacket(
            packet_identity=packet.packet_identity,
            manifest_identity=packet.manifest_identity,
            scope=packet.scope,
            signal_bars=packet.signal_bars,
            execution_bars=tuple(reversed(packet.execution_bars)),
            signal_dataset_identity=packet.signal_dataset_identity,
            signal_dataset_sha256=packet.signal_dataset_sha256,
            execution_dataset_identity=packet.execution_dataset_identity,
            execution_dataset_sha256=packet.execution_dataset_sha256,
            manifest_sha256=packet.manifest_sha256,
        )


def test_cli_valuation_session_auto_pre_and_post_midnight_utc(tmp_path: Path) -> None:
    # Pre-midnight UTC on Monday 2026-12-07 resolves to prior settled session
    # (Friday 2026-12-04).
    as_of_pre = datetime(2026, 12, 7, 22, 0, 0, tzinfo=UTC)
    scope_pre = omi.resolve_operational_market_input_scope(
        valuation_session=date(2026, 12, 4), as_of_utc=as_of_pre
    )
    harness_pre = _FakeOperationalAlpacaHarness(scope_pre)
    out_pre = io.StringIO()
    code_pre = omi.main(
        [
            "--execute-alpaca-acquisition",
            "--owner-consent",
            "--agreement-acknowledged",
            "--output-dir",
            str(tmp_path / "auto-pre"),
            "--valuation-session",
            "auto",
            "--as-of-utc",
            "2026-12-07T22:00:00Z",
        ],
        stream=out_pre,
        secrets_factory=lambda: ScopedAlpacaSecrets(_FAKE_KEY, _FAKE_SECRET),
        transport_factory=lambda: StdlibAlpacaHistoricalBarsTransport(
            connection_factory=harness_pre
        ),
    )
    assert code_pre == 0
    summary_pre = json.loads(out_pre.getvalue())
    assert summary_pre["valuation_session"] == "2026-12-04"

    # Post-midnight UTC on Tuesday 2026-12-08 (case-insensitive AUTO) resolves
    # to Monday 2026-12-07.
    as_of_post = datetime(2026, 12, 8, 0, 5, 0, tzinfo=UTC)
    scope_post = omi.resolve_operational_market_input_scope(
        valuation_session=date(2026, 12, 7), as_of_utc=as_of_post
    )
    harness_post = _FakeOperationalAlpacaHarness(scope_post)
    out_post = io.StringIO()
    code_post = omi.main(
        [
            "--execute-alpaca-acquisition",
            "--owner-consent",
            "--agreement-acknowledged",
            "--output-dir",
            str(tmp_path / "auto-post"),
            "--valuation-session",
            "AUTO",
            "--as-of-utc",
            "2026-12-08T00:05:00Z",
        ],
        stream=out_post,
        secrets_factory=lambda: ScopedAlpacaSecrets(_FAKE_KEY, _FAKE_SECRET),
        transport_factory=lambda: StdlibAlpacaHistoricalBarsTransport(
            connection_factory=harness_post
        ),
    )
    assert code_post == 0
    summary_post = json.loads(out_post.getvalue())
    assert summary_post["valuation_session"] == "2026-12-07"
