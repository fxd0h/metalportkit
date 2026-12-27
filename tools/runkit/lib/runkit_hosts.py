"""The queue report of several machines: `runkit jobs --report --host NAME` and `runkit wait --report --host NAME`.

This machine is always looked at too (`local`). Another machine is asked through runkit-ssh, with commands every version
of runkit knows (`jobs --report --json`, `jobs --json`), so the machines need not have the same version. The limits
(hold_min, wait_min) are the ones of the machine that asks. Nothing is stopped or started anywhere.

NAME is an ssh target; NAME=COMMAND says how runkit is called there ([jobs] remote_runkit, default `runkit`).
"""
import json, os, shlex, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor

import runkit_jobs as J

SSH = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "bin", "runkit-ssh")
LOCAL, END = "local", "RUNKIT-LOOK-END"


def parse(text):
    """'NAME' or 'NAME=COMMAND' -> (name, command). A name that ssh would read as an option is refused (ValueError)."""
    name, _, cmd = text.partition("=")
    if not name or name.startswith("-") or any(c.isspace() for c in name):
        raise ValueError("--host %r is not a machine name. Fix: --host NAME, or --host NAME=COMMAND" % text)
    return name, cmd or str(J.conf("jobs", "remote_runkit", "runkit"))


def lost_job(r, why):
    return {"format": "runkit-lost-job", "id": r["id"], "what": J.what_is(r), "reason": why}


def look_local():
    recs = [(r,) + J.classify(r, reap=False) for r in J.all_recs()]
    return {"host": LOCAL, "error": "", "reports": J.current_report(), "places": J.place_report(),
            "lost": [lost_job(r, why) for r, st, why in recs if st == "lost" and not r.get("acked")]}


def not_aside(reports, places, aside_s):
    """The reports without the waiters that stand aside: they block nobody. An older runkit still counts them."""
    aside = set(p["id"] for p in places if p.get("state") == "aside")
    out = []
    for x in reports:
        w = [q for q in x["waiting"] if q["id"] not in aside or q["waited_s"] >= aside_s]
        if w:
            out.append(dict(x, waiting=w, blocking_exclusive=None if x.get("blocking_exclusive") in aside else x.get("blocking_exclusive")))
    return out


def look_far(name, cmd):
    hold_s, wait_s = J.limits()[:2]
    secs = J.conf("jobs", "host_timeout_s", 25.0)
    env = "env MPK_RUNKIT_JOBS_HOLD_MIN=%g MPK_RUNKIT_JOBS_WAIT_MIN=%g " % (hold_s / 60.0, wait_s / 60.0)
    # `jobs` exits 1 when a job is lost: any other failure must not look like an empty queue
    script = "%s%s jobs --report --json && { %s jobs --json; [ $? -le 1 ]; } && echo %s" % (env, cmd, cmd, END)
    out = {"host": name, "error": "", "reports": [], "places": [], "lost": []}
    try:
        p = subprocess.run(["bash", SSH, "--timeout", "%g" % secs, name, script], stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=secs + 15)
        rc, text, err = p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired) as e:
        rc, text, err = -1, "", str(e)
    lines = text.splitlines()
    if rc or END not in lines:
        last = [x.strip() for x in err.splitlines() if x.strip() and not x.startswith("env: use -")]       # GNU env adds a hint behind its error
        return dict(out, error="exit %d%s" % (rc, ": " + last[-1][:200] if last else ""))
    try:
        for line in lines:
            if not line.startswith("{"):        # a greeting of the login shell
                continue
            x = json.loads(line)
            if x.get("format") == "runkit-queue-report":
                out["reports"].append(x)
            elif x.get("format") == "runkit-queue-place":
                out["places"].append(x)
            elif x.get("state") == "lost" and not x.get("acked"):
                out["lost"].append(lost_job(x, x.get("reason") or ""))
        out["reports"] = not_aside(out["reports"], out["places"], J.aside_s())
    except (ValueError, KeyError, TypeError) as e:
        return dict(out, error="its answer is not readable: %r" % e, reports=[], places=[], lost=[])
    return out


def look(hosts):
    """One look at this machine and at every host, all at the same time: a dead one does not delay the others' answers."""
    with ThreadPoolExecutor(max_workers=len(hosts) + 1) as ex:
        jobs = [ex.submit(look_local)] + [ex.submit(look_far, n, c) for n, c in hosts]
        return [j.result() for j in jobs]


def no_answer(k, times):
    return {"format": "runkit-no-answer", "looks": times, "error": k["error"]}


def line(host, x):
    f = x["format"]
    if f == "runkit-queue-report":
        s = J.report_line(x)
    elif f == "runkit-queue-place":
        s = J.place_line(x)
    elif f == "runkit-lost-job":
        s = "LOST job %s (%s): %s" % (x["id"], x["what"], x["reason"])
    else:
        s = "NO ANSWER, %d look%s in a row: %s" % (x["looks"], "" if x["looks"] == 1 else "s", x["error"])
    return "%s: %s" % (host, s)


def report(hosts, as_json):
    """jobs --report --host: one look, everything there is to say. Exit 1 when a machine did not answer."""
    looks = look(hosts)
    for k in looks:
        for x in [no_answer(k, 1)] if k["error"] else k["reports"] + k["places"] + k["lost"]:
            print(json.dumps(dict(x, host=k["host"]), sort_keys=True) if as_json else line(k["host"], x))
    return J.EX_NEG if any(k["error"] for k in looks) else 0


def _seen_path():
    return os.path.join(J.home(), "report-lost-seen.json")


def load_seen():
    """{host: [ids of the lost jobs a wait has seen]}. Kept in a file: a job lost between two waits is still new."""
    try:
        with open(_seen_path()) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def wait(hosts, every, timeout, misses):
    """wait --report --host: until a machine has something that needs somebody. Jobs that stand aside do not end it."""
    end = None if timeout is None else time.time() + timeout
    seen, missed = load_seen(), {}
    while True:
        found, before = [], json.dumps(seen, sort_keys=True)
        for k in look(hosts):
            h = k["host"]
            if k["error"]:
                missed[h] = missed.get(h, 0) + 1
                if missed[h] >= misses:
                    found.append((h, no_answer(k, missed[h])))
                else:
                    sys.stderr.write("runkit wait: %s\n" % line(h, no_answer(k, missed[h])))
                continue
            missed.pop(h, None)
            found += [(h, x) for x in k["reports"]]
            if h in seen:
                found += [(h, x) for x in k["lost"] if x["id"] not in seen[h]]
            elif k["lost"]:
                sys.stderr.write("runkit wait: %s: %d job(s) were lost before the first look, not reported: `runkit jobs` there "
                                 "lists them\n" % (h, len(k["lost"])))
            seen[h] = sorted(x["id"] for x in k["lost"])
        for h, x in found:
            print(line(h, x), flush=True)
        if json.dumps(seen, sort_keys=True) != before:      # after the print: what was not said is not seen
            J.write_json(_seen_path(), seen)
        if found:
            return 0
        if end is not None and time.time() >= end:
            print("WAIT report state=timeout after=%ss%s" % (timeout, "".join(
                " no_answer=%s:%d" % m for m in sorted(missed.items()))))
            return J.EX_BUSY
        time.sleep(every if end is None else min(every, max(0.05, end - time.time())))
