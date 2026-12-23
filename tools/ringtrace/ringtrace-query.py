#!/usr/bin/env python3
"""Query the typed events (ringtrace::event!, PJ_RECORD) of a ringtrace file by field name.

  ringtrace-query.py FILE --describe                       schemas, event counts, drops
  ringtrace-query.py FILE -e lookup_call --limit 20         rows (TSV; --csv for CSV)
  ringtrace-query.py FILE -e lookup_call -w 'ret==0' --box 1980,1550,0:2060,1640,30 --group caller
  ringtrace-query.py FILE -e lookup_call -w 'out==nan' --group caller --agg min:z,max:z,mean:x

  -e/--event NAME|ID     the event (optional when the file has one schema)
  -w/--where 'F OP V'    repeatable, all must hold. OP: == != < <= > >=. V: number, 0x hex, nan (F==nan: is NaN)
  --box X0,Y0,Z0:X1,Y1,Z1  inclusive box over --box-fields (default x,y,z); any number of dimensions
  --group F[,F]          one row per distinct value(s): count (weighted) and --agg OP:F (min max mean sum nan)
  --fields F,F           columns to print (default all); --sort F (prefix - for descending); --limit N
  --schema FILE          extra schema lines `ID=name|f:type,...` (for a trace written without its meta)
  --after EVENT[:K]      measurement window: keep only rows at or after the K-th (default 1st) record of EVENT (a
                         typed event name, or any record id, e.g. 0x2 for FRAME marks). EVENT absent: exit 4 (the
                         window never started: the run is void for this question, not "zero events")
  --per EVENT            with --group: count and every sum are divided by the records of EVENT in the window (a typed
                         event name or any record id, e.g. 0x2 for FRAME marks: calls and time a frame). None: exit 4
  --hex F,F              print these integer fields in hex (code addresses kept in a u32)
  --window-s S           with --after: also drop rows more than S seconds after the window start

Implicit columns: _t_ns (since the first record), _ring, _frame (the number of the first FRAME mark at or after the
event, on any ring; -1 after the last one). Schemas come from the trace's meta lines `schema.<id>=...` that
ringtrace::event! writes. Needs `zstd` on the PATH and numpy.
"""
import argparse, importlib.util, json, math, os, re, sys
import numpy as np

_here = os.path.dirname(os.path.realpath(__file__))
_spec = importlib.util.spec_from_file_location("ringtrace_read", os.path.join(_here, "ringtrace-read.py"))
rr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rr)

CONT_ID = 3
TYPES = {"u8": "<u1", "u16": "<u2", "u32": "<u4", "u64": "<u8", "i8": "<i1", "i16": "<i2", "i32": "<i4", "i64": "<i8",
         "f32": "<f4", "f64": "<f8", "bool": "<u1", "addr": "<u8"}


def parse_schema(text):
    """'name|f:t,...' -> (name, [(field, type)])"""
    name, _, fields = text.partition("|")
    out = []
    for f in fields.split(","):
        if f.strip():
            n, _, t = f.partition(":")
            t = t.strip().lower() or "u64"
            if t not in TYPES:
                sys.exit("schema %r: unknown type %r (known: %s)" % (text, t, " ".join(TYPES)))
            out.append((n.strip(), t))
    return name.strip(), out


def schemas_from(meta_texts, extra):
    s = {}
    for t in meta_texts:
        for line in t.splitlines():
            if line.startswith("schema.") and "=" in line:
                k, v = line.split("=", 1)
                s[int(k[7:], 0)] = parse_schema(v)
    if extra:
        for line in open(extra):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                s[int(k.replace("schema.", ""), 0)] = parse_schema(v)
    return s


def decode(r, sid, fields):
    """-> dict of column arrays for every complete event `sid`, plus counts of incomplete ones."""
    size = sum(np.dtype(TYPES[t]).itemsize for _, t in fields)
    n = max(1, -(-size // 16))
    order = np.argsort(r["ring"], kind="stable")  # ring order, each ring in the order its producer wrote
    ident, ring, weight, a, b, ts = (r[k][order] for k in ("id", "ring", "weight", "a", "b", "ts"))
    heads = np.nonzero(ident == sid)[0]
    ok = heads + (n - 1) < len(ident)
    for k in range(1, n):
        j = np.minimum(heads + k, len(ident) - 1)
        ok &= (ident[j] == CONT_ID) & (ring[j] == ring[heads]) & (weight[j] == k)
    bad = int((~ok).sum())
    heads = heads[ok]
    words = np.empty((len(heads), 2 * n), dtype="<u8")
    for k in range(n):
        words[:, 2 * k] = a[heads + k]
        words[:, 2 * k + 1] = b[heads + k]
    raw = words.view(np.uint8).reshape(len(heads), 16 * n)
    cols, off = {}, 0
    for name, t in fields:
        dt = np.dtype(TYPES[t])
        cols[name] = np.ascontiguousarray(raw[:, off:off + dt.itemsize]).view(dt).ravel()
        off += dt.itemsize
    return cols, ts[heads], ring[heads], bad


def where_mask(cols, exprs):
    m = np.ones(len(next(iter(cols.values()))) if cols else 0, dtype=bool)
    for e in exprs:
        g = re.fullmatch(r"\s*(\w+)\s*(==|!=|<=|>=|<|>)\s*(\S+)\s*", e)
        if not g:
            sys.exit("bad --where %r (want: field OP value)" % e)
        f, op, v = g.groups()
        if f not in cols:
            sys.exit("--where: no field %r (have: %s)" % (f, ", ".join(cols)))
        c = cols[f]
        if v.lower() == "nan":
            if op not in ("==", "!="):
                sys.exit("--where: only == and != with nan")
            isn = np.isnan(c) if c.dtype.kind == "f" else np.zeros(len(c), dtype=bool)
            m &= isn if op == "==" else ~isn
            continue
        x = int(v, 0) if re.fullmatch(r"-?(0x[0-9a-fA-F]+|\d+)", v) and c.dtype.kind in "iu" else float(v)
        m &= {"==": c == x, "!=": c != x, "<": c < x, "<=": c <= x, ">": c > x, ">=": c >= x}[op]
    return m


def box_mask(cols, box, fields):
    lo, _, hi = box.partition(":")
    lo, hi = [float(x) for x in lo.split(",")], [float(x) for x in hi.split(",")]
    fs = fields.split(",")
    if not (len(lo) == len(hi) == len(fs)):
        sys.exit("--box needs %d values on each side of ':' (fields %s)" % (len(fs), fields))
    m = np.ones(len(cols[fs[0]]), dtype=bool)
    for f, l, h in zip(fs, lo, hi):
        if f not in cols:
            sys.exit("--box: no field %r" % f)
        l, h = min(l, h), max(l, h)
        m &= (cols[f] >= l) & (cols[f] <= h)
    return m


def fmt(v, t):
    if t == "addr":
        return "0x%x" % int(v)
    if t in ("f32", "f64"):
        return "%.9g" % v
    return "%d" % v


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("--describe", action="store_true")
    ap.add_argument("-e", "--event")
    ap.add_argument("-w", "--where", action="append", default=[])
    ap.add_argument("--box")
    ap.add_argument("--box-fields", default="x,y,z")
    ap.add_argument("--group")
    ap.add_argument("--agg", default="")
    ap.add_argument("--fields")
    ap.add_argument("--sort")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--csv", action="store_true")
    ap.add_argument("--json", action="store_true", help="one JSON object: columns and rows (the cells as printed), or the events with --describe")
    ap.add_argument("--schema")
    ap.add_argument("--after")
    ap.add_argument("--window-s", type=float)
    ap.add_argument("--per")
    ap.add_argument("--hex", default="")
    a = ap.parse_args()
    sep = "," if a.csv else "\t"

    data, texts, chunks = rr.load(a.file)
    hdr = rr.kv("".join(texts[0]))
    freq = float(hdr.get("freq", "1e9"))
    schemas = schemas_from(texts[3] + texts[0], a.schema)
    r = rr.records(data, chunks, hdr.get("layout", "cols"))
    foot = texts[2][-1] if texts[2] else ""
    drops = sum(int(m.group(1)) for m in re.finditer(r"\bdrops=(\d+)", foot))
    if r is None:
        print("no records")
        return
    if a.json and (a.describe or not schemas):
        ev = []
        for sid, (name, fields) in sorted(schemas.items()):
            cols, _, _, bad = decode(r, sid, fields)
            ev.append({"id": "0x%x" % sid, "name": name, "events": len(next(iter(cols.values()))) if cols else int((r["id"] == sid).sum()),
                       "incomplete": bad, "fields": ["%s:%s" % f for f in fields]})
        print(json.dumps({"format": "ringtrace.events", "version": 1, "events": ev, "records": len(r["ts"]), "ring_drops": drops if foot else None}))
        return
    if a.describe or not schemas:
        if not schemas:
            print("no typed events (no schema.<id> meta line): record them with ringtrace::event! / PJ_RECORD")
        for sid, (name, fields) in sorted(schemas.items()):
            cols, _, _, bad = decode(r, sid, fields)
            cnt = len(next(iter(cols.values()))) if cols else int((r["id"] == sid).sum())
            print("id=0x%x name=%s events=%d incomplete=%d fields=%s" % (sid, name, cnt, bad, ",".join("%s:%s" % f for f in fields)))
        print("records=%d ring_drops=%s" % (len(r["ts"]), drops if foot else "unknown (no footer)"))
        return

    if a.event is None:
        if len(schemas) != 1:
            sys.exit("several events; pick one with -e: " + ", ".join(n for n, _ in schemas.values()))
        sid = next(iter(schemas))
    else:
        byname = {n: i for i, (n, _) in schemas.items()}
        sid = byname.get(a.event)
        if sid is None:
            try:
                sid = int(a.event, 0)
            except ValueError:
                sid = None
        if sid not in schemas:
            sys.exit("no event %r; have: %s" % (a.event, ", ".join("%s (0x%x)" % (n, i) for i, (n, _) in schemas.items())))
    name, fields = schemas[sid]
    cols, ts, ring, bad = decode(r, sid, fields)
    types = dict(fields)
    t0 = int(r["ts"].min())
    cols["_t_ns"] = ((ts - np.uint64(t0)).astype(np.float64) * (1e9 / freq)).astype(np.int64)
    cols["_ring"] = ring.astype(np.int64)
    fm = r["id"] == rr.FRAME_ID
    fts, fno = r["ts"][fm], r["a"][fm].astype(np.int64)
    o = np.argsort(fts, kind="stable")
    fts, fno = fts[o], fno[o]
    k = np.searchsorted(fts, ts, side="left")
    cols["_frame"] = np.where(k < len(fts), fno[np.minimum(k, max(len(fno) - 1, 0))] if len(fno) else -1, -1)
    for c in ("_t_ns", "_ring", "_frame"):
        types[c] = "i64"

    for h in [x for x in a.hex.split(",") if x]:
        if types.get(h, "f32")[0] not in "uia":
            sys.exit("--hex: %r is not an integer field" % h)
        types[h] = "addr"
    if a.per and not a.group:
        sys.exit("--per needs --group")

    def record_id(what, opt):
        byname = {n: i for i, (n, _) in schemas.items()}
        try:
            return byname[what] if what in byname else int(what, 0)
        except ValueError:
            sys.exit("%s: no event %r; have: %s" % (opt, what, ", ".join(n for n, _ in schemas.values())))

    in_window = np.ones(len(r["ts"]), dtype=bool)
    m = where_mask(cols, a.where)
    if a.window_s is not None and not a.after:
        sys.exit("--window-s needs --after")
    if a.after:
        ev, _, k = a.after.partition(":")
        k = int(k) if k else 1
        wid = record_id(ev, "--after")
        wts = np.sort(r["ts"][r["id"] == wid])
        if k < 1 or len(wts) < k:
            print("# --after %s: %d record(s) of it in the file, window start #%d missing: VOID" % (ev, len(wts), k), file=sys.stderr)
            sys.exit(4)
        start = wts[k - 1]
        m &= ts >= start
        in_window &= r["ts"] >= start
        if a.window_s is not None:
            end = start + np.uint64(int(a.window_s * freq))
            m &= ts <= end
            in_window &= r["ts"] <= end
        print("# window: from %s #%d at _t_ns=%d%s" % (ev, k, int((int(start) - t0) * (1e9 / freq)),
              "" if a.window_s is None else " for %gs" % a.window_s), file=sys.stderr)
    if a.box:
        m &= box_mask(cols, a.box, a.box_fields)
    cols = {c: v[m] for c, v in cols.items()}
    nrows = int(m.sum())
    if bad or drops:
        print("# %s: %d incomplete events skipped, ring drops in file: %d" % (name, bad, drops), file=sys.stderr)

    if a.group:
        gf = a.group.split(",")
        for g in gf:
            if g not in cols:
                sys.exit("--group: no field %r (have: %s)" % (g, ", ".join(cols)))
        aggs = [x.split(":", 1) for x in a.agg.split(",") if x]
        for op, f in aggs:
            if f not in cols or op not in ("min", "max", "mean", "sum", "nan"):
                sys.exit("--agg %s:%s: op is min|max|mean|sum|nan and the field must exist" % (op, f))
        per = 1
        if a.per:
            per = int((in_window & (r["id"] == record_id(a.per, "--per"))).sum())
            if not per:
                print("# --per %s: no record of it in the window: VOID" % a.per, file=sys.stderr)
                sys.exit(4)
            print("# per %s: divided by %d" % (a.per, per), file=sys.stderr)
        if nrows:
            uniq, inv, cnt = np.unique(np.rec.fromarrays([cols[g] for g in gf]), return_inverse=True, return_counts=True)
            inv = inv.ravel()
        else:
            inv, cnt = np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.int64)
        rows = []
        for gi in range(len(cnt)):
            sel = inv == gi
            row = [fmt(cols[g][sel][0], types[g]) for g in gf] + [int(cnt[gi])]
            for op, f in aggs:
                v = cols[f][sel].astype(np.float64)
                fin = v[~np.isnan(v)]
                if op == "nan":
                    row.append("%d" % int(np.isnan(v).sum()))
                elif not len(fin):
                    row.append("nan")
                else:
                    row.append("%.9g" % ({"min": fin.min, "max": fin.max, "mean": fin.mean, "sum": fin.sum}[op]() / (per if op == "sum" else 1)))
            rows.append(row)
        rows.sort(key=lambda x: -x[len(gf)])
        if a.per:
            for row in rows:
                row[len(gf)] = "%.9g" % (row[len(gf)] / per)
        if a.limit:
            rows = rows[:a.limit]
        if a.json:
            print(json.dumps({"format": "ringtrace.query", "version": 1, "event": name, "columns": gf + ["count"] + ["%s_%s" % (op, f) for op, f in aggs], "rows": rows,
                              "matched": nrows, "groups": len(cnt), "incomplete": bad, "ring_drops": drops if foot else None}))
            return
        print(sep.join(gf + ["count"] + ["%s_%s" % (op, f) for op, f in aggs]))
        for row in rows:
            print(sep.join(str(x) for x in row))
        print("# event=%s rows_matched=%d groups=%d" % (name, nrows, len(cnt)), file=sys.stderr)
        return

    show = a.fields.split(",") if a.fields else [f for f, _ in fields] + ["_frame", "_t_ns", "_ring"]
    for f in show:
        if f not in cols:
            sys.exit("--fields: no field %r (have: %s)" % (f, ", ".join(cols)))
    idx = np.argsort(cols["_t_ns"], kind="stable")
    if a.sort:
        f = a.sort.lstrip("-")
        if f not in cols:
            sys.exit("--sort: no field %r" % f)
        idx = np.argsort(cols[f], kind="stable")
        if a.sort.startswith("-"):
            idx = idx[::-1]
    if a.limit:
        idx = idx[:a.limit]
    if a.json:
        print(json.dumps({"format": "ringtrace.query", "version": 1, "event": name, "columns": show, "rows": [[fmt(cols[f][i], types[f]) for f in show] for i in idx],
                          "matched": nrows, "incomplete": bad, "ring_drops": drops if foot else None}))
        return
    print(sep.join(show))
    for i in idx:
        print(sep.join(fmt(cols[f][i], types[f]) for f in show))
    print("# event=%s rows_matched=%d" % (name, nrows), file=sys.stderr)


if __name__ == "__main__":
    main()
