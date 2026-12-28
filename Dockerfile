# syntax=docker/dockerfile:1
# Run Cargo and its build scripts natively on the builder, including for
# multi-architecture builds. Only the shared library goes into the image.
FROM --platform=$BUILDPLATFORM rust:1.91.1-slim-bookworm@sha256:8514999d4786ef12efe89239e86b3d0a021b94b9d35108c8efe6c79ca7dc1a65 AS noise
ARG TARGETARCH
ARG BUILDARCH
RUN set -eu; \
    case "$TARGETARCH" in amd64) arch=x86_64 ;; arm64) arch=aarch64 ;; *) exit 1 ;; esac; \
    echo "$arch" > /arch; \
    if [ "$TARGETARCH" = "$BUILDARCH" ]; then packages="gcc libc6-dev"; \
    else packages="gcc-$(echo "$arch" | tr _ -)-linux-gnu libc6-dev-${TARGETARCH}-cross"; fi; \
    apt-get update; apt-get install -y --no-install-recommends $packages; rm -rf /var/lib/apt/lists/*; \
    rustup target add "$arch-unknown-linux-gnu"
WORKDIR /source
COPY native/sv2/Cargo.toml native/sv2/Cargo.lock native/sv2/
COPY native/sv2/src/ native/sv2/src/
RUN set -eu; \
    arch=$(cat /arch); \
    target="$arch-unknown-linux-gnu"; \
    cargo build --locked --release --manifest-path native/sv2/Cargo.toml --target-dir build/sv2 \
        --target "$target" --config "target.$target.linker='$arch-linux-gnu-gcc'"; \
    cp "build/sv2/$target/release/libpool_sv2.so" /libpool_sv2.so

FROM ubuntu:24.04 AS builder
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates git curl python3 clang-18 binutils g++ cmake make libssl-dev libcurl4-openssl-dev \
    && rm -rf /var/lib/apt/lists/* \
    && ln -s /usr/bin/clang-18 /usr/local/bin/clang
WORKDIR /source
COPY scripts/bootstrap.py scripts/
RUN python3 scripts/bootstrap.py blood sqlite
COPY scripts/ipc.py scripts/
RUN python3 scripts/ipc.py --dependencies-only
ENV PATH="/source/.tools/bin:${PATH}" BLOOD_CPU=generic
COPY package.blood package.lock ./
COPY native/ native/
RUN python3 scripts/ipc.py
COPY scripts/embed.py scripts/
COPY web/ web/
COPY src/ src/
COPY tests/fixtures/bitaxe.json tests/fixtures/
RUN python3 scripts/embed.py && blood pkg fetch && blood --frozen check && blood --frozen test \
    && blood --frozen build --release -o /public-pool \
    && /public-pool init --config /pool.toml && /public-pool check-config --config /pool.toml

FROM ubuntu:24.04 AS runtime
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates libstdc++6 libssl3t64 libcurl4t64 libpq5 libzmq5 curl \
    && rm -rf /var/lib/apt/lists/* && mkdir -p /data && chown 10001:10001 /data
COPY --from=builder /public-pool /usr/local/bin/public-pool
COPY --from=builder /source/build/libpool-tip.so /usr/local/bin/
COPY --from=noise /libpool_sv2.so /usr/local/bin/
COPY --from=builder /pool.toml /etc/public-pool/pool.toml
COPY --from=builder /source/.tools/bin/LICENSE /usr/share/doc/public-pool/BLOOD-LICENSE.txt
COPY --from=builder /source/.tools/bin/THIRD-PARTY-NOTICES.md /usr/share/doc/public-pool/
COPY --from=builder /source/.tools/bin/UNICODE-LICENSE.txt /usr/share/doc/public-pool/
COPY --from=builder /source/.tools/ipc-schemas/COPYING /usr/share/doc/public-pool/BITCOIN-CORE.txt
COPY --from=builder /source/.tools/capnproto-c++-1.6.1/LICENSE.txt /usr/share/doc/public-pool/CAPNP.txt
COPY LICENSE.txt THIRD_PARTY.md /usr/share/doc/public-pool/
COPY native/sv2/NOTICES.txt /usr/share/doc/public-pool/SV2.txt
USER 10001:10001
WORKDIR /data
ENV POOL_WEB_LISTEN=0.0.0.0:8080 POOL_STRATUM_LISTEN=0.0.0.0:3333
EXPOSE 3333 3334 34254 8080
VOLUME ["/data"]
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fsS --max-time 4 http://127.0.0.1:8080/health/live || exit 1
ENTRYPOINT ["/usr/local/bin/public-pool"]
CMD ["run","--config","/etc/public-pool/pool.toml"]
