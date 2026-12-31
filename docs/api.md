# Miner protocol and HTTP API

The native API includes diagnostic counts for operators. The public
dashboard, Pages gateway and [regional reader](federation.md) omit
rejected and stale share counts. Protect direct access to the native
origin separately. The reader supports an additional `region` parameter
on miner routes.

Both profiles serve Stratum V1, optional [native Stratum V2](sv2.md) and
the same read-only HTTP interface. The dashboard is at `/` and the Terms
of Service are at `/terms`. The default endpoints
bind to loopback. There is no authentication, authorization or TLS on HTTP.
The data includes payout addresses, agent strings, worker names and session
IDs. Restrict access or use an authenticated reverse proxy.

## Connect a miner

Use `stratum+tcp://HOST:3333` or the configured TLS listener with certificate
verification enabled in the miner. Use a payout address on the configured
network, optionally followed by a dot and a worker name. Examples of the
format are `ADDRESS` and `ADDRESS.garage-1`. A missing suffix becomes `worker`.
Worker names are 1–64 UTF-8 bytes, with no period or blank-only suffix.
Text limits apply to decoded UTF-8 bytes. Controls, bidirectional overrides,
invisible formatting characters and invalid Unicode are rejected. Display
names may contain quotes or angle brackets. Render them as text.
Do not use personal information. Login selects a coinbase output and does
not prove ownership. The server never needs a private key or seed phrase.

Each V1 request is a UTF-8 JSON object followed by LF. CRLF is also accepted.
Send an array for `params` and a signed 64-bit integer or string of up to
128 bytes for `id`. Use the fields `id`, `method`, `params` and optionally
`jsonrpc` set to `"1.0"` or `"2.0"`. Duplicate fields, unknown envelope
fields and nesting deeper than eight containers are rejected. Replies to a
valid envelope carry its ID, `result` and `error`. Notifications and errors
without a valid envelope use a null ID. A typical exchange begins with these requests, substituting a real
address for `ADDRESS`.

```jsonl
{"id":1,"method":"mining.configure","params":[["version-rolling"],{"version-rolling.mask":"1fffe000","version-rolling.min-bit-count":2}]}
{"id":2,"method":"mining.subscribe","params":["MyMiner/1.0"]}
{"id":3,"method":"mining.authorize","params":["ADDRESS.garage-1","x"]}
```

1. Optional `mining.configure` negotiates [BIP 310 version rolling](https://github.com/bitcoin/bips/blob/master/bip-0310.mediawiki)
   before authorization. The available mask is the intersection of requested
   bits, `1fffe000` and bits Core does not require. Unsupported extensions and
   unsatisfied minimum bit counts return `false`. Handle `mining.set_version_mask`
   before applying the next job. Supply at most 16 unique extension names
   and 32 unique option keys, each at most 64 ASCII bytes.
2. `mining.subscribe` returns subscriptions, four bytes of extranonce1 as
   hex and the integer 8 for extranonce2 size. The user agent is limited to
   256 bytes. The optional previous session ID is limited to 128 bytes.
   A null optional agent, previous session ID or authorization password is
   treated as omitted. Present strings are still checked for length and
   control characters.
   `mining.extranonce.subscribe` is acknowledged after subscription.
   This release keeps extranonce1 constant for that connection.
3. `mining.authorize` validates the address and waits for usable Core work
   by returning error 20 until ready. Reconnect to change payout. Password
   `x` uses the configured starting difficulty. A comma-separated `d=1024`
   token sets the initial difficulty and keeps variable difficulty enabled.
   Passwords may contain up to 64 bytes, or 98 for a single `d=` setting.
   Repeated or malformed `d=` values are rejected.
   A single successful `mining.suggest_difficulty` takes a positive numeric
   value and is bounded below by the configured minimum. With the default
   `stratum.suggested_difficulty = "fixed"`, this fixes the assignment for
   the connection. Set `stratum.suggested_difficulty = "initial"` to start
   a new sampling interval while keeping variable difficulty enabled.
4. Successful authorization sends `mining.set_difficulty` and `mining.notify`.
   The ordered notification fields are job ID, word-swapped previous hash,
   coinbase prefix, coinbase suffix, Merkle path, version, bits, ntime and
   `clean_jobs`. Treat job IDs as opaque strings. The server sends the first
   full template including fees. Discard prior jobs on `clean_jobs=true`.
5. `mining.submit` takes the exact login, job ID, extranonce2 (16 hex digits),
   ntime and nonce (8 hex digits each). A negotiated version roller can append
   its version bits (8 hex digits, zero outside the job mask). Difficulty and
   mask are checked against that specific issued job. For legacy clients
   sending six fields without negotiation, only `00000000` is allowed in
   the last field. This leaves the template version intact. A successful response
   increments the accepted count. Only solutions that meet the assigned share
   difficulty earn work credit. A block submission is tracked separately.

By default the retarget interval is four target share periods, or eight
accepted shares after at least one second, evaluated during periodic sweeps.
A rate within half to twice the target keeps the same difficulty. Adjustments
are limited to a factor of four per window. Late work is credited at the
original job's difficulty. Work from a different assignment is excluded
from the current retarget sample. The newest 32 jobs or revisions
are retained for up to five minutes. Duplicate tracking spans revisions.

### Difficulty and block safety

Assigned difficulty ranges from `0.000001` to `65535 × 2²⁰⁸`, approximately
`2.696 × 10⁶⁷`, where the share target is one. Values are parsed as bounded
decimal or exponent tokens of at most 96 bytes. Within the allowed range
they round half up to the nearest millionth. The server rejects values
outside that range before rounding. `5e19` and `50000000000000000000`
both mean 50 exadiff. A requested difficulty controls share accounting.
It cannot increase the difficulty of the Bitcoin network.

An issued job keeps its original assignment. The pool first compares the
header hash with Core's full 256-bit target. It queues a qualifying block
before calculating share credit. A block that only meets the network target
receives zero share credit. Use a decimal or arbitrary-precision parser for
`mining.set_difficulty`. Miners with narrower numeric types may have their
own limits. A miner needs no special configuration to find a high-difficulty share.

### Errors and limits

| Error | Meaning |
|---|---|
| 20 | Malformed request, invalid share or extension, unavailable node, or unsupported method |
| 21 | Stale, unknown or expired job |
| 22 | Duplicate share |
| 23 | Below the assigned difficulty |
| 24 | Unauthorized, invalid payout address or invalid worker |
| 25 | Subscription required |

A frame is limited to 8,192 bytes before LF. More than 64 requests in a
one-second window or more than three malformed requests can disconnect the
client. Authorize within 15 seconds and send traffic before the configured
idle timeout (15 minutes by default). Very slow readers can be disconnected after ten seconds of
blocked writes or on exceeding the 64 KiB output limit. Linux server mode also defaults to
a 180-second [TCP timeout](operations.md#monitoring-and-recovery) for unacknowledged
data. A quiet miner that acknowledges its jobs does not need to submit a
share within that interval. A connection holds
at most 4,096 ordinary accepted hashes for its active jobs. Select a reasonable
minimum difficulty for fast miners.

## Read live and historical data

Use one bodyless HTTP/1.0 or HTTP/1.1 GET per connection with CRLF framing.
HTTP/1.1 requires exactly one Host header. The limit is 8,192 bytes and
64 headers. Use an origin-form path up to 512 bytes. Supply each supported
query parameter at most once. The server rejects transfer encoding, upgrades
and request bodies. The server closes after each request. JSON responses use Unix
seconds unless the field ends in `_us`, hashrates use hashes per second, and
rewards use satoshis. Live statistics update asynchronously. HTTP 400 indicates
invalid input, 404 an unknown route or disabled metrics, and 503 unavailable
data or a full history queue. A valid address with no active session returns
zero live counts and an empty worker list.

```sh
base=http://127.0.0.1:8080
curl -fsS "$base/health/ready"
curl -fsS "$base/health/admit"
curl -fsS "$base/api/v1/pool"
curl -fsS "$base/api/v1/high-scores"
curl -fsS "$base/api/v1/network"
curl -fsS "$base/api/v1/diagnostics"
curl -fsS "$base/api/v1/hashrate?range=7d"
# Set ADDRESS to the payout address used at login.
curl -fsS "$base/api/v1/miners/$ADDRESS/workers?offset=0"
curl -fsS "$base/api/v1/miners/$ADDRESS/hashrate?range=24h"
curl -fsS "$base/api/v1/miners/$ADDRESS/history?range=24h&offset=0"
```

| Path | Response |
|---|---|
| `/health/live` | `{"live":true}` when the HTTP service responds |
| `/health/ready` | `{"ready":true}` when the pool has usable work, otherwise 503. Storage is checked separately |
| `/health/admit` | `{"admit":true}` when suitable for adding load. A 503 signals an operator to hold new traffic |
| `/api/v1/pool` | Process, mining, fee and persistence summary |
| `/api/v1/high-scores` | Up to ten best accepted shares, one per payout address across protocols |
| `/api/v1/network` | Latest template, or `null` before first publication |
| `/api/v1/federation` | Opt-in [local solo snapshot](federation.md#regional-feed), cached every five seconds |
| `/api/v1/federation/scores` | Optional authenticated ranking input for an operator's reader. Never forwarded by Pages |
| `/api/v1/diagnostics` | [Internal only](operations.md#private-diagnostics). Latest broadcast, per-loop counts, rejection reasons, session lifecycle and admission counters. Returns 404 when disabled |
| `/api/v1/blocks` | Up to 100 recorded candidates with submission status, newest first. Use `?before=HASH` for older records |
| `/api/v1/miners/ADDRESS` | Active session totals for one address, plus a page of workers |
| `/api/v1/miners/ADDRESS/workers` | Worker array only |
| `/api/v1/hashrate` | Pool history and best share |
| `/api/v1/miners/ADDRESS/hashrate` | One address's history and best share |
| `/api/v1/miners/ADDRESS/history` | Worker totals for the selected range, including disconnected workers |
| `/metrics` | Prometheus text format when enabled |

### Pool and worker fields

- `sv2_port`, `sv2_host`, `sv2_endpoint` and `sv2_authority` describe the
  optional native V2 listener and public authority key. A zero port means
  that listener is off. Worker `protocol` is `v1`, `sv2-standard` or
  `sv2-extended`. `tls` identifies V1 TLS. V2 uses Noise.

- `version`, `profile`, `network`, `uptime`, `stratum_port` and `tls_port` describe
  this process. A zero TLS port means the second listener is off. A proxy or
  container can expose different ports. On a loopback dashboard `stratum_host`
  and `tls_host` give the explicit bind IPs, including IPv6 brackets. They
  are empty on wildcard binds, disabled listeners and nonlocal web servers.
  `fee_bps` and `fee_address` describe
  the configured operator fee.
- `online` matches readiness. `connected` counts authorized V1 sessions and
  native SV2 channels. `miners` counts distinct payout addresses among them.
  Both include workers that have yet to earn credit.
- `active_workers` counts currently connected sessions and channels with
  positive share credit in the last `active_worker_window_seconds` (300 seconds).
  A worker leaves the count on disconnect or when its last credit reaches
  300 seconds old. Duplicate, rejected and zero-credit submissions do not
  refresh the window. Sessions with the same worker name count separately.
  A slow miner can stay connected for hours between credited shares.
- `accepted`, `rejected` and `best` are since startup
  for the pool and per connected session for the miner. `stale` is a subset of
  `rejected`. The live `hashrate` estimates credited work across five complete
  minutes and the current partial minute. The pool exposes this denominator
  in `hashrate_window_seconds` (300–359). For short tests compare
  `hashrate_60s`, the pool's credited difficulty over the last 60 complete
  seconds multiplied by 2³² and divided by 60. Both estimates include idle
  seconds and can start low. An interval shorter than 60 seconds needs its
  own duration and work totals for comparison. A valid block
  that misses the assigned share target still increments `accepted` and
  contributes zero to hashrate. This is common on private regtest.
- `ipc_enabled` identifies a configured Core mining socket. `ipc_online`
  means it has delivered an initial tip and is connected. `ipc_notifications`
  counts subsequent tip changes received since startup. Initial connections
  and reconnects are excluded. The count can increase even when a long
  poll delivered the job first.
- `storage_ok` requires `local_ok` and, in server mode, `postgres_ok`.
  `queued_events` and `queued_writes` measure pending in-memory events.
  `journal_batches` and `journal_shares` estimate the committed local backlog.
  `missed_events` counts events lost from overloaded queues. `missed_shares`
  specifically counts accepted events lost on the persistence path. Investigate
  any increase. These counters reset at startup.
- `queued_candidates` counts network solutions awaiting submission.
  `dispatch_errors` counts failures to queue or assemble a network solution.
  `retry_bytes` counts bytes reserved for local copies awaiting commit.
  `missed_block_writes` counts recovery copies or status updates the local
  queue could not accept. Check Core and the local journal if either error
  counter increases.
- Address responses contain `address`, `connected`, `active_workers`,
  `active_worker_window_seconds`, `hashrate`, `best`, `accepted`, `rejected`,
  `stale` and `workers`. Counts cover every connected session for the address
  across all pages. Each worker also identifies its `worker`,
  `session`, `agent`, `tls`, `connected_at`, `difficulty`, `difficulty_micro` and `last_share`.
  The latter is zero before its first accepted share. `active` marks a worker
  inside the credit window. `last_credited_share` is the Unix time in seconds
  of its last positive credit, or zero if none. Add `?offset=250` for
  the next page of up to 250 connected sessions. Ordering can change on disconnect.
  `difficulty_micro` is an exact integer string in millionths. Use it when
  JSON numbers are parsed as binary floating point. The dashboard abbreviates
  large values, for example `50E`. Select an abbreviated assignment for all digits.
- The worker history route combines sessions with the same address and worker
  name. It reads retained summaries even when raw shares are disabled. Results
  use the chart's `start`, `span` and `duration`. Each entry in `workers` has a
  `worker` name, `accepted` count, `credited_micro` as an exact decimal string
  in millionths of a difficulty unit, `best` during the range and `last_bucket`
  as the start time of the last populated interval. The dashboard divides
  this work by the full range to estimate average hashrate, including gaps.
  Workers are sorted by name. While `more` is true, increase `offset` by 50.
  All worker offsets must be integers from 0 through 1,000,000.

### High scores

The array contains `rank` (one-based), `best` (display estimate),
`difficulty_micro` (achieved difficulty rounded down to millionths as a
string, or `infinite` for a zero hash), `device` (a short self-reported
family) and `at` (Unix seconds). The public response omits addresses,
worker names, sessions and hashes. Compare ranks directly. Different
256-bit hashes can produce identical rounded difficulties.

The asynchronous writer maintains a bounded list and saves changes with
the current batch in SQLite and, in server mode, through the TimescaleDB
journal. Reads use a cached page. Raw-share expiry leaves these records
intact. Existing worker maxima can seed the ranking on upgrade. When
metadata is unavailable, `at` is zero and the exact value and device are
empty. A storage outage may delay new entries.

### Network and block fields

`height` is the height being mined. `prevhash` is the parent in Bitcoin Core
display order. `bits` is the eight-digit compact target and `target` is the
full 64-digit hexadecimal target in display order. `difficulty` is the network
estimate. `difficulty_micro` is the exact integer string for the network
difficulty rounded down to millionths. Values below one millionth, including
ordinary regtest targets, give `"0"`. `reward` includes all
template fees before the operator split. `transactions` excludes the coinbase.
`generation` is process-local. `template_age` is in seconds. `published_us` is
the wall-clock timestamp at preparation for publication. `build_us` measures
processing since receiving the RPC response. `rpc_us` measures a regular fetch
and is zero when a long poll won. `source` identifies the triggering path.
It can be `longpoll`, `ipc`, `zmq`, `tip`, `periodic`, `submission`,
`recovery` or `retry`. Both IPC and ZMQ trigger ordinary full RPC fetches.

Each block record contains `at`, `height`, `hash`, `address`, `worker`, `reward`
and `status`. Possible statuses include `submitting`, `unknown`, `accepted`,
`orphaned`, `missing-template` and Core rejection reasons. A candidate can
change status after reconciliation. Verify confirmation with your own node.
To continue from a full page, pass the last entry's complete hash as `before`.
The next page excludes that block. An unknown cursor returns an empty array.

### Solo dashboard estimates

The overview computes two estimates from the existing pool, network,
block and hashrate reads. They cover the whole solo pool, independent of
the visible chart range, legend or miner searches.

* **Work since block** sums credited difficulty for completed intervals
  after the latest accepted solo block. A pending or orphaned candidate
  leaves the previous win in effect. The dashboard recovers each interval's
  work as `hashes_per_second × span / 2³²` using the original history values.
  The interval containing the win and the current open interval are excluded.
  The percentage compares that work with current network difficulty. It can
  exceed 100%. Difficulty changes during a round affect this comparison.
* **Recorded work** replaces that figure when an earlier win, missing
  intervals or a retention limit prevents full coverage. The note gives
  the first included interval in local time. With no known win the dashboard
  uses the available 24-hour history. The display is an estimate from
  saved summaries and has no role in validating shares or paying miners.
* **Avg. block interval** divides `difficulty × 2³²` by the mean pool rate
  over six completed ten-minute intervals. Missing samples or zero speed
  leave this estimate blank. At a fixed difficulty each new hash has the
  same chance of finding a block regardless of past work.

For rounds older than the 24-hour chart, the browser can request one older
range and cache it for up to 30 minutes. The 30-day hourly series joins
the ten-minute data on a whole hour. Longer rounds use up to one year of
daily data joined at UTC midnight. The overview uses each interval once.
No extra historical reads are needed on individual miner pages.

### Chart format

Hashrate history returns `start`, `span` and `duration` in seconds, a retained all-time `best`
and ascending `points`. Each point is `[bucket_start, hashes_per_second, shares]`.
Only populated buckets are returned. The estimate uses credited difficulty
times 2³² divided by the whole interval, including a partially filled last
bucket. Pool charts may be cached for ten seconds. The newest address data
can lag until refresh. An outage, retention limit or idle period can leave gaps.

On the pool overview the green **Live** point replaces the open interval's
rate. The one-hour chart uses `hashrate_60s`. Longer views use the same
rolling `hashrate` as the headline. Hover over the point or press End on
the focused chart to see its averaging window. Completed intervals and the
number of accepted shares still come from the history response. Address
charts use only that address's history.

| `range` | Bucket size |
|---|---|
| `1h` | 60 seconds |
| `24h` (default) | 600 seconds |
| `7d` or `30d` | 3,600 seconds |
| `1y` | 86,400 seconds |

Individual raw shares and header verification are available locally through
[the audit command](operations.md#verify-accepted-work).

### Delivery measurements

The optional `pool.instance` identifies the server for API clients. The
dashboard omits this label. Use `pool.stratum_endpoint` and
`pool.tls_endpoint` for the miner-facing TCP and TLS addresses. An empty
display address leaves the host and listener port as the fallback. An older
server may omit `tls_endpoint`. The dashboard only advertises TLS when
`tls_port` is nonzero. `pool.longpoll_enabled` indicates
whether this process reserves a long-running Core RPC. The admission check
also considers storage, connection capacity, queues, missed events and
dispatch errors. Existing miners keep working through a database outage.

In diagnostics, `active` includes sockets awaiting authorization and any
forwarded binary connections. The pool's `connected` counts authorized
V1 sessions and native SV2 channels. `workers_reporting` indicates how many loops have reported the
latest generation. Per-loop counters can lag by one sweep.

- `worker_activity` splits `connected` into four mutually exclusive groups.
  `active` earned credit within `window_seconds`, `expired` last earned credit
  earlier, `uncredited` submitted without earning credit, and `no_submissions`
  has yet to submit. A quiet session alone is insufficient evidence of abuse.
- `sv2_capacity` is the configured channel limit. `sv2` includes active
  sockets, Standard and Extended channels, handshakes, jobs, timeouts,
  errors, share counters and its own `rejections` and `invalid_shares`.
  `last_sent` and `last_us` measure the latest immediate channel writes.
  Forwarded binary sessions stay separate.
- V1 `rejections` groups previous tips, unknown or expired job IDs, duplicates,
  low difficulty and invalid submissions.
- `invalid_shares` breaks down the invalid subset by parameter format,
  login, job ID, extranonce, time, nonce, version, history limit or internal
  failure. A well-formed but unrecognized job ID is a separate rejection.
- `auth_failures` counts initial authorization attempts by reason, including
  requests before subscription, invalid parameters, bad login, password,
  difficulty, worker, address or network, and unavailable work. Retries on
  an authorized connection do not change these totals.
- `login_timeouts` assigns each expiry to one stage. Silent means no
  application bytes. Partial means bytes arrived without a complete line.
  Remaining stages are unsubscribed, subscribed and previously rejected.
- `first_shares` partitions successful logins into sessions waiting now,
  sessions closed without a share and sessions that submitted their first
  accepted share in one of four disjoint intervals. The intervals start
  at 0, 15, 60 and 120 seconds. A retarget never restarts this timer.
- `sessions` distinguishes failed logins, closes before or after login,
  timeouts, protocol limits, output failures and operator returns. A return
  also counts as a close. A peer close and a read error share one counter.
- `refusals` counts sockets rejected at capacity, while offline or under
  event or worker queue pressure.
- `binary_active`, `binary_total` and `binary_failures` describe opaque
  streams and setup or timeout failures. Only the original server can
  report successful V2 authorizations. `binary_pending` counts pending
  upstream connections. `binary_retries` counts TCP redials and
  `binary_recovered` counts connections established after a retry.
- `return_available` is true only when a binary upstream is configured
  and this process has never started a V1 return. A service may be healthy
  and accepting new work after its single return has been used.

`connections` contains the socket count per Stratum loop including pending
authorization. `dropped` accumulates selected admission, timeout and output
failures. It does not count all normal closes. `sent` counts immediate completed
writes in the current `generation`. Polling mid-broadcast can return partial
counts. Blocked writes completed later are excluded. Inspect the denominator
alongside `first_us`, `last_us`, `p50_us`, `p95_us`, `p99_us` and `p999_us`.
Times start at template publication. Percentiles are the upper edge of a
500 µs bucket, capped at the observed end of the broadcast. An overflow bucket
uses that end time. Client receipt needs an independent probe.

### Prometheus

`web.metrics = "auto"` enables `/metrics` on a loopback listener.
`"enabled"` opts in on other interfaces. `"disabled"` turns it off.
All metrics have the prefix `public_pool_`.

| Suffix | Meaning |
|---|---|
| `ready`, `storage_ok` | Boolean gauges, 1 when healthy |
| `admitting`, `active_sockets`, `capacity` | Admission readiness, active sockets and configured limit |
| `rejections_total`, `refusals_total` | Counters by fixed `reason` label |
| `sv2_capacity`, `sv2_sockets`, `sv2_standard_channels`, `sv2_extended_channels` | V2 capacity and active connections |
| `sv2_accepted_total`, `sv2_rejected_total`, `sv2_stale_total` | Native V2 submissions |
| `sv2_rejections_total`, `sv2_invalid_shares_total` | Fixed V2 reason labels |
| `sv2_notification_writes`, `sv2_notification_last_us` | V2 channel delivery for the latest job |
| `session_*_total` | Session and transport counters matching diagnostics |
| `binary_active`, `binary_total`, `binary_failures_total` | Binary forwarding gauges and counters |
| `ipc_enabled`, `ipc_online`, `ipc_notifications_total` | IPC configuration, connection state and tip-change count |
| `connected`, `hashrate` | Live session count and estimated hashes per second |
| `active_workers`, `active_worker_window_seconds` | Connected workers with recent share credit and the rolling window in seconds |
| `hashrate_60s`, `hashrate_window_seconds` | Last complete 60 seconds of pool work in hashes per second and the longer estimate's actual duration |
| `accepted_total`, `rejected_total`, `stale_total` | Process share counters |
| `authorization_failures_total{reason}`, `login_timeouts_total{stage}` | Initial login failures and connection progress at timeout |
| `invalid_shares_total{reason}` | Invalid submissions by category |
| `first_share_waiting`, `first_shares_total{delay}`, `closed_without_share_total` | Waiting now, first accepted shares by disjoint time interval, and unproductive closes |
| `binary_pending`, `binary_retries_total`, `binary_recovered_total` | Waiting for upstream, dial attempts after the initial one, and sessions recovered |
| `v1_return_available` | One when the configured migration listener can still perform the one-time return |
| `dropped_total`, `dropped_events_total`, `unsaved_shares_total` | Socket failures, queue losses, persistence losses |
| `queued_events`, `queued_writes`, `journal_batches`, `journal_shares` | Backlog gauges |
| `queued_candidates`, `retry_bytes` | Pending network solutions and memory reserved for recovery copies |
| `dispatch_errors_total`, `missed_block_writes_total` | Block dispatch failures and missed recovery writes |
| `notification_writes`, `notification_first_us`, `notification_p99_us`, `notification_last_us` | Latest immediate write count and delays |
