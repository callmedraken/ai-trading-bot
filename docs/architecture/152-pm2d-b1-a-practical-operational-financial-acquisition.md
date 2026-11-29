# Architecture 152-PM2D-B1-A — Practical Operational Financial Acquisition

## 1. Mission and exact base

B1-A extends B1-N's offline financial statement normalizer into a bounded,
document-level SEC acquisition and verification path. It accepts a small exact
set of US GAAP concepts from the SEC-generated extracted XBRL instance for one
original filing, preserves the source documents and provenance, verifies
financial facts against their exact namespace and context, and can support a
PM2C operational snapshot only after independent identity, catalog, membership,
receipt, and cutoff checks.

The integrated B1-N base is feature HEAD
89ea13bd32bca897cb0553d2457f66d17be543a0 / tree
892879f85b15956b5630eba145f0f7c26b2583e1, on
feature/robinhood-portfolio-manager-current in
F:\AI\worktrees\ai-trading-bot-portfolio-manager-current. Its mapped feature
FULL run 46137665359 passed all seven lanes. Develop run 46139221971,
attempt 1, completed terminal SUCCESS with
DEVELOP_CERTIFICATION_REUSE=True REASON=exact_feature_certification; all
test and certification jobs were skipped. B1-A keeps the existing mapped B1
FULL route and does not integrate develop.

The general prepublication admission selects the B1-owned test modules whenever
any path in the existing B1 source or test path tuples changes. This exercises
the acquisition and evidence regressions before publication without adding a
second route or running local FULL.

### C3-C1 current publication-range routing correction

For this shared feature branch, local FEATURE admission selects the checkpoint
from the exact live `origin/feature/robinhood-portfolio-manager-current` base
through the clean candidate HEAD. Hosted push routing derives the same
rename-free range from the event's exact `before..after` commits and binds it to
the checked-out HEAD/tree and push identity. The existing source-static
classification report records that range; later develop or distributed FULL
reuse must verify the exact report from the matching source-static artifact and
recompute the immutable Git-object range before selecting B1. Missing or
mismatched evidence cannot select PM1 from the shared branch's no-diff default;
the caller fails closed or takes its existing conservative full-batch path.
This corrects latest-commit-only publication routing while retaining B1's
mapped seven-lane FULL route and the current authority/effect checks. It does
not change SEC request authorization, attempt/intent boundaries, request
limits, or timing.
The measured 25.830-second post-intent authority workload still misses its
target, so real acquisition remains NO-GO and no provider request is authorized.

### C3-C1-C2 — admission uses the captured FEATURE range

The R3N prepublication source selector captures the exact local live-feature
range. Its FEATURE authority callback receives that same record and path list,
and admission verifies the returned range still matches before the final live
range recheck. PROSPECTIVE_DEVELOP remains a separate context and does not
receive FEATURE changed paths. The shared B1/PM1 checkpoint resolver rejects
missing, empty, or malformed path ranges, so callers cannot infer PM1 from the
shared branch alone.
The existing source-static artifact and SEC admission evidence continue to bind
post-publication/runtime routing; no separate authority store or PASS cache is
added.

C3-C1 `009ff65e22f23e2d74c96bf1c068a6a54a2bb89c` and terminal-red run
`46233606093` remain immutable. C3-C1-C1
`3ccc2a5b973db9afc374f1acb72d09d01b8ff30b` and terminal-green run
`46235538650` are also preserved; that run's exact four-path event range
resolved PM1/FULL and selected zero B1-specific active modules, so it does not
establish B1 route acceptance. C3-C1-C2's hosted range selected B1/FULL and
all seven B1-owned active modules. Run `46240417707` failed its active test
bundle on the body-read timeout classification described below. The
25.830-second NO-GO and existing SEC/effect authorization bounds still apply.

## 2. Acquisition route

The primary route is the SEC filing accession index plus its listed SEC-generated
extracted XBRL instance. The instance is a transformed SEC artifact associated
with an original inline filing; it is not the original filer-submitted
EX-101.INS document, and it is not described as one.

The manually invoked production boundary is
sec_document_real.observe_sec_documents_once. It is separate from
sec_document_acquisition.acquire_sec_documents_synthetically, which accepts
only bounded fake transport in tests. The real boundary is not reachable from
application startup, source admission, pytest, scheduled work, or CI.
Normalization, source admission, and tests make no SEC provider request.

The selected plan binds exactly two GET requests: the accession index and one
generated instance. Current fixed upper bounds are 1,000,000 index bytes,
5,000,000 instance bytes, 6,000,000 total response bytes, a 10-second
socket-operation timeout cap, one shared 30-second monotonic dispatch/body
budget, and no automatic retry. The shared budget also covers post-reservation
custody work, both post-intent authority rechecks, and index parsing. It is
checked before dispatch and after transport returns; body reads cap their
socket timeout at the lesser of 10 seconds and remaining budget. The shared
deadline wins when those limits are equal. A body-read timeout is
`TOTAL_TIME_LIMIT_REACHED_DURING_BODY_READ` when that deadline set the socket
timeout or the monotonic deadline has expired by exception handling. The
same reason covers observed deadline exhaustion before a body read or after
a completed read. `SOCKET_READ_TIMEOUT` means the operation cap limited the
read and the monotonic clock still showed time remaining during exception
handling. Other read failures retain their existing classification.
Python's standard HTTPS transport cannot hard-cancel DNS resolution, TLS/setup/header
processing, or kernel/runtime scheduling, so slow header processing may exceed
30 seconds until control returns; the exhausted budget then prevents another
dispatch. The plan requests identity encoding and the direct HTTPS SEC host;
redirects and proxies are not used.
The canonical custody path is
`F:\AI\temp\pm2d-b1-a-sec-documents\<canonical-attempt-id>`. The original inline
filing document is identity metadata and is not fetched by this route. The plan
names issuer CIK, original accession and form, filing and period dates, both
document identities, exact canonical URLs, indexed instance size, evidence
root, source identity, and owner User-Agent. Each permitted request has durable
intent, create-once custody, exact response digest and length, receipt
timestamp, and terminal accounting.

The index is not used to infer fact context, namespace, tag, period grain,
security/share-class identity, or public availability of an immutable source
version. A future plan cannot execute until the exact instance identity and
issuer/security mapping are reviewed, current source admission passes, and a
separate short-lived plan-bound effect authorization is valid.

### Route alternatives reviewed

- Original inline XBRL document sets retain the original filer presentation,
  but require full inline transformation, scale/sign handling, and taxonomy
  resolution. Arelle is capable of this scope, but adds a broad runtime and
  requires explicit offline package/cache configuration.
- SEC Company Facts is useful for discovery and common standard-tag facts, but
  does not replace exact document-context evidence or historical immutable
  version evidence. Custom concepts are not included in its whole-entity
  aggregates.
- The selected SEC-generated XML route provides exact accession/document
  identity and native context/unit/value facts suitable for the bounded parser.
  It avoids a new dependency and does not claim original inline-document bytes.

The pinned EdgarTools review found raw lexical values retained alongside
floating-point convenience values. Its explicit local-file XBRL.from_files
method was not found to require network access; the higher-level
XBRL.from_filing path can retrieve attachments and may use network fallback for
older missing instances. The local parser's convenience mappings do not prove
the exact accounting basis required here. The pinned Arelle review found
broader inline-XBRL, scale/sign, taxonomy-package, and duplicate-fact support,
but its WebCache is not offline by default and its createTargetInstance plugin
can create derived instances. Neither library is installed or added as a
dependency for this route. See the
[EdgarTools pinned source](https://github.com/dgunning/edgartools/tree/31371d457ee4c95d9f397a07fa3fc60a3b7b4492)
and [Arelle pinned source](https://github.com/Arelle/Arelle/tree/1a82e9731e70bdb3cb9721a5e6ad812507f470e4).

### Accession-index metadata parsing

The index verifier reads the filing form from the explicit `div#formName`
header containing `Form <type>` and the issuer CIK from the `companyName` filer
identity span following the `Central Index Key` acronym. It does not infer
either value from the request URL, the immutable plan, or the selected document
row. Missing metadata, multiple filer CIKs or form headers, and conflicting
legacy label-value metadata fail closed. The accession, filing date, period
end, exact original filing row, generated-instance row, sequence, names, types,
size, and archive URLs retain their existing exact checks.

The reviewed public implementation fixture uses this filing-header and filer
identity structure in an inert SEC-shaped example:
[fixture](https://github.com/fairquery/edgar-company-facts-filings/blob/8b0b979dada1885881e6028e47d58a715d2c0e52/mcp/scripts/smoke-test.mjs)
and [parser](https://github.com/fairquery/edgar-company-facts-filings/blob/8b0b979dada1885881e6028e47d58a715d2c0e52/mcp/src/filing-index.ts).
The correction did not retrieve the proposed Apple index HTML, so this
establishes structural compatibility with the public example, not acceptance of
Apple's exact page bytes.

## 3. Taxonomy and fact contract

The parser keeps its original http://fasb.org/us-gaap/2018-01-31 mapping and
API. It additionally accepts only exact reviewed mappings under
http://fasb.org/us-gaap/2025 and http://fasb.org/us-gaap/2026. The URIs are
confirmed by Section 4 of the official
[2025 FASB taxonomy technical guide](https://xbrl.fasb.org/resources/annualrelease/2025/GAAP_Financial_Reporting_Taxonomy_and_Data_Quality_Committee_Rules_Taxonomy_Technical_Guide.pdf)
and
[2026 FASB taxonomy technical guide](https://xbrl.fasb.org/resources/annualrelease/2026/GAAP_Financial_Reporting_Taxonomy_and_Data_Quality_Committee_Rules_Taxonomy_Technical_Guide.pdf).
No taxonomy package, schema package, or filing payload is downloaded to add
these namespace identifiers.

The modern concept table is explicit and limited to:

- Assessed-tax bases remain distinct:
  RevenueFromContractWithCustomerIncludingAssessedTax and
  RevenueFromContractWithCustomerExcludingAssessedTax.
- OperatingIncomeLoss, generic NetIncomeLoss, and
  EarningsPerShareDiluted.
- NetCashProvidedByUsedInOperatingActivities.
- PaymentsToAcquirePropertyPlantAndEquipment and
  PaymentsToAcquireProductiveAssets as separate fields.
- CashAndCashEquivalentsAtCarryingValue, Assets, Liabilities, and
  StockholdersEquity.
- Individually named LongTermDebtCurrent, LongTermDebtNoncurrent,
  LongTermDebtAndFinanceLeaseObligationsCurrent, and
  LongTermDebtAndFinanceLeaseObligationsNoncurrent.

Every mapped fact retains its original expanded QName, context ID, exact
duration or instant dates, dimensions, unit, signed Decimal value, decimals and
precision, source document name, accession, digest, and issuer CIK. A caller may
bind parsing to one exact expected namespace. A supported fact from another
namespace stays typed unsupported; it cannot silently alias the requested
taxonomy. With no expected namespace, observations of the same field/grain from
multiple mapped namespaces are ambiguous.

The normalized XML contains scalar values in native base units; no inline
scale, inline sign transform, or guessed fallback is applied. Unit algebra,
period kind, context identity, and exact dates remain enforced. Exact annual,
discrete-quarter, cumulative YTD, and instant selection is performed by the
evidence request using the source dates and dimensions. Annual, quarter, and YTD
are not inferred from one another; no quarterization or TTM is implemented.

NetIncomeLoss remains generic and cannot satisfy attributable-common income.
PPE acquisition payments cannot be inferred from productive-asset payments.
No aggregate or total debt is formed from components, and unreviewed legacy
capital-lease aggregates remain unavailable in the modern namespaces. No value,
metric direction, recommendation, valuation, or portfolio decision is inferred.

## 4. Evidence and readiness boundary

The offline parser returns normalized facts only. The document evidence
verifier re-parses the preserved instance bytes, binds every fact request to an
exact accession, document digest, expected taxonomy QName, context, dimensions,
unit, and period grain, and rejects altered or incomplete trusted records. It
must preserve typed unavailable/missing facts instead of substituting zero or a
nearby concept.

Operational admission requires the accepted exact catalog entry, independent
issuer-to-security/share-class identity, exact ordered PM2C membership,
trusted local response receipt, exact response/document provenance, and a
snapshot cutoff no earlier than receipt. Historical reconstruction still
requires an independent witness that the exact immutable source version was
publicly available by the requested historical cutoff. Filing date, SEC
acceptance time, current receipt, local modification time, and a fixed delay do
not establish that witness.

Synthetic tests may exercise fake acquisition, custody, verification, and
snapshot construction. Synthetic data is clearly marked and is not operational
source evidence. The real entry point remains separate, one-shot, disarmed by
default, and unavailable to tests or automatic startup.

## 5. Proposed first real observation plan — not executable

The first candidate is Apple's original annual 10-K accession
0000320193-26-000026, CIK 0000320193, filing date 2026-11-03, and fiscal
period end 2026-09-26. The index's acceptance display is 2026-11-03 08:05:15;
this filing metadata does not prove public availability of the exact source
version. The supplied public metadata for the official
[accession index](https://www.sec.gov/Archives/edgar/data/320193/000032019326000026/0000320193-26-000026-index.htm)
identifies original aapl-20260926.htm at sequence 1 and SEC-generated
aapl-20260926_htm.xml at sequence 109, with indexed size 1,629,539 bytes. The
exact HTML was not fetched or inspected during C2. The generated XML URL
proposed for the later exact plan is
https://www.sec.gov/Archives/edgar/data/320193/000032019326000026/aapl-20260926_htm.xml.

The request budget is two GETs: one exact accession index and one exact
generated-instance URL. The original inline HTML document is not fetched. The
expected taxonomy is 2026, subject to exact payload QName verification. The
candidate fact set is the exact
RevenueFromContractWithCustomerExcludingAssessedTax concept, OperatingIncomeLoss,
generic NetIncomeLoss, EarningsPerShareDiluted,
NetCashProvidedByUsedInOperatingActivities,
PaymentsToAcquirePropertyPlantAndEquipment,
CashAndCashEquivalentsAtCarryingValue, Assets, Liabilities, and
StockholdersEquity. If the exact ExcludingAssessedTax fact is absent or
unsupported, the plan does not substitute IncludingAssessedTax. No
attributable-common income or total-debt field is presumed.

The index establishes filing and document-list identity only. A later review
can consider the two exact endpoint requests from this metadata and separately
established bounded source/effect authority; those requests would not admit a
fact. If the exact acquisition is separately authorized, generated-instance
QNames, contexts, period starts, dimensions, and namespace are checked offline
from those same preserved bytes, without another request or fallback. Apple's
[investor-relations FAQ](https://investor.apple.com/investor-relations/faq/default.aspx)
is only a candidate symbol-corroboration source; no issuer-to-security/share-
class mapping or exact PM2C membership has been admitted. Individual fact
admission remains a separate reviewed step after exact fact/context
verification, receipt anchoring, issuer-to-security/share-class mapping, and
membership checks. No SEC request is executed or authorized by B1-A.

The PM2D-B1-A-C1 source correction is accepted at HEAD
`17ee3388d109bb68d474f18bc2e3158fdb8734a4` / tree
`2caf59d1756029e2229fa9de0e8881deec7b1d92`. Its mapped feature FULL run
`46188194247`, attempt 1, completed SUCCESS across all seven lanes. This
certification covers C1's portable hosted-checkout fixture, unexpected-
worktree rejection, and existing B1-owned prepublication test selection. It
does not resolve later exact-source findings: the bounded HTTP body loop made a
socket timeout call after a completed response had closed its socket, and the
index parser only recognized the standalone synthetic CIK/Form label-value
shape. C2 addresses these separately; no real SEC request or XML download is
part of the correction.

The C2 correction is published at HEAD
`82a6bb64973c2b48475365eabbf069bad3bed98c` / tree
`2b1cffc7fc2c225354229943b4a8ac586cdbae60`, a direct child of C1. Its mapped
feature FULL run `46198325718`, attempt 1, is terminal SUCCESS across
broad-1 through broad-7. FEATURE and PROSPECTIVE_DEVELOP prepublication
admission passed on that exact clean source; the selected JUnit evidence
includes the new response lifecycle and index compatibility regressions. The
source correction is accepted. The exact Apple page and generated XML remain
unverified, and B1-A real acquisition is still not ready.

The no-effect source-authority timing diagnostic evaluated FEATURE and
PROSPECTIVE_DEVELOP twice against the exact published source in non-integrated
feature-source mode: 155.128 seconds and 135.354 seconds. This exceeds the
existing shared 30-second budget before provider operations. The actual
integrated-develop gate remains closed until integration, which this checkpoint
did not perform. At the C2 handoff, a separate review was the next step; the
C3 performance result below supersedes that instruction. The C2 timings remain
historical evidence for the exact C2 source.

PM1 remains disarmed and preview-only. PM2A real account reads remain
unauthorized. Sharadar remains unqualified for exact historical version and
entitlement/retention. Arch149 remains sealed.

## 6. C3 source-authority performance result and current boundary

PM2D-B1-A-C3 profiles and optimizes the existing evaluator only. It shares
context-independent authority failures across one FEATURE/
PROSPECTIVE_DEVELOP pair, reuses exact-content AST parses/nodes/dumps and
immutable Git blobs through bounded caches, batches read-only historical Git
object reads, and avoids repeated traversal of the same AST scope in the
historical test-ownership fixed-point analysis. Every cache is scoped to an
evaluation or keyed by exact immutable content; no cached PASS survives source
or authority-input changes. The FEATURE and PROSPECTIVE_DEVELOP checkpoint
lists and all source, historical, security, and certification requirements
remain in force.

The direct local candidate profile returned zero callback failures with stable
HEAD/tree/branch/porcelain before and after. In a cold process it took 4.808s
for current common authority, 0.773s for the FEATURE checkpoint, and 16.357s
for the prospective callback set, totaling 21.946s. The warm pair in the same
process took 4.446s, 0.766s, and 7.744s, totaling 12.957s. Each pair ran the
current common check once and executed 95 distinct checkpoint authority
callbacks; the FEATURE-selected B1 callback result was reused when the same
checkpoint appeared in PROSPECTIVE_DEVELOP. The bounded session held 95
callback results and 140 exact AST-match results. C2's no-effect 155.128s and
135.354s measurements remain the before baseline. The C3 local profile used
the C2 HEAD/tree with its candidate worktree changes present; the exact clean
candidate admission is a separate required gate.

The shared acquisition timer starts after attempt reservation. The route runs
one current source check before that timer, then rechecks FEATURE and
PROSPECTIVE_DEVELOP after each of the two durable request intents. A three-pair
no-effect local measurement modeled one cold pre-timer pair followed by both
post-intent checks in the warmed process: 22.025s for pre-timer warmup, then
12.962s and 12.868s (25.830s combined) for the two timed checks. Only 4.170s
remains before remote-reference validation, transport, parsing, and custody;
the direct pair omitted remote-reference validation, so actual margin is
smaller. The combined post-intent workload exceeds the 10-second target by
15.830s and does not qualify real acquisition. No provider request was used
for timing, and the production
`require_integrated_develop=True` path remains closed on the unintegrated
feature branch. The C3 candidate does not change the two-request limit,
10-second socket timeout cap, 30-second start point/budget, retry policy,
attempt custody, plan authorization, expiry, or pre-dispatch revalidation.

### Separate design proposal required before any implementation

Ordinary invocation-scoped and exact-content reuse did not meet the budget.
The next safe design review may consider independent source qualification
paired with runtime revalidation, but that design is not accepted here and must
be reviewed before implementation. A concrete proposal is to have an
independent verifier evaluate both exact contexts outside the acquisition
window and produce an expiring, tamper-evident qualification record bound to
the exact clean HEAD/tree, branch/origin, integrated `develop` and feature
remote tips, verifier and authority-input digests, registry/routing/workflow,
required checkpoint lists, and selected prepublication evidence. After durable
intent and before dispatch, runtime would verify the record's trusted issuer,
schema, expiry, exact source/remote identities, mutable authority-input
fingerprints, plan-bound admission digest, and authorization; it would repeat
the identity/input check immediately before dispatch and fail closed on any
mismatch. The design must define trust, expiry/revocation, mutable-input
coverage, and independent verifier ownership without treating a stale cached
PASS as authority. This proposal grants no dispatch or provider authority.
