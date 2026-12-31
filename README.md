# Public Pool V2

A solo Bitcoin mining server written in [Blood](https://github.com/anomalyco/blood).
It serves Stratum V1 over TCP or TLS and the [Stratum V2 Mining Protocol](docs/sv2.md)
over authenticated Noise on macOS and Linux.
Connect it to your own Bitcoin Core node and log in with a Bitcoin payout address.
By default the entire coinbase reward, including transaction fees, goes to that address.
There is no wallet in the pool, account balance, shared reward calculation or payout daemon.

**Development build.** The server has not been independently audited.
Blood 0.0.28 is pre-alpha.
Test your configuration on regtest before entrusting real work to it.

| | Standalone | Server |
|---|---|---|
| Default Stratum event loops | 1 | One per visible logical CPU, capped at 128 |
| Default connection cap | 1,000 | 100,000 |
| Live view | In memory | In memory |
| History | SQLite snapshots | TimescaleDB, with a local SQLite recovery journal |
| Accepted shares | Optional | 14 days by default |
| Additional service | None beyond Bitcoin Core | PostgreSQL with TimescaleDB |

Both modes use the same mining protocols, Bitcoin validation, block submission,
API and embedded browser dashboard. Size the connection limit and history
retention for [your hardware and workload](docs/operations.md#retention-and-capacity).

The pool checks the entire 256-bit network target and queues qualifying
blocks before share accounting. A miner can find a 50-exadiff share or
higher with ordinary pool settings. Assigned difficulty supports values up to
a target of one. See [difficulty and block safety](docs/api.md#difficulty-and-block-safety)
and [offline verification](docs/operations.md#verify-accepted-work).

## Run a native build

See [installation and checksums](docs/installation.md) for each platform,
runtime libraries and the multi-architecture container.

Unpack the archive for your system. Keep the included libraries next to the executable.
Run these commands from a writable data directory. In PowerShell, use
`.\public-pool.exe` in place of `./public-pool`.

```sh
./public-pool init
# Edit pool.toml to point at your own node and RPC cookie.
./public-pool check-config
./public-pool probe
./public-pool run
```

- `init` writes a starter configuration and refuses to overwrite an existing file.
- `check-config` checks settings offline. `probe` requests a full block template
  and verifies the configured chain and tip. When mining IPC is configured,
  it also checks that the socket and RPC report the same tip.
- The dashboard starts at [127.0.0.1:8080](http://127.0.0.1:8080/).
- The default miner endpoint is `stratum+tcp://127.0.0.1:3333`. Set
  `stratum.listen` to your LAN IP and port for other machines.
- The username is `YOUR_BITCOIN_ADDRESS.worker`. The worker suffix is optional.
  For V1, use `x` as the password. To request an initial difficulty use `d=1024`.
- For [SV2](docs/sv2.md), run `./public-pool sv2-keygen authority.key` once
  and set `stratum.sv2_listen` and `stratum.sv2_authority_key`. Give miners
  the printed public key. Standard and Extended Channels both support solo mining.
- Stop with Ctrl+C or SIGTERM so pending batches can drain. Use `--config FILE`
  for another path, or `--profile server` to override the profile in TOML.

RPC long polling defaults to enabled in both modes. Add [Core mining IPC](docs/bitcoin-core.md#mining-ipc)
on macOS or Linux, ZMQ `hashblock`, or both for additional block notifications.
The first valid full template wins, with all its fees.

See the [Bitcoin Core guide](docs/bitcoin-core.md) for a complete regtest
walkthrough or [try a physical miner](docs/testing.md#physical-miner-on-a-private-lan)
from a source checkout. The [operator guide](docs/operations.md) covers TLS, Docker Compose,
TimescaleDB, retention, resource limits and troubleshooting.

## Use the dashboard

Open [Overview](http://127.0.0.1:8080/) on the pool computer. Copy the
URL for your mining protocol and use **Connect miner** for the setup instructions.
A pool with both listeners shows the V1 and V2 URLs separately. The overview
has a copy button for the V2 authority public key. **Connect miner** also
provides the combined URL for clients that expect the key in the path.
A loopback listener only accepts connections from that computer. For a
separate miner, configure the relevant listener on a trusted LAN interface first.

Enter just your payout address and choose **My Miners**. Connected workers
appear first. Worker history includes past sessions with the same name and
follows the selected chart range. Average hashrate covers the entire range,
including idle time. Select a large abbreviated share count to see its exact
value. **Blocks** shows submission outcomes. Select a block hash to copy it.

**High scores** ranks the best accepted share from each of the ten leading
payout addresses across both protocols. It shows a short device name and
the time of the share. The ranking survives raw history expiry. **Donate**
lists the Public Pool project's Lightning and on-chain addresses for
optional mainnet donations. It has no effect on mining rewards or fees.
The footer links to the [source code](https://github.com/benjamin-wilson/public-pool-v2)
and [Terms of Service](http://127.0.0.1:8080/terms).
Operators should review the terms and the official source repository
identified there before offering a public endpoint.

All assets ship inside the executable. The animated network runs in the
browser using WebGL 2 when available, with a Canvas 2D fallback. Move the
pointer or scroll for a subtle change in perspective. **Background motion**
in the footer remembers your preference. The animation stops in a hidden
tab and stays still when your device requests reduced motion.

## Combine independent solo sites

The optional [regional reader](docs/federation.md) serves one headline
hashrate and a separate color for each site's line on the same chart.
Workers, blocks and high scores identify the region. Miners choose where to
look up their address. The operator maintains a reviewed list of HTTPS
origins and can advertise a second V1 endpoint for firmware failover.
A single site runs without the reader or any Node.js dependency.

## Host the dashboard on Cloudflare Pages

Connect the GitHub repository to **Pages** with the `main` production
branch, framework **None**, build command `exit 0`, output directory
`web` and the default repository root. The Pages Function in `functions/`
forwards only read-only dashboard requests under `/api/v1/`.

Set `POOL_API_ORIGIN` to a dedicated HTTPS origin such as
`https://api.example.org` and redeploy. Leave out credentials and paths.
Without an origin the site loads with disconnected status and its API
returns HTTP 503. Configure `web.stratum_endpoint`, `web.tls_endpoint` and
`web.sv2_endpoint` for each active listener so miners see the correct
hostname. Keep Stratum on a DNS-only hostname. Moving a shared hostname
to a web proxy can disconnect miners.

Pages serves Overview, Blocks and miner lookups. Diagnostics is available
on the [internal dashboard](docs/operations.md#private-diagnostics) only.
Keep the backend's HTTP port private. If you publish the origin through
a tunnel, restrict its path to the public [API routes](docs/api.md) too.
For a tunnel that matches the URL path using a regular expression, use

```text
^/api/v1/(pool|network|high-scores|blocks|hashrate|miners/[a-zA-Z0-9]{14,90}(/(workers|hashrate|history))?)$
```

Verify that `/api/v1/diagnostics`, `/metrics` and `/health/admit` are
inaccessible on both public hostnames. Pages requires no Bitcoin Core,
database or signing credentials.

## Build from source

Linux builds target Ubuntu 24.04 on ARM64 or x86-64. Install prerequisites first.

```sh
sudo apt-get install build-essential cmake git curl ca-certificates python3 clang-18 \
  libssl-dev libcurl4-openssl-dev libzmq5 libpq5 openssl
export BLOOD_CC=/usr/bin/clang-18
```

On Apple Silicon use macOS 15 or newer with Xcode Command Line Tools, Python 3,
Perl, CMake and Make. On both platforms, install Rust with Cargo for the SV2
library and its test client. We tested Rust 1.91.1 on Linux. Use
`make SV2=0 bootstrap test build integration` for a V1-only build without Cargo.
For the default build, run the following from this directory.

```sh
make bootstrap
make test build
make regtest
./build/public-pool version
```

The bootstrap installs the pinned compiler and a test node under `.tools/`,
verifies archive hashes, fetches the locked TOML dependency and builds SQLite,
the optional Core IPC adapter and the macOS libraries when needed. The IPC
build uses a C++20 compiler and a pinned Cap'n Proto release. To skip the
adapter, use `make IPC=0 bootstrap test build integration`. Release packages
include the adapter on Unix. Bootstrap does not start a permanent service.
If using a system Blood install, run `blood pkg fetch` and
`python3 scripts/embed.py` before a direct `blood check`, `blood test`
or `blood build`. Use `make package` for a native archive.

`make windows` cross-compiles a Windows x86-64 executable on these systems.
It also requires Ninja, CMake and Perl. The build downloads the pinned
LLVM-MinGW SDK and uses the Windows runtime generated by Blood. See
[build and runtime notes](docs/architecture.md) for portability constraints.

## Project references

- [Architecture and failure handling](docs/architecture.md)
- [API and miner protocol](docs/api.md)
- [Stratum V2 setup and protocol limits](docs/sv2.md)
- [Release and verification tests](docs/testing.md)
- [Third-party software and data](THIRD_PARTY.md)

## License

Public Pool V2 is licensed under the [GNU Affero General Public License,
version 3 only](LICENSE.txt) (`AGPL-3.0-only`). See [third-party notices](THIRD_PARTY.md)
for the libraries and data used by the project.
