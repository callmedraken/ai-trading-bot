# Architecture 152 PM-PAR6 historical research

## Scope

PM-PAR6 C is a source-only, synthetic-testable composition boundary.  It does
not acquire data, read credentials, contact a provider, qualify rights,
establish a benchmark, or enable a broker or live effect.

The fixed market contract is the ordered universe `SPY, QQQ, IWM, EFA, EEM,
TLT, GLD, PDBC`, daily `1D` bars in USD from the half-open interval
`[2016-01-01T00:00:00Z, 2024-01-01T00:00:00Z)`.  The accepted published XNYS
regular-session authority supplies exactly 2,012 sessions per symbol and
price basis.  The provider request uses SIP, `asof=-`, ascending order and a
`10000` limit.  There are exactly 16 requests: one page for each symbol in
each of the two bases, with zero retries and no continuation.

`adjustment=all` is the signal panel.  Its documented semantics are split
price/volume plus cash-dividend and spin-off price adjustments; it is not a
dividend-reinvested total-return NAV.  `adjustment=raw` is the execution panel.
The two panels have independent identities and are never silently merged.

The source implementation reuses the accepted PAR5 strict Alpaca page parser
and request descriptor.  The raw request is the same validated descriptor
with only its explicit adjustment value changed to `raw`.  The PM boundary
accepts an injected response sender returning the existing bounded
`AlpacaHttpResponse`; it retains only nonsecret receipt metadata and never raw
provider response bytes.

## Custody boundary

`HistoricalResearchManifest` binds the exact source HEAD/tree, frozen PM-PAR6
source version, provider request descriptor/version, endpoint parameters,
calendar identity/digest, ordered universe, per-basis counts, response IDs and
body digests, and explicit rights, retention, correction and listing scope.
The PAR5 wire parser validates only response schema, currency, symbol,
timestamps, OHLCV values, and order; it does not verify provider terms,
documentary source version, listing entitlement, correction lineage,
retention, or corporate-action completeness.  Those are owner-gated manifest
facts.  The only representable rights disposition is `OPEN_UNQUALIFIED`, and
every PM-PAR6 C1 manifest is `SYNTHETIC_ONLY`.  Manifest creation is
create-only and readback-verified; it does not make any owner-gated fact or
total-return eligibility true.

No corporate-action stream is admitted by this contract.  The proposed,
documentary-only follow-up scope reserves the explicit eight-symbol universe
and the same `[2016-01-01, 2024-01-01)` bounds, with one page per symbol, 4
MiB per-page and 32 MiB total ceilings, `OPEN_UNQUALIFIED` rights, an owner
terms/version witness, and an all-symbol/all-page completeness requirement.
It makes no request and admits no action page; a future owner gate may reuse
the existing strict action parser only after it is shown compatible with this
scope and its complete action custody is accepted.  This scope is proposed
documentation, not executable infrastructure in PM-PAR6.
Bars alone cannot establish a dividend-reinvested portfolio NAV or canonical
total return.

## Synthetic signal binding

The optional C2 binding reuses the accepted Generation-1 absolute-momentum
compiler with the explicit `63`-session, no-SMA-gate specification.  It is a
descriptive synthetic replay input, not a selected or production candidate.
For each scored completed adjusted session, BUY symbols receive equal active
long-only target weights and SELL symbols receive zero weight; a fixed 2%
minimum cash buffer plus the residual is retained.  This is the frozen
synthetic target craft
`EQUAL_ACTIVE_LONG_FLAT_V1`, not an invented production allocation and not an
optimizer result.

Signal computation uses adjusted closes only.  The shared paper portfolio
frame marks the account with the current raw close and uses the strictly next
XNYS session's raw close as its fill reference.  A completed-session timestamp
of 16:00 America/New_York is used as the synthetic close convention.  Frames
advance by two sessions so the prior next-session close is complete before the
next signal is submitted.  The first 252 sessions are warmup and unscored.
The frames run through the existing shared `PaperPortfolioSimulator`; no
second simulator or optimizer is introduced.

This binding remains synthetic-only and does not reopen G1 campaigns, evaluate
historical candidates, or claim profitability.
