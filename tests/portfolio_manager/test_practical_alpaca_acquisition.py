from __future__ import annotations

import io
import json
import ssl
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest

from trading_bot.experiments import (
    arch149_monthly_defensive_rotation_confirmation as conf_eval,
)
from trading_bot.experiments.filtered_trend_data import UNIVERSE
from trading_bot.market_data.alpaca_http import (
    ALPACA_DATA_HOST,
    ALPACA_HTTPS_PORT,
    StdlibAlpacaHistoricalBarsTransport,
)
from trading_bot.portfolio_manager import practical_alpaca_acquisition as acq
from trading_bot.portfolio_manager.a147_warmup_replacement import expected_session_dates
from trading_bot.review_paper.alpaca_windows_credentials import (
    AlpacaCredentialReadError,
    ScopedAlpacaSecrets,
)

_NY = ZoneInfo("America/New_York")
_FAKE_KEY = "PKTESTKEYID1234567890"
_FAKE_SECRET = "SUPERSECRETALPACAKEYVALUE9876543210"


def _synthetic_bar_dict(
    session_date: date, base_price: Decimal, step: int
) -> dict[str, object]:
    ts_utc = datetime(
        session_date.year, session_date.month, session_date.day, 0, 0, tzinfo=_NY
    ).astimezone(UTC)
    open_p = (base_price + Decimal(step) * Decimal("0.05")).quantize(Decimal("0.01"))
    close_p = (open_p + Decimal("0.25")).quantize(Decimal("0.01"))
    return {
        "t": ts_utc.isoformat().replace("+00:00", "Z"),
        "o": float(open_p),
        "h": float(close_p + Decimal("0.50")),
        "l": float(open_p - Decimal("0.25")),
        "c": float(close_p),
        "v": 1_000_000 + step,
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


class _FakeHttpsConnectionHarness:
    """Substitutes only the HTTPSConnection socket boundary under the real
    StdlibAlpacaHistoricalBarsTransport.execute() and ScopedAlpacaSecrets."""

    def __init__(
        self,
        sessions_by_stage: dict[str, tuple[date, ...]],
        *,
        fail_on_call: int | None = None,
        fail_kind: str = "http429",
    ) -> None:
        self._sessions = sessions_by_stage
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
                harness.calls.append({"method": method, "url": url})
                if harness._fail_on_call == call_num:
                    if harness._fail_kind == "interrupt":
                        raise KeyboardInterrupt
                    if harness._fail_kind == "http429":
                        err_body = b'{"code":42910000,"message":"rate limit"}'
                        self._response = _FakeHttpsResponse(
                            429, err_body, f"req-err-{call_num}"
                        )
                        return
                qs = parse_qs(urlsplit(url).query)
                symbol = qs["symbols"][0]
                start = qs["start"][0]
                stage = "warmup" if start.startswith("2016-") else "confirmation"
                sessions = harness._sessions[stage]
                mid = len(sessions) // 2
                page_token = qs.get("page_token", [None])[0]
                sym_idx = UNIVERSE.index(symbol)
                base_price = Decimal("50.00") + Decimal(sym_idx * 10)
                if page_token is None:
                    chunk = sessions[:mid]
                    next_token = f"{stage}-{symbol}-p2"
                    offset = 0
                else:
                    assert page_token == f"{stage}-{symbol}-p2"
                    chunk = sessions[mid:]
                    next_token = None
                    offset = mid
                bars = [
                    _synthetic_bar_dict(d, base_price, offset + i)
                    for i, d in enumerate(chunk)
                ]
                raw = json.dumps(
                    {"bars": {symbol: bars}, "next_page_token": next_token},
                    separators=(",", ":"),
                ).encode("utf-8")
                req_id = f"req-{stage}-{symbol}-{'p2' if page_token else 'p1'}"
                self._response = _FakeHttpsResponse(200, raw, req_id)

            def getresponse(self) -> _FakeHttpsResponse:
                assert self._response is not None
                return self._response

            def close(self) -> None:
                harness.closed_connections += 1

        return _Conn()


def test_default_alpaca_production_composition_warmup_confirmation_and_evaluator_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Section 3 & 5: real main -> real ScopedAlpacaSecrets -> real
    StdlibAlpacaHistoricalBarsTransport.execute() -> fake HTTPSConnection ->
    admission -> replay parity with existing A149 confirmation evaluator."""
    warmup_sessions = expected_session_dates()
    conf_sessions = acq._confirmation_session_dates()
    assert len(warmup_sessions) == 2012
    assert warmup_sessions[0].year == 2016 and warmup_sessions[-1].year == 2023
    assert conf_sessions[0].year == 2024 and conf_sessions[-1].year == 2025

    harness = _FakeHttpsConnectionHarness(
        {"warmup": warmup_sessions, "confirmation": conf_sessions}
    )
    created_secrets: list[ScopedAlpacaSecrets] = []

    def _fake_secrets_provider() -> ScopedAlpacaSecrets:
        s = ScopedAlpacaSecrets(_FAKE_KEY, _FAKE_SECRET)
        created_secrets.append(s)
        return s

    def _real_transport_factory() -> StdlibAlpacaHistoricalBarsTransport:
        return StdlibAlpacaHistoricalBarsTransport(connection_factory=harness)

    # 1. Warmup acquisition through real default transport + ScopedAlpacaSecrets.
    warmup_dir = tmp_path / "warmup-packet"
    out_w = io.StringIO()
    code_w = acq.main(
        [
            "--stage",
            "warmup",
            "--execute-alpaca-acquisition",
            "--owner-consent",
            "--agreement-acknowledged",
            "--output-dir",
            str(warmup_dir),
        ],
        stream=out_w,
        transport_factory=_real_transport_factory,
        secrets_provider=_fake_secrets_provider,
    )
    assert code_w == 0
    assert len(created_secrets) == 1
    assert created_secrets[0]._closed is True
    assert created_secrets[0]._key == "" and created_secrets[0]._secret == ""
    assert harness.closed_connections == 16
    raw_out = out_w.getvalue()
    assert _FAKE_KEY not in raw_out and _FAKE_SECRET not in raw_out
    w_summary = json.loads(raw_out)
    assert w_summary["sessions_per_symbol"] == 2012
    assert w_summary["requests_attempted"] == 16
    assert w_summary["requests_completed"] == 16
    assert w_summary["raw_responses_retained"] is False
    assert (warmup_dir / "acquisition-request.json").is_file()
    assert (warmup_dir / "acquisition-outcome.json").is_file()
    for p in warmup_dir.iterdir():
        text = p.read_text(encoding="utf-8")
        assert _FAKE_KEY not in text and _FAKE_SECRET not in text

    # 2. Research admission validates manifest_identity, scope, and dataset digest.
    w_admission, warmup_ds = acq.admit_practical_alpaca_packet(
        warmup_dir, expected_stage="warmup"
    )
    assert w_admission.research_admitted is True
    assert w_admission.production_or_trading_approved is False
    assert w_admission.provider_signature_claimed is False
    assert w_admission.raw_responses_retained is False
    assert w_admission.matches_original_a147_digest is False

    # 3. Warmup-only replay keeps confirmation unopened.
    out_r1 = io.StringIO()
    assert (
        acq.main(["--stage", "replay", "--warmup-dir", str(warmup_dir)], stream=out_r1)
        == 0
    )
    r1 = json.loads(out_r1.getvalue())
    assert r1["confirmation_opened"] is False
    assert r1["official_sptr_benchmark_available"] is False
    assert r1["official_sp500_outperformance_claimed"] is False

    # 4. Confirmation acquisition requires explicit bound warmup identity/digests.
    with pytest.raises(SystemExit):
        acq.main(
            [
                "--stage",
                "confirmation",
                "--execute-alpaca-acquisition",
                "--owner-consent",
                "--agreement-acknowledged",
                "--output-dir",
                str(tmp_path / "conf-unbound"),
            ]
        )

    conf_dir = tmp_path / "confirmation-packet"
    out_c = io.StringIO()
    code_c = acq.main(
        [
            "--stage",
            "confirmation",
            "--execute-alpaca-acquisition",
            "--owner-consent",
            "--agreement-acknowledged",
            "--output-dir",
            str(conf_dir),
            "--warmup-dataset-identity",
            w_admission.dataset_identity,
            "--warmup-dataset-sha256",
            w_admission.dataset_sha256,
            "--warmup-manifest-sha256",
            w_admission.manifest_sha256,
        ],
        stream=out_c,
        transport_factory=_real_transport_factory,
        secrets_provider=_fake_secrets_provider,
    )
    assert code_c == 0
    assert created_secrets[1]._closed is True
    assert harness.closed_connections == 32

    # 5. Practical replay matches existing A149 evaluator identically (annual STRESS,
    #    max drawdown, classification, and descriptive SPY/QQQ passive comparisons).
    out_r2 = io.StringIO()
    assert (
        acq.main(
            [
                "--stage",
                "replay",
                "--warmup-dir",
                str(warmup_dir),
                "--confirmation-dir",
                str(conf_dir),
            ],
            stream=out_r2,
        )
        == 0
    )
    r2 = json.loads(out_r2.getvalue())
    _, conf_ds = acq.admit_practical_alpaca_packet(
        conf_dir, expected_stage="confirmation"
    )
    monkeypatch.setattr(
        conf_eval,
        "_validate_dataset_binding",
        lambda _ds: SimpleNamespace(
            dataset_identity=w_admission.dataset_identity,
            sha256=w_admission.dataset_sha256,
            byte_length=w_admission.dataset_byte_length,
            price_basis=acq.PRICE_BASIS,
            start=acq.DATA_START,
            end_exclusive=acq.DATA_END_EXCLUSIVE,
        ),
    )
    ref_report = conf_eval.evaluate_monthly_defensive_rotation_confirmation(
        warmup_ds,
        conf_ds,
        source_head="a" * 40,
        source_tree="b" * 40,
    )
    cr = r2["confirmation_replay"]
    assert cr["classification"] == ref_report.classification.value
    assert cr["base_full_net_return"] == str(ref_report.base.partitions[0].net_return)
    assert cr["stress_full_net_return"] == str(
        ref_report.stress.partitions[0].net_return
    )
    assert cr["stress_full_max_drawdown"] == str(
        ref_report.stress.partitions[0].maximum_drawdown
    )
    assert [p["net_return"] for p in cr["stress_partitions"]] == [
        str(p.net_return) for p in ref_report.stress.partitions
    ]
    assert [p["symbol"] for p in cr["descriptive_passive_comparisons"]] == [
        p.symbol for p in ref_report.passive_comparisons
    ]

    # 6. Tampering with manifest_identity or dataset fails admission closed.
    manifest_path = warmup_dir / "practical-alpaca-provenance.json"
    tampered = json.loads(manifest_path.read_text(encoding="utf-8"))
    tampered["manifest_identity"] = "00000000-0000-0000-0000-000000000000"
    manifest_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(acq.PracticalAcquisitionError, match="manifest_identity"):
        acq.admit_practical_alpaca_packet(warmup_dir, expected_stage="warmup")


def test_alpaca_failures_close_secrets_and_block_partial_admission(
    tmp_path: Path,
) -> None:
    warmup_sessions = expected_session_dates()

    # 1. Failure BEFORE network dispatch (credential read error): request-scope
    #    record and terminal FAILED outcome exist; zero requests attempted.
    dir_cred = tmp_path / "fail-before-net"

    def _bad_creds() -> ScopedAlpacaSecrets:
        raise AlpacaCredentialReadError("missing cred")

    with pytest.raises(acq.PracticalAcquisitionError, match="credential"):
        acq.acquire_practical_alpaca_dataset(
            stage="warmup",
            output_dir=dir_cred,
            owner_consent=True,
            agreement_acknowledged=True,
            transport_factory=StdlibAlpacaHistoricalBarsTransport,
            secrets_provider=_bad_creds,
        )
    assert (dir_cred / "acquisition-request.json").is_file()
    out_cred = json.loads((dir_cred / "acquisition-outcome.json").read_text("utf-8"))
    assert out_cred["status"] == "FAILED"
    assert out_cred["requests_attempted"] == 0
    assert out_cred["admitted"] is False
    assert not (dir_cred / "warmup-dataset.json").exists()

    # 2. Failure DURING acquisition (HTTP 429 on 3rd request): secrets closed,
    #    partial receipts preserved, partial data NOT admitted.
    harness_429 = _FakeHttpsConnectionHarness(
        {"warmup": warmup_sessions}, fail_on_call=3, fail_kind="http429"
    )
    secret_429 = ScopedAlpacaSecrets(_FAKE_KEY, _FAKE_SECRET)
    dir_mid = tmp_path / "fail-mid-429"
    with pytest.raises(acq.PracticalAcquisitionError, match="429"):
        acq.acquire_practical_alpaca_dataset(
            stage="warmup",
            output_dir=dir_mid,
            owner_consent=True,
            agreement_acknowledged=True,
            transport_factory=lambda: StdlibAlpacaHistoricalBarsTransport(
                connection_factory=harness_429
            ),
            secrets_provider=lambda: secret_429,
        )
    assert secret_429._closed is True
    assert secret_429._key == "" and secret_429._secret == ""
    out_mid = json.loads((dir_mid / "acquisition-outcome.json").read_text("utf-8"))
    assert out_mid["status"] == "FAILED"
    assert out_mid["requests_attempted"] == 3
    assert out_mid["requests_completed"] == 2
    assert out_mid["admitted"] is False
    with pytest.raises(acq.PracticalAcquisitionError, match="missing required"):
        acq.admit_practical_alpaca_packet(dir_mid, expected_stage="warmup")

    # 3. KeyboardInterrupt DURING acquisition: secrets closed, CANCELLED_AMBIGUOUS.
    harness_int = _FakeHttpsConnectionHarness(
        {"warmup": warmup_sessions}, fail_on_call=2, fail_kind="interrupt"
    )
    secret_int = ScopedAlpacaSecrets(_FAKE_KEY, _FAKE_SECRET)
    dir_int = tmp_path / "fail-mid-interrupt"
    with pytest.raises(KeyboardInterrupt):
        acq.acquire_practical_alpaca_dataset(
            stage="warmup",
            output_dir=dir_int,
            owner_consent=True,
            agreement_acknowledged=True,
            transport_factory=lambda: StdlibAlpacaHistoricalBarsTransport(
                connection_factory=harness_int
            ),
            secrets_provider=lambda: secret_int,
        )
    assert secret_int._closed is True
    out_int = json.loads((dir_int / "acquisition-outcome.json").read_text("utf-8"))
    assert out_int["status"] == "CANCELLED_AMBIGUOUS"
    assert out_int["requests_attempted"] == 2
    assert out_int["requests_completed"] == 1
    assert out_int["admitted"] is False


def test_practical_alpaca_cli_inert_by_default_and_exact_owner_commands_parse() -> None:
    parser = acq.build_argument_parser()
    p_warmup = parser.parse_args(
        [
            "--stage",
            "warmup",
            "--execute-alpaca-acquisition",
            "--owner-consent",
            "--agreement-acknowledged",
            "--output-dir",
            r"F:\AI\temp\alpaca-warmup-2016-2023",
        ]
    )
    assert p_warmup.stage == "warmup"
    assert p_warmup.execute_alpaca_acquisition is True
    assert p_warmup.agreement_acknowledged is True

    p_conf = parser.parse_args(
        [
            "--stage",
            "confirmation",
            "--execute-alpaca-acquisition",
            "--owner-consent",
            "--agreement-acknowledged",
            "--output-dir",
            r"F:\AI\temp\alpaca-confirmation-2024-2025",
            "--warmup-dataset-identity",
            "d5aa8ed7-b5cd-53a3-8671-5370f976e8e3",
            "--warmup-dataset-sha256",
            "a" * 64,
            "--warmup-manifest-sha256",
            "b" * 64,
        ]
    )
    assert p_conf.stage == "confirmation"
    assert p_conf.warmup_dataset_sha256 == "a" * 64

    with pytest.raises(SystemExit):
        acq.main(["--stage", "warmup", "--output-dir", r"F:\AI\temp\inert"])
