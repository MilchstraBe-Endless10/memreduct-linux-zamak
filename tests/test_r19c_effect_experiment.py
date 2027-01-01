import contextlib
import hashlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import r19c_effect_experiment as r19c  # noqa: E402

MIB = 1024 * 1024


def sample(mono, mem_available=100 * MIB, psi_some=0.1, psi_full=0.0,
           p95=2.0, p99=3.0, errors=0, refault_file=1000,
           refault_anon=500, pswpin=100, pswpout=200,
           scope_file=256 * MIB, scope_inactive=200 * MIB,
           scope_active=20 * MIB, scope_current=300 * MIB,
           scope_swap_current=0, scope_refault=50,
           swap_used=10 * MIB, zram_used=5 * MIB,
           zram_orig=8 * MIB, zram_compr=4 * MIB):
    return {
        "monotonic": mono,
        "window_start_monotonic": mono - 1.0,
        "window_end_monotonic": mono,
        "window_samples": 1,
        "window_complete": True,
        "host": {
            "mem_available": mem_available,
            "mem_free": 50 * MIB,
            "cached": 300 * MIB,
            "anon_pages": 100 * MIB,
            "psi_some_avg10": psi_some,
            "psi_full_avg10": psi_full,
            "psi_some_total": 1000 + mono * 10,
            "psi_full_total": 500 + mono * 5,
            "pswpin": pswpin,
            "pswpout": pswpout,
            "refault_file": refault_file,
            "refault_anon": refault_anon,
            "swap_used": swap_used,
            "zram_orig": zram_orig,
            "zram_compr": zram_compr,
            "zram_used": zram_used,
        },
        "scope": {
            "file": scope_file,
            "inactive_file": scope_inactive,
            "active_file": scope_active,
            "current": scope_current,
            "swap_current": scope_swap_current,
            "workingset_refault_file": scope_refault,
        },
        "workload": {
            "requests": 100 + int(mono),
            "errors": errors,
            "p50_ms": p95 / 2,
            "p95_ms": p95,
            "p99_ms": p99,
            "max_ms": p99 * 1.2,
        },
    }


def make_record(block, arm, mem_gain=0, drift=0, psi_some=0.1, p95=2.0,
                errors=0, valid=True, missing_label=None):
    if arm == "control":
        values = {
            "t0": sample(0.0, mem_available=100 * MIB),
            "t1": sample(10.0, mem_available=100 * MIB - drift * MIB),
            "30": sample(40.0, mem_available=100 * MIB - drift * 2 * MIB),
            "60": sample(70.0, mem_available=100 * MIB - drift * 3 * MIB),
            "300": sample(310.0, mem_available=100 * MIB - drift * 4 * MIB),
        }
    else:
        values = {
            "t0": sample(0.0, mem_available=100 * MIB),
            "t1": sample(10.0, mem_available=(100 + mem_gain) * MIB),
            "30": sample(40.0, mem_available=(100 + mem_gain - 2) * MIB),
            "60": sample(70.0, mem_available=(100 + mem_gain - 4) * MIB),
            "300": sample(310.0, mem_available=(100 + mem_gain - 7) * MIB),
        }
        values["t1"]["workload"]["p95_ms"] = p95
        values["30"]["workload"]["p95_ms"] = p95
        values["60"]["workload"]["p95_ms"] = p95
        values["300"]["workload"]["p95_ms"] = p95
        values["t1"]["workload"]["errors"] = errors
        values["30"]["workload"]["errors"] = errors
        values["60"]["workload"]["errors"] = errors
        values["300"]["workload"]["errors"] = errors
        for key in ("t1", "30", "60", "300"):
            values[key]["host"]["psi_some_avg10"] = psi_some
            values[key]["host"]["psi_full_avg10"] = 0.0
    if missing_label:
        values.pop(missing_label, None)
    return {
        "block": block,
        "arm": arm,
        "valid": valid,
        "invalid_reasons": [] if valid else ["synthetic_invalid"],
        "samples": values,
        "action": {"kind": "none" if arm == "control" else "cli",
                   "rc": 0,
                   "result": {"status": 0, "stop": "none",
                              "accepted_bytes": 10 * MIB,
                              "observed_file_bytes": 10 * MIB,
                              "requested_bytes": 12 * MIB,
                              "batches": 2, "candidate_count": 3,
                              "candidate_audit": [{"eligible": 1}]}},
        "workload": {"verify": {"ok": True}},
    }


def make_records(blocks=10, quick_gain=20, smart_gain=24, drift=1,
                 quick_psi=0.1, quick_p95=2.0, quick_errors=0,
                 missing=None, invalid=None):
    records = []
    for b in range(blocks):
        records.append(make_record(b, "control", drift=drift))
        q = make_record(b, "quick", mem_gain=quick_gain + b,
                        psi_some=quick_psi, p95=quick_p95,
                        errors=quick_errors)
        s = make_record(b, "smart", mem_gain=smart_gain + b)
        if missing == (b, "quick"):
            q["samples"].pop("300", None)
        if invalid == (b, "quick"):
            q["valid"] = False
            q["invalid_reasons"] = ["synthetic_invalid"]
        records.extend([q, s])
    return records


class R19CPlanAndPreflightTest(unittest.TestCase):
    def test_plan_is_randomized_balanced_and_deterministic(self):
        plan = r19c.make_plan(seed=123, blocks=10)
        self.assertEqual(plan["blocks"], 10)
        self.assertEqual(plan["arms"], list(r19c.ARMS))
        self.assertEqual(len(plan["order"]), 10)
        for block in plan["order"]:
            self.assertEqual(sorted(block), sorted(r19c.ARMS))
        self.assertEqual(plan["order"],
                         r19c.make_plan(seed=123, blocks=10)["order"])
        self.assertNotEqual(plan["order"],
                            r19c.make_plan(seed=124, blocks=10)["order"])
        self.assertEqual(plan["action"]["no_anon"], True)
        self.assertEqual(plan["claims"]["sustained_benefit"], False)
        self.assertEqual(plan["execution_environment"], "real_host")
        self.assertTrue(plan["fixture"]["hot_mlock"])
        self.assertFalse(plan["pilot"])
        pilot = r19c.make_plan(seed=123, blocks=1, pilot=True)
        self.assertEqual(pilot["protocol_version"], "R19-C-v1-pilot")
        self.assertTrue(pilot["pilot"])
        self.assertEqual(pilot["acceptance"]["required_blocks"], 10)

    def test_plan_rejects_invalid_arms(self):
        with self.assertRaises(ValueError):
            r19c.make_plan(arms=("quick", "smart"))
        with self.assertRaises(ValueError):
            r19c.make_plan(arms=("control", "quick", "quick"))
        with self.assertRaises(ValueError):
            r19c.make_plan(blocks=0)

    def test_preflight_allows_healthy_real_host(self):
        mem = {"MemTotal": 8 * 1024 * MIB, "MemAvailable": 6 * 1024 * MIB}
        delegated = {"available": True, "path": "/sys/fs/cgroup/app.slice",
                     "controllers": ["cpu", "memory", "pids"],
                     "subtree_control": ["cpu", "memory", "pids"]}
        with mock.patch.object(r19c, "read_meminfo", return_value=mem), \
                mock.patch.object(r19c, "disk_free_bytes",
                                  return_value=20 * 1024 * MIB), \
                mock.patch.object(r19c, "read_psi",
                                  return_value={"some_avg10": 0.0}), \
                mock.patch.object(r19c, "cgroup_v2_available",
                                  return_value=True), \
                mock.patch.object(r19c, "delegated_memory_cgroup",
                                  return_value=delegated), \
                mock.patch.object(r19c.shutil, "which",
                                  return_value="/usr/bin/tool"):
            pf = r19c.preflight()
        self.assertTrue(pf["read_only"])
        self.assertFalse(pf["blocked"], pf["reasons"])
        self.assertEqual(pf["reasons"], [])
        self.assertEqual(pf["execution_environment"], "real_host")
        self.assertNotIn("isolation", pf)
        self.assertTrue(pf["local_capacity"]["delegated_memory_cgroup"]["available"])

    def test_preflight_blocks_missing_cgroup_capacity_and_tools(self):
        mem = {"MemTotal": 1 * 1024 * MIB, "MemAvailable": 512 * MIB}
        with mock.patch.object(r19c, "read_meminfo", return_value=mem), \
                mock.patch.object(r19c, "disk_free_bytes",
                                  return_value=1 * 1024 * MIB), \
                mock.patch.object(r19c, "read_psi",
                                  return_value={"some_avg10": 20.0}), \
                mock.patch.object(r19c, "cgroup_v2_available",
                                  return_value=False), \
                mock.patch.object(r19c, "delegated_memory_cgroup",
                                  return_value={"available": False,
                                                "path": None,
                                                "controllers": [],
                                                "subtree_control": []}), \
                mock.patch.object(r19c.shutil, "which", return_value=None):
            pf = r19c.preflight()
        self.assertTrue(pf["blocked"])
        for reason in ("no_cgroup_v2", "no_delegated_memory_cgroup",
                       "host_mem_total_below_2gib",
                       "host_disk_free_below_2gib",
                       "host_staging_disk_free_below_2gib",
                       "no_systemd_run", "no_systemctl"):
            self.assertIn(reason, pf["reasons"])
        self.assertNotIn("host_mem_available_below_1gib", pf["reasons"])
        self.assertNotIn("host_psi_high", pf["reasons"])
        self.assertIn("host_mem_available_below_1gib", pf["warnings"])
        self.assertIn("host_psi_high", pf["warnings"])
        self.assertEqual(
            pf["host_background_policy"],
            "recorded_and_control_adjusted_not_a_blocking_gate")

    def test_preflight_records_host_pressure_without_blocking(self):
        mem = {"MemTotal": 8 * 1024 * MIB, "MemAvailable": 512 * MIB}
        with mock.patch.object(r19c, "read_meminfo", return_value=mem), \
                mock.patch.object(r19c, "disk_free_bytes",
                                  return_value=20 * 1024 * MIB), \
                mock.patch.object(r19c, "read_psi",
                                  return_value={"some_avg10": 25.0}), \
                mock.patch.object(r19c, "cgroup_v2_available",
                                  return_value=True), \
                mock.patch.object(r19c, "delegated_memory_cgroup",
                                  return_value={"available": True}), \
                mock.patch.object(r19c, "_select_staging_base",
                                  return_value={"base": "/var/tmp",
                                                "filesystem": "btrfs",
                                                "free_bytes": 20 * 1024 * MIB,
                                                "min_free_bytes": 2 * 1024 * MIB,
                                                "reason": None}), \
                mock.patch.object(r19c.shutil, "which",
                                  return_value="/usr/bin/tool"):
            pf = r19c.preflight()
        self.assertFalse(pf["blocked"], pf["reasons"])
        self.assertEqual(pf["reasons"], [])
        self.assertIn("host_psi_high", pf["warnings"])
        self.assertIn("host_mem_available_below_1gib", pf["warnings"])

    def test_preflight_blocks_hard_floor_and_fixture_headroom(self):
        def run_preflight(mem_avail, fixture_bytes):
            mem = {"MemTotal": 8 * 1024 * MIB, "MemAvailable": mem_avail}
            with mock.patch.object(r19c, "read_meminfo", return_value=mem), \
                    mock.patch.object(r19c, "disk_free_bytes",
                                      return_value=20 * 1024 * MIB), \
                    mock.patch.object(r19c, "read_psi",
                                      return_value={"some_avg10": 0.0}), \
                    mock.patch.object(r19c, "cgroup_v2_available",
                                      return_value=True), \
                    mock.patch.object(r19c, "delegated_memory_cgroup",
                                      return_value={"available": True}), \
                    mock.patch.object(r19c, "_select_staging_base",
                                      return_value={"base": "/var/tmp",
                                                    "filesystem": "btrfs",
                                                    "free_bytes": 20 * 1024 * MIB,
                                                    "min_free_bytes": 2 * 1024 * MIB,
                                                    "reason": None}), \
                    mock.patch.object(r19c.shutil, "which",
                                      return_value="/usr/bin/tool"):
                return r19c.preflight(fixture_bytes=fixture_bytes)
        below = run_preflight(400 * MIB, 0)
        self.assertTrue(below["blocked"])
        self.assertIn("host_mem_available_below_hard_floor", below["reasons"])
        tight = run_preflight(700 * MIB, 256 * MIB)
        self.assertTrue(tight["blocked"])
        self.assertIn("host_mem_available_below_fixture_headroom",
                      tight["reasons"])
        enough = run_preflight(900 * MIB, 256 * MIB)
        self.assertFalse(enough["blocked"], enough["reasons"])

    def test_preflight_blocks_when_staging_has_no_space(self):
        mem = {"MemTotal": 8 * 1024 * MIB, "MemAvailable": 6 * 1024 * MIB}
        with mock.patch.object(r19c, "read_meminfo", return_value=mem), \
                mock.patch.object(r19c, "disk_free_bytes",
                                  return_value=20 * 1024 * MIB), \
                mock.patch.object(r19c, "read_psi",
                                  return_value={"some_avg10": 0.0}), \
                mock.patch.object(r19c, "cgroup_v2_available",
                                  return_value=True), \
                mock.patch.object(r19c, "delegated_memory_cgroup",
                                  return_value={"available": True}), \
                mock.patch.object(r19c, "_select_staging_base",
                                  return_value={"base": None,
                                                "filesystem": None,
                                                "free_bytes": None,
                                                "min_free_bytes": 2 * 1024 * MIB,
                                                "reason": "host_staging_disk_free_below_min"}), \
                mock.patch.object(r19c.shutil, "which",
                                  return_value="/usr/bin/tool"):
            pf = r19c.preflight()
        self.assertTrue(pf["blocked"])
        self.assertIn("host_staging_disk_free_below_2gib", pf["reasons"])

    def test_dry_run_is_read_only(self):
        pf = {"blocked": True, "reasons": ["host_psi_high"]}
        buf = io.StringIO()
        with mock.patch.object(r19c, "preflight", return_value=pf), \
                contextlib.redirect_stdout(buf):
            rc = r19c.main(["--dry-run", "--blocks", "3"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["read_only"])
        self.assertFalse(payload["would_run"])
        self.assertEqual(payload["plan"]["blocks"], 3)
        self.assertEqual(payload["plan"]["execution_environment"], "real_host")
        self.assertTrue(payload["preflight"]["blocked"])


class R19CGuardTest(unittest.TestCase):
    def test_run_requires_owner_approval_before_anything(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = r19c.main(["--run",
                                "--out", out, "--workroot", tmp])
            self.assertEqual(rc, 2)
            self.assertIn("--owner-approved", err.getvalue())
            self.assertFalse(os.path.exists(out))

    def test_run_requires_out_workroot_commit_and_blocks_or_pilot(self):
        pf = {"blocked": False, "reasons": []}
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out")
            with mock.patch.object(r19c, "preflight", return_value=pf):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    rc = r19c.main(["--run", "--owner-approved",
                                    "--blocks", "9",
                                    "--out", out, "--workroot", tmp,
                                    "--commit", "abc"])
                self.assertEqual(rc, 2)
                self.assertIn("10 paired blocks", err.getvalue())
                self.assertFalse(os.path.exists(out))
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    rc = r19c.main(["--run", "--owner-approved",
                                    "--out", out, "--workroot", tmp])
                self.assertEqual(rc, 2)
                self.assertIn("--commit", err.getvalue())
                self.assertFalse(os.path.exists(out))

    def test_run_pilot_allows_smaller_block_count_without_benefit_claim(self):
        pf = {"blocked": False, "reasons": []}
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out")
            with mock.patch.object(r19c, "preflight", return_value=pf), \
                    mock.patch.object(r19c, "run_experiment") as run:
                rc = r19c.main(["--run", "--owner-approved", "--pilot",
                                "--blocks", "1", "--out", out,
                                "--workroot", tmp, "--commit", "abc"])
            self.assertEqual(rc, 0)
            run.assert_called_once()
            args, _cfg = run.call_args
            self.assertEqual(args[0].blocks, 1)
            self.assertEqual(args[0].image, "real-host")
            self.assertTrue(args[0].pilot)

    def test_run_pilot_refuses_ten_or_more_blocks(self):
        pf = {"blocked": False, "reasons": []}
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out")
            with mock.patch.object(r19c, "preflight", return_value=pf):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    rc = r19c.main(["--run", "--owner-approved", "--pilot",
                                    "--blocks", "10", "--out", out,
                                    "--workroot", tmp, "--commit", "abc"])
            self.assertEqual(rc, 2)
            self.assertIn("pilot requires fewer than 10 blocks",
                          err.getvalue())
            self.assertFalse(os.path.exists(out))

    def test_run_refuses_blocked_preflight(self):
        pf = {"blocked": True, "reasons": ["host_psi_high"]}
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out")
            err = io.StringIO()
            with mock.patch.object(r19c, "preflight", return_value=pf), \
                    contextlib.redirect_stderr(err):
                rc = r19c.main(["--run", "--owner-approved",
                                "--out", out, "--workroot", tmp,
                                "--commit", "abc"])
            self.assertEqual(rc, 2)
            self.assertIn("real_host_preflight_blocked", err.getvalue())
            self.assertFalse(os.path.exists(out))


class R19CAnalysisTest(unittest.TestCase):
    def test_empty_records_is_not_run(self):
        out = r19c.analyze([])
        self.assertEqual(out["verdict"], "NOT_RUN")
        self.assertIn("no_records", out["reasons"])
        self.assertFalse(out["claims"]["net_benefit_claimed"])

    def test_complete_benefit_with_safety_passes(self):
        records = make_records()
        out = r19c.analyze(records)
        self.assertEqual(out["verdict"], "PASS", out["reasons"])
        self.assertEqual(out["n_blocks"], 10)
        self.assertTrue(out["complete"])
        self.assertEqual(out["complete_blocks"], 10)
        for arm in ("quick", "smart"):
            verdict = out["arm_verdicts"][arm]
            self.assertEqual(verdict["verdict"], "PASS")
            self.assertTrue(verdict["benefit_supported_at_t1"])
            self.assertEqual(verdict["sustained_through"], "300")
            t1 = verdict["t1_mem_available_adjusted"]
            self.assertEqual(t1["n"], 10)
            self.assertIsNotNone(t1["mean"])
            self.assertIsNotNone(t1["ci95_low"])
            self.assertGreater(t1["ci95_low"], 0)
        self.assertTrue(out["claims"]["net_benefit_claimed"])
        self.assertFalse(out["claims"]["sustained_benefit_claimed"])
        self.assertEqual(out["per_block"][0]["block"], 0)
        self.assertEqual(out["action_summary"]["quick"][0]["accepted_bytes"],
                         10 * MIB)

    def test_pilot_analysis_never_claims_net_benefit(self):
        out = r19c.analyze(make_records(), pilot=True)
        self.assertEqual(out["verdict"], "INCONCLUSIVE")
        self.assertTrue(out["pilot"])
        self.assertIn("pilot_only_no_benefit_claim", out["reasons"])
        self.assertFalse(out["claims"]["net_benefit_claimed"])

    def test_analyze_cli_reads_pilot_meta(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "records.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"meta": {"pilot": True},
                           "records": make_records()}, f)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = r19c.main(["--analyze", path])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["pilot"])
        self.assertFalse(payload["claims"]["net_benefit_claimed"])

    def test_incomplete_blocks_are_inconclusive(self):
        out = r19c.analyze(make_records(blocks=9))
        self.assertEqual(out["verdict"], "INCONCLUSIVE")
        self.assertFalse(out["complete"])
        self.assertTrue(any("incomplete_blocks" in r for r in out["reasons"]))
        self.assertFalse(out["claims"]["net_benefit_claimed"])

    def test_missing_sample_keeps_invalid_record_and_is_inconclusive(self):
        records = make_records(missing=(0, "quick"))
        out = r19c.analyze(records)
        self.assertEqual(out["verdict"], "INCONCLUSIVE")
        self.assertFalse(out["complete"])
        self.assertTrue(out["invalid_samples"])
        self.assertEqual(out["invalid_samples"][0]["block"], 0)
        self.assertIn("missing_arm_sample_300",
                      out["invalid_samples"][0]["invalid_reasons"])

    def test_invalid_arm_is_retained_and_inconclusive(self):
        records = make_records(invalid=(0, "quick"))
        out = r19c.analyze(records)
        self.assertEqual(out["verdict"], "INCONCLUSIVE")
        self.assertTrue(out["invalid_samples"])
        self.assertIn("synthetic_invalid",
                      out["invalid_samples"][0]["invalid_reasons"])

    def test_safety_gate_violation_fails(self):
        records = make_records(quick_psi=20.0)
        out = r19c.analyze(records)
        self.assertEqual(out["verdict"], "FAIL")
        self.assertIn("safety_gate_violation", out["reasons"])
        self.assertEqual(out["arm_verdicts"]["quick"]["verdict"], "FAIL")
        self.assertTrue(out["arm_verdicts"]["quick"]["safety_violations"])
        self.assertFalse(out["claims"]["net_benefit_claimed"])

    def test_latency_and_error_gates_fail(self):
        records = make_records(quick_p95=20.0)
        out = r19c.analyze(records)
        self.assertEqual(out["verdict"], "FAIL")
        self.assertTrue(any("workload_p95" in v
                            for v in out["arm_verdicts"]["quick"]["safety_violations"]))
        records = make_records(quick_errors=1)
        out = r19c.analyze(records)
        self.assertEqual(out["verdict"], "FAIL")
        self.assertTrue(any("workload_errors" in v
                            for v in out["arm_verdicts"]["quick"]["safety_violations"]))

    def test_recorded_safety_stop_is_fail_even_if_samples_incomplete(self):
        records = make_records()
        for rec in records:
            if rec["arm"] == "quick" and rec["block"] == 0:
                rec["safety_stop"] = {"at": "30",
                                      "reasons": ["psi_some_avg10=20"]}
                rec["valid"] = False
                rec["invalid_reasons"] = ["safety_stop_30"]
                rec["samples"].pop("60", None)
                rec["samples"].pop("300", None)
                break
        out = r19c.analyze(records)
        self.assertEqual(out["verdict"], "FAIL")
        self.assertIn("safety_gate_violation", out["reasons"])
        self.assertEqual(out["arm_verdicts"]["quick"]["verdict"], "FAIL")

    def test_benefit_indistinguishable_from_drift_is_inconclusive(self):
        records = make_records(quick_gain=0, smart_gain=0)
        out = r19c.analyze(records)
        self.assertEqual(out["verdict"], "INCONCLUSIVE")
        self.assertIn("benefit_not_distinguishable_from_drift", out["reasons"])
        self.assertFalse(out["claims"]["net_benefit_claimed"])

    def test_scope_mechanism_endpoint_is_separate_from_host_benefit(self):
        records = make_records(quick_gain=0, smart_gain=0)
        for rec in records:
            if rec["arm"] in ("quick", "smart"):
                for key in ("t1", "30", "60", "300"):
                    rec["samples"][key]["scope"]["file"] = 192 * MIB
        out = r19c.analyze(records)
        self.assertEqual(out["verdict"], "INCONCLUSIVE")
        self.assertTrue(out["mechanism_supported"])
        self.assertEqual(out["mechanism_verdict"], "PASS")
        self.assertFalse(out["claims"]["net_benefit_claimed"])
        self.assertTrue(out["claims"]["scope_file_reduction_claimed"])
        for arm in ("quick", "smart"):
            verdict = out["arm_verdicts"][arm]
            self.assertTrue(verdict["scope_reduction_supported"])
            self.assertEqual(verdict["mechanism_verdict"], "PASS")
            self.assertLessEqual(verdict["t1_scope_file_adjusted"]["mean"],
                                 -64 * MIB)
            self.assertLess(verdict["t1_scope_file_adjusted"]["ci95_high"], 0)

    def test_mechanism_endpoint_requires_scope_reduction_in_both_arms(self):
        records = make_records(quick_gain=0, smart_gain=0)
        for rec in records:
            if rec["arm"] == "quick":
                for key in ("t1", "30", "60", "300"):
                    rec["samples"][key]["scope"]["file"] = 192 * MIB
        out = r19c.analyze(records)
        self.assertEqual(out["verdict"], "INCONCLUSIVE")
        self.assertFalse(out["mechanism_supported"])
        self.assertEqual(out["mechanism_verdict"], "INCONCLUSIVE")
        self.assertTrue(out["arm_verdicts"]["quick"]["scope_reduction_supported"])
        self.assertFalse(out["arm_verdicts"]["smart"]["scope_reduction_supported"])
        self.assertFalse(out["claims"]["scope_file_reduction_claimed"])

    def test_mechanism_endpoint_ignores_common_scope_drift(self):
        records = make_records(quick_gain=0, smart_gain=0)
        for rec in records:
            for key in ("t1", "30", "60", "300"):
                rec["samples"][key]["scope"]["file"] = 192 * MIB
        out = r19c.analyze(records)
        self.assertFalse(out["mechanism_supported"])
        self.assertEqual(out["mechanism_verdict"], "INCONCLUSIVE")
        self.assertFalse(out["claims"]["scope_file_reduction_claimed"])

    def test_mechanism_endpoint_fails_on_safety_violation(self):
        records = make_records(quick_gain=0, smart_gain=0, quick_psi=20.0)
        for rec in records:
            if rec["arm"] in ("quick", "smart"):
                for key in ("t1", "30", "60", "300"):
                    rec["samples"][key]["scope"]["file"] = 192 * MIB
        out = r19c.analyze(records)
        self.assertEqual(out["verdict"], "FAIL")
        self.assertEqual(out["mechanism_verdict"], "FAIL")
        self.assertFalse(out["mechanism_supported"])
        self.assertFalse(out["claims"]["scope_file_reduction_claimed"])

    def test_one_supported_arm_is_partial_inconclusive(self):
        records = make_records(quick_gain=20, smart_gain=0)
        out = r19c.analyze(records)
        self.assertEqual(out["verdict"], "INCONCLUSIVE")
        self.assertIn("partial_arm_support", out["reasons"])

    def test_missing_metric_is_inconclusive(self):
        records = make_records()
        for rec in records:
            if rec["arm"] == "quick":
                rec["samples"]["t1"]["workload"].pop("p95_ms", None)
                break
        out = r19c.analyze(records)
        self.assertEqual(out["verdict"], "INCONCLUSIVE")
        self.assertFalse(out["complete"])

    def test_control_safety_stop_forces_fail(self):
        records = make_records()
        ctrl = next(r for r in records
                    if r["arm"] == "control" and r["block"] == 0)
        ctrl["safety_stop"] = {"source": "host", "at": "during_30",
                               "reasons": ["psi_some_avg10=12"]}
        ctrl["valid"] = False
        ctrl["invalid_reasons"] = ["safety_stop_during_30"]
        out = r19c.analyze(records)
        self.assertEqual(out["verdict"], "FAIL")
        self.assertIn("safety_gate_violation", out["reasons"])
        self.assertTrue(out["safety_fail"])
        self.assertTrue(out["global_safety_stops"])
        self.assertEqual(out["global_safety_stops"][0]["arm"], "control")

    def test_control_host_io_violation_invalidates_block(self):
        records = make_records()
        ctrl = next(r for r in records
                    if r["arm"] == "control" and r["block"] == 0)
        ctrl["samples"]["t1"]["host"]["refault_file"] = 10000
        out = r19c.analyze(records)
        self.assertEqual(out["verdict"], "INCONCLUSIVE")
        self.assertEqual(out["complete_blocks"], 9)
        invalid = [i for i in out["invalid_samples"] if i["block"] == 0]
        self.assertTrue(invalid)
        self.assertTrue(any(
            "control_host_io_violation" in reason
            for item in invalid for reason in item["invalid_reasons"]))
        self.assertFalse(out["claims"]["net_benefit_claimed"])

    def test_control_invalidation_keeps_treatment_safety_failure(self):
        records = make_records(blocks=11)
        ctrl = next(r for r in records
                    if r["arm"] == "control" and r["block"] == 0)
        ctrl["samples"]["t1"]["host"]["refault_file"] = 10000
        quick = next(r for r in records
                     if r["arm"] == "quick" and r["block"] == 0)
        for label in ("t1", "30", "60", "300"):
            quick["samples"][label]["host"]["psi_some_avg10"] = 20.0
        out = r19c.analyze(records)
        self.assertEqual(out["verdict"], "FAIL")
        self.assertTrue(out["safety_fail"])
        self.assertTrue(any(
            "psi_some_avg10" in violation
            for violation in out["arm_verdicts"]["quick"]["safety_violations"]))
        self.assertFalse(out["claims"]["net_benefit_claimed"])

    def test_cli_classification_separates_fatal_refused_and_no_action(self):
        ok = r19c.classify_cli_result(0, {
            "status": 0, "stop": "none", "batches": 1,
            "requested_bytes": 100, "accepted_bytes": 50})
        self.assertTrue(ok["valid"])
        self.assertFalse(ok["fatal"])
        self.assertFalse(ok["no_action"])
        fatal = r19c.classify_cli_result(0, {
            "status": 0, "stop": "refault", "batches": 1,
            "requested_bytes": 100, "accepted_bytes": 50})
        self.assertFalse(fatal["valid"])
        self.assertTrue(fatal["fatal"])
        self.assertIn("cli_safety_stop:refault", fatal["reasons"])
        error = r19c.classify_cli_result(0, {
            "status": 4, "stop": "error", "batches": 0})
        self.assertTrue(error["fatal"])
        stopped = r19c.classify_cli_result(0, {
            "status": 2, "stop": "cancelled", "batches": 0})
        self.assertTrue(stopped["fatal"])
        self.assertFalse(stopped["valid"])
        crashed = r19c.classify_cli_result(1, None)
        self.assertTrue(crashed["fatal"])
        busy = r19c.classify_cli_result(1, {
            "status": 3, "stop": "busy", "batches": 0,
            "requested_bytes": 0, "accepted_bytes": 0})
        self.assertFalse(busy["fatal"])
        self.assertTrue(busy["no_action"])
        self.assertFalse(busy["valid"])
        rc_error = r19c.classify_cli_result(1, {
            "status": 0, "stop": "none", "batches": 1,
            "requested_bytes": 100, "accepted_bytes": 50})
        self.assertTrue(rc_error["fatal"])
        refused = r19c.classify_cli_result(0, {
            "status": 3, "stop": "refused", "batches": 0})
        self.assertFalse(refused["fatal"])
        self.assertTrue(refused["no_action"])
        noop = r19c.classify_cli_result(0, {
            "status": 0, "stop": "no_target", "batches": 0,
            "requested_bytes": 0, "accepted_bytes": 0})
        self.assertTrue(noop["no_action"])
        self.assertFalse(noop["fatal"])
        zero_acc = r19c.classify_cli_result(0, {
            "status": 0, "stop": "none", "batches": 1,
            "requested_bytes": 100, "accepted_bytes": 0})
        self.assertTrue(zero_acc["no_action"])
        self.assertFalse(zero_acc["fatal"])

    def test_real_host_analysis_ignores_host_background_and_keeps_workload_gates(self):
        records = make_records()
        for rec in records:
            for label in ("t1", "30", "60", "300"):
                sample = rec["samples"].get(label)
                if not sample:
                    continue
                sample["host"]["psi_some_avg10"] = 25.0
                sample["host"]["psi_full_avg10"] = 12.0
                sample["host"]["refault_file"] = 100000
                sample["host"]["refault_anon"] = 100000
                sample["host"]["pswpin"] = 30000
                sample["host"]["pswpout"] = 30000
        out = r19c.analyze(records, {"real_host": True})
        self.assertEqual(out["verdict"], "PASS", out["reasons"])
        self.assertTrue(out["real_host"])
        self.assertEqual(out["host_background_policy"],
                         "recorded_and_control_adjusted_not_a_blocking_gate")
        self.assertTrue(out["claims"]["net_benefit_claimed"])
        bad = make_records(quick_p95=20.0)
        out = r19c.analyze(bad, {"real_host": True})
        self.assertEqual(out["verdict"], "FAIL")
        self.assertTrue(any("workload_p95" in v
                            for v in out["arm_verdicts"]["quick"]["safety_violations"]))

    def test_real_host_safety_gate_skips_psi_but_keeps_mem_available_floor(self):
        cfg = r19c.merge_cfg({"real_host": True})
        base = sample(0.0, mem_available=1024 * MIB, psi_some=25.0,
                      psi_full=12.0)
        probe = sample(10.0, mem_available=1024 * MIB, psi_some=25.0,
                       psi_full=12.0)
        self.assertEqual(r19c._safety_gate(probe, base, cfg), [])
        low = sample(10.0, mem_available=100 * MIB, psi_some=25.0,
                     psi_full=12.0)
        reasons = r19c._safety_gate(low, base, cfg)
        self.assertTrue(any("mem_available" in r for r in reasons), reasons)

    def test_runtime_gate_real_host_skips_host_io_and_checks_scope_refault(self):
        cfg = r19c.merge_cfg({"real_host": True})
        base = {
            "monotonic": 0.0,
            "host": {"refault_file": 0, "refault_anon": 0,
                     "pswpin": 0, "pswpout": 0},
            "scope": {"workingset_refault_file": 0,
                      "workingset_refault_anon": 0},
            "workload": {"p95_ms": 2.0, "errors": 0},
        }
        probe = {
            "monotonic": 10.0,
            "host": {"refault_file": 1000, "refault_anon": 1000,
                     "pswpin": 30000, "pswpout": 30000},
            "scope": {"workingset_refault_file": 1000,
                      "workingset_refault_anon": 1000},
            "workload": {"p95_ms": 2.0, "errors": 0},
        }
        reasons = r19c._runtime_gate(probe, base, base, cfg)
        self.assertFalse(any(r.startswith("refault_file_rate")
                             for r in reasons), reasons)
        self.assertFalse(any(r.startswith("pswpin_rate")
                             for r in reasons), reasons)
        self.assertTrue(any(r.startswith("scope_refault_file_rate")
                            for r in reasons), reasons)
        self.assertTrue(any(r.startswith("scope_refault_anon_rate")
                            for r in reasons), reasons)
        short_base = {
            "monotonic": 0.0,
            "scope": {"workingset_refault_file": 0,
                      "workingset_refault_anon": 0},
            "workload": {"p95_ms": 2.0, "errors": 0},
        }
        short_probe = {
            "monotonic": 0.36,
            "scope": {"workingset_refault_file": 45,
                      "workingset_refault_anon": 0},
            "workload": {"p95_ms": 2.0, "errors": 0},
        }
        self.assertEqual(r19c._runtime_gate(
            short_probe, short_base, short_base, cfg), [])
        big_probe = {
            "monotonic": 5.0,
            "scope": {"workingset_refault_file": 1000,
                      "workingset_refault_anon": 0},
            "workload": {"p95_ms": 2.0, "errors": 0},
        }
        big_reasons = r19c._runtime_gate(
            big_probe, short_base, short_base, cfg)
        self.assertTrue(any(r.startswith("scope_refault_file_rate")
                            for r in big_reasons), big_reasons)
        burst_base = {
            "monotonic": 0.0,
            "scope": {"workingset_refault_file": 9899,
                      "workingset_refault_anon": 0},
            "workload": {"p95_ms": 2.0, "errors": 0},
        }
        burst_probe = {
            "monotonic": 0.5,
            "scope": {"workingset_refault_file": 9987,
                      "workingset_refault_anon": 0},
            "workload": {"p95_ms": 2.0, "errors": 0},
        }
        self.assertEqual(r19c._runtime_gate(
            burst_probe, burst_base, burst_base, cfg,
            scope_baseline=burst_base), [])
        sustained = {
            "monotonic": 30.0,
            "scope": {"workingset_refault_file": 11899,
                      "workingset_refault_anon": 0},
            "workload": {"p95_ms": 2.0, "errors": 0},
        }
        sustained_reasons = r19c._runtime_gate(
            sustained, burst_base, burst_probe, cfg,
            scope_baseline=burst_base)
        self.assertTrue(any(r.startswith("scope_refault_file_rate")
                            for r in sustained_reasons), sustained_reasons)
        missing = {
            "monotonic": 0.36,
            "scope": {},
            "workload": {"p95_ms": 2.0, "errors": 0},
        }
        missing_reasons = r19c._runtime_gate(
            missing, short_base, short_base, cfg)
        self.assertTrue(any(r.startswith("scope_refault_telemetry_missing")
                            for r in missing_reasons), missing_reasons)
        reset_base = {
            "monotonic": 0.0,
            "scope": {"workingset_refault_file": 100,
                      "workingset_refault_anon": 100},
            "workload": {"p95_ms": 2.0, "errors": 0},
        }
        reset_probe = {
            "monotonic": 0.36,
            "scope": {"workingset_refault_file": 50,
                      "workingset_refault_anon": 100},
            "workload": {"p95_ms": 2.0, "errors": 0},
        }
        reset_reasons = r19c._runtime_gate(
            reset_probe, reset_base, reset_base, cfg)
        self.assertTrue(any(r.startswith("scope_refault_file_reset")
                            for r in reset_reasons), reset_reasons)

    def test_run_arm_refuses_low_memory_before_starting_workload(self):
        cfg = r19c.merge_cfg({"real_host": True})
        plan = r19c.make_plan(blocks=1)
        with mock.patch.object(r19c, "read_meminfo",
                               return_value={"MemAvailable": 100 * MIB}), \
                mock.patch.object(r19c, "start_workload") as start:
            rec = r19c.run_arm(0, "quick", None, cfg, plan)
        start.assert_not_called()
        self.assertFalse(rec["valid"])
        self.assertEqual(rec["safety_stop"]["at"], "before_start")
        self.assertIn("host_mem_available_prestart", rec["invalid_reasons"])

    def test_action_target_uses_live_mem_available_above_t0(self):
        self.assertEqual(r19c._action_target_available(
            100 * MIB, 120 * MIB, 32 * MIB), 152 * MIB)
        self.assertEqual(r19c._action_target_available(
            100 * MIB, 80 * MIB, 32 * MIB), 132 * MIB)
        self.assertEqual(r19c._action_target_available(
            100 * MIB, None, 32 * MIB), 132 * MIB)

    def test_wait_file_reports_low_memory_during_initialization(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(r19c, "read_meminfo",
                                  return_value={"MemAvailable": 100 * MIB}):
            status = r19c._wait_file(
                os.path.join(tmp, "missing"), 1.0, None,
                min_mem_available=512 * MIB)
        self.assertEqual(status, "low_mem")

    def test_runtime_gate_detects_refault_swap_latency_and_errors(self):
        cfg = r19c.merge_cfg()
        base = {
            "monotonic": 0.0,
            "host": {"refault_file": 0, "refault_anon": 0,
                     "pswpin": 0, "pswpout": 0},
            "workload": {"p95_ms": 2.0, "errors": 0},
        }
        probe = {
            "monotonic": 10.0,
            "host": {"refault_file": 1000, "refault_anon": 1000,
                     "pswpin": 30000, "pswpout": 30000},
            "workload": {"p95_ms": 20.0, "errors": 1},
        }
        reasons = r19c._runtime_gate(probe, base, base, cfg)
        joined = " ".join(reasons)
        self.assertIn("refault_file_rate", joined)
        self.assertIn("refault_anon_rate", joined)
        self.assertIn("pswpin_rate", joined)
        self.assertIn("pswpout_rate", joined)
        self.assertIn("workload_p95_increase_ms", joined)
        self.assertIn("workload_errors_increase", joined)
        control_reasons = r19c._runtime_gate(
            probe, base, base, cfg, include_host_io=False)
        control_joined = " ".join(control_reasons)
        self.assertNotIn("refault_file_rate", control_joined)
        self.assertNotIn("pswpin_rate", control_joined)
        self.assertIn("workload_p95_increase_ms", control_joined)

    def test_window_latency_filters_old_samples_and_requires_freshness(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "latency.jsonl")
            with open(path, "w", encoding="ascii") as f:
                for t, ms, ok in ((0.0, 1.0, True), (1.0, 2.0, True),
                                  (2.0, 4.0, True), (4.0, None, False),
                                  (5.0, 6.0, True)):
                    f.write(json.dumps({"t": t, "ms": ms, "ok": ok}) + "\n")
            got = r19c._read_window_latency(path, 1.5, 5.5)
            self.assertEqual(got["n"], 3)
            self.assertEqual(got["ok"], 2)
            self.assertEqual(got["errors"], 1)
            self.assertAlmostEqual(got["p95_ms"], 5.9, places=6)
            self.assertEqual(got["last_monotonic"], 5.0)
            empty = r19c._read_window_latency(path, 6.0, 7.0)
            self.assertEqual(empty["n"], 0)
            self.assertIsNone(empty["p95_ms"])

    def test_neutral_path_check_rejects_protected_tokens(self):
        self.assertTrue(r19c._has_protected_token(
            "/tmp/memreduct-linux-zamak/scripts/r19c_workload.py"))
        self.assertTrue(r19c._has_protected_token("/home/u/.capy/work/x"))
        self.assertFalse(r19c._has_protected_token("/tmp/r19c-arm-abc/probe.py"))
        staged = r19c._neutral_workload_root()
        try:
            self.assertFalse(r19c._has_protected_token(staged))
            self.assertNotEqual(r19c._filesystem_type(staged), "tmpfs")
        finally:
            import shutil
            shutil.rmtree(staged, ignore_errors=True)

    def test_neutral_staging_falls_back_when_workroot_is_small(self):
        workroot = tempfile.mkdtemp(prefix="r19c-small-", dir="/var/tmp")
        staged = None
        try:
            def free(path):
                return 1 * MIB if path == workroot else 20 * 1024 * MIB
            with mock.patch.object(r19c, "disk_free_bytes", side_effect=free):
                staged = r19c._neutral_workload_root(
                    workroot, min_free_bytes=2 * MIB)
            self.assertFalse(staged.startswith(workroot + os.sep))
        finally:
            import shutil
            shutil.rmtree(workroot, ignore_errors=True)
            if staged:
                shutil.rmtree(staged, ignore_errors=True)

    def test_neutral_staging_retries_protected_random_suffix(self):
        tmp = None
        for _ in range(20):
            cand = tempfile.mkdtemp(prefix="r19c-safe-", dir="/var/tmp")
            if not r19c._has_protected_token(cand):
                tmp = cand
                break
            import shutil
            shutil.rmtree(cand, ignore_errors=True)
        self.assertIsNotNone(tmp)
        try:
            bad = os.path.join(tmp, "r19c-arm-mrl12345")
            good = os.path.join(tmp, "r19c-arm-safe123")
            os.makedirs(bad)
            os.makedirs(good)
            selected = {"base": tmp, "filesystem": "ext4",
                        "free_bytes": 20 * 1024 * MIB,
                        "min_free_bytes": 1, "reason": None}
            with mock.patch.object(r19c, "_select_staging_base",
                                   return_value=selected), \
                    mock.patch.object(r19c.tempfile, "mkdtemp",
                                      side_effect=[bad, good]):
                got = r19c._neutral_workload_root(tmp, min_free_bytes=1)
            self.assertEqual(got, good)
            self.assertFalse(os.path.exists(bad))
        finally:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)

    def test_analyze_cli_reads_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "records.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"records": make_records()}, f)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = r19c.main(["--analyze", path])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["verdict"], "PASS")

    def test_write_outputs_and_manifest(self):
        records = make_records()
        analysis = r19c.analyze(records)
        plan = r19c.make_plan(blocks=10)
        with tempfile.TemporaryDirectory() as tmp:
            files = r19c.write_outputs(tmp, plan, records, analysis,
                                       {"kernel": "test"})
            self.assertEqual(set(files), {
                "plan.json", "records.json", "analysis.json", "samples.csv"})
            manifest = pathlib.Path(tmp, "manifest.sha256").read_text().splitlines()
            self.assertEqual(len(manifest), 4)
            for line in manifest:
                digest, name = line.split("  ", 1)
                h = hashlib.sha256(pathlib.Path(tmp, name).read_bytes()).hexdigest()
                self.assertEqual(digest, h)
            header = pathlib.Path(tmp, "samples.csv").read_text().splitlines()[0]
            self.assertEqual(header, "block,arm,label,metric,value")


class R19CWorkloadTest(unittest.TestCase):
    def test_small_workload_writes_ready_progress_and_final_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            ready = os.path.join(tmp, "ready.json")
            progress = os.path.join(tmp, "progress.json")
            out = os.path.join(tmp, "workload.json")
            samples = os.path.join(tmp, "latency.jsonl")
            r = subprocess.run([
                sys.executable, str(ROOT / "scripts" / "r19c_workload.py"),
                "--workdir", os.path.join(tmp, "work"),
                "--ready-file", ready, "--progress-file", progress,
                "--out", out, "--samples-file", samples,
                "--cold-mib", "1", "--hot-mib", "1",
                "--anon-mib", "1", "--duration", "0.3", "--probe-bytes", "4096",
                "--request-interval-ms", "1", "--progress-interval-s", "0.1",
            ], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(os.path.exists(ready))
            self.assertTrue(os.path.exists(progress))
            self.assertTrue(os.path.exists(out))
            self.assertTrue(os.path.exists(samples))
            final = json.loads(pathlib.Path(out).read_text())
            self.assertEqual(final["errors"], 0)
            self.assertTrue(final["verify"]["ok"])
            self.assertGreater(final["completed_requests"], 0)
            self.assertIsNotNone(final["latency"]["p95_ms"])
            self.assertEqual(final["fixture"]["cold_mib"], 1)
            self.assertEqual(final["samples_file"], samples)
            lines = pathlib.Path(samples).read_text().splitlines()
            self.assertGreater(len(lines), 0)
            first = json.loads(lines[0])
            self.assertIn("t", first)
            self.assertIn("ms", first)
            self.assertIn("ok", first)
            self.assertFalse(final["fixture"]["hot_mlock_requested"])
            self.assertFalse(final["fixture"]["hot_mlock_applied"])

    def test_workload_mlock_hot_locks_fixture_when_requested(self):
        import resource
        soft, _hard = resource.getrlimit(resource.RLIMIT_MEMLOCK)
        if soft != resource.RLIM_INFINITY and soft < 2 * 1024 * 1024:
            self.skipTest("RLIMIT_MEMLOCK is below the 1 MiB fixture")
        with tempfile.TemporaryDirectory() as tmp:
            ready = os.path.join(tmp, "ready.json")
            progress = os.path.join(tmp, "progress.json")
            out = os.path.join(tmp, "workload.json")
            samples = os.path.join(tmp, "latency.jsonl")
            r = subprocess.run([
                sys.executable, str(ROOT / "scripts" / "r19c_workload.py"),
                "--workdir", os.path.join(tmp, "work"),
                "--ready-file", ready, "--progress-file", progress,
                "--out", out, "--samples-file", samples,
                "--cold-mib", "1", "--hot-mib", "1", "--mlock-hot",
                "--anon-mib", "1", "--duration", "0.3", "--probe-bytes", "4096",
                "--request-interval-ms", "1", "--progress-interval-s", "0.1",
            ], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
            final = json.loads(pathlib.Path(out).read_text())
            self.assertTrue(final["verify"]["ok"])
            self.assertTrue(final["fixture"]["hot_mlock_requested"])
            self.assertTrue(final["fixture"]["hot_mlock_applied"])


if __name__ == "__main__":
    unittest.main()
