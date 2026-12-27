"""framediff command line. `framediff --help` lists the commands."""
import argparse
import json
import os
import shutil
import subprocess
import sys

import statistics

from . import export as export_mod
from . import ranges as ranges_mod
from . import verdicts as verdicts_mod
from .run import Run, pass_keys
from .store import Store
import mpk_config
import mpk_exit

# numpy (needed for pictures only) is imported inside the commands that use it: `info`, `export` without signatures,
# `ranges`, `verdict`, `times`, `gate` and `--help` work without it. A missing numpy is exit 4.
from .consts import MATCH_K, MATCH_THRESH, VISIBLE


def grid_arg(s):
    r, c = s.lower().split("x")
    return int(r), int(c)


def images_of(path):
    """(name, (h, w, c) array) for an image file, a directory of images, or every target of a run."""
    from . import sanity as sanity_mod
    from .imgio import load_image

    if os.path.isfile(os.path.join(path, "framediff.json")):
        run = Run(path)
        for fr in run.frames:
            for p, k in pass_keys(fr):
                for t in p.targets:
                    yield "f%d/%s/%s" % (fr.number, k, t.name), t.pixels()
    else:
        for f in sanity_mod.image_files(path):
            yield os.path.relpath(f, path) if os.path.isdir(path) else f, load_image(f)


def cmd_info(a):
    run = Run(a.run)
    n_pass = sum(len(f.passes) for f in run.frames)
    print("producer=%s frames=%d passes=%d" % (run.header.get("producer"), len(run.frames), n_pass))
    for k, v in sorted(run.meta.items()):
        print("meta %s=%s" % (k, v))
    for fr in run.frames:
        for p, k in pass_keys(fr):
            ts = " ".join("%s:%s:%dx%d" % (t.name, t.format, t.width, t.height) for t in p.targets)
            ms = "%.3f" % p.gpu_ms if p.gpu_ms is not None else "-"
            print("f%d %s gpu_ms=%s targets=[%s] buffers=%d%s%s" % (fr.number, k, ms, ts, len(p.buffers), " program=" + p.program if p.program else "", " verdict=" + p.verdict if p.verdict else ""))
    return 0


def cmd_export(a):
    for k, v in export_mod.write(a.run, a.out, a.grid).items():
        print(k, v)
    return 0


def judged(changed, missing, compared):
    """1 = changed. 3 = nothing changed among what could be compared, but something is missing or nothing was there: that is not "the same"."""
    if changed:
        return 1
    if missing or not compared:
        print("framediff: NOT the same and not judged: %s" % ("%d missing from the second run" % missing if missing else "nothing to compare"), file=sys.stderr)
        return 3
    return 0


def cmd_compare(a):
    import numpy as np

    from .signature import distance

    ref, run = export_mod.rows(Run(a.ref), a.grid), export_mod.rows(Run(a.run), a.grid)
    (rs, rd, _), (cs, cd, _) = ref, run
    changed = missing = 0
    rows = []
    for k in sorted(rs):
        if k not in cs:
            if not a.json:
                print("MISSING %s" % k)
            rows.append({"key": k, "result": "missing"})
            missing += 1
            continue
        d = distance(np.array([int(x) for x in rs[k].split(",")]), np.array([int(x) for x in cs[k].split(",")]))
        if d is None or d > a.floor:
            if not a.json:
                print("CHANGED %s distance=%s floor=%g" % (k, d, a.floor))
            rows.append({"key": k, "result": "changed", "distance": d})
            changed += 1
            if a.sheets and d is not None:
                p, _, t = k.partition("/")
                _sheet(a.ref, a.run, k, os.path.join(a.sheets, k.replace("/", "_") + ".png"))
    for k in sorted(set(cs) - set(rs)):
        if not a.json:
            print("NEW %s" % k)
        rows.append({"key": k, "result": "new"})
    if a.json:
        print(json.dumps({"format": "framediff.compare", "version": 1, "targets": len(rs), "changed": changed, "missing": missing,
                          "new": len(set(cs) - set(rs)), "floor": a.floor, "rows": rows}))
        return judged(changed, missing, len(rs))
    print("targets=%d changed=%d missing=%d new=%d floor=%g (no noise model: use `judge` with repeated runs of the unchanged program)" % (len(rs), changed, missing, len(set(cs) - set(rs)), a.floor))
    return judged(changed, missing, len(rs))


def _find_target(run_dir, key):
    run = Run(run_dir)
    for fr in run.frames:
        for p, k in pass_keys(fr):
            for t in p.targets:
                if "f%d/%s/%s" % (fr.number, k, t.name) == key:
                    return t.pixels()
    raise KeyError("%s: no target %s" % (run_dir, key))


def _sheet(a_dir, b_dir, key, out):
    from .signature import contact_sheet

    return contact_sheet(_find_target(a_dir, key), _find_target(b_dir, key), out)


def cmd_heat(a):
    from .imgio import load_image
    from .signature import contact_sheet

    if os.path.isfile(a.a) and os.path.isfile(a.b):
        m = contact_sheet(load_image(a.a), load_image(a.b), a.out, a.gain)
    else:
        if not a.target:
            print("heat: for runs give --target f<frame>/<pass>/<target> (see `framediff info`)", file=sys.stderr)
            return 2
        m = contact_sheet(_find_target(a.a, a.target), _find_target(a.b, a.target), a.out, a.gain)
    print("wrote %s (largest per-pixel difference %.1f of 255)" % (a.out, m))
    return 0


def cmd_ranges(a):
    r = ranges_mod.compare(a.ref, a.run)
    if a.json:
        print(json.dumps({"format": "framediff.ranges", "version": 1, **r}))
        return judged(len(r["differing"]), len(r["missing"]), r["total"])
    for k in r["differing"]:
        print("DIFFERING", k)
    for k in r["missing"]:
        print("MISSING (not compared)", k)
    for k in r["new"]:
        print("NEW", k)
    print("ranges=%d differing=%d missing=%d new=%d" % (r["total"], len(r["differing"]), len(r["missing"]), len(r["new"])))
    return judged(len(r["differing"]), len(r["missing"]), r["total"])


def find_tool(flag, key, name):
    """A runkit tool: the flag, else `MPK_FRAMEDIFF_<KEY>` / `[framediff] <key>`, else PATH."""
    explicit = mpk_config.get("framediff", key, flag=flag)
    if explicit:  # a path that was asked for and is missing is an error, never a silent fall back to PATH
        return explicit if os.path.isfile(explicit) else None
    c = shutil.which(name)
    return c if c and os.path.isfile(c) else None


def launch(path):
    """How to start a tool found by find_tool: a Python file with this interpreter, anything else (an installed shim is a shell script) as it is."""
    with open(path, "rb") as f:
        head = f.readline()
    return [sys.executable, path] if b"python" in head or path.endswith(".py") else [path]


def find_runkit(arg):
    return find_tool(arg, "runkit_compare", "runkit-compare")


def cmd_judge(a):
    """Export every run, then let runkit-compare decide what is noise. The last run is the changed one."""
    rk = find_runkit(a.runkit)
    if not rk:
        print("judge: runkit-compare not found. Put it on PATH, set MPK_FRAMEDIFF_RUNKIT_COMPARE or pass --runkit. "
              "(`framediff export` writes the files it reads.)", file=sys.stderr)
        return mpk_exit.ENVIRONMENT
    if len(a.runs) < 3:
        print("judge: give at least OFF1 OFF2 ON (two runs of the unchanged program, then the changed one)", file=sys.stderr)
        return 2
    dirs = []
    for i, r in enumerate(a.runs):
        d = os.path.join(a.work, "%02d" % i)
        export_mod.write(r, d, a.grid)
        dirs.append(d)
    got = []
    if a.json:
        out = {"format": "framediff.judge", "version": 1, "runs": a.runs, "work": os.path.abspath(a.work)}
        for kind, extra in (("sig", ["--floor", str(a.floor)]), ("digest", [])):
            r = subprocess.run(launch(rk) + [kind, "--json"] + extra + dirs, stdout=subprocess.PIPE, universal_newlines=True)
            if r.returncode not in (0, 1, 3):
                return r.returncode
            out[kind] = json.loads(r.stdout)
        print(json.dumps(out))
        return together(out["sig"], out["digest"])
    for kind, extra in (("sig", ["--floor", str(a.floor)]), ("digest", [])):
        print("== runkit-compare %s" % kind)
        sys.stdout.flush()
        r = subprocess.call(launch(rk) + [kind] + extra + dirs)
        if r not in (0, 1, 3):
            return r
        got.append(json.loads(subprocess.run(launch(rk) + [kind, "--json"] + extra + dirs, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True).stdout))
    return together(*got)


def together(sig, digest):
    """One answer for pictures and buffers: a run without buffers is judged by its pictures, and the other way round."""
    return judged(len(sig["changed"]) + len(digest["differ"]), len(sig["missing"]) + len(digest["missing"]), sig["keys"] + digest["stable"])


def _parse_set(items, base):
    t = dict(base)
    for s in items or []:
        k, v = s.split("=", 1)
        if k not in t:
            raise SystemExit("unknown threshold %r; known: %s" % (k, ", ".join(sorted(t))))
        t[k] = type(base[k])(float(v)) if not isinstance(base[k], int) else int(float(v))
    return t


def cmd_sanity(a):
    from . import sanity as sanity_mod

    t = _parse_set(a.set, sanity_mod.DEFAULTS)
    bases = [dict(images_of(b)) for b in a.base or []]
    single = [next(iter(b.values())) if os.path.isfile(p) and b else None for p, b in zip(a.base or [], bases)]   # one picture: the base of every picture
    verdicts, out, without = [], [], []
    for path in a.paths:
        for name, img in images_of(path):
            b = [x for x in (o if o is not None else m.get(name) for o, m in zip(single, bases)) if x is not None] or None
            if bases and b is None:
                without.append(name)
            sheet = os.path.join(a.sheets, "diff-%s.png" % name.replace("/", "_").replace(os.sep, "_")) if a.sheets else None
            v, s = sanity_mod.check_image(img, b, t, sheet)
            verdicts.append(v)
            out.append(dict(name=name, verdict=v, **s))
            if not a.json:
                print("%s %s luma=%.1f/%.0f blk=%.0f%% wht=%.0f%% mag=%.2f%% flat=%.0f%%" % (name, v, s["mean"], s["med"], s["blk"] * 100, s["wht"] * 100, s["mag"] * 100, s["flat"] * 100))
    rv = sanity_mod.run_verdict(verdicts)
    if not verdicts:
        print("framediff: no picture in %s" % ", ".join(a.paths), file=sys.stderr)
        return 3
    if bases and len(without) == len(verdicts):          # a comparison that compared nothing must not pass
        print("framediff: no picture has a base of the same name (%s ...; the base has %s ...)" % (without[0], next(iter(bases[0]), "none")), file=sys.stderr)
        return 3
    if a.json:
        print(json.dumps(dict(run=rv, images=out, without_base=without), indent=1))
    else:
        for n in without:
            print("%s NO-BASE: checked by itself only" % n)
        print("RUN %s" % rv)
    return 0 if rv.startswith("OK") else 1


def cmd_match(a):
    from . import match as match_mod

    refs = match_mod.load_refs(a.refs)
    if not refs:
        print("match: no references under %s (expected <label>/*.png)" % a.refs, file=sys.stderr)
        return 2
    if a.calibrate:
        table, res = match_mod.calibrate(refs, a.k)
        print("references: %s" % {k: len(v) for k, v in refs.items()})
        for th, ok, n in table:
            print("threshold %.2f: leave-one-out correct %d/%d" % (th, ok, n))
        return 0
    for path in a.paths:
        for name, img in images_of(path):
            f = match_mod.feats(img)
            lab, d, best, sec, d2 = match_mod.classify(f, refs, a.threshold, a.k, veil_luma=a.veil_luma)
            print("%s\t%s\t%.3f\t%s\t%s\t%.3f\t%.1f" % (name, lab, d, best, sec, d2, f["luma"]))
    return 0


def pass_times(run_dir):
    """{pass key: median gpu_ms over the run's frames}: the description of one run's per-pass times (never a judgement)."""
    series = {}
    for fr in Run(run_dir).frames:
        for p, k in pass_keys(fr):
            if p.gpu_ms is not None:
                series.setdefault(k, []).append(p.gpu_ms)
    return {k: statistics.median(v) for k, v in series.items()}


def write_times(runs, out):
    """One `name<TAB>ms` TSV per run (a repeat) in `out`: the input of runkit-speed-gate. Returns the paths."""
    os.makedirs(out, exist_ok=True)
    paths = []
    for i, r in enumerate(runs):
        t = pass_times(r)
        if not t:
            raise ValueError("%s: no pass has a gpu_ms" % r)
        p = os.path.join(out, "%02d-%s.tsv" % (i, os.path.basename(os.path.normpath(r))))
        with open(p, "w") as f:
            f.write("# framediff.times 1\n")
            f.write("".join("%s\t%.6f\n" % kv for kv in sorted(t.items())))
        paths.append(p)
    return paths


def cmd_times(a):
    paths = write_times(a.runs, a.out)
    print("TIMES runs=%d out=%s" % (len(paths), a.out))
    return 0


def cmd_gate(a):
    """Export both sides with `times`, then run `runkit-speed-gate compare` as a process. Its output and exit code pass
    through; framediff holds no thresholds, spreads or medians of repeats."""
    sg = find_tool(a.speed_gate, "runkit_speed_gate", "runkit-speed-gate")
    if not sg:
        print("gate: runkit-speed-gate not found. Put it on PATH, set MPK_FRAMEDIFF_RUNKIT_SPEED_GATE or pass --speed-gate.", file=sys.stderr)
        return mpk_exit.ENVIRONMENT
    ref, cand = os.path.join(a.work, "ref"), os.path.join(a.work, "cand")
    for d in (ref, cand):                       # the tables of an earlier gate in this folder would be judged as repeats of this one
        for f in os.listdir(d) if os.path.isdir(d) else ():
            if f.endswith(".tsv"):
                os.remove(os.path.join(d, f))
    write_times(a.ref, ref)
    write_times(a.cand, cand)
    extra = [x for x in a.extra if x != "--"]
    sys.stdout.flush()
    return subprocess.call(launch(sg) + ["compare", "--ref", ref, "--cand", cand] + extra)


def cmd_verdict(a):
    if a.run:
        c = {}
        for _, p in Run(a.run).passes():
            if p.verdict:
                c[p.verdict] = c.get(p.verdict, 0) + 1
        print(" ".join("%s=%d" % kv for kv in sorted(c.items())) or "no verdicts recorded")
        return 1 if any(k.startswith("MISMATCH") for k in c) else 0
    with open(a.file) as f:
        rows = verdicts_mod.parse_rows(f)
    if not rows:
        print("framediff: no row `name<TAB>max_ulp[<TAB>exact]` in %s" % a.file, file=sys.stderr)
        return 3
    res = verdicts_mod.classify_rows(rows, a.temporal_re, a.approx_ulp)
    for n, u, v in res:
        print("%s\t%s\tmax_ulp=%g" % (n, v, u))
    s = verdicts_mod.summarize(res)
    print("SUMMARY " + " ".join("%s=%d" % kv for kv in sorted(s.items())))
    return 1 if any(k.startswith("MISMATCH") for k in s) else 0


def cmd_store(a):
    s = Store(a.root, a.chunk, a.codec)
    if a.op == "put":
        for p in a.args:
            print("%s  %s" % (s.put_file(p), p))
        print("chunks written=%d reused=%d bytes in=%d stored=%d" % tuple(s.stats[k] for k in ("chunks_written", "chunks_reused", "bytes_in", "bytes_stored")))
    elif a.op == "get":
        if len(a.args) != 2:
            print("store get BLOB-ID OUTFILE", file=sys.stderr)
            return 2
        with open(a.args[1], "wb") as fh:
            fh.write(s.get(a.args[0]))
    else:
        for bid, size, name in s.ls():
            print("%s %10d %s" % (bid, size, name or ""))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="framediff", description="Compare GPU output between runs.",
                                 epilog="exit codes: 0 same / within tolerance, 1 different, 2 usage, 3 unreadable run or unknown "
                                        "framediff.json version, 4 missing optional dependency (numpy) or runkit tool")
    ap.add_argument("--version", action="version", version="framediff 0.4.0")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = lambda p: p.add_argument("--grid", type=grid_arg, default=(8, 8), help="signature grid ROWSxCOLS (default 8x8)")

    p = sub.add_parser("info", help="list a run"); p.add_argument("run"); p.set_defaults(f=cmd_info)
    p = sub.add_parser("export", help="write signatures.tsv, digests.tsv, times.tsv for runkit-compare"); p.add_argument("run"); p.add_argument("out"); g(p); p.set_defaults(f=cmd_export)
    p = sub.add_parser("compare", help="signature distance of two runs against a floor (no noise model)"); p.add_argument("ref"); p.add_argument("run")
    p.add_argument("--floor", type=float, default=VISIBLE); p.add_argument("--sheets"); p.add_argument("--json", action="store_true"); g(p); p.set_defaults(f=cmd_compare)
    p = sub.add_parser("judge", help="export runs and let runkit-compare decide what is noise: OFF1 OFF2 [OFF3..] ON")
    p.add_argument("runs", nargs="+"); p.add_argument("--work", default="framediff-work"); p.add_argument("--floor", type=float, default=VISIBLE); p.add_argument("--runkit"); p.add_argument("--json", action="store_true"); g(p); p.set_defaults(f=cmd_judge)
    p = sub.add_parser("heat", help="contact sheet: A, B and a difference heatmap"); p.add_argument("a"); p.add_argument("b"); p.add_argument("out")
    p.add_argument("--target"); p.add_argument("--gain", type=float, default=4.0); p.set_defaults(f=cmd_heat)
    p = sub.add_parser("ranges", help="buffer range digests: differing, missing and new kept apart"); p.add_argument("ref"); p.add_argument("run"); p.add_argument("--json", action="store_true"); p.set_defaults(f=cmd_ranges)
    p = sub.add_parser("sanity", help="is this picture obviously broken (black, white, magenta, untextured, differs from base)")
    p.add_argument("paths", nargs="+"); p.add_argument("--sheets"); p.add_argument("--json", action="store_true")
    p.add_argument("--base", action="append", help="a run, folder or picture of the unchanged program; several: a place counts only when it differs more than they do among themselves")
    p.add_argument("--set", action="append", metavar="NAME=VALUE", help="override a threshold (see sanity.py)"); p.set_defaults(f=cmd_sanity)
    p = sub.add_parser("match", help="which labelled reference does this image look like")
    p.add_argument("paths", nargs="*"); p.add_argument("--refs", required=True); p.add_argument("--threshold", type=float, default=MATCH_THRESH)
    p.add_argument("--k", type=int, default=MATCH_K); p.add_argument("--veil-luma", type=float); p.add_argument("--calibrate", action="store_true"); p.set_defaults(f=cmd_match)
    p = sub.add_parser("times", help="write one name<TAB>ms TSV per run (median of each pass over its frames): the input of runkit-speed-gate")
    p.add_argument("runs", nargs="+"); p.add_argument("--out", required=True); p.set_defaults(f=cmd_times)
    p = sub.add_parser("gate", help="convenience: export `times` of both sides, then run runkit-speed-gate compare (arguments after -- go to it)")
    p.add_argument("--ref", nargs="+", required=True); p.add_argument("--cand", nargs="+", required=True)
    p.add_argument("--work", default="framediff-work"); p.add_argument("--speed-gate"); p.add_argument("extra", nargs=argparse.REMAINDER); p.set_defaults(f=cmd_gate)
    p = sub.add_parser("verdict", help="classify oracle results (MATCH / APPROX / MISMATCH)"); p.add_argument("file", nargs="?"); p.add_argument("--run")
    p.add_argument("--approx-ulp", type=float, default=2.0); p.add_argument("--temporal-re"); p.set_defaults(f=cmd_verdict)
    p = sub.add_parser("store", help="content-addressed store"); p.add_argument("op", choices=["put", "get", "ls"]); p.add_argument("args", nargs="*")
    p.add_argument("--root", required=True); p.add_argument("--chunk", type=int, default=64 * 1024); p.add_argument("--codec", default="zlib", choices=["none", "zlib"]); p.set_defaults(f=cmd_store)
    a = ap.parse_args(argv)
    try:
        return a.f(a)
    except ImportError as e:
        print("framediff: %s: this command needs numpy (pip install numpy)" % e, file=sys.stderr)
        return mpk_exit.ENVIRONMENT
    except (ValueError, KeyError, OSError) as e:
        print("framediff: %s" % e, file=sys.stderr)
        return mpk_exit.INPUT


if __name__ == "__main__":
    sys.exit(main())
