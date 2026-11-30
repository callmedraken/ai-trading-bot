# Architecture 152-PM-PAR3-Data — Bounded Qualification Plan

**Status:** PREPARED, NOT AUTHORIZED. This document specifies one finite
read-only Alpaca qualification campaign for a later separately reviewed
operator boundary. It authorizes zero provider calls now. No credentials,
subscription change, SEC access, account read, broker action, or production
effect is part of this checkpoint.

## 1. Qualification target and stop state

Reuse `src/trading_bot/market_data/alpaca_daily_snapshot.py`,
`src/trading_bot/portfolio_manager/market_data.py`, and the existing PM2C
evidence contracts. The current adapter is a one-session RAW SIP/USD path. It
does not implement adjusted-series acquisition, market-action replay, historical
bar-version retrieval, or a benchmark-index series.

The future observation is limited to whether the selected Alpaca product can
support the exact contracts in
[`Architecture 152-PM-PAR3-Data`](../architecture/152-pm-par3-data-qualification-and-c4.md).
It is not a source-wide certification. A missing entitlement, endpoint/schema
drift, unexpected pagination, absent version/publication witness, incomplete
replay, or changed observation bound stops the attempt. There is no automatic
retry or wider search.

The current source/offline campaign performs no market, SEC, Sharadar,
credential, broker, account, AI-provider, or production-scheduler operation.
The records below are a plan only; none of the listed request counts have been
consumed.

## 2. Fixed sample and request bounds

Before any request, a separately reviewed owner must verify and freeze the
current provider schema/parameter contract, selected product entitlement,
storage rights, and a primary-source retention statement covering the
2020 corporate-action replay window. The repository and public endpoint docs
do not establish that six-year replay retention or the selected product's
entitlement. If any prerequisite is missing, stop before all provider calls
and record `OBSERVATION_BLOCKED_PRECONDITION`; do not probe credentials or use
a provider error as a substitute for entitlement/retention evidence.

The calls below are an ordered upper bound, not a mandatory batch. Stop at the
first rejection, unexpected page, missing witness, or exceeded cap. Do not
issue later calls after a stop condition.

### 2.1 Session identity and close mapping

Use one symbol, `AAPL`, with the existing Alpaca historical stock-bars and
stock-trades v2 endpoints, explicit `feed=sip`, `currency=USD`, `asof=-`,
ascending order, and no automatic pagination. The `asof` parameter is frozen
only to suppress symbol mapping; it does not select a historical bar version.

| Case | XNYS session | Scheduled regular close | Bar interval (UTC) | Trade window (UTC) |
| --- | --- | --- | --- | --- |
| Normal session | 2026-11-25 | 16:00 America/New_York (21:00Z) | `[2026-11-25T05:00:00.000000Z, 2026-11-26T04:59:59.999999Z]` | `[2026-11-25T20:59:00Z, 2026-11-25T21:01:00Z]` |
| Early close | 2026-11-27 | 13:00 America/New_York (18:00Z) | `[2026-11-27T05:00:00.000000Z, 2026-11-28T04:59:59.999999Z]` | `[2026-11-27T17:59:00Z, 2026-11-27T18:01:00Z]` |

The NYSE 2026 schedule identifies November 27 as a 1:00 p.m. early close;
see the [NYSE holidays and trading hours](https://www.nyse.com/trade/hours-calendars).
The regular-session boundary is checked against that schedule and the
repository's exact session date. The daily bar timestamp is checked as a
New-York-date/session label, not misread as the close instant.

Issue at most two historical-bars GETs to `/v2/stocks/bars`, one per session,
with `symbols=AAPL`, `timeframe=1Day`, `limit=1`, `adjustment=raw`, and the
date bounds shown above. If each bars response is complete, issue at most one
historical-trades GET to `/v2/stocks/trades` for that session with
`symbols=AAPL`, the two-minute trade window shown above, `limit=10000`,
`asof=-`, `feed=sip`, `currency=USD`, and `sort=asc`. AAPL is highly liquid,
including near the close; a non-null `next_page_token` is a foreseeable outcome.
Do not follow a token. Any token means the bounded trade sample is incomplete
and the qualification stops.

Compare the exact daily-bar close with the last eligible close-contributing
trade at or before the scheduled close in the corresponding bounded trade
window, using the documented SIP trade-condition rules. Confirm that a
post-close trade cannot move the regular-session close. The current
[PM2D-A validation record](arch152-pm2d-data-source-capability-and-provenance-qualification.md)
describes the daily-bar condition rules and the missing source qualification;
the [Alpaca historical-trades contract](https://docs.alpaca.markets/us/reference/stocktrades-1)
defines the bounded query and page token. No requirement is added for the
exchange's official auction print. If no eligible trade appears in the
predeclared two-minute window or a page is present, stop without widening the
window; that session mapping remains unqualified.

### 2.2 Split, dividend adjustment, and basis separation

Apple's public record identifies its 4-for-1 split trading on a split-adjusted
basis beginning 2020-08-31 and its cash dividend ex-date on 2020-08-13; see
[Apple's dividend and split history](https://investor.apple.com/dividend-history/default.aspx).
Use one bounded daily-bars query window from New York midnight 2020-08-12
through, but not including, 2020-09-02: `[2020-08-12T04:00:00Z,
2020-09-02T03:59:59.999999Z]`. Cap the response at 20 rows and stop if
pagination is present. The maximum is three `/v2/stocks/bars` GETs for
`symbols=AAPL`, `timeframe=1Day`, `limit=20`, `asof=-`, `feed=sip`,
`currency=USD`, and `sort=asc`, changing only `adjustment` across `raw`,
`split`, and `all`; stop on the first incomplete response.

Verify the selector returned by the provider, the source payload/version
identity, and the basis relationship across the known dividend/split window.
Reconcile `split` to split-only treatment and `all` to the vendor's documented
split/dividend/spin-off adjustment behavior. The `all` selector is not accepted
as a total-return index or total-return methodology by name. The sample
qualifies neither all historical revisions nor other symbols.

### 2.3 One bounded bar-correction capture

The v2 historical-bars path does not provide an immutable data-version selector.
For a correction-shape sample only, predeclare one future early-close capture:
`AAPL`, the SIP stock stream `wss://stream.data.alpaca.markets/v2/sip`, and
the 2026-12-24 12:45–13:15 America/New_York window. Open one authenticated
read-only Market Data WebSocket, subscribe only to AAPL trades, bars,
updated/daily bars and their automatic correction/cancel-error messages, and
close at the earlier of 30 minutes, 10,000 messages, or 10 MiB. No reconnect,
resubscribe, rollover, or date extension is allowed.

If a correction or cancel/error occurs, retain the original/corrected trade
IDs and values, message ordering, raw message digest, and local receive time;
compare the related daily-bar update when present. If no such event occurs,
record `NO_MATCH` and stop. The trade timestamp and local receive time do not
prove the provider's first-public availability time. Without a source-channel
publication witness and retrievable immutable prior bar version, historical
corrected-price facts remain unavailable even if the event shape is observed.

### 2.4 One bounded corporate-action replay

The tracked [PM2D-A qualification record](arch152-pm2d-data-source-capability-and-provenance-qualification.md)
records that the market-data SSE exposes insert/update/delete and replay
cursors, while historical retention, entitlement, first-public timing, and
contiguous replay completeness remain unqualified. The current
[Alpaca event-stream reference](https://docs.alpaca.markets/us/reference/subscribetocorporateactionseventssse)
documents the supported event-type, region, and replay parameters; it does not
establish six-year retention.

Use one known bounded action family and no general symbol scan. First issue at
most one `/v1/corporate-actions` REST GET for `symbols=AAPL`,
`types=forward_split`, inclusive `start=2020-08-27`, `end=2020-09-02`,
`limit=10`, `sort=asc`. Do not paginate. Select only the exact Apple action
whose split/ex-date matches the independent issuer record; an absent, duplicate,
or mismatched action stops the attempt.

If the REST response is complete and yields the exact target, issue at most
one historical SSE replay GET to
`/v1beta1/events/corporate-actions` with
`type=forward_split_corporateaction_event`, `region=us`,
`since=2020-07-30T00:00:00Z`, and
`until=2020-09-02T23:59:59Z`. These emission-time bounds cover the issuer's
public split announcement and the short interval around the split date; they
do not search later years for a revision. This endpoint does not filter by
symbol, so cap the entire stream at 100 events, 2 MiB, or 60 seconds. If any
cap is reached before the `until` close, mark replay incomplete and stop. Preserve
`event_id`, `ca.id`, `event_type`, `action`, `at`, `region`, exact payload
digest, and receive time. Do not treat `at` as first-public time.

Only if the first replay completes within all caps and returns both first and
last event IDs, issue one second replay using `since_id=<first event_id>` and
`until_id=<last event_id>`; do not send `Last-Event-Id`. Require identical
ordered event IDs and canonical event bytes to prove deterministic duplicate
replay and client-side deduplication. Compare the REST projection with the
latest retained SSE state for the selected `ca.id`; verify insert/update/delete
ordering and tombstone semantics if the selected chain contains them. A chain
without correction and deletion cases cannot qualify those semantics. No
same-plan window extension is allowed if the chain lacks them. The event
stream's bounded output alone does not prove complete all-history retention;
that claim also requires provider retention/completeness evidence.

### 2.5 Exact total request envelope and excluded benchmark

The complete candidate observation has a **maximum of 10 HTTP/SSE GETs**:
at most two session bars, two close-window trade queries, three adjustment
queries, one Corporate Actions REST query, and two bounded Corporate Actions
replay queries. The second replay is conditional on a complete first replay
that returns cursor bounds; it is not required or attempted after an early
stop. The plan also permits at most **one** 30-minute AAPL Market Data
WebSocket session under §2.3, only within its separately reviewed observation
scope. No pagination, automatic reconnect, retry, extra symbol, or follow-up
query is permitted. Any required amendment creates a new reviewed plan and
attempt.

No provider is currently selected for the exact S&P 500 total-return index
series, and no license/schema/source-version proof for it is included here.
Therefore this plan sends **zero** benchmark requests. `SPY`, current index
membership, and constituent returns are not substitutes. The benchmark slot
stays unavailable until a source and rights boundary are separately selected
and reviewed.

## 3. Evidence and acceptance decision

For every permitted call, a separately reviewed operator must predeclare the
attempt ID, exact endpoint/schema version, entitlement, request digest, bounded
response/page/stream limits, storage rights, and custody location. Preserve the
response bytes only where the current provider license permits it. Record the
exact request target without secrets, HTTP/SSE/WebSocket status, content type,
response length and digest, provider request/event IDs, page/event counts,
source version and source-publication witness, receipt timestamp, and terminal
classification. Redact credentials and raw authentication headers from all
evidence.

The result must be classified separately for: raw session mapping; early-close
mapping; correction semantics; source-publication availability; action replay
and version completeness; split-adjusted price; all-adjusted price; total
return; and benchmark integrity. Success in one row does not qualify another.
Missing witnesses stay typed unavailable. `NO_MATCH`, `INCOMPLETE`,
`UNQUALIFIED`, and provider rejection are terminal outcomes; no same-plan
retry is allowed.

One symbol, two sessions, one action family, and one correction window cannot
establish broad historical coverage, all symbol/session mappings, complete
corporate-action history, immutable prior bar versions, or the S&P 500 total-
return benchmark. Separate evidence is required for those claims.

## 4. Current completion boundary

This checkpoint prepared the contract and bounds only. It made no SEC,
Alpaca, Sharadar, credential, broker/account, AI-provider, scheduler, or
production request. No observation, qualification record, source mapping, or
benchmark acceptance is claimed. SEC remains NO-GO pending an independently
accepted C4 production authority design and exact combined post-intent timing
evidence at or below 10 seconds. Any eventual real provider observation needs
its own reviewed authorization under the standing exact-bounds rule.

## 5. Provider references checked for this plan

- [Alpaca historical bars](https://docs.alpaca.markets/us/reference/stockbars)
- [Alpaca historical trades](https://docs.alpaca.markets/us/reference/stocktrades-1)
- [Alpaca Corporate Actions REST](https://docs.alpaca.markets/us/reference/corporateactions-1)
- [Alpaca Corporate Actions Events SSE](https://docs.alpaca.markets/us/reference/subscribetocorporateactionseventssse)
- [Alpaca real-time stock data and trade corrections](https://docs.alpaca.markets/us/docs/real-time-stock-pricing-data)
- [NYSE 2026 holiday and early-close schedule](https://www.nyse.com/trade/hours-calendars)
- [Apple dividend and split history](https://investor.apple.com/dividend-history/default.aspx)
