# Architecture 152-PM-C — Brokerage Metadata Worker Containment

**Status:** unpublished source preparation with focused fake-only coverage. The
source now contains a concrete Win32 adapter and a bounded worker wire format,
but no application composition or default provider operation is enabled. No
Windows worker, OAuth, credential-store, browser, provider, account, order, or
trading operation has been run or qualified.

## Ownership and entry points

The implementation is confined to the Portfolio Manager package and its
focused tests. `windows_metadata_supervisor.py` owns the one parent attempt and
terminal evidence. `windows_metadata_native.py` supplies a concrete ctypes
Win32 implementation behind the supervisor protocol; the supervisor does not
instantiate it automatically or bind it to the application. `windows_metadata_worker_entry.py`
is a private bootstrap, not a public CLI or application entry point.

The private bootstrap validates the direct interpreter, source entry file,
runtime fingerprint, and explicit import roots. Its default `main` has no
operation composition and exits before reading inherited handles. An explicitly
injected worker operation is available for source tests only. It receives one
bounded request, validates the consumed reservation from disk, creates the
one-shot worker claim, and returns a bounded reply. That worker-only validation
uses the exact parent request, local reservation, claim, and runtime identity;
it does not launch Git or contact GitHub. The standalone claim helper retains
its full live source reproof behavior. The parent remains responsible for live
source proof before and after the worker lifecycle.

The metadata operation has no default OAuth or provider factory. It requires
explicit auth and session callbacks. Tests inject fake callbacks only. No
Windows Credential Manager, browser, OAuth, or provider composition is
currently bound, and the direct interpreter/import-root choices still require
native-owner review before any real invocation.

## Runtime containment and wire boundary

The native source selects the reviewed direct interpreter identity (including
the venv's configured base executable), hashes the executable and private
bootstrap, and binds explicit trusted import roots. It launches with isolated
Python flags, a controlled environment without inherited `PATH` or
`PYTHONPATH`, `CREATE_SUSPENDED`, and a two-handle inheritance list containing
only the worker request reader and reply writer. The Job Object is configured
for one active process and kill-on-close. Job assignment, request delivery, and
durable attempt reservation must precede the single `ResumeThread`; its previous
suspend count must be exactly one.

The request is one newline-terminated frame capped at 4 KiB. The reply is one
strict sanitized frame capped at 16 KiB and bound to the attempt ID, source
HEAD/tree, source certification run, attempt-record digest, and worker-claim
digest. Trailing frames, overlong frames, wrong identity, incomplete results,
and unresolved overlapped I/O fail closed. Pending I/O retains its event,
buffer, `OVERLAPPED`, and adapter for process lifetime until completion is
observed; uncertain cancellation or handle cleanup remains ambiguous.

The wire guard is closed by default. It admits the exact pinned MCP origin and
path, the initialize handshake, one initial SSE GET without a resume header,
and caller-reserved `tools/list` requests only. It rejects redirects or
alternate targets, `tools/call`, duplicate/retried requests, cursor replay,
resume/reconnect, and SDK terminal DELETE. One session is allowed, with at most
20 list attempts and at most 10 seconds per request. No OAuth/setup endpoint is
allowed by this already-configured session seam.

The parent resolves one exact IPv4 loopback callback endpoint independently of
the worker reply. A parent TCP-table baseline is taken before resume and a
post-exit table is checked against that endpoint and the exact worker process
ID. Unknown, conflicting, mismatched, or late attribution is unresolved. The
adjacent `127.0.0.1:8765/robinhood/callback` convention is only a fixture; it
does not establish a live PM provider binding.

## Attempt, deadline, and evidence semantics

One parent monotonic 60-second deadline begins before source proof and
create-once reservation and covers worker setup, release, IPC, exit observation,
cleanup, both evidence writes, and receipt persistence. The deadline is checked
after synchronous source proof and immediately before the reservation
directory is created; once directory creation begins, any uncertainty consumes
the attempt. The native path also rechecks after the synchronous TCP baseline
immediately before `ResumeThread`. Every late or ambiguous path retains the
consumed slot; there is no retry or late-success upgrade.

The parent writes the sanitized evidence and a completion receipt separately.
Each write returns only after its own flush/fsync calls. The receipt names the
evidence digest and says that contemporaneous parent acceptance is required;
it cannot attest to its own durability. Resume/evidence consumers require an
in-memory acceptance issued only after the parent independently observes both
write returns before the same deadline and checks their exact attempt-bound
paths and digests. A disk-only reread cannot recreate that acceptance. A late
write or flush error is ambiguous and remains consumed. Synchronous calls are
checked when they return; the code does not claim a physical 60-second return
bound or prove that Windows/filesystem calls are interruptible.

The evidence records browser termination as `NOT_CLAIMED`. This adapter cannot
terminate or verify an external browser, roll back a consumed reservation, or
reverse provider activity. A clean local fake result is not brokerage, order,
account, or live authority.

## Qualification boundary

All verification is source-only and fake-only. Win32 calls are mocked at the
low-level boundary; tests never call `CreateProcessW`, create a real worker,
read credentials, open a browser, contact the network/provider, or perform a
broker effect. The source does not claim native-owner review, Windows runtime
qualification, live endpoint attribution, real OAuth/provider bounds, or
end-to-end physical deadline enforcement. C3 native dispatch mechanics and
authority are not reused.
