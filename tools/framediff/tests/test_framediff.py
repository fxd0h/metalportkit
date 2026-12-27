import os
import subprocess
import sys
import unittest
import zlib

import numpy as np

from common import ROOT, scene, workdir, write_run

from framediff import export, imgio, match, ranges, sanity, signature, verdicts
from framediff.run import Run
from common import digest128
from framediff.store import Store
from framediff import cli


class Digest(unittest.TestCase):
    def test_vectors_agree_with_the_rust_implementation(self):
        # The same three values the Rust test prints (crates/framediff/src/digest.rs `vectors`).
        self.assertEqual(digest128(b""), "7f6f1c449aa96059837ac644a86479a2")
        self.assertEqual(digest128(b"abc"), "3393659aa7a09c205fb9cc9b7cc3f805")
        self.assertEqual(digest128(bytes(range(256))), "cf62b68412d4bfb3c678e14a0e5c36cd")


def encode_png(a, filt):
    """A tiny PNG encoder using one PNG filter type for every row, to test the decoder on all five."""
    h, w, ch = a.shape
    ctype = {1: 0, 3: 2, 4: 6}[ch]
    stride = w * ch
    raw = bytearray()
    prev = np.zeros(stride, np.int32)
    for y in range(h):
        cur = a[y].reshape(-1).astype(np.int32)
        out = np.zeros(stride, np.int32)
        for i in range(stride):
            left = cur[i - ch] if i >= ch else 0
            up = prev[i]
            ul = prev[i - ch] if i >= ch else 0
            if filt == 0:
                pr = 0
            elif filt == 1:
                pr = left
            elif filt == 2:
                pr = up
            elif filt == 3:
                pr = (left + up) >> 1
            else:
                p = left + up - ul
                pa, pb, pc = abs(p - left), abs(p - up), abs(p - ul)
                pr = left if (pa <= pb and pa <= pc) else (up if pb <= pc else ul)
            out[i] = (cur[i] - pr) & 255
        raw += bytes([filt]) + out.astype(np.uint8).tobytes()
        prev = cur
    import struct

    def chunk(k, b):
        return struct.pack(">I", len(b)) + k + b + struct.pack(">I", zlib.crc32(k + b) & 0xFFFFFFFF)

    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, ctype, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b"")


class Images(unittest.TestCase):
    def test_png_all_filters_and_channel_counts(self):
        d = workdir("png")
        rng = np.random.default_rng(3)
        for ch in (1, 3, 4):
            a = rng.integers(0, 256, (7, 9, ch), dtype=np.uint8)
            for f in range(5):
                p = os.path.join(d, "f%d-c%d.png" % (f, ch))
                open(p, "wb").write(encode_png(a, f))
                np.testing.assert_array_equal(imgio.read_png(p), a, "filter %d channels %d" % (f, ch))

    def test_png_write_read_and_ppm(self):
        d = workdir("png2")
        a = scene()
        imgio.write_png(os.path.join(d, "a.png"), a)
        np.testing.assert_array_equal(imgio.load_image(os.path.join(d, "a.png")), a)
        open(os.path.join(d, "a.ppm"), "wb").write(b"P6\n# c\n4 2\n255\n" + bytes(range(24)))
        self.assertEqual(imgio.load_image(os.path.join(d, "a.ppm")).shape, (2, 4, 3))

    def test_box_resize_is_an_exact_area_mean(self):
        a = np.arange(36, dtype=np.float32).reshape(6, 6, 1)
        r = imgio.box_resize(a, 3, 3)
        self.assertAlmostEqual(float(r[0, 0, 0]), (0 + 1 + 6 + 7) / 4)
        r = imgio.box_resize(np.ones((5, 7, 1), np.float32) * 9, 2, 3)   # non-divisible sizes keep a constant constant
        np.testing.assert_allclose(r, 9, rtol=1e-5)


def passes_for(frame_scene, tint=0, ms=1.0):
    return [dict(name="gradient", gpu_ms=ms, program="p1", targets=[("color", frame_scene)], buffers=[("phase", 0, b"\x00\x01")]),
            dict(name="tint", gpu_ms=ms * 2, verdict="MATCH", targets=[("color", scene(patch=(10, 30, 20, 60, tint)) if tint else frame_scene)],
                 buffers=[("constants", 0, bytes([tint]))])]


class Compare(unittest.TestCase):
    def setUp(self):
        self.d = workdir("compare")
        self.a = write_run(os.path.join(self.d, "a"), [dict(passes=passes_for(scene(seed=1))), dict(passes=passes_for(scene(seed=2)))])
        self.same = write_run(os.path.join(self.d, "same"), [dict(passes=passes_for(scene(seed=1))), dict(passes=passes_for(scene(seed=2)))])
        self.chg = write_run(os.path.join(self.d, "chg"), [dict(passes=passes_for(scene(seed=1), tint=60)), dict(passes=passes_for(scene(seed=2), tint=60))])

    def test_run_reads_back(self):
        r = Run(self.a)
        self.assertEqual(len(r.frames), 2)
        p = r.frames[0].passes[1]
        self.assertEqual((p.name, p.gpu_ms, p.verdict), ("tint", 2.0, "MATCH"))
        px = p.targets[0].pixels()
        self.assertEqual(px.shape, (54, 96, 4))

    def test_float_and_bgra_targets(self):
        d = workdir("fmt")
        os.makedirs(os.path.join(d, "r", "frames"))
        os.makedirs(os.path.join(d, "r", "images"))
        f32 = np.array([[[0.0], [0.5]], [[1.0], [2.0]]], "<f4")
        open(os.path.join(d, "r", "images", "a.raw"), "wb").write(f32.tobytes())
        bgra = np.array([[[10, 20, 30, 255]]], np.uint8)
        open(os.path.join(d, "r", "images", "b.raw"), "wb").write(bgra.tobytes())
        import json
        json.dump(dict(format="framediff", version=1, frames=1), open(os.path.join(d, "r", "framediff.json"), "w"))
        json.dump(dict(frame=0, passes=[dict(name="p", targets=[dict(name="f", format="r32f", width=2, height=2, row_bytes=8, file="images/a.raw"),
                                                                 dict(name="b", format="bgra8", width=1, height=1, row_bytes=4, file="images/b.raw")])]),
                  open(os.path.join(d, "r", "frames", "000000.json"), "w"))
        r = Run(os.path.join(d, "r"))
        t = r.frames[0].passes[0].targets
        np.testing.assert_allclose(t[0].pixels()[..., 0], [[0, 127.5], [255, 255]])
        np.testing.assert_array_equal(t[1].pixels()[0, 0], [30, 20, 10, 255])

    def test_signature_distance_sees_a_region_and_ignores_noise(self):
        s = signature.signature
        base = scene(seed=1).astype(np.float32)
        noisy = np.clip(base + np.random.default_rng(9).normal(0, 3, base.shape), 0, 255)
        self.assertLessEqual(signature.distance(s(base), s(noisy)), 3)
        self.assertGreater(signature.distance(s(base), s(scene(seed=1, patch=(10, 30, 20, 60, 60)))), signature.VISIBLE)

    def test_compare_exit_codes_and_missing(self):
        self.assertEqual(cli.main(["compare", self.a, self.same]), 0)
        self.assertEqual(cli.main(["compare", self.a, self.chg]), 1)

    def test_a_run_that_lacks_targets_is_never_the_same(self):
        none = write_run(os.path.join(self.d, "none"), [dict(passes=[dict(name="other", buffers=[("x", 0, b"1")])])])
        for args in (["compare"], ["compare", "--json"]):
            self.assertEqual(cli.main(args + [self.a, none]), 3)
            self.assertEqual(cli.main(args + [none, none]), 3, "nothing was compared")
        full = write_run(os.path.join(self.d, "full"), [dict(passes=[dict(name="p", buffers=[("x", 0, b"1"), ("y", 0, b"2")])])])
        part = write_run(os.path.join(self.d, "part"), [dict(passes=[dict(name="p", buffers=[("x", 0, b"1")])])])
        self.assertEqual((cli.main(["ranges", full, full]), cli.main(["ranges", full, part])), (0, 3))

    def test_export_files(self):
        out = os.path.join(self.d, "exp")
        export.write(self.a, out)
        sig = dict(l.rstrip("\n").split("\t") for l in open(os.path.join(out, "signatures.tsv")))
        self.assertEqual(sorted(sig), ["f0/gradient/color", "f0/tint/color", "f1/gradient/color", "f1/tint/color"])
        self.assertEqual(len(sig["f0/tint/color"].split(",")), 8 * 8 * 3)
        dg = dict(l.rstrip("\n").split("\t") for l in open(os.path.join(out, "digests.tsv")))
        self.assertIn("f0/tint/constants@0+1", dg)
        self.assertEqual(len(dg["f0/gradient/color"]), 32)
        tm = dict(l.rstrip("\n").split("\t") for l in open(os.path.join(out, "times.tsv")))
        self.assertEqual(float(tm["f1/tint"]), 2.0)

    def test_ranges_keeps_differing_missing_and_new_apart(self):
        d = workdir("ranges")
        mk = lambda n, bufs: write_run(os.path.join(d, n), [dict(passes=[dict(name="p", buffers=bufs)])])
        a = mk("a", [("x", 0, b"1111"), ("y", 0, b"2222"), ("gone", 0, b"3")])
        b = mk("b", [("x", 0, b"1111"), ("y", 0, b"9999"), ("fresh", 0, b"4")])
        r = ranges.compare(a, b)
        self.assertEqual((r["differing"], r["missing"], r["new"]), (["f0/p/y@0+4"], ["f0/p/gone@0+1"], ["f0/p/fresh@0+1"]))
        self.assertEqual(r["total"], 3)

    def test_heat_writes_a_contact_sheet(self):
        out = os.path.join(self.d, "heat.png")
        rc = cli.main(["heat", self.a, self.chg, out, "--target", "f0/tint/color"])
        self.assertEqual(rc, 0)
        sheet = imgio.read_png(out)
        self.assertEqual(sheet.shape[0], 54)
        self.assertEqual(sheet.shape[1], 96 * 3 + 8)
        self.assertGreater(sheet[..., 0][:, 2 * 96 + 8:].max(), 100, "the heat panel shows the changed region")

    def test_judge_with_runkit_compare(self):
        rk = os.path.join(ROOT, "..", "runkit", "bin", "runkit-compare")
        if not os.path.isfile(rk):
            self.skipTest("runkit-compare not found next to this repo")
        def noisy(name, seed, tint=0):
            return write_run(os.path.join(self.d, name), [dict(passes=[dict(name="p", targets=[("color", scene(seed=1, patch=(10, 30, 20, 60, tint) if tint else None) + np.zeros((54, 96, 4), np.uint8) * seed)],
                                                                          buffers=[("c", 0, bytes([seed % 2]))])])])
        # Noise: two unchanged runs differing by a tiny amount (we perturb via seed in a different way below).
        off1 = write_run(os.path.join(self.d, "o1"), [dict(passes=[dict(name="p", targets=[("color", scene(seed=1))], buffers=[("c", 0, b"a")])])])
        off2 = write_run(os.path.join(self.d, "o2"), [dict(passes=[dict(name="p", targets=[("color", scene(seed=2))], buffers=[("c", 0, b"a")])])])
        same = write_run(os.path.join(self.d, "on-same"), [dict(passes=[dict(name="p", targets=[("color", scene(seed=3))], buffers=[("c", 0, b"a")])])])
        chg = write_run(os.path.join(self.d, "on-chg"), [dict(passes=[dict(name="p", targets=[("color", scene(seed=3, patch=(10, 30, 20, 60, 90)))], buffers=[("c", 0, b"b")])])])
        w = os.path.join(self.d, "work")
        self.assertEqual(cli.main(["judge", "--runkit", rk, "--work", w + "1", off1, off2, same]) & 1, 0, "unchanged output is not a change")
        self.assertEqual(cli.main(["judge", "--runkit", rk, "--work", w + "2", off1, off2, chg]), 1, "the patched run is a change")


class Sanity(unittest.TestCase):
    def img(self, kind):
        rng = np.random.default_rng(1)
        h, w = 270, 480
        yy, xx = np.mgrid[0:h, 0:w]
        if kind == "ok":
            return np.stack([60 + 90 * (xx / w), 50 + 80 * (yy / h), 40 + 0 * xx], 2) + rng.normal(0, 12, (h, w, 3))
        if kind == "black":
            return np.zeros((h, w, 3)) + rng.integers(0, 2, (h, w, 3))
        if kind == "white":
            return np.full((h, w, 3), 253.0)
        if kind == "magenta":
            return np.stack([np.full((h, w), 230.0), np.full((h, w), 10.0), np.full((h, w), 230.0)], 2)
        if kind == "flat":
            return np.full((h, w, 3), 120.0)

    def test_each_defect_and_ok(self):
        for k, want in dict(black="BLACK", white="WHITE-FLASH", magenta="MAGENTA", flat="UNTEXTURED", ok="OK").items():
            v, _ = sanity.check_image(self.img(k))
            self.assertEqual(v, want, k)

    def test_letterbox_does_not_make_a_scene_flat_or_black(self):
        a = self.img("ok")
        a[:30] = 0
        a[-30:] = 0
        self.assertEqual(sanity.check_image(a)[0], "OK")

    def test_diff_from_base_and_sheet(self):
        d = workdir("sanity")
        base = self.img("ok")
        bad = base.copy()
        bad[64:96, 160:240] = bad[64:96, 160:240][..., ::-1] * 0.4 + 90
        sheet = os.path.join(d, "s.png")
        v, _ = sanity.check_image(bad, base, sheet=sheet)
        self.assertTrue(v.startswith("DIFFERS-FROM-BASE("), v)
        self.assertTrue(os.path.isfile(sheet))
        self.assertEqual(sanity.check_image(base, base)[0], "OK")
        self.assertEqual(sanity.check_image(self.img("black"), self.img("black"))[0], "OK", "the base shows the same fade")

    def test_several_bases_show_what_moves_by_itself(self):
        base = self.img("ok")
        moved = base.copy()
        moved[64:96, 160:240] = 200.0                          # something that is there in one run of the unchanged program and not in the other
        seen = base.copy()
        seen[64:96, 160:240] = 100.0
        self.assertTrue(sanity.check_image(seen, [base])[0].startswith("DIFFERS"), "one base cannot know")
        self.assertEqual(sanity.check_image(seen, [base, moved])[0], "OK")
        bad = base.copy()
        bad[0:40, 0:120] = 0
        self.assertTrue(sanity.check_image(bad, [base, moved])[0].startswith("DIFFERS"))
        self.assertAlmostEqual(sanity.check_image(base, [moved, base])[1]["mad"], 0.0)

    def test_the_command_compares_by_name_and_says_when_it_did_not(self):
        import contextlib
        import io
        import json

        from framediff import cli
        d = workdir("sanity-cli")
        base, bad = self.img("ok"), self.img("ok")
        bad[64:96, 160:240] = 230.0
        for n, p in (("a/s1.png", base), ("b/s1.png", bad), ("c/other.png", bad)):
            imgio.write_png(os.path.join(d, n), p)

        def run(*a):
            o = io.StringIO()
            with contextlib.redirect_stdout(o), contextlib.redirect_stderr(io.StringIO()):
                rc = cli.main(["sanity", "--json"] + [x if x.startswith("-") else os.path.join(d, x) for x in a])
            return rc, json.loads(o.getvalue()) if o.getvalue() else None
        self.assertEqual(run("b", "--base", "a")[0], 1, "same name in another folder")
        self.assertEqual(run("b/s1.png", "--base", "a/s1.png")[0], 1, "two files")
        self.assertEqual(run("a", "--base", "a")[0], 0)
        self.assertEqual(run("c", "--base", "a")[0], 3, "nothing was compared: never a pass")
        self.assertEqual(run("b", "c", "--base", "a")[1]["without_base"], ["other.png"])

    def test_run_verdict_rules(self):
        self.assertEqual(sanity.run_verdict(["OK"] * 3 + ["WHITE-FLASH"]), "OK(1/4 WHITE-FLASH)")
        self.assertEqual(sanity.run_verdict(["BLACK"] * 4), "BLACK")
        self.assertEqual(sanity.run_verdict(["BLACK", "OK"]), "OK(1/2 BLACK)")
        self.assertEqual(sanity.run_verdict(["BLACK", "BLACK", "OK"]), "BLACK(2/3)")
        self.assertEqual(sanity.run_verdict([]), "NOSHOTS")

    def test_cli_thresholds_and_exit_code(self):
        d = workdir("sancli")
        imgio.write_png(os.path.join(d, "ok.png"), np.clip(self.img("ok"), 0, 255))
        imgio.write_png(os.path.join(d, "flat.png"), np.clip(self.img("flat"), 0, 255))
        self.assertEqual(cli.main(["sanity", os.path.join(d, "ok.png")]), 0)
        self.assertEqual(cli.main(["sanity", os.path.join(d, "flat.png")]), 1)
        self.assertEqual(cli.main(["sanity", "--set", "flat_frac=1.5", os.path.join(d, "flat.png")]), 0)


class Match(unittest.TestCase):
    def image(self, kind, rng=None):
        y, x = np.mgrid[0:180, 0:320]
        if kind == "A":
            a = 40 + 100 * (x > 160) + 60 * (y > 100) * (x < 100)
        elif kind == "B":
            a = 30 + 120 * (y > 90) + 50 * ((x // 40) % 2)
        else:
            a = (rng or np.random.default_rng(5)).integers(0, 255, (180, 320))
        return np.stack([a, a * 0.8, a * (0.6 if kind == "A" else 1.0)], -1).clip(0, 255).astype(np.uint8)

    def test_match_and_none(self):
        d = workdir("match")
        for k in "AB":
            imgio.write_png(os.path.join(d, "refs", k, k.lower() + "1.png"), self.image(k))
        refs = match.load_refs(os.path.join(d, "refs"))
        rng = np.random.default_rng(1)
        for k in "AB":
            f = match.feats(self.image(k))
            lab, dist, *_ = match.classify(f, refs)
            self.assertEqual(lab, k)
            self.assertLess(dist, 0.05)
            dark = match.feats((self.image(k) * 0.5).astype(np.uint8))
            self.assertEqual(match.classify(dark, refs)[0], k, "half brightness")
            noisy = match.feats(np.clip(self.image(k) + rng.normal(0, 12, (180, 320, 3)), 0, 255))
            self.assertEqual(match.classify(noisy, refs)[0], k, "noise")
        self.assertEqual(match.classify(match.feats(self.image("R")), refs)[0], "NONE")
        self.assertEqual(match.classify(match.feats(np.zeros((180, 320, 3), np.uint8)), refs)[0], "NONE")
        self.assertEqual(match.classify(match.feats(self.image("A")), refs, veil_luma=1.0)[0], "NONE", "veiled")

    def test_calibrate_leave_one_out(self):
        d = workdir("cal")
        rng = np.random.default_rng(2)
        for k in "AB":
            for i in range(3):
                imgio.write_png(os.path.join(d, "refs", k, "%s%d.png" % (k, i)), np.clip(self.image(k) + rng.normal(0, 8, (180, 320, 3)), 0, 255))
        table, res = match.calibrate(match.load_refs(os.path.join(d, "refs")))
        self.assertEqual(len(res), 6)
        best = max(ok for _, ok, _ in table)
        self.assertEqual(best, 6)


class Verdicts(unittest.TestCase):
    def test_rules(self):
        c = verdicts.classify
        self.assertEqual(c(0), "MATCH")
        self.assertEqual(c(2.0), "APPROX")
        self.assertEqual(c(3.0), "MISMATCH")
        self.assertEqual(c(1.0, temporal=True), "MISMATCH-TEMPORAL")
        self.assertEqual(c(0, temporal=True), "MATCH")
        self.assertEqual(c(float("inf")), "MISMATCH")
        self.assertEqual(c(5.0, exact=True), "MATCH")

    def test_rows_and_cli(self):
        d = workdir("verd")
        p = os.path.join(d, "v.tsv")
        with open(p, "w") as f:
            f.write("# name\tulp\nlight_a\t0\nblur_b\t1\ntaa_resolve\t1\nbad_c\t40\n")
        res = verdicts.classify_rows(verdicts.parse_rows(open(p).read().splitlines()), temporal_re="taa|history")
        self.assertEqual([v for _, _, v in res], ["MATCH", "APPROX", "MISMATCH-TEMPORAL", "MISMATCH"])
        self.assertEqual(cli.main(["verdict", p, "--temporal-re", "taa"]), 1)
        self.assertEqual(cli.main(["verdict", p, "--approx-ulp", "100", "--temporal-re", "nothing"]), 0)


class VerdictWords(unittest.TestCase):
    def test_the_word_for_not_exact_in_any_letters(self):
        for w, want in (("0", False), ("False", False), ("FALSE", False), ("no", False), ("1", True), ("True", True), ("yes", True)):
            self.assertIs(verdicts.parse_rows(["k\t9\t%s" % w])[0][2], want, w)
        with self.assertRaises(ValueError):
            verdicts.parse_rows(["k\t9\tperhaps"])

    def test_a_file_without_a_row_is_no_verdict(self):
        p = os.path.join(workdir("norow"), "v.tsv")
        for text in ("", "a 1 1\n"):
            with open(p, "w") as f:
                f.write(text)
            self.assertEqual(cli.main(["verdict", p]), 3)


class StoreTests(unittest.TestCase):
    def test_round_trip_dedup_and_corruption(self):
        d = workdir("store")
        s = Store(os.path.join(d, "s"), chunk=1024)
        rng = np.random.default_rng(1)
        a = rng.integers(0, 256, 5000, dtype=np.uint8).tobytes()
        b = a[:4096] + rng.integers(0, 256, 904, dtype=np.uint8).tobytes()   # shares the first 4 chunks
        ia, ib = s.put(a, "a"), s.put(b, "b")
        self.assertEqual(s.get(ia), a)
        self.assertEqual(s.get(ib), b)
        self.assertEqual(s.stats["chunks_reused"], 4)
        self.assertEqual(s.put(a, "a"), ia, "same data, same name: same id")
        self.assertEqual(len(s.ls()), 2)
        z = Store(os.path.join(d, "z"), codec="none")
        self.assertEqual(z.get(z.put(b"", "empty")), b"")
        # corrupt one chunk file
        h = s.manifest(ia)["chunks"][0]
        p = os.path.join(d, "s", "chunks", h[:2], h + ".z")
        open(p, "wb").write(zlib.compress(b"tampered"))
        with self.assertRaises(ValueError):
            s.get(ia)


class Cli(unittest.TestCase):
    def test_info_and_python_m(self):
        d = workdir("info")
        r = write_run(os.path.join(d, "r"), [dict(passes=[dict(name="p", gpu_ms=1.0, program="x", targets=[("t", scene())])])], producer="unit", meta={"k": "v"})
        out = subprocess.run([sys.executable, "-m", "framediff", "info", r], capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=ROOT))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("producer=unit frames=1 passes=1", out.stdout)
        self.assertIn("meta k=v", out.stdout)
        self.assertIn("targets=[t:rgba8:96x54]", out.stdout)

    def test_not_a_run_is_exit_3(self):
        self.assertEqual(cli.main(["info", workdir("empty")]), 3)  # INPUT: ARCHITECTURE.md 3.4


if __name__ == "__main__":
    unittest.main()
