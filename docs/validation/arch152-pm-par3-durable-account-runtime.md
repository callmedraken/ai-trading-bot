# Architecture 152-PAR3 — Durable Account Runtime Validation Plan

## Scope and evidence boundary

This source work is fake-only. It uses synthetic campaign facts and the
existing desktop service; it does not call the prepared PM2A provider path,
inspect real schemas, open a broker session, read an account, or exercise an
external effect. The exact-source review, prepublication admission and mapped
CI remain separate publication gates. No real-account readiness result is
claimed here.

The PM2A architecture and existing source-only qualification limits remain in
[the PM2A architecture record](../architecture/152-pm2a-brokerage-observation-and-reconciliation.md)
and [its validation record](arch152-pm2a-brokerage-observation-validation.md).
PAR3 adds a readiness checklist; it does not authorize an attempt.

## Focused source contracts

| Contract | Focused evidence |
| --- | --- |
| Durable exact-fact replay survives restart and stale redelivery adds no event | `tests/portfolio_manager/test_account_reconciliation.py::test_durable_fact_replay_survives_restart_without_stale_duplicate_mutation` |
| Stale facts retain a hold until a newer explicit known recovery | `test_stale_fact_hold_persists_until_explicit_newer_recovery`; `test_unknown_recovery_observation_does_not_clear_the_persistent_hold` |
| Equal-time conflict, another leg, and global fact identity remain conservative across restore | `test_equal_time_conflict_remains_unknown_while_another_leg_updates`; `test_fact_identity_is_global_across_intents_and_survives_restart` |
| Independent service instances serialize an identical fact and append one event | `test_concurrent_process_instances_accept_one_identical_fact` |
| The retained event log fails before its configured bound and remains unchanged | `test_reconciliation_event_limit_fails_without_overflow_or_rewrite` |
| Restore rejects checksum-valid fact/outcome corruption, including malformed decimals and derived-state mismatches | `test_restore_rejects_checksum_valid_event_corruption` |
| Wrong-account durable binding fails before creating state | `test_wrong_account_fails_before_creating_durable_state` |
| Campaign composition remains pure; its durable request uses observation-bound fact time and the existing account store | `test_campaign_and_desktop_share_the_existing_account_store` |
| A repeated campaign observation after process restart reuses the retained semantic outcome and appends no events | `tests/portfolio_manager/test_application_service.py::test_campaign_restart_does_not_append_for_retained_semantic_intent` |
| Historical campaign outcomes remain immutable and do not surface their older in-memory reconciliation as durable status | `test_legacy_campaign_outcome_is_preserved_without_durable_recon_claim` |
| V1 history remains lazy, while an explicit reconciliation request validates account identity before migration | `tests/portfolio_manager/test_store.py::test_history_reads_keep_v1_lazy_until_reconciliation_is_requested`; `test_v1_reconciliation_migration_checks_account_before_schema_change` |
| An existing matching outcome skips reconciliation/migration; failures roll back reconciliation and outcome together | `test_retained_outcome_skips_reconciliation_and_keeps_v1_schema`; `test_reconciliation_and_outcome_roll_back_together_on_builder_failure` |
| A stale worker completion is fenced before reconciliation writes; the newer admitted request is recorded | `tests/portfolio_manager/test_application_service.py::test_newer_monitor_snapshot_discards_stale_pipeline_completion` |
| Existing campaign, desktop, and display behavior remains covered | `tests/portfolio_manager/test_campaign_simulation.py`; `tests/portfolio_manager/test_application_service.py`; `tests/portfolio_manager/test_window.py` |

The local focused command for the changed behavior is:

```powershell
$BaseTemp = "F:\AI\temp\pytest\pm-par3-focused-$([guid]::NewGuid().ToString('N'))"
New-Item -ItemType Directory -Force 'F:\AI\temp\pytest' | Out-Null
& 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe' -m pytest -q `
  tests/portfolio_manager/test_account_reconciliation.py `
  tests/portfolio_manager/test_store.py `
  tests/portfolio_manager/test_application_service.py `
  tests/portfolio_manager/test_campaign_simulation.py `
  tests/portfolio_manager/test_window.py `
  --basetemp="$BaseTemp" -p no:cacheprovider
```

The final focused set passed: **57 tests passed**. Focused Ruff check, format
check and `git diff --check` passed. No full repository suite or mapped
canonical CI result is claimed by this local implementation stage.

## PM2A readiness checklist for a later separately reviewed operation

Before any attempt, the reviewer must confirm the exact accepted source HEAD and
tree, clean feature checkout, canonical origin/ref and both current authority
contexts. A separately reviewed invocation must reserve a fresh one-shot attempt
ID and bind exactly one explicit selected-account fingerprint before the
existing OAuth factory can run. It may inspect only the existing five allowlisted
read schemas first. A missing/ambiguous schema, required argument, account echo
path or pagination path ends the attempt before account reads.

If that gate passes and the operation is separately authorized, the safe
observation must establish:

1. Exactly one eligible account matching the selected fingerprint. Multiple
   eligible accounts remain ambiguous under the current observer even when one
   fingerprint is supplied.
2. Complete selected-account portfolio and position pagination, with explicit
   values or retained unknowns for cash, buying power, quantities, asset class,
   cost and valuations. No missing field may become zero.
3. Fresh symbol-matched quotes for every represented position.
4. Complete account-wide open-equity-order visibility, including manual and
   external orders and all partially filled orders, with exact account binding,
   stable provider IDs, quantities, fill facts and completion evidence.
5. Exact durable intent/leg/provider identity matches, monotone cumulative
   fills, no stale or equal-time conflicting facts, and explicit recovery for
   every unresolved state.

The current `ROBINHOOD_AGENTIC_BOUNDED` query does not establish item 4: its
agentic filter and seven-day time bound do not prove account-wide coverage. Do
not run or repeat a read, guess provider arguments, infer completeness from
schema presence, or expand the adapter under this source-only checkpoint. If
the reviewed path cannot prove full order coverage, readiness remains blocked
and the reviewer must stop at the explicit insufficiency classification.

## Existing outcome upgrade behavior

The campaign's durable semantic key is explicitly versioned as
`PM-PAR3-DURABLE-INTENT/v1`. Prior history entries keep their original key,
payload and display meaning; they are not rewritten or assigned synthetic
durable facts during schema migration. The focused restart regression proves a
matching PAR3 outcome is reused after the first PAR3 write. The legacy-outcome
regression proves an older in-memory campaign result remains in history without
a durable reconciliation display, while the newly admitted PAR3 outcome
contains its own durable marker and event.
