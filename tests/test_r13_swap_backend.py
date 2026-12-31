"""R13: read-only swap backend diagnosis module (native/swap_backend.c).

Compiled with ASan + UBSan and driven against FAKE proc/sys/cgroup trees.
One read-only check against the real /proc and /sys verifies the parser on
the target host; nothing here writes a swap/ZRAM setting or a cgroup file.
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
#include "swap_backend.h"

static void print_read(const struct mr_swap_backend *b, int rc) {
    printf("{\"rc\":%d,\"fail_closed\":%d,\"reason\":\"%s\",\"devices\":%zu,"
           "\"zram_swap_size\":%llu,\"zram_swap_used\":%llu,"
           "\"disk_swap_size\":%llu,\"disk_swap_used\":%llu,"
           "\"total_swap_size\":%llu,\"total_swap_used\":%llu,"
           "\"mem_total\":%llu,\"mem_available\":%llu,\"swap_total\":%llu,"
           "\"swap_free\":%llu,\"swap_cached\":%llu,\"anon_pages\":%llu,"
           "\"cached\":%llu,\"pswpin\":%llu,\"pswpout\":%llu,"
           "\"psi_some_avg10\":%lld,"
           "\"zram_present\":%d,\"zram_readable\":%d,\"zram_initstate\":%d,"
           "\"zram_disksize\":%llu,\"zram_orig\":%llu,\"zram_compr\":%llu,"
           "\"zram_used\":%llu,\"zram_limit\":%llu,\"zram_max_used\":%llu,"
           "\"zram_failed_reads\":%llu,\"zram_failed_writes\":%llu,"
           "\"zram_notify_free\":%llu,\"zram_rotational\":%d,"
           "\"zram_discard_max_bytes\":%llu,\"zram_comp_algorithm\":\"%s\","
           "\"zram_backing_dev\":\"%s\",\"zram_compressed_writeback\":%d,"
           "\"zram_logical_free\":%llu,\"zram_physical_used\":%llu,"
           "\"zram_physical_headroom\":%llu,\"zram_limit_unlimited\":%d,"
           "\"zram_ratio_compr\":%.4f,\"zram_ratio_used\":%.4f,"
           "\"disk_swap_free\":%llu,"
           "\"cg_readable\":%d,\"cg_swap_current\":%llu,\"cg_swap_max\":%llu,"
           "\"cg_swap_max_unlimited\":%d,\"cg_swap_events_high\":%llu,"
           "\"cg_swap_events_max\":%llu,\"cg_swap_events_fail\":%llu,"
           "\"cg_anon\":%llu,\"cg_inactive_anon\":%llu,"
           "\"cg_workingset_refault_anon\":%llu}\n",
           rc, b->fail_closed, b->reason, b->device_count,
           (unsigned long long)b->zram_swap_size_bytes,
           (unsigned long long)b->zram_swap_used_bytes,
           (unsigned long long)b->disk_swap_size_bytes,
           (unsigned long long)b->disk_swap_used_bytes,
           (unsigned long long)b->total_swap_size_bytes,
           (unsigned long long)b->total_swap_used_bytes,
           (unsigned long long)b->mem_total_bytes,
           (unsigned long long)b->mem_available_bytes,
           (unsigned long long)b->swap_total_bytes,
           (unsigned long long)b->swap_free_bytes,
           (unsigned long long)b->swap_cached_bytes,
           (unsigned long long)b->anon_pages_bytes,
           (unsigned long long)b->cached_bytes,
           (unsigned long long)b->pswpin_pages,
           (unsigned long long)b->pswpout_pages,
           (long long)b->psi_some_avg10_centi,
           b->zram.present, b->zram.readable, b->zram.initstate,
           (unsigned long long)b->zram.disksize_bytes,
           (unsigned long long)b->zram.orig_bytes,
           (unsigned long long)b->zram.compr_bytes,
           (unsigned long long)b->zram.used_bytes,
           (unsigned long long)b->zram.limit_bytes,
           (unsigned long long)b->zram.max_used_bytes,
           (unsigned long long)b->zram.failed_reads,
           (unsigned long long)b->zram.failed_writes,
           (unsigned long long)b->zram.notify_free,
           b->zram.rotational,
           (unsigned long long)b->zram.discard_max_bytes,
           b->zram.comp_algorithm, b->zram.backing_dev,
           b->zram.compressed_writeback,
           (unsigned long long)b->zram_logical_free_bytes,
           (unsigned long long)b->zram_physical_used_bytes,
           (unsigned long long)b->zram_physical_headroom_bytes,
           b->zram_limit_unlimited,
           b->zram_ratio_orig_to_compr, b->zram_ratio_orig_to_used,
           (unsigned long long)b->disk_swap_free_bytes,
           b->cgroup_readable,
           (unsigned long long)b->cg_swap_current_bytes,
           (unsigned long long)b->cg_swap_max_bytes,
           b->cg_swap_max_unlimited,
           (unsigned long long)b->cg_swap_events_high,
           (unsigned long long)b->cg_swap_events_max,
           (unsigned long long)b->cg_swap_events_fail,
           (unsigned long long)b->cg_anon_bytes,
           (unsigned long long)b->cg_inactive_anon_bytes,
           (unsigned long long)b->cg_workingset_refault_anon);
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    if (!strcmp(argv[1], "read")) {
        if (argc < 5) return 2;
        struct mr_swap_backend b;
        int rc = mr_swap_backend_read(&b, argv[2], argv[3],
                                      argv[4][0] ? argv[4] : NULL);
        print_read(&b, rc);
        return 0;
    }
    if (!strcmp(argv[1], "assess")) {
        if (argc < 7) return 2;
        struct mr_swap_backend b, a;
        const char *cg0 = argc > 7 ? argv[7] : NULL;
        const char *cg1 = argc > 8 ? argv[8] : cg0;
        mr_swap_backend_read(&b, argv[2], argv[3], cg0);
        mr_swap_backend_read(&a, argv[4], argv[5], cg1);
        b.t_ms = 1000;
        a.t_ms = 1000 + atoll(argv[6]);
        struct mr_swap_backend_config cfg;
        mr_swap_backend_config_default(&cfg);
        struct mr_swap_backend_assessment as;
        int rc = mr_swap_backend_assess(&b, &a, &cfg, &as);
        printf("{\"rc\":%d,\"valid\":%d,\"fail_closed\":%d,\"reason\":\"%s\","
               "\"window_ms\":%lld,\"pswpout_per_s\":%lld,\"pswpin_per_s\":%lld,"
               "\"zram_orig_delta\":%lld,\"zram_used_delta\":%lld,"
               "\"disk_swap_delta\":%lld,\"mem_available_delta\":%lld,"
               "\"psi_some_avg10\":%lld,\"zram_receiving\":%d,"
               "\"disk_swap_receiving\":%d,\"backend\":%d,\"backend_name\":\"%s\","
               "\"risk\":%d,\"risk_name\":\"%s\",\"zram_healthy\":%d,"
               "\"zram_only_observed\":%d,\"cgroup_observed\":%d,"
               "\"cg_swap_current_delta\":%lld,\"zram_logical_free\":%lld,"
               "\"zram_physical_used\":%lld,\"zram_ratio_compr\":%.4f,"
               "\"zram_marginal_ratio_orig_to_used\":%.4f,"
               "\"zram_marginal_ratio_orig_to_compr\":%.4f}\n",
               rc, as.valid, as.fail_closed, as.reason, (long long)as.window_ms,
               (long long)as.pswpout_pages_per_s,
               (long long)as.pswpin_pages_per_s,
               (long long)as.zram_orig_delta_bytes,
               (long long)as.zram_used_delta_bytes,
               (long long)as.disk_swap_used_delta_bytes,
               (long long)as.mem_available_delta_bytes,
               (long long)as.psi_some_avg10_centi,
               as.zram_receiving, as.disk_swap_receiving,
               (int)as.backend_observed,
               mr_swap_backend_name(as.backend_observed),
               (int)as.risk, mr_swap_risk_name(as.risk), as.zram_healthy,
               as.zram_only_observed, as.cgroup_observed,
               (long long)as.cg_swap_current_delta_bytes,
               (long long)as.zram_logical_free_bytes,
               (long long)as.zram_physical_used_bytes,
               as.zram_ratio_orig_to_compr,
               as.zram_marginal_ratio_orig_to_used,
               as.zram_marginal_ratio_orig_to_compr);
        return 0;
    }
    return 9;
}
'''


class SwapBackendTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_build = tempfile.mkdtemp(prefix="r13-swap-build-")
        csrc = os.path.join(cls.tmp_build, "harness.c")
        with open(csrc, "w") as f:
            f.write(HARNESS)
        cls.bin = os.path.join(cls.tmp_build, "r13-swap-test")
        cmd = ["cc", "-std=c11", "-Wall", "-Wextra", "-g", "-O1",
               "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
               "-I", NATIVE, "-o", cls.bin, csrc,
               os.path.join(NATIVE, "swap_backend.c")]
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
        self.tmp = tempfile.mkdtemp(prefix="r13-swap-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_tree(self, name, zram_orig=1 * GIB, zram_compr=256 * MIB,
                  zram_used=256 * MIB, zram_limit=0, zram_max_used=4 * GIB,
                  disksize=16 * GIB, failed_reads=0, failed_writes=0,
                  initstate=1, comp_algorithm="[zstd] lzo",
                  backing_dev="none", compressed_writeback=0,
                  zram_swap_used=1066920, disk_swap_used=25797428,
                  pswpin=1000, pswpout=2000, psi=2.00, mem_avail=4 * GIB,
                  mem_total=16 * GIB, swap_total=64 * GIB,
                  swap_free=36 * GIB, swap_cached=4 * GIB,
                  anon_pages=6 * GIB, cached=2 * GIB,
                  with_cgroup=True, cg_swap_current=18 * GIB,
                  cg_swap_max="max", cg_events=(0, 100, 200),
                  cg_anon=3 * GIB, cg_inactive_anon=1 * GIB,
                  cg_refault=1000, rotational=0,
                  discard_max_bytes=2199023255040):
        root = os.path.join(self.tmp, name)
        proc = os.path.join(root, "proc")
        sysr = os.path.join(root, "sys")
        cg = os.path.join(root, "cg")
        os.makedirs(os.path.join(proc, "pressure"), exist_ok=True)
        os.makedirs(os.path.join(sysr, "block/zram0/queue"), exist_ok=True)
        os.makedirs(cg, exist_ok=True)
        with open(os.path.join(proc, "swaps"), "w") as f:
            f.write("Filename\tType\tSize\tUsed\tPriority\n"
                    "/dev/zram0\tpartition\t16189436\t%d\t100\n"
                    "/swap/swapfile2\tfile\t33554428\t%d\t0\n" % (
                        zram_swap_used, disk_swap_used))
        with open(os.path.join(proc, "meminfo"), "w") as f:
            f.write("MemTotal: %d kB\nMemAvailable: %d kB\n"
                    "SwapTotal: %d kB\nSwapFree: %d kB\nSwapCached: %d kB\n"
                    "AnonPages: %d kB\nCached: %d kB\nShmem: 1024 kB\n"
                    "SReclaimable: 1024 kB\nSUnreclaim: 1024 kB\n"
                    "PageTables: 1024 kB\n" % (
                        mem_total // 1024, mem_avail // 1024,
                        swap_total // 1024, swap_free // 1024,
                        swap_cached // 1024, anon_pages // 1024,
                        cached // 1024))
        with open(os.path.join(proc, "vmstat"), "w") as f:
            f.write("pswpin %d\npswpout %d\npgmajfault 10\n"
                    "workingset_refault_anon 100\nworkingset_refault_file 200\n"
                    "workingset_activate_anon 50\nworkingset_restore_anon 40\n"
                    "pgsteal_anon 300\npgscan_anon 400\n" % (pswpin, pswpout))
        with open(os.path.join(proc, "pressure/memory"), "w") as f:
            f.write("some avg10=%.2f avg60=1.00 avg300=0.50 total=0\n"
                    "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n" % psi)
        with open(os.path.join(sysr, "block/zram0/disksize"), "w") as f:
            f.write("%d\n" % disksize)
        with open(os.path.join(sysr, "block/zram0/mm_stat"), "w") as f:
            f.write("%d %d %d %d %d 0 0 0 0\n" % (
                zram_orig, zram_compr, zram_used, zram_limit, zram_max_used))
        with open(os.path.join(sysr, "block/zram0/io_stat"), "w") as f:
            f.write("%d %d 0 12345\n" % (failed_reads, failed_writes))
        with open(os.path.join(sysr, "block/zram0/bd_stat"), "w") as f:
            f.write("0 0 0\n")
        with open(os.path.join(sysr, "block/zram0/comp_algorithm"), "w") as f:
            f.write(comp_algorithm + "\n")
        with open(os.path.join(sysr, "block/zram0/backing_dev"), "w") as f:
            f.write(backing_dev + "\n")
        with open(os.path.join(sysr, "block/zram0/compressed_writeback"), "w") as f:
            f.write("%d\n" % compressed_writeback)
        with open(os.path.join(sysr, "block/zram0/initstate"), "w") as f:
            f.write("%d\n" % initstate)
        with open(os.path.join(sysr, "block/zram0/queue/rotational"),
                  "w") as f:
            f.write("%d\n" % rotational)
        with open(os.path.join(sysr, "block/zram0/queue/discard_max_bytes"),
                  "w") as f:
            f.write("%d\n" % discard_max_bytes)
        if with_cgroup:
            with open(os.path.join(cg, "memory.swap.current"), "w") as f:
                f.write("%d\n" % cg_swap_current)
            with open(os.path.join(cg, "memory.swap.max"), "w") as f:
                f.write(str(cg_swap_max) + "\n")
            with open(os.path.join(cg, "memory.swap.events"), "w") as f:
                f.write("high %d\nmax %d\nfail %d\n" % cg_events)
            with open(os.path.join(cg, "memory.stat"), "w") as f:
                f.write("anon %d\ninactive_anon %d\nactive_anon %d\n"
                        "swapcached 0\nworkingset_refault_anon %d\n"
                        "workingset_activate_anon 0\n"
                        "workingset_restore_anon 0\npgscan 0\npgsteal 0\n" % (
                            cg_anon, cg_inactive_anon,
                            max(0, cg_anon - cg_inactive_anon), cg_refault))
        return proc, sysr, cg

    def run_bin(self, *args):
        r = subprocess.run([self.bin, *map(str, args)],
                           capture_output=True, text=True, timeout=30,
                           env=self.env)
        if r.returncode != 0:
            self.fail(f"harness rc={r.returncode}: {r.stderr}")
        return json.loads(r.stdout.strip())

    def test_parse_capacity_and_derived_fields(self):
        proc, sysr, cg = self.make_tree("a")
        r = self.run_bin("read", proc, sysr, cg)
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["fail_closed"], 0)
        self.assertEqual(r["devices"], 2)
        self.assertEqual(r["zram_swap_size"], 16189436 * 1024)
        self.assertEqual(r["zram_swap_used"], 1066920 * 1024)
        self.assertEqual(r["disk_swap_used"], 25797428 * 1024)
        self.assertEqual(r["zram_disksize"], 16 * GIB)
        self.assertEqual(r["zram_orig"], 1 * GIB)
        self.assertEqual(r["zram_compr"], 256 * MIB)
        self.assertEqual(r["zram_used"], 256 * MIB)
        self.assertEqual(r["zram_limit_unlimited"], 1)
        self.assertEqual(r["zram_logical_free"], 15 * GIB)
        self.assertEqual(r["zram_physical_used"], 256 * MIB)
        self.assertEqual(r["zram_comp_algorithm"], "zstd")
        self.assertEqual(r["zram_backing_dev"], "none")
        self.assertEqual(r["zram_rotational"], 0)
        self.assertEqual(r["zram_discard_max_bytes"], 2199023255040)
        self.assertAlmostEqual(r["zram_ratio_compr"], 4.0, places=3)
        self.assertAlmostEqual(r["zram_ratio_used"], 4.0, places=3)
        self.assertEqual(r["cg_readable"], 1)
        self.assertEqual(r["cg_swap_current"], 18 * GIB)
        self.assertEqual(r["cg_swap_max_unlimited"], 1)
        self.assertEqual(r["cg_swap_events_max"], 100)
        self.assertEqual(r["cg_swap_events_fail"], 200)
        self.assertEqual(r["cg_anon"], 3 * GIB)
        self.assertEqual(r["cg_inactive_anon"], 1 * GIB)

    def test_missing_swaps_fails_closed(self):
        proc, sysr, cg = self.make_tree("a")
        os.unlink(os.path.join(proc, "swaps"))
        r = self.run_bin("read", proc, sysr, cg)
        self.assertEqual(r["rc"], -1)
        self.assertEqual(r["fail_closed"], 1)
        self.assertEqual(r["reason"], "swaps_unreadable")

    def test_missing_meminfo_fails_closed(self):
        proc, sysr, cg = self.make_tree("a")
        os.unlink(os.path.join(proc, "meminfo"))
        r = self.run_bin("read", proc, sysr, cg)
        self.assertEqual(r["rc"], -1)
        self.assertEqual(r["reason"], "meminfo_unreadable")

    def test_missing_vmstat_fails_closed(self):
        proc, sysr, cg = self.make_tree("a")
        os.unlink(os.path.join(proc, "vmstat"))
        r = self.run_bin("read", proc, sysr, cg)
        self.assertEqual(r["rc"], -1)
        self.assertEqual(r["reason"], "vmstat_unreadable")

    def test_missing_psi_fails_closed(self):
        proc, sysr, cg = self.make_tree("a")
        os.unlink(os.path.join(proc, "pressure/memory"))
        r = self.run_bin("read", proc, sysr, cg)
        self.assertEqual(r["rc"], -1)
        self.assertEqual(r["reason"], "psi_unreadable")

    def test_missing_zram_fails_closed(self):
        proc, sysr, cg = self.make_tree("a")
        os.unlink(os.path.join(sysr, "block/zram0/mm_stat"))
        r = self.run_bin("read", proc, sysr, cg)
        self.assertEqual(r["rc"], -1)
        self.assertEqual(r["reason"], "zram_unreadable")

    def test_missing_cgroup_fails_closed_when_requested(self):
        proc, sysr, cg = self.make_tree("a")
        os.unlink(os.path.join(cg, "memory.swap.events"))
        r = self.run_bin("read", proc, sysr, cg)
        self.assertEqual(r["rc"], -1)
        self.assertEqual(r["reason"], "cgroup_unreadable")

    def test_assess_zram_backend_low_risk(self):
        p0, s0, _ = self.make_tree("b", zram_orig=1 * GIB,
                                   zram_used=256 * MIB, pswpout=2000)
        p1, s1, _ = self.make_tree("a", zram_orig=1 * GIB + 32 * MIB,
                                   zram_compr=256 * MIB + 8 * MIB,
                                   zram_used=256 * MIB + 8 * MIB,
                                   pswpout=2100)
        r = self.run_bin("assess", p0, s0, p1, s1, 1000)
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["backend_name"], "zram")
        self.assertEqual(r["risk_name"], "low")
        self.assertEqual(r["zram_only_observed"], 1)
        self.assertEqual(r["zram_orig_delta"], 32 * MIB)
        self.assertEqual(r["pswpout_per_s"], 100)
        self.assertAlmostEqual(r["zram_marginal_ratio_orig_to_used"], 4.0,
                               places=3)
        self.assertAlmostEqual(r["zram_marginal_ratio_orig_to_compr"], 4.0,
                               places=3)

    def test_assess_disk_backend_high_risk(self):
        p0, s0, _ = self.make_tree("b", zram_orig=1 * GIB,
                                   zram_used=256 * MIB, pswpout=2000,
                                   disk_swap_used=25797428)
        p1, s1, _ = self.make_tree("a", zram_orig=1 * GIB,
                                   zram_used=256 * MIB, pswpout=2100,
                                   disk_swap_used=25797428 + 4096)
        r = self.run_bin("assess", p0, s0, p1, s1, 1000)
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["backend_name"], "disk")
        self.assertEqual(r["risk_name"], "high")
        self.assertEqual(r["zram_only_observed"], 0)
        self.assertEqual(r["disk_swap_delta"], 4096 * 1024)

    def test_assess_mixed_backend_medium_risk(self):
        p0, s0, _ = self.make_tree("b", zram_orig=1 * GIB,
                                   zram_used=256 * MIB, pswpout=2000)
        p1, s1, _ = self.make_tree("a", zram_orig=1 * GIB + 16 * MIB,
                                   zram_used=256 * MIB + 4 * MIB,
                                   pswpout=2100, disk_swap_used=25797428 + 4096)
        r = self.run_bin("assess", p0, s0, p1, s1, 1000)
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["backend_name"], "mixed")
        self.assertEqual(r["risk_name"], "medium")
        self.assertEqual(r["zram_only_observed"], 0)

    def test_assess_high_disk_swap_activity_is_high_risk(self):
        p0, s0, _ = self.make_tree("b", zram_orig=1 * GIB,
                                   zram_used=256 * MIB, pswpout=2000)
        p1, s1, _ = self.make_tree("a", zram_orig=1 * GIB + 16 * MIB,
                                   zram_used=256 * MIB + 4 * MIB,
                                   pswpout=2000 + 5000)
        r = self.run_bin("assess", p0, s0, p1, s1, 1000)
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["risk_name"], "high")
        self.assertEqual(r["reason"], "disk_swap_active")
        self.assertEqual(r["zram_only_observed"], 0)

    def test_assess_psi_high_is_high_risk(self):
        p0, s0, _ = self.make_tree("b", pswpout=2000, psi=2.00)
        p1, s1, _ = self.make_tree("a", zram_orig=1 * GIB + 16 * MIB,
                                   zram_used=256 * MIB + 4 * MIB,
                                   pswpout=2100, psi=15.00)
        r = self.run_bin("assess", p0, s0, p1, s1, 1000)
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["risk_name"], "high")
        self.assertEqual(r["reason"], "psi_high")

    def test_assess_zram_unhealthy_is_high_risk(self):
        p0, s0, _ = self.make_tree("b", pswpout=2000)
        p1, s1, _ = self.make_tree("a", zram_orig=1 * GIB + 16 * MIB,
                                   zram_used=256 * MIB + 4 * MIB,
                                   pswpout=2100, failed_writes=1)
        r = self.run_bin("assess", p0, s0, p1, s1, 1000)
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["risk_name"], "high")
        self.assertEqual(r["reason"], "zram_unhealthy")
        self.assertEqual(r["zram_only_observed"], 0)

    def test_assess_no_activity_is_unknown_and_fail_closed(self):
        p0, s0, _ = self.make_tree("b", pswpout=2000)
        p1, s1, _ = self.make_tree("a", pswpout=2000)
        r = self.run_bin("assess", p0, s0, p1, s1, 1000)
        self.assertEqual(r["rc"], -1)
        self.assertEqual(r["fail_closed"], 1)
        self.assertEqual(r["risk_name"], "unknown")
        self.assertEqual(r["reason"], "no_swap_activity_observed")

    def test_assess_counter_reset_fails_closed(self):
        p0, s0, _ = self.make_tree("b", pswpout=5000)
        p1, s1, _ = self.make_tree("a", pswpout=2000)
        r = self.run_bin("assess", p0, s0, p1, s1, 1000)
        self.assertEqual(r["rc"], -1)
        self.assertEqual(r["fail_closed"], 1)
        self.assertEqual(r["reason"], "counter_reset")

    def test_assess_invalid_window_fails_closed(self):
        p0, s0, _ = self.make_tree("b", pswpout=2000)
        p1, s1, _ = self.make_tree("a", zram_orig=1 * GIB + 16 * MIB,
                                   zram_used=256 * MIB + 4 * MIB,
                                   pswpout=2100)
        r = self.run_bin("assess", p0, s0, p1, s1, 0)
        self.assertEqual(r["rc"], -1)
        r2 = self.run_bin("assess", p0, s0, p1, s1, 50)
        self.assertEqual(r2["rc"], -1)
        self.assertEqual(r2["reason"], "invalid_window")

    def test_assess_reports_scope_swap_current_delta(self):
        p0, s0, cg0 = self.make_tree("b", pswpout=2000,
                                     cg_swap_current=18 * GIB)
        p1, s1, cg1 = self.make_tree("a", zram_orig=1 * GIB + 16 * MIB,
                                     zram_used=256 * MIB + 4 * MIB,
                                     pswpout=2100,
                                     cg_swap_current=18 * GIB + 32 * MIB)
        r = self.run_bin("assess", p0, s0, p1, s1, 1000, cg0, cg1)
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["cgroup_observed"], 1)
        self.assertEqual(r["cg_swap_current_delta"], 32 * MIB)
        self.assertEqual(r["zram_only_observed"], 1)

    def test_assess_occupancy_decrease_is_not_counter_reset(self):
        p0, s0, _ = self.make_tree("b", pswpout=2000, disk_swap_used=25797428)
        p1, s1, _ = self.make_tree("a", pswpout=2100, disk_swap_used=25790000)
        r = self.run_bin("assess", p0, s0, p1, s1, 1000)
        self.assertEqual(r["rc"], -1)
        self.assertEqual(r["fail_closed"], 1)
        self.assertEqual(r["reason"], "no_swap_activity_observed")
        self.assertEqual(r["disk_swap_delta"], (25790000 - 25797428) * 1024)

    def test_assess_zram_occupancy_decrease_with_disk_growth(self):
        p0, s0, _ = self.make_tree("b", zram_orig=1 * GIB,
                                   zram_used=256 * MIB, pswpout=2000)
        p1, s1, _ = self.make_tree("a", zram_orig=1 * GIB - 16 * MIB,
                                   zram_used=256 * MIB - 4 * MIB,
                                   pswpout=2100, disk_swap_used=25797428 + 4096)
        r = self.run_bin("assess", p0, s0, p1, s1, 1000)
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["backend_name"], "disk")
        self.assertEqual(r["risk_name"], "high")
        self.assertEqual(r["zram_orig_delta"], -16 * MIB)

    def test_diagnosis_script_read_only(self):
        import sys
        out = os.path.join(self.tmp, "diag.json")
        r = subprocess.run(
            [sys.executable,
             os.path.join(ROOT, "scripts", "r13_swap_diagnosis.py"),
             "--window-ms", "200", "--samples", "1", "--out", out],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(out) as f:
            d = json.load(f)
        self.assertTrue(d["meta"]["read_only"])
        self.assertEqual(d["meta"]["source"], "native/swap_backend.c")
        self.assertEqual(len(d["series"]), 1)
        self.assertIn("assessment", d)
        self.assertIn("interpretation", d)
        self.assertIn("devices", d["after"])
        self.assertGreaterEqual(d["after"]["device_count"], 1)

    def test_real_read_only_snapshot(self):
        cg = "/sys/fs/cgroup/user.slice/user-%d.slice/user@%d.service" % (
            os.geteuid(), os.geteuid())
        if not os.path.exists("/sys/block/zram0/mm_stat"):
            self.skipTest("no zram0 on this host")
        if not os.path.exists("/proc/swaps"):
            self.skipTest("no /proc/swaps on this host")
        if not os.path.exists("/proc/pressure/memory"):
            self.skipTest("no memory PSI on this host")
        if not os.path.isdir(cg):
            self.skipTest("no user cgroup on this host")
        r = self.run_bin("read", "/proc", "/sys", cg)
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["fail_closed"], 0)
        self.assertGreaterEqual(r["devices"], 1)
        self.assertEqual(r["zram_readable"], 1)
        self.assertGreater(r["zram_disksize"], 0)
        self.assertEqual(r["cg_readable"], 1)
        if r["zram_orig"] > 0:
            self.assertGreater(r["zram_ratio_compr"], 1.2)


if __name__ == "__main__":
    unittest.main()
