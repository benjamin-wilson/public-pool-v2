// SQLite is linked locally. Load libpq only for server installations.
// One handle belongs to a single caller. No database handles are shared
// between the web reader, SQLite writer or TimescaleDB replicator.
#include <sqlite3.h>
#include <limits.h>

typedef struct pg_conn PGconn;
typedef struct pg_result PGresult;
typedef void (*notice_fn)(void *, const char *);
static void discard_notice(void *arg, const char *text) { (void)arg; (void)text; }
static struct {
    LIB_HANDLE lib;
    PGconn *(*connectdbParams)(const char *const *, const char *const *, int);
    int (*status)(const PGconn *);
    notice_fn (*setNoticeProcessor)(PGconn *, notice_fn, void *);
    void (*finish)(PGconn *);
    PGresult *(*exec)(PGconn *, const char *);
    PGresult *(*execParams)(PGconn *, const char *, int, const unsigned *, const char *const *,
                            const int *, const int *, int);
    int (*resultStatus)(const PGresult *);
    int (*ntuples)(const PGresult *);
    int (*nfields)(const PGresult *);
    char *(*getvalue)(const PGresult *, int, int);
    char *(*cmdTuples)(PGresult *);
    int (*getlength)(const PGresult *, int, int);
    char *(*resultErrorField)(const PGresult *, int);
    void (*clear)(PGresult *);
    int (*putCopyData)(PGconn *, const char *, int);
    int (*putCopyEnd)(PGconn *, const char *);
    PGresult *(*getResult)(PGconn *);
} pq;

int32_t pp_pq_init(void) {
#ifdef _WIN32
    pq.lib = LOAD_LIB("libpq.dll");
#elif __APPLE__
    pq.lib = LOAD_LIB("@executable_path/libpq.5.dylib");
    if (!pq.lib) pq.lib = LOAD_LIB("/opt/homebrew/opt/libpq/lib/libpq.5.dylib");
#else
    pq.lib = LOAD_LIB("libpq.so.5");
#endif
    if (!pq.lib) return 0;
#define PQ_FN(f) if (!(pq.f = (void *)PROC(pq.lib, "PQ" #f))) return 0
    PQ_FN(connectdbParams); PQ_FN(status); PQ_FN(finish); PQ_FN(exec); PQ_FN(setNoticeProcessor);
    PQ_FN(execParams); PQ_FN(resultStatus); PQ_FN(ntuples); PQ_FN(nfields);
    PQ_FN(getvalue); PQ_FN(cmdTuples); PQ_FN(getlength); PQ_FN(resultErrorField); PQ_FN(clear);
    PQ_FN(putCopyData); PQ_FN(putCopyEnd); PQ_FN(getResult);
#undef PQ_FN
    return 1;
}

struct database {
    sqlite3 *local;
    PGconn *pg;
    unsigned char *result;
    size_t size;
};

void pp_db_close(uint64_t ptr) {
    struct database *d = (void *)(uintptr_t)ptr;
    if (!d) return;
    if (d->local) sqlite3_close(d->local);
    if (d->pg) pq.finish(d->pg);
    free(d->result);
    free(d);
}

// SQLite promotes overflowing INTEGER additions to REAL. Decimal aggregation
// keeps every digit instead. Small values remain ordinary SQLite integers.
// Larger results use ASCII digits in a BLOB to bypass INTEGER column affinity.
// 96 digits cover a 74-digit value multiplied by any 64-bit row count.
struct decimal_sum { unsigned char digits[96]; int failed; };

static int decimal_accumulate(struct decimal_sum *sum, sqlite3_value *v) {
    int type = sqlite3_value_type(v);
    if (type != SQLITE_INTEGER && type != SQLITE_BLOB && type != SQLITE_TEXT) return 0;
    const unsigned char *p = sqlite3_value_text(v);
    int n = sqlite3_value_bytes(v);
    if (!p || n <= 0 || n > (int)sizeof(sum->digits)) return 0;
    unsigned carry = 0;
    for (size_t i = 0; i < sizeof(sum->digits); ++i) {
        if (n) {
            unsigned char c = p[--n];
            if (c < '0' || c > '9') return 0;
            carry += c - '0';
        } else if (!carry) break;
        carry += sum->digits[i];
        sum->digits[i] = (unsigned char)(carry % 10);
        carry /= 10;
    }
    return carry == 0;
}

static void decimal_result(sqlite3_context *ctx, const struct decimal_sum *sum) {
    if (!sum) { sqlite3_result_int64(ctx, 0); return; }
    if (sum->failed) { sqlite3_result_error(ctx, "Invalid unsigned integer sum", -1); return; }
    char output[sizeof sum->digits];
    int n = (int)sizeof sum->digits;
    while (n > 1 && !sum->digits[n-1]) --n;
    sqlite3_int64 small = 0;
    int fits = 1;
    for (int i = 0; i < n; ++i) {
        unsigned digit = sum->digits[n-1-i];
        output[i] = (char)('0' + digit);
        if (small > (INT64_MAX - digit) / 10) fits = 0;
        if (fits) small = small * 10 + digit;
    }
    if (fits) sqlite3_result_int64(ctx, small);
    else sqlite3_result_blob(ctx, output, n, SQLITE_TRANSIENT);
}

static void decimal_add(sqlite3_context *ctx, int argc, sqlite3_value **argv) {
    struct decimal_sum sum = {0};
    sum.failed = argc != 2 || !decimal_accumulate(&sum, argv[0]) || !decimal_accumulate(&sum, argv[1]);
    decimal_result(ctx, &sum);
}

static void decimal_step(sqlite3_context *ctx, int argc, sqlite3_value **argv) {
    struct decimal_sum *sum = sqlite3_aggregate_context(ctx, sizeof *sum);
    if (!sum) { sqlite3_result_error_nomem(ctx); return; }
    if (argc != 1 || !decimal_accumulate(sum, argv[0])) sum->failed = 1;
}

static void decimal_final(sqlite3_context *ctx) {
    decimal_result(ctx, sqlite3_aggregate_context(ctx, 0));
}

uint64_t pp_db_open(const uint8_t *path, size_t len, int32_t mode) {
    if (mode < 0 || mode > 2 || !len) return 0;
    char *s = as_string(path, len);
    if (!s) return 0;
    struct database *d = calloc(1, sizeof *d);
    int success = 0;
    if (d && mode == 2 && pq.lib) {
        const char *keys[] = {"dbname", "connect_timeout", "keepalives_idle",
                              "keepalives_interval", "keepalives_count", NULL};
        const char *vals[] = {s, "3", "5", "3", "3", NULL};
        d->pg = pq.connectdbParams(keys, vals, 1);
        success = d->pg && pq.status(d->pg) == 0;
        if (success) pq.setNoticeProcessor(d->pg, discard_notice, NULL);
    } else if (d && mode < 2) {
        int flags = mode == 0 ? SQLITE_OPEN_READONLY : SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE;
        success = sqlite3_open_v2(s, &d->local, flags | SQLITE_OPEN_NOMUTEX, NULL) == SQLITE_OK;
        if (success) {
            sqlite3_busy_timeout(d->local, 1500);
            sqlite3_limit(d->local, SQLITE_LIMIT_LENGTH, 32*1024*1024);
            int opts = SQLITE_UTF8 | SQLITE_DETERMINISTIC | SQLITE_DIRECTONLY;
            success = sqlite3_db_config(d->local, SQLITE_DBCONFIG_DEFENSIVE, 1, NULL) == SQLITE_OK &&
                      sqlite3_db_config(d->local, SQLITE_DBCONFIG_TRUSTED_SCHEMA, 0, NULL) == SQLITE_OK &&
                      sqlite3_create_function(d->local, "pp_add", 2, opts, NULL, decimal_add, NULL, NULL) == SQLITE_OK &&
                      sqlite3_create_function(d->local, "pp_sum", 1, opts, NULL, NULL, decimal_step, decimal_final) == SQLITE_OK;
        }
    }
    if (mode == 2) OPENSSL_cleanse(s, len);
    free(s);
    if (!success) { pp_db_close((uintptr_t)d); return 0; }
    return (uintptr_t)d;
}

static int save_cell(struct database *d, const void *data, int n) {
    if (n < 0 || n > 32 * 1024 * 1024) return -1;
    if (n == 0) return 0;
    if (!data) return -1;
    unsigned char *buf = realloc(d->result, n);
    if (!buf) return -1;
    d->result = buf;
    memcpy(buf, data, n);
    d->size = (size_t)n;
    return n;
}

static int pg_answer(struct database *d, PGresult *r) {
    if (!r) return -1;
    int status = pq.resultStatus(r);
    int n = 0;
    if (status == 2 && pq.ntuples(r) && pq.nfields(r)) {
        n = save_cell(d, pq.getvalue(r, 0, 0), pq.getlength(r, 0, 0));
    } else if (status != 1 && status != 2) {
        // SQLSTATE only. Never expose credentials or row data in logs.
        const char *code = pq.resultErrorField(r, 'C');
        if (code && (strlen(code) != 5 || strspn(code, "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789") != 5)) code = NULL;
        fprintf(stderr, "PostgreSQL failed (%s)\n", code ? code : "disconnected");
        n = -1;
    }
    pq.clear(r);
    return n;
}

// mode 0 executes a trusted script. 1 and 2 execute a single statement,
// retrieving one scalar; 2 binds one UTF-8 parameter. Mode 3 binds a local binary blob.
int64_t pp_db_query(uint64_t ptr, const uint8_t *sql, size_t len,
                    const uint8_t *value, size_t vn, int32_t mode) {
    struct database *d = (void *)(uintptr_t)ptr;
    if (!d || (vn && !value) || vn > 32u*1024*1024 || mode < 0 || mode > 3 ||
        (d->pg && mode == 3)) return -1;
    char *q = as_string(sql, len);
    if (!q) return -1;
    d->size = 0;
    int ret = -1;
    if (d->pg) {
        if (mode == 2) {
            char *v = as_string(value, vn);
            if (v) {
                const char *params[] = {v};
                ret = pg_answer(d, pq.execParams(d->pg, q, 1, NULL, params, NULL, NULL, 0));
                free(v);
            }
        } else ret = pg_answer(d, pq.exec(d->pg, q));
    } else if (mode == 0) {
        if (sqlite3_exec(d->local, q, NULL, NULL, NULL) == SQLITE_OK) ret = 0;
    } else {
        sqlite3_stmt *st = NULL;
        if (sqlite3_prepare_v2(d->local, q, -1, &st, NULL) == SQLITE_OK && st) {
            int bound = SQLITE_OK;
            if (mode == 2) bound = sqlite3_bind_text(st, 1, vn ? (const char *)value : "", (int)vn, SQLITE_STATIC);
            if (mode == 3) bound = sqlite3_bind_blob(st, 1, value, (int)vn, SQLITE_STATIC);
            if (bound == SQLITE_OK) {
                int rc = sqlite3_step(st);
                if (rc == SQLITE_ROW) {
                    const void *p = sqlite3_column_blob(st, 0);
                    ret = save_cell(d, p, sqlite3_column_bytes(st, 0));
                } else if (rc == SQLITE_DONE) ret = 0;
            }
        }
        sqlite3_finalize(st);
    }
    if (ret < 0 && d->local)
        fprintf(stderr, "SQLite failure %d\n", sqlite3_extended_errcode(d->local));
    free(q);
    return ret;
}

// One prepared SQLite write with two text values. The block body can be
// several MiB so keep it borrowed for the lifetime of the statement.
int32_t pp_db_pair(uint64_t ptr, const uint8_t *sql, size_t len,
                   const uint8_t *a, size_t an, const uint8_t *b, size_t bn) {
    struct database *d = (void *)(uintptr_t)ptr;
    if (!d || !d->local || !a || !b || an > INT_MAX || bn > INT_MAX) return 0;
    char *q = as_string(sql, len);
    if (!q) return 0;
    sqlite3_stmt *st = NULL;
    int ok = sqlite3_prepare_v2(d->local, q, -1, &st, NULL) == SQLITE_OK && st &&
             sqlite3_bind_text(st, 1, (const char *)a, (int)an, SQLITE_STATIC) == SQLITE_OK &&
             sqlite3_bind_text(st, 2, (const char *)b, (int)bn, SQLITE_STATIC) == SQLITE_OK &&
             sqlite3_step(st) == SQLITE_DONE;
    sqlite3_finalize(st);
    free(q);
    return ok;
}

int32_t pp_db_copy(uint64_t ptr, uint8_t *dst, size_t n) {
    struct database *d = (void *)(uintptr_t)ptr;
    if (!d || !dst || d->size != n || !n) return 0;
    memcpy(dst, d->result, n);
    return 1;
}

// Stream the journaled binary rows verbatim into a private staging table.
int32_t pp_pg_copy(uint64_t ptr, const uint8_t *sql, size_t len, const uint8_t *src, size_t n) {
    struct database *d = (void *)(uintptr_t)ptr;
    if (!d || !d->pg || !src || !n || n > INT_MAX) return 0;
    char *q = as_string(sql, len);
    if (!q) return 0;
    PGresult *r = pq.exec(d->pg, q);
    free(q);
    if (!r || pq.resultStatus(r) != 4) {
        if (r) pg_answer(d, r);
        return 0;
    }
    pq.clear(r);
    const unsigned char header[] = {
        'P','G','C','O','P','Y','\n',255,'\r','\n',0,
        0,0,0,0,0,0,0,0
    };
    int ok = pq.putCopyData(d->pg, (const char *)header, sizeof header) == 1 &&
             pq.putCopyData(d->pg, (const char *)src, (int)n) == 1 &&
             pq.putCopyData(d->pg, "\xff\xff", 2) == 1;
    if (pq.putCopyEnd(d->pg, ok ? NULL : "client interrupted") != 1) return 0;
    long rows = 0;
    while ((r = pq.getResult(d->pg)) != NULL) {
        if (pq.resultStatus(r) == 1) {
            const char *count = pq.cmdTuples(r);
            if (count) rows = strtol(count, NULL, 10);
        }
        if (pg_answer(d, r) < 0) ok = 0;
    }
    return ok && rows > 0 && rows <= INT_MAX ? (int32_t)rows : 0;
}
