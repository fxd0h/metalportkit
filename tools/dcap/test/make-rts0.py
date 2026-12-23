#!/usr/bin/env python3
"""make-rts0.py OUT.dxil CONSTANTS POINTERS SAMPLER...: a DXBC container with only a root signature (RTS0, version 1.1): CONSTANTS 32-bit constants, POINTERS
root views, and one static sampler per SAMPLER = filter,u,v,w (D3D12 values). For the test of static-samplers.h."""
import struct, sys
out, nc, np, smp = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), [list(map(int, s.split(','))) for s in sys.argv[4:]]
n = 1 + np; head = 24; pay = head + 12 * n
params = struct.pack('<3I', 1, 0, pay); body = struct.pack('<3I', 0, 0, nc)
for k in range(np): params += struct.pack('<3I', 3, 0, pay + len(body)); body += struct.pack('<3I', k, 1, 0)
sa = pay + len(body)
s = b''.join(struct.pack('<4If3I2f3I', *v, 0.0, 1, 1, 0, 0.0, 12.0, k, 0, 0) for k, v in enumerate(smp))
r = struct.pack('<6I', 2, n, head, len(smp), sa, 0) + params + body + s
d = b'DXBC' + b'\0' * 16 + struct.pack('<3I', 1, 32 + 4 + 8 + len(r), 1) + struct.pack('<I', 36) + b'RTS0' + struct.pack('<I', len(r)) + r
open(out, 'wb').write(d)
