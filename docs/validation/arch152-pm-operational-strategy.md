# Portfolio Manager operating strategy and market inputs

## PM-EXECUTION-QUAL-Q1 configurable balanced equity/ETF universe and descriptive S&P 500 benchmark

To support a balanced portfolio targeting S&P 500 outperformance without
hardcoding the 8 A149 ETFs, `operational_market_inputs.py` and
`pm_shadow_strategy.py` now accept an explicit owner-configured universe of up
to 20 ordinary long-only US equities/ETFs (`validate_operational_universe`,
`--universe`, `--allow-custom-universe`) while preserving `OPERATIONAL_UNIVERSE`
as the default and keeping frozen `A149` (`MONTHLY_CROSS_ASSET_DEFENSIVE_ROTATION_V1`)
strictly pinned to `OPERATIONAL_UNIVERSE`:

- `compute_balanced_top3_shadow_allocation()` operates over any valid
  `OperationalDualBasisPacket` universe (`max_positions` up to
  `min(len(universe), 10)`), enforces `RiskPolicy()` per-position/exposure/cash
  bounds, and computes descriptive relative momentum vs `SPY`
  (`benchmark_momentum_score`, `selected_average_momentum`,
  `relative_momentum_vs_benchmark`) when `SPY` is present in the universe
  (never claiming official SPTR or guaranteed outperformance).

## PM-SHADOW-DESKTOP-Q1 exploratory balanced top-3 cross-asset shadow sleeve

To support a balanced multi-ETF shadow portfolio under unchanged default PM1
`RiskPolicy()` constraints (`maximum_position_weight=0.25`,
`maximum_total_exposure_weight=0.75`, `minimum_cash_reserve_weight=0.10`),
`pm_shadow_strategy.py` adds `BALANCED_TOP3_CROSS_ASSET_ROTATION_V1` strictly
separate from frozen `A149` (`MONTHLY_CROSS_ASSET_DEFENSIVE_ROTATION_V1`):

- Uses the same deterministic 12-1 month momentum ranking on admitted
  `adjustment=all` daily bars and selects up to `max_positions=3` ETFs with
  strictly positive momentum (`score > 0`), allocating `25%` per selected ETF
  (max `75%` invested, `>= 25%` cash reserve; scaling down automatically to
  `50%` / `25%` / `0%` invested when fewer than 3 ETFs have positive momentum).
- Explicitly classified `EXPLORATORY_UNCONFIRMED_SHADOW_ONLY`
  (`confirmation_report_id=None`, `confirmation_classification=UNCONFIRMED_EXPLORATORY`,
  `order_authority=False`, `live_trading_approved=False`): it never borrows
  frozen A149's `2024–2025` confirmation evidence and does not alter or retune
  any frozen A149 evaluator.
- Selectable in disarmed desktop `--mode shadow` via
  `--shadow-strategy balanced_top3` alongside `--shadow-strategy a149`.

## Actual PM-OPERATIONAL-STRATEGY-Q1 offline 2026-12-07 A149 shadow signal

Offline `compute_a149_shadow_signal()` on admitted `2026-12-07` dual-basis
packet `4af21475-9386-5fca-a866-deee12a57323` (`signal_date=2026-11-30`,
`valuation_session=2026-12-07`, bound to accepted Q2 confirmation pair
`e415b7ad-16e1-5e13-a58c-3cef6ee0ca80`) produced deterministic
`signal_identity=9d5a73e3-3707-5014-8dbf-e162105bdcac`: target **`PDBC`**
(12-1m momentum `+0.5368936`, raw `2026-12-07` close `13.16`; followed by
`EEM +0.1789474`, `QQQ +0.1700033`, `IWM +0.1601242`, `SPY +0.1442169`,
`EFA +0.1375777`, `GLD -0.0379777`, `TLT -0.0627392`). Disarmed shadow signal
only (`live_trading_approved=false`); no broker dispatch or live authority.

## PM-OPERATIONAL-STRATEGY-Q1 disarmed A149 shadow strategy admission (source-only)

`src/trading_bot/portfolio_manager/pm_shadow_strategy.py` adds a dedicated,
fail-closed disarmed shadow strategy admission and preview pipeline without
modifying `pm_operational_strategy.py` synthetic defaults or frozen A149
historical evaluators:

- `ConfirmedCandidateReference` (`q2_confirmed_a149_reference()`) binds exact
  accepted Q2 confirmation evidence (`e415b7ad-16e1-5e13-a58c-3cef6ee0ca80`,
  `CONFIRMATION_CANDIDATE_ONLY`, warmup & confirmation dataset/manifest
  SHA-256s, `live_trading_approved=False`).
- `compute_a149_shadow_signal()` reproduces the exact frozen 12-1 month
  momentum formula from `experiments/arch149_monthly_defensive_rotation.py`
  (`DECIMAL_CONTEXT`, `RANK_LOOKBACK=252`, `SIGNAL_LOOKBACK=21`,
  `bars[signal_idx - 21].close / bars[signal_idx - 252].close - 1`,
  deterministic `OPERATIONAL_UNIVERSE` tie-break, positive-score gate -> top
  ETF or `CASH`) on admitted `adjustment=all` signal bars.
- `build_a149_shadow_preview()` and `A149ShadowStrategyPipeline` pair the
  signal with `adjustment=raw` execution-valuation closes and Track A's
  `ShadowPortfolioSnapshot`, producing a `ShadowRiskPreview` and
  `ShadowStrategyLineage` compatible with `research_lineage_display(...)` with
  `order_authority=False` and `dispatch_authorized=False` enforced
  unconditionally. No live execution or broker authority is granted.

## Current research disposition — PM-HISTORICAL-Q2

The practical research route in practical_alpaca_acquisition now has actual
accepted replacement warmup and 2024–2025 confirmation evidence. Both
packets research-admitted, pair e415b7ad-16e1-5e13-a58c-3cef6ee0ca80,
CONFIRMATION_CANDIDATE_ONLY. BASE +112.06675297%, STRESS +111.32671139%,
STRESS maximum drawdown 12.9956395053%, both annual STRESS returns positive.
Descriptive SPY/QQQ comparisons exceeded; official SPTR absent. This
supersedes the historical unavailability statements below ONLY for the
separate practical research route. The original A147 pin is unchanged.
The operational strategy facade's separate input/approval contract is not
altered or satisfied by this research result. Current adjusted signal
bars, raw execution prices, operating eligibility, account and order
scope, risk and execution remain unqualified. No retuning or live-money
approval. See market-input validation and handoff for exact evidence.

The launchable research and simulation profiles use an in-memory A149 session
fixture. The accepted monthly rotation evaluator determines its target. The
account-aware PM adapter emits BUY, SELL, HOLD, CASH, or REBALANCE and binds
proposal, evaluation, research snapshot, replay target, decision batch and plan
identities. The PM position limit caps fixture sizing independently of the A149
research replay convention. The fixture's admission is local to simulation.

## A147 warmup and A149 V2

The existing immutable A147 warmup remains dataset
`d5aa8ed7-b5cd-53a3-8671-5370f976e8e3` with SHA-256
`ebe1839d510db0f24f58f9ebe02b7efb09221d4b8c06c23122f84912c3225214`.
The proposed replacement remains eight single-symbol 2016–2023 daily SIP
`adjustment=all` requests in the frozen order. `a147_warmup_replacement` binds
each exact request target to the response length and digest, parses the
in-memory responses into validated bars, and creates a deterministic
manifest once. Entitlement, internal use, retention and authenticated source
custody all require independent trust evidence. No accepted verifier or
replacement protocol is installed. A manifest records structure and custody
references. It grants no eligibility.

The PM V2 facade accepts in-memory typed inputs and delegates to the existing
frozen 2024–2025 evaluator. It retains the input pair identities, fixed BASE
and STRESS cases, boundaries, and descriptive SPY and QQQ metrics. Those
comparators use the same confirmation digest and period. Official SPTR evidence
requires independent custody and approval. A successful candidate screen
grants no operational strategy or trading authority.

Run the readiness report from the reviewed feature checkout. It reports
unavailability and the frozen requirements without opening any data.

```powershell
$pmSource = 'F:\AI\worktrees\ai-trading-bot-portfolio-manager-current'
$pmPython = 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe'
$previousPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = Join-Path $pmSource 'src'
    & $pmPython -B -m trading_bot.portfolio_manager.pm_operational_strategy
} finally {
    $env:PYTHONPATH = $previousPythonPath
}
```

Review exact warmup recovery or a separately approved pre-data replacement
with dated rights and authenticated custody first. Review and bind the distinct
confirmation and benchmark inputs before any owner-run V2 replay. Current
adjusted signal bars and raw execution pricing require their own qualification
for shadow operation. No real acquisition, replay, benchmark claim, or
FINAL_HOLDOUT access was part of this work.
