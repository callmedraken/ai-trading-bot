# Architecture 152-PM-PAR3-Data — SEC C4 and Market-Data Qualification

**Status:** SOURCE-ONLY DESIGN. This document authorizes no SEC or Alpaca
request, credential access, account read, broker operation, or production
effect. It does not make either SEC acquisition or market data operationally
qualified.

## 1. Purpose and reuse boundary

PAR3 completes the qualification design left by the accepted PM2D-B1-A
acquisition source and reuses the existing PM2C/market-data path. It does not
repeat SEC filing selection, document extraction, offline normalization,
evidence ingestion, market-data adapters, session-date identity, corporate-
action value representation, or research snapshot integration.

The relevant existing owners are:

- `src/trading_bot/portfolio_manager/sec_document_acquisition.py` for the
  bounded two-request, durable-intent, custody, attempt, and no-retry SEC path;
- `src/trading_bot/portfolio_manager/market_data.py` for synthetic PM2C price,
  corporate-action, and benchmark-membership facts;
- `src/trading_bot/market_calendar/` for XNYS session-date identity; and
- `src/trading_bot/portfolio_manager/research_evidence.py` and
  `research_snapshot.py` for point-in-time availability and snapshot admission.

The isolated C4 prototype is commit
`1172bd0d88ccff99145c9ae4eb83aa9ebcedcc79`. Its fake signature verifier,
canonical record checks, and fake runtime tests are design evidence only. This
workstream does not import or merge that commit and does not reimplement its
signature-verification prototype.

## 2. SEC C4 production design

### 2.1 Qualification record lifecycle

C4 is an independent, expiring qualification fact. It is neither an evaluator
cache nor an effect grant. Prototype v1 is fake-only. The production record
must use a separately reviewed successor schema that binds the final
integrated-DEVELOP result as well as its prepublication evidence; no production
code may reinterpret a v1 prototype record as authority. The prototype's
synthetic issuer, key, and signature are never production trust anchors.

The independent issuer can issue a production record only after all of these
facts are available for the same exact accepted source:

1. The clean candidate's exact repository/origin, feature branch, HEAD/tree,
   publication-range base/head, complete changed-path set, and the exact
   integrated-develop base are established.
2. The source-owned evaluator returns complete PASS results for FEATURE and
   PROSPECTIVE_DEVELOP. Their full evaluator-input closure and report/evidence
   digests are retained; context selection alone is not evidence.
3. The canonical hosted certification mapped to that exact candidate reaches
   terminal success. Its repository, workflow, run, attempt, required jobs,
   HEAD/tree, and evidence digest are bound into the record.
4. Independent exact-source review accepts that same candidate, and the
   separately authorized integration later proves the resulting `develop`
   HEAD/tree equals the accepted candidate. A source-authority pass or CI pass
   alone cannot substitute for either step.
5. The source-owned evaluator proves the actual integrated-DEVELOP result for
   that exact tree. Prospective-develop PASS is retained as predecessor proof,
   not relabeled as an integrated result.

If any source identity changes between these stages, the candidate record is
discarded and the affected source/evidence checks are repeated under a new
reviewed checkpoint. The runtime never evaluates or issues the qualification
record itself.

### 2.2 Exact evaluator input closure and hashing

The source-owned authority evaluator is the sole owner of its input manifest.
It must emit a closed, deterministic manifest from the actual evaluation, not
accept a caller-maintained list of “important” files. The manifest covers:

- every source object and imported helper used to evaluate current authority;
- evaluator configuration, authority/checkpoint registries, route selection,
  and source-publication-range logic;
- the exact test ownership/inventory and selected-checkpoint inputs, including
  the evidence used to establish that required tests executed;
- the canonical workflow and policy inputs the evaluator actually reads; and
- every immutable result/report identity used for either context and the
  mapped hosted certification.

Each entry binds a stable logical input ID, canonical repository-relative path
or authority-object ID, Git mode/object identity where applicable, and SHA-256
of the exact canonical bytes or typed semantic value. The manifest binds the
entry count and a versioned digest over a sorted, duplicate-free encoding.
Unknown, unreadable, unlisted, duplicated, linked-out, or changed inputs make
the closure incomplete and fail closed. A Git commit/tree hash alone is not a
substitute for the evaluator's complete semantic input closure.

At issuance, the independent issuer obtains the manifest and context results
from the source-owned evaluator and signs their exact digests. At runtime,
the production verifier independently re-reads the exact source/ref identity
and recomputes every current mutable input hash from its actual owner. It
compares both the complete input IDs and hashes; comparing only a reported
root digest or trusting a signed caller-provided digest is insufficient.
Unavailable or stale inputs reject qualification.

The record binds the canonical origin URL, feature branch, exact source
HEAD/tree, clean-source fact, publication base/head and changed-path digest,
integrated `develop` HEAD/tree, both prepublication contexts, actual integrated
DEVELOP proof, evaluator identity/version, complete authority-manifest digest,
prepublication admission report, and hosted CI identity/evidence. Runtime also
checks the current local branch/HEAD/tree and the separately maintained
origin-ref snapshot against those exact identities. Ref freshness is bounded;
an expired or unavailable ref snapshot is a hard failure. No runtime fetch,
source mutation, branch switch, cache-only PASS, or guessed ref state is
allowed.

### 2.3 Independent issuance, trust, rotation, and revocation

The qualification issuer is a separately controlled process and security
principal from the bot, its provider adapter, repository checkout, and runtime
identity. It receives only the reviewed evidence needed to validate issuance.
Its private signing key is unavailable to the application, tests, feature
worktree, and provider credentials. The application verifies; it never signs
or upgrades a qualification.

Production verification uses the approved Windows CNG P-256 verifier already
named by the prototype design. It adds no Python crypto dependency and no
signing operation. The signed record uses strict canonical UTF-8 JSON and
rejects duplicate/unknown fields, invalid timestamps, malformed hashes,
unsupported algorithms, and noncanonical encodings before signature
acceptance.

Trust is rooted outside the checkout and attempt custody in an owner-controlled
public-key registry. A trust entry binds the exact issuer owner, key ID, epoch,
algorithm, public-key bytes/digest, activation interval, and active/revoked
state. Rotation creates a new key ID/epoch and requires a newly issued record;
it does not revive an old record. A separately authenticated revocation
snapshot binds the same key epoch/digest, monotonic generation, checked-at time,
and expiry. Missing, stale, rolled-back, future-dated, revoked, substituted,
or unverifiable trust/revocation material rejects qualification. A cached
record cannot stand in for a fresh revocation check.

The local runtime reads only the read-only trusted snapshot; it does not
contact an issuer or provider to repair missing trust. Trust/revocation source
and synchronization ownership, ACLs, rotation runbook, freshness bound, and
rollback defense are independent authority proof required before production
implementation.

### 2.4 Plan, custody, and one-attempt binding

The signed record binds one canonical SEC plan digest and one planned attempt
ID to a closed, ordered request-spec set:

| Ordinal | Bound request |
| --- | --- |
| 1 | The existing exact index-document GET, including method, origin, path/query, and expected request identity. |
| 2 | The existing exact instance-document GET, including method, origin, path/query, and its validated relationship to the index manifest. |

The record fixes the maximum total count at two, at most one dispatch for each
ordinal, the per-operation timeout, shared total-budget policy, and
`NO_RETRY`. It signs the **limits and ordered request specifications**, not an
absolute host-monotonic deadline. The existing attempt owner consumes the
planned attempt once and binds the reserved attempt to a durable local clock
record containing the monotonic clock/boot epoch, reservation reading, and
attempt-local deadline. A reboot, clock-epoch change, or unprovable continuity
invalidates the attempt. The independently issued record's UTC `issued_at` and
`expires_at` are separate trust-expiry fields; wall expiry never replaces or
extends the monotonic acquisition budget.

The record is bound to one plan and one planned attempt, with a durable use
marker for each ordinal. Revalidation after intent and at the dispatch seam
refers to the same ordinal state; it is not a second use. Before final seam
revalidation, the ordinal marker is durably consumed and read back. It can
never be reset; any later drift, rejection, or crash leaves that ordinal
consumed and terminal, with no redispatch. If ordinal 1 does not complete and
its response/receipt/manifest checks do not establish the exact predecessor
required by the existing route, ordinal 2 is ineligible. Ordinal 2 is allowed
only after ordinal 1's exact index and manifest verification succeeds. A
consumed or ambiguous ordinal, duplicate dispatch, plan/custody/attempt
substitution, changed custody, or use under another attempt fails closed. C4
creates no attempt and cannot make a consumed attempt reusable.

The record contains hashes and typed identities only; it never contains API
keys, secrets, raw credentials, or provider payloads. It grants
`effect_authority: NONE`; the existing separate plan-bound SEC
effect-authorization record remains mandatory.

### 2.5 Post-intent invalidation and immediate pre-dispatch sequence

For each of the existing at-most-two SEC requests:

1. The existing route writes its durable request intent under the consumed
   attempt and frozen plan, naming exactly one signed ordinal/specification.
2. C4 verifies the canonical record, signature, issuer trust, fresh revocation
   snapshot, exact source/ref identity, complete evaluator-input closure,
   complete context/evidence chain, current plan/custody/attempt binding, and
   allowed ordinal/use-marker state, and the attempt-local monotonic deadline.
   Ordinal 2 also requires verified ordinal-1 response custody and manifest
   predecessor evidence. Failure writes the existing blocked/no-dispatch
   terminal evidence and ends the attempt.
3. Before the final dispatch-seam check, the runtime completes all potentially
   slow operations: the separate existing plan-bound effect-authorization
   gate, durable ordinal-marker consumption and read-back, and construction of
   a coherent dispatch-generation snapshot. That snapshot pins the exact
   source/ref and evaluator-input generation, issuer trust and revocation
   generation, plan/custody/attempt/ordinal, durable marker, and separate
   effect-authorization identity. The marker is already terminal consumed
   before entering the final check; if it cannot be persisted/read back, the
   request is not dispatched.
4. At the dispatch seam, the runtime performs the last clock, trust, and
   source-generation check against the pinned snapshot and its invalidation
   fence. This check must be bounded and complete before dispatcher entry,
   with no filesystem/database/network I/O, persistence, signature parsing,
   credential lookup, authorization call, logging, queue handoff, or other
   potentially slow work after it. The check and dispatcher handoff must use a
   coherent seal/fence so that a changed generation rejects entry; if the
   implementation cannot prove that property, it fails closed. On drift, the
   dispatcher is never entered and the already-consumed ordinal remains
   terminal. On PASS, dispatcher entry follows immediately. C4 PASS itself is
   still recorded as `REVALIDATED / effect_authority=NONE`; only the separate
   effect-authorization gate can permit the request.

The first invalidation consumes the attempt and prevents every later request.
There is no retry, refreshed authorization, fallback transport, or automatic
repair. The source-generation seal/invalidation fence is a required reviewed
design property, not an implemented mechanism in this checkpoint. A future
source implementation must account every C4, effect-authorization,
source/ref, marker, and revocation step inside the unchanged shared 30-second
acquisition budget and 10-second operation caps. The **combined post-intent
authority work across the whole attempt**, including marker persistence,
effect authorization, and immediate pre-dispatch revalidation, must measure at
most 10 seconds. The preserved 25.830-second post-intent diagnostic remains
NO-GO; only new exact-source timing and authority evidence can change that
status.

### 2.6 Production integration still required

No production C4 authority substitution has been accepted or implemented. A
future source checkpoint would still need:

1. The production-owned strict record parser and exact input-manifest producer/
   verifier integrated with the current source authority owner.
2. A reviewed independent issuer, key custody, external public trust registry,
   authenticated revocation source/snapshot, rotation, expiry, and rollback
   proof.
3. The approved Windows CNG verifier adapter and production evidence/custody
   interfaces; no private signing key in the bot.
4. Durable binding of one record to one plan/attempt and the ordered request
   specification set, with one-time use markers per ordinal and a host-local
   monotonic clock/boot binding created by the existing attempt owner.
5. Complete runtime revalidation after each durable request intent; complete
   the separate effect-authorization gate and durable marker write/read-back
   before the final seam check; then verify the pinned source/trust generation
   and deadline at dispatcher entry with no remaining slow work. All checks
   share one attempt budget and any drift/crash leaves the ordinal consumed.
6. Exact-source authority/security regressions over missing, changed, stale,
   revoked, replayed, substituted, and incomplete inputs; fake counters prove
   zero provider/effect calls on rejection and on C4 PASS.
7. A deterministic fresh-process timing proof for the combined post-intent
   work at or below 10 seconds, without changing the 30-second budget,
   two-request cap, timeout, or no-retry behavior.

Before that implementation, ChatGPT must separately accept the exact design,
independent authority owner, trust/revocation boundary, input closure, and
source diff. The independent proof must identify the issuer and its separation
from runtime, establish trusted public-key provenance and current revocation,
show exact evaluator inputs and both source contexts, bind the accepted CI and
integration identities, and exercise revocation/expiry/rollback, attempt
non-reuse, ordinal-1 predecessor gating, and per-ordinal use-marker behavior.
Source admission, CI, this document, and a valid signature alone do not
authorize a real SEC request.

## 3. Market-data qualification contracts

The existing `market_data.py` objects are reusable PM2C representations, not
real Alpaca qualification. `AlpacaSIPSessionMappingProof` is caller-supplied
and digest-bound; `qualified=True` is not an external authority proof. The
current adapter accepts synthetic inputs, and the current XNYS calendar
provides session dates but not a complete regular/early-close schedule. Keep
these source contracts unchanged until exact qualification and a separately
reviewed behavior change are ready.

| Area | Existing representation to reuse | Missing qualification contract |
| --- | --- | --- |
| Session identity | `TradingSession`, XNYS date anchor, payload digest, and exact symbol order | Bind exchange, named calendar/version, session date, New York timezone, scheduled open and close, and early-close status. Verify provider bar timestamp-to-session mapping against an authoritative calendar schedule. The daily bar's midnight session label is not the close time. |
| Regular and early close | `session_close_at` accepts an explicit close; default is 16:00 ET | Prove both a normal 16:00 ET session and a 13:00 ET early close. The current date-only calendar cannot itself supply early-close metadata. PM2B asks for the provider's documented regular-session close; it does not silently become an official auction-close contract. |
| Corrections and availability | `available_at`, `observed_at`, source version/digest, optional revision lineage and historical witness | Preserve every retrieved version append-only. Prove source-channel publication time separately from local receipt and trade/effective time. A digest proves bytes, not publication time; Alpaca `asof` is symbol mapping, not a historical data-version selector. If the prior version or publication witness is unavailable, affected historical facts remain unavailable. |
| Corporate-action versions | `CorporateActionRecord` separates announced/effective times and stores a raw event fact | Bind stable `ca.id`, event `event_id`, `event_type`, `region`, mutation action, exact version digest, source-channel emission time, and announced/effective/ex/record/payable dates as distinct fields. Prove replay bounds, duplicate behavior, delete tombstones, correction order, retention, entitlement, and REST/SSE reconciliation. SSE `at` is emission time, not first-public time. Empty REST output is not completeness proof. |
| Adjusted price | Separate RAW and split-adjusted catalog entries | Name exact provider selector and methodology; bind the full action/version set and selector in every observation. Require split-adjustment parity around a known split. No cross-basis fallback or splice. |
| Total return | Separate `TOTAL_RETURN` catalog entry exists | A provider selector named `all` is not by itself a total-return guarantee. Require an explicit methodology covering cash distributions, reinvestment timing/price, splits, spin-offs, currency, rounding, and historical revisions, then reconcile a bounded sample against those inputs. Until accepted, do not label `adjustment=all` as `TOTAL_RETURN`. |
| Benchmark integrity | Benchmark membership facts are separate from price facts | Bind the exact index series and variant, currency, calendar/session, price-versus-total-return basis, source version, publication/correction lineage, and aligned cutoff. Do not infer index return from constituents or substitute SPY for an S&P 500 total-return index. No benchmark-return provider is selected by this checkpoint; the slot remains unavailable unless an existing eligible dataset supplies an independently qualified series. |

For every family, retain the exact provider request/response identity, source
record ID, version ID, response digest/length, source publication witness,
local receipt time, pagination/completeness state, and the exact accepted
PM2C entry/basis. Missing, conflicted, late, corrected-but-unversioned,
incompletely paged, unentitled, or unverified evidence remains typed
unavailable. A selected sample cannot establish broad instrument coverage or
all-history completeness.

## 4. Protected boundary and stop state

This is a source-only design. No real SEC, Alpaca, Sharadar, credential,
OAuth, broker/account, external-AI, scheduler, `FINAL_HOLDOUT`, or production
request/effect occurred or is authorized by this document. SEC acquisition
remains NO-GO because the exact current post-intent timing evidence misses the
10-second target. Alpaca prices, corporate-action replay, adjusted/total-return
series, and an S&P 500 total-return benchmark remain unqualified. PM1 remains
disarmed and Arch149 remains sealed.
