"""The crash report that macOS wrote for the program of a run: path, exception, thread, first frames. A run that ends by a
crash leaves no word in its own log (a bus error has none), so the log alone makes it a run that "ended early". Stdlib only.

MPK_RUNKIT_CRASH_DIR (folders, ':' between them) is read instead of the two DiagnosticReports folders: for tests."""
import json
import os
import time

FRAMES = 6


def dirs():
    d = os.environ.get("MPK_RUNKIT_CRASH_DIR")
    return d.split(":") if d else [os.path.expanduser("~/Library/Logs/DiagnosticReports"), "/Library/Logs/DiagnosticReports"]


def parse(path):
    """-> dict(path, pid, name, exception, thread, frames) of a crash report; None = not a crash report, or not readable.
    The file is two JSON documents: one line of header, then the report."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            head, _, body = f.read().partition("\n")
        head, b = json.loads(head), json.loads(body)
        exc = b.get("exception")
        if not exc:
            return None                     # a report of another kind (a hang, a GPU restart)
        threads, n = b.get("threads") or [], b.get("faultingThread")
        if not isinstance(n, int) or not 0 <= n < len(threads):
            n = next((i for i, t in enumerate(threads) if t.get("triggered")), None)
        t = threads[n] if n is not None else {}
        images = b.get("usedImages") or []
        frames = []
        for fr in (t.get("frames") or [])[:FRAMES]:
            if fr.get("symbol"):
                frames.append(fr["symbol"])
            else:
                i = fr.get("imageIndex")
                image = images[i].get("name") if isinstance(i, int) and 0 <= i < len(images) else None
                frames.append("%s+0x%x" % (image or "?", fr.get("imageOffset") or 0))
        kind = exc.get("type") or "?"
        return {"path": path, "pid": b.get("pid"), "name": b.get("procName") or head.get("app_name") or head.get("name"),
                "exception": "%s%s" % (kind, " (%s)" % exc["signal"] if exc.get("signal") else ""),
                "thread": "%s%s" % ("?" if n is None else n, " %s" % (t.get("name") or t.get("queue")) if t.get("name") or t.get("queue") else ""),
                "frames": frames}
    except (OSError, ValueError, AttributeError, TypeError, KeyError):
        return None


def find(pids, names, since, wait_s=0.0):
    """The first report written since `since` (time.time()) for one of these pids or program names, or None. macOS writes it
    some seconds after the end: `wait_s` is how long to look again."""
    end = time.time() + wait_s
    while True:
        got = []
        for d in dirs():
            try:
                found = os.listdir(d)
            except OSError:
                continue
            for n in found:
                p = os.path.join(d, n)
                try:
                    at = os.path.getmtime(p) if n.endswith(".ips") else 0
                except OSError:
                    continue
                if at < since - 1:
                    continue
                r = parse(p)
                if r and (r["pid"] in pids or r["name"] in names):
                    got.append((at, p, r))
        if got:
            return min(got, key=lambda x: x[:2])[2]
        if time.time() >= end:
            return None
        time.sleep(0.25)


def words(r):
    return "the program crashed: %s, %s in thread %s: %s; report %s" % (r["name"], r["exception"], r["thread"], " <- ".join(r["frames"]) or "no frames", r["path"])
