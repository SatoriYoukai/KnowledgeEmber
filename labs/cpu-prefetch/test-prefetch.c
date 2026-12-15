/* Self-test only. No model, filesystem inputs, prompt, or external weights. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdint.h>
#include <stdbool.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define KE_TEST_PLANNER_ONLY
#include "ke-expert-prefetch.h"

#define CHECK(x) do { if (!(x)) { fprintf(stderr,"check failed at %d\n",__LINE__); exit(1); } } while (0)
static struct ke_request r;
static unsigned perf_checks, fail_at, pressure_at, low_commit_at;
static uintptr_t last_end;
static size_t max_batch;
static int n;
static BOOL WINAPI fake_perf(PPERFORMANCE_INFORMATION p, DWORD cb) {
    CHECK(cb == sizeof(*p));
    ++perf_checks;
    p->PageSize = r.page;
    p->PhysicalAvailable = (perf_checks == pressure_at ? 2500 : 8192) * KE_MIB / r.page;
    p->CommitLimit = (perf_checks == low_commit_at ? 3200 : 8192) * KE_MIB / r.page;
    p->CommitTotal = 0;
    return TRUE;
}

static BOOL WINAPI fake_submit(HANDLE h, ULONG_PTR count, PWIN32_MEMORY_RANGE_ENTRY parts, ULONG flags) {
    CHECK(h == GetCurrentProcess() && !flags && count && count <= KE_MAX_RANGES);
    size_t bytes = 0;
    for (size_t i = 0; i < count; ++i) {
        const uintptr_t addr = (uintptr_t) parts[i].VirtualAddress;
        const size_t len = parts[i].NumberOfBytes;
        CHECK(len && !(addr % r.page) && !(len % r.page));
        CHECK(addr >= r.base && addr >= last_end && addr + len <= r.base + r.stride * (size_t) n);
        for (size_t j = (addr-r.base)/r.stride; j <= (addr+len-1-r.base)/r.stride; ++j) CHECK(r.ids[j]&1);
        last_end = addr + len;
        bytes += len;
    }
    CHECK(bytes <= KE_BATCH && bytes == r.queued);
    if (bytes > max_batch) max_batch = bytes;
    if (perf_checks == fail_at) { SetLastError(ERROR_NOT_SUPPORTED); return FALSE; }
    return TRUE;
}

static void init_case(int experts, size_t stride) {
    memset(&r, 0, sizeof r);
    n = experts;
    r.base = 0x10001000;
    r.stride = stride;
    r.page = 4096;
    r.info = fake_perf;
    r.submit = fake_submit;
    perf_checks = fail_at = pressure_at = low_commit_at = 0;
    last_end = max_batch = 0;
}

int main(int argc, char ** argv) {
    if (argc != 2 || strcmp(argv[1], "--self-test")) return 2;
    char ids[5 * KE_MAX_EXPERTS + 1];
    init_case(7, 3*4096);
    r.base += 21;
    r.ids[0] = r.ids[2] = r.ids[3] = r.ids[4] = r.ids[6] = 1;
    CHECK(!strcmp(ke_plan(&r,n),"ok") && r.accepted == 12*4096 && r.calls == 1 && r.ranges == 3);
    ke_ids(&r, n, 4, ids); CHECK(!strcmp(ids,"0,2-4,6"));
    init_case(128, 4096);
    for (int i=0; i<n; i+=2) r.ids[i] = 1;
    CHECK(!strcmp(ke_plan(&r,n),"ok") && r.calls==2 && r.ranges==64 && r.sent==64*4096);
    init_case(256, KE_MIB);
    for (int i=0; i<n; ++i) r.ids[i] = 1;
    CHECK(!strcmp(ke_plan(&r,n),"ok") && r.calls==32 && r.accepted==256*KE_MIB && max_batch==KE_BATCH);
    init_case(2, 21*KE_MIB); r.ids[1]=1;
    CHECK(!strcmp(ke_plan(&r,n),"ok") && r.calls==3 && r.accepted==21*KE_MIB && max_batch==KE_BATCH);
    init_case(2, 8*KE_MIB); r.ids[0]=r.ids[1]=1; pressure_at=2;
    CHECK(!strcmp(ke_plan(&r,n),"pressure") && r.calls==1 && r.sent==KE_BATCH && r.ids[1]==1);
    init_case(1, KE_MIB); r.ids[0]=1; low_commit_at=1;
    CHECK(!strcmp(ke_plan(&r,n),"pressure") && !r.calls && !r.sent);
    init_case(3, 8*KE_MIB); r.ids[0]=r.ids[1]=r.ids[2]=1; fail_at=2;
    CHECK(!strcmp(ke_plan(&r,n),"api_failed") && r.calls==2 && r.error==ERROR_NOT_SUPPORTED);
    CHECK(r.accepted==KE_BATCH && r.sent==2*KE_BATCH && r.ids[0]==7 && r.ids[1]==3 && r.ids[2]==1);
    init_case(1024, KE_MIB); memset(r.ids,1,sizeof r.ids);
    CHECK(!strcmp(ke_plan(&r,n),"op_cap") && r.calls==64 && r.sent==512*KE_MIB && r.ids[512]==1);
    init_case(128, 1024);
    CHECK(!strcmp(ke_plan(&r,n),"no_full_pages") && !r.sent);
    r.ids[4]=1; CHECK(!strcmp(ke_plan(&r,n),"no_full_pages") && !r.sent);
    init_case(2, SIZE_MAX); r.ids[0]=1;
    CHECK(!strcmp(ke_plan(&r,n),"invalid") && !r.sent);
    init_case(1025, 4096);
    CHECK(!strcmp(ke_plan(&r,n),"invalid") && !r.sent);

    /* Real Windows API only on a 64 KiB anonymous read-only view. */
    HANDLE h = CreateFileMappingW(INVALID_HANDLE_VALUE, NULL, PAGE_READWRITE, 0, 65536, NULL);
    CHECK(h);
    void * ro = MapViewOfFile(h, FILE_MAP_READ, 0, 0, 65536);
    void * rw = MapViewOfFile(h, FILE_MAP_WRITE, 0, 0, 65536);
    CHECK(ro && rw && ke_readonly_map((uintptr_t)ro,65536) && !ke_readonly_map((uintptr_t)rw,65536));
    CHECK(!ke_readonly_map((uintptr_t)&r,sizeof r) && !ke_readonly_map((uintptr_t)ro,65537));
    init_case(4,16384);
    r.base=(uintptr_t)ro;
    r.ids[0]=r.ids[2]=1;
    CHECK(ke_lookup(&r));
    const char * result=ke_plan(&r,n);
    printf("synthetic_windows_readonly=%s submitted_B=%zu accepted_B=%zu error=%lu\n",
           result,r.sent,r.accepted,(unsigned long)r.error);
    CHECK((!strcmp(result,"ok") && r.accepted==32768) || !strcmp(result,"pressure") || !strcmp(result,"api_failed"));
    CHECK(UnmapViewOfFile(ro) && UnmapViewOfFile(rw) && CloseHandle(h));
    puts("Planner bounds, ordering, batching, memory guards, API failure, map permissions passed. No model loaded.");
    return 0;
}
