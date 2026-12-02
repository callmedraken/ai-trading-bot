from __future__ import annotations

import hashlib
import os
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid5

import pytest

from trading_bot.portfolio_manager import state_maintenance
from trading_bot.portfolio_manager.state_maintenance import (
    PortfolioManagerStateLock,
    StateMaintenanceBusy,
    StateMaintenanceError,
    backup_state,
    restore_state,
)
from trading_bot.portfolio_manager.store import PortfolioManagerStore
from trading_bot.portfolio_manager.synthetic_demo import synthetic_account_binding

_ACCOUNT = synthetic_account_binding().fingerprint
_NOW = datetime(2026, 12, 2, 16, 0, tzinfo=UTC)


def _store(root: Path) -> PortfolioManagerStore:
    return PortfolioManagerStore(root, _ACCOUNT)


def _make_v4(store: PortfolioManagerStore, label: str) -> None:
    assert store.load_simulated_intents() == ()
    store.record_outcome(
        intent_key=hashlib.sha256(f"intent:{label}".encode()).hexdigest(),
        snapshot_id=uuid5(NAMESPACE_URL, f"snapshot:{label}"),
        semantic_digest=hashlib.sha256(f"outcome:{label}".encode()).hexdigest(),
        recorded_at=_NOW,
        payload={"schema": "portfolio-manager-outcome/v1", "label": label},
    )
    # Exercise the store's current schema initializer without inventing a fake
    # simulation intent solely for this maintenance-copy fixture.
    with store._transaction(simulation=True):
        pass


def _labels(store: PortfolioManagerStore) -> tuple[str, ...]:
    return _labels_at_path(store.path)


def _labels_at_path(path: Path) -> tuple[str, ...]:
    return tuple(
        json_row[0]
        for json_row in _open_rows(
            path,
            "SELECT json_extract(payload_json, '$.label') FROM outcomes "
            "ORDER BY sequence",
        )
    )


def _open_rows(path: Path, query: str):
    with sqlite3.connect(path) as connection:
        return connection.execute(query).fetchall()


def test_backup_and_restore_v4_preserve_source_and_distinct_pre_restore_copy(tmp_path):
    source = _store(tmp_path / "source")
    target = _store(tmp_path / "target")
    _make_v4(source, "known-good")
    _make_v4(target, "current")
    backup_dir = tmp_path / "backups"
    target_backups = tmp_path / "target-backups"

    saved = backup_state(source, backup_dir)
    restored = restore_state(target, saved.backup_path, target_backups)

    assert saved.backup_path.is_file()
    assert saved.backup_path != source.path
    assert restored.pre_restore_backup_path is not None
    assert restored.pre_restore_backup_path.is_file()
    assert restored.pre_restore_backup_path != restored.backup_path
    assert restored.pre_restore_backup_path != target.path
    assert _labels(target) == ("known-good",)
    assert _labels_at_path(restored.pre_restore_backup_path) == ("current",)
    assert _schema(target.path) == "portfolio-manager-history/v4"


def test_source_owned_cli_backup_and_restore_use_fixed_synthetic_binding(
    tmp_path, monkeypatch, capsys
):
    state_root = tmp_path / "profile-state"
    backup_root = tmp_path / "profile-backups"
    monkeypatch.setitem(
        state_maintenance._PROFILES,
        "pm1",
        (state_root, backup_root),
    )
    store = _store(state_root)
    _make_v4(store, "known-good")

    assert state_maintenance.main(["backup", "--profile", "pm1"]) == 0
    backup_output = capsys.readouterr().out.strip()
    prefix = "Verified PM backup created: "
    assert backup_output.startswith(prefix)
    known_good_backup = Path(backup_output.removeprefix(prefix))
    assert known_good_backup.is_file()

    store.record_outcome(
        intent_key=hashlib.sha256(b"intent:current").hexdigest(),
        snapshot_id=uuid5(NAMESPACE_URL, "snapshot:current"),
        semantic_digest=hashlib.sha256(b"outcome:current").hexdigest(),
        recorded_at=_NOW,
        payload={"schema": "portfolio-manager-outcome/v1", "label": "current"},
    )

    assert (
        state_maintenance.main(
            ["restore", "--profile", "pm1", "--source", str(known_good_backup)]
        )
        == 0
    )
    restore_output = capsys.readouterr().out
    assert "Verified pre-restore backup retained:" in restore_output
    assert "PM restore integrity/account/schema: OK" in restore_output
    assert _labels(store) == ("known-good",)
    assert len(tuple(backup_root.glob("pm-pre-restore-*.sqlite3"))) == 1


@pytest.mark.parametrize("version", ["v1", "v2", "v3", "v4"])
def test_backup_accepts_only_the_exact_supported_schema_shapes(tmp_path, version):
    store = _store(tmp_path / version)
    store.record_outcome(
        intent_key=hashlib.sha256(f"intent:{version}".encode()).hexdigest(),
        snapshot_id=uuid5(NAMESPACE_URL, f"snapshot:{version}"),
        semantic_digest=hashlib.sha256(f"outcome:{version}".encode()).hexdigest(),
        recorded_at=_NOW,
        payload={"schema": "portfolio-manager-outcome/v1", "label": version},
    )
    if version == "v2":
        store.with_reconciliation_transaction(lambda _events, _append: None)
    elif version in {"v3", "v4"}:
        with store._transaction(simulation=True):
            pass
        if version == "v3":
            with sqlite3.connect(store.path) as connection:
                connection.execute("DROP TABLE simulation_recovery_events")
                connection.execute(
                    "UPDATE store_metadata SET value = ? WHERE name = 'schema'",
                    ("portfolio-manager-history/v3",),
                )

    saved = backup_state(store, tmp_path / "backups" / version)

    expected_schema = f"portfolio-manager-history/{version}"
    assert _schema(store.path) == expected_schema
    assert _schema(saved.backup_path) == expected_schema


def _schema(path: Path) -> str:
    return _open_rows(path, "SELECT value FROM store_metadata WHERE name = 'schema'")[
        0
    ][0]


def test_backup_and_restore_refuse_active_state_lock(tmp_path):
    store = _store(tmp_path / "state")
    _make_v4(store, "retained")
    source = _store(tmp_path / "source")
    _make_v4(source, "known-good")
    source_backup = backup_state(source, tmp_path / "source-backups")

    with PortfolioManagerStateLock(store.path):
        with pytest.raises(StateMaintenanceBusy):
            backup_state(store, tmp_path / "backups")
        with pytest.raises(StateMaintenanceBusy):
            restore_state(store, source_backup.backup_path, tmp_path / "backups")


def test_state_lock_excludes_a_different_process(tmp_path):
    store = _store(tmp_path / "state")
    helper = tmp_path / "lock_probe.py"
    helper.write_text(
        """
import sys
from pathlib import Path
from trading_bot.portfolio_manager.state_maintenance import (
    PortfolioManagerStateLock, StateMaintenanceBusy,
)
try:
    with PortfolioManagerStateLock(Path(sys.argv[1])):
        raise SystemExit('unexpectedly acquired active state lock')
except StateMaintenanceBusy:
    print('BUSY')
""",
        encoding="utf-8",
    )

    with PortfolioManagerStateLock(store.path):
        environment = os.environ.copy()
        repository_root = Path(__file__).resolve().parents[2]
        environment["PYTHONPATH"] = os.pathsep.join(
            filter(
                None,
                (
                    str(repository_root / "src"),
                    environment.get("PYTHONPATH"),
                ),
            )
        )
        result = subprocess.run(
            [sys.executable, "-B", str(helper), str(store.path)],
            cwd=repository_root,
            env=environment,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "BUSY"


def test_restore_rejects_hard_link_alias_before_creating_pre_restore_backup(
    tmp_path,
):
    store = _store(tmp_path / "state")
    _make_v4(store, "retained")
    hard_link = tmp_path / "same-database.sqlite3"
    try:
        os.link(store.path, hard_link)
    except OSError as error:
        pytest.skip(f"hard links unavailable in this temp directory: {error}")
    backup_dir = tmp_path / "pre-restore"

    with pytest.raises(StateMaintenanceError, match="must differ"):
        restore_state(store, hard_link, backup_dir)

    assert _labels(store) == ("retained",)
    assert not backup_dir.exists()


def test_backup_rejects_known_schema_with_incompatible_columns(tmp_path):
    store = _store(tmp_path / "state")
    _make_v4(store, "retained")
    with sqlite3.connect(store.path) as connection:
        connection.execute("ALTER TABLE outcomes ADD COLUMN unexpected TEXT")
    backup_dir = tmp_path / "backups"

    with pytest.raises(StateMaintenanceError, match="recognized schema"):
        backup_state(store, backup_dir)

    assert not backup_dir.exists()


def test_lock_paths_are_bound_to_resolved_database_and_account(tmp_path):
    first = _store(tmp_path / "state")
    second = PortfolioManagerStore(
        tmp_path / "state", hashlib.sha256(b"another synthetic binding").hexdigest()
    )
    alias = first.path.parent.parent.parent / "." / "portfolio-manager" / _ACCOUNT

    assert (
        PortfolioManagerStateLock(first.path).lock_path
        == PortfolioManagerStateLock(alias / first.path.name).lock_path
    )
    assert (
        PortfolioManagerStateLock(first.path).lock_path
        != PortfolioManagerStateLock(second.path).lock_path
    )


@pytest.mark.parametrize("platform", ["nt", "posix"])
def test_native_lock_adapters_use_nonblocking_platform_calls(
    tmp_path, monkeypatch, platform
):
    calls: list[tuple[int, int, int]] = []
    if platform == "nt":
        api = SimpleNamespace(
            LK_NBLCK=1,
            LK_UNLCK=2,
            locking=lambda descriptor, operation, count: calls.append(
                (descriptor, operation, count)
            ),
        )
        monkeypatch.setitem(sys.modules, "msvcrt", api)
    else:
        api = SimpleNamespace(LOCK_EX=1, LOCK_NB=2, LOCK_UN=4)

        def flock(descriptor, operation):
            calls.append((descriptor, operation, 0))

        api.flock = flock
        monkeypatch.setitem(sys.modules, "fcntl", api)
    monkeypatch.setattr(state_maintenance.os, "name", platform)
    descriptor = os.open(tmp_path / "native-lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        state_maintenance._lock_file(descriptor)
        state_maintenance._unlock_file(descriptor)
    finally:
        os.close(descriptor)

    assert len(calls) == 2
    if platform == "nt":
        assert calls == [(descriptor, api.LK_NBLCK, 1), (descriptor, api.LK_UNLCK, 1)]
    else:
        assert calls == [
            (descriptor, api.LOCK_EX | api.LOCK_NB, 0),
            (descriptor, api.LOCK_UN, 0),
        ]
