# Third-party software and data

The native packages include the notices below for the components they bundle.
The Docker image uses distribution packages. See their copyright notices under
`/usr/share/doc` in the image.

- [Blood 0.0.25 and its TOML module](https://github.com/anomalyco/blood/tree/v0.0.25)
  include MIT-licensed code, Unicode data and third-party components. The
  compiler distribution supplies the notices in `licenses/blood/`.
- macOS and Windows builds link [OpenSSL 3.5.10](https://github.com/openssl/openssl/tree/openssl-3.5.10)
  under Apache 2.0. See `licenses/OpenSSL.txt`.
- Those two builds also ship an unmodified build of libzmq 4.3.5 under the Mozilla
  Public License 2.0. See `licenses/ZeroMQ.txt` and the
  [corresponding source archive](https://github.com/zeromq/libzmq/releases/download/v4.3.5/zeromq-4.3.5.tar.gz).
- All builds use the [SQLite 3.55.0 amalgamation](https://www.sqlite.org/2026/sqlite-amalgamation-3550000.zip).
  See SQLite's [public domain statement](https://sqlite.org/copyright.html).
- Unix packages include an optional IPC adapter built from the MIT-licensed
  [Bitcoin Core 32.1 schemas](https://github.com/bitcoin/bitcoin/tree/v32.1/src/ipc/capnp)
  and [Cap'n Proto 1.6.1](https://capnproto.org/capnproto-c++-1.6.1.tar.gz).
  See `licenses/Bitcoin-Core.txt` and `licenses/CapnProto.txt` or the
  corresponding notices in `/usr/share/doc/public-pool` in the image.
- The optional Unix SV2 adapter uses [Stratum Reference Implementation](https://github.com/stratum-mining/stratum)
  crates `noise_sv2` 2.1.0 and `framing_sv2` 9.0.0, Rust bindings for
  libsecp256k1, Base58Check and their dependencies. See
  `native/sv2/Cargo.lock` and `native/sv2/NOTICES.txt`, shipped as
  `licenses/SV2.txt` or `/usr/share/doc/public-pool/SV2.txt` in the image.
  The separate SRI client, parser and codec in `tests/sv2-client` only run in tests.
- Windows builds use [libcurl 8.24.0](https://curl.se/download/curl-8.24.0.tar.xz)
  with Schannel
  and [LLVM-MinGW](https://github.com/mstorsjo/llvm-mingw/releases/tag/20261215).
  See `licenses/curl.txt` and `licenses/LLVM.txt`.
- System libcurl is used on Linux and macOS. Linux also uses the
  system OpenSSL. libpq and libzmq are loaded on demand. Neither PostgreSQL,
  TimescaleDB nor Bitcoin Core is embedded in the executable.

The project uses the Public Pool mark from the original Public Pool UI.
The miner replay fixture is adapted from the original Public Pool tests.

The optional firmware test compiles separately supplied
[ESP-Miner](https://github.com/benjamin-wilson/ESP-Miner) sources with
[yyjson](https://github.com/ibireme/yyjson) in a temporary directory.
Those sources and the resulting test program are excluded from releases.
