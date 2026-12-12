# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for the D2 interleaved-experiment analysis functions.

All tests run against fixed fixture data (synthetic round records shaped
exactly like the orchestrator's rounds.json schema); nothing here touches a
real cgroup, /proc, or any system state. The orchestrator part of
scripts/d2_interleaved_experiment.py is NOT imported at module scope either,
so even importing this module is side-effect free.
"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "scripts",
                      "d2_interleaved_experiment.py")


def load_module():
    spec = importlib.util.spec_from_file_location("d2il", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


d2il = load_module()


def make_round(index, file_moved, psi, rejected=False, a_refault=100,
               control_file_moved=0, b_file_moved=None):
    """Fixture round record in the exact schema the orchestrator emits."""
    arms = {
        "control": {"file_moved_bytes": control_file_moved,
                    "anon_moved_bytes": 0, "refault_file_pages": 10,
                    "stats_readable": True, "runner": None},
        "a": {"file_moved_bytes": file_moved, "anon_moved_bytes": 0,
              "refault_file_pages": a_refault, "stats_readable": True,
              "runner": {"status": "ok", "exit": 0}},
    }
    if b_file_moved is not None:
        arms["b"] = {"file_moved_bytes": b_file_moved, "anon_moved_bytes": 0,
                     "refault_file_pages": 50, "stats_readable": True,
                     "runner": {"status": "ok", "exit": 0}}
    return {"level": "low", "round": index, "order": ["control", "a", "b"],
            "arms": arms, "ambient_psi_mem_some": psi,
            "rejected": rejected, "rejection_reasons": ["R2:status_no_scope"] if
            rejected else []}


class MedianIqrTest(unittest.TestCase):
    def test_odd_count(self):
        s = d2il.median_iqr([1, 2, 3, 4, 100])
        self.assertEqual(s["n"], 5)
        self.assertEqual(s["median"], 3)
        self.assertAlmostEqual(s["q1"], 2.0)
        self.assertAlmostEqual(s["q3"], 4.0)

    def test_even_count(self):
        s = d2il.median_iqr([1, 2, 3, 4])
        self.assertEqual(s["median"], 2.5)

    def test_empty_is_none_not_zero(self):
        s = d2il.median_iqr([])
        self.assertEqual(s["n"], 0)
        self.assertIsNone(s["median"])
        self.assertIsNone(s["iqr"])

    def test_single_value(self):
        s = d2il.median_iqr([7])
        self.assertEqual(s["median"], 7)
        self.assertEqual(s["iqr"], 0)


class PairedDifferenceTest(unittest.TestCase):
    def test_pairs_by_round_and_skips_rejected(self):
        rounds = [make_round(0, 200, 1.0),
                  make_round(1, 300, 1.5),
                  make_round(2, 999, 9.0, rejected=True)]
        diffs = d2il.paired_difference(rounds, "a", "control",
                                       "file_moved_bytes")
        self.assertEqual([d["diff"] for d in diffs], [200, 300])
        self.assertEqual([d["round"] for d in diffs], [0, 1])

    def test_missing_arm_is_skipped(self):
        rounds = [make_round(0, 200, 1.0, b_file_moved=None)]
        diffs = d2il.paired_difference(rounds, "b", "a", "file_moved_bytes")
        self.assertEqual(diffs, [])


class StratifyTest(unittest.TestCase):
    def test_three_strata_and_order_kept(self):
        rounds = [make_round(0, 1, 1.0), make_round(1, 1, 5.0),
                  make_round(2, 1, 15.0), make_round(3, 1, 2.0),
                  make_round(4, 1, None)]
        buckets = d2il.stratify(rounds)
        self.assertEqual([r["round"] for r in buckets["<2"]], [0])
        self.assertEqual([r["round"] for r in buckets["2-10"]], [1, 3])
        self.assertEqual([r["round"] for r in buckets[">10"]], [2])
        self.assertEqual([r["round"] for r in buckets["missing"]], [4])

    def test_edges_are_half_open(self):
        rounds = [make_round(0, 1, 2.0), make_round(1, 1, 10.0)]
        buckets = d2il.stratify(rounds)
        # 2.0 belongs to "2-10", 10.0 to ">10" (lo <= psi < hi)
        self.assertEqual([r["round"] for r in buckets["2-10"]], [0])
        self.assertEqual([r["round"] for r in buckets[">10"]], [1])


class OlsPsiAdjustedTest(unittest.TestCase):
    def test_perfect_linear_fit(self):
        # y = 100 + 10x exactly.
        pairs = [(x, 100 + 10 * x) for x in (0.0, 5.0, 10.0)]
        out = d2il.ols_psi_adjusted(pairs)
        self.assertEqual(out["n"], 3)
        self.assertAlmostEqual(out["intercept"], 100.0, places=6)
        self.assertAlmostEqual(out["slope"], 10.0, places=6)

    def test_noisy_fit_is_finite_and_reasonable(self):
        pairs = [(0.0, 100.0), (5.0, 160.0), (10.0, 190.0), (20.0, 310.0)]
        out = d2il.ols_psi_adjusted(pairs)
        self.assertEqual(out["n"], 4)
        self.assertTrue(9.0 < out["slope"] < 11.0)

    def test_insufficient_n(self):
        out = d2il.ols_psi_adjusted([(1.0, 2.0), (2.0, 3.0)])
        self.assertIsNone(out["intercept"])
        self.assertIn("not estimable", out["note"])

    def test_zero_variance(self):
        out = d2il.ols_psi_adjusted([(5.0, 1.0), (5.0, 2.0), (5.0, 3.0)])
        self.assertIsNone(out["slope"])
        self.assertIn("not estimable", out["note"])


class RejectionRulesTest(unittest.TestCase):
    def test_r1_runner_exit(self):
        rounds = [make_round(0, 1, 1.0)]
        rounds[0]["arms"]["a"]["runner"]["exit"] = 1
        n = d2il.apply_rejection_rules(rounds, {"a": [], "b": []}, False)
        self.assertEqual(n, 1)
        self.assertTrue(any(r.startswith("R1") for r in
                            rounds[0]["rejection_reasons"]))

    def test_r2_machinery_failure(self):
        rounds = [make_round(0, 1, 1.0)]
        rounds[0]["arms"]["a"]["runner"]["status"] = "no_scope"
        n = d2il.apply_rejection_rules(rounds, {}, False)
        self.assertEqual(n, 1)
        self.assertTrue(any(r.startswith("R2") for r in
                            rounds[0]["rejection_reasons"]))

    def test_r2_stop_error_is_reclaim_write_failure(self):
        rounds = [make_round(0, 1, 1.0)]
        rounds[0]["arms"]["a"]["runner"]["stop"] = "error"
        n = d2il.apply_rejection_rules(rounds, {}, False)
        self.assertEqual(n, 1)
        self.assertIn("R2:stop_error", rounds[0]["rejection_reasons"])

    def test_eagain_error_code_is_kept_as_data(self):
        rounds = [make_round(0, 1, 1.0)]
        rounds[0]["arms"]["a"]["runner"]["error_code"] = "11"
        rounds[0]["arms"]["a"]["runner"]["stop"] = "no_cold_pages"
        n = d2il.apply_rejection_rules(rounds, {}, False)
        self.assertEqual(n, 0)

    def test_other_errno_is_rejected(self):
        rounds = [make_round(0, 1, 1.0)]
        rounds[0]["arms"]["a"]["runner"]["error_code"] = "22"
        n = d2il.apply_rejection_rules(rounds, {}, False)
        self.assertEqual(n, 1)
        self.assertIn("R2:error_code_22", rounds[0]["rejection_reasons"])

    def test_legitimate_early_stops_are_kept(self):
        # ok/partial/stopped with no_cold_pages|stall_rising are honest
        # kernel answers (data), not measurement defects.
        for status, stop in (("ok", "none"), ("partial", "no_cold_pages"),
                            ("stopped", "stall_rising")):
            rounds = [make_round(0, 1, 1.0)]
            rounds[0]["arms"]["a"]["runner"].update({"status": status,
                                                     "stop": stop})
            n = d2il.apply_rejection_rules(rounds, {}, False)
            self.assertEqual(n, 0, (status, stop))

    def test_r3_unreadable_stats(self):
        rounds = [make_round(0, 1, 1.0)]
        rounds[0]["arms"]["a"]["stats_readable"] = False
        n = d2il.apply_rejection_rules(rounds, {}, False)
        self.assertEqual(n, 1)
        self.assertTrue(any(r.startswith("R3") for r in
                            rounds[0]["rejection_reasons"]))

    def test_r4_heartbeat_gap(self):
        rounds = [make_round(0, 1, 1.0)]
        rounds[0]["window_ms"] = {"start": 0, "end": 10_000}
        # A 14.2 s gap overlapping the round window (500..14800).
        n = d2il.apply_rejection_rules(
            rounds, {"a": [(500, 14_700)], "b": []}, False)
        self.assertEqual(n, 1)
        self.assertTrue(any(r.startswith("R4") for r in
                            rounds[0]["rejection_reasons"]))

    def test_r4_gap_outside_round_window_is_kept(self):
        rounds = [make_round(0, 1, 1.0)]
        rounds[0]["window_ms"] = {"start": 100_000, "end": 110_000}
        n = d2il.apply_rejection_rules(
            rounds, {"a": [(500, 14_700)], "b": []}, False)
        self.assertEqual(n, 0)
        self.assertFalse(rounds[0]["rejected"])

    def test_r4_limit_is_ambient_aware(self):
        # 10 s + 2 s per PSI point: PSI 0 -> D2's original 10 s,
        # PSI 30% -> 70 s, PSI 50% -> 110 s.
        self.assertEqual(d2il.r4_gap_limit_ms(0.0), 10_000)
        self.assertEqual(d2il.r4_gap_limit_ms(30.0), 70_000)
        self.assertEqual(d2il.r4_gap_limit_ms(50.0), 110_000)
        self.assertEqual(d2il.r4_gap_limit_ms(None), 10_000)

    def test_r4_gap_within_ambient_limit_is_kept(self):
        # A 60 s stall at ambient PSI 40% (limit 90 s) is expected scheduler
        # starvation on a never-idle machine: the round stays valid.
        rounds = [make_round(0, 1, 40.0)]
        rounds[0]["window_ms"] = {"start": 0, "end": 100_000}
        n = d2il.apply_rejection_rules(
            rounds, {"a": [(10_000, 70_000)]}, False)
        self.assertEqual(n, 0)
        # Same stall at PSI 10% (limit 30 s) is beyond expected starvation.
        rounds2 = [make_round(0, 1, 10.0)]
        rounds2[0]["window_ms"] = {"start": 0, "end": 100_000}
        n2 = d2il.apply_rejection_rules(
            rounds2, {"a": [(10_000, 70_000)]}, False)
        self.assertEqual(n2, 1)

    def test_r4_only_rejects_overlapping_rounds(self):
        rounds = [make_round(0, 1, 1.0), make_round(1, 1, 1.0)]
        rounds[0]["window_ms"] = {"start": 0, "end": 10_000}
        rounds[1]["window_ms"] = {"start": 50_000, "end": 60_000}
        n = d2il.apply_rejection_rules(
            rounds, {"control": [(9_000, 30_000)]}, False)
        self.assertEqual(n, 1)
        self.assertTrue(rounds[0]["rejected"])
        self.assertFalse(rounds[1]["rejected"])

    def test_r4_small_gaps_never_reject(self):
        # Gaps at or below the recorded candidate floor (2 s) never appear.
        rounds = [make_round(0, 1, 0.0)]
        rounds[0]["window_ms"] = {"start": 0, "end": 100_000}
        n = d2il.apply_rejection_rules(
            rounds, {"a": [(10_000, 11_900)]}, False)
        self.assertEqual(n, 0)

    def test_r5_oom_rejects_level(self):
        rounds = [make_round(0, 1, 1.0), make_round(1, 1, 1.0)]
        n = d2il.apply_rejection_rules(rounds, {}, True)
        self.assertEqual(n, 2)
        self.assertTrue(all(any(r.startswith("R5") for r in
                                rnd["rejection_reasons"])
                            for rnd in rounds))

    def test_clean_round_passes(self):
        rounds = [make_round(0, 1, 1.0)]
        rounds[0]["window_ms"] = {"start": 0, "end": 10_000}
        n = d2il.apply_rejection_rules(rounds, {"a": [], "b": []}, False)
        self.assertEqual(n, 0)
        self.assertFalse(rounds[0]["rejected"])


class SummarizeLevelTest(unittest.TestCase):
    FIXTURE_ROUNDS = [
        make_round(0, 200, 1.0, control_file_moved=10),
        make_round(1, 260, 3.0, control_file_moved=-20),
        make_round(2, 240, 5.0, control_file_moved=30),
        make_round(3, 400, 12.0, control_file_moved=0),
        make_round(4, 220, 1.5, control_file_moved=5),
        make_round(5, 235, 2.0, control_file_moved=0, rejected=True),
    ]

    def test_summary_shape_and_counts(self):
        summary = d2il.summarize_level("low", self.FIXTURE_ROUNDS)
        self.assertEqual(summary["level"], "low")
        self.assertEqual(summary["n_rounds_total"], 6)
        self.assertEqual(summary["n_rounds_rejected"], 1)
        self.assertIn("R2:status_no_scope", summary["rejection_reasons_seen"])

    def test_paired_median_uses_clean_rounds_only(self):
        summary = d2il.summarize_level("low", self.FIXTURE_ROUNDS)
        comp = summary["comparisons"]["a_vs_control"]
        diffs = [d["diff"] for d in comp["file_moved_bytes"]["per_round"]]
        self.assertEqual(len(diffs), 5)
        # diffs: 190, 280, 210, 400, 215 -> sorted median 215
        self.assertEqual(comp["file_moved_bytes"]["median_iqr"]["median"],
                         215)

    def test_strata_split(self):
        summary = d2il.summarize_level("low", self.FIXTURE_ROUNDS)
        strata = summary["psi_strata"]
        self.assertEqual(strata["<2"]["n_rounds"], 2)
        self.assertEqual(strata["2-10"]["n_rounds"], 3)
        self.assertEqual(strata[">10"]["n_rounds"], 1)
        self.assertIn("underpowered", strata[">10"]["note"])

    def test_psi_adjustment_present(self):
        summary = d2il.summarize_level("low", self.FIXTURE_ROUNDS)
        adj = summary["comparisons"]["a_vs_control"][
            "psi_adjusted_file_moved"]
        self.assertEqual(adj["n"], 5)
        self.assertIsNotNone(adj["slope"])


class HeartbeatGapWindowsTest(unittest.TestCase):
    FIXTURE = """{\"t_mono_ms\": 1000, \"phase\": \"steady\"}
{\"t_mono_ms\": 2000, \"phase\": \"steady\"}
{\"t_mono_ms\": 16200, \"phase\": \"steady\"}
{\"t_mono_ms\": 17000, \"phase\": \"steady\"}
"""

    def _fixture(self, tmp):
        path = os.path.join(tmp, "load.jsonl")
        with open(path, "w") as fh:
            fh.write(self.FIXTURE)
        return path

    def test_offset_converts_relative_to_absolute(self):
        # loadgen stamps are relative to its own start; a 14.2 s gap sits at
        # [2000, 16200] relative -> [12000, 26000] absolute with offset 10s.
        with tempfile.TemporaryDirectory() as tmp:
            path = self._fixture(tmp)
            windows = d2il.heartbeat_gap_windows(path, start_offset_ms=10_000)
        self.assertEqual(windows, [(12_000, 26_200)])

    def test_small_gaps_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._fixture(tmp)
            windows = d2il.heartbeat_gap_windows(
                path, start_offset_ms=10_000, max_gap_ms=20_000)
        self.assertEqual(windows, [])

    def test_candidate_floor_is_2s(self):
        # Default candidate collection records every gap > 2 s; the per-round
        # ambient-aware limit decides rejection later.
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "load.jsonl")
            with open(path, "w") as fh:
                fh.write('{"t_mono_ms": 0}\n{"t_mono_ms": 2100}\n'
                         '{"t_mono_ms": 4200}\n')
            windows = d2il.heartbeat_gap_windows(path, start_offset_ms=0)
        self.assertEqual(len(windows), 2)

    def test_missing_file_is_empty(self):
        self.assertEqual(d2il.heartbeat_gap_windows(
            "/nonexistent/load.jsonl", 0), [])


class AnalyzeLatprobeTest(unittest.TestCase):
    FIXTURE = """{\"t_mono_ms\": 5000, \"n\": 100, \"p50_us\": 1000, \"p99_us\": 2000, \"max_us\": 3000}
{\"t_mono_ms\": 10000, \"n\": 100, \"p50_us\": 1100, \"p99_us\": 2200, \"max_us\": 3300}
{\"t_mono_ms\": 15000, \"n\": 100, \"p50_us\": 1300, \"p99_us\": 9000, \"max_us\": 12000}
{\"t_mono_ms\": 90000, \"n\": 100, \"p50_us\": 9999, \"p99_us\": 99999, \"max_us\": 999999}
"""

    def test_per_round_windows_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "lat.jsonl")
            with open(path, "w") as fh:
                fh.write(self.FIXTURE)
            rounds = [
                {"round": 0, "window_ms": {"start": 6000, "end": 20000}},
                {"round": 1, "window_ms": {"start": 60000, "end": 70000}},
            ]
            out = d2il.analyze_latprobe(path, rounds)
        self.assertEqual(out[0]["n_windows"], 3)
        self.assertEqual(out[0]["p50_us_median"], 1100)
        self.assertEqual(out[0]["p99_us_median"], 2200)
        self.assertEqual(out[0]["p99_us_max"], 9000)
        # Round 1 has no probe window in [60s..70s]: empty, explicitly None.
        self.assertEqual(out[1]["n_windows"], 0)
        self.assertIsNone(out[1]["p50_us_median"])

    def test_missing_file_yields_empty_list(self):
        self.assertEqual(d2il.analyze_latprobe("/nonexistent/lat.jsonl", []), [])


class SchemaSelfCheckTest(unittest.TestCase):
    """The fixtures must mirror the orchestrator's documented schemas."""

    def test_pre_registered_rules_are_stable(self):
        self.assertEqual(len(d2il.REJECTION_RULES), 5)
        self.assertTrue(all(r.startswith(("R1", "R2", "R3", "R4", "R5"))
                            for r in d2il.REJECTION_RULES))

    def test_pressure_levels_defined(self):
        for level in ("low", "medium", "high"):
            mib, interval = d2il.PRESSURE_LEVELS[level]
            self.assertGreater(mib, 0)
            self.assertGreater(interval, 0)

    def test_fixture_json_roundtrip(self):
        # A fixture round must survive JSON round-trip unchanged in shape.
        rnd = make_round(0, 200, 1.0)
        clone = json.loads(json.dumps(rnd))
        self.assertEqual(clone["arms"]["a"]["file_moved_bytes"],
                         rnd["arms"]["a"]["file_moved_bytes"])


if __name__ == "__main__":
    unittest.main()
