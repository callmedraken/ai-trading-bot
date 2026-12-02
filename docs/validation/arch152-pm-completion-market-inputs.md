# PM-COMPLETION B — A149 market-input source contract

Status: **SOURCE-ONLY SYNTHETIC INTERFACES; NO REAL INPUT IS QUALIFIED OR
ADMITTED.**

## Purpose and ownership

This checkpoint adds immutable PM input shapes for the existing A147 warmup,
the frozen A149 confirmation interval, and one-date operational input fixtures.
It reuses the ordered eight-ETF universe and the accepted XNYS session
authority. Operational session-shaped fixtures keep the two PM historical
price bases separate (`adjustment=all` for signal; `adjustment=raw` for
execution). It does not change the A149
evaluator, its fixed strategy, the existing `MultiAssetDataset` contract, or
the PM-PAR6 request and custody contracts.

`portfolio_manager.arch149_market_inputs` exports `MarketInputPanel`,
`MarketInputBinding`, and the following source-only constructors:

- `bind_a147_warmup(dataset)` accepts the existing A147-shaped
  `MultiAssetDataset` without changing its identity or fixed 2016–2023
  provenance. The result returns that same dataset for A to validate under
  A's independent frozen binding.
- `bind_synthetic_confirmation(signal_panel)` accepts exactly one complete
  2024–2025 XNYS panel on the frozen `adjustment=all` basis. This preserves
  A149's accepted adjusted-price execution convention and adds no raw-panel
  prerequisite to confirmation. The type supplies no A149 evaluator import
  or execution authority. A continues to own its own immutable confirmation
  input type and route.
- `bind_synthetic_session_shape(signal_panel, execution_panel)` binds one
  common XNYS date across both panels. Its purpose is explicitly
  `SESSION_SHAPED_SYNTHETIC`: it proves only that the values have one-session
  shape. It does not prove the session has completed, the provider published
  it, the current as-of is after the close, or that an early close was handled.
  D must require its own typed source/session-completion witness before using
  any input as current operational data.

All bindings set `qualification` to the non-overridable `SYNTHETIC_ONLY` enum
and report `real_source_eligible=False`. Constructors accept no `qualified`
boolean, rights string, source-version string, or caller-provided content hash
that could elevate authority. Panel and input identities are derived from
versioned structured role, basis, session, and data content. The separate
`custody_identity` commits to canonical content SHA-256 and byte length; it is
a deterministic synthetic fixture binding, **not** a source-issued custody
receipt or proof of rights.

No provider transport is called and no credentials, local datasets, response
files, or confirmation outcomes are read. PM-PAR6's
`HistoricalResearchManifest` remains restricted to its existing
`SYNTHETIC_ONLY`, `OPEN_UNQUALIFIED`, unspecified-retention, no-corporate-actions
semantics. The existing manifest does not become an A147 source credential or
an authenticated receipt through this adapter.

## Historical input decision

The immutable warmup required by the A149 contract remains dataset
`d5aa8ed7-b5cd-53a3-8671-5370f976e8e3` with SHA-256
`ebe1839d510db0f24f58f9ebe02b7efb09221d4b8c06c23122f84912c3225214`. Reviewed
current documentation does not supply an admitted exact artifact/custody
packet. The manifestless candidate remains quarantined and was not opened.
No source, fixture, or generated content in this checkpoint claims to
reconstruct that identity.

Until exact authenticated evidence is available, a replacement requires a
separately reviewed pre-data protocol binding the lawful source and permitted
use/retention to the exact universe, all qualified sessions, price adjustment
semantics, source correction/vintage limitations, corporate-action treatment,
and immutable content/custody identities. No substitute history may be
silently assigned the old A147 identity. Warmup remains signal history only;
it cannot contribute confirmation performance.

The frozen confirmation window is `[2024-01-01, 2026-01-01)`, requiring all
qualified 2024 and 2025 XNYS sessions. No 2026 confirmation data is admitted or
looked up. Real confirmation data remains unopened pending its separate source
and custody review. The synthetic panels in focused tests are generated in
memory and are not historical observations.

## Rights, action, and benchmark gates

Before any actual data use, documentary evidence must establish the exact
Alpaca product and SIP entitlement, rights for the intended internal research
and reporting, local retention, provider/version/correction scope, and a
source-authenticated manifest bound to retained content or permitted content
digests. Existing PAR6 code is only a strict fake-transport composition seam;
it has no PM acquisition CLI. Its bounded dual-basis design is eight symbols
× two bases, one page per symbol/basis (16 requests maximum), with no retry,
pagination, fallback, or date widening. That bound describes the existing
PAR6 acquisition design only; it is not an added confirmation request rule.
This checkpoint authorizes none of those requests.

`adjustment=all` is a provider-adjusted price view, not a gross total-return
series or proof of executable fills. Any raw-price operational NAV that
accounts for distributions needs complete, separately reviewed corporate-
action custody for all eight symbols. No such action manifest is admitted.
The canonical comparison remains official `SPTR (USD)` gross total return
with its own entitlement, rights, date coverage, version/correction, and
custody qualification. SPTR is not a synthetic GUI prerequisite, and no SPY
proxy is promoted to canonical benchmark status.

This source result grants no provider, account, brokerage, replay, order, or
trading authority. Actual acquisition and replay remain distinct later
checkpoints after independent source review and lawful input admission.

## Focused verification

`tests/portfolio_manager/test_arch149_market_inputs.py` covers the synthetic
warmup wrapper, exact 2024–2025 coverage, rejection of missing or 2026 rows,
one-session shape without completion authority, basis/universe checks, and
content-bound synthetic custody identities. The focused PM gate also ran the
existing historical-research and custody suites:

```text
24 passed
```

The exact command was:

```powershell
F:\AI\ai-trading-bot\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider `
  --basetemp='F:\AI\worktrees\pm-completion-b-market-inputs-evidence-20261202-05\pytest' `
  tests/portfolio_manager/test_arch149_market_inputs.py `
  tests/portfolio_manager/test_historical_research.py `
  tests/portfolio_manager/test_historical_research_custody.py
```

Ruff 0.17.3 check and format-check passed on the two B Python files. The
focused test run used external evidence root
`F:\AI\worktrees\pm-completion-b-market-inputs-evidence-20261202-05`.
Verification used fake in-memory fixtures only; it made no provider call and
did not open real input files.
