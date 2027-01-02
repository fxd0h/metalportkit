#!/usr/bin/env python3
"""Tests of what a running job books and who stands still (lib/runkit_book.py). Pure: a made-up machine and a made-up clock.

Every rule is tried on the code and on a copy with a seeded fault, which must fail. `test_book.py mixes N` plays N random mixes."""
import os, random, sys
HERE = os.path.dirname(os.path.realpath(__file__))
LIB = os.path.join(os.path.dirname(HERE), "lib", "runkit_book.py")
SRC = open(LIB).read()
MIB, GB = 1 << 20, 1024
ST = dict(margin_pct=10, margin_mb=128, hold_step_mb=1024, hold_idle_s=30, slow=0.7)
passed = failed = 0


def ok(name, good, note=""):
    global passed, failed
    passed, failed = passed + bool(good), failed + (not good)
    print("%s book: %s%s" % ("ok  " if good else "FAIL", name, "" if good else "  -- %s" % (note,)), flush=True)


def module(faults=()):
    s = SRC
    for old, new in faults:
        assert s.count(old) == 1, "the fault does not match the code once: %r (%d)" % (old, s.count(old))
        s = s.replace(old, new)
    ns = {"__name__": "book_under_test"}
    exec(compile(s, "runkit_book.py", "exec"), ns)
    return type("B", (), {k: staticmethod(v) if callable(v) else v for k, v in ns.items()})


class Job(object):
    """shape: [(share of the run, share of the peak)], straight lines between; known: the peak its kind is known for."""
    def __init__(self, name, peak, secs, at=0.0, shape=((0, .05), (.7, 1), (1, 1)), known=None, curves=True, may_hold=True, lock_of=None):
        self.id, self.peak, self.secs, self.at, self.shape, self.may_hold = name, peak, secs, at, shape, may_hold
        self.known, self.lock_of = known or peak, lock_of           # lock_of: a job that must have ended before this one goes on
        self.was = shape                # the shape of the recorded runs; this one may differ
        self.with_curves, self.started, self.ended, self.again = curves, None, None, 0
        self.gave_up = False
        self.reset()

    def reset(self):
        self.age, self.top, self.held, self.quiet = 0.0, 0, False, 0.0

    def mem(self, age=None, peak=None, shape=None):
        x, p = min(1.0, (self.age if age is None else age) / self.secs), peak or self.peak
        shape = shape or self.shape
        for (a, u), (b, v) in zip(shape, shape[1:]):
            if a <= x <= b:
                return p * (u + (v - u) * (x - a) / max(1e-9, b - a))
        return p * shape[-1][1]


def recorded(B, j, slower=1.0):
    c, t = B.Curve(), 0.0
    while t <= j.secs * slower:
        c.add(t, int(j.mem(t / slower, j.known, j.was)) * MIB)
        t += 1
    return c.record()


def play(B, jobs, room, until=100000.0, dt=1.0, start=None):
    """room: MB above the floor with no job running. -> dict(lowest: MB above the floor, held, ended, wrong)"""
    for j in jobs:
        j.curves = [recorded(B, j), recorded(B, j, 1.2)] if j.with_curves else []
        j.first = j.first0 = B.margin(j.known * MIB, ST)
    t, low, held, ended = 0.0, room, 0, 0
    while t < until and any(j.ended is None for j in jobs):
        run = [j for j in jobs if j.started is not None and j.ended is None]
        for j in run:
            stuck = j.lock_of is not None and j.lock_of.started is not None and j.lock_of.ended is None
            if not j.held and not stuck:
                j.age, j.quiet = j.age + dt, 0.0
            else:
                j.quiet += dt
            if j.age >= j.secs:
                j.ended = t
        run = [j for j in run if j.ended is None]
        for j in run:
            j.top = max(j.top, j.mem())
        free = room - sum(j.mem() for j in run)
        low = min(low, free)
        view = lambda j: dict(id=j.id, started=j.started, real=int(j.mem() * MIB), age=j.age, curves=j.curves, held=j.held, may_hold=j.may_hold, quiet_s=j.quiet, over=j.top * MIB > j.first0,
                              worst=B.worst_now(dict(first=j.first, basis="measured"), j.curves, int(j.mem() * MIB), int(j.top * MIB), j.age, 0, ST))
        vs = [view(j) for j in run]
        still, end = B.decide(vs, int(free * MIB), ST)
        for j in run:
            j.held = j.id in still
            held += j.held
        for j in run:
            if j.id == end:
                if j.again:                          # a second time: it ends for good and its owner is told
                    j.ended, j.gave_up = t, True
                j.started, j.again, ended = None, j.again + 1, ended + 1
                j.reset()
                j.first = max(j.first, B.margin(int(j.top * MIB), ST))
        if end is None:
            vs = [dict(v, held=j.held) for v, j in zip(vs, run)]
            for j in sorted((j for j in jobs if j.started is None and j.at <= t and (t % 3 < dt or start)), key=lambda j: j.at):
                q = dict(id=j.id, mem=j.first, worst=j.first, curves=j.curves, again=j.again)
                if (start if start and not j.again else B.may_start)(q, vs, int(free * MIB), ST):
                    free -= 1024 if start and not j.again else 0
                    j.started = t
                    vs.append(dict(q, started=t, real=0, age=0, held=False, may_hold=j.may_hold, quiet_s=0))
        t += dt
    return dict(lowest=round(low), held=held, ended=ended, undone=[j.id for j in jobs if j.ended is None], t=t)


# ------------------------------------------------------------------ the rules: f(B) -> (good, note)
PEAK_LATE = ((0, .1), (.8, .15), (.9, 1), (.95, .1), (1, .1))
PEAK_EARLY = ((0, .1), (.1, 1), (.2, .15), (1, .15))


def small_curve(B):
    c = B.Curve()
    for t in range(5000):
        c.add(t, (699 if t == 1733 else 5) * MIB)
    r = c.record()
    d = B.Curve()
    d.add(0, 5 * MIB); d.add(9, 1 * MIB)
    return len(r["mb"]) <= 48 and max(r["mb"]) == 699 and r["step"] * len(r["mb"]) >= 5000 and d.record()["mb"][3] == 5 and B.ahead(d.record(), 100) is None, r["step"]


def falls_with_age(B):
    """The build of 27 Dec: 9.8 GB in the middle, little after it. After the peak the rest is free; a slower machine does not fool it."""
    j = Job("b", 9800, 400, shape=((0, .02), (.3, .1), (.5, 1), (.6, .2), (1, .1)))
    cs = [recorded(B, j)]
    w = lambda age, use: B.worst_now(dict(first=B.margin(9800 * MIB, ST), basis="forced"), cs, use * MIB, 9800 * MIB if age > 200 else use * MIB, age, 0, ST) >> 20
    return w(20, 800) > 10000 and w(230, 5000) > 10000 and w(390, 900) < 3000, (w(20, 800), w(230, 5000), w(390, 900))


def highest_run(B):
    a, b = {"step": 10, "mb": [100, 100, 100]}, {"step": 10, "mb": [100, 5000, 100]}
    w = B.worst_now(dict(first=9000 * MIB, basis="measured"), [a, b, a], 90 * MIB, 90 * MIB, 5, 0, ST)
    return w == B.margin(5000 * MIB, ST), w >> 20


def no_curve(B):
    """Without a curve the known peak stays; a figure nobody measured is given back when it is far above the use."""
    f = lambda basis, age, flat: B.worst_now(dict(first=7278 * MIB, basis=basis), [], 1329 * MIB, 1490 * MIB, age, flat, ST, 60) >> 20
    return f("measured", 500, 500) == 7278 and f("forced", 127, 60) == 1862 and f("forced", 30, 30) == 7278 and f("declared", 127, 5) == 7278, f("forced", 127, 60)


def over_known(B):
    w = B.worst_now(dict(first=5000 * MIB, basis="measured"), [{"step": 1, "mb": [10]}], 6000 * MIB, 6000 * MIB, 50, 0, ST)
    return w == B.margin(6000 * MIB, ST), w >> 20


def bank(B):
    j = lambda i, real, worst: dict(id=i, started=0, real=real, worst=worst)
    return B.safe([j("a", 5, 9), j("b", 4, 12), j("c", 1, 14)], 4) and not B.safe([j("a", 5, 10), j("b", 4, 12)], 4) and B.safe([], 0), ""


def peaks_apart(B):
    """An early and a late peak of 10 GB run together in 14 GB; two late ones do not, and all end."""
    a, b = Job("a", 10000, 400, shape=PEAK_EARLY), Job("b", 10000, 400, at=1, shape=PEAK_LATE)
    r = play(B, [a, b], 14000)
    c, d = Job("c", 10000, 400, shape=PEAK_LATE), Job("d", 10000, 400, at=1, shape=PEAK_LATE)
    q = play(B, [c, d], 14000)
    return b.started < a.ended and not r["undone"] and r["lowest"] >= 0 and d.started > 30 and not q["undone"] and q["lowest"] >= 0, (b.started, a.ended, d.started, r, q)


ALWAYS = lambda q, js, free, st: free >= 2048 * MIB          # no rule but room for two steps


def youngest_waits(B):
    """Three started together against all advice: the oldest never stands still, nobody is ended, never under the floor."""
    js = [Job("j%d" % i, 9000, 300) for i in range(3)]
    r = play(B, js, 14000, start=ALWAYS)
    return r["lowest"] >= 0 and r["held"] > 0 and r["ended"] == 0 and js[0].ended <= 305 and not r["undone"], (r, js[0].ended)


def fast_growth(B):
    """The case of the replay of 27 Dec (54 MB under the floor): three grow by 900 MB between two looks. What they take until the next look is counted now."""
    j = lambda i, real, worst: dict(id=i, started=i, real=real * MIB, worst=worst * MIB)
    jobs, free, low = [j(1, 5000, 7000), j(2, 5000, 7000), j(3, 5000, 7000)], 2050, 2050
    for _ in range(3):
        still, end = B.decide([dict(x) for x in jobs], free * MIB, ST)
        for x in jobs:
            if x["id"] not in still and x["real"] < x["worst"]:
                g = min(900, (x["worst"] - x["real"]) // MIB)
                x["real"], free = x["real"] + g * MIB, free - g
        low = min(low, free)
    return low >= 0 and end is None, low


def over_the_peak(B):
    """One takes 1.5 times what its kind ever took: at most one other is ended and starts again; the floor holds."""
    js = [Job("old", 6000, 300), Job("wild", 9000, 300, known=6000), Job("young", 6000, 300)]
    r = play(B, js, 14000, start=ALWAYS)
    return r["lowest"] >= 0 and not r["undone"] and js[0].again == 0 and max(j.again for j in js) <= 1, (r, [j.again for j in js])


def no_way_out(B):
    """Two have grown so far that neither can reach its peak while the other stands still: the youngest is ended, the oldest goes on."""
    j = lambda i, t, real: dict(id=i, started=t, real=real * MIB, worst=9000 * MIB)
    still, end = B.decide([j("a", 1, 6000), j("b", 2, 6000)], 1500 * MIB, ST)
    return end == "b" and "b" in still, (still, end)


def whom_to_end(B):
    """One that may run again goes before a younger one that may not; one that may not stand still is not ended; the only one never."""
    j = lambda i, **k: dict(id=i, started=i, real=6000 * MIB, worst=9000 * MIB, **k)
    d = lambda *js: B.decide(list(js), 1500 * MIB, ST)[1]
    got = d(j(1), j(2, may_again=True), j(3)), d(j(1), j(2), j(3)), d(j(1), j(2), j(3, may_hold=False)), d(j(1), j(2, may_hold=False, may_end=True, may_again=True), j(3)), d(j(1))
    return got == (2, 3, 2, 2, None), got


def lock_held(B):
    """The oldest does no work, it may wait for a lock of the one that stands still: that one goes on after hold_idle_s, when there is room for a step."""
    j = lambda i, real, worst, **k: dict(id=i, started=i, real=real * MIB, worst=worst * MIB, **k)
    two = lambda quiet: [j(1, 4000, 9000, quiet_s=quiet), j(2, 4000, 9000, held=True, quiet_s=99)]
    a, b = B.decide(two(5), 6100 * MIB, ST), B.decide(two(31), 6100 * MIB, ST)
    c = B.decide(two(31), 5100 * MIB, ST)
    return a == ([2], None) and b == ([], None) and c == ([2], None), (a, b, c)


def timing_stays(B):
    j = lambda i, t, real, **k: dict(id=i, started=t, real=real * MIB, worst=9000 * MIB, **k)
    still, end = B.decide([j("a", 1, 3000), j("t", 2, 3000, may_hold=False)], 7000 * MIB, ST)
    return "t" not in still and end is None and still == ["a"], (still, end)


def mix(seed):
    r = random.Random(seed)
    room = r.choice((9000, 16000, 40000))
    shapes = (PEAK_LATE, PEAK_EARLY, ((0, .05), (.7, 1), (1, 1)), ((0, .05), (.3, .9), (.5, .2), (.8, 1), (1, .2)), ((0, .05), (.1, .9), (1, 1)))
    out = []
    for i in range(r.randint(3, 14)):
        peak, secs = r.choice((r.randint(50, 900), r.randint(900, int(room * .8 / 1.25)))), r.randint(20, 600)
        secs = max(secs, peak // 90)             # at most about 900 MB a second in the steepest shape
        out.append(Job("j%d" % i, peak, secs, at=r.randint(0, 300), shape=r.choice(shapes), curves=r.random() < .8))
    for j in out:                                # one in three goes another way than its recorded runs did
        if r.random() < .33:
            j.was = r.choice(shapes)
    if r.random() < .3:                          # one of them takes 1.5 times what its kind ever took
        w = r.choice(out)
        w.known = w.peak
        w.peak = min(int(w.peak * 1.5), int(room * .8))
        w.secs = max(w.secs, w.peak // 60)
    return room, out


def mixes(n, first=0):
    def f(B):
        bad, held, ended, late = [], 0, 0, 0
        for seed in range(first, first + n):
            room, js = mix(seed)
            r = play(B, js, room, start=ALWAYS if seed % 4 == 3 else None)      # every fourth: all start at once, against all advice
            held, ended = held + r["held"], ended + r["ended"]
            if r["lowest"] < 0 or r["undone"] or any(j.gave_up and j.peak <= j.known for j in js):      # only one that took more than known
                bad.append((seed, r["lowest"], r["undone"], max(j.again for j in js)))
        f.note = "%d mixes: %d s held still, %d ended and started again" % (n, held, ended)
        return not bad, (len(bad), bad[:6], f.note)
    return f


def lent(B):
    """What was not used is given back with a step left above the use; the figure given back to never creeps upward; nothing small is moved."""
    g = lambda claim, use, back=None: B.unused(claim * MIB, use * MIB, back * MIB if back else None, ST)
    got = (g(8928, 55) >> 20, g(8928, 55, 600), g(1079, 55, 1079), g(8928, 7900))
    return got[0] == 55 + 1024 and got[1] >> 20 == 600 and got[2] is None and got[3] is None, got


def back_in_line(B):
    """Two builds at once: the one that gave memory back and wants it again stands still, and is the one ended, not who got the room."""
    j = lambda i, started, real, most, **k: dict(id=i, started=started, real=real * MIB, worst=most * MIB, **k)
    a, b = j("a", 1, 3000, 8928, regrown=True), j("b", 2, 6000, 6728)
    held = B.decide([a, b], 952 * MIB, ST)
    stuck = B.decide([a, b], 10 * MIB, ST)
    return held == (["a"], None) and stuck == (["a", "b"], "a"), (held, stuck)


RULES = [
    ("what was not used for a while is given back", lent, [("small = min(small, back)", "pass")]),
    ("who takes back what it lent stands still first and is ended first", back_in_line, [('return (bool(j.get("regrown")),) + age_order(j)', "return age_order(j)"), ('(bool(j.get("regrown")), bool', "(False, bool")]),
    ("a curve stays small and keeps its peaks", small_curve, [("max(self.mb[k:k + 2])", "self.mb[k]")]),
    ("after its peak a job gives back, whatever it was booked by", falls_with_age, [("min(first, max(margin(max(rest) * MIB, st), margin(use, st)))", "first")]),
    ("a slower machine does not make it give back too early", falls_with_age, [('age * st["slow"]) for c in cs) if x is not None]\n        return', 'age * 1.4) for c in cs) if x is not None]\n        return')]),
    ("the highest recorded run counts, not a typical one", highest_run, [("margin(max(rest) * MIB, st), margin(use", "margin(min(rest) * MIB, st), margin(use")]),
    ("no curve: the known peak; what nobody measured is given back", no_curve, [('v["basis"] == "measured" or not wait_s', "not wait_s")]),
    ("over what was known: it may go on growing", over_known, [("    if peak > first: ", "    if False: ")]),
    ("banker's rule: an order must exist", bank, [("        free += back\n", "")]),
    ("peaks at different times run together, at the same time one waits", peaks_apart, [("    return all(sum(x) <= room", "    return True or all(sum(x) <= room")]),
    ("the youngest stand still, nobody is ended", youngest_waits, [("        if fits_after(order, ids, free, step * (2", "        if True or fits_after(order, ids, free, step * (2")]),
    ("two that grow by 1,000 MB a second stay above the floor", fast_growth, [('g = min(more(j), step) if j["id"] in going else 0', "g = 0")]),
    ("1.5 times the known peak: the floor holds", over_the_peak, [('        return margin(peak, st)\n    if cs:', '        return first\n    if cs:'), ("if more(j) <= free and free >= step:", "if more(j) <= free:")]),
    ("no way out: the youngest is ended", no_way_out, [('can, key=lambda', "can[:1], key=lambda")]),
    ("one that may run again is ended before one that may not", whom_to_end, [('(bool(j.get("regrown")), bool(j.get("may_again"))) + age_order(j))["id"]', 'age_order(j))["id"]')]),
    ("a lock held by one that stands still ends the stand", lock_held, [('>= st["hold_idle_s"]', ">= 1e9")]),
    ("one whose times count never stands still", timing_stays, [('must = [j["id"] for j in rank if not j.get("may_hold", True)]', "must = []"), ('(bool(j.get("may_hold", True)),) + ', "")]),
    ("random mixes: never under the floor, all end", mixes(40), [("    if not order:\n        return [], None", "    return [], None")]),
]


def main(a):
    if a[:1] == ["mixes"]:
        f = mixes(int(a[1]))
        good, note = f(module())
        ok("%s random mixes" % a[1], good, note)
        print("     " + f.note)
        return
    for name, f, faults in RULES:
        good, note = f(module())
        ok(name, good, note)
        try:
            bad, _ = f(module(faults))
        except AssertionError:
            raise
        ok("seeded fault caught: " + name, not bad, "passes with the fault")
    print("book tests: %d passed, %d failed" % (passed, failed))


if __name__ == "__main__":
    main(sys.argv[1:])
    sys.exit(1 if failed else 0)
