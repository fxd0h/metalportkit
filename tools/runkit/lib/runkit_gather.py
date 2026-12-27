"""One quiet slot for the short timing jobs. Pure: records in, a decision out; runkit_jobs.Admission acts on it.

Short timing jobs (about 20 s each) waited 23 minutes at the 90th percentile while other jobs of 5 to 8 minutes went on starting: the first in line stood
aside for the long ones, and when it had run, the next one began its patience again from nothing. So:
  - a timing job that is expected to run for at most `short_s` belongs to a slot: it and all that ask before the slot begins
  - at most one slot in `every_s`: it opens `gather_s` after its first job asked, and `every_s` after the end of the slot before it. Until then other
    jobs start as if it were not there. When nothing runs and nothing else waits it begins at once: it takes nobody's place
  - an open slot closes the queue when all that runs will end within what the slot is worth (the time of its jobs, at least `worth_s`). Before that a
    slot of a minute would hold back everybody for the ten minutes that some job still runs
  - after `patience_s` it closes the queue whatever runs
  - while the queue is closed a job still starts when it is known to end before the last of the running ones. One without a known length counts with its cap
  - a slot that has begun runs its jobs one after another, and nothing comes between them. A timing job that asks after that belongs to the next one
  - a slot that cannot begin because a running job has neither a known length nor a cap holds nobody back for more than `patience_s`
"""


def asked(r):
    return r.get("asked_at") or r["queued_at"]


def known(r):
    """Does this record come from a runkit that knows slots? A job that waits under an older one never takes its turn here, and must hold nobody."""
    return bool(r.get("asked_at"))


def order(r):
    return (-(r.get("priority") or 0), asked(r), r["id"])


def slots(records):
    """[{members, begun, first}] in the order of time. records: short timing jobs, waiting, running or ended."""
    rest = sorted(records, key=lambda r: (asked(r), r["id"]))
    out = []
    while rest:
        begun = min((r["started_at"] for r in rest if r.get("started_at")), default=None)
        mine = [r for r in rest if begun is None or asked(r) <= begun or r.get("started_at") == begun]
        out.append({"members": mine, "begun": begun, "first": min(map(asked, mine))})
        ids = {r["id"] for r in mine}
        rest = [r for r in rest if r["id"] not in ids]
    return out


def current(records, waiting):
    """The slot that counts now: the first one with a job of `waiting` (ids of jobs that really wait) in it, or None."""
    for s in slots(records):
        q = sorted((r for r in s["members"] if r["id"] in waiting and not r.get("no_room")), key=order)
        if q:
            return dict(s, queue=q)
    return None


def slot(records, waiting, others, t, gather_s, every_s, patience_s, worth_s, more):
    """The slot that counts now, or None: dict(queue, begun, opens, closed, last). others: [(record, seconds left at most or None)] of the running
    jobs; more: does any other job wait? last: when the last running job ends (time), None = not known."""
    s = current(records, waiting)
    if s is None:
        return None
    before = [r.get("finished_at") or r["started_at"] for r in records if r.get("started_at") and r["id"] not in {m["id"] for m in s["members"]}]
    opens = max([s["first"] + gather_s] + [e + every_s for e in before])
    left = [x for _, x in others]
    worth = max(worth_s, sum(r.get("expect_s") or 0 for r in s["queue"]))
    last = None if None in left else t + max(left or [0])
    closed = t >= opens and (last is not None and last - t <= worth or t >= opens + patience_s)
    closed = closed or any(r.get("closing") for r in s["queue"])      # a job that runs over its usual time does not open the queue again
    if closed and not s["begun"] and t >= opens + 2 * patience_s and (last is None or not others):
        closed = False                                  # it cannot begin: it must not hold the machine for ever
    return dict(s, opens=opens, closed=closed or not others and not more, last=last, worth=worth)


def decide(job, expect_s, s, others, t, patience_s, clock=lambda t: "%.0f" % t):
    """-> (what, text, ids, start). what: "" no slot has to do with it | "go" it is this job's turn, take the machine | "wait".
    s: slot(). expect_s: how long `job` will run, None = not known."""
    if s is None:
        return "", "", [], None
    q, opens = s["queue"], s["opens"]
    head = "the quiet slot of %d short timing job(s) (%s)" % (len(q), ", ".join(r["id"] for r in q[:3]) + (" ..." if len(q) > 3 else ""))
    ids = [r["id"] for r, _ in others]
    if any(r["id"] == job["id"] for r in q):
        if q[0]["id"] != job["id"]:
            n = [r["id"] for r in q].index(job["id"])
            return "wait", "place %d of %d in the quiet slot that %s: behind %s" % (n + 1, len(q), "is open" if s["begun"] else "opens at %s" % clock(opens), q[n - 1]["id"]), [q[n - 1]["id"]], None if s["begun"] else opens
        if s["begun"] or s["closed"]:
            return "go", "", ids, None
        if t < opens:
            return "wait", "first of %d in the quiet slot, which opens at %s" % (len(q), clock(opens)), ids, opens
        return "wait", "first of %d in the quiet slot, which closes the queue when all that runs ends within %d s, at %s at the latest; now %s" % (
            len(q), s["worth"], clock(opens + patience_s), ", ".join(ids[:4]) or "others go first"), ids, s["last"]
    if (job.get("priority") or 0) > max(r.get("priority") or 0 for r in q):
        return "", "", [], None
    seen = max([r.get("finished_at") or r.get("started_at") or 0 for r in s["members"]])
    if s["begun"]:
        if t > max(seen, s["begun"]) + patience_s > seen:
            return "", "", [], None                     # none of its jobs came for so long: it must not hold the machine for ever
        return "wait", "%s is open: nothing else starts before it is done" % head, [q[0]["id"]], None
    if not s["closed"] or not others and t < opens:
        return "", "", [], None
    if expect_s is not None and s["last"] is not None and t + expect_s <= s["last"]:
        return "", "", [], None
    return "wait", "%s waits for %s; this job %s" % (head, ", ".join(ids[:4]) or "the machine",
        "has no known duration (give --timeout, or let it run once)" if expect_s is None else "would run %d s, past them" % expect_s), [q[0]["id"]], None


def line(s, t, patience_s, clock):
    """The line of `runkit jobs`: when the next slot opens and who is in it."""
    who = ", ".join(r["id"] for r in s["queue"])
    if s["begun"]:
        return "SLOT open since %s; still to run: %s" % (clock(s["begun"]), who)
    if s["closed"]:
        return "SLOT closes the queue%s: %s" % (", begins about %s" % clock(s["last"]) if s["last"] else "", who)
    if t < s["opens"]:
        return "SLOT opens at %s: %s" % (clock(s["opens"]), who)
    return "SLOT waits until all that runs ends within %d s, at %s at the latest it closes the queue: %s" % (s["worth"], clock(s["opens"] + patience_s), who)
