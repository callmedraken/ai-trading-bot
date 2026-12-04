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

## Containment ownership and post-deadline cleanup semantics

Expiration of the 60-second acceptance deadline prevents new operations, worker
release, provider activity, and clean acceptance, but never suppresses mandatory
containment cleanup of an already-created Job or process:

- `terminate_process`, `terminate_job`, and `wait_for_process_exit` execute
  under independent exception boundaries so failure of one applicable
  containment operation never suppresses another applicable containment
  operation or available process-exit observation.
- `close_worker` closes process and primary-thread handles only after process
  exit is proven (`process_signaled` and a non-`STILL_ACTIVE` exit code). When
  exit is unconfirmed, `close_worker` closes only pipe handles, retains the
  process handles in unresolved ownership, and returns `False`.
- Ambiguous Job assignment outcomes are handled conservatively: the supervisor
  never assumes the worker belongs to the Job and terminates both the process
  and the Job under independent exception boundaries.
- When unresolved process ownership remains at the operator boundary,
  `windows_synthetic_qualification_operator` does not voluntarily discard
  ownership via normal process exit. It enters an explicit foreground hold
  (`UNRESOLVED_PROCESS_OWNERSHIP_HOLD`) that polls
  `reconcile_retained_native_handles` to re-attempt mandatory cleanup and exit
  observation of the already-created worker (never retrying the consumed
  attempt) and releases retained handles only after positive exit proof.
  Arbitrary external parent termination (e.g. `TerminateProcess` / task kill),
  system shutdown, or host power loss cannot be intercepted by user-mode
  Python code and remains a platform limitation.
- Any cleanup or exit observed at or after the acceptance deadline records
  `process_exit_before_deadline = false` and `completed_before_deadline = false`
  and can never become `CLEAN_ACCEPTED`.

## Source-authority deadline cost note

Along the synthetic native qualification path, `_capture_source_identity` /
`pm_operational_native_synthetic_source_is_current` is invoked at:
(1) `prepare_pm_operational_native_synthetic_attempt`,
(2) `supervise_synthetic_native_qualification` before `create_job`,
(3) `create_pm_operational_native_synthetic_worker_claim`,
(4) `supervise_synthetic_native_qualification` before `resume_thread`, and
(5) `WindowsSyntheticQualificationNativeApi._require_current_source` before
native effects. `persist_pm_operational_native_synthetic_outcome` does **not**
invoke `_capture_source_identity`; it validates reservation/evidence schema and
monotonic deadline only. Read-only timing diagnostics on `e6c1b5c7` measured
local Git checks (`rev-parse`, `show`, `status`) at ~0.20s and `git ls-remote`
at ~0.38s (0.58s combined), whereas full `_capture_source_identity` includes
GitHub retained-proof verification (~8.4s+) plus FEATURE and
PROSPECTIVE_DEVELOP authority checks; five+ full evaluations within a single
60-second acceptance budget represent a measured architectural cost constraint
for live native execution. Source authority is not bypassed or cached across
required fresh boundaries and the 60-second deadline is preserved.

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
