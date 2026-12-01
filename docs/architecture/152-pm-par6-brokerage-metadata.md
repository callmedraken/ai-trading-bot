# Architecture 152-PM-PAR6-B — Cancellable Brokerage Metadata Composition

**Status:** source-only, fake-tested metadata composition. No OAuth, provider
session, `tools/list`, account/order read, or order operation was run. This
checkpoint does not qualify a real provider or grant live authority.

## Source basis and ownership

The implementation is based on the exact PM-PAR6 parent
`651304b156099a73593d4f5b4a11452d341aa0f1` / tree
`fb90e2c85bbd859d9bbde71cc633d9f973ef9727`. The bounded implementation is
limited to the PM package, its focused tests, and these architecture and
validation records. The existing Robinhood MCP transport, Windows OAuth
factory, qualification custody module, and route registry are not modified.

The metadata operation remains a separate source-only composition. Its result
always retains `CURRENT_PROVIDER_ORDER_SCOPE_UNQUALIFIED`; schema presence does
not prove account-wide order visibility, retention, or completeness.

## Entry points and construction

The existing synchronous entry remains the compatibility boundary:

```python
run_pm2a_metadata_observation(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    oauth_factory: Callable[[], object],
) -> MetadataObservationResult
```

It rejects an active event loop and otherwise uses `asyncio.run` around the
new composition. Callers that need cooperative cancellation can await:

```python
run_pm2a_metadata_observation_async(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    oauth_factory: Callable[[], object] | None = None,
    async_oauth_factory: Callable[[], Awaitable[object]] | None = None,
) -> MetadataObservationResult
```

Exactly one factory is required. The async factory is a deliberately small
cooperative seam: its awaitable is resolved inside the existing total
deadline, the result is checked against the monotonic deadline and pending
external cancellation, and only then is the existing lazy MCP opener entered.
The opener receives `lambda: oauth`, a trivial synchronous closure over the
already-built authentication object. No transport or SDK lifecycle change is
introduced.

An awaitable may block outside the event loop or suppress cancellation; no
arbitrary awaitable can guarantee preemption. The synchronous factory remains
non-preemptible. In both cases, a result that returns after the deadline is
rejected before a session can open. This guard proves no late returned factory
result was used to open a session; it does not prove bounded wall-clock
termination or undo synchronous work already performed.

## Fixed operation boundary

Before provider entry, the existing create-once metadata reservation is
consumed under `F:\AI\temp\arch152-pm2a-metadata-attempt-<attempt_id>`. The
reservation binds the exact source identity and has no account fingerprint.
Every terminal evidence record retains `CONSUMED_ON_RESERVATION` and
`automatic_retry=FORBIDDEN`.

The provider phase has these fixed bounds:

- one existing MCP session at most;
- at most 20 `tools/list` page attempts, with repeated/invalid cursors rejected;
- a 60-second total deadline and at most 10 seconds per list request,
  reduced by remaining total time;
- no `call_tool`, account read, order read, review, placement, cancellation,
  or automatic retry;
- sanitized schema shape/classification evidence only.

External cancellation is terminal. The session context is allowed to run its
normal async cleanup, an `AMBIGUOUS` / `OBSERVATION_CANCELLED` evidence write is
attempted, and `CancelledError` is re-raised to the caller. Cleanup failures
are sanitized as `PROVIDER_SESSION_OR_LIST_FAILED`; credential or provider
exception text is never persisted.

## SDK and Windows boundary

The implementation reuses `open_robinhood_client` and the pinned current MCP
SDK lifecycle reviewed at `77001c96f9507be0f4d009b83210a384a5e08bda`: an async
HTTP client with its existing 60-second transport timeout, the streamable HTTP
MCP client context, and normal session-close/termination cleanup. The public
Robinhood-for-Agents comparison was reviewed at
`16b3d800e7f29e9d450f45663d054a7b5adcd4b3`; it is not executed or vendored.

The Windows OAuth factory remains outside the bounded cooperative claim.
Import/provider construction, callback/browser work, and Windows credential
storage contain synchronous segments that can block before or during the
provider invocation. `asyncio` cancellation and timeout cannot forcibly stop
those segments, and this checkpoint adds no thread or process isolation. A
future Windows invocation is therefore a separately reviewed, unqualified
operation with an explicit residual: post-return no-session detection is
available, but bounded termination is not proven. Real OAuth, provider
metadata, account/order reads, and live effects remain NO-GO.

The current source custody preflight also remains fail-closed. Its FEATURE
authority evaluation requires a retained, nonempty publication-range binding
matching the current HEAD/tree; without that binding the range check rejects
the `base == head` case. Repairing that admission input is a separate source
review and must not weaken the range or substitute synthetic CI evidence.
