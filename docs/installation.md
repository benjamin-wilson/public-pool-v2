# Install a development build

Public Pool is a console application with an embedded web dashboard. It needs
a running Bitcoin Core node. Try the [private regtest walkthrough](bitcoin-core.md#private-end-to-end-test)
before connecting a miner. Standalone mode requires no database service or
web build. Server mode also needs a TimescaleDB database and a local directory
for its recovery journal.

## Choose an archive

| Archive suffix | System | Requirements |
|---|---|---|
| `macos-arm64.tar.gz` | Apple Silicon, macOS 15 or later | Keep `libzmq.5.dylib` beside the program |
| `linux-arm64.tar.gz` | Linux AArch64 | Ubuntu 24.04 runtime libraries below |
| `linux-x86_64.tar.gz` | Linux x86-64 | Ubuntu 24.04 runtime libraries below |
| `windows-x86_64.zip` | Windows x64 | Keep `libzmq.dll` beside the program |
| `oci.tar.gz` | Linux ARM64 and AMD64 containers | Docker Engine with multi-platform image support and Compose v2 |

For optional [Core mining IPC](bitcoin-core.md#mining-ipc) keep
`libpool-tip.dylib` (macOS) or `libpool-tip.so` (Linux) next to the program.
For [native Stratum V2](sv2.md), keep `libpool_sv2.dylib` on macOS or
`libpool_sv2.so` on Linux next to the executable. The adapter loads only
when configured or using the key commands. Packaged binaries do not need
Cargo installed. Windows currently supports V1 with optional TLS, RPC long
polling and ZMQ over TCP.

These are unsigned development builds. They have no Apple notarization or
Microsoft publisher signature. Verify the source and use a trusted copy of
`SHA256SUMS`. A matching hash checks the bytes against that copy. Windows
has been exercised under Wine. See [test coverage](testing.md) for limits.

In the directory containing all five downloads, verify the complete set.

```sh
shasum -a 256 -c SHA256SUMS  # macOS
sha256sum -c SHA256SUMS     # Linux
```

For a single download compute its hash and compare it to its entry in
`SHA256SUMS`. PowerShell users can use `Get-FileHash -Algorithm SHA256`.

## Linux

Install the shared libraries. The second command adds the optional ZMQ,
server PostgreSQL and Core mining IPC dependencies.

```sh
sudo apt-get install ca-certificates libssl3t64 libcurl4t64
sudo apt-get install libzmq5 libpq5 libstdc++6
```

Unpack a single archive. Replace `x86_64` with `arm64` on ARM.

```sh
tar xzf public-pool-0.1.0-rc.7-linux-x86_64.tar.gz
cd public-pool-0.1.0-rc.7-linux-x86_64
./public-pool version
./public-pool init
```

## macOS

```sh
tar xzf public-pool-0.1.0-rc.7-macos-arm64.tar.gz
cd public-pool-0.1.0-rc.7-macos-arm64
./public-pool version
./public-pool init
```

The archive links SQLite and OpenSSL statically and uses system curl.
For the server profile, install
`libpq` with Homebrew under `/opt/homebrew`. The loader also checks the
executable's directory for `libpq.5.dylib`. If platform policy requires
signed software, build locally using the [source instructions](../README.md#build-from-source).

## Windows

Extract the entire archive before running it. From PowerShell use the following.

```powershell
$zip = "public-pool-0.1.0-rc.7-windows-x86_64.zip"
Get-FileHash -Algorithm SHA256 $zip
Expand-Archive $zip -DestinationPath .
Set-Location public-pool-0.1.0-rc.7-windows-x86_64
.\public-pool.exe version
.\public-pool.exe init
notepad.exe pool.toml
```

For the server profile install a trusted x64 PostgreSQL client, including
`libpq.dll` and its dependencies. Keep the installation and library directories
writable only by trusted users. Use TCP for the optional ZMQ connection.

## Connect and start

1. Edit `pool.toml`. Use [the Core guide](bitcoin-core.md) to set the chain,
   RPC URL and cookie path or dedicated credentials. Never share a wallet key
   with this application. Choose a writable `storage.path` per network and
   profile. Relative paths use the current working directory.
2. To connect other machines, change `stratum.listen` to the pool host's LAN
   address and port. Keep the web listener local unless you have configured
   access controls. Use the [operator guide](operations.md) for TLS and fees.
3. Run the following commands from that directory. Replace `./public-pool`
   with `.\public-pool.exe` on Windows.

```sh
./public-pool check-config
./public-pool probe
./public-pool run
```

4. Open [the dashboard](http://127.0.0.1:8080/). Check the chain, latest job,
   fee, storage state and miner port. `/health/ready` should return HTTP 200.
5. Set the miner pool URL to `stratum+tcp://HOST:3333` with your chosen host
   and port. Use your own payout address as the username followed by an
   optional `.worker` suffix. The password `x` enables variable difficulty.
   Check the active connection and accepted shares at that address.
6. Stop with Ctrl+C. Keep the configuration and SQLite data when upgrading.
   Use a stable data directory separate from the unpacked program for a
   long-running installation. You can invoke the executable by its absolute
   path from the data directory.

## Docker

Load the OCI archive and choose a Compose configuration from the source
checkout or any extracted native archive. The container uses the same server
program and includes the optional client libraries.

```sh
docker load -i public-pool-0.1.0-rc.7-oci.tar.gz
docker run --rm public-pool:local version
```

See [Docker image load](https://docs.docker.com/reference/cli/docker/image/load/)
and [the containerd image store](https://docs.docker.com/engine/storage/containerd/)
for multi-platform support. From a source checkout you can alternatively run
`docker build -t public-pool:local .` for a single host architecture.

Follow [the Compose setup](operations.md#docker-compose) to supply credentials,
select the deployment mode and create persistent volumes. The distributed
configuration connects to an existing node. No app store registration or
cloud account is required.
