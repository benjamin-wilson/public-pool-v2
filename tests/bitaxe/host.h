#pragma once
// POSIX and OpenSSL adapters for the ESP-IDF facilities used by ESP-Miner.
// No protocol parsing, header construction or mining decisions live here.
#include <assert.h>
#include <stdint.h>
#include <string.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/socket.h>
#include <arpa/inet.h>
#include <netdb.h>
#include <time.h>
#include <openssl/evp.h>

#define ESP_LOGD(...) ((void)0)
#define ESP_LOGI(...) ((void)0)
#define ESP_LOGW(...) ((void)0)
#define ESP_LOGE(tag, ...) do { fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } while(0)
#define DRAM_ATTR
#define MALLOC_CAP_8BIT 1
#define MALLOC_CAP_SPIRAM 2
#define heap_caps_malloc(len, caps) malloc(len)
#define heap_caps_realloc(ptr, len, caps) realloc(ptr, len)
#define heap_caps_calloc(n, size, caps) calloc(n, size)
#define esp_psram_is_initialized() false
#define ERR_TCP_TRANSPORT_NO_MEM -2
#define ERR_TCP_TRANSPORT_CONNECTION_FAILED -3
#define ERR_TCP_TRANSPORT_CONNECTION_CLOSED_BY_FIN -4

typedef int esp_err_t;
typedef int *esp_transport_handle_t;
typedef struct { const char *version; } esp_app_desc_t;

static inline const esp_app_desc_t *esp_app_get_description(void) {
    static esp_app_desc_t app = {"host-regtest"};
    return &app;
}

// The test receives an already-connected localhost socket from its parent.
#define esp_transport_tcp_init() NULL
#define esp_transport_ssl_init() NULL
#define esp_transport_ssl_crt_bundle_attach(...) abort()
#define esp_transport_destroy(...) abort()
#define esp_transport_ssl_set_cert_data(...) abort()

static inline int64_t esp_timer_get_time(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec*1000000 + t.tv_nsec/1000;
}

static inline int esp_transport_read(esp_transport_handle_t fd, char *b, int n, int timeout) {
    (void)timeout;
    // Force small reads to exercise the firmware's stream reassembly.
    int size = (int)recv(*fd, b, n < 97 ? n : 97, 0);
    return size == 0 ? ERR_TCP_TRANSPORT_CONNECTION_CLOSED_BY_FIN : size;
}

typedef EVP_MD_CTX *psa_hash_operation_t;
typedef int psa_status_t;
#define PSA_HASH_OPERATION_INIT NULL
#define PSA_ALG_SHA_256 EVP_sha256()
#define PSA_SUCCESS 0
static inline int psa_hash_setup(psa_hash_operation_t *op, const EVP_MD *md) {
    *op = EVP_MD_CTX_new();
    assert(*op && EVP_DigestInit_ex(*op, md, NULL) == 1);
    return 0;
}
static inline int psa_hash_update(psa_hash_operation_t *op, const void *data, size_t len) {
    assert(EVP_DigestUpdate(*op, data, len) == 1);
    return 0;
}
static inline void psa_hash_abort(psa_hash_operation_t *op) {
    EVP_MD_CTX_free(*op);
    *op = NULL;
}
static inline int psa_hash_finish(psa_hash_operation_t *op, unsigned char *out, size_t cap, size_t *n) {
    unsigned int len;
    assert(cap == 32 && EVP_DigestFinal_ex(*op, out, &len) == 1);
    *n = len;
    psa_hash_abort(op);
    return 0;
}
static inline int psa_hash_compute(const EVP_MD *md, const void *data, size_t len,
                                   unsigned char *out, size_t cap, size_t *n) {
    unsigned int written;
    assert(cap == 32 && EVP_Digest(data, len, out, &written, md, NULL) == 1);
    *n = written;
    return 0;
}
