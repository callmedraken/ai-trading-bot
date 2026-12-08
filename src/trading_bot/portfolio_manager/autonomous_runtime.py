"""Architecture 147 autonomous runtime, OAuth monitor, equity curve, and backups.

Implements manual Start -> unattended daily/month-end shadow cycle -> manual Stop
components for Portfolio Manager:
- OAuth token expiry evaluation with explicit UTC validation.
- Account-namespaced monotonic SQLite equity curve store with context-isolated
  Decimal return calculations.
- Deterministic NYSE session scheduler enforcing kill-switch, token-expiry,
  session deduplication, and pre-preview reconciliation gates with
  `dispatch_authorized=False` unconditionally enforced.
- Read-only SQLite backup and `PRAGMA integrity_check` manifest verification.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Context, Decimal, localcontext
from enum import StrEnum
from pathlib import Path
from threading import Lock
from typing import Final
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

from trading_bot.domain._validation import normalize_utc
from trading_bot.market_calendar.exceptions import (
    CalendarDateOutOfRangeError,
    InvalidCalendarInputError,
)
from trading_bot.market_calendar.nyse import NYSEMarketCalendar
from trading_bot.portfolio_manager.market_data import XNYS_REGULAR_CLOSE_LOCAL
from trading_bot.portfolio_manager.models import (
    AccountBinding,
    PortfolioObservation,
    canonical_decimal,
)
from trading_bot.portfolio_manager.supervised_execution import (
    SupervisedExecutionCoordinator,
)
from trading_bot.portfolio_manager.trading_window import (
    TradingWindowAssessment,
    TradingWindowEvaluator,
    TradingWindowState,
)

_NEW_YORK: Final[ZoneInfo] = ZoneInfo("America/New_York")
_AUTONOMOUS_NAMESPACE: Final[UUID] = UUID("3b9f5b1e-9a4e-5d7c-b32a-8c2d6e4f1a09")
_FIXED_DECIMAL_CONTEXT: Final[Context] = Context(prec=50)
_EQUITY_SCHEMA: Final[str] = "portfolio-manager-equity-curve/v1"
_REQUIRED_TABLES: Final[frozenset[str]] = frozenset(
    {"store_metadata", "equity_curve_points"}
)
_STORE_METADATA_COLUMNS: Final[frozenset[str]] = frozenset({"name", "value"})
_EQUITY_POINT_COLUMNS: Final[frozenset[str]] = frozenset(
    {
        "sequence",
        "observed_at_utc",
        "session_date",
        "portfolio_equity",
        "cash",
        "benchmark_symbol",
        "benchmark_close",
    }
)
_HEX64: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_VALID_OAUTH_STATUSES: Final[frozenset[str]] = frozenset(
    {"FRESH", "EXPIRING_SOON", "EXPIRED"}
)
_ZERO: Final[Decimal] = Decimal("0")
_HUNDRED: Final[Decimal] = Decimal("100")


class AutonomousRuntimeError(RuntimeError):
    """Fail-closed error for autonomous scheduling, store, or backup invariants."""


class ScheduledCycleAction(StrEnum):
    """Deterministic outcome of one autonomous desktop scheduler evaluation."""

    SKIP_ALREADY_RAN_SESSION = "SKIP_ALREADY_RAN_SESSION"
    RUN_DAILY_HEALTH_AND_SHADOW = "RUN_DAILY_HEALTH_AND_SHADOW"
    RUN_MONTH_END_REBALANCE_PREVIEW = "RUN_MONTH_END_REBALANCE_PREVIEW"
    HALT_KILL_SWITCH = "HALT_KILL_SWITCH"
    HALT_TOKEN_EXPIRED = "HALT_TOKEN_EXPIRED"
    HALT_RECONCILIATION_BLOCKED = "HALT_RECONCILIATION_BLOCKED"


def _require_nonblank(value: object, field_name: str) -> str:
    if type(value) is not str or not value.strip():
        raise ValueError(f"{field_name} must be a nonblank string")
    return value


def _require_hex64(value: object, field_name: str) -> str:
    if type(value) is not str or _HEX64.fullmatch(value) is None:
        raise ValueError(f"{field_name} must be 64 lowercase hex characters")
    return value


def _require_date(value: object, field_name: str) -> date:
    if type(value) is not date:
        raise TypeError(f"{field_name} must be a date")
    return value


def _require_bool(value: object, field_name: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{field_name} must be a bool")
    return value


def _require_finite_decimal(
    value: object, field_name: str, *, allow_zero: bool
) -> Decimal:
    if not isinstance(value, Decimal):
        raise TypeError(f"{field_name} must be a Decimal")
    if not value.is_finite():
        raise ValueError(f"{field_name} must be finite")
    if allow_zero:
        if value < _ZERO:
            raise ValueError(f"{field_name} must be nonnegative")
    elif value <= _ZERO:
        raise ValueError(f"{field_name} must be positive")
    return _ZERO if value == _ZERO else value


def _require_optional_finite_decimal(value: object, field_name: str) -> Decimal | None:
    if value is None:
        return None
    if not isinstance(value, Decimal):
        raise TypeError(f"{field_name} must be a Decimal or None")
    if not value.is_finite():
        raise ValueError(f"{field_name} must be finite")
    return _ZERO if value == _ZERO else value


def _frame(values: tuple[str, ...]) -> str:
    return "".join(f"{len(item)}:{item}" for item in values)


def _derive_cycle_id(
    account_fingerprint: str,
    latest_closed_session: date,
    action: ScheduledCycleAction,
) -> str:
    return str(
        uuid5(
            _AUTONOMOUS_NAMESPACE,
            _frame(
                (
                    "portfolio-manager-autonomous/v1",
                    "cycle",
                    account_fingerprint,
                    latest_closed_session.isoformat(),
                    action.value,
                )
            ),
        )
    )


def _ny_noon_utc(session_date: date) -> datetime:
    return datetime.combine(session_date, time(12, 0), tzinfo=_NEW_YORK).astimezone(UTC)


def _session_close_utc(
    session_date: date,
    calendar: NYSEMarketCalendar,
) -> datetime:
    custom = getattr(calendar, "session_close_utc", None)
    if callable(custom):
        return normalize_utc(custom(session_date), "session_close_utc")
    return datetime.combine(
        session_date,
        XNYS_REGULAR_CLOSE_LOCAL,
        tzinfo=_NEW_YORK,
    ).astimezone(UTC)


def _normalize_benchmark_pair(
    benchmark_symbol: str | None,
    benchmark_close: Decimal | None,
) -> tuple[str | None, Decimal | None]:
    if (benchmark_symbol is None) != (benchmark_close is None):
        raise ValueError(
            "benchmark_symbol and benchmark_close must both be provided or both be None"
        )
    if benchmark_symbol is None:
        return None, None
    symbol_val = _require_nonblank(benchmark_symbol, "benchmark_symbol").strip()
    close_val = _require_finite_decimal(
        benchmark_close, "benchmark_close", allow_zero=False
    )
    return symbol_val, close_val


@dataclass(frozen=True, slots=True)
class OAuthTokenExpiryStatus:
    """Evaluated OAuth token freshness status without exposing token secrets."""

    expires_at_utc: datetime
    checked_at_utc: datetime
    remaining_seconds: int
    warning_threshold_seconds: int
    status: str
    reauth_required: bool
    summary: str

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "expires_at_utc",
            normalize_utc(self.expires_at_utc, "expires_at_utc"),
        )
        object.__setattr__(
            self,
            "checked_at_utc",
            normalize_utc(self.checked_at_utc, "checked_at_utc"),
        )
        if type(self.remaining_seconds) is not int:
            raise TypeError("remaining_seconds must be an int")
        if type(self.warning_threshold_seconds) is not int:
            raise TypeError("warning_threshold_seconds must be an int")
        if self.warning_threshold_seconds < 0:
            raise ValueError("warning_threshold_seconds must be nonnegative")
        if self.status not in _VALID_OAUTH_STATUSES:
            raise ValueError(f"unsupported OAuth expiry status: {self.status!r}")
        _require_bool(self.reauth_required, "reauth_required")
        if (self.status == "EXPIRED") != self.reauth_required:
            raise ValueError("reauth_required must be True if and only if EXPIRED")
        _require_nonblank(self.summary, "summary")


def evaluate_oauth_token_expiry(
    *,
    expires_at_utc: datetime,
    now_utc: datetime,
    warning_threshold: timedelta = timedelta(hours=24),
) -> OAuthTokenExpiryStatus:
    """Evaluate OAuth token expiry and warning status in explicit UTC."""
    expires_utc = normalize_utc(expires_at_utc, "expires_at_utc")
    checked_utc = normalize_utc(now_utc, "now_utc")
    if not isinstance(warning_threshold, timedelta):
        raise TypeError("warning_threshold must be a timedelta")
    if warning_threshold <= timedelta(0):
        raise ValueError("warning_threshold must be greater than zero")

    threshold_seconds = int(warning_threshold.total_seconds())
    remaining_seconds = int((expires_utc - checked_utc).total_seconds())

    if remaining_seconds <= 0:
        status = "EXPIRED"
        reauth_required = True
        summary = (
            f"OAuth token expired at {expires_utc.isoformat()} "
            f"(remaining_seconds={remaining_seconds}); re-authentication required"
        )
    elif remaining_seconds <= threshold_seconds:
        status = "EXPIRING_SOON"
        reauth_required = False
        summary = (
            f"OAuth token expiring soon at {expires_utc.isoformat()} "
            f"({remaining_seconds}s remaining; warning threshold {threshold_seconds}s)"
        )
    else:
        status = "FRESH"
        reauth_required = False
        summary = (
            f"OAuth token fresh until {expires_utc.isoformat()} "
            f"({remaining_seconds}s remaining)"
        )

    return OAuthTokenExpiryStatus(
        expires_at_utc=expires_utc,
        checked_at_utc=checked_utc,
        remaining_seconds=remaining_seconds,
        warning_threshold_seconds=threshold_seconds,
        status=status,
        reauth_required=reauth_required,
        summary=summary,
    )


def _normalize_benchmark_pair(
    benchmark_symbol: str | None,
    benchmark_close: Decimal | None,
) -> tuple[str | None, Decimal | None]:
    if (benchmark_symbol is None) != (benchmark_close is None):
        raise ValueError(
            "benchmark_symbol and benchmark_close must both be provided or both be None"
        )
    if benchmark_symbol is None:
        return None, None
    symbol_val = _require_nonblank(benchmark_symbol, "benchmark_symbol").strip()
    close_val = _require_finite_decimal(
        benchmark_close, "benchmark_close", allow_zero=False
    )
    return symbol_val, close_val


@dataclass(frozen=True, slots=True)
class EquityCurvePoint:
    """One immutable equity curve observation with optional benchmark return."""

    observed_at_utc: datetime
    session_date: date
    portfolio_equity: Decimal
    cash: Decimal
    benchmark_symbol: str | None = None
    benchmark_close: Decimal | None = None
    portfolio_return_pct: Decimal | None = None
    benchmark_return_pct: Decimal | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "observed_at_utc",
            normalize_utc(self.observed_at_utc, "observed_at_utc"),
        )
        _require_date(self.session_date, "session_date")
        object.__setattr__(
            self,
            "portfolio_equity",
            _require_finite_decimal(
                self.portfolio_equity, "portfolio_equity", allow_zero=False
            ),
        )
        object.__setattr__(
            self,
            "cash",
            _require_finite_decimal(self.cash, "cash", allow_zero=True),
        )
        bench_sym_val, bench_close_val = _normalize_benchmark_pair(
            self.benchmark_symbol, self.benchmark_close
        )
        object.__setattr__(self, "benchmark_symbol", bench_sym_val)
        object.__setattr__(self, "benchmark_close", bench_close_val)
        object.__setattr__(
            self,
            "portfolio_return_pct",
            _require_optional_finite_decimal(
                self.portfolio_return_pct, "portfolio_return_pct"
            ),
        )
        object.__setattr__(
            self,
            "benchmark_return_pct",
            _require_optional_finite_decimal(
                self.benchmark_return_pct, "benchmark_return_pct"
            ),
        )


def _require_columns(
    connection: sqlite3.Connection, table: str, expected: frozenset[str]
) -> None:
    columns = {
        row[1] for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
    }
    if columns != expected:
        raise AutonomousRuntimeError(
            f"equity curve database table {table} schema mismatch"
        )


def _initialize_equity_schema(
    connection: sqlite3.Connection, account_fingerprint: str
) -> None:
    existing_tables = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }
    if not existing_tables:
        connection.execute(
            "CREATE TABLE store_metadata (name TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.execute(
            "CREATE TABLE equity_curve_points ("
            "sequence INTEGER PRIMARY KEY AUTOINCREMENT, "
            "observed_at_utc TEXT NOT NULL UNIQUE, "
            "session_date TEXT NOT NULL, "
            "portfolio_equity TEXT NOT NULL, "
            "cash TEXT NOT NULL, "
            "benchmark_symbol TEXT, "
            "benchmark_close TEXT)"
        )
        connection.executemany(
            "INSERT INTO store_metadata (name, value) VALUES (?, ?)",
            (
                ("schema", _EQUITY_SCHEMA),
                ("account_fingerprint", account_fingerprint),
            ),
        )
        return

    if frozenset(existing_tables) != _REQUIRED_TABLES:
        raise AutonomousRuntimeError("equity curve database schema is incomplete")
    metadata = dict(
        connection.execute("SELECT name, value FROM store_metadata").fetchall()
    )
    if (
        metadata.get("schema") != _EQUITY_SCHEMA
        or metadata.get("account_fingerprint") != account_fingerprint
    ):
        raise AutonomousRuntimeError(
            "equity curve database identity or schema mismatch"
        )
    _require_columns(connection, "store_metadata", _STORE_METADATA_COLUMNS)
    _require_columns(connection, "equity_curve_points", _EQUITY_POINT_COLUMNS)


class _EquityStoreTransaction:
    def __init__(
        self, path: Path, account_fingerprint: str, *, read_only: bool = False
    ) -> None:
        self._path = path
        self._account_fingerprint = account_fingerprint
        self._read_only = read_only
        self._connection: sqlite3.Connection | None = None

    def __enter__(self) -> sqlite3.Connection:
        connection: sqlite3.Connection | None = None
        try:
            if self._read_only:
                uri = f"{self._path.resolve().as_uri()}?mode=ro"
                connection = sqlite3.connect(uri, uri=True, timeout=2.0)
                connection.execute("PRAGMA busy_timeout = 2000")
                connection.execute("BEGIN DEFERRED")
                _initialize_equity_schema(connection, self._account_fingerprint)
            else:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                connection = sqlite3.connect(self._path, timeout=2.0)
                connection.execute("PRAGMA busy_timeout = 2000")
                connection.execute("PRAGMA journal_mode = DELETE")
                connection.execute("PRAGMA synchronous = FULL")
                connection.execute("BEGIN IMMEDIATE")
                _initialize_equity_schema(connection, self._account_fingerprint)
        except AutonomousRuntimeError:
            if connection is not None:
                connection.rollback()
                connection.close()
            raise
        except (OSError, sqlite3.Error):
            if connection is not None:
                connection.rollback()
                connection.close()
            raise AutonomousRuntimeError(
                "equity curve database is unavailable"
            ) from None
        self._connection = connection
        return connection

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: object | None,
    ) -> bool:
        connection = self._connection
        if connection is not None:
            try:
                if self._read_only:
                    connection.rollback()
                elif exc_type is None:
                    connection.commit()
                else:
                    connection.rollback()
            except sqlite3.Error:
                connection.rollback()
                raise AutonomousRuntimeError(
                    "equity curve transaction failed"
                ) from None
            finally:
                connection.close()
        return False


def _compute_return_pct(current: Decimal, baseline: Decimal) -> Decimal:
    with localcontext(_FIXED_DECIMAL_CONTEXT):
        return ((current - baseline) / baseline) * _HUNDRED


def _parse_equity_row(
    row: tuple[object, ...],
) -> tuple[datetime, date, Decimal, Decimal, str | None, Decimal | None]:
    (
        observed_raw,
        session_raw,
        equity_raw,
        cash_raw,
        bench_sym_raw,
        bench_close_raw,
    ) = row
    try:
        observed_at = normalize_utc(
            datetime.fromisoformat(str(observed_raw)), "observed_at_utc"
        )
        session_date = date.fromisoformat(str(session_raw))
        portfolio_equity = _require_finite_decimal(
            Decimal(str(equity_raw)), "portfolio_equity", allow_zero=False
        )
        cash = _require_finite_decimal(Decimal(str(cash_raw)), "cash", allow_zero=True)
        benchmark_symbol = None if bench_sym_raw is None else str(bench_sym_raw)
        benchmark_close = (
            None
            if bench_close_raw is None
            else _require_finite_decimal(
                Decimal(str(bench_close_raw)), "benchmark_close", allow_zero=False
            )
        )
    except Exception as exc:
        raise AutonomousRuntimeError("stored equity curve row is malformed") from exc
    return (
        observed_at,
        session_date,
        portfolio_equity,
        cash,
        benchmark_symbol,
        benchmark_close,
    )


class EquityCurveStore:
    """Account-namespaced SQLite durability for monotonic portfolio equity points."""

    def __init__(self, state_root: str | Path, account_fingerprint: str) -> None:
        if not isinstance(state_root, (str, Path)) or not str(state_root).strip():
            raise ValueError("state_root must be a nonblank path")
        _require_hex64(account_fingerprint, "account_fingerprint")
        self._account_fingerprint = account_fingerprint
        self._path = (
            Path(state_root).expanduser() / account_fingerprint / "equity-curve.sqlite3"
        )

    @property
    def path(self) -> Path:
        """Return the account-namespaced SQLite database path without opening it."""
        return self._path

    @property
    def account_fingerprint(self) -> str:
        """Return the bound account fingerprint."""
        return self._account_fingerprint

    def _transaction(self, *, read_only: bool = False) -> _EquityStoreTransaction:
        return _EquityStoreTransaction(
            self._path, self._account_fingerprint, read_only=read_only
        )

    def record_snapshot(
        self,
        *,
        observed_at_utc: datetime,
        session_date: date,
        portfolio_equity: Decimal,
        cash: Decimal,
        benchmark_symbol: str | None = None,
        benchmark_close: Decimal | None = None,
    ) -> EquityCurvePoint:
        """Persist a strictly monotonic equity curve point."""
        obs_utc = normalize_utc(observed_at_utc, "observed_at_utc")
        _require_date(session_date, "session_date")
        equity_val = _require_finite_decimal(
            portfolio_equity, "portfolio_equity", allow_zero=False
        )
        cash_val = _require_finite_decimal(cash, "cash", allow_zero=True)
        bench_sym_val, bench_close_val = _normalize_benchmark_pair(
            benchmark_symbol, benchmark_close
        )

        with self._transaction() as connection:
            prior_row = connection.execute(
                "SELECT observed_at_utc FROM equity_curve_points "
                "ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            if prior_row is not None:
                try:
                    prior_ts = normalize_utc(
                        datetime.fromisoformat(str(prior_row[0])),
                        "observed_at_utc",
                    )
                except Exception as exc:
                    raise AutonomousRuntimeError(
                        "stored equity curve timestamp is malformed"
                    ) from exc
                if obs_utc <= prior_ts:
                    raise AutonomousRuntimeError(
                        "observed_at_utc must be strictly greater than prior snapshot "
                        f"({obs_utc.isoformat()} <= {prior_ts.isoformat()})"
                    )

            connection.execute(
                "INSERT INTO equity_curve_points ("
                "observed_at_utc, session_date, portfolio_equity, cash, "
                "benchmark_symbol, benchmark_close) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    obs_utc.isoformat(),
                    session_date.isoformat(),
                    canonical_decimal(equity_val),
                    canonical_decimal(cash_val),
                    bench_sym_val,
                    None
                    if bench_close_val is None
                    else canonical_decimal(bench_close_val),
                ),
            )
            connection.execute(
                "INSERT OR REPLACE INTO store_metadata (name, value) VALUES (?, ?)",
                ("last_completed_session", session_date.isoformat()),
            )

            first_row = connection.execute(
                "SELECT observed_at_utc, session_date, portfolio_equity, cash, "
                "benchmark_symbol, benchmark_close "
                "FROM equity_curve_points ORDER BY sequence ASC LIMIT 1"
            ).fetchone()
            assert first_row is not None
            _, _, base_equity, _, _, base_bench_close = _parse_equity_row(first_row)

        portfolio_return_pct = _compute_return_pct(equity_val, base_equity)
        benchmark_return_pct = (
            _compute_return_pct(bench_close_val, base_bench_close)
            if bench_close_val is not None and base_bench_close is not None
            else None
        )
        return EquityCurvePoint(
            observed_at_utc=obs_utc,
            session_date=session_date,
            portfolio_equity=equity_val,
            cash=cash_val,
            benchmark_symbol=bench_sym_val,
            benchmark_close=bench_close_val,
            portfolio_return_pct=portfolio_return_pct,
            benchmark_return_pct=benchmark_return_pct,
        )

    def latest_session_date(self) -> date | None:
        """Return the last persisted session date using a read-only transaction."""
        if not self._path.exists():
            return None
        with self._transaction(read_only=True) as connection:
            meta_row = connection.execute(
                "SELECT value FROM store_metadata WHERE name = 'last_completed_session'"
            ).fetchone()
            if meta_row is not None:
                raw_date = str(meta_row[0])
            else:
                point_row = connection.execute(
                    "SELECT session_date FROM equity_curve_points "
                    "ORDER BY sequence DESC LIMIT 1"
                ).fetchone()
                if point_row is None:
                    return None
                raw_date = str(point_row[0])
        try:
            return date.fromisoformat(raw_date)
        except Exception as exc:
            raise AutonomousRuntimeError(
                "stored last_completed_session is malformed"
            ) from exc

    def list_points(self) -> tuple[EquityCurvePoint, ...]:
        """Return all persisted equity curve points with exact cumulative returns."""
        if not self._path.exists():
            return ()
        with self._transaction(read_only=True) as connection:
            rows = connection.execute(
                "SELECT observed_at_utc, session_date, portfolio_equity, cash, "
                "benchmark_symbol, benchmark_close "
                "FROM equity_curve_points ORDER BY sequence ASC"
            ).fetchall()

        if not rows:
            return ()

        parsed = [_parse_equity_row(row) for row in rows]
        _, _, base_equity, _, _, base_bench_close = parsed[0]
        points: list[EquityCurvePoint] = []
        for (
            observed_at,
            session_date,
            portfolio_equity,
            cash,
            benchmark_symbol,
            benchmark_close,
        ) in parsed:
            portfolio_return_pct = _compute_return_pct(portfolio_equity, base_equity)
            benchmark_return_pct = (
                _compute_return_pct(benchmark_close, base_bench_close)
                if benchmark_close is not None and base_bench_close is not None
                else None
            )
            points.append(
                EquityCurvePoint(
                    observed_at_utc=observed_at,
                    session_date=session_date,
                    portfolio_equity=portfolio_equity,
                    cash=cash,
                    benchmark_symbol=benchmark_symbol,
                    benchmark_close=benchmark_close,
                    portfolio_return_pct=portfolio_return_pct,
                    benchmark_return_pct=benchmark_return_pct,
                )
            )
        return tuple(points)


def _normalize_benchmark_pair(
    benchmark_symbol: str | None,
    benchmark_close: Decimal | None,
) -> tuple[str | None, Decimal | None]:
    if (benchmark_symbol is None) != (benchmark_close is None):
        raise ValueError(
            "benchmark_symbol and benchmark_close must both be provided or both be None"
        )
    if benchmark_symbol is None:
        return None, None
    symbol_val = _require_nonblank(benchmark_symbol, "benchmark_symbol").strip()
    close_val = _require_finite_decimal(
        benchmark_close, "benchmark_close", allow_zero=False
    )
    return symbol_val, close_val


@dataclass(frozen=True, slots=True)
class AutonomousCycleResult:
    """Immutable audit record for one autonomous desktop scheduler cycle."""

    cycle_id: str
    evaluated_at_utc: datetime
    latest_closed_session: date
    action: ScheduledCycleAction
    is_month_end_session: bool
    oauth_status: OAuthTokenExpiryStatus
    reconciliation_clean: bool
    kill_switch_engaged: bool
    equity_recorded: bool
    preview_generated: bool
    dispatch_authorized: bool = False
    diagnostic: str = ""

    def __post_init__(self) -> None:
        _require_nonblank(self.cycle_id, "cycle_id")
        try:
            parsed_id = UUID(self.cycle_id)
        except ValueError:
            raise ValueError("cycle_id must be a valid UUID string") from None
        object.__setattr__(self, "cycle_id", str(parsed_id))
        object.__setattr__(
            self,
            "evaluated_at_utc",
            normalize_utc(self.evaluated_at_utc, "evaluated_at_utc"),
        )
        _require_date(self.latest_closed_session, "latest_closed_session")
        if not isinstance(self.action, ScheduledCycleAction):
            raise TypeError("action must be a ScheduledCycleAction")
        _require_bool(self.is_month_end_session, "is_month_end_session")
        if not isinstance(self.oauth_status, OAuthTokenExpiryStatus):
            raise TypeError("oauth_status must be an OAuthTokenExpiryStatus")
        _require_bool(self.reconciliation_clean, "reconciliation_clean")
        _require_bool(self.kill_switch_engaged, "kill_switch_engaged")
        _require_bool(self.equity_recorded, "equity_recorded")
        _require_bool(self.preview_generated, "preview_generated")
        _require_bool(self.dispatch_authorized, "dispatch_authorized")
        if self.dispatch_authorized is not False:
            raise AutonomousRuntimeError(
                "autonomous runtime cannot authorize live order dispatch"
            )
        _require_nonblank(self.diagnostic, "diagnostic")


class AutonomousDesktopScheduler:
    """Deterministic daily/month-end shadow scheduler with fail-closed safety gates."""

    def __init__(
        self,
        *,
        account_binding: AccountBinding,
        equity_store: EquityCurveStore,
        oauth_expires_at_utc: datetime,
        observe_fn: Callable[[], PortfolioObservation],
        preview_fn: Callable[[PortfolioObservation, datetime], object],
        coordinator: SupervisedExecutionCoordinator | None = None,
        benchmark_close_fn: Callable[[date], tuple[str, Decimal] | None] | None = None,
        warning_threshold: timedelta = timedelta(hours=24),
        calendar: NYSEMarketCalendar | None = None,
        trading_window_evaluator: TradingWindowEvaluator | None = None,
    ) -> None:
        if not isinstance(account_binding, AccountBinding):
            raise TypeError("account_binding must be an AccountBinding")
        if not isinstance(equity_store, EquityCurveStore):
            raise TypeError("equity_store must be an EquityCurveStore")
        if equity_store.account_fingerprint != account_binding.fingerprint:
            raise AutonomousRuntimeError("ACCOUNT_FINGERPRINT_MISMATCH")
        expires_utc = normalize_utc(oauth_expires_at_utc, "oauth_expires_at_utc")
        if not callable(observe_fn):
            raise TypeError("observe_fn must be callable")
        if not callable(preview_fn):
            raise TypeError("preview_fn must be callable")
        if coordinator is not None:
            if not isinstance(coordinator, SupervisedExecutionCoordinator):
                raise TypeError(
                    "coordinator must be a SupervisedExecutionCoordinator or None"
                )
            if coordinator.account_binding.fingerprint != account_binding.fingerprint:
                raise AutonomousRuntimeError("ACCOUNT_FINGERPRINT_MISMATCH")
        if benchmark_close_fn is not None and not callable(benchmark_close_fn):
            raise TypeError("benchmark_close_fn must be callable or None")
        if not isinstance(warning_threshold, timedelta):
            raise TypeError("warning_threshold must be a timedelta")
        if warning_threshold <= timedelta(0):
            raise ValueError("warning_threshold must be greater than zero")
        cal = NYSEMarketCalendar() if calendar is None else calendar
        if not isinstance(cal, NYSEMarketCalendar):
            raise TypeError("calendar must be an NYSEMarketCalendar or None")
        if trading_window_evaluator is None:
            evaluator = TradingWindowEvaluator(calendar=cal)
        elif isinstance(trading_window_evaluator, TradingWindowEvaluator):
            evaluator = trading_window_evaluator
        else:
            raise TypeError(
                "trading_window_evaluator must be a TradingWindowEvaluator or None"
            )

        self._account_binding = account_binding
        self._equity_store = equity_store
        self._oauth_expires_at_utc = expires_utc
        self._observe_fn = observe_fn
        self._preview_fn = preview_fn
        self._coordinator = coordinator
        self._benchmark_close_fn = benchmark_close_fn
        self._warning_threshold = warning_threshold
        self._calendar = cal
        self._trading_window_evaluator = evaluator
        self._cycle_lock = Lock()
        self._last_completed_session: date | None = equity_store.latest_session_date()

    def evaluate_trading_window(self, now_utc: datetime) -> TradingWindowAssessment:
        """Evaluate whether ``now_utc`` falls inside an active NYSE trading window."""
        return self._trading_window_evaluator.evaluate(now_utc)

    def latest_closed_session(self, now_utc: datetime) -> tuple[date, bool]:
        """Resolve latest closed NYSE session and month-end flag as of now_utc."""
        now = normalize_utc(now_utc, "now_utc")
        ny_date = now.astimezone(_NEW_YORK).date()
        try:
            is_session = self._calendar.is_trading_session(_ny_noon_utc(ny_date))
            if is_session:
                close_utc = _session_close_utc(ny_date, self._calendar)
                if now >= close_utc:
                    closed_session = ny_date
                else:
                    closed_session = self._calendar.previous_session(
                        _ny_noon_utc(ny_date)
                    ).session_date
            else:
                closed_session = self._calendar.previous_session(
                    _ny_noon_utc(ny_date)
                ).session_date

            next_session = self._calendar.next_session(
                _ny_noon_utc(closed_session)
            ).session_date
        except (CalendarDateOutOfRangeError, InvalidCalendarInputError) as exc:
            raise AutonomousRuntimeError(str(exc)) from exc

        is_month_end = (next_session.year, next_session.month) != (
            closed_session.year,
            closed_session.month,
        )
        return closed_session, is_month_end

    def _build_result(
        self,
        *,
        now_utc: datetime,
        closed_session: date,
        is_month_end: bool,
        oauth_status: OAuthTokenExpiryStatus,
        action: ScheduledCycleAction,
        reconciliation_clean: bool,
        kill_switch_engaged: bool,
        equity_recorded: bool,
        preview_generated: bool,
        diagnostic: str,
    ) -> AutonomousCycleResult:
        return AutonomousCycleResult(
            cycle_id=_derive_cycle_id(
                self._account_binding.fingerprint,
                closed_session,
                action,
            ),
            evaluated_at_utc=now_utc,
            latest_closed_session=closed_session,
            action=action,
            is_month_end_session=is_month_end,
            oauth_status=oauth_status,
            reconciliation_clean=reconciliation_clean,
            kill_switch_engaged=kill_switch_engaged,
            equity_recorded=equity_recorded,
            preview_generated=preview_generated,
            dispatch_authorized=False,
            diagnostic=diagnostic,
        )

    def run_cycle(
        self, *, now_utc: datetime, force: bool = False
    ) -> AutonomousCycleResult:
        """Execute one deterministic fail-closed evaluation and shadow preview cycle."""
        now = normalize_utc(now_utc, "now_utc")
        _require_bool(force, "force")

        with self._cycle_lock:
            closed_session, is_month_end = self.latest_closed_session(now)
            oauth_status = evaluate_oauth_token_expiry(
                expires_at_utc=self._oauth_expires_at_utc,
                now_utc=now,
                warning_threshold=self._warning_threshold,
            )

            if self._coordinator is not None:
                kill_switch = self._coordinator.store.kill_switch_state()
                if kill_switch.engaged:
                    return self._build_result(
                        now_utc=now,
                        closed_session=closed_session,
                        is_month_end=is_month_end,
                        oauth_status=oauth_status,
                        action=ScheduledCycleAction.HALT_KILL_SWITCH,
                        reconciliation_clean=False,
                        kill_switch_engaged=True,
                        equity_recorded=False,
                        preview_generated=False,
                        diagnostic=f"Halted by kill switch: {kill_switch.reason}",
                    )

            if oauth_status.status == "EXPIRED":
                return self._build_result(
                    now_utc=now,
                    closed_session=closed_session,
                    is_month_end=is_month_end,
                    oauth_status=oauth_status,
                    action=ScheduledCycleAction.HALT_TOKEN_EXPIRED,
                    reconciliation_clean=False,
                    kill_switch_engaged=False,
                    equity_recorded=False,
                    preview_generated=False,
                    diagnostic=oauth_status.summary,
                )

            if closed_session == self._last_completed_session and not force:
                return self._build_result(
                    now_utc=now,
                    closed_session=closed_session,
                    is_month_end=is_month_end,
                    oauth_status=oauth_status,
                    action=ScheduledCycleAction.SKIP_ALREADY_RAN_SESSION,
                    reconciliation_clean=False,
                    kill_switch_engaged=False,
                    equity_recorded=False,
                    preview_generated=False,
                    diagnostic=(
                        f"Session {closed_session.isoformat()} already completed; "
                        "skipping duplicate run"
                    ),
                )

            observation = self._observe_fn()
            if not isinstance(observation, PortfolioObservation):
                raise TypeError("observe_fn must return a PortfolioObservation")
            if observation.account_fingerprint != self._account_binding.fingerprint:
                raise AutonomousRuntimeError("ACCOUNT_FINGERPRINT_MISMATCH")

            reconciliation_clean = False
            if self._coordinator is not None:
                report = self._coordinator.reconcile_broker_state(
                    observation, as_of=now
                )
                if not report.clean:
                    return self._build_result(
                        now_utc=now,
                        closed_session=closed_session,
                        is_month_end=is_month_end,
                        oauth_status=oauth_status,
                        action=ScheduledCycleAction.HALT_RECONCILIATION_BLOCKED,
                        reconciliation_clean=False,
                        kill_switch_engaged=False,
                        equity_recorded=False,
                        preview_generated=False,
                        diagnostic=(
                            "Reconciliation blocked: "
                            + (", ".join(report.blockers) or "UNSPECIFIED")
                        ),
                    )
                reconciliation_clean = True

            portfolio_equity = (
                observation.broker_reported_equity
                if observation.broker_reported_equity is not None
                else observation.locally_computed_equity
            )
            if portfolio_equity is None or portfolio_equity <= _ZERO:
                raise AutonomousRuntimeError(
                    "observation lacks valid positive portfolio equity "
                    "for curve snapshot"
                )
            if observation.cash is None or observation.cash < _ZERO:
                raise AutonomousRuntimeError(
                    "observation lacks valid nonnegative cash for curve snapshot"
                )

            self._preview_fn(observation, now)

            benchmark_symbol: str | None = None
            benchmark_close: Decimal | None = None
            if self._benchmark_close_fn is not None:
                benchmark_result = self._benchmark_close_fn(closed_session)
                if benchmark_result is not None:
                    if (
                        not isinstance(benchmark_result, tuple)
                        or len(benchmark_result) != 2
                    ):
                        raise AutonomousRuntimeError(
                            "benchmark_close_fn must return (symbol, close) or None"
                        )
                    benchmark_symbol, benchmark_close = benchmark_result

            self._equity_store.record_snapshot(
                observed_at_utc=now,
                session_date=closed_session,
                portfolio_equity=portfolio_equity,
                cash=observation.cash,
                benchmark_symbol=benchmark_symbol,
                benchmark_close=benchmark_close,
            )
            self._last_completed_session = closed_session

            action = (
                ScheduledCycleAction.RUN_MONTH_END_REBALANCE_PREVIEW
                if is_month_end
                else ScheduledCycleAction.RUN_DAILY_HEALTH_AND_SHADOW
            )
            return self._build_result(
                now_utc=now,
                closed_session=closed_session,
                is_month_end=is_month_end,
                oauth_status=oauth_status,
                action=action,
                reconciliation_clean=reconciliation_clean,
                kill_switch_engaged=False,
                equity_recorded=True,
                preview_generated=True,
                diagnostic=(
                    f"Completed {action.value} for closed session "
                    f"{closed_session.isoformat()} ({oauth_status.status})"
                ),
            )


def verify_state_backup_integrity(
    *,
    state_root: Path,
    account_fingerprint: str,
    backup_dir: Path,
) -> dict[str, object]:
    """Create read-only SQLite backups and verify `PRAGMA integrity_check`."""
    if not isinstance(state_root, Path):
        raise TypeError("state_root must be a Path")
    if not isinstance(backup_dir, Path):
        raise TypeError("backup_dir must be a Path")
    _require_hex64(account_fingerprint, "account_fingerprint")

    account_dir = state_root / account_fingerprint
    if not account_dir.exists() or not account_dir.is_dir():
        raise AutonomousRuntimeError(
            f"account state directory does not exist: {account_dir}"
        )

    if backup_dir.exists() or backup_dir.is_symlink():
        raise AutonomousRuntimeError(f"backup_dir already exists: {backup_dir}")

    source_dbs = sorted(
        (
            entry
            for entry in account_dir.iterdir()
            if entry.is_file() and not entry.is_symlink() and entry.suffix == ".sqlite3"
        ),
        key=lambda item: item.name,
    )

    backup_dir.mkdir(parents=True, exist_ok=False)
    manifest_files: list[dict[str, object]] = []

    for src_path in source_dbs:
        dst_path = backup_dir / src_path.name
        src_conn: sqlite3.Connection | None = None
        dst_conn: sqlite3.Connection | None = None
        verify_conn: sqlite3.Connection | None = None
        try:
            src_uri = f"{src_path.resolve().as_uri()}?mode=ro"
            src_conn = sqlite3.connect(src_uri, uri=True, timeout=2.0)
            dst_conn = sqlite3.connect(dst_path, timeout=2.0)
            with dst_conn:
                src_conn.backup(dst_conn)
        except sqlite3.Error as exc:
            raise AutonomousRuntimeError(
                f"SQLite backup failed for {src_path.name}: {exc}"
            ) from exc
        finally:
            if dst_conn is not None:
                dst_conn.close()
            if src_conn is not None:
                src_conn.close()

        try:
            verify_uri = f"{dst_path.resolve().as_uri()}?mode=ro"
            verify_conn = sqlite3.connect(verify_uri, uri=True, timeout=2.0)
            integrity_rows = verify_conn.execute("PRAGMA integrity_check").fetchall()
        except sqlite3.Error as exc:
            raise AutonomousRuntimeError(
                f"SQLite integrity check failed for {src_path.name}: {exc}"
            ) from exc
        finally:
            if verify_conn is not None:
                verify_conn.close()

        if integrity_rows != [("ok",)]:
            raise AutonomousRuntimeError(
                f"SQLite integrity check failed for {src_path.name}: {integrity_rows!r}"
            )

        backup_bytes = dst_path.read_bytes()
        manifest_files.append(
            {
                "filename": src_path.name,
                "integrity_check": "ok",
                "size_bytes": len(backup_bytes),
                "sha256": hashlib.sha256(backup_bytes).hexdigest(),
            }
        )

    return {
        "account_fingerprint": account_fingerprint,
        "file_count": len(manifest_files),
        "files": manifest_files,
    }


__all__ = [
    "AutonomousCycleResult",
    "AutonomousDesktopScheduler",
    "AutonomousRuntimeError",
    "EquityCurvePoint",
    "EquityCurveStore",
    "OAuthTokenExpiryStatus",
    "ScheduledCycleAction",
    "TradingWindowAssessment",
    "TradingWindowEvaluator",
    "TradingWindowState",
    "evaluate_oauth_token_expiry",
    "verify_state_backup_integrity",
]
