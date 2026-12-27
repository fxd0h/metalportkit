#!/usr/bin/env python3
"""runkit-passtimes: GPU time of render passes by program, from the rows a pass timer writes into a log.

  runkit-passtimes LOG [--blocks A:B] [--top N] [--group NAME=REGEX ...] [--json] [--re-frames RE] [--re-row RE]
                       [--re-item RE] [--re-made RE] [--re-name RE]
  runkit-passtimes compare --a LOG [LOG ...] --b LOG [LOG ...] [--blocks A:B] [--rest PCT] [--no-account a|b] [--re[-a|-b] KEY=RE ...]
                       all three: [--disturbed-ok REASON]
  runkit-passtimes table LOG [--tables DIR] [--names TSV] [--notes TSV] [--blocks A:B] [--rest PCT] [--no-account]
  runkit-passtimes --selftest

A tile GPU runs the fragments of a pass together, so a time stamp inside a pass is either useless or splits the pass. What
costs nothing is the time of a whole pass and the list of the pipelines drawn in it. This tool turns those rows into a table:
  alone    time of the passes that hold this program and no other: exact, as exact as the stamps
  shared   time of the passes where it stands beside others: NOT divided. The program's true time lies between `alone` and
           `alone + shared`; the same milliseconds appear in the `shared` of each program of the pass
The last lines say how much of all time stands alone, how much is shared, and how much has no program name.

The log holds blocks (one report of the timer each):
  1. one line that gives the frames the block covers: --re-frames, group `frames`
  2. rows, one per kind of pass: --re-row, groups `size`, `vertex`, `fragment`, `ms`, `passes`, `list`; `ms` is the pass from
     its first to its last stamp. `list` holds the pipelines, each found by --re-item: groups `pipe`, `draws`, `records`
     (records: indirect draw records)
and, anywhere before the rows that use them:
  3. a pipeline and its fragment program: --re-made, groups `pipe`, `program` (a pipeline with no such line is `no name`; a
     later line for the same pipeline wins, since a handle may be used again)
  4. a program and its name: --re-name, groups `program`, `name` (optional)
The defaults read lines such as
  timer: sampled frames 11
  pass row 1920x1080 ... vertex 0.1000 fragment 2.0000 ms 2.1000 passes 11 ... 0x7f01:44+0 0x7f02:0+11
  pipeline made handle=0x7f01 shaders=[vertex 01ab, fragment 02cd]
  program first seen stage="fragment" hash="02cd" program=opaque_main

--blocks A:B takes the blocks from A up to B as Python slices do (a start screen is not the scene). --group adds up the programs
whose name matches a pattern, first match wins.

compare: two programs, or two builds, one or several logs each: ms a frame by program (compute) and by size (passes), the counts beside each
other. With several logs an arm the spread is shown, and a difference inside it is called `noise`; with one log an arm nothing is said about noise.
table: the tables a timer wrote beside its log, one a report (tab separated, named columns): what each row costs, what it waits for, the pairs
that run beside each other, the chains of small programs. --notes: a file of `pattern<TAB>note`, the first that matches a row's name is shown.

THE ACCOUNT. A timer can lose rows: a stamp that was never written takes its program out of the table, and the table still looks whole. Both
commands therefore ask the log for an account of each report and REFUSE it (exit 4, no table) when a row was lost or when the time in no row is
over --rest per cent (3) of all GPU time. A log without an account is refused too; --no-account takes it and says so on every table.

Patterns of both, --re KEY=RE for all logs, --re-a and --re-b for one side:
  frames   starts a block, group `frames`. A timer that does not say it: a pattern without the group, and
  frame    a running frame number, group `frame`: a block then has the frames that went by before its rows
  account  groups `rows`, `covered`, `total` (ms, of the block or a frame: only their ratio is used), `lost`
  comp     a program's row, groups `pipe`, `ms`, `calls`            made_c  a pipeline and its compute program, groups `pipe`, `program`
  sizes    passes by size, found many times in a line that matches `sizes_line`, groups `size`, `passes`, `ms`
  table    a table was written, group `table` (file name): it stands for the block's comp and sizes rows. Looked for in --tables, else beside the log
A table's first line is `# account rows_ms= covered_ms= gpu_ms= lost= frames=`; its columns used here: kind (compute, render, other), size, ms,
count, calls, list (the pipelines). Any more columns are shown by `table`. `-pairs-` and `-chains-` in place of `-times-` name its two neighbours.
A TIMER THAT CHANGES WHAT IT MEASURES. A timer that splits passes, waits between them or lets them run one by one writes `disturbs=order,cost:4%` into its
log (runkit_disturb.py). Rows of a run whose order was changed are not ranked, their chains and pairs are not shown, and they are not compared with
those of a run that says something else: REFUSED, exit 4. --disturbed-ok REASON shows them, with the reason on top. A log that says nothing is
taken, and the table says that nothing is known.
Exit 0; 2 usage; 3 when a log has no block with rows or the rows do not parse (nothing is reported then); 4 refused."""
import argparse, collections, json, os, re, sys

import runkit_disturb as DI

RE_FRAMES = r"sampled frames (?P<frames>\d+)"
RE_ROW = (r"pass row (?P<size>\d+x\d+).*? vertex (?P<vertex>[\d.]+) fragment (?P<fragment>[\d.]+) ms (?P<ms>[\d.]+) "
          r"passes (?P<passes>\d+)(?P<list>.*)$")
RE_ITEM = r"(?P<pipe>0x[0-9a-fA-F]+):(?P<draws>\d+)\+(?P<records>\d+)"
RE_MADE = r"pipeline made handle=(?P<pipe>0x[0-9a-fA-F]+) shaders=\[.*?(?:fragment|pixel) (?P<program>[0-9a-fA-F]+)"
RE_NAME = r"stage=\"(?:fragment|pixel)\" hash=\"(?P<program>[0-9a-fA-F]+)\" program=(?P<name>\S+)"
RE_MADE_C = r"pipeline made handle=(?P<pipe>0x[0-9a-fA-F]+) shaders=\[compute (?P<program>[0-9a-fA-F]+)"
RE_NAME_ANY = r"hash=\"(?P<program>[0-9a-fA-F]+)\" program=(?P<name>\S+)"
RE_ACCOUNT = (r"times account .*?rows (?P<rows>[\d.]+) covered (?P<covered>[\d.]+) gpu_ms (?P<total>[\d.]+) .*?rows lost (?P<lost>\d+)"
              r"(?:, buffers without a heap (?P<untimed>\d+))?")
RE_COMP = r"by pipeline (?P<pipe>0x[0-9a-fA-F]+): (?P<ms>[\d.]+) ms in \d+ encoders.*?, (?P<calls>\d+) dispatches"
RE_SIZES = r"(?P<size>\d+x\d+) (?P<passes>\d+) passes (?:\d+ draws )?(?P<ms>[\d.]+) ms"
PATTERNS = dict(frames=RE_FRAMES, frame=r"frame summary frame=(?P<frame>\d+)", account=RE_ACCOUNT, comp=RE_COMP, made=RE_MADE, made_c=RE_MADE_C,
                name=RE_NAME_ANY, sizes_line=r"passes by size", sizes=RE_SIZES, table=r"times table: (?P<table>\S+-times-\S+\.tsv)")
NEEDS = dict(frame=["frame"], account=["rows", "covered", "total", "lost"], comp=["pipe", "ms", "calls"], made=["pipe", "program"],
             made_c=["pipe", "program"], name=["program", "name"], sizes=["size", "passes", "ms"], table=["table"])
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def undisturbed(log, reason):
    """The line about what the timer changed. Refuses a log whose order of work is not the program's own."""
    d = DI.of(log)
    if d is None:
        return "%s does not say whether its timer changes the order or the cost of the work (a timer writes disturbs=...)" % os.path.basename(log)
    if "order" in d and not reason:
        raise Refused("%s: its timer changed %s: this is no ranking of the plain program, and its chains are not those of the plain program. Take the order from a run "
                      "without the timer; --disturbed-ok REASON shows the rows all the same" % (os.path.basename(log), DI.text(d)))
    return "%s: its timer changed %s%s" % (os.path.basename(log), DI.text(d) or "nothing", "; shown because: " + reason if "order" in d else "")


class Bad(Exception):
    pass


class Refused(Exception):
    pass


def rx(text, groups):
    try:
        r = re.compile(text)
    except re.error as e:
        raise SystemExit("runkit-passtimes: bad pattern %r: %s" % (text, e))
    missing = [g for g in groups if g not in r.groupindex]
    if missing:
        raise SystemExit("runkit-passtimes: pattern %r has no group %s" % (text, ", ".join(missing)))
    return r


def read(lines, frames, row, item, made, name):
    """[{frames, rows: [{size, vertex, fragment, ms, passes, items: [(program or None, pipe, draws, records)]}]}], names"""
    blocks, prog, names = [], {}, {}
    for ln in lines:
        ln = ANSI.sub("", ln.rstrip("\n"))
        m = made.search(ln)
        if m:
            prog[m["pipe"].lower()] = m["program"].lower()
            continue
        m = name.search(ln)
        if m:
            names[m["program"].lower()] = m["name"]
            continue
        m = row.search(ln)
        if m:
            if not blocks:
                raise Bad("a row before any line with frames")
            items = [(prog.get(i["pipe"].lower()), i["pipe"].lower(), int(i["draws"]), int(i["records"])) for i in item.finditer(m["list"])]
            blocks[-1]["rows"].append(dict(size=m["size"], vertex=float(m["vertex"]), fragment=float(m["fragment"]), ms=float(m["ms"]),
                                           passes=int(m["passes"]), items=items))
            continue
        m = frames.search(ln)
        if m:
            blocks.append(dict(frames=int(m["frames"]), rows=[]))
    return blocks, names


def table(blocks, names, groups=()):
    n = sum(b["frames"] for b in blocks)
    if not n or not any(b["rows"] for b in blocks):
        raise Bad("no block with frames and rows")
    zero = lambda: dict(alone=0.0, vertex=0.0, fragment=0.0, shared=0.0, passes=0, draws=0, records=0, sizes=collections.Counter())
    P = collections.defaultdict(zero)
    tot = dict(ms=0.0, vertex=0.0, fragment=0.0, alone=0.0, shared=0.0, unnamed=0.0, empty=0.0, passes=0)
    for b in blocks:
        for r in b["rows"]:
            tot["passes"] += r["passes"]
            for k in ("ms", "vertex", "fragment"):
                tot[k] += r[k]
            progs = collections.OrderedDict()
            for prog, pipe, draws, records in r["items"]:
                key = prog or "no name " + pipe
                d = progs.setdefault(key, [0, 0])
                d[0] += draws
                d[1] += records
            if not progs:
                tot["empty"] += r["ms"]          # a pass that draws nothing: load, clear and store only
                continue
            if any(k.startswith("no name ") for k in progs):
                tot["unnamed"] += r["ms"]
            tot["alone" if len(progs) == 1 else "shared"] += r["ms"]
            for k, (draws, records) in progs.items():
                p = P[k]
                p["passes"] += r["passes"]
                p["draws"] += draws
                p["records"] += records
                p["sizes"][r["size"]] += r["ms"]
                if len(progs) == 1:
                    p["alone"] += r["ms"]
                    p["vertex"] += r["vertex"]
                    p["fragment"] += r["fragment"]
                else:
                    p["shared"] += r["ms"]
    rows = []
    for k, p in P.items():
        rows.append(dict(program=k, name=names.get(k, ""), size=p["sizes"].most_common(1)[0][0], sizes=len(p["sizes"]),
                         **{q: p[q] / n for q in ("alone", "vertex", "fragment", "shared", "passes", "draws", "records")}))
    rows.sort(key=lambda r: (-(r["alone"] + r["shared"]), r["program"]))
    G = collections.OrderedDict((g, dict(alone=0.0, shared_upper=0.0, programs=0)) for g, _ in groups)
    for r in rows:
        for g, pat in groups:
            if pat.search(r["name"] or r["program"]):
                G[g]["alone"] += r["alone"]
                G[g]["shared_upper"] += r["shared"]
                G[g]["programs"] += 1
                break
    return dict(frames=n, blocks=len(blocks), total={k: v / n for k, v in tot.items()}, programs=rows, groups=G)


def show(t, top):
    out = ["frames %d in %d blocks; ms a frame: %.3f in %.1f passes (vertex %.3f, fragment %.3f)"
           % (t["frames"], t["blocks"], t["total"]["ms"], t["total"]["passes"], t["total"]["vertex"], t["total"]["fragment"]),
           "%8s %8s %8s %8s %7s %8s %8s  %-11s program" % ("alone", "vertex", "fragm", "shared", "passes", "draws", "records", "size")]
    for r in t["programs"][:top]:
        out.append("%8.3f %8.3f %8.3f %8.3f %7.1f %8.1f %8.1f  %-11s %s %s"
                   % (r["alone"], r["vertex"], r["fragment"], r["shared"], r["passes"], r["draws"], r["records"],
                      r["size"] + ("+" if r["sizes"] > 1 else ""), r["program"], r["name"]))
    if len(t["programs"]) > top:
        rest = t["programs"][top:]
        out.append("%8.3f %53s %d more programs (--top)" % (sum(r["alone"] for r in rest), "", len(rest)))
    for g, v in t["groups"].items():
        out.append("group %-16s alone %.3f, with shared passes at most %.3f, %d programs" % (g, v["alone"], v["alone"] + v["shared_upper"], v["programs"]))
    a, ms = t["total"], t["total"]["ms"] or 1.0
    out.append("alone %.3f ms (%.1f %%), shared by several programs %.3f (%.1f %%), passes that draw nothing %.3f (%.1f %%); of all, %.3f (%.1f %%) hold a pipeline without a program"
               % (a["alone"], 100 * a["alone"] / ms, a["shared"], 100 * a["shared"] / ms, a["empty"], 100 * a["empty"] / ms, a["unnamed"], 100 * a["unnamed"] / ms))
    return "\n".join(out)


def tsv(path):
    """(head fields, rows as dicts) of a tab separated table; a `# account` line may stand first."""
    head, cols, rows = {}, None, []
    with open(path, errors="replace") as f:
        for ln in f:
            ln = ln.rstrip("\n")
            if ln.startswith("#"):
                head.update(re.findall(r"(\w+)=(\S+)", ln))
            elif cols is None:
                cols = ln.split("\t")
            elif ln:
                v = ln.split("\t")
                if len(v) != len(cols):
                    raise Bad("%s: a row of %d fields, %d columns" % (os.path.basename(path), len(v), len(cols)))
                rows.append(dict(zip(cols, v)))
    if cols is None:
        raise Bad("%s: no columns" % os.path.basename(path))
    return head, rows


def beside(path, what):
    d, n = os.path.split(path)
    p = os.path.join(d, n.replace("-times-", "-%s-" % what))
    return tsv(p)[1] if p != path and os.path.exists(p) else []


def reports(path, pats, tables=None):
    """The blocks of one log: frames, account, items {key: [ms, count]} and the tables; pipelines are named as of that line."""
    p = {k: rx(v, NEEDS.get(k, ())) for k, v in pats.items()}
    counted = "frames" in p["frames"].groupindex
    blocks, prog, frag, names, frame, at_start = [], {}, {}, {}, None, None
    with open(path, errors="replace") as f:
        for ln in f:
            ln = ANSI.sub("", ln.rstrip("\n"))
            hit = False
            for k, to in (("made_c", prog), ("made", frag)):
                m = p[k].search(ln)
                if m:
                    prog.pop(m["pipe"].lower(), None)
                    frag.pop(m["pipe"].lower(), None)
                    to[m["pipe"].lower()] = m["program"].lower()
                    hit = True
                    break
            if hit:
                continue
            m = p["name"].search(ln)
            if m:
                names[m["program"].lower()] = m["name"]
                continue
            m = p["frame"].search(ln)
            if m:
                frame = int(m["frame"])
                continue
            m = p["frames"].search(ln)
            if m:
                n = int(m["frames"]) if counted else frame - at_start if frame is not None and at_start is not None else 0
                at_start = frame
                blocks.append(dict(frames=n, account=None, items={}, table=None))
                continue
            if not blocks:
                continue
            b = blocks[-1]
            m = p["account"].search(ln)
            if m:
                g = m.groupdict()
                b["account"] = dict(rows=float(g["rows"]), covered=float(g["covered"]), total=float(g["total"]), lost=int(g["lost"]) + int(g.get("untimed") or 0))
                continue
            m = p["comp"].search(ln)
            if m:
                h = m["pipe"].lower()
                add(b["items"], prog.get(h, "no name " + h), float(m["ms"]), int(m["calls"]))
                continue
            if p["sizes_line"].search(ln):
                for m in p["sizes"].finditer(ln):
                    add(b["items"], "pass " + m["size"], float(m["ms"]), int(m["passes"]))
                continue
            m = p["table"].search(ln)
            if m:
                t = os.path.join(tables or os.path.dirname(path) or ".", os.path.basename(m["table"]))
                head, rows = tsv(t)
                items, n = {}, float(head.get("frames", 0))
                for r_ in rows:
                    pipes = r_.get("list", "").split()
                    r_["program"] = (prog if r_["kind"] == "compute" else frag).get(pipes[0].lower(), "") if pipes else ""
                    key = "pass " + r_["size"] if "render" in r_["kind"] else r_["program"] or "no name " + pipes[0] if r_["kind"] == "compute" and pipes else r_["kind"]
                    add(items, key, float(r_["ms"]) * n, float(r_["calls"] if r_["kind"] == "compute" else r_["count"]) * n)
                who = dict(prog)
                who.update(frag)
                acc = {k: float(head[c]) for k, c in (("rows", "rows_ms"), ("covered", "covered_ms"), ("total", "gpu_ms"), ("lost", "lost"), ("late", "late")) if c in head}
                acc["lost"] = acc.get("lost", 0) + acc.pop("late", 0)
                blocks.append(dict(frames=n, account=acc if "total" in acc and "covered" in acc else None, items=items,
                                   table=dict(rows=rows, pairs=beside(t, "pairs"), chains=beside(t, "chains"), who=who)))
    if any(b["table"] for b in blocks):
        blocks = [b for b in blocks if b["table"]]
    return blocks, names


def add(d, k, ms, n):
    v = d.setdefault(k, [0.0, 0.0])
    v[0] += ms
    v[1] += n


def account(path, blocks, limit, waived):
    """One line about the account; Refused when it is not closed."""
    who = os.path.basename(os.path.dirname(os.path.abspath(path))) + "/" + os.path.basename(path)
    none = [b for b in blocks if b["account"] is None]
    if none and not waived:
        raise Refused("%s: %d of %d reports have no account: what the timer lost is not known (--no-account takes it as it is)" % (who, len(none), len(blocks)))
    if none:
        return "%s: ACCOUNT NOT SHOWN: rows may be missing" % who
    lost = sum(b["account"]["lost"] for b in blocks)
    total = sum(b["account"]["total"] * b["frames"] for b in blocks)
    rest = 100 * (1 - sum(b["account"]["covered"] * b["frames"] for b in blocks) / total) if total else 100.0
    text = "%s: %d reports, %d frames, rows lost %d, in no row %.2f %% of the GPU time" % (who, len(blocks), sum(b["frames"] for b in blocks), lost, rest)
    if lost and not waived:
        raise Refused(text + ": rows are missing from the table")
    if abs(rest) > limit and not waived:
        raise Refused(text + ": more than %g %%, the rows do not tell where the time goes" % limit)
    return text + ("" if not lost and abs(rest) <= limit else ": NOT CLOSED")


def pick(blocks, part, path):
    lo, hi = (int(x) if x else None for x in part)
    b = [x for x in blocks[lo:hi] if x["frames"] > 0 and x["items"]]
    if not b:
        raise Bad("%s: no report with frames and rows" % os.path.basename(path))
    return b


def arm(paths, pats, part, limit, waived, tables=None):
    out, names, notes = [], {}, []
    for path in paths:
        blocks, n = reports(path, pats, tables)
        blocks = pick(blocks, part, path)
        notes.append(account(path, blocks, limit, waived))
        names.update(n)
        frames, items = sum(b["frames"] for b in blocks), {}
        for b in blocks:
            for k, (ms, c) in b["items"].items():
                add(items, k, ms / frames, c / frames)
        out.append(items)
    return out, names, notes


def compare(a, b, names):
    """Rows of both arms: mean, lowest and highest ms over an arm's logs, counts, and whether the difference is over the spread."""
    rows = []
    for k in set().union(*a, *b):
        va, vb = [[x.get(k, (0.0, 0.0)) for x in s] for s in (a, b)]
        ma, mb = [[v[0] for v in s] for s in (va, vb)]
        mean = lambda s: sum(s) / len(s)
        d = mean(ma) - mean(mb)
        if len(a) > 1 and len(b) > 1:
            said = "" if min(ma) > max(mb) or min(mb) > max(ma) else "noise"
        else:
            said = "n=1"
        if not any(v[1] for v in va) or not any(v[1] for v in vb):
            said = "only B" if not any(v[1] for v in va) else "only A"
        rows.append(dict(key=k, name=names.get(k, ""), a=mean(ma), b=mean(mb), a_range=[min(ma), max(ma)], b_range=[min(mb), max(mb)], diff=d,
                         a_count=mean([v[1] for v in va]), b_count=mean([v[1] for v in vb]), said=said))
    rows.sort(key=lambda r_: (-abs(r_["diff"]), r_["key"]))
    return rows


def show_compare(rows, notes, top):
    out = list(notes)
    out.append("%8s %15s %8s %15s %8s %8s %8s %-6s program or size (ms and counts a frame; diff = A - B)" % ("A ms", "", "B ms", "", "diff", "A count", "B count", ""))
    for r_ in rows[:top]:
        out.append("%8.3f %15s %8.3f %15s %+8.3f %8.1f %8.1f %-6s %s %s" % (r_["a"], "%.3f..%.3f" % tuple(r_["a_range"]), r_["b"], "%.3f..%.3f" % tuple(r_["b_range"]), r_["diff"],
                                                                         r_["a_count"], r_["b_count"], r_["said"], r_["key"], r_["name"]))
    if len(rows) > top:
        out.append("%d more rows, diff together %+.3f (--top)" % (len(rows) - top, sum(r_["diff"] for r_ in rows[top:])))
    for what, f in (("compute", lambda k: not k.startswith("pass ")), ("passes", lambda k: k.startswith("pass "))):
        g = [r_ for r_ in rows if f(r_["key"])]
        out.append("%s: A %.3f, B %.3f; rows only A has %d (%.3f ms), only B %d (%.3f ms)" % (what, sum(r_["a"] for r_ in g), sum(r_["b"] for r_ in g), sum(r_["said"] == "only A" for r_ in g),
                   sum(r_["a"] for r_ in g if r_["said"] == "only A"), sum(r_["said"] == "only B" for r_ in g), sum(r_["b"] for r_ in g if r_["said"] == "only B")))
    return "\n".join(out)


def merged(blocks, what, key, text=("list",)):
    """Rows of one kind of table over the reports, each number a frame (weighted by the reports' frames)."""
    frames, out = sum(b["frames"] for b in blocks), collections.OrderedDict()
    for b in blocks:
        for r_ in b["table"][what]:
            o = out.setdefault(tuple(r_.get(k, "") for k in key), dict(r_, **{"_n": 0.0}))
            o["_n"] += b["frames"]
            for c, v in r_.items():
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    continue
                if c in key or c in text or str(v) == "nan":
                    continue
                o["=" + c] = o.get("=" + c, 0.0) + v * b["frames"]
    for o in out.values():
        for c in [c for c in o if c[0] == "="]:
            # a place in the frame, or a share, is a mean over the reports that have the row; ms and counts are over all of them
            o[c[1:]] = o.pop(c) / (o["_n"] if c.endswith(("first_ms", "last_ms", "_pct")) else frames)
    return list(out.values())


def show_table(blocks, names, notes, said, top):
    who = {}
    for b in blocks:
        who.update(b["table"]["who"])
    def named(text):
        def one(m):
            p_ = who.get(m[0].lower())
            return names.get(p_, p_) if p_ else m[0]
        return re.sub(r"0x[0-9a-fA-F]{5,}", one, text)
    def note(text):
        return next((n for pat, n in notes if pat.search(text)), "")
    out = list(said)
    rows = merged(blocks, "rows", ("row", "shape", "mixed", "list"))
    if not rows:
        raise Bad("no table")
    rows.sort(key=lambda r_: -r_["ms"])
    cols = [("ms", 8, 3), ("share_ms", 8, 3), ("alone_ms", 8, 3), ("wait_before_ms", 7, 3), ("idle_before_ms", 7, 3), ("first_ms", 7, 2), ("last_ms", 7, 2), ("count", 6, 1), ("calls", 7, 1),
            ("ran_nothing", 6, 1), ("one_group", 6, 1), ("barriers", 6, 1), ("same_args_pct", 6, 0)]
    cols = [c for c in cols if c[0] in rows[0]]
    short = dict(share_ms="share", alone_ms="alone", wait_before_ms="wait", idle_before_ms="idle", first_ms="first", last_ms="last", ran_nothing="empty", one_group="1group", barriers="barr", same_args_pct="same%")
    out.append(" ".join("%*s" % (w, short.get(c, c)) for c, w, _ in cols) + "  %-8s row" % "note")
    for r_ in rows[:top]:
        text = named(r_["row"]) + ("+%d" % (len(r_["list"].split()) - 1) if len(r_["list"].split()) > 1 else "") + (" (first of several)" if r_.get("mixed") == "1" or r_.get("mixed") == 1.0 else "")
        out.append(" ".join("%*s" % (w, "%.*f" % (d, r_[c]) if isinstance(r_.get(c), float) else "-") for c, w, d in cols) + "  %-8s %s" % (note(named(r_["row"] + " " + r_["list"])), text))
    if len(rows) > top:
        out.append("%8.3f ms in %d more rows (--top)" % (sum(r_["ms"] for r_ in rows[top:]), len(rows) - top))
    pairs = merged(blocks, "pairs", ("what", "row", "other"))
    for what, head in (("beside", "RUN BESIDE EACH OTHER"), ("then", "NO ROW RAN BETWEEN: the first ends, the second starts later")):
        g = sorted((p_ for p_ in pairs if p_["what"] == what), key=lambda p_: -p_["ms"])
        out.append("%s: %.3f ms a frame in %.1f places" % (head, sum(p_["ms"] for p_ in g), sum(p_["times"] for p_ in g)))
        out += ["%8.3f %7.1f  %s | %s" % (p_["ms"], p_["times"], named(p_["row"]), named(p_["other"])) for p_ in g[:max(5, top // 4)]]
    chains = sorted(merged(blocks, "chains", ("chain",)), key=lambda c: -c["span_ms"])
    if chains:
        out.append("CHAINS of small programs: %.3f ms a frame in %.1f\n%8s %8s %7s %6s %6s %6s %6s %6s %6s  %-8s starts with" % (sum(c["span_ms"] for c in chains), sum(c["times"] for c in chains),
                   "span", "wait", "first", "times", "rows", "progs", "1group", "empty", "barr", "note"))
        for c in chains[:max(5, top // 4)]:
            names_ = named(c["chain"] + " " + c["list"])
            out.append("%8.3f %8.3f %7.2f %6.1f %6.1f %6.0f %6.1f %6.1f %6.1f  %-8s %s" % (c["span_ms"], c["wait_ms"], c["first_ms"], c["times"], c["rows"], c["programs"], c["one_group"], c["ran_nothing"], c["barriers"], note(names_), named(c["chain"])))
            most = sorted((x.rsplit("=", 1) for x in c["list"].split() if "=" in x), key=lambda x: -float(x[1]))[:4]
            out.append("%17s most in the last report: %s" % ("", ", ".join("%s %.3f" % (named(k), float(v)) for k, v in most)))
    return "\n".join(out)


def two_columns(path, first, second):
    """{first: second} of a file with named columns, or of its first two."""
    with open(path, errors="replace") as f:
        rows = [ln.rstrip("\n").split("\t") for ln in f if ln.strip() and not ln.startswith("#")]
    if rows and any(c in rows[0] for c in first) and second in rows[0]:
        i, j = next(rows[0].index(c) for c in first if c in rows[0]), rows[0].index(second)
        rows = rows[1:]
    else:
        i, j = 0, 1
    return [(r_[i], r_[j]) for r_ in rows if len(r_) > max(i, j)]


def main2(cmd, argv):
    a = argparse.ArgumentParser(prog="runkit-passtimes " + cmd, description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    if cmd == "compare":
        a.add_argument("--a", nargs="+", required=True, metavar="LOG")
        a.add_argument("--b", nargs="+", required=True, metavar="LOG")
        a.add_argument("--no-account", action="append", default=[], choices=["a", "b"])
        a.add_argument("--re-a", action="append", default=[], metavar="KEY=RE")
        a.add_argument("--re-b", action="append", default=[], metavar="KEY=RE")
    else:
        a.add_argument("log")
        a.add_argument("--no-account", action="store_true")
        a.add_argument("--notes")
    a.add_argument("--tables", metavar="DIR")
    a.add_argument("--disturbed-ok", metavar="REASON")
    a.add_argument("--names", metavar="TSV", help="columns program (or hash) and name")
    a.add_argument("--blocks", default=":", metavar="A:B")
    a.add_argument("--rest", type=float, default=3.0, metavar="PCT")
    a.add_argument("--top", type=int, default=40)
    a.add_argument("--json", action="store_true")
    a.add_argument("--re", action="append", default=[], metavar="KEY=RE")
    o = a.parse_args(argv)
    m = re.fullmatch(r"(-?\d*):(-?\d*)", o.blocks)
    if not m:
        a.error("--blocks wants A:B")

    def patterns(*lists):
        p = dict(PATTERNS)
        for kv in sum(lists, []):
            k, eq, v = kv.partition("=")
            if not eq or k not in p:
                a.error("--re wants KEY=RE, KEY one of " + " ".join(sorted(p)))
            p[k] = v
        return p
    try:
        names = dict((k.lower(), v) for k, v in two_columns(o.names, ("program", "hash"), "name")) if o.names else {}
        if cmd == "compare":
            why = DI.unlike([DI.of(x) for x in o.a], [DI.of(x) for x in o.b], ("A", "B"))
            if why and not o.disturbed_ok:
                raise Refused(why)
            said0 = [why + "; shown because: " + o.disturbed_ok] if why else ["A and B: the timer changed %s in both" % (DI.text(DI.of(o.a[0])) or "nothing, or does not say")]
            A, na, sa = arm(o.a, patterns(o.re, o.re_a), m.groups(), o.rest, "a" in o.no_account, o.tables)
            B, nb, sb = arm(o.b, patterns(o.re, o.re_b), m.groups(), o.rest, "b" in o.no_account, o.tables)
            for n in (nb, na):
                names.update(n)
            rows, said = compare(A, B, names), said0 + ["A " + x for x in sa] + ["B " + x for x in sb]
            print(json.dumps(dict(accounts=said, rows=rows), indent=1) if o.json else show_compare(rows, said, o.top))
        else:
            said0 = undisturbed(o.log, o.disturbed_ok)
            blocks, n = reports(o.log, patterns(o.re), o.tables)
            blocks = pick([b for b in blocks if b["table"]], m.groups(), o.log)
            names.update(n)
            said = [said0, account(o.log, blocks, o.rest, o.no_account)]
            notes = [(rx(k, ()), v) for k, v in two_columns(o.notes, ("pattern",), "note")] if o.notes else []
            if o.json:
                print(json.dumps(dict(accounts=said, rows=merged(blocks, "rows", ("row", "shape", "mixed", "list")), pairs=merged(blocks, "pairs", ("what", "row", "other")), chains=merged(blocks, "chains", ("chain",))), indent=1))
            else:
                print(show_table(blocks, names, notes, said, o.top))
    except Refused as e:
        print("runkit-passtimes: REFUSED: %s" % e, file=sys.stderr)
        return 4
    except (OSError, Bad, KeyError, ValueError) as e:
        print("runkit-passtimes: %s: %s" % (type(e).__name__, e), file=sys.stderr)
        return 3
    return 0


def selftest2(ok):
    import contextlib, io, shutil, tempfile
    d = tempfile.mkdtemp(prefix="passtimes-", dir=os.environ.get("MPK_RUNKIT_TEST_DIR"))

    def log(name, aa=4.0, bb=2.0, lost=0, covered=9.9, acc=True, frames=True, extra=""):
        t = ['compute pipeline made handle=0x1000a shaders=[compute aa]', 'compute pipeline made handle=0x1000b shaders=[compute bb]',
             'first seen stage="compute" hash="aa" program=cull', extra]
        for i in range(1, 3):
            t.append("frame summary frame=%d fps=1" % (10 * i))
            t.append("timer: sampled frames 10" if frames else "timer: report")
            if acc:
                t.append("gpu times account (5 s): X: frames 10, ms a frame: rows 10.0 covered %.3f gpu_ms 10.000 rest 0.1 (1 %%); rows lost %d, buffers without a heap 0, rows that ran nothing 3" % (covered, lost))
            t += ["render passes by size (5 s): 64x64 20 passes 40 draws 30 ms; 8x8 10 passes 5 ms;"]
            t += ["  by pipeline 0x1000a: %.1f ms in 9 encoders (0 with other pipelines too), 30 dispatches" % (10 * aa)]
            t += ["  by pipeline 0x1000b: %.1f ms in 9 encoders (0 with other pipelines too), 10 dispatches" % (10 * bb)] if bb else []
        p = os.path.join(d, name)
        with open(p, "w") as f:
            f.write("\n".join(t) + "\n")
        return p

    def run(cmd, *argv):
        o, e = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(o), contextlib.redirect_stderr(e):
            rc = main2(cmd, list(argv))
        return rc, o.getvalue() + e.getvalue()
    try:
        a1, a2, b1, b2 = log("a1", 4.0), log("a2", 4.4), log("b1", 3.0, 1.9), log("b2", 3.2, 2.1)
        rc, t = run("compare", "--a", a1, a2, "--b", b1, b2, "--json")
        r_ = {x["key"]: x for x in json.loads(t)["rows"]} if rc == 0 else {}
        ok("compare: means, spread and counts of two arms", rc == 0 and abs(r_["aa"]["diff"] - 1.1) < 1e-9 and r_["aa"]["a_range"] == [4.0, 4.4] and r_["aa"]["said"] == "" and r_["aa"]["a_count"] == 3)
        ok("compare: a difference inside the spread is noise", rc == 0 and r_["bb"]["said"] == "noise" and r_["pass 64x64"]["a"] == 3.0)
        rc, t = run("compare", "--a", a1, "--b", log("b3", 3.0, 0))
        ok("compare: a program only one side runs is said, and one log is n=1", rc == 0 and "only A" in t and "n=1" in t and "cull" in t)
        for what, kw in (("a lost row", dict(lost=1)), ("a rest over the limit", dict(covered=9.5)), ("no account", dict(acc=False))):
            bad = log("bad", **kw)
            r1, r2 = run("compare", "--a", bad, "--b", b1), run("compare", "--a", a1, "--b", bad)
            ok("compare: %s is refused on both sides, without a table" % what, r1[0] == r2[0] == 4 and "REFUSED" in r1[1] and "cull" not in r1[1] + r2[1])
        rc, t = run("compare", "--a", a1, "--b", bad, "--no-account", "b")
        ok("compare: taken without an account, the table says so", rc == 0 and "ACCOUNT NOT SHOWN" in t)
        rc, t = run("compare", "--a", a1, "--b", log("b4", 3.0, frames=False), "--re-b", "frames=timer: report", "--blocks", "1:", "--json")
        ok("compare: frames from a running number", rc == 0 and abs({x["key"]: x for x in json.loads(t)["rows"]}["aa"]["b"] - 3.0) < 1e-9)

        def tables(lost=0, covered=5.9):
            with open(os.path.join(d, "x-times-1.tsv"), "w") as f:
                f.write("# account state=x frames=8 rows_ms=7 covered_ms=%s gpu_ms=6 lost=%d late=0\n" % (covered, lost))
                f.write("row\tkind\tsize\tcount\tcalls\tms\tshare_ms\twait_before_ms\tfirst_ms\tsame_args_pct\tmixed\tlist\n")
                f.write("compute:0x1000a\tcompute\t-\t2\t6\t4\t3\t0.1\t1.5\t100\t0\t0x1000a\nrender:64x64\trender\t64x64\t1\t1\t3\t2.9\t0\t2\t-\t0\t0x1000c\n")
            with open(os.path.join(d, "x-pairs-1.tsv"), "w") as f:
                f.write("what\trow\tother\ttimes\tms\nbeside\tcompute:0x1000a\trender:64x64\t1\t1.1\nthen\trender:64x64\tcompute:0x1000a\t1\t0.1\n")
            with open(os.path.join(d, "x-chains-1.tsv"), "w") as f:
                f.write("chain\ttimes\trows\tprograms\tcalls\tone_group\tran_nothing\tbarriers\tspan_ms\trun_ms\twait_ms\tfirst_ms\tunlisted\tlist\ncompute:0x1000a\t1\t9\t2\t9\t8\t1\t9\t0.5\t0.4\t0.1\t1.5\t0\t0x1000a=0.3 0x1000b=0.1\n")
        with open(os.path.join(d, "notes"), "w") as f:
            f.write("pattern\tnote\n^compute:cull\trow7\n")
        t1 = log("t1", extra="")
        with open(t1, "a") as f:
            f.write("gpu times table: x-times-1.tsv account\n")
        tables()
        rc, t = run("table", t1, "--notes", os.path.join(d, "notes"))
        ok("table: rows, pairs and chains with names and notes", rc == 0 and "compute:cull" in t and "row7" in t and "CHAINS" in t and "RUN BESIDE EACH OTHER: 1.100" in t and "NO ROW RAN BETWEEN" in t)
        rc, t = run("compare", "--a", t1, "--b", b1, "--json")
        ok("compare: a table stands for the log's rows", rc == 0 and {x["key"]: x for x in json.loads(t)["rows"]}["aa"]["a"] == 4.0)
        for what, kw in (("lost row", dict(lost=2)), ("rest over the limit", dict(covered=5.0))):
            tables(**kw)
            rc, t = run("table", t1)
            ok("table: a planted %s is refused" % what, rc == 4 and "cull" not in t)
    finally:
        shutil.rmtree(d)


def selftest():
    log = """pipeline made handle=0x10 shaders=[vertex 01, fragment aa]
pipeline made handle=0x11 shaders=[vertex 02, pixel aa]
pipeline made handle=0x20 shaders=[mesh 03, fragment bb]
program first seen stage="fragment" hash="aa" program=opaque_main
timer: sampled frames 99
timer: sampled frames 2
  pass row 640x360 colours 1 vertex 0.2000 fragment 1.8000 ms 2.0000 passes 2 unlisted 0 pipelines 2 0x10:4+0 0x11:2+1
  pass row 640x360 colours 1 vertex 0.1000 fragment 0.9000 ms 1.0000 passes 2 unlisted 0 pipelines 2 0x10:2+0 0x20:2+0
pipeline made handle=0x10 shaders=[vertex 01, fragment cc]
timer: sampled frames 2
  pass row 64x64 colours 1 vertex 0.0000 fragment 3.0000 ms 3.0000 passes 1 unlisted 0 pipelines 1 0x10:1+0
  pass row 64x64 colours 1 vertex 0.0000 fragment 0.4000 ms 0.4000 passes 1 unlisted 0 pipelines 1 0x99:1+0
  pass row 64x64 colours 1 vertex 0.0000 fragment 0.2000 ms 0.2000 passes 1 unlisted 0 pipelines 0
""".split("\n")
    res = [rx(RE_FRAMES, ()), rx(RE_ROW, ()), rx(RE_ITEM, ()), rx(RE_MADE, ()), rx(RE_NAME, ())]
    bad = []

    def ok(what, cond):
        print("%s %s" % ("ok  " if cond else "FAIL", what))
        if not cond:
            bad.append(what)

    blocks, names = read(log, *res)
    t = table(blocks[1:], names, [("solid", re.compile("opaque"))])
    p = {r["program"]: r for r in t["programs"]}
    near = lambda a, b: abs(a - b) < 1e-9
    ok("frames of the chosen blocks", t["frames"] == 4)
    ok("two pipelines of one program stand alone", near(p["aa"]["alone"], 0.5) and near(p["aa"]["draws"], 2.0) and near(p["aa"]["records"], 0.25))
    ok("a mixed pass is shared, not divided", near(p["aa"]["shared"], 0.25) and near(p["bb"]["shared"], 0.25) and near(p["bb"]["alone"], 0))
    ok("a handle used again has its new program", near(p["cc"]["alone"], 0.75))
    ok("a pipeline without a program is said", near(t["total"]["unnamed"], 0.1) and "no name 0x99" in p)
    ok("a pass that draws nothing is said", near(t["total"]["empty"], 0.05))
    ok("alone, shared and empty make the total", near(t["total"]["alone"] + t["total"]["shared"] + t["total"]["empty"], t["total"]["ms"]) and near(t["total"]["ms"], 1.65))
    ok("groups", near(t["groups"]["solid"]["alone"], 0.5) and t["groups"]["solid"]["programs"] == 1)
    for what, lines in (("no rows is refused", log[:6]), ("a row before the frames is refused", log[6:7])):
        try:
            b, n = read(lines, *res)
            table(b, n)
            ok(what, False)
        except Bad:
            ok(what, True)
    ok("the table prints", "opaque_main" in show(t, 40) and "more programs" in show(t, 1))
    selftest2(ok)
    return 1 if bad else 0


def main():
    if sys.argv[1:] == ["--selftest"]:
        return selftest()
    if sys.argv[1:2] and sys.argv[1] in ("compare", "table"):
        return main2(sys.argv[1], sys.argv[2:])
    a = argparse.ArgumentParser(prog="runkit-passtimes", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("log")
    a.add_argument("--blocks", default=":")
    a.add_argument("--top", type=int, default=40)
    a.add_argument("--group", action="append", default=[], metavar="NAME=REGEX")
    a.add_argument("--json", action="store_true")
    a.add_argument("--disturbed-ok", metavar="REASON")
    for k, v in (("frames", RE_FRAMES), ("row", RE_ROW), ("item", RE_ITEM), ("made", RE_MADE), ("name", RE_NAME)):
        a.add_argument("--re-" + k, default=v)
    o = a.parse_args()
    m = re.fullmatch(r"(-?\d*):(-?\d*)", o.blocks)
    if not m:
        a.error("--blocks wants A:B")
    groups = []
    for g in o.group:
        if "=" not in g:
            a.error("--group wants NAME=REGEX")
        k, pat = g.split("=", 1)
        groups.append((k, rx(pat, ())))
    res = [rx(o.re_frames, ["frames"]), rx(o.re_row, ["size", "vertex", "fragment", "ms", "passes", "list"]), rx(o.re_item, ["pipe", "draws", "records"]),
           rx(o.re_made, ["pipe", "program"]), rx(o.re_name, ["program", "name"])]
    try:
        about = undisturbed(o.log, o.disturbed_ok)
        with open(o.log, errors="replace") as f:
            blocks, names = read(f, *res)
        t = table(blocks[slice(*(int(x) if x else None for x in m.groups()))], names, groups)
    except Refused as e:
        print("runkit-passtimes: REFUSED: %s" % e, file=sys.stderr)
        return 4
    except (OSError, Bad) as e:
        print("runkit-passtimes: %s: %s" % (os.path.basename(o.log), e), file=sys.stderr)
        return 3
    print("runkit-passtimes: " + about, file=sys.stderr)
    print(json.dumps(t, indent=1) if o.json else show(t, o.top))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        os._exit(0)
