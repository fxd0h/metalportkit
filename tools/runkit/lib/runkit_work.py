"""runkit-verdict work: what a fix is worth from counted work and from where that work runs, before any timing.
Pure functions plus one command. No time is ever predicted: a count says "less work", only a clock says "faster".
Docs: docs/runkit/lessons.md section 27."""
import argparse, json, math, os, re, shlex, sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "lib"))
import mpk_config, mpk_exit  # noqa: E402

ACCEPT, POTENTIAL, TIME, NOLESS, REJECT, NODATA = "ACCEPT", "POTENTIAL", "TIME-DECIDES", "NO-LESS-WORK", "REJECT", "NOT-ENOUGH-DATA"
# Exit 1 = drop it: only an output that differs. A count alone never drops a change.
EXIT = {ACCEPT: mpk_exit.OK, REJECT: mpk_exit.NEGATIVE, POTENTIAL: 3, TIME: 3, NOLESS: 3, NODATA: 3}

# kind: (parent total, sort, names a producer may use after normalise()). Sorts: `op` = executed, so it is multiplied by loop
# counts and calls; `event` = the same, but not part of the instruction total; `state` = held per thread: never multiplied.
TOTAL, ALU = "instructions", "alu"
KINDS = {
    "alu_f32": (ALU, "op", "fp32 f32 float32 float"), "alu_f16": (ALU, "op", "fp16 f16 half float16"), "alu_f64": (ALU, "op", "fp64 f64 double"),
    "alu_i32": (ALU, "op", "int32 i32 int integer"), "alu_i16": (ALU, "op", "int16 i16"), "alu_i64": (ALU, "op", "int64 i64"),
    "vector": (TOTAL, "op", "vector|simd|neon"), "branch": (TOTAL, "op", "branch|branches"), "call": (TOTAL, "op", "call|calls"),
    "load": (TOTAL, "op", "load|loads"), "store": (TOTAL, "op", "store|stores"), "atomic": (TOTAL, "op", "atomic|atomics"),
    "load_device": (TOTAL, "op", "device load|device loads"), "load_constant": (TOTAL, "op", "constant load|constant loads"),
    "store_device": (TOTAL, "op", "device store|device stores"), "atomic_device": (TOTAL, "op", "device atomic|device atomics"),
    "texture_read": (TOTAL, "op", "texture read|texture reads|texture sample|texture samples"),
    "texture_write": (TOTAL, "op", "texture write|texture writes"),
    "group_load": (TOTAL, "op", "threadgroup load|group load"), "group_store": (TOTAL, "op", "threadgroup store|group store"),
    "group_atomic": (TOTAL, "op", "threadgroup atomic|group atomic"), "wait": (TOTAL, "op", "wait|waits"),
    "lock": (None, "event", "lock|locks"), "lock_shared": (None, "event", "shared lock|shared locks|lock shared"),
    "barrier": (None, "event", "barrier|barriers|fence|fences"), "syscall": (None, "event", "syscall|syscalls"),
    "sleep": (None, "event", "sleep|sleeps"), "wake": (None, "event", "wake|wakes"), "spin": (None, "event", "spin|spins"),
    "copy_bytes": (None, "event", "copy bytes|copied bytes|bytes copied"), "alloc": (None, "event", "alloc|allocs|allocations"),
    "dispatch": (None, "event", "dispatch|dispatches|draw|draws"),
    # Added by the register allocator. No parent: whether a producer's total holds them is not known, so they can also be in `not itemised`.
    "spill_store": (None, "op", "spill store|spill stores"), "spill_reload": (None, "op", "spill reload|spill reloads|reload|reloads"),
    "register_copy": (None, "op", "register copy|register copies"),
    # A second function that runs before the program (once per dispatch, not per thread) and that the instruction total leaves out.
    "constant_phase": (None, "event", "constant phase|preamble"),
    "registers": (None, "state", "register|registers|temporary register|temporary registers"),
    "registers_uniform": (None, "state", "uniform register|uniform registers"),
    "registers_preamble": (None, "state", "constant calculation temporary register"),
    "spill_bytes": (None, "state", "spill bytes|spilled bytes|spill"), "spill_invariant_bytes": (None, "state", "thread invariant spilled bytes"),
    "group_memory_bytes": (None, "state", "threadgroup memory|group memory|group memory bytes"), "stack_bytes": (None, "state", "stack bytes"),
}
NAMES = {TOTAL: TOTAL, "instruction": TOTAL, "total instructions": TOTAL, ALU: ALU}
for _k, (_p, _s, _n) in KINDS.items():
    NAMES.update({x: _k for x in (_n.split("|") if "|" in _n or _p != ALU else _n.split()) + [_k.replace("_", " ")]})
INSIDE = re.compile(r"smashable .*atomic$")                      # a split of a kind that is already counted
NOT_WORK = re.compile(r"\btimes?\b|\bin ns\b|cached|phase present|performance|\bname$")
SHARED = ("atomic", "atomic_device", "lock", "lock_shared", "syscall")
GPU = re.compile("device|constant|texture|group|registers|spill")
CONTEXT = {"calls", "calls_after", "threads", "share_ms", "source", "critical", "behind", "beside", "batch", "wait_before",
           "wait_after", "noise_pct", "least_pct", "fps"}


def normalise(name):
    return re.sub(r"( instructions?)? counts?$", "", re.sub(r"[\s_]+", " ", name.strip().strip('"').lower()))


def _number(s):
    v = float(s)
    if not math.isfinite(v):
        raise ValueError("not a finite number: %s" % s)
    return v


def origin(text):
    """What made the program that was counted: ("build" | "experiment", words) from a line `# produced-by: build:WHAT`, else None."""
    m = re.search(r"(?m)^#\s*produced-by:\s*(\S.*)$", text)
    return parse_origin(m[1]) if m else None


def parse_origin(s):
    kind, sep, what = s.partition(":")
    if kind.strip() not in ("build", "experiment") or not what.strip():
        raise ValueError("origin must be `build:BUILD AND SWITCH` or `experiment:WHAT MADE IT`, got %r" % s)
    return kind.strip(), what.strip()


def left_out(regions, given=()):
    """Phases of the program that the counts leave out: named by the producer (`# leaves-out: X`), or seen by their traces."""
    out = set(given)
    for d in regions.values():
        n = {normalise(k): v for k, v in d.items()}
        trace = n.get("constant calculation phase present", 0) or max(n.get(x, 0) for x in ("constant calculation temporary register", "registers preamble"))
        if trace > 0 and not {"constant phase", "preamble"} & set(n):
            out.add("constant phase")
    return out


def parse_counts(text, where="counts"):
    """{region: {name: value}} from JSON ({name: n} or {region: {name: n}}), a `"name" = n;` dump, or lines
    `[region<TAB>]name<TAB>n` / `name=n`. A line that is none of these is an error, except inside a dump."""
    out = {}

    def put(region, name, v):
        d = out.setdefault(region, {})
        if name in d:
            raise ValueError("%s: %r is given twice in region %r" % (where, name, region))
        d[name] = _number(v)
    if text.lstrip().startswith("{") and not re.search(r"=\s*\S+;", text):
        for k, v in json.loads(text).items():
            for n, x in (v.items() if isinstance(v, dict) else ((k, v),)):
                put(k if isinstance(v, dict) else "all", n, x)
    elif re.search(r"(?m)=\s*\S+;\s*$", text):
        for m in re.finditer(r'(?m)^\s*"?([^"=\n]+?)"?\s*=\s*"?(-?\d+(?:\.\d+)?)"?;\s*$', text):
            put("all", m.group(1), m.group(2))
    else:
        for n, ln in enumerate(text.splitlines(), 1):
            if not ln.strip() or ln.startswith("#"):
                continue
            f = ln.rstrip().split("\t") if "\t" in ln else ln.strip().rsplit("=", 1)
            try:
                put(f[0].strip() if len(f) == 3 else "all", f[-2].strip(), f[-1])
                if len(f) > 3:
                    raise ValueError
            except (ValueError, IndexError) as e:
                raise ValueError(str(e) if "twice" in str(e) else "%s line %d: want [region<TAB>]kind<TAB>number, got %r" % (where, n, ln[:80]))
    if not out:
        raise ValueError("%s: no counts in it" % where)
    return out


def sort_names(regions, alias):
    """Names -> kinds. Returns ({region: {kind: n}}, unknown names, ignored names)."""
    out, unknown, ignored = {}, set(), set()
    for r, d in regions.items():
        o = out.setdefault(r, {})
        for name, v in d.items():
            n = normalise(name)
            k = alias.get(name) or alias.get(n) or NAMES.get(n)
            if k is None and (INSIDE.search(n) or NOT_WORK.search(n)):
                ignored.add(name)
                continue
            if v < 0:                                             # producers write -1 for "not available"
                ignored.add(name)
                continue
            if k is None:
                k = "?" + name
                unknown.add(k)
            o[k] = o.get(k, 0) + v
    return out, unknown, ignored


def leaves(d):
    """One region of one side: totals replaced by what no listed kind explains. Returns (kinds, contradictions)."""
    o, bad = dict(d), []

    def rest(total, name, kids):
        left = d[total] - sum(d[k] for k in kids)
        if left < -1e-6 * max(1, d[total]):
            bad.append("the kinds of %s add up to more than its total (by %g)" % (total, -left))
        del o[total]
        o[name] = max(0.0, left)
    alu = [k for k in d if k in KINDS and KINDS[k][0] == ALU]
    kids = [k for k in d if k in KINDS and KINDS[k][0] == TOTAL] + ([ALU] if ALU in d else alu)
    if TOTAL in d and kids:
        rest(TOTAL, "?not itemised", kids)
    if ALU in d and alu:
        rest(ALU, "alu_other", alu)
    return o, bad


def sort_of(k):
    return KINDS[k][1] if k in KINDS else "op"


def known(k):
    return k in KINDS or k in (ALU, "alu_other")


def change(before, after, alias, loops, calls):
    """The table of changes. calls = (before, after) executions per frame, or None. Returns a dict with rows and problems."""
    (b, ub, ib), (a, ua, ia) = sort_names(before, alias), sort_names(after, alias)
    problems, one_side, no_total, only_total, rows = [], set(), False, False, {}
    noweight = sorted(r for r in set(b) | set(a) if r != "all" and r not in loops)
    for r in sorted(set(b) | set(a)):
        side = []
        for d in (b.get(r), a.get(r)):
            if d is None:                                         # a region that exists on one side only: zero work on the other
                side.append(None)
                continue
            no_total |= TOTAL not in d
            o, bad = leaves(d)
            only_total |= set(o) <= {TOTAL}
            problems += ["region %s: %s" % (r, x) for x in bad]
            side.append(o)
        if None not in side:
            raw = [set(d) for d in (b[r], a[r])]
            one_side |= {k for k in raw[0] ^ raw[1]}
        for k in set().union(*(x for x in side if x is not None)):
            row = rows.setdefault(k, [0.0, 0.0])
            for i, x in enumerate(side):
                v = (x or {}).get(k, 0.0)
                if sort_of(k) == "state":
                    row[i] = max(row[i], v)
                else:
                    row[i] += v * loops.get(r, (1, 1))[i] * (calls[i] if calls else 1)
    out = [{"kind": k.lstrip("?"), "known": known(k), "sort": sort_of(k) if known(k) else "unknown", "before": x, "after": y, "change": y - x,
            "pct": round(100 * (y - x) / x, 1) if x else None} for k, (x, y) in rows.items() if k != TOTAL]
    out.sort(key=lambda z: (-abs(z["change"]) / max(z["before"], z["after"], 1), z["kind"]))
    total = [sum(d.get(TOTAL, 0) * loops.get(r, (1, 1))[i] * (calls[i] if calls else 1) for r, d in s.items()) for i, s in enumerate((b, a))]
    return {"rows": out, "total": None if no_total else total, "only_total": only_total, "problems": problems,
            "one_side": sorted(k.lstrip("?") for k in one_side), "no_weight": noweight, "left_out": sorted(left_out(before) | left_out(after)), "ignored": sorted(ib | ia),
            "unknown": sorted(k[1:] for k in ub | ua)}


def judge(ch, equal, complete=None, made=None):
    """(verdict, reason, missing keys). The order matters: a wrong output ends it; bad input proves nothing; then the kinds."""
    moved = [r for r in ch["rows"] if abs(r["change"]) > 1e-9 * max(1, r["before"])]
    up, down = [r for r in moved if r["change"] > 0], [r for r in moved if r["change"] < 0]
    kup, kdown = [r for r in up if r["known"]], [r for r in down if r["known"]]
    if equal is False:
        return REJECT, "the output differs", []
    miss = [k for k in ("problems", "one_side", "no_weight", "only_total") if ch[k]]
    if miss:
        return NODATA, "the counts cannot be compared", miss
    hole = ([] if ch["total"] is not None or complete else ["total"]) + (["phases"] if ch["left_out"] else [])
    proof = [] if equal else ["output"]
    if up and (kdown or not kup or len(down) > len(kdown)):
        return TIME, "some kinds fall and others rise" if down else "only kinds the reader does not know rise", proof
    if up:
        return (NOLESS, "work only rises: the count does not support it; only a timing can", proof) if not hole else (NODATA, "work rises, but a fall can be hidden in what was not counted", hole)
    if not down:
        return NODATA, "no counted kind changes: these counts do not see what the fix changes", ["same"]
    if not kdown:
        return NODATA, "the only falls are in kinds the reader does not know", ["unknown"] + proof
    spill = [r for r in ch["rows"] if r["kind"] == "spill_bytes" and (r["before"] or r["after"])]
    if spill and "spill_reload" not in {r["kind"] for r in ch["rows"]}:
        hole.append("reloads")                                    # the bytes can fall while the reloads rise
    miss = hole + proof + ([] if made else ["origin"])
    if miss:
        return NODATA, "less work by the counts given", miss
    if made[0] != "build":
        return POTENTIAL, "less work, but in a program that an experiment made: no switch or build gives it yet", ["real"]
    return ACCEPT, "less work: some kinds fall, none rises, output equal", []


def read_compare(path):
    """runkit-compare digest --json -> (True / False / None, proof)."""
    with open(path) as f:
        c = json.load(f)
    s = "runkit-compare: %d of %d keys stable over %d baselines, %d differ, %d missing" % (
        c["stable"], c["keys"], c["baselines"], len(c["differ"]), len(c["missing"]))
    if c["differ"]:
        return False, s
    if c["noisy"]:
        s += ", %d noisy keys not judged" % c["noisy"]
    return (True if c["stable"] and not c["missing"] and not c["noisy_outside"] else None), s


def read_waste(path, link):
    """Where LINK (a thread role or a class) stands in the map written by `runkit-critpath waste --json`."""
    with open(path) as f:
        roots = json.load(f)
    seen = set()
    for r in roots:
        ends = {k: v for k, v in r["links"].items() if k.split(" <- ")[-1] == link or k == link}
        seen |= {x for k in r["links"] for x in k.split(" <- ")} | set(r["classes"])
        if ends:
            t = {q: sum(v.get(q, 0) for v in ends.values()) for q in ("run", "wake", "timer", "external")}
            return {"share_ms": t["run"], "critical": True, "source": "critpath waste, root %s of %.2f ms" % (r["role"], r["frame_ms"]),
                    "waits": "wake %.2f, timer %.2f, external %.2f ms a frame beside its run; locks on the chain %.2f" % (
                        t["wake"], t["timer"], t["external"], r["lock_overlay"])}, None
        if link in r["classes"]:
            return {"share_ms": r["classes"][link], "critical": True, "source": "critpath waste, class of root %s of %.2f ms" % (r["role"], r["frame_ms"])}, None
    return {}, "%s is not on the chain of %s (on it: %s)" % (link, os.path.basename(path), ", ".join(sorted(seen)))


def read_thread(path, name):
    """One thread of the table of `runkit-critpath threads`, its core levels added up."""
    with open(path) as f:
        L = [x.rstrip("\n").split("\t") for x in f if x.strip()]
    h = {n: i for i, n in enumerate(L[0])}
    g = [r for r in L[1:] if name in (r[h["name"]], r[h["tid"]])]
    if not g:
        raise ValueError("no thread %s in %s" % (name, path))
    s = lambda c: sum(float(r[h[c]]) for r in g)
    return {"cpu_ms_per_s": s("cpu_ms_per_s"), "Ginstr_per_s": s("Ginstr_per_s"), "IPC": s("Ginstr_per_s") / max(1e-9, s("Gcycles_per_s"))}


def place(c, ch, thread, note):
    """Lines on what the place does to the saving; and what is not known about it."""
    out, absent = [], []
    crit = c.get("critical")
    x = c.get("behind")
    if crit is True:
        out.append("on the critical path: less work here can shorten the frame, until another path is the longest")
    elif crit is False:
        out.append("off today's critical path: it does not show in the frame until %s is gone; that is no reason to drop it" % (x or "the path that is longer today"))
    else:
        absent.append("critical path: not given (runkit-critpath waste DIR --fps F --json waste.json, then --waste waste.json --link NAME)")
    if note:
        out.append(note)
    if c.get("beside"):
        b = c["beside"]
        out.append("runs beside %s: the saving may be hidden, and what they share (memory, cache, cores) is not in the counts" % (", ".join(b) if isinstance(b, list) else b))
    elif c.get("beside") == []:
        out.append("runs alone: nothing hides the saving")
    else:
        absent.append("what runs beside it: not given")
    if c.get("wait_after"):
        out.append("followed by a wait for %s: finishing earlier moves that wait, it does not shorten it" % c["wait_after"])
    if c.get("wait_before"):
        out.append("starts after a wait for %s: that wait is not touched by this change" % c["wait_before"])
    if c.get("waits"):
        out.append("waits: " + c["waits"])
    if c.get("batch"):
        out.append("batch of %g: the fixed cost of starting it is shared by the batch and is not in these counts" % c["batch"])
    n = c.get("threads")
    sh = [r for r in ch["rows"] if r["kind"] in SHARED and (r["before"] or r["after"])]
    if sh and n and n > 1:
        out.append("%d threads: %s cost more when threads meet on one of them; the count does not hold that factor" % (
            n, ", ".join("%s %+g" % (r["kind"], r["change"]) for r in sh)))
    elif sh and not n:
        absent.append("threads: not given, and %s can be contended (--threads N)" % ", ".join(r["kind"] for r in sh))
    if thread:
        s = "its thread: %.0f ms of CPU a second, IPC %.2f" % (thread["cpu_ms_per_s"], thread["IPC"])
        if ch["total"] and c.get("calls") and c.get("fps"):
            s += "; the change is %+.2f %% of its instructions" % (100 * (ch["total"][1] - ch["total"][0]) * c["fps"] / (thread["Ginstr_per_s"] * 1e9))
        out.append(s)
    return out, absent


def how_to_time(up, c, side):
    n = "n: time `before` 5 times first; n per arm = 16 x (spread / smallest change that matters) squared, at least 8"
    if c.get("noise_pct") and c.get("least_pct"):
        n = "n = %d per arm (noise %g %%, smallest change that matters %g %%)" % (
            max(8, math.ceil(16 * (c["noise_pct"] / c["least_pct"]) ** 2)), c["noise_pct"], c["least_pct"])
    if side == "gpu":
        s = "this program alone on captured inputs that enter its loops, before / before / after in turns: dcap-replay BUNDLE --lib BEFORE.metallib --lib AFTER.metallib --entry NAME --time --n N"
    else:
        s = "this call alone in a loop, %s, before / before / after in turns" % ("%d threads" % c["threads"] if c.get("threads") else "with as many threads as in the program")
    return {"rises": [r["kind"] for r in up], "run": s, "n": n}


def commands(ch, again, proof):
    return {
        "output": ("proof that the output is equal" + (" (%s)" % proof if proof else ""), "runkit-compare digest --json OFF1.tsv OFF2.tsv ON.tsv > equal.json; %s --compare equal.json" % again),
        "total": ("the total of instructions, to see hidden kinds", "add the line `instructions<TAB>N` to both files, or: %s --complete 'WHY THE LIST IS WHOLE'" % again),
        "no_weight": ("loop counts of region %s" % ", ".join(ch["no_weight"]), "%s %s" % (again, " ".join("--loops %s=N" % r for r in ch["no_weight"]))),
        "one_side": ("%s in both files" % ", ".join(ch["one_side"]), "count both sides with the same producer, then: %s" % again),
        "problems": ("counts that add up: %s" % "; ".join(ch["problems"]), "correct the totals or the overlapping kinds, then: %s" % again),
        "only_total": ("counts by kind (a total alone proves nothing)", "add a line per kind (`runkit-verdict work --kinds` lists them), then: %s" % again),
        "phases": ("the instructions of what the total leaves out: %s" % ", ".join(ch["left_out"]), "add the line `%s<TAB>N` to both files, then: %s" % ((ch["left_out"] or ["constant phase"])[0], again)),
        "reloads": ("spill reloads: the program spills, and the bytes can fall while the reloads rise", "add the lines `spill store<TAB>N` and `spill reload<TAB>N` to both files, then: %s" % again),
        "origin": ("what made the program of AFTER", "%s --from 'build:BUILD AND SWITCH' (or --from 'experiment:WHAT MADE IT')" % again),
        "real": ("the same counts from a build with its switch on", "count the programs of that build, then: %s, with --from 'build:BUILD AND SWITCH'" % again),
        "unknown": ("what the unknown kinds are", "%s %s" % (again, " ".join("--kind '%s=KIND'" % r["kind"] for r in ch["rows"] if not r["known"] and r["change"]))),
        "same": ("a count of what the fix is meant to cut", "add that kind to both files (`runkit-verdict work --kinds` lists them), then: %s" % again),
    }


def evaluate(before, after, again="runkit-verdict work BEFORE AFTER", equal=None, proof=None, context=None, loops=None, alias=None, complete=None, thread=None, note=None, made=None):
    c, loops = dict(context or {}), loops or {}
    calls = (c["calls"], c.get("calls_after", c["calls"])) if "calls" in c else None
    ch = change(before, after, alias or {}, loops, calls)
    verdict, why, miss = judge(ch, equal, complete, made)
    up = [r for r in ch["rows"] if r["change"] > 0]
    down = [r for r in ch["rows"] if r["change"] < 0]
    where, absent = place(c, ch, thread, note)
    if not calls:
        absent.insert(0, "executions per frame: not given, the counts are for one execution (--calls N or BEFORE:AFTER)")
    absent.append("one program only: a change to a compiler or an engine touches others too (give two folders)")
    static = not loops
    if static:
        absent.insert(0, "loop counts: not given, so an instruction in a loop counts once; the verdict holds if nothing moved into or out of a loop and no loop was unrolled")
    side = "gpu" if any(GPU.search(r["kind"]) for r in ch["rows"] if r["known"]) else "cpu"
    cmd = commands(ch, again, proof)
    res = {"verdict": verdict, "why": why, "basis": "static" if static else "weighted", "side": side,
           "output": {"equal": equal, "proof": proof}, "per": "frame" if calls else "execution", "total": ch["total"], "complete": complete,
           "kinds": ch["rows"], "unknown": ch["unknown"], "left_out": ch["left_out"], "origin": {"kind": made[0], "what": made[1]} if made else None, "ignored": ch["ignored"], "place": where, "not_given": absent,
           "missing": [{"what": cmd[m][0], "command": cmd[m][1]} for m in miss], "timing": how_to_time(up, c, side) if verdict in (TIME, NOLESS) else None,
           "upper_bound_ms": None}
    if c.get("share_ms") is not None:
        res["upper_bound_ms"] = {"ms": c["share_ms"], "shows_today": c.get("critical") is not False, "source": c.get("source") or "not named"}
    names = lambda rs: ",".join((r["kind"] if r["known"] else "UNKNOWN:" + r["kind"]).replace(" ", "_") for r in rs) or "none"
    res["line"] = "WORK verdict=%s basis=%s from=%s falls=%s rises=%s output=%s" % (
        verdict, res["basis"], made[0] if made else "not-named", names(down), names(up), {True: "equal", False: "differs", None: "not-proven"}[equal])
    return res


def page(r):
    L = [r["line"], "why: " + r["why"], "", "1. work per %s (counted%s)" % (r["per"], "" if r["basis"] == "weighted" else ", each instruction once")]
    g = lambda v: "%d" % v if v == int(v) else "%.4g" % v
    same = [k["kind"] for k in r["kinds"] if not k["change"] and k["known"]]
    for k in r["kinds"]:
        if k["change"] or not k["known"]:
            L.append("  %-24s %12s -> %-12s %+10s %8s%s%s" % (k["kind"], g(k["before"]), g(k["after"]), ("+" if k["change"] > 0 else "") + g(k["change"]),
                     "" if k["pct"] is None else "%+.1f %%" % k["pct"], "  UNKNOWN" if not k["known"] else "", "  per thread" if k["sort"] == "state" else ""))
    if same:
        L.append("  unchanged: " + ", ".join(same))
    if r["total"]:
        L.append("  total instructions %s -> %s (never judged by the total)" % tuple(map(g, r["total"])))
    if r["left_out"]:
        L.append("  NOT in these counts: " + ", ".join(r["left_out"]))
    L.append("  AFTER was made by: " + ("%(kind)s: %(what)s" % r["origin"] if r["origin"] else "not named"))
    if r["ignored"]:
        L.append("  left out, not work or counted inside another kind: %d names (in --json)" % len(r["ignored"]))
    L += ["", "2. the place"] + ["  " + x for x in r["place"]] + ["  " + x for x in r["not_given"]]
    L += ["", "3. next"]
    L += ["  missing: %s\n    %s" % (m["what"], m["command"]) for m in r["missing"]]
    if r["timing"]:
        L += ["  " + ("the count does not support it; only a timing can. Rises: %s" if r["verdict"] == NOLESS else "a timing decides whether the rise of %s costs more than the fall saves") % ", ".join(r["timing"]["rises"]), "    " + r["timing"]["run"], "    " + r["timing"]["n"]]
    if r["verdict"] == ACCEPT:
        L.append("  say \"less work, counted\", not \"faster\"; proof of equal output: %s" % r["output"]["proof"])
    elif r["verdict"] == REJECT:
        L.append("  " + (r["output"]["proof"] or ""))
    elif r["verdict"] == NOLESS and r["basis"] == "static":
        L.append("  if a loop was unrolled or code left a loop, --loops can change this verdict")
    u = r["upper_bound_ms"]
    L += ["", "4. upper bound: " + ("no measured share of the frame given, so no ms" if not u else "%.2f ms a frame if ALL of it went away (%s)%s; not a prediction" % (
        u["ms"], u["source"], "" if u["shows_today"] else ", 0 ms today because it is off the critical path"))]
    return "\n".join(L)


def read_weights(path):
    with open(path) as f:
        return {k: _number(v) for k, v in (ln.rstrip("\n").split("\t")[:2] for ln in f if ln.strip() and not ln.startswith("#"))}


def evaluate_set(res, lone, weights):
    """Many programs under one change: how many change, in how many some kind rises, each kind over the set, and which ones are clean."""
    stem = lambda n: n.rsplit(".", 1)[0]
    moved = {n: [k for k in r["kinds"] if k["change"]] for n, r in res.items()}
    changed = [n for n in res if moved[n]]
    rising = [n for n in changed if any(k["change"] > 0 for k in moved[n])]
    clean = [n for n in changed if n not in rising]
    w = lambda n: weights.get(stem(n), weights.get(n, 0)) if weights else 1
    kinds = {}
    for n, r in res.items():
        for k in r["kinds"]:
            x = kinds.setdefault(k["kind"], {"kind": k["kind"], "known": k["known"], "before": 0, "after": 0, "falls_in": 0, "rises_in": 0})
            x["before"] += k["before"] * w(n)
            x["after"] += k["after"] * w(n)
            x["falls_in"] += k["change"] < 0
            x["rises_in"] += k["change"] > 0
    rows = sorted((k for k in kinds.values() if k["falls_in"] or k["rises_in"]), key=lambda k: -abs(k["after"] - k["before"]) / max(k["before"], k["after"], 1e-9))
    for k in rows:
        k["pct"] = round(100 * (k["after"] - k["before"]) / k["before"], 2) if k["before"] else None
    each = {n: res[n]["verdict"] for n in changed}
    v = set(each.values())
    if lone:
        verdict, why = NODATA, "%d names are in one folder only" % len(lone)
    elif not changed:
        verdict, why = NODATA, "no program changes: the change does nothing here, or both folders hold the same programs"
    elif len(v) == 1:
        verdict, why = v.pop(), "every program that changes has this verdict"
    elif REJECT in v:
        verdict, why = REJECT, "the output of some programs differs"
    elif v & {TIME, NOLESS}:
        verdict, why = TIME, "some programs have kinds that rise: choose per program, or time those"
    else:
        verdict, why = NODATA, "not every changed program can be judged"
    missing = {}
    for n in changed:
        for m in res[n]["missing"]:
            missing.setdefault(m["what"], m["command"])
    if lone:
        missing = {"both sides of %s" % ", ".join(lone[:5]): "count the same programs into both folders, then run the same command again"}
    made = sorted({"%(kind)s: %(what)s" % r["origin"] if r["origin"] else "not named" for r in res.values()})
    sw = lambda ns: round(sum(w(n) for n in ns), 4)
    out = {"verdict": verdict, "why": why, "programs": len(res), "changed": len(changed), "clean": clean, "rising": rising, "verdicts": each, "origin": made,
           "kinds": rows, "left_out": sorted({x for r in res.values() for x in r["left_out"]}), "only_in_one": lone,
           "missing": [{"what": a, "command": b} for a, b in missing.items()],
           "weight": {"all": sw(res), "changed": sw(changed), "clean": sw(clean), "rising": sw(rising), "without": [n for n in res if stem(n) not in weights and n not in weights]} if weights else None}
    out["line"] = "WORK-SET verdict=%s programs=%d changed=%d clean=%d rising=%d from=%s" % (
        verdict, len(res), len(changed), len(clean), len(rising), ",".join(sorted({m.split(":")[0].replace(" ", "-") for m in made})))
    return out


def page_set(r):
    L = [r["line"], "why: " + r["why"], "AFTER was made by: " + "; ".join(r["origin"]), "",
         "each kind over the set (%s): rises in / falls in how many programs" % ("weighted" if r["weight"] else "plain sum")]
    for k in r["kinds"]:
        L.append("  %-24s %9s   up in %d, down in %d%s" % (k["kind"], "new" if k["pct"] is None else "%+.2f %%" % k["pct"], k["rises_in"], k["falls_in"], "" if k["known"] else "  UNKNOWN"))
    if r["left_out"]:
        L.append("  NOT in these counts: " + ", ".join(r["left_out"]))
    if r["weight"]:
        L.append("weight: all %(all)g, changed %(changed)g, clean %(clean)g, rising %(rising)g" % r["weight"] + ("; no weight for %d programs" % len(r["weight"]["without"]) if r["weight"]["without"] else ""))
    for t in ("clean", "rising"):
        L.append("%s: %s" % (t, ", ".join(r[t][:12]) + (" and %d more (--json)" % (len(r[t]) - 12) if len(r[t]) > 12 else "") or "none"))
    L.append("rising = at least one kind rises; whether that makes the program slower is what a timing says")
    L += ["missing: %s\n    %s" % (m["what"], m["command"]) for m in r["missing"]]
    return "\n".join(L)


def pair(s):
    a, _, b = s.partition(":")
    a = _number(a)
    b = _number(b) if b else a
    if a < 0 or b < 0:
        raise ValueError("a count cannot be negative: %s" % s)
    return a, b


HELP = """Say what a fix is worth from counted work, before any timing.

  runkit-verdict work BEFORE AFTER                              finds the kinds by itself
  runkit-verdict work BEFORE AFTER --equal 'PROOF' [--json]     with the proof that the output is equal
  runkit-verdict work BEFORE_DIR AFTER_DIR [--weights TSV]      a set: files paired by name; how many change, in how many a kind rises
  runkit-verdict work --kinds                                   the kinds and the names it knows

BEFORE, AFTER: counts of one program or one call, from any producer: lines `kind<TAB>number` or `region<TAB>kind<TAB>number`, `kind=number`,
a `"name" = number;` dump, or JSON. Include the total (`instructions`): what no kind explains is then shown as `not itemised`, UNKNOWN.
What made AFTER must be named (`# produced-by: build:...` in the file, or --from). Phases that the counts leave out are listed.
Verdict: ACCEPT (some kind falls, none rises, output equal, from a build) exit 0 | POTENTIAL (the same, from an experiment) exit 3 | REJECT (the output differs) exit 1 |
NO-LESS-WORK (work only rises: the count does not support it, only a timing can) exit 3 | TIME-DECIDES (kinds rise and fall) exit 3 | NOT-ENOUGH-DATA (names the missing input and the command) exit 3. Usage or bad file: exit 2.
A frame file is TOML: keys calls, calls_after, threads, fps, share_ms, source, critical (true/false), behind, beside (list; [] = alone),
batch, wait_before, wait_after, noise_pct, least_pct, and a table [loops] with region = N or "BEFORE:AFTER"."""


def cmd_work(argv):
    p = argparse.ArgumentParser(prog="runkit-verdict work", description=HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("before", nargs="?"); p.add_argument("after", nargs="?")
    p.add_argument("--json", action="store_true", help="the same content as one JSON object (key `line` = the one-line verdict)")
    e = p.add_mutually_exclusive_group()
    e.add_argument("--equal", metavar="PROOF", help="the output is equal, and how that was shown")
    e.add_argument("--differs", metavar="PROOF", help="the output differs, and how that was shown")
    e.add_argument("--compare", metavar="JSON", help="the output of `runkit-compare digest --json`")
    p.add_argument("--from", dest="made", metavar="KIND:WHAT", help="what made AFTER: build:BUILD AND SWITCH, or experiment:WHAT (at most POTENTIAL)")
    p.add_argument("--weights", metavar="TSV", help="a set only: name<TAB>weight, for example measured ms a frame")
    p.add_argument("--frame", metavar="TOML", help="where the work runs (optional)")
    p.add_argument("--loops", action="append", default=[], metavar="REGION=N[:M]", help="executions of a region per call, before[:after]")
    p.add_argument("--calls", metavar="N[:M]", help="calls per frame, before[:after]")
    p.add_argument("--threads", type=int); p.add_argument("--kind", action="append", default=[], metavar="NAME=KIND", help="what an unknown name is")
    p.add_argument("--complete", metavar="WHY", help="the list of kinds is whole although no total is given")
    p.add_argument("--waste", metavar="JSON", help="map of `runkit-critpath waste --json`"); p.add_argument("--link", metavar="NAME", help="thread role or class in that map")
    p.add_argument("--thread-counts", metavar="TSV", help="table of `runkit-critpath threads`, for the thread --link"); p.add_argument("--kinds", action="store_true")
    o = p.parse_args(argv)
    if o.kinds:
        for k, (par, s, n) in KINDS.items():
            print("%-22s %-6s %s" % (k, s, n if "|" in n or par != ALU else n.replace(" ", "|")))
        return 0
    if not o.after:
        p.error("needs BEFORE and AFTER")
    if (o.waste or o.thread_counts) and not o.link:
        p.error("--waste and --thread-counts need --link NAME")
    try:
        if os.path.isdir(o.before) != os.path.isdir(o.after):
            raise ValueError("give two files or two folders")
        flag = parse_origin(o.made) if o.made else None
        whole_set = os.path.isdir(o.before)
        if o.weights and not whole_set:
            raise ValueError("--weights is for a set (two folders)")
        pairs, lone = {}, []
        if whole_set:
            n = [{x for x in os.listdir(d) if not x.startswith(".") and os.path.isfile(os.path.join(d, x))} for d in (o.before, o.after)]
            lone = sorted(n[0] ^ n[1])
            if not n[0] & n[1]:
                raise ValueError("no file name is in both folders")
            names = {x: (os.path.join(o.before, x), os.path.join(o.after, x)) for x in sorted(n[0] & n[1])}
        else:
            names = {o.after: (o.before, o.after)}
        for x, fs in names.items():
            t, made = [], None
            for f in fs:
                with open(f, errors="replace") as h:
                    t.append(h.read())
            made = origin(t[1])
            if flag and made and flag[0] != made[0]:
                raise ValueError("%s says it was made by %s, --from says %s" % (fs[1], made[0], flag[0]))
            pairs[x] = (parse_counts(t[0], fs[0]), parse_counts(t[1], fs[1]), flag or made)
        ctx, loops, thread, note = {}, {}, None, None
        if o.waste:
            ctx, note = read_waste(o.waste, o.link)
        if o.frame:
            if not os.path.isfile(o.frame):
                raise ValueError("no frame file %s" % o.frame)
            t = dict(mpk_config.parse_file(o.frame))
            loops = {r: pair(str(v)) for r, v in t.pop("loops", {}).items()}
            if set(t) - CONTEXT:
                raise ValueError("%s: unknown key %s (known: %s)" % (o.frame, ", ".join(sorted(set(t) - CONTEXT)), ", ".join(sorted(CONTEXT))))
            for k in ("calls", "calls_after", "threads", "share_ms", "batch", "noise_pct", "least_pct", "fps"):
                if k in t and (isinstance(t[k], bool) or not isinstance(t[k], (int, float)) or t[k] < 0):
                    raise ValueError("%s: %s must be a number, 0 or more" % (o.frame, k))
            if not isinstance(t.get("critical", True), bool):
                raise ValueError("%s: critical must be true or false; leave it out when not known" % o.frame)
            ctx.update(t)
        for s in o.loops:
            r, sep, n = s.rpartition("=")
            if not sep:
                raise ValueError("--loops wants REGION=N, got %s" % s)
            loops[r] = pair(n)
        stray = set(loops) - {r for x in pairs.values() for d in x[:2] for r in d}
        if stray:
            raise ValueError("loop count for a region that is in neither file: %s" % ", ".join(sorted(stray)))
        if o.calls:
            ctx["calls"], ctx["calls_after"] = pair(o.calls)
        if o.threads:
            ctx["threads"] = o.threads
        alias = {}
        for s in o.kind:
            n, _, k = s.rpartition("=")
            if k not in KINDS or not n:
                raise ValueError("--kind %s: %s is not a kind (runkit-verdict work --kinds)" % (s, k))
            alias[n] = k
        if o.thread_counts:
            thread = read_thread(o.thread_counts, o.link)
        equal, proof = (True, o.equal) if o.equal else (False, o.differs) if o.differs else read_compare(o.compare) if o.compare else (None, None)
        again = "runkit-verdict work " + shlex.join(x for x in argv if x != "--json")
        one = lambda x: evaluate(x[0], x[1], again=again, equal=equal, proof=proof, context=ctx, loops=loops, alias=alias, complete=o.complete, thread=thread, note=note, made=x[2])
        if whole_set:
            r = evaluate_set({n: one(x) for n, x in pairs.items()}, lone, read_weights(o.weights) if o.weights else None)
        else:
            r = one(next(iter(pairs.values())))
    except Exception as x:                                        # a crash would exit 1, which means "drop it"
        sys.stderr.write("runkit-verdict work: %s\n" % (x if not isinstance(x, KeyError) else "a field is missing in an input file: %s" % x))
        return mpk_exit.USAGE
    print(json.dumps(r, indent=1) if o.json else page_set(r) if whole_set else page(r))
    return EXIT[r["verdict"]]
