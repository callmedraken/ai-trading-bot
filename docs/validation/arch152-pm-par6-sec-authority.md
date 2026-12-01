# Architecture 152 PM-PAR6 SEC authority comparative diagnostic

Date: 2026-11-30

## Scope and authority

This is a source-bound, fake-only diagnostic. It adds no SEC/provider,
credential, account, brokerage, AI, or production boundary. The diagnostic
imports the source-owned `evaluate_source_authority` function directly with
explicit FEATURE and PROSPECTIVE_DEVELOP checkpoint sets so the baseline and a
future clean candidate can be compared without changing production branch or
worktree requirements. It never calls
`sec_source_is_currently_admitted` for a diagnostic candidate and never calls
`observe_sec_documents_once` or the authorized real dispatcher.

The production admission contract remains unchanged: each
`_current_source_is_admitted` call creates one fresh
`SourceAuthorityEvaluationSession`, shares that session only across its
FEATURE/PROSPECTIVE pair, performs its two live reference reads, and creates
independent fresh sessions after durable request intents. No C4 cross-boundary
cache or substitution is introduced. The SEC limits remain a shared 30-second
deadline, 10-second socket cap, two GETs maximum, zero automatic retries, and a
10-second combined post-intent authority target. Real acquisition remains
NO-GO.

## Frozen schedule and source identities

The first harness attempt was invalid and is retained, not rerun or folded into
the result. Its source-replacement schedule was
`F:\AI\temp\pm-par6-sec-authority-063749b417e54f95a0e43ce9751f9c1e\schedule.json`.
The first version wrapped registered authority callbacks and caused the
identity-sensitive registry check to fail; it also used an incomplete CIK
fixture. No timing claim is drawn from those samples.

The corrected schedule was frozen before its valid samples at:

Baseline schedule:
`F:\AI\temp\pm-par6-sec-authority-e30099e55971476186d7ef53b8d2074b\schedule.json`

Candidate schedule:
`F:\AI\temp\pm-par6-sec-authority-b3dd2046bde446ec986132bafcef617f\schedule.json`

It uses the shared interpreter
`F:\AI\ai-trading-bot\.venv\Scripts\python.exe`, three sequential fresh
processes per source, baseline-first source order, and cold/warm/fake-acquisition
phases. The baseline schedule ran the clean pre-optimization source first; the
candidate schedule ran the clean committed optimization source second. The
earlier valid baseline-only schedule at
`F:\AI\temp\pm-par6-sec-authority-180de4cc7b8d486fbd5eaa39479c5b78` is retained
as corroborating evidence, not substituted for the paired source identities.
The baseline source is the clean persistent checkout at:

- root: `F:\AI\worktrees\ai-trading-bot-portfolio-manager-current`
- branch: `feature/robinhood-portfolio-manager-current`
- HEAD: `651304b156099a73593d4f5b4a11452d341aa0f1`
- tree: `fb90e2c85bbd859d9bbde71cc633d9f973ef9727`

Every worker revalidated HEAD, tree, branch, and clean porcelain before and
after its run. Git/source/registry calls and all authority stages were recorded
without exposing command output. Worker process evidence retained exit status,
timeout state, and stdout/stderr hashes and files.

The clean committed optimization candidate is:

- root: `F:\AI\worktrees\ai-trading-bot-pm-par6-sec-authority`
- branch: `codex/pm-par6-sec-authority`
- HEAD: `377bbc5a808212a41d80021db564cdb7cbd433c0`
- tree: `c3b8ebe36793dc1c605043ecf4c19ee62a326d57`

The candidate preserves the actual `codex/pm-par6-sec-authority` branch in
the schedule and uses a diagnostic-only feature-range adapter for the typed
fake plan; production `SECSourceAdmission` receives no candidate publication
range. The diagnostic records the actual candidate branch separately.

## Valid baseline observations

All three baseline samples passed both direct authority contexts and preserved
the exact source identity:

| Sample | Cold FEATURE | Cold PROSPECTIVE | Warm FEATURE | Warm PROSPECTIVE |
|---:|---:|---:|---:|---:|
| 1 | 37.158 s | 60.710 s | 0.962 s | 0.756 s |
| 2 | 36.255 s | 57.754 s | 0.731 s | 0.712 s |
| 3 | 36.027 s | 57.286 s | 1.091 s | 0.907 s |

The cold authority work is dominated by immutable Arch133/Arch134 ownership
and AST/pin validation. The session retained 96 checkpoint results and 140
exact AST-match entries; all three FEATURE callbacks were reused in the
PROSPECTIVE set. The warm pair was therefore below one second per context,
but that reuse is confined to one fresh authority boundary.

Each fake acquisition durably recorded request intent 1, then used a new
post-intent session pair. The shared deadline was consumed before provider
dispatch:

- outcome: `PROVIDER_FAILED`
- reason: `TOTAL_TIME_LIMIT_REACHED_BEFORE_PROVIDER_CALL`
- provider invocations: `0`
- request intents: `1`
- broker effects: `0`
- production mutations: `0`

The injected transport delay is reported separately from actual local wall
time; no fake GET was dispatched in these authority-bound samples. This is a
valid performance timeout and a retained NO-GO result, not a source or fixture
failure.

## Optimization and candidate observations

The measured optimization is deliberately smaller than a cross-boundary cache.
`ownership_failures` now retains both fresh reads of
`scripts/checkpoint_runner.py`, but reuses the first AST only when the second
read is byte-identical. If the second read differs, it parses that fresh text
and emits `checkpoint_runner.py changed during ownership evaluation`; the
evaluator's existing source/authority invalidation remains in force. No result
cache, ref cache, policy change, or cross-session reuse was added.

The existing session still performs the smallest safe in-boundary reuse: it
shares current failures, exact checkpoint callback results, and AST matches
across FEATURE and PROSPECTIVE_DEVELOP while invalidating on source, Git, or
authority-input drift. The remaining large cost is repeated immutable authority
work in independent post-intent sessions. Sharing it across those sessions
would be C4 substitution and would weaken the required fresh-boundary proof.

| Source | Cold FEATURE median | Cold PROSPECTIVE median | Warm FEATURE median | Warm PROSPECTIVE median |
|---|---:|---:|---:|---:|
| Baseline `651304b...` | 36.255 s | 57.754 s | 0.962 s | 0.756 s |
| Candidate `377bbc5...` | 35.149 s | 57.035 s | 0.732 s | 0.732 s |

The first post-intent boundary also passed independently in every worker. The
following is actual wall time for durable intent plus the two fresh authority
contexts; injected transport time is separate and no transport row exists:

| Source/sample | Durable intent | FEATURE | PROSPECTIVE_DEVELOP |
|---|---:|---:|---:|
| Baseline/1 | 0.004 s | 35.584 s | 38.052 s |
| Baseline/2 | 0.004 s | 35.920 s | 38.016 s |
| Baseline/3 | 0.004 s | 35.875 s | 37.303 s |
| Candidate/1 | 0.004 s | 34.909 s | 36.800 s |
| Candidate/2 | 0.004 s | 34.925 s | 36.798 s |
| Candidate/3 | 0.005 s | 34.893 s | 37.149 s |

All six measured authority contexts passed. Every candidate and baseline fake
case durably recorded request intent 1, made zero provider invocations and
therefore had zero fake transport rows, then stopped with
`PROVIDER_FAILED / TOTAL_TIME_LIMIT_REACHED_BEFORE_PROVIDER_CALL`. This
distinguishes the durable request record from a provider dispatch. Broker and
production-mutation counters remained zero. The modest cold improvement does
not approach the 10-second combined post-intent target, so SEC remains NO-GO.

A red candidate harness sample is retained at
`F:\AI\temp\pm-par6-sec-authority-298b0be002bb415c9db0e8b2409143d5`; it
failed before producing a timing payload because the diagnostic initially
passed a `codex` branch into the typed production-shaped publication-range
field. No timing claim uses that sample. The corrected candidate schedule and
all three successful samples are under the `b3dd2046...` root above.

The remaining measured hot path is the repeated Arch133/Arch134 nested
current-owner AST/pin and immutable historical verification within each fresh
authority boundary. The next narrowly scoped review candidate is to profile
that path and reuse only pure processing of identical normalized UTF-8 source
text within one fresh session, keyed by exact content and invalidated on any
source, registry, or authority-input drift. It must not share results across
post-intent sessions, references, authorization, revocation, or consumption.

## Focused evidence

The comparative diagnostic and its focused contract tests are:

- `src/trading_bot/portfolio_manager/sec_authority_comparative.py`
- `tests/portfolio_manager/test_sec_authority_comparative.py`

The focused test command passed:

`F:\AI\ai-trading-bot\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/portfolio_manager/test_sec_authority_comparative.py`

The final GUID-scoped diagnostic evidence is
`F:\AI\temp\pm-par6-diagnostic-fada9bc5d29b45029b0b93fd57d3223e\diagnostic.xml`:
3 passed with `--basetemp` under that same root and `--import-mode=importlib`.
The full focused source-authority consumer file passed 79 tests with JUnit at
`F:\AI\temp\pm-par6-focused-b039782ca0bb47bdbca9a81032b9df07\source-authority.xml`.
The selected SEC/ref/authorization consumers passed 17 tests with JUnit at
`F:\AI\temp\pm-par6-sec-consumers-f83fa99ff354471b9243eb22e4ca9659\sec-consumers.xml`.
Ruff passed for all changed Python files. No full suite, protected effect,
external source execution, or real SEC request was run.

Additional focused consumer/authority evidence passed:

- two source-authority cache/drift tests: 2 passed;
- four session/ref/invalidation tests: 4 passed;
- twelve publication-range and integrated-develop cases: 12 passed;
- one post-intent authorization-revocation case: 1 passed;
- Ruff for `scripts/source_authority.py` and the modified authority test.
