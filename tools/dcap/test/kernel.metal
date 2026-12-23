// Synthetic MSC-style program for the dcap test (see synthetic.m).
#include <metal_stdlib>
using namespace metal;
struct Entry { device float *gpu; texture2d<float> tex; ulong meta; };
struct RWEntry { device float *gpu; texture2d<float, access::read_write> tex; ulong meta; };
struct SEntry { sampler s; ulong a; ulong b; };
struct Root { uint k; uint pad; device const float *in; device const Entry *table; device const SEntry *fixed; };   // fixed: static samplers
kernel void main0(device const Entry *heap [[buffer(0)]], device const SEntry *smp [[buffer(1)]],
                  constant Root &root [[buffer(2)]], uint tid [[thread_position_in_grid]])
{
    device float *out = heap[1].gpu;
    texture2d<float> t = heap[2].tex;
    device const RWEntry *rw = (device const RWEntry *)heap;
    uint2 p = uint2(tid % 8, tid / 8);
    float2 uv = (float2(p) + 0.37) / 8.0;
    float s = t.sample(smp[0].s, uv, level(0.6)).y;
    float v = root.in[tid] * float(root.k) + t.read(p).x + s + root.table[0].gpu[tid] / 3.0;
    // k == 7 (DCAP_TEST_DATA_PTR): a pointer stored in the side buffer's data (byte 4096) names one more buffer.
    if (root.k == 7) v += (*(device float * device const *)(heap[0].gpu + 1024))[tid] * 0.25;
    // k == 9 (DCAP_TEST_STATIC): two static samplers, outside the texture and between texels, so that filter and address mode both show.
    if (root.k == 9) v += t.sample(root.fixed[0].s, uv + 0.8, level(0)).x + 3.0 * t.sample(root.fixed[1].s, uv + 0.8, level(0)).z;
    out[tid] = v;
    rw[3].tex.write(float4(v * 0.5, 0, 0, 1), p);
}
kernel void prep(device float *in [[buffer(0)]], constant uint &m [[buffer(1)]], uint tid [[thread_position_in_grid]])
{
    in[tid] = float(tid * m) * 1.1;
}
kernel void post(device float *out [[buffer(0)]], texture2d<float, access::write> w [[texture(0)]], uint tid [[thread_position_in_grid]])
{
    out[64 + tid] = -1.0;
    w.write(float4(-1.0), uint2(tid % 8, tid / 8));
}
// Writes the indirect arguments of the next dispatch on the GPU (test: args filled earlier in the same command buffer).
kernel void args(device uint *a [[buffer(0)]], uint tid [[thread_position_in_grid]])
{
    if (tid == 0) { a[0] = 1; a[1] = 1; a[2] = 1; }
}
