"""D2-B local-PSI guard (Issue #33): the pure decision core.

Subject under test: mr_pol_adaptive_review() in native/balance_policy.c,
compiled and driven via ctypes. The review is a pure function: no file is
opened, no clock is read, every input arrives as an integer in the struct.

The Issue #33 contract this file pins down:

- The WHOLE-MACHINE PSI reading (psi_round_start_centi / psi_now_centi, some
  avg10) feeds ONLY the absolute ceiling (STOP_PRESSURE). Whole-machine
  relative drift between the two samples — R4 measured ambient swings of
  19-81% on an idle host — must never shrink a batch and never substitute
  for the local signal.
- The TARGET-cgroup local PSI (psi_local_round_start_centi /
  psi_local_now_centi, memory.pressure some avg10 of the reclaimed scope)
  feeds ONLY the relative rise guard: a rise >= psi_rise_centi halves the
  next batch (floored at batch_min, never enlarged).
- With the rise guard armed, a missing local reading (-1 on either sample)
  fails CLOSED: the round stops with the named reason
  stop_local_unavailable. The missing value is never treated as 0 and the
  whole-machine delta is never accepted as a substitute.
- Precedence: a) whole-machine absolute stop, b) refault stop, c) low-yield
  stop, d) local-unavailable stop, e) local-rise shrink, f) continue.

The upper layer (executor) converts "some avg10=X.XX" text to centi-percent
before handing values in; the strategy layer only ever sees integers. The
parse helper below documents that boundary and feeds realistic values into
the decision cases; it is NOT the policy's own parsing.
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
PAGE = 4096

CONTINUE = 0
SHRINK = 1
STOP_REFAULT = 2
STOP_PRESSURE = 3
STOP_LOW_YIELD = 4
STOP_LOCAL_UNAVAILABLE = 5

NAMES = {
    CONTINUE: "continue",
    SHRINK: "shrink",
    STOP_REFAULT: "stop_refault",
    STOP_PRESSURE: "stop_pressure",
    STOP_LOW_YIELD: "stop_low_yield",
    STOP_LOCAL_UNAVAILABLE: "stop_local_unavailable",
}


def parse_some_avg10_centi(text):
    """Upper-layer contract conversion: the "some" line of a cgroup v2
    memory.pressure file ("some avg10=12.34 avg60=... us") to hundredths of
    a percent, rounded to nearest. The "full" line is ignored; -1 stands
    for "some line missing/unparseable". The policy layer never sees the
    text — only this integer."""
    for line in text.splitlines():
        tokens = line.split()
        if not tokens or tokens[0] != "some":
            continue
        for token in tokens:
            if token.startswith("avg10="):
                value = token[len("avg10="):]
                whole, _, frac = value.partition(".")
                if not whole.isdigit() or (frac and not frac.isdigit()):
                    return -1
                digits = (frac + "00")[:2]
                return int(whole) * 100 + int(digits)
        return -1  # a some line without avg10 is malformed
    return -1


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
        ("psi_local_round_start_centi", ctypes.c_int32),
        ("psi_local_now_centi", ctypes.c_int32),
    ]


class LocalPsiPolicyTest(unittest.TestCase):
    """Pure decision core: local/global separation and fail-closed."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="memreduct-local-psi-")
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
        """Run one review. Defaults describe a calm, healthy step: flat
        whole-machine and local readings, full yield, no refault, 8 MiB
        batch, 10% absolute ceiling, 3pp local rise guard."""
        step = AdaptiveStep(
            psi_round_start_centi=kw.get("psi_start", 300),
            psi_now_centi=kw.get("psi_now", 300),
            psi_stop_centi=kw.get("psi_stop", 1000),
            psi_rise_centi=kw.get("psi_rise", 300),
            refault_delta_bytes=kw.get("refault", 0),
            refault_limit_bytes=kw.get("refault_limit", 32 * MIB),
            file_moved_bytes=kw.get("moved", 0),
            batch_requested_bytes=kw.get("requested", 0),
            min_yield_centi=kw.get("min_yield", 2000),
            batch_current_bytes=kw.get("batch", 8 * MIB),
            batch_min_bytes=kw.get("batch_min", 1 * MIB),
            psi_local_round_start_centi=kw.get("local_start", 300),
            psi_local_now_centi=kw.get("local_now", 300),
        )
        out = ctypes.c_uint64(0)
        verdict = self.lib.mr_pol_adaptive_review(
            ctypes.byref(step), ctypes.byref(out))
        return verdict, out.value

    # -- the boundary: upper layer converts text, policy sees integers ----

    def test_local_readings_arrive_as_integers(self):
        """Document the conversion seam and drive one decision with its
        output: 'some avg10=6.01' becomes 601, +301 over the flat 300 base,
        which crosses the 300-centi guard and shrinks."""
        self.assertEqual(parse_some_avg10_centi("some avg10=6.01 avg60=1.00 "
                                                "avg300=0.50 us"), 601)
        self.assertEqual(parse_some_avg10_centi("some avg10=0.00 avg60=0.00 "
                                                "avg300=0.00 us\n"
                                                "full avg10=9.99 avg60=9.99 "
                                                "avg300=9.99 us"), 0,
                         "the full line must be ignored")
        self.assertEqual(parse_some_avg10_centi("full avg10=1.00 us"), -1)
        self.assertEqual(parse_some_avg10_centi("some avg10=zzz"), -1)
        start = parse_some_avg10_centi("some avg10=0.00")
        now = parse_some_avg10_centi("some avg10=6.01")
        verdict, nxt = self.review(local_start=start, local_now=now)
        self.assertEqual(SHRINK, verdict)
        self.assertEqual(nxt, 4 * MIB)

    # -- normal local decisions -------------------------------------------

    def test_local_rise_at_threshold_shrinks(self):
        # rise == threshold (>= comparison) shrinks: 300 -> 600 vs 300.
        verdict, nxt = self.review(local_start=300, local_now=600)
        self.assertEqual(SHRINK, verdict)
        self.assertEqual(nxt, 4 * MIB, "next batch is half the current one")

    def test_local_rise_below_threshold_continues(self):
        verdict, nxt = self.review(local_start=300, local_now=599)
        self.assertEqual(CONTINUE, verdict)
        self.assertEqual(nxt, 8 * MIB, "under the guard the batch is kept")

    def test_local_drop_or_flat_never_shrinks_and_never_grows(self):
        for local_now in (0, 150, 300):
            verdict, nxt = self.review(local_start=300, local_now=local_now,
                                       batch=4 * MIB)
            self.assertEqual(CONTINUE, verdict)
            self.assertEqual(nxt, 4 * MIB, "no verdict ever enlarges a batch")

    def test_shrink_floors_at_batch_min_and_never_grows(self):
        verdict, nxt = self.review(local_now=2000, batch=1 * MIB,
                                   batch_min=1 * MIB)
        self.assertEqual(SHRINK, verdict)
        self.assertEqual(nxt, 1 * MIB, "floor: half of 1 MiB would be 0")
        verdict, nxt = self.review(local_now=2000, batch=3 * MIB)
        self.assertEqual(SHRINK, verdict)
        self.assertEqual(nxt, 3 * MIB // 2,
                         "integer divide, no floor hit at 1 MiB")

    # -- fail-closed on missing local signal -------------------------------

    def test_local_unavailable_stops_named(self):
        # Either sample missing (-1) with the guard armed fails closed.
        for local_start, local_now in ((-1, 400), (300, -1), (-1, -1)):
            verdict, nxt = self.review(local_start=local_start,
                                       local_now=local_now)
            self.assertEqual(STOP_LOCAL_UNAVAILABLE, verdict,
                             "local=(%d,%d) must stop, not guess"
                             % (local_start, local_now))
            self.assertEqual(nxt, 0, "a stop issues no next batch")

    def test_local_unavailable_is_not_treated_as_zero(self):
        # A missing reading must not behave like a perfect 0.00 reading:
        # 0 would mean "no local pressure", which is exactly the lie the
        # fail-closed rule exists to prevent.
        verdict_missing, _ = self.review(local_start=-1, local_now=-1)
        verdict_zero, _ = self.review(local_start=0, local_now=0)
        self.assertEqual(STOP_LOCAL_UNAVAILABLE, verdict_missing)
        self.assertEqual(CONTINUE, verdict_zero)
        self.assertNotEqual(verdict_missing, verdict_zero)

    def test_local_unavailable_ignores_whole_machine_delta(self):
        # The whole-machine delta must never stand in for the missing local
        # signal: even a machine-wide rise big enough to cross the old
        # shrink threshold (300 -> 500, +2pp) stays a local-unavailable
        # stop, not a shrink "deduced" from global data. Both machine
        # samples stay under the 10% absolute ceiling so only the guard
        # rule is exercised.
        verdict, _ = self.review(psi_start=100, psi_now=500,
                                 local_start=-1, local_now=-1)
        self.assertEqual(STOP_LOCAL_UNAVAILABLE, verdict)

    def test_rise_zero_disarms_the_guard_entirely(self):
        # With rise=0 there is no local guard: a big local rise neither
        # shrinks nor stops, and a missing local reading is tolerated
        # (nothing is being guarded, so nothing can fail closed).
        verdict, nxt = self.review(psi_rise=0, local_start=300,
                                   local_now=5000)
        self.assertEqual(CONTINUE, verdict)
        self.assertEqual(nxt, 8 * MIB)
        verdict, nxt = self.review(psi_rise=0, local_start=-1, local_now=-1)
        self.assertEqual(CONTINUE, verdict)
        self.assertEqual(nxt, 8 * MIB)

    # -- whole-machine absolute ceiling ------------------------------------

    def test_global_absolute_stop(self):
        verdict, nxt = self.review(psi_start=100, psi_now=1000)
        self.assertEqual(STOP_PRESSURE, verdict)
        self.assertEqual(nxt, 0)
        # At the line is already over it (>= comparison).
        verdict, _ = self.review(psi_now=1001)
        self.assertEqual(STOP_PRESSURE, verdict)
        # Just under the line, calm local: no stop.
        verdict, nxt = self.review(psi_now=999, local_start=300,
                                   local_now=300)
        self.assertEqual(CONTINUE, verdict)
        self.assertEqual(nxt, 8 * MIB)

    def test_global_absolute_beats_local_unavailable(self):
        # Both conditions at once: the machine-wide ceiling wins; a missing
        # local signal must not mask an absolute stop either.
        verdict, _ = self.review(psi_now=1000, local_start=-1, local_now=-1)
        self.assertEqual(STOP_PRESSURE, verdict)

    def test_global_ceiling_disabled_at_zero(self):
        # psi_stop=0 disarms the absolute ceiling: machine at 100% does not
        # stop by itself, and the local guard still runs on local data.
        verdict, nxt = self.review(psi_stop=0, psi_now=10000,
                                   local_start=300, local_now=300)
        self.assertEqual(CONTINUE, verdict)
        self.assertEqual(nxt, 8 * MIB)
        verdict, nxt = self.review(psi_stop=0, psi_now=10000,
                                   local_start=300, local_now=700)
        self.assertEqual(SHRINK, verdict)
        self.assertEqual(nxt, 4 * MIB)

    # -- the core regression: machine noise is not our step's cost ---------

    def test_global_fluctuation_with_stable_local_continues(self):
        # Issue #33's headline case: ambient machine PSI swung from 1% to
        # 4% within one batch window on an idle host (R4 evidence). The old
        # review shrank the batch for that; the target cgroup was calm the
        # whole time, so the step was NOT the cause and must continue.
        verdict, nxt = self.review(psi_start=100, psi_now=400,
                                   local_start=300, local_now=310)
        self.assertEqual(CONTINUE, verdict)
        self.assertEqual(nxt, 8 * MIB, "global drift must not shrink")

    def test_global_fluctuation_does_not_mask_local_stop(self):
        # Symmetry check: with the local guard armed and the local signal
        # missing, a swinging machine reading still fails closed rather
        # than being read as "machine noise, carry on".
        verdict, _ = self.review(psi_start=100, psi_now=400,
                                 local_start=-1, local_now=-1)
        self.assertEqual(STOP_LOCAL_UNAVAILABLE, verdict)

    # -- precedence a > b > c > d > e > f ----------------------------------

    def test_precedence_chain(self):
        # a over everything: ceiling + refault + zero yield + no local.
        self.assertEqual(
            STOP_PRESSURE,
            self.review(psi_now=1000, refault=999 * MIB, moved=0,
                        requested=8 * MIB, local_start=-1, local_now=-1)[0])
        # b over c/d/e: refault beats low yield and the local guard.
        self.assertEqual(
            STOP_REFAULT,
            self.review(refault=32 * MIB + PAGE, moved=0, requested=8 * MIB,
                        local_start=-1)[0])
        # c over d/e: low yield beats local-unavailable and shrink.
        self.assertEqual(
            STOP_LOW_YIELD,
            self.review(moved=0, requested=8 * MIB, local_start=-1)[0])
        # d over e: local-unavailable beats shrink.
        self.assertEqual(
            STOP_LOCAL_UNAVAILABLE,
            self.review(local_start=-1, local_now=9000)[0])
        # e when nothing above fires.
        self.assertEqual(SHRINK, self.review(local_now=9000)[0])
        # f otherwise.
        self.assertEqual(CONTINUE, self.review(moved=8 * MIB,
                                               requested=8 * MIB)[0])

    def test_existing_semantics_unchanged(self):
        """Refault / low-yield / shrink keep their pre-#33 shape on the
        inputs that do not involve the local guard."""
        # Refault: strictly over the limit stops; equal does not.
        self.assertEqual(STOP_REFAULT,
                         self.review(refault=32 * MIB + PAGE)[0])
        self.assertEqual(CONTINUE, self.review(refault=32 * MIB)[0])
        # Refault limit of 0 disables the refault check entirely.
        self.assertEqual(CONTINUE,
                         self.review(refault=999 * MIB, refault_limit=0)[0])
        # Low yield: measured on moved/requested of the accepted batch.
        self.assertEqual(STOP_LOW_YIELD,
                         self.review(moved=1 * MIB, requested=8 * MIB)[0])
        # 20% exactly meets the minimum: no stop. (10 MiB requested,
        # 2 MiB moved: 2*1024*1024*10000 / (10*1024*1024) = 2000 exactly.)
        self.assertEqual(CONTINUE,
                         self.review(moved=2 * MIB, requested=10 * MIB)[0])
        # Zero request: full yield by definition.
        self.assertEqual(CONTINUE,
                         self.review(moved=0, requested=0)[0])

    def test_stable_names(self):
        for value, name in NAMES.items():
            self.assertEqual(
                self.lib.mr_pol_adapt_name(value).decode(), name)


if __name__ == "__main__":
    unittest.main()
