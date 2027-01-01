import contextlib
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import r20_anon_paired_experiment as r20  # noqa: E402

MIB = 1024 * 1024


def sample(mono, mem_available=100 * MIB, scope_anon=64 * MIB,
           scope_inactive_anon=64 * MIB, scope_active_anon=0,
           scope_swap_current=32 * MIB, scope_file=4096,
           scope_refault_anon=0, p95=2.0, errors=0):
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
            "psi_some_avg10": 0.1,
            "psi_full_avg10": 0.0,
            "psi_some_total": 1000 + mono * 10,
            "psi_full_total": 500 + mono * 5,
            "pswpin": 100,
            "pswpout": 200,
            "refault_file": 1000,
            "refault_anon": 500,
            "swap_used": 10 * MIB,
            "zram_orig": 8 * MIB,
            "zram_compr": 4 * MIB,
            "zram_used": 5 * MIB,
        },
        "scope": {
            "file": scope_file,
            "inactive_file": 0,
            "active_file": 0,
            "anon": scope_anon,
            "inactive_anon": scope_inactive_anon,
            "active_anon": scope_active_anon,
            "current": scope_anon + scope_swap_current + scope_file,
            "swap_current": scope_swap_current,
            "workingset_refault_file": 0,
            "workingset_refault_anon": scope_refault_anon,
        },
        "workload": {
            "requests": 100 + int(mono),
            "errors": errors,
            "p50_ms": p95 / 2,
            "p95_ms": p95,
            "p99_ms": p95 * 1.5,
            "max_ms": p95 * 2,
        },
    }


def make_record(block, arm, mem_gain_mib=0, anon_reduction_mib=0,
                valid=True, safety_stop=None, pilot_priming=True):
    if arm == "control":
        values = {
            "t0": sample(0.0),
            "t1": sample(10.0),
            "30": sample(40.0),
            "60": sample(70.0),
            "300": sample(310.0),
        }
    else:
        values = {
            "t0": sample(0.0),
            "t1": sample(10.0,
                          mem_available=(100 + mem_gain_mib) * MIB,
                          scope_anon=(64 - anon_reduction_mib) * MIB,
                          scope_inactive_anon=(64 - anon_reduction_mib) * MIB,
                          scope_swap_current=(32 + anon_reduction_mib) * MIB),
            "30": sample(40.0,
                         mem_available=(100 + mem_gain_mib) * MIB,
                         scope_anon=(64 - anon_reduction_mib) * MIB,
                         scope_inactive_anon=(64 - anon_reduction_mib) * MIB,
                         scope_swap_current=(32 + anon_reduction_mib) * MIB),
            "60": sample(70.0,
                         mem_available=(100 + mem_gain_mib) * MIB,
                         scope_anon=(64 - anon_reduction_mib) * MIB,
                         scope_inactive_anon=(64 - anon_reduction_mib) * MIB,
                         scope_swap_current=(32 + anon_reduction_mib) * MIB),
            "300": sample(310.0,
                          mem_available=(100 + mem_gain_mib) * MIB,
                          scope_anon=(64 - anon_reduction_mib) * MIB,
                          scope_inactive_anon=(64 - anon_reduction_mib) * MIB,
                          scope_swap_current=(32 + anon_reduction_mib) * MIB),
        }
    record = {
        "block": block,
        "arm": arm,
        "unit": f"app-r20-anon-test-{block}-{arm}.scope",
        "scope_rel": "app-r20-anon-test.scope",
        "ready": {"fixture": {"anon_mib": 96}},
        "valid": valid,
        "invalid_reasons": [] if valid else ["test_invalid"],
        "safety_stop": safety_stop,
        "samples": values,
        "action": None,
        "workload": {"verify": {"ok": True}},
        "comparability": {"comparable": True, "reasons": []},
        "no_action": False,
        "priming": {
            "method": "scope_memory_high_then_max",
            "high_written": True,
            "max_restored": True,
            "ok": True,
        } if pilot_priming else None,
    }
    if arm == "control":
        record["action"] = {"kind": "none", "rc": 0, "duration_s": 1.0}
    else:
        result = {
            "status": 1,
            "stop": "budget_spent",
            "anon_policy": "opt_in",
            "allow_anon": 1,
            "requested_bytes": 64 * MIB,
            "accepted_bytes": 32 * MIB,
            "observed_anon_bytes": 32 * MIB,
            "batches": 2,
            "scope_anon_delta_bytes": -32 * MIB,
            "scope_swap_delta_bytes": 32 * MIB,
            "candidate_audit": [{
                "scope": "app-r20-anon-test.scope",
                "eligible": 1,
                "phase": "anon",
                "reason": "ok",
            }],
            "batch_records": [{
                "scope": "app-r20-anon-test.scope",
                "requested_bytes": 16 * MIB,
            }],
        }
        record["action"] = {
            "kind": "cli",
            "mode": "smart_anon",
            "rc": 0,
            "duration_s": 0.5,
            "result": result,
            "classification": r20.classify_cli_result(0, result),
            "stderr": "",
            "attempts": [],
        }
    return record


def paired_records(blocks, mem_gain_mib=10, anon_reduction_mib=32):
    records = []
    for block in range(blocks):
        records.append(make_record(block, "control"))
        records.append(make_record(block, "anon",
                                   mem_gain_mib=mem_gain_mib,
                                   anon_reduction_mib=anon_reduction_mib))
    return records


class R20PlanAndGuardTest(unittest.TestCase):
    def test_plan_is_read_only_and_declares_anon_pairing(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = r20.main(["--plan"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["read_only"])
        plan = payload["plan"]
        self.assertEqual(plan["arms"], ["control", "anon"])
        self.assertEqual(plan["protocol_version"], "R20-anon-paired-v1")
        self.assertTrue(plan["action"]["allow_anon"])
        self.assertFalse(plan["action"]["no_anon"])
        self.assertIn("--allow-anon", plan["action"]["anon"])
        self.assertEqual(plan["fixture"]["prime"]["high_mib"], 80)
        self.assertEqual(plan["fixture"]["prime"]["restore_high"], "max")
        self.assertFalse(plan["claims"]["net_benefit"])
        self.assertIn("no global drop_caches",
                      " ".join(plan["safety_boundaries"]))
        self.assertIn("memory.high", " ".join(plan["safety_boundaries"]))

    def test_dry_run_is_read_only(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = r20.main(["--dry-run"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["dry_run"])
        self.assertTrue(payload["read_only"])
        self.assertFalse(payload["would_run"])

    def test_run_requires_owner_approval_and_explicit_paths(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = r20.main(["--run"])
        self.assertEqual(rc, 2)
        self.assertIn("owner-approved", err.getvalue())
        with tempfile.TemporaryDirectory() as tmp:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = r20.main(["--run", "--owner-approved", "--out", tmp])
            self.assertEqual(rc, 2)
            self.assertIn("--out and --workroot", err.getvalue())
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = r20.main(["--run", "--owner-approved", "--out", tmp,
                               "--workroot", tmp, "--cli", "/bin/true"])
            self.assertEqual(rc, 2)
            self.assertIn("--commit", err.getvalue())

    def test_run_refuses_non_executable_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = r20.main(["--run", "--owner-approved", "--out",
                               os.path.join(tmp, "out"), "--workroot", tmp,
                               "--commit", "abc",
                               "--cli", os.path.join(tmp, "missing")])
            self.assertEqual(rc, 2)
            self.assertIn("executable file", err.getvalue())

    def test_run_refuses_blocked_preflight_without_creating_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out")
            pf = {"blocked": True, "reasons": ["host_mem_available"]}
            err = io.StringIO()
            with mock.patch.object(r20, "preflight", return_value=pf), \
                    contextlib.redirect_stderr(err):
                rc = r20.main(["--run", "--owner-approved", "--out", out,
                               "--workroot", tmp, "--commit", "abc",
                               "--cli", "/bin/true"])
            self.assertEqual(rc, 2)
            self.assertIn("real_host_preflight_blocked", err.getvalue())
            self.assertFalse(os.path.exists(out))

    def test_run_refuses_pilot_block_count_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = r20.main(["--run", "--owner-approved", "--out", out,
                               "--workroot", tmp, "--commit", "abc",
                               "--cli", "/bin/true", "--blocks", "3"])
            self.assertEqual(rc, 2)
            self.assertIn("at least 10 paired blocks", err.getvalue())
            self.assertFalse(os.path.exists(out))
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = r20.main(["--run", "--owner-approved", "--out", out,
                               "--workroot", tmp, "--commit", "abc",
                               "--cli", "/bin/true", "--blocks", "10",
                               "--pilot"])
            self.assertEqual(rc, 2)
            self.assertIn("--pilot requires fewer than 10 blocks",
                          err.getvalue())
            self.assertFalse(os.path.exists(out))


class R20PrimingTest(unittest.TestCase):
    def _fake_cgroup(self, root, inactive_anon, anon):
        os.makedirs(root, exist_ok=True)
        with open(os.path.join(root, "memory.stat"), "w", encoding="ascii") as f:
            f.write(f"anon {anon}\n")
            f.write(f"inactive_anon {inactive_anon}\n")
            f.write(f"active_anon 0\n")
            f.write("file 4096\n")
        with open(os.path.join(root, "memory.swap.current"), "w",
                  encoding="ascii") as f:
            f.write(str(32 * MIB))
        with open(os.path.join(root, "memory.high"), "w",
                  encoding="ascii") as f:
            f.write("max")

    def test_prime_writes_high_and_restores_max(self):
        fixture = {
            "prime": {
                "high_mib": 64,
                "min_inactive_anon_mib": 48,
                "timeout_s": 1.0,
            }
        }
        with tempfile.TemporaryDirectory() as tmp:
            self._fake_cgroup(tmp, 64 * MIB, 64 * MIB)
            info = r20.prime_inactive_anon(tmp, fixture)
            self.assertTrue(info["ok"], info)
            self.assertTrue(info["high_written"])
            self.assertTrue(info["max_restored"])
            self.assertEqual(info["after"]["inactive_anon"], 64 * MIB)
            with open(os.path.join(tmp, "memory.high"),
                      encoding="ascii") as f:
                self.assertEqual(f.read(), "max")

    def test_prime_failure_still_restores_max(self):
        fixture = {
            "prime": {
                "high_mib": 64,
                "min_inactive_anon_mib": 48,
                "timeout_s": 0.05,
            }
        }
        with tempfile.TemporaryDirectory() as tmp:
            self._fake_cgroup(tmp, 1 * MIB, 64 * MIB)
            info = r20.prime_inactive_anon(tmp, fixture)
            self.assertFalse(info["ok"])
            self.assertIn("inactive_anon_below_threshold", info["reason"])
            self.assertTrue(info["max_restored"])
            with open(os.path.join(tmp, "memory.high"),
                      encoding="ascii") as f:
                self.assertEqual(f.read(), "max")


class R20ClassificationAndAnalysisTest(unittest.TestCase):
    def test_classify_cli_result_handles_anon_safety_and_refusal_stops(self):
        parsed = {
            "status": 4,
            "stop": "refault_high",
            "batches": 1,
            "requested_bytes": 16 * MIB,
            "accepted_bytes": 16 * MIB,
        }
        out = r20.classify_cli_result(0, parsed)
        self.assertFalse(out["valid"])
        self.assertTrue(out["fatal"])
        self.assertIn("cli_safety_stop:refault_high", out["reasons"])
        refused = r20.classify_cli_result(0, {"status": 3, "stop": "no_anon"})
        self.assertFalse(refused["valid"])
        self.assertTrue(refused["no_action"])
        self.assertIn("cli_refused:no_anon", refused["reasons"])
        ok = r20.classify_cli_result(0, {
            "status": 1, "stop": "budget_spent", "batches": 2,
            "requested_bytes": 32 * MIB, "accepted_bytes": 32 * MIB,
        })
        self.assertTrue(ok["valid"])
        self.assertFalse(ok["fatal"])

    def test_analyze_empty_is_not_run(self):
        out = r20.analyze([], {"real_host": True})
        self.assertEqual(out["verdict"], "NOT_RUN")
        self.assertFalse(out["claims"]["net_benefit_claimed"])
        self.assertFalse(out["claims"]["scope_anon_reduction_claimed"])

    def test_analyze_pilot_mechanism_pass_without_host_claim(self):
        records = paired_records(3)
        out = r20.analyze(records, {"real_host": True}, required_blocks=10,
                          pilot=True)
        self.assertEqual(out["complete_blocks"], 3)
        self.assertFalse(out["complete"])
        self.assertEqual(out["mechanism_verdict"], "PASS")
        self.assertTrue(out["mechanism_supported"])
        self.assertEqual(out["verdict"], "INCONCLUSIVE")
        self.assertIn("incomplete_blocks:3/10", out["reasons"])
        self.assertIn("pilot_only_no_benefit_claim", out["reasons"])
        self.assertFalse(out["claims"]["net_benefit_claimed"])
        self.assertTrue(out["claims"]["scope_anon_reduction_claimed"])
        t1 = out["aggregate"]["anon"]["t1"]
        self.assertAlmostEqual(t1["scope_anon_delta"]["mean"], -32 * MIB)
        self.assertLess(t1["scope_anon_delta"]["ci95_high"], 0)
        self.assertAlmostEqual(t1["mem_available_delta"]["mean"], 10 * MIB)

    def test_analyze_full_ten_blocks_can_support_host_pass(self):
        records = paired_records(10)
        out = r20.analyze(records, {"real_host": True}, required_blocks=10,
                          pilot=False)
        self.assertTrue(out["complete"])
        self.assertEqual(out["complete_blocks"], 10)
        self.assertEqual(out["verdict"], "PASS")
        self.assertEqual(out["mechanism_verdict"], "PASS")
        self.assertTrue(out["claims"]["net_benefit_claimed"])
        self.assertTrue(out["claims"]["scope_anon_reduction_claimed"])
        self.assertFalse(out["claims"]["sustained_benefit_claimed"])

    def test_analyze_safety_stop_fails_and_clears_claims(self):
        records = paired_records(3)
        records[1]["safety_stop"] = {
            "source": "cli", "at": "action", "stop": "refault_high",
            "reasons": ["cli_safety_stop:refault_high"],
        }
        records[1]["valid"] = False
        records[1]["invalid_reasons"] = ["cli_safety_stop:refault_high"]
        out = r20.analyze(records, {"real_host": True}, required_blocks=10,
                          pilot=True)
        self.assertTrue(out["safety_fail"])
        self.assertEqual(out["verdict"], "FAIL")
        self.assertEqual(out["mechanism_verdict"], "FAIL")
        self.assertFalse(out["claims"]["net_benefit_claimed"])
        self.assertFalse(out["claims"]["scope_anon_reduction_claimed"])
        self.assertIn("safety_gate_violation", out["reasons"])

    def test_analyze_missing_metric_breaks_pair(self):
        records = paired_records(3)
        del records[1]["samples"]["30"]["scope"]["anon"]
        out = r20.analyze(records, {"real_host": True}, required_blocks=10,
                          pilot=True)
        self.assertLess(out["complete_blocks"], 3)
        self.assertFalse(out["complete"])
        self.assertIn("missing_metrics", out["anomalies"][0])

    def test_script_uses_allow_anon_and_never_no_anon(self):
        text = (ROOT / "scripts" / "r20_anon_paired_experiment.py").read_text()
        self.assertIn('"--allow-anon"', text)
        self.assertNotIn('"--no-anon"', text)
        self.assertIn("scope_memory_high_then_max", text)
        self.assertIn("prime_done_monotonic", text)
        self.assertIn("prime_done, t0_start", text)


if __name__ == "__main__":
    unittest.main()
