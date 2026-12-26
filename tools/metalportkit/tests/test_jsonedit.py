#!/usr/bin/env python3
"""mpk_jsonedit: what is not ours keeps its bytes. Run: python3 test_jsonedit.py"""
import json, os, random, re, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
from mpk_jsonedit import Doc

JC = """// head
{
    "b": 1, // one
    /* two */ "a": [ 1, 2 ], // list
    "url": "http://x//y", // not a comment inside
    "mcp": {
        "servers": {
            // mine
            "other": { "command": ["x"] } // keep
        }
    }
}
"""


class T(unittest.TestCase):
    def test_add_and_take_out(self):
        for text, com in ((JC, True), ('{"z":1,"a":{"k":[1]}}', False), ("{}", False), ("{\n}\n", False), ("", False), ('{\r\n  "a": 1\r\n}\r\n', False),
                          ('{\n\t"a": 1,\n\t"b": 2,\n}\n', True), ("{\n  // nothing yet\n}\n", True), ('{"mcp": {}}', False)):
            d = Doc(text, com)
            was = d.text
            before = d.get([])
            d.set(["mcp", "servers", "me"], {"command": ["p", "s"], "environment": {"A": "1"}})
            self.assertEqual(d.get(["mcp", "servers", "me", "command", 1]), "s")
            for line in was.splitlines():                       # every old line is still there, at most with a comma more
                if line.strip("{} \t"):
                    self.assertTrue(line in d.text or line.rstrip() + "," in d.text or re.sub(r" //", ", //", line, count=1) in d.text or "\n" not in was, (line, d.text))
            self.assertEqual({k: v for k, v in d.get([]).items() if k != "mcp"}, {k: v for k, v in before.items() if k != "mcp"})
            d.remove(["mcp", "servers", "me"])
            for p in (["mcp", "servers"], ["mcp"]):
                if d.get(p) == {} and not Doc(was, com).has(p):
                    d.remove(p)
            self.assertEqual(d.get([]), before)
            if com is False and "{\n}" not in was and "\r" not in was:
                self.assertEqual(d.text, was)

    def test_comments_stay(self):
        d = Doc(JC, True)
        d.set(["mcp", "servers", "me"], {"x": 1})
        for c in ("// head", "// one", "/* two */", "// list", "// mine", "// keep", "// not a comment inside"):
            self.assertIn(c, d.text)
        self.assertIn('"other": { "command": ["x"] }, // keep\n            "me"', d.text)
        d.remove(["mcp", "servers", "me"])
        self.assertEqual(d.text, JC)

    def test_faults(self):
        for bad in ("{", '{"a":1,}', '{"a" 1}', "{'a':1}", '{"a":1} x', "// c\n{}", '{"a":tru}', '{"a":"x\ny"}'[:7]):
            with self.assertRaises(ValueError, msg=bad):
                Doc(bad)
        with self.assertRaises(ValueError):
            Doc('{"hooks": 3}').set(["hooks", "PreToolUse"], [])
        with self.assertRaises(ValueError):
            Doc("[]").set(["a"], 1)

    def test_random(self):
        r = random.Random(7)

        def make(n):
            k = r.randrange(6 if n else 3)
            if k == 3:
                return [make(n - 1) for _ in range(r.randrange(4))]
            if k > 3:
                return {r.choice("abcdefg") + str(i): make(n - 1) for i in range(r.randrange(4))}
            return r.choice([1, -2.5, True, None, 'q"\\\u00e9', "//x", "}"])
        for i in range(400):
            o = {"k%d" % j: make(3) for j in range(r.randrange(4))}
            text = json.dumps(o, indent=r.choice([None, 1, 2, 4, "\t"]), ensure_ascii=r.random() < .5)
            d = Doc(text)
            self.assertEqual(d.get([]), o)
            d.append(["hooks", "PreToolUse"], {"m": "Bash", "hooks": [{"c": 1}]})
            d.append(["hooks", "PreToolUse"], {"m": "two"})
            self.assertEqual(json.loads(d.text), dict(o, hooks={"PreToolUse": [{"m": "Bash", "hooks": [{"c": 1}]}, {"m": "two"}]}))
            d.set(["hooks", "PreToolUse", 0, "m"], "B")
            d.remove(["hooks", "PreToolUse", 0])
            self.assertEqual(json.loads(d.text)["hooks"], {"PreToolUse": [{"m": "two"}]})
            for key in r.sample(sorted(o), len(o)):
                d.remove([key])
                del o[key]
                self.assertEqual({k: v for k, v in json.loads(d.text).items() if k != "hooks"}, o)
            d.remove(["hooks"])
            self.assertEqual(json.loads(d.text), {})


if __name__ == "__main__":
    unittest.main(verbosity=1)
