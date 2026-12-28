// Optional Bitcoin Core mining IPC binding. Only the tip hash crosses
// the C ABI. The Blood coordinator is responsible for requesting templates,
// handling races with other transports and validating the chain.
#include "init.capnp.h"
#include "mining.capnp.h"
#include <capnp/ez-rpc.h>
#include <kj/async-io.h>
#include <kj/debug.h>
#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstring>
#include <mutex>
#include <string>
#include <thread>

namespace {
using Hash = std::array<unsigned char, 32>;
using Init = ipc::capnp::messages::Init;

// KJ's event loop must be created, used and destroyed on one OS thread.
// Coalesce multiple notifications when the consumer is busy. A timeout
// bounds shutdown even when the peer accepts but never answers.
struct Subscription {
    std::mutex lock;
    std::condition_variable ready;
    std::atomic<bool> closing{false};
    bool pending = false;
    bool failed = false;
    Hash latest{};
    std::thread thread;

    explicit Subscription(std::string socket)
        : thread([this, endpoint="unix:" + socket] { listen(endpoint); }) {}

    ~Subscription() {
        closing.store(true);
        thread.join();
    }

    void listen(const std::string& endpoint) noexcept {
        try {
            capnp::EzRpcClient client(endpoint.c_str());
            auto& scope = client.getWaitScope();
            auto& timer = client.getIoProvider().getTimer();
            auto call = [&](auto request) {
                return timer.timeoutAfter(2 * kj::SECONDS, request.send().dropPipeline()).wait(scope);
            };
            auto init = client.getMain<Init>();
            auto threads = call(init.constructRequest()).getThreadMap();
            auto create = threads.makeThreadRequest();
            create.setName("pool-tip");
            auto remote = call(kj::mv(create)).getResult();
            auto attach = init.makeMiningRequest();
            attach.initContext().setThread(remote);
            auto mining = call(kj::mv(attach)).getResult();
            auto initial = mining.getTipRequest();
            initial.initContext().setThread(remote);
            auto tip = call(kj::mv(initial));
            KJ_REQUIRE(tip.getHasResult(), "Bitcoin Core has no active tip");
            auto current = tip.getResult().getHash();

            Hash parent{};
            bool first = true;
            auto update = [&](capnp::Data::Reader hash) {
                KJ_REQUIRE(hash.size() == parent.size(), "Invalid tip length");
                if (first || !std::equal(parent.begin(), parent.end(), hash.begin())) {
                    std::copy(hash.begin(), hash.end(), parent.begin());
                    first = false;
                    {
                        std::lock_guard<std::mutex> hold(lock);
                        latest = parent;
                        pending = true;
                    }
                    ready.notify_one();
                }
            };
            update(current);
            while (!closing.load()) {
                auto wait = mining.waitTipChangedRequest();
                wait.initContext().setThread(remote);
                wait.setCurrentTip(kj::arrayPtr(parent.data(), parent.size()));
                wait.setTimeout(750.0); // Core uses milliseconds.
                auto reply = call(kj::mv(wait));
                update(reply.getResult().getHash());
            }
        } catch (...) {
            std::lock_guard<std::mutex> hold(lock);
            failed = true;
            ready.notify_one();
        }
    }
};
} // namespace

extern "C" {
__attribute__((visibility("default")))
void* pool_tip_open(const char* path) noexcept {
    try {
        return new Subscription(path);
    } catch (...) {
        return nullptr;
    }
}

__attribute__((visibility("default")))
int pool_tip_wait(void* handle, unsigned char* output) noexcept {
    try {
        auto& state = *static_cast<Subscription*>(handle);
        std::unique_lock<std::mutex> hold(state.lock);
        state.ready.wait_for(hold, std::chrono::milliseconds(250),
                             [&] { return state.pending || state.failed; });
        if (state.pending) {
            std::memcpy(output, state.latest.data(), state.latest.size());
            state.pending = false;
            return 1;
        }
        return state.failed ? -1 : 0;
    } catch (...) {
        return -1;
    }
}

__attribute__((visibility("default")))
void pool_tip_close(void* handle) noexcept {
    delete static_cast<Subscription*>(handle);
}
} // extern "C"
