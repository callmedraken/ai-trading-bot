# Architecture 152 PM-PAR5 SEC acquisition timing diagnostic

Date: 2026-11-30

Checkpoint source binding: `6c8e5bbb7080f5ad4e9975a6835f8b2d02105c6d`

Checkpoint tree: `20c239c7569c46db36f75c18579576a49645fc53`

## Scope and authority

This is an offline diagnostic of the existing source-authority and SEC document
acquisition path. It does not implement C4 or change production acquisition
behavior. The synthetic runner calls the public
`sec_source_is_currently_admitted` evaluator and the public
`acquire_sec_documents_synthetically` entry point. It never calls
`observe_sec_documents_once`, `dispatch_authorized_sec_document_acquisition`,
or a protected acquisition boundary. Every durable intent and response is
written beneath a new GUID directory in `F:\AI\temp`.

The measured implementation is imported from the verified persistent
`feature/robinhood-portfolio-manager-current` checkout at the exact source
binding above. The diagnostic script itself is executed by its explicit path in
the PM-PAR5 worktree. Each of three workers starts a fresh process with the
shared interpreter and `-B`; the worker proves module `__file__` locations and
the source checkout identity before and after measurement. In-process Python
bytecode writes are disabled. No source files, refs, or checkout state are
written.

The source checker performs local Git and actual FEATURE and
PROSPECTIVE_DEVELOP evaluator work. Only its exact `git ls-remote --refs
origin` calls are intercepted in memory and supplied explicit feature and
develop refs at the frozen SHA. All other Git subprocesses run normally. The
diagnostic does not contact GitHub or SEC.

## Timing model and cases

Each process records one cold pre-timer source-admission check, then two warm
in-process source-admission checks immediately after the synthetic evidence
store has durably written request intent 1 and request intent 2. Those two
post-intent checks are measurement hooks around the existing public evaluator;
the production fake mode itself intentionally does not recheck source authority.
The hook preserves the real durable-write-before-check order and reports its
cost separately. FEATURE and PROSPECTIVE_DEVELOP evaluator durations are
recorded individually.

Local stage durations use `time.perf_counter()` and the acquisition deadline
clock uses real `time.monotonic()` plus a separately accumulated virtual SEC
GET delay. The fake transport never sleeps. Its local call duration, simulated
external latency, parser/index verification, evidence-store custody writes, and
source evaluator stages are reported separately. This lets the main case show
the actual local evaluator cost without making fake response latency look like
measured machine time.

The primary case uses the exact public two-document synthetic acquisition
function, a typed immutable fake transport, a fictional CIK/accession, and an
isolated store root. It measures index parsing, response validation, request
intent, response receipt custody, manifest verification, and final attempt
custody. Result, plan, attempt UUID, request URL, response digest, intent, and
receipt identities are checked. Protected effect counters must stay zero.

If a post-intent evaluator rejects, the fake-only wrapper records the rejection
and the synthetic acquisition may continue because FAKE mode has no built-in
source recheck. Such a sample is explicitly marked invalid and omitted from the
successful-path aggregate. A deadline timeout is retained as a timeout sample;
the fixed three-worker schedule is never extended to replace an unfavorable
result. The worker accepts only the orchestrator-created GUID run manifest and
its exact create-once `process-01` through `process-03` directories under
`F:\AI\temp`.

A separate, explicitly **non-qualification** plumbing case omits all source
evaluator work and advances virtual GET latency by 9.9 seconds per request.
It answers only whether the unchanged two-request parser/custody path fits
within 30 seconds when transport accounts for 19.8 simulated seconds. Separate
fake-only malformed-index and 30.1-second deadline cases exercise rejection
and preserve their isolated synthetic evidence.

No case adjusts or overrides the existing 30-second shared deadline,
10-second request/socket cap, two GET maximum, zero-retry rule, or the 10-second
combined post-intent authority hygiene target.

## EdgarTools source and test review

Before selecting reuse, the public EdgarTools repository was inspected at the
exact proposed pin `31371d457ee4c95d9f397a07fa3fc60a3b7b4492`. No external code
was executed and no code was copied.

The pin is MIT licensed. Its `LICENSE.txt` requires the copyright and license
notice in copies or substantial portions. The package metadata declares Python
3.11+ and a broad dependency set including `httpx2`, `pandas`, `pyarrow`,
`lxml`, `rich`, `stamina`, and `orjson`. The project does not currently depend
on EdgarTools.

The source has useful local parsing entry points: `XBRL.from_directory` and
`XBRL.from_files` in `edgar/xbrl/xbrl.py`. The higher-level `XBRL.from_filing`
path handles attachment selection and includes a network fallback when an
instance is missing from local filing storage. The instance parser preserves
the lexical fact `value`, but its convenience `numeric_value` converts with
`float(value)`. The statement resolver matches roles and concepts using exact
names plus regular-expression patterns. Those semantics and the broad
dependency cost do not fit the current small, exact-decimal, no-network
acquisition boundary.

The inspected test surface includes parser tests with a network-marked filing
case, local fixture parsing, filing-backed fact tests, and standardization
unit tests documented as no-network. A fund-statement fixture test documents
about 16 seconds for one GBDC directory parse. These tests demonstrate useful
library behavior but are not a focused substitute for the existing exact
SEC-index, bounded-GET, custody, and source-authority contracts. Reuse was
therefore rejected for this checkpoint; adding the library or borrowing its
network-capable filing convenience path would not improve this diagnostic.

Exact source references:

- [MIT license at the pinned commit](https://github.com/dgunning/edgartools/blob/31371d457ee4c95d9f397a07fa3fc60a3b7b4492/LICENSE.txt)
- [Package metadata and dependencies](https://github.com/dgunning/edgartools/blob/31371d457ee4c95d9f397a07fa3fc60a3b7b4492/pyproject.toml)
- [XBRL file and filing entry points](https://github.com/dgunning/edgartools/blob/31371d457ee4c95d9f397a07fa3fc60a3b7b4492/edgar/xbrl/xbrl.py)
- [XBRL instance fact parser](https://github.com/dgunning/edgartools/blob/31371d457ee4c95d9f397a07fa3fc60a3b7b4492/edgar/xbrl/parsers/instance.py)
- [Statement resolver](https://github.com/dgunning/edgartools/blob/31371d457ee4c95d9f397a07fa3fc60a3b7b4492/edgar/xbrl/statement_resolver.py)
- [Parser tests](https://github.com/dgunning/edgartools/blob/31371d457ee4c95d9f397a07fa3fc60a3b7b4492/tests/xbrl/test_xbrl_parser.py)
- [Fact tests](https://github.com/dgunning/edgartools/blob/31371d457ee4c95d9f397a07fa3fc60a3b7b4492/tests/xbrl/test_xbrl_facts.py)
- [Fund statement tests](https://github.com/dgunning/edgartools/blob/31371d457ee4c95d9f397a07fa3fc60a3b7b4492/tests/xbrl/test_xbrl_fund_statements.py)
- [Standardization tests](https://github.com/dgunning/edgartools/blob/31371d457ee4c95d9f397a07fa3fc60a3b7b4492/tests/xbrl/test_standardization.py)

## Results

Measurement output is preserved as `worker.json` for each fresh process and a
consolidated `summary.json` in the run's GUID directory. The run directory is
reported by the CLI and captured below after execution.

Run directory: `F:\AI\temp\pm-par5-sec-timing-b49833b7-103f-4fc2-94c7-53e2b714c32a`

Summary: `summary.json`; per-process records: `process-01\worker.json` through
`process-03\worker.json`. All three workers completed from separate Python
processes. Before and after measurement, the persistent source checkout remained
clean at HEAD/tree `6c8e5bbb7080f5ad4e9975a6835f8b2d02105c6d` /
`20c239c7569c46db36f75c18579576a49645fc53`; local feature and develop refs
matched that SHA. Each worker's local source imports resolved from that exact
checkout, and its fake remote references were explicitly bound to the same SHA.
No live remote-ref lookup was made; these results bind only the frozen common
parent and do not claim timing evidence for a later feature-tip source.

SHA-256 evidence bindings:

- `summary.json`: `c5dc9b1484922ca3669a8ed6eed3193d057e639c151701d05ec6a866bab60f93`
- `process-01/worker.json`: `aae1356a33898204dc7b447a982c51c899fe441b4141b9c0d75e0bbf46b8d1bf`
- `process-02/worker.json`: `7b4b55a3987d5073fd93b7bccc331a310eec6a165363c105ec324f4f4bfc2ed7`
- `process-03/worker.json`: `ddadd80b5bb5c9e80c8efe7c47906f93a0d92860748b3628bc0406e5139d99da`

| Stage | Median seconds | Range seconds | Result |
| --- | ---: | ---: | --- |
| Cold pre-timer source-admission check | 31.351 | 31.338–32.348 | All passed |
| Cold FEATURE evaluator | 8.770 | 8.657–8.882 | All passed |
| Cold PROSPECTIVE_DEVELOP evaluator | 22.284 | 22.215–23.049 | All passed |
| Cold local Git/reference and wrapper remainder | 0.396 | 0.365–0.417 | Derived from source-check total minus both evaluator stages |
| Warm post-intent 1 source-admission check | 20.722 | 20.705–21.240 | All passed |
| Warm post-intent 1 FEATURE evaluator | 7.882 | 7.861–8.221 | All passed |
| Warm post-intent 1 PROSPECTIVE_DEVELOP evaluator | 12.473 | 12.458–12.618 | All passed |
| Warm post-intent 1 local Git/reference and wrapper remainder | 0.382 | 0.371–0.401 | Derived from source-check total minus both evaluator stages |
| Warm post-intent 2 source-admission check | 21.037 | 20.646–21.224 | All passed |
| Warm post-intent 2 FEATURE evaluator | 8.038 | 8.012–8.048 | All passed |
| Warm post-intent 2 PROSPECTIVE_DEVELOP evaluator | 12.641 | 12.202–12.820 | All passed |
| Warm post-intent 2 local Git/reference and wrapper remainder | 0.384 | 0.366–0.397 | Derived from source-check total minus both evaluator stages |
| Two post-intent checks combined per worker | 41.930 | 41.369–42.277 | Exceeded 30-second deadline |
| Main fake acquisition local elapsed | 41.984 | 41.425–42.372 | Timed out before fake GET 2 |
| Index verification/parser stage | 0.008 | 0.007–0.009 | Index accepted in the main case |
| No-evaluator, two-GET plumbing elapsed | 0.048 | 0.048–0.070 | 19.8 virtual seconds; both fake GETs completed |

Each main case passed the cold check and both post-intent FEATURE and
PROSPECTIVE_DEVELOP checks. It durably recorded two fake request intents, made
one fake GET, and stopped before fake GET 2 with
`PROVIDER_FAILED / TOTAL_TIME_LIMIT_REACHED_BEFORE_PROVIDER_CALL`. The second
source check itself consumed the remaining shared budget. All three results are
valid performance-only observations, classified `PERFORMANCE_TIMEOUT`, and
excluded only from the successful full-path aggregate. The summary's
`invalid_main_timing_samples: [1, 2, 3]` means no complete successful-path timing
was available; it does not mean the samples failed source identity, fixtures,
or custody checks. Plan, attempt, endpoint, intent, and first-response custody
identity checks passed; protected counters remained zero. The primary complete
path success count is zero.

Each process made six fake remote-reference lookups: two around each of the
cold and two post-intent source-admission checks. Each lookup returned only the
predeclared feature and develop SHAs; local Git identity, clean status, branch,
tree, and publication-range checks ran against the persistent checkout. The
reported local Git/reference remainder is derived from each measured source
gate duration after subtracting its measured FEATURE and PROSPECTIVE_DEVELOP
evaluator durations; it also includes the source wrapper's non-evaluator work.

The separate no-evaluator plumbing case completed two fake GETs at 9.9 virtual
seconds each under the unchanged 30-second shared deadline. This is an isolated
synthetic plumbing result, not a qualification that the source-authority path
fits. The malformed index was rejected as
`MANIFEST_REJECTED / INDEX_REQUIRED_TABLES_NOT_UNIQUE`. The 30.1-second fake
response was rejected with `TOTAL_TIME_LIMIT_EXCEEDED_AFTER_RESPONSE` after one
fake GET. These rejection cases ran three times each and retained separate
custody roots.

The comparison point is the accepted PAR4/C3 evidence: the warm post-intent
source-authority pair measured `12.962s` and `12.868s`, or `25.830s` combined.
The stated `10s` combined hygiene target was exceeded by `15.830s`; C3 was
therefore a performance NO-GO, and transport plus parsing/custody had not been
included in that source-authority subtotal. The frozen `30s` shared deadline
leaves only `4.170s` after that earlier authority subtotal for the two requests
and custody path.

The diagnostic binds baseline execution to the frozen current source at
`6c8e5bbb7080f5ad4e9975a6835f8b2d02105c6d`. It does not claim timings for a
changed production candidate: this workstream adds only diagnostic code, tests,
and this record, while evaluator/acquisition modules are imported from the
verified common checkpoint. Any timings therefore describe the baseline
implementation in this runtime and host state. They do not qualify a real SEC
read or establish external-provider latency.

## Interpretation and corrective proposal

The measured combined post-intent checks had a median of `41.930s`, which is
`16.100s` above the earlier C3 subtotal of `25.830s` and `31.930s` beyond the
existing `10s` combined hygiene target. The C3 record also reported a
`22.025s` pre-timer pair; these fresh-process cold checks had a `31.351s`
median. This is a material host/runtime timing difference on the exact same
frozen source, not evidence of a production-source regression: this checkpoint
changes no acquisition or evaluator implementation. The measurements are
preserved as-is, with all three main paths timing out. No successful full-path
measurement was obtained.

The machine had no explicit load telemetry captured with the run, so background
contention cannot be confirmed or ruled out. Each worker ran sequentially; the
process count and timing schedule were not changed in response to the results.

No numerical revision is justified. The two actual source checks alone exceeded
the full `30s` shared deadline before both fake requests completed. Raising the
deadline would conceal the authority bottleneck and leave the `10s` target
unsatisfied. Keep the `30s` shared deadline, `10s` socket cap, two-GET maximum,
zero retries, and the `10s` combined post-intent target.

The exact follow-up proposal for a separately scoped C4 is to profile the
source-owned FEATURE and PROSPECTIVE_DEVELOP evaluator internals, then assess
process-local reuse of repeated static authority work across the two post-intent
checks. Each boundary must still freshly prove exact HEAD/tree/branch/origin,
clean status, feature/develop references, and both evaluator contexts. Any
cache must be bound to exact Git and authority-input identity and invalidated
on source, registry, branch, or reference drift, with mutation regressions
proving no stale result can pass. Keep each original post-intent check boundary
and the two-request flow. C4 is not implemented or authorized here; do not
change numerical bounds without new evidence and architecture review.

## Focused verification

Focused verification passed:

- `python.exe -B -m pytest -q -p no:cacheprovider tests/portfolio_manager/test_sec_offline_timing.py` — 4 passed.
- `ruff check --no-cache` on the diagnostic module and its test — passed.
- `ruff format --check` on the diagnostic module and its test — passed.
- `git diff --check` — passed.

No full certification profile, real SEC provider, real GitHub reference lookup,
account, AI, or broker path is part of this diagnostic.
