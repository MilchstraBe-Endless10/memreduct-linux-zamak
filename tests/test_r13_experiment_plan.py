"""R13: effect-experiment method (scripts/r13_effect_experiment.py).

Deterministic tests for the randomized balanced plan, comparability checks,
control-adjusted analysis with uncertainty, invalid-sample retention, the
read-only preflight, and the --owner-approved gate.  No fixture is started
and no cgroup is written by any test here.
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
import r13_effect_experiment as exp  # noqa: E402
import r12_anon_experiment as r12  # noqa: E402

MIB = 1024 * 1024
GIB = 1024 * MIB


def snap(t, anon=512 * MIB, file=0, mem=4 * GIB, psi=1.0, pswpout=1000,
         pswpin=500, zram_orig=1 * GIB, zram_compr=256 * MIB,
         zram_used=256 * MIB, disksize=16 * GIB, disk_kb=1000,
         zram_kb=1000, refault=100, activate=50, failed_writes=0):
    return {
        "t": t,
        "meminfo": {"MemAvailable": mem},
        "psi": {"some_avg10": psi},
        "vmstat": {"pswpout": pswpout, "pswpin": pswpin},
        "zram": {"orig": zram_orig, "compr": zram_compr, "used": zram_used,
                 "disksize": disksize, "failed_reads": 0,
                 "failed_writes": failed_writes},
        "swaps": [
            {"name": "/dev/zram0", "type": "partition", "size_kb": 16000000,
             "used_kb": zram_kb, "prio": 100},
            {"name": "/swap/swapfile2", "type": "file", "size_kb": 32000000,
             "used_kb": disk_kb, "prio": 0},
        ],
        "scope": {"anon": anon, "file": file, "inactive_anon": anon // 2,
                  "inactive_file": file, "workingset_refault_anon": refault,
                  "workingset_activate_anon": activate},
    }


def make_record(block, arm, valid=True, reasons=None, anon_drop=0,
                mem_delta=0, disk_delta_kb=0, zram_delta=0, file_drop=0,
                verify=None):
    t0 = snap(1000.0)
    rec = {
        "block": block, "arm": arm, "valid": valid,
        "invalid_reasons": list(reasons or []),
        "samples": {"t0": t0},
        "verify": verify or {"ok": True, "anon_ms": 100.0, "file_ms": 50.0},
    }
    for i, label in enumerate(("immediate", "30", "60", "300"), start=1):
        rec["samples"][label] = snap(
            1000.0 + i, anon=512 * MIB - anon_drop, file=0 - file_drop,
            mem=4 * GIB + mem_delta, pswpout=1000 + i * 10,
            zram_orig=1 * GIB + zram_delta,
            zram_used=256 * MIB + zram_delta,
            disk_kb=1000 + disk_delta_kb)
    return rec


class ExperimentPlanTest(unittest.TestCase):
    def test_plan_is_deterministic_and_balanced(self):
        p1 = exp.make_plan(seed=42, blocks=4)
        p2 = exp.make_plan(seed=42, blocks=4)
        self.assertEqual(p1["order"], p2["order"])
        self.assertEqual(len(p1["order"]), 4)
        for block in p1["order"]:
            self.assertEqual(sorted(block), ["anon", "control", "file"])
        self.assertEqual(p1["samples_s"], [0, 30, 60, 300])
        self.assertTrue(p1["verify_after_last_sample"])
        self.assertFalse(p1["single_experiment_claims"]["sustained_benefit"])
        self.assertFalse(
            p1["single_experiment_claims"]["performance_improvement"])
        p3 = exp.make_plan(seed=43, blocks=4)
        self.assertNotEqual(p1["order"], p3["order"])

    def test_comparability_good(self):
        b = snap(1000.0)
        a = snap(1001.0, pswpout=1100, disk_kb=1000)
        r = exp.check_comparability(b, a)
        self.assertTrue(r["comparable"])
        self.assertEqual(r["reasons"], [])
        self.assertAlmostEqual(r["pswpout_pages_per_s"], 100.0)
        self.assertAlmostEqual(r["zram_ratio"], 4.0)

    def test_comparability_rejects_high_psi(self):
        r = exp.check_comparability(snap(1000.0), snap(1001.0, psi=12.0))
        self.assertFalse(r["comparable"])
        self.assertIn("psi_ok", r["reasons"])

    def test_comparability_rejects_high_swapout_rate(self):
        r = exp.check_comparability(snap(1000.0),
                                    snap(1001.0, pswpout=1000 + 5000))
        self.assertFalse(r["comparable"])
        self.assertIn("pswpout_rate_ok", r["reasons"])

    def test_comparability_rejects_low_mem_available(self):
        r = exp.check_comparability(snap(1000.0), snap(1001.0, mem=128 * MIB))
        self.assertFalse(r["comparable"])
        self.assertIn("mem_available_ok", r["reasons"])

    def test_comparability_rejects_unhealthy_zram(self):
        r = exp.check_comparability(
            snap(1000.0), snap(1001.0, zram_compr=900 * MIB,
                               zram_used=900 * MIB))
        self.assertFalse(r["comparable"])
        self.assertIn("zram_healthy_ok", r["reasons"])
        r2 = exp.check_comparability(snap(1000.0),
                                     snap(1001.0, failed_writes=1))
        self.assertIn("zram_healthy_ok", r2["reasons"])

    def test_comparability_rejects_disk_swap_growth(self):
        r = exp.check_comparability(
            snap(1000.0, disk_kb=1000),
            snap(1001.0, disk_kb=1000 + 16 * 1024))
        self.assertFalse(r["comparable"])
        self.assertIn("disk_swap_rate_ok", r["reasons"])

    def test_analyze_control_adjusted_and_invalid_retained(self):
        records = []
        for block in range(3):
            records.append(make_record(block, "control"))
            records.append(make_record(block, "file", mem_delta=10 * MIB))
            if block == 2:
                records.append(make_record(
                    block, "anon", valid=False, reasons=["psi_ok"]))
            else:
                records.append(make_record(
                    block, "anon", anon_drop=32 * MIB, mem_delta=20 * MIB,
                    disk_delta_kb=4096, zram_delta=8 * MIB))
        a = exp.analyze(records)
        self.assertEqual(a["n_records"], 9)
        self.assertEqual(a["n_blocks"], 3)
        self.assertEqual(a["invalid_count"], 1)
        self.assertEqual(a["invalid_samples"][0]["arm"], "anon")
        self.assertIn("psi_ok", a["invalid_samples"][0]["invalid_reasons"])
        anon = a["aggregate"]["anon"]["immediate"]
        self.assertEqual(anon["scope_anon_delta"]["n"], 2)
        self.assertEqual(anon["scope_anon_delta"]["mean"], -32 * MIB)
        self.assertEqual(anon["mem_available_delta"]["mean"], 20 * MIB)
        self.assertEqual(anon["disk_swap_used_delta"]["mean"], 4 * MIB)
        self.assertEqual(anon["zram_orig_delta"]["mean"], 8 * MIB)
        self.assertIsNotNone(anon["scope_anon_delta"]["ci95_low"])
        self.assertIsNotNone(anon["scope_anon_delta"]["ci95_high"])
        file_agg = a["aggregate"]["file"]["immediate"]
        self.assertEqual(file_agg["mem_available_delta"]["n"], 3)
        self.assertEqual(file_agg["mem_available_delta"]["mean"], 10 * MIB)
        self.assertEqual(file_agg["scope_anon_delta"]["mean"], 0)
        self.assertEqual(a["verify"]["anon"]["ok_count"], 3)
        self.assertFalse(a["claims"]["sustained_benefit"])
        self.assertFalse(a["claims"]["performance_improvement"])
        self.assertEqual(a["labels"], ["immediate", "30", "60", "300"])

    def test_analyze_missing_sample_marks_invalid(self):
        records = [
            make_record(0, "control"),
            make_record(0, "file"),
            make_record(0, "anon"),
        ]
        del records[2]["samples"]["300"]
        a = exp.analyze(records)
        self.assertEqual(a["invalid_count"], 1)
        self.assertEqual(a["invalid_samples"][0]["arm"], "anon")
        self.assertIn("missing_sample_300",
                      a["invalid_samples"][0]["invalid_reasons"])

    def test_analyze_missing_control_marks_invalid(self):
        records = [make_record(0, "file"), make_record(0, "anon")]
        a = exp.analyze(records)
        self.assertEqual(a["invalid_count"], 2)
        for entry in a["invalid_samples"]:
            self.assertIn("missing_control", entry["invalid_reasons"])

    def test_preflight_is_read_only(self):
        r = exp.preflight(window_ms=100)
        self.assertTrue(r["read_only"])
        self.assertIn("comparability", r)
        self.assertIn("cold", r)
        self.assertIn("zram", r)
        self.assertIn(r["recommendation"],
                      ("conditions_acceptable_for_owner_review",
                       "do_not_run_anon_arm"))
        self.assertIsInstance(r["ok"], bool)

    def test_cli_plan_and_dry_run(self):
        r = subprocess.run(
            [sys.executable, str(SCRIPTS / "r13_effect_experiment.py"),
             "--plan", "--seed", "7", "--blocks", "2"],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        plan = json.loads(r.stdout)
        self.assertEqual(plan["seed"], 7)
        self.assertEqual(len(plan["order"]), 2)
        r2 = subprocess.run(
            [sys.executable, str(SCRIPTS / "r13_effect_experiment.py"),
             "--dry-run", "--window-ms", "100"],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        dry = json.loads(r2.stdout)
        self.assertTrue(dry["dry_run"])
        self.assertTrue(dry["read_only"])
        self.assertFalse(dry["would_run"])
        self.assertIn("preflight", dry)

    def test_cli_run_requires_owner_approval(self):
        r = subprocess.run(
            [sys.executable, str(SCRIPTS / "r13_effect_experiment.py"),
             "--run"],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 2)
        self.assertIn("owner-approved", r.stderr)

    def test_cli_analyze_file(self):
        records = [make_record(0, "control"), make_record(0, "anon")]
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "rec.json")
            with open(p, "w") as f:
                json.dump({"records": records}, f)
            r = subprocess.run(
                [sys.executable, str(SCRIPTS / "r13_effect_experiment.py"),
                 "--analyze", p],
                capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
            a = json.loads(r.stdout)
            self.assertEqual(a["n_records"], 2)
            self.assertEqual(a["aggregate"]["anon"]["immediate"]
                             ["scope_anon_delta"]["n"], 1)

    def test_read_zram_accepts_custom_path(self):
        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "mm_stat"), "w") as f:
                f.write("100 50 60 0 70 0 0 0 0\n")
            with open(os.path.join(td, "disksize"), "w") as f:
                f.write("1000\n")
            z = r12.read_zram(td)
            self.assertEqual(z["orig"], 100)
            self.assertEqual(z["used"], 60)
            self.assertEqual(z["disksize"], 1000)

    def test_plan_records_fixture_distribution_and_attempt_limit(self):
        p = exp.make_plan(seed=1, blocks=1, distribution="mixed",
                          cold_mode="natural-age", active_fraction=0.5,
                          fixture_seed=7, max_attempts=1)
        self.assertEqual(p["fixture"]["distribution"], "mixed")
        self.assertEqual(p["fixture"]["cold_mode"], "natural-age")
        self.assertEqual(p["fixture"]["active_fraction"], 0.5)
        self.assertEqual(p["fixture"]["fixture_seed"], 7)
        self.assertEqual(p["max_attempts"], 1)
        self.assertIn("no automatic retry", p["retry_policy"])
        with self.assertRaises(ValueError):
            exp.make_plan(distribution="bogus")
        with self.assertRaises(ValueError):
            exp.make_plan(cold_mode="bogus")
        with self.assertRaises(ValueError):
            exp.make_plan(active_fraction=1.5)
        with self.assertRaises(ValueError):
            exp.make_plan(max_attempts=0)

    def _run_loadgen(self, distribution, cold_mode, active_fraction="0.5",
                     seed="20261228"):
        with tempfile.TemporaryDirectory() as td:
            proc = subprocess.Popen(
                [sys.executable, "-c", r12.LOADGEN, "1", "1", td,
                 distribution, cold_mode, active_fraction, seed],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True)
            ready = proc.stdout.readline().strip()
            proc.stdin.write("VERIFY\n")
            proc.stdin.flush()
            verify = proc.stdout.readline().strip()
            proc.stdin.write("QUIT\n")
            proc.stdin.flush()
            proc.wait(timeout=10)
            err = proc.stderr.read()
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()
            return ready, verify, proc.returncode, err

    def test_fixture_distributions_are_deterministic_and_verify(self):
        checksums = {}
        for dist in ("high", "medium", "low", "mixed"):
            r1, v1, rc1, err1 = self._run_loadgen(dist, "none")
            r2, v2, rc2, err2 = self._run_loadgen(dist, "none")
            self.assertEqual(rc1, 0, err1)
            self.assertEqual(rc2, 0, err2)
            self.assertEqual(r1, r2)
            parts = r1.split()
            self.assertEqual(parts[0], "READY")
            self.assertEqual(parts[4], dist)
            self.assertEqual(parts[5], "none")
            self.assertEqual(parts[6], "524288")
            self.assertEqual(parts[7], "524288")
            self.assertEqual(parts[8], "0")
            vparts = v1.split()
            self.assertEqual(vparts[0], "VERIFY")
            self.assertEqual(vparts[2], "1")
            self.assertEqual(vparts[4], "1")
            checksums[dist] = parts[2]
        self.assertEqual(len(set(checksums.values())), 4)

    def test_fixture_distinguishes_madv_cold_and_natural_age(self):
        r, v, rc, err = self._run_loadgen("high", "madv-cold", "0.5")
        self.assertEqual(rc, 0, err)
        parts = r.split()
        self.assertEqual(parts[5], "madv-cold")
        self.assertEqual(parts[6], "524288")
        self.assertEqual(parts[7], "524288")
        self.assertEqual(parts[8], "1")
        self.assertEqual(v.split()[2], "1")
        self.assertEqual(v.split()[4], "1")
        r2, v2, rc2, err2 = self._run_loadgen("high", "natural-age", "0.5")
        self.assertEqual(rc2, 0, err2)
        parts2 = r2.split()
        self.assertEqual(parts2[5], "natural-age")
        self.assertEqual(parts2[8], "0")
        self.assertEqual(v2.split()[2], "1")
        self.assertEqual(v2.split()[4], "1")

    def test_cli_plan_includes_fixture_options(self):
        r = subprocess.run(
            [sys.executable, str(SCRIPTS / "r13_effect_experiment.py"),
             "--plan", "--seed", "7", "--blocks", "1",
             "--distribution", "low", "--cold-mode", "natural-age",
             "--active-fraction", "0.5", "--fixture-seed", "9",
             "--max-attempts", "1"],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        plan = json.loads(r.stdout)
        self.assertEqual(plan["fixture"]["distribution"], "low")
        self.assertEqual(plan["fixture"]["cold_mode"], "natural-age")
        self.assertEqual(plan["fixture"]["active_fraction"], 0.5)
        self.assertEqual(plan["fixture"]["fixture_seed"], 9)
        self.assertEqual(plan["max_attempts"], 1)

    def test_fixture_analysis_script_runs(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "analysis.json")
            r = subprocess.run(
                [sys.executable, str(SCRIPTS / "r15_fixture_analysis.py"),
                 "--anon-mib", "1", "--file-mib", "1", "--out", out],
                capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(out, encoding="utf-8") as f:
                d = json.load(f)
            self.assertEqual(set(d["distributions"]),
                             {"high", "medium", "low", "mixed"})
            for v in d["distributions"].values():
                self.assertEqual(v["verify"].split()[2], "1")
                self.assertEqual(v["verify"].split()[4], "1")

    def test_r12_script_requires_owner_approval(self):
        r = subprocess.run(
            [sys.executable, str(SCRIPTS / "r12_anon_experiment.py")],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 2)
        self.assertIn("owner-approved", r.stderr)


if __name__ == "__main__":
    unittest.main()
