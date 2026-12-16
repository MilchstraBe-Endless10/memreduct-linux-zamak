"""R7 smart-reclaim planner: the pure decision core (Agent B).

Two layers, both fixture-driven, nothing alive:

  1. src/planner.zm — the contract-§2 decision core, exercised through
     `zam test .` (its own fn test_planner_* fixtures). This file runs
     that suite and fails when any planner branch fails, so `python3
     -m unittest tests.test_r7_planner` covers the .zm core like any
     other test.

  2. The executor-side pure decisions in native/balance_policy.c, which
     the batch loop consumes: the dynamic batch_start derivation table
     (probe acceptance -> first real batch) and the two cost-guard
     reviews. Driven here through ctypes on a freshly built .so, the
     same way tests/test_policy_state.py drives the older policy.

The prediction/measurement separation is asserted at both layers: the
planner's predicted_* fields are functions of the snapshot and config
alone (the Plan struct has no actual_* field to backfill), and the probe
derivation is a pure function of the probe's measured numbers.

Run: python3 -m unittest tests.test_r7_planner
"""

import ctypes
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NATIVE = os.path.join(ROOT, "native")

MIB = 1024 * 1024

# enum mr_pol_guard
GUARD_OK = 0
GUARD_STOP = 1
GUARD_UNAVAILABLE = 2


class PolicyLib(ctypes.Structure):
    pass


class TestPlannerZamCore(unittest.TestCase):
    """The .zm decision core, via its own zam test fixtures."""

    @unittest.skipUnless(shutil.which("zam"), "zam toolchain not installed")
    def test_planner_zam_suite_passes(self):
        # R8-R1: use the DEFAULT cache like test_smart_clean_ui. A fresh
        # ZAMAK_CACHE_DIR deterministically trips zam's "corrupt cache entry"
        # defect (recorded: fresh cache + filter → corrupted freshly-built
        # test binary; default cache is unaffected). Revisit if zam fixes it.
        ran = subprocess.run(["zam", "test", ".", "planner"],
                             cwd=ROOT, capture_output=True, text=True,
                             timeout=1200)
        output = ran.stdout + ran.stderr
        self.assertEqual(
            ran.returncode, 0,
            f"zam test . planner failed:\n{output[-4000:]}")
        # The filter must actually have run the planner fixtures —
        # a silent "no tests matched" would prove nothing.
        self.assertIn("planner.", output)
        self.assertRegex(output, r"test result: ok\. \d+ passed")
        self.assertIn("0 failed", output)

    def test_planner_module_is_pure_no_io_no_diagnostics_import(self):
        """The decision core must stay pure: no filesystem access, no
        import of the diagnostics module (contract §2: summaries arrive
        as parameters), no clock."""
        source = open(os.path.join(ROOT, "src", "planner.zm")).read()
        self.assertNotIn("use std/fs", source)
        self.assertNotIn("fs.read", source)
        self.assertNotIn("use diagnostics", source)
        self.assertNotIn("composition", source.split("fixture_sys")[0])
        # No open/read path anywhere in the decision code (the only
        # "/sys/fs/cgroup" text is the fixture's sample scope_path, a
        # value passed to plan(), never a path this module opens).
        body = source.split("# ---------------------------------------------------------------- fixtures --")[0]
        for forbidden in ("fs.read", "fs.write", "open(", "read_key"):
            self.assertNotIn(forbidden, body)

    def test_plan_struct_has_no_actual_field(self):
        """The separation rule, enforced structurally: a Plan carries
        predicted_* fields and can never carry a measurement, because
        no field named actual_* exists to backfill."""
        source = open(os.path.join(ROOT, "src", "planner.zm")).read()
        head = source.split("pub struct Plan:")[1].split("fn ")[0]
        self.assertIn("predicted_accept_bytes", head)
        self.assertIn("predicted_refault_pages", head)
        self.assertNotIn("actual", head)


class TestBatchStartTable(unittest.TestCase):
    """The dynamic batch_start derivation (contract §2.2), pure C."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="memreduct-r7-planner-")
        cls.lib_path = os.path.join(cls.tmp, "libr7policy.so")
        subprocess.run(
            ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
             "-pedantic", "-shared", "-fPIC", "-I", NATIVE,
             os.path.join(NATIVE, "balance_policy.c"), "-o", cls.lib_path],
            check=True, capture_output=True, text=True)
        cls.lib = ctypes.CDLL(cls.lib_path)
        cls.lib.mr_pol_batch_start_probe.argtypes = [
            ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint64,
            ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(ctypes.c_int32)]
        cls.lib.mr_pol_batch_start_probe.restype = ctypes.c_int
        cls.lib.mr_pol_zram_cost_review.argtypes = [
            ctypes.c_int64, ctypes.c_uint64]
        cls.lib.mr_pol_zram_cost_review.restype = ctypes.c_int
        cls.lib.mr_pol_swap_io_review.argtypes = [
            ctypes.c_int64, ctypes.c_int64, ctypes.c_uint64]
        cls.lib.mr_pol_swap_io_review.restype = ctypes.c_int
        for name in ("mr_pol_guard_name",):
            getattr(cls.lib, name).argtypes = [ctypes.c_int64]
            getattr(cls.lib, name).restype = ctypes.c_char_p

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def probe(self, requested, moved, batch_min):
        nxt = ctypes.c_uint64(0)
        tightened = ctypes.c_int32(0)
        rc = self.lib.mr_pol_batch_start_probe(
            ctypes.c_uint64(requested), ctypes.c_uint64(moved),
            ctypes.c_uint64(batch_min), ctypes.byref(nxt),
            ctypes.byref(tightened))
        return rc, nxt.value, tightened.value

    def test_full_acceptance_derives_four_times_the_floor(self):
        rc, nxt, tightened = self.probe(1 * MIB, 1 * MIB, 1 * MIB)
        self.assertEqual(rc, 0)
        self.assertEqual(nxt, 4 * MIB)
        self.assertEqual(tightened, 0)

    def test_exactly_80_percent_is_the_four_times_row(self):
        rc, nxt, _ = self.probe(100, 80, 1 * MIB)
        self.assertEqual(rc, 0)
        self.assertEqual(nxt, 4 * MIB)

    def test_between_40_and_80_derives_twice_the_floor(self):
        for moved in (41, 60, 79):
            rc, nxt, tightened = self.probe(100, moved, 1 * MIB)
            self.assertEqual(rc, 0)
            self.assertEqual(nxt, 2 * MIB)
            self.assertEqual(tightened, 0)

    def test_exactly_40_percent_is_the_two_times_row(self):
        rc, nxt, _ = self.probe(100, 40, 1 * MIB)
        self.assertEqual(rc, 0)
        self.assertEqual(nxt, 2 * MIB)

    def test_below_40_keeps_the_floor_and_tightens(self):
        rc, nxt, tightened = self.probe(100, 39, 1 * MIB)
        self.assertEqual(rc, 0)
        self.assertEqual(nxt, 1 * MIB)
        self.assertEqual(tightened, 1)

    def test_probe_never_derives_below_the_floor(self):
        rc, nxt, _ = self.probe(1 * MIB, 0, 1 * MIB)
        self.assertEqual(rc, 0)
        self.assertEqual(nxt, 1 * MIB)

    def test_over_accepted_move_is_capped_at_full_acceptance(self):
        """A concurrent allocation shrinking the scope for its own
        reasons must not read as >100% acceptance."""
        rc, nxt, _ = self.probe(1 * MIB, 8 * MIB, 1 * MIB)
        self.assertEqual(rc, 0)
        self.assertEqual(nxt, 4 * MIB)

    def test_malformed_probe_is_rejected(self):
        self.assertEqual(self.probe(0, 0, 1 * MIB)[0], -1)
        self.assertEqual(self.probe(1 * MIB, 0, 0)[0], -1)


class TestCostGuardReviews(unittest.TestCase):
    """The two cost-guard verdicts, pure."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="memreduct-r7-guards-")
        cls.lib_path = os.path.join(cls.tmp, "libr7guards.so")
        subprocess.run(
            ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
             "-pedantic", "-shared", "-fPIC", "-I", NATIVE,
             os.path.join(NATIVE, "balance_policy.c"), "-o", cls.lib_path],
            check=True, capture_output=True, text=True)
        cls.lib = ctypes.CDLL(cls.lib_path)
        cls.lib.mr_pol_zram_cost_review.argtypes = [
            ctypes.c_int64, ctypes.c_uint64]
        cls.lib.mr_pol_zram_cost_review.restype = ctypes.c_int
        cls.lib.mr_pol_swap_io_review.argtypes = [
            ctypes.c_int64, ctypes.c_int64, ctypes.c_uint64]
        cls.lib.mr_pol_swap_io_review.restype = ctypes.c_int
        cls.lib.mr_pol_guard_name.argtypes = [ctypes.c_int64]
        cls.lib.mr_pol_guard_name.restype = ctypes.c_char_p

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_zram_limit_zero_disables_the_guard(self):
        self.assertEqual(self.lib.mr_pol_zram_cost_review(-1, 0), GUARD_OK)
        self.assertEqual(self.lib.mr_pol_zram_cost_review(999, 0), GUARD_OK)

    def test_zram_unavailable_sentinel_fails_closed(self):
        self.assertEqual(
            self.lib.mr_pol_zram_cost_review(-1, 1 * MIB), GUARD_UNAVAILABLE)

    def test_zram_shrink_is_within_limits(self):
        """A negative delta that is not the sentinel is a real answer:
        compression shrank during the round."""
        self.assertEqual(
            self.lib.mr_pol_zram_cost_review(-2048, 1 * MIB), GUARD_OK)

    def test_zram_over_limit_stops_and_at_limit_does_not(self):
        self.assertEqual(
            self.lib.mr_pol_zram_cost_review(2 * MIB + 1, 2 * MIB), GUARD_STOP)
        self.assertEqual(
            self.lib.mr_pol_zram_cost_review(2 * MIB, 2 * MIB), GUARD_OK)

    def test_swap_limit_zero_disables_the_guard(self):
        self.assertEqual(self.lib.mr_pol_swap_io_review(-1, 100, 0), GUARD_OK)
        self.assertEqual(self.lib.mr_pol_swap_io_review(99999, 0, 0), GUARD_OK)

    def test_swap_unavailable_fails_closed(self):
        self.assertEqual(
            self.lib.mr_pol_swap_io_review(-1, 100, 500), GUARD_UNAVAILABLE)
        self.assertEqual(
            self.lib.mr_pol_swap_io_review(10, -1, 500), GUARD_UNAVAILABLE)

    def test_swap_no_traffic_is_within_limits(self):
        self.assertEqual(self.lib.mr_pol_swap_io_review(0, 100, 500), GUARD_OK)
        self.assertEqual(self.lib.mr_pol_swap_io_review(-8, 100, 500), GUARD_OK)

    def test_swap_rate_over_limit_stops(self):
        # 40 pages over 100 ms = 400 pages/s, over a 300 pages/s cap.
        self.assertEqual(
            self.lib.mr_pol_swap_io_review(40, 100, 300), GUARD_STOP)
        # Exactly 300 pages/s is within limits ("超过" is strict).
        self.assertEqual(
            self.lib.mr_pol_swap_io_review(30, 100, 300), GUARD_OK)

    def test_swap_unresolved_window_is_rated_against_one_ms(self):
        """A sub-millisecond window inflates the rate: conservative,
        the guard can only stop sooner."""
        self.assertEqual(
            self.lib.mr_pol_swap_io_review(1, 0, 100), GUARD_STOP)

    def test_guard_names_are_stable(self):
        self.assertEqual(
            self.lib.mr_pol_guard_name(GUARD_OK).decode(), "ok")
        self.assertEqual(
            self.lib.mr_pol_guard_name(GUARD_STOP).decode(), "stop")
        self.assertEqual(
            self.lib.mr_pol_guard_name(GUARD_UNAVAILABLE).decode(),
            "unavailable")


if __name__ == "__main__":
    unittest.main()
