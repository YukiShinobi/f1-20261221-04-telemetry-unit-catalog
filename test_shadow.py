import csv
from hashlib import sha256
import io
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest

import catalog
from shadow import assess, parse_capture, read_plan

FIX = Path("fixtures")
PLAN = (FIX / "plan.json").read_bytes()
REF = Path("release-a.json").read_bytes()
LEGACY = (FIX / "legacy.csv").read_bytes()
CAND = (FIX / "candidate.csv").read_bytes()
GOOD = (FIX / "reviewed.json").read_bytes()
BAD = (FIX / "proposed.json").read_bytes()


def review(spec=GOOD, candidate=CAND, legacy=LEGACY, plan=PLAN):
    return assess(plan, REF, legacy, spec, candidate)


def change(data, tick, column, value):
    rows = list(csv.reader(io.StringIO(data.decode())))
    row = rows[1 + tick - 7800]
    row[rows[0].index(column)] = value
    return ("\n".join(",".join(r) for r in rows) + "\n").encode()


def omit(data, *ticks):
    return b"".join(line for line in data.splitlines(keepends=True)
                    if line.split(b",")[1] not in {str(t).encode() for t in ticks})


class Qualification(unittest.TestCase):
    def test_ordinary_export_accepts_both_errors(self):
        cap = parse_capture(read_plan(PLAN), BAD, CAND)
        exported = catalog.bundle(BAD, cap.csv_bytes)
        self.assertEqual(exported["session.csv"].splitlines()[1], b"4,0,77,0,100,8")
        result, files = review(BAD)
        self.assertEqual(files, {})
        self.assertEqual(result["blocked_triggers"], 24)
        self.assertEqual(result["decision"], "hold")
        self.assertEqual(result["channels"]["gear"]["over"], 0)
        self.assertAlmostEqual(result["laps"][0]["peak_error_m"], 225.15277777778)
        speed, pedals = result["trials"]["trials"]
        self.assertEqual([speed["hypothesis"], pedals["hypothesis"]], ["m/s", "exchange pedals"])
        for trial in [speed, pedals]:
            self.assertEqual(trial["result"], "supported for review")
            self.assertEqual(trial["declared_holdout_failures"], 12)
            self.assertEqual(trial["holdout_failures"], 0)

    def test_fixing_distance_alone_does_not_clear_pedals(self):
        report, files = review((FIX / "speed-only.json").read_bytes())
        self.assertEqual([lap["peak_error_m"] for lap in report["laps"]], [0, 0])
        self.assertEqual(report["trace"][0]["issues"], ["throttle", "brake", "brake active state"])
        self.assertFalse(files)

    def test_verified_session_keeps_actual_candidate_and_binds_both_sources(self):
        data = change(CAND, 7802, "wheel", "77.01")
        report, files = review(candidate=data)
        self.assertEqual(report["decision"], "pass")
        self.assertEqual(report["inputs"]["candidate_csv"], sha256(data).hexdigest())
        self.assertEqual(report["inputs"]["reference_csv"], sha256(LEGACY).hexdigest())
        self.assertEqual(report["session_sha256"], sha256(files["session.csv"]).hexdigest())
        self.assertEqual(files["session.csv"].splitlines()[3], b"4,1,277.236,0,12,8")
        self.assertEqual(report["channels"]["speed"]["worst_signed"], 0.036)
        self.assertEqual(report["channels"]["speed"]["worst_trigger"], 7802)

    def test_holdout_contradiction_cannot_retrain_or_approve(self):
        result, files = review(BAD, change(CAND, 7820, "wheel", "147.6"))
        trial = result["trials"]["trials"][0]
        self.assertEqual(trial["discovery_failures"], dict(declared=12, mph=12, **{"m/s": 0}))
        self.assertEqual(trial["hypothesis"], "m/s")
        self.assertEqual(trial["holdout_failures"], 1)
        self.assertEqual(trial["result"], "contradicted")
        self.assertFalse(files)

    def test_wrong_speed_scale_is_not_always_a_unit_error(self):
        result, _ = review(candidate=change(CAND, 7800, "wheel", "60"))
        trial = result["trials"]["trials"][0]
        self.assertEqual(trial["result"], "no unique explanation")
        self.assertNotIn("hypothesis", trial)

    def test_identical_flat_pedals_do_not_demonstrate_coverage(self):
        a, b = LEGACY, CAND
        for t in range(7812, 7824):
            a, b = change(a, t, "brake", "0"), change(b, t, "p2", "0")
        result, files = review(candidate=b, legacy=a)
        self.assertEqual(result["blocked_triggers"], 0)
        self.assertIn("holdout brake span", result["blocks"][0])
        self.assertFalse(files)

    def test_both_loggers_missing_same_trigger_and_unilateral_drop(self):
        r, files = review(candidate=omit(CAND, 7801, 7815), legacy=omit(LEGACY, 7801))
        self.assertEqual(r["trace"][1]["issues"], ["reference absent", "candidate absent"])
        self.assertEqual(r["trace"][15]["issues"], ["candidate absent"])
        self.assertEqual(r["channels"]["speed"]["compared"], 22)
        self.assertEqual(r["trace"][16]["delta"]["speed"], 0)
        self.assertEqual([l["shared_intervals"] for l in r["laps"]], [9, 9])
        self.assertEqual(r["trials"]["trials"], [])
        self.assertFalse(files)

    def test_drop_patterns_preserve_only_adjacent_support(self):
        rng = random.Random(214)
        ticks = set(range(7800, 7824))
        for _ in range(250):
            a, b = ({t for t in ticks if rng.random() < .23} for _ in range(2))
            r, _ = review(candidate=omit(CAND, *b), legacy=omit(LEGACY, *a))
            shared = ticks - a - b
            self.assertEqual(r["blocked_triggers"], len(a | b))
            self.assertEqual(sum(l["shared_intervals"] for l in r["laps"]),
                             sum(t + 1 in shared and t != 7811 for t in shared))
            self.assertEqual(r["channels"]["time"]["compared"], len(shared))

    def test_bad_cells_keep_other_evidence_without_export(self):
        for key, raw, issue in [("p1", "", "throttle missing"), ("G", "NaN", "gear invalid"),
                                ("wheel", "125", "speed outside"), ("p2", "-1", "brake outside")]:
            with self.subTest(key=key):
                r, files = review(candidate=change(CAND, 7801, key, raw))
                self.assertIn("candidate " + issue, r["trace"][1]["issues"])
                self.assertEqual(r["trace"][1]["candidate"]["line"], 3)
                self.assertEqual(r["channels"]["lap"]["compared"], 24)
                self.assertFalse(files)

    def test_binary_rounding_cannot_erase_bad_input(self):
        for key, raw in [("p1", "100.00000000000000001"), ("G", "7.999999999999999999"),
                         ("L", "4.000000000000000001"), ("p2", "1e-900")]:
            report, files = review(candidate=change(CAND, 7800, key, raw))
            self.assertTrue(report["trace"][0]["candidate"]["errors"])
            self.assertFalse(files)

    def test_clock_cannot_cross_integration_cutoff_silently(self):
        a = change(LEGACY, 7800, "clock", "0")
        a = change(a, 7801, "clock", "1000")
        a = change(a, 7802, "clock", "1250")
        b = change(change(CAND, 7801, "sec", "1.001"), 7802, "sec", "1.25")
        report, files = review(candidate=b, legacy=a)
        self.assertEqual(report["channels"]["time"]["over"], 0)
        self.assertIn("coverage differs", report["trace"][1]["issues"])
        self.assertFalse(files)
        r, _ = review(candidate=b, legacy=change(a, 7801, "clock", "1001"))
        self.assertEqual(r["laps"][0]["both_gaps"], 1)
        self.assertEqual(r["laps"][0]["shared_intervals"], 10)
        self.assertEqual(r["decision"], "pass")

    def test_mid_lap_distance_drift_can_cancel_at_end(self):
        b = CAND
        for i, v in enumerate([77, 78, 77, 71, 64, 56, 49, 43, 40, 41, 43, 46]):
            b = change(b, 7800+i, "wheel", str(v + (.125 if i < 6 else -.125)))
        result, files = review(candidate=b)
        lap = result["laps"][0]
        self.assertEqual(result["channels"]["speed"]["over"], 0)
        self.assertAlmostEqual(lap["reference_m"], lap["candidate_m"])
        self.assertGreater(lap["peak_error_m"], .25)
        self.assertIn("distance", result["trace"][5]["issues"])
        self.assertFalse(files)

    def test_exact_tolerance_and_discrete_mismatches(self):
        self.assertTrue(review(candidate=change(CAND, 7803, "p2", "70.2"))[1])
        for key, value, issue in [("p2", "70.201", "brake"), ("sec", "1", "candidate time order"),
                                  ("G", "6", "gear"), ("L", "5", "lap")]:
            r, files = review(candidate=change(CAND, 7803, key, value))
            self.assertIn(issue, r["trace"][3]["issues"])
            self.assertFalse(files)

    def test_scope_and_ambiguous_identity_fail_before_pairing(self):
        for value in ["7800", "7802", "07801", "7799", "8000", "1.1"]:
            with self.assertRaisesRegex(ValueError, "trigger"):
                review(candidate=change(CAND, 7801, "trigger", value))
        with self.assertRaisesRegex(ValueError, "capture"):
            review(candidate=change(CAND, 7801, "capture", "OTHER"))
        with self.assertRaisesRegex(ValueError, "columns"):
            review(candidate=CAND.replace(b",p1,", b",p2,"))
        with self.assertRaisesRegex(ValueError, "dimensions"):
            review(GOOD.replace(b"m/s", b"kPa"))

    def test_sub_tolerance_brake_offset_moves_the_first_positive_sample(self):
        r, files = review(candidate=change(CAND, 7800, "p2", "0.1"))
        self.assertEqual(r["channels"]["brake"]["over"], 0)
        self.assertEqual(r["trace"][0]["issues"], ["brake active state"])
        self.assertFalse(files)

    def test_bad_plan_is_rejected(self):
        for change_set in [dict(first=True), dict(last=40000), dict(origin="team"),
                           dict(distance_m=-1), dict(tolerance={}), dict(capture="<script>"),
                           dict(minimum_span={"speed": 0, "throttle": 40, "brake": 30})]:
            with self.assertRaises(ValueError):
                review(plan=json.dumps(dict(json.loads(PLAN), **change_set)).encode())

    def test_verify_refuses_changes_and_stale_exports_on_hold(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "check"
            for mode in ("proposed", "reviewed"):
                dest = folder.with_name(mode)
                cmd = [sys.executable, "shadow.py", FIX/"plan.json", "release-a.json", FIX/"legacy.csv",
                       FIX/(mode+".json"), FIX/"candidate.csv", dest]

                def run(*extra):
                    return subprocess.run([*cmd, *extra], capture_output=True, timeout=10).returncode

                self.assertEqual(run(), int(mode == "proposed"))
                self.assertEqual(run("--verify"), int(mode == "proposed"))
                self.assertEqual(run(), 2)
                self.assertNotIn("/*REPORT*/", (dest/"review.html").read_text(encoding="utf8"))
                self.assertEqual((dest/"session.csv").exists(), mode == "reviewed")
                (dest/"session.csv").write_bytes(b"unexpected")
                self.assertEqual(run("--verify"), 2)
