"""Tests that need no numpy: `times`, the `gate` shortcut, the shared digest, exit codes. Run: python3 tests/test_nonumpy.py"""
import json
import os
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "..", "lib"))

from framediff import cli  # noqa: E402
from mpk_digest import digest128  # noqa: E402


def workdir(name):
    base = os.environ.get("MPK_TEST_DIR") or os.path.join(ROOT, "..", "..", "target", "mpk-test")
    d = os.path.join(base, "framediff-nonumpy-%d" % os.getpid(), name)
    os.makedirs(d, exist_ok=True)
    return d


def write_run(path, frames):
    os.makedirs(os.path.join(path, "frames"))
    with open(os.path.join(path, "framediff.json"), "w") as f:
        json.dump({"format": "framediff", "version": 2, "producer": "t", "frames": len(frames), "meta": {}}, f)
    for n, fr in enumerate(frames):
        passes = [dict(index=i, targets=[], buffers=[], **p) for i, p in enumerate(fr["passes"])]
        with open(os.path.join(path, "frames", "%06d.json" % n), "w") as f:
            json.dump({"frame": n, "passes": passes}, f)
    return path


class Digest(unittest.TestCase):
    def test_vectors(self):
        self.assertEqual(digest128(b""), "7f6f1c449aa96059837ac644a86479a2")
        self.assertEqual(digest128(b"abc"), "3393659aa7a09c205fb9cc9b7cc3f805")
        self.assertEqual(digest128(bytes(range(256))), "cf62b68412d4bfb3c678e14a0e5c36cd")


class Times(unittest.TestCase):
    """framediff describes (per-pass times of each run); runkit-speed-gate judges. No thresholds live in framediff."""

    def mk(self, d, n, ms):
        return write_run(os.path.join(d, n), [dict(passes=[dict(name="p", gpu_ms=ms + i * 0.01), dict(name="q", gpu_ms=3.0)]) for i in range(5)])

    def test_times_writes_one_tsv_per_repeat(self):
        d = workdir("times")
        runs = [self.mk(d, "r%d" % i, 2.0 + 0.02 * i) for i in range(3)]
        self.assertEqual(cli.main(["times"] + runs + ["--out", os.path.join(d, "t")]), 0)
        files = sorted(os.listdir(os.path.join(d, "t")))
        self.assertEqual(len(files), 3)
        rows = open(os.path.join(d, "t", files[0])).read().splitlines()
        self.assertEqual(rows[0], "# framediff.times 1")
        got = dict(r.split("\t") for r in rows[1:])
        self.assertAlmostEqual(float(got["p"]), 2.02, places=5, msg="median of the pass over its frames")
        self.assertAlmostEqual(float(got["q"]), 3.0, places=5)

    def test_run_without_times_is_input_error(self):
        d = workdir("times-none")
        r = write_run(os.path.join(d, "x"), [dict(passes=[dict(name="p")])])
        self.assertEqual(cli.main(["times", r, "--out", os.path.join(d, "t")]), 3)

    def test_gate_hands_over_to_runkit_speed_gate(self):
        sg = os.path.join(ROOT, "..", "runkit", "bin", "runkit-speed-gate")
        if not os.path.isfile(sg):
            self.skipTest("runkit-speed-gate not in this checkout")
        d = workdir("gate")
        refs = [self.mk(d, "r%d" % i, 2.0 + 0.02 * i) for i in range(3)]
        good = [self.mk(d, "g%d" % i, 2.0 + 0.02 * i) for i in range(3)]
        slow = [self.mk(d, "s%d" % i, 3.0 + 0.02 * i) for i in range(3)]
        w = os.path.join(d, "w")
        self.assertEqual(cli.main(["gate", "--speed-gate", sg, "--work", w, "--ref"] + refs + ["--cand"] + good), 0)
        self.assertEqual(cli.main(["gate", "--speed-gate", sg, "--work", w, "--ref"] + refs + ["--cand"] + slow), 1)
        self.assertEqual(cli.main(["gate", "--speed-gate", os.path.join(d, "missing"), "--work", w, "--ref"] + refs + ["--cand"] + good), 4)




if __name__ == "__main__":
    unittest.main()
