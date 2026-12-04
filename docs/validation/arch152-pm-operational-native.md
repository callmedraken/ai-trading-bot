# Architecture 152 PM-BROKERAGE-NATIVE-Q1 — synthetic Windows containment

## Source checkpoint and effect boundary

This checkpoint supplies a provider-free synthetic worker, closed wire protocol,
one-shot attempt custody, an injected parent supervisor, an explicit owner
entry point, and fake-only regression tests. Source and tests do not constitute
native Windows qualification. No native worker was launched during source
preparation. The existing metadata bootstrap stays inert by default. No OAuth,
credential, browser, provider, account, order, or trading path is bound.

The synthetic worker accepts a fixed `127.0.0.1:18765` listener and a fixed
handshake after an exact source claim. It imports only the local wire contract
and standard-library Win32 IPC helpers. The owner entry requires an explicit
`--execute-synthetic-native` flag, exact HEAD, tree, source certification run,
and a fresh 32-character lowercase hexadecimal attempt ID. It creates a
single one-process kill-on-close Job and suspended process, inherits only two
IPC handles, assigns the worker to the Job before delivering a bounded request
and resuming once, observes the worker PID in the TCP LISTEN table before the
loopback handshake, verifies a bound reply and exit code, and witnesses
endpoint/PID cleanup after exit. Parent handle and pending-I/O resolution are
required for clean acceptance. A reserved or partially consumed attempt is
never retried. The 60-second deadline is a clean-acceptance bound, not a
guarantee that a synchronous Windows API returns physically within 60 seconds.

## Owner-only command after source acceptance

Review the exact published feature HEAD/tree, mapped terminal source
certification, source proof, clean PM worktree, interpreter identity, and the
effect bounds above before substituting the values. Execute once on the owner
Windows desktop only after the separate native dispatch review. The source
checkout must be `F:\AI\worktrees\ai-trading-bot-portfolio-manager-current` on
`feature/robinhood-portfolio-manager-current`. `ATTEMPT_ID` must be fresh and
must not identify a previous reservation. The command intentionally has no
provider address or credential input.

```powershell
$previousPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = 'F:\AI\worktrees\ai-trading-bot-portfolio-manager-current\src'
    & 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe' -m trading_bot.portfolio_manager.windows_synthetic_qualification_operator --execute-synthetic-native --attempt-id '<FRESH_32_LOWERCASE_HEX>' --expected-source-head '<EXACT_40_HEX_HEAD>' --expected-source-tree '<EXACT_40_HEX_TREE>' --source-certification-run-id <EXACT_SUCCESSFUL_RUN_ID>
} finally {
    $env:PYTHONPATH = $previousPythonPath
}
```

Only `CLEAN_ACCEPTED` with a live same-call acceptance token and matching
durable evidence/receipt digests can be considered clean. Inspect the attempt
directory under `F:\AI\temp\arch152-pm-operational-native-synthetic-<id>`.
Return the command exit code, sanitized JSON output, evidence and receipt
digests, elapsed monotonic time, and Windows host/interpreter identity for
independent review. A source mismatch before reservation blocks dispatch.
Once reservation begins, a late or missing receipt, unknown process or Job
state, lingering listener or PID, or unresolved I/O leaves the slot consumed.
Preserve the attempt and stop for reconciliation. A new attempt requires its
own review. Synthetic acceptance grants no provider qualification.
