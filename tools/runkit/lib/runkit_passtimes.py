#!/usr/bin/env python3
"""runkit-passtimes: GPU time of render passes by program, from the rows a pass timer writes into a log.

  runkit-passtimes LOG [--blocks A:B] [--top N] [--group NAME=REGEX ...] [--json] [--re-frames RE] [--re-row RE]
                       [--re-item RE] [--re-made RE] [--re-name RE]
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
Exit 0; 2 usage; 3 when the log has no block with rows or the rows do not parse (nothing is reported then)."""
import argparse, collections, json, os, re, sys

RE_FRAMES = r"sampled frames (?P<frames>\d+)"
RE_ROW = (r"pass row (?P<size>\d+x\d+).*? vertex (?P<vertex>[\d.]+) fragment (?P<fragment>[\d.]+) ms (?P<ms>[\d.]+) "
          r"passes (?P<passes>\d+)(?P<list>.*)$")
RE_ITEM = r"(?P<pipe>0x[0-9a-fA-F]+):(?P<draws>\d+)\+(?P<records>\d+)"
RE_MADE = r"pipeline made handle=(?P<pipe>0x[0-9a-fA-F]+) shaders=\[.*?(?:fragment|pixel) (?P<program>[0-9a-fA-F]+)"
RE_NAME = r"stage=\"(?:fragment|pixel)\" hash=\"(?P<program>[0-9a-fA-F]+)\" program=(?P<name>\S+)"
ANSI = re.compile(r"\x1b\[[0-9;]*m")


class Bad(Exception):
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
    return 1 if bad else 0


def main():
    if sys.argv[1:] == ["--selftest"]:
        return selftest()
    a = argparse.ArgumentParser(prog="runkit-passtimes", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("log")
    a.add_argument("--blocks", default=":")
    a.add_argument("--top", type=int, default=40)
    a.add_argument("--group", action="append", default=[], metavar="NAME=REGEX")
    a.add_argument("--json", action="store_true")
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
        with open(o.log, errors="replace") as f:
            blocks, names = read(f, *res)
        t = table(blocks[slice(*(int(x) if x else None for x in m.groups()))], names, groups)
    except (OSError, Bad) as e:
        print("runkit-passtimes: %s: %s" % (os.path.basename(o.log), e), file=sys.stderr)
        return 3
    print(json.dumps(t, indent=1) if o.json else show(t, o.top))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        os._exit(0)
