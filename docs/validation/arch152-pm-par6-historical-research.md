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
currency, version, response schema, correction scope or listing scope fails
closed immediately; retries, pagination, fallback sources and widening the
range are prohibited.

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
