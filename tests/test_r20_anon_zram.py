"""R20: anon/ZRAM fail-closed scoring and recent refault_anon window.

Pure C harness for mr_rs_anon_scope_score, source-level invariant checks,
and deterministic product fixtures with fake /proc, /sys and cgroup scopes.
Nothing here touches the host cgroup tree, swap or ZRAM configuration.
"""

import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
NATIVE = ROOT / "native"
MIB = 1024 * 1024
GIB = 1024 * MIB


PURE_HARNESS = r'''
#include <stdio.h>
#include <string.h>
#include "reclaim_score.h"

static void run_case(const char *name, const struct mr_rs_anon_config *cfg,
                     const struct mr_rs_anon_input *in)
{
    struct mr_rs_anon_score sc;
    int rc = mr_rs_anon_scope_score(cfg, in, &sc);
    printf("%s rc=%d eligible=%d score=%lld reason=%s reason_name=%s\n",
           name, rc, sc.eligible, (long long)sc.score,
           mr_rs_anon_reason_name(sc.reason),
           mr_rs_anon_reason_name(sc.reason));
}

int main(int argc, char **argv)
{
    if (argc < 2) return 2;
    struct mr_rs_anon_config cfg;
    mr_rs_anon_config_default(&cfg);
    if (strcmp(argv[1], "defaults") == 0) {
        printf("min_inactive=%lld refault_ratio=%lld psi_skip=%lld "
               "psi_penalty=%lld\n",
               (long long)cfg.min_inactive_anon_bytes,
               (long long)cfg.refault_ratio_centi,
               (long long)cfg.psi_skip_centi,
               (long long)cfg.psi_penalty_centi);
        return 0;
    }
    if (strcmp(argv[1], "reasons") == 0) {
        for (int r = MR_RS_ANON_OK; r <= MR_RS_ANON_LOW_SCORE; r++)
            printf("%d=%s\n", r, mr_rs_anon_reason_name(r));
        return 0;
    }
    struct mr_rs_anon_input in;
    memset(&in, 0, sizeof in);
    in.inactive_anon = 128LL * MR_RS_MIB;
    in.active_anon = 128LL * MR_RS_MIB;
    in.anon_bytes = 256LL * MR_RS_MIB;
    in.refault_delta_pages = 0;
    in.refault_window_ms = 1000;
    in.page_size = 4096;
    in.local_psi = 100;
    const char *mode = argv[1];
    if (strcmp(mode, "ok") == 0) {
    } else if (strcmp(mode, "no_anon") == 0) {
        in.inactive_anon = 8LL * MR_RS_MIB;
    } else if (strcmp(mode, "no_anon_zero") == 0) {
        in.inactive_anon = 0;
    } else if (strcmp(mode, "empty_anon") == 0) {
        in.inactive_anon = 0;
        in.active_anon = 0;
        in.anon_bytes = 0;
    } else if (strcmp(mode, "active_dominated") == 0) {
        in.inactive_anon = 64LL * MR_RS_MIB;
        in.active_anon = 1024LL * MR_RS_MIB;
        in.anon_bytes = 1088LL * MR_RS_MIB;
    } else if (strcmp(mode, "active_zero") == 0) {
        in.active_anon = 0;
        in.anon_bytes = 128LL * MR_RS_MIB;
    } else if (strcmp(mode, "refault_high") == 0) {
        in.refault_delta_pages = 8192;
    } else if (strcmp(mode, "refault_boundary_low") == 0) {
        in.refault_delta_pages = 6500;
    } else if (strcmp(mode, "refault_boundary_high") == 0) {
        in.refault_delta_pages = 6554;
    } else if (strcmp(mode, "refault_unknown_negative") == 0) {
        in.refault_delta_pages = -1;
    } else if (strcmp(mode, "refault_unknown_window") == 0) {
        in.refault_window_ms = 0;
    } else if (strcmp(mode, "refault_unknown_page_size") == 0) {
        in.page_size = 0;
    } else if (strcmp(mode, "telemetry_missing_inactive") == 0) {
        in.inactive_anon = -1;
    } else if (strcmp(mode, "telemetry_missing_active") == 0) {
        in.active_anon = -1;
    } else if (strcmp(mode, "telemetry_missing_anon") == 0) {
        in.anon_bytes = -1;
    } else if (strcmp(mode, "local_psi_high") == 0) {
        in.local_psi = 1500;
    } else if (strcmp(mode, "local_psi_penalty") == 0) {
        in.local_psi = 1000;
    } else if (strcmp(mode, "local_psi_unknown") == 0) {
        in.local_psi = -1;
    } else if (strcmp(mode, "huge_refault") == 0) {
        in.refault_delta_pages = INT64_MAX;
    } else if (strcmp(mode, "huge_score_discount") == 0) {
        in.inactive_anon = INT64_MAX / 2;
        in.active_anon = 0;
        in.anon_bytes = INT64_MAX / 2;
        in.refault_delta_pages = 1200000000000LL;
    } else if (strcmp(mode, "zero_refault_window_zero_delta") == 0) {
        in.refault_delta_pages = 0;
        in.refault_window_ms = 1;
    } else {
        return 3;
    }
    run_case(mode, &cfg, &in);
    return 0;
}
'''


PRODUCT_HARNESS = r'''
#define _POSIX_C_SOURCE 200809L
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include <stdarg.h>
#include "product_clean.h"
#include "balance_reclaim.h"

static char g_session[1024];
static char g_fake[1024];
static char g_mutate_scope[256];
static char g_mutate_kind[32];
static long long g_mutate_delta;
static long long g_mutate_value;
static int g_mutate_enabled;
static int g_mutated;
static char g_fd_paths[256][1024];

int __real_openat(int dirfd, const char *pathname, int flags, ...);
ssize_t __real_read(int fd, void *buf, size_t count);
FILE *__real_fopen(const char *path, const char *mode);
DIR *__real_opendir(const char *name);

static const char *redirect_path(const char *path, char *buf, size_t cap)
{
    if (path == NULL) return NULL;
    if (strcmp(path, "/proc/meminfo") == 0 ||
        strcmp(path, "/proc/pressure/memory") == 0 ||
        strcmp(path, "/proc/vmstat") == 0 ||
        strcmp(path, "/proc/swaps") == 0 ||
        strncmp(path, "/sys/block", 10) == 0) {
        snprintf(buf, cap, "%s%s", g_fake, path);
        return buf;
    }
    return path;
}

FILE *__wrap_fopen(const char *path, const char *mode)
{
    char buf[2048];
    return __real_fopen(redirect_path(path, buf, sizeof buf), mode);
}

DIR *__wrap_opendir(const char *name)
{
    char buf[2048];
    return __real_opendir(redirect_path(name, buf, sizeof buf));
}

int __wrap_openat(int dirfd, const char *pathname, int flags, ...)
{
    int mode = 0;
    if (flags & O_CREAT) {
        va_list ap;
        va_start(ap, flags);
        mode = va_arg(ap, int);
        va_end(ap);
    }
    int fd = __real_openat(dirfd, pathname, flags, mode);
    if (fd >= 0 && fd < 256 && pathname != NULL) {
        if (pathname[0] != '/' && dirfd >= 0) {
            char link[64], dir[768];
            snprintf(link, sizeof link, "/proc/self/fd/%d", dirfd);
            ssize_t n = readlink(link, dir, sizeof dir - 1);
            if (n > 0) {
                dir[n] = '\0';
                snprintf(g_fd_paths[fd], sizeof g_fd_paths[fd], "%s/%s",
                         dir, pathname);
            } else {
                g_fd_paths[fd][0] = '\0';
            }
        } else {
            snprintf(g_fd_paths[fd], sizeof g_fd_paths[fd], "%s", pathname);
        }
    }
    return fd;
}

static void rewrite_anon_line(const char *scope, const char *kind,
                              long long delta, long long value)
{
    char path[2048];
    snprintf(path, sizeof path, "%s/app.slice/%s/memory.stat",
             g_session, scope);
    FILE *f = fopen(path, "r");
    if (f == NULL) return;
    char buf[16384];
    size_t got = fread(buf, 1, sizeof buf - 1, f);
    (void)fclose(f);
    buf[got] = '\0';
    char out[16384];
    size_t used = 0;
    int found = 0;
    int remove = strcmp(kind, "remove") == 0;
    for (char *line = buf; *line != '\0'; ) {
        char *nl = strchr(line, '\n');
        size_t len = nl ? (size_t)(nl - line) + 1 : strlen(line);
        if (strncmp(line, "workingset_refault_anon ", 24) == 0) {
            found = 1;
            if (!remove) {
                long long cur = strtoll(line + 24, NULL, 10);
                long long next = strcmp(kind, "set") == 0 ? value : cur + delta;
                int n = snprintf(out + used, sizeof out - used,
                                 "workingset_refault_anon %lld\n", next);
                if (n > 0 && (size_t)n < sizeof out - used) used += (size_t)n;
            }
        } else if (used + len < sizeof out) {
            memcpy(out + used, line, len);
            used += len;
        }
        line = nl ? nl + 1 : NULL;
    }
    if (!found && !remove && used < sizeof out) {
        int n = snprintf(out + used, sizeof out - used,
                         "workingset_refault_anon %lld\n",
                         strcmp(kind, "set") == 0 ? value : delta);
        if (n > 0 && (size_t)n < sizeof out - used) used += (size_t)n;
    }
    out[used] = '\0';
    f = fopen(path, "w");
    if (f == NULL) return;
    fwrite(out, 1, used, f);
    (void)fclose(f);
}

ssize_t __wrap_read(int fd, void *buf, size_t count)
{
    ssize_t got = __real_read(fd, buf, count);
    if (got > 0 && fd >= 0 && fd < 256 && !g_mutated &&
        g_mutate_enabled && g_fd_paths[fd][0] != '\0' &&
        strstr(g_fd_paths[fd], "/memory.stat") != NULL &&
        strstr(g_fd_paths[fd], g_mutate_scope) != NULL) {
        g_mutated = 1;
        rewrite_anon_line(g_mutate_scope, g_mutate_kind,
                          g_mutate_delta, g_mutate_value);
    }
    return got;
}

const char *mr_bal_exec_session_root(void)
{
    return g_session;
}

static void fill_config(struct mr_pc_config *cfg)
{
    mr_pc_config_default(cfg);
    cfg->mode = MR_PC_SMART;
    cfg->max_request_bytes = 64ull * 1024 * 1024;
    cfg->max_batches = 1;
    cfg->settle_ms = 0;
    const char *allow_anon = getenv("R20_ALLOW_ANON");
    cfg->allow_anon = allow_anon != NULL
                          ? (int)strtoll(allow_anon, NULL, 10) : 1;
    cfg->target_kind = MR_PC_TARGET_USED;
    cfg->target_bytes = 9ull * 1024 * 1024 * 1024;
}

int main(int argc, char **argv)
{
    (void)argc;
    (void)argv;
    const char *s = getenv("R20_SESSION_ROOT");
    const char *f = getenv("R20_FAKE_ROOT");
    if (s == NULL || f == NULL) return 2;
    snprintf(g_session, sizeof g_session, "%s", s);
    snprintf(g_fake, sizeof g_fake, "%s", f);
    const char *ms = getenv("R20_MUTATE_SCOPE");
    const char *mk = getenv("R20_MUTATE_KIND");
    if (ms != NULL && mk != NULL && ms[0] != '\0' && mk[0] != '\0') {
        g_mutate_enabled = 1;
        snprintf(g_mutate_scope, sizeof g_mutate_scope, "%s", ms);
        snprintf(g_mutate_kind, sizeof g_mutate_kind, "%s", mk);
        const char *v = getenv("R20_MUTATE_DELTA");
        g_mutate_delta = v ? strtoll(v, NULL, 10) : 0;
        v = getenv("R20_MUTATE_VALUE");
        g_mutate_value = v ? strtoll(v, NULL, 10) : 0;
    }
    struct mr_pc_config cfg;
    fill_config(&cfg);
    int brc = mr_pc_begin(&cfg);
    struct mr_pc_action a;
    memset(&a, 0, sizeof a);
    int nrc = brc == 0 ? mr_pc_next_action(&a) : -1;
    printf("begin=%d\nnext=%d\n", brc, nrc);
    printf("action_kind=%d\naction_scope=%s\naction_request=%llu\n",
           (int)a.kind, a.scope_name, (unsigned long long)a.request_bytes);
    printf("mutated=%d\n", g_mutated);
    char buf[65536];
    if (mr_pc_candidates_json(buf, sizeof buf) == 0)
        printf("candidate_json=%s\n", buf);
    else
        printf("candidate_json=[]\n");
    if (mr_pc_candidates_text(buf, sizeof buf) == 0)
        printf("candidate_text=%s\n", buf);
    else
        printf("candidate_text=\n");
    printf("candidate_count=%d\n", mr_pc_candidate_count());
    printf("candidate_reason=%s\n", mr_pc_candidate_reason());
    printf("candidate_score=%lld\n", (long long)mr_pc_candidate_score());
    struct mr_pc_result_v2 r;
    memset(&r, 0, sizeof r);
    int frc = mr_pc_finish_v2(&r);
    printf("finish=%d\nstatus=%d\nstop=%s\nbatches=%llu\n",
           frc, (int)r.status, r.stop, (unsigned long long)r.batches);
    printf("outcome=%d\noutcome_name=%s\nexecution_outcome=%d\n"
           "execution_outcome_name=%s\n",
           (int)r.outcome, r.outcome_name, (int)r.execution_outcome,
           r.execution_outcome_name);
    return 0;
}
'''


def strip_comments(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"//[^\n]*", "", text)
    return text


class R20AnonScoringTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if shutil.which("cc") is None:
            raise unittest.SkipTest("no C compiler")
        cls._tmp = tempfile.TemporaryDirectory(prefix="r20-scoring-")
        root = pathlib.Path(cls._tmp.name)
        src = root / "pure.c"
        src.write_text(PURE_HARNESS)
        cls.bin = root / "pure"
        subprocess.run(
            ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
             "-pedantic", "-I", str(NATIVE), str(src), "-o", str(cls.bin)],
            check=True, capture_output=True, text=True)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def case(self, mode):
        out = subprocess.run([str(self.bin), mode], capture_output=True,
                             text=True, timeout=20, check=True).stdout.strip()
        fields = dict(token.split("=", 1) for token in out.split()[1:]
                      if "=" in token)
        return fields

    def test_defaults_are_conservative(self):
        out = subprocess.run([str(self.bin), "defaults"], capture_output=True,
                             text=True, timeout=20, check=True).stdout.strip()
        fields = dict(token.split("=", 1) for token in out.split())
        self.assertEqual(fields["min_inactive"], str(16 * MIB))
        self.assertEqual(fields["refault_ratio"], "1000")
        self.assertEqual(fields["psi_skip"], "1500")
        self.assertEqual(fields["psi_penalty"], "800")

    def test_reason_names_are_stable(self):
        out = subprocess.run([str(self.bin), "reasons"], capture_output=True,
                             text=True, timeout=20, check=True).stdout
        names = dict(line.split("=", 1) for line in out.strip().splitlines())
        self.assertEqual(names["0"], "ok")
        self.assertEqual(names["1"], "no_anon")
        self.assertEqual(names["2"], "active_dominated")
        self.assertEqual(names["3"], "refault_high")
        self.assertEqual(names["4"], "local_psi_high")
        self.assertEqual(names["5"], "telemetry_missing")
        self.assertEqual(names["6"], "refault_unknown")
        self.assertEqual(names["7"], "low_score")

    def test_ok_scores_inactive_anon_minus_active_penalty(self):
        c = self.case("ok")
        self.assertEqual(c["rc"], "1")
        self.assertEqual(c["eligible"], "1")
        self.assertEqual(c["reason"], "ok")
        self.assertEqual(c["score"], str(112 * MIB))

    def test_no_anon_below_floor_or_zero(self):
        for mode in ("no_anon", "no_anon_zero"):
            c = self.case(mode)
            self.assertEqual(c["eligible"], "0")
            self.assertEqual(c["reason"], "no_anon", mode)

    def test_active_dominated_rejected(self):
        c = self.case("active_dominated")
        self.assertEqual(c["eligible"], "0")
        self.assertEqual(c["reason"], "active_dominated")

    def test_active_zero_has_no_penalty(self):
        c = self.case("active_zero")
        self.assertEqual(c["eligible"], "1")
        self.assertEqual(c["score"], str(128 * MIB))

    def test_recent_refault_high_rejected_at_boundary(self):
        high = self.case("refault_high")
        self.assertEqual(high["eligible"], "0")
        self.assertEqual(high["reason"], "refault_high")
        boundary_high = self.case("refault_boundary_high")
        self.assertEqual(boundary_high["eligible"], "0")
        self.assertEqual(boundary_high["reason"], "refault_high")
        boundary_low = self.case("refault_boundary_low")
        self.assertEqual(boundary_low["eligible"], "1")
        self.assertEqual(boundary_low["reason"], "ok")
        self.assertGreater(int(boundary_low["score"]), 0)
        self.assertLess(int(boundary_low["score"]), 112 * MIB)

    def test_unknown_refault_fails_closed(self):
        for mode in ("refault_unknown_negative", "refault_unknown_window",
                     "refault_unknown_page_size"):
            c = self.case(mode)
            self.assertEqual(c["eligible"], "0", mode)
            self.assertEqual(c["reason"], "refault_unknown", mode)
            self.assertEqual(c["score"], "0", mode)

    def test_missing_anon_telemetry_fails_closed(self):
        for mode in ("telemetry_missing_inactive", "telemetry_missing_active",
                     "telemetry_missing_anon"):
            c = self.case(mode)
            self.assertEqual(c["eligible"], "0", mode)
            self.assertEqual(c["reason"], "telemetry_missing", mode)

    def test_empty_anon_scope_is_no_anon_not_telemetry_missing(self):
        c = self.case("empty_anon")
        self.assertEqual(c["eligible"], "0")
        self.assertEqual(c["reason"], "no_anon")
        self.assertEqual(c["score"], "0")

    def test_local_psi_high_rejected_and_medium_penalized(self):
        high = self.case("local_psi_high")
        self.assertEqual(high["eligible"], "0")
        self.assertEqual(high["reason"], "local_psi_high")
        pen = self.case("local_psi_penalty")
        self.assertEqual(pen["eligible"], "1")
        self.assertEqual(pen["score"], str(56 * MIB))
        unknown = self.case("local_psi_unknown")
        self.assertEqual(unknown["eligible"], "1")
        self.assertEqual(unknown["score"], str(112 * MIB))

    def test_huge_refault_does_not_overflow(self):
        c = self.case("huge_refault")
        self.assertEqual(c["eligible"], "0")
        self.assertEqual(c["reason"], "refault_high")

    def test_huge_score_discount_does_not_overflow(self):
        c = self.case("huge_score_discount")
        self.assertEqual(c["eligible"], "1")
        self.assertEqual(c["reason"], "ok")
        self.assertGreater(int(c["score"]), 0)
        self.assertLessEqual(int(c["score"]), (1 << 63) - 1)

    def test_zero_delta_with_tiny_window_is_not_unknown(self):
        c = self.case("zero_refault_window_zero_delta")
        self.assertEqual(c["eligible"], "1")
        self.assertEqual(c["reason"], "ok")

    def test_anon_scoring_is_pure_and_does_not_use_swapcached(self):
        src = (NATIVE / "reclaim_score.h").read_text()
        start = src.index("enum mr_rs_anon_reason")
        end = src.index("static inline int64_t mr_rs_next_batch_cap")
        block = strip_comments(src[start:end])
        for forbidden in ("fopen", "open(", "openat", "read(", "write(",
                          "clock_gettime", "gettimeofday", "time(", "getenv",
                          "stat(", "popen", "system(", "/proc", "/sys",
                          "swapcached", "swap_cached", "SwapCached"):
            self.assertNotIn(forbidden, block, forbidden)
        self.assertNotIn("swapcached", strip_comments(src[start:end]).lower())

    def test_product_anon_phase_uses_recent_window_and_no_swapcached(self):
        src = (NATIVE / "product_clean.c").read_text()
        start = src.index("struct mr_rs_anon_config acfg;")
        end = src.index("static const char *pc_map_exec_stop")
        block = strip_comments(src[start:end])
        self.assertIn("mr_rs_anon_scope_score", block)
        self.assertIn("mr_rs_anon_reason_name", block)
        self.assertIn("s->refault_anon_delta_pages", block)
        self.assertIn("s->refault_window_ms", block)
        self.assertNotIn("swapcached", block.lower())
        self.assertIn('pc_copy(audit.phase', src)
        self.assertIn('\\"phase\\"', src)
        self.assertIn('\\"refault_anon_before_pages\\"', src)
        self.assertIn('\\"refault_anon_delta_pages\\"', src)
        self.assertIn("refault_anon_delta_pages=%lld", src)
        self.assertIn("anon_refault_high", src)
        self.assertIn("anon_refault_unknown", src)

    def test_anon_reclaim_reset_checks_are_present(self):
        src = (NATIVE / "anon_reclaim.c").read_text()
        self.assertIn("sa.refault_anon_pages < sb.refault_anon_pages", src)
        self.assertIn("sf.refault_anon_pages >= s0.refault_anon_pages", src)
        self.assertIn("refault_anon_delta_bytes = -1", src)


class R20ProductAnonFixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if shutil.which("cc") is None:
            raise unittest.SkipTest("no C compiler")
        cls._tmp = tempfile.TemporaryDirectory(prefix="r20-product-")
        root = pathlib.Path(cls._tmp.name)
        src = root / "harness.c"
        src.write_text(PRODUCT_HARNESS)
        cls.bin = root / "harness"
        exec_obj = root / "balance_exec.o"
        common = ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                  "-pedantic", "-pthread", "-I", str(NATIVE)]
        subprocess.run(
            common + ["-Dmr_bal_exec_session_root=mr_bal_exec_session_root_real",
                      "-c", str(NATIVE / "balance_exec.c"),
                      "-o", str(exec_obj)],
            check=True, capture_output=True, text=True)
        subprocess.run(
            common + ["-Wl,--wrap=openat", "-Wl,--wrap=read",
                      "-Wl,--wrap=fopen", "-Wl,--wrap=opendir",
                      str(src), str(NATIVE / "product_clean.c"),
                      str(NATIVE / "anon_reclaim.c"),
                      str(NATIVE / "balance_reclaim.c"),
                      str(NATIVE / "balance_policy.c"), str(exec_obj),
                      "-o", str(cls.bin)],
            check=True, capture_output=True, text=True)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def make_machine(self):
        fake = pathlib.Path(tempfile.mkdtemp(prefix="machine-",
                                             dir=self._tmp.name))
        (fake / "proc/pressure").mkdir(parents=True)
        (fake / "sys/block/zram0").mkdir(parents=True)
        (fake / "proc/meminfo").write_text(
            "MemTotal:       67108864 kB\n"
            "MemFree:         1048576 kB\n"
            "MemAvailable:    4194304 kB\n"
            "Cached:          1048576 kB\n"
            "AnonPages:      52428800 kB\n"
            "SwapFree:        8388608 kB\n"
            "Active(file):    1048576 kB\n"
            "Inactive(file):  1048576 kB\n"
            "Active(anon):   20971520 kB\n"
            "Inactive(anon): 20971520 kB\n"
            "SReclaimable:    1048576 kB\n"
            "Dirty:                 0 kB\n"
            "Writeback:             0 kB\n"
            "SwapCached:            0 kB\n")
        (fake / "proc/pressure/memory").write_text(
            "some avg10=0.10 avg60=0.10 avg300=0.10 total=0\n"
            "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
        (fake / "proc/vmstat").write_text(
            "pswpin 100\npswpout 100\n"
            "workingset_refault_anon 100\nworkingset_refault_file 0\n")
        (fake / "proc/swaps").write_text(
            "Filename\tType\tSize\tUsed\tPriority\n"
            "/dev/zram0\tpartition\t16189436\t1066920\t100\n")
        z = fake / "sys/block/zram0"
        (z / "disksize").write_text(str(16 * GIB) + "\n")
        (z / "mm_stat").write_text("%d %d %d 0 %d 0 0 0 0\n" % (
            1 * GIB, 256 * MIB, 256 * MIB, 4 * GIB))
        (z / "io_stat").write_text("0 0 0 12345\n")
        (z / "comp_algorithm").write_text("lz4\n")
        (z / "mem_limit").write_text("0\n")
        return fake

    def make_session(self, scopes):
        base = pathlib.Path(tempfile.mkdtemp(prefix="session-",
                                             dir=self._tmp.name))
        session = base / "session"
        app = session / "app.slice"
        app.mkdir(parents=True)
        for name, fields in scopes.items():
            scope = app / name
            scope.mkdir()
            values = {
                "anon": 256 * MIB,
                "file": 0,
                "active_file": 0,
                "inactive_file": 0,
                "active_anon": 128 * MIB,
                "inactive_anon": 128 * MIB,
                "workingset_refault_file": 0,
                "workingset_refault_anon": 100,
                "file_dirty": 0,
                "file_writeback": 0,
                "swapcached": 0,
            }
            values.update(fields)
            lines = [f"{k} {v}\n" for k, v in values.items()
                     if v is not None]
            (scope / "memory.stat").write_text("".join(lines))
            current = max(256 * MIB, int(values.get("anon", 0)) + 32 * MIB)
            (scope / "memory.current").write_text(str(current) + "\n")
            (scope / "memory.swap.current").write_text("0\n")
            (scope / "memory.events").write_text(
                "low 0\nhigh 0\nmax 0\noom 0\noom_kill 0\n")
            reclaim = scope / "memory.reclaim"
            reclaim.write_text("")
            os.chmod(reclaim, 0o200)
        env = os.environ.copy()
        env.update({
            "R20_SESSION_ROOT": str(session),
            "R20_FAKE_ROOT": str(self.make_machine()),
            "XDG_CONFIG_HOME": str(base / "config"),
            "HOME": str(base / "home"),
            "PATH": "/nonexistent",
        })
        env.pop("MEMREDUCT_PROTECT_APPS", None)
        return env

    def run_fixture(self, scopes, mutate=None, allow_anon=None):
        env = self.make_session(scopes)
        if mutate:
            env.update({
                "R20_MUTATE_SCOPE": mutate["scope"],
                "R20_MUTATE_KIND": mutate["kind"],
            })
            if "delta" in mutate:
                env["R20_MUTATE_DELTA"] = str(mutate["delta"])
            if "value" in mutate:
                env["R20_MUTATE_VALUE"] = str(mutate["value"])
        if allow_anon is not None:
            env["R20_ALLOW_ANON"] = str(allow_anon)
        ran = subprocess.run([str(self.bin)], env=env, capture_output=True,
                             text=True, timeout=60)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        values = {}
        for line in ran.stdout.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                values[key] = value
        self.assertEqual(values.get("begin"), "0", ran.stdout + ran.stderr)
        return values

    def test_anon_candidate_uses_recent_refault_window_and_audit(self):
        scope = "app-anon.App-1.scope"
        v = self.run_fixture({scope: {}}, mutate={
            "scope": scope, "kind": "delta", "delta": 32,
        })
        self.assertEqual(v["next"], "1", v)
        self.assertEqual(v["action_kind"], "2", v)
        self.assertEqual(v["action_scope"], scope, v)
        self.assertGreater(int(v["action_request"]), 0, v)
        candidates = json.loads(v["candidate_json"])
        c = next(x for x in candidates if x["scope"] == scope)
        self.assertEqual(c["phase"], "anon")
        self.assertEqual(c["eligible"], 1)
        self.assertEqual(c["reason"], "ok")
        self.assertGreater(int(c["score"]), 0)
        self.assertEqual(c["inactive_anon"], 128 * MIB)
        self.assertEqual(c["active_anon"], 128 * MIB)
        self.assertEqual(c["anon_bytes"], 256 * MIB)
        self.assertEqual(c["refault_anon_before_pages"], 100)
        self.assertEqual(c["refault_anon_after_pages"], 132)
        self.assertEqual(c["refault_anon_delta_pages"], 32)
        self.assertGreaterEqual(c["refault_anon_window_ms"], 250)
        self.assertGreater(c["refault_anon_rate_bytes_per_s"], 0)
        self.assertGreater(c["refault_anon_ratio_centi"], 0)
        self.assertEqual(v["candidate_reason"], "ok")
        self.assertIn("phase=anon", v["candidate_text"])
        self.assertIn("refault_anon_delta_pages=32", v["candidate_text"])

    def test_anon_recent_refault_high_rejected(self):
        scope = "app-anon-high.App-1.scope"
        v = self.run_fixture({scope: {}}, mutate={
            "scope": scope, "kind": "delta", "delta": 4096,
        })
        self.assertEqual(v["next"], "0", v)
        self.assertEqual(v["action_kind"], "0", v)
        self.assertEqual(v["batches"], "0", v)
        self.assertEqual(v["stop"], "refault_high", v)
        self.assertEqual(v["status"], "3", v)
        self.assertEqual(v["outcome_name"], "refused", v)
        self.assertEqual(v["execution_outcome_name"], "refused", v)
        c = next(x for x in json.loads(v["candidate_json"])
                 if x["scope"] == scope)
        self.assertEqual(c["phase"], "anon")
        self.assertEqual(c["reason"], "refault_high")
        self.assertEqual(c["eligible"], 0)
        self.assertEqual(c["refault_anon_delta_pages"], 4096)
        self.assertGreaterEqual(c["refault_anon_ratio_centi"], 1000)
        self.assertIn("anon_refault_high=1", v["candidate_text"])

    def test_anon_refault_reset_or_missing_fails_closed(self):
        for kind, extra in (("set", {"value": 50}), ("remove", {})):
            scope = "app-anon-unknown.App-1.scope"
            mutate = {"scope": scope, "kind": kind}
            mutate.update(extra)
            v = self.run_fixture({scope: {}}, mutate=mutate)
            self.assertEqual(v["next"], "0", (kind, v))
            self.assertEqual(v["batches"], "0", (kind, v))
            self.assertEqual(v["stop"], "refault_unknown", (kind, v))
            self.assertEqual(v["status"], "3", (kind, v))
            self.assertEqual(v["outcome_name"], "telemetry_missing", (kind, v))
            self.assertEqual(v["execution_outcome_name"], "telemetry_missing",
                             (kind, v))
            c = next(x for x in json.loads(v["candidate_json"])
                     if x["scope"] == scope)
            self.assertEqual(c["phase"], "anon", kind)
            self.assertEqual(c["reason"], "refault_unknown", kind)
            self.assertEqual(c["eligible"], 0, kind)
            self.assertEqual(c["refault_anon_delta_pages"], -1, kind)
            self.assertIn("anon_refault_unknown=1", v["candidate_text"], kind)

    def test_anon_active_dominated_rejected(self):
        scope = "app-anon-active.App-1.scope"
        v = self.run_fixture({
            scope: {"anon": 1088 * MIB, "inactive_anon": 64 * MIB,
                    "active_anon": 1024 * MIB},
        })
        self.assertEqual(v["next"], "0", v)
        c = next(x for x in json.loads(v["candidate_json"])
                 if x["scope"] == scope)
        self.assertEqual(c["reason"], "active_dominated")
        self.assertEqual(c["eligible"], 0)

    def test_anon_local_psi_high_rejected(self):
        scope = "app-anon-psi.App-1.scope"
        env = self.make_session({scope: {}})
        scope_dir = pathlib.Path(env["R20_SESSION_ROOT"]) / "app.slice" / scope
        (scope_dir / "memory.pressure").write_text(
            "some avg10=15.00 avg60=15.00 avg300=15.00 total=0\n")
        ran = subprocess.run([str(self.bin)], env=env, capture_output=True,
                             text=True, timeout=60)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        values = {}
        for line in ran.stdout.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                values[key] = value
        self.assertEqual(values["next"], "0", values)
        c = next(x for x in json.loads(values["candidate_json"])
                 if x["scope"] == scope)
        self.assertEqual(c["reason"], "local_psi_high")
        self.assertEqual(c["eligible"], 0)

    def test_anon_swapcached_does_not_add_score(self):
        a = "app-anon-swap-a.App-1.scope"
        b = "app-anon-swap-b.App-2.scope"
        v = self.run_fixture({
            a: {"swapcached": 0},
            b: {"swapcached": 1024 * MIB},
        })
        self.assertEqual(v["next"], "1", v)
        candidates = {x["scope"]: x for x in json.loads(v["candidate_json"])}
        ca, cb = candidates[a], candidates[b]
        self.assertEqual(ca["phase"], "anon")
        self.assertEqual(cb["phase"], "anon")
        self.assertEqual(ca["reason"], "ok")
        self.assertEqual(cb["reason"], "ok")
        self.assertEqual(ca["score"], cb["score"])
        self.assertLessEqual(int(ca["score"]), 128 * MIB)

    def test_anon_below_floor_is_no_anon(self):
        scope = "app-anon-small.App-1.scope"
        v = self.run_fixture({
            scope: {"anon": 8 * MIB, "inactive_anon": 4 * MIB,
                    "active_anon": 4 * MIB},
        })
        self.assertEqual(v["next"], "0", v)
        c = next(x for x in json.loads(v["candidate_json"])
                 if x["scope"] == scope)
        self.assertEqual(c["reason"], "no_anon")
        self.assertEqual(c["eligible"], 0)

    def test_empty_anon_scope_with_file_pages_is_no_anon(self):
        scope = "app-empty-anon.App-1.scope"
        v = self.run_fixture({
            scope: {"anon": 0, "inactive_anon": 0, "active_anon": 0,
                    "file": 64 * MIB, "inactive_file": 64 * MIB,
                    "file_dirty": 64 * MIB},
        })
        self.assertEqual(v["next"], "0", v)
        self.assertEqual(v["batches"], "0", v)
        self.assertEqual(v["stop"], "no_target", v)
        self.assertNotIn(v["stop"], ("telemetry_missing", "refault_unknown"), v)
        self.assertEqual(v["execution_outcome_name"], "no_request", v)
        candidates = json.loads(v["candidate_json"])
        c = next(x for x in candidates if x["scope"] == scope)
        self.assertEqual(c["phase"], "anon", c)
        self.assertEqual(c["reason"], "no_anon", c)
        self.assertEqual(c["eligible"], 0, c)

    def test_anon_requires_explicit_opt_in(self):
        scope = "app-anon-optin.App-1.scope"
        default = self.run_fixture({scope: {}}, allow_anon=-1)
        self.assertEqual(default["next"], "0", default)
        self.assertEqual(default["batches"], "0", default)
        self.assertIn(default["stop"], ("budget_spent", "no_target"), default)
        self.assertEqual(default["execution_outcome_name"], "no_request",
                         default)
        candidates = json.loads(default["candidate_json"])
        self.assertFalse(any(c["phase"] == "anon" for c in candidates),
                         candidates)
        enabled = self.run_fixture({scope: {}}, allow_anon=1)
        self.assertEqual(enabled["next"], "1", enabled)
        self.assertEqual(enabled["action_kind"], "2", enabled)
        c = next(x for x in json.loads(enabled["candidate_json"])
                 if x["scope"] == scope)
        self.assertEqual(c["phase"], "anon", c)
        self.assertEqual(c["reason"], "ok", c)


if __name__ == "__main__":
    unittest.main()
