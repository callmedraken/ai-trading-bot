# AI Trading Bot Development Rules

## Standing authorization for reviewed next steps — current normative rule

Reviewed next-step actions are implicitly authorized by default within their
exact described scope. ChatGPT must not insert an authorization-only turn to
obtain a one-word approval for a bounded action it already reviewed and presented.
For a supplied local command, the user's decision to execute it constitutes
authorization for exactly its described effects and bounds. The user withholds
authorization by not executing it and calling it out for manual review.

This does not broaden a command, authorize unexpected effects or ambiguous/
partial-state repair, permit automatic retry after ambiguity/partially consumed
effects, override real-money NO-GO, or make source/commit authority alone
sufficient for integration. Separately, the user has granted ChatGPT standing
authorization for ordinary reviewed feature-branch integration into `develop`
after ChatGPT independently determines exact review, required certification,
and merge readiness are complete. Prefer exact-SHA fast-forward integration
under the current Architecture 132 throughput contract; PR merge is fallback-only. That integration authorization does not
extend to Codex, rebase, amend, force-push, pull-request mutation, protected
effects, or ambiguity repair/retry. Unexpected, ambiguous, partially completed,
source-mismatched or broader-than-reviewed effects remain STOP / reconciliation.
Protected source/effect separation, prerequisite checks and reviewed interlocks
remain mandatory. Source or preflight PASS alone grants no effect authority.

After a successful checkpoint, automatically include and proceed to the next
reviewed safe step within scope. A separate new authorization message is not
universally required for reviewed bounded operator actions. Historical accounts
of separate authorization remain historical and do not override this current rule.

## Historical and current authority - current normative rule

Historical source/evidence and current infrastructure are independent authority
domains. Follow `docs/architecture/134-current-authority-historical-decoupling.md`.
Historical checkpoints reconstruct immutable Git objects and preserve security,
authorization, incident, consumed-state and effect-ceiling semantics; they must
not exact-pin today's mutable runner, registry, workflow, certification,
test harness or coordination documents. Current concepts have one canonical
semantic owner. New historical current-path exact claims fail the structural
ownership/fan-out gate; no successor repin ladder is permitted.

Before publication, general `ops.ps1 admit` must prove FEATURE and
PROSPECTIVE_DEVELOP authority for the exact clean candidate through the same
source-owned evaluator used by CI. Prospective evaluation performs no merge,
ref move, branch switch, Git mutation, canonical certification or protected
effect. A deterministic develop authority failure on that exact source after
prospective PASS is a workflow infrastructure defect. Complete cheap static,
current authority, historical reconstruction, both contexts, affected focused
tests and combined Ruff/diff checks before the one unpublished candidate,
complete admission, one push and one terminal CI result. Mapped canonical
ROBINHOOD/FULL remains GitHub-owned. The bounded corrective ownership rule above
has no C1/C2/C3 ceiling; published failed evidence is immutable.

### Modernized path-routed CI & local testing — current normative rule

GitHub Actions is unified in `.github/workflows/ci.yml` backed by
`scripts/ci_router.py` (replacing the retired legacy `checkpoint-source-gates.yml`,
`bot-scoped-gates.yml`, and `gui-source-gates.yml` workflows):

- **Docs-only (`docs/**`, `*.md`):** `git diff --check`, `ruff check`, and
  `ruff format --check` (~30s CI; 0 pytest jobs).
- **Single-bot changes** (strictly `src/trading_bot/intraday_bot/` + Bot 2 tests
  or strictly `src/trading_bot/portfolio_manager/` + Bot 1 tests, plus optional
  docs):
  - Local pre-push gate: `python -m scripts.admit_bot` (~5s Bot 2 / ~30s Bot 1)
    or `python -m scripts.ci_router --run-local`. Do **not** run the retired
    7-minute `ops.ps1 admit` meta-test suite.
  - Hosted CI gate: `.github/workflows/ci.yml` runs `lint-and-route` plus only
    `test-bot2` (~50s total) or `test-bot1` (~1.5m total) on both feature
    branches and `develop`.
- **Cross-bot or shared-core changes** (`domain`, `execution`, `ledger`, `risk`,
  `market_calendar`, `market_data`, `robinhood_mcp`, `scripts`, CI, etc.):
  - Local pre-push gate: `python -m scripts.ci_router --run-local` (or `git diff
    --check`, Ruff check/format, and affected focused pytest).
  - Hosted CI gate: `.github/workflows/ci.yml` runs `test-bot1`, `test-bot2`,
    and `test-core` in parallel (~2m wall-clock). Historical/legacy archive
    tests (`tests/runtime/`, `tests/review_paper/`, `tests/live_prototype/`,
    `tests/gui/`) are not part of routine CI.

If mapped canonical CI finds a deterministic, locally reproducible
stale-current, pin, fixture or ownership failure that the required
prepublication gate did not exercise, classify it as
`PREPUBLICATION_COVERAGE_DEFECT`, preserve the terminal evidence, and stop for
ChatGPT review before corrective publication. The same implementing Codex
session retains ownership only when the required prepublication gate actually
executed the failing behavior and the failure is fully reproduced and bounded/
mechanical. A previously passing execution of the exact test in focused or
admission evidence counts as exercised; selection without execution, a skip,
or absent coverage does not. The no-arbitrary-correction-count rule otherwise
remains in force for failures that the required prepublication gate did
exercise.

## Project purpose

Build a conservative algorithmic trading platform that progresses through
historical research, simulated paper trading, broker-paper operation, and
eventually explicitly enabled restricted live trading.

Live trading is a long-term project goal, not a current capability. It must
remain unavailable until the separately reviewed brokerage, credential,
reconciliation, operator-control, and live-readiness gates are implemented and
accepted. Paper trading remains the default operating mode.

Current remote `develop` is the primary/default startup integration reference
for bounded new-chat reconstruction. Its `docs/PROJECT_STATUS.md` is the bounded
current high-level source for the milestone, foundations, roadmap, and production
status; its `docs/AI_TRADING_BOT_HANDOFF.md` is the bounded active-session/current-
boundary handoff. Startup documentation never grants executable-source,
provider, broker, scheduler, or trading authority. The active product branch and
exact executable HEAD/tree must always be verified separately.

Read `AGENTS.md`, `docs/AI_DEVELOPMENT_WORKFLOW.md`, then the two bounded current
documents from current remote `develop`, followed by relevant architecture/
validation documents, before starting a new milestone or broad implementation
plan. The former `feature/project-history-storage-foundation` compatibility/history
mirror is retired. Its final synchronized tip was
`19e5859fa83656cc50dbe69f89f3badd57841165`, identical to `develop` at retirement.
Do not recreate or use it as a startup/integration ref.
`docs/history/INDEX.md` and immutable legacy snapshots are historical retrieval
surfaces, not routine startup material. Historical detail belongs once in the
relevant architecture, validation, or history record rather than being
repeatedly copied into both current documents.

## Current desktop runtime and update invariant — Architecture 147

The current product is a private, single-user Windows desktop application. The
trusted owner explicitly starts and stops it. After a manual start, workers may
run unattended until the owner stops the application; unattended does not mean
that the application may deploy or update itself.

- User Start -> trading and research workers run unattended -> user Stop.
- Stop reconciles and closes workers before manual update work begins.
- Manual update occurs while stopped, using an approved checkout or simple
  versioned directory, followed by checks or migration and a later user Start.
- Credentials and durable state remain outside disposable source files.
- No stage/active rename or promotion, junction swap, scheduler rebind, or
  immutable-release publisher is a current product prerequisite.
- Task Scheduler or start-at-login may be added later as optional convenience.
- The running bot must never silently pull, install, replace, or hot-reload its
  own source or strategy configuration.

The owner, Administrator, SYSTEM, physical machine owner and trusted desktop
are outside the application's threat boundary. Current production quality means
correct deterministic decisions, risk control, reconciliation, duplicate-effect
protection, stale-data rejection, credential isolation, paper/live separation,
audit, health, kill switch, backup/recovery and reliable long-running behavior.
Architecture 125/128/133/134 release, ACL, scheduler and rename machinery, and
Architecture 146 protected research custody remain historical or deferred
high-assurance tracks; they are not current research readiness prerequisites.

### Current product pivot non-regression

A current product pivot must not weaken or make permissive a frozen historical
authority check, accepted-source assertion, historical fixture, consumed-
evidence test, or historical checkpoint. Retired behavior leaves current
routing/topology; it is not rewritten to accept new semantics. If historical
and current behavior share source and the new contract would invalidate
historical reconstruction, add a current implementation or adapter and leave
the historical implementation intact. Do not register a retired checkpoint
merely to classify it as retired.

## Safety requirements

- Never place real-money orders during tests or ordinary development.
- Never hard-code, print, log, or commit credentials, private keys, tokens, or other secrets.
- Credential access may only be added through an explicitly reviewed secret-store boundary required by the current milestone.
- Never implement undocumented or reverse-engineered Robinhood APIs.
- Paper trading must be the default operating mode.
- Live trading must require a separate reviewed adapter, explicit mode authority, and explicit configuration.
- Live trading must fail closed when configuration, account identity, authority, reconciliation, or safety state is missing or invalid.
- Do not add margin, leverage, options, short selling, or crypto unless a later architecture milestone explicitly changes the initial product constraints.
- All order requests must pass through deterministic risk validation.
- AI-generated recommendations may not bypass risk rules, authority boundaries, or execution controls.
- Every simulated, paper, broker-paper, and future live decision and transaction must be auditable.

## Deterministic research requirements

- Domain results must be deterministic for identical inputs.
- Use stable UUID5 identities with explicit, versioned canonical material.
- Never use clocks, UUID4, Python hashes, object identity, locale, filesystem paths, or serialized artifact bytes in deterministic domain identities.
- Decimal calculations and canonicalization must not depend on ambient Decimal context.
- Preserve caller-defined ordering unless a policy explicitly defines another order.
- Downstream analysis must not alter upstream domain identities or report bytes.
- Ranking, pairwise comparison, and Pareto analysis must remain descriptive unless an explicit policy defines otherwise.
- Do not infer winners, recommendations, metric directions, objectives, weights, or scores without an explicit policy.

## Development workflow

- Work on one focused feature or correction group at a time.
- Create or update tests with every behavioral change.
- Run focused tests while iterating.
- Use the Architecture 132 certification tiers below. FULL certifies currently supported functionality; LEGACY/EXHAUSTIVE are explicit compatibility gates, not routine checkpoint requirements.
- Do not repeatedly rerun an expensive full suite after every intermediate correction when a narrower certification gate is defined.
- Do not silently modify unrelated files.
- Prefer small, reviewable changes.
- Use type hints for public Python functions.
- Use dataclasses or typed models for financial entities.
- Use Decimal for money where appropriate.
- Store timestamps in UTC.
- Avoid look-ahead bias in backtests.
- Do not treat missing market data as zero.
- Prefer clear and testable code over complicated abstractions.

### Post-integration temporary worktree retirement

After terminal independent develop acceptance, complete the reviewed temporary-
worktree retirement step. Freeze temporary-checkout ownership and retirement
intent before creation; at closeout review only those paths and known eligible
backlog. Revalidate each exact manifest entry immediately before removal and
preserve each unique HEAD and raw reflog commit with durable retained refs.
Remove only exact reviewed disposable worktrees with ordinary
non-force commands and the separately reviewed authorization for those paths;
delete only local branches already merged into their intended base under the
same exact-ref review. Retain active, dirty, inaccessible, ambiguous or unique
contents. Never use force removal, prune, clean, recursive deletion or remote
branch deletion. Record before/after inventories, removed paths and branches,
retained reasons, artifact fingerprints and verification limits. Documented
exceptions permit the next milestone; an inventory alone is not a completed
removal.

### Behavioral replacement/removal non-regression

**Behavioral replacement/removal non-regression:** When a feature, behavior,
API, workflow, or supported path is changed, replaced, retired, or removed,
update or remove every current test, fixture, fake, validation assertion,
operator instruction, and documentation reference that depends on the old
behavior. This includes README/help text and checkpoint inventory or expected
test topology. Do not preserve stale current-product assertions merely for
backward compatibility unless the old behavior is intentionally retained as a
reviewed LEGACY contract. Historical architecture/evidence documents should
remain historical rather than being rewritten, but they must not be presented
as current authority. Before closing the checkpoint, search the affected
source/tests/docs surface for stale references to the retired behavior.

When a task changes, replaces, retires, or removes existing behavior, end the
implementation instructions with exactly:

> Also remove or update any tests and docs that referenced the old behavior.

ChatGPT's exact-diff review must verify that behavioral removals/replacements
did not leave stale current-product tests or documentation behind.

### Local Git compatibility

Windows operator commands must support the installed Git
2.22.0.windows.1. Do not use
`git rev-parse --path-format=absolute --git-path ...`. Run
`git rev-parse --git-path ...`, validate the native exit code and require
exactly one nonempty output path. Resolve a relative result against the
queried checkout.

### Current mutable test/inventory topology

Test invariants and behavior, not present-day filenames or counts. Legitimate
future test modules must not require unrelated test edits because inventory size
or lane placement changed. Do not add hardcoded module-name pins to make current
lane topology pass; exact filenames are permitted only for genuine
architectural, security, or historical contracts. Do not assert mutable current
cardinalities unless the number itself is a frozen contract; prefer partition,
set, inclusion, uniqueness, and other invariant properties. Future-growth
regression coverage must inject synthetic new modules, including duplicate
basenames, and prove deterministic adaptation without editing the test for each
module. Audit equivalent current-owner assertions together when correcting
filename/count coupling. Historical tests remain exact: frozen predecessor
SHA/blob/AST/checkpoint and reviewed security/authority identities must not be
generalized merely because current mutable tests become property-based.

## Tiered certification policy

Architecture 132-R2 retains the R1 current/legacy ownership model while applying
the accepted R2-B test-topology migration. See
`docs/architecture/132-tiered-certification-profiles.md` for reviewed ownership
and the current required FULL/Robinhood baselines (122/49 modules). The original
R1 113/40 required tuples remain historical provenance, not the active required
baselines.

- **FOCUSED:** every implementation/correction; Codex runs affected tests and
  focused checks.
- **SOURCE-GATE CI:** every pushed registered checkpoint; retain the existing
  registered GitHub source-gate batching.
- **ROBINHOOD:** when ChatGPT declares a coherent Architecture 131 integration
  boundary, before protected Robinhood qualification, and after material changes
  to shared domain/execution/ledger/risk foundations used by Architecture 131.
  `--profile robinhood` preserves the current 49-module required baseline in four
  nonempty deterministic timing-aware lanes with the accepted R3K model.
  Missing/renamed baseline modules fail closed; new owned tests enter
  automatically.
- **FULL:** the default `--profile full` certifies all CURRENTLY SUPPORTED
  functionality in nine deterministic nonempty whole-module timing-aware lanes
  (`broad-1` through `broad-9`) with no serial lane. Architecture 132 owns the
  source-bound topology and historical seven-lane evidence contract.
  Use after certification-topology changes, at coherent
  current-product boundaries, before major develop/release integration or
  consequential production/live-readiness transitions, after sufficiently broad
  supported shared-core changes, or when ChatGPT determines accumulated
  checkpoints warrant comprehensive current-product regression. FULL is not
  mechanically tied to every Architecture 131 letter/checkpoint.
  A certification-topology change creates a pending FULL obligation, not
  necessarily an immediate run after every adjacent source-only checkpoint.
  ChatGPT may explicitly batch that obligation across a planned sequence of
  focused/source-gate-green source-only checkpoints when no protected effect,
  merge, major integration, release, or production-readiness boundary is crossed
  between them. The final exact source must complete FULL before the next such
  consequential boundary.
- **LEGACY / EXHAUSTIVE:** only when explicitly relevant. LEGACY retains retired
  architecture; EXHAUSTIVE covers every discovered repository test and preserves
  the historical two-broad-plus-serial topology. Use for changes to legacy
  architecture, interpreter/dependency migrations spanning both eras, broad
  repository restructuring, deliberate legacy removal, or explicit backward
  compatibility investigation. Both retain the exact historical five-module
  serial lane. Normal current-product certification does not require them.
- **PROTECTED:** reviewed bounded authorization under the standing rule. No source profile grants
  native Windows acceptance, provider/Robinhood/OAuth access, broker effects, or
  production effects; all profiles reject protected opt-ins.

FULL and LEGACY are disjoint and together equal EXHAUSTIVE; Robinhood is a
subset of FULL. Freeze the current 122-module supported and 49-module Robinhood
required baselines established by the accepted R2-B migration. The original R1
113/40 tuples remain historical provenance. New modules in supported
whole-directory families are automatically admitted. Unknown ownership fails closed and requires an explicit support-status
decision; it must never silently default to legacy.

D10/Windows/Paper-v2/Alpaca operational paths are historical compatibility.
The current pre-Robinhood GUI implementation is legacy because it is tied to
the retired operational artifact/runtime model. GUI remains a future product
goal; a Robinhood-integrated GUI milestone must explicitly reclassify or replace
that implementation.

All profiles retain whole-repository Ruff check/format and `git diff --check`,
exact source/remote admission and final verification, JUnit/evidence validation,
and external temporary-root requirements. ChatGPT chooses the appropriate tier
after exact GitHub code review and source acceptance. When an exact checkpoint
has a reviewed CI certification-profile mapping, GitHub owns that canonical
ROBINHOOD/FULL run for every outcome. Do not ask the human operator to repeat
the same profile locally after either a green or red terminal result. Local
certification is reserved for an unmapped gate, invalid or incomplete CI
evidence, or materially distinct host/runtime evidence.
The normal handoff is implementation + focused checks -> exact-file commit/push
-> terminal GitHub source gate/canonical mapped certification -> ChatGPT exact
GitHub review/acceptance -> local host/protected gate only when materially
distinct -> docs closeout. LEGACY/EXHAUSTIVE remain explicit exceptional gates;
PROTECTED is authorized within the exact reviewed bounds under the standing rule.

## AI development workflow

### Project-state reconstruction and transition quality

At the start of a new Trading Bot chat, after a substantial context reset, or
whenever the user asks to re-establish the workflow, reconstruct the current
state before recommending or authorizing work. First resolve current remote
`develop` and read, in order, its current Git-tracked `AGENTS.md`,
`docs/AI_DEVELOPMENT_WORKFLOW.md`, bounded `docs/PROJECT_STATUS.md`, bounded
`docs/AI_TRADING_BOT_HANDOFF.md`, and relevant current architecture/validation
documents. Then separately verify the active remote product branch and exact
executable HEAD/tree, recent commits/diff and CI through GitHub when material.
The compatibility/history mirror is optional and never a required startup hop;
startup documentation does not substitute for executable-source authority.
Read `docs/history/INDEX.md` or an immutable
legacy snapshot only when older provenance, incident reconstruction,
predecessor semantics, or disputed historical evidence is actually necessary.
Git-tracked canonical docs outrank uploaded mirrors or older chat summaries
unless the conversation clearly records a newer intentional change that has not
yet been committed.

Do not ask the user to paste GitHub diffs/comments, prior Trading Bot chats,
repository files, or other project material when the available project/GitHub
retrieval tools can obtain it directly.

After reconstruction, and after every milestone/review/certification transition,
leave the project immediately actionable. A substantive transition response
should state, when applicable:

- current verified checkpoint;
- active branch and verified remote HEAD/tree;
- latest relevant implementation/certification identity;
- current unresolved blocker or protected boundary;
- immediate next step;
- recommended owner/model for that step;
- the exact ready-to-run command, ready-to-paste Codex prompt, or ChatGPT-led
  review action;
- expected success evidence and stop condition; and
- exactly what output the user should return when another review turn is
  genuinely required.

The user should not need a follow-up merely to ask what to do next, which model
to use, what command to run, what output to send back, or whether the checkpoint
is ready to advance. Every accepted checkpoint, certification, merge, or
post-merge response MUST include an explicit concrete next milestone/next-step
section. When the next safe action is already determined and requires no new
protected effect or repository-control approval, continue into it automatically
or provide the exact ready-to-run material in the same response; never wait for
the user to ask "what next?". If the next action crosses a protected effect
boundary, provide safe preflight/readiness material and state exact reviewed
effect bounds. The user's execution authorizes only those bounds under the
standing rule; never present a protected effect as ordinary verification.


### Active orchestrator and subagent delegation policy — current normative rule

For active development sessions, the owner's current orchestration and subagent delegation policy is:

- **Lead Orchestrator & Reviewer (Antigravity / Neon High):** owns architecture, milestone planning, bounded scope and interface contracts, exact-diff review, prepublication admission, hosted CI verification, exact-SHA fast-forward `develop` integration, and protected-boundary gating.
- **Delegated Coding & Implementation (Neon Medium subagents):** as the Lead Orchestrator sees fit, bounded coding and implementation slices with disjoint file ownership are delegated to Neon Medium implementation subagents, which implement code and tests and run focused checks within their assigned paths without committing, pushing, merging, or crossing protected boundaries. The Lead Orchestrator independently reviews every exact diff before admission, publication, and integration.

For active Antigravity sessions, this policy supersedes the earlier ChatGPT/Codex/Luna/Astra/Sol model-routing bullets below while preserving all safety, exact-diff review, prepublication admission, hosted CI, exact-SHA fast-forward integration, and protected-boundary invariants.

- ChatGPT is the default architecture, milestone-planning, debugging-strategy, GitHub/diff/pull-request review, broad-audit, test-gate, merge-readiness, certification, and transition-planning agent.
- ChatGPT milestone, review, verification, merge, and post-merge responses must automatically include the concrete next recommended step. When the next action is known, include ready-to-run operator commands or a ready-to-paste Codex prompt rather than only naming the milestone.
- After every accepted checkpoint, ChatGPT must automatically review `docs/PROJECT_STATUS.md` and `docs/AI_TRADING_BOT_HANDOFF.md`. Publish required updates before closing; only the bounded same-session read-only observation deferral below may batch publication. If no material wording change is needed in one, explicitly report that it was reviewed and remains current.
- `develop` remains the sole primary/default startup integration reference. The former `feature/project-history-storage-foundation` compatibility/history mirror is retired at final synchronized tip `19e5859fa83656cc50dbe69f89f3badd57841165` and must not be recreated or used as an integration/startup ref. Historical references to that branch are retrieval context only. Pending feature checkpoints do not move `develop`.
- After every accepted checkpoint, ChatGPT must determine the next milestone, choose ChatGPT/Luna/Astra/Sol High according to these rules, and continue automatically into the next safe docs-only, source-only, design-only, or read-only checkpoint when no protected effect or repository-control approval is required. Apply the standing reviewed-bounds authorization rule at effect boundaries; stop on unexpected/ambiguous scope or explicit NO-GO. Source/commit authority alone does not grant integration; the separate standing ChatGPT merge authorization above applies only after independent merge-readiness review and never permits rebase/amend/force-push or PR mutation.
- Codex's local source commit and feature push are the source-publication transaction. A later ChatGPT-direct status, handoff, or workflow closeout is separate: build one Git tree and commit for the complete closeout file set against its exact reviewed remote parent, then advance that ref once. Do not use sequential file commits or fold the closeout into the earlier local source push.
- ChatGPT may directly implement small, tightly scoped, low-risk mechanical source, test, documentation, status, handoff, or workflow changes when delegation would add overhead without useful isolation. Codex should not receive every implementation task automatically.
- Codex is primarily a bounded implementation agent for changes already scoped and discussed.
- After Codex ordinary-pushes a branch that has a CI/source gate, its implementation handoff is not complete merely because the run is `queued` or `in_progress`. Codex should wait/poll until the relevant CI run reaches a terminal state. GitHub CI is an admission gate, not an iterative debugger: one logical checkpoint gets one fully prepared atomic commit/push and one push-triggered CI run. If that run fails, preserve the terminal red attempt and inspect/classify the exact failing job/logs. The same implementing Codex session retains ownership across separately named bounded mechanical corrective checkpoints only when the required prepublication gate actually executed the failing behavior and the failure is fully reproduced, with no protected effect or semantic/authority ambiguity. An exact test that was executed successfully in focused or admission evidence counts as exercised; selection without execution, a skip, or absent coverage does not. A failure the required gate did not exercise is `PREPUBLICATION_COVERAGE_DEFECT` and stops for ChatGPT review before corrective publication. For an exercised failure, add or retain a deterministic regression where practical, rerun the complete focused/local pre-publication gate, create one new atomic commit/push, and poll its CI to terminal. There is no arbitrary C1/C2/C3 cap. Hand back on terminal green, a non-reproducible or unclassified failure, semantic/security/authority uncertainty, protected effects, unexpected remote/source state, or material scope expansion. Never rerun unchanged CI, amend/overwrite failed evidence, rebase, force-push, hide a red gate behind an "in progress" handoff, or use repeated pushes for ordinary pre-CI debugging.
- **Luna Extra High** is the default Codex implementation model when the contract is frozen or nearly frozen, the relevant entry points and test surface are already known, and the work is localized/mechanical or a small bounded correction. Prefer Luna for known-file implementation, focused test additions, small refactors under an established contract, and routine docs/help changes.
- **Astra** is the default Codex implementation/diagnostic model when useful work requires repository exploration before coding, the affected file set or root cause is not yet obvious, the change crosses modules/subsystems, or the task is a bounded refactor/migration/hygiene/consistency pass. Astra may also be used for explicitly requested broad read-only repository audits. Astra replaces Sol Medium as the normal middle tier for new Codex work.
- **Sol High** remains the escalation model for native Windows/security, production authority, ordering, crash/recovery, credential/reference-version changes, external-effect containment, broker/live boundaries, or other architecture-sensitive implementation where a mistake could weaken a safety invariant.
- **Sol Medium is no longer part of the default routing ladder.** Use it only when the user explicitly requests it or Astra is unavailable and the task still fits the former subtle-but-bounded tier.
- Practical routing rule: if the contract, entry points, and focused tests are known, start with Luna; if the root cause, affected files, or cross-module consequences must be discovered, start with Astra; if the task changes or implements a security/authority/external-effect invariant, use Sol High.
- Model choice does not transfer architecture or acceptance authority: ChatGPT still owns final architecture, exact diff review, certification, merge/deployment, and next-step decisions.
- Do not ask Codex to perform a broad PR review or repository-wide audit unless the task explicitly requests one.
- For implementation tasks, read this file, `docs/PROJECT_STATUS.md`, and only the architecture documents relevant to the requested change.
- Do not re-investigate settled architecture decisions unless implementation exposes a concrete contradiction or blocker.
- Keep implementation prompts narrow and avoid broad repository scans when relevant files and architecture documents are already known. Astra's broader exploration allowance applies only when discovery is part of the task.
- Keep implementation reports to files changed, verification commands/results, commit/push result when authorized, and deviations or unresolved concerns.
- Codex should run focused tests/checks while implementing. For checkpoints with an explicit reviewed CI certification-profile mapping, GitHub owns the canonical ROBINHOOD/FULL certification and its evidence; do not ask the user to rerun that same profile locally. Unmapped certification, deployment, host/runtime qualification, and protected Windows/operator gates remain local only when they provide materially distinct required evidence.
- If a broad/canonical certification fails, diagnose from the preserved evidence, make only the bounded correction needed, and run focused verification before the replacement push. Do not repeatedly rerun expensive suites during iteration. A mapped replacement push lets GitHub rerun the canonical profile automatically.
- The normal review handoff for bounded implementation is: Codex implements and runs focused checks; when the task prompt explicitly authorizes the checkpoint, Codex exact-file stages only the intended paths, verifies the staged filename set and diff check, creates a normal commit, and ordinary-pushes the isolated feature branch; ChatGPT then inspects the exact GitHub commit/diff. If commit/push authorization is withheld, Codex stops before those Git operations and reports the local changes.
- Routine checkpoints do not require manual ZIP/review-bundle creation or owner upload of patches, JUnit, or repository documents. ChatGPT reviews the exact GitHub commit/diff after the mapped run reaches terminal. Manual patch uploads or pasted large diffs are fallback-only when GitHub/tool review is unavailable; they are not the normal review workflow.
- Routine exact-file staging/commit/ordinary-push operations may be delegated to Codex when the current task explicitly authorizes that checkpoint. This authorization never includes merge, rebase, amend, force-push, PR metadata/review-thread changes, branch switching, or unrelated files.
- Before an authorized Codex commit, verify that the index was initially clean, stage only exact intended paths, verify the staged filename set, and run `git diff --cached --check`. Never use `git add .` or `git add -A` for a scoped checkpoint.
- Before edits, certification, deployment, or operator work in an active worktree, verify the exact worktree path, branch, HEAD, tree, intended origin/remote ref, clean index, and expected worktree state. Any mismatch is a STOP condition; do not self-correct by switching, resetting, cleaning, rebasing, pulling across unexpected history, or deleting artifacts.
- Every local certification attempt must use a fresh unique external evidence directory. Never delete, overwrite, or reuse an existing/ambiguous certification evidence path merely to make a retry proceed; prefer a purpose prefix plus GUID suffix.
- A known ChatGPT-direct bounded-commit lag is a reviewed synchronization case, not an unexpected-state repair: when ChatGPT has directly advanced the exact remote branch through one or more explicitly reviewed, tightly scoped commits (including routine docs/status/handoff closeout or a tiny mechanical source/test/workflow correction), and admission proves the local worktree is on the exact expected branch, tracked/index-clean, at the exact known pre-direct-change HEAD, while the remote is at the exact reviewed direct-change HEAD and the local HEAD is its ancestor, fast-forward the local branch only (`git fetch` plus `git merge --ff-only`, or an equivalent `git pull --ff-only`) before any next local/Codex work. Any different local/remote state is a STOP. Afterward verify local HEAD/tree == remote expected HEAD/tree and tracked/index-clean, then continue automatically into the next safe checkpoint.
- After an ordinary push or an approved merge, verify the exact remote/resulting HEAD and tree plus the expected clean local state before reporting success. A merge does not require rerunning an already-completed broad suite when the exact resulting source tree was previously certified; otherwise use the appropriate final certification gate.
- Preserve unrelated generated/untracked artifacts and historical permission-warning test directories.
- **Hard worktree-root invariant:** every Trading Bot auxiliary Git worktree must be created under `F:\\AI\\worktrees\\...`. Creation anywhere else is itself a workflow regression and STOP, even if no edit has occurred. Never create, adopt, initialize, or allow a tool/agent to auto-provision a project worktree under the user profile, `C:\\Users\\John\\.codex\\worktrees\\...`, another C: path, or any other noncanonical root.
- Before invoking Codex or any tool/session mode that can create a worktree, the caller must already have supplied/configured the exact `F:\\AI\\worktrees\\<explicit-name>` destination. A tool-managed default that may create a worktree before repository instructions are read is prohibited. If the tool cannot guarantee the canonical F: destination before creation, do not use its automatic worktree mode; create/select the exact canonical F: worktree first and run the tool against that existing checkout.
- Every Codex task that creates or selects a worktree must state the exact canonical F: path in the task prompt/startup gate; vague instructions such as "create a worktree" without an exact path are invalid. The first repository action must prove the resolved worktree root is either the explicitly scoped main checkout `F:\\AI\\ai-trading-bot` or the exact named child of `F:\\AI\\worktrees`; any other path is STOP before edits, tests, branch mutation, staging, commit or push.
- Existing noncanonical worktrees are incident/reconciliation state only: never adopt them for current work, and never delete, clean, reset or force-remove them as part of another task. Preserve and report them for a separate reviewed reconciliation/removal step.
- When multiple worktrees are active, operate only in the explicitly named worktree/branch and never switch, clean, reset, or otherwise disturb another active worktree.
- See `docs/AI_DEVELOPMENT_WORKFLOW.md` for the canonical review/certification cycle.

## Current workflow throughput non-regression — Architecture 132

The current throughput contract in `docs/AI_DEVELOPMENT_WORKFLOW.md` owns the
operational details. These mandatory rules apply to current work:

- Prefer FAST-FORWARD integration for an accepted strict-descendant feature:
  immediately prove expected old develop HEAD/tree and no intervening change,
  use ordinary Git `merge --ff-only` and ordinary push, and verify resulting
  develop HEAD/tree equal the exact accepted feature SHA/tree. No rebase,
  squash, amend, force, feature rewrite or arbitrary GitHub ref mutation.
  ChatGPT retains independent review/certification/merge-readiness ownership;
  this does not grant Codex integration authority.
- Routine already source-reviewed exact fast-forward integration does not
  create a PR. PR merge commits are fallback-only when fast-forward is
  unavailable, explicitly required or history no longer permits it. Preserve
  intentional `pull_request` workflow support/protection and exact-SHA reuse.
- Review canonical status/handoff after acceptance. Publication may wait for
  one immediately following independently registered READ-ONLY observation
  only in the same session, after exact executable-source acceptance and
  terminal-green integration, with exact reviewed source binding,
  `execute=None` or no protected-effect authority, and no executable-authority
  consequence from the delay. Then publish one bounded closeout recording BOTH
  integration and observation. Closeout remains mandatory before a protected/
  write effect, a milestone relying on changed coordination state, a new-session
  handoff whose docs would mislead, or source selection depending on updates.
  Coordination docs remain non-executable authority; report any deferral.
- `PROJECT_STATUS.md` owns the bounded dashboard, milestone/state, blocker,
  roadmap and immediate boundary. `AI_TRADING_BOT_HANDOFF.md` owns exact
  continuation identities, evidence paths/hashes, consumed state and operator
  boundary. Do not duplicate long chronology or every SHA/run paragraph;
  historical detail belongs once in architecture/validation/history.
- `CI_ROUTING_OVERCERTIFICATION` means local exact admission proved a cheaper
  route and GitHub selected a strictly stronger route, regardless of that run's
  terminal outcome, while source stayed exact and no required gate was skipped.
  Record route classification separately from the terminal result, preserve the
  run, and correct workflow separately. It is not source failure or
  `PREPUBLICATION_COVERAGE_DEFECT`, and warrants no unchanged rerun or
  replacement source commit. Under-certification/skipped evidence remains STOP.
- Zero-before push classification may use current origin/develop only with the
  exact event/checkout identity, admitted feature family, available exact live
  and tracking develop, complete history and one HEAD parent equal to develop.
  Apply the shared closed nonempty changed-path classifier; every uncertainty
  remains FULL. Never infer DOCS_ONLY from zero-before alone.
- Never invent or derive a worktree path from a branch name. Use an already
  proven path or discover exactly one reviewed branch + HEAD match from
  `git worktree list --porcelain`. Establish identity in the same `& { ... }`
  block as dispatch, independent of caller cwd; prove branch, HEAD, tree and
  tracked/index cleanliness. Missing/multiple/mismatched paths and parser/path/
  source-precondition failures before dispatch are NOT_RUN/non-consuming.
- Guarded operator commands derive truthful token facts only if required by
  the checkpoint contract, allocate only a fresh evidence-path string, let
  registered preflight own host admission, and throw on nonzero runner exit
  only after evidence preservation was possible. Do not externally pre-screen
  host/Administrator policy. All auxiliary worktrees stay under
  `F:\AI\worktrees`; use the canonical workflow template.

## Repository workflow

- Read the relevant architecture documents before changing an established subsystem.
- Reuse existing public domain models, identity conventions, serializers, and exception hierarchies where appropriate.
- Do not import or depend on another module's private helpers or constants.
- Preserve existing deterministic identities and serialized artifact bytes unless a schema change is explicitly approved.
- Do not commit or push unless the current task explicitly authorizes it; explicit commit/push authorization in the task prompt satisfies this rule.
- Keep progress updates minimal; report only when blocked or when implementation is complete.
- Never amend, rebase, force-push, resolve review threads, modify PR metadata, or merge unless the task explicitly authorizes that action.
- A specifically reviewed, explicitly authorized history-preserving local feature-consolidation merge is limited to its exact named workstream tips and remains separate from arbitrary merges and develop integration.

## Architecture boundaries

Keep these responsibilities separated:

1. Market data and market calendar
2. Trading strategies and AI analysis
3. Deterministic risk management
4. Portfolio accounting and ledger state
5. Execution models and broker adapters
6. Backtesting, walk-forward research, and optimization
7. Analytics and reporting
8. Runtime operations, recovery, and scheduling
9. Production authority, credentials, and external-effect containment
10. User interface and operator controls

Strategies generate trade proposals; they do not directly execute orders.

The risk manager approves, resizes, or rejects every proposed order before
execution.

Broker implementations share reviewed interfaces. Simulated and broker-paper
execution remain separate from future live execution.

The graphical interface is a presentation and operator-control layer over
reviewed application/service interfaces, never a second trading engine.

## User interface architecture

A polished, user-friendly graphical application is the final product-completion
goal.

The GUI must not contain independent trading, risk, authority, brokerage,
reconciliation, deterministic identity, or credential logic. GUI actions must
pass through the same reviewed domain, risk, authority, execution, brokerage,
and audit boundaries used by non-GUI operation.

Backtest, simulated paper, broker-paper, and live modes must be clearly
distinguishable. Future live controls must fail closed and must not allow the
GUI to bypass explicit live-mode authorization, deterministic risk controls,
account verification, reconciliation, or emergency-stop controls.

Core trading functionality must remain testable and operable independently of
the GUI. Narrow operator interfaces may be introduced earlier when they are
required for safe operation; the polished unified GUI remains the final product
milestone.

## Initial product constraints

- Python 3.12 or newer
- Long-only US stocks and ETFs
- No margin
- No options
- No short selling
- No crypto
- Daily bars initially
- $10,000 default simulated starting balance
- Human-readable local reports
- pytest for automated testing

## Git workflow

The Windows development machine currently has an older Git installation that
does not support `git switch`. Operator commands for this repository must use
the compatible `git checkout` forms instead:

- existing branch: `git checkout <branch>`
- create a local branch tracking an existing remote branch:
  `git checkout -b <branch> --track origin/<branch>`

Do not emit `git switch` commands unless a later environment check proves the
installed Git supports them.

The main integration branch is `develop`.

Use focused branches such as:

- `feature/<feature-name>`
- `fix/<issue-name>`

Do not commit secrets, virtual environments, market-data caches, logs, database
files, or generated reports.

Generated JSON, CSV, smoke-test, and research reports must remain untracked
unless they are explicit test fixtures. Never stage, delete, overwrite, or
modify unrelated generated reports.

Test fixtures under `tests/fixtures/` are tracked artifacts and may be changed
only as part of an approved schema or serializer milestone.

## Historical evaluation integrity

- Training data may not include observations from its associated test period.
- Test-period data must never influence training selection, configuration, ranking, or optimization.
- Walk-forward folds must be chronological, explicit, and auditable.
- Missing or insufficient data must fail explicitly rather than being imputed silently.


### Combined Ruff diagnostics for operator verification

For local verification gates that run both Ruff lint and Ruff formatting, do
not fail immediately after the first Ruff failure. Run both non-mutating checks,
capture both exit codes, and emit the exact non-mutating diff for every failed
Ruff phase before stopping:

- `python -m ruff check --no-cache ...`, and on failure
  `python -m ruff check --diff --no-cache ...`;
- `python -m ruff format --check --no-cache ...`, and on failure
  `python -m ruff format --diff --no-cache ...`;
- only after both phases have run, STOP if either exit code is nonzero.

This rule prevents an import-order lint failure from hiding formatter-only
differences until a second operator run. Diagnostic commands must remain
non-mutating; never use Ruff `--fix` or an in-place formatter in an operator
verification gate unless a separate source-edit step is explicitly intended.


### Windows operator command transport and serialization

Repeated project incidents have shown that Windows PowerShell/native-process
argument transport is an authority and evidence risk, not merely a shell-style
preference. Operator commands must use this order of preference:

1. an existing reviewed source-owned CLI or the Architecture-129 `ops.ps1`
   runner;
2. a reviewed version-controlled `.py` / `.ps1` helper with focused tests;
3. only when no reviewed entry point exists, a short read-only diagnostic whose
   payload is transported through a file path or stdin rather than complex
   command-line quoting.

Never pass structured JSON or other structured payloads as a raw native command
argument when a file path or stdin can carry the bytes. **Hard rule: from
PowerShell, never transport multiline Python through `python -c`.** This
includes `python -c $Code`, `& $Python -c $Code`, `python -c $hereString`,
and equivalent variable-expanded forms, even for temporary/read-only
diagnostics. PowerShell/native argument parsing can strip or reinterpret quoting
before Python sees the program. Use stdin only for one tiny, read-only,
non-reusable diagnostic, with a single-quoted PowerShell here-string piped to
`python -B -`. For anything larger, multi-step, or reusable, write UTF-8 source
to an approved temporary `.py` file and invoke that file; reusable or protected
logic belongs in reviewed repository source. Never pass a here-string as the
`-c` argument. A `SyntaxError` caused
by shell transport is a workflow regression, not diagnostic evidence, and must
not be worked around by trying alternate `-c` quoting.

This serialization rule does not override a protected operator contract that
explicitly requires real interactive terminal stdin. In that case, do not pipe
or redirect the human authorization input and do not automate the terminal gate;
use stdin/file transport only for the surrounding diagnostic data that the
reviewed contract permits.

PowerShell/operator blocks must also preserve these established Windows rules:

- normalize filesystem identities with `Resolve-Path` (and case-insensitive
  comparison where appropriate) instead of comparing Git's slash-normalized
  path text directly to a backslash literal;
- under StrictMode, force potentially singleton pipelines to arrays with
  `@(...)` before using `.Count`;
- treat empty `Get-Content -Raw` results as possibly `$null` and use null-safe
  string checks;
- when native stderr can be expected, use a reviewed wrapper or
  `Start-Process -Wait -PassThru` with redirected stdout/stderr instead of
  allowing `$ErrorActionPreference = 'Stop'` to reinterpret diagnostic stderr
  before the native exit code is handled;
- serialize multi-step copy/paste operator commands inside one invoked
  scriptblock (`& { ... }`) or reviewed script, and emit the terminal PASS
  marker only inside that same guarded scope after every prerequisite succeeds.
  Never provide a detached PASS line that can still be pasted/executed after an
  earlier `throw` or native failure.

Generated giant PowerShell blocks are not a normal workflow. If a diagnostic is
likely to be reused, crosses a protected boundary, carries structured data, or
requires more than a short admission/invocation wrapper, promote it to a tested
reviewed script/checkpoint before use.

### Source-gate branch bootstrap

A new feature branch must not rely on its own first commit to add itself to an
explicit GitHub Actions `push.branches` allowlist. GitHub may evaluate the push
against the workflow trigger state that existed before that branch was admitted,
leaving the first checkpoint with no push-triggered source gate.

Before the first checkpoint push on a new branch, prove one of these is already
true on the integration/default workflow:

- the new branch matches an existing stable reviewed branch-family pattern; or
- a separate intentional workflow-registration checkpoint has already admitted
  the branch/pattern.

Prefer stable narrowly scoped family patterns (for example
`feature/robinhood-*`) over repeatedly self-registering each new milestone
branch. Do not broaden to all feature branches unless that CI-cost decision is
explicitly reviewed.

If a first push produces no workflow run, never treat silence as PASS. Classify
the bootstrap gap, preserve the branch state, make any required workflow
registration as a distinct reviewed checkpoint, and require a real source-gate
run on the resulting exact tree before source/design acceptance.

### Atomic ChatGPT-direct multi-file repository writes

A logical ChatGPT-direct checkpoint that changes two or more repository files
MUST be published as one atomic Git commit and one branch-ref update/push. This
includes the ordinary case where one accepted milestone updates
`docs/PROJECT_STATUS.md`, `docs/AI_TRADING_BOT_HANDOFF.md`, a relevant
architecture/validation document, and/or workflow documentation together.

Sequential GitHub Contents-API writes that each create a commit and advance the
same branch are prohibited for one logical checkpoint. They create unnecessary
intermediate remote states and redundant push-triggered CI runs. If the active
tool path cannot create the required multi-file commit atomically, STOP and use
another supported path (for example Git blobs/tree/commit plus one leased ref
update, or one local exact-file commit/push). Do not fall back to sequential
single-file branch-advancing writes merely because they are convenient.

The required publication sequence is:

1. prove the exact expected remote parent HEAD/tree;
2. compose all intended file contents against that same parent;
3. create any blobs/tree/commit without advancing the branch;
4. verify the commit contains exactly the intended file set;
5. advance the branch exactly once with the expected-parent lease;
6. verify the exact final remote HEAD/tree and changed-file set; and
7. treat that one branch advance as the one push-triggered source-gate event for
   the logical checkpoint.

An intentionally needed PR retains its separate `pull_request` gate. Routine
source-reviewed exact fast-forward integration does not create a PR; the
invariant remains one **push-triggered** run per logical publication.

GitHub CI must not be used as the normal edit/test loop. Before the single branch
advance, finish the intended source, tests, workflow edits, status/handoff
closeout, focused verification, formatting and diff checks that can reasonably
be performed locally or through read-only review. Do not knowingly publish an
incomplete candidate merely to discover the next fix from CI.

Multiple branch-advancing commits/pushes are prohibited inside one logical
checkpoint. A second push is a **new corrective checkpoint**, allowed only after
the prior pushed attempt has reached terminal failure or an unexpected remote
state has been reconciled, the failure is classified, and the corrective scope
is explicitly declared before the new branch advance. Tool convenience,
cosmetic cleanup, forgotten docs, or "try until green" are not valid reasons.
If an unexpected partial remote state already exists, stop and classify/review it
before any further branch update rather than continuing a sequential-write
chain.

## Unified checkpoint runner

For checkpoints registered by Architecture 129, use the repository-root
`ops.ps1` launcher and `scripts/checkpoint_runner.py` instead of generating a
new PowerShell verification wrapper.

Non-exhaustive registered examples. The live `_checkpoint_specs()` registry,
surfaced by `.\ops.ps1 status`, is authoritative:

```powershell
.\ops.ps1 status
.\ops.ps1 verify arch134-f1r1-d1s4-fresh-successor-source
.\ops.ps1 verify arch128-parent-acl-repair
.\ops.ps1 verify arch128-r4
.\ops.ps1 preflight arch128-parent-acl-repair
.\ops.ps1 preflight arch128-r4
.\ops.ps1 execute arch128-parent-acl-repair
.\ops.ps1 execute arch128-r4
.\ops.ps1 preflight arch128-r5-substrate
.\ops.ps1 preflight arch128-r5-trading
.\ops.ps1 verify arch128-r6
.\ops.ps1 verify arch128-r7
.\ops.ps1 preflight arch128-r7
```

The example list above is deliberately non-exhaustive. Do not infer the current
protected-dispatch inventory from prose or examples; `_checkpoint_specs()` and
`.\ops.ps1 status` are authoritative. A registered preflight owns its own
Administrator/source/host admission and evidence capture; do not insert an
external pre-screen that can abort before the runner records the attempt.

The current diagnostic R2 implementation checkpoint is SOURCE ONLY:
`arch134-fresh-successor-readonly-deployment-admission-diagnostic-r2` registers
read-only preflight and `execute = None`; no host attempt runs during source
implementation. R1 is SOURCE ACCEPTED/integrated and its real-host attempt is
permanently consumed. Historical R1/v1/diagnostic registrations retain their
meaning and must not be rerun. ChatGPT must review exact R2 source before any
later host boundary. The current namespace contract is in
`docs/architecture/134-fresh-successor-readonly-deployment-admission-diagnostic-r2.md`.

The `execute` surface is protected, checkpoint-specific, and never implied by a
source/preflight PASS. It may be invoked only after authorization within the
exact reviewed bounds under the standing rule at the effect boundary and with
the checkpoint's exact reviewed authorization interlock.

The unified runner owns the mandatory combined Ruff behavior: both
`ruff check --no-cache` and `ruff format --check --no-cache` run before the
gate decides PASS/FAIL, with non-mutating `--diff` diagnostics for failed Ruff
phases.

GitHub Actions should satisfy routine registered source gates. Ask the user to
run local commands only when the checkpoint depends on actual host state or a
separately approved protected effect.

Generated PowerShell verification/diagnostic scripts are fallback-only for
bootstrap or recovery behavior not yet expressible in the reviewed runner.
Prefer adding a tested registered checkpoint or diagnostic to the runner over
creating another temporary script.

