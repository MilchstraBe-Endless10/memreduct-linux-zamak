"""R7 executor cost guards and dynamic batch start (Agent B).

Extends the tests/test_balance_exec_guard.py fixture pattern to the
adaptive batch loop (mr_bal_reclaim_run_adaptive) through the new
tests/r7_runner.c harness: the write seam updates a fixture scope, and
the zram (mm_stat compr_data_size) and swap (vmstat pswpin/pswpout)
sources are scripted readers installed through the
mr_bal_test_set_zram_reader / mr_bal_test_set_swap_reader seams.

Covered here:
  - MR_BAL_STOP_ZRAM_COST / MR_BAL_STOP_SWAP_IO: armed guards stop the
    run and name themselves; 0 (the default) disables a guard and keeps
    the pre-R7 behaviour exactly;
  - fail-closed: an armed guard whose reading is missing refuses the
    round with ZERO writes (baseline check before the capability probe)
    or stops it mid-round, never trusting a substitute;
  - dynamic batch_start (config.batch_start_bytes = 0): the probe batch
    at batch_min derives the first real batch from its measured
    acceptance (>=80% -> 4x, 40-80% -> 2x, <40% -> floor + tightened);
  - non-regression: the enum values, names and semantics of every
    pre-existing stop, the EAGAIN-never-retries rule, and the
    batches-only-shrink rule (the probe is the one sanctioned size-up).

Everything runs against fixtures: no real cgroup, no real /sys/block,
no real /proc/vmstat, no privileged call.

Run: python3 -m unittest tests.test_r7_exec_guards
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

# enum mr_bal_stop — mirrored, so a value change is caught here and not
# by a silent name lookup. Existing values 0..8 must never move; the R7
# values are appended at 9/10.
STOP = {
    "none": 0,
    "no_cold_pages": 1,
    "stall_rising": 2,
    "unsupported": 3,
    "error": 4,
    "refault": 5,
    "low_yield": 6,
    "global_psi_absolute": 7,
    "local_psi_unavailable": 8,
    "zram_cost": 9,
    "swap_io": 10,
}

RUN_STATUS = {"ok": 0, "partial": 1, "stopped": 2, "unsupported": 3}


class ExecGuardsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="memreduct-r7-exec-")
        cls.runner = os.path.join(cls.tmp, "r7_runner")
        subprocess.run(
            ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
             "-pedantic", "-I", NATIVE,
             os.path.join(NATIVE, "balance_reclaim.c"),
             os.path.join(NATIVE, "balance_policy.c"),
             os.path.join(ROOT, "tests", "r7_runner.c"),
             "-o", cls.runner],
            check=True, capture_output=True, text=True)
        # A second build as a .so, for the enum-name contract checks.
        cls.lib_path = os.path.join(cls.tmp, "libr7.so")
        subprocess.run(
            ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
             "-pedantic", "-shared", "-fPIC", "-I", NATIVE,
             os.path.join(NATIVE, "balance_reclaim.c"),
             os.path.join(NATIVE, "balance_policy.c"), "-o", cls.lib_path],
            check=True, capture_output=True, text=True)
        cls.lib = ctypes.CDLL(cls.lib_path)
        cls.lib.mr_bal_stop_name.argtypes = [ctypes.c_int64]
        cls.lib.mr_bal_stop_name.restype = ctypes.c_char_p

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.scope = tempfile.mkdtemp(prefix="r7scope-", dir=self.tmp)
        self.stat = {"anon": 0, "file": 16 * MIB,
                     "workingset_refault_file": 0}
        self.current = 32 * MIB
        with open(os.path.join(self.scope, "memory.stat"), "w") as h:
            for key, value in self.stat.items():
                h.write(f"{key} {value}\n")
        with open(os.path.join(self.scope, "memory.current"), "w") as h:
            h.write(f"{self.current}\n")
        open(os.path.join(self.scope, "memory.reclaim"), "w").close()

    def run_round(self, specs, budget=8 * MIB, batch_start=1 * MIB,
                  batch_min=1 * MIB, max_batches=8, psi_stop=0, psi_rise=0,
                  refault_limit_pages=0, min_yield=0, zram_limit=0,
                  swap_limit=0, zram_list="none", swap_list="none"):
        """One scripted round. Returns the parsed key=value output."""
        psi = "none"
        ran = subprocess.run(
            [self.runner, self.scope, specs, psi, str(budget),
             str(batch_start), str(batch_min), str(max_batches),
             str(psi_stop), str(psi_rise), str(refault_limit_pages),
             str(min_yield), str(zram_limit), str(swap_limit),
             zram_list, swap_list],
            capture_output=True, text=True, timeout=120)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        out = {}
        for line in ran.stdout.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                out[key] = value
        return out

    @staticmethod
    def writes(out):
        return [int(x) for x in out["writes"].split(",") if x]

    # ---- zram cost guard --------------------------------------------------

    def test_zram_cost_guard_stops_and_names_itself(self):
        """Round-cumulative compr growth past the cap ends the run: the
        compression is a COST the run is paying, not a gain."""
        # zram reads: 1 round baseline + 1 after each batch.
        out = self.run_round("accept:256:0;accept:256:0", zram_limit=2 * MIB,
                             zram_list="1000000,4145728,4145728")
        self.assertEqual(out["stop"], "zram_cost")
        self.assertEqual(out["status"], "partial")
        # cumulative compr growth = (1000000 + 3 MiB) - 1000000
        self.assertEqual(int(out["zram_delta_bytes"]), 3 * MIB)
        self.assertEqual(int(out["accepted_batches"]), 1)
        # Exactly one real batch write after the probe (writes[0] = 0-byte
        # probe request), then the stop: no further batch was issued.
        self.assertEqual(self.writes(out)[1:], [1 * MIB])

    def test_zram_at_the_limit_does_not_stop(self):
        """'超过' is strict: at the cap the run continues."""
        out = self.run_round("accept:256:0;accept:256:0", zram_limit=2 * MIB,
                             zram_list="0,0,%d,%d" % (2 * MIB, 2 * MIB))
        self.assertEqual(out["stop"], "none")
        self.assertEqual(out["status"], "ok")

    def test_zram_guard_disabled_by_default_never_stops(self):
        """Default 0 = disabled: the same readings that stop an armed
        guard leave the pre-R7 behaviour untouched."""
        out = self.run_round("accept:256:0;accept:256:0", budget=2 * MIB,
                             zram_list="0,0,%d,%d" % (999 * MIB, 999 * MIB),
                             swap_list="0:0,0:0,999999:0,999999:0")
        self.assertEqual(out["stop"], "none")
        self.assertEqual(out["status"], "ok")
        self.assertEqual(int(out["accepted_batches"]), 2)

    def test_zram_unavailable_fails_closed_before_any_write(self):
        """Armed but unreadable: the round is refused with ZERO writes —
        not even the capability probe. A missing reading is unknown,
        never a zero cost."""
        out = self.run_round("accept:256:0", zram_limit=2 * MIB,
                             zram_list="unavailable")
        self.assertEqual(out["stop"], "zram_cost")
        self.assertEqual(out["status"], "stopped")
        self.assertEqual(int(out["attempts"]), 0)
        self.assertEqual(self.writes(out), [])
        self.assertEqual(int(out["zram_delta_bytes"]), -1)

    def test_zram_read_failure_midround_fails_closed(self):
        """A reader that answered at the baseline and then went missing
        stops the round under the guard's own name."""
        out = self.run_round("accept:256:0;accept:256:0", zram_limit=2 * MIB,
                             zram_list="0,none")
        self.assertEqual(out["stop"], "zram_cost")
        self.assertEqual(self.writes(out)[1:], [1 * MIB])

    # ---- swap I/O guard ---------------------------------------------------

    def test_swap_io_guard_stops_and_names_itself(self):
        """A batch-window swap rate over the cap ends the run: the
        machine is already hauling pages to and from swap."""
        out = self.run_round("accept:256:0;accept:256:0", swap_limit=1000,
                             swap_list="0:0,0:0,5:0,5:0")
        self.assertEqual(out["stop"], "swap_io")
        self.assertEqual(out["status"], "partial")
        self.assertGreaterEqual(int(out["swap_rate_pages_per_s"]), 1000)
        self.assertEqual(self.writes(out)[1:], [1 * MIB])

    def test_swap_guard_disabled_by_default_never_stops(self):
        out = self.run_round("accept:256:0;accept:256:0",
                             swap_list="0:0,0:0,999999:0,999999:0")
        self.assertEqual(out["stop"], "none")
        self.assertEqual(out["status"], "ok")

    def test_swap_unavailable_fails_closed_before_any_write(self):
        out = self.run_round("accept:256:0", swap_limit=1000,
                             swap_list="unavailable")
        self.assertEqual(out["stop"], "swap_io")
        self.assertEqual(out["status"], "stopped")
        self.assertEqual(int(out["attempts"]), 0)
        self.assertEqual(self.writes(out), [])

    # ---- dynamic batch start ---------------------------------------------

    def test_dynamic_start_full_acceptance_derives_four_times(self):
        """batch_start=0 opens with the probe at batch_min; a fully
        accepted probe (>=80%) derives a 4x first real batch."""
        out = self.run_round("accept:256:0;accept:1024:0;accept:1024:0;"
                             "accept:1024:0", budget=16 * MIB,
                             batch_start=0)
        self.assertEqual(int(out["probe_accept_centi"]), 10000)
        self.assertEqual(self.writes(out),
                         [0, 1 * MIB, 4 * MIB, 4 * MIB, 4 * MIB, 3 * MIB])
        self.assertEqual(out["stop"], "none")
        self.assertEqual(out["status"], "ok")

    def test_dynamic_start_partial_acceptance_derives_twice(self):
        """40-80% acceptance derives a 2x first real batch."""
        out = self.run_round("accept:154:0;accept:512:0;accept:512:0;"
                             "accept:512:0;accept:512:0;accept:512:0;"
                             "accept:512:0;accept:512:0",
                             budget=16 * MIB, batch_start=0)
        self.assertGreater(int(out["probe_accept_centi"]), 4000)
        self.assertLess(int(out["probe_accept_centi"]), 8000)
        # writes: [caps-probe, 1 MiB probe batch, then 2 MiB batches...]
        self.assertEqual(self.writes(out)[2], 2 * MIB)

    def test_dynamic_start_low_acceptance_keeps_floor_and_tightens(self):
        """<40% acceptance: the first real batch stays at the floor and
        the round runs strict — the effective min-yield floor doubles,
        so a later 30%-yield batch stops where it would have continued."""
        dynamic = self.run_round(
            "accept:64:0;accept:77:0;accept:77:0;accept:77:0;accept:77:0;"
            "accept:77:0;accept:77:0;accept:77:0",
            budget=8 * MIB, batch_start=0, min_yield=2000)
        self.assertEqual(int(dynamic["probe_accept_centi"]), 2500)
        # The probe batch itself passed the configured 20% floor; the
        # tightening binds from the next batch on, where the 30% yield
        # fails the doubled 40% floor.
        self.assertEqual(self.writes(dynamic)[1:], [1 * MIB, 1 * MIB])
        self.assertEqual(dynamic["stop"], "low_yield")
        self.assertEqual(int(dynamic["accepted_batches"]), 2)
        # Differential: the SAME script with a fixed batch_start never
        # tightens — the 30% batches pass the untouched 20% floor.
        fixed = self.run_round(
            "accept:64:0;accept:77:0;accept:77:0;accept:77:0;accept:77:0;"
            "accept:77:0;accept:77:0;accept:77:0",
            budget=8 * MIB, batch_start=1 * MIB, min_yield=2000)
        self.assertEqual(fixed["stop"], "none")
        self.assertEqual(fixed["status"], "ok")

    def test_dynamic_start_unreadable_counters_take_the_conservative_row(self):
        """Acceptance unknown (unreadable memory.stat): the probe cannot
        claim a rate, so the floor size holds and the round tightens —
        an unknown is never folded into a confident 100%."""
        os.chmod(os.path.join(self.scope, "memory.stat"), 0o000)
        os.chmod(os.path.join(self.scope, "memory.current"), 0o000)
        out = self.run_round("accept:64:0;accept:256:0;accept:256:0",
                             budget=4 * MIB, batch_start=0)
        self.assertEqual(int(out["probe_accept_centi"]), -1)
        self.assertEqual(self.writes(out)[1:],
                         [1 * MIB, 1 * MIB, 1 * MIB, 1 * MIB])
        for name in ("memory.stat", "memory.current"):
            os.chmod(os.path.join(self.scope, name), 0o600)

    def test_batches_never_grow_after_the_derivation(self):
        """The probe is the ONE sanctioned size-up. After it, sizes only
        shrink: four full batches at 4x, the last capped by the budget
        remainder, and nothing larger ever goes out."""
        out = self.run_round("accept:256:0;accept:1024:0;accept:1024:0;"
                             "accept:1024:0;accept:1024:0",
                             budget=12 * MIB, batch_start=0)
        sizes = self.writes(out)[1:]
        self.assertEqual(sizes[0], 1 * MIB)      # the probe
        self.assertTrue(all(s <= 4 * MIB for s in sizes[1:]))
        for earlier, later in zip(sizes[1:], sizes[2:]):
            self.assertLessEqual(later, earlier)

    # ---- non-regression ---------------------------------------------------

    def test_stop_enum_names_and_values_do_not_regress(self):
        """Every pre-existing stop keeps its number and its name; the R7
        values are appended at 9/10 and nothing else moved."""
        for name, value in STOP.items():
            self.assertEqual(
                self.lib.mr_bal_stop_name(value).decode(), name,
                f"stop {name} must keep value {value}")

    def test_eagain_stops_as_no_cold_pages_and_never_retries(self):
        out = self.run_round("eagain;accept:256:0", max_batches=8)
        self.assertEqual(out["stop"], "no_cold_pages")
        self.assertEqual(int(out["attempts"]), 1)
        self.assertEqual(self.writes(out)[1:], [1 * MIB])

    def test_refault_stop_semantics_unchanged(self):
        out = self.run_round("accept:256:2048;accept:256:0",
                             refault_limit_pages=1024)
        self.assertEqual(out["stop"], "refault")
        self.assertEqual(int(out["attempts"]), 1)

    def test_low_yield_stop_semantics_unchanged(self):
        out = self.run_round("accept:0:0;accept:256:0", min_yield=2000)
        self.assertEqual(out["stop"], "low_yield")
        self.assertEqual(int(out["attempts"]), 1)

    def test_fixed_batch_start_behaviour_is_untouched(self):
        """A positive batch_start bypasses the probe entirely: same
        sizes, same stop as before R7."""
        out = self.run_round("accept:256:0;accept:256:0", budget=2 * MIB,
                             batch_start=1 * MIB)
        self.assertEqual(self.writes(out), [0, 1 * MIB, 1 * MIB])
        self.assertEqual(out["stop"], "none")
        self.assertEqual(out["status"], "ok")
        self.assertEqual(int(out["probe_accept_centi"]), -1)


if __name__ == "__main__":
    unittest.main()
