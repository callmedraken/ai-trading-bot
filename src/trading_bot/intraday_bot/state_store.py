"""Bot 2 isolated SQLite durable state store & shadow burn-in evaluator.

Persists Bot 2 sessions, signal audits, shadow/live trades, daily PnL, and the
durable kill-switch latch under an isolated root (default
``F:\\AI\\intraday_bot_data\\intraday_bot.sqlite3``) completely separate from
Bot 1 (``src/trading_bot/portfolio_manager/``).

Uses ``PRAGMA journal_mode=WAL``, ``PRAGMA synchronous=FULL``, and
``BEGIN IMMEDIATE`` write transactions. Source-only: zero network or broker
side effects.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Final

from trading_bot.domain._validation import normalize_utc
from trading_bot.intraday_bot.execution_engine import (
    EntryExecutionOutcome,
    ExecutionMode,
    ExitExecutionOutcome,
)
from trading_bot.intraday_bot.path_a_strategy import PathAOpenPosition
from trading_bot.intraday_bot.signal_engine import SignalEvaluationAudit

DEFAULT_BOT2_DATA_ROOT: Final[Path] = Path(r"F:\AI\intraday_bot_data")
DEFAULT_BOT2_DB_FILENAME: Final[str] = "intraday_bot.sqlite3"
_ZERO: Final[Decimal] = Decimal("0")


class IntradayStateStoreError(RuntimeError):
    """Fail-closed persistence or burn-in evaluation error for Bot 2."""


@dataclass(frozen=True, slots=True)
class PathAClosedPosition:
    """Completed Bot 2 Path A lot for History & win-rate reporting."""

    position_id: str
    symbol: str
    shares: Decimal
    entry_session_date: date
    entry_price: Decimal
    exit_session_date: date
    exit_price: Decimal
    trading_days_held: int
    exit_reason: str
    realized_pnl_usd: Decimal
    shadow_only: bool


@dataclass(frozen=True, slots=True)
class PathADailyRunRecord:
    """Persisted 15:50 ET daily cycle summary for History reporting."""

    session_date: date
    plan_id: str
    execution_mode: ExecutionMode
    executed_at_utc: datetime
    exits_executed: int
    entries_executed: int
    realized_pnl_usd: Decimal
    notes: str


@dataclass(frozen=True, slots=True)
class PathAEquityPoint:
    """Daily Bot 2 Path A equity and SPY benchmark snapshot."""

    session_date: date
    execution_mode: ExecutionMode
    recorded_at_utc: datetime
    bot2_equity_usd: Decimal
    spy_price: Decimal | None
    open_positions_count: int
    cumulative_realized_pnl_usd: Decimal


@dataclass(frozen=True, slots=True)
class BurnInSessionSummary:
    """Persisted end-of-session summary used for Bot 2 burn-in qualification."""

    session_date: date
    execution_mode: ExecutionMode
    spec_id: str
    spec_sha256: str
    opens_at_utc: datetime
    closes_at_utc: datetime
    started_at_utc: datetime
    closed_at_utc: datetime | None
    bars_processed: int
    backfilled_minutes: int
    unhealed_gap_minutes: int
    raw_signals: int
    approved_intents: int
    rejected_signals: int
    entries_executed: int
    exits_executed: int
    realized_pnl_usd: Decimal
    eod_flat_verified: bool
    kill_switch_triggered: bool
    parity_drift_bps: Decimal | None
    clean_session: bool
    notes: str


@dataclass(frozen=True, slots=True)
class PersistedTradeRecord:
    """Persisted Bot 2 shadow or live trade lifecycle record."""

    intent_id: str
    session_date: date
    symbol: str
    shadow_only: bool
    entry_timestamp_utc: datetime
    entry_price: Decimal
    quantity: Decimal
    entry_broker_order_id: str | None
    exit_timestamp_utc: datetime | None
    exit_price: Decimal | None
    exit_trigger: str | None
    exit_broker_order_id: str | None
    realized_pnl_usd: Decimal | None
    status: str


@dataclass(frozen=True, slots=True)
class ShadowBurnInPolicy:
    """Qualification thresholds for advancing Bot 2 from shadow to micro-pilot."""

    min_consecutive_clean_sessions: int = 10
    max_parity_drift_bps: Decimal = Decimal("5")
    require_zero_unhealed_gaps: bool = True
    require_eod_flat: bool = True

    def __post_init__(self) -> None:
        if type(self.min_consecutive_clean_sessions) is not int or not (
            1 <= self.min_consecutive_clean_sessions <= 60
        ):
            raise IntradayStateStoreError("INVALID_MIN_CONSECUTIVE_CLEAN_SESSIONS")
        if (
            isinstance(self.max_parity_drift_bps, bool)
            or not isinstance(self.max_parity_drift_bps, Decimal)
            or not self.max_parity_drift_bps.is_finite()
            or self.max_parity_drift_bps < _ZERO
        ):
            raise IntradayStateStoreError("INVALID_MAX_PARITY_DRIFT_BPS")


@dataclass(frozen=True, slots=True)
class ShadowBurnInVerdict:
    """Deterministic burn-in readiness verdict across completed shadow sessions."""

    passed: bool
    consecutive_clean_sessions: int
    required_sessions: int
    total_completed_shadow_sessions: int
    failing_session_dates: tuple[date, ...]
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PathALifecycleEvent:
    """Durable on-disk audit record for arm/disarm/shutdown/kill-switch events."""

    event_id: int
    recorded_at_utc: datetime
    event_type: str
    execution_mode: ExecutionMode
    summary: str


@dataclass(frozen=True, slots=True)
class PathAExecutionFill:
    """Durable per-fill execution slippage record (signed bps vs signal price)."""

    fill_id: int
    recorded_at_utc: datetime
    session_date: date
    execution_mode: ExecutionMode
    symbol: str
    side: str
    shares: Decimal
    reference_price: Decimal
    fill_price: Decimal
    slippage_bps: Decimal
    slippage_usd: Decimal
    broker_order_id: str | None


@dataclass(frozen=True, slots=True)
class PathASlippageSummary:
    """Aggregate execution slippage metrics across recorded fills."""

    fill_count: int
    avg_slippage_bps: Decimal | None
    median_slippage_bps: Decimal | None
    total_slippage_usd: Decimal


_SCHEMA_SQL: Final[str] = """
CREATE TABLE IF NOT EXISTS bot2_runtime_state (
    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
    kill_switch_latched INTEGER NOT NULL DEFAULT 0,
    kill_switch_reason TEXT NOT NULL DEFAULT '',
    kill_switch_updated_at_utc TEXT,
    execution_mode TEXT NOT NULL DEFAULT 'READ_ONLY_SHADOW',
    active_spec_id TEXT NOT NULL DEFAULT '',
    active_spec_sha256 TEXT NOT NULL DEFAULT ''
);

INSERT OR IGNORE INTO bot2_runtime_state (singleton_id) VALUES (1);

CREATE TABLE IF NOT EXISTS bot2_sessions (
    session_date TEXT PRIMARY KEY,
    execution_mode TEXT NOT NULL,
    spec_id TEXT NOT NULL,
    spec_sha256 TEXT NOT NULL,
    opens_at_utc TEXT NOT NULL,
    closes_at_utc TEXT NOT NULL,
    started_at_utc TEXT NOT NULL,
    closed_at_utc TEXT,
    bars_processed INTEGER NOT NULL DEFAULT 0,
    backfilled_minutes INTEGER NOT NULL DEFAULT 0,
    unhealed_gap_minutes INTEGER NOT NULL DEFAULT 0,
    raw_signals INTEGER NOT NULL DEFAULT 0,
    approved_intents INTEGER NOT NULL DEFAULT 0,
    rejected_signals INTEGER NOT NULL DEFAULT 0,
    entries_executed INTEGER NOT NULL DEFAULT 0,
    exits_executed INTEGER NOT NULL DEFAULT 0,
    realized_pnl_usd TEXT NOT NULL DEFAULT '0',
    eod_flat_verified INTEGER NOT NULL DEFAULT 0,
    kill_switch_triggered INTEGER NOT NULL DEFAULT 0,
    parity_drift_bps TEXT,
    clean_session INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS bot2_signal_audits (
    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_date TEXT NOT NULL,
    timestamp_utc TEXT NOT NULL,
    health_state TEXT NOT NULL,
    backfilled_minutes INTEGER NOT NULL,
    unhealed_gap_minutes INTEGER NOT NULL,
    raw_signal_count INTEGER NOT NULL,
    approved_count INTEGER NOT NULL,
    rejected_count INTEGER NOT NULL,
    detail_json TEXT NOT NULL,
    FOREIGN KEY (session_date) REFERENCES bot2_sessions(session_date)
);

CREATE TABLE IF NOT EXISTS bot2_trades (
    intent_id TEXT PRIMARY KEY,
    session_date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    shadow_only INTEGER NOT NULL,
    entry_timestamp_utc TEXT NOT NULL,
    entry_price TEXT NOT NULL,
    quantity TEXT NOT NULL,
    entry_broker_order_id TEXT,
    exit_timestamp_utc TEXT,
    exit_price TEXT,
    exit_trigger TEXT,
    exit_broker_order_id TEXT,
    realized_pnl_usd TEXT,
    status TEXT NOT NULL,
    FOREIGN KEY (session_date) REFERENCES bot2_sessions(session_date)
);

CREATE TABLE IF NOT EXISTS path_a_positions (
    position_id TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    shares TEXT NOT NULL,
    entry_session_date TEXT NOT NULL,
    entry_price TEXT NOT NULL,
    entry_broker_order_id TEXT,
    trading_days_held INTEGER NOT NULL DEFAULT 0,
    last_counted_session_date TEXT NOT NULL,
    shadow_only INTEGER NOT NULL,
    status TEXT NOT NULL,
    exit_session_date TEXT,
    exit_price TEXT,
    exit_reason TEXT,
    exit_broker_order_id TEXT,
    realized_pnl_usd TEXT
);

CREATE TABLE IF NOT EXISTS path_a_daily_runs (
    session_date TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    execution_mode TEXT NOT NULL,
    executed_at_utc TEXT NOT NULL,
    exits_executed INTEGER NOT NULL DEFAULT 0,
    entries_executed INTEGER NOT NULL DEFAULT 0,
    realized_pnl_usd TEXT NOT NULL DEFAULT '0',
    notes TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (session_date, execution_mode)
);

CREATE TABLE IF NOT EXISTS path_a_equity_curve (
    session_date TEXT NOT NULL,
    execution_mode TEXT NOT NULL,
    recorded_at_utc TEXT NOT NULL,
    bot2_equity_usd TEXT NOT NULL,
    spy_price TEXT,
    open_positions_count INTEGER NOT NULL DEFAULT 0,
    cumulative_realized_pnl_usd TEXT NOT NULL DEFAULT '0',
    PRIMARY KEY (session_date, execution_mode)
);

CREATE TABLE IF NOT EXISTS path_a_lifecycle_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    recorded_at_utc TEXT NOT NULL,
    event_type TEXT NOT NULL,
    execution_mode TEXT NOT NULL,
    summary TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS path_a_execution_fills (
    fill_id INTEGER PRIMARY KEY AUTOINCREMENT,
    recorded_at_utc TEXT NOT NULL,
    session_date TEXT NOT NULL,
    execution_mode TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    shares TEXT NOT NULL,
    reference_price TEXT NOT NULL,
    fill_price TEXT NOT NULL,
    slippage_bps TEXT NOT NULL,
    slippage_usd TEXT NOT NULL,
    broker_order_id TEXT
);
"""


def default_bot2_db_path(data_root: Path | None = None) -> Path:
    """Return the isolated Bot 2 SQLite database path."""
    root = data_root if data_root is not None else DEFAULT_BOT2_DATA_ROOT
    return root / DEFAULT_BOT2_DB_FILENAME


class IntradayStateStore:
    """WAL-mode SQLite persistence layer for Bot 2 shadow & live sessions."""

    def __init__(self, db_path: Path | None = None) -> None:
        self._db_path = db_path if db_path is not None else default_bot2_db_path()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            str(self._db_path),
            isolation_level=None,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=FULL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._conn.executescript(_SCHEMA_SQL)
        self._migrate_path_a_composite_keys()

    def _migrate_path_a_composite_keys(self) -> None:
        """Upgrade legacy single-column PK Path A tables to (session_date, mode)."""
        runs_pk = [
            str(r["name"])
            for r in self._conn.execute("PRAGMA table_info(path_a_daily_runs)")
            if int(r["pk"]) > 0
        ]
        if runs_pk == ["session_date"]:
            with self._write_tx() as cur:
                cur.execute(
                    """
                    CREATE TABLE path_a_daily_runs_v2 (
                        session_date TEXT NOT NULL,
                        plan_id TEXT NOT NULL,
                        execution_mode TEXT NOT NULL,
                        executed_at_utc TEXT NOT NULL,
                        exits_executed INTEGER NOT NULL DEFAULT 0,
                        entries_executed INTEGER NOT NULL DEFAULT 0,
                        realized_pnl_usd TEXT NOT NULL DEFAULT '0',
                        notes TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY (session_date, execution_mode)
                    )
                    """
                )
                cur.execute(
                    """
                    INSERT OR REPLACE INTO path_a_daily_runs_v2
                    SELECT session_date, plan_id, execution_mode, executed_at_utc,
                           exits_executed, entries_executed, realized_pnl_usd, notes
                    FROM path_a_daily_runs
                    """
                )
                cur.execute("DROP TABLE path_a_daily_runs")
                cur.execute(
                    "ALTER TABLE path_a_daily_runs_v2 RENAME TO path_a_daily_runs"
                )

        eq_pk = [
            str(r["name"])
            for r in self._conn.execute("PRAGMA table_info(path_a_equity_curve)")
            if int(r["pk"]) > 0
        ]
        if eq_pk == ["session_date"]:
            with self._write_tx() as cur:
                cur.execute(
                    """
                    CREATE TABLE path_a_equity_curve_v2 (
                        session_date TEXT NOT NULL,
                        execution_mode TEXT NOT NULL,
                        recorded_at_utc TEXT NOT NULL,
                        bot2_equity_usd TEXT NOT NULL,
                        spy_price TEXT,
                        open_positions_count INTEGER NOT NULL DEFAULT 0,
                        cumulative_realized_pnl_usd TEXT NOT NULL DEFAULT '0',
                        PRIMARY KEY (session_date, execution_mode)
                    )
                    """
                )
                cur.execute(
                    """
                    INSERT OR REPLACE INTO path_a_equity_curve_v2
                    SELECT session_date, execution_mode, recorded_at_utc,
                           bot2_equity_usd, spy_price, open_positions_count,
                           cumulative_realized_pnl_usd
                    FROM path_a_equity_curve
                    """
                )
                cur.execute("DROP TABLE path_a_equity_curve")
                cur.execute(
                    "ALTER TABLE path_a_equity_curve_v2 RENAME TO path_a_equity_curve"
                )

    @property
    def db_path(self) -> Path:
        return self._db_path

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> IntradayStateStore:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    @contextmanager
    def _write_tx(self) -> Iterator[sqlite3.Cursor]:
        cur = self._conn.cursor()
        cur.execute("BEGIN IMMEDIATE;")
        try:
            yield cur
            cur.execute("COMMIT;")
        except Exception:
            cur.execute("ROLLBACK;")
            raise
        finally:
            cur.close()

    def get_kill_switch_latched(self) -> tuple[bool, str]:
        row = self._conn.execute(
            "SELECT kill_switch_latched, kill_switch_reason "
            "FROM bot2_runtime_state WHERE singleton_id = 1"
        ).fetchone()
        if row is None:
            return False, ""
        return bool(row["kill_switch_latched"]), str(row["kill_switch_reason"])

    def set_kill_switch_latched(
        self,
        latched: bool,
        *,
        reason: str,
        now_utc: datetime,
    ) -> None:
        ts = normalize_utc(now_utc, "now_utc").isoformat()
        with self._write_tx() as cur:
            cur.execute(
                """
                UPDATE bot2_runtime_state
                SET kill_switch_latched = ?,
                    kill_switch_reason = ?,
                    kill_switch_updated_at_utc = ?
                WHERE singleton_id = 1
                """,
                (1 if latched else 0, reason, ts),
            )

    def record_session_start(
        self,
        *,
        session_date: date,
        execution_mode: ExecutionMode,
        spec_id: str,
        spec_sha256: str,
        opens_at_utc: datetime,
        closes_at_utc: datetime,
        started_at_utc: datetime,
    ) -> None:
        o_iso = normalize_utc(opens_at_utc, "opens_at_utc").isoformat()
        c_iso = normalize_utc(closes_at_utc, "closes_at_utc").isoformat()
        s_iso = normalize_utc(started_at_utc, "started_at_utc").isoformat()
        with self._write_tx() as cur:
            cur.execute(
                """
                INSERT INTO bot2_sessions (
                    session_date, execution_mode, spec_id, spec_sha256,
                    opens_at_utc, closes_at_utc, started_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_date) DO UPDATE SET
                    execution_mode = excluded.execution_mode,
                    spec_id = excluded.spec_id,
                    spec_sha256 = excluded.spec_sha256,
                    opens_at_utc = excluded.opens_at_utc,
                    closes_at_utc = excluded.closes_at_utc,
                    started_at_utc = excluded.started_at_utc
                """,
                (
                    session_date.isoformat(),
                    execution_mode.value,
                    spec_id,
                    spec_sha256,
                    o_iso,
                    c_iso,
                    s_iso,
                ),
            )
            cur.execute(
                """
                UPDATE bot2_runtime_state
                SET execution_mode = ?, active_spec_id = ?, active_spec_sha256 = ?
                WHERE singleton_id = 1
                """,
                (execution_mode.value, spec_id, spec_sha256),
            )

    def record_signal_audit(
        self,
        *,
        session_date: date,
        audit: SignalEvaluationAudit,
    ) -> None:
        detail = {
            "approved_intents": [
                {
                    "intent_id": i.intent_id,
                    "symbol": i.symbol,
                    "signal_close": format(i.signal_close, "f"),
                    "limit_price_cap": format(i.limit_price_cap, "f"),
                    "quote_deviation_bps": format(i.quote_deviation_bps, "f"),
                }
                for i in audit.approved_intents
            ],
            "rejected_signals": [
                {
                    "symbol": r.symbol,
                    "reason": r.reason.value,
                    "detail": r.detail,
                }
                for r in audit.rejected_signals
            ],
        }
        detail_json = json.dumps(detail, sort_keys=True, separators=(",", ":"))
        with self._write_tx() as cur:
            cur.execute(
                """
                INSERT INTO bot2_signal_audits (
                    session_date, timestamp_utc, health_state,
                    backfilled_minutes, unhealed_gap_minutes,
                    raw_signal_count, approved_count, rejected_count, detail_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_date.isoformat(),
                    audit.timestamp_utc.isoformat(),
                    audit.health_state.value,
                    audit.backfilled_minutes,
                    audit.unhealed_gap_minutes,
                    audit.raw_signal_count,
                    len(audit.approved_intents),
                    len(audit.rejected_signals),
                    detail_json,
                ),
            )

    def record_entry(
        self,
        *,
        session_date: date,
        outcome: EntryExecutionOutcome,
    ) -> None:
        if not outcome.executed or outcome.position is None:
            return
        pos = outcome.position
        with self._write_tx() as cur:
            cur.execute(
                """
                INSERT OR REPLACE INTO bot2_trades (
                    intent_id, session_date, symbol, shadow_only,
                    entry_timestamp_utc, entry_price, quantity,
                    entry_broker_order_id, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'OPEN')
                """,
                (
                    pos.intent_id,
                    session_date.isoformat(),
                    pos.symbol,
                    1 if outcome.shadow_only else 0,
                    pos.entry_timestamp_utc.isoformat(),
                    format(pos.entry_price, "f"),
                    format(pos.quantity, "f"),
                    outcome.broker_order_id,
                ),
            )

    def record_exit(self, *, outcome: ExitExecutionOutcome) -> None:
        with self._write_tx() as cur:
            cur.execute(
                """
                UPDATE bot2_trades
                SET exit_timestamp_utc = ?,
                    exit_price = ?,
                    exit_trigger = ?,
                    exit_broker_order_id = ?,
                    realized_pnl_usd = ?,
                    status = 'CLOSED'
                WHERE intent_id = ?
                """,
                (
                    outcome.exit_timestamp_utc.isoformat(),
                    format(outcome.exit_price, "f"),
                    outcome.trigger.value,
                    outcome.broker_order_id,
                    format(outcome.realized_pnl_usd, "f"),
                    outcome.intent_id,
                ),
            )

    def record_session_close(
        self,
        *,
        session_date: date,
        closed_at_utc: datetime,
        bars_processed: int,
        backfilled_minutes: int,
        unhealed_gap_minutes: int,
        raw_signals: int,
        approved_intents: int,
        rejected_signals: int,
        entries_executed: int,
        exits_executed: int,
        realized_pnl_usd: Decimal,
        eod_flat_verified: bool,
        kill_switch_triggered: bool,
        parity_drift_bps: Decimal | None,
        clean_session: bool,
        notes: str = "",
    ) -> BurnInSessionSummary:
        closed_norm = normalize_utc(closed_at_utc, "closed_at_utc")
        drift_str = (
            format(parity_drift_bps, "f") if parity_drift_bps is not None else None
        )
        with self._write_tx() as cur:
            cur.execute(
                """
                UPDATE bot2_sessions
                SET closed_at_utc = ?,
                    bars_processed = ?,
                    backfilled_minutes = ?,
                    unhealed_gap_minutes = ?,
                    raw_signals = ?,
                    approved_intents = ?,
                    rejected_signals = ?,
                    entries_executed = ?,
                    exits_executed = ?,
                    realized_pnl_usd = ?,
                    eod_flat_verified = ?,
                    kill_switch_triggered = ?,
                    parity_drift_bps = ?,
                    clean_session = ?,
                    notes = ?
                WHERE session_date = ?
                """,
                (
                    closed_norm.isoformat(),
                    bars_processed,
                    backfilled_minutes,
                    unhealed_gap_minutes,
                    raw_signals,
                    approved_intents,
                    rejected_signals,
                    entries_executed,
                    exits_executed,
                    format(realized_pnl_usd, "f"),
                    1 if eod_flat_verified else 0,
                    1 if kill_switch_triggered else 0,
                    drift_str,
                    1 if clean_session else 0,
                    notes,
                    session_date.isoformat(),
                ),
            )
        summary = self.get_session_summary(session_date)
        if summary is None:
            raise IntradayStateStoreError(
                f"SESSION_NOT_FOUND_AFTER_CLOSE:{session_date.isoformat()}"
            )
        return summary

    def _row_to_session(self, row: sqlite3.Row) -> BurnInSessionSummary:
        return BurnInSessionSummary(
            session_date=date.fromisoformat(str(row["session_date"])),
            execution_mode=ExecutionMode(str(row["execution_mode"])),
            spec_id=str(row["spec_id"]),
            spec_sha256=str(row["spec_sha256"]),
            opens_at_utc=datetime.fromisoformat(str(row["opens_at_utc"])),
            closes_at_utc=datetime.fromisoformat(str(row["closes_at_utc"])),
            started_at_utc=datetime.fromisoformat(str(row["started_at_utc"])),
            closed_at_utc=(
                datetime.fromisoformat(str(row["closed_at_utc"]))
                if row["closed_at_utc"] is not None
                else None
            ),
            bars_processed=int(row["bars_processed"]),
            backfilled_minutes=int(row["backfilled_minutes"]),
            unhealed_gap_minutes=int(row["unhealed_gap_minutes"]),
            raw_signals=int(row["raw_signals"]),
            approved_intents=int(row["approved_intents"]),
            rejected_signals=int(row["rejected_signals"]),
            entries_executed=int(row["entries_executed"]),
            exits_executed=int(row["exits_executed"]),
            realized_pnl_usd=Decimal(str(row["realized_pnl_usd"])),
            eod_flat_verified=bool(row["eod_flat_verified"]),
            kill_switch_triggered=bool(row["kill_switch_triggered"]),
            parity_drift_bps=(
                Decimal(str(row["parity_drift_bps"]))
                if row["parity_drift_bps"] is not None
                else None
            ),
            clean_session=bool(row["clean_session"]),
            notes=str(row["notes"]),
        )

    def get_session_summary(self, session_date: date) -> BurnInSessionSummary | None:
        row = self._conn.execute(
            "SELECT * FROM bot2_sessions WHERE session_date = ?",
            (session_date.isoformat(),),
        ).fetchone()
        return self._row_to_session(row) if row is not None else None

    def list_session_summaries(
        self, *, limit: int = 100
    ) -> tuple[BurnInSessionSummary, ...]:
        rows = self._conn.execute(
            "SELECT * FROM bot2_sessions ORDER BY session_date ASC LIMIT ?",
            (limit,),
        ).fetchall()
        return tuple(self._row_to_session(r) for r in rows)

    def list_trades(
        self, *, session_date: date | None = None
    ) -> tuple[PersistedTradeRecord, ...]:
        if session_date is None:
            rows = self._conn.execute(
                "SELECT * FROM bot2_trades ORDER BY entry_timestamp_utc ASC"
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM bot2_trades WHERE session_date = ? "
                "ORDER BY entry_timestamp_utc ASC",
                (session_date.isoformat(),),
            ).fetchall()
        return tuple(
            PersistedTradeRecord(
                intent_id=str(r["intent_id"]),
                session_date=date.fromisoformat(str(r["session_date"])),
                symbol=str(r["symbol"]),
                shadow_only=bool(r["shadow_only"]),
                entry_timestamp_utc=datetime.fromisoformat(
                    str(r["entry_timestamp_utc"])
                ),
                entry_price=Decimal(str(r["entry_price"])),
                quantity=Decimal(str(r["quantity"])),
                entry_broker_order_id=(
                    str(r["entry_broker_order_id"])
                    if r["entry_broker_order_id"] is not None
                    else None
                ),
                exit_timestamp_utc=(
                    datetime.fromisoformat(str(r["exit_timestamp_utc"]))
                    if r["exit_timestamp_utc"] is not None
                    else None
                ),
                exit_price=(
                    Decimal(str(r["exit_price"]))
                    if r["exit_price"] is not None
                    else None
                ),
                exit_trigger=(
                    str(r["exit_trigger"]) if r["exit_trigger"] is not None else None
                ),
                exit_broker_order_id=(
                    str(r["exit_broker_order_id"])
                    if r["exit_broker_order_id"] is not None
                    else None
                ),
                realized_pnl_usd=(
                    Decimal(str(r["realized_pnl_usd"]))
                    if r["realized_pnl_usd"] is not None
                    else None
                ),
                status=str(r["status"]),
            )
            for r in rows
        )

    def count_signal_audits(self, *, session_date: date | None = None) -> int:
        if session_date is None:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM bot2_signal_audits"
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM bot2_signal_audits WHERE session_date = ?",
                (session_date.isoformat(),),
            ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    def evaluate_shadow_burnin(
        self,
        policy: ShadowBurnInPolicy | None = None,
    ) -> ShadowBurnInVerdict:
        """Evaluate whether consecutive completed shadow sessions pass burn-in."""
        pol = policy or ShadowBurnInPolicy()
        sessions = [
            s
            for s in self.list_session_summaries(limit=500)
            if s.execution_mode is ExecutionMode.READ_ONLY_SHADOW
            and s.closed_at_utc is not None
        ]
        consecutive = 0
        failing_dates: list[date] = []
        reasons: list[str] = []

        for s in sessions:
            s_reasons: list[str] = []
            if pol.require_eod_flat and not s.eod_flat_verified:
                s_reasons.append(f"{s.session_date.isoformat()}:EOD_NOT_FLAT")
            if pol.require_zero_unhealed_gaps and s.unhealed_gap_minutes > 0:
                s_reasons.append(f"{s.session_date.isoformat()}:UNHEALED_GAPS")
            if s.kill_switch_triggered:
                s_reasons.append(f"{s.session_date.isoformat()}:KILL_SWITCH_TRIGGERED")
            if (
                s.parity_drift_bps is not None
                and s.parity_drift_bps > pol.max_parity_drift_bps
            ):
                s_reasons.append(f"{s.session_date.isoformat()}:PARITY_DRIFT_EXCEEDED")
            if not s.clean_session:
                s_reasons.append(f"{s.session_date.isoformat()}:MARKED_NOT_CLEAN")

            if s_reasons:
                consecutive = 0
                failing_dates.append(s.session_date)
                reasons.extend(s_reasons)
            else:
                consecutive += 1

        passed = consecutive >= pol.min_consecutive_clean_sessions
        if not passed:
            reasons.append(
                f"INSUFFICIENT_CONSECUTIVE_CLEAN_SESSIONS:"
                f"{consecutive}/{pol.min_consecutive_clean_sessions}"
            )
        return ShadowBurnInVerdict(
            passed=passed,
            consecutive_clean_sessions=consecutive,
            required_sessions=pol.min_consecutive_clean_sessions,
            total_completed_shadow_sessions=len(sessions),
            failing_session_dates=tuple(failing_dates),
            reasons=tuple(reasons),
        )

    # ------------------------------------------------------------------
    # Path A multi-day isolated lot ledger & daily idempotency
    # ------------------------------------------------------------------

    def open_path_a_position(self, position: PathAOpenPosition) -> None:
        """Persist a newly opened Bot 2 Path A lot (isolated from Bot 1 PM)."""
        with self._write_tx() as cur:
            existing = cur.execute(
                "SELECT position_id FROM path_a_positions "
                "WHERE symbol = ? AND status = 'OPEN' AND shadow_only = ?",
                (position.symbol, 1 if position.shadow_only else 0),
            ).fetchone()
            if existing is not None:
                raise IntradayStateStoreError(
                    f"PATH_A_OPEN_POSITION_ALREADY_EXISTS:{position.symbol}"
                )
            cur.execute(
                """
                INSERT INTO path_a_positions (
                    position_id, symbol, shares, entry_session_date,
                    entry_price, entry_broker_order_id, trading_days_held,
                    last_counted_session_date, shadow_only, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN')
                """,
                (
                    position.position_id,
                    position.symbol,
                    format(position.shares, "f"),
                    position.entry_session_date.isoformat(),
                    str(position.entry_price),
                    position.entry_broker_order_id,
                    position.trading_days_held,
                    position.entry_session_date.isoformat(),
                    1 if position.shadow_only else 0,
                ),
            )

    def close_path_a_position(
        self,
        *,
        position_id: str,
        exit_session_date: date,
        exit_price: Decimal,
        exit_reason: str,
        exit_broker_order_id: str | None,
        realized_pnl_usd: Decimal,
    ) -> None:
        """Mark a persisted Bot 2 Path A lot CLOSED with realized PnL."""
        with self._write_tx() as cur:
            updated = cur.execute(
                """
                UPDATE path_a_positions
                SET status = 'CLOSED',
                    exit_session_date = ?,
                    exit_price = ?,
                    exit_reason = ?,
                    exit_broker_order_id = ?,
                    realized_pnl_usd = ?
                WHERE position_id = ? AND status = 'OPEN'
                """,
                (
                    exit_session_date.isoformat(),
                    str(exit_price),
                    exit_reason,
                    exit_broker_order_id,
                    str(realized_pnl_usd),
                    position_id,
                ),
            ).rowcount
            if updated != 1:
                raise IntradayStateStoreError(
                    f"PATH_A_OPEN_POSITION_NOT_FOUND:{position_id}"
                )

    def list_open_path_a_positions(
        self,
        *,
        shadow_only: bool | None = None,
    ) -> tuple[PathAOpenPosition, ...]:
        """Return currently OPEN Bot 2 Path A lots in deterministic symbol order."""
        if shadow_only is None:
            rows = self._conn.execute(
                "SELECT * FROM path_a_positions "
                "WHERE status = 'OPEN' ORDER BY symbol ASC"
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM path_a_positions "
                "WHERE status = 'OPEN' AND shadow_only = ? ORDER BY symbol ASC",
                (1 if shadow_only else 0,),
            ).fetchall()
        return tuple(
            PathAOpenPosition(
                position_id=str(row["position_id"]),
                symbol=str(row["symbol"]),
                shares=Decimal(str(row["shares"])),
                entry_session_date=date.fromisoformat(str(row["entry_session_date"])),
                entry_price=Decimal(str(row["entry_price"])),
                entry_broker_order_id=(
                    str(row["entry_broker_order_id"])
                    if row["entry_broker_order_id"] is not None
                    else None
                ),
                trading_days_held=int(row["trading_days_held"]),
                shadow_only=bool(row["shadow_only"]),
            )
            for row in rows
        )

    def advance_path_a_trading_day(
        self,
        session_date: date,
        *,
        shadow_only: bool | None = None,
    ) -> int:
        """Idempotently increment trading_days_held for lots entered prior to today."""
        iso = session_date.isoformat()
        with self._write_tx() as cur:
            if shadow_only is None:
                res = cur.execute(
                    """
                    UPDATE path_a_positions
                    SET trading_days_held = trading_days_held + 1,
                        last_counted_session_date = ?
                    WHERE status = 'OPEN' AND last_counted_session_date < ?
                    """,
                    (iso, iso),
                )
            else:
                res = cur.execute(
                    """
                    UPDATE path_a_positions
                    SET trading_days_held = trading_days_held + 1,
                        last_counted_session_date = ?
                    WHERE status = 'OPEN'
                      AND shadow_only = ?
                      AND last_counted_session_date < ?
                    """,
                    (iso, 1 if shadow_only else 0, iso),
                )
            return int(res.rowcount)

    def has_completed_path_a_run(
        self,
        session_date: date,
        *,
        execution_mode: ExecutionMode | None = None,
    ) -> bool:
        """Return True if the daily Path A cycle completed for session_date."""
        if execution_mode is None:
            row = self._conn.execute(
                "SELECT 1 FROM path_a_daily_runs WHERE session_date = ?",
                (session_date.isoformat(),),
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT 1 FROM path_a_daily_runs "
                "WHERE session_date = ? AND execution_mode = ?",
                (session_date.isoformat(), execution_mode.value),
            ).fetchone()
        return row is not None

    def record_path_a_daily_run(
        self,
        *,
        session_date: date,
        plan_id: str,
        execution_mode: ExecutionMode,
        executed_at_utc: datetime,
        exits_executed: int,
        entries_executed: int,
        realized_pnl_usd: Decimal,
        notes: str = "",
    ) -> None:
        """Persist completion of one daily Path A decision cycle (idempotency guard)."""
        exec_utc = normalize_utc(executed_at_utc, "executed_at_utc")
        with self._write_tx() as cur:
            cur.execute(
                """
                INSERT INTO path_a_daily_runs (
                    session_date, plan_id, execution_mode, executed_at_utc,
                    exits_executed, entries_executed, realized_pnl_usd, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_date.isoformat(),
                    plan_id,
                    execution_mode.value,
                    exec_utc.isoformat(),
                    exits_executed,
                    entries_executed,
                    str(realized_pnl_usd),
                    notes,
                ),
            )

    def get_cumulative_realized_pnl_usd(
        self,
        *,
        shadow_only: bool | None = None,
    ) -> Decimal:
        """Return sum of realized PnL across all closed Bot 2 Path A lots."""
        if shadow_only is None:
            rows = self._conn.execute(
                "SELECT realized_pnl_usd FROM path_a_positions "
                "WHERE status = 'CLOSED' AND realized_pnl_usd IS NOT NULL"
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT realized_pnl_usd FROM path_a_positions "
                "WHERE status = 'CLOSED' AND shadow_only = ? "
                "AND realized_pnl_usd IS NOT NULL",
                (1 if shadow_only else 0,),
            ).fetchall()
        total = _ZERO
        for row in rows:
            total += Decimal(str(row["realized_pnl_usd"]))
        return total

    def record_path_a_equity_point(
        self,
        *,
        session_date: date,
        execution_mode: ExecutionMode,
        recorded_at_utc: datetime,
        bot2_equity_usd: Decimal,
        spy_price: Decimal | None,
        open_positions_count: int,
        cumulative_realized_pnl_usd: Decimal,
    ) -> None:
        """Idempotently persist one daily Bot 2 equity + SPY benchmark point."""
        rec_utc = normalize_utc(recorded_at_utc, "recorded_at_utc")
        with self._write_tx() as cur:
            cur.execute(
                """
                INSERT INTO path_a_equity_curve (
                    session_date, execution_mode, recorded_at_utc,
                    bot2_equity_usd, spy_price, open_positions_count,
                    cumulative_realized_pnl_usd
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_date, execution_mode) DO UPDATE SET
                    recorded_at_utc = excluded.recorded_at_utc,
                    bot2_equity_usd = excluded.bot2_equity_usd,
                    spy_price = excluded.spy_price,
                    open_positions_count = excluded.open_positions_count,
                    cumulative_realized_pnl_usd = excluded.cumulative_realized_pnl_usd
                """,
                (
                    session_date.isoformat(),
                    execution_mode.value,
                    rec_utc.isoformat(),
                    str(bot2_equity_usd),
                    str(spy_price) if spy_price is not None else None,
                    open_positions_count,
                    str(cumulative_realized_pnl_usd),
                ),
            )

    def list_path_a_equity_curve(
        self,
        *,
        execution_mode: ExecutionMode | None = None,
    ) -> tuple[PathAEquityPoint, ...]:
        """Return persisted Bot 2 equity & SPY benchmark points chronologically."""
        if execution_mode is None:
            rows = self._conn.execute(
                "SELECT * FROM path_a_equity_curve ORDER BY session_date ASC"
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM path_a_equity_curve "
                "WHERE execution_mode = ? ORDER BY session_date ASC",
                (execution_mode.value,),
            ).fetchall()
        return tuple(
            PathAEquityPoint(
                session_date=date.fromisoformat(str(row["session_date"])),
                execution_mode=ExecutionMode(str(row["execution_mode"])),
                recorded_at_utc=datetime.fromisoformat(str(row["recorded_at_utc"])),
                bot2_equity_usd=Decimal(str(row["bot2_equity_usd"])),
                spy_price=(
                    Decimal(str(row["spy_price"]))
                    if row["spy_price"] is not None
                    else None
                ),
                open_positions_count=int(row["open_positions_count"]),
                cumulative_realized_pnl_usd=Decimal(
                    str(row["cumulative_realized_pnl_usd"])
                ),
            )
            for row in rows
        )

    def list_closed_path_a_positions(
        self,
        *,
        shadow_only: bool | None = None,
        limit: int = 200,
    ) -> tuple[PathAClosedPosition, ...]:
        """Return completed Bot 2 Path A lots ordered newest exit first."""
        if shadow_only is None:
            rows = self._conn.execute(
                "SELECT * FROM path_a_positions WHERE status = 'CLOSED' "
                "ORDER BY exit_session_date DESC, symbol ASC LIMIT ?",
                (limit,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM path_a_positions "
                "WHERE status = 'CLOSED' AND shadow_only = ? "
                "ORDER BY exit_session_date DESC, symbol ASC LIMIT ?",
                (1 if shadow_only else 0, limit),
            ).fetchall()
        return tuple(
            PathAClosedPosition(
                position_id=str(row["position_id"]),
                symbol=str(row["symbol"]),
                shares=Decimal(str(row["shares"])),
                entry_session_date=date.fromisoformat(str(row["entry_session_date"])),
                entry_price=Decimal(str(row["entry_price"])),
                exit_session_date=date.fromisoformat(str(row["exit_session_date"])),
                exit_price=Decimal(str(row["exit_price"])),
                trading_days_held=int(row["trading_days_held"]),
                exit_reason=str(row["exit_reason"] or ""),
                realized_pnl_usd=Decimal(str(row["realized_pnl_usd"] or "0")),
                shadow_only=bool(row["shadow_only"]),
            )
            for row in rows
        )

    def list_path_a_daily_runs(
        self,
        *,
        execution_mode: ExecutionMode | None = None,
        limit: int = 200,
    ) -> tuple[PathADailyRunRecord, ...]:
        """Return completed daily Path A cycle logs ordered newest first."""
        if execution_mode is None:
            rows = self._conn.execute(
                "SELECT * FROM path_a_daily_runs ORDER BY session_date DESC LIMIT ?",
                (limit,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM path_a_daily_runs "
                "WHERE execution_mode = ? ORDER BY session_date DESC LIMIT ?",
                (execution_mode.value, limit),
            ).fetchall()
        return tuple(
            PathADailyRunRecord(
                session_date=date.fromisoformat(str(row["session_date"])),
                plan_id=str(row["plan_id"]),
                execution_mode=ExecutionMode(str(row["execution_mode"])),
                executed_at_utc=datetime.fromisoformat(str(row["executed_at_utc"])),
                exits_executed=int(row["exits_executed"]),
                entries_executed=int(row["entries_executed"]),
                realized_pnl_usd=Decimal(str(row["realized_pnl_usd"])),
                notes=str(row["notes"] or ""),
            )
            for row in rows
        )

    def record_path_a_lifecycle_event(
        self,
        *,
        event_type: str,
        execution_mode: ExecutionMode,
        summary: str,
        recorded_at_utc: datetime,
    ) -> None:
        """Persist a durable audit event (arm/disarm/unclean-shutdown/kill)."""
        rec_utc = normalize_utc(recorded_at_utc, "recorded_at_utc")
        with self._write_tx() as cur:
            cur.execute(
                """
                INSERT INTO path_a_lifecycle_events (
                    recorded_at_utc, event_type, execution_mode, summary
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    rec_utc.isoformat(),
                    event_type.strip(),
                    execution_mode.value,
                    summary.strip(),
                ),
            )

    def list_path_a_lifecycle_events(
        self, *, limit: int = 200
    ) -> tuple[PathALifecycleEvent, ...]:
        """Return durable lifecycle audit events ordered newest first."""
        rows = self._conn.execute(
            "SELECT * FROM path_a_lifecycle_events ORDER BY event_id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return tuple(
            PathALifecycleEvent(
                event_id=int(row["event_id"]),
                recorded_at_utc=datetime.fromisoformat(str(row["recorded_at_utc"])),
                event_type=str(row["event_type"]),
                execution_mode=ExecutionMode(str(row["execution_mode"])),
                summary=str(row["summary"]),
            )
            for row in rows
        )

    def record_path_a_execution_fill(
        self,
        *,
        recorded_at_utc: datetime,
        session_date: date,
        execution_mode: ExecutionMode,
        symbol: str,
        side: str,
        shares: Decimal,
        reference_price: Decimal,
        fill_price: Decimal,
        slippage_bps: Decimal,
        slippage_usd: Decimal,
        broker_order_id: str | None = None,
    ) -> None:
        """Persist a single BUY/SELL fill with realized bps and USD slippage."""
        rec_utc = normalize_utc(recorded_at_utc, "recorded_at_utc")
        with self._write_tx() as cur:
            cur.execute(
                """
                INSERT INTO path_a_execution_fills (
                    recorded_at_utc, session_date, execution_mode, symbol, side,
                    shares, reference_price, fill_price,
                    slippage_bps, slippage_usd, broker_order_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec_utc.isoformat(),
                    session_date.isoformat(),
                    execution_mode.value,
                    symbol.strip().upper(),
                    side.strip().upper(),
                    format(shares, "f"),
                    format(reference_price, "f"),
                    format(fill_price, "f"),
                    format(slippage_bps, "f"),
                    format(slippage_usd, "f"),
                    broker_order_id,
                ),
            )

    def list_path_a_execution_fills(
        self,
        *,
        execution_mode: ExecutionMode,
        limit: int = 200,
    ) -> tuple[PathAExecutionFill, ...]:
        """Return recorded Path A fills for ``execution_mode`` newest first."""
        rows = self._conn.execute(
            "SELECT * FROM path_a_execution_fills "
            "WHERE execution_mode = ? ORDER BY fill_id DESC LIMIT ?",
            (execution_mode.value, limit),
        ).fetchall()
        return tuple(
            PathAExecutionFill(
                fill_id=int(row["fill_id"]),
                recorded_at_utc=datetime.fromisoformat(str(row["recorded_at_utc"])),
                session_date=date.fromisoformat(str(row["session_date"])),
                execution_mode=ExecutionMode(str(row["execution_mode"])),
                symbol=str(row["symbol"]),
                side=str(row["side"]),
                shares=Decimal(str(row["shares"])),
                reference_price=Decimal(str(row["reference_price"])),
                fill_price=Decimal(str(row["fill_price"])),
                slippage_bps=Decimal(str(row["slippage_bps"])),
                slippage_usd=Decimal(str(row["slippage_usd"])),
                broker_order_id=row["broker_order_id"],
            )
            for row in rows
        )

    def get_path_a_slippage_summary(
        self,
        *,
        execution_mode: ExecutionMode,
    ) -> PathASlippageSummary:
        """Compute aggregate mean/median bps and total USD slippage for mode."""
        rows = self._conn.execute(
            "SELECT slippage_bps, slippage_usd FROM path_a_execution_fills "
            "WHERE execution_mode = ?",
            (execution_mode.value,),
        ).fetchall()
        if not rows:
            return PathASlippageSummary(
                fill_count=0,
                avg_slippage_bps=None,
                median_slippage_bps=None,
                total_slippage_usd=_ZERO,
            )
        bps_vals = sorted(Decimal(str(r["slippage_bps"])) for r in rows)
        usd_vals = [Decimal(str(r["slippage_usd"])) for r in rows]
        n = len(bps_vals)
        avg_bps = sum(bps_vals, _ZERO) / Decimal(n)
        mid = n // 2
        if n % 2 == 1:
            med_bps = bps_vals[mid]
        else:
            med_bps = (bps_vals[mid - 1] + bps_vals[mid]) / Decimal("2")
        return PathASlippageSummary(
            fill_count=n,
            avg_slippage_bps=avg_bps,
            median_slippage_bps=med_bps,
            total_slippage_usd=sum(usd_vals, _ZERO),
        )
