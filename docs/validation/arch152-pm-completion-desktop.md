# Architecture 152 PM-COMPLETION F — desktop operations

## Scope and authority

The Portfolio Manager desktop remains a private, manually started Windows
application. PM1 remains the default composition. The A149 command-line demo,
scenario selection, and separate exploratory diagnostic remain available.
Both modes are synthetic and disarmed: the UI exposes no provider, credential,
broker, or order-dispatch control. An observed order row is only a fact returned
inside the observation's declared scope. Simulated outcomes, when examined
separately, are not broker pending orders.

## Owner-local launch and lifecycle

Use the canonical F: interpreter and persistent PM worktree. This launches the
default PM1 demo and its existing account-bound state namespace; it does not
start workers until the owner presses **Start monitoring and research**.

```powershell
$python = 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe'
$checkout = 'F:\AI\worktrees\ai-trading-bot-portfolio-manager-current'
& $python -B (Join-Path $checkout 'src\trading_bot\portfolio_manager\application.py')
```

Press **Stop workers** and wait for `Lifecycle: STOPPED` before closing the
window or beginning manual update work. Closing while a worker is still
finishing keeps the window open until asynchronous shutdown completes. A
restart is either Start after a completed Stop, or a fresh launch after the
previous process has exited; the service reloads the same durable decision
history. Do not terminate a slow worker or replace source files while the app
is running.

The accepted A149 demo remains an explicit separate launch with a fresh state
directory under `F:\AI\temp`:

```powershell
$python = 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe'
$checkout = 'F:\AI\worktrees\ai-trading-bot-portfolio-manager-current'
$stateRoot = Join-Path 'F:\AI\temp' ('pm-par7-a149-demo-' + [guid]::NewGuid().ToString('N'))
& $python -B (Join-Path $checkout 'src\trading_bot\portfolio_manager\application.py') --demo a149 --a149-scenario switch --a149-cost-case base --state-root $stateRoot
```

Its existing `hold`, `switch`, `cash`, missing/stale input, unknown-account,
unresolved-order, and risk-rejected scenarios remain diagnostics only.

## State backup and restore

**STOP — historical instructions below are not authorized for execution.** The
multiline `python -c` transport violates AGENTS.md and the workflow's Windows
operator rules. Retain these examples as implementation evidence only until
reviewed, tested source-owned backup/restore helpers replace them. The focused
verification example also requires scoped environment handling and the canonical
external pytest temp root. No persistent state restoration is authorized.

PM1 history is stored in
`F:\AI\portfolio-manager-state\pm1\portfolio-manager\<account-fingerprint>\decision-history.sqlite3`.
Find the exact account-bound path without opening the database:

```powershell
$python = 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe'
$checkout = 'F:\AI\worktrees\ai-trading-bot-portfolio-manager-current'
$stateDb = & $python -B -c "import sys; sys.path.insert(0, r'$checkout\src'); from trading_bot.portfolio_manager.application import build_synthetic_service; print(build_synthetic_service().state_path)"
$stateDb = $stateDb.Trim()
```

Run backup only after Stop completed, the window closed, and the application
process exited. The backup uses SQLite's backup API and checks the result:

```powershell
if (-not (Test-Path -LiteralPath $stateDb -PathType Leaf)) { throw 'PM1 state database does not exist yet' }
$accountFingerprint = Split-Path -Leaf (Split-Path -Parent $stateDb)
New-Item -ItemType Directory -Force -Path 'F:\AI\portfolio-manager-backups\pm1' | Out-Null
$backupDb = Join-Path 'F:\AI\portfolio-manager-backups\pm1' ('pm1-state-backup-' + [guid]::NewGuid().ToString('N') + '.sqlite3')
$backupCode = @'
import sqlite3, sys
from pathlib import Path

schemas = {
    "portfolio-manager-history/v1": {"store_metadata", "outcomes"},
    "portfolio-manager-history/v2": {"store_metadata", "outcomes", "reconciliation_events"},
    "portfolio-manager-history/v3": {"store_metadata", "outcomes", "reconciliation_events", "simulation_intents"},
}
def connect(path, mode):
    return sqlite3.connect(Path(path).resolve().as_uri() + f"?mode={mode}", uri=True)
def verify(connection, expected):
    integrity = connection.execute("PRAGMA integrity_check").fetchone()
    metadata = dict(connection.execute("SELECT name, value FROM store_metadata").fetchall())
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()}
    if integrity != ("ok",) or metadata.get("account_fingerprint") != expected or tables != schemas.get(metadata.get("schema")):
        raise SystemExit("PM1 database integrity, account, or schema check failed")

path, backup, expected = sys.argv[1:]
source = connect(path, "ro")
verify(source, expected)
target = sqlite3.connect(backup)
source.backup(target)
verify(target, expected)
target.close()
source.close()
print("PM1 backup integrity/account/schema: OK")
'@
& $python -B -c $backupCode $stateDb $backupDb $accountFingerprint
if ($LASTEXITCODE -ne 0) { throw 'PM1 backup verification failed; preserve files and stop' }
```

To restore a known-good backup, keep the app stopped and closed. First make a
distinct backup of the current database using the command above. Select the
older backup to restore; never use the new pre-restore copy as the restore
source. The restore checks both databases' integrity, account fingerprint,
recognized schema and exact table set before overwriting the existing target.
It opens the destination in read/write-existing mode, so it cannot create a
missing database. If any check fails, STOP and preserve all files for review;
do not delete, recreate, or rebind a corrupt or mismatched account database.

```powershell
$restoreFrom = Read-Host 'Full path to the selected known-good PM1 backup file'
$accountFingerprint = Split-Path -Leaf (Split-Path -Parent $stateDb)
New-Item -ItemType Directory -Force -Path 'F:\AI\portfolio-manager-backups\pm1' | Out-Null
$preRestoreBackup = Join-Path 'F:\AI\portfolio-manager-backups\pm1' ('pm1-pre-restore-' + [guid]::NewGuid().ToString('N') + '.sqlite3')
& $python -B -c $backupCode $stateDb $preRestoreBackup $accountFingerprint
if ($LASTEXITCODE -ne 0) { throw 'Pre-restore backup failed; destination was not restored' }
$restoreCode = @'
import sqlite3, sys
from pathlib import Path

schemas = {
    "portfolio-manager-history/v1": {"store_metadata", "outcomes"},
    "portfolio-manager-history/v2": {"store_metadata", "outcomes", "reconciliation_events"},
    "portfolio-manager-history/v3": {"store_metadata", "outcomes", "reconciliation_events", "simulation_intents"},
}
def connect(path, mode):
    return sqlite3.connect(Path(path).resolve().as_uri() + f"?mode={mode}", uri=True)
def verify(connection, expected):
    integrity = connection.execute("PRAGMA integrity_check").fetchone()
    metadata = dict(connection.execute("SELECT name, value FROM store_metadata").fetchall())
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()}
    if integrity != ("ok",) or metadata.get("account_fingerprint") != expected or tables != schemas.get(metadata.get("schema")):
        raise SystemExit("PM1 database integrity, account, or schema check failed")

backup, target_path, pre_restore, expected = sys.argv[1:]
paths = {Path(backup).resolve(), Path(target_path).resolve(), Path(pre_restore).resolve()}
if len(paths) != 3:
    raise SystemExit("restore source, destination, and pre-restore backup must differ")
source = connect(backup, "ro")
target = connect(target_path, "rw")
preserved = connect(pre_restore, "ro")
verify(source, expected)
verify(target, expected)
verify(preserved, expected)
source.backup(target)
verify(target, expected)
preserved.close()
target.close()
source.close()
print("PM1 restore integrity/account/schema: OK")
'@
& $python -B -c $restoreCode $restoreFrom $stateDb $preRestoreBackup $accountFingerprint
if ($LASTEXITCODE -ne 0) { throw 'PM1 restore verification failed; preserve all files and stop' }
```

The backup contains durable synthetic decision and reconciliation history, not
source files or credentials. Keep backups in the owner-controlled
`F:\AI\portfolio-manager-backups\pm1` folder with the same protection as the
state directory. Do not run backup/restore against a live service. After a
successful restore, launch PM1, press Start, confirm the durable history loads,
then press Stop and wait for `Lifecycle: STOPPED`; this verifies synthetic
recovery only.

## Manual stopped-state update

The running application never pulls, installs, replaces, or reloads its own
source. For a manual update, press Stop, wait for `Lifecycle: STOPPED`, close
the window, and confirm the process has exited. Back up PM1 state before a
change that could affect persistence. Update the approved checkout while the
app is stopped, complete the reviewed checks or migration, then launch the
updated application and inspect the dashboard before pressing Start. If a
check, migration, account binding, or history load fails, stop and preserve the
state and checkout for review.

## Focused verification

Using the canonical `F:\AI\ai-trading-bot\.venv\Scripts\python.exe`, with the
persistent worktree's `src` first on `PYTHONPATH`, offscreen Qt, pytest cache
disabled, and a fresh external temporary evidence directory:

- Portfolio Manager window, application-service lifecycle/restart, and durable
  store modules: **45 passed**.
- Exact-file Ruff 0.17.3 check and format check: **passed**.
- `git diff --check` on the F-owned source/test files: **passed**.
- The documented SQLite backup/restore logic was exercised against a generated
  temporary synthetic v3 database. Integrity, schema, account binding, restore,
  pre-restore preservation, and refusal to create a missing destination passed.

```powershell
$python = 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe'
$worktree = 'F:\AI\worktrees\ai-trading-bot-portfolio-manager-current'
Set-Location $worktree
$env:QT_QPA_PLATFORM = 'offscreen'
$env:PYTHONPATH = Join-Path $worktree 'src'
$base = Join-Path 'F:\AI\worktrees' ('pm-completion-f-final-' + [guid]::NewGuid().ToString('N'))
$junit = Join-Path $base 'focused.junit.xml'
& $python -B -m pytest -q -p no:cacheprovider --basetemp $base --junitxml $junit tests/portfolio_manager/test_window.py tests/portfolio_manager/test_application_service.py tests/portfolio_manager/test_store.py
```

The Qt coverage renders a disarmed synthetic decision composition, dependency
blockers, pending and unresolved observed orders, incomplete-order scope, and
the unknown-count state without exposing raw order IDs. Existing tests continue
to own PM1 default composition, A149 diagnostics, manual worker Start/Stop,
asynchronous close, and durable restart recovery. This verification used only
synthetic fixtures; it did not open the real PM1 state path, launch the owner
application, or perform provider, credential, broker, order, or production
operations.
