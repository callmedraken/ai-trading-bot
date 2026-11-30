# Architecture 152-PM-PAR5 — Brokerage Metadata Observation

**Status:** source-only metadata observer and fake-only tests. No OAuth, Robinhood
session, `tools/list`, account/order read, or order operation was run. Reviewed
2026-11-30.

## Scope and source basis

This checkpoint adds one future, separately reviewable metadata-only operation
for the unresolved PM2A brokerage schema question. It does not qualify live
provider semantics, account-wide order coverage, or a real account. The existing
PM2A operation and its authority semantics remain intact.

The candidate was based on common source
`6c8e5bbb7080f5ad4e9975a6835f8b2d02105c6d` / tree
`20c239c7569c46db36f75c18579576a49645fc53`, with the accepted PAR3
foundation ancestor `49a4a2a585f1043abf252f35fba8f94cd5fe100e` / tree
`311e39209fab873282e66f5736aa76d6d8923ca4`. PM2A still classifies actual
provider order scope as `CURRENT_PROVIDER_ORDER_SCOPE_UNQUALIFIED`; see the
[PAR4 brokerage qualification](arch152-pm-par4-brokerage-qualification.md).

The observer reuses the local pure schema qualifier and the public lazy
`open_robinhood_client` function. The qualifier accepts the existing five-tool
read allowlist, handles both camelCase and Python SDK snake_case schema and
cursor attributes, hashes bounded closed schema shapes, and returns only
allowlisted facts. The new observer keeps the client private behind a
`list_tools`-only adapter. It does not import or call the account-read transport
or any tool dispatcher.

## Public source review

The external material was inspected at immutable revisions for schema and SDK
compatibility only. No external code was run or copied into the repository.

- [Robinhood for Agents, commit `16b3d800e7f29e9d450f45663d054a7b5adcd4b3`](https://github.com/kevin1chun/robinhood-for-agents/tree/16b3d800e7f29e9d450f45663d054a7b5adcd4b3), is a third-party repository under its [MIT license](https://github.com/kevin1chun/robinhood-for-agents/blob/16b3d800e7f29e9d450f45663d054a7b5adcd4b3/LICENSE), license blob `7ceefaaeb37ba8229d4b826d0090908d3fa2dab2`. Its [captured official tools file](https://github.com/kevin1chun/robinhood-for-agents/blob/16b3d800e7f29e9d450f45663d054a7b5adcd4b3/docs/official-mcp-tools.json) is blob `c100e9b5c21dcfef8dc2d48d41d6d16ee69966b4`; it records 76 tool definitions. The reviewed [tools tests](https://github.com/kevin1chun/robinhood-for-agents/blob/16b3d800e7f29e9d450f45663d054a7b5adcd4b3/__tests__/server/tools.test.ts) are blob `41e0d1ad544ba907b44165f32e1796c7815cbce8`. The captured equity-order schema has a required `account_number`, optional opaque `cursor`, and no account-number echo on order rows. It is source evidence about a capture, not this application's provider response or an account-wide retention guarantee.
- [MCP Python SDK, commit `77001c96f9507be0f4d009b83210a384a5e08bda`](https://github.com/modelcontextprotocol/python-sdk/tree/77001c96f9507be0f4d009b83210a384a5e08bda), is under its [MIT license](https://github.com/modelcontextprotocol/python-sdk/blob/77001c96f9507be0f4d009b83210a384a5e08bda/LICENSE), license blob `3d48435454b105021b4f777c11b6b07d8d2ffea`. Its [tool and list-result types](https://github.com/modelcontextprotocol/python-sdk/blob/77001c96f9507be0f4d009b83210a384a5e08bda/src/mcp/types.py) use Python attributes `input_schema`, `output_schema`, and `next_cursor`; the [cursor tests](https://github.com/modelcontextprotocol/python-sdk/blob/77001c96f9507be0f4d009b83210a384a5e08bda/tests/client/test_list_methods_cursor.py) exercise cursor forwarding and results. The existing qualifier supports those aliases alongside wire-style names. This is compatibility evidence only.
- [siropkin/robinhood-ai-trading-bot, commit `1a778749cfbe92c7ab9444b12e3cc73587533ade`](https://github.com/siropkin/robinhood-ai-trading-bot/tree/1a778749cfbe92c7ab9444b12e3cc73587533ade), is under its [MIT license](https://github.com/siropkin/robinhood-ai-trading-bot/blob/1a778749cfbe92c7ab9444b12e3cc73587533ade/LICENSE), license blob `4262dfaf5129ae9f8059ef21fe727fe321193377`. Its configuration and trading entry points were reviewed only as a comparison; this commit has no test directory. Its authentication and order implementation are not used or adopted.
- Robinhood's official [Trading with your agent](https://robinhood.com/us/en/support/articles/trading-with-your-agent/) and [Onboarding an external agent](https://robinhood.com/us/en/support/articles/onboarding-an-external-agent/) pages describe the official Trading MCP and the agent permission model. These documents do not establish the actual schema or retention semantics observed by this project.

The new tests use synthetic SDK-shaped objects derived from the captured public
schema shape. They do not load the capture, execute third-party code, authenticate,
or contact Robinhood.

## Future operation boundary

The only future operation introduced here is
`trading_bot.portfolio_manager.metadata_observation.run_pm2a_metadata_observation`.
Its call shape is:

```python
from trading_bot.portfolio_manager.metadata_observation import (
    run_pm2a_metadata_observation,
)

result = run_pm2a_metadata_observation(
    attempt_id="<new-lowercase-hex-attempt-id>",
    expected_source_head="<independently-accepted-git-head>",
    expected_source_tree="<independently-accepted-git-tree>",
    oauth_factory=reviewed_one_shot_oauth_factory,
)
```

This is a design for a future separate review. The function was exercised only
with a fake session in tests; the production operation above was not invoked.
The attempt ID must be exactly 32 lowercase hexadecimal characters; the
accepted source HEAD and tree must each be exactly 40 lowercase hexadecimal
characters. The supplied OAuth factory is a separate review input.
The caller cannot choose a worktree, branch, origin, custody path, or account
fingerprint. Preparation is internally bound to the existing canonical PM2A
feature worktree/ref and origin, requires a clean exact source, verifies remote
feature/develop ancestry, and evaluates both FEATURE and PROSPECTIVE_DEVELOP
authority contexts before reserving an attempt.

The fixed bounds and terminal behavior are:

- One reservation consumes the attempt ID before any OAuth-factory or session
  attempt. Reservation bytes are create-once under
  `F:\AI\temp\arch152-pm2a-metadata-attempt-<attempt_id>`. The record contains
  source identity and fixed reservation metadata, with no account fingerprint.
- The metadata facade rechecks the create-once `attempt.json` using a bounded
  16 KiB read, file identity and reparse checks, exact SHA-256, and the closed
  metadata reservation shape before provider entry and evidence write. Missing,
  replaced, aliased, malformed, or mismatched custody fails closed.
- At most one existing lazy Robinhood session is opened. The private adapter
  exposes only awaited `list_tools`; it has no `call_tool` or read dispatch
  path. There are at most 20 `tools/list` call attempts, one page per call.
- The asynchronous session/list phase has a 60-second deadline; each list
  request is bounded by 10 seconds and the remaining total time. The current
  fixed SDK transport also configures its HTTP client with a 60-second timeout.
  Source authority checks are synchronous and outside this provider deadline.
  The supplied synchronous OAuth factory is also not preemptible: if it returns
  after the deadline, the observer records an ambiguous timeout and does not
  open the provider session, but the caller must ensure the factory returns
  promptly. The list-page ceiling is enforced before each attempted call,
  including after failures. A deadline, failed session/request, or cancellation
  is ambiguous and never retried.
- Persisted schema evidence contains schema hashes and sanitized facts only:
  shape completeness, account-argument/echo classification, cursor-argument /
  response classification, page count, pagination completion, and a quarantined
  unallowlisted-tool count. It stores no raw schema, descriptions, account data,
  order rows, credential material, or unallowlisted tool names.
- Every result retains
  `CURRENT_PROVIDER_ORDER_SCOPE_UNQUALIFIED`, zero dispatch counters, and
  `CONSUMED_ON_RESERVATION` / `automatic_retry=FORBIDDEN`. A duplicate attempt
  ID is rejected. A malformed cursor/schema or exhausted page cap produces
  incomplete or malformed evidence; it never falls through to account reads.

The future operation must receive its own exact source review and separate
authorization before a real OAuth factory is supplied. Metadata capture alone
cannot establish row-level account binding, old-order retention, all-source
coverage, or order completeness.

## Fake-only verification

`tests/portfolio_manager/test_metadata_observation.py` covers one-session
pagination, the 20-page ceiling, schema/echo/cursor classifications,
malformed/repeated cursors, request and total timeout ambiguity, consumed/no-retry
behavior, zero dispatch, sanitized evidence, and source/custody rejection before
the fake `tools/list` callable. `tests/portfolio_manager/test_qualification_attempt.py`
retains the existing PM2A custody regressions.

Focused command used the canonical interpreter and a fresh external evidence
root per run:

```powershell
$guid = [Guid]::NewGuid().ToString('N')
$testRoot = "F:\AI\temp\pmpar5-brokerage-focused-$guid"
$env:PYTHONPATH = 'F:\AI\worktrees\ai-trading-bot-pm-par5-brokerage-metadata\src'
& 'F:\AI\ai-trading-bot\.venv\Scripts\python.exe' -B -u -m pytest `
  -p no:cacheprovider --basetemp $testRoot `
  tests/portfolio_manager/test_metadata_observation.py `
  tests/portfolio_manager/test_qualification_attempt.py -q
```

No real Robinhood access, account/order reads, mutation, full local certification,
publication, merge, or production action is part of this checkpoint.
