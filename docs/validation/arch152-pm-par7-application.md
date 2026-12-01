# Architecture 152 PM-PAR7 A149 Application Validation

## Scope

This checkpoint adds an explicitly selected A149 synthetic desktop composition
to the existing Portfolio Manager. The default `build_synthetic_service()` and
the default PM1 campaign demo remain in place for existing consumers. The A149
composition reuses the frozen Architecture 149 replay, its research-only
adapter, the existing application service, durable store, worker lifecycle,
observation models, and Qt dashboard.

A149 targets and hypothetical rebalance steps are stored in the dedicated
`Arch149PreviewDisplay`. They do not become normal `Recommendation` records,
`OrderPlan` legs, provider requests, or broker reconciliation. The app labels
the strategy `EXPLORATORY_CANDIDATE_ONLY`, evidence `UNADMITTED`, and authority
`RESEARCH_SIGNAL_ONLY_NO_ORDER_AUTHORITY`. Only generated in-memory prices are
used for the demo. No provider, OAuth, credential, order, live, or scheduler
effects are available.

## Synthetic application behavior

The `hold`, `switch`, and `cash` scenarios use the original A149 replay and
adapter over an all-eight-symbol synthetic dataset on the frozen session
calendar. The demo selects the latest completed target that has an in-range
next qualified session. No ranking or target policy is copied into Portfolio
Manager code. Missing inputs, stale inputs, mismatched account binding, and
unresolved order coverage stop before hypothetical legs are produced.

When a switch is shown, the diagnostic lists the completed SELL before the
possible BUY. Each leg shows the raw next-session OPEN separately from its
slippage-adjusted estimated fill, frozen BASE or STRESS commission, cost case,
and rationale. Whole-share BUY sizing applies frozen 95% `ALLOCATION` to cash
after estimated SELL costs, then subtracts the BUY commission and divides by
the estimated BUY fill price. A SELL remains visible when the resulting BUY
rounds to zero. CASH transitions show sells only. An unchanged target shows no
leg.

The existing PM risk policy currently allows a 25% maximum single-position
weight and 75% total exposure, below A149's frozen 95% target. ETF entry legs
are therefore displayed as risk-blocked diagnostics and never as actionable
PM recommendations. The UI separately displays input status, account value,
positions, ranked scores, target allocation, data checks, risk reasons, account
and order uncertainty, synthetic reconciliation status, and durable A149
history. Retained historical report facts are labeled exploratory; no
confirmation or benchmark outperformance claim is made.

## A5 input boundary

The frozen 2024–2026 confirmation range remains `[2024-01-01, 2027-01-01)` and
requires complete calendar years 2024, 2025, and 2026. The exact accepted
pre-2024 A147 dataset required by that contract remains unavailable:

- Dataset: `d5aa8ed7-b5cd-53a3-8671-5370f976e8e3`
- SHA-256: `ebe1839d510db0f24f58f9ebe02b7efb09221d4b8c06c23122f84912c3225214`

No confirmation data was opened, replayed, or replaced. No broad historical
inventory was repeated. There is no source-owned A5 input-admission gap that
can be safely closed without the authenticated historical source. The next
research decision is to recover that exact input and custody or separately
qualify a replacement source and freeze its new confirmation contract before
opening any confirmation data. Benchmark availability is not a GUI blocker.

## Owner-local launch

Use the existing canonical interpreter with a new, absolute state directory
under `F:\AI\temp`. The state directory is separate from PM1's default durable
state and may be reused for a restart of this demo. Run this command after the
reviewed combined candidate has been incorporated into the persistent Portfolio
Manager worktree:

```powershell
$stateRoot = Join-Path 'F:\AI\temp' ('pm-par7-a149-demo-' + [guid]::NewGuid().ToString('N'))
& 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe' -B 'F:\AI\worktrees\ai-trading-bot-portfolio-manager-current\src\trading_bot\portfolio_manager\application.py' --demo a149 --a149-scenario switch --a149-cost-case base --state-root $stateRoot
```

The process opens the existing desktop and runs local workers only after the
owner presses Start. Close the window to stop and reconcile those workers.
The A149 state-root validator resolves the requested path and accepts only a
child of `F:\AI\temp`; it rejects PM1 and other runtime roots.

## Focused verification

The focused checkpoint covers A149 adapter and target composition, unchanged,
switch, CASH, missing, stale, mismatched-account, unresolved-order, cost-aware
whole-share boundaries, PM risk blocking, default PM1 composition, durable
history, the Qt dashboard, and actual `application.main()` startup and shutdown.
The GUI test saves an offscreen dashboard screenshot under its fresh pytest
temporary evidence root. The actual entrypoint test verified Start, rendered
ranked signals and hypothetical legs, checked the disarmed reconciliation
summary, stopped workers and waited for shutdown. The same test set restarted
workers and constructed a new service against the same fresh state directory to
verify durable A149 history recovery.

Final focused run: 56 passed. Whole-repository Ruff lint, Ruff format check,
and `git diff --check` also passed. The app import probe resolved
`application.py`, `application_service.py`, `window.py`, and `arch149_demo.py`
inside the implementation worktree.

```powershell
$guid = [guid]::NewGuid().ToString('N')
$base = Join-Path 'F:\AI\temp' ('pm-par7-app-pytest-' + $guid)
& 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe' -B -m pytest -q -p no:cacheprovider --basetemp $base tests/portfolio_manager/test_arch149_adapter.py tests/portfolio_manager/test_application_service.py tests/portfolio_manager/test_vertical_slice.py tests/portfolio_manager/test_window.py tests/portfolio_manager/test_campaign_simulation.py
```
