# Architecture 152-PM-C — Brokerage Metadata Worker Containment

**Status:** source-only, injected-boundary and fake-tested. No native Windows
worker, OAuth factory, provider session, browser callback, account/order read,
or order operation is bound or qualified. This checkpoint grants no runtime or
live authority.

## Ownership and entry points

The adapter is confined to the Portfolio Manager package. The parent owns one
metadata attempt and terminal evidence; the inert worker module owns request
validation, the create-once worker claim, and one explicitly injected operation.
The supervisor accepts a `MetadataWorkerNativeApi` protocol so tests can model
the Windows lifecycle without making OS calls. It does not import the C3 native
runtime, construct a provider factory, expose a CLI, or bind an application
entry point.

`execute_metadata_worker_request` has no default operation. The worker cannot
open OAuth or a provider session unless a separately reviewed composition
supplies that callback. The reply currently is an in-process typed value; a
cross-process reply codec and native backend are not part of this source-only
contract.

## Reservation and release order

The supervisor starts one monotonic 60-second deadline before the existing
source-bound create-once metadata reservation. The reservation remains
`CONSUMED_ON_RESERVATION` once its durable attempt record exists, including
when later work or evidence fails. A source-authority failure before
reservation does not consume an attempt.
Before the injected worker operation is entered, the worker validates the
reservation and writes a create-once `worker-claim.json`. A second worker claim
for that reservation is rejected. The parent independently checks the claim
file and its digest before accepting a worker reply. Loopback cleanup is a
separate parent `verify_loopback_cleanup` call after confirmed worker exit;
the parent does not accept a cleanup assertion from the worker reply.

The fake-verifiable parent order is:

1. Reserve the exact source-bound metadata attempt.
2. Create/configure a job for one active process with kill-on-close requested.
3. Create the worker suspended and assign it to the job.
4. Deliver the canonical bounded request containing the reservation identity
   and the original absolute monotonic deadline.
5. Recheck source identity and the deadline, then resume once.
6. Read the reply, verify the durable claim, observe process exit, obtain an
   independent loopback-cleanup witness, and close parent handles within the
   same deadline.
7. Persist one sanitized terminal outcome in the parent.

The worker callback contract is one metadata session at most, no more than 20
list attempts, no more than 10 seconds per list request, and no retries. The
supervisor fixes the 60-second overall and 10-second request values, and the
evidence writer rejects out-of-profile counters. Because no provider callback
or native implementation is bound here, these are compatibility constraints
for a future composition, not a claim that current OAuth or provider work is
bounded.

## Ambiguity and effect boundary

Any worker creation, assignment, delivery, resume, result, process-exit, or
cleanup uncertainty is preserved as a consumed terminal outcome. A reply is
not clean unless the worker was created suspended, assigned, given the request,
resumed once, reported a valid result, exited zero before the original
deadline, and parent handles closed. If a provider callback ran, an independent
loopback cleanup witness must say `VERIFIED_CLOSED`; missing, `NOT_REQUIRED`,
or unresolved cleanup is ambiguous. Cleanup consumes the original 60-second
budget. A late return cannot pass cleanly.

Evidence always records browser termination as `NOT_CLAIMED`. This adapter
cannot terminate or verify an external browser. It cannot roll back a consumed
reservation or provider activity. The 60-second monotonic budget checks late
returns, checks the deadline before initiating release, and makes a late
lifecycle return ambiguous. The injected API cannot prove that a native or
filesystem call is interruptible; a native resume call that itself stalls may
release the worker before its late return is observed. The terminal evidence
write also uses synchronous filesystem calls, so this source-only seam does not
prove an end-to-end 60-second wall-clock return. A real Windows backend, its
handle ownership, loopback witness, late-call behavior, and provider composition
need separate exact-source review and host qualification before any real
invocation.

A later concrete backend would need a separately reviewed `CreateJobObjectW` /
`SetInformationJobObject` implementation for active-process limit one and
kill-on-close, followed by `CreateProcessW(CREATE_SUSPENDED)`,
`AssignProcessToJobObject`, a restricted one-use IPC handle/request, and one
`ResumeThread`. The parent would wait with the remaining deadline, obtain the
process exit code, terminate the job on timeout, verify exit, then close every
owned handle. The exact executable and worker entry point, inherited-handle
list, and all late-return paths must be frozen before implementing that
backend. The current Windows OAuth callback/listener seam has not been bound to
this PM worker, so an independently verifiable loopback-close witness is still
unresolved. Real browser termination remains outside the claim.

The C3 path and its authority are not inherited. C is only a PM-owned seam with
fake tests. Real OAuth/provider/browser/account operations and all trading
effects remain NO-GO.
