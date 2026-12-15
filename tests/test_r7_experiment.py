# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for the R7 experiment framework (scripts/r7_experiment.py).

All tests run against fixed fixture data shaped exactly like the
orchestrator's round records; nothing here touches a real cgroup, /proc or
any system state. Importing the module is side-effect free (the orchestrator
body only runs under __main__).
"""
import importlib.util
import os
import unittest

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "scripts",
                      "r7_experiment.py")


def load_module():
    spec = importlib.util.spec_from_file_location("r7exp", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


r7 = load_module()


def make_arm(metrics, runner=None, stats_readable=True):
    return {"stats_readable": stats_readable, "runner": runner,
            "metrics": r7.build_metrics_record(**metrics)}


def make_round(index, control_metrics, arm_metrics=None, rejected=False,
               runner=None):
    """Fixture round record in the orchestrator's schema."""
    arms = {r7.ARM_CONTROL: make_arm(control_metrics)}
    if arm_metrics is not None or runner is not None:
        arms[r7.ARM_C] = make_arm(arm_metrics or {}, runner=runner)
    return {"experiment": "c", "level": None, "round": index,
            "order": [r7.ARM_CONTROL, r7.ARM_C], "arms": arms,
            "rejected": rejected, "rejection_reasons":
                ["R1:runner_exit"] if rejected else []}


def flat_for_d2(round_record):
    """Adapter: d2il.paired_difference reads outcomes at arm-record top
    level; r7 nests them under 'metrics'. Copy the calibre fields up so the
    D2 methodology functions run on r7 rounds unchanged."""
    out = dict(round_record)
    out["arms"] = {arm: {**rec, **rec["metrics"]}
                   for arm, rec in round_record["arms"].items()}
    return out


class MedianMadTest(unittest.TestCase):
    def test_median_mad_basic(self):
        s = r7.median_mad([1, 2, 3, 4, 100])
        self.assertEqual(s["n"], 5)
        self.assertEqual(s["median"], 3)
        self.assertEqual(s["mad"], 1)  # |devs| = 2,1,0,1,97 -> median 1

    def test_empty_is_none_not_zero(self):
        s = r7.median_mad([])
        self.assertEqual(s["n"], 0)
        self.assertIsNone(s["median"])
        self.assertIsNone(s["mad"])

    def test_single_value_mad_zero(self):
        s = r7.median_mad([7])
        self.assertEqual(s["median"], 7)
        self.assertEqual(s["mad"], 0)


class PercentileTest(unittest.TestCase):
    def test_p50_median_even(self):
        self.assertEqual(r7.percentile([1, 2, 3, 4], 50), 2.5)

    def test_p95_interpolates(self):
        vals = list(range(1, 101))  # 1..100
        self.assertAlmostEqual(r7.percentile(vals, 95), 95.05)

    def test_empty_none(self):
        self.assertIsNone(r7.percentile([], 95))


class PairedStatsTest(unittest.TestCase):
    def test_known_values(self):
        diffs = [10, 12, 14, 16, 18]
        s = r7.paired_stats(diffs)
        self.assertEqual(s["n"], 5)
        self.assertEqual(s["median"], 14)
        self.assertEqual(s["p50"], 14)
        self.assertLess(s["ci95"][0], s["mean"])
        self.assertGreater(s["ci95"][1], s["mean"])

    def test_empty(self):
        s = r7.paired_stats([])
        self.assertEqual(s["n"], 0)
        self.assertIsNone(s["median"])
        self.assertEqual(s["ci95"], [None, None])

    def test_ci_note_declares_limitation(self):
        s = r7.paired_stats([1.0, 2.0])
        self.assertIn("normal-approximation", s["note"])


class EffectivenessTest(unittest.TestCase):
    def noise(self, n=10, spread=1):
        # MiB-scale no-op drift (same unit as the effect diffs)
        return [v * r7.MIB for v in
                [0.0, spread, -spread, 0.0, spread, -spread, 0.0, spread,
                 -spread, 0.0]][:n]

    def test_clear_improvement_beyond_noise(self):
        # control wobbles +-1 MiB; the arm improves ~50 MiB in every pair
        verdict = r7.effectiveness([50.0 * r7.MIB] * 10, self.noise())
        self.assertTrue(verdict["effective"])
        self.assertEqual(verdict["verdict"], "effective")

    def test_noise_level_change_is_not_effective(self):
        # arm "improvement" is the same size as the noise itself
        verdict = r7.effectiveness([1.0 * r7.MIB] * 10, self.noise())
        self.assertIsNotNone(verdict)
        self.assertFalse(verdict["effective"])

    def test_inconsistent_sign_is_not_reproducible(self):
        # big median improvement, but only 5/10 pairs beyond noise
        diffs = [50.0 * r7.MIB, -50.0 * r7.MIB] * 5
        verdict = r7.effectiveness(diffs, self.noise())
        self.assertFalse(verdict["effective"])

    def test_insufficient_pairs_never_fabricates(self):
        verdict = r7.effectiveness([10.0] * 3, self.noise())
        self.assertIsNone(verdict["effective"])
        self.assertEqual(verdict["verdict"], "insufficient")


class NextBatchTest(unittest.TestCase):
    MIN, MAX = 1 * r7.MIB, 32 * r7.MIB

    def test_grow_on_high_acceptance(self):
        self.assertEqual(r7.next_batch_after_accept(8 * r7.MIB, 8 * r7.MIB,
                                                    8 * r7.MIB, self.MIN,
                                                    self.MAX),
                         16 * r7.MIB)

    def test_hold_in_middle_band(self):
        self.assertEqual(r7.next_batch_after_accept(8 * r7.MIB, 4 * r7.MIB,
                                                    8 * r7.MIB, self.MIN,
                                                    self.MAX),
                         8 * r7.MIB)

    def test_halve_on_low_acceptance(self):
        self.assertEqual(r7.next_batch_after_accept(8 * r7.MIB, 2 * r7.MIB,
                                                    8 * r7.MIB, self.MIN,
                                                    self.MAX),
                         4 * r7.MIB)

    def test_zero_accepted_requests_counts_as_zero_ratio(self):
        self.assertEqual(r7.next_batch_after_accept(8 * r7.MIB, 0, 0, self.MIN,
                                                    self.MAX),
                         4 * r7.MIB)

    def test_clamped_to_bounds(self):
        self.assertEqual(r7.next_batch_after_accept(32 * r7.MIB, 32 * r7.MIB,
                                                    32 * r7.MIB, self.MIN,
                                                    self.MAX),
                         32 * r7.MIB)
        self.assertEqual(r7.next_batch_after_accept(2 * r7.MIB, 0, 2 * r7.MIB,
                                                    self.MIN, self.MAX),
                         self.MIN)

    def test_boundary_80_percent_grows(self):
        self.assertEqual(r7.next_batch_after_accept(8 * r7.MIB, 8 * r7.MIB,
                                                    10 * r7.MIB, self.MIN,
                                                    self.MAX),
                         16 * r7.MIB)


class MetricsRecordTest(unittest.TestCase):
    def test_all_calibre_fields_present(self):
        rec = r7.build_metrics_record()
        for field in r7.METRIC_FIELDS:
            self.assertIn(field, rec)
            self.assertIsNone(rec[field])  # missing = None, never 0

    def test_populated_fields_keep_values(self):
        rec = r7.build_metrics_record(requested=100, accepted=40,
                                      target_delta=2048)
        self.assertEqual(rec["requested"], 100)
        self.assertEqual(rec["accepted"], 40)
        self.assertEqual(rec["target_delta"], 2048)
        for field in r7.METRIC_FIELDS:
            self.assertIn(field, rec)

    def test_extra_keys_cannot_impersonate_calibre_fields(self):
        rec = r7.build_metrics_record(file_delta=5, requested=10)
        self.assertEqual(rec["extra"]["file_delta"], 5)
        self.assertNotIn("file_delta", rec)  # not a calibre field


class AggregateCBatchesTest(unittest.TestCase):
    def test_sums_request_and_accept(self):
        batches = [{"requested": 100, "accepted": 90, "exit": 0,
                    "status": "ok", "stop": "none", "error_code": 0},
                   {"requested": 200, "accepted": 50, "exit": 0,
                    "status": "ok", "stop": "none", "error_code": 0}]
        agg = r7.aggregate_c_batches(batches)
        self.assertEqual(agg["requested"], 300)
        self.assertEqual(agg["accepted"], 140)
        self.assertEqual(agg["n_batches"], 2)

    def test_machinery_failure_surfaces(self):
        batches = [{"requested": 0, "accepted": 0, "exit": 0,
                    "status": "ok", "stop": "none", "error_code": 0},
                   {"requested": 0, "accepted": 0, "exit": 0,
                    "status": "bad_request", "stop": "none",
                    "error_code": 0}]
        agg = r7.aggregate_c_batches(batches)
        self.assertEqual(agg["status"], "bad_request")

    def test_nonzero_exit_surfaces(self):
        batches = [{"requested": 0, "accepted": 0, "exit": 1,
                    "status": "ok", "stop": "none", "error_code": 0}]
        agg = r7.aggregate_c_batches(batches)
        self.assertEqual(agg["exit"], 1)

    def test_empty_gives_none(self):
        self.assertIsNone(r7.aggregate_c_batches([]))


class NoiseFloorTest(unittest.TestCase):
    def test_consecutive_window_diffs_skip_rejected(self):
        rounds = [
            make_round(0, {"target_delta": 100}),
            make_round(1, {"target_delta": 130}),          # +30
            make_round(2, {"target_delta": 999}, rejected=True),
            make_round(3, {"target_delta": 120}),          # 130 -> 120 = -10
        ]
        diffs = r7.consecutive_noise_diffs(rounds, r7.ARM_CONTROL,
                                           "target_delta")
        self.assertEqual(diffs, [30, -10])

    def test_missing_window_breaks_the_pair_chain(self):
        # Conservative and honest: a missing measurement gaps the series, no
        # difference is ever fabricated across it.
        rounds = [
            make_round(0, {"target_delta": 100}),
            make_round(1, {}),                              # missing -> None
            make_round(2, {"target_delta": 120}),
        ]
        diffs = r7.consecutive_noise_diffs(rounds, r7.ARM_CONTROL,
                                           "target_delta")
        self.assertEqual(diffs, [])


class RunnerArgvContractTest(unittest.TestCase):
    def test_b_fixed_uses_runner_b_contract(self):
        argv = r7.runner_argv_b_fixed("/tmp/runner", "/tmp/cg", 256 * r7.MIB)
        self.assertEqual(argv[0], "/tmp/runner")
        self.assertEqual(argv[1], "/tmp/cg")
        self.assertEqual(argv[2], "b")
        self.assertEqual(int(argv[3]), 256 * r7.MIB)      # budget
        self.assertEqual(int(argv[4]), int(argv[5]))       # fixed batch
        self.assertEqual(int(argv[4]), 32 * r7.MIB)
        # ten runner args total after the binary (argv contract unchanged)
        self.assertEqual(len(argv), 11)

    def test_c_batch_keeps_guards_identical_to_b(self):
        argv_b = r7.runner_argv_b_fixed("/tmp/runner", "/tmp/cg", 8 * r7.MIB)
        argv_c = r7.runner_argv_batch("/tmp/runner", "/tmp/cg", 8 * r7.MIB)
        self.assertEqual(argv_c[2], "b")
        self.assertEqual(argv_c[6], "1")                   # max_batches=1
        self.assertEqual(argv_c[7], argv_b[7])             # psi_stop
        self.assertEqual(argv_c[8], argv_b[8])             # psi_rise
        self.assertEqual(argv_c[9], argv_b[9])             # refault pages
        self.assertEqual(argv_c[10], argv_b[10])           # min_yield


class RoundShapeIntegrationTest(unittest.TestCase):
    """The r7 round shape must satisfy the D2 rejection-rule engine and the
    D2 paired-difference function unchanged (methodology reuse)."""

    def test_rejection_rules_apply_to_r7_rounds(self):
        rounds = [
            make_round(0, {"target_delta": 0},
                       runner={"status": "ok", "exit": 0, "stop": "none",
                               "error_code": 0, "caps": "ok"}),
            make_round(1, {"target_delta": 0},
                       runner={"status": "no_scope", "exit": 0,
                               "stop": "none", "error_code": 0,
                               "caps": "ok"}),
        ]
        rejected = r7.d2il.apply_rejection_rules(rounds, {}, False)
        self.assertEqual(rejected, 1)
        self.assertTrue(rounds[1]["rejected"])
        self.assertIn("R2:status_no_scope", rounds[1]["rejection_reasons"])

    def test_d2_paired_difference_reads_flat_adapter(self):
        rounds = [
            flat_for_d2(make_round(0, {"accepted": 0}, {"accepted": 100})),
            flat_for_d2(make_round(1, {"accepted": 0}, {"accepted": 60})),
        ]
        diffs = r7.d2il.paired_difference(rounds, r7.ARM_C, r7.ARM_CONTROL,
                                          "accepted")
        self.assertEqual([d["diff"] for d in diffs], [100, 60])


if __name__ == "__main__":
    unittest.main()
