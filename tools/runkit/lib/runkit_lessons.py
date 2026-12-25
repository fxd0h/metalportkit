"""runkit lessons library (Dec 2026): small, generic checks distilled from porting work. Pure functions, no I/O except
the CLI front ends at the bottom. Each command has a thin script in bin/ (runkit-parity, runkit-windows, runkit-stackcheck,
runkit-liftgaps, runkit-trigger, runkit-verdict, runkit-fingerprint, runkit-gpusane). Docs: docs/runkit/lessons.md."""
import hashlib, os, re, statistics, sys, time

# ---------------------------------------------------------------- 1. config parity between two builds/hosts
def parse_effective(text, marker="EFFECTIVE"):
    """Last line containing MARKER -> dict of key=value tokens (None when there is no such line)."""
    last = None
    for ln in text.splitlines():
        if marker in ln.split()[:3] or ln.startswith(marker):
            last = ln
    if last is None:
        return None
    d = {}
    for tok in last.split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            d[k] = v
    # env=k=v,k=v style: split a nested comma list under "env"
    if "env" in d and "," in d["env"] and "=" in d["env"]:
        for kv in d.pop("env").split(","):
            if "=" in kv:
                k, v = kv.split("=", 1)
                d["env." + k] = v
    return d

def load_allow(text):
    """TSV key<TAB>reason. A row without a reason is an error: an allowed difference must say why."""
    allow = {}
    for n, ln in enumerate(text.splitlines(), 1):
        if not ln.strip() or ln.startswith("#"):
            continue
        parts = ln.split("\t", 1)
        if len(parts) < 2 or not parts[1].strip():
            raise ValueError("allowlist line %d: key %r has no reason" % (n, parts[0]))
        allow[parts[0].strip()] = parts[1].strip()
    return allow

def parity(a, b, allow=()):
    """Returns (diffs, allowed): diffs = [(key, a, b)] not in allow; allowed = [(key, a, b)] in allow."""
    diffs, allowed = [], []
    for k in sorted(set(a) | set(b)):
        if a.get(k) != b.get(k):
            (allowed if k in allow else diffs).append((k, a.get(k), b.get(k)))
    return diffs, allowed

def cmd_parity(argv):
    import argparse
    p = argparse.ArgumentParser(prog="runkit-parity", description="Compare the effective-config line of two logs. Exit 0 equal or allowed, 1 other differences, 2 a line is missing, 3 bad allowlist.")
    p.add_argument("a"); p.add_argument("b")
    p.add_argument("--marker", default="EFFECTIVE", help="word that starts the line each build logs at startup (default EFFECTIVE)")
    p.add_argument("--allow", help="TSV: key<TAB>reason")
    p.add_argument("--waive", metavar="REASON", help="accept the differences, logged with this reason (needs --waiver-log)")
    p.add_argument("--waiver-log")
    o = p.parse_args(argv)
    ta, tb = (open(x, errors="replace").read() for x in (o.a, o.b))
    ea, eb = parse_effective(ta, o.marker), parse_effective(tb, o.marker)
    if ea is None or eb is None:
        print("PARITY verdict=MISSING-LINE which=%s" % ",".join(n for n, e in (("a", ea), ("b", eb)) if e is None)); return 2
    try:
        allow = load_allow(open(o.allow).read()) if o.allow else {}
    except ValueError as e:
        print("PARITY verdict=BAD-ALLOWLIST %s" % e); return 3
    diffs, allowed = parity(ea, eb, allow)
    for k, x, y in diffs: print("DIFF %s a=%s b=%s" % (k, x, y))
    for k, x, y in allowed: print("ALLOWED %s a=%s b=%s reason=%s" % (k, x, y, allow[k]))
    if diffs and o.waive:
        if not o.waiver_log:
            print("PARITY verdict=FAIL a waiver needs --waiver-log"); return 1
        with open(o.waiver_log, "a") as f:
            f.write("%s\tWAIVER\t%s\t%s\t%s\n" % (time.strftime("%Y-%m-%dT%H:%M:%S"), o.waive, ",".join(k for k, _, _ in diffs), o.a + " vs " + o.b))
        print("PARITY verdict=WAIVED keys=%s" % ",".join(k for k, _, _ in diffs)); return 0
    print("PARITY verdict=%s diffs=%d allowed=%d" % ("FAIL" if diffs else "OK", len(diffs), len(allowed)))
    return 1 if diffs else 0

# ---------------------------------------------------------------- 5. window-boundary artefacts in per-window counters
def flag_windows(vals, tol=0.002, first_partial=True):
    """Per-window counts where an event straddles the window edge show up as a +d then -d pair (or -d then +d).
    Returns a list of (index, value, label): OK, PAIRED (boundary artefact, not a loss), START (stream start, partial
    first window) or REAL (unpaired deviation: investigate). expected = median; a pair cancels within tol*expected."""
    if not vals: return []
    exp = statistics.median(vals)
    lab = ["OK"] * len(vals)
    dev = [v - exp for v in vals]
    i = 0
    if first_partial and dev[0] < 0 and (len(vals) < 2 or abs(dev[0] + dev[1]) > tol * exp):
        lab[0] = "START"; i = 1
    while i < len(vals):
        if abs(dev[i]) > tol * exp and lab[i] == "OK":
            if i + 1 < len(vals) and dev[i] * dev[i + 1] < 0 and abs(dev[i] + dev[i + 1]) <= tol * exp:
                lab[i] = lab[i + 1] = "PAIRED"; i += 2; continue
            lab[i] = "REAL"
        i += 1
    return [(i, v, lab[i]) for i, v in enumerate(vals)]

def cmd_windows(argv):
    import argparse
    p = argparse.ArgumentParser(prog="runkit-windows", description="Read one number per line (or --col N of a TSV/whitespace table) = a per-window counter; label deviations OK/PAIRED/START/REAL. Exit 1 when any REAL.")
    p.add_argument("file", nargs="?", default="-"); p.add_argument("--col", type=int, default=0); p.add_argument("--tol", type=float, default=0.002)
    p.add_argument("--first-real", action="store_true", help="do not treat a short first window as stream start")
    o = p.parse_args(argv)
    vals = []
    for ln in (sys.stdin if o.file == "-" else open(o.file)):
        t = ln.split()
        if t:
            try: vals.append(float(t[o.col]))
            except (ValueError, IndexError): pass
    res = flag_windows(vals, o.tol, not o.first_real)
    for i, v, l in res:
        if l != "OK": print("%d\t%g\t%s" % (i, v, l))
    real = sum(1 for _, _, l in res if l == "REAL")
    print("WINDOWS n=%d real=%d paired=%d start=%d" % (len(vals), real, sum(1 for r in res if r[2] == "PAIRED"), sum(1 for r in res if r[2] == "START")))
    return 1 if real else 0

# ---------------------------------------------------------------- 3. guest-stack clobber class
def stack_violations(rows):
    """rows: (thread, new_entry_rsp, live_rsp or None). A host->guest call starting at or above the lowest live guest rsp of the
    same thread overwrites live frames (callee shadow space and stack args sit ABOVE its entry rsp)."""
    return [(t, n, l) for t, n, l in rows if l is not None and n >= l]

def cmd_stackcheck(argv):
    import argparse
    p = argparse.ArgumentParser(prog="runkit-stackcheck", description="Check host->guest call records: TSV thread<TAB>new_rsp<TAB>live_rsp (hex or dec; live_rsp empty or '-' when the thread has no guest frame). Exit 1 on any new_rsp >= live_rsp.")
    p.add_argument("file", nargs="?", default="-")
    o = p.parse_args(argv)
    rows = []
    for ln in (sys.stdin if o.file == "-" else open(o.file)):
        if not ln.strip() or ln.startswith("#"): continue
        t = ln.rstrip("\n").split("\t")
        live = None if len(t) < 3 or t[2].strip() in ("", "-") else int(t[2], 0)
        rows.append((t[0], int(t[1], 0), live))
    bad = stack_violations(rows)
    for t, n, l in bad: print("CLOBBER thread=%s new_rsp=%#x live_rsp=%#x over=%d" % (t, n, l, n - l))
    print("STACKCHECK calls=%d violations=%d" % (len(rows), len(bad)))
    return 1 if bad else 0

# ---------------------------------------------------------------- 4. lift coverage gap recorder
GAP_RE = r"unresolved [a-z ]*target (0x[0-9a-fA-F]+)"
def read_gaps(lines, regex=GAP_RE):
    """Collect (address, count, first_context). Accepts raw log lines (regex group 1) or recorder rows 'addr<TAB>count<TAB>ctx'."""
    rx = re.compile(regex); out = {}
    for ln in lines:
        ln = ln.rstrip("\n")
        if re.match(r"^0x[0-9a-fA-F]+\t", ln):
            a, c, *ctx = ln.split("\t"); a = int(a, 16); c = int(c) if c.isdigit() else 1; ctx = ctx[0] if ctx else ""
        else:
            m = rx.search(ln)
            if not m: continue
            a, c, ctx = int(m.group(1), 16), 1, ln[:120]
        n, f = out.get(a, (0, ctx)); out[a] = (n + c, f)
    return out

def cmd_liftgaps(argv):
    import argparse
    p = argparse.ArgumentParser(prog="runkit-liftgaps", description="Merge unresolved indirect targets from logs and recorder files into one sorted relift list: 0xADDR<TAB>count<TAB>first-context. A recorder (in the host) appends such rows to a file instead of dying; this tool feeds the next lift round.")
    p.add_argument("files", nargs="+"); p.add_argument("--regex", default=GAP_RE); p.add_argument("--out", help="write the list here (default stdout)")
    p.add_argument("--known", help="file with already-lifted addresses (one 0x.. per line) to drop")
    o = p.parse_args(argv)
    lines = []
    for f in o.files: lines += open(f, errors="replace").read().splitlines()
    g = read_gaps(lines, o.regex)
    if o.known:
        for ln in open(o.known):
            if ln.strip(): g.pop(int(ln.split()[0], 0), None)
    text = "".join("%#x\t%d\t%s\n" % (a, n, c) for a, (n, c) in sorted(g.items()))
    (open(o.out, "w") if o.out else sys.stdout).write(text)
    print("LIFTGAPS targets=%d" % len(g), file=sys.stderr)
    return 0

# ---------------------------------------------------------------- 6. scene-triggered capture across hosts
def trigger_frame(lines, event_re, after, frame_re=r"frame[ =:]+(\d+)"):
    """Absolute frame at which to capture = frame number current at the FIRST line matching event_re, plus `after`.
    Different hosts boot at different speeds: an absolute frame lands in different scenes; an event + N lands in the same one."""
    ev, fr = re.compile(event_re), re.compile(frame_re); cur = None
    for n, ln in enumerate(lines, 1):
        m = fr.search(ln)
        if m: cur = int(m.group(1))
        if ev.search(ln):
            return None if cur is None else (cur + after, n)
    return None

def cmd_trigger(argv):
    import argparse
    p = argparse.ArgumentParser(prog="runkit-trigger", description="Print the capture frame (event frame + N) for each log. Exit 1 when a log never shows the event.")
    p.add_argument("logs", nargs="+"); p.add_argument("--event", required=True); p.add_argument("--after", type=int, default=0)
    p.add_argument("--frame-re", default=r"frame[ =:]+(\d+)")
    o = p.parse_args(argv); rc = 0
    for f in o.logs:
        r = trigger_frame(open(f, errors="replace").read().splitlines(), o.event, o.after, o.frame_re)
        if r is None: print("TRIGGER %s none" % f); rc = 1
        else: print("TRIGGER %s frame=%d line=%d" % (f, r[0], r[1]))
    return rc

# ---------------------------------------------------------------- 7. black-screen over all planes; frame limiter label
def black_verdict(planes, expect, thr=0.001):
    """planes: {name: non-zero fraction}. BLACK only when every expected plane was measured and all are black.
    Fewer planes than expected = NA (a check that did not look at everything proves nothing)."""
    if len(planes) < expect: return "NA"
    return "BLACK" if all(v <= thr for v in planes.values()) else "LIT"

def limiter_label(cpu_ms, gpu_ms, interval_ms, host_cap_fps=None, title_cap_fps=None, tol=0.08):
    """What limits the frame rate: HOST-CAP (display/limiter of the host), TITLE-CAP (the program's own cap), GPU, CPU, or UNKNOWN.
    Caps are tested first: a frame at a cap with headroom on both sides is not limited by work."""
    busy = max(cpu_ms, gpu_ms)
    for cap, name in ((host_cap_fps, "HOST-CAP"), (title_cap_fps, "TITLE-CAP")):
        if cap and abs(interval_ms - 1000.0 / cap) <= tol * 1000.0 / cap and busy < 0.9 * interval_ms:
            return name
    if gpu_ms >= 0.9 * interval_ms and gpu_ms >= cpu_ms: return "GPU"
    if cpu_ms >= 0.9 * interval_ms: return "CPU"
    return "UNKNOWN"

def cmd_verdict(argv):
    import argparse
    if argv[:1] == ["work"]:
        import runkit_work
        return runkit_work.cmd_work(argv[1:])
    p = argparse.ArgumentParser(prog="runkit-verdict", description="work BEFORE AFTER: what a fix is worth from counted work (work -h) | black PLANE=FRAC.. --expect N | limiter --cpu-ms --gpu-ms --interval-ms [--host-cap FPS] [--title-cap FPS]")
    sub = p.add_subparsers(dest="c", required=True); sub.add_parser("work", help="what a fix is worth from counted work, before any timing")
    b = sub.add_parser("black"); b.add_argument("plane", nargs="+"); b.add_argument("--expect", type=int, required=True)
    l = sub.add_parser("limiter")
    for n in ("cpu-ms", "gpu-ms", "interval-ms"): l.add_argument("--" + n, type=float, required=True)
    l.add_argument("--host-cap", type=float); l.add_argument("--title-cap", type=float)
    o = p.parse_args(argv)
    if o.c == "black":
        v = black_verdict({k: float(x) for k, x in (s.split("=") for s in o.plane)}, o.expect)
        print("BLACK-CHECK verdict=%s planes=%d expect=%d" % (v, len(o.plane), o.expect)); return {"BLACK": 1, "LIT": 0, "NA": 3}[v]
    print("LIMITER label=%s" % limiter_label(o.cpu_ms, o.gpu_ms, o.interval_ms, o.host_cap, o.title_cap)); return 0

# ---------------------------------------------------------------- 8. cache fingerprint = only cache-affecting inputs, each with evidence
def load_manifest(text):
    """TSV input<TAB>kind(cache|noncache)<TAB>evidence. Every cache input needs evidence (where the reader is, what measured)."""
    rows = {}
    for n, ln in enumerate(text.splitlines(), 1):
        if not ln.strip() or ln.startswith("#"): continue
        t = ln.split("\t")
        if len(t) < 2 or t[1] not in ("cache", "noncache"): raise ValueError("manifest line %d: kind must be cache|noncache" % n)
        rows[t[0]] = (t[1], t[2].strip() if len(t) > 2 else "")
    return rows

def fp_check(rows):
    return [k for k, (kind, ev) in rows.items() if not ev]

def fp_key(rows, values):
    h = hashlib.sha256()
    for k in sorted(k for k, (kind, _) in rows.items() if kind == "cache"):
        h.update(("%s=%s\n" % (k, values.get(k, ""))).encode())
    return h.hexdigest()[:16]

def lock_key(text):
    """Key over a Cargo.lock-style lockfile ([[package]] blocks) with the workspace's OWN entries dropped entirely: a block without a
    `source` line is a path/workspace crate, and its version and dependency list are wiring, not translation input."""
    keep = []
    for blk in re.split(r"(?m)^\[\[package\]\]\s*$", text)[1:]:
        if re.search(r"(?m)^source\s*=", blk): keep.append(blk.strip())
    return hashlib.sha256("\n--\n".join(sorted(keep)).encode()).hexdigest()[:16], len(keep)

def cmd_fingerprint(argv):
    import argparse
    p = argparse.ArgumentParser(prog="runkit-fingerprint", description="check MANIFEST (every input has evidence) | key MANIFEST VALUES [--strict] (key over cache inputs only; --strict fails on values not in the manifest) | lockkey LOCKFILE | source PATH... (key over source files without comments and blank lines)")
    sub = p.add_subparsers(dest="c", required=True)
    c = sub.add_parser("check"); c.add_argument("manifest")
    lk = sub.add_parser("lockkey"); lk.add_argument("lockfile")
    sc = sub.add_parser("source", description="One key over the code of these files and folders: comments and blank lines do not move it, every string does. Prints KEY<TAB>files=N whole=N; whole = files of another language, or that could not be told apart, which count byte for byte.")
    sc.add_argument("paths", nargs="+"); sc.add_argument("--ext", help="only files that end so in folders: .rs,.metal"); sc.add_argument("--list", action="store_true", help="one line per file, to see which one moved the key")
    sc.add_argument("--drop-docs", action="store_true", help="Rust doc comments do not count either (sure only when no macro reads them)")
    k = sub.add_parser("key"); k.add_argument("manifest"); k.add_argument("values"); k.add_argument("--strict", action="store_true")
    o = p.parse_args(argv)
    if o.c == "source":
        import runkit_srckey
        return runkit_srckey.cmd(o)
    if o.c == "lockkey":
        key, n = lock_key(open(o.lockfile).read()); print("%s\texternal_packages=%d" % (key, n)); return 0
    try: rows = load_manifest(open(o.manifest).read())
    except ValueError as e: print("FINGERPRINT verdict=BAD-MANIFEST %s" % e); return 3
    if o.c == "check":
        bad = fp_check(rows)
        for b in bad: print("NO-EVIDENCE %s" % b)
        print("FINGERPRINT verdict=%s inputs=%d no_evidence=%d" % ("FAIL" if bad else "OK", len(rows), len(bad))); return 1 if bad else 0
    vals = dict(ln.rstrip("\n").split("=", 1) for ln in open(o.values) if "=" in ln)
    unk = sorted(set(vals) - set(rows))
    for u in unk: print("UNCLASSIFIED %s" % u)
    if unk and o.strict: print("FINGERPRINT verdict=FAIL unclassified=%d" % len(unk)); return 1
    print("KEY %s" % fp_key(rows, vals)); return 0

# ---------------------------------------------------------------- 2. runaway GPU guard + indirect-argument sanity
def cb_runaways(lines, max_s, regex=r"cb[= ](\S+)\s+(?:ms[= ])?(\d+(?:\.\d+)?)\s*ms"):
    rx = re.compile(regex)
    return [(m.group(1), float(m.group(2))) for ln in lines for m in [rx.search(ln)] if m and float(m.group(2)) > max_s * 1000]

def indirect_ok(x, y, z, max_dim=65535, max_total=1 << 28):
    """Dispatch arguments read from a GPU buffer: refuse zero-free garbage. A dimension over the device limit, or a total over
    max_total threadgroups, means the buffer was not written (uninitialised patterns such as 0xdeadbeef)."""
    if any(v > max_dim for v in (x, y, z)): return False
    return x * y * z <= max_total

def cmd_gpusane(argv):
    import argparse
    p = argparse.ArgumentParser(prog="runkit-gpusane", description="cb LOG --max-s N: list command buffers longer than N s | indirect X Y Z [--max-dim D --max-total T]: sanity of indirect dispatch arguments")
    sub = p.add_subparsers(dest="c", required=True)
    c = sub.add_parser("cb"); c.add_argument("log"); c.add_argument("--max-s", type=float, required=True); c.add_argument("--regex")
    i = sub.add_parser("indirect"); [i.add_argument(n, type=lambda s: int(s, 0)) for n in "xyz"]
    i.add_argument("--max-dim", type=int, default=65535); i.add_argument("--max-total", type=int, default=1 << 28)
    o = p.parse_args(argv)
    if o.c == "cb":
        bad = cb_runaways(open(o.log, errors="replace").read().splitlines(), o.max_s, *([o.regex] if o.regex else []))
        for n, ms in bad: print("RUNAWAY cb=%s ms=%g" % (n, ms))
        print("GPUSANE verdict=%s runaways=%d" % ("FAIL" if bad else "OK", len(bad))); return 1 if bad else 0
    ok = indirect_ok(o.x, o.y, o.z, o.max_dim, o.max_total)
    print("GPUSANE indirect verdict=%s" % ("OK" if ok else "GARBAGE")); return 0 if ok else 1

CMDS = {"parity": cmd_parity, "windows": cmd_windows, "stackcheck": cmd_stackcheck, "liftgaps": cmd_liftgaps,
        "trigger": cmd_trigger, "verdict": cmd_verdict, "fingerprint": cmd_fingerprint, "gpusane": cmd_gpusane}
