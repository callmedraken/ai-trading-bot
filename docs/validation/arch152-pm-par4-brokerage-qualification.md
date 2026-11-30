# Architecture 152-PM-PAR4-C — Brokerage Order-Coverage Qualification

**Status:** bounded source/design review only. No live Robinhood schema discovery,
OAuth, account or order read, review/place/cancel, or production action occurred.
Reviewed 2026-11-29.

## Accepted context and result

- Common source base: `0cb5cfdfe1e4862975b4d2d73511da70c108fa8b` / tree
  `891058359330dc2dd6fa14f6c29f969a41f199c0`.
- Accepted executable ancestor: PM-PAR3-C1 `49a4a2a585f1043abf252f35fba8f94cd5fe100e`
  / tree `311e39209fab873282e66f5736aa76d6d8923ca4`. The preserved feature
  FULL `46364709298` and develop run `46367232019` are terminal SUCCESS, with
  exact feature-certification reuse. The original PAR3 run `46344272715` is
  preserved.
- PM2A source-only implementation was accepted at C3
  `834ac5b942eb436ab7d06809953f21f7a0f8fcc5` / tree
  `0051affa15e94253a15a47c7d51e6f5b9ca625ec`; the recorded develop documentation
  integration reached C6-C2 `e7f485be4ce2032586a97bbd5d689a516a7271be` / tree
  `518c6de6cda4e85f1945a486ad43662e5e4bb9a8`.

**Capability classification:** the already-implemented PM2A account-read path
is **insufficient for account-wide order synchronization**. It hardcodes
`placed_agent="agentic"`, a seven-day `created_at_gte`, three pages / 300 rows,
and `ROBINHOOD_AGENTIC_BOUNDED`. That excludes other submit sources and older
orders by construction, caps coverage, and adopts only a subset of order
economics. This is a finding about the repository path, not a finding that the
provider itself lacks a broader interface.

The provider status remains **`CURRENT_PROVIDER_ORDER_SCOPE_UNQUALIFIED`**.
No real provider schema or response was inspected. The current documented
Robinhood MCP interface describes a broader equity-order listing, but the
documentation does not establish the account echoes required by PM2A, the
provider's actual schema, a retention guarantee, or that any project route
uses that interface. If a future exact, separately reviewed schema/observation
proves the provider cannot supply the required scope, use the repository's
`CURRENT_PROVIDER_ORDER_SCOPE_INSUFFICIENT` classification and stop. Do not
promote schema presence or this documentation review to a completeness result.

## Existing PM2A path versus documented Robinhood MCP tools

The [accepted PM2A architecture](../architecture/152-pm2a-brokerage-observation-and-reconciliation.md),
[PM2A validation record](arch152-pm2a-brokerage-observation-validation.md), and
[PAR3 durable-runtime contract](../architecture/152-pm-par3-durable-account-runtime.md)
keep real reads unauthorized and preserve the current five-method
`RobinhoodCurrentReadTransport` allowlist:

| Read method | Current PM2A request / adoption | Required fail-closed behavior |
| --- | --- | --- |
| `get_accounts` | Reads account identities and `agentic_allowed`; binds a SHA-256 fingerprint of one explicitly selected account number. | No default/nickname choice. The current observer rejects more than one eligible account even if the supplied fingerprint identifies one. A missing, duplicate, unavailable, or changed identity blocks before portfolio reads. |
| `get_portfolio` | Adopts USD total/equity value, cash, buying power, and unleveraged buying power; absent values remain `None`. | Require the selected account echo and known USD units. Missing fields, unsupported currency, or account mismatch are incomplete/unknown. The current docs expose no snapshot timestamp. |
| `get_equity_positions` | Pages at most 3 pages / 1,000 rows. Adopts symbol, quantity, sellable shares, average cost when present, and position type; asset support stays unknown without a recognized hint. | Require row account echo and a valid terminal cursor. Missing cost/classification stays unknown. Duplicate symbols, a repeated/invalid cursor, later-page failure, or a remaining cursor at the cap prevents partial success. |
| `get_equity_quotes` | One symbol per request for each returned position. The observer checks symbol identity and quote timestamps. | Missing quotes block valuation. Quotes older than 5 minutes or later than the observation timestamp are stale. |
| `get_equity_orders` | Hardcodes account, `placed_agent="agentic"`, and `created_at_gte=observed_at-7 days`; at most 3 pages / 300 rows. | The resulting coverage is always `ROBINHOOD_AGENTIC_BOUNDED`, never complete. Unknown ownership and incomplete/unknown scope block PM previews. |

The PM2A static schema gate checks only those five tool names, accepts only
their bounded schema facts, and requires the exact first-call arguments. It
also requires account-number echo paths in the portfolio response and in
position/order rows, plus pagination paths in position/order responses. The
current Robinhood tool descriptions list `get_portfolio` values and
`get_equity_positions` / `get_equity_orders` rows without an `account_number`
echo field. Treat that as a documented gap; do not invent an echo or treat the
request argument alone as a PM2A row binding. A real `tools/list` result could
only be considered in a separately reviewed operation, and is not present in
this record.

The current installed Robinhood MCP tool help describes additional documented
`get_equity_orders` arguments: `agent_initiated`, `placed_agent`, `state`,
`state_group`, `symbol`, `created_at_gte`, `updated_at_gte`, `order_id`, and an
opaque `cursor`. Its guide says an unfiltered list contains open and closed
equity orders, and the caller can page with the returned cursor until it is
empty. It distinguishes orders initiated by an agent from the source that
finally submitted them: an agent proposal approved in the app can have
`agent_initiated=true` and `placed_agent="user"`; app-created orders with no
agent involvement have `agent_initiated=false`. Recurring, DRIP, and other
internal sources are also described. A seven-day `placed_agent="agentic"`
filter therefore cannot stand in for all-source visibility. Robinhood's
[current agent-trading guide](https://robinhood.com/us/en/support/articles/trading-with-your-agent/)
confirms that external agents have equity-order and advanced-order read tools,
that app-approved proposals are manually placed by the customer, and that
orders appear in account activity/history. These are interface descriptions,
not a live provider schema, data read, account-wide retention guarantee, or
project integration. Orders held outside the selected Robinhood account are
not evidenced by these tools.

The documented all-source equity query shape is `get_equity_orders` with only
the explicit `account_number` on the first page, then the same account number
and the returned opaque `cursor` on each later page. Omit `placed_agent`,
`agent_initiated`, `state`, `state_group`, `symbol`, `created_at_gte`, and
`updated_at_gte` to avoid narrowing the documented open-plus-closed list or
its age range. This is a documented MCP interface shape, not a call made here
or a supported PM2A project route. Its public tool guide does not state an
oldest-retained-order guarantee or show the required account-number echo on
each row. If `get_advanced_orders` is needed for OCO/OTO, its root and leg
account binding, cursor completion, and any absent hydrated leg must also be
qualified; the current PM2A observer cannot do so.

The documented order result contains stable order UUIDs (`id`), an optional
account-scoped `ref_id`, instrument/symbol, side, created and last-transaction
times, state, order type/trigger, limit/stop prices, original quantity or
dollar amount, cumulative filled quantity, weighted average fill price, total
fees, and execution UUIDs with per-fill price/quantity/time/fees. These fields
could support an exact equity-order reconciliation if the actual schema,
account binding, pagination, and semantics are established. The current PM2A
observer's `OrderObservation` keeps only order ID, symbol, side, state,
quantity, cumulative quantity, creation time, and `ownership=UNKNOWN`; it drops
fill executions, prices, fees, `ref_id`, and last-transaction time. Its
upstream `desktop_paper.robinhood_read.parse_order` also requires
`placed_agent="agentic"`, so an unfiltered manual or other-source row would be
rejected rather than adopted. It does not match an order to a local intent by
ID alone.

Although `robinhood_mcp.parsing.parse_equity_orders_response` models the richer
order fields, the PM2A observer projects through the older
`desktop_paper.robinhood_read.parse_order` and does not use those fields for
intent reconciliation. Parser or tool-description presence alone is not
coverage.

Robinhood documents `get_advanced_orders` separately for OCO/OTO groups and
recommends reading it alongside equity orders for a full order picture. It
returns a group UUID, group state, legs and linked equity-order IDs; a hydrated
leg can be absent. That tool is not in the PM2A allowlist. Its absence is a
coverage boundary for accounts that may contain advanced orders; no advanced
order request is part of this checkpoint. Options/crypto order feeds and
orders outside the Robinhood brokerage account are also outside the current
PM2A equity observer and remain unqualified.

## Exact bounded qualification proposal and zero-dispatch stop

There is no currently approved runnable command that can safely prove
account-wide scope. The existing
`run_pm2a_qualification_attempt` reserves a write-once attempt and performs a
schema-first check, but continues into account reads when its static gate
passes; its order call is still agentic-only and seven-day. It must not be
reused as an all-order qualification command or invoked to get past the
documented echo gap.

The next reviewable provider operation, if separately approved after source
review, must be **schema-only and zero-dispatch**:

1. Bind the operation to the independently accepted exact source HEAD/tree,
   clean feature worktree, canonical origin/ref, and both FEATURE and
   PROSPECTIVE_DEVELOP authority. Use one new 32-character lowercase-hex
   attempt ID and one explicit SHA-256 account fingerprint; do not select by
   default, nickname, or list order.
2. Reserve `F:\AI\temp\arch152-pm2a-attempt-<attempt_id>` atomically and write
   `attempt.json` with create-once semantics before OAuth or provider-session
   construction. A reserved directory survives a crash as consumed. Evidence
   is sanitized, create-once `evidence.json`; it contains no credentials, raw
   account number, raw response, symbol, order quantity, cash, or balance.
3. Permit only one existing lazy Robinhood session and metadata `tools/list`,
   capped at 20 pages, inspecting only the five PM2A names above. Do not call
   `get_accounts`, `get_portfolio`, positions, quotes, orders, advanced orders,
   or any review/place/cancel/transfer tool in this operation.
4. Stop and write terminal incomplete evidence before dispatch if schemas do
   not prove closed/complete input and output shapes, the exact static
   arguments, unambiguous pagination, and account-number echoes for the
   portfolio plus every position/order row. Also stop if documented semantics
   cannot establish all-source equity order inclusion, open and partial states,
   old orders without a seven-day lower bound, stable IDs/economics, or a
   complete terminal/unknown-state mapping. Keep provider scope
   `CURRENT_PROVIDER_ORDER_SCOPE_UNQUALIFIED` where semantics remain unknown;
   use `CURRENT_PROVIDER_ORDER_SCOPE_INSUFFICIENT` only after exact reviewed
   evidence proves insufficiency.

For this proposed schema-only operation, the ceiling is 20 metadata pages and
zero `call_tool` dispatches, zero account/order rows, and zero account reads.
The current PM2A read envelope, if separately reviewed for a different purpose,
is bounded at 100 account rows, one portfolio response, 3 position pages / 1,000
position rows, at most 1,000 one-symbol quote calls, and 3 order pages / 300
order rows. That is at most 1,008 read-tool calls after schema qualification.
These existing bounds do not authorize reads or qualify the current agentic
seven-day query as account-wide.

No existing command implements that schema-only stop while retaining PM2A's
write-once custody; implementing it or a broader reader requires a separately
reviewed source checkpoint. This PAR4-C record does not create a new attempt,
credential path, database, adapter, or persistent provider data. There is no
account-read command to run now.

If a later reviewed source checkpoint adds an all-source reader, keep the
current local caps unless separately reviewed: no more than 3 position pages /
1,000 position rows, no more than 3 order pages / 300 order rows, and no more
than one one-symbol quote request per returned position (at most 1,000 quote
calls). The provider's per-page row size is not specified here and must not be
guessed. If a cursor remains at the cap, rows exceed a cap, a later page fails,
or a cursor repeats, the attempt is incomplete and no partial observation is
adopted. These existing limits do not make the current seven-day agentic query
account-wide.

## Snapshot facts, freshness, and lifecycle requirements

- **Account identity:** Use one selected SHA-256 fingerprint derived from the
  exact brokerage account number. The evidence stores the fingerprint and
  counts only. A missing echo, mismatch, duplicate, or multiple eligible
  accounts blocks; no default-account or nickname fallback is permitted.
- **Cash and buying power:** The current tool description calls cash available
  cash (including early access from pending deposits), buying power the
  broker's real-time spendable amount (including available margin when
  applicable), and unleveraged buying power the amount excluding margin.
  `unsettled_funds` is a separate informational field and may lag; it is not a
  substitute for buying power. PM2A requires USD and preserves absent values as
  unknown. It has no portfolio/cash source timestamp and no cash-reservation
  semantics; current evidence records availability flags only. Do not call
  these amounts fresh based on the local observation clock.
- **Positions and valuation:** Preserve quantity, sellable quantity, cost when
  returned, and explicit/unknown asset classification. Robinhood's documented
  position fields also separate today's intraday quantity and holds for sells,
  transfers, options events, and stock grants; PM2A currently retains only
  quantity, sellable quantity, cost, symbol, and position type. The position
  tool does not document a source timestamp. Require all pages and fresh
  matched quotes; the existing quote freshness rule is at most five minutes.
  Missing cost, unknown asset class, unsupported holdings, stale quotes, and
  missing values remain unknown or blocked, never zero.
- **Orders:** Scope must cover all account equity-order sources and old orders;
  partial fills remain open until terminal evidence. Match exact provider order
  UUID and, where present, execution UUID plus selected account and local
  intent/leg. Require coherent quantity, cumulative fills, per-fill economics,
  fees and timestamps. Do not infer fills from positions, current holdings,
  order source labels, or a symbol match. Do not declare complete while a page
  cursor remains, an expected linked leg is absent, or any state is unrecognized.
- **Terminal and unknown:** The documented equity-state list includes
  `filled`, `cancelled`, `rejected`, `failed`, `voided`,
  `partially_filled_rest_cancelled`, and other open/locating states. The current
  PM observation treats only `filled`, `canceled`/`cancelled`, `rejected`, and
  `expired` as not pending; statuses such as `failed`, `voided`,
  `locate_failed`, and `partially_filled_rest_cancelled` remain pending. This
  is conservative but is not a complete reconciler. A future accepted mapping
  must enumerate documented terminal states, preserve partial quantities and
  economics, and keep every new/unknown/conflicting state held as unknown.
  There is no accepted freshness threshold for order status; timestamp presence
  does not by itself prove a current snapshot.

## PAR3 durable-runtime boundary and recovery

PAR3-C1's `DurableFakeReconciliationBook` remains synthetic and disarmed. Its
append-only facts bind account fingerprint, proposal intent, preview digest,
leg, provider-order identity, and observation time; sanitized events are
checksum-bound and bounded to 8 KiB. Durable reconciliation and a new outcome
commit in one SQLite transaction. Retained outcomes are immutable and their
current display is reconstructed from validated retained facts/active holds;
deleted-event sequence gaps and corrupt projections fail closed. Stale or
unknown facts, cumulative-fill regressions, reused IDs, equal-time conflicts,
and cross-intent provider IDs hold reconciliation. Only a newer explicit known
recovery can clear an applicable hold. A terminal economics conflict remains
quarantined and cannot be rewritten by recovery. This does not qualify real
provider storage or order coverage.

For any separately approved provider attempt, a crash-reserved or ambiguous
attempt is consumed: preserve the first evidence, stop, and do not retry the
same ID or infer zero effects. Any later attempt requires a new ID and a new
exact review. No automatic provider retry, reconciliation repair, or account
mutation is included here.

## Focused fake-only verification

The canonical shared interpreter was used with import provenance explicitly
pointed at this frozen worktree's `src` directory; no global environment
setting was changed. Both runs used fresh GUID basetemp directories under
`F:\AI\temp\pytest`, `-B`, and `-p no:cacheprovider`:

```powershell
$env:PYTHONPATH = 'F:\AI\worktrees\ai-trading-bot-pm-par4-brokerage-qualification\src'
& 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe' -B -u -m pytest -p no:cacheprovider --basetemp <fresh-guid-root> `
  tests/robinhood_mcp/test_current_read_schema_qualification.py `
  tests/portfolio_manager/test_qualification_attempt.py `
  tests/portfolio_manager/test_observation.py `
  tests/portfolio_manager/test_account_reconciliation.py `
  tests/portfolio_manager/test_application_service.py::test_campaign_restart_displays_later_persistent_hold_for_retained_intent `
  tests/portfolio_manager/test_application_service.py::test_campaign_restart_displays_cross_intent_recovery_hold `
  tests/portfolio_manager/test_application_service.py::test_campaign_no_request_restart_validates_retained_durable_reconciliation `
  tests/portfolio_manager/test_application_service.py::test_campaign_same_process_integrity_failure_clears_current_reconciliation -q
```

Result: **63 passed**. The import resolved to this worktree's
`src/trading_bot/__init__.py`. A second focused run of the unknown-owner,
bounded-scope, open-state, and partial-fill risk regressions passed **6 tests**.
Both commands were fake-only; no provider session, account data, or tool call
was used. `.pytest_cache` was absent after the runs.

## Stop and next step

PM2A's implemented path is insufficient for all-source, all-age, all-page
account order synchronization. Current tool documentation is broader but does
not establish the account echoes required by the accepted PM2A gate or provide
a project route that uses the broader query. Keep both conclusions separate:
repository path **insufficient**; actual provider status **unqualified**.

The next safe source step is a separately reviewed schema-only, create-once
preflight that has no read dispatch surface and can terminate before any
account read. It must first close the documented echo/completeness gap and
define the separately reviewed project route. Until then, stop before
`get_accounts` or any portfolio/order read. No real read, order review,
placement, cancellation, OAuth, credentials, scheduler, or production effect
is authorized by this checkpoint.
