#!/usr/bin/env python3
"""Tests for `runkit-verdict work`: made-up counts with seeded faults (a hidden kind, a wrong loop weight, an output that differs)."""
import json, os, subprocess, sys, tempfile, unittest
HERE = os.path.dirname(os.path.realpath(__file__)); BIN = os.path.join(HERE, "..", "bin", "runkit-verdict")

BASE = {"instructions": 1000, "fp32": 500, "device loads": 100, "branches": 50, "temporary registers": 90, "spilled bytes": 64,
        "spill stores": 8, "spill reloads": 12}


def tsv(d, **change):
    return "".join("%s\t%g\n" % kv for kv in {**d, **{k.replace("_", " "): v for k, v in change.items()}}.items())


class Work(unittest.TestCase):
    def setUp(self):
        base = os.environ.get("MPK_RUNKIT_TEST_DIR") or os.path.join(HERE, "..", "scratch"); os.makedirs(base, exist_ok=True)
        self.d = tempfile.mkdtemp(dir=base)

    def w(self, n, s):
        p = os.path.join(self.d, n)
        with open(p, "w") as f:
            f.write(s)
        return p

    def run_(self, *a):
        return subprocess.run([sys.executable, BIN, "work", *a], capture_output=True, text=True)

    def judge(self, before, after, *a):
        made = () if "--from" in a or "produced-by" in after else ("--from", "build:b1, SWITCH=1")
        r = self.run_(self.w("b", before), self.w("a", after), "--json", *made, *a)
        self.assertEqual(r.stderr, "")
        j = json.loads(r.stdout)
        self.assertEqual(r.returncode, {"ACCEPT": 0, "REJECT": 1}.get(j["verdict"], 3))
        return j

    def kinds(self, j):
        return {k["kind"]: k["change"] for k in j["kinds"]}

    def test_accept_needs_the_output(self):
        a = tsv(BASE, instructions=980, device_loads=80)
        j = self.judge(tsv(BASE), a)
        self.assertEqual((j["verdict"], j["output"]["equal"]), ("NOT-ENOUGH-DATA", None))
        self.assertIn("runkit-compare digest --json", j["missing"][0]["command"])
        self.assertEqual(self.judge(tsv(BASE), a, "--equal", "same digests")["verdict"], "ACCEPT")

    def test_output_that_differs_is_rejected(self):
        j = self.judge(tsv(BASE), tsv(BASE, instructions=500, fp32=0), "--differs", "3 texels")
        self.assertEqual(j["verdict"], "REJECT")

    def test_compare_file(self):
        a = tsv(BASE, instructions=980, device_loads=80)
        c = {"keys": 4, "baselines": 2, "stable": 4, "noisy": 0, "differ": [], "missing": [], "noisy_outside": []}
        for change, want in (({}, "ACCEPT"), ({"differ": ["k"]}, "REJECT"), ({"missing": ["k"]}, "NOT-ENOUGH-DATA"), ({"stable": 0}, "NOT-ENOUGH-DATA"),
                             ({"noisy": 1, "stable": 3, "noisy_outside": ["k"]}, "NOT-ENOUGH-DATA")):
            self.assertEqual(self.judge(tsv(BASE), a, "--compare", self.w("c", json.dumps({**c, **change})))["verdict"], want, change)

    def test_compare_reads_what_runkit_compare_writes(self):
        off, on = self.w("off", "x\t1\ny\t2\n"), self.w("on", "x\t1\ny\t3\n")
        for last, want in ((off, "ACCEPT"), (on, "REJECT")):
            out = subprocess.run([sys.executable, os.path.join(os.path.dirname(BIN), "runkit-compare"), "digest", "--json", off, off, last], capture_output=True, text=True).stdout
            self.assertEqual(self.judge(tsv(BASE), tsv(BASE, instructions=980, device_loads=80), "--compare", self.w("c", out))["verdict"], want)

    def test_seeded_hidden_kind(self):
        """Every listed kind falls or stays, the total does not follow: something not listed rose."""
        j = self.judge(tsv(BASE), tsv(BASE, instructions=998, device_loads=60), "--equal", "x")
        self.assertEqual((j["verdict"], j["timing"]["rises"]), ("TIME-DECIDES", ["not itemised"]))
        self.assertIn("UNKNOWN:not_itemised", j["line"])
        self.assertEqual(self.kinds(j)["not itemised"], 38)

    def test_no_total_cannot_be_accepted(self):
        b = {k: v for k, v in BASE.items() if k != "instructions"}
        j = self.judge(tsv(b), tsv(b, device_loads=80), "--equal", "x")
        self.assertEqual(j["verdict"], "NOT-ENOUGH-DATA")
        self.assertIn("instructions", j["missing"][0]["command"])
        self.assertEqual(self.judge(tsv(b), tsv(b, device_loads=80), "--equal", "x", "--complete", "read in the listing")["verdict"], "ACCEPT")

    def test_unknown_kind_is_never_dropped(self):
        b = {**BASE, "zorp units": 5}
        a = {"instructions": 980, "device_loads": 80}
        j = self.judge(tsv(b), tsv(b, zorp_units=9, **a), "--equal", "x")
        self.assertEqual((j["verdict"], j["unknown"]), ("TIME-DECIDES", ["zorp units"]))
        self.assertIn("zorp units", self.run_(self.w("b", tsv(b)), self.w("a", tsv(b, **a))).stdout)          # shown although it did not change
        j = self.judge(tsv(b), tsv(b, zorp_units=1), "--equal", "x")
        self.assertEqual(j["verdict"], "NOT-ENOUGH-DATA")
        self.assertIn("--kind 'zorp units=KIND'", j["missing"][0]["command"])
        self.assertEqual(self.judge(tsv(b), tsv(b, zorp_units=1), "--equal", "x", "--kind", "zorp units=wake")["verdict"], "ACCEPT")

    def test_seeded_loop_weight(self):
        """Ten loads leave the entry and two enter a loop: less work when the loop runs 4 times, more when it runs 64."""
        b = "all\tinstructions\t100\nall\tload\t20\nbody\tinstructions\t50\nbody\tload\t5\n"
        a = "all\tinstructions\t90\nall\tload\t10\nbody\tinstructions\t52\nbody\tload\t7\n"
        j = self.judge(b, a, "--equal", "x")
        self.assertEqual(j["verdict"], "NOT-ENOUGH-DATA")
        self.assertIn("--loops body=N", j["missing"][0]["command"])
        for n, want, d in ((4, "ACCEPT", -2), (64, "NO-LESS-WORK", 118)):
            j = self.judge(b, a, "--equal", "x", "--loops", "body=%d" % n)
            self.assertEqual((j["verdict"], self.kinds(j)["load"]), (want, d))
        self.assertEqual(self.run_(self.w("b", b), self.w("a", a), "--loops", "bodi=4").returncode, 2)

    def test_rises_and_falls(self):
        a = tsv(BASE, instructions=1160, fp32=660, spilled_bytes=0)
        j = self.judge(tsv(BASE), a, "--equal", "x")
        self.assertEqual((j["verdict"], j["timing"]["rises"]), ("TIME-DECIDES", ["alu_f32"]))
        self.assertEqual(self.judge(tsv(BASE), tsv(BASE), "--equal", "x")["verdict"], "NOT-ENOUGH-DATA")

    def test_seeded_a_count_alone_never_drops_a_change(self):
        """Work only rises: its own verdict and exit 3. Exit 1 is left for an output that differs, and a broken input is not exit 1 either."""
        b, a = self.w("b", tsv(BASE)), self.w("a", tsv(BASE, instructions=1160, fp32=660))
        for proof in ((), ("--equal", "x")):
            for made in ((), ("--from", "build:b1"), ("--from", "experiment:e1")):
                r = self.run_(b, a, *proof, *made)
                self.assertEqual(r.returncode, 3)
                self.assertTrue(r.stdout.startswith("WORK verdict=NO-LESS-WORK "))
                self.assertIn("the count does not support it; only a timing can. Rises: alu_f32", r.stdout)
        j = json.loads(self.run_(b, a, "--equal", "x", "--json").stdout)
        self.assertEqual((j["verdict"], j["timing"]["rises"]), ("NO-LESS-WORK", ["alu_f32"]))
        self.assertEqual(self.run_(b, a, "--differs", "3 texels").returncode, 1)
        for x, t in (("b", tsv(BASE)), ("a", tsv(BASE, instructions=1160, fp32=660))):
            os.makedirs(os.path.join(self.d, "set" + x)); self.w(os.path.join("set" + x, "p"), t)
        d = [os.path.join(self.d, "set" + x) for x in "ba"]
        r = self.run_(*d, "--equal", "x")
        self.assertEqual((r.returncode, r.stdout.split()[1]), (3, "verdict=NO-LESS-WORK"))
        self.assertEqual(self.run_(*d, "--differs", "3 texels").returncode, 1)
        t = self.w("t", "tid\tname\tcpu_ms_per_s\tGinstr_per_s\tGcycles_per_s\n0x1\tw\n")
        self.assertEqual(self.run_(b, a, "--thread-counts", t, "--link", "w").returncode, 2)

    def test_calls_and_state(self):
        """Fewer calls that do more each: work is multiplied, registers are not."""
        j = self.judge(tsv(BASE), tsv(BASE, instructions=1100, fp32=600), "--equal", "x", "--calls", "10:5")
        self.assertEqual((j["verdict"], self.kinds(j)["alu_f32"], self.kinds(j)["registers"]), ("ACCEPT", -2000, 0))

    def test_counts_that_do_not_fit(self):
        self.assertEqual(self.judge(tsv(BASE), tsv(BASE, instructions=300), "--equal", "x")["verdict"], "NOT-ENOUGH-DATA")
        j = self.judge(tsv(BASE), tsv({k: v for k, v in BASE.items() if k != "branches"}), "--equal", "x")
        self.assertEqual(j["verdict"], "NOT-ENOUGH-DATA")
        self.assertIn("branch", j["missing"][0]["what"])
        self.assertEqual(self.judge("instructions=10\n", "instructions=9\n", "--equal", "x")["verdict"], "NOT-ENOUGH-DATA")

    def test_formats_agree(self):
        dump = lambda d: "stats={\n" + "".join('    "%s instruction count" = %d;\n' % kv for kv in d.items()) + "    Remarks = \"a = b\";\n}\n"
        b, a = {"FP32": 5, "Branch": 2}, {"FP32": 4, "Branch": 2}
        full = lambda f, d, t: f({**d, "": t}) if f is dump else f({**d, "instructions": t})
        kv = lambda d: "".join("%s=%d\n" % x for x in d.items())
        got = [self.kinds(self.judge(full(f, b, 10), full(f, a, 9), "--equal", "x")) for f in (dump, tsv, json.dumps, kv)]
        self.assertEqual(got[0], {"alu_f32": -1, "branch": 0, "not itemised": 0})
        self.assertTrue(all(g == got[0] for g in got), got)

    def test_place(self):
        b, a = tsv(BASE), tsv(BASE, instructions=980, device_loads=80)
        f = self.w("f.toml", 'share_ms = 2.5\nsource = "trace 1"\ncritical = false\nbehind = "the upload thread"\nbeside = ["raster"]\n')
        j = self.judge(b, a, "--equal", "x", "--frame", f)
        self.assertEqual((j["verdict"], j["upper_bound_ms"]["ms"], j["upper_bound_ms"]["shows_today"]), ("ACCEPT", 2.5, False))
        self.assertIn("until the upload thread is gone", " ".join(j["place"]))
        self.assertIn("hidden", " ".join(j["place"]))
        self.assertIsNone(self.judge(b, a, "--equal", "x")["upper_bound_ms"])
        self.assertEqual(self.run_(self.w("b", b), self.w("a", a), "--frame", self.w("g.toml", "shere_ms = 2\n")).returncode, 2)

    def test_waste_map(self):
        m = self.w("m", json.dumps([{"role": "render", "frame_ms": 20.0, "classes": {"driver": 3.0}, "lock_overlay": 0.5,
                                     "links": {"render": {"run": 6.0}, "render <- worker": {"run": 4.0, "wake": 0.2}}}]))
        b, a = tsv(BASE), tsv(BASE, instructions=980, device_loads=80)
        for link, ms in (("worker", 4.0), ("driver", 3.0)):
            self.assertEqual(self.judge(b, a, "--equal", "x", "--waste", m, "--link", link)["upper_bound_ms"]["ms"], ms)
        j = self.judge(b, a, "--equal", "x", "--waste", m, "--link", "audio")
        self.assertEqual((j["verdict"], j["upper_bound_ms"]), ("ACCEPT", None))
        self.assertIn("audio is not on the chain", " ".join(j["place"]))

    def test_contention_and_thread(self):
        b, a = "lock\t3\ninstructions\t90\nload\t20\n", "lock\t1\ninstructions\t80\nload\t10\n"
        t = self.w("t", "tid\tname\tlevel\tcpu_ms_per_s\tGinstr_per_s\tGcycles_per_s\tIPC\tGHz\tW\n0x1\tw\tP\t500\t2.0\t1.0\t2\t4\t1\n0x1\tw\tE\t100\t1.0\t1.0\t1\t2\t1\n")
        f = self.w("f.toml", "calls = 1000000\nfps = 30\nthreads = 8\n")
        s = " ".join(self.judge(b, a, "--equal", "x", "--frame", f, "--thread-counts", t, "--link", "w")["place"])
        self.assertIn("8 threads: lock", s)
        self.assertIn("IPC 1.50; the change is -10.00 %", s)

    def test_text_starts_with_the_line_and_json_has_it(self):
        x = (self.w("b", tsv(BASE)), self.w("a", tsv(BASE, spilled_bytes=0, branches=51, instructions=1001)))
        self.assertIn("from=not-named", self.run_(*x).stdout.splitlines()[0])
        self.assertEqual(self.run_(*x).stdout.splitlines()[0], json.loads(self.run_(*x, "--json").stdout)["line"])

    def test_bad_files(self):
        ok = self.w("ok", tsv(BASE))
        for s in ("", "load\tmany\n", "load\t1\nload\t2\n", "load\tnan\n"):
            r = self.run_(ok, self.w("bad", s))
            self.assertEqual((r.returncode, r.stdout), (2, ""), s)
        self.assertEqual(self.run_(ok, os.path.join(self.d, "none")).returncode, 2)

    def test_seeded_experiment_is_never_accepted(self):
        """The counts fall, but the program came from a rewrite that no build makes."""
        a = tsv(BASE, instructions=980, device_loads=80)
        j = self.judge(tsv(BASE), "# produced-by: experiment: rewritten by hand\n" + a, "--equal", "x")
        self.assertEqual((j["verdict"], j["origin"]["kind"]), ("POTENTIAL", "experiment"))
        self.assertEqual(self.judge(tsv(BASE), "# produced-by: build: b1, SWITCH=1\n" + a, "--equal", "x")["verdict"], "ACCEPT")
        r = self.run_(self.w("b", tsv(BASE)), self.w("a", a), "--equal", "x", "--json")
        self.assertEqual((r.returncode, json.loads(r.stdout)["verdict"]), (3, "NOT-ENOUGH-DATA"))
        self.assertIn("--from", json.loads(r.stdout)["missing"][0]["command"])
        self.assertEqual(self.run_(self.w("b", tsv(BASE)), self.w("a", "# produced-by: experiment: x\n" + a), "--from", "build:y").returncode, 2)

    def test_seeded_reloads_rise_while_bytes_fall(self):
        a = {"instructions": 980, "device_loads": 80, "spilled_bytes": 32}
        j = self.judge(tsv(BASE), tsv(BASE, spill_reloads=13, **a), "--equal", "x")
        self.assertEqual((j["verdict"], j["timing"]["rises"]), ("TIME-DECIDES", ["spill_reload"]))
        b = {k: v for k, v in BASE.items() if k not in ("spill stores", "spill reloads")}
        j = self.judge(tsv(b), tsv(b, **a), "--equal", "x")       # not counted: named, not taken as zero
        self.assertEqual(j["verdict"], "NOT-ENOUGH-DATA")
        self.assertIn("spill reload<TAB>N", j["missing"][0]["command"])

    def test_seeded_phase_left_out(self):
        """The total falls because work moved to a phase that the total does not hold."""
        b = {**BASE, "constant calculation phase present": 1}
        a = {"instructions": 980, "device_loads": 80}
        j = self.judge(tsv(b), tsv(b, **a), "--equal", "x")
        self.assertEqual((j["verdict"], j["left_out"]), ("NOT-ENOUGH-DATA", ["constant phase"]))
        self.assertIn("constant phase<TAB>N", j["missing"][0]["command"])
        b["constant phase"] = 500
        self.assertEqual(self.judge(tsv(b), tsv(b, constant_phase=700, **a), "--equal", "x")["timing"]["rises"], ["constant_phase"])
        self.assertEqual(self.judge(tsv(b), tsv(b, **a), "--equal", "x")["verdict"], "ACCEPT")

    def test_set(self):
        """One program gains, in one a kind rises, two do not change: the set is not accepted because of the one that gains."""
        good, bad = tsv(BASE, instructions=980, device_loads=80), tsv(BASE, instructions=985, device_loads=80, branches=55)
        def folders(name, after):
            d = [os.path.join(self.d, name + x) for x in "ba"]
            for p, files in zip(d, (dict.fromkeys(after, tsv(BASE)), after)):
                os.makedirs(p)
                for n, t in files.items():
                    self.w(os.path.join(p, n + ".txt"), t)
            return d
        opt = ("--equal", "x", "--from", "build:b1", "--json")
        w = self.w("w", "p1\t2\np2\t3\np3\t5\n")
        r = self.run_(*folders("s1", {"p1": good, "p2": bad, "p3": tsv(BASE), "p4": tsv(BASE)}), *opt, "--weights", w)
        j = json.loads(r.stdout)
        self.assertEqual((r.returncode, j["verdict"], j["programs"], j["changed"], j["clean"], j["rising"]), (3, "TIME-DECIDES", 4, 2, ["p1.txt"], ["p2.txt"]))
        self.assertEqual((j["weight"]["clean"], j["weight"]["without"]), (2, ["p4.txt"]))
        k = {x["kind"]: x for x in j["kinds"]}
        self.assertEqual((k["load_device"]["falls_in"], k["branch"]["rises_in"]), (2, 1))
        self.assertEqual(json.loads(self.run_(*folders("s2", {"p1": good, "p3": tsv(BASE)}), *opt).stdout)["verdict"], "ACCEPT")
        self.assertEqual(json.loads(self.run_(*folders("s3", {"p3": tsv(BASE)}), *opt).stdout)["verdict"], "NOT-ENOUGH-DATA")
        d = folders("s4", {"p1": good}); self.w(os.path.join(d[1], "p9.txt"), good)
        self.assertEqual(json.loads(self.run_(*d, *opt).stdout)["only_in_one"], ["p9.txt"])
        self.assertIn("up in 1", self.run_(*folders("s5", {"p2": bad})).stdout)

    def test_every_missing_input_has_a_command(self):
        j = self.judge("load\t5\n", "load\t4\n")
        self.assertEqual(len(j["missing"]), 2)                  # the total and the output; the helper names the build
        self.assertTrue(all("runkit-verdict work" in m["command"] for m in j["missing"]))


if __name__ == "__main__":
    unittest.main()
