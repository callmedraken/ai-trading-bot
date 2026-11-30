# Architecture 152-PAR3 — Durable Account Runtime

## Scope

PAR3 completes the residual account-runtime work on the existing, synthetic-only
Portfolio Manager path. It reuses the PM1 account observation, risk and preview
contracts, the PAR1 fake reconciliation book, the PM2A observation model, the
account-namespaced decision store, and the existing desktop application
service. It adds no broker transport or account-reading capability.

This runtime remains preview-only and disarmed. It does not grant order review,
placement, cancellation, transfer, liquidation, account access, credential or
OAuth access, scheduler changes, or live trading authority. Historical PM2A
documents remain the authority for the bounded Robinhood observer and its
unqualified provider order scope.

## Durable synthetic reconciliation

`account_reconciliation.DurableFakeReconciliationBook` stores bounded,
typed fake order facts and sanitized reconciliation outcomes in one append-only
event table in the existing account store. Facts, active holds and recovery
clears are reconstructed from that event sequence; there are no separately
maintained fact or hold tables. Events use canonical JSON, a SHA-256 identity,
an 8 KiB encoded-size limit and an allowlisted fact shape. Raw provider payloads
and credentials are not persisted.

The event log binds every fact to the account fingerprint, proposal intent,
preview digest, leg, provider order identity and observation time. It preserves
partial fills, rejects cumulative-fill regression, re-used fact IDs,
cross-intent provider IDs, equal-time conflicting facts and intent reuse with a
different preview. Stale or uncertain facts persist a recovery hold. Only an
explicit, newer, known recovery fact can clear its applicable hold. An exact
previously accepted fact is idempotent even when re-delivered after its
freshness window; replay does not append a new event or clear an active hold.
Readiness remains unknown while any hold applies to the proposal.
Restore validates the checksum, accepted-fact and cumulative-fill projections,
chronological hold transitions and recovery/status consistency before exposing
reconstructed state.
An accepted terminal fact's economics cannot be replaced. A later terminal
economics conflict quarantines that leg; even a newer known recovery observation
does not clear the hold or rewrite the terminal fact.

All legs in a synthetic batch are reconciled in one SQLite `BEGIN IMMEDIATE`
transaction. Independent service instances serialize through SQLite. Existing
v1 history databases keep their schema on ordinary history reads and writes;
the v2 reconciliation table is created lazily, after exact account/schema
identity validation, only when durable reconciliation is requested. A
wrong-account or unrecognized store fails before reconciliation DDL or event
append.

## Admitted composition and crash ordering

`CampaignPipeline` stays pure. It produces the same in-memory fake preview and
attaches a `SyntheticReconciliationRequest` whose facts use the admitted
observation timestamp, rather than the changing calculation clock. The
application service consumes that request only after its existing
`_preview_admission` generation and observation-revision fence. A stopped or
stale worker therefore cannot append reconciliation state.

The service commits the reconciliation event batch and decision outcome in one
SQLite transaction. When a matching outcome already exists, the store keeps its
payload immutable and does not run the request builder, append facts, or migrate
the schema. If that payload carries a durable reconciliation marker, the same
transaction validates the existing v2 event log, account binding, original
proposal-to-intent identity, and the required fact IDs retained in the audit.
It projects current status from that original intent's latest valid event and
active holds. The current poll's proposal ID is not used to rebind the old
outcome. This validation applies whether the current evaluation carries a new
reconciliation request or reaches the retained outcome through the ordinary
history path. A durable marker without its v2 event log fails closed without
creating replacement schema or evidence. Legacy v1 outcomes remain lazy.
A crash during a new write leaves either both the outcome and event batch or
neither.

The offline campaign's `PM-PAR3-DURABLE-INTENT/v1` key material excludes
poll-time snapshot and evidence IDs. It retains source byte digests, catalog
and strategy identity, feature and benchmark statuses and basis, scenario
controls, allocation weights and source, and target quantity. Presentation
semantic digest validation still rejects a repeated key whose material result
changes. This keeps a fresh observation timestamp or calculation clock from
creating a second durable fake intent for identical admitted inputs.

Older decision outcomes remain immutable in the history table. They are not
rewritten or retroactively given a durable reconciliation event. Their earlier
in-memory campaign reconciliation record has no `DURABLE_SYNTHETIC` marker and
is not surfaced as durable reconciliation status. The versioned PAR3 key may
create one new outcome/event for the same economic observation on first use;
subsequent identical polls and restarts reuse that retained outcome.

The application and desktop reuse the same account-bound store. The UI labels
this status synthetic and disarmed, and continues to state that account-wide
order visibility has not been established. No broker dispatch method is
connected to the pipeline or desktop controls.

## PM2A qualification readiness

PAR3 does not invoke the PM2A real-account qualification path. The existing
`run_pm2a_qualification_attempt` remains the only prepared one-shot path; no
second broker API or OAuth implementation is introduced. Any later invocation
requires a separately reviewed, create-once operation bound to the exact
accepted source HEAD/tree, a fresh attempt ID, one explicit selected-account
fingerprint and the existing reviewed OAuth factory. Its schema-first gate
must inspect only the existing five read-tool schemas and stop before reads on
incomplete schemas, missing static arguments or incomplete account and
pagination evidence.

Schema shape alone does not show that an account filter is honored or that
results are exhaustive. Readiness would require a single unambiguous selected
account; complete selected-account portfolio and position pages; supported or
explicitly blocked asset classifications; fresh per-position quotes; explicit
cash and buying-power fields; and complete, account-wide open-equity-order
visibility including every open and partially filled order, with stable order
identity and fill facts suitable for exact local-intent reconciliation. Each
observation must retain source time, account binding, page-completion evidence
and sanitized diagnostics. Missing, stale, mismatched, ambiguous or conflicting
facts remain unknown and block synchronization readiness.

The current PM2A order read is filtered to `placed_agent=agentic` and a seven-day
lower time bound with bounded pages. It does not establish visibility of
manual/external orders or exhaustive account-wide open orders. Therefore it
cannot establish the order-coverage part of account synchronization readiness.
Do not infer completeness, guess alternate arguments, or broaden the read
surface from schema names. If the exact reviewed provider schemas and authorized
observation cannot establish the required scope, record the insufficiency and
stop. A different read adapter is a separate architecture and source review.

## Explicit exclusions

- No real account or provider reads, OAuth, credentials or secret handling.
- No broker review/place/cancel tool, order dispatcher or trading authority.
- No production scheduler or update behavior.
- No sealed research data or authority changes.
- No claim of account-wide open-order coverage or live synchronization.
