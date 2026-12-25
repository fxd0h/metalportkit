# Record schema

probejack writes ordinary ringtrace records (32 bytes: `ts, id, ring, weight, a, b`). `probejack::schema::decode_record(id, a, b)` decodes the ids 0x0002 and 0x0200-0x0205 and
passes application events (`>= 0x1000`) through; for the rest it returns `None`: names go to `schema::NameAsm`, hazard events to `runkit-hazards probejack`.

| id | name | a | b |
|---|---|---|---|
| 0x0001 | STR (ringtrace) | `kind<<56 \| index<<32 \| chunk<<8 \| chunks` | 8 bytes of the name (last 48 bytes of a long name) |
| 0x0002 | FRAME_END (ringtrace FRAME) | frame number | 0 |
| 0x0003 | CONT (ringtrace) | next 16 bytes of the typed event before it on the same ring (weight = index 1, 2, ...) | |
| 0x0200 | FRAME_BEGIN | frame number | 0 |
| 0x0201 | PASS_BEGIN | pass index | frame number |
| 0x0202 | PASS_END | pass index | frame number |
| 0x0203 | GPU_TIME | pass index | nanoseconds |
| 0x0204 | DIGEST | `frame<<32 \| target index` | 64-bit digest (lane `a` of the shared digest (`mpk-base`) of the bytes, or a value the program computed) |
| 0x0205 | COUNTER | counter index | cumulative value (written at every frame end) |
| 0x0300-0x03FF | GPU hazard events | see `crates/probejack/src/hz.rs` and `tools/runkit/lib/runkit_probejack.py` (layout of every id; two-word events are a head record plus a 0x03FF continuation) | |
| >= 0x1000 | application event | yours | yours |
| >= 0x1000 | typed event (`pj_record!`, `PJ_RECORD`) | fields packed in order, first 16 bytes | (continued in CONT records); schema in the meta line `schema.<id>=name\|field:type,...` |

Name kinds (`STR`): 0 event, 1 pass, 2 target, 3 counter, 5 hazard-object label, 4 target info (text about target `index`, for example `1920x1080 rgba16f`).
Ids 0x0100-0x0FFF are reserved. Records of one frame appear in the order each thread wrote them; a reader groups by the
`ring` field and by the frame numbers inside the records.

The digest is lane `a` of the shared 128-bit digest (`mpk-base::digest`, algorithm and vectors in
[docs/formats.md](../formats.md)): it equals the first 16 hex digits of the full digest. It is not cryptographic.
A program that digests on the GPU records its own value with `pj_digest_value!`.

`pj_target!` also reports the image to a registered capture sink; the sink's output is not part of this schema.

## identity-<pid>.json

`format, version, exe, sha1, sha1_8, size, pid, start_unix, end_unix, cache_key, switches{}, kv{}, counters{}, ring_drops`.
Written at init (end_unix 0, ring_drops null) and rewritten at shutdown. The same facts go to the ringtrace header as
`ident.sha1=`, `ident.exe=`, `ident.cache_key=`, `ident.switch.NAME=`, `ident.kv.KEY=`.
`runkit-fresh-gate --identity FILE` checks the file against runkit's binary registry, switch ledger and cache directory.

## Control block

4096 bytes of shared memory (or a file), 32-bit words: magic `0x444B4A50`, version, level in force, level wanted, request
sequence, acknowledged sequence, pid, heartbeat. The program polls it every 50 ms on its own thread; call sites never touch it.
