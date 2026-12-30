# AI Trading Bot - Current Handoff

## Current transition — Bot 1 PM clock-skew guard (`d0bef9e8`), Bot 2 Path A live quotes (`5a6be94b`) & modernized path-routed CI

Verified `develop` baseline brings **Bot 1 (`PortfolioManager.exe`)** and
**Bot 2 (`IntradayBot.exe`)** into full 50/50 co-resident production readiness
on Robinhood MCP account `f377529245bd`, backed by the modernized unified CI
workflow (`.github/workflows/ci.yml` + `scripts/ci_router.py` +
`scripts/admit_bot.py`, retiring legacy `checkpoint-source-gates.yml`,
`bot-scoped-gates.yml`, and `gui-source-gates.yml`):

- **Bot 1 PM (`src/trading_bot/portfolio_manager/`, `16325ef4`–`d0bef9e8`):**
  - Added bounded broker clock-skew alignment (`align_decision_clock_for_broker_skew()`,
    `<= 10 s`, zero slippage impact; `> 10 s` still fails closed) across
    `live_shadow_capture.py`, `supervised_pilot_cli.py`, and
    `application_service.py` plus `blocked_leg_count` / `blocked_leg_reasons`
    `WARNING` alerts in `gui_autonomous_live_loop.py` so 1–3 s Windows NTP
    drift cannot falsely block live orders as `STALE_PRICE` (`d0bef9e8`,
    hosted Bot 1 CI `52850718047` green).
  - Upgraded `pm_shadow_strategy.py` to Policy 1b asymmetric drift handling
    (`5f97ae86`, hosted Bot 1 CI `52626616842` green): uninvested cash deploys
    immediately into underweight active month-end targets (no `5%` buy
    deadband, subject to `$1.00` minimum notional and `RiskPolicy` caps) while
    retaining the `5%` overweight deadband on `REDUCE` trims to avoid taxable
    churn; paired with read-only shared-symbol Bot 2 open-lot isolation
    (`load_bot2_open_lot_quantities()` in `bot_isolation.py`, filtering
    `status='OPEN' AND shadow_only=0`) so Bot 1 never touches Bot 2's shares on
    overlapping symbols (`c86d979b`).
  - v1.1 `SPY` buy-and-hold edge tracker, weekly after-hours AI research,
    Diagnostics PST log parity, `PM-COEXIST-1` automatic Bot 2 reserve
    (`auto_bot2`) & bidirectional `SharedOrderOwnershipRegistry` wiring,
    modernized Activity/Holdings tables, `SCALED_PORTFOLIO` percentage caps
    with explicit `Save caps`, `[BOT 1 PM]` Discord alerts, NYSE early-close
    & holiday-week handling, and table/log scroll-wheel containment.
  - Pre-open health check & sibling signature fixes with permanent AST
    call-signature invariant test (`e21d82be`), held peer-bot quote capture
    for non-universe holdings (`GLD`, `TLT`) & persisted `Local UI poll
    interval` (`f5a71da8`/`0f3c1bfe`), live read-only UI auto-refresh
    `QTimer` (`30 s` floor, `0` orders) with `shadow-refresh-*` pruning
    (`f8b7e736`), and holiday/weekend `session_date=None` guard in
    `_render_diagnostics()` plus `QThreadPool.start()` ordering with
    `setAutoDelete(False)` (`58357caf`).
  - Rebuilt standalone `F:\AI\PortfolioManager\PortfolioManager.exe` from
    `d0bef9e8` (boots safely disarmed in `Read-only / shadow`; operator arms
    Continuous Live 7-day check-in before next NYSE open `2026-12-31`
    `6:35 AM PST` to deploy Bot 1's full 50% sleeve).

- **Bot 2 Path A (`src/trading_bot/intraday_bot/`, `52f273c9`, hosted FULL CI `51907054854` 100% green):**
  Completes the Bot 2 Path A desktop implementation, post-audit hardening,
  Windows resilience, early-close hygiene, 24/7 wall-clock watchlist
  auto-refresh with live `NEXT MM:SS` countdown, Open Lots `Current Price`
  column, dated `[YYYY-MM-DD HH:MM:SS ET]` Activity Log (100 entries),
  9-column Daily Cycle History (`Executed (ET)` + `Notes`), and standalone
  Option B fast single-bot CI (`.github/workflows/bot-scoped-gates.yml` +
  `scripts/admit_bot.py`):

- **Strategy & Split Locked:** `BOT2_PATH_A_ETF_IBS_V1` (`E1c_All24`: 24-ETF
  `IBS <= 0.20` mean reversion, 4 equal slots with fractional shares enabled
  by default `>= $1.00` notional matching Bot 1's Robinhood MCP contract,
  `15:50 ET` execution, exit on `price > prior_day_high` or `5` trading days,
  100% long-only `<= 1.0x`), paired `50% / 50%` with Bot 1 PM (`strategy_k`).
- **Core, Adapter & Isolation (`src/trading_bot/intraday_bot/`):**
  - `path_a_strategy.py`, `state_store.py` (`path_a_positions` /
    `path_a_daily_runs` in `F:\AI\intraday_bot_data\intraday_bot.sqlite3`),
    `path_a_runner.py` (`SharedOrderOwnershipRegistry`, fail-closed lot
    shortfall & unknown order halts, Bot-2-only emergency flatten), and
    `path_a_data.py` (Alpaca via Windows Credential Manager with automatic
    `sip` + real-time `iex` fallback on free-tier 403, `next_page_token`
    pagination, and ET `09:30` open).
  - `robinhood_path_a_adapter.py`: strictly requires active
    `agentic_allowed=True` Robinhood MCP account (verified read-only against
    `f377529245bd`, never binding to non-agentic brokerage accounts), strictly
    read-only `RobinhoodCurrentReadTransport` in `READ_ONLY_SHADOW` (unwrapping
    `{"data": ...}`, reading `data.total_value` equity + 20-symbol batched
    quotes), with regular-hours quote sanity guard and explicit fail-closed
    `--arm-live` + `--confirm-live-orders` interlock (disarmed by default).
  - `discord_alerts.py`: isolated `[BOT 2 INTRADAY]` webhook stored in Windows
    Credential Manager (`AI_TRADING_BOT_BOT2_DISCORD_WEBHOOK_V1`).
- **Polished Desktop App & Standalone Build:**
  - `desktop_app.py`, `path_a_controller.py`, `market_schedule.py`,
    `gui_preferences.py`: Dark/Light PySide6 UI with 4 tabs — `Dashboard`
    (KPI cards, two-layer US equity holiday / early-close / live Alpaca
    `/v2/calendar` & `/v2/clock` schedule guard handling all 10 annual US
    holidays, all 3 annual `13:00 ET` half-days at `12:50 ET`, known &
    unscheduled special closures, and fail-closed live clock halts; Open Lots
    + 24-ETF IBS Watchlist), `Performance` (Bot 2 Path A vs. `SPY`
    Buy & Hold chart + Return/Alpha/Win-Rate KPIs backed by
    `path_a_equity_curve`), `History` (Closed Trades + Daily Cycle History),
    and `Settings` (Discord webhook, capital allocation/cap, whole-share
    opt-out, watchlist auto-refresh interval, theme, Robinhood probe + OAuth
    reconnect, Windows login disarmed startup toggle, hover-wheel guard), a
    dedicated `B2` Windows system tray & taskbar icon (`QSystemTrayIcon`, quick
    menu, minimize-to-tray when loop is active, and cycle toast notifications),
    in-app supervised **Arm Live Trading / Disarm to Shadow** Yes/No
    confirmation modal (always boots disarmed), composite live Robinhood MCP
    transport with fill polling, mode-isolated daily runs/equity curves,
    Bot 1-matched Windows resilience (`windows_resilience.py`: atomic
    `bot2-live-armed-marker.json` crash breadcrumb, startup
    `UNEXPECTED_SHUTDOWN_DISARMED` Discord `WARNING` alert, durable
    `path_a_lifecycle_events` SQLite audit log, and market-hours
    `Bot2WindowsSleepGuard`), and Bot 1 / Bot 2 shared
    `SHARED_ORDER_REGISTRY_ROOT` order-ownership reconciliation.
  - `launcher.py`, `build_standalone.py`: builds `F:\AI\IntradayBot\IntradayBot.exe`
    (rebuilt from `develop` after every Bot 2 update).

### Custody & worktree status

All **79 immutable protected custody files**, 4 account-scope transcripts,
17 canonical untracked artifacts, and **22 retained registered worktrees**
remain untouched.

### Next boundary

1. First `LIVE_ARMED` cycle on `2026-12-24` (`12:50 ET` Christmas Eve early
   close) succeeded cleanly (`GLD`, `SMH`, `TLT` filled & registered in
   `shared_order_ownership.sqlite3`).
2. Ship the rebuilt `F:\AI\IntradayBot\IntradayBot.exe` from `develop`
   (`eea9d74f`) for Monday `2026-12-28` (`15:50 ET`), verifying clean exit/entry
   management on the 3 open live lots.
3. Once no further Bot 2 source edits are pending on
   `feature/research-arch153-intraday-discovery-current`, retire the temporary
   feature worktree cleanly per `AGENTS.md` post-integration worktree
   retirement rules.

## Historical transition — BOT2-ISOLATION-CORE-Q1 Bot 1 unattended sync and Bot 1 / Bot 2 multi-bot isolation contract

Prior `develop` baseline `5659892bf855c943fc7f92dbe226919aa1cbd8d0` / tree
`151e75a8b6d06ee4744ba69938dae5d101bee9b3` completed Bot 1's unattended desktop
operational stack (`PM-UNATTENDED-1` through `PM-UNATTENDED-4`, plus
`PM-RESEARCH-DAEMON-Q1`, `PM-LIVE-GRADUATION-Q1`, `PM-DESKTOP-OPS-Q1`,
`PM-LIVE-LIFECYCLE-Q1`, `PM-AUTONOMOUS-LOOP-Q1`).

This source-only Phase 0 milestone (`BOT2-ISOLATION-CORE-Q1`) delivers:
- **`bot_isolation.py`:** `BotId`, `AccountMode` (`CASH` /
  `LIMITED_MARGIN_NO_PDT`), fail-closed `BotCapitalSleevePolicy` (unleveraged
  long-only `borrow_allowed=False`, `short_selling_allowed=False`, deterministic
  `Decimal` sleeve budget & peer-cash-reserve calculation),
  `INTRADAY_BOT2_DEFAULT_DATA_ROOT`, `SHARED_ORDER_REGISTRY_ROOT`, and
  account-fingerprint-bound SQLite `SharedOrderOwnershipRegistry`.
- **`supervised_execution.py`:** Opt-in `peer_bot_order_ids` support on
  `SupervisedExecutionCoordinator.reconcile_broker_state()` and
  `ReconciliationGateReport.peer_bot_order_ids` (default `None` / `()`,
  backward-compatible; manual `EXTERNAL`, uncertain, and unknown orders still
  fail closed).

### Custody & worktree status

All **79 immutable protected custody files**, 4 account-scope transcripts,
17 canonical untracked artifacts, and **22 retained registered worktrees**
remain untouched.

### Next boundary

After prepublication admission (`ops.ps1 admit`), hosted FULL certification,
and exact-SHA `develop` fast-forward, proceed to **Phase 1
(`ARCH153-DATA-ENGINE-Q1`)** to build the 28-symbol hybrid intraday sparse
custody and fast-screen / exact-`Decimal` parity discovery engine. Bot 2 live
trading remains NO-GO until holdout qualification, shadow burn-in, and separate
owner authorization are complete.

## Historical transition — PM-LIVE-SCHEMA-FIX-Q1 live Robinhood MCP schema verification and Portfolio Manager limit-order live transport

Prior milestone `PM-INCOME-RECONCILE-Q1`
(`d3c8e882aec44330e3ced5717a86379b1b8c325a` / tree
`07e4d3248f4470600155ee5f22f443cd018b62a2`) passed feature FULL `48049684285`
and develop `48050866197` (`DEVELOP_CERTIFICATION_REUSE=True`).

Owner-executed read-only live Robinhood MCP `tools/list` check
(`ac747fc32df481fd24684c7a600ed10c4746df44abd2223a22663452e857ba84`,
`orders_placed=0`, `validate_limit_order_schemas_pass=true`) confirmed
`supervised_robinhood_adapter.py` matches live schemas (`account_number` in
`properties`, `required=["side", "symbol", "type"]` / `["order_id"]`). Leaving
historical P6 `robinhood_mcp/current_live_transport.py` untouched, this
2-worker Gemini 4 Neon Low milestone (`30 passed`):
- Adds `RobinhoodLimitOrderLiveTransport` in `supervised_robinhood_adapter.py`
  wrapping `open_robinhood_client` + `validate_limit_order_schemas` with clean
  `__exit__` exception preservation and `for_test(session_factory)`.
- Wires `RobinhoodLimitOrderExecutionAdapter` to accept both transports.

### Custody & worktree status

All **79 immutable protected custody files**, 4 account-scope transcripts,
17 canonical untracked artifacts, and **22 retained registered worktrees**
remain untouched.

### Next boundary

After hosted FULL certification and exact-SHA `develop` fast-forward (no
recursive docs closeout), verify `RobinhoodLimitOrderLiveTransport` read-only
(`orders_placed=0`) before any small-money supervised pilot is authorized. Live
trading remains NO-GO until separately reviewed.

## Historical transition — PM-INCOME-RECONCILE-Q1 Bot 1 income strategies and pre-live reconciliation fixes

Prior milestone `PM-EXECUTION-HARDEN-Q1`
(`5a3a748c0663d877c238965041919f43ca9e5c78` / tree
`1df1e925d02e2537ef74525f2ed4fec3968703ed`) passed feature FULL `48027642342`
and develop `48028882019` (`DEVELOP_CERTIFICATION_REUSE=True`).

This source-only milestone (executed via a 4-worker Gemini 4 Neon Low swarm +
independent verifier + coordinator review; `962 passed` in
`tests/portfolio_manager`) delivers:
- **Reconciliation fixes (`risk.py`, `shadow_preview.py`):** Opt-in
  `RiskPolicy.max_price_source_divergence_bps` (default `None`) for cross-
  provider Robinhood vs Alpaca valuation reconciliation, and verified local
  `known_bot_broker_order_ids` -> `OrderOwnership.BOT` mapping (manual always
  `EXTERNAL`, unverified always `UNKNOWN`).
- **Bot 1 Income/Growth Strategies (`pm_shadow_strategy.py`, `application.py`):**
  `LOW_TURN_DUAL_TREND_INCOME_V1` (`--shadow-strategy low_turn_dual_trend`) and
  `DUAL_SLEEVE_TREND_SECTOR_MOMENTUM_V1` (`--shadow-strategy strategy_k`,
  default `rank_buffer=2` + bear guard), plus `--withdrawal-reserve-pct 0..50`
  (frozen A149 and `balanced_top3` unchanged).

### Custody & worktree status

All **79 immutable protected custody files**, 4 account-scope transcripts,
17 canonical untracked artifacts, and **22 retained registered worktrees**
remain untouched.

### Next boundary

After hosted FULL certification and exact-SHA `develop` fast-forward (no
recursive docs closeout; no duplicate local FULL), Bot 1 source preparation is
complete. Execute one separately reviewed **owner-executed read-only live
mutation-schema check** on Robinhood MCP (`tools/list`, zero orders) before any
small-money supervised live pilot is authorized. Live trading remains NO-GO.

## Historical transition — PM-EXECUTION-HARDEN-Q1 live-safety hardening, official Robinhood MCP schema alignment, and balanced strategy upgrade

Prior milestone `PM-AUTONOMOUS-DESKTOP-Q1`
(`0237d29363de2c7556a686bd8b3f142508619e00` / tree
`2d2d0594ceae60cecad5a18dc94c0ea1ab5c4991`) passed feature FULL `48020607839`
and develop `48021831818` (`DEVELOP_CERTIFICATION_REUSE=True`).

This source-only hardening sprint (executed via a 5-worker Gemini 4 Neon Low
swarm + verifier + coordinator review) delivers:
- **Official Robinhood MCP schema alignment (`supervised_robinhood_adapter.py`):**
  Verified against public official `tools/list` dumps (`limit_price` input
  instead of `price`, `data.order.id`/`data.order.state` extraction, single
  MCP session per call, unsupported `required`-field rejection).
- **Execution safety hardening (`supervised_execution.py`):** `RESERVED`
  crash-window hold, `BaseException`/`mark_submitted()` latching,
  `response["status"]` rejection handling, freshness/snapshot/coverage/open-
  commitment guards, pre-trade `review_equity_order` + `order_checks`,
  emergency `cancel_open_bot_orders()`, and read-only SQLite reads.
- **Balanced strategy upgrade (`pm_shadow_strategy.py`):** `RiskPolicy`-driven
  exposure caps (enabling `90%`/`10%` when configured), `inverse_volatility`
  weighting, `rank_buffer` hysteresis, and `limit_price_collar_bps` collars
  (frozen A149 untouched).
- **Runtime/UI hardening (`autonomous_runtime.py`, `application_service.py`):**
  Persisted restart session deduplication, `run_cycle` lock, read-only SQLite
  reads, in-memory cached `kill_switch_state` (zero UI-thread write locks), and
  `start()` blocking on engaged kill switch or expired OAuth token.

### Custody & worktree status

All **79 immutable protected custody files**, 4 account-scope transcripts,
17 canonical untracked artifacts, and **22 retained registered worktrees**
remain untouched.

### Next boundary

After hosted FULL certification and exact-SHA `develop` fast-forward (no
recursive docs closeout; no duplicate local FULL), execute one separately
reviewed read-only live mutation-schema check on Robinhood MCP (zero orders)
before any small-money supervised live order is ever authorized. Live trading
remains NO-GO until separately reviewed and accepted.

## Historical transition — PM-AUTONOMOUS-DESKTOP-Q1 Architecture 147 desktop scheduler, OAuth expiry diagnostics, equity curve store, and backup verification

Prior milestone `PM-SUPERVISED-PILOT-Q1`
(`ec3b40eae1f947220c71b77581e8c22ea9086427` / tree
`18a3a3e6572341f0c85695596d51e015134e897f`) passed feature FULL `48011192532`
and develop `48012297693` (`DEVELOP_CERTIFICATION_REUSE=True`).

This source-only milestone (implemented via two parallel `flash` workers with
disjoint file ownership and coordinator review) completes Milestone 5:
- **Worker 1 (`autonomous_runtime.py`, `test_autonomous_runtime.py`):**
  `evaluate_oauth_token_expiry`, account-namespaced SQLite `EquityCurveStore`
  (monotonic snapshots + context-independent cumulative returns),
  `AutonomousDesktopScheduler` (NYSE session/month-end resolution, session
  deduplication, kill-switch/OAuth/reconciliation halts, unconditional
  `dispatch_authorized=False`), and `verify_state_backup_integrity` (read-only
  SQLite online backup + `PRAGMA integrity_check` + SHA-256 manifest).
- **Worker 2 (`application_service.py`, `operational_window.py`,
  `test_operational_campaign.py`):** Optional `oauth_expires_at_utc` tracking
  and `equity_curve_points` on `PortfolioManagerSnapshot` plus
  `pmOAuthExpiryStatus` on `pmPageDiagnostics`.

### Custody & worktree status

All **79 immutable protected custody files**, 4 account-scope transcripts,
17 canonical untracked artifacts, and **22 retained registered worktrees**
remain untouched.

### Next boundary

After hosted FULL certification and exact-SHA `develop` fast-forward (no
recursive docs closeout; no duplicate local FULL), all five source milestones
on the roadmap to the Architecture 147 desktop Portfolio Manager are complete.
The only remaining gate before a real small-money supervised pilot is a
separately reviewed read-only live check of Robinhood MCP's `review_equity_order`
/ `place_equity_order` limit-order schema (`quantity`, `price`, `ref_id`) and
explicit owner authorization. Live trading remains NO-GO until separately
reviewed and accepted.

## Historical transition — PM-SUPERVISED-PILOT-Q1 Robinhood limit-order adapter, desktop kill switch, and 8-major-ETF supervised rehearsal

Prior milestone `PM-EXECUTION-QUAL-Q1`
(`da7955110cc89bbfe3278b260da48e9c7f115368` / tree
`dda118ac779e46dcdab719d4cb1182cab13014ba`) passed feature FULL `48004580999`
and develop `48005712388` (`DEVELOP_CERTIFICATION_REUSE=True`).

This source-only milestone (implemented via two parallel `flash` workers with
disjoint file ownership and coordinator review) delivers:
- **Worker 1 (`supervised_robinhood_adapter.py`,
  `test_supervised_robinhood_adapter.py`):** `validate_limit_order_schemas()`
  and `RobinhoodLimitOrderExecutionAdapter` over `RobinhoodCurrentLiveTransport`
  (whole-share GFD regular-hours limit orders, SHA-256 account-fingerprint
  verification, raw-account redaction, offline tests across all 8 major ETFs).
- **Worker 2 (`application.py`, `application_service.py`,
  `operational_window.py`, `test_operational_campaign.py`):** `--universe` CLI
  support for `--mode shadow`, durable `SupervisedExecutionCoordinator` kill
  switch integration in `PortfolioManagerApplicationService`, and Risk & Safety
  `pmKillSwitchStatus` / `pmKillSwitchButton` controls.
- **Offline `2026-12-07` 8-Major-ETF Rehearsal:** Verified full chain from
  admitted `2026-12-07` packet `4af21475-9386-5fca-a866-deee12a57323` ->
  `BalancedTop3ShadowStrategyPipeline` (`PDBC / EEM / QQQ`, `+15.11%` vs `SPY`)
  -> `SupervisedExecutionCoordinator` + `RobinhoodLimitOrderExecutionAdapter`
  (fake transport, zero live orders) -> durable Kill Switch halt.

### Custody & worktree status

All **79 immutable protected custody files**, 4 account-scope transcripts,
17 canonical untracked artifacts, and **22 retained registered worktrees**
remain untouched.

### Next boundary

After hosted FULL certification and exact-SHA `develop` fast-forward (no
recursive docs closeout; no duplicate local FULL), proceed to either:
1. **Milestone 5 (`PM-AUTONOMOUS-DESKTOP-Q1`)**: bounded Start -> unattended
   daily/month-end shadow/reconciliation scheduler loop + OAuth expiry alerts
   -> manual Stop (Architecture 147), or
2. A separately reviewed **live read-only mutation-schema qualification**
   verifying Robinhood MCP's actual `review_equity_order` / `place_equity_order`
   limit-order properties before any supervised small-money live order. Live
   trading remains NO-GO until separately reviewed and accepted.

## Historical transition — PM-EXECUTION-QUAL-Q1 supervised execution safety layer and configurable balanced equity/ETF universe

Prior milestone `PM-SHADOW-DESKTOP-Q1`
(`b9b86af149bfccfcef09bc9767b1af56a2884af2` / tree
`a6b7243475c18a371a3f1b586c2fb6103509ba34`) passed feature FULL `47999162523`
and develop `48000172967` (`DEVELOP_CERTIFICATION_REUSE=True`).

This source-only milestone (implemented via three parallel `flash` workers with
disjoint file ownership and coordinator review) delivers:
- **Worker 1 (`supervised_execution.py`, `state_maintenance.py`):**
  `SUPERVISED_EXECUTION_STATE_ROOT`, `SupervisedExecutionPolicy`
  (`live_order_dispatch_enabled=False` default, whole-share limit orders only,
  small-money notional cap, 30 s monotonic-ns TTL), `SupervisedExecutionStore`
  (account-namespaced SQLite, `BEGIN IMMEDIATE`, `PRAGMA synchronous=FULL`,
  pre-dispatch reservation, no-resend, durable kill switch, durable
  `AMBIGUOUS_HOLD`, monotonic partial-fill tracking), and
  `SupervisedExecutionCoordinator` with `reconcile_broker_state` (out-of-band /
  manual / unknown orders, partial fills, unsettled sell proceeds, equity
  drift).
- **Worker 2 (`operational_market_inputs.py`):** `validate_operational_universe`
  (up to 20 ordinary equities/ETFs), custom-universe acquisition & admission
  (`--universe`, `--allow-custom-universe`), while keeping `OPERATIONAL_UNIVERSE`
  default and preserving exact `2026-12-07` packet UUID
  `4af21475-9386-5fca-a866-deee12a57323`.
- **Worker 3 (`pm_shadow_strategy.py`):** Generalized balanced shadow allocator
  and pipelines across any owner-configured equity/ETF universe with
  descriptive relative-momentum diagnostics vs `SPY` (S&P 500 benchmark),
  while keeping frozen `A149` strictly pinned to `OPERATIONAL_UNIVERSE`.

### Custody & worktree status

All **79 immutable protected custody files**, 4 account-scope transcripts,
17 canonical untracked artifacts, and **22 retained registered worktrees**
remain untouched.

### Next boundary

After hosted FULL certification and exact-SHA `develop` fast-forward (no
recursive closeout; no duplicate local FULL), proceed to
**`PM-SUPERVISED-PILOT-Q1`**: qualify the Robinhood MCP limit-order
review/place/cancel schema boundary and connect `SupervisedExecutionCoordinator`
to desktop interactive per-order approval under a small-money cap. Live trading
remains NO-GO until separately reviewed and accepted.

## Historical transition — PM-SHADOW-DESKTOP-Q1 end-to-end disarmed shadow desktop and exploratory balanced top-3 sleeve

Prior docs closeout `49292d3c975f13d74a3d96f6fef9bd35a987d739` / tree
`937cbbfaedd285a44300a4d09c749ba7789ac7a4` passed feature docs `47993798811`
and develop docs `47993920648` (`WORKTREES=22`, 79 immutable custody files).

This milestone wires end-to-end `--mode shadow` desktop execution across
`state_maintenance.py`, `shadow_preview.py`, `pm_shadow_strategy.py`,
`application.py`, and `operational_window.py` (implemented via three parallel
`flash` workers with disjoint file ownership and full coordinator review):
- `ShadowObservationSource` & `load_shadow_observation_from_json` (strict JSON,
  Q6-attested, zero credentials/network at construction) +
  `OPERATIONAL_SHADOW_STATE_ROOT`.
- `A149ShadowEvaluationPipeline` (frozen A149 top-1) and exploratory
  `BalancedTop3ShadowStrategyPipeline` / `BalancedTop3ShadowEvaluationPipeline`
  (`BALANCED_TOP3_CROSS_ASSET_ROTATION_V1`, `EXPLORATORY_UNCONFIRMED_SHADOW_ONLY`,
  up to 3 positive-momentum ETFs at `25%` each, `<= 75%` exposure, `>= 25%`
  cash reserve, never claiming Q2 A149 confirmation or live authority).
- CLI `--mode shadow --market-inputs-dir <dir> --shadow-observation-json <path>
  --shadow-strategy a149|balanced_top3 --theme light|dark`, preserving bare
  `--mode shadow` and partial-flag invocations as `GATED` and keeping
  `QUALIFIED_SUPERVISED_EXECUTION` permanently `GATED`.

### Custody & worktree status

All **79 immutable protected custody files**, 4 account-scope transcripts,
17 canonical untracked artifacts in `F:\AI\ai-trading-bot`, and **22 retained
registered worktrees** remain untouched.

### Next boundary

After hosted FULL certification and exact-SHA `develop` fast-forward (no
recursive docs closeout; no duplicate local FULL), the owner can launch the
PySide6 desktop in disarmed `--mode shadow` against the admitted `2026-12-07`
packet (`PDBC` for `a149`; `PDBC 25% / EEM 25% / QQQ 25% / Cash 25%` for
`balanced_top3`) and proceed to `PM-EXECUTION-QUAL-Q1` (broker execution &
order-reconciliation qualification review). Live trading remains NO-GO.

## Historical transition — PM-SHADOW-PREVIEW-Q1 operational market inputs admitted, offline A149 shadow signal computed, and worktrees retired (31 -> 22)

`PM-SHADOW-PREVIEW-Q1` executable `ad29140f2589687bab497fb405a9b0187177d1ef` /
tree `133ffe9cf8311ac5165bab89eacb3513c8495828` passed feature FULL
`47963414084` (attempt 1, 9/9 lanes + `active-coverage-from-full` + 11
unexpired artifacts) and develop `47964507223` (`DEVELOP_CERTIFICATION_REUSE=True`,
`REASON=exact_feature_certification`, `IDENTITY_STABLE=True`, `OVERALL=PASS`,
develop static artifact `16124722241`).

### Accepted 2026-12-07 dual-basis operational market-input packet & offline A149 shadow signal

Owner-executed operational Alpaca acquisition and offline admission succeeded
for `valuation_session=2026-12-07`, `signal_date=2026-11-30`,
`signal_start_session=2025-11-26`, `as_of_utc=2026-12-08T05:19:00+00:00`:
16/16 single-page SIP requests (258 `adjustment=all` sessions/ETF + 1
`adjustment=raw` session/ETF), `shadow_market_inputs_admitted=true`,
`live_trading_approved=false`, `provider_signature_claimed=false`,
`raw_responses_retained=false`.

Packet UUID `4af21475-9386-5fca-a866-deee12a57323`, manifest UUID
`cd385eed-cf1d-54f7-824f-78946fd96134`, signal dataset UUID
`a47db7eb-4154-582c-9d4f-9df3c01b7000`, execution dataset UUID
`e622545d-4a6e-5e9e-a696-07d84a435f87`. Custody extends from 74 to **79
immutable protected files** plus 4 account-scope transcripts, preserving
`F:\AI\temp\alpaca-operational-shadow-2026-12-07-ada7e232c6a2459b8570f0867a98f97b`
(all 5 byte sizes and SHA-256 digests independently verified on disk):
- `acquisition-request.json`: 971 bytes, SHA-256 `16890af3ccbf446217a67a2f11f2be0be77a6e1ac52f8314481816bebf4291d5`
- `acquisition-outcome.json`: 8,734 bytes, SHA-256 `e7f922a23718a300c2d8348710ada065d2bb785a72658fcc8facaeba08546d51`
- `signal-dataset.json`: 239,727 bytes, SHA-256 `58dd9aae69a1d7f1df951400508f2c158b780dc58ea976492c25c6990a766741`
- `execution-dataset.json`: 1,451 bytes, SHA-256 `484a13713d4d33e8a9fa21db0cd3eac86468e50efa8192d4131dd262eec307bf`
- `operational-market-inputs-manifest.json`: 10,134 bytes, SHA-256 `24bc26ade063e9baf9e7a2ab751cc5b4898d3c167c9d091fb2d97d884a24ec22`

Offline A149 shadow signal (`compute_a149_shadow_signal`,
`signal_identity=9d5a73e3-3707-5014-8dbf-e162105bdcac`,
`strategy_id=MONTHLY_CROSS_ASSET_DEFENSIVE_ROTATION_V1`, bound to Q2
confirmation pair `e415b7ad-16e1-5e13-a58c-3cef6ee0ca80`):
- Target: **`PDBC`** (12-1m score `+0.5368936`, `2026-12-07` raw close `13.16`)
- Remaining ranked scores: `EEM +0.1789474` (`58.03`), `QQQ +0.1700033`
  (`644.16`), `IWM +0.1601242` (`271.44`), `SPY +0.1442169` (`721.14`),
  `EFA +0.1375777` (`101.52`), `GLD -0.0379777` (`346.38`), `TLT -0.0627392`
  (`80.63`). Disarmed shadow signal only; no dispatch or trading authority.

### Reviewed temporary-worktree retirement (`31 -> 22`, `PASS_WITH_EXCEPTIONS`)

With explicit owner authorization, ordinary non-force retirement reduced
registered worktrees `31 -> 29 -> 22` (`pm-sync-c1-prep` and `pm-ai-strategy`
were already unregistered prior to execution; 7 remaining reviewed clean/merged
temporary worktrees were unregistered via ordinary `git worktree remove`, 7
durable retained refs created under `refs/retired/pm-shadow-20261207/*`, and 7
merged local branches deleted via `git branch -d`:
`feature/robinhood-pm-brokerage`, `feature/research-pm-desktop`,
`feature/research-pm-market-data`, `feature/research-pm-par2-c1-brokerage`,
`feature/research-pm-par2-c1-certification`,
`feature/research-pm-par2-certification`, `feature/research-pm-par3-strategy`).
Six of the seven retired paths left ignored cache subdirectories on disk
(`Directory not empty` on final directory unlink); per `AGENTS.md`, no force,
prune, clean, recursive deletion, or remote branch deletion was used. All 22
active, dirty, historical custody (`pm-windows-backend-prep`, C3-E37), and
unmerged/reflog-unique worktrees plus 17/17 canonical untracked artifacts and
79/79 protected custody files remain intact.

### Next boundary

Finish terminal docs-only feature CI and exact-SHA `develop` fast-forward for
this closeout (no recursive closeout; no duplicate local FULL). Next bounded
options: (1) wire end-to-end disarmed `READ_ONLY_SHADOW` desktop preview using
the admitted `2026-12-07` market-input packet + a live read-only Q6-class
account observation, or (2) begin supervised small-money execution readiness
design review (live trading remains NO-GO until separately reviewed/accepted).

## Historical transition — PM-SHADOW-PREVIEW-Q1 source accepted and integrated

Accepted live Q6 account-scope observation (`14caf747bc4c4c94a6c6122b3bf19fc6`)
was closed out and synchronized at `e992394357d739e60e4c18e526306acdfea0636d` /
tree `f6a40156feabcf839637c4dcb3cd3aea77b19e54` (feature docs `47956413217`,
develop docs `47956587877`, retained executable Q5-C1 FULL `47938387636`).

This combined source milestone delivers three coordinated tracks plus the
active orchestrator/subagent workflow policy in one atomic FULL-certified
publication (no recursive docs closeout needed):
- **Workflow (`AGENTS.md`, `docs/AI_DEVELOPMENT_WORKFLOW.md`):** Antigravity
  (Neon High) Lead Orchestrator & Reviewer delegates disjoint implementation
  slices to Neon Medium subagents and independently reviews every exact diff
  before admission, hosted CI, and exact-SHA `develop` fast-forward.
- **Track A (`models.py`, `shadow_preview.py`):** Explicit
  `OrderCoverage.ROBINHOOD_ACCOUNT_SCOPE_UNQUALIFIED`, Q6-bound
  `ShadowObservationAttestation`, pure in-memory
  `build_shadow_observation_from_account_scope_payloads`, fail-closed
  `adopt_shadow_observation`, and disarmed `evaluate_shadow_recommendations`
  (`shadow_only=True`, `preview_only=True`, `dispatch_authorized=False`). All
  unmodified PM1/PM2A/simulation gates continue rejecting unqualified observations.
- **Track B (`operational_market_inputs.py`, `pm_shadow_strategy.py`):**
  `NYSEMarketCalendar`-backed dual-basis Alpaca daily market-input acquisition
  (`adjustment=all` >= 253-session lookback + `adjustment=raw` valuation
  session) with create-once custody, strict `as_of_utc >= 16:00 ET` close
  cutoff, offline tamper-checked admission, and `A149ShadowStrategyPipeline`
  (exact 12-1 month momentum parity with `arch149_monthly_defensive_rotation.py`,
  pinned Q2 confirmation evidence `e415b7ad-16e1-5e13-a58c-3cef6ee0ca80`,
  `ShadowStrategyLineage`, and disarmed `ShadowRiskPreview`).
- **Track C (`operational_composition.py`, `application_service.py`,
  `application.py`, `operational_window.py`):** Dual-gate `READ_ONLY_SHADOW`
  readiness (`shadow_observation_attested` + `shadow_market_inputs_admitted`),
  `READ-ONLY SHADOW — DISARMED` (`authorized=False`), permanently `GATED`
  `QUALIFIED_SUPERVISED_EXECUTION`, and `--theme light|dark` CLI flag.

### Custody & worktree status

All **74 immutable protected custody files**, 4 account-scope owner transcripts
(Q3, Q4, Q5, Q6), 17 canonical untracked files in `F:\AI\ai-trading-bot`, and
all **31 registered worktrees** remain untouched with zero removals. A read-only
audit of all 31 worktrees (including raw reflogs) identified 9 exact clean,
merged (`+0`), zero-unmerged-reflog temporary PM/prep worktrees eligible for
ordinary non-force retirement only upon separate explicit owner authorization;
all dirty, active, historical custody (`pm-windows-backend-prep`, C3-E37), and
unmerged/reflog-unique worktrees remain retained.

### Next boundary

Source acceptance and hosted FULL certification only; zero live provider calls
performed during this milestone. After hosted FULL CI and exact-SHA `develop`
fast-forward integration, the next reviewed owner options are:
1. Execute one guarded current dual-basis Alpaca operational market-input fetch
   (`python -B -m trading_bot.portfolio_manager.operational_market_inputs
   --execute-alpaca-acquisition ...`) for the latest completed NYSE session to
   run an offline end-to-end disarmed A149 shadow preview.
2. Execute the reviewed ordinary non-force retirement of the 9 clean/merged
   temporary worktrees (preserving all 74 custody files and 22 retained
   worktrees).

No live brokerage execution, paper/live order dispatch, scheduler activation,
or `FINAL_HOLDOUT` is authorized.

## Historical transition — PM-BROKERAGE-ACCOUNT-SCOPE-Q6 actual account-scope observation accepted

Q5-C1 executable `b749743262a9b90c219bbd86c3acbd14c61eca20` / tree
`76b8453b0b29eaeaceb94792c62b0864a0d64221` passed feature FULL `47938387636`
(attempt 1, 9/9 lanes max 264 s < 300 s + `active-coverage-from-full` + 11
unexpired artifacts) and develop `47939569669` (`DEVELOP_CERTIFICATION_REUSE=True`,
`REASON=exact_feature_certification`, `IDENTITY_STABLE=True`, `OVERALL=PASS`,
develop static artifact `16114395306`). Local/remote `develop` and
`feature/robinhood-portfolio-manager-current` synchronized at `b7497432`.

Actual Q6 owner attempt `14caf747bc4c4c94a6c6122b3bf19fc6` on `b7497432` /
`76b8453b` (FULL `47938387636`, reserved `2026-12-08T00:36:35.737679+00:00`) is
permanently consumed and **ACCEPTED** for request-bound read-only account-scope
observation: `CAPTURED_FOR_REVIEW / ACCOUNT_SCOPE_OBSERVATION_COMPLETE`,
`accepted=true`, operator exit 0, 114.8568922 s total wall time,
`source_stable_after_attempt=true`, `source_verified_after_worker=true`,
`unresolved_native_resources=0`. Live `completion-receipt.json` accepted at
`accepted_monotonic_ns=228884052789000` < `deadline_monotonic_ns=228911639349000`
(27.59 s headroom before the 60 s worker deadline). Native containment clean:
`SUSPENDED`, `ASSIGNED`, `DELIVERED`, 1 resume, `EXITED_ZERO` before deadline,
`loopback_cleanup=NOT_REQUIRED`, `parent_cleanup=COMPLETE`,
`browser_termination=NOT_CLAIMED`.

Q6 live observation summary (sanitized; zero secrets, symbols, or values):
- Authority & wire: `arch152-pm-account-scope-authority/v2`,
  `account-scope-streamable-http/v2`, `JSON_AND_BOUNDED_POST_SSE_NO_GET`,
  `sse_responses_validated=6` (`initialize`, `tools/list`, `get_accounts`,
  `get_portfolio`, `get_equity_positions`, `get_equity_orders`),
  `json_responses_validated=0`, `session_response_validated=true`,
  `validation_stage=COMPLETE`, `rejection_detail=NONE`,
  `request_binding=SELECTED_FROM_EXACT_DISCOVERY_RESPONSE`,
  `response_correlation=VERIFIED_FOR_RECEIVED_RESPONSES`,
  `read_tool_calls=4`, `read_tool_responses=4`, `account_bound_calls=3`, all
  prohibited counters (`placement`, `review`, `cancellation`, `other_tool`) zero.
- Schema qualification: `MATCHED`, 1 `tools/list` page, 5 recognized read tools,
  10/10 pinned Stage 2 schema SHA-256 digests matched live.
- Selected account (`f377529245bd1682f382d17b22ac8d55362f7138a4f7fc307593c16847e551cf`):
  `account_count=2`, `eligible_account_count=1`,
  `portfolio_values_available=true`, `portfolio_echo_observed=false`,
  `positions={pages: 1, rows: 0, terminal_page_observed: true, account_echo_observed: false}`,
  `orders={pages: 1, rows: 0, terminal_page_observed: true, account_echo_observed: false}`,
  `quotes={calls: 0, fresh: true, scope: VALIDATED_SELECTED_ACCOUNT_POSITIONS_ONLY}`.
- Unqualified boundaries preserved fail-closed: `adoptable=false`,
  `account_exposure=UNQUALIFIED`, `independent_account_corroboration=NOT_PERFORMED`,
  `orders.provider_scope=ALL_SOURCE_AND_AGE_COMPLETENESS_UNQUALIFIED`,
  `orders.retention_window=UNKNOWN`, `orders.advanced_orders=OUT_OF_SCOPE`,
  `qualification=REQUIRES_INDEPENDENT_REVIEW`.

### Custody extension — 74 files plus separately pinned Q3, Q4, Q5, and Q6 transcripts

Preserve prior 70-file manifest baseline plus Q3, Q4, and Q5 transcripts. Add 4
immutable Q6 packet files under
`F:\AI\temp\arch152-pm-account-scope-attempt-14caf747bc4c4c94a6c6122b3bf19fc6`
(all 4 byte lengths, SHA-256 digests, and internal cross-links independently
verified on disk):
- `attempt.json`: 10,305 bytes, SHA-256 `736a0a6da06a6c7006640ea9a13e0a4d74a14d9a8a533ac2d56860dde20d35fd`
- `worker-claim.json`: 505 bytes, SHA-256 `bb008f7c225fdbfe63dffbc187631fd0d1a0470bb18d8e9374e4151931ffd7a4`
- `evidence.json`: 11,955 bytes, SHA-256 `ffc42e6cebf9b6063e59f4d2bc805f90b2fc6e7e6be829de2e9dfbf98971bb1d`
- `completion-receipt.json`: 900 bytes, SHA-256 `57900e82953253e9f871aa4d76f437892947a1dbc0e5e20a0ba40aa595f5aaa5`

Separately preserve Q6 owner transcript
`F:\AI\temp\pm-account-scope-q6-owner-output-14caf747bc4c4c94a6c6122b3bf19fc6.txt`
(730 bytes, SHA-256
`260b73a0664a980aa3ee7ee793f8b3d3a9a1a42fca8eb7b03bd3083c03931f78`, verified
free of raw account numbers or secrets). All 74 protected files, all 4
account-scope transcripts, and all 31 registered worktrees remain preserved
with zero removals. Do not replay Q6 or any prior consumed attempt.

### Next boundary — Docs-only closeout, then next-gate read-only design review

Finish terminal docs-only feature CI and exact-SHA `develop` fast-forward for
this closeout (no recursive docs closeout; no duplicate local FULL). Next
bounded workstream is read-only design review before any new source edits or
provider calls:
1. **Adoption & read-only shadow reconciliation boundary (`PM-BROKERAGE-ADOPTION-Q1`):**
   Define the exact fail-closed contract for bringing a request-bound,
   owner-selected Robinhood account observation (lacking provider account
   echoes and all-source/all-age order proof) into a **disarmed read-only
   shadow / risk-preview** posture without weakening live-execution
   reconciliation gates.
2. **Operational current market inputs & A149 strategy admission (`PM-OPERATIONAL-MARKET-INPUTS-Q1`):**
   Define the bounded dual-basis Alpaca daily acquisition (`adjustment=all`
   signal + `adjustment=raw` execution valuation) and operational strategy
   eligibility contract to feed frozen A149 (`CONFIRMATION_CANDIDATE_ONLY`)
   into real-input disarmed risk preview.

No account adoption, durable reconciliation, real-input risk preview, shadow
execution, supervised pilot, live order placement, scheduler, or
`FINAL_HOLDOUT` is authorized by Q6 acceptance.

## Historical transition — PM-BROKERAGE-ACCOUNT-SCOPE-Q5-C1 accepted and integrated

Q5-C1 executable `b749743262a9b90c219bbd86c3acbd14c61eca20` / tree
`76b8453b0b29eaeaceb94792c62b0864a0d64221` (feature FULL `47938387636`, develop
`47939569669` SUCCESS with exact reuse) fixed schema-authorized omitted
terminal `data.next` handling after consumed Q5 attempt
`eeb337bdaff743bb83096261693c9c48` (`AMBIGUOUS / CURSOR_INVALID`, exit 2,
77.9252389 s wall time, `unresolved_native_resources=0`). Preserve
`F:\AI\temp\arch152-pm-account-scope-attempt-eeb337bdaff743bb83096261693c9c48`:
- `attempt.json`: 9,923 bytes, SHA-256 `a7c19013533825b54163ecdffbf725f2cee944bb3b451c3e91f3ebdf6afdcad6`
- `worker-claim.json`: 505 bytes, SHA-256 `72bc23e488bf4ed8200683888f5db3ed34052a757e5aceacf7b62c43d0e8b817`
- `evidence.json`: 11,545 bytes, SHA-256 `3da81a8aa40bb87dfb9d92ba3d8cac5a79cec0c1bfa3481f49e2d9f143943c7a`
And Q5 transcript
`F:\AI\temp\pm-account-scope-q5-owner-output-eeb337bdaff743bb83096261693c9c48.txt`
(730 bytes, SHA-256
`688fbfe8d344f13baa93d6f9b95b4edf315262bf511bf90bbda0b6377c394c97`).

## Historical transition — PM-BROKERAGE-ACCOUNT-SCOPE-Q4-C1 accepted and integrated

Q4 owner attempt `ca8e95b84e11427e9e96187988413b3c` on `c16244bebfd76a0c650987152dbdac88942e13f1` /
`1cf00c8ad8e8e6c993a8dc0ea0e899975a3e25db` (FULL `47807606465`) remains
permanently consumed (`AMBIGUOUS / TOOL_READ_FAILED`, exit 2,
`unresolved_native_resources=0`). Preserve
`F:\AI\temp\arch152-pm-account-scope-attempt-ca8e95b84e11427e9e96187988413b3c`:
- `attempt.json`: 9,897 bytes, SHA-256 `95d18f331f960417332464452cafdf88be79ad013fedf6ee1a80d4130510687a`
- `worker-claim.json`: 505 bytes, SHA-256 `e8a9de97fd85d9e65397eaa7547b71bc2039dbba9485d517592d3dac9904895a`
- `evidence.json`: 11,491 bytes, SHA-256 `3b56f11a457070c67e5b8ad63b8ee8315dca81077f312fcfc2f4f2ed32c2a71d`
And Q4 transcript `F:\AI\temp\pm-account-scope-q4-owner-output-ca8e95b84e11427e9e96187988413b3c.txt`
(1,984 bytes, SHA-256 `5a681cc81f0b7287d6742db114368bd44e9dbbc0e5e11d67c89ee20068f73370`).
Q4-C1 (`dd24aab77b9518de3d3cb78ffb75b8856cd60ab5` / `04c8c0466964b0f43d1f064f4e9d8349142d210c`,
FULL `47926039760` / develop `47927438100`) admitted `"attr"` and `"attrs"` in
`_STAGE2_ALLOWED_THIRD_PARTY` and was fast-forward integrated.

## Historical transition — PM-BROKERAGE-ACCOUNT-SCOPE-Q3-C3 accepted and integrated

Q3 owner attempt 8883deb0da1f4b7d8c01a1611fdc5a50 on d16dde7301ba0d68a26084e1220e2260db16b1ab /
a40bb8536020533dc2b0ff7a2d756f207dec6d6d remains permanently consumed and
unchanged: AMBIGUOUS / ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED, exit 2,
86.8523292 s total wall.
F:\AI\temp\arch152-pm-account-scope-attempt-8883deb0da1f4b7d8c01a1611fdc5a50
- attempt.json: 9542 bytes, SHA-256 e73106ae4c2a16d8c327e52dca44705aaa9dbf2e6596649f5f2f12cdd662bf80
- worker-claim.json: 505 bytes, SHA-256 c9c8df2bdfbc4e40da7abdaf64ba42d050f9022fee15e3f6249bf6e88a8fb2f9
- evidence.json: 10823 bytes, SHA-256 cf2ae2ccf41267685e9aeeb4affc509f408a615b8075575c0f345b7455a81fa8
Q3-C1 (`499ef0ff0645106ab19050d71bf2a22beb382da9`, FULL 47779604952), Q3-C2
(`ac6d32d85a56b1e22a1f786d1d21b2ec3505c9b4`, FULL 47790160261 / develop
47792446249, docs `c8ae6002e93f0e14ada35438d8ccf79e255c829f`, feature
47792987881 / develop 47793452200), and Q3-C3
(`c16244bebfd76a0c650987152dbdac88942e13f1` /
`1cf00c8ad8e8e6c993a8dc0ea0e899975a3e25db`, FULL 47807606465 / develop
47809107689) all completed terminal SUCCESS and were fast-forward integrated.

## Historical transition — PM-BROKERAGE-ACCOUNT-SCOPE-Q2-C1 integrated

Q1 design accepted with amendments: request-bound observation only,
exact schema compatibility, bounded quote batching, no relaxation of
old PM2A gate. Sol High coordinated two Luna Extra High implementation
owners. Base 8f0a201409687970e0d04d8ab6829d0a413f1371;
Q2 d6d705e3fb851dee14b1e005277d7ac431f080fb; accepted executable C1
22ae435cdb20237401aca38f300fe37512eab39c /
fba93421141b5d63950f8850431dcee7bf7c107b. Exact two-commit 16-path range;
C1 changes only tests/portfolio_manager/test_windows_metadata_operator.py.
Feature FULL 47762051154 and develop 47769809562 terminal SUCCESS;
nine FULL lanes, source-static, active coverage and source-gates passed,
all eleven artifacts available. Develop source-static job 146463315207
confirms exact identity, DEVELOP_CERTIFICATION_REUSE=True,
REASON=exact_feature_certification, IDENTITY_STABLE=True, OVERALL=PASS.
Redundant functional routes skipped; no duplicate local FULL.

Original red 47757237227 broad-3 optional-SDK absence failure retained.
C1 conditional collection and two always-run dependency absence
regressions accepted. Implementer reports original failing node ran
successfully in admission and absent-SDK failure reproduced; final
273 focused, nine absent-SDK and 2061 admission passes, zero skips.
Initial temp-path/setup failures preserved, final compliant runs supersede.
Local evidence not independently accessed. Owner ordinary develop FF/push
PASS, 61/61 protected files, 31 worktrees, no removals. Preserve all prior
manifests, packets, local logs and exceptions; no cleanup or rebaseline.

### Historical owner boundary — first actual account-scope qualification (consumed)

Terminal docs-only feature gate, guarded local feature catch-up/develop
FF with 61-file custody, terminal develop docs gate; no recursive closeout.
After independent exact command review, one fresh owner operation on
synchronized docs descendant: canonical interpreter and scoped src,
trading_bot.portfolio_manager.windows_metadata_operator
--execute-pm-account-scope --selected-account-fingerprint --attempt-id
--expected-source-head --expected-source-tree --source-certification-run-id
47762051154. Locally derive SHA-256 of intended exact account number;
never share raw account numbers. Interactive terminal consent phrase
AUTHORIZE ONE READ-ONLY PM ACCOUNT-SCOPE QUALIFICATION. Revalidate stored
token freshness; no refresh, OAuth, browser, reconnect, retry or additional
metadata-only operation. Fresh 32-hex attempt ID consumed on reservation.
Preserve foreground native ownership hold until resolved.

120 s cold preparation, 60 s acceptance including final source and cleanup,
10 s per request, one session, max 20 metadata pages, 100 account rows,
3 position pages/1000 rows, 3 order pages/300 rows, at most 20 symbols/batch,
50 quote calls, 58 total reads. Pinned ten Stage 2 fingerprints and runtime
compatibility before dispatch. Five exact read shapes; explicit empty
arguments for get_accounts (omission fails closed despite report);
same-account one-use cursors, unfiltered ordinary orders, quotes only for
validated position symbols. JSON-only correlated HTTP responses, no SSE
or compressed response; actual provider compatibility unknown. No
speculative correction or retry. CAPTURED_FOR_REVIEW, live verified parent
acceptance, exit zero and zero unresolved native resources eligible for
independent review. Return sanitized packet JSON, hashes and live result,
not raw account data; incomplete/ambiguous attempts retained, never replayed.

Request-bound observations and returned-feed exhaustion do not prove
independent account identity, all-source/all-age order coverage, terminal
retention or advanced-order exposure. No adoptable PortfolioObservation,
risk authority or broker effects. Provider order scope remains unqualified.
A149 remains research-only; account adoption and durable reconciliation,
current market input and operating strategy admission, real-input preview,
shadow and supervised pilot remain gated. No FINAL_HOLDOUT, trading,
production or scheduler.

## Historical transition — PM-BROKERAGE-METADATA-Q1-C1 actual Stage 2 accepted

Accepted actual owner invocation 41396c3bfff9422ab9a31de38172396e on
`dd3a21f25219c1ca2f279059ece77a16e255c0f1` / tree
`b7735a0d749e9e14ca91f5679a5e373053fe0f82`. Feature docs 47647203112
and develop docs 47702815265 terminal DOCS_ONLY SUCCESS; both refs
independently verified at that identity. Retained executable C1 FULL
47644263930, all eleven artifact IDs/digests/sizes and nine lane jobs
matched independently; no duplicate FULL. Source proof v2 binds the exact
three-path docs descendant; FEATURE and PROSPECTIVE_DEVELOP PASS.
Reservation UTC 2026-12-06T21:33:24.985957+00:00. Owner consent YES;
same live operator exit 0, CAPTURED_FOR_REVIEW /
SCHEMAS_CAPTURED_FOR_REVIEW_ONLY, 90.9087325 s wall including separate cold
preparation. Worker creation SUSPENDED, Job ASSIGNED, request DELIVERED,
one resume, EXITED_ZERO before deadline, loopback NOT_REQUIRED, parent
COMPLETE, zero unresolved native resources. Browser termination
NOT_CLAIMED. One token-only factory, one session attempt/open, one
tools/list attempt/page; EXACT accounting. Factory field name is historical
and does not establish OAuth discovery/refresh. All seven prohibited
dispatch counters zero. Source stable. COMPLETE schema result, terminal
pagination, five allowlisted tools and 94 quarantined tools.
Actual metadata accepted; no additional OAuth or metadata replay.

### Custody extension

Preserve F:\AI\temp\arch152-pm2a-metadata-attempt-41396c3bfff9422ab9a31de38172396e:
- attempt.json: 8245 bytes, SHA-256 8e2a1ce6ddee738c968035288ced61d0f8f42338377d78daa497a6607f539804
- worker-claim.json: 404 bytes, SHA-256 e7fbe9f324496a06f70bedf3a98f4f47cf28dd3ebfee6733d99fef8e0e480d7b
- evidence.json: 11764 bytes, SHA-256 f9736e5e1170c2388062a38c2a5d8c2919bc690e138f2015011578a317e74dc7
- completion-receipt.json: 605 bytes, SHA-256 cc50d78be91ee820c305db7b40c793fcd2436d18e7f2333f41def8e2bfd21494

All four reconstructed from exact transcript JSON plus final LF and matched
byte lengths, digests and cross-links, including live emitted hashes.
Local actual bytes not independently accessed. Owner live output retained at
F:\AI\temp\pm-metadata-c1-owner-output-41396c3bfff9422ab9a31de38172396e.txt;
no independent log fingerprint reported. Preserve without rebaseline.
Original 57 protected files and 31 registered worktrees unchanged per owner;
new baseline 61 files (17 canonical, 14 preparation, 12 native attempts,
8 historical, 2 OAuth, 4 failed metadata, 4 accepted metadata). Both
metadata attempts permanently consumed, no retry. No cleanup or removal.

### Historical milestone — PM-BROKERAGE-ACCOUNT-SCOPE-Q1 (completed)

After this closeout's terminal feature docs gate, owner fast-forwards local
feature and develop using exact 61-file custody and ordinary develop push.
ChatGPT verifies terminal develop docs gate; no recursive closeout. Then
Astra read-only bounded diagnosis/design review in the existing canonical
PM feature worktree. No code edits, new worktree, tests requiring provider,
credentials, account/order data, tool calls, or repository mutation.
Review PAR4 brokerage qualification, PM2A architecture/validation,
observation.py, qualification_attempt.py, current_read_schema_qualification.py,
current_read_transport.py, current live/metadata wire guard and existing
richer order parser. Use the accepted Stage 2 metadata facts in the current
operational validation ledger; do not reconstruct raw schemas from hashes.

Prove exact existing gate failure (missing account echo paths) separately
from provider capability. The old observer's agentic seven-day filter,
parser restrictions, and incomplete lifecycle projection cannot prove
account-wide scope. Assess documented supported request/response binding
for explicitly selected account, whether independent proof is available,
account/portfolio/position semantics and freshness, all-source open/partial
orders including manual/app/other and old orders, cursor/retention semantics,
stable IDs and fill economics, and the separate advanced-order boundary.
An exact request/response correlation is not independent account identity
proof. No weakening of current PM2A echo requirements, inferred account
echo, speculative endpoint or fabricated raw schema. Do not expand the
five-tool allowlist in this review. Return evidence-backed viable bounded
reader design, precise unresolved questions, proposed exact file/test scope
and explicit STOP if no supported route; ChatGPT must separately approve
any implementation and real read. Keep CURRENT_PROVIDER_ORDER_SCOPE_UNQUALIFIED
unless exact evidence proves insufficiency; schema presence alone is not
coverage. No real account access, adoption, order reconciliation or preview.
A149 confirmation remains research-only; no new historical replay,
FINAL_HOLDOUT, order effects, production or scheduler activation.

## Historical transition — PM-BROKERAGE-METADATA-Q1-C1 source accepted and integrated

Executable HEAD `6ca81de6ffb48b446ad0ab6f4a664053db35b986` / tree
`0225e638fdda1b8c1ead7f2f52fe563ba0146ebb`; direct parent
`7b521045862b182fd18af1f8d3bbd7aba73ce8bf`. Both remote branches independently
verified at the executable HEAD. Exact seven-path range, feature FULL
47644263930 and develop 47646809458 terminal SUCCESS. Nine feature FULL
lanes, source-static, active-coverage-from-full and source-gates passed;
all eleven expected feature artifacts available at review. Develop logs
confirm DEVELOP_CERTIFICATION_REUSE=True, REASON=exact_feature_certification,
IDENTITY_STABLE=True and OVERALL=PASS; redundant functional routes skipped.
No local FULL required. Local focused 268, route 10, optional-dependency
absence 27 (zero skips), admission 2,007 passes and 516.50 s are
implementer-reported. No real provider operation during correction.

### Consumed metadata incident and custody

Stage 2 attempt fd46a5c716054692898e7e20733a2496 is permanently consumed,
AMBIGUOUS / PROVIDER_SESSION_OR_LIST_FAILED, exit 2, wall 63.2220335 s.
Native worker exited zero before deadline; zero unresolved native resources,
callback cleanup NOT_REQUIRED. One token-only auth factory and one session
entry attempt, zero opened sessions/list attempts/pages; LOWER_BOUND
provider accounting, no schema qualification. Original exception discarded.
C1 reproduces a compatible defect in actual SDK initialization offline,
allows only empty optional _meta, corrects counter consistency and adds fixed
sanitized diagnostic codes. See arch152-pm-operational-brokerage.md validation
record for the scope and limitations. No claim of retrospective root-cause
certainty or actual metadata success.

Preserve F:\AI\temp\arch152-pm2a-metadata-attempt-fd46a5c716054692898e7e20733a2496:
- attempt.json: 7ca252cf33482e45e9180d986394257e0feab73db2b5709f1b3cfafb1b0fc402
- worker-claim.json: 6ef32c2927a11164b28fa51d7db8e62e0bb86bf38588df4067c38da2a2e54505
- evidence.json: ebe15e5fd831f44c1665effb01d6df39f155a45f36349583d9478df50fc614da
- completion-receipt.json: 992dd303ced2fe8caa31275a38cceabd349152f9aa536dfde09bef21ebbe9ed5

Owner integration reports local feature catch-up and develop push PASS,
canonical 17/17, original native preparation 14/14, native attempts 12/12,
warmup/confirmation packets 8/8, OAuth packet 2/2, failed metadata packet
4/4 preserved (57/57 total); 31 registered worktrees, zero removals.
Local custody is owner-reported, not independently accessed. Retain all
original manifests, failed evidence, prior worktree exceptions and consumed
attempts. No rebaseline, cleanup, retirement or new checkout authorized.

### Historical owner boundary (completed by actual Stage 2 above)

Terminal feature docs-only gate, then guarded owner-local feature catch-up
from the exact executable HEAD and ordinary develop fast-forward to the
same docs successor, followed by terminal develop docs gate. Use canonical
F:\AI\ai-trading-bot and F:\AI\worktrees\ai-trading-bot-portfolio-manager-current,
canonical origin and exact 57-file custody before/after. No recursive
closeout solely for docs CI. No additional source admission, local FULL,
synthetic native attempt, historical replay or Stage 1 repeat.

After synchronization ChatGPT reviews a fresh, separately authorized Stage 2
owner invocation of trading_bot.portfolio_manager.windows_metadata_operator,
--execute-pm2a-metadata --attempt-id --expected-source-head
--expected-source-tree --source-certification-run-id 47644263930, with
exact accepted docs HEAD/tree, canonical Python and scoped import path,
fresh 32-hex attempt ID and explicit owner consent. No callback port or
owner-consent CLI flag. Revalidate stored token freshness (historical Stage 1
cutoff 2026-12-14T19:19:59.138220+00:00 is not guaranteed provider validity).
No refresh, OAuth, browser, account/order reads, tools/call or reconnect,
resume or retry. Fixed 120 s cold preparation, 60 s acceptance, 10 s request
cap, up to 20 tools/list pages, optional one SSE GET and exact native
containment/cleanup. Preserve foreground ownership hold until resolved.
Only live same-call verified acceptance with exit 0 and CAPTURED_FOR_REVIEW
is eligible for independent metadata review. Return sanitized evidence,
receipt, exact hashes and effect counts; never reuse a consumed attempt.
Do not treat metadata schema as proof of complete account-wide orders.
Account/order observation, market input and operating strategy eligibility,
adoption/reconciliation, risk preview and supervised pilot remain separate.
No FINAL_HOLDOUT, production, scheduler or trading authorization.

## Historical transition — PM-BROKERAGE-OAUTH-Q1 accepted; original Stage 2 boundary

Accepted executable d374af490a99431f4d99b5316bc72c2e80fa41c3 /
487e5bd0f105eefec44338f184a86ae5bcbb5e22, feature FULL 47611082157 and
develop 47612146301 SUCCESS. Q2 docs successor
810072f3e99f84ce8cb34d3df8a6b9963d8b1eea /
f929ef5e67d2cf1da18d778c84df9ebffc71afbf, feature 47637340034 and
develop 47640075005 DOCS_ONLY SUCCESS attempt 1. Both remote refs
independently verified at Q2 successor. Owner integration PASS,
canonical 17/17, prep 14/14, native attempts 12/12, warmup and confirmation
4/4 each. Prior wrapper STOP was ChatGPT transcription of the second
native worker-claim SHA ending 865b instead of canonical 865e;
corrected wrapper passed, no evidence mutation established. Keep
all 51 protected files and prior worktree exceptions. Future substantive
implementation may add a reusable source-owned custody checker; do not
create a separate optimization milestone.

### Accepted Stage 1 actual OAuth attempt

Owner consent YES, source stable, exit 0, wall time 90.0912511 s.
Attempt ID 5214b4aa9e7641759a23a86664c98c32, permanently consumed.
F:\AI\temp\arch152-pm-oauth-readiness-5214b4aa9e7641759a23a86664c98c32
- attempt.json: 578 bytes, SHA-256 18b752ca1a659b97ed2a83cab9f6636b6887561bc15fd855145155610084bcef
- evidence.json: 1670 bytes, SHA-256 b298c26ccdc6dbc894354d927403da5a30f02379887e87694d6cec439c364b9f

Reconstructed supplied sanitized JSON with sorted compact keys and trailing
LF; both lengths and hashes independently matched. Local files not accessed
independently. Source HEAD/tree Q2 above, runtime fingerprint
ab8501860b192260c2bec8bd2de5125344eb2db6f40f6da800c4e75ee31b53e7,
FULL run 47611082157. Reservation 2026-12-06T10:50:37.289672+00:00,
observed 2026-12-06T10:51:11.339641+00:00 (34.049969 s).
READY / OAUTH_TOKEN_READY_FOR_STAGE_2, initialize verified protocol
2025-03-26, token_stored and client_info_stored true, one challenge,
tools_list_calls=0, tools_call_attempts=0, ambiguous_effect_possible
false, partial_credential_write_possible false, remaining callback
listeners 0. Browser termination NOT_CLAIMED; HTTPX hook/callback URI
only, external browser navigation unconstrained. Endpoint
https://agent.robinhood.com/mcp/trading, redirect
http://127.0.0.1:8765/robinhood/callback.
Credential targets AITradingBot/Brokerage/Robinhood/MCP/OAuthTokens/v1
and AITradingBot/Brokerage/Robinhood/MCP/OAuthClientInfo/v1.
No secret/token values retained in the report.

Freshness basis WINDOWS_CREDENTIAL_LAST_WRITTEN_PLUS_EXPIRES_IN,
LastWritten 2026-12-06T10:51:11.138220+00:00, expires_in 721758 s.
Published shared policy subtracts 30 s safety margin; calculated local
cutoff 2026-12-14T19:19:59.138220+00:00, not guaranteed provider validity.
Stage 2 rechecks actual stored token and timestamp, fails closed on
401/403, never refreshes. Do not rerun Stage 1 unless a separately
reviewed new attempt is necessary.

### Historical owner boundary (superseded by C1 above)

Terminal docs-only feature certification, guarded feature catch-up and
develop fast-forward, then terminal develop docs review. Preserve the
two new OAuth records plus prior 51 files (53 total). No recursive
closeout. Next owner command uses exact synchronized docs HEAD/tree,
FULL run 47611082157 retained executable authority, canonical Python
and temporary PYTHONPATH. Fresh 32-hex attempt ID; explicit owner
consent in wrapper. Module
trading_bot.portfolio_manager.windows_metadata_operator
--execute-pm2a-metadata --attempt-id --expected-source-head
--expected-source-tree --source-certification-run-id. No callback-port
or owner-consent CLI argument for Stage 2. 120 s read-only cold prep,
60 s acceptance. Reservation-bound Windows one-process Job with
callback-free no-listener mode, token-only auth; no OAuth discovery,
registration, refresh, browser, tools/call or account/order reads.
Bounded initialize, initialized notification, optional one SSE GET,
up to 20 tools/list pages and 10 s per call, no reconnect/resume/retry.
Preserve mandatory cleanup and foreground hold: do not kill or close
operator during unresolved native ownership. Exit 0 requires
CAPTURED_FOR_REVIEW and live verified acceptance; disk receipt alone
does not establish it. Review exact emitted evidence/receipt, hashes,
attempt/claim custody, actual schema and provider effects before further
authority. No Stage 2 execution by this documentation alone.
Subsequent account/order scope, operational strategy and current market
inputs, adoption, risk preview and supervised pilot remain separately
gated. Preserve frozen A149 research and consumed confirmation; no
new data acquisition or replay. No retirement candidate or cleanup
campaign authorized.

## Historical transition — PM-HISTORICAL-Q2 confirmation candidate accepted; brokerage next

Accepted executable d374af490a99431f4d99b5316bc72c2e80fa41c3 /
487e5bd0f105eefec44338f184a86ae5bcbb5e22, feature FULL 47611082157 and
develop 47612146301 SUCCESS with exact reuse. Q1 docs successor
aab488ca77f7e0953e36885d3f957dbe55db3320 /
94d9953a2c0c4ad71f27e57de60868146b85d209, feature 47618668932 and develop
47621474922 DOCS_ONLY SUCCESS attempt 1. Both remote refs independently
verified at Q1 docs successor before this publication. Owner Q1 integration
reported canonical 17/17, native prep 14/14, native attempts 12/12, warmup
4/4 preserved, 31 worktrees, no removals. Local bytes not independently
accessed. No additional source certification or synthetic qualification.

### Accepted actual confirmation acquisition and replay

Owner consent and agreement acknowledgement; confirmation acquisition exit
0 in 4.8886926 s, reserved 2026-12-06T08:26:20.440848+00:00,
terminal COMPLETED 2026-12-06T08:26:24.456365+00:00. Eight successful
HTTP 200 single-page requests in frozen ETF order, 502 sessions each,
4,016 bars. Exact daily SIP all-adjusted targets [2024-01-01, 2026-01-01),
distinct request IDs, matching manifest/outcome receipts; metadata reviewed.
Raw response bytes not retained. Owner reports source stable and warmup
4/4 before/after. Dataset UUID 6249b065-fd6b-56fa-849b-a7e7b883f49a,
387545 bytes; manifest UUID 0ce54907-f7ad-5cfe-a892-03e90f347a02.
Packet:
F:\AI\temp\alpaca-confirmation-2024-2025-bc0b488458394d2da30b0be8225963f8
Four SHA-256 fingerprints:
- acquisition-request.json: bd9c1a30d66accd617a152f994c8f8249566857faba84a994180231909a9d8b4
- acquisition-outcome.json: 74ed55a76a06f34a0ecd2397ba99b8ff42e1c0cbb5a663da5964755a45f6d142
- confirmation-dataset.json: 068f9d969cda4271a7732e2a02d93ebcf4698eb748e19c070e12875b7af535d6
- practical-alpaca-confirmation-provenance.json: 661dc836eb9f6c02704ba7bfb4123737fc3d661427a9f3a06351c196767c51cc

Bound warmup UUID d0382670-14e0-5ff2-93b2-50c89a37e1c2,
dataset SHA db8fa02afde0651c59bc04da798308400c8438d62ced4d2f6b65cd1acfd1a176,
manifest SHA 6d3b7b5e37c0c58aec9a31fd0cc981cddee7ce6ae162a784b840ffb3b52328c2.
All four warmup hashes and original A147 pin retained in Q1 historical
transition below. Both packet admissions true, replacement rebind true,
original digest match false. Owner combined replay exit 0, 2.7466271 s,
all eight files unchanged before/after, source stable, warmup identities
stable, binding PASS, terminal PM_HISTORICAL_Q2_CONFIRMATION_REPLAY=PASS.
Pair UUID e415b7ad-16e1-5e13-a58c-3cef6ee0ca80. Source-generated decimal ratios:
BASE full 1.1206675297; STRESS full 1.1132671139; STRESS full drawdown
0.12995639505333658089845945175677267338332628901138;
2024 STRESS 0.3176983139, drawdown same as full;
2025 STRESS 0.6037564073716919400544737996875416659057470468848,
drawdown 0.098057606746187747582738640993023886073062364556208.
SPY 0.4799422546918062907388774662058707729996937748808,
QQQ 0.5303969603039696030396960303969603039696030396960,
ADJUSTED_PRICE_FIRST_SCORING_OPEN_TO_LAST_SCORING_CLOSE,
2024-01-02 through 2025-12-31. Classification CONFIRMATION_CANDIDATE_ONLY
matches frozen positive full/both annual/median and <=0.35 drawdown screen.
Research-only, official_sptr_benchmark_available false,
official_sp500_outperformance_claimed false, production_or_trading_approved
false. Actual results are owner-reported; normalized local prices were
not independently accessed. No claim of independent provider signatures,
point-in-time vintage, realistic live fills or future profitability.
Do not retune candidate against consumed confirmation, repeat acquisition,
or replay merely for confidence. No 2026 data or FINAL_HOLDOUT authority.
The practical route does not make pm_operational_strategy's separately
gated operating eligibility true; operational admission and current
signal/execution price qualification still required.

### Next owner boundary

Terminal docs-only feature gate, guarded local feature catch-up and
develop fast-forward, terminal develop docs gate. Preserve all eight
packet files plus previous 43 protected files. No recursive closeout.
After synchronization ChatGPT independently reviews and supplies exact
Stage 1 owner command for windows_oauth_readiness_operator, using current
docs HEAD/tree with executable FULL run 47611082157 (retained proof
supports verified docs-only descendants). Explicit owner consent, fresh
attempt ID, reviewed loopback 127.0.0.1:8765/robinhood/callback if available
and applicable, canonical interpreter, temporary import environment.
Stage 1 may read/write reviewed Robinhood OAuth token/client storage,
perform OAuth discovery/exchange and open external browser, initialize-only
MCP; no tools/list or tools/call, account/order reads, trading. Browser
navigation/termination not contained; owner must inspect consent and
cancel unexpected requests. 120 s cold preparation and 120 s readiness
budget do not prove hard interruption of external browser or synchronous
operations. No automatic retry. Review exact attempt/evidence hashes and
sanitized token freshness/initialize status before separate Stage 2
token-only metadata attempt. No credentials or tokens in report.
Stage 2 remains gated, no refresh/OAuth fallback. Subsequent selected-account
and order scope, adoption/reconciliation, current market inputs,
operating strategy/risk and supervised pilot remain separately reviewed.
No actual provider operation authorized by documentation alone.
31 registered worktrees reported retained; no new eligible retirement
candidate established. Preserve original native prep, failed/smoke/diagnostic
evidence and prior exceptions. No deletion or cleanup campaign.

## Historical transition — PM-HISTORICAL-Q1 accepted; freeze confirmation

Executable HEAD d374af490a99431f4d99b5316bc72c2e80fa41c3, tree
487e5bd0f105eefec44338f184a86ae5bcbb5e22, feature FULL 47611082157 and
develop 47612146301 terminal SUCCESS attempt 1, exact reuse.
Docs successor acd636b82910be321f0d2da2cf9c3226922914ca, tree
edcfc60363367320c45867c1807b702e359b392b, feature 47612979294 and develop
47614919856 DOCS_ONLY terminal SUCCESS attempt 1. Both remote refs verified
at that successor before this closeout. Owner synchronization reported
17/17 canonical, 14/14 native preparation, 12/12 native attempt files
preserved and 31 registered worktrees, no removals. Preserve all previous
certification, failure and native evidence. No new checkout reported.

### Accepted practical replacement warmup

Owner explicitly acknowledged applicable agreement scope. Source preflight
and post-acquisition stability PASS. Actual acquisition exit 0, reserved
2026-12-06T06:30:40.679336+00:00, completed
2026-12-06T06:30:46.609524+00:00 (5.930188 s). Eight HTTP 200 responses,
one per ordered SPY, QQQ, IWM, EFA, EEM, TLT, GLD, PDBC; distinct request IDs,
exact frozen targets, 2,012 sessions each, 16,096 daily bars. Request/outcome
and manifest metadata reviewed; receipts identical. No raw response bytes
retained. Owner normalized dataset hash verified locally; local bytes not
accessed independently. No account-specific legal certification beyond
owner acknowledgement, no provider signature or PIT vintage claim.

Packet directory:
F:\AI\temp\alpaca-warmup-2016-2023-b3d9e1a441db4640a0f0f8804f870f6c
Dataset UUID d0382670-14e0-5ff2-93b2-50c89a37e1c2, bytes 1552984.
Manifest UUID 01f4f591-9d12-50ef-a03e-195d68fda26a.
Four exact SHA-256 fingerprints:
- acquisition-request.json: 242d4e59125d39c03d77de1b0c014f80971cdffd31d5aa6a486e9e5278ba39dc
- acquisition-outcome.json: f4715803c0419b0f0351f9640671d6700d4502438c9f76abea751c663abf9e14
- warmup-dataset.json: db8fa02afde0651c59bc04da798308400c8438d62ced4d2f6b65cd1acfd1a176
- practical-alpaca-provenance.json: 6d3b7b5e37c0c58aec9a31fd0cc981cddee7ce6ae162a784b840ffb3b52328c2

Warmup admission/replay used exact reviewed source, exit 0 in 2.1350244 s;
pre/post packet 4/4, post-source guard completed before wrapper STOP.
Report schema arch152-pm-practical-research-replay/v1, research_admitted
true, replacement_rebind_applied true, historical_a147_pin_preserved.
matches_original_a147_digest false, confirmation_opened false, no
confirmation_admission/replay, official_sptr_benchmark_available false,
official_sp500_outperformance_claimed false, production_or_trading_approved
false. The ChatGPT wrapper erroneously read matches_original_a147_digest
at the top level of warmup_admission, not within historical_a147_pin_preserved;
the resulting STOP prevented its own success markers, not Python replay.
Published PracticalResearchAdmission.to_dict confirms nested shape.
Independent report review accepts the replay; no rerun, new source or
retrospective owner PASS marker required. Original A147 pin remains
d5aa8ed7-b5cd-53a3-8671-5370f976e8e3 /
ebe1839d510db0f24f58f9ebe02b7efb09221d4b8c06c23122f84912c3225214.

BASE replay UUID b4ee8a9f-ca40-530f-97f4-1d531e771c17, initial 100000,
final 186213.76076575, 41 fills, turnover
35.752970632092634260609232232229116385783118066141.
STRESS UUID 668645fb-d61f-5d8c-b360-c637e9a9c704, initial 100000,
final 182548.2190980, 41 fills, turnover
35.852789055909902538642631420529656492438899872610.
Exploratory only; CLI does not supply annual warmup drawdown/benchmark
diagnostics. No official benchmark or operating approval.

### Next exact boundary

Terminal docs-only feature gate, guarded local feature catch-up and develop
fast-forward, then independent terminal develop docs review. No recursive
closeout. Next owner command uses exact docs successor with certified
executable unchanged, verifies all four warmup packet hashes before/after,
explicit consent for separate confirmation acquisition, fresh GUID packet
directory, canonical Python and temporary PYTHONPATH restoration.
Module trading_bot.portfolio_manager.practical_alpaca_acquisition,
--stage confirmation --execute-alpaca-acquisition --owner-consent
--agreement-acknowledged --output-dir (fresh directory),
--warmup-dataset-identity d0382670-14e0-5ff2-93b2-50c89a37e1c2
--warmup-dataset-sha256 db8fa02afde0651c59bc04da798308400c8438d62ced4d2f6b65cd1acfd1a176
--warmup-manifest-sha256 6d3b7b5e37c0c58aec9a31fd0cc981cddee7ce6ae162a784b840ffb3b52328c2.
Exact [2024-01-01, 2026-01-01) daily SIP adjusted-all eight-symbol scope,
same 16 pages/symbol ceiling, no retry/fallback. Owner must acknowledge
applicable terms again. Review returned terminal outcome and all receipt
targets/counts, binding, file fingerprints before combined replay.
Do not open confirmation results for tuning or admit an incomplete packet.
Freeze existing A149 evaluator and screening: positive full and both annual
STRESS returns, positive median annual return and maximum drawdown <=35%;
candidate only if passed, not live approval. Official SPTR absent; report
descriptive SPY/QQQ comparisons. No 2026 data. No actual OAuth, metadata,
account/order tools, production/scheduler activation or trading authorized
by this closeout. No new retirement candidates established; retain original
prep and existing diagnostics/unique/uncertain worktrees, prior exceptions.
No deletion. No source edits, new admission or FULL required.

## Historical transition — C3 accepted; docs closeout then first real warmup acquisition

Accepted executable HEAD `d374af490a99431f4d99b5316bc72c2e80fa41c3` / tree
`487e5bd0f105eefec44338f184a86ae5bcbb5e22`; exact feature
`feature/robinhood-portfolio-manager-current` and develop synchronized
at this executable SHA before docs publication. Feature FULL 47611082157
terminal SUCCESS attempt 1 (435 s), all nine lanes/hygiene, authenticated
active coverage and aggregate gates. Develop 47612146301 terminal SUCCESS
attempt 1 (70 s), source-static and aggregate passed, logs
DEVELOP_CERTIFICATION_REUSE=True REASON=exact_feature_certification.
Feature active coverage artifact 15971287126, develop static 15970993692,
unexpired at review. No duplicate FULL. Owner integration PASS exact
seven-commit FF from 0df545415f145bd5dda5373ee981bd1b5038126e, 17 changed
paths, canonical 17/17, original prep 14/14, native attempt files 12/12
preserved. Local evidence reported by owner, not independently accessed.
No additional native attempt, GUI smoke, admission or FULL required.

Readiness lineage: 752ec43a300a44e5ddc7bf9c4c9395f32e61c39e (FULL
47579258334), a12c7b07a9f4c6ea45e784c5093577f1977007eb (FULL 47582896927),
f0a97df547bce20af561488ba271ec0843d33c49 (47597197018 red, optional httpx2
test collection), 485251219a616e2b1d02b2d897b4897564821832 (47598619611 red,
pywin32 fixture assumption), 65a061307be0ee4794829a1eede2ca70cb251924
(47599823818 red, hardcoded checkout root), 60d57edb0907bab79fc208f2684b751ad9d9f35d
(FULL 47600950849 green), C3 final above. Preserve red runs and admission
evidence. C3 corrected concrete default Alpaca constructor/method mismatch,
used actual ScopedAlpacaSecrets and StdlibAlpacaHistoricalBarsTransport.execute
with synthetic external HTTPS boundary, added reservation/outcome records,
warmup reference binding and shared OAuth freshness. Reported 17 focused
tests in 7.99 s and 17 optional-dependency fallback tests in 7.64 s, zero
skips, Ruff/diff pass, one admission 421.582 s, stable FEATURE3/
PROSPECTIVE_DEVELOP97 OVERALL PASS. Report:
F:\AI\temp\arch152-pm-real-readiness-c3-admit-4105fdc60d9a41a9b6df77c141e8a379\arch132-r3n-prepublication-admission\source-gate-20261206T045500.594218Z\report.json
SHA-256 5d473ae8245bd1fc3e141205d010bfdcc02f27837f80fb1f4316fb0e91e75f08.
Four C2 admissions total 1725.747 s; C3 portability checks avoided repeated
hosted corrections. No standalone runner optimization. Keep test fixtures
independent of optional packages and hardcoded checkout paths.

### Next owner boundary: practical historical research

After terminal docs-only synchronization, ChatGPT supplies exact guarded
PowerShell owner command for the accepted docs descendant and executable
ancestor. Use canonical Python F:\AI\ai-trading-bot\.venv\Scripts\python.exe,
temporary PYTHONPATH to persistent PM worktree src, -B, exact clean source
identity/origin/remote checks. Module
trading_bot.portfolio_manager.practical_alpaca_acquisition, --stage warmup,
--execute-alpaca-acquisition, --owner-consent, --agreement-acknowledged,
--output-dir a fresh GUID-named directory under F:\AI\temp. The owner must
actually confirm applicable account terms permit personal research and
normalized local retention; flags are acknowledgement, not proof of rights.
No automatic bespoke support letter or subscription prerequisite. Fixed two
Windows Alpaca MarketData v3 credential targets; no secret output. Eight
single-symbol daily SIP adjusted-all series, [2016-01-01, 2024-01-01),
2,012 sessions each, 16,096 bars; max 16 pages per symbol, 128 GET requests,
4 MiB per response, no retry/fallback/trading endpoints. No raw response
bytes retained. Preserve request/outcome/manifest/dataset files. Return
exit status, full sanitized acquisition metadata and hashes, not dataset
payloads. STOP on nonzero, missing/incomplete outcome, coverage mismatch,
source drift or ambiguous custody; no automatic replay.

Review complete terminal outcome and exact request/receipt coverage, manifest
and dataset hashes/identity before binding replacement. Admission by itself
does not require terminal outcome or independently reconstruct every
pagination chain; owner review supplies those checks. No claim of provider
signature or adversarial tamper resistance; source correction-vintage
limitations persist. Original missing A147 pin preserved, never equated to
new data. Warmup-only replay permitted after acceptance; confirmation must
use exact reviewed warmup UUID/dataset SHA/manifest SHA and separately
approved command, [2024-01-01, 2026-01-01). Code checks reference structure
at acquisition, equality at replay, not independent prior approval; enforce
through owner review. Do not combine confirmation acquisition and replay
before confirmation custody review. Fixed A149 evaluator and cost thresholds,
no tuning or 2026 data. Official SPTR benchmark remains required for official
S&P 500 total-return claim; descriptive SPY/QQQ research not blocked.
Practical research-only admission does not admit production data/strategy.

### Brokerage and custody

Separate Stage 1 owner OAuth and Stage 2 contained token-only metadata
remain pending independently reviewed provider execution. Shared freshness
policy source accepted; no expiry certainty for opaque token with no
expires_in, max age ceiling and 401/403 fail closed. Stage 1 HTTP hook is
not external browser policy/termination proof; no actual provider evidence.
No tools/call, account/order reads or orders authorized. No replay of native
synthetic attempts. Preserve prior native closeout evidence and all manifests
and fingerprints in historical transition below. 31 registered worktrees
reported unchanged; retain prior exceptions, original prep, diagnostics,
unique/dirty/uncertain checkouts and smoke/failed evidence. No new eligible
temporary worktree established; no deletion/prune. Continue scoped backlog
review when relevant, not a separate broad cleanup milestone.

Next action is terminal docs-only certification, guarded local feature
catch-up and develop FF, terminal develop docs gate. No recursive closeout
solely to record this docs commit's own CI. Exact warmup command follows
that terminal acceptance; no protected operation authorized by this text.

## Historical transition — PM-NATIVE-Q1 accepted; docs closeout then real-input readiness

Executable source `c0abe900d1d38e6e6a52717954b2869a4dc6f3e1` / tree
`a388276858ae5853f627dd06d42da584f0e8c0fb`, feature
`feature/robinhood-portfolio-manager-current` and develop synchronized at
this executable SHA before this docs-only publication. Feature FULL
47569576377 and develop 47576308171 terminal SUCCESS attempt 1. All nine
feature FULL lanes and hygiene steps, authenticated active coverage and
aggregate gates succeeded; develop source-static and aggregate succeeded.
Develop logs: DEVELOP_CERTIFICATION_REUSE=True REASON=exact_feature_certification.
Develop static artifact 15956655234; feature active coverage artifact
15953672564. Exact identities and hosted metadata/logs independently
reviewed, not downloaded local evidence. Develop reuse took 83 s; feature
FULL 425 s. Preserve exact executable certification; docs-only successor
must not imply a new executable qualification.

Desktop C4 accepted `49efca9cdf0faec9fbbf311859314237f162a380` /
tree `1ee19d63812410f43296319ee739de7fddb3f962`,
feature FULL 47506796342, develop 47508086443 (exact reuse).
Owner synthetic desktop and retained restart evidence accepted; authorization
expiry, disarm, consumed result and research table correction verified by
screenshots/focused tests. Do not replay smoke or reset its retained state.
Preserve original smoke root
F:\AI\temp\pm-operating-smoke-44b6314fff4440c89adf91e6c9b8fbd5
and other smoke/evidence roots. The desktop did not operate a real account.

Native C1 `cf54ccf21f22149e1f2668c3b24ba245811dc0f4` / tree
`b2ef1709c1ad141f326a1963e24a41bcda34f9fb` FULL 47512301119;
C2 exact child is the accepted executable source above. First attempt failed
isolated import; second failed inverted reply-pipe direction; third clean.
Actual Windows transport diagnostics and acceptance timings are recorded in
docs/validation/arch152-pm-operational-native.md. C2 local focused tests
109 passed (88 + 21), reported admission OVERALL PASS and stable identity;
report F:\AI\temp\arch152-pm-native-q1-c2-admit-3d2a7cc09b4d4cca932ecdc2d97b9dfa\arch132-r3n-prepublication-admission\source-gate-20261205T210349.803092Z\report.json.
C2 report omitted total admission duration and showed two earlier unsuccessful
CLI invocations; exact causes not independently established. Preserve all
local evidence; do not repeat admission or classify uninspected failures as
test or authority failures.

### Native attempt custody (all permanently consumed)

Each directory is F:\AI\temp\arch152-pm-operational-native-synthetic-<id>.
SHA-256 values below are ordered attempt.json, worker-claim.json,
evidence.json, completion-receipt.json. Owner integration checked 12/12.

- f5ab3a91a41747989604b0aacab0929c — CONSUMED_AMBIGUOUS:
  - 4ada08f372ecdd80239ca1f86570739ea2f2d69e01abbb62358339094cf12b44
  - 75d4935d8a564883dd3c5456676b53f4bbf1ac9f73ed561346b7b9af5da3bdc4
  - 6895d3d7cddd6c56260655575b0639eed9a30ac28ee6a988f5e077a51a4ef380
  - 29367e8aaa2a07dc4c511a8476862e5d5a5f6fd066579de03b6304676620e8c2
- 37ee32ca6e4f454fa6d6ddd846dc256f — CONSUMED_AMBIGUOUS:
  - 1613c05f069e04859ce317dd52e90e1704e53a135de4c813b8a5171531084ace
  - f24e4082014045b43a8c6064191cbcd7728fdaeb61422ad5c6f165f90cce865e
  - 04f50ef64c87c7896a9460a0faecf970793042e76c9b1b08ff989b5914fc855b
  - ad1d7d486e4b086508ddc9876dd8b429b5fd258a69b535a9c22b135ef94f5444
- f99cd1718de24c659e565839752a6cd1 — CLEAN_ACCEPTED (same-call exit 0):
  - 7e524ced67767f06aef0db92ac6d95c0a095ff92788c275ac7cb5d7d049b60af
  - edcbc9044ac10cd5929804c882cce493afdb5579ecd18867250823adaa3893fe
  - 231b43f2b9351184fefcdfbf22eed2f63f35b932f83cad649d33250e3a521d18
  - 7e98a9042736bbe1de16f03b482ab3fd473a66602bc66f25d0f63fd3e9edcd7c

The receipt intentionally does not assert same-call parent acceptance on disk.
The live operator returned CLEAN_ACCEPTED, exit 0, matching evidence/receipt
hashes and zero unresolved resources. Evidence recorded CLEAN, all containment,
reply, exit and cleanup predicates true, natural exit 0, failure diagnostics
and worker failure reason null; all provider effects zero. This is accepted
owner evidence, not independent access to local files. No attempt replay.

### Checkout custody and next boundary

Canonical develop F:\AI\ai-trading-bot; PM feature
F:\AI\worktrees\ai-trading-bot-portfolio-manager-current.
Origin https://github.com/callmedraken/ai-trading-bot.git.
Retain canonical manifest
F:\AI\temp\pm-par8-confirmation-v2-integration-9c0565e040934a17875879b6a6d55595\untracked-after.txt
SHA-256 3CE8F854DBDDC660BD8B13A5F77E21C6C0970CD36BF1813E73720CDF98AE86FE.
Retain original preparation checkout
F:\AI\worktrees\ai-trading-bot-pm-windows-backend-prep
and manifest
F:\AI\worktrees\pm-brokerage-native-prepared-manifest-9f5d32d995264f8bb66eca1af4962303\prepared-content-manifest.json
SHA-256 c2a185a40ecba3629ab07e4313a6e4c2eeb6740552a6dabed5453aaec6a2c683.
Manifest schema pm-brokerage-native-prepared-content-manifest/v1,
files[].path/bytes/sha256, original checkout (not current PM source).
Owner reports all 17/14/12 fingerprints preserved across executable FF.
No new disposable registered worktree was reported; local registry and prior
backlog not independently accessible. Retain all active/dirty/unique/uncertain
checkouts, original prep, diagnostic clone and failed artifacts; no deletion
authorized. Scoped retirement inventory/review remains pending, with retention
exception for unavailable exact local custody information. No broad cleanup.

Next: accept exact feature docs-only commit/run, then use one fully populated
guarded owner PowerShell block to catch up local feature from the known
executable SHA and FF develop to the same docs descendant, verifying exact
remote refs, origin, HEAD/tree, tracked/index state, custody and terminal
develop docs gate. Do not use source placeholders, detached PASS lines,
manual substitutions, new FULL/admission or inactive A149 synchronization.
ChatGPT owns docs-only publication/review. No recursive closeout merely to
record its own commit/run. After terminal closeout, independently review
metadata/OAuth readiness and historical data rights/custody in separate
bounded workstreams; no protected effect is authorized by this handoff.
Native qualification does not prove actual provider, external-browser or
account-wide order coverage. A147 pinned warmup/replacement, V2 2024–2025
confirmation, official SPTR benchmark and real strategy qualification remain
NO-GO. All real-money, scheduler/production and FINAL_HOLDOUT remain NO-GO.

## Historical transition — PM-OPERATIONAL-COMPLETE integrated; owner qualification next

Accepted executable HEAD `6f46f37fe985a6f7b5bc13e0c3dcfb13e829a925` / tree
`f25bbcd85631d7af062ba4fef1ab963f6a399d3e`. Two linear campaign commits from
c28317f7fc3bf01f87973ad1dcd647c5f57cfe4e: initial
287fe2dd3ebf1ee4a568eebc84783bf6f16098f2 / tree
4d7bfd4f8a8474f4c13819c9748c6a741652ab1f, retained failed unpublished
admission, then accepted corrective child. Exact 28-path range independently
verified. PM feature FULL 47284899042 and develop 47288047421 terminal SUCCESS
attempt 1 (repository 1317968317, workflow 370646123). FULL 19,557 passed,
10 skipped, zero failures/errors, 399 unique modules; nine lanes, max wall
240.546 s, 59.454 s margin. Active 2,116 passed. Develop static archive
15818329878 inspected: exact FULL classification, stable clean source,
full-batch authority PASS, no authority failures, diff/Ruff exit 0,
reuse=True reason=exact_feature_certification, source run 47284899042,
distributed-full-v2 with nine exact lane identities. Duplicate FULL skipped.
Remote develop and PM verified at executable HEAD; inactive A149 remains
99adabb25a011ec4da23061aa6d5b1baf526a912.

Operator reports final admission FEATURE/PROSPECTIVE_DEVELOP PASS,
2,453 tests, stable ACTIVE/full; focused combined 225, desktop 30,
correction 20. Local evidence root
F:\AI\worktrees\pm-operational-evidence-ab9ad099f282413b8ad1136b65703369.
Preserve failed initial admission and final-admission reports there.
Operator confirms 17 canonical artifact fingerprints, original preparation
14/14 fingerprints, two intentionally changed current native source files,
historical failed ref and initial candidate preserved. Original prep
manifest remains unchanged. Do not require changed current source to
match original preparation bytes. No history rewrite or redundant FULL.

The consolidated three-workstream campaign implements synthetic operating
composition, A149 decisions and lineage, guarded preview/approval,
fake-only durable intent/recovery and PM-UX1 seven-page desktop with
separate state profiles. See arch152-pm-completion-desktop.md and the
arch152-pm-operational-{native,brokerage,strategy}.md validation records.
No real provider adapter or accepted market-input trust verifier connected.
Shadow/supervised modes remain gated. Native harness implemented, not
executed. Owner smoke and actual native qualification remain unverified.
No additional Codex run required before owner testing.

Next: accept this two-document closeout on feature and develop, then
isolated owner desktop smoke using --mode simulation --state-root with a
fresh F:\AI\temp child directory. Start, inspect A149 synthetic lineage,
build preview, authorize and run one fake simulation, Stop, close, restart
with identical state directory, confirm retained intent and fresh-observation
hold. Preserve state on any failure; no reset, restore or retry.
Native synthetic dispatch requires independent exact-source and command
review after closeout; use the same accepted executable certification
47284899042 and current reviewed docs-descendant HEAD/tree if supported by
the actual retained-source proof. The owner entry is
trading_bot.portfolio_manager.windows_synthetic_qualification_operator.
Explicit one-shot synthetic flag, fresh attempt ID, provider-free fixed
127.0.0.1:18765 fixture, exact interpreter/import roots and Job/IPC cleanup.
No credentials, external browser, OAuth or broker operation. Preserve
all consumed outcomes, no automatic retry. Repeated live source authority
checks within 60-second acceptance budget are an unresolved runtime risk;
60 seconds is not a physical caller-return guarantee. Do not relax limits
or bypass proof.

After actual native result review, assess bounded metadata/OAuth design,
selected-account and account-wide order observation, reconciliation and
read-only preview. Warmup rights/entitlement/custody, confirmation inputs
and SPTR comparison remain unqualified. No actual replay, strategy admission,
real-money authority, production/scheduler activation or FINAL_HOLDOUT.
Batch concrete remaining coding gaps into one coordinated subagent session
where possible; no speculative isolated milestones. Intraday work deferred.

## Historical transition — PM-SYNC-C1-T2 accepted and integrated; native qualification next

Accepted combined executable HEAD `fa1cbfad3521c49e454de014fe0060d53ec12c50` / tree
`fe6b72cf71bda43139afe8eda6c2698d0940af84`. PM feature FULL 47246212951 and develop 47255303974
terminal SUCCESS attempt 1 (repository 1317968317, workflow 370646123).
FULL 19,528 passed, 10 skipped, no failures/errors, 395 unique modules,
nine lanes; max wall 205.058 s, margin 94.942 s. Active 2,087 passed.
Develop static artifact 15803683030 independently inspected: exact
35-path FULL classification, stable clean source, full-batch static PASS,
reuse=True, reason=exact_feature_certification, source run 47246212951,
profile full, topology distributed-full-v2; all nine exact lane identities;
all redundant execution skipped. No duplicate FULL. Owner fast-forward
integration and 17 canonical artifact custody reported PASS. PM/develop
remote refs verified at accepted executable source; A149 remains at
99adabb25a011ec4da23061aa6d5b1baf526a912.

Complete develop-relative range 35 paths / eight linear commits from
99adabb25a011ec4da23061aa6d5b1baf526a912. T2 feature range 19 paths,
initial candidate 28839fb3836d4fb47619894da7c8b4808595d564 / tree
af05a6c64e0c6f52e734f097ec74753f54b1ca8e retained as sole parent of
accepted T2 corrective child. Local final admission FEATURE and
PROSPECTIVE_DEVELOP stable ACTIVE/full, 3,772 passed/1 skipped, both Ruff
phases and diff PASS; local evidence is operator-reported.
Admission report:
F:\AI\temp\pm-sync-c1-t2-admission-child-1e3da64ce3bb4aea987aa9659a9db4fd\arch132-r3n-prepublication-admission\source-gate-20261204T013234.264623Z\report.json.
Original failed local candidate/report preserved; no history rewrite.
Feature static artifact 15793049015, active 15794593693, lanes 1–9
15792568416, 15794712529, 15793488522, 15793947454, 15795050491,
15793824322, 15794242170, 15795050585, 15793714757.
Preserve synchronization failure 47039414088, combined red 47087594545
and T1 red 47218136426; no unchanged retry. Nine-lane T2 conservative
timing map SHA256 ac84ba4d1c6d749b497fe97b09026460784e9411004bdfef672f540a49715aba,
1,863,151 ms. Current topology and historical seven-lane source-bound
compatibility live in Architecture 132; no threshold relaxation or test
removal. A149-specific synchronization proof is bounded, not general
feature synchronization permission. No inactive A149 branch catchup.

The 14 native brokerage preparation files are published and source/certification
accepted; operator reports exact manifest byte/length matches in both
checkouts. Retain original preparation records and checkout unchanged:
F:\AI\worktrees\pm-brokerage-native-prepared-manifest-9f5d32d995264f8bb66eca1af4962303\prepared-content-manifest.json
SHA256 c2a185a40ecba3629ab07e4313a6e4c2eeb6740552a6dabed5453aaec6a2c683.
The containment architecture/validation text is retained preparation evidence,
not the current publication status. Source acceptance is not native qualification.

Next: after atomic docs-only closeout feature and develop terminal acceptance,
PM-BROKERAGE-NATIVE-Q1: review and implement a bounded synthetic-only Windows
qualification harness/protocol. First inspect exact native launcher/bootstrap
and interpreter/import-root contracts. The actual private main is inert and
has no production operation; do not enable it or substitute an unreviewed
worker executable. A separately reviewed synthetic composition must use real
Win32 Job/process/IPC mechanisms and a controlled local loopback fixture,
prove exact interpreter/bootstrap/import identity, assignment before operation,
one-process kill-on-close Job, exactly two inherited IPC handles, single resume,
bounded wire framing, cancellation/pending-I/O settlement, verified process
exit, independent endpoint/PID cleanup witness and durable evidence return
times. Preserve fail-closed consumed late/ambiguous outcomes, no retry, no
hard 60-second physical caller-return claim. Prepare source/tests and exact
owner invocation/evidence plan first; separate authorization/review before
real native dispatch. No credentials, OAuth, browser, provider network,
account/order access or trading. No actual provider binding or native
qualification claimed. Existing PM source, fake-only defaults and synthetic
state remain disarmed. Native owner application persistence smoke also pending.

Historical market input rights/entitlement/custody and pinned A147 warmup
remain blocked; no actual replay or strategy/economic approval. PM-UX1
desktop modernization remains deferred per prior handoff. No real-money,
production, scheduler, FINAL_HOLDOUT, intraday, SEC or broad discovery authority.
No new broad infrastructure campaign; focus on operating qualification.
Owner-local develop and PM checkout fast-forward only, preserve the
17 canonical artifacts and failed admission refs. No local duplicate FULL.

## Historical transition — A149 consolidation accepted; PM native backend transfer next

Accepted combined executable HEAD `01b837b6646d443a4bab118d47133be29c2aa5a8` / tree
`321a25e2279cb5b22e1d7634fe0f76990df12644`. Ordered parents:
`5f6ff6c489ad946f19f94aabd5d4c7277bfc42b3` (accepted PM closeout),
`32bd92048a93ac3cd99ad696332056517d7f5d27` (published A149 V2).
Both develop and A149 feature verified at this exact source before closeout;
PM feature deliberately remains at 5f6ff6c. Independently compared complete
recursive Git trees: 26 incoming PM/closeout paths versus the A149 parent,
ten A149 paths versus the PM parent, zero overlap, all 36 changed blobs
and modes equal their owning parent, no hand merge edits. Preserve both
histories and the original red A149 run 46983376457.

A149 combined feature run 47016930395 and develop run 47033411788 both
terminal SUCCESS attempt 1 (repo 1317968317, workflow 370646123).
Feature static 15677957357, active 15678376700, broad 1–7 artifacts
15676622452, 15677656977, 15677231652, 15678386347, 15676672849, 15677396650,
15676714583. FULL 19,397 passed, 10 skipped, no failures/errors,
maximum wall 267.409 s. Develop static artifact 15684596545 inspected:
reuse=True, reason=exact_feature_certification, run 47016930395 attempt 1,
checkpoint arch149-monthly-defensive-rotation-confirmation, profile full,
exact combined HEAD/tree; ten-path FULL classification, clean stable
develop source, batch static PASS, Git diff and both Ruff phases exit 0.
No duplicate FULL. Local focused 1,208 tests, FEATURE/PROSPECTIVE_DEVELOP
3,006 passed/1 skipped, 17/17 artifact custody, and failed-admission ref
custody are operator-reported. Local admission report:
F:\AI\temp\ai-trading-bot-checkpoints\a149-consolidation-01b837b6646d-20261203T0135Z\arch132-r3n-prepublication-admission\source-gate-20261203T015159.693773Z\report.json.

A149 integration startup initially stopped on missing upstream metadata
(exit 128); no merge/push occurred before that STOP. Exact-source/remote
verification preceded bounded local upstream configuration correction.
Subsequent operator fast-forward and develop push PASS. Future first
ordinary feature publication must establish/verify exact upstream metadata
(including authorized consolidation branches), and report it before owner
integration. No history rewrite or repair of unexpected refs. See workflow.
Owner reports failed local candidate
239cba54b103b7f4756d56c8e7cf80ab568b9713 /
3e243da08c9de1e4fd255f009fa082ce5208790c remains at
refs/heads/codex/arch149-confirmation-admission-failed-239cba54-36ae3a2254434b4d81718feb59cd1198.
Original 305.004 s red run retained; no unchanged retry.

Next: publish this atomic docs-only closeout on the A149 feature, accept its
terminal gate, owner FF both A149 local and develop, accept develop docs gate.
Then separately synchronize the PM local and remote feature to the exact
accepted combined closeout via ordinary fast-forward. Do not conflate the
incoming ten A149 executable paths with PM-native publication; current PM
closed route does not cover all of them. Require terminal synchronization
source gate (conservative broader route if selected); do not weaken classifier,
force a DOCS_ONLY classification or silently expand route authority. No
recursive closeout solely for known synchronization of already accepted tree.

C concrete Windows backend is implementer-reported uncommitted/unpublished
in F:\AI\worktrees\ai-trading-bot-pm-windows-backend-prep,
branch codex/pm-windows-backend-prep, base
`5f6ff6c489ad946f19f94aabd5d4c7277bfc42b3` / tree
97f579fe5a42aee9d3b2c5b308ca1916739ae99f.
14 paths, 73 fake-only focused tests, both Ruff phases and diff check passed
per implementer. Local JUnit:
F:\AI\temp\pytest\pm-windows-backend-161a285bd1194598b8c2d52c3a1864dc\junit.xml.
Not independently source-reviewed; preserve full prepared content (including
new untracked files) and evidence. After PM synchronization, Luna Extra High
transfers exact 14 paths with complete content manifest and verifies no
conflicting changes to owned paths. PM-BROKERAGE-NATIVE: verify exact
14-path feature and prospective develop range, run affected focused checks,
both Ruff phases, canonical FEATURE/PROSPECTIVE_DEVELOP admission, and one
ordinary PM feature push with mapped hosted FULL. No local FULL, no Codex
develop integration. No premature mutation of dirty prep or deletion.
Review published native Job/process/IPC, worker identity, restricted handle
inheritance, parent loopback TCP witness, PM transport no reconnect/resume/
duplicate/tools-call, observed evidence and receipt return times and
consumed nonretryable outcomes. Inert default worker entry stays inert.
60 seconds is clean-outcome acceptance, not hard caller-return guarantee.
Native host identity/behavior, callback attribution, actual OAuth/session
binding remain unqualified; separate no-provider native proposal next.

A149 software accepted, not an economic strategy qualification. V2 remains
2024–2025, pinned A147 warmup remains missing, no actual confirmation input
opening/replay. Eight-request adjusted SIP replacement proposal awaits exact
account-specific dated entitlement, internal research/use/output permission,
retention/deletion rights and acceptable source custody. Provider-correlated
witnessed capture proposal remains unapproved for acquisition; request IDs
are correlation, not authentication of response bytes. No credential access
or actual provider operation, no orders, holdout or live trading authority.

PM-UX1 — deferred Desktop Experience Modernization (owner-requested):
existing engineering GUI functional but bare/cluttered; plan polished
Robinhood-inspired, original design with light/dark themes, consistent
typography/spacing, responsive accessible controls and progressive disclosure.
Sidebar Overview, Holdings, AI Research, Activity, Risk & Safety, Settings,
Diagnostics. Prominent portfolio value, performance/benchmark charts backed
only by admitted evidence, position allocation and P/L, decisions/reasons,
reconciliation/activity and clear persistent Start/Stop/lifecycle,
execution-authorization and unresolved-risk status. Distinguish synthetic,
research, shadow and live; never imply unqualified values or hide safety
interlocks. Reuse PySide6 service, state, risk and execution contracts; no
independent broker dispatch or new production authority from UI. Defer until
core strategy/brokerage paths established. Not implementation authorization.
Native owner lifecycle/persistence smoke still not independently complete.

Canonical develop F:\AI\ai-trading-bot; A149
F:\AI\worktrees\ai-trading-bot-arch149-monthly-defensive-rotation-confirmation-current;
PM F:\AI\worktrees\ai-trading-bot-portfolio-manager-current.
Origin https://github.com/callmedraken/ai-trading-bot.git.
Preserve exact 17-entry manifest
F:\AI\temp\pm-par8-confirmation-v2-integration-9c0565e040934a17875879b6a6d55595\untracked-after.txt
SHA256 3CE8F854DBDDC660BD8B13A5F77E21C6C0970CD36BF1813E73720CDF98AE86FE.
Owner commands must be complete ready-to-run blocks, no manual substitutions.
No rebaseline, cleanup, reset, rebase, amend, force push, protected operation,
market data acquisition, actual replay, OAuth or trading. Next gate is
terminal docs closeout and reviewed PM synchronization.


## Historical transition — PM-COMPLETION-REMAINING integrated; bounded qualification preparation

Accepted executable HEAD `ab110ca90e9cb7c22edf86e4f4d45f54ff7840eb` / tree
`2651d602cb601c7d4c14a20878b5029ecf9d3551`. Remote develop and PM feature independently
verified at this source before closeout. Feature FULL 46993110787 and
develop 47003606136 terminal SUCCESS attempt 1, repository 1317968317,
workflow 370646123. Develop static artifact 15671460186 downloaded and
inspected: reuse=True, reason=exact_feature_certification, selected exact
feature run 46993110787 attempt 1, static artifact 15666945291, profile full,
checkpoint arch152-pm-parallel-portfolio-manager-completion, original exact
24-path GITHUB_PUSH range, clean stable HEAD/tree and full-batch static
authority PASS with no failures. Active and canonical FULL skipped on develop.
Feature FULL 19,390 passed, 10 skipped, no failures/errors, max 246.477 s.
Feature static 15666945291, active 15665807128; lanes 1–7 artifacts
15667400454, 15666996047, 15665727609, 15665846718, 15665483006, 15665541813,
15666976280. No repeated local FULL. Local admission FEATURE and
PROSPECTIVE_DEVELOP PASS, 1,749 tests, both Ruff 0.17.3 phases, diff checks,
and 17/17 artifact preservation are implementer/operator-reported.
Admission evidence:
F:\AI\temp\ai-trading-bot-checkpoints\pm-cb-admit-c533a6bef67c488ab425039bfd082c08\arch132-r3n-prepublication-admission\source-gate-20261202T230834.098172Z\report.json.

Exact three linear commits from 7c4e6e0c13ef9d5939ed115a1e52e6b9943bfbb6:
01e0c164dcd5b723fac5500cfea88ec098a3af91 (E),
fbf948bcfa4b90cddd72766af85e417c56181d37 (D/F), ab110ca (B/C).
B/C prep commits 3b6f092246d2887ce8af131e56bff17d762d05e3 and
52c23cdc1d5ab57f7daf3a4dbd6796cc190cc83d transferred with blob equality
per implementer. No remote prep publication claimed. E 44 execution/
reconciliation and 11 store focused cases, D/F 112 focused cases, C 54
fake-only, assembled B/C 73 focused cases (implementer-reported).

D/F launches explicit simulation mode with separate fixed state namespace,
synthetic GLD directive, risk preview, fake callback and durable recovery;
PM1 default and A149 demo remain. E appends exact-intent late facts and
reconciliation in one transaction, retains original reservation/response,
never resends, requires fresh observation/plan after account changes.
Source-owned state_maintenance.py replaces multiline python -c; Qt scope
and external pytest temp corrected. Native owner smoke pending, not a live
qualification. Launch after closeout synchronization:
F:\AI\ai-trading-bot\.venv\Scripts\python.exe -B
F:\AI\worktrees\ai-trading-bot-portfolio-manager-current\src\trading_bot\portfolio_manager\application.py --demo simulation
(use the reviewed PowerShell invocation in desktop validation). Check native
Start, observation/decision/risk/preview, recovered synthetic status, Stop,
close, and restart retained status/no resend. Do not restore existing state
for smoke. See docs/validation/arch152-pm-completion-desktop.md.

A149 confirmation V2 published HEAD
32bd92048a93ac3cd99ad696332056517d7f5d27 / tree
d8dd7cd34131e095876afbc73549ef2abb4b80d3, sole parent 7c4e6e0c.
Branch feature/research-arch149-monthly-defensive-rotation-confirmation-current,
canonical F:\AI\worktrees\ai-trading-bot-arch149-monthly-defensive-rotation-confirmation-current.
Separate ten-path range; source-static and active tests passed. Original
unpublished admission failure preserved under local
refs/heads/codex/arch149-confirmation-admission-failed-239cba54-36ae3a2254434b4d81718feb59cd1198
at 239cba54b103b7f4756d56c8e7cf80ab568b9713 /
3e243da08c9de1e4fd255f009fa082ce5208790c (local custody reported, not
independently verified). Authorized unpublished replacement corrected missing
FULL-map assertion in test_ci.py, no remote history rewrite. Replacement
admission 3,006 passed/1 skipped and 23 focused tests plus map assertion
reported. Previous patch corrections implemented: strict separate
confirmation partitions, frozen Decimal context, complete input/comparator
identity material, legacy byte-for-byte fixture parity, exact 35% boundary
and registered source-only route. Confirmation remains certification-blocked.
Run 46983376457 attempt 1 failed broad-1 job 143830865050; artifact
15662040006, static 15661027849, active 15661173690. 2,103 tests passed,
child elapsed 302.0 s, wall 305.004 s (>300), no assertion failure.
Preserve terminal red; no unchanged retry or cosmetic commit. The observed
slowdown in existing tests relative to PM green run does not prove
infrastructure-only cause because trees/inventories differ.

Next A149: Sol High read-only coordination to propose exact history-preserving
consolidation of the published A149 source onto accepted PM develop after
this closeout, exact parents/branch/range/route/current and historical
authority and conflict checks. Do not execute merge before independent
review. No rebase, force push, unpublished replacement of published source,
or timing threshold relaxation. The diverged branch cannot fast-forward
current develop by itself. Certify the actual combined candidate once after
review and required focused/infrastructure admission; no duplicate local FULL.
Do not presume current registry permits the consolidation topology.
V2 remains 2024–2025, pinned original A147 warmup, no real confirmation
access or replay. Source passing is not strategy admission.

B: docs/validation/arch152-pm-completion-market-inputs.md proposes eight
single-symbol Alpaca SIP daily adjusted=all requests for exactly 2016–2023
(2,012 sessions per symbol, 16,096 bars); no retry/pagination or 2024+ data.
Accepted as proposed design only. Need exact private account entitlement,
internal research/output and retention rights, and authenticated receipt
or separately reviewed lawful equivalent before any request. Local content
hash is not provider authentication. Original A147 pin remains; replacement
cannot be silently substituted. Read-only documentary gap review only.

C: docs/architecture/152-pm-completion-c-brokerage-containment.md and
corresponding validation record define injected supervisor/worker and
reservation/claim/one-release/exit/cleanup proof. Concrete Win32 Job/process
backend, bounded reply codec and independently verifiable OAuth loopback
witness still absent. Reuse C3 mechanics only, not its dispatch authority.
Review exact source/test paths, executable/worker and inherited handle
binding, suspended assignment, reservation before release, original 60 s
monotonic budget, one session, 20 list attempts, 10 s per list, zero retries,
termination/exit and parent cleanup. Distinguish hard wall-clock return
from late-outcome classification: synchronous source checks, filesystem
writes and native calls remain unresolved. External browser termination
not claimed. Sol High prepares concrete minimal implementation scope
and focused fake-only tests; Luna Extra High implements after review.

No further broad implementation campaign. No provider/data/OAuth/account
or order operations, real replay, production, scheduler, FINAL_HOLDOUT or
trading authorized. No profitability/SPTR claim. Preserve all prior evidence.
Do not restart historical cleanup. Only request owner-local evidence that
cannot be retrieved via GitHub. No additional routine review bundles.

Canonical develop F:\AI\ai-trading-bot; persistent PM
F:\AI\worktrees\ai-trading-bot-portfolio-manager-current; branch
feature/robinhood-portfolio-manager-current; origin
https://github.com/callmedraken/ai-trading-bot.git. Preserve exact 17-entry
manifest F:\AI\temp\pm-par8-confirmation-v2-integration-9c0565e040934a17875879b6a6d55595\untracked-after.txt
SHA256 3CE8F854DBDDC660BD8B13A5F77E21C6C0970CD36BF1813E73720CDF98AE86FE.
No copied hash table or artifact rebaseline. Prior fingerprint STOP cause
remains unknown. Registry ownership, all fetch/push URLs, exact refs, clean
tracked/index and all artifact fingerprints before/after. Use reviewed
mechanism, avoid new giant wrappers. This atomic docs-only closeout needs
terminal feature docs gate, operator FF/catchup and terminal develop docs
gate; no recursive closeout. Read-only remaining-scope preparation can
proceed while gates are pending, no new publication before acceptance.

## Historical transition — PM-COMPLETION integrated; reviewed remaining-product scope

Accepted executable HEAD `8b415ac8b0a52d29c0fe68f0b77234e48d91e2dd` / tree
`08671b6da63b826e5b88a97575d6f99cfbfff05f`. Both remote branches independently verified at that source
before this closeout. Feature run 46860567591 and develop run 46962516593
SUCCESS attempt 1, repository 1317968317, workflow 370646123.
Develop static artifact 15649261966 independently inspected: reuse=True,
reason=exact_feature_certification, selected exact feature run and range,
stable clean develop source, full-batch static PASS, active/FULL skipped.
Feature static 15593358572, active 15594065907, FULL artifacts in lane order
15594501013, 15593621535, 15594300525, 15594135812, 15592848206, 15593761096,
15592388753. FULL 19,345 passed/10 skipped, no failures/errors; lane walls
253.082/243.994/168.676/225.479/233.960/195.686/235.327 s (<300 each);
active 1,882 cases, 43 modules. Local focused 80, admission 1,704 cases across
42 modules, both Ruff phases and FEATURE/PROSPECTIVE_DEVELOP PASS are
implementer-reported. No local FULL. Preserve exact five linear commits
from 72ce9de6b62ce094ef6b1ebc859ede3b54911c4a:
6f4f5ac3509313479ecc1cfae4ffbe16d8ab9090 (B),
1de14ed5a62db1f69193bb6562543eb6656405f1 (D),
65f8a3b32212d326daba2871ec9b34938cba6014 (F),
efb247db6b46e2fd39f643ef23f41964c7bb1915 (E), final F docs correction.
Exact 13-path range independently reviewed. All six owners reportedly Luna
Extra High; B/D/F/E serialized in persistent checkout with exclusive paths;
index serialization alone does not prove source/test isolation. No new Git
worktree reported; registry returned 20, including preexisting noncanonical
exceptions. Do not remove or adopt those paths or restart broad cleanup.

Transition regression PM_COMPLETION_TRANSITION_WORKFLOW_REGRESSION:
initial generated integration stopped on Pareto JSON hash. Read-only
diagnostic matched expected and actual 550B7C4A9238C25A7466288D9AFF5919C9D2981FB9BD484DCF8055AAA4DBC3C8;
original failing actual hash absent, cause unknown. Retained manifest
`F:\AI\temp\pm-par8-confirmation-v2-integration-9c0565e040934a17875879b6a6d55595\untracked-after.txt`
SHA256 3CE8F854DBDDC660BD8B13A5F77E21C6C0970CD36BF1813E73720CDF98AE86FE,
17 entries matching prior fingerprints. Corrected guarded integration
reported PASS with no artifact rebaseline/replacement; local results
operator-reported. Use pinned actual manifest with all discrepancies reported,
discover registered worktrees, verify every fetch/push URL, immediate native
exit checks, exact local/live refs, clean index and all artifacts before/after.
Avoid generated giant blocks; prefer reviewed helpers and short guarded
operator commands. No automatic retry after STOP. Routine GitHub review, not
manual bundles; only unavailable local artifacts are uploaded. Desktop runbook
multiline python -c violates standing transport rule; backup/restore suspended
until tested source-owned helpers, scoped test environment, fresh F:\AI\temp\pytest
evidence and import provenance. Correct misleading small-money paper wording.

A's original uploaded patch SHA256
5BE68DFC2982CFAD8ADEBE427B25A4E3B24B6DC10146D9FE5680A93B3D76A16E;
README SHA256 D507EBFF2E25094F2EF4B48C4605ACCC4207B70BA6688D6B4FB5AF7BF5560243.
Retained local folder
`F:\AI\temp\pm-completion-a-source-prep-8a5a264bb1d14bd28cef308200ca5e54`.
Base 72ce9de6b62ce094ef6b1ebc859ede3b54911c4a / c6e6d3481ca9a4a9d1a66fc45a85f78e72d88a2b.
Four patch paths:
src/trading_bot/experiments/arch149_monthly_defensive_rotation.py,
src/trading_bot/experiments/arch149_monthly_defensive_rotation_confirmation.py,
tests/experiments/test_arch149_monthly_defensive_rotation_evidence.py,
tests/experiments/test_arch149_monthly_defensive_rotation_confirmation.py.
Exact patch reviewed, CORRECTION_REQUIRED, never applied or pytest-executed.
Existing _build_partition returns PartitionDiagnostics whose frozen _PARTITIONS
rejects confirmation labels/dates; split pure statistics from strict
exploratory/confirmation report validation. Use DECIMAL_CONTEXT for all
confirmation signal/comparison/classification math, adversarial ambient-context
parity. Bind input role/identity/hash/bytes/basis/dates and comparison endpoints
in confirmation identity, validate complete dates/partitions and old behavior.
Do not widen old exploratory validator or change accepted historical objects.
Preserve exact strategy, both cost cases, first 2024 OPEN from Dec 2023 signal,
fresh $100k each case, terminal Dec 2025 and no 2026 access. Keep old warmup
pin until separately reviewed lawful replacement. V2 candidate-only not live.

Existing route arch149-monthly-defensive-rotation-research remains bound to
feature/research-arch149-monthly-defensive-rotation-current. Planned separate
arch149-monthly-defensive-rotation-confirmation is absent. Existing workflow
feature/research-* trigger covers planned branch
feature/research-arch149-monthly-defensive-rotation-confirmation-current;
canonical planned checkout
F:\AI\worktrees\ai-trading-bot-arch149-monthly-defensive-rotation-confirmation-current.
Register narrow source-only FULL route/active projection and tests; audit
historical/current authority, exact branch/range ownership, workflow projection
and all AST/pin consumers. No preflight or execute. No broad allowlist changes.
Before edits freeze exact path ownership and route, prove no old-source drift.
Runner changes require prescribed infrastructure-coherence focused admission.
No per-workstream local FULL; distinct mapped publications as required.
Do not use a first push from a multi-commit/ambiguous base as cheap-route proof.

Remaining product campaign: Sol High coordinates, Luna Extra High implements
with explicit canonical paths, nonoverlapping ownership or proved serialized
edit/test lifecycle, exact common accepted base, max three active as prior.
A correct/verify existing patch and register reviewed route. B freeze lawful
warmup replacement proposal with documentary entitlement/rights, adjusted
eight-ETF 2016–2023 sessions, correction/vintage and custody/comparability;
no actual data access. C retain PM metadata proof and review minimal native
Job Object mechanics from runtime/windows_effectful_capture_native.py;
do not inherit C3 dispatch authority. Suspended worker, assignment before
provider, durable reservation before release, one supervisor monotonic 60 s
budget, one session/20 list attempts max/10 s per list/zero retry, verified
exit and loopback cleanup, ambiguous nonretryable; external browser not
claimed closed. Review exact affected source/tests and official references
before substantial changes; fake-only qualification. E exact-intent
transactional late-fact recovery using existing durable reconciliation and
journal, idempotence, monotonic cumulative quantity, terminal certainty,
immutable original evidence and consumed no-resend; fresh observation/replan
after account-changing facts. D/F compose B/D/E with existing service and
desktop in explicit synthetic/disarmed launch path; preserve PM1/A149 defaults,
manual Start/Stop/restart, durable history and blocked status, safe tested
backup/restore helper. End-to-end synthetic acceptance must exercise application
composition, not just separately tested components. Native owner smoke pending.
No provider, actual data, OAuth, account/order, real replay, FINAL_HOLDOUT,
production, scheduler or trade effects. No new infrastructure campaign.
Exact source/path review and hosted certification remain mandatory. Actual
warmup/confirmation acquisition, one replay, robustness/shadow, official SPTR,
brokerage account/order visibility, real-input disarmed preview and pilot
are separately gated. No claim of S&P outperformance or trading readiness.

Canonical develop F:\AI\ai-trading-bot, persistent PM
F:\AI\worktrees\ai-trading-bot-portfolio-manager-current,
feature/robinhood-portfolio-manager-current, origin
https://github.com/callmedraken/ai-trading-bot.git, interpreter
F:\AI\ai-trading-bot\.venv\Scripts\python.exe. This docs-only closeout
requires exact terminal feature docs gate and owner fast-forward integration,
terminal develop docs gate, and local synchronization before new publication.
No redundant FULL. Do not create recursive documentation closeouts.

## Historical transition — PM-PAR8-R-C2 accepted; coordinated PM-COMPLETION

Accepted executable HEAD `3bb5565b00a97d1f8f506cc9f4eac5f14a2ebbf0` /
tree `ed2cdcac1fa84efccf0f032434d44ee9e89a7ab9`. Feature FULL
46826167481 and develop 46829350389 terminal SUCCESS attempt 1; exact
feature certification reuse, stable identity and full-batch static PASS.
Develop static artifact 15579046947 records reuse=True,
reason=exact_feature_certification, exact feature range and matching
HEAD/tree. Feature static 15577599025 and active 15578670838; seven
canonical FULL artifacts 15577759592, 15577834155, 15577991549, 15577774135,
15577368446, 15576839084, 15578560201 in lane order. Independent review
accepted source, route and hosted evidence. FULL 19,300 passed, 10 skipped,
zero failures/errors; walls 250.465, 210.658, 156.125, 190.409, 144.679,
170.079, 186.373 seconds. Hosted active 2,440 passing cases includes Q/U/V/W/Y/Z
(59/65/93/111/123/152; 603 total). Local admission FEATURE/PROSPECTIVE_DEVELOP
PASS, identity stable and 4,118 passing cases are implementer-reported.
No duplicate FULL required.

Exact four-commit feature range from prior develop
`b18ebeab63a97ba2fd53bd5bc9e3904ab00c557c`:
`57cd473c70136590705a8b1b5aa702061f80d90d` ->
`20cffd60cf9801ea441ed730937e2f7d8a943225` ->
`766eddd2a4593b85fd942f84d833046f91f0e5fb` ->
accepted C2. Cumulative 14 paths; C2 exact eight-file direct child.
Preserve failed runs 46763991551, 46796581032, 46799650219 (all attempt 1).
Original run 46763991551 failed broad-6; its broad-2 artifact exists but
broad-2 passed. The later closed-descendant broad-2 failure was 46799650219
(45 failures; primary alias rejection; exact hosted inode values unknown).
C2 corrects five current fake fixtures; Y remains unchanged and regression
covered. See `docs/validation/arch152-pm-par8-risk-preview-c1.md` and
`docs/validation/arch152-pm-par8-risk-preview-c2.md`. Preserve production
Arch133 sources and immutable historical pins. Both bounded correction
recognizers retain existing PM composite FULL ownership without broadening
ordinary PM paths or protected authority.

Operator reported exact fast-forward integration, both remote and local
worktrees synchronized at executable identity and 17/17 canonical artifacts
unchanged. Independent live refs and develop artifact verified. Persistent
PM worktree `F:\AI\worktrees\ai-trading-bot-portfolio-manager-current`,
branch `feature/robinhood-portfolio-manager-current`; canonical develop
`F:\AI\ai-trading-bot`; canonical origin
`https://github.com/callmedraken/ai-trading-bot.git`; interpreter
`F:\AI\ai-trading-bot\.venv\Scripts\python.exe`. Use full exact frozen
startup gates, Git 2.22 compatible commands and the newest reviewed 17-path
fingerprint manifest. The docs-only closeout descendant requires terminal
docs gate and exact fast-forward local/develop synchronization before new
source implementation. Distinguish executable from docs-only identities.

No new temporary Git checkout was reported in C1/C2; evidence archives and
external pytest directories are not checkout-removal candidates. No cleanup
or deletion was performed in this acceptance. Previously documented active,
dirty, unique, inaccessible and uncertain checkout exceptions remain retained;
no new exact reviewed eligible removal manifest is available. Do not restart
a historical cleanup campaign. Freeze worktree ownership and retirement intent
for new campaign checkouts; review exact eligible paths after acceptance.
No ACL escalation or force removal. The new AGENTS.md retirement and Git
compatibility rules are already integrated.

### PM-COMPLETION — bounded coordinated source campaign

Owner direction: complete remaining A149-first Portfolio Manager software
in a coordinated one-shot campaign. Codex Sol High coordinates only; Luna
Extra High implements, tests and owns reviewed repository mutations. Six
milestone owners, at most three active concurrently. Start A/B/C independently,
then D/E/F as interfaces and nonoverlapping ownership permit. Designated Luna
publication owner consolidates compatible local workstream commits with
explicitly reviewed topology; no individual FULL per local workstream.
Audit exact common base, paths, branch/worktree and route before edits;
if a new route, protected contract, material scope expansion or uncertain
authority is needed, return the precise dependency for review while continuing
unrelated safe work. No Codex develop integration.

A — Confirmation V2: implement narrow synthetic-only two-input support in
existing A149 evaluator, preserve exploratory post-2023 rejection and
frozen strategy. Read `docs/validation/arch149-monthly-defensive-rotation-confirmation-v2.md`
and original contract. [2024-01-01, 2026-01-01), both completed XNYS years,
December 2023 target for first 2024 OPEN, fresh $100,000 per BASE/STRESS,
continuous annual slices, December 2025 non-executable terminal target,
no 2026 data. Apply frozen STRESS classification, including both years
positive and max drawdown <=35%. Candidate-only, no profitability claim.
Audit existing confirmation route
`arch149-monthly-defensive-rotation-confirmation`, branch
`feature/research-arch149-monthly-defensive-rotation-confirmation-current`,
worktree `F:\AI\worktrees\ai-trading-bot-arch149-monthly-defensive-rotation-confirmation-current`.
Do not invent PM ownership for confirmation-specific paths.

B — Data: exact missing immutable A147 warmup dataset
`d5aa8ed7-b5cd-53a3-8671-5370f976e8e3` / SHA256
`ebe1839d510db0f24f58f9ebe02b7efb09221d4b8c06c23122f84912c3225214`.
Use concrete authenticated evidence only; otherwise propose a separately
reviewed lawful replacement protocol before opening any confirmation data.
Reuse existing daily eight-ETF composition and bounded Alpaca transport.
Prepare separate qualified warmup/confirmation/operational input interfaces,
coverage, data rights, adjustment/corporate-action consistency and custody.
Official SPTR USD gross total return remains canonical comparison, not a
synthetic GUI prerequisite. No provider acquisition or real replay now.

C — Brokerage: retain PAR7 exact source-proof semantics; use reviewed
native supervisor/Job Object containment or return a concrete alternative
official brokerage assessment. Assignment before worker release, durable
consumed reservation before provider code, supervisor monotonic deadline,
worker/loopback termination; do not claim browser rollback. One metadata
session, at most 20 list attempts, 60 s total, 10 s per list, zero retries,
sanitized evidence. Source/fake-only. Real OAuth/metadata/account/order
access remains NO-GO; CURRENT_PROVIDER_ORDER_SCOPE_UNQUALIFIED until
separate qualification. Assess selected-account binding, holdings/cash,
unleveraged buying power, full open-order visibility/pagination, quotes,
external-order reconciliation and auth expiration. No reverse-engineered API,
unreviewed broker switch or account transfer.

D — Decisions/risk: reuse existing PM service, account/research models,
A149 adapter and deterministic risk/planning. Compose qualified typed
inputs and disarmed BUY/SELL/HOLD/CASH/REBALANCE previews; maintain account,
freshness, completeness and scope checks. Keep A149 synthetic diagnostic
95% sizing/position/exposure and 5% reserve separate from actual operational
risk authority and generic 25/75 PM1 limits. Distinguish estimated acquisition
cost, marked value, cash/equity, exposure, actual buying power and hypothetical
sale proceeds. Never admit unqualified strategy or turn projected proceeds
into actual buying power. No real AI invocation required.

E — Execution: reuse durable intent, correlation, risk, execution/reconciliation
and recovery. Fake-only exact order binding, disarmed default, deterministic
risk, sell-before-buy with verified proceeds, durable intent before effect,
duplicate prevention, partial fills/rejections/unknown outcomes, no automatic
retry, restart and Stop reconciliation. Prepare independently reviewable
supervised small-money pilot protocol. No live dispatch, reservation or effect
authority; no new protected contract without independent review.

F — Desktop: reuse PM1 default and A149 synthetic Qt/service/store/worker
composition; complete strategy/mode display, holdings/account/cash, freshness,
signals/reasons, blocked previews, pending/unknown orders, history, health,
manual Start/Stop and restart/recovery. Fake/offscreen tests; distinct native
owner-local smoke instructions if required. Private Windows manual stopped
updates; no scheduler, self-update, release promotion or broad GUI rewrite.

All workstreams retain public-source immutable revision/license review before
substantial custom integrations. Reuse accepted components. Freeze exact
path ownership, route and worktree lifecycle before mutations. Focused tests
and current authority checks only while iterating; exact-file staging,
canonical FEATURE/PROSPECTIVE_DEVELOP admission, one ordinary push per
compatible coherent candidate, mapped terminal GitHub certification by same
implementer; separate confirmation publication if its route requires it.
Keep seven FULL lanes and strict <300 s budget; no local duplicate FULL,
unchanged retries, repins or CI redesign. Return exact source, tests,
publication/evidence identities, capability matrix and commands for separately
reviewable operational gates. Source success does not authorize effects.

Next product qualification after independent source acceptance and integration:
lawful warmup and confirmation input admission; single frozen V2 replay;
applicable robustness/shadow; actual read-only brokerage qualification;
real-input disarmed decisions; reviewed supervised pilot and reconciliation.
No protected effect authorized by this closeout. SEC, Sharadar, broad new
strategy discovery, advanced AI, intraday variant and historical cleanup
remain deferred.

## Historical transition — PM-PAR8 real-input readiness and bounded brokerage

PAR7-C1 executable HEAD `8e7f918cee2df5f96ce1e3aed132489c65774cd5` / tree
`eda6971db1ce73e4621e792f8956da32c3181c6f` is integrated. Feature FULL
46623408207 and develop 46626613075 terminal SUCCESS attempt 1; exact
feature reuse and stable identity verified. Preserve 21-path cumulative
publication, consolidation 1274c28c788e0071dcc8e820dcc9c9bc8357fbef and its
ordered parents, initial failed run 46618236714, two-file C1 correction
and static artifact 15474880255. All seven lanes passed (19,254 passed,
10 skipped, zero failures/errors; walls 208.008, 188.677, 222.952, 229.901,
146.092, 197.586, 207.796 s). Keep strict 300-second ceiling and exact
push-range admission. No certification redesign.

PAR7 application and brokerage validation:
`docs/validation/arch152-pm-par7-application.md` and
`docs/validation/arch152-pm-par7-brokerage.md`. The launchable A149 synthetic
composition uses the original evaluator, adapter, existing service/window,
store and worker lifecycle. Eight scenario and native GUI results are
implementer-reported; source and hosted CI independently reviewed. Diagnostic
previews are not recommendations or order plans. Preserve default PM1 demo.
Retained A149 exploratory facts +82.59% STRESS net, 8.98% CAGR, 28.15% max
drawdown, six of seven positive years; no confirmation or SPTR outperformance
claim. Source-proof verification now accepts exact selected FULL run and
retained range, including qualified docs-only suffix; no provider invocation.

### Cleanup closeout — PASS_WITH_EXCEPTIONS

Operator reported batch 1 eight worktrees and eight branches removed (53 -> 45)
and final batch 25 worktrees and ten branches removed (45 -> 20), including
seven noncanonical detached checkouts. Two empty pytest directories removed.
All nine unmerged branch tips and 57 distinct unique commits preserved through
durable refs; 17/17 canonical fingerprints unchanged; zero remote deletions.
Final batch reported 713,236,743 estimated removed bytes and 682,790,912
observed F: free-space increase. Process paths unavailable for 225 processes;
complete process-use exclusion not established. No process termination.
Evidence is operator-reported, not independent Windows filesystem access.

Integration evidence:
`F:\AI\temp\pm-par7-c1-integration-38fea619a2244ef2ba224628a88f2edf`.
Batch 1 evidence:
`F:\AI\temp\pm-par7-worktree-cleanup-78b125d5999249db869e5ce3d86b4421`.
Use its untracked-after.txt or the newest reviewed closeout fingerprint manifest.
Final evidence:
`F:\AI\temp\pm-par7-final-guarded-cleanup-6d817d50-08b4-472c-a0d8-830a9b1c1a8b`;
after.json SHA256
`0AEA1FCF058BE837B15D0669E5AA60F58A3FD135CD12D532D4C437C4CDFAE51D`.
Reviewed replacement manifest:
`F:\AI\temp\pm-par7-cleanup-final-c6a679be-c905-4c3c-b9c7-0123cb2ed857\removal-manifest.json`;
SHA256 `F9853C04810C1E097FA29CF60097D25AD52176D7582CCDEB194F9CFEE3A2E759`.
Preserve disputed predecessor reports; no retry of their writes.
Git 2.22 unsupported --path-format=absolute caused first cleanup STOP before
mutation; corrected relative --git-path resolution succeeded.

Retain six continuing product checkouts, C3-E37, the five previous blocked
checkouts and eight newly blocked PM checkouts (pm-ai-strategy, pm-brokerage,
pm-desktop, pm-market-data, pm-par2-c1-certification, pm-par2-certification,
pm-par3-strategy, pm-sec-runtime; all under F:\AI\worktrees with the
ai-trading-bot- prefix). Access-denied .pytest_cache blocks these eight.
Preserve live-prototype reflog-only commits and local Arch150 pin-only branch.
No ACL escalation, process termination, additional inventory or cleanup
campaign required for PAR8. The workflow now requires temporary retirement
after terminal integration and stale-behavior hygiene before publication.
Mirror the concise rule into AGENTS.md in the next already-required source
checkpoint only after auditing its exact route; do not broaden the docs-only
closeout exception or trigger standalone FULL for this rule.

### PAR8 — remaining concrete product gates

Before implementation prove exact synchronized closeout refs, canonical
origins, clean tracked/index state and 17 fingerprints. Reuse persistent
PM worktree; provision only specifically needed canonical F: worktrees with
exact ownership and retirement scope. Prefer one bounded implementation
publication, focused tests, exact FEATURE/PROSPECTIVE admission and mapped
terminal certification. Audit route and path ownership before changes;
the separately frozen A149 confirmation route is not automatically a PM
composite path. Do not fake ownership or broaden pins. Preserve existing
public-source review rule and use PAR5-PAR7 reviewed implementations.

A — A149 real-input readiness. Preserve the exact frozen strategy, eight
symbols, 21/252 score, 95% whole shares, month end, next qualified OPEN,
sell-before-buy, BASE/STRESS costs. Read the confirmation contract and
accepted exploratory source. Owner direction on 2026-12-01 supersedes the
unexecuted full-2026 contract before data access. The current protocol is
`docs/validation/arch149-monthly-defensive-rotation-confirmation-v2.md`:
[2024-01-01, 2026-01-01), both completed years 2024 and 2025, two positive
years required, December 2025 terminal non-execution, no 2026 input. Preserve
original historical contract and strategy; verify blindness before acquisition.
Prepare the narrow synthetic-only confirmation source with separate immutable
pre-2024 and 2024-2025 inputs, exact hashes,
fresh capital, continuous performance partitions, chronology, classification
and terminal nonexecution; never weaken exploratory post-2023 rejection.
Use its existing planned route/worktree if required, not an invented PM
route. Exact A147 dataset and lawful custody remain unavailable. No repeat
broad search: if not recovered via already identified authenticated evidence,
return a separately reviewed replacement protocol design before opening any
data; do not silently substitute history or change the frozen contract.
No wait for full calendar 2026. Real acquisition/replay only after the existing
separate source/acquisition/replay gates and lawful input qualification pass.
No real confirmation or holdout data, signal, outcome or tuning now. Preserve candidate-only
classification and later robustness/shadow qualification. Official SPTR
remains canonical comparison; do not make benchmark acquisition a GUI gate.

B — Risk and operational preview. Review exact existing risk policy and
A149's 95% concentration versus PM 25% position / 75% exposure. Propose a
narrow opt-in A149-specific risk contract, without changing default/global
limits or altering the frozen backtest. No admission of A149 or permission
for real orders. Keep research/preview separate from execution authority.
Use synthetic/manual non-holdout inputs to demonstrate fail-closed preview
and policy selection, account identity, buying power, fresh quote and order
scope/reconciliation gates. No actual account values or sealed interval
signals required. No broad GUI rewrite.

C — Brokerage. Resolve remaining Windows OAuth containment once, using
the actual native Job Object/supervisor path and official SDK, not another
cooperative wrapper. Narrow reviewed reuse/isolation must prove assignment
before provider code, consumed durable reservation before release, one
supervisor monotonic deadline, worker/loopback exit and ambiguous-no-retry
semantics; do not claim external browser closure or rollback. Preserve one
session, 20 tools/list maximum, 60-second provider budget, 10-second list
cap, metadata-only sanitized evidence, zero retries and exact retained
FULL route proof. Fake-only native and failure tests. If unable to establish
bounded termination, provide a concrete alternative documented brokerage
decision with official API/account/order coverage and authentication,
existing adapter compatibility, security, fees/data rights and realistic
implementation delta. No indefinite connection checkpoints. No actual
OAuth/metadata/account/order requests, credentials or provider reservation
in the source checkpoint. Exact separately reviewed real read-only invocation
only when prerequisites pass; CURRENT_PROVIDER_ORDER_SCOPE_UNQUALIFIED
remains until separately proven. No real order previews from unqualified
account/strategy inputs.

PAR9 remains supervised small-money execution only after actual admitted
strategy/data, account/order scope, risk and reconciliation qualification.
No automatic execution or blanket trade authority. SEC, fundamentals,
Sharadar, broad strategy search, advanced AI, CI redesign and historical
maintenance exceptions remain outside the critical path.

## Historical transition — PM-PAR7 A149-first MVP completion

Accepted executable HEAD `1318f120ec6fc8d130e1f3b77c189e734a53e220` / tree
`debe185eb7b53e4035a7e8bcd0cd17e2d26af306` is integrated. Feature FULL 46582202505
and develop 46597620111 terminal SUCCESS attempt 1; exact-feature reuse,
no duplicate FULL. PAR6's 17-path union, ordered consolidation and one-file
formatting child independently accepted. Preserve previous red history and
the current seven-lane FULL calibration/strict 300-second budget, closed PM
route ownership and C2 exact admission proof. No new certification project.

The owner explicitly wants the quick pivot originally motivated by A149
and the already working GUI/research infrastructure completed within a few
product steps. Use the existing application, store, reconciliation,
planning, risk, research and broker components; do not recreate them.
PAR6 source-only/fake-only results are in its existing validation records.

Before implementation verify terminal closeout certification and integration,
both exact local/live refs, canonical origins, clean tracked/index state and
17 canonical untracked SHA-256 fingerprints. Operator predecessor manifest:
`F:\AI\temp\pm-par6-integration-83979be4e3274eada7c9c4fa5545a0d0\untracked-after.txt`.
Use newest accepted closeout manifest once available. Preserve
`F:\AI\ai-trading-bot` and
`F:\AI\worktrees\ai-trading-bot-portfolio-manager-current`.

### PAR7 — finish the existing disarmed application, not another research platform

Two focused implementation tracks, coordinated by Sol High only if useful;
Luna Extra High implements. Preserve existing components and exact public
implementation review requirement. No broad research inventory or generic
strategy discovery campaign. Freeze path ownership and route eligibility;
one combined publication, focused tests, canonical FEATURE and
PROSPECTIVE_DEVELOP admission, exact ACTIVE / PM composite / full route,
same implementing Luna owns terminal mapped CI. No local FULL or develop
integration by Codex.

- A — A149-first application. Read the exact accepted A149 architecture,
  exploratory validation, confirmation contract, existing
  arch149_monthly_defensive_rotation implementation and PM arch149_adapter,
  plus application_service, decision, planning, risk, store and window.
  Use frozen MONTHLY_CROSS_ASSET_DEFENSIVE_ROTATION_V1, eight symbols,
  21/252-session score, month-end target, positive top ETF or CASH, 95%
  whole-share allocation, next qualified OPEN, sell before buy and no fill
  for unchanged target. Preserve its cost cases and exact rules; the PAR6
  63-session equal-active synthetic policy is not A149. Display only
  already accepted exploratory summary facts with explicit classification;
  do not reopen exploratory data/replay, outcomes beyond admitted summary
  evidence, or 2024+ holdout inputs. Existing adapter deliberately exposes
  UNADMITTED research signals and no order authority; do not promote that
  evidence or bypass decision/risk interlocks. Wire a complete disarmed GUI
  path with synthetic inputs: strategy selection, completed-session signal
  date, target/cash, account snapshot, buy/sell/hold rationale, rebalance
  preview, stale/unknown/missing-data blocks, persistent history and
  reconciliation. Reuse the existing desktop and application services.
  Prove a synthetic end-to-end workflow including no-change, cash, switch,
  risk rejection and restart/recovery. Make the GUI runnable by the owner
  using exact source-owned commands, no real effects. If already implemented,
  use existing code and verify rather than rewrite. Prepare the smallest
  source-owned actual input admission and A149 confirmation support only as
  needed, without reading sealed rows or changing the frozen contract.
  No mandate for a new broad historical strategy campaign. Owner documentary
  rights/retention and data custody still required; exact authenticated A147
  pre-2024 history is missing from PAR5 search and must not be silently
  replaced in the frozen A149 confirmation. If unavailable, report a precise
  separate design decision before opening any data. PAR6 daily composition
  may support separately reviewed future research; raw fills/actions/costs
  and provenance need qualification before real replay. Optional SPY
  dividend-reinvested exploratory policy, with same scored dates and costs,
  is not canonical SPTR outperformance or a prerequisite to disarmed GUI.

- B — Brokerage. Resolve exactly the two PAR6 blockers: bind a retained
  verified nonempty publication range to current exact source using the
  existing authenticated route/certification evidence mechanism and exact
  docs-descendant rules; and qualify an actually bounded Windows OAuth/MCP
  metadata lifecycle. PAR6 hosted static artifact 15455437586, run
  46582202505 attempt 1, is a reviewed example, not arbitrary authority for
  successor code. Reuse current source authority, official SDK, existing
  Windows factory and reviewed public implementations. Do not add generic
  connection frameworks, fake CI evidence, credential workarounds or claim
  a timeout terminates arbitrary synchronous work. Prefer existing bounded
  lifecycle or specifically justified isolation with proven cleanup and
  consumed attempt semantics. Fake-only tests. Preserve one session, 20
  list calls, 60-second total provider budget, 10-second per-list cap,
  zero retries, metadata-only dispatch and sanitized evidence. Return an
  exact separately reviewable one-shot invocation if ready; otherwise
  name the irreducible remaining blocker and alternative brokerage decision
  point. Do not spend indefinite checkpoints on the same connection issue.
  Real metadata, account reads and brokerage operations remain unauthorized.

### Remaining product sequence

PAR8: separately reviewed lawful data/input admission, actual read-only
brokerage account/positions/order scope and reconciliation, then complete
real-input recommendation/preview when an eligible strategy is admitted.
A149 exploratory evidence is not live authority. Its frozen confirmation
is [2024-01-01, 2027-01-01), requires full 2026 and exact pre-2024 history,
and cannot be opened early. Prepare source and GUI now; no early observation,
rule tuning or use of live signals from the sealed interval. A confirmation
pass itself is candidate-only; retain applicable post-confirmation
robustness/shadow and execution review. If owner wants a different strategy
or research protocol, separate pre-data design review; never silently change
A149. Manual portfolio/account inputs may support a disarmed preview where
properly scoped and not a holdout backdoor. Official SPTR remains canonical
comparison; exploratory SPY is optional. No claim of benchmark outperformance
from the retained A149 summary alone.

PAR9: supervised small-money pilot after applicable strategy, data, risk,
provider order-scope and real read-only reconciliation prerequisites pass.
One exact separately reviewed order lifecycle and recovery/reconciliation;
no unattended or blanket order authority. Automatic operation is a later
bounded expansion. If no eligible strategy or provider path, report blocker
rather than promote an unqualified result.

Defer SEC performance, Sharadar, company fundamentals, new AI-provider
integration, new broad strategy discovery, advanced optimizer work and CI
redesign from MVP critical path. No provider request, credential/OAuth,
account/order/broker, AI, scheduler, production, SEC reservation, PM1 arming,
Arch149 replay/holdout or retired campaign effects in PAR7. Reuse PAR5/PAR6
public references; only new substantial problems need new exact source/test/
license review. Product completion, not checkpoint count, is success.

## Historical transition — PM-PAR6 practical product enablement

Accepted executable source `b80fb61c8fd8d693a0d28f86a99bf4f3f8910f61` / tree
`8d21dde762c55c8f662edcac399bb7c01d926e46` is integrated. Feature FULL 46557840079
and develop 46567357018 succeeded on attempt 1, exact-feature reuse on
develop; no duplicate FULL. PAR5 and C1 red runs 46397122477 and 46525893685
remain immutable. C2 exact route admission and fixture portability are
accepted. Preserve the calibrated seven-lane model, historical C4 timings,
closed PM path ownership, and strict 300-second ceiling. No certification
redesign or new timing calibration is in scope. The public source review
rule in AI_DEVELOPMENT_WORKFLOW.md is mandatory.

Before new implementation, prove terminal docs-closeout acceptance and
fast-forward integration, exact local/live feature/develop HEAD/tree and
canonical origin, clean tracked/index state and all 17 untracked fingerprints.
Prior accepted operator manifest:
`F:\AI\temp\pm-par5-c2-integration-a3ac460a2c8d4c92aacee523f1befdbc\untracked-after.txt`.
Preserve canonical `F:\AI\ai-trading-bot` and persistent
`F:\AI\worktrees\ai-trading-bot-portfolio-manager-current`.

### PM-PAR6 frozen scope

Sol High coordinates up to three Luna Extra High agents with nonoverlapping
paths. Before new substantial custom work, compare existing code and exact
public implementation/test/licensing references. Reuse PAR5's reviewed
EdgarTools, MCP SDK, robinhood-for-agents, alpaca-py, LEAN and Qlib references;
review additional concrete implementations where needed. Do not execute or
install untrusted external code. No repeat general inventory or completed
synthetic desktop work.

- A — SEC: use accepted PAR5 timing evidence (41.930 s median combined
  post-intent, approximately 12.5 s per warm PROSPECTIVE_DEVELOP evaluation).
  Profile actual evaluator internals with bounded fresh-process fake-only
  measurements at the new exact source. First eliminate demonstrably
  redundant work within a single authority evaluation boundary using
  existing evaluation-session machinery where safe. Preserve every fresh
  post-intent authority boundary, exact source/ref/worktree and input
  closure, authorization/consumption/revocation, request identity, deadlines
  and fail-closed invalidation. No cross-boundary stale cache or production
  C4 issuer/fence substitution. Test source/ref/input drift and negative
  cases; compare baseline and candidate under the same frozen measurement
  schedule, report all samples and honest remaining NO-GO. Keep 30/10/10,
  two GETs, zero retry; no real SEC attempt or numerical contract change.
- B — Brokerage: review the actual existing Windows OAuth factory and MCP
  transport versus the reviewed public SDK. Implement the smallest safe
  bounded metadata-only invocation composition, including the synchronous
  factory deadline limitation. Do not pretend an asyncio timeout or a
  timed-out thread stops synchronous work. Prefer an existing cooperative
  bounded factory/transport if provable; if isolation is necessary, review
  exact child lifecycle, cleanup, credentials boundary and consumed attempt
  custody before implementation. Keep one session, 20 list calls, 60-second
  session/list limit and 10-second per-call limit, no account/order dispatch,
  no retry. Fake-only tests including timeout, late completion, cancellation,
  source drift and ambiguous custody. Return exact separately reviewable
  invocation and any remaining blocker. No real OAuth, credentials or
  provider metadata observation; schema facts cannot prove account-wide
  coverage.
- C — Historical research: do not re-search the quarantined Arch147 artifact.
  Use the PAR5 replacement daily plan (SPY, QQQ, IWM, EFA, EEM, TLT, GLD, PDBC;
  2016–2023 OPEN only, 2016 warmup, 2,012 XNYS sessions per symbol/basis,
  16 bars GETs maximum, zero retries). Prepare the minimal source-owned
  bounded daily acquisition composition using the existing one-attempt
  Alpaca transport and strict parser/custody framework, with fake-only
  request/coverage/adjustment/negative tests. No real requests. Keep rights,
  version/availability and distribution-aware NAV/action custody prerequisites
  explicit; bars alone do not qualify total return. If feasible without
  speculative infrastructure, freeze one exact synthetic signal-to-target
  policy and prove a typed binding into the existing shared multi-asset
  replay/optimizer path, following LEAN/Qlib patterns. Do not invent a new
  simulator, reopen G1/retired campaigns, evaluate historical candidates or
  treat synthetic results as profitability. If concrete binding cannot be
  safely frozen, return the smallest exact unresolved dependency.
  Owner documentary gate proceeds independently: nonsecret applicable
  Alpaca product/terms, SIP availability and retention/reuse rights, listing
  coverage, corporate-action package and benchmark entitlement. Canonical
  benchmark remains official SPTR USD gross daily closes, 2015-12-31 baseline
  through 2023-12-29. If unavailable or economically impractical, present a
  separate exploratory dividend-reinvested SPY comparison policy (same
  scored dates, explicit fees/distributions/limitations), not canonical
  outperformance and not an implicit permission to evaluate. No vendor
  purchase/contact, subscription change, data request or sealed data access.

Use explicit F:\AI\worktrees paths; Sol coordinates/reviews only. Freeze
exact ownership and all fixture/infrastructure paths, audit route eligibility
before implementation, and use one designated Luna for reviewed
history-preserving consolidation, exact push-range ACTIVE / PM composite /
full proof, canonical FEATURE + PROSPECTIVE_DEVELOP admission, one ordinary
feature push and mapped terminal CI. Focused tests only; no local FULL,
routine owner ZIP or develop integration by Codex. Preserve the frozen
startup, source/registry and correction/STOP rules. No real provider/AI,
credential/OAuth, account/order, broker, SEC reservation, scheduler,
production, PM1 arming, Arch149 or final-holdout effects. Return actual
results, not another general plan; distinguish unresolved documentary
dependencies and exact next protected operation from implementation.

## Historical transition — PM-PAR4 blocked; concrete data enablement

Accepted executable baseline `49a4a2a585f1043abf252f35fba8f94cd5fe100e`
/ tree `311e39209fab873282e66f5736aa76d6d8923ca4` is unchanged.
PAR4 feature `f952d96888465ac55815fdef166c60ca98cea465` / tree
`3f7af99c01badcf2c84f57f74b0d8ee8a2d8224f` passed docs-only run 46377811327 attempt 1.
The three workstreams produced blocked qualification records, not a strategy
campaign. The corrected blocked preregistration UUID5 is
`521fa3b7-05de-5285-a9cb-42565198acfe`; its Arch150 custody reference
matches the accepted validation ledger. No candidates generated or evaluated;
survivor count undetermined. The original feature remains historical evidence.

Before local work, independently establish terminal acceptance and exact
fast-forward integration of this docs closeout, both local/remote identities,
clean tracked/index state, and all 17 canonical untracked fingerprints.
Preserve `F:\AI\ai-trading-bot` and the persistent feature worktree
`F:\AI\worktrees\ai-trading-bot-portfolio-manager-current`.
The previous operator manifest is
`F:\AI\temp\pm-par3-c1-closeout-integration-bd82cd208a90478389b092102f5cf481\untracked-after.txt`.

### Next actionable scope

- Owner/documentary data gate: obtain applicable existing Alpaca account/product
  terms and retention/reuse evidence for personal private offline research;
  do not assume a new bespoke license is needed if existing terms demonstrably
  cover the intended use. No secrets or credential access. Bind an exact
  eligible OPEN daily eight-ETF artifact to authenticated manifest and custody
  records, or classify artifact unavailable and prepare a finite new daily
  acquisition plan. Keep the manifestless candidate excluded; do not access
  Arch149, final holdout, or prior consumed outcomes. A148/A150 sparse
  intraday datasets do not satisfy the frozen daily scope.
- Benchmark: obtain documentary availability/rights/price information for
  exact official SPTR USD gross total-return daily closes, 2015-12-31 baseline
  through 2023-12-29, from existing entitled access, a lawful licensed
  distributor or S&P DJI directly. Public product descriptions alone are not
  account-specific permission. No purchase, subscription, provider data
  request or vendor contact by agents without separately reviewed authority.
  If unaffordable/unavailable, return a separate design decision for any
  explicitly labeled research proxy; it cannot qualify canonical outperformance.
- Research: keep evaluation closed until exact admitted OPEN data and benchmark
  and a versioned executable policy are reviewed. Choose a genuinely compatible
  existing multi-asset optimizer strategy family or prove the minimal required
  G1/portfolio binding; do not equate independent single-symbol accounts to
  a shared portfolio. Resolve warmup, execution-price basis, costs, cash/risk,
  dividend accounting, fold/selection and stability policies before outcomes.
- Independent residual source work may be proposed separately: one bounded
  fresh-process SEC evaluator timing diagnostic with deterministic fake
  transport/reference paths and per-stage timing, preserving 30/10/10,
  two GETs and no retries; fake timing cannot qualify real network latency.
  No SEC reservation or runtime bound change. Brokerage: prepare a source-only
  metadata-only observer with zero read dispatch surface, durable one-shot
  custody, up to 20 tools/list pages and explicit terminal unknowns; a live
  metadata session requires separate reviewed authority and does not prove
  provider completeness. No existing PM2A account-reading invocation.
  Do not delay owner documentary work on either residual source task.

No protected provider, credential/OAuth, account, real AI, brokerage, production
or scheduler effect is authorized; PM1 disarmed, SEC NO-GO, Sharadar unqualified,
Arch149 sealed. Reuse existing infrastructure; do not start another general
three-agent inventory simply to restate blocked prerequisites.

## Historical transition — PM-PAR4 qualified data and strategy activation

Accepted executable foundation: `49a4a2a585f1043abf252f35fba8f94cd5fe100e` / tree
`311e39209fab873282e66f5736aa76d6d8923ca4`. Feature FULL 46364709298 and develop
46367232019 are terminal SUCCESS, attempt 1; exact feature certification
reuse passed. Original PAR3 46344272715 is preserved. C1 resolved stale
retained reconciliation display; the durable fake account runtime is accepted
but remains synthetic and disarmed. Verify the docs-only closeout and exact
live refs before starting. Preserve canonical checkout
`F:\AI\ai-trading-bot`, persistent feature worktree
`F:\AI\worktrees\ai-trading-bot-portfolio-manager-current` and all 17
canonical untracked fingerprints, recorded in
`F:\AI\temp\pm-par3-c1-integration-c3a777cafcf34a5fa8610985ae1cef62\untracked-after.txt`.

### PAR4 scope freeze

Sol High coordinates; at most three Luna Extra High workstreams own bounded
implementation and focused verification. Reuse PAR1/PAR2/PAR3 foundations.
Do not repeat completed synthetic desktop work. Distinguish actual research
results, design, qualification plans and protected acquisition.

- A — Data: inventory prior qualified datasets and custody (including A147
  daily ETF, A148 sparse requalification, A150 D1R successor custody and
  A146 partitions), verify eligibility, allowed reuse, partition, source
  provenance, adjustments, costs inputs and benchmark coverage from metadata
  before accessing eligible content. Do not reopen retired campaigns or
  inspect Arch149/final holdout. Quarantine the previously previewed
  manifestless dataset; no additional content access. Select and justify a
  lawful S&P 500 TOTAL_RETURN source with exact comparison calendar and
  return convention; do not substitute SPY price return. Prepare concrete
  Alpaca entitlement/retention prerequisites and bounded qualification
  from PAR3's plan; do not execute requests. Compare simpler bounded SEC
  acquisition timing/separate prequalification with full C4. Preserve
  exact source/authorization/revocation, immediate pre-dispatch authority,
  durable attempt and request identity, no unauthorized retry, two GET cap,
  coherent invalidation and fail-closed deadline. The existing 30-second
  shared deadline, 10-second socket bound and <=10-second combined
  post-intent authority target remain binding unless independently
  superseded. The 25.830-second result remains NO-GO. Do not implement
  production C4 authority substitution or change numerical bounds without
  a separate reviewed decision; no SEC reservation or network access.
- B — Strategy: use existing discovery/candidate/backtest/optimizer framework,
  not a new manual-rule-only engine. Coordinate eligible admitted inputs
  with A; freeze universe, candidate policy, train/validation/holdout
  boundaries, costs/slippage/turnover, drawdown and benchmark comparison
  before research. Use fixed ex ante ETF universe where appropriate;
  financial data is not a prerequisite for eligible ETF research.
  Execute actual eligible offline historical candidate evaluation where
  provenance and benchmark are sufficient. Report reproducible evidence,
  rejection and survivor counts only from executed evaluations. Do not
  access sealed final holdout/Arch149, invent data, reopen retired campaigns
  or claim outperformance from synthetic simulations. If blocked, report
  exact missing dependency and prepare the smallest next reviewed operation.
- C — Brokerage: reuse PM2A and existing reconciliation/runtime contracts.
  Resolve account-wide order visibility limitations of the existing agentic
  seven-day query, account identity and multiple-account ambiguity; prepare
  exact bounded read-only synchronization qualification, prerequisites,
  negative tests and fail-closed evidence. No real account read, credentials,
  OAuth, review/place/cancel, scheduler or production authority. Do not use
  intraday proof as portfolio-manager authority.

Prioritize eligible historical research in parallel with data qualification
preparation. Distinct owners and nonoverlapping paths, reviewed exact
history-preserving consolidation, one combined clean candidate and ordinary
feature push, canonical FEATURE + PROSPECTIVE_DEVELOP admission, mapped
terminal CI owned by the implementing Luna; no duplicate local FULL or
routine owner ZIP. ChatGPT independently accepts source and integration.
Sol coordinates/reviews only, no repository mutation or tests. Follow
AGENTS and workflow, including exact startup/remote/index/worktree proofs,
fresh external evidence and focused tests. Protected effects require their
own exact reviewed bounds. No provider requests, real AI, SEC attempt,
credential/OAuth, real brokerage/account, production/scheduler, Arch149
or sealed holdout effects are authorized here.

## Historical transition — PM-PAR3 operational qualification

The accepted executable baseline is `838a6d3c5c1881d34d386eeba3100b73ce83709b` / tree
`7d664fdfe10d57678bd42594fa4d2a5e7f6e8168`. Feature run `46326081060` and
develop run `46328831832` passed on attempt 1; develop reused the exact
feature certification with stable identity. Verify the integrated docs-only
closeout and exact live refs before starting PAR3. Preserve the canonical
checkout `F:\AI\ai-trading-bot`, persistent feature worktree
`F:\AI\worktrees\ai-trading-bot-portfolio-manager-current` and all 17
untracked artifacts. Integration fingerprint evidence is retained at
`F:\AI\temp\pm-par2-c2-integration-bfd915d29d0c4e80b974d37e2a6a39c9`.

Use Sol High coordination and up to three Luna Extra High agents. Reuse the
certified PAR1/PAR2 implementations; assign only residual work:

- Data: SEC filing selection, extraction, offline normalization, evidence
  ingestion, market-data adapters and PM2C integration already exist.
  Complete the concrete C4 evaluator input closure and owner-controlled
  trust/invalidation design using isolated fake-only prototype
  `1172bd0d88ccff99145c9ae4eb83aa9ebcedcc79`. Production authority
  substitution requires separate acceptance. Prepare bounded real SEC and
  Alpaca qualification, including session/correction and corporate-action
  semantics and adjusted series. Connect qualified data only after
  qualification. Preserve the 30-second SEC budget, two-request cap and
  combined post-intent authority target of at most 10 seconds; the recorded
  25.830-second diagnostic remains NO-GO.
- Strategy: use existing eligible, provenance-qualified historical datasets
  and existing AI discovery, candidate lifecycle, backtest and optimizer.
  Complete campaign evaluation with costs, slippage, turnover, drawdown and
  S&P 500 total-return comparison. Preserve train/validation/holdout
  boundaries and sealed Arch149. Do not invent missing historical data or
  evidence. Eligible offline work need not wait for SEC.
- Account/runtime: extend the existing fake reconciliation and desktop
  composition with durable restart recovery, account synchronization
  qualification preparation and operational monitoring. Preserve identity,
  order visibility, idempotency and disarmed execution constraints.

Prepare independent source-only and eligible offline work in parallel.
No provider requests, credential/OAuth access, real account reads, real AI
calls, SEC reservations, broker review/place/cancel, production scheduler
mutations or Arch149 access are authorized by this scope freeze. Protected
qualification/production steps require separately reviewed exact bounds.
Use canonical admission, ordinary combined feature publication and terminal
GitHub review; do not require routine owner review uploads or duplicate FULL.

## Historical handoff — PM-PAR2-C2 refresh concurrency correction

The required corrective parent is the exact published feature HEAD
`86e098e490c9ef42c57ec4c0baed6e0c3be0dfce` / tree
`0a5cd1b198eb6c6bbd07bf04129e1e092ef68b48`. Its mapped campaign run
`46320263699`, attempt 1, is terminal FAILURE and immutable: source-static
passed; active tests had 1,617 passes and one failure; all seven FULL lanes
passed; aggregate source-gates failed. The sole failure was
`tests/portfolio_manager/test_application_service.py::test_same_holdings_refresh_revision_retries_stale_research`.
It was executed successfully in prior focused and admission evidence, so the
failure is not an admission-selection omission. Preserve source-static artifact
`15333148387` and active-tests artifact `15333583199`; do not retry unchanged CI.

The fixture released its old blocked evaluation without first proving that the
monitor published the newer snapshot, and signaled source observation before
returning it. Therefore a legitimate old-result commit could race ahead of
publication. The fixture also placed its observation after the fixed decision
clock. C2 uses controlled events and condition-based snapshot publication
proof, chronologically valid clocks, and explicit generation/revision checks.
Both application-service concurrency regressions are deterministic; the
campaign-simulation test now exercises the actual integrated pipeline/service
and proves stale completion rejection, refreshed evidence binding, disarmed
preview and one durable result. This changes tests and current workflow/status
guidance only; no protected execution or portfolio policy contract changed.

Focused results for the C2 candidate: all three concurrency regressions passed across five separate
fresh-process repetitions; the affected application-service,
campaign-simulation and desktop-window modules passed 33 tests. Targeted Ruff
and `git diff --check` passed. Fresh JUnit and pytest roots are retained under
`F:\AI\temp`. The planned exact-candidate canonical admission must prove
FEATURE and PROSPECTIVE_DEVELOP, stable source identity and the campaign
ACTIVE/`full` route with PM1+B1+PAR2 authority and actual test execution. If it
passes, make the one authorized ordinary feature push and follow mapped GitHub
CI to terminal. No local FULL, develop integration, routine manual review ZIP
or owner upload is required; exact GitHub source and terminal evidence are the
review surface. Develop remains at
`dc208174043723ca2d3f0bef2b3566a92b18c28b` / tree
`ca02a5a33a70e91b2b41b2c57fdc48e607b96620`; C4 remains outside candidate
ancestry. PM1 stays disarmed, PM2A real reads unauthorized, SEC acquisition
NO-GO, Sharadar unqualified and Arch149 sealed.

## Historical handoff — PM-PAR2-C1 combined correction

The current foundation is the accepted B1-A integration. Coordinator evidence
independently verified the live feature/develop references and terminal-green
runs `46243267801` and `46245501577`, including exact-feature certification
reuse. Preserve all B1-A failures, pins, and the real-acquisition NO-GO below;
this handoff grants no SEC, provider, credential, account, broker, scheduler,
AI-effect, or live-trading authority.

The combined PAR2-C1 correction starts from the original local PAR2 candidate
`f91cc96ee33b0e7661fd9663126d4ee5ea5a346a` / tree
`07f6542ba39d0ec4653c852512f56c330064354c` on the persistent feature
worktree. The prior PAR2 review evidence is unchanged: 688 focused tests
passed, admission passed 3,276 tests with one skipped and zero failures/errors,
and the original source topology and artifact fingerprints remain preserved.
Those predecessor counts do not certify the C1 candidate.

The review's three bounded correction groups were: A, campaign fixture
provenance and accepted-allocation gating; B, fake reconciliation replay and
distinct per-leg provider identities; and C, composite checkpoint source-
coverage and routing verification. These formed the published C1 candidate;
its terminal run and the current C2 correction are recorded at the top of this
handoff.

The authorized PAR1 manifest is exact and ordered as follows; the coordinator
verified its exact 16-path union and 17 canonical artifact fingerprints
separately:

| Workstream | Original tip |
| --- | --- |
| SEC | `1b17471cf3add2087da09124477545efa423ceed` |
| market | `a393d882760fa95ba0382d6fb69a85ac6eccb64d` |
| research | `67fbef3e8a136695102459872bc3cd0d376a454e` |
| AI | `5fb0b41e96a1358a7f9f1f650d873aa3ac29c756` |
| brokerage | `391d72e123b07dcb3f2735e52e7de51e3a27daa3` |
| desktop | `b3f27f18af7a4082b8f649bab1d249c0a2678db7` |

The local octopus merge was `e83855d402eb23f84cf5f278a58838150eb5de16`,
with base first and the six parents above. PM-PAR2-C1 was locally composed and
then published; its mapped run result and the current C2 correction are
recorded at the top of this handoff. The campaign remains offline
and byte-preserving: typed SEC/market facts carry source digests and witnesses,
research is snapshot-bound, allocation/risk/preview use deterministic existing
interfaces, and desktop output remains synthetic/disarmed. Fake structured AI
and fake reconciliation/replay are test seams, not provider or broker access.

Evidence status:

- Original PAR2 local evidence remains unchanged: 688 focused tests
  passed; admission passed 3,276 tests with one skipped and zero
  failures/errors.
- The published C1 campaign run `46320263699` had successful source-static and
  seven FULL lanes but failed one active concurrency test; details and the
  corrective focused results are recorded in the current handoff above.
- Happy-path facts: revenue `100`, net income `12`, SPY `500 -> 520`, account-
  bound NAV `10000 -> 10500` over the matched XNYS sessions, benchmark `100 ->
  103`, portfolio `5e-2`, benchmark `3e-2`, excess `2e-2`, deterministic SPY
  target `2.5` units from observed `3.25`, and fake reconciliation
  `CONFIRMED` with replay `REPLAY`.
- External JUnit: retained in local `F:\AI\temp` custody. Routine owner
  transfer of a review bundle is not required.

At the time of this historical C1 handoff, combined admission and certification
were still expected. The terminal result and current C2 action are recorded at
the top. Real provider/SEC and market access, independently qualified
strategy/AI behavior, and real broker reconciliation/effects remain blocked.
C4 remains a separate fake-only design/reference and is not part of PAR2-C1.
Routine source review uses the exact GitHub commit and mapped terminal CI
evidence, without manual archive transfer.

## Historical B1-A evidence — PM2D-B1-A-C3-C1-C3 SEC response timeout classification

The active feature worktree is
`F:\AI\worktrees\ai-trading-bot-portfolio-manager-current` on
`feature/robinhood-portfolio-manager-current`. C3-C1-C3 is the corrective
child of `45188bfdca123dfff720baf43df8d3cb24748f03` / tree
`92ba075cf77de5946ce99363bc286e48eb11edb8`. Its parent's mapped run
`46240417707`, attempt 1, is terminal FAILURE. The source-static and seven
FULL lanes passed, while the active test bundle and source-gates failed.
The [B1-A validation record](validation/arch152-pm2d-b1-a-practical-operational-financial-acquisition.md)
records the four published predecessors and all three prior runs.

For this candidate, require FEATURE and PROSPECTIVE_DEVELOP on the stable
exact HEAD/tree, the verified FEATURE publication range, and all seven B1
modules in the mapped FULL route. The hosted active tests, seven broad lanes,
and source-gates must succeed before independent review.

The 25.830-second post-intent measurement leaves 4.170 seconds of the shared
budget. Real acquisition remains NO-GO. PM1 remains disarmed, PM2A real reads
remain unauthorized, and Arch149 remains sealed.

### Prior checkpoint — PM2D-B1-A-C3-C1-C1 hosted-environment fixture correction

Published C3-C1 is HEAD `009ff65e22f23e2d74c96bf1c068a6a54a2bb89c` / tree
`5cfc58c1d626bdc43cb56042dd1345d351e77b7c`, a direct child of C3 HEAD
`b4d5b6bb73f5cb369d99b535d16eabc1d57a8a97` / tree
`3e8591ca85f31cd8a0628a1360397c5e3a7e9411`. C3 reuses exact-source authority
work across one FEATURE/PROSPECTIVE_DEVELOP session and bounded AST/Git-object
data. C3-C1 adds current-source publication-range routing for the existing
shared B1 branch while retaining the integrated-develop guard, authority sets,
mapped FULL ownership, and acquisition limits.

Direct no-effect local timings on the C2 Git identity with C3 working-tree
changes were 21.946s cold and 12.957s warm, with zero authority failures and
unchanged Git HEAD/tree/branch/porcelain (the worktree remained dirty). The
warm components were 4.446s shared current authority,
0.766s FEATURE, and 7.744s PROSPECTIVE_DEVELOP; the cold components were
4.808s, 0.773s, and 16.357s. Each pair evaluated the shared current authority
once and used 95 distinct checkpoint callback results, including reuse of the
FEATURE-selected B1 callback in PROSPECTIVE_DEVELOP. The 140 cached AST matches
are invocation-local. The pair timings miss the 10-second target. The actual
acquisition timer starts after attempt reservation and contains two post-intent
source checks. A three-pair no-effect run modeled one cold pre-timer warmup
followed by both warmed checks: 22.025s, then 12.962s and 12.868s (25.830s
combined). Only 4.170s remains before remote-reference checks, SEC transport,
parsing, and custody; the direct measurement omitted remote-reference checks.
The combined post-intent workload misses the 10-second target by 15.830s. Real
acquisition readiness remains NO-GO.

C3-C1 local FEATURE selection now binds the live remote feature base to the
exact clean candidate. Hosted B1 push selection uses the validated event
`before..after` range bound to the event commit, checkout HEAD/tree and exact
run identity. The existing source-static classification report carries that
range, and post-publication develop/distributed reuse verifies its exact
source-static artifact and recomputes the immutable object range. This is a
production authority/workflow route correction; it does not change SEC
authorization, attempt/intent behavior, transport, timers, or effect grants.

The first C3 prepublication admission is preserved as FAILURE at
`F:\AI\worktrees\arch152-pm2d-b1-a-c3-admission-retry-03e6270a9ae64645a0d15cd3adf0ab59\arch132-r3n-prepublication-admission\source-gate-20261129T032701.074561Z\report.json`;
its FEATURE and PROSPECTIVE_DEVELOP authorities passed with stable source
identity, but 14 selected tests failed on stale admission fakes and Git-state
fixtures. C3-C1 updates those fixtures and explicitly tests that one session is
shared within each context pair and discarded between invocations. The earlier
fixture-only verification passed 708 tests; expanded routing verification now
passes the three original coverage modules (648 passed), the focused hosted
route/projection cases (6 passed), and the source-static artifact matrix (36
passed), plus four corrupt-archive rejection cases. The additional
source-authority, develop-reuse and SEC module run passed 214 tests; after the
final lazy-import adjustment, SEC/native route and pin confirmations passed
107 tests and SEC document acquisition passed 52 tests. These counts overlap.
Ruff check, Ruff format check and diff check pass. The C3 performance
implementation and its 25.830-second post-intent result are unchanged, so real
acquisition remains NO-GO. Published C3-C1 is HEAD
`009ff65e22f23e2d74c96bf1c068a6a54a2bb89c` / tree
`5cfc58c1d626bdc43cb56042dd1345d351e77b7c`; its prepublication
FEATURE/PROSPECTIVE_DEVELOP admission passed 3,106 tests with one skipped.
Mapped FULL run `46233606093`, attempt 1, is terminal FAILURE and preserved:
source-static passed and selected B1; active-tests failed 11/1,429, all in
`test_ci.py`; broad-6 recorded the same 11 failures (1,817 passed, one skipped,
258.832s), while the other six lanes succeeded. Generic fake-push and
classification tests inherited GitHub Actions' B1 `GITHUB_REF_NAME` and took
the hosted route against temporary repositories. Local admission omitted that
environment, so ChatGPT classified the gap as `PREPUBLICATION_COVERAGE_DEFECT`.

C3-C1-C1 clears inherited `GITHUB_REF_NAME` in each `test_ci.py` case and
retains explicit branch setup in the hosted B1 route regression. It is a
test-fixture correction only; no production route or SEC/effect contract
changes. Its published HEAD `3ccc2a5b973db9afc374f1acb72d09d01b8ff30b` passed
mapped run `46235538650`, but that exact four-path event range resolved
PM1/FULL and selected zero B1-specific active modules. It does not establish
B1 route acceptance. C3-C1's red run remains immutable; C3-C1-C2 proves its own
range selects B1/FULL with all seven modules. No develop integration or real
SEC acquisition is authorized.

Publication requires clean-candidate FEATURE and PROSPECTIVE_DEVELOP admission
and the existing mapped B1 FULL gate; their exact identities are reported in
the implementation handoff because a source commit cannot contain its own
terminal results. ChatGPT retains exact-source acceptance. Do not integrate
develop. The next design proposal is independent source qualification plus
runtime revalidation. It is not implemented or accepted and requires separate
design acceptance. No SEC/Apple/Sharadar request, attempt
reservation, account read, AI call, brokerage effect, scheduler mutation, or
sealed Arch149 access occurred.

### Historical baseline — PM2D-B1-A-C2 accepted correction; acquisition remains held

Integrated B1-N remains HEAD 89ea13bd32bca897cb0553d2457f66d17be543a0 / tree
892879f85b15956b5630eba145f0f7c26b2583e1. Develop acceptance run 46139221971,
attempt 1, passed with `DEVELOP_CERTIFICATION_REUSE=True
REASON=exact_feature_certification`; no tests or certification were repeated on
develop. The feature branch and worktree remain
feature/robinhood-portfolio-manager-current and
F:\AI\worktrees\ai-trading-bot-portfolio-manager-current.

C1 is accepted at HEAD 17ee3388d109bb68d474f18bc2e3158fdb8734a4 / tree
2caf59d1756029e2229fa9de0e8881deec7b1d92. Its mapped FULL run
46188194247, attempt 1, completed SUCCESS on all seven broad lanes. It fixed
the hosted checkout fixture, added explicit unexpected-worktree rejection,
and corrected B1-owned test selection in the existing prepublication route.
The original B1-A parent c76b5898625b3dacc3845bee75c25cad065f42fb and failed
run 46172679185 remain preserved.

Separate exact-source review found the manual HTTP reader performs another
socket timeout operation after a complete Content-Length read has closed the
response stream. Python 3.14.3 reproduced the lifecycle with an isolated
socket pair. Review also found that the index parser expected synthetic
standalone CIK/Form label-value divs, while a public SEC-shaped fixture uses a
filing-header `formName` and a `companyName` filer identity containing the CIK.
C2 is published as HEAD 82a6bb64973c2b48475365eabbf069bad3bed98c / tree
2b1cffc7fc2c225354229943b4a8ac586cdbae60, directly descending from C1
17ee3388d109bb68d474f18bc2e3158fdb8734a4. The shared bounded reader uses
standard-library HTTPResponse fixtures over local socket pairs, and the index
parser reads the explicit filing-header/filer-identity structures while
rejecting missing, mismatched, duplicated and conflicting metadata.

Feature run 46198325718, attempt 1, is terminal SUCCESS: source-static,
active-tests, source-gates and broad-1 through broad-7 all passed. Exact-source
admission passed FEATURE and PROSPECTIVE_DEVELOP with IDENTITY_STABLE=True;
JUnit evidence records 3,023 passed and one skipped, including all 11 new
response lifecycle regressions and the index regressions. The focused run
passed 147 tests; whole-repository Ruff check/format and diff check passed. No
local FULL ran.

The public structure reference is the pinned
[fixture](https://github.com/fairquery/edgar-company-facts-filings/blob/8b0b979dada1885881e6028e47d58a715d2c0e52/mcp/scripts/smoke-test.mjs)
and [parser](https://github.com/fairquery/edgar-company-facts-filings/blob/8b0b979dada1885881e6028e47d58a715d2c0e52/mcp/src/filing-index.ts).
The exact Apple index page and instance XML were not retrieved; parser
compatibility with those exact bytes is not claimed. No SEC acquisition or
provider access occurred.

The separate no-effect source-authority diagnostic passed both current source
contexts in 155.128 seconds and 135.354 seconds. It used feature-source mode
because this branch is not integrated into `develop`; the actual integrated-
develop authority condition remains closed. Those two checks alone exceed the
fixed 30-second shared budget by 260.482 seconds, before provider-operation
time. At the C2 handoff, B1-A real acquisition readiness remained withheld
pending a separate review to bring source-authority evaluation within the
frozen budget. The C3 timing result above supersedes that review as the current
next step; readiness remains withheld.

The two-request route, 1,000,000/5,000,000-byte response limits, 6,000,000-byte
aggregate limit, 10-second socket timeout cap, shared 30-second elapsed budget,
no-retry policy, receipt-time accounting, custody semantics and manual real
entrypoint authorization are unchanged. PM1 remains disarmed, PM2A account
reads remain unauthorized, Sharadar remains unqualified, and Arch149 remains
sealed. The proposed Apple plan remains unexecuted and unauthorized.

See the [B1-A architecture](architecture/152-pm2d-b1-a-practical-operational-financial-acquisition.md)
and [validation record](validation/arch152-pm2d-b1-a-practical-operational-financial-acquisition.md),
with B1-N detail in the [predecessor architecture](architecture/152-pm2d-b1-n-reusable-sec-financial-statement-ingestion.md)
and [validation record](validation/arch152-pm2d-b1-n-reusable-sec-financial-statement-ingestion.md).

**Superseded C2 next-step instruction:** perform a no-effect source-authority
design/performance review. C3 has now measured ordinary optimizations and
missed the target. Real acquisition, the Apple plan, integration, and provider
access remain closed; any qualification/runtime-revalidation design needs
separate acceptance before implementation.

### Historical predecessor — PM2D-B1-R-C1-C2 SEC response accounting

The accepted PM2D-B1-C1 parent is HEAD
`3c9aa6c1dad6db5417bc3622a671906c13731afc` / tree
`82cd1c2a151ed332e0c898476ddd1686b7ef5729`. Feature mapped FULL run
`46114211575` and develop acceptance run `46115517155` are terminal SUCCESS;
develop used `exact_feature_certification`. The persistent feature branch is
`feature/robinhood-portfolio-manager-current`, worktree
`F:\AI\worktrees\ai-trading-bot-portfolio-manager-current`, origin
`https://github.com/callmedraken/ai-trading-bot.git`. Canonical develop remains
at the parent identity and retains all 17 pre-existing untracked artifacts.

B1-R was published at HEAD `91aa3119ed4f594f624b14e989982ec5cc496594` / tree
`1fb4cb0a917ee1c80b89b84c5278fde6dea27c4d`; feature FULL run `46123188954`,
attempt 1, was terminal SUCCESS. C1 preserves that parent and corrects the SEC
complete-submission filename, exact embedded-document identity, production
store and attempt boundary, evidence-backed authorization rechecks, and
bounded-time claims. The seven-lane FULL topology is unchanged.

C1 HEAD `edbf2df90791d735de6a3f409f7ce0d2de7cd056` / tree
`757e6383c73f4757d319f3f861a5af2b793149b2` passed feature FULL run
`46128814136`, attempt 1, including all seven broad lanes. C2 adds partial
socket-read byte accounting on timeout. It records yielded bytes in
`response_bytes_received`, leaves `response_bytes` at zero until complete raw
response custody succeeds, and performs no retry.

The SEC operational path is classified
`SEC_OPERATIONAL_FIRST_OBSERVED_PATH_READY_PENDING_EXACT_SUBJECT_AND_REVIEW`.
It can supply a first-observed operational fact only after an independent
issuer-to-security/share-class mapping and exact annual accession/document
are selected. Its `available_at` and `observed_at` must be no earlier than
trusted local receipt; an operational snapshot cutoff must be at or after
receipt. Historical reconstruction remains
`SEC_HISTORICAL_RECONSTRUCTION_BLOCKED`: SEC does not prove first-public
availability of an exact filing version, and CIK does not prove PM2C security
identity. Feed and Oldloads are potential later historical witness research,
not admitted sources. Sharadar remains
`SHARADAR_VERSION_OR_ENTITLEMENT_UNQUALIFIED`: public SF1 ARY/ARQ documentation
does not establish immutable prior-version retrieval or exact vendor
availability, and project entitlement/retention rights remain unresolved. No
SEC filing or Sharadar fact was requested; no provider subscription, login,
credential, endpoint, or account was accessed.

The parser and synthetic transport harness are in a module separate from the
real HTTPS transport and manual observation entrypoint. Production accepts
actual prepublication admission and separate effect-authorization record
paths, preserves their exact bytes, enforces the fixed create-once SEC file
store and canonical attempt, and rechecks source and authorization immediately
before one request. The request targets one original annual 10-K's named
`EX-101.INS` member: one GET, 10 MB response, 200 filing members, 100,000 XML
elements, 10,000 target-concept facts, 10-second blocking socket operations,
30-second elapsed budget, and no retry. The real issuer/security, CIK,
accession, fiscal context, and concept are not yet selected, so the plan is
not executable. A successful synthetic parse creates no PM2C `SourceFact`.
B1's existing fake-provider type restriction remains unchanged.

See [Architecture 152-PM2D-B1-R](architecture/152-pm2d-b1-r-real-fundamental-observation-readiness.md),
its [validation record](validation/arch152-pm2d-b1-r-real-fundamental-observation-readiness.md),
the accepted [B1 source contract](architecture/152-pm2d-b1-sec-sharadar-bounded-qualification-source.md),
and the [PM2D-A source assessment](architecture/152-pm2d-data-source-capability-and-provenance-qualification.md).

PM1 remains disarmed and preview-only; PM2A real account reads remain
unauthorized; Arch149 remains sealed. **Next step:** ChatGPT independently
reviews the exact C1 corrective diff, successful FEATURE and
PROSPECTIVE_DEVELOP admission, terminal mapped feature FULL evidence, and
zero-effect ledger. No develop integration or real observation is part of
this transition. The future operational observation gate requires exact real
subject and annual accession selection, independent issuer-to-security
mapping, final accepted source and current admission, and separate
short-lived effect authorization. Return the published HEAD/tree, exact
staged/published paths, admission evidence root, terminal workflow run
ID/attempt and seven lane results, focused checks, and all effect counters. No
local FULL should be run for this mapped checkpoint.

### Historical PM2B design checkpoint

PM2B remains the design authority for catalog families, point-in-time
semantics, provenance, availability, and AI/optimizer firewalls. It was
design-only and introduced no Python, tests, dependencies, provider, real
data, AI request, or execution path. Its records are retained as historical
predecessor design evidence rather than PM2C publication or acceptance.

### Historical PM1/PM2A checkpoint chronology

Architecture 152-PM1 is **SOURCE/CERTIFICATION ACCEPTED and FAST-FORWARD
INTEGRATED** at HEAD `0fc38b187169ce2322bca108751b4c05fe4078c0` / tree
`17426689d0eb381491654bb03caa28e0b29899ea`, direct parent
`e578a7ff0e128a1f9895a9df82296f73f550e9c5`. Feature source-gate run
`45954491120`, attempt 1, is terminal SUCCESS with source-static,
active-tests and all seven canonical FULL lanes green: 18,614 passed, 10
skipped, zero failures/errors, slowest lane broad-1 at 292.368 seconds under the
unchanged 300-second ceiling. No local FULL was run.

Develop source-gate run `45956617137`, attempt 1, is terminal SUCCESS at the
same source and reports
`DEVELOP_CERTIFICATION_REUSE=True REASON=exact_feature_certification`.
Active-tests, full-tests, certification-tests and certification-full were
skipped, so no duplicate FULL ran. PM1's source, certification and integration
gates are closed.

The implementation remains synthetic/disarmed. Account fingerprint and durable
history are isolated from the intraday product; deterministic risk evaluation
is independent of recommendations; plans are preview-only and cannot dispatch.
A narrow Arch149 adapter exposes only identity-verified, unadmitted research
signals and grants no performance or order authority. No real Robinhood
transport, OAuth, credential, broker/order effect, real AI-provider request,
production mutation or sealed 2024+ confirmation access was used or authorized.

The synthetic desktop remains runnable with:

```powershell
Set-Location 'F:\AI\worktrees\ai-trading-bot-portfolio-manager-current'
& 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe' -B 'src\trading_bot\portfolio_manager\application.py'
```

It binds synthetic PM state under `F:\AI\portfolio-manager-state\pm1`,
starts disarmed, and waits for the owner to click Start. It has no live
placement method.

PM2A is **SOURCE/CERTIFICATION ACCEPTED** at C3 HEAD
`834ac5b942eb436ab7d06809953f21f7a0f8fcc5` / tree
`0051affa15e94253a15a47c7d51e6f5b9ca625ec`, on
`feature/robinhood-portfolio-manager-current`. C3 mapped run `45984464000`,
attempt 1, passed source-static, active-tests, all seven canonical FULL lanes,
and source-gates. No local FULL was run. C4 feature docs-only run `45987424791`,
attempt 1, passed source-static and source-gates; other profiles were skipped.
C4 develop run `45988604704` was terminal FAILURE: `full-tests (3)` and
`full-tests (1)` passed shard verification but failed the 300-second hygiene
budget at 331.893s and 419.295s. `source-static` passed; `source-gates` failed
because FULL_RESULT was failure; active and certification profiles were
skipped. ChatGPT classified this as `DEVELOP_FULL_HYGIENE_BUDGET_FAILURE`, not
`PREPUBLICATION_COVERAGE_DEFECT`. The run was preserved and not retried.

C5 docs-only closeout HEAD `5235187cd2e2470dca7d20bd2c1e9fe6acdd4185` / tree
`59b065160a33005932fa0c27725b0bd17bd007cb` is a historical PM2A documentation
integration. Its feature run `45990380031` and develop run `45990688069` passed
source-static and source-gates; active, full, and certification jobs were
skipped. C6 and C6-C1 are historical docs-only corrections. C6 feature run
`45993792476` on HEAD `ea2522cbe1e4d8c12acd1d686ae9ad33fdfb812f` / tree
`f0a01f7b3f4db4e070efa986093c67e6be505873`, C6-C1 feature run
`45994722624`, and C6-C1 develop run `45995025872` all passed their
docs-only source gates with test/certification jobs skipped.

Historical PM2A documentation integration was C6-C2 HEAD
`e7f485be4ce2032586a97bbd5d689a516a7271be` / tree
`518c6de6cda4e85f1945a486ad43662e5e4bb9a8`. C6-C2 feature run
`45997466949` and develop run `45997969288`, both attempt 1, are terminal
SUCCESS with source-static/source-gates passed and active, full, and
certification jobs skipped. C6-C2 was integrated by local fast-forward plus
ordinary push; an initial merge invocation could not write `.git/ORIG_HEAD`,
then the same fast-forward succeeded with elevated filesystem access. No
update-ref integration was used for C6-C2. These documentation checkpoints
changed no PM2A implementation source; C3 remains the accepted implementation
source. No local FULL was run.

The public-reference review and complete source capability matrix are in
[Architecture 152-PM2A](architecture/152-pm2a-brokerage-observation-and-reconciliation.md).
Focused synthetic verification and all mapped CI outcomes are recorded in the
[PM2A validation plan](validation/arch152-pm2a-brokerage-observation-validation.md).
The current source query remains `ROBINHOOD_AGENTIC_BOUNDED` (selected account,
`placed_agent=agentic`, seven-day window, bounded pages/rows); account-wide open
orders and manual/external visibility are not proven. Actual provider schemas
remain unobserved, so order scope is
`CURRENT_PROVIDER_ORDER_SCOPE_UNQUALIFIED`. The prepared schema qualifier and
one-shot PM2A attempt API have not contacted the provider. The API requires the
literal accepted HEAD/tree and explicit account fingerprint, reserves immutable
attempt metadata before OAuth, and refuses repeated IDs, including
crash-reserved slots. If separately reviewed schemas cannot prove exhaustive
selected-account open equity orders, the stop classification is
`CURRENT_PROVIDER_ORDER_SCOPE_INSUFFICIENT`.

The observer rejects discovery with more than one eligible account even if the
supplied fingerprint matches one of them. The prepared attempt records counts
and the selected fingerprint, then stops without portfolio, position, quote,
or order reads. PM1 selection behavior is unchanged. No attempt/evidence
directory was created. No provider, OAuth, credential, account, or order read,
review, placement, cancellation, transfer, broker action, or production effect
occurred. Real read-only qualification remains **NOT YET AUTHORIZED**; PM1
remains disarmed, preview-only, and unable to dispatch.

At that historical PM2A checkpoint, PM2B was the next design milestone; the
current PM2B checkpoint is recorded above. Arch149 confirmation remains frozen
under its existing calendar-2026 contract.

### Prior terminal Arch151 evidence

Architecture 150 remains terminal and must not be rerun or mutated. Accepted
validation evidence remains at
`F:\AI\temp\arch150-g1-validation-cb197d11-9779-46e1-8179-81bab0c8806a\validation.json`;
report `22f752aa-5dc1-5e42-af29-1c7e2f921175`, SHA-256
`d3b637f410b9e8bf05d352e50efea95721151543ec6308fc270c804b5aa372c7`,
24 evaluated / 0 qualified / `NO_HOLDOUT_CANDIDATES`.

Arch151 foundation was accepted and integrated at
`39ce9cfe095acfef44e41ff4aa12ae371abd14ac` /
`b8216809237ce2c0826644d9534f82fd77ac763c`; feature FULL `45492979313` and
develop reuse `45495638481` are terminal SUCCESS, attempt 1. Foundation
predecessors `b6b398014ade93b13a4abda90634247dca822ada`,
`f442cf958dad07a740650a2d274894f0a0411633` and
`0a5b978a2f2f2a493a85257fda048910eb7d229d` remain immutable. Foundation
integration evidence: `F:\AI\temp\arch151-c3-integration-ac70162d6e8c4859a85e4474bf34ec8a`.
The prior coordination closeout was `5da3b755e4ce05e091c3dea2d9cae8f715fc8281` /
`b0bb3671595095e82505a5590637ff255ba06d47`.

The complete E1 evaluator is independently SOURCE/CERTIFICATION ACCEPTED and
FAST-FORWARD INTEGRATED at `60b5016d960eac6d916080ad298d98945d40358c` /
`b18af8f7bef3bc2a97900544ae82e6e034926932`. The four-commit chain is:
E1 `d3a42a4d763a3912e8601b19d6f240bae77cd952` (FULL `45557311951` SUCCESS),
E1-C1 `ecbb9e37d58572f49192992ece0a0b609d181d73` (preserved FULL
`45715017377` FAILURE: hosted fixture portability and hygiene), E1-C2
`f4aa349efb18f33bfc2fe034b19262d2e9778a8f` (FULL `45721239698` SUCCESS),
and E1-C3 (FULL `45739318873` SUCCESS, 18,526 passed / 10 skipped,
slowest lane 274.462 s; all seven hygiene gates passed). Each run was attempt 1.
Develop `45753356448`, attempt 1, is terminal SUCCESS with
`DEVELOP_CERTIFICATION_REUSE=True REASON=exact_feature_certification`,
`IDENTITY_STABLE=True`, `OVERALL=PASS`; duplicate FULL did not run.
Integration evidence:
`F:\AI\temp\arch151-e1-integration-accfe9527ef4433ba2ff585fd9363a23`.
Both local worktrees were reported synchronized and develop's untracked
inventory preserved. No accepted-custody read, real replay, trading credential,
provider, broker/order, or 2024+ access was performed during E1 implementation.

E1 docs closeout `3bb821aa77fbad7f3177e880d64234eb66b68ec4` /
`5e559e406d66f5a3bcbbab5155db0688b1c4c1d2` was accepted and integrated;
feature `45758271427` and develop `45758933931` were terminal DOCS_ONLY
SUCCESS, attempt 1. On that source, the first real observation consumed
attempt `0c0db97e-034c-4b59-97de-137d6e95359c`, invocation
`7fa05c82-d0e5-508f-8e77-b508071236d0`, at
`F:\AI\temp\arch151-intraday-development-evidence`.
Terminal FAILED / SOURCE_LOAD_FAILED / AuthorizationUnavailableError;
no years, source binding, report or candidate evaluation. Exact four artifact
hashes and lengths are preserved in the owning validation plan. Terminal
artifact SHA-256 `0e0e5d5bfe3e8f0c6d04159c6615bccaa92a067f7e54dde42ce3b2d254a088e2`.
No retry, rename, deletion or relocation. The failure does not establish a
negative strategy result. Its exact raising statement is not recorded.

E2 is independently SOURCE/CERTIFICATION ACCEPTED and FAST-FORWARD INTEGRATED
at `7c9c398cd82f917b51ce4ddba5488df937ea46ac` /
`d2e3067a285cc309fea6989f145203b08e86eabd`, direct parent E1 docs closeout.
Feature FULL `45769306690`, attempt 1, terminal SUCCESS: 18,538 passed,
10 skipped; seven lane hygiene gates passed, slowest lane 272.724 s.
Develop `45772034607`, attempt 1, terminal SUCCESS with
`DEVELOP_CERTIFICATION_REUSE=True REASON=exact_feature_certification`,
`IDENTITY_STABLE=True`, `OVERALL=PASS`; no duplicate FULL.
Integration evidence:
`F:\AI\temp\arch151-e2-integration-aa1b6fc58d784b9683b4883f45507c41`.
Both local worktrees were reported synchronized; develop inventory preserved.
E2 replaces the stage-filtered Arch150 discovery opener with full accepted
custody validation and Arch151-owned development authority. Source-history
identity is v2; frozen program/manifest/ledger/economics/thresholds unchanged.
Positive synthetic adaptation, projection and B5 replay passed; synthetic
history cannot issue real authority. The consumed E2 observation did execute
the corrected loader and returned source digest
`69537a0b180bf995f1e645bda5e7b25fc32f66d2f5c6104a407d57e764a7b40b`, then
failed before producing an annual artifact. Its evidence does not distinguish
an annual replay failure from annual-evidence construction failure, so it is
not an annual result or a negative strategy result. The consumed attempt is
`8721f462-ebeb-4f77-b5b7-4455e30cb599`, invocation
`89f2b597-3032-5502-bfd4-33608c3f234b`, at
`F:\AI\temp\arch151-intraday-development-evidence-e2-successor`; its exact
artifact hashes and terminal binding are preserved in the validation plan.
Typed sanitized source-load reasons and the exact published session population
check improve failure attribution. See owning architecture and validation for
the complete contract.

Continuation checkout: `F:\AI\worktrees\ai-trading-bot-arch151-intraday-walkforward-current`,
branch `feature/research-arch151-intraday-walkforward-current`; canonical develop
checkout `F:\AI\ai-trading-bot`. E3 mapped FULL run `45797405811`, attempt 1,
is terminal FAILURE only for broad-1 exceeding the 300-second budget (408.168
seconds); all cases passed or skipped without failures/errors. Preserve this
published red result. Failed job `139831883414` has timing artifact
`15106217058`. E3-C1 removes redundant fixture work while retaining representative annual
and campaign coverage; executable source is unchanged from E3. E3/E3-C1
are independently SOURCE/CERTIFICATION ACCEPTED and FAST-FORWARD INTEGRATED at
`5525013ffcfe3b28276651e0f4a1719265db0369` /
`a65232cbc1bcc341de1732a48066c24dbc98f8c6`. Direct parent E3 is
`cd3188ad5752f8437573be126a6a8564ffce0116` /
`3c95fc51f63302b898c90dd1756b3e07df1bde3e`. Feature FULL `45813360271`,
attempt 1, terminal SUCCESS: 18,549 passed / 10 skipped, zero failures or
errors, broad-1 248.642 s, slowest lane 262.682 s. Develop `45895966764`,
attempt 1, terminal SUCCESS: `DEVELOP_CERTIFICATION_REUSE=True`,
`REASON=exact_feature_certification`, `IDENTITY_STABLE=True`, `OVERALL=PASS`.
No duplicate FULL. Integration evidence:
`F:\AI\temp\arch151-e3-c1-integration-9e900aee67714f34ac1cbe44f7eab15b`.
Both local checkouts reported synchronized; develop inventory preserved.
Reprove live refs and exact source identities before any later transition.

[Architecture 151](architecture/151-intraday-walk-forward-campaign.md) and its
[validation plan](validation/arch151-intraday-walk-forward-campaign.md) own the
frozen manifest `4fdce706-4322-59e1-95d1-590a39e67978` / SHA-256
`8a5c89c55388e8ec5d0c6384a8f69ab99587a538bd0d868cb29a108717084083`.
Prior ledger `f7ce28f9-56b2-570b-8c83-62fbac38edbf` / SHA-256
`20dd765979f389504ccdf187589268a0d9d10a5d6479f1111738fc441a5a4269`:
29 prior trials, 32 current slots, effective count 64. E1 implements DSR,
realized-net PF, ZERO/BASE/STRESS diagnostics and adjusted-price benchmark,
canonical 480-record report, durable one-shot operator and authenticated
one-candidate development evidence. E1-C3 checks the exact chronological
fill-cash chain and frozen family entry caps. DSR unavailability remains
fail-closed for the full population, with per-slot reasons and descriptive
non-authorizing economic order. The completed E4 campaign verified DSR for
all 32 slots but froze no candidate.

The E1 and E2 public execution routes are permanently retired. E2
`--preflight-successor` and `--run-successor` now fail closed with
`SUCCESSOR_ATTEMPT_CONSUMED`, whether the old evidence root exists or not; they
do not check source identity, inspect either consumed observation, read
custody, or create a new attempt. The private execution engine remains
available only to synthetic tests. Do not retry, resume, relocate, or replace
either consumed observation. The exact E1/E2 evidence inventory, hashes,
terminal classifications, and preserved partial artifacts are in the owning
validation plan.

Accepted D1R source (do not reacquire):
`F:\AI\temp\arch150-d1r-offline-requalification-a46c4ad1-4287-4e51-8741-0316f784f1de`.
Dataset `ff5a3847-09c2-5902-b174-9e77eebf7d53` / SHA-256
`0070a5c0cfa5cd7878253d93bc0895b46da28d8b5e2a71395e66ce904b3f85dd`;
custody `21e121dc-a9da-538f-bc88-c15fe7ea7f50` / SHA-256
`5b6ac554eda73b588f2f6d664c14e5c7fca3c151966cb546c17621d0c7e6ad83`;
evidence `c31bb29d-3d53-5e2f-a01f-55a42ec96295` / SHA-256
`e58a6e5d95c44b33eb34311f705e6cc26982120689f98ddb207768dc304b4ecd`.
E2 accessed the accepted development source path and did not produce an annual
artifact; E3 did not access custody content. No later-period or holdout source
was read or replayed. The E3 work adds deterministic Decimal behavior and
sanitized attribution to the annual evaluator/operator, with synthetic-only
focused verification. It did not perform an offline diagnostic replay or issue
qualification evidence. E4 implements a fixed exact-source read-only preflight
and reusable development-only runner with separate smoke-only and full-campaign
modes. Preflight checks current local/live source refs, the consumed E1/E2
bindings, custody metadata and frozen manifest/ledger without reading custody
content or creating an attempt. Execution authenticates accepted 2016–2023
history once, binds a canonical attempt UUID, and records bounded progress and
sanitized failure evidence. Smoke replays the fixed 1,056-record 2019 diagnostic
population and cannot compose, report, qualify, or attest. Campaign requires a
complete smoke, then evaluates the full five-year 480-record population through
the existing simulator, composer, report serializer, attestation issuer and
authenticated evidence gate. Incomplete data never composes; catchable
interrupts preserve available partial rows, while a hard kill can leave a
consumed attempt unterminated. The exact terminal freeze status preserves
statistical unavailability versus a valid no-survivor result.

E4 candidate `1ca21d8e9af513198d442fb0b620de1c41dbc49b` / tree
`f44799ffe0ac43ee9a6b014fd1852e12c2cbb645` was evaluated by mapped FULL run
`45916194897`, attempt 1. It is preserved as terminal FAILURE only because
broad-1 exceeded the unchanged 300-second hygiene ceiling: 301.670 seconds,
with 2,449 passed, one skipped, and zero failures or errors. Failed job
`140236126413` retains timing artifact `15162936229`; source-static,
active-tests, and broad-2 through broad-7 passed. This red result is not
source acceptance.

E4-C1 shares the existing generated five-year history between the 480-record
annual regression and smoke/interruption/partial-year tests. The paired local
selection passed five tests in 69.90 seconds after fixture sharing versus
93.17 seconds before; all smoke population, trade, and equity assertions remain
active. No production source, authority, deterministic identity, timing weight,
lane membership, or budget changes. E4/E4-C1 are independently SOURCE/
CERTIFICATION ACCEPTED and FAST-FORWARD INTEGRATED at
`2a78c986855b6ccdcc13cf7b263977116ad13be7` /
`dcd3e0d06ebc1ae8cde3d8261163f08fc642e095`. Feature FULL `45919230088`,
attempt 1, terminal SUCCESS: 18,566 passed, 10 skipped, zero failures/errors;
broad-1 258.979 s, slowest lane 282.020 s. Develop `45925568595`, attempt 1,
terminal SUCCESS: `DEVELOP_CERTIFICATION_REUSE=True`,
`REASON=exact_feature_certification`, `IDENTITY_STABLE=True`, `OVERALL=PASS`.
No duplicate FULL. Initial local integration stopped before fetch, merge or
push on Git ls-remote exit 128; exact transport cause unknown. Preserve
`F:\AI\temp\arch151-e4-c1-integration-6419d7dfd16743e2b8bcfe52f2d7ba6f`.
Reconciled integration succeeded at
`F:\AI\temp\arch151-e4-c1-reconciled-integration-b443dc1cb77d47bb890760f06f5fcf92`.
Both local checkouts reported synchronized; develop inventory preserved.

No E4 CLI operation, accepted-custody content read, or real replay occurred
during implementation. Synthetic tests called `main` to verify argument
sanitization and a stubbed preflight display, and exercised the real attestation
issuer's synthetic-source rejection; none dispatched current-source preflight,
loaded accepted history, or evaluated a real candidate.
The E1 and E2 routes remain permanently retired, and E4 does not resume or alter
either consumed root. Annual summary artifacts still cannot reconstitute
qualification authority; no separate persisted replay reader is added. The
reviewed real preflight and combined campaign are now completed. The
terminal result is recorded in the owning validation plan; no further
Arch151 execution is authorized. All later-period, provider/credential,
broker, paper/live and production boundaries remain unchanged.
2024-2025 remains sealed until a single authenticated qualifying development
candidate and separate reviewed later-period authority; Jan-Oct 2026 remains
sealed until that same candidate's authenticated holdout PASS. Actual later-
period readers and result issuers are unavailable. A pure synthetic PASS is
not an authorization. Distinguish valid no-survivor, statistical unavailable,
incomplete and failed observation. No automatic trading authority follows.

Product priority is defined in [Project Status](PROJECT_STATUS.md): Arch151
valid qualification failure has triggered the separate Arch149-based AI
Portfolio Manager priority before further intraday strategy discovery. Preserve the Arch149 frozen confirmation boundary, account isolation
and all broker/live readiness gates. Portfolio framework preparation is not
authority to open partial 2026 confirmation or trade.

### Accepted real E4 development observation — terminal economic rejection

The exact integrated execution source was `6d420d20b7eab6689d84432ecfe38a68e5dbb367` / tree
`1cd21a0cb26b5f7781e84be2f7a2ea8b07eb8df2`. Coordination feature `45929687618` and develop
`45931754827` both passed DOCS_ONLY on attempt 1. The read-only preflight was
READY with no custody-content read or attempt creation; its SHA-256 was
`29d090873195d9648b602181aaa31da739e797672071ae70e3cde17cac4d1c68`.
The separately reviewed combined campaign consumed attempt
`9ac36178-906b-416b-ba5a-9df687595a3f`, invocation `7aa001a7-5a11-5cf6-9834-a5803b6e7f58`,
at `F:\AI\temp\arch151-offline-development\attempts\9ac36178-906b-416b-ba5a-9df687595a3f`. Terminal COMPLETED, no failure, exit 0,
elapsed 1597.9507193 seconds. Preserve the attempt; no retry or resume.

The source digest `69537a0b180bf995f1e645bda5e7b25fc32f66d2f5c6104a407d57e764a7b40b`
matches the earlier E2 loaded history. Validated-input digest
`01c4af0cfa114d4dd6cbe96a08c7e3832d23f25ed2def696b87f6bd4bc89dfed`;
source binding `bccf6de5-3721-5513-aae3-e759e2280616`. Smoke completed 1,056/1,056;
all five 2019–2023 years completed 96/96 each; 480/480 annual fold-cost records,
32/32 slots, 16 programs, all four families, no partial or failed replays.
DSR_VERIFIED (64 effective trials; 1,258 daily observations per slot).
Zero economically qualified slots and zero statistically qualified slots;
freeze `2d83bd02-a89a-5820-9f60-f81686f7ff1b` / fingerprint
`abdac525fb76414cee81dddc29b68145db39d966d39ffc5e77cb4e616bd3033a`:
`ZERO_CANDIDATES_NO_QUALIFIED_SURVIVOR`. No candidate or authenticated
candidate-evidence handoff exists. This is a valid completed negative strategy
result, distinct from consumed E1/E2 operational failures.

Run `217024eb-4904-51b8-b53e-f6100cad7a18`; report `3bf56887-7647-545d-8547-910d841f638a`;
selection-bias calculation `c5bffe91-b7ef-5c1a-9aa9-8be7bcc5ea23`;
population digest `a400a2d83c116c61fd4d52dff084621503d0c0e03821e8abe7ea9e9047c4fbc3`.
Source attestation `64374e05-38a8-5fb4-a068-54b99b04b999` is not candidate authority.

See the owning validation plan for exact artifact commitments and performance diagnostics.

Current implemented intraday runtime authority is [Architecture 148](architecture/148-tqqq-sqqq-runtime-pivot.md). It replaces further L43 checkpoint accretion as the application architecture while retaining accepted Architecture-147 safety components as reusable infrastructure and historical evidence.

V1 scope is fixed: intraday-only, long-only, at most one of TQQQ/SQQQ, QQQ as the primary direction reference, two completed-bar confirmation, no same-cycle inverse flip, and forced flat beginning five minutes before official regular-session close. The source-owned hard stop is 3.00% below the reconciled average entry fill and may never be widened. Live readiness requires proving exact full-position stop protection; a broker stop-market order is preferred and software independently treats threshold breach as mandatory EXIT.

Whole-share sizing uses a fresh price with cash, unleveraged buying power and
existing risk controls while retaining the <=$10 acquisition ceiling. A
quantity-denominated market order does not cap its fill price, so that ceiling
does not guarantee a <=$10 live fill. Exact whole-share risk authority and
provider stop capability remain live-promotion blockers.

The canonical full-pin source/runtime/public-reference adoption matrix is
`docs/validation/arch148-runtime-parity.md`. It records source functions,
licenses, local source/tests, adopted and declined behavior, and current
provider/backtest gaps. Its rule
`REFERENCE_FIRST_IMPLEMENTATION_REQUIRED_FOR_PROVIDER_OR_BACKTEST_SEMANTIC_GAPS`
requires source inspection and an explicit local rule before implementing a
provider or backtest semantic gap.

The Architecture 148 public-reference completion wave is independently
SOURCE/CERTIFICATION ACCEPTED and FAST-FORWARD INTEGRATED at
`6fb78af8c2e07d906629fd95277343eb6d54fde3` / tree
`01091cea96aa3aba6e5de8b88b64d8f722f116ba`, parent
`e11840c2ec7054c79183b3e33aee032f427d1a69`. Feature mapped FULL
`44673337558`, attempt 1, and develop `44679168920`, attempt 1, are terminal
SUCCESS.

The immutable `bb1a...` acquisition was requalified offline under the accepted
sparse v3 contract and independently accepted. Evidence:
`F:\AI\temp\arch148-b2-offline-requalification-b9a8babd-4869-466d-a81f-fae08fe2aae5\evidence.json`;
byte length 65688; SHA-256
`bdad3ab1f387617e2cef35644680e397c94d113f77f48cc242857151b352788d`.
Dataset: `0308b694-c718-5b1a-a51c-9fcc4516bb81` /
`0ba8b2437ef27a98fc48855aa8bb8d27ca3cdc0f2888e214305dde760686dbe0`.
Custody: `dbcced6a-b4cc-5d36-a33b-5e6df3d82baa` /
`93db9a9163cf445fdfd61abe68559196d240b09c1c9b70cdc0f7f452e3e8708b`.
It records 430 exhausted pages, observed counts 156379/156376/156376, missing
counts 17/20/20, 17 common missing slots, 23 union missing slots, zero fully
missing sessions, and zero new credential/network/provider/Robinhood/broker/
order/production/FINAL_HOLDOUT/baseline effects. The original acquisition
remains CONSUMED / NO RETRY.

Primary application reference: `siropkin/robinhood-ai-trading-bot@1a778749cfbe92c7ab9444b12e3cc73587533ade` (MIT). 148-A used its simple cycle shape as a reference while retaining the repository's stronger deterministic risk, MCP boundary and durable reconciliation contracts; its direct `robin_stocks` credential path, generic write retry, prompt-only risk limits and non-durable order handling were not adopted.

148-A is accepted/integrated at `df48cdd40bcd18f2bfdc65dda201cfe2b6f199bd` / tree `2e139bdd886ee6ce8f92da57cc11ea38f341114f`, parent `ec0f33b7c15521c1901d749d5a933564360448c7`. Feature mapped FULL `44411012023`, attempt 1, is SUCCESS. Develop `44423510835`, attempt 1, is SUCCESS with exact feature-certification reuse, stable identity and no duplicate FULL. Real provider calls and broker effects were zero.

### Architecture 148-B2-A-C1 accepted/integrated identity

B2-A-C1 is independently SOURCE/CERTIFICATION ACCEPTED and FAST-FORWARD
INTEGRATED at HEAD `0ebeaef7ea8ee83677d775fe66d037efa76c8cf1` / tree
`e16fe3aeec6a862c0d7ad7dd35e4171c1d3385e7`, direct parent
`298bba38cf61d506fec68cb7034fc66a58218078`. Feature mapped FULL run
`44507842755`, attempt 1, is terminal SUCCESS with source-static, active-tests,
source-gates and all seven canonical FULL lanes passing. Develop run
`44616906540`, attempt 1, is terminal SUCCESS with
`DEVELOP_CERTIFICATION_REUSE=True / exact_feature_certification` and
`IDENTITY_STABLE=True`; active tests and all broad/certification execution were
skipped on develop, so `DEVELOP_DUPLICATE_FULL=NO`.

The [Architecture 148 churn study](validation/arch148-churn-research.md) is
independently SOURCE/CERTIFICATION/EVIDENCE ACCEPTED and FAST-FORWARD
INTEGRATED at `be30617594e197f372438dba19d325fd8737b850` / tree
`57d5e80bd1933d59faf5da07f0ea293eac34b323`, parent
`0e82457d71e584dc526b5e377d7f90867e515879`. Feature mapped FULL
`44695628477`, attempt 1, passed all seven canonical lanes. Develop
`44698088183`, attempt 1, is terminal SUCCESS with no duplicate FULL.

Accepted report:
`F:\AI\temp\arch148-churn-research-731f1ee4-53a1-4bdf-8979-5eef493d9f4a\research.json`;
299,259 bytes; identity `19dcca18-7080-541d-9864-d730c68471e0`; SHA-256
`5baa7ef9e035f72428c623c798fb9653aa43339027c03e8e417d16c52e08aca8`.
It contains the fixed four variants × two cost models with OPEN_FULL plus
2016-2023 partitions, reproduces CONTROL baseline facts, records zero protected
effects and zero `FINAL_HOLDOUT` accesses, and selects no variant. Opposite
confirmation cut trade count substantially, but every variant lost money in
every calendar year at 10 bps; the descriptive first-place 30-minute cooldown
still lost about 99.4027% over OPEN. Preserve the acquisition,
requalification, baseline and churn evidence unchanged; `FINAL_HOLDOUT`
remains sealed.

The accepted OPEN sparse baseline is preserved at
`F:\AI\temp\arch148-open-sparse-baseline-e3e27c29-8a9d-41c5-9ac0-d89a1d4cb5d1\baseline.json`,
SHA-256 `38cbba9beae664c675670af1ad96e86a56df2a9060c6cb924c1ad51ea4f9b85f`.
It records 6,233 `ZERO_COST` and 6,235 `CONSERVATIVE_10_BPS` trades, 5,446 and
5,439 regime exits respectively, and `-99.998648%` conservative return. Those
baseline economics are rejected and must not be presented as churn results.

The separately reviewed predecessor B2-B attempt
`fd8aa437-c748-4d5b-a52f-1e58b2ca5953` remains CONSUMED / BLOCKED /
PAGE_LIMIT_REACHED / NO RETRY at
`F:\AI\temp\arch148-b2-fd8aa437-c748-4d5b-a52f-1e58b2ca5953`. It read
credentials once, made 64 provider attempts and received 64 successful QQQ
pages; TQQQ and SQQQ were not requested. QQQ raw/regular-slot/off-slot counts
were 162426 / 78057 / 84369 and unresolved intent was NONE. It remains immutable
incident evidence and cannot be resumed or retried.

Later attempt `bb1a784b-98d1-41fd-8d95-aa9fa463d5c9` at
`F:\AI\temp\arch148-b2-bb1a784b-98d1-41fd-8d95-aa9fa463d5c9` completed
acquisition with one credential read, 430/430 pages, zero unresolved
pagination intents and null end cursors for all three symbols. The original
dense B1 downstream qualification rejected the preserved data:

| Symbol | Pages | Raw bars | Observed B1 slots | Missing expected slots |
|---|---:|---:|---:|---:|
| QQQ | 148 | 349805 | 156379 | 17 |
| TQQQ | 141 | 331112 | 156376 | 20 |
| SQQQ | 141 | 328679 | 156376 | 20 |

The missing-slot sets share 17 timestamps and have a 23-timestamp union. This
attempt is CONSUMED / BLOCKED / `QUALIFICATION_BAR_COUNT_MISMATCH` / NO RETRY.
It remains separate from the fd8aa page-limit incident above.

The accepted C1 operator validates all raw bars before projecting only exact B1
regular-session slots into the normalized dataset, binds reconciled
raw/qualified/excluded counts in v2 evidence, enforces 192 pages per symbol /
576 total attempts, and spaces provider-request starts by at least 0.5 seconds.
Pacing grants no retry.

The first integration wrapper terminated after the successful push because it
combined `$ErrorActionPreference='Stop'` with redirected native Git stderr;
GitHub independently proved both remote refs at the accepted SHA and the
develop reuse run completed successfully. The subsequent read-only local proof
confirmed the clean accepted integration identity. Do not repeat that
stderr-unsafe wrapper pattern.

The offline requalification source at
`src/trading_bot/experiments/arch148_b2_requalify.py` and sparse simulator at
`src/trading_bot/experiments/arch148_sparse_backtest.py` are accepted in
`6fb78af8...`. The exact offline output above is independently accepted. No
provider retry is authorized. The fixed Architecture 148 churn comparison in
[`arch148-churn-research.md`](validation/arch148-churn-research.md) is now
accepted/integrated with the exact evidence recorded above. It rejects all four
tested variants economically and selects none. The active research boundary is
[`ai-strategy-discovery-campaign-v1.md`](validation/ai-strategy-discovery-campaign-v1.md).

Generation 1 is consumed and must not be rerun automatically. Accepted G1
identities are proposal set `b2b3cadc-c11d-5a7a-be0b-5a2e16b9b39b`, batch
`fd53330e-82ff-58a3-99b8-1818b9a0bbc0`, analysis
`d5ca081e-7490-5590-921d-10cee373d012` and terminal ledger
`68418f44-7db0-5080-a6bd-a956a928bd4a`. G1 consumed exactly 22 trials:
12 SHORTLISTED and 10 ECONOMICALLY_REJECTED.

Generation 2 is consumed and its confirmation evidence is visible. Accepted G2
identities are proposal set `c958130d-7594-535b-aa46-065525a10c46`, batch
`8c85731c-75dd-5a60-9456-10f237a6b0dd`, analysis
`821697c8-9917-5b76-b519-f81a2452d7f6` and terminal ledger
`e86be80c-562c-5243-bc56-9e4a9e4c9f6d`. It consumed six trials:
0 CONFIRMATION_PASSED and 6 CONFIRMATION_REJECTED. Do not rerun, mutate or
design another G2 candidate from the visible 2022-2023 results. Total campaign
trial count is 28. `FINAL_HOLDOUT` remains sealed.

The G1 selection-bias source is accepted/integrated at
`c26315b37c9b5fce355f323484f639368ce95749` / tree
`b3c678459062d24ae67f901b40cf7bc496ea6b87`. Feature run
`44881687514`, attempt 1, is SUCCESS with all seven mapped FULL lanes.
Develop run `44882606523`, attempt 1, is SUCCESS with exact feature
certification reuse and no duplicate FULL.

The real selection-bias observation is CONSUMED. Report
`854a1c95-f236-5dd7-9706-41035dd7fdf7`, SHA-256
`99e407ea3f646ecdd3ce17d9652356b1d0ee40bc0504d639841d2fcffd8bd708`,
is preserved at
`F:\AI\temp\ai-strategy-discovery-selection-bias-854a1c95-f236-5dd7-9706-41035dd7fdf7\selection-bias.json`.
All 12 G1 shortlists were SELECTION_BIAS_REJECTED and zero passed. The best
shortlisted DSR was about 0.918051 against the frozen 0.95 threshold; its
campaign PSR p-value was about 0.0139583 against alpha
`0.001785714...`. No G1 candidate may proceed to walk-forward. The observation
added zero strategy trials, replayed no G1/G2 strategy, read no G2 artifact,
performed zero provider/broker/production effects, and kept `FINAL_HOLDOUT`
sealed. Do not retry, tune or mutate the daily branch from these visible
results.

The frozen late-session intraday-momentum candidate
`OPENING_DRIVE_LATE_CAPTURE_V1` now has accepted/integrated source at
`370ebccf52a61e91979bc61efaac0001dd563be6` / tree
`49dbdc10401203422d5f8af7d4a936d9cd92a7f3`. Feature mapped FULL
`44888198054`, attempt 1, is SUCCESS. Develop run `44889299328`, attempt 1,
is SUCCESS with exact feature-certification reuse and no duplicate FULL.

The implementation kept the candidate single-shot and parameter-free, used the
explicit accepted XNYS schedule, preserved the existing 3% stop/safety/forced
flat semantics, and separated the inherited QQQ data-readiness veto from the
strategy's four frozen no-trade reasons.

The single real sparse OPEN observation is now CONSUMED and
`ECONOMICALLY_REJECTED`. Report
`42355698-d57e-5f6b-8347-6a752e5b4572`, SHA-256
`e6349ea0c7f1e1b09f165bede8c93b68fb6bc6168940fda0ae2270bf9079f19b`,
is preserved at
`F:\AI\temp\arch148-intraday-momentum-research-42355698-d57e-5f6b-8347-6a752e5b4572\research.json`.
ZERO_COST OPEN_FULL was about +24.96%, while CONSERVATIVE_10_BPS was about
-97.65%; median conservative annual return was about -39.86%. Seven of eight
calendar years were negative at conservative cost, opening-drive hit rate was
about 49.48%, and both leveraged target directions had negative realized mean
returns after cost. No confirmation or holdout action is permitted.

Do not retry, retime, threshold, filter, or mutate this Architecture-148
hypothesis from its visible result. The observation performed no provider/
broker/production effect, baseline replay, or `FINAL_HOLDOUT` access.
`FINAL_HOLDOUT` remains sealed. No earlier frozen unevaluated trading hypothesis remained after that closeout.
At that historical closeout, Architecture 150 became the primary intraday
research campaign and Architecture 149 was preserved as a secondary benchmark.
Current conditional portfolio-manager priority is recorded above and in Project Status.

Architecture 150 freezes a same-day, session-flat SPY/QQQ research campaign with
three typed families (noise-area/VWAP momentum, VWAP trend/reversal, and
opening-range/early-session breakout-reversal), a 24-program G1 budget,
frequency requirements, explicit ETF costs, complete trial-ledger
selection-bias correction, 2024-2025 untouched historical holdout, and a fixed
Jan-Oct 2026 recent-regime extension. No end-of-2026 wait is required. See
[Architecture 150](architecture/150-intraday-ai-day-trading-campaign.md) and
its [validation plan](validation/arch150-intraday-ai-day-trading-campaign.md).

The Architecture-150 foundation is SOURCE/CERTIFICATION ACCEPTED and
FAST-FORWARD INTEGRATED at HEAD `df504d166690ed7e6d2b67b5376565926b76baed` /
tree `9431111706710406baf336a7fd6a16f00a8db36a`. D1 data-custody source is now
SOURCE/CERTIFICATION ACCEPTED and FAST-FORWARD INTEGRATED at HEAD
`55f3bd8ae91c73c15e073c5a13e848f24c919bb9` / tree
`23daa9536fbf73f9c706e5e2661f6b3623dba1d3`. The original D1 publication
`a5bc7ec6bde787490ced14457d7b9bc83ed6e9f4` is preserved with terminal failed
run `44990894674` / `PREPUBLICATION_COVERAGE_DEFECT` for test-output-root
portability. Corrective feature FULL `44995353037`, attempt 1, is terminal
SUCCESS with all seven FULL lanes, active-tests and source-gates passing.
Develop run `44997145175`, attempt 1, is terminal SUCCESS with
`DEVELOP_CERTIFICATION_REUSE=True / exact_feature_certification`; no duplicate
FULL ran. The later docs reconciliation is
`50c5ed6204e909534778b07534fee7217117e47e` / tree
`f53588f74266b3ef054ca49f9ea5c8a29e24d630`; feature synchronization run
`45001962063`, attempt 1, is terminal SUCCESS.

The one real D1 acquisition is now CONSUMED / BLOCKED /
`MISSING_EXPECTED_SLOT` / NO RETRY. Attempt
`a8d5975b-a3e9-4917-a8a8-2809e191fa20` is preserved under
`F:\AI\research-data\arch150-intraday-data-custody\arch150-d1-a8d5975b-a3e9-4917-a8a8-2809e191fa20`.
It consumed one credential read and 306 provider requests. SPY exhausted 158
pages with 781,876 regular bars and 104 missing scheduled minutes; QQQ exhausted
148 pages with 781,865 regular bars and 115 missing scheduled minutes.
Duplicates/malformed bars were zero. Dataset
`6085afed-b870-59d7-9c0d-407db940777b` /
`70bf65d5b5c8726285215ed8337ae06bfaac8371cdb07b5dfd625ed800a96e23`
remains the blocked dense identity. Custody evidence identity is
`c0276e43-7533-5af4-9dbe-bb7e9095e693`; the retained evidence file SHA-256 is
`b83ced21f58cc1aa4731b2e72c1cf8cba4fb7d24378b0f206b303583bc658267`.
No normalized file was produced. 2024+, strategy P&L, holdout/extension,
Robinhood, broker, order and production effects were zero.

Do not retry or resume provider acquisition. D1R offline sparse-custody source
is SOURCE/CERTIFICATION ACCEPTED and FAST-FORWARD INTEGRATED at HEAD
`fd0eb9073d55cbb5b1dba2f0fb35ce00317855c1` / tree
`bec66738a1796a0300b1dd5bbd503675203eb506`, direct parent
`f376f10840ab40723af6393b9918fab67702a073`. Feature mapped FULL
`45012246733`, attempt 1, is terminal SUCCESS with all seven canonical FULL
lanes passing. Develop run `45015293875`, attempt 1, is terminal SUCCESS with
`DEVELOP_CERTIFICATION_REUSE=True / exact_feature_certification`,
`IDENTITY_STABLE=True`, `OVERALL=PASS`, and no duplicate FULL.

The first real **offline** D1R invocation is now CONSUMED / BLOCKED /
`OUTPUT_CREATE_FAILED` / NO AUTOMATIC RETRY. Requested output was
`F:\AI\temp\arch150-d1r-offline-requalification-e8040deb-1fb6-4a4d-9ac6-05f5c4f6349d`;
the process exited 21, the directory was not created, and there is no partial
output. The retained D1 artifact hashes and SPY/QQQ raw filename counts remained
unchanged. New credential/network/provider/Robinhood/broker/order/strategy-P&L/
holdout/extension effects were all zero.

Do not invoke the original D1R observation unchanged. D1R-C1
output-boundary correction is SOURCE/CERTIFICATION ACCEPTED and FAST-FORWARD
INTEGRATED at HEAD `3afcc5b24845c6ed4e50dd4bbfe34d9deb076d5d` /
tree `f393498786060a6e55eed545f6fdd44ecea49f4d`, direct parent
`b769a3a5565bdbda18b0fd2ff76eadbd7b1f6071`. Feature mapped FULL
`45087988867`, attempt 1, is terminal SUCCESS with all seven canonical FULL
lanes passing. Develop run `45100486575`, attempt 1, is terminal SUCCESS with
`DEVELOP_CERTIFICATION_REUSE=True / exact_feature_certification`,
`IDENTITY_STABLE=True`, `OVERALL=PASS`, and no duplicate FULL.

The correction canonicalizes/returns the validated production output Path,
rejects control characters before any create attempt, and adds the CLI:
`python -B -m trading_bot.experiments.arch150_d1_requalify --output-directory <output-directory>`.

The corrected real offline D1R observation is now CONSUMED and sparse custody
is ACCEPTED. Output:
`F:\AI\temp\arch150-d1r-offline-requalification-a46c4ad1-4287-4e51-8741-0316f784f1de`.
Dataset identity `ff5a3847-09c2-5902-b174-9e77eebf7d53`, semantic SHA-256
`0070a5c0cfa5cd7878253d93bc0895b46da28d8b5e2a71395e66ce904b3f85dd`.
SPY has 781,876 observed / 104 missing scheduled slots; QQQ has 781,865 /
115. Common missing is 64, union 155, across 9 affected sessions, with no fully
missing sessions. The original consumed D1 attempt remains unchanged and every
new protected-effect counter is zero.

Architecture-150 D2 sparse-replay semantics are SOURCE/CERTIFICATION ACCEPTED
and integrated at HEAD `6fb7b128d83b4846b384bb1709f0ee4e724d173d` / tree
`7fd5ea4c516a7f97ce2f5227befd4dbef4e3a802`. Feature FULL run `45113622952`,
attempt 1, is terminal SUCCESS. Develop run `45122666587`, attempt 1, is
terminal SUCCESS with exact feature-certification reuse; no duplicate FULL ran.

The source-owned G1 population is frozen under schema
`arch150-g1-pre-evaluation-population/v2`, manifest
`7e179cbc-18cf-59ce-9116-899cc876ece0`: exactly 24 ordered one-minute trials,
eight per family, with 12 SPY and 12 QQQ. Each slot binds program, symbol and
resolution; identical programs on different symbols are separate trials. A
valid unique STRESS discovery trial with any trade is shortlisted; discovery
economic metrics and BASE/ZERO diagnostics do not decide advancement.

All 24 real G1 discovery trials are consumed and all advanced under the
frozen mechanical rule. Subsequent V1 validation was accepted and consumed with
zero qualifiers as recorded above. 2024+ remained unopened.

Architecture 149 defined the frozen independent research family:
`MONTHLY_CROSS_ASSET_DEFENSIVE_ROTATION_V1`. It has exactly one candidate,
uses the accepted SPY/QQQ/IWM/EFA/EEM/TLT/GLD/PDBC daily universe, ranks fixed
21/252-session momentum only at month end, holds the top ETF only when its score
is strictly positive, otherwise holds CASH, and executes at the next session
OPEN under the accepted A147 BASE/STRESS costs. 2016 is warmup and 2017-2023 is
exploratory. 2024-2026 data remains forbidden until a separately frozen
confirmation step.

Source is accepted/integrated at
`57087af056767c59ee48e3edb86063ac4f20c10d` / tree
`da80c3f560d54d959822f7716a50fc45c3ead716`. Feature FULL
`44914956812`, attempt 1, is SUCCESS. Develop run `44935678418`, attempt 1,
is SUCCESS with exact feature-certification reuse and no duplicate FULL.

The one authorized exploratory replay is CONSUMED / `EXPLORATORY_CANDIDATE_ONLY`.
Report `8a3d7c3a-d2f9-5f10-91e6-ba06c3935d84`, SHA-256
`69f941721aaba736cef45b80543f7a238a30dcdb74f03c046c3fc01aabb5dbcf`,
records STRESS full return about +82.59%, 8.98% CAGR, 28.15% maximum drawdown,
0.5183 Sharpe, 10.86% median annual return and 6/7 positive years. It consumed
one strategy trial and performed zero protected effects.

The separately frozen confirmation contract is
[Architecture 149 2024-2026 confirmation](validation/arch149-monthly-defensive-rotation-confirmation.md).
It preserves the exact strategy, starts a fresh $100,000 confirmation portfolio,
uses pre-2024 A147 history only as signal warmup, and evaluates exactly calendar
2024-2026. No partial-2026 peek is allowed. Source-only confirmation support is
deferred to the portfolio roadmap; real acquisition/replay waits for completed
2026 data.

The prior single-candidate research design remains in
[`arch148-intraday-momentum-research.md`](validation/arch148-intraday-momentum-research.md).
It tests one OPEN-only late-session intraday-momentum architecture: QQQ's
first-half-hour return from the previous regular-session close fixes the
session direction; at most one TQQQ/SQQQ position may enter at official
close minus 35 minutes and then remains held until the 3% hard stop, a safety
exit, or forced flat at close minus 5 minutes. There are no EMA/VWAP/RSI
regime exits, cooldown variants or same-session re-entry. Source is now
accepted/integrated; the single real OPEN evidence observation remains pending.
Preserve `FINAL_HOLDOUT` and all provider/broker boundaries.

Architecture 148-B1 is accepted/integrated at `68b9526f022458cbcdd4f25ff268e0de7c56e562` / tree `85e4830e71cb3b0ab5e85c5da9131f90f7ce575b`. The initial B1 commit `70b0a8de5cb3b2cf4fb826352b6ada3650c57614` remains preserved with green run `44432367772` but was exact-source rejected; corrective C1 closed the reviewed defects. Feature mapped FULL `44438409583`, attempt 1, is SUCCESS. Develop `44465681331`, attempt 1, is SUCCESS with exact feature-certification reuse, stable identity and no duplicate FULL. The operator integration report records both canonical F: worktrees and both live refs at the exact accepted HEAD/tree and clean; the feature checkout required no catch-up.

The earlier B2-B attempt is CONSUMED / BLOCKED / PAGE_LIMIT_REACHED / NO
RETRY. The later acquisition remains CONSUMED / BLOCKED /
`QUALIFICATION_BAR_COUNT_MISMATCH` / NO RETRY under dense B1, while its
immutable raw observations are independently accepted through sparse offline
requalification. B2-A-C1, the public-reference completion source, and the churn
research checkpoint are accepted/integrated. Churn evidence rejects CONTROL and
all three fixed churn-reduction candidates at conservative costs; no strategy
variant is selected. No new provider or credential read, Robinhood/broker,
production, Q63 or `FINAL_HOLDOUT` action is authorized here.


### Architecture 148-B1 accepted intraday identity

- HEAD: `68b9526f022458cbcdd4f25ff268e0de7c56e562`
- tree: `85e4830e71cb3b0ab5e85c5da9131f90f7ce575b`
- direct parent / initial B1: `70b0a8de5cb3b2cf4fb826352b6ada3650c57614`
- integrated develop predecessor: `9237cfe5fe3b617e00f7b2885ab171eb06542334`
- original B1 mapped FULL: `44432367772`, attempt 1, terminal SUCCESS, preserved but exact-source rejected
- C1 mapped feature FULL: `44438409583`, attempt 1, terminal SUCCESS
- develop source gate: `44465681331`, attempt 1, terminal SUCCESS
- develop reuse: `DEVELOP_CERTIFICATION_REUSE=True / exact_feature_certification`
- develop identity: `IDENTITY_STABLE=True`
- duplicate develop FULL: NO
- OPEN interval: `[2016-01-01, 2024-01-01)` UTC
- symbols: `QQQ`, `TQQQ`, `SQQQ`
- timeframe / basis: `5Min` / `ALPACA_ALL_ADJUSTED_INTRADAY_PRICE_V1`
- schedule identity: `4fe981d0-34ef-57be-a7d1-ffd017460bf5`
- schedule SHA-256: `a33be70499cdafbfa21f45a04c854ab834425807b6c0314814b7442749aa2bad`
- source/provider/credential/broker/production/FINAL_HOLDOUT effects during B1: zero
- Earlier B2-B attempt `fd8aa...`: CONSUMED / BLOCKED / PAGE_LIMIT_REACHED / NO RETRY.
- Later attempt `bb1a...`: acquisition complete; original downstream qualification CONSUMED / BLOCKED / `QUALIFICATION_BAR_COUNT_MISMATCH` / NO RETRY. Its immutable raw observations are independently accepted through sparse offline requalification evidence `bdad3ab1f387617e2cef35644680e397c94d113f77f48cc242857151b352788d`; no provider retry is authorized.

The accepted B1 simulator executes signals no earlier than the next bar open, then activates the 3% hard stop immediately for the entry bar. Entry-bar gap-through exits use the bar OPEN; otherwise a LOW breach exits at the stop threshold. The shared `live_runtime.strategy.confirmed_regime_exit` rule is used by both runtime and research paths. Dataset and custody schemas are v2 and bind the Architecture-148 schedule commitment separately from the Architecture-146 session-date authority.

### Architecture 148-A accepted runtime identity

- HEAD: `df48cdd40bcd18f2bfdc65dda201cfe2b6f199bd`
- tree: `2e139bdd886ee6ce8f92da57cc11ea38f341114f`
- direct parent: `ec0f33b7c15521c1901d749d5a933564360448c7`
- feature mapped FULL: `44411012023`, attempt 1, terminal SUCCESS
- develop source gate: `44423510835`, attempt 1, terminal SUCCESS
- develop reuse: `DEVELOP_CERTIFICATION_REUSE=True / exact_feature_certification`
- develop identity: `IDENTITY_STABLE=True`
- duplicate develop FULL: NO
- provider/broker effects during source work/review/integration: zero
- live-promotion blockers retained: whole-share protective-stop compatibility under the <=$10 canary; approval-ID linkage for approval-originated provider orders

`ARCH148_A_CONNECTOR_INTEGRATION_MECHANISM_DEVIATION` is preserved: ChatGPT used a leased non-force GitHub ref fast-forward for develop in the connector-only review turn instead of the preferred admitted local `merge --ff-only` + ordinary push. Exact accepted history/tree and develop reuse were preserved; do not treat this as the normal integration method.

Canonical feature worktree: `F:\AI\worktrees\ai-trading-bot-live-prototype-current`.
Branch: `feature/robinhood-live-prototype-current`.

Preserved accepted/integrated L43-Q1 predecessor identity:
- L43-Q1 HEAD: `05f4c4700f82c3d40c83f474c3cf614573d48091`
- tree: `70aec1c51e63705a68d6710cc3448ac994227e46`
- direct parent: `f38c3079d83f5e9773280fe36e43a4d9d9d3c76d`
- feature mapped FULL: `44260469616`, attempt 1, terminal SUCCESS
- develop exact-source run: `44264566809`, attempt 1, terminal SUCCESS
- develop reuse: exact feature certification
- develop identity stability: `IDENTITY_STABLE=True`
- duplicate develop FULL: NO
- accepted RHC4-C2 ancestor: `4f560a74b04ecba85c7b312364a9e4e7b30e57b6` / `b422ef66d88b184bdbe12788546e6b2ffd083846`

Preserved predecessor evidence:
- original RHC4 `2f4f50a1df44c261d172f55bc540b635d637cbd9` / tree `558e2f8c1f930d3f15810dea3f01a92ca20fdc24`; mapped run `44181143712` terminal SUCCESS but exact-source rejected;
- RHC4-C1 `f3f44e00ec17279ea74445df2b7a680875745f7b` / tree `8dac42fa7039bde8fdb6f6bdd63eeaf432cb049a`; run `44192574584` terminal FAILURE / `PREPUBLICATION_COVERAGE_DEFECT`;
- first clean C2 admission `F:\\AI\\temp\\ai-trading-bot-checkpoints\\arch132-r3n-prepublication-admission\\source-gate-20261118T012223.701722Z\\report.json` remains `PREPUBLICATION_ADMISSION_PORTABILITY_DEFECT`;
- final C2 admission `F:\\AI\\temp\\ai-trading-bot-checkpoints\\arch132-r3n-prepublication-admission\\source-gate-20261118T013037.569843Z\\report.json` passed FEATURE and PROSPECTIVE_DEVELOP with stable identity, `2692 passed, 1 skipped`, Ruff PASS and diff PASS.

RHC4-C2 is production composition source, not real-order evidence. Its default production exact-plan authorizer denies. Start/Stop does not grant trading authority. Pending bound orders settle through accepted RHC3P factual reads first. The serialized lifecycle interlock orders Stop against the transition into ENTRY placement, SELL nonplacing review and SELL placement. Import, construction and help remain effect-free. No RHC4 real Robinhood/OAuth/browser/MCP/Alpaca/review/place/cancel action occurred during source implementation, certification or integration.

### Q62 retained state and consumed observation

Q62 source was accepted/integrated before RHC4. Its create-once local state is consumed and must never be reinitialized:

- journal: `F:\AI\arch147-q62-live-state-v1\durable-state.jsonl`
- bytes: `806`
- SHA-256: `21F6C07273226D467F85CC8B86DED104B58A94C456E81C67521F94D8CC7CA7D1`

The separately reviewed protected read-only Q62 observation was consumed successfully:

- status: `READY_FOR_L43_PROTOTYPE_READ_ONLY`
- reason: `Q62_READ_ONLY_PREREQUISITES_PROVEN`
- evidence: `F:\AI\temp\arch147-q62-tiny-live-readiness-ecd813dcb93f4f66bb7f9adce592ed42\evidence.json`
- bytes: `11,663`
- SHA-256: `4D08EB505651CEB551BF6D94BB87960F14940925263D3E682B62610A063FC9C9`
- PROVEN: SOURCE, CONFIGURATION, ACCOUNT, CAPABILITY, OWNERSHIP, BUDGET, SESSION, SIGNAL_INPUTS, RECOVERY
- Robinhood reads: get_accounts=1, get_equity_positions=1, get_equity_orders=1
- Alpaca snapshot/provider call: 1
- review/place/cancel/other Robinhood calls: 0
- provider mutations: 0
- live readiness: false
- trade authority: false
- disposition: `CONSUMED / NO AUTOMATIC RETRY`

RHC2 remains `CONSUMED / PASS / NO RETRY`. RHC3 retained account-wide-all-agents order-scope evidence remains immutable and operationally required. Q62 evidence is an anchor, not current effect authorization.

### Workflow deviations preserved

`RHC4_C2_PREPUBLICATION_ATOMICITY_DEVIATION` records that C2 was published as two unpublished commits (`7dfd693b...` then `4f560a74...`) in one push rather than one atomic checkpoint commit. Do not rewrite published history.

`RHC4_C2_TRANSITION_WORKFLOW_REGRESSION` records that the first ChatGPT integration guard Boolean-tested `git diff --quiet` stdout and falsely stopped a clean worktree. The broader transition also failed to follow existing procedure in several places: remembered-path use instead of same-block worktree discovery/reproof, incomplete first cleanliness proof, unsafe native stderr handling, output parsing before native-exit classification, missing canonical-origin/final-cleanliness proof, oversized generated PowerShell, incorrect delegation of the tiny docs closeout, delayed automatic continuation, failure to batch the known L43-Q1 design freeze with the closeout, and an initially missed stale current Q62 summary. The diagnostic re-established exact clean state before successful integration. These are workflow/procedure regressions, not source defects.

`RHC4_C2_CLOSEOUT_C1_DOCS_HYGIENE_DEFECT` preserves direct docs run `44239165344`, attempt 1, terminal FAILURE. Its only source-static defect was one new blank line at EOF in each newly added L43-Q1 document; canonical FULL/active tests were skipped. The run is immutable evidence and is not rerun unchanged.

`ARCH150_D1_INTEGRATION_GIT_FUNCTION_RECURSION` records a later ChatGPT-generated integration wrapper that defined `function Git` and then invoked `git` inside it. PowerShell command resolution is case-insensitive, so the wrapper recursively resolved to itself and stopped with `CallDepthOverflow` before integration. No source/protected effect or partial integration occurred in that failed wrapper. The subsequent Codex-owned transition followed the established simple Git procedure and integrated D1 successfully. Do not use case-colliding native-command wrapper names.

For future Windows/Git operator commands, follow the normative sections of `docs/AI_DEVELOPMENT_WORKFLOW.md` rather than reconstructing the rules from memory. The checkpoint owner follows mapped CI to terminal: ChatGPT for ChatGPT-direct publications and the same implementing Codex session for delegated publications. Codex may correct fully reproduced bounded/mechanical failures as separately named descendants with affected focused verification and fresh admission. Do not hand back merely because CI is queued/in progress, and do not use a separate waiting/polling agent.

- discover or re-prove the exact worktree; never derive it from a branch name;
- normalize filesystem identity with `Resolve-Path`;
- use porcelain/status arrays for tracked/index cleanliness and explicitly account for untracked state when the contract requires it;
- check `$LASTEXITCODE` before parsing potentially absent native output;
- never Boolean-test stdout from an exit-code-only native command;
- use the reviewed wrapper or stderr-safe `Start-Process -Wait -PassThru` pattern when native stderr is expected;
- verify the canonical origin before network/ref mutation;
- re-prove final branch/HEAD/tree/tracked/index/untracked state;
- after any STOP, re-establish the complete gate before continuation.

### L43-Q1 consumed observation and next boundary

`ARCH147-L43-Q1_QUALIFICATION_PREFLIGHT_SOURCE` is accepted/integrated at `05f4c4700f82c3d40c83f474c3cf614573d48091` / tree `70aec1c51e63705a68d6710cc3448ac994227e46`. Feature run `44260469616` is terminal SUCCESS with mapped FULL; develop run `44264566809` is terminal SUCCESS with exact feature-certification reuse and no duplicate FULL. The registered slug remains `arch147-l43-qualification-preflight`, with protected read-only `preflight` and `execute=None`.

The separately reviewed Q1 preflight was invoked once after exact local/remote reconciliation and is now CONSUMED / BLOCKED / NO AUTOMATIC RETRY:
- evidence: `F:\AI\temp\ai-trading-bot-checkpoints\arch147-l43-qualification-preflight\preflight-20261118T091033.372793Z\report.json`
- source admission: PASS before/after
- identity: stable at the accepted Q1 HEAD/tree
- qualification: `BLOCKED / QUALIFICATION_INDETERMINATE`
- accepted source/config/binding/Q62 journal digests: present
- L43 durable-state snapshot/fresh pre-effect facts/challenge: absent
- review/place/cancel/broker mutation/L43 state mutation/Q62 mutation: all 0
- provider/credential call counts: `null` (unknown, not proof of zero)
- retry: `NOT_AUTHORIZED`

Source review narrows the failure to the interval after accepted source identity and before a durable-state snapshot was bound. The production snapshot path is fixed at `F:\AI\arch147-l43-live-state-v1\durable-state.jsonl`; the reader requires an already provisioned journal plus lock and never initializes them. The repository currently has no production L43 provisioning command; only test/fake fixtures create L43 state. The sanitized observation does not expose the underlying exception, so do not claim a specific host cause such as a missing journal or lock without separate evidence.

The former standalone L43 state-provisioning/diagnostic successor is superseded as the immediate milestone by Architecture 148. If the new application reuses L43 durable-state machinery, provisioning/migration must be owned by the new complete runtime dependency closure. No second Q1 preflight, Robinhood/Alpaca protected observation, review/place/cancel, Q63, or `FINAL_HOLDOUT` access is authorized by this handoff.

## RHC3 production order-scope admission

RHC3 consumes, but never mutates or retries, the exact retained A2/RHC2 chain:

- A2 semantic evidence: `F:\AI\temp\arch147-agent-initiated-runtime-proof-eligible-0d1c18123732442c9d3f4a14ba0f43e6\evidence.json`, SHA-256 `34483478bbf6430ff0e9a139cd33cdc8837be22eff100e53e0f6b2fdde46c3f1`
- RHC2 registered report: `F:\AI\temp\ai-trading-bot-checkpoints\arch147-rhc2-robinhood-order-scope-successor-observation\preflight-20261117T064253.945488Z\report.json`, SHA-256 `25873f5cdbb509b7a93b80a0644affb01e784c1bf0145a1aca20222ac71f56e9`
- RHC2 observer evidence: `F:\AI\temp\arch147-agent-initiated-runtime-partition-3f05ea6fed42440293ea3d58a1af5074\evidence.json`, SHA-256 `99bca426cba77589055be6dc826cf0d72884c51e40f493c19b55625ac2bf2189`
- reconstructed inner B2 evidence SHA-256: `7016e9c9f5a8b52e996a56e5eab4ee89ce993b967513109c09af23aa5e693fc3`

A2 authenticates the hosted `agent_initiated` filter semantics. RHC2 remains CONSUMED / PASS / NO RETRY and supplies four exhaustive runtime-consistency reads (`ALL_BEFORE`, `TRUE`, `FALSE`, `ALL_AFTER`), all zero-row. The zero-row observation is not treated as a non-empty semantic witness.

The RHC3 loader reads only those fixed paths, validates exact file hashes before parsing, rejects symlink/reparse/path/object drift, duplicate or unexpected JSON structure, wrong counters/status/source identity, and any write/other-tool attempt. It reconstructs and verifies the inner B2 digest and requires the retained RHC2 account fingerprint to equal canonical Q62.

At each current L43 proof request, the production verifier reauthenticates the evidence chain rather than caching authority. It accepts only the exact current unfiltered `{"account_number": ..., "symbol": "SPY"}` query, proves the account-number hash matches the Q62-bound fingerprint, requires bounded positive page count, bounded nonnegative row count and exhausted pagination, and returns an `ACCOUNT_WIDE_ALL_AGENTS` scope proof whose evidence digest binds all four retained evidence hashes plus current account/query/page/row/exhaustion facts. Any failure returns no proof and preserves `ORDER_SCOPE_UNPROVEN`.

The historical RHC2 field `production_order_scope_authority=NOT_GRANTED` remains unchanged; RHC3 is the separately source-reviewed consumer that grants only this narrow pre-effect order-scope prerequisite. It does not grant review/place/cancel authority or any generic live-effect permission.

The three pinned evidence files are now operational runtime dependencies. Do not clean, move, rewrite, regenerate, or replace them. Q63 must include their exact custody, backup/restore and hash verification in the final delivery package. Loss or mutation is fail-closed availability loss, not authority to recreate evidence.

## L41R1 consumed observation and L41R2 source successor

The consumed predecessor is recorded exactly as
`L41R1_REAL_OBSERVATION=CONSUMED_BLOCKED_NO_RETRY`. Its preserved evidence is
`F:\\AI\\temp\\arch147-l41r1-schema-observation-f5b81e5f60dc40c280f53007d1db2b52\\evidence.json`,
SHA-256
`2b62f54076fdfd34aa3eb799ed563701f8eadafe8877b25590f88fe72147160f`,
length `1130` bytes. It recorded source admission PASS, OAuth scope entry `1`,
MCP session-open `1`, `tools/list=0`, empty schemas, reason
`L41R1_MCP_SESSION_OPEN_FAILED`, and zero MCP tool, account, tradability,
position, order, portfolio, quote, review, placement, cancellation and
other-tool attempts.

The exact cause was `_create_windows_oauth_factory()` installing
`_forbid_interactive_oauth`; the MCP OAuth SDK required an authorization-code
flow and invoked that blocker. The classification is
`L41R1_INTERACTIVE_OAUTH_FORBIDDEN`, not a generic browser/environment failure.
The attempt also exposed an upstream OAuth/MCP traceback-output defect because
provider/OAuth traceback text reached the terminal despite sanitized evidence.

`L41R2_INTERACTIVE_SCHEMA_DISCOVERY` is the separately named additive successor
with evidence schema `arch147-l41r2-interactive-interface-observation/v1`. It
preserves the corrected schema facts, permits one reviewed interactive OAuth
authorization when persisted state is insufficient, suppresses upstream
provider/OAuth output, and invokes only bounded `tools/list`. Evidence records
browser launches as `0` or `1`, native credential read/write counts as `null`,
and `SDK_MANAGED_NOT_INDIVIDUALLY_COUNTED`; raw URLs, callback values, tokens
and provider text are never persisted. A successful result is
`CAPTURED_FOR_REVIEW` only and grants no live readiness, broker authority, Q62
acceptance or order authority. At that historical checkpoint, Q62 remained NOT
RUN and blocked pending L41R3 classification.

The L41R2 observation is CONSUMED / BLOCKED / NO RETRY. Its immutable evidence
is
`F:\\AI\\temp\\arch147-l41r2-schema-observation-9a504f5e26b9414998cea287ee13936a\\evidence.json`,
SHA-256
`66C3E5C32A0FD575490B3219AEA7DE2ECCEE65C4E5FDEFF6EB339B9B963FA751`, length
`1386` bytes, reason `L41R2_SCHEMA_MALFORMED`. Source HEAD/tree were
`d421562703d6bae92b14afdcc1b3defcc595dbc8` /
`b0ca242360b1cfe17222c4b56e95198219eee4be`; FEATURE and
PROSPECTIVE_DEVELOP admission both passed. It recorded one OAuth scope-entry
attempt, one MCP session-open attempt, one browser launch, and one `tools/list`
attempt. All prohibited MCP tool/account/tradability/position/order/portfolio/
quote/review/place/cancel/other-tool counters were zero. Native credential
read/write fields are `null` with accounting
`SDK_MANAGED_NOT_INDIVIDUALLY_COUNTED`; automatic retry is FORBIDDEN.

The failure is classified from source/client-model comparison: the source
extracts the wire spelling `inputSchema`, while MCP SDK v2 Tool objects expose
the Python attribute `input_schema`. The consumed evidence does not record the
raw provider object type. L41R3 is the additive successor with evidence schema
`arch147-l41r3-mcp-v2-interface-observation/v1`; it normalizes only name,
description, schema and pagination cursor before using the existing fail-closed
sanitized parser. Its success remains `CAPTURED_FOR_REVIEW` only, with zero
tool calls and no Q62, live, broker, order, numeric-rule or `FINAL_HOLDOUT`
authority. At the L41R2 source-acceptance checkpoint, real L41R3 had not yet
run; a later consumed observation followed that checkpoint.

The first unpublished L41R2 prepublication admission is preserved at
`F:\\AI\\temp\\arch147-l41r2-source-admission-2804bb15b8ec49eab4f0ac8ac0fe0a0f` and is classified
`PREPUBLICATION_ADMISSION_TOPOLOGY_DEFECT` / `FULL_LANE_DUPLICATE_BASENAME`.
The enlarged FULL inventory placed `tests/portfolio/test_models.py` and
`tests/rebalancing/test_models.py` together in broad-5, producing the required
`40 != 39` basename invariant failure under the current pytest topology. No
authority failure occurred, `IDENTITY_STABLE=True`, and `PROTECTED_EFFECTS=0`.
This was not a product-source failure, published red source, coverage defect,
or GitHub CI failure. The corrected admission subsequently passed, the amended
candidate was published as
`235118f70b7c7039055e9fea45ccf27df46671a0` / tree
`972004101036afe52642ed93c38fed21ea479956`, mapped FULL
`42358983502` attempt 1 was terminal SUCCESS, and independent exact-source
review accepted the L41R2 implementation. At that source-acceptance checkpoint
the real observation had not yet run; it was subsequently consumed as
BLOCKED / NO RETRY in the L41R2 record above. It does not advance Q62.

## L40 accepted/integrated checkpoint

Canonical worktree: `F:\AI\worktrees\ai-trading-bot-live-prototype-current`;
branch: `feature/robinhood-live-prototype-current`.

Accepted L40 source HEAD:
`14e1b628c0c51c27b23deabee56eb91859818529`

Accepted L40 source tree:
`48b588cbb37818b0d1edfcbb895cfb715a2bf2d3`

Direct parent:
`f7f13f805ad6a0eea7041cb6d13c561149a13f6e`

Feature mapped FULL `41995282653`, attempt 1, was SUCCESS with all seven
canonical broad lanes, active tests, hygiene/evidence and aggregate source gate
green. The exact source was independently accepted. Ordinary fast-forward
integration then moved `develop` to the accepted L40 source; develop gate
`41997418576`, attempt 1, was SUCCESS and reused feature certification
`41995282653` without another FULL. Remote feature and develop were both
verified at the accepted L40 HEAD/tree before this coordination closeout.

The accepted [L40 contract](architecture/147-restricted-live-contract.md) is an
effect-disabled pure policy owner. It freezes exact-owned full-remainder exits,
the <=$10 requested/cumulative new-acquisition budget, reducing exits without a
universal $10 exit-notional ceiling, partial-fill ownership, residual
preservation, exact identity matching and UNKNOWN/MAY_HAVE_OCCURRED no-retry
semantics. Evidence-reference flags are necessary-only prerequisites and
authenticate nothing by themselves. L40 does not establish actual Robinhood
account fractional-sell eligibility, numeric quantity/minimum/notional rules,
durable controller persistence or live-order authority.

The next source step described at L40 was superseded by the current source
preparation milestone above. D33 and D34 remain consumed/no-retry and
`FINAL_HOLDOUT` remains sealed. No paper soak is inserted.

## D34 accepted/integrated closeout identity

Worktree: `F:\AI\worktrees\ai-trading-bot-live-prototype-current`

Branch: `feature/robinhood-live-prototype-current`

Integrated source HEAD: `b86defebf9ccbf1efb91397de8f2e66db24a6665`

Integrated source tree: `9fa2360dfe7afdd902fd539e94f888063439785d`

Feature mapped FULL `41969407894`, attempt 1, and develop source-gate
`41973853073`, attempt 1, both succeeded; develop reused the exact feature
certification. That is the accepted D34 implementation identity; the later
canonical closeout and current L40 base are recorded above. The accepted/integrated
D33 source remains the D34 lineage ancestor
`fad65c9f4eab5bc1de4e154fdf0f59e397bc943a` / tree
`beab205abcc045fad38625ff73bb48affea9a0e9`. The first D34 publication
`9981bf47072d35381a2e5b6f187c9497e9dbed5a` is its direct child, and accepted
D34 corrective source `b86defebf9ccbf1efb91397de8f2e66db24a6665` is the direct
child of `9981bf47072d35381a2e5b6f187c9497e9dbed5a`. D33 is a consumed
predecessor incident, not an available observation boundary.

The preserved D34 predecessor is
`9981bf47072d35381a2e5b6f187c9497e9dbed5a` / tree
`a8d2b4fb4a40039b74768b44fd0198dc87bc55f3`. Its mapped run `41950572892`,
attempt 1, was terminal SUCCESS, but exact-source review rejected it before
develop integration because blocked-result attempt counts were not bound to
their failure phase and the operator fallback could write false `0/0`
credential/provider counts after an escaped failure. No D34 real observation
occurred; the candidate remains immutable evidence.

D30 is ACCEPTED with dataset ID
`d5aa8ed7-b5cd-53a3-8671-5370f976e8e3`, dataset SHA
`ebe1839d510db0f24f58f9ebe02b7efb09221d4b8c06c23122f84912c3225214`, and
`ALPACA_ALL_ADJUSTED_PRICE_V1`. D31's exact bundle is ACCEPTED with campaign
`9b2a000e-3adc-50f4-ab47-2aa90665e3c9`, bundle
`f01a39a7-0a65-55bb-9d38-608b1ce0bd21`, bundle SHA
`94870e0e0e10de16f7e98e7cfea2e2c84458a15e6f1d2665cd8a5dc7e404fc11`, result
`NONE_QUALIFIES`, and retained control `BASE_MA35_50_V1` / candidate
`21158358-75be-5597-b940-5bccdda1429c`. D32 is ACCEPTED / CLOSED: strategy
math parity, research-binding integrity, and live data-basis parity passed;
the 2,516 comparisons had zero mismatches. The former
`DATA_BASIS_MISMATCH` blocker is closed.

## Consumed D33 incident

D33's one real read-only attempt is CONSUMED / BLOCKED / NO RETRY. Preserved
evidence:
`F:\\AI\\temp\\arch147-d33-alpaca-observation-576b4b5c8f7b41548df7b822c44c74de\\evidence.json`;
SHA-256 `b767727712e4634950be8a6ba8f43522910d037987824ad33cb7c20c8eab95ec`,
1,999 bytes; observation `2026-11-04T23:59:08.218729Z`; credentials `1`;
provider requests `1`; selected sessions `60`; production, broker,
runtime-binding, campaign, and FINAL_HOLDOUT mutation counts are all `0`.
The exact provider rejection subtype is unavailable because D33 discarded it.
The request end exceeded observation through end-of-calendar-day semantics;
this is a source-contract defect, not proof of the provider's exact rejection
cause. D33's exact request target is preserved in the validation ledger.

## Accepted D34 observation and stop conditions

The corrective D34 child changes only attempt-accounting/evidence truthfulness
and focused tests/docs. The additive D34 source derives one exact published
regular close after selecting the 60 completed XNYS sessions and before
credential/provider construction. That same cutoff is used for the request and
`CompletedSignalInputs`; it never uses next midnight, end-of-calendar-day,
observation-as-substitute, silent subtraction, provider fallback, or a changed
session set. D34's separately named entry point is
`trading_bot.live_prototype.alpaca_signal_recovery_operator`, with evidence
schema `arch147-d34-alpaca-signal-observation/v1`. The old D33 CLI is retired
before credentials/provider access; `--help` remains effect-free.

D34 source admission and the mapped feature FULL completed before the
separately labeled read-only observation. The accepted evidence is
`F:\\AI\\temp\\arch147-d34-alpaca-observation-84d32fb2af5045e7a661a77259b690fb\\evidence.json`,
2800 bytes, SHA-256
`7c6f2d391cbb3141405e3252efcfcd94db18b8e81083d947d778310bfe49464b`.
Schema: `arch147-d34-alpaca-signal-observation/v1`; status READY; reason
`D34_ALPACA_SIGNAL_INPUTS_READY`; observation timestamp
`2026-11-05T05:28:41.664723Z`.

The observation consumed exactly one credential read and one provider call, with
automatic retry FORBIDDEN. The exact one-request target is
`GET /v2/stocks/bars?symbols=SPY&timeframe=1Day&start=2026-08-12T04%3A00%3A00.000000Z&end=2026-11-04T21%3A00%3A00.000000Z&limit=60&adjustment=all&asof=-&feed=sip&currency=USD&sort=asc`.
It selected 60 sessions from 2026-08-12 through 2026-11-04. Response-body
bytes were 6702 with SHA-256
`296c9e89dd2f48d47b1ca3b071411d6e8509ca769fc92e433be19696bbf68c94`;
provider request-ID digest was
`6384000426f7d007ed9391b81bef6beb2ba40a5193cf94dd30a2a58fb63ae15f`; and
the `CompletedSignalInputs` digest was
`8b6d4f88012da820890cb5070de975c1d02504aeb432939a2e954d9bf9dfecb0`.
No raw request ID or credential material is retained.

The D34 attempt is CONSUMED SUCCESSFULLY / NO RETRY. Production, broker,
runtime-binding, campaign, order, paper, live, and `FINAL_HOLDOUT` effects are
all zero. The observed BASE_MA35_50_V1 BUY/HOLD outputs are signal outputs only;
they do not authorize an order or grant live eligibility.

At the L40 closeout, its original L41-L43 dependency plan was the accepted
baseline and Q61 had not yet run. Q61 was accepted later; this passage records
the earlier L40 state. No live-readiness label or paper-soak milestone is
granted and `FINAL_HOLDOUT` remains sealed.

The old P6 preflight is historical predecessor context, not the current next
operator action and not the D33/D34 signal-data path. It grants no retry.
