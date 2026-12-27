"""A slow machine, made on purpose: loaded by every python3 of a test run whose PYTHONPATH names this folder (slow-machine.sh).
MPK_TEST_SLOW_S = the longest delay: before every program start, and before every look at a job record or at the process table."""
import builtins, os, random, subprocess, time

_top = float(os.environ.get("MPK_TEST_SLOW_S") or 0)
if _top > 0:
    def _late():
        time.sleep(random.random() * _top)

    _popen, _open = subprocess.Popen.__init__, builtins.open

    def popen(self, *a, **k):
        _late()
        _popen(self, *a, **k)

    def look(f, *a, **k):
        s = f if isinstance(f, str) else ""
        if "/jobs/" in s and s.endswith(".json") and (not a or a[0].startswith("r")):
            time.sleep(random.random() * _top / 20)      # a command reads many records: a small share each
        return _open(f, *a, **k)

    subprocess.Popen.__init__, builtins.open = popen, look
    _late()      # the start of this program itself
