"""runkit quiet | plan | queue | job: the questions somebody asks before, while and after a job runs. Read only.

  runkit quiet [--json]                       may a measured run start on this machine now, and if not, what is in the way
  runkit plan [--for auto|timing|gpu|cpu] [--json] -- CMD   how CMD should be queued: class, slots, why
  runkit queue [--json]                       what runs, what waits and why, what was lost, what ended in the last hour
  runkit job ID [--wait S] [--tail N] [--json]    one job: state, result, end of its output; --wait looks for at most S seconds

Nothing here starts, stops or records anything. `plan` prints the options for `runkit start`; the caller starts the job.
Exit: quiet 0 yes, 1 no; plan 0; queue 0; job 0 (whatever the job's own result), 3 no such job; 2 usage."""
import fcntl, json, os, re, shlex, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import runkit_jobs as J

BIN = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "bin")


def _tool(name, *args, **kw):
    """(exit code, stdout, stderr) of a command of this checkout."""
    p = os.path.join(BIN, name)
    argv = [p] if open(p, "rb").readline().startswith(b"#!/bin/bash") else [sys.executable, p]
    try:
        r = subprocess.run(argv + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=kw.get("timeout", 20))
        return r.returncode, r.stdout, r.stderr
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, "", str(e)


def _cmd(r, n=300):
    s = " ".join(shlex.quote(c) for c in r["cmd"])
    return s if len(s) <= n else s[:n] + " ..."


def title_of(r):
    """What a person would call the job: its name, else its command without interpreters, `cd` and directories, in 48 characters."""
    if r.get("name"):
        return r["name"]
    text = r["cmd"][-1] if len(r["cmd"]) == 3 and r["cmd"][1] in ("-c", "-lc") else " ".join(r["cmd"])
    text = re.sub(r"\bcd\s+\S+\s*(;|&&)\s*", "", text)
    words = [os.path.basename(w.rstrip("/")) if "/" in w else w for w in text.split()]
    while len(words) > 1 and (words[0] in ("bash", "sh", "zsh", "env", "exec", "nice", "caffeinate") or re.match(r"python[0-9.]*$|-\w+$|\w+=", words[0])):
        words.pop(0)
    s = " ".join(words)
    return s if len(s) <= 48 else s[:45].rstrip() + "..."


def brief(r, st, note):
    t = J.now()
    end = r.get("finished_at") or t
    d = {"id": r["id"], "name": r.get("name") or "", "title": title_of(r), "state": st, "class": r["class"], "exclusive": bool(r.get("exclusive")),
         "command": _cmd(r), "waited_s": int((r.get("started_at") or end) - r["queued_at"]), "output": r.get("out") or kept_of(r)[0]}
    if r.get("started_at"):
        d["ran_s"] = int(end - r["started_at"])
    if st == "running":
        d["pid"] = r.get("pid")
    if st == "queued":
        d["waits_for"] = note or "nothing: it is about to start"
        d["waiting_for"], d["fit"] = r.get("waiting_for") or [], bool(r.get("fit"))
        d["expected_start"] = J.sched.at(r["expected_start"]) if r.get("expected_start") else "unknown"
    elif note:
        d["note"] = note
    if J.fix_of(r, st):
        d["fix"] = J.fix_of(r, st)
    if r.get("reserve"):
        d["reserved_mb"] = r["reserve"]["mem"] // J.mem.MIB
    if (r.get("use") or {}).get("peak"):
        d["peak_mb"] = r["use"]["peak"] // J.mem.MIB
    if st == "running" and r.get("reserve"):
        held = J.unused_text(r, r["reserve"], r.get("use") or {}).strip("; ")
        d.update({"reservation": held} if held else {})
    if r.get("reds"):
        d["reds"] = ["%s: %s" % (x["name"], x["text"]) for x in r["reds"]]
    if r.get("health_verdict"):
        d["health"] = r["health_verdict"]
    if st in J.FINAL:
        d.update(outcome=r.get("outcome"), exit_code=r.get("rc"), wrapper_exit=r.get("exit"))
    return d


def _title(d):
    return "%s (%s)" % (d["title"], d["id"])


# ------------------------------------------------------------------ queue
def queue():
    out = {"format": "runkit.queue", "version": 1, "running": [], "queued": [], "lost": [], "finished_last_hour": []}
    for r in J.all_recs():
        st, note = J.classify(r, reap=False)
        d = brief(r, st, note)
        if st == "lost" and not r.get("acked"):
            out["lost"].append(d)
        elif st in ("running", "queued"):
            out[st].append(d)
        elif st == "finished" and J.now() - (r.get("finished_at") or 0) < 3600:
            out["finished_last_hour"].append(d)
    # a reason such as "a slot job holds the lock" does not say which one: name what can be in the way
    for q in out["queued"]:
        ids = q.pop("waiting_for")
        q["behind"] = [_title(x) for x in out["running"] + out["queued"] if x["id"] in ids] if ids else \
            [] if q["fit"] else [_title(x) for x in out["running"] if q["exclusive"] or x["exclusive"] or x["class"] == q["class"]]
    out["holders_too_long"] = [J.report_line(x) for x in J.current_report()]
    keep = J.timing_report([(r, J.classify(r, reap=False)[0]) for r in J.all_recs()], J.now())
    import runkit_loosewatch
    out["loose_work"] = runkit_loosewatch.line() or None
    out["timing_keeps_waiting"] = J.timing_line(keep) if keep else None
    rc, txt, err = _tool("runkit-pending", "check", "--json")
    try:
        out["results_not_read"] = json.loads(txt)["jobs"]
    except (ValueError, KeyError):
        out["results_not_read"], out["results_not_read_error"] = None, (err or txt).strip()[:200]
    out["registry"] = J.jobs_dir()
    return out


# ------------------------------------------------------------------ quiet
def quiet():
    reasons, unknown, q = [], [], queue()
    adm = J.Admission(J.Job({"id": "", "class": "", "exclusive": True, "priority": 0}))
    why = adm.measured_run()
    if why:
        reasons.append(why)
    for r in q["running"]:
        reasons.append("job %s is running since %d s" % (_title(r), r.get("ran_s", 0)))
    try:
        fd = os.open(J.lock_path(), os.O_RDONLY)
    except OSError:
        fd = None                       # no lock file: nobody has taken it yet
    if fd is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            if not q["running"]:
                reasons.append("the heavy lock %s is held by a process outside the job registry" % J.lock_path())
        os.close(fd)
    rc, txt, err = _tool("runkit-timing", "status")
    if rc == 1:
        reasons.append("the timing lock is held: %s" % txt.strip()[:200])
    elif rc != 0:
        unknown.append("timing lock (%s)" % (err or txt).strip()[:120])
    rc, txt, err = _tool("runkit-contention", "sample", "--json")
    load = None
    try:
        load = json.loads(txt)
        reasons += load["over"]
        if load.get("gpu_users_unknown"):
            unknown.append("which program uses the GPU (%s)" % load["gpu_users_unknown"][:160])
    except (ValueError, KeyError):
        unknown.append("load of other programs (%s)" % (err or txt).strip()[:120])
    return {"format": "runkit.quiet", "version": 1, "quiet": not reasons, "reasons": reasons, "unknown": unknown, "load": load,
            "queued_behind": [_title(x) for x in q["queued"]], "heavy_lock": J.lock_path(), "registry": q["registry"],
            "limits": "one sample of the load; temperature and power mode are not checked (runkit-thermal wait)"}


# ------------------------------------------------------------------ plan
def plan(cmd, want="auto"):
    out = {"format": "runkit.plan", "version": 1, "command": cmd}
    p = J.sched.profile(J.sched.kind_of(cmd), J.sched.machine())
    basis = "what this kind of job needed in %d earlier run(s): %s MB" % (p["n"], p["peak_mb"]) if p and p.get("n") else \
        "first run of this kind: reserves the memory you give (else a careful share) until it is measured"
    how = "runs alone, when the others have ended" if want == "timing" else "starts when its memory and cores fit beside the jobs that run"
    out.update(job_for=want, basis=basis, options=["--class", want], how=how, accepts_need=True)
    if want == "auto":
        out["note"] = "if you will compare its times, ask for timing: only that runs alone"
    return out


# ------------------------------------------------------------------ one job
def kept_of(r):
    """[path, first byte, last byte or None] where the output of a job without --out can be read; ["", 0, None]: nowhere."""
    found = [k for k in r.get("kept") or [] if os.path.isfile(k[0])]
    return next((k for k in found if (os.path.getsize(k[0]) if k[2] is None else k[2]) > k[1]), found[0] if found else ["", 0, None])


def tail_of(path, n, first=0, last=None, cap=4000):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = max(0, min(f.tell(), last or f.tell()) - first)
            f.seek(first + max(0, size - 65536))
            lines = f.read(min(size, 65536)).decode("utf-8", "replace").splitlines()
    except OSError:
        return None, 0
    out = [l if len(l) <= 400 else l[:400] + " ..." for l in lines[-n:]] if n else []
    while out and sum(map(len, out)) > cap:
        out.pop(0)
    return out, size


def job(jid, wait_s, n):
    end = time.time() + wait_s
    while True:
        r = J.read_rec(jid)
        if r is None:
            recent = sorted((x for x in J.all_recs()), key=lambda x: -x["queued_at"])[:5]
            return {"format": "runkit.job", "version": 1, "error": "no job %s in %s" % (jid, J.jobs_dir()),
                    "recent": ["%s %s" % (x["id"], title_of(x)) for x in recent]}
        st, note = J.classify(r, reap=False)
        if st in J.FINAL or time.time() >= end:
            break
        time.sleep(min(0.5, max(0.05, end - time.time())))
    r = J.read_rec(jid) or r
    d = dict({"format": "runkit.job", "version": 1}, **brief(r, st, note))
    if d["output"]:
        d["output_tail"], d["output_bytes"] = tail_of(d["output"], n, *([0, None] if r.get("out") else kept_of(r)[1:]))
    return d


# ------------------------------------------------------------------ command line
def main(c, argv):
    js, o, rest, i = False, {"--wait": 0.0, "--tail": 30, "--for": "auto"}, [], 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            rest += argv[i + 1:]
            break
        if a == "--json":
            js = True
        elif a in o and i + 1 < len(argv):
            try:
                o[a] = type(o[a])(argv[i + 1])
            except ValueError:
                sys.stderr.write("runkit %s: bad value for %s: %s\n" % (c, a, argv[i + 1]))
                return J.EX_USAGE
            i += 1
        elif a in ("-h", "--help"):
            print(__doc__)
            return 0
        elif a.startswith("-"):
            sys.stderr.write("runkit %s: unknown option %s\n%s\n" % (c, a, __doc__))
            return J.EX_USAGE
        else:
            rest.append(a)
        i += 1
    if (c in ("quiet", "queue") and rest) or (c == "job" and len(rest) != 1) or (c == "plan" and (not rest or o["--for"] not in ("auto", "timing", "gpu", "cpu"))):
        sys.stderr.write(__doc__ + "\n")
        return J.EX_USAGE
    if c == "quiet":
        d = quiet()
        text = "QUIET %s%s" % ("yes" if d["quiet"] else "no: " + "; ".join(d["reasons"]), " (not known: %s)" % ", ".join(d["unknown"]) if d["unknown"] else "")
        rc = 0 if d["quiet"] else 1
    elif c == "queue":
        d, rc = queue(), 0
        text = "\n".join(["%s %s%s" % (x["state"].upper(), _title(x), ": waits for " + x["waits_for"] if x["state"] == "queued" else "")
                          for k in ("running", "queued", "lost", "finished_last_hour") for x in d[k]] or ["QUEUE empty"])
    elif c == "plan":
        d = plan(rest, o["--for"])
        rc = 0
        text = "PLAN runkit start %s -- %s   (%s)" % (" ".join(d["options"]), _cmd({"cmd": rest}), d["how"])
    else:
        d = job(rest[0], max(0.0, o["--wait"]), max(0, o["--tail"]))
        rc = J.EX_INPUT if "error" in d else 0
        text = d["error"] if rc else "JOB %s state=%s%s\n%s" % (_title(d), d["state"], " exit=%s" % d.get("exit_code") if d["state"] in J.FINAL else "",
                                                               "\n".join(d.get("output_tail") or []))
    print(json.dumps(d) if js else text)
    return rc
