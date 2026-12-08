"""Stopped-state backup and restore for synthetic PM history stores."""

from __future__ import annotations

import argparse
import os
import sqlite3
import stat
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from uuid import uuid4

_SOURCE_ROOT = Path(__file__).resolve().parents[2]
if str(_SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SOURCE_ROOT))

from trading_bot.portfolio_manager import store as _store_schema  # noqa: E402
from trading_bot.portfolio_manager.store import (  # noqa: E402
    PortfolioManagerStore,
)
from trading_bot.portfolio_manager.synthetic_demo import (  # noqa: E402
    synthetic_account_binding,
)

PM1_STATE_ROOT = Path(r"F:\AI\portfolio-manager-state\pm1")
SIMULATION_STATE_ROOT = Path(r"F:\AI\portfolio-manager-state\synthetic-simulation")
OPERATIONAL_SIMULATION_STATE_ROOT = Path(
    r"F:\AI\portfolio-manager-state\operational-simulation"
)
OPERATIONAL_RESEARCH_STATE_ROOT = Path(
    r"F:\AI\portfolio-manager-state\operational-research"
)
OPERATIONAL_SHADOW_STATE_ROOT = Path(
    r"F:\AI\portfolio-manager-state\operational-shadow"
)
SUPERVISED_EXECUTION_STATE_ROOT = Path(
    r"F:\AI\portfolio-manager-state\supervised-execution"
)
PM1_BACKUP_ROOT = Path(r"F:\AI\portfolio-manager-backups\pm1")
SIMULATION_BACKUP_ROOT = Path(r"F:\AI\portfolio-manager-backups\synthetic-simulation")
OPERATIONAL_SIMULATION_BACKUP_ROOT = Path(
    r"F:\AI\portfolio-manager-backups\operational-simulation"
)
OPERATIONAL_RESEARCH_BACKUP_ROOT = Path(
    r"F:\AI\portfolio-manager-backups\operational-research"
)

_PROFILES: dict[str, tuple[Path, Path]] = {
    "pm1": (PM1_STATE_ROOT, PM1_BACKUP_ROOT),
    "simulation": (SIMULATION_STATE_ROOT, SIMULATION_BACKUP_ROOT),
    "operational-simulation": (
        OPERATIONAL_SIMULATION_STATE_ROOT,
        OPERATIONAL_SIMULATION_BACKUP_ROOT,
    ),
    "operational-research": (
        OPERATIONAL_RESEARCH_STATE_ROOT,
        OPERATIONAL_RESEARCH_BACKUP_ROOT,
    ),
}
_SCHEMA_TABLES = {
    _store_schema._SCHEMA: _store_schema._V1_TABLES,
    _store_schema._SCHEMA_V2: _store_schema._V2_TABLES,
    _store_schema._SCHEMA_V3: _store_schema._V3_TABLES,
    _store_schema._SCHEMA_V4: _store_schema._V4_TABLES,
}
_METADATA_COLUMNS = {"name", "value"}
_OUTCOME_COLUMNS = {
    "sequence",
    "intent_key",
    "snapshot_id",
    "semantic_digest",
    "recorded_at",
    "payload_json",
}
_RECONCILIATION_COLUMNS = {"sequence", "event_digest", "payload_json"}
_SIMULATION_COLUMNS = {
    "sequence",
    "intent_id",
    "leg_id",
    "account_fingerprint",
    "request_digest",
    "request_json",
    "side",
    "plan_id",
    "observation_snapshot_id",
    "observation_observed_at",
    "status",
    "reserved_at",
    "response_digest",
    "response_json",
    "response_at",
    "recovery_required",
    "account_changed",
}
_SCHEMA_COLUMNS = {
    _store_schema._SCHEMA: {
        "store_metadata": _METADATA_COLUMNS,
        "outcomes": _OUTCOME_COLUMNS,
    },
    _store_schema._SCHEMA_V2: {
        "store_metadata": _METADATA_COLUMNS,
        "outcomes": _OUTCOME_COLUMNS,
        "reconciliation_events": _RECONCILIATION_COLUMNS,
    },
    _store_schema._SCHEMA_V3: {
        "store_metadata": _METADATA_COLUMNS,
        "outcomes": _OUTCOME_COLUMNS,
        "reconciliation_events": _RECONCILIATION_COLUMNS,
        "simulation_intents": _SIMULATION_COLUMNS,
    },
    _store_schema._SCHEMA_V4: {
        "store_metadata": _METADATA_COLUMNS,
        "outcomes": _OUTCOME_COLUMNS,
        "reconciliation_events": _RECONCILIATION_COLUMNS,
        "simulation_intents": _SIMULATION_COLUMNS,
        "simulation_recovery_events": _RECONCILIATION_COLUMNS,
    },
}
_LOCK_REGISTRY_LOCK = Lock()
_LOCK_REGISTRY: set[str] = set()


class StateMaintenanceError(RuntimeError):
    """A stopped-state backup or restore could not be proven safe."""


class StateMaintenanceBusy(StateMaintenanceError):
    """The desktop or another maintenance command owns this state path."""


@dataclass(frozen=True, slots=True)
class MaintenanceResult:
    operation: str
    database_path: Path
    backup_path: Path
    pre_restore_backup_path: Path | None = None


class PortfolioManagerStateLock:
    """OS-backed lifetime lock keyed to one canonical PM database path."""

    def __init__(self, database_path: str | Path) -> None:
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ValueError("database_path must be a nonblank path")
        raw_path = Path(database_path).expanduser()
        if not raw_path.is_absolute():
            raise ValueError("database_path must be absolute")
        self.database_path = raw_path.resolve(strict=False)
        self.lock_path = self.database_path.with_name(self.database_path.name + ".lock")
        self._stream = None
        self._identity: tuple[int, int] | None = None
        self._registry_key = str(self.lock_path)
        if os.name == "nt":
            self._registry_key = self._registry_key.casefold()

    def __enter__(self) -> PortfolioManagerStateLock:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK_REGISTRY_LOCK:
            if self._registry_key in _LOCK_REGISTRY:
                raise StateMaintenanceBusy("PM state is already in use in this process")
            _LOCK_REGISTRY.add(self._registry_key)
        descriptor: int | None = None
        stream = None
        try:
            try:
                info = self.lock_path.lstat()
                if stat.S_ISLNK(info.st_mode) or (
                    getattr(info, "st_file_attributes", 0) & 0x400
                ):
                    raise StateMaintenanceError("PM state lock path is a link")
            except FileNotFoundError:
                pass

            flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0)
            flags |= getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(self.lock_path, flags, 0o600)
            stream = os.fdopen(descriptor, "r+b", buffering=0)
            descriptor = None
            identity = _file_identity(os.fstat(stream.fileno()))
            if _file_identity(self.lock_path.lstat()) != identity:
                raise StateMaintenanceError("PM state lock identity changed")
            stream.seek(0, os.SEEK_END)
            if stream.tell() == 0:
                stream.write(b"\x00")
                os.fsync(stream.fileno())
            stream.seek(0)
            _lock_file(stream.fileno())
            if _file_identity(self.lock_path.lstat()) != identity:
                _unlock_file(stream.fileno())
                raise StateMaintenanceError("PM state lock identity changed")
            self._stream = stream
            self._identity = identity
            return self
        except StateMaintenanceError:
            if stream is not None:
                stream.close()
            elif descriptor is not None:
                os.close(descriptor)
            self._release_registry_key()
            raise
        except OSError:
            if stream is not None:
                stream.close()
            elif descriptor is not None:
                os.close(descriptor)
            self._release_registry_key()
            raise StateMaintenanceBusy(
                "PM state is in use; stop and close the desktop before maintenance"
            ) from None

    def __exit__(self, exc_type, exc, traceback) -> bool:
        stream = self._stream
        identity = self._identity
        self._stream = None
        self._identity = None
        if stream is None or identity is None:
            return False
        path_changed = False
        try:
            path_changed = _file_identity(self.lock_path.lstat()) != identity
            _unlock_file(stream.fileno())
        except OSError:
            path_changed = True
        finally:
            stream.close()
            self._release_registry_key()
        if path_changed and exc is None:
            raise StateMaintenanceError("PM state lock identity changed")
        return False

    def _release_registry_key(self) -> None:
        with _LOCK_REGISTRY_LOCK:
            _LOCK_REGISTRY.discard(self._registry_key)


def _file_identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _lock_file(descriptor: int) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(descriptor, 0, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_file(descriptor: int) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(descriptor, 0, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(descriptor, fcntl.LOCK_UN)


@contextmanager
def _connect_database(path: Path, mode: str) -> Iterator[sqlite3.Connection]:
    if mode not in {"ro", "rw"}:
        raise ValueError("database mode must be ro or rw")
    resolved = path.resolve(strict=True)
    connection = sqlite3.connect(
        resolved.as_uri() + f"?mode={mode}", uri=True, timeout=5.0
    )
    try:
        yield connection
    finally:
        connection.close()


def _expected_account(store: PortfolioManagerStore) -> str:
    if not isinstance(store, PortfolioManagerStore):
        raise TypeError("store must be PortfolioManagerStore")
    expected = synthetic_account_binding().fingerprint
    if store.account_fingerprint != expected:
        raise StateMaintenanceError(
            "PM state account binding is not the synthetic profile"
        )
    if not store.path.is_absolute():
        raise StateMaintenanceError("PM state database path must be absolute")
    return expected


def _verify_database(connection: sqlite3.Connection, expected_account: str) -> str:
    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()
        tables = frozenset(
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        )
        metadata = dict(
            connection.execute("SELECT name, value FROM store_metadata").fetchall()
        )
    except sqlite3.Error:
        raise StateMaintenanceError(
            "PM database integrity or recognized schema check failed"
        ) from None
    schema = metadata.get("schema")
    expected_tables = _SCHEMA_TABLES.get(schema)
    if (
        integrity != ("ok",)
        or metadata.get("account_fingerprint") != expected_account
        or expected_tables is None
        or tables != expected_tables
    ):
        raise StateMaintenanceError(
            "PM database integrity, account, or recognized schema check failed"
        )
    try:
        for table, columns in _SCHEMA_COLUMNS[schema].items():
            _store_schema._require_columns(connection, table, columns)
    except _store_schema.PortfolioManagerStoreCorruption:
        raise StateMaintenanceError(
            "PM database integrity, account, or recognized schema check failed"
        ) from None
    return schema


def _verify_path(path: Path, expected_account: str, mode: str) -> str:
    try:
        with _connect_database(path, mode) as connection:
            return _verify_database(connection, expected_account)
    except StateMaintenanceError:
        raise
    except (OSError, sqlite3.Error):
        raise StateMaintenanceError("PM database is unavailable") from None


def _new_backup_path(
    backup_directory: str | Path,
    *,
    prefix: str,
    database_path: Path,
) -> Path:
    directory = Path(backup_directory).expanduser()
    if not directory.is_absolute():
        raise StateMaintenanceError("backup directory must be absolute")
    directory.mkdir(parents=True, exist_ok=True)
    directory = directory.resolve(strict=True)
    account_directory = database_path.resolve(strict=False).parent
    if directory == account_directory or account_directory in directory.parents:
        raise StateMaintenanceError(
            "backup directory must be outside the PM account folder"
        )
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    for _ in range(5):
        candidate = directory / f"{prefix}-{stamp}-{uuid4().hex}.sqlite3"
        try:
            with candidate.open("xb"):
                pass
            return candidate
        except FileExistsError:
            continue
    raise StateMaintenanceError("could not reserve a unique backup file")


def _copy_verified_database(
    source_path: Path,
    destination_path: Path,
    expected_account: str,
    *,
    destination_mode: str,
) -> str:
    if source_path.samefile(destination_path):
        raise StateMaintenanceError("PM database source and destination must differ")
    with _connect_database(source_path, "ro") as source:
        source_schema = _verify_database(source, expected_account)
        with _connect_database(destination_path, destination_mode) as destination:
            source.backup(destination)
            destination.commit()
            destination_schema = _verify_database(destination, expected_account)
    if source_schema != destination_schema:
        raise StateMaintenanceError("PM database schema changed during copy")
    return destination_schema


def backup_state(
    store: PortfolioManagerStore,
    backup_directory: str | Path,
) -> MaintenanceResult:
    """Create one verified, no-overwrite SQLite backup while the app is stopped."""
    expected_account = _expected_account(store)
    database_path = store.path.resolve(strict=False)
    with PortfolioManagerStateLock(database_path):
        _verify_path(database_path, expected_account, "ro")
        backup_path = _new_backup_path(
            backup_directory,
            prefix="pm-state-backup",
            database_path=database_path,
        )
        try:
            _copy_verified_database(
                database_path,
                backup_path,
                expected_account,
                destination_mode="rw",
            )
        except (OSError, sqlite3.Error, StateMaintenanceError):
            raise StateMaintenanceError(
                "PM backup verification failed; preserve the incomplete file at "
                f"{backup_path}"
            ) from None
    return MaintenanceResult("backup", database_path, backup_path)


def restore_state(
    store: PortfolioManagerStore,
    source_path: str | Path,
    backup_directory: str | Path,
    *,
    on_pre_restore_backup: Callable[[Path], None] | None = None,
) -> MaintenanceResult:
    """Restore one exact synthetic database after verifying a distinct safeguard."""
    expected_account = _expected_account(store)
    database_path = store.path.resolve(strict=False)
    source = Path(source_path).expanduser()
    if not source.is_absolute():
        raise StateMaintenanceError("restore source must be an absolute path")
    source = source.resolve(strict=True)
    if source.samefile(database_path):
        raise StateMaintenanceError("restore source and destination must differ")
    if on_pre_restore_backup is not None and not callable(on_pre_restore_backup):
        raise TypeError("on_pre_restore_backup must be callable or None")

    with PortfolioManagerStateLock(database_path):
        _verify_path(source, expected_account, "ro")
        _verify_path(database_path, expected_account, "ro")
        pre_restore = _new_backup_path(
            backup_directory,
            prefix="pm-pre-restore",
            database_path=database_path,
        )
        try:
            _copy_verified_database(
                database_path,
                pre_restore,
                expected_account,
                destination_mode="rw",
            )
        except (OSError, sqlite3.Error, StateMaintenanceError):
            raise StateMaintenanceError(
                "pre-restore backup failed; destination was not changed; preserve "
                f"{pre_restore}"
            ) from None
        if on_pre_restore_backup is not None:
            on_pre_restore_backup(pre_restore)
        try:
            _copy_verified_database(
                source,
                database_path,
                expected_account,
                destination_mode="rw",
            )
        except (OSError, sqlite3.Error, StateMaintenanceError):
            raise StateMaintenanceError(
                "restore verification failed; preserve the database and "
                f"pre-restore copy at {pre_restore}"
            ) from None
    return MaintenanceResult("restore", database_path, source, pre_restore)


def _profile_store(profile: str) -> tuple[PortfolioManagerStore, Path]:
    try:
        state_root, backup_root = _PROFILES[profile]
    except KeyError:
        raise StateMaintenanceError("unsupported PM state profile") from None
    store = PortfolioManagerStore(state_root, synthetic_account_binding().fingerprint)
    return store, backup_root


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pm-state-maintenance",
        description=(
            "Verified backup/restore for stopped synthetic PM state. "
            "No provider, broker, or trading operation is available."
        ),
    )
    parser.add_argument("operation", choices=("backup", "restore"))
    parser.add_argument("--profile", choices=tuple(_PROFILES), default="pm1")
    parser.add_argument("--source", type=Path, help="known-good backup for restore")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    arguments = parser.parse_args(argv)
    if arguments.operation == "restore" and arguments.source is None:
        parser.error("--source is required for restore")
    if arguments.operation == "backup" and arguments.source is not None:
        parser.error("--source is only valid for restore")
    try:
        store, backup_root = _profile_store(arguments.profile)
        if arguments.operation == "backup":
            result = backup_state(store, backup_root)
            print(f"Verified PM backup created: {result.backup_path}")
        else:
            result = restore_state(
                store,
                arguments.source,
                backup_root,
                on_pre_restore_backup=lambda path: print(
                    f"Verified pre-restore backup retained: {path}"
                ),
            )
            print(f"PM restore integrity/account/schema: OK ({result.database_path})")
    except (OSError, sqlite3.Error, StateMaintenanceError) as error:
        print(str(error), file=sys.stderr)
        return 2
    return 0


__all__ = [
    "MaintenanceResult",
    "OPERATIONAL_RESEARCH_BACKUP_ROOT",
    "OPERATIONAL_RESEARCH_STATE_ROOT",
    "OPERATIONAL_SHADOW_STATE_ROOT",
    "OPERATIONAL_SIMULATION_BACKUP_ROOT",
    "OPERATIONAL_SIMULATION_STATE_ROOT",
    "PM1_BACKUP_ROOT",
    "PM1_STATE_ROOT",
    "PortfolioManagerStateLock",
    "SIMULATION_BACKUP_ROOT",
    "SIMULATION_STATE_ROOT",
    "SUPERVISED_EXECUTION_STATE_ROOT",
    "StateMaintenanceBusy",
    "StateMaintenanceError",
    "backup_state",
    "main",
    "restore_state",
]

if __name__ == "__main__":
    raise SystemExit(main())
