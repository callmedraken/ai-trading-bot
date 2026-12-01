# PM-PAR5-C2 Exact Routing, Admission, and Fixture Portability

## Incident

PAR5-C1 was published at `6ea3e3ddf016a1767da6f3a3de7128ab5fd2d581` and its
mapped FULL workflow attempt is preserved as run `46525893685`, attempt 1. The
source-static job passed, but its classification recorded `mode=FULL`,
`base=null`, `changed_paths=[]`, reason `event base unavailable`, and no
`publication_route`. The active checkpoint and canonical FULL jobs were
skipped; generic full-test shards ran instead. One generic shard failed the two
calibration fixture tests, and another exceeded its hygiene time limit.

The exact C1 publication contained five paths. Four were already admitted by
the closed Portfolio Manager completion-path predicate. The committed fixture
`tests/scripts/certification_runner/fixtures/full_timing_calibration_pm_par5_c1.json`
was not. That single unsupported path caused the shared resolver to reject the
verified publication range. The classifier then used its generic fallback,
which did not distinguish a verified but unsupported range from an unavailable
event base. Local admission checked broad source authority but did not prove
that hosted CI would select the intended mapped checkpoint and certification
profile.

The two failing tests compared the fixture's raw checkout bytes with its
canonical LF digest. Converting the exact committed bytes to uniform CRLF
produces the same parsed JSON but a different raw digest, reproducing the
portability defect. The preserved hosted logs do not establish which fixture
bytes were present in that failing checkout; CRLF is therefore recorded as a
reproduced defect and strongly supported explanation, not as observed hosted
bytes.

## Correction

- Register only the exact calibration fixture path under the current
  Portfolio Manager completion-path owner. Unknown fixtures and other JSON
  files remain outside that owner.
- Keep the canonical fixture and SHA256 unchanged. The test loader accepts the
  committed LF bytes or uniform CRLF checkout conversion, canonicalizes only
  CRLF separators to LF, parses strict UTF-8 JSON, and hashes the canonical
  bytes. Mixed or bare CR, malformed JSON, BOMs, whitespace changes, and all
  other byte changes fail.
- For a PM feature publication, admission proves the exact live push range,
  candidate HEAD/tree, branch, canonical origin, changed paths, mapped
  checkpoint, and certification profile before Ruff or pytest. It selects
  route-owned regression tests from that exact range. The cumulative
  develop-to-feature path set remains separately available to FEATURE and
  PROSPECTIVE_DEVELOP authority evaluation.
- Admission persists the route proof and rechecks candidate and live range
  stability after verification. A rejected route stops before expensive
  verification. The hosted classifier still takes conservative FULL fallback
  for unsupported ranges, while its diagnostic identifies a verified range
  rejected for lack of an eligible checkpoint without inventing a route
  record. Docs-only publication retains its existing route.

## Frozen calibration evidence

- Fixture blob: `f5e98033d110c1f6ebe2ec1407e0ab7937391fa7`.
- Canonical LF: 219,126 bytes, 6,429 LF endings,
  SHA256 `c1712e6daabbe28fa05980e06ec7b43397bf0960d78c692867346078df3dfeb2`.
- Uniform CRLF conversion: 225,555 bytes, 6,429 CRLF endings,
  SHA256 `bd65cb71f4e83df2bccacc8f65979a995c720a7b0eeec23a48241df6be5e3a83`.
- Both representations parse to identical JSON. Timing weights, the FULL lane
  count and timing ceiling are unchanged.
- The C1 pytest-split implementation comparison and required public Git
  repository review remain preserved in their existing C1 evidence. This
  correction does not change the timing runner or calibration inputs.

## C2 focused verification

The focused suite uses real temporary Git publication histories for both the
complete C1 five-path range and the proposed C2 range, and carries an earlier
feature commit to distinguish the exact push range from the cumulative
develop-to-candidate authority diff. It checks that an omitted fixture
registration, wrong checkpoint, wrong profile, or mismatched publication
identity stops admission before Ruff or pytest. It also passes the source-static
record through the hosted route consumer and preserves docs-only and generic
FULL fallback behavior.

The two C1 calibration tests run against both byte representations of the
unchanged committed fixture. Separate fresh Git repositories exercise
repository-local `core.autocrlf=false` and `core.autocrlf=true` checkouts. The
corruption cases cover mixed and bare CR, content and whitespace changes, BOM,
and malformed JSON. Final focused verification passed: the PM routing and
calibration modules completed with `159 passed`, including both the PM-source
and exact C2 FEATURE predecessor-union cases; the additional checkpoint
admission and source-authority regressions completed with `17 passed`. Ruff
check, Ruff format check, and `git diff --check` passed on the changed Python
files and worktree diff.

Candidate-specific admission and hosted CI evidence is retained in its
external evidence roots and summarized in the checkpoint handoff. No provider,
broker, credential, production, scheduler, or protected effects are part of
this checkpoint.
