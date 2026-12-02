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

There is deliberately no late-response reconciliation or retry path in this
checkpoint. The existing reconciliation book can append bounded fake facts,
but clearing an E `PENDING`/`UNKNOWN`/partial hold would need an explicit
cross-record recovery transition that proves the exact intent, response
identity, fact certainty, and no-redispatch invariant. E does not infer that
transition from a later fact and does not resend. Those holds remain blocked
indefinitely until a separately reviewed recovery design is implemented.

This limitation is intentional and applies only to the fake simulator. It does
not grant authority to repair ambiguous production effects.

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

## Future supervised small-money gate — prerequisites only

A later proposal may describe a supervised small-money real-money gate only after
the data, strategy, shadow operation, selected-account binding, and account-wide
order-scope evidence have each been accepted; supported broker order and
response semantics are documented; and durable release, duplicate prevention,
reconciliation, and recovery ownership are reviewed. A separate operator plan
must explicitly name the selected account and paper mode, freeze one reviewed
exact leg, and set its own numerical, time, and quantity ceilings. That plan
must also freeze the exact sanitized evidence directory and the expected
request, response, reconciliation, stop, and external-activity counters. This
document assigns no ceiling values, evidence path, or execution authority.

The gate must STOP on any unknown or lost response, late response, request or
account mismatch, manual or external order activity, or incomplete observation.
No retry is allowed. An authoritative terminal result and matching account-wide
reconciliation must be retained before another action is considered. After a
sell, a new complete selected-account observation must prove cash and buying
power before a separately risk-checked buy can be reviewed. Stop, recovery, or
unexpected state requires reconciliation and a new review; it never silently
resumes.

## E-owned source and verification

- `src/trading_bot/portfolio_manager/store.py` — transactional v3 fake intent
  journal layered onto the existing account-scoped SQLite transaction owner;
  v1/v2 migration is transactional and status reads leave legacy stores alone.
- `src/trading_bot/portfolio_manager/execution_simulation.py` — fake-only
  validation, linearized Stop gate, PENDING-before-fake lifecycle, typed
  dispositions, reconciliation reuse, and sanitized status projection.
- `tests/portfolio_manager/test_execution_simulation.py` — legacy migration,
  synthetic and account binding, D-composed plan binding, exact-risk approval,
  typed outcomes, duplicate/lost/partial/unknown holds, fresh-observation
  requirements, sell-first behavior, and Stop/restart coverage.

No provider, broker, application dispatch, or execution UI path is added.
