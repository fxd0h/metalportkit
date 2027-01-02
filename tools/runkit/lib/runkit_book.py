"""What a running job books, and which job stands still when the peaks of several meet. Pure: figures in, a decision out.

A reservation of the highest peak ever seen, held from the first to the last second, leaves most of a machine idle: a build that
needed 8 GB stood under 3 GB for two thirds of its time. So `worst`, what a job may still ask for, is read again each second: the
highest that any recorded run still took from this age on, plus the margin, and never less than what the job holds now. A kind
without curves keeps its known peak; its first runs record the curve.

Starting and going on follow the rule of a bank that lends more than it has (banker's rule): a state is safe when at least one
order exists in which all jobs can end one after the other, each at its worst, while the others stand still with what they hold.
  start   a job starts when the state with it is safe, also after everybody has grown by one more step, and when the curves laid
          side by side from now on fit: two peaks that come at different times do, two that come together do not
  going   before the next step would leave the safe states, the youngest stand still (SIGSTOP), until there is room again
  ending  a job took more than anybody knew, and no order is left: all stand still and one is ended (to_end). Only a job whose owner said
          that it may run twice is queued once more; it starts again only when all fit side by side at their worst and none is over
          what was known of it
The memory guard (runkit_mem.Danger) stays behind all this.

What a job did not use for a while ([sched] unused_s) is given back, whatever the curves say of later: a build that held 17 GB and then runs a test of
some MB keeps nobody out. It is a loan: when the job grows past what it gave back to, it books its old figure again at once (`regrown`), ranks behind
everybody who got the room meanwhile, and stands still when there is none. A job that may not stand still gives nothing back.

A curve is the footprint of one run: {"step": seconds, "mb": [highest in each step]}, at most POINTS steps."""

MIB = 1 << 20
POINTS = 48


class Curve(object):
    """Collects the curve of a run while it goes on; its size does not depend on how long that is."""

    def __init__(self):
        self.step, self.mb = 1, []

    def add(self, age, mem):
        i = int(max(0.0, age) // self.step)
        while i >= POINTS:
            self.mb = [max(self.mb[k:k + 2]) for k in range(0, len(self.mb), 2)]
            self.step *= 2
            i = int(age // self.step)
        last = self.mb[-1] if self.mb else 0
        while len(self.mb) <= i:
            self.mb.append(0 if len(self.mb) == i else last)        # no sample in a step: as before it
        self.mb[i] = max(self.mb[i], int(mem) // MIB)

    def record(self):
        return {"step": self.step, "mb": list(self.mb)}


def ahead(curve, age):
    """The highest footprint (MB) this run had from `age` on; None when it had ended by then."""
    rest = curve["mb"][int(max(0.0, age) // curve["step"]):]
    return max(rest) if rest else None


def curves(prof):
    """The curves of the complete runs of a kind. A run that was stopped does not know what was still to come, and one whose
    peak is over what the kind books (need_mb) is the outlier that the percentile left out."""
    most = (prof or {}).get("need_mb")
    return [r["curve"] for r in (prof or {}).get("runs") or []
            if r.get("full") and (r.get("curve") or {}).get("mb") and not (most and (r.get("mem_mb") or 0) > most)]


def margin(b, st):
    return int(b * (1 + st["margin_pct"] / 100.0)) + int(st["margin_mb"]) * MIB


def worst_now(v, cs, use, peak, age, flat_s, st, wait_s=0, known=0):
    """What a running job may still ask for, in bytes. v: its reservation (first: what it was admitted with; basis), cs: curves(),
    use / peak: bytes now and at most so far, flat_s: for how long the peak has not grown, wait_s: after how long a figure that no run has
    measured (declared, forced, a guess) is given back when it is far above the use (0: never), but not below `known`, the highest use on record.

    A machine under load is slower than in the recorded runs: they are read at `slow` of this age."""
    first = v["first"]
    if peak > first:                                    # over what anybody knew: it can go on growing
        return margin(peak, st)
    if cs:
        rest = [x for x in (ahead(c, age * st["slow"]) for c in cs) if x is not None]
        return min(first, max(margin(max(rest) * MIB, st), margin(use, st))) if rest else first     # longer than every recorded run: not known
    if v["basis"] == "measured" or not wait_s or age < wait_s or flat_s < min(60.0, wait_s / 3.0):
        return first
    top = max(peak, known)
    small = max(int(top * 1.25), margin(top, st))
    return small if first - small >= max(256 * MIB, first // 10) else first


def unused(claim, recent, back, st):
    """claim: what the job books now; recent: the most it held in the last unused_s; back: what it had given back to, or None. -> the smaller
    figure to book, or None. One step of growth stays booked above the use: less would call every small rise a return."""
    small = max(margin(recent, st), recent + int(st["hold_step_mb"]) * MIB)
    if back:
        small = min(small, back)
    return small if claim - small >= max(256 * MIB, claim // 10) else None


def claim_again(first, peak, st):
    """What a job books that grew past what it had given back to."""
    return max(first, margin(peak, st)) if peak > first else first


# ------------------------------------------------------------------ who goes on
# jobs: dict(id, started, real, worst: bytes; may_hold: may it stand still; quiet_s: for how long it has done no work;
#            may_again: ended, it may start once more; may_end: may it be ended to make room, else as may_hold;
#            regrown: it gave memory back and wants it again: it stands still, and is ended, before those who got it)
def worst(j):
    return j["worst"] if "worst" in j else j["mem"]


def more(j):
    return max(0, worst(j) - j.get("real", 0))


def safe(jobs, free):
    """Does an order exist in which every job gets its worst and ends, while the ones after it stand still? free: bytes above the floor."""
    for need, back in sorted((more(j), j.get("real", 0)) for j in jobs):     # whoever needs least first: if that fails, all orders do
        if need > free:
            return False
        free += back
    return True


def after_step(jobs, going, free, step):
    """The state when every job that goes on has grown by one step -> (jobs, free)."""
    out = []
    for j in jobs:
        g = min(more(j), step) if j["id"] in going else 0
        out.append(dict(j, real=j.get("real", 0) + g, worst=worst(j)))
        free -= g
    return out, free


def age_order(j):
    return (j["started"], j["id"])


def fits_after(jobs, going, free, step):
    js, left = after_step(jobs, going, free, step)
    return left >= 0 and safe(js, left)


def forecast(j, times, st):
    """What job j is expected to hold at each of `times` (seconds from now), at most its worst: the highest of the recorded runs around that
    age. j: also age and curves. Without curves, or past them: its worst, for all of the time."""
    now, most, cs = j.get("real", 0), worst(j), j.get("curves")
    if not cs or j.get("held") or not any(ahead(c, j.get("age", 0) * st["slow"]) for c in cs):
        return [most] * len(times)
    out = []
    for t in times:
        a, top = j.get("age", 0) + t, 0
        for c in cs:
            part = c["mb"][int(a * st["slow"] // c["step"]):int(a / st["slow"] // c["step"]) + 1]
            top = max(top, max(part) if part else 0)
        out.append(min(most, max(margin(top * MIB, st) if top else 0, now if t == 0 else 0)))
    return out


def horizon(jobs):
    """The moments worth a look: each step of each curve, thinned to 100."""
    last = max([c["step"] * len(c["mb"]) for j in jobs for c in j.get("curves") or []] or [0]) * 1.5
    return [last * i / 100.0 for i in range(101)] if last else [0]


def may_start(q, jobs, free, st):
    """-> True when job q can start beside `jobs`: an order exists in which all can end, and the peaks are not expected to meet."""
    q = dict(q, started=float("inf"), real=0, age=0)
    go = [j["id"] for j in jobs if not j.get("held")] + [q["id"]]
    every = list(jobs) + [q]
    if q.get("again"):                                  # ended once to make room: no bet a second time
        return not any(j.get("over") for j in jobs) and sum(more(j) for j in every) <= free
    if not fits_after(every, go, free, int(st["hold_step_mb"]) * MIB):
        return False
    room = free + sum(j.get("real", 0) for j in jobs)
    times = horizon(every)
    return all(sum(x) <= room for x in zip(*[forecast(j, times, st) for j in every]))


def claim_order(j):
    return (bool(j.get("regrown")),) + age_order(j)


def to_end(order):
    """Whom to end when nothing else helps, or None: one that may run again before one that may not, then the youngest. Never the only one."""
    can = [j for j in order if j.get("may_end", j.get("may_hold", True))]
    return max(can, key=lambda j: (bool(j.get("regrown")), bool(j.get("may_again"))) + age_order(j))["id"] if len(order) > 1 and can else None


def decide(jobs, free, st):
    """-> (ids that stand still, id to end or None). A job that stands still already (`held`) goes on only when there is room for two steps.

    When those that go on have done no work for hold_idle_s, they may be waiting for one that stands still (a lock, a pipe): the
    oldest of these goes on as well, if there is room for one step."""
    step = int(st["hold_step_mb"]) * MIB
    order = sorted(jobs, key=age_order)
    if not order:
        return [], None
    # one that may not stand still takes its room first, then by age
    rank = sorted(order, key=lambda j: (bool(j.get("may_hold", True)),) + claim_order(j))
    must = [j["id"] for j in rank if not j.get("may_hold", True)]
    go = None
    for n in range(len(rank), max(len(must), 1) - 1, -1):
        ids = [j["id"] for j in rank[:n]]
        if fits_after(order, ids, free, step * (2 if any(j.get("held") for j in rank[:n]) else 1)):
            go = ids
            break
    if go is None and not must:
        for j in sorted(order, key=claim_order):        # not the oldest: whoever can still end
            if more(j) <= free and free >= step:        # its worst can be wrong: never without room for a step
                go = [j["id"]]
                break
    if go is None:
        if free >= step * (len(must) + 1) and safe(order, free):
            go = must or [min(order, key=claim_order)["id"]]
        else:
            return [j["id"] for j in order if j.get("may_hold", True)], to_end(order)
    out = [j for j in order if j["id"] not in go]
    if out and all(j.get("quiet_s", 0) >= st["hold_idle_s"] for j in order if j["id"] in go):
        first = out[0]
        if first.get("held") and fits_after(order, go + [first["id"]], free, step):
            out = out[1:]
    return [j["id"] for j in out], None
