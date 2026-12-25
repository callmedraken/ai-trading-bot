"""Durable, secret-free user preferences for the Portfolio Manager desktop app.

Stores operator UI and shadow-refresh defaults outside disposable application
files (defaulting to ``F:\\AI\\PortfolioManagerData`` per Architecture 147).
No credentials, tokens, or raw account identifiers are ever stored here.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Final

DEFAULT_PM_DATA_ROOT: Final[Path] = Path(r"F:\AI\PortfolioManagerData")
PREFERENCES_SCHEMA: Final[str] = "pm-gui-preferences/v1"
VALID_THEMES: Final[frozenset[str]] = frozenset({"light", "dark"})
VALID_SHADOW_STRATEGIES: Final[frozenset[str]] = frozenset(
    {"a149", "balanced_top3", "low_turn_dual_trend", "strategy_k"}
)
VALID_PEER_BOT_RESERVE_MODES: Final[frozenset[str]] = frozenset(
    {"auto_bot2", "manual", "off"}
)
DEFAULT_UNIVERSE: Final[tuple[str, ...]] = ("SPY", "QQQ", "SHY", "IEF")
_SYMBOL_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Z][A-Z0-9.-]{0,9}$")


class GuiPreferencesError(ValueError):
    """Fail-closed error for invalid or corrupted GUI preferences."""


@dataclass(frozen=True, slots=True)
class PortfolioManagerDataDirs:
    """Resolved durable subdirectories under the Portfolio Manager data root."""

    root: Path
    config_dir: Path
    state_dir: Path
    runs_dir: Path
    logs_dir: Path
    backups_dir: Path

    @property
    def preferences_file(self) -> Path:
        return self.config_dir / "user_preferences.json"

    def ensure_exists(self) -> None:
        for directory in (
            self.root,
            self.config_dir,
            self.state_dir,
            self.runs_dir,
            self.logs_dir,
            self.backups_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)


def resolve_data_dirs(
    data_root: str | Path = DEFAULT_PM_DATA_ROOT,
) -> PortfolioManagerDataDirs:
    """Resolve durable subdirectories under ``data_root``."""
    root = Path(data_root)
    return PortfolioManagerDataDirs(
        root=root,
        config_dir=root / "config",
        state_dir=root / "state",
        runs_dir=root / "runs",
        logs_dir=root / "logs",
        backups_dir=root / "backups",
    )


def parse_universe_text(raw: str) -> tuple[str, ...]:
    """Parse and validate a comma-separated uppercase equity/ETF symbol list."""
    if not isinstance(raw, str):
        raise GuiPreferencesError("universe must be a comma-separated string")
    symbols: list[str] = []
    seen: set[str] = set()
    for part in raw.split(","):
        cleaned = part.strip().upper()
        if not cleaned:
            continue
        if _SYMBOL_RE.fullmatch(cleaned) is None:
            raise GuiPreferencesError(f"INVALID_UNIVERSE_SYMBOL:{cleaned}")
        if cleaned not in seen:
            seen.add(cleaned)
            symbols.append(cleaned)
    if not symbols:
        raise GuiPreferencesError("UNIVERSE_EMPTY")
    return tuple(symbols)


@dataclass(frozen=True, slots=True)
class PortfolioManagerPreferences:
    """Validated user preferences persisted outside the application binary."""

    theme: str = "dark"
    shadow_strategy: str = "low_turn_dual_trend"
    universe: tuple[str, ...] = DEFAULT_UNIVERSE
    withdrawal_reserve_pct: Decimal = Decimal("10")
    open_buffer_minutes: int = 5
    close_buffer_minutes: int = 5
    whole_shares_only: bool = False
    poll_interval_seconds: float = 30.0
    research_interval_seconds: float = 0.0
    peer_bot_reserve_mode: str = "auto_bot2"
    peer_bot_reserve_pct: Decimal = Decimal("0")
    peer_bot_reserve_cap_usd: Decimal | None = None

    def __post_init__(self) -> None:
        if self.theme not in VALID_THEMES:
            raise GuiPreferencesError(f"INVALID_THEME:{self.theme!r}")
        if self.shadow_strategy not in VALID_SHADOW_STRATEGIES:
            raise GuiPreferencesError(
                f"INVALID_SHADOW_STRATEGY:{self.shadow_strategy!r}"
            )
        if not isinstance(self.universe, tuple) or not self.universe:
            raise GuiPreferencesError("UNIVERSE_EMPTY")
        seen: set[str] = set()
        for sym in self.universe:
            if not isinstance(sym, str) or _SYMBOL_RE.fullmatch(sym) is None:
                raise GuiPreferencesError(f"INVALID_UNIVERSE_SYMBOL:{sym!r}")
            if sym in seen:
                raise GuiPreferencesError(f"DUPLICATE_UNIVERSE_SYMBOL:{sym}")
            seen.add(sym)
        if not isinstance(self.withdrawal_reserve_pct, Decimal):
            raise GuiPreferencesError("INVALID_WITHDRAWAL_RESERVE_PCT")
        if (
            not self.withdrawal_reserve_pct.is_finite()
            or self.withdrawal_reserve_pct < Decimal("0")
            or self.withdrawal_reserve_pct > Decimal("50")
        ):
            raise GuiPreferencesError("WITHDRAWAL_RESERVE_PCT_OUT_OF_RANGE")
        if type(self.open_buffer_minutes) is not int or not (
            0 <= self.open_buffer_minutes <= 179
        ):
            raise GuiPreferencesError("OPEN_BUFFER_MINUTES_OUT_OF_RANGE")
        if type(self.close_buffer_minutes) is not int or not (
            0 <= self.close_buffer_minutes <= 179
        ):
            raise GuiPreferencesError("CLOSE_BUFFER_MINUTES_OUT_OF_RANGE")
        if type(self.whole_shares_only) is not bool:
            raise GuiPreferencesError("INVALID_WHOLE_SHARES_ONLY")
        if (
            isinstance(self.poll_interval_seconds, bool)
            or not isinstance(self.poll_interval_seconds, (int, float))
            or self.poll_interval_seconds < 1.0
            or self.poll_interval_seconds > 3600.0
        ):
            raise GuiPreferencesError("POLL_INTERVAL_SECONDS_OUT_OF_RANGE")
        if (
            isinstance(self.research_interval_seconds, bool)
            or not isinstance(self.research_interval_seconds, (int, float))
            or self.research_interval_seconds < 0.0
            or self.research_interval_seconds > 3600.0
        ):
            raise GuiPreferencesError("RESEARCH_INTERVAL_SECONDS_OUT_OF_RANGE")
        if self.peer_bot_reserve_mode not in VALID_PEER_BOT_RESERVE_MODES:
            raise GuiPreferencesError(
                f"INVALID_PEER_BOT_RESERVE_MODE:{self.peer_bot_reserve_mode!r}"
            )
        if not isinstance(self.peer_bot_reserve_pct, Decimal):
            raise GuiPreferencesError("INVALID_PEER_BOT_RESERVE_PCT")
        if (
            not self.peer_bot_reserve_pct.is_finite()
            or self.peer_bot_reserve_pct < Decimal("0")
            or self.peer_bot_reserve_pct > Decimal("90")
        ):
            raise GuiPreferencesError("PEER_BOT_RESERVE_PCT_OUT_OF_RANGE")
        if self.peer_bot_reserve_cap_usd is not None:
            if not isinstance(self.peer_bot_reserve_cap_usd, Decimal):
                raise GuiPreferencesError("INVALID_PEER_BOT_RESERVE_CAP_USD")
            if (
                not self.peer_bot_reserve_cap_usd.is_finite()
                or self.peer_bot_reserve_cap_usd <= Decimal("0")
            ):
                raise GuiPreferencesError("PEER_BOT_RESERVE_CAP_USD_OUT_OF_RANGE")

    @property
    def universe_csv(self) -> str:
        return ",".join(self.universe)

    def to_dict(self) -> dict[str, object]:
        return {
            "schema": PREFERENCES_SCHEMA,
            "theme": self.theme,
            "shadow_strategy": self.shadow_strategy,
            "universe": list(self.universe),
            "withdrawal_reserve_pct": format(self.withdrawal_reserve_pct, "f"),
            "open_buffer_minutes": self.open_buffer_minutes,
            "close_buffer_minutes": self.close_buffer_minutes,
            "whole_shares_only": self.whole_shares_only,
            "poll_interval_seconds": float(self.poll_interval_seconds),
            "research_interval_seconds": float(self.research_interval_seconds),
            "peer_bot_reserve_mode": self.peer_bot_reserve_mode,
            "peer_bot_reserve_pct": format(self.peer_bot_reserve_pct, "f"),
            "peer_bot_reserve_cap_usd": (
                format(self.peer_bot_reserve_cap_usd, "f")
                if self.peer_bot_reserve_cap_usd is not None
                else None
            ),
        }

    @classmethod
    def from_dict(cls, payload: object) -> PortfolioManagerPreferences:
        if not isinstance(payload, dict):
            raise GuiPreferencesError("PREFERENCES_PAYLOAD_NOT_OBJECT")
        schema = payload.get("schema")
        if schema != PREFERENCES_SCHEMA:
            raise GuiPreferencesError(f"UNSUPPORTED_PREFERENCES_SCHEMA:{schema!r}")
        raw_universe = payload.get("universe")
        if not isinstance(raw_universe, list) or not raw_universe:
            raise GuiPreferencesError("INVALID_UNIVERSE")
        universe_tuple = tuple(str(item).strip().upper() for item in raw_universe)
        raw_reserve = payload.get("withdrawal_reserve_pct", "0")
        try:
            reserve_pct = Decimal(str(raw_reserve))
        except (InvalidOperation, ValueError, TypeError) as exc:
            raise GuiPreferencesError("INVALID_WITHDRAWAL_RESERVE_PCT") from exc
        raw_poll = payload.get("poll_interval_seconds", 30.0)
        if isinstance(raw_poll, bool) or not isinstance(raw_poll, (int, float)):
            raise GuiPreferencesError("INVALID_POLL_INTERVAL_SECONDS")
        raw_research_interval = payload.get("research_interval_seconds", 0.0)
        if isinstance(raw_research_interval, bool) or not isinstance(
            raw_research_interval, (int, float)
        ):
            raise GuiPreferencesError("INVALID_RESEARCH_INTERVAL_SECONDS")
        raw_peer_pct = payload.get("peer_bot_reserve_pct", "0")
        try:
            peer_pct = Decimal(str(raw_peer_pct))
        except (InvalidOperation, ValueError, TypeError) as exc:
            raise GuiPreferencesError("INVALID_PEER_BOT_RESERVE_PCT") from exc
        raw_peer_cap = payload.get("peer_bot_reserve_cap_usd")
        peer_cap: Decimal | None = None
        if raw_peer_cap not in (None, ""):
            try:
                peer_cap = Decimal(str(raw_peer_cap))
            except (InvalidOperation, ValueError, TypeError) as exc:
                raise GuiPreferencesError("INVALID_PEER_BOT_RESERVE_CAP_USD") from exc
        return cls(
            theme=str(payload.get("theme", "dark")),
            shadow_strategy=str(payload.get("shadow_strategy", "low_turn_dual_trend")),
            universe=universe_tuple,
            withdrawal_reserve_pct=reserve_pct,
            open_buffer_minutes=payload.get("open_buffer_minutes", 5),
            close_buffer_minutes=payload.get("close_buffer_minutes", 5),
            whole_shares_only=payload.get("whole_shares_only", False),
            poll_interval_seconds=float(raw_poll),
            research_interval_seconds=float(raw_research_interval),
            peer_bot_reserve_mode=str(
                payload.get("peer_bot_reserve_mode", "auto_bot2")
            ),
            peer_bot_reserve_pct=peer_pct,
            peer_bot_reserve_cap_usd=peer_cap,
        )


def load_preferences(
    data_root: str | Path = DEFAULT_PM_DATA_ROOT,
) -> PortfolioManagerPreferences:
    """Load preferences from ``data_root`` or return safe defaults if absent."""
    dirs = resolve_data_dirs(data_root)
    path = dirs.preferences_file
    if not path.exists():
        return PortfolioManagerPreferences()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GuiPreferencesError(f"PREFERENCES_READ_FAILED:{exc}") from exc
    return PortfolioManagerPreferences.from_dict(payload)


def save_preferences(
    preferences: PortfolioManagerPreferences,
    data_root: str | Path = DEFAULT_PM_DATA_ROOT,
) -> Path:
    """Atomically persist ``preferences`` under ``data_root/config``."""
    if not isinstance(preferences, PortfolioManagerPreferences):
        raise TypeError("preferences must be PortfolioManagerPreferences")
    dirs = resolve_data_dirs(data_root)
    dirs.ensure_exists()
    target = dirs.preferences_file
    tmp_path = target.with_suffix(".json.tmp")
    encoded = json.dumps(preferences.to_dict(), indent=2, sort_keys=True) + "\n"
    tmp_path.write_text(encoded, encoding="utf-8")
    os.replace(tmp_path, target)
    return target


__all__ = [
    "DEFAULT_PM_DATA_ROOT",
    "DEFAULT_UNIVERSE",
    "GuiPreferencesError",
    "PREFERENCES_SCHEMA",
    "PortfolioManagerDataDirs",
    "PortfolioManagerPreferences",
    "VALID_PEER_BOT_RESERVE_MODES",
    "VALID_SHADOW_STRATEGIES",
    "VALID_THEMES",
    "load_preferences",
    "parse_universe_text",
    "resolve_data_dirs",
    "save_preferences",
]
