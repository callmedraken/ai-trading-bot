# PM-COMPLETION B — A149 market-input source contract

## Actual PM-OPERATIONAL-MARKET-INPUTS-Q1 2026-12-07 dual-basis admission

Owner-executed operational dual-basis Alpaca acquisition on accepted
`PM-SHADOW-PREVIEW-Q1` source (`ad29140f2589687bab497fb405a9b0187177d1ef` /
tree `133ffe9cf8311ac5165bab89eacb3513c8495828`, FULL `47963414084`, develop
`47964507223`) completed 16/16 single-page SIP requests (8 `adjustment=all`
spanning `2025-11-26` through `2026-12-07`, 258 sessions/ETF; 8 `adjustment=raw`
for `2026-12-07`, `as_of_utc=2026-12-08T05:19:00+00:00`) and passed offline
admission (`shadow_market_inputs_admitted=true`, `live_trading_approved=false`,
`provider_signature_claimed=false`, `raw_responses_retained=false`).

Packet UUID `4af21475-9386-5fca-a866-deee12a57323`, manifest UUID
`cd385eed-cf1d-54f7-824f-78946fd96134`, preserved at
`F:\AI\temp\alpaca-operational-shadow-2026-12-07-ada7e232c6a2459b8570f0867a98f97b`
(all 5 hashes independently verified on disk, extending protected custody
`74 -> 79` immutable files):
- `acquisition-request.json` (971 bytes, SHA-256 `16890af3ccbf446217a67a2f11f2be0be77a6e1ac52f8314481816bebf4291d5`)
- `acquisition-outcome.json` (8,734 bytes, SHA-256 `e7f922a23718a300c2d8348710ada065d2bb785a72658fcc8facaeba08546d51`)
- `signal-dataset.json` (239,727 bytes, SHA-256 `58dd9aae69a1d7f1df951400508f2c158b780dc58ea976492c25c6990a766741`)
- `execution-dataset.json` (1,451 bytes, SHA-256 `484a13713d4d33e8a9fa21db0cd3eac86468e50efa8192d4131dd262eec307bf`)
- `operational-market-inputs-manifest.json` (10,134 bytes, SHA-256 `24bc26ade063e9baf9e7a2ab751cc5b4898d3c167c9d091fb2d97d884a24ec22`)

## PM-OPERATIONAL-MARKET-INPUTS-Q1 dual-basis operational shadow acquisition (source-only)

`src/trading_bot/portfolio_manager/operational_market_inputs.py` adds a
bounded current dual-basis Alpaca daily market-input acquisition and offline
admission route for disarmed read-only shadow previews, leaving frozen
`practical_alpaca_acquisition.py` warmup/confirmation packets untouched:

- Resolves current 2026+ sessions via `NYSEMarketCalendar` (avoiding the
  `2026-10-24` ceiling of `published_historical_session_authority()`), requiring
  `as_of_utc` at or after the exact NYSE close of `valuation_session` and
  computing the latest completed month-end `signal_date` with at least 253
  completed NYSE sessions through `signal_date`.
- Acquires two strictly separated price bases in exact frozen eight-ETF order
  (`SPY, QQQ, IWM, EFA, EEM, TLT, GLD, PDBC`): `ALPACA_ALL_ADJUSTED_PRICE_V1`
  (`adjustment=all`) for `[signal_start_session .. valuation_session]` and
  `ALPACA_RAW_PRICE_V1` (`adjustment=raw`) for `(valuation_session,)` under
  `feed=sip`, `currency=USD`, `asof=-`, `sort=asc`, `limit=10000`, max 16
  pages/symbol, cycle detection, 4 MiB/response cap, zero automatic retry,
  create-once `output_dir` + `acquisition-request.json` before secrets, and
  guaranteed `ScopedAlpacaSecrets` closure in `finally`.
- Offline `admit_operational_market_input_packet()` strictly verifies
  `acquisition-outcome.json` `status == "COMPLETED"`, deterministic UUID5
  identities, SHA-256 digests, page receipts, 1-to-1 NYSE session completeness,
  and freshness, emitting `OperationalMarketInputAdmission` with
  `shadow_market_inputs_admitted=True`, `live_trading_approved=False`, and
  `provider_signature_claimed=False`. Source-only; no live operational
  acquisition has been executed yet.

## Actual PM-HISTORICAL-Q2 confirmation result

The accepted replacement warmup and separately acquired confirmation are
research-admitted under practical_alpaca_acquisition. Confirmation acquisition
returned eight successful requests, 502 sessions per ETF, 4,016 bars,
with exact bound warmup identity and fingerprints. Combined local replay
exit 0 in 2.7466271 s, both packets 4/4 unchanged, source stable, warmup
replay identities stable. Pair e415b7ad-16e1-5e13-a58c-3cef6ee0ca80.
Exact fingerprints, paths and decimal evidence retained in handoff.
BASE +112.06675297%, STRESS +111.32671139%, full STRESS maximum drawdown
12.9956395053%, 2024 +31.76983139%, 2025 +60.3756407372%:
CONFIRMATION_CANDIDATE_ONLY. Descriptive SPY +47.99422547% and
QQQ +53.03969603% on adjusted-price first scoring open to last scoring
close. The strategy exceeded both on this basis, not an official SPTR
claim. No retuning on the consumed confirmation; no repeated download or
replay needed. Actual owner report accepted, local prices not independently
accessed. Revised historical prices and adjusted-price execution are
research conventions; no current session, raw execution, operating
strategy or live trading qualification. Official SPTR still unavailable.

## Actual PM-HISTORICAL-Q1 evidence and frozen continuation

The practical research route above/below is now exercised with actual
owner-acquired Alpaca history. On 2026-12-06 UTC eight single-symbol
requests completed successfully in 5.930188 s, 2,012 sessions per symbol,
16,096 bars, no continuation tokens, no missing sessions. The replacement
UUID d0382670-14e0-5ff2-93b2-50c89a37e1c2 is not the missing A147 original.
Exact packet paths and four fingerprints are in the current handoff.
Owner-reported source stability and local custody accepted; metadata
reviewed, raw provider bytes not retained.

Actual local replay exit 0 (2.1350244 s), research-admitted true, 4/4 packet
fingerprints unchanged. BASE 186213.76076575 and STRESS 182548.2190980 from
100000, both 41 fills. The wrapper STOP was a wrong JSON nesting check
confirmed against PracticalResearchAdmission.to_dict; replay accepted
without repeat. Warmup is exploratory; confirmation not opened, official
SPTR absent, no outperformance or operating approval claimed.

Freeze the accepted replacement fingerprints and unchanged evaluator
before separately authorized [2024-01-01, 2026-01-01) confirmation
acquisition. The next owner command supplies the three exact warmup
binding arguments and verifies complete packet custody. No new source
qualification or acquisition of 2026 data. Retain historical limitations:
adjusted-price replay, capture-time revised history, no provider signature,
no execution or official benchmark qualification.

## Accepted practical private-research route — PM-REAL-READINESS-C3

The historical proposal below is retained for provenance, not the current
owner acquisition contract. C3 executable source
`d374af490a99431f4d99b5316bc72c2e80fa41c3`, tree `487e5bd0f105eefec44338f184a86ae5bcbb5e22`, FULL
47611082157 and develop 47612146301 SUCCESS. The current practical route is
`portfolio_manager.practical_alpaca_acquisition`. This source acceptance
does not itself grant actual acquisition authority or admit market data.

For this bounded private-research route, the earlier one-page-only and
provider-signed/external trust-verifier proposal is superseded by standard
authenticated HTTPS acquisition using the existing Alpaca transport and
scoped credentials, local integrity/provenance, complete session validation
and independent owner packet review. Legacy A147 replacement and operational
dual-basis contracts are unchanged; no operating eligibility follows.

Warmup remains [2016-01-01, 2024-01-01), frozen eight-ETF order, 2,012 XNYS
sessions/symbol, 16,096 bars, daily SIP adjustment=all, asof=-, USD, ascending,
limit 10000, exact provider date bounds below. Up to 16 pages per symbol
(128 requests per stage), 4 MiB per response, continuation-cycle rejection,
no automatic retry, fallback, symbol/date widening, raw execution panel or
corporate-action endpoint. The usual single-page case is eight requests,
not a guaranteed count. Confirmation is separate [2024-01-01, 2026-01-01)
with the exact same ordered universe and A149 adjusted-price convention.
No data acquisition during implementation.

Owner must acknowledge applicable account agreements permit private research
and normalized dataset retention; no bespoke support letter unless material
rights uncertainty remains. Actual account entitlement is not established
by public API docs or fake tests. The practical manifest records the
acknowledgement, not independent legal proof. Raw response bytes not retained;
request targets, response status, request ID, byte length and SHA-256 plus
normalized bytes retained locally. These are not provider signatures, cannot
reconstruct raw responses or prove adversarial tamper resistance. Revised
capture-time history, not point-in-time correction vintage. No redistribution
or official total-return inference from adjusted bars.

Create-once directory/request record before credentials; terminal outcome,
dataset and manifest on completion. Owner review must require complete
COMPLETED outcome, exact receipt counts/scope/coverage and file hashes.
Admission validates manifest UUID5 and dataset identity/digest but does not
independently require the terminal outcome or fully reconstruct receipt
pagination. Do not admit incomplete packets even if the helper accepts
their two data/manifest files. No automatic retry after failure/cancellation.
Record reviewed executable identity externally in guarded owner evidence.

Freeze exact replacement warmup UUID, dataset SHA and manifest SHA before
separate confirmation acquisition. The code validates reference shape at
acquisition and matches it at replay; owner review is the approval boundary.
The original A147 pin is historical, not silently substituted. C3 synthetic
regression reports parity with existing A149 evaluator for classification,
BASE/STRESS full returns, drawdown, annual STRESS returns and passive
comparisons. Real returns not yet observed. Official SPTR absence does not
block private descriptive replay; no official S&P 500 total-return claim.
No production/trading approval, FINAL_HOLDOUT or actual provider acquisition
authorized by this document alone. See current handoff for owner sequencing.

## Historical source-only proposal (superseded for practical research only)

Status at original publication: **SOURCE-ONLY SYNTHETIC INTERFACES; NO REAL INPUT QUALIFIED OR ADMITTED.**

## Purpose and ownership

This checkpoint adds immutable PM input shapes for the existing A147 warmup,
the frozen A149 confirmation interval, and one-date operational input fixtures.
It reuses the ordered eight-ETF universe and the accepted XNYS session
authority. Operational session-shaped fixtures keep the two PM historical
price bases separate (`adjustment=all` for signal; `adjustment=raw` for
execution). It does not change the A149
evaluator, its fixed strategy, the existing `MultiAssetDataset` contract, or
the PM-PAR6 request and custody contracts.

`portfolio_manager.arch149_market_inputs` exports `MarketInputPanel`,
`MarketInputBinding`, and the following source-only constructors:

- `bind_a147_warmup(dataset)` accepts the existing A147-shaped
  `MultiAssetDataset` without changing its identity or fixed 2016–2023
  provenance. The result returns that same dataset for A to validate under
  A's independent frozen binding.
- `bind_synthetic_confirmation(signal_panel)` accepts exactly one complete
  2024–2025 XNYS panel on the frozen `adjustment=all` basis. This preserves
  A149's accepted adjusted-price execution convention and adds no raw-panel
  prerequisite to confirmation. The type supplies no A149 evaluator import
  or execution authority. A continues to own its own immutable confirmation
  input type and route.
- `bind_synthetic_session_shape(signal_panel, execution_panel)` binds one
  common XNYS date across both panels. Its purpose is explicitly
  `SESSION_SHAPED_SYNTHETIC`: it proves only that the values have one-session
  shape. It does not prove the session has completed, the provider published
  it, the current as-of is after the close, or that an early close was handled.
  D must require its own typed source/session-completion witness before using
  any input as current operational data.

All bindings set `qualification` to the non-overridable `SYNTHETIC_ONLY` enum
and report `real_source_eligible=False`. Constructors accept no `qualified`
boolean, rights string, source-version string, or caller-provided content hash
that could elevate authority. Panel and input identities are derived from
versioned structured role, basis, session, and data content. The separate
`custody_identity` commits to canonical content SHA-256 and byte length; it is
a deterministic synthetic fixture binding, **not** a source-issued custody
receipt or proof of rights.

No provider transport is called and no credentials, local datasets, response
files, or confirmation outcomes are read. PM-PAR6's
`HistoricalResearchManifest` remains restricted to its existing
`SYNTHETIC_ONLY`, `OPEN_UNQUALIFIED`, unspecified-retention, no-corporate-actions
semantics. The existing manifest does not become an A147 source credential or
an authenticated receipt through this adapter.

## Historical input decision

The immutable warmup required by the A149 contract remains dataset
`d5aa8ed7-b5cd-53a3-8671-5370f976e8e3` with SHA-256
`ebe1839d510db0f24f58f9ebe02b7efb09221d4b8c06c23122f84912c3225214`. Reviewed
current documentation does not supply an admitted exact artifact/custody
packet. The manifestless candidate remains quarantined and was not opened.
No source, fixture, or generated content in this checkpoint claims to
reconstruct that identity.

Until exact authenticated evidence is available, a replacement requires a
separately reviewed pre-data protocol binding the lawful source and permitted
use/retention to the exact universe, all qualified sessions, price adjustment
semantics, source correction/vintage limitations, corporate-action treatment,
and immutable content/custody identities. No substitute history may be
silently assigned the old A147 identity. Warmup remains signal history only;
it cannot contribute confirmation performance.

### Proposed pre-data replacement protocol — pending independent review

This proposal selects one candidate replacement: Alpaca Market Data API v2,
historical single-symbol stock bars, SIP feed, daily timeframe, with
`adjustment=all`. Public Alpaca documentation describes this endpoint, its
daily bars, SIP feed, adjustment choices, and one-page limit. The exact
account's access and permitted use are separate owner-evidence gates below.
These public facts establish product capability only; they do not qualify an
account, grant rights, or admit data.

#### Frozen request and coverage scope

The only proposed dataset is signal warmup for the exact ordered universe:

`SPY, QQQ, IWM, EFA, EEM, TLT, GLD, PDBC`.

Freeze the logical interval as half-open `[2016-01-01, 2024-01-01)` in UTC,
with the inclusive provider end represented as
`2023-12-31T23:59:59.999999Z`. Use the already accepted published XNYS session
authority. Its exact coverage is 2,012 qualified sessions for each symbol,
16,096 bars total. Require one observation for every expected XNYS session and
no other session. This scope is the 2016–2023 A147 warmup only; it excludes the
2024–2025 confirmation interval and all 2026 data.

If later approved, issue exactly one request per symbol, eight requests total,
to `GET /v2/stocks/bars?symbols={symbol}&...`, with these fixed nonsecret parameters:

```text
symbols={symbol}
timeframe=1Day
start=2016-01-01T00:00:00Z
end=2023-12-31T23:59:59.999999Z
limit=10000
adjustment=all
asof=-
feed=sip
currency=USD
sort=asc
```

> **Practical Alpaca Provenance Note (PM-REAL-READINESS-C1):** Alpaca Market Data
> API v2 provides HTTPS/TLS transport, HTTP status, `X-Request-ID` tracing headers,
> and `X-RateLimit-*` headers; it does not issue provider-signed cryptographic
> response receipts. `PracticalAlpacaProvenanceManifest`
> (`pm-a147-practical-alpaca-provenance/v1` in `a147_warmup_replacement.py`) records
> HTTPS origin, request parameters, HTTP 200 status, `X-Request-ID`, UTC
> acquisition timestamp, raw response byte length and SHA-256, complete pagination
> and 2,012-session coverage, deterministic normalized dataset identity/SHA-256,
> and applicable data-use/retention agreement references, explicitly labeled as
> local integrity/reproducibility evidence (not provider signatures).

Each response is limited to 4 MiB and the eight responses together to 32 MiB.
Require HTTP success, the expected symbol and response shape, no continuation
token, valid finite positive prices, ascending unique timestamps, and exact
session coverage. Any missing, duplicate, extra, malformed, unexpected, or
unparseable value, non-null continuation token, request error, or size-bound
exceedance fails the complete attempt closed. There is no retry, pagination,
fallback, alternate symbol, date widening, interpolation, or partial dataset.
In particular, `asof=-` disables symbol-name mapping; if a symbol does not
cover every required session under that rule, stop for independent review
instead of mapping or substituting another security.

Do not add the raw execution-price basis to this warmup proposal. The existing
PAR6 acquisition contract is dual-basis and has a separate 16-request bound;
its raw panel is not needed for A147 signal warmup. Any later request for that
additional panel requires its own explicit scope and rights review.

#### Price, action, and comparability semantics

Freeze the basis as Alpaca `adjustment=all`, which its API documentation
defines as applying split, cash-dividend, and spin-off adjustments to
historical bars. This is a provider-adjusted signal-price view. It is not a
dividend-reinvestment calculation or gross total-return series, and it does
not represent executable fills or cash distributions. No corporate-action
endpoint or separate action dataset is in this warmup scope. Any later
distribution-aware raw-price NAV requires separately reviewed, complete
corporate-action custody for all eight symbols. Alpaca's corporate-actions
documentation warns that provider delivery and processing delays can make
actions unavailable immediately after announcement.

The historical-bars `asof` parameter is documented for symbol/name mapping;
it is not a price correction-vintage selector. The reviewed v2 bars contract
exposes no point-in-time correction-vintage selector or provider snapshot
identity. Treat any future response as the vendor view captured at that time,
with correction lineage `CAPTURE_TIME_REVISED_NO_PIT_VINTAGE`; do not claim a
point-in-time reconstruction, immutable provider history, or complete
correction lineage. The identity and custody record below bind the exact
captured content so a later capture cannot silently replace it.

The proposal is protocol-comparable to the frozen warmup in date interval,
ordered universe, XNYS calendar, daily frequency, and adjusted-price role.
Because the exact prior bytes are unavailable, it cannot establish
bar-for-bar equivalence, reproduce the old dataset identity, or prove that
any derived signal matches the original. Record that limitation with any
later comparison. The original A147 identity and hash above remain unchanged
and pinned; this proposal does not rebind A149 or accept a replacement.

#### Identity and custody to freeze before any permitted request

Use a new, versioned replacement identity contract, for example
`arch152-a147-warmup-replacement/v1`. After a separately approved acquisition,
derive the replacement dataset UUID5 from explicit canonical structured
material containing that schema version, source/product and endpoint version,
feed, timeframe, adjustment, currency, symbol order, exact interval, XNYS
authority identity, and each ordered normalized bar's typed session and
decimal values. Canonicalize that structured identity material under the
explicit schema version; do not derive the UUID from a file or serialized
artifact digest. Compute the content SHA-256 and byte length separately over
the canonical normalized dataset for custody. The replacement UUID must be
new and must never be set to the pinned A147 UUID. Do not assign a replacement
dataset UUID or content digest before actual permitted content exists.
Identity derivation must not use capture time, filesystem path, locale,
serialized provider-response bytes, UUID4, or other ambient values.

Keep the capture manifest separate from the semantic dataset identity. It
must bind the exact request descriptors and response digests/lengths to the
dataset identity; record source/version documentation, captured-at UTC,
provider request/response identifiers when supplied (otherwise a clearly
local receipt identifier), rights and retention evidence references, and
custody location. Preserve the canonical bars and manifest immutably for the
approved retention period, with create-once behavior and no overwrite. Retain
raw provider response bytes only if the applicable written terms permit it.
The local manifest proves custody of captured bytes; it is not an Alpaca
source signature, a guarantee of accuracy, or provider-authenticated evidence
unless Alpaca documents that property. This local manifest alone does not meet
the current source-authenticated-manifest gate. If Alpaca supplies no
source-authenticated response receipt and independent review does not approve
a valid equivalent before the request, stop before acquisition.

The accepted `MarketInputPanel`/`MarketInputBinding` and PM-PAR6
historical-research/custody code remain source-only synthetic components.
They can inform schemas and canonicalization but cannot qualify this proposed
real dataset, authorize transport, attest rights, or serve as an authenticated
receipt. No acquisition CLI, credential path, or real-source eligibility is
added here.

#### Owner evidence required before any request or local retention

Before any provider request, the owner must supply and independently review
current evidence for all of the following:

- The applicable Alpaca market-data product, customer classification, account
  state, and account-specific entitlement to historical SIP data for this
  endpoint, all eight ETFs, and the full date interval.
- The currently applicable customer, market-data, and exchange terms, with
  written confirmation that this exact internal research, replay, and
  reporting use is permitted for the identified user and outputs.
- Written permission and exact limits for local retention of the canonical
  bar content, required working copies, backup, access, and deletion period.
  If durable retention of the bars needed for reproducible research is not
  clearly permitted, the result remains NO-GO; a digest alone is not a usable
  warmup dataset.
- Any restrictions on derived metrics, reports, internal sharing, publication,
  display, or redistribution, with no output beyond those permitted terms.
- The provider's documented source/version, adjustment/action scope, listing
  and symbol-mapping scope, and correction/vintage limitations for the exact
  product. The contract and product evidence must not be inferred from the
  public API schema alone.
- A lawful custody procedure binding retained content (or only those digests
  the terms expressly permit) to exact requests and receipts. Verify whether
  the source provides authenticated receipts; a locally computed hash is
  custody evidence, not source authentication.

Public documentation cannot establish these private entitlement and retention
facts. Alpaca's public FAQ describes SIP and historical access conditions;
the applicable customer agreement includes market-data use restrictions and
disclaims guarantees about data accuracy, completeness, and reliability.
Neither page proves this account's terms or grants retention for this research
use. Missing, conflicting, expired, or ambiguous owner evidence means STOP;
preserve the source-only synthetic state.

This protocol is frozen only as a proposal pending independent review. It
does not authorize a request, credential lookup, response opening, local
retention, quarantine change, replay, source substitution, or confirmation
evaluation. Each of those remains outside this documentation checkpoint.

#### Public documentation reviewed

- [Historical bars (single symbol), Alpaca Market Data API v2](https://docs.alpaca.markets/us/reference/stockbarsingle-1)
- [Historical Stock Data: SIP and IEX feeds](https://docs.alpaca.markets/us/docs/historical-stock-data-1)
- [Market Data FAQ: SIP access and symbol mapping](https://docs.alpaca.markets/us/docs/market-data-faq)
- [Corporate Actions API and availability caveat](https://docs.alpaca.markets/us/reference/corporateactions-1)
- [Alpaca Customer Agreement, market data terms](https://files.alpaca.markets/disclosures/library/AcctAppMarginAndCustAgmt.pdf?deviceId=vPa3lspVdDT-Q53kKFs9O7#page=16)

The frozen confirmation window is `[2024-01-01, 2026-01-01)`, requiring all
qualified 2024 and 2025 XNYS sessions. No 2026 confirmation data is admitted or
looked up. Real confirmation data remains unopened pending its separate source
and custody review. The synthetic panels in focused tests are generated in
memory and are not historical observations.

## Rights, action, and benchmark gates

Before any actual data use, documentary evidence must establish the exact
Alpaca product and SIP entitlement, rights for the intended internal research
and reporting, local retention, provider/version/correction scope, and a
source-authenticated manifest bound to retained content or permitted content
digests. Existing PAR6 code is only a strict fake-transport composition seam;
it has no PM acquisition CLI. Its bounded dual-basis design is eight symbols
× two bases, one page per symbol/basis (16 requests maximum), with no retry,
pagination, fallback, or date widening. That bound describes the existing
PAR6 acquisition design only; it is not an added confirmation request rule.
This checkpoint authorizes none of those requests.

`adjustment=all` is a provider-adjusted price view, not a gross total-return
series or proof of executable fills. Any raw-price operational NAV that
accounts for distributions needs complete, separately reviewed corporate-
action custody for all eight symbols. No such action manifest is admitted.
The canonical comparison remains official `SPTR (USD)` gross total return
with its own entitlement, rights, date coverage, version/correction, and
custody qualification. SPTR is not a synthetic GUI prerequisite, and no SPY
proxy is promoted to canonical benchmark status.

This source result grants no provider, account, brokerage, replay, order, or
trading authority. Actual acquisition and replay remain distinct later
checkpoints after independent source review and lawful input admission.

## Focused verification

`tests/portfolio_manager/test_arch149_market_inputs.py` covers the synthetic
warmup wrapper, exact 2024–2025 coverage, rejection of missing or 2026 rows,
one-session shape without completion authority, basis/universe checks, and
content-bound synthetic custody identities. The focused PM gate also ran the
existing historical-research and custody suites:

```text
24 passed
```

The exact command was:

```powershell
F:\AI\ai-trading-bot\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider `
  --basetemp='F:\AI\worktrees\pm-completion-b-market-inputs-evidence-20261202-05\pytest' `
  tests/portfolio_manager/test_arch149_market_inputs.py `
  tests/portfolio_manager/test_historical_research.py `
  tests/portfolio_manager/test_historical_research_custody.py
```

Ruff 0.17.3 check and format-check passed on the two B Python files. The
focused test run used external evidence root
`F:\AI\worktrees\pm-completion-b-market-inputs-evidence-20261202-05`.
Verification used fake in-memory fixtures only; it made no provider call and
did not open real input files.
