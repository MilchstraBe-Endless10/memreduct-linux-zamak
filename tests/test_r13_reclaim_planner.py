"""R13: layered reclaim planner (native/reclaim_planner.c).

Pure-function tests: file-first stays Layer 1; anonymous reclaim is only
planned when cold evidence is sufficient AND swap backend risk is acceptable;
MEDIUM risk halves the budget; HIGH/UNKNOWN never select anon; ZRAM-only is
claimed only when the swap assessment actually observed ZRAM receiving.
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NATIVE = os.path.join(ROOT, "native")
MIB = 1024 * 1024
GIB = 1024 * MIB

HARNESS = r'''
#define _POSIX_C_SOURCE 200809L
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "reclaim_planner.h"

static void print_plan(const struct mr_plan *p, int rc) {
    printf("{\"rc\":%d,\"selected_layer\":%d,\"layer_name\":\"%s\","
           "\"stop\":%d,\"stop_name\":\"%s\",\"reason\":\"%s\","
           "\"zram_only_observed\":%d,"
           "\"file\":{\"reclaimable\":%lld,\"budget\":%llu,"
           "\"stop\":%d,\"stop_name\":\"%s\",\"reason\":\"%s\"},"
           "\"anon\":{\"reclaimable\":%lld,\"confidence\":%d,"
           "\"confidence_name\":\"%s\",\"disk_swap_risk\":%d,"
           "\"risk_name\":\"%s\",\"compression_cost\":%lld,"
           "\"reaccess_ms\":%lld,\"budget\":%llu,\"stop\":%d,"
           "\"stop_name\":\"%s\",\"reason\":\"%s\","
           "\"zram_only_observed\":%d}}\n",
           rc, (int)p->selected_layer, mr_plan_layer_name(p->selected_layer),
           (int)p->stop, mr_plan_stop_name(p->stop), p->reason,
           p->zram_only_observed,
           (long long)p->file_first.reclaimable_bytes,
           (unsigned long long)p->file_first.request_budget_bytes,
           (int)p->file_first.stop, mr_plan_stop_name(p->file_first.stop),
           p->file_first.reason,
           (long long)p->anon.reclaimable_bytes, p->anon.confidence,
           mr_cold_confidence_name((enum mr_cold_confidence)p->anon.confidence),
           p->anon.disk_swap_risk,
           mr_swap_risk_name((enum mr_swap_risk)p->anon.disk_swap_risk),
           (long long)p->anon.compression_cost_bytes,
           (long long)p->anon.reaccess_cost_ms,
           (unsigned long long)p->anon.request_budget_bytes,
           (int)p->anon.stop, mr_plan_stop_name(p->anon.stop),
           p->anon.reason, p->anon.zram_only_observed);
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    if (!strcmp(argv[1], "defaults")) {
        struct mr_plan_config c;
        mr_plan_config_default(&c);
        printf("{\"max_request\":%llu,\"min_request\":%llu,"
               "\"medium_pct\":%u,\"psi_stop\":%u,\"reaccess\":%u,"
               "\"ratio_centi\":%u}\n",
               (unsigned long long)c.max_request_bytes,
               (unsigned long long)c.min_request_bytes,
               c.medium_risk_budget_percent, c.psi_stop_centi,
               c.reaccess_mib_per_s, c.zram_compression_ratio_centi);
        return 0;
    }
    if (!strcmp(argv[1], "plan")) {
        if (argc < 26) return 2;
        struct mr_sched_scope s;
        memset(&s, 0, sizeof s);
        snprintf(s.name, sizeof s.name, "app-r13-test.scope");
        s.file_bytes = atoll(argv[2]);
        s.active_file = atoll(argv[3]);
        s.inactive_file = atoll(argv[4]);
        s.slab_reclaimable = atoll(argv[5]);
        s.anon_bytes = atoll(argv[6]);
        s.inactive_anon = atoll(argv[7]);
        struct mr_sched_config sc;
        mr_sched_config_default(&sc);
        sc.anon_enabled = atoi(argv[8]);
        struct mr_cold_anon_evidence cold;
        memset(&cold, 0, sizeof cold);
        cold.valid = atoi(argv[9]);
        cold.confidence = (enum mr_cold_confidence)atoi(argv[10]);
        cold.reason = (enum mr_cold_reason)atoi(argv[11]);
        cold.observed_inactive_anon_bytes = atoll(argv[12]);
        cold.estimated_cold_bytes = atoll(argv[13]);
        cold.candidate_allowed = atoi(argv[14]);
        struct mr_swap_backend_assessment swap;
        memset(&swap, 0, sizeof swap);
        swap.valid = atoi(argv[15]);
        swap.fail_closed = atoi(argv[16]);
        swap.risk = (enum mr_swap_risk)atoi(argv[17]);
        swap.backend_observed = (enum mr_swap_backend_observed)atoi(argv[18]);
        snprintf(swap.reason, sizeof swap.reason, "%s", argv[19]);
        swap.zram_ratio_orig_to_compr = atof(argv[20]);
        swap.zram_only_observed = atoi(argv[21]);
        swap.psi_some_avg10_centi = atoll(argv[22]);
        struct mr_plan_config cfg;
        mr_plan_config_default(&cfg);
        if (atoll(argv[23]) > 0) cfg.max_request_bytes = (uint64_t)atoll(argv[23]);
        if (atoll(argv[24]) > 0) cfg.min_request_bytes = (uint64_t)atoll(argv[24]);
        if (atoi(argv[25]) > 0) cfg.medium_risk_budget_percent = (uint32_t)atoi(argv[25]);
        if (argc > 26 && atoi(argv[26]) > 0) cfg.psi_stop_centi = (uint32_t)atoi(argv[26]);
        struct mr_plan p;
        int rc = mr_reclaim_plan(&s, &sc, &cold, &swap, &cfg, &p);
        print_plan(&p, rc);
        return 0;
    }
    return 9;
}
'''


class ReclaimPlannerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_build = tempfile.mkdtemp(prefix="r13-plan-build-")
        csrc = os.path.join(cls.tmp_build, "harness.c")
        with open(csrc, "w") as f:
            f.write(HARNESS)
        cls.bin = os.path.join(cls.tmp_build, "r13-plan-test")
        cmd = ["cc", "-std=c11", "-Wall", "-Wextra", "-g", "-O1",
               "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
               "-I", NATIVE, "-o", cls.bin, csrc,
               os.path.join(NATIVE, "reclaim_planner.c"),
               os.path.join(NATIVE, "scheduler.c"),
               os.path.join(NATIVE, "anon_reclaim.c"),
               os.path.join(NATIVE, "app_coop.c"),
               os.path.join(NATIVE, "balance_reclaim.c"),
               os.path.join(NATIVE, "balance_policy.c"),
               os.path.join(NATIVE, "balance_snapshot.c"),
               os.path.join(NATIVE, "balance_pulse.c"),
               os.path.join(NATIVE, "zram_status.c"),
               os.path.join(NATIVE, "cold_anon.c"),
               os.path.join(NATIVE, "swap_backend.c"), "-lpthread"]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(r.stderr[-4000:])
        cls.env = dict(os.environ)
        cls.env["ASAN_OPTIONS"] = "detect_leaks=1:halt_on_error=1"
        cls.env["UBSAN_OPTIONS"] = "halt_on_error=1:print_stacktrace=1"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp_build, ignore_errors=True)

    def run_bin(self, *args):
        r = subprocess.run([self.bin, *map(str, args)],
                           capture_output=True, text=True, timeout=30,
                           env=self.env)
        if r.returncode != 0:
            self.fail(f"harness rc={r.returncode}: {r.stderr}")
        return json.loads(r.stdout.strip())

    def plan(self, **over):
        # enum values: cold conf 0 unknown/1 none/2 weak/3 sufficient;
        # cold reason 9 sufficient; swap risk 0 unknown/1 low/2 medium/3 high;
        # backend 0 unknown/1 zram/2 disk/3 mixed/4 none.
        p = dict(file_bytes=0, active_file=0, inactive_file=0, slab=0,
                 anon_bytes=1000 * MIB, inactive_anon=700 * MIB,
                 anon_enabled=1, cold_valid=1, cold_conf=3, cold_reason=9,
                 cold_observed=700 * MIB, cold_estimated=350 * MIB,
                 cold_candidate=1, swap_valid=1, swap_fail=0, swap_risk=1,
                 swap_backend=1, swap_reason="zram_receiving",
                 swap_ratio=3.0, swap_zram_only=1, swap_psi=100,
                 max_req=0, min_req=0, medium_pct=0, psi_stop=0)
        p.update(over)
        args = [p["file_bytes"], p["active_file"], p["inactive_file"],
                p["slab"], p["anon_bytes"], p["inactive_anon"],
                p["anon_enabled"], p["cold_valid"], p["cold_conf"],
                p["cold_reason"], p["cold_observed"], p["cold_estimated"],
                p["cold_candidate"], p["swap_valid"], p["swap_fail"],
                p["swap_risk"], p["swap_backend"], p["swap_reason"],
                p["swap_ratio"], p["swap_zram_only"], p["swap_psi"],
                p["max_req"], p["min_req"], p["medium_pct"], p["psi_stop"]]
        return self.run_bin("plan", *args)

    def test_defaults(self):
        r = self.run_bin("defaults")
        self.assertEqual(r["max_request"], 256 * MIB)
        self.assertEqual(r["min_request"], 16 * MIB)
        self.assertEqual(r["medium_pct"], 50)
        self.assertEqual(r["psi_stop"], 1200)
        self.assertEqual(r["reaccess"], 30)
        self.assertEqual(r["ratio_centi"], 120)

    def test_file_first_is_layer_one(self):
        r = self.plan(file_bytes=220 * MIB, active_file=10 * MIB,
                      inactive_file=200 * MIB)
        self.assertEqual(r["layer_name"], "file_first")
        self.assertEqual(r["file"]["reclaimable"], 200 * MIB)
        self.assertEqual(r["file"]["budget"], 200 * MIB)
        self.assertEqual(r["anon"]["stop_name"], "file_first_preferred")
        self.assertEqual(r["anon"]["budget"], 0)
        self.assertEqual(r["zram_only_observed"], 0)

    def test_anon_selected_with_sufficient_cold_and_low_risk_zram(self):
        r = self.plan()
        self.assertEqual(r["layer_name"], "anon")
        self.assertEqual(r["stop_name"], "none")
        self.assertEqual(r["anon"]["reclaimable"], 350 * MIB)
        self.assertEqual(r["anon"]["budget"], 256 * MIB)
        self.assertEqual(r["anon"]["compression_cost"], 350 * MIB * 100 // 300)
        self.assertEqual(r["anon"]["reaccess_ms"],
                         350 * MIB * 1000 // (30 * MIB))
        self.assertEqual(r["anon"]["zram_only_observed"], 1)
        self.assertEqual(r["zram_only_observed"], 1)

    def test_anon_disabled_stops(self):
        r = self.plan(anon_enabled=0)
        self.assertEqual(r["layer_name"], "stop")
        self.assertEqual(r["stop_name"], "anon_disabled")

    def test_cold_evidence_weak_stops(self):
        r = self.plan(cold_conf=2, cold_reason=8, cold_estimated=0,
                      cold_candidate=0)
        self.assertEqual(r["layer_name"], "stop")
        self.assertEqual(r["stop_name"], "cold_evidence_insufficient")
        self.assertEqual(r["anon"]["budget"], 0)

    def test_cold_candidate_not_allowed_stops(self):
        r = self.plan(cold_candidate=0)
        self.assertEqual(r["layer_name"], "stop")
        self.assertEqual(r["stop_name"], "cold_evidence_insufficient")

    def test_swap_backend_unknown_stops(self):
        r = self.plan(swap_valid=0, swap_fail=1, swap_risk=0,
                      swap_backend=0, swap_reason="telemetry_missing",
                      swap_zram_only=0)
        self.assertEqual(r["layer_name"], "stop")
        self.assertEqual(r["stop_name"], "swap_backend_unknown")

    def test_disk_swap_high_risk_stops(self):
        r = self.plan(swap_risk=3, swap_backend=2,
                      swap_reason="disk_swap_receiving", swap_zram_only=0)
        self.assertEqual(r["layer_name"], "stop")
        self.assertEqual(r["stop_name"], "disk_swap_risk_high")
        self.assertEqual(r["anon"]["budget"], 0)

    def test_zram_unhealthy_high_risk_stops(self):
        r = self.plan(swap_risk=3, swap_backend=1,
                      swap_reason="zram_unhealthy", swap_zram_only=0)
        self.assertEqual(r["layer_name"], "stop")
        self.assertEqual(r["stop_name"], "zram_unhealthy")

    def test_medium_risk_halves_budget_and_no_zram_only(self):
        r = self.plan(swap_risk=2, swap_backend=3,
                      swap_reason="mixed_backend", swap_zram_only=0)
        self.assertEqual(r["layer_name"], "anon")
        self.assertEqual(r["anon"]["budget"], 128 * MIB)
        self.assertEqual(r["anon"]["compression_cost"], 350 * MIB * 100 // 300)
        self.assertEqual(r["zram_only_observed"], 0)
        self.assertEqual(r["anon"]["zram_only_observed"], 0)

    def test_medium_risk_disk_backend_has_no_compression_cost(self):
        r = self.plan(swap_risk=2, swap_backend=2,
                      swap_reason="disk_swap_receiving", swap_zram_only=0)
        self.assertEqual(r["layer_name"], "anon")
        self.assertEqual(r["anon"]["budget"], 128 * MIB)
        self.assertEqual(r["anon"]["compression_cost"], 0)
        self.assertEqual(r["zram_only_observed"], 0)

    def test_psi_high_stops(self):
        r = self.plan(swap_psi=1200)
        self.assertEqual(r["layer_name"], "stop")
        self.assertEqual(r["stop_name"], "psi_high")

    def test_low_yield_stops(self):
        r = self.plan(cold_estimated=10 * MIB)
        self.assertEqual(r["layer_name"], "stop")
        self.assertEqual(r["stop_name"], "low_yield")

    def test_sched_cap_limits_estimate(self):
        r = self.plan(anon_bytes=100 * MIB, inactive_anon=70 * MIB,
                      cold_observed=70 * MIB, cold_estimated=350 * MIB)
        self.assertEqual(r["layer_name"], "anon")
        self.assertEqual(r["anon"]["reclaimable"], 50 * MIB)
        self.assertEqual(r["anon"]["budget"], 50 * MIB)

    def test_file_first_below_min_falls_through_to_anon(self):
        r = self.plan(file_bytes=8 * MIB, active_file=0,
                      inactive_file=8 * MIB)
        self.assertEqual(r["file"]["budget"], 0)
        self.assertEqual(r["file"]["stop_name"], "low_yield")
        self.assertEqual(r["layer_name"], "anon")

    def test_zram_only_observed_requires_swap_claim(self):
        r = self.plan(swap_zram_only=0)
        self.assertEqual(r["layer_name"], "anon")
        self.assertEqual(r["zram_only_observed"], 0)
        self.assertEqual(r["anon"]["zram_only_observed"], 0)


if __name__ == "__main__":
    unittest.main()
