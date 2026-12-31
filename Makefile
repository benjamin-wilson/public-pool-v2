SHELL = /bin/sh
export PATH := $(CURDIR)/.tools/bin:$(CURDIR)/.tools/bitcoin-32.1/bin:$(PATH)
export BLOOD_CPU ?= generic
BLOOD ?= .tools/bin/blood
OUT := build/public-pool
IPC ?= 1
SV2 ?= 1
ifeq ($(SV2),1)
SV2_NAME := libpool_sv2.$(if $(filter Darwin,$(shell uname -s)),dylib,so)
SV2_LIB := build/$(SV2_NAME)
ifeq ($(shell uname -s),Darwin)
SV2_LINK := -C link-arg=-Wl,-install_name,@loader_path/$(SV2_NAME)
endif
endif
ifeq ($(IPC),1)
IPC_LIB := build/libpool-tip.$(if $(filter Darwin,$(shell uname -s)),dylib,so)
endif

.PHONY: all bootstrap assets check test dev build regtest integration dashboard-test server-test server-test-docker retention-test windows package windows-package image-package
all: build

bootstrap: vendor/lib/libpp_sqlite.a $(SV2_LIB)
	python3 scripts/bootstrap.py blood core
	$(BLOOD) pkg fetch
ifeq ($(shell uname -s),Darwin)
	sh scripts/macos-deps.sh
endif
ifeq ($(IPC),1)
	$(MAKE) $(IPC_LIB)
endif

assets:
	mkdir -p build
	python3 scripts/embed.py

vendor/lib/libpp_sqlite.a: scripts/bootstrap.py
	python3 scripts/bootstrap.py sqlite

ifeq ($(IPC),1)
$(IPC_LIB): scripts/ipc.py scripts/bootstrap.py native/core_ipc.cpp
	python3 scripts/ipc.py
endif

ifeq ($(SV2),1)
$(SV2_LIB): Makefile native/sv2/Cargo.toml native/sv2/Cargo.lock native/sv2/src/lib.rs
	RUSTFLAGS="$(RUSTFLAGS) --remap-path-prefix=$${CARGO_HOME:-$$HOME/.cargo}=/cargo --remap-path-prefix=$(CURDIR)=." \
		cargo rustc --lib --locked --release --target-dir build/sv2 --manifest-path native/sv2/Cargo.toml -- $(SV2_LINK)
	cp build/sv2/release/$(SV2_NAME) $@
endif

check: assets vendor/lib/libpp_sqlite.a
	$(BLOOD) --frozen check

test: check
	$(BLOOD) --frozen test

dev: assets vendor/lib/libpp_sqlite.a $(IPC_LIB) $(SV2_LIB)
	$(BLOOD) --frozen build --dev -o $(OUT)

build: assets vendor/lib/libpp_sqlite.a $(IPC_LIB) $(SV2_LIB)
	$(BLOOD) --frozen build --release -o $(OUT)

regtest: build
	python3 tests/regtest.py --zmq

integration: regtest
	python3 tests/federation.py
	python3 tests/regtest.py
	python3 tests/hardening.py
	python3 tests/admission.py
	python3 tests/tcp_timeout.py
	python3 tests/reconnect.py
	python3 tests/faults.py
	python3 tests/networks.py
	python3 tests/blocks.py
	python3 tests/distribution.py
	python3 tests/shares.py
	python3 tests/high_scores.py
	python3 tests/history_api.py
	python3 tests/local_storage.py
	python3 tests/tls.py
ifeq ($(SV2),1)
	python3 tests/sv2.py
	python3 tests/sv2_shares.py
endif
ifeq ($(IPC),1)
	python3 tests/ipc.py
endif

.PHONY: regions-test regions-browser-test
regions-test: build
	node --test tests/pages.mjs tests/regions.mjs
	python3 tests/federation.py --reader

regions-browser-test: assets
	NODE_PATH="$(CURDIR)/.tools/node_modules" node tests/regions-dashboard.cjs

dashboard-test: build
	NODE_PATH="$(CURDIR)/.tools/node_modules" python3 tests/dashboard.py

server-test: build
	python3 tests/server.py

server-test-docker: build
	python3 tests/server.py --docker

retention-test: assets vendor/lib/libpp_sqlite.a
	BLOOD="$(abspath $(BLOOD))" python3 tests/retention.py

windows: assets
	sh scripts/windows.sh

package: build
	python3 scripts/package.py

windows-package: windows
	python3 scripts/package.py --target windows-x86_64

image-package:
	python3 scripts/package.py --image
