"""R8 calibration analysis functions (Agent C): fixtures only, no system
access, no real cgroup, no runner execution. The live orchestrator is
exercised separately on a real machine; these tests pin the DECISION
functions so a screening or pairing verdict can never be a parser bug."""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import r8_calibration as r8  # noqa: E402

# Re-exported analysis helpers (owner: r7_experiment, import-only).
paired_stats = r8.r7.paired_stats
median_mad = r8.r7.median_mad

MIB = r8.MIB


def make_runner_rec(stop="low_yield", requested="134217728",
                    accepted="29360128", eagain_delta=None, exit_code=0,
                    status="ok", caps="file_only"):
    rec = {"status": status, "caps": caps, "stop": stop,
           "requested": requested, "accepted": accepted,
           "error_code": "0"}
    if eagain_delta is not None:
        rec["eagain_observed_delta_bytes"] = str(eagain_delta)
    return rec


def make_round(arm_values, stop="low_yield", runner_rec=None, valid=None,
               oom=0, gap_ms=0, extra_metrics=None):
    """arm_values: {arm: settled_30s_value_or_None}; one shared runner rec
    shape per arm (stop), enough for the decision functions."""
    arms = {}
    for arm, settled in arm_values.items():
        rec = dict(runner_rec) if runner_rec else make_runner_rec(stop=stop)
        metrics = {
            "requested": 134217728 if rec else None,
            "accepted": 29360128,
            "error_code": 0, "stop": rec.get("stop"),
            "eagain_state": r8._STOP_TO_STATE.get(rec.get("stop")),
            "eagain_observed_delta_bytes": (
                int(rec["eagain_observed_delta_bytes"])
                if "eagain_observed_delta_bytes" in rec else None),
            "target_delta": settled, "peak": settled,
            "settled_30s": settled, "settled_60s": None,
            "settled_300s": None, "file_delta": settled, "anon_delta": 0,
            "memavailable_kib_start": 1000000,
            "memavailable_kib_end": 1000000, "psi_global_mean": 3.0,
            "psi_local_delta": 10, "refault_delta": 0,
            "zram_delta": {"orig_kib": 0, "compr_kib": 0},
            "swap_rate_pages_per_s": 0.0,
            "latency_p50_us": 90, "latency_p99_us": 200,
        }
        if extra_metrics:
            metrics.update(extra_metrics)
        arms[arm] = {"runner": rec, "metrics": metrics,
                     "oom_kill_events": oom, "heartbeat_gap_ms": gap_ms}
    rnd = {"arms": arms}
    if valid is not None:
        rnd["valid"] = valid
        return rnd
    v, reasons = r8.round_validity(rnd)
    rnd["valid"] = v
    rnd["invalid_reasons"] = reasons
    return rnd


class TestRunnerRecordExtension(unittest.TestCase):
    """The R8 runner contract: eagain_observed_delta_bytes (-1 = cannot
    verify) and the three-state stop names, adapted WITHOUT touching
    d2il's parser."""

    def test_three_states_classified(self):
        for stop, state in (("eagain_ask_unmet", "ask_unmet"),
                            ("eagain_partial_reclaimed",
                             "partial_reclaimed"),
                            ("eagain_unverifiable", "unverifiable"),
                            ("measurement_unavailable",
                             "measurement_unavailable")):
            rec = r8.extend_runner_record(make_runner_rec(stop=stop))
            self.assertEqual(rec["eagain_state"], state)

    def test_observed_delta_typed(self):
        rec = r8.extend_runner_record(
            make_runner_rec(stop="eagain_partial_reclaimed",
                            eagain_delta=2097152))
        self.assertEqual(rec["eagain_observed_delta_bytes_typed"], 2097152)
        # -1 is a real answer (unverifiable), never folded into 0.
        rec = r8.extend_runner_record(
            make_runner_rec(stop="eagain_unverifiable", eagain_delta=-1))
        self.assertEqual(rec["eagain_observed_delta_bytes_typed"], -1)
        self.assertEqual(rec["eagain_state"], "unverifiable")

    def test_field_absent_is_none_not_zero(self):
        rec = r8.extend_runner_record(make_runner_rec())
        self.assertIsNone(rec["eagain_observed_delta_bytes_typed"])
        self.assertIsNone(rec["eagain_state"])

    def test_input_not_mutated(self):
        rec = make_runner_rec(stop="eagain_ask_unmet", eagain_delta=0)
        before = dict(rec)
        r8.extend_runner_record(rec)
        self.assertEqual(rec, before)

    def test_requested_accepted_typed(self):
        rec = r8.extend_runner_record(make_runner_rec(
            requested="134217728", accepted="29360128"))
        self.assertEqual(rec["requested_n"], 128 * MIB)
        self.assertEqual(rec["accepted_n"], 28 * MIB)


class TestEagainDistribution(unittest.TestCase):
    def test_counts_over_valid_rounds(self):
        rounds = []
        for stop in ("eagain_ask_unmet", "eagain_partial_reclaimed",
                     "eagain_partial_reclaimed", "global_psi_absolute"):
            r = make_round({"a": 4 * MIB},
                           runner_rec=make_runner_rec(
                               stop=stop,
                               eagain_delta=(4 * MIB if
                                             stop == "eagain_partial_reclaimed"
                                             else -1)))
            r["valid"] = True
            rounds.append(r)
        dist = r8.eagain_distribution(rounds, "a")
        self.assertEqual(dist["n_valid"], 4)
        self.assertEqual(dist["states"]["ask_unmet"], 1)
        self.assertEqual(dist["states"]["partial_reclaimed"], 2)
        self.assertEqual(dist["states"]["other"], 1)
        self.assertIn(-1, dist["observed_deltas"])
        self.assertIn(4 * MIB, dist["observed_deltas"])

    def test_invalid_rounds_excluded(self):
        r = make_round({"a": 0}, runner_rec=make_runner_rec(
            stop="eagain_ask_unmet"))
        r["valid"] = False
        dist = r8.eagain_distribution([r], "a")
        self.assertEqual(dist["n_valid"], 0)
        self.assertEqual(dist["states"]["ask_unmet"], 0)


class TestRoundValidity(unittest.TestCase):
    def test_clean_round_valid(self):
        rnd = make_round({"r7_baseline": 4 * MIB, "control": 0})
        self.assertTrue(rnd["valid"])
        self.assertEqual(rnd["invalid_reasons"], [])

    def test_machinery_status_invalid(self):
        rnd = make_round({"a": 0}, runner_rec=make_runner_rec(status="no_scope"))
        v, reasons = r8.round_validity(rnd)
        self.assertFalse(v)
        self.assertTrue(any("machinery_status" in r for r in reasons))

    def test_oom_invalid(self):
        rnd = make_round({"a": 0}, oom=1)
        v, _ = r8.round_validity(rnd)
        self.assertFalse(v)

    def test_heartbeat_gap_ambient_aware(self):
        # r7's preregistered R4: limit = 10 s + 2 s per ambient PSI point.
        # At 3% PSI the limit is 16 s; a 3.5 s reclaim-induced stall of the
        # loadgen (which lives inside the reclaimed cgroup) is WITHIN it.
        rnd = make_round({"a": 0}, gap_ms=3500)
        v, _ = r8.round_validity(rnd)
        self.assertTrue(v)
        # A 60 s stall is beyond any plausible ambient allowance.
        rnd = make_round({"a": 0}, gap_ms=60000)
        v, reasons = r8.round_validity(rnd)
        self.assertFalse(v)
        self.assertTrue(any("heartbeat_gap" in r for r in reasons))


class TestScreenArms(unittest.TestCase):
    def _matrix(self):
        control = [make_round({"control": v}) for v in (0, 0, 0)]
        strong = [make_round({"guard_dyn": v}) for v in
                  (40 * MIB, 38 * MIB, 41 * MIB)]
        weak = [make_round({"probe32": v}) for v in (0, 1 * MIB, 0)]
        short = [make_round({"probe4": 30 * MIB}),
                 make_round({"probe4": 31 * MIB})]
        # Machinery elimination: every VALID round stopped on a machinery /
        # unmeasurable stop (a round that never ran at all is
        # no_valid_rounds -- a different diagnosis, caught by rule 1).
        dead = [make_round({"probe16": 0},
                           runner_rec=make_runner_rec(
                               stop="measurement_unavailable")),
                make_round({"probe16": 0},
                           runner_rec=make_runner_rec(
                               stop="measurement_unavailable")),
                make_round({"probe16": 0},
                           runner_rec=make_runner_rec(
                               stop="measurement_unavailable"))]
        return {"control": control, "guard_dyn": strong,
                "probe32": weak, "probe4": short,
                "probe16": dead,
                "r7_baseline": [make_round({"r7_baseline": v})
                                for v in (37 * MIB, 36 * MIB, 39 * MIB)]}

    def test_elimination_rules(self):
        out = r8.screen_arms(self._matrix(), min_valid=3)
        self.assertEqual(out["eliminated"]["probe32"],
                         "no_effect_beyond_control")
        self.assertTrue(out["eliminated"]["probe4"]
                        .startswith("insufficient_valid_rounds"))
        self.assertEqual(out["eliminated"]["probe16"], "machinery")
        self.assertNotIn("guard_dyn", out["eliminated"])
        self.assertNotIn("r7_baseline", out["eliminated"])

    def test_ranking_descending_by_median(self):
        out = r8.screen_arms(self._matrix(), min_valid=3)
        self.assertEqual(out["ranked"][0], "guard_dyn")
        self.assertIn("r7_baseline", out["ranked"])
        m_guard = out["stats"]["guard_dyn"]["settled_30s"]["median"]
        m_r7 = out["stats"]["r7_baseline"]["settled_30s"]["median"]
        self.assertGreater(m_guard, m_r7)

    def test_control_not_ranked_but_reported(self):
        out = r8.screen_arms(self._matrix(), min_valid=3)
        self.assertNotIn("control", out["ranked"])
        self.assertEqual(out["control_median_settled_30s"], 0)

    def test_no_valid_rounds_eliminated(self):
        rounds = [make_round({"probe8": 0})]
        rounds[0]["valid"] = False
        out = r8.screen_arms({"control": [make_round({"control": 0})],
                              "probe8": rounds}, min_valid=3)
        self.assertEqual(out["eliminated"]["probe8"], "no_valid_rounds")


class TestPairing(unittest.TestCase):
    def _rounds(self):
        rounds = []
        for i in range(8):
            rnd = make_round({"cand": (40 + i) * MIB,
                              "r7_baseline": (37 + i) * MIB})
            rnd["valid"] = True
            rounds.append(rnd)
        return rounds

    def test_paired_diffs_by_round(self):
        diffs = r8.paired_round_diffs(self._rounds(), "cand", "r7_baseline",
                                      "settled_30s")
        self.assertEqual(len(diffs), 8)
        self.assertTrue(all(d == 3 * MIB for d in diffs))
        stats = paired_stats(diffs)
        self.assertEqual(stats["median"], 3 * MIB)
        self.assertEqual(stats["mad"], 0)
        # 95% CI exists and brackets the mean for zero-variance diffs.
        self.assertEqual(stats["ci95"][0], stats["ci95"][1])
    def test_invalid_and_none_rounds_skipped(self):
        rounds = self._rounds()
        rounds[0]["valid"] = False
        rounds[1]["arms"]["cand"]["metrics"]["settled_30s"] = None
        diffs = r8.paired_round_diffs(rounds, "cand", "r7_baseline",
                                      "settled_30s")
        self.assertEqual(len(diffs), 6)

    def test_ci_and_mad_on_realistic_fixture(self):
        vals = [3 * MIB, 45 * MIB, 1 * MIB, 0, 60 * MIB, 12 * MIB,
                2 * MIB, 8 * MIB]
        rounds = []
        for i, v in enumerate(vals):
            rnd = make_round({"cand": v + 30 * MIB,
                              "r7_baseline": 30 * MIB})
            rnd["valid"] = True
            rounds.append(rnd)
        stats = paired_stats(r8.paired_round_diffs(
            rounds, "cand", "r7_baseline"))
        self.assertEqual(stats["n"], 8)
        # sorted diffs [0,1,2,3,8,12,45,60] MiB -> median averages 3 and 8.
        self.assertEqual(stats["median"], 5.5 * MIB)
        self.assertIsNotNone(stats["mad"])
        lo, hi = stats["ci95"]
        self.assertLess(lo, stats["mean"])
        self.assertGreater(hi, stats["mean"])


class TestCalibreCompleteness(unittest.TestCase):
    def test_full_record_has_no_missing(self):
        rnd = make_round({"a": 1 * MIB})
        rec = rnd["arms"]["a"]["metrics"]
        self.assertEqual(r8.calibre_missing(rec), [])

    def test_missing_keys_are_reported(self):
        rec = {"requested": 1}
        missing = r8.calibre_missing(rec)
        self.assertIn("settled_300s", missing)
        self.assertIn("eagain_state", missing)
        self.assertEqual(len(missing), len(r8.R8_CALIBRE_FIELDS) - 1)


class TestRunnerArgv(unittest.TestCase):
    def test_probe_zero_omits_eleventh_arg(self):
        argv = r8.runner_argv("/runner", "/cg", 32 * MIB, 0, 256 * MIB)
        self.assertEqual(len(argv), 11)
        self.assertEqual(argv[0:3], ["/runner", "/cg", "b"])
        self.assertEqual(argv[3:6], [str(256 * MIB), "0", str(32 * MIB)])
        self.assertEqual(argv[6], "8")            # max_batches

    def test_probe_bytes_appended(self):
        argv = r8.runner_argv("/runner", "/cg", 32 * MIB, 8 * MIB,
                              256 * MIB)
        self.assertEqual(len(argv), 12)
        self.assertEqual(argv[11], str(8 * MIB))

    def test_guard_dyn_arm_config(self):
        cfg = r8.ARM_CONFIGS["guard_dyn"]
        self.assertEqual(cfg["batch_min_bytes"], 8 * MIB)
        self.assertEqual(cfg["probe_bytes"], 8 * MIB)
        base = r8.ARM_CONFIGS["r7_baseline"]
        self.assertEqual(base["probe_bytes"], 0)
        self.assertEqual(base["batch_min_bytes"], 32 * MIB)


class TestSwapRateAndAnonRejection(unittest.TestCase):
    def test_swap_rate(self):
        self.assertEqual(
            r8.swap_rate_pages_per_s(10.0,
                                     {"pswpin_pages": 50,
                                      "pswpout_pages": 150}), 20.0)
        self.assertIsNone(r8.swap_rate_pages_per_s(0,
                                                   {"pswpin_pages": 1,
                                                    "pswpout_pages": 1}))
        self.assertIsNone(r8.swap_rate_pages_per_s(
            10.0, {"pswpin_pages": None, "pswpout_pages": 1}))

    def test_anon_rejection_intercepted(self):
        rnd = make_round({"cand": 0}, runner_rec=make_runner_rec(
            stop="eagain_partial_reclaimed",
            eagain_delta=2 * MIB))
        rnd["valid"] = True
        rnd["arms"]["cand"]["metrics"]["file_delta"] = 2 * MIB
        rnd["arms"]["cand"]["metrics"]["anon_delta"] = 0
        out = r8.anon_rejection_verdict([rnd], "cand")
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0]["guard_intercepted"])
        self.assertFalse(out[0]["anon_leak_beyond_noise"])

    def test_anon_leak_not_intercepted(self):
        rnd = make_round({"cand": 0}, runner_rec=make_runner_rec(
            stop="eagain_partial_reclaimed", eagain_delta=0))
        rnd["valid"] = True
        rnd["arms"]["cand"]["metrics"]["file_delta"] = 0
        rnd["arms"]["cand"]["metrics"]["anon_delta"] = 64 * MIB
        out = r8.anon_rejection_verdict([rnd], "cand")
        self.assertTrue(out[0]["anon_leak_beyond_noise"])
        self.assertFalse(out[0]["guard_intercepted"])

    def test_low_yield_stop_counts_as_interception(self):
        rnd = make_round({"cand": 0}, runner_rec=make_runner_rec(
            stop="low_yield"))
        rnd["valid"] = True
        rnd["arms"]["cand"]["metrics"]["file_delta"] = 6 * MIB
        rnd["arms"]["cand"]["metrics"]["anon_delta"] = 0
        out = r8.anon_rejection_verdict([rnd], "cand")
        self.assertTrue(out[0]["guard_intercepted"])


if __name__ == "__main__":
    unittest.main()
