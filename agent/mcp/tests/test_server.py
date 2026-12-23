#!/usr/bin/env python3
"""Tests for metalportkit_mcp with a fake workspace (stub tools, a scratch state directory). Run: python3 tests/test_server.py"""
import json, os, shutil, stat, subprocess, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, "..", "metalportkit_mcp.py")
SCRATCH = os.path.join(os.environ.get("MPK_TEST_DIR") or os.path.join(HERE, "..", "..", "..", "target", "mpk-test"), "agent-mcp")  # never a system temp folder
REPO = os.path.abspath(os.path.join(HERE, "..", "..", ".."))

STUBS = {
    "runkit-heavy-wait": '#!/bin/sh\n[ -f "$FAKE/heavy-busy" ] && exit 75\nexit 0\n',
    "runkit": '#!/bin/sh\necho \'{"format": "runkit-queue-report", "id": "j1", "held_s": 780}\'\n',
    "runkit-pending": '#!/bin/sh\necho "job1 DONE"\necho "job2 LOST"\nexit 1\n',
    "runkit-fresh-gate": '#!/bin/sh\necho "args: $*"\n[ -f "$FAKE/gate-refuse" ] && { echo "refuse: stale cache"; exit 78; }\nexit 0\n',
    "runkit-heavy": '#!/bin/sh\necho "heavy ran: $*" > "$FAKE/heavy-ran"\n',
    # the real tools, so the server is tested against their real output formats
    "revfacts": '#!/bin/sh\nexec python3 "%s/tools/revfacts/bin/revfacts" "$@"\n' % REPO,
    "framediff": '#!/bin/sh\nexec python3 "%s/tools/framediff/bin/framediff" "$@"\n' % REPO,
    "labfarm": '#!/bin/sh\ncase "$1 $2" in\n"timing status") [ -f "$FAKE/timing-held" ] && { echo "timing lock on m1: held by pid 1 (x)"; exit 1; }; echo "timing lock on m1: free"; exit 0;;\n"claims list") echo "c1 analysis m1 40m";;\n"status "*) echo "m1 up load 0.3";;\nesac\n',
}


class Server:
    def __init__(self, env):
        self.p = subprocess.Popen([sys.executable, SERVER], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)
        self.n = 0

    def rpc(self, method, params=None):
        self.n += 1
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}}) + "\n")
        self.p.stdin.flush()
        return json.loads(self.p.stdout.readline())

    def call(self, name, args=None):
        r = self.rpc("tools/call", {"name": name, "arguments": args or {}})["result"]
        txt = r["content"][0]["text"]
        return r["isError"], (txt if r["isError"] else json.loads(txt))

    def close(self):
        self.p.stdin.close()
        self.p.wait(5)


class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.makedirs(SCRATCH, exist_ok=True)
        cls.ws = os.path.join(SCRATCH, "ws-%d" % os.getpid())
        os.makedirs(os.path.join(cls.ws, "bin"))
        for n, body in STUBS.items():
            p = os.path.join(cls.ws, "bin", n)
            open(p, "w").write(body)
            os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC)
        env = dict(os.environ, FAKE=cls.ws, MPK_TOOLS_DIR=os.path.join(cls.ws, "bin"), MPK_AGENT_HOME=os.path.join(cls.ws, "home"),
                   MPK_RUNKIT_HOME=os.path.join(cls.ws, "rk"), MPK_ROOT=cls.ws)
        env.pop("MPK_ALLOW_QUEUE", None)
        cls.env = env
        cls.s = Server(env)

    @classmethod
    def tearDownClass(cls):
        cls.s.close()
        # the scratch workspace stays (never rm); it is git-ignored

    def flag(self, name, on):
        p = os.path.join(self.ws, name)
        if on:
            open(p, "w").close()
        elif os.path.exists(p):
            os.rename(p, p + ".off")

    def test_protocol(self):
        r = self.s.rpc("initialize")
        self.assertEqual(r["result"]["serverInfo"]["name"], "metalportkit")
        names = {t["name"] for t in self.s.rpc("tools/list")["result"]["tools"]}
        for n in ("revfacts.query", "revfacts.add", "framediff.summary", "runkit.pending", "runkit.status", "runkit.is_quiet",
                  "runkit.gate", "runkit.queue_heavy", "farm.machines", "farm.claims", "ringtrace.summary", "ringtrace.query"):
            self.assertIn(n, names)
        self.assertIn("error", self.s.rpc("nope"))

    def test_revfacts(self):
        err, r = self.s.call("revfacts.add", {"subject": "func A", "claim": "reads the count at offset 8", "status": "F", "source": "disasm A+0x10"})
        self.assertFalse(err)
        err, r = self.s.call("revfacts.add", {"subject": "pattern X", "claim": "searched X in section S, not found", "status": "N"})
        self.assertFalse(err)
        err, r = self.s.call("revfacts.add", {"subject": "q", "claim": "c", "status": "F"})
        self.assertTrue(err)  # F needs a source
        err, r = self.s.call("revfacts.query", {"text": "offset 8"})
        self.assertEqual(r["count"], 1)
        err, r = self.s.call("revfacts.query", {"status": "N"})
        self.assertEqual(r["facts"][0]["subject"], "pattern X")
        err, r = self.s.call("revfacts.query", {"text": "100%"})
        self.assertEqual(r["count"], 0)  # % is literal, not a wildcard

    def run_dir(self, name, buffers):
        d = os.path.join(self.ws, name)
        os.makedirs(os.path.join(d, "frames"))
        json.dump({"format": "framediff", "version": 1, "producer": "t", "frames": 1, "meta": {}}, open(os.path.join(d, "framediff.json"), "w"))
        bufs = [{"name": n, "offset": 0, "length": 4, "digest": dg} for n, dg in buffers]
        json.dump({"frame": 1, "passes": [{"name": "p", "index": 0, "targets": [], "buffers": bufs}]}, open(os.path.join(d, "frames", "000001.json"), "w"))
        return d

    def test_framediff(self):
        a = self.run_dir("ra", [("b1", "a" * 32), ("b2", "b" * 32), ("b3", "c" * 32)])
        b = self.run_dir("rb", [("b1", "a" * 32), ("b2", "f" * 32), ("b4", "d" * 32)])
        err, r = self.s.call("framediff.summary", {"ref": a, "cand": b})
        self.assertFalse(err)
        self.assertEqual((r["ranges"]["compared"], r["ranges"]["different"], r["ranges"]["only_in_ref"], r["ranges"]["only_in_cand"]), (3, 1, 1, 1))
        err, r = self.s.call("framediff.summary", {"ref": a, "cand": os.path.join(self.ws, "nope")})
        self.assertTrue(err)

    def test_quiet_and_pending(self):
        self.flag("heavy-busy", False); self.flag("timing-held", False)
        self.assertTrue(self.s.call("runkit.is_quiet")[1]["quiet"])
        self.flag("heavy-busy", True)
        r = self.s.call("runkit.is_quiet")[1]
        self.assertFalse(r["quiet"]); self.assertIn("heavy", r["reasons"][0])
        self.flag("heavy-busy", False); self.flag("timing-held", True)
        self.assertFalse(self.s.call("runkit.is_quiet")[1]["quiet"])
        self.flag("timing-held", False)
        r = self.s.call("runkit.status")[1]
        self.assertEqual([x["id"] for x in r["queue_report"]], ["j1"])
        r = self.s.call("runkit.pending")[1]
        self.assertEqual(r["exit"], 1); self.assertIn("LOST", r["output"])
        self.assertIn("m1", self.s.call("farm.machines")[1]["output"])
        self.assertIn("c1", self.s.call("farm.claims")[1]["output"])

    def test_gate(self):
        self.flag("gate-refuse", False)
        r = self.s.call("runkit.gate", {"bins": ["/x/app"], "cache": "/c"})[1]
        self.assertEqual(r["verdict"], "OK"); self.assertIn("--dry", r["output"])
        self.flag("gate-refuse", True)
        self.assertEqual(self.s.call("runkit.gate", {"bins": ["/x/app"]})[1]["verdict"], "REFUSE")
        self.flag("gate-refuse", False)
        self.assertTrue(self.s.call("runkit.gate", {})[0])

    def test_queue_heavy(self):
        ran = os.path.join(self.ws, "heavy-ran")
        r = self.s.call("runkit.queue_heavy", {"command": ["make", "all"]})[1]
        self.assertTrue(r["dry_run"]); self.assertFalse(os.path.exists(ran))
        err, msg = self.s.call("runkit.queue_heavy", {"command": ["rm", "-rf", "x"], "dry_run": False})
        self.assertTrue(err); self.assertIn("deletes", msg)
        err, msg = self.s.call("runkit.queue_heavy", {"command": ["make"], "dry_run": False})
        self.assertTrue(err); self.assertIn("MPK_ALLOW_QUEUE", msg)  # not enabled
        s2 = Server(dict(self.env, MPK_ALLOW_QUEUE="1"))
        try:
            err, r = s2.call("runkit.queue_heavy", {"command": ["make", "all"], "dry_run": False})
            self.assertFalse(err); self.assertFalse(r["dry_run"])
            import time
            for _ in range(50):
                if os.path.exists(ran): break
                time.sleep(0.1)
            self.assertIn("--timeout 3600 -- make all", open(ran).read())
        finally:
            s2.close()

    def test_ringtrace_missing_file(self):
        self.assertTrue(self.s.call("ringtrace.summary", {"file": "/nonexistent"})[0])
        self.assertTrue(self.s.call("ringtrace.query", {"file": "/nonexistent"})[0])

    def test_ringtrace_query_typed(self):
        import shutil, subprocess
        real = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
        if not (shutil.which("zstd") or os.path.exists("/opt/homebrew/bin/zstd")):
            self.skipTest("zstd missing")
        if subprocess.run([sys.executable, "-c", "import numpy"], capture_output=True).returncode:
            self.skipTest("numpy missing")
        f = os.path.join(self.ws, "typed.rtr.zst")
        subprocess.run([sys.executable, os.path.join(real, "tools/ringtrace/tests/make_typed_trace.py"), f], check=True)
        env = dict(self.env, MPK_ROOT=real)
        env.pop("MPK_TOOLS_DIR")
        s2 = Server(env)
        try:
            err, r = s2.call("ringtrace.query", {"file": f})
            self.assertFalse(err, r)
            self.assertIn("name=lookup_call events=10", r["output"])
            err, r = s2.call("ringtrace.query", {"file": f, "event": "lookup_call", "where": ["ret==0"],
                                                 "box": "10,10,10:20,20,20", "group": "caller"})
            self.assertFalse(err, r)
            self.assertIn("0x40001000\t4\n0x40002000\t2", r["output"])
        finally:
            s2.close()


if __name__ == "__main__":
    unittest.main(verbosity=1)
