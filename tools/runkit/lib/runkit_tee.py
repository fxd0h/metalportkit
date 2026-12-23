"""Keep a copy of a job's output that goes to a pipe or a terminal (used by runkit_jobs.py; a process of its own).

  runkit_tee.py LOG CAP_BYTES IN:OUT [IN:OUT ...]     copy each inherited descriptor IN to OUT and to LOG, until every IN ends

Like `cmd | tee LOG`: the reader of OUT gets every byte in order; when it goes away, the job gets its SIGPIPE as before.
It does not depend on the supervisor: a job whose supervisor was killed keeps its output. LOG holds the end of the
output: above CAP_BYTES its older half is dropped, so a job that streams gigabytes keeps a small file."""
import os, select, signal, sys

NOTE = b"[runkit: older output dropped]\n"


def put(fd, b):
    while b:
        try:
            b = b[os.write(fd, b):]
        except BlockingIOError:                      # the caller gave a non-blocking pipe: wait until it takes more
            select.select([], [fd], [])


def main(argv):
    log, cap, pairs = argv[0], int(argv[1]), dict(map(int, a.split(":")) for a in argv[2:])
    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, signal.SIG_IGN)            # it ends when the job's output ends
    try:
        lf = os.open(log, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError:
        lf = None
    size = 0
    while pairs:
        for i in select.select(list(pairs), [], [])[0]:
            try:
                b = os.read(i, 1 << 16)
            except OSError:                          # the terminal side of a job that ended
                b = b""
            if lf is not None and b:
                try:
                    put(lf, b)
                    size += len(b)
                    if size > cap:
                        keep = os.pread(lf, cap // 2, size - cap // 2)
                        keep = NOTE + keep[keep.find(b"\n") + 1:]
                        os.ftruncate(lf, 0)
                        os.lseek(lf, 0, os.SEEK_SET)
                        put(lf, keep)
                        size = len(keep)
                except OSError:                      # a full disk must not stop the job
                    os.close(lf)
                    lf = None
            try:
                put(pairs[i], b)
            except OSError:                          # nobody reads any more
                b = b""
            if not b:
                os.close(i)
                del pairs[i]
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
