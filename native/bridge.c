// Platform library bindings. No mining protocol or consensus logic lives here.
#if defined(__linux__) && !defined(_GNU_SOURCE)
#define _GNU_SOURCE
#endif
#ifdef _WIN32
#include <winsock2.h>
#endif
#include <stddef.h>
#include <stdint.h>
#include <limits.h>
#include <openssl/sha.h>
#include <openssl/evp.h>
#include <openssl/crypto.h>

// OpenSSL's one-shot SHA256 wrapper fetches an algorithm for every call.
// Reuse one library-owned digest context per calling thread. No mutable
// digest state is shared between concurrent template builders or workers.
static CRYPTO_ONCE digest_once = CRYPTO_ONCE_STATIC_INIT;
static CRYPTO_THREAD_LOCAL digest_key;
static int has_key;

static void free_context(void *ctx) { EVP_MD_CTX_free(ctx); }

static void init_key(void) {
    has_key = CRYPTO_THREAD_init_local(&digest_key, free_context);
}

int32_t pp_constant_equal(const uint8_t *a, size_t alen, const uint8_t *b, size_t blen) {
    return alen == blen && alen > 0 && CRYPTO_memcmp(a, b, alen) == 0;
}

int32_t pp_sha256d(const uint8_t *src, size_t len, uint8_t *out, size_t size) {
    uint8_t once[SHA256_DIGEST_LENGTH];
    if (size != sizeof once || !CRYPTO_THREAD_run_once(&digest_once, init_key) || !has_key) return 0;
    EVP_MD_CTX *ctx = CRYPTO_THREAD_get_local(&digest_key);
    if (!ctx) {
        ctx = EVP_MD_CTX_new();
        if (!ctx || !EVP_DigestInit_ex(ctx, EVP_sha256(), NULL) ||
            !CRYPTO_THREAD_set_local(&digest_key, ctx)) {
            EVP_MD_CTX_free(ctx);
            return 0;
        }
    } else if (!EVP_DigestInit_ex(ctx, NULL, NULL)) return 0;
    return EVP_DigestUpdate(ctx, src, len) == 1 && EVP_DigestFinal_ex(ctx, once, NULL) == 1 &&
           EVP_DigestInit_ex(ctx, NULL, NULL) == 1 && EVP_DigestUpdate(ctx, once, sizeof once) == 1 &&
           EVP_DigestFinal_ex(ctx, out, NULL) == 1;
}

#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include <signal.h>
#include <stdatomic.h>
#include <curl/curl.h>
#include <openssl/rand.h>
#include <openssl/ssl.h>
#include <openssl/x509v3.h>
#include <openssl/err.h>

#ifdef _WIN32
#include <windows.h>
#define LIB_HANDLE HMODULE
#define LOAD_LIB(name) LoadLibraryExA(name, NULL, LOAD_LIBRARY_SEARCH_DEFAULT_DIRS)
#define PROC(lib, name) GetProcAddress(lib, name)
#define UNLOAD_LIB(lib) FreeLibrary(lib)
#else
#include <unistd.h>
#include <dlfcn.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#ifdef __linux__
#include <sched.h>
#endif
#define LIB_HANDLE void *
#define LOAD_LIB(name) dlopen(name, RTLD_NOW | RTLD_LOCAL)
#define PROC(lib, name) dlsym(lib, name)
#define UNLOAD_LIB(lib) dlclose(lib)
#endif

#include "sv2.h"

static char *as_string(const uint8_t *p, size_t n) {
    if (n > 32u*1024*1024 || (n && (!p || memchr(p, 0, n)))) return NULL;
    char *s = malloc(n + 1);
    if (s) {
        if (n) memcpy(s, p, n);
        s[n] = 0;
    }
    return s;
}

static _Atomic int interrupted;
static _Atomic int return_requested;
#ifndef _WIN32
static void request_return(int signum) { (void)signum; return_requested = 1; }
#endif
int32_t pp_enable_return(void) {
#ifdef _WIN32
    return 0;
#else
    struct sigaction action = {0};
    action.sa_handler = request_return;
    sigemptyset(&action.sa_mask);
    action.sa_flags = SA_RESTART;
    return sigaction(SIGUSR1, &action, NULL) == 0;
#endif
}
int32_t pp_return_requested(void) { return return_requested != 0; }

_Static_assert(ATOMIC_INT_LOCK_FREE == 2, "signal handler requires lock-free integers");
static void stop_signal(int signum) { (void)signum; interrupted = 1; }
int32_t pp_stopping(void) { return interrupted != 0; }
void pp_stop(void) { interrupted = 1; }

#ifdef __linux__
// A container can see all of the host's online CPUs, even when given a
// small CPU quota. Use the tighter of affinity and the cgroup v2 limit.
static long available_cpus(long online) {
    cpu_set_t cpus;
    if (sched_getaffinity(0, sizeof cpus, &cpus) == 0) {
        int count = CPU_COUNT(&cpus);
        if (count > 0 && count < online) online = count;
    }
    FILE *limit = fopen("/sys/fs/cgroup/cpu.max", "r");
    if (limit) {
        unsigned long long quota, period;
        if (fscanf(limit, "%llu %llu", &quota, &period) == 2 && quota && period) {
            unsigned long long count = quota / period + (quota % period != 0);
            if (count < (unsigned long long)online) online = (long)count;
        }
        fclose(limit);
    }
    return online;
}
#endif

uint64_t pp_cores(void) {
#ifdef _WIN32
    SYSTEM_INFO sys;
    GetSystemInfo(&sys);
    return sys.dwNumberOfProcessors;
#else
    long n = sysconf(_SC_NPROCESSORS_ONLN);
#ifdef __linux__
    if (n > 0) n = available_cpus(n);
#endif
    return n > 0 ? (uint64_t)n : 1;
#endif
}

// Limit how much stale work the kernel can queue ahead of a clean job.
int32_t pp_tcp_user_timeout_supported(void) {
#if defined(__linux__) && defined(TCP_USER_TIMEOUT)
    return 1;
#else
    return 0;
#endif
}

// On Linux TCP_USER_TIMEOUT is inherited by accepted sockets. The timeout
// is per connection and only runs while TCP has outstanding data.
int32_t pp_tcp_user_timeout(int32_t fd, uint32_t milliseconds) {
#if defined(__linux__) && defined(TCP_USER_TIMEOUT)
    return setsockopt(fd, IPPROTO_TCP, TCP_USER_TIMEOUT, &milliseconds, sizeof milliseconds) == 0;
#else
    (void)fd;
    (void)milliseconds;
    return 0;
#endif
}

// The operating system may round up this advisory send-buffer size.
void pp_socket_limit(uint64_t socket_id) {
    int bytes = 16384, on = 1;
#ifdef _WIN32
    setsockopt((SOCKET)socket_id, SOL_SOCKET, SO_SNDBUF, (const char *)&bytes, sizeof bytes);
    setsockopt((SOCKET)socket_id, IPPROTO_TCP, TCP_NODELAY, (const char *)&on, sizeof on);
#else
    setsockopt((int)socket_id, SOL_SOCKET, SO_SNDBUF, &bytes, sizeof bytes);
    setsockopt((int)socket_id, IPPROTO_TCP, TCP_NODELAY, &on, sizeof on);
#endif
}

uint64_t pp_random(void) {
    uint64_t v;
    if (RAND_bytes((unsigned char *)&v, sizeof v) != 1) return 0;
    return v;
}

// Blood reads BLOOD_THREADS during process startup. The width limits
// runnable tasks, but does not allocate a carrier per slot. Explicit user
// overrides are respected and checked in run.blood.
__attribute__((constructor)) static void configure_carriers(void) {
    if (getenv("BLOOD_THREADS")) return;
#ifdef _WIN32
    _putenv_s("BLOOD_THREADS", "144");
#else
    setenv("BLOOD_THREADS", "144", 0);
#endif
}

int32_t pp_init(uint64_t sockets) {
#ifndef _WIN32
    signal(SIGPIPE, SIG_IGN);
    struct rlimit lim;
    // Leave room for the HTTP limit, worker pollers/wakers and storage.
    if (!getrlimit(RLIMIT_NOFILE, &lim) && lim.rlim_cur < sockets + 1024) {
        rlim_t requested = sockets + 1024;
        lim.rlim_cur = requested > lim.rlim_max ? lim.rlim_max : requested;
        if (setrlimit(RLIMIT_NOFILE, &lim) || lim.rlim_cur < requested)
            fprintf(stderr, "Warning: cannot raise file descriptor limit for %llu miners\n",
                    (unsigned long long)sockets);
    }
#endif
#ifdef _WIN32
    signal(SIGBREAK, stop_signal);
#endif
    signal(SIGTERM, stop_signal);
    signal(SIGINT, stop_signal);
    return curl_global_init(CURL_GLOBAL_DEFAULT) == CURLE_OK;
}

// Caller owns a handle per RPC lane. libcurl reuses connections and verifies
// HTTPS against the system trust store. Cap and bound response storage.
struct http {
    CURL *easy;
    struct curl_slist *headers;
    unsigned char *buf;
    size_t len, cap;
};

static size_t collect(void *src, size_t size, size_t count, void *arg) {
    struct http *h = arg;
    if (!h || (size && count > SIZE_MAX / size)) return 0;
    size_t bytes = size * count;
    const size_t limit = 32u*1024*1024;
    if (h->len > limit || bytes > limit - h->len || (bytes && !src)) return 0;
    size_t end = h->len + bytes;
    if (end > h->cap) {
        size_t cap = h->cap ? h->cap : 4096;
        while (cap < end) cap *= 2;
        unsigned char *p = realloc(h->buf, cap);
        if (!p) return 0;
        h->buf = p;
        h->cap = cap;
    }
    if (bytes) memcpy(h->buf + h->len, src, bytes);
    h->len = end;
    return bytes;
}

static int progress(void *arg, curl_off_t a, curl_off_t b, curl_off_t c, curl_off_t d) {
    (void)arg; (void)a; (void)b; (void)c; (void)d;
    return pp_stopping();
}

void pp_http_close(uint64_t ptr) {
    struct http *h = (void *)(uintptr_t)ptr;
    if (!h) return;
    if (h->easy) curl_easy_cleanup(h->easy);
    curl_slist_free_all(h->headers);
    free(h->buf);
    free(h);
}

uint64_t pp_http_open(const uint8_t *url, size_t url_len) {
    struct http *h = calloc(1, sizeof *h);
    if (!h) return 0;
    CURL *e = h->easy = curl_easy_init();
    char *s = as_string(url, url_len);
    int bad = !e || !s || curl_easy_setopt(e, CURLOPT_URL, s);
    free(s);
    if (bad) goto failed;
    h->headers = curl_slist_append(NULL, "Content-Type: application/json");
    if (!h->headers) goto failed;
    struct curl_slist *headers = curl_slist_append(h->headers, "Expect:");
    if (!headers) goto failed;
    h->headers = headers;
#if LIBCURL_VERSION_NUM >= 0x075500
    if (curl_easy_setopt(e, CURLOPT_PROTOCOLS_STR, "http,https")) goto failed;
#else
    if (curl_easy_setopt(e, CURLOPT_PROTOCOLS, (long)(CURLPROTO_HTTP | CURLPROTO_HTTPS))) goto failed;
#endif
    if (curl_easy_setopt(e, CURLOPT_FOLLOWLOCATION, 0L) ||
        curl_easy_setopt(e, CURLOPT_HTTPHEADER, h->headers) ||
        curl_easy_setopt(e, CURLOPT_PROXY, "") ||
        curl_easy_setopt(e, CURLOPT_NOSIGNAL, 1L) ||
        curl_easy_setopt(e, CURLOPT_CONNECTTIMEOUT_MS, 2500L) ||
        curl_easy_setopt(e, CURLOPT_WRITEFUNCTION, collect) ||
        curl_easy_setopt(e, CURLOPT_WRITEDATA, h) ||
        curl_easy_setopt(e, CURLOPT_XFERINFOFUNCTION, progress)) goto failed;
    return (uintptr_t)h;
failed:
    pp_http_close((uintptr_t)h);
    return 0;
}

int64_t pp_http_call(uint64_t ptr, const uint8_t *auth, size_t an,
                     const uint8_t *body, size_t bn, uint64_t ms, int32_t urgent) {
    struct http *h = (void *)(uintptr_t)ptr;
    if (!h || !body || !bn || bn > 32u*1024*1024 || !an || an > 8192 || ms > LONG_MAX) return -1;
    h->len = 0;
    char *secret = as_string(auth, an);
    if (!secret) return -1;
    CURL *e = h->easy;
    CURLcode rc = curl_easy_setopt(e, CURLOPT_USERPWD, secret);
    OPENSSL_cleanse(secret, an);
    free(secret);
    if (rc || curl_easy_setopt(e, CURLOPT_TIMEOUT_MS, (long)ms) ||
        curl_easy_setopt(e, CURLOPT_NOPROGRESS, urgent ? 1L : 0L) ||
        curl_easy_setopt(e, CURLOPT_POSTFIELDSIZE_LARGE, (curl_off_t)bn) ||
        curl_easy_setopt(e, CURLOPT_POSTFIELDS, (const char *)body)) return -1;
    rc = curl_easy_perform(e);
    curl_easy_setopt(e, CURLOPT_POSTFIELDS, NULL);
    if (rc) return -(int64_t)rc;
    long code = 0;
    if (curl_easy_getinfo(e, CURLINFO_RESPONSE_CODE, &code)) return -1;
    if (code != 200) return -(int64_t)code;
    return (int64_t)h->len;
}

int32_t pp_http_copy(uint64_t ptr, uint8_t *data, size_t n) {
    struct http *h = (void *)(uintptr_t)ptr;
    if (!h || !data || n != h->len || !n) return 0;
    memcpy(data, h->buf, n);
    return 1;
}

// A single optional libzmq subscriber. No network notification is treated
// as authoritative. The coordinator always asks Bitcoin Core for the work.
struct zmq_api {
    LIB_HANDLE lib;
    void *ctx, *sock;
    void *(*ctx_new)(void);
    int (*ctx_term)(void *);
    void *(*socket)(void *, int);
    int (*close)(void *);
    int (*setsockopt)(void *, int, const void *, size_t);
    int (*connect)(void *, const char *);
    int (*recv)(void *, void *, size_t, int);
    int (*getsockopt)(void *, int, void *, size_t *);
};

void pp_zmq_close(uint64_t ptr) {
    struct zmq_api *z = (void *)(uintptr_t)ptr;
    if (!z) return;
    if (z->sock) z->close(z->sock);
    if (z->ctx) z->ctx_term(z->ctx);
    if (z->lib) UNLOAD_LIB(z->lib);
    free(z);
}

uint64_t pp_zmq_open(const uint8_t *url, size_t n) {
    struct zmq_api *z = calloc(1, sizeof *z);
    if (!z) return 0;
#ifdef _WIN32
    z->lib = LOAD_LIB("libzmq.dll");
    if (!z->lib) z->lib = LOAD_LIB("libzmq-mt-4_3_5.dll");
#elif __APPLE__
    z->lib = LOAD_LIB("@executable_path/libzmq.5.dylib");
    if (!z->lib) z->lib = LOAD_LIB("/opt/homebrew/lib/libzmq.5.dylib");
#else
    z->lib = LOAD_LIB("libzmq.so.5");
#endif
    if (!z->lib) goto err;
#define ZMQ_FN(f) if (!(z->f = (void *)PROC(z->lib, "zmq_" #f))) goto err
    ZMQ_FN(ctx_new); ZMQ_FN(ctx_term); ZMQ_FN(socket); ZMQ_FN(close);
    ZMQ_FN(setsockopt); ZMQ_FN(connect); ZMQ_FN(recv); ZMQ_FN(getsockopt);
#undef ZMQ_FN
    if (!(z->ctx = z->ctx_new()) || !(z->sock = z->socket(z->ctx, 2))) goto err;
    int timeout = 250, linger = 0;
    int64_t max_message = 1024;
    if (z->setsockopt(z->sock, 27, &timeout, sizeof timeout) ||
        z->setsockopt(z->sock, 17, &linger, sizeof linger) ||
        z->setsockopt(z->sock, 22, &max_message, sizeof max_message) ||
        z->setsockopt(z->sock, 6, "hashblock", 9)) goto err;
    char *s = as_string(url, n);
    if (!s) goto err;
    int rc = z->connect(z->sock, s);
    free(s);
    if (!rc) return (uintptr_t)z;
err:
    pp_zmq_close((uintptr_t)z);
    return 0;
}

int32_t pp_zmq_wait(uint64_t ptr, uint8_t *hash, size_t n) {
    struct zmq_api *z = (void *)(uintptr_t)ptr;
    if (!z || !hash || n != 32) return 0;
    unsigned char buf[32];
    int valid = 0, frame = 0, more;
    do {
        int size = z->recv(z->sock, buf, sizeof buf, 0);
        if (size < 0) return 0;
        if (frame == 0) valid = size == 9 && memcmp(buf, "hashblock", 9) == 0;
        if (frame == 1) {
            if (size != 32) valid = 0;
            else memcpy(hash, buf, 32);
        }
        // Consume the entire multipart message even after a malformed
        // sequence field. Never interpret trailing frames as a new tip.
        if ((frame == 2 && size != 4) || frame > 2) valid = 0;
        size_t len = sizeof more;
        if (z->getsockopt(z->sock, 13, &more, &len) || len != sizeof more) return 0;
        if (frame < 4) ++frame;
    } while (more && !pp_stopping());
    return !more && (frame == 2 || frame == 3) && valid;
}

// Load the optional Cap'n Proto adapter from the program directory only.
// Initialization is single-threaded. Keep code loaded until process exit.
static struct {
    LIB_HANDLE lib;
    void *(*open)(const char *);
    int (*wait)(void *, unsigned char *);
    void (*close)(void *);
} ipc;

int32_t pp_ipc_init(void) {
#ifdef _WIN32
    return 0;
#elif __APPLE__
    ipc.lib = LOAD_LIB("@executable_path/libpool-tip.dylib");
#else
    ipc.lib = LOAD_LIB("$ORIGIN/libpool-tip.so");
#endif
    if (!ipc.lib) return 0;
    ipc.open = (void *)PROC(ipc.lib, "pool_tip_open");
    ipc.wait = (void *)PROC(ipc.lib, "pool_tip_wait");
    ipc.close = (void *)PROC(ipc.lib, "pool_tip_close");
    return ipc.open && ipc.wait && ipc.close;
}

uint64_t pp_ipc_open(const uint8_t *path, size_t n) {
    char *s = as_string(path, n);
    if (!s) return 0;
    void *ptr = ipc.open(s);
    free(s);
    return (uintptr_t)ptr;
}

int32_t pp_ipc_wait(uint64_t ptr, uint8_t *hash, size_t n) {
    return n == 32 && ptr ? ipc.wait((void *)(uintptr_t)ptr, hash) : -1;
}

void pp_ipc_close(uint64_t ptr) {
    if (ptr) ipc.close((void *)(uintptr_t)ptr);
}

// Fail an unattended startup with an encrypted key instead of attempting
// to read a PEM password from the operator's terminal.
static int no_prompt(char *buf, int size, int writing, void *arg) {
    (void)buf; (void)size; (void)writing; (void)arg;
    return -1;
}

// Workers create sessions from the active context while one task replaces it.
// Each SSL holds its own reference, so established miners keep the old one.
struct tls_store {
    CRYPTO_RWLOCK *lock;
    SSL_CTX *active;
    char *cert, *key;
};

static SSL_CTX *load_tls(const char *cert, const char *pem) {
    SSL_CTX *ctx = SSL_CTX_new(TLS_server_method());
    if (ctx) SSL_CTX_set_default_passwd_cb(ctx, no_prompt);
    if (!ctx || !SSL_CTX_set_min_proto_version(ctx, TLS1_2_VERSION) ||
        SSL_CTX_use_certificate_chain_file(ctx, cert) != 1 ||
        SSL_CTX_use_PrivateKey_file(ctx, pem, SSL_FILETYPE_PEM) != 1 ||
        SSL_CTX_check_private_key(ctx) != 1) {
        SSL_CTX_free(ctx);
        ctx = NULL;
    } else {
        SSL_CTX_set_options(ctx, SSL_OP_NO_RENEGOTIATION | SSL_OP_NO_COMPRESSION);
        SSL_CTX_set_mode(ctx, SSL_MODE_RELEASE_BUFFERS);
        SSL_CTX_set_max_cert_list(ctx, 16384);
    }
    return ctx;
}

// The leaf fixes the public key, and loading already checked the private key.
static int same_chain(SSL_CTX *a, SSL_CTX *b) {
    STACK_OF(X509) *left = NULL, *right = NULL;
    if (X509_cmp(SSL_CTX_get0_certificate(a), SSL_CTX_get0_certificate(b))) return 0;
    SSL_CTX_get0_chain_certs(a, &left);
    SSL_CTX_get0_chain_certs(b, &right);
    int n = sk_X509_num(left);
    if (n != sk_X509_num(right)) return 0;
    for (int i = 0; i < n; i++)
        if (X509_cmp(sk_X509_value(left, i), sk_X509_value(right, i))) return 0;
    return 1;
}

// A file cut between PEM records can parse successfully and match the key.
// Check adjacent issuers and retain a known intermediate if the new file
// ends just before it. Sending a self-signed root remains optional.
static int intact_chain(SSL_CTX *active, SSL_CTX *next) {
    STACK_OF(X509) *old = NULL, *chain = NULL;
    if (!SSL_CTX_get0_chain_certs(active, &old) || !SSL_CTX_get0_chain_certs(next, &chain))
        return 0;
    X509 *last = SSL_CTX_get0_certificate(next);
    for (int i = 0; i < sk_X509_num(chain); i++) {
        X509 *issuer = sk_X509_value(chain, i);
        if (X509_check_issued(issuer, last) != X509_V_OK) return 0;
        last = issuer;
    }
    if (X509_self_signed(last, 0) == 1) return 1;
    for (int i = 0; i < sk_X509_num(old); i++) {
        X509 *issuer = sk_X509_value(old, i);
        if (X509_self_signed(issuer, 0) != 1 && X509_check_issued(issuer, last) == X509_V_OK)
            return 0;
    }
    return 1;
}

void pp_tls_release(uint64_t ptr) {
    struct tls_store *store = (void *)(uintptr_t)ptr;
    if (!store) return;
    SSL_CTX_free(store->active);
    CRYPTO_THREAD_lock_free(store->lock);
    free(store->cert);
    free(store->key);
    free(store);
}

uint64_t pp_tls_context(const uint8_t *chain, size_t cn, const uint8_t *key, size_t kn) {
    struct tls_store *store = calloc(1, sizeof *store);
    if (!store) return 0;
    store->lock = CRYPTO_THREAD_lock_new();
    store->cert = as_string(chain, cn);
    store->key = as_string(key, kn);
    if (store->lock && store->cert && store->key) store->active = load_tls(store->cert, store->key);
    if (!store->active) {
        pp_tls_release((uintptr_t)store);
        return 0;
    }
    return (uintptr_t)store;
}

// Returns 1 after a swap, 0 when unchanged and -1 when the files are not a
// usable pair. A renewal may be half copied, so failure keeps the active
// context. Call from one task only, the sole writer of store->active.
int32_t pp_tls_reload(uint64_t ptr) {
    struct tls_store *store = (void *)(uintptr_t)ptr;
    if (!store) return -1;
    SSL_CTX *next = load_tls(store->cert, store->key);
    ERR_clear_error();
    if (!next) return -1;
    if (same_chain(store->active, next)) {
        SSL_CTX_free(next);
        return 0;
    }
    if (!intact_chain(store->active, next) || !CRYPTO_THREAD_write_lock(store->lock)) {
        SSL_CTX_free(next);
        return -1;
    }
    SSL_CTX *old = store->active;
    store->active = next;
    CRYPTO_THREAD_unlock(store->lock);
    SSL_CTX_free(old);
    return 1;
}

// Use memory BIOs to let Blood own polling and partial socket writes on
// every OS, including Windows where a socket is not a POSIX int.
uint64_t pp_tls_new(uint64_t ptr) {
    struct tls_store *store = (void *)(uintptr_t)ptr;
    if (!store || !CRYPTO_THREAD_read_lock(store->lock)) return 0;
    SSL *ssl = SSL_new(store->active);
    CRYPTO_THREAD_unlock(store->lock);
    BIO *in = BIO_new(BIO_s_mem()), *out = BIO_new(BIO_s_mem());
    if (!ssl || !in || !out) {
        BIO_free(in); BIO_free(out); SSL_free(ssl);
        return 0;
    }
    SSL_set_bio(ssl, in, out);
    SSL_set_accept_state(ssl);
    return (uintptr_t)ssl;
}

void pp_tls_free(uint64_t ptr) { SSL_free((void *)(uintptr_t)ptr); }

// The ClientHello and certificate chain can dwarf a Stratum message.
// Empty memory BIOs normally retain their largest buffer indefinitely.
// Trim only after the handshake and never replace a BIO with unread data.
void pp_tls_trim(uint64_t ptr) {
    SSL *s = (SSL *)(uintptr_t)ptr;
    if (!s || !SSL_is_init_finished(s)) return;
    if (BIO_ctrl_pending(SSL_get_rbio(s)) == 0) {
        BIO *b = BIO_new(BIO_s_mem());
        if (b) SSL_set0_rbio(s, b);
    }
    if (BIO_ctrl_pending(SSL_get_wbio(s)) == 0) {
        BIO *b = BIO_new(BIO_s_mem());
        if (b) SSL_set0_wbio(s, b);
    }
}

int32_t pp_tls_feed(uint64_t ptr, const uint8_t *src, size_t n) {
    if (!ptr || !src || !n || n > 32768) return 0;
    BIO *b = SSL_get_rbio((SSL *)(uintptr_t)ptr);
    if (BIO_ctrl_pending(b) > 32768 - n) return 0;
    return BIO_write(b, src, (int)n) == (int)n;
}

int32_t pp_tls_read(uint64_t ptr, uint8_t *out, size_t n) {
    if (!ptr || !out || !n || n > INT_MAX) return -1;
    SSL *s = (SSL *)(uintptr_t)ptr;
    ERR_clear_error();
    int ret = SSL_read(s, out, (int)n);
    if (ret > 0) return ret;
    int code = SSL_get_error(s, ret);
    if (code == SSL_ERROR_ZERO_RETURN) return -2; /* clean peer close_notify */
    return (code == SSL_ERROR_WANT_READ || code == SSL_ERROR_WANT_WRITE) ? 0 : -1;
}

int32_t pp_tls_finish(uint64_t ptr) {
    if (!ptr) return 0;
    SSL *s = (SSL *)(uintptr_t)ptr;
    ERR_clear_error();
    return SSL_shutdown(s) >= 0;
}

int32_t pp_tls_write(uint64_t ptr, const uint8_t *data, size_t n) {
    if (!ptr || !data || !n) return 0;
    SSL *s = (SSL *)(uintptr_t)ptr;
    ERR_clear_error();
    return n <= 65536 && SSL_write(s, data, (int)n) == (int)n;
}

int32_t pp_tls_drain(uint64_t ptr, uint8_t *out, size_t n) {
    if (!ptr || !out || !n || n > INT_MAX) return -1;
    BIO *b = SSL_get_wbio((SSL *)(uintptr_t)ptr);
    if (BIO_ctrl_pending(b) == 0) return 0;
    return BIO_read(b, out, (int)n);
}

#include "database.h"
