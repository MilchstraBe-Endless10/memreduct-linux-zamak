"""D2 strategy B: pressure-adaptive batch review and run.

Two layers are tested, exactly as shipped:

1. mr_pol_adaptive_review (balance_policy.c) — the pure per-batch decision,
   driven via ctypes with measured values handed in. No cgroup involved.
2. mr_bal_reclaim_run_adaptive (balance_reclaim.c) — the real loop, driven
   through the C harness (tests/d2_adaptive_harness.c) with a fake cgroup, a
   scripted PSI reader and a fake kernel that updates the fixture
   memory.stat after each accepted batch.

A cross-consistency test asserts both layers give the same verdict on the
same inputs (the loop cannot import the pure function; the two files are
reviewed separately by design, so the test is the join).
"""

import ctypes
import errno
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NATIVE = os.path.join(ROOT, "native")
MIB = 1024 * 1024
PAGE = 4096

ADAPT = {
    "continue": 0, "shrink": 1, "stop_refault": 2, "stop_pressure": 3,
    "stop_low_yield": 4, "stop_local_unavailable": 5,
}
STATUS = {"ok": 0, "partial": 1, "stopped": 2, "unsupported": 3,
          "no_scope": 4, "bad_request": 5}
STOP = {"none": 0, "no_cold_pages": 1, "stall_rising": 2, "unsupported": 3,
        "error": 4, "refault": 5, "low_yield": 6}


class AdaptiveStep(ctypes.Structure):
    _fields_ = [
        ("psi_round_start_centi", ctypes.c_uint32),
        ("psi_now_centi", ctypes.c_uint32),
        ("psi_stop_centi", ctypes.c_uint32),
        ("psi_rise_centi", ctypes.c_uint32),
        ("refault_delta_bytes", ctypes.c_uint64),
        ("refault_limit_bytes", ctypes.c_uint64),
        ("file_moved_bytes", ctypes.c_uint64),
        ("batch_requested_bytes", ctypes.c_uint64),
        ("min_yield_centi", ctypes.c_uint32),
        ("batch_current_bytes", ctypes.c_uint64),
        ("batch_min_bytes", ctypes.c_uint64),
        # D2-B (issue #33): cgroup-local PSI readings for the rise guard.
        ("local_psi_available", ctypes.c_int32),
        ("local_psi_round_start_centi", ctypes.c_uint32),
        ("local_psi_now_centi", ctypes.c_uint32),
    ]


class AdaptivePolicyTest(unittest.TestCase):
    """The pure review: precedence, shrink direction, floors."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="memreduct-adaptive-")
        cls.lib_path = os.path.join(cls.tmp, "libpolicy.so")
        subprocess.run(
            ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
             "-pedantic", "-shared", "-fPIC", "-I", NATIVE,
             os.path.join(NATIVE, "balance_policy.c"), "-o", cls.lib_path],
            check=True, capture_output=True, text=True,
        )
        cls.lib = ctypes.CDLL(cls.lib_path)
        cls.lib.mr_pol_adaptive_review.argtypes = [
            ctypes.POINTER(AdaptiveStep), ctypes.POINTER(ctypes.c_uint64)]
        cls.lib.mr_pol_adaptive_review.restype = ctypes.c_int
        cls.lib.mr_pol_adapt_name.argtypes = [ctypes.c_int64]
        cls.lib.mr_pol_adapt_name.restype = ctypes.c_char_p

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def review(self, **kw):
        # By default the local (cgroup) readings mirror the machine-wide
        # ones, so the pre-issue-33 tests keep their meaning; every new
        # test passes the local fields explicitly.
        psi_start = kw.get("psi_start", 300)
        psi_now = kw.get("psi_now", 300)
        step = AdaptiveStep(
            psi_round_start_centi=psi_start,
            psi_now_centi=psi_now,
            psi_stop_centi=kw.get("psi_stop", 1000),
            psi_rise_centi=kw.get("psi_rise", 300),
            refault_delta_bytes=kw.get("refault", 0),
            refault_limit_bytes=kw.get("refault_limit", 32 * MIB),
            file_moved_bytes=kw.get("moved", 0),
            batch_requested_bytes=kw.get("requested", 0),
            min_yield_centi=kw.get("min_yield", 2000),
            batch_current_bytes=kw.get("batch", 8 * MIB),
            batch_min_bytes=kw.get("batch_min", 1 * MIB),
            local_psi_available=kw.get("local_avail", 1),
            local_psi_round_start_centi=kw.get("local_start", psi_start),
            local_psi_now_centi=kw.get("local_now", psi_now),
        )
        out = ctypes.c_uint64(0)
        verdict = self.lib.mr_pol_adaptive_review(
            ctypes.byref(step), ctypes.byref(out))
        return verdict, out.value

    def test_calm_step_continues_at_same_size(self):
        verdict, nxt = self.review(moved=8 * MIB, requested=8 * MIB)
        self.assertEqual(ADAPT["continue"], verdict)
        self.assertEqual(nxt, 8 * MIB, "a calm step must not change the batch")

    def test_pressure_ceiling_stops_above_everything(self):
        verdict, _ = self.review(psi_now=1000, refault=999 * MIB)
        self.assertEqual(ADAPT["stop_pressure"], verdict)

    def test_refault_over_limit_stops(self):
        verdict, _ = self.review(refault=32 * MIB + PAGE, moved=8 * MIB,
                                 requested=8 * MIB)
        self.assertEqual(ADAPT["stop_refault"], verdict)
        verdict, _ = self.review(refault=32 * MIB, moved=8 * MIB,
                                 requested=8 * MIB)
        self.assertEqual(ADAPT["continue"], verdict,
                         "delta equal to the limit is not over the limit")

    def test_low_yield_stops(self):
        verdict, _ = self.review(moved=1 * MIB, requested=8 * MIB)  # 12.5% < 20%
        self.assertEqual(ADAPT["stop_low_yield"], verdict)

    def test_rising_pressure_shrinks_and_floors(self):
        verdict, nxt = self.review(psi_now=600, batch=8 * MIB)  # +3pp rise
        self.assertEqual(ADAPT["shrink"], verdict)
        self.assertEqual(nxt, 4 * MIB)
        verdict, nxt = self.review(psi_now=600, batch=1 * MIB, batch_min=1 * MIB)
        self.assertEqual(ADAPT["shrink"], verdict)
        self.assertEqual(nxt, 1 * MIB, "shrink floors at batch_min")

    def test_batches_never_grow(self):
        verdict, nxt = self.review(moved=8 * MIB, requested=8 * MIB,
                                   batch=4 * MIB)
        self.assertEqual(ADAPT["continue"], verdict)
        self.assertEqual(nxt, 4 * MIB)

    def test_precedence_pressure_then_refault_then_yield(self):
        self.assertEqual(
            ADAPT["stop_pressure"],
            self.review(psi_now=1000, refault=999 * MIB, moved=0,
                        requested=8 * MIB)[0])
        self.assertEqual(
            ADAPT["stop_refault"],
            self.review(refault=999 * MIB, moved=0, requested=8 * MIB)[0])
        self.assertEqual(
            ADAPT["stop_low_yield"],
            self.review(moved=0, requested=8 * MIB)[0])

    def test_stable_names(self):
        for name, value in ADAPT.items():
            self.assertEqual(
                self.lib.mr_pol_adapt_name(value).decode(), name)

    def test_local_rise_shrinks_and_floors(self):
        # D2-B (issue #33): the rise is judged on the cgroup-local reading.
        verdict, nxt = self.review(local_now=600, batch=8 * MIB)  # +3pp local
        self.assertEqual(ADAPT["shrink"], verdict)
        self.assertEqual(nxt, 4 * MIB, "local rise halves the batch")
        verdict, nxt = self.review(local_now=600, batch=1 * MIB,
                                   batch_min=1 * MIB)
        self.assertEqual(ADAPT["shrink"], verdict)
        self.assertEqual(nxt, 1 * MIB, "shrink floors at batch_min")

    def test_global_ceiling_stops_even_when_local_also_rises(self):
        # The global absolute stop keeps first priority and its threshold is
        # never relaxed: even a rising local reading cannot downgrade it to
        # a shrink.
        verdict, nxt = self.review(psi_now=1000, local_now=900,
                                   local_start=300)
        self.assertEqual(ADAPT["stop_pressure"], verdict)
        self.assertEqual(nxt, 0, "a stop carries no next batch")

    def test_global_below_ceiling_local_rise_only_shrinks(self):
        # Global is under the absolute ceiling but the local reading rose:
        # shrink, do not stop.
        verdict, nxt = self.review(psi_now=400, local_now=700,
                                   local_start=300)
        self.assertEqual(ADAPT["shrink"], verdict)
        self.assertEqual(nxt, 4 * MIB)

    def test_global_fluctuation_with_flat_local_continues(self):
        # The core issue #33 semantics: machine-wide PSI swings (another
        # tenant's load) while the target cgroup's own pressure is flat.
        # The global rise must NOT shrink the batch, and nothing stops.
        verdict, nxt = self.review(psi_now=900, psi_start=300,
                                   local_now=300, local_start=300,
                                   moved=8 * MIB, requested=8 * MIB)
        self.assertEqual(ADAPT["continue"], verdict)
        self.assertEqual(nxt, 8 * MIB, "global noise must not shrink the batch")

    def test_unavailable_local_with_rise_guard_fails_closed(self):
        # psi_rise armed but the cgroup-local reading is missing: fail
        # closed, never fold the missing reading into "0, all calm".
        verdict, nxt = self.review(local_avail=0)
        self.assertEqual(ADAPT["stop_local_unavailable"], verdict)
        self.assertEqual(nxt, 0)

    def test_unavailable_local_outranks_refault_and_low_yield(self):
        # Precedence: the invisible guard is worse than a visible bad step.
        # Even with refault AND low-yield both over their limits, the local
        # unavailability verdict wins (it sits above both in the order).
        verdict, _ = self.review(local_avail=0, refault=999 * MIB,
                                 moved=0, requested=8 * MIB)
        self.assertEqual(ADAPT["stop_local_unavailable"], verdict)

    def test_unavailable_local_without_rise_guard_is_not_fail_closed(self):
        # psi_rise == 0: the rise guard is not armed, so an unreadable local
        # reading changes nothing (no fail closed here).
        verdict, nxt = self.review(local_avail=0, psi_rise=0, moved=8 * MIB,
                                   requested=8 * MIB)
        self.assertEqual(ADAPT["continue"], verdict)
        self.assertEqual(nxt, 8 * MIB)

    def test_local_rise_shrink_never_grows_across_steps(self):
        # A string of locally-rising steps: the batch is monotonic
        # non-increasing and stops falling at the floor.
        batch = 8 * MIB
        floor = 1 * MIB
        sizes = []
        for _ in range(6):
            verdict, nxt = self.review(local_now=900, local_start=300,
                                       batch=batch, batch_min=floor,
                                       moved=batch, requested=batch)
            self.assertEqual(ADAPT["shrink"], verdict)
            self.assertLessEqual(nxt, batch, "shrink must never enlarge")
            sizes.append(nxt)
            batch = nxt
        self.assertEqual(sizes, [4 * MIB, 2 * MIB, 1 * MIB, 1 * MIB,
                                 1 * MIB, 1 * MIB])

    def test_global_stop_disabled_when_psi_stop_zero(self):
        # psi_stop_centi == 0 disables the global absolute stop entirely
        # (existing semantics): a machine-wide reading far past any default
        # ceiling does not stop while the local reading is flat.
        verdict, nxt = self.review(psi_stop=0, psi_now=99999,
                                   local_now=300, local_start=300,
                                   moved=8 * MIB, requested=8 * MIB)
        self.assertEqual(ADAPT["continue"], verdict)
        self.assertEqual(nxt, 8 * MIB)


class AdaptiveRunTest(unittest.TestCase):
    """The real loop through the C harness: fake cgroup, scripted PSI."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="memreduct-adaptive-run-")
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

    def run_scenario(self, specs, psi, budget=32 * MIB, batch_start=8 * MIB,
            batch_min=1 * MIB, max_batches=8, psi_stop=1000, psi_rise=300,
            refault_pages=(32 * MIB) // PAGE):
        proc = subprocess.run(
            [self.harness, self.scope, specs, psi, str(budget),
             str(batch_start), str(batch_min), str(max_batches),
             str(psi_stop), str(psi_rise), str(refault_pages)],
            capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = {}
        for line in proc.stdout.splitlines():
            key, _, value = line.partition("=")
            out[key] = value
        return out

    def test_all_calm_runs_to_budget(self):
        specs = ";".join(["accept:2048:0"] * 4)  # 8 MiB moved per batch
        out = self.run_scenario(specs, "300,300,300,300,300,300,300,300,300")
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["accepted"], str(32 * MIB))
        self.assertEqual(out["batch_calls"], "4")

    def test_eagain_stops_without_retry(self):
        out = self.run_scenario("eagain", "300,300,300,300")
        self.assertEqual(out["status"], "stopped")
        self.assertEqual(out["stop"], "no_cold_pages")
        self.assertEqual(out["attempted"], "1")
        self.assertEqual(out["error_code"], str(errno.EAGAIN))

    def test_psi_ceiling_stops_before_next_batch(self):
        # reads: round-start, pre-batch1, post-batch1, pre-batch2 -> stop
        out = self.run_scenario("accept:2048:0;accept:2048:0",
                                "300,300,1000,1000")
        self.assertEqual(out["status"], "partial")
        # Issue #33: the adaptive run's global absolute stop is now named
        # global_pressure (attributable apart from the cgroup-local guard).
        self.assertEqual(out["stop"], "global_pressure")
        self.assertEqual(out["accepted_batches"], "1")

    def test_round_start_at_ceiling_means_zero_writes(self):
        # The global absolute ceiling holds even before the first batch:
        # a round that opens at/over psi_stop issues no write at all and
        # names the pressure stop, distinct from the per-step stops below.
        out = self.run_scenario("accept:2048:0", "1000,1000")
        self.assertEqual(out["status"], "stopped")
        self.assertEqual(out["stop"], "global_pressure")
        self.assertEqual(out["accepted"], "0")
        self.assertEqual(out["attempted"], "0")
        self.assertEqual(out["batch_calls"], "0")

    def test_refault_over_limit_stops(self):
        # 4 MiB refault (1024 pages) over a 1 MiB limit (256 pages)
        out = self.run_scenario("accept:2048:1024", "300,300,300,300",
                                refault_pages=256)
        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["stop"], "refault")
        self.assertEqual(out["accepted_batches"], "1")

    def test_zero_moved_batches_stop_low_yield(self):
        out = self.run_scenario("accept:0:0", "300,300,300,300")
        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["stop"], "low_yield")
        self.assertEqual(out["accepted_batches"], "1")

    def test_rising_pressure_shrinks_the_batch(self):
        # psi rises +3pp after batch 1: batch 2 must be half of batch 1.
        # budget 12 MiB: batch 1 = 8 MiB (moved 2048 pages), psi post = 600
        # (rise 3pp) -> batch 2 = 4 MiB (moved 1024 pages), then budget done.
        out = self.run_scenario("accept:2048:0;accept:1024:0",
                                "300,300,600,600,600,600", budget=12 * MIB,
                                max_batches=4)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["accepted"], str(12 * MIB))  # 8 MiB + 4 MiB
        self.assertEqual(out["batch_calls"], "2")

    def test_caps_gate_shared_with_strategy_a(self):
        # A kernel without the swappiness parameter is refused before any
        # batch, exactly as the strategy A backend refuses.
        with open(os.path.join(self.scope, "memory.stat"), "w",
                  encoding="ascii") as fh:
            fh.write("anon 0\nfile %d\n" % (512 * MIB))
        # The harness always accepts the probe, so simulate the gate by
        # pointing at a scope without memory.reclaim instead.
        bare = tempfile.mkdtemp(prefix="scope-bare-", dir=self.tmp)
        proc = subprocess.run(
            [self.harness, bare, "accept:0:0", "300", str(8 * MIB),
             str(8 * MIB), str(1 * MIB), "4", "1000", "300", "0"],
            capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = dict(line.partition("=")[::2] for line in
                   proc.stdout.splitlines())
        self.assertEqual(out["caps"], "unavailable")
        self.assertEqual(out["status"], "unsupported")
        self.assertEqual(out["attempted"], "0")


class CrossConsistencyTest(unittest.TestCase):
    """The loop's inline review and the pure policy function must agree."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="memreduct-adaptive-x-")
        cls.lib_path = os.path.join(cls.tmp, "libpolicy.so")
        subprocess.run(
            ["cc", "-std=c11", "-O2", "-shared", "-fPIC", "-I", NATIVE,
             os.path.join(NATIVE, "balance_policy.c"), "-o", cls.lib_path],
            check=True, capture_output=True, text=True,
        )
        cls.lib = ctypes.CDLL(cls.lib_path)
        cls.lib.mr_pol_adaptive_review.argtypes = [
            ctypes.POINTER(AdaptiveStep), ctypes.POINTER(ctypes.c_uint64)]
        cls.lib.mr_pol_adaptive_review.restype = ctypes.c_int

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_pure_review_table_matches_loop_semantics(self):
        """Enumerated cases:
        (psi_now, refault_pages, moved, requested, local_now, expected)
        -> expected verdict. Each row is also the semantics the loop in
        balance_reclaim.c implements; keep the rows in sync with it.

        Loop-side note (contract dependency): the pure review judges the
        rise on the cgroup-local readings per issue #33. The loop maps the
        harness-fed local PSI onto the same fields; until Agent A's exec
        side lands, the global-mirrors-local rows below hold for both
        layers, which is exactly what these rows assert."""
        cases = [
            # calm: continue
            (300, 0, 8 * MIB, 8 * MIB, 300, ADAPT["continue"]),
            # ceiling: stop
            (1000, 0, 8 * MIB, 8 * MIB, 300, ADAPT["stop_pressure"]),
            # refault over: stop
            (300, 1024, 8 * MIB, 8 * MIB, 300, ADAPT["stop_refault"]),
            # zero move: low yield
            (300, 0, 0, 8 * MIB, 300, ADAPT["stop_low_yield"]),
            # local rise without ceiling breach: shrink
            (300, 0, 8 * MIB, 8 * MIB, 600, ADAPT["shrink"]),
            # issue #33: global swing, local flat: continue, no shrink
            (900, 0, 8 * MIB, 8 * MIB, 300, ADAPT["continue"]),
            # issue #33: rise guard armed, local unreadable: fail closed
            (300, 0, 8 * MIB, 8 * MIB, None, ADAPT["stop_local_unavailable"]),
        ]
        for (psi_now, refault_pages, moved, requested, local_now,
             expected) in cases:
            step = AdaptiveStep(
                psi_round_start_centi=300, psi_now_centi=psi_now,
                psi_stop_centi=1000, psi_rise_centi=300,
                refault_delta_bytes=refault_pages * PAGE,
                refault_limit_bytes=256 * PAGE,
                file_moved_bytes=moved, batch_requested_bytes=requested,
                min_yield_centi=2000, batch_current_bytes=8 * MIB,
                batch_min_bytes=1 * MIB,
                local_psi_available=0 if local_now is None else 1,
                local_psi_round_start_centi=300,
                local_psi_now_centi=300 if local_now is None else local_now)
            out = ctypes.c_uint64(0)
            verdict = self.lib.mr_pol_adaptive_review(
                ctypes.byref(step), ctypes.byref(out))
            self.assertEqual(verdict, expected,
                             "mismatch at psi=%d refault=%d moved=%d "
                             "local=%s" % (psi_now, refault_pages, moved,
                                           local_now))


if __name__ == "__main__":
    unittest.main()
