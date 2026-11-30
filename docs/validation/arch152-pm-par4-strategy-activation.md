# Architecture 152-PM-PAR4 Strategy Activation — blocked preregistration

**Status:** `BLOCKED_PREREGISTRATION`; executable evaluation freeze absent.
This record freezes only the data-independent boundaries that can be reviewed
without inspecting candidate or return rows. It authorizes no evaluation.

## Current decision

The strategy workstream ran **zero candidate evaluations**. The survivor count
is **undetermined**, not zero. This workstream inspected source and design
contracts only; it did not open a strategy dataset, candidate outcome, return
row, final holdout, Arch149 record, or the quarantined manifestless PAR3 file.
It made no provider, AI, credential, account, broker, scheduler, production, or
trading request.

No admitted daily multi-asset dataset and no licensed, source-qualified S&P 500
TOTAL_RETURN benchmark series/manifest are currently available. The available
contracts also do not connect the closed long-horizon discovery proposals to a
portfolio-level historical simulator:

| Existing path | Exact current capability | PAR4 disposition |
| --- | --- | --- |
| Arch137 candidate lifecycle + Arch138 qualification | Binds one explicitly selected completed report variant; the walk-forward qualification requires rank 1 in every fold and applies an explicit fold-count, return, drawdown, and equal-test-window policy. | Reusable evidence contracts; candidate lifecycle does not generate or evaluate a portfolio strategy. No candidate was built. |
| Arch147 filtered-trend grid | Thirty frozen daily signal configurations over eight ETFs. Each evaluation runs a separate one-symbol account per ETF/regime; its return, drawdown, costs, turnover, and buy-and-hold diagnostics are per cell. | Exact fixed-universe/configuration reference only. It does not produce one diversified portfolio’s allocations, concentration, or portfolio return. Its `adjustment=all` price series is not exact total return. |
| Arch147 Generation-1 proposal generator | `frozen_generation1_specs()` produces 22 ordered specs: 6 moving-average, 6 Donchian, 6 absolute-momentum, and 4 multi-horizon proposals. The evaluator still produces independent per-symbol cells. Prior one-shot G1 discovery/validation is consumed. | Contract inspection only. Do not reopen the prior G1 campaign or describe its per-symbol cells as a shared portfolio replay. The 22 proposal ceiling is conditional and separate from execution. |
| Historical experiment grid + multi-symbol runner | `HistoricalExperimentGridGenerator` varies rolling-window observations, cash return, risk aversion, proposal confidence, and trading-enabled state. `HistoricalExperimentRunner` simulates a multi-symbol optimized portfolio and retains return, drawdown, costs, turnover, allocation drift, orders/fills, and risk diagnostics. | The only inspected existing path with portfolio-level simulation metrics, but its variants are optimizer/runtime parameters; no accepted binding connects them to the Arch147/G1 long-horizon strategy families. Do not invent that binding here. |
| Historical walk-forward, aggregate, and stability analyzers | Repeated train/rank/test evaluation with exact folds, retained per-fold reports, caller order, aggregate and stability diagnostics. | Reusable only after an exact candidate family, portfolio simulator, data, folds, ranking policy, and thresholds are frozen. These components do not supply those decisions. |
| Architecture 142 strategy-native path | Deterministic single-symbol RAW daily `MovingAverageCrossoverStrategy`/1.0.0 backtest and walk-forward evidence. | Not a diversified ETF family and not an all-adjusted multi-asset path. |
| Architecture 145 robustness | Robustness/stress and positive eligibility contracts are bound to the single-symbol strategy; the qualification design also has a final-holdout stage. | No holdout access is permitted here; not a PAR4 portfolio evaluator. |
| PM recommendation/evidence path | `AIResearchStrategy` consumes an admitted snapshot and fake structured provider by default. `QualifiedBenchmarkEvidence` binds one descriptive S&P 500 TOTAL_RETURN fact to that snapshot. | No historical replay or benchmark time series; it explicitly makes no outperformance claim. No external AI call is permitted. |

The machine-readable blocked preregistration, including current base,
existing generator ceilings, missing inputs, family-specific data contracts,
and reopen conditions, is [arch152-pm-par4-strategy-spec.json](arch152-pm-par4-strategy-spec.json).

## Data and benchmark boundary

The data inventory identifies no dataset admitted for this daily portfolio
workstream:

- Arch148 is a conditional technical/custody candidate under its sparse 5-minute
  QQQ/TQQQ/SQQQ contract, with explicit missing slots and a sealed 2024+ final
  holdout. Reuse rights for this distinct PM campaign and ongoing local
  retention are not established; do not open its content. It does not satisfy
  this daily 8-ETF scope. Its consumed failed attempts remain immutable.
- Arch150 D1R is sparse 1-minute SPY/QQQ custody evidence, not a reusable
  strategy P&L path; its earlier attempts and one-shot discovery/validation are
  consumed.
- The PAR3-associated Arch147 `dataset.json` has no admitted manifest/custody
  binding and remains quarantined. No content access is requested or permitted.
- Arch146 has no accepted data/custody admission. Its design is single-symbol
  SPY RAW price-return, not this multi-asset total-return comparison.
- Arch149 remains sealed. No final-holdout bytes or retired outcomes are used.

The future benchmark target is the official S&P Dow Jones Indices S&P 500 Total
Return USD series (`SPTR`, gross dividend reinvestment), not price-return `SPX`,
SPY, or FRED's price-only `SP500`. A future data package must bind daily official
close levels on the XNYS calendar and use simple close-to-close returns
`level[t] / level[previous XNYS close] - 1`, with no dividend add-back, carry,
or fill. It must cover each identical development/validation window and fold,
including the exact prior close used for the first return. A written license
must permit internal research, local storage/retention, and derived analytics.
The official [S&P DJI data licensing page](https://www.spglobal.com/spdji/en/about-us/data-index-licensing/),
[S&P index parameter reference](https://www.spglobal.com/spdji/en/documents/additional-material/sp-risk-control-indices-parameters.pdf),
and [index terms](https://www.spglobal.com/spdji/en/documents/legal/dow-jones-indexes-terms-conditions.pdf)
do not replace the written license required for this stored local research.
[FRED's SP500 series](https://fred.stlouisfed.org/series/SP500/downloaddata)
is price-only and is rejected. This is a conditional target definition only:
no license, benchmark manifest,
qualified series, or performance comparison exists today.

## Frozen boundaries and open policy fields

The data-independent boundaries frozen here are:

- Target universe, in the existing Arch147 order: `SPY, QQQ, IWM, EFA, EEM,
  TLT, GLD, PDBC`. This is a target only; it does not admit the quarantined
  file, prove source coverage, or authorize a substitute universe.
- Target market history is daily USD ETF data over `[2016-01-01,
  2024-01-01)`. A future source must establish exact session, currency,
  adjustment/vintage, coverage, and rights semantics for every selected family.
- Target research split is development `[2016-01-01, 2022-01-01)`, then two
  validation folds `[2022-01-01, 2023-01-01)` and `[2023-01-01, 2024-01-01)`.
  Each test window is 365 days. If a monthly schedule is selected by the later
  family-specific freeze, each fold must retain exactly twelve predeclared
  XNYS month-end rebalance sessions. These are target boundaries only; they do
  not establish rows or an executable schedule.
- Final holdout starts at `2024-01-01T00:00:00Z` and remains sealed and unopened.
- Offline deterministic work only. No provider/credential/account/broker,
  external AI, scheduler, production, promotion, or trading effects. Do not
  rerun consumed campaigns. Missing observations remain unavailable; never
  impute, forward-fill, substitute zero, or expand a universe after outcomes.
- Preserve declared caller order. Use explicit UUID5 semantic identities.
  The current authorized candidate-evaluation ceiling is zero; the survivor
  count remains undetermined. The conditional proposal ceilings (22 for G1 or
  30 for the Arch147 grid) are not evaluation counts and authorize no candidate
  construction or execution.

No candidate family or portfolio-level binding is frozen for execution. The
following fields remain open and must be bound in a later reviewed executable
specification before any candidate or outcome rows are opened: exact admitted
dataset/partition/custody IDs and digests; family and version; existing
candidate generator and ordered parameter set; candidate budget and seed (or
an explicit deterministic no-seed proof); signal/rebalance/fill cadence; exact
commission, spread/slippage, corporate-action, risk, exposure, cash, allocation,
concentration and turnover policies; missing-data validity rules; exact
benchmark source/version/license and alignment; risk-free assumption if a
risk-adjusted metric is requested; fold/report metric definitions; ranking,
threshold, stability, sensitivity, tie, and overfitting rules; and an existing
entry point that produces the required portfolio-level evidence for that exact
family. No speculative engine or adapter is part of PAR4.

## Reopen conditions

Reopen this workstream only when A supplies, before any outcome access:

1. An exact immutable admitted OPEN multi-asset daily dataset and partition
   manifests, custody/admission evidence, source and adjustment identities,
   rights, and complete aligned coverage for the target universe and proposed
   development/validation windows. Prove each ETF symbol's effective
   availability/lifecycle over the windows; constituent membership and
   fundamentals are unnecessary unless the selected family uses them. Any
   missing session remains a blocker.
2. A qualified licensed `SPTR (USD)` total-return benchmark manifest and series
   with exact daily close convention, XNYS calendar, prior-close linkage, and
   complete aligned coverage. A candidate price-return proxy does not satisfy
   this condition.
3. A reviewed existing-path decision showing that the selected family,
   candidate generator, and multi-asset portfolio evaluator are compatible. If
   eligible inputs and the frozen family expose a concrete necessary evaluator
   deficiency, stop for Sol to review the smallest reusable correction as a
   separate bounded step. Do not implement speculative infrastructure before
   that evidence and review.
4. A new versioned executable freeze that resolves every open policy field,
   preserves the final holdout boundary, and receives Sol's review before the
   first row/outcome read. Only then may the bounded existing offline entry
   point run once under that exact specification.

Any manifest, source, benchmark-rights, coverage, calendar, evaluator, or
candidate-family mismatch is STOP. No same-plan retry, scope expansion, or
holdout inspection is permitted.

## Verification and evidence

This document and the JSON spec are design artifacts. They do not constitute
data admission, a candidate campaign, a validation PASS, qualification,
survivors, promotion, or readiness. Before publication, validate JSON parsing
and deterministic spec identity, check the exact two-file diff, and perform the
canonical docs-only admission on the final exact combined candidate as directed
by Sol. No local FULL/ROBINHOOD run is appropriate for this docs-only blocked
checkpoint.

## Source contracts inspected

- [Arch137 candidate lifecycle](../architecture/137-research-candidate-lifecycle-foundation.md)
- [Arch138 walk-forward qualification](../architecture/138-research-candidate-walk-forward-qualification.md)
- [Arch142 native evaluation](../architecture/142-research-strategy-native-evaluation.md)
- [Arch145 robustness](../architecture/145-backtest-robustness-live-canary-eligibility.md)
- [Arch146 custody](../architecture/146-historical-research-data-custody.md)
- [Arch147 multi-asset research](../architecture/147-filtered-trend-multi-asset-research.md)
- [PAR3 strategy boundary](../architecture/152-pm-par3-strategy-research.md)
- [PAR3 strategy evaluation plan](arch152-pm-par3-strategy-evaluation-plan.md)
