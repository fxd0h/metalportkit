"""runkit-loose by itself: once a day, and at a build when the last look is an hour old. Off until [loose] names repo and into.

No daemon: `runkit start`, `run`, `jobs` and `queue` look at the age of the last answer and start the next look in the background."""
import json, os, subprocess, sys, time

import runkit_config as cfg


def path():
    return os.path.join(cfg.home(), "loose.json")


def settings():
    into = cfg.get("loose", "into", "") or ""
    into = [x.strip() for x in into.split(",") if x.strip()] if isinstance(into, str) else list(into)
    repo = cfg.get("loose", "repo", "") or ""
    return {"repo": os.path.expanduser(str(repo)), "into": into, "every_h": float(cfg.get("loose", "every_h", 24) or 24), "skip": cfg.get("loose", "skip", "") or ""}


def age():
    try:
        return time.time() - os.stat(path()).st_mtime
    except OSError:
        return float("inf")


def tick(build=False):
    """Start a look when one is due. Never raises and never waits: it must not hold up a job."""
    try:
        s = settings()
        if not s["repo"] or not s["into"] or age() < (min(1.0, s["every_h"]) if build else s["every_h"]) * 3600:
            return False
        os.makedirs(cfg.home(), exist_ok=True)
        busy = path() + ".looking"
        try:
            os.close(os.open(busy, os.O_CREAT | os.O_EXCL))
        except FileExistsError:
            if time.time() - os.stat(busy).st_mtime < 900:         # another one is at it; older than that, it died
                return False
            os.utime(busy)
        subprocess.Popen([sys.executable, os.path.realpath(__file__), json.dumps(s)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except (OSError, ValueError):
        return False


def look(s):
    tool = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "bin", "runkit-loose")
    a = [sys.executable, tool, "--json", "--repo", s["repo"]] + [x for b in s["into"] for x in ("--into", b)] + (["--skip", s["skip"]] if s["skip"] else [])
    r = subprocess.run(a, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    d = json.loads(r.stdout) if r.returncode in (0, 1) else {"error": r.stderr.strip()[-300:] or "exit %d" % r.returncode}
    with open(path() + ".new", "w") as f:
        json.dump(d, f)
    os.replace(path() + ".new", path())
    if os.path.exists(path() + ".looking"):
        os.remove(path() + ".looking")


def line():
    """One line for `runkit jobs`, or "" when it is off or nothing is loose."""
    s = settings()
    if not s["repo"] or not s["into"]:
        return ""
    try:
        with open(path()) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return "LOOSE not looked at yet"
    if "error" in d:
        return "LOOSE the look failed: %s" % d["error"]
    if not d["branches"] and not d["worktrees"]:
        return ""
    old = max(d["branches"], key=lambda b: b["days"], default=None)
    return "LOOSE %d branch(es) and %d worktree(s) hold work that is not in %s%s; looked %.0f h ago: runkit-loose --repo %s %s" % (
        len(d["branches"]), len(d["worktrees"]), ", ".join(d["into"]), "; the oldest %s, %.0f days" % (old["branch"], old["days"]) if old else "", age() / 3600, d["repo"], " ".join("--into " + b for b in d["into"]))


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
    look(json.loads(sys.argv[1]))
