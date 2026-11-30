# Architecture 152 — PM-PAR5 historical data enablement

**Status: blocked at documentary source and custody prerequisites.** This is a
source and rights design only. In this workstream no price rows, provider
pages, benchmark values, candidate outcomes, Arch149 material, final holdout,
retired outcomes, or manifestless quarantined content were opened. No provider
request, credential read, AI call, account/broker access, order, production, or
scheduler effect occurred.

Review date: 2026-11-30. The source worktree is
`F:\AI\worktrees\ai-trading-bot-pm-par5-historical-data`, branch
`codex/pm-par5-historical-data`, at base
`6c8e5bbb7080f5ad4e9975a6835f8b2d02105c6d` / tree
`20c239c7569c46db36f75c18579576a49645fc53`. The accepted executable ancestor
remains `49a4a2a585f1043abf252f35fba8f94cd5fe100e` / tree
`311e39209fab873282e66f5736aa76d6d8923ca4`.

## Decision

There is no exact eligible Architecture 147 daily dataset/custody identity in
the reviewed current records. The PAR4 data inventory identifies the only
local A147-associated candidate as manifestless and quarantined; it is not
admitted. Current source documentation records the fixed eight-ETF contract but
does not authenticate an artifact, source-page manifest, or accepted custody
receipt. Therefore the old candidate cannot be admitted by inference from its
name, source branch, prior campaign reference, or a hash of local file bytes.

The finite replacement below uses the existing per-symbol historical-bars
request and strict parser path as a design reference. It is **not an acquisition
authorization**. The owner must first assemble the documentary rights packet
below, and the exact source, request adapter, custody manifest, benchmark, and
strategy-to-portfolio binding must receive separate review before any request
or row access.

Current records reviewed: [PAR4 data qualification](arch152-pm-par4-data-qualification.md),
[PAR4 data eligibility](arch152-pm-par4-data-eligibility.json),
[PAR4 strategy activation](arch152-pm-par4-strategy-activation.md),
[PAR3 strategy evaluation plan](152-pm-par3-strategy-evaluation-plan.md),
[Project Status](../PROJECT_STATUS.md), and [Current Handoff](../AI_TRADING_BOT_HANDOFF.md).
The bounded status and handoff still agree: exact eligible A147 custody and
SPTR evidence are missing; Arch149 and the final holdout remain sealed.

The reviewed PAR4 eligibility/spec records identify the local candidate only
as an Arch147-associated `dataset.json`, `QUARANTINED_MANIFESTLESS`, with no
dataset or custody ID; they do not give its exact operator path or an adjacent
authoritative manifest location. The PAR3 plan records that its earlier
read-only inventory inspected the first 768 bytes, recognized an early SPY
timestamp, and then stopped; that historical prefix does not establish
identity, is not a custody record, and was not repeated here. The current
handoff names one relevant
metadata listing,
`F:\AI\temp\pm-par3-c1-closeout-integration-bd82cd208a90478389b092102f5cf481\untracked-after.txt`.
I inspected only that names-and-digests listing; it does not identify an
Arch147 `dataset.json` or custody manifest in that integration directory. A
separate direct-child name-only check of `F:\AI\temp` found 97 directories
matching `*arch147*`, none matching `*filtered*`, and no overlap. Those names
did not identify an exact daily filtered-trend data candidate, so I inspected
no child filenames or receipt contents. No recursive scan was made, and no
candidate, report, Arch149, or holdout bytes were opened. The precise operator
storage location and any custody sidecar therefore remain unavailable from the
reviewed current records; keep the candidate quarantined.

## Fixed market-data scope and warmup

The ordered universe remains exactly `SPY, QQQ, IWM, EFA, EEM, TLT, GLD,
PDBC`. The OPEN data interval remains `[2016-01-01T00:00:00Z,
2024-01-01T00:00:00Z)`, daily bars, USD, XNYS sessions. The accepted published
XNYS authority `nyse-published-regular-sessions-2016-2026-v1`, digest
`7129170764896ad87c8110ec83523c234149393ae53739fed3764ed371ade6e1`, has 2,012
sessions in the target interval: 252 in 2016, 251 in 2017, 251 in 2018, 252 in
2019, 253 in 2020, 252 in 2021, 251 in 2022, and 250 in 2023. The first
session is 2016-01-04 and the last is 2023-12-29. Require exactly one valid
bar for every one of those sessions for each ETF; missing sessions, duplicate
dates, inactive-symbol periods, or unexpected dates block the panel. Do not
fill, carry, interpolate, or substitute a symbol.

The maximum family lookback in the blocked PAR4 spec is 252 completed prior
sessions. The exact warmup set is the first 252 accepted XNYS sessions:
2016-01-04 through 2016-12-30. Those bars seed indicators only; they do not
produce strategy returns in this plan, including for shorter-lookback families;
that common warmup keeps the development start and benchmark comparison
unambiguous. A 252-prior-session signal can first be formed on 2017-01-03 from
the completed 2016 observations. Its first executable fill date depends on the
still-unfrozen signal cutoff and fill policy, so no fill date is claimed here.
The exact PAR4 score windows remain development `[2016-01-01, 2022-01-01)`,
then validation `[2022-01-01, 2023-01-01)` and `[2023-01-01, 2024-01-01)`.
Therefore a family requiring the full 252-session seed has at most
`[2017-01-03, 2022-01-01)` available for development scoring; its validation
folds retain the frozen calendar bounds. The family-specific freeze must state
the exact signal/rebalance/fill dates within those windows; a monthly policy,
if later selected, must retain exactly twelve predeclared XNYS month-end
rebalance sessions in each validation fold. Do not move the data start earlier,
change the folds, or count warmup observations as candidate outcomes to
compensate.

For the existing v2 bars endpoint, retain the half-open logical range while
expressing the provider's inclusive end as
`2016-01-01T00:00:00Z` through
`2023-12-31T23:59:59.999999Z`. Bars are dated by their New York session date;
the last expected daily bar is 2023-12-29. No 2024+ ETF or benchmark data may
be requested, staged, or opened. The accepted XNYS calendar resource is
metadata only and does not admit price data. The live [historical-bars
reference](https://docs.alpaca.markets/us/reference/stockbars) documents an
inclusive interval, a 1–10,000 page limit that can return fewer rows, and a
continuation token that must be checked even with a one-symbol query.

## Price basis, actions, and vintage

The existing A147 `ALPACA_ALL_ADJUSTED_PRICE_V1` contract means split-adjusted
price and volume plus cash-dividend and spin-off price adjustments. It is not a
gross total-return series and defines no dividend-reinvestment formula.
Treating it as an executable fill basis or as total-return portfolio NAV would
conflate signal normalization with tradable prices and dividend accounting.
Alpaca's [historical-bars reference](https://docs.alpaca.markets/us/reference/stockbars)
defines `raw`, `split`, `dividend`, `spin-off`, and `all` adjustments and the
continuation-token field. Alpaca's [historical-data FAQ](https://docs.alpaca.markets/us/docs/market-data-faq)
defines `asof=-` as disabling ticker/name mapping. Its [November 2026 adjustment
changelog](https://docs.alpaca.markets/us/v1.1/changelog/2026-11-02-adjustment-8f7882f)
records the current parameter serialization. Verify that the reviewed request
wrapper emits a value accepted by the live endpoint before any later request.

If a later reviewed policy uses adjusted prices for indicators, request two
separate, explicitly identified daily price panels for the exact same dates:

- `adjustment=all` for signal features, preserving the provider's split,
  cash-dividend, and spin-off adjustment semantics;
- `adjustment=raw` for execution-price inputs. Fill prices, if any, must come
  from the raw bar basis and a separately frozen signal-to-fill timing rule.

`adjustment=all` is the provider's current adjusted historical view at capture
time. It does not reproduce an immutable bar version that was available to an
operator on each historical signal date. Record the extraction time, exact
request semantics, response hashes, provider request IDs, and any available
correction lineage. Do not describe a current revised bar file as point-in-time
signal-vintage evidence. If a selected family requires first-published or
historically as-known adjusted data and the source cannot supply that version,
stop before row access and mark that family unsupported by this source.

A raw-price portfolio return that accounts for distributions requires an
accepted corporate-action record for the full eight-symbol OPEN interval. The
current reusable Arch146 acquisition kernel has a corporate-actions stream,
but it is hardcoded to SPY and `[2016-01-01, 2026-10-24)`, with 1,000-page and
64-MiB stream ceilings and two-partition custody semantics. That is not a
reusable eight-symbol A147 sidecar contract; adapting it would be a separate
reviewed source change. The proposed 16 bars GETs below do not fetch corporate
actions. Before any replay whose NAV policy accounts for dividends, require a
complete, separately vetted archived action manifest covering all eight
symbols and `[2016-01-01, 2024-01-01)`, including the action types, effective
dates, cash amounts or split ratios, symbol mapping, source/version, rights,
and content digest needed by the frozen accounting policy. No such exact
manifest is currently admitted. Without it, no raw-price portfolio NAV replay
or canonical total-return comparison is ready. A price-only experiment would
need its own explicit policy and still could not be reported as outperforming
SPTR gross total return.

## Finite ETF replacement plan — bars only

The existing code already has a source-specific request/parser foundation in
[`filtered_trend_data.py`](../../src/trading_bot/experiments/filtered_trend_data.py)
and an injected one-attempt HTTPS boundary in
[`alpaca_http.py`](../../src/trading_bot/market_data/alpaca_http.py). The
current filtered-trend request is fixed to 2016–2023 and `adjustment=all`; its
acquirer permits up to 10,000 pages per symbol. That wide loop is not the
proposed PAR5 request ceiling. A narrowly reviewed request value/wrapper would
need to expose the two selected adjustment values and enforce the following
limits before any later invocation:

1. Use one symbol per request in the frozen symbol order, with
   `timeframe=1Day`, `feed=sip`, `currency=USD`, `asof=-`, `sort=asc`, the exact
   interval above, and `limit=10000`.
2. Request `adjustment=raw` and `adjustment=all` separately. This is 16 bars
   GETs maximum: 8 symbols × 2 price bases. Each request is one page only; the
   first request has no `page_token`, and `next_page_token` must be `null`.
3. The limit is 10,000 bars per one-symbol query; the accepted calendar
   requires 2,012. A non-null page token, any partial page, unexpected count,
   extra symbol, non-USD response, schema drift, or missing XNYS session is
   `STOP`. Do not continue pagination, retry, widen a date range, or substitute
   a feed after that result.
4. Keep the current project transport's one-attempt/no-retry behavior, 15-second
   socket-operation timeout, and 4-MiB response-body ceiling. The 16 bars pages
   have a maximum aggregate response body of 64 MiB. Any HTTP failure, timeout,
   ambiguous response, or partial set consumes the reviewed attempt; no
   automatic retry or resume is part of this plan.

One symbol per request avoids the API's page limit applying across several
symbols and makes the expected 2,012 rows independently checkable for each
price basis. Do not use `alpaca-py`'s default full-pagination path for this
finite one-page contract: at the pinned public version its default is to fetch
and merge pages, while its historical client constructor does not expose the
base client's retry setting. The repository's existing one-attempt transport
is a closer fit; the proposed wrapper and permissions still require review.

These are ceilings for **bars only**. They authorize no request in this
checkpoint. They do not bound an action sidecar, SPTR request, account/plan
inspection requiring credentials, or a new provider's pagination. Each such
source needs an independently documented request ceiling and rights review.

## Open-only custody record required

The current `MultiAssetDataset` has a deterministic semantic identity and
create-only writer, but the A147 local data object does not itself bind the
original provider response pages or an accepted source/custody manifest. The
old manifestless file stays quarantined. Do not recover its identity by
parsing bars or by reconstructing a manifest from result files.

Any later replacement needs one OPEN-only, versioned source receipt and
custody manifest before the dataset can be admitted. It must bind, at minimum:

- the exact ordered universe, timeframe, half-open interval, XNYS authority
  identity/digest, per-symbol 2,012-session expected and observed counts,
  first/last session, and zero missing/duplicate/out-of-range rows;
- separate raw and adjusted dataset identities, schemas, adjustment meanings,
  retrieval timestamp, `asof` semantics, source endpoint, feed/currency/sort,
  parser version, exact source commit/tree, deterministic semantic digest,
  byte length, and SHA-256;
- for each permitted provider page, a canonical nonsecret request descriptor,
  response status and media type, provider request ID, capture timestamp,
  page byte length and SHA-256, and terminal `next_page_token=null` evidence;
- the accepted rights/entitlement evidence reference and the permitted local
  retention period for every retained raw and normalized artifact; no keys,
  secrets, authorization headers, or raw credentials;
- separate warmup and scored-period labels, with the warmup excluded from
  candidate metrics, and an explicit `OPEN` partition label. Do not create or
  inspect a 2024+ partition to complete a two-partition schema.

Use the current create-only data writer and a fresh unique external `F:\AI\temp`
directory if a future reviewed acquisition is authorized. Hashes establish
local fixity; they do not by themselves authenticate a provider source or grant
data rights. The source receipt must be tied to the official HTTPS endpoint and
request IDs, then independently reviewed. If applicable terms do not allow the
required local retention or source evidence, stop; do not assume a new bespoke
license is necessary where the existing standard agreement already permits
the intended personal offline use.

## SPTR benchmark routes and evidence checklist

The benchmark target remains the official S&P Dow Jones Indices S&P 500 Total
Return USD gross series, `SPTR (USD)`. It is distinct from `SPX` price return,
SPY, the FRED `SP500` price index, and a reconstructed constituent portfolio.
The required benchmark package is daily official close levels for the same
2,012 XNYS sessions, plus exactly the 2015-12-31 prior-close baseline; its
latest allowed close is 2023-12-29. Compute simple close-to-close returns as
`level[t] / level[previous XNYS close] - 1`. Do not add dividends again, carry
missing closes, or read 2024+ values. Align benchmark metrics to the selected
family's actual scored sessions after warmup.

| Route | Current assessment | Documentary proof before use |
|---|---|---|
| Already-entitled source or S&P subscription | Preferred if an existing account already has the exact SPTR USD gross history. No such entitlement or series is established in the current records. | Account/subscription entitlement and applicable contract; exact SPTR variant/currency; daily close convention; 2015-12-31 baseline through 2023-12-29; version/as-of and correction lineage; local raw/normalized retention; internal research, derived analytics, and nonredistributed report rights; source-authenticated delivery manifest and payload digest. |
| Lawful third-party distributor | S&P DJI says its indices are available through leading data vendors. A named route worth checking is Bloomberg: a public [SEC-filed issuer disclosure](https://www.sec.gov/Archives/edgar/data/19617/000121390026045213/ea0285802-17_424b2.pdf) identifies the S&P 500 Total Return Index under Bloomberg ticker `SPTR`. This is exact product/ticker evidence, not proof of current terminal access or downloadable daily-close entitlement. No vendor is selected or contacted here. | Distributor's authority/chain to S&P DJI and an account-specific product entitlement; the exact Bloomberg `SPTR` USD gross field, daily history and 2015-12-31 baseline; close convention, version/corrections, storage, derived-metric and report rights; authenticated manifest. The public filing does not document the current Bloomberg catalog package, date depth, payload format, correction lineage, or reuse rights. |
| S&P DJI direct delivery | S&P describes SPICE, API, and SFTP delivery options, including historical end-of-day index levels. This is the cleanest source authority if an existing license already covers the scope; no license, quote, or delivery is verified here. | Executed or already-active license and entitlement covering SPTR (USD), this date range/frequency, internal research/backtesting, local retention, derived comparisons, and intended reports; source-authenticated manifest with index ID, currency, exact sessions, version/corrections, precision, close convention, bytes, and digest. No purchase or vendor contact is authorized. |

S&P's [licensing page](https://www.spglobal.com/spdji/en/about-us/data-index-licensing/)
describes SFTP, SPICE, and third-party-vendor routes, and its [API page](https://www.spglobal.com/spdji/en/landing/topic/api-data-solutions/)
describes historical end-of-day index levels. The official [risk-control parameters](https://www.spglobal.com/spdji/en/documents/additional-material/sp-risk-control-indices-parameters.pdf)
identify the S&P 500 Total Return as `SPTR (USD)`; the exact gross variant and
delivered identifier still must be confirmed in the entitled product. The
public S&P [terms](https://www.spglobal.com/en/terms-of-use) say SPDJI data is
subject to use restrictions, including derived-data and onward-use limits.
A public index page or marketplace preview is not a local-retention license.
Do not impose a new license if an existing subscription's terms already
authorize this personal offline use; verify that actual agreement and any
additional source terms instead.

If SPTR is unavailable or existing rights do not cover the work, the concrete
fallback to submit for a separate design review is an aligned **SPY ETF
shareholder total-return comparator**: use only later-admitted raw SPY daily
closes plus a source-authenticated SPY split and cash-distribution manifest;
reinvest each per-share cash distribution at the ex-date close, apply splits
in share units, and calculate close-to-close returns on the same scored XNYS
sessions. This comparator would reflect SPY fund expenses, tracking difference,
and market-price premiums/discounts; it is not SPTR gross index performance.
Its predeclared simple-return rule would be
`(close[t] + distribution_per_share[t]) / close[previous XNYS session] - 1`,
with distributions and split quantities mapped into consistent per-share
units.
Its own data rights, distribution mapping, reinvestment rule, price source, and
transaction-cost convention still require review. It could support only a
clearly labeled relative-to-SPY exploratory comparison; it cannot satisfy the
canonical SPTR benchmark gate or establish canonical outperformance. No proxy
is selected or admitted in this checkpoint.

## Owner's documentary preflight

Before any provider or row operation, the owner should obtain and retain only
nonsecret documentary evidence for the following checks:

1. The exact Alpaca account/product market-data status and accepted current
   terms, including whether historical SIP daily bars for these dates are
   available under that existing subscription; applicable CTA/UTP and NYSE or
   Nasdaq subscriber status; professional/nonprofessional classification;
   personal/noncommercial research use; and the actual local retention,
   internal analysis, and derived-report permissions. Never share keys or
   credentials. Alpaca's [posted general terms](https://files.alpaca.markets/disclosures/library/TermsAndConditions.pdf)
   describe market data within service content and personal/noncommercial use;
   use the current account and market-data terms to determine whether those
   general statements apply to this exact subscription and storage scope.
2. If Alpaca's existing terms do not cover the intended use, identify an
   already-entitled lawful distributor whose standard terms do. Do not require
   a bespoke license by default, do not purchase, and do not contact providers
   from this checkpoint.
3. Prove all eight ETFs' listing/effective availability for every expected
   session from provider or issuer metadata. Confirm the source can provide
   both requested price bases and the required current-vintage/correction
   disclosure without probing an API.
4. Locate a complete separately vetted archived corporate-action manifest for
   the eight-symbol period if the planned NAV includes distributions. If none
   exists, leave replay blocked and request a distinct source/operator design
   review; the existing SPY-only Arch146 stream is not a substitute.
5. Establish an already-entitled source for exact SPTR USD gross daily closes
   and the 2015-12-31 baseline, or record that no canonical benchmark is
   available. No API request, subscription change, purchase, or vendor contact
   occurs in this preflight.

If any term, entitlement, source identity, calendar coverage, symbol lifecycle,
action manifest, correction vintage, or benchmark field is unknown, retain the
blocked state. Rights evidence does not itself authorize an acquisition, and
an acquired file does not itself authorize strategy evaluation.

## Existing strategy and portfolio path

Source-only inspection confirms that the repository has deterministic
candidate and portfolio foundations, but no accepted Arch147/G1 signal-to-
shared-portfolio binding:

- [`ai_strategy_discovery_generation1.py`](../../src/trading_bot/experiments/ai_strategy_discovery_generation1.py)
  evaluates proposed signals into independent per-symbol/regime cells. Its
  result type does not create one diversified portfolio. A prior one-shot G1
  discovery/validation invocation is consumed and must not be reopened.
- [`historical.py`](../../src/trading_bot/experiments/historical.py) exposes
  `HistoricalExperimentRunner` over `MultiSymbolHistoricalDataResult`, explicit
  rebalance timestamps, an initial state, and variants. The
  [`grid.py`](../../src/trading_bot/experiments/grid.py) variant axes concern
  rolling-window and optimizer parameters; they do not bind a G1 signal family.
- [`historical_scenarios.py`](../../src/trading_bot/portfolio/historical_scenarios.py)
  and [`mean_cvar.py`](../../src/trading_bot/portfolio/mean_cvar.py) supply
  historical return scenarios and deterministic mean-CVaR portfolio
  optimization. They do not select or translate an Arch147 signal into a
  portfolio rule.
- [`research_candidate.py`](../../src/trading_bot/experiments/research_candidate.py)
  binds a candidate to a completed report, experiment result, selected variant,
  source HEAD/tree, and stable identity. The walk-forward qualification in
  [`research_candidate_walk_forward.py`](../../src/trading_bot/experiments/research_candidate_walk_forward.py)
  requires a separately frozen selection policy. Neither module generates or
  evaluates a candidate.

The smallest plausible follow-up is one explicit, typed binding from a single
reviewed signal family to the existing multi-symbol portfolio target path,
preserving ordered symbols, signal timestamps, raw execution prices, portfolio
constraints, source/data identities, and deterministic output. Its exact
fields cannot be frozen until the family, data basis, action accounting, and
rebalance/fill policy are selected. First prove compatibility with the current
runner; if a concrete gap remains, Sol reviews only that one adapter boundary.
Do not add a second simulator, manually invent target weights, map trend scores
to expected returns without policy, create candidates, or implement a
speculative optimizer in this checkpoint.

## Public source review at immutable revisions

Before proposing a substantial custom request or portfolio path, the following
actual public code, focused tests, and `LICENSE` files were read at the exact
commit shown. No third-party code was executed, installed, or copied. These
software licenses do not grant market-data rights.

| Repository and exact review ref | License at that ref | Source and test paths reviewed | Pattern adopted or rejected |
|---|---|---|---|
| [`alpacahq/alpaca-py`](https://github.com/alpacahq/alpaca-py/commit/bcb514051ed51e7a4be0c1ff28a11a3441d1b063), `bcb514051ed51e7a4be0c1ff28a11a3441d1b063` | [Apache-2.0 LICENSE](https://github.com/alpacahq/alpaca-py/blob/bcb514051ed51e7a4be0c1ff28a11a3441d1b063/LICENSE) | [`alpaca/data/historical/stock.py`](https://github.com/alpacahq/alpaca-py/blob/bcb514051ed51e7a4be0c1ff28a11a3441d1b063/alpaca/data/historical/stock.py), [`alpaca/common/rest.py`](https://github.com/alpacahq/alpaca-py/blob/bcb514051ed51e7a4be0c1ff28a11a3441d1b063/alpaca/common/rest.py), [`tests/data/test_historical_stock_data.py`](https://github.com/alpacahq/alpaca-py/blob/bcb514051ed51e7a4be0c1ff28a11a3441d1b063/tests/data/test_historical_stock_data.py), [`tests/common/test_rest.py`](https://github.com/alpacahq/alpaca-py/blob/bcb514051ed51e7a4be0c1ff28a11a3441d1b063/tests/common/test_rest.py) | Adopt explicit endpoint parameters, one-symbol request clarity, page-token semantics, and the SDK's request tests as review references. Reject default full pagination and automatic 429 retries for this one-page/no-retry plan. `tests/common/test_rest.py` demonstrates that retries occur by default; the stock historical client constructor does not surface the base client's retry setting. The repository's one-attempt transport is the closer local fit. |
| [`QuantConnect/Lean`](https://github.com/QuantConnect/Lean/commit/c1c7ef32ed2cbcf65c7b81ad73d7f70bce97a3fb), `c1c7ef32ed2cbcf65c7b81ad73d7f70bce97a3fb` | [Apache-2.0 LICENSE](https://github.com/QuantConnect/Lean/blob/c1c7ef32ed2cbcf65c7b81ad73d7f70bce97a3fb/LICENSE) | [`Algorithm/QCAlgorithm.Framework.cs`](https://github.com/QuantConnect/Lean/blob/c1c7ef32ed2cbcf65c7b81ad73d7f70bce97a3fb/Algorithm/QCAlgorithm.Framework.cs), [`Algorithm.Framework/Portfolio/EqualWeightingPortfolioConstructionModel.py`](https://github.com/QuantConnect/Lean/blob/c1c7ef32ed2cbcf65c7b81ad73d7f70bce97a3fb/Algorithm.Framework/Portfolio/EqualWeightingPortfolioConstructionModel.py), [`Tests/Algorithm/Framework/Portfolio/EqualWeightingPortfolioConstructionModelTests.cs`](https://github.com/QuantConnect/Lean/blob/c1c7ef32ed2cbcf65c7b81ad73d7f70bce97a3fb/Tests/Algorithm/Framework/Portfolio/EqualWeightingPortfolioConstructionModelTests.cs), [`Tests/Algorithm/Framework/QCAlgorithmFrameworkTests.cs`](https://github.com/QuantConnect/Lean/blob/c1c7ef32ed2cbcf65c7b81ad73d7f70bce97a3fb/Tests/Algorithm/Framework/QCAlgorithmFrameworkTests.cs) | Adopt the clear signal/insight → portfolio targets → risk adjustment → execution separation and focused multi-symbol target tests. Reject importing its event-driven framework or assuming equal weights/long-short bias: PAR4 still needs explicit long-only, cash, concentration, turnover, and fill rules. |
| [`microsoft/qlib`](https://github.com/microsoft/qlib/commit/54355232463878d2eebb91fe0ee5fa7fa1f5976c), `54355232463878d2eebb91fe0ee5fa7fa1f5976c` | [MIT LICENSE](https://github.com/microsoft/qlib/blob/54355232463878d2eebb91fe0ee5fa7fa1f5976c/LICENSE) | [`qlib/contrib/strategy/signal_strategy.py`](https://github.com/microsoft/qlib/blob/54355232463878d2eebb91fe0ee5fa7fa1f5976c/qlib/contrib/strategy/signal_strategy.py), [`qlib/contrib/evaluate.py`](https://github.com/microsoft/qlib/blob/54355232463878d2eebb91fe0ee5fa7fa1f5976c/qlib/contrib/evaluate.py), [`qlib/workflow/record_temp.py`](https://github.com/microsoft/qlib/blob/54355232463878d2eebb91fe0ee5fa7fa1f5976c/qlib/workflow/record_temp.py), [`tests/test_all_pipeline.py`](https://github.com/microsoft/qlib/blob/54355232463878d2eebb91fe0ee5fa7fa1f5976c/tests/test_all_pipeline.py), [`tests/backtest/test_soft_topk_strategy.py`](https://github.com/microsoft/qlib/blob/54355232463878d2eebb91fe0ee5fa7fa1f5976c/tests/backtest/test_soft_topk_strategy.py) | Adopt separate signal artifacts and an explicit signal-to-simulator/portfolio-analysis stage, plus unit and integrated-path testing. Reject the ML/CSI 300/top-k/dropout portfolio setup, its trade-price and cost defaults, and its experiment registry as PAR5 requirements. |

Technical review of upstream patterns informs design only; code reuse, library
installation, external execution, data access, credentials, or effect authority
requires its own review.

## Reopen conditions and stop state

Reopen only when all applicable items exist: an exact source and current rights
packet; an accepted open-only receipt/custody manifest; full per-symbol XNYS
coverage and lifecycle evidence; the complete action manifest if distributions
are modeled; a licensed SPTR USD gross package or a separate proxy decision;
and a Sol-reviewed deterministic signal-to-portfolio binding plus fully frozen
policy. Then review the exact request code and one-shot bounds before any
separate authorized operator action. Any missing right, unknown data vintage,
unexpected page token, missing session/action, benchmark mismatch, or candidate
family incompatibility is STOP. No same-plan retry or silent replacement is
permitted.

No market-data request, report, candidate, or strategy outcome was created in
this checkpoint. The current state remains `BLOCKED_DATA_AND_BENCHMARK`; all
candidate, provider, credential, account, broker, production, scheduler, and
order counters remain zero.
