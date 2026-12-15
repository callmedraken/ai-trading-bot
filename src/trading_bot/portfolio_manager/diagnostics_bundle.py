"""Redacted diagnostic bundle export & read-only backup restore check (PM-UNATTENDED-4).

Provides:
- ``redact_diagnostic_text()`` to scrub Discord webhook URLs, OAuth/Bearer
  tokens, API keys/secrets, raw account numbers, and email addresses while
  preserving non-secret 64-hex account fingerprints.
- ``verify_latest_backup_restore()`` to copy the latest timestamped snapshot
  from ``<data_root>/backups/`` into an isolated temporary directory, run
  read-only ``PRAGMA integrity_check`` on every ``.sqlite3`` database, verify
  expected PM schema tables, and compute SHA-256 digests — without touching
  live ``state/`` or ``backups/``.
- ``export_redacted_diagnostic_bundle()`` to create a secret-scrubbed ``.zip``
  bundle under ``<data_root>/logs/`` containing summary metadata, backup
  verification results, redacted preferences/logs, and SQLite table row-count
  summaries (never raw credential blobs or unredacted dumps).
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio_manager.discord_alerts import redact_discord_webhook_url
from trading_bot.portfolio_manager.gui_preferences import resolve_data_dirs

DIAGNOSTIC_BUNDLE_SCHEMA: Final[str] = "pm-redacted-diagnostic-bundle/v1"
MAX_LOG_FILE_BYTES: Final[int] = 256 * 1024
MAX_LOG_FILES: Final[int] = 20

_EXPECTED_DB_TABLES: Final[dict[str, frozenset[str]]] = {
    "supervised-execution.sqlite3": frozenset(
        {"broker_execution_intents", "kill_switch_state"}
    ),
    "equity-curve.sqlite3": frozenset({"equity_curve_points"}),
    "continuous-live-sessions.sqlite3": frozenset({"completed_live_sessions"}),
}

_BEARER_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"
)
_SECRET_KV_RE: Final[re.Pattern[str]] = re.compile(
    r'(?i)("?(?:access_token|refresh_token|id_token|client_secret|api_key|'
    r"api_secret|apca-api-secret-key|apca-api-key-id|password|authorization|"
    r'webhook_url)"?\s*[:=]\s*"?)([^"\s,;}{]{4,})("?)'
)
_ACCOUNT_NUM_RE: Final[re.Pattern[str]] = re.compile(
    r'(?i)("?(?:account_number|accountNumber)"?\s*[:=]\s*"?)([A-Za-z0-9_-]{6,20})("?)'
)
_EMAIL_RE: Final[re.Pattern[str]] = re.compile(
    r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
)


class DiagnosticBundleError(RuntimeError):
    """Fail-closed error during diagnostic export or backup verification."""


@dataclass(frozen=True, slots=True)
class BackupFileVerification:
    """Integrity and schema verification result for one backed-up SQLite file."""

    filename: str
    integrity_ok: bool
    tables: tuple[str, ...]
    missing_expected_tables: tuple[str, ...]
    size_bytes: int
    sha256: str


@dataclass(frozen=True, slots=True)
class BackupRestoreCheckResult:
    """Outcome of a read-only restore & integrity check on the latest backup."""

    ok: bool
    backup_dir_name: str | None
    files_verified: tuple[BackupFileVerification, ...]
    message: str
    error: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "backup_dir_name": self.backup_dir_name,
            "file_count": len(self.files_verified),
            "files": [
                {
                    "filename": item.filename,
                    "integrity_ok": item.integrity_ok,
                    "tables": list(item.tables),
                    "missing_expected_tables": list(item.missing_expected_tables),
                    "size_bytes": item.size_bytes,
                    "sha256": item.sha256,
                }
                for item in self.files_verified
            ],
            "message": self.message,
            "error": self.error,
        }


@dataclass(frozen=True, slots=True)
class DiagnosticBundleResult:
    """Outcome of exporting a redacted diagnostic ZIP bundle."""

    bundle_path: Path
    created_at_utc: datetime
    included_entries: tuple[str, ...]
    backup_check: BackupRestoreCheckResult
    size_bytes: int
    sha256: str


def redact_diagnostic_text(text: str) -> str:
    """Scrub secret patterns from text before including in a diagnostic bundle."""
    cleaned = redact_discord_webhook_url(str(text))
    cleaned = _BEARER_RE.sub(r"\1<redacted>", cleaned)
    cleaned = _SECRET_KV_RE.sub(r"\1<redacted>\3", cleaned)
    cleaned = _ACCOUNT_NUM_RE.sub(r"\1<redacted>\3", cleaned)
    cleaned = _EMAIL_RE.sub("<redacted-email>", cleaned)
    return cleaned


def _list_backup_directories(backups_dir: Path) -> list[Path]:
    if not backups_dir.exists() or not backups_dir.is_dir():
        return []
    candidates = [
        entry
        for entry in backups_dir.iterdir()
        if entry.is_dir() and not entry.is_symlink()
    ]
    return sorted(candidates, key=lambda p: p.name, reverse=True)


def verify_latest_backup_restore(
    data_root: str | Path,
) -> BackupRestoreCheckResult:
    """Copy the latest backup snapshot to a temp dir and verify SQLite integrity."""
    dirs = resolve_data_dirs(data_root)
    backup_dirs = _list_backup_directories(dirs.backups_dir)
    if not backup_dirs:
        return BackupRestoreCheckResult(
            ok=False,
            backup_dir_name=None,
            files_verified=(),
            message="No backup snapshots found under backups/.",
            error="NO_BACKUPS_FOUND",
        )

    latest = backup_dirs[0]
    sqlite_files = sorted(
        (
            entry
            for entry in latest.iterdir()
            if entry.is_file() and not entry.is_symlink() and entry.suffix == ".sqlite3"
        ),
        key=lambda p: p.name,
    )
    if not sqlite_files:
        return BackupRestoreCheckResult(
            ok=False,
            backup_dir_name=latest.name,
            files_verified=(),
            message=f"Latest backup '{latest.name}' contains no .sqlite3 files.",
            error="BACKUP_EMPTY",
        )

    verified: list[BackupFileVerification] = []
    all_ok = True
    errors: list[str] = []

    with tempfile.TemporaryDirectory(prefix="pm-backup-verify-") as tmp_dir_str:
        tmp_root = Path(tmp_dir_str)
        for src in sqlite_files:
            restored = tmp_root / src.name
            shutil.copy2(src, restored)
            raw_bytes = restored.read_bytes()
            digest = hashlib.sha256(raw_bytes).hexdigest()
            conn: sqlite3.Connection | None = None
            try:
                uri = f"{restored.resolve().as_uri()}?mode=ro"
                conn = sqlite3.connect(uri, uri=True, timeout=2.0)
                integrity_rows = conn.execute("PRAGMA integrity_check").fetchall()
                integrity_ok = integrity_rows == [("ok",)]
                table_rows = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
                ).fetchall()
                tables = tuple(str(row[0]) for row in table_rows)
            except sqlite3.Error as exc:
                integrity_ok = False
                tables = ()
                errors.append(f"{src.name}: {exc}")
            finally:
                if conn is not None:
                    conn.close()

            expected = _EXPECTED_DB_TABLES.get(src.name, frozenset())
            missing = tuple(sorted(expected - set(tables)))
            if not integrity_ok:
                all_ok = False
                errors.append(f"{src.name}: integrity_check failed")
            if missing:
                all_ok = False
                errors.append(f"{src.name}: missing tables {', '.join(missing)}")

            verified.append(
                BackupFileVerification(
                    filename=src.name,
                    integrity_ok=integrity_ok,
                    tables=tables,
                    missing_expected_tables=missing,
                    size_bytes=len(raw_bytes),
                    sha256=digest,
                )
            )

    if all_ok:
        return BackupRestoreCheckResult(
            ok=True,
            backup_dir_name=latest.name,
            files_verified=tuple(verified),
            message=(
                f"Backup '{latest.name}' passed restore verification "
                f"({len(verified)} SQLite DB(s) intact)."
            ),
        )
    return BackupRestoreCheckResult(
        ok=False,
        backup_dir_name=latest.name,
        files_verified=tuple(verified),
        message=f"Backup '{latest.name}' failed restore verification.",
        error="; ".join(errors) or "BACKUP_VERIFICATION_FAILED",
    )


def _summarize_state_databases(state_dir: Path) -> list[dict[str, object]]:
    """Collect non-secret table names and row counts for SQLite DBs under state/."""
    if not state_dir.exists() or not state_dir.is_dir():
        return []
    summaries: list[dict[str, object]] = []
    for db_path in sorted(state_dir.rglob("*.sqlite3")):
        if not db_path.is_file() or db_path.is_symlink():
            continue
        rel = db_path.relative_to(state_dir).as_posix()
        conn: sqlite3.Connection | None = None
        table_counts: dict[str, int] = {}
        integrity_ok = False
        try:
            uri = f"{db_path.resolve().as_uri()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=2.0)
            integrity_ok = conn.execute("PRAGMA integrity_check").fetchall() == [
                ("ok",)
            ]
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            ).fetchall()
            for (table_name,) in rows:
                name_str = str(table_name)
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name_str):
                    continue
                count_row = conn.execute(
                    f'SELECT COUNT(*) FROM "{name_str}"'  # noqa: S608
                ).fetchone()
                table_counts[name_str] = int(count_row[0]) if count_row else 0
        except sqlite3.Error:
            integrity_ok = False
        finally:
            if conn is not None:
                conn.close()
        summaries.append(
            {
                "relative_path": rel,
                "size_bytes": db_path.stat().st_size,
                "integrity_ok": integrity_ok,
                "table_row_counts": table_counts,
            }
        )
    return summaries


def export_redacted_diagnostic_bundle(
    data_root: str | Path,
    *,
    output_path: str | Path | None = None,
    now_utc: datetime | None = None,
) -> DiagnosticBundleResult:
    """Export a secret-scrubbed ZIP diagnostic bundle from ``data_root``."""
    dirs = resolve_data_dirs(data_root)
    dirs.ensure_exists()
    ts = (
        datetime.now(UTC)
        if now_utc is None
        else normalize_utc(now_utc, field_name="now_utc")
    )
    stamp = ts.strftime("%Y%m%dT%H%M%SZ")
    target = (
        dirs.logs_dir / f"diagnostic-bundle-{stamp}.zip"
        if output_path is None
        else Path(output_path)
    )
    target.parent.mkdir(parents=True, exist_ok=True)

    backup_check = verify_latest_backup_restore(dirs.root)
    state_dbs = _summarize_state_databases(dirs.state_dir)
    run_dir_count = (
        sum(1 for p in dirs.runs_dir.iterdir() if p.is_dir() and not p.is_symlink())
        if dirs.runs_dir.exists()
        else 0
    )
    backup_dir_count = len(_list_backup_directories(dirs.backups_dir))

    summary_payload = {
        "schema": DIAGNOSTIC_BUNDLE_SCHEMA,
        "created_at_utc": ts.isoformat(),
        "backup_dir_count": backup_dir_count,
        "run_dir_count": run_dir_count,
        "latest_backup_check": backup_check.to_dict(),
        "state_databases": state_dbs,
    }

    included: list[str] = []
    with zipfile.ZipFile(target, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        summary_text = redact_diagnostic_text(
            json.dumps(summary_payload, indent=2, sort_keys=True) + "\n"
        )
        zf.writestr("bundle_summary.json", summary_text)
        included.append("bundle_summary.json")

        if dirs.preferences_file.exists() and dirs.preferences_file.is_file():
            pref_text = redact_diagnostic_text(
                dirs.preferences_file.read_text(encoding="utf-8", errors="replace")
            )
            zf.writestr("config/user_preferences.json", pref_text)
            included.append("config/user_preferences.json")

        marker_file = dirs.state_dir / "continuous-live-armed-marker.json"
        if marker_file.exists() and marker_file.is_file():
            marker_text = redact_diagnostic_text(
                marker_file.read_text(encoding="utf-8", errors="replace")
            )
            zf.writestr("state/continuous-live-armed-marker.json", marker_text)
            included.append("state/continuous-live-armed-marker.json")

        if dirs.logs_dir.exists() and dirs.logs_dir.is_dir():
            log_files = sorted(
                (
                    p
                    for p in dirs.logs_dir.iterdir()
                    if p.is_file()
                    and not p.is_symlink()
                    and p.suffix.lower() in {".log", ".txt", ".json"}
                    and p.resolve() != target.resolve()
                ),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )[:MAX_LOG_FILES]
            for log_path in log_files:
                raw_bytes = log_path.read_bytes()
                if len(raw_bytes) > MAX_LOG_FILE_BYTES:
                    raw_bytes = raw_bytes[-MAX_LOG_FILE_BYTES:]
                redacted = redact_diagnostic_text(
                    raw_bytes.decode("utf-8", errors="replace")
                )
                entry_name = f"logs/{log_path.name}"
                zf.writestr(entry_name, redacted)
                included.append(entry_name)

    zip_bytes = target.read_bytes()
    return DiagnosticBundleResult(
        bundle_path=target,
        created_at_utc=ts,
        included_entries=tuple(included),
        backup_check=backup_check,
        size_bytes=len(zip_bytes),
        sha256=hashlib.sha256(zip_bytes).hexdigest(),
    )


__all__ = [
    "BackupFileVerification",
    "BackupRestoreCheckResult",
    "DIAGNOSTIC_BUNDLE_SCHEMA",
    "DiagnosticBundleError",
    "DiagnosticBundleResult",
    "MAX_LOG_FILES",
    "MAX_LOG_FILE_BYTES",
    "export_redacted_diagnostic_bundle",
    "redact_diagnostic_text",
    "verify_latest_backup_restore",
]
