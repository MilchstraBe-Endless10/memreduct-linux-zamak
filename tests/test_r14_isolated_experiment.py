"""R14: isolated-environment plan/preflight and staged effect-experiment plan.

All tests are read-only: no VM is started, no fixture is created, no cgroup is
written.  The isolated environment is expected to be BLOCKED on the current
host; the script must report that without side effects.
"""
import json
import os
import pathlib
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
import r13_effect_experiment as exp  # noqa: E402

MIB = 1024 * 1024
GIB = 1024 * MIB


class IsolatedExperimentTest(unittest.TestCase):
    def run_script(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "r14_isolated_experiment.py"),
             *args],
            capture_output=True, text=True, timeout=30)

    def test_plan_is_read_only_and_complete(self):
        r = self.run_script("--plan")
        self.assertEqual(r.returncode, 0, r.stderr)
        p = json.loads(r.stdout)
        self.assertTrue(p["read_only"])
        plan = p["plan"]
        self.assertEqual(len(plan["scenarios"]), 6)
        self.assertIn("resource_budget", plan)
        self.assertIn("stop_conditions", plan)
        self.assertIn("no_side_effect_validation", plan)
        self.assertGreaterEqual(
            plan["resource_budget"]["host_min_mem_available_mib"], 8192)

    def test_preflight_is_read_only_and_reports_blockers(self):
        r = self.run_script("--preflight")
        self.assertEqual(r.returncode, 0, r.stderr)
        pf = json.loads(r.stdout)
        self.assertTrue(pf["read_only"])
        self.assertIsInstance(pf["blocked"], bool)
        self.assertIsInstance(pf["reasons"], list)
        self.assertIn("namespaces_share_host_kernel_and_swap",
                      pf["caveats"])
        self.assertIn("mem_available_bytes", pf["host"])
        self.assertIn("qemu-system-x86_64", pf["environment"]["binaries"])

    def test_dry_run_does_not_start_vm(self):
        r = self.run_script("--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(r.stdout)
        self.assertTrue(d["dry_run"])
        self.assertTrue(d["read_only"])
        self.assertFalse(d["would_run"])
        self.assertIn("preflight", d)

    def test_run_requires_owner_approval(self):
        r = self.run_script("--run")
        self.assertEqual(r.returncode, 2)
        self.assertIn("owner-approved", r.stderr)

    def test_run_with_approval_still_refuses_without_environment(self):
        r = self.run_script("--run", "--owner-approved")
        self.assertEqual(r.returncode, 2)
        self.assertTrue(
            "isolated_environment_blocked" in r.stderr or
            "separate approved execution step" in r.stderr)
        self.assertNotIn("started", r.stdout.lower())


class StagedExperimentTest(unittest.TestCase):
    def test_stage_one_is_small_and_escalation_is_explicit(self):
        p = exp.make_plan(seed=7, blocks=2, stage=1)
        self.assertEqual(p["stage"], 1)
        self.assertEqual(p["fixture"]["anon_mib"], 64)
        self.assertEqual(p["fixture"]["file_mib"], 32)
        self.assertEqual(p["budget_mib"], 32)
        self.assertEqual(p["batch_mib"], 16)
        self.assertIn("stage N+1", p["escalation_rule"])
        p2 = exp.make_plan(seed=7, blocks=2, stage=2)
        self.assertEqual(p2["fixture"]["anon_mib"], 192)
        self.assertEqual(p2["budget_mib"], 128)

    def test_cli_stage_two_run_requires_previous_stage_flag(self):
        r = subprocess.run(
            [sys.executable, str(SCRIPTS / "r13_effect_experiment.py"),
             "--run", "--owner-approved", "--stage", "2"],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 2)
        self.assertIn("previous-stage-passed", r.stderr)

    def test_marginal_ratio_helper(self):
        before = {"zram": {"orig": 1000, "used": 500, "compr": 400}}
        after = {"zram": {"orig": 1400, "used": 600, "compr": 500}}
        self.assertAlmostEqual(exp.marginal_ratio(before, after, "used"), 4.0)
        self.assertAlmostEqual(exp.marginal_ratio(before, after, "compr"), 4.0)
        self.assertIsNone(exp.marginal_ratio(before, before, "used"))

    def test_analyze_includes_physical_and_scope_swap_metrics(self):
        def snap(t, anon=512 * MIB, swap_current=0, zram_used=256 * MIB,
                 zram_orig=1 * GIB, pgmajfault=10):
            return {
                "t": t,
                "meminfo": {"MemAvailable": 4 * GIB},
                "psi": {"some_avg10": 1.0},
                "vmstat": {"pswpout": 1000, "pswpin": 500},
                "zram": {"orig": zram_orig, "compr": 256 * MIB,
                         "used": zram_used, "disksize": 16 * GIB,
                         "failed_reads": 0, "failed_writes": 0},
                "swaps": [
                    {"name": "/dev/zram0", "used_kb": 1000, "prio": 100},
                    {"name": "/swap/swapfile2", "used_kb": 1000, "prio": 0},
                ],
                "scope": {"anon": anon, "file": 0,
                          "inactive_anon": anon // 2,
                          "inactive_file": 0,
                          "workingset_refault_anon": 100,
                          "workingset_activate_anon": 50,
                          "swap_current": swap_current,
                          "pgmajfault": pgmajfault},
            }

        records = []
        for block in range(2):
            ctrl = {"block": block, "arm": "control", "valid": True,
                    "invalid_reasons": [], "samples": {"t0": snap(1000.0)},
                    "verify": {"ok": True, "anon_ms": 100.0,
                               "file_ms": 50.0}}
            anon = {"block": block, "arm": "anon", "valid": True,
                    "invalid_reasons": [], "samples": {"t0": snap(1000.0)},
                    "verify": {"ok": True, "anon_ms": 120.0,
                               "file_ms": 55.0}}
            for i, label in enumerate(("immediate", "30", "60", "300"), 1):
                ctrl["samples"][label] = snap(1000.0 + i)
                anon["samples"][label] = snap(
                    1000.0 + i, anon=512 * MIB - 32 * MIB,
                    swap_current=32 * MIB, zram_used=256 * MIB + 8 * MIB,
                    zram_orig=1 * GIB + 32 * MIB, pgmajfault=20)
            records.extend([ctrl, anon])
        a = exp.analyze(records)
        agg = a["aggregate"]["anon"]["immediate"]
        self.assertEqual(agg["zram_physical_delta"]["mean"], 8 * MIB)
        self.assertEqual(agg["zram_logical_delta"]["mean"], 32 * MIB)
        self.assertEqual(agg["scope_swap_current_delta"]["mean"], 32 * MIB)
        self.assertEqual(agg["major_faults_delta"]["mean"], 10)
        self.assertTrue(a["verify"]["anon"]["integrity_ok_all"])
        self.assertEqual(a["verify"]["anon"]["anon_ms_max"], 120.0)


if __name__ == "__main__":
    unittest.main()
