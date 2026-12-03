# Architecture 152-PM-C — Brokerage Metadata Containment Validation

**State:** unpublished source preparation on base commit
`5f6ff6c489ad946f19f94aabd5d4c7277bfc42b3` / tree
`97f579fe5a42aee9d3b2c5b308ca1916739ae99f`. This is not source acceptance,
publication, hosted certification, Windows qualification, or provider evidence.

## Fake coverage

Focused tests cover source-proof deadline checks before reservation, reservation
consumption, one-process Job setup, suspended creation, assignment and request
delivery before one release, previous suspend count, direct-interpreter and
controlled-environment arguments, bounded request/reply codecs, worker claim
identity, and parent-owned outcome persistence. They also cover late baseline
and release prevention, uncertain exit/cleanup, endpoint conflicts, exact MCP
scope, retry/reconnect and cursor rejection, worker-only disk validation with
no Git subprocess, inert default worker entry, strict acceptance-token binding,
late evidence/receipt writes, and pending `ConnectNamedPipe` cancellation with
retained overlapped ownership until completion is observed.

All Win32 behavior is exercised through fakes at the low-level API seam. Tests
do not call `CreateProcessW` or any other real Win32 process/job/pipe function.
Auth and session seams are fake. No GitHub source proof is run from the worker,
and no real provider, OAuth, Windows Credential Manager, browser, account,
order, network, broker, or trading operation is invoked.

## Focused verification

The implementation-focused suite passed **74 tests in 1.81 seconds** with the
canonical test interpreter from the prep checkout root. No `PYTHONPATH` override
was used; pytest used the repository's `pythonpath = ["src"]` setting. Fresh
external basetemp was
`F:\AI\temp\pytest\pm-windows-backend-f7020d5436b04ade8dbe18730c0fa26b\basetemp`,
and JUnit was written to the adjacent `junit.xml`. Ruff 0.17.3 check and format
checks pass on the 12 changed Python files, and `git diff --check` passes on the
final tracked diff. No full project suite, hosted CI, or native/runtime gate was
run for this unpublished preparation.

Use a fresh external pytest root for a repeat focused run:

```powershell
$repo = 'F:\AI\worktrees\ai-trading-bot-pm-windows-backend-prep'
$python = 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe'
$evidenceRoot = 'F:\AI\temp\pytest\pm-windows-backend-' + [Guid]::NewGuid().ToString('N')
$pytestRoot = Join-Path $evidenceRoot 'basetemp'
$junitPath = Join-Path $evidenceRoot 'junit.xml'
New-Item -ItemType Directory -Path $evidenceRoot | Out-Null
Push-Location $repo
try {
  & $python -B -m pytest -q -p no:cacheprovider --basetemp $pytestRoot --junitxml $junitPath `
    tests/portfolio_manager/test_windows_metadata_native.py `
    tests/portfolio_manager/test_windows_metadata_transport.py `
    tests/portfolio_manager/test_windows_metadata_worker.py `
    tests/portfolio_manager/test_windows_metadata_supervisor.py `
    tests/portfolio_manager/test_metadata_observation.py `
    tests/portfolio_manager/test_qualification_attempt.py
  if ($LASTEXITCODE -ne 0) { throw 'Focused PM C tests failed' }
}
finally { Pop-Location }
```

Fake coverage does not qualify actual interpreter selection, Job Object or
handle behavior, OAuth/provider containment, callback attribution, external
browser cleanup, or a physical 60-second return bound. The worker default
remains inert until a separate reviewed composition is provided.
