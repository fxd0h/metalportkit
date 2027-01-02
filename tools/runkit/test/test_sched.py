#!/usr/bin/env python3
"""Tests of the admission by memory (lib/runkit_sched.py, runkit_jobs.py). No real memory is filled: the machine is fake.

  test_sched.py plan        the decision, with a simulated clock and machine (jobs ramp up over minutes in milliseconds)
  test_sched.py live PART   real processes and the real lock, fake memory figures (PART: race dead foreign misc guard peaks idle)
Every scenario runs twice: on the code (must pass) and on a copy with a seeded fault (must fail). Prints `ok`/`FAIL` lines."""
import json, os, re, shutil, signal, subprocess, sys, threading, time
HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.dirname(HERE)
WORK = os.path.join(os.environ.get("MPK_RUNKIT_TEST_DIR") or os.path.join(ROOT, "scratch", "sched-%d" % os.getpid()), "sched")
GB = 1024
NEVER = float(os.environ.get("MPK_TEST_NEVER_S", 120))      # s: only against hanging; when it passes the awaited state never came
sys.path.insert(0, os.path.join(ROOT, "lib"))
SRC = open(os.path.join(ROOT, "lib", "runkit_sched.py")).read()
passed = failed = 0


def ok(name, good, note=""):
    global passed, failed
    passed, failed = passed + bool(good), failed + (not good)
    print("%s %s%s" % ("ok  " if good else "FAIL", name, "" if good else "  -- %s" % (note,)), flush=True)


def module(faults=()):
    s = SRC
    for old, new in faults:
        assert s.count(old) == 1, "the fault does not match the code once: %r (%d)" % (old, s.count(old))
        s = s.replace(old, new)
    ns = {"__name__": "sched_under_test", "__file__": os.path.join(ROOT, "lib", "runkit_sched.py")}
    exec(compile(s, "runkit_sched.py", "exec"), ns)
    return type("M", (), {k: staticmethod(v) if callable(v) else v for k, v in ns.items()})


# ------------------------------------------------------------------ a simulated machine
class J(object):
    def __init__(self, name, mb, secs, cls="gpu", cores=0.1, at=0.0, known=True, need=None, prio=0, really=None, ramp=0.7):
        self.__dict__.update(id=name, mb=mb, secs=secs, cls=cls, cores=cores, at=at, known=known, need=need, prio=prio,
                             really=really or secs, ramp=ramp, started=None, ended=None, why="", kind=re.sub(r"\d+$", "", name))

    def uses(self, t):
        """MB at time t: grows to the peak over the first `ramp` of the run."""
        if self.started is None or self.ended is not None:
            return 0
        return int(self.mb * min(1.0, 0.05 + (t - self.started) / max(1e-6, self.ramp * self.really)))


class Sim(object):
    def __init__(self, M, jobs, ram=24 * GB, cpus=15, base_wired=3 * GB, base_used=9 * GB, limit=None, foreign=None, wires=True):
        self.M, self.jobs, self.ram, self.cpus = M, jobs, ram, cpus
        self.base_wired, self.base_used, self.wires = base_wired, base_used, wires
        self.limit = limit or (ram * 2 // 3 if ram <= 36 * GB else ram * 3 // 4)
        self.foreign = foreign or (lambda t: 0)
        self.t, self.base, self.max_wired, self.max_together, self.measured = 0.0, None, 0, 0, set()
        self.st = M.settings()

    def step(self, dt):
        t = self.t
        for j in self.jobs:
            if j.started is not None and j.ended is None and t >= j.started + j.really:
                j.ended = t
                self.measured.add(j.kind)
        run = [j for j in self.jobs if j.started is not None and j.ended is None]
        held, f = sum(j.uses(t) for j in run), self.foreign(t)
        gpu = sum(j.uses(t) for j in run if j.cls != "cpu") if self.wires else 0
        wired = self.base_wired + gpu + f
        self.max_wired, self.max_together = max(self.max_wired, wired), max(self.max_together, len(run))
        snap = dict(memsize=self.ram << 20, wired=wired << 20, avail=(self.ram - self.base_used - held - f) << 20,
                    gpu_limit=self.limit << 20, gpu_inuse=(gpu + f) << 20, ncpu=self.cpus)
        need = lambda j: self.M.needs(j.cls, dict(n=3, peak_mb=j.mb, peak_wired_mb=None, gpu=j.cls != "cpu", cores=j.cores,
                                                  seconds=j.secs) if j.known or j.kind in self.measured else None,
                                      snap["memsize"], self.cpus, j.need, None, j.cores if j.need and not j.known else None, self.st)
        view = lambda j, n: dict(n, id=j.id, kind=j.kind, cls=j.cls, prio=j.prio, queued_at=j.at)
        running = [dict(view(j, j.res), started=j.started, real=j.uses(t) << 20) for j in run]
        foreign_now = (5000 + f) << 20
        if not running:
            self.base = dict(wired=snap["wired"], gpu=snap["gpu_inuse"], foreign=foreign_now)
        waiting = [j for j in self.jobs if j.started is None and j.at <= t]
        out = self.M.plan([view(j, need(j)) for j in waiting], running,
                          self.M.world(snap, running, self.base, foreign_now), self.st, t)
        for j in waiting:
            j.why = out[j.id]
            if not j.why:
                j.started, j.res = t, need(j)
        self.t += dt

    def run(self, until, dt=1.0, stop=None):
        while self.t < until and not (stop and stop()):
            self.step(dt)
        return self

    def names(self):
        return sorted(j.id for j in self.jobs if j.started is not None and j.ended is None)


FLOOR = lambda ram: ram - max(3 * GB, ram // 10)      # the most that may be wired


# ------------------------------------------------------------------ scenarios: f(M) -> (good, note)
def five(limit, want, used=9 * GB):
    def f(M):
        s = Sim(M, [J("gputest%d" % i, 5 * GB, 300) for i in range(5)], limit=limit, base_used=used).run(3000)
        done = all(j.ended for j in s.jobs)
        return s.max_together == want and done and s.max_wired <= FLOOR(24 * GB), (s.max_together, s.max_wired, done)
    return f


def two_not_together(M):
    s = Sim(M, [J("biga1", 10 * GB, 300), J("bigb1", 9 * GB, 300, at=30)], limit=22 * GB, base_used=4 * GB).run(1500)
    a, b = s.jobs
    return a.ended and b.ended and s.max_together == 1, (s.max_together, a.why, b.why)


def small_beside_large(M):
    s = Sim(M, [J("large1", 9 * GB, 600), J("small1", 300, 60, at=10), J("lint1", 500, 60, cls="cpu", cores=2, at=10)]).run(20)
    return s.names() == ["large1", "lint1", "small1"], s.names()


def timing_alone(M):
    s = Sim(M, [J("build1", 2 * GB, 300, cls="cpu", cores=4), J("bench1", 500, 60, cls="timing", at=10),
                J("build2", 2 * GB, 400, cls="cpu", cores=4, at=20)])
    bad = []
    while s.t < 1500:
        s.step(1)
        n = s.names()
        if "bench1" in n and len(n) > 1:
            bad.append((s.t, n))
    b = s.jobs[1]
    return not bad and all(j.ended for j in s.jobs) and b.started <= 302 and s.jobs[2].started >= b.ended, (bad[:2], b.started)


def the_real_case(M):
    """128 GB, 18 cores: one long one-core job runs, a timing job waits, seven others come after it."""
    long = J("census1", 4 * GB, 540, cls="gpu", cores=1)
    bench = J("bench1", 2 * GB, 60, cls="timing", at=10)
    behind = [J("short%d" % i, 5 * GB, 60, at=20 + i) for i in range(4)] + [J("cargo1", 6 * GB, 200, cls="cpu", cores=10, at=30)]
    toolong = J("replay1", 2 * GB, 900, at=31)
    unknown = J("new1", 500, 30, at=32, known=False, need=500)
    s = Sim(M, [long, bench] + behind + [toolong, unknown], ram=128 * GB, cpus=18, base_wired=9 * GB, base_used=60 * GB)
    s.run(40)
    early = s.names() == sorted([long.id] + [j.id for j in behind])
    named = all("census1" in j.why and "bench1" in j.why for j in (toolong, unknown))
    s.run(3000)
    promised = 540 * 1.2 + 3
    return early and named and bench.started <= promised and all(j.ended for j in s.jobs) and toolong.started >= bench.ended, (
        early, s.names(), toolong.why, unknown.why, bench.started)


def unknown_holder(M):
    """The job a timing job waits for has no known duration: short jobs may pass for pass_s, no longer."""
    s = Sim(M, [J("odd1", 2 * GB, 500, known=False, need=2 * GB), J("bench1", 500, 30, cls="timing", at=10)] +
            [J("short%d" % i, 200, 40, at=20 + 30 * i) for i in range(12)])
    s.run(490)
    began = [j.started for j in s.jobs[2:] if j.started is not None]
    return began and max(began) + 40 * 1.2 + 2 <= 10 + 120, began


def timing_stream(M):
    """Correctness jobs keep coming and so do timing jobs: both advance."""
    g = [J("check%03d" % i, 3 * GB, 100, at=i * 20) for i in range(60)]
    b = [J("bench%02d" % i, 500, 30, cls="timing", at=50 + i * 200) for i in range(6)]
    s = Sim(M, g + b).run(20000, stop=lambda: all(j.ended for j in g + b))
    wait = max((j.started or 1e9) - j.at for j in b)
    order = [j.started for j in b]
    # each timing job waits for what came before it (until its expected end), never for what came after
    due = lambda x: max([x.at] + [y.started + 1.2 * y.secs + 2 for y in g + b if y.at < x.at])
    late = [(x.id, x.started, due(x)) for x in b if x.started is None or x.started > due(x) + 2]
    return all(j.ended for j in g + b) and order == sorted(order) and not late, (wait, late[:3])


def small_stream_starves_large(M):
    s = Sim(M, [J("small%03d" % i, 3 * GB, 100, at=i * 15) for i in range(200)] + [J("large1", 11 * GB, 100, at=60)])
    s.run(4000, stop=lambda: s.jobs[-1].started)
    big = s.jobs[-1]
    passed = [j for j in s.jobs[:-1] if j.at > big.at and j.started is not None]
    return big.started is not None and big.started - big.at < 120 + 2 * 130 and passed, (big.started, len(passed), big.why)


def foreign_grows(M):
    """A foreign program wires 9 GB while two jobs that hold little so far run: the third must wait."""
    s = Sim(M, [J("gputest1", 5 * GB, 600), J("gputest2", 5 * GB, 600, at=100)], limit=23 * GB, base_used=4 * GB,
            foreign=lambda t: 9 * GB if t >= 60 else 0).run(200)
    return s.names() == ["gputest1"] and s.max_wired <= FLOOR(24 * GB), (s.names(), s.max_wired)


def foreign_not_our_credit(M):
    """Our job holds memory it has not wired yet and a foreign program wires as much: that is not our job's wired memory."""
    st = M.settings()
    r = dict(id="a", kind="a", cls="gpu", prio=0, queued_at=0, started=0, mem=6 << 30, wired=6 << 30, cores=1, basis="measured",
             uses_gpu=True, expect_s=None, real=6 << 30)
    snap = dict(memsize=24 << 30, wired=(3 + 6) << 30, avail=9 << 30, gpu_limit=23 << 30, gpu_inuse=6 << 30, ncpu=15)
    w = M.world(snap, [r], dict(wired=3 << 30, gpu=0, foreign=5 << 30), 11 << 30)
    return w["wired"] >> 30 == 9 and M.room(w, [r], st)["wired"] >> 30 == 6, w["wired"] >> 30


def once_not_twice(M):
    """A job at its peak counts once: 5 GB in use and 5.6 GB reserved leave room for a second and a third one."""
    s = Sim(M, [J("gputest1", 5 * GB, 600, ramp=0.05), J("gputest2", 5 * GB, 600, at=300, ramp=0.05)], limit=16 * GB).run(310)
    return s.names() == ["gputest1", "gputest2"], (s.names(), s.jobs[1].why)


def unknown_first(M):
    """Five copies of a kind never measured: one runs first, the others use what it showed."""
    s = Sim(M, [J("newtest%d" % i, 5 * GB, 100, known=False) for i in range(5)]).run(90)
    first = len(s.names())
    s.run(2000)
    return first == 1 and s.max_together == 2 and all(j.ended for j in s.jobs), (first, s.max_together)


def cores_apart(M):
    s = Sim(M, [J("build%d" % i, 1 * GB, 300, cls="cpu", cores=7) for i in range(4)] + [J("gputest1", 2 * GB, 300)]).run(5)
    return s.names() == ["build0", "build1", "gputest1"], (s.names(), s.jobs[2].why)


def limit_read_each_time(M):
    """The user lowers iogpu.wired_limit_mb while a job runs: the next decision uses the new one."""
    s = Sim(M, [J("gputest1", 5 * GB, 600), J("gputest2", 5 * GB, 600, at=50)], limit=20 * GB).run(40)
    s.limit = 8 * GB
    s.run(100)
    return s.names() == ["gputest1"] and "GPU memory" in s.jobs[1].why, (s.names(), s.jobs[1].why)


def blocked_by_others(M):
    """A job other programs leave no room for waits, says so, and holds nobody back (not even as a timing job)."""
    s = Sim(M, [J("huge1", 13000, 100), J("bench1", 13000, 100, cls="timing"), J("small1", 500, 100, at=200)],
            base_used=12 * GB).run(210)
    return s.names() == ["small1"] and "no other job running" in s.jobs[0].why, (s.names(), s.jobs[0].why)


def guess_shrinks(M):
    s = Sim(M, [J("newjob1", 1 * GB, 100, cls="cpu", known=False)], ram=16 * GB, base_used=11 * GB).run(5)
    return s.names() == ["newjob1"], s.jobs[0].why


def stop_one(M):
    mk = lambda i, res, real, t: dict(id=i, mem=res, real=real, started=t)
    return M.stop_order([mk("a", 5, 5, 1), mk("b", 5, 9, 2), mk("c", 5, 5, 3)]) == ["b", "c", "a"], ""


def profile_rules(M):
    """Highest of the kept runs; a failed run raises and never sets; no attribution means null, and all is reserved."""
    r = lambda i, m, full, w=None, c=1.0, s=10.0: dict(id=str(i), mem_mb=m, wired_mb=w, wired_src="x", cores=c, seconds=s, gpu=True, full=full, at=i)
    a = M.summary([r(1, 900, True, 700), r(2, 400, True), r(3, 1200, False)])
    n = M.needs("gpu", dict(a, n=0), 24 << 30, 15, None, None, None)
    m = M.needs("gpu", dict(M.summary([r(1, 900, True)]), n=1), 24 << 30, 15, 5000, None, None)
    return a["peak_mb"] == 1200 and a["peak_wired_mb"] == 700 and n["basis"] == "guess" and n["expect_s"] is None and \
        m["basis"] == "measured" and m["wired"] == m["mem"] and m["mem"] >> 20 == 900 * 1.1 + 128, (a, n, m)


def red_prof(M, *runs):
    """A profile of red or stopped runs only: (peak MB, seconds, end)."""
    rs = [dict(id=str(i), mem_mb=m, wired_mb=None, wired_src="x", cores=1.0, seconds=s, gpu=True, full=False, at=i,
               **({"end": e} if e else {})) for i, (m, s, e) in enumerate(runs)]
    return dict(M.summary(rs), n=0, runs=rs)


def red_basis(M, *runs):
    return M.needs("gpu", red_prof(M, *runs), 24 << 30, 15, 2650)["basis"]


def red_real_case(M):
    """Three red runs, one of them just above the declared need: that one is what is booked."""
    p = red_prof(M, (2671, 1639, "red"), (1756, 1212, "red"), (2685, 1219, "red"))
    n = M.needs("gpu", p, 24 << 30, 15, 2650)
    other = dict(id="o", kind="other", basis="measured", mem=6 << 30, wired=1 << 30, cores=1.0, uses_gpu=False)
    w = dict(memsize=24 << 30, gpu_limit=18 << 30, ncpu=15, wired=3 << 30, gpu=0, avail=20 << 30)
    why = M.fits_beside(dict(n, id="j", kind="gate"), [other], w, M.settings())
    old = M.fits_beside(dict(M.needs("gpu", None, 24 << 30, 15, 3500), id="j", kind="gate"), [other], w, M.settings())
    return n["basis"] == "declared, 3 red runs measured" and n["mem"] >> 20 == int(2685 * 1.1 + 128) and why == old == "", (n["basis"], n["mem"] >> 20, why, old)


def red_short(M):
    a = red_basis(M, (2600, 1600, "red"), (2600, 1200, "red"), (100, 5, "red"))
    b = red_basis(M, (2600, 1600, "red"), (100, 90, "red"))          # long enough, but much shorter than the other
    c = red_basis(M, (100, 5, "red"), (100, 6, "red"))               # compile errors only
    return a == "declared, 2 red runs measured" and b == c == "declared", (a, b, c)


def red_over(M):
    a = red_basis(M, (2600, 1600, "red"), (2600, 1500, "red"), (2916, 1400, "red"))       # 2650 + 10 % = 2915
    b = red_basis(M, (2600, 1600, "red"), (2600, 1500, "red"), (2915, 1400, "red"))
    c = red_basis(M, (2600, 1600, "red"), (2600, 1500, "red"), (4000, 30, "cut"))
    return a == c == "declared" and b == "declared, 3 red runs measured", (a, b, c)


def red_killed(M):
    a = red_basis(M, (2600, 1600, "red"), (2600, 1500, "cut"), (2600, 1500, None))
    how = [M.how_it_ended(*x) for x in ((0,), (1,), (2,), (-9,), (124,), (137,), (71,), (76,), (1, True))]
    return a == "declared" and how == ["ok", "red", "red"] + ["cut"] * 6, (a, how)


def red_first(M):
    a, b = red_basis(M), red_basis(M, (2600, 1600, "red"))
    n = M.needs("gpu", red_prof(M, (2600, 1600, "red")), 24 << 30, 15, 3500)
    other = dict(id="o", kind="other", basis="measured", mem=6 << 30, wired=1 << 30, cores=1.0, uses_gpu=False)
    w = dict(memsize=24 << 30, gpu_limit=18 << 30, ncpu=15, wired=3 << 30, gpu=0, avail=20 << 30)
    why = M.fits_beside(dict(n, id="j", kind="gate"), [other], w, M.settings())
    g = M.fits_beside(dict(M.needs("gpu", None, 24 << 30, 15), id="j", kind="gate"), [other], w, M.settings())
    return a == b == "declared" and why == "" and g.startswith("first run of"), (a, b, why, g)


def kinds(M):
    k = M.kind_of
    return k(["nice", "-n", "10", "cargo", "test", "-p", "x"]) == "cargo test" and k(["/a/b/run.sh", "/x"]) == "run.sh" and \
        k(["sh", "-c", "a"]) != k(["sh", "-c", "b"]) and k(["python3", "/a/t.py", "go"]) == "t.py go", k(["nice", "-n", "10", "cargo", "test"])


NO_RES = ('wired=w["memsize"] - fw - w["wired"] - sum(j["wired"] for j in jobs)', 'wired=w["memsize"] - fw - w["wired"]')
NO_RES_G = ('- w["gpu"] - sum(j["wired"] for j in jobs if j.get("uses_gpu"))', '- w["gpu"]')
NO_RES_M = ('- fa - sum(max(j["mem"], j.get("real", 0)) for j in jobs)', '- fa')
NO_BANK = ('if not why and st["hold"] and not', "if False and not")
FREE_NOW = [NO_RES, NO_RES_G, NO_RES_M, NO_BANK]              # judge by free memory at the start, as before
DRAIN = 'if q.get("expect_s") is None or now + q["expect_s"] > p:'
# ------------------------------------------------------------------ what the system can still give (file-backed pages)
def vm_text(free, active, inactive, spec, wired, purgeable, backed, anon):
    rows = [("Pages free", free), ("Pages active", active), ("Pages inactive", inactive), ("Pages speculative", spec),
            ("Pages wired down", wired), ("Pages purgeable", purgeable), ("File-backed pages", backed),
            ("Anonymous pages", anon)]
    return "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n" + "".join("%s: %d.\n" % r for r in rows)


def asked(M, vm, meminfo=None, mb=11002):
    """Why a job of `mb` MB does not start alone on a 24 GB machine that reports `vm` (macOS) or `meminfo` (Linux)."""
    old = M.mem._vm_native, M.mem._run, getattr(M.mem, "MEMINFO", None)
    M.mem._vm_native, M.mem._run = lambda: None, lambda cmd: vm
    if meminfo:
        M.mem.MEMINFO = meminfo
    try:
        snap = dict(M.mem.snapshot(gpu=False), memsize=24 * GB << 20, gpu_limit=16 * GB << 20, gpu_inuse=0, ncpu=12)
    finally:
        M.mem._vm_native, M.mem._run, M.mem.MEMINFO = old
    j = dict(id="j", kind="j", mem=mb << 20, wired=256 << 20, cores=1, basis="declared", uses_gpu=False)
    return M.fits_beside(j, [], M.world(snap, [], None, 0), M.settings())


def clean_file_pages(M):
    why = asked(M, vm_text(303070, 433092, 477570, 26537, 180123, 9047, 688954, 248245))
    big = asked(M, vm_text(303070, 433092, 477570, 26537, 180123, 9047, 688954, 248245), mb=14500)
    return why == "" and big.startswith("memory:"), (why, big)


def anonymous_and_wired(M):
    anon = asked(M, vm_text(303070, 433092, 477570, 26537, 180123, 9047, 91268, 845931))
    wired = asked(M, vm_text(30000, 250000, 200000, 6000, 900000, 1000, 100000, 356000), mb=4000)
    return anon.startswith("memory:") and wired.startswith("memory:"), (anon, wired)


def linux_available(M):
    path = os.path.join(WORK, "meminfo")
    with open(path, "w") as f:
        f.write("MemTotal: %d kB\nMemFree: 1000 kB\nMemAvailable: %d kB\n" % (24 << 20, 14 << 20))
    fits, not_fits = asked(M, "", path), asked(M, "", path, mb=13000)
    return fits == "" and not_fits.startswith("memory:"), (fits, not_fits)


def many_small(M):
    """The queue of 27 Dec: a guess and a large one wait for a long job; small ones came later and must not wait behind them for ever."""
    s = Sim(M, [J("suite1", 9 * GB, 1500, cores=1), J("large1", 15600, 300, at=10), J("odd1", 500, 60, cls="cpu", cores=1, at=300, known=False, need=500)] +
            [J("small%02d" % i, 400, 30, cls="cpu", cores=1, at=200 + 20 * i) for i in range(60)], limit=22 * GB, base_used=5 * GB)
    s.run(1400)
    began = [j.started - j.at for j in s.jobs[2:] if j.started is not None]
    late = [j.id for j in s.jobs[2:] if j.started is not None and j.started > 10 + 600 and j.started + 30 * 1.2 + 2 > 1502 * 1.2]
    odd, last = s.jobs[2], max(j.started for j in s.jobs[3:] if j.started is not None)
    s.run(4000)
    return odd.started is not None and odd.started <= 302 and max(began[:15]) <= 2 and all(j.ended for j in s.jobs) and not late, (odd.started, began[:3], last, late)


def starve_limit(M):
    """Small ones of unknown length pass a waiting large one for starve_s, not longer: else it would never start."""
    s = Sim(M, [J("suite1", 9 * GB, 3000, cores=1), J("large1", 15600, 300, at=10)] +
            [J("s%d-x" % i, 400, 200, cls="cpu", cores=1, at=100 + 50 * i, known=False, need=400) for i in range(40)], limit=22 * GB, base_used=5 * GB)
    s.run(2500)
    t = [j.started for j in s.jobs[2:] if j.started is not None]
    return t and 500 < max(t) <= 10 + 600, max(t or [0])


def mean_cores(M):
    """A build that uses all cores for a tenth of its time and four on average books four; one that never uses less than all books a share."""
    p = lambda **k: dict(n=3, peak_mb=1000, peak_wired_mb=0, gpu=False, seconds=100, **k)
    a = M.needs("cpu", p(cores=14.0, cores_mean=4.0), 24 << 30, 15)
    b = M.needs("cpu", p(cores=15.0, cores_mean=14.6), 24 << 30, 15)
    s = Sim(M, [J("threads%d-x" % i, 500, 100, cls="cpu", cores=15) for i in range(2)]).run(5)
    return a["cores"] == 4 and a["cores_all"] == 14 and b["cores"] == 7.5 and s.max_together == 2, (a["cores"], b["cores"], s.max_together)


def refused_at_once(M):
    st = M.settings()
    v = lambda mb, **k: M.needs("auto", None, 24 << 30, 15, mb, st=st, **k)
    big, ok_, guess = M.too_big(v(24000), 24 << 30, 16 << 30, st), M.too_big(v(9000), 24 << 30, 16 << 30, st), M.too_big(v(None), 24 << 30, 16 << 30, st)
    return big is not None and big.never and "--need-mb" in big.fix and ok_ is None and guess is None, (big, ok_, guess)


def job(name, cores, secs, at=0.0, prio=0, **k):
    return J(name, 300, secs, cls="cpu", cores=cores, at=at, prio=prio, **k)


def box(M, jobs):
    return Sim(M, jobs, ram=128 * GB, cpus=18, base_used=20 * GB)


def stream(cores=3, secs=100, n=120, every=5, start=2):
    return [job("narrow%03d" % i, cores, secs, at=start + i * every) for i in range(n)]


def full(secs=(100, 100, 100, 110, 110, 130)):
    return [job("run%d_" % i, 3, s) for i, s in enumerate(secs)]


def done(s, t=20000):
    s.run(t, stop=lambda: all(j.ended is not None for j in s.jobs))
    return all(j.ended is not None for j in s.jobs)


def wide_priority(M):
    """18 cores full of 3-core jobs, a job of higher priority needs 9, narrow ones of lower priority keep coming."""
    big = job("wide1", 9, 100, at=1, prio=5)
    s = box(M, full((40, 60, 80, 100, 120, 140)) + [big] + stream())
    end = done(s)
    # three of the six must end for it: the third ends at 80
    return end and big.started <= 81, (big.started, big.why)


def wide_age(M):
    """The same at equal priority: after cores_wait_s the cores that come free are held for it."""
    big = job("wide1", 9, 100, at=1)
    s = box(M, full((400, 40, 50, 60, 70, 80)) + [big] + stream(secs=60, n=200))
    return done(s) and big.started is not None and big.started <= 1 + 120 + 60 + 2, (big.started, big.why)


def uneven(**k):
    """3 + 9 cores run: 8.7 are free, and after the first has ended a 9-core job leaves 2.7."""
    return [job("long1", 3, 200, **k), job("long2", 9, 900, **k)]


def wide_backfill(M):
    """One that ends before the held job can start passes, one on cores it will not need passes, the others wait."""
    big = job("wide1", 9, 100, at=1, prio=5)
    short = job("short1", 5, 30, at=2)
    spare = job("spare1", 2, 900, at=40)
    long = job("slow1", 5, 900, at=41)
    s = box(M, uneven() + [big, short, spare, long]).run(5)
    first = s.names()
    s.run(45)
    n = s.names()
    return (first == ["long1", "long2", "short1"] and n == ["long1", "long2", "spare1"] and done(s) and big.started <= 201,
            (first, n, big.started, long.why))


def wide_spare(M):
    """It waits for one 12-core job: the cores it leaves beside itself are used meanwhile."""
    big = job("wide1", 9, 100, at=1, prio=5)
    a, b = job("spare1", 3, 900, at=2), job("spare2", 6, 900, at=3)
    c = job("more1", 3, 900, at=4)
    s = box(M, [job("holder1", 9, 200), job("holder2", 3, 200), big, a, b, c]).run(10)
    return s.names() == ["holder1", "holder2", "more1", "spare1"] and done(s) and big.started <= 201, (s.names(), b.why)


def wide_unknown(M):
    """The end of a job it waits for is not known: none passes, and it starts when that one has ended."""
    big = job("wide1", 9, 100, at=1, prio=5)
    short = job("short1", 5, 30, at=2)
    run = uneven(known=False, need=300)
    s = box(M, run + [big, short]).run(10)
    n = s.names()
    return n == ["long1", "long2"] and done(s) and big.started <= 201, (n, short.why)


def wide_memory(M):
    """It waits for memory, not for cores: nothing is held, the narrow ones run."""
    big = J("wide1", 60 * GB, 100, cls="cpu", cores=9, at=1, prio=5)
    small = job("small1", 3, 900, at=2)
    s = box(M, [J("hog1", 60 * GB, 200, cls="cpu", cores=3), big, small]).run(10)
    return s.names() == ["hog1", "small1"] and "memory" in big.why, (s.names(), big.why)


def two_wide(M):
    """Two wide jobs and a stream: both start as soon as the running ones leave room, and the stream goes on after."""
    a, b = job("wide1", 9, 100, at=1, prio=5), job("wide2", 9, 100, at=1.5, prio=5)
    s = box(M, full() + [a, b] + stream(n=40))
    return done(s) and a.started <= 101 and b.started <= 131, (a.started, b.started, b.why)


NO_HOLD = ("            for o in wide if not why else []:", "            for o in []:")
PLAN = [
    ("a wide job of higher priority starts when the running ones have ended", wide_priority, [NO_HOLD]),
    ("a wide job that waited long holds the cores that come free", wide_age,
     [('now - o["queued_at"] >= st["cores_wait_s"]', 'False')]),
    ("beside a held wide job pass only those that cannot delay it", wide_backfill,
     [('q.get("expect_s") is not None and now + q["expect_s"] <= t', 'False')]),
    ("cores a wide job will not need are used while it waits", wide_spare,
     [('if not fits_beside(o, [r for r in busy if r["id"] not in ids] + [q], w, st):', 'if False:')]),
    ("while the end of a job is not known none passes the wide one", wide_unknown,
     [("    return (t,)\n", "    return (t,) if t is not None else None\n")]),
    ("no cores are held for a job that waits for memory", wide_memory,
     [('if why.startswith("cores:") and not drain', 'if why and not drain'), ("    ids, t = frees_at(o, busy, w, st)\n", "    ids, t = [], None\n")]),
    ("two wide jobs both start, and nothing is left waiting", two_wide, [NO_HOLD]),
    ("small jobs pass a large one that waits", many_small, [("if small(q, w, st) and", "if False and")]),
    ("small jobs pass a large one for a time, not for ever", starve_limit, [('now - o["queued_at"] < st["starve_s"]', "True")]),
    ("cores are booked by their mean, and never more than a share", mean_cores, [('p.get("cores_mean") or ', ""), ('cores_n * st["core_share"]', "cores_n")]),
    ("a job this machine can never hold is refused, a guess is not", refused_at_once, [("most = max(q[\"mem\"], q[\"wired\"])", "most = 0")]),
    ("clean file-backed pages count as available", clean_file_pages, [('snap["avail"] + snap.get("clean", 0)', 'snap["avail"]')]),
    ("anonymous and wired memory stay taken", anonymous_and_wired, [('snap["avail"] + snap.get("clean", 0)', 'snap["memsize"]')]),
    ("Linux: MemAvailable is what is left", linux_available, [('snap["avail"] + snap.get("clean", 0)', '0')]),
    ("five 5 GB jobs on 24 GB, default GPU limit: 2 together", five(None, 2), FREE_NOW),
    ("five 5 GB jobs on 24 GB, GPU limit raised to 22 GB: 3 together, floor kept", five(22 * GB, 3, 5 * GB), FREE_NOW),
    ("two jobs that fit alone but not together", two_not_together, FREE_NOW),
    ("small jobs start beside a large one", small_beside_large, [('if others and j["cores"] > r["cores"]:', 'if others:')]),
    ("a timing job runs alone, and starts when the older job ends", timing_alone, [("            elif busy:\n", "            elif False:\n")]),
    ("the real case: short known jobs pass a waiting timing job, long and unknown ones do not", the_real_case, [(DRAIN, "if True:")]),
    ("the real case, other side: nobody may pass the promise", the_real_case, [(DRAIN, "if False:")]),
    ("a holder of unknown duration: passing stops pass_s after the timing job came", unknown_holder,
     [('q["queued_at"] + st["pass_s"] if None in e else max(e)', '1e7')]),
    ("timing and correctness jobs keep arriving: neither starves", timing_stream, [(DRAIN, "if False:")]),
    ("a stream of small jobs cannot starve a large one", small_stream_starves_large, [("            older.append(q)", "            pass")]),
    ("small jobs do pass a large one at first", small_stream_starves_large, [('now - q["queued_at"] >= st["pass_s"]', "True"),
     ('if q.get("expect_s") is None or not e or None in e or now + q["expect_s"] > min(e):', "if True:")]),
    ("a foreign program that grows takes room", foreign_grows, [('wired=snap["wired"] - credit(snap["wired"], base["wired"])', 'wired=base["wired"]'),
     ('gpu=snap["gpu_inuse"] - credit(snap["gpu_inuse"], base["gpu"])', 'gpu=base["gpu"]'), ('avail=snap["avail"]', 'avail=20 << 30, _x=snap["avail"]')]),
    ("foreign wired memory is not credited to our job", foreign_not_our_credit, [("now - was - grew", "now - was")]),
    ("a job is not counted twice", once_not_twice, [("max(0, min(held_w, now - was - grew))", "0")]),
    ("an unknown kind runs once before its copies", unknown_first, [("            a, b = (j, o) if first(j) else (o, j)\n", "            continue\n"),
     ('m = max(g, with_margin', 'm = 1 << 30; _ = max(g, with_margin')]),
    ("cores are counted: builds do not starve each other", cores_apart, [('- sum(j["cores"] for j in jobs)', "")]),
    ("the GPU limit is read at each decision", limit_read_each_time, [('int(w["gpu_limit"] * st', 'int((20 << 30) * st')]),
    ("a job that other programs leave no room for holds nobody back", blocked_by_others,
     [("        if alone:\n", "        if False:\n")]),
    ("a guess shrinks to the room there is", guess_shrinks, [('if j["basis"] != "guess":', "if True:")]),
    ("the wired guard stops one job at a time, the one above its reservation first", stop_one, [('-max(0, j.get("real", 0) - j.get("first", j["mem"]))', "0")]),
    ("profile: highest run, failed runs never set it, null is not zero", profile_rules, [("    if p.get(\"n\"):\n        basis", "    if p:\n        basis")]),
    ("red runs make a declared need known", red_real_case, [("        if k:\n", "        if False:\n")]),
    ("a short red run beside long ones proves nothing", red_short, [('st["red_min_s"], longest / 2.0', '0, 0')]),
    ("a run over the declared need ends the proof", red_over, [("declared_mb * 1.1 for r in runs", "declared_mb * 9 for r in runs")]),
    ("a stopped run is no proof", red_killed, [('if r.get("end") == "red" and', "if")]),
    ("a first run whose need is named goes beside others, one that is a guess does not", red_first, [('first = lambda x: x["basis"] == "guess"', 'first = lambda x: x["basis"] in ("guess", "declared")')]),
    ("kinds are named without paths", kinds, [('WRAPPERS = ("env", "nice",', 'WRAPPERS = ("env",')]),
]


def twice(name, f, faults, run):
    good, note = run(f, ())
    ok("sched: " + name, good, note)
    try:
        bad, seen = run(f, faults)
    except Exception as e:      # a fault that breaks the code is not a wrong decision
        return ok("sched: seeded fault caught: " + name, False, "the fault raised %r" % e)
    ok("sched: seeded fault caught: " + name, not bad, "the scenario passes with the fault")
    if os.environ.get("MPK_TEST_VERBOSE"):
        print("     with the fault: %s" % str(seen)[:300])


# ------------------------------------------------------------------ live: real processes, fake memory
class Box(object):
    """A private copy of the tool (with a fault, or not) and its own state directory."""
    count = 0

    def __init__(self, faults, fake="memsize_mb=24576,wired_mb=3072,avail_mb=15360,gpu_limit_mb=16384,gpu_inuse_mb=0,foreign_mb=5000,ncpu=15", **env):
        Box.count += 1
        self.dir = os.path.join(WORK, "%s-%d-%d" % (sys.argv[-1], os.getpid(), Box.count))
        rk = os.path.join(self.dir, "tools", "runkit")
        for d in ("bin", "lib"):
            shutil.copytree(os.path.join(ROOT, d), os.path.join(rk, d), ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(os.path.join(ROOT, "..", "lib"), os.path.join(self.dir, "tools", "lib"), ignore=shutil.ignore_patterns("__pycache__"))
        for fn, old, new in faults:
            p = os.path.join(rk, fn)
            s = open(p).read()
            assert s.count(old) == 1, "the fault does not match %s once: %r (%d)" % (fn, old, s.count(old))
            open(p, "w").write(s.replace(old, new))
        self.fake = os.path.join(self.dir, "mem.txt")
        self.mem(fake)
        self.rk = os.path.join(rk, "bin", "runkit")
        e = dict((k, v) for k, v in os.environ.items() if k == "MPK_TEST_SLOW_S" or not k.startswith(("MPK_", "RUNKIT_")))
        self.env = dict(e, MPK_HOME=os.path.join(self.dir, "mpk"), MPK_RUNKIT_HOME=os.path.join(self.dir, "home"), MPK_RUNKIT_MEM_FAKE_FILE=self.fake,
                        MPK_RUNKIT_HEAVY_GRACE="1", MPK_RUNKIT_LOOKS="1", MPK_RUNKIT_JOBS_HEARTBEAT="1", MPK_RUNKIT_SCHED_POLL="0.3", MPK_RUNKIT_HEAVY_POLL="1",
                        MPK_RUNKIT_CONFIG=os.path.join(self.dir, "none.toml"))
        open(self.env["MPK_RUNKIT_CONFIG"], "w").close()
        self.env.update(env)

    def mem(self, text):
        with open(self.fake + ".new", "w") as f:
            f.write(text)
        os.replace(self.fake + ".new", self.fake)

    def start(self, *a):
        o = subprocess.run([self.rk, "start"] + list(a), env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True).stdout
        m = re.search(r"^JOB (\S+)", o, re.M)
        return m.group(1) if m else o

    def recs(self):
        d, out = os.path.join(self.env["MPK_RUNKIT_HOME"], "jobs"), []
        for fn in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if fn.endswith(".json") and not fn.endswith(".env.json"):
                try:
                    out.append(json.load(open(os.path.join(d, fn))))
                except ValueError:
                    pass
        return out

    def rec(self, jid):
        return [r for r in self.recs() if r["id"] == jid][0]

    def state(self, jid):
        return self.rec(jid)["state"]

    def looks(self, jid):
        try:
            return os.path.getsize(os.path.join(self.env["MPK_RUNKIT_HOME"], "jobs", jid + ".looks"))
        except OSError:
            return 0

    def looked(self, *jids):
        """Wait until every one of these jobs has looked again, twice (the first look may have begun before): after that,
        "still queued" and "still running" are what the program decided knowing what the test did last."""
        marks = [self.looks(j) for j in jids]
        return self.until(lambda: all(self.looks(j) >= m + 2 or self.state(j) == "finished" for j, m in zip(jids, marks)))

    def held(self, name):
        """A command that runs until release(name): no job ends while the test still asks about it."""
        return ["sh", "-c", 'while [ ! -e "$0" ]; do sleep 0.1; done', os.path.join(self.dir, name + ".go")]

    def release(self, name):
        open(os.path.join(self.dir, name + ".go"), "w").close()

    def until(self, f, limit=NEVER):
        """The state f() must come. The limit is only against hanging: when it passes, the state never came."""
        end = time.time() + limit
        while time.time() < end:
            if f():
                return True
            time.sleep(0.1)
        return bool(f())

    def text(self, *a):
        return subprocess.run([self.rk] + list(a), env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True).stdout

    def close(self):
        """Ends every process this box started, supervisors first."""
        for r in self.recs():
            if r["state"] in ("queued", "running", "lost"):
                for p, g in ((r.get("waiter"), False), (r.get("pgid"), True)):
                    if p:
                        try:
                            (os.killpg if g else os.kill)(p, signal.SIGKILL)
                        except OSError:
                            pass
        self.text("jobs")       # looking is what turns the killed ones into `lost`: no record stays "running"


def live(f, faults):
    boxes = []

    def box(**kw):
        boxes.append(Box(faults, **kw))
        return boxes[-1]
    try:
        return f(box)
    finally:
        for b in boxes:
            b.close()


GPU5 = ("--class", "gpu", "--kind", "gputest", "--need-mb", "2000")


def race(box):
    """20 supervisors ask at the same moment; 2000 MB each (2328 with the margin): 5 fit in the
    13312 MB of available memory above the floor."""
    b = box()
    ps = [subprocess.Popen([b.rk, "run"] + list(GPU5) + ["--", "sleep", "3600"], env=b.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for _ in range(20)]
    b.until(lambda: len(b.recs()) == 20 and sum(r["state"] == "running" for r in b.recs()) >= 5)
    b.looked(*[r["id"] for r in b.recs() if r["state"] == "queued"])
    n = sum(r["state"] == "running" for r in b.recs())
    b.close()
    for p in ps:
        p.wait()
    return n == 5, n


def dead(box):
    """Supervisor killed: the job still runs and keeps its share. Job gone too: the share is free."""
    b = box()
    a = b.start("--class", "gpu", "--kind", "one", "--need-mb", "9000", "--", "sleep", "3600")
    c = b.start("--class", "gpu", "--kind", "two", "--need-mb", "9000", "--", "sleep", "3600")
    first = b.state(a) == "running" and b.state(c) == "queued"
    ra = b.rec(a)
    os.kill(ra["waiter"], signal.SIGKILL)
    b.looked(c)
    kept = b.state(c) == "queued"
    os.killpg(ra["pgid"], signal.SIGKILL)
    freed = b.until(lambda: b.state(c) == "running")
    return first and kept and freed, (first, kept, freed)


def foreign(box):
    b = box()
    a = b.start(*(GPU5 + ("--", "sleep", "3600")))
    b.mem("memsize_mb=24576,wired_mb=19500,avail_mb=3000,gpu_limit_mb=16384,gpu_inuse_mb=0,foreign_mb=21500,ncpu=15")
    c = b.start(*(GPU5 + ("--", "sleep", "3600")))
    b.looked(c)
    waits = b.state(c) == "queued" and "other job running" in b.rec(c)["waiting"] and b.state(a) == "running"
    b.mem("memsize_mb=24576,wired_mb=3072,avail_mb=15360,gpu_limit_mb=16384,gpu_inuse_mb=0,foreign_mb=5000,ncpu=15")
    return waits and b.until(lambda: b.state(c) == "running"), (waits, b.rec(c)["waiting"])


def shown(box):
    """timing alone; `runkit jobs` names the blocker and since when; old and new classes respect each other."""
    b = box()
    a = b.start("--class", "gpu", "--kind", "corr", "--need-mb", "500", "--", *b.held("a"))
    t = b.start("--class", "timing", "--drain-max", "0", "--kind", "bench", "--need-mb", "500", "--", *b.held("t"))
    c = b.start("--class", "cpu", "--kind", "lint", "--need-mb", "500", "--cores", "1", "--", "true")
    s = b.start("--class", "check", "--slots", "2", "--", "true")
    txt = b.text("jobs")
    line = [l for l in txt.splitlines() if l.startswith(c)][0]
    said = t in line and a in line and "since" in line and "no known duration" in line and "reserved mem=678MB" in txt and "ROOM " in txt
    b.release("a")
    alone = b.until(lambda: b.state(t) == "running") and b.looked(c, s) and b.state(c) == "queued" and b.state(s) == "queued"
    b.release("t")
    end = b.until(lambda: all(b.state(x) == "finished" for x in (a, t, c, s)))
    prof = b.text("jobs", "--profiles")
    return said and alone and end and "PROFILE bench" in prof, (said, alone, end, line, prof)


def easy(box):
    """The plain command: no class, slots or number. One answer line, the same in --json, and every refusal has its fix."""
    b = box()
    run = lambda *a: subprocess.run([b.rk, "start"] + list(a), env=b.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    one = run("--", "sleep", "3600").stdout
    two = json.loads(run("--json", "--", "perl", "-e", "sleep 61").stdout)
    first = two["waiting_for"] and one.startswith("STARTED ")
    same = two["answer"].startswith("WAITING " + two["id"]) and two["waiting_for"][0] in two["answer"] and "expected start unknown" in two["answer"]
    big = run("--need-mb", "90000", "--", "true")
    typo = run("--need", "5", "--", "true")
    none = run()
    fixes = big.returncode == 7 and big.stdout.startswith("REFUSED ") and "Fix: " in big.stdout and "--need-mb" in big.stdout and \
        typo.returncode == 2 and "use --need-mb" in typo.stdout and "Fix: runkit start -- COMMAND" in none.stdout
    b.mem("memsize_mb=24576,wired_mb=3072,avail_mb=2500,gpu_limit_mb=16384,gpu_inuse_mb=0,foreign_mb=5000,ncpu=15")
    full = run("--need-mb", "4000", "--", "true").stdout.splitlines()[0]
    return first and same and fixes and "close one that uses at least" in full, (one, two["answer"], big.stdout, typo.stdout, full)


def nested(box):
    """A job that calls runkit again does not wait for itself."""
    b = box()
    a = b.start("--class", "timing", "--kind", "outer", "--", b.rk, "run", "--class", "gpu", "--kind", "inner", "--", "true")
    return b.until(lambda: b.state(a) == "finished") and b.rec(a)["outcome"] == "ok", b.recs()


def exceeds(box):
    """A job above its reservation: said, reservation raised, profile updated while it still runs."""
    b = box()
    b.mem(open(b.fake).read() + ",use_grower=9000")
    a = b.start("--class", "gpu", "--kind", "grower", "--need-mb", "1000", "--", "sleep", "3600")
    up = b.until(lambda: b.rec(a).get("over"))
    c = b.start("--class", "gpu", "--kind", "next", "--need-mb", "7000", "--", "sleep", "3600")
    return bool(up) and "ABOVE ITS RESERVATION" in b.text("jobs") and "peak=9000MB" in b.text("jobs", "--profiles") and \
        b.state(c) == "queued", (up, b.state(c))


def guard(box):
    """Wired memory runs out under two jobs: one stops with 76, the other goes on."""
    b = box(MPK_RUNKIT_JOBS_GUARD_GAP_S="600")     # a test that stalls must not outlast the pause between two stops
    a = b.start("--class", "gpu", "--kind", "old", "--need-mb", "2000", "--", "sleep", "3600")
    c = b.start("--class", "gpu", "--kind", "young", "--need-mb", "2000", "--", "sleep", "3600")
    b.mem("memsize_mb=24576,wired_mb=23000,avail_mb=300,gpu_limit_mb=16384,gpu_inuse_mb=0,foreign_mb=5000,ncpu=15")
    hit = b.until(lambda: b.state(c) == "finished")
    b.looked(a)             # still low: the other one must give the memory time to come back
    b.mem("memsize_mb=24576,wired_mb=9000,avail_mb=9000,gpu_limit_mb=16384,gpu_inuse_mb=0,foreign_mb=5000,ncpu=15")
    b.looked(a)
    return hit and b.rec(c)["exit"] == 76 and b.rec(c)["outcome"] == "wired-guard" and b.state(a) == "running", (hit, b.state(a), b.rec(c)["exit"])


def stands_still(box):
    """Two that grow together: the younger is stopped with SIGSTOP, goes on when the older has ended, and ends well. The time it stood still is told."""
    b = box()
    fake = open(b.fake).read()
    a = b.start("--class", "cpu", "--kind", "elder", "--need-mb", "7000", "--cores", "1", "--", *b.held("a"))
    c = b.start("--class", "cpu", "--kind", "younger", "--need-mb", "4500", "--cores", "1", "--", *b.held("c"))
    both = b.until(lambda: b.state(a) == b.state(c) == "running")
    b.mem(fake.replace("avail_mb=15360", "avail_mb=6348") + ",use_elder=4000,use_younger=200")
    still = b.until(lambda: b.rec(c).get("held_mem"))
    stat = lambda: subprocess.run(["ps", "-o", "stat=", "-p", str(b.rec(c)["pid"])], stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()[:1]
    stopped = b.until(lambda: stat() == "T") if still else False
    first = b.rec(a).get("held_mem") == "" and b.state(a) == "running"
    b.release("c")
    b.release("a")
    b.until(lambda: b.state(a) == "finished")
    b.mem(fake)
    end = b.until(lambda: b.state(c) == "finished")
    return both and still and stopped and first and end and b.rec(c)["outcome"] == "ok" and b.rec(a)["outcome"] == "ok", (both, still, stopped, first, end, b.rec(c)["outcome"])


def makes_room(box):
    """Both have grown over what was known and no order is left: the older said --again, so it ends and not the younger, is queued once more under
    its own id, runs again and ends well. Without --again the younger ends with 77 and its command has run once."""
    b, runs = two_too_large(box, "--again")
    c = b.jobs[0]
    again = b.until(lambda: b.rec(c).get("again"))
    b.mem(b.plenty)
    b.release("c")                              # while the other one is over what was known of it, nothing starts a second time
    twice_ = b.until(lambda: runs("a") == 2)
    b.release("a")
    end = b.until(lambda: b.state(b.jobs[0]) == b.state(b.jobs[1]) == "finished")
    log = "queued once more" in open(os.path.join(b.env["MPK_RUNKIT_HOME"], "jobs", c + ".log")).read()
    return again and twice_ and end and log and runs("c") == 1 and [b.rec(j)["outcome"] for j in b.jobs] == ["ok", "ok"], (again, twice_, end, log, runs("c"), [b.rec(j)["outcome"] for j in b.jobs])


def two_too_large(box, *first):
    """Two running jobs over all that was known, no order left. Each writes a line when it starts: runs(name) counts them."""
    b = box()
    b.plenty = open(b.fake).read()
    cmd = lambda n: ["sh", "-c", 'echo x >> "$1"; while [ ! -e "$0" ]; do sleep 0.1; done', os.path.join(b.dir, n + ".go"), os.path.join(b.dir, n + ".runs")]
    b.jobs = [b.start("--class", "cpu", "--kind", "elder", "--need-mb", "5000", "--cores", "1", *(list(first) + ["--"] + cmd("a"))),
              b.start("--class", "cpu", "--kind", "younger", "--need-mb", "5000", "--cores", "1", "--", *cmd("c"))]
    runs = lambda n: len(open(os.path.join(b.dir, n + ".runs")).readlines()) if os.path.exists(os.path.join(b.dir, n + ".runs")) else 0
    b.until(lambda: runs("a") == runs("c") == 1)
    b.mem(b.plenty.replace("avail_mb=15360", "avail_mb=2600") + ",use_elder=6000,use_younger=6000")
    return b, runs


def runs_once(box):
    """Nobody said that the command may run twice: it ends with 77 and says why, and it is not started again when there is room."""
    b, runs = two_too_large(box)
    c = b.jobs[1]
    b.until(lambda: b.state(c) == "finished" or b.rec(c).get("again"))
    b.mem(b.plenty)
    b.release("c")
    b.release("a")
    b.until(lambda: b.state(b.jobs[0]) == b.state(c) == "finished")
    r = b.rec(c)
    return (r["outcome"], r["exit"], runs("c"), runs("a")) == ("no-room", 77, 1, 1) and "--again" in r["reason"], (r["outcome"], r["exit"], runs("c"), r["reason"])


def two_questions(box):
    """--no-hold and an experiment are not stopped for memory, --no-yield alone is; `runkit jobs` says it, and so does the record."""
    b = box()
    exp = os.path.join(b.dir, "runkit-experiment")
    with open(exp, "w") as f:
        f.write('while [ ! -e "$1" ]; do sleep 0.1; done\n')
    st = lambda k, *a: b.start("--class", "cpu", "--kind", k, "--need-mb", "300", "--cores", "1", *a)
    go = os.path.join(b.dir, "x.go")
    a = st("window", "--no-hold", "--", *b.held("x"))
    c = st("alone", "--no-yield", "--", *b.held("x"))
    d = st("series", "--", "sh", "-c", 'sh "$0" "$1"; true', exp, go)
    b.until(lambda: b.rec(d).get("no_hold"), 60)
    b.looked(a, c, d)
    got = [b.rec(j).get("no_hold") for j in (a, c, d)]
    lines = b.text("jobs").splitlines()
    said = ["never held still" in " ".join(l for l in lines if l.startswith(j)) for j in (a, c, d)]
    b.release("x")
    return got == ["--no-hold", "", "an experiment runs in it"] and said == [True, False, True], (got, said)


def no_hold_runs_on(box):
    """The younger said --no-hold: when the peaks meet the older one stands still, not this one."""
    b = box()
    fake = open(b.fake).read()
    a = b.start("--class", "cpu", "--kind", "elder", "--need-mb", "7000", "--cores", "1", "--", *b.held("a"))
    c = b.start("--class", "cpu", "--kind", "younger", "--need-mb", "4500", "--cores", "1", "--no-hold", "--", *b.held("c"))
    b.until(lambda: b.state(a) == b.state(c) == "running")
    b.mem(fake.replace("avail_mb=15360", "avail_mb=6348") + ",use_elder=4000,use_younger=200")
    b.until(lambda: b.rec(a).get("held_mem") or b.rec(c).get("held_mem"))
    b.looked(a, c)
    got = (bool(b.rec(a).get("held_mem")), bool(b.rec(c).get("held_mem")))
    b.mem(fake)
    b.release("a")
    b.release("c")
    return got == (True, False), got


def orphans(both_leashes):
    def f(box):
        """The supervisor of a job that stands still is killed (and its leash with it, or all the others too): the job goes on."""
        b = box()
        fake = open(b.fake).read()
        a = b.start("--class", "cpu", "--kind", "elder", "--need-mb", "7000", "--cores", "1", "--", *b.held("a"))
        c = b.start("--class", "cpu", "--kind", "younger", "--need-mb", "4500", "--cores", "1", "--", *b.held("c"))
        b.until(lambda: b.state(a) == b.state(c) == "running")
        b.mem(fake.replace("avail_mb=15360", "avail_mb=6348") + ",use_elder=4000,use_younger=200")
        r = b.rec(c)
        stat = lambda: subprocess.run(["ps", "-o", "stat=", "-p", str(r["pid"])], stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()[:1]
        r = b.rec(c)
        stopped = b.until(lambda: stat() == "T")
        sups = [b.rec(c)["waiter"]]
        if both_leashes:
            rows = subprocess.run(["ps", "-axo", "pid=,ppid="], stdout=subprocess.PIPE, universal_newlines=True).stdout.split("\n")
            kids = [int(x.split()[0]) for x in rows if x.split()[1:] == [str(sups[0])] and int(x.split()[0]) != r["pid"]]
            sups = kids + sups
        else:
            sups.append(b.rec(a)["waiter"])         # nobody is left who looks at the queue: only the leash can do it
        for p in sups:
            try:
                os.kill(p, signal.SIGKILL)
            except ProcessLookupError:          # a `ps` that the supervisor had started and that is over
                pass
        gone = b.until(lambda: stat() not in ("T", ""), 60)
        b.release("a")
        b.release("c")
        return stopped and gone, (stopped, gone, stat())
    return f


def passes(box):
    """A large job waits for the first one; a small one of unknown length that comes later starts at once, and with starve_s passed it does not."""
    out = []
    for starve in ("3600", "0"):
        b = box(MPK_RUNKIT_SCHED_PASS_S="0", MPK_RUNKIT_SCHED_STARVE_S=starve)
        a = b.start("--class", "cpu", "--kind", "first", "--need-mb", "9000", "--cores", "1", "--", *b.held("a"))
        c = b.start("--class", "cpu", "--kind", "large", "--need-mb", "11800", "--cores", "1", "--", "true")
        d = b.start("--class", "cpu", "--kind", "small", "--need-mb", "300", "--cores", "1", "--", *b.held("d"))
        b.looked(c, d)
        out.append((b.state(a), b.state(c), b.state(d)))
    return out == [("running", "queued", "running"), ("running", "queued", "queued")], out


def wide_cores(prio, **env):
    """7 + 6 of 15 cores run (17.25 may be booked). A job of 7 waits; one of 3 that comes later would fit now."""
    def f(box):
        b = box(**env)
        job = lambda k, n, *a: b.start("--class", "cpu", "--kind", k, "--need-mb", "300", "--cores", str(n), *(list(a) + ["--"] + b.held(k)))
        a, c = job("one", 7), job("two", 6)
        b.until(lambda: b.state(a) == b.state(c) == "running")
        w = job("wide", 7, "--priority", str(prio))
        d = job("narrow", 3)
        b.looked(w, d)
        before = (b.state(w), b.state(d))
        b.release("one")
        got = b.until(lambda: b.state(w) == "running")
        return before == ("queued", "queued") and got, (before, got)
    return f


def wide_away(box):
    """The wide job yields to a program that a person has opened: it holds no cores meanwhile."""
    b = box()
    name = "app%d" % os.getpid()
    app = os.path.join(b.dir, name)
    os.symlink("/bin/sleep", app)
    job = lambda k, n, *a: b.start("--class", "cpu", "--kind", k, "--need-mb", "300", "--cores", str(n), *(list(a) + ["--"] + b.held(k)))
    a, c = job("one", 7), job("two", 6)
    b.until(lambda: b.state(a) == b.state(c) == "running")
    w = job("wide", 7, "--priority", "5", "--yield-to", name)
    b.looked(w)                                     # it has asked for its cores
    pid = int(subprocess.run(["sh", "-c", '"$0" 300 > /dev/null 2>&1 & echo $!', app], stdout=subprocess.PIPE, universal_newlines=True).stdout)
    try:
        b.until(lambda: "stands still" in (b.rec(w).get("waiting") or ""), 30)
        d = job("narrow", 3)
        ran = b.until(lambda: b.state(d) == "running", 20)
        return ran and b.state(w) == "queued", (ran, b.state(w), b.rec(w).get("waiting"), b.rec(d).get("waiting"))
    finally:
        os.kill(pid, signal.SIGKILL)


def wide_measured(box):
    """The wide job is held back by a measured run: it leaves the plan."""
    b = box()
    job = lambda k, n, *a: b.start("--class", "cpu", "--kind", k, "--need-mb", "300", "--cores", str(n), *(list(a) + ["--"] + b.held(k)))
    a, c = job("one", 7), job("two", 6)
    b.until(lambda: b.state(a) == b.state(c) == "running")
    w = job("wide", 7, "--priority", "5")
    b.looked(w)
    asked = b.rec(w).get("asking")
    other = subprocess.Popen(["sleep", "300"])
    try:
        with open(os.path.join(b.env["MPK_RUNKIT_HOME"], "batch-hold"), "w") as f:
            f.write("%d\n" % other.pid)
        left = b.until(lambda: not b.rec(w).get("asking"), 30)
        return asked and left, (asked, left, b.rec(w).get("waiting"))
    finally:
        other.kill()
        other.wait()


def no_room_for_it(box):
    """Other programs hold the memory and no job of ours is in the way: the job ends with its own code and says so; what can never fit is refused at once."""
    b = box(MPK_RUNKIT_JOBS_NO_ROOM_S="1")
    b.mem("memsize_mb=24576,wired_mb=3072,avail_mb=5000,gpu_limit_mb=16384,gpu_inuse_mb=0,foreign_mb=15000,ncpu=15")
    a = b.start("--class", "cpu", "--kind", "big", "--need-mb", "9000", "--", "true")
    mark = os.path.join(b.dir, "never")
    never = b.start("--class", "cpu", "--kind", "huge", "--need-mb", "90000", "--after-mark", mark + ":done", "--", "true")
    at_once = b.state(never) == "finished" and b.rec(never)["exit"] == 78
    ended = b.until(lambda: b.state(a) == "finished")
    return at_once and ended and (b.rec(a)["outcome"], b.rec(a)["exit"]) == ("no-room", 77), (at_once, b.rec(a)["outcome"], b.rec(a)["exit"])


def a_small_lack_waits(box):
    """A job that lacks less than a tenth of its need is not ended after no_room_s, as one is that lacks more: it waits to
    its --wait-max, and starts when the memory comes back."""
    b = box(MPK_RUNKIT_JOBS_NO_ROOM_S="1")
    have = "memsize_mb=24576,wired_mb=3072,avail_mb=%d,gpu_limit_mb=16384,gpu_inuse_mb=0,foreign_mb=8000,ncpu=15"
    b.mem(have % 11700)                                      # 9000 MB with the margins is 10028; 9652 are to be had
    a = b.start("--class", "cpu", "--kind", "big", "--need-mb", "9000", "--wait-max", "60", "--", "true")
    far = b.start("--class", "cpu", "--kind", "bigger", "--need-mb", "12000", "--wait-max", "60", "--", "true")
    gone = b.until(lambda: b.state(far) == "finished") and b.rec(far)["outcome"] == "no-room"      # begun after it, lacks more, and is ended: so no_room_s is over
    waiting = gone and b.state(a) == "queued"
    b.mem(have % 14000)
    ran = b.until(lambda: b.state(a) == "finished")
    return waiting and ran and b.rec(a)["outcome"] == "ok", (waiting, b.rec(a)["outcome"], b.rec(a).get("exit"))


def gpu_void(box):
    """The GPU restarted while two jobs ran: the one that used it ends VOID (79), the build beside it is only told."""
    b = box(MPK_RUNKIT_GPULOG="1")
    log = os.path.join(b.dir, "log.txt")
    with open(log, "w") as f:
        f.write("Timestamp               Ty Process[PID:TID]\n2026-12-26 22:00:00.000 Df kernel[0:1] GPURestartBegin\n")
    b.env["MPK_RUNKIT_GPULOG_CMD"] = "sh -c 'cat %s' x" % log
    a = b.start("--class", "gpu", "--kind", "draws", "--need-mb", "500", "--", "true")
    c = b.start("--class", "cpu", "--kind", "builds", "--need-mb", "500", "--", "true")
    b.until(lambda: b.state(a) == b.state(c) == "finished")
    w = subprocess.run([b.rk, "wait", "--job", a], env=b.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    got = (b.rec(a)["outcome"], b.rec(a)["exit"], b.rec(c)["outcome"], b.rec(c).get("gpu_restarts"), w.returncode != 0, "VOID" in w.stdout)
    return got == ("void", 79, "ok", 1, True, True), (got, w.stdout[-300:])


def told(box):
    """A kind that looks like a known one with a tag is named; a machine that is half free while jobs wait says why they wait."""
    b = box(MPK_RUNKIT_JOBS_WAIT_MIN="0")
    a = b.start("--class", "cpu", "--kind", "gate-tests", "--need-mb", "300", "--", "sh", "-c", "sleep 1")
    b.until(lambda: b.state(a) == "finished")
    c = b.start("--class", "cpu", "--kind", "gate-tests-v2-9f3a1c7", "--need-mb", "300", "--", *b.held("c"))
    d = b.start("--class", "timing", "--drain-max", "0", "--kind", "bench", "--need-mb", "300", "--", "true")
    b.looked(d)
    log = open(os.path.join(b.env["MPK_RUNKIT_HOME"], "jobs", c + ".log")).read()
    rep = b.text("jobs", "--report")
    return "looks like `gate-tests`" in log and "half the machine is free" in rep and "1 wait" in rep and d in rep, (log[-300:], rep[-400:])


def red_recorded(box):
    """Real jobs: how each ended is in the profile; two red ones make the declared need known, a timed out one does not."""
    b = box(MPK_RUNKIT_SCHED_RED_MIN_S="0")
    run = lambda kind, *a: b.until(lambda j=b.start(*(("--class", "gpu", "--kind", kind, "--need-mb", "2650") + a)): b.state(j) == "finished")
    for _ in range(2):
        run("redkind", "--", "sh", "-c", "sleep 2; exit 1")
        run("cutkind", "--timeout", "2", "--", "sleep", "3600")
    ends = sorted((r["kind"], r.get("measured", {}).get("full"), r["exit"]) for r in b.recs())
    a = b.start("--class", "gpu", "--kind", "redkind", "--need-mb", "2650", "--", "sleep", "3600")
    c = b.start("--class", "gpu", "--kind", "cutkind", "--need-mb", "2650", "--", "sleep", "3600")
    b.until(lambda: b.rec(a).get("reserve") and b.rec(c).get("reserve"))
    got = [(b.rec(j).get("reserve") or {}).get("basis") for j in (a, c)]
    return got == ["declared, 2 red runs measured", "declared"] and "declared, 2 red runs measured" in b.text("jobs"), (got, ends)


def idle(box):
    """No CPU, but the GPU works for it, or it runs one child after another: not idle. A loop that only sleeps: idle.
    No job ends by itself and nothing is judged by how long it took: the test waits until the hung one is judged. Its loop starts a
    `sleep` every 30 s and needs 12 quiet ones: with one a second a slow Mac's own cost of starting it may pass for work (CI, macOS 15)."""
    b = box(MPK_RUNKIT_JOBS_IDLE_POLL="0.5")
    g = os.path.join(b.dir, "gpu.txt")
    open(g, "w").close()
    b.env["MPK_RUNKIT_GPU_TIMES_FAKE"] = g
    opt = ("--class", "gpu", "--need-mb", "100", "--idle-min", "0.2", "--kill-idle")
    a = b.start(*(opt + ("--kind", "gpuwork", "--", "sleep", "3600")))
    pid, done = b.rec(a)["pid"], threading.Event()

    def gpu_works():            # from the start of `a` on: the starts of the other two can take long on a slow machine
        ns = 0
        while not done.is_set():
            ns += int(2e8)
            with open(g + ".new", "w") as f:
                f.write("%d %d\n" % (pid, ns))
            os.replace(g + ".new", g)
            done.wait(0.2)

    w = threading.Thread(target=gpu_works)
    w.start()
    try:
        c = b.start(*(opt + ("--kind", "children", "--", "bash", "-c", "while :; do perl -e 'select(undef,undef,undef,0.9)'; done")))
        d = b.start(*(opt + ("--kind", "hung", "--", "bash", "-c", "while :; do sleep 30; done")))
        judged = b.until(lambda: b.state(d) == "finished")
        b.looked(a, c)          # the other two, started before it, are looked at again
        s = [b.state(x) for x in (a, c, d)]
    finally:
        done.set()
        w.join()
    note = (s, [b.rec(x).get("outcome") for x in (a, c, d)], "" if judged else "the judgment of the hung job never came")
    return s == ["running", "running", "finished"] and b.rec(d)["outcome"] == "idle-killed", note


def lock_idle(box):
    """The stall rule of runkit-lock: GPU time of the holder's tree is progress; without it the same holder is stalled."""
    b = box()
    g = os.path.join(b.dir, "gpu.txt")
    code = """
import os, subprocess, sys, time
sys.path.insert(0, sys.argv[1]); import runkit_lock as L
p = subprocess.Popen(["perl", "-e", "sleep 30"]); lock = sys.argv[3]
rec = dict(lock=lock, pid=os.getpid(), pgid=0, start=time.time(), stall_s=5, max_hold_s=0)
def look(ns, t):
    open(sys.argv[2], "w").write("%d %d\\n" % (p.pid, ns)); return L.verdict(rec, t=t)[0]
t = time.time(); a = [look(0, t), look(10**9, t + 4), look(2 * 10**9, t + 8), look(2 * 10**9, t + 14)]
p.kill(); print(a)
"""
    o = subprocess.run([sys.executable, "-c", code, os.path.join(os.path.dirname(b.rk), "..", "lib"), g, os.path.join(b.dir, "l")],
                       env=dict(b.env, MPK_RUNKIT_GPU_TIMES_FAKE=g), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True).stdout
    return "['', '', '', 'stall']" in o, o


JB = "lib/runkit_jobs.py"
LIVE = {
    "race": [("20 starts at once: exactly the 5 that fit", race, [(JB, "fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n                os.ftruncate", "os.ftruncate"),
              (JB, "            waiting, running, w = decision_state(st)\n", "            waiting, running, w = decision_state(st)\n            waiting = [q for q in waiting if q['id'] == j['id']]\n            time.sleep(1)\n")])],
    "dead": [("a killed job frees its share, an orphan keeps it", dead, [(JB, 'if up or sched.same_process(r.get("pid"), r.get("pid_start")):', "if True:")])],
    "foreign": [("a foreign program that grows holds the next start, and its end frees it", foreign,
                 [(JB, '    snap = dict(mem.snapshot(), ncpu=sched.ncpu())\n', '    snap = dict(mem.snapshot(), ncpu=sched.ncpu(), wired=3 << 30, avail=15 << 30)\n')])],
    "misc": [("a red run of a real job counts, a timed out one does not", red_recorded,
              [("lib/runkit_jobs.py", "watch.end(sched.how_it_ended(", 'watch.end("cut" or sched.how_it_ended(')]),
             ("timing alone among old and new classes; `runkit jobs` names who blocks and since when", shown,
              [(JB, "self._flock(\"heavy\", self.lock, fcntl.LOCK_EX if timing else fcntl.LOCK_SH)", "True")]),
             ("the plain command: one answer line, the same in JSON, a fix in every refusal", easy,
              [(JB, 'return s + (". Fix: " + fix if fix else "")', "return s")]),
             ("a job inside a job does not wait for itself", nested, [(JB, "outer_job() if foreground", "None if foreground")])],
    "guard": [("a job above its reservation raises it and its profile", exceeds, [(JB, 'if m.peak > first:\n            self', 'if False:\n            self'), ("lib/runkit_book.py", "    if peak > first: ", "    if False: ")]),
              ("the wired guard stops one job, not all", guard, [(JB, "rank * 4.0", "0"), (JB, "< gap_s for r in all_recs()", "< 0 for r in all_recs()")])],
    "peaks": [("no later job takes the cores of a waiting wide one of higher priority", wide_cores(5),
               [(JB, 'prio=r.get("priority") or 0, queued_at=r["queued_at"])',
                 'prio=0, queued_at=r["queued_at"])')]),
              ("at equal priority the same after cores_wait_s", wide_cores(0, MPK_RUNKIT_SCHED_CORES_WAIT_S="0"),
               [("lib/runkit_sched.py", 'cores_wait_s=g("cores_wait_s", 120),', 'cores_wait_s=120,')]),
              ("a wide job that yields to a program holds no cores", wide_away, [(JB, "self.job.set(asking=False, gate=False)", "self.job.set(gate=False)")]),
              ("nor one that a measured run holds back", wide_measured, [(JB, "                j.set(asking=False)     # out", "                pass     # out")]),
              ("a small job passes a large one that waits, for a time", passes, [("lib/runkit_sched.py", "if small(q, w, st) and", "if False and")]),
              ("the younger stands still while the older reaches its peak", stands_still, [(JB, "yields.memory = watch.hold", "pass")]),
              ("ended to make room: the one that may run again, and it ends well", makes_room, [(JB, 'job["may_again"] and not job["again"]:', "False:")]),
              ("nobody said that it may run twice: it ends with 77", runs_once, [(JB, 'job["may_again"] and not job["again"]:', 'not job["again"]:')])],
    "still": [("--no-hold and experiments are never held still, and it is said", two_questions, [(JB, "                if runkit_yield.is_experiment(x[0]):", "                if False:")]),
              ("--no-hold: the older one stands still instead", no_hold_runs_on, [(JB, '("timing", "measured") and not r.get("no_hold")', '("timing", "measured")')]),
              ("the supervisor of a held job dies: its leash lets it go on", orphans(False), [("lib/runkit_end.py", "            os.kill(p, signal.SIGCONT)", "            pass")]),
              ("supervisor and leash of a held job die: whoever looks lets it go on", orphans(True), [(JB, "    if not led:\n        let_go(r)\n", "")]),
              ],
    "room": [
              ("no room: ends with 77; never any room: refused when it is handed in", no_room_for_it, [(JB, "clock() - full_since >= no_room_s", "False")]),
              ("a small lack of memory waits instead of ending", a_small_lack_waits, [(JB, " and not why.near else None", " else None")]),
              ("a restart of the GPU voids the jobs that used it", gpu_void, [(JB, '("measured", "timing", "gpu") or used_gpu(job)', '("measured", "timing")')]),
              ("a renamed kind and a half free machine are told", told, [(JB, "        if near:\n", "        if False:\n")])],
    "idle": [("GPU work and changing children are activity, sleeping is not", idle, [("lib/runkit_sched.py", "busy = other or wants_core", "busy = wants_core")]),
             ("runkit-lock: GPU work is progress for the stall rule", lock_idle,
              [("lib/runkit_lock.py", "    elif doing_more(hb, members - {root}, tab):", "    elif False:")])],
}


def main(a):
    os.makedirs(WORK, exist_ok=True)
    if a[:1] == ["plan"]:
        for name, f, faults in PLAN:
            twice(name, f, faults, lambda f, x: f(module(x)))
    elif len(a) == 2 and a[0] == "live" and a[1] in LIVE:
        for name, f, faults in LIVE[a[1]]:
            twice(name, f, faults, live)
    else:
        sys.stderr.write(__doc__ + "\n")
        return 2
    print("SCHED %s: %d passed, %d failed" % (" ".join(a), passed, failed))
    return 1 if failed else 0


sys.exit(main(sys.argv[1:]))
