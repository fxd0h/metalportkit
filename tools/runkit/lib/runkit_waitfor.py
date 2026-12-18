#!/usr/bin/env python3
"""runkit-waitfor: wait for a run to finish on a pid or a done-file, never on a process-name pattern.

  runkit-waitfor --pid N | --file PATH [--done-regex RE] [--fail-regex RE ...] [--timeout S] [--interval S]
  runkit-waitfor --selftest

Do not write `while pgrep -f PATTERN; do sleep; done`: the waiting shell's own command line contains PATTERN, so it matches
itself and waits forever. Here the wait is on a pid (alive and not a zombie) or on a file:
  --pid N        done when process N is gone (or a zombie)
  --file PATH    done when PATH exists and, if --done-regex is given, a line matches it
  --fail-regex   (repeatable, e.g. 'REFUSED|PARITY FAIL|BUILD-FAIL') a line of PATH matching it ends the wait as failed, checked first
Exit 0 done, 3 failed (prints the matching line), 4 timeout, 2 usage."""
import os, re, subprocess, sys, tempfile, time


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    st = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(st) and not st.startswith("Z")


def wait(pid=None, path=None, done_re=None, fail_res=(), timeout=None, interval=1.0):
    """returns (code, line)"""
    t0 = time.time(); fails = [re.compile(r) for r in fail_res]; dre = re.compile(done_re) if done_re else None
    while True:
        if path and os.path.exists(path):
            try:
                lines = open(path, errors="replace").read().splitlines()
            except OSError:
                lines = []
            for ln in lines:
                if any(f.search(ln) for f in fails):
                    return 3, ln
            if dre is None:
                return 0, "file exists"
            for ln in lines:
                if dre.search(ln):
                    return 0, ln
        if pid is not None and not alive(pid):
            return 0, "pid %d gone" % pid
        if timeout is not None and time.time() - t0 >= timeout:
            return 4, "timeout after %ss" % timeout
        time.sleep(interval)


def selftest():
    import threading
    d = tempfile.mkdtemp(dir=os.environ.get("MPK_RUNKIT_TEST_DIR") or None); bad = []
    def chk(name, got, want):
        if got != want: bad.append("%s: got %r want %r" % (name, got, want))
    c = subprocess.Popen(["sleep", "1"]); t = time.time()
    chk("pid", wait(pid=c.pid, timeout=10, interval=0.1)[0], 0); chk("pid waited", time.time() - t >= 0.5, True)   # zombie counts as gone
    c.wait()
    f = os.path.join(d, "done.log"); open(f, "w").write("working\n")
    threading.Timer(0.5, lambda: open(f, "a").write("all DONE\n")).start()
    chk("done-file", wait(path=f, done_re="DONE", timeout=10, interval=0.1)[0], 0)
    g = os.path.join(d, "fail.log"); open(g, "w").write("working\n")
    threading.Timer(0.5, lambda: open(g, "a").write("x REFUSED y\n")).start()
    rc, ln = wait(path=g, done_re="DONE", fail_res=["REFUSED|PARITY FAIL"], timeout=10, interval=0.1)
    chk("fail-file", rc, 3); chk("fail line", "REFUSED" in ln, True)
    chk("timeout", wait(path=os.path.join(d, "never"), timeout=0.5, interval=0.1)[0], 4)
    chk("cli usage", subprocess.run([sys.executable, __file__]).returncode, 2)
    for b in bad: print("FAIL", b)
    print("runkit-waitfor selftest:", "FAIL" if bad else "ok"); return 1 if bad else 0


def main(argv):
    import argparse
    if "--selftest" in argv: return selftest()
    p = argparse.ArgumentParser(prog="runkit-waitfor", description=__doc__.split("\n")[0])
    p.add_argument("--pid", type=int); p.add_argument("--file"); p.add_argument("--done-regex")
    p.add_argument("--fail-regex", action="append", default=[]); p.add_argument("--timeout", type=float); p.add_argument("--interval", type=float, default=1.0)
    o = p.parse_args(argv)
    if o.pid is None and not o.file:
        print("usage: need --pid or --file (never wait on a process-name pattern)", file=sys.stderr); return 2
    rc, ln = wait(o.pid, o.file, o.done_regex, o.fail_regex, o.timeout, o.interval)
    print(("DONE: " if rc == 0 else "FAILED: " if rc == 3 else "TIMEOUT: ") + ln); return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
