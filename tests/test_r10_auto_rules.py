"""R10 Agent D: automatic-cleanup rule engine tests (ASan + UBSan).

The rule engine (native/auto_rules.c) is compiled with a C harness under
AddressSanitizer and UndefinedBehaviorSanitizer and driven as a pure
decision function. Covers:
- hard product defaults: enabled=0 AND timer disabled out of the box;
- disabled engine never triggers and never mutates state;
- pressure trigger below threshold with whitelist mask only;
- cooldown: second pressure trigger inside the cooldown window refuses;
- hysteresis: active episode stays quiet until recovery past
  threshold + hysteresis, then ends the episode (recovered=1);
- PSI guard: machine some-stall above the ceiling refuses the round even
  under memory pressure; boundary value is allowed;
- timer path: requires explicit interval_enable; waits out the interval;
- an active episode is not bypassed by a timer tick;
- whitelist: empty mask = NO_MECHANISM, unknown mechanism bits dropped,
  a cooperative+scope whitelist propagates unchanged;
- editor values out of range fall back to defaults (never refuse);
- user-readable decision texts (zh/en) exist for every decision.
No real reclaim happens anywhere: the engine only decides.
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NATIVE = os.path.join(ROOT, "native")

HARNESS = r'''
#define _POSIX_C_SOURCE 200809L
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "auto_rules.h"

/* step = mem_centi,psi_centi,src,elapsed_ms (now_ms = 1_000_000 + elapsed) */
static int run_steps(long long enabled, long long thr, long long hys,
                     long long cd, long long iv_en, long long iv,
                     unsigned long long psi_guard, unsigned long long mask,
                     int nsteps, char **steps) {
    struct mr_auto_rules rules;
    struct mr_auto_state state;
    mr_auto_rules_default(&rules);
    rules.enabled = (int32_t)enabled;
    rules.threshold_percent = (int32_t)thr;
    rules.hysteresis_percent = (int32_t)hys;
    rules.cooldown_min = (int32_t)cd;
    rules.interval_enable = (int32_t)iv_en;
    rules.interval_min = (int32_t)iv;
    rules.psi_guard_centi = (uint32_t)psi_guard;
    rules.mechanism_mask = (uint32_t)mask;
    mr_auto_rules_clamp(&rules);
    mr_auto_state_init(&state);
    for (int i = 0; i < nsteps; i++) {
        unsigned long long mem, psi, elapsed;
        long long src;
        if (sscanf(steps[i], "%llu,%llu,%lld,%llu",
                   &mem, &psi, &src, &elapsed) != 4) {
            fprintf(stderr, "bad step: %s\n", steps[i]);
            return 2;
        }
        struct mr_auto_input in;
        in.now_ms = 1000000ULL + elapsed;
        in.mem_available_centi = (uint32_t)mem;
        in.psi_some_centi = (uint32_t)psi;
        in.trigger_source = (int32_t)src;
        struct mr_auto_decision_out out;
        mr_auto_rules_decide(&rules, &state, &in, &out);
        printf("{\"step\":%d,\"decision\":%lld,\"mask\":%u,\"recovered\":%lld,"
               "\"phase\":%d,\"last_trigger\":%llu}\n",
               i, (long long)out.decision, out.mechanism_mask,
               (long long)out.recovered, state.phase,
               (unsigned long long)state.last_trigger_ms);
    }
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    if (!strcmp(argv[1], "defaults")) {
        struct mr_auto_rules r;
        struct mr_auto_state st;
        mr_auto_rules_default(&r);
        mr_auto_state_init(&st);
        printf("enabled=%d thr=%d hys=%d cd=%d iv_en=%d iv=%d guard=%u mask=%u "
               "phase=%d last=%llu\n",
               r.enabled, r.threshold_percent, r.hysteresis_percent,
               r.cooldown_min, r.interval_enable, r.interval_min,
               r.psi_guard_centi, r.mechanism_mask,
               st.phase, (unsigned long long)st.last_trigger_ms);
        return 0;
    }
    if (!strcmp(argv[1], "clamp")) {
        if (argc < 10) return 2;
        struct mr_auto_rules r;
        r.enabled = (int32_t)strtoll(argv[2], NULL, 10);
        r.threshold_percent = (int32_t)strtoll(argv[3], NULL, 10);
        r.hysteresis_percent = (int32_t)strtoll(argv[4], NULL, 10);
        r.cooldown_min = (int32_t)strtoll(argv[5], NULL, 10);
        r.interval_enable = (int32_t)strtoll(argv[6], NULL, 10);
        r.interval_min = (int32_t)strtoll(argv[7], NULL, 10);
        r.psi_guard_centi = strtoull(argv[8], NULL, 10);
        r.mechanism_mask = (uint32_t)strtoull(argv[9], NULL, 10);
        mr_auto_rules_clamp(&r);
        printf("enabled=%d iv_en=%d thr=%d hys=%d cd=%d iv=%d guard=%u mask=%u\n",
               r.enabled, r.interval_enable, r.threshold_percent,
               r.hysteresis_percent, r.cooldown_min, r.interval_min,
               r.psi_guard_centi, r.mechanism_mask);
        return 0;
    }
    if (!strcmp(argv[1], "from-values")) {
        if (argc < 5) return 2;
        struct mr_auto_rules r;
        mr_auto_rules_from_values((int32_t)strtoll(argv[2], NULL, 10),
                                  (int32_t)strtoll(argv[3], NULL, 10),
                                  (int32_t)strtoll(argv[4], NULL, 10), &r);
        printf("enabled=%d thr=%d cd=%d iv_en=%d hys=%d guard=%u mask=%u\n",
               r.enabled, r.threshold_percent, r.cooldown_min,
               r.interval_enable, r.hysteresis_percent, r.psi_guard_centi,
               r.mechanism_mask);
        return 0;
    }
    if (!strcmp(argv[1], "text")) {
        for (long long d = 0; d <= 7; d++)
            printf("%lld|%s|%s\n", d, mr_auto_decision_text((int32_t)d, 1),
                   mr_auto_decision_text((int32_t)d, 0));
        printf("99|%s|%s\n", mr_auto_decision_text(99, 1),
               mr_auto_decision_text(99, 0));
        return 0;
    }
    if (!strcmp(argv[1], "run")) {
        /* run enabled thr hys cd iv_en iv guard mask step... */
        if (argc < 11) return 2;
        return run_steps(strtoll(argv[2], NULL, 10), strtoll(argv[3], NULL, 10),
                         strtoll(argv[4], NULL, 10), strtoll(argv[5], NULL, 10),
                         strtoll(argv[6], NULL, 10), strtoll(argv[7], NULL, 10),
                         strtoull(argv[8], NULL, 10),
                         strtoull(argv[9], NULL, 10), argc - 10, argv + 10);
    }
    return 2;
}
'''


class AutoRulesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_build = tempfile.mkdtemp(prefix="r10-auto-build-")
        csrc = os.path.join(cls.tmp_build, "harness.c")
        with open(csrc, "w") as f:
            f.write(HARNESS)
        cls.bin = os.path.join(cls.tmp_build, "r10-auto-test")
        cmd = ["cc", "-std=c11", "-Wall", "-Wextra", "-g", "-O1",
               "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
               "-I", NATIVE, "-o", cls.bin, csrc,
               os.path.join(NATIVE, "auto_rules.c")]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(r.stderr[-4000:])
        cls.env_base = dict(os.environ)
        cls.env_base["ASAN_OPTIONS"] = "detect_leaks=1:halt_on_error=1"
        cls.env_base["UBSAN_OPTIONS"] = "halt_on_error=1:print_stacktrace=1"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp_build, ignore_errors=True)

    def run_bin(self, *args):
        r = subprocess.run([self.bin, *map(str, args)],
                           capture_output=True, text=True, timeout=40,
                           env=self.env_base)
        if r.returncode != 0:
            self.fail(f"harness rc={r.returncode}: {r.stderr}")
        return r.stdout.strip()

    def run_steps(self, *args):
        out = self.run_bin("run", *args)
        return [json.loads(line) for line in out.splitlines() if line.strip()]

    # ---- defaults (hard product rules) -----------------------------------

    def test_defaults_off_and_scope_file_only(self):
        out = self.run_bin("defaults")
        self.assertIn("enabled=0", out)
        self.assertIn("iv_en=0", out)
        self.assertIn("thr=90", out)
        self.assertIn("hys=10", out)
        self.assertIn("cd=30", out)
        self.assertIn("iv=30", out)
        self.assertIn("guard=4000", out)
        self.assertIn("mask=1", out)  # MR_AUTO_MECH_SCOPE_FILE only
        self.assertIn("phase=0", out)
        self.assertIn("last=0", out)

    def test_disabled_engine_never_triggers(self):
        steps = self.run_steps(0, 90, 10, 30, 1, 30, 4000, 1,
                               "5000,100,0,0", "5000,100,1,600000")
        self.assertEqual(steps[0]["decision"], 5)  # DISABLED
        self.assertEqual(steps[1]["decision"], 5)
        self.assertEqual(steps[0]["mask"], 0)
        self.assertEqual(steps[0]["last_trigger"], 0)

    # ---- pressure path ----------------------------------------------------

    def test_pressure_trigger_sets_whitelist_and_phase(self):
        steps = self.run_steps(1, 90, 10, 30, 0, 30, 4000, 3,
                               "5000,100,0,0")
        self.assertEqual(steps[0]["decision"], 1)  # TRIGGER
        self.assertEqual(steps[0]["mask"], 3)      # scope+coop whitelist
        self.assertEqual(steps[0]["phase"], 1)
        self.assertEqual(steps[0]["last_trigger"], 1000000)

    def test_pressure_at_threshold_is_idle(self):
        steps = self.run_steps(1, 90, 10, 30, 0, 30, 4000, 1,
                               "9000,100,0,0")
        self.assertEqual(steps[0]["decision"], 0)  # IDLE
        self.assertEqual(steps[0]["last_trigger"], 0)

    def test_hysteresis_holds_while_memory_stays_low(self):
        # During an active episode the hysteresis guard keeps the engine
        # quiet even when the pressure path is re-evaluated.
        steps = self.run_steps(1, 90, 10, 30, 0, 30, 4000, 1,
                               "5000,100,0,0", "5000,100,0,60000")
        self.assertEqual(steps[0]["decision"], 1)
        self.assertEqual(steps[1]["decision"], 2)  # WAIT_HYSTERESIS
        self.assertEqual(steps[1]["last_trigger"], 1000000)

    def test_cooldown_blocks_new_pressure_trigger_after_recovery(self):
        # trigger -> recover (episode ends) -> drop again inside cooldown.
        steps = self.run_steps(1, 90, 10, 30, 0, 30, 4000, 1,
                               "5000,100,0,0", "10000,100,0,600000",
                               "5000,100,0,900000")
        self.assertEqual(steps[0]["decision"], 1)
        self.assertEqual(steps[1]["decision"], 0)  # recovered
        self.assertEqual(steps[1]["recovered"], 1)
        self.assertEqual(steps[2]["decision"], 3)  # WAIT_COOLDOWN
        self.assertEqual(steps[2]["last_trigger"], 1000000)

    def test_pressure_after_cooldown_triggers_again(self):
        # trigger -> recover -> drop again AFTER the cooldown window.
        steps = self.run_steps(1, 90, 10, 30, 0, 30, 4000, 1,
                               "5000,100,0,0", "10000,100,0,600000",
                               "5000,100,0,1800001")
        self.assertEqual(steps[0]["decision"], 1)
        self.assertEqual(steps[1]["decision"], 0)
        self.assertEqual(steps[2]["decision"], 1)  # cooldown expired
        self.assertEqual(steps[2]["last_trigger"], 2800001)

    # ---- hysteresis -------------------------------------------------------

    def test_hysteresis_holds_until_recovery(self):
        # threshold 90, hysteresis 10 -> recover requires mem >= 100%.
        steps = self.run_steps(1, 90, 10, 30, 0, 30, 4000, 1,
                               "5000,100,0,0", "9500,100,0,600000",
                               "10000,100,0,700000")
        self.assertEqual(steps[0]["decision"], 1)
        self.assertEqual(steps[1]["decision"], 2)  # WAIT_HYSTERESIS
        self.assertEqual(steps[1]["recovered"], 0)
        self.assertEqual(steps[2]["decision"], 0)  # IDLE after recovery
        self.assertEqual(steps[2]["recovered"], 1)
        self.assertEqual(steps[2]["phase"], 0)

    def test_boundary_recovery_exactly_at_threshold_plus_hysteresis(self):
        steps = self.run_steps(1, 80, 10, 30, 0, 30, 4000, 1,
                               "5000,100,0,0", "9000,100,0,600000")
        self.assertEqual(steps[0]["decision"], 1)
        self.assertEqual(steps[1]["decision"], 0)  # == 90% recovers
        self.assertEqual(steps[1]["recovered"], 1)

    def test_active_episode_blocks_timer_tick(self):
        steps = self.run_steps(1, 90, 10, 30, 1, 30, 4000, 1,
                               "5000,100,0,0", "5000,100,1,6000000")
        self.assertEqual(steps[0]["decision"], 1)
        self.assertEqual(steps[1]["decision"], 2)  # hysteresis wins over timer

    # ---- PSI guard --------------------------------------------------------

    def test_psi_guard_refuses_under_pressure(self):
        steps = self.run_steps(1, 90, 10, 30, 0, 30, 4000, 1,
                               "5000,4500,0,0")
        self.assertEqual(steps[0]["decision"], 4)  # REFUSED_PSI
        self.assertEqual(steps[0]["mask"], 0)
        self.assertEqual(steps[0]["last_trigger"], 0)

    def test_psi_guard_boundary_allows(self):
        steps = self.run_steps(1, 90, 10, 30, 0, 30, 4000, 1,
                               "5000,4000,0,0")
        self.assertEqual(steps[0]["decision"], 1)  # == ceiling is allowed

    def test_psi_guard_precedes_cooldown_and_phase(self):
        # Even inside an active episode, an extreme PSI stall refuses.
        steps = self.run_steps(1, 90, 10, 30, 0, 30, 4000, 1,
                               "5000,100,0,0", "5000,9900,0,60000")
        self.assertEqual(steps[0]["decision"], 1)
        self.assertEqual(steps[1]["decision"], 4)

    # ---- timer path -------------------------------------------------------

    def test_timer_disabled_by_default_even_when_told_to_tick(self):
        steps = self.run_steps(1, 90, 10, 30, 0, 30, 4000, 1,
                               "9000,100,1,0")
        self.assertEqual(steps[0]["decision"], 0)  # IDLE, no trigger
        self.assertEqual(steps[0]["last_trigger"], 0)

    def test_timer_triggers_only_when_enabled(self):
        steps = self.run_steps(1, 90, 10, 30, 1, 30, 4000, 1,
                               "9000,100,1,0")
        self.assertEqual(steps[0]["decision"], 1)
        self.assertEqual(steps[0]["mask"], 1)
        self.assertEqual(steps[0]["last_trigger"], 1000000)

    def test_timer_waits_out_interval(self):
        steps = self.run_steps(1, 90, 10, 30, 1, 30, 4000, 1,
                               "9000,100,1,0", "9000,100,1,600000",
                               "9000,100,1,1800001")
        self.assertEqual(steps[0]["decision"], 1)
        self.assertEqual(steps[1]["decision"], 7)  # WAIT_TIMER
        self.assertEqual(steps[1]["last_trigger"], 1000000)
        self.assertEqual(steps[2]["decision"], 1)
        self.assertEqual(steps[2]["last_trigger"], 2800001)

    # ---- whitelist --------------------------------------------------------

    def test_empty_whitelist_refuses(self):
        steps = self.run_steps(1, 90, 10, 30, 0, 30, 4000, 0,
                               "5000,100,0,0")
        self.assertEqual(steps[0]["decision"], 6)  # NO_MECHANISM
        self.assertEqual(steps[0]["mask"], 0)

    def test_clamp_drops_unknown_mechanism_bits(self):
        out = self.run_bin("clamp", 1, 90, 10, 30, 0, 30, 4000, 0xff)
        self.assertIn("mask=15", out)  # 0xff -> 4 known bits
        out = self.run_bin("clamp", 1, 90, 10, 30, 0, 30, 4000, 0x30)
        self.assertIn("mask=0", out)   # unknown-only mask -> empty

    # ---- editor value clamping -------------------------------------------

    def test_clamp_out_of_range_falls_back_to_defaults(self):
        out = self.run_bin("clamp", 7, 99, 3, 4, 5, 2, 20000, 1)
        self.assertIn("enabled=1", out)
        self.assertIn("iv_en=1", out)
        self.assertIn("thr=90", out)
        self.assertIn("hys=10", out)
        self.assertIn("cd=30", out)
        self.assertIn("iv=30", out)
        self.assertIn("guard=4000", out)

    def test_clamp_keeps_legal_values(self):
        out = self.run_bin("clamp", 1, 75, 5, 1440, 1, 1440, 10000, 15)
        self.assertIn("thr=75", out)
        self.assertIn("hys=5", out)
        self.assertIn("cd=1440", out)
        self.assertIn("iv=1440", out)
        self.assertIn("guard=10000", out)
        self.assertIn("mask=15", out)

    def test_from_values_wires_store_fields_and_defaults_rest(self):
        out = self.run_bin("from-values", 1, 75, 1440)
        self.assertIn("enabled=1", out)
        self.assertIn("thr=75", out)
        self.assertIn("cd=1440", out)
        self.assertIn("iv_en=0", out)   # timer stays off (product default)
        self.assertIn("hys=10", out)
        self.assertIn("guard=4000", out)
        self.assertIn("mask=1", out)
        out = self.run_bin("from-values", 5, 120, 0)
        self.assertIn("enabled=1", out)  # nonzero -> on (editor truth)
        self.assertIn("thr=90", out)     # 120 out of range -> default
        self.assertIn("cd=30", out)      # 0 out of range -> default

    # ---- texts ------------------------------------------------------------

    def test_decision_texts_zh_and_en_complete(self):
        out = self.run_bin("text")
        lines = out.splitlines()
        self.assertEqual(len(lines), 9)
        for i, line in enumerate(lines[:-1]):
            d, zh, en = line.split("|")
            self.assertEqual(int(d), i)
            self.assertTrue(zh)
            self.assertTrue(en)
        # unknown decision falls back, never NULL/empty
        d99, zh99, en99 = lines[-1].split("|")
        self.assertEqual(d99, "99")
        self.assertTrue(zh99)
        self.assertTrue(en99)


if __name__ == "__main__":
    unittest.main()
