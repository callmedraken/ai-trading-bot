# PM-PAR6 historical research validation boundary

## Current result

PM-PAR6 C provides only reusable source contracts and fake-transport tests.
No real Alpaca request, credential access, provider observation, corporate
action acquisition, benchmark subscription, or account effect is authorized
or performed.  A composed fixture and its manifest remain synthetic-only.

## C1 fixed bars contract

The exact ordered universe is:

`SPY, QQQ, IWM, EFA, EEM, TLT, GLD, PDBC`.

Both price panels use `1D`, SIP, USD, `asof=-`, ascending order and the
half-open range `[2016-01-01T00:00:00Z, 2024-01-01T00:00:00Z)`.  The provider
end is represented as `2023-12-31T23:59:59.999999Z`.  The published XNYS
authority contributes 2,012 sessions per symbol and basis, for 16 requests and
32,192 bars total.  Every request is one page with a `10000` limit.  Any
non-null continuation token, incomplete coverage, unexpected symbol, date,
currency, malformed price, or response-schema failure fails closed
immediately; retries, pagination, fallback sources and widening the range are
prohibited.  The wire parser does not verify provider terms, documentary
source version, listing entitlement, correction lineage or retention.  Those
facts remain an owner-gated manifest requirement, with the frozen source
version and fixed correction/listing/action scopes checked by custody.

The adjusted panel is strictly a signal view under Alpaca `adjustment=all`.
It does not include a dividend-reinvestment calculation.  The raw panel is
strictly for the synthetic execution-price view.  The manifest records hashes,
request IDs and nonsecret descriptors, never provider body bytes or secrets.

## C2 synthetic-only replay

The accepted G1 absolute-momentum `63`/`NONE` compiler produces completed-
session signal traces from the adjusted panel.  A typed long-only equal-active
target with a fixed 2% minimum cash buffer is created for each scored trace.
The first 252 XNYS sessions are
warmup; later frames use a 16:00 America/New_York completed-session timestamp,
current raw close for account risk valuation, and the next session's raw close
for the fill reference.  Frames are spaced by two sessions to preserve the
existing shared simulator's completed-fill ordering.  A small paper-only
request can be run through the existing `PaperPortfolioSimulator` with its
single account ledger.  No optimizer output, winner, candidate, profitability
claim, or production weight is produced.

## C3 benchmark and rights owner gate

The canonical benchmark gate remains a licensed `SPTR (USD)` gross total-return
baseline covering `2015-12-31` through `2023-12-29`.  If that exact licensed
baseline is unavailable, an exploratory dividend-reinvested SPY contingency
may be documented separately with scored dates, distributions, fees,
execution, and differences.  The contingency is not canonical outperformance
evidence and does not grant permission to evaluate candidates.

The owner gate must independently establish provider terms/availability,
retention, listing/correction scope, complete corporate-action custody for any
distribution-aware NAV, and benchmark rights.  Until those facts are accepted,
the only valid state is synthetic-only and blocked for real historical
evaluation.

The proposed corporate-action follow-up scope is documentary-only in this
checkpoint: it replaces the retired SPY-only shape with the eight-symbol
`SPY, QQQ, IWM, EFA, EEM, TLT, GLD, PDBC` scope and `[2016-01-01,
2024-01-01)` bounds, one page per symbol, 4 MiB per-page/32 MiB total ceilings,
`OPEN_UNQUALIFIED` rights, explicit owner terms/version, and complete
all-symbol/all-page custody.  It performs no action request and does not
qualify distributions or total return; no executable action-plan contract is
introduced in PM-PAR6.

## Focused verification

The focused gate completed `23 passed`: 22 PM-PAR6 tests across the three PM
test modules plus the existing bounded stdlib Alpaca transport
fake-connection test.  It used the canonical repository interpreter, disabled
pytest cache, and a fresh external root
`F:\AI\temp\pm-par6-c-27a44285-4c1c-4d20-a8c2-0d9eb58c289f`, with the new
child basetemp
`pytest-25d96688-4f79-4398-883b-6d0ff0a3139c`; JUnit evidence is
`focused.xml` and import proof is `imports.txt` in that root.  The import
proof records the actual paths for `historical_research.py`,
`historical_research_custody.py`, `historical_signal_binding.py`, and the
bounded `alpaca_http.py`.  Ruff check, Ruff format check, and
`git diff --check` passed.  No provider request or credential lookup is part
of this evidence.
