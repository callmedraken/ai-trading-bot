# PM-PAR8-R-C2 — closed-descendant fixture portability correction

This record covers one exact direct-child correction on the existing
`feature/robinhood-portfolio-manager-current` PM completion route. It does not
restart C1, change the original C1 predecessor or eight-path corrective range,
create a checkpoint, broaden ordinary PM routing, or integrate into `develop`.
The C1 validation record remains historical and unchanged.

## Preserved hosted failures and diagnosis

The following terminal push runs remain preserved and were not rerun:

| Run / attempt | Head | Terminal result | Retained evidence |
| --- | --- | --- | --- |
| `46763991551 / 1` | `57cd473c70136590705a8b1b5aa702061f80d90d` | failure | Broad-2 artifact `15549826604`; C1 record covers this original PAR8 failure. |
| `46796581032 / 1` | `20cffd60cf9801ea441ed730937e2f7d8a943225` | failure | C1 publication artifacts, including broad-2 `15564523635` and active-tests `15564579156`. |
| `46799650219 / 1` | `766eddd2a4593b85fd942f84d833046f91f0e5fb` | failure | Broad-2 artifact `15565672387`; active-tests `15566870191`; static `15566206006`. |

Run `46799650219`, broad-2, reported 2,887 test cases: 2,842 passed and 45
failed, with no skips or errors, in 170.972 seconds. All 45 failed cases were
in `tests/review_paper/test_arch133_closed_descendant_rename_qualification.py`.
The primary exception signature was `ValueError: scratch directory alias
rejected`. Later rename, error-code, close, and cleanup assertions were
downstream of the failed snapshot and are not treated as 45 independent
mechanisms.

The current Z fixture’s former `GetFileInformationByHandle` implementation
used host `stat().st_ino` as the simulated Win32 file index. Production
`WindowsScratch.snapshot()` compares the identities of the scratch root,
staging parent, predecessor directory, and staged directory and raises the
reported `ValueError` when those four observations alias. After mutation has
started, `operator.run()` preserves the scratch state as INDETERMINATE and
does not clean it up. The hosted evidence does not record the actual host inode
values and therefore does not prove which values collided or establish the
hosted filesystem’s collision cause.

The bounded local reproduction exercises that production branch. The new Z
regression injects a common synthetic Win32 directory index, observes the exact
production `ValueError`, and asserts zero cleanup attempts and zero renames.
A paired regression supplies the same host `st_ino` for every scratch object;
the fixture-owned Win32 identities remain distinct and the real scratch
operations complete successfully. The former symptom is therefore reproduced
without claiming unobserved hosted inode values.

## Bounded sibling-fixture portability audit

The read-only search covered `st_ino`, `st_dev`, Win32 file-index fields,
`GetFileInformationByHandle` fakes, and direct namespace mutation helpers in
currently supported qualification tests. The matches below were inspected;
no additional currently supported fixture has the same host-identity defect.

| Candidate and exact location | Current FULL? | Simulated Windows identity? | Same defect possible? Existing semantics |
| --- | --- | --- | --- |
| Z, `tests/review_paper/test_arch133_closed_descendant_rename_qualification.py:42-205,312-421` | Yes | Yes | Corrected with a monotonic registry, handle-captured IDs, and synchronized real scratch operations. Regressions cover host aliases, handle identity, content mutation, rename, replacement, recreation, and production alias rejection. |
| Y, `tests/review_paper/test_arch133_windows_rename_qualification.py:43-171,563-655` | Yes | Yes | Already uses fixture-owned identities; its host-alias and production snapshot-rejection regressions establish deterministic behavior. Y is unchanged. |
| Q and U, `tests/review_paper/test_arch133_fresh_activation_reprovision.py:131-255,398-472` and `tests/review_paper/test_arch133_fresh_activation_reprovision_corrected.py:134-258,402-476` | Yes | Yes | Corrected with separate fixture-owned registries. Host stat values in the regressions are adversarial inputs only; observations use registry IDs. Actual builder and namespace operations remain exercised. |
| V, `tests/review_paper/test_arch133_reprovision_reconciliation.py:76-132,225-247` | Yes | Yes | Stage and staging-parent identities are explicit, distinct fixture values checked against root and predecessor identities. No host identity allocation is used. |
| W, `tests/review_paper/test_arch133_reprovision_recovery.py:50-74,233-259` | Yes | Yes, through U | Uses U’s lookup and namespace-mutation helpers; reserves the existing `(42, 99)` guard identity. Mutations still exercise the actual disposable filesystem. |
| `tests/review_paper/test_arch134_f1r1_c1_qualification_operator.py:135,152-157` | Yes | No | Reads the identity of the same actual lock file across read-only observations. No simulated Win32 identity, replacement, or allocation-dependent equality. |
| `tests/review_paper/test_arch134_f1r1_d1s4_r1_shared_namespace_acl_recovery.py:628-630,659` | Yes | No | Adds one to an actual file’s `st_ino` only as an explicit readback-drift fault. It tests fail-closed drift detection, not synthetic object allocation. |
| `tests/review_paper/test_d1_session_execution.py:205-214,1207-1208` | Yes | No | Uses the actual temporary file’s host identity for its read/cache helper and deliberate metadata faults; it does not model Win32 file indexes or rename identity. |
| `tests/review_paper/test_scratch_root_acl.py:551` and `tests/review_paper/test_retained_root_diagnostic.py:507` | Yes | Yes | Fake native observations use fixed synthetic volume/index values, not host stat values. Their semantics are deterministic. |
| `tests/runtime/test_p125_r1h_share_lattice.py:318-325`, `tests/runtime/test_p125_r1h_share_diagnosis.py:318-325`, and `tests/runtime/test_p125_r1h_native_rename_acceptance.py:603-610` | No; these runtime modules are LEGACY | Yes | The fake `st_ino` values come from each fixture’s own counter. They do not depend on host identity allocation and are outside current FULL qualification ownership. |

The audit found no additional current FULL path requiring scope review. It did
not trigger a legacy cleanup or a repository-wide test run.

## Fixture identity semantics and retained safeguards

Z now assigns monotonic fixture-owned 64-bit IDs in stable depth/path order.
Repeated opens retain an object’s ID; handles retain the ID captured at open;
directory rename transfers IDs to the directory and all descendants; reopening
renamed paths returns those IDs; content-only writes preserve them; and
replacement or remove/recreate allocates new IDs. IDs use no host inode,
device, clock, randomness, object address, or Python hash. Registry helpers
perform the real scratch reads, writes, enumeration, rename, and cleanup.

Q and U use fixture-owned path registries with ordered allocation and explicit
reservation. Their namespace, security, and file-snapshot observations use
those IDs. The actual generation builder remains active. W consumes U’s
identity and mutation helpers and reserves `(42, 99)` so generated IDs cannot
alias its independent fixed parent observation. V uses explicit synthetic
directory identities while leaving predecessor namespace/file identities
unchanged.

The complete Z and Y modules remain enabled. Existing closed-descendant
rejection, descendant counting, failed/non-retryable close behavior, rename
ordering and exact destinations, ambiguous moved-then-failed rename handling,
same-invocation cleanup authority, replacement/drift checks, and
volume/namespace/reparse/link-count/observation rejection remain asserted.
Production Arch133 native implementations and operators are unchanged.

## Bounded C2 route and authority ceiling

C2 is a separately named exact-range recognizer in
`scripts/checkpoint_runner.py`. It requires the PM feature branch, the existing
verified PAR3 ancestry, actual Git-object verification, predecessor
`766eddd2a4593b85fd942f84d833046f91f0e5fb`, one direct-child commit with one
parent, and the exact eight-path C2 set. Claimed base, head, tree, branch, and
changed paths must agree with Git-derived values. Only local-live-feature and
GitHub-push sources are accepted. The closed-descendant fixture is mandatory.

For this verified range, both complete Arch133 modules Y and Z and the four
additional corrected fixtures Q, U, V, and W enter prepublication admission
and hosted active tests. The C1 recognizer and its original predecessor/range
remain intact. Ordinary PM completion keeps its existing selection. The
checkpoint remains `arch152-pm-parallel-portfolio-manager-completion`, ACTIVE,
mapped `full`; the PM1, PM2D-B1, and PAR2 authority union is unchanged. No
preflight, execute, provider, native Windows, remote-head, or protected-effect
authority is added.

## Focused verification

The canonical interpreter was
`F:\AI\ai-trading-bot\.venv\Scripts\python.exe`. Import provenance resolved
`scripts.checkpoint_runner` and the Z native module under
`F:\AI\worktrees\ai-trading-bot-portfolio-manager-current`. Commands used
`-B`, `-p no:cacheprovider`, a fresh external pytest basetemp, and a distinct
external JUnit destination for every invocation.

- All six complete fixture modules Y/Z/Q/U/V/W: **603 passed** in 105.55 s.
- Focused Z host/Win32 identity-alias regressions: **3 passed**, 149 deselected.
- The source-owned infrastructure-coherence bundle, including the complete PM
  routing module: **568 passed** in 290.16 s. The PM routing module contributed
  61 passing cases.
- Source-authority and develop-reuse modules: **114 passed** in 71.16 s.
- C2 route and hosted-source regressions: **16 passed**, 45 deselected.
- The preceding combined CI-routing run executed 471 `test_ci.py` cases with
  zero failures. Its one local failure was a newly added predecessor-constant
  assertion placed after the synthetic range helper intentionally monkeypatched
  that constant. The assertion was separated from the helper and the complete
  PM module subsequently passed in the infrastructure bundle.
- Synthetic Git routes use fixed author and committer timestamps. The PM module
  covers exact C1/C2 recognition, C2 six-fixture admission/active selection,
  FULL mapping, ordinary PM behavior, unrelated branches, predecessor/ancestry,
  topology, tree/path/source drift, hosted/local agreement, prospective
  develop proof, and no execution or remote-head authority.
- Canonical Ruff **0.17.3**: repository `ruff check .` passed; `ruff format
  --check .` passed with 1,862 files already formatted. `git diff --check`
  passed before the validation record was added; it is rerun on the final
  candidate before staging.

JUnit evidence is retained at:

- Six fixture modules: `F:\AI\temp\pm-par8-c2-six-final3-f965ab8f978d4a37a27517b23eec2f20.junit.xml`.
- Infrastructure coherence: `F:\AI\temp\pm-par8-c2-infra-final3-f7e8d29f305f4110b876c850202c14c1.junit.xml`.
- Source authority/develop reuse: `F:\AI\temp\pm-par8-c2-authority-reuse-final-3c699b3930c34eceaf5e427e833a4d25.junit.xml`.
- C2 route regressions: `F:\AI\temp\pm-par8-c2-host-route-regressions2-05ee1995e0c541ed84c987809f50a626.junit.xml`.

No local FULL run was performed. The mapped GitHub certification remains the
canonical FULL owner. No production Arch133 source changed, no provider,
broker, credential, native Windows, or other protected effect occurred, and no
develop integration was performed.

Also remove or update any tests and docs that referenced the old behavior.
