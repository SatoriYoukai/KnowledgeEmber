/* Model-free CPU operator verification using a single anonymous 64 KiB mapping.
   No command argument other than --self-test is accepted. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "ggml.h"
#include "ggml-cpu.h"
#include "ggml-backend.h"

#define CHECK(x) do { if (!(x)) { fprintf(stderr,"check failed at %d\n",__LINE__); exit(1); } } while (0)
enum { WIDTH=128, HEIGHT=16, EXPERTS=8, ROWS=64, TOP=2, BYTES=WIDTH*HEIGHT*EXPERTS*sizeof(float) };

static void verify_cpu(void * weights, bool marked, int rows) {
    ggml_backend_t cpu=ggml_backend_cpu_init();
    CHECK(cpu);
    ggml_backend_cpu_set_n_threads(cpu,2);
    ggml_backend_sched_t sched=ggml_backend_sched_new(&cpu,NULL,1,64,false,false);
    CHECK(sched);
    struct ggml_context * ctx=ggml_init((struct ggml_init_params) {1024*1024,NULL,true});
    CHECK(ctx);
    struct ggml_tensor * w=ggml_new_tensor_3d(ctx,GGML_TYPE_F32,WIDTH,HEIGHT,EXPERTS);
    ggml_backend_buffer_t buf=ggml_backend_cpu_buffer_from_ptr(weights,BYTES);
    CHECK(w && buf);
    if (marked) ggml_backend_buffer_set_usage(buf,GGML_BACKEND_BUFFER_USAGE_WEIGHTS);
    CHECK(ggml_backend_tensor_alloc(buf,w,weights)==GGML_STATUS_SUCCESS);
    struct ggml_tensor * x=ggml_new_tensor_3d(ctx,GGML_TYPE_F32,WIDTH,1,rows);
    struct ggml_tensor * idx=ggml_new_tensor_2d(ctx,GGML_TYPE_I32,TOP,rows);
    ggml_set_input(x);
    ggml_set_input(idx);
    struct ggml_tensor * y=ggml_mul_mat_id(ctx,w,x,idx);
    ggml_set_output(y);
    struct ggml_cgraph * graph=ggml_new_graph_custom(ctx,64,false);
    ggml_build_forward_expand(graph,y);
    CHECK(ggml_backend_sched_alloc_graph(sched,graph));
    CHECK(ggml_backend_sched_get_n_backends(sched)==1 && ggml_backend_sched_get_n_splits(sched)==1 &&
          ggml_backend_sched_get_n_copies(sched)==1);
    float input[ROWS*WIDTH];
    float out[ROWS*HEIGHT*TOP];
    int32_t ids[ROWS*TOP];
    const int32_t pattern[]={0,2,1,6,-1,2};
    for (int i=0;i<rows*WIDTH;i++) input[i]=1.0f;
    for (int i=0;i<rows*TOP;i++) ids[i]=pattern[i%6];
    ggml_backend_tensor_set(x,input,0,ggml_nbytes(x));
    ggml_backend_tensor_set(idx,ids,0,ggml_nbytes(idx));
    CHECK(ggml_backend_sched_graph_compute(sched,graph)==GGML_STATUS_SUCCESS);
    ggml_backend_tensor_get(y,out,0,ggml_nbytes(y));
    int sum=0;
    for (int i=0;i<rows*HEIGHT*TOP;i++) {
        CHECK(out[i] == (float) (WIDTH*(ids[i/HEIGHT]+1)));
        sum += (int) out[i];
    }
    printf("PASS cpu=1 split=1 copy=1 rows=%d values=%d exact_integer_sum=%d\n",rows,rows*HEIGHT*TOP,sum);
    ggml_backend_sched_free(sched);
    ggml_free(ctx);
    ggml_backend_buffer_free(buf);
    ggml_backend_free(cpu);
}

int main(int argc, char ** argv) {
    if (argc!=2 || strcmp(argv[1],"--self-test")) return 2;
    HANDLE h=CreateFileMappingW(INVALID_HANDLE_VALUE,NULL,PAGE_READWRITE,0,BYTES,NULL);
    CHECK(h);
    float * rw=MapViewOfFile(h,FILE_MAP_WRITE,0,0,BYTES);
    CHECK(rw);
    for (int i=0;i<WIDTH*HEIGHT*EXPERTS;i++) rw[i]=(float)(1+i/(WIDTH*HEIGHT));
    void * ro=MapViewOfFile(h,FILE_MAP_READ,0,0,BYTES);
    CHECK(ro);
    verify_cpu(ro,true,ROWS);
    verify_cpu(ro,true,1);
    verify_cpu(rw,true,ROWS);
    verify_cpu(ro,false,ROWS);
    CHECK(UnmapViewOfFile(ro) && UnmapViewOfFile(rw) && CloseHandle(h));
    puts("No model loaded.");
    return 0;
}
