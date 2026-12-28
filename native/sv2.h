// The optional sibling library is loaded once, before any worker starts.
// The authority is read-only across workers. A Noise state belongs to one
// socket and is released before that socket is destroyed.
static struct {
    LIB_HANDLE lib;
    void *(*authority)(const uint8_t *, size_t, int32_t, uint8_t *, size_t);
    void (*release)(void *);
    void *(*accept)(const void *, const uint8_t *, size_t, uint8_t *, size_t);
    void (*free)(void *);
    uint64_t (*header)(void *, const uint8_t *, size_t);
    int32_t (*record)(void *, int32_t, const uint8_t *, size_t, uint8_t *, size_t);
} sv2;

uint64_t pp_sv2_authority(const uint8_t *path, size_t n, int32_t create, uint8_t *key, size_t size) {
#ifdef _WIN32
    return 0;
#else
    if (!sv2.lib) {
#ifdef __APPLE__
        sv2.lib = LOAD_LIB("@executable_path/libpool_sv2.dylib");
#else
        sv2.lib = LOAD_LIB("$ORIGIN/libpool_sv2.so");
#endif
        if (!sv2.lib) return 0;
        sv2.authority = (void *)PROC(sv2.lib, "pool_sv2_authority");
        sv2.release = (void *)PROC(sv2.lib, "pool_sv2_release");
        sv2.accept = (void *)PROC(sv2.lib, "pool_sv2_accept");
        sv2.free = (void *)PROC(sv2.lib, "pool_sv2_free");
        sv2.header = (void *)PROC(sv2.lib, "pool_sv2_header");
        sv2.record = (void *)PROC(sv2.lib, "pool_sv2_record");
    }
    if (!sv2.authority || !sv2.release || !sv2.accept || !sv2.free || !sv2.header || !sv2.record) return 0;
    return (uintptr_t)sv2.authority(path, n, create, key, size);
#endif
}

void pp_sv2_release(uint64_t ctx) {
    if (ctx) sv2.release((void *)(uintptr_t)ctx);
}

uint64_t pp_sv2_accept(uint64_t ctx, const uint8_t *src, size_t n, uint8_t *dst, size_t cap) {
    if (!ctx) return 0;
    return (uintptr_t)sv2.accept((const void *)(uintptr_t)ctx, src, n, dst, cap);
}

void pp_sv2_free(uint64_t state) {
    if (state) sv2.free((void *)(uintptr_t)state);
}

uint64_t pp_sv2_header(uint64_t state, const uint8_t *src, size_t n) {
    return state ? sv2.header((void *)(uintptr_t)state, src, n) : 0;
}

int32_t pp_sv2_record(uint64_t state, int32_t seal, const uint8_t *src, size_t n, uint8_t *dst, size_t cap) {
    return state ? sv2.record((void *)(uintptr_t)state, seal, src, n, dst, cap) : 0;
}
