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
import r19d_hot_page_product as r19d  # noqa: E402

MIB = 1024 * 1024


def args_namespace(**overrides):
    values = {
        "arm": "quick",
        "cold_mib": 32,
        "hot_mib": 32,
        "anon_mib": 64,
        "budget_mib": 128,
        "max_batches": 8,
        "request_interval_ms": 1.0,
        "probe_bytes": 65536,
        "post_s": 10.0,
        "seed": 20270101,
        "cli": "/bin/true",
    }
    values.update(overrides)
    return type("Args", (), values)()


class R19DPlanAndGuardTest(unittest.TestCase):
    def test_plan_is_read_only_and_disables_mlock(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = r19d.main(["--plan"])
        self.assertEqual(rc, 0)
        plan = json.loads(buf.getvalue())
        self.assertFalse(plan["hot_mlock_requested"])
        self.assertFalse(plan["hot_mlock_applied"])
        self.assertEqual(plan["scenario"]["arm"], "quick")
        self.assertEqual(plan["scenario"]["request_interval_ms"], 1.0)
        self.assertIn("no global drop_caches", " ".join(plan["safety_boundaries"]))

    def test_run_requires_owner_approval_and_explicit_paths(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = r19d.main(["--run"])
        self.assertEqual(rc, 2)
        self.assertIn("owner-approved", err.getvalue())
        with tempfile.TemporaryDirectory() as tmp:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = r19d.main(["--run", "--owner-approved", "--out", tmp])
            self.assertEqual(rc, 2)
            self.assertIn("--out, --workroot and --commit", err.getvalue())

    def test_run_refuses_non_executable_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = r19d.main(["--run", "--owner-approved", "--out",
                                os.path.join(tmp, "out"), "--workroot", tmp,
                                "--commit", "abc", "--cli", os.path.join(tmp, "missing")])
            self.assertEqual(rc, 2)
            self.assertIn("not an executable file", err.getvalue())

    def test_run_refuses_blocked_preflight_without_creating_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out")
            pf = {"blocked": True, "reasons": ["host_mem_available"]}
            err = io.StringIO()
            with mock.patch.object(r19d.r19c, "preflight", return_value=pf), \
                    contextlib.redirect_stderr(err):
                rc = r19d.main(["--run", "--owner-approved", "--out", out,
                                "--workroot", tmp, "--commit", "abc",
                                "--cli", "/bin/true"])
            self.assertEqual(rc, 2)
            self.assertIn("real_host_preflight_blocked", err.getvalue())
            self.assertFalse(os.path.exists(out))


class R19DBuildAndSummaryTest(unittest.TestCase):
    def test_workload_payload_has_no_mlock_and_uses_interval(self):
        with tempfile.TemporaryDirectory() as tmp,                 mock.patch.object(r19d.r19c, "_has_protected_token",
                                  return_value=False):
            payload, fixture_bytes = r19d.build_workload_payload(
                args_namespace(), tmp,
                os.path.join(tmp, "ready.json"),
                os.path.join(tmp, "progress.json"),
                os.path.join(tmp, "workload.json"),
                os.path.join(tmp, "latency.jsonl"))
        self.assertEqual(fixture_bytes, (32 + 32 + 64) * MIB)
        self.assertIn("--request-interval-ms", payload)
        self.assertIn("1.0", payload)
        self.assertIn("--probe-bytes", payload)
        self.assertNotIn("--mlock-hot", payload)
        self.assertTrue(os.path.basename(payload[1]) == "probe.py")

    def test_cli_command_is_scoped_file_only_and_bounded(self):
        args = args_namespace(budget_mib=64, max_batches=3, arm="smart")
        cmd = r19d.build_cli_command(args, "app-r19d-test.scope", 2000 * MIB)
        self.assertEqual(cmd[0], "/bin/true")
        self.assertIn("--no-anon", cmd)
        self.assertNotIn("--allow-anon", cmd)
        self.assertIn("app-r19d-test.scope", cmd)
        self.assertIn("--target-available", cmd)
        self.assertEqual(cmd[cmd.index("--target-available") + 1],
                         str(2000 * MIB))
        self.assertEqual(cmd[cmd.index("--max-request") + 1], str(64 * MIB))
        self.assertEqual(cmd[cmd.index("--max-batches") + 1], "3")

    def test_summary_reports_refault_delta_and_feedback_stop(self):
        record = {
            "arm": "quick", "scope": "app-x.scope", "cli_rc": 0,
            "cli": {"stop": "refault_high", "batches": 2,
                    "accepted_bytes": 22 * MIB,
                    "scope_refault_file_pages": 534},
            "raw_stat": {
                "t0": {"file": 100 * MIB, "workingset_refault_file": 1000},
                "t1": {"file": 80 * MIB, "workingset_refault_file": 1534},
                "post": {"file": 82 * MIB, "workingset_refault_file": 1600},
            },
            "samples": {
                "t0": {"workload": {"p95_ms": 0.04}},
                "t1": {"workload": {"p95_ms": 0.05}},
                "post": {"workload": {"p95_ms": 0.045}},
            },
            "workload": {"errors": 0},
        }
        s = r19d.summarize(record)
        self.assertTrue(s["refault_feedback_stop"])
        self.assertEqual(s["scope_refault_delta_pages_t1"], 534)
        self.assertEqual(s["scope_refault_delta_pages_post"], 600)
        self.assertEqual(s["scope_file_bytes_t0"], 100 * MIB)
        self.assertEqual(s["scope_file_bytes_post"], 82 * MIB)
        self.assertEqual(s["workload_p95_ms_t1"], 0.05)
        self.assertEqual(s["workload_errors"], 0)

    def test_summary_counter_reset_is_unknown_not_zero(self):
        record = {
            "cli": {"stop": "refault"},
            "raw_stat": {
                "t0": {"workingset_refault_file": 5000},
                "t1": {"workingset_refault_file": 100},
                "post": {"workingset_refault_file": 120},
            },
        }
        s = r19d.summarize(record)
        self.assertIsNone(s["scope_refault_delta_pages_t1"])
        self.assertIsNone(s["scope_refault_delta_pages_post"])
        self.assertTrue(s["refault_feedback_stop"])


if __name__ == "__main__":
    unittest.main()
