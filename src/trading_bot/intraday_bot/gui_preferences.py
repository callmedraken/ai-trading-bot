"""Durable, secret-free user preferences for Bot 2 (Intraday Trading Bot).

Stores non-secret UI and capital-allocation preferences outside disposable
application files under ``F:\\AI\\intraday_bot_data\\bot2_preferences.json``.
Credentials, OAuth tokens, and Discord webhook URLs are NEVER stored here.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Final

from trading_bot.intraday_bot.state_store import DEFAULT_BOT2_DATA_ROOT

BOT2_PREFERENCES_FILENAME: Final[str] = "bot2_preferences.json"
BOT2_PREFERENCES_SCHEMA: Final[str] = "bot2-path-a-preferences/v1"
VALID_THEMES: Final[frozenset[str]] = frozenset({"dark", "light"})


class Bot2PreferencesError(ValueError):
    """Fail-closed validation error for Bot 2 GUI preferences."""


@dataclass(frozen=True, slots=True)
class Bot2Preferences:
    """Secret-free persisted preferences for Bot 2 Path A desktop console."""

    theme: str = "dark"
    allocation_pct: Decimal = Decimal("50")
    hard_cap_usd: Decimal | None = None
    shadow_equity_usd: Decimal = Decimal("10000.00")

    def __post_init__(self) -> None:
        if self.theme not in VALID_THEMES:
            raise Bot2PreferencesError(f"INVALID_THEME:{self.theme!r}")
        if (
            not self.allocation_pct.is_finite()
            or self.allocation_pct <= Decimal("0")
            or self.allocation_pct > Decimal("100")
        ):
            raise Bot2PreferencesError("INVALID_ALLOCATION_PCT")
        if self.hard_cap_usd is not None and (
            not self.hard_cap_usd.is_finite() or self.hard_cap_usd <= Decimal("0")
        ):
            raise Bot2PreferencesError("INVALID_HARD_CAP_USD")
        if not self.shadow_equity_usd.is_finite() or self.shadow_equity_usd <= Decimal(
            "0"
        ):
            raise Bot2PreferencesError("INVALID_SHADOW_EQUITY_USD")


def preferences_path(data_root: Path = DEFAULT_BOT2_DATA_ROOT) -> Path:
    return Path(data_root) / BOT2_PREFERENCES_FILENAME


def _parse_dec(raw: object, field: str) -> Decimal:
    try:
        val = Decimal(str(raw))
    except InvalidOperation as exc:
        raise Bot2PreferencesError(f"INVALID_DECIMAL:{field}") from exc
    if not val.is_finite():
        raise Bot2PreferencesError(f"NON_FINITE:{field}")
    return val


def load_bot2_preferences(
    data_root: Path = DEFAULT_BOT2_DATA_ROOT,
) -> Bot2Preferences:
    """Load persisted Bot 2 preferences, returning safe defaults if absent."""
    path = preferences_path(data_root)
    if not path.exists():
        return Bot2Preferences()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise Bot2PreferencesError("PREFERENCES_READ_FAILED") from exc
    if not isinstance(raw, dict):
        raise Bot2PreferencesError("PREFERENCES_NOT_OBJECT")
    hard_cap_raw = raw.get("hard_cap_usd")
    return Bot2Preferences(
        theme=str(raw.get("theme", "dark")),
        allocation_pct=_parse_dec(raw.get("allocation_pct", "50"), "allocation_pct"),
        hard_cap_usd=_parse_dec(hard_cap_raw, "hard_cap_usd")
        if hard_cap_raw not in (None, "")
        else None,
        shadow_equity_usd=_parse_dec(
            raw.get("shadow_equity_usd", "10000.00"), "shadow_equity_usd"
        ),
    )


def save_bot2_preferences(
    prefs: Bot2Preferences,
    data_root: Path = DEFAULT_BOT2_DATA_ROOT,
) -> Path:
    """Atomically save validated secret-free Bot 2 preferences."""
    path = preferences_path(data_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": BOT2_PREFERENCES_SCHEMA,
        "theme": prefs.theme,
        "allocation_pct": format(prefs.allocation_pct, "f"),
        "hard_cap_usd": (
            format(prefs.hard_cap_usd, "f") if prefs.hard_cap_usd is not None else None
        ),
        "shadow_equity_usd": format(prefs.shadow_equity_usd, "f"),
    }
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path
