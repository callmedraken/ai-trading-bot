# Portfolio Manager operating strategy and market inputs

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
