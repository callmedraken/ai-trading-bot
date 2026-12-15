"""Fail-closed multi-bot capital sleeve & shared order-ownership isolation contract.

Establishes the Phase 0 boundary separating Bot 1 (Portfolio Manager,
``portfolio_manager_bot1``) from Bot 2 (Intraday Trading Bot, ``intraday_bot2``)
when both operate against the same Robinhood limited-margin account:

- Enforces current ``AGENTS.md`` safety invariants: ``borrow_allowed=False``,
  ``short_selling_allowed=False``, and unleveraged ``max_gross_exposure_ratio <= 1.0``.
- Supports ``LIMITED_MARGIN_NO_PDT`` (instant intraday buying-power recycling
  with zero margin borrowing) as well as ``CASH`` accounts.
- Computes deterministic, context-independent ``Decimal`` effective sleeve
  budgets and peer-bot reserved cash so Bot 1 monthly rebalances never encroach
  on Bot 2's intraday sleeve.
- Provides ``SharedOrderOwnershipRegistry``, an account-fingerprint-bound
  SQLite registry (``BEGIN IMMEDIATE``, ``PRAGMA synchronous=FULL``, read-only
  query mode) mapping ``broker_order_id -> BotId`` so each bot's reconciler can
  distinguish verified peer-bot orders from manual/external or unknown orders.
"""

from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_DOWN, Decimal, localcontext
from enum import StrEnum
from pathlib import Path
from typing import Final

from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio_manager.gui_preferences import DEFAULT_PM_DATA_ROOT

_HEX64: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}\Z")
_ZERO: Final[Decimal] = Decimal("0")
_ONE: Final[Decimal] = Decimal("1")
_HUNDRED: Final[Decimal] = Decimal("100")
_CENT: Final[Decimal] = Decimal("0.01")

SHARED_ORDER_REGISTRY_SCHEMA: Final[str] = "multi-bot-order-ownership-registry/v1"
SHARED_ORDER_REGISTRY_ROOT: Final[Path] = Path(
    r"F:\AI\portfolio-manager-state\shared-order-registry"
)
INTRADAY_BOT2_DEFAULT_DATA_ROOT: Final[Path] = Path(r"F:\AI\intraday_bot_data")


class BotIsolationError(RuntimeError):
    """Fail-closed error in multi-bot sleeve or order-ownership isolation."""


class BotId(StrEnum):
    """Canonical identities for co-resident trading bots."""

    PORTFOLIO_MANAGER_BOT1 = "portfolio_manager_bot1"
    INTRADAY_BOT2 = "intraday_bot2"


class AccountMode(StrEnum):
    """Supported brokerage account settlement modes (both unleveraged long-only)."""

    CASH = "CASH"
    LIMITED_MARGIN_NO_PDT = "LIMITED_MARGIN_NO_PDT"


def _require_hex64(value: object, field_name: str) -> str:
    if not isinstance(value, str) or _HEX64.fullmatch(value) is None:
        raise BotIsolationError(f"INVALID_{field_name.upper()}_FINGERPRINT")
    return value


def _require_nonblank(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise BotIsolationError(f"INVALID_{field_name.upper()}")
    return value


def _require_finite_decimal(
    value: object, field_name: str, *, allow_zero: bool = False
) -> Decimal:
    if (
        isinstance(value, bool)
        or not isinstance(value, Decimal)
        or not value.is_finite()
    ):
        raise BotIsolationError(f"INVALID_{field_name.upper()}")
    if allow_zero:
        if value < _ZERO:
            raise BotIsolationError(f"NEGATIVE_{field_name.upper()}")
    elif value <= _ZERO:
        raise BotIsolationError(f"NONPOSITIVE_{field_name.upper()}")
    return value


def _require_bool(value: object, field_name: str) -> bool:
    if type(value) is not bool:
        raise BotIsolationError(f"INVALID_{field_name.upper()}_BOOL")
    return value


@dataclass(frozen=True, slots=True)
class BotCapitalSleevePolicy:
    """Validated, fail-closed capital-sleeve and runtime-isolation policy."""

    bot_id: BotId
    max_sleeve_usd: Decimal
    max_sleeve_equity_pct: Decimal
    state_root: Path
    account_mode: AccountMode = AccountMode.LIMITED_MARGIN_NO_PDT
    borrow_allowed: bool = False
    short_selling_allowed: bool = False
    max_gross_exposure_ratio: Decimal = _ONE
    discord_alert_prefix: str = "[BOT]"

    def __post_init__(self) -> None:
        if not isinstance(self.bot_id, BotId):
            raise BotIsolationError("INVALID_BOT_ID")
        if not isinstance(self.account_mode, AccountMode):
            raise BotIsolationError("INVALID_ACCOUNT_MODE")
        _require_finite_decimal(self.max_sleeve_usd, "max_sleeve_usd")
        pct = _require_finite_decimal(
            self.max_sleeve_equity_pct, "max_sleeve_equity_pct"
        )
        if pct > _HUNDRED:
            raise BotIsolationError("MAX_SLEEVE_EQUITY_PCT_EXCEEDS_100")
        borrow = _require_bool(self.borrow_allowed, "borrow_allowed")
        if borrow:
            raise BotIsolationError("BORROW_NOT_AUTHORIZED")
        shorting = _require_bool(self.short_selling_allowed, "short_selling_allowed")
        if shorting:
            raise BotIsolationError("SHORT_SELLING_NOT_AUTHORIZED")
        ratio = _require_finite_decimal(
            self.max_gross_exposure_ratio, "max_gross_exposure_ratio"
        )
        if ratio > _ONE:
            raise BotIsolationError("LEVERAGE_NOT_AUTHORIZED")
        if not isinstance(self.state_root, Path) or not self.state_root.is_absolute():
            raise BotIsolationError("STATE_ROOT_MUST_BE_ABSOLUTE")
        _require_nonblank(self.discord_alert_prefix, "discord_alert_prefix")

    @property
    def instant_intraday_recycling_allowed(self) -> bool:
        """True when limited margin allows same-day recycling without borrowing."""
        return self.account_mode is AccountMode.LIMITED_MARGIN_NO_PDT

    def compute_effective_sleeve_budget(
        self,
        *,
        account_equity: Decimal,
        available_buying_power: Decimal,
    ) -> Decimal:
        """Compute deterministic cash-bounded sleeve budget (cent-quantized down)."""
        equity = _require_finite_decimal(
            account_equity, "account_equity", allow_zero=True
        )
        buying_power = _require_finite_decimal(
            available_buying_power, "available_buying_power", allow_zero=True
        )
        with localcontext() as ctx:
            ctx.prec = 28
            pct_cap = (equity * self.max_sleeve_equity_pct) / _HUNDRED
            raw_budget = min(self.max_sleeve_usd, pct_cap, buying_power)
            return raw_budget.quantize(_CENT, rounding=ROUND_DOWN)


def validate_peer_sleeve_isolation(
    bot1_policy: BotCapitalSleevePolicy,
    bot2_policy: BotCapitalSleevePolicy,
) -> None:
    """Fail closed if Bot 1 and Bot 2 policies share identity, root, or >100% equity."""
    if not isinstance(bot1_policy, BotCapitalSleevePolicy) or not isinstance(
        bot2_policy, BotCapitalSleevePolicy
    ):
        raise BotIsolationError("INVALID_SLEEVE_POLICY_TYPE")
    if bot1_policy.bot_id is bot2_policy.bot_id:
        raise BotIsolationError("DUPLICATE_BOT_ID")
    root1 = bot1_policy.state_root.resolve(strict=False)
    root2 = bot2_policy.state_root.resolve(strict=False)
    norm1 = os.path.normcase(str(root1))
    norm2 = os.path.normcase(str(root2))
    if (
        norm1 == norm2
        or norm1.startswith(norm2 + os.sep)
        or norm2.startswith(norm1 + os.sep)
    ):
        raise BotIsolationError("OVERLAPPING_BOT_STATE_ROOTS")
    with localcontext() as ctx:
        ctx.prec = 28
        if (
            bot1_policy.max_sleeve_equity_pct + bot2_policy.max_sleeve_equity_pct
            > _HUNDRED
        ):
            raise BotIsolationError("COMBINED_SLEEVE_EQUITY_PCT_EXCEEDS_100")


def compute_peer_reserved_cash(
    *,
    account_equity: Decimal,
    peer_sleeve_policy: BotCapitalSleevePolicy,
) -> Decimal:
    """Compute cash Bot 1 must reserve so monthly rebalances preserve Bot 2's sleeve."""
    if not isinstance(peer_sleeve_policy, BotCapitalSleevePolicy):
        raise BotIsolationError("INVALID_PEER_SLEEVE_POLICY")
    equity = _require_finite_decimal(account_equity, "account_equity", allow_zero=True)
    with localcontext() as ctx:
        ctx.prec = 28
        pct_cap = (equity * peer_sleeve_policy.max_sleeve_equity_pct) / _HUNDRED
        reserved = min(peer_sleeve_policy.max_sleeve_usd, pct_cap)
        return reserved.quantize(_CENT, rounding=ROUND_DOWN)


def default_bot1_core_sleeve(
    *,
    max_sleeve_usd: Decimal = Decimal("1000000.00"),
    max_sleeve_equity_pct: Decimal = Decimal("80.0"),
    state_root: Path = DEFAULT_PM_DATA_ROOT,
) -> BotCapitalSleevePolicy:
    """Default core sleeve policy for Bot 1 (Portfolio Manager)."""
    return BotCapitalSleevePolicy(
        bot_id=BotId.PORTFOLIO_MANAGER_BOT1,
        max_sleeve_usd=max_sleeve_usd,
        max_sleeve_equity_pct=max_sleeve_equity_pct,
        state_root=state_root,
        account_mode=AccountMode.LIMITED_MARGIN_NO_PDT,
        borrow_allowed=False,
        short_selling_allowed=False,
        max_gross_exposure_ratio=_ONE,
        discord_alert_prefix="[BOT 1 PM]",
    )


def default_bot2_micro_pilot_sleeve(
    *,
    max_sleeve_usd: Decimal = Decimal("1000.00"),
    max_sleeve_equity_pct: Decimal = Decimal("20.0"),
    state_root: Path = INTRADAY_BOT2_DEFAULT_DATA_ROOT,
) -> BotCapitalSleevePolicy:
    """Default micro-pilot sleeve policy for Bot 2 (Intraday Trading Bot)."""
    return BotCapitalSleevePolicy(
        bot_id=BotId.INTRADAY_BOT2,
        max_sleeve_usd=max_sleeve_usd,
        max_sleeve_equity_pct=max_sleeve_equity_pct,
        state_root=state_root,
        account_mode=AccountMode.LIMITED_MARGIN_NO_PDT,
        borrow_allowed=False,
        short_selling_allowed=False,
        max_gross_exposure_ratio=_ONE,
        discord_alert_prefix="[BOT 2 INTRADAY]",
    )


@dataclass(frozen=True, slots=True)
class RegisteredOrderOwnership:
    """Immutable record of one verified bot-owned broker order."""

    account_fingerprint: str
    broker_order_id: str
    ref_id: str
    bot_id: BotId
    symbol: str
    side: str
    recorded_at: datetime


class SharedOrderOwnershipRegistry:
    """Account-fingerprint-bound SQLite registry of broker order ownership.

    Enables Bot 1 and Bot 2 to record every submitted broker order ID under its
    owning ``BotId`` so each bot's reconciler can recognize verified peer-bot
    orders without weakening fail-closed rejection of manual/unknown orders.
    """

    def __init__(self, registry_root: Path = SHARED_ORDER_REGISTRY_ROOT) -> None:
        if not isinstance(registry_root, Path) or not registry_root.is_absolute():
            raise BotIsolationError("REGISTRY_ROOT_MUST_BE_ABSOLUTE")
        self._registry_root = registry_root.resolve(strict=False)
        self._db_path = self._registry_root / "shared_order_ownership.sqlite3"

    @property
    def database_path(self) -> Path:
        return self._db_path

    def _connect_rw(self) -> sqlite3.Connection:
        self._registry_root.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._db_path), timeout=5.0, isolation_level=None)
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = FULL")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS registry_metadata (
                name TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS broker_order_ownership (
                account_fingerprint TEXT NOT NULL,
                broker_order_id TEXT NOT NULL,
                ref_id TEXT NOT NULL,
                bot_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                recorded_at TEXT NOT NULL,
                PRIMARY KEY (account_fingerprint, broker_order_id)
            )
            """
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO registry_metadata(name, value)
            VALUES ('schema', ?)
            """,
            (SHARED_ORDER_REGISTRY_SCHEMA,),
        )
        row = conn.execute(
            "SELECT value FROM registry_metadata WHERE name = 'schema'"
        ).fetchone()
        if row is None or row[0] != SHARED_ORDER_REGISTRY_SCHEMA:
            conn.close()
            raise BotIsolationError("REGISTRY_SCHEMA_MISMATCH")
        return conn

    def _connect_ro(self) -> sqlite3.Connection | None:
        if not self._db_path.is_file():
            return None
        uri = f"{self._db_path.as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0, isolation_level=None)
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def register_order(
        self,
        *,
        account_fingerprint: str,
        broker_order_id: str,
        ref_id: str,
        bot_id: BotId,
        symbol: str,
        side: str,
        recorded_at: datetime,
    ) -> RegisteredOrderOwnership:
        """Atomically register a broker order ID for ``bot_id``; reject conflicts."""
        fp = _require_hex64(account_fingerprint, "account")
        order_id = _require_nonblank(broker_order_id, "broker_order_id")
        ref = _require_nonblank(ref_id, "ref_id")
        if not isinstance(bot_id, BotId):
            raise BotIsolationError("INVALID_BOT_ID")
        sym = _require_nonblank(symbol, "symbol").upper()
        norm_side = _require_nonblank(side, "side").upper()
        if norm_side not in {"BUY", "SELL"}:
            raise BotIsolationError("INVALID_ORDER_SIDE")
        ts = normalize_utc(recorded_at, "recorded_at")

        conn = self._connect_rw()
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                """
                SELECT ref_id, bot_id, symbol, side, recorded_at
                FROM broker_order_ownership
                WHERE account_fingerprint = ? AND broker_order_id = ?
                """,
                (fp, order_id),
            ).fetchone()
            if existing is not None:
                ex_ref, ex_bot, ex_sym, ex_side, ex_ts = existing
                if ex_bot != bot_id.value:
                    conn.execute("ROLLBACK")
                    raise BotIsolationError("ORDER_OWNERSHIP_CONFLICT")
                if ex_ref != ref or ex_sym != sym or ex_side != norm_side:
                    conn.execute("ROLLBACK")
                    raise BotIsolationError("ORDER_METADATA_CONFLICT")
                conn.execute("COMMIT")
                return RegisteredOrderOwnership(
                    account_fingerprint=fp,
                    broker_order_id=order_id,
                    ref_id=ex_ref,
                    bot_id=BotId(ex_bot),
                    symbol=ex_sym,
                    side=ex_side,
                    recorded_at=datetime.fromisoformat(ex_ts),
                )
            conn.execute(
                """
                INSERT INTO broker_order_ownership(
                    account_fingerprint,
                    broker_order_id,
                    ref_id,
                    bot_id,
                    symbol,
                    side,
                    recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (fp, order_id, ref, bot_id.value, sym, norm_side, ts.isoformat()),
            )
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

        return RegisteredOrderOwnership(
            account_fingerprint=fp,
            broker_order_id=order_id,
            ref_id=ref,
            bot_id=bot_id,
            symbol=sym,
            side=norm_side,
            recorded_at=ts,
        )

    def lookup_owner(
        self, *, account_fingerprint: str, broker_order_id: str
    ) -> BotId | None:
        """Return the owning ``BotId`` for ``broker_order_id`` or ``None``."""
        fp = _require_hex64(account_fingerprint, "account")
        order_id = _require_nonblank(broker_order_id, "broker_order_id")
        conn = self._connect_ro()
        if conn is None:
            return None
        try:
            row = conn.execute(
                """
                SELECT bot_id
                FROM broker_order_ownership
                WHERE account_fingerprint = ? AND broker_order_id = ?
                """,
                (fp, order_id),
            ).fetchone()
            return BotId(row[0]) if row is not None else None
        finally:
            conn.close()

    def known_order_ids_for_bot(
        self, *, account_fingerprint: str, bot_id: BotId
    ) -> frozenset[str]:
        """Return all broker order IDs owned by ``bot_id`` on this account."""
        fp = _require_hex64(account_fingerprint, "account")
        if not isinstance(bot_id, BotId):
            raise BotIsolationError("INVALID_BOT_ID")
        conn = self._connect_ro()
        if conn is None:
            return frozenset()
        try:
            rows = conn.execute(
                """
                SELECT broker_order_id
                FROM broker_order_ownership
                WHERE account_fingerprint = ? AND bot_id = ?
                """,
                (fp, bot_id.value),
            ).fetchall()
            return frozenset(row[0] for row in rows)
        finally:
            conn.close()

    def known_peer_bot_order_ids(
        self, *, account_fingerprint: str, own_bot_id: BotId
    ) -> frozenset[str]:
        """Return all broker order IDs owned by *other* registered bots."""
        fp = _require_hex64(account_fingerprint, "account")
        if not isinstance(own_bot_id, BotId):
            raise BotIsolationError("INVALID_BOT_ID")
        conn = self._connect_ro()
        if conn is None:
            return frozenset()
        try:
            rows = conn.execute(
                """
                SELECT broker_order_id
                FROM broker_order_ownership
                WHERE account_fingerprint = ? AND bot_id != ?
                """,
                (fp, own_bot_id.value),
            ).fetchall()
            return frozenset(row[0] for row in rows)
        finally:
            conn.close()
