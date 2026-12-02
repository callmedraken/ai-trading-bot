# PM-PAR8-R-C1 — deterministic fixture portability and risk-preview correction

This current validation record covers one direct-child correction on the
existing `feature/robinhood-portfolio-manager-current` PM completion route. It
does not add a checkpoint, alter the ordinary PM path set, or change the mapped
`full` certification profile. The failed hosted run `46763991551`, attempt 1,
and its evidence remain immutable.

## Arch133 current fixture ownership

The current mutable `FakeKernel` assigns distinct monotonic synthetic 64-bit
object IDs. Handles retain the object identity they opened; reopening the same
object preserves it; rename carries identity to the new path and descendants;
replacement and remove/recreate allocate new identities. Test mutation helpers
keep byte-content and disposable filesystem operations in the exercised path.

The deterministic failure probe makes two held scratch-directory observations
identical and confirms `WindowsScratch.snapshot()` raises
`ValueError("scratch directory alias rejected")`. This demonstrates the
observed alias-rejection mechanism; it does not establish the exact hosted
filesystem cause. The 25 failed hosted cases remain enabled. The production
Arch133 native implementation and its safeguards are unchanged, and immutable
historical fixture evidence is not repinned.

## A149 synthetic risk preview

The frozen whole-share sizing formula remains
`floor(max(0, cash_after_sells * 0.95 - input_commission) / buy_fill)`. The
resulting-position and total-exposure limits remain separate proposed 95%
checks; the 5% reserve is checked against the same projected net-equity basis.
Blocked quantities are displayed unchanged.

For a contemplated BUY, the preview distinguishes cash before the BUY, BUY
execution cost (slippage plus commission), remaining cash, position value at
the conservative raw next-session OPEN, and projected net equity. Position
weight, total exposure, and minimum reserve all use that projected net equity.
Unknown unleveraged buying power is not converted to zero or inferred from
hypothetical SELL proceeds. The existing `PortfolioObservation` admission gate
marks missing unleveraged buying power as blocking and the A149 preview emits
no rebalance legs for that observation; a focused regression covers this
fail-closed behavior. Generic PM1 25% position and 75% exposure defaults remain
unchanged. A149 output remains synthetic and diagnostic-only.

## Focused verification

Using the canonical `F:\AI\ai-trading-bot\.venv\Scripts\python.exe`, with
`PYTHONPATH` set to this worktree's `src` directory, pytest cache disabled, and
fresh external evidence/temp directories:

- Complete Arch133 fixture module: 123 passed, including all 25 cases that
  failed in the preserved hosted attempt.
- A149 adapter module: 8 passed, including exact 95% exposure / 5% reserve
  equality, stricter-bound rejection without resizing, cost arithmetic, and
  missing-buying-power admission.
- Portfolio-manager window module: 3 passed.
- A149 application-service CLI check: 1 passed.
- PM checkpoint-routing and predecessor-authority module: 45 passed. The exact
  corrective range maps to the existing PM composite and `full`; ordinary PM
  ranges do not add the Arch133 fixture. Invalid base, head, branch, source,
  tree, path set, or non-direct-child ancestry is rejected. Local and hosted
  route tests agree on Git base/head/tree/branch/changed paths.

The route change requires the existing infrastructure-coherence admission,
canonical FEATURE and PROSPECTIVE_DEVELOP admission, the exact-file publication
transaction, and the existing hosted FULL result. It does not authorize local
FULL, native Windows qualification, provider access, credentials, brokerage
effects, or develop integration.

Also remove or update any tests and docs that referenced the old behavior.
