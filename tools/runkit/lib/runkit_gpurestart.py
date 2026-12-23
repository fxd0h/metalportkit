"""GPU restarts during a job, from the kernel log.

One fault restarts the GPU for EVERY process: other jobs fail or lose results without a word. So when a job ends, the
kernel log is read over the time of that job. macOS only: elsewhere, or when the log cannot be read in time, the answer is
None ("not known"), never 0. A restart is one `GPURestartBegin` line; the program the kernel blames is in
`Deny submissions/ignore app[NAME] with N GPURestarts`. A job sees every restart of the machine while it ran.
"""
import math, os, re, shlex, subprocess, sys, time

PREDICATE = 'processID == 0 AND (eventMessage CONTAINS "GPURestartBegin" OR eventMessage CONTAINS "GPURestarts in")'
BEGIN = re.compile(r"^\d{4}-\d\d-\d\d .*\bGPURestartBegin\b", re.M)
BLAMED = re.compile(r"Deny submissions/ignore app\[(.*?)\] with \d+ GPURestarts")
EX_VOID = 79


def parse(text):
    """-> (restarts, sorted names the log blames)"""
    return len(BEGIN.findall(text)), sorted(set(BLAMED.findall(text)))


def look(start, end, command=None, timeout=20.0):
    """-> (restarts, names) between two unix times, or None when the log cannot say."""
    if not command:
        if sys.platform != "darwin":
            return None
        command = "/usr/bin/log"
    when = lambda t: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))
    try:
        r = subprocess.run(shlex.split(command) + ["show", "--style", "compact", "--start", when(math.floor(start)),
                                                   "--end", when(math.ceil(end) + 2), "--predicate", PREDICATE],
                           capture_output=True, text=True, errors="replace", timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    # a log that was read always prints its column header, also when nothing matched
    if r.returncode or not re.search(r"^Timestamp\s", r.stdout, re.M):
        return None
    return parse(r.stdout)


def words(n, by):
    if n is None:
        return "gpu_restarts=not known"
    return "gpu_restarts=%d%s" % (n, " by=%s" % ",".join(by) if by else "")
