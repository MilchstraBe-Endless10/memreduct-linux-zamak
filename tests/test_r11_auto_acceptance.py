"""R11-FINAL: automatic-cleanup controlled-fixture acceptance (ASan + UBSan).

This is the acceptance test for the automatic cleanup path, not a new rule
engine test: the rule engine (native/auto_rules.c), the whitelist -> scheduler
bridge (native/auto_exec.c, native/auto_exec_gui.c) and the scheduler
(native/scheduler.c) are compiled together with a C harness and driven against
a FAKE cgroup tree and a FAKE /proc tree in a TemporaryDirectory. Nothing here
touches the real cgroup tree, the real /proc, or any privileged helper, and
nothing allocates memory to create whole-machine pressure: every "pressure"
value is a number passed into the decision function.

Covered, one test per required behaviour:
- threshold trigger (pressure path) runs exactly one file-first round;
- timer trigger only when interval_enable is on and the interval elapsed;
- minimum interval: a timer tick before the interval is WAIT_TIMER;
- cooldown: a second pressure trigger inside the cooldown window waits;
- hysteresis: an active episode stays quiet until recovery past
  threshold + hysteresis, then ends (recovered=1);
- repeat-trigger guard: an active episode blocks a timer tick, and a second
  pressure trigger inside the episode is WAIT_HYSTERESIS;
- no-candidate safe stop: an empty scope tree stops with NO_CANDIDATE and
  writes nothing;
- disabling stops scheduling immediately: enabled=0 is DISABLED, never runs a
  round, and does not mutate the cross-round state;
- only the verified file-first path runs: the default whitelist maps to
  MR_SCHED_SCOPE_FILE_FIRST, the global page-cache/slab bits map to no
  scheduler mechanism, the cooperative bit stays behind its default-off gate,
  and the scheduler's global gates answer 0;
- isolated config: the editor knobs (settings IDs 160-164) persist through
  preferences_store into a TemporaryDirectory root and reload in a fresh
  process, and the reloaded values drive the same decision function.

The GUI bridge (mr_auto_gui_round) is exercised directly only on paths that
return before the scheduler (disabled, below threshold, timer disabled,
globals-only whitelist, PSI guard), so the real /sys tree is never written.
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
#include <unistd.h>
#include "auto_rules.h"
#include "auto_exec_gui.h"
#include "scheduler.h"
#include "preferences_store.h"

static void fill_rules(struct mr_auto_rules *rules, long long enabled,
                       long long thr, long long hys, long long cd,
                       long long iv_en, long long iv, unsigned long long guard,
                       unsigned long long mask) {
    mr_auto_rules_default(rules);
    rules->enabled = (int32_t)enabled;
    rules->threshold_percent = (int32_t)thr;
    rules->hysteresis_percent = (int32_t)hys;
    rules->cooldown_min = (int32_t)cd;
    rules->interval_enable = (int32_t)iv_en;
    rules->interval_min = (int32_t)iv;
    rules->psi_guard_centi = (uint32_t)guard;
    rules->mechanism_mask = (uint32_t)mask;
    mr_auto_rules_clamp(rules);
}

static int parse_step(const char *text, struct mr_auto_input *in) {
    unsigned long long mem, psi, elapsed;
    long long src;
    if (sscanf(text, "%llu,%llu,%lld,%llu", &mem, &psi, &src, &elapsed) != 4)
        return -1;
    in->now_ms = 1000000ULL + elapsed;
    in->mem_available_centi = (uint32_t)mem;
    in->psi_some_centi = (uint32_t)psi;
    in->trigger_source = (int32_t)src;
    return 0;
}

static void print_decision(int step, const struct mr_auto_decision_out *out,
                           const struct mr_auto_state *st, uint32_t exec_gate,
                           uint32_t exec_map) {
    printf("{\"step\":%d,\"decision\":%d,\"mask\":%u,\"recovered\":%d,"
           "\"phase\":%d,\"last_trigger\":%llu,\"exec_bits\":%u,"
           "\"exec_map\":%u}\n",
           step, out->decision, out->mechanism_mask, out->recovered,
           st->phase, (unsigned long long)st->last_trigger_ms,
           exec_gate, exec_map);
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    if (!strcmp(argv[1], "defaults")) {
        struct mr_auto_rules r;
        struct mr_auto_state st;
        mr_auto_rules_default(&r);
        mr_auto_state_init(&st);
        uint32_t exec_gate = mr_auto_executable_mechanisms(
            &r, mr_auto_sched_gate_default);
        uint32_t exec_map = mr_auto_executable_mechanisms(&r, NULL);
        printf("enabled=%d thr=%d hys=%d cd=%d iv_en=%d iv=%d guard=%u "
               "mask=%u phase=%d last=%llu exec_gate=%u exec_map=%u "
               "gate_scope=%d gate_coop=%d gate_pagecache=%d gate_slab=%d\n",
               r.enabled, r.threshold_percent, r.hysteresis_percent,
               r.cooldown_min, r.interval_enable, r.interval_min,
               r.psi_guard_centi, r.mechanism_mask, st.phase,
               (unsigned long long)st.last_trigger_ms, exec_gate, exec_map,
               mr_sched_gate_scope_mechanisms(), mr_sched_gate_app_coop(),
               mr_sched_gate_global_pagecache(),
               mr_sched_gate_global_slab());
        return 0;
    }
    if (!strcmp(argv[1], "decide")) {
        /* decide enabled thr hys cd iv_en iv guard mask nsteps steps... */
        if (argc < 12) return 2;
        struct mr_auto_rules rules;
        fill_rules(&rules, strtoll(argv[2], NULL, 10),
                   strtoll(argv[3], NULL, 10), strtoll(argv[4], NULL, 10),
                   strtoll(argv[5], NULL, 10), strtoll(argv[6], NULL, 10),
                   strtoll(argv[7], NULL, 10),
                   strtoull(argv[8], NULL, 10),
                   strtoull(argv[9], NULL, 10));
        int nsteps = atoi(argv[10]);
        if (argc < 11 + nsteps) return 2;
        struct mr_auto_state state;
        mr_auto_state_init(&state);
        for (int i = 0; i < nsteps; i++) {
            struct mr_auto_input in;
            if (parse_step(argv[11 + i], &in) != 0) return 2;
            struct mr_auto_decision_out out;
            mr_auto_rules_decide(&rules, &state, &in, &out);
            uint32_t exec_gate = mr_auto_executable_mechanisms(
                &rules, mr_auto_sched_gate_default);
            uint32_t exec_map = mr_auto_executable_mechanisms(&rules, NULL);
            print_decision(i, &out, &state, exec_gate, exec_map);
        }
        return 0;
    }
    if (!strcmp(argv[1], "round")) {
        /* round sysroot procroot enabled thr hys cd iv_en iv guard mask
           nsteps steps... */
        if (argc < 14) return 2;
        const char *sysroot = argv[2];
        const char *procroot = argv[3];
        struct mr_auto_rules rules;
        fill_rules(&rules, strtoll(argv[4], NULL, 10),
                   strtoll(argv[5], NULL, 10), strtoll(argv[6], NULL, 10),
                   strtoll(argv[7], NULL, 10), strtoll(argv[8], NULL, 10),
                   strtoll(argv[9], NULL, 10),
                   strtoull(argv[10], NULL, 10),
                   strtoull(argv[11], NULL, 10));
        int nsteps = atoi(argv[12]);
        if (argc < 13 + nsteps) return 2;
        struct mr_auto_state state;
        mr_auto_state_init(&state);
        struct mr_sched_state sched_state;
        mr_sched_state_init(&sched_state);
        for (int i = 0; i < nsteps; i++) {
            struct mr_auto_input in;
            if (parse_step(argv[13 + i], &in) != 0) return 2;
            struct mr_auto_decision_out out;
            mr_auto_rules_decide(&rules, &state, &in, &out);
            uint32_t exec_gate = mr_auto_executable_mechanisms(
                &rules, mr_auto_sched_gate_default);
            uint32_t exec_map = mr_auto_executable_mechanisms(&rules, NULL);
            if (out.decision != MR_AUTO_DECISION_TRIGGER) {
                print_decision(i, &out, &state, exec_gate, exec_map);
                continue;
            }
            if (exec_gate == 0) {
                /* same contract as auto_exec_gui.c: TRIGGER with an empty
                 * executable set becomes NO_MECHANISM, no round runs */
                out.decision = MR_AUTO_DECISION_NO_MECHANISM;
                print_decision(i, &out, &state, exec_gate, exec_map);
                continue;
            }
            struct mr_sched_config cfg;
            mr_sched_config_default(&cfg);
            cfg.sys_root = sysroot;
            cfg.proc_root = procroot;
            cfg.psi_stop_centi = rules.psi_guard_centi;
            struct mr_sched_evidence ev;
            memset(&ev, 0, sizeof(ev));
            ev.now_ms = in.now_ms;
            ev.mem_available = 2ull * 1024 * 1024 * 1024;
            ev.psi_some_centi = in.psi_some_centi;
            ev.user_uid = (uint64_t)getuid();
            struct mr_sched_result res;
            mr_sched_round_with_state(&cfg, &ev, &sched_state, &res);
            printf("{\"step\":%d,\"decision\":%d,\"mask\":%u,\"recovered\":%d,"
                   "\"phase\":%d,\"last_trigger\":%llu,\"exec_bits\":%u,"
                   "\"exec_map\":%u,\"status\":%lld,\"stop\":%lld,"
                   "\"mech\":%lld,\"scope\":\"%s\",\"requested\":%lld,"
                   "\"accepted\":%lld,\"mem_before\":%lld,\"mem_after\":%lld,"
                   "\"mem_after_valid\":%u,\"stop_en\":\"%s\",\"stop_zh\":\"%s\"}\n",
                   i, out.decision, out.mechanism_mask, out.recovered,
                   state.phase, (unsigned long long)state.last_trigger_ms,
                   exec_gate, exec_map, (long long)res.status,
                   (long long)res.stop, (long long)res.mechanism, res.scope,
                   (long long)res.requested_bytes,
                   (long long)res.accepted_bytes,
                   (long long)res.mem_available_before,
                   (long long)res.mem_available_after,
                   (unsigned)res.mem_available_after_valid,
                   mr_sched_stop_text(res.stop, 0),
                   mr_sched_stop_text(res.stop, 1));
        }
        return 0;
    }
    if (!strcmp(argv[1], "gui")) {
        /* Only non-scheduler paths of the real GUI bridge: every call below
         * returns before mr_sched_round, so the real /sys is never written. */
        mr_auto_gui_reset_state();
        int64_t r_disabled = mr_auto_gui_round(0, 90, 30, 10, 0, 30, 4000, 1,
                                               5000, 100, 0, 1000000, 0);
        int64_t st_disabled = mr_auto_gui_last_status();
        mr_auto_gui_reset_state();
        int64_t r_below = mr_auto_gui_round(1, 90, 30, 10, 0, 30, 4000, 1,
                                            9500, 100, 0, 1000000, 0);
        int64_t st_below = mr_auto_gui_last_status();
        mr_auto_gui_reset_state();
        int64_t r_timer_off = mr_auto_gui_round(1, 90, 30, 10, 0, 30, 4000, 1,
                                                5000, 100, 1, 1000000, 0);
        int64_t st_timer_off = mr_auto_gui_last_status();
        mr_auto_gui_reset_state();
        int64_t r_globals = mr_auto_gui_round(1, 90, 30, 10, 0, 30, 4000, 12,
                                              5000, 100, 0, 1000000, 0);
        int64_t st_globals = mr_auto_gui_last_status();
        int64_t bits_globals = mr_auto_gui_last_exec_bits();
        mr_auto_gui_reset_state();
        int64_t r_psi = mr_auto_gui_round(1, 90, 30, 10, 0, 30, 4000, 1,
                                          5000, 4500, 0, 1000000, 0);
        int64_t st_psi = mr_auto_gui_last_status();
        printf("{\"disabled\":%lld,\"st_disabled\":%lld,\"below\":%lld,"
               "\"st_below\":%lld,\"timer_off\":%lld,\"st_timer_off\":%lld,"
               "\"globals\":%lld,\"st_globals\":%lld,\"bits_globals\":%lld,"
               "\"psi\":%lld,\"st_psi\":%lld}\n",
               (long long)r_disabled, (long long)st_disabled,
               (long long)r_below, (long long)st_below,
               (long long)r_timer_off, (long long)st_timer_off,
               (long long)r_globals, (long long)st_globals,
               (long long)bits_globals, (long long)r_psi, (long long)st_psi);
        return 0;
    }
    if (!strcmp(argv[1], "store-defaults")) {
        int64_t load = mr_preferences_load();
        printf("load=%lld enabled=%lld thr=%lld cd=%lld hys=%lld iv_en=%lld "
               "iv=%lld guard=%lld mask=%lld\n",
               (long long)load,
               (long long)mr_preferences_auto_enabled(),
               (long long)mr_preferences_auto_threshold(),
               (long long)mr_preferences_auto_cooldown_min(),
               (long long)mr_preferences_auto_hysteresis(),
               (long long)mr_preferences_auto_interval_enable(),
               (long long)mr_preferences_auto_interval_min(),
               (long long)mr_preferences_auto_psi_guard_centi(),
               (long long)mr_preferences_auto_mechanism_mask());
        return 0;
    }
    if (!strcmp(argv[1], "store-set")) {
        int64_t load = mr_preferences_load();
        int64_t s1 = mr_preferences_set_auto_enabled(1);
        int64_t s2 = mr_preferences_set_auto_threshold(85);
        int64_t s3 = mr_preferences_set_auto_cooldown_min(10);
        int64_t s4 = mr_preferences_set_auto_hysteresis(12);
        int64_t s5 = mr_preferences_set_auto_interval_enable(1);
        int64_t s6 = mr_preferences_set_auto_interval_min(45);
        int64_t s7 = mr_preferences_set_auto_psi_guard_centi(5500);
        int64_t s8 = mr_preferences_set_auto_mechanism_mask(3);
        printf("load=%lld set=%lld,%lld,%lld,%lld,%lld,%lld,%lld,%lld\n",
               (long long)load, (long long)s1, (long long)s2, (long long)s3,
               (long long)s4, (long long)s5, (long long)s6, (long long)s7,
               (long long)s8);
        return 0;
    }
    if (!strcmp(argv[1], "store-reload")) {
        int64_t load = mr_preferences_load();
        printf("load=%lld enabled=%lld thr=%lld cd=%lld hys=%lld iv_en=%lld "
               "iv=%lld guard=%lld mask=%lld\n",
               (long long)load,
               (long long)mr_preferences_auto_enabled(),
               (long long)mr_preferences_auto_threshold(),
               (long long)mr_preferences_auto_cooldown_min(),
               (long long)mr_preferences_auto_hysteresis(),
               (long long)mr_preferences_auto_interval_enable(),
               (long long)mr_preferences_auto_interval_min(),
               (long long)mr_preferences_auto_psi_guard_centi(),
               (long long)mr_preferences_auto_mechanism_mask());
        return 0;
    }
    return 9;
}
'''


def uid_value():
    return os.geteuid()


class AutoAcceptanceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_build = tempfile.mkdtemp(prefix="r11-auto-build-")
        cls.config_root = os.path.join(cls.tmp_build, "config")
        os.makedirs(cls.config_root, mode=0o700)
        os.chmod(cls.config_root, 0o700)
        csrc = os.path.join(cls.tmp_build, "harness.c")
        with open(csrc, "w") as f:
            f.write(HARNESS)
        cls.bin = os.path.join(cls.tmp_build, "r11-auto-test")
        cmd = ["cc", "-std=c11", "-Wall", "-Wextra", "-g", "-O1",
               "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
               "-DMR_PREFERENCES_TESTING",
               f'-DMR_PREFERENCES_TEST_ROOT="{cls.config_root}"',
               "-I", NATIVE, "-o", cls.bin, csrc,
               os.path.join(NATIVE, "auto_rules.c"),
               os.path.join(NATIVE, "auto_exec.c"),
               os.path.join(NATIVE, "auto_exec_gui.c"),
               os.path.join(NATIVE, "scheduler.c"),
               os.path.join(NATIVE, "anon_reclaim.c"),
               os.path.join(NATIVE, "app_coop.c"),
               os.path.join(NATIVE, "balance_reclaim.c"),
               os.path.join(NATIVE, "balance_policy.c"),
               os.path.join(NATIVE, "balance_snapshot.c"),
               os.path.join(NATIVE, "balance_pulse.c"),
               os.path.join(NATIVE, "zram_status.c"),
               os.path.join(NATIVE, "preferences_store.c"), "-lpthread"]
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

    def run_json(self, *args):
        return [json.loads(line) for line in self.run_bin(*args).splitlines()]

    def make_env(self, scopes, after_kib=2_100_000, after_psi_centi=100):
        """Fake cgroup tree + fake /proc tree in a TemporaryDirectory."""
        tmp = tempfile.mkdtemp(prefix="r11-auto-env-")
        self.addCleanup(shutil.rmtree, tmp, True)
        uid = uid_value()
        sysroot = os.path.join(tmp, "sys")
        base = os.path.join(
            sysroot, "fs/cgroup", "user.slice", f"user-{uid}.slice",
            f"user@{uid}.service", "app.slice")
        os.makedirs(base)
        for spec in scopes:
            d = os.path.join(base, spec["name"])
            os.makedirs(d)
            inactive = int(spec.get("inactive", 0))
            active = int(spec.get("active", 0))
            slab = int(spec.get("slab", 0))
            file_bytes = spec.get("file")
            if file_bytes is None:
                file_bytes = inactive + active + slab
            with open(os.path.join(d, "memory.stat"), "w") as f:
                f.write(f"anon 1000\nfile {file_bytes}\n"
                        f"inactive_file {inactive}\nactive_file {active}\n"
                        f"slab_reclaimable {slab}\n")
            if spec.get("reclaim", True):
                open(os.path.join(d, "memory.reclaim"), "w").close()
        procroot = os.path.join(tmp, "proc")
        os.makedirs(procroot)
        with open(os.path.join(procroot, "meminfo"), "w") as f:
            f.write(f"MemAvailable: {after_kib} kB\n")
        os.makedirs(os.path.join(procroot, "pressure"))
        avg10 = after_psi_centi / 100.0
        with open(os.path.join(procroot, "pressure", "memory"), "w") as f:
            f.write(f"some avg10={avg10:.2f} avg60={avg10:.2f} "
                    f"avg300={avg10:.2f} total=0\n"
                    f"full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
        return {"tmp": tmp, "sysroot": sysroot, "procroot": procroot,
                "base": base, "uid": uid}

    def decide(self, steps, enabled=1, thr=90, hys=10, cd=30, iv_en=0, iv=30,
               guard=4000, mask=1):
        args = ["decide", enabled, thr, hys, cd, iv_en, iv, guard, mask,
                len(steps), *steps]
        return self.run_json(*args)

    def round(self, env, steps, enabled=1, thr=90, hys=10, cd=30, iv_en=0,
              iv=30, guard=4000, mask=1):
        args = ["round", env["sysroot"], env["procroot"], enabled, thr, hys,
                cd, iv_en, iv, guard, mask, len(steps), *steps]
        return self.run_json(*args)

    # --- defaults and gates ---------------------------------------------------
    def test_defaults_are_off_and_file_first_only(self):
        fields = dict(kv.split("=") for kv in self.run_bin("defaults").split())
        self.assertEqual(fields["enabled"], "0")
        self.assertEqual(fields["iv_en"], "0")
        self.assertEqual(fields["mask"], "1")
        self.assertEqual(fields["exec_gate"], "2")  # 1 << FILE_FIRST(1)
        self.assertEqual(fields["exec_map"], "2")
        self.assertEqual(fields["gate_scope"], "1")
        self.assertEqual(fields["gate_pagecache"], "0")
        self.assertEqual(fields["gate_slab"], "0")

    def test_global_and_coop_bits_never_reach_a_scheduler_mechanism(self):
        # mask 12 = global pagecache | global slab: both map to -1, so the
        # executable set is empty even without a gate.
        out = self.decide(["5000,100,0,0"], mask=12)[0]
        self.assertEqual(out["decision"], 1)  # TRIGGER at the rule level
        self.assertEqual(out["exec_map"], 0)
        self.assertEqual(out["exec_bits"], 0)
        # mask 2 = cooperative only: it maps to APP_COOP (1 << 3) but the
        # production gate is closed by default (no verified endpoint).
        coop = self.decide(["5000,100,0,0"], mask=2)[0]
        self.assertEqual(coop["exec_map"], 8)
        self.assertEqual(coop["exec_bits"], 0)
        # mask 3 = scope-file | coop: the executable set keeps only file-first
        # while the coop gate is closed.
        mixed = self.decide(["5000,100,0,0"], mask=3)[0]
        self.assertEqual(mixed["exec_bits"], 2)

    # --- the eight required behaviours ---------------------------------------
    def test_threshold_trigger_runs_one_file_first_round(self):
        env = self.make_env([{"name": "app-test.scope",
                              "inactive": 300_000_000,
                              "active": 1_000_000}])
        out = self.round(env, ["8000,100,0,0"])[0]
        self.assertEqual(out["decision"], 1)
        self.assertEqual(out["exec_bits"], 2)
        self.assertEqual(out["mech"], 1)  # MR_SCHED_SCOPE_FILE_FIRST
        self.assertEqual(out["scope"], "app-test.scope")
        self.assertEqual(out["status"], 0)
        self.assertEqual(out["stop"], 0)
        self.assertGreater(out["requested"], 0)
        self.assertGreater(out["accepted"], 0)
        self.assertEqual(out["mem_after_valid"], 1)
        self.assertEqual(out["mem_after"], 2_100_000 * 1024)

    def test_below_threshold_is_idle_and_runs_nothing(self):
        env = self.make_env([{"name": "app-test.scope",
                              "inactive": 300_000_000}])
        out = self.round(env, ["9500,100,0,0"])[0]
        self.assertEqual(out["decision"], 0)  # IDLE
        self.assertNotIn("mech", out)

    def test_timer_trigger_requires_enable_and_interval(self):
        env = self.make_env([{"name": "app-test.scope",
                              "inactive": 300_000_000}])
        # timer disabled: a timer tick is IDLE, never a round
        off = self.round(env, ["9500,100,1,0"], iv_en=0)[0]
        self.assertEqual(off["decision"], 0)
        self.assertNotIn("mech", off)
        # timer enabled: first tick triggers, a tick before the interval waits
        steps = ["9500,100,1,0", "9500,100,1,60000",
                 "9500,100,1,1800000"]
        out = self.round(env, steps, iv_en=1, iv=30)
        self.assertEqual(out[0]["decision"], 1)
        self.assertEqual(out[0]["mech"], 1)
        self.assertEqual(out[1]["decision"], 7)  # WAIT_TIMER
        self.assertEqual(out[2]["decision"], 1)

    def test_cooldown_blocks_second_pressure_trigger(self):
        env = self.make_env([{"name": "app-test.scope",
                              "inactive": 300_000_000}])
        # trigger at t=0, recover past threshold+hysteresis at t=1s, then a
        # second pressure trigger inside the 30 min cooldown waits.
        steps = ["8000,100,0,0", "10000,100,0,1000", "8000,100,0,2000",
                 "8000,100,0,1800001"]
        out = self.round(env, steps, thr=90, hys=10, cd=30)
        self.assertEqual(out[0]["decision"], 1)
        self.assertEqual(out[1]["decision"], 0)
        self.assertEqual(out[1]["recovered"], 1)
        self.assertEqual(out[2]["decision"], 3)  # WAIT_COOLDOWN
        self.assertEqual(out[3]["decision"], 1)

    def test_hysteresis_holds_until_recovery(self):
        # threshold 80, hysteresis 10 -> recover at 90.00% available.
        steps = ["7000,100,0,0", "8500,100,0,1000", "8900,100,0,2000",
                 "9000,100,0,3000"]
        out = self.decide(steps, thr=80, hys=10)
        self.assertEqual(out[0]["decision"], 1)
        self.assertEqual(out[1]["decision"], 2)  # WAIT_HYSTERESIS
        self.assertEqual(out[2]["decision"], 2)
        self.assertEqual(out[3]["decision"], 0)
        self.assertEqual(out[3]["recovered"], 1)
        self.assertEqual(out[3]["phase"], 0)

    def test_repeat_trigger_guard_blocks_timer_and_pressure(self):
        # An active episode is not bypassed by a timer tick and a second
        # pressure trigger inside the episode waits for hysteresis.
        steps = ["7000,100,0,0", "7000,100,1,60000", "7000,100,0,120000"]
        out = self.decide(steps, thr=80, hys=10, iv_en=1, iv=5)
        self.assertEqual(out[0]["decision"], 1)
        self.assertEqual(out[1]["decision"], 2)  # WAIT_HYSTERESIS, not TRIGGER
        self.assertEqual(out[2]["decision"], 2)
        self.assertEqual(out[0]["last_trigger"], out[2]["last_trigger"])

    def test_no_candidate_stops_safely_and_writes_nothing(self):
        env = self.make_env([])
        out = self.round(env, ["8000,100,0,0"])[0]
        self.assertEqual(out["decision"], 1)
        self.assertEqual(out["status"], 2)
        self.assertEqual(out["stop"], 2)  # NO_CANDIDATE
        self.assertEqual(out["mech"], 0)
        self.assertEqual(out["accepted"], 0)
        self.assertIn("no safe candidate", out["stop_en"])
        self.assertIn("没有找到可安全回收的候选", out["stop_zh"])

    def test_disable_stops_scheduling_immediately(self):
        env = self.make_env([{"name": "app-test.scope",
                              "inactive": 300_000_000}])
        # enabled=0: DISABLED, no round, state untouched even under pressure
        out = self.round(env, ["5000,100,0,0", "5000,100,1,60000"],
                         enabled=0, iv_en=1)
        for row in out:
            self.assertEqual(row["decision"], 5)  # DISABLED
            self.assertEqual(row["phase"], 0)
            self.assertEqual(row["last_trigger"], 0)
            self.assertNotIn("mech", row)
        # the real GUI bridge agrees and never records a round
        gui = json.loads(self.run_bin("gui"))
        self.assertEqual(gui["disabled"], 5)
        self.assertEqual(gui["st_disabled"], -1)

    # --- the real GUI bridge on non-scheduler paths ---------------------------
    def test_gui_bridge_never_runs_scheduler_on_refusals(self):
        gui = json.loads(self.run_bin("gui"))
        self.assertEqual(gui["below"], 0)       # IDLE
        self.assertEqual(gui["st_below"], -1)
        self.assertEqual(gui["timer_off"], 0)   # timer disabled -> IDLE
        self.assertEqual(gui["st_timer_off"], -1)
        self.assertEqual(gui["globals"], 6)     # NO_MECHANISM
        self.assertEqual(gui["st_globals"], -1)
        self.assertEqual(gui["bits_globals"], 0)
        self.assertEqual(gui["psi"], 4)         # REFUSED_PSI
        self.assertEqual(gui["st_psi"], -1)

    # --- isolated config: editor knobs persist and reload ---------------------
    def test_editor_knobs_persist_in_isolated_config_and_reload(self):
        defaults = dict(kv.split("=")
                        for kv in self.run_bin("store-defaults").split())
        self.assertEqual(defaults["enabled"], "0")
        self.assertEqual(defaults["thr"], "90")
        self.assertEqual(defaults["cd"], "30")
        self.assertEqual(defaults["hys"], "10")
        self.assertEqual(defaults["iv_en"], "0")
        self.assertEqual(defaults["iv"], "30")
        self.assertEqual(defaults["guard"], "4000")
        self.assertEqual(defaults["mask"], "1")
        set_out = dict(kv.split("=")
                       for kv in self.run_bin("store-set").split())
        self.assertEqual(set_out["set"], "0,0,0,0,0,0,0,0")
        # fresh process: the values come back from the isolated config file
        reloaded = dict(kv.split("=")
                        for kv in self.run_bin("store-reload").split())
        self.assertEqual(reloaded["load"], "1")  # VALID
        self.assertEqual(reloaded["enabled"], "1")
        self.assertEqual(reloaded["thr"], "85")
        self.assertEqual(reloaded["cd"], "10")
        self.assertEqual(reloaded["hys"], "12")
        self.assertEqual(reloaded["iv_en"], "1")
        self.assertEqual(reloaded["iv"], "45")
        self.assertEqual(reloaded["guard"], "5500")
        self.assertEqual(reloaded["mask"], "3")
        # the reloaded values drive the same decision function: threshold 85,
        # hysteresis 12 -> recover at 97.00%; mask 3 keeps file-first only.
        steps = ["8000,100,0,0", "9600,100,0,1000", "9700,100,0,2000"]
        out = self.decide(steps, enabled=1, thr=85, hys=12, cd=10, iv_en=1,
                          iv=45, guard=5500, mask=3)
        self.assertEqual(out[0]["decision"], 1)
        self.assertEqual(out[0]["exec_bits"], 2)
        self.assertEqual(out[1]["decision"], 2)
        self.assertEqual(out[2]["decision"], 0)
        self.assertEqual(out[2]["recovered"], 1)


if __name__ == "__main__":
    unittest.main()
