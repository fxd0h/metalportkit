"""Places where tools leave large files, with their sizes (`runkit doctor --dumps`), and an xctrace recording that takes away what
it left there itself (`runkit-critpath record`). The check deletes nothing."""
import ctypes, glob, json, os, re, subprocess, sys, tempfile, time

import runkit_config as cfg

LEFT = re.compile(r"^instruments.*\.ktrace$|^instruments\w+$|\.ktrace$")      # raw files of xctrace and Instruments


def user_temp():
    f = os.environ.get("MPK_RUNKIT_DUMPS_TEMP")
    if f:
        return f
    try:
        return os.confstr("CS_DARWIN_USER_TEMP_DIR") or tempfile.gettempdir()
    except (ValueError, OSError):
        return tempfile.gettempdir()


def size(path):
    """Bytes on disk, links not followed."""
    try:
        total = os.lstat(path).st_blocks * 512
    except OSError:
        return 0
    if os.path.isdir(path) and not os.path.islink(path):
        for d, ds, fs in os.walk(path):
            for x in fs + ds:
                try:
                    total += os.lstat(os.path.join(d, x)).st_blocks * 512
                except OSError:
                    pass
    return total


def places():
    """[(what, glob)]: the built-in ones and [dumps] places = ["what=glob", ...]."""
    t = user_temp()
    out = [("xctrace raw files", os.path.join(t, "instruments*")), ("kernel traces", os.path.join(t, "*.ktrace")), ("traces in the temp folder", os.path.join(t, "*.trace")),
           ("GPU captures in the temp folder", os.path.join(t, "*.gputrace"))]
    if not os.environ.get("MPK_RUNKIT_DUMPS_TEMP"):
        out += [("core files", "/cores/*"), ("crash reports", "~/Library/Logs/DiagnosticReports"), ("Instruments documents", "~/Library/Caches/com.apple.dt.instruments")]
    more = cfg.get("dumps", "places", [])
    for x in (more.split(",") if isinstance(more, str) else more):
        what, eq, g = str(x).partition("=")
        if eq:
            out.append((what.strip(), g.strip()))
    return out


def look():
    seen, rows = set(), []
    for what, g in places():
        fs = [f for f in glob.glob(cfg.expand(g)) if f not in seen]
        seen.update(fs)
        n = sum(size(f) for f in fs)
        if n:
            rows.append(dict(what=what, where=g, files=len(fs), bytes=n, oldest=min(os.lstat(f).st_mtime for f in fs)))
    return rows


def doctor(as_json=False):
    limit = float(cfg.get("dumps", "limit_gb", 5))
    rows = look()
    over = [r for r in rows if r["bytes"] > limit * 1e9]
    if as_json:
        print(json.dumps(dict(format="runkit.dumps", version=1, verdict="FAIL" if over else "CLEAN", limit_gb=limit, places=rows)))
    else:
        for r in rows:
            print("%s %8.2f GB  %d file(s), oldest %s  %s  %s" % ("OVER" if r in over else "ok  ", r["bytes"] / 1e9, r["files"], time.strftime("%F", time.localtime(r["oldest"])), r["what"], r["where"]))
        print("DOCTOR dumps verdict=%s total=%.2fGB over=%d limit=%gGB each" % ("FAIL" if over else "CLEAN", sum(r["bytes"] for r in rows) / 1e9, len(over), limit))
    return 1 if over else 0


# ------------------------------------------------------------------ record
def snapshot(d):
    try:
        return {f: os.lstat(os.path.join(d, f)).st_ino for f in os.listdir(d) if LEFT.search(f)}
    except OSError:
        return {}


def users(path):
    """pids that have the file open; None = could not tell. Asked of the kernel for this one path: lsof looks at every mounted disk
    and can wait for one of them."""
    try:
        f = ctypes.CDLL("/usr/lib/libproc.dylib").proc_listpidspath
        buf = (ctypes.c_int * 1024)()
        n = f(1, 0, os.fsencode(path), 0, buf, ctypes.sizeof(buf))              # 1 = PROC_ALL_PIDS
    except (OSError, AttributeError):
        return None
    return None if n < 0 else [x for x in buf[:n // ctypes.sizeof(ctypes.c_int)] if x]


def drop(path):
    """Take one file or folder tree away, never through a link."""
    if os.path.isdir(path) and not os.path.islink(path):
        for d, ds, fs in os.walk(path, topdown=False):
            for x in fs:
                os.unlink(os.path.join(d, x))
            for x in ds:
                p = os.path.join(d, x)
                os.unlink(p) if os.path.islink(p) else os.rmdir(p)
        os.rmdir(path)
    else:
        os.unlink(path)


RECORD_USAGE = """runkit-critpath record OUT.trace [xctrace record options: --template T --attach PID --time-limit 10s ...]
  xctrace record, and then the raw files it left are taken away. xctrace writes into a folder of its own beside OUT (TMPDIR), which
  goes at the end; raw files that appeared in the user's temp folder meanwhile go only when no other recording runs and nobody has them open.
  What stays is named, and the size of the trace. Exit: xctrace's own code; 3 when it wrote no trace; 2 usage.
"""


GAME_USAGE = """runkit-critpath game PID SECONDS OUT.trace
  `record` with Apple's template Game Performance, attached to the running program PID, for SECONDS. The last line says the size
  of the trace (size=): tens of MB a second and more, also for a program that does little.
"""


def game(argv):
    if "-h" in argv or "--help" in argv:
        sys.stdout.write(GAME_USAGE)
        return 0
    if len(argv) != 3 or not argv[0].isdigit() or not argv[1].isdigit() or int(argv[0]) <= 1 or int(argv[1]) < 1:
        sys.stderr.write(GAME_USAGE)
        return 2
    try:
        os.kill(int(argv[0]), 0)
    except ProcessLookupError:
        sys.stderr.write("runkit-critpath game: no process %s\n" % argv[0])
        return 2
    except PermissionError:
        pass
    return record([argv[2], "--template", "Game Performance", "--attach", argv[0], "--time-limit", argv[1] + "s"])


def record(argv, run=subprocess.call):
    if not argv or argv[0].startswith("-"):
        sys.stdout.write(RECORD_USAGE)
        return 0 if argv and argv[0] in ("-h", "--help") else 2
    out, rest = os.path.abspath(argv[0]), argv[1:]
    if os.path.exists(out) or "--output" in rest:
        sys.stderr.write("runkit-critpath record: %s\n" % ("%s exists" % out if os.path.exists(out) else "the output is the first argument, not --output"))
        return 2
    import runkit_jobs as J
    cmd = os.environ.get("MPK_RUNKIT_XCTRACE_CMD", "xcrun xctrace").split()
    others = lambda: [p for p in J.running_pids(os.environ.get("MPK_RUNKIT_XCTRACE_NAME", "xctrace"))]
    temp, before = user_temp(), None
    os.makedirs(os.path.dirname(out), exist_ok=True)
    alone = not others()
    before = snapshot(temp)
    own = tempfile.mkdtemp(prefix=".xctrace-", dir=os.path.dirname(out))
    try:
        rc = run(cmd + ["record", "--output", out] + rest, env=dict(os.environ, TMPDIR=own + "/"), stdin=subprocess.DEVNULL)
    finally:
        freed, kept = size(own), []
        drop(own)
        alone = alone and not others()
        for f, ino in snapshot(temp).items():
            if before.get(f) == ino:
                continue                    # it was there before: not ours
            p = os.path.join(temp, f)
            who = users(p)
            if not alone or who is None or who:
                kept.append(p)
                continue
            n = size(p)
            try:
                drop(p)
                freed += n
            except OSError:
                kept.append(p)
        for p in kept:
            print("KEPT %s (%.2f GB): another recording ran, or it is open" % (p, size(p) / 1e9))
        print("RECORD out=%s rc=%s size=%s raw_files_freed=%.3fGB kept=%d" % (out, locals().get("rc", "?"), "%.1fMB" % (size(out) / 1e6) if os.path.exists(out) else "none", freed / 1e9, len(kept)), flush=True)
    return rc if rc else 0 if os.path.exists(out) else 3
