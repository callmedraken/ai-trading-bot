# Architecture 152-PM-PAR6-B — Brokerage Metadata Validation

**Status:** focused fake-only validation on exact source parent
`651304b156099a73593d4f5b4a11452d341aa0f1` / tree
`fb90e2c85bbd859d9bbde71cc633d9f973ef9727`. No real OAuth, credentials,
provider session, account/order operation, or mutation was performed.

## Evidence boundary

The observer consumes one source-bound attempt before provider entry and writes
only sanitized, create-once metadata evidence. The evidence records fixed
attempt/session/list counters, bounded schema facts, source stability,
`CURRENT_PROVIDER_ORDER_SCOPE_UNQUALIFIED`, zero dispatch counters,
`CONSUMED_ON_RESERVATION`, and `automatic_retry=FORBIDDEN`. It does not record
credentials, tokens, raw schemas, descriptions, account values, order rows, or
unallowlisted tool names.

## Focused coverage

`tests/portfolio_manager/test_metadata_observation.py` covers:

- normal one-session metadata capture and two-page pagination;
- the 20-page ceiling and repeated-cursor rejection;
- per-request and total deadline ambiguity;
- synchronous late-factory return with no session opening;
- cooperative awaitable-factory success through the existing opener;
- cooperative awaitable-factory timeout with no session opening;
- a cooperative factory that suppresses timeout cancellation and returns late,
  still with no session opening or dispatch;
- external cancellation, normal session cleanup, consumed attempt custody, and
  no automatic retry;
- sanitized cleanup failure evidence;
- source drift during the attempt;
- evidence-write failure with no provider dispatch; and
- source mismatch and replaced-reservation rejection before provider entry.

The fake clients expose a deliberate `call_tool` tripwire. No test dispatches
an account, order, review, placement, cancellation, or other provider tool.
The existing custody tests remain unchanged and continue to cover the
create-once reservation and source-bound evidence contract.

`session_context_attempts=1` means the reserved provider lifecycle reached its
factory-resolution phase; it is recorded before the cooperative factory is
awaited. `session_contexts_opened=1` is emitted only after the existing opener
enters successfully. Thus the timeout/late-return cases intentionally report
one lifecycle attempt and zero opened sessions.

The focused command uses the canonical interpreter, disables pytest's cache,
and requires a fresh external root under `F:\AI\temp` for every run:

The required combined focused run completed with 34 passed tests in 1.17
seconds using this fresh GUID-based evidence parent:
`F:\AI\temp\pm-par6-brokerage-focused-4aa9b7e62b1d4190bcef624626805f97`.
Its separate artifacts were:

- pytest base directory:
  `F:\AI\temp\pm-par6-brokerage-focused-4aa9b7e62b1d4190bcef624626805f97\pytest`;
- JUnit evidence:
  `F:\AI\temp\pm-par6-brokerage-focused-4aa9b7e62b1d4190bcef624626805f97\junit.xml`;
- import proof:
  `F:\AI\temp\pm-par6-brokerage-focused-4aa9b7e62b1d4190bcef624626805f97\import-proof.txt`.

The import proof resolved both PM modules from this worktree's `src` tree;
the pytest base, JUnit, and proof paths were readable after the process ended.

For a later local rerun, restore the caller's `PYTHONPATH` after the command:

```powershell
$previousPythonPath = $env:PYTHONPATH
$evidenceRoot = "F:\AI\temp\pmpar6-brokerage-focused-$([Guid]::NewGuid().ToString('N'))"
$pytestRoot = Join-Path $evidenceRoot 'pytest'
$junitPath = Join-Path $evidenceRoot 'junit.xml'
$importProofPath = Join-Path $evidenceRoot 'import-proof.txt'
New-Item -ItemType Directory -Path $evidenceRoot | Out-Null
try {
  $env:PYTHONPATH = 'F:\AI\worktrees\ai-trading-bot-pm-par6-brokerage-metadata\src'
  & 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe' -B -u -c `
    'import pathlib, sys; module = __import__("trading_bot.portfolio_manager.metadata_observation", fromlist=["*"]); path = pathlib.Path(module.__file__).resolve(); pathlib.Path(sys.argv[1]).write_text(str(path) + "\\n", encoding="ascii"); print(path)' `
    $importProofPath
  & 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe' -B -u -m pytest `
    -p no:cacheprovider --basetemp $pytestRoot --junitxml $junitPath `
    tests/portfolio_manager/test_metadata_observation.py `
    tests/portfolio_manager/test_qualification_attempt.py -q
}
finally {
  if ($null -eq $previousPythonPath) {
    Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
  } else {
    $env:PYTHONPATH = $previousPythonPath
  }
}
```

Full certification is not run by Codex.

## Residuals and stop conditions

The cooperative async factory is a cancellation seam, not a preemption
promise. A synchronous Windows OAuth factory, imports/provider construction,
browser callback work, and Windows storage may still block synchronously.
An awaitable that blocks outside the event loop or suppresses cancellation has
the same limitation. The implementation checks monotonic expiry and pending
cancellation before passing auth to the existing MCP opener, so a late result
cannot open a session, but this does not bound termination or reverse work
already done. No thread/process isolation was introduced.

The source custody preflight currently fails closed when FEATURE authority lacks
the retained nonempty publication-range binding required to prove the current
HEAD/tree. A real metadata invocation is therefore NO-GO. A later source
admission change must bind the exact retained range to the matching current
HEAD/tree under separate review; it must not weaken range validation or use
synthetic or unverified CI evidence.

This checkpoint does not authorize real OAuth, credential access, provider
metadata observation, account/order reads, or any order effect. The next
milestone is independent exact-source review of this diff and, separately, a
reviewed source-admission correction if the retained publication-range proof is
made available.
