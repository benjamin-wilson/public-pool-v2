// Test-only client. Compile with the firmware checkout, never into Public Pool.
#include "stratum_api.h"
#include "stratum_socket.h"
#include "utils.h"
#include "mining.h"

int stratum_socket_send_all(esp_transport_handle_t fd, const void *data, int len) {
    for (int i = 0; i < len;) {
        int n = (int)send(*fd, (const char *)data + i, len - i, 0);
        if (n < 1) return -1;
        i += n;
    }
    return len;
}

int main(int argc, char **argv) {
    assert(argc == 3);
    int fd = atoi(argv[1]);
    const char *login = argv[2];
    struct sockaddr_in endpoint;
    socklen_t len = sizeof endpoint;
    assert(getpeername(fd, (struct sockaddr *)&endpoint, &len) == 0);
    assert(endpoint.sin_family == AF_INET && ntohl(endpoint.sin_addr.s_addr) == INADDR_LOOPBACK);
    uint32_t mask = 0;
    unsigned char extra1[4], hash[32];
    stratum_rx_stream_t rx = {0};
    StratumApiV1Message msg = {0};
    miner_job_t source = {0};
    assert(stratum_rx_stream_init(&rx));
    assert(STRATUM_V1_configure_version_rolling(&fd, 1, &mask) > 0);
    assert(STRATUM_V1_subscribe(&fd, 2, "BM1370") > 0);
    assert(STRATUM_V1_authorize(&fd, 3, login, "x") > 0);
    bool subscribed = false, authorized = false, suggested = false, extra = false;
    bool solved = false, accepted = false, next = false;
    double difficulty = 0;
    int jobs = 0;
    for (int i = 0; i < 24 && !(accepted && next); ++i) {
        STRATUM_V1_reset_message(&msg);
        assert(STRATUM_V1_receive_message(&fd, &rx, &msg, &source, NULL) == STRATUM_V1_RX_OK);
        switch (msg.method) {
        case STRATUM_RESULT_CONFIGURE:
            assert(msg.message_id == 1 && msg.response_success && msg.version_mask == 0x1fffe000);
            mask = msg.version_mask;
            break;
        case STRATUM_RESULT_SUBSCRIBE:
            assert(msg.message_id == 2 && msg.response_success && msg.extranonce_2_len == 8);
            assert(strlen(msg.extranonce_str) == 8 && hex2bin(msg.extranonce_str, extra1, 4) == 4);
            subscribed = true;
            break;
        case STRATUM_RESULT:
            assert(msg.response_success);
            if (msg.message_id == 3) {
                authorized = true;
                assert(STRATUM_V1_suggest_difficulty(&fd, 4, 512) > 0);
                assert(STRATUM_V1_extranonce_subscribe(&fd, 5) > 0);
            } else if (msg.message_id == 4) suggested = true;
            else if (msg.message_id == 5) extra = true;
            else if (msg.message_id == 6) accepted = true;
            else assert(0);
            break;
        case MINING_SET_DIFFICULTY:
            difficulty = msg.new_difficulty;
            break;
        case MINING_NOTIFY: {
            assert(msg.job == &source && authorized && subscribed && mask == 0x1fffe000);
            assert(source.nbits == 0x207fffff); // Regtest only.
            if (jobs++ == 0) {
                assert(source.clean_jobs && difficulty == 100000 && source.merkle_path_count == 8);
                break;
            }
            if (solved) {
                next = source.clean_jobs;
                break;
            }
            assert(suggested && difficulty == 512 && !source.clean_jobs && source.merkle_path_count == 8);
            source.extranonce1_len = 4;
            source.extranonce2_len = 8;
            memcpy(source.extranonce1, extra1, 4);
            source.version_mask = mask;
            diff_to_target(difficulty, source.pool_target);
            asic_job_t job = {0};
            assert(mining_build_asic_job(&source, 0x1234, 0, &job));
            uint8_t target[32];
            nbits_to_target(job.nbits, target);
            uint32_t version = increment_bitmask(job.version, job.version_mask);
            assert(version != job.version);
            for (uint32_t nonce = 0; nonce < 128; ++nonce) {
                assert(mining_nonce_hash(&job, nonce, version, hash));
                if (!uint256_lte(hash, target)) continue;
                assert(STRATUM_V1_submit_share(&fd, 6, login, job.job_id, job.extranonce2,
                       job.ntime, nonce, version & job.version_mask, NULL) > 0);
                solved = true;
                break;
            }
            assert(solved);
            break;
        }
        default: assert(0);
        }
    }
    assert(accepted && solved && next && extra);
    STRATUM_V1_reset_message(&msg);
    stratum_rx_stream_free(&rx);
    free(source.coinbase_prefix);
    free(source.coinbase_suffix);
    for (int i = 31; i >= 0; --i) printf("%02x", hash[i]);
    puts("");
    return 0;
}
