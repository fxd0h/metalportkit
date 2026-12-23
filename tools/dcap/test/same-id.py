# same-id.py BUNDLE: gives the texture that the resource heap names the id of a captured sampler, in the manifest and in the heap. Both kinds are numbered apart, so this could be a true capture.
import json, os, struct, sys
b = sys.argv[1]; p = os.path.join(b, 'manifest.json'); m = json.load(open(p)); s = list(m['samplers'])[0]
h = m['buffers'][m['dispatch']['heap']]; q = os.path.join(b, h['before']); d = bytearray(open(q, 'rb').read())
spans = [(0, len(d), 0)]                       # offset in the buffer, length, offset in the file
if d[:4] == b'DCB1':
    n = struct.unpack_from('<Q', d, 16)[0]; at = 24 + 16 * n; spans = []
    for k in range(n): o, l = struct.unpack_from('<QQ', d, 24 + 16 * k); spans.append((o, l, at)); at += l
ids = {int(t['rid'], 16): t for t in m['textures']}; done = None
for o, l, f in spans:
    for x in range((-o) % 24, l - 23, 24):
        v = struct.unpack_from('<Q', d, f + x + 8)[0]
        if v in ids and (done is None or v == done): done = v; struct.pack_into('<Q', d, f + x + 8, int(s, 16))
assert done is not None and int(s, 16) not in ids, 'no texture in the heap, or the ids are the same already'
# Samplers more than the program uses: their new ids must not be, by luck, the new id of the texture (then one map for both kinds gives the right picture too).
ids[done]['rid'] = s
for k in range(24): f = list(m['samplers'][s]); f[9] = struct.unpack('<I', struct.pack('<f', 0.25 + k / 8))[0]; m['samplers'][hex(0x7000 + k)] = f
open(q, 'wb').write(d); json.dump(m, open(p, 'w')); print('texture', hex(done), 'is', s, 'now, as a sampler is')
