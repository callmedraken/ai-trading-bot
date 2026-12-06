"""Practical Alpaca historical-data acquisition, research-only admission, and replay.

Reuses the existing Alpaca HTTP transport (`market_data/alpaca_http.py`),
Windows Credential Manager boundary (`review_paper/alpaca_windows_credentials.py`),
PAR5/A147 request/parser/dataset contracts (`experiments/filtered_trend_data.py`),
XNYS session authority (`experiments/historical_research_sessions.py`), and
A149 monthly defensive rotation replay/confirmation evaluators without introducing
a redundant historical client or undocumented provider-signed receipt assumptions.

Frozen research scope:
- Warmup:       [2016-01-01, 2024-01-01) (2,012 XNYS sessions; 2016 = 252d lookback)
- Confirmation: [2024-01-01, 2026-01-01) (2024-2025 XNYS sessions)
- Universe:     ("SPY", "QQQ", "IWM", "EFA", "EEM", "TLT", "GLD", "PDBC")
- Price basis:  ALPACA_ALL_ADJUSTED_PRICE_V1 (adjustment=all, feed=sip, currency=USD)

Import and --help are inert. Acquisition requires explicit owner flags
(--execute-alpaca-acquisition, --owner-consent, --agreement-acknowledged) and
uses GET https://data.alpaca.markets/v2/stocks/bars only (zero trading endpoints).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Final, TextIO
from urllib.parse import quote
from uuid import UUID, uuid5

from trading_bot.domain.market import Bar, Symbol
from trading_bot.experiments.arch149_monthly_defensive_rotation import (
    BASE_COSTS,
    STRESS_COSTS,
    replay_monthly_defensive_rotation,
)
from trading_bot.experiments.arch149_monthly_defensive_rotation_confirmation import (
    CONFIRMATION_END,
    CONFIRMATION_START,
    DECIMAL_CONTEXT,
    ConfirmationDataset,
    ConfirmationInputBinding,
    ConfirmationSymbolDataset,
    _build_confirmation_case,
    _build_confirmation_replay,
    _classify_confirmation_stress,
    _confirmation_dataset_bytes,
    _confirmation_dataset_identity,
    _confirmation_input_pair_identity,
    _passive_comparisons,
    _same_signal_decisions,
    _session_date,
    _validate_confirmation_replay,
)
from trading_bot.experiments.filtered_trend_data import (
    DATA_END_EXCLUSIVE,
    DATA_START,
    PRICE_BASIS,
    UNIVERSE,
    HistoricalBarsRequest,
    MultiAssetDataset,
    ProviderProvenance,
    SymbolDataset,
    build_alpaca_request,
    parse_alpaca_page,
)
from trading_bot.experiments.historical_research_sessions import (
    published_historical_session_authority,
)
from trading_bot.market_data.alpaca_http import (
    AlpacaHistoricalBarsRequest,
    AlpacaHistoricalBarsTransport,
    AlpacaHttpResponse,
    StdlibAlpacaHistoricalBarsTransport,
)
from trading_bot.portfolio_manager.a147_warmup_replacement import (
    _WARMUP_SHA256 as ORIGINAL_A147_WARMUP_SHA256,
)
from trading_bot.portfolio_manager.a147_warmup_replacement import (
    PRACTICAL_PROVENANCE_SCOPE,
    expected_session_dates,
)

ALPACA_HOST: Final = "data.alpaca.markets"
ALPACA_TIMEFRAME: Final = "1Day"
ALPACA_LIMIT: Final = 10000
ALPACA_ADJUSTMENT: Final = "all"
ALPACA_ASOF: Final = "-"
ALPACA_FEED: Final = "sip"
ALPACA_CURRENCY: Final = "USD"
ALPACA_SORT: Final = "asc"

ORIGINAL_A147_DATASET_IDENTITY: Final = "d5aa8ed7-b5cd-53a3-8671-5370f976e8e3"
PRACTICAL_ACQUISITION_SCHEMA: Final = "arch152-pm-practical-alpaca-acquisition/v1"
PRACTICAL_REPLAY_SCHEMA: Final = "arch152-pm-practical-research-replay/v1"
PRACTICAL_CONFIRMATION_END_INCLUSIVE: Final = "2025-12-31T23:59:59.999999Z"
PRACTICAL_CONFIRMATION_START_ISO: Final = "2024-01-01T00:00:00Z"
_NAMESPACE: Final = UUID("5e662b10-08e4-5c49-b17e-4c7212c2f1a8")
_MAX_PAGES_PER_SYMBOL: Final = 16


class PracticalAcquisitionError(RuntimeError):
    """Raised when practical Alpaca acquisition, admission, or replay fails closed."""


@dataclass(frozen=True, slots=True)
class PracticalPageReceipt:
    """Actual HTTP response facts captured during one Alpaca GET request."""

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

    def to_dict(self) -> dict[str, object]:
        return {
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
class PracticalAcquisitionResult:
    """Create-once persisted practical Alpaca historical acquisition packet."""

    stage: str
    output_dir: Path
    dataset_file: Path
    manifest_file: Path
    dataset_identity: str
    dataset_sha256: str
    dataset_byte_length: int
    manifest_sha256: str
    sessions_per_symbol: int
    total_pages: int
    page_receipts: tuple[PracticalPageReceipt, ...]
    acquired_at_utc: str


@dataclass(frozen=True, slots=True)
class PracticalResearchAdmission:
    """Explicit research-only admission for a validated local Alpaca packet.

    Strictly distinct from production or live-trading approval.
    """

    stage: str
    dataset_file: Path
    manifest_file: Path
    dataset_identity: str
    dataset_sha256: str
    dataset_byte_length: int
    sessions_per_symbol: int
    date_start: str
    date_end_exclusive: str
    research_admitted: bool
    production_or_trading_approved: bool
    provider_signature_claimed: bool
    provenance_scope: str
    original_a147_dataset_identity: str
    original_a147_dataset_sha256: str
    matches_original_a147_digest: bool
    replacement_rebind_applied: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "stage": self.stage,
            "dataset_file": str(self.dataset_file),
            "manifest_file": str(self.manifest_file),
            "dataset_identity": self.dataset_identity,
            "dataset_sha256": self.dataset_sha256,
            "dataset_byte_length": self.dataset_byte_length,
            "sessions_per_symbol": self.sessions_per_symbol,
            "date_start": self.date_start,
            "date_end_exclusive": self.date_end_exclusive,
            "research_admitted": self.research_admitted,
            "production_or_trading_approved": self.production_or_trading_approved,
            "provider_signature_claimed": self.provider_signature_claimed,
            "provenance_scope": self.provenance_scope,
            "historical_a147_pin_preserved": {
                "dataset_identity": self.original_a147_dataset_identity,
                "sha256": self.original_a147_dataset_sha256,
                "matches_original_a147_digest": self.matches_original_a147_digest,
            },
            "replacement_rebind_applied": self.replacement_rebind_applied,
        }


def _canonical_json(payload: dict[str, object]) -> bytes:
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


def _write_bytes_once(path: Path, body: bytes) -> str:
    if path.exists() or path.is_symlink():
        raise PracticalAcquisitionError(f"create-once destination exists: {path}")
    with path.open("xb") as handle:
        handle.write(body)
        handle.flush()
        os.fsync(handle.fileno())
    if path.read_bytes() != body:
        raise PracticalAcquisitionError(f"readback mismatch: {path}")
    return hashlib.sha256(body).hexdigest()


def _confirmation_session_dates() -> tuple[date, ...]:
    authority = published_historical_session_authority()
    return tuple(
        d for d in authority.sessions if CONFIRMATION_START <= d < CONFIRMATION_END
    )


def _build_confirmation_alpaca_target(
    symbol: str, page_token: str | None = None
) -> str:
    params = [
        ("symbols", symbol),
        ("timeframe", ALPACA_TIMEFRAME),
        ("start", PRACTICAL_CONFIRMATION_START_ISO),
        ("end", PRACTICAL_CONFIRMATION_END_INCLUSIVE),
        ("limit", str(ALPACA_LIMIT)),
        ("adjustment", ALPACA_ADJUSTMENT),
        ("asof", ALPACA_ASOF),
        ("feed", ALPACA_FEED),
        ("currency", ALPACA_CURRENCY),
        ("sort", ALPACA_SORT),
    ]
    if page_token is not None:
        params.append(("page_token", page_token))
    query = "&".join(f"{k}={quote(v, safe=':-TZ')}" for k, v in params)
    return f"/v2/stocks/bars?{query}"


def _parse_confirmation_page(
    symbol: str, body: bytes
) -> tuple[tuple[Bar, ...], str | None]:
    """Parse one Alpaca bars page for confirmation [2024-01-01, 2026-01-01)."""
    if body.startswith(b"\xef\xbb\xbf"):
        raise PracticalAcquisitionError("UTF-8 BOM rejected")

    def _reject_dups(pairs: list[tuple[str, object]]) -> dict[str, object]:
        out: dict[str, object] = {}
        for k, v in pairs:
            if k in out:
                raise PracticalAcquisitionError(f"duplicate JSON key: {k}")
            out[k] = v
        return out

    try:
        payload = json.loads(
            body.decode("utf-8"),
            parse_float=Decimal,
            object_pairs_hook=_reject_dups,
        )
    except (UnicodeDecodeError, ValueError) as exc:
        raise PracticalAcquisitionError("invalid Alpaca JSON response") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("bars"), dict):
        raise PracticalAcquisitionError("Alpaca response missing bars object")
    bars_map = payload["bars"]
    if set(bars_map) - {symbol}:
        raise PracticalAcquisitionError("unexpected symbol in Alpaca response")
    raw_bars = bars_map.get(symbol, [])
    if not isinstance(raw_bars, list):
        raise PracticalAcquisitionError("bars entry must be a list")
    parsed: list[Bar] = []
    for item in raw_bars:
        if not isinstance(item, dict):
            raise PracticalAcquisitionError("bar item must be an object")
        ts_raw = item.get("t")
        if not isinstance(ts_raw, str):
            raise PracticalAcquisitionError("bar timestamp must be a string")
        ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00")).astimezone(UTC)
        bar = Bar(
            symbol=Symbol(symbol),
            timestamp=ts,
            open=Decimal(str(item["o"])),
            high=Decimal(str(item["h"])),
            low=Decimal(str(item["l"])),
            close=Decimal(str(item["c"])),
            volume=int(item["v"]),
        )
        bar_date = _session_date(bar)
        if not (CONFIRMATION_START <= bar_date < CONFIRMATION_END):
            raise PracticalAcquisitionError(
                f"bar date {bar_date} outside confirmation [2024-01-01, 2026-01-01)"
            )
        parsed.append(bar)
    next_token = payload.get("next_page_token")
    if next_token is not None and (type(next_token) is not str or not next_token):
        raise PracticalAcquisitionError("invalid next_page_token")
    return tuple(parsed), next_token


def _default_alpaca_transport() -> AlpacaHistoricalBarsTransport:
    from trading_bot.review_paper.alpaca_windows_credentials import (
        read_current_product_alpaca_secrets,
    )

    secrets = read_current_product_alpaca_secrets()
    return StdlibAlpacaHistoricalBarsTransport(credentials=secrets)


def _fetch_paginated_symbol_bars(
    *,
    symbol: str,
    stage: str,
    transport: AlpacaHistoricalBarsTransport,
    expected_sessions: tuple[date, ...],
) -> tuple[SymbolDataset | ConfirmationSymbolDataset, tuple[PracticalPageReceipt, ...]]:
    all_bars: list[Bar] = []
    receipts: list[PracticalPageReceipt] = []
    seen_tokens: set[str] = set()
    page_token: str | None = None

    for page_index in range(1, _MAX_PAGES_PER_SYMBOL + 1):
        bars_req: HistoricalBarsRequest | None = None
        if stage == "warmup":
            bars_req = HistoricalBarsRequest(symbol=symbol, page_token=page_token)
            http_req = build_alpaca_request(bars_req)
            target = http_req.target
        else:
            target = _build_confirmation_alpaca_target(symbol, page_token=page_token)
            http_req = AlpacaHistoricalBarsRequest(
                method="GET",
                host=ALPACA_HOST,
                target=target,
                public_headers=(("Accept", "application/json"),),
            )
        response = transport.get_historical_bars(http_req)
        if type(response) is not AlpacaHttpResponse:
            raise PracticalAcquisitionError("transport returned non-AlpacaHttpResponse")
        if response.body_sha256 != hashlib.sha256(response.body).hexdigest():
            raise PracticalAcquisitionError("response body_sha256 mismatch")
        if response.body_byte_length != len(response.body):
            raise PracticalAcquisitionError("response body_byte_length mismatch")
        if not response.request_id.strip():
            raise PracticalAcquisitionError("missing Alpaca X-Request-ID header")

        if stage == "warmup":
            assert bars_req is not None
            page = parse_alpaca_page(response.body, bars_req)
            page_bars = page.bars
            next_token = page.next_page_token
        else:
            page_bars, next_token = _parse_confirmation_page(symbol, response.body)

        all_bars.extend(page_bars)
        receipts.append(
            PracticalPageReceipt(
                symbol=symbol,
                page_index=page_index,
                request_target=target,
                http_status=200,
                request_id=response.request_id,
                media_type=response.media_type,
                body_byte_length=response.body_byte_length,
                body_sha256=response.body_sha256,
                bar_count=len(page_bars),
                has_next_page=next_token is not None,
            )
        )
        if next_token is None:
            break
        if next_token in seen_tokens:
            raise PracticalAcquisitionError(f"pagination cycle detected for {symbol}")
        seen_tokens.add(next_token)
        page_token = next_token
    else:
        raise PracticalAcquisitionError(
            f"pagination exceeded {_MAX_PAGES_PER_SYMBOL} pages for {symbol}"
        )

    observed_dates = tuple(_session_date(bar) for bar in all_bars)
    if observed_dates != expected_sessions:
        raise PracticalAcquisitionError(
            f"session coverage mismatch for {symbol}: got {len(observed_dates)} "
            f"sessions, expected {len(expected_sessions)}"
        )
    if stage == "warmup":
        return (
            SymbolDataset(
                symbol=symbol,
                bars=tuple(all_bars),
                provider_provenance=ProviderProvenance(),
            ),
            tuple(receipts),
        )
    return (
        ConfirmationSymbolDataset(symbol=symbol, bars=tuple(all_bars)),
        tuple(receipts),
    )


def _build_confirmation_dataset(
    datasets: tuple[ConfirmationSymbolDataset, ...],
) -> ConfirmationDataset:
    identity = _confirmation_dataset_identity(datasets)
    digest = hashlib.sha256(_confirmation_dataset_bytes(identity, datasets)).hexdigest()
    return ConfirmationDataset(datasets=datasets, identity=identity, sha256=digest)


def _serialize_bars_dataset(
    *,
    stage: str,
    dataset_identity: str,
    date_start: str,
    date_end_exclusive: str,
    datasets: tuple[SymbolDataset | ConfirmationSymbolDataset, ...],
) -> bytes:
    payload: dict[str, object] = {
        "schema": "filtered-trend-multi-asset-dataset/v1"
        if stage == "warmup"
        else "arch149-confirmation-dataset/v1",
        "stage": stage,
        "dataset_identity": dataset_identity,
        "price_basis": PRICE_BASIS,
        "universe": list(UNIVERSE),
        "date_start": date_start,
        "date_end_exclusive": date_end_exclusive,
        "datasets": [
            {
                "symbol": item.symbol,
                "bars": [
                    {
                        "t": bar.timestamp.astimezone(UTC).isoformat(),
                        "o": str(bar.open),
                        "h": str(bar.high),
                        "l": str(bar.low),
                        "c": str(bar.close),
                        "v": bar.volume,
                    }
                    for bar in item.bars
                ],
            }
            for item in datasets
        ],
    }
    return _canonical_json(payload)


def _deserialize_symbol_datasets(
    raw_datasets: list[dict[str, object]], *, stage: str
) -> tuple[SymbolDataset | ConfirmationSymbolDataset, ...]:
    out: list[SymbolDataset | ConfirmationSymbolDataset] = []
    for entry in raw_datasets:
        symbol = str(entry["symbol"])
        bars = tuple(
            Bar(
                symbol=Symbol(symbol),
                timestamp=datetime.fromisoformat(str(b["t"])).astimezone(UTC),
                open=Decimal(str(b["o"])),
                high=Decimal(str(b["h"])),
                low=Decimal(str(b["l"])),
                close=Decimal(str(b["c"])),
                volume=int(b["v"]),
            )
            for b in entry["bars"]
        )
        if stage == "warmup":
            out.append(
                SymbolDataset(
                    symbol=symbol, bars=bars, provider_provenance=ProviderProvenance()
                )
            )
        else:
            out.append(ConfirmationSymbolDataset(symbol=symbol, bars=bars))
    return tuple(out)


def acquire_practical_alpaca_dataset(
    *,
    stage: str,
    output_dir: Path,
    owner_consent: bool,
    agreement_acknowledged: bool,
    transport_factory: Callable[[], AlpacaHistoricalBarsTransport] | None = None,
    acquired_at_utc: str | None = None,
) -> PracticalAcquisitionResult:
    """Acquire warmup [2016, 2024) or confirmation [2024, 2026) bars create-once.

    All provenance fields (HTTP 200, X-Request-ID, raw response hashes, byte
    lengths, page counts, session coverage) are derived directly from the actual
    AlpacaHttpResponse objects returned by the transport.
    """
    if stage not in {"warmup", "confirmation"}:
        raise PracticalAcquisitionError(f"unsupported acquisition stage: {stage}")
    if not owner_consent or not agreement_acknowledged:
        raise PracticalAcquisitionError(
            "explicit owner consent and Alpaca data-agreement acknowledgement required"
        )
    if not isinstance(output_dir, Path):
        raise PracticalAcquisitionError("output_dir must be a Path")
    if output_dir.exists() or output_dir.is_symlink():
        raise PracticalAcquisitionError(
            f"output_dir must not already exist (create-once custody): {output_dir}"
        )

    transport = (
        _default_alpaca_transport()
        if transport_factory is None
        else transport_factory()
    )
    expected_sessions = (
        expected_session_dates() if stage == "warmup" else _confirmation_session_dates()
    )
    symbol_datasets: list[SymbolDataset] = []
    all_receipts: list[PracticalPageReceipt] = []
    for symbol in UNIVERSE:
        ds, receipts = _fetch_paginated_symbol_bars(
            symbol=symbol,
            stage=stage,
            transport=transport,
            expected_sessions=expected_sessions,
        )
        symbol_datasets.append(ds)
        all_receipts.extend(receipts)

    datasets_tuple = tuple(symbol_datasets)
    if stage == "warmup":
        normalized = MultiAssetDataset(datasets=datasets_tuple)
        dataset_identity = normalized.identity
        date_start = DATA_START.date().isoformat()
        date_end_exclusive = DATA_END_EXCLUSIVE.date().isoformat()
        dataset_filename = "warmup-dataset.json"
        manifest_filename = "practical-alpaca-provenance.json"
    else:
        normalized_conf = _build_confirmation_dataset(datasets_tuple)
        dataset_identity = normalized_conf.identity
        date_start = CONFIRMATION_START.isoformat()
        date_end_exclusive = CONFIRMATION_END.isoformat()
        dataset_filename = "confirmation-dataset.json"
        manifest_filename = "practical-alpaca-confirmation-provenance.json"

    dataset_bytes = _serialize_bars_dataset(
        stage=stage,
        dataset_identity=dataset_identity,
        date_start=date_start,
        date_end_exclusive=date_end_exclusive,
        datasets=datasets_tuple,
    )
    dataset_sha256 = hashlib.sha256(dataset_bytes).hexdigest()
    timestamp = (
        datetime.now(UTC).isoformat() if acquired_at_utc is None else acquired_at_utc
    )
    manifest_material: dict[str, object] = {
        "schema": PRACTICAL_ACQUISITION_SCHEMA,
        "stage": stage,
        "provenance_scope": PRACTICAL_PROVENANCE_SCOPE,
        "provider_signature_claimed": False,
        "provider_origin": f"https://{ALPACA_HOST}",
        "endpoint_path": "/v2/stocks/bars",
        "http_method": "GET",
        "transport_security": "HTTPS_STANDARD_CERT_VERIFICATION",
        "authenticated_request": True,
        "credential_boundary": "AITradingBot/MarketData/Alpaca/v3",
        "agreement_acknowledged": True,
        "agreement_references": [
            "ALPACA_MARKET_DATA_TERMS_RETAIL_NON_PROFESSIONAL_RESEARCH",
            "PERSONAL_OFFLINE_BACKTESTING_LOCAL_CACHE_NO_REDISTRIBUTION",
        ],
        "acquired_at_utc": timestamp,
        "universe": list(UNIVERSE),
        "price_basis": PRICE_BASIS,
        "adjustment": ALPACA_ADJUSTMENT,
        "feed": ALPACA_FEED,
        "date_start": date_start,
        "date_end_exclusive": date_end_exclusive,
        "sessions_per_symbol": len(expected_sessions),
        "dataset_file": dataset_filename,
        "dataset_identity": dataset_identity,
        "normalized_content_sha256": dataset_sha256,
        "normalized_byte_length": len(dataset_bytes),
        "total_pages": len(all_receipts),
        "page_receipts": [r.to_dict() for r in all_receipts],
        "historical_a147_pin_preserved": {
            "dataset_identity": ORIGINAL_A147_DATASET_IDENTITY,
            "sha256": ORIGINAL_A147_WARMUP_SHA256,
            "matches_original_a147_digest": dataset_sha256
            == ORIGINAL_A147_WARMUP_SHA256,
        },
        "research_only": True,
        "production_or_trading_approved": False,
    }
    manifest_identity = str(
        uuid5(_NAMESPACE, _canonical_json(manifest_material).decode("utf-8"))
    )
    manifest_material["manifest_identity"] = manifest_identity
    manifest_bytes = _canonical_json(manifest_material)

    output_dir.mkdir(parents=True, exist_ok=False)
    dataset_path = output_dir / dataset_filename
    manifest_path = output_dir / manifest_filename
    _write_bytes_once(dataset_path, dataset_bytes)
    manifest_sha256 = _write_bytes_once(manifest_path, manifest_bytes)
    return PracticalAcquisitionResult(
        stage=stage,
        output_dir=output_dir,
        dataset_file=dataset_path,
        manifest_file=manifest_path,
        dataset_identity=dataset_identity,
        dataset_sha256=dataset_sha256,
        dataset_byte_length=len(dataset_bytes),
        manifest_sha256=manifest_sha256,
        sessions_per_symbol=len(expected_sessions),
        total_pages=len(all_receipts),
        page_receipts=tuple(all_receipts),
        acquired_at_utc=timestamp,
    )


def admit_practical_alpaca_packet(
    packet_dir: Path, *, expected_stage: str
) -> tuple[PracticalResearchAdmission, MultiAssetDataset | ConfirmationDataset]:
    """Validate an on-disk create-once Alpaca packet for research-only admission."""
    if expected_stage not in {"warmup", "confirmation"}:
        raise PracticalAcquisitionError(f"unsupported stage: {expected_stage}")
    dataset_filename = (
        "warmup-dataset.json"
        if expected_stage == "warmup"
        else "confirmation-dataset.json"
    )
    manifest_filename = (
        "practical-alpaca-provenance.json"
        if expected_stage == "warmup"
        else "practical-alpaca-confirmation-provenance.json"
    )
    dataset_file = packet_dir / dataset_filename
    manifest_file = packet_dir / manifest_filename
    if not dataset_file.is_file() or not manifest_file.is_file():
        raise PracticalAcquisitionError(
            f"missing required packet files in {packet_dir}"
        )
    manifest = json.loads(manifest_file.read_bytes().decode("utf-8"))
    if (
        not isinstance(manifest, dict)
        or manifest.get("schema") != PRACTICAL_ACQUISITION_SCHEMA
        or manifest.get("stage") != expected_stage
        or manifest.get("provenance_scope") != PRACTICAL_PROVENANCE_SCOPE
        or manifest.get("provider_signature_claimed") is not False
        or manifest.get("provider_origin") != f"https://{ALPACA_HOST}"
        or manifest.get("http_method") != "GET"
        or manifest.get("transport_security") != "HTTPS_STANDARD_CERT_VERIFICATION"
        or manifest.get("authenticated_request") is not True
        or manifest.get("agreement_acknowledged") is not True
        or manifest.get("production_or_trading_approved") is not False
        or tuple(manifest.get("universe", [])) != UNIVERSE
        or manifest.get("price_basis") != PRICE_BASIS
    ):
        raise PracticalAcquisitionError("practical provenance manifest rejected")

    receipts = manifest.get("page_receipts")
    if not isinstance(receipts, list) or len(receipts) < len(UNIVERSE):
        raise PracticalAcquisitionError("incomplete page receipts in manifest")
    seen_symbols = {str(r.get("symbol")) for r in receipts if isinstance(r, dict)}
    if seen_symbols != set(UNIVERSE):
        raise PracticalAcquisitionError(
            "page receipts do not cover frozen 8-ETF universe"
        )
    for r in receipts:
        if (
            not isinstance(r, dict)
            or r.get("http_status") != 200
            or not isinstance(r.get("request_id"), str)
            or not str(r["request_id"]).strip()
            or not isinstance(r.get("body_sha256"), str)
            or len(str(r["body_sha256"])) != 64
            or type(r.get("body_byte_length")) is not int
            or int(r["body_byte_length"]) <= 0
        ):
            raise PracticalAcquisitionError("invalid page receipt in manifest")

    dataset_bytes = dataset_file.read_bytes()
    actual_sha256 = hashlib.sha256(dataset_bytes).hexdigest()
    if actual_sha256 != manifest.get("normalized_content_sha256") or len(
        dataset_bytes
    ) != manifest.get("normalized_byte_length"):
        raise PracticalAcquisitionError(
            "normalized dataset digest or byte length differs from manifest"
        )
    raw_ds = json.loads(dataset_bytes.decode("utf-8"))
    datasets_tuple = _deserialize_symbol_datasets(
        raw_ds["datasets"], stage=expected_stage
    )
    if expected_stage == "warmup":
        loaded: MultiAssetDataset | ConfirmationDataset = MultiAssetDataset(
            datasets=datasets_tuple
        )
        recomputed_identity = loaded.identity
        expected_sessions = len(expected_session_dates())
        date_start = DATA_START.date().isoformat()
        date_end_exclusive = DATA_END_EXCLUSIVE.date().isoformat()
    else:
        loaded = _build_confirmation_dataset(datasets_tuple)
        recomputed_identity = loaded.identity
        expected_sessions = len(_confirmation_session_dates())
        date_start = CONFIRMATION_START.isoformat()
        date_end_exclusive = CONFIRMATION_END.isoformat()

    if recomputed_identity != manifest.get("dataset_identity"):
        raise PracticalAcquisitionError("recomputed dataset identity mismatch")
    if manifest.get("sessions_per_symbol") != expected_sessions:
        raise PracticalAcquisitionError("session count mismatch")

    admission = PracticalResearchAdmission(
        stage=expected_stage,
        dataset_file=dataset_file,
        manifest_file=manifest_file,
        dataset_identity=recomputed_identity,
        dataset_sha256=actual_sha256,
        dataset_byte_length=len(dataset_bytes),
        sessions_per_symbol=expected_sessions,
        date_start=date_start,
        date_end_exclusive=date_end_exclusive,
        research_admitted=True,
        production_or_trading_approved=False,
        provider_signature_claimed=False,
        provenance_scope=PRACTICAL_PROVENANCE_SCOPE,
        original_a147_dataset_identity=ORIGINAL_A147_DATASET_IDENTITY,
        original_a147_dataset_sha256=ORIGINAL_A147_WARMUP_SHA256,
        matches_original_a147_digest=(actual_sha256 == ORIGINAL_A147_WARMUP_SHA256),
        replacement_rebind_applied=True,
    )
    return admission, loaded


def run_practical_research_replay(
    *,
    warmup_dir: Path,
    confirmation_dir: Path | None = None,
) -> dict[str, object]:
    """Run deterministic A149 warmup replay and optional rebound confirmation replay.

    Preserves exact strategy rules, ranking, allocation, signal/execution basis,
    BASE/STRESS costs, and screening thresholds. Missing official SPTR does not
    block replay; descriptive SPY/QQQ comparisons are labeled accurately and
    official S&P 500 outperformance is never claimed.
    """
    warmup_admission, warmup_obj = admit_practical_alpaca_packet(
        warmup_dir, expected_stage="warmup"
    )
    assert isinstance(warmup_obj, MultiAssetDataset)
    with localcontext(DECIMAL_CONTEXT):
        warmup_base = replay_monthly_defensive_rotation(warmup_obj, costs=BASE_COSTS)
        warmup_stress = replay_monthly_defensive_rotation(
            warmup_obj, costs=STRESS_COSTS
        )

    result: dict[str, object] = {
        "schema": PRACTICAL_REPLAY_SCHEMA,
        "research_only": True,
        "production_or_trading_approved": False,
        "official_sptr_benchmark_available": False,
        "official_sp500_outperformance_claimed": False,
        "warmup_admission": warmup_admission.to_dict(),
        "warmup_replay": {
            "base": {
                "replay_identity": warmup_base.identity,
                "initial_equity": str(warmup_base.initial_equity),
                "final_equity": str(warmup_base.daily_marks[-1].equity),
                "fill_count": len(warmup_base.fills),
                "turnover": str(warmup_base.turnover),
            },
            "stress": {
                "replay_identity": warmup_stress.identity,
                "initial_equity": str(warmup_stress.initial_equity),
                "final_equity": str(warmup_stress.daily_marks[-1].equity),
                "fill_count": len(warmup_stress.fills),
                "turnover": str(warmup_stress.turnover),
            },
        },
        "confirmation_opened": confirmation_dir is not None,
        "confirmation_admission": None,
        "confirmation_replay": None,
    }
    if confirmation_dir is None:
        return result

    conf_admission, conf_obj = admit_practical_alpaca_packet(
        confirmation_dir, expected_stage="confirmation"
    )
    assert isinstance(conf_obj, ConfirmationDataset)
    with localcontext(DECIMAL_CONTEXT):
        warmup_series = tuple(item.bars for item in warmup_obj.datasets)
        warmup_dates = tuple(_session_date(bar) for bar in warmup_series[0])
        conf_series = tuple(item.bars for item in conf_obj.datasets)
        conf_dates = tuple(_session_date(bar) for bar in conf_series[0])
        if warmup_dates[-1] >= conf_dates[0]:
            raise PracticalAcquisitionError("warmup and confirmation overlap")
        combined_series = tuple(
            tuple(warmup_series[i]) + tuple(conf_series[i])
            for i in range(len(UNIVERSE))
        )
        combined_dates = warmup_dates + conf_dates
        input_bindings = (
            ConfirmationInputBinding(
                "A147_PRE_2024_WARMUP",
                warmup_admission.dataset_identity,
                warmup_admission.dataset_sha256,
                warmup_admission.dataset_byte_length,
                PRICE_BASIS,
                DATA_START.date(),
                DATA_END_EXCLUSIVE.date(),
            ),
            conf_obj.evidence_binding(),
        )
        pair_identity = _confirmation_input_pair_identity(input_bindings)
        base_replay = _build_confirmation_replay(
            pair_identity, combined_series, combined_dates, BASE_COSTS
        )
        stress_replay = _build_confirmation_replay(
            pair_identity, combined_series, combined_dates, STRESS_COSTS
        )
        _validate_confirmation_replay(base_replay, combined_series, combined_dates)
        _validate_confirmation_replay(stress_replay, combined_series, combined_dates)
        if not _same_signal_decisions(base_replay.targets, stress_replay.targets):
            raise PracticalAcquisitionError(
                "BASE and STRESS diverged on monthly signal decisions"
            )
        base_case = _build_confirmation_case(base_replay)
        stress_case = _build_confirmation_case(stress_replay)
        passive = _passive_comparisons(conf_obj)
        classification = _classify_confirmation_stress(stress_case.partitions[0])

    result["confirmation_admission"] = conf_admission.to_dict()
    result["confirmation_replay"] = {
        "pair_identity": pair_identity,
        "classification": classification.value,
        "base_full_net_return": str(base_case.partitions[0].net_return),
        "stress_full_net_return": str(stress_case.partitions[0].net_return),
        "stress_full_max_drawdown": str(stress_case.partitions[0].maximum_drawdown),
        "descriptive_passive_comparisons": [
            {
                "symbol": item.symbol,
                "basis": item.basis,
                "start_session": item.start_session.isoformat(),
                "end_session": item.end_session.isoformat(),
                "price_return": str(item.price_return),
            }
            for item in passive
        ],
    }
    return result


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--stage",
        choices=("warmup", "confirmation", "replay"),
        required=True,
    )
    parser.add_argument("--execute-alpaca-acquisition", action="store_true")
    parser.add_argument("--owner-consent", action="store_true")
    parser.add_argument("--agreement-acknowledged", action="store_true")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--warmup-dir", type=Path)
    parser.add_argument("--confirmation-dir", type=Path)
    return parser


def main(
    argv: list[str] | None = None,
    *,
    stream: TextIO | None = None,
    transport_factory: Callable[[], AlpacaHistoricalBarsTransport] | None = None,
) -> int:
    parser = build_argument_parser()
    args = parser.parse_args(argv)
    out = sys.stdout if stream is None else stream
    if args.stage in {"warmup", "confirmation"}:
        if not (
            args.execute_alpaca_acquisition
            and args.owner_consent
            and args.agreement_acknowledged
            and args.output_dir is not None
        ):
            parser.error(
                "acquisition requires --execute-alpaca-acquisition, "
                "--owner-consent, --agreement-acknowledged, and --output-dir"
            )
        acquired = acquire_practical_alpaca_dataset(
            stage=args.stage,
            output_dir=args.output_dir,
            owner_consent=True,
            agreement_acknowledged=True,
            transport_factory=transport_factory,
        )
        print(
            json.dumps(
                {
                    "stage": acquired.stage,
                    "output_dir": str(acquired.output_dir),
                    "dataset_file": str(acquired.dataset_file),
                    "manifest_file": str(acquired.manifest_file),
                    "dataset_identity": acquired.dataset_identity,
                    "dataset_sha256": acquired.dataset_sha256,
                    "manifest_sha256": acquired.manifest_sha256,
                    "sessions_per_symbol": acquired.sessions_per_symbol,
                    "total_pages": acquired.total_pages,
                    "research_only": True,
                    "production_or_trading_approved": False,
                },
                sort_keys=True,
            ),
            file=out,
            flush=True,
        )
        return 0
    if args.warmup_dir is None:
        parser.error("replay requires --warmup-dir")
    report = run_practical_research_replay(
        warmup_dir=args.warmup_dir,
        confirmation_dir=args.confirmation_dir,
    )
    print(json.dumps(report, sort_keys=True), file=out, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
