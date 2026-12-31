# How Public Pool works

The standalone and server profiles run one Blood program. The profile selects
worker defaults, connection limits and storage. All Stratum, Bitcoin, payout and
block submission logic is shared. A pool instance trusts one Bitcoin Core node.
There is no shared reward ledger or distribution of payments after mining.

```mermaid
flowchart LR
    core[Bitcoin Core] -->|long poll| publish[Template coordinator]
    core -->|IPC or ZMQ hint and RPC| publish
    publish -->|job and wakeup| workers[Stratum event loops]
    workers <-->|V1 TCP or TLS| clients[Miners]
    workers <-->|SV2 Noise| clients
    workers -->|candidate| submit[Block submitter]
    submit -->|submitblock| core
    workers -->|events| live[Live counters]
    workers -->|accepted shares| writer[Local writer]
    publish -->|job recipe| writer
    submit -->|status and retry copy| writer
    writer --> local[(SQLite)]
    local -->|server only| copy[Binary COPY]
    copy --> pg[(TimescaleDB)]
    live --> http[HTTP and dashboard]
    pg --> history[History reader]
    local --> history
    history --> http
```

## From tip to miner

1. The coordinator checks `getblockchaininfo` at startup and every five seconds.
   It requires the configured chain and a synchronized node. By default a persistent
   long poll races ordinary `getblocktemplate` requests triggered by optional
   ZMQ `hashblock` and Core `Mining.waitTipChanged` notifications. A hint
   for a parent already published is skipped. The coordinator also refreshes
   every 30 seconds. Disabling `bitcoin.longpoll` removes that task while
   retaining all three other paths. Startup and suspicious rollbacks get extra tip checks.
2. A single pass indexes the JSON fields. The server checks the target, proof
   of work limit, required rules, version bits, witness commitment format and
   lengths. Core supplies the transaction bytes, IDs, validity, ordering, reward
   and witness commitment. Connect only to a trusted node. The pool does not
   revalidate scripts or independently account for every transaction fee.
3. The first current response publishes a generation. A late fetch cannot
   replace newer work. A change to the previous block hash issues a clean job,
   including on same-height reorganizations. An update on the same parent
   permits still-valid earlier work. No empty job precedes a full template.
4. The coordinator keeps the full transaction bytes. Each event loop gets a
   small immutable copy of the branch and coinbase ingredients. Consecutive
   identical transaction lists share one backing payload in the archive.
   An archive entry, an event loop's retained job and a queued network solution
   each keep that payload alive. Expiring a template cannot substitute a newer
   transaction list while the submission task is waiting for Core.
5. One acceptor distributes sockets in round-robin order. Each event loop owns
   the sockets, TLS and Noise state, sessions, assigned jobs, payout script cache and
   send buffers of its miners. A waker interrupts its poll on new work. Before
   handling the next ready socket, the loop checks for a newer generation.
   It builds the common parts of `mining.notify` once. A plaintext write adds
   only the miner's encoded payout script between those fragments.
   A loop sends those V1 jobs first, then sends each SV2 channel a job
   with its own payout and search space. Each SV2 socket has one ordered
   Noise stream, so encrypted frames cannot be replaced after sealing.
   See [SV2 work and transport](sv2.md#jobs-and-channel-limits).
6. TCP_NODELAY is requested. Each socket has a bounded output queue and one
   replaceable pending notification. A partial frame always finishes in order.
   Replacement retains the clean flag if a clean boundary was missed. Control
   frames, including mask and difficulty changes, cannot be coalesced away.

See [V1 limits and delivery metrics](api.md#delivery-measurements).

## Share and block correctness

A session gets a four-byte extranonce1 from a randomized starting offset and a
monotonic process counter. Allocation stops after 2³² connections. The miner
provides eight bytes of extranonce2. The coinbase starts with the [BIP 34 height](https://github.com/bitcoin/bips/blob/master/bip-0034.mediawiki)
and pushes the ASCII tag `Public-Pool`, process identifier, generation and
extranonces as data. The original pool uses the same identifier. It matches
[the Public Pool entry in mempool's tagging rules](https://github.com/mempool/mining-pools/blob/master/pools-v2.json#L1744-L1751).
The standalone and server builds both include it. The tag does not set a
payout address. Explorer attribution is controlled by the explorer.
A fresh generation changes the header search space even with identical fees
and timestamps. Difficulty revisions of one generation share duplicate tracking.

The first output pays the login address. The optional operator output receives
`floor(coinbasevalue × fee_basis_points / 10000)` satoshis. Integer arithmetic
avoids overflow, and a zero-satoshi fee is omitted. The miner receives the
remainder. The SegWit commitment is last when applicable. The miner hashes the
non-witness coinbase. Submission serializes the witness and reserved value too.

Validation reconstructs the 80-byte header with the issued job's version mask.
The little-endian double SHA-256 digest is compared directly with the expanded
network target from `bits`. Equality qualifies. A qualifying header, coinbase
and transaction reference go to the submitter before the share target is
calculated. A missing or damaged accounting value can increment the missed
share counter but cannot veto a network solution. Even a solution on an older
retained parent is submitted, then reported as stale and excluded from credit.

The assignment is an integer number of millionths, up to 74 digits. For
positive `u` the exact share target is `floor((65535 × 2²⁰⁸ × 1000000) / u)`.
The ordinary case uses byte-wise long division with a bounded 64-bit remainder.
Larger divisors use Blood's arbitrary-precision integers. Only proofs meeting
that target earn work or contribute to the variable-difficulty sample. Floating
point estimates of actual difficulty, best share and hashrate are for reporting.
The full hash remains available in retained work. An all-zero digest qualifies
at every positive target. The numeric reporting field uses a finite `1e90`
sentinel for that case. The dashboard displays ∞ and the audit returns
`"infinite"` in `actual_micro`.

The submitter has its own RPC handle and a queue of 256 network solutions.
If Core falls that far behind, workers wait for queue space without dropping
the waiting solution. A local writer asynchronously records a full retry copy and
the submission status. A lost response triggers a header check and a retry.
A separate recovery task retries unknown submissions after restart and follows
accepted or orphaned results through a 144-height window. A database failure
cannot hold up `submitblock`. To bound memory on very easy private networks,
the separate local queue holds up to 4,096 block updates with a combined
64 MiB of uncommitted retry copies. Overflow raises `missed_block_writes`
and a warning. A crash before the asynchronous copy reaches SQLite can
also lose that copy. Neither an accepted share nor a successful RPC
response guarantees eventual confirmation.

## Storage boundaries

| Path | Contents | Failure behavior |
|---|---|---|
| Live counters | Pool totals and six minute buckets, active addresses and sessions | Reset on process restart |
| Standalone SQLite | Four history intervals, worker bests, blocks and optional raw events | One WAL writer batches up to 180 shares or about 30 seconds |
| Server SQLite | Found blocks, pending blocks and ordered outbox | Commits up to 2,048 shares or about 50 ms of work per batch |
| Server PostgreSQL | Accepted shares, session identities, worker statistics, job recipes, blocks and aggregates | Replays committed SQLite batches after an outage |
| Dashboard | In-memory snapshots and separate read handles | A slow history request can fail while live counters and readiness continue |

Blocks and templates prompt an early writer flush. SQLite uses WAL and full
synchronous commits. Network threads never call either database. The server
queues live events and accepted work separately. At 200,000 queued live events
it stops admitting peers and reserves space for disconnects. At 50,000 queued
persistence events new share records can be lost, with space reserved for
recipes. Metrics report these losses. The on-disk journal has no fixed quota.
Plan its disk space and monitor both queues and available bytes.

Standalone history keeps ordinary credits as SQLite integers. When a total
outgrows a signed integer, its decimal digits are stored as a BLOB to prevent
SQLite column affinity from rounding the value to REAL. Two application
functions, `pp_add` and `pp_sum`, handle up to 96 digits. Worker totals are
returned as strings. Only the chart converts work to a floating-point rate.

The server uses PostgreSQL's [binary COPY format](https://www.postgresql.org/docs/16/sql-copy.html)
into a connection-local staging table. A transaction registers new workers and
sessions, inserts only new `(accepted_at, hash)` rows, updates best records and
adds the inserted credits to four pool-wide time buckets. A per-run sequence
makes a repeated commit harmless even after the raw rows expire. Only after
PostgreSQL commits does the replicator delete the local batch. Older JSON
journal entries are converted on read. Normal operation requires one writer
owning the journal and one dedicated pool database.

TimescaleDB stores `pp_shares` and `pp_wide_shares` in hourly chunks with
compressed segments by worker. The original table serves assignments through
the signed 64-bit limit in millionths. The second table uses `numeric(74,0)`
above that point. This keeps existing compressed rows and the common COPY
layout intact. The journal reader understands the original JSON, binary v1,
binary v2 and mixed-width binary v3 batches. `pp_all_shares` is the unified
raw view used by the offline verifier. Wide rows update `pp_wide_history` in
the same transaction as the raw insert. The API combines it with the four
existing worker views. Both paths contribute to the same pool totals.

One-minute and ten-minute worker views derive from ordinary raw
shares. Hourly and daily views build on the longer intervals. Refresh policies
stay within the retained source data. An older journal delivery outside that
window may need operator reconciliation before old detail is expired. See
[TimescaleDB refresh and retention](https://docs.tigerdata.com/use-timescale/latest/continuous-aggregates/refresh-policies/).
The pool chart uses small transactional summaries. Old deployments retain
access to earlier worker-view history at the migration boundary.

## Build and runtime constraints

[Blood](https://github.com/anomalyco/blood) is pre-alpha. The package pins
0.0.28, the TOML dependency and the release compiler hashes. Do not mix
compiler and standard library versions. Generate `src/web/assets.blood`
with `python3 scripts/embed.py` before invoking Blood directly. The Makefile
does this automatically. Check, test and compile separately. Native linking,
ownership checks and cross-target runtime behavior need distinct tests.

- `src/bitcoin`, `src/stratum` and `src/runtime` contain the mining engine.
  `src/storage` contains typed events, journal encoding and SQL. `src/web`
  contains the read-only HTTP layer. `web/` is embedded at build time.
- `native/bridge.c` and `native/database.h` isolate library calls. The bridge
  uses OpenSSL EVP for hashing, OpenSSL memory BIOs for miner TLS, libcurl
  for RPC, SQLite, optional libzmq and optional libpq. Each RPC lane owns
  its handle. The program uses Blood for socket ownership and readiness polling.
- The optional `native/core_ipc.cpp` adapter loads on demand on Unix. One
  dedicated thread owns Cap'n Proto's event loop. A bounded wait passes
  only the most recent 32-byte tip to Blood, which converts Core's byte
  order, deduplicates hints and reconnects with backoff. A stalled IPC
  peer cannot hold up work or RPC submissions.
- Long-running blocking service tasks require runtime capacity. The executable
  sets a default `BLOOD_THREADS` width of 144 before Blood initializes. This is
  a capacity, separate from configured socket workers. A smaller explicit
  value must cover the workers plus nine service tasks and one more for
  each enabled feature among ZMQ, mining IPC, TLS certificate reload and the
  server replicator.
  Startup checks the actual width.
- Linux defaults account for CPU affinity and a visible cgroup v2 `cpu.max`
  quota. Override the worker count for nested quotas and shared machines.
- Each target statically links the pinned SQLite amalgamation with loadable
  extensions disabled. This keeps WAL and JSON behavior consistent. In particular,
  the macOS system library could not read a standalone WAL-mode backup without
  sidecar files in the recovery test. See [SQLite WAL read-only behavior](https://sqlite.org/wal.html#read_only_databases).
- macOS targets Apple Silicon and macOS 15+. The build statically links its
  OpenSSL libraries. Linux uses Ubuntu 24.04 system TLS and curl. For Windows,
  `scripts/windows.sh` asks Blood for Windows x64 LLVM IR and links the
  Windows runtime and native bridge with a pinned LLVM-MinGW SDK. The build
  uses Schannel for RPC HTTPS, OpenSSL for miner TLS and TCP for ZMQ.
  Native Windows verification is a separate CI job. A Wine smoke test checks
  the cross-build locally.

The [verification suite](testing.md) uses isolated nodes and databases.
Its test drivers are built separately from the distributed server.
