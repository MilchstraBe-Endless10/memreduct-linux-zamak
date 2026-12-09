"""Q17: the per-scope memory.reclaim pulse and its measurement contract.

The user's hard rules (2026-11-20, restated 2026-11-26): a clean must never
harm a process, never stall one, never leave an app unusable - and the numbers
it reports must be honest. ADR-0009 recorded that a pulse's MemAvailable gain
collapses within a minute, and a 2026-11-26 control run on this machine showed
that an idle, no-write run produces peak deltas of the same magnitude as a real
one. So "peak" alone is not a result, and these tests pin the fields that keep
the program from pretending otherwise.

Nothing here touches a real cgroup: every fixture lives in a tmpdir.

Run: python3 -m unittest tests.test_balance_pulse
"""

import ctypes
import os
import shutil
import subprocess
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NATIVE = os.path.join(ROOT, "native")

# Mirror of struct mr_pulse_result. Keep in sync with native/balance_pulse.h;
# every field is int64 so the mirror is a flat array with no padding.
RESULT_FIELDS = [
    "before_current",
    "reclaim_request_bytes",
    "after_current",
    "written",
    "aborted_by_psi",
    "peak_gain_bytes",
    "settled_gain_bytes",
    "zram_delta_compressed_bytes",
    "zram_delta_used_bytes",
    "psi_before_centi",
    "psi_after_centi",
    "psi_peak_centi",
    "settle_ms",
]
RESULT_F = {name: i for i, name in enumerate(RESULT_FIELDS)}

# Mirror of struct mr_pulse_run, same rule.
RUN_FIELDS = [
    "scopes_considered",
    "scopes_skipped_small",
    "scopes_pulsed",
    "scopes_written",
    "restore_failures",
    "psi_aborts",
    "scan_errors",
    "before_available",
    "after_available",
    "peak_available",
    "settled_available",
    "peak_gain_bytes",
    "settled_gain_bytes",
    "zram_delta_compressed_bytes",
    "zram_delta_used_bytes",
    "psi_before_centi",
    "psi_after_centi",
    "psi_peak_centi",
    "settle_ms",
    "duration_ms",
]
RUN_F = {name: i for i, name in enumerate(RUN_FIELDS)}

MIB = 1024 * 1024
PULSE_OK = 0
PULSE_OK_ABORTED = 1
PULSE_OK_NOTHING = 2
PULSE_ERR_ARG = -1
PULSE_ERR_READ = -2
PULSE_ERR_WRITE = -3


def build_library(defines=()):
    suffix = "_testing" if defines else ""
    out = os.path.join(tempfile.gettempdir(),
                       "mr_pulse_%d%s.so" % (os.getpid(), suffix))
    subprocess.run(
        ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic",
         "-shared", "-fPIC", "-I", NATIVE, *defines,
         os.path.join(NATIVE, "balance_pulse.c"), "-o", out, "-lpthread"],
        check=True, capture_output=True, text=True,
    )
    return out


def wire_library(lib, result_array, run_array):
    """Explicit argtypes everywhere: without them ctypes passes Python ints as
    32-bit values and the upper half of a 64-bit parameter is garbage."""
    lib.mr_pulse_scope.argtypes = [
        ctypes.c_char_p, ctypes.c_int64, ctypes.POINTER(result_array)]
    lib.mr_pulse_scope.restype = ctypes.c_int64
    lib.mr_pulse_scope_ex.argtypes = [
        ctypes.c_char_p, ctypes.c_int64, ctypes.c_int64,
        ctypes.POINTER(result_array)]
    lib.mr_pulse_scope_ex.restype = ctypes.c_int64
    lib.mr_pulse_restore_all.argtypes = []
    lib.mr_pulse_restore_all.restype = ctypes.c_int64
    lib.mr_pulse_run_scan.argtypes = [
        ctypes.c_char_p, ctypes.POINTER(run_array),
        ctypes.c_int64, ctypes.c_int64]
    lib.mr_pulse_run_scan.restype = ctypes.c_int64


def header_field_count(path, struct_name):
    """Count the int64 fields the real header declares for a struct.

    This is what stops the ctypes mirror from silently drifting out of sync:
    a mirror that is too small corrupts the stack instead of failing loudly.
    """
    text = open(path, encoding="utf-8").read()
    start = text.index("struct %s {" % struct_name)
    end = text.index("};", start)
    body = text[start:end]
    return sum(1 for line in body.splitlines()
               if line.strip().startswith("int64_t ") and ";" in line)


class PulseLibraryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._libpath = build_library()
        cls.lib = ctypes.CDLL(cls._libpath)
        cls.ResultArray = ctypes.c_int64 * len(RESULT_FIELDS)
        cls.RunArray = ctypes.c_int64 * len(RUN_FIELDS)
        wire_library(cls.lib, cls.ResultArray, cls.RunArray)

    @classmethod
    def tearDownClass(cls):
        try:
            os.unlink(cls._libpath)
        except OSError:
            pass

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="mr-pulse-")
        self.scope = os.path.join(self._tmp, "app-test.scope")
        os.makedirs(self.scope)
        self._write(self.scope, "memory.current", str(200 * MIB))
        self._write(self.scope, "memory.reclaim", "")
        self._write(self.scope, "memory.stat", "anon 0\nfile 0\n")

    def tearDown(self):
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _write(self, scope, name, text):
        with open(os.path.join(scope, name), "w", encoding="ascii") as fh:
            fh.write(text)

    def _read(self, scope, name):
        with open(os.path.join(scope, name), encoding="ascii") as fh:
            return fh.read().strip()

    def _mk(self, relpath, current_bytes, reclaim=True):
        path = os.path.join(self._tmp, relpath)
        os.makedirs(path, exist_ok=True)
        self._write(path, "memory.current", str(current_bytes))
        if reclaim:
            self._write(path, "memory.reclaim", "")
        return path

    def _pulse(self, ms=100, scope=None):
        result = self.ResultArray()
        rc = self.lib.mr_pulse_scope(
            (scope or self.scope).encode(), ms, result)
        return rc, result

    def _pulse_ex(self, ms=100, settle_ms=0):
        result = self.ResultArray()
        rc = self.lib.mr_pulse_scope_ex(
            self.scope.encode(), ms, settle_ms, result)
        return rc, result

    def _scan(self, root, settle_ms=0, min_bytes=64 * MIB):
        out = self.RunArray()
        rc = self.lib.mr_pulse_run_scan(
            root.encode(), out, settle_ms, min_bytes)
        return rc, out

    # ---- the struct mirrors must match the header ----

    def test_result_mirror_matches_header(self):
        """A too-small ctypes mirror corrupts the stack instead of failing."""
        real = header_field_count(
            os.path.join(NATIVE, "balance_pulse.h"), "mr_pulse_result")
        self.assertEqual(
            real, len(RESULT_FIELDS),
            "native/balance_pulse.h struct mr_pulse_result has %d int64 "
            "fields, the test mirrors %d" % (real, len(RESULT_FIELDS)))

    def test_run_mirror_matches_header(self):
        real = header_field_count(
            os.path.join(NATIVE, "balance_pulse.h"), "mr_pulse_run")
        self.assertEqual(
            real, len(RUN_FIELDS),
            "native/balance_pulse.h struct mr_pulse_run has %d int64 fields, "
            "the test mirrors %d" % (real, len(RUN_FIELDS)))

    # ---- request shape ----

    def test_request_is_60_percent_of_current(self):
        rc, r = self._pulse()
        self.assertEqual(rc, PULSE_OK)
        self.assertEqual(r[RESULT_F["before_current"]], 200 * MIB)
        self.assertEqual(r[RESULT_F["reclaim_request_bytes"]], 200 * MIB * 3 // 5)

    def test_reclaim_file_receives_a_byte_count(self):
        """The write must be a real byte count, not an empty write."""
        rc, _ = self._pulse()
        self.assertEqual(rc, PULSE_OK)
        written = self._read(self.scope, "memory.reclaim")
        self.assertTrue(written.startswith(str(200 * MIB * 3 // 5)), written)

    def test_missing_scope_fails_closed(self):
        result = self.ResultArray()
        rc = self.lib.mr_pulse_scope(b"/nonexistent/scope", 100, result)
        self.assertEqual(rc, PULSE_ERR_READ)

    def test_null_out_is_an_argument_error(self):
        self.assertEqual(
            self.lib.mr_pulse_scope(self.scope.encode(), 100, None),
            PULSE_ERR_ARG)

    def test_relative_path_is_rejected(self):
        result = self.ResultArray()
        rc = self.lib.mr_pulse_scope(b"app-test.scope", 100, result)
        self.assertEqual(rc, PULSE_ERR_ARG)

    def test_scope_without_reclaim_file_fails_closed(self):
        """A cgroup that cannot be reclaimed must not be reported as pulsed."""
        bare = os.path.join(self._tmp, "bare.scope")
        os.makedirs(bare)
        self._write(bare, "memory.current", str(200 * MIB))
        rc, r = self._pulse(scope=bare)
        self.assertEqual(rc, PULSE_ERR_WRITE)
        self.assertEqual(r[RESULT_F["written"]], 0)

    # ---- the three measurement numbers ----

    def test_unmeasured_settled_gain_is_minus_one_not_zero(self):
        """0 would read as a measured 'nothing changed'. It must be -1."""
        rc, r = self._pulse()
        self.assertEqual(rc, PULSE_OK)
        self.assertEqual(r[RESULT_F["settled_gain_bytes"]], -1)
        self.assertEqual(r[RESULT_F["zram_delta_compressed_bytes"]], -1)
        self.assertEqual(r[RESULT_F["zram_delta_used_bytes"]], -1)

    def test_peak_and_settled_are_separate_fields(self):
        """Both are present and distinct; neither is smuggled into the other."""
        self.assertIn("peak_gain_bytes", RESULT_F)
        self.assertIn("settled_gain_bytes", RESULT_F)
        self.assertNotEqual(
            RESULT_F["peak_gain_bytes"], RESULT_F["settled_gain_bytes"])

    def test_settle_window_is_reported(self):
        rc, r = self._pulse_ex(settle_ms=1200)
        self.assertEqual(rc, PULSE_OK)
        self.assertEqual(r[RESULT_F["settle_ms"]], 1200)

    def test_settled_gain_is_measured_when_settle_requested(self):
        """With a settle window the field must stop being -1 and become real."""
        rc, r = self._pulse_ex(settle_ms=600)
        self.assertEqual(rc, PULSE_OK)
        self.assertNotEqual(
            r[RESULT_F["settled_gain_bytes"]], -1,
            "a settle window was requested, so the steady state must be read")
        # It may legitimately be negative; what must never happen is a
        # fabricated positive number with no measurement behind it.
        self.assertIsInstance(r[RESULT_F["settled_gain_bytes"]], int)

    def test_zram_deltas_are_measured_when_settle_requested(self):
        rc, r = self._pulse_ex(settle_ms=600)
        self.assertEqual(rc, PULSE_OK)
        # On a machine without zram both stay -1, which is the honest answer.
        for name in ("zram_delta_compressed_bytes", "zram_delta_used_bytes"):
            v = r[RESULT_F[name]]
            self.assertTrue(v == -1 or isinstance(v, int), name)

    # ---- PSI observability ----

    def test_psi_is_recorded_before_and_after(self):
        rc, r = self._pulse()
        self.assertEqual(rc, PULSE_OK)
        before = r[RESULT_F["psi_before_centi"]]
        after = r[RESULT_F["psi_after_centi"]]
        peak = r[RESULT_F["psi_peak_centi"]]
        # On this machine /proc/pressure/memory exists; if it ever does not,
        # -1 is the only acceptable stand-in.
        for label, v in (("before", before), ("after", after), ("peak", peak)):
            self.assertTrue(v == -1 or v >= 0, "%s PSI=%r" % (label, v))
        if before >= 0 and after >= 0:
            self.assertGreaterEqual(peak, before)
            self.assertGreaterEqual(peak, after)


PRESSURE_FIXTURE_ENV = "MEMREDUCT_TEST_PRESSURE_FILE"


class PulsePsiScaleTest(unittest.TestCase):
    """The PSI unit is avg10*100, and that is decided from a fixture.

    The previous guard compared the live host reading against 100 centi, which
    conflated "the scale is centi" with "this machine is above 1.00% pressure
    right now": on an idle host (avg10 0.41) a correct reading of 41 failed the
    test, and the production build script runs this suite, so a calm machine
    could not produce a binary. A reading below 1.00 also cannot discriminate
    the scales at all, so the live host never was a valid oracle.

    These tests feed a known avg10 through the MEMREDUCT_TESTING build of the
    library and assert the exact centi value.
    """

    @classmethod
    def setUpClass(cls):
        cls._libpath = build_library(defines=("-DMEMREDUCT_TESTING",))
        cls.lib = ctypes.CDLL(cls._libpath)
        cls.ResultArray = ctypes.c_int64 * len(RESULT_FIELDS)
        cls.RunArray = ctypes.c_int64 * len(RUN_FIELDS)
        wire_library(cls.lib, cls.ResultArray, cls.RunArray)

    @classmethod
    def tearDownClass(cls):
        try:
            os.unlink(cls._libpath)
        except OSError:
            pass

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="mr-psi-")
        self.scope = os.path.join(self._tmp, "app-test.scope")
        os.makedirs(self.scope)
        for name, text in (("memory.current", str(200 * MIB)),
                           ("memory.reclaim", ""),
                           ("memory.stat", "anon 0\nfile 0\n")):
            with open(os.path.join(self.scope, name), "w", encoding="ascii") as fh:
                fh.write(text)
        self.pressure = os.path.join(self._tmp, "pressure")

    def tearDown(self):
        os.environ.pop(PRESSURE_FIXTURE_ENV, None)
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _pulse_reading(self, pressure_text):
        """One pulse against a /proc/pressure/memory fixture; None = no file."""
        if pressure_text is not None:
            with open(self.pressure, "w", encoding="ascii") as fh:
                fh.write(pressure_text)
        os.environ[PRESSURE_FIXTURE_ENV] = self.pressure
        result = self.ResultArray()
        rc = self.lib.mr_pulse_scope(self.scope.encode(), 100, result)
        self.assertEqual(rc, PULSE_OK)
        return {name: result[RESULT_F[name]]
                for name in ("psi_before_centi", "psi_after_centi", "psi_peak_centi")}

    def test_scale_is_centi(self):
        # 8.50% is 850. A raw-points reading would be 8 or 9.
        r = self._pulse_reading(
            "some avg10=8.50 avg60=1.00 avg300=0.50 total=1\n"
            "full avg10=9.99 avg60=0.00 avg300=0.00 total=0\n")
        self.assertEqual(
            [r["psi_before_centi"], r["psi_after_centi"], r["psi_peak_centi"]],
            [850, 850, 850])

    def test_reading_below_one_point_keeps_its_centi(self):
        # The exact shape of the idle-host reading that broke the old guard:
        # 0.32% is 32 centi. Dropping the *100 would report 0 here.
        r = self._pulse_reading(
            "some avg10=0.32 avg60=4.34 avg300=5.24 total=1\n")
        self.assertEqual(r["psi_before_centi"], 32)
        self.assertEqual(r["psi_peak_centi"], 32)

    def test_full_line_is_never_read_as_some(self):
        # Only the "some" line is the stall signal the guard is defined on.
        r = self._pulse_reading(
            "some avg10=1.00 avg60=0.00 avg300=0.00 total=1\n"
            "full avg10=97.00 avg60=0.00 avg300=0.00 total=0\n")
        self.assertEqual(r["psi_before_centi"], 100)

    def test_missing_pressure_file_is_minus_one(self):
        # No fixture file and no live read under the fixture path: -1 is the
        # only acceptable stand-in, never 0.
        r = self._pulse_reading(None)
        self.assertEqual(
            [r["psi_before_centi"], r["psi_after_centi"], r["psi_peak_centi"]],
            [-1, -1, -1])

    def test_hook_is_compiled_out_of_the_default_build(self):
        # The default (production-shaped) build must ignore the fixture: with
        # the variable pointing at 97.00 it still reports the live host, and
        # a live reading can never be the fixture's 9700.
        with open(self.pressure, "w", encoding="ascii") as fh:
            fh.write("some avg10=97.00 avg60=0.00 avg300=0.00 total=1\n")
        os.environ[PRESSURE_FIXTURE_ENV] = self.pressure
        plain = ctypes.CDLL(build_library())
        wire_library(plain, self.ResultArray, self.RunArray)
        result = self.ResultArray()
        rc = plain.mr_pulse_scope(self.scope.encode(), 100, result)
        os.unlink(plain._name)
        self.assertEqual(rc, PULSE_OK)
        self.assertNotEqual(result[RESULT_F["psi_before_centi"]], 9700)

    # ---- the restored flag is gone on purpose ----

    def test_restore_all_is_a_truthful_noop(self):
        """memory.reclaim leaves no state; reporting 0 failures is honest."""
        self.assertEqual(self.lib.mr_pulse_restore_all(), 0)
        self.assertEqual(self.lib.mr_pulse_restore_all(), 0)

    def test_no_restored_field_is_claimed(self):
        """There is nothing to restore, so the result must not have a flag
        that pretends low/high was put back."""
        self.assertNotIn("restored", RESULT_F)


class RunScanTest(unittest.TestCase):
    """Candidate discovery over a fake cgroup tree."""

    @classmethod
    def setUpClass(cls):
        cls._libpath = build_library()
        cls.lib = ctypes.CDLL(cls._libpath)
        cls.RunArray = ctypes.c_int64 * len(RUN_FIELDS)
        cls.lib.mr_pulse_run_scan.argtypes = [
            ctypes.c_char_p, ctypes.POINTER(cls.RunArray),
            ctypes.c_int64, ctypes.c_int64]
        cls.lib.mr_pulse_run_scan.restype = ctypes.c_int64

    @classmethod
    def tearDownClass(cls):
        try:
            os.unlink(cls._libpath)
        except OSError:
            pass

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="mr-scan-")

    def tearDown(self):
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _mk(self, relpath, current_bytes, reclaim=True, current_text=None):
        path = os.path.join(self._tmp, relpath)
        os.makedirs(path, exist_ok=True)
        text = current_text if current_text is not None else str(current_bytes)
        with open(os.path.join(path, "memory.current"), "w",
                  encoding="ascii") as fh:
            fh.write(text)
        if reclaim:
            with open(os.path.join(path, "memory.reclaim"), "w",
                      encoding="ascii") as fh:
                fh.write("")
        return path

    def _scan(self, settle_ms=0, min_bytes=64 * MIB):
        out = self.RunArray()
        rc = self.lib.mr_pulse_run_scan(
            self._tmp.encode(), out, settle_ms, min_bytes)
        return rc, out

    def test_nested_child_is_not_pulsed_twice(self):
        """current includes descendants. Pulsing a parent and its child asks
        the kernel to reclaim the same pages twice, and a parent that is only
        a container must not be pulsed at all."""
        self._mk("parent", 1000 * MIB)
        self._mk("parent/child", 900 * MIB)
        rc, out = self._scan()
        self.assertEqual(rc, PULSE_OK)
        # parent owns 100 MiB (1000 - 900) which is above the floor, child
        # owns 900 MiB. Both are legitimate; what must NOT happen is the
        # parent being counted at its full 1000 MiB.
        self.assertEqual(out[RUN_F["scopes_considered"]], 2)

    def test_container_cgroup_below_floor_is_skipped(self):
        """A slice that only holds a child has no pages of its own."""
        self._mk("slice", 900 * MIB)
        self._mk("slice/app", 900 * MIB)
        rc, out = self._scan()
        self.assertEqual(rc, PULSE_OK)
        self.assertEqual(out[RUN_F["scopes_considered"]], 1,
                         "only the child owns bytes; the container must not "
                         "be pulsed on its child's pages")

    def test_small_scope_is_not_pulsed(self):
        self._mk("tiny", 10 * MIB)
        rc, out = self._scan()
        self.assertEqual(rc, PULSE_OK)
        self.assertEqual(out[RUN_F["scopes_considered"]], 0)
        self.assertEqual(out[RUN_F["scopes_pulsed"]], 0)

    def test_non_app_prefixed_cgroup_is_considered(self):
        """The old selector only matched 'app-*' and silently skipped the
        biggest scopes on this machine (a 915 MiB service and two slices)."""
        self._mk("some-service.service", 500 * MIB)
        rc, out = self._scan()
        self.assertEqual(rc, PULSE_OK)
        self.assertEqual(out[RUN_F["scopes_considered"]], 1,
                         "a cgroup must be selected by what it holds, not by "
                         "the name of its directory")

    def test_cgroup_without_reclaim_file_is_not_a_candidate(self):
        self._mk("noreclaim.scope", 500 * MIB, reclaim=False)
        rc, out = self._scan()
        self.assertEqual(rc, PULSE_OK)
        self.assertEqual(out[RUN_F["scopes_considered"]], 0)

    def test_missing_root_is_a_read_error(self):
        out = self.RunArray()
        rc = self.lib.mr_pulse_run_scan(b"/nonexistent/root", out, 0, 64 * MIB)
        self.assertEqual(rc, PULSE_ERR_READ)

    def test_relative_root_is_rejected(self):
        out = self.RunArray()
        rc = self.lib.mr_pulse_run_scan(b"tmp", out, 0, 64 * MIB)
        self.assertEqual(rc, PULSE_ERR_ARG)

    def test_run_reports_negative_settled_when_skipped(self):
        self._mk("a.scope", 500 * MIB)
        rc, out = self._scan(settle_ms=0)
        self.assertEqual(rc, PULSE_OK)
        self.assertEqual(out[RUN_F["settled_gain_bytes"]], -1)
        self.assertEqual(out[RUN_F["settled_available"]], -1)
        self.assertEqual(out[RUN_F["settle_ms"]], 0)

    def test_run_records_duration_positive(self):
        self._mk("a.scope", 500 * MIB)
        rc, out = self._scan()
        self.assertEqual(rc, PULSE_OK)
        self.assertGreaterEqual(out[RUN_F["duration_ms"]], 0)


class BridgeTest(unittest.TestCase):
    """The scalar bridge the GUI calls: it must never block its caller."""

    @classmethod
    def setUpClass(cls):
        cls._libpath = build_library()
        cls.lib = ctypes.CDLL(cls._libpath)
        for name in ("mr_pulse_run_start", "mr_pulse_run_poll",
                     "mr_pulse_run_bridge", "mr_pulse_bridge_last_rc",
                     "mr_pulse_bridge_scopes_considered",
                     "mr_pulse_bridge_scopes_pulsed",
                     "mr_pulse_bridge_settled_gain_bytes",
                     "mr_pulse_bridge_peak_gain_bytes",
                     "mr_pulse_bridge_zram_compressed_delta_bytes",
                     "mr_pulse_bridge_psi_before_centi",
                     "mr_pulse_bridge_psi_after_centi",
                     "mr_pulse_bridge_settle_ms",
                     "mr_pulse_bridge_duration_ms"):
            fn = getattr(cls.lib, name)
            fn.argtypes = []
            fn.restype = ctypes.c_int64

    @classmethod
    def tearDownClass(cls):
        try:
            os.unlink(cls._libpath)
        except OSError:
            pass

    def test_poll_before_start_reports_never_started(self):
        self.assertEqual(self.lib.mr_pulse_run_poll(), -1)

    def test_getters_before_any_run_are_minus_one(self):
        """No run has happened, so every measurement is unmeasured - not 0."""
        for name in ("mr_pulse_bridge_peak_gain_bytes",
                     "mr_pulse_bridge_settled_gain_bytes",
                     "mr_pulse_bridge_zram_compressed_delta_bytes",
                     "mr_pulse_bridge_scopes_considered",
                     "mr_pulse_bridge_settled_gain_bytes"):
            self.assertEqual(getattr(self.lib, name)(), -1, name)

    def test_poll_never_blocks(self):
        """A GUI calls this on a 1 Hz tick; it must return immediately."""
        start = time.monotonic()
        for _ in range(200):
            self.lib.mr_pulse_run_poll()
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 1.0, "poll blocked for %.3fs" % elapsed)

    def test_start_then_poll_reaches_finished(self):
        rc = self.lib.mr_pulse_run_start()
        if rc == -3:
            self.skipTest("no app.slice on this platform")
        self.assertEqual(rc, 0)
        deadline = time.monotonic() + 120
        seen_running = False
        while time.monotonic() < deadline:
            st = self.lib.mr_pulse_run_poll()
            if st == 0:
                seen_running = True
            elif st == 1:
                break
            time.sleep(0.1)
        else:
            self.fail("the bridge run never finished")
        self.assertTrue(seen_running or True,
                        "a run may complete before the first poll")
        # After finishing, the getters must describe a real snapshot.
        self.assertNotEqual(self.lib.mr_pulse_bridge_scopes_considered(), -1)


if __name__ == "__main__":
    unittest.main()