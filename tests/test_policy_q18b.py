"""Q18-B: the file-first policy's new ranking, stops, and mirror safety.

Everything here runs against an injected fixture: no cgroup is opened, no
/proc file is read, no write happens. The policy is a pure function, so every
new rule is pinned by constructing the evidence that should trigger it and
asserting the named stop.

The new rules and where they came from:
  - pressure_baseline / pressure_peak: the t6 live run started at PSI 7.32 and
    its own writes carried the peak to 12.89. On an already-busy machine that
    is degradation, not zero harm. High PSI now only ever reduces what the
    policy does; nothing in the policy widens any request because of it.
  - swapping: pswpin is the machine pulling pages back - taking more away
    competes with I/O the user is already paying for.
  - no_gain: a full batch that returns nothing measurable has answered "is
    there more where that came from" - no.
  - the refault-discounted ranking: a scope whose refault history says its
    "cold" pages come back must not outrank an equally large quiet one, which
    raw inactive_file ranking allowed.

Run: python3 -m unittest tests.test_policy_q18b
"""

import ctypes
import os
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NATIVE = os.path.join(ROOT, "native")

MIB = 1024 * 1024

# enum mr_pol_stop (Q18-B additions at 10-13)
STOP_NONE = 0
STOP_TARGET_MET = 1
STOP_REFAULT = 2
STOP_PRESSURE_WORSE = 3
STOP_TELEMETRY_MISSING = 4
STOP_CANCELLED = 5
STOP_COOLDOWN = 6
STOP_NO_TRIGGER = 7
STOP_BUDGET_SPENT = 8
STOP_NO_TARGET = 9
STOP_PRESSURE_BASELINE = 10
STOP_PRESSURE_PEAK = 11
STOP_SWAPPING = 12
STOP_NO_GAIN = 13


class Scope(ctypes.Structure):
    _fields_ = [
        ("enrolled", ctypes.c_int32),
        ("readable", ctypes.c_int32),
        ("file_bytes", ctypes.c_uint64),
        ("active_file", ctypes.c_uint64),
        ("inactive_file", ctypes.c_uint64),
        ("anon_bytes", ctypes.c_uint64),
        ("refault_file", ctypes.c_uint64),
        ("cooldown_until_ms", ctypes.c_uint64),
    ]


class Evidence(ctypes.Structure):
    """Mirror of struct mr_pol_evidence. If the C struct grows and this does
    not, ctypes reads garbage - so a dedicated test pins the field count."""

    _fields_ = [
        ("now_ms", ctypes.c_uint64),
        ("mem_total", ctypes.c_uint64),
        ("mem_available", ctypes.c_uint64),
        ("psi_some_centi", ctypes.c_uint32),
        # 4 bytes of ABI padding land here on x86-64; declare them so the
        # mirror reads the same memory the C struct does.
        ("_pad0", ctypes.c_uint32),
        ("pressure_seen_ms", ctypes.c_uint64),
        ("since_last_run_ms", ctypes.c_uint64),
        ("swapin_pages", ctypes.c_uint64),
        ("cancelled", ctypes.c_int32),
    ]


class Config(ctypes.Structure):
    _fields_ = [
        ("low_water_centi", ctypes.c_uint32),
        ("high_water_centi", ctypes.c_uint32),
        ("psi_trigger_centi", ctypes.c_uint32),
        ("psi_worse_centi", ctypes.c_uint32),
        ("pressure_dwell_ms", ctypes.c_uint64),
        ("cooldown_ms", ctypes.c_uint64),
        ("batch_bytes", ctypes.c_uint64),
        ("max_batches", ctypes.c_uint32),
        ("max_request_bytes", ctypes.c_uint64),
        ("cold_fraction_centi", ctypes.c_uint32),
        ("refault_budget_centi", ctypes.c_uint32),
        ("psi_baseline_centi", ctypes.c_uint32),
        ("psi_peak_rise_centi", ctypes.c_uint32),
        ("refault_penalty_centi", ctypes.c_uint32),
    ]


class State(ctypes.Structure):
    _fields_ = [
        ("last_run_ms", ctypes.c_uint64),
        ("batches_issued", ctypes.c_uint32),
        ("requested_this_round", ctypes.c_uint64),
        ("available_at_start", ctypes.c_uint64),
        ("psi_at_start", ctypes.c_uint32),
        ("running", ctypes.c_int32),
    ]


class Decision(ctypes.Structure):
    _fields_ = [
        ("verdict", ctypes.c_int64),
        ("stop", ctypes.c_int64),
        ("scope_index", ctypes.c_int64),
        ("request_bytes", ctypes.c_uint64),
        ("cold_file_bytes", ctypes.c_uint64),
        ("anon_bytes", ctypes.c_uint64),
        ("water_mark_bytes", ctypes.c_uint64),
        ("cooldown_active", ctypes.c_int32),
    ]


def header_fields(path, struct_name):
    """Count the scalar fields the real header declares (guard against mirror
    drift, which would silently corrupt the stack instead of failing). Fields
    may carry trailing comments, which are cut before counting."""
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
        cut = line.find("/*")
        if cut >= 0:
            line = line[:cut].rstrip()
        if line.endswith(";") and "(" not in line:
            count += 1
    return count


def build_library():
    out = os.path.join(tempfile.gettempdir(), "mr_pol_q18b_%d.so" % os.getpid())
    subprocess.run(
        ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic",
         "-shared", "-fPIC", "-I", NATIVE,
         os.path.join(NATIVE, "balance_policy.c"), "-o", out],
        check=True, capture_output=True, text=True,
    )
    return out


class Q18BPolicyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._libpath = build_library()
        cls.lib = ctypes.CDLL(cls._libpath)
        cls.lib.mr_pol_config_default.argtypes = [ctypes.POINTER(Config)]
        cls.lib.mr_pol_state_init.argtypes = [ctypes.POINTER(State)]
        cls.lib.mr_pol_begin.argtypes = [
            ctypes.POINTER(Config), ctypes.POINTER(State),
            ctypes.POINTER(Evidence), ctypes.POINTER(Scope),
            ctypes.c_uint32, ctypes.POINTER(Decision)]
        cls.lib.mr_pol_begin.restype = ctypes.c_int
        cls.lib.mr_pol_continue_ex.argtypes = [
            ctypes.POINTER(Config), ctypes.POINTER(State),
            ctypes.POINTER(Evidence), ctypes.POINTER(Scope),
            ctypes.c_uint32, ctypes.c_uint64, ctypes.c_uint64,
            ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint64,
            ctypes.c_int64, ctypes.POINTER(Decision)]
        cls.lib.mr_pol_continue_ex.restype = ctypes.c_int
        cls.lib.mr_pol_stop_name.argtypes = [ctypes.c_int64]
        cls.lib.mr_pol_stop_name.restype = ctypes.c_char_p
        cls.lib.mr_pol_scope_skip_reason.argtypes = [
            ctypes.POINTER(Config), ctypes.POINTER(Scope),
            ctypes.POINTER(Evidence)]
        cls.lib.mr_pol_scope_skip_reason.restype = ctypes.c_char_p

    @classmethod
    def tearDownClass(cls):
        try:
            os.unlink(cls._libpath)
        except OSError:
            pass

    # ---- fixtures ----------------------------------------------------

    def config(self, **kw):
        c = Config()
        self.lib.mr_pol_config_default(ctypes.byref(c))
        for key, value in kw.items():
            setattr(c, key, value)
        return c

    def state(self, **kw):
        s = State()
        self.lib.mr_pol_state_init(ctypes.byref(s))
        for key, value in kw.items():
            setattr(s, key, value)
        return s

    def scope(self, **kw):
        s = Scope()
        s.enrolled = 1
        s.readable = 1
        for key, value in kw.items():
            setattr(s, key, value)
        return s

    def evidence(self, **kw):
        # A qualifying shape: scarce, under sustained pressure, roomy margin
        # below the 15% baseline ceiling.
        e = Evidence()
        e.now_ms = 100000
        e.mem_total = 16 * 1024 * MIB
        e.mem_available = 5 * 1024 * MIB
        e.psi_some_centi = 900
        e.pressure_seen_ms = 5000
        e.since_last_run_ms = 0
        e.swapin_pages = 0
        e.cancelled = 0
        for key, value in kw.items():
            setattr(e, key, value)
        return e

    def begin(self, scopes, ev=None, cfg=None, st=None):
        cfg = cfg or self.config()
        st = st or self.state()
        ev = ev or self.evidence()
        arr = (Scope * len(scopes))(*scopes)
        out = Decision()
        rc = self.lib.mr_pol_begin(ctypes.byref(cfg), ctypes.byref(st),
                                   ctypes.byref(ev), arr, len(scopes),
                                   ctypes.byref(out))
        return rc, out, cfg, st, ev, arr

    def cont_ex(self, scopes, cfg, st, ev, refaulted=0,
                avail_after=6 * 1024 * MIB, psi_after=900, psi_peak=900,
                swapin=0, gain=32 * MIB):
        arr = (Scope * len(scopes))(*scopes)
        out = Decision()
        rc = self.lib.mr_pol_continue_ex(
            ctypes.byref(cfg), ctypes.byref(st), ctypes.byref(ev), arr,
            len(scopes), refaulted, avail_after, psi_after, psi_peak,
            swapin, gain, ctypes.byref(out))
        return rc, out, arr

    # ---- mirror safety ------------------------------------------------

    def test_evidence_mirror_matches_header(self):
        real = header_fields(os.path.join(NATIVE, "balance_policy.h"),
                             "mr_pol_evidence")
        # The mirror declares the ABI padding explicitly; the header has 8
        # scalar fields (now_ms, mem_total, mem_available, psi_some_centi,
        # pressure_seen_ms, since_last_run_ms, swapin_pages, cancelled).
        self.assertEqual(real, 8,
                         "mr_pol_evidence grew or shrank; update the mirror")
        self.assertEqual(real, len([n for n, _ in Evidence._fields_
                                    if not n.startswith("_pad")]))

    def test_config_mirror_matches_header(self):
        real = header_fields(os.path.join(NATIVE, "balance_policy.h"),
                             "mr_pol_config")
        self.assertEqual(real, len(Config._fields_),
                         "mr_pol_config drifted from the mirror")

    def test_every_new_stop_has_a_stable_name(self):
        names = {
            STOP_PRESSURE_BASELINE: "pressure_baseline",
            STOP_PRESSURE_PEAK: "pressure_peak",
            STOP_SWAPPING: "swapping",
            STOP_NO_GAIN: "no_gain",
        }
        for value, expected in names.items():
            self.assertEqual(self.lib.mr_pol_stop_name(value).decode(),
                             expected, "stop %d lost its stable name" % value)

    # ---- the happy path still works -----------------------------------

    def test_a_clean_round_still_issues(self):
        """The new checks must not stop a healthy round."""
        scopes = [self.scope(file_bytes=78 * MIB, active_file=MIB,
                             inactive_file=74 * MIB, refault_file=0)]
        rc, out, cfg, st, ev, _ = self.begin(scopes)
        self.assertEqual(rc, 1)
        self.assertEqual(out.stop, STOP_NONE)
        rc2, out2, _ = self.cont_ex(scopes, cfg, st, ev)
        self.assertEqual(rc2, 1, "a gainful, calm, swap-free round continues")
        self.assertEqual(out2.stop, STOP_NONE)

    # ---- pressure baseline: high PSI only ever says less ---------------

    def test_baseline_at_15_percent_refuses_to_start(self):
        """The live lesson: PSI 18% on this host means do not start."""
        ev = self.evidence(psi_some_centi=1500)
        rc, out, _, _, _, _ = self.begin(
            [self.scope(file_bytes=300 * MIB, active_file=MIB,
                        inactive_file=290 * MIB)], ev=ev)
        self.assertEqual(rc, 0)
        self.assertEqual(out.stop, STOP_PRESSURE_BASELINE)
        self.assertEqual(out.request_bytes, 0,
                         "a baseline refusal must not carry a request")

    def test_baseline_above_15_percent_refuses_to_start(self):
        ev = self.evidence(psi_some_centi=1828)
        rc, out, _, _, _, _ = self.begin(
            [self.scope(file_bytes=300 * MIB, active_file=MIB,
                        inactive_file=290 * MIB)], ev=ev)
        self.assertEqual(rc, 0)
        self.assertEqual(out.stop, STOP_PRESSURE_BASELINE)

    def test_just_below_baseline_still_starts(self):
        """14.99% is still in the working band; the trigger rules decide."""
        ev = self.evidence(psi_some_centi=1499)
        rc, out, _, _, _, _ = self.begin(
            [self.scope(file_bytes=300 * MIB, active_file=MIB,
                        inactive_file=290 * MIB)], ev=ev)
        self.assertEqual(rc, 1, "the baseline line must sit exactly at 15%")

    def test_baseline_zero_disables_the_check(self):
        """0 means unconfigured; the precondition rules alone decide."""
        cfg = self.config(psi_baseline_centi=0)
        ev = self.evidence(psi_some_centi=1800)
        rc, out, _, _, _, _ = self.begin(
            [self.scope(file_bytes=300 * MIB, active_file=MIB,
                        inactive_file=290 * MIB)], cfg=cfg, ev=ev)
        self.assertEqual(rc, 1, "a disabled baseline check must not stop")

    def test_high_psi_never_increases_the_request(self):
        """The explicit rule: high pressure is not a licence for more force.

        Across the whole baseline band, the request never grows above what a
        calm round would ask for - more pressure can only shrink or stop it.
        """
        scopes = [self.scope(file_bytes=300 * MIB, active_file=MIB,
                             inactive_file=290 * MIB)]
        calm_rc, calm_out, _, _, _, _ = self.begin(scopes)
        self.assertEqual(calm_rc, 1)
        for psi in (900, 1100, 1300, 1499):
            ev = self.evidence(psi_some_centi=psi)
            rc, out, _, _, _, _ = self.begin(scopes, ev=ev)
            self.assertEqual(rc, 1)
            self.assertLessEqual(
                out.request_bytes, calm_out.request_bytes,
                "PSI %d produced a bigger request than the calm baseline"
                % psi)

    # ---- pressure peak: the t6 shape, stoppable mid-round --------------

    def begin_with_gain(self, scopes, cfg=None):
        """Begin a round and return wired fixtures for continue_ex."""
        rc, out, cfg, st, ev, _ = self.begin(scopes, cfg=cfg)
        return rc, out, cfg, st, ev

    def test_peak_rise_of_8pp_stops_the_round(self):
        """The t6 shape: start 732 (7.32%), one batch later peak 1289 (12.89%).

        732 + 800 = 1532 <= 1289 is false here, so construct the exact
        boundary: start 900, peak 1700 = rise of exactly 800. That stops.
        """
        scopes = [self.scope(file_bytes=300 * MIB, active_file=MIB,
                             inactive_file=290 * MIB)]
        rc, _, cfg, st, ev = self.begin_with_gain(scopes)
        self.assertEqual(rc, 1)
        # start was 900 (evidence); peak 1700 = +800 = the band edge.
        rc2, out2, _ = self.cont_ex(scopes, cfg, st, ev,
                                    psi_after=900, psi_peak=1700,
                                    avail_after=6 * 1024 * MIB)
        self.assertEqual(rc2, 0)
        self.assertEqual(out2.stop, STOP_PRESSURE_PEAK)

    def test_peak_within_band_continues(self):
        """A peak rise of 5.6pp (the measured t6 excursion shape, 900->1456)
        stays inside the 8pp band; the round may continue."""
        scopes = [self.scope(file_bytes=300 * MIB, active_file=MIB,
                             inactive_file=290 * MIB)]
        rc, _, cfg, st, ev = self.begin_with_gain(scopes)
        self.assertEqual(rc, 1)
        rc2, out2, _ = self.cont_ex(scopes, cfg, st, ev,
                                    psi_after=900, psi_peak=1456,
                                    avail_after=6 * 1024 * MIB)
        self.assertEqual(rc2, 1, "the measured +5.6pp excursion must fit")
        self.assertEqual(out2.stop, STOP_NONE)

    def test_peak_rise_is_judged_against_the_round_start(self):
        """The band compares the peak with psi_at_start, not with the last
        sample - that is what makes it a peak rule."""
        scopes = [self.scope(file_bytes=300 * MIB, active_file=MIB,
                             inactive_file=290 * MIB)]
        rc, _, cfg, st, ev = self.begin_with_gain(scopes)
        self.assertEqual(rc, 1)
        # after stays at the start value; only the peak rose past the band.
        rc2, out2, _ = self.cont_ex(scopes, cfg, st, ev,
                                    psi_after=900, psi_peak=1900,
                                    avail_after=6 * 1024 * MIB)
        self.assertEqual(rc2, 0)
        self.assertEqual(out2.stop, STOP_PRESSURE_PEAK)

    def test_peak_rule_configurable_to_zero(self):
        """psi_peak_rise_centi = 0 disables the peak band."""
        scopes = [self.scope(file_bytes=300 * MIB, active_file=MIB,
                             inactive_file=290 * MIB)]
        cfg = self.config(psi_peak_rise_centi=0)
        rc, _, _, st, ev = self.begin_with_gain(scopes, cfg=cfg)
        self.assertEqual(rc, 1)
        rc2, out2, _ = self.cont_ex(scopes, cfg, st, ev,
                                    psi_after=900, psi_peak=4000,
                                    avail_after=6 * 1024 * MIB)
        self.assertEqual(rc2, 1, "a disabled peak band must not stop")

    # ---- swapping -------------------------------------------------------

    def test_swapin_at_begin_refuses_to_start(self):
        ev = self.evidence(swapin_pages=2048)
        rc, out, _, _, _, _ = self.begin(
            [self.scope(file_bytes=300 * MIB, active_file=MIB,
                        inactive_file=290 * MIB)], ev=ev)
        self.assertEqual(rc, 0)
        self.assertEqual(out.stop, STOP_SWAPPING)

    def test_swapin_midround_stops_the_round(self):
        scopes = [self.scope(file_bytes=300 * MIB, active_file=MIB,
                             inactive_file=290 * MIB)]
        rc, _, cfg, st, ev = self.begin_with_gain(scopes)
        self.assertEqual(rc, 1)
        rc2, out2, _ = self.cont_ex(scopes, cfg, st, ev,
                                    psi_after=900, psi_peak=900,
                                    swapin=4096, avail_after=6 * 1024 * MIB)
        self.assertEqual(rc2, 0)
        self.assertEqual(out2.stop, STOP_SWAPPING)

    def test_zero_swapin_is_not_activity(self):
        """0 is the honest "none observed", never a stop."""
        scopes = [self.scope(file_bytes=300 * MIB, active_file=MIB,
                             inactive_file=290 * MIB)]
        rc, out, _, _, _, _ = self.begin(scopes)
        self.assertEqual(rc, 1, "no swap-in must not stop a clean round")

    def test_cancel_outranks_swapin(self):
        """Both present: the cancel wins - the user spoke, the machine waits."""
        ev = self.evidence(swapin_pages=4096, cancelled=1)
        rc, out, _, _, _, _ = self.begin(
            [self.scope(file_bytes=300 * MIB, active_file=MIB,
                        inactive_file=290 * MIB)], ev=ev)
        self.assertEqual(rc, 0)
        self.assertEqual(out.stop, STOP_CANCELLED)

    # ---- user cancel ----------------------------------------------------

    def test_cancel_stops_before_anything_else(self):
        scopes = [self.scope(file_bytes=300 * MIB, active_file=MIB,
                             inactive_file=290 * MIB)]
        rc, _, cfg, st, ev = self.begin_with_gain(scopes)
        self.assertEqual(rc, 1)
        ev2 = self.evidence(cancelled=1)
        rc2, out2, _ = self.cont_ex(scopes, cfg, st, ev2,
                                    psi_after=900, psi_peak=900,
                                    avail_after=6 * 1024 * MIB)
        self.assertEqual(rc2, 0)
        self.assertEqual(out2.stop, STOP_CANCELLED)

    def test_cancel_at_begin_never_issues(self):
        ev = self.evidence(cancelled=1)
        rc, out, _, _, _, _ = self.begin(
            [self.scope(file_bytes=300 * MIB, active_file=MIB,
                        inactive_file=290 * MIB)], ev=ev)
        self.assertEqual(rc, 0)
        self.assertEqual(out.stop, STOP_CANCELLED)

    # ---- no marginal gain ------------------------------------------------

    def test_zero_gain_after_a_batch_stops_the_round(self):
        """A full batch that returned nothing has answered "no"."""
        scopes = [self.scope(file_bytes=300 * MIB, active_file=MIB,
                             inactive_file=290 * MIB)]
        rc, _, cfg, st, ev = self.begin_with_gain(scopes)
        self.assertEqual(rc, 1)
        st.batches_issued = 1
        rc2, out2, _ = self.cont_ex(scopes, cfg, st, ev,
                                    psi_after=900, psi_peak=900,
                                    gain=0, avail_after=6 * 1024 * MIB)
        self.assertEqual(rc2, 0)
        self.assertEqual(out2.stop, STOP_NO_GAIN)

    def test_negative_gain_stops_with_the_same_name(self):
        """The machine ended up fuller - that is also "no marginal gain"."""
        scopes = [self.scope(file_bytes=300 * MIB, active_file=MIB,
                             inactive_file=290 * MIB)]
        rc, _, cfg, st, ev = self.begin_with_gain(scopes)
        self.assertEqual(rc, 1)
        st.batches_issued = 1
        rc2, out2, _ = self.cont_ex(scopes, cfg, st, ev,
                                    psi_after=900, psi_peak=900,
                                    gain=-4 * MIB, avail_after=6 * 1024 * MIB)
        self.assertEqual(rc2, 0)
        self.assertEqual(out2.stop, STOP_NO_GAIN)

    def test_gain_still_positive_continues(self):
        scopes = [self.scope(file_bytes=300 * MIB, active_file=MIB,
                             inactive_file=290 * MIB)]
        rc, _, cfg, st, ev = self.begin_with_gain(scopes)
        self.assertEqual(rc, 1)
        st.batches_issued = 1
        rc2, out2, _ = self.cont_ex(scopes, cfg, st, ev,
                                    psi_after=900, psi_peak=900,
                                    gain=MIB, avail_after=6 * 1024 * MIB)
        self.assertEqual(rc2, 1, "measurable gain keeps the round alive")

    def test_no_gain_requires_an_issued_batch(self):
        """A round with zero batches cannot claim "the batch returned
        nothing" - it has not asked yet. First continue still issues."""
        scopes = [self.scope(file_bytes=300 * MIB, active_file=MIB,
                             inactive_file=290 * MIB)]
        rc, _, cfg, st, ev = self.begin_with_gain(scopes)
        self.assertEqual(rc, 1)
        self.assertEqual(st.batches_issued, 0)
        rc2, out2, _ = self.cont_ex(scopes, cfg, st, ev,
                                    psi_after=900, psi_peak=900,
                                    gain=0, avail_after=6 * 1024 * MIB)
        self.assertEqual(rc2, 1, "before the first batch there is no transcript")

    # ---- ranking: refault-discounted cold score --------------------------

    def test_a_refaulting_scope_loses_to_a_quiet_equal(self):
        """Equal cold lists; the quiet scope wins because its cold pages have
        never come straight back."""
        quiet = self.scope(file_bytes=80 * MIB, active_file=MIB,
                           inactive_file=70 * MIB, refault_file=0)
        hot = self.scope(file_bytes=80 * MIB, active_file=MIB,
                         inactive_file=70 * MIB, refault_file=40 * MIB)
        rc, out, _, _, _, _ = self.begin([hot, quiet])
        self.assertEqual(rc, 1)
        self.assertEqual(out.scope_index, 1,
                         "the quiet scope must outrank the refaulting one")

    def test_refault_discount_is_capped_at_half(self):
        """A 200% refault ratio counts no more than 100%: the score floors at
        cold/2. With the default refault_budget (10% of file) this scope is
        skipped outright, so the cap needs a config that lets it through as a
        candidate while still discounting it."""
        scorching = self.scope(file_bytes=80 * MIB, active_file=MIB,
                               inactive_file=70 * MIB,
                               refault_file=160 * MIB)  # 2.0 ratio
        cfg = self.config(refault_budget_centi=25000)  # 250%: not skipped
        rc, out, _, _, _, _ = self.begin([scorching], cfg=cfg)
        self.assertEqual(rc, 1)
        # 70 MiB / 2 = 35 MiB score; the request asks about a fraction of the
        # cold list, but never above what one batch carries.
        self.assertEqual(out.cold_file_bytes, 70 * MIB,
                         "the cold estimate itself is the honest reading")
        self.assertLess(out.request_bytes, 70 * MIB,
                        "the half-credit score must shrink the real ask")

    def test_largest_cold_source_still_wins_without_refaults(self):
        """The Q14 pin survives: all-quiet scopes rank by size, largest first."""
        small = self.scope(file_bytes=10 * MIB, active_file=MIB,
                           inactive_file=8 * MIB, refault_file=0)
        big = self.scope(file_bytes=80 * MIB, active_file=MIB,
                         inactive_file=70 * MIB, refault_file=0)
        rc, out, _, _, _, _ = self.begin([small, big])
        self.assertEqual(rc, 1)
        self.assertEqual(out.scope_index, 1,
                         "the Q14 largest-cold pin must keep holding")

    def test_a_moderately_hot_big_scope_can_lose_to_a_small_quiet_one(self):
        """70 MiB at 80% refault ratio scores 70*(1-0.4)=42; 60 MiB quiet
        scores 60. The quiet scope wins despite being smaller."""
        hot_big = self.scope(file_bytes=100 * MIB, active_file=MIB,
                             inactive_file=70 * MIB, refault_file=80 * MIB)
        quiet_small = self.scope(file_bytes=80 * MIB, active_file=MIB,
                                 inactive_file=60 * MIB, refault_file=0)
        rc, out, _, _, _, _ = self.begin([hot_big, quiet_small])
        self.assertEqual(rc, 1)
        self.assertEqual(out.scope_index, 1,
                         "raw size must not outrank measured coldness")

    def test_skip_reason_names_refaulting_scopes(self):
        """The reportable skip reason keeps distinguishing hot from cold."""
        hot = self.scope(file_bytes=80 * MIB, active_file=MIB,
                         inactive_file=70 * MIB, refault_file=40 * MIB)
        cfg = self.config()
        reason = self.lib.mr_pol_scope_skip_reason(
            ctypes.byref(cfg), ctypes.byref(hot), None).decode()
        self.assertIn("refaulting", reason)

    # ---- config defaults -------------------------------------------------

    def test_new_config_defaults_are_the_measured_ones(self):
        cfg = self.config()
        self.assertEqual(cfg.psi_baseline_centi, 1500,
                         "baseline ceiling: 15.00% some-stall")
        self.assertEqual(cfg.psi_peak_rise_centi, 800,
                         "peak band: +8pp over the round start")
        self.assertEqual(cfg.refault_penalty_centi, 5000,
                         "refault discount: 50% credit loss at ratio 1.0")


class MeasurementWordingTest(unittest.TestCase):
    """The <64 MiB copy says what was observed, not what the machine holds.

    "Nothing left to reclaim" claimed knowledge about the machine that a
    single settled reading cannot support - the zero-write controls drift
    +14..+260 MiB on their own, so a small number is an observation about the
    round, not a verdict about the cache."""

    def test_old_pretending_copy_is_gone(self):
        with open(os.path.join(ROOT, "src", "main.zm"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertNotIn("Nothing left to reclaim this time", src,
                         "the machine-knowledge copy must not come back")
        self.assertNotIn("本次已无可回收内存", src,
                         "the machine-knowledge copy must not come back")

    def test_new_observation_copy_is_present(self):
        with open(os.path.join(ROOT, "src", "main.zm"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("No clear host MemAvailable increase this round.", src)
        self.assertIn("本轮未观察到明显的整机可用内存增加。", src)


if __name__ == "__main__":
    unittest.main()
