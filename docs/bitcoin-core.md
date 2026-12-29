# Bitcoin Core connection guide

Public Pool requests work from one trusted, synchronized Bitcoin Core node.
The pool does not need a wallet, private keys, transaction index or address index.
A login authorizes its own payout script. Anyone can mine to any valid address
on the configured network. Confirm that your miners are using the intended address.

## Restarting after an outage

Check `bitcoin-cli getblockchaininfo` and run `public-pool probe --config pool.toml`.
Core can offer a template after leaving initial block download while it still
has known headers to validate. At startup and on the regular chain check,
the pool requires `initialblockdownload=false` and matching `blocks` and
`headers` heights in the same reply.
Probe code `-1008` means the heights differ.

During a detected gap, `/health/live` stays available while `/health/ready`
and `/health/admit` return 503. The pool retries automatically. It keeps the
submission path open for solutions to previously issued jobs. A tip hint
can wake the retry early. Healthy ZMQ notifications still go straight to
the full template request.

Matching heights only describe the chain the node knows about. After an
outage, verify that Core has active peers, compare its tip with an independent
source and check that the pool's `prevhash` equals Core's `bestblockhash`.

## Node settings

Use a local node when possible. These lines enable RPC and an optional fast
block hint on the loopback interface in `bitcoin.conf`.

```ini
server=1
zmqpubhashblock=tcp://127.0.0.1:28332
```

Restart the node after changing these options. Leave capacity in the RPC thread
pool for a long poll, ordinary template requests, submissions and header checks.
Core's [long-poll handler](https://github.com/bitcoin/bitcoin/blob/v32.1/src/rpc/mining.cpp)
can wait indefinitely on a quiet chain. Avoid proxies with fixed read
timeouts on this route. A client disconnect can leave Core's RPC worker
waiting until a tip or mempool update. Check `bitcoin-cli getrpcinfo` for
older `getblocktemplate` calls if other RPCs start timing out.
The pool rereads a cookie for each RPC, including after a node restart. Set the
correct absolute path in `pool.toml`. When using a custom Bitcoin data directory,
use the cookie in that directory's network subdirectory.

```toml
network = "mainnet"
[bitcoin]
rpc_url = "http://127.0.0.1:8332"
cookie_file = "/path/to/bitcoin/data/.cookie"
zmq_hashblock = "tcp://127.0.0.1:28332"
```

| Network | Default RPC port | Cookie relative to the node data directory |
|---|---:|---|
| mainnet | 8332 | `.cookie` |
| testnet4 | 48332 | `testnet4/.cookie` |
| regtest | 18443 | `regtest/.cookie` |
| signet | 38332 | `signet/.cookie` |

A configured URL takes precedence over the default port. Update the sample URL
when changing networks. For a Windows path use a TOML literal string such as
`cookie_file = 'C:\Bitcoin\regtest\.cookie'`.

The supported signet case is a private chain with the `OP_TRUE` challenge
(`51`). The public signet requires an authorized block signature. This build
has no signet signer. See [BIP 325](https://github.com/bitcoin/bips/blob/master/bip-0325.mediawiki).

The ZMQ setting is optional. Set it only if your node publishes **hashblock**
and the pool has libzmq. The pool keeps RPC long polling active by default.
When several pools share a small RPC thread pool, set `longpoll = "disabled"`
in `[bitcoin]` on additional instances. This removes the long-running RPC
and leaves the five-second chain check and 30-second template refresh in place.
Configure ZMQ or IPC for prompt tip changes and verify the source of the next job.
A new hash from ZMQ or mining IPC prompts a full template request unless
the parent has already been published. The first valid current template wins.
The pool never sends an empty placeholder ahead of it.

## Mining IPC

On macOS and Linux, the optional IPC adapter calls Bitcoin Core's
[`Mining.getTip` and `Mining.waitTipChanged`](https://github.com/bitcoin/bitcoin/blob/v32.1/src/ipc/capnp/mining.capnp)
over a local Unix socket. This setup was tested with the
[multiprocess build](https://github.com/bitcoin/bitcoin/blob/v32.1/doc/multiprocess.md)
in Core 32.1. Use one node for both RPC and IPC. RPC still supplies full
templates, checks chain health and submits blocks.

**Access to this socket grants unauthenticated RPC access.** Use a private
directory accessible only to trusted accounts. Do not expose the socket
to miners, share a wallet directory, or make it world-writable. Review
`bitcoin -m node -help` under `-ipcbind` before enabling it.

For a pool and node running as the same account, create a dedicated
directory, then use this launch option when starting the node with its
usual settings. Stop the existing node cleanly before changing its launch
command. The example assumes that RPC is enabled.

```sh
install -d -m 700 "$HOME/.bitcoin-ipc"
bitcoin -m node -ipcbind="unix:$HOME/.bitcoin-ipc/node.sock"
```

Set `ipc_socket` in the existing `[bitcoin]` section of `pool.toml`. Use
the actual absolute path, up to 103 bytes, without the `unix:` prefix.
Keep the RPC URL and credentials. A ZMQ `ipc://` endpoint is a different
protocol and belongs in `zmq_hashblock`.

```toml
[bitcoin]
rpc_url = "http://127.0.0.1:8332"
cookie_file = "/home/miner/.bitcoin/.cookie"
ipc_socket = "/home/miner/.bitcoin-ipc/node.sock"
```

The environment equivalent is `POOL_BITCOIN_IPC_SOCKET`. Run
`./public-pool probe` to verify a matching tip. A missing or unresponsive
socket produces `-1004`. If `-1005` persists on a stable tip, check that
IPC and RPC refer to the same node. During normal operation the pool
automatically retries a lost socket while RPC and any configured ZMQ
subscriber stay active. See Diagnostics for the IPC connection state,
notification count and source of the latest job.

## Separate machines and containers

Never expose RPC or ZMQ to the internet. Bitcoin Core's RPC authentication
does not encrypt HTTP. Restrict access with the network, interface binding
and firewall, or use a protected tunnel. See the Core documentation on
[RPC security](https://github.com/bitcoin/bitcoin/blob/v32.1/doc/JSON-RPC-interface.md)
and [ZMQ](https://github.com/bitcoin/bitcoin/blob/v32.1/doc/zmq.md).

Use a dedicated RPC account when the pool cannot share the cookie. Generate
a password with Core's [rpcauth script](https://github.com/bitcoin/bitcoin/tree/v32.1/share/rpcauth).
Add its generated `rpcauth` line to the node. Pass the original user and password
to the pool as `POOL_BITCOIN_USER` and `POOL_BITCOIN_PASSWORD`. If both are
configured they take precedence over the cookie. The methods the pool uses
are `getblockchaininfo`, `getblocktemplate`, `submitblock` and `getblockheader`.
Review Core's `rpcwhitelistdefault` behavior for all other RPC users before
enabling per-user allowlists.

Inside a container, `127.0.0.1` names the container itself. Use a private
service name or the host gateway. Bind Core only on the required private
interface and allow only the pool network. If sharing a cookie, mount a
restricted read-only directory so replacement of the cookie on restart is visible.

## Private end-to-end test

From a source checkout, `make regtest` starts a fresh, disconnected Bitcoin
Core instance, creates an ephemeral regtest wallet and mines to maturity.
It then creates a fee-paying transaction, connects TCP and TLS miners,
submits two solutions, inspects the coinbase outputs, triggers a reorg,
and verifies the live dashboard API and restart history. The temporary
node, wallet, TLS key and pool database are discarded at the end.

To run manually from a writable directory with `bitcoind` and `bitcoin-cli`
on PATH, use an empty data directory and unused ports.

```sh
mkdir -p local-node
bitcoind -regtest -datadir="$PWD/local-node" -listen=0 -connect=0 -dnsseed=0 -daemonwait
bitcoin-cli -regtest -datadir="$PWD/local-node" createwallet local
address=$(bitcoin-cli -regtest -datadir="$PWD/local-node" getnewaddress)
bitcoin-cli -regtest -datadir="$PWD/local-node" generatetoaddress 101 "$address"
```

Create `regtest.toml` with the following settings.

```toml
network = "regtest"
[bitcoin]
cookie_file = "local-node/regtest/.cookie"
[storage]
path = "regtest.sqlite3"
```

Use `./public-pool probe --config regtest.toml` followed by
`./public-pool run --config regtest.toml`. Connect with the regtest address
printed by `echo "$address"`. Stop the pool and then run
`bitcoin-cli -regtest -datadir="$PWD/local-node" stop` when finished.
Regtest coins have no monetary value.
