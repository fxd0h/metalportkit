#!/usr/bin/env python3
"""The decision rule (lib/runkit_decide.py) on made-up series: 10,000 of two equal programs for each form of noise that real runs show and each number of
runs. How often is one of them called faster or slower? And how often is a true difference of the promised size found?"""
import math
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "lib"))
import runkit_decide as D  # noqa: E402

SERIES = int(os.environ.get("MPK_TEST_SERIES", "10000"))
RISK = 0.05
NS = (2, 3, 4, 6, 10)


def even(r, m):
    return [r.gauss(0, 1) for _ in range(m)]


def outliers(r, m):                             # one run in ten is slower, by up to 9 times the noise
    return [r.gauss(0, 1) + (r.random() < .1) * 9 * r.random() for _ in range(m)]


def heat(r, m):                                 # slower and slower, then steady
    return [r.gauss(0, 1) + 6 * (1 - math.exp(-t / 3.0)) for t in range(m)]


def throttled(r, m):                            # a step at some moment: the machine is held back from there on
    at = r.random() * m
    return [r.gauss(0, 1) + 6 * (t >= at) for t in range(m)]


def sticky(r, m):                               # each run resembles the one before
    x, out = r.gauss(0, 1), []
    for _ in range(m):
        out.append(x)
        x = .7 * x + math.sqrt(1 - .49) * r.gauss(0, 1)
    return out


def walk(r, m):
    x, out = 0.0, []
    for _ in range(m):
        x += r.gauss(0, 1)
        out.append(x)
    return out


def two_levels(r, m):                           # a program that comes up in one of two states
    return [r.gauss(0, .1) + 5 * (r.random() < .5) for _ in range(m)]


def rare_level(r, m):
    return [r.gauss(0, .1) + 5 * (r.random() < .2) for _ in range(m)]


def skewed(r, m):
    return [math.exp(r.gauss(0, 1)) for _ in range(m)]


def coarse(r, m):                               # a clock that shows whole steps
    return [float(round(r.gauss(0, 1))) for _ in range(m)]


FORMS = (even, outliers, heat, throttled, sticky, walk, two_levels, rare_level, skewed, coarse)
# a rate counted over 10,000 series is itself uncertain: three of its standard errors
SLACK = 3 * math.sqrt(RISK * (1 - RISK) / SERIES)


def turns(xs):
    """The runs of A and B when they take turns A B B A, as the engine orders them."""
    return [x for i, x in enumerate(xs) if i % 4 in (0, 3)], [x for i, x in enumerate(xs) if i % 4 in (1, 2)]


def rate(form, n, rule, blocks=False, shift=0.0):
    r, hits = random.Random(n), 0
    for _ in range(SERIES):
        xs = form(r, 2 * n + (1 if blocks else 0))
        a, b = (xs[0::2], xs[1::2]) if blocks else turns(xs)
        hits += rule([100 + x for x in a], [100 + x + shift for x in b])
    return hits / SERIES


def older(base, cand):
    """The rule that stood here before: 95 % of the medians of resampled runs on one side of 0."""
    r = random.Random(1)
    ds = sorted(D.median(r.choices(cand, k=len(cand))) - D.median(r.choices(base, k=len(base))) for _ in range(200))
    return ds[4] > 0 or ds[194] < 0


class EqualPrograms(unittest.TestCase):
    def test_equal_programs_are_told_apart_no_more_often_than_the_risk(self):
        for n in NS:
            got = {f.__name__: rate(f, n, D.told) for f in FORMS}
            print("  %2d runs a side: %s" % (n, " ".join("%s %.1f%%" % (k, 100 * v) for k, v in got.items())))
            for k, v in got.items():
                self.assertLessEqual(v, RISK + SLACK, "%d runs a side, %s" % (n, k))

    def test_equal_blocks_inside_one_run(self):
        for n in NS[1:]:
            got = {f.__name__: rate(f, n, D.told, blocks=True) for f in FORMS}
            print("  %2d blocks a side: %s" % (n, " ".join("%s %.1f%%" % (k, 100 * v) for k, v in got.items())))
            for k, v in got.items():
                self.assertLessEqual(v, RISK + SLACK, "%d blocks a side, %s" % (n, k))

    def test_the_older_rule_is_caught_by_this_test(self):
        global SERIES
        keep, SERIES = SERIES, 1000
        try:
            self.assertGreater(rate(even, 3, older), 0.07)
            self.assertGreater(rate(even, 2, older), 0.25)
        finally:
            SERIES = keep


class TrueDifferences(unittest.TestCase):
    def test_a_difference_is_found_at_the_promised_rate(self):
        """pairs_for() says how many runs a difference needs: a series of that size finds it in 8 of 10."""
        rows = {}
        for shift in (5.0, 4.0, 3.5, 3.0, 2.5, 2.0, 1.5, 1.2):
            n = D.pairs_for(shift, 1.0)
            rows[shift] = (n, rate(even, n, D.told, shift=shift))
        print("  true difference in units of the noise: " + " ".join("%g needs %d: %.0f%%" % (k, n, 100 * v) for k, (n, v) in rows.items()))
        for k, (n, v) in rows.items():
            self.assertGreaterEqual(v, 0.8 - 3 * math.sqrt(.16 / SERIES), "%g with %d runs" % (k, n))

    def test_under_other_noise_it_is_found_too(self):
        for f, sd in ((outliers, 1.86), (coarse, 1.04), (skewed, 2.16)):
            n = D.pairs_for(3.0, sd)
            self.assertGreaterEqual(rate(f, n, D.told, shift=3.0), 0.8 - 3 * math.sqrt(.16 / SERIES), "%s with %d runs" % (f.__name__, n))


class Words(unittest.TestCase):
    def test_a_noisy_series_of_three_equal_ones(self):
        """The case that was seen: three runs a side of one and the same program, one side by luck a little above."""
        d = D.decide([40.0, 41.0, 40.4], [41.05, 41.3, 41.1])
        self.assertTrue(older([40.0, 41.0, 40.4], [41.05, 41.3, 41.1]), "the older rule told them apart")
        self.assertEqual((d["decision"], d["verdict"]), ("CANNOT TELL", "VOID"))
        self.assertRegex(D.say(d), r"^CANNOT TELL \(sees 2\.\d+ %, measured 1\.\d+ %; \d+ more pairs? would see it in 8 of 10 series\)$")

    def test_one_run_a_side_has_figures_and_no_verdict(self):
        d = D.decide([40.0], [20.0], min_n=1)
        self.assertEqual((d["decision"], d["verdict"], d["delta_pct"], d["sees"]), ("VOID", "VOID", -50.0, None))
        self.assertIn("no verdict on speed", d["why"])

    def test_two_runs_a_side_never_tell(self):
        d = D.decide([40.0, 40.1], [20.0, 20.1], min_n=2)
        self.assertEqual((d["decision"], d["verdict"], d["more"]), ("CANNOT TELL", "VOID", 1))
        self.assertIn("3 a side are the least", d["why"])

    def test_what_it_sees_is_the_edge_of_what_it_tells(self):
        r = random.Random(3)
        for n in (3, 4, 6, 10):
            for _ in range(40):
                a, b = even(r, n), even(r, n)
                d = D.decide([100 + x for x in a], [100 + x for x in b])
                mid = sum(b) / n - sum(a) / n
                put = lambda by: D.told([100 + x for x in a], [100 + x - mid + math.copysign(by, mid) for x in b])
                if not put(abs(mid)):
                    self.assertTrue(put(d["sees"] * 1.001), (n, a, b))
                    self.assertFalse(put(min(abs(mid), d["sees"] * .9)))
                self.assertEqual(d["decision"] in ("FASTER", "SLOWER"), D.told([100 + x for x in a], [100 + x for x in b]))

    def test_a_stricter_risk_needs_more_runs(self):
        self.assertEqual(D.decide([40, 41, 40.5], [46, 47, 46.5], ci=0.99)["decision"], "CANNOT TELL")
        self.assertEqual(D.decide([40, 41, 40.5, 40.2, 40.7], [46, 47, 46.5, 46.2, 46.4], ci=0.99)["decision"], "SLOWER")

    def test_quantiles(self):
        for p, df, want in ((.975, 1, 12.706), (.975, 4, 2.776), (.975, 5, 2.571), (.995, 10, 3.169), (.8, 3, .978)):
            self.assertAlmostEqual(D.t_quantile(p, df), want, 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
