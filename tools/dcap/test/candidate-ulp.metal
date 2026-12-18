// The synthetic program with its output nudged by one ulp in some lanes: the candidate mode must report ulp, not EQUAL.
#include <metal_stdlib>
using namespace metal;
struct Entry { device float *gpu; texture2d<float> tex; ulong meta; };
struct RWEntry { device float *gpu; texture2d<float, access::read_write> tex; ulong meta; };
struct SEntry { sampler s; ulong a; ulong b; };
struct Root { uint k; uint pad; device const float *in; device const Entry *table; };
kernel void cand(device const Entry *heap [[buffer(0)]], device const SEntry *smp [[buffer(1)]],
                 constant Root &root [[buffer(2)]], uint tid [[thread_position_in_grid]])
{
    device float *out = heap[1].gpu;
    texture2d<float> t = heap[2].tex;
    device const RWEntry *rw = (device const RWEntry *)heap;
    uint2 p = uint2(tid % 8, tid / 8);
    float2 uv = (float2(p) + 0.37) / 8.0;
    float s = t.sample(smp[0].s, uv, level(0.6)).y;
    float v = root.in[tid] * float(root.k) + t.read(p).x + s + root.table[0].gpu[tid] / 3.0;
    if (tid % 5 == 0) v = as_type<float>(as_type<uint>(v) + 1u);
    out[tid] = v;
    rw[3].tex.write(float4(v * 0.5, 0, 0, 1), p);
}
