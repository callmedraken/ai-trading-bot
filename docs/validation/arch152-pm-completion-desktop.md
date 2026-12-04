# Architecture 152 PM-COMPLETION F — desktop operations

## Scope and authority

The Portfolio Manager desktop remains a private, manually started Windows
application. PM1 remains the default composition. The A149 command-line demo,
scenario selection, and separate exploratory diagnostic remain available.
The optional `--demo simulation` composition adds a fixed synthetic decision,
fake-only execution, and durable recovery display. All modes are synthetic and
disarmed: the UI exposes no provider, credential, broker, or order-dispatch
control. An observed order row is only a fact returned inside the observation's
declared scope. Simulated outcomes are not broker pending orders.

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

The separate synthetic composition and recovery display uses its own fixed
state root; it does not select or migrate PM1 or A149 state:

```powershell
$python = 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe'
$checkout = 'F:\AI\worktrees\ai-trading-bot-portfolio-manager-current'
& $python -B (Join-Path $checkout 'src\trading_bot\portfolio_manager\application.py') --demo simulation
```

This screen composes a fixed A149-shaped in-memory market panel, an explicit
GLD directive, the deterministic PM risk policy, an informational preview,
and `simulate_leg` in disarmed simulation mode. The synthetic fake first
returns an unknown response; a later, deterministic synthetic fact resolves
its durable recovery. The retained result appears in the status table and can
be exported as sanitized JSON, including after a fresh application process
starts. Export creates a new file only; it refuses an existing file and paths
inside the restorable state or backup areas. It does not establish broker
behavior, funded-account suitability, or any real-money order-size capability.

The application holds an OS-backed lock for the account's exact state database
from before the window loads until workers finish shutting down. A second
application or maintenance command for that same database fails closed while
the lock is held. PM1 and `simulation` have separate fixed state and backup
profiles. The A149 temporary diagnostic profile is not supported by the state
maintenance commands.

## State backup and restore

First press Stop, wait for `Lifecycle: STOPPED`, close the window, and confirm
the application process has exited. The app and maintenance CLI share a
cross-process lock for the same account-bound SQLite file; maintenance refuses
to run while the app owns it. These commands use the source-owned helper and
fixed synthetic account binding. `pm1` remains the default profile; use
`simulation` only for the separate composition/recovery state:

```powershell
$python = 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe'
$checkout = 'F:\AI\worktrees\ai-trading-bot-portfolio-manager-current'
$maintenance = Join-Path $checkout 'src\trading_bot\portfolio_manager\state_maintenance.py'
& $python -B $maintenance backup --profile pm1
& $python -B $maintenance backup --profile simulation
```

The helper checks SQLite integrity, the exact synthetic account fingerprint,
and recognized schema v1 through v4 including exact table and column sets. It
creates a unique, no-overwrite copy in the profile's separate backup directory
and verifies the copy. It does not migrate or repair state. A failed check
stops and retains any partial file for review.

Restore only from a reviewed, known-good backup for the selected profile. The
target must already exist. The helper checks source/destination identity,
including hard links, before writing. While holding the target state lock, it
verifies and copies from the same opened read-only source connection. Before
restore it creates and verifies a distinct, unique pre-restore backup. It
preserves that copy if restore verification fails. Stop on any account, schema,
integrity, lock, or copy error; do not delete, recreate, rebind, or retry an
ambiguous state.

```powershell
$restoreFrom = Read-Host 'Full path to the selected known-good PM1 backup file'
$maintenance = Join-Path $checkout 'src\trading_bot\portfolio_manager\state_maintenance.py'
& $python -B $maintenance restore --profile pm1 --source $restoreFrom
```

For the optional simulation state, substitute `simulation` for `pm1` in both
the profile and prompt. Keep generated backups in the separate owner-controlled
`F:\AI\portfolio-manager-backups\pm1` or
`F:\AI\portfolio-manager-backups\synthetic-simulation` directory. Backups
contain synthetic decision/reconciliation/simulation facts, not source files
or credentials. After a successful restore, launch the matching demo, inspect
the durable history or recovery status, then press Stop and wait for
`Lifecycle: STOPPED`.

## Manual stopped-state update

The running application never pulls, installs, replaces, or reloads its own
source. For a manual update, press Stop, wait for `Lifecycle: STOPPED`, close
the window, and confirm the process has exited. Back up the selected profile's
state before a change that could affect persistence. Update the approved
checkout while the app is stopped, complete the reviewed checks or migration,
then launch the selected demo and inspect the dashboard before pressing Start.
If a check, migration, account binding, or history load fails, stop and
preserve the state and checkout for review.

## Focused verification

The focused acceptance used the canonical
`F:\AI\ai-trading-bot\.venv\Scripts\python.exe`, offscreen Qt, disabled pytest
cache, `pyproject.toml`'s `pythonpath = ["src"]`, and a fresh basetemp under
`F:\AI\temp\pytest`:

- Seven affected PM modules, including the real two-process simulated recovery
  and source-owned maintenance CLI tests: **112 passed**.
- The recovery test exercises the CLI service builder, fake observation,
  composed decision, deterministic risk, preview, one `simulate_leg` callback,
  late synthetic fact, manual Start/Stop, fresh-process status display/export,
  and zero fake callbacks on restart.
- A process interruption after UNKNOWN finalization but before the recovery
  transaction leaves no recovery journal entry. A fresh process resolves that
  exact fixture response without another fake call; v3 responses remain
  unmigrated and unresolved.
- Status export refuses an existing destination and paths inside restorable
  state or backup areas.
- Maintenance coverage accepts exact v1-v4 schemas, rejects incompatible
  columns and hard-link aliases, verifies a distinct pre-restore copy, and
  proves the state lock excludes a different process.
- Ruff check, Ruff format check, and `git diff --check`: **passed**.

To repeat those focused checks without setting `PYTHONPATH` or leaving an
environment change behind:

```powershell
$python = 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe'
$worktree = 'F:\AI\worktrees\ai-trading-bot-portfolio-manager-current'
$changedPython = @(
    'src/trading_bot/portfolio_manager/application.py',
    'src/trading_bot/portfolio_manager/application_service.py',
    'src/trading_bot/portfolio_manager/window.py',
    'src/trading_bot/portfolio_manager/simulated_pilot.py',
    'src/trading_bot/portfolio_manager/state_maintenance.py',
    'tests/portfolio_manager/test_simulated_pilot.py',
    'tests/portfolio_manager/test_state_maintenance.py'
)
$priorQt = $env:QT_QPA_PLATFORM
Push-Location $worktree
try {
    $env:QT_QPA_PLATFORM = 'offscreen'
    $base = Join-Path 'F:\AI\temp\pytest' ('pm-df-final-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $base | Out-Null
    $junit = Join-Path $base 'focused.junit.xml'
    & $python -B -m pytest -q -p no:cacheprovider --basetemp $base --junitxml $junit `
        tests/portfolio_manager/test_simulated_pilot.py `
        tests/portfolio_manager/test_state_maintenance.py `
        tests/portfolio_manager/test_application_service.py `
        tests/portfolio_manager/test_window.py `
        tests/portfolio_manager/test_store.py `
        tests/portfolio_manager/test_execution_simulation.py `
        tests/portfolio_manager/test_campaign_simulation.py
    if ($LASTEXITCODE -ne 0) { throw 'Focused PM tests failed' }
    & $python -B -m ruff check $changedPython
    if ($LASTEXITCODE -ne 0) { throw 'Focused Ruff check failed' }
    & $python -B -m ruff format --check $changedPython
    if ($LASTEXITCODE -ne 0) { throw 'Focused Ruff format check failed' }
    git diff --check
    if ($LASTEXITCODE -ne 0) { throw 'git diff --check failed' }
} finally {
    Pop-Location
    if ($null -eq $priorQt) {
        Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue
    } else {
        $env:QT_QPA_PLATFORM = $priorQt
    }
}
```

This focused evidence used temporary synthetic state only. It did not start the
owner's desktop process, open either fixed profile's state, or perform provider,
credential, broker, order, or production operations. It is not FULL or a native
owner smoke.

## Operating desktop

The explicit operating desktop has seven pages and light and dark themes.
Research runs the frozen A149 target rules against generated in-memory data.
Synthetic simulation requires **Start**, **Build preview**, **Authorize preview**,
and **Run simulation** in Activity. The exact authorization expires after
30 seconds of elapsed process time. Account scope, fresh observation,
deterministic risk, exact intent and unresolved holds remain service checks.
Read-only / shadow and supervised execution show their qualification blockers.
The launch without `--mode` and the three `--demo` profiles remain diagnostics.

```powershell
$pmSource = 'F:\AI\worktrees\ai-trading-bot-portfolio-manager-current'
$pmPython = 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe'
$pmApp = Join-Path $pmSource 'src\trading_bot\portfolio_manager\application.py'
& $pmPython -B $pmApp --mode simulation
```

Use `--mode research` for recurring local synthetic research without the
simulation action surface. Start and Stop control the actual workers. In the
desktop use **Risk & Safety** for qualification and interlocks, and **Activity**
for the durable simulation journal and the outcome of the current preview.
Performance stays unavailable until the service has an admitted time series.

### Owner Windows smoke

Run this with an isolated state directory. Start research, inspect the synthetic
observation and A149 provenance, confirm performance is unavailable, and use
Activity to preview, authorize and run one simulation. Check the FILLED,
reconciled result. Confirm Stop clears authorization, wait for STOPPED, then
close the window. Re-run the last command with the same state directory and
confirm the journal retains the same intent. A fresh re-observation hold after
an account-changing result blocks a new simulation in that restarted fixture.

```powershell
$pmSource = 'F:\AI\worktrees\ai-trading-bot-portfolio-manager-current'
$pmPython = 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe'
$pmApp = Join-Path $pmSource 'src\trading_bot\portfolio_manager\application.py'
$pmSmokeState = Join-Path 'F:\AI\temp' ('pm-operating-smoke-' + [guid]::NewGuid().ToString('N'))
& $pmPython -B $pmApp --mode simulation --state-root $pmSmokeState
# After the documented Stop and close, verify restart in the same namespace.
& $pmPython -B $pmApp --mode simulation --state-root $pmSmokeState
```

A pending, unknown, or partial simulation remains consumed. Stop the app,
retain its database and the sanitized status export, and review the exact
account, intent, leg and request digest before any synthetic reconciliation.
An independently supplied matching synthetic fact can use the existing typed
recovery seam. Reopening, starting, or restoring the UI does not resend an
intent or clear an unresolved hold. Backup/restore is a separate stopped-state
operation. The operational profiles use their own state and backup namespaces.

```powershell
$pmSource = 'F:\AI\worktrees\ai-trading-bot-portfolio-manager-current'
$pmPython = 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe'
$pmMaintenance = Join-Path $pmSource 'src\trading_bot\portfolio_manager\state_maintenance.py'
& $pmPython -B $pmMaintenance backup --profile operational-simulation
& $pmPython -B $pmMaintenance backup --profile operational-research
```

For a separately reviewed restore, enter the absolute path of the known-good
backup for the exact chosen profile in the prompt below. The command preserves
a verified copy of the destination before replacing it. Keep the app stopped
and closed throughout. Restore does not resolve ambiguity in an intent.

```powershell
$pmSource = 'F:\AI\worktrees\ai-trading-bot-portfolio-manager-current'
$pmPython = 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe'
$pmMaintenance = Join-Path $pmSource 'src\trading_bot\portfolio_manager\state_maintenance.py'
$pmBackup = Read-Host 'Absolute path of the reviewed operational-simulation backup'
& $pmPython -B $pmMaintenance restore --profile operational-simulation --source $pmBackup
```

## Operational desktop correction (PM-OPERATIONAL-CORRECTION)

- **Simulation authorization fix (A1)**: In PySide6 `6.10.3`, `QMessageBox.question(...)` returns an `int` (`16384`) equal to `QMessageBox.StandardButton.Yes` (`==`), not the identical enum member (`is`). Replaced the identity check with equality (`!=`), re-validated exact preview identity and 30-second validity after modal confirmation, cleared preview/authorization immediately on `Stop` in `PortfolioManagerApplicationService.stop()`, and guarded concurrent preview replacement before publishing authorization.
- **Execution review panel (A2)**: Moved the synthetic simulation review panel and action buttons above historical activity tables on the **Activity** page. Displays approval-bound values from `SyntheticPilotPreview` (order symbol/side, quantity, reference price, estimated order value, current/proposed allocation, risk disposition and reasons, synthetic provenance, 30-second preview and authorization countdowns, explicit fake-simulation boundary banner, state badge, and sanitized actionable errors).
- **Owner GUI improvements (A3)**: Presentation-only formatting eliminates scientific notation in quantities and prices without altering canonical `Decimal` serialization; header-aware column widths prevent clipped headers; word-wrap and row auto-sizing prevent truncated strategy names and rationales; compacted the persistent status panel; removed nested vertical table scrolling with consistent light/dark scrollbar styling; added informative empty states for empty tables; and moved raw technical identifiers out of normal user views while keeping them on **Diagnostics**.
- **Automated verification**: Offscreen Qt tests exercise an actual `QMessageBox` (Yes, No, and dismissal via the Qt event loop without mocking `QMessageBox.question`), preview replacement, 30-second expiry, immediate Stop clear, lost-response hold and restart retention, and both themes at `1440 x 920` and compact `900 x 670` viewports.
