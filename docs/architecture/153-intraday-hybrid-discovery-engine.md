# Architecture 153 — Intraday Hybrid Universe & Two-Stage Discovery Engine

Status: **PHASE 1 FOUNDATION (SOURCE-ONLY; ZERO PROVIDER/BROKER CALLS; 2024+ SEALED; BOT 1 PORTFOLIO MANAGER UNTOUCHED)**.

## 1. Purpose and empirical motivation

Architecture 153 is the clean successor to terminated intraday campaigns
Architecture 148, Architecture 150 (G1: 0/24 validation survivors), and
Architecture 151 (E4: 0/32 walk-forward survivors under STRESS). Arch 148,
Arch 150, and Arch 151 remain immutable negative evidence and are never mutated
or rerun.

Architecture 151 E4 demonstrated that while 24/32 SPY/QQQ slots had positive
zero-cost returns, 0/32 survived 10 bps round-trip STRESS costs because SPY/QQQ
alone exhibit tight intraday ranges and high efficiency, and pure-Python
`Decimal` replay across 2 symbols required ~26 minutes.

Architecture 153 addresses both structural bottlenecks while preserving strict
chronological integrity and anti-overfitting discipline:

1. **28-Symbol Hybrid Liquid Universe:** Expands beyond SPY/QQQ to 12 liquid
   sector/factor ETFs and 16 pre-2016 ultra-liquid large-cap equities, with
   mandatory side-by-side **ETF-only vs. Large-Cap vs. Combined** diagnostic
   attribution.
2. **Limited-Margin Cash-Bounded Intraday Model:** Models the owner's
   limited-margin account with no day-trading limits (`LIMITED_MARGIN_NO_PDT`,
   long-only, `<= 1.0x` gross exposure, `borrow_allowed=False`,
   `short_selling_allowed=False`, instant same-day buying-power recycling, zero
   overnight carry, mandatory flat-by-close).
3. **Two-Stage Deterministic Research Engine:**
   - **Stage 1 (Fast Screening):** Vectorized / float64 multi-symbol engine
     modeling `ZERO` / `BASE` (2 bps/fill) / `STRESS` (5 bps/fill), Robinhood
     marketable-limit entry collar fillability (unfilled entries expire rather
     than chasing), conservative stop-before-target tie-breaking, daily loss
     circuit breaker, and NYSE early-close-aware EOD flattening.
   - **Stage 2 (Exact `Decimal` Parity Verifier):** Replays finalists under
     fixed-precision `Decimal` (`prec=28`) accounting independent of ambient
     context and proves exact trade-count, timestamp, and equity parity with
     Stage 1.

## 2. Frozen 28-symbol hybrid universe

- **12 Sector / Factor ETFs (`SECTOR_FACTOR_ETF`):**
  `SPY`, `QQQ`, `IWM`, `SMH`, `XLK`, `XLF`, `XLE`, `XBI`, `XLI`, `XLV`, `GLD`, `TLT`
- **16 Pre-2016 Ultra-Liquid Large-Cap Equities (`LARGE_CAP_EQUITY`):**
  `NVDA`, `TSLA`, `AMD`, `META`, `AMZN`, `MSFT`, `AAPL`, `GOOGL`, `AVGO`, `NFLX`, `JPM`, `GS`, `CRM`, `LLY`, `ORCL`, `COST`

All 28 instruments were continuously listed prior to `2016-01-01` and have tight
intraday bid-ask spreads.

## 3. Chronological firewall and prior-trial accounting

- **Development / Expanding Walk-Forward:** `[2016-01-01, 2024-01-01)` (five
  expanding folds: scored years `2019`, `2020`, `2021`, `2022`, `2023`).
- **Sealed Final Holdout:** `[2024-01-01, 2026-01-01)` — strictly unopened and
  rejected fail-closed by development loaders until candidate freeze.
- **Sealed Recent-Regime Extension:** `[2026-01-01, 2026-11-01)` — opened only
  if a frozen candidate passes the 2024–2025 holdout.
- **Cumulative Prior Intraday Trials Carried Forward:** **61** distinct prior
  hypotheses (`4` Arch 148 churn + `1` Arch 148 late opening drive + `24` Arch
  150 G1 + `32` Arch 151 E4) for honest Deflated Sharpe Ratio accounting in
  Phase 2 discovery.

## 4. Isolation from Bot 1 (Portfolio Manager)

Architecture 153 and all subsequent Bot 2 modules leave
`src/trading_bot/portfolio_manager/` untouched. Live trading for Bot 2 remains
**NO-GO** until holdout qualification, live-data shadow burn-in, and separate
owner authorization are complete.
