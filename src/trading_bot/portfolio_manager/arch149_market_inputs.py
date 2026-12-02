"""Synthetic-only A149 market-input bindings.

These immutable value objects bind structured panel data to its role and
content identity. Separately hashed custody values apply only to synthetic
fixtures. This source/test interface does not read credentials, invoke
providers, verify owner licensing, or admit real data.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import StrEnum
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

from trading_bot.domain import Bar, Symbol
from trading_bot.experiments.filtered_trend_data import (
    PRICE_BASIS,
    UNIVERSE,
    MultiAssetDataset,
    ProviderProvenance,
)
from trading_bot.experiments.historical_research_sessions import (
    AUTHORITY_DIGEST,
    AUTHORITY_IDENTITY,
    published_historical_session_authority,
)
from trading_bot.portfolio_manager.historical_research import (
    CURRENCY,
    ENDPOINT,
    FEED,
    TIMEFRAME,
    HistoricalPriceBasis,
)

SCHEMA = "arch149-market-input-panel/v1"
IDENTITY_VERSION = "arch149-market-input-panel-identity/v1"
BINDING_SCHEMA = "arch149-market-input-binding/v1"
BINDING_IDENTITY_VERSION = "arch149-market-input-binding-identity/v1"
SYNTHETIC_CUSTODY_VERSION = "arch149-synthetic-market-input-custody/v1"
_PANEL_NAMESPACE = UUID("900f67df-66b5-5df7-82db-e585e7af30d9")
_BINDING_NAMESPACE = UUID("8840fb92-c526-5b8b-8da8-6ee6a3f5eb51")
_NEW_YORK = ZoneInfo("America/New_York")


class MarketInputError(ValueError):
    """A market-input shape, coverage, or content-binding failure."""


class MarketInputPurpose(StrEnum):
    """Purpose-specific window whose market input is being bound."""

    A147_WARMUP = "A147_WARMUP"
    A149_CONFIRMATION = "A149_CONFIRMATION"
    SESSION_SHAPED_SYNTHETIC = "SESSION_SHAPED_SYNTHETIC"


class MarketInputQualification(StrEnum):
    """Only qualification this source-only module can produce."""

    SYNTHETIC_ONLY = "SYNTHETIC_ONLY"


def _canonical_json(value: object) -> bytes:
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError):
        raise MarketInputError("market-input content is not canonical JSON") from None


def _decimal_text(value: Decimal) -> str:
    if type(value) is not Decimal or not value.is_finite():
        raise MarketInputError("bar prices must be finite Decimal values")
    rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered or "0"


def _session(value: Bar) -> date:
    if (
        type(value) is not Bar
        or value.timestamp.tzinfo is None
        or value.timestamp.utcoffset() is None
    ):
        raise MarketInputError("market-input rows must be timezone-aware Bars")
    return value.timestamp.astimezone(_NEW_YORK).date()


def _bar_material(value: Bar) -> list[object]:
    return [
        value.symbol.value,
        value.timestamp.astimezone(ZoneInfo("UTC")).isoformat(timespec="microseconds"),
        _decimal_text(value.open),
        _decimal_text(value.high),
        _decimal_text(value.low),
        _decimal_text(value.close),
        value.volume,
    ]


def _panel_material(
    basis: HistoricalPriceBasis, series: tuple[MarketInputSeries, ...]
) -> dict[str, object]:
    sessions = tuple(_session(bar) for bar in series[0].bars)
    return {
        "schema": SCHEMA,
        "identity_version": IDENTITY_VERSION,
        "provider": "alpaca-market-data",
        "endpoint": ENDPOINT,
        "timeframe": TIMEFRAME,
        "feed": FEED,
        "currency": CURRENCY,
        "asof": "-",
        "sort": "asc",
        "basis": basis.value,
        "adjustment": basis.adjustment,
        "adjustment_semantics": basis.semantics,
        "calendar": AUTHORITY_IDENTITY,
        "calendar_digest": AUTHORITY_DIGEST,
        "universe": list(UNIVERSE),
        "sessions": [session.isoformat() for session in sessions],
        "series": [
            {
                "symbol": item.symbol.value,
                "bars": [_bar_material(bar) for bar in item.bars],
            }
            for item in series
        ],
    }


def _published_sessions() -> tuple[date, ...]:
    return published_historical_session_authority().sessions


def _expected_sessions(start: date, end: date) -> tuple[date, ...]:
    return tuple(session for session in _published_sessions() if start <= session < end)


@dataclass(frozen=True, slots=True)
class MarketInputSeries:
    """One ordered symbol series in an immutable market-input panel."""

    symbol: Symbol
    bars: tuple[Bar, ...]

    def __post_init__(self) -> None:
        if type(self.symbol) is not Symbol or self.symbol.value not in UNIVERSE:
            raise MarketInputError("series symbol is outside the A149 universe")
        bars = tuple(self.bars)
        if not bars or any(type(bar) is not Bar for bar in bars):
            raise MarketInputError("series requires immutable daily Bar values")
        if any(bar.symbol != self.symbol for bar in bars):
            raise MarketInputError("series contains a bar for another symbol")
        sessions = tuple(_session(bar) for bar in bars)
        if sessions != tuple(sorted(set(sessions))):
            raise MarketInputError("series sessions must be unique and chronological")
        object.__setattr__(self, "bars", bars)


@dataclass(frozen=True, slots=True)
class MarketInputPanel:
    """Complete eight-symbol panel for one explicit provider adjustment basis."""

    basis: HistoricalPriceBasis
    series: tuple[MarketInputSeries, ...]
    identity: str = field(init=False)

    def __post_init__(self) -> None:
        if type(self.basis) is not HistoricalPriceBasis:
            raise MarketInputError("panel basis must use HistoricalPriceBasis")
        series = tuple(self.series)
        if (
            len(series) != len(UNIVERSE)
            or tuple(
                item.symbol.value if type(item) is MarketInputSeries else None
                for item in series
            )
            != UNIVERSE
        ):
            raise MarketInputError("panel must contain the exact ordered A149 universe")
        session_sets = tuple(
            tuple(_session(bar) for bar in item.bars) for item in series
        )
        if any(sessions != session_sets[0] for sessions in session_sets[1:]):
            raise MarketInputError("all panel symbols must have identical sessions")
        material = _panel_material(self.basis, series)
        identity = str(
            uuid5(_PANEL_NAMESPACE, _canonical_json(material).decode("utf-8"))
        )
        object.__setattr__(self, "series", series)
        object.__setattr__(self, "identity", identity)

    @property
    def sessions(self) -> tuple[date, ...]:
        return tuple(_session(bar) for bar in self.series[0].bars)

    @property
    def bars_by_symbol(self) -> dict[str, tuple[Bar, ...]]:
        return {item.symbol.value: item.bars for item in self.series}

    def to_dict(self) -> dict[str, object]:
        return {**_panel_material(self.basis, self.series), "identity": self.identity}

    def to_json(self) -> bytes:
        return _canonical_json(self.to_dict())


def _panel_from_dataset(dataset: MultiAssetDataset) -> MarketInputPanel:
    return MarketInputPanel(
        HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL,
        tuple(
            MarketInputSeries(Symbol(item.symbol), item.bars)
            for item in dataset.datasets
        ),
    )


def _panel_bytes(panel: MarketInputPanel) -> bytes:
    body = panel.to_json()
    if not body or len(body) > 32 * 1024 * 1024:
        raise MarketInputError("market-input panel size is outside the fixed bound")
    return body


@dataclass(frozen=True, slots=True)
class MarketInputBinding:
    """Role-checked content binding; never grants real-source qualification."""

    purpose: MarketInputPurpose
    signal_panel: MarketInputPanel
    execution_panel: MarketInputPanel | None = None
    warmup_dataset: MultiAssetDataset | None = None
    qualification: MarketInputQualification = field(init=False)
    signal_sha256: str = field(init=False)
    signal_byte_length: int = field(init=False)
    execution_sha256: str | None = field(init=False)
    execution_byte_length: int | None = field(init=False)
    custody_identity: str = field(init=False)
    identity: str = field(init=False)

    def __post_init__(self) -> None:
        if type(self.purpose) is not MarketInputPurpose:
            raise MarketInputError("purpose must be a frozen MarketInputPurpose")
        if type(self.signal_panel) is not MarketInputPanel:
            raise MarketInputError("signal_panel must be a MarketInputPanel")
        if self.signal_panel.basis is not HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL:
            raise MarketInputError(
                "signal panel must use the frozen adjustment=all basis"
            )

        if self.purpose is MarketInputPurpose.A147_WARMUP:
            if type(self.warmup_dataset) is not MultiAssetDataset:
                raise MarketInputError(
                    "warmup requires the existing MultiAssetDataset type"
                )
            if self.execution_panel is not None:
                raise MarketInputError(
                    "warmup binds only the accepted adjusted dataset"
                )
            if self.warmup_dataset.price_basis != PRICE_BASIS or any(
                item.provider_provenance != ProviderProvenance()
                for item in self.warmup_dataset.datasets
            ):
                raise MarketInputError(
                    "warmup dataset provenance differs from frozen A147"
                )
            if (
                self.signal_panel.sessions
                != _expected_sessions(date(2016, 1, 1), date(2024, 1, 1))
                or self.signal_panel.bars_by_symbol
                != self.warmup_dataset.bars_by_symbol
            ):
                raise MarketInputError(
                    "warmup content must exactly match its 2016-2023 dataset"
                )
        elif self.purpose is MarketInputPurpose.A149_CONFIRMATION:
            if self.warmup_dataset is not None or self.execution_panel is not None:
                raise MarketInputError(
                    "confirmation binds only the frozen adjusted-price panel"
                )
            expected = _expected_sessions(date(2024, 1, 1), date(2026, 1, 1))
            if not expected or self.signal_panel.sessions != expected:
                raise MarketInputError(
                    "confirmation must cover complete 2024-2025 XNYS sessions"
                )
        else:
            if (
                self.warmup_dataset is not None
                or type(self.execution_panel) is not MarketInputPanel
            ):
                raise MarketInputError(
                    "session-shaped input requires separate signal and execution panels"
                )
            if self.execution_panel.basis is not HistoricalPriceBasis.EXECUTION_RAW:
                raise MarketInputError(
                    "session-shaped execution panel must use adjustment=raw"
                )
            sessions = self.signal_panel.sessions
            if len(sessions) != 1 or self.execution_panel.sessions != sessions:
                raise MarketInputError(
                    "session-shaped panels must bind exactly one common session"
                )
            if sessions[0] not in _published_sessions():
                raise MarketInputError(
                    "session-shaped panel is outside the published XNYS authority"
                )

        signal_bytes = _panel_bytes(self.signal_panel)
        execution_bytes = (
            None if self.execution_panel is None else _panel_bytes(self.execution_panel)
        )
        signal_sha = hashlib.sha256(signal_bytes).hexdigest()
        execution_sha = (
            None
            if execution_bytes is None
            else hashlib.sha256(execution_bytes).hexdigest()
        )
        semantic_material = {
            "schema": BINDING_SCHEMA,
            "identity_version": BINDING_IDENTITY_VERSION,
            "purpose": self.purpose.value,
            "signal_identity": self.signal_panel.identity,
            "execution_identity": None
            if self.execution_panel is None
            else self.execution_panel.identity,
            "warmup_dataset_identity": None
            if self.warmup_dataset is None
            else self.warmup_dataset.identity,
        }
        binding_identity = str(
            uuid5(
                _BINDING_NAMESPACE, _canonical_json(semantic_material).decode("utf-8")
            )
        )
        custody_material = {
            "schema": SYNTHETIC_CUSTODY_VERSION,
            "binding_identity": binding_identity,
            "signal_content_sha256": signal_sha,
            "signal_content_byte_length": len(signal_bytes),
            "execution_content_sha256": execution_sha,
            "execution_content_byte_length": None
            if execution_bytes is None
            else len(execution_bytes),
            "warmup_dataset_content_sha256": (
                None
                if self.warmup_dataset is None
                else hashlib.sha256(
                    self.warmup_dataset.to_json().encode("utf-8")
                ).hexdigest()
            ),
            "warmup_dataset_content_byte_length": (
                None
                if self.warmup_dataset is None
                else len(self.warmup_dataset.to_json().encode("utf-8"))
            ),
            "qualification": MarketInputQualification.SYNTHETIC_ONLY.value,
        }
        custody_identity = str(
            uuid5(_BINDING_NAMESPACE, _canonical_json(custody_material).decode("utf-8"))
        )
        object.__setattr__(
            self, "qualification", MarketInputQualification.SYNTHETIC_ONLY
        )
        object.__setattr__(self, "signal_sha256", signal_sha)
        object.__setattr__(self, "signal_byte_length", len(signal_bytes))
        object.__setattr__(self, "execution_sha256", execution_sha)
        object.__setattr__(
            self,
            "execution_byte_length",
            None if execution_bytes is None else len(execution_bytes),
        )
        object.__setattr__(self, "custody_identity", custody_identity)
        object.__setattr__(self, "identity", binding_identity)

    @property
    def real_source_eligible(self) -> bool:
        """This module has no path that admits real provider data."""

        return False

    @property
    def signal_content(self) -> bytes:
        """Canonical bytes bound by ``signal_sha256``."""

        return _panel_bytes(self.signal_panel)

    @property
    def execution_content(self) -> bytes | None:
        """Canonical raw-panel bytes, when an execution panel is present."""

        return (
            None if self.execution_panel is None else _panel_bytes(self.execution_panel)
        )


def bind_a147_warmup(dataset: MultiAssetDataset) -> MarketInputBinding:
    """Bind existing A147-shaped history without asserting authenticated custody."""

    if type(dataset) is not MultiAssetDataset:
        raise MarketInputError("warmup requires the existing MultiAssetDataset type")
    return MarketInputBinding(
        MarketInputPurpose.A147_WARMUP,
        _panel_from_dataset(dataset),
        warmup_dataset=dataset,
    )


def bind_synthetic_confirmation(
    signal_panel: MarketInputPanel,
) -> MarketInputBinding:
    """Bind one fake adjusted 2024-2025 panel without qualifying real inputs."""

    return MarketInputBinding(MarketInputPurpose.A149_CONFIRMATION, signal_panel)


def bind_synthetic_session_shape(
    signal_panel: MarketInputPanel,
    execution_panel: MarketInputPanel,
) -> MarketInputBinding:
    """Bind fake panels for one date; this does not prove session completion."""

    return MarketInputBinding(
        MarketInputPurpose.SESSION_SHAPED_SYNTHETIC,
        signal_panel,
        execution_panel,
    )


def panel_from_bars(
    basis: HistoricalPriceBasis,
    bars_by_symbol: tuple[tuple[Symbol, tuple[Bar, ...]], ...],
) -> MarketInputPanel:
    """Construct a typed panel from caller-owned immutable in-memory fake rows."""

    if type(bars_by_symbol) is not tuple:
        raise MarketInputError("bars_by_symbol must be an immutable tuple")
    return MarketInputPanel(
        basis,
        tuple(MarketInputSeries(symbol, bars) for symbol, bars in bars_by_symbol),
    )


__all__ = [
    "BINDING_IDENTITY_VERSION",
    "BINDING_SCHEMA",
    "IDENTITY_VERSION",
    "MarketInputBinding",
    "MarketInputError",
    "MarketInputPanel",
    "MarketInputPurpose",
    "MarketInputQualification",
    "MarketInputSeries",
    "SCHEMA",
    "SYNTHETIC_CUSTODY_VERSION",
    "bind_a147_warmup",
    "bind_synthetic_session_shape",
    "bind_synthetic_confirmation",
    "panel_from_bars",
]
