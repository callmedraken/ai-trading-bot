# AI Trading Bot - Project Status

## Current milestone — Bot 1 PM clock-skew guard & immediate cash deployment (`d0bef9e8`) & Bot 2 Path A (`E1c_All24`) dual-bot coexistence

Both standalone Windows desktop bots now operate in **50% / 50% co-resident
production mode** on the shared Robinhood MCP limited-margin account
(`f377529245bd`, `$0` margin borrowing) with bidirectional
`SharedOrderOwnershipRegistry` reconciliation
(`F:\AI\portfolio-manager-state\shared-order-registry\shared_order_ownership.sqlite3`):

- **Bot 1 — Portfolio Manager (`src/trading_bot/portfolio_manager/`, `F:\AI\PortfolioManager\PortfolioManager.exe`):**
  Certified on `develop` through `d0bef9e84db01bff6db3f333a7950f2ca2744dfa`
  (hosted Bot 1 CI `52850718047` 100% green, `1,196/1,196` Bot 1 tests):
  - **Broker Clock-Skew Guard & Blocked-Order Alerting (`d0bef9e8`):**
    Added `align_decision_clock_for_broker_skew()` (`<= 10 s` bounded skew
    alignment, zero slippage impact; `> 10 s` still fails closed) across
    `live_shadow_capture.py`, `supervised_pilot_cli.py`, and
    `application_service.py` so 1–3 s Windows NTP drift behind Robinhood's
    quote server clock never triggers false `STALE_PRICE` /
    `PRICE_SOURCE_CONFLICT` order blocks; added `blocked_leg_count` /
    `blocked_leg_reasons` reporting and `WARNING` Discord alerts in
    `gui_autonomous_live_loop.py`.
  - **Deposit/Withdrawal Rebalancing (Policy 1b Asymmetric Deadband) & Shared-Symbol Isolation (`c86d979b`–`5f97ae86`):**
    Upgraded `pm_shadow_strategy.py` to Policy 1b asymmetric drift handling:
    any available uninvested cash deploys immediately into underweight active
    month-end target ETFs (no buy deadband, subject to `$1.00` minimum
    fractional notional and `RiskPolicy` caps) while keeping the `5%`
    overweight deadband on `REDUCE` trims so daily price drift causes zero
    taxable churn; added read-only `load_bot2_open_lot_quantities()` in
    `bot_isolation.py` (`intraday_bot.sqlite3`, `status='OPEN' AND
    shadow_only=0`) so Bot 1 subtracts Bot 2's live shares on any overlapping
    symbol (e.g., `SMH`) before sizing or trimming.
  - **v1.1 Analytics, Coexistence & Graduation (`16325ef4`–`bc7db0fe`):**
    `SPY` buy-and-hold edge tracker, weekly after-hours AI research,
    Diagnostics log parity with PST timestamps, `PM-COEXIST-1` automatic
    Bot 2 budget reserve (`auto_bot2` from `bot2_preferences.json`), modernized
    Activity tables with Bot 1/Bot 2 order ownership, `SCALED_PORTFOLIO`
    percentage-of-equity graduation caps with explicit `Save caps` action,
    Holdings value/weight columns, `[BOT 1 PM]` Discord alerts, NYSE
    early-close & holiday-week propagation, and table/log scroll-wheel
    containment.
  - **Live Reliability & Holiday/Multi-Bot Hardening (`e21d82be`–`58357caf`):**
    Fixed pre-open health check (`_run_live_shadow_refresh`) and sibling call
    signatures backed by a permanent AST call-signature invariant test
    (`5,635+` direct `trading_bot.*` calls); extended `live_shadow_capture.py`
    to quote held peer-bot positions (`GLD`, `TLT`) while scoping strategy
    signals strictly to Bot 1's 14-ETF `strategy_k` universe; persisted
    `Local UI poll interval` (`research_interval_seconds`) and wired a
    dedicated read-only `QTimer` (`_live_poll_timer`, `30 s` floor, `0`
    orders) with `shadow-refresh-*` retention pruning (`keep=20`); guarded
    holiday/weekend `TradingWindowAssessment(session_date=None)` in
    `_render_diagnostics()` and ordered `QThreadPool.start()` ahead of
    `_refresh()` with `setAutoDelete(False)`.

- **Bot 2 — Intraday Bot (`src/trading_bot/intraday_bot/`, `F:\AI\IntradayBot\IntradayBot.exe`):**
  Following Arch 153 intraday research (`2016–2023` development, `2024–2026` sealed
  holdout) and a clean 10-year (`2017–2026`) apples-to-apples allocation audit vs.
  Bot 1 PM (`strategy_k`) and `SPY`, **Bot 2 (`src/trading_bot/intraday_bot/`)**
  has locked its production strategy and completed its standalone Windows desktop
  application through `develop` commit `278af743b232a792f6efe123f96558ce5be31c9c`
  (24/7 wall-clock watchlist auto-refresh with live `NEXT MM:SS` countdown,
  Open Lots `Current Price` column refreshed 24/7 from live Robinhood regular
  and extended/24h quotes, dated `[YYYY-MM-DD HH:MM:SS ET]` Activity Log,
  9-column Daily Cycle History) plus modernized repo-wide path-routed CI
  (`.github/workflows/ci.yml` + `scripts/ci_router.py` + `scripts/admit_bot.py`,
  replacing retired legacy `checkpoint-source-gates.yml`, `bot-scoped-gates.yml`,
  and `gui-source-gates.yml`) while leaving **Bot 1
  (`src/trading_bot/portfolio_manager/`) 100% untouched**:

- **Locked Strategy — Path A (`E1c_All24`, `BOT2_PATH_A_ETF_IBS_V1`):**
  - Diversified 24-ETF `IBS <= 0.20` mean reversion, 4 equal slots (fractional
    shares enabled by default down to `$1.00` min notional, matching Bot 1's
    Robinhood MCP contract; whole-share opt-out available), `15:50 ET`
    pre-close decision window, exit on `current_price > prior_day_high` or
    `trading_days_held >= 5`, 100% long-only `<= 1.0x` (obeys all v1 safety
    rules: no margin, no shorting, no options).
  - Recommended account split: **`50%` Bot 1 PM (`strategy_k`) / `50%` Bot 2
    Path A** (`+18.23%` CAGR @ 2 bps / `+15.89%` @ 5 bps over `2017–2026`,
    `10/10` positive years, `214d` max underwater, `100%` 5y rolling win rate
    vs. `SPY`).
- **Isolated Multi-Bot Execution & Data (`src/trading_bot/intraday_bot/`):**
  - Pure deterministic `path_a_strategy.py` (`Decimal` fixed context, `UUID5`
    intents, `±5 bps` collar, `15 bps` spread guard), isolated WAL SQLite lot
    ledger (`F:\AI\intraday_bot_data\intraday_bot.sqlite3`), `path_a_runner.py`
    with `SharedOrderOwnershipRegistry` reconciliation, fail-closed unknown
    order & `broker_qty < bot2_shares` lot-shortfall guards, and Bot-2-only
    emergency kill switch / flatten.
  - Live Alpaca 24-ETF snapshot fetcher (`path_a_data.py` via Windows
    Credential Manager, with automatic `sip` + real-time `iex` hybrid fallback
    for free-tier recent-SIP 403, `next_page_token` pagination, and ET `09:30`
    open) + `robinhood_path_a_adapter.py` (strictly requires
    active `agentic_allowed=True` Robinhood MCP account, failing closed on
    non-agentic brokerage accounts; strictly read-only
    `RobinhoodCurrentReadTransport` in `READ_ONLY_SHADOW` reading `data.total_value`
    equity & 20-symbol batched live quotes; regular-hours quote sanity guard;
    explicit fail-closed `--arm-live` + `--confirm-live-orders` interlock for
    future live use).
- **Polished Desktop Console, Settings Tab & Standalone `.exe`:**
  - Dark/Light PySide6 desktop app (`desktop_app.py`, `path_a_controller.py`,
    `market_schedule.py`, `gui_preferences.py`) with 4 tabs: **`Dashboard`**
    (KPI cards, two-layer US equity holiday / early-close / live Alpaca
    `/v2/calendar` & `/v2/clock` schedule guard that automatically shifts
    decision time to `12:50 ET (Early Close)` on half-days and skips all
    annual & unscheduled special closures, Open Lots + 24-ETF IBS Watchlist),
    **`Performance`** (Bot 2 Path A vs. `SPY` Buy & Hold dual-line chart,
    Return/Alpha/Win-Rate KPIs backed by `path_a_equity_curve` in SQLite),
    **`History`** (Closed Trades + Daily Cycle History), and **`Settings`**
    (isolated `[BOT 2 INTRADAY]` Discord alerts in Windows Credential Manager
    `AI_TRADING_BOT_BOT2_DISCORD_WEBHOOK_V1`, capital allocation/cap,
    whole-share opt-out, watchlist auto-refresh interval, theme, read-only
    Robinhood probe + OAuth reconnect, Windows login disarmed startup toggle,
    and hover-wheel protection), a dedicated **`B2` Windows system tray &
    taskbar icon** (`QSystemTrayIcon`, live tooltip, quick menu,
    minimize-to-tray while loop is active, and cycle toast notifications),
    in-app supervised **Arm Live Trading / Disarm to Shadow** Yes/No
    confirmation modal (always boots disarmed in `READ_ONLY_SHADOW`), composite
    live Robinhood MCP transport (`RobinhoodCurrentReadTransport` +
    `RobinhoodLimitOrderLiveTransport`) with live fill polling, available-cash
    guard, mode-isolated daily runs/equity curves, Bot 1-matched Windows
    resilience (`windows_resilience.py`: atomic armed-session crash marker,
    startup `UNEXPECTED_SHUTDOWN_DISARMED` Discord `WARNING` alert, durable
    `path_a_lifecycle_events` SQLite audit log, and market-hours
    `Bot2WindowsSleepGuard`), early-close-aware regular-hours quote guard,
    wall-clock market-hours watchlist auto-refresh with live status header and
    Open Lots `Current Price` column, and Bot 1 / Bot 2 co-resident
    `SharedOrderOwnershipRegistry` alignment at
    `F:\AI\portfolio-manager-state\shared-order-registry\shared_order_ownership.sqlite3`.
  - Standalone PyInstaller packaging (`launcher.py`, `build_standalone.py`)
    targeting `F:\AI\IntradayBot\IntradayBot.exe` (separate process, single-
    instance lock, `F:\AI\intraday_bot_data`).

All 79 immutable protected custody files, 4 account-scope transcripts, and 22
retained registered worktrees remain untouched.

First `LIVE_ARMED` execution cycle completed cleanly on `2026-12-24` (`12:50 ET`
Christmas Eve early close: `GLD`, `SMH`, `TLT` filled and registered in both
`intraday_bot.sqlite3` and `shared_order_ownership.sqlite3`). Next: run the
rebuilt `F:\AI\IntradayBot\IntradayBot.exe` (`eea9d74f`) for Monday `2026-12-28`
`15:50 ET` and retire the temporary feature worktree when ready.

## Historical milestone — BOT2-ISOLATION-CORE-Q1 Bot 1 unattended baseline sync and Bot 1 / Bot 2 multi-bot isolation contract

Bot 1 (`portfolio_manager`) has completed its unattended desktop operational
series through `5659892bf855c943fc7f92dbe226919aa1cbd8d0` (`PM-RESEARCH-DAEMON-Q1`,
`PM-LIVE-GRADUATION-Q1`, `PM-DESKTOP-OPS-Q1`, `PM-LIVE-LIFECYCLE-Q1`,
`PM-AUTONOMOUS-LOOP-Q1`, and `PM-UNATTENDED-1` through `PM-UNATTENDED-4`:
continuous armed live supervisor, two-phase rebalance, dust control, settlement
guard, fractional fills, intraday fill monitor, drawdown circuit breaker,
after-hours deterministic research daemon, 24/7 Windows resilience, secret-safe
Discord alerts, redacted diagnostics bundle, and standalone Windows `.exe`
packaging).

This source-only Phase 0 milestone (`BOT2-ISOLATION-CORE-Q1`) synchronizes the
coordination baseline and establishes the fail-closed multi-bot isolation
foundation for **Bot 2 (Intraday Trading Bot — Arch 153+)** without weakening
any Bot 1 or historical safety gate (`borrow_allowed=False`,
`short_selling_allowed=False`, `max_gross_exposure_ratio <= 1.0`, zero live
broker calls):

- **Multi-Bot Sleeve & Isolation Contract (`bot_isolation.py`):**
  - Adds `BotId` (`portfolio_manager_bot1`, `intraday_bot2`), `AccountMode`
    (`CASH`, `LIMITED_MARGIN_NO_PDT`), `BotCapitalSleevePolicy` (enforcing
    `borrow_allowed=False`, `short_selling_allowed=False`, unleveraged
    `<= 1.0x` gross exposure, dedicated non-overlapping state roots, and
    deterministic `Decimal` effective-sleeve & peer-cash-reserve calculation),
    and `default_bot2_micro_pilot_sleeve()` (`F:\AI\intraday_bot_data`).
  - Adds `SharedOrderOwnershipRegistry` (account-fingerprint-bound SQLite
    `BEGIN IMMEDIATE` / `PRAGMA synchronous=FULL`, read-only query mode, strict
    cross-bot ownership conflict rejection, zero raw account numbers) so Bot 1
    and Bot 2 can coordinate broker order ownership safely.
- **Peer-Bot Reconciliation Integration (`supervised_execution.py`):**
  - Extends `SupervisedExecutionCoordinator.reconcile_broker_state()` with an
    opt-in `peer_bot_order_ids` parameter (default `None`, preserving exact
    existing behavior) and `ReconciliationGateReport.peer_bot_order_ids` so
    verified peer-bot orders do not trigger false `OUT_OF_BAND_OR_UNKNOWN_ORDERS`
    halts while manual (`EXTERNAL`), uncertain, and unverified orders still fail
    closed.

All 79 immutable protected custody files, 4 account-scope transcripts, and 22
retained registered worktrees remain untouched.

Next: after focused verification, prepublication admission (`ops.ps1 admit`),
hosted FULL certification, and exact-SHA `develop` fast-forward, begin
**Phase 1 (`ARCH153-DATA-ENGINE-Q1`)**: freeze the 28-symbol hybrid intraday
discovery universe (12 sector/factor ETFs + 16 pre-2016 large-cap equities),
sparse Parquet data custody (`2016–2023` development; `2024+` sealed), and
two-stage fast-screen / exact-`Decimal` parity research engine. Live trading
for Bot 2 remains NO-GO until holdout qualification, shadow burn-in, and
separate owner authorization are complete.

## Historical milestone — PM-LIVE-SCHEMA-FIX-Q1 live Robinhood MCP schema verification and Portfolio Manager limit-order live transport

Building on accepted `PM-INCOME-RECONCILE-Q1`
(`d3c8e882aec44330e3ced5717a86379b1b8c325a` / tree
`07e4d3248f4470600155ee5f22f443cd018b62a2`, feature FULL `48049684285`, develop
`48050866197` SUCCESS with exact reuse), the owner-executed **read-only live
Robinhood MCP `tools/list` schema check** (`orders_placed=0`,
`read_only_tools_list_only=true`, `session_close_error=null`,
`validate_limit_order_schemas_pass=true`, SHA-256
`ac747fc32df481fd24684c7a600ed10c4746df44abd2223a22663452e857ba84`) confirmed:

- `supervised_robinhood_adapter.py` (`validate_limit_order_schemas`,
  `limit_price` input) passed 100% against the live Robinhood MCP server.
- On the live server, `"account_number"` is advertised in `properties` (not in
  `required`, which is `["side", "symbol", "type"]` for `review_equity_order` /
  `place_equity_order` and `["order_id"]` for `cancel_equity_order`).

This source-only milestone (`PM-LIVE-SCHEMA-FIX-Q1`, 2-worker Gemini 4 Neon Low
swarm; `30 passed` across `test_supervised_robinhood_adapter.py` +
`test_supervised_execution.py`, zero changes to historical P6
`robinhood_mcp/current_live_transport.py`):
- Adds `RobinhoodLimitOrderLiveTransport` in `supervised_robinhood_adapter.py`
  (wrapping `open_robinhood_client`, validating live schemas via
  `validate_limit_order_schemas`, preserving active exceptions in `__exit__`,
  and exposing `for_test(session_factory)` for offline tests).
- Updates `RobinhoodLimitOrderExecutionAdapter` to accept both
  `RobinhoodCurrentLiveTransport` and `RobinhoodLimitOrderLiveTransport`.

All 79 immutable protected custody files, 4 account-scope transcripts, and 22
retained registered worktrees remain untouched.

Next: after hosted FULL certification and exact-SHA `develop` fast-forward (no
recursive docs closeout), run one read-only `RobinhoodLimitOrderLiveTransport`
`discover_required_capabilities()` check (`orders_placed=0`) to confirm
`EXIT_CODE=0` end-to-end before any small-money supervised pilot is authorized.
Live trading remains NO-GO until separately reviewed.

## Historical milestone — PM-INCOME-RECONCILE-Q1 Bot 1 income strategies and pre-live reconciliation fixes

Building on accepted `PM-EXECUTION-HARDEN-Q1`
(`5a3a748c0663d877c238965041919f43ca9e5c78` / tree
`1df1e925d02e2537ef74525f2ed4fec3968703ed`, feature FULL `48027642342`, develop
`48028882019` SUCCESS with exact reuse), this source-only milestone (executed
via a 4-worker Gemini 4 Neon Low swarm + independent verifier + coordinator
review; `962 passed` in `tests/portfolio_manager`) completes Bot 1's selectable
income/growth strategies and closes the last two pre-live reconciliation gaps
while keeping frozen A149 untouched and live trading gated
(`live_order_dispatch_enabled=False` default, zero live broker calls):

- **Pre-Live Reconciliation Fixes (`risk.py`, `shadow_preview.py`):**
  - Added opt-in `RiskPolicy.max_price_source_divergence_bps` (default `None`
    preserving exact equality for all existing callers) so live cross-provider
    position mark prices (Robinhood) vs `16:00 ET` close (Alpaca) can reconcile
    within an explicit bps tolerance without false `PRICE_SOURCE_CONFLICT`.
  - Added optional `known_bot_broker_order_ids` to
    `build_shadow_observation_from_account_scope_payloads` so locally verified
    non-manual bot orders map to `OrderOwnership.BOT` while manual orders stay
    `EXTERNAL` and unverified orders remain fail-closed `UNKNOWN`.
- **Bot 1 Income & Growth Strategies (`pm_shadow_strategy.py`, `application.py`):**
  - Added `LOW_TURN_DUAL_TREND_INCOME_V1` (`low_turn_dual_trend`: `50% SPY` +
    `50% QQQ` 200-day SMA trend -> `max_63d(SHY, IEF)`) and
    `DUAL_SLEEVE_TREND_SECTOR_MOMENTUM_V1` (`strategy_k`: `50% QQQ` 200-day SMA
    -> `max_63d(SHY, IEF)` + `50%` Top-3 `12-1m` sector+`SMH` momentum with
    default `rank_buffer=2` and `SPY < SMA(200)` bear guard), both with
    optional `withdrawal_reserve_fraction` (`--withdrawal-reserve-pct 0..50`)
    for monthly cash-withdrawal reserves. Frozen A149 and `balanced_top3`
    remain unchanged.

All 79 immutable protected custody files, 4 account-scope transcripts, and 22
retained registered worktrees remain untouched.

Next: after hosted FULL certification and exact-SHA `develop` fast-forward (no
recursive docs closeout), run one separately reviewed **owner-executed read-only
live mutation-schema check** (`tools/list` confirmation of `review_equity_order`
/ `place_equity_order` / `cancel_equity_order` on your live Robinhood MCP
server, zero orders placed) before any small-money supervised live order is
ever authorized. Live trading remains NO-GO until separately reviewed.

## Historical milestone — PM-EXECUTION-HARDEN-Q1 live-safety hardening, official Robinhood MCP schema alignment, and balanced strategy upgrade

Building on accepted `PM-AUTONOMOUS-DESKTOP-Q1`
(`0237d29363de2c7556a686bd8b3f142508619e00` / tree
`2d2d0594ceae60cecad5a18dc94c0ea1ab5c4991`, feature FULL `48020607839`, develop
`48021831818` SUCCESS with exact reuse), this source-only hardening sprint
(executed via a 5-worker Gemini 4 Neon Low swarm + coordinator review) resolves
all critical/high live-safety defects, aligns the Robinhood limit-order adapter
with verified public official Robinhood MCP `tools/list` schemas, and upgrades
the exploratory balanced strategy while keeping frozen A149 untouched and live
trading gated (`live_order_dispatch_enabled=False` default):

- **Official Robinhood MCP Schema Alignment & Execution Safety
  (`supervised_execution.py`, `supervised_robinhood_adapter.py`):**
  - Aligned `RobinhoodLimitOrderExecutionAdapter` with verified official
    Robinhood MCP schemas (`limit_price` instead of `price`, nested
    `data.order.id` / `data.order.state` response normalization, unsupported
    `required`-field rejection, and single-session `with self._transport:` per
    operation).
  - Closed the `RESERVED` crash window (`_has_ambiguous_hold()` now treats
    `status IN ('AMBIGUOUS_HOLD', 'RESERVED')` as active holds), added
    `BaseException` / `mark_submitted()` failure latching, `response["status"]`
    rejection handling (`mark_rejected()`), `observation_snapshot_id` +
    freshness (`maximum_observation_age`) + coverage completeness + open
    commitment deduction, pre-trade `review_equity_order()` with blocking
    `order_checks` checks, emergency `cancel_open_bot_orders()`, and read-only
    SQLite queries (`PRAGMA query_only = ON`).
- **Balanced Strategy Upgrade (`pm_shadow_strategy.py`):** Decoupled
  `BalancedShadowAllocation` ceilings to respect `RiskPolicy` (supporting up to
  `90%` invested / `10%` cash when configured while keeping default `75%`/`25%`
  backward-compatible), added deterministic trailing-60d `inverse_volatility`
  weighting, `rank_buffer` turnover reduction, and `limit_price_collar_bps`
  marketable-limit cash reservation. Frozen A149 remains untouched.
- **Runtime & Desktop Hardening (`autonomous_runtime.py`,
  `application_service.py`):** Persisted `last_completed_session` across
  restarts in `EquityCurveStore`, added thread lock around `run_cycle()`, set
  `reconciliation_clean=False` when `coordinator is None`, switched reads to
  read-only SQLite, cached `kill_switch_state` off the 250 ms Qt UI thread, and
  gated `PortfolioManagerApplicationService.start()` on engaged kill switch or
  expired OAuth token.

All 79 immutable protected custody files, 4 account-scope transcripts, and 22
retained registered worktrees remain untouched.

Next: after hosted FULL certification and exact-SHA `develop` fast-forward (no
recursive docs closeout), run one separately reviewed **owner-executed read-only
live mutation-schema check** (`tools/list` confirmation of `review_equity_order`
/ `place_equity_order` / `cancel_equity_order` on your live Robinhood MCP
server, zero orders placed) before any small-money supervised live order is
ever authorized. Live trading remains NO-GO until separately reviewed.

## Historical milestone — PM-AUTONOMOUS-DESKTOP-Q1 Architecture 147 desktop scheduler, OAuth expiry diagnostics, equity curve store, and SQLite backup verification

Building on accepted `PM-SUPERVISED-PILOT-Q1`
(`ec3b40eae1f947220c71b77581e8c22ea9086427` / tree
`18a3a3e6572341f0c85695596d51e015134e897f`, feature FULL `48011192532`, develop
`48012297693` SUCCESS with exact reuse), this source-only milestone completes
the Architecture 147 manual-Start -> unattended-loop -> manual-Stop desktop
operational foundation (zero self-update/hot-reload, `dispatch_authorized=False`
enforced, zero live broker orders):

- **Autonomous Desktop Runtime (`autonomous_runtime.py`):** Adds
  `evaluate_oauth_token_expiry()` (`FRESH` / `EXPIRING_SOON` / `EXPIRED`),
  account-namespaced SQLite `EquityCurveStore` (`BEGIN IMMEDIATE`,
  `PRAGMA synchronous=FULL`, strictly monotonic timestamps, context-independent
  cumulative portfolio vs benchmark return series), `AutonomousDesktopScheduler`
  (`NYSEMarketCalendar` latest-closed-session & month-end detection,
  per-session deduplication, fail-closed kill-switch -> OAuth-expiry ->
  reconciliation-hold gating, unconditional `dispatch_authorized=False`), and
  `verify_state_backup_integrity()` (read-only SQLite online backup +
  `PRAGMA integrity_check` + SHA-256 manifest without mutating source DBs).
- **Desktop OAuth Expiry Diagnostics (`application_service.py`,
  `operational_window.py`):** Adds optional `oauth_expires_at_utc` monitoring
  and `equity_curve_points` snapshot fields to
  `PortfolioManagerApplicationService` / `PortfolioManagerSnapshot`, and adds
  `pmOAuthExpiryStatus` on the Diagnostics page (`FRESH`, `EXPIRING_SOON`,
  `EXPIRED`, or offline/synthetic default).

All 79 immutable protected custody files, 4 account-scope transcripts, and 22
retained registered worktrees remain untouched.

Next: after hosted FULL certification and exact-SHA `develop` fast-forward (no
recursive docs closeout), all five Architecture 147/152 desktop source
milestones are complete! Remaining live-broker qualification before any
real-money supervised order: one separately reviewed **read-only live mutation
schema check** confirming Robinhood MCP's actual `review_equity_order` /
`place_equity_order` limit-order properties (`quantity`, `price`, `ref_id`),
plus explicit owner live-mode authorization under a small-money cap. Live
trading remains NO-GO until separately reviewed and accepted.

## Historical milestone — PM-SUPERVISED-PILOT-Q1 Robinhood limit-order adapter, desktop kill switch, and 8-major-ETF supervised rehearsal

Building on accepted `PM-EXECUTION-QUAL-Q1`
(`da7955110cc89bbfe3278b260da48e9c7f115368` / tree
`dda118ac779e46dcdab719d4cb1182cab13014ba`, feature FULL `48004580999`, develop
`48005712388` SUCCESS with exact reuse), this source-only milestone delivers
the concrete whole-share limit-order adapter over `RobinhoodCurrentLiveTransport`
and wires the durable Kill Switch and configurable `--universe` into the
PySide6 desktop (zero live broker calls, `live_order_dispatch_enabled=False`
default):

- **Robinhood Limit-Order Execution Adapter (`supervised_robinhood_adapter.py`):**
  Adds `validate_limit_order_schemas()` (requiring `quantity`, `price`, `type`,
  `market_hours`, `time_in_force`, `ref_id` on `review_equity_order` /
  `place_equity_order` and `order_id` on `cancel_equity_order`) and
  `RobinhoodLimitOrderExecutionAdapter` implementing `BrokerExecutionTransport`
  over `RobinhoodCurrentLiveTransport` with SHA-256 fingerprint-bound account
  resolution, raw-account redaction, and offline integration tests across all 8
  major ETFs (`SPY, QQQ, IWM, EFA, EEM, TLT, GLD, PDBC`).
- **Desktop Kill Switch & `--universe` CLI (`application.py`,
  `application_service.py`, `operational_window.py`):** Adds `--universe` for
  `--mode shadow` (defaulting to the 8 major ETFs, rejecting non-shadow use),
  optional `supervised_coordinator` attachment on
  `PortfolioManagerApplicationService` (`kill_switch_state()`,
  `engage_kill_switch()`), and Risk & Safety Kill Switch controls
  (`pmKillSwitchStatus`, `pmKillSwitchButton` with `QMessageBox.warning`
  confirmation, persisting durably across restarts).
- **Real `2026-12-07` 8-Major-ETF Offline Rehearsal:** Verified end-to-end
  offline from admitted `2026-12-07` packet `4af21475-9386-5fca-a866-deee12a57323`
  -> `BalancedTop3ShadowStrategyPipeline` (`PDBC 25%`, `EEM 25%`, `QQQ 25%`,
  `Cash 25%`, `+15.11%` vs `SPY`) -> `SupervisedExecutionCoordinator` +
  `RobinhoodLimitOrderExecutionAdapter` (over fake `RobinhoodCurrentLiveTransport.for_test`,
  zero live orders) -> durable Kill Switch halt.

All 79 immutable protected custody files, 4 account-scope transcripts, and 22
retained registered worktrees remain untouched.

Next: after hosted FULL certification and exact-SHA `develop` fast-forward (no
recursive docs closeout), Milestone 5 (**`PM-AUTONOMOUS-DESKTOP-Q1`**) or a
separately reviewed **live Stage 2 mutation-schema check** (`tools/list` check
of live `review_equity_order` / `place_equity_order` `quantity` + `price`
properties) before any real small-money supervised order can ever be authorized.
Live trading remains NO-GO until separately reviewed and accepted.

## Historical milestone — PM-EXECUTION-QUAL-Q1 supervised execution safety layer and configurable balanced equity/ETF universe

Building on accepted `PM-SHADOW-DESKTOP-Q1`
(`b9b86af149bfccfcef09bc9767b1af56a2884af2` / tree
`a6b7243475c18a371a3f1b586c2fb6103509ba34`, feature FULL `47999162523`, develop
`48000172967` SUCCESS with exact reuse), this source-only milestone advances
toward a balanced-portfolio desktop trading bot targeting S&P 500
outperformance without hardcoded ETF constraints, while preserving all safety
and live-trading gates (`live_order_dispatch_enabled=False` default, zero live
orders):

- **Supervised Execution Safety, Durable Intent / No-Resend, Kill Switch &
  Reconciliation (`supervised_execution.py`, `state_maintenance.py`):** Adds
  `SUPERVISED_EXECUTION_STATE_ROOT`, `SupervisedExecutionPolicy` (default
  disarmed `live_order_dispatch_enabled=False`, small-money notional cap,
  whole-share limit orders only, monotonic-ns approval TTL, configurable
  approved symbol set), account-namespaced SQLite `SupervisedExecutionStore`
  (`BEGIN IMMEDIATE`, `PRAGMA synchronous=FULL`, pre-dispatch atomic
  reservation, single-use no-resend interlock, durable `AMBIGUOUS_HOLD` across
  restarts, monotonic partial-fill tracking, durable kill switch), and
  `SupervisedExecutionCoordinator` with `reconcile_broker_state` (detecting
  out-of-band/manual/unknown orders, working partial fills, unsettled sell
  proceeds, and broker-vs-local equity drift). Source-only over injected fake
  transport; no live broker calls.
- **Configurable Balanced Equity/ETF Universe (`operational_market_inputs.py`,
  `pm_shadow_strategy.py`):** Adds `validate_operational_universe` (up to 20
  owner-configured ordinary equities/ETFs, preserving `OPERATIONAL_UNIVERSE`
  default and exact `2026-12-07` packet UUID
  `4af21475-9386-5fca-a866-deee12a57323`), CLI `--universe` /
  `--allow-custom-universe`, generalized balanced multi-asset/equity shadow
  allocator (`compute_balanced_top3_shadow_allocation`,
  `BalancedTop3ShadowStrategyPipeline`, `BalancedTop3ShadowEvaluationPipeline`)
  across arbitrary valid universes with descriptive S&P 500 (`SPY`) relative
  momentum diagnostics (`benchmark_momentum_score`,
  `selected_average_momentum`, `relative_momentum_vs_benchmark`), while keeping
  frozen `A149` strictly pinned to `OPERATIONAL_UNIVERSE`.

All 79 immutable protected custody files, 4 account-scope transcripts, and 22
retained registered worktrees remain untouched.

Next: after hosted FULL certification and exact-SHA `develop` fast-forward (no
recursive docs closeout), inspect the actual Robinhood MCP limit-order
`review_equity_order` / `place_equity_order` / `cancel_equity_order` schemas
(from the quarantined Stage 2 metadata surface) and wire a bounded supervised
small-money pilot adapter (`PM-SUPERVISED-PILOT-Q1`) behind explicit owner
approval and the new kill-switch / reconciliation / no-resend interlocks. Live
trading remains NO-GO until separately reviewed and accepted.

## Historical milestone — PM-SHADOW-DESKTOP-Q1 end-to-end disarmed shadow desktop and exploratory balanced top-3 cross-asset sleeve

Building on admitted `2026-12-07` dual-basis operational market inputs
(`4af21475-9386-5fca-a866-deee12a57323`, closeout
`49292d3c975f13d74a3d96f6fef9bd35a987d739`, feature docs `47993798811`, develop
docs `47993920648`), this source milestone completes end-to-end disarmed
`READ_ONLY_SHADOW` desktop execution (`--mode shadow`) and adds a strictly
separate exploratory balanced multi-ETF shadow sleeve:

- **Shadow Observation Source & State Namespace (`shadow_preview.py`,
  `state_maintenance.py`):** Adds `OPERATIONAL_SHADOW_STATE_ROOT`, strict JSON
  loader `load_shadow_observation_from_json` (rejecting duplicate keys and
  NaN/Infinity), and fail-closed `ShadowObservationSource` (supporting
  in-memory `ShadowPortfolioSnapshot`, `--shadow-observation-json`, or a
  deferred read-only `provider_callback`, with zero credentials or network
  access at construction).
- **Desktop Evaluation Pipelines & Exploratory Balanced Top-3 Sleeve
  (`pm_shadow_strategy.py`):** Adds `A149ShadowEvaluationPipeline` (adapting
  frozen A149 top-1 `A149ShadowStrategyPipeline` to `EvaluationPipeline`) and
  a strictly separate exploratory balanced allocator
  (`BALANCED_TOP3_CROSS_ASSET_ROTATION_V1`, `EXPLORATORY_UNCONFIRMED_SHADOW_ONLY`,
  `live_trading_approved=False`, `confirmation_report_id=None`): selects up to
  top-3 positive 12-1m momentum ETFs at `25%` each (max `75%` invested, `>= 25%`
  cash reserve), aligning naturally with unchanged default `RiskPolicy()`
  (`25%` max position / `75%` max exposure / `10%` min cash reserve) without
  relaxing risk caps or claiming frozen A149's `2024–2025` confirmation.
- **Desktop CLI & Window Wiring (`application.py`, `operational_window.py`):**
  Adds `--market-inputs-dir`, `--shadow-observation-json`, and
  `--shadow-strategy a149|balanced_top3` for `--mode shadow` (preserving bare
  `--mode shadow` as `GATED` and rejecting shadow flags on non-shadow modes)
  plus truthful `READ-ONLY SHADOW — DISARMED` / read-only provenance display
  while keeping `QUALIFIED_SUPERVISED_EXECUTION` permanently `GATED`.

All 79 immutable protected custody files, 4 account-scope transcripts, and 22
retained registered worktrees remain untouched.

Next: after hosted FULL certification and exact-SHA `develop` fast-forward of
this milestone (no recursive docs closeout), enter **Milestone 2/3**: live
shadow burn-in on your real `2026-12-07` packet + broker execution/reconciliation
schema qualification (`PM-EXECUTION-QUAL-Q1`) before any supervised small-money
pilot. Live trading remains NO-GO.

## Historical milestone — PM-SHADOW-PREVIEW-Q1 live operational market inputs admitted, offline A149 shadow signal computed, and worktrees retired (31 -> 22)

`PM-SHADOW-PREVIEW-Q1` executable HEAD `ad29140f2589687bab497fb405a9b0187177d1ef`
/ tree `133ffe9cf8311ac5165bab89eacb3513c8495828` was accepted and fast-forward
integrated: feature FULL `47963414084` and develop `47964507223` terminal
SUCCESS attempt 1 with exact feature certification reuse
(`DEVELOP_CERTIFICATION_REUSE=True`, `REASON=exact_feature_certification`,
9/9 lanes, authenticated active coverage, 11 retained artifacts).

Actual owner operational dual-basis Alpaca market-input acquisition for
valuation session `2026-12-07` (`as_of_utc=2026-12-08T05:19:00+00:00`) succeeded
and passed offline admission (`shadow_market_inputs_admitted=true`,
`live_trading_approved=false`, `provider_signature_claimed=false`,
`raw_responses_retained=false`): 16/16 single-page SIP requests (8
`adjustment=all` spanning `2025-11-26` through `2026-12-07`, 258 sessions/ETF;
8 `adjustment=raw` for `2026-12-07`), packet UUID
`4af21475-9386-5fca-a866-deee12a57323`, manifest UUID
`cd385eed-cf1d-54f7-824f-78946fd96134`. All five immutable packet files were
independently verified on disk, extending protected custody from 74 to **79
immutable files** plus 4 account-scope owner transcripts.

Offline disarmed A149 shadow signal (`compute_a149_shadow_signal`,
`signal_identity=9d5a73e3-3707-5014-8dbf-e162105bdcac`, bound to Q2
confirmation pair `e415b7ad-16e1-5e13-a58c-3cef6ee0ca80`,
`signal_date=2026-11-30`, `valuation_session=2026-12-07`): target **`PDBC`**
(`+53.69%` 12-1m momentum, raw close `13.16`; followed by `EEM +17.89%`,
`QQQ +17.00%`, `IWM +16.01%`, `SPY +14.42%`, `EFA +13.76%`, `GLD -3.80%`,
`TLT -6.27%`). Disarmed shadow signal only; no broker dispatch or live
authority.

Reviewed ordinary non-force temporary-worktree retirement completed
(`PASS_WITH_EXCEPTIONS`): registered worktrees reduced `31 -> 29 -> 22`,
7 durable retained refs created (`refs/retired/pm-shadow-20261207/*`), 7 merged
local branches deleted via `git branch -d`, 22 active/dirty/unmerged/custody
worktrees retained (including `pm-windows-backend-prep`, C3-E37, and
17/17 canonical untracked artifacts). Six retired paths retained leftover
ignored cache directories (`Directory not empty` on final unlink); zero force,
prune, clean, recursive deletion, or remote branch deletion was used.

Next: finish docs-only closeout CI and exact-SHA `develop` fast-forward (no
recursive closeout), then choose the next bounded product milestone:
1. **End-to-end disarmed desktop `READ_ONLY_SHADOW` session** (live read-only
   in-memory Q6-class account observation paired with the admitted `2026-12-07`
   dual-basis market-input packet in `operational_window.py`), or
2. **Supervised small-money execution readiness review** (designing the
   separate broker-execution / order-reconciliation / operator-interlock gates;
   live trading remains NO-GO until separately reviewed and accepted).

## Historical milestone — PM-SHADOW-PREVIEW-Q1 source accepted and integrated

Building on accepted live Q6 account-scope observation
(`14caf747bc4c4c94a6c6122b3bf19fc6`, docs closeout
`e992394357d739e60e4c18e526306acdfea0636d`, feature docs `47956413217`, develop
docs `47956587877`), this combined source milestone adds the disarmed,
read-only shadow preview stack and updates the active orchestration workflow
without weakening any historical, synthetic, PM1, PM2A, or live-execution gate:

- **Active workflow delegation (`AGENTS.md`, `docs/AI_DEVELOPMENT_WORKFLOW.md`):**
  Establishes Antigravity (Neon High) as Lead Orchestrator & Reviewer delegating
  disjoint coding/implementation slices to Neon Medium subagents while retaining
  exact-diff review, prepublication admission, hosted CI, exact-SHA fast-forward
  `develop` integration, and protected-boundary gating.
- **Track A (`PM-BROKERAGE-ADOPTION-Q1` — `models.py`, `shadow_preview.py`):**
  Adds `OrderCoverage.ROBINHOOD_ACCOUNT_SCOPE_UNQUALIFIED` (still blocked by
  unmodified PM1/PM2A `evaluate_recommendations`, `to_portfolio_state`,
  `adopt_observation`, and `simulate_leg`), `ShadowObservationAttestation`
  (pinned Q6 helper `q6_accepted_account_scope_attestation()`), pure in-memory
  `build_shadow_observation_from_account_scope_payloads()` (unfiltered ordinary
  orders, strict `ACCOUNT_ECHO_MISMATCH` rejection when present, zero raw
  account numbers persisted), `adopt_shadow_observation()` (supports cash-only
  Q6 shape and positive holdings under strict fail-closed checks), and
  `evaluate_shadow_recommendations()` (`shadow_only=True`, `preview_only=True`,
  `dispatch_authorized=False`).
- **Track B (`PM-OPERATIONAL-MARKET-INPUTS-Q1` & A149 Shadow Strategy —
  `operational_market_inputs.py`, `pm_shadow_strategy.py`):**
  Adds `NYSEMarketCalendar`-backed dual-basis Alpaca daily market-input
  acquisition and offline admission (`adjustment=all` >= 253-session signal
  lookback through `valuation_session` + `adjustment=raw` single-session
  execution quotes, create-once reservation before secrets, `ScopedAlpacaSecrets`
  cleanup in `finally`, zero retries, strict `as_of_utc >= 16:00 ET` close
  cutoff, post-`2026-10-24` support) plus `A149ShadowStrategyPipeline` binding
  accepted Q2 confirmation evidence (`e415b7ad-16e1-5e13-a58c-3cef6ee0ca80`,
  `CONFIRMATION_CANDIDATE_ONLY`), exact 12-1 month momentum parity with
  `arch149_monthly_defensive_rotation.py`, `ShadowStrategyLineage`, and disarmed
  `ShadowRiskPreview` output (`dispatch_authorized=False`).
- **Track C (Desktop shadow mode & `--theme` — `operational_composition.py`,
  `application_service.py`, `application.py`, `operational_window.py`):**
  Wires explicit dual-gate `READ_ONLY_SHADOW` readiness
  (`shadow_observation_attested` AND `shadow_market_inputs_admitted`), preserving
  `GATED` defaults, `READ-ONLY SHADOW — DISARMED` (`authorized=False`) when
  active, permanently `GATED` `QUALIFIED_SUPERVISED_EXECUTION`, and additive
  `--theme light|dark` CLI selection.

All 74 immutable protected custody files, 4 account-scope transcripts, and 31
registered worktrees remain untouched (a reviewed 9-worktree clean/merged
zero-unmerged-reflog retirement manifest is prepared for separate explicit
owner authorization; zero removals performed).

Next: after hosted FULL certification and exact-SHA fast-forward `develop`
integration of this milestone (no recursive docs closeout), owner may
separately authorize (1) one guarded current dual-basis Alpaca operational
market-input acquisition (`operational_market_inputs`), and/or (2) ordinary
non-force retirement of the 9 exact reviewed clean/merged temporary worktrees.
No live broker execution, paper/live order dispatch, scheduler activation, or
`FINAL_HOLDOUT` is authorized.

## Historical milestone — PM-BROKERAGE-ACCOUNT-SCOPE-Q6 actual account-scope observation accepted

Q5-C1 executable HEAD `b749743262a9b90c219bbd86c3acbd14c61eca20` / tree
`76b8453b0b29eaeaceb94792c62b0864a0d64221` was accepted and fast-forward
integrated: feature FULL `47938387636` and develop `47939569669` terminal
SUCCESS attempt 1 with exact feature certification reuse
(`DEVELOP_CERTIFICATION_REUSE=True`, `REASON=exact_feature_certification`,
9/9 lanes max 264 s < 300 s, authenticated active coverage, 11 retained
artifacts).

Actual Q6 owner attempt `14caf747bc4c4c94a6c6122b3bf19fc6` on accepted Q5-C1
source is permanently consumed and **ACCEPTED** for request-bound read-only
account-scope observation: `CAPTURED_FOR_REVIEW /
ACCOUNT_SCOPE_OBSERVATION_COMPLETE`, `accepted=true`, operator exit 0,
114.8568922 s total wall time, live verified `completion-receipt.json`
accepted 27.59 s before the 60 s worker acceptance deadline,
`unresolved_native_resources=0`, worker `EXITED_ZERO`, parent cleanup
`COMPLETE`, source stable after attempt. All four packet byte sizes, SHA-256
hashes, and cross-links plus the clean Q6 owner transcript were independently
verified on disk. Custody extends from 70 to **74 immutable protected files**
plus separately pinned Q3/Q4/Q5/Q6 owner transcripts; all 31 registered
worktrees remain preserved with zero removals.

Q6 verified live against Robinhood MCP over bounded POST SSE
(`account-scope-streamable-http/v2`, `JSON_AND_BOUNDED_POST_SSE_NO_GET`,
`sse_responses_validated=6`, `json_responses_validated=0`,
`validation_stage=COMPLETE`, `rejection_detail=NONE`,
`response_correlation=VERIFIED_FOR_RECEIVED_RESPONSES`, all prohibited
dispatch counters zero):
- `tools/list`: `MATCHED`, 1 page, 5 recognized read tools, 10/10 pinned
  Stage 2 schema SHA-256 digests matched live.
- `get_accounts` (`requests=1, responses=1`): `account_count=2`,
  `eligible_account_count=1`, selected account bound by exact local SHA-256
  fingerprint `f377529245bd1682f382d17b22ac8d55362f7138a4f7fc307593c16847e551cf`.
- `get_portfolio` (`requests=1, responses=1`): `portfolio_values_available=true`,
  `portfolio_echo_observed=false`.
- `get_equity_positions` (`requests=1, responses=1`): `pages=1, rows=0,
  terminal_page_observed=true, account_echo_observed=false`.
- `get_equity_orders` (`requests=1, responses=1`): `pages=1, rows=0,
  terminal_page_observed=true, account_echo_observed=false`.
- `get_equity_quotes` (`requests=0, responses=0`): `fresh=true` (zero position
  symbols to quote).

Q6 establishes request-bound observation only (`adoptable=false`):
`independent_account_corroboration=NOT_PERFORMED`,
`account_exposure=UNQUALIFIED`, `orders.provider_scope=ALL_SOURCE_AND_AGE_COMPLETENESS_UNQUALIFIED`,
`orders.retention_window=UNKNOWN`, and `orders.advanced_orders=OUT_OF_SCOPE`
remain truthfully recorded. Do not replay Q6 or any prior consumed attempt.

Next: finish terminal docs-only closeout CI and exact-SHA `develop`
fast-forward (no recursive docs closeout), then enter bounded read-only
design review for the next product gate: (a) **adoption & read-only shadow
reconciliation boundary** given Q6's live findings (missing provider account
echoes, zero open positions/orders observed, unqualified all-source/all-age
order scope), and/or (b) **current operational market-input (dual-basis
Alpaca daily signal/execution bars) & operational strategy admission** to
connect frozen A149 (`CONFIRMATION_CANDIDATE_ONLY`) to disarmed real-input
shadow risk preview. No account adoption, reconciliation, risk preview,
supervised pilot, order placement, scheduler, `FINAL_HOLDOUT`, or live
trading is authorized. No duplicate local FULL.

## Historical milestone — PM-BROKERAGE-ACCOUNT-SCOPE-Q5-C1 integrated

Q5-C1 executable HEAD `b749743262a9b90c219bbd86c3acbd14c61eca20` / tree
`76b8453b0b29eaeaceb94792c62b0864a0d64221` (feature FULL `47938387636`, develop
`47939569669` SUCCESS with exact feature certification reuse) resolved the
omitted optional non-nullable `data.next` terminal-cursor defect discovered
by consumed Q5 attempt `eeb337bdaff743bb83096261693c9c48` (`AMBIGUOUS /
CURSOR_INVALID`, exit 2, 77.925 s wall time, `unresolved_native_resources=0`).
Q4-C1 executable HEAD `dd24aab77b9518de3d3cb78ffb75b8856cd60ab5` / tree
`04c8c0466964b0f43d1f064f4e9d8349142d210c` (feature FULL `47926039760`, develop
`47927438100`) preceded it. Both Q5 and Q4 remain permanently consumed.

## Historical milestone — PM-BROKERAGE-ACCOUNT-SCOPE-Q4-C1 integrated

Q4-C1 executable HEAD `dd24aab77b9518de3d3cb78ffb75b8856cd60ab5` / tree
`04c8c0466964b0f43d1f064f4e9d8349142d210c` (feature FULL `47926039760`, develop
`47927438100` SUCCESS with exact reuse) added `"attr"` and `"attrs"` to
`_STAGE2_ALLOWED_THIRD_PARTY` after consumed Q4 attempt
`ca8e95b84e11427e9e96187988413b3c` (`AMBIGUOUS / TOOL_READ_FAILED`).

## Historical milestone — PM-BROKERAGE-ACCOUNT-SCOPE-Q3-C3 integrated

Q3-C1/C2 transport corrections remain accepted. Q3-C2 executable HEAD
ac6d32d85a56b1e22a1f786d1d21b2ec3505c9b4 / tree
31e07e9cb2ce3c98b78ea88ff1edac6929cc8920 (feature FULL 47790160261, develop
47792446249) and docs closeout c8ae6002e93f0e14ada35438d8ccf79e255c829f
(feature 47792987881, develop 47793452200) were succeeded by Q3-C3
(`c16244bebfd76a0c650987152dbdac88942e13f1` / tree
`1cf00c8ad8e8e6c993a8dc0ea0e899975a3e25db`, feature FULL `47807606465`, develop
`47809107689` SUCCESS with exact reuse), aligning `_account_scope_authority_material()`
to `arch152-pm-account-scope-authority/v2` and `account-scope-streamable-http/v2`.
Prior Q3 attempt `8883deb0da1f4b7d8c01a1611fdc5a50` remains permanently
consumed and unchanged.

## Historical milestone — PM-BROKERAGE-ACCOUNT-SCOPE-Q2-C1 integrated

Executable HEAD 22ae435cdb20237401aca38f300fe37512eab39c / tree
fba93421141b5d63950f8850431dcee7bf7c107b accepted for source only.
Feature FULL 47762051154 and develop 47769809562 terminal SUCCESS;
exact feature certification reuse verified, nine lanes and authenticated
active coverage passed, eleven artifacts available. Original red
47757237227 preserved; C1 test-only optional-SDK correction accepted.
Owner integration PASS, 61/61 protected files and 31 worktrees retained.

Historical next step: terminal docs-only feature and develop synchronization, then one
separately reviewed owner account-scope attempt with locally derived
selected-account SHA-256, fresh ID, existing fresh token and interactive
consent. Exact schema pins and compatible shapes before dispatch; five
read tools, bounded unfiltered ordinary-equity order feed, JSON-only raw
response correlation. No refresh, reconnect, retry or metadata replay.
Actual provider response compatibility remains unqualified.

Request-bound observation only; independent identity, all-source/all-age
coverage, terminal retention and advanced orders remain unresolved.
No adoption, reconciliation, risk preview, trading or scheduler authority.
A149 remains CONFIRMATION_CANDIDATE_ONLY; current market inputs and
operating strategy admission gated. No FINAL_HOLDOUT, historical replay
or duplicate local FULL.

## Historical milestone — PM-BROKERAGE-METADATA-Q1-C1 actual Stage 2 accepted

Actual Stage 2 attempt 41396c3bfff9422ab9a31de38172396e returned
CAPTURED_FOR_REVIEW / SCHEMAS_CAPTURED_FOR_REVIEW_ONLY, exit 0, live
verified acceptance, 90.9087325 s total operator wall time. One opened
session, one list attempt/page, COMPLETE schema qualification, all five
read-tool schemas, 94 quarantined tools, exact counters and all seven
prohibited dispatch counters zero. Worker exited zero before acceptance
deadline, callback cleanup NOT_REQUIRED, parent cleanup COMPLETE, zero
unresolved native resources. Browser termination NOT_CLAIMED.
Four packet byte lengths and SHA-256 hashes independently reconstructed
from the owner transcript and matched; linked source and receipt verified.
Owner reports prior 57/57 files and 31 worktrees preserved. Add four
accepted metadata files to custody: 61/61 for subsequent operations.

Actual portfolio, position and order schemas require an account argument
but lack account echoes. Position/order cursor shapes are present; coverage,
account binding and actual response semantics remain unqualified.
The existing PM2A read gate requires those echoes and its agentic seven-day
order route is insufficient; do not invoke or relax that route.
Provider status CURRENT_PROVIDER_ORDER_SCOPE_UNQUALIFIED remains.

Historical next step: docs-only closeout integration, then PM-BROKERAGE-ACCOUNT-SCOPE-Q1
read-only source/design review (Astra, no provider or credential access).
Determine whether a separately scoped reader can establish selected-account
binding and all-source open-equity-order visibility with documented
semantics, bounded pagination, advanced-order disposition and truthful
unknowns. No speculative endpoint, no fabricated echo, no promotion of
request correlation to independent account proof. STOP if no supported
route; no actual account/order observation before separate source review
and authorization. Existing metadata attempt consumed; do not repeat.

A149 remains CONFIRMATION_CANDIDATE_ONLY. Current market input and operating
strategy admission, adoption, reconciliation, risk preview, supervised pilot,
FINAL_HOLDOUT, live trading and production/scheduler remain gated.

## Historical milestone — PM-BROKERAGE-METADATA-Q1-C1 integrated

C1 source and certification are accepted and fast-forward integrated at
`6ca81de6ffb48b446ad0ab6f4a664053db35b986` /
`0225e638fdda1b8c1ead7f2f52fe563ba0146ebb`. Feature FULL 47644263930 and
develop 47646809458 terminal SUCCESS; develop exact feature certification
reuse confirmed, no duplicate FULL. Owner reports 57/57 protected files
preserved, 31 registered worktrees retained, no removals.

The first actual Stage 2 metadata attempt is permanently consumed:
AMBIGUOUS / PROVIDER_SESSION_OR_LIST_FAILED, exit 2, zero unresolved native
resources. C1 reproduces and fixes the SDK empty initialize _meta rejection,
preserves metadata-only dispatch and adds sanitized failure attribution.
The original discarded exception is unknown; reproduction is not definitive
incident attribution. Actual metadata was unqualified at this predecessor boundary.

Historical next step: terminal docs-only closeout, guarded feature catch-up and develop FF,
then terminal develop docs acceptance. After independent source/command
review, one fresh contained token-only Stage 2 owner attempt may be offered.
Recheck stored token freshness; no refresh, OAuth, browser, account/order
reads, tools/call or retry. Preserve the 120 s cold preparation and 60 s
acceptance windows, 10 s request cap, 20-page ceiling and mandatory cleanup.
Stage 1 accepted; do not repeat merely for confidence. See current handoff.

A149 remains CONFIRMATION_CANDIDATE_ONLY; current market inputs, operational
strategy admission, account/order scope, adoption, reconciliation, risk
preview and supervised pilot remain gated. No FINAL_HOLDOUT, live trading,
scheduler/production or new historical replay. No new local FULL, source
admission, native synthetic qualification or worktree cleanup.

## Historical milestone — PM-BROKERAGE-OAUTH-Q1 actual Stage 1 accepted

Actual Robinhood initialize-only OAuth readiness returned READY, exit 0,
with token/client information stored, shared freshness policy passed,
one challenge, zero tools/list and tools/call, zero remaining callback
listeners. Browser termination remains NOT_CLAIMED. Owner wall time
90.0912511 s, reservation-to-observation 34.049969 s. Both sanitized
evidence fingerprints independently reconstructed and matched. No repeat
of Stage 1 required while the token remains usable.

At that historical boundary, the next step was docs-only closeout integration,
then one separately authorized Stage 2 contained metadata-only attempt using the existing
token, callback-free worker, no refresh, OAuth, browser, account/order
reads or tools/call. 120 s cold preparation, 60 s acceptance, bounded
metadata pagination and mandatory native ownership cleanup. Token
freshness independently enforced again; no guarantee of provider validity
until calculated expiry. Review actual metadata/schema evidence before
selected-account/order observation.

Historical A149 confirmation candidate remains frozen: BASE +112.07%,
STRESS +111.33%, STRESS maximum drawdown 13.00%, descriptive SPY/QQQ
comparisons exceeded. Research-only, official SPTR unavailable. Current
adjusted signal/raw execution pricing, operating eligibility, adoption,
risk preview and supervised execution remain gated. No FINAL_HOLDOUT,
production, scheduler or trading authority. No additional local FULL,
source admission, synthetic qualification or historical replay.

## Historical milestone — PM-HISTORICAL-Q2 actual confirmation candidate accepted

The frozen A149 monthly defensive rotation passed the actual 2024–2025
confirmation screen with separately acquired daily SIP adjusted-all data.
Both practical research packets admitted: 16,096 warmup bars and 4,016
confirmation bars. Confirmation starts each cost case with 100,000 cash;
BASE +112.06675297%, STRESS +111.32671139%, full STRESS maximum drawdown
12.9956395053%, annual STRESS +31.76983139% (2024) and +60.3756407372%
(2025). Descriptive adjusted-price SPY +47.99422547%, QQQ +53.03969603%;
the strategy exceeded both on that basis. Classification
CONFIRMATION_CANDIDATE_ONLY; no official SPTR benchmark, production or
trading approval. Two-year historical evidence, not a future return
guarantee. Freeze candidate and consumed confirmation; no retuning,
repeat acquisition or additional backtest needed for this screen.

Next: terminal docs-only closeout integration, then independently reviewed
owner Robinhood Stage 1 OAuth readiness, followed by separate Stage 2
contained metadata qualification. Account/order scope, current adjusted
signal and raw execution pricing, operational strategy admission, adoption,
risk preview and supervised execution remain separate gates. Practical
research admission is not the operational strategy facade's eligibility.
No FINAL_HOLDOUT, real-money trading or production/scheduler activation.
Keep intraday separate. Preserve all historical packets, native evidence
and prior worktree custody; no new source admission or FULL for closeout.

## Historical milestone — PM-HISTORICAL-Q1 actual warmup acquisition and replay accepted

Actual Alpaca daily SIP adjusted-all warmup [2016-01-01, 2024-01-01)
acquired with eight successful HTTP requests, 2,012 sessions per ETF,
16,096 bars, no missing sessions or pagination. Owner acknowledged
applicable personal research/retention terms. Replacement dataset is
research-admitted, distinct from the missing original A147 pin. Actual
frozen A149 exploratory replay from 100,000 initial equity returned
186,213.76076575 BASE (+86.2138%) and 182,548.2190980 STRESS (+82.5482%),
41 fills each. These are exploratory results, not independent confirmation,
official S&P 500 outperformance or trading approval. Python exit 0 and
4/4 before/after packet custody; subsequent owner-wrapper STOP was a
wrong JSON field path, not a replay failure. No repeat required.

Next: terminal docs-only closeout integration, then separately authorized
[2024-01-01, 2026-01-01) Alpaca confirmation acquisition bound to the exact
accepted warmup UUID, dataset SHA and manifest SHA. Review complete
confirmation packet before local replay. Frozen strategy, BASE/STRESS
costs and screening thresholds unchanged. No 2026 data or retuning.
Official SPTR still unavailable; descriptive SPY/QQQ comparisons permitted.
Robinhood actual OAuth and metadata remain independent pending gates;
account/order scope, production, scheduler, FINAL_HOLDOUT and trading
remain NO-GO. No new source milestone, admission, local FULL or synthetic
qualification. Preserve all historical packets and existing custody.

## Historical milestone — PM-REAL-READINESS-C3 executable integration accepted

Feature and develop executable HEAD `d374af490a99431f4d99b5316bc72c2e80fa41c3`, tree
`487e5bd0f105eefec44338f184a86ae5bcbb5e22`. Feature FULL 47611082157 and develop
47612146301 terminal SUCCESS attempt 1; develop exact feature certification
reuse verified in logs. The seven-commit readiness range is integrated.
Owner reports canonical 17/17, native preparation 14/14, consumed native
attempt files 12/12 preserved. No new disposable checkout reported; 31
registered worktrees retained, no deletion authorized.

Practical Alpaca research acquisition now uses the actual existing HTTPS
transport and scoped Windows credentials; synthetic external-boundary tests
verify acquisition, admission and A149 replay parity. Source accepted, not
actual data qualification. Robinhood Stage 1 and Stage 2 default composition
and shared token freshness are source accepted, not actual authentication
or metadata qualification. Existing native synthetic acceptance remains
valid; do not repeat it. No additional local FULL/admission.

Next: certify and integrate this docs-only closeout, then one explicitly
authorized owner warmup acquisition after confirming applicable personal
research/normalized-data retention terms. Use [2016-01-01, 2024-01-01),
eight frozen ETFs, daily SIP adjustment=all, bounded pagination (16 pages
per symbol), no retry. Review the completed acquisition record and freeze
the exact dataset/manifest fingerprints before confirmation acquisition.
Use the existing A149 evaluator for [2024-01-01, 2026-01-01), fixed strategy
and costs. SPY/QQQ descriptive comparisons permitted; official SPTR claim
remains gated. No bespoke provider-signed receipt requirement for this
bounded private-research route. No actual market data yet admitted.

Robinhood owner OAuth and metadata remain a separate reviewed workstream;
no account/order tools, execution, FINAL_HOLDOUT, scheduler/production or
real trading authority. External browser navigation/termination not
contained. Intraday remains a separate product. Keep admission optimization
secondary to functional work and verify optional-dependency portability
with focused tests before publication.

## Historical milestone — PM native synthetic qualification accepted and integrated

The operational Portfolio Manager desktop, synthetic A149 research/execution,
durable simulation and restart recovery, and C4 authorization expiry/GUI
correction are accepted. Actual Windows synthetic containment passed on the
third one-shot attempt. Both failed attempts remain consumed and retained.
The two native corrective commits are integrated at executable HEAD
`c0abe900d1d38e6e6a52717954b2869a4dc6f3e1`; feature FULL 47569576377 and develop 47576308171
terminal SUCCESS on attempt 1. Develop reused exact feature certification;
no duplicate FULL. Owner reports canonical artifacts 17/17, original native
preparation 14/14 and all native attempt files 12/12 preserved.

Native acceptance took approximately 18.020 seconds including persistence,
within the unchanged 60-second acceptance budget; cold preparation 36.218
seconds within 120 seconds. Provider effects and unresolved native resources
were reported zero. This is synthetic containment qualification, not OAuth,
metadata, real-account or execution qualification. No repeat native attempt,
GUI smoke, local FULL or separate performance campaign is required.

Next: terminal docs-only closeout acceptance, exact local feature catch-up
and ordinary fast-forward integration of the closeout, then independent
develop gate review. ChatGPT owns review and the next bounded design/readiness
checkpoint. Retirement: no new disposable registered worktree was reported
in the native correction campaign; original preparation, consumed attempts,
desktop smoke states and diagnostic/failed evidence are retained. Local
registry and prior eligible backlog require scoped read-only review; no
deletion authorized or claimed. See handoff for exact continuation and
preservation bounds.

After closeout, review PM2A metadata/OAuth isolation, consent, external
browser containment and real provider authorization as a separate gate.
In parallel, review lawful A147 warmup recovery/replacement and frozen
2024–2025 V2 confirmation inputs plus official SPTR comparison. No real
inputs opened, confirmation replay, strategy admission, account/order
reads, provider calls, production/scheduler activation, FINAL_HOLDOUT or
real-money trading authorized. Real-account shadow and supervised pilot
remain gated. Intraday remains a separate deferred product. Preserve the
user's preference for focused tests, exact ready-to-paste owner commands,
and admission efficiency only as a secondary part of substantive changes.

## Historical milestone — PM-OPERATIONAL-COMPLETE integrated; owner qualification next

The combined operating desktop, synthetic strategy/execution composition,
PM-UX1 and native synthetic qualification harness are source/certification
accepted and fast-forward integrated at 6f46f37fe985a6f7b5bc13e0c3dcfb13e829a925.
Feature FULL 47284899042 and develop 47288047421 SUCCESS attempt 1; exact
certification reused. Nine lanes, 19,557 passed, 10 skipped, zero failures,
max wall 240.546 s; 399 modules. Initial failed admission preserved.

Next: finish docs-only closeout, then isolated owner Windows desktop smoke
and independently reviewed one-shot native synthetic qualification. No new
Codex run needed before owner testing. Real brokerage adapter not connected;
shadow and supervised execution gated. Native containment, OAuth/metadata,
account-wide order scope, reconciliation and provider execution semantics
require actual evidence. No automatic retry on ambiguous outcomes.

A147 warmup and real-input custody/rights remain blocked, frozen 2024–2025
confirmation replay not run, official SPTR comparison unavailable. No strategy
or trading authority. Collect actual qualification gaps and batch any
necessary remaining coding in one coordinated campaign. Intraday deferred.
See current handoff for exact identities, evidence and owner boundary.

## Historical milestone — PM-SYNC-C1-T2 integrated; native qualification next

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

The concrete native Windows brokerage source and bounded A149-to-PM
synchronization reuse correction are accepted with the nine-lane capacity
correction. Original red synchronization, combined and T1 runs preserved.
14 prepared brokerage files retained byte-for-byte per operator; original
prep documents remain historical source-preparation records. T2 initial
failed local admission retained in linear history. No actual native,
provider or economic qualification.

Next: finish documentation-only closeout, then PM-BROKERAGE-NATIVE-Q1
synthetic-only native qualification harness/protocol review and source
preparation. Keep private default worker inert; require separately reviewed
real Windows owner dispatch, interpreter/bootstrap identity, process/Job
containment, restricted handles, bounded IPC, process-exit and loopback
cleanup evidence, and consumed late/ambiguous outcomes. No credentials,
OAuth, external browser, provider network, accounts/orders or trading.
60 seconds is clean acceptance, not physical caller-return guarantee.

A149 warmup rights, entitlement and custody remain blocked; 2024–2025
confirmation replay not run. No benchmark victory or real-money authority.
PM-UX1 remains planned/deferred. See current handoff for exact scope and
evidence. No redundant local FULL or inactive feature synchronization.

## Historical milestone — A149 combined source accepted; native brokerage source next

A149 V2 confirmation software and PM source consolidated at
`01b837b6646d443a4bab118d47133be29c2aa5a8` / tree
`321a25e2279cb5b22e1d7634fe0f76990df12644`. Feature FULL 47016930395 and develop
47033411788 terminal SUCCESS attempt 1. 19,397 passed, 10 skipped, zero
failures/errors, max 267.409 s; exact feature certification reused on develop.
Two reviewed parents, disjoint 26/10 path ranges, all 36 changed blobs/modes
match owning parents. Original red run and local failed-admission ref
preserved (local custody reported). No economic confirmation or real inputs.

Next: finish A149 docs-only closeout; separately synchronize PM feature
through ordinary FF to accepted closeout before C transfer. Do not include
incoming A149 paths in the next PM publication. C is reported implemented in
an unpublished 14-path prep checkout (73 fake-only tests); transfer exactly,
verify manifest and focused checks, admit and publish via PM-owned route.
Real Win32 host/callback/provider qualification still pending. No hard
60-second caller-return claim. No actual OAuth/account/order operation.

Warmup replacement still blocked on rights, entitlement, retention and
source custody. Original A147 pin and 2024–2025 V2 window unchanged.
No confirmation replay, economic approval, SPTR outperformance or trading.

PM-UX1 (owner-requested, deferred) — polished Robinhood-inspired desktop:
light/dark themes, seven sidebar pages (Overview, Holdings, AI Research,
Activity, Risk & Safety, Settings, Diagnostics), portfolio/benchmark charts,
persistent bot lifecycle and execution authorization, responsive accessible
layout, progressive disclosure and distinct synthetic/research/shadow/live
modes. Reuse existing PySide6 contracts; no invented data or hidden interlocks.
Implement after core strategy and brokerage paths are established, not now.

## Historical milestone — PM-COMPLETION-REMAINING integrated; strategy and brokerage qualification next

The launchable synthetic/disarmed Portfolio Manager is source/certification
accepted and fast-forward integrated. Feature FULL 46993110787 and develop
47003606136 both terminal SUCCESS attempt 1; develop reused exact feature
certification. All seven FULL lanes passed: 19,390 passed, 10 skipped,
zero failures/errors, maximum wall 246.477 s. No duplicate FULL.

Explicit --demo simulation composes synthetic market input, an injected GLD
directive (not a discovered strategy), risk, preview, fake execution, durable
late-fact recovery and restart status. PM1 and A149 diagnostic defaults
preserved. Tested source-owned stopped-state backup/restore replaces the
prohibited multiline Python transport. Native owner smoke remains pending;
no existing state restore is needed for smoke. No real trading authority.

A149 V2 source is separately published at 32bd92048a93ac3cd99ad696332056517d7f5d27
but its first-attempt FULL run 46983376457 failed the broad-1 elapsed budget
(305.004 s, 2,103 passing tests, no assertion failures). Preserve the original
red run and local unpublished-admission evidence ref. Do not retry unchanged
or cosmetically republish. Its history diverges from integrated PM; review a
specific history-preserving consolidation and current route/authority before
any merge or publication. No rebase or force push. The V2 window remains
2024–2025, original A147 warmup pinned, real inputs unopened. No strategy
admission, profitability claim or benchmark victory.

B's proposed eight-request 2016–2023 Alpaca SIP adjusted warmup protocol is
accepted as a qualification design only. Account-specific entitlement,
research/retention rights and source-authenticated custody (or independently
reviewed equivalent) remain unresolved. C's supervisor and worker are
accepted injected fake-only interfaces; actual Win32 Job/process/IPC backend,
real callback cleanup witness and end-to-end bounded effect behavior remain
unimplemented/unqualified. Resolve these precise dependencies, not a new
broad PAR campaign. See handoff for exact next review scope.

No provider acquisition, credentials, OAuth, real replay, account/order reads,
order effects, FINAL_HOLDOUT, production or trading authorized. Intraday,
SEC, Sharadar, broad discovery and historical cleanup remain deferred.

## Historical milestone — PM-COMPLETION B/D/E/F integrated; remaining product completion

The disarmed PM candidate is source/certification accepted and fast-forward
integrated. Feature FULL 46860567591 and develop 46962516593 both completed
SUCCESS on attempt 1; develop reused exact feature certification. Seven FULL
lanes: 19,345 passed, 10 skipped, zero failures/errors, maximum 253.082 s;
active tests 1,882 passed. No repeated local FULL.

B adds synthetic-only market input bindings; D adds injectable synthetic
BUY/SELL/HOLD/CASH/REBALANCE composition; E adds fake-only durable intent,
no-resend and reconciliation; F adds disarmed desktop presentation and
operations documentation. Existing PM1/A149 launch defaults are unchanged.
D/E are not wired into a launchable combined operating composition. Late-fact
release of an unresolved simulation hold is not implemented. Native desktop
owner smoke is pending. A149 is unadmitted; real-input and real trading NO-GO.

A's original unpublished patch is retained but correction required: frozen
exploratory partition map rejects 2024/2025/full confirmation, confirmation
arithmetic uses ambient Decimal context, report identity omits complete input
binding and comparator endpoint material, parity tests need expansion.
Approve narrow shared pure mechanics with distinct strict confirmation
contracts, not widening historical exploration or changing strategy. Current
registry lacks planned confirmation route; existing research-* branch trigger
covers the planned branch. Review exact registry/current projection and
historical ownership before publication. No confirmation data opened.

Next: one coordinated remaining-product campaign (not another PAR series):
A149 source/route, lawful warmup replacement protocol, PM-specific native
containment, transactional late-fact recovery and coherent disarmed app wiring.
Correct desktop runbook multiline Python transport and test environment scope
in that application change. Do not execute existing backup/restore commands.
Preserve the 2024–2025 frozen V2, exact A147 custody or reviewed replacement,
PM1 defaults and all protected interlocks. No real provider/OAuth/account/order,
confirmation replay, production effect or trade authorized. Separate actual
data and strategy, brokerage, real-input preview and supervised pilot gates
remain. Defer intraday, SEC, Sharadar, broad discovery and infrastructure redesign.

The transition fingerprint STOP was reconciled without rebaselining or replacing
artifacts; original cause unknown. See handoff for exact evidence and workflow
regressions. Use the retained manifest rather than copied hash tables, and
short reviewed operator commands. No broad cleanup reopened.

## Historical milestone — PM-PAR8-R-C2 integrated and accepted; PM-COMPLETION next

The A149-first Portfolio Manager diagnostic risk preview and consolidated
Arch133 fixture portability correction are accepted and fast-forward
integrated. Feature FULL 46826167481 and develop 46829350389 both completed
SUCCESS on attempt 1. Develop reused the exact feature certification.
All seven lanes passed: 19,300 passed, 10 skipped, no failures or errors;
maximum wall time 250.465 s (<300 s). The exact executable identity and
evidence are in the current handoff. No repeat local FULL is required.

A149's frozen 95% cash-after-sells sizing remains separate from the proposed
95% diagnostic position/exposure ceiling and 5% projected cash reserve.
Preview valuation uses raw next-session OPEN and net post-cost equity;
unknown buying power is not treated as zero. Generic PM1 risk limits remain
unchanged. A149 is synthetic/diagnostic only, EXPLORATORY_CANDIDATE_ONLY and
UNADMITTED. No recommendation, executable order plan or real-order authority.

The owner requested a coordinated, one-shot source-completion campaign, not
another serial PAR sequence. PM-COMPLETION prioritizes six bounded workstreams:
A149 confirmation V2, historical/operational market data, bounded brokerage,
portfolio decisions/risk, execution/reconciliation and desktop operations.
Codex Sol High coordinates Luna Extra High implementation, maximum three
active implementation agents; preserve exact ownership, compatible
consolidation, separate confirmation routing where required and independent
ChatGPT acceptance. Existing source and data contracts govern. Complete
unblocked software work in parallel; do not make external qualification an
excuse for further infrastructure expansion.

Actual warmup custody and lawful confirmation inputs remain unresolved.
Confirmation V2 is frozen to completed 2024-2025, no 2026 lookup; it remains
unexecuted. Robinhood real metadata/account access remains NO-GO; bounded
Windows OAuth/worker termination and provider order scope remain unqualified.
Resolve containment or return a concrete alternative brokerage decision.
No real provider or broker operation, protected effect or trade is authorized.
After source acceptance, proceed through separately reviewed lawful data,
single confirmation replay, robustness/shadow, account/order scope, real-input
disarmed preview, risk/reconciliation and supervised pilot gates.
Do not claim profitability, benchmark outperformance or live readiness.
The intraday variant, SEC, Sharadar, broad AI discovery, CI redesign and
historical cleanup are deferred. The private desktop Start/Stop/manual-update
model and paper default remain unchanged.

## Historical transition — PM-PAR7 integrated and closed; PAR8 next

Accepted executable HEAD `8e7f918cee2df5f96ce1e3aed132489c65774cd5` / tree
`eda6971db1ce73e4621e792f8956da32c3181c6f`. Feature FULL 46623408207 and
develop 46626613075 terminal SUCCESS attempt 1; exact-feature certification
reuse. Seven lanes, 19,254 passed, 10 skipped, zero failures/errors,
maximum wall 229.901 s. Initial run 46618236714 failed on a hosted GUI
state-root fixture; C1 preserves the production F: boundary.

A149 is launchable in explicitly disarmed synthetic mode using existing
application/store/Qt infrastructure. Eight scenario results and native
Windows startup/shutdown/restart were implementer-reported; source and hosted
certification independently reviewed. A149 remains EXPLORATORY_CANDIDATE_ONLY,
UNADMITTED, with no recommendation/order authority. The 95% frozen allocation
conflicts with the PM default 25% single-position and 75% exposure limits.
A149-specific risk design requires separate review; no global relaxation.
PAR7 retained-range verification accepted; real Robinhood metadata remains
NO-GO because bounded Windows OAuth/worker termination is unproven.
CURRENT_PROVIDER_ORDER_SCOPE_UNQUALIFIED remains unchanged.

Cleanup accepted PASS_WITH_EXCEPTIONS: operator reported 53 -> 45 -> 20
registered worktrees, 33 removed, 18 local branches deleted, 2 empty pytest
directories removed, 57/57 unique commits durably retained, 17/17 canonical
artifact hashes unchanged, zero remote branch deletion. Eight newly excluded
cache-access failures and five earlier blocked checkouts remain, alongside six
continuing product checkouts and C3-E37. Full process-use exclusion was not
established (225 process paths inaccessible). No further historical cleanup
blocks PAR8. Evidence and exact remaining gates are in the current handoff.

PAR8: bounded brokerage containment or explicit alternative broker decision;
A149 source-only confirmation readiness and lawful warmup-input decision;
strategy-specific risk/preview design. No new GUI campaign or broad research
search. Exact A147 warmup history remains missing. The owner rejected waiting
for the current year to end. Pre-data confirmation V2 is fixed to completed
2024-2025: [2024-01-01, 2026-01-01). See
`validation/arch149-monthly-defensive-rotation-confirmation-v2.md`.
The old 2024-2026 contract is superseded unexecuted, preserved as history.
No 2026 data requirement; V2 inputs remain unopened until separately admitted.
Real acquisition, replay, read-only account/provider operations and live
orders require separate exact review. PAR9 remains supervised small-money
execution only after applicable gates. Defer SEC, Sharadar, advanced AI and
certification redesign.

## Historical transition — PM-PAR6 integrated; A149-first MVP completion

Accepted executable HEAD `1318f120ec6fc8d130e1f3b77c189e734a53e220` / tree
`debe185eb7b53e4035a7e8bcd0cd17e2d26af306` passed feature FULL 46582202505 and develop
46597620111, both terminal SUCCESS attempt 1. Develop used exact feature
certification reuse, stable identity and overall PASS; redundant tests
skipped. Independent review verified the 17-path union, ordered consolidation,
one-file formatting child, mapped FULL (19,240 passed, 10 skipped, zero
failures/errors; maximum wall 280.841 s), and exact remote identities.
Operator reported fast-forward integration, local synchronization and 17/17
unchanged canonical artifact fingerprints. Evidence:
`F:\AI\temp\pm-par6-integration-83979be4e3274eada7c9c4fa5545a0d0`.

PAR6 SEC source optimization accepted; instrumented median first fresh
post-intent pair 73.637 -> 71.723 s, zero fake dispatch in all valid samples.
This is comparative diagnostic evidence, not production latency qualification.
SEC remains NO-GO under 30/10/10; defer further work from the ETF MVP.
Brokerage async metadata seam accepted fake-only; retained publication-range
binding and bounded Windows OAuth/session termination remain unresolved.
Provider order scope remains unqualified. Daily research composed 32,192 fake
bars with 16 injected calls and zero retries; manifest synthetic-only.
G1 63-session equal-active long/flat binding proved shared-account integration
(two executed synthetic frames), not historical profitability. No historical
candidates evaluated. PAR6 protected effects zero (implementer-reported).

Owner direction: this pivot was intended as a quick completion of the existing
desktop and research platform, inspired by the profitable A149 exploratory
strategy, not a new open-ended research or infrastructure program. Prioritize
the existing A149 evaluator and PM adapter over further discovery. Frozen
MONTHLY_CROSS_ASSET_DEFENSIVE_ROTATION_V1 recorded STRESS 2017–2023 net return
+82.59%, CAGR 8.98%, maximum drawdown 28.15%, six of seven positive years.
Report 8a3d7c3a-d2f9-5f10-91e6-ba06c3935d84 / SHA256
69f941721aaba736cef45b80543f7a238a30dcdb74f03c046c3fc01aabb5dbcf.
Classification remains EXPLORATORY_CANDIDATE_ONLY, not confirmed or canonical
SPTR outperformance. The exploratory replay is consumed. The frozen
2024–2026 confirmation remains unopened until its exact contract permits it;
no early peek, rerun, rule change or operational backdoor.

Remaining product milestones: PAR7 existing A149-first desktop/strategy
composition and bounded brokerage readiness; PAR8 actual admitted inputs,
separately reviewed read-only account connection and complete order preview;
PAR9 supervised small-money execution and reconciliation, only after the
applicable strategy, data, account, provider and risk qualification gates.
These are product milestones, not guaranteed commit counts or live dates.
Complete the usable disarmed application while confirmation remains sealed.
Official SPTR comparison remains canonical; separately reviewed lawful
dividend-reinvested SPY exploratory comparison is optional, not a live gate
or a claim of canonical outperformance. Defer SEC, Sharadar, broad new
strategy search, advanced AI, and certification redesign. No protected
operation authorized by this closeout.

## Historical transition — PM-PAR5-C2 accepted and integrated; PM-PAR6 next

Accepted executable HEAD `b80fb61c8fd8d693a0d28f86a99bf4f3f8910f61` / tree
`8d21dde762c55c8f662edcac399bb7c01d926e46` passed feature FULL run 46557840079 and
develop run 46567357018, both terminal SUCCESS on attempt 1. Develop used
DEVELOP_CERTIFICATION_REUSE=True, REASON=exact_feature_certification,
IDENTITY_STABLE=True, OVERALL=PASS; redundant test jobs were skipped.
Independent review verified the cumulative 17-path diff, exact feature and
develop identities, all seven hosted lanes (19,206 passed, 10 skipped, no
failures/errors), and strict wall-time hygiene (maximum 253.669 seconds).
The operator reported fast-forward integration and 17/17 unchanged canonical
untracked fingerprints; evidence:
`F:\AI\temp\pm-par5-c2-integration-a3ac460a2c8d4c92aacee523f1befdbc`.

PAR5 original run 46397122477 failed broad-6 hygiene at 316.171 seconds with
all functional tests passing. C1 run 46525893685 failed generic fallback
routing and fixture raw-digest checks. Both attempts remain preserved.
The accepted C1 timing model uses the maximum per-module exact Decimal JUnit
duration across PAR3-C1 and PAR5 observations, ceil-to-ms, with the frozen
historical C4 table unchanged. C2 registered only the exact fixture, verified
canonical LF or uniform CRLF checkout bytes against its original digest, and
requires exact mapped PM publication route proof before and after admission.
The mapped seven-lane FULL and 300-second ceiling are unchanged. No further
certification work is required absent a new concrete incident.

PAR5's public implementation review requirement is accepted in the canonical
workflow. The SEC offline diagnostic measured median 41.930 seconds combined
post-intent authority, with PROSPECTIVE_DEVELOP the largest component; all
three primary synthetic paths stopped before fake GET 2. SEC remains NO-GO
under 30/10/10, two GETs and zero retries. The diagnostic is frozen historical
evidence, not a command to repeat on this new source. The metadata-only
Robinhood observer is source/fake accepted; synchronous OAuth factory and
complete provider semantics remain unqualified. No real metadata or account
operation is authorized. The Arch147 daily artifact was not recovered; the
replacement plan is eight ETFs, 2,012 daily sessions each, two price bases,
16 bars GETs maximum and no retries. Corporate-action custody, entitlement,
retention, benchmark and executable policy remain open. Zero candidates were
generated/evaluated; survivor count undetermined. PM1 remains disarmed.

Next PM-PAR6: reduce measured internal authority overhead and close the
metadata-only deadline boundary using existing components and public
implementation patterns; prepare the exact daily acquisition source path and
a minimal shared-portfolio research binding where supported by a frozen
synthetic contract. Continue owner documentary data/benchmark work in parallel.
No new data acquisition, real OAuth, SEC reservation, provider observation,
strategy evaluation on historical rows or live operation is authorized.
See the current handoff for the frozen scope. Begin only after terminal
acceptance and exact integration of this closeout.

## Historical transition — PM-PAR4 blocked qualification accepted; data enablement next

The accepted executable foundation remains
`49a4a2a585f1043abf252f35fba8f94cd5fe100e` / tree
`311e39209fab873282e66f5736aa76d6d8923ca4`. The prior docs closeout
`0cb5cfdfe1e4862975b4d2d73511da70c108fa8b` passed develop run 46371925769.
PAR4 combined feature `f952d96888465ac55815fdef166c60ca98cea465` / tree
`3f7af99c01badcf2c84f57f74b0d8ee8a2d8224f` is an exact four-parent consolidation with
five documentation paths only, feature run 46377811327 terminal SUCCESS
attempt 1, DOCS_ONLY. Independent review verified source/parent/file identities
and hosted routing. Local admission, fingerprints and zero protected effects
are implementer-reported. No executable changes or historical evaluation
occurred. Zero candidates generated/evaluated; survivor count undetermined.

The blocked strategy preregistration is not an executable freeze. The
Arch150 custody ID transcription in its JSON is corrected to
`21e121dc-a9da-538f-bc88-c15fe7ea7f50`, matching the accepted Arch150
validation ledger and PAR4 data inventory. UUID5 changes from
`460e80b0-0ce4-53e3-9dda-b2a0699c2e11` to
`521fa3b7-05de-5285-a9cb-42565198acfe`; original feature evidence remains
immutable. No evaluation permission or data eligibility is changed.

Next: concrete data enablement, not another general inventory campaign.
Obtain exact daily eight-ETF OPEN artifact custody and permitted use/retention,
or prepare a finite replacement acquisition if no such artifact exists.
Qualify the exact SPTR USD gross daily-close benchmark (existing lawful access
or licensed distributor/direct delivery); no purchase or data request is
authorized by this closeout. Resolve the existing portfolio-evaluator family
binding and executable policy before evaluation. SEC remains NO-GO under
30/10/10; fresh offline full-path measurement is recommended, not completed.
PM2A remains unauthorized; schema-only source preparation is a separate
bounded next step, not account-wide qualification. PM1 remains disarmed,
Sharadar unqualified, Arch149/final holdout sealed. Begin the next checkpoint
only after the exact docs correction/closeout is terminal green and integrated
with synchronized local worktrees.

## Historical transition — PM-PAR3-C1 accepted and integrated; PM-PAR4 next

The accepted executable foundation is `49a4a2a585f1043abf252f35fba8f94cd5fe100e` / tree
`311e39209fab873282e66f5736aa76d6d8923ca4`. Original PAR3 feature run 46344272715 and corrective
feature FULL 46364709298 are preserved terminal SUCCESS, attempt 1. Develop
run 46367232019 is terminal SUCCESS, attempt 1: MODE=FULL,
DEVELOP_CERTIFICATION_REUSE=True, REASON=exact_feature_certification,
IDENTITY_STABLE=True and OVERALL=PASS. Redundant execution was skipped.
Independent GitHub review verified exact ancestry, the eight corrective
paths, all seven FULL lanes and their hygiene budgets (maximum 216.829 s).
The operator reported fast-forward integration, both local worktrees caught
up and all 17 canonical untracked SHA-256 fingerprints unchanged; retained
evidence: `F:\AI\temp\pm-par3-c1-integration-c3a777cafcf34a5fa8610985ae1cef62`.

PAR3's data qualification/C4 design and strategy evaluation plan are accepted
as design boundaries, not qualified real data or evaluated strategies. C1
closes PM_PAR3_RETAINED_OUTCOME_RECOVERY_VALIDATION_GAP: retained outcome/audit
is immutable, current status is restored from original intent and validated
durable facts/holds, deleted events fail the sequence high-water check,
corrupt history clears current reconciliation with DURABLE_HISTORY_FAILED,
and clean replay creates no duplicate events or outcomes. Terminal economics
conflict remains quarantined. This is synthetic/disarmed runtime evidence,
not tamper-proof storage or live brokerage qualification. Local reproduction,
admission counts and fingerprint/zero-effect records are operator/implementer
reported, not independently rerun by ChatGPT.

PM-PAR4 targets qualified data and actual historical strategy activation,
plus bounded brokerage qualification preparation. Sol High coordinates up to
three Luna Extra High workstreams; reuse existing implementation and eligible
historical data rather than repeat synthetic application completion.
See current handoff for the frozen scope. No changed SEC timing contract is
approved: reassess the 30-second shared deadline and 10-second combined
post-intent authority hygiene before further production C4 engineering.
The 25.830-second diagnostic remains NO-GO. PM1 remains disarmed, PM2A real
reads unauthorized, Sharadar unqualified, Arch149 sealed; no protected effects
are authorized. Strategy survivor count remains undetermined, not zero.

## Historical transition — PM-PAR2-C2 accepted and integrated; PM-PAR3 next

The accepted executable foundation is `838a6d3c5c1881d34d386eeba3100b73ce83709b` / tree
`7d664fdfe10d57678bd42594fa4d2a5e7f6e8168`. Feature FULL `46326081060`, attempt 1,
and develop gate `46328831832`, attempt 1, are terminal SUCCESS.
Develop reported `exact_feature_certification` reuse, stable identity and
overall PASS; redundant test jobs were skipped. The operator reported
fast-forward integration, local feature catch-up, and unchanged SHA-256
fingerprints for all 17 canonical untracked artifacts. C4 remains separate.

PAR1's six workstreams and the PAR2 simulated application are implemented.
PAR2-C1 corrected fixture provenance, allocation rejection and reconciliation
uncertainty. Its failed run `46320263699` remains immutable. C2 corrected
test synchronization, added a campaign-level stale-completion regression,
and restored GitHub-first review; it changed no production service logic.
The simulation is not historical strategy validation or live readiness.

PAR3 targets remaining operational gaps, not a repeat of PAR1:
qualified real data and SEC authority timing; eligible offline strategy
evaluation with costs and benchmark comparison; durable account/reconciliation
and operational application readiness. PM1 remains disarmed, PM2A real reads
unauthorized, SEC NO-GO, Sharadar unqualified, and Arch149 sealed. No real
provider, credential, AI, broker, scheduler or other protected effect is
authorized by this closeout.

## Historical transition — PM-PAR2-C2 deterministic refresh concurrency correction

The exact C2 parent is `86e098e490c9ef42c57ec4c0baed6e0c3be0dfce` / tree
`0a5cd1b198eb6c6bbd07bf04129e1e092ef68b48`, published on the persistent
Portfolio Manager feature branch. Its mapped campaign run `46320263699`,
attempt 1, is preserved as terminal FAILURE: source-static succeeded, active
tests had 1,617 passes and one failure, all seven FULL lanes succeeded, and the
aggregate source-gates failed. The failing test was
`tests/portfolio_manager/test_application_service.py::test_same_holdings_refresh_revision_retries_stale_research`.
The test was actually executed and passed in both prior focused and admission
evidence, so this is a bounded mechanical failure rather than an admission
selection omission. Preserve source-static artifact `15333148387` and
active-tests artifact `15333583199`; do not retry the unchanged run.

The failure came from a race in the test fixture: its observation signal fired
before the source returned, and it released the blocked old evaluation before
the refreshed application snapshot was published. An old result committed
before publication is legitimate; the test had not established that publication
preceded completion. The fixture also used a future observation relative to its
fixed decision clock. C2 coordinates source return, snapshot publication and
old-evaluation completion with events/condition waits, uses chronological
clocks, and checks generation separately from observation revision. It covers
both affected application-service regressions and adds a substantive campaign
service regression proving stale-result rejection, refreshed evidence binding,
disarmed preview and exactly one durable outcome. No production concurrency or
decision contract was changed.

Focused verification for the C2 candidate passed: the three deterministic concurrency
regressions passed in five separate fresh-process repetitions; the affected
application-service, campaign-simulation and desktop-window modules passed 33
tests; focused Ruff and diff checks passed. JUnit/results remain in fresh
external `F:\AI\temp` custody directories. At candidate preparation, canonical
FEATURE and PROSPECTIVE_DEVELOP admission were the next gate. The publication
range for this correction is from the exact parent above to its one C2
candidate. The existing composite checkpoint remains
`arch152-pm-parallel-portfolio-manager-completion`, ACTIVE route, `full`
profile, PM1+B1+PAR2 authority coverage and campaign active-test inventory.

The planned execution sequence is exact-candidate `ops.ps1 admit`, one ordinary
feature push only if admission passes, then the mapped hosted run through
terminal. Do not run local FULL or integrate develop. Do not create or request
a routine owner review ZIP/upload; ChatGPT reviews the exact GitHub source and
terminal evidence. The accepted develop foundation remains
`dc208174043723ca2d3f0bef2b3566a92b18c28b` / tree
`ca02a5a33a70e91b2b41b2c57fdc48e607b96620`. C4 remains outside campaign
ancestry. PM1 remains disarmed, PM2A real reads unauthorized, SEC acquisition
NO-GO, Sharadar unqualified and Arch149 sealed.

## Historical transition — PM-PAR2-C1 combined application correction

The accepted B1-A integration remains the current source foundation. The
coordinator independently verified the live feature/develop references and
the prior B1-A terminal-green runs `46243267801` and `46245501577`, with the
documented exact-feature certification reuse. The B1-A failure history,
source pins, NO-GO acquisition boundary, and protected-effect limits below
remain immutable historical evidence; this local transition does not reopen
SEC, provider, account, broker, scheduler, or live-trading access.

The combined PAR2-C1 correction starts from the original local PAR2 candidate
`f91cc96ee33b0e7661fd9663126d4ee5ea5a346a` / tree
`07f6542ba39d0ec4653c852512f56c330064354c` on the persistent feature
worktree. The prior PAR2 review evidence remains unchanged: 688 focused tests
passed, the admission run passed 3,276 tests with one skipped and zero
failures/errors, and the original source topology and artifact fingerprints
remain preserved. Those prior counts are evidence for the predecessor, not a
replacement for C1 verification.

The review found three localized correction groups. A corrected campaign
fixture provenance and allocation gating; B corrected fake reconciliation
replay/uncertainty and distinct per-leg provider identities; C restored
composite checkpoint source-coverage and routing verification. These changes
were composed with the original PAR2 candidate and published as C1. Its
terminal mapped run and the current C2 correction are recorded above; this
historical section does not define the present workflow or route.

PAR1's exact six-workstream manifest was preserved in the authorized local
octopus merge, with the ordered original tips:

| Workstream | Exact original tip |
| --- | --- |
| SEC | `1b17471cf3add2087da09124477545efa423ceed` |
| market | `a393d882760fa95ba0382d6fb69a85ac6eccb64d` |
| research | `67fbef3e8a136695102459872bc3cd0d376a454e` |
| AI | `5fb0b41e96a1358a7f9f1f650d873aa3ac29c756` |
| brokerage | `391d72e123b07dcb3f2735e52e7de51e3a27daa3` |
| desktop | `b3f27f18af7a4082b8f649bab1d249c0a2678db7` |

The coordinator verified the exact 16-path union and 17 canonical artifact
fingerprints separately, plus the local octopus merge
`e83855d402eb23f84cf5f278a58838150eb5de16` (base first, then those six
parents). PM-PAR2-C1 implemented local-only application composition. Its
offline campaign consumes
preserved financial and market bytes through typed ingestion, admits witnessed
research, uses deterministic allocation/risk and the existing disarmed desktop
presentation, and uses fake AI/reconciliation/replay seams only. The prior
focused PM and C1 predecessor evidence remain preserved; the localized A
correction had separate focused campaign and dependent application/offscreen
verification. C1's terminal mapped result and the C2 correction are recorded
in the current transition above.

The happy path is numerically bound to revenue `100`, net income `12`, SPY
close `500 -> 520`, S&P 500 total-return benchmark `100 -> 103`, account-bound
NAV `10000 -> 10500` over the matched XNYS sessions, portfolio return `5e-2`,
benchmark return `3e-2`, and excess `2e-2`; the deterministic target requests
`2.5` SPY units against the observed `3.25` units, and the fake reconciliation
results are `CONFIRMED` followed by `REPLAY`. Tests also
prove malformed/unavailable/fabricated/conflicted/stale inputs, risk reject,
wrong account, partial/uncertain facts, restart, refresh and unchanged
holdings remain contained.

Focused JUnit artifacts remain in external local custody; routine manual review
bundles or owner uploads are not required. Remaining
qualifiers are real provider and SEC/market access, independently qualified
strategy/AI behavior, real broker reconciliation/effects, and terminal C2
certification. C4 remains a separate
fake-only design/reference and is not part of PAR2-C1.

## Historical B1-A evidence — PM2D-B1-A-C3-C1-C3 SEC response timeout classification

C3-C1-C2 selected B1/FULL on the hosted publication range. Run
`46240417707` failed active tests when Windows reported a deadline-limited
body read as a socket-operation timeout. All seven FULL lanes passed.
C3-C1-C3 retains the limit selected before each read and uses controlled
tests for timeout classification. Real HTTP response lifecycle coverage
continues to exercise completion, truncation, chunking, and partial bytes.

The C3 post-intent authority workload still takes 25.830 seconds, leaving
4.170 seconds of the shared 30-second budget for the remaining work. Real SEC
acquisition remains NO-GO. This checkpoint requires exact-source admission
and mapped GitHub FULL before independent review. See the
[B1-A validation record](validation/arch152-pm2d-b1-a-practical-operational-financial-acquisition.md)
for the preserved publication history.

### Prior checkpoint — PM2D-B1-A-C3-C1-C1 hosted-environment fixture correction

C3 starts from the accepted C2 feature source HEAD
82a6bb64973c2b48475365eabbf069bad3bed98c / tree
2b1cffc7fc2c225354229943b4a8ac586cdbae60. It shares the context-independent
authority result across one FEATURE/PROSPECTIVE_DEVELOP pair, reuses exact-source
AST and immutable Git-object work only within bounded/content-keyed caches, and
does not alter the production integrated-develop guard, authority sets,
certification topology, or the SEC request/time limits. Expanded C3-C1 corrects
the current shared-feature publication range used for B1 routing.

The no-effect local candidate workload returned zero authority failures and
unchanged Git HEAD/tree/branch/porcelain before and after (the worktree held
the candidate changes). It evaluated the shared current check once and 95
distinct checkpoint callbacks total, reusing the FEATURE-selected B1 result
when PROSPECTIVE_DEVELOP reached the same checkpoint (95 callback-cache
entries and 140 exact AST-match entries per paired evaluation). Cold timings
were 4.808 seconds for the shared current check,
0.773 for FEATURE, 16.357 for PROSPECTIVE_DEVELOP, and 21.946 combined. Warm
timings in the same process were 4.446, 0.766, 7.744, and 12.957 seconds.
These are direct local evaluator timings on the C2 Git identity with the C3
working-tree changes present. The acquisition timer starts after attempt
reservation. The route performs one source check before that timer and two
source checks after separate durable request intents. A three-pair local
measurement modeled that sequence without reserving an attempt: the cold
pre-timer pair took 22.025s, then the two warmed post-intent pairs took
12.962s and 12.868s, 25.830s combined. That leaves only 4.170s in the frozen
30-second budget before remote-reference checks, transport, parsing, and
custody; the direct pair did not include remote-reference checks. The combined
post-intent workload misses the 10-second target by 15.830s. Do not claim real
acquisition readiness or begin a real observation on this result.

C3-C1 local FEATURE routing now verifies the exact live remote feature base to
candidate range. Hosted B1 push routing verifies the event's `before..after`
range against event commit, checkout HEAD/tree, origin and run identity. The
existing source-static classification report records that range; later develop
and distributed FULL reuse require the matching source-static artifact and
recompute the range from immutable Git objects. This changes current authority
and workflow routing. It does not change SEC authorization, attempt/intent
boundaries, effect grants, transport, or timer placement.

### C3-C1 — admission compatibility and publication-route correction

C3-C1 updates admission-test fixtures to match the invocation-scoped
`SourceAuthorityEvaluationSession` contract and the evaluator's pre/post
source-identity reads, and adds the bounded production publication-range route
correction described above. It does not change the protected-effect contract
or SEC acquisition semantics.
The preserved first C3 admission remains a failure: FEATURE and
PROSPECTIVE_DEVELOP passed with stable identity, while 14 selected tests failed
because test fakes and source-drift snapshots had not been updated. The earlier
fixture-only verification passed 708 tests. After the route expansion, the
three original coverage modules pass (648 passed); focused hosted route and
workflow projection cases pass (6 passed), as does the source-static artifact
matrix passed 36 tests, with four additional corrupt-archive rejection cases.
The additional source-authority, develop-reuse and SEC run passed 214 tests;
post-lazy-import route/pin confirmation passed 107, and SEC document
acquisition passed 52. These test counts overlap. Ruff check, Ruff format check,
and diff check pass. The C3 optimization miss remains 25.830s post-intent, so
real acquisition is NO-GO. Published C3-C1 is HEAD
`009ff65e22f23e2d74c96bf1c068a6a54a2bb89c` / tree
`5cfc58c1d626bdc43cb56042dd1345d351e77b7c`. Its prepublication FEATURE and
PROSPECTIVE_DEVELOP admission passed 3,106 tests with one skipped. Mapped FULL
run `46233606093`, attempt 1, is preserved as terminal FAILURE: source-static
passed and selected the existing B1 FULL route, while active-tests failed 11
of 1,429 tests, all in `tests/runtime/checkpoint_runner/test_ci.py`. Broad-6
recorded the same 11 failures (1,817 passed, one skipped, 258.832s); the other
six FULL lanes succeeded. Generic temporary-repository tests inherited
GitHub Actions' `GITHUB_REF_NAME` for the shared B1 feature branch, entered
the hosted B1 path, and attempted remote identity checks. The local admission
environment did not expose this branch variable, so ChatGPT classified the
gap as `PREPUBLICATION_COVERAGE_DEFECT`.

C3-C1-C1 is the bounded fixture correction: clear inherited
`GITHUB_REF_NAME` for every `test_ci.py` case, retain explicit exact-branch
setup in hosted route tests, and prove isolation under simulated hosted
environment. It changes no production route or SEC/effect behavior. Its
published HEAD `3ccc2a5b973db9afc374f1acb72d09d01b8ff30b` passed mapped run
`46235538650`, but the exact four-path event range resolved PM1/FULL and
selected zero B1-specific active modules. That run verifies the fixture fix,
not B1 route acceptance. The earlier C3-C1 red run remains immutable; C3-C1-C2
now proves the captured range selects B1 with all seven modules.

No SEC, Apple index/XML, Sharadar, account, broker, scheduler, AI, attempt-
reservation, or sealed Arch149 access occurred. PM1 remains disarmed and PM2A
real account reads remain unauthorized. The exact-source admission, publication,
and mapped FULL evidence for C3 belong to the implementation handoff and will
be reviewed separately; develop integration is not authorized.

**Next review after the publication gates:** ChatGPT independently reviews the
exact candidate, FEATURE and PROSPECTIVE_DEVELOP admission report, selected
test evidence, and terminal mapped B1 FULL. The implementation handoff reports
those exact identities; this source document does not pin its own commit or
CI result. No develop integration is authorized. Because ordinary optimizations
miss the target, any independently verified source qualification plus runtime
revalidation design requires separate acceptance before implementation. Keep
the 30-second budget and all provider and protected-effect boundaries closed.

### Historical baseline — PM2D-B1-A-C2 accepted correction

The accepted integrated B1-N base is HEAD
89ea13bd32bca897cb0553d2457f66d17be543a0 / tree
892879f85b15956b5630eba145f0f7c26b2583e1. Develop acceptance run
46139221971, attempt 1, completed terminal SUCCESS with
DEVELOP_CERTIFICATION_REUSE=True REASON=exact_feature_certification; all test
and certification jobs were skipped. The feature branch is
feature/robinhood-portfolio-manager-current in
F:\AI\worktrees\ai-trading-bot-portfolio-manager-current.

C1 is accepted at HEAD 17ee3388d109bb68d474f18bc2e3158fdb8734a4 / tree
2caf59d1756029e2229fa9de0e8881deec7b1d92. Mapped feature FULL run
46188194247, attempt 1, completed terminal SUCCESS across broad-1 through
broad-7. C1 corrects the hosted-checkout fixture, retains explicit
unexpected-worktree rejection, and selects the existing B1-owned acquisition
and evidence tests during prepublication admission. The earlier B1-A failure
at c76b5898625b3dacc3845bee75c25cad065f42fb / tree
229d869eaa613038cf2b36d69c7a1305d519445a and run 46172679185 remains
preserved.

After C1 certification, independent production-source review found two
remaining B1-A acceptance defects. The manual transport calls `settimeout` on
the response socket after `HTTPResponse.read()` consumes the final declared
Content-Length bytes and closes the response stream. Python 3.14.3 reproduced
this with an isolated socket pair; no provider connection was made. The index
parser and fixture also expected standalone CIK/Form label-value divs, while a
public SEC-shaped implementation fixture places Form in `div#formName` and CIK
in the `companyName` filer identity section. C2 corrects both while retaining
exact metadata checks and the existing manual-effect boundary.

The C2 corrective source commit is HEAD
82a6bb64973c2b48475365eabbf069bad3bed98c / tree
2b1cffc7fc2c225354229943b4a8ac586cdbae60, a direct child of C1
17ee3388d109bb68d474f18bc2e3158fdb8734a4. Its mapped feature run
46198325718, attempt 1, completed terminal SUCCESS: source-static,
active-tests, source-gates and all seven FULL lanes passed. The exact-source
prepublication admission passed FEATURE and PROSPECTIVE_DEVELOP with
IDENTITY_STABLE=True; its JUnit evidence records 3,023 passed and one skipped,
including all 11 new HTTP response lifecycle cases and the SEC index
compatibility cases. Focused tests passed 147 cases. Whole-repository Ruff
check, Ruff format check, and `git diff --check` passed. No local FULL ran.

The correction tests the shared bounded reader with inert standard-library
HTTPResponse objects over local socket pairs and uses the existing B1
acquisition/evidence test ownership.
Public markup evidence is the pinned public implementation's
[SEC-shaped fixture](https://github.com/fairquery/edgar-company-facts-filings/blob/8b0b979dada1885881e6028e47d58a715d2c0e52/mcp/scripts/smoke-test.mjs)
and [parser](https://github.com/fairquery/edgar-company-facts-filings/blob/8b0b979dada1885881e6028e47d58a715d2c0e52/mcp/src/filing-index.ts).
The exact Apple index HTML and generated XML were not retrieved in C2, so this
is structural compatibility evidence, not page-level Apple validation.

A separate no-effect source-authority timing diagnostic on the exact published
C2 source ran the shared FEATURE/PROSPECTIVE evaluator twice, using the
non-integrated feature-source mode because the feature branch remains separate
from `develop`: 155.128 seconds and 135.354 seconds. Their 290.482-second sum
exceeds the existing 30-second dispatch/body budget before either provider
operation is counted. The actual integrated-develop gate remains closed on
this unintegrated branch. B1-A's real acquisition readiness therefore remains
withheld; do not raise the budget or bypass authority checks in this
checkpoint.

B1-A continues to select one document-level route: the exact accession index
and its SEC-generated extracted XBRL instance. The plan remains bounded to two
GETs, 1,000,000 index bytes, 5,000,000 XML bytes, 6,000,000 total response
bytes, 10-second socket-operation timeout caps, and one shared 30-second
monotonic dispatch/body budget. It has no redirect, proxy or retry. The manual
real entrypoint remains isolated from startup, pytest, admission and CI.

The proposed first plan is Apple Inc., CIK 0000320193, original 10-K accession
0000320193-26-000026, filing date 2026-11-03, and period end 2026-09-26. Its
metadata names original aapl-20260926.htm at sequence 1 and SEC-generated
aapl-20260926_htm.xml at sequence 109 with indexed size 1,629,539 bytes. The
exact index page was not inspected and the XML was not downloaded in C2. The
expected 2026 taxonomy, fact QNames, contexts, period starts, security/share-
class mapping, and historical availability remain unverified. The correction
does not execute or authorize that plan.

The modern parser keeps the two assessed-tax revenue bases separate, retains
generic NetIncomeLoss without attributing it to common shareholders, keeps PPE
payments distinct from productive-asset payments, and maps named debt and
finance-lease facts without an aggregate. Exact context, period grain,
dimensions, unit algebra, signed Decimal values, precision, QName and document
provenance remain bound. No quarterly inference or TTM is added.

See the [B1-A architecture](architecture/152-pm2d-b1-a-practical-operational-financial-acquisition.md)
and [validation record](validation/arch152-pm2d-b1-a-practical-operational-financial-acquisition.md).
The prior offline ODFL discovery remains in the
[B1-N architecture](architecture/152-pm2d-b1-n-reusable-sec-financial-statement-ingestion.md)
and its [validation record](validation/arch152-pm2d-b1-n-reusable-sec-financial-statement-ingestion.md).

**Superseded C2 next-step instruction:** run a separate no-effect
source-authority performance review. C3 performed that review and recorded its
timing result above; its miss of the 10-second target keeps real acquisition
closed and requires separate design acceptance before any independently
qualified-source plus runtime-revalidation implementation. Do not reserve an
attempt, invoke the manual transport, integrate `develop`, or contact SEC or
Sharadar.

### Historical predecessor — PM2D-B1-N reusable SEC financial statement ingestion

B1-N is integrated at HEAD 89ea13bd32bca897cb0553d2457f66d17be543a0 / tree
892879f85b15956b5630eba145f0f7c26b2583e1, with feature FULL run 46137665359
and develop exact-feature certification reuse run 46139221971. It added
digest-verified offline extraction from the existing owner-held ODFL 2018
native instance. The data remains discovery-only: no PM2C operational fact,
receipt, security mapping, or snapshot was created. The frozen B1-R
ExcludingAssessedTax plan was not retargeted. See the linked B1-N architecture
and validation records above.

### Historical predecessor — PM2D-B1-R-C1-C2 SEC observation boundary

The accepted PM2D-B1-C1 parent is HEAD
`3c9aa6c1dad6db5417bc3622a671906c13731afc` / tree
`82cd1c2a151ed332e0c898476ddd1686b7ef5729`. Feature mapped FULL run
`46114211575` and develop acceptance run `46115517155` are terminal SUCCESS;
develop reused `exact_feature_certification`. B1-C1 remains the accepted
source-only/fake-only SEC/Sharadar comparison foundation.

PM2D-B1-R was published at HEAD
`91aa3119ed4f594f624b14e989982ec5cc496594` / tree
`1fb4cb0a917ee1c80b89b84c5278fde6dea27c4d`; feature FULL run
`46123188954`, attempt 1, was terminal SUCCESS. C1 preserves this parent and
corrects the native SEC endpoint, exact member extraction, production evidence
store, authorization rechecks, and timeout claims without changing the seven-
lane mapped FULL route.

C1 correction HEAD `edbf2df90791d735de6a3f409f7ce0d2de7cd056` / tree
`757e6383c73f4757d319f3f861a5af2b793149b2`; feature FULL run
`46128814136`, attempt 1, was terminal SUCCESS across all seven lanes. C2
closes a remaining timeout-accounting gap: partial bytes yielded before a
socket read timeout are recorded in `response_bytes_received`, while
`response_bytes` counts only fully preserved responses. No partial read is
retried or treated as a complete filing.

The SEC operational route is
`SEC_OPERATIONAL_FIRST_OBSERVED_PATH_READY_PENDING_EXACT_SUBJECT_AND_REVIEW`:
after an independently established issuer-to-security/share-class mapping, an
exact annual 10-K observation can support a PM2C operational fact with
`available_at` and `observed_at` no earlier than trusted local receipt and a
snapshot cutoff at or after receipt. Historical reconstruction remains
`SEC_HISTORICAL_RECONSTRUCTION_BLOCKED`: SEC acceptance time, filing date, a
fixed delay, and current receipt do not prove historical public availability
of the exact version. SEC Feed and Oldloads are potential later witness
research routes, not admitted sources. Sharadar stays
`SHARADAR_VERSION_OR_ENTITLEMENT_UNQUALIFIED`: public ARY/ARQ documentation
does not prove immutable historical version retrieval or exact vendor
availability, and the project’s entitlement/retention terms remain unresolved.
No comparison is claimed, no real observation is authorized, and no SEC or
Sharadar filing/fact endpoint was contacted in this checkpoint.

The SEC parser and synthetic fake-transport harness are separate from the
manual real transport entrypoint. The production entry takes actual admission
and effect-authorization record paths, enforces the exact file store and
canonical one-shot attempt, rechecks authority immediately before its single
GET, and preserves original bytes separately from parsed records. Local
response receipt is not publication time. The entrypoint is not imported by
application startup, source-admission code, pytest, or CI; routing checks guard
that boundary. Synthetic tests use private fakes only, and a successful
synthetic parse creates no PM2C `SourceFact`. The finite plan remains
non-executable until the real issuer/security, CIK, accession, fiscal context,
concept, and document are selected and reviewed.

PM2C remains closed. PM1 remains disarmed and preview-only; PM2A real account
reads remain unauthorized; Arch149 remains sealed. **Next step:** ChatGPT
reviews the exact C1 corrective diff, FEATURE and PROSPECTIVE_DEVELOP
prepublication admission, and terminal mapped feature FULL evidence. Do not
integrate `develop` or execute the proposed observation plan in this
checkpoint. Any later request needs an exact reviewed plan, current successful
source admission, and separate short-lived plan-bound effect authorization.
PM2D-B2 price/action qualification remains separate.

See [Architecture 152-PM2D-B1-R](architecture/152-pm2d-b1-r-real-fundamental-observation-readiness.md),
its [validation record](validation/arch152-pm2d-b1-r-real-fundamental-observation-readiness.md),
the accepted [PM2D-B1 source contract](architecture/152-pm2d-b1-sec-sharadar-bounded-qualification-source.md),
its [validation record](validation/arch152-pm2d-b1-sec-sharadar-bounded-qualification-source.md),
and the [PM2D-A qualification](architecture/152-pm2d-data-source-capability-and-provenance-qualification.md).

### Historical PM2B design checkpoint

PM2B was the preceding design-only checkpoint. Its architecture and validation
records froze the source-observation -> point-in-time fact -> validated/derived
feature -> research snapshot -> later policy chain, V1 family formulas,
provenance, seven availability states, Qlib/PyPortfolioOpt review, and
AI/optimizer firewalls. PM2B introduced no Python, tests, dependencies,
provider, real data, AI request, or execution path. Its records remain
historical design authority for PM2C and do not constitute PM2C publication or
acceptance evidence.

### Historical PM1/PM2A checkpoint chronology

Architecture 152-PM1 is **SOURCE/CERTIFICATION ACCEPTED and FAST-FORWARD
INTEGRATED** at HEAD `0fc38b187169ce2322bca108751b4c05fe4078c0` / tree
`17426689d0eb381491654bb03caa28e0b29899ea`, direct parent
`e578a7ff0e128a1f9895a9df82296f73f550e9c5`. Feature source-gate run
`45954491120`, attempt 1, is terminal SUCCESS: source-static, active-tests and
all seven mapped canonical FULL lanes passed, totaling 18,614 passed, 10
skipped and zero failures/errors. Broad-1 was the slowest lane at 292.368
seconds, below the unchanged 300-second ceiling. No local FULL was run.

Develop source-gate run `45956617137`, attempt 1, is terminal SUCCESS on the
exact accepted source with
`DEVELOP_CERTIFICATION_REUSE=True REASON=exact_feature_certification`.
Active-tests, full-tests, certification-tests and certification-full were
skipped, so no duplicate FULL ran. PM1 therefore has closed source,
certification and integration gates.

PM1 remains a synthetic/disarmed operational foundation only. It grants no real
Robinhood/OAuth/credential access, broker/order effect, real AI-provider
request, production mutation, Arch149 admission or sealed 2024+ confirmation
access. Its account-adoption, recommendation, deterministic risk, preview-only
planning, durable service and synthetic desktop contracts remain as documented
in [Architecture 152-PM1](architecture/152-pm1-account-aware-portfolio-manager.md)
and the [validation record](validation/arch152-pm1-portfolio-manager-foundation.md).

Architecture 152-PM2A's source-only implementation is **SOURCE/CERTIFICATION
ACCEPTED** at C3 HEAD `834ac5b942eb436ab7d06809953f21f7a0f8fcc5` / tree
`0051affa15e94253a15a47c7d51e6f5b9ca625ec`. C3 mapped run `45984464000`,
attempt 1, is terminal SUCCESS: source-static, active-tests, all seven mapped
canonical FULL lanes, and source-gates passed. No local FULL was run.

C4 feature docs-only run `45987424791`, attempt 1, passed source-static and
source-gates; other profiles were skipped. The C4 develop run `45988604704`
was terminal FAILURE: two full-test shards passed test verification but
exceeded the 300-second hygiene threshold at 331.893s and 419.295s. Source-
static passed, source-gates failed because FULL_RESULT was failure, and the
other profiles were skipped. ChatGPT classified this as
`DEVELOP_FULL_HYGIENE_BUDGET_FAILURE`, not
`PREPUBLICATION_COVERAGE_DEFECT`; the preserved run was not retried.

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

The public-reference review, bounded capability matrix, and metadata-only
schema qualification path are recorded in
[Architecture 152-PM2A](architecture/152-pm2a-brokerage-observation-and-reconciliation.md)
and its [validation record](validation/arch152-pm2a-brokerage-observation-validation.md).
The source prepares an inert, create-once read qualification operation bound to
literal expected HEAD/tree and an explicit account fingerprint; no
attempt/evidence directory was created. Actual provider schemas and account-wide
open-order semantics remain unobserved. Order visibility remains
`CURRENT_PROVIDER_ORDER_SCOPE_UNQUALIFIED`; `ROBINHOOD_AGENTIC_BOUNDED` is not
promoted to exhaustive coverage.

No provider, OAuth, credential, account, or order read occurred. No review,
placement, cancellation, transfer, broker, or production effect occurred.
Real read-only qualification remains **NOT YET AUTHORIZED** and PM1 remains
closed and disarmed.

At that historical PM2A checkpoint, PM2B was the next design milestone; the
current PM2B checkpoint is recorded above. Arch149's frozen 2024-2026
confirmation remains sealed.

### Terminal Architecture 151 background

Architecture 151 E1 through E1-C3 is SOURCE/CERTIFICATION ACCEPTED and
FAST-FORWARD INTEGRATED at `60b5016d960eac6d916080ad298d98945d40358c` /
`b18af8f7bef3bc2a97900544ae82e6e034926932`. Feature FULL `45739318873` and
exact develop reuse `45753356448`, both attempt 1, are terminal SUCCESS;
no duplicate FULL ran. The evaluator, durable one-shot operator, realized-net
accounting, statistical qualification, diagnostic report, and source-bound
candidate evidence are implemented and synthetic-tested. See the handoff and
owning Architecture 151 documents for exact evidence and limitations.

The first real Arch151 E1 observation is permanently CONSUMED / FAILED /
SOURCE_LOAD_FAILED; no candidate was evaluated. E2 corrected the incompatible
Arch150 discovery-stage versus full-development custody contract without
changing Arch150 or the frozen strategy design. E2 is SOURCE/CERTIFICATION
ACCEPTED and FAST-FORWARD INTEGRATED at
`7c9c398cd82f917b51ce4ddba5488df937ea46ac` /
`d2e3067a285cc309fea6989f145203b08e86eabd`. Feature FULL `45769306690` and
develop exact reuse `45772034607`, both attempt 1, are terminal SUCCESS.
E2's consumed one-shot observation loaded accepted source history and then
failed before completing an annual artifact: `UNCLASSIFIED_FAILURE` / `ValueError`,
source digest `69537a0b180bf995f1e645bda5e7b25fc32f66d2f5c6104a407d57e764a7b40b`,
no annual artifacts, null report/source-binding IDs, `NOT_EVALUATED`, and no
automatic retry. Its exact raising statement is unknown. E1 and E2 failures
are not negative strategy results; both roots and their evidence are immutable.

E3 corrects demonstrated finite-precision risk validation, adds representative
annual replay coverage and sanitized failure attribution, and documents a
separate offline-diagnostics proposal. Its mapped FULL run `45797405811`,
attempt 1, is preserved as a terminal timing failure: broad-1 took 408.168
seconds against the unchanged 300-second ceiling, with 2,442 passes, one skip,
and no test failures or errors. E3-C1 is SOURCE/CERTIFICATION ACCEPTED and FAST-FORWARD INTEGRATED.
All seven mapped FULL lanes passed the unchanged 300-second ceiling; exact
develop certification reuse succeeded. See the handoff for identities and
the validation plan for the preserved red run and timing audit. No E3/E3-C1
custody-content read or real replay occurred.

E4 implements a read-only exact-source preflight and a reusable offline runner
with separate smoke-only and complete campaign modes. Smoke covers the fixed
2019 population through the actual diagnostic simulator without qualification
or attestation. Campaign requires that smoke, then uses the frozen annual
simulator, complete 480-record composition, canonical report and existing
source-attestation/evidence gates. Both modes use create-once UUID attempts,
bounded progress, sanitized failures and partial evidence. E4/E4-C1 are
SOURCE/CERTIFICATION ACCEPTED and FAST-FORWARD INTEGRATED. No real E4 CLI
operation or accepted-custody content read occurred during implementation. Synthetic tests covered CLI
argument sanitization, stubbed preflight display and rejection of synthetic
provenance by the real attestation issuer.

E4's first mapped FULL attempt `45916194897`, attempt 1, is preserved as a
terminal timing failure on broad-1: 301.670 seconds against the unchanged
300-second gate. The lane completed with 2,449 passed, one skipped, and zero
test failures or errors; source-static, active-tests and the other six lanes
passed. Failed job `140236126413` retains timing artifact `15162936229`.
E4-C1 shares one module-scoped generated five-year SPY/QQQ history between the
480-record annual regression and E4 smoke/partial tests. Its paired five-test
selection passed and fell from 93.17 to 69.90 local seconds, without changing
the annual or 1,056-record smoke assertions. This is a test-fixture correction;
production source and certification timing inputs are unchanged. E4-C1
passed all seven mapped FULL lanes; exact develop certification reuse passed.
See the handoff for exact identities and the validation plan for timing evidence.

Architecture 150 remains terminal: 24 evaluated, 0 qualified,
`NO_HOLDOUT_CANDIDATES`; no rerun or mutation. Arch151 reuses its accepted
2016-2023 sparse SPY/QQQ custody without reacquisition. The frozen 16 programs /
32 slots score five expanding years (2019-2023) under BASE 2 bps/fill,
STRESS 5 bps/fill and ZERO diagnostic: 480 fold-cost records. Effective DSR
trial count is 64. The accepted E4 real campaign completed all 480 records
and DSR_VERIFIED; zero of 32 slots qualified. See the handoff and validation
plan for the terminal evidence. No candidate advances.
The adjusted-price SPY comparator is not separately reconstructed dividend
cash-flow total return. Statistical unavailability, incomplete/failed replay,
and a valid zero-survivor result are distinct outcomes.

Architecture 151's research and execution are closed. PM1 source,
certification and integration are also closed as recorded above. PM2A is a
separate source-only observation checkpoint; it does not reopen Arch151 or
authorize Arch149 confirmation. Any later real Robinhood read requires its own
exact-source review and separate authorization.
Preserve the E4 and E3 red runs. E1 and E2 public execution routes remain
retired and fail closed even if the E2 evidence root is missing. E4 is a
distinct current route; it does not resume, replace, or mutate either consumed
predecessor. Review any future development result and its full trial accounting
before a separately reviewed later-period decision. 2024–2025 and Jan–Oct 2026
remain sealed; real later-period readers/issuers are not implemented.
Documentation or source publication does not authorize real replay,
provider/credential access, broker/order effects, or 2024+ access.

### Product direction and conditional roadmap

The long-term day-trading objective remains a same-day system that does not
force trades and ends each session flat. Arch151 completed development with no
qualified survivor; its conditional holdout/extension will not run. The current
product priority is the separate operational AI Portfolio Manager before
another intraday strategy campaign.

The separate portfolio-manager product is a longer-horizon, continuously
monitoring desktop application on its own brokerage account. It should adopt
and reconcile an existing portfolio (holdings, quantities, cost basis, entry
history, cash and orders), research holdings and new opportunities, and issue
reasoned buy/sell/hold/rebalance decisions subject to deterministic risk,
position sizing and execution constraints. Multi-day holdings are permitted;
mandatory intraday liquidation is not part of its portfolio policy. Cost basis
informs decisions but does not replace forward return/risk assessment. Share
safe research, market data, authentication, reconciliation, audit and GUI
infrastructure; isolate account authority, strategies, risk and state.

Arch149 is the initial portfolio research candidate, not a proven strategy or
an operational authorization. Preserve its exact frozen 2024-2026 confirmation
contract: no partial-2026 peek or real confirmation until calendar 2026 is
complete. Source-only portfolio framework and synthetic/read-only readiness
work may precede that date under separate review. No live trading is granted.
Both products aim to outperform a comparable S&P 500 total-return benchmark
net of costs and with explicit risk reporting; neither is guaranteed to do so.
After the PM source foundation, follow its separately reviewed integration and
read-only readiness boundaries before returning to reusable AI-assisted edge
discovery, predictive features, ML, or independent intraday strategy work. Do
not mutate the frozen Arch151 or Arch149 trials.

---

## Prior integrated milestone context

Architecture 148-B2-A-C1 is **SOURCE/CERTIFICATION ACCEPTED and FAST-FORWARD
INTEGRATED** at HEAD `0ebeaef7ea8ee83677d775fe66d037efa76c8cf1` / tree
`e16fe3aeec6a862c0d7ad7dd35e4171c1d3385e7`, direct parent
`298bba38cf61d506fec68cb7034fc66a58218078`. Feature source-gate
`44507842755`, attempt 1, is terminal SUCCESS with source-static, active-tests,
source-gates and all seven mapped canonical FULL lanes passing. Develop
source-gate `44616906540`, attempt 1, is terminal SUCCESS with
`DEVELOP_CERTIFICATION_REUSE=True`, reason `exact_feature_certification`, and
`IDENTITY_STABLE=True`; active-tests, full-tests, certification-tests and
certification-full were skipped, so no duplicate FULL ran. The local integration
checkout was then proved clean at the exact accepted HEAD/tree.

Dashboard: B2-B attempt `fd8aa437-c748-4d5b-a52f-1e58b2ca5953` at
`F:\AI\temp\arch148-b2-fd8aa437-c748-4d5b-a52f-1e58b2ca5953` remains
CONSUMED / BLOCKED / PAGE_LIMIT_REACHED / NO RETRY. Credential reads: 1;
provider attempts/pages: 64/64; QQQ raw/regular-slot/off-slot bars: 162426 /
78057 / 84369; unresolved intent: NONE; Robinhood/broker/order/production/
FINAL_HOLDOUT/baseline effects: 0. The immutable attempt cannot be retried.

Later attempt `bb1a784b-98d1-41fd-8d95-aa9fa463d5c9` at
`F:\AI\temp\arch148-b2-bb1a784b-98d1-41fd-8d95-aa9fa463d5c9` completed
acquisition with 1 credential read, 430/430 pages, 0 unresolved pagination
intents, and null end cursors for all three symbols. The preserved data failed
the original dense B1 downstream qualification:
QQQ 148 pages / 349805 raw / 156379 observed / 17 missing;
TQQQ 141 / 331112 / 156376 / 20 missing;
SQQQ 141 / 328679 / 156376 / 20 missing. The missing-slot sets share 17
timestamps and have a 23-timestamp union. This attempt is CONSUMED / BLOCKED /
`QUALIFICATION_BAR_COUNT_MISMATCH` / NO RETRY. It remains separate from the
older fd8aa page-limit incident.

B2-A-C1 preserves B1 and now implements validated raw-to-B1 exact-slot
projection, v2 per-symbol raw/qualified/excluded evidence counts, ceilings of
192 pages per symbol and 576 total attempts, and 0.5-second minimum pacing
between provider-request starts after the first. C1 source work, certification
and integration performed zero credential/provider, Robinhood, broker, order,
production, baseline or FINAL_HOLDOUT effects.

`ARCH148_B2_A_C1_TRANSITION_NATIVE_STDERR_REGRESSION` records one integration
wrapper defect: the local fast-forward and `git push origin develop` both
succeeded, but the wrapper combined `$ErrorActionPreference='Stop'` with native
stderr redirection and converted Git's normal remote-status stderr into a
terminating `NativeCommandError` before the final verification prints. GitHub
then proved both remote refs at the accepted SHA, develop CI ran normally, and
a separate read-only local proof established the clean integrated HEAD/tree.
No duplicate push/merge or source/protected effect occurred. Existing workflow
rules already prohibit this stderr-unsafe pattern; no workflow-source change is
needed.

The Architecture 148 public-reference completion wave is independently
SOURCE/CERTIFICATION ACCEPTED and FAST-FORWARD INTEGRATED at HEAD
`6fb78af8c2e07d906629fd95277343eb6d54fde3` / tree
`01091cea96aa3aba6e5de8b88b64d8f722f116ba`, direct parent
`e11840c2ec7054c79183b3e33aee032f427d1a69`. Feature mapped FULL run
`44673337558`, attempt 1, is terminal SUCCESS; develop run
`44679168920`, attempt 1, is terminal SUCCESS on the exact accepted SHA.

The offline requalification of immutable `bb1a...` raw acquisition evidence is
independently ACCEPTED. Evidence:
`F:\AI\temp\arch148-b2-offline-requalification-b9a8babd-4869-466d-a81f-fae08fe2aae5\evidence.json`,
65,688 bytes, SHA-256
`bdad3ab1f387617e2cef35644680e397c94d113f77f48cc242857151b352788d`.
It binds dataset identity `0308b694-c718-5b1a-a51c-9fcc4516bb81` /
SHA-256 `0ba8b2437ef27a98fc48855aa8bb8d27ca3cdc0f2888e214305dde760686dbe0`
and custody identity `dbcced6a-b4cc-5d36-a33b-5e6df3d82baa` /
SHA-256 `93db9a9163cf445fdfd61abe68559196d240b09c1c9b70cdc0f7f452e3e8708b`.
Observed regular-session bars are QQQ 156379, TQQQ 156376 and SQQQ 156376;
missing counts are 17/20/20 with 17 common and 23 union missing slots and zero
fully missing expected sessions. Requalification performed zero credential,
network/provider, Robinhood/broker, order, production-state, FINAL_HOLDOUT or
baseline effects. The consumed `bb1a...` acquisition remains immutable and NO
RETRY.

[Architecture 148 churn research](validation/arch148-churn-research.md) is
independently SOURCE/CERTIFICATION/EVIDENCE ACCEPTED and FAST-FORWARD
INTEGRATED at HEAD `be30617594e197f372438dba19d325fd8737b850` / tree
`57d5e80bd1933d59faf5da07f0ea293eac34b323`, direct parent
`0e82457d71e584dc526b5e377d7f90867e515879`. Feature mapped FULL run
`44695628477`, attempt 1, is terminal SUCCESS with source-static,
active-tests, source-gates and all seven canonical FULL lanes passing. Develop
run `44698088183`, attempt 1, is terminal SUCCESS on the exact integrated SHA;
source-static and source-gates passed while active/FULL/certification execution
was skipped, so no duplicate FULL ran.

Accepted OPEN research evidence is
`F:\AI\temp\arch148-churn-research-731f1ee4-53a1-4bdf-8979-5eef493d9f4a\research.json`,
299,259 bytes, identity `19dcca18-7080-541d-9864-d730c68471e0`, SHA-256
`5baa7ef9e035f72428c623c798fb9653aa43339027c03e8e417d16c52e08aca8`.
It binds the accepted sparse dataset/custody/requalification/baseline inputs,
all four frozen variants, both cost models and nine OPEN partitions per run.
CONTROL reproduced the accepted baseline. Opposite confirmation roughly halved
trade count, but CONTROL, opposite confirmation, 15-minute cooldown and
30-minute cooldown are all economically REJECTED: every variant lost money in
every 2016-2023 calendar-year OPEN slice at `CONSERVATIVE_10_BPS`; the best
descriptive result, 30-minute cooldown, still returned about `-99.4027%`
across OPEN. No variant was selected. `FINAL_HOLDOUT` remained sealed and all
recorded credential/network/provider/Robinhood/broker/order/production effects
were zero. Live promotion still requires a viable strategy plus the existing
provider-scope, whole-share stop, approval-linkage and risk/notional blockers.

The active research roadmap is the
[AI Strategy Discovery Campaign v1](validation/ai-strategy-discovery-campaign-v1.md).

Generation 0 is accepted. Generation 1 consumed the exact frozen 22-program
daily multi-asset population once over the 2019-2021 discovery partition.
Accepted G1 identities are proposal set
`b2b3cadc-c11d-5a7a-be0b-5a2e16b9b39b`, batch
`fd53330e-82ff-58a3-99b8-1818b9a0bbc0`, analysis
`d5ca081e-7490-5590-921d-10cee373d012` and terminal ledger
`68418f44-7db0-5080-a6bd-a956a928bd4a`. G1 consumed 22 trials:
12 SHORTLISTED and 10 ECONOMICALLY_REJECTED. Its immutable evidence remains at
`F:\AI\temp\ai-strategy-discovery-g1-run-fd53330e-82ff-58a3-99b8-1818b9a0bbc0`
and must not be regenerated or overwritten.

Generation 2 is also consumed and must not be rerun or mutated using visible
confirmation results. Its proposal set is
`c958130d-7594-535b-aa46-065525a10c46`, batch
`8c85731c-75dd-5a60-9456-10f237a6b0dd`, analysis
`821697c8-9917-5b76-b519-f81a2452d7f6` and terminal ledger
`e86be80c-562c-5243-bc56-9e4a9e4c9f6d`. It consumed six G2 trials:
0 CONFIRMATION_PASSED and 6 CONFIRMATION_REJECTED. The frozen momentum-admission
recombination hypothesis is rejected. Total campaign evaluated trials are 28.
The G2 evidence root is
`F:\AI\temp\ai-strategy-discovery-g2-run-8c85731c-75dd-5a60-9456-10f237a6b0dd`.
`FINAL_HOLDOUT` remains sealed.

The G1 selection-bias source checkpoint is independently
SOURCE/CERTIFICATION ACCEPTED and FAST-FORWARD INTEGRATED at HEAD
`c26315b37c9b5fce355f323484f639368ce95749` / tree
`b3c678459062d24ae67f901b40cf7bc496ea6b87`, direct parent
`170790fb60615e57c26e6a6c073834d4c94bb03a`. Feature mapped FULL run
`44881687514`, attempt 1, is terminal SUCCESS with source-static, active-tests,
source-gates and all seven mapped FULL lanes passing. Develop run
`44882606523`, attempt 1, is terminal SUCCESS with exact feature-certification
reuse; active/FULL/certification execution was skipped, so no duplicate FULL ran.

The accepted source reconstructs all 176 continuous stress equity traces from
the accepted G1 fills and adjusted closes without replaying strategy signals,
requires exact accepted equity-trace identities, builds one equal-weight
eight-sleeve daily return series for each of all 22 G1 programs, and applies the
frozen 22-trial Deflated Sharpe Ratio plus the separately labeled
28-trial Bonferroni PSR sensitivity. Only the 12 original G1 shortlists were
eligible for SELECTION_BIAS_PASSED/REJECTED.

The real selection-bias observation is CONSUMED at source
`d68672d998b059d677fdc0a05e225a3c9689c1fc` / tree
`a771f9d51e6fa3570071b237756ba6d3141a78bb`. Report identity
`854a1c95-f236-5dd7-9706-41035dd7fdf7`, SHA-256
`99e407ea3f646ecdd3ce17d9652356b1d0ee40bc0504d639841d2fcffd8bd708`,
is preserved at
`F:\AI\temp\ai-strategy-discovery-selection-bias-854a1c95-f236-5dd7-9706-41035dd7fdf7\selection-bias.json`.
All 12 eligible G1 shortlists were SELECTION_BIAS_REJECTED; zero passed. The
best shortlisted DSR was about 0.918051, below the frozen 0.95 threshold, and
its one-sided campaign PSR p-value was about 0.0139583 versus
`0.05 / 28 = 0.001785714...`. No walk-forward candidate survives this daily
campaign. The observation added zero new strategy trials, replayed no strategy,
read no G2 artifact, performed zero provider/broker/production effects, and
kept `FINAL_HOLDOUT` sealed. Do not tune, mutate, rerun, or reopen this daily
branch using the visible G1/G2/DSR results.

The Architecture 148 late-session intraday-momentum source checkpoint for
`OPENING_DRIVE_LATE_CAPTURE_V1` is independently SOURCE/CERTIFICATION ACCEPTED
and FAST-FORWARD INTEGRATED at HEAD
`370ebccf52a61e91979bc61efaac0001dd563be6` / tree
`49dbdc10401203422d5f8af7d4a936d9cd92a7f3`, direct parent
`92affe94d076b6035ad7e511ef7625335127f5e3`. Feature mapped FULL run
`44888198054`, attempt 1, is terminal SUCCESS with source-static, active-tests,
source-gates and all seven mapped FULL lanes passing. Develop run
`44889299328`, attempt 1, is terminal SUCCESS with exact feature-certification
reuse; active/FULL/certification execution was skipped, so no duplicate FULL
ran.

The source preserves exactly one frozen candidate, explicit XNYS authority,
previous-close/first-half-hour direction, close-minus-35-minute scheduled entry,
one-entry-per-session, the existing 3% stop/safety/forced-flat semantics, and
the two accepted cost cases. The preserved QQQ data-readiness veto is recorded
separately from strategy eligibility and was frozen before real results.

The one-shot real OPEN observation is CONSUMED and terminally
`ECONOMICALLY_REJECTED`. Report identity
`42355698-d57e-5f6b-8347-6a752e5b4572`, SHA-256
`e6349ea0c7f1e1b09f165bede8c93b68fb6bc6168940fda0ae2270bf9079f19b`,
is preserved at
`F:\AI\temp\arch148-intraday-momentum-research-42355698-d57e-5f6b-8347-6a752e5b4572\research.json`.
ZERO_COST OPEN_FULL returned about +24.96%, but CONSERVATIVE_10_BPS returned
about -97.65%; the median conservative annual return was about -39.86%, with
only 2020 positive among the eight calendar-year partitions. The opening-drive
direction hit rate was about 49.48%, and both TQQQ and SQQQ realized mean
returns were negative under conservative costs. No confirmation/holdout step is
authorized. Do not tune, threshold, retime, rerun or mutate this hypothesis from
its now-visible P&L.

The observation performed zero credential/network/provider/Robinhood/broker/
order/production effects, zero baseline replay, and zero `FINAL_HOLDOUT`
access. `FINAL_HOLDOUT` remains sealed. No earlier frozen unevaluated trading hypothesis remained after that closeout.
At that historical closeout, Architecture 149 was retained as a secondary
benchmark. Its exploratory result and frozen 2024-2026 confirmation contract
remain immutable; the current conditional portfolio priority is stated above.

The next historical intraday research campaign was
[Architecture 150 intraday AI day-trading campaign](architecture/150-intraday-ai-day-trading-campaign.md).
It targets frequent same-day opportunities on SPY/QQQ, mandatory end-of-session
flatness, bounded AI-generated deterministic intraday programs, realistic
per-fill costs, full trial-ledger selection-bias correction, an untouched
2024-2025 historical holdout, and a fixed Jan-Oct 2026 recent-regime extension.
This uses completed historical periods available now and does not require
waiting for calendar year-end. The Architecture-150 foundation is
SOURCE/CERTIFICATION ACCEPTED and FAST-FORWARD INTEGRATED at HEAD
`df504d166690ed7e6d2b67b5376565926b76baed` / tree
`9431111706710406baf336a7fd6a16f00a8db36a`. D1 data-custody source is also
SOURCE/CERTIFICATION ACCEPTED and FAST-FORWARD INTEGRATED at HEAD
`55f3bd8ae91c73c15e073c5a13e848f24c919bb9` / tree
`23daa9536fbf73f9c706e5e2661f6b3623dba1d3`. Its original publication
`a5bc7ec6bde787490ced14457d7b9bc83ed6e9f4` / run `44990894674` remains
preserved terminal-red portability evidence; corrective feature FULL
`44995353037`, attempt 1, is terminal SUCCESS. Develop run `44997145175`,
attempt 1, is terminal SUCCESS with exact feature-certification reuse and no
duplicate FULL. The first Architecture-150 real acquisition is now CONSUMED / BLOCKED /
`MISSING_EXPECTED_SLOT` / NO RETRY at
`F:\AI\research-data\arch150-intraday-data-custody\arch150-d1-a8d5975b-a3e9-4917-a8a8-2809e191fa20`.
Both streams exhausted: SPY 158 pages / 1,577,355 raw / 781,876 regular /
104 missing; QQQ 148 pages / 1,474,748 raw / 781,865 regular / 115 missing.
Credential reads were 1 and provider requests 306; all strategy/holdout/2024+/
Robinhood/broker/order/production effects were zero. The attempt is immutable
and cannot be retried. Current Alpaca bar semantics permit absent minute bars when no qualifying trade
exists. D1R offline sparse-custody source is SOURCE/CERTIFICATION ACCEPTED and
FAST-FORWARD INTEGRATED at HEAD
`fd0eb9073d55cbb5b1dba2f0fb35ce00317855c1` / tree
`bec66738a1796a0300b1dd5bbd503675203eb506`, parent
`f376f10840ab40723af6393b9918fab67702a073`. Feature mapped FULL
`45012246733`, attempt 1, is terminal SUCCESS. Develop run `45015293875`,
attempt 1, is terminal SUCCESS with exact feature-certification reuse,
`IDENTITY_STABLE=True`, `OVERALL=PASS`, and no duplicate FULL. The first real offline D1R invocation is now CONSUMED / BLOCKED /
`OUTPUT_CREATE_FAILED` / NO AUTOMATIC RETRY. It exited 21 before creating the
fresh output directory and produced no sparse artifacts; all preserved D1 input
hashes/page counts remained unchanged and all new external/strategy effects
were zero. The sanitized observation does not prove the exact OS exception.
Source review identified a bounded output-path boundary defect class: the
validator canonicalizes only for checking while the writer uses the original
Path, control characters are not rejected, and there is no CLI path boundary to
avoid Windows Python-literal escaping. D1R-C1 is SOURCE/CERTIFICATION ACCEPTED and FAST-FORWARD INTEGRATED at
`3afcc5b24845c6ed4e50dd4bbfe34d9deb076d5d` / tree
`f393498786060a6e55eed545f6fdd44ecea49f4d`. Feature mapped FULL
`45087988867`, attempt 1, is terminal SUCCESS. Develop run `45100486575`,
attempt 1, is terminal SUCCESS with exact feature-certification reuse,
`IDENTITY_STABLE=True`, `OVERALL=PASS`, and no duplicate FULL. The corrected real offline D1R observation is now CONSUMED /
`OFFLINE_SPARSE_CUSTODY_READY_FOR_INDEPENDENT_REVIEW` and sparse custody is
accepted. Dataset `ff5a3847-09c2-5902-b174-9e77eebf7d53` /
`0070a5c0cfa5cd7878253d93bc0895b46da28d8b5e2a71395e66ce904b3f85dd`
contains the preserved 2016-2023 SPY/QQQ regular-session observations with
explicit gaps only: SPY 104 missing, QQQ 115 missing, 64 common / 155 union,
across 9 affected sessions, with no fully missing sessions and zero
duplicates/malformed bars. All requalifier protected-effect counters were zero
and the original D1 custody remained unchanged. D2 sparse-replay semantics are
SOURCE/CERTIFICATION ACCEPTED and FAST-FORWARD INTEGRATED at HEAD
`6fb7b128d83b4846b384bb1709f0ee4e724d173d` / tree
`7fd5ea4c516a7f97ce2f5227befd4dbef4e3a802`. Feature FULL run `45113622952`,
attempt 1, is terminal SUCCESS; develop run `45122666587`, attempt 1, is
terminal SUCCESS with exact feature-certification reuse and no duplicate FULL.

The canonical G1 population is now frozen in source under
`arch150-g1-pre-evaluation-population/v2`, manifest
`7e179cbc-18cf-59ce-9116-899cc876ece0`: 24 ordered one-minute trials, 8 per
family, 12 SPY and 12 QQQ. Each slot binds program semantics, source symbol and
resolution. A unique STRESS discovery trial with any trade advances to
SHORTLISTED; discovery metrics and BASE/ZERO diagnostics do not choose winners.
Real G1 discovery is consumed. The validation observer authenticates that
report and takes its complete frozen candidate set. The subsequent accepted
validation is terminal as recorded in the current milestone above; 2024+
remained unopened.

Architecture 149 defined the independent strategy family:
`MONTHLY_CROSS_ASSET_DEFENSIVE_ROTATION_V1`. It is a single low-turnover,
monthly cross-asset relative-strength rule over the accepted eight-ETF A147
universe, with a strict positive-momentum-to-ETF / nonpositive-to-CASH gate and
no parameter grid. 2016 is warmup; 2017-2023 is exploratory evidence only.
2024-2026 data remains outside the current input boundary and may be acquired
only after a surviving exploratory result and a separately frozen confirmation
contract.

The Architecture-149 source checkpoint is independently
SOURCE/CERTIFICATION ACCEPTED and FAST-FORWARD INTEGRATED at HEAD
`57087af056767c59ee48e3edb86063ac4f20c10d` / tree
`da80c3f560d54d959822f7716a50fc45c3ead716`, direct parent
`088f5aa4581bcb2b211c69f71f447ab9cb98e645`. Feature mapped FULL run
`44914956812`, attempt 1, is terminal SUCCESS with source-static, active-tests,
source-gates and all seven FULL lanes passing. Develop run
`44935678418`, attempt 1, is terminal SUCCESS with exact feature-certification
reuse and no duplicate FULL.

The accepted evaluator binds the exact A147 dataset identity and canonical
SHA-256 before replay, physically rejects post-2023 bars, retains December 2023
as a terminal non-executable target without a 2024 lookup, and implements one
continuous $100,000 BASE/STRESS portfolio path.

The one authorized 2017-2023 exploratory replay is CONSUMED and classified
`EXPLORATORY_CANDIDATE_ONLY`. Report identity
`8a3d7c3a-d2f9-5f10-91e6-ba06c3935d84`, SHA-256
`69f941721aaba736cef45b80543f7a238a30dcdb74f03c046c3fc01aabb5dbcf`,
is preserved at
`F:\AI\temp\arch149-monthly-defensive-rotation-8a3d7c3a-d2f9-5f10-91e6-ba06c3935d84\research.json`.
Under STRESS it returned about +82.59% across 2017-2023, CAGR about 8.98%,
maximum drawdown about 28.15%, Sharpe about 0.5183, median annual return about
10.86%, and six of seven calendar years positive. The result consumed exactly
one Architecture-149 strategy trial and performed zero provider/broker/
production/FINAL_HOLDOUT effects.

The 2024-2026 confirmation contract is now frozen before any confirmation data
is opened. Partial 2026 or year-to-date confirmation is forbidden. Source-only
confirmation support remains deferred until the portfolio roadmap calls for it;
real confirmation data acquisition/replay must wait until calendar 2026 is complete.
See
[Architecture 149](architecture/149-monthly-cross-asset-defensive-rotation.md)
and its
[validation plan](validation/arch149-monthly-cross-asset-defensive-rotation.md).

The previously frozen OPEN-only design remains in
[Architecture 148 late-session intraday momentum research](validation/arch148-intraday-momentum-research.md).
It is a materially different entry/holding architecture, not another churn
threshold: QQQ's first-half-hour return from the previous regular-session
close supplies one direction for the day; the strategy may make at most one
scheduled TQQQ/SQQQ entry at official close minus 35 minutes and then holds
until the existing 3% hard stop, a safety exit, or the existing forced-flat
boundary at close minus 5 minutes. EMA/VWAP/RSI regime flips, cooldowns and
same-session re-entry are not part of this candidate. The design uses only
the accepted sparse OPEN dataset, both accepted cost cases and the existing
2016-2023 reporting partitions. Executable source is now accepted/integrated;
no real OPEN result is claimed yet. `FINAL_HOLDOUT` remains sealed and all provider/broker
boundaries remain unchanged.

The accepted sparse OPEN baseline remains unchanged at
`F:\AI\temp\arch148-open-sparse-baseline-e3e27c29-8a9d-41c5-9ac0-d89a1d4cb5d1\baseline.json`,
SHA-256 `38cbba9beae664c675670af1ad96e86a56df2a9060c6cb924c1ad51ea4f9b85f`.
It records 6,233 `ZERO_COST` and 6,235 `CONSERVATIVE_10_BPS` trades, 5,446 and
5,439 regime exits respectively, and `-99.998648%` conservative return. The
baseline economics are rejected; these values are not churn results.

Architecture 148 is now the current product direction under [the frozen pivot design](architecture/148-tqqq-sqqq-runtime-pivot.md). The canonical pinned source/runtime/public-reference map is [the 148 parity matrix](validation/arch148-runtime-parity.md); it records local source/tests, external licenses, adopted behavior and intentional exclusions, and grants no provider authority. The first application version is intraday-only and may hold exactly one of TQQQ, SQQQ or FLAT. QQQ is the primary direction reference. V1 uses completed 5-minute bars, session VWAP, EMA(20), EMA(50) and RSI(14), requires two consecutive same-direction completed bars before an entry, forbids same-cycle flips, and forces the application flat beginning five minutes before the official regular-session close.

The hard stop-loss invariant is source-owned at 3.00% below the reconciled average entry fill and may never be widened. A broker-resident full-position stop-market order is the preferred live protection; software logic independently treats a stop breach as mandatory EXIT. Live promotion is blocked when exact full-position stop protection cannot be proven. Whole-share entry sizing uses a fresh price, cash, unleveraged buying power and existing risk controls while retaining the <=$10 acquisition ceiling. A quantity-denominated market order has no capped fill price and does not guarantee a <=$10 fill. Robinhood's stop execution price is also not guaranteed, so the stop is an exit/protection invariant rather than a guaranteed maximum loss.

Architecture 148 adopts the simple application-loop shape reviewed in `siropkin/robinhood-ai-trading-bot@1a778749cfbe92c7ab9444b12e3cc73587533ade` while retaining this repository's stronger MCP OAuth/session, deterministic risk, durable intent, `ref_id`, UNKNOWN/no-retry reconciliation, source/state continuity, XNYS calendar, research/backtest, GUI and certification components. Direct Robinhood username/password login, `robin_stocks`, generic write retry and prompt-only risk constraints are explicitly not adopted.

Architecture 148-A is SOURCE/CERTIFICATION ACCEPTED and FAST-FORWARD INTEGRATED at HEAD `df48cdd40bcd18f2bfdc65dda201cfe2b6f199bd` / tree `2e139bdd886ee6ce8f92da57cc11ea38f341114f`, direct parent `ec0f33b7c15521c1901d749d5a933564360448c7`. Feature mapped FULL run `44411012023`, attempt 1, is terminal SUCCESS with source-static, active-tests, all seven canonical FULL lanes and source-gates green. Develop run `44423510835`, attempt 1, is terminal SUCCESS with `DEVELOP_CERTIFICATION_REUSE=True`, reason `exact_feature_certification`, `IDENTITY_STABLE=True`, and no duplicate FULL.

Independent exact-source review accepted the effect-free `live_runtime` skeleton, its completed-bar QQQ regime classifier, XNYS entry/forced-flat policy, 3% hard-stop invariant, deterministic intent/`ref_id`, exact review/admission binding, UNKNOWN/no-retry reconciliation and protective-stop lifecycle model. No real Robinhood/OAuth/browser/Alpaca/review/place/cancel or production-state preparation occurred. Two live-promotion blockers remain intentionally explicit rather than bypassed: current MCP stop-market protection is whole-share constrained relative to the retained <=$10 tiny-live authority, and approval-originated orders can require provider approval-ID linkage instead of the original `ref_id`.

`ARCH148_A_CONNECTOR_INTEGRATION_MECHANISM_DEVIATION` records that ChatGPT performed the accepted strict-descendant integration with a non-force expected-old-SHA GitHub ref fast-forward because this review turn was constrained to the GitHub connector, rather than the repository-preferred admitted local `git merge --ff-only` plus ordinary push. The resulting remote history is still the exact accepted one-parent SHA/tree and develop certification reuse passed; this mechanism is not promoted as the normal integration procedure.

Architecture 148-B1 is SOURCE/CERTIFICATION ACCEPTED and FAST-FORWARD INTEGRATED at HEAD `68b9526f022458cbcdd4f25ff268e0de7c56e562` / tree `85e4830e71cb3b0ab5e85c5da9131f90f7ce575b`. The initial B1 source commit `70b0a8de5cb3b2cf4fb826352b6ada3650c57614` and mapped run `44432367772` remain preserved; exact-source review rejected that source for the historical-session schedule, entry-bar stop simulation and schedule-provenance binding defects. Corrective C1 `68b9526f022458cbcdd4f25ff268e0de7c56e562` closed those defects and mapped feature FULL run `44438409583`, attempt 1, is terminal SUCCESS. Develop run `44465681331`, attempt 1, is terminal SUCCESS with `DEVELOP_CERTIFICATION_REUSE=True`, reason `exact_feature_certification`, `IDENTITY_STABLE=True`, and no duplicate FULL lanes.

The accepted B1 OPEN contract is completed 5-minute QQQ/TQQQ/SQQQ research data over `[2016-01-01, 2024-01-01)` UTC with `adjustment=all`, SIP, USD and price basis `ALPACA_ALL_ADJUSTED_INTRADAY_PRICE_V1`. Architecture 148 owns the separately committed intraday schedule identity `4fe981d0-34ef-57be-a7d1-ffd017460bf5` / SHA-256 `a33be70499cdafbfa21f45a04c854ab834425807b6c0314814b7442749aa2bad`. The simulator preserves completed-bar no-lookahead entry, conservative immediate entry-bar hard-stop handling, shared regime-exit semantics and deterministic fake-only controls. No real provider, credential, Robinhood, broker, production-state or `FINAL_HOLDOUT` effect occurred during B1.

The earlier B2-B attempt remains CONSUMED / BLOCKED / PAGE_LIMIT_REACHED / NO
RETRY. The later `bb1a...` acquisition remains CONSUMED / BLOCKED /
`QUALIFICATION_BAR_COUNT_MISMATCH` / NO RETRY under the original dense B1
contract. B2-A-C1 remains accepted/integrated at
`0ebeaef7ea8ee83677d775fe66d037efa76c8cf1` /
`e16fe3aeec6a862c0d7ad7dd35e4171c1d3385e7`. Its immutable raw observations
are independently accepted through the sparse offline requalification evidence
recorded above; no provider retry is authorized. The accepted churn study uses
that sparse source and baseline as fixed inputs and preserves the independently
accepted OPEN evidence/hash recorded above. All four tested variants remain
economically rejected and `FINAL_HOLDOUT` remains sealed.
Q1 remains CONSUMED / BLOCKED / NO AUTOMATIC RETRY; Q63 remains NOT RUN and
`FINAL_HOLDOUT` remains SEALED.

L43-Q1 source/certification is independently ACCEPTED and FAST-FORWARD INTEGRATED at HEAD `05f4c4700f82c3d40c83f474c3cf614573d48091` / tree `70aec1c51e63705a68d6710cc3448ac994227e46`. Feature mapped FULL run `44260469616`, attempt 1, is terminal SUCCESS with source-static, active-tests, source-gates and all seven canonical FULL lanes passing. Develop run `44264566809`, attempt 1, is terminal SUCCESS with exact feature-certification reuse; active/FULL/certification jobs were skipped on develop, so no duplicate FULL ran. Local feature/develop reconciliation later reached the same exact clean HEAD/tree.

The first separately reviewed real Q1 protected read-only preflight is CONSUMED / BLOCKED / NO AUTOMATIC RETRY. Evidence is `F:\\AI\\temp\\ai-trading-bot-checkpoints\\arch147-l43-qualification-preflight\\preflight-20261118T091033.372793Z\\report.json`. Source admission passed before and after on the exact accepted HEAD/tree with `IDENTITY_STABLE=True`; the qualification result was `BLOCKED / QUALIFICATION_INDETERMINATE`. It bound the accepted source plus Q62 config/binding/journal digests, but no L43 durable-state snapshot or fresh pre-effect/provider facts were captured. Review, placement, cancellation, broker mutation, L43 durable-state mutation and Q62 journal mutation counters were all zero. Provider-read/credential counters are `null`, meaning unknown rather than zero; the result does not prove any provider call occurred.

RHC4-C2 is independently SOURCE/CERTIFICATION ACCEPTED and FAST-FORWARD INTEGRATED at HEAD `4f560a74b04ecba85c7b312364a9e4e7b30e57b6` / tree `b422ef66d88b184bdbe12788546e6b2ffd083846`. Feature mapped FULL run `44217082229`, attempt 1, is terminal SUCCESS with source-static, active-tests, source-gates and all seven canonical FULL lanes passing. Develop run `44236195177`, attempt 1, is terminal SUCCESS with `DEVELOP_CERTIFICATION_REUSE=True`, reason `exact_feature_certification`, and `IDENTITY_STABLE=True`; active tests and FULL were skipped on develop, so `DEVELOP_DUPLICATE_FULL=NO`.

The accepted RHC4 runtime composes the canonical Q62/RHC3 read authority, RHC3P repeatable settlement, durable L43 state owner, current Robinhood transport, Alpaca runtime signal and the L43 effect operator behind one explicit restricted-live application path. Production exact-plan authority remains closed by default. GUI Start/Stop controls lifecycle only. Stop is serialized with the one-way review/placement boundary: a Stop that wins first prevents a new durable/provider transition; once the effect path wins and durably crosses the accepted boundary, factual completion/classification may finish. A bound pending ENTRY or SELL settles through the accepted RHC3P factual-read path before a new effect is considered. Import, construction and help remain effect-free.

The first RHC4 publication `2f4f50a1df44c261d172f55bc540b635d637cbd9` / tree `558e2f8c1f930d3f15810dea3f01a92ca20fdc24` and mapped run `44181143712` remain preserved; exact-source review rejected that source for `RHC4_STOP_EFFECT_BOUNDARY_RACE` and private-helper coupling. C1 `f3f44e00ec17279ea74445df2b7a680875745f7b` / tree `8dac42fa7039bde8fdb6f6bdd63eeaf432cb049a` and its terminal-red run `44192574584` remain preserved as `PREPUBLICATION_COVERAGE_DEFECT`. C2 corrected route-owned prepublication coverage and stale current seams. Its first clean admission is preserved as `PREPUBLICATION_ADMISSION_PORTABILITY_DEFECT`; the final admission report `F:\\AI\\temp\\ai-trading-bot-checkpoints\\arch132-r3n-prepublication-admission\\source-gate-20261118T013037.569843Z\\report.json` recorded FEATURE PASS, PROSPECTIVE_DEVELOP PASS, `IDENTITY_STABLE=True`, `2692 passed, 1 skipped`, Ruff PASS and diff PASS.

Two workflow deviations are preserved without rewriting published history:

- `RHC4_C2_PREPUBLICATION_ATOMICITY_DEVIATION`: one logical C2 correction was published as two previously unpublished commits, substantive `7dfd693b6588f9b3bde24efbe04ba803d08e502b` followed by final portability correction `4f560a74b04ecba85c7b312364a9e4e7b30e57b6`, in one push rather than one terminal atomic candidate. Both commits are now published, exact-reviewed and certified; do not amend or rewrite them.
- `RHC4_C2_TRANSITION_WORKFLOW_REGRESSION`: the first ChatGPT integration command falsely treated the empty stdout of `git diff --quiet` as Boolean state and stopped a clean worktree before integration. The surrounding transition also drifted from the documented procedure by relying on a remembered worktree path instead of rediscovering/re-proving it in the guarded block, omitting untracked-state proof in the first guard, using native fetch/push under `$ErrorActionPreference='Stop'` instead of the reviewed stderr-safe pattern, parsing some native output before first classifying `$LASTEXITCODE`, omitting canonical-origin proof and final develop cleanliness proof, and generating an unnecessarily large PowerShell block. The subsequent read-only diagnostic proved branch/HEAD/tree/upstream/cleanliness exactly before the corrected fast-forward. No source defect, provider effect or partial integration occurred.
- The same transition regression also included process mistakes after integration: a tiny docs closeout was incorrectly delegated instead of handled ChatGPT-direct, automatic continuation was not immediately followed, the already-determined design-only L43-Q1 freeze was initially split from the closeout instead of batched into the same docs-only publication, and stale current Q62 summary rows were not caught on the first closeout review. The existing workflow already contains the correct rules; this closeout follows them rather than changing them.

The first ChatGPT-direct closeout publication `bc5861c53252f870cfb97d7c6f81838d99147347` / tree `e14a6a3a74b0256150abdc5941ad50751a060333` produced docs-only run `44239165344`, attempt 1, terminal FAILURE because the two new L43-Q1 docs contained one extra blank line at EOF. This is `RHC4_C2_CLOSEOUT_C1_DOCS_HYGIENE_DEFECT`: a prepublication hygiene omission in the ChatGPT-direct path, not a source/route/protected-effect failure. The failed run is preserved and is not rerun unchanged.

Q62 is not pending. The accepted tiny-live source was integrated at `f709ec7cc6b610c76e57b9bba7e9484f91897a4f` / tree `369c1e14f201541864c61cb66d718e8efd163940`, and its later protected read-only observation was consumed successfully as `READY_FOR_L43_PROTOTYPE_READ_ONLY / Q62_READ_ONLY_PREREQUISITES_PROVEN`. That result grants no live readiness or trade authority and is `CONSUMED / NO AUTOMATIC RETRY`. RHC2 remains `CONSUMED / PASS / NO RETRY`; RHC3 retained order-scope evidence remains immutable; RHC3P and RHC4-C2 are accepted/integrated. L43 protected effects remain NOT RUN / NOT AUTHORIZED. Q63 remains NOT RUN. `FINAL_HOLDOUT` remains SEALED.

## Current Q1 checkpoint and next boundary

`ARCH147-L43-Q1_QUALIFICATION_PREFLIGHT_SOURCE` is accepted/integrated at `05f4c4700f82c3d40c83f474c3cf614573d48091` / `70aec1c51e63705a68d6710cc3448ac994227e46`. Its first protected read-only observation is consumed as `BLOCKED / QUALIFICATION_INDETERMINATE / NO AUTOMATIC RETRY`; do not rerun it.

The evidence proves the canonical composition and source identity were obtained, but the qualification did not bind an L43 durable-state snapshot. Source inspection shows the production snapshot reader opens only the fixed pre-provisioned `F:\AI\arch147-l43-live-state-v1\durable-state.jsonl` state plus its lock and never initializes it. No production L43 state-provisioning command currently exists; state creation appears only in fake/test fixtures. Because the sanitized Q1 result intentionally suppresses the underlying exception, it does not prove whether the host failure was a missing journal, missing lock, ownership/identity problem or another `L43StateUnavailable` case.

That former standalone state-provisioning successor is superseded as the immediate milestone by Architecture 148. Any L43 state code reused by the new application must be provisioned or migrated as part of 148's complete runtime dependency closure. The consumed Q1 result is preserved and is not rerun. L43/Architecture-148 order effects remain NOT RUN / NOT AUTHORIZED; Q63 remains NOT RUN; `FINAL_HOLDOUT` remains SEALED.

## L41R1, L41R2, and L41R3 historical observations

L41R1 is recorded exactly as
`L41R1_REAL_OBSERVATION=CONSUMED_BLOCKED_NO_RETRY`. Its preserved evidence is
`F:\\AI\\temp\\arch147-l41r1-schema-observation-f5b81e5f60dc40c280f53007d1db2b52\\evidence.json`,
SHA-256
`2b62f54076fdfd34aa3eb799ed563701f8eadafe8877b25590f88fe72147160f`,
length `1130` bytes. It recorded source admission PASS, one OAuth scope-entry
attempt, one MCP session-open attempt, zero `tools/list` attempts, empty
schemas, reason `L41R1_MCP_SESSION_OPEN_FAILED`, and zero MCP tool, account,
tradability, position, order, portfolio, quote, review, placement, cancellation
and other-tool attempts.

The exact source-contract cause was
`_create_windows_oauth_factory()` installing `_forbid_interactive_oauth`; the
MCP OAuth SDK required an authorization-code flow and invoked that blocker. The
classification is `L41R1_INTERACTIVE_OAUTH_FORBIDDEN`, not a generic browser or
environment failure. The attempt also exposed an upstream OAuth/MCP traceback
output defect: sanitized evidence did not prevent provider/OAuth traceback text
from reaching the terminal.

`L41R2_INTERACTIVE_SCHEMA_DISCOVERY` is a separately named additive successor
with evidence schema `arch147-l41r2-interactive-interface-observation/v1`. It
retains the corrected schema semantics, permits one reviewed interactive OAuth
authorization when persisted state is insufficient, suppresses upstream
provider/OAuth output, invokes only bounded `tools/list`, and records no raw
URLs, callback values, tokens or provider text. Credential reads and writes are
SDK-managed and individually uncounted (`null`/`null`). A successful result is
`CAPTURED_FOR_REVIEW` only; it grants no live readiness, broker authority, Q62
acceptance or order authority. At that historical checkpoint, Q62 was NOT RUN
and blocked pending L41R3 classification.

The L41R2 observation is CONSUMED / BLOCKED / NO RETRY. Its preserved evidence
is
`F:\\AI\\temp\\arch147-l41r2-schema-observation-9a504f5e26b9414998cea287ee13936a\\evidence.json`,
SHA-256
`66C3E5C32A0FD575490B3219AEA7DE2ECCEE65C4E5FDEFF6EB339B9B963FA751`, length
`1386` bytes. It records `L41R2_SCHEMA_MALFORMED`, source HEAD/tree
`d421562703d6bae92b14afdcc1b3defcc595dbc8` /
`b0ca242360b1cfe17222c4b56e95198219eee4be`, and FEATURE plus
PROSPECTIVE_DEVELOP admission PASS. It records one OAuth scope-entry attempt,
one MCP session-open attempt, one browser launch, and one `tools/list` attempt.
MCP tool invocation, account, tradability, positions, orders, portfolio,
quotes, review, placement, cancellation, and other-tool attempt counters are
all zero. Native credential read/write counts are both `null` with accounting
`SDK_MANAGED_NOT_INDIVIDUALLY_COUNTED`; automatic retry is FORBIDDEN.

The source extracts `inputSchema`, while MCP SDK v2 Tool objects expose the
Python attribute `input_schema` and retain `inputSchema` on the wire. The
L41R2 fake object fixture used the older camelCase attribute and did not cover
the SDK object model. This is a source/client-model comparison; the consumed
evidence itself does not identify a raw provider object type.

L41R3 is the separately named additive successor with evidence schema
`arch147-l41r3-mcp-v2-interface-observation/v1`. It normalizes only tool name,
description, input schema, and pagination cursor before passing them through
the existing fail-closed sanitized schema parser. It accepts MCP-v2
`input_schema`, wire/mapping `inputSchema`, and the intentionally retained
legacy object attribute `inputSchema`. It preserves one-shot OAuth/session and
browser limits, bounded `tools/list`, zero tool invocations, output
suppression, truthful SDK-managed credential accounting, and no-retry
semantics. `CAPTURED_FOR_REVIEW` grants no Q62 readiness, broker/order or
numeric-rule authority, live eligibility, or `FINAL_HOLDOUT` authority. At the
L41R2 source-acceptance checkpoint, the L41R3 observation had not yet been run;
its later consumed result followed that checkpoint.

The first unpublished L41R2 prepublication admission is preserved at
`F:\\AI\\temp\\arch147-l41r2-source-admission-2804bb15b8ec49eab4f0ac8ac0fe0a0f` and is classified
`PREPUBLICATION_ADMISSION_TOPOLOGY_DEFECT` / `FULL_LANE_DUPLICATE_BASENAME`.
Adding the interactive L41R2 test enlarged the deterministic FULL inventory and
exposed `tests/portfolio/test_models.py` and
`tests/rebalancing/test_models.py` together in broad-5 under the current
top-level pytest import topology. The required invariant observed `40 != 39`
unique basenames. No authority failure occurred, `IDENTITY_STABLE=True`, and
`PROTECTED_EFFECTS=0`; this was not a product-source failure, published red
source, coverage defect, or GitHub CI failure. That first admission remains a
preserved failure. A later fresh admission passed, and the corrected candidate
was published and independently accepted at
`235118f70b7c7039055e9fea45ccf27df46671a0` / tree
`972004101036afe52642ed93c38fed21ea479956`. Mapped FULL run `42358983502`,
attempt 1, was terminal SUCCESS. The real
`L41R2_INTERACTIVE_SCHEMA_DISCOVERY` was later consumed as BLOCKED / NO RETRY;
see the exact evidence record above. At that source-acceptance checkpoint,
L41R3 was its additive successor and had not yet been run against Robinhood;
the later L41R3 observation followed that source-acceptance checkpoint.

## L40 accepted/integrated baseline

L40 is ACCEPTED / INTEGRATED at
`14e1b628c0c51c27b23deabee56eb91859818529` / tree
`48b588cbb37818b0d1edfcbb895cfb715a2bf2d3`. Feature mapped FULL
`41995282653`, attempt 1, was SUCCESS. Develop gate `41997418576`, attempt 1,
was SUCCESS and reused the exact feature certification without duplicate FULL.

The accepted [L40 contract](architecture/147-restricted-live-contract.md)
freezes effect-disabled exact ownership, nonresetting <=$10 requested
new-acquisition budget, truthful reducing-exit notional/fill semantics,
partial-fill ownership, residual preservation, identity binding and
UNKNOWN/no-retry behavior. It grants no provider/order authority and does not
authenticate caller-supplied evidence references.

At L40 closeout, the remaining path started with the L41 read-only Robinhood
fractional-exit capability observer, followed by durable ownership/budget,
runtime signal, application, readiness/recovery, and live qualification work.
That L40 plan is historical; the current source-preparation state and next step
are recorded above. `FINAL_HOLDOUT` remains sealed.

Accepted/integrated D34 source:
`b86defebf9ccbf1efb91397de8f2e66db24a6665` / tree
`9fa2360dfe7afdd902fd539e94f888063439785d`. Feature mapped FULL
`41969407894`, attempt 1, and develop source-gate `41973853073`, attempt 1,
succeeded; develop reused the exact feature certification. D34's accepted
source descends from the integrated D33 source
`fad65c9f4eab5bc1de4e154fdf0f59e397bc943a` / tree
`beab205abcc045fad38625ff73bb48affea9a0e9` through the preserved first D34
publication `9981bf47072d35381a2e5b6f187c9497e9dbed5a`.

D30 is ACCEPTED with dataset semantic ID
`d5aa8ed7-b5cd-53a3-8671-5370f976e8e3`, dataset SHA-256
`ebe1839d510db0f24f58f9ebe02b7efb09221d4b8c06c23122f84912c3225214`, and
price basis `ALPACA_ALL_ADJUSTED_PRICE_V1`.

D31's exact research bundle is ACCEPTED: campaign
`9b2a000e-3adc-50f4-ab47-2aa90665e3c9`, bundle
`f01a39a7-0a65-55bb-9d38-608b1ce0bd21`, bundle SHA-256
`94870e0e0e10de16f7e98e7cfea2e2c84458a15e6f1d2665cd8a5dc7e404fc11`, and
selection `NONE_QUALIFIES`. The retained control is `BASE_MA35_50_V1` with
candidate ID `21158358-75be-5597-b940-5bccdda1429c`. NONE_QUALIFIES means that
neither challenger qualified; it is not a winning challenger, promotion,
profitability proof, or live eligibility.

D32 is ACCEPTED / CLOSED: strategy math parity, research-binding integrity, and
live data-basis parity all passed; the 2,516 strategy comparisons had zero
mismatches, and the accepted D34 observation used the same
`ALPACA_ALL_ADJUSTED_PRICE_V1` basis as D30/D31. The former
`DATA_BASIS_MISMATCH` blocker is closed. Alpaca all-adjusted SIP/USD signal data
and Robinhood broker/account/execution/custody remain separate providers with
no fallback.

D33's real read-only attempt is CONSUMED / BLOCKED / NO RETRY. Preserved
evidence: `F:\\AI\\temp\\arch147-d33-alpaca-observation-576b4b5c8f7b41548df7b822c44c74de\\evidence.json`,
SHA-256 `b767727712e4634950be8a6ba8f43522910d037987824ad33cb7c20c8eab95ec`,
1,999 bytes; observation `2026-11-04T23:59:08.218729Z`; credentials `1`;
provider requests `1`; selected sessions `60`; all prohibited-effect counters
are zero. D33 discarded the safe failure subtype, so the exact provider
rejection subtype is unavailable. Its request end exceeded observation through
end-of-calendar-day semantics; that is a source defect, not a proven provider
rejection cause.

The first D34 publication is preserved at
`9981bf47072d35381a2e5b6f187c9497e9dbed5a` / tree
`a8d2b4fb4a40039b74768b44fd0198dc87bc55f3`; mapped run `41950572892`, attempt
1, was terminal SUCCESS, but exact-source review rejected it before develop
integration. The review found incomplete blocked-result attempt-count
invariants and an operator-level escaped-failure fallback that could fabricate
zero credential/provider counts. No D34 real provider observation occurred.

D34 is now ACCEPTED, INTEGRATED, and CONSUMED SUCCESSFULLY. The accepted
read-only observation is recorded at
`F:\\AI\\temp\\arch147-d34-alpaca-observation-84d32fb2af5045e7a661a77259b690fb\\evidence.json`,
2800 bytes, SHA-256
`7c6f2d391cbb3141405e3252efcfcd94db18b8e81083d947d778310bfe49464b`,
observation timestamp `2026-11-05T05:28:41.664723Z`. It consumed exactly one
credential read and one provider call, with no retry. The one SPY daily request
ended at the exact published XNYS regular close
`2026-11-04T21:00:00.000000Z`; response-body SHA-256 is
`296c9e89dd2f48d47b1ca3b071411d6e8509ca769fc92e433be19696bbf68c94`, and the
`CompletedSignalInputs` digest is
`8b6d4f88012da820890cb5070de975c1d02504aeb432939a2e954d9bf9dfecb0`.
Production, broker, runtime-binding, campaign, paper, live, and
`FINAL_HOLDOUT` counters remained zero. The observation validates the signal
input basis only; it does not authorize an order or grant live eligibility.

## Product and protected boundaries

The product remains a private single-user Windows desktop application with
explicit Start/Stop and manual stopped-state updates. Credentials and durable
state remain outside disposable source files. Live trading is disabled; no real
order is authorized. Readiness labels are not granted by source publication,
source admission, or provider-data parity alone.

Historical P6, P5A/P5B, and earlier architecture evidence remains available in
its owning documents. The current handoff and Architecture 147 validation
ledger record the bounded continuation identity and acceptance state.
