# Verification

Run `python3 tests/reconnect.py` after building to check real socket
reconnect behavior with a private Core fixture. It covers five distinct
login timeout stages, a difficulty adjustment, late submissions at the old
assignment, strict version masks and private diagnostics. The regtest and
Docker protocol tests check the exact pool tag in a coinbase returned by
Bitcoin Core after block acceptance.

Use an unprivileged account, a source checkout and the prerequisites in
[Build from source](../README.md#build-from-source). Tests start private
Bitcoin Core processes with temporary data directories or loopback fixtures.
No production credentials, funds, mining hardware or public Stratum services
are required. Never point a test at an existing node or database.

## Regional solo reporting

The core integration target also runs `python3 tests/federation.py`.
Two temporary pools on a fresh loopback regtest chain prove three full
solo payouts to one address. The test checks startup, reader authorization,
window alignment, saved best difficulty and a process restart.

For the optional reader, use Node.js 24 and the regular build prerequisites.

```sh
make regions-test
make regions-browser-test
python3 tests/federation.py --reader --docker
```

The first command exercises the Pages gateway, reader and two live local
pools. The browser test uses the same Chrome and Playwright setup as
`dashboard-test`. Run `node tests/regions-dashboard.cjs webkit` or
`firefox` with `NODE_PATH` pointing to that installation for the other
engines. The browser tests inspect the gradient pixels at 2× scale, gaps
and isolated points. They also verify the one-hour estimate, the boundary
between older and recent work, imported wins, an orphaned candidate,
partial coverage and the separate miner view. The Docker option needs the server suite's Python dependencies
and creates two independent, disposable TimescaleDB containers. It never
uses an operator database or regional source table.

## Core suite

```sh
make bootstrap
make test build integration
export PATH="$PWD/.tools/bin:$PWD/.tools/bitcoin-32.1/bin:$PATH"
python3 tests/blocks.py --transactions 2500
```

- `make test` generates the embedded assets, runs `blood --frozen check` and
  executes the Blood tests. These cover address encodings, block serialization,
  targets, retained job revisions, vardiff, duplicate tracking, journal
  formats and the original V1 recording. A separate native build catches
  code generation, FFI and linking problems.
- `tests/hardening.py` runs local CLI, HTTP and V1 boundary cases. It checks
  framing, invalid UTF-8, escaped duplicate keys, lengths, control characters,
  numeric limits and state after rejection. A subsequent solution is checked
  through the fixture, worker API, storage and audit. Synthetic Core templates
  exercise network difficulty from 50 exadiff through a target of one.
- Unit tests compare adjacent hashes at the 64-bit and 50-exadiff boundaries.
  A separate in-memory test forces the recorded header to meet its test target,
  corrupts its share metadata and evicts the original template. It checks for
  exactly one queued candidate and byte-identical reconstruction.
- On Linux, `python3 tests/tcp_timeout.py` uses two local miners with a
  private Core fixture. One stops reading until its TCP window fills. The
  test checks that only this connection expires and that the other miner
  can submit after being quiet for the same interval.
- `make regtest` connects independent TCP and TLS clients to a real isolated
  regtest node with ZMQ. It verifies an actual fee-paying block, a separate
  operator output, a reorganization, version rolling, restart history and
  raw-work verification. The integration target also runs without ZMQ.
- `tests/ipc.py` exercises Core 32.1 mining IPC on Unix. A loopback relay
  holds long polls while ZMQ is disabled to prove that IPC alone triggers a
  fee-paying job, a rollback and a subsequent accepted block. The test also
  detects a different node, repeats two Core restarts with the same miner,
  checks cookie rotation and waits for the IPC subscription to return.
- `python3 tests/idle.py` checks a quiet regtest node for 105 seconds.
  It counts active RPCs and checks that a single long poll stays open
  across periodic refreshes, then verifies a block and a clean shutdown.
  Add `--seconds 930` to repeat the longer hardware regression check.
- `tests/history_api.py` checks worker history with raw storage disabled.
  The restart fixture covers 102 workers, exact work up to twice the
  target-one assignment and paging through 219 blocks with shared timestamps.
- `tests/networks.py` starts pairs of loopback-only nodes at genesis and
  asks Core to check full block proposals for mainnet, testnet4 and a private
  OP_TRUE signet. It does not submit public blocks. The public signet
  challenge is deliberately rejected.
- `tests/blocks.py` checks the ordered transaction IDs, P2TR payout, witness
  commitment and first clean job after a tip change. The default 253
  transactions cross a CompactSize boundary. Two regtest solutions use share
  assignments of 50 exadiff and `65535 × 2²⁰⁸`. Both blocks must reach Core,
  receive zero work credit, preserve their exact assignment and pass offline
  header verification. These are ordinary regtest hashes. The independent
  integer target vectors cover the much harder hashes.
- `tests/tls.py` splits the handshake across TCP writes, rejects cleartext
  on the TLS listener, then combines a final valid submit and the TLS
  close alert in one send. It verifies the resulting block in Core and
  the server's own close alert. TLS 1.3 runs when available to Python.
  The client trusts only a private test root, so the pool must send the
  intermediate. The test checks rejection of an unknown issuer, a wrong
  hostname and a mismatched key. It renews the files under a running pool with
  a miner connected, one at a time. It then rotates the leaf and key, restarts
  the pool, reconnects with the same root and verifies a tagged block.
  Unix archive checks repeat this with the extracted executable.
- `tests/networks.py` starts a private node with six known headers and
  only two validated blocks. It checks closed admission during catch-up
  and the height of the first job after the remaining blocks arrive.
- `src/storage/activity_tests.blood` checks the rolling 300-second credit
  window, disconnects, out-of-order events, stale slots and rejected work.
  The V1 and SV2 fixtures check that a connected worker needs positive
  credit to count as active. The browser fixture covers older servers
  without these counters.
- `tests/faults.py` exercises delayed and invalid templates, sync transitions,
  late solutions, uncertain RPC responses and byte-for-byte recovery of a
  50-exadiff job after restart using a synthetic RPC fixture.
  `tests/shares.py` independently checks 525 ordinary
  submissions and a paginated audit on a private synthetic target.
- `tests/local_storage.py` keeps submitting real regtest blocks with a missing
  SQLite directory and then an active write lock. It checks recovery,
  verifies a standalone backup and detects a changed archived nonce.

### Native V2 and high scores

Run `python3 tests/sv2.py --transactions 2500` and
`python3 tests/sv2_shares.py` with Rust and Cargo available. The private
SRI client tests authenticated connections, both channel types, distinct
payouts, duplicates, target changes, reorgs, candidate dispatch and audit.
`python3 tests/high_scores.py` exercises 13 payout addresses, more than
one worker per address, privacy, restart and upgrade. The private
`tests/server.py` suite also verifies recovery from TimescaleDB after
replacement of a drained local journal.

### Memory checks

After `make test`, run the suite with compiler instrumentation. Use a
Clang installation with the matching compiler-rt runtime libraries.

```sh
.tools/bin/blood --frozen test --release --asan
.tools/bin/blood --frozen test --release --ubsan
.tools/bin/blood --frozen test --release --guard
.tools/bin/blood --frozen test --release --guard=underflow
```

On a Mac with multiple developer toolchains, a mismatched AddressSanitizer
runtime can hang before the first test. If a process sample shows it spinning
in `AsanInitInternal`, select the installed Command Line Tools for this
shell and repeat the checks.

```sh
export DEVELOPER_DIR=/Library/Developer/CommandLineTools
export BLOOD_CC="$DEVELOPER_DIR/usr/bin/clang"
export PATH="$DEVELOPER_DIR/usr/bin:$PATH"
unset SDKROOT
```

## Server storage

With Docker Engine and Python `psycopg2` installed, the following starts a
fresh PostgreSQL 16 and TimescaleDB container on a random loopback port.
It uses the restricted application role and cleans up its temporary service.

```sh
make server-test-docker
```

Alternatively install PostgreSQL 16 client and server binaries, `pg_config`,
TimescaleDB 2.32.3 and `psycopg2` locally. The test runner uses a fresh
socket-only cluster with a private temporary directory and ignores existing
`PG*` and `POOL_*` settings.

```sh
make server-test
make retention-test
```

The server suite covers a blocked history query alongside live traffic, a
PostgreSQL outage, replay with a lost commit acknowledgement, binary COPY,
all four worker views and independent header reconstruction. A mixed batch
of synthetic positive credits, including 50 exadiff plus one millionth and
two target-one entries, is delivered twice to check exact totals, history
and duplicate handling. These rows are confined to the temporary test cluster.
The retention test exercises real TimescaleDB policies for both raw tables,
delivery to compressed chunks, expiration of raw work and replay after
expiration. It checks that all four sets of longer-lived totals stay exact.
The target builds a temporary fixture with the production storage code
and removes it after the test.

## Dashboard

After editing the public scripts or stylesheet, run
`python3 scripts/embed.py --update-versions` and commit the updated HTML.
The versioned URLs let returning visitors load the matching assets.
`node --test tests/pages.mjs` checks the versions and public API routes.

With Node.js and Chrome installed, run a browser against a private live
regtest instance. The test checks that public bookmarks to Diagnostics
open Overview without any operator requests, then exercises the internal
Diagnostics page. It also checks the overview, connection instructions,
chart keyboard controls, block history, worker lookup, text escaping,
background motion and lost history access. It intercepts clipboard writes.
The motion test counts background draws separately from chart updates. It
checks hidden tabs, pause across reloads, resume and reduced motion. If the
browser exposes `WEBGL_lose_context` the test also interrupts WebGL 2 and
checks that the Canvas 2D renderer takes over.
A separate browser fixture simulates a large server with an operator fee and
TLS at widths from 320 to 1,440 pixels. Fixture data never enters the binary.

```sh
npm install --prefix .tools --ignore-scripts --no-audit --no-fund playwright-core@1.62.1
make dashboard-test
NODE_PATH="$PWD/.tools/node_modules" python3 tests/dashboard.py --screenshots .tools
```

For additional engines, install the matching Playwright browsers.

```sh
.tools/node_modules/.bin/playwright-core install firefox webkit
NODE_PATH="$PWD/.tools/node_modules" python3 tests/dashboard.py --browser firefox
NODE_PATH="$PWD/.tools/node_modules" python3 tests/dashboard.py --browser webkit
```

## Bitaxe firmware interoperability

The optional POSIX test compiles the actual ESP-Miner parser and mining job
builder in a temporary directory with transport, hardware and digest shims.
The host copy adjusts a 32-bit printf format. It receives fragmented Stratum
messages and returns a version-rolled solution to a private regtest node.
The test checks Core acceptance, the payout, all 253 fee transactions and the
next clean notification.

The tested revisions are ESP-Miner `a2ea303b1f83fe1b0dead5ea85a140c85031fc42`
and yyjson `8b4a38dc994a110abaec8a400615567bd996105f`. With local checkouts use

```sh
python3 tests/firmware.py --source ../ESP-Miner --yyjson /path/to/yyjson --sanitize
```

The default yyjson location is `components/yyjson/yyjson` in ESP-Miner.
This uses UBSan on macOS and ASan plus UBSan on Linux. The following
physical device test complements this host-side check.

## Physical miner on a private LAN

This source checkout includes a short-lived test server. Choose a trusted LAN
and save the ASIC's existing settings before changing them. While it is
connected to this test, the miner earns no real BTC. Regtest coins have no
monetary value. The test never connects to Bitcoin peers or loads a wallet.

Run `make bootstrap build` first. Substitute the pool computer's private IPv4
address for `192.168.1.20`. Only the miner port binds to this interface.

```sh
export PATH="$PWD/.tools/bitcoin-32.1/bin:$PATH"
python3 tests/hardware.py --bind 192.168.1.20 --ipc --zmq
```

1. Open the printed dashboard URL on the computer running the pool. Use
   **Connect miner** to copy the test address and worker name.
2. In the ASIC's Stratum V1 settings, enter the printed host and port
   separately or use the complete `stratum+tcp://` URL. Disable TLS for
   this isolated test. Use the printed username and password `x`.
3. Check the worker, agent and counters on the miner page. The test starts
   at difficulty 4,096 unless the miner requests a different value. It
   prepares 64 fee-paying transactions and checks the first mined block,
   payout and exact transaction list in Core. Diagnostics shows the active
   notification path. The unusually easy regtest target means blocks can
   arrive as frequently as shares.
4. After the test, restore the miner's normal settings. Press Ctrl+C in
   the terminal to stop the private node and pool and remove the temporary
   chain and database.

Use `--port` and `--web-port` if 3333 or 8080 is occupied. The flags `--ipc`
and `--zmq` are optional. Omit `--ipc` on Windows. The test accepts only
private IPv4 or loopback bind addresses and ignores normal `POOL_*` settings.

## Native packages and OCI image

From a clean build directory use the following commands on the target OS.
Run the Windows cross-compiler on Linux or Apple Silicon.

```sh
make package
python3 tests/archive.py build/releases/public-pool-0.1.0-rc.7-linux-arm64.tar.gz
make windows-package
make image-package
python3 scripts/package.py --checksums-only
```

Substitute the target archive for the example. The archive smoke test needs
the Bitcoin Core binaries on PATH. It unpacks into a new directory, checks
the version and documents, initializes configuration and mines a full-reward
P2WSH block. Use the Windows ZIP with Python and the Windows test node on a
native Windows runner. The image build requires Docker Buildx and a builder
for AMD64 and ARM64. Linux host networking is needed for these image tests.

```sh
docker load -i build/releases/public-pool-0.1.0-rc.7-oci.tar.gz
python3 tests/distribution.py --image public-pool:local --platform linux/arm64
python3 tests/distribution.py --image public-pool:local --platform linux/amd64
python3 tests/compose.py
python3 tests/compose_protocols.py --image public-pool:local
```

Compose tests use random project names, exclusively loopback-published ports,
private Core RPC bindings and disposable volumes. They exercise plaintext
standalone, encrypted server mode, a database outage during a block, restart
and journal replay. The protocol test checks plaintext, TLS and native SV2
mining together, plus the optional binary relay. Run it as a non-root
user on a disposable Linux Docker host. It uses a private regtest chain.

The workflow in `.github/workflows/verify.yml` assembles all five archives
and `SHA256SUMS` as CI artifacts. It does not sign them, publish a release or
push images.
