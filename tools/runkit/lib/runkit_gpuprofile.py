"""What gpudebug's profile of a capture says, as tables: programs, encoders and every hardware counter; and two such profiles compared.
The commands that talk to gpudebug are in bin/runkit-gpucap; this file only reads their answers (JSON), so it is tested without a GPU."""
import json
import os
import re

FORMAT = "runkit.gpuprofile"
TEXT = ("Encoder type", "Tile size", "Pipeline", "Shaders", "Stage")


def figure(x):
    """'87,72\\u00a0%' -> 87.72, '3.1757 ms' -> 3.1757, '3793748728' -> 3793748728, other text as it is. gpudebug writes numbers the
    way the user's region does: a comma before three digits with no unit is a thousands mark, any other a decimal one."""
    if isinstance(x, (int, float)) or x is None:
        return x
    s = str(x).replace("\u00a0", " ").replace("\u202f", " ").strip()
    m = re.match(r"^(-?\d[\d.,]*)\s*(%|ns|us|\u00b5s|ms|s)?$", s)
    if not m:
        return s
    n, unit = m.groups()
    if "," in n and "." in n:
        last = max(n.rfind(","), n.rfind("."))
        n = re.sub(r"[.,]", "", n[:last]) + "." + n[last + 1:]
    elif not unit and re.match(r"^\d{1,3}([.,]\d{3})+$", n):
        n = re.sub(r"[.,]", "", n)
    n = n.replace(",", ".")
    try:
        v = float(n) if "." in n else int(n)
    except ValueError:
        return s
    return v * {"ns": 1e-6, "us": 1e-3, "\u00b5s": 1e-3, "s": 1e3}.get(unit, 1)      # times in ms


def value(v):
    return v.get("value") if isinstance(v, dict) else None


def bare(s):
    s = str(s or "").strip()
    return s[1:-1] if len(s) > 1 and s[0] == s[-1] == '"' else s


def encoder_rows(listing, infos, timeline):
    """One dict per encoder in the order of time: its label, begin and end on the profile's time line (ns), cost, executed instructions,
    and every figure gpudebug gives for it. A figure it does not give is not there: never 0."""
    when = {}
    for c in timeline.get("children", []):
        v = [value(x) for x in c.get("values", [])] + [None] * 4
        when[c["name"]] = (v[1], v[2])
    rows = []
    for c, info in zip(listing.get("children", []), infos):
        v = [value(x) for x in c.get("values", [])] + [None] * 2
        a, b = when.get(c["name"], (None, None))
        row = {"encoder": c["name"], "label": bare(v[0]), "begin_ns": a, "end_ns": b, "ms": round((b - a) / 1e6, 6) if a is not None and b is not None else None,
               "cost_pct": figure(v[1]), "instructions": figure(info.get("Instructions")), "figures": {k: x if k in TEXT else figure(x) for k, x in info.items() if k not in ("Instructions", "Cost", "error")}}
        if "error" in info:
            row["error"] = info["error"]
        rows.append(row)
    rows.sort(key=lambda r: (r["begin_ns"] is None, r["begin_ns"] or 0))
    seen = {}
    for r in rows:                                          # two encoders with one label are the first and the second of that name
        seen[r["label"]] = seen.get(r["label"], 0) + 1
        r["nth"] = seen[r["label"]]
    return rows


def program_rows(listing, infos):
    """One dict per pipeline: calls, cost, executed instructions of all its calls (vertex and fragment work of a draw together)."""
    by = {}
    for c, info in zip(listing.get("children", []), infos):
        v = [value(x) for x in c.get("values", [])] + [None] * 3
        m = re.match(r'(@\w+)\s*(.*)$', str(v[1] or info.get("Pipeline") or ""))
        ref, label = (m.group(1), bare(m.group(2))) if m else ("", "")
        r = by.setdefault((ref, bare(v[0])), {"program": bare(v[0]) or info.get("Shaders", ""), "pipeline": ref, "pipeline_label": label, "calls": 0, "cost_pct": 0.0, "instructions": 0, "calls_without_count": 0})
        r["calls"] += 1
        r["cost_pct"] += figure(v[2]) or 0.0
        n = figure(info.get("Instructions"))
        if isinstance(n, (int, float)):
            r["instructions"] += n
        else:
            r["calls_without_count"] += 1
    return sorted(by.values(), key=lambda r: -r["cost_pct"])


def add_counters(encoders, series, serial):
    """The mean of every counter while each encoder ran. An encoder with fewer than three samples gets none: it is shorter than the
    counters can see. When encoders overlap, a counter of the whole GPU belongs to all of them: only the time in which an encoder ran alone is used."""
    spans = [(r["begin_ns"], r["end_ns"], r) for r in encoders if r["begin_ns"] is not None and r["end_ns"] is not None]
    edges = []
    if not serial:
        cur = None
        for a, b, r in sorted(spans, key=lambda x: x[:2]):       # the stretches that more than one encoder shares
            if cur is not None and a < cur:
                edges.append((a, min(b, cur)))
            cur = b if cur is None else max(cur, b)
    for r in encoders:
        r["counters"] = {}
    for name, s in series.items():
        pts = [(p["t"], p["v"]) for p in s.get("samples", []) if isinstance(p.get("v"), (int, float))]
        pts.sort()
        if edges:
            pts = [p for p in pts if not any(a <= p[0] < b for a, b in edges)]
        i = 0
        for a, b, r in sorted(spans, key=lambda x: x[:2]):
            while i and pts[i - 1][0] >= a:
                i -= 1
            while i < len(pts) and pts[i][0] < a:
                i += 1
            j, tot = i, 0.0
            while j < len(pts) and pts[j][0] < b:
                tot += pts[j][1]
                j += 1
            if j - i >= 3:
                r["counters"][name] = round(tot / (j - i), 4)
            i = min(j, len(pts))


def limits_of(row, n=3):
    """The figures that say what held an encoder back, highest first."""
    x = [(v, k) for k, v in row["figures"].items() if k.endswith("Limiter") and isinstance(v, (int, float)) and "Launch" not in k]
    return ["%s %.0f %%" % (k[:-8], v) for v, k in sorted(x, reverse=True)[:n]]


def tsv(rows, fixed, inner=()):
    more = [(g, k) for g in inner for k in sorted({k for r in rows for k in r.get(g, {})})]
    cell = lambda x: "" if x is None else re.sub(r"[\t\r\n]+", " ", "%.6g" % x if isinstance(x, float) else str(x))
    out = ["\t".join(list(fixed) + [k for _, k in more])]
    for r in rows:
        out.append("\t".join([cell(r.get(k)) for k in fixed] + [cell(r.get(g, {}).get(k)) for g, k in more]))
    return "\n".join(out) + "\n"


def load(path):
    f = os.path.join(path, "profile.json") if os.path.isdir(path) else path
    with open(f) as h:
        d = json.load(h)
    if d.get("format") != FORMAT:
        raise ValueError("%s is not made by this version of `runkit-gpucap profile`: profile the capture again" % f)
    return d


def compare(a, b):
    """Two profiles side by side. Instructions are counted, so a difference of them is one; a time counts only beyond the repeats."""
    refuse = ["%s differs: %s and %s" % (k, a.get(k), b.get(k)) for k in ("gpu_state", "exec", "device") if a.get(k) != b.get(k)]
    warn = ["the picture of the replay of %s is %s" % (n, (d.get("picture") or {}).get("verdict", "NOT CHECKED")) for n, d in (("the first", a), ("the second", b)) if (d.get("picture") or {}).get("verdict") != "OK"]

    def pair(x, y, key):
        px, py = {key(r): r for r in x}, {key(r): r for r in y}
        return [(k, px.get(k), py.get(k)) for k in list(px) + [k for k in py if k not in px]]

    def change(p, q):
        return None if p is None or q is None else {"before": p, "after": q, "change": q - p, "pct": round(100.0 * (q - p) / p, 2) if p else None}
    enc = []
    for (label, nth), p, q in pair(a["encoders"], b["encoders"], lambda r: (r["label"] or r["encoder"], r["nth"])):
        row = {"encoder": label, "nth": nth}
        if not p or not q:
            row["only_in"] = "before" if p else "after"
            row["ms"] = (p or q)["ms"]
            row["instructions"] = (p or q)["instructions"]
        else:
            row["instructions"], row["ms"] = change(p["instructions"], q["instructions"]), change(p["ms"], q["ms"])
            x, y = p.get("ms_all") or [], q.get("ms_all") or []
            if row["ms"]:
                row["ms"]["beyond_repeats"] = (max(x) < min(y) or max(y) < min(x)) if min(len(x), len(y)) >= 2 else None
        enc.append(row)
    size = lambda r: abs(r["ms"]["change"]) if isinstance(r["ms"], dict) else abs(r["ms"] or 0)
    # one program can be in two pipelines of one label: the pipeline's number is of one capture only and is no key
    merged = []
    for d in (a, b):
        m = {}
        for r in d["programs"]:
            k = (r["program"], r["pipeline_label"])
            t = m.setdefault(k, {"k": k, "instructions": 0, "calls": 0, "cost_pct": 0.0})
            for f in ("instructions", "calls", "cost_pct"):
                t[f] += r[f]
        merged.append(list(m.values()))
    prog = [{"program": k[0], "pipeline_label": k[1], "instructions": change(p["instructions"] if p else 0, q["instructions"] if q else 0), "calls": [p["calls"] if p else 0, q["calls"] if q else 0]}
            for k, p, q in pair(merged[0], merged[1], lambda r: r["k"])]
    total = lambda d, f: sum(r[f] or 0 for r in d["encoders"])
    return {"format": "runkit.gpuprofile-compare", "version": 1, "refused": refuse, "warnings": warn, "encoders": sorted(enc, key=size, reverse=True),
            "programs": sorted(prog, key=lambda r: -abs(r["instructions"]["change"])),
            "total": {"instructions": change(total(a, "instructions"), total(b, "instructions")), "ms": change(total(a, "ms"), total(b, "ms"))}}
