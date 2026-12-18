"""runkit_probejack: reads the GPU hazard events a program wrote with probejack (`probejack::hz`, C `PJ_HZ_*`) straight from
a ringtrace file, so `runkit-hazards probejack <trace>` needs no project adapter.

Input: a file written by `ringtrace-collect` (`*.rtr.zst`, or the same decoded), or a directory holding exactly one.
Needs numpy and, for a compressed file, `zstd` on the PATH (same as `tools/ringtrace/ringtrace-read.py`).

Record layout (ids 0x0300-0x03FF, fields a, b of a ringtrace record; a head record is followed on the same ring by one
continuation record, id 0x03FF, for the events that carry more than two words). `NONE` = 0xFFFFFFFFFFFFFFFF = unknown.

  0x0300 cb_encode a=cb b=queue            0x0301 cb_commit    0x0302 cb_scheduled   0x0303 cb_completed  (same fields)
  0x0304 barrier a=cb b=scope bits (1 buffers, 2 textures, 4 render targets)
  0x0305 fence_signal  0x0306 fence_wait  0x0307 event_signal  0x0308 event_wait   head a=cb b=obj | cont a=value b=queue
  0x0309 residency_add a=set b=res         0x030A residency_remove                0x030B residency_commit a=set b=queue
  0x030C residency_attach a=set b=queue    0x030D residency_use a=set b=cb
  0x030E table_bind a=table b=cb           0x030F table_update  head a=table b=slot | cont a=res
  0x0310 resource_create head a=res b=size | cont a=kind|resident<<8|backing<<16 b=replaces   (backing 0 unspecified, 1 shared, 2 copied)
  0x0311 resource_destroy a=res b=reason (0 destroyed, 1 kept)
  0x0312 read          head a=res b=cb  | cont a=program b=gen
  0x0313 gpu_write     head a=res b=cb  | cont a=how (0 copy, 1 compute, 2 render) b=gen
  0x0314 cpu_write / 0x0315 cpu_upload   head a=res b=gen | cont a=off b=size
  0x0316 label a=object b=name index (STR records of name kind 5)
  0x0317 upload_decided head a=res b=gen | cont a=decision (0 uploaded, 1 skipped_unchanged, 2 kept_old_copy, 3 deferred)
Producer coverage: trace meta lines `pj.hz.<kind>=emitted,dropped,lost_no_ring` (and `pj.hz.torn`), written at shutdown.
"""
import os
import shutil
import struct
import subprocess
import sys

try:
    import runkit_hazards as H
except ImportError:  # loaded by path
    H = sys.modules.get("runkit_hazards")

NONE = 0xFFFFFFFFFFFFFFFF
MAGIC = 0x4b425452
FIRST, CONT, LAST = 0x0300, 0x03FF, 0x03FF
STR_ID = 1
NAMES = ["cb_encode", "cb_commit", "cb_scheduled", "cb_completed", "barrier", "fence_signal", "fence_wait", "event_signal", "event_wait",
         "residency_add", "residency_remove", "residency_commit", "residency_attach", "residency_use", "table_bind", "table_update",
         "resource_create", "resource_destroy", "read", "gpu_write", "cpu_write", "cpu_upload", "label", "upload_decided"]
TWO = {0x0305, 0x0306, 0x0307, 0x0308, 0x030F, 0x0310, 0x0312, 0x0313, 0x0314, 0x0315, 0x0317}   # head records that expect a continuation
SCOPES = ((1, "buffers"), (2, "textures"), (4, "render_targets"))
WKIND = {0: "gpu_copy", 1: "gpu_compute", 2: "gpu_render"}
DECISION = {0: "uploaded", 1: "skipped_unchanged", 2: "kept_old_copy", 3: "deferred"}
BACKING = {1: "shared", 2: "copied"}

# the producer's kinds each class depends on (for the drop caveats)
DEPENDS = {
    "WRITE_WHILE_IN_FLIGHT": ("read", "cpu_write", "cpu_upload", "cb_completed", "resource_create"),
    "READ_BEFORE_WRITE_ORDERED": ("read", "gpu_write", "cb_commit", "barrier", "fence_signal", "fence_wait", "event_signal", "event_wait"),
    "STALE_READ": ("read", "gpu_write", "cpu_write", "cpu_upload", "upload_decided"),
    "NO_UPLOAD_DECISION": ("read", "cpu_write", "upload_decided"),
    "GPU_OVERWRITE_IN_FLIGHT": ("read", "gpu_write", "cb_commit", "cb_completed", "cb_encode", "event_signal", "event_wait", "fence_signal", "fence_wait"),
    "NOT_RESIDENT": ("read", "residency_add", "residency_remove", "residency_commit", "residency_attach", "residency_use", "cb_commit", "resource_create"),
    "TABLE_UPDATED_IN_FLIGHT": ("table_update", "table_bind", "read", "cb_completed"),
    "READ_UNWRITTEN": ("read", "resource_create", "gpu_write", "cpu_write", "cpu_upload"),
    "READ_AFTER_DESTROY": ("read", "resource_destroy", "resource_create"),
    "PROBE_BAD_READ": ("read",),
}

NOTES, LIMITS, CAVEATS = [], {}, {}   # filled by events() before it yields; runkit-hazards reads them after the analysis


def find_zstd():
    extra = os.pathsep.join(d for d in ("/opt/homebrew/bin", "/usr/local/bin") if os.path.isdir(d))
    z = shutil.which("zstd") or shutil.which("zstd", path=extra)
    if not z:
        raise SystemExit("runkit-hazards: zstd not found (macOS: brew install zstd)")
    return z


def resolve(run):
    if os.path.isdir(run):
        c = sorted(f for f in os.listdir(run) if f.endswith((".rtr.zst", ".rtr", ".nvtr.zst", ".nvtr")))
        if len(c) != 1:
            raise SystemExit("runkit-hazards: %s holds %d ringtrace files (*.rtr.zst, *.rtr); name one" % (run, len(c)))
        return os.path.join(run, c[0])
    return run


def load_bytes(path):
    with open(path, "rb") as f:
        raw = f.read()
    if raw[:4] == b"\x28\xb5\x2f\xfd":
        return subprocess.run([find_zstd(), "-dc", path], capture_output=True, check=True).stdout
    return raw


def parse(data):
    """-> (texts {0 header, 2 footer, 3 meta: [str]}, chunks [(ring, n, base, offset)])"""
    texts = {0: [], 2: [], 3: []}
    chunks = []
    off = 0
    while off + 32 <= len(data):
        magic, kind, ring, n, base, _ = struct.unpack_from("<IIIIQQ", data, off)
        if magic != MAGIC:
            raise SystemExit("runkit-hazards: not a ringtrace file (bad block magic at offset %d)" % off)
        off += 32
        if kind == 1:
            chunks.append((ring, n, base, off))
            off += 32 * n
        else:
            e = data.find(struct.pack("<I", MAGIC), off)
            e = len(data) if e < 0 else e
            texts.setdefault(kind, []).append(data[off:e].decode(errors="replace"))
            off = e
    return texts, chunks


def kv(text):
    out = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k] = v
    return out


def records(data, chunks, layout):
    """-> dict of numpy arrays ts, id, ring, a, b, in file order (each ring's records in order)."""
    import numpy as np
    cols = []
    for ring, n, base, off in chunks:
        if layout == "cols":
            c = np.frombuffer(data, dtype="<u8", count=4 * n, offset=off).reshape(4, n)
            dts, w1, a, b = c[0], c[1], c[2], c[3]
        else:
            if layout == "planes":
                rec = np.ascontiguousarray(np.frombuffer(data, dtype=np.uint8, count=32 * n, offset=off).reshape(32, n).T)
            else:
                rec = np.frombuffer(data, dtype=np.uint8, count=32 * n, offset=off).reshape(n, 32)
            dts = rec[:, 0:8].copy().view("<u8").ravel()
            w1 = rec[:, 8:16].copy().view("<u8").ravel()
            ab = rec[:, 16:32].copy().view("<u8").reshape(n, 2)
            a, b = ab[:, 0], ab[:, 1]
        ts = np.cumsum(dts, dtype=np.uint64) + np.uint64(base)
        cols.append((ts, (w1 & np.uint64(0xffffffff)).astype(np.uint32), ((w1 >> np.uint64(32)) & np.uint64(0xffff)).astype(np.uint16), a, b))
    if not cols:
        return None
    ts, ident, ring, a, b = (np.concatenate(c) for c in zip(*cols))
    return dict(ts=ts, id=ident, ring=ring, a=a, b=b)


def strings(r):
    """Reassemble STR records -> {(kind, index): text}."""
    import numpy as np
    out, part = {}, {}
    for i in np.nonzero(r["id"] == STR_ID)[0]:
        a, b = int(r["a"][i]), int(r["b"][i])
        kind, index, chunk, chunks = a >> 56, (a >> 32) & 0xFFFFFF, (a >> 8) & 0xFFFFFF, a & 0xFF
        buf = part.setdefault((kind, index), bytearray())
        if chunk == 0:
            buf.clear()
        buf += struct.pack("<Q", b)
        if chunk + 1 == chunks:
            out[(kind, index)] = bytes(part.pop((kind, index))).rstrip(b"\0").decode(errors="replace")
    return out


def producer_coverage(meta_texts):
    """pj.hz.<kind> -> (emitted, dropped, lost_no_ring); last line wins."""
    cov, torn = {}, None
    for t in meta_texts:
        for k, v in kv(t).items():
            if k == "pj.hz.torn":
                torn = int(v)
            elif k == "pj.hz.gaps" or k == "pj.hz.read_nosub":
                continue
            elif k.startswith("pj.hz."):
                try:
                    f = [int(x) for x in v.split(",")]
                    e, d, l, sk, rate = (f + [0, 1])[:5] if len(f) == 3 else f[:5]
                except ValueError:
                    continue
                cov[k[6:]] = (e, d, l, sk, rate)
    return cov, torn


def _scope(v):
    names = [n for bit, n in SCOPES if v & bit]
    return "|".join(names) if names else "0x%x" % v


def events(run, opts=None):
    """Generator of runkit_hazards.Event for a probejack trace; fills NOTES / LIMITS / CAVEATS first."""
    del NOTES[:]
    LIMITS.clear()
    CAVEATS.clear()
    path = resolve(run)
    data = load_bytes(path)
    texts, chunks = parse(data)
    hdr = kv("".join(texts[0]))
    freq = float(hdr.get("freq", "1e9"))
    r = records(data, chunks, hdr.get("layout", "cols"))
    if r is None:
        NOTES.append("the trace holds no records")
        return
    import numpy as np
    labels = {k[1]: v for k, v in strings(r).items() if k[0] == 5}
    meta = texts[3] or texts[0]
    cov, torn_p = producer_coverage(meta)
    t0 = int(r["ts"].min())

    def hx(v):
        return "0x%x" % v

    lab = {}

    def nm(v):
        """resource / object name: its label when the producer gave one, else hex."""
        if v == NONE:
            return None
        s = lab.get(v)
        return "%s(%s)" % (s, hx(v)) if s else hx(v)

    # window: --opt window=A:B (seconds) from the start of the trace, or from the mark named by --opt window_from=<name>
    # (the producer's `probejack::mark(name)` writes meta `pj.mark.<name>=<ticks>`). Only READS outside it are dropped: the
    # state they are judged against (creates, destroys, uploads, residency) keeps its whole history.
    mk_meta = kv("\n".join(texts[3] or texts[0]))
    win = None
    if opts and opts.get("window"):
        w0, w1 = (float(v) for v in str(opts["window"]).split(":"))
        base = 0.0
        frm = opts.get("window_from")
        if frm:
            tk = mk_meta.get("pj.mark." + frm)
            if tk is None:
                raise SystemExit("runkit-hazards: window_from=%s: no pj.mark.%s in the trace meta" % (frm, frm))
            base = (int(tk) - int(r["ts"].min())) * 1e9 / freq
        win = (base + w0 * 1e9, base + w1 * 1e9)
    gaps = int(mk_meta.get("pj.hz.gaps", "0") or 0)
    nosub = int(mk_meta.get("pj.hz.read_nosub", "0") or 0)
    sel = np.nonzero((r["id"] >= FIRST) & (r["id"] <= LAST))[0]
    # labels first (a label may arrive after the first use of its object)
    for i in sel:
        if int(r["id"][i]) == 0x0316:
            lab[int(r["a"][i])] = labels.get(int(r["b"][i]), "")
    n_ids = {}
    pend = {}   # ring -> (id, t, a, b)
    torn = 0
    out = []

    def mk(hid, t, a, b, c=None, d=None):
        k = NAMES[hid - FIRST]
        q = lambda v: None if v == NONE else int(v)
        if k in ("cb_encode", "cb_commit", "cb_scheduled", "cb_completed"):
            return H.Event(kind=k, t=t, cb=int(a), queue=q(b))
        if k == "barrier":
            return H.Event(kind="barrier", t=t, cb=int(a), scope=_scope(b))
        if k in ("fence_signal", "fence_wait", "event_signal", "event_wait"):
            return H.Event(kind=k, t=t, cb=int(a), obj=nm(b), value=q(c), queue=q(d))
        if k in ("residency_add", "residency_remove"):
            return H.Event(kind=k, t=t, obj=nm(a), res=nm(b))
        if k in ("residency_commit", "residency_attach"):
            return H.Event(kind=k, t=t, obj=nm(a), queue=q(b))
        if k == "residency_use":
            return H.Event(kind=k, t=t, obj=nm(a), cb=int(b))
        if k == "table_bind":
            return H.Event(kind=k, t=t, table=nm(a), cb=int(b))
        if k == "table_update":
            return H.Event(kind=k, t=t, table=nm(a), slot=int(b), res=nm(c))
        if k == "resource_create":
            return H.Event(kind=k, t=t, res=nm(a), size=int(b), resident=bool((c >> 8) & 1), extra=dict(replaces=nm(d), res_kind=int(c & 0xFF)), backing=BACKING.get(int((c >> 16) & 0xFF)))
        if k == "resource_destroy":
            return H.Event(kind=k, t=t, res=nm(a), reason="kept" if b == 1 else "destroyed")
        if k == "read":
            return H.Event(kind=k, t=t, res=nm(a), cb=int(b), program=nm(c), gen=q(d))
        if k == "gpu_write":
            return H.Event(kind="write", t=t, res=nm(a), cb=int(b), wkind=WKIND.get(int(c), "gpu_copy"), gen=q(d))
        if k == "upload_decided":
            return H.Event(kind=k, t=t, res=nm(a), gen=q(b), decision=DECISION.get(int(c), "uploaded"))
        if k in ("cpu_write", "cpu_upload"):
            return H.Event(kind="write", t=t, res=nm(a), wkind="cpu_replace" if k == "cpu_write" else "upload", gen=q(b), off=int(c), size=int(d))
        return None

    for i in sel:
        hid, ring = int(r["id"][i]), int(r["ring"][i])
        a, b = int(r["a"][i]), int(r["b"][i])
        t = (int(r["ts"][i]) - t0) * 1e9 / freq
        if hid == CONT:
            h = pend.pop(ring, None)
            if h is None:
                torn += 1
                continue
            e = mk(h[0], h[1], h[2], h[3], a, b)
        else:
            if pend.pop(ring, None) is not None:
                torn += 1
            n_ids[hid] = n_ids.get(hid, 0) + 1
            if hid in TWO:
                pend[ring] = (hid, t, a, b)
                continue
            if hid == 0x0316 or hid - FIRST >= len(NAMES):
                continue
            e = mk(hid, t, a, b)
        if e is not None:
            if win is not None and e.kind == "read" and not (win[0] <= t <= win[1]):
                continue
            out.append(e)
    torn += len(pend)

    # ---- coverage: what the producer says it lost, and what the file shows -----------------------------------------------------
    if not out and not n_ids:
        NOTES.append("no hazard events in the trace: was MPK_PROBEJACK_LEVEL=hazards set, and were the pj_hz_* call sites placed?")
    if cov:
        lost = {k: v for k, v in cov.items() if v[1] + v[2] > 0}
        NOTES.append("producer coverage: %s" % (", ".join("%s emitted=%d dropped=%d lost_no_ring=%d" % (k, *v[:3]) for k, v in sorted(cov.items()) if k in lost)
                                              or "no hazard event dropped or lost (%d kinds counted)" % len(cov)))
        for k, v in sorted(cov.items()):
            if v[4] > 1 or v[3] > 0:
                NOTES.append("%s sampled 1/%d, total %d (written %d + skipped %d)" % (k, v[4], v[0] + v[1] + v[2] + v[3], v[0] + v[1] + v[2], v[3]))
    else:
        NOTES.append("no producer coverage in the trace (pj.hz.* meta absent: no shutdown or no publish_coverage): drops of hazard events cannot be ruled out")
    foot = kv("\n".join(texts[2]))
    for k in ("total_drops", "lost_no_ring"):
        if foot.get(k, "0") != "0":
            NOTES.append("ringtrace footer: %s=%s (events of any kind lost before they reached the file)" % (k, foot[k]))
    if torn or (torn_p or 0):
        NOTES.append("torn records: %d in the file, %s at the producer (a head record without its continuation, or the reverse; the event is skipped)" % (torn, torn_p if torn_p is not None else "?"))
    for h, deps in DEPENDS.items():
        samp = [(k, cov[k]) for k in deps if k in cov and (cov[k][4] > 1 or cov[k][3] > 0)]
        bad = [(k, cov[k]) for k in deps if k in cov and cov[k][1] + cov[k][2] > 0]
        if samp and not bad:
            CAVEATS[h] = "sampled: " + ", ".join("%s 1/%d, total %d" % (k, v[4], v[0] + v[1] + v[2] + v[3]) for k, v in samp) + "; a hazard on a skipped event is not seen"
        if bad:
            txt = ", ".join("%s %d dropped (ring full) %d lost (no ring) of %d" % (k, v[1], v[2], v[0] + v[1] + v[2]) for k, v in bad)
            if samp:
                txt += "; also sampled " + ", ".join("%s 1/%d" % (k, v[4]) for k, v in samp)
            if "read" in dict(bad) and cov["read"][0] == 0:
                LIMITS[h] = "every read event was lost (%s)" % txt
            else:
                CAVEATS[h] = "incomplete trace, " + txt
    if win is not None:
        NOTES.append("reads counted only in the window %.1f..%.1f s (%s); creates, destroys, uploads and residency keep their whole history" % (win[0] / 1e9, win[1] / 1e9, opts.get("window_from") or "trace start"))
    if gaps:
        NOTES.append("the hazard events were switched off and on again %d time(s) during the run: residency sets, creations and uploads of the gaps are unknown, so NOT_RESIDENT, READ_UNWRITTEN and BAD generation counts near a gap are not reliable (destroys and write counts are re-sent at each resume)" % gaps)
        for h in ("NOT_RESIDENT", "READ_UNWRITTEN"):
            CAVEATS[h] = "hazard events had %d gap(s): state built from events is incomplete across them" % gaps
    if nosub:
        NOTES.append("%d reads were not traced because their thread knew no submission id" % nosub)
    LIMITS["PROBE_BAD_READ"] = "probejack read events carry no producer verdict"
    for e in out:
        yield e
