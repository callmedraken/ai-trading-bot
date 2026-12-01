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

`F:\AI\temp\pm-par6-sec-authority-180de4cc7b8d486fbd5eaa39479c5b78\schedule.json`

It uses the shared interpreter
`F:\AI\ai-trading-bot\.venv\Scripts\python.exe`, three sequential fresh
processes, baseline-first source order, and cold/warm/fake-acquisition phases.
The baseline source is the clean persistent checkout at:

- root: `F:\AI\worktrees\ai-trading-bot-portfolio-manager-current`
- branch: `feature/robinhood-portfolio-manager-current`
- HEAD: `651304b156099a73593d4f5b4a11452d341aa0f1`
- tree: `fb90e2c85bbd859d9bbde71cc633d9f973ef9727`

Every worker revalidated HEAD, tree, branch, and clean porcelain before and
after its run. Git/source/registry calls and all authority stages were recorded
without exposing command output. Worker process evidence retained exit status,
timeout state, and stdout/stderr hashes and files.

## Valid baseline observations

All three baseline samples passed both direct authority contexts and preserved
the exact source identity:

| Sample | Cold FEATURE | Cold PROSPECTIVE | Warm FEATURE | Warm PROSPECTIVE |
|---:|---:|---:|---:|---:|
| 1 | 36.309 s | 57.286 s | 0.784 s | 0.729 s |
| 2 | 36.080 s | 57.768 s | 0.684 s | 0.682 s |
| 3 | 36.471 s | 58.121 s | 0.728 s | 0.782 s |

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

## Candidate decision

The existing session already performs the smallest safe in-boundary reuse: it
shares current failures, exact checkpoint callback results, and AST matches
across FEATURE and PROSPECTIVE_DEVELOP while invalidating on source, Git, or
authority-input drift. The remaining large cost is repeated immutable authority
work in independent post-intent sessions. Sharing it across those sessions
would be C4 substitution and would weaken the required fresh-boundary proof.

No production evaluator, runner, or SEC boundary was changed from this
measurement. Consequently the valid baseline is retained as the current
performance evidence; no clean optimization candidate is certified and SEC
remains NO-GO. A future separately reviewed change would need to preserve the
fresh post-intent boundaries and prove exact identity, ref freshness,
authorization, revocation, consumption, durable intent ordering, and
invalidation regressions before any target claim.

## Focused evidence

The comparative diagnostic and its focused contract tests are:

- `src/trading_bot/portfolio_manager/sec_authority_comparative.py`
- `tests/portfolio_manager/test_sec_authority_comparative.py`

The focused test command passed:

`F:\AI\ai-trading-bot\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/portfolio_manager/test_sec_authority_comparative.py`

Result: 3 passed. Ruff passed for both changed Python files. No full suite,
protected effect, external source execution, or real SEC request was run.
