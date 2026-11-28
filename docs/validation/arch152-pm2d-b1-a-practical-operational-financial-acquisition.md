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
check was bypassed and the 30-second budget was not changed. B1-A real
acquisition readiness remains withheld pending a separate reviewed solution
to source-authority evaluation time.
