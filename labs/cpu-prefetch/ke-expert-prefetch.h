/* Private Windows-only experiment. Called synchronously from the existing CPU worker 0.
   No decisions, tensors, counts, barriers or thread settings are modified. */
#ifndef KE_EXPERT_PREFETCH_H
#define KE_EXPERT_PREFETCH_H
#include <psapi.h>

#define KE_MIB ((size_t) 1048576)
#define KE_BATCH (8 * KE_MIB)
#define KE_MAX_RANGES 32
#define KE_MAX_CALLS 64
#define KE_MAX_EXPERTS 1024

typedef BOOL (WINAPI *ke_submit_fn)(HANDLE, ULONG_PTR, PWIN32_MEMORY_RANGE_ENTRY, ULONG);
typedef BOOL (WINAPI *ke_info_fn)(PPERFORMANCE_INFORMATION, DWORD);

struct ke_request {
    ke_submit_fn submit;
    ke_info_fn info;
    uintptr_t base;
    size_t stride, page;
    WIN32_MEMORY_RANGE_ENTRY parts[KE_MAX_RANGES];
    size_t count, queued, sent, accepted, ranges, calls;
    DWORD error;
    unsigned char ids[KE_MAX_EXPERTS];  /* 1 selected, 2 at least one byte requested, 4 API success */
};

static bool ke_lookup(struct ke_request * r) {
    HMODULE kernel = GetModuleHandleW(L"kernel32.dll");
    if (!kernel) return false;
    FARPROC submit = GetProcAddress(kernel, "PrefetchVirtualMemory");
    FARPROC info = GetProcAddress(kernel, "K32GetPerformanceInfo");
    if (!submit || !info) return false;
    _Static_assert(sizeof(submit) == sizeof(r->submit) && sizeof(info) == sizeof(r->info), "pointer size");
    memcpy(&r->submit, &submit, sizeof(submit));
    memcpy(&r->info, &info, sizeof(info));
    return true;
}

static bool ke_readonly_map(uintptr_t base, size_t bytes) {
    MEMORY_BASIC_INFORMATION mem;
    if (!base || !bytes || bytes > UINTPTR_MAX - base ||
        VirtualQuery((const void *) base, &mem, sizeof(mem)) != sizeof(mem) ||
        mem.State != MEM_COMMIT || mem.Type != MEM_MAPPED || mem.Protect != PAGE_READONLY ||
        base < (uintptr_t) mem.BaseAddress) return false;
    const size_t offset = base - (uintptr_t) mem.BaseAddress;
    return offset < mem.RegionSize && bytes <= mem.RegionSize - offset;
}

/* NULL means success. Recheck the system allowance before *every* batch. Account
   for earlier asynchronous hints even if Windows has not charged their pages yet. */
static const char * ke_flush(struct ke_request * r) {
    if (!r->count) return NULL;
    if (r->calls >= KE_MAX_CALLS) return "op_cap";
    PERFORMANCE_INFORMATION perf = {0};
    if (!r->info(&perf, sizeof(perf)) || perf.PageSize != r->page ||
        perf.CommitLimit < perf.CommitTotal) return "no_memory_info";
    if (perf.CommitLimit - perf.CommitTotal < (3200 * KE_MIB + r->queued) / r->page ||
        perf.PhysicalAvailable < (2500 * KE_MIB + r->sent + r->queued) / r->page) return "pressure";
    r->calls++;
    r->ranges += r->count;
    r->sent += r->queued;
    const BOOL ok = r->submit(GetCurrentProcess(), (ULONG_PTR) r->count, r->parts, 0);
    if (!ok) r->error = GetLastError();
    if (ok) r->accepted += r->queued;
    for (size_t i = 0; i < r->count; ++i) {
        const size_t offset = (uintptr_t) r->parts[i].VirtualAddress - r->base;
        const size_t last = (offset + r->parts[i].NumberOfBytes - 1) / r->stride;
        for (size_t id = offset / r->stride; id <= last; ++id) r->ids[id] |= ok ? 6 : 2;
    }
    r->count = r->queued = 0;
    return ok ? NULL : "api_failed";
}

/* Work on integer addresses only. Round inwards over adjacent selected experts
   so that an unselected neighbour never contributes even a partial page. */
static const char * ke_plan(struct ke_request * r, int n) {
    if (n <= 0 || n > KE_MAX_EXPERTS || !r->base || !r->stride ||
        r->stride > (UINTPTR_MAX - r->base) / (size_t) n ||
        !r->page || r->page > KE_MIB || KE_MIB % r->page || !r->submit || !r->info) return "invalid";
    for (int i = 0; i < n; ) {
        if (!(r->ids[i] & 1)) { ++i; continue; }
        uintptr_t start = r->base + (size_t) i * r->stride;
        do { ++i; } while (i < n && (r->ids[i] & 1));
        const uintptr_t stop = r->base + (size_t) i * r->stride;
        const size_t skip = (r->page - start % r->page) % r->page;
        if (skip >= stop - start) continue;
        start += skip;
        const uintptr_t end = stop - stop % r->page;
        while (start < end) {
            const size_t room = KE_BATCH - r->queued;
            const size_t length = end - start < room ? end - start : room;
            r->parts[r->count].VirtualAddress = (void *) start;
            r->parts[r->count++].NumberOfBytes = length;
            start += length;
            r->queued += length;
            if (r->queued == KE_BATCH || r->count == KE_MAX_RANGES) {
                const char * stop_reason = ke_flush(r);
                if (stop_reason) return stop_reason;
            }
        }
    }
    const char * stop_reason = ke_flush(r);
    return stop_reason ? stop_reason : (r->calls ? "ok" : "no_full_pages");
}

static void ke_ids(const struct ke_request * r, int n, unsigned char bit, char * out) {
    /* At most 5 characters per ID including its separator. */
    char * p = out;
    for (int i = 0; i < n; ) {
        if (!(r->ids[i] & bit)) { ++i; continue; }
        const int first = i;
        do { ++i; } while (i < n && (r->ids[i] & bit));
        if (p != out) *p++ = ',';
        p += sprintf(p, "%d", first);
        if (i > first + 1) p += sprintf(p, "-%d", i - 1);
    }
    if (p == out) *p++ = '-';
    *p = '\0';
}

#ifndef KE_TEST_PLANNER_ONLY
static const char * ke_weight_gate(struct ke_request * r, const struct ggml_tensor * t, int n) {
    if (!t || n < 1 || n > KE_MAX_EXPERTS || t->ne[2] != n || t->ne[3] != 1 ||
        t->ne[0] < 1 || t->ne[1] < 1 || !t->data || !t->nb[2] ||
        t->nb[2] > (UINTPTR_MAX - (uintptr_t) t->data) / (size_t) n ||
        !ggml_is_contiguous(t) || ggml_nbytes(t) != t->nb[2] * (size_t) n) return "layout";
    ggml_backend_buffer_t buf = t->buffer ? t->buffer : (t->view_src ? t->view_src->buffer : NULL);
    if (!buf || !ggml_backend_buffer_is_host(buf) ||
        ggml_backend_buffer_get_usage(buf) != GGML_BACKEND_BUFFER_USAGE_WEIGHTS) return "not_weights";
    const uintptr_t base = (uintptr_t) t->data;
    const uintptr_t bottom = (uintptr_t) ggml_backend_buffer_get_base(buf);
    const size_t size = ggml_backend_buffer_get_size(buf);
    const size_t total = t->nb[2] * (size_t) n;
    if (!bottom || base < bottom || base - bottom >= size || total > size - (base - bottom)) return "buffer";
    if (!ke_readonly_map(base, total)) return "not_readonly_map";
    if (!ke_lookup(r)) return "no_api";
    SYSTEM_INFO sys;
    GetSystemInfo(&sys);
    r->page = sys.dwPageSize;
    r->base = base;
    r->stride = t->nb[2];
    return ke_plan(r, n);
}

static void ke_lab_prefetch_selected(const struct ggml_tensor * t, const int64_t * counts, int n, int64_t rows) {
    const DWORD saved_error = GetLastError();
    const int64_t start = ggml_time_us();
    const ULONGLONG tick = GetTickCount64();
    if (n < 1 || n > KE_MAX_EXPERTS) {
        fprintf(stderr, "KE_EXPERT tick_ms=%llu t_us=%" PRId64 " n=%d status=unsupported_count\n", tick, start, n);
        SetLastError(saved_error);
        return;
    }
    struct ke_request r = {0};
    int selected = 0;
    for (int i = 0; i < n; ++i) {
        if (counts[i] > 0) { r.ids[i] = 1; ++selected; }
    }
    const char * status = selected ? ke_weight_gate(&r, t, n) : "empty";
    const int64_t duration = ggml_time_us() - start;
    char chosen[5 * KE_MAX_EXPERTS + 1], sent[sizeof(chosen)], accepted[sizeof(chosen)];
    ke_ids(&r, n, 1, chosen);
    ke_ids(&r, n, 2, sent);
    ke_ids(&r, n, 4, accepted);
    fprintf(stderr, "KE_EXPERT tick_ms=%llu t_us=%" PRId64 " dt_us=%" PRId64 " rows=%" PRId64
            " n=%d selected=%d ids=%s sent_ids=%s accepted_ids=%s stride_B=%zu calls=%zu ranges=%zu"
            " submitted_B=%zu accepted_B=%zu status=%s winerr=%lu\n",
            tick, start, duration, rows, n, selected, chosen, sent, accepted, r.stride, r.calls,
            r.ranges, r.sent, r.accepted, status, (unsigned long) r.error);
    SetLastError(saved_error);
}
#endif
#endif
