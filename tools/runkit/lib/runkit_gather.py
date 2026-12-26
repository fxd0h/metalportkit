"""One quiet slot for the short timing jobs. Pure: records in, a decision out; runkit_jobs.Admission acts on it.

Short timing jobs (about 20 s each) waited 23 minutes at the 90th percentile while other jobs of 5 to 8 minutes went on starting: the first in line stood
aside for the long ones, and when it had run, the next one began its patience again from nothing. So:
  - a timing job that is expected to run for at most `short_s` belongs to a slot: it and all that ask before the slot begins
  - the slot begins as soon as nothing else runs, and `gather_s` after its first job asked at the latest: from then on nothing else starts,
    except what is known to end before the longest job that still runs. (What runs already is not stopped: it can make the slot begin later)
  - before that, another job starts only when its known duration ends before the slot begins
  - an open slot runs its jobs one after another, and nothing comes between them. A timing job that asks after the slot has begun belongs to the next
    one, so other jobs get their turn between two slots
  - a slot that cannot begin for `patience_s` after its time holds nobody back any more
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


def decide(job, expect_s, records, waiting, others, t, gather_s, patience_s, clock=lambda t: "%.0f" % t):
    """-> (what, text, ids, start). what: "" no slot has to do with it | "go" it is this job's turn, take the machine | "wait".
    expect_s: how long `job` will run, None = not known. others: [(record, seconds left or None)] of the running jobs."""
    s = current(records, waiting)
    if s is None:
        return "", "", [], None
    q, due = s["queue"], s["first"] + gather_s
    head = "the quiet slot of %d short timing job(s) (%s)" % (len(q), ", ".join(r["id"] for r in q[:3]) + (" ..." if len(q) > 3 else ""))
    ids = [r["id"] for r, _ in others]
    if any(r["id"] == job["id"] for r in q):
        if q[0]["id"] != job["id"]:
            n = [r["id"] for r in q].index(job["id"])
            return "wait", "place %d of %d in the quiet slot that %s: behind %s" % (n + 1, len(q), "is open" if s["begun"] else "begins by %s" % clock(due), q[n - 1]["id"]), [q[n - 1]["id"]], None if s["begun"] else due
        if s["begun"] or t >= due or not others:
            return "go", "", ids, None
        return "wait", "first of %d in the quiet slot, which begins by %s or as soon as nothing runs; now %s" % (len(q), clock(due), ", ".join(ids[:4])), ids, due
    if (job.get("priority") or 0) > max(r.get("priority") or 0 for r in q):
        return "", "", [], None
    seen = max([r.get("finished_at") or r.get("started_at") or 0 for r in s["members"]])
    if s["begun"] and t > max(seen, s["begun"]) + patience_s > seen:
        return "", "", [], None                        # open, and none of its jobs came for so long: it must not hold the machine for ever
    if s["begun"]:
        return "wait", "%s is open: nothing else starts before it is done" % head, [q[0]["id"]], None
    if t > due + patience_s > due:
        return "", "", [], None
    last = due if t < due else max([due] + [t + left for _, left in others if left is not None])      # those times are upper guesses: before the slot is due they do not count
    if expect_s is not None and t + expect_s <= last:
        return "", "", [], None
    return "wait", "%s %s; this job %s" % (head, "begins by %s" % clock(due) if t < due else "is due and waits for %s" % (", ".join(ids[:4]) or "the machine"),
                                         "has no known duration (give --timeout, or let it run once)" if expect_s is None else "would run %d s, past it" % expect_s), [q[0]["id"]], due if t < due else None
