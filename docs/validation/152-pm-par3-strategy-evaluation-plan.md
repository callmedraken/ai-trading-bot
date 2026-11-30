# Architecture 152-PM-PAR3-STRATEGY — Evaluation and Data Readiness Plan

## Decision

No strategy evaluation is eligible to run from the current local inventory.
No PAR3 candidate search policy or outcome-based threshold has been frozen.
The workstream reuses existing research machinery and will not invent or
optimize a strategy in the absence of admitted portfolio data.

The controlling research contract is the
[PAR3 strategy boundary](../architecture/152-pm-par3-strategy-research.md).

## Read-only inventory

| Inventory evidence | Metadata finding | PAR3 disposition |
| --- | --- | --- |
| `desktop-v1` snapshot `cf9cb708-89ab-589f-a75c-add17dba25a4`; OPEN manifest `19ac19ef-aeed-5fcd-a3ee-7e55cec15796` | One SPY daily series; `PRICE_RETURN`; OPEN window 2016-01-01 through 2024-01-01. Acquisition metadata says `MATERIALIZED_AWAITING_INDEPENDENT_ADMISSION`. The snapshot separately declares a final holdout beginning 2024-01-01. | Ineligible: admission is pending, the universe contains one instrument, and the series does not satisfy the S&P 500 total-return benchmark requirement. No price rows or holdout bytes were opened. |
| Arch150 acquisition attempt `a8d5975b-a3e9-4917-a8a8-2809e191fa20`; dataset identity `6085afed-b870-59d7-9c0d-407db940777b` | Attempt result is `BLOCKED` with `MISSING_EXPECTED_SLOT`; automatic retry is forbidden. | Not a complete admitted dataset. Do not retry or use its partial pages. |
| Unmanifested local `dataset.json` associated by name with the historical filtered-trend source | No adjacent manifest/custody record was found in that directory, and the bytes cannot be bound to a permitted partition or source identity. | Excluded. Do not read further or evaluate until exact identity, partition, and custody are established. |
| Arch149 confirmation material and terminal Arch151 outcomes | Separately sealed or terminal by the current project boundary. | Excluded; do not inspect or reopen. |

The filtered-trend file's first 768 bytes were inspected during the initial
inventory before its JSON structure was apparent; the prefix showed an early
SPY bar timestamp (`2016-01-04T05:00:00.000000Z`). No strategy outcome or
holdout-period row was observed. The file was then excluded, and no further
access or evaluation occurred. The timestamp alone does not establish the
file's dataset identity or partition.

## Reused research contracts

- Candidate/report binding: Architecture 137 and
  `research_candidate.py`.
- Strategy-native single-symbol backtest and walk-forward evidence: Architecture
  142 and `research_strategy_backtest.py` /
  `research_strategy_walk_forward.py`.
- Candidate walk-forward and robustness policies:
  `research_candidate_walk_forward.py` and
  `research_strategy_robustness.py`.
- Dataset partition/snapshot, digest and custody contracts: Architecture 146
  and `historical_research_dataset.py`.
- PM2C typed evidence snapshots and the S&P 500 TOTAL_RETURN fact contract:
  `research_catalog.py`, `research_evidence.py`, `research_snapshot.py`, and
  `portfolio_manager/ai_strategy.py`.

These contracts do not convert synthetic evidence, an unadmitted dataset, or
single-symbol price returns into portfolio performance evidence. No new source
module or candidate-generation mechanism is needed until admitted inputs show
a concrete evaluator gap.

## Bounded data requirement

The data workstream can reuse the existing provider, normalizer, corporate
action, manifest, and custody machinery. Before any PAR3 strategy outcome is
opened, the admitted local material must include:

1. an eligible multi-asset history with an explicit point-in-time universe or
   membership source, effective/publication times, and deterministic handling
   for unavailable or missing observations;
2. qualified adjustment and corporate-action semantics appropriate to the
   selected strategy, plus exact calendar, timeframe, currency, session, and
   correction identities;
3. an exact S&P 500 TOTAL_RETURN benchmark series with source/version and
   aligned coverage for every permitted fold;
4. independent verification of OPEN/development and validation manifests,
   immutable hashes, split chronology, and source/custody evidence; and
5. an explicitly preserved final-holdout boundary whose contents remain
   unopened throughout candidate generation, policy selection, evaluation,
   and corrective research.

No provider call or credential access is authorized by this plan. A future
observation requires the separate reviewed bounds owned by the data workstream;
source admission alone does not grant external-effect authority.

## Evaluation sequence after data admission

1. Verify the exact manifest and admission evidence without opening outcome
   rows. Reject any unknown identity, split, missingness, availability, or
   survivorship assumption.
2. Select an already supported strategy family and candidate-generation path.
   If no family can express the portfolio question, stop for a design review;
   do not add an optimizer or duplicate evaluator as a workaround.
3. Freeze the complete deterministic search/evaluation specification described
   by the architecture document before reading outcome rows.
4. Evaluate only permitted development and validation folds using frozen
   costs, slippage, benchmark, metrics, and candidate budget.
5. Preserve every candidate result, including failures. Report zero survivors
   when an admitted run has none; if admission fails, report zero evaluations
   and leave survivor count undetermined.
6. Stop before any final-holdout access or strategy promotion. Any later
   holdout request requires a separately reviewed exact boundary.

## Current verification and stop condition

This checkpoint performed manifest/attempt metadata inventory only, except for
the bounded filtered-trend prefix disclosure recorded above. It did not run a
backtest, optimizer, candidate generation, external provider, AI, account, or
broker operation. There is no research result to report. The strategy
workstream is ready to resume only after the data owner supplies exact admitted
portfolio and total-return benchmark manifests and independent source/custody
evidence. At that point, freeze the evaluation policy before accessing
outcomes.
