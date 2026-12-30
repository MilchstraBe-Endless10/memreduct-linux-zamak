"""R19-A regression tests for execution accounting vs scope observation.

These drive the real product_clean.c file action against a fake cgroup scope
whose memory.reclaim write succeeds while memory.current either does not move
or moves by less than the requested size.  That is the concurrent-allocation
case: the kernel accepted the write, but the observed scope reduction is zero
or partial.  Execution outcome must stay accepted; measured scope change stays
in observed_file_bytes.
"""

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
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "product_clean.h"
#include "balance_reclaim.h"

static const char *g_session;
static long long g_reduce_bytes;
static int g_remove_current;

const char *mr_bal_exec_session_root(void)
{
    return g_session;
}

static void write_scope_file(const char *name, const char *text)
{
    char path[1024];
    snprintf(path, sizeof path,
             "%s/app.slice/app-test.App-1.scope/%s", g_session, name);
    FILE *f = fopen(path, "w");
    if (f != NULL) {
        fputs(text, f);
        fclose(f);
    }
}

static long hook_write(int fd, const char *text, unsigned long len)
{
    (void)fd;
    if (strncmp(text, "0 ", 2) == 0) return (long)len;
    if (g_remove_current) {
        char path[1024];
        snprintf(path, sizeof path,
                 "%s/app.slice/app-test.App-1.scope/memory.current",
                 g_session);
        (void)unlink(path);
    }
    if (g_reduce_bytes > 0) {
        long long current = 256LL * 1024 * 1024 - g_reduce_bytes;
        long long file = 128LL * 1024 * 1024 - g_reduce_bytes;
        char buf[256];
        snprintf(buf, sizeof buf, "%lld\n", current);
        write_scope_file("memory.current", buf);
        snprintf(buf, sizeof buf,
                 "anon 0\nfile %lld\ninactive_file %lld\nactive_file 0\n"
                 "file_dirty 0\nfile_writeback 0\n"
                 "inactive_anon 0\nactive_anon 0\n"
                 "workingset_refault_file 0\nworkingset_refault_anon 0\n",
                 file, file);
        write_scope_file("memory.stat", buf);
    }
    return (long)len;
}

int main(void)
{
    g_session = getenv("FAKE_SESSION_ROOT");
    if (g_session == NULL || g_session[0] == '\0') return 2;
    const char *reduce = getenv("FAKE_REDUCE_BYTES");
    if (reduce != NULL) g_reduce_bytes = atoll(reduce);
    const char *remove_current = getenv("FAKE_REMOVE_CURRENT");
    g_remove_current = remove_current != NULL && remove_current[0] != '\0';
    mr_bal_set_write_hook(hook_write);

    struct mr_pc_config cfg;
    mr_pc_config_default(&cfg);
    cfg.mode = MR_PC_QUICK;
    cfg.max_request_bytes = 32ull * 1024 * 1024;
    cfg.max_batches = 1;
    cfg.settle_ms = 0;
    cfg.allow_anon = 0;
    cfg.target_kind = MR_PC_TARGET_NONE;
    cfg.target_bytes = 0;

    struct mr_pc_result_v2 r;
    memset(&r, 0, sizeof r);
    int rc = mr_pc_run_v2(&cfg, &r);
    printf("rc=%d\n", rc);
    printf("status=%d\n", r.status);
    printf("batches=%llu\n", (unsigned long long)r.batches);
    printf("requested=%llu\n", (unsigned long long)r.requested_bytes);
    printf("accepted=%llu\n", (unsigned long long)r.accepted_bytes);
    printf("observed_file=%llu\n", (unsigned long long)r.observed_file_bytes);
    printf("observed_anon=%llu\n", (unsigned long long)r.observed_anon_bytes);
    printf("batches_rejected=%lld\n", (long long)r.batches_rejected);
    printf("execution_outcome=%d\n", r.execution_outcome);
    printf("execution_outcome_name=%s\n", r.execution_outcome_name);
    printf("stop=%s\n", r.stop);
    return 0;
}
'''


class R19ExecutionAccountingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not os.path.exists("/proc/meminfo"):
            raise unittest.SkipTest("/proc/meminfo is unavailable")
        if shutil.which("cc") is None:
            raise unittest.SkipTest("no C compiler")
        cls._tmp = tempfile.TemporaryDirectory(prefix="r19-exec-accounting-")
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

    def make_session(self, reduce_bytes, remove_current=False):
        base = pathlib.Path(tempfile.mkdtemp(prefix="session-",
                                             dir=self._tmp.name))
        session = base / "session"
        scope = session / "app.slice" / "app-test.App-1.scope"
        scope.mkdir(parents=True)
        (scope / "memory.current").write_text(str(256 * MIB) + "\n")
        (scope / "memory.stat").write_text(
            "anon 0\n"
            f"file {128 * MIB}\n"
            f"inactive_file {128 * MIB}\n"
            "active_file 0\n"
            "file_dirty 0\n"
            "file_writeback 0\n"
            "inactive_anon 0\n"
            "active_anon 0\n"
            "workingset_refault_file 0\n"
            "workingset_refault_anon 0\n"
        )
        (scope / "memory.swap.current").write_text("0\n")
        reclaim = scope / "memory.reclaim"
        reclaim.write_text("")
        os.chmod(reclaim, 0o200)
        env = os.environ.copy()
        env.update({
            "FAKE_SESSION_ROOT": str(session),
            "FAKE_REDUCE_BYTES": str(reduce_bytes),
            "XDG_CONFIG_HOME": str(base / "config"),
            "HOME": str(base / "home"),
            "PATH": "/nonexistent",
        })
        if remove_current:
            env["FAKE_REMOVE_CURRENT"] = "1"
        env.pop("MEMREDUCT_PROTECT_APPS", None)
        return env

    def run_case(self, reduce_bytes, remove_current=False):
        env = self.make_session(reduce_bytes, remove_current=remove_current)
        ran = subprocess.run([str(self._bin)], env=env, capture_output=True,
                             text=True, timeout=60)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        values = {}
        for line in ran.stdout.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                values[key] = value
        if values.get("stop") == "pressure_baseline":
            self.skipTest("host pressure is at the baseline ceiling")
        if values.get("stop") == "telemetry_missing" and not remove_current:
            self.skipTest("host telemetry is unavailable")
        return values

    def assert_accepted_despite_observation(self, reduce_bytes,
                                            expected_status):
        v = self.run_case(reduce_bytes)
        self.assertEqual(v["rc"], "0", v)
        self.assertEqual(v["batches"], "1", v)
        self.assertEqual(v["requested"], str(32 * MIB), v)
        self.assertEqual(v["accepted"], str(reduce_bytes),
                         "accepted_bytes remains the backend's measured "
                         "reduction, not an overstatement of the request")
        self.assertEqual(v["observed_file"], str(reduce_bytes), v)
        self.assertEqual(v["batches_rejected"], "0", v)
        self.assertEqual(v["execution_outcome"], "8", v)
        self.assertEqual(v["execution_outcome_name"], "accepted", v)
        self.assertEqual(v["status"], expected_status, v)

    def test_successful_write_with_zero_observed_reduction_is_accepted(self):
        self.assert_accepted_despite_observation(0, "1")

    def test_successful_write_with_partial_observed_reduction_is_accepted(self):
        self.assert_accepted_despite_observation(16 * MIB, "0")

    def test_unreadable_memory_current_is_telemetry_missing(self):
        v = self.run_case(0, remove_current=True)
        self.assertEqual(v["rc"], "0", v)
        self.assertEqual(v["batches"], "1", v)
        self.assertEqual(v["accepted"], "0", v)
        self.assertEqual(v["observed_file"], "0", v)
        self.assertEqual(v["execution_outcome"], "2", v)
        self.assertEqual(v["execution_outcome_name"], "telemetry_missing", v)
        self.assertEqual(v["stop"], "telemetry_missing", v)
        self.assertEqual(v["status"], "1", v)


if __name__ == "__main__":
    unittest.main()
