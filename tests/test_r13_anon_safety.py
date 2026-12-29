"""R13: anonymous reclaim executor safety corrections (native/anon_reclaim.c).

ASan/UBSan C harness against FAKE cgroup/proc/sys fixtures.  Nothing here
touches the real cgroup tree or writes a real memory.reclaim.

Covered:
- preflight evaluation: zram LOW, disk HIGH, mixed MEDIUM, high pswpout HIGH,
  PSI HIGH, unhealthy zram HIGH, no activity UNKNOWN, counter reset/invalid
  window fail closed;
- run refusals before any write: disk backend, high swap rate, unhealthy zram,
  unknown backend, PSI high, missing swaps/meminfo, symlinked memory.reclaim;
- MEDIUM risk halves the budget; observed backend/risk/zram_only_observed are
  reported separately from requested/accepted/scope deltas;
- per-batch disk backend stops stickily; per-batch mixed downgrades the claim;
  identity change (memory.reclaim replaced by a symlink) stops stickily;
- scope name/path validation and scheduler _ex2 rejection of bad names;
- scheduler round carries the new separate fields and default-off stays off.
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
static const char *g_mutate2_path = NULL;
static const char *g_mutate2_content = NULL;
static const char *g_scope_dir = NULL;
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
    } else if (!strcmp(g_preflight, "psi_high")) {
        pf->zram_orig_delta_bytes = 1 * 1024 * 1024;
        pf->pswpout_delta_pages = 100;
        pf->psi_some_avg10_centi = 1500;
    } else if (!strcmp(g_preflight, "none")) {
        pf->pswpout_delta_pages = 100;
    }
}

static long hook(int fd, const char *text, unsigned long len) {
    (void)fd;
    if (g_calls == 0) snprintf(g_first, sizeof g_first, "%s", text);
    snprintf(g_last, sizeof g_last, "%s", text);
    g_calls++;
    if (g_calls == 1 && g_scope_dir && !strcmp(g_behaviour, "accept")) {
        char sp[512];
        snprintf(sp, sizeof sp, "%s/memory.swap.current", g_scope_dir);
        FILE *sf = fopen(sp, "w");
        if (sf) { fputs("33554432\n", sf); fclose(sf); }
    }
    if (!strcmp(g_behaviour, "symlink_reclaim") && g_calls == 1 &&
        g_scope_dir) {
        char p[512], t[512];
        snprintf(p, sizeof p, "%s/memory.reclaim", g_scope_dir);
        snprintf(t, sizeof t, "%s/other", g_scope_dir);
        FILE *f = fopen(t, "w");
        if (f) { fputs("x", f); fclose(f); }
        unlink(p);
        symlink(t, p);
    } else if (g_mutate_path && g_calls == 1) {
        FILE *f = fopen(g_mutate_path, "w");
        if (f) { fputs(g_mutate_content, f); fclose(f); }
        if (g_mutate2_path) {
            FILE *f2 = fopen(g_mutate2_path, "w");
            if (f2) { fputs(g_mutate2_content, f2); fclose(f2); }
        }
    }
    if (!strcmp(g_behaviour, "eagain")) { errno = EAGAIN; return -1; }
    if (!strcmp(g_behaviour, "eperm")) { errno = EPERM; return -1; }
    if (!strcmp(g_behaviour, "short")) return (long)len - 1;
    return (long)len;
}

static void print_anon(const struct mr_anon_result *r) {
    printf("{\"status\":%lld,\"stop\":%lld,\"stop_name\":\"%s\","
           "\"status_name\":\"%s\",\"requested\":%llu,\"accepted\":%llu,"
           "\"attempted\":%u,\"acc_batches\":%u,\"rej_batches\":%u,"
           "\"error_code\":%d,\"anon_before\":%lld,\"anon_after\":%lld,"
           "\"anon_drop\":%lld,\"file_drop\":%lld,"
           "\"zram_orig_delta\":%lld,\"zram_compr_delta\":%lld,"
           "\"zram_used_delta\":%lld,\"zram_swap_used_delta\":%lld,"
           "\"disk_swap_used_delta\":%lld,\"scope_swap_delta\":%lld,"
           "\"scope_swap_observed\":%d,\"mem_delta\":%lld,"
           "\"psi_before\":%lld,\"psi_after\":%lld,\"psi_peak\":%lld,"
           "\"refault_delta\":%lld,\"swap_in\":%lld,\"swap_out\":%lld,"
           "\"swap_rate\":%lld,\"scope_local_net\":%lld,"
           "\"preflight_pswpout\":%lld,\"preflight_disk_delta\":%lld,"
           "\"preflight_zram_delta\":%lld,\"preflight_window_ms\":%lld,"
           "\"backend\":%d,\"backend_name\":\"%s\",\"risk\":%d,"
           "\"risk_name\":\"%s\",\"zram_receiving\":%d,"
           "\"disk_swap_receiving\":%d,\"zram_only_observed\":%d,"
           "\"writes\":%d,\"first\":\"%s\",\"last\":\"%s\"}\n",
           (long long)r->status, (long long)r->stop,
           mr_anon_stop_name(r->stop), mr_anon_status_name(r->status),
           (unsigned long long)r->requested_bytes,
           (unsigned long long)r->accepted_bytes,
           (unsigned)r->batches_attempted, (unsigned)r->batches_accepted,
           (unsigned)r->batches_rejected, (int)r->error_code,
           (long long)r->scope_anon_before, (long long)r->scope_anon_after,
           (long long)r->scope_anon_drop_bytes,
           (long long)r->scope_file_drop_bytes,
           (long long)r->zram_orig_delta_bytes,
           (long long)r->zram_compr_delta_bytes,
           (long long)r->zram_used_delta_bytes,
           (long long)r->zram_swap_used_delta_bytes,
           (long long)r->disk_swap_used_delta_bytes,
           (long long)r->scope_swap_current_delta_bytes,
           (int)r->scope_swap_observed,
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
           (int)r->zram_only_observed, g_calls, g_first, g_last);
}

static void print_sched(const struct mr_sched_result *r) {
    printf("{\"status\":%lld,\"stop\":%lld,\"mech\":%lld,\"scope\":\"%s\","
           "\"requested\":%lld,\"accepted\":%lld,\"anon_stop\":%lld,"
           "\"anon_backend\":%d,\"anon_backend_risk\":%d,"
           "\"anon_zram_only_observed\":%d,\"anon_scope_anon_drop\":%lld,"
           "\"anon_mem_delta\":%lld,\"anon_zram_used_delta\":%lld,"
           "\"anon_disk_swap_used_delta\":%lld,"
           "\"anon_scope_swap_delta\":%lld}\n",
           (long long)r->status, (long long)r->stop,
           (long long)r->mechanism, r->scope,
           (long long)r->requested_bytes, (long long)r->accepted_bytes,
           (long long)r->anon_stop, (int)r->anon_backend,
           (int)r->anon_backend_risk, (int)r->anon_zram_only_observed,
           (long long)r->anon_scope_anon_drop_bytes,
           (long long)r->anon_mem_available_delta_bytes,
           (long long)r->anon_zram_used_delta_bytes,
           (long long)r->anon_disk_swap_used_delta_bytes,
           (long long)r->anon_scope_swap_current_delta_bytes);
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    if (!strcmp(argv[1], "defaults")) {
        struct mr_anon_config c;
        mr_anon_config_default(&c);
        printf("{\"swappiness\":%d,\"disk_limit\":%u,\"preflight_window\":%u,"
               "\"medium_pct\":%u}\n", (int)c.swappiness,
               c.disk_swap_activity_limit_pages_per_s,
               c.preflight_window_ms, c.medium_risk_budget_percent);
        return 0;
    }
    if (!strcmp(argv[1], "sched-defaults")) {
        struct mr_sched_config c;
        mr_sched_config_default(&c);
        printf("{\"anon_enabled\":%d,\"disk_limit\":%u,"
               "\"preflight_window\":%u,\"medium_pct\":%u}\n",
               (int)c.anon_enabled,
               c.anon_disk_swap_activity_limit_pages_per_s,
               c.anon_preflight_window_ms,
               c.anon_medium_risk_budget_percent);
        return 0;
    }
    if (!strcmp(argv[1], "preflight")) {
        if (argc < 13) return 2;
        struct mr_anon_preflight pf;
        memset(&pf, 0, sizeof pf);
        pf.window_ms = atoll(argv[2]);
        pf.pswpout_delta_pages = atoll(argv[3]);
        pf.pswpin_delta_pages = atoll(argv[4]);
        pf.zram_orig_delta_bytes = atoll(argv[5]);
        pf.zram_used_delta_bytes = atoll(argv[6]);
        pf.zram_swap_used_delta_bytes = atoll(argv[7]);
        pf.disk_swap_used_delta_bytes = atoll(argv[8]);
        pf.psi_some_avg10_centi = atoll(argv[9]);
        pf.zram_healthy = atoi(argv[10]);
        struct mr_anon_config c;
        mr_anon_config_default(&c);
        if (atoll(argv[11]) > 0)
            c.disk_swap_activity_limit_pages_per_s = (uint32_t)atoll(argv[11]);
        if (atoll(argv[12]) > 0) c.psi_stop_centi = (uint32_t)atoll(argv[12]);
        int rc = mr_anon_preflight_evaluate(&pf, &c);
        printf("{\"rc\":%d,\"valid\":%d,\"window_ms\":%lld,"
               "\"pswpout_per_s\":%lld,\"backend\":%d,\"backend_name\":\"%s\","
               "\"risk\":%d,\"risk_name\":\"%s\",\"reason\":\"%s\"}\n",
               rc, pf.valid, (long long)pf.window_ms,
               (long long)pf.pswpout_pages_per_s, (int)pf.backend_observed,
               mr_anon_backend_name(pf.backend_observed), (int)pf.risk,
               mr_anon_risk_name(pf.risk), pf.reason);
        return 0;
    }
    if (!strcmp(argv[1], "name-valid")) {
        if (argc < 3) return 2;
        printf("%d\n", mr_anon_scope_name_valid(argv[2]));
        return 0;
    }
    if (!strcmp(argv[1], "path-valid")) {
        if (argc < 4) return 2;
        printf("%d\n", mr_anon_scope_path_valid(argv[2],
                                               strtoul(argv[3], NULL, 10)));
        return 0;
    }
    if (!strcmp(argv[1], "run")) {
        if (argc < 27) return 2;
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
        c.swaps_path = argv[19];
        g_behaviour = argv[20];
        g_scope_dir = argv[2];
        if (strcmp(argv[21], "-") != 0) {
            g_mutate_path = argv[21];
            g_mutate_content = argv[22];
        }
        g_preflight = argv[23];
        if (atoi(argv[24]) > 0)
            c.medium_risk_budget_percent = (uint32_t)atoi(argv[24]);
        if (strcmp(argv[25], "-") != 0) {
            g_mutate2_path = argv[25];
            g_mutate2_content = argv[26];
        }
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
    if (!strcmp(argv[1], "sched-ex2")) {
        if (argc < 8) return 2;
        struct mr_sched_config c;
        mr_sched_config_default(&c);
        c.sys_root = argv[2];
        c.proc_root = argv[3];
        c.anon_enabled = atoi(argv[5]);
        struct mr_sched_scope s;
        memset(&s, 0, sizeof s);
        snprintf(s.name, sizeof s.name, "%s", argv[4]);
        static char sched_scope_dir[512];
        snprintf(sched_scope_dir, sizeof sched_scope_dir,
                 "%s/fs/cgroup/user.slice/user-%d.slice/user@%d.service/"
                 "app.slice/%s", argv[2], (int)geteuid(), (int)geteuid(),
                 argv[4]);
        g_scope_dir = sched_scope_dir;
        g_preflight = argv[7];
        mr_anon_set_write_hook(hook);
        mr_anon_set_preflight_hook(preflight_hook);
        int64_t accepted = 0;
        struct mr_sched_anon_report rep;
        int64_t rc = mr_sched_execute_scope_anon_ex2(
            &s, &c, atoll(argv[6]), &accepted, &rep);
        printf("{\"rc\":%lld,\"accepted\":%lld,\"anon_stop\":%lld,"
               "\"backend\":%d,\"risk\":%d,\"zram_only\":%d,"
               "\"scope_anon_drop\":%lld,\"mem_delta\":%lld,"
               "\"zram_used_delta\":%lld,\"disk_swap_used_delta\":%lld,"
               "\"scope_swap_delta\":%lld}\n",
               (long long)rc, (long long)accepted, (long long)rep.anon_stop,
               rep.backend_observed, rep.backend_risk, rep.zram_only_observed,
               (long long)rep.scope_anon_drop_bytes,
               (long long)rep.mem_available_delta_bytes,
               (long long)rep.zram_used_delta_bytes,
               (long long)rep.disk_swap_used_delta_bytes,
               (long long)rep.scope_swap_current_delta_bytes);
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
        static char round_scope_dir[512];
        snprintf(round_scope_dir, sizeof round_scope_dir,
                 "%s/fs/cgroup/user.slice/user-%d.slice/user@%d.service/"
                 "app.slice/app-r13-test.scope", argv[2], (int)geteuid(),
                 (int)geteuid());
        g_scope_dir = round_scope_dir;
        g_preflight = "zram";
        mr_anon_set_write_hook(hook);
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


class AnonSafetyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_build = tempfile.mkdtemp(prefix="r13-safety-build-")
        csrc = os.path.join(cls.tmp_build, "harness.c")
        with open(csrc, "w") as f:
            f.write(HARNESS)
        cls.bin = os.path.join(cls.tmp_build, "r13-safety-test")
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
        self.tmp = tempfile.mkdtemp(prefix="r13-safety-")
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

    def write_fixture(self, anon_mib=512, inactive_anon_mib=256,
                      refault_pages=100, zram_orig=1 * GIB,
                      zram_compr=256 * MIB, zram_used=256 * MIB,
                      zram_limit=0, zram_max_used=4 * GIB,
                      disksize=16 * GIB, psi=2.00, mem_avail=4 * GIB,
                      pswpin=1000, pswpout=2000):
        with open(os.path.join(self.scope, "memory.stat"), "w") as f:
            f.write("anon %d\nfile 0\ninactive_anon %d\nactive_anon %d\n"
                    "workingset_refault_anon %d\npgmajfault 10\n" % (
                        anon_mib * MIB, inactive_anon_mib * MIB,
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
                 mutate_path="-", mutate_content="", preflight="zram",
                 medium_pct=0, mutate2_path="-", mutate2_content=""):
        out = self.run_bin(
            "run", self.scope, budget, batch, max_batches, swappiness,
            psi_stop, psi_rise, min_ratio, refault_limit, swap_limit,
            min_scope, pause, self.zram, self.disksize, self.meminfo,
            self.psi, self.vmstat, self.swaps, behaviour, mutate_path,
            mutate_content, preflight, medium_pct, mutate2_path,
            mutate2_content)
        return json.loads(out)

    def preflight(self, window=1000, pswpout=100, pswpin=0, zram_orig=0,
                  zram_used=0, zram_swap=0, disk=0, psi=200, healthy=1,
                  limit=0, psi_stop=0):
        out = self.run_bin("preflight", window, pswpout, pswpin, zram_orig,
                           zram_used, zram_swap, disk, psi, healthy, limit,
                           psi_stop)
        return json.loads(out)

    # -- defaults ---------------------------------------------------------
    def test_defaults_are_stricter_than_r12(self):
        r = json.loads(self.run_bin("defaults"))
        self.assertEqual(r["swappiness"], 200)
        self.assertEqual(r["disk_limit"], 2000)
        self.assertEqual(r["preflight_window"], 200)
        self.assertEqual(r["medium_pct"], 50)
        s = json.loads(self.run_bin("sched-defaults"))
        self.assertEqual(s["anon_enabled"], 0)
        self.assertEqual(s["disk_limit"], 2000)
        self.assertEqual(s["preflight_window"], 200)
        self.assertEqual(s["medium_pct"], 50)

    # -- pure preflight evaluation ---------------------------------------
    def test_preflight_zram_low(self):
        r = self.preflight(zram_orig=1 * MIB, pswpout=100)
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["backend_name"], "zram")
        self.assertEqual(r["risk_name"], "low")
        self.assertEqual(r["pswpout_per_s"], 100)

    def test_preflight_disk_high(self):
        r = self.preflight(disk=1 * MIB, pswpout=100)
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["backend_name"], "disk")
        self.assertEqual(r["risk_name"], "high")
        self.assertEqual(r["reason"], "disk_backend_observed")

    def test_preflight_mixed_medium(self):
        r = self.preflight(zram_orig=1 * MIB, disk=1 * MIB, pswpout=100)
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["backend_name"], "mixed")
        self.assertEqual(r["risk_name"], "medium")

    def test_preflight_high_rate_high(self):
        r = self.preflight(zram_orig=1 * MIB, pswpout=100000)
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["risk_name"], "high")
        self.assertEqual(r["reason"], "disk_swap_active")

    def test_preflight_psi_high(self):
        r = self.preflight(zram_orig=1 * MIB, pswpout=100, psi=1500)
        self.assertEqual(r["risk_name"], "high")
        self.assertEqual(r["reason"], "psi_high")

    def test_preflight_zram_unhealthy(self):
        r = self.preflight(zram_orig=1 * MIB, pswpout=100, healthy=0)
        self.assertEqual(r["risk_name"], "high")
        self.assertEqual(r["reason"], "zram_unhealthy")

    def test_preflight_no_activity_unknown(self):
        r = self.preflight(pswpout=100)
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["backend_name"], "none")
        self.assertEqual(r["risk_name"], "unknown")
        self.assertEqual(r["reason"], "no_swap_activity_observed")

    def test_preflight_negative_disk_delta_not_reset(self):
        r = self.preflight(zram_orig=1 * MIB, disk=-100000, pswpout=100)
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["backend_name"], "zram")
        self.assertEqual(r["risk_name"], "low")

    def test_preflight_negative_zram_delta_with_disk_growth(self):
        r = self.preflight(zram_orig=-1 * MIB, disk=1 * MIB, pswpout=100)
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["backend_name"], "disk")
        self.assertEqual(r["risk_name"], "high")

    def test_preflight_counter_reset_fails(self):
        r = self.preflight(zram_orig=1 * MIB, pswpout=-5)
        self.assertEqual(r["rc"], -1)
        self.assertEqual(r["reason"], "counter_reset")

    def test_preflight_invalid_window_fails(self):
        r = self.preflight(window=0, zram_orig=1 * MIB, pswpout=100)
        self.assertEqual(r["rc"], -1)
        self.assertEqual(r["reason"], "invalid_window")
        r2 = self.preflight(window=50, zram_orig=1 * MIB, pswpout=100)
        self.assertEqual(r2["rc"], -1)
        self.assertEqual(r2["reason"], "invalid_window")

    # -- run refusals before any write -----------------------------------
    def test_disk_backend_refused_before_write(self):
        r = self.run_anon(preflight="disk")
        self.assertEqual(r["status"], 3)
        self.assertEqual(r["stop_name"], "disk_swap_active")
        self.assertEqual(r["writes"], 0)
        self.assertEqual(r["backend_name"], "disk")
        self.assertEqual(r["risk_name"], "high")
        self.assertEqual(r["zram_only_observed"], 0)

    def test_high_swap_rate_refused_before_write(self):
        r = self.run_anon(preflight="highrate")
        self.assertEqual(r["status"], 3)
        self.assertEqual(r["stop_name"], "disk_swap_active")
        self.assertEqual(r["writes"], 0)

    def test_zram_unhealthy_refused_before_write(self):
        r = self.run_anon(preflight="zram_unhealthy")
        self.assertEqual(r["status"], 3)
        self.assertEqual(r["stop_name"], "zram_unhealthy")
        self.assertEqual(r["writes"], 0)

    def test_unknown_backend_refused_before_write(self):
        r = self.run_anon(preflight="none")
        self.assertEqual(r["status"], 3)
        self.assertEqual(r["stop_name"], "backend_unknown")
        self.assertEqual(r["writes"], 0)
        self.assertEqual(r["risk_name"], "unknown")

    def test_preflight_psi_high_refused(self):
        r = self.run_anon(preflight="psi_high")
        self.assertEqual(r["status"], 3)
        self.assertEqual(r["stop_name"], "psi_high")
        self.assertEqual(r["writes"], 0)

    def test_missing_swaps_refused(self):
        os.unlink(self.swaps)
        r = self.run_anon()
        self.assertEqual(r["status"], 3)
        self.assertEqual(r["stop_name"], "swap_measurement")
        self.assertEqual(r["writes"], 0)

    def test_missing_scope_swap_current_refused(self):
        os.unlink(os.path.join(self.scope, "memory.swap.current"))
        r = self.run_anon()
        self.assertEqual(r["status"], 3)
        self.assertEqual(r["stop_name"], "swap_measurement")
        self.assertEqual(r["writes"], 0)

    def test_symlinked_scope_swap_current_refused(self):
        p = os.path.join(self.scope, "memory.swap.current")
        os.unlink(p)
        other = os.path.join(self.scope, "other_swap")
        with open(other, "w") as f:
            f.write("0\n")
        os.symlink(other, p)
        r = self.run_anon()
        self.assertEqual(r["status"], 3)
        self.assertEqual(r["stop_name"], "swap_measurement")
        self.assertEqual(r["writes"], 0)

    def test_missing_meminfo_refused(self):
        os.unlink(self.meminfo)
        r = self.run_anon()
        self.assertEqual(r["status"], 3)
        self.assertEqual(r["stop_name"], "measurement_unavailable")
        self.assertEqual(r["writes"], 0)

    def test_historical_zram_failed_writes_are_reported_not_refused(self):
        # R18: historical failed_writes no longer mark a device permanently
        # unhealthy; a NEW failed write is caught by the per-batch delta
        # (test_per_batch_zram_failed_write_stops below).
        with open(self.zram_io, "w") as f:
            f.write("0 1 0 12345\n")
        r = self.run_anon()
        self.assertEqual(r["status"], 0)
        self.assertEqual(r["stop_name"], "budget_met")
        self.assertEqual(r["accepted"], 128 * MIB)
        self.assertEqual(r["acc_batches"], 4)
        self.assertEqual(r["writes"], 4)

    def test_per_batch_zram_failed_write_stops(self):
        r = self.run_anon(
            mutate_path=self.zram_io,
            mutate_content="0 1 0 12345\n")
        self.assertEqual(r["status"], 1)
        self.assertEqual(r["stop_name"], "zram_unhealthy")
        self.assertEqual(r["accepted"], 32 * MIB)
        self.assertEqual(r["acc_batches"], 1)

    def test_symlinked_memory_reclaim_refused(self):
        p = os.path.join(self.scope, "memory.reclaim")
        os.unlink(p)
        other = os.path.join(self.scope, "other")
        open(other, "w").close()
        os.symlink(other, p)
        r = self.run_anon()
        self.assertEqual(r["status"], 3)
        self.assertEqual(r["stop_name"], "no_scope")
        self.assertEqual(r["writes"], 0)

    # -- MEDIUM risk budget and separate accounting ----------------------
    def test_mixed_backend_halves_budget_and_no_zram_only(self):
        r = self.run_anon(preflight="mixed")
        self.assertEqual(r["status"], 0)
        self.assertEqual(r["stop_name"], "budget_met")
        self.assertEqual(r["requested"], 64 * MIB)
        self.assertEqual(r["accepted"], 64 * MIB)
        self.assertEqual(r["acc_batches"], 2)
        self.assertEqual(r["backend_name"], "mixed")
        self.assertEqual(r["risk_name"], "medium")
        self.assertEqual(r["zram_only_observed"], 0)

    def test_zram_low_reports_separate_fields_and_scope_local_net(self):
        r = self.run_anon(
            mutate_path=os.path.join(self.scope, "memory.stat"),
            mutate_content="anon %d\nfile 0\ninactive_anon %d\n"
                           "workingset_refault_anon 100\n" % (
                               480 * MIB, 224 * MIB))
        self.assertEqual(r["status"], 0)
        self.assertEqual(r["stop_name"], "budget_met")
        self.assertEqual(r["backend_name"], "zram")
        self.assertEqual(r["risk_name"], "low")
        self.assertEqual(r["zram_only_observed"], 1)
        self.assertEqual(r["scope_swap_delta"], 32 * MIB)
        self.assertEqual(r["scope_swap_observed"], 1)
        self.assertEqual(r["anon_drop"], 32 * MIB)
        self.assertEqual(r["zram_used_delta"], 0)
        self.assertEqual(r["disk_swap_used_delta"], 0)
        self.assertEqual(r["scope_local_net"], 32 * MIB)
        self.assertEqual(r["mem_delta"], 0)

    def test_global_zram_growth_without_scope_swap_is_not_observed(self):
        r = self.run_anon(behaviour="accept_no_scope_swap")
        self.assertEqual(r["status"], 0)
        self.assertEqual(r["backend_name"], "zram")
        self.assertEqual(r["risk_name"], "low")
        self.assertEqual(r["scope_swap_delta"], 0)
        self.assertEqual(r["scope_swap_observed"], 0)
        self.assertEqual(r["zram_only_observed"], 0)

    def test_per_batch_disk_backend_stops_stickily(self):
        r = self.run_anon(
            mutate_path=self.swaps,
            mutate_content="Filename\tType\tSize\tUsed\tPriority\n"
                           "/dev/zram0\tpartition\t16189436\t1066920\t100\n"
                           "/swap/swapfile2\tfile\t33554428\t25801524\t0\n")
        self.assertEqual(r["status"], 1)
        self.assertEqual(r["stop_name"], "disk_swap_active")
        self.assertEqual(r["accepted"], 32 * MIB)
        self.assertEqual(r["acc_batches"], 1)
        self.assertEqual(r["backend_name"], "mixed")
        self.assertEqual(r["risk_name"], "high")
        self.assertEqual(r["zram_only_observed"], 0)

    def test_per_batch_mixed_downgrades_claim(self):
        r = self.run_anon(
            mutate_path=self.swaps,
            mutate_content="Filename\tType\tSize\tUsed\tPriority\n"
                           "/dev/zram0\tpartition\t16189436\t1066920\t100\n"
                           "/swap/swapfile2\tfile\t33554428\t25801524\t0\n",
            mutate2_path=self.zram,
            mutate2_content="%d %d %d 0 %d 0 0 0 0\n" % (
                1 * GIB + 32 * MIB, 256 * MIB + 8 * MIB,
                256 * MIB + 8 * MIB, 4 * GIB))
        self.assertEqual(r["status"], 0)
        self.assertEqual(r["stop_name"], "budget_met")
        self.assertEqual(r["accepted"], 128 * MIB)
        self.assertEqual(r["backend_name"], "mixed")
        self.assertEqual(r["risk_name"], "medium")
        self.assertEqual(r["zram_only_observed"], 0)

    def test_per_batch_disk_occupancy_decrease_does_not_stop(self):
        r = self.run_anon(
            mutate_path=self.swaps,
            mutate_content="Filename\tType\tSize\tUsed\tPriority\n"
                           "/dev/zram0\tpartition\t16189436\t1066920\t100\n"
                           "/swap/swapfile2\tfile\t33554428\t25793332\t0\n")
        self.assertEqual(r["status"], 0)
        self.assertEqual(r["stop_name"], "budget_met")
        self.assertEqual(r["accepted"], 128 * MIB)
        self.assertEqual(r["backend_name"], "zram")
        self.assertEqual(r["risk_name"], "low")
        self.assertEqual(r["zram_only_observed"], 1)

    def test_per_batch_refault_anon_reset_stops_and_final_delta_unknown(self):
        r = self.run_anon(
            mutate_path=os.path.join(self.scope, "memory.stat"),
            mutate_content="anon %d\nfile 0\ninactive_anon %d\n"
                           "active_anon %d\nworkingset_refault_anon 50\n"
                           "pgmajfault 10\n" % (
                               512 * MIB, 256 * MIB, 256 * MIB))
        self.assertEqual(r["status"], 1)
        self.assertEqual(r["stop_name"], "measurement_unavailable")
        self.assertEqual(r["accepted"], 32 * MIB)
        self.assertEqual(r["acc_batches"], 1)
        self.assertEqual(r["refault_delta"], -1)

    def test_per_batch_refault_anon_decrease_stops(self):
        r = self.run_anon(
            mutate_path=os.path.join(self.scope, "memory.stat"),
            mutate_content="anon %d\nfile 0\ninactive_anon %d\n"
                           "active_anon %d\nworkingset_refault_anon 99\n"
                           "pgmajfault 10\n" % (
                               512 * MIB, 256 * MIB, 256 * MIB))
        self.assertEqual(r["status"], 1)
        self.assertEqual(r["stop_name"], "measurement_unavailable")
        self.assertEqual(r["accepted"], 32 * MIB)
        self.assertEqual(r["acc_batches"], 1)
        self.assertEqual(r["refault_delta"], -1)

    def test_per_batch_refault_anon_missing_field_stops(self):
        r = self.run_anon(
            mutate_path=os.path.join(self.scope, "memory.stat"),
            mutate_content="anon %d\nfile 0\ninactive_anon %d\n"
                           "active_anon %d\npgmajfault 10\n" % (
                               512 * MIB, 256 * MIB, 256 * MIB))
        self.assertEqual(r["status"], 1)
        self.assertEqual(r["stop_name"], "measurement_unavailable")
        self.assertEqual(r["accepted"], 32 * MIB)
        self.assertEqual(r["acc_batches"], 1)
        self.assertEqual(r["refault_delta"], -1)

    def test_identity_change_stops_stickily(self):
        r = self.run_anon(behaviour="symlink_reclaim")
        self.assertEqual(r["status"], 1)
        self.assertEqual(r["stop_name"], "identity_changed")
        self.assertEqual(r["accepted"], 32 * MIB)
        self.assertEqual(r["acc_batches"], 1)

    # -- scope name/path validation --------------------------------------
    def test_scope_name_validation(self):
        self.assertEqual(self.run_bin("name-valid", "app-r13-test.scope"), "1")
        self.assertEqual(self.run_bin("name-valid", "app-foo_bar-1.scope"), "1")
        self.assertEqual(self.run_bin("name-valid", "evil.scope"), "0")
        self.assertEqual(self.run_bin("name-valid", "app-x/../y.scope"), "0")
        self.assertEqual(self.run_bin("name-valid", "app-x.scope/"), "0")
        self.assertEqual(self.run_bin("name-valid", "app-.scope"), "0")
        self.assertEqual(self.run_bin("name-valid", ""), "0")

    def test_scope_path_validation(self):
        uid = os.geteuid()
        good = ("/sys/fs/cgroup/user.slice/user-%d.slice/user@%d.service/"
                "app.slice/app-r13-test.scope" % (uid, uid))
        bad_name = ("/sys/fs/cgroup/user.slice/user-%d.slice/user@%d.service/"
                    "app.slice/evil.scope" % (uid, uid))
        bad_dir = ("/sys/fs/cgroup/user.slice/user-%d.slice/user@%d.service/"
                   "other.slice/app-r13-test.scope" % (uid, uid))
        traversal = ("/sys/fs/cgroup/user.slice/user-%d.slice/user@%d.service/"
                     "app.slice/../app-r13-test.scope" % (uid, uid))
        self.assertEqual(self.run_bin("path-valid", good, uid), "1")
        self.assertEqual(self.run_bin("path-valid", bad_name, uid), "0")
        self.assertEqual(self.run_bin("path-valid", bad_dir, uid), "0")
        self.assertEqual(self.run_bin("path-valid", traversal, uid), "0")
        self.assertEqual(self.run_bin("path-valid", good, uid + 1), "0")

    # -- scheduler integration -------------------------------------------
    def make_sched_tree(self, inactive_anon_mib=64, psi=2.00):
        sys_root = os.path.join(self.tmp, "sys")
        proc_root = os.path.join(self.tmp, "proc")
        uid = os.geteuid()
        scope = os.path.join(
            sys_root, "fs/cgroup/user.slice/user-%d.slice/user@%d.service/"
            "app.slice/app-r13-test.scope" % (uid, uid))
        os.makedirs(scope, exist_ok=True)
        os.makedirs(os.path.join(sys_root, "block/zram0"), exist_ok=True)
        os.makedirs(os.path.join(proc_root, "pressure"), exist_ok=True)
        with open(os.path.join(scope, "memory.stat"), "w") as f:
            f.write("anon %d\nfile 0\ninactive_file 0\nactive_file 0\n"
                    "inactive_anon %d\nactive_anon %d\n"
                    "slab_reclaimable 0\nworkingset_refault_anon 100\n" % (
                        128 * MIB, inactive_anon_mib * MIB,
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

    def test_sched_ex2_rejects_bad_scope_name(self):
        sys_root, proc_root, _ = self.make_sched_tree()
        r = json.loads(self.run_bin("sched-ex2", sys_root, proc_root,
                                    "evil.scope", 1, 64 * MIB, "zram"))
        self.assertEqual(r["rc"], -1)
        self.assertEqual(r["accepted"], 0)

    def test_sched_ex2_rejects_disabled_anon(self):
        sys_root, proc_root, _ = self.make_sched_tree()
        r = json.loads(self.run_bin("sched-ex2", sys_root, proc_root,
                                    "app-r13-test.scope", 0, 64 * MIB, "zram"))
        self.assertEqual(r["rc"], -1)
        self.assertEqual(r["accepted"], 0)

    def test_sched_ex2_reports_separate_fields(self):
        sys_root, proc_root, _ = self.make_sched_tree()
        r = json.loads(self.run_bin("sched-ex2", sys_root, proc_root,
                                    "app-r13-test.scope", 1, 64 * MIB, "zram"))
        self.assertEqual(r["rc"], 64 * MIB)
        self.assertEqual(r["accepted"], 64 * MIB)
        self.assertEqual(r["backend"], 1)
        self.assertEqual(r["risk"], 1)
        self.assertEqual(r["zram_only"], 1)
        self.assertEqual(r["scope_swap_delta"], 32 * MIB)
        self.assertEqual(r["anon_stop"], 17)

    def test_sched_round_carries_r13_fields(self):
        sys_root, proc_root, _ = self.make_sched_tree()
        out = self.run_bin("sched-round", sys_root, proc_root, os.geteuid(),
                           1000, 4 * GIB, 200, 1, 200, 64 * MIB, 64 * MIB,
                           1200, 800, 0, 32 * MIB, 16 * MIB)
        r = json.loads(out)
        self.assertEqual(r["mech"], 6)
        self.assertEqual(r["status"], 0)
        self.assertEqual(r["anon_stop"], 17)
        self.assertEqual(r["anon_backend"], 1)
        self.assertEqual(r["anon_backend_risk"], 1)
        self.assertEqual(r["anon_zram_only_observed"], 1)
        self.assertEqual(r["anon_scope_anon_drop"], 0)
        self.assertEqual(r["anon_zram_used_delta"], 0)
        self.assertEqual(r["anon_disk_swap_used_delta"], 0)


if __name__ == "__main__":
    unittest.main()
