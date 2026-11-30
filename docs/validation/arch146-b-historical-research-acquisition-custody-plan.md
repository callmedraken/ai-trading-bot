# Architecture 146-B — Acquisition/Custody Validation Plan

Status: **B1/C1-C6 CLOSED AND INTEGRATED. Historical attempts below are immutable.**

## B1 required source verification

The source checkpoint must prove with synthetic/fake dependencies that:

1. request construction is exact for SPY, 1Day, raw, SIP, USD and the frozen
   2016-01-01 through 2026-10-24 coverage;
2. bars pagination consumes every `next_page_token` exactly once and rejects
   token loops, duplicate pages, missing terminal state and response-symbol drift;
3. corporate-actions requests explicitly bind symbols=SPY, region=us,
   start/end, data_quality=complete, sort=asc and paginate to exhaustion;
4. the corporate-action `types` filter is omitted and raw page bytes are
   retained without dropping unfamiliar action groups;
5. only HTTP GET to `data.alpaca.markets` and the two reviewed endpoint families
   can be represented by the operator;
6. authentication values are injected at the effect boundary and are never
   serialized, logged, hashed into semantic identities or returned in evidence;
7. every raw page is durably represented before normalization and page ordering
   is bound into the manifest digests;
8. normalization is deterministic and exactly matches the 146-A canonical CSV
   rules;
9. bars at/after the half-open end, wrong symbols, wrong feed/adjustment,
   duplicate/unsorted bars, invalid OHLCV and missing/unexpected XNYS sessions
   fail closed;
10. OPEN and FINAL_HOLDOUT bytes are split at the exact frozen boundary and the
    full logical fingerprint reconstructs over their chronological concatenation;
11. the protected holdout destination can never be replaced with a repo,
    worktree, ordinary temp, GUI/report or production path;
12. OPEN publication is impossible until holdout persistence and complete
    146-A dataset verification succeed;
13. logs/evidence contain no holdout OHLCV, raw response bodies or credential
    values;
14. a pre-existing unexpected destination, ACL drift, partial state or ambiguous
    write classifies STOP/reconciliation rather than retry;
15. source tests perform zero real network requests, zero credential reads, zero
    real ACL mutations and zero real dataset writes;
16. Architecture 145-A and 146-A schemas, identities and serializer behavior stay
    unchanged;
17. no scheduler, production runtime, paper, broker or live module is imported or
    called by the B1 test path;
18. synthetic mixed bars pages spanning the 2024 boundary are accepted by the
    custodian path without publishing those raw bytes to OPEN;
19. no redacted or reserialized OPEN projection is ever labeled or digested as an
    original vendor page;
20. complete ordered original bars-page provenance and complete corporate-action
    provenance remain protected, while both partition manifests may bind the
    same dataset-level digest vector/sidecar digest when the source stream spans
    both partitions;
21. normal-research OPEN verification consumes only normalized OPEN CSV,
    non-price 146-A commitments, canonical custody evidence and an independently
    pinned custody-admission binding; it consumes zero raw vendor-page bytes and
    zero corporate-action sidecar bytes;
22. `verify_historical_research_open_publication` independently checks canonical
    OPEN CSV bytes, digest/size/count, first/last timestamp, physical fingerprint,
    exact bounds/session coverage and snapshot/manifest membership without
    delegating to the raw-material OPEN verifier;
23. a self-consistent manifest, custody-evidence object, caller-selected expected
    hash, report path or arbitrary admission object cannot satisfy the successor
    verifier unless the evidence bytes match the externally frozen accepted
    evidence SHA256 and exact B2 source/checkpoint/attempt/snapshot/calendar
    binding;
24. the B2 evidence model is canonical and non-price, contains no raw response
    body/OHLCV/credentials, and binds all fields required by
    `historical-research-custody-evidence/v1`;
25. B1 uses only an injected synthetic historical-session authority and does not
    treat the existing 146-A `NYSEMarketCalendar` as published historical
    authority or invent exceptional closures.

B1 verification should include focused tests for success, pagination, HTTP status
failure classes, malformed JSON, byte/digest drift, crash-state classification,
path/ACL rejection and holdout-leakage guards.

## B1 publication discipline

Use one isolated feature worktree from the current reviewed develop tip, one
logical source checkpoint, one atomic commit/push and one push-triggered
Checkpoint Source Gates run.

Canonical profile: FULL, GitHub-owned.

Do not duplicate FULL locally. Local prepublication checks are focused pytest,
Ruff check/format-check, diff-check and the repository admission command required
by the current workflow.

Terminal red is preserved. Corrective ownership follows the current workflow:
mechanical in-scope correction may continue as a separately named corrective
checkpoint; any security/authority ambiguity or missing prepublication coverage
returns to ChatGPT.

## B2 pre-execution admission

Before the first real network or ACL effect, a separately reviewed operator
preflight must prove:

- exact accepted B1 HEAD/TREE and clean source;
- the expected branch/runner registration;
- current Alpaca Market Data endpoint semantics still match the frozen design;
- SIP historical entitlement is available;
- credential source/type is exact, without exposing values;
- the two target roots are absent or match an explicitly reviewed fresh-state
  classification;
- the custody parent is local NTFS/non-reparse and supports the exact protected
  DACL;
- no ordinary development process has been granted holdout access;
- evidence/report destinations cannot receive holdout response bodies or OHLCV;
- the exact published historical-session authority for the full v1 interval has
  been separately reviewed and frozen, including its immutable identity/digest
  and timezone/session-date semantics;
- B2 preflight can reconcile the operator's configured calendar authority to
  that exact frozen identity without reading holdout OHLCV.

Until the historical-session authority is accepted, B2 preflight must BLOCK and
must not dispatch a real provider request or ACL mutation.

PASS means only READY_FOR_ONE_ARCH146_B2_ACQUISITION_ATTEMPT. It is not paper,
broker, live, holdout-evaluation or retry authority.

## B2 post-execution evidence

A successful one-shot acquisition must record at least:

- evidence schema `historical-research-custody-evidence/v1`;
- accepted B1 source HEAD/TREE;
- B2 checkpoint, attempt identity and terminal success state;
- exact canonical request descriptors excluding secret headers;
- ordered original per-page SHA256 vectors and counts for bars and corporate
  actions;
- normalized OPEN/HOLDOUT byte digests, sizes and row counts;
- first/last timestamps;
- complete corporate-action sidecar digest;
- OPEN and FINAL_HOLDOUT manifest IDs;
- dataset snapshot ID;
- physical partition fingerprints;
- full logical historical-data fingerprint;
- exact historical-session-authority identity/digest and reconciliation result;
- unchanged 146-A XNYS coverage result;
- final custody/open root identities and ACL classification;
- zero production/paper/broker/live effects.

After execution, independent ChatGPT evidence review must freeze a separate
`historical-research-custody-admission/v1` binding containing at least the
canonical custody-evidence SHA256, accepted B2 source HEAD/TREE, checkpoint,
attempt identity, snapshot ID and historical-session-authority identity. This
admission artifact is not produced or self-approved by the B2 custodian.

The report must not contain raw bars, raw corporate-action bodies, credentials or
secret-derived values.

## Failure / STOP matrix

The attempt stops without blind retry on:

- 401/403 authentication or entitlement failure;
- 429/rate-limit response;
- any 5xx or transport ambiguity after request dispatch;
- malformed/unexpected response shape;
- pagination token loop or page replay;
- wrong symbol/feed/adjustment/currency;
- calendar/session mismatch;
- corporate-action continuity ambiguity requiring policy review;
- destination already present unexpectedly;
- ACL/owner/reparse/volume mismatch;
- write/fsync/readback ambiguity;
- digest, manifest, fingerprint or snapshot mismatch;
- source drift or evidence leakage.

A consumed ambiguous attempt requires a later read-only reconciliation design.
It does not automatically authorize cleanup or retry.

## Acceptance boundary

B1 source acceptance authorizes no effects.
B2 success creates only the immutable research-data snapshot, protected
provenance/custody material and a not-yet-self-authorizing OPEN publication
package. It does not by itself authorize normal research consumption.

Normal research consumption requires independent acceptance of the exact B2
custody evidence and the additive successor
`verify_historical_research_open_publication` path. Neither B2 success nor that
OPEN admission authorizes Architecture 145 final-holdout admission, strategy
promotion, production deployment, paper trading, broker submission or live
trading.

Only after accepted B2 custody evidence/admission may the next product milestone
advance to Architecture 145-B results/campaign-bundle work against DEVELOPMENT +
WALK_FORWARD material, then the Research Results GUI and large strategy
campaigns.

## Implemented B1 verification surface

Focused source modules:

- `tests/experiments/test_historical_research_acquisition_custody.py`;
- unchanged `tests/experiments/test_historical_research_dataset.py`;
- affected `tests/runtime/checkpoint_runner/test_core.py`, `test_ci.py` and
  `test_source_authority.py`.

The kernel has no native bindings or real B2 dispatcher. Synthetic persistence
receipts and inspections test the contract and ordering, not actual Windows ACL,
NTFS/fsync, HTTP entitlement or credential-store behavior. Native B2 bindings
require a later reviewed source/host boundary before the one real attempt.

Public evidence carries frozen request descriptors, ordered page digests/counts,
complete non-price manifests/snapshot, operational source/attempt identities,
calendar identity/digest, exact roots/DACL and terminal state/effect ceilings.
Calendar digest material includes full coverage, exchange timezone, canonical
session dates and the supplied publication source digest. No arbitrary supplied
calendar becomes published authority without a source-owned accepted entry.

Exact clean FEATURE/PROSPECTIVE_DEVELOP admission and canonical FULL follow only
after an explicitly authorized atomic candidate commit and publication. Neither
local synthetic verification nor this document reports source acceptance.

## 146-B1-C1 — prepublication certification-inventory correction

Initial unpublished candidate a0d7050c52957abab292ce98d4d3a7265d9f4d63,
tree f6145307daec6c1765443bd819a69e6f046f2861, failed its local required
prepublication test gate: 867 passed, two failed. Both FEATURE and
PROSPECTIVE_DEVELOP authority passed, as did Ruff/diff checks; source identity
remained stable. No push or GitHub run occurred for that failed candidate.

Preserved report:

    F:\AI\temp\ai-trading-bot-checkpoints\arch146-b1-admission-d9448ee44a22443ebf77ebfb5493470f\arch132-r3n-prepublication-admission\source-gate-20261028T071014.640864Z\report.json

SHA256:

    41149073dcd83011e6e99aa194a192ebb9ad8c45b64dbda8d95be21ab3844d1c

Classification: bounded stale test-inventory expectations exercised and caught
by the required prepublication gate, not PREPUBLICATION_COVERAGE_DEFECT.
C1 adds the new supported acquisition test module to the exact current FULL
inventory/count expectation (209 FULL / 431 EXHAUSTIVE, with ROBINHOOD 117 and
LEGACY 222 unchanged), preserves the historical timing sample, and proves the
new module appeared exactly once in then-current six-lane FULL using fallback weight.
The required 122/49 baselines, certification implementation and lane policy do
not change. Preserve the original unpublished commit and report; require a new
normal corrective commit, complete admission on its exact clean source, and
one first publication only after PASS. No amend/rebase/force or CI rerun.

## 146-B1-C2 - prepublication coverage correction

Published B1-C1 source was HEAD
`2208b7e637671001b02deb56751dc7687a3cf36d`, TREE
`0b37449859b0bad78704f5324cdb19a2aa3d3475`. Its push-triggered Checkpoint
Source Gates #782 / run `40649744489` / attempt 1 is terminal FAILURE. Canonical
FULL reported 14,697 cases: 14,689 passed, 6 skipped, 2 failed and 0 errors.
The exact failures were:

1. `tests.review_paper.test_arch134_readonly_deployment_admission_diagnostic::test_diagnostic_current_authority_does_not_rebind_historical_entrypoints`
2. `tests.experiments.test_research_strategy_production_compatibility::test_arch143_inventory_overlay_exact_predecessor_and_blobs`

Classification: `PREPUBLICATION_COVERAGE_DEFECT`. Preserve #782 unchanged; do
not rerun or overwrite its evidence.

The bounded C2 correction reconstructs the historical R3M workflow input after
removing later current checkpoint registrations, including B1, while preserving
the predecessor predicate. Architecture-143 pin semantics are verified against
the immutable historical object catalog; current test bytes remain owned by the
current test/authority path. A path-triggered local admission bundle runs both
regression modules when the workflow, runner, certification, current-authority,
or affected test surfaces change. Ordinary source-only changes retain the
smaller existing bundle. C2 does not run canonical FULL locally and does not
change frozen historical pin values.

This corrective candidate requires focused tests, Ruff/diff checks, clean-candidate
FEATURE and PROSPECTIVE_DEVELOP admission, then one ordinary push and terminal
mapped GitHub CI before exact-source review. It grants no source acceptance or
integration. No B2 credential, network, filesystem, custody, ACL, holdout, host,
paper, broker or live effect occurred.

## 146-B1-C3 - static-toolchain/file-universe parity correction

Preserve #782 and #783 / run `40658848795` / attempt 1 unchanged. C2 source
HEAD `2ec59d6a8f409d469485815106c5087125b977be`, TREE
`17c2985af56076d9aef8ec4c1b5abe2d623a7e69` passed all canonical test cases:
14,700 total, 14,694 passed, 6 skipped, 0 failed/errors. Canonical Ruff check
passed; Ruff format failed on this document's preexisting non-UTF-8 byte.
The canonical FULL wall was 354.487 seconds, above the unchanged 300-second
hygiene ceiling. This remains an immutable timing observation, not authority
to change topology, timing maps, pins, weights, dependencies or test inventory.

Classification:
`PREPUBLICATION_COVERAGE_DEFECT / STATIC_TOOLCHAIN_FILE_UNIVERSE_PARITY`.
Local Ruff 0.15.21 and CI Ruff 0.17.3 came from the prior open dependency range;
their formatter file universes differed. C3 normalizes the single Windows-1252
0x97 heading byte to UTF-8 U+2014, preserving the prose, and freezes Ruff 0.17.3
for development, admission and every relevant workflow install. The current
certification owner validates dependency/install parity; the old pyproject pin
reconstructs its immutable historical object instead of pinning today's tools.
Local admission and canonical certification share exact version expectations and whole-root
non-mutating commands. Markdown remains in the canonical formatter universe.

Canonical static checks now precede certification children; version/static
failure persists evidence without launching pytest. Source identity, lane
topology, inventory, timeouts and result accounting remain in force. Admission
adds the affected certification result/source regressions to the C2 coherence
bundle. No canonical FULL runs locally.

C3 requires complete focused verification, combined static checks, exact clean
candidate FEATURE/PROSPECTIVE_DEVELOP admission, one atomic normal commit/push
and one terminal mapped CI result. If fresh canonical wall remains at or above
300 seconds, preserve it and STOP for ChatGPT timing review without an unchanged
rerun or automatic topology correction. Terminal-green C3 is required before
B-E implementation; publication additionally requires base acceptance/integration.
No source acceptance, integration or B2 credential/network/custody/ACL authority
is granted here. R3 remains parked and LIVE remains NO-GO.

## 146-B1-C4 — current FULL timing-capacity correction

C3 source HEAD `100d1cd0f759a7df1d31632c2f237621731017bd`, TREE
`060899aad7c9d68d2e992b139657af384a5405d4` is functionally green but not
certification/source accepted. #784 / run `40689830781` / attempt 1 failed solely
on the unchanged 300-second FULL hygiene ceiling. Preserve #782 / `40649744489`,
#783 / `40658848795` and #784 unchanged; never rerun them.

Classification: `CERTIFICATION_TOPOLOGY_CAPACITY_DEFECT / STALE_FULL_TIMING_AUTHORITY`.
The sole new current FULL timing authority is #784's immutable canonical JUnit:
209 selected modules, 14,722 cases, 14,716 passed, six skipped, zero failed/errors,
1,749,660 raw/canonical testcase milliseconds, no zero-duration modules. The
sorted compact JSON timing-map SHA256 is
`a3b23aab842af7bb042c848b58d8aa0f17704d40937b89d85a3e11c524935710`.

C4 freezes those 209 positive integer weights in source and changes only current
FULL placement to seven nonempty whole-module lanes, `broad-1` through `broad-7`.
The unchanged deterministic greedy algorithm models 29/29/30/30/30/31/30 modules
and 249953/249953/249950/249952/249952/249951/249949 ms. Six lanes would average
291.610 seconds and peak near 291.612 seconds before collection/process overhead.
The historical R3L 1,231,440-ms map remains immutable historical evidence only.
No runtime JUnit reads, adaptive history or lane pins are introduced.
The exact counts/order differ from the planning approximation; they follow
from the frozen map and existing algorithm, with the reviewed 249.953-second maximum.

ROBINHOOD stays four lanes and LEGACY/EXHAUSTIVE remain unchanged. C3 retains
exact Ruff 0.17.3 local/CI parity, shared whole-root `.` non-mutating commands,
static-before-pytest ordering and fail-closed toolchain/static behavior. The
hygiene threshold remains exactly 300 seconds; B1 acquisition/custody source is
unchanged. The native-MAC report applicability contract remains: optimizer-only
metrics are explicitly N/A, never fabricated numbers, and unavailable metrics
cannot participate in ranking/comparison.

Required local evidence: affected lane/profile/result/child/source and checkpoint
runner/current-authority tests, C2 coherence, C3 static-order/toolchain and B1
synthetic regressions; exact whole-root Ruff check/format and diff checks; then
fresh clean-candidate `ops.ps1 admit` in FEATURE and PROSPECTIVE_DEVELOP. Do not
run canonical FULL locally. Publish one normal atomic commit and ordinary push,
then wait for its mapped canonical CI. Terminal functionally green FULL with
wall <300 seconds permits ChatGPT exact-source acceptance review. Wall >=300
seconds is STOP for ChatGPT review; no automatic eight-lane correction or rerun.

B-E implementation stays gated on terminal-green B1; later publication requires
base acceptance/integration. No provider/credential/custody/holdout/ACL/campaign/
GUI/paper/broker/live effect is authorized. Architecture 134 R3 stays parked and
LIVE remains NO-GO.

## 146-B1-C5 — distributed canonical FULL execution

C5 starts from exact C4 HEAD `9088e0d7b8e128a3c79873ba741d52506c848436`,
TREE `6a653e9af267e4bd9e5fc745c27ac8655da2b12f`, direct parent
`100d1cd0f759a7df1d31632c2f237621731017bd`, in
`F:\AI\worktrees\ai-trading-bot-146b1-source` on
`feature/research-arch146-b-acquisition-custody-current`.

Preserve #782 / `40649744489`, #783 / `40658848795`, #784 / `40689830781`
and #785 / `40759967556` unchanged. #785 was the original push-triggered
attempt 1 on exact C4. Canonical FULL passed 14,724 cases: 14,718 passed,
six skipped, zero failures/errors; Ruff/static/source checks passed. Its only
failure was the unchanged 300-second hygiene ceiling: 372.412 seconds.

Classification:
`CERTIFICATION_EXECUTION_TOPOLOGY_CONTENTION_DEFECT / SHARED_RUNNER_OVERSUBSCRIPTION`.
#784's six shared-runner children summed to 1,749.660 testcase seconds over
364.084 wall seconds. #785's seven children summed to 2,272.331 testcase seconds
over 372.412 wall seconds, an approximately 29.87% aggregate increase with only
two additional cases. The observed #785 lane sums were 354.804/320.923/293.450/
342.906/305.131/308.133/346.984 seconds. These measure contention and do not
replace C4's #784 placement authority.

C5 retains all seven C4 lanes, the 1,749,660-ms map and digest
`a3b23aab842af7bb042c848b58d8aa0f17704d40937b89d85a3e11c524935710`,
counts 29/29/30/30/30/31/30, modeled totals
249953/249953/249950/249952/249952/249951/249949 ms, deterministic greedy
placement, no pins/adaptation and the 1000-ms fallback. It changes canonical
execution to seven isolated hosted Windows matrix jobs. Each exact-SHA job
reconstructs the complete current inventory/plan, executes exactly its assigned
one-based lane, verifies source before/after and records JUnit/counts/wall plus
unique artifact `canonical-certification-full-broad-N`.

The shared successful same-SHA source-static dependency proves whole-root Ruff
0.17.3 check/format and diff checks before any expensive lane. Each lane records
bounded inherited static evidence and independently checks the exact Ruff version.
Every lane must be functionally green and strictly below 300 seconds. Matrix
fail-fast is false and source-gates requires the correct canonical route.
ROBINHOOD's four-child topology, LEGACY/EXHAUSTIVE, inventories, required
baselines, dependencies and acquisition/custody behavior are unchanged.

Current reuse validates all seven unique lane job identities and IDs, every
functional/hygiene step, same original attempt-1 run and exact source identity,
plus source-static, active-tests and source-gates. Original job metadata is
retained; the frozen predecessor repository/workflow/SHA/tree/feature-branch
proof remains in force. No missing, duplicate, extra, malformed, failed,
timed-out, over-budget or attempt-2+ evidence permits reuse. Frozen R3M/R3N
literals and R3L history are not repinned.

Required local checks are focused runner/current-authority and C2/C3/C4/B1
regressions, whole-root Ruff 0.17.3 check/format, diff checks and fresh exact
clean-candidate FEATURE/PROSPECTIVE_DEVELOP admission. Canonical FULL is GitHub-
owned and must not run locally. Publish one normal atomic commit and ordinary
push, then wait for terminal CI. Any functional lane failure, isolated wall
>=300 seconds, incomplete/duplicated coverage or ambiguous source/reuse evidence
is STOP for ChatGPT review. Never rerun unchanged CI or add an eighth lane.

B-E remain gated on terminal-green B1 and exact ChatGPT acceptance/integration.
No provider/credential/custody/holdout/ACL/campaign/GUI/paper/broker/live effects
are authorized. Architecture 134 R3 remains parked and LIVE remains NO-GO.
The native-MAC applicability contract is unchanged: optimizer-only metrics are
explicitly N/A, never fabricated numeric placeholders, and cannot rank/compare.


## 146-B1-C6 — FULL detached-bootstrap native-output correction

C5 source HEAD `d6bc4f75179c3561b83a8910ae2b2f83aa51e496`, TREE
`2130bc00217fecb0e9d090e447199ab61bf28cff`, parent
`9088e0d7b8e128a3c79873ba741d52506c848436` produced immutable Checkpoint
Source Gates #786 / run `40766415660` / attempt 1 / FAILURE. Preserve it and
#782 / `40649744489`, #783 / `40658848795`, #784 / `40689830781` and
#785 / `40759967556` unchanged. No unchanged CI rerun is authorized.

Source-static and active-tests passed. Seven isolated FULL Windows jobs were
created, but every job stopped before Python/pytest at:

    $CurrentBranch = ([string](git branch --show-current)).Trim()
    You cannot call a method on a null-valued expression.

Exact-SHA checkout is intentionally detached. Under Windows PowerShell 5.1,
zero native stdout lines reach this expression as null; the cast does not make
that method call safe. Missing results.json, hygiene failure and no-files
artifact failure are downstream consequences of that primary defect.
Classification: `PREPUBLICATION_COVERAGE_DEFECT / FULL_POWERSHELL_NATIVE_EMPTY_STDOUT`.

C6 gives FULL one named source-owned PowerShell fragment in
`scripts/distributed_full.py`, used verbatim by the generated workflow and real
native regression. It captures an array of native stdout lines, checks native
exit status explicitly, maps zero lines to the exact empty detached identity,
casts/trims exactly one line, rejects multiple lines, and rejects a nonempty
attached branch. It uses no Out-String normalization. The predecessor owner
still reconstructs the historical workflow unchanged; ROBINHOOD retains its
attached-branch bootstrap. Python verify_source and its complete independent
HEAD/TREE/tracking/live-ref/clean-source/GitHub-context proofs are unchanged.

The required `tests/runtime/checkpoint_runner/test_ci.py` admission/source-gate
module executes real powershell.exe -NoProfile against an actual disposable Git
repository. It proves attached rejection, exact-commit detachment and actual
native empty stdout, reproduces the unsafe predecessor failure, verifies the
corrected fragment resolves exactly CurrentBranch == '', and rejects actual
native Git failure outside a repository. Only non-Windows hosts may skip;
missing powershell.exe on Windows is a failure. Workflow/generator mutation
checks reject weakened exit/cardinality/detached conditions. Infrastructure
admission selection explicitly covers the distributed-FULL generator and
workflow and includes this required native regression module; it executes no
canonical FULL locally.

C4 remains unchanged: seven broad-1 through broad-7 lanes, #784 timing authority,
1,749,660 raw/canonical ms, timing digest
`a3b23aab842af7bb042c848b58d8aa0f17704d40937b89d85a3e11c524935710`,
deterministic placement with no pins or runtime adaptation. C5 retains seven
isolated exact-SHA jobs, fail-fast false, source-static dependency, unique lane
artifacts, all-seven aggregate and exact original-attempt-1 feature-to-develop
reuse. ROBINHOOD, LEGACY and EXHAUSTIVE are unchanged; no broad-8 is authorized.

Require real native/focused C2/C3/C4/C5/B1 regressions, exact Ruff 0.17.3
whole-root check/format and diff checks before the one ordinary atomic candidate
commit. Run fresh exact clean-candidate FEATURE and PROSPECTIVE_DEVELOP admission
on that committed source before one ordinary push. Both contexts must PASS;
canonical FULL remains GitHub-owned. Terminal acceptance requires source-static,
active-tests, source-gates, all seven Python/pytest functional results, each
lane wall strictly <300s and every uniquely named artifact, original attempt 1,
on the unchanged final HEAD/TREE. Any red functional lane or wall >=300s is STOP
for ChatGPT review; preserve fresh evidence without a rerun or topology change.

No provider call, credential access, custody/holdout operation, ACL mutation,
scheduler/host operation, Architecture 145 campaign, GUI mutation, paper/broker
or live effect occurred. Architecture 134 R3 remains parked; LIVE remains NO-GO.
B-E remain gated until terminal-green B1 exact-source acceptance/integration.
The native-MAC applicability contract remains: optimizer-only metrics are N/A,
never fabricated numeric placeholders, and unavailable metrics cannot rank or
compare.


## B1/C1-C6 accepted closeout and pre-B2 successor

B1/C1-C6 closed and integrated at HEAD d2e9cbcb08c06eb050ee6d131ba3719d5c82ac42,
TREE 8fb76f4db9a2401392092e70cce03401488551bf. Feature #788 / 40770164255 /
attempt 1 is accepted SUCCESS. Develop #789 / 40771613241 / attempt 1 is SUCCESS
with exact feature-certification reuse. Preserve cancelled duplicate #787 /
40770149444 / attempt 1 and every earlier failed attempt. Pending language in
the historical attempt sections describes their original boundary, not current
milestone authority. The consolidated [pre-B2 source record](arch146-b-pre-b2-readiness.md)
owns accepted published sessions, two-date model reconciliation and native
adapter/preflight validation. B2 effects remain unauthorized.

## PM-PAR5-C1 — evidence-derived current FULL timing calibration

Classification: `PREPUBLICATION_COVERAGE_DEFECT / STALE_CURRENT_FULL_TIMING_MODEL`.
The prior prepublication gate did not exercise whether the current FULL weights
represented the archived workload. The independently reviewed PAR5 run showed
all 2,084 broad-6 tests passing with zero skips, failures or errors, but the
lane exceeded its strict 300-second hygiene limit at 316.171 seconds. The
accepted PAR3-C1 broad-6 wall was 213.077 seconds. The two new PAR5 modules did
not land in broad-6; its 32 retained modules' aggregate JUnit time rose from
195.120 to 286.716 seconds, while net changed-module work contributed 10.063
additional seconds. This supports stale model attribution and observed hosted
runtime variation; it does not establish an exclusively infrastructure-caused
failure.

The source runner blob was identical in the accepted baseline and PAR5:
`f3f0f997ab253f9d75281a2a1d890c7c8c56574a`. The accepted comparison is run
`46364709298`, attempt 1, success, source `49a4a2a585f1043abf252f35fba8f94cd5fe100e`,
tree `311e39209fab873282e66f5736aa76d6d8923ca4`, inventory SHA256
`c2691545c618fcd21086ae0ee801a7e609a92e95a619efd8554e513a1f930126`.
It executed 379 selected modules / 19,176 JUnit cases with 1,152.576 seconds
total module testcase time. PAR5 is run `46397122477`, attempt 1, failure,
source `18d9cc2c6adaa0a872a05105ea0ddf0cf89a1c45`, tree
`5ffa1dbe24c289f3714cf05f55b4719e43494c3e`, inventory SHA256
`a2e637d9895ccd9aa8673c51aad719cdbce3e81d9604dd6568edecbe4370fd1a`. It
executed 381 selected modules / 19,189 JUnit cases with 1,211.923 seconds
total module testcase time. All seven lane artifacts in each run reported the
same inventory and plan; each run's lane sets were complete, disjoint and
exactly-once. JUnit classnames resolved uniquely to executed module paths.
PAR5 broad-6 is retained only as timing observation evidence, not successful
certification evidence. Neither workflow was rerun.

Original archives and extraction are preserved in the fresh external evidence
directory `F:\AI\temp\pm-par5-c1-evidence-bce49927641740558afa86db82e9cb5a`.
Each archive SHA256 was checked against GitHub's artifact digest. The committed
fixture `tests/scripts/certification_runner/fixtures/full_timing_calibration_pm_par5_c1.json`
preserves both run identities, the full selected module lists and lane plans,
all per-module Decimal duration strings, artifact IDs, archive and payload
digests, lane outcomes, and the derived map. Fixture SHA256:
`c1712e6daabbe28fa05980e06ec7b43397bf0960d78c692867346078df3dfeb2`. The
focused regression pins this fixture digest as well as the archived run and
artifact identities. The exact archive manifest is:

| Run | Lane | Artifact ID | Archive SHA256 | Wall seconds | JUnit passed / cases (skipped) |
|---|---|---:|---|---:|---:|
| PAR3-C1 | broad-1 | 15352077029 | `8400a7576f97a8c52f54d90f182bd702e36c0e41ecb8f3be30c3011af97806b5` | 214.163 | 2910 / 2911 (1) |
| PAR3-C1 | broad-2 | 15352775067 | `0e017e8128fe558bf7d639691acd04194b83526e1f9fc67d2cd047a31fc38414` | 159.563 | 3132 / 3135 (3) |
| PAR3-C1 | broad-3 | 15352655277 | `a38a5e9142bd5139b46bed08c63e51c1892e021407dd2c7f4f038d7b2caae87e` | 176.348 | 2813 / 2813 (0) |
| PAR3-C1 | broad-4 | 15351777405 | `cca26ab5a8960dad0dfa5bc0c897d3e77d355ff1ab17984890474c93703b5174` | 141.323 | 3670 / 3670 (0) |
| PAR3-C1 | broad-5 | 15352211045 | `0a10f17133ed19ee89db0e7aebc69aca249b3e2bcc6f80b83d6eea700bdcebb9` | 140.983 | 1944 / 1949 (5) |
| PAR3-C1 | broad-6 | 15351304767 | `5effe9e2a0dae86560fd23b4517c2231c00506b527f8e59ccd1b544b08b90e61` | 213.077 | 2099 / 2100 (1) |
| PAR3-C1 | broad-7 | 15352121379 | `6885f0160ef1ab5e70898da89c7685e7eb618f2108028fb7b7d6b97271662541` | 216.829 | 2598 / 2598 (0) |
| PAR5 | broad-1 | 15368022216 | `45b0e561c828fb2636551aaa497040b0411711c313d5ceccd2718072cd2e50b1` | 162.325 | 2730 / 2732 (2) |
| PAR5 | broad-2 | 15368092335 | `384a806f32bf8a8994bd88517372b8d158fad444d993b7de14625f585cda8a9c` | 188.134 | 3012 / 3015 (3) |
| PAR5 | broad-3 | 15369051198 | `ece97b76c4111f610901501046c8f4816c3bc74243b7bf4151ebad86ebdc76ca` | 224.974 | 2517 / 2517 (0) |
| PAR5 | broad-4 | 15369450488 | `fa4270a565c48aa467e2579d0f612519c6dc6f1de058129de9fc2556c3ec5394` | 74.643 | 3940 / 3940 (0) |
| PAR5 | broad-5 | 15368291806 | `617b0585b6d003ae52b43f71899f3ee816f86f7d95caa2a3b7f4484ddc786051` | 140.839 | 2232 / 2237 (5) |
| PAR5 | broad-6 | 15368956400 | `c3c874e275aab938931110a5d8c92f6b2a3df8222addbad1b62b5cf6c11c9390` | 316.171 | 2084 / 2084 (0) |
| PAR5 | broad-7 | 15369655679 | `e48e4eba2a36eff8d1a8ebb74da19f9c81a0b96316f5e521b244a46b8f511eb0` | 209.060 | 2664 / 2664 (0) |

The current model owner remains `FULL_MODULE_TIMINGS_MS` and uses the existing
C4 deterministic longest-weight-first whole-module allocator. For each run,
exact Decimal JUnit testcase durations were summed by uniquely resolved module
path. Each current module's conservative observation is the larger per-run
sum; modules present only in PAR5 use that observation. The positive integer
weight is `max(1, ceil(seconds * 1000))`, independent of ambient float or
Decimal rounding. The 381 calibrated weights sum to 1,332,253 ms; their sorted
compact JSON map SHA256 is
`fbbb7f14183a707748b22040f17d9622d5007e93f92ca9ed71ff5b4aaa369a2`.
Replaying the existing balancer on the archived inventory reproduces diagnostic
lane totals 190322/190393/190322/190322/190322/190322/190250 ms (190.322,
190.393, 190.322, 190.322, 190.322, 190.322 and 190.250 seconds). These are
reproduction evidence, not permanent lane-total or cardinality pins.

The prior current model had 210 measured weights (the unchanged 209-entry C4
table plus the 155,059-ms Arch151 E1 weight) and 171 selected modules at the
1,000-ms fallback. Its total current-inventory estimate was 2,075,719 ms, with
deterministic modeled lane totals 295539/296532/296531/296532/296532/297530/296523
ms. The recalibrated maximum is 190,393 ms on this archived inventory. The
reduction corrects stale placement estimates; it does not promise hosted wall
time or rule out runtime variation. The C4 table remains exactly 209 entries,
1,749,660 ms and digest
`a3b23aab842af7bb042c848b58d8aa0f17704d40937b89d85a3e11c524935710`; it is
historical evidence only, not current calibration.

Evidence review also checked the two conspicuously underweighted modules:
`tests/experiments/test_filtered_trend_bundle.py` measured 62.139 seconds in
PAR3-C1 and 106.872 seconds in PAR5 while the old fallback was 1,000 ms;
`tests/runtime/checkpoint_runner/test_arch152_pm_par2.py` measured 9.679
seconds in PAR5 at the same fallback; and
`tests/experiments/test_arch150_g1_validation.py` measured 7.706 seconds in
PAR5 at that fallback. The two PAR5-only modules measured 246 ms and 1 ms.

Public implementation review was independently completed at
[`pytest-split` commit `19abca7cc357247632cf033e0f38314339a63fb3`](https://github.com/jerry-git/pytest-split/tree/19abca7cc357247632cf033e0f38314339a63fb3),
covering `src/pytest_split/algorithms.py`, `tests/test_algorithms.py` and
`LICENSE`. The repository is MIT licensed and uses deterministic
longest-duration-first assignment. The existing local balancer already uses
the relevant greedy pattern at whole-module granularity; no external code was
imported, no dependency was installed, and no framework replacement was
needed. The mandatory public implementation review rule is preserved.

Focused regressions bind the fixture to exact run/source/tree/attempt,
inventory, lane, artifact and payload identities; validate complete/disjoint
module accounting and exact Decimal totals; derive max-observation weights and
ceil-to-millisecond values; reject malformed, duplicate, missing or ambiguous
evidence; preserve the C4 historical table identity; and exercise deterministic
seven-lane placement, fallback admission, basename collision safety and the
modeled-work improvement. ROBINHOOD, LEGACY and EXHAUSTIVE semantics are
unchanged. No timing-specific lane pins or mutable current inventory counts or
modeled totals were added. The actual hosted strict 300-second wall gate
remains unchanged.

This is certification-only work. No local FULL, provider, credential,
acquisition, custody, scheduler, broker, account, production or live operation
occurred; the 17 canonical untracked artifacts were preserved. No develop
integration or unrelated Portfolio Manager/product change is part of this
checkpoint.
