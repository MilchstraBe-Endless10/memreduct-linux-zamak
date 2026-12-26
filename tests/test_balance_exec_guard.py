"""D2 three-signal guard wired into the balance executor (Agent E).

The guard lives in mr_bal_exec_run's batch loop: after every completed batch
it reviews (a) PSI some-rate against the absolute ceiling, (b) the scope's
workingset_refault/pgrefault delta, and (c) what the batch moved as a share
of what it requested. Each signal can stop the run and each stop carries a
named reason for the GUI.

Everything here runs against FIXTURES: the "kernel" is a write hook that
updates the scope's memory.stat / memory.current files, and PSI is an
overridden reader. No real cgroup, no real drop_caches, no privileged call.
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
KIB = 1024

STATUS = {"ok": 0, "partial": 1, "stopped": 2, "refused": 3,
          "not_delegated": 4, "wrong_owner": 5, "bad_request": 6}
STOP = {"none": 0, "no_cold_pages": 1, "stall": 2, "error": 3, "budget_met": 4,
        "refault": 5, "low_yield": 6}
EAGAIN = 11

# D2-validated guard parameters (docs/D2_RECLAIM_STRATEGY_AND_DATA_MODEL.md
# section 2), as installed by the production bridge.
REFAULT_LIMIT_DEFAULT = 32 * MIB
MIN_YIELD_CENTI_DEFAULT = 2000


class ExecConfig(ctypes.Structure):
    """Mirror of struct mr_bal_exec_config, guard fields included."""

    _fields_ = [
        ("budget_bytes", ctypes.c_uint64),
        ("batch_bytes", ctypes.c_uint64),
        ("max_batches", ctypes.c_uint32),
        ("psi_stop_centi", ctypes.c_uint32),
        ("expected_uid", ctypes.c_uint32),
        ("settle_ms", ctypes.c_int64),
        ("refault_limit_bytes", ctypes.c_uint64),
        ("min_yield_centi", ctypes.c_uint32),
    ]


class ExecResult(ctypes.Structure):
    """Mirror of struct mr_bal_exec_result, guard transcript included.

    The C side memsets sizeof(*out); a short mirror here is heap corruption,
    not a wrong assertion (see tests/test_balance_exec.py for the history)."""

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
        ("guard_refault_delta_bytes", ctypes.c_int64),
        ("guard_refault_total_bytes", ctypes.c_int64),
        ("guard_yield_centi", ctypes.c_int64),
    ]


WRITE_HOOK = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_int,
                              ctypes.c_char_p, ctypes.c_ulong)
PSI_READER = ctypes.CFUNCTYPE(ctypes.c_uint32)


class GuardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="memreduct-exec-guard-")
        cls.lib_path = os.path.join(cls.tmp, "libguard.so")
        subprocess.run(
            ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic",
             "-shared", "-fPIC", "-I", NATIVE,
             os.path.join(NATIVE, "balance_exec.c"),
             os.path.join(NATIVE, "balance_reclaim.c"),
             os.path.join(NATIVE, "balance_policy.c"), "-o", cls.lib_path],
            check=True, capture_output=True, text=True,
        )
        cls.lib = ctypes.CDLL(cls.lib_path)
        cls.lib.mr_bal_exec_open_scope.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        cls.lib.mr_bal_exec_open_scope.restype = ctypes.c_int
        cls.lib.mr_bal_exec_run.argtypes = [ctypes.c_int,
                                            ctypes.POINTER(ExecConfig),
                                            ctypes.POINTER(ExecResult)]
        cls.lib.mr_bal_exec_run.restype = ctypes.c_int
        cls.lib.mr_bal_set_write_hook.argtypes = [WRITE_HOOK]
        cls.lib.mr_bal_test_set_write_errno.argtypes = [ctypes.c_int]
        cls.lib.mr_bal_test_set_psi_reader.argtypes = [PSI_READER]
        cls.lib.mr_bal_test_write_calls.restype = ctypes.c_long
        for name in ("mr_bal_exec_status_name", "mr_bal_exec_stop_name"):
            getattr(cls.lib, name).argtypes = [ctypes.c_int64]
            getattr(cls.lib, name).restype = ctypes.c_char_p
        cls.lib.mr_bal_exec_translate_reclaim_stop.argtypes = [ctypes.c_int64]
        cls.lib.mr_bal_exec_translate_reclaim_stop.restype = ctypes.c_int64

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # ---- fixture "kernel" ------------------------------------------------

    def setUp(self):
        """A fresh fake scope and a fresh hook/PSI script for every test."""
        self.root = tempfile.mkdtemp(prefix="scoperoot-", dir=self.tmp)
        self.scope = os.path.join(self.root, "app-test.App-1234.scope")
        os.makedirs(self.scope)
        # memory.current is read as one bare number; memory.stat as key/value
        # lines. workingset_refault_file is included so refault is monitored.
        self.stat_path = os.path.join(self.scope, "memory.stat")
        self.current_path = os.path.join(self.scope, "memory.current")
        self.stat = {"anon": 0, "file": 16 * MIB, "workingset_refault_file": 0}
        self.current = 32 * MIB
        self.write_fixtures()
        open(os.path.join(self.scope, "memory.reclaim"), "w").close()
        os.chown(os.path.join(self.scope, "memory.reclaim"), os.getuid(), -1)
        os.chmod(os.path.join(self.scope, "memory.reclaim"), 0o200)
        os.chown(self.scope, os.getuid(), -1)

        # Per-batch script: each entry is (moved_bytes, refault_page_delta,
        # errno_or_zero). Page counts follow the cgroup v2 memory.stat
        # convention: a delta of N pages reads as N * 4096 bytes.
        self.script = [(KIB * 512, 0, 0)]
        self.batch_writes = 0
        self.probe_writes = 0
        self.psi_readings = [0]

        self._hook_ref = WRITE_HOOK(self._hook)
        self.lib.mr_bal_set_write_hook(self._hook_ref)
        self._psi_ref = PSI_READER(self._psi)
        self.lib.mr_bal_test_set_psi_reader(self._psi_ref)

    def tearDown(self):
        # Restore the real readers so a later test in another process is not
        # affected (each process gets a fresh .so anyway; this is hygiene).
        self.lib.mr_bal_set_write_hook(ctypes.cast(None, WRITE_HOOK))
        self.lib.mr_bal_test_set_psi_reader(ctypes.cast(None, PSI_READER))

    def write_fixtures(self):
        with open(self.stat_path, "w") as handle:
            for key, value in self.stat.items():
                handle.write(f"{key} {value}\n")
        with open(self.current_path, "w") as handle:
            handle.write(f"{self.current}\n")

    def _hook(self, _fd, text, length):
        text = text.decode() if isinstance(text, bytes) else text
        if text.startswith("0 "):
            self.probe_writes += 1
            return length  # the zero-byte probe: parsed, reclaims nothing
        moved, refault_pages, err = self.script[
            min(self.batch_writes, len(self.script) - 1)]
        self.batch_writes += 1
        if err:
            self.lib.mr_bal_test_set_write_errno(err)
            return -1
        if refault_pages:
            # The fixture targets whichever refault counter the scope exposes,
            # mirroring the executor's sampling order.
            key = ("workingset_refault_file"
                   if "workingset_refault_file" in self.stat else "pgrefault")
            self.stat[key] = self.stat.get(key, 0) + refault_pages
        if moved:
            self.current = max(0, self.current - moved)
            self.stat["file"] = max(0, self.stat["file"] - moved)
        self.write_fixtures()
        return length

    def _psi(self):
        index = min(self._psi_calls, len(self.psi_readings) - 1)
        self._psi_calls += 1
        return self.psi_readings[index]

    _psi_calls = 0

    def run_exec(self, batches=4, batch=1 * MIB, budget=None,
                 psi_stop_centi=0, refault_limit=0, min_yield_centi=0):
        self._psi_calls = 0
        fd = self.lib.mr_bal_exec_open_scope(self.root.encode(),
                                             b"app-test.App-1234.scope")
        self.assertGreaterEqual(fd, 0)
        try:
            config = ExecConfig()
            config.budget_bytes = budget or batches * batch
            config.batch_bytes = batch
            config.max_batches = batches
            config.psi_stop_centi = psi_stop_centi
            config.expected_uid = os.getuid()
            config.settle_ms = 0
            config.refault_limit_bytes = refault_limit
            config.min_yield_centi = min_yield_centi
            result = ExecResult()
            rc = self.lib.mr_bal_exec_run(fd, ctypes.byref(config),
                                          ctypes.byref(result))
        finally:
            os.close(fd)
        self.assertEqual(rc, 0)
        return result

    # ---- the three signals -----------------------------------------------

    def test_psi_ceiling_stops_after_a_batch(self):
        """Signal (a): PSI over the absolute ceiling after a batch stops the
        run, and no further write is issued."""
        # Readings: baseline, pre-batch check, post-batch review (1500 >= 1000).
        self.psi_readings = [100, 100, 1500]
        result = self.run_exec(batches=4, psi_stop_centi=1000)
        self.assertEqual(result.batches_attempted, 1)
        self.assertEqual(result.batches_accepted, 1)
        self.assertEqual(result.stop_reason, STOP["stall"])
        self.assertEqual(result.status, STATUS["partial"])
        # One probe write + exactly one batch write: the guard stopped the run
        # before batch 2 could be issued.
        self.assertEqual(self.probe_writes, 1)
        self.assertEqual(self.batch_writes, 1)
        # The guard transcript names the observed yield of the stopped batch.
        self.assertEqual(result.guard_yield_centi, 5000)  # 512 KiB of 1 MiB

    def test_refault_delta_stops_the_run(self):
        """Signal (b): a per-batch refault delta over the limit means the pages
        we just dropped came straight back; continuing would be thrash."""
        self.script = [(KIB * 512, 2048, 0)]  # 2048 pages = 8 MiB refault
        result = self.run_exec(batches=4, refault_limit=4 * MIB)
        self.assertEqual(result.stop_reason, STOP["refault"])
        self.assertEqual(result.batches_attempted, 1)
        self.assertEqual(self.batch_writes, 1)
        self.assertEqual(result.guard_refault_delta_bytes, 8 * MIB)
        self.assertEqual(result.guard_refault_total_bytes, 8 * MIB)

    def test_low_yield_stops_the_run(self):
        """Signal (c): a batch that moved none of its request has no marginal
        benefit; the round ends with that named reason instead of producing
        EAGAIN spam."""
        self.script = [(0, 0, 0)]  # kernel accepts, nothing moves
        result = self.run_exec(batches=4, min_yield_centi=MIN_YIELD_CENTI_DEFAULT)
        self.assertEqual(result.stop_reason, STOP["low_yield"])
        self.assertEqual(result.batches_attempted, 1)
        self.assertEqual(result.guard_yield_centi, 0)

    def test_healthy_run_reaches_the_budget_with_guard_armed(self):
        """The D2 production parameters must not stop a run that moves what it
        asks for: the guard ends runs sooner, it never shrinks what a healthy
        run may reclaim."""
        self.script = [(1 * MIB, 0, 0)]  # every batch fully honoured
        result = self.run_exec(batches=4, refault_limit=REFAULT_LIMIT_DEFAULT,
                               min_yield_centi=MIN_YIELD_CENTI_DEFAULT,
                               psi_stop_centi=1000)
        self.assertEqual(result.stop_reason, STOP["budget_met"])
        self.assertEqual(result.batches_accepted, 4)
        self.assertEqual(result.accepted_bytes, 4 * MIB)
        self.assertEqual(result.status, STATUS["ok"])
        self.assertEqual(result.guard_yield_centi, 10000)

    def test_unmonitored_refault_stays_minus_one_and_never_stops(self):
        """A kernel without refault counters is a documented gap: the field is
        -1 (unmeasured, never zero) and the refault stop cannot fire."""
        del self.stat["workingset_refault_file"]
        self.script = [(1 * MIB, 0, 0)]
        # pgrefault fallback absent too: write fixtures without either key.
        self.write_fixtures()
        result = self.run_exec(batches=2, refault_limit=1)
        self.assertEqual(result.guard_refault_delta_bytes, -1)
        self.assertEqual(result.guard_refault_total_bytes, -1)
        self.assertEqual(result.stop_reason, STOP["budget_met"])

    def test_pgrefault_fallback_is_sampled(self):
        """When workingset_refault_file is absent, the pgrefault series is the
        sampled source (same page-count convention as the adaptive run)."""
        del self.stat["workingset_refault_file"]
        self.stat["pgrefault"] = 0
        self.script = [(KIB * 512, 4096, 0)]  # 4096 pages = 16 MiB
        result = self.run_exec(batches=4, refault_limit=8 * MIB)
        self.assertEqual(result.stop_reason, STOP["refault"])
        self.assertEqual(result.guard_refault_delta_bytes, 16 * MIB)

    def test_disabled_guard_keeps_legacy_behaviour_but_still_transcribes(self):
        """Zero signals = the pre-guard loop exactly: the kernel moved half of
        every batch, the budget is never met, and the loop exhausts
        max_batches with stop reason NONE — while the transcript still records
        what the guard saw."""
        self.script = [(KIB * 512, 0, 0)]
        result = self.run_exec(batches=4)
        self.assertEqual(result.stop_reason, STOP["none"])
        self.assertEqual(result.batches_attempted, 4)
        self.assertEqual(result.guard_refault_delta_bytes, 0)
        self.assertEqual(result.guard_yield_centi, 5000)

    def test_guard_never_fires_before_any_batch(self):
        """The guard reviews COMPLETED batches; a run refused by the ownership
        or caps gates reports the old reasons, not a guard reason."""
        # No memory.reclaim in this scope copy: probe refuses, loop never runs.
        os.remove(os.path.join(self.scope, "memory.reclaim"))
        result = self.run_exec(batches=2, psi_stop_centi=1000)
        self.assertEqual(result.status, STATUS["not_delegated"])
        self.assertEqual(result.stop_reason, STOP["error"])
        self.assertEqual(result.batches_attempted, 0)
        self.assertEqual(result.guard_yield_centi, -1)

    # ---- naming / ABI -----------------------------------------------------

    def test_guard_stop_names_are_stable(self):
        self.assertEqual(self.lib.mr_bal_exec_stop_name(STOP["refault"]).decode(),
                         "refault")
        self.assertEqual(self.lib.mr_bal_exec_stop_name(STOP["low_yield"]).decode(),
                         "low_yield")

    def test_struct_mirrors_match_the_c_abi(self):
        """The guard fields were appended to both C structs; the mirrors must
        grow with them or mr_bal_exec_run's memset writes past the object."""
        sizes = {}
        source = (
            "#define _GNU_SOURCE\n"
            "#include <stdio.h>\n"
            '#include "balance_exec.h"\n'
            "int main(void) {\n"
            '    printf("config %zu\\n", sizeof(struct mr_bal_exec_config));\n'
            '    printf("result %zu\\n", sizeof(struct mr_bal_exec_result));\n'
            "    return 0;\n"
            "}\n"
        )
        tmp = tempfile.mkdtemp(prefix="memreduct-guard-abi-")
        try:
            src = os.path.join(tmp, "sizes.c")
            exe = os.path.join(tmp, "sizes")
            with open(src, "w") as handle:
                handle.write(source)
            built = subprocess.run(
                ["cc", "-std=c11", "-I", NATIVE, src, "-o", exe],
                capture_output=True, text=True)
            if built.returncode != 0:
                self.skipTest("no working C compiler to ask for sizeof()")
            ran = subprocess.run([exe], capture_output=True, text=True)
            for line in ran.stdout.splitlines():
                key, value = line.split()
                sizes[key] = int(value)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(ctypes.sizeof(ExecConfig), sizes["config"])
        self.assertEqual(ctypes.sizeof(ExecResult), sizes["result"])

    # ---- R10 reclaim→exec stop translation -------------------------------

    def test_translate_reclaim_stop_maps_every_reclaim_value(self):
        """Pin the reclaim→exec stop table value-by-value (R10).

        The two enums collide on numbers: reclaim 3 is "kernel has no
        memory.reclaim" while exec 3 is "error", and reclaim 4 is "error"
        while exec 4 is "budget_met". The mapping is therefore an explicit
        per-value table, and this test pins every value so no future enum
        reshuffle can silently move a boundary: the shared prefix 0,1,2,5,6
        keeps its number, reclaim 3 (unsupported) gets its own exec value 7
        instead of folding into error, reclaim 7..14 map one-to-one onto the
        exec values appended with them, and anything unknown (including
        reclaim 15, exec values, and negatives) becomes exec 16 UNKNOWN,
        never a guess.
        """
        translate = self.lib.mr_bal_exec_translate_reclaim_stop
        expected = {
            0: 0,   # none -> none
            1: 1,   # no_cold_pages -> no_cold_pages
            2: 2,   # stall_rising -> stall
            3: 7,   # unsupported -> its own value, NOT exec 3 (error)
            4: 3,   # error -> error
            5: 5,   # refault -> refault
            6: 6,   # low_yield -> low_yield
            7: 8,   # global_psi_absolute
            8: 9,   # local_psi_unavailable
            9: 10,  # zram_cost
            10: 11,  # swap_io
            11: 12,  # measurement_unavailable
            12: 13,  # eagain_ask_unmet
            13: 14,  # eagain_partial_reclaimed
            14: 15,  # eagain_unverifiable
        }
        for reclaim_stop, exec_stop in expected.items():
            self.assertEqual(
                translate(reclaim_stop), exec_stop,
                msg="reclaim stop %d must translate to exec stop %d"
                    % (reclaim_stop, exec_stop))
        for unknown in (-2, -1, 15, 16, 17, 100):
            self.assertEqual(
                translate(unknown), 16,
                msg="unknown reclaim stop %d must become exec UNKNOWN(16)"
                    % unknown)

    def test_translate_reclaim_stop_is_injective_on_reclaim_domain(self):
        """The translation must not merge two different reclaim stops.

        Every distinct reclaim stop 0..14 must land on a distinct exec stop:
        the executor's guard decisions, scheduler bookkeeping and GUI wording
        all key off this value, so collapsing two reclaim reasons into one
        exec reason would silently erase information (e.g. "kernel refused
        with partial reclaim measured" must stay separable from "kernel
        refused, counters unreadable"). Unknown inputs may share UNKNOWN;
        the defined domain may not.
        """
        translate = self.lib.mr_bal_exec_translate_reclaim_stop
        seen = {}
        for reclaim_stop in range(0, 15):
            exec_stop = translate(reclaim_stop)
            self.assertNotIn(
                exec_stop, seen,
                msg="reclaim stops %d and %d both translate to exec stop %d"
                    % (seen.get(exec_stop, -1), reclaim_stop, exec_stop))
            seen[exec_stop] = reclaim_stop
        # Exactly 15 distinct exec values for 15 distinct reclaim values.
        self.assertEqual(len(seen), 15)

    def test_translate_reclaim_stop_names_track_the_mapping(self):
        """Every translated value must carry an honest stop name.

        A translation to 7..16 is only useful if mr_bal_exec_stop_name has a
        word for it; otherwise the GUI would fall back to "invalid". This
        pins name(value) for the full appended vocabulary.
        """
        translate = self.lib.mr_bal_exec_translate_reclaim_stop
        stop_name = self.lib.mr_bal_exec_stop_name
        expected_names = {
            0: "none", 1: "no_cold_pages", 2: "stall", 3: "error",
            4: "budget_met", 5: "refault", 6: "low_yield",
            7: "unsupported", 8: "global_psi_absolute",
            9: "local_psi_unavailable", 10: "zram_cost", 11: "swap_io",
            12: "measurement_unavailable", 13: "eagain_ask_unmet",
            14: "eagain_partial_reclaimed", 15: "eagain_unverifiable",
            16: "unknown", 17: "invalid",
        }
        for value, name in expected_names.items():
            self.assertEqual(stop_name(value).decode(), name)
        # The translation of every reclaim value must be a named exec stop.
        for reclaim_stop in range(0, 15):
            exec_stop = translate(reclaim_stop)
            self.assertNotEqual(stop_name(exec_stop).decode(), "invalid")


if __name__ == "__main__":
    unittest.main()
