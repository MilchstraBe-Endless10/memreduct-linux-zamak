"""Q17 follow-up: the balanced-clean path must report honest numbers.

The product path a user actually triggers is mr_bal_bridge_run -> balance_exec
-> balance_reclaim -> memory.reclaim. This file pins the measurement contract
of that path:

  1. Three deltas, all present, and they are allowed to disagree:
     peak (transient), settled (what is left), and the zram cost.
  2. "Not measured" is -1, never 0. A zero must only ever mean a real zero.
  3. A positive zram delta is a COST and is never folded into a gain.

No test here writes memory.reclaim on a real cgroup: the fixtures live in a
tmpdir, and the one test that needs a real kernel path is skipped unless the
caller opt-in via MEMREDUCT_LIVE_CGROUP=1.

Run: python3 -m unittest tests.test_balance_measurement
"""

import ctypes
import os
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NATIVE = os.path.join(ROOT, "native")
MIB = 1024 * 1024


def header_fields(path, struct_name):
    """Count the non-pointer scalar fields the real header declares.

    This is the guard against the ctypes mirror silently drifting out of sync:
    a mirror that is too small does not fail, it corrupts the stack.
    """
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    start = text.index("struct %s {" % struct_name)
    end = text.index("};", start)
    body = text[start:end]
    count = 0
    for line in body.splitlines():
        line = line.strip()
        if not line or line.startswith("/*") or line.startswith("*") or line.startswith("//"):
            continue
        if line.endswith(";") and "(" not in line:
            count += 1
    return count


class ExecConfig(ctypes.Structure):
    """Mirror of struct mr_bal_exec_config. Keep in sync with balance_exec.h."""
    _fields_ = [
        ("budget_bytes", ctypes.c_uint64),
        ("batch_bytes", ctypes.c_uint64),
        ("max_batches", ctypes.c_uint32),
        ("psi_stop_centi", ctypes.c_uint32),
        ("expected_uid", ctypes.c_uint32),
        ("settle_ms", ctypes.c_int64),
        # D2 three-signal guard (appended; 0 disables a signal).
        ("refault_limit_bytes", ctypes.c_uint64),
        ("min_yield_centi", ctypes.c_uint32),
    ]


class ExecResult(ctypes.Structure):
    """Mirror of struct mr_bal_exec_result. Keep in sync with balance_exec.h."""
    _fields_ = [
        ("status", ctypes.c_int64),
        ("stop_reason", ctypes.c_int64),
        ("requested_bytes", ctypes.c_uint64),
        ("accepted_bytes", ctypes.c_uint64),
        ("batches_attempted", ctypes.c_uint32),
        ("batches_accepted", ctypes.c_uint32),
        ("batches_rejected", ctypes.c_uint32),
        ("observed_on_reject_bytes", ctypes.c_uint64),
        ("error_code", ctypes.c_int32),
        ("scope_current_before", ctypes.c_int64),
        ("scope_current_after", ctypes.c_int64),
        ("scope_anon_before", ctypes.c_int64),
        ("scope_anon_after", ctypes.c_int64),
        ("scope_file_before", ctypes.c_int64),
        ("scope_file_after", ctypes.c_int64),
        # Q17 follow-up: honest measurement.
        ("available_before", ctypes.c_int64),
        ("available_after", ctypes.c_int64),
        ("peak_gain_bytes", ctypes.c_int64),
        ("settled_gain_bytes", ctypes.c_int64),
        ("zram_delta_compressed_bytes", ctypes.c_int64),
        ("zram_delta_used_bytes", ctypes.c_int64),
        ("psi_before_centi", ctypes.c_int64),
        ("psi_after_centi", ctypes.c_int64),
        ("psi_peak_centi", ctypes.c_int64),
        ("settle_ms", ctypes.c_int64),
        # D2 guard transcript (appended).
        ("guard_refault_delta_bytes", ctypes.c_int64),
        ("guard_refault_total_bytes", ctypes.c_int64),
        ("guard_yield_centi", ctypes.c_int64),
    ]


def build_library():
    out = os.path.join(tempfile.gettempdir(), "mr_measure_%d.so" % os.getpid())
    subprocess.run(
        ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic",
         "-shared", "-fPIC", "-I", NATIVE,
         os.path.join(NATIVE, "balance_exec.c"),
         os.path.join(NATIVE, "balance_reclaim.c"),
         "-o", out],
        check=True, capture_output=True, text=True,
    )
    return out


class MirrorTest(unittest.TestCase):
    """The ctypes mirrors must match the C structs, field for field."""

    def test_exec_config_mirror_matches_header(self):
        real = header_fields(os.path.join(NATIVE, "balance_exec.h"),
                             "mr_bal_exec_config")
        self.assertEqual(
            real, len(ExecConfig._fields_),
            "struct mr_bal_exec_config has %d fields, the mirror has %d"
            % (real, len(ExecConfig._fields_)))

    def test_exec_result_mirror_matches_header(self):
        real = header_fields(os.path.join(NATIVE, "balance_exec.h"),
                             "mr_bal_exec_result")
        self.assertEqual(
            real, len(ExecResult._fields_),
            "struct mr_bal_exec_result has %d fields, the mirror has %d"
            % (real, len(ExecResult._fields_)))

    def test_result_carries_the_three_delta_fields(self):
        names = {name for name, _ in ExecResult._fields_}
        for required in ("peak_gain_bytes", "settled_gain_bytes",
                         "zram_delta_compressed_bytes",
                         "zram_delta_used_bytes",
                         "psi_before_centi", "psi_after_centi",
                         "psi_peak_centi", "settle_ms"):
            self.assertIn(required, names,
                          "%s is missing from mr_bal_exec_result" % required)

    def test_config_has_a_settle_window(self):
        self.assertIn("settle_ms", {name for name, _ in ExecConfig._fields_},
                      "without settle_ms the steady state can never be "
                      "measured, which leaves only the transient to report")


class MeasurementSemanticsTest(unittest.TestCase):
    """What the fields mean, asserted from the header so it cannot drift."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(NATIVE, "balance_exec.h"),
                  encoding="utf-8") as fh:
            cls.header = fh.read()

    def test_header_states_that_peak_is_a_transient(self):
        self.assertIn("transient", self.header.lower(),
                      "the header must say the peak is a transient, or a "
                      "future reader will present it as the result")

    def test_header_states_that_settled_may_be_negative(self):
        self.assertIn("NEGATIVE", self.header,
                      "the header must warn that the settled delta can be "
                      "negative, so nobody clamps it to zero")

    def test_header_states_that_zram_delta_is_a_cost(self):
        low = self.header.lower()
        self.assertIn("cost", low,
                      "a positive zram delta is a cost, and the header has to "
                      "say so or it will be added to the gains")

    def test_header_states_that_unmeasured_is_minus_one(self):
        self.assertIn("-1", self.header,
                      "unmeasured fields must be documented as -1, not 0")


class SettleWiringTest(unittest.TestCase):
    """The bridge must actually ask for a steady-state reading."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(NATIVE, "balance_bridge.c"),
                  encoding="utf-8") as fh:
            cls.src = fh.read()

    def test_bridge_sets_a_settle_window(self):
        self.assertIn("config.settle_ms", self.src,
                      "the bridge never sets settle_ms, so every run would "
                      "report settled_gain_bytes == -1 and the GUI would have "
                      "nothing honest to show")

    def test_bridge_settle_window_is_not_zero(self):
        self.assertRegex(
            self.src,
            r"#define\s+MR_BAL_BRIDGE_SETTLE_MS\s+[1-9]",
            "the bridge settle window must be a positive duration")

    def test_result_set_resets_measurements_to_minus_one(self):
        """A refused run must not leave the previous run's numbers on screen."""
        text = self.src
        start = text.index("int64_t mr_bal_bridge_result_set(")
        end = text.index("\n}\n", start)
        body = text[start:end]
        for field in ("peak_gain_bytes", "settled_gain_bytes",
                      "zram_delta_compressed_bytes", "zram_delta_used_bytes",
                      "psi_before_centi", "psi_after_centi", "psi_peak_centi"):
            self.assertIn("%s = -1" % field, body,
                          "result_set must reset %s to -1" % field)

    def test_getters_exist_for_every_measurement(self):
        with open(os.path.join(NATIVE, "balance_bridge.h"),
                  encoding="utf-8") as fh:
            header = fh.read()
        for name in ("mr_bal_bridge_result_peak_gain_bytes",
                     "mr_bal_bridge_result_settled_gain_bytes",
                     "mr_bal_bridge_result_zram_delta_compressed_bytes",
                     "mr_bal_bridge_result_zram_delta_used_bytes",
                     "mr_bal_bridge_result_psi_before_centi",
                     "mr_bal_bridge_result_psi_after_centi",
                     "mr_bal_bridge_result_psi_peak_centi",
                     "mr_bal_bridge_result_settle_ms"):
            self.assertIn(name, header,
                          "%s is not declared in balance_bridge.h" % name)

    def test_measurements_survive_the_shadowed_name(self):
        """`result` names both a local exec result and the module state.

        An assignment written as `result.x = result.x` inside that function
        compiles to a no-op and silently publishes nothing, so the copy must
        go through a helper that takes the local explicitly.
        """
        self.assertIn("publish_measurements", self.src,
                      "measurements must be copied through a helper; direct "
                      "assignment inside mr_bal_bridge_run hits the shadowed "
                      "local and is a silent no-op")


class NoWriteToSysfsTest(unittest.TestCase):
    """The reader helpers must not create files in sysfs or procfs."""

    def test_meminfo_reader_is_read_only(self):
        with open(os.path.join(NATIVE, "balance_exec.c"),
                  encoding="utf-8") as fh:
            src = fh.read()
        start = src.index("static int64_t mr_exec_meminfo_bytes")
        end = src.index("\n}\n", start)
        body = src[start:end]
        self.assertIn("O_RDONLY", body)
        self.assertNotIn("O_CREAT", body)
        self.assertNotIn("O_WRONLY", body)

    def test_zram_reader_is_read_only(self):
        with open(os.path.join(NATIVE, "balance_exec.c"),
                  encoding="utf-8") as fh:
            src = fh.read()
        start = src.index("static int mr_exec_zram_read")
        end = src.index("\n}\n", start)
        body = src[start:end]
        self.assertIn("O_RDONLY", body)
        self.assertNotIn("O_CREAT", body)


class LiveRunTest(unittest.TestCase):
    """End-to-end against a throwaway cgroup tree, opt-in only.

    Set MEMREDUCT_LIVE_CGROUP=1 to run. It creates a plain directory of fake
    cgroup files rather than touching a real one, so it is safe either way, but
    it is kept opt-in so the default test run is fast and side-effect free.
    """

    def setUp(self):
        if os.environ.get("MEMREDUCT_LIVE_CGROUP") != "1":
            self.skipTest("set MEMREDUCT_LIVE_CGROUP=1 to run the live probe")
        self.tmp = tempfile.mkdtemp(prefix="mr-measure-")
        self.scope = os.path.join(self.tmp, "app-test.scope")
        os.makedirs(self.scope)
        with open(os.path.join(self.scope, "memory.current"), "w") as fh:
            fh.write(str(64 * MIB))
        with open(os.path.join(self.scope, "memory.stat"), "w") as fh:
            fh.write("anon 0\nfile 0\n")
        # No memory.reclaim: the run must fail closed, and still report
        # unmeasured (-1) rather than a made-up zero.
        self.lib = ctypes.CDLL(build_library())
        self.lib.mr_bal_exec_open_scope.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        self.lib.mr_bal_exec_open_scope.restype = ctypes.c_int
        self.lib.mr_bal_exec_run.argtypes = [
            ctypes.c_int, ctypes.POINTER(ExecConfig),
            ctypes.POINTER(ExecResult)]
        self.lib.mr_bal_exec_run.restype = ctypes.c_int

    def tearDown(self):
        if hasattr(self, "tmp"):
            import shutil
            shutil.rmtree(self.tmp, ignore_errors=True)

    def test_refused_run_leaves_measurements_unmeasured(self):
        fd = self.lib.mr_bal_exec_open_scope(self.tmp.encode(), b"app-test.scope")
        if fd < 0:
            self.skipTest("cannot open the fake scope on this host")
        config = ExecConfig()
        config.budget_bytes = 16 * MIB
        config.batch_bytes = 8 * MIB
        config.max_batches = 2
        config.psi_stop_centi = 0
        config.expected_uid = os.getuid()
        config.settle_ms = 0
        result = ExecResult()
        self.lib.mr_bal_exec_run(fd, ctypes.byref(config), ctypes.byref(result))
        os.close(fd)
        self.assertEqual(result.zram_delta_compressed_bytes, -1,
                         "an unmeasured zram delta must be -1, not 0")


class RunOnFdNoSettleTest(unittest.TestCase):
    """run_on_fd has no settle window, so its settled delta must stay -1.

    This entry point takes a mr_bal_run_config, which carries no settle_ms.
    The delta it could read immediately after the writes is the transient -
    exactly what the header forbids publishing under the settled name.
    """

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(NATIVE, "balance_exec.c"),
                  encoding="utf-8") as fh:
            cls.src = fh.read()

    def test_run_on_fd_leaves_settled_unmeasured(self):
        start = self.src.index("int64_t mr_bal_exec_run_on_fd(")
        end = self.src.index("\n}\n", start)
        body = self.src[start:end]
        # The transient peak is measured there; the settled name is not.
        self.assertIn("out->peak_gain_bytes = avail_peak - out->available_before;",
                      body,
                      "run_on_fd measures the transient it actually sees")
        self.assertNotIn(
            "out->settled_gain_bytes = out->available_after - out->available_before;",
            body,
            "an immediate delta under the settled name is the peak-as-result "
            "mistake; without a settle window it must stay -1")

    def test_run_on_fd_states_the_contract_in_a_comment(self):
        start = self.src.index("int64_t mr_bal_exec_run_on_fd(")
        end = self.src.index("\n}\n", start)
        body = self.src[start:end]
        self.assertIn("settled_gain_bytes stays -1", body,
                      "the reason must live next to the code, or the next "
                      "editor will reintroduce the assignment as a fix")


class SessionRunPublishesTest(unittest.TestCase):
    """mr_bal_bridge_session_run must publish what it measured.

    Deep clean stages S2/S3 run through this entry point; if it fills the
    module state without the measurement block, the getters answer -1 forever
    and the GUI has nothing honest to show for exactly the runs it performed.
    """

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(NATIVE, "balance_bridge.c"),
                  encoding="utf-8") as fh:
            cls.src = fh.read()

    def test_session_run_publishes_through_the_helper(self):
        start = self.src.index("int64_t mr_bal_bridge_session_run(")
        end = self.src.index("\n}\n", start)
        body = self.src[start:end]
        self.assertIn("publish_measurements(&exec);", body,
                      "session_run measured the executor result and must "
                      "hand it to the same getters mr_bal_bridge_run uses")

    def test_session_run_publishes_only_when_result_accepted(self):
        start = self.src.index("int64_t mr_bal_bridge_session_run(")
        end = self.src.index("\n}\n", start)
        body = self.src[start:end]
        before_set = body.index("publish_measurements")
        self.assertIn("result_set", body[:before_set],
                      "the publication must follow a result_set that "
                      "validated the run, never precede it")


class BudgetTierTest(unittest.TestCase):
    """The budget->config mapping must not silently truncate the budget.

    A fixed 32-batch ceiling stopped a session sweep at 1 GiB while the cgroup
    held 1.19-1.81 GiB (2.3 GiB in ADR-0009) - 30-56% of the ask, with no stop
    reason naming the ceiling. Batch size stays 32 MiB (512 MiB batches moved
    PSI some avg10 by +3 per batch on this host; 32 MiB moves it +0.7).
    """

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(NATIVE, "balance_reclaim.c"),
                  encoding="utf-8") as fh:
            cls.src = fh.read()
        start = cls.src.index("void mr_bal_run_config_for_budget(")
        end = cls.src.index("\n}\n", start)
        cls.body = cls.src[start:end]

    def test_batch_stays_small(self):
        self.assertIn("32ull * MIB", self.body,
                      "the measured batch size is 32 MiB; a bigger batch "
                      "blinds the between-batch PSI check")

    def test_batch_does_not_scale_with_budget(self):
        self.assertNotRegex(self.body, r"budget_bytes\s*/\s*batch",
                            "scaling the batch size with the budget recreates "
                            "the 512 MiB batch measured to spike PSI")

    def test_max_batches_covers_the_budget(self):
        self.assertRegex(
            self.body,
            r"budget_bytes\s*\+\s*out->batch_bytes\s*-\s*1\)\s*/\s*out->batch_bytes",
            "max_batches must be ceil(budget/batch) so the loop can reach the "
            "whole budget instead of stopping at a fixed 1 GiB ceiling")

    def test_an_absolute_cap_bounds_pathological_budgets(self):
        self.assertRegex(self.body, r"need\s*>\s*\d+",
                         "an unbounded ceil() would let an absurd budget "
                         "create an absurd loop cap; the cap bounds only that")


if __name__ == "__main__":
    unittest.main()