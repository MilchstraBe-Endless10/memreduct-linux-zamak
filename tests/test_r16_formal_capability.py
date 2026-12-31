"""R16: formal experiment capability check and evidence pins.

Read-only: verifies the existing R13/R15 harness supports the formal
requirements and pins the R16 preflight evidence showing the formal run is
blocked on the current host.  No fixture is started and no cgroup is written.
"""
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
import r13_effect_experiment as exp  # noqa: E402


class FormalCapabilityTest(unittest.TestCase):
    def test_formal_plan_has_three_balanced_blocks_and_samples(self):
        p = exp.make_plan(seed=20261228, blocks=3, stage=1,
                          distribution="mixed", cold_mode="natural-age",
                          active_fraction=0.25, fixture_seed=4242,
                          max_attempts=1)
        self.assertEqual(len(p["order"]), 3)
        for block in p["order"]:
            self.assertEqual(sorted(block), ["anon", "control", "file"])
        self.assertEqual(p["samples_s"], [0, 30, 60, 300])
        self.assertTrue(p["verify_after_last_sample"])
        self.assertEqual(p["fixture"]["distribution"], "mixed")
        self.assertEqual(p["fixture"]["cold_mode"], "natural-age")
        self.assertEqual(p["fixture"]["active_fraction"], 0.25)
        self.assertEqual(p["fixture"]["fixture_seed"], 4242)
        self.assertEqual(p["max_attempts"], 1)
        self.assertIn("no automatic retry", p["retry_policy"])
        self.assertFalse(p["single_experiment_claims"]["sustained_benefit"])
        self.assertFalse(p["single_experiment_claims"]["performance_improvement"])

    def test_formal_plan_rejects_invalid_attempts_and_escalation_gate(self):
        with self.assertRaises(ValueError):
            exp.make_plan(max_attempts=0)
        with self.assertRaises(ValueError):
            exp.make_plan(distribution="bogus")
        with self.assertRaises(ValueError):
            exp.make_plan(cold_mode="bogus")
        with self.assertRaises(ValueError):
            exp.make_plan(active_fraction=1.5)

    def test_formal_preflight_evidence_is_blocked(self):
        path = ROOT / "docs" / "evidence" / "r16" / "formal-preflight.json"
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        self.assertTrue(d["read_only"])
        self.assertFalse(d["real_experiment_run"])
        self.assertEqual(d["decision"], "do_not_run")
        self.assertTrue(d["zram1_room"]["zram_full"])
        self.assertLess(d["zram1_room"]["room_after_reserve_bytes"], 0)
        self.assertIn("cold_evidence_none", d["reasons"])
        self.assertIn("zram_full", d["reasons"])
        self.assertFalse((ROOT / "R15-EFFECT-RESULTS.json").exists())

    def test_environment_preflight_evidence_is_blocked(self):
        path = ROOT / "docs" / "evidence" / "r16" / "environment-preflight.json"
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        self.assertTrue(d["read_only"])
        self.assertTrue(d["blocked"])
        self.assertIn("no_qemu_kvm", d["reasons"])
        self.assertIn("no_existing_vm_image", d["reasons"])
        self.assertIn("host_mem_available_below_8gib", d["reasons"])
        self.assertIn("namespaces_share_host_kernel_and_swap", d["caveats"])
        self.assertFalse(d["r16"]["environment_ready"])
        self.assertTrue(d["r16"]["no_host_changes"])


if __name__ == "__main__":
    unittest.main()
