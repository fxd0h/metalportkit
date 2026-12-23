"""The parts of runkit-critpath that work from counts instead of a System Trace:

  threads ... --out DIR   per thread role: instructions, cycles, CPU ms, IPC, GHz per frame (or second) from the kernel's
                          own counts, and the cycles split into the classes of the `waste` config by Time Profiler
  profwin                 the difference of two copies of one raw LLVM profile: the counts of a window of the run

The split must come from Time Profiler, where the kernel takes the samples while the program runs. macOS `sample` stops the
program at every look; on a test program with a known answer it gave one class 9 to 43 points too much.
"""
import collections, contextlib, io, os, re, shutil, struct, subprocess, sys, time

import mpk_exit

SPLIT_XPATH = '/trace-toc/run[@number="1"]/data/table[@schema="time-profile"]'


def frame_of(log, rx):
    """The last frame number in the tail of `log`, or None."""
    try:
        with open(log, "rb") as f:
            f.seek(max(0, os.path.getsize(log) - 200000))
            found = rx.findall(f.read())
    except OSError:
        return None
    return int(found[-1]) if found else None


def sample_stacks(pid, seconds, out, cfg, cp):
    """-> {tid: [class counts, role]} from a Time Profiler recording of the running process, or None with a line why."""
    cmd = os.environ.get("MPK_RUNKIT_XCTRACE_CMD", "xcrun xctrace").split()
    tag = "split-%d-%d" % (pid, int(time.time()))
    trace, xml = os.path.join(out, tag + ".trace"), os.path.join(out, tag + ".xml")
    r = subprocess.run(cmd + ["record", "--template", "Time Profiler", "--attach", str(pid), "--time-limit",
                              "%ds" % seconds, "--output", trace, "--no-prompt"],
                       capture_output=True, text=True, env=dict(os.environ, TMPDIR=os.path.abspath(out)))
    if not os.path.exists(trace):               # xctrace can return non-zero and still have recorded
        sys.stderr.write("runkit-critpath: no split, xctrace record rc=%d: %s\n" % (r.returncode, r.stderr[-200:]))
        return None
    with open(xml, "wb") as f:
        rc = subprocess.run(cmd + ["export", "--input", trace, "--xpath", SPLIT_XPATH], stdout=f).returncode
    seen, votes = collections.defaultdict(collections.Counter), collections.defaultdict(collections.Counter)
    try:
        for row in cp.rows(xml, cfg.rename) if rc == 0 else ():
            m = cp.TID.search(row.get("thread", ""))
            if not m:
                continue
            tid, bt = int(m.group(1), 16), row.get("stack") or row.get("backtrace") or ()
            seen[tid][cfg.classify(bt)[0]] += 1
            names = {q[0] for q in bt}
            for role, fs in cfg.roles.items():
                if not names.isdisjoint(fs):
                    votes[tid][role] += 1
    except cp.BadInput as e:
        sys.stderr.write("runkit-critpath: no split: %s\n" % e)
        return None
    if not seen:
        sys.stderr.write("runkit-critpath: no split: no samples of pid %d (export rc=%d)\n" % (pid, rc))
        return None
    return {t: (c, votes[t].most_common(1)[0][0] if votes[t] else "") for t, c in seen.items()}


def where(pid, secs, lib, cfg, cp, every=None, split=0, out=None, frame_log=None, frame_re=r"\bframe=(\d+)"):
    """The counted window and its table -> exit code. `cp` is runkit_critpath (the table reader and the thread counts)."""
    tb = cp.timebase(lib)
    every = every or secs
    rounds = max(1, int(round(secs / every)))
    rx = re.compile(frame_re.encode())
    if out:
        os.makedirs(out, exist_ok=True)

    def read():                                 # {tid: (name, [instructions, cycles, cpu ticks, nJ] over all levels)}
        return {t: (name, [sum(l[k] for l in levels) for k in range(4)]) for t, (name, levels) in cp.thread_counts(pid, lib).items()}

    a = read()
    if not a:
        sys.stderr.write("runkit-critpath: no counts for pid %d (gone, not yours, or a machine without counters)\n" % pid)
        return mpk_exit.ENVIRONMENT
    total, names = collections.defaultdict(lambda: [0, 0, 0, 0]), {}
    series = open(os.path.join(out, "series.tsv"), "w") if out else None
    if series:
        series.write("t\tframe\ttid\tname\tMinstr\tMcycles\tcpu_ms\tIPC\tGHz\n")
    t0 = last_t = time.monotonic()
    f0 = last_f = frame_of(frame_log, rx) if frame_log else None
    for i in range(rounds):
        time.sleep(every)
        b = read()
        if not b:
            break                               # it ended: the window is what was read before
        fr, last_t = frame_of(frame_log, rx) if frame_log else None, time.monotonic()
        last_f = fr
        for t, (name, y) in b.items():
            d = [q - p for p, q in zip(a.get(t, ("", [0] * 4))[1], y)]
            ms = d[2] * tb / 1e6
            if ms < 0.1 or not d[1]:
                continue
            names[t] = name
            for k in range(4):
                total[t][k] += d[k]
            if series:
                series.write("%.1f\t%s\t0x%x\t%s\t%.1f\t%.1f\t%.1f\t%.2f\t%.2f\n" % (
                    last_t - t0, "" if fr is None else fr, t, name, d[0] / 1e6, d[1] / 1e6, ms, d[0] / d[1], d[1] / ms / 1e6))
        a = b
    if series:
        series.close()
    if not total:
        raise cp.BadInput("no counts of a running thread for pid %d (gone or idle)" % pid)
    wall = last_t - t0
    frames = last_f - f0 if f0 is not None and last_f is not None and last_f > f0 else None
    per, unit = frames or wall, "frame" if frames else "s"
    stacks = sample_stacks(pid, split, out, cfg, cp) if split else {}
    failed = stacks is None
    stacks = stacks or {}
    classes = list(cfg.classes) + [c for c in (cfg.other, "unassigned") if c not in cfg.classes] if split else []
    roles, by_class = collections.defaultdict(lambda: [0, 0, 0, 0, 0]), collections.defaultdict(collections.Counter)
    for t, v in total.items():
        seen, role = stacks.get(t, ({}, ""))
        role = role or names.get(t) or "no role"
        g = roles[role]
        g[0] += 1
        for k in range(4):
            g[k + 1] += v[k]
        n = sum(seen.values())
        for c, hits in seen.items():
            by_class[role][c] += v[1] * hits / n
        if split and not n:
            by_class[role]["not sampled"] += v[1]
    if split:
        used = [c for c in classes if any(k[c] for k in by_class.values())]
        classes = [c for c in classes if c in cfg.classes or c in used] + ["not sampled"]
    lines = ["# per %s; window %.1f s, frames %s%s" % (unit, wall, "-" if frames is None else frames,
                                                     "; class columns are Mcycles by %d s of Time Profiler" % split if split else ""),
             "\t".join(["role", "threads", "cpu_ms", "Minstr", "Mcycles", "IPC", "GHz", "mJ"] + classes)]

    def line(name, g, k):
        n, ins, cyc, ticks, nj = g
        ms = ticks * tb / 1e6
        return "\t".join([name, str(n), "%.2f" % (ms / per), "%.2f" % (ins / 1e6 / per), "%.2f" % (cyc / 1e6 / per),
                          "%.2f" % (ins / cyc), "%.2f" % (cyc / ms / 1e6 if ms else 0), "%.2f" % (nj / 1e6 / per)]
                         + ["%.2f" % (k[c] / 1e6 / per) for c in classes])

    ordered = sorted(roles.items(), key=lambda x: -x[1][2])
    lines += [line(r, g, by_class[r]) for r, g in ordered]
    total_k = collections.Counter()
    for k in by_class.values():
        total_k.update(k)
    lines.append(line("ALL", [sum(g[i] for g in roles.values()) for i in range(5)], total_k))
    text = "\n".join(lines) + "\n"
    if out:
        with open(os.path.join(out, "where.tsv"), "w") as f:
            f.write(text)
    sys.stdout.write(text)
    return mpk_exit.INPUT if failed else mpk_exit.OK


RAW_MAGIC = 0xff6c70726f667281               # a raw LLVM profile of a 64-bit program
HEADER_WORDS = {8: 14, 9: 14, 10: 16}


def profwin(start, end, out):
    """Write `out` = END with every counter END - START. With %c in LLVM_PROFILE_FILE the file is a live map of the counters,
    so two copies of it taken while the program runs bound a window. Build with -fprofile-update=atomic: plain counters lose
    counts between threads (12 % were left in the worst case measured with 12 threads on two functions). -> exit code"""
    def bad(why):
        sys.stderr.write("runkit-critpath: profwin: %s\n" % why)
        return mpk_exit.INPUT
    try:
        with open(start, "rb") as f:
            a = bytearray(f.read())
        with open(end, "rb") as f:
            b = bytearray(f.read())
    except OSError as e:
        return bad(str(e))
    if len(a) != len(b) or len(b) < 128:
        return bad("the files are not two copies of one profile (sizes %d and %d)" % (len(a), len(b)))
    magic, ver, binids, ndata, pad0, ncnt = struct.unpack_from("<6Q", b)
    ver &= 0xffffffffffffff
    if magic != RAW_MAGIC or ver not in HEADER_WORDS:
        return bad("not a raw profile of a version known here (8, 9, 10)")
    off = HEADER_WORDS[ver] * 8 + binids + ndata * 64 + pad0
    if off + 8 * ncnt > len(b):
        return bad("the layout does not fit the file")
    if a[:off] != b[:off]:
        return bad("headers differ: two different programs or runs")
    x, y = struct.unpack_from("<%dQ" % ncnt, a, off), struct.unpack_from("<%dQ" % ncnt, b, off)
    window = [max(0, q - p) for p, q in zip(x, y)]
    down = sum(q < p for p, q in zip(x, y))
    struct.pack_into("<%dQ" % ncnt, b, off, *window)
    with open(out, "wb") as f:
        f.write(b)
    print("PROFWIN version=%d counters=%d sum=%d went_down=%d" % (ver, ncnt, sum(window), down))
    return bad("some counters went down: not the same run") if down else mpk_exit.OK


# ---- selftest -----------------------------------------------------------------------------------------------------

def selftest(t, cp):
    """The split against stand-ins (xctrace, the kernel's counts) with a known answer, and profwin on made profiles."""
    def frame(i, name, binary):
        return '<frame id="f%d" name="%s"><binary id="b%d" name="%s" path="/x/%s"/></frame>' % (i, name, i, binary, binary)
    def row(tid, *frames):
        return '<row><thread fmt="w (0x%x) (p, pid: 1)"/><backtrace>%s</backtrace></row>' % (
            tid, "".join(frame(*f) for f in frames))
    worker = (9, "app_worker", "app")
    rows = (row(0x11, (1, "app_step", "app"), worker) * 1 + row(0x11, (1, "app_step", "app"), worker) * 2
            + row(0x11, (2, "app_wait", "app"), worker) + row(0x22, (3, "helper", "libhelp")))
    with open(os.path.join(t, "prof.xml"), "w") as f:
        f.write("<r><node><mnemonic>thread</mnemonic><mnemonic>stack</mnemonic>%s</node></r>" % rows)
    stub = os.path.join(t, "fake-xctrace")
    with open(stub, "w") as f:
        f.write('#!/bin/sh\nif [ "$1" = record ]; then while [ $# -gt 0 ]; do [ "$1" = --output ] && mkdir -p "$2"; shift; done; '
                'else cat "%s"; fi\n' % os.path.join(t, "prof.xml"))
    os.chmod(stub, 0o755)
    log = os.path.join(t, "frames.log")
    step = [0]

    def counts(pid, lib):                       # per read: 2e8 and 1e8 cycles more, and 5 frames
        n = step[0]
        step[0] += 1
        with open(log, "a") as f:
            f.write("frame=%d\n" % (100 + 5 * n))
        return {0x11: ("w", [(4 * 10 ** 8 * n, 2 * 10 ** 8 * n, 10 ** 8 * n, 0)]),
                0x22: ("h", [(10 ** 8 * n, 10 ** 8 * n, 5 * 10 ** 7 * n, 0)]),
                0x33: ("idle", [(0, 0, 0, 0)])}

    def table(with_wait):
        rules = {"wait": {"class": "wait", "symbol": "^app_wait$"}} if with_wait else {}
        rules["program"] = {"class": "program", "binary": "^app$"}
        cfg = cp.Config({"waste": {"classes": ["program", "wait"], "other": "host", "roles": {"job": ["app_worker"]}, "rule": rules}})
        step[0] = 0
        open(log, "w").close()
        out, shown = os.path.join(t, "where%d" % with_wait), io.StringIO()
        with contextlib.redirect_stdout(shown):
            rc = where(1, 0.02, None, cfg, cp, every=0.01, split=1, out=out, frame_log=log)
        lines = shown.getvalue().splitlines()
        assert rc == 0 and lines[0].startswith("# per frame;") and "frames 10" in lines[0], (rc, lines)
        head = lines[1].split("\t")
        return {l.split("\t")[0]: dict(zip(head, l.split("\t"))) for l in lines[2:]}, out

    keep = cp.thread_counts, cp.timebase, os.environ.get("MPK_RUNKIT_XCTRACE_CMD")
    cp.thread_counts, cp.timebase, os.environ["MPK_RUNKIT_XCTRACE_CMD"] = counts, lambda lib: 1.0, stub
    try:
        got, out = table(True)
        # 4e8 cycles of the job over 10 frames: 30 a frame by the program, 10 waiting; the other thread has no role
        assert (got["job"]["Mcycles"], got["job"]["program"], got["job"]["wait"], got["job"]["IPC"]) == ("40.00", "30.00", "10.00", "2.00"), got
        assert got["h"]["host"] == "20.00" and got["ALL"]["Mcycles"] == "60.00" and "idle" not in got, got
        assert len(open(os.path.join(out, "series.tsv")).read().splitlines()) == 1 + 2 * 2
        got, _ = table(False)                   # the fault: without the wait rule the waiting counts as the program
        assert (got["job"]["program"], got["job"]["wait"]) == ("40.00", "0.00"), got
    finally:
        cp.thread_counts, cp.timebase = keep[0], keep[1]
        if keep[2] is None:
            del os.environ["MPK_RUNKIT_XCTRACE_CMD"]
        else:
            os.environ["MPK_RUNKIT_XCTRACE_CMD"] = keep[2]

    def raw(name, counters, data=b"\1" * 64):
        p = os.path.join(t, name)
        with open(p, "wb") as f:
            f.write(struct.pack("<14Q", RAW_MAGIC, 8, 0, 1, 0, len(counters), *[0] * 8) + data
                    + struct.pack("<%dQ" % len(counters), *counters))
        return p
    a, b, w = raw("a.profraw", [5, 7, 0]), raw("b.profraw", [9, 7, 3]), os.path.join(t, "w.profraw")
    quiet = contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO())
    with quiet[0], quiet[1]:
        assert profwin(a, b, w) == 0 and struct.unpack_from("<3Q", open(w, "rb").read(), 14 * 8 + 64) == (4, 0, 3)
        assert profwin(b, a, w) == mpk_exit.INPUT                                   # went down
        assert profwin(a, raw("c.profraw", [9, 7, 3], b"\2" * 64), w) == mpk_exit.INPUT     # another program
        assert profwin(a, raw("d.profraw", [9, 7]), w) == mpk_exit.INPUT            # another size
    live_profwin(t)


# two phases in 4 threads; the window between the two copies holds 4 x 300000 calls of both() and none of loading_only()
LIVE_C = r"""#include <pthread.h>
#include <stdio.h>
#include <unistd.h>
__attribute__((noinline)) void loading_only(volatile int *x) { (*x)++; }
__attribute__((noinline)) void both(volatile int *x) { (*x) += 2; }
static void *th(void *p) { volatile int x = 0; for (long i = 0; i < 300000; i++) { both(&x); if (!p) loading_only(&x); } return 0; }
static void phase(long p) { pthread_t t[4]; for (int i = 0; i < 4; i++) pthread_create(t + i, 0, th, (void *)p);
  for (int i = 0; i < 4; i++) pthread_join(t[i], 0); }
int main(void) { phase(0); puts("A"); fflush(stdout); getchar(); phase(1); puts("B"); fflush(stdout); getchar(); return 0; }
"""


def live_profwin(t):
    """profwin on two copies of the live profile of a program built here, where clang has its profile runtime (macOS)."""
    if sys.platform != "darwin":
        return
    src, exe, live = os.path.join(t, "live.c"), os.path.join(t, "live"), os.path.join(t, "live.profraw")
    with open(src, "w") as f:
        f.write(LIVE_C)
    subprocess.run(["xcrun", "clang", "-w", "-O1", "-fprofile-instr-generate", "-fprofile-update=atomic", src, "-o", exe], check=True)
    p = subprocess.Popen([exe], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=dict(os.environ, LLVM_PROFILE_FILE=live + "%c"))
    try:
        copies = []
        for i, mark in enumerate((b"A", b"B")):
            assert p.stdout.readline().strip() == mark
            copies.append(os.path.join(t, "live-%d.profraw" % i))
            shutil.copyfile(live, copies[-1])
            p.stdin.write(b"\n")
            p.stdin.flush()
        p.wait(timeout=30)
    finally:
        p.kill()
        p.wait()
    window = os.path.join(t, "live-window.profraw")
    with contextlib.redirect_stdout(io.StringIO()):
        assert profwin(copies[0], copies[1], window) == 0
    shown = subprocess.run(["xcrun", "llvm-profdata", "show", "--all-functions", window], capture_output=True, text=True, check=True).stdout
    got = dict(re.findall(r"^  (both|loading_only):\n(?:    .*\n)*?    Function count: (\d+)", shown, re.M))
    assert got == {"both": "1200000", "loading_only": "0"}, (got, shown)
