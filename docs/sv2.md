# Native Stratum V2

Public Pool implements the [Mining Protocol](https://stratumprotocol.org/specification/05-mining-protocol/)
on its own Noise-encrypted TCP listener. It accepts Standard and Extended
channels on macOS and Linux in both storage profiles. V1 TCP, V1 TLS and
native V2 can operate together. Each V2 channel gets an independent solo
payout, assignment and submission history. The server uses Bitcoin Core's
complete template, with fees. Job Declaration, miner-selected templates,
Template Distribution and shared accounting are outside this implementation.

## First connection

Keep the SV2 library from the release next to the executable. Create the
authority **once**, outside the checkout and image build directory. Run
these commands from the installation directory as the pool service user.

```sh
umask 077
mkdir -p "$HOME/.public-pool"
./public-pool sv2-keygen "$HOME/.public-pool/authority.key"
./public-pool sv2-pubkey "$HOME/.public-pool/authority.key"
```

Both commands print the public identity. The first creates a new file with
mode 0600 and refuses to overwrite an existing path. The second reads the
same key. Store an encrypted backup. Never share the file or use a wallet
key. When migrating an existing endpoint, compare the displayed public key
to the identity miners already trust before moving traffic. A change of
authority requires distributing the new public identity to miners.

The reader accepts an existing 32-byte secret encoded as 64 hexadecimal
characters or the Stratum Reference Implementation's Base58Check encoding.
The file must be regular, at most 128 bytes, without a final symlink,
group write or execute permission, or any access for others. Prefer
0600 or 0400. A controlled 0440 group mount also works.

Add the settings to the corresponding tables in an existing pool.toml.
Use an absolute path readable by the service user. The example binds
both listeners to loopback for a local check.

```toml
[stratum]
listen = "127.0.0.1:3333"
sv2_listen = "127.0.0.1:34254"
sv2_authority_key = "/absolute/path/to/authority.key"
sv2_max_channels = 1000

[web]
listen = "127.0.0.1:8080"
# sv2_endpoint = "solo.example.org:34254"
```

For V2 only, set `stratum.listen = ""` and leave the V1 display endpoint,
binary upstream and TLS listener unset. For a LAN miner, bind the V2 listener
to the appropriate LAN address and allow TCP on that port. An optional
`web.sv2_endpoint` overrides only the advertised host and port.
Run `./public-pool check-config`, `./public-pool probe` and then
`./public-pool run` with the same configuration. A disabled V2 listener
does not require an authority key or a loaded SV2 library.

1. Select Stratum V2 in the miner. Set the address to
   `stratum2+tcp://HOST:34254`, or use separate host and port fields.
2. Verify the authority public key with the operator and enter it in the
   key field. For clients expecting one string, **Connect miner** offers
   `stratum2+tcp://HOST:34254/PUBLIC_KEY`. The overview has separate
   copy buttons for the endpoint and the key.
3. Set the user identity to `ADDRESS.worker`, using a valid payout address
   for the configured Bitcoin network. There is no V1 password field.
   Noise provides the [transport security](https://stratumprotocol.org/specification/04-protocol-security/).
   Leave any separate TLS option off.
4. In **Diagnostics** check the handshake and Standard or Extended channel
   counts. In **My Miners** look up the payout address and confirm shares.
   A handshake alone does not open a mining channel.

## Jobs and channel limits

The server negotiates Mining Protocol version 2. It supports the standard-job
requirement flag and the version-rolling requirement flag when available.
It rejects work selection, unsupported requirements and other protocols.
Each channel uses its own single-member group and payout. Standard jobs
supply a Merkle root and use a 12-byte fixed extranonce. Extended jobs
supply coinbase parts, a Merkle path, a four-byte prefix and eight bytes for
the miner. A request requiring more than eight miner-controlled bytes fails.

A new tip sends a future job followed by `SetNewPrevHash`. This invalidates
older jobs, including after a reorganization back to a previous parent.
Same-parent updates can produce immediately active jobs. A target change
sends `SetTarget` and a fresh job. The original job retains its own target
for late submissions. The permitted rolling mask is `0x1fffffe0`. Required
template bits take priority. A connection using rolling must renegotiate
if a later template makes the negotiated behavior unavailable.

Nominal hashrate is an initial difficulty hint. A zero hint uses the configured
start difficulty. Negative and nonfinite hints or a zero maximum target are
rejected. The pool converts target limits to integer microdifficulty, respects
the configured minimum and retargets channels independently. Both protocols
use the same full 256-bit network comparison, dispatch queue, coinbase and
audit format. The success message's 64-bit sum truncates fractions and
saturates at the unsigned maximum. This wire summary is calculated after
block dispatch. Use stored exact credited work for accounting.

| Limit | Behavior |
|---|---|
| Socket capacity | Shared `stratum.max_connections` across listeners |
| Channels | Up to 32 per connection and `stratum.sv2_max_channels` pool-wide, defaulting to socket capacity |
| Combined reservations | At most 1,000,000 sockets and channels combined |
| Message body | 4,096 bytes, authenticated header checked before body allocation |
| Per-second budget | 64 messages plus 64 per open channel per connection, with up to 64 open requests and 64 updates |
| Inactivity | 15 seconds with no open channels, then `stratum.idle_timeout_seconds` |
| Backpressure | 64 KiB queued output, 10 seconds blocked |

Setup errors, channel errors and share errors have separate counters.
A rejected share on a known channel receives its channel ID, sequence
number and a fixed reason such as `difficulty-too-low`, `duplicate-share`,
`stale-share`, `invalid-job-id`, `version-rolling-not-allowed` or
`bad-extranonce-size`. Invalid channel IDs count as channel errors.
See [delivery measurements](api.md#delivery-measurements) for details.

## Containers

Use the [Compose setup](operations.md#docker-compose) for the node credentials
and storage first. Supply the host key file by absolute path. Make it
readable by the container user (UID 10001 for the default image).
The read-only bind mount places only that file at `/run/solo-sv2.key`.

```sh
export POOL_SV2_KEY="$HOME/.public-pool/authority.key"
export POOL_SV2_BIND=127.0.0.1 POOL_SV2_PORT=34254
docker compose -f compose.yaml -f compose.sv2.yaml config --quiet
docker compose -f compose.yaml -f compose.sv2.yaml up -d
```

For server mode include `-f compose.server.yaml` in both commands.
`POOL_WEB_SV2_ENDPOINT` controls the advertised endpoint and
`POOL_STRATUM_SV2_MAX_CHANNELS` controls channel capacity. The native
listener operates independently of [binary forwarding](operations.md#binary-forwarding)
on a V1 port.
