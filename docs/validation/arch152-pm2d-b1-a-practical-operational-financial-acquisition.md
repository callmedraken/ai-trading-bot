# Architecture 152-PM2D-B1-A — Practical Operational Financial Acquisition Validation

**Validation boundary:** This record covers source-only normalization, synthetic
document acquisition/evidence, and B1 route admission. It does not authorize a
real SEC or Sharadar request, credentials, account reads, AI calls, brokerage
effects, production mutation, recommendations, or sealed Arch149 access.

## 1. Parent, route, and baseline

B1-A starts from integrated B1-N feature HEAD
89ea13bd32bca897cb0553d2457f66d17be543a0 / tree
892879f85b15956b5630eba145f0f7c26b2583e1. The mapped feature FULL run
46137665359 passed all seven lanes. Develop run 46139221971, attempt 1,
completed terminal SUCCESS and reported
DEVELOP_CERTIFICATION_REUSE=True REASON=exact_feature_certification;
test and certification jobs were skipped, so no duplicate FULL ran.

The existing checkpoint slug
arch152-pm2d-b1-sec-sharadar-bounded-qualification-source remains the single
B1 route. B1-A source and tests join its exact paths and mapped FULL profile.
The existing B1 fake-provider contract, B1-R single-document observer, and
B1-N 2018 parser API remain compatible. The real B1-A entry is not reachable
from startup, pytest, source admission, or CI.

The general prepublication admission selects the B1-owned test modules whenever
any path in the existing B1 source or test path tuples changes. The candidate's
checkpoint-runner change also selects the bounded infrastructure-coherence
bundle; the mapped B1 FULL remains GitHub-owned.

## 2. Acquisition-route review

The selected route is the accession index plus the SEC-generated extracted
instance. The original inline HTML document is recorded by exact filing-index
identity but is not fetched. The generated XML is not called the original
EX-101.INS artifact.

The bounded plan permits exactly two GETs: one index and one generated
instance. It limits the index to 1,000,000 bytes, the instance to 5,000,000
bytes, and both responses combined to 6,000,000 bytes. Socket operations have
a 10-second timeout cap; one shared 30-second `time.monotonic()` budget covers
both SEC requests, custody work after attempt reservation, both post-intent
authority rechecks, and index parsing. The budget is checked before dispatch
and after transport returns; body-read socket timeouts are capped at the lesser
of 10 seconds or remaining budget. The standard HTTPS transport does not
hard-cancel DNS resolution, TLS/setup/header processing, or kernel/runtime
scheduling, so slow header processing may exceed 30 seconds until control
returns; the exhausted budget then prevents another dispatch. The plan requests
identity encoding, connects directly to the exact SEC HTTPS host, does not
follow redirects or use proxies, and does not retry. Custody is rooted at
`F:\AI\temp\pm2d-b1-a-sec-documents\<canonical-attempt-id>`. The plan is exact
to issuer CIK, original accession, filing form and dates, both document rows,
URLs, indexed XML size, source identity, User-Agent, and external custody root.
The production transport is isolated in a separate manually invoked module;
synthetic tests use fake transport only.

Official namespace metadata was reviewed from Section 4 of the FASB
[2025 technical guide](https://xbrl.fasb.org/resources/annualrelease/2025/GAAP_Financial_Reporting_Taxonomy_and_Data_Quality_Committee_Rules_Taxonomy_Technical_Guide.pdf)
and
[2026 technical guide](https://xbrl.fasb.org/resources/annualrelease/2026/GAAP_Financial_Reporting_Taxonomy_and_Data_Quality_Committee_Rules_Taxonomy_Technical_Guide.pdf).
No taxonomy package, schema package, filing instance, or other filing payload
was downloaded to add support for these namespaces.

The route decision reviewed the official
[SEC operating-company taxonomy listing](https://www.sec.gov/data-research/structured-data/taxonomies-schemas/standard-taxonomies/operating-companies),
[SEC XBRL APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces),
[SEC Inline XBRL material](https://www.sec.gov/data-research/structured-data/inline-xbrl),
[SEC Fair Access FAQ](https://www.sec.gov/about/webmaster-frequently-asked-questions),
and [August 2026 EDGAR XBRL Guide](https://www.sec.gov/files/edgar/filer-information/specifications/xbrl-guide-2026-08-14.pdf).
The pinned
[EdgarTools source](https://github.com/dgunning/edgartools/tree/31371d457ee4c95d9f397a07fa3fc60a3b7b4492)
and [Arelle source](https://github.com/Arelle/Arelle/tree/1a82e9731e70bdb3cb9721a5e6ad812507f470e4)
were reviewed. Neither library was installed and no dependency was added.

## 3. Namespace and normalization scope

Supported namespace constants are the preserved
http://fasb.org/us-gaap/2018-01-31 and exact modern URIs
http://fasb.org/us-gaap/2025 and http://fasb.org/us-gaap/2026. The historical
2018 definition tuple and namespace-default lookup remain unchanged.

Modern mappings are explicitly enumerated for revenue including/excluding
assessed tax, OperatingIncomeLoss, generic NetIncomeLoss, diluted EPS, operating
cash flow, PPE-specific payments, productive-asset payments, cash and
equivalents, assets, liabilities, equity, current/noncurrent long-term debt, and
current/noncurrent finance-lease obligations. The two assessed-tax concepts and
two investment/capex concepts remain separate. LongTermDebt and legacy
capital-lease aggregates are unavailable in modern namespaces. No
attributable-common net income or aggregate/total debt mapping is added.

The extractor preserves source QName, context ID, exact duration/instant dates,
dimensions, unit, signed Decimal value, decimals, precision, accession,
document name, digest, and CIK. The expected-namespace input binds exact document
verification. Unsupported facts retain a typed reason and do not erase valid
unrelated facts. A single field/grain observed from both mapped modern versions
is ambiguous unless the caller binds one exact expected namespace.

The evidence request preserves exact annual duration, discrete-quarter duration,
cumulative YTD duration, and instant grain. It never quarterizes or derives TTM.
Native extracted XML scalar values are not multiplied by inline scale or
transformed using inline sign metadata. The parser applies no fallback tag,
unit, context, zero, or precision inference.

## 4. Proposed first real acquisition plan — not executable here

The selected metadata candidate is Apple Inc., CIK 0000320193, original annual
10-K accession 0000320193-26-000026, filed 2026-11-03, period end 2026-09-26.
The index acceptance display is 2026-11-03 08:05:15; that filing metadata does
not establish public availability of the exact source version.
Its [official accession index](https://www.sec.gov/Archives/edgar/data/320193/000032019326000026/0000320193-26-000026-index.htm)
lists aapl-20260926.htm as original inline HTML at sequence 1 and the distinct
SEC-generated aapl-20260926_htm.xml at sequence 109 with indexed size
1,629,539 bytes. The proposed generated-instance request URL is
https://www.sec.gov/Archives/edgar/data/320193/000032019326000026/aapl-20260926_htm.xml.

The endpoint pair, filing identity, and request bounds can be reviewed from
the official index metadata together with separately established source and
effect authority. That review would authorize only the two exact acquisition
requests; it would not admit any financial fact. Expected taxonomy is 2026,
contingent on exact QName verification from the acquired bytes. Candidate
fields for later review are the exact
RevenueFromContractWithCustomerExcludingAssessedTax concept, OperatingIncomeLoss,
generic NetIncomeLoss, EarningsPerShareDiluted,
NetCashProvidedByUsedInOperatingActivities,
PaymentsToAcquirePropertyPlantAndEquipment,
CashAndCashEquivalentsAtCarryingValue, Assets, Liabilities, and
StockholdersEquity. The plan has no IncludingAssessedTax fallback. No real
payload was inspected. The index does not establish the instance's actual fact
QNames, contexts, duration starts, dimensions, or accounting basis.

If those exact requests are later separately authorized, the acquired generated
XML would first be preserved and verified. Namespace, period starts, contexts,
dimensions, units, and fact fingerprints would then be reviewed offline from
that same verified XML header and its facts. That bounded discovery step would
make zero additional requests and use no fallback document or source. Individual
fact admission remains separate and requires exact post-custody review of those
values, along with an independent issuer-to-security/share-class mapping and
membership checks. The acquisition review and its source/effect authority do
not admit any fact. The real observation was not executed; provider,
credentials, accounts, AI, broker, orders, production, and sealed-data counters
remain zero for this source checkpoint.
The independent issuer-to-security/share-class mapping remains unqualified;
Apple's [investor-relations FAQ](https://investor.apple.com/investor-relations/faq/default.aspx)
is only a candidate symbol-corroboration source. No PM2C membership is admitted.

## 5. Focused verification and publication

The initial focused B1, B1-R, B1-N, PM2C, and route-ownership bundle passed
**229 tests**. The evidence fixtures re-opened and re-parsed synthetic custody
bytes before snapshot admission. The synthetic annual 10-K case admitted three
fields—excluding-assessed-tax revenue, operating income, and total assets—into
one exact snapshot. The synthetic direct 10-Q case admitted discrete-quarter
revenue, cumulative-YTD operating income, and instant assets with their exact
context dates and grain. Additional tests reject early cutoffs, invalid
membership, altered bytes, forged fact fingerprints, incomplete review
records, and attempts to relabel fake acquisition as operational evidence.

The synthetic cases establish parser-to-PM2C behavior only. They have no
historical public-availability witness or independently qualified issuer-to-
security/share-class identity. Test trust anchors authenticate the exact local
record bytes used in fixtures; they do not qualify real owner keys, SEC source
admission, a live effect authorization, or production custody. No SEC request,
credential/account read, AI request, broker/order effect, production mutation,
or sealed-data access occurred.

The checkpoint ownership and route tests passed, including the synthetic
reachability regression that rejects the authorized dispatcher from
application/source-admission code, pytest, and workflow CI while permitting its
definition in the acquisition module and its import only in the manual real
module. Affected Ruff check/format and `git diff --check` passed. No local FULL
was run. The mapped GitHub FULL remains the canonical broad certification, and
develop exact-source reuse prevents duplicate broad certification; do not
integrate develop in this checkpoint.

### B1-A-C1 prepublication coverage correction

The B1-A candidate was published as parent HEAD
c76b5898625b3dacc3845bee75c25cad065f42fb / tree
229d869eaa613038cf2b36d69c7a1305d519445a. Its mapped feature run
46172679185, attempt 1, is preserved as terminal failure: active tests had
1,325 passed and one failed; broad-1 through broad-6 passed; broad-7 had
2,776 passed and one failed. The only failing test was
`test_real_source_gate_can_require_exact_integrated_develop[True]`: the test's
production guard compared the physical checkout to a fixed F: worktree path,
so hosted CI on D: returned before exercising the mocked Git and authority
behavior. The original `[False]` parameter also passed at this early guard,
before `ls-remote`; it did not exercise the intended mismatched-develop path.
The fixture also lacked a separate regression for rejecting an unexpected
worktree before Git or authority dispatch. The earlier local prepublication
admission itself passed, but its report at
`F:\AI\temp\pm2d-b1-a-admit-90f4db8d6a0a45bc89807d6dfbb0f5bf\arch132-r3n-prepublication-admission\source-gate-20261128T174323.513327Z\report.json`
recorded 68 executed modules but omitted
`tests/portfolio_manager/test_sec_document_acquisition.py` and
`tests/portfolio_manager/test_sec_document_evidence.py` from pytest selection
and executed-test evidence. The selector had included the base admission,
infrastructure-coherence, and Arch147 prototype tests, but not the B1-owned
test paths. This is a `PREPUBLICATION_COVERAGE_DEFECT`; the passing admission
report and terminal-red CI run remain preserved.

B1-A-C1 is limited to making the fixture derive its expected root from the
loaded module path while retaining an explicit unexpected-worktree rejection,
and routing B1-owned tests into prepublication selection when an existing B1
source or test path changes. Exact admission must show the B1 modules and the
two integrated-develop parameter cases plus unexpected-worktree regression in
the actual pytest invocation and JUnit evidence. No production acquisition
behavior changes, and no local FULL or real provider request is part of C1.

After publication, report the exact commit, FEATURE and
PROSPECTIVE_DEVELOP admission results, pushed paths, remote identity, and
terminal mapped CI run in the handoff. The source commit cannot contain its own
resulting commit, admission, or CI identifiers. No real SEC request is
authorized by this source checkpoint.

### C1 accepted certification and separate source review

C1 is accepted at HEAD `17ee3388d109bb68d474f18bc2e3158fdb8734a4` / tree
`2caf59d1756029e2229fa9de0e8881deec7b1d92`. Mapped feature FULL run
`46188194247`, attempt 1, completed terminal SUCCESS across broad-1 through
broad-7. This certifies C1's portable hosted-checkout fixture,
unexpected-worktree regression, and B1-owned prepublication selection. The
original C1 parent and failed run remain immutable.

That certification is separate from the production-source review. The manual
transport's body loop attempted `settimeout` after the final successful
Content-Length read closed the response socket. Python 3.14.3 reproduced the
closed-descriptor `OSError` with an isolated socket pair. The synthetic index
fixture also used standalone CIK/Form label-value divs rather than the public
filing-header and filer-identity structure. These findings withheld B1-A source
acceptance and motivated C2.

### C2 real HTTP completion and SEC index compatibility correction

C2 keeps C1 as the exact parent and factors the bounded HTTPResponse reader
into the existing inert `sec_document_acquisition.py` module. The manual
transport and tests use the same reader. Its completion check now recognizes
exhausted Content-Length, fully consumed chunked framing, or EOF for a
close-delimited response before making another socket call. It retains exact
body bytes, declared-length validation, byte limits, partial-response counts,
timeout/deadline failures, and the response receipt timestamp. Premature EOF,
malformed chunk framing, timeouts, and exhausted deadlines remain failures.

The lifecycle regression first failed against the extracted pre-correction
loop: the test observed two `settimeout` calls, and the second raised
`OSError` on the closed socket after the body `abc` had been read. After the
completion correction, the targeted response-lifecycle and index-parser tests
passed. The complete B1 acquisition test module passed **43 tests**. The
document-evidence and financial-evidence modules passed **30 tests**. The B1
route/static-manual-boundary tests passed **2 tests**, and the affected source
authority ownership tests passed **9 tests**. No local FULL was run.

The index fixture now mirrors the public implementation example's
`div#formName` header and `companyName` filer span with a `Central Index Key`
link. Verification takes form only from the filing header and CIK only from
the filer identity; it rejects absent, mismatched, duplicated, and conflicting
metadata while keeping exact document-row and archive-path checks. The public
reference is the pinned [fixture](https://github.com/fairquery/edgar-company-facts-filings/blob/8b0b979dada1885881e6028e47d58a715d2c0e52/mcp/scripts/smoke-test.mjs)
and [parser](https://github.com/fairquery/edgar-company-facts-filings/blob/8b0b979dada1885881e6028e47d58a715d2c0e52/mcp/src/filing-index.ts).
The exact proposed Apple index HTML was not retrieved, and its XML was not
downloaded. Exact-page and payload-level compatibility are therefore not
claimed.

C2 has not invoked the manual real-observation entrypoint, reserved an attempt,
or contacted SEC/Sharadar. All provider, acquisition, canonical-attempt,
account, AI, brokerage, scheduler, production, and sealed-data effect counters
remain zero.

C2 was published at HEAD `82a6bb64973c2b48475365eabbf069bad3bed98c` / tree
`2b1cffc7fc2c225354229943b4a8ac586cdbae60`, directly from C1. Exact-source
admission passed FEATURE and PROSPECTIVE_DEVELOP with `IDENTITY_STABLE=True`;
its selected JUnit evidence includes both B1 document modules, all 11 response
lifecycle cases, the filing-index compatibility cases, and the integrated-
develop positive/negative plus unexpected-worktree authority cases. The
admission run recorded **3,023 passed, 1 skipped**. A combined focused run of
the acquisition/evidence/financial-evidence modules and affected ownership and
authority tests recorded **147 passed**. Whole-repository Ruff check, Ruff
format check, and `git diff --check` passed.

Mapped GitHub FULL run `46198325718`, attempt 1, is terminal SUCCESS on the
exact source commit. `source-static`, `active-tests`, `source-gates`, and all
seven lanes (`broad-1` through `broad-7`) passed. Local FULL was not run.

The additional no-effect source-authority diagnostic called
`sec_source_is_currently_admitted` twice against the exact published HEAD in
non-integrated feature-source mode, which runs the current FEATURE and
PROSPECTIVE_DEVELOP evaluators while allowing the feature branch to remain
separate from `develop`. Both calls passed and took **155.128 seconds** and
**135.354 seconds**, respectively (**290.482 seconds** total). That is not
practically compatible with the fixed 30-second shared dispatch/body budget;
the two checks alone exceed it by **260.482 seconds**, before provider work.
The actual `require_integrated_develop=True` production guard was not opened,
and remains closed because the feature is not integrated. No authorization
check was bypassed and the 30-second budget was not changed. At the C2
handoff, B1-A real acquisition readiness remained withheld pending a separate
reviewed solution to source-authority evaluation time; the C3 result follows.

## PM2D-B1-A-C3 — source-authority performance and contract audit

### Exact base and profiling method

C3 uses the C2 feature parent HEAD
`82a6bb64973c2b48475365eabbf069bad3bed98c` / tree
`2b1cffc7fc2c225354229943b4a8ac586cdbae60`. The current integrated `develop`
identity remains HEAD `89ea13bd32bca897cb0553d2457f66d17be543a0` / tree
`892879f85b15956b5630eba145f0f7c26b2583e1`, with acceptance run
`46139221971`. C3 does not integrate the feature.

The pre-optimization C2 timing baseline is the exact-source no-effect pair
above: FEATURE `155.128s`, PROSPECTIVE_DEVELOP `135.354s`, combined `290.482s`.
The earlier 95-callback cProfile recorded 364,327,577 function calls and
228.727 profiled seconds. It attributed 97.233s cumulative to 3,576
`ast.parse` calls, 86.211s to 24,921,975 `ast.walk` calls, and 14.166s to
5,105 `ast.dump` calls; the callback path also spawned 95 individual
historical-blob Git reads. The profile identified repeated Arch133/134
historical AST verification and repeated walks of the same test-ownership
scope as the main costs. These cProfile totals include profiler overhead and
are not wall-clock acceptance figures.

A follow-up cProfile covered the full direct common + FEATURE + prospective
callback workload with the AST-match session and historical-blob batch
contexts active. It recorded 95,476,394 calls in 42.732 profiled seconds, with
zero callback failures, 95 distinct callback-cache entries, and 140 AST-match
cache entries. Its inclusive totals (which overlap and must not be added) were:
current common authority 12.886s; `ownership_failures` 11.743s;
historical test ownership 9.484s; `ast_matches` 635 calls / 9.788s;
historical symbol digests 23 calls / 9.360s; `ast.parse` 1,183 calls / 8.986s;
`ast.walk` 3,359,495 yielded nodes / 10.535s; `ast.dump` 5,779 calls / 4.340s;
and the R3 successor callback 6.970s. Registry/certification work was small:
`discover_inventory` 5 calls / 0.279s, `select_inventory` 6 / 0.159s,
`build_lanes` 4 / 0.080s, `validate_classification` 9 / 0.001s, and
`validate_partitions` 20 / 0.001s. The B1 callback took 0.962s profiled.
Historical blob verification made 105 `historical_blob` calls / 0.206s;
`subprocess.run` had 7 calls / 0.249s, including Git source-binding lookups.
Remote `ls-remote` was not part of this direct evaluator profile. The D1S4
graph validator remains exact and unchanged because its historical AST pin
rejects edits to that function. Profiler totals are diagnostic, include
profiler overhead, and are not wall-clock acceptance figures. The direct
cold/warm timings below remain the local timing evidence.

The final direct paired candidate workload, with no provider or protected
effects, returned zero authority failures and unchanged Git HEAD/tree/
branch/porcelain before and after. The worktree contained the C3 changes, so
this direct instrumentation does not claim clean-source admission. It called
current common authority once per pair; evaluated 95 distinct checkpoint
authority callbacks, reusing the FEATURE-selected B1 callback in the
prospective set; retained 95 callback results and 140 exact AST-match entries
in the bounded session. No remote-ref lookup was included in this direct
measurement.

| Component | Cold pair | Warm pair | Notes |
|---|---:|---:|---|
| Shared current authority | 4.808s | 4.446s | One call per paired session |
| FEATURE checkpoint | 0.773s | 0.766s | B1 callback result is reused in the prospective set |
| PROSPECTIVE_DEVELOP callbacks | 16.357s | 7.744s | 95 required checkpoint results; one is already in the session |
| Combined static workload | 21.946s | 12.957s | Cold and warm pairs ran in the same process |
| Failures | 0 | 0 | All required callback checks returned no failures |

The per-pair values above are not the two-post-intent total. In the real
acquisition flow, the timer starts after attempt reservation; one current
source check runs before it, followed by one FEATURE/PROSPECTIVE_DEVELOP pair
after each durable request intent. A third no-effect evaluator run measured
that shape without creating intents or dispatching requests:

| Evaluator run | Shared current authority | FEATURE | PROSPECTIVE_DEVELOP | Pair total |
|---|---:|---:|---:|---:|
| Pre-timer cold warmup | 4.943s | 0.770s | 16.305s | 22.025s |
| Post-intent check 1 | 4.588s | 0.751s | 7.623s | 12.962s |
| Post-intent check 2 | 4.496s | 0.759s | 7.613s | 12.868s |
| Two post-intent checks | — | — | — | 25.830s |

Every pair had zero authority failures, 95 callback results, and 140 exact
AST-match entries. The direct measurement omitted the outer local Git/remote
reference checks, so the timed pair sum leaves at most `4.170s` of the frozen
30-second budget before those checks, transport, parsing, and custody. It
misses the 10-second combined post-intent target by `15.830s`; real acquisition
readiness is NO-GO. The direct timing harness is not a substitute for the
canonical clean-candidate FEATURE and PROSPECTIVE_DEVELOP admission or its
selected-test evidence; those exact results are reported in the implementation
handoff because they post-date the source commit.

### Optimization and authority semantics

The implementation shares context-independent current failures and equivalent
checkpoint callbacks over one invocation-scoped session. The session is bound
to exact Git identity and runtime authority/registry bindings, invalidates on
source or authority-input drift, and has no cross-invocation PASS cache. Exact
AST match results are keyed by node and expected immutable identity. Current
source parses, node traversals and canonical dumps are bounded and content or
node keyed. Immutable historical blobs are read through a lazy batched Git
object stream, SHA-1 verified against their object IDs, and retained only in a
bounded object cache. The historical test-ownership analyzer walks each scope
once per fixed-point analysis. FEATURE and PROSPECTIVE_DEVELOP checkpoint sets,
immutable history, D1S4 protected graph ownership, production integrated-
develop checks, and CI routing remain in force.

The focused authority/selection/SEC acquisition and evidence bundle passed
**151 tests** after restoring the exact D1S4 AST body. Targeted Ruff lint,
Ruff format, and `git diff --check` are the publication checks; no local FULL
was run. This profiling record does not authorize an attempt reservation,
source effect, provider call, account read, AI request, brokerage effect, or
sealed Arch149 access.

### Superseded-contract audit

| Surface | Disposition | Replacement coverage or rationale |
|---|---|---|
| `tests/runtime/checkpoint_runner/test_source_authority.py` | UPDATE | Adds paired-session result equivalence, shared callback reuse, source and registry drift rejection, exact AST cache invalidation, and batched historical blob identity coverage. Existing required-set, deterministic failure and routing checks remain. |
| `tests/portfolio_manager/test_sec_document_acquisition.py` | UPDATE | Its source-gate fake now accepts and verifies the same session passed across FEATURE and PROSPECTIVE_DEVELOP. Existing C1 worktree portability/selection and C2 HTTP/index regressions remain selected. |
| Other `evaluate_source_authority` callers (`qualification_attempt.py`, Arch147 P5B/P6) | RETAIN | The optional session preserves their existing no-session call contract. These are separate PM2A/runtime boundaries and were not modified or invoked. Admission exposed stale evaluator mocks in three current test modules; C3-C1 updates those fixtures below. |
| `tests/portfolio_manager/test_sec_document_evidence.py` and `test_sec_financial_evidence.py` | RETAIN | Continue to cover current fact/evidence binding, exact bytes, context/grain, membership, receipt and fail-closed evidence behavior; no relevant contract was superseded. |
| SEC accession-index legacy label/value rejection fixtures | RETAIN | They ensure deprecated metadata shapes do not become authority; the accepted C2 filing-header/filer-identity fixture remains the positive current contract. |
| HTTP response completion, timeout, partial-byte, chunked/EOF and no-retry cases | RETAIN | They protect C2's completion and custody semantics; no response-loop contract changed in C3. |
| C1 hosted-worktree, unexpected-worktree, integrated-develop and B1 prepublication test-selection cases | RETAIN | They guard portability, fail-closed source identity, correct route/test selection, and actual B1 test inclusion. |
| `docs/PROJECT_STATUS.md` | UPDATE | Replaces C2 as the current milestone with C3's measured result, explicit timing failure, no-readiness state, and next design-review step; records C3-C1 correction and pending gates while preserving C1/C2 identities as historical chronology. |
| `docs/AI_TRADING_BOT_HANDOFF.md` | UPDATE | Replaces the stale C2 next-step instruction with the C3 candidate status, cold/warm timings and current separate-review requirement; records C3-C1 focused results and pending publication gates. |
| `docs/architecture/152-pm2d-b1-a-practical-operational-financial-acquisition.md` | UPDATE | Marks the C2 performance-review instruction historical and records C3's optimization boundary, failed target and unaccepted alternative design proposal. |
| `docs/validation/arch152-pm2d-b1-a-practical-operational-financial-acquisition.md` | UPDATE | Adds C3 profiling evidence and this explicit test/document disposition table while preserving failed-run, C1/C2, source-pin and certification chronology. |
| `docs/architecture/152-pm2d-b1-a-practical-operational-financial-acquisition.md` current route note | UPDATE | Records the exact local remote-feature-base..candidate range, hosted event before..after range, existing source-static artifact proof for post-publication reuse, and unchanged timing/authorization boundary. |
| `docs/AI_DEVELOPMENT_WORKFLOW.md` current first-push and certification guidance | RETAIN | It covers zero-before bootstrap and general source-gate ownership; it does not prescribe latest-commit routing for this existing shared feature branch. |
| Historical B1/C1/C2 source pins and accepted predecessor workflow/source assertions | HISTORICAL | Preserve exact predecessor semantics and chronology; current route behavior is projected through current-owned helpers without repinning those objects. |
| C1/C2 accepted source identities, failed runs, mapped FULL evidence, and frozen predecessor contracts | HISTORICAL | Preserved as immutable chronology; C3 does not repin or rewrite them. |

### Expanded C3-C1 publication-routing audit

| Surface | Disposition | Replacement coverage or rationale |
|---|---|---|
| Previous B1 hosted selector based on `HEAD^..HEAD` and branch-only PM1 selection | UPDATE | Current route uses the verified full push `before..after` range; local FEATURE uses live origin-feature base..candidate. A real temporary Git repository regression proves a two-commit B1-plus-later-fixture range selects B1 while the last commit alone selects PM1. |
| `tests/runtime/checkpoint_runner/test_core.py` publication-range/artifact cases | UPDATE | Covers actual temporary Git ranges for one-commit B1, one-commit PM1, and multi-commit B1; NUL-safe no-renames paths, source drift, immutable object reconstruction after checkout advances, report/artifact provenance, run-attempt binding, tampering, corrupt archives, and fail-closed mismatch. |
| `tests/runtime/checkpoint_runner/test_ci.py` hosted route and workflow cases | UPDATE | Covers local/hosted parity, classifier/report agreement, full-route fallback on missing or altered evidence, current workflow projection, and public distributed reuse for B1/PM1. |
| `tests/runtime/checkpoint_runner/test_ci.py` generic temporary-repository cases under GitHub Actions | UPDATE | Mapped run `46233606093` exposed inherited `GITHUB_REF_NAME` causing 11 generic tests to take the hosted B1 path; C3-C1-C1 clears it per test and adds a simulated-hosted-environment regression while the hosted B1 case sets its exact branch explicitly. Classified `PREPUBLICATION_COVERAGE_DEFECT`; terminal red evidence remains immutable. |
| `tests/runtime/checkpoint_runner/test_source_authority.py` | UPDATE | Covers FEATURE range derivation, identical supplied-path versus verified-record requirements, context-preserving PROSPECTIVE_DEVELOP behavior, and fail-closed source/range drift without changing required authority sets. |
| `tests/runtime/checkpoint_runner/helpers.py` predecessor workflow projection | UPDATE | Removes only the exact current range-backed selector before testing unchanged historical workflow topology. The frozen predecessor predicate and its source pins remain intact. |
| `tests/runtime/checkpoint_runner/test_develop_reuse_successor.py` | UPDATE | Verifies post-publication B1 route reconstruction from the exact source-static artifact and rejects missing proof. |
| `tests/portfolio_manager/test_sec_native_observation.py` and `test_sec_document_acquisition.py` | UPDATE | Preserve session/source-drift regressions and require the admission-bound range during runtime FEATURE revalidation; no effect grant, plan, expiry, intent, transport, or timer semantics changed. |
| `tests/review_paper/test_arch134_readonly_deployment_admission_diagnostic.py` | UPDATE | Keeps current-authority and historical-entrypoint checks while projecting the new selector through a current-owned adapter. |
| `.github/workflows/checkpoint-source-gates.yml` | UPDATE | B1 push routing consumes the exact source-static classification report and selects the existing FULL route from its verified full range; other event/branch behavior and the seven FULL lanes remain. |
| `docs/PROJECT_STATUS.md` and `docs/AI_TRADING_BOT_HANDOFF.md` | UPDATE | Replace the fixture-only C3-C1 description with the bounded route correction, while retaining 25.830s as a measured target miss and real-acquisition NO-GO. |
| `docs/AI_DEVELOPMENT_WORKFLOW.md` | RETAIN | Its current text does not claim the previous latest-commit B1 route and remains consistent with this narrow publication-range adapter. |

### C3-C1 admission compatibility correction

The first clean C3 admission report remains immutable at
`F:\AI\worktrees\arch152-pm2d-b1-a-c3-admission-retry-03e6270a9ae64645a0d15cd3adf0ab59\arch132-r3n-prepublication-admission\source-gate-20261129T032701.074561Z\report.json`.
It recorded FEATURE PASS, PROSPECTIVE_DEVELOP PASS, `IDENTITY_STABLE=True`,
3,014 passed, 14 failed, and one skipped. It remains a failure; this correction
does not reinterpret or overwrite the original result.

| Original failing case(s) | Classification | Corrective coverage |
|---|---|---|
| `test_docs_only_public_admission_requires_both_authorities_without_python_work` `[None]`, `[FEATURE]`, `[PROSPECTIVE_DEVELOP]` in `test_ci.py` | UPDATE — stale evaluator fake rejected `session` | Fake now requires a `SourceAuthorityEvaluationSession` and proves the same object spans FEATURE and PROSPECTIVE_DEVELOP. Context-specific pass/failure and no-Python assertions remain. |
| `test_docs_only_admission_rejects_range_and_identity_drift` `[branch]`, `[tree]`, `[dirty]`, `[live_base]`, `[authority_source]` in `test_ci.py` | UPDATE — stale evaluator fake rejected `session` | The explicit session is recorded when evaluation occurs; both contexts must share it. Range rejection still proves authority is not invoked; identity and authority-source cases retain their original failures. |
| `test_full_admission_executes_combined_checks_both_authorities_and_test_bundle` in `test_ci.py` | UPDATE — stale evaluator fake rejected `session` | The outer selected-checkpoint call remains no-session; the nested publication-context pair requires and shares one session. Combined static, authority, and test-bundle assertions remain. |
| `test_docs_only_admission_real_git_range_never_launches_python` in `test_ci.py` | UPDATE — stale evaluator fake rejected `session` | The real Git-range test requires the session and verifies pair identity while retaining its prohibition on Python work and protected dispatch. |
| `test_general_admission_preserves_identity_and_both_context_failures[False]` in `test_arch134_readonly_deployment_admission_diagnostic.py` | UPDATE — stale evaluator fake rejected `session` | It requires the session and proves pair sharing; the identity-rejected parameter still short-circuits before either context is evaluated. |
| `test_batch_source_drift_fails` `[drift0]`, `[drift1]`, `[drift2]` in `test_core.py` | UPDATE — Git-state fixture exhausted before final batch classification | Five snapshots model batch entry, evaluator entry, post-common check, evaluator-exit drift, and final batch state. Each case asserts `authority evaluation changed candidate Git state` and unstable final identity. Drift remains at the intended evaluator-exit check. |

C3-C1 adds `test_prepublication_authority_session_is_shared_per_pair_and_not_persisted`
to `test_ci.py`. It verifies each context pair shares one session and a later
invocation receives a distinct session. The first post-expansion module run
found 15 outdated current-route assertions and an accidental change to the
pinned historical metadata reader; all were classified and corrected without
changing historical pins. The corrected three original coverage modules pass
648 tests. The targeted hosted route/projection set passes 6 tests, and the
artifact/run-attempt/range matrix passes 36 tests plus four corrupt-archive
rejection cases. The additional source-authority, develop-reuse and SEC module
run passed 214 tests; after the final lazy-import adjustment, SEC/native route
and pin confirmation passed 107 tests and SEC document acquisition passed 52
tests. These counts overlap. Ruff check, Ruff format check and diff check pass.
The original 14 admission failures are included in the passing three-module
run. No existing regression test or historical document was removed. The C3
performance measurement remains 25.830s after intent and real acquisition
remains NO-GO. Published C3-C1 HEAD `009ff65e22f23e2d74c96bf1c068a6a54a2bb89c`
/ tree `5cfc58c1d626bdc43cb56042dd1345d351e77b7c` passed prepublication
FEATURE/PROSPECTIVE_DEVELOP admission with 3,106 passed and one skipped. Its
mapped FULL run `46233606093`, attempt 1, is preserved as terminal FAILURE:
source-static passed and selected B1; active-tests failed 11 of 1,429 tests,
all in `test_ci.py`. Broad-6 reported the same 11 failures (1,817 passed, one
skipped, 258.832s); the other six lanes succeeded. Generic temporary-repository
tests inherited hosted B1 `GITHUB_REF_NAME`, entered the hosted route, and
attempted remote identity checks. This is classified
`PREPUBLICATION_COVERAGE_DEFECT`; C3-C1-C1 isolates the variable in fixtures
and is terminal green at run `46235538650`. Its exact four-path event range
resolved PM1/FULL with zero B1-specific active modules, so it did not establish
B1 route acceptance. C3-C1-C2 requires a B1-owned source/test path in the exact
candidate range and proves seven B1 modules plus FULL. Keep real acquisition
NO-GO.

### C3-C1-C1 — hosted branch environment fixture correction

The correction clears inherited `GITHUB_REF_NAME` for every `test_ci.py` case,
adds a regression proving the clear under simulated GitHub Actions environment,
and retains explicit exact-branch setup in the hosted B1 route regression. No
production route, SEC authorization, effect contract, or performance code
changes. C3-C1-C1 HEAD `3ccc2a5b973db9afc374f1acb72d09d01b8ff30b` and mapped
run `46235538650` are preserved terminal green. Its exact four-path event range
resolved PM1/FULL and selected zero B1-specific active modules; that green run
did not establish B1 route acceptance. C3-C1 run `46233606093` remains
immutable terminal red and is not retried unchanged.

No test or document was removed. The old C2 timing values are retained only as
the measured historical baseline; their former instruction to begin another
performance review is superseded by this C3 result. The duplicate operational
limits remain owned by the B1-A architecture; C3 changes none of them.

### C3-C1-C2 — bind the captured FEATURE route into admission

C3-C1-C2 is a new corrective child of the terminal-green C3-C1-C1 commit
`3ccc2a5b973db9afc374f1acb72d09d01b8ff30b`. It preserves C3-C1
`009ff65e22f23e2d74c96bf1c068a6a54a2bb89c` and its terminal-red run
`46233606093` as immutable evidence, and does not rewrite either predecessor.
C3-C1-C2 subsequently published as
`45188bfdca123dfff720baf43df8d3cb24748f03`. Its mapped outcome is recorded
with the C3-C1-C3 correction below.

The remaining source-selection race was that `_prepublication_source` captured
the verified live FEATURE range, but the R3N authority callback independently
re-derived the FEATURE range. The callback now receives that exact captured
record and its changed paths; only FEATURE receives them, while
PROSPECTIVE_DEVELOP keeps its existing semantics. Admission rejects a returned
FEATURE range that differs and retains final live-range revalidation. The
existing SEC runtime path continues to consume the exact range bound in the
source-admission evidence; no effect authorization, plan, expiry, attempt,
intent, transport, or timer semantics change.

| Affected test/document | Classification | Current coverage or reason |
|---|---|---|
| `tests/runtime/checkpoint_runner/test_ci.py` | UPDATE | Proves the captured local route is passed to the FEATURE callback only, FEATURE result substitution fails, FEATURE and PROSPECTIVE_DEVELOP still share one invocation-scoped session, and range drift before report completion invalidates admission. |
| `tests/runtime/checkpoint_runner/test_core.py` | UPDATE | The actual temporary-Git two-commit regression compares local and hosted ranges, verifies the complete range selects B1 while the last commit alone selects PM1, checks the existing FULL profile and seven B1-owned admission modules, and rejects missing, empty, or malformed shared-branch changed-path sets. Explicit PM1 compatibility coverage supplies PM1-owned paths. |
| `tests/portfolio_manager/test_sec_document_acquisition.py` | UPDATE | The B1-owned SEC admission regression verifies runtime FEATURE receives the report-bound range and rejects a substituted returned range, ensuring this candidate remains on the existing seven-module B1/FULL route. |
| `docs/architecture/152-pm2d-b1-a-practical-operational-financial-acquisition.md` | UPDATE | Identifies captured FEATURE range binding, missing-range fail-closed behavior, C3-C1 red and C3-C1-C1 green chronology, and the requirement that this candidate prove B1/FULL with seven modules. |
| `docs/PROJECT_STATUS.md` and `docs/AI_TRADING_BOT_HANDOFF.md` | UPDATE | Record the new corrective chronology, pending gates, and unchanged 25.830-second post-intent miss / real-acquisition NO-GO. |
| `docs/AI_DEVELOPMENT_WORKFLOW.md` | RETAIN | It does not assert a latest-commit-only B1 route and remains consistent with the range-bound current workflow. |

Separate audit finding, not changed by this checkpoint: `scripts/develop_reuse_successor.py::_docs_suffix`
uses rename-enabled `git diff --name-only` while classifying descendant commits
as `DOCS_ONLY`. A source-to-documentation rename could therefore appear as a
documentation-only path. The existing `test_non_docs_suffix_blocks_reuse`
coverage in `tests/runtime/checkpoint_runner/test_develop_reuse_successor.py`
uses ordinary source paths and does not exercise such a rename. This is outside
the shared-feature publication-range handoff fix and remains for independent
scope review; no develop-reuse policy or certification evidence was changed.

The timing result remains 25.830 seconds for the two post-intent authority
checks, leaving 4.170 seconds of the unchanged 30-second budget before remote
reference checks, SEC transport, parsing, and custody. Real acquisition remains
NO-GO. No provider request, attempt reservation, account access, AI call,
brokerage effect, scheduler mutation, or sealed Arch149 action occurred.

### C3-C1-C3 — classify body-read timeouts by the selected limit

The actual publication sequence after the C2 docs-only tip
`6f07d64c8d3e734e6be868c71d93af01e2b212e0` contains four preserved commits.
This deviated from the previously authorized two-commit publication shape.

| Preserved commit | Mapped run | Terminal result |
|---|---|---|
| `b4d5b6bb73f5cb369d99b535d16eabc1d57a8a97` | Included in the first publication range | Authority performance checkpoint. |
| `009ff65e22f23e2d74c96bf1c068a6a54a2bb89c` | `46233606093` | FAILURE. B1/FULL selected. Active tests, broad-6, and source-gates failed. |
| `3ccc2a5b973db9afc374f1acb72d09d01b8ff30b` | `46235538650` | SUCCESS. PM1/FULL selected with zero B1-specific active modules. |
| `45188bfdca123dfff720baf43df8d3cb24748f03` | `46240417707`, attempt 1 | FAILURE. B1/FULL selected. Source-static and all seven broad lanes passed. Active tests had 1 failed and 1,442 passed. Source-gates failed. |

The failed hosted assertion in
`test_bounded_http_response_reader_fails_when_deadline_expires_during_read`
observed `SOCKET_READ_TIMEOUT` when the remaining shared budget had selected the
socket timeout. The parent sampled only the clock during exception handling
and could see time remaining. This is a `PREPUBLICATION_COVERAGE_DEFECT`.
The immutable failed run preserves the original assertion and outcome.

The original socket-pair test passed locally before edits. Against unchanged
parent production, the controlled-clock regression reproduced the incorrect
`SOCKET_READ_TIMEOUT` both just before the deadline with the remaining budget
limiting the read and before expiry with equal configured limits.

The reader now retains which constraint set the blocking read's timeout.
The remaining budget wins ties. A typed timeout is
`TOTAL_TIME_LIMIT_REACHED_DURING_BODY_READ` if the shared deadline selected
the timeout or the clock has reached the deadline at handling. Actual
deadline exhaustion before or after a read also uses that reason.
`SOCKET_READ_TIMEOUT` requires an operation-limited timeout with shared budget
still available when handled. Existing non-timeout and framing reasons remain.

| Affected surface | Audit result |
|---|---|
| SEC body-reader timeout tests | Replaced socket scheduling assertions with a controlled monotonic clock and inert socket/response. Cases cover pre-read expiry, early and expired deadline-limited timeouts, operation-limited timeouts before and at expiry, equal limits, non-timeout failure, successful reads crossing the deadline, partial byte accounting, and terminal read counts. |
| Standard-library HTTP lifecycle tests | Retained socket-pair coverage of exact completed bodies, truncation, chunk framing, and partial bytes. |
| SEC real transport and evidence consumers | The real wrapper propagates the typed transport failure. Acquisition and evidence store the reason as data with byte and metadata accounting. No consumer branches on either body-timeout reason. |
| B1-A architecture and current coordination docs | Documented the timeout precedence and replaced the superseded pending C3-C1-C2 descriptions. Historical test records and source pins remain intact. |


The corrected reader passed all 20 HTTP reader cases. All 10 controlled
cases passed three consecutive runs. The SEC acquisition and document
evidence modules passed 76 tests. Focused Ruff lint and format checks and
`git diff --check` passed.

The 25.830-second post-intent measurement leaves 4.170 seconds of the shared
30-second budget. Real acquisition remains NO-GO.
