# Architecture 152-PM-C — Brokerage Metadata Containment Validation

**Status:** source-only fake validation on base commit
`7c4e6e0c13ef9d5939ed115a1e52e6b9943bfbb6` / tree
`a39a8d7535c6495b64f65a3e25c1f0ce85d63271`. No real native process, OAuth,
provider, browser, account/order operation, or mutation was performed.

## Contract covered by fakes

The focused tests model reservation-before-worker order, suspended creation,
job assignment before request delivery, a single resume, the source-bound
create-once worker claim, and parent-owned terminal evidence. Failure cases
cover expiration after durable reservation, an expired worker request, a late
suspended-worker return, unconfirmed or deadline-late exit, late parent cleanup,
unverified loopback cleanup, a second claim, and a partial reservation failure.
They verify consumed/nonretryable evidence and that unresolved cleanup cannot
be represented as a clean capture.

They also reject a worker capture reply without complete schema facts and a
parent capture outcome without containment facts.

Loopback cleanup is supplied by a separate parent-side fake API call after the
process exit signal. The worker reply contains no cleanup claim, so the test
assertion comes from the parent boundary rather than worker-reported data.

The fakes verify protocol and state transitions only. They do not prove Windows
Job Object configuration, process assignment/suspension/resume semantics,
native call interruption, loopback closure, OAuth/browser termination, or a
60-second wall-clock upper bound. The worker has no default provider operation
and no application/CLI binding. Its injected callback contract requires one
metadata session at most, <=20 list attempts, <=10 seconds per request, and no
retries; this source-only checkpoint does not invoke that callback against a
real provider.

## Focused checks

Run the four affected Portfolio Manager modules:

The canonical F: interpreter run completed with 54 passed tests in 1.82
seconds, using
`F:\AI\temp\pm-c-containment-4e7e7ea4808e4d489c36098ea0751cf8\pytest` as its
pytest basetemp and the adjacent `junit.xml`. Ruff check and format checks over
the eight affected Python files passed. No FULL suite or native/provider
operation was run.

```powershell
$previousPythonPath = $env:PYTHONPATH
$evidenceRoot = "F:\AI\temp\pm-c-containment-$([Guid]::NewGuid().ToString('N'))"
$pytestRoot = Join-Path $evidenceRoot 'pytest'
$junitPath = Join-Path $evidenceRoot 'junit.xml'
New-Item -ItemType Directory -Path $pytestRoot | Out-Null
try {
  $env:PYTHONPATH = 'F:\AI\worktrees\ai-trading-bot-pm-completion-remaining-containment\src'
  & 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe' -B -u -m pytest `
  -p no:cacheprovider --basetemp $pytestRoot --junitxml $junitPath -q `
  tests/portfolio_manager/test_windows_metadata_supervisor.py `
  tests/portfolio_manager/test_windows_metadata_worker.py `
  tests/portfolio_manager/test_metadata_observation.py `
  tests/portfolio_manager/test_qualification_attempt.py
  if ($LASTEXITCODE -ne 0) { throw 'Focused pytest failed' }
}
finally {
  if ($null -eq $previousPythonPath) {
    Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
  } else {
    $env:PYTHONPATH = $previousPythonPath
  }
}
```

Run focused lint and formatting checks over the eight changed Python files:

```powershell
& 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe' -B -m ruff check `
  src/trading_bot/portfolio_manager/metadata_observation.py `
  src/trading_bot/portfolio_manager/qualification_attempt.py `
  src/trading_bot/portfolio_manager/windows_metadata_supervisor.py `
  src/trading_bot/portfolio_manager/windows_metadata_worker.py `
  tests/portfolio_manager/test_metadata_observation.py `
  tests/portfolio_manager/test_qualification_attempt.py `
  tests/portfolio_manager/test_windows_metadata_supervisor.py `
  tests/portfolio_manager/test_windows_metadata_worker.py
& 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe' -B -m ruff format --check `
  src/trading_bot/portfolio_manager/metadata_observation.py `
  src/trading_bot/portfolio_manager/qualification_attempt.py `
  src/trading_bot/portfolio_manager/windows_metadata_supervisor.py `
  src/trading_bot/portfolio_manager/windows_metadata_worker.py `
  tests/portfolio_manager/test_metadata_observation.py `
  tests/portfolio_manager/test_qualification_attempt.py `
  tests/portfolio_manager/test_windows_metadata_supervisor.py `
  tests/portfolio_manager/test_windows_metadata_worker.py
```

Full certification remains a separate mapped CI responsibility. Independent
review must inspect the exact diff before publication. Any real native/provider
composition requires a later reviewed implementation and Windows host evidence;
this checkpoint does not qualify or authorize it.
