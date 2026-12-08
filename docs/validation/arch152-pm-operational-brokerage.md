# Portfolio Manager brokerage operating boundary

## PM-EXECUTION-HARDEN-Q1 live-safety hardening and official MCP schema alignment (source-only)

Aligned `supervised_robinhood_adapter.py` with official Robinhood Agentic
Trading MCP `tools/list` schemas (`limit_price` instead of `price`, nested
`data.order.id`/`data.order.state` extraction, single MCP session per call,
unsupported `required`-field rejection) and hardened `supervised_execution.py`,
`autonomous_runtime.py`, and `application_service.py`:

- `_has_ambiguous_hold()` treats `status IN ('AMBIGUOUS_HOLD', 'RESERVED')` as
  active holds, closing the process-crash window during `place_equity_order`.
- `dispatch_order()` validates `observation_snapshot_id`, observation freshness,
  coverage completeness, open commitments, pre-trade `review_equity_order()`
  and `order_checks`, `response["status"]` rejections, and `BaseException`
  latching; `cancel_open_bot_orders()` provides emergency bot-order cancel.
- Read-only SQLite queries no longer acquire `BEGIN IMMEDIATE` write locks;
  `PortfolioManagerApplicationService.start()` blocks when the durable kill
  switch is engaged or OAuth is expired, and `AutonomousDesktopScheduler`
  persists `last_completed_session` across restarts. Live trading remains NO-GO.

## PM-SUPERVISED-PILOT-Q1 Robinhood limit-order adapter and desktop kill switch (source-only)

`src/trading_bot/portfolio_manager/supervised_robinhood_adapter.py` adds a
non-breaking whole-share limit-order `BrokerExecutionTransport` adapter over
`RobinhoodCurrentLiveTransport` without modifying `current_live_transport.py`:

- `validate_limit_order_schemas()` enforces that discovered `review_equity_order`
  and `place_equity_order` schemas advertise `quantity`, `price`, `type`,
  `market_hours`, `time_in_force`, `symbol`, `side`, `account_number`, and
  `ref_id` (and `order_id` on `cancel_equity_order`), failing closed with
  `LIMIT_ORDER_SCHEMA_MISSING` otherwise.
- `RobinhoodLimitOrderExecutionAdapter` verifies resolved account numbers by
  SHA-256 against `AccountBinding.fingerprint`, redacts account identifiers
  from errors and return payloads, and restricts dispatch to whole-share GFD
  regular-hours limit orders (`live_order_dispatch_enabled=False` default in
  `SupervisedExecutionPolicy`).
- `PortfolioManagerApplicationService` and `operational_window.py` expose the
  durable Risk & Safety Kill Switch (`pmKillSwitchStatus`, `pmKillSwitchButton`
  with `QMessageBox.warning` confirmation) persisting across restarts. Tested
  strictly offline against all 8 major ETFs (`SPY, QQQ, IWM, EFA, EEM, TLT,
  GLD, PDBC`) including end-to-end rehearsal on admitted `2026-12-07` packet
  `4af21475-9386-5fca-a866-deee12a57323`; zero live broker calls.

## PM-EXECUTION-QUAL-Q1 supervised execution safety, durable kill switch, and reconciliation gate (source-only)

`src/trading_bot/portfolio_manager/supervised_execution.py` and
`SUPERVISED_EXECUTION_STATE_ROOT` in `state_maintenance.py` add the source-only
supervised execution safety boundary over an injected `BrokerExecutionTransport`
protocol (zero real broker or credential calls):

- `SupervisedExecutionPolicy` defaults to `live_order_dispatch_enabled=False`,
  enforcing whole-share limit orders (`type="limit"`, `time_in_force="gfd"`,
  `market_hours="regular_hours"`), a hard per-order dollar notional ceiling,
  monotonic-ns approval TTL, and an explicit owner-approved symbol set (up to
  20 ordinary equities/ETFs).
- `SupervisedExecutionStore` persists account-namespaced SQLite tables
  (`broker_execution_intents`, `broker_execution_events`, `kill_switch_state`)
  under `BEGIN IMMEDIATE` + `PRAGMA synchronous=FULL`, enforcing pre-dispatch
  atomic reservation, single-use no-resend duplicate rejection, durable
  `AMBIGUOUS_HOLD` latching across restarts on transport errors or missing
  `order_id`, monotonic cumulative fill tracking, and a durable kill switch
  that cannot be reset until reconciliation is clean and no ambiguous hold is
  active.
- `SupervisedExecutionCoordinator.reconcile_broker_state()` fails closed on
  out-of-band/manual/unknown orders, working partial fills, unsettled sell
  proceeds (`unleveraged_buying_power < cash`), and broker-vs-local equity
  drift exceeding `max_equity_drift_usd`. Live trading remains NO-GO.

## PM-BROKERAGE-ADOPTION-Q1 disarmed shadow adoption and risk-preview boundary (source-only)

Building on accepted Q6 live observation `14caf747bc4c4c94a6c6122b3bf19fc6`
(which verified live `get_accounts`, `get_portfolio`, `get_equity_positions`,
and `get_equity_orders` over POST SSE while truthfully recording absent
provider account echoes, `adoptable=false`, and
`orders.provider_scope=ALL_SOURCE_AND_AGE_COMPLETENESS_UNQUALIFIED`),
`src/trading_bot/portfolio_manager/shadow_preview.py` and
`OrderCoverage.ROBINHOOD_ACCOUNT_SCOPE_UNQUALIFIED` add an isolated, explicitly
attested **disarmed read-only shadow preview** track without weakening any
PM1, PM2A, synthetic simulation, or live-execution gate:

- Unmodified `evaluate_recommendations`, `to_portfolio_state`,
  `adopt_observation`, `PortfolioObservation.preview_eligible`, and
  `simulate_leg(SimulatedExecutionRequest(...))` continue to reject
  `OrderCoverage.ROBINHOOD_ACCOUNT_SCOPE_UNQUALIFIED`.
- `ShadowObservationAttestation` (with pinned Q6 helper
  `q6_accepted_account_scope_attestation()`) enforces `shadow_only=True` and
  `dispatch_authorized=False` and binds exact account fingerprint, schema
  baseline, Q6 attempt ID, evidence SHA-256, and receipt SHA-256.
- `build_shadow_observation_from_account_scope_payloads` parses unfiltered
  ordinary-equity account-scope payloads in memory without persisting raw
  account numbers, fails closed on any present mismatched `account_number`
  (`ACCOUNT_ECHO_MISMATCH`), marks unambiguous manual orders as
  `OrderOwnership.EXTERNAL` (triggering `PENDING_ORDER_CONFLICT`), and marks
  ambiguous/agentic attribution as `OrderOwnership.UNKNOWN` (failing closed at
  adoption).
- `adopt_shadow_observation` accepts cash-only (Q6 shape) and positive-holding
  observations ONLY when `observation.conditions == (ORDER_SCOPE_INCOMPLETE,)`
  and zero other defects exist; `evaluate_shadow_recommendations` waives only
  the two attested scope codes while preserving every real `RiskCode` check and
  enforcing `shadow_only=True`, `preview_only=True`, `dispatch_authorized=False`.
- Desktop `OperatingMode.READ_ONLY_SHADOW` remains `GATED` by default and
  activates only when both `shadow_observation_attested=True` and
  `shadow_market_inputs_admitted=True`, displaying `READ-ONLY SHADOW — DISARMED`
  (`authorized=False`), while `QUALIFIED_SUPERVISED_EXECUTION` stays permanently
  `GATED`.

## Actual PM-BROKERAGE-ACCOUNT-SCOPE-Q6 acceptance

Q5-C1 (`b749743262a9b90c219bbd86c3acbd14c61eca20` / tree
`76b8453b0b29eaeaceb94792c62b0864a0d64221`) was accepted and fast-forward
integrated after terminal feature FULL `47938387636` (attempt 1, 9/9 lanes
max 264 s < 300 s + `active-coverage-from-full` + 11 unexpired artifacts) and
develop `47939569669` (`DEVELOP_CERTIFICATION_REUSE=True`,
`REASON=exact_feature_certification`, develop static artifact `16114395306`).

Actual Q6 account-scope owner attempt `14caf747bc4c4c94a6c6122b3bf19fc6`
(reserved `2026-12-08T00:36:35.737679+00:00`) on accepted Q5-C1 source is
permanently consumed and **ACCEPTED** for request-bound read-only
account-scope observation: `CAPTURED_FOR_REVIEW /
ACCOUNT_SCOPE_OBSERVATION_COMPLETE`, `accepted=true`, operator exit 0,
114.8568922 s total wall time, live `completion-receipt.json` accepted at
`accepted_monotonic_ns=228884052789000` < `deadline_monotonic_ns=228911639349000`
(27.59 s before the 60 s acceptance deadline), `source_stable_after_attempt=true`,
`source_verified_after_worker=true`, and clean native containment
(`SUSPENDED`, `ASSIGNED`, `DELIVERED`, 1 resume, `EXITED_ZERO` before
deadline, `loopback_cleanup=NOT_REQUIRED`, `parent_cleanup=COMPLETE`,
`browser_termination=NOT_CLAIMED`, `unresolved_native_resources=0`).

Live verified facts from `evidence.json`:
- Authority & wire: `arch152-pm-account-scope-authority/v2`,
  `account-scope-streamable-http/v2`, `JSON_AND_BOUNDED_POST_SSE_NO_GET`,
  `sse_responses_validated=6`, `json_responses_validated=0`,
  `session_response_validated=true`, `validation_stage=COMPLETE`,
  `rejection_detail=NONE`, `content_encoding_class=IDENTITY`,
  `http_status_class=HTTP_200`, `media_type_class=SSE`, terminal
  `phase=GET_EQUITY_ORDERS` (`observed_response_bytes=2095`,
  `observed_sse_events=1`, `observed_sse_messages=1`),
  `request_binding=SELECTED_FROM_EXACT_DISCOVERY_RESPONSE`,
  `response_correlation=VERIFIED_FOR_RECEIVED_RESPONSES`, `read_tool_calls=4`,
  `read_tool_responses=4`, `account_bound_calls=3`, all prohibited dispatch
  counters (`placement`, `review`, `cancellation`, `other_tool`) zero.
- Schema qualification: `MATCHED`, 1 `tools/list` page, 5 recognized read
  tools, all 10 pinned Stage 2 schema SHA-256 digests matched live.
- Account-scope observations for selected account fingerprint
  `f377529245bd1682f382d17b22ac8d55362f7138a4f7fc307593c16847e551cf`:
  - `get_accounts`: `requests=1, responses=1`, `account_count=2`,
    `eligible_account_count=1`.
  - `get_portfolio`: `requests=1, responses=1`,
    `portfolio_values_available=true`, `portfolio_echo_observed=false`.
  - `get_equity_positions`: `requests=1, responses=1`, `pages=1, rows=0`,
    `terminal_page_observed=true`, `account_echo_observed=false`.
  - `get_equity_orders`: `requests=1, responses=1`, `pages=1, rows=0`,
    `terminal_page_observed=true`, `account_echo_observed=false`.
  - `get_equity_quotes`: `requests=0, responses=0`, `calls=0, fresh=true`,
    `scope=VALIDATED_SELECTED_ACCOUNT_POSITIONS_ONLY` (zero position symbols).
- Preserved fail-closed qualification limits: `adoptable=false`,
  `account_exposure=UNQUALIFIED`,
  `independent_account_corroboration=NOT_PERFORMED`,
  `orders.provider_scope=ALL_SOURCE_AND_AGE_COMPLETENESS_UNQUALIFIED`,
  `orders.retention_window=UNKNOWN`, `orders.advanced_orders=OUT_OF_SCOPE`,
  `schema_qualification.order_scope=SCHEMA_ONLY_UNPROVEN`,
  `qualification=REQUIRES_INDEPENDENT_REVIEW`.

Custody extends from 70 to **74 immutable protected files** plus the separately
pinned Q6 transcript, preserving
`F:\AI\temp\arch152-pm-account-scope-attempt-14caf747bc4c4c94a6c6122b3bf19fc6`
(all four byte sizes, SHA-256 hashes, and internal cross-links independently
verified on disk):
- `attempt.json` (10,305 bytes, SHA-256 `736a0a6da06a6c7006640ea9a13e0a4d74a14d9a8a533ac2d56860dde20d35fd`)
- `worker-claim.json` (505 bytes, SHA-256 `bb008f7c225fdbfe63dffbc187631fd0d1a0470bb18d8e9374e4151931ffd7a4`)
- `evidence.json` (11,955 bytes, SHA-256 `ffc42e6cebf9b6063e59f4d2bc805f90b2fc6e7e6be829de2e9dfbf98971bb1d`)
- `completion-receipt.json` (900 bytes, SHA-256 `57900e82953253e9f871aa4d76f437892947a1dbc0e5e20a0ba40aa595f5aaa5`)

Q6 owner transcript preserved at
`F:\AI\temp\pm-account-scope-q6-owner-output-14caf747bc4c4c94a6c6122b3bf19fc6.txt`
(730 bytes, SHA-256
`260b73a0664a980aa3ee7ee793f8b3d3a9a1a42fca8eb7b03bd3083c03931f78`, verified
clean of secrets or raw account numbers). All 31 registered worktrees remain
intact with zero removals. Do not replay Q6 or any prior consumed attempt. No
account adoption, reconciliation, risk preview, supervised pilot, live order
placement, scheduler, or `FINAL_HOLDOUT` authority follows from Q6 acceptance.

## Historical — PM-BROKERAGE-ACCOUNT-SCOPE-Q5-C1 schema-authorized omitted cursor handling

Q4-C1 (`dd24aab77b9518de3d3cb78ffb75b8856cd60ab5` / tree
`04c8c0466964b0f43d1f064f4e9d8349142d210c`) was accepted and fast-forward
integrated after terminal feature FULL `47926039760` (attempt 1, 9/9 lanes +
`active-coverage-from-full` + 11 unexpired artifacts) and develop `47927438100`
(`DEVELOP_CERTIFICATION_REUSE=True`, `REASON=exact_feature_certification`).

Actual Q5 account-scope attempt `eeb337bdaff743bb83096261693c9c48` on accepted
Q4-C1 source is permanently consumed. It returned `AMBIGUOUS / CURSOR_INVALID`,
operator exit 2, in 77.9252389 s wall time, with `COMPLETION_RECEIPT=ABSENT`,
`SOURCE_STABLE=YES`, and clean native containment (`SUSPENDED`, `ASSIGNED`,
`DELIVERED`, 1 resume, `EXITED_ZERO` before the 60 s acceptance deadline,
`loopback_cleanup=NOT_REQUIRED`, `parent_cleanup=COMPLETE`,
`unresolved_native_resources=0`).

Q5 established live:
- `schema_qualification.status=MATCHED`, 1 `tools/list` page, 5 recognized read
  tools, 10/10 pinned Stage 2 schema SHA-256 digests matched live.
- `get_accounts` (`requests=1, responses=1`): `account_count=2`,
  `eligible_account_count=1`, `request_binding=SELECTED_FROM_EXACT_DISCOVERY_RESPONSE`.
- `get_portfolio` (`requests=1, responses=1`): read and validated cleanly.
- `get_equity_positions` (`requests=1, responses=1`): HTTP 200 SSE (1,243 bytes,
  1 SSE event, 1 JSON-RPC message, `sse_responses_validated=5`,
  `validation_stage=COMPLETE`, `rejection_detail=NONE`,
  `response_correlation=VERIFIED_FOR_RECEIVED_RESPONSES`, all prohibited
  dispatch counters zero) passed `mcp` 2.2.0 `jsonschema` validation against
  Robinhood's pinned `outputSchema`, then failed with `CURSOR_INVALID`.

Custody extends from 67 to 70 immutable protected files plus the separately
pinned Q5 transcript, preserving
`F:\AI\temp\arch152-pm-account-scope-attempt-eeb337bdaff743bb83096261693c9c48`:
- `attempt.json` (9,923 bytes, SHA-256 `a7c19013533825b54163ecdffbf725f2cee944bb3b451c3e91f3ebdf6afdcad6`)
- `worker-claim.json` (505 bytes, SHA-256 `72bc23e488bf4ed8200683888f5db3ed34052a757e5aceacf7b62c43d0e8b817`)
- `evidence.json` (11,545 bytes, SHA-256 `3da81a8aa40bb87dfb9d92ba3d8cac5a79cec0c1bfa3481f49e2d9f143943c7a`)

Q5 owner transcript preserved at
`F:\AI\temp\pm-account-scope-q5-owner-output-eeb337bdaff743bb83096261693c9c48.txt`
(730 bytes, SHA-256
`688fbfe8d344f13baa93d6f9b95b4edf315262bf511bf90bbda0b6377c394c97`). All 31
registered worktrees remain intact with zero removals.

Because `get_equity_positions` passed `mcp` 2.2.0 `jsonschema` validation
against Robinhood's closed `outputSchema` before raising `CURSOR_INVALID`, the
unique satisfying condition is that `data.next` has non-nullable
`"type": "string"`, is optional (omitted from `data.required`), and Robinhood
omits `data.next` on a terminal page. `windows_metadata_worker_entry.py`
previously called `data.get("next")`, collapsing key omission into `None` and
rejecting it in `_account_scope_cursor_value_allowed` because `null` is not in
the schema type, while `account_scope_next_cursor` unconditionally raised
`CURSOR_FIELD_MISSING` when `"next"` was absent.

Q5-C1 fixes both sites without weakening fail-closed invariants:
- `_account_scope_cursor_omission_allowed(tool)` permits omission ONLY when the
  pinned `outputSchema` and `data` object both enforce
  `additionalProperties: false`, declare `data.properties.next`, and omit
  `"next"` from `data.required`.
- `windows_metadata_worker_entry.py` distinguishes omitted `"next"`
  (`_MISSING_ACCOUNT_SCOPE_VALUE`) from explicit JSON `null` (`None`), still
  rejecting explicit `null` when `"null"` is disallowed and raising
  `CURSOR_FIELD_MISSING` if a required `"next"` field is omitted.
- `account_scope_observation.py` retains `allow_missing=False` by default
  (failing closed on omitted `"next"`), accepts omission only when explicitly
  schema-authorized by `_observe_account_scope_session`, and always rejects
  alternate cursor keys (`nextCursor`, `next_cursor`, `cursor`,
  `nextPageToken`, `next_page_token`).

Q6 actual account-scope qualification is BLOCKED pending Q5-C1 acceptance, its
own terminal hosted FULL certification (do not reuse `47926039760`), and
exact-SHA fast-forward `develop` integration with verified reuse.

## Historical — PM-BROKERAGE-ACCOUNT-SCOPE-Q4-C1 worker import-closure correction

Q3-C3 (`c16244bebfd76a0c650987152dbdac88942e13f1` / tree
`1cf00c8ad8e8e6c993a8dc0ea0e899975a3e25db`) was accepted and fast-forward
integrated after terminal feature FULL `47807606465` (attempt 1, 9/9 lanes +
`active-coverage-from-full` + 11 unexpired artifacts) and develop `47809107689`
(`DEVELOP_CERTIFICATION_REUSE=True`, `REASON=exact_feature_certification`).

Actual Q4 account-scope attempt `ca8e95b84e11427e9e96187988413b3c` on accepted
C3 source is permanently consumed. It returned `AMBIGUOUS / TOOL_READ_FAILED`,
operator exit 2, with `COMPLETION_RECEIPT=ABSENT`, `SOURCE_STABLE=YES`, and
clean native containment (`SUSPENDED`, `ASSIGNED`, `DELIVERED`, 1 resume,
`EXITED_ZERO` before the 60 s acceptance deadline, `loopback_cleanup=NOT_REQUIRED`,
`parent_cleanup=COMPLETE`, `unresolved_native_resources=0`). Wrapper wall time
(3,561.3040101 s) reflected a pre-consent PowerShell piping defect (`| Tee-Object`
buffered Python's no-newline interactive `input()` prompt before consent);
operator commands must never pipe interactive Python `input()` through
`Tee-Object`.

Q4 established live wire and schema facts:
- `attempt.json` persisted `arch152-pm-account-scope-authority/v2` and
  `account-scope-streamable-http/v2`.
- `schema_qualification.status=MATCHED`, 1 `tools/list` call/page, 5 recognized
  read tools, all 10 pinned Stage 2 schema SHA-256 digests matched live.
- Live Robinhood MCP POST SSE responses passed wire validation for
  `initialize`, `tools/list`, and `get_accounts` (`sse_responses_validated=3`,
  `json_responses_validated=0`, `session_response_validated=true`).
- `get_accounts` returned HTTP 200 `text/event-stream` (`content_encoding_class=IDENTITY`,
  11,042 bytes, 1 SSE event, 1 JSON-RPC message) and completed wire validation
  (`validation_stage=COMPLETE`, `rejection_detail=NONE`, `read_tool_calls=1`,
  `read_tool_responses=1`, `response_correlation=VERIFIED_FOR_RECEIVED_RESPONSES`,
  all prohibited dispatch counters zero).

Custody extends from 64 to 67 immutable protected files plus the separately
pinned Q4 transcript, preserving
`F:\AI\temp\arch152-pm-account-scope-attempt-ca8e95b84e11427e9e96187988413b3c`:
- `attempt.json` (9,897 bytes, SHA-256 `95d18f331f960417332464452cafdf88be79ad013fedf6ee1a80d4130510687a`)
- `worker-claim.json` (505 bytes, SHA-256 `e8a9de97fd85d9e65397eaa7547b71bc2039dbba9485d517592d3dac9904895a`)
- `evidence.json` (11,491 bytes, SHA-256 `3b56f11a457070c67e5b8ad63b8ee8315dca81077f312fcfc2f4f2ed32c2a71d`)

Q4 owner transcript preserved at
`F:\AI\temp\pm-account-scope-q4-owner-output-ca8e95b84e11427e9e96187988413b3c.txt`
(1,984 bytes, SHA-256
`5a681cc81f0b7287d6742db114368bd44e9dbbc0e5e11d67c89ee20068f73370`). All 31
registered worktrees remain intact with zero removals.

Offline reproduction on Windows Python 3.14.3 under the worker's exact
`python -I -S -B` and `install_stage2_import_closure_guard` with installed
`mcp` 2.2.0, `httpx2` 2.13.1, `jsonschema` 4.26.0, `referencing` 0.37.0, and
`attrs` 26.1.0 reproduced the exact Q4 signature (`AMBIGUOUS / TOOL_READ_FAILED`,
`schema_status=MATCHED`, `read_tool_calls=1`, `read_tool_responses=1`,
`sse_responses_validated=3`, `phase=GET_ACCOUNTS`, `validation_stage=COMPLETE`,
`rejection_detail=NONE`, `account_selection_bound=False`): `ClientSession.validate_tool_result`
lazily imports `jsonschema` on the first `tools/call` with an `outputSchema`,
and `_STAGE2_ALLOWED_THIRD_PARTY` in `windows_metadata_worker_entry.py`
admitted `jsonschema`, `jsonschema_specifications`, `referencing`, and `rpds`
while omitting their required runtime dependency `attrs`/`attr`, causing
`ModuleNotFoundError: blocked non-allowlisted third-party module: attrs`
inside `call_tool`, which `account_scope_observation.py` maps to
`TOOL_READ_FAILED`. Because the original Q4 worker exception text was discarded,
exact retrospective exception text is unrecorded; offline reproduction proves
this missing allowlist dependency unconditionally prevents any `outputSchema`-
validated `tools/call` from succeeding in the isolated worker.

Q4-C1 adds `"attr"` and `"attrs"` to `_STAGE2_ALLOWED_THIRD_PARTY` and adds
both always-run import-closure unit coverage and an optional-SDK isolated
`python -I -S -B` five-tool POST SSE + `outputSchema` regression test proving
`CAPTURED_FOR_REVIEW / ACCOUNT_SCOPE_OBSERVATION_COMPLETE` (`calls=5`,
`responses=5`, `sse_validated=7`, `bound=True`). No other transport, wire
policy, reservation authority, schema, or worker contract is altered. Q5 actual
account-scope qualification is BLOCKED pending Q4-C1 acceptance, its own
terminal hosted FULL certification (do not reuse `47807606465`), and exact-SHA
fast-forward `develop` integration with verified certification reuse.

## Historical — PM-BROKERAGE-ACCOUNT-SCOPE-Q3-C3 reservation authority and wire-policy consistency

Q3-C1/C2 transport corrections remain accepted, and Q3-C2 executable
(`ac6d32d85a56b1e22a1f786d1d21b2ec3505c9b4` / tree
`31e07e9cb2ce3c98b78ea88ff1edac6929cc8920`, feature FULL `47790160261`, develop
`47792446249` terminal SUCCESS with exact feature certification reuse) plus its
documentation closeout (`c8ae6002e93f0e14ada35438d8ccf79e255c829f` / tree
`74310ffffe36498763223bccdbf48a55f6234694`, feature docs `47792987881`, develop
docs `47793452200` terminal SUCCESS) are completely integrated.

During final Q4 preflight, a source-authority mismatch was discovered in
`src/trading_bot/portfolio_manager/qualification_attempt.py`:
`_account_scope_authority_material()` still emitted the obsolete JSON-only wire
policy (`arch152-pm-account-scope-authority/v1`,
`arch152-pm-account-scope-json-wire/v1`, `CORRELATED_JSON_ONLY`,
`sse=REJECTED`), contradicting `_ACCOUNT_SCOPE_WIRE_POLICY_VERSION`
(`account-scope-streamable-http/v2`) and v2 evidence
(`JSON_AND_BOUNDED_POST_SSE_NO_GET`). Because `_reserve_profile_attempt()`
persists `account_scope_authority` in each newly consumed `attempt.json` and
`_valid_account_scope_reservation()` / `claim_pm_account_scope_worker_attempt()`
enforce exact equality against `_account_scope_authority_material()`, C3
updates the reservation authority to `arch152-pm-account-scope-authority/v2`:

- Nested `wire_policy.wire_policy_version` binds directly to
  `_ACCOUNT_SCOPE_WIRE_POLICY_VERSION` (`account-scope-streamable-http/v2`),
  removing the obsolete `arch152-pm-account-scope-json-wire/v1` schema string.
- `wire_policy.response_format` binds to `_ACCOUNT_SCOPE_RESPONSE_FORMAT`
  (`JSON_AND_BOUNDED_POST_SSE_NO_GET`), shared with `wire_observation`.
- `wire_policy` records `sse="BOUNDED_POST_RESPONSE_ONLY"`,
  `standalone_get_stream="REJECTED"`, `last_event_id="REJECTED"`,
  `resumption="REJECTED"`, `automatic_retry=False`, and the four enforced
  response/SSE ceilings from existing source constants
  (`maximum_response_bytes=2_097_152`, `maximum_sse_events=64`,
  `maximum_sse_lines=4_096`, `maximum_sse_messages_per_response=1`).
- The attempt reservation envelope (`arch152-pm-account-scope-attempt-reservation/v1`),
  five-tool allowlist, schema baseline, 120/60/10-second deadlines, read/page/
  row/quote budgets, and non-adoptable disposition remain unchanged.
- The accepted Q3-C1/C2 transport parser, worker, supervisor, native
  containment and account reader remain unmodified.
- Historical v1 attempts and packets (including permanently consumed Q3 attempt
  `8883deb0da1f4b7d8c01a1611fdc5a50`, all 64 protected custody files, the
  separately pinned Q3 live transcript, and all 31 registered worktrees) remain
  immutable and untouched.

No Q4 attempt has been reserved or executed. Q4 actual account-scope
qualification is BLOCKED pending C3 source acceptance, C3's own terminal hosted
FULL certification (do not reuse `47790160261`), and exact-SHA fast-forward
`develop` integration with verified develop certification reuse. Because C3
carries these current documentation updates, no recursive docs-only closeout is
required. Only after C3 acceptance and integration may one fresh separately
reviewed owner Q4 operation proceed with existing fresh token, explicit local
account fingerprint and exact interactive consent. Original Q3 cause remains
unconfirmed; actual provider compatibility and order semantics remain
unqualified, and no adoptable account state or trade authority follows from a
successful observation.

## Historical — Accepted Q3-C1/C2 executable integration

Executable ac6d32d85a56b1e22a1f786d1d21b2ec3505c9b4 /
31e07e9cb2ce3c98b78ea88ff1edac6929cc8920 accepted for source only.
C1 FULL 47779604952 retained; C2 feature FULL 47790160261 and develop
47792446249 terminal SUCCESS, exact feature certification reuse verified.
Combined eleven-path two-commit range; seven C2 paths. All nine FULL
lanes, active coverage and eleven retained artifacts verified. Owner
ordinary integration PASS, 64/64 protected files, pinned Q3 transcript
and 31 worktrees preserved. No duplicate FULL.

## PM-BROKERAGE-ACCOUNT-SCOPE-Q3-C2 wire prohibition and diagnostic integrity correction

Independent exact-source review of Q3-C1 (`499ef0ff0645106ab19050d71bf2a22beb382da9`
/ tree `61cfc7e196d8e244fb1c5acf21f353feb0a95ad8`, terminal FULL `47779604952`
attempt 1 SUCCESS) accepted the bounded JSON/POST-SSE transport design in
principle and identified two localized contract defects, both reproduced offline
before correction:

1. **Defect A — Explicit `Last-Event-ID` prohibition:** `AccountScopeWireGuard._validate_request`
   enforced POST-only dispatch but did not explicitly reject a supplied
   `Last-Event-ID` request header. C2 adds an explicit case-insensitive
   `Last-Event-ID` rejection before HTTP dispatch (covering ordinary casing,
   mixed casing, empty values, and multi-item headers) without adding resumption
   or modifying `MetadataWireGuard`.
2. **Defect B — Diagnostic phase and count integrity:**
   - **B1 (Stale per-response diagnostics):** Authorizing a new request previously
     updated `phase` without clearing prior per-response status, media type,
     encoding, observed byte, or SSE counters until `validate_http_response`
     ran. C2 resets per-response diagnostic fields immediately on every newly
     authorized request dispatch while preserving cumulative
     `session_response_validated`, `json_responses_validated`, and
     `sse_responses_validated` counters and keeping the first terminal failure
     diagnostics frozen against teardown exceptions.
   - **B2 (Truthful observed byte counts and saturation accounting):** Header-only
     `Content-Length` rejections (oversized, malformed, duplicate, or nonzero on
     `notifications/initialized`) no longer manufacture observed body bytes
     (`observed_response_bytes=0`, `count_basis=EXACT_LOCAL_OBSERVED`), using
     explicit fixed rejection details `DECLARED_CONTENT_LENGTH_EXCEEDED`,
     `CONTENT_LENGTH_INVALID`, and `NOTIFICATION_NONEMPTY_BODY` (with streamed
     nonempty notification bodies also classified as `NOTIFICATION_NONEMPTY_BODY`).
     When actual observed response bytes, SSE events, or SSE messages exceed
     their bounded ceilings and saturate, diagnostics switch to explicit
     lower-bound accounting (`LOWER_BOUND_SATURATED_LOCAL_OBSERVED`), preserving
     `EXACT_LOCAL_OBSERVED` for exact observations and
     `LOWER_BOUND_UNAVAILABLE_WORKER_REPLY` when no worker reply is available.

The existing v2 worker reply and v2 evidence schemas (`arch152-pm-account-scope-worker-reply/v2`,
`arch152-pm-account-scope-observation/v2`, `account-scope-streamable-http/v2`)
remain unchanged in structure (C1 was never used in a live attempt); historical
v1 packets (including consumed Q3 attempt `8883deb0da1f4b7d8c01a1611fdc5a50`)
and all 64 protected custody files plus the Q3 live transcript and 31 worktrees
remain untouched. No live provider operation was performed, and the actual Q3
incident cause remains unconfirmed.

## PM-BROKERAGE-ACCOUNT-SCOPE-Q3-C1 Streamable HTTP response compatibility and diagnostic correction

Actual Q3 account-scope attempt `8883deb0da1f4b7d8c01a1611fdc5a50` on
`d16dde7301ba0d68a26084e1220e2260db16b1ab` / tree
`a40bb8536020533dc2b0ff7a2d756f207dec6d6d` (retained executable FULL
`47762051154`) is permanently consumed. It returned
`AMBIGUOUS / ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED`, operator exit 2, in
86.8523292 s wall time, with `LIVE_VERIFIED_ACCEPTANCE=NO`,
`SCHEMA_STATUS=NOT_ATTEMPTED`, `TOOLS_LIST_CALL_ATTEMPTS=0`,
`TOOLS_LIST_PAGES=0`, `READ_TOOL_CALLS=0`, `READ_TOOL_RESPONSES=0`,
`ACCOUNT_BINDING=NOT_ESTABLISHED`, zero prohibited dispatch counters, and
`COMPLETION_RECEIPT=ABSENT`. Native containment completed cleanly: suspended
worker creation, Job assignment, request delivery, one resume, `EXITED_ZERO`
before deadline, loopback cleanup `NOT_REQUIRED`, parent cleanup `COMPLETE`,
zero unresolved native resources, and `SOURCE_STABLE=YES`. No account or order
data was retrieved. Because the v1 packet discarded the HTTP status, media
type, and exact rejection predicate, the actual Q3 incident cause remains
unconfirmed; it must not be characterized as an account selection, schema
drift, or order parser failure.

Custody extends from 61 to 64 immutable protected files without modifying prior
manifests or fingerprints, preserving
`F:\AI\temp\arch152-pm-account-scope-attempt-8883deb0da1f4b7d8c01a1611fdc5a50`:
- `attempt.json` (9,542 bytes, SHA-256 `e73106ae4c2a16d8c327e52dca44705aaa9dbf2e6596649f5f2f12cdd662bf80`)
- `worker-claim.json` (505 bytes, SHA-256 `c9c8df2bdfbc4e40da7abdaf64ba42d050f9022fee15e3f6249bf6e88a8fb2f9`)
- `evidence.json` (10,823 bytes, SHA-256 `cf2ae2ccf41267685e9aeeb4affc509f408a615b8075575c0f345b7455a81fa8`)

The owner live transcript is also preserved at
`F:\AI\temp\pm-account-scope-q3-owner-output-8883deb0da1f4b7d8c01a1611fdc5a50.txt`
(1,368 bytes, SHA-256
`fdc0f7671389f38ae2aa7e21fbd02602e1d1172212c0376894be4265cf99bbf1`). All 31
registered worktrees remain intact with zero removals.

Offline reproduction on Windows Python 3.14.3 with installed `mcp` 2.2.0,
`mcp-types` 2.2.0, `httpx2` 2.13.1, `httpcore2` 2.13.1, `anyio` 4.15.1, and
`pydantic` 2.13.4 proved a concrete protocol compatibility deficiency before
`tools/list`: `AccountScopeWireGuard.validate_http_response` rejected any POST
response whose media type was not `application/json`, even though the MCP
2025-03-26 Streamable HTTP transport permits both `application/json` and
`text/event-stream` responses to POST requests (and `StreamableHTTPTransport`
advertises both in `Accept`). This proves a concrete offline defect; it does
not prove that the actual Q3 provider response was SSE.

Q3-C1 updates the account-scope wire policy to
`account-scope-streamable-http/v2` (`JSON_AND_BOUNDED_POST_SSE_NO_GET`),
preserving the existing JSON path and adding bounded POST `text/event-stream`
support through one shared raw JSON-RPC validation path. Correlation validates
the original wire JSON-RPC response `id` before SDK consumption (preventing
`StreamableHTTPTransport._handle_sse_event` ID normalization from masking
mismatches), distinguishes SSE `id:` from JSON-RPC `id`, handles chunked
UTF-8, BOM, `\r\n`/`\r`/`\n` endings, comments, priming/control events with
empty `data`, and multiline `data:`, rejects unsupported event types, unknown
fields, server requests, unrelated notifications, duplicate/conflicting events,
truncation, and compression (`Accept-Encoding: identity`), and closes the POST
response stream immediately after the single validated response event without
waiting for EOF. Finite bounds within the unchanged 2,097,152-byte response
ceiling are `ACCOUNT_SCOPE_MAX_SSE_EVENTS=64`,
`ACCOUNT_SCOPE_MAX_SSE_LINES=4096`, and `ACCOUNT_SCOPE_MAX_SSE_MESSAGES=1`,
enforced under the absolute remaining acceptance deadline (60 s acceptance,
10 s per request, 120 s cold preparation, 1 session, 20 metadata pages, 58 read
calls, automatic retry forbidden). Standalone GET streams, `Last-Event-ID`,
resumption, reconnects, retries, and redirect endpoint expansion remain
forbidden.

Sanitized transport diagnostics (`PMAccountScopeTransportDiagnostics`) propagate
closed, allowlisted phase, session-response-validated, HTTP status class, media
type class, content-encoding class, validation stage, fixed rejection detail,
count basis, and bounded observed byte/event/message/response counts through
`arch152-pm-account-scope-worker-reply/v2`, `PMAccountScopeAttemptResult`,
`arch152-pm-account-scope-observation/v2`, and safe operator stdout, without
persisting raw bodies, headers, session IDs, SSE IDs, exception text, or
financial data. Historical v1 packets (including Q3) remain immutable and are
never rewritten. The five-tool allowlist, ten pinned Stage 2 schema digests,
account-selection rules, `CURRENT_PROVIDER_ORDER_SCOPE_UNQUALIFIED`, and
`adoptable=false` remain unchanged. No live provider operation was performed.

## Accepted PM-BROKERAGE-ACCOUNT-SCOPE-Q2-C1 executable integration

Accepted source 22ae435cdb20237401aca38f300fe37512eab39c /
fba93421141b5d63950f8850431dcee7bf7c107b. Two-commit 16-path range from
8f0a201409687970e0d04d8ab6829d0a413f1371. Original red FULL
47757237227 preserved; C1 test-only optional-SDK absence correction.
Final feature FULL 47762051154 and develop 47769809562 terminal SUCCESS;
exact feature certification reuse, nine lanes and active coverage passed.
Eleven artifacts available. Owner reports 61/61 files and 31 worktrees
preserved. No local FULL duplication. Source acceptance only; actual
account-scope attempt not executed.

Next: terminal docs synchronization and separately reviewed owner command,
explicit local selected-account fingerprint, fresh attempt ID and exact
interactive consent. Current guard requires explicit empty arguments
for get_accounts; omission fails closed. JSON-only/no SSE or compression
is conservative and not actual provider response qualification. Exact pins
and compatible schema shapes before reads. No refresh, reconnect, retry
or legacy PM2A read. Preserve sanitized packet and live parent acceptance;
disk receipt alone insufficient. Returned-feed exhaustion is not
account-wide coverage; no adoption or trading authority follows.

## Actual PM-BROKERAGE-METADATA-Q1-C1 Stage 2 acceptance

Actual attempt 41396c3bfff9422ab9a31de38172396e on
dd3a21f25219c1ca2f279059ece77a16e255c0f1 /
b7735a0d749e9e14ca91f5679a5e373053fe0f82 accepted for metadata only.
Retained feature FULL 47644263930; feature/develop docs gates
47647203112 / 47702815265 SUCCESS. Four packet fingerprints and byte
lengths independently reconstructed and matched, all eleven hosted
artifact digests and nine lane jobs matched, source stable. Live
CAPTURED_FOR_REVIEW, SCHEMAS_CAPTURED_FOR_REVIEW_ONLY, exit 0,
90.9087325 s including cold source preparation; worker exit before 60 s
acceptance deadline, completed cleanup, zero unresolved native resources.
One session entry/open and one tools/list attempt/page, EXACT counts,
all seven prohibited dispatch counters zero. Callback NOT_REQUIRED;
browser termination NOT_CLAIMED. Prior 57 files preserved per owner;
four new immutable packet files extend custody to 61. No replay.

Observed schema classification COMPLETE, pagination complete, 94 other
tools quarantined. All input and output schema shapes CLOSED. The observed
five-tool facts are:

| Tool | Account argument | Account echo | Cursor argument/response |
| --- | --- | --- | --- |
| get_accounts | ABSENT | PRESENT | NOT_REQUIRED |
| get_portfolio | PRESENT_REQUIRED | ABSENT | NOT_REQUIRED |
| get_equity_positions | PRESENT_REQUIRED | ABSENT | PRESENT |
| get_equity_quotes | ABSENT | NOT_REQUIRED | NOT_REQUIRED |
| get_equity_orders | PRESENT_REQUIRED | ABSENT | PRESENT |

Exact input/output schema SHA-256 pairs, in that order:
- get_accounts: cd1a463c46d6264134447db17a8c3c7abe5b9a2488c6d759fea66da1f96b133e / 34fe12ebeaef18d6be9a31a99a255d8c5d571fe9bbf722d0e5e1b7dfeedc29a3
- get_portfolio: 22ef1e9a1124f2e4902e8bd81017f2ed0ce42b0b2ae2f3e2949f8f8589a8c986 / 58f1626c646854cf8b354c251e39fe999327103724d163108698d7910b16996b
- get_equity_positions: 989491d0711a0844cdb991423abb77828ef9db9477c773f9790a19990a624ce6 / 010ffc0de429a2916fc78792b5cfa2f62d80cab73d6d04d46776c53335ef7bf0
- get_equity_quotes: 359dc06d9dcaec8c64bc66a55fcee797698a3ab547df6bf63d1eab659146fe2a / 2c9902585f5fd79da4958692eb15cd5b00260992bdb0a0a06c4150b77d3b10f7
- get_equity_orders: a97620b8c7ec6114313473414ea1f3b028d583265619e0fab518a52416157393 / 676ae79486001b30e08b70e657762d8d7d3409fd27b0c25db3180e970029d712

These are sanitized metadata facts, not raw schemas or actual account/order
observations. The existing PM2A schema gate requires the absent portfolio
and position/order account echoes; its bounded agentic-only query remains
insufficient for account-wide synchronization. A required account argument
and cursor support do not establish all-source coverage or independent
account binding. SCHEMA_ONLY_UNPROVEN and
CURRENT_PROVIDER_ORDER_SCOPE_UNQUALIFIED remain. At that boundary, the next
step was source/design review of account binding and order coverage; no actual read,
account adoption, reconciliation, preview, or execution authorized.

## Historical C1 executable integration

C1 source/certification accepted and fast-forward integrated at
`6ca81de6ffb48b446ad0ab6f4a664053db35b986` / tree
`0225e638fdda1b8c1ead7f2f52fe563ba0146ebb`. Feature FULL 47644263930
and develop 47646809458 terminal SUCCESS; nine feature FULL lanes and
active coverage proof passed, develop exact feature certification reuse
confirmed, no duplicate FULL. Owner reports 57/57 protected files preserved
and all 31 registered worktrees retained; local bytes not independently
accessed. No additional local certification required.

The original actual Stage 2 attempt remains consumed. C1 is executable
source acceptance only at that time; actual metadata qualification was pending. After
terminal docs-only synchronization, separately review a fresh token-only
owner attempt under the unchanged native containment, deadline, dispatch
and no-retry constraints. Stage 1 remains accepted subject to fresh token
validation; no automatic OAuth or refresh fallback. No account/order
observation, adoption, operational strategy, order preview or trading
authority follows.

## PM-BROKERAGE-METADATA-Q1-C1 source correction

Actual Stage 2 attempt `fd46a5c716054692898e7e20733a2496` is permanently
consumed. It returned `AMBIGUOUS / PROVIDER_SESSION_OR_LIST_FAILED`,
operator exit 2, in 63.2220335 seconds. The suspended worker was assigned
to the Job, received its request, resumed once and exited zero before the
deadline. Cleanup completed with zero unresolved native resources and
callback cleanup `NOT_REQUIRED`. Provider counts were `LOWER_BOUND`.
One auth factory invocation and one session entry were attempted, with
zero opened sessions, list attempts and pages, null schema qualification,
and zero in the seven prohibited dispatch counters. In Stage 2 the factory
counter tracks the token-only auth factory and cannot establish OAuth
discovery or refresh. The consumed attempt and accepted Stage 1 evidence
remain in custody.

An offline reproduction on Windows Python 3.14.3 under the worker's
`-I -S -B` roots exercised MCP 2.2.0, HTTPX2/HTTPCore2 2.13.1 and AnyIO
4.15.1 through real session entry. MCP's legacy initialize request sends
`params._meta = {}`. The prior wire guard rejected that field before
HTTP dispatch. Stage 1 built its initialize-only POST directly without
this field. The original Stage 2 exception was discarded, so the offline
reproduction establishes a defect consistent with the retained counters.

The guard now accepts only the empty object for the optional initialize
`_meta` field. The real SDK regression negotiates the same `2025-03-26`
response version observed in Stage 1, sends the initialized notification,
and fetches two synthetic metadata pages, including a separate case with
one optional SSE GET. The legacy handshake, pinned endpoint, reserved
cursor and request limits still apply. The regression rejects same-origin
path recovery, HTTP 401/403, expired credentials, malformed negotiation
and list errors. The offline transport intercepts dispatch before network
I/O. No real credential, provider, account, order, or native qualification
operation occurred during the correction.

Existing evidence and reply shapes are preserved. The allowlist now
distinguishes dependency imports, SDK composition, credentials, HTTP
authorization, wire policy, HTTP transport, MCP initialization and list
failures alongside the existing deadline and cancellation reasons. The
existing counters indicate whether session entry or page retrieval was
reached. Failure evidence retains fixed reason codes and `LOWER_BOUND`
where counts are uncertain. Exception text and raw provider material are
excluded from those records. Real Stage 2 qualification requires review of
this source and a separately reviewed fresh owner attempt.

## Actual PM-BROKERAGE-OAUTH-Q1 acceptance

Actual Stage 1 owner attempt 5214b4aa9e7641759a23a86664c98c32 returned
READY, exit 0, one OAuth challenge, verified initialize protocol
2025-03-26, stored token and client information, zero tools/list or
tools/call, zero remaining callback listeners. Wall time 90.0912511 s;
reservation-to-observation 34.049969 s. Exact sanitized attempt and
evidence hashes independently reconstructed; paths and freshness
evidence in handoff. Browser termination and external navigation
containment not claimed. No ambiguity/partial credential writes
reported. Token LastWritten plus expires_in freshness passed at
observation, not proof of future validity. Stage 2 must separately
validate token and actual metadata within native containment, with
zero OAuth/refresh/browser or tools/call. No account, order or
execution authority follows. Prior source-only descriptions below
are historical; Stage 2 is now accepted only as described above.

## Current source disposition — PM-REAL-READINESS-C3

C3 executable source `d374af490a99431f4d99b5316bc72c2e80fa41c3`, feature FULL 47611082157,
develop 47612146301 terminal SUCCESS. Explicit Stage 1 OAuth and Stage 2
contained metadata operator wiring was source accepted before the actual
Stage 1 and Stage 2 attempts recorded above. The native synthetic
acceptance is its own qualification.

Stage 1: explicit owner consent, create-once attempt, initialize-only MCP
challenge using existing SDK OAuth factory and reviewed Windows token/client
storage. Shared Stage 2 freshness policy verifies stored token availability
and LastWritten/expiry constraints; 120 s readiness deadline with remaining
timeout passed to the runner, not a guarantee every external action is
interruptible at that instant. HTTPX request hook and callback URI policy
do not constrain external browser navigation; browser termination NOT_CLAIMED.
Cancellation/partial credential writes can be ambiguous. No automatic replay.

Stage 2: separately authorized reservation-bound Windows native worker,
callback-free token-only mode, reviewed import-name/origin guard installed,
no refresh or OAuth fallback, bounded initialize and tools/list, no tools/call.
No-listener evidence is not external browser cleanup proof. Missing/expired
token and 401/403 fail closed. Unknown expires_in uses max-age ceiling rather
than claiming server expiration is known. Import-origin checking is not
cryptographic dependency content attestation. Actual metadata deadline and
provider schema were unqualified at that source-only boundary. Preserve mandatory native cleanup and
foreground ownership hold. Both operators need exact independently reviewed
owner commands; this source closeout does not authorize execution.

All selected-account/order, account-wide scope, adoption, risk and actual
execution boundaries below remain gated. No live-money authority.

The application presents a fixed progression in Risk & Safety. Independently
qualify native process containment, provider metadata schema, selected-account
and order observation, adoption and reconciliation, read-only risk preview,
and supervised execution in that order.

The existing metadata observer remains metadata-only. Its transport permits
the bounded session and `tools/list` shape and rejects `tools/call`,
automatic reconnect, resumption and retry. The synthetic native owner
procedure does not establish OAuth or external browser termination.
A later metadata attempt requires an independently reviewed scope and
containment disposition for those external operations.

The existing injected Robinhood read observer maps only its documented
portfolio, positions, quotes and bounded agentic order fields. Its agentic
window cannot establish account-wide scope, including manual and external
orders. Account and order observation needs its own qualified authority and
evidence for selected-account identity, coverage and pagination, freshness,
unleveraged buying power, chronology, and currency. Adoption and
reconciliation need independently qualified stable order identifiers,
terminal and partial-fill mappings, cumulative fill chronology, and
out-of-band order coverage.

A supervised pilot additionally depends on exact tool permissions,
submit/settle semantics, duplicate and lost-response behavior, independently
admitted strategy and risk inputs, and explicit owner authority. No production
provider or execution adapter is connected. The synthetic application exercises
fresh observation, deterministic risk, exact approval, durable reservation,
one fake submit, no resend, and restart recovery status. When selling before a
buy, it requires a new observation and approval and does not credit assumed
sale proceeds.

## PM-BROKERAGE-ACCOUNT-SCOPE-Q2 source implementation boundary

Q2 adds a separate selected-account and ordinary-equity observation profile.
It is source-only and does not create an adoptable `PortfolioObservation` or
authorize reconciliation, risk preview, execution, scheduling, or trading.
Actual provider operations and account/order reads remain unperformed.

The in-memory selected account is the unique eligible `get_accounts` row whose
SHA-256 fingerprint matches the explicit lowercase owner-selected value. The
raw account number is used only for the exact `get_portfolio`, positions and
orders request arguments. Discovery match, request binding, response
correlation, provider scoping assumptions, account echoes, and independent
corroboration remain distinct evidence. Missing echoes do not establish
independent identity; contradictory echoes fail closed. No returned order is
admitted as bot-owned.

The profile uses the five Q1 input/output schema pairs above, pinned in source
to schema-baseline attempt `41396c3bfff9422ab9a31de38172396e` and accepted
packet evidence SHA-256
`f9736e5e1170c2388062a38c2a5d8c2919bc690e138f2015011578a317e74dc7`.
In-session schema qualification must be complete and paginated, match all ten
digests, and pass closed-path checks for the actual reader. Drift, missing
parser fields, unsupported cursor terminal semantics, or incompatible quote
constraints block every account/order read.

The worker permits only these sequential shapes: `get_accounts {}`;
`get_portfolio {account_number}`; positions and unfiltered ordinary-equity
orders with the selected account plus only a response-derived one-use cursor;
and quote batches containing only unique validated symbols from the selected
account's parsed positions. It rejects all other tools, filters, cursors,
account values, request envelopes, replays, retries, reconnects and session
recovery before dispatch. Quotes use at most 20 symbols per request, 50 quote
calls and 58 total read calls. Positions and orders are each limited to three
pages, with 1,000 positions and 300 orders. The 60-second acceptance window
includes final source verification and cleanup; it does not guarantee every
account fits.

The account-scope profile preserves the existing Stage 2 HTTP transport but
accepts bounded correlated JSON responses only. It disables the SDK's
background GET stream, rejects SSE and compressed responses, and validates
the raw JSON-RPC ID before SDK parsing. The actual provider response format for
these account/order calls remains unobserved; the earlier accepted Stage 2
operation called only `tools/list`. A non-JSON response therefore fails closed
and consumes the attempt.

Evidence stores only sanitized counts, fixed classifications and hashes. It
does not store account numbers, symbols, financial values, IDs, cursors,
schemas, or provider text. `CURRENT_PROVIDER_ORDER_SCOPE_UNQUALIFIED`,
advanced-order coverage `UNKNOWN_OUT_OF_SCOPE`, independent corroboration
`NOT_PERFORMED`, and account adoption `NO_GO` remain. Even a successful future
read would establish request-bound observation only, not atomic snapshot,
all-source/all-age history, terminal retention, or operationally complete
exposure.

Any future owner execution requires independent source review and a fresh
explicitly reviewed attempt. Its distinct CLI route requires a lowercase
selected-account SHA-256 and the exact interactive consent text
`AUTHORIZE ONE READ-ONLY PM ACCOUNT-SCOPE QUALIFICATION`. Proposed syntax only:

```powershell
$repo = 'F:\AI\worktrees\ai-trading-bot-portfolio-manager-current'
$python = 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe'
$oldPythonPath = $env:PYTHONPATH
try {
    Set-Location $repo
    $env:PYTHONPATH = Join-Path $repo 'src'
    & $python -B -m trading_bot.portfolio_manager.windows_metadata_operator `
        --execute-pm-account-scope `
        --selected-account-fingerprint 'REPLACE_AFTER_ACCEPTANCE_64_LOWERCASE_HEX' `
        --attempt-id 'REPLACE_WITH_FRESH_32_LOWERCASE_HEX' `
        --expected-source-head 'REPLACE_WITH_REVIEWED_40_LOWERCASE_HEX' `
        --expected-source-tree 'REPLACE_WITH_REVIEWED_40_LOWERCASE_HEX' `
        --source-certification-run-id 'REPLACE_WITH_RETAINED_RUN_ID'
}
finally {
    if ($null -eq $oldPythonPath) {
        Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
    } else {
        $env:PYTHONPATH = $oldPythonPath
    }
}
```

The interactive prompt is an additional explicit consent gate. This source
implementation, schema preflight, commit, or CI result alone authorizes no
provider operation.
