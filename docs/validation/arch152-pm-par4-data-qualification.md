# Architecture 152 — PM-PAR4 Data Qualification and Eligibility

**Status: metadata-only inventory complete; no new data/provider operation or strategy evaluation performed.**

Review date: 2026-11-29. The inventory is bound to startup commit
`0cb5cfdfe1e4862975b4d2d73511da70c108fa8b` / tree
`891058359330dc2dd6fa14f6c29f969a41f199c0` and its exact tracked
`AGENTS.md`, workflow, project status, handoff, and predecessor documents.
The working branch is `codex/pm-par4-data-qualification` at the same commit
and tree.

## Decision

There is one metadata-confirmed technical/custody candidate: Architecture
148's sparse QQQ/TQQQ/SQQQ OPEN dataset. Reuse for this distinct PM-PAR4 purpose
is **conditional**, because no independent evidence establishes that the
retained Alpaca entitlement/license permits this reuse and local retention.
Do not open its content until those rights are established. Architecture 150
D1R also has accepted sparse OPEN custody metadata, but its D1R source exposes
no strategy P&L path, its original G1 discovery/validation invocations are
consumed, and no distinct-purpose reuse rights were established; do not reopen
that campaign. The Architecture 147 data contract is complete, but this
inventory could not bind an exact eligible dataset/custody identity.
Architecture 146 has a usable published XNYS calendar authority but no
accepted price-data custody.

No PAR4 strategy evaluation is ready to run. The current repository has no
licensed, source-versioned S&P 500 TOTAL_RETURN series or benchmark manifest.
The recommended exact benchmark target is official S&P DJI **S&P 500 Total
Return (USD), SPTR**. Its rights, local retention permission, history and
correction lineage are not established here. Do not substitute SPY, adjusted
ETF prices, index constituents, or the FRED `SP500` price series.

Only non-price metadata was used for A148 and A150: their accepted
`evidence.json` files and the documented source/custody records. Their
`dataset.json` and `custody-evidence.json` payloads were not opened. No price
bars, result rows/reports, final-holdout bytes, Arch149 material, or the
PAR3-associated manifestless `dataset.json` were opened. No broker/provider
request, credential read, SEC attempt, reservation, or strategy evaluation
occurred.

## Dataset eligibility and reuse boundary

| Source | Exact metadata and scope | PAR4 disposition |
|---|---|---|
| **Arch148 sparse OPEN** | Dataset `0308b694-c718-5b1a-a51c-9fcc4516bb81`, semantic SHA-256 `0ba8b2437ef27a98fc48855aa8bb8d27ca3cdc0f2888e214305dde760686dbe0`; custody `dbcced6a-b4cc-5d36-a33b-5e6df3d82baa`, SHA-256 `93db9a9163cf445fdfd61abe68559196d240b09c1c9b70cdc0f7f452e3e8708b`; accepted requalification evidence SHA-256 `bdad3ab1f387617e2cef35644680e397c94d113f77f48cc242857151b352788d`; sparse baseline SHA-256 `38cbba9beae664c675670af1ad96e86a56df2a9060c6cb924c1ad51ea4f9b85f`. QQQ/TQQQ/SQQQ, 5-minute, SIP/USD, `adjustment=all`, `asof=-`, XNYS, OPEN `[2016-01-01, 2024-01-01)`. Exactly 156,396 scheduled slots per symbol: QQQ 156,379 observed; TQQQ and SQQQ 156,376 each. There are 17 missing slots common to all three and 23 in the union. No bars are filled or interpolated. | **Conditional technical/custody candidate, not reuse-authorized for PM-PAR4.** The existing record does not prove that the retained Alpaca entitlement/license permits this separate research purpose or local retention. Keep content closed until that rights evidence and exact artifact admission are independently established. The old dense B1 contract remains failed and unchanged. The earlier B2-B `PAGE_LIMIT_REACHED` attempt and later completed acquisition that failed dense qualification (`QUALIFICATION_BAR_COUNT_MISMATCH`) are separate consumed failures; neither may be resumed or retried. Do not reopen the prior consumed OPEN research campaign. `FINAL_HOLDOUT` starts 2024-01-01 and remains sealed. |
| **Arch150 D1R sparse OPEN** | Dataset `ff5a3847-09c2-5902-b174-9e77eebf7d53`, semantic SHA-256 `0070a5c0cfa5cd7878253d93bc0895b46da28d8b5e2a71395e66ce904b3f85dd`; custody `21e121dc-a9da-538f-bc88-c15fe7ea7f50`, semantic SHA-256 `5b6ac554eda73b588f2f6d664c14e5c7fca3c151966cb546c17621d0c7e6ad83`; evidence `c31bb29d-3d53-5e2f-a01f-55a42ec96295`, semantic SHA-256 `e58a6e5d95c44b33eb34311f705e6cc26982120689f98ddb207768dc304b4ecd`. Metadata artifact `F:\AI\temp\arch150-d1r-offline-requalification-a46c4ad1-4287-4e51-8741-0316f784f1de\evidence.json` is 1,476 bytes, SHA-256 `1e481ac8d9f48f6c3f4ce6c9c4a49325e7e63ae2021d03f9c600278f37e9e528`. The source contract is SPY/QQQ one-minute SIP/USD, `adjustment=all`, `asof=-`, XNYS, OPEN `[2016-01-01, 2024-01-01)`. Each symbol has 781,980 scheduled slots; SPY has 781,876 observed / 104 missing and QQQ has 781,865 observed / 115 missing; common/union missing counts are 64/155. No synthesis. 2024+ is sealed. | **Custody-qualified sparse metadata, not an available PAR4 evaluation route.** The original D1 acquisition (`a8d5975b-a3e9-4917-a8a8-2809e191fa20`; dataset `6085afed-b870-59d7-9c0d-407db940777b`, SHA-256 `70bf65d5b5c8726285215ed8337ae06bfaac8371cdb07b5dfd625ed800a96e23`) is `BLOCKED / MISSING_EXPECTED_SLOT`. The first D1R offline invocation was consumed at output creation and produced no sparse artifacts. The corrected D1R successor is accepted as sparse custody, but its source provides no strategy P&L path and the Arch150 G1 discovery/validation invocations are already consumed. Do not reopen them. Any new evaluator/campaign requires a separate source-bound review and the same OPEN-only boundary. |
| **Arch147 daily ETF** | Frozen source contract: SPY, QQQ, IWM, EFA, EEM, TLT, GLD, PDBC; daily bars over `[2016-01-01, 2024-01-01)`; `ALPACA_ALL_ADJUSTED_PRICE_V1` means split-adjusted price/volume plus cash-dividend and spin-off price adjustments. It is **not** an exact total-return series and has no specified dividend-reinvestment formula. | The validation record marks acquisition and the fixed campaign complete, but the reviewed current docs do not provide a usable exact dataset/custody identity. The only A147-associated local candidate identified by the PAR3 inventory is manifestless and explicitly quarantined. Do not inspect it. A147 cannot be handed to B as an admitted dataset until an exact non-price manifest/custody record is independently established. |
| **Arch146** | The v1 design partitions full coverage `[2016-01-01, 2026-10-24)` into DEVELOPMENT `[2016-01-01, 2020-01-01)`, WALK_FORWARD `[2020-01-01, 2024-01-01)`, and FINAL_HOLDOUT `[2024-01-01, 2026-10-24)`. The accepted `nyse-published-regular-sessions-2016-2026-v1` is calendar metadata, digest `7129170764896ad87c8110ec83523c234149393ae53739fed3764ed371ade6e1`. | **No admitted price rows.** The accepted-custody admission set is empty. The latest documented read-only host observation was `HOST_UNKNOWN / BLOCKED`, with no authority for acquisition or OPEN-parent creation. The calendar authority is usable as session metadata only; it is not a price dataset or snapshot. |
| **`desktop-v1` snapshot** | Snapshot `cf9cb708-89ab-589f-a75c-add17dba25a4`; OPEN manifest `19ac19ef-aeed-5fcd-a3ee-7e55cec15796`; one SPY daily PRICE_RETURN series for `[2016-01-01, 2024-01-01)`, with holdout boundary at 2024-01-01. Acquisition status is `MATERIALIZED_AWAITING_INDEPENDENT_ADMISSION`. | **Ineligible now:** admission is pending, the universe is one symbol, and it does not supply the required S&P 500 TOTAL_RETURN comparator. |
| **Arch149 / final holdout** | No content or result identity inspected for this review. | Sealed and excluded. |

The machine-readable dataset manifest mirrors the identities, bounds and
dispositions above: [arch152-pm-par4-data-eligibility.json](arch152-pm-par4-data-eligibility.json).

The A148 non-price requalification metadata also commits normalized artifact
counts, lengths and SHA-256 digests, without opening those artifacts:

| Symbol | Bars | Bytes | SHA-256 |
|---|---:|---:|---|
| QQQ | 156,379 | 10,379,623 | `c7d5a52f5b2aba5ead60b6f85313890c0c93ee191b5ccb909eb1af306e686f92` |
| TQQQ | 156,376 | 10,046,801 | `c3242825b0777978c1c4f2377ca83b73eb8eb2fe26bec14c0bdf808af0b93055` |
| SQQQ | 156,376 | 10,976,573 | `60194d5c40d0f9ab2c95259ec021be33b45e16d3ace478b6bcee5161f7005ae8` |

## S&P 500 TOTAL_RETURN benchmark

No exact benchmark source or rights grant was selected in the PAR3 plan. The
recommended target is the official S&P Dow Jones Indices S&P 500 Total Return
Index, `SPTR (USD)`, the gross total-return variant. S&P identifies SPTR as the
S&P 500 Total Return index and distinguishes it from SPX price return. S&P's
methodology explains that total-return index levels incorporate reinvested
dividend income. See the [official S&P index data licensing page](https://www.spglobal.com/spdji/en/about-us/data-index-licensing/),
[SPTR identifier](https://www.spglobal.com/spdji/en/documents/additional-material/sp-risk-control-indices-parameters.pdf),
and [return-type explanation](https://www.spglobal.com/spdji/en/research-insights/index-literacy/methodology-matters/).

This is a **conditional source recommendation, not an acquired or currently
usable series**. S&P's posted terms limit data use and prohibit copying or
storing index data without express prior consent; a written license must cover
internal research/backtesting, local raw/normalized custody and retention,
derived metrics, and the intended non-redistributed reports. The licensed
delivery must supply the exact SPTR USD variant, daily close values, version
and correction lineage, publication timing, historical coverage, currency,
precision, and retention period. The [current S&P terms](https://www.spglobal.com/spdji/en/documents/legal/dow-jones-indexes-terms-conditions.pdf)
and [data licensing description](https://www.spglobal.com/spdji/en/about-us/data-index-licensing/)
do not establish that this workspace has such a license.

Official licensed SPTR USD daily delivery is the preferred smallest benchmark
because it is one index series rather than a reconstructed portfolio. The
actual quote, current entitlement, and availability of an archived, versioned
2015-12-31 through 2023-12-29 history are unresolved. No price is assumed and
no vendor has been contacted. Any later acquisition would require a separately
reviewed request bound for one offline daily-close payload plus its signed or
otherwise source-authenticated manifest, limited to the specified OPEN history
and the single 2015-12-31 baseline close; no 2024+ values. This review made zero
benchmark requests.

If a future license and file delivery are separately authorized, qualify in
this order before any price row is parsed: (1) verify the executed license and
entitlement cover SPTR USD gross total return, historical research, derived
metrics, raw/normalized local custody, retention duration, and report use;
(2) inspect only the source-authenticated manifest and delivery receipt for
index identifier/variant, currency, frequency, exact date bounds, version or
as-of, publication and correction lineage, precision, session-close convention,
entitlement scope, payload byte length, and SHA-256; (3) compare manifest
coverage against the published XNYS OPEN session set, including the one
2015-12-31 anchor and excluding every date from 2024-01-01 onward; (4) verify
the payload hash and schema against the accepted manifest without opening rows;
and (5) only after independent rights and artifact admission, parse the OPEN
rows under a separately frozen campaign. Any missing license term, source
authentication, version/correction field, required session, or hash is a
precondition failure: retain the delivery closed and do not substitute or
repair values.

Once rights and source evidence exist, freeze the comparison as follows:

- Use official SPTR USD close levels indexed to the exact XNYS session date;
  regular closes are at 16:00 America/New_York and the source calendar's
  early-close sessions use their actual 13:00 close.
- Compare daily NAV on the same XNYS close calendar with
  `SPTR[t] / SPTR[t-1] - 1`. Dividends are already in SPTR; do not add them a
  second time. Do not carry or interpolate missing benchmark closes. A missing
  required close makes that interval unavailable and blocks the affected fold.
- Bind the exact same evaluation start/end and development/validation folds as
  the portfolio manifest. For an OPEN interval beginning in 2016, include only
  the pre-window 2015-12-31 SPTR close as an explicit baseline anchor if needed
  to compute the first close-to-close return. No 2024+ benchmark or portfolio
  material may be opened for this qualification.
- If intraday candidate results need an intraday benchmark, obtain a separate
  licensed frequency/version contract; do not assume daily SPTR supports
  intraday alignment.

FRED's `SP500` is explicitly a price index without dividends, and its page
states reproduction limits, so it fails the TOTAL_RETURN and custody
requirements. SPY, `adjustment=all` ETF data, current constituents, and
reconstructed constituent returns are not substitutes. See the [FRED series
description](https://fred.stlouisfed.org/series/SP500/downloaddata.2).

## Alpaca qualification reuse and smallest next operation

The accepted PAR3 market-data plan is a design only; it grants no provider
request or credential authority. Reuse its **maximum 10 HTTP/SSE GETs plus one
separate WebSocket envelope**, unchanged:

1. At most two AAPL daily-bar session queries and two corresponding bounded
   close-window trade queries for a normal and early-close session.
2. At most three AAPL daily-bar adjustment comparisons (`raw`, `split`, `all`)
   over the predeclared 2020 split/dividend window, limit 20, no pagination.
3. At most one corporate-actions REST GET for the exact known split; if it
   qualifies, at most two bounded corporate-actions SSE replays (the second is
   conditional on a complete first replay with cursors).
4. One separate AAPL WebSocket observation at most 30 minutes, 10,000 messages
   or 10 MiB, whichever comes first. No reconnect, resubscription, rollover or
   date extension.

Current public Alpaca docs establish that `feed=sip` is the consolidated
all-U.S.-exchange feed; the historical bars endpoint supports bars from 2016
and explicit `currency=USD`, `asof=-`, ascending order and pagination. Public
plan docs distinguish Basic IEX real-time from SIP access, while historical
queries can have different entitlement behavior. The account's actual product
entitlement is unknown, so do not infer it from a successful-looking plan
description or probe credentials. Confirm the exact account/product and the
selected SIP feed before any request. See [historical bars](https://docs.alpaca.markets/us/reference/stockbars),
[market-data plans](https://docs.alpaca.markets/us/docs/about-market-data-api),
and [historical data](https://docs.alpaca.markets/us/docs/historical-stock-data-1).

The historical `adjustment` enum means `raw` = unadjusted, `split` = split
adjustments to price and volume, and `all` = split, cash-dividend and spin-off
price adjustments. `all` does not establish a total-return reinvestment
methodology. Alpaca's current API changelog now describes `adjustment` as an
array serialized comma-separated; the accepted one-value requests remain
`raw`, `split`, or `all`. Do not treat revised historical values as immutable
versions.

The public real-time stream documents late-trade `updatedBars` and automatic
trade correction/cancel-error channels, but its historical bars endpoint has
no immutable bar-version selector. A live correction message or local receive
time is not a source first-publication witness. The corporate-actions REST
endpoint also says availability may be delayed and creation times are not
guaranteed. Its SSE stream exposes insert/update/delete, a stable action ID,
monotonic event IDs and an `at` time when the stream emitted the event; `at` is
not proof of first public availability. A bounded replay can test one chain,
not six-year retention/completeness. See [live stock stream](https://docs.alpaca.markets/us/docs/real-time-stock-pricing-data),
[corporate-actions REST](https://docs.alpaca.markets/us/reference/corporateactions-1),
and [corporate-actions SSE](https://docs.alpaca.markets/us/reference/subscribetocorporateactionseventssse).

Alpaca's customer agreement restricts market-data reproduction, distribution,
sale and commercial exploitation without written consent. It does not establish
the exact historical raw-response retention/custody right required by this
plan. Before any request, document the current account's SIP entitlement and
written rights for local raw-page and normalized-data retention, the relevant
exchange/SIP terms, and a provider statement covering 2020 corporate-action
replay retention/completeness. Also preflight the exact current endpoint
schema, early-close session mapping, adjustment parameters, correction history
and source publication evidence. The plan's 2026-11-27 13:00 ET early close and
2026-12-24 13:00 ET WebSocket window agree with the [NYSE 2026 calendar](https://www.nyse.com/trade/hours-calendars).

**Smallest next operation:** assemble this documentary entitlement/rights/
retention precondition packet without credentials or API calls. If any fact is
missing, stop before the first request and classify
`OBSERVATION_BLOCKED_PRECONDITION`. Do not widen the sample or plan, paginate,
retry, or issue a benchmark request.

## SEC timing alternatives and preserved contract

The preserved direct measurement is not ready for an SEC attempt. The C3
post-intent source checks took 12.962 and 12.868 seconds warmed, 25.830 seconds
combined. A cold pre-timer pair took 22.025 seconds. The timer starts after
attempt reservation; the measured post-intent pair omitted remote-reference
checks, transport, parsing and custody. Therefore only 4.170 seconds of the
shared 30-second acquisition budget remained, and the 10-second combined
post-intent authority target was exceeded by 15.830 seconds. These findings
remain `NO-GO`.

| Alternative | Concrete bound and measured headroom | Cost, trust, latency, and failure tradeoff |
|---|---|---|
| Increase only the shared deadline | For example, 45 seconds shared; keep each socket operation capped at 10 seconds and the existing 10-second combined post-intent authority target. The 25.830-second measured authority pair still exceeds that target by 15.830 seconds, so the candidate fails the unchanged hygiene contract. Against 45 seconds, only 19.170 seconds remain after the measured pair for all omitted work, but that arithmetic does not cure the 10-second authority violation or prove the reference checks, transport, parsing, and custody fit. | Lowest code change, but it only waits longer and increases attempt latency and exposure to hangs. It preserves trust checks but does not solve the measured contract violation. Per-operation socket timeouts and zero retry remain necessary; ambiguity still consumes the attempt. Reject as a timing fix. |
| Replace both limits after separate review | Illustrative candidate only: 45 seconds shared, each socket operation capped at 10 seconds, and at most 30 seconds combined for the same post-intent authority group; retain two GETs maximum and zero retry. The observed 25.830 seconds would leave 4.170 seconds inside the proposed authority cap and 19.170 seconds inside the shared budget for all omitted work, including other authority checks, transport, parsing and custody. It is not evidence that those omitted steps fit; exact fresh-process full-path timing would still be required. | This is a real contract change requiring explicit architecture/security review. It avoids removing checks but accepts longer authority latency, greater in-flight exposure, and more time before a failure is surfaced. The shared monotonic deadline bounds the multi-operation attempt; each 10-second socket-operation cap does not bound the total attempt delay. Timeout, stale authority, source drift, or partial consumption still terminate the attempt without retry. |
| Retain the evaluator and measure/optimize it | Keep the current 30-second shared monotonic deadline / 10-second cap per socket operation / 10-second combined post-intent authority contract. First run a source-only, fresh-process timing study with per-stage attribution; a timing-only candidate may measure an optimization but cannot relax or skip any authority predicate. Current 25.830 seconds is 15.830 seconds over the combined target and leaves only 4.170 seconds of the shared budget before omitted work. | Lowest trust/security cost because it adds no new trust root, signed prequalification credential, or stale-record decision; it preserves immediate current-source, revocation, plan/custody, and attempt checks. Engineering cost is uncertain until per-stage data shows whether local evaluator overhead can be reduced. If the complete path remains too slow, fail closed under the present contract. This is the recommended first step. |
| Prequalify immutable evidence, then keep an immediate seam | Candidate for later design only. Move only expensive immutable source/input/report/CI evidence reconstruction before durable intent, bind its result to exact source/ref, plan, custody, and intended attempt, then preserve the immediate current-source generation, trust, fresh revocation, exact plan/custody/attempt/ordinal, consumed marker, effect authorization, deadline, and invalidation-fence checks. Under the present contract, all post-intent authority work must still be at most 10 seconds. | More implementation and review work than evaluator-only optimization: record format, exact bindings, invalidation, expiry, race handling, and audit need tests. It can reduce repeated post-intent work without delegating trust to an issuer, but it introduces stale-prequalification and check/use races unless the immediate seam catches every change. Missed invalidation or a stale record must fail closed and consume the attempt. This is simpler than full C4 only if it reuses existing authority and adds no new issuer/trust root; prove the cut and race behavior before code. |
| Full issuer-backed C4 | No numeric deadline change implied. C4 would add an issuer-backed signed record, trust/revocation and source/input-closure proof, plan/custody/attempt binding, durable marker, effect authorization and immediate seam. The 25.830-second measurement does not include the complete C4 path, so its latency and headroom are unknown. | Highest implementation and security-review cost; adds issuer key lifecycle, signature verification, revocation freshness, record issuance/verification, and more fail-closed states. It can provide stronger externally attestable authorization, but creates key compromise, revoked/stale record, malformed or mismatched binding, and issuer availability failure modes. It is neither required to optimize the current local evaluator nor a timing bypass. A C4 PASS still does not grant an effect by itself. |

**Recommended bound:** keep the 30-second shared monotonic deadline, each
socket operation capped at 10 seconds and the whole-attempt combined post-intent authority
target at or below 10 seconds. Retain two GETs maximum, exact ordered request
identity, current source and authorization identity, fresh revocation state,
immediate pre-dispatch revalidation, durable one-shot attempt/ordinal identity,
coherent invalidation, fail-closed timeout and zero automatic retry. Any
source, reference, revocation, record, plan, custody, attempt, deadline or
partial-effect ambiguity terminates the consumed attempt. Do not reserve an
attempt, access SEC, implement production C4 substitution, or change these
numbers from this metadata/design review.

The smallest next SEC work is a source-only, fresh-process timing study of the
existing evaluator contract, with per-stage timings and a deterministic
measurement of the *entire* post-intent path against the unchanged 30/10/10
limits. Only after that evidence should a timing-only evaluator optimization or
prequalification/immediate-seam candidate be selected for separate review. The
measurement must include current and remote source/reference/revocation checks,
transport, response parsing, custody, deadline enforcement, and all failure
paths; it must use no SEC request and reserve no attempt. No production runtime
change or contract widening is part of this review.

## Next data milestone

Keep strategy evaluation stopped until an exact benchmark license/data
manifest, distinct-purpose Alpaca data-reuse rights and source/custody
admission are available. Strategy B can freeze its planned daily eight-ETF
campaign, but its Arch147 data contract remains unmet: no exact admitted
artifact identity was established. A148 remains only a conditional technical
candidate. Do not open its price rows or report any result until the lawful
benchmark, reuse rights, exact artifact admission and costs/calendar/fold
policy are bound. The next Alpaca qualification step is documentation-only
entitlement/rights/retention preflight; the next SEC step is source-only
timing/design work. Neither step issues a protected request.
