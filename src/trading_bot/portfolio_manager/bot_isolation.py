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

import json
import os
import re
import sqlite3
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_DOWN, Decimal, InvalidOperation, localcontext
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
BOT2_PREFERENCES_FILENAME: Final[str] = "bot2_preferences.json"
_UNBOUNDED_SLEEVE_CAP: Final[Decimal] = Decimal("1000000000.00")


class PeerBotReserveMode(StrEnum):
    """How Bot 1 reserves capital for peer Bot 2 on a shared brokerage account."""

    AUTO_BOT2 = "auto_bot2"
    MANUAL = "manual"
    OFF = "off"


@dataclass(frozen=True, slots=True)
class PeerBotReserveSummary:
    """Deterministic capital-sleeve breakdown between Bot 1 and peer Bot 2."""

    mode: PeerBotReserveMode
    source: str
    account_equity_usd: Decimal
    peer_allocation_pct: Decimal
    peer_hard_cap_usd: Decimal | None
    reserved_cash_usd: Decimal
    bot1_sleeve_equity_usd: Decimal
    withdrawal_reserve_usd: Decimal
    bot1_investable_equity_usd: Decimal
    status_text: str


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


def _parse_json_decimal(raw: object, field_name: str) -> Decimal:
    if isinstance(raw, bool):
        raise BotIsolationError(f"INVALID_{field_name.upper()}")
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise BotIsolationError(f"INVALID_{field_name.upper()}") from exc
    if not value.is_finite():
        raise BotIsolationError(f"NON_FINITE_{field_name.upper()}")
    return value


def load_bot2_peer_sleeve_policy(
    bot2_data_root: str | Path = INTRADAY_BOT2_DEFAULT_DATA_ROOT,
) -> BotCapitalSleevePolicy | None:
    """Load Bot 2's sleeve policy from ``bot2_preferences.json`` (fail-closed).

    Returns ``None`` only when ``bot2_preferences.json`` does not exist yet.
    Raises ``BotIsolationError`` if the file exists but is unreadable, corrupt,
    or contains invalid allocation bounds so Bot 1 never silently spends Bot 2's
    budget.
    """
    root = Path(bot2_data_root)
    prefs_file = root / BOT2_PREFERENCES_FILENAME
    if not prefs_file.exists():
        return None
    try:
        raw = json.loads(prefs_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BotIsolationError("BOT2_PREFERENCES_CORRUPT_OR_UNREADABLE") from exc
    if not isinstance(raw, dict):
        raise BotIsolationError("BOT2_PREFERENCES_NOT_OBJECT")
    alloc_raw = raw.get("allocation_pct")
    if alloc_raw is None:
        raise BotIsolationError("BOT2_PREFERENCES_MISSING_ALLOCATION_PCT")
    alloc_pct = _parse_json_decimal(alloc_raw, "bot2_allocation_pct")
    if alloc_pct <= _ZERO or alloc_pct > _HUNDRED:
        raise BotIsolationError("BOT2_ALLOCATION_PCT_OUT_OF_RANGE")
    cap_raw = raw.get("hard_cap_usd")
    cap_usd = _UNBOUNDED_SLEEVE_CAP
    if cap_raw not in (None, ""):
        cap_usd = _parse_json_decimal(cap_raw, "bot2_hard_cap_usd")
        if cap_usd <= _ZERO:
            raise BotIsolationError("BOT2_HARD_CAP_USD_OUT_OF_RANGE")
    resolved_root = root.resolve(strict=False)
    return BotCapitalSleevePolicy(
        bot_id=BotId.INTRADAY_BOT2,
        max_sleeve_usd=cap_usd,
        max_sleeve_equity_pct=alloc_pct,
        state_root=resolved_root,
        account_mode=AccountMode.LIMITED_MARGIN_NO_PDT,
        borrow_allowed=False,
        short_selling_allowed=False,
        max_gross_exposure_ratio=_ONE,
        discord_alert_prefix="[BOT 2 INTRADAY]",
    )


def resolve_peer_bot_reserve(
    *,
    account_equity: Decimal,
    mode: PeerBotReserveMode | str = PeerBotReserveMode.AUTO_BOT2,
    manual_reserve_pct: Decimal = _ZERO,
    manual_reserve_cap_usd: Decimal | None = None,
    withdrawal_reserve_pct: Decimal = _ZERO,
    bot2_data_root: str | Path = INTRADAY_BOT2_DEFAULT_DATA_ROOT,
) -> PeerBotReserveSummary:
    """Compute exact Bot 2 reserved cash and Bot 1's resulting investable sleeve."""
    equity = _require_finite_decimal(account_equity, "account_equity", allow_zero=True)
    if isinstance(mode, str):
        try:
            resolved_mode = PeerBotReserveMode(mode.strip().lower())
        except ValueError as exc:
            raise BotIsolationError(f"INVALID_PEER_BOT_RESERVE_MODE:{mode!r}") from exc
    elif isinstance(mode, PeerBotReserveMode):
        resolved_mode = mode
    else:
        raise BotIsolationError("INVALID_PEER_BOT_RESERVE_MODE")

    wd_pct = _require_finite_decimal(
        withdrawal_reserve_pct, "withdrawal_reserve_pct", allow_zero=True
    )
    if wd_pct > Decimal("50"):
        raise BotIsolationError("WITHDRAWAL_RESERVE_PCT_EXCEEDS_50")

    peer_alloc_pct = _ZERO
    peer_cap: Decimal | None = None
    reserved_cash = _ZERO
    source = "off"

    if resolved_mode is PeerBotReserveMode.AUTO_BOT2:
        policy = load_bot2_peer_sleeve_policy(bot2_data_root)
        if policy is None:
            source = "bot2_preferences_absent"
        else:
            source = "bot2_preferences"
            peer_alloc_pct = policy.max_sleeve_equity_pct
            peer_cap = (
                None
                if policy.max_sleeve_usd == _UNBOUNDED_SLEEVE_CAP
                else policy.max_sleeve_usd
            )
            reserved_cash = compute_peer_reserved_cash(
                account_equity=equity,
                peer_sleeve_policy=policy,
            )
    elif resolved_mode is PeerBotReserveMode.MANUAL:
        source = "manual"
        pct = _require_finite_decimal(
            manual_reserve_pct, "manual_reserve_pct", allow_zero=True
        )
        if pct > Decimal("90"):
            raise BotIsolationError("MANUAL_PEER_RESERVE_PCT_EXCEEDS_90")
        peer_alloc_pct = pct
        if manual_reserve_cap_usd is not None:
            peer_cap = _require_finite_decimal(
                manual_reserve_cap_usd, "manual_reserve_cap_usd", allow_zero=False
            )
        if pct > _ZERO and equity > _ZERO:
            policy = BotCapitalSleevePolicy(
                bot_id=BotId.INTRADAY_BOT2,
                max_sleeve_usd=(
                    _UNBOUNDED_SLEEVE_CAP if peer_cap is None else peer_cap
                ),
                max_sleeve_equity_pct=pct,
                state_root=Path(bot2_data_root).resolve(strict=False),
            )
            reserved_cash = compute_peer_reserved_cash(
                account_equity=equity,
                peer_sleeve_policy=policy,
            )

    with localcontext() as ctx:
        ctx.prec = 28
        if reserved_cash > equity:
            reserved_cash = equity.quantize(_CENT, rounding=ROUND_DOWN)
        bot1_sleeve_equity = max(_ZERO, equity - reserved_cash).quantize(
            _CENT, rounding=ROUND_DOWN
        )
        withdrawal_reserve_usd = ((bot1_sleeve_equity * wd_pct) / _HUNDRED).quantize(
            _CENT, rounding=ROUND_DOWN
        )
        bot1_investable = max(
            _ZERO, bot1_sleeve_equity - withdrawal_reserve_usd
        ).quantize(_CENT, rounding=ROUND_DOWN)

    if resolved_mode is PeerBotReserveMode.OFF:
        status_text = (
            f"Coexistence reserve OFF — Bot 1 sleeve: ${bot1_sleeve_equity:,.2f} "
            f"(investable: ${bot1_investable:,.2f})"
        )
    elif source == "bot2_preferences_absent":
        status_text = (
            f"Auto-sync: Bot 2 preferences not found yet — reserving $0.00 · "
            f"Bot 1 sleeve: ${bot1_sleeve_equity:,.2f}"
        )
    else:
        cap_note = f", cap ${peer_cap:,.2f}" if peer_cap is not None else ""
        src_label = (
            "Auto-synced Bot 2" if source == "bot2_preferences" else "Manual Bot 2"
        )
        status_text = (
            f"{src_label}: {peer_alloc_pct:.1f}%{cap_note} -> "
            f"reserving ${reserved_cash:,.2f} of ${equity:,.2f} · "
            f"Bot 1 sleeve: ${bot1_sleeve_equity:,.2f} "
            f"(investable: ${bot1_investable:,.2f})"
        )

    return PeerBotReserveSummary(
        mode=resolved_mode,
        source=source,
        account_equity_usd=equity.quantize(_CENT, rounding=ROUND_DOWN),
        peer_allocation_pct=peer_alloc_pct,
        peer_hard_cap_usd=peer_cap,
        reserved_cash_usd=reserved_cash,
        bot1_sleeve_equity_usd=bot1_sleeve_equity,
        withdrawal_reserve_usd=withdrawal_reserve_usd,
        bot1_investable_equity_usd=bot1_investable,
        status_text=status_text,
    )


def load_bot2_open_lot_quantities(
    bot2_data_root: str | Path = INTRADAY_BOT2_DEFAULT_DATA_ROOT,
) -> dict[str, Decimal]:
    """Read Bot 2's live open-lot share quantities from ``intraday_bot.sqlite3``.

    Strictly read-only (``mode=ro``) and excludes shadow-only rows
    (``shadow_only = 0``). Returns an empty dict if the database or table does
    not exist yet.
    """
    db_path = Path(bot2_data_root) / "intraday_bot.sqlite3"
    if not db_path.exists():
        return {}
    quantities: dict[str, Decimal] = {}
    try:
        uri = f"{db_path.resolve().as_uri()}?mode=ro"
        with sqlite3.connect(uri, uri=True, timeout=2.0) as conn:
            rows = conn.execute(
                "SELECT UPPER(TRIM(symbol)), shares "
                "FROM path_a_positions "
                "WHERE status = 'OPEN' AND shadow_only = 0"
            ).fetchall()
    except sqlite3.Error:
        return {}
    with localcontext() as ctx:
        ctx.prec = 28
        for raw_symbol, raw_shares in rows:
            sym = str(raw_symbol or "").strip().upper()
            if not sym:
                continue
            try:
                qty = Decimal(str(raw_shares))
            except (InvalidOperation, ValueError, TypeError):
                continue
            if qty.is_finite() and qty > _ZERO:
                quantities[sym] = quantities.get(sym, _ZERO) + qty
    return quantities


def compute_unallocated_peer_cash(
    *,
    reserved_cash_usd: Decimal,
    positions: Collection[object],
    bot1_managed_symbols: Collection[str],
    peer_bot_open_quantities: Mapping[str, Decimal] | None = None,
) -> Decimal:
    """Return Bot 2's remaining cash reserve not already held in peer positions.

    Counts both non-Bot-1 symbols and Bot 2's verified live share quantities on
    any symbol shared with Bot 1's universe (e.g., ``SMH``).
    """
    reserved = _require_finite_decimal(
        reserved_cash_usd, "reserved_cash_usd", allow_zero=True
    )
    if reserved == _ZERO:
        return _ZERO
    managed = {str(sym).strip().upper() for sym in bot1_managed_symbols}
    peer_qty_map = {
        str(k).strip().upper(): v
        for k, v in (peer_bot_open_quantities or {}).items()
        if isinstance(v, Decimal) and v.is_finite() and v > _ZERO
    }
    peer_market_value = _ZERO
    with localcontext() as ctx:
        ctx.prec = 28
        for pos in positions:
            sym_obj = getattr(pos, "symbol", None)
            sym_str = (
                getattr(sym_obj, "value", str(sym_obj)).strip().upper()
                if sym_obj is not None
                else ""
            )
            mv = getattr(pos, "market_value", None)
            if not (isinstance(mv, Decimal) and mv.is_finite() and mv > _ZERO):
                continue
            if sym_str and sym_str in managed:
                peer_qty = peer_qty_map.get(sym_str, _ZERO)
                pos_qty = getattr(pos, "quantity", _ZERO)
                if (
                    peer_qty > _ZERO
                    and isinstance(pos_qty, Decimal)
                    and pos_qty.is_finite()
                    and pos_qty > _ZERO
                ):
                    owned_peer_qty = min(pos_qty, peer_qty)
                    peer_market_value += mv * (owned_peer_qty / pos_qty)
                continue
            peer_market_value += mv
        return max(_ZERO, reserved - peer_market_value).quantize(
            _CENT, rounding=ROUND_DOWN
        )


def build_bot1_sleeve_adjusted_snapshot(
    shadow_snapshot: object,
    *,
    peer_bot_reserved_cash_usd: Decimal,
    bot1_managed_symbols: Collection[str],
    peer_bot_open_quantities: Mapping[str, Decimal] | None = None,
) -> tuple[object, Decimal]:
    """Return ``(sizing_snapshot, unallocated_peer_cash_usd)`` for Bot 1 sizing.

    Reduces ``cash``, ``unleveraged_buying_power``, and ``equity`` on the sizing
    snapshot by Bot 2's reserved slice, excludes non-Bot-1 symbols, and subtracts
    Bot 2's verified live open-lot shares on any overlapping symbol so Bot 1
    sizes and trims strictly against its own sleeve. The original broker
    observation remains untouched for reconciliation.
    """
    from dataclasses import replace as _dc_replace

    from trading_bot.portfolio_manager.models import PortfolioObservation
    from trading_bot.portfolio_manager.shadow_preview import (
        ShadowPortfolioSnapshot,
        adopt_shadow_observation,
    )

    if not isinstance(shadow_snapshot, ShadowPortfolioSnapshot):
        raise BotIsolationError("INVALID_SHADOW_SNAPSHOT")
    reserved = _require_finite_decimal(
        peer_bot_reserved_cash_usd, "peer_bot_reserved_cash_usd", allow_zero=True
    )
    obs = shadow_snapshot.observation
    if reserved == _ZERO:
        return shadow_snapshot, _ZERO

    peer_qty_map = {
        str(k).strip().upper(): v
        for k, v in (peer_bot_open_quantities or {}).items()
        if isinstance(v, Decimal) and v.is_finite() and v > _ZERO
    }
    unallocated_peer_cash = compute_unallocated_peer_cash(
        reserved_cash_usd=reserved,
        positions=obs.positions,
        bot1_managed_symbols=bot1_managed_symbols,
        peer_bot_open_quantities=peer_qty_map,
    )
    managed = {str(sym).strip().upper() for sym in bot1_managed_symbols}
    bot1_positions_list: list[object] = []
    with localcontext() as ctx:
        ctx.prec = 28
        for pos in obs.positions:
            sym_str = (
                getattr(getattr(pos, "symbol", None), "value", str(pos.symbol))
                .strip()
                .upper()
            )
            if sym_str not in managed:
                continue
            peer_qty = peer_qty_map.get(sym_str, _ZERO)
            if peer_qty > _ZERO and pos.quantity > _ZERO:
                bot1_qty = max(_ZERO, pos.quantity - peer_qty)
                if bot1_qty <= _ZERO:
                    continue
                avail = getattr(pos, "available_to_sell", None)
                adj_avail = (
                    min(avail, bot1_qty)
                    if isinstance(avail, Decimal) and avail.is_finite()
                    else avail
                )
                bot1_positions_list.append(
                    _dc_replace(pos, quantity=bot1_qty, available_to_sell=adj_avail)
                )
            else:
                bot1_positions_list.append(pos)
    bot1_positions = tuple(bot1_positions_list)
    with localcontext() as ctx:
        ctx.prec = 28
        adj_cash = (
            max(_ZERO, obs.cash - unallocated_peer_cash).quantize(
                _CENT, rounding=ROUND_DOWN
            )
            if obs.cash is not None
            else None
        )
        adj_buying_power = (
            max(_ZERO, obs.buying_power - unallocated_peer_cash).quantize(
                _CENT, rounding=ROUND_DOWN
            )
            if obs.buying_power is not None
            else None
        )
        adj_bp = (
            max(_ZERO, obs.unleveraged_buying_power - unallocated_peer_cash).quantize(
                _CENT, rounding=ROUND_DOWN
            )
            if obs.unleveraged_buying_power is not None
            else None
        )
        adj_broker_equity = (
            max(_ZERO, obs.broker_reported_equity - reserved).quantize(
                _CENT, rounding=ROUND_DOWN
            )
            if obs.broker_reported_equity is not None
            else None
        )

    adj_obs = PortfolioObservation(
        account_fingerprint=obs.account_fingerprint,
        observed_account_fingerprint=obs.observed_account_fingerprint,
        observed_at=obs.observed_at,
        provenance=obs.provenance,
        coverage=obs.coverage,
        cash=adj_cash,
        buying_power=adj_buying_power,
        unleveraged_buying_power=adj_bp,
        broker_reported_equity=adj_broker_equity,
        positions=bot1_positions,
        orders=obs.orders,
        conditions=obs.conditions,
    )
    adj_snapshot = adopt_shadow_observation(
        adj_obs,
        shadow_snapshot.account_binding,
        attestation=shadow_snapshot.attestation,
        as_of=shadow_snapshot.adopted_at,
        allow_live_positions=True,
    )
    return adj_snapshot, unallocated_peer_cash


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
