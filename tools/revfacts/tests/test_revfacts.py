import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from revfacts import Db, parse_addr, parse_range  # noqa: E402
from revfacts.db import PromotionError  # noqa: E402
from revfacts import rea  # noqa: E402

TOY_SHA = "b9e978a2b02fbcdae8444eeab169c08a3624a8a2cd621cb6f1393d9b38ae8109"
BUNDLE = ROOT / "tests" / "toy" / "toy-bundle.json"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT / "scratch") if (ROOT / "scratch").exists() else tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "toy.revfacts.sqlite"
        self.db = Db.create(self.path, "toy", TOY_SHA)

    def tearDown(self):
        self.db.con.close()
        self.tmp.cleanup()


class Addr(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_addr("0x10"), 16)
        self.assertEqual(parse_addr("4096"), 4096)
        self.assertEqual(tuple(parse_range("0x10-0x20")), (16, 32))
        self.assertEqual(tuple(parse_range("0x10..0x20")), (16, 32))
        self.assertEqual(tuple(parse_range("0x10+16")), (16, 31))
        self.assertEqual(str(parse_range("0x10")), "0x10")
        for bad in ("zz", "0x20-0x10", "0x10+0", ""):
            with self.assertRaises(ValueError):
                parse_range(bad)


class Core(Base):
    def test_binary_id_and_reopen(self):
        self.assertEqual(self.db.binary_id, "toy@b9e978a2b02f")
        self.assertEqual(Db.open(self.path).meta("binary_sha256"), TOY_SHA)
        with self.assertRaises(FileExistsError):
            Db.create(self.path, "toy", TOY_SHA)
        with self.assertRaises(ValueError):
            Db.create(Path(self.tmp.name) / "x.sqlite", "x", "abc")

    def test_symbol_upsert(self):
        self.assertTrue(self.db.add_symbol("0x1000", "main"))
        self.assertFalse(self.db.add_symbol("0x1000", "main"))
        self.assertTrue(self.db.add_symbol("0x1000", "entry", role="start"))
        self.assertEqual(self.db.find("entry")["symbols"][0]["role"], "start")
        self.assertEqual(self.db.con.execute("SELECT COUNT(*) FROM symbol").fetchone()[0], 1)

    def test_fact_id_stable_and_idempotent(self):
        a = self.db.add_fact("the loop runs 3 times", "loader", "H", parse_range("0x10-0x20"))
        b = self.db.add_fact("the loop runs 3 times", "loader", "H")
        self.assertEqual(a, b)
        self.assertEqual(len(a), 12)
        self.assertEqual(self.db.at("0x18")["facts"][0]["id"], a)
        self.assertEqual(self.db.at("0x30")["facts"], [])

    def test_promotion_needs_two_independent_reads(self):
        p1 = self.db.provenance("by-hand", "read 0x10")
        fid = self.db.add_fact("x is 4 bytes", "", "H", None, p1)
        with self.assertRaises(PromotionError):
            self.db.promote(fid)
        self.db.add_evidence(fid, p1)  # same read again does not count
        with self.assertRaises(PromotionError):
            self.db.promote(fid)
        self.db.add_evidence(fid, self.db.provenance("by-hand", "read 0x40 (second code path)"))
        self.db.promote(fid)
        self.assertEqual(self.db.con.execute("SELECT status FROM fact WHERE id=?", (fid,)).fetchone()[0], "F")
        self.db.demote(fid)
        self.db.promote(fid, force=True)

    def test_f_on_creation_only_with_observed_provenance(self):
        weak = self.db.provenance("by-hand", "guess", confidence="H")
        f1 = self.db.add_fact("a", "", "F", None, weak)
        self.assertEqual(self.db.con.execute("SELECT status FROM fact WHERE id=?", (f1,)).fetchone()[0], "H")
        strong = self.db.provenance("tool", "observed", confidence="F")
        f2 = self.db.add_fact("b", "", "F", None, strong)
        self.assertEqual(self.db.con.execute("SELECT status FROM fact WHERE id=?", (f2,)).fetchone()[0], "F")

    def test_negative_is_first_class(self):
        self.assertTrue(self.db.add_negative("xrefs to 0x2000", "whole binary", None, "only code refs are listed"))
        self.assertFalse(self.db.add_negative("xrefs to 0x2000", "whole binary", None, ""))
        self.db.add_negative("string 'license'", "section .rodata", parse_range("0x2000-0x3000"))
        r = self.db.find("license")["negatives"]
        self.assertEqual(len(r), 1)
        self.assertEqual(len(self.db.at("0x2500")["negatives"]), 1)
        self.assertEqual(self.db.stats()["negatives"], 2)

    def test_queue(self):
        q = self.db.ask("what is the table at 0x3000?")
        self.assertEqual(self.db.ask("what is the table at 0x3000?"), q)
        fid = self.db.add_fact("0x3000 is a 16-entry dispatch table")
        self.assertEqual(len(self.db.questions()), 1)
        self.db.answer(q, fid)
        self.assertEqual(self.db.questions(), [])
        self.assertEqual(self.db.questions(None)[0]["answer_fact"], fid)

    def test_tsv_round_trip(self):
        d = Path(self.tmp.name)
        (d / "s.tsv").write_text("address\tname\tkind\nr0x\tbad\tfn\n".replace("r0x", "0x10") + "0x20\tgood\tdata\n")
        self.assertEqual(self.db.import_tsv(d / "s.tsv", "symbols"), 2)
        self.assertEqual(self.db.import_tsv(d / "s.tsv", "symbols"), 0)
        (d / "f.tsv").write_text("statement\tscope\taddr\nit loops\tcore\t0x10-0x20\n")
        self.assertEqual(self.db.import_tsv(d / "f.tsv", "facts"), 1)
        (d / "n.tsv").write_text("searched\tcoverage\nstring 'x'\tdefined strings only\n")
        self.assertEqual(self.db.import_tsv(d / "n.tsv", "negatives"), 1)
        out = self.db.export_tsv("symbols").splitlines()
        self.assertEqual(out[0].split("\t")[0], "address")
        self.assertIn("0x20\tgood\tdata\t\tH", out)
        self.assertIn("it loops", self.db.export_tsv("facts"))


class ReaImport(Base):
    def test_import_toy_bundle(self):
        st = rea.import_bundle(self.db, BUNDLE)
        self.assertEqual(st["symbols"], 2)       # add_scaled, the string
        self.assertEqual(st["negatives"], 1)     # the search that found nothing
        self.assertIn("health", st["skipped"])
        sym = {r["name"]: r for r in self.db.find("")["symbols"]}
        self.assertEqual(sym["add_scaled"]["address"], 0x101191)
        self.assertEqual(sym["add_scaled"]["kind"], "fn")
        self.assertEqual(sym["add_scaled"]["status"], "F")
        self.assertEqual(sym["toy-binary-hello"]["kind"], "string")
        neg = self.db.find("no-such-string")["negatives"][0]
        self.assertIn("empty search does not establish", neg["coverage"])
        prov = self.db.con.execute("SELECT * FROM provenance WHERE tool='rea:search_procedures'").fetchone()
        self.assertTrue(prov["session"].startswith("ev_"))
        self.assertIn("ghidra", prov["call"])

    def test_reimport_changes_nothing(self):
        rea.import_bundle(self.db, BUNDLE)
        before = self.db.stats()
        again = rea.import_bundle(self.db, BUNDLE)
        self.assertEqual(self.db.stats(), before)
        self.assertEqual(again["negatives"], 0)

    def test_other_binary_is_ignored(self):
        other = Db.create(Path(self.tmp.name) / "other.sqlite", "other", "0" * 64)
        st = rea.import_bundle(other, BUNDLE)
        self.assertEqual((st["records_for_binary"], st["symbols"], st["negatives"]), (0, 0, 0))
        other.con.close()

    def test_bad_format_rejected(self):
        p = Path(self.tmp.name) / "b.json"
        p.write_text(json.dumps({"evidence_format": 9, "records": []}))
        with self.assertRaises(ValueError):
            rea.import_bundle(self.db, p)


class Cli(Base):
    def run_cli(self, *a, env=None, ok=True):
        e = {**os.environ, "MPK_REVFACTS_DB": str(self.path), "PATH": "/usr/bin:/bin", "HOME": self.tmp.name}
        e.update(env or {})
        r = subprocess.run([sys.executable, "-m", "revfacts.cli", *a], capture_output=True, text=True, env={**e, "PYTHONPATH": str(ROOT)}, cwd=self.tmp.name)
        if ok:
            self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def test_cli_flow(self):
        self.run_cli("add", "symbol", "0x1000", "main", "--role", "entry")
        out = self.run_cli("add", "fact", "main calls init first", "--scope", "boot", "--addr", "0x1000+32").stdout.strip()
        self.assertEqual(len(out), 12)
        self.run_cli("add", "negative", "caller of init", "--coverage", "direct calls only")
        q = self.run_cli("q", "init").stdout
        self.assertIn("main calls init first", q)
        self.assertIn("NEGATIVE searched 'caller of init'", q)
        self.assertIn("main", self.run_cli("q", "--at", "0x1010").stdout)
        r = self.run_cli("promote", out, ok=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("needs 2", r.stderr)
        self.run_cli("evidence", out, "--tool", "by-hand", "--call", "second read")
        self.run_cli("evidence", out, "--tool", "by-hand", "--call", "third read")
        self.assertEqual(self.run_cli("promote", out).stdout.strip(), "F")
        self.assertIn("facts_proven=1", self.run_cli("stats").stdout)

    def test_init_from_file(self):
        f = Path(self.tmp.name) / "blob.bin"
        f.write_bytes(b"abc")
        out = Path(self.tmp.name) / "blob.revfacts.sqlite"
        self.run_cli("init", str(out), "--binary", str(f))
        self.assertEqual(Db.open(out).meta("binary_sha256"), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")

    def test_rea_gated_when_absent(self):
        r = self.run_cli("import-rea", str(BUNDLE), ok=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("REA not found", r.stderr)
        self.assertEqual(self.run_cli("rea-check", ok=False).returncode, 1)
        r = self.run_cli("import-rea", str(BUNDLE), "--assume-rea")
        self.assertIn('"symbols": 2', r.stdout)

    def test_rea_detected_by_mcp_config(self):
        (Path(self.tmp.name) / ".claude.json").write_text(json.dumps({"mcpServers": {"rea": {"command": "npx", "args": ["-y", "rea-agents", "mcp"]}}}))
        d = json.loads(self.run_cli("rea-check").stdout)
        self.assertTrue(d["available"])
        self.assertIn("MCP server", d["how"])
        self.assertIn('"symbols": 2', self.run_cli("import-rea", str(BUNDLE)).stdout)



class SyncRea(Base):
    def setUp(self):
        super().setUp()
        pid = self.db.provenance("by-hand", "t")
        self.db.add_symbol(0x1191, "add scaled", "fn", "", "H", pid)
        self.fid = self.db.add_fact("add_scaled returns a + 3*b " + "x" * 300, "math", "H", parse_range("0x1191+24"), pid)

    def test_default_prefix_is_mpk(self):
        from revfacts import sync
        plan = sync.build_plan(self.db)
        self.assertEqual(plan["names"], {"0x1191": "mpk_add_scaled"})
        self.assertEqual(plan["prefix"], "mpk_")

    def test_prefix_override_and_comment_cap(self):
        from revfacts import sync
        plan = sync.build_plan(self.db, "game_", marks=[("0x1191", "hot")])
        self.assertEqual(plan["names"]["0x1191"], "game_add_scaled")
        self.assertEqual(len(plan["comments"][0]["text"]), 200)
        self.assertEqual(plan["comments"][0]["tag"], f"[rf {self.fid}]")
        self.assertEqual(plan["marks"], [{"address": "0x1191", "label": "hot"}])

    def test_delta_is_idempotent_and_reports_conflicts(self):
        from revfacts import sync
        plan = sync.build_plan(self.db, "game_")
        d = sync.delta(plan, {})
        self.assertEqual(d["names"], {"0x1191": "game_add_scaled"}); self.assertEqual(len(d["comments"]), 1)
        applied = {"names": d["names"], "comments": {"0x1191": plan["comments"][0]["tag"] + " x"}}
        self.assertEqual(sync.delta(plan, applied), {"names": {}, "comments": [], "marks": [], "conflicts": []})
        self.assertEqual(sync.delta(plan, {"names": {"0x1191": "FUN_00001191"}})["names"], {"0x1191": "game_add_scaled"})
        c = sync.delta(plan, {"names": {"0x1191": "someone_elses"}})
        self.assertEqual(c["names"], {}); self.assertEqual(c["conflicts"][0]["have"], "someone_elses")

    def test_legacy_prefix_is_renamed_not_a_conflict(self):
        from revfacts import sync
        plan = sync.build_plan(self.db, "game_", legacy_prefixes=["old_"])
        d = sync.delta(plan, {"names": {"0x1191": "old_add_scaled"}})
        self.assertEqual(d["names"], {"0x1191": "game_add_scaled"}); self.assertEqual(d["conflicts"], [])
        files = sync.write_tsvs(plan, Path(self.tmp.name) / "w2")
        self.assertEqual(sync.headless_command(plan, files, "/p", "p", "x", "/g", False)[-1], "old_")

    def test_cli_plan_default_and_config_prefix(self):
        cli = [sys.executable, str(ROOT / "bin" / "revfacts")]
        env = dict(os.environ, MPK_REVFACTS_DB=str(self.path))
        out = json.loads(subprocess.run(cli + ["sync-rea"], env=env, capture_output=True, text=True, check=True).stdout)
        self.assertEqual(out["names"]["0x1191"], "mpk_add_scaled")
        cfg = Path(self.tmp.name) / "c.json"; cfg.write_text(json.dumps({"prefix": "demo_"}))
        out = json.loads(subprocess.run(cli + ["sync-rea", "--config", str(cfg)], env=env, capture_output=True, text=True, check=True).stdout)
        self.assertEqual(out["names"]["0x1191"], "demo_add_scaled")

    def test_headless_command_and_dry_run_flag(self):
        from revfacts import sync
        plan = sync.build_plan(self.db, "game_")
        files = sync.write_tsvs(plan, Path(self.tmp.name) / "w")
        self.assertEqual(files["names"].read_text(), "0x1191\tgame_add_scaled\n")
        cmd = sync.headless_command(plan, files, "/p", "proj", "x.exe", "/g", True)
        self.assertEqual(cmd[-3:], ["game_", "1", ""]); self.assertIn("RfSync.java", cmd)
        self.assertEqual(sync.headless_command(plan, files, "/p", "proj", "x.exe", "/g", False)[-2], "0")

    def test_a_withdrawn_claim_is_never_shown_alone(self):
        cli = lambda *a: subprocess.run([sys.executable, str(ROOT / "bin" / "revfacts"), "--db", str(self.path)] + list(a), capture_output=True, text=True)
        old = cli("add", "fact", "the blur pass costs 4 ms", "--scope", "blur").stdout.strip()
        mid = cli("add", "fact", "the blur pass costs 3 ms", "--scope", "blur").stdout.strip()
        new = cli("add", "fact", "the blur pass costs 1.2 ms, the rest was a build beside it", "--scope", "blur").stdout.strip()
        self.assertEqual(cli("withdraw", old, "--why", "another program ran", "--by", mid).returncode, 0)
        self.assertEqual(cli("withdraw", mid, "--why", "a build ran", "--by", new).returncode, 0)
        self.assertNotEqual(cli("withdraw", new, "--why", "x", "--by", old).returncode, 0, "a ring hides the valid one")
        out = cli("q", "4 ms").stdout
        self.assertIn("WITHDRAWN " + old, out)
        self.assertIn("NOW: " + new, out)
        j = json.loads(cli("q", "--json", "--words", "costs 4 ms").stdout)
        self.assertIn("1.2 ms", [f for f in j["facts"] if f["id"] == old][0]["withdrawn"]["now"]["statement"])

    def test_tried_reads_the_last_word_of_a_note(self):
        d = Path(self.tmp.name) / "notes"; d.mkdir()
        (d / "a.md").write_text("half size shadows: gain 3 ms\nother\n- half size shadows: WRONG, the gain was 0.1 ms; closed\n")
        cli = lambda *a: subprocess.run([sys.executable, str(ROOT / "bin" / "revfacts"), "tried", "--notes", str(d), "--json"] + list(a), capture_output=True, text=True, env=dict(os.environ, MPK_REVFACTS_DB=str(self.path)))
        r = cli("shadows", "half", "size")
        j = json.loads(r.stdout)
        self.assertEqual((r.returncode, j["notes"][0]["line"], j["notes"][0]["earlier"]), (0, 3, [1]))
        self.assertIn("WRONG", j["notes"][0]["last"])
        r = cli("quarter", "shadows")
        self.assertEqual((r.returncode, json.loads(r.stdout)["tried"]), (1, False))

if __name__ == "__main__":
    unittest.main()
