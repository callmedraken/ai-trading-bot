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
- The native registry stores each retained handle with an explicit kind and
  owner. Process and primary-thread handles share a named process-ownership
  record; pipe and other handles never acquire process semantics from their
  tuple position. A generic handle close failure is retried as close-only and
  never causes process termination.
- `close_worker` closes process and primary-thread handles only after process
  exit is proven (`process_signaled` and a non-`STILL_ACTIVE` exit code). When
  exit is unconfirmed, `close_worker` closes only pipe handles, retains the
  process handles in unresolved ownership, and returns `False`. Partial
  `CreateProcessW` handles are handled by explicit process/thread identity. A
  missing process handle leaves any primary-thread handle retained because
  exit cannot be proven.
- Quarantined overlapped I/O keeps its operation, buffer, event, and pipe handle
  reachable until completion. Reconciliation settles those operations first,
  then handles retained resources. An interrupt during a close makes that
  handle's release uncertain; the registry preserves it without issuing a
  second close. Concurrent additions remain registered when another record is
  released.
- Ambiguous Job assignment outcomes are handled conservatively: the supervisor
  never assumes the worker belongs to the Job and terminates both the process
  and the Job under independent exception boundaries.
- When unresolved process ownership remains at the operator boundary,
  `windows_synthetic_qualification_operator` does not voluntarily discard
  ownership via normal process exit. It enters an explicit foreground hold
  (`UNRESOLVED_NATIVE_OWNERSHIP_HOLD`) that polls
  `reconcile_retained_native_handles` until both retained native resources and
  pending I/O are resolved. Ctrl+C during this hold reports the interruption
  and resumes holding. While resources remain unresolved, count,
  reconciliation, output, and flush failures do not unwind the hold or permit
  normal return. The consumed attempt is never retried. Process
  handles are released only after positive exit proof; generic handles are
  retried by close only. Arbitrary external parent termination (e.g.
  `TerminateProcess` / task kill), system shutdown, or host power loss cannot be
  intercepted by user-mode Python code and remains a platform limitation.
- The PM2A metadata supervisor remains an injected fake-only library with no
  owner CLI or native composition, so it has no separate foreground operator
  return boundary. The existing metadata bootstrap remains inert.
- Any cleanup or exit observed at or after the acceptance deadline records
  `process_exit_before_deadline = false` and `completed_before_deadline = false`
  and can never become `CLEAN_ACCEPTED`.

## Source-authority deadline cost note

Along the synthetic native qualification path, `_capture_source_identity` /
`pm_operational_native_synthetic_source_is_current` is invoked at five
acceptance-path boundaries:
(1) `prepare_pm_operational_native_synthetic_attempt`,
(2) `supervise_synthetic_native_qualification` before `create_job`,
(3) `WindowsMetadataNativeApi.create_suspended_worker` before native process
creation, (4) `create_pm_operational_native_synthetic_worker_claim`, and
(5) `supervise_synthetic_native_qualification` before `resume_thread`.
`persist_pm_operational_native_synthetic_outcome` does **not** invoke
`_capture_source_identity`; it validates reservation/evidence schema and
monotonic deadline only.

### Accepted cold preparation and warm acceptance-path boundaries

Before reservation or native side effects begin, the operator runs one
read-only cold preparation phase under a separate 120-second monotonic budget
via `SourceAuthorityEvaluationSession`. Cold preparation authenticates the
exact retained feature FULL proof (including the authenticated
`checkpoint-source-gate-active-coverage-from-full` artifact) and validates
immutable source authority once for the session. The 60-second acceptance
deadline begins only after cold preparation completes and remains unchanged.
At each of the five warm acceptance-path boundaries inside the 60-second
window, the session re-verifies live mutable state (local checkout cleanliness,
HEAD/tree, remote refs, workflow/run/job/artifact metadata) without
re-downloading already-authenticated immutable archives. Source authority is
never bypassed or cached across required fresh boundaries, and any drift or
deadline expiry fails closed.

Read-only timing diagnostics on `9380b451` (run `47496088873`):
- Cold preparation (120 s read-only monotonic budget): `42.934 s`.
- Five warm acceptance-path boundaries (60 s acceptance deadline):
  `5.684 s`, `5.709 s`, `5.748 s`, `5.636 s`, `5.863 s`.
- Aggregate warm acceptance-path time: `28.640 s` (remaining headroom:
  `31.360 s` within the 60-second acceptance deadline).

### Historical pre-session baseline (`e6c1b5c7`)

Prior to `SourceAuthorityEvaluationSession`, read-only timing diagnostics on
`e6c1b5c7` measured local Git checks (`rev-parse`, `show`, `status`) at ~0.20s
and `git ls-remote` at ~0.38s (0.58s combined), whereas full
`_capture_source_identity` included GitHub retained-proof verification (~8.4s+)
plus FEATURE and PROSPECTIVE_DEVELOP authority checks; five+ full cold
evaluations within a single 60-second acceptance budget represented a measured
architectural cost constraint for live native execution. This historical
baseline is retained for provenance.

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
