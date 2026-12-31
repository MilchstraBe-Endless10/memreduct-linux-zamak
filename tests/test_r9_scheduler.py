"""R9 Agent C / R9.2: unified scheduler tests (ASan + UBSan).

The scheduler is compiled with a C harness under AddressSanitizer and
UndefinedBehaviorSanitizer and driven against fake cgroup / proc trees plus
REAL Unix sockets for the cooperative path. Covers:
- mechanism selection (file-first vs slab-aware estimate);
- active-workset protection refusal, absolute PSI ceiling refusal;
- empty scope list = NO_CANDIDATE; leaf-only .scope enumeration;
- requested != accepted != app_returned accounting;
- cooperative NULL-target crash regression (real socket + zero file-first
  candidates) and explicit single-target selection (never broadcast);
- unauthorized / stale / wrong-scope / ghost-app sockets cannot trigger TRIM;
- fail-closed + consistent stop/accepted fields on execution failures;
- cooldown genuinely persisted across rounds (caller state and default);
- real post-operation PSI/MemAvailable sampling, no copied before-values;
- request-acceptance wording is not called physical reclaim yield;
- global-slab / pagecache default gates remain closed;
- user-readable stop texts (zh/en).
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NATIVE = os.path.join(ROOT, "native")

HARNESS = r'''
#define _POSIX_C_SOURCE 200809L
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "scheduler.h"

static void print_result(const struct mr_sched_result *res) {
    const char *zh = mr_sched_stop_text(res->stop, 1);
    const char *en = mr_sched_stop_text(res->stop, 0);
    printf("{\"status\":%lld,\"stop\":%lld,\"mech\":%lld,\"scope\":\"%s\","
           "\"requested\":%lld,\"accepted\":%lld,\"app_returned\":%lld,"
           "\"mem_before\":%lld,\"mem_after\":%lld,\"mem_after_valid\":%u,"
           "\"psi_before\":%u,\"psi_after\":%u,\"psi_after_valid\":%u,"
           "\"stop_zh\":\"%s\",\"stop_en\":\"%s\"}\n",
           (long long)res->status, (long long)res->stop,
           (long long)res->mechanism, res->scope,
           (long long)res->requested_bytes, (long long)res->accepted_bytes,
           (long long)res->app_returned_bytes,
           (long long)res->mem_available_before,
           (long long)res->mem_available_after,
           (unsigned)res->mem_available_after_valid,
           res->psi_before_centi, res->psi_after_centi,
           (unsigned)res->psi_after_valid, zh, en);
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    if (!strcmp(argv[1], "defaults")) {
        struct mr_sched_config cfg;
        mr_sched_config_default(&cfg);
        printf("min_accept=%u slab_enabled=%d cooldown=%llu psi_stop=%u psi_rise=%u coop=%d\n",
               cfg.min_accept_percent, cfg.slab_enabled,
               (unsigned long long)cfg.cooldown_ms,
               cfg.psi_stop_centi, cfg.psi_rise_stop_centi,
               cfg.coop_enabled);
        return 0;
    }
    if (!strcmp(argv[1], "gates")) {
        printf("%d %d\n", mr_sched_gate_global_slab(),
               mr_sched_gate_global_pagecache());
        return 0;
    }
    if (!strcmp(argv[1], "stop-text")) {
        if (argc < 3) return 2;
        long long stop = strtoll(argv[2], NULL, 10);
        printf("%s\n%s\n", mr_sched_stop_text(stop, 1),
               mr_sched_stop_text(stop, 0));
        return 0;
    }
    if (!strcmp(argv[1], "read-scope")) {
        if (argc < 3) return 2;
        struct mr_sched_scope sc;
        memset(&sc, 0x5a, sizeof(sc));
        if (mr_sched_read_scope(argv[2], &sc) != 0) {
            printf("read-fail\n");
            return 6;
        }
        printf("%s %lld %lld %lld %lld %lld %llu\n", sc.name,
               (long long)sc.file_bytes, (long long)sc.active_file,
               (long long)sc.inactive_file,
               (long long)sc.slab_reclaimable, (long long)sc.anon_bytes,
               (unsigned long long)sc.cooldown_until_ms);
        return 0;
    }
    if (!strcmp(argv[1], "estimate")) {
        if (argc < 3) return 2;
        struct mr_sched_scope sc;
        if (mr_sched_read_scope(argv[2], &sc) != 0) {
            printf("read-fail\n");
            return 6;
        }
        struct mr_sched_config cfg;
        mr_sched_config_default(&cfg);
        printf("%lld %lld\n",
               (long long)mr_sched_estimate_scope_file_first(&sc, &cfg),
               (long long)mr_sched_estimate_scope_slab(&sc, &cfg));
        return 0;
    }
    if (!strcmp(argv[1], "scopes-count")) {
        if (argc < 4) return 2;
        struct mr_sched_config cfg;
        mr_sched_config_default(&cfg);
        cfg.sys_root = argv[2];
        struct mr_sched_scope scopes[64];
        int n = mr_sched_scopes(cfg.sys_root,
                                strtoull(argv[3], NULL, 10), scopes, 64);
        printf("%d", n);
        for (int i = 0; i < n; i++) printf(" %s", scopes[i].name);
        printf("\n");
        return 0;
    }
    if (!strcmp(argv[1], "round")) {
        if (argc < 14) return 2;
        struct mr_sched_config cfg;
        mr_sched_config_default(&cfg);
        cfg.sys_root = argv[2];
        cfg.proc_root = argv[3];
        cfg.cooldown_ms = strtoull(argv[8], NULL, 10);
        cfg.min_accept_percent = (uint32_t)strtoul(argv[9], NULL, 10);
        cfg.slab_enabled = atoi(argv[10]);
        cfg.coop_socket_dir = strcmp(argv[11], "-") ? argv[11] : NULL;
        /* argv[14] optional: cooperative policy gate (default 0 = off) */
        cfg.coop_enabled = (argc > 14) ? atoi(argv[14]) : 0;
        struct mr_sched_evidence ev;
        memset(&ev, 0, sizeof(ev));
        ev.user_uid = strtoull(argv[4], NULL, 10);
        ev.mem_available = strtoull(argv[5], NULL, 10) * 1024ull;
        ev.psi_some_centi = (uint32_t)strtoul(argv[6], NULL, 10);
        ev.now_ms = strtoull(argv[7], NULL, 10);
        int repeat = atoi(argv[13]);
        if (repeat <= 0) repeat = 1;
        struct mr_sched_state state;
        mr_sched_state_init(&state);
        for (int i = 0; i < repeat; i++) {
            struct mr_sched_result res;
            if (!strcmp(argv[12], "state"))
                mr_sched_round_with_state(&cfg, &ev, &state, &res);
            else if (!strcmp(argv[12], "null"))
                mr_sched_round_with_state(&cfg, &ev, NULL, &res);
            else
                mr_sched_round(&cfg, &ev, &res);
            print_result(&res);
        }
        return 0;
    }
    if (!strcmp(argv[1], "execute-coop-null")) {
        if (argc < 6) return 2;
        struct mr_sched_config cfg;
        mr_sched_config_default(&cfg);
        cfg.sys_root = argv[2];
        cfg.proc_root = argv[3];
        cfg.coop_socket_dir = argv[5];
        unsigned long long uid = strtoull(argv[4], NULL, 10);
        int64_t a1 = -99, a2 = -99;
        int64_t r1 = mr_sched_execute_app_coop(NULL, &cfg, uid, 0, &a1);
        struct mr_sched_scope empty;
        memset(&empty, 0, sizeof(empty));
        int64_t r2 = mr_sched_execute_app_coop(&empty, &cfg, uid, 0, &a2);
        printf("%lld %lld %lld %lld\n", (long long)r1, (long long)a1,
               (long long)r2, (long long)a2);
        return 0;
    }
    if (!strcmp(argv[1], "execute-coop-gate")) {
        if (argc < 8) return 2;
        struct mr_sched_config cfg;
        mr_sched_config_default(&cfg);
        cfg.sys_root = argv[2];
        cfg.proc_root = argv[3];
        cfg.coop_socket_dir = argv[5];
        cfg.coop_enabled = atoi(argv[6]);
        unsigned long long uid = strtoull(argv[4], NULL, 10);
        struct mr_sched_scope sc;
        memset(&sc, 0, sizeof(sc));
        snprintf(sc.name, sizeof(sc.name), "%s", argv[7]);
        int64_t acc = -99;
        int64_t r = mr_sched_execute_app_coop(&sc, &cfg, uid, 0, &acc);
        printf("%lld %lld\n", (long long)r, (long long)acc);
        return 0;
    }
    return 9;
}
'''

SERVER_SOURCE = r'''
import os, socket, sys
sock_path, mode, counter_path = sys.argv[1], sys.argv[2], sys.argv[3]
srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
if os.path.exists(sock_path):
    os.unlink(sock_path)
srv.bind(sock_path)
srv.listen(8)
print(f"READY {os.getpid()}", flush=True)
while True:
    conn, _ = srv.accept()
    try:
        data = b""
        try:
            data = conn.recv(64)
        except OSError:
            pass
        if b"TRIM" in data:
            with open(counter_path, "a") as f:
                f.write("TRIM\n")
            if mode == "normal":
                conn.sendall(b"TRIMMED 1048576\n")
            elif mode == "swapped":
                conn.sendall(b"SWAPPED 1048576\n")
            elif mode == "unsupported":
                conn.sendall(b"UNSUPPORTED\n")
            else:
                conn.sendall(b"garbage\n")
    except OSError:
        pass
    finally:
        conn.close()
'''


def uid_value():
    return os.geteuid()


class SchedulerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_build = tempfile.mkdtemp(prefix="r9-sched-build-")
        csrc = os.path.join(cls.tmp_build, "harness.c")
        with open(csrc, "w") as f:
            f.write(HARNESS)
        cls.bin = os.path.join(cls.tmp_build, "r9-sched-test")
        cmd = ["cc", "-std=c11", "-Wall", "-Wextra", "-g", "-O1",
               "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
               "-I", NATIVE, "-o", cls.bin, csrc,
               os.path.join(NATIVE, "scheduler.c"),
               os.path.join(NATIVE, "anon_reclaim.c"),
               os.path.join(NATIVE, "app_coop.c"),
               os.path.join(NATIVE, "balance_reclaim.c"),
               os.path.join(NATIVE, "balance_policy.c"),
               os.path.join(NATIVE, "balance_snapshot.c"),
               os.path.join(NATIVE, "balance_pulse.c"),
               os.path.join(NATIVE, "zram_status.c"), "-lpthread"]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(r.stderr[-4000:])
        cls.env_base = dict(os.environ)
        cls.env_base["ASAN_OPTIONS"] = "detect_leaks=1:halt_on_error=1"
        cls.env_base["UBSAN_OPTIONS"] = "halt_on_error=1:print_stacktrace=1"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp_build, ignore_errors=True)

    def run_bin(self, *args):
        r = subprocess.run([self.bin, *map(str, args)],
                           capture_output=True, text=True, timeout=40,
                           env=self.env_base)
        if r.returncode != 0:
            self.fail(f"harness rc={r.returncode}: {r.stderr}")
        return r.stdout.strip()

    def make_env(self, scopes, after_kib=2_100_000, after_psi_centi=100,
                 with_meminfo=True, with_pressure=True, after_avg300=None):
        """Create a fake /sys cgroup tree and fake /proc tree.

        scopes: list of dicts {name, inactive, active, slab, reclaim=False,
        file=None}
        """
        tmp = tempfile.mkdtemp(prefix="r9-sched-env-")
        self.addCleanup(shutil.rmtree, tmp, True)
        uid = uid_value()
        sysroot = os.path.join(tmp, "sys")
        base = os.path.join(
            sysroot, "fs/cgroup", "user.slice", f"user-{uid}.slice",
            f"user@{uid}.service", "app.slice")
        os.makedirs(base)
        for spec in scopes:
            name = spec["name"]
            d = os.path.join(base, name)
            os.makedirs(d)
            inactive = int(spec.get("inactive", 0))
            active = int(spec.get("active", 0))
            slab = int(spec.get("slab", 0))
            file_bytes = spec.get("file")
            if file_bytes is None:
                file_bytes = inactive + active + slab
            with open(os.path.join(d, "memory.stat"), "w") as f:
                f.write(f"anon 1000\nfile {file_bytes}\n"
                        f"inactive_file {inactive}\nactive_file {active}\n"
                        f"slab_reclaimable {slab}\n")
            if spec.get("reclaim"):
                open(os.path.join(d, "memory.reclaim"), "w").close()
        procroot = os.path.join(tmp, "proc")
        os.makedirs(procroot)
        if with_meminfo:
            with open(os.path.join(procroot, "meminfo"), "w") as f:
                f.write(f"MemAvailable: {after_kib} kB\n")
        if with_pressure:
            os.makedirs(os.path.join(procroot, "pressure"))
            avg10 = after_psi_centi / 100.0
            avg300 = (after_avg300 / 100.0
                      if after_avg300 is not None else avg10)
            with open(os.path.join(procroot, "pressure", "memory"), "w") as f:
                f.write(f"some avg10={avg10:.2f} avg60={avg10:.2f} "
                        f"avg300={avg300:.2f} total=0\n"
                        f"full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
        return {"tmp": tmp, "sysroot": sysroot, "procroot": procroot,
                "base": base, "uid": uid}

    def start_server(self, env, scope, mode="normal"):
        coop = os.path.join(env["tmp"], "coop")
        os.makedirs(coop, exist_ok=True)
        os.chmod(coop, 0o700)
        counter = os.path.join(env["tmp"], f"counter-{scope}.txt")
        sock = os.path.join(coop, f"{scope}.sock")
        proc = subprocess.Popen(
            [sys.executable, "-c", SERVER_SOURCE, sock, mode, counter],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self._stop_proc, proc)
        line = proc.stdout.readline().strip()
        if not line.startswith("READY "):
            self.fail(f"fixture server failed: {line!r} {proc.stderr.read()}")
        pid = int(line.split()[1])
        self.write_cgroup(env, pid, scope)
        return {"proc": proc, "pid": pid, "scope": scope, "coop": coop,
                "counter": counter, "sock": sock}

    def write_cgroup(self, env, pid, scope, uid=None):
        if uid is None:
            uid = env["uid"]
        d = os.path.join(env["procroot"], str(pid))
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "cgroup"), "w") as f:
            f.write(f"0::/user.slice/user-{uid}.slice/user@{uid}.service/"
                    f"app.slice/{scope}\n")

    @staticmethod
    def _stop_proc(proc):
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        for stream in (proc.stdout, proc.stderr):
            try:
                stream.close()
            except Exception:
                pass

    def trim_count(self, env, scope_or_counter):
        if isinstance(scope_or_counter, str) and os.path.sep in scope_or_counter:
            path = scope_or_counter
        else:
            path = os.path.join(env["tmp"], f"counter-{scope_or_counter}.txt")
        try:
            with open(path) as f:
                return f.read().count("TRIM")
        except FileNotFoundError:
            return 0

    def run_round(self, env, avail_kib=2_000_000, psi=100, now_ms=1000,
                  cooldown_ms=300000, min_accept=20, slab_enabled=0,
                  coop_dir=None, state_mode="state", repeat=1,
                  coop_enabled=None):
        # coop_enabled=None keeps the legacy behavior of the coop tests:
        # passing a coop_dir implies the operator opted in. Explicit True/False
        # overrides it so gate tests can pair sockets with a disabled gate.
        if coop_enabled is None:
            coop_enabled = 1 if coop_dir else 0
        args = [self.bin, "round", env["sysroot"], env["procroot"],
                env["uid"], avail_kib, psi, now_ms, cooldown_ms,
                min_accept, slab_enabled, coop_dir or "-", state_mode, repeat,
                coop_enabled]
        r = subprocess.run([str(a) for a in args], capture_output=True,
                           text=True, timeout=40, env=self.env_base)
        if r.returncode != 0:
            self.fail(f"harness rc={r.returncode}: {r.stderr}")
        return [json.loads(line) for line in r.stdout.strip().splitlines()]

    # --- basic decision logic -------------------------------------------------
    def test_defaults_keep_slab_opt_in_and_gates_closed(self):
        out = self.run_bin("defaults")
        fields = dict(kv.split("=") for kv in out.split())
        self.assertEqual(fields["min_accept"], "20")
        self.assertEqual(fields["slab_enabled"], "0")
        self.assertEqual(fields["coop"], "0")  # cooperative default-off
        self.assertEqual(self.run_bin("gates"), "0 0")

    def test_estimates_file_first_and_slab(self):
        env = self.make_env([{"name": "app-test.scope",
                              "inactive": 300_000_000,
                              "active": 40_000_000,
                              "slab": 50_000_000}])
        scope_dir = os.path.join(env["base"], "app-test.scope")
        ff, slab = map(int, self.run_bin("estimate", scope_dir).split())
        self.assertEqual(ff, 300_000_000)
        self.assertEqual(slab, 300_000_000 + 25_000_000)

    def test_read_scope_zero_initializes_absent_fields(self):
        env = self.make_env([{"name": "app-sparse.scope"}])
        scope_dir = os.path.join(env["base"], "app-sparse.scope")
        # overwrite with only one key; all other fields must be 0, not stack junk
        with open(os.path.join(scope_dir, "memory.stat"), "w") as f:
            f.write("file 123\n")
        parts = self.run_bin("read-scope", scope_dir).split()
        self.assertEqual(parts[0], "app-sparse.scope")
        self.assertEqual(parts[1:], ["123", "0", "0", "0", "0", "0"])

    def test_leaf_only_scopes_skip_slice_parents(self):
        env = self.make_env([
            {"name": "app-parent.slice", "inactive": 10_000_000},
            {"name": "app-test.scope", "inactive": 10_000_000},
        ])
        out = self.run_bin("scopes-count", env["sysroot"], env["uid"])
        parts = out.split()
        self.assertEqual(parts[0], "1")
        self.assertEqual(parts[1], "app-test.scope")

    def test_active_workset_is_protected(self):
        env = self.make_env([{"name": "app-test.scope",
                              "inactive": 10_000_000,
                              "active": 800_000_000, "reclaim": True}])
        res = self.run_round(env)[0]
        self.assertEqual(res["mech"], 0)
        self.assertEqual(res["status"], 2)
        self.assertEqual(res["stop"], 2)  # NO_CANDIDATE

    def test_absolute_psi_ceiling_refuses(self):
        env = self.make_env([{"name": "app-test.scope",
                              "inactive": 300_000_000, "reclaim": True}])
        res = self.run_round(env, psi=5000)[0]
        self.assertEqual(res["status"], 3)
        self.assertEqual(res["stop"], 5)  # PRESSURE_WORSE
        self.assertEqual(res["mech"], 0)
        self.assertEqual(res["mem_after"], -1)
        self.assertEqual(res["mem_after_valid"], 0)

    def test_empty_scope_tree_reports_no_candidate(self):
        env = self.make_env([])
        res = self.run_round(env)[0]
        self.assertEqual(res["mech"], 0)
        self.assertEqual(res["status"], 2)
        self.assertEqual(res["stop"], 2)

    # --- P0 NULL fix: cooperative target selection ---------------------------
    def test_no_file_first_candidate_with_real_socket_selects_one_scope(self):
        # Two apps with no file-first candidate and two REAL authorized
        # cooperative sockets: the scheduler must explicitly select ONE
        # enumerated target (app-a.scope), not dereference NULL and not
        # broadcast TRIM to the other app.
        env = self.make_env([
            {"name": "app-a.scope", "inactive": 0, "active": 0, "slab": 0},
            {"name": "app-b.scope", "inactive": 0, "active": 0, "slab": 0},
        ], after_kib=2_100_000, after_psi_centi=100)
        a = self.start_server(env, "app-a.scope", "normal")
        b = self.start_server(env, "app-b.scope", "normal")
        res = self.run_round(env, coop_dir=a["coop"])[0]
        self.assertEqual(res["mech"], 3)  # APP_COOP
        self.assertEqual(res["scope"], "app-a.scope")
        self.assertEqual(res["status"], 0)
        self.assertEqual(res["stop"], 0)
        self.assertEqual(res["requested"], 0)
        self.assertEqual(res["accepted"], 0)  # app bytes are not kernel accepted
        self.assertEqual(res["app_returned"], 1048576)
        self.assertEqual(self.trim_count(env, "app-a.scope"), 1)
        self.assertEqual(self.trim_count(env, "app-b.scope"), 0)
        self.assertEqual(res["mem_after"], 2_100_000 * 1024)
        self.assertEqual(res["mem_after_valid"], 1)
        self.assertEqual(res["psi_after"], 100)
        self.assertEqual(res["psi_after_valid"], 1)
        self.assertNotEqual(res["mem_after"], res["mem_before"])

    def test_coop_gate_default_off_blocks_round_and_execute(self):
        # R10 Task B: the cooperative channel is default-off. Even with a
        # real authorized socket present, the round must not probe it and
        # the direct executor must refuse; the fixture counter proves no
        # TRIM was ever sent on the wire.
        env = self.make_env([{"name": "app-a.scope",
                              "inactive": 0, "active": 0, "slab": 0}],
                            after_kib=2_100_000, after_psi_centi=100)
        srv = self.start_server(env, "app-a.scope", "normal")
        res = self.run_round(env, coop_dir=srv["coop"], coop_enabled=0)[0]
        self.assertEqual(res["mech"], 0)
        self.assertEqual(res["status"], 2)
        self.assertEqual(res["stop"], 2)  # NO_CANDIDATE
        self.assertEqual(self.trim_count(env, "app-a.scope"), 0)
        # defense in depth: direct executor call also refuses when gated off
        out_off = self.run_bin("execute-coop-gate", env["sysroot"],
                               env["procroot"], env["uid"], srv["coop"],
                               "0", "app-a.scope")
        # refused (-1) and zero accepted: the executor clears out_accepted
        # before the gate check, so a gated-off call can never report bytes
        self.assertEqual(out_off, "-1 0")
        self.assertEqual(self.trim_count(env, "app-a.scope"), 0)
        # the identical call with the gate enabled reaches the endpoint
        out_on = self.run_bin("execute-coop-gate", env["sysroot"],
                              env["procroot"], env["uid"], srv["coop"],
                              "1", "app-a.scope")
        self.assertEqual(out_on, "1048576 1048576")
        self.assertEqual(self.trim_count(env, "app-a.scope"), 1)

    def test_unauthorized_stale_and_ghost_sockets_never_trigger_cleanup(self):
        # 1) listener exists on the right filename but belongs to another cgroup
        env = self.make_env([{"name": "app-a.scope"}])
        ghost = self.start_server(env, "app-a.scope", "normal")
        self.write_cgroup(env, ghost["pid"], "app-other.scope")
        res = self.run_round(env, coop_dir=ghost["coop"])[0]
        self.assertEqual(res["mech"], 0)
        self.assertEqual(res["status"], 2)
        self.assertEqual(res["stop"], 2)
        self.assertEqual(self.trim_count(env, "app-a.scope"), 0)

        # 2) leftover socket file (no listener)
        env2 = self.make_env([{"name": "app-a.scope"}])
        coop = os.path.join(env2["tmp"], "coop")
        os.mkdir(coop)
        os.chmod(coop, 0o700)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(os.path.join(coop, "app-a.scope.sock"))
        s.close()
        res2 = self.run_round(env2, coop_dir=coop)[0]
        self.assertEqual(res2["mech"], 0)
        self.assertEqual(res2["stop"], 2)

        # 3) authorized socket for a scope NOT in the enumerated cgroup tree:
        # must not expand the target to another app.
        env3 = self.make_env([{"name": "app-a.scope"}])
        ghost3 = self.start_server(env3, "app-ghost.scope", "normal")
        res3 = self.run_round(env3, coop_dir=ghost3["coop"])[0]
        self.assertEqual(res3["mech"], 0)
        self.assertEqual(res3["stop"], 2)
        self.assertEqual(self.trim_count(env3, "app-ghost.scope"), 0)

    def test_null_scope_execute_is_failsafe(self):
        env = self.make_env([])
        out = self.run_bin("execute-coop-null", env["sysroot"],
                           env["procroot"], env["uid"], env["tmp"])
        self.assertEqual(out, "-1 0 -1 0")

    def test_coop_failure_reply_has_consistent_stop_and_accepted(self):
        for mode in ("unsupported", "swapped"):
            with self.subTest(mode=mode):
                env = self.make_env([{"name": "app-a.scope"}])
                srv = self.start_server(env, "app-a.scope", mode)
                res = self.run_round(env, coop_dir=srv["coop"])[0]
                self.assertEqual(res["mech"], 3)
                self.assertEqual(res["status"], 2)
                self.assertEqual(res["stop"], 7)  # APP_UNSUPPORTED
                self.assertEqual(res["accepted"], 0)
                self.assertEqual(res["app_returned"], 0)
                self.assertEqual(res["requested"], 0)
                self.assertEqual(res["mem_after"], -1)
                self.assertEqual(res["mem_after_valid"], 0)
                self.assertEqual(self.trim_count(env, "app-a.scope"), 1)

    def test_scope_execution_failure_has_consistent_fields(self):
        # memory.stat exists (candidate) but memory.reclaim is absent, so the
        # scope executor refuses; accepted/stop must stay consistent.
        env = self.make_env([{"name": "app-fail.scope",
                              "inactive": 100_000_000, "active": 1_000,
                              "reclaim": False}])
        res = self.run_round(env)[0]
        self.assertEqual(res["mech"], 1)
        self.assertEqual(res["scope"], "app-fail.scope")
        self.assertEqual(res["status"], 2)
        self.assertEqual(res["stop"], 2)  # NO_CANDIDATE
        self.assertEqual(res["accepted"], 0)
        self.assertEqual(res["app_returned"], 0)
        self.assertGreater(res["requested"], 0)
        self.assertEqual(res["mem_after"], -1)
        self.assertEqual(res["mem_after_valid"], 0)

    # --- P1 cooldown / post-op sampling / wording ----------------------------
    def test_cooldown_persists_across_rounds(self):
        for state_mode in ("state", "static"):
            with self.subTest(state_mode=state_mode):
                env = self.make_env([{"name": "app-a.scope"}])
                srv = self.start_server(env, "app-a.scope", "normal")
                results = self.run_round(env, coop_dir=srv["coop"],
                                         now_ms=1000, cooldown_ms=300000,
                                         state_mode=state_mode, repeat=2)
                self.assertEqual(results[0]["mech"], 3)
                self.assertEqual(results[0]["status"], 0)
                self.assertEqual(results[1]["mech"], 0)
                self.assertEqual(results[1]["status"], 2)
                self.assertEqual(results[1]["stop"], 6)  # COOLDOWN
                self.assertEqual(self.trim_count(env, "app-a.scope"), 1)

    def test_post_psi_worsening_stops_with_real_sample(self):
        env = self.make_env([{"name": "app-a.scope"}],
                            after_kib=2_050_000, after_psi_centi=1000)
        srv = self.start_server(env, "app-a.scope", "normal")
        # ev psi=100; post-op sample rises to 1000 (+900 >= 500) -> stop
        res = self.run_round(env, psi=100, coop_dir=srv["coop"])[0]
        self.assertEqual(res["mech"], 3)
        self.assertEqual(res["status"], 1)
        self.assertEqual(res["stop"], 5)  # PRESSURE_WORSE
        self.assertEqual(res["psi_before"], 100)
        self.assertEqual(res["psi_after"], 1000)
        self.assertEqual(res["psi_after_valid"], 1)
        self.assertEqual(res["mem_after"], 2_050_000 * 1024)
        self.assertEqual(res["mem_after_valid"], 1)
        self.assertEqual(res["app_returned"], 1048576)

    def test_missing_proc_telemetry_is_not_fabricated(self):
        env = self.make_env([{"name": "app-a.scope"}],
                            with_meminfo=False, with_pressure=False)
        srv = self.start_server(env, "app-a.scope", "normal")
        res = self.run_round(env, avail_kib=2_000_000,
                             coop_dir=srv["coop"])[0]
        self.assertEqual(res["status"], 0)
        self.assertEqual(res["mem_after"], -1)
        self.assertEqual(res["mem_after_valid"], 0)
        self.assertEqual(res["psi_after"], 0)
        self.assertEqual(res["psi_after_valid"], 0)
        self.assertNotEqual(res["mem_after"], res["mem_before"])

    def test_low_accept_wording_is_not_physical_reclaim_yield(self):
        zh, en = self.run_bin("stop-text", "4").splitlines()
        self.assertIn("接受率", zh)
        self.assertNotIn("实际收益", zh)
        self.assertIn("request acceptance", en.lower())
        self.assertNotIn("yield", en.lower())
        # all stop reasons still have non-empty bilingual text
        for stop in range(0, 8):
            lines = self.run_bin("stop-text", stop).splitlines()
            self.assertEqual(len(lines), 2)
            self.assertTrue(lines[0])
            self.assertTrue(lines[1])


if __name__ == "__main__":
    unittest.main()
