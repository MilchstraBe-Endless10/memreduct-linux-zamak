"""R10-E Agent 5: deterministic-logic tests for the planner A/B harness."""
import importlib.util
import os
import unittest


def load():
    spec = importlib.util.spec_from_file_location(
        "r10eab", os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "scripts", "r10e_planner_ab.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _rec(worth="true", strategy="file_first_scoped", budget="256",
         accept="200", refault="10", ntargets="1", targets=None):
    return {"worth_cleaning": worth, "strategy": strategy,
            "round_budget_bytes": budget, "predicted_accept_bytes": accept,
            "predicted_refault_pages": refault, "targets_count": ntargets,
            "targets": targets if targets is not None else [
                {"name": "a", "bytes": 200, "psi_centi": 50}],
            "exclusions": []}


class ParserTest(unittest.TestCase):
    def test_parses_head_kv_target(self):
        m = load()
        text = ("scenario=sc1|arm=base\n"
                "  worth_cleaning=true\n"
                "  round_budget_bytes=268435456\n"
                "  target|chromium|183500800|50\n"
                "scenario=sc1|arm=zero_budget\n"
                "  worth_cleaning=false\n"
                "  targets_count=0\n")
        runs = m.parse_driver_output(text)
        self.assertEqual(set(runs), {("sc1", "base"),
                                     ("sc1", "zero_budget")})
        self.assertEqual(runs[("sc1", "base")]["targets"],
                         [{"name": "chromium", "bytes": 183500800,
                           "psi_centi": 50}])
        self.assertEqual(runs[("sc1", "zero_budget")]["targets"], [])


class PurityTest(unittest.TestCase):
    def test_base_equals_repeat_passes(self):
        m = load()
        runs = {("s", "base"): _rec(), ("s", "base_repeat"): _rec()}
        r = m.check_purity(runs, "arm")
        self.assertTrue(r["pass"])
        self.assertEqual(r["scenarios_checked"], 1)

    def test_budget_drift_fails(self):
        m = load()
        runs = {("s", "base"): _rec(budget="256"),
                ("s", "base_repeat"): _rec(budget="255")}
        r = m.check_purity(runs, "arm")
        self.assertFalse(r["pass"])
        self.assertEqual(r["failures"][0]["key"], "round_budget_bytes")


class ControlTest(unittest.TestCase):
    def test_zero_budget_refusal_passes(self):
        m = load()
        runs = {("s", "zero_budget"): _rec(worth="false", strategy="none",
                                           budget="0", accept="0",
                                           refault="-1", ntargets="0",
                                           targets=[])}
        self.assertTrue(m.check_control(runs, "arm")["pass"])

    def test_zero_budget_with_targets_fails(self):
        m = load()
        runs = {("s", "zero_budget"): _rec(worth="false", strategy="none",
                                           budget="0", accept="0",
                                           ntargets="1",
                                           targets=[{"name": "x",
                                                     "bytes": 10,
                                                     "psi_centi": 0}])}
        self.assertFalse(m.check_control(runs, "arm")["pass"])


class CompareTest(unittest.TestCase):
    def test_gain_share_delta_classified_explainable(self):
        m = load()
        ra = _rec(ntargets="2", targets=[
            {"name": "busy", "bytes": 157286400, "psi_centi": 30},
            {"name": "calm", "bytes": 111149056, "psi_centi": 90}])
        rb = _rec(ntargets="2", targets=[
            {"name": "calm", "bytes": 157286400, "psi_centi": 90},
            {"name": "busy", "bytes": 111149056, "psi_centi": 30}])
        d = m.classify_delta("gain_discount", ra, rb)
        self.assertTrue(d["explainable"])
        self.assertIn("gain-share", " ".join(d["classification"]))

    def test_identical_signature_not_delta(self):
        m = load()
        runs_a = {("s", "base"): _rec()}
        runs_b = {("s", "base"): _rec()}
        cmp_ = m.compare_arms(runs_a, runs_b)
        self.assertEqual(cmp_["identical_pairs"], 1)
        self.assertEqual(cmp_["delta_pairs"], 0)
        self.assertTrue(cmp_["all_deltas_explainable"])

    def test_missing_arm_recorded(self):
        m = load()
        cmp_ = m.compare_arms({("s", "base"): _rec()}, {})
        self.assertFalse(cmp_["scenario_sets_equal"])
        self.assertEqual(cmp_["pairs"][0].get("problem"), "missing arm")


if __name__ == "__main__":
    unittest.main()
