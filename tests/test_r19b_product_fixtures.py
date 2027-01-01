"""R19-B deterministic product fixtures.

Drives product_clean.c against fake cgroup scopes under a temporary session
root.  No host cgroup, /proc, /sys or privileged operation is modified; the
fake scopes exercise candidate scoring, missing metrics, scope disappearance,
protected names, cancellation and EAGAIN/zero-acceptance accounting.
"""

import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
NATIVE = ROOT / "native"
MIB = 1024 * 1024

HARNESS = r'''
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <limits.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include <fcntl.h>
#include <stdarg.h>
#include "product_clean.h"
#include "balance_reclaim.h"

static char g_fd_paths[256][1024];
static int g_delay_slow_read;
static int g_delay_slow_read_done;

int __real_openat(int dirfd, const char *pathname, int flags, ...);
ssize_t __real_read(int fd, void *buf, size_t count);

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

ssize_t __wrap_read(int fd, void *buf, size_t count)
{
    if (g_delay_slow_read && !g_delay_slow_read_done &&
        fd >= 0 && fd < 256 &&
        strstr(g_fd_paths[fd], "app-slow-window.App-2.scope/memory.stat")) {
        g_delay_slow_read_done = 1;
        struct timespec ts;
        ts.tv_sec = 0;
        ts.tv_nsec = 500000000L;
        while (nanosleep(&ts, &ts) != 0 && errno == EINTR) {}
    }
    return __real_read(fd, buf, count);
}

static const char *g_session;
static int g_eagain;
static int g_shrink;
static int g_reset_on_write;
static int g_delayed_after_write;
static int g_delayed_spawned;

struct mutate_args {
    char scope[256];
    char kind[32];
    long delay_ms;
    long long delta;
    long long value;
};
static struct mutate_args g_mutate;
static int g_mutate_enabled;

static int rewrite_refault_line(const char *scope, long long delta,
                                int set_value, long long value, int remove)
{
    char path[1024];
    snprintf(path, sizeof path, "%s/app.slice/%s/memory.stat", g_session, scope);
    FILE *f = fopen(path, "r");
    if (f == NULL) return -1;
    char buf[16384];
    size_t got = fread(buf, 1, sizeof buf - 1, f);
    (void)fclose(f);
    buf[got] = '\0';
    char out[16384];
    size_t used = 0;
    int found = 0;
    for (char *line = buf; *line != '\0'; ) {
        char *nl = strchr(line, '\n');
        size_t len = nl ? (size_t)(nl - line) + 1 : strlen(line);
        if (strncmp(line, "workingset_refault_file ", 24) == 0) {
            found = 1;
            if (!remove) {
                long long cur = strtoll(line + 24, NULL, 10);
                long long next;
                if (set_value) next = value;
                else if (delta > 0 && cur > LLONG_MAX - delta) next = LLONG_MAX;
                else if (delta < 0 && cur < LLONG_MIN - delta) next = LLONG_MIN;
                else next = cur + delta;
                int n = snprintf(out + used, sizeof out - used,
                                 "workingset_refault_file %lld\n", next);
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
                         "workingset_refault_file %lld\n",
                         set_value ? value : delta);
        if (n > 0 && (size_t)n < sizeof out - used) used += (size_t)n;
    }
    out[used] = '\0';
    f = fopen(path, "w");
    if (f == NULL) return -1;
    fwrite(out, 1, used, f);
    (void)fclose(f);
    return 0;
}

static void replace_scope_dir(const char *scope)
{
    char src[1024], old[2048], path[2048];
    snprintf(src, sizeof src, "%s/app.slice/%s", g_session, scope);
    snprintf(old, sizeof old, "%s.old", src);
    if (rename(src, old) != 0) return;
    if (mkdir(src, 0755) != 0) return;
    snprintf(path, sizeof path, "%s/memory.stat", src);
    FILE *f = fopen(path, "w");
    if (f != NULL) {
        fputs("anon 0\nfile 134217728\ninactive_file 134217728\n"
              "active_file 0\nfile_dirty 0\nfile_writeback 0\n"
              "inactive_anon 0\nactive_anon 0\n"
              "workingset_refault_file 42\nworkingset_refault_anon 0\n", f);
        (void)fclose(f);
    }
    snprintf(path, sizeof path, "%s/memory.current", src);
    f = fopen(path, "w");
    if (f != NULL) { fputs("268435456\n", f); (void)fclose(f); }
    snprintf(path, sizeof path, "%s/memory.swap.current", src);
    f = fopen(path, "w");
    if (f != NULL) { fputs("0\n", f); (void)fclose(f); }
    snprintf(path, sizeof path, "%s/memory.reclaim", src);
    f = fopen(path, "w");
    if (f != NULL) (void)fclose(f);
    (void)chmod(path, 0200);
}

static void *mutator_thread(void *arg)
{
    (void)arg;
    struct timespec ts;
    ts.tv_sec = g_mutate.delay_ms / 1000;
    ts.tv_nsec = (g_mutate.delay_ms % 1000) * 1000000L;
    while (nanosleep(&ts, &ts) != 0 && errno == EINTR) {}
    if (strcmp(g_mutate.kind, "refault_delta") == 0)
        (void)rewrite_refault_line(g_mutate.scope, g_mutate.delta, 0, 0, 0);
    else if (strcmp(g_mutate.kind, "refault_set") == 0)
        (void)rewrite_refault_line(g_mutate.scope, 0, 1, g_mutate.value, 0);
    else if (strcmp(g_mutate.kind, "refault_remove") == 0)
        (void)rewrite_refault_line(g_mutate.scope, 0, 0, 0, 1);
    else if (strcmp(g_mutate.kind, "vanish") == 0) {
        char src[1024], dst[2048];
        snprintf(src, sizeof src, "%s/app.slice/%s", g_session, g_mutate.scope);
        snprintf(dst, sizeof dst, "%s.gone", src);
        (void)rename(src, dst);
    } else if (strcmp(g_mutate.kind, "replace") == 0) {
        replace_scope_dir(g_mutate.scope);
    }
    return NULL;
}

const char *mr_bal_exec_session_root(void)
{
    return g_session;
}

static void *delayed_refault_thread(void *arg)
{
    (void)arg;
    struct timespec ts;
    ts.tv_sec = 0;
    ts.tv_nsec = 100000000L;
    while (nanosleep(&ts, &ts) != 0 && errno == EINTR) {}
    if (strcmp(g_mutate.kind, "refault_delta") == 0)
        (void)rewrite_refault_line(g_mutate.scope, g_mutate.delta, 0, 0, 0);
    return NULL;
}

static long hook_write(int fd, const char *text, unsigned long len)
{
    (void)fd;
    if (strncmp(text, "0 ", 2) == 0) return (long)len;
    if (g_delayed_after_write && !g_delayed_spawned) {
        g_delayed_spawned = 1;
        pthread_t t;
        if (pthread_create(&t, NULL, delayed_refault_thread, NULL) == 0)
            (void)pthread_detach(t);
    }
    if (g_eagain) {
        mr_bal_test_set_write_errno(EAGAIN);
        return -1;
    }
    if (g_shrink) {
        char path[1024];
        snprintf(path, sizeof path,
                 "%s/app.slice/app-shrink.App-1.scope/memory.stat", g_session);
        FILE *f = fopen(path, "w");
        if (f != NULL) {
            fputs("anon 0\nfile 4194304\ninactive_file 4194304\n"
                  "active_file 0\nfile_dirty 0\nfile_writeback 0\n"
                  "inactive_anon 0\nactive_anon 0\n"
                  "workingset_refault_file 0\nworkingset_refault_anon 0\n", f);
            fclose(f);
        }
    }
    if (g_reset_on_write) {
        char path[1024];
        snprintf(path, sizeof path,
                 "%s/app.slice/app-reset-exec.App-1.scope/memory.stat", g_session);
        FILE *f = fopen(path, "w");
        if (f != NULL) {
            fputs("anon 0\nfile 134217728\ninactive_file 134217728\n"
                  "active_file 0\nfile_dirty 0\nfile_writeback 0\n"
                  "inactive_anon 0\nactive_anon 0\n"
                  "workingset_refault_file 100\nworkingset_refault_anon 0\n", f);
            fclose(f);
        }
    }
    return (long)len;
}

static void print_result(const struct mr_pc_result_v2 *r)
{
    printf("status=%d\n", r->status);
    printf("stop=%s\n", r->stop);
    printf("outcome=%d\n", r->outcome);
    printf("outcome_name=%s\n", r->outcome_name);
    printf("execution_outcome=%d\n", r->execution_outcome);
    printf("execution_outcome_name=%s\n", r->execution_outcome_name);
    printf("scopes_scanned=%llu\n", (unsigned long long)r->scopes_scanned);
    printf("batches=%llu\n", (unsigned long long)r->batches);
    printf("requested=%llu\n", (unsigned long long)r->requested_bytes);
    printf("accepted=%llu\n", (unsigned long long)r->accepted_bytes);
    printf("observed_file=%llu\n", (unsigned long long)r->observed_file_bytes);
    printf("observed_anon=%llu\n", (unsigned long long)r->observed_anon_bytes);
    printf("partial_observed=%llu\n", (unsigned long long)r->partial_observed_bytes);
    printf("batches_rejected=%lld\n", (long long)r->batches_rejected);
    char buf[65536];
    if (mr_pc_batches_json(buf, sizeof buf) == 0)
        printf("batch_json=%s\n", buf);
    else
        printf("batch_json=[]\n");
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
}

static void fill_config(struct mr_pc_config *cfg)
{
    mr_pc_config_default(cfg);
    cfg->mode = MR_PC_QUICK;
    cfg->max_request_bytes = 32ull * 1024 * 1024;
    cfg->max_batches = 1;
    cfg->settle_ms = 0;
    cfg->allow_anon = 0;
    cfg->target_kind = MR_PC_TARGET_NONE;
    cfg->target_bytes = 0;
}

int main(int argc, char **argv)
{
    if (argc < 2) return 2;
    g_session = getenv("FAKE_SESSION_ROOT");
    if (g_session == NULL || g_session[0] == '\0') return 2;
    const char *mode = argv[1];
    g_eagain = strcmp(mode, "eagain") == 0;
    g_shrink = strcmp(mode, "shrink") == 0;
    g_reset_on_write = strcmp(mode, "reset_on_write") == 0;
    g_delayed_after_write =
        strcmp(mode, "refault_after_write") == 0 ||
        strcmp(mode, "refault_after_write_two") == 0;
    const char *delay_slow = getenv("DELAY_SLOW_SCOPE_READ");
    g_delay_slow_read = delay_slow != NULL && delay_slow[0] != '\0';
    const char *mkind = getenv("MUTATE_KIND");
    const char *mscope = getenv("MUTATE_SCOPE");
    if (mkind != NULL && mkind[0] != '\0' &&
        mscope != NULL && mscope[0] != '\0') {
        g_mutate_enabled = 1;
        snprintf(g_mutate.scope, sizeof g_mutate.scope, "%s", mscope);
        snprintf(g_mutate.kind, sizeof g_mutate.kind, "%s", mkind);
        const char *v = getenv("MUTATE_DELAY_MS");
        g_mutate.delay_ms = v != NULL ? strtol(v, NULL, 10) : 100;
        v = getenv("MUTATE_DELTA");
        g_mutate.delta = v != NULL ? strtoll(v, NULL, 10) : 0;
        v = getenv("MUTATE_VALUE");
        g_mutate.value = v != NULL ? strtoll(v, NULL, 10) : 0;
    }
    mr_bal_set_write_hook(hook_write);
    struct mr_pc_config cfg;
    fill_config(&cfg);
    if (g_shrink) {
        cfg.max_batches = 2;
        cfg.max_request_bytes = 64ull * 1024 * 1024;
    }
    if (strcmp(mode, "no_progress_two") == 0 ||
        strcmp(mode, "refault_after_write_two") == 0) {
        cfg.max_batches = 2;
        cfg.max_request_bytes = 64ull * 1024 * 1024;
    }
    if (strcmp(mode, "scope_gone") == 0) {
        int brc = mr_pc_begin(&cfg);
        struct mr_pc_action a;
        memset(&a, 0, sizeof a);
        int nrc = mr_pc_next_action(&a);
        char src[1024], dst[1024];
        snprintf(src, sizeof src, "%s/app.slice/%s", g_session, a.scope_name);
        snprintf(dst, sizeof dst, "%s/app.slice/%s.gone", g_session, a.scope_name);
        int rrc = rename(src, dst);
        int erc = mr_pc_execute_action(&a);
        struct mr_pc_result_v2 r;
        memset(&r, 0, sizeof r);
        int frc = mr_pc_finish_v2(&r);
        printf("begin=%d\nnext=%d\nrename=%d\nexec=%d\nfinish=%d\n",
               brc, nrc, rrc, erc, frc);
        print_result(&r);
        return 0;
    }
    if (strcmp(mode, "cancel") == 0) {
        int brc = mr_pc_begin(&cfg);
        mr_pc_cancel();
        int cont = mr_pc_should_continue();
        struct mr_pc_result_v2 r;
        memset(&r, 0, sizeof r);
        int frc = mr_pc_finish_v2(&r);
        printf("begin=%d\ncontinue=%d\nfinish=%d\n", brc, cont, frc);
        print_result(&r);
        return 0;
    }
    pthread_t mutator;
    int mutator_started = 0;
    if (g_mutate_enabled && !g_delayed_after_write &&
        pthread_create(&mutator, NULL, mutator_thread, NULL) == 0)
        mutator_started = 1;
    struct mr_pc_result_v2 r;
    memset(&r, 0, sizeof r);
    int rc = mr_pc_run_v2(&cfg, &r);
    if (mutator_started) (void)pthread_join(mutator, NULL);
    printf("rc=%d\n", rc);
    print_result(&r);
    return 0;
}
'''


class R19BProductFixturesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not os.path.exists("/proc/meminfo"):
            raise unittest.SkipTest("/proc/meminfo is unavailable")
        if shutil.which("cc") is None:
            raise unittest.SkipTest("no C compiler")
        cls._tmp = tempfile.TemporaryDirectory(prefix="r19b-fixtures-")
        root = pathlib.Path(cls._tmp.name)
        src = root / "harness.c"
        src.write_text(HARNESS)
        cls._bin = root / "harness"
        exec_obj = root / "balance_exec.o"
        common = ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                  "-pedantic", "-pthread", "-I", str(NATIVE)]
        subprocess.run(
            common + ["-Dmr_bal_exec_session_root=mr_bal_exec_session_root_real",
                      "-c", str(NATIVE / "balance_exec.c"),
                      "-o", str(exec_obj)],
            check=True, capture_output=True, text=True,
        )
        subprocess.run(
            common + ["-Wl,--wrap=openat", "-Wl,--wrap=read",
                      str(src), str(NATIVE / "product_clean.c"),
                      str(NATIVE / "anon_reclaim.c"),
                      str(NATIVE / "balance_reclaim.c"),
                      str(NATIVE / "balance_policy.c"), str(exec_obj),
                      "-o", str(cls._bin)],
            check=True, capture_output=True, text=True,
        )

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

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
                "anon": 0,
                "file": 128 * MIB,
                "inactive_file": 128 * MIB,
                "active_file": 0,
                "file_dirty": 0,
                "file_writeback": 0,
                "inactive_anon": 0,
                "active_anon": 0,
                "workingset_refault_file": 0,
                "workingset_refault_anon": 0,
            }
            values.update(fields)
            stat_lines = [f"{k} {v}\n" for k, v in values.items() if v is not None]
            (scope / "memory.stat").write_text("".join(stat_lines))
            (scope / "memory.current").write_text(str(256 * MIB) + "\n")
            (scope / "memory.swap.current").write_text("0\n")
            reclaim = scope / "memory.reclaim"
            reclaim.write_text("")
            os.chmod(reclaim, 0o200)
        env = os.environ.copy()
        env.update({
            "FAKE_SESSION_ROOT": str(session),
            "XDG_CONFIG_HOME": str(base / "config"),
            "HOME": str(base / "home"),
            "PATH": "/nonexistent",
        })
        env.pop("MEMREDUCT_PROTECT_APPS", None)
        return env

    def run_mode(self, scopes, mode, mutate=None, delay_slow_read=False):
        env = self.make_session(scopes)
        if delay_slow_read:
            env["DELAY_SLOW_SCOPE_READ"] = "1"
        if mutate:
            env.update({
                "MUTATE_KIND": mutate["kind"],
                "MUTATE_SCOPE": mutate["scope"],
                "MUTATE_DELAY_MS": str(mutate.get("delay_ms", 100)),
            })
            if "delta" in mutate:
                env["MUTATE_DELTA"] = str(mutate["delta"])
            if "value" in mutate:
                env["MUTATE_VALUE"] = str(mutate["value"])
        ran = subprocess.run([str(self._bin), mode], env=env,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        values = {}
        for line in ran.stdout.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                values[key] = value
        if values.get("stop") == "pressure_baseline":
            self.skipTest("host pressure is at the baseline ceiling")
        if values.get("stop") == "telemetry_missing":
            self.skipTest("host telemetry is unavailable")
        return values

    def test_dirty_scope_is_skipped_and_cold_scope_is_selected(self):
        v = self.run_mode({
            "app-dirty.App-1.scope": {"file_dirty": 32 * MIB},
            "app-cold.App-2.scope": {"file_dirty": 0},
        }, "run")
        self.assertEqual(v["rc"], "0", v)
        self.assertEqual(v["scopes_scanned"], "2", v)
        self.assertEqual(v["batches"], "1", v)
        batches = json.loads(v["batch_json"])
        self.assertEqual(len(batches), 1)
        self.assertEqual(batches[0]["scope"], "app-cold.App-2.scope")
        self.assertEqual(batches[0]["observed_file_bytes"], 0)
        candidates = json.loads(v["candidate_json"])
        reasons = {c["scope"]: c["reason"] for c in candidates}
        self.assertEqual(reasons["app-dirty.App-1.scope"], "dirty_high")
        self.assertEqual(reasons["app-cold.App-2.scope"], "ok")
        for candidate in candidates:
            for key in ("refault_before_pages", "refault_after_pages",
                        "refault_delta_pages", "refault_window_ms",
                        "refault_rate_bytes_per_s", "refault_ratio_centi"):
                self.assertIn(key, candidate)
        self.assertEqual(v["execution_outcome"], "8", v)
        self.assertEqual(v["accepted"], "0", v)
        self.assertEqual(v["status"], "1", v)

    def test_two_scope_zero_progress_stops_with_partial_status(self):
        v = self.run_mode({
            "app-cold-a.App-1.scope": {"file_dirty": 0},
            "app-cold-b.App-2.scope": {"file_dirty": 0},
        }, "no_progress_two")
        self.assertEqual(v["rc"], "0", v)
        self.assertEqual(v["batches"], "2", v)
        self.assertEqual(v["stop"], "no_progress", v)
        self.assertEqual(v["status"], "1", v)
        self.assertEqual(v["accepted"], "0", v)
        self.assertEqual(v["observed_file"], "0", v)

    def test_lifetime_high_recent_low_refault_is_not_rejected(self):
        scope = "app-long-lived.App-1.scope"
        v = self.run_mode({
            scope: {"workingset_refault_file": 3000000},
        }, "run", mutate={
            "kind": "refault_delta", "scope": scope, "delta": 15,
        })
        self.assertEqual(v["rc"], "0", v)
        self.assertEqual(v["batches"], "1", v)
        batches = json.loads(v["batch_json"])
        self.assertEqual(batches[0]["scope"], scope)
        candidates = json.loads(v["candidate_json"])
        candidate = next(c for c in candidates if c["scope"] == scope)
        self.assertEqual(candidate["reason"], "ok")
        self.assertEqual(candidate["eligible"], 1)
        self.assertEqual(candidate["refault_before_pages"], 3000000)
        self.assertEqual(candidate["refault_after_pages"], 3000015)
        self.assertEqual(candidate["refault_delta_pages"], 15)
        self.assertGreaterEqual(candidate["refault_window_ms"], 250)
        self.assertEqual(candidate["refault_file_pages"], 3000015)
        self.assertLess(candidate["refault_ratio_centi"], 1000)

    def test_post_batch_observation_catches_delayed_refault_and_stops(self):
        scope = "app-delayed-refault.App-1.scope"
        v = self.run_mode({
            scope: {"workingset_refault_file": 1000},
        }, "refault_after_write_two", mutate={
            "kind": "refault_delta", "scope": scope, "delta": 1024,
        })
        self.assertEqual(v["rc"], "0", v)
        self.assertEqual(v["batches"], "1", v)
        self.assertEqual(v["stop"], "refault_high", v)
        batches = json.loads(v["batch_json"])
        self.assertEqual(len(batches), 1)
        self.assertEqual(batches[0]["scope_refault_delta_pages"], 1024)
        self.assertEqual(batches[0]["stop"], "refault_high")
        self.assertGreaterEqual(batches[0]["duration_ms"], 250)

    def test_post_batch_observation_keeps_low_refault_allowed(self):
        scope = "app-low-refault.App-1.scope"
        v = self.run_mode({
            scope: {"workingset_refault_file": 1000},
        }, "refault_after_write_two", mutate={
            "kind": "refault_delta", "scope": scope, "delta": 15,
        })
        self.assertEqual(v["rc"], "0", v)
        self.assertEqual(v["batches"], "1", v)
        self.assertNotEqual(v["stop"], "refault_high", v)
        batches = json.loads(v["batch_json"])
        self.assertEqual(batches[0]["scope_refault_delta_pages"], 15)
        self.assertGreaterEqual(batches[0]["duration_ms"], 250)

    def test_recent_refault_delta_high_is_rejected(self):
        scope = "app-recent-refault.App-1.scope"
        v = self.run_mode({
            scope: {"workingset_refault_file": 1000},
        }, "run", mutate={
            "kind": "refault_delta", "scope": scope, "delta": 4096,
        })
        self.assertEqual(v["rc"], "0", v)
        self.assertEqual(v["batches"], "0", v)
        candidates = json.loads(v["candidate_json"])
        candidate = next(c for c in candidates if c["scope"] == scope)
        self.assertEqual(candidate["reason"], "refault_high")
        self.assertEqual(candidate["eligible"], 0)
        self.assertEqual(candidate["refault_before_pages"], 1000)
        self.assertEqual(candidate["refault_after_pages"], 5096)
        self.assertEqual(candidate["refault_delta_pages"], 4096)
        self.assertGreaterEqual(candidate["refault_window_ms"], 250)
        self.assertGreaterEqual(candidate["refault_ratio_centi"], 1000)
        self.assertIn("reason=refault_high", v["candidate_text"])
        self.assertIn("refault_delta_pages=4096", v["candidate_text"])

    def test_refault_counter_reset_is_unknown(self):
        scope = "app-reset.App-1.scope"
        v = self.run_mode({
            scope: {"workingset_refault_file": 5000},
        }, "run", mutate={
            "kind": "refault_set", "scope": scope, "value": 1000,
        })
        self.assertEqual(v["rc"], "0", v)
        self.assertEqual(v["batches"], "0", v)
        candidates = json.loads(v["candidate_json"])
        candidate = next(c for c in candidates if c["scope"] == scope)
        self.assertEqual(candidate["reason"], "refault_unknown")
        self.assertEqual(candidate["eligible"], 0)
        self.assertEqual(candidate["refault_before_pages"], 5000)
        self.assertEqual(candidate["refault_after_pages"], 1000)
        self.assertEqual(candidate["refault_delta_pages"], -1)
        self.assertGreaterEqual(candidate["refault_window_ms"], 250)

    def test_scope_disappearing_or_replaced_between_samples_is_unknown(self):
        for kind in ("vanish", "replace"):
            scope = "app-window-" + kind + ".App-1.scope"
            v = self.run_mode({
                scope: {"workingset_refault_file": 1000},
            }, "run", mutate={
                "kind": kind, "scope": scope,
            })
            self.assertEqual(v["rc"], "0", v)
            self.assertEqual(v["batches"], "0", v)
            candidates = json.loads(v["candidate_json"])
            candidate = next(c for c in candidates if c["scope"] == scope)
            self.assertEqual(candidate["reason"], "refault_unknown", (kind, candidate))
            self.assertEqual(candidate["eligible"], 0, kind)
            self.assertEqual(candidate["refault_before_pages"], 1000, kind)
            self.assertEqual(candidate["refault_after_pages"], -1, kind)
            self.assertEqual(candidate["refault_delta_pages"], -1, kind)
            self.assertGreaterEqual(candidate["refault_window_ms"], 250, kind)

    def test_missing_refault_field_is_unknown(self):
        scope = "app-no-refault.App-1.scope"
        v = self.run_mode({
            scope: {"workingset_refault_file": None},
        }, "run")
        self.assertEqual(v["rc"], "0", v)
        self.assertEqual(v["batches"], "0", v)
        candidates = json.loads(v["candidate_json"])
        candidate = next(c for c in candidates if c["scope"] == scope)
        self.assertEqual(candidate["reason"], "refault_unknown")
        self.assertEqual(candidate["eligible"], 0)
        self.assertEqual(candidate["refault_before_pages"], -1)
        self.assertEqual(candidate["refault_after_pages"], -1)
        self.assertEqual(candidate["refault_delta_pages"], -1)
        self.assertGreaterEqual(candidate["refault_window_ms"], 250)

    def test_per_scope_refault_window_uses_actual_scope_interval(self):
        slow = "app-slow-window.App-2.scope"
        fast = "app-fast-window.App-1.scope"
        v = self.run_mode({
            fast: {"workingset_refault_file": 0},
            slow: {"workingset_refault_file": 1000},
        }, "run", mutate={
            "kind": "refault_delta", "scope": slow,
            "delta": 1600, "delay_ms": 700,
        }, delay_slow_read=True)
        self.assertEqual(v["rc"], "0", v)
        self.assertEqual(v["scopes_scanned"], "2", v)
        candidates = {c["scope"]: c for c in json.loads(v["candidate_json"])}
        slow_c = candidates[slow]
        self.assertEqual(slow_c["refault_before_pages"], 1000)
        self.assertEqual(slow_c["refault_after_pages"], 2600)
        self.assertEqual(slow_c["refault_delta_pages"], 1600)
        self.assertGreaterEqual(slow_c["refault_window_ms"], 250, slow_c)
        self.assertLess(slow_c["refault_window_ms"], 500, slow_c)
        self.assertGreaterEqual(slow_c["refault_ratio_centi"], 1000, slow_c)
        self.assertEqual(slow_c["reason"], "refault_high", slow_c)
        self.assertEqual(slow_c["eligible"], 0, slow_c)

    def test_missing_active_file_is_telemetry_missing(self):
        scope = "app-no-active.App-1.scope"
        v = self.run_mode({
            scope: {"active_file": -1},
        }, "run")
        self.assertEqual(v["rc"], "0", v)
        self.assertEqual(v["batches"], "0", v)
        candidates = json.loads(v["candidate_json"])
        candidate = next(c for c in candidates if c["scope"] == scope)
        self.assertEqual(candidate["reason"], "telemetry_missing")
        self.assertEqual(candidate["eligible"], 0)
        self.assertEqual(candidate["active_file"], -1)

    def test_huge_refault_counters_do_not_overflow(self):
        scope = "app-huge-lifetime.App-1.scope"
        max_i64 = (1 << 63) - 1
        v = self.run_mode({
            scope: {"workingset_refault_file": max_i64 - 15},
        }, "run", mutate={
            "kind": "refault_set", "scope": scope, "value": max_i64,
        })
        self.assertEqual(v["rc"], "0", v)
        self.assertEqual(v["batches"], "1", v)
        candidates = json.loads(v["candidate_json"])
        candidate = next(c for c in candidates if c["scope"] == scope)
        self.assertEqual(candidate["reason"], "ok")
        self.assertEqual(candidate["refault_before_pages"], max_i64 - 15)
        self.assertEqual(candidate["refault_after_pages"], max_i64)
        self.assertEqual(candidate["refault_delta_pages"], 15)

        scope = "app-huge-delta.App-1.scope"
        v = self.run_mode({
            scope: {"workingset_refault_file": 0},
        }, "run", mutate={
            "kind": "refault_set", "scope": scope, "value": max_i64,
        })
        self.assertEqual(v["rc"], "0", v)
        self.assertEqual(v["batches"], "0", v)
        candidates = json.loads(v["candidate_json"])
        candidate = next(c for c in candidates if c["scope"] == scope)
        self.assertEqual(candidate["reason"], "refault_high")
        self.assertEqual(candidate["refault_delta_pages"], max_i64)
        self.assertGreater(candidate["refault_ratio_centi"], 0)
        self.assertLessEqual(candidate["refault_ratio_centi"], 10000)

    def test_exhausted_candidates_keep_last_selected_reason_and_score(self):
        v = self.run_mode({
            "app-shrink.App-1.scope": {"file_dirty": 0},
        }, "shrink")
        self.assertEqual(v["rc"], "0", v)
        self.assertEqual(v["batches"], "1", v)
        self.assertEqual(v["candidate_reason"], "ok", v)
        self.assertGreater(int(v["candidate_score"]), 0, v)

    def test_missing_metrics_fail_closed_with_telemetry_missing_reason(self):
        v = self.run_mode({
            "app-unknown.App-1.scope": {
                "file_dirty": None,
                "file_writeback": None,
            },
        }, "run")
        self.assertEqual(v["batches"], "0", v)
        self.assertEqual(v["execution_outcome"], "5", v)  # no_request
        self.assertIn(v["stop"], ("no_target", "budget_spent"), v)
        candidates = json.loads(v["candidate_json"])
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["reason"], "telemetry_missing")
        self.assertEqual(candidates[0]["eligible"], 0)

    def test_execution_refault_counter_reset_is_fail_closed(self):
        scope = "app-reset-exec.App-1.scope"
        v = self.run_mode({
            scope: {"workingset_refault_file": 1000},
        }, "reset_on_write")
        self.assertEqual(v["rc"], "0", v)
        self.assertEqual(v["batches"], "1", v)
        self.assertEqual(v["stop"], "refault", v)
        batches = json.loads(v["batch_json"])
        self.assertEqual(len(batches), 1)
        self.assertEqual(batches[0]["scope"], scope)
        self.assertEqual(batches[0]["scope_refault_file_before"], 1000)
        self.assertEqual(batches[0]["scope_refault_file_after"], 100)
        self.assertEqual(batches[0]["scope_refault_delta_pages"], -1)
        self.assertEqual(batches[0]["stop"], "refault")

    def test_scope_disappearing_before_execution_is_scope_gone(self):
        v = self.run_mode({
            "app-gone.App-1.scope": {"file_dirty": 0},
        }, "scope_gone")
        self.assertEqual(v["begin"], "0", v)
        self.assertEqual(v["next"], "1", v)
        self.assertEqual(v["rename"], "0", v)
        self.assertEqual(v["exec"], "0", v)
        self.assertEqual(v["stop"], "scope_gone", v)
        self.assertEqual(v["execution_outcome"], "4", v)  # error
        self.assertEqual(v["batches"], "0", v)
        self.assertEqual(v["status"], "4", v)

    def test_eagain_with_zero_acceptance_is_not_accepted(self):
        v = self.run_mode({
            "app-eagain.App-1.scope": {"file_dirty": 0},
        }, "eagain")
        self.assertEqual(v["batches"], "1", v)
        self.assertEqual(v["requested"], str(32 * MIB), v)
        self.assertEqual(v["accepted"], "0", v)
        self.assertEqual(v["batches_rejected"], "1", v)
        self.assertEqual(v["execution_outcome"], "6", v)  # not_accepted
        batches = json.loads(v["batch_json"])
        self.assertEqual(batches[0]["stop"], "no_cold_pages")
        self.assertEqual(v["stop"], "budget_spent", v)

    def test_protected_dsh_scope_is_not_reclaimed(self):
        v = self.run_mode({
            "dsh-protected.scope": {"file_dirty": 0},
        }, "run")
        self.assertEqual(v["scopes_scanned"], "0", v)
        self.assertEqual(v["batches"], "0", v)
        self.assertEqual(v["candidate_count"], "0", v)
        self.assertEqual(v["execution_outcome"], "5", v)  # no_request
        self.assertIn(v["stop"], ("no_target", "budget_spent"), v)

    def test_cancel_is_reported_as_cancelled_not_refused(self):
        v = self.run_mode({
            "app-cancel.App-1.scope": {"file_dirty": 0},
        }, "cancel")
        self.assertEqual(v["continue"], "0", v)
        self.assertEqual(v["stop"], "cancelled", v)
        self.assertEqual(v["execution_outcome"], "3", v)  # cancelled
        self.assertEqual(v["status"], "2", v)  # stopped
        self.assertEqual(v["batches"], "0", v)


if __name__ == "__main__":
    unittest.main()
