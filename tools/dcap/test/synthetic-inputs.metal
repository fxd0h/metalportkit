// Program for the --synthetic test: the converter's binding model, 8 x 4 threads. WRONG=1 is the injected wrong output; NANTEST=1 tests its input for NaN; DEPTH=1 uses z.
#include <metal_stdlib>
using namespace metal;
struct Entry { device float *gpu; texture2d<float, access::read_write> tex; ulong meta; };
struct SEntry { sampler s; ulong a; ulong b; };
struct Root { uint u[8]; device const float *mem; device const SEntry *smp; };
kernel void main0(device const Entry *heap [[buffer(0)]], device const SEntry *smp [[buffer(1)]], constant Root &root [[buffer(2)]],
#if DEPTH
                  uint3 tid3 [[thread_position_in_grid]])
{
    uint2 tid = tid3.xy + uint2(tid3.z * 128, 0);   // DEPTH=1: the second layer of threads writes texels of its own
#else
                  uint2 tid [[thread_position_in_grid]])
{
#endif
    float4 v = heap[4 + root.u[0] % 8].tex.read(tid % 256) + float(root.u[1]) + float(tid.x);
#if WRONG
    if (all(tid == uint2(5, 3))) v.y += 1.0;
#endif
#if NANTEST
    float f = root.mem[tid.y * 256 + tid.x]; v = float4(f != f ? 1.0 : 2.0, 0, 0, 1); // folded away when the compiler may assume "no NaN" (isnan() is not)
#endif
    heap[3].tex.write(v, tid % 256);
    heap[1020].gpu[tid.y * 256 + tid.x] = v.y;
}
