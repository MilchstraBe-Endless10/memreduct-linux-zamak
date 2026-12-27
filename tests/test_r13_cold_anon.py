"""R13: cold anonymous page evidence module (native/cold_anon.c).

ASan/UBSan C harness with synthetic cgroup memory.stat + PSI fixtures and a
read-only check against the real cgroup.  The module is an evidence grader,
not a per-page coldness oracle; these tests pin the conservative thresholds.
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
#include "cold_anon.h"

static void print_evidence(const struct mr_cold_anon_evidence *e, int rc) {
    printf("{\"rc\":%d,\"valid\":%d,\"window_ms\":%lld,\"anon\":%lld,"
           "\"inactive\":%lld,\"active\":%lld,\"swapcached\":%lld,"
           "\"refault_delta\":%lld,\"activate_delta\":%lld,"
           "\"restore_delta\":%lld,\"pgscan_delta\":%lld,"
           "\"pgsteal_delta\":%lld,\"refault_per_s\":%lld,"
           "\"activate_per_s\":%lld,\"pgsteal_per_s\":%lld,\"psi\":%lld,"
           "\"inactive_fraction\":%d,\"confidence\":%d,"
           "\"confidence_name\":\"%s\",\"reason\":%d,\"reason_name\":\"%s\","
           "\"observed_inactive\":%lld,\"estimated_cold\":%lld,"
           "\"candidate_allowed\":%d}\n",
           rc, e->valid, (long long)e->window_ms, (long long)e->anon_bytes,
           (long long)e->inactive_anon_bytes,
           (long long)e->active_anon_bytes,
           (long long)e->swapcached_bytes,
           (long long)e->refault_anon_delta_pages,
           (long long)e->activate_anon_delta_pages,
           (long long)e->restore_anon_delta_pages,
           (long long)e->pgscan_delta_pages,
           (long long)e->pgsteal_delta_pages,
           (long long)e->refault_anon_pages_per_s,
           (long long)e->activate_anon_pages_per_s,
           (long long)e->pgsteal_pages_per_s,
           (long long)e->psi_some_avg10_centi,
           e->inactive_fraction_percent, (int)e->confidence,
           mr_cold_confidence_name(e->confidence), (int)e->reason,
           mr_cold_reason_name(e->reason),
           (long long)e->observed_inactive_anon_bytes,
           (long long)e->estimated_cold_bytes, e->candidate_allowed);
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    if (!strcmp(argv[1], "read")) {
        if (argc < 4) return 2;
        struct mr_cold_anon_sample s;
        int rc = mr_cold_anon_read_sample(argv[2], argv[3], &s);
        printf("{\"rc\":%d,\"valid\":%d,\"t_ms\":%lld,\"anon\":%lld,"
               "\"inactive\":%lld,\"active\":%lld,\"swapcached\":%lld,"
               "\"refault\":%lld,\"activate\":%lld,\"restore\":%lld,"
               "\"pgscan\":%lld,\"pgsteal\":%lld,\"psi\":%lld}\n",
               rc, s.valid, (long long)s.t_ms, (long long)s.anon_bytes,
               (long long)s.inactive_anon_bytes,
               (long long)s.active_anon_bytes,
               (long long)s.swapcached_bytes,
               (long long)s.refault_anon_pages,
               (long long)s.activate_anon_pages,
               (long long)s.restore_anon_pages,
               (long long)s.pgscan_pages, (long long)s.pgsteal_pages,
               (long long)s.psi_some_avg10_centi);
        return 0;
    }
    if (!strcmp(argv[1], "eval")) {
        if (argc < 24) return 2;
        struct mr_cold_anon_sample b, a;
        memset(&b, 0, sizeof b);
        memset(&a, 0, sizeof a);
        b.valid = 1; a.valid = 1;
        b.t_ms = atoll(argv[2]);
        b.anon_bytes = atoll(argv[3]);
        b.inactive_anon_bytes = atoll(argv[4]);
        b.active_anon_bytes = atoll(argv[5]);
        b.swapcached_bytes = atoll(argv[6]);
        b.refault_anon_pages = atoll(argv[7]);
        b.activate_anon_pages = atoll(argv[8]);
        b.restore_anon_pages = atoll(argv[9]);
        b.pgscan_pages = atoll(argv[10]);
        b.pgsteal_pages = atoll(argv[11]);
        b.psi_some_avg10_centi = atoll(argv[12]);
        a.t_ms = atoll(argv[13]);
        a.anon_bytes = atoll(argv[14]);
        a.inactive_anon_bytes = atoll(argv[15]);
        a.active_anon_bytes = atoll(argv[16]);
        a.swapcached_bytes = atoll(argv[17]);
        a.refault_anon_pages = atoll(argv[18]);
        a.activate_anon_pages = atoll(argv[19]);
        a.restore_anon_pages = atoll(argv[20]);
        a.pgscan_pages = atoll(argv[21]);
        a.pgsteal_pages = atoll(argv[22]);
        a.psi_some_avg10_centi = atoll(argv[23]);
        if (argc > 24 && atoi(argv[24]) == 1) b.valid = 0;
        if (argc > 25 && atoi(argv[25]) == 1) a.valid = 0;
        struct mr_cold_anon_evidence e;
        int rc = mr_cold_anon_evaluate(&b, &a, NULL, &e);
        print_evidence(&e, rc);
        return 0;
    }
    if (!strcmp(argv[1], "sample")) {
        if (argc < 5) return 2;
        struct mr_cold_anon_evidence e;
        int rc = mr_cold_anon_sample(argv[2], argv[3],
                                     (uint32_t)atoi(argv[4]), NULL, &e);
        print_evidence(&e, rc);
        return 0;
    }
    return 9;
}
'''


class ColdAnonTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_build = tempfile.mkdtemp(prefix="r13-cold-build-")
        csrc = os.path.join(cls.tmp_build, "harness.c")
        with open(csrc, "w") as f:
            f.write(HARNESS)
        cls.bin = os.path.join(cls.tmp_build, "r13-cold-test")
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

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="r13-cold-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_bin(self, *args):
        r = subprocess.run([self.bin, *map(str, args)],
                           capture_output=True, text=True, timeout=30,
                           env=self.env)
        if r.returncode != 0:
            self.fail(f"harness rc={r.returncode}: {r.stderr}")
        return json.loads(r.stdout.strip())

    def make_cgroup(self, anon=1000 * MIB, inactive=700 * MIB,
                    active=300 * MIB, swapcached=64 * MIB,
                    refault=1000, activate=500, restore=400,
                    pgscan=10000, pgsteal=5000, psi=1.00,
                    omit=None):
        cg = os.path.join(self.tmp, "cg")
        os.makedirs(cg, exist_ok=True)
        lines = {
            "anon": anon,
            "inactive_anon": inactive,
            "active_anon": active,
            "swapcached": swapcached,
            "workingset_refault_anon": refault,
            "workingset_activate_anon": activate,
            "workingset_restore_anon": restore,
            "pgscan": pgscan,
            "pgsteal": pgsteal,
        }
        if omit:
            lines.pop(omit, None)
        with open(os.path.join(cg, "memory.stat"), "w") as f:
            for k, v in lines.items():
                f.write("%s %d\n" % (k, v))
        psi_path = os.path.join(self.tmp, "psi")
        with open(psi_path, "w") as f:
            f.write("some avg10=%.2f avg60=0.50 avg300=0.10 total=0\n"
                    "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n" % psi)
        return cg, psi_path

    def eval_args(self, b, a):
        keys = ["t", "anon", "inactive", "active", "swapcached", "refault",
                "activate", "restore", "pgscan", "pgsteal", "psi"]
        return [b[k] for k in keys] + [a[k] for k in keys]

    def base_pair(self, **over):
        b = dict(t=1000, anon=1000 * MIB, inactive=700 * MIB,
                 active=300 * MIB, swapcached=64 * MIB, refault=1000,
                 activate=500, restore=400, pgscan=10000, pgsteal=5000,
                 psi=100)
        a = dict(t=2000, anon=1000 * MIB, inactive=700 * MIB,
                 active=300 * MIB, swapcached=64 * MIB, refault=1010,
                 activate=505, restore=400, pgscan=10200, pgsteal=5100,
                 psi=100)
        for k, v in over.items():
            if k.startswith("b_"):
                b[k[2:]] = v
            elif k.startswith("a_"):
                a[k[2:]] = v
        return b, a

    def test_read_sample_parses_counters(self):
        cg, psi = self.make_cgroup()
        r = self.run_bin("read", cg, psi)
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["valid"], 1)
        self.assertEqual(r["anon"], 1000 * MIB)
        self.assertEqual(r["inactive"], 700 * MIB)
        self.assertEqual(r["active"], 300 * MIB)
        self.assertEqual(r["refault"], 1000)
        self.assertEqual(r["pgsteal"], 5000)
        self.assertEqual(r["psi"], 100)

    def test_read_missing_memory_stat_fails(self):
        cg, psi = self.make_cgroup()
        os.unlink(os.path.join(cg, "memory.stat"))
        r = self.run_bin("read", cg, psi)
        self.assertEqual(r["rc"], -1)
        self.assertEqual(r["valid"], 0)

    def test_read_missing_psi_fails(self):
        cg, psi = self.make_cgroup()
        os.unlink(psi)
        r = self.run_bin("read", cg, psi)
        self.assertEqual(r["rc"], -1)
        self.assertEqual(r["valid"], 0)

    def test_read_missing_required_key_fails(self):
        cg, psi = self.make_cgroup(omit="inactive_anon")
        r = self.run_bin("read", cg, psi)
        self.assertEqual(r["rc"], -1)
        self.assertEqual(r["valid"], 0)

    def test_sufficient_evidence_emits_conservative_estimate(self):
        b, a = self.base_pair()
        r = self.run_bin("eval", *self.eval_args(b, a))
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["valid"], 1)
        self.assertEqual(r["confidence_name"], "sufficient")
        self.assertEqual(r["reason_name"], "sufficient")
        self.assertEqual(r["inactive_fraction"], 70)
        self.assertEqual(r["refault_per_s"], 10)
        self.assertEqual(r["activate_per_s"], 5)
        self.assertEqual(r["observed_inactive"], 700 * MIB)
        self.assertEqual(r["estimated_cold"], 350 * MIB)
        self.assertEqual(r["candidate_allowed"], 1)

    def test_low_inactive_fraction_is_none(self):
        b, a = self.base_pair(a_inactive=300 * MIB, a_active=700 * MIB)
        r = self.run_bin("eval", *self.eval_args(b, a))
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["confidence_name"], "none")
        self.assertEqual(r["reason_name"], "low_inactive")
        self.assertEqual(r["estimated_cold"], 0)
        self.assertEqual(r["candidate_allowed"], 0)

    def test_mglru_zero_inactive_is_none(self):
        b, a = self.base_pair(a_inactive=0, a_active=1000 * MIB)
        r = self.run_bin("eval", *self.eval_args(b, a))
        self.assertEqual(r["confidence_name"], "none")
        self.assertEqual(r["reason_name"], "low_inactive")
        self.assertEqual(r["candidate_allowed"], 0)

    def test_high_refault_is_none(self):
        b, a = self.base_pair(a_refault=1000 + 100)
        r = self.run_bin("eval", *self.eval_args(b, a))
        self.assertEqual(r["confidence_name"], "none")
        self.assertEqual(r["reason_name"], "high_refault")
        self.assertEqual(r["estimated_cold"], 0)
        self.assertEqual(r["candidate_allowed"], 0)

    def test_high_activate_is_none(self):
        b, a = self.base_pair(a_activate=500 + 50)
        r = self.run_bin("eval", *self.eval_args(b, a))
        self.assertEqual(r["confidence_name"], "none")
        self.assertEqual(r["reason_name"], "high_activate")
        self.assertEqual(r["candidate_allowed"], 0)

    def test_high_psi_is_weak(self):
        b, a = self.base_pair(a_psi=600)
        r = self.run_bin("eval", *self.eval_args(b, a))
        self.assertEqual(r["confidence_name"], "weak")
        self.assertEqual(r["reason_name"], "high_psi")
        self.assertEqual(r["estimated_cold"], 0)
        self.assertEqual(r["candidate_allowed"], 0)

    def test_mid_inactive_fraction_is_weak(self):
        b, a = self.base_pair(a_inactive=500 * MIB, a_active=500 * MIB)
        r = self.run_bin("eval", *self.eval_args(b, a))
        self.assertEqual(r["confidence_name"], "weak")
        self.assertEqual(r["reason_name"], "insufficient_evidence")
        self.assertEqual(r["estimated_cold"], 0)
        self.assertEqual(r["candidate_allowed"], 0)

    def test_small_candidate_below_minimum_not_allowed(self):
        b, a = self.base_pair(a_anon=20 * MIB, a_inactive=14 * MIB,
                              a_active=6 * MIB)
        r = self.run_bin("eval", *self.eval_args(b, a))
        self.assertEqual(r["confidence_name"], "sufficient")
        self.assertEqual(r["estimated_cold"], 7 * MIB)
        self.assertEqual(r["candidate_allowed"], 0)

    def test_window_too_short_fails(self):
        b, a = self.base_pair(a_t=1500)
        r = self.run_bin("eval", *self.eval_args(b, a))
        self.assertEqual(r["rc"], -1)
        self.assertEqual(r["reason_name"], "window_too_short")
        self.assertEqual(r["candidate_allowed"], 0)

    def test_counter_reset_fails(self):
        b, a = self.base_pair(a_refault=900)
        r = self.run_bin("eval", *self.eval_args(b, a))
        self.assertEqual(r["rc"], -1)
        self.assertEqual(r["reason_name"], "counter_reset")
        self.assertEqual(r["candidate_allowed"], 0)

    def test_invalid_sample_fails_closed(self):
        b, a = self.base_pair()
        r = self.run_bin("eval", *self.eval_args(b, a), 1, 0)
        self.assertEqual(r["rc"], -1)
        self.assertEqual(r["confidence_name"], "unknown")
        self.assertEqual(r["reason_name"], "missing_telemetry")
        self.assertEqual(r["candidate_allowed"], 0)

    def test_sample_function_with_fake_tree(self):
        cg, psi = self.make_cgroup()
        r = self.run_bin("sample", cg, psi, 1000)
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["confidence_name"], "sufficient")
        self.assertEqual(r["candidate_allowed"], 1)

    def test_real_cgroup_read_only(self):
        cg = "/sys/fs/cgroup/user.slice/user-%d.slice/user@%d.service" % (
            os.geteuid(), os.geteuid())
        if not os.path.isdir(cg):
            self.skipTest("no user cgroup on this host")
        if not os.path.exists("/proc/pressure/memory"):
            self.skipTest("no memory PSI on this host")
        r = self.run_bin("read", cg, "/proc/pressure/memory")
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["valid"], 1)
        self.assertGreater(r["anon"], 0)
        self.assertGreaterEqual(r["inactive"], 0)
        self.assertGreaterEqual(r["psi"], 0)


if __name__ == "__main__":
    unittest.main()
