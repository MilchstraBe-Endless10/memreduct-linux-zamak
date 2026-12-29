"""R12: per-scope anonymous reclaim to ZRAM/swap (memory.reclaim swappiness>0).

The executor and the scheduler integration are compiled with ASan + UBSan and
driven against FAKE cgroup / proc / sys trees in a TemporaryDirectory. Nothing
here touches the real cgroup tree, /proc, /sys or any privileged helper.

Covered:
- defaults: anon mechanism is default-off in the scheduler; swappiness 200;
  the file-first engine is untouched (its own tests stay green);
- the write string is always "<bytes> swappiness=<N>" with N in 1..200;
  swappiness=0 and out-of-range values are refused before any write;
- refusals: no inactive anon, unreadable ZRAM, low compression ratio, ZRAM
  full / no limit, PSI ceiling, missing measurement while a guard is armed;
- sticky stops: EAGAIN, short write, write error, PSI rise, refault growth,
  ZRAM cost growth, extra swap-out rate;
- honest accounting: requested/accepted are separate from scope anon drop,
  ZRAM growth and the net physical estimate;
- scheduler: anon is only selected when anon_enabled is set, the estimate is
  inactive_anon, file-first wins when its estimate is larger, and an anon
  guard refusal maps to MR_SCHED_STOP_ANON_GUARD with anon_stop preserved.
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
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "anon_reclaim.h"
#include "scheduler.h"

static const char *g_behaviour = "accept";
static const char *g_mutate_path = NULL;
static const char *g_mutate_content = NULL;
static int g_calls = 0;
static char g_last[128];
static char g_first[128];
static const char *g_preflight = "zram";

static void preflight_hook(struct mr_anon_preflight *pf) {
    memset(pf, 0, sizeof *pf);
    pf->window_ms = 1000;
    pf->zram_healthy = 1;
    pf->psi_some_avg10_centi = 200;
    if (!strcmp(g_preflight, "zram")) {
        pf->zram_orig_delta_bytes = 1 * 1024 * 1024;
        pf->pswpout_delta_pages = 100;
    } else if (!strcmp(g_preflight, "disk")) {
        pf->disk_swap_used_delta_bytes = 1 * 1024 * 1024;
        pf->pswpout_delta_pages = 100;
    } else if (!strcmp(g_preflight, "mixed")) {
        pf->zram_orig_delta_bytes = 1 * 1024 * 1024;
        pf->disk_swap_used_delta_bytes = 1 * 1024 * 1024;
        pf->pswpout_delta_pages = 100;
    } else if (!strcmp(g_preflight, "highrate")) {
        pf->zram_orig_delta_bytes = 1 * 1024 * 1024;
        pf->pswpout_delta_pages = 100000;
    } else if (!strcmp(g_preflight, "zram_unhealthy")) {
        pf->zram_orig_delta_bytes = 1 * 1024 * 1024;
        pf->pswpout_delta_pages = 100;
        pf->zram_healthy = 0;
    }
}

static long hook(int fd, const char *text, unsigned long len) {
    (void)fd;
    if (g_calls == 0) snprintf(g_first, sizeof g_first, "%s", text);
    snprintf(g_last, sizeof g_last, "%s", text);
    g_calls++;
    if (g_mutate_path && g_calls == 1) {
        FILE *f = fopen(g_mutate_path, "w");
        if (f) { fputs(g_mutate_content, f); fclose(f); }
    }
    if (!strcmp(g_behaviour, "eagain")) { errno = EAGAIN; return -1; }
    if (!strcmp(g_behaviour, "eperm")) { errno = EPERM; return -1; }
    if (!strcmp(g_behaviour, "short")) return (long)len - 1;
    return (long)len;
}

static void print_anon(const struct mr_anon_result *r) {
    printf("{\"status\":%lld,\"stop\":%lld,\"stop_name\":\"%s\",\"status_name\":\"%s\","
           "\"requested\":%llu,\"accepted\":%llu,\"attempted\":%u,\"acc_batches\":%u,"
           "\"rej_batches\":%u,\"error_code\":%d,"
           "\"anon_before\":%lld,\"anon_after\":%lld,\"anon_drop\":%lld,"
           "\"file_before\":%lld,\"file_after\":%lld,\"file_drop\":%lld,"
           "\"inactive_anon_before\":%lld,\"inactive_anon_after\":%lld,"
           "\"zram_orig_before\":%lld,\"zram_orig_after\":%lld,"
           "\"zram_compr_before\":%lld,\"zram_compr_after\":%lld,"
           "\"zram_used_before\":%lld,\"zram_used_after\":%lld,"
           "\"zram_orig_delta\":%lld,\"zram_compr_delta\":%lld,\"zram_used_delta\":%lld,"
           "\"zram_swap_used_before\":%lld,\"zram_swap_used_after\":%lld,"
           "\"zram_swap_used_delta\":%lld,"
           "\"disk_swap_used_before\":%lld,\"disk_swap_used_after\":%lld,"
           "\"disk_swap_used_delta\":%lld,"
           "\"mem_before\":%lld,\"mem_after\":%lld,\"mem_delta\":%lld,"
           "\"psi_before\":%lld,\"psi_after\":%lld,\"psi_peak\":%lld,"
           "\"refault_delta\":%lld,\"swap_in\":%lld,\"swap_out\":%lld,\"swap_rate\":%lld,"
           "\"scope_local_net\":%lld,"
           "\"preflight_pswpout\":%lld,\"preflight_disk_delta\":%lld,"
           "\"preflight_zram_delta\":%lld,\"preflight_window_ms\":%lld,"
           "\"backend\":%d,\"backend_name\":\"%s\",\"risk\":%d,\"risk_name\":\"%s\","
           "\"zram_receiving\":%d,\"disk_swap_receiving\":%d,\"zram_only_observed\":%d,"
           "\"writes\":%d,\"first\":\"%s\",\"last\":\"%s\"}\n",
           (long long)r->status, (long long)r->stop,
           mr_anon_stop_name(r->stop), mr_anon_status_name(r->status),
           (unsigned long long)r->requested_bytes,
           (unsigned long long)r->accepted_bytes,
           (unsigned)r->batches_attempted, (unsigned)r->batches_accepted,
           (unsigned)r->batches_rejected, (int)r->error_code,
           (long long)r->scope_anon_before, (long long)r->scope_anon_after,
           (long long)r->scope_anon_drop_bytes,
           (long long)r->scope_file_before, (long long)r->scope_file_after,
           (long long)r->scope_file_drop_bytes,
           (long long)r->scope_inactive_anon_before,
           (long long)r->scope_inactive_anon_after,
           (long long)r->zram_orig_before, (long long)r->zram_orig_after,
           (long long)r->zram_compr_before, (long long)r->zram_compr_after,
           (long long)r->zram_used_before, (long long)r->zram_used_after,
           (long long)r->zram_orig_delta_bytes,
           (long long)r->zram_compr_delta_bytes,
           (long long)r->zram_used_delta_bytes,
           (long long)r->zram_swap_used_before,
           (long long)r->zram_swap_used_after,
           (long long)r->zram_swap_used_delta_bytes,
           (long long)r->disk_swap_used_before,
           (long long)r->disk_swap_used_after,
           (long long)r->disk_swap_used_delta_bytes,
           (long long)r->mem_available_before,
           (long long)r->mem_available_after,
           (long long)r->mem_available_delta_bytes,
           (long long)r->psi_before_centi, (long long)r->psi_after_centi,
           (long long)r->psi_peak_centi,
           (long long)r->refault_anon_delta_bytes,
           (long long)r->swap_in_pages, (long long)r->swap_out_pages,
           (long long)r->swap_out_pages_per_s,
           (long long)r->scope_local_net_observation_bytes,
           (long long)r->preflight_pswpout_pages_per_s,
           (long long)r->preflight_disk_swap_delta_bytes,
           (long long)r->preflight_zram_delta_bytes,
           (long long)r->preflight_window_ms,
           (int)r->backend_observed, mr_anon_backend_name(r->backend_observed),
           (int)r->backend_risk, mr_anon_risk_name(r->backend_risk),
           (int)r->zram_receiving, (int)r->disk_swap_receiving,
           (int)r->zram_only_observed,
           g_calls, g_first, g_last);
}

static void print_sched(const struct mr_sched_result *r) {
    printf("{\"status\":%lld,\"stop\":%lld,\"mech\":%lld,\"scope\":\"%s\","
           "\"requested\":%lld,\"accepted\":%lld,\"anon_stop\":%lld,"
           "\"mem_before\":%lld,\"mem_after\":%lld,\"mem_after_valid\":%u,"
           "\"psi_before\":%u,\"psi_after\":%u,\"psi_after_valid\":%u,"
           "\"stop_en\":\"%s\",\"stop_zh\":\"%s\"}\n",
           (long long)r->status, (long long)r->stop, (long long)r->mechanism,
           r->scope, (long long)r->requested_bytes,
           (long long)r->accepted_bytes, (long long)r->anon_stop,
           (long long)r->mem_available_before,
           (long long)r->mem_available_after,
           (unsigned)r->mem_available_after_valid,
           r->psi_before_centi, r->psi_after_centi,
           (unsigned)r->psi_after_valid,
           mr_sched_stop_text(r->stop, 0), mr_sched_stop_text(r->stop, 1));
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    if (!strcmp(argv[1], "defaults")) {
        struct mr_anon_config c;
        mr_anon_config_default(&c);
        printf("%llu %llu %u %d %u %u %u %llu %llu %u %llu %u %u\n",
               (unsigned long long)c.budget_bytes,
               (unsigned long long)c.batch_bytes, c.max_batches,
               (int)c.swappiness, c.psi_stop_centi, c.psi_rise_stop_centi,
               c.min_compression_ratio_centi,
               (unsigned long long)c.zram_room_reserve_bytes,
               (unsigned long long)c.refault_limit_bytes,
               c.swap_io_limit_pages_per_s,
               (unsigned long long)c.min_scope_anon_bytes,
               c.anon_fraction_percent, c.batch_pause_ms);
        return 0;
    }
    if (!strcmp(argv[1], "sched-defaults")) {
        struct mr_sched_config c;
        mr_sched_config_default(&c);
        printf("%d %d %u %llu %u %llu\n", (int)c.anon_enabled,
               (int)c.anon_swappiness, c.anon_min_compression_ratio_centi,
               (unsigned long long)c.anon_refault_limit_bytes,
               c.anon_swap_io_limit_pages_per_s,
               (unsigned long long)c.anon_min_scope_bytes);
        return 0;
    }
    if (!strcmp(argv[1], "sched-estimate")) {
        if (argc < 4) return 2;
        struct mr_sched_scope sc;
        if (mr_sched_read_scope(argv[2], &sc) != 0) return 6;
        struct mr_sched_config c;
        mr_sched_config_default(&c);
        c.anon_enabled = atoi(argv[3]);
        printf("%lld %lld\n",
               (long long)mr_sched_estimate_scope_anon(&sc, &c),
               (long long)sc.inactive_anon);
        return 0;
    }
    if (!strcmp(argv[1], "run")) {
        if (argc < 24) return 2;
        struct mr_anon_config c;
        mr_anon_config_default(&c);
        c.budget_bytes = strtoull(argv[3], NULL, 10);
        c.batch_bytes = strtoull(argv[4], NULL, 10);
        c.max_batches = (uint32_t)strtoul(argv[5], NULL, 10);
        c.swappiness = atoi(argv[6]);
        c.psi_stop_centi = (uint32_t)strtoul(argv[7], NULL, 10);
        c.psi_rise_stop_centi = (uint32_t)strtoul(argv[8], NULL, 10);
        c.min_compression_ratio_centi = (uint32_t)strtoul(argv[9], NULL, 10);
        c.refault_limit_bytes = strtoull(argv[10], NULL, 10);
        c.swap_io_limit_pages_per_s = (uint32_t)strtoul(argv[11], NULL, 10);
        c.min_scope_anon_bytes = strtoull(argv[12], NULL, 10);
        c.batch_pause_ms = (uint32_t)strtoul(argv[13], NULL, 10);
        c.zram_mm_stat_path = argv[14];
        c.zram_disksize_path = argv[15];
        c.meminfo_path = argv[16];
        c.psi_path = argv[17];
        c.vmstat_path = argv[18];
        g_behaviour = argv[19];
        if (strcmp(argv[20], "-") != 0) {
            g_mutate_path = argv[20];
            g_mutate_content = argc > 21 ? argv[21] : "";
        }
        c.swaps_path = argv[22];
        g_preflight = argv[23];
        mr_anon_set_write_hook(hook);
        mr_anon_set_preflight_hook(preflight_hook);
        int fd = open(argv[2], O_RDONLY | O_DIRECTORY | O_CLOEXEC);
        if (fd < 0) { perror("open scope"); return 1; }
        struct mr_anon_result r;
        int rc = mr_anon_reclaim_run(fd, &c, &r);
        close(fd);
        if (rc != 0) { printf("{\"rc\":%d}\n", rc); return 0; }
        print_anon(&r);
        return 0;
    }
    if (!strcmp(argv[1], "sched-round")) {
        if (argc < 17) return 2;
        struct mr_sched_config c;
        mr_sched_config_default(&c);
        c.sys_root = argv[2];
        c.proc_root = argv[3];
        c.anon_enabled = atoi(argv[8]);
        c.anon_swappiness = atoi(argv[9]);
        c.round_budget = strtoull(argv[10], NULL, 10);
        c.max_request = strtoull(argv[11], NULL, 10);
        c.psi_stop_centi = (uint32_t)strtoul(argv[12], NULL, 10);
        c.psi_rise_stop_centi = (uint32_t)strtoul(argv[13], NULL, 10);
        c.anon_swap_io_limit_pages_per_s = (uint32_t)strtoul(argv[14], NULL, 10);
        c.anon_refault_limit_bytes = strtoull(argv[15], NULL, 10);
        c.anon_min_scope_bytes = strtoull(argv[16], NULL, 10);
        c.cooldown_ms = 0;
        struct mr_sched_evidence ev;
        memset(&ev, 0, sizeof ev);
        ev.user_uid = strtoull(argv[4], NULL, 10);
        ev.now_ms = strtoull(argv[5], NULL, 10);
        ev.mem_available = strtoull(argv[6], NULL, 10);
        ev.psi_some_centi = (uint32_t)strtoul(argv[7], NULL, 10);
        g_preflight = "zram";
        mr_anon_set_preflight_hook(preflight_hook);
        struct mr_sched_state state;
        mr_sched_state_init(&state);
        struct mr_sched_result r;
        mr_sched_round_with_state(&c, &ev, &state, &r);
        print_sched(&r);
        return 0;
    }
    return 9;
}
'''


class AnonReclaimTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_build = tempfile.mkdtemp(prefix="r12-anon-build-")
        csrc = os.path.join(cls.tmp_build, "harness.c")
        with open(csrc, "w") as f:
            f.write(HARNESS)
        cls.bin = os.path.join(cls.tmp_build, "r12-anon-test")
        cmd = ["cc", "-std=c11", "-Wall", "-Wextra", "-g", "-O1",
               "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
               "-I", NATIVE, "-o", cls.bin, csrc,
               os.path.join(NATIVE, "anon_reclaim.c"),
               os.path.join(NATIVE, "scheduler.c"),
               os.path.join(NATIVE, "app_coop.c"),
               os.path.join(NATIVE, "balance_reclaim.c"),
               os.path.join(NATIVE, "balance_policy.c"),
               os.path.join(NATIVE, "balance_snapshot.c"),
               os.path.join(NATIVE, "balance_pulse.c"),
               os.path.join(NATIVE, "zram_status.c"), "-lpthread"]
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
        self.tmp = tempfile.mkdtemp(prefix="r12-anon-")
        self.scope = os.path.join(self.tmp, "scope")
        os.mkdir(self.scope)
        self.zram = os.path.join(self.tmp, "mm_stat")
        self.zram_io = os.path.join(self.tmp, "io_stat")
        self.disksize = os.path.join(self.tmp, "disksize")
        self.meminfo = os.path.join(self.tmp, "meminfo")
        self.psi = os.path.join(self.tmp, "psi")
        self.vmstat = os.path.join(self.tmp, "vmstat")
        self.swaps = os.path.join(self.tmp, "swaps")
        self.write_fixture()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_fixture(self, anon_mib=512, file_mib=0, inactive_anon_mib=256,
                      refault_pages=100, zram_orig=1 * GIB,
                      zram_compr=256 * MIB, zram_used=256 * MIB,
                      zram_limit=0, zram_max_used=4 * GIB,
                      disksize=16 * GIB, psi=2.00, mem_avail=4 * GIB,
                      pswpin=1000, pswpout=2000):
        with open(os.path.join(self.scope, "memory.stat"), "w") as f:
            f.write("anon %d\nfile %d\ninactive_anon %d\nactive_anon %d\n"
                    "workingset_refault_anon %d\npgmajfault 10\n" % (
                        anon_mib * MIB, file_mib * MIB,
                        inactive_anon_mib * MIB,
                        max(0, anon_mib - inactive_anon_mib) * MIB,
                        refault_pages))
        open(os.path.join(self.scope, "memory.reclaim"), "w").close()
        with open(os.path.join(self.scope, "memory.swap.current"), "w") as f:
            f.write("0\n")
        with open(self.zram, "w") as f:
            f.write("%d %d %d %d %d 0 0 0 0\n" % (
                zram_orig, zram_compr, zram_used, zram_limit, zram_max_used))
        with open(self.zram_io, "w") as f:
            f.write("0 0 0 12345\n")
        with open(self.disksize, "w") as f:
            f.write("%d\n" % disksize)
        with open(self.meminfo, "w") as f:
            f.write("MemTotal: 16777216 kB\nMemAvailable: %d kB\n" % (
                mem_avail // 1024))
        with open(self.psi, "w") as f:
            f.write("some avg10=%.2f avg60=1.00 avg300=0.50 total=0\n"
                    "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n" % psi)
        with open(self.vmstat, "w") as f:
            f.write("pswpin %d\npswpout %d\n" % (pswpin, pswpout))
        with open(self.swaps, "w") as f:
            f.write("Filename\tType\tSize\tUsed\tPriority\n"
                    "/dev/zram0\tpartition\t16189436\t1066920\t100\n"
                    "/swap/swapfile2\tfile\t33554428\t25797428\t0\n")

    def run_bin(self, *args):
        r = subprocess.run([self.bin, *map(str, args)],
                           capture_output=True, text=True, timeout=40,
                           env=self.env)
        if r.returncode != 0:
            self.fail(f"harness rc={r.returncode}: {r.stderr}")
        return r.stdout.strip()

    def run_anon(self, budget=128 * MIB, batch=32 * MIB, max_batches=8,
                 swappiness=200, psi_stop=1200, psi_rise=800, min_ratio=120,
                 refault_limit=32 * MIB, swap_limit=0,
                 min_scope=16 * MIB, pause=0, behaviour="accept",
                 mutate_path="-", mutate_content="", preflight="zram"):
        out = self.run_bin(
            "run", self.scope, budget, batch, max_batches, swappiness,
            psi_stop, psi_rise, min_ratio, refault_limit, swap_limit,
            min_scope, pause, self.zram, self.disksize, self.meminfo,
            self.psi, self.vmstat, behaviour, mutate_path, mutate_content,
            self.swaps, preflight)
        return json.loads(out)

    # -- defaults ---------------------------------------------------------
    def test_defaults_are_conservative(self):
        vals = self.run_bin("defaults").split()
        self.assertEqual(vals[0], str(256 * MIB))
        self.assertEqual(vals[1], str(32 * MIB))
        self.assertEqual(vals[3], "200")
        self.assertEqual(vals[4], "1200")
        self.assertEqual(vals[5], "800")
        self.assertEqual(vals[6], "120")
        self.assertEqual(vals[7], str(256 * MIB))
        self.assertEqual(vals[8], str(32 * MIB))
        self.assertEqual(vals[9], "20000")
        self.assertEqual(vals[10], str(16 * MIB))
        self.assertEqual(vals[11], "50")

    def test_scheduler_defaults_keep_anon_off(self):
        vals = self.run_bin("sched-defaults").split()
        self.assertEqual(vals[0], "0")
        self.assertEqual(vals[1], "200")

    # -- write format and refusals ---------------------------------------
    def test_accept_writes_swappiness_and_reports_honestly(self):
        r = self.run_anon()
        self.assertEqual(r["status"], 0)
        self.assertEqual(r["stop_name"], "budget_met")
        self.assertEqual(r["requested"], 128 * MIB)
        self.assertEqual(r["accepted"], 128 * MIB)
        self.assertEqual(r["acc_batches"], 4)
        self.assertEqual(r["writes"], 4)
        self.assertEqual(r["first"], "%d swappiness=200" % (32 * MIB))
        self.assertEqual(r["last"], "%d swappiness=200" % (32 * MIB))
        self.assertEqual(r["anon_before"], 512 * MIB)
        self.assertEqual(r["zram_orig_before"], 1 * GIB)
        self.assertEqual(r["psi_before"], 200)
        self.assertEqual(r["mem_before"], 4 * GIB)

    def test_swappiness_zero_is_refused_before_any_write(self):
        r = self.run_anon(swappiness=0)
        self.assertEqual(r["status"], 3)
        self.assertEqual(r["stop_name"], "bad_swappiness")
        self.assertEqual(r["writes"], 0)

    def test_swappiness_above_200_is_refused(self):
        r = self.run_anon(swappiness=201)
        self.assertEqual(r["status"], 3)
        self.assertEqual(r["stop_name"], "bad_swappiness")
        self.assertEqual(r["writes"], 0)

    def test_small_anon_is_refused(self):
        self.write_fixture(anon_mib=8, inactive_anon_mib=0)
        r = self.run_anon()
        self.assertEqual(r["status"], 3)
        self.assertEqual(r["stop_name"], "no_anon")
        self.assertEqual(r["writes"], 0)

    def test_unreadable_zram_is_refused(self):
        os.unlink(self.zram)
        r = self.run_anon()
        self.assertEqual(r["status"], 3)
        self.assertEqual(r["stop_name"], "zram_unreadable")
        self.assertEqual(r["writes"], 0)

    def test_low_compression_ratio_is_refused(self):
        self.write_fixture(zram_orig=1 * GIB, zram_compr=900 * MIB,
                           zram_used=900 * MIB)
        r = self.run_anon()
        self.assertEqual(r["status"], 3)
        self.assertEqual(r["stop_name"], "zram_ratio_low")
        self.assertEqual(r["writes"], 0)

    def test_zram_full_is_refused(self):
        self.write_fixture(zram_limit=512 * MIB, zram_used=300 * MIB)
        r = self.run_anon()
        self.assertEqual(r["status"], 3)
        self.assertEqual(r["stop_name"], "zram_full")
        self.assertEqual(r["writes"], 0)

    def test_psi_ceiling_is_refused(self):
        self.write_fixture(psi=15.00)
        r = self.run_anon()
        self.assertEqual(r["status"], 3)
        self.assertEqual(r["stop_name"], "psi_high")
        self.assertEqual(r["writes"], 0)

    def test_missing_psi_is_refused(self):
        os.unlink(self.psi)
        r = self.run_anon()
        self.assertEqual(r["status"], 3)
        self.assertEqual(r["stop_name"], "measurement_unavailable")
        self.assertEqual(r["writes"], 0)

    def test_missing_refault_while_armed_is_refused(self):
        with open(os.path.join(self.scope, "memory.stat"), "w") as f:
            f.write("anon %d\nfile 0\ninactive_anon %d\n" % (
                512 * MIB, 256 * MIB))
        r = self.run_anon()
        self.assertEqual(r["status"], 3)
        self.assertEqual(r["stop_name"], "measurement_unavailable")
        self.assertEqual(r["writes"], 0)

    # -- sticky stops -----------------------------------------------------
    def test_eagain_stops_stickily(self):
        r = self.run_anon(behaviour="eagain")
        self.assertEqual(r["status"], 3)
        self.assertEqual(r["stop_name"], "eagain")
        self.assertEqual(r["requested"], 32 * MIB)
        self.assertEqual(r["accepted"], 0)
        self.assertEqual(r["rej_batches"], 1)
        self.assertEqual(r["error_code"], 11)

    def test_short_write_stops(self):
        r = self.run_anon(behaviour="short")
        self.assertEqual(r["status"], 3)
        self.assertEqual(r["stop_name"], "short_write")
        self.assertEqual(r["accepted"], 0)
        self.assertEqual(r["error_code"], 5)

    def test_write_error_stops(self):
        r = self.run_anon(behaviour="eperm")
        self.assertEqual(r["status"], 3)
        self.assertEqual(r["stop_name"], "write_error")
        self.assertEqual(r["error_code"], 1)

    def test_psi_rise_after_batch_stops(self):
        r = self.run_anon(mutate_path=self.psi,
                          mutate_content="some avg10=11.00 avg60=1.00 "
                                         "avg300=0.50 total=0\n")
        self.assertEqual(r["status"], 1)
        self.assertEqual(r["stop_name"], "psi_rose")
        self.assertEqual(r["accepted"], 32 * MIB)
        self.assertEqual(r["acc_batches"], 1)

    def test_refault_growth_after_batch_stops(self):
        r = self.run_anon(
            mutate_path=os.path.join(self.scope, "memory.stat"),
            mutate_content="anon %d\nfile 0\ninactive_anon %d\n"
                           "workingset_refault_anon %d\n" % (
                               512 * MIB, 256 * MIB, 100 + 100000))
        self.assertEqual(r["status"], 1)
        self.assertEqual(r["stop_name"], "refault")
        self.assertEqual(r["accepted"], 32 * MIB)

    def test_zram_cost_growth_after_batch_stops(self):
        r = self.run_anon(
            mutate_path=self.zram,
            mutate_content="%d %d %d 0 %d 0 0 0 0\n" % (
                1 * GIB + 32 * MIB, 256 * MIB + 32 * MIB,
                256 * MIB + 32 * MIB, 4 * GIB))
        self.assertEqual(r["status"], 1)
        self.assertEqual(r["stop_name"], "zram_cost")
        self.assertEqual(r["accepted"], 32 * MIB)

    def test_extra_swap_out_rate_stops(self):
        r = self.run_anon(
            swap_limit=20000,
            mutate_path=self.vmstat,
            mutate_content="pswpin 1000\npswpout %d\n" % (2000 + 1000000))
        self.assertEqual(r["status"], 1)
        self.assertEqual(r["stop_name"], "swap_io")
        self.assertEqual(r["accepted"], 32 * MIB)

    # -- scheduler integration -------------------------------------------
    def make_sched_tree(self, inactive_file_mib=0, inactive_anon_mib=64,
                        psi=2.00):
        sys_root = os.path.join(self.tmp, "sys")
        proc_root = os.path.join(self.tmp, "proc")
        uid = os.geteuid()
        scope = os.path.join(
            sys_root, "fs/cgroup/user.slice/user-%d.slice/user@%d.service/"
            "app.slice/app-r12-test.scope" % (uid, uid))
        os.makedirs(scope, exist_ok=True)
        os.makedirs(os.path.join(sys_root, "block/zram0"), exist_ok=True)
        os.makedirs(os.path.join(proc_root, "pressure"), exist_ok=True)
        with open(os.path.join(scope, "memory.stat"), "w") as f:
            f.write("anon %d\nfile %d\ninactive_file %d\nactive_file 0\n"
                    "inactive_anon %d\nactive_anon %d\nslab_reclaimable 0\n"
                    "workingset_refault_anon 100\n" % (
                        128 * MIB, inactive_file_mib * MIB,
                        inactive_file_mib * MIB, inactive_anon_mib * MIB,
                        max(0, 128 - inactive_anon_mib) * MIB))
        open(os.path.join(scope, "memory.reclaim"), "w").close()
        with open(os.path.join(scope, "memory.swap.current"), "w") as f:
            f.write("0\n")
        with open(os.path.join(sys_root, "block/zram0/mm_stat"), "w") as f:
            f.write("%d %d %d 0 %d 0 0 0 0\n" % (
                1 * GIB, 256 * MIB, 256 * MIB, 4 * GIB))
        with open(os.path.join(sys_root, "block/zram0/io_stat"), "w") as f:
            f.write("0 0 0 12345\n")
        with open(os.path.join(sys_root, "block/zram0/disksize"), "w") as f:
            f.write("%d\n" % (16 * GIB))
        with open(os.path.join(proc_root, "meminfo"), "w") as f:
            f.write("MemTotal: 16777216 kB\nMemAvailable: %d kB\n" % (
                4 * GIB // 1024))
        with open(os.path.join(proc_root, "pressure/memory"), "w") as f:
            f.write("some avg10=%.2f avg60=1.00 avg300=0.50 total=0\n" % psi)
        with open(os.path.join(proc_root, "vmstat"), "w") as f:
            f.write("pswpin 1000\npswpout 2000\n")
        with open(os.path.join(proc_root, "swaps"), "w") as f:
            f.write("Filename\tType\tSize\tUsed\tPriority\n"
                    "/dev/zram0\tpartition\t16189436\t1066920\t100\n"
                    "/swap/swapfile2\tfile\t33554428\t25797428\t0\n")
        return sys_root, proc_root, scope

    def sched_round(self, sys_root, proc_root, anon_enabled=1,
                    swappiness=200, budget=64 * MIB, max_request=64 * MIB,
                    psi_stop=1200, psi_rise=800, swap_limit=0,
                    refault_limit=32 * MIB, min_scope=16 * MIB,
                    ev_psi=200):
        out = self.run_bin(
            "sched-round", sys_root, proc_root, os.geteuid(), 1000,
            4 * GIB, ev_psi, anon_enabled, swappiness, budget, max_request,
            psi_stop, psi_rise, swap_limit, refault_limit, min_scope)
        return json.loads(out)

    def test_sched_estimate_requires_explicit_enable(self):
        sys_root, proc_root, scope = self.make_sched_tree()
        off = self.run_bin("sched-estimate", scope, 0).split()
        on = self.run_bin("sched-estimate", scope, 1).split()
        self.assertEqual(off[0], "0")
        self.assertEqual(on[0], str(64 * MIB))
        self.assertEqual(on[1], str(64 * MIB))

    def test_sched_round_selects_anon_only_when_enabled(self):
        sys_root, proc_root, scope = self.make_sched_tree()
        off = self.sched_round(sys_root, proc_root, anon_enabled=0)
        self.assertEqual(off["mech"], 0)
        self.assertEqual(off["stop"], 2)  # NO_CANDIDATE
        self.assertEqual(off["accepted"], 0)
        on = self.sched_round(sys_root, proc_root, anon_enabled=1)
        self.assertEqual(on["mech"], 6)  # MR_SCHED_SCOPE_ANON
        self.assertEqual(on["status"], 0)
        self.assertEqual(on["stop"], 0)
        self.assertEqual(on["requested"], 64 * MIB)
        self.assertEqual(on["accepted"], 64 * MIB)
        self.assertEqual(on["anon_stop"], 17)  # budget_met

    def test_sched_file_first_wins_when_its_estimate_is_larger(self):
        sys_root, proc_root, scope = self.make_sched_tree(
            inactive_file_mib=128, inactive_anon_mib=64)
        r = self.sched_round(sys_root, proc_root, anon_enabled=1)
        self.assertEqual(r["mech"], 1)  # MR_SCHED_SCOPE_FILE_FIRST
        self.assertEqual(r["accepted"], 64 * MIB)

    def test_sched_anon_guard_refusal_is_reported(self):
        sys_root, proc_root, scope = self.make_sched_tree(psi=15.00)
        r = self.sched_round(sys_root, proc_root, anon_enabled=1, ev_psi=200)
        self.assertEqual(r["mech"], 6)
        self.assertEqual(r["status"], 2)
        self.assertEqual(r["stop"], 8)  # MR_SCHED_STOP_ANON_GUARD
        self.assertEqual(r["accepted"], 0)
        self.assertEqual(r["anon_stop"], 8)  # MR_ANON_STOP_PSI_HIGH
        self.assertIn("anonymous reclaim", r["stop_en"])
        self.assertIn("匿名页回收", r["stop_zh"])


if __name__ == "__main__":
    unittest.main()
