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
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "product_clean.h"
#include "balance_reclaim.h"

static const char *g_session;
static int g_eagain;
static int g_shrink;

const char *mr_bal_exec_session_root(void)
{
    return g_session;
}

static long hook_write(int fd, const char *text, unsigned long len)
{
    (void)fd;
    if (strncmp(text, "0 ", 2) == 0) return (long)len;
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
    mr_bal_set_write_hook(hook_write);
    struct mr_pc_config cfg;
    fill_config(&cfg);
    if (g_shrink) {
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
    struct mr_pc_result_v2 r;
    memset(&r, 0, sizeof r);
    int rc = mr_pc_run_v2(&cfg, &r);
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
                  "-pedantic", "-I", str(NATIVE)]
        subprocess.run(
            common + ["-Dmr_bal_exec_session_root=mr_bal_exec_session_root_real",
                      "-c", str(NATIVE / "balance_exec.c"),
                      "-o", str(exec_obj)],
            check=True, capture_output=True, text=True,
        )
        subprocess.run(
            common + [str(src), str(NATIVE / "product_clean.c"),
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

    def run_mode(self, scopes, mode):
        env = self.make_session(scopes)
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
        self.assertEqual(v["execution_outcome"], "8", v)
        self.assertEqual(v["accepted"], "0", v)

    def test_kernel_refault_page_count_is_normalized_to_bytes(self):
        page_size = os.sysconf("SC_PAGE_SIZE")
        refault_pages = (128 * MIB) // page_size
        v = self.run_mode({
            "app-refault.App-1.scope": {
                "workingset_refault_file": refault_pages,
            },
            "app-cold.App-2.scope": {"workingset_refault_file": 0},
        }, "run")
        self.assertEqual(v["rc"], "0", v)
        self.assertEqual(v["batches"], "1", v)
        batches = json.loads(v["batch_json"])
        self.assertEqual(batches[0]["scope"], "app-cold.App-2.scope")
        candidates = json.loads(v["candidate_json"])
        reasons = {c["scope"]: c["reason"] for c in candidates}
        self.assertEqual(reasons["app-refault.App-1.scope"], "refault_high")
        self.assertEqual(reasons["app-cold.App-2.scope"], "ok")
        refault_candidate = next(
            c for c in candidates if c["scope"] == "app-refault.App-1.scope")
        self.assertEqual(refault_candidate["refault_file_pages"], refault_pages)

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
