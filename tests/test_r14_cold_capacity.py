"""R14: multi-window cold anonymous capacity model (native/cold_anon.c).

ASan/UBSan C harness with synthetic evidence windows; no real cgroup is
written and no fixture is started.  Pins the conservative aggregation:
all windows must be SUFFICIENT for a non-zero candidate, swapcached is never
added to anon, active_anon is an LRU-based lower bound, and net physical
savings are candidate * (1 - 1/ratio), never the pre-compression bytes.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NATIVE = os.path.join(ROOT, "native")
SCRIPTS = os.path.join(ROOT, "scripts")
MIB = 1024 * 1024
GIB = 1024 * MIB

HARNESS = r'''
#define _POSIX_C_SOURCE 200809L
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cold_anon.h"

static void print_cap(const struct mr_cold_anon_capacity *c, int rc) {
    printf("{\"rc\":%d,\"valid\":%d,\"windows\":%zu,"
           "\"sufficient_windows\":%zu,\"all_windows_sufficient\":%d,"
           "\"candidate_allowed\":%d,\"confidence\":%d,"
           "\"confidence_name\":\"%s\",\"reason\":%d,\"reason_name\":\"%s\","
           "\"resident_anon\":%lld,\"active_anon_max\":%lld,"
           "\"inactive_latest\":%lld,\"inactive_min\":%lld,"
           "\"inactive_max\":%lld,\"swapcached\":%lld,"
           "\"cold_candidate\":%lld,\"cold_candidate_low\":%lld,"
           "\"cold_candidate_high\":%lld,\"unclassified_anon\":%lld,"
           "\"accounting_residual\":%lld,\"compression_cost\":%lld,"
           "\"cold_candidate_net\":%lld,\"theoretical_gross_ceiling\":%lld,"
           "\"theoretical_net_ceiling\":%lld,\"zram_ratio_orig_to_used\":%.4f,"
           "\"inactive_fraction_min\":%d,\"inactive_fraction_max\":%d,"
           "\"refault_max\":%lld,\"activate_max\":%lld,\"psi_max\":%lld}\n",
           rc, c->valid, c->windows, c->sufficient_windows,
           c->all_windows_sufficient, c->candidate_allowed,
           (int)c->confidence, mr_cold_confidence_name(c->confidence),
           (int)c->reason, mr_cold_reason_name(c->reason),
           (long long)c->resident_anon_bytes,
           (long long)c->active_anon_max_bytes,
           (long long)c->inactive_anon_latest_bytes,
           (long long)c->inactive_anon_min_bytes,
           (long long)c->inactive_anon_max_bytes,
           (long long)c->swapcached_bytes,
           (long long)c->cold_candidate_bytes,
           (long long)c->cold_candidate_low_bytes,
           (long long)c->cold_candidate_high_bytes,
           (long long)c->unclassified_anon_bytes,
           (long long)c->accounting_residual_bytes,
           (long long)c->compression_cost_bytes,
           (long long)c->cold_candidate_net_bytes,
           (long long)c->theoretical_gross_ceiling_bytes,
           (long long)c->theoretical_net_ceiling_bytes,
           c->zram_ratio_orig_to_used,
           c->inactive_fraction_min_percent,
           c->inactive_fraction_max_percent,
           (long long)c->refault_pages_per_s_max,
           (long long)c->activate_pages_per_s_max,
           (long long)c->psi_some_avg10_centi_max);
}

static void set_ev(struct mr_cold_anon_evidence *e, int valid,
                   long long anon, long long inactive, long long active,
                   long long swapcached, int frac, int conf, int reason,
                   long long est, int allowed, long long refault,
                   long long activate, long long psi) {
    memset(e, 0, sizeof *e);
    e->valid = valid;
    e->window_ms = 1000;
    e->anon_bytes = anon;
    e->inactive_anon_bytes = inactive;
    e->active_anon_bytes = active;
    e->swapcached_bytes = swapcached;
    e->inactive_fraction_percent = frac;
    e->confidence = (enum mr_cold_confidence)conf;
    e->reason = (enum mr_cold_reason)reason;
    e->estimated_cold_bytes = est;
    e->candidate_allowed = allowed;
    e->refault_anon_pages_per_s = refault;
    e->activate_anon_pages_per_s = activate;
    e->psi_some_avg10_centi = psi;
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    if (!strcmp(argv[1], "sufficient")) {
        struct mr_cold_anon_evidence ev[2];
        set_ev(&ev[0], 1, 1000 * 1024 * 1024, 700 * 1024 * 1024,
               300 * 1024 * 1024, 64 * 1024 * 1024, 70, 3, 9,
               350 * 1024 * 1024, 1, 10, 5, 100);
        set_ev(&ev[1], 1, 1000 * 1024 * 1024, 720 * 1024 * 1024,
               280 * 1024 * 1024, 64 * 1024 * 1024, 72, 3, 9,
               360 * 1024 * 1024, 1, 12, 6, 110);
        struct mr_cold_anon_capacity c;
        int rc = mr_cold_anon_capacity_evaluate(ev, 2, NULL, 3.5, &c);
        print_cap(&c, rc);
        return 0;
    }
    if (!strcmp(argv[1], "mixed")) {
        struct mr_cold_anon_evidence ev[2];
        set_ev(&ev[0], 1, 1000 * 1024 * 1024, 700 * 1024 * 1024,
               300 * 1024 * 1024, 64 * 1024 * 1024, 70, 3, 9,
               350 * 1024 * 1024, 1, 10, 5, 100);
        set_ev(&ev[1], 1, 1000 * 1024 * 1024, 300 * 1024 * 1024,
               700 * 1024 * 1024, 64 * 1024 * 1024, 30, 1, 4,
               0, 0, 10, 5, 100);
        struct mr_cold_anon_capacity c;
        int rc = mr_cold_anon_capacity_evaluate(ev, 2, NULL, 3.5, &c);
        print_cap(&c, rc);
        return 0;
    }
    if (!strcmp(argv[1], "invalid")) {
        struct mr_cold_anon_evidence ev[2];
        set_ev(&ev[0], 1, 1000 * 1024 * 1024, 700 * 1024 * 1024,
               300 * 1024 * 1024, 64 * 1024 * 1024, 70, 3, 9,
               350 * 1024 * 1024, 1, 10, 5, 100);
        set_ev(&ev[1], 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, -1);
        struct mr_cold_anon_capacity c;
        int rc = mr_cold_anon_capacity_evaluate(ev, 2, NULL, 3.5, &c);
        print_cap(&c, rc);
        return 0;
    }
    if (!strcmp(argv[1], "lowratio")) {
        struct mr_cold_anon_evidence ev[1];
        set_ev(&ev[0], 1, 1000 * 1024 * 1024, 700 * 1024 * 1024,
               300 * 1024 * 1024, 64 * 1024 * 1024, 70, 3, 9,
               350 * 1024 * 1024, 1, 10, 5, 100);
        struct mr_cold_anon_capacity c;
        int rc = mr_cold_anon_capacity_evaluate(ev, 1, NULL, 1.0, &c);
        print_cap(&c, rc);
        return 0;
    }
    return 9;
}
'''


class ColdCapacityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_build = tempfile.mkdtemp(prefix="r14-cold-build-")
        csrc = os.path.join(cls.tmp_build, "harness.c")
        with open(csrc, "w") as f:
            f.write(HARNESS)
        cls.bin = os.path.join(cls.tmp_build, "r14-cold-test")
        cmd = ["cc", "-std=c11", "-Wall", "-Wextra", "-g", "-O1",
               "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
               "-I", NATIVE, "-o", cls.bin, csrc,
               os.path.join(NATIVE, "cold_anon.c")]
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

    def test_all_sufficient_windows_conservative_min(self):
        r = self.run_bin("sufficient")
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["valid"], 1)
        self.assertEqual(r["windows"], 2)
        self.assertEqual(r["sufficient_windows"], 2)
        self.assertEqual(r["all_windows_sufficient"], 1)
        self.assertEqual(r["confidence_name"], "sufficient")
        self.assertEqual(r["resident_anon"], 1000 * MIB)
        self.assertEqual(r["active_anon_max"], 300 * MIB)
        self.assertEqual(r["inactive_latest"], 720 * MIB)
        self.assertEqual(r["cold_candidate"], 350 * MIB)
        self.assertEqual(r["cold_candidate_low"], 350 * MIB)
        self.assertEqual(r["cold_candidate_high"], 360 * MIB)
        self.assertEqual(r["unclassified_anon"], 350 * MIB)
        self.assertEqual(r["swapcached"], 64 * MIB)
        self.assertEqual(r["compression_cost"], 100 * MIB)
        self.assertEqual(r["cold_candidate_net"], 250 * MIB)
        self.assertEqual(r["theoretical_gross_ceiling"], 720 * MIB)
        self.assertEqual(r["theoretical_net_ceiling"], 514 * MIB + 299593)
        self.assertAlmostEqual(r["zram_ratio_orig_to_used"], 3.5, places=3)
        self.assertEqual(r["candidate_allowed"], 1)

    def test_one_insufficient_window_zeroes_candidate(self):
        r = self.run_bin("mixed")
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["confidence_name"], "none")
        self.assertEqual(r["reason_name"], "low_inactive")
        self.assertEqual(r["cold_candidate"], 0)
        self.assertEqual(r["cold_candidate_net"], 0)
        self.assertEqual(r["candidate_allowed"], 0)
        self.assertEqual(r["active_anon_max"], 700 * MIB)
        self.assertEqual(r["resident_anon"], 1000 * MIB)
        self.assertEqual(r["unclassified_anon"], 300 * MIB)
        self.assertEqual(r["theoretical_gross_ceiling"], 300 * MIB)

    def test_invalid_window_fails_closed(self):
        r = self.run_bin("invalid")
        self.assertEqual(r["rc"], -1)
        self.assertEqual(r["valid"], 0)
        self.assertEqual(r["confidence_name"], "unknown")
        self.assertEqual(r["reason_name"], "missing_telemetry")
        self.assertEqual(r["cold_candidate"], 0)

    def test_ratio_one_has_no_net_physical_saving(self):
        r = self.run_bin("lowratio")
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["cold_candidate"], 350 * MIB)
        self.assertEqual(r["compression_cost"], 350 * MIB)
        self.assertEqual(r["cold_candidate_net"], 0)
        self.assertEqual(r["theoretical_net_ceiling"], 0)

    def test_script_plan_is_read_only(self):
        r = subprocess.run(
            [sys.executable, os.path.join(SCRIPTS, "r14_cold_capacity.py"),
             "--plan", "--windows", "2", "--window-ms", "200"],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        p = json.loads(r.stdout)
        self.assertTrue(p["read_only"])
        self.assertEqual(p["windows"], 2)
        self.assertEqual(p["window_ms"], 200)
        self.assertIn("no sample taken", p["note"])


if __name__ == "__main__":
    unittest.main()
