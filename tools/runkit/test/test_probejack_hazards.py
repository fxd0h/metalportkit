"""End to end: a synthetic producer (crates/probejack/examples/hz_scenarios.rs, the probejack hazard API) -> ringtrace shared
memory -> ringtrace-collect -> `runkit-hazards probejack`, for each hazard class, positive and negative, plus coverage
(producer drops, labels, torn records) and a few format-level tests built in Python.
Needs: cargo, zstd, numpy. Run: python3 -m unittest tools/runkit/test/test_probejack_hazards.py"""
import json, os, shutil, struct, subprocess, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, "..", "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
import runkit_hazards as H

try:
    import numpy  # noqa: F401
    HAVE = shutil.which("cargo") and (shutil.which("zstd") or os.path.exists("/opt/homebrew/bin/zstd"))
except ImportError:
    HAVE = False
TARGET = os.environ.get("CARGO_TARGET_DIR", os.path.join(ROOT, "target"))
OUT = os.path.join(os.environ.get("MPK_TEST_DIR", os.path.join(TARGET, "mpk-test")), "probejack-hazards")
CLI = os.path.join(HERE, "..", "bin", "runkit-hazards")


def analyse_file(path, min_reads=1):
    fn, notes, limits, caveats = H.load_adapter("probejack")
    return H.analyse(fn(path, {}), notes=notes, limits=limits, caveats=caveats, source=path, min_reads=min_reads)


@unittest.skipUnless(HAVE, "needs cargo, zstd and numpy")
class Scenarios(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        subprocess.run(["cargo", "build", "-q", "-p", "probejack", "--examples"], cwd=ROOT, check=True)
        subprocess.run(["cargo", "build", "-q", "-p", "ringtrace-tools"], cwd=ROOT, check=True)
        os.makedirs(OUT, exist_ok=True)
        cls.prod = os.path.join(TARGET, "debug", "examples", "hz_scenarios")
        cls.coll = os.path.join(TARGET, "debug", "ringtrace-collect")

    def trace(self, scenario, cap_log2=12, sample=None):
        shm = "pjhz%d%s" % (os.getpid(), scenario[:8].replace("_", ""))
        out = os.path.join(OUT, scenario + ".rtr.zst")
        env = dict(os.environ, MPK_PROBEJACK_LEVEL="hazards", MPK_PROBEJACK_SHM=shm, MPK_PROBEJACK_CAP_LOG2=str(cap_log2))
        if sample:
            env["MPK_PROBEJACK_HZ_SAMPLE"] = sample
        subprocess.run([self.prod, scenario], env=env, check=True)
        subprocess.run([self.coll, "--shm", shm, "--out", out], check=True, capture_output=True, timeout=60)
        return out

    def count(self, scenario, hazard, **kw):
        r = analyse_file(self.trace(scenario, **kw))
        h = r["hazards"][hazard]
        return h["count"], h, r

    def test_every_class_positive_and_negative(self):
        cases = [
            ("WRITE_WHILE_IN_FLIGHT", "wwif_pos", 1), ("WRITE_WHILE_IN_FLIGHT", "wwif_neg", 0),
            ("READ_BEFORE_WRITE_ORDERED", "rbwo_pos", 1), ("READ_BEFORE_WRITE_ORDERED", "rbwo_neg", 0),
            ("READ_BEFORE_WRITE_ORDERED", "rbwo_wait_older", 1), ("READ_BEFORE_WRITE_ORDERED", "rbwo_barrier_same_cb", 0),
            ("STALE_READ", "stale_pos", 1), ("STALE_READ", "stale_neg", 0),
            ("NOT_RESIDENT", "notres_pos", 1), ("NOT_RESIDENT", "notres_neg", 0),
            ("NOT_RESIDENT", "notres_other_queue", 1), ("NOT_RESIDENT", "notres_use_set", 0),
            ("TABLE_UPDATED_IN_FLIGHT", "table_pos", 1), ("TABLE_UPDATED_IN_FLIGHT", "table_neg", 0),
            ("READ_UNWRITTEN", "unwritten_pos", 1), ("READ_UNWRITTEN", "unwritten_neg", 0),
            ("READ_AFTER_DESTROY", "destroy_pos", 1), ("READ_AFTER_DESTROY", "destroy_kept_neg", 0),
            ("READ_AFTER_DESTROY", "destroy_recreated_neg", 0),
            ("STALE_READ", "dec_kept_pos", 1), ("STALE_READ", "dec_skipped_neg", 0), ("STALE_READ", "dec_none_pos", 0),
            ("STALE_READ", "dec_kept_then_uploaded_neg", 0),
            ("NO_UPLOAD_DECISION", "dec_none_pos", 1), ("NO_UPLOAD_DECISION", "dec_skipped_neg", 0), ("NO_UPLOAD_DECISION", "dec_kept_pos", 0),
            ("WRITE_WHILE_IN_FLIGHT", "backing_shared_pos", 1), ("WRITE_WHILE_IN_FLIGHT", "backing_copied_neg", 0),
            ("GPU_OVERWRITE_IN_FLIGHT", "gpuow_pos", 1), ("GPU_OVERWRITE_IN_FLIGHT", "gpuow_neg", 0),
            ("GPU_OVERWRITE_IN_FLIGHT", "gpuow_same_queue_neg", 0),
        ]
        for hazard, scenario, want in cases:
            with self.subTest(scenario=scenario):
                n, h, r = self.count(scenario, hazard)
                self.assertTrue(h["coverage"].startswith("checked"), "%s: %s" % (scenario, h["coverage"]))   # a 0 here is a checked 0
                self.assertEqual(n, want, "%s %s" % (scenario, h["first"]))
                self.assertGreater(sum(h["inputs"].values()), 0)

    def test_backing_copied_is_counted_as_info(self):
        r = analyse_file(self.trace("backing_copied_neg"))
        self.assertEqual(r["info"].get("source_write_during_use"), 1)
        self.assertNotIn("caveat: no resource_create carries a backing", r["hazards"]["WRITE_WHILE_IN_FLIGHT"]["coverage"])

    def test_negatives_are_clean_on_every_class(self):
        for scenario in ("dec_skipped_neg", "dec_kept_then_uploaded_neg", "backing_copied_neg", "gpuow_neg", "gpuow_same_queue_neg", "wwif_neg", "rbwo_neg", "stale_neg", "notres_neg", "table_neg", "unwritten_neg", "destroy_kept_neg"):
            with self.subTest(scenario=scenario):
                r = analyse_file(self.trace(scenario))
                for h, d in r["hazards"].items():
                    self.assertEqual(d["count"], 0, "%s %s: %s" % (scenario, h, d["first"]))

    def test_positive_names_the_resource_and_program(self):
        n, h, r = self.count("labels", "WRITE_WHILE_IN_FLIGHT")
        self.assertEqual(n, 1)
        self.assertIn("shadow.depth", h["first"][0]["res"])
        self.assertIn("blur", str(h["first"][0]["program"]))

    def test_unchecked_class_says_why_never_zero(self):
        r = analyse_file(self.trace("wwif_neg"))
        self.assertTrue(r["hazards"]["TABLE_UPDATED_IN_FLIGHT"]["coverage"].startswith("NOT CHECKABLE"))
        self.assertTrue(r["hazards"]["PROBE_BAD_READ"]["coverage"].startswith("NOT CHECKABLE"))
        txt = H.to_text(r)
        self.assertNotIn("TABLE_UPDATED_IN_FLIGHT    count=", txt)

    def test_too_few_reads_prints_na(self):
        r = analyse_file(self.trace("wwif_neg"), min_reads=1000)
        self.assertTrue(r["hazards"]["WRITE_WHILE_IN_FLIGHT"]["coverage"].startswith("n/a (reads="))

    def test_producer_drops_are_reported(self):
        # 256-record ring, 2000 submissions: most events are dropped; the report says which kinds and refuses a clean verdict
        r = analyse_file(self.trace("overflow", cap_log2=8))
        notes = " ".join(r["notes"])
        self.assertIn("read emitted=", notes)
        self.assertIn("dropped=", notes)
        for h in ("WRITE_WHILE_IN_FLIGHT", "STALE_READ", "READ_UNWRITTEN"):
            self.assertIn("incomplete trace", r["hazards"][h]["coverage"], h)
            self.assertIn("dropped (ring full)", r["hazards"][h]["coverage"])

    def test_sampling_is_exact_and_reported(self):
        r = analyse_file(self.trace("many_reads", sample="read=4"))
        notes = " ".join(r["notes"])
        self.assertIn("read sampled 1/4, total 401 (written 100 + skipped 301)", notes)   # 400 loop reads + 1 warm-up read
        self.assertEqual(r["kinds"]["read"], 100)
        self.assertIn("sampled: read 1/4, total 401", r["hazards"]["STALE_READ"]["coverage"])
        self.assertIn("checked with", H.to_text(r))
        r = analyse_file(self.trace("many_reads"))   # no sampling: nothing about it
        self.assertNotIn("sampled", " ".join(r["notes"]))
        self.assertEqual(r["kinds"]["read"], 401)

    def test_cli_text_and_json(self):
        p = self.trace("rbwo_pos")
        j = os.path.join(OUT, "rbwo_pos.json")
        o = subprocess.run([sys.executable, CLI, p, "--min-reads", "1", "--json", j], capture_output=True, text=True)
        self.assertEqual(o.returncode, 0, o.stderr)
        self.assertIn("READ_BEFORE_WRITE_ORDERED  count=1", o.stdout)
        self.assertIn("checked with", o.stdout)
        self.assertEqual(json.load(open(j))["hazards"]["READ_BEFORE_WRITE_ORDERED"]["count"], 1)
        # default --min-reads (1000): the same trace has 1 read, so the class is n/a, not a number
        o = subprocess.run([sys.executable, CLI, "probejack", p], capture_output=True, text=True)
        self.assertIn("n/a (reads=1", o.stdout)

    def test_no_hazard_events_is_an_error_with_the_reason(self):
        # a trace made with hazards off: the producer writes nothing
        shm = "pjhz%doff" % os.getpid()
        out = os.path.join(OUT, "off.rtr.zst")
        env = dict(os.environ, MPK_PROBEJACK_LEVEL="events", MPK_PROBEJACK_SHM=shm, MPK_PROBEJACK_CAP_LOG2="10")
        subprocess.run([self.prod, "wwif_pos"], env=env, check=True)
        subprocess.run([self.coll, "--shm", shm, "--out", out], check=True, capture_output=True, timeout=60)
        o = subprocess.run([sys.executable, CLI, "probejack", out], capture_output=True, text=True)
        self.assertEqual(o.returncode, 1)
        self.assertIn("MPK_PROBEJACK_LEVEL=hazards", o.stderr)


def write_rtr(path, recs, meta="", layout="rows", freq=1e9):
    """A ringtrace file (uncompressed blocks) from (ring, ts, id, a, b) tuples: what the collector writes, made by hand."""
    def block(kind, ring, n, base, payload):
        return struct.pack("<IIIIQQ", 0x4b425452, kind, ring, n, base, 0) + payload
    out = block(0, 0, 0, 0, ("freq=%d\nlayout=%s\n" % (freq, layout)).encode())
    for ring in sorted({r[0] for r in recs}):
        rs = [r for r in recs if r[0] == ring]
        prev, body = rs[0][1], b""
        for _, ts, rid, a, b in rs:
            body += struct.pack("<QQQQ", ts - prev, rid | ring << 32 | 1 << 48, a, b)
            prev = ts
        out += block(1, ring, len(rs), rs[0][1], body)
    out += block(3, 0, 0, 0, meta.encode())
    open(path, "wb").write(out)


@unittest.skipUnless(HAVE, "needs numpy")
class Format(unittest.TestCase):
    """Reader behaviour on hand-made files: torn records, producer coverage lines, per-ring pairing of head and continuation."""
    def setUp(self):
        os.makedirs(OUT, exist_ok=True)

    def test_continuation_pairs_per_ring_and_torn_is_counted(self):
        p = os.path.join(OUT, "fmt1.rtr")
        N = 0xFFFFFFFFFFFFFFFF
        recs = [
            (0, 10, 0x0300, 5, 1),                 # cb_encode cb=5 q=1
            (0, 11, 0x0312, 0x77, 5), (1, 11, 0x0303, 9, 1),   # read head (ring 0), a completion on ring 1 in between (other ring)
            (0, 12, 0x03FF, 0x55, 3),              # its continuation: program 0x55, gen 3
            (0, 13, 0x0312, 0x78, 5),              # a head ...
            (0, 14, 0x0303, 5, 1),                 # ... followed by a non-continuation: torn
            (0, 15, 0x03FF, 1, 2),                 # continuation with no head: torn
        ]
        write_rtr(p, recs, meta="pj.hz.read=2,5,0\n")
        r = analyse_file(p)
        self.assertEqual(r["kinds"].get("read"), 1)
        self.assertTrue(any("torn records: 2" in n for n in r["notes"]), r["notes"])
        self.assertTrue(any("read emitted=2 dropped=5" in n for n in r["notes"]), r["notes"])
        self.assertIn("incomplete trace", r["hazards"]["STALE_READ"]["coverage"])

    def test_no_coverage_meta_is_said(self):
        p = os.path.join(OUT, "fmt2.rtr")
        write_rtr(p, [(0, 1, 0x0300, 1, 1), (0, 2, 0x0301, 1, 1)])
        r = analyse_file(p)
        self.assertTrue(any("no producer coverage" in n for n in r["notes"]))

    def test_all_reads_lost_is_not_a_clean_zero(self):
        p = os.path.join(OUT, "fmt3.rtr")
        write_rtr(p, [(0, 1, 0x0300, 1, 1), (0, 2, 0x0301, 1, 1), (0, 3, 0x0303, 1, 1)], meta="pj.hz.read=0,40,0\n")
        r = analyse_file(p)
        for h in ("READ_UNWRITTEN", "STALE_READ"):
            self.assertTrue(r["hazards"][h]["coverage"].startswith("NOT CHECKABLE"), r["hazards"][h]["coverage"])

    def test_layouts_planes_and_cols_read_the_same(self):
        # cols layout: four u64 columns per chunk
        p = os.path.join(OUT, "fmt4.rtr")
        recs = [(0, 5, 0x0300, 1, 1), (0, 9, 0x0301, 1, 1), (0, 20, 0x0303, 1, 1)]
        raw = struct.pack("<IIIIQQ", 0x4b425452, 0, 0, 0, 0, 0) + b"freq=1000000000\nlayout=cols\n"
        cols = [[], [], [], []]
        prev = recs[0][1]
        for _, ts, rid, a, b in recs:
            cols[0].append(ts - prev); cols[1].append(rid | 1 << 48); cols[2].append(a); cols[3].append(b); prev = ts
        raw += struct.pack("<IIIIQQ", 0x4b425452, 1, 0, 3, 5, 0) + b"".join(struct.pack("<3Q", *c) for c in cols)
        open(p, "wb").write(raw)
        r = analyse_file(p)
        self.assertEqual(r["kinds"], {"cb_encode": 1, "cb_commit": 1, "cb_completed": 1})
        self.assertEqual(r["command_buffers"], 1)


if __name__ == "__main__":
    unittest.main()
