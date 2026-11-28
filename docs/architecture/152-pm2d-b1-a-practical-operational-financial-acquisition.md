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

## 2. Acquisition route

The primary route is the SEC filing accession index plus its listed SEC-generated
extracted XBRL instance. The instance is a transformed SEC artifact associated
with an original inline filing; it is not the original filer-submitted
EX-101.INS document, and it is not described as one.

The manually invoked production boundary is
sec_document_real.observe_sec_documents_once. It is separate from
sec_document_acquisition.acquire_sec_documents_synthetically, which accepts
only bounded fake transport in tests. The real boundary is not reachable from
application startup, source admission, pytest, scheduled work, or CI. No
network request occurs during normalization, source admission, or tests.

The selected plan binds exactly two GET requests: the accession index and one
generated instance. Current fixed upper bounds are 1,000,000 index bytes,
5,000,000 instance bytes, 6,000,000 total response bytes, a 10-second
socket-operation timeout cap, one shared 30-second monotonic dispatch/body
budget, and no automatic retry. The shared budget also covers post-reservation
custody work, both post-intent authority rechecks, and index parsing. It is
checked before dispatch and after transport returns; body reads cap their
socket timeout at the lesser of 10 seconds and remaining budget. Python's
standard HTTPS transport cannot hard-cancel DNS resolution, TLS/setup/header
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
does not perform. A separate review must resolve authority-check performance
without bypassing checks or increasing the frozen budget before any real
acquisition is considered.

PM1 remains disarmed and preview-only. PM2A real account reads remain
unauthorized. Sharadar remains unqualified for exact historical version and
entitlement/retention. Arch149 remains sealed.
