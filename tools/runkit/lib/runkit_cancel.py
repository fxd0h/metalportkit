"""runkit cancel: withdraw a queued or running job. Its supervisor does the work: asked with TERM, it ends the whole process group of the
job, gives the reservation back and writes the record; this file checks whose job it is, waits for that, and ends what fled from the group."""
import json, os, signal, subprocess, sys, time

import runkit_jobs as J
import runkit_left as L
import runkit_sched as sched

USAGE = """runkit cancel ID... [--why TEXT] [--owner NAME] [--from FOLDER] [--name NAME] [--not-mine REASON] [--json]
  Withdraw jobs of this registry: a queued one never starts, a running one is ended with its whole process tree (TERM, then KILL). Its
  memory and cores are free at once, what it has printed is kept, and its record says cancelled, by whom and why.
  Only your own: a job started with the same owner (--owner, or MPK_RUNKIT_OWNER, also at `runkit start`), or, when neither has one, from
  the same folder or git repository as you stand in. From anywhere else, say which job of yours it is: --from FOLDER (the one it was started
  from) or --name NAME (given with --name at the start); what you give must fit. That never opens a job that has another owner's name.
  Another job is refused; --not-mine REASON takes it, and the reason is written down.
  Exit 0 all withdrawn (or ended already) | 1 one did not end | 2 usage | 3 no such job | 78 one is not yours"""
LAST = 8


def top_of(d):
    try:
        r = subprocess.run(["git", "-C", d, "rev-parse", "--show-toplevel"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True)
        return os.path.realpath(r.stdout.strip() or d)
    except OSError:
        return os.path.realpath(d)


def named(rec, folder, name):
    """The caller says which job it is, by what only its start decided: every one of the two that is given must fit."""
    if not folder and not name:
        return False
    return (not folder or top_of(rec["cwd"]) == top_of(folder)) and (not name or name == rec.get("name"))


def not_mine(rec, owner, here, folder="", name=""):
    """Why the job is somebody else's, or ""."""
    theirs = rec.get("owner") or ""
    # a job with no owner's name belongs to where it was started: who can say where, or what it was called, may withdraw it from elsewhere
    if not theirs and named(rec, folder, name):
        return ""
    if theirs or owner:
        return "" if theirs == owner else "it belongs to %s, you are %s" % (theirs or "nobody named (started from %s)" % rec["cwd"], owner or "without a name (--owner or MPK_RUNKIT_OWNER)")
    return "" if top_of(rec["cwd"]) == here else "it was started from %s, you stand in %s" % (rec["cwd"], here)


def cancel(jid, owner, here, why, override, wait_s=25.0, folder="", name=""):
    """-> {id, result: cancelled | ended before | refused | unknown | still there, note, was}"""
    r = J.read_rec(jid)
    if not r:
        return {"id": jid, "result": "unknown", "note": "no such job in %s" % J.jobs_dir()}
    st, note = J.classify(r, reap=False)
    out = {"id": jid, "what": J.what_is(r), "was": st, "owner": r.get("owner") or "", "cwd": r["cwd"]}
    if st == "finished":
        return dict(out, result="ended before", note="outcome %s" % r.get("outcome"))
    other = not_mine(r, owner, here, folder, name)
    if other and not override:
        return dict(out, result="refused", note=other)
    if r.get("pid") and int(r["pid"]) in L.ancestors(os.getpid()):
        return dict(out, result="refused", note="you run inside this job")
    told = " ".join("--%s %s" % x for x in (("from", folder), ("name", name)) if x[1])
    who = "%s%s%s" % ((owner or here) + (" (%s)" % told if told else ""), ": " + why if why else "", " (NOT its owner: %s)" % override if other else "")
    # beside the record, not in it: the supervisor owns the record and writes it all the time; it reads this when it is told to stop
    with open(os.path.join(J.jobs_dir(), jid + ".cancel"), "w") as f:
        f.write(who + "\n")
    tree = L.tree(r["pid"]) if r.get("pid") and sched.same_process(r["pid"], r.get("pid_start")) else []
    w = r.get("waiter")
    alive = bool(w) and (sched.same_process(w, r["waiter_start"]) if r.get("waiter_start") is not None else J.pid_alive(w, need="runkit"))
    if alive:
        try:
            os.kill(w, signal.SIGTERM)
        except OSError:
            alive = False
    t_end = time.time() + (wait_s if alive else 0)
    while time.time() < t_end:
        x = J.read_rec(jid)
        if x and x["state"] in J.FINAL:
            break
        time.sleep(0.1)
    me = L.ancestors(os.getpid()) | {os.getpid()}
    for sig, s in ((signal.SIGTERM, 3.0), (signal.SIGKILL, 3.0)):          # what left the job's group, or a job whose supervisor is gone
        left = [k for k in L.still(tree) if k["pid"] not in me]
        for k in left:
            try:
                os.kill(k["pid"], sig)
            except OSError:
                pass
        if not L.wait_gone(left, wait_s=s if left else 0):
            break
    x = J.read_rec(jid) or r
    if x["state"] not in J.FINAL and not (w and J.pid_alive(w, need="runkit")):
        x.update(state="finished", outcome="cancelled", reason="cancelled by " + who + "; its supervisor was gone", finished_at=J.now(), exit=128 + signal.SIGTERM)
        J.write_json(J.rec_path(jid), x)
    left = L.still(tree)
    if x["state"] not in J.FINAL or left:
        return dict(out, result="still there", note="processes %s" % ", ".join("%d %s" % (k["pid"], k["name"]) for k in left) if left else "its supervisor %s did not end within %d s" % (w, wait_s))
    if x.get("outcome") != "cancelled":
        return dict(out, result="ended before", note="it ended by itself meanwhile, outcome %s" % x.get("outcome"))
    return dict(out, result="cancelled", note=x["reason"])


def main(argv):
    o, ids, i = {"owner": J.owner_name(), "why": "", "not-mine": "", "from": "", "name": ""}, [], 0
    as_json = False
    while i < len(argv):
        x = argv[i]
        if x == "--json":
            as_json = True
        elif x in ("--owner", "--why", "--not-mine", "--from", "--name") and i + 1 < len(argv) and argv[i + 1].strip():
            o[x[2:]] = argv[i + 1] if x in ("--from", "--name") else " ".join(argv[i + 1].split())
            i += 1
        elif x in ("-h", "--help"):
            print(USAGE)
            return 0
        elif x.startswith("-"):
            sys.stderr.write(USAGE + "\n")
            return 2
        else:
            ids.append(x)
        i += 1
    if not ids:
        sys.stderr.write(USAGE + "\n")
        return 2
    here = top_of(os.getcwd())
    # the queued ones first: else the end of a running one starts the next, which is then to be withdrawn too
    ids.sort(key=lambda j: (J.read_rec(j) or {}).get("state") == "running")
    rows = [cancel(j, o["owner"], here, o["why"], o["not-mine"], folder=o["from"], name=o["name"]) for j in ids]
    if as_json:
        print(json.dumps({"format": "runkit.cancel", "version": 1, "jobs": rows}))
    else:
        for r in rows:
            print("CANCEL %s %s: %s%s" % (r["id"], r["result"], r["note"], ". Fix: yours? --from FOLDER or --name NAME as at its start (not for another owner's job); else --not-mine REASON, when its owner agrees" if r["result"] == "refused" and "inside" not in r["note"] else ""))
    words = {r["result"] for r in rows}
    return 3 if "unknown" in words else 78 if "refused" in words else 1 if "still there" in words else 0
