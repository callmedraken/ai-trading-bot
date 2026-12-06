from __future__ import annotations

import hashlib
import io
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest

from trading_bot.experiments.filtered_trend_data import UNIVERSE
from trading_bot.market_data.alpaca_http import (
    AlpacaHistoricalBarsRequest,
    AlpacaHttpResponse,
)
from trading_bot.portfolio_manager import practical_alpaca_acquisition as acq
from trading_bot.portfolio_manager.a147_warmup_replacement import expected_session_dates

_NY = ZoneInfo("America/New_York")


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


class _SyntheticPaginatedAlpacaTransport:
    """In-memory Alpaca GET /v2/stocks/bars transport with 2-page pagination."""

    def __init__(self, sessions_by_stage: dict[str, tuple[date, ...]]) -> None:
        self._sessions = sessions_by_stage
        self.requests: list[AlpacaHistoricalBarsRequest] = []

    def get_historical_bars(
        self, request: AlpacaHistoricalBarsRequest
    ) -> AlpacaHttpResponse:
        self.requests.append(request)
        qs = parse_qs(urlsplit(request.target).query)
        symbol = qs["symbols"][0]
        start = qs["start"][0]
        stage = "warmup" if start.startswith("2016-") else "confirmation"
        sessions = self._sessions[stage]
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
            _synthetic_bar_dict(d, base_price, offset + i) for i, d in enumerate(chunk)
        ]
        body = json.dumps(
            {"bars": {symbol: bars}, "next_page_token": next_token},
            separators=(",", ":"),
        ).encode("utf-8")
        return AlpacaHttpResponse(
            status=200,
            headers=(("content-type", "application/json"),),
            body=body,
            body_sha256=hashlib.sha256(body).hexdigest(),
            body_byte_length=len(body),
            request_id=f"req-{stage}-{symbol}-{'p2' if page_token else 'p1'}",
            media_type="application/json",
        )


def test_practical_alpaca_cli_end_to_end_warmup_confirmation_admission_and_replay(
    tmp_path: Path,
) -> None:
    warmup_sessions = expected_session_dates()
    conf_sessions = acq._confirmation_session_dates()
    assert len(warmup_sessions) == 2012
    assert warmup_sessions[0].year == 2016 and warmup_sessions[-1].year == 2023
    assert conf_sessions[0].year == 2024 and conf_sessions[-1].year == 2025

    transport = _SyntheticPaginatedAlpacaTransport(
        {"warmup": warmup_sessions, "confirmation": conf_sessions}
    )

    # 1. Warmup acquisition via CLI main (2 pages x 8 symbols = 16 GET requests).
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
        transport_factory=lambda: transport,
    )
    assert code_w == 0
    w_summary = json.loads(out_w.getvalue())
    assert w_summary["stage"] == "warmup"
    assert w_summary["sessions_per_symbol"] == 2012
    assert w_summary["total_pages"] == 16
    assert w_summary["research_only"] is True
    assert w_summary["production_or_trading_approved"] is False

    # Create-once custody rejects reusing existing output_dir.
    with pytest.raises(acq.PracticalAcquisitionError, match="create-once"):
        acq.acquire_practical_alpaca_dataset(
            stage="warmup",
            output_dir=warmup_dir,
            owner_consent=True,
            agreement_acknowledged=True,
            transport_factory=lambda: transport,
        )

    # 2. Research-only admission validates manifest + recomputed dataset identity.
    w_admission, _ = acq.admit_practical_alpaca_packet(
        warmup_dir, expected_stage="warmup"
    )
    assert w_admission.research_admitted is True
    assert w_admission.production_or_trading_approved is False
    assert w_admission.provider_signature_claimed is False
    assert w_admission.original_a147_dataset_identity == (
        "d5aa8ed7-b5cd-53a3-8671-5370f976e8e3"
    )
    assert w_admission.matches_original_a147_digest is False
    assert w_admission.replacement_rebind_applied is True

    # 3. Warmup-only replay keeps confirmation unopened.
    out_r1 = io.StringIO()
    assert (
        acq.main(["--stage", "replay", "--warmup-dir", str(warmup_dir)], stream=out_r1)
        == 0
    )
    r1 = json.loads(out_r1.getvalue())
    assert r1["confirmation_opened"] is False
    assert r1["confirmation_replay"] is None
    assert r1["official_sptr_benchmark_available"] is False
    assert r1["official_sp500_outperformance_claimed"] is False

    # 4. Separate confirmation acquisition [2024-01-01, 2026-01-01) via CLI main.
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
        ],
        stream=out_c,
        transport_factory=lambda: transport,
    )
    assert code_c == 0
    c_summary = json.loads(out_c.getvalue())
    assert c_summary["stage"] == "confirmation"
    assert c_summary["sessions_per_symbol"] == len(conf_sessions)
    assert c_summary["total_pages"] == 16

    # 5. Full rebound research replay (warmup + confirmation, descriptive SPY/QQQ).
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
    assert r2["research_only"] is True
    assert r2["production_or_trading_approved"] is False
    assert r2["confirmation_opened"] is True
    assert r2["official_sptr_benchmark_available"] is False
    assert r2["official_sp500_outperformance_claimed"] is False
    assert r2["confirmation_replay"]["classification"] in {
        "CONFIRMATION_CANDIDATE_ONLY",
        "CONFIRMATION_REJECTED",
    }
    passive_syms = [
        item["symbol"]
        for item in r2["confirmation_replay"]["descriptive_passive_comparisons"]
    ]
    assert passive_syms == ["SPY", "QQQ"]

    # 6. Tampering with normalized dataset bytes fails admission closed.
    dataset_path = warmup_dir / "warmup-dataset.json"
    dataset_path.write_bytes(dataset_path.read_bytes() + b" ")
    with pytest.raises(acq.PracticalAcquisitionError, match="differs from manifest"):
        acq.admit_practical_alpaca_packet(warmup_dir, expected_stage="warmup")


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

    p_replay = parser.parse_args(
        [
            "--stage",
            "replay",
            "--warmup-dir",
            r"F:\AI\temp\alpaca-warmup-2016-2023",
            "--confirmation-dir",
            r"F:\AI\temp\alpaca-confirmation-2024-2025",
        ]
    )
    assert p_replay.stage == "replay"
    assert p_replay.confirmation_dir is not None

    with pytest.raises(SystemExit):
        acq.main(["--stage", "warmup", "--output-dir", r"F:\AI\temp\inert"])
