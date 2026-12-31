# Operating a solo pool

Start with [installation](installation.md) and a [private regtest node](bitcoin-core.md).
This development build has been tested with one physical Bitaxe on regtest.
It has not had independent review. Keep an existing service available for rollback until you have
verified real hardware, storage recovery, fees and resource limits on your host.

## Configuration

`public-pool init` creates `pool.toml` in the working directory. Use
`--config /absolute/path/pool.toml` with each command to select another file.
Relative paths in the configuration are relative to the working directory.
A nonempty value in the sample file, such as the explicit mainnet URL, persists
when you change other settings. Restart after edits.

For each TOML option the environment name is `POOL_` followed by the key in
uppercase with periods replaced by underscores. For example, setting
`POOL_STRATUM_MAX_CONNECTIONS=50000` overrides `stratum.max_connections`.
An explicitly empty environment value also overrides TOML. Unknown TOML
settings fail validation. `--profile standalone` or `--profile server` takes
priority over `POOL_PROFILE` and the file.

Configuration files must be regular files up to 1 MiB. Effective setting
values are limited to 4,096 UTF-8 bytes. The RPC cookie file must be a
regular file up to 8,192 bytes. The pool checks the cookie again for each
request so Core can rotate it during restarts.

| TOML key | Default or allowed values |
|---|---|
| `profile` | `"standalone"` or `"server"` |
| `network` | `"mainnet"`, `"testnet4"`, `"regtest"` or private `"signet"` with challenge `51` |
| `bitcoin.rpc_url` | HTTP on loopback and the chain's RPC port when omitted. HTTPS is supported |
| `bitcoin.cookie_file` | Path to the node's readable RPC cookie |
| `bitcoin.user`, `bitcoin.password` | Set both to override cookie authentication |
| `bitcoin.zmq_hashblock` | Optional `tcp://HOST:PORT`, or `ipc://PATH` on supported systems |
| `bitcoin.longpoll` | `"enabled"` by default. Use `"disabled"` with ZMQ or IPC to free an RPC worker on a shared node |
| `bitcoin.ipc_socket` | Optional absolute path to the [Core mining socket](bitcoin-core.md#mining-ipc) on Linux or macOS |
| `stratum.listen` | `"127.0.0.1:3333"`. Use `""` to disable plaintext V1 when SV2 is enabled without a relay |
| `stratum.binary_upstream` | Empty by default. Optional [binary forwarding](#binary-forwarding) in server mode |
| `stratum.tls_listen` | Off unless configured, requires both key settings below |
| `stratum.certificate`, `stratum.private_key` | PEM chain and matching unencrypted PEM private key |
| `stratum.tls_reload_seconds` | 60, range 0–86,400. Interval between checks for renewed TLS files. Use 0 to disable |
| `stratum.sv2_listen` | Optional numeric IP and TCP port for [native SV2](sv2.md) on macOS and Linux |
| `stratum.sv2_authority_key` | Path to the private authority file, required with the SV2 listener |
| `stratum.sv2_max_channels` | Pool-wide total of Standard and Extended Channels, defaults to `max_connections`. Range 1–1,000,000 with a per-socket cap of 32 |
| `stratum.workers` | 1 standalone, visible logical CPUs in server mode, range 1–128 |
| `stratum.max_connections` | 1,000 standalone, 100,000 server, range worker count to 1,000,000 |
| `stratum.target_share_seconds` | 30, range 1–600 |
| `stratum.idle_timeout_seconds` | 900 after login, range 60–86,400. Unauthenticated clients have 15 seconds |
| `stratum.tcp_user_timeout_seconds` | Linux server default 180. Standalone and other systems default to 0. Use 30–86,400 seconds on Linux or 0 to keep the OS default |
| `stratum.start_difficulty` | 100,000, at or above minimum |
| `stratum.suggested_difficulty` | `fixed` honors a single miner suggestion for the connection. `initial` starts there and retargets. |
| `stratum.minimum_difficulty` | 0.1, both difficulties must be between 0.000001 and the target-one limit of `65535 × 2²⁰⁸` |
| `operator.fee_basis_points` | 0, range 0–9,999 |
| `operator.address` | Required valid address on this chain if the fee is positive |
| `web.listen` | `"127.0.0.1:8080"` |
| `web.instance` | Optional server name returned by the pool API, up to 32 characters |
| `web.stratum_endpoint` | Optional miner-facing host and port for display. Does not change the listener |
| `web.tls_endpoint` | Optional miner-facing TLS host and port, e.g. `secure.example.org:4333`. Requires a TLS listener. Use a hostname covered by the certificate |
| `web.sv2_endpoint` | Optional public SV2 host and port for the dashboard. Requires a native SV2 listener |
| `web.metrics` | `"auto"` for loopback, `"enabled"` or `"disabled"` |
| `web.diagnostics` | `"auto"` for loopback, `"enabled"` or `"disabled"` |
| `storage.path` | `"pool.sqlite3"` for standalone data or server recovery journal |
| `storage.postgres` | Required in server mode, [libpq connection string](https://www.postgresql.org/docs/16/libpq-connect.html) |
| `storage.*_days` | See [retention](#retention-and-capacity) |

Quote large integers in TOML, for example `start_difficulty = "50000000000000000000"`
under `[stratum]`. TOML integer literals are signed 64-bit. Decimal and
exponent settings retain their original digits. The pool accepts `5e19` in
an environment override as well. Leave ordinary settings in place to mine
at normal share intervals. The server will still process any higher achieved
difficulty. See [the protocol limits](api.md#difficulty-and-block-safety).

Use distinct numeric IP and port combinations for the listeners. Keep Bitcoin
RPC, ZMQ and PostgreSQL on trusted networks. The web interface has no login or
HTTPS support. Keep it on a private interface, or restrict it with a reverse
proxy, access controls and rate limits. The server exposes live worker names,
agent strings, session IDs, payout addresses and block records. An operator
fee and its destination are visible in the API. Protect configuration,
database files, TLS keys, logs, backups and environment variables.

### Solo payouts

Leave `fee_basis_points = 0` for the complete subsidy and transaction fees to
the miner's login address. For a 0.5% fee set `fee_basis_points = 50` and
`address = "YOUR_OPERATOR_ADDRESS"` under `[operator]`. The fee is rounded down
to whole satoshis. The miner receives the remainder. Confirm both outputs by
decoding a private test block. There is no second transfer or payout queue.
Shares only measure work and do not create a claim on another miner's block.

### Private diagnostics

On the default loopback listener, open `http://127.0.0.1:8080/#diagnostics`
locally or through an SSH port forward. The native server uses the
configured bind address to decide whether to serve the Diagnostics tab,
its script and `/api/v1/diagnostics`. By default they are available on
IPv4 loopback and `[::1]`. Other bindings omit the tab and return HTTP 404
for its script and API. Set `web.diagnostics = "disabled"` to disable them
even on loopback. Metrics has a separate setting.

There is no login on this listener. A proxy can make loopback services
public. Restrict the proxy to the [public paths](../README.md#host-the-dashboard-on-cloudflare-pages)
and keep the operator UI and API on a trusted network.

### TLS

Configure a second listener, leaving plaintext on loopback if only encrypted
mining should be reachable from other hosts.

```toml
[stratum]
listen = "127.0.0.1:3333"
tls_listen = "0.0.0.0:3334"
certificate = "/etc/public-pool/tls/fullchain.pem"
private_key = "/etc/public-pool/tls/privkey.pem"
```

The server requires TLS 1.2 or newer. Use a certificate for the pool hostname,
with the leaf first and required intermediates after it. Give only the service
account access to the private key. Check that clients actually verify the
certificate. `check-config` checks file loading and key matching. It cannot
check what a particular client trusts.

The pool checks both files every `stratum.tls_reload_seconds` and loads a
renewed pair without a restart. New connections receive the new certificate.
Connected miners keep their session. If either file cannot be read, the
key does not match, or the chain skips a known intermediate, the pool
logs a warning, keeps the active certificate and tries again at the next
check. A self-signed root can be omitted.

Verify a new issuer's full chain with a client before rotation. The pool
cannot detect a missing issuer it has never seen. Have the renewal service
write each new file beside the old one with the right owner and mode, then
rename it over the configured path. Changing the paths themselves still
requires a restart.

### Binary forwarding

For a server replacing a mixed-protocol port, `stratum.binary_upstream`
can point to an existing service on a private IPv4 address and port.
The V1 TCP listener serves JSON locally and forwards apparent binary
handshakes unchanged. This is a heuristic. The upstream service sees
the relay's IP and handles its own authentication. Ensure the route
cannot loop back to this listener.

The relay permits up to 2,048 streams. A failed connection can retry for
up to 20 seconds while the greeting is buffered. An established stream
that disconnects requires a new client connection. Monitor the
[binary counters](api.md#delivery-measurements). For a new installation,
use a dedicated [native SV2 listener](sv2.md).

## Native server mode

Provision a dedicated UTF-8 PostgreSQL database with the TimescaleDB extension
installed and loaded. The tested combination is PostgreSQL 16 and TimescaleDB
2.32.3. Provide capacity for refresh, columnstore and retention jobs. The
Compose example sets 28 worker processes and 16 TimescaleDB background workers.
Use a dedicated non-superuser login with CONNECT and TEMPORARY on the database
and USAGE and CREATE on its private `public` schema. Follow the grants in
`deploy/init-pool.sh`. The pool creates its own tables and policies at startup.

Use a separate writable local volume for the journal. Keep it across restarts.
Do not point this build at the original Public Pool schema, reuse a journal
with a different database or run concurrent instances against the same paths.

```toml
profile = "server"
network = "mainnet"

[bitcoin]
cookie_file = "/srv/bitcoin/.cookie"
zmq_hashblock = "tcp://127.0.0.1:28332"

[stratum]
listen = "127.0.0.1:3333"
workers = 9
max_connections = 50000

[storage]
path = "/var/lib/public-pool/journal.sqlite3"
postgres = "host=/var/run/postgresql dbname=pool user=pool"
raw_days = 14
```

Adjust every path and bind address to the host. This example assumes
local PostgreSQL authentication and a node publishing ZMQ. For a remote
database, use a verified TLS connection, an appropriate libpq password
file or equivalent secret injection and restricted inbound access. The
server requires session-level connections for temporary tables.

Run the executable as an unprivileged user. Give that account a private
writable data directory and read access only to the node credentials it
needs. Use `check-config` followed by `probe`. Neither command verifies that
the database is writable. After starting, verify `storage_ok` and the actual
schema, grants and policy schedules.

For a Linux service manager, a minimal unit can use the following settings.
Adapt the paths, credentials and resource limits before installation.

```ini
[Unit]
Description=Public Pool solo mining
After=network-online.target

[Service]
User=public-pool
Group=public-pool
StateDirectory=public-pool
WorkingDirectory=/var/lib/public-pool
ExecStartPre=/opt/public-pool/public-pool check-config --config /etc/public-pool/pool.toml
ExecStart=/opt/public-pool/public-pool run --config /etc/public-pool/pool.toml
Restart=on-failure
RestartSec=5s
TimeoutStopSec=60s
LimitNOFILE=200000
UMask=0077
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

## Docker Compose

From the directory with `compose.yaml`, use the [prebuilt OCI image](installation.md#docker)
or build locally. The service runs as UID and GID 10001 with a read-only root
and a persistent `/data` volume. Supply separate Core credentials to the pool.
The [Core guide](bitcoin-core.md#separate-machines-and-containers) covers
host gateway routing and private interface binding.

Create a private `.env` file. Replace these placeholders and omit the two
database passwords in standalone mode. Use distinct randomly generated
secrets. Avoid saving the expanded output of `docker compose config`.

```dotenv
POOL_NETWORK=mainnet
POOL_BITCOIN_RPC_URL=http://host.docker.internal:8332
POOL_BITCOIN_USER='dedicated-pool-user'
POOL_BITCOIN_PASSWORD='replace-with-rpc-password'
POOL_BIND=127.0.0.1
POOL_PORT=3333
POOL_WEB_PORT=8080
POSTGRES_PASSWORD='replace-with-admin-password'
POOL_DB_PASSWORD='replace-with-separate-application-password'
```

Use the following for standalone mode.

```sh
docker compose config -q
docker compose up -d --no-build
docker compose logs --tail=40 pool
```

For the server profile use both files on every command. The first startup
of an **empty** TimescaleDB volume runs the role initialization script.
The pool uses the `pool` role. Changing the environment file does not rotate
an existing database password. The database has no published port.

```sh
docker compose -f compose.yaml -f compose.server.yaml config -q
docker compose -f compose.yaml -f compose.server.yaml up -d --no-build
docker compose -f compose.yaml -f compose.server.yaml ps
```

- Set `POOL_BIND` to a private host address for LAN miners. The dashboard
  port always publishes to host loopback. Inside the container the web
  listener binds all interfaces, so `auto` disables diagnostics and metrics.
  On a trusted container network with private access to the dashboard,
  set `POOL_WEB_DIAGNOSTICS=enabled` for the operator view or
  `POOL_WEB_METRICS=enabled` for metrics.
- For encrypted mining append `-f compose.tls.yaml` after the selected files,
  including `-f compose.yaml`. Set `POOL_TLS_DIRECTORY` to an absolute directory
  containing just `fullchain.pem` and `privkey.pem` readable by the service.
  Replace the files in that directory to renew them. Copy the real files, since
  symlinks to a path outside the directory do not resolve in the container.
  `POOL_STRATUM_TLS_RELOAD_SECONDS` overrides the 60 second check.
  Set `POOL_TLS_BIND` and `POOL_TLS_PORT` to override `127.0.0.1` and `3334`.
  TLS binding is independent of plaintext binding.
- For Core mining IPC on a Linux host, append `-f compose.ipc.yaml` and set
  `POOL_IPC_DIRECTORY` to the absolute path of a restricted directory
  containing only `node.sock`. Mounting the directory allows socket replacement
  on restart. The container reads it at `/run/bitcoin-ipc/node.sock`.
  Give UID 10001 or a trusted supplemental group permission to traverse the
  directory and connect to the socket. A read-only mount still permits RPC
  calls. Keep Core credentials configured and never mount a wallet directory.
  If the container cannot access a native Unix socket, omit this overlay.
- The base file forwards `POOL_BITCOIN_ZMQ_HASHBLOCK`, both `POOL_OPERATOR_*`
  settings, worker count, maximum connections, share interval, difficulties
  and all retention settings. To choose 7 or 30 days of raw work, set
  `POOL_STORAGE_RAW_DAYS`. The default depends on the selected profile.
- Stop using `docker compose stop` with the matching files. Preserve the
  standalone or server journal and TimescaleDB [volumes](https://docs.docker.com/engine/storage/volumes/).
  Do not add `-v` to `down` during upgrades. Give separate deployments their
  own project names to prevent accidental volume reuse.

## Retention and capacity

| Setting | Standalone days | Server days | Range |
|---|---:|---:|---|
| `storage.raw_days` | 0 (off) | 14 | 1–3,650 or 0 for standalone |
| `storage.minute_days` | 1 | 7 | 1–3,650 |
| `storage.ten_minute_days` | 30 | 90 | 1–3,650 |
| `storage.hour_days` | 365 | 730 | 1–36,500, minimum 3 on server |
| `storage.daily_days` | 0 | 0 | 0 for indefinite, or 1–36,500 |

Best shares and found blocks are kept indefinitely. Standalone snapshots
track counts, credited work and bests per worker. Raw work must be enabled
**before** mining to reconstruct individual headers. SQLite periodically
removes old buckets and expired raw records when that history is enabled.
Turning raw writes off does not erase existing rows. Reopening a deployment
with shorter retention can permanently expire data. Take a backup first.

Server mode records accepted shares, template recipes and session metadata.
Compression is scheduled for raw chunks older than 24 hours. Retention is by
chunk, so exact deletion times depend on boundaries and job schedules.
Monitor `timescaledb_information.job_stats` for failed jobs and review a
representative address in addition to the pool totals. See
[how retention affects continuous aggregates](https://www.tigerdata.com/docs/build/continuous-aggregates/drop-data).

At 50,000 active sessions with one share each every 30 seconds, expect about
1,667 events/s, 144 million rows per day or 2.016 billion rows in 14 days.
Measure the size of an uncompressed day and a compressed day with your own
mix of workers, session churn and fee templates. Budget for one fresh day,
the remaining compressed days, aggregates, metadata, indexes outside
the hypertable, WAL, temporary files, backups, the journal and maintenance
headroom. Compression can be less effective for low-volume workers.

Set file descriptor limits above `max_connections + 1024`. The process
attempts to raise its soft limit up to the hard limit. Watch the startup log
for warnings. Plan for kernel socket buffers and TLS state in addition to
process RSS. Leave CPU headroom for Core, networking, storage and your
supervisor. Test the intended worker count under load on the actual host.
A 100,000 connection limit is an admission policy, not a capacity guarantee.

## Verify accepted work

Run `audit` with access to the same configuration and storage as the pool.
The command checks a consistent snapshot and only reads retained rows.
`--from` is inclusive and `--to` is exclusive, both Unix seconds. Narrow a
large query by worker name, session ID or time window. Filters can be combined.

```sh
./public-pool audit "$ADDRESS" --config pool.toml
./public-pool audit "$ADDRESS" --worker garage-1 --from "$START" --to "$END" --show-shares
./public-pool audit "$ADDRESS" --session "$SESSION"
```

The final line is a JSON object such as
`{"verified":120,"credited_micro":"14760000000"}`. Divide the integer string by
1,000,000 to convert to credited difficulty units. `--show-shares` emits
one additional JSON line per accepted header with the full 80-byte header
as hex and its share record. The top-level strings `assigned_micro`,
`credited_micro` and `actual_micro` avoid precision loss in JSON clients.
`actual_micro` is computed from the verified hash, rounded down to millionths.
The all-zero digest has the special value `"infinite"`. Treat that output
as sensitive. A nonzero exit
status invalidates a partial report. For Compose, run `public-pool audit` via
`docker compose exec -T pool` with `--config /etc/public-pool/pool.toml` and
the same Compose files used for startup.

The verifier reconstructs the coinbase, Merkle root and header and checks
the recorded hash, target, candidate flag and credit. `share.assigned` and
`share.credited` are in millionths of difficulty. When a miner solves a
block without meeting its assigned share target, `assigned` retains the
job difficulty and `credited` is zero. For PostgreSQL raw rows query
`pp_all_shares` and use `coalesce(assigned,credited)` for the assignment.
This view covers both ordinary and wide assignments. Unchanged assignments
use a null override to save space. The audit cannot establish that
missing or expired rows ever existed, prove the assigned difficulty was
fair, or validate the contents of the entire block. A value of zero can
mean no retained data. This feature is intended for solo work analytics.

## Monitoring and recovery

On Linux, the Stratum listeners can set [TCP_USER_TIMEOUT](https://man7.org/linux/man-pages/man7/tcp.7.html)
to bound how long TCP waits for unacknowledged data or a closed receive
window. This applies to plaintext, TLS and native SV2 miner sockets.
The kernel can have pending data even when the pool's write queue is empty.
A miner acknowledging jobs can take longer than this to find a share.
The login deadline, idle timeout and output queue limits still apply.
An outage exceeding the TCP timeout can require miners to reconnect.
Set `POOL_STRATUM_TCP_USER_TIMEOUT_SECONDS=0` to retain the previous OS behavior.
The option leaves the web listener and host TCP settings unchanged.

Investigate `public_pool_dispatch_errors_total` immediately if it increases.
The pool could not queue or assemble a candidate. Check Core's block state
and the service log. `public_pool_missed_block_writes_total` indicates missing
recovery information even though the pool still attempted delivery. Check
local disk space, write latency and `public_pool_retry_bytes`. Up to 64 MiB
of full block copies can await local commit. Delivery and durable recovery
are separate, so confirm the result with Core after an interruption.

Check the [API](api.md) at startup, after each deployment and during an outage.

```sh
curl -fsS http://127.0.0.1:8080/health/live
curl -fsS http://127.0.0.1:8080/health/ready
curl -fsS http://127.0.0.1:8080/api/v1/pool
curl -fsS http://127.0.0.1:8080/api/v1/diagnostics
```

| Signal | Action |
|---|---|
| Live, readiness 503 | Verify chain, synchronization, RPC permissions and `probe`. A wrong network stops the service. A stale cookie or failed template fetch will retry |
| `storage_ok=false`, `local_ok=false` | Check disk space, path, directory permissions, WAL support and deployment identity. Restore the same local files. Mining can continue while accepted work is only in memory |
| `postgres_ok=false` in server mode | Check libpq, connectivity, role grants, TimescaleDB and logs. Restore the same database. Committed batches remain in SQLite |
| Growing `journal_shares` | Measure sustained database throughput and free disk. Allow the backlog to drain before upgrading. Confirm historical worker refreshes after a long outage |
| Increasing `missed_events` or `missed_shares` | Treat affected statistics as incomplete. Check CPU, local storage and queue pressure immediately |
| Low `sent` with high `connected` | Compare the same generation after the broadcast. Check slow readers, disconnects, TLS CPU and socket buffers |
| A block remains `unknown` | Check Core by the exact hash, node synchronization, network and pending local copy. Preserve SQLite for automatic retry |

A successful Stratum reply can precede a local commit. Server batches flush at
2,048 shares or about 50 ms and standalone at 180 shares or about 30 seconds.
There is no fixed disk quota for the committed server backlog. A prolonged
outage exceeding raw retention needs manual review before expired chunks
are removed. Quiesce the pool before changing retention or restoring old
data. Do not refresh worker views over already deleted source data.

### Backup and restore

1. Stop accepting miners during a maintenance window. Let the journal drain,
   record pool totals and selected audits, then send SIGTERM or Ctrl+C. Wait
   for process exit before copying any offline files.
2. Save configuration and credentials securely. Back up SQLite using the
   [SQLite backup interface](https://www.sqlite.org/backup.html), for example
   `sqlite3 pool.sqlite3 ".backup 'pool-backup.sqlite3'"`. Avoid copying a
   lone live database file while WAL data is pending.
3. In server mode also take a matching database backup, including role and
   extension information. Follow the [TimescaleDB backup and restore procedure](https://www.tigerdata.com/docs/deploy/self-hosted/backup-and-restore/logical-backup)
   for your installed versions. Keep the journal and database backups together.
4. Rehearse restoring into isolated paths and a separate database. Verify
   chain identity, the local pending-block list, Timescale jobs, selected
   audits and retained history. Reconnect to the correct node before admitting
   miners. An outbox restored against a different point in time may have
   already discarded batches the older database needs.
