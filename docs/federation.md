# One solo dashboard for several regions

A miner connects directly to the local pool. That pool builds full jobs with
its own Bitcoin Core instance, checks shares and submits blocks locally. A
separate read-only process collects remote statistics over HTTPS. If the reader,
DNS provider or another region goes away, existing local mining and block
submission can continue. The reader has no pool control interface and needs
no credentials for Core, the database, Stratum or DNS.

A single standalone or server installation can leave this feature disabled.
It has no JavaScript server dependency.

## What a miner sees

* **One hashrate, separate lines.** The total combines the same time window
  at each reporting site. The chart uses one color per region across all
  five ranges. Choose a label to hide a line or bring it back. The headline
  still covers every reporting region. The readout below the plot follows
  the visible lines. Use the pointer, arrow keys, Home or End to inspect a
  point. Each line shades the area below its own samples. The lines share
  a scale and leave gaps where a site has no report.
* **Pool statistics.** Active workers are connected sessions or native SV2
  channels credited in the last 300 seconds. Best difficulty includes saved
  history. Accepted shares cover the current processes at reporting sites.
  A restart resets that site's live counts. Public views omit rejected and
  stale shares. The native statistics API, metrics and private diagnostics
  still expose operational data.
* **Work and average block interval.** The overview uses the combined
  history for [both estimates](api.md#solo-dashboard-estimates). Hiding
  a line leaves these figures unchanged. Select the underlined note below
  a value for its basis. A missing live region or conflicting chain tips
  suspend both estimates. An older win with incomplete history shows
  **Recorded work** and the start of the available data.
* **Workers.** Select a region before entering an address. The first enabled
  row is the default. Choosing **All regions** sends the lookup to each
  reporting operator. Live sessions with the same worker name keep their
  region and session identity. Historical work for the same address and
  exact worker name combines across the selected sites. Counts refer to
  sessions, so a device with two simultaneously working sessions counts twice.
* **High scores and blocks.** The board shows one best share per payout
  identity, up to ten. A block appears once per hash, with its reported
  submission status. Competing blocks at a height remain distinct.
* **Availability.** The dashboard shows how many regions contributed.
  A missing report says nothing conclusive about local mining. After a
  restart the hashrate window fills gradually. A difference in reported
  tips is flagged. Block reward, transactions and difficulty describe one
  matching template from the first eligible site.

## Enable a regional feed

Choose a permanent identifier unique to one independent history. Add
`federation_site_id = "us-01"` under the existing `[web]` section in the
pool configuration, or set `POOL_WEB_FEDERATION_SITE_ID=us-01`. Identifiers
are 1–32 lowercase ASCII letters or digits with optional internal hyphens.
`all` is reserved for lookups. The public reader accepts mainnet sites with
a reported operator fee of zero. Never count the same work twice by listing
two proxies for one backend, copying old work to another site or using a
combined reader as a source.

To include this site in the global high scores, generate a different random
32-byte token for each site. Supply its 64 lowercase hexadecimal characters
privately as `POOL_WEB_FEDERATION_SCORE_TOKEN` to the pool and as
`REGION_SCORE_TOKEN_US_01` to your own readers. Use a protected environment
file or secret manager. Keep it out of the CSV, source tree, browser, access
logs and command line. The native config also accepts `web.federation_score_token`.
A token grants read access to this site's leaderboard input only. Each
operator receives only their site's token. Rotate it if a reader is retired.

Publish the following GET paths through a certificate-verified regional
HTTPS origin. Keep the native HTTP listener private. A possible path filter
for a dedicated source is

```text
^/api/v1/(federation(/scores)?|network|blocks|hashrate|miners/[a-zA-Z0-9]{14,90}(/(workers|hashrate|history))?)$
```

If this origin also serves the current single-site dashboard, retain
`pool` and `high-scores` in its filter until cutover. Forward the
`Authorization` header only on the protected scores path. Disable caching,
redirects and request-header logging for this API. Avoid logging miner
URLs, since the path contains the payout address. Where possible limit
origin access to the reader hosts. A public, direct native miner endpoint
can expose diagnostic counts even when the dashboard omits them.

## Regional feed

`GET /api/v1/federation` takes no arguments and returns one cached local
report. Disabled sites return 404. An initial or expired report returns
503. The statistics task closes each five-second UTC interval with a
one-second grace period. Serving this response does not query storage,
walk miner sessions or acquire a connection to another site.

| Fields | Meaning |
|---|---|
| `schema_version`, `scope`, `site_id`, `network`, `fee_bps` | Version 1, `local-solo` and the site's identity |
| `boot_id`, `started_at` | Independent public process identifier and startup time |
| `sample_end`, `observed_at` | Exclusive rate cutoff and observation time, Unix seconds |
| `online`, `job_height`, `prevhash` | Local mining and current tip information |
| `stats_ok`, `local_ok`, `storage_ok` | Statistics integrity and history availability |
| `connected`, `active_workers`, `active_worker_window_seconds`, `best` | Current sessions, recently credited sessions, 300-second threshold and highest difficulty |
| `run_totals.accepted` | Decimal string for the accepted count since local startup |
| `windows` | Intervals of 60 and `300 + sample_end % 60` seconds, with `seconds`, `accepted`, `credited_micro` and `complete` |

The half-open interval runs from `sample_end - seconds` through the moment
before `sample_end`. A window is complete only after a full interval of
valid data. Sum the decimal string credits as integers before converting
to a display rate with `sum × 2³² / (1,000,000 × seconds)`. The reader
replaces a site's report instead of accumulating samples. It chooses the
newest common cutoff with the most sites in the last 15 seconds. Reports
older than that and reports with `stats_ok=false` are excluded from live
numbers. Identity, schema, network or fee mismatches remove the site.
Each host needs a synchronized clock.

`GET /api/v1/federation/scores` also takes no arguments. It requires
`Authorization: Bearer <site token>`. Absent, duplicate or incorrect
credentials return 404. The endpoint supplies up to ten local winners.
The identity is a deterministic digest of the network and normalized
address. Treat this as pseudonymous data since a known address can be
checked against it. The reader compares full share hashes, falling back
to numeric difficulty for legacy records. It discards the identity and
hash from the public ranking. Missing inputs mark coverage incomplete.
With no site scores available the reader returns 503 for high scores.

## Operate the reader

Copy [the example CSV](../dashboard/regions.example.csv) outside the repository.
Replace all example names and addresses. Each row has six comma-separated
fields without quoting. Set `include_stats` to `1` to count a site, `0`
to omit it. Use distinct site IDs, short display labels and HTTPS origins.
The optional Stratum IP is an inventory field. Editing the CSV does not
change DNS. The reader resolves remote HTTPS names, on port
443, to public IPv4 addresses. It rejects redirects and bounds response
time and size. Up to eight enabled sources are supported. Restart each
reader after editing the list.

For a reader running on the same machine as one pool, you can keep its
feed private. Publish the native API only on the host loopback interface,
for example `127.0.0.1:18086`. Use `local` in the `stats_origin` column
for that one site and set `REGION_LOOPBACK=us-01:18086` in the reader's
private environment. Both the ID and port must be explicit. This grants
access only to the same read-only paths at `127.0.0.1`. Setting a URL or
port in the table cannot grant loopback access. Remote sites still require
public HTTPS origins.

Run the colocated reader directly or use host networking on Linux with
`REGION_BIND=127.0.0.1` and a separate `REGION_PORT` for the public tunnel.
In a bridge container, loopback refers to the reader container itself.
Keep diagnostics on the private native listener and point public traffic
at the reader. Never use the combined API as a source for itself.

Set the connection details centrally in the reader's environment. Example
values for a zero-fee V1 pilot are

```sh
REGION_STRATUM_ENDPOINT=solo.example.org:3333
REGION_BACKUP_ENDPOINT=backup-solo.example.org:3333
```

Only `REGION_STRATUM_ENDPOINT` is required. Advertise the backup after
testing it. For TLS add `REGION_TLS_ENDPOINT`. For SV2 configure both
`REGION_SV2_ENDPOINT` and the expected public `REGION_SV2_AUTHORITY`.
Include each site's own score token using its uppercased ID with hyphens
changed to underscores. Never give a partner another operator's signing
key. Enable only the protocols all destinations of a given hostname serve.

With Node.js 24 the reader uses built-in modules. Supply the environment
privately, then run from the repository root

```sh
node dashboard/reader.mjs /etc/public-pool/sources.csv
```

By default it binds to `127.0.0.1:18085`. The optional Docker image listens
on the container's interfaces. The [Compose service](../dashboard/compose.yaml)
publishes only on host loopback. Give container UID 1000 read access to the
CSV. Keep the environment file private. For example

```sh
export REGION_ENV_FILE=/etc/public-pool/reader.env
export REGION_SOURCES_FILE=/etc/public-pool/sources.csv
docker compose -f dashboard/compose.yaml up -d --build
curl -fsS http://127.0.0.1:18085/health/ready
curl -fsS http://127.0.0.1:18085/api/v1/pool
```

Readiness means at least one valid live report. A partial report is usable.
Do not use reader readiness to judge a particular Stratum port. Configure a
separate health check against each region before changing any miner DNS.

The reader fetches reports every five seconds and refreshes charts and
recorded results independently. It retains good public history in memory
through an interruption and reloads it from each site after recovery.
A reader restart with a site offline leaves that site's history absent
until it returns. The block cache accepts up to 5,000 unique records per
source. Live address reads are cached for five seconds and historical ones
for at most 25 seconds. The cache holds up to 128 responses. A lookup has a
24-request downstream budget. Deep paging under load can require a retry.
Keep the reader behind a rate-limited HTTPS ingress.

## Connect the dashboard

Use a different HTTPS origin for the combined API. The reader supports
`pool`, `network`, `blocks`, `hashrate`, `high-scores` and the existing
`miners/ADDRESS` routes under `/api/v1/`. It does not expose the local feed,
privileged score route, metrics or diagnostics. The public API path
filter in [the README](../README.md#host-the-dashboard-on-cloudflare-pages)
is sufficient. An example query is

```text
/api/v1/miners/ADDRESS/hashrate?range=24h&region=all
```

Omit `region` for the first site, or use a specific ID. The pool and chart
responses include `regions` and `coverage`. Chart `points` also retain
the combined UTC buckets for other clients. Do not add per-region rates
to these totals a second time.

For Pages, use the combined origin as `POOL_API_ORIGIN`. An optional
`POOL_API_FALLBACK_ORIGIN` must be a second reader under the same
owner's control with the same roster, order, lookup policy and settings.
The gateway tries it once on a transport failure, a server error or an
explicit zero-report response. It preserves a valid partial response.
A retry can send a miner query to either reader. The private scoring
tokens stay only on the readers and the corresponding regional servers.

Both collectors trust what approved sites report. HTTPS authenticates
the endpoint. Site membership, actual mining behavior and fee compliance
still require independent operator review. To remove a site, update both
readers, retire its routing separately and revoke the relevant token.
See [verification](testing.md#regional-solo-reporting) for local tests.
