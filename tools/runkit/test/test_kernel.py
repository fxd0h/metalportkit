#!/usr/bin/env python3
"""runkit-kernel: every gate with a planted misuse that must be refused and a good case that must pass. All names are made up."""
import hashlib, json, os, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "bin", "runkit-kernel")
P, NAME = "aaaa000011112222", "fx:CS_SmokeMarchSparkGlowTiles0"
SIB, SIBNAME = "bbbb000011112222", "fx:CS_Smoke_Tiles_2"
ORIGINAL = "The original walks 48 places along the ray and weights each by 0.318309 before it adds the lamp's colour.\n"


def sha(p):
    with open(p, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class Base(unittest.TestCase):
    def setUp(self):
        root = os.environ.get("MPK_RUNKIT_TEST_DIR") or os.path.join(HERE, "..", "scratch")
        os.makedirs(root, exist_ok=True)
        self.d = tempfile.mkdtemp(prefix="kernel-", dir=root)
        self.addCleanup(shutil.rmtree, self.d, True)
        self.put("names.tsv", "%s\tcompute\t%s\n%s\tcompute\t%s\n" % (P, NAME, SIB, SIBNAME))
        self.put("prices.tsv", "%s\t3.1\tharbour\n" % SIB)
        self.config()

    def config(self, **kw):
        d = {"format": "runkit.kernel-config", "root": "kernels", "scene": "harbour", "names": "names.tsv", "prices": "prices.tsv", "level_key": "APP_QUALITY"}
        self.put("config.json", dict(d, **kw))

    def path(self, *n):
        return os.path.join(self.d, *n)

    def put(self, name, data):
        p = self.path(name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))
        return p

    def k(self, *n):
        return self.path("kernels", P, *n)

    def run_tool(self, *args, code=0, says=()):
        r = subprocess.run([sys.executable, TOOL, "--config", self.path("config.json")] + list(args), capture_output=True, text=True)
        self.assertEqual(r.returncode, code, "%s\n%s%s" % (args, r.stdout, r.stderr))
        for s in says:
            self.assertIn(s, r.stdout + r.stderr)
        return r.stdout

    def refused(self, *args, says=()):
        return self.run_tool(*args, code=78, says=says)

    # ---- the stages, each by the honest route
    def price_report(self, **kw):
        self.put("timer.log", "timer: one program in the span\n")
        d = {"format": "runkit.kernel-price", "program": P, "name": NAME, "scene": "harbour", "ms": 3.0, "timed": "as-played",
             "programs_in_timed_span": [P], "log": "timer.log", "leave_out": {"frame_ms_with": 33.0, "frame_ms_without": 30.1, "log": "timer.log"}}
        d.update(kw)
        return self.put("price.json", d)

    def price(self):
        self.run_tool("price", P, "--from", self.price_report())

    def replay(self, name, **kw):
        d = {"format": "runkit.kernel-replay", "program": P, "set": name, "equal": True}
        d.update(kw)
        return self.put("replay-%s.json" % name, d)

    def add(self, name, scene, *more, **kw):
        folder = os.path.dirname(self.put("sets/%s/inputs.bin" % name, "recorded " + name))
        return self.run_tool("record", P, "--set", name, "--scene", scene, "--dir", folder, *more, **kw)

    def record(self):
        self.price()
        self.add("dusk", "harbour", "--replay", self.replay("dusk"))
        self.add("noon", "square", "--replay", self.replay("noon"))

    def pages(self, extra=""):
        self.run_tool("goal", P, "--init")
        with open(self.k("goal", "goal.md")) as f:
            head = f.readline()
        self.put("kernels/%s/goal/goal.md" % P, head + "\n# Goal\nThe glow of small lamps in the air.\n"
                 "\n## What must come out\nThe light that reaches the eye through the air from every lamp.\n"
                 "\n## Formats\nOne volume of half floats, 160 by 92 by 64.\n\n## What may differ\nThe mean, by less than the frame's own noise.\n"
                 "\n## What the next pass needs\nThe sum along the ray at each depth.\n" + extra)
        self.limits()
        self.put("kernels/%s/judge/original.md" % P, ORIGINAL)

    def limits(self, **kw):
        m = {"mean": {"noise": 0.01, "limit": 0.01}}
        d = {"noise_frames": 8, "normal": m, "fast": {"mean": {"noise": 0.01, "limit": 0.05, "why": "the player chose speed"}}, "high": m,
             "better": {"measure": "ref_error", "less_is_better": True, "min_gain": 0.01}}
        d.update(kw)
        self.put("kernels/%s/goal/limits.json" % P, d)

    def goal(self):
        self.record()
        self.pages()
        self.run_tool("goal", P, "--by", "describer")

    def session(self, room, *extra, name=None):
        uses = [{"type": "tool_use", "name": "Read", "input": {"file_path": os.path.join(room, "brief.md")}}]
        uses += [{"type": "tool_use", "name": t, "input": i} for t, i in extra]
        return self.put(name or "session-%s.jsonl" % os.path.basename(room), json.dumps({"message": {"content": uses}}) + "\n")

    def results(self, tag, kernel_sha, sets=("dusk", "noon"), **kw):
        out = []
        for s in sets:
            d = {"format": "runkit.kernel-result", "program": P, "set": s, "kernel_sha": kernel_sha, "us": 1000, "n": 10, "mhz": 1400,
                 "spread_us": 12, "limiter": "arithmetic", "throughput_pct": 40, "measures": {"mean": 0.004, "ref_error": 0.10}}
            d.update(kw)
            out.append(self.put("result-%s-%s.json" % (tag, s), d))
        return out

    def plain(self, **kw):
        self.goal()
        self.run_tool("plain", P, "--open")
        room = self.k("rooms", "plain")
        kernel = self.put("kernels/%s/rooms/plain/plain.metal" % P, "plain kernel")
        self.run_tool("plain", P, "--kernel", kernel, "--by", "other", "--session", self.session(room), "--result", *self.results("plain", sha(kernel)), **kw)

    IDEAS = {"a": "light the shared air once per cell then read it for each ray", "b": "integrate each lamp in closed form along the whole line of sight"}

    def budget(self):
        self.plain()
        self.run_tool("write", P, "--budget", *self.results("today", "today"))
        self.itself()
        for n, idea in self.IDEAS.items():
            self.run_tool("write", P, "--room", n, "--idea", idea)

    def itself(self, code=0, says=(), frames=2, tag="self", **measures):
        m = dict({"mean": 0.001, "ref_error": 0.001}, **measures)
        return self.run_tool("judge", P, "--self", "--result", *self.results(tag, "today", frames=frames, measures=m), code=code, says=says)

    def hand(self, room, form, body=None):
        kernel = self.put("kernels/%s/rooms/%s/%s.metal" % (P, room, form), body or "%s %s" % (room, form))
        self.run_tool("write", P, "--room", room, "--form", form, "--kernel", kernel, "--session", self.session(self.k("rooms", room)))
        return kernel

    def judge(self, room, form, us, says=(), tag=None, **measures):
        kernel = self.k("rooms", room, form + ".metal")
        m = dict({"mean": 0.004, "ref_error": 0.10}, **measures)
        return self.run_tool("judge", P, "--room", room, "--form", form, "--result",
                             *self.results(tag or "%s-%s" % (room, form), sha(kernel), us=us, measures=m), says=says)

    def judged(self):
        self.budget()
        for room, us in (("a", 500), ("b", 600)):
            for form in ("normal", "fast", "high"):
                self.hand(room, form)
        self.judge("a", "normal", 500, says=["stands as Normal"])
        self.judge("b", "normal", 600)
        self.judge("a", "fast", 300, says=["stands as Fast"], mean=0.03)
        self.judge("b", "high", 700, says=["stands as High"], ref_error=0.02)

    def verdict(self, **kw):
        d = {"format": "runkit.experiment-verdict", "verdict": "PASS", "experiment": {"mode": "inrun", "differing": ["APP_QUALITY"]},
             "arms": [{"label": "today", "env": {"APP_TWIN_OF": P}}] + [{"label": f, "env": {"APP_QUALITY": str(i)}} for i, f in enumerate(("fast", "normal", "high"), 1)],
             "runs": [{"verdict": "PASS", "picture": {"verdict": "OK"}}],
             "comparisons": [{"cand": "fast", "decision": "FASTER", "median_base": 33.0, "median_cand": 30.9},
                             {"cand": "normal", "decision": "FASTER", "median_base": 33.0, "median_cand": 31.6},
                             {"cand": "high", "decision": "SLOWER", "median_base": 33.0, "median_cand": 33.4}],
             "numbers": [{"unit": "ms"}]}
        d.update(kw)
        return self.put("verdict.json", d)

    def play_args(self):
        return ["play", P] + [x for f, r in (("normal", "a"), ("fast", "a"), ("high", "b")) for x in ("--kernel", "%s=%s" % (f, self.k("rooms", r, f + ".metal")))]

    def state(self):
        return json.loads(self.run_tool("status", P, "--json"))["kernels"][0]


class Price(Base):
    def test_good_and_the_like_name_is_told(self):
        self.run_tool("price", P, "--from", self.price_report(), says=["3.00 ms as played", "like: fx:CS_Smoke_Tiles", "3.10 ms"])
        self.assertEqual(self.state()["stage"], "record")

    def test_lost_case_the_cheap_namesake(self):
        """A kernel was written for a family that costs 0.2 ms because its name was like that of a 3 ms family."""
        src = self.price_report(ms=0.24, leave_out={"frame_ms_with": 33.0, "frame_ms_without": 32.8, "log": "timer.log"})
        self.refused("price", P, "--from", src, says=["0.24 ms as played, under the floor", "like: fx:CS_Smoke_Tiles", "3.10 ms"])
        self.assertTrue(self.state()["refused"])
        self.refused("record", P, "--set", "dusk", "--scene", "harbour", "--dir", self.d, says=["needs stage price first"])
        self.refused("write", P, "--room", "a", "--idea", self.IDEAS["a"], says=["needs stage price first"])

    def test_lost_case_the_row_of_a_map(self):
        self.refused("price", P, "--from", self.price_report(programs_in_timed_span=[P, SIB]), says=["is no price"])

    def test_other_scene_no_leave_out_no_log(self):
        self.refused("price", P, "--from", self.price_report(scene="square"), says=["the scene that decides"])
        self.refused("price", P, "--from", self.price_report(leave_out=None), says=["no run that leaves the program out"])
        self.refused("price", P, "--from", self.price_report(log="nowhere.log"), says=["'log' must name the file"])
        self.refused("price", P, "--from", self.price_report(program=SIB), says=["not of " + P])

    def test_a_changed_log_undoes_the_stage(self):
        self.price()
        self.put("timer.log", "edited\n")
        self.assertEqual(self.state()["stage"], "price")


class Record(Base):
    def test_made_up_inputs_are_never_the_only_ones(self):
        self.price()
        self.add("fake", "harbour", "--made-up")
        self.add("fake2", "square", "--made-up")
        self.refused("goal", P, "--init", says=["no real recording of the scene that decides"])

    def test_one_scene_is_not_enough(self):
        self.price()
        self.add("dusk", "harbour", "--replay", self.replay("dusk"))
        self.refused("goal", P, "--init", says=["no real recording of another scene"])

    def test_replay(self):
        self.price()
        self.add("dusk", "harbour", says=["needs --replay"], code=78)
        self.add("dusk", "harbour", "--replay", self.replay("dusk", equal=False), says=["does not give the recorded output"], code=78)
        self.add("dusk", "harbour", "--replay", self.replay("dusk", program=SIB), says=["not of"], code=78)
        self.add("dusk", "harbour", "--replay", self.replay("noon"), says=["is of recording 'noon'"], code=78)
        self.add("dusk", "harbour", "--replay", self.replay("dusk", equal=False), "--told", "one texel of the rim, last bit")

    def test_a_dcap_report(self):
        self.price()
        rep = self.put("dcap.json", {"source": P, "bundle": "/x/dusk", "result": "MATCH", "match": {"equal": 1}})
        self.add("dusk", "harbour", "--replay", rep, says=["recorded dusk"])


class Goal(Base):
    def test_template_alone_is_refused_then_good(self):
        self.record()
        self.run_tool("goal", P, "--init")
        self.refused("goal", P, "--by", "describer", says=["placeholder", "judge/original.md"])
        shutil.rmtree(self.k("goal"))
        self.pages()
        self.run_tool("goal", P, "--by", "describer", says=["pass the lint"])

    def test_method_words_and_constants_of_the_original(self):
        self.record()
        self.pages("\n## Note\nFor each ray take 48 samples and weight by 0.318309.\n")
        self.refused("goal", P, "--by", "describer", says=["'For each' tells a method", "constant 48", "constant 0.318309"])

    def test_a_formula_that_is_the_result_is_named(self):
        self.record()
        self.pages("\n## Note\nThe phase function is 0.318309 times the cosine.\n")
        given = self.put("given.json", {"0.318309": "1/pi: the formula is the result"})
        self.run_tool("goal", P, "--by", "describer", "--given", given)

    def test_limits_come_from_the_noise_and_name_all_forms(self):
        self.record()
        self.pages()
        self.limits(normal={"mean": {"noise": 0.01, "limit": 0.05}}, fast={}, better=None, noise_frames=1)
        self.refused("goal", P, "--by", "describer", says=["above the noise needs 'why'", "no 'fast' limits", "what High does better", "2 or more"])


class Plain(Base):
    def test_green(self):
        self.plain()
        self.assertEqual(self.state()["stage"], "write")

    def test_lost_case_no_writer_before_the_plain_kernel(self):
        """Nine kernels were written against a contract with faults: a room is refused until a plain kernel agrees."""
        self.goal()
        self.refused("write", P, "--budget", *self.results("today", "today"), says=["needs stage plain first"])
        self.refused("write", P, "--room", "a", "--idea", self.IDEAS["a"], says=["needs stage plain first"])

    def test_red_means_mend_the_pages(self):
        self.goal()
        self.run_tool("plain", P, "--open")
        kernel = self.put("kernels/%s/rooms/plain/plain.metal" % P, "plain")
        s = self.session(self.k("rooms", "plain"))
        res = self.results("red", sha(kernel), measures={"mean": 0.3})
        self.refused("plain", P, "--kernel", kernel, "--by", "other", "--session", s, "--result", *res, says=["mend the pages", "mean 0.3"])
        self.refused("write", P, "--budget", *self.results("today", "today"), says=["RED"])

    def test_same_hand_left_room_missing_set_old_report(self):
        self.goal()
        self.run_tool("plain", P, "--open")
        room = self.k("rooms", "plain")
        kernel = self.put("kernels/%s/rooms/plain/plain.metal" % P, "plain")
        ok = self.results("p", sha(kernel))
        base = ["plain", P, "--kernel", kernel, "--session"]
        self.refused(*base, self.session(room), "--by", "Describer", "--result", *ok, says=["another hand"])
        out = self.session(room, ("Read", {"file_path": self.k("judge", "original.md")}), name="peek.jsonl")
        self.refused(*base, out, "--by", "other", "--result", *ok, says=["left the room", "original.md"])
        self.refused(*base, self.session(room), "--by", "other", "--result", ok[0], says=["no result for recording(s) noon"])
        self.refused(*base, self.session(room), "--by", "other", "--result", *self.results("old", "0" * 64), says=["another kernel file"])

    def test_mended_pages_want_the_plain_kernel_again(self):
        self.plain()
        with open(self.k("goal", "goal.md"), "a") as f:
            f.write("\nOne more line.\n")
        self.run_tool("goal", P, "--by", "describer")
        self.refused("write", P, "--budget", *self.results("today", "today"), says=["mended after the plain kernel ran"])


class Write(Base):
    def test_budget_is_todays_form_and_ideas_differ(self):
        self.plain()
        self.refused("write", P, "--room", "a", "--idea", self.IDEAS["a"], says=["first the budget"])
        self.refused("write", P, "--budget", *self.results("row", "map-row"), says=["never a row of a map"])
        self.refused("write", P, "--budget", *self.results("today", "today", n=1), says=["'n' must be"])
        self.run_tool("write", P, "--budget", *self.results("today", "today"))
        self.refused("write", P, "--room", "a", "--idea", self.IDEAS["a"], says=["judge is judged", "never run"])
        self.itself(code=78, says=["refuses today's own program", "normal: mean"], tag="self-red", mean=0.5)
        self.refused("write", P, "--room", "a", "--idea", self.IDEAS["a"], says=["it was red"])
        self.itself(code=78, says=["'frames' must be"], tag="self-one", frames=1)
        self.itself(says=["passes today's program against itself"])
        self.run_tool("write", P, "--room", "a", "--idea", self.IDEAS["a"])
        with open(self.k("rooms", "a", "brief.md")) as f:
            brief = f.read()
        for s in ("1000 us at 1400 MHz", "limited by arithmetic", "throughput 40 %", "three forms"):
            self.assertIn(s, brief)
        self.assertNotIn("original.md", os.listdir(self.k("rooms", "a")))
        self.refused("write", P, "--room", "b", "--idea", self.IDEAS["a"] + " again", says=["a different one"])

    def test_a_writer_who_looked_outside_voids_the_room(self):
        self.budget()
        kernel = self.put("kernels/%s/rooms/a/normal.metal" % P, "k")
        for room, use in (("a", ("Bash", {"command": "cat ../../judge/original.md"})), ("b", ("Grep", {"path": "/srv/notes"}))):
            k2 = self.put("kernels/%s/rooms/%s/normal.metal" % (P, room), "k")
            s = self.session(self.k("rooms", room), use, name="bad-%s.jsonl" % room)
            self.refused("write", P, "--room", room, "--form", "normal", "--kernel", k2, "--session", s, says=["VOID"])
        self.refused("write", P, "--room", "a", "--form", "normal", "--kernel", kernel, "--session", self.session(self.k("rooms", "a")), says=["is void"])

    def test_a_record_of_another_room_proves_nothing(self):
        self.budget()
        kernel = self.put("kernels/%s/rooms/a/normal.metal" % P, "k")
        s = self.put("empty.jsonl", "{}\n")
        self.refused("write", P, "--room", "a", "--form", "normal", "--kernel", kernel, "--session", s, says=["not the record of this room"])

    def test_three_forms_or_why(self):
        self.budget()
        for room in ("a", "b"):
            self.hand(room, "normal")
        self.judge("a", "normal", 500)
        self.judge("b", "normal", 600)
        self.assertEqual(self.state()["stage"], "write")
        self.refused("write", P, "--room", "a", "--no-form", "fast", "--why", "no", says=["a written reason"])
        for room in ("a", "b"):
            for f in ("fast", "high"):
                self.run_tool("write", P, "--room", room, "--no-form", f, "--why", "one sum has nothing to leave out or add")
        self.assertEqual(self.state()["stage"], "play")
        self.assertIn("none: one sum", self.run_tool("status", P))


class Judge(Base):
    def test_three_forms_stand(self):
        self.judged()
        s = self.state()
        self.assertEqual(s["stage"], "play")
        self.assertEqual(s["forms"]["fast"]["entry"], "a/fast")
        self.assertEqual(s["forms"]["high"]["entry"], "b/high")
        self.assertAlmostEqual(s["forms"]["normal"]["ms_as_played"], 1.5)
        with open(self.k("rooms", "a", "letter-normal-1.md")) as f:
            self.assertNotIn("0.318309", f.read())

    def test_fast_not_cheap_enough_high_not_better_one_letter(self):
        self.budget()
        for room in ("a", "b"):
            for form in ("normal", "fast", "high"):
                self.hand(room, form)
        self.judge("a", "high", 700, says=["not yet High"], ref_error=0.02)
        self.judge("a", "normal", 500)
        self.judge("a", "fast", 450, says=["refused as Fast"], mean=0.03)
        self.judge("b", "high", 700, says=["refused as High: not better than Normal"], ref_error=0.095)
        kernel = self.k("rooms", "a", "normal.metal")
        self.refused("judge", P, "--room", "a", "--result", *self.results("again", sha(kernel)), says=["one letter a round"])

    def test_failed_as_normal_but_cheap_is_offered_as_fast(self):
        self.budget()
        for room in ("a", "b"):
            self.hand(room, "normal")
        self.judge("a", "normal", 500)
        self.judge("b", "normal", 200, says=["failed as Normal, cheap and near: offered as Fast"], mean=0.03)

    def test_a_form_no_kernel_passed_is_given_up_with_a_reason(self):
        self.budget()
        for room in ("a", "b"):
            for form in ("normal", "fast", "high"):
                self.hand(room, form)
            self.judge(room, "normal", 500 if room == "a" else 600)
        self.assertEqual(self.state()["stage"], "judge")
        for f in ("fast", "high"):
            self.run_tool("judge", P, "--no-form", f, "--why", "tried twice and nothing passed the limits")
        self.assertEqual(self.state()["stage"], "play")

    def test_other_clock_is_compared_by_cycles(self):
        self.budget()
        self.hand("a", "normal")
        kernel = self.k("rooms", "a", "normal.metal")
        self.run_tool("judge", P, "--room", "a", "--result", *self.results("clock", sha(kernel), us=1000, mhz=700), says=["by cycles", "0.500 of today"])

    def test_changed_after_the_hand_in(self):
        self.budget()
        kernel = self.hand("a", "normal")
        self.put(os.path.relpath(kernel, self.d), "edited")
        self.refused("judge", P, "--room", "a", "--result", *self.results("x", sha(kernel)), says=["changed after it was handed in"])


class Play(Base):
    def test_closes_and_the_next_one_is_told(self):
        self.judged()
        self.run_tool(*self.play_args(), "--verdict", self.verdict(), says=["CLOSED", "switched live by APP_QUALITY"])
        s = self.state()
        self.assertTrue(s["closed"])
        self.assertAlmostEqual(s["play_share"], 1.4 / 1.5)
        self.assertIn("saves 1.40 ms in play", self.run_tool("status", P))
        self.assertIn("1 closed", self.run_tool("status"))

    def test_refusals(self):
        self.judged()
        args = self.play_args() + ["--verdict"]
        self.refused(*args, self.verdict(verdict="VOID"), says=["not PASS"])
        self.refused(*args, self.verdict(experiment={"mode": "abab", "differing": ["APP_QUALITY"]}), says=["not a live twin"])
        self.refused(*args, self.verdict(experiment={"mode": "inrun", "differing": ["APP_OTHER"]}), says=["level key"])
        self.refused(*args, self.verdict(runs=[{"verdict": "PASS"}]), says=["picture was not checked"])
        self.refused(*args, self.verdict(arms=[]), says=["something else", "arms are labelled by the form"])
        self.refused("play", P, "--kernel", "normal=" + self.k("rooms", "a", "normal.metal"), "--verdict", self.verdict(), says=["no --kernel for fast, high"])
        self.refused("play", P, "--kernel", "normal=" + self.k("rooms", "b", "normal.metal"), "--verdict", self.verdict(), says=["not the file the judge passed"])
        self.config()
        self.config(level_key=None)
        self.refused(*args, self.verdict(), says=["level_key"])


class History(Base):
    def test_adopted_is_closed_and_opens_nothing(self):
        self.put("note.md", "figures\n")
        src = self.put("h.json", {"format": "runkit.kernel-history", "program": P, "name": NAME, "scene": "harbour", "price_ms": 7.0,
                                  "bench": 0.2, "saved_ms": 3.64, "evidence": ["note.md"]})
        self.run_tool("adopt", P, "--from", src, says=["0.65"])
        self.assertTrue(self.state()["adopted"])
        self.refused("price", P, "--from", self.price_report(), says=["before the tool"])
        self.refused("adopt", P, "--from", src, says=["has a state already"])

    def test_status_next_and_usage(self):
        self.run_tool("next", says=["price the next program"])
        self.price()
        self.run_tool("next", says=["record " + P])
        self.run_tool("status", "nothing00", code=78)
        self.run_tool("price", P, code=2)
        self.run_tool("frobnicate", code=2)



class Mends(Base):
    def test_span_with_other_work(self):
        span = [P, SIB]
        self.refused("price", P, "--from", self.price_report(programs_in_timed_span=span, ms=3.2), says=("others_ms",))
        self.refused("price", P, "--from", self.price_report(programs_in_timed_span=span, ms=3.2, others_ms={}), says=("others_ms",))
        self.refused("price", P, "--from", self.price_report(programs_in_timed_span=span, ms=1.5, others_ms={SIB: 0.9}), says=("0.60 ms",))
        self.run_tool("price", P, "--from", self.price_report(programs_in_timed_span=span, ms=3.2, others_ms={SIB: 0.2}), says=("3.00 ms",))

    def test_a_chain_is_priced_whole_and_not_in_part(self):
        chain = [P, SIB]
        self.refused("price", "light-chain", "--from", self.price_report(program="light-chain", members=chain, programs_in_timed_span=[P]), says=["is no price"])
        self.refused("price", "light-chain", "--from", self.price_report(program="light-chain", members=[P], programs_in_timed_span=[P]), says=["two or more"])
        self.run_tool("price", "light-chain", "--from", self.price_report(program="light-chain", members=chain, programs_in_timed_span=[SIB, P]), says=("as played",))

    def test_leave_out_owed(self):
        self.refused("price", P, "--from", self.price_report(leave_out={"owed": "no-such.tsv"}), says=("arms file",))
        self.put("arms.tsv", "base\nwithout\n")
        self.run_tool("price", P, "--from", self.price_report(leave_out={"owed": "arms.tsv"}), says=("OWED",))
        self.add("dusk", "harbour", "--replay", self.replay("dusk"))
        self.add("noon", "square", "--replay", self.replay("noon"))
        self.run_tool("goal", P, "--init")
        with open(self.k("goal", "goal.md")) as f:
            self.assertIn("not yet measured", f.readline())
        self.refused("write", P, "--room", "one", "--idea", "share nothing between the threads at all")

    def test_owed_stops_a_room_even_after_the_budget(self):
        self.put("arms.tsv", "base\n")
        self.config(rooms="outside")
        self.run_tool("price", P, "--from", self.price_report(leave_out={"owed": "arms.tsv"}))
        self.add("dusk", "harbour", "--replay", self.replay("dusk"))
        self.add("noon", "square", "--replay", self.replay("noon"))
        self.pages()
        self.run_tool("goal", P, "--by", "describer")
        self.run_tool("plain", P, "--open")
        room = self.path("outside", P + "-plain")
        self.assertTrue(os.path.isfile(os.path.join(room, "brief.md")))
        kernel = self.put("outside/%s-plain/plain.metal" % P, "plain kernel")
        clock = {"mhz": None, "clock_not_measured": "the replayer reads none", "today_us": 1000, "measures": {"mean": 0.001}}
        res = self.results("plain", sha(kernel), **clock)
        self.run_tool("plain", P, "--kernel", kernel, "--by", "other", "--session", self.session(room), "--result", *res)
        today = self.results("today", "today", us=1000, **{k: v for k, v in clock.items()})
        self.run_tool("write", P, "--budget", *today)
        self.refused("write", P, "--room", "one", "--idea", "share nothing between the threads at all", says=("owes",))
        self.run_tool("price", P, "--from", self.price_report())
        self.itself()
        self.run_tool("write", P, "--room", "one", "--idea", "share nothing between the threads at all")
        self.assertTrue(os.path.isfile(self.path("outside", "one", "brief.md")))

    def test_timing_without_a_clock_needs_today_beside_it(self):
        self.goal()
        self.run_tool("plain", P, "--open")
        kernel = self.put("kernels/%s/rooms/plain/plain.metal" % P, "plain kernel")
        room = self.k("rooms", "plain")
        self.run_tool("plain", P, "--kernel", kernel, "--by", "other", "--session", self.session(room), "--result", *self.results("plain", sha(kernel)))
        bare = self.results("today", "today", mhz=None, clock_not_measured="none here")
        self.refused("write", P, "--budget", *bare, says=("today_us",))

    def test_a_room_of_another_kernel_or_over_the_state_is_refused(self):
        self.put("outside/%s-plain/.kernel" % P, SIB + "\n")
        self.config(rooms="outside")
        self.goal()
        self.refused("plain", P, "--open", says=("that of kernel",))

    def test_room_files(self):
        self.goal()
        self.config(room_files=["bindings.h"])
        self.refused("plain", P, "--open", says=("no file",))
        self.put("bindings.h", "bindings\n")
        self.run_tool("plain", P, "--open")
        self.assertTrue(os.path.isfile(self.k("rooms", "plain", "bindings.h")))

if __name__ == "__main__":
    unittest.main()
