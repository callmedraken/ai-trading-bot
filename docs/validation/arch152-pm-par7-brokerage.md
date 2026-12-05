# Architecture 152 PM-PAR7-B — Brokerage Source Proof and Containment

**Status:** source-only implementation with fake-only verification. No OAuth,
credential access, browser launch, Robinhood service call, account/order read, or
order effect was performed. The metadata observer remains unavailable for a
real invocation until the effect-containment blocker below is resolved and the
exact source is independently reviewed.

## Exact retained source proof

**Historical scope:** This section records the PAR7 source-proof contract at
that checkpoint. The current PM-OPERATIONAL-NEXT-C1 behavior is documented in
`docs/AI_DEVELOPMENT_WORKFLOW.md` and
`docs/validation/arch152-pm-operational-native.md`.

At PAR7, PM2A metadata entry points required `source_certification_run_id`, a
positive integer identifying one exact reviewed GitHub Actions run. That lookup
did not search history or select among prior runs. It verified that the
operator-selected run belongs to `callmedraken/ai-trading-bot`, uses the
reviewed source-gate workflow, matches the current feature branch and exact
HEAD/tree, succeeded on its first attempt, and has the exact Full job set with
successful required jobs.

The PAR7 proof reused the hosted `checkpoint-source-gate-static` artifact
route and retained its artifact ID, original nonempty GitHub push range,
certified source HEAD/tree, and exact run identity. It did not create a
replacement range from a docs-only tip. When the source was a later docs-only
descendant, every commit was checked for first-parent continuity and docs-only
paths; the original certified range remained attached to the certified
executable HEAD/tree. At PAR7, the local source identity was checked before and
after both authority contexts, and the metadata pre-provider recheck repeated
the exact run proof and remote-ref check.

The FEATURE context evaluated the unchanged PM1 + PM2D-B1 + PAR2 authority
union. PROSPECTIVE_DEVELOP continued through the ordinary evaluator. Existing
PM2A account-read reservations and evidence kept their original source record
fields and source-authority route; the run ID and retained proof were stored
only in metadata attempt/evidence records.

At PAR7, the metadata pre-provider recheck repeated the exact run proof and
remote-ref check. C1 now refreshes mutable run, workflow, lane-job, and artifact
metadata against the retained proof at each warm boundary, then opens fresh
FEATURE and PROSPECTIVE_DEVELOP authority contexts. Warm checks do not download
the immutable artifact archives again. Current-source selection requires the
testcase-complete v2 active-coverage proof. The retained v1 proof is accepted
only for its exact historical source and reports its missing publication-range,
lane-artifact-identity, and independent-testcase bindings.

The PAR7 API call shape was:

```python
result = run_pm2a_metadata_observation(
    attempt_id="<new-lowercase-hex-attempt-id>",
    expected_source_head="<reviewed-source-head>",
    expected_source_tree="<reviewed-source-tree>",
    source_certification_run_id=<exact-reviewed-full-run-id>,
    oauth_factory=reviewed_one_shot_oauth_factory,
)
```

The async entry point and `prepare_pm2a_metadata_attempt` require the same run
ID. The caller must use the run that certifies the exact current executable
source; PAR6's older run is historical evidence and is not a substitute after
this source change. Missing, stale, mismatched, ambiguous, or failed evidence
blocks before reservation and provider entry. There is no automatic retry.

The new exact-run verifier was exercised read-only against the real PAR6
source-static artifact `15455437586` and run `46582202505`, attempt 1. It
verified checkpoint `arch152-pm-parallel-portfolio-manager-completion`,
profile `full`, branch `feature/robinhood-portfolio-manager-current`, and the
original push range base
`651304b156099a73593d4f5b4a11452d341aa0f1` to HEAD
`1318f120ec6fc8d130e1f3b77c189e734a53e220`, tree
`debe185eb7b53e4035a7e8bcd0cd17e2d26af306`, with 17 changed paths. This
verified artifact is retained as historical parser evidence. It was not used
to prepare or reserve a metadata attempt.

## Effect-containment blocker

The reviewed `windows_oauth.py` stores tokens through synchronous
`CredReadW`/`CredWriteW` calls and launches the browser with
`asyncio.to_thread(webbrowser.open, authorization_url)` under
`asyncio.wait_for`. It also owns an IPv4 loopback callback server and pending
callback tasks. The OAuth factory in `sdk_transport.py` constructs the standard
MCP `OAuthClientProvider`. Cancelling the waiting coroutine does not terminate
the worker thread, prove that credential storage returned, or prove that the
browser opener returned. The default executor shutdown used by `asyncio.run`
can still wait for such work after the observer's timeout. Consequently, the
10-second page deadline is not a hard bound on all native/provider work.

The available `runtime/windows_effectful_capture_native.py` Job Object worker
uses suspended process creation, a one-process `KILL_ON_JOB_CLOSE` Job Object,
handle allowlists, and C3-specific request/result/staging pipes. Its launcher
is coupled to the effectful-capture child protocol and its own staging and
cleanup invariants. Reusing it for PM metadata would couple this operation to
that protocol. No separate generic launcher or process isolation was added in
this checkpoint. The metadata observer remains fake-only; a real invocation is
NO-GO until a narrowly reviewed, reusable containment path can prove process
assignment before provider code, durable consumed reservation before release,
one supervisor-owned monotonic deadline, and verified worker/loopback exit
inside that budget. If cleanup cannot be proved, the attempt must remain
ambiguous and non-retryable. ShellExecute may leave an external browser UI
running after the contained worker exits; the design must not claim closure of
that browser or rollback of a submitted OS/network operation.

PAR5 and PAR6 architecture/validation records remain historical accounts of
those checkpoints. Their old call examples and source-custody conclusions do
not describe the current API or grant invocation authority; this record states
the current source-proof requirements and the remaining containment blocker.

## Focused verification and hygiene

The focused fake-only PM2A tests cover the existing observer behavior, the
extended metadata source proof fields, the exact PM1/B1/PAR2 check set, the
prospective context, and preservation of the PM2A read source schema. The
checkpoint-runner regressions cover exact run/branch/HEAD/tree identity, hosted
source-static artifact/range binding, Full job statuses, and exact PAR3 path
ownership without admitting arbitrary script paths.

The final bounded run passed 78 tests in 65.59 seconds with
`F:\AI\ai-trading-bot\.venv\Scripts\python.exe`, `-B`, and
`-p no:cacheprovider`. Import proof, pytest base directory, and JUnit output are
under the fresh evidence root
`F:\AI\temp\pm-par7-brokerage-final-0f9df27ce2dc45ff868cae6a3ad13899`.
Ruff check and format checks passed for all nine changed Python files. No FULL
certification was run.

The historical PAR5/PAR6 reports and their accepted evidence remain unchanged.
Current source and tests no longer permit a metadata attempt without an exact
run ID. No current CLI/help/operator command invokes the metadata operation.
