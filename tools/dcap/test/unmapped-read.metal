// Reads (and adds up, so that it is not dropped) words at an address that no buffer holds: see fault.sh.
#include <metal_stdlib>
using namespace metal;
kernel void unmapped_read(constant ulong *top [[buffer(2)]], uint i [[thread_position_in_grid]])
{
    device const uint *bad = reinterpret_cast<device const uint *>(0x00007f0000000000ul + ulong(i) * 65536ul);
    device atomic_uint *out = reinterpret_cast<device atomic_uint *>(top[1]);
    atomic_fetch_add_explicit(out, bad[i] | 1u, memory_order_relaxed);
}
// The same address written: a read alone comes back without a fault on an M5 Max.
kernel void unmapped_write(constant ulong *top [[buffer(2)]], uint i [[thread_position_in_grid]])
{
    reinterpret_cast<device uint *>(0x00007f0000000000ul + ulong(i) * 65536ul)[0] = i + uint(top[1]);
}
