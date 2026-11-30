# Architecture 152-PM-PAR3-STRATEGY — Offline Strategy Research Boundary

## Purpose and status

This workstream evaluates portfolio strategies only when the local research
platform can prove that the input data is eligible before any outcomes are
opened. It reuses the accepted PM2A–PM2C and research-candidate foundations.
It does not rebuild strategy discovery, optimization, backtesting, or candidate
lifecycle infrastructure.

The current inventory did not establish an eligible dataset. No PAR3 strategy
evaluation or candidate selection has been performed, no PAR3 search policy has
been frozen, and no PAR3 strategy has been promoted. See the
[PAR3 validation plan](../validation/152-pm-par3-strategy-evaluation-plan.md)
for the bounded inventory and data requirements.

## Reused capabilities

- PM2B/PM2C provide typed source facts, derived evidence, catalogs, and
  as-of research snapshots. Synthetic evidence is a contract fixture, not
  historical market evidence.
- `AIResearchStrategy` binds a recommendation to available snapshot evidence
  and can bind a qualified S&P 500 total-return benchmark fact. It does not
  replay historical allocations or calculate strategy performance.
- Architecture 137 candidate records bind an explicit report variant.
  Architecture 138 and the Architecture 142 strategy-native evaluator provide
  deterministic walk-forward and qualification contracts for their supported
  families. They remain descriptive research evidence; candidate state does
  not grant promotion or runtime authority.
- Architecture 146 provides partition and snapshot manifests, custody
  commitments, and OPEN-only verification. Use the existing historical
  experiment, optimizer, and candidate-generation machinery for each supported
  family.

Reuse is conditional on the selected strategy family and evaluator matching
the portfolio question. A single-symbol backtest or a typed PM recommendation
is not, by itself, a multi-asset portfolio simulation.

## Eligibility gate

Before reading price rows or candidate outcomes, an exact immutable manifest
and its admission evidence must establish all of the following:

1. **Identity and custody:** canonical dataset and partition identities,
   content digests, source and normalization versions, and a verifiable
   custody/admission record.
2. **Point-in-time universe:** explicit universe or membership history with
   effective and publication times sufficient to avoid look-ahead and
   survivorship bias. Missing membership or availability facts remain
   unavailable; they are not inferred from current constituents.
3. **Market-data semantics:** exact calendar, timeframe, currency, adjustment
   basis, corporate-action version, session coverage, and correction/publication
   policy compatible with the chosen strategy family.
4. **Split boundaries:** distinct development and validation windows with an
   explicit final-holdout boundary. Only admitted OPEN rows designated for
   development or validation by the frozen split may be supplied to this
   workstream. Final-holdout bytes remain unopened and are never used to tune,
   rank, choose, or repair a candidate.
5. **Benchmark:** a source-qualified S&P 500 TOTAL_RETURN series on the same
   comparison windows and compatible calendar, with exact source/version
   evidence. A price-only SPY series or a generic index close is not a
   substitute.

If any requirement is unknown, the dataset is ineligible. Do not resolve an
eligibility gap by inspecting rows, inferring a split from filenames, or
reconstructing provenance from strategy output.

## Freeze before outcomes

Once an eligible dataset is admitted, freeze one immutable, deterministic
evaluation specification before opening its outcome rows. It must bind:

- the admitted manifest/snapshot identities and permitted partition roles;
- strategy family and version, candidate-generation mechanism, explicit
  parameter ranges, and maximum candidate budget;
- rebalance cadence, signal timing, fill timing, universe-membership rules,
  missing-data behavior, and portfolio constraints;
- commissions, spread/slippage model, and all other transaction costs;
- benchmark identity, total-return basis, and aligned comparison windows;
- fold boundaries and evaluation metric definitions, including the risk-free
  assumption if a risk-adjusted metric requires one;
- stability and overfitting diagnostics, aggregation and tie handling, and the
  exact evidence/report schema.

Give the specification a versioned canonical identity. Preserve the caller's
declared candidate order. Ranking, pairwise comparison, Pareto analysis, and
threshold qualification remain descriptive unless that frozen specification
defines the policy. Do not infer objectives, metric direction, weights,
thresholds, winners, or a successful survivor count.

## Evaluation and authority boundary

For every admitted candidate, report net results after the frozen costs and
slippage; compare against the aligned S&P 500 total-return series; and report
drawdown, the explicitly selected risk-adjusted measures, turnover, allocation
concentration, fold/window stability, and declared overfitting diagnostics.
Unavailable observations remain unavailable and invalidate or qualify the
affected metric according to the frozen policy; they are never zero-filled.

An admitted evaluation may produce zero survivors. Do not relax its policy,
expand its budget, or promote a candidate to make the campaign appear
successful. If the dataset is not eligible, report that no evaluation ran and
that the survivor count is undetermined.

All outputs remain offline research evidence. There are no external AI calls,
provider requests, credential reads, Robinhood account access, broker effects,
or PM1 arming under this architecture. Research evidence does not grant
paper/live eligibility or human promotion.

## Current implementation decision

The current repositories already contain candidate, backtest, walk-forward,
robustness, and optimizer contracts. No additional evaluation engine is
justified until an eligible portfolio dataset and its benchmark exist. PAR3
therefore records the data-admission boundary and acquisition requirements
without changing `ai_strategy.py` or adding a parallel evaluator. Any later
portfolio-replay gap must first be shown against a concrete admitted dataset
and a frozen family-specific evaluation contract.
