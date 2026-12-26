"""The screen of the machine during a run: session locked or not, display on or off, the displays with size and refresh rate. A run with a locked
session or a dark display measures something else than one a person looks at, and no other number says so.
Sources: IOConsoleUsers of the IORegistry root (CGSSessionScreenIsLocked of the user on the console) and CoreGraphics (the online displays, and whether
each one sleeps). A value that cannot be read is said as "not read", never as "on" or "unlocked". Nothing here wakes, unlocks or changes anything.
MPK_RUNKIT_SCREEN: a JSON file with the two answers instead, {"users": [...] or null, "displays": [[asleep, width, height, hz]...] or null}.
`python3 runkit_screen.py` prints the two answers: each look is a new process, so no answer of the display server is an old one."""
import json
import os
import plistlib
import subprocess
import sys
import threading
import time

EVERY_S = 10.0          # between two looks during a run; a change shorter than this can be missed
NOT_READ = "screen: "   # every reason that drops a run for its screen begins so


def console_users():
    try:
        raw = subprocess.run(["ioreg", "-a", "-d", "1", "-k", "IOConsoleUsers"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10).stdout
        d = plistlib.loads(raw)
        return (d[0] if isinstance(d, list) else d)["IOConsoleUsers"]
    except (OSError, ValueError, IndexError, KeyError, TypeError, subprocess.TimeoutExpired, plistlib.InvalidFileException):
        return None


def displays():
    try:
        import ctypes as c
        cg = c.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cg.CGGetOnlineDisplayList.argtypes = [c.c_uint32, c.POINTER(c.c_uint32), c.POINTER(c.c_uint32)]
        cg.CGDisplayIsAsleep.argtypes = [c.c_uint32]
        cg.CGDisplayCopyDisplayMode.argtypes, cg.CGDisplayCopyDisplayMode.restype = [c.c_uint32], c.c_void_p
        for f, t in (("CGDisplayModeGetPixelWidth", c.c_size_t), ("CGDisplayModeGetPixelHeight", c.c_size_t), ("CGDisplayModeGetRefreshRate", c.c_double)):
            getattr(cg, f).argtypes, getattr(cg, f).restype = [c.c_void_p], t
        ids, n = (c.c_uint32 * 16)(), c.c_uint32()
        if cg.CGGetOnlineDisplayList(16, ids, c.byref(n)):
            return None
        out = []
        for i in ids[:n.value]:
            m = cg.CGDisplayCopyDisplayMode(i)
            out.append([int(bool(cg.CGDisplayIsAsleep(i)))] + ([cg.CGDisplayModeGetPixelWidth(m), cg.CGDisplayModeGetPixelHeight(m),
                                                               round(cg.CGDisplayModeGetRefreshRate(m), 2)] if m else [None, None, None]))
        return out
    except (OSError, AttributeError, ValueError):
        return None


def screen_of(raw):
    """The state from the two raw answers. None = not read."""
    users, ds = raw.get("users"), raw.get("displays")
    me = next((u for u in users or [] if u.get("kCGSSessionOnConsoleKey")), None)
    return {"locked": None if me is None else bool(me.get("CGSSessionScreenIsLocked")),
            "display": ("off" if all(d[0] for d in ds) else "on") if ds else None,
            "displays": [d[1:] for d in ds] if ds else None}


def read():
    try:
        given = os.environ.get("MPK_RUNKIT_SCREEN")
        if given:
            with open(given, "rb") as f:
                raw = json.load(f)
        else:
            raw = json.loads(subprocess.run([sys.executable, os.path.realpath(__file__)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                            stderr=subprocess.DEVNULL, timeout=20).stdout)
        return screen_of(raw)
    except (OSError, ValueError, AttributeError, TypeError, IndexError, subprocess.TimeoutExpired):
        return screen_of({})


def words(s):
    lock = {True: "screen locked", False: "screen unlocked", None: "screen lock not read"}[s.get("locked")]
    on = "display %s" % (s.get("display") or "not read")
    ds = s.get("displays")
    if not ds:
        return "%s, %s" % (lock, on)
    size = " ".join("%sx%s@%s" % ((w, h, "%g Hz" % hz if hz else "? Hz") if w else ("?", "?", "? Hz")) for w, h, hz in ds)
    return "%s, %s, %d display(s) %s" % (lock, on, len(ds), size)


def lit(s):
    return s.get("locked") is False and s.get("display") == "on"


def states(rec):
    """Every state of one run's record, in order."""
    return [rec["start"]] + [c["state"] for c in rec.get("changes") or []] + [rec["end"]]


def distinct(rec):
    out = []
    for s in states(rec):
        if words(s) not in out:
            out.append(words(s))
    return out


def judged(rec, spec):
    """(reason that drops the run, warning) for the adapter's `screen`: "on", "any" or left out."""
    if not rec:
        return (NOT_READ + "not recorded, and the adapter asks for a lit, unlocked screen", "") if spec == "on" else ("", "")
    seen, said = states(rec), []
    changed = len(distinct(rec)) > 1
    if changed:
        said.append("it changed during the run: " + " -> ".join(distinct(rec)))
    dark = [s for s in seen if s.get("locked") or s.get("display") == "off"]
    unread = [s for s in seen if not lit(s) and s not in dark]
    if spec == "on":
        if dark or unread:
            said.insert(0, "the adapter asks for a lit, unlocked screen: " + words((dark or unread)[0]))
        return (NOT_READ + "; ".join(said), "") if said else ("", "")
    if dark:
        said.insert(0, "absolute speeds hold for a dark screen only (%s)" % words(dark[0]))
    elif unread:
        said.insert(0, "absolute speeds are not known to hold with a lit screen (%s)" % words(unread[0]))
    return "", (NOT_READ + "; ".join(said)) if said else ""


def lines(runs, spec):
    """The lines of a verdict: what each screen state means for the runs, and a loud one when the runs did not have the same screen."""
    warns, seen = {}, {}
    for r in runs:
        rec = r.get("screen")
        if rec:
            w = judged(rec, spec)[1]
            if w:
                warns.setdefault(w, []).append(str(r.get("idx")))
            seen.setdefault(" then ".join(distinct(rec)), []).append(str(r.get("idx")))
    out = ["WARN run %s, %s" % (",".join(v), w) for w, v in warns.items()]
    if len(seen) > 1:
        out.insert(0, "WARN THE RUNS HAD DIFFERENT SCREENS, their speeds are not comparable: " + "; ".join("run %s: %s" % (",".join(v), k) for k, v in seen.items()))
    return out


class Watch:
    """The record of one run: a look at the start, one every EVERY_S while it lasts, one at the end."""

    def __init__(self, log=None, every_s=EVERY_S, look=read):
        self.look, self.log, self.t0, self.done = look, log or (lambda s: None), time.time(), threading.Event()
        self.rec = {"start": look(), "changes": []}
        self.last = self.rec["start"]
        self.thread = threading.Thread(target=self._loop, args=(every_s,), daemon=True)
        self.thread.start()

    def _note(self, s):
        if words(s) != words(self.last):
            t = round(time.time() - self.t0, 1)
            self.rec["changes"].append({"t": t, "state": s})
            self.log("SCREEN changed %.0f s after the launch: %s" % (t, words(s)))
            self.last = s

    def _loop(self, every_s):
        while not self.done.wait(every_s):
            s = self.look()
            if not self.done.is_set():
                self._note(s)

    def stop(self):
        if not self.done.is_set():
            self.done.set()
            self.thread.join(30)
            self.rec["end"] = self.look()
            self._note(self.rec["end"])
        return self.rec


if __name__ == "__main__":
    print(json.dumps({"users": [{k: u[k] for k in ("kCGSSessionOnConsoleKey", "CGSSessionScreenIsLocked") if k in u} for u in console_users() or []] or None,
                      "displays": displays()}))
