# Architecture 152 Portfolio Manager Completion E — supervised pilot design

## Status

**Prepared for review; no pilot is authorized or wired to a broker.** This
checkpoint adds a local fake-only lifecycle so that intent persistence,
reconciliation reuse, and stop/restart behavior can be reviewed. It provides no
provider port, broker adapter, command-line entry point, or active execution UI.
The only mode is explicitly `SIMULATION / DISARMED`.

The next real paper-pilot design remains blocked by the existing account-wide
order-visibility qualification gap documented in
[`arch152-pm-par3-durable-account-runtime.md`](arch152-pm-par3-durable-account-runtime.md).
That evidence requires complete selected-account portfolio and position
coverage plus account-wide open-equity-order visibility, including manual and
external orders. Synthetic order coverage in this checkpoint is not evidence
for those broker facts.

## Fake lifecycle added for review

The simulator accepts one exactly rebound PM preview leg. Before writing, it
requires the repository's fixed synthetic demo account binding, a synthetic
observation with complete
portfolio, positions, quotes, pagination, and synthetic order scope, a fixed
synthetic strategy/source identity, a current research input, a recomputed
risk result and plan, the matching disarmed proposal, and approval of that
exact preview. Only the existing PM risk defaults or a stricter policy are
accepted. The reviewed synthetic identities are the E test fixture and D's
`INJECTED_SYNTHETIC_FIXTURE_DIRECTIVES` with
`SESSION_SHAPED_SYNTHETIC_FIXTURE`, both at version `v1`; arbitrary prefixed
identities are rejected.

The first leg of a mixed plan may be its approved `SELL`. E does not execute a
later `BUY` from that plan. A later buy requires a new complete account
observation and a newly bound pure plan. After any account-changing fill, the
durable store rejects a same-snapshot or same-plan retry and requires the new
observation timestamp to follow the previous fill response. The risk check
then uses the cash and buying-power values in that fresh observation; simulated
sale proceeds are never treated as available cash.

The account-scoped SQLite journal writes a `PENDING` reservation before the
injected in-memory fake is called. An exact duplicate returns its retained state
without another fake call. Unknown, partial, cancelled-with-a-fill, malformed,
and lost responses remain consumed and block new intents. Rejected and
cancelled-with-no-fill are retained as typed simulation dispositions; they are
not converted into accepted reconciliation facts. Filled, partial, unknown,
and cancelled-with-a-fill facts reuse `DurableFakeReconciliationBook` and its
existing account-scoped reconciliation event schema. The simulator does not
create another fill ledger.

Stop closes call admission under a lock. Calls admitted before Stop may settle;
a response lost after admission leaves the durable reservation pending. If
Stop wins after reservation but before call admission, the reservation remains
pending and no fake call runs. Restart does not retry it. The read-only
`load_simulation_status` projection exposes only synthetic intent/leg/plan
references, mode, state, symbol, side, requested quantity, response time,
reconciliation status, and recovery flag. It does not dispatch or upgrade a
legacy database just to read status.

## Recovery boundary

`SimulationRecoveryFact` and `recover_simulated_intent` add a synthetic-only,
non-dispatch recovery path for a consumed `PENDING`, `UNKNOWN`, or partial
reservation. Each fact is bound to the exact account, intent, leg, and retained
request digest. The append-only simulation recovery journal records response
and fact identities, typed certainty and terminal state, observed chronology,
the cumulative reconciliation quantity, and the projected recovery state. The
existing `DurableFakeReconciliationBook` remains the sole fold for fact
identity, replay, chronology, cumulative quantity, and reconciliation holds.

Recovery appends its journal event and any reconciliation event in the same
SQLite transaction. A crash rolls both back. Repeating an identical recovery
fact is idempotent; mismatched, regressive, stale, or conflicting evidence is
retained as a fail-closed result where possible and cannot lower the accepted
cumulative state or release the hold. Only an authoritative known terminal
fact can clear the recovery hold. The original reservation and response
evidence remain immutable. If an in-flight original response races with a
recovery fact, either transaction order retains truthful evidence and cannot
unlock another fake call after a conflict.

`load_simulation_status` exposes the typed recovery state and cumulative
quantity without dispatching or upgrading a legacy database. After accepted
account-changing facts, another intent still requires a strictly newer complete
observation and a newly recomputed plan and risk result. Recovery never
restores dispatch or resends a consumed intent.

This boundary applies only to the fake simulator. It does not grant authority to
repair ambiguous production effects.

## Proposed supervised paper-pilot prerequisites

Before considering a paper pilot, a separate review must provide retained,
source-bound evidence for all of the following:

1. Complete selected-account portfolio and position observations, with explicit
   cash and buying-power values and no missing value treated as zero.
2. Complete account-wide open-equity-order visibility, including manual and
   external orders, pending orders, and partial fills, with exact account
   binding and pagination evidence.
3. The reviewed paper account identity, provider-supported order contract,
   supported quantity rules, and authoritative response/order facts.
4. A reviewed operator start/stop and restart boundary, durable duplicate
   protection, recovery ownership, audit retention, and a UI that displays the
   current mode and unresolved orders without dispatch controls.
5. A reviewed deterministic risk and observation policy using existing PM
   defaults or tighter bounds. This document introduces no numerical pilot
   limits.

For any future sell-then-buy sequence, the sell must first reach an authoritative
terminal state. A new complete account observation must then prove actual cash
and buying power, and the strategy, risk, and plan must be recomputed from that
observation before a separate buy is considered. Synthetic sale proceeds and
the fake reconciliation path cannot prove actual cash availability.

Until the prerequisites are independently reviewed and the real paper adapter
and operator boundary are separately authorized, the paper pilot remains
**NO-GO**. The safe next step is source review of this design and qualification
of the missing read-only account/order evidence; this source checkpoint does
not itself perform either action.

## Eventual real-money proposal — prerequisites only

Any eventual real-money proposal is a separate gate from the paper pilot above.
It requires accepted data, strategy, shadow operation, selected-account
binding, and account-wide order-scope evidence; documented supported broker
order and response semantics; and reviewed durable release, duplicate
prevention, reconciliation, and recovery ownership. A real-money plan would
need to name the account and mode it proposes to review, freeze one exact leg,
and set its own numerical, time, and quantity ceilings. If a separately
reviewed paper pilot is proposed, its plan must name the selected paper account
and paper mode. Either plan must freeze its exact sanitized evidence directory
and expected request, response, reconciliation, stop, and external-activity
counters. This document assigns no ceiling values, evidence path, or execution
authority.

The gate must STOP on any unknown or lost response, late response, request or
account mismatch, manual or external order activity, or incomplete observation.
No retry is allowed. An authoritative terminal result and matching account-wide
reconciliation must be retained before another action is considered. After a
sell, a new complete selected-account observation must prove cash and buying
power before a separately risk-checked buy can be reviewed. Stop, recovery, or
unexpected state requires reconciliation and a new review; it never silently
resumes.

## E-owned source and verification

- `src/trading_bot/portfolio_manager/store.py` — transactional v4 fake intent
  and append-only recovery journals layered onto the existing account-scoped
  SQLite transaction owner; v1/v2/v3 migrations are transactional and status
  reads leave legacy stores alone.
- `src/trading_bot/portfolio_manager/account_reconciliation.py` — existing
  durable fake reconciliation fold, with recovery holds cleared only by known
  terminal evidence.
- `src/trading_bot/portfolio_manager/execution_simulation.py` — fake-only
  validation, linearized Stop gate, PENDING-before-fake lifecycle, typed
  dispositions and recovery API, reconciliation reuse, and sanitized typed
  status projection.
- `tests/portfolio_manager/test_execution_simulation.py` — legacy migration,
  synthetic and account binding, D-composed plan binding, exact-risk approval,
  typed outcomes, atomic/idempotent late recovery, interruption and restart,
  duplicate/conflicting facts, in-flight ordering, fresh-observation
  requirements, sell-first behavior, and Stop coverage.
- `tests/portfolio_manager/test_account_reconciliation.py` — recovery hold
  clearing requires an authoritative known terminal fact.

No provider, broker, application dispatch, or execution UI path is added.
