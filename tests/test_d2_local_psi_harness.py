"""D2-B (issue #33): cgroup-local PSI guard at the EXECUTOR level.

Drives mr_bal_reclaim_run_adaptive through the C harness
(tests/d2_adaptive_harness.c) and checks the final coordinator contract:

- the local rise guard reads the TARGET cgroup's own memory.pressure
  (some avg10), never the machine-wide file;
- a missing / unreadable / malformed / some-less local reading fails
  closed: the whole round is refused with ZERO writes (not even the
  zero-byte capability probe) and never folded into 0;
- the machine-wide PSI keeps only the ABSOLUTE hard stop, named
  global_psi_absolute, and its relative swing never shrinks a batch;
- a local rise over the round baseline only SHRINKS the next batch;
- the four stop reasons are distinguishable by name, and every stop
  names its PSI source, sample, threshold and batch index;
- every sample and decision is logged as a per-run psi_event with
  source (1 global / 2 local) and kind (1 sample / 2 stop / 3 shrink).

Policy-layer and cross-layer tests live elsewhere (Agent B's files);
this file owns the executor only.
"""

import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NATIVE = os.path.join(ROOT, "native")
MIB = 1024 * 1024
PAGE = 4096

# Mr_BAL_PSI_VALUE_UNKNOWN: a uint32_t cannot hold -1, so a missing
# reading is reported as the sentinel; the harness prints it as -1.
UNKNOWN = 0xFFFFFFFF

VALID_PRESSURE = ("some avg10=4.50 avg60=0.00 avg300=0.00 total 0 0 0\n"
                  "full avg10=0.00 avg60=0.00 avg300=0.00 total 0 0 0\n")


class LocalPsiHarnessTest(unittest.TestCase):
    """The executor loop against the cgroup-local PSI contract."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="memreduct-localpsi-")
        cls.harness = os.path.join(cls.tmp, "d2_adaptive_harness")
        subprocess.run(
            ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
             "-pedantic", "-I", NATIVE,
             os.path.join(ROOT, "tests", "d2_adaptive_harness.c"),
             os.path.join(NATIVE, "balance_reclaim.c"),
             os.path.join(NATIVE, "balance_policy.c"),
             "-o", cls.harness],
            check=True, capture_output=True, text=True,
        )

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.scope = tempfile.mkdtemp(prefix="scope-", dir=self.tmp)
        with open(os.path.join(self.scope, "memory.stat"), "w",
                  encoding="ascii") as fh:
            fh.write("anon 0\nfile %d\nworkingset_refault_file 0\n"
                     % (512 * MIB))
        open(os.path.join(self.scope, "memory.reclaim"), "w").close()

    def tearDown(self):
        shutil.rmtree(self.scope, ignore_errors=True)

    def run_scenario(self, specs, psi, local=None, budget=32 * MIB,
                     batch_start=8 * MIB, batch_min=1 * MIB,
                     max_batches=8, psi_stop=1000, psi_rise=300,
                     refault_pages=(32 * MIB) // PAGE):
        """Run the harness. `local` is the 11th parameter
        (<local-psi-list>); None omits it (the fail-closed default)."""
        argv = [self.harness, self.scope, specs, psi, str(budget),
                str(batch_start), str(batch_min), str(max_batches),
                str(psi_stop), str(psi_rise), str(refault_pages)]
        if local is not None:
            argv.append(local)
        proc = subprocess.run(argv, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = {}
        events = []
        for line in proc.stdout.splitlines():
            key, _, value = line.partition("=")
            if key == "psi_event":
                events.append(value)
            else:
                out[key] = value
        out["psi_events"] = events
        return out

    # ---- the real read path (no seam): parsing a genuine file ----------

    def test_real_file_parsed_and_used_as_baseline(self):
        # Standard kernel text (some line first, then full) is parsed by
        # the real reader: 4.50% -> 450 centi, and the round proceeds.
        out = self.run_scenario("accept:2048:0", "300,300", local="real:450")
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["stop"], "none")
        self.assertEqual(out["psi_local_available"], "1")
        self.assertEqual(out["psi_local_round_start"], "450")
        self.assertEqual(out["local_psi_round_start"], "450")
        # Event log: the baseline local sample, batch 0 = 写前, source 2.
        self.assertIn("0,2,1,450,300", out["psi_events"])

    def test_real_file_rewritten_midround_drives_shrink(self):
        # The accepted batch's spec rewrites the fixture file; the next
        # post-batch read goes through the real parser again.
        out = self.run_scenario("accept:2048:0:900;accept:1024:0",
                                "300,300,300,300,300,300",
                                local="real:300",
                                budget=12 * MIB, max_batches=4)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["batch_calls"], "2")
        self.assertEqual(out["accepted"], str(12 * MIB))  # 8 MiB + 4 MiB
        # shrink decision: source 2 (local), kind 3, at the risen value
        self.assertIn("1,2,3,900,300", out["psi_events"])

    # ---- fail-closed: a missing reading is never folded into 0 ---------

    def assert_refused_before_any_write(self, out):
        self.assertEqual(out["status"], "stopped")
        self.assertEqual(out["stop"], "local_psi_unavailable")
        self.assertEqual(out["attempted"], "0")
        self.assertEqual(out["batch_calls"], "0")
        self.assertEqual(out["probe_calls"], "0",
                         "even the zero-byte probe must be refused")
        self.assertEqual(out["stopped_early"], "1")
        self.assertEqual(out["psi_local_available"], "0")
        self.assertEqual(out["psi_local_round_start"], "-1")
        self.assertEqual(out["stop_psi_source"], "local")
        self.assertEqual(out["stop_psi_value"], "-1")
        self.assertEqual(out["stop_psi_threshold"], "300")
        self.assertEqual(out["stop_batch_index"], "0")
        self.assertEqual(out["psi_events"], ["0,2,2,-1,300"])

    def test_default_without_local_list_fails_closed(self):
        # 10-argument call, psi_rise armed: the absent local list means
        # "unavailable" — the new fail-closed semantic.
        out = self.run_scenario("accept:2048:0", "300,300")
        self.assert_refused_before_any_write(out)

    def test_missing_file_fails_closed(self):
        out = self.run_scenario("accept:2048:0", "300,300", local="real:none")
        self.assert_refused_before_any_write(out)

    @unittest.skipIf(os.geteuid() == 0,
                     "root reads chmod-000 files; EACCES cannot be simulated")
    def test_permission_denied_fails_closed(self):
        # Pre-create the fixture and deny reads; the harness cannot rewrite
        # an unreadable file, so the real reader gets EACCES.
        with open(os.path.join(self.scope, "memory.pressure"), "w",
                  encoding="ascii") as fh:
            fh.write(VALID_PRESSURE)
        os.chmod(os.path.join(self.scope, "memory.pressure"), 0o000)
        try:
            out = self.run_scenario("accept:2048:0", "300,300",
                                    local="real:450")
            self.assert_refused_before_any_write(out)
        finally:
            os.chmod(os.path.join(self.scope, "memory.pressure"), 0o644)

    def test_malformed_file_fails_closed(self):
        out = self.run_scenario("accept:2048:0", "300,300", local="real:bad")
        self.assert_refused_before_any_write(out)

    def test_full_only_file_fails_closed(self):
        # A file without a "some" line is not a reading; the full line's
        # avg10 must never be mistaken for one.
        out = self.run_scenario("accept:2048:0", "300,300",
                                local="real:nosome")
        self.assert_refused_before_any_write(out)

    def test_seam_unavailable_token_fails_closed(self):
        out = self.run_scenario("accept:2048:0", "300,300", local="none")
        self.assert_refused_before_any_write(out)

    def test_rise_guard_disabled_leaves_default_free(self):
        # psi_rise=0: no local reading is consulted at all, so the absent
        # local list is harmless — old-style rounds run unchanged.
        out = self.run_scenario("accept:2048:0", "300,300", psi_rise=0)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["psi_local_available"], "0")
        self.assertEqual(out["psi_local_round_start"], "-1")
        # events exist (global samples), but none from the local source
        self.assertEqual([e for e in out["psi_events"]
                          if e.split(",")[1] == "2"], [])

    # ---- global absolute stop vs local shrink ---------------------------

    def test_global_ceiling_before_first_batch_zero_writes(self):
        out = self.run_scenario("accept:2048:0", "1000,1000", psi_rise=0)
        self.assertEqual(out["status"], "stopped")
        self.assertEqual(out["stop"], "global_psi_absolute")
        self.assertEqual(out["accepted"], "0")
        self.assertEqual(out["batch_calls"], "0")
        self.assertEqual(out["stop_psi_source"], "global")
        self.assertEqual(out["stop_psi_value"], "1000")
        self.assertEqual(out["stop_psi_threshold"], "1000")
        self.assertEqual(out["stop_batch_index"], "0")
        # sample + stop decision, both source 1 (global)
        self.assertEqual(out["psi_events"], ["0,1,1,1000,1000",
                                             "0,1,2,1000,1000"])

    def test_global_ceiling_after_batch_stops_before_next(self):
        out = self.run_scenario("accept:2048:0;accept:2048:0",
                                "300,300,1000,1000", psi_rise=0)
        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["stop"], "global_psi_absolute")
        self.assertEqual(out["accepted_batches"], "1")
        self.assertEqual(out["batch_calls"], "1")
        self.assertEqual(out["stop_psi_source"], "global")
        self.assertEqual(out["stop_psi_value"], "1000")
        self.assertEqual(out["stop_batch_index"], "1")
        self.assertIn("1,1,2,1000,1000", out["psi_events"])

    def test_local_rise_shrinks_next_batch_but_never_stops(self):
        # Baseline 300, post-batch 600 (rise 300 = psi_rise): the next
        # batch halves (8 MiB -> 4 MiB); the round itself completes.
        out = self.run_scenario("accept:2048:0;accept:2048:0",
                                "300,300,300,300,300,300",
                                local="300,600",
                                budget=12 * MIB, max_batches=4)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["stop"], "none")
        self.assertEqual(out["batch_calls"], "2")
        self.assertEqual(out["accepted"], str(12 * MIB))  # 8 MiB + 4 MiB
        self.assertEqual(out["stop_psi_source"], "none")
        # baseline sample (batch 0), post-batch samples (batch 1..3), and a
        # shrink decision after each risen reading
        self.assertIn("0,2,1,300,300", out["psi_events"])
        self.assertIn("1,2,1,600,300", out["psi_events"])
        self.assertIn("1,2,3,600,300", out["psi_events"])

    def test_global_swing_never_shrinks(self):
        # Machine-wide PSI jumps 100 -> 400 while the cgroup stays flat:
        # no shrink (batch stays 8 MiB), no stop under the 1000 ceiling.
        out = self.run_scenario("accept:2048:0;accept:2048:0",
                                "100,400,400,400,400,400",
                                local="300,300,300",
                                budget=16 * MIB, max_batches=4)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["batch_calls"], "2")
        self.assertEqual(out["accepted"], str(16 * MIB))  # two full 8 MiB
        self.assertEqual([e for e in out["psi_events"]
                          if e.split(",")[1] == "2" and e.split(",")[2] == "3"],
                         [], "a global swing must never shrink a batch")

    def test_midround_local_read_failure_stops_before_next_write(self):
        # The baseline read succeeded; the post-batch read answers -1.
        # The batch already landed (partial), the next write is refused.
        out = self.run_scenario("accept:2048:0;accept:2048:0",
                                "300,300,300,300,300,300",
                                local="300,none")
        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["stop"], "local_psi_unavailable")
        self.assertEqual(out["attempted"], "1")
        self.assertEqual(out["batch_calls"], "1")
        self.assertEqual(out["stop_psi_source"], "local")
        self.assertEqual(out["stop_psi_value"], "-1")
        self.assertEqual(out["stop_psi_threshold"], "300")
        self.assertEqual(out["stop_batch_index"], "1")
        self.assertIn("1,2,2,-1,300", out["psi_events"])

    # ---- the other stop reasons keep their names ------------------------

    def test_eagain_reports_ask_unmet(self):
        # R8 A5: EAGAIN no longer folds into no_cold_pages; with the
        # counters readable and nothing moved the honest name is
        # eagain_ask_unmet. Policy unchanged: stopped, never retried.
        out = self.run_scenario("eagain", "300,300", psi_rise=0)
        self.assertEqual(out["status"], "stopped")
        self.assertEqual(out["stop"], "eagain_ask_unmet")
        self.assertEqual(out["stop_batch_index"], "1")

    def test_refault_keeps_name(self):
        out = self.run_scenario("accept:2048:1024", "300,300,300,300",
                                psi_rise=0, refault_pages=256)
        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["stop"], "refault")
        self.assertEqual(out["stop_psi_source"], "none")
        self.assertEqual(out["stop_batch_index"], "1")

    def test_low_yield_keeps_name(self):
        out = self.run_scenario("accept:0:0", "300,300,300,300", psi_rise=0)
        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["stop"], "low_yield")
        self.assertEqual(out["stop_psi_source"], "none")

    # ---- event log capacity --------------------------------------------

    def test_event_log_bounded_at_16_without_crash(self):
        # 20 calm batches would emit >16 events; recording stops at 16 and
        # the run itself completes normally.
        specs = ";".join(["accept:2048:0"] * 20)
        out = self.run_scenario(specs, "300", local="300",
                                budget=160 * MIB, max_batches=20)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["batch_calls"], "20")
        self.assertEqual(out["psi_event_count"], "16")
        self.assertEqual(len(out["psi_events"]), 16)


if __name__ == "__main__":
    unittest.main()
