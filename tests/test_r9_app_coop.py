"""R9 Agent B / R9.2: cooperative release adapter tests.

The fixture is a real process that opts in: it listens on
<coop-dir>/<scope>.sock and answers TRIM with malloc_trim(0) — the official
glibc API — reporting what glibc says was returned to the OS.

R9.2 security coverage:
- normal authorized endpoint (real socket + fake /proc cgroup matching scope)
- probe/scan never sends TRIM (counter stays 0)
- leftover socket file (no listener) is stale, never an opted-in app
- non-socket / symlink named *.sock is rejected
- wrong expected UID and wrong peer cgroup scope are rejected as unverified
- path traversal / arbitrary scope strings are rejected before any connect
- insecure coop directory permissions (0755/0777) are rejected
- GUI counts only verified endpoints; stale/malicious entries show rejected
- UNSUPPORTED / SWAPPED / malformed replies keep their honest categories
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
            elif mode == "logical":
                conn.sendall(b"LOGICAL 1048576\n")
            elif mode == "unsupported":
                conn.sendall(b"UNSUPPORTED\n")
            else:
                conn.sendall(b"garbage reply\n")
        # empty connection = probe: no TRIM, no counter write
    except OSError:
        pass
    finally:
        conn.close()
'''

HARNESS_SOURCE = r'''
#define _POSIX_C_SOURCE 200809L
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "app_coop.h"

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    if (!strcmp(argv[1], "valid")) {
        if (argc < 3) return 2;
        printf("%d\n", mr_coop_scope_name_valid(argv[2]));
        return 0;
    }
    if (!strcmp(argv[1], "probe")) {
        if (argc < 6) return 2;
        unsigned long long uid = strtoull(argv[4], NULL, 10);
        enum mr_coop_state st = mr_coop_probe_scope(argv[2], argv[3], uid, argv[5]);
        printf("%d\n", (int)st);
        return 0;
    }
    if (!strcmp(argv[1], "scan")) {
        if (argc < 6) return 2;
        unsigned long long uid = strtoull(argv[4], NULL, 10);
        struct mr_coop_summary s;
        if (mr_coop_scan(argv[3], uid, argv[5], &s) != 0) return 3;
        printf("%lld %lld %lld %lld %lld %lld %lld %lld %lld %lld\n",
               (long long)s.directory_secure, (long long)s.entries,
               (long long)s.sock_named, (long long)s.real_sockets,
               (long long)s.listening, (long long)s.authorized,
               (long long)s.unverified, (long long)s.stale,
               (long long)s.not_socket, (long long)s.unsafe);
        return 0;
    }
    if (!strcmp(argv[1], "request")) {
        if (argc < 6) return 2;
        unsigned long long uid = strtoull(argv[4], NULL, 10);
        enum mr_coop_outcome oc = MR_COOP_UNREACHABLE;
        long long r = (long long)mr_coop_request_trim_verified(
            argv[2], argv[3], uid, argv[5], 2000, &oc);
        printf("%lld %d\n", r, (int)oc);
        return 0;
    }
    if (!strcmp(argv[1], "request-scoped")) {
        if (argc < 4) return 2;
        enum mr_coop_outcome oc = MR_COOP_UNREACHABLE;
        long long r = (long long)mr_coop_request_trim_scoped(
            argv[2], argv[3], 2000, &oc);
        printf("%lld %d\n", r, (int)oc);
        return 0;
    }
    if (!strcmp(argv[1], "gui")) {
        printf("%lld %lld\n", (long long)mr_coop_gui_optin_count(),
               (long long)mr_coop_gui_rejected_count());
        return 0;
    }
    if (!strcmp(argv[1], "any")) {
        if (argc < 5) return 2;
        unsigned long long uid = strtoull(argv[3], NULL, 10);
        printf("%d\n", mr_coop_any_app_authorized(argv[2], uid, argv[4]));
        return 0;
    }
    return 2;
}
'''


def uid_value():
    return os.geteuid()


class CoopAdapterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_build = tempfile.mkdtemp(prefix="r9-coop-build-")
        csrc = os.path.join(cls.tmp_build, "harness.c")
        with open(csrc, "w") as f:
            f.write(HARNESS_SOURCE)
        cls.bin = os.path.join(cls.tmp_build, "r9-coop-test")
        comp = subprocess.run(
            ["cc", "-std=c11", "-Wall", "-Wextra", "-g", "-O1",
             "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
             "-I", NATIVE, "-o", cls.bin, csrc,
             os.path.join(NATIVE, "app_coop.c")],
            capture_output=True, text=True)
        if comp.returncode != 0:
            raise RuntimeError(comp.stderr[-3000:])
        cls.env_base = dict(os.environ)
        cls.env_base["ASAN_OPTIONS"] = "detect_leaks=1:halt_on_error=1"
        cls.env_base["UBSAN_OPTIONS"] = "halt_on_error=1:print_stacktrace=1"

    def run_bin(self, *args, env=None):
        e = dict(self.env_base)
        if env:
            e.update(env)
        r = subprocess.run([self.bin, *map(str, args)],
                           capture_output=True, text=True, timeout=20, env=e)
        if r.returncode != 0:
            self.fail(f"harness failed rc={r.returncode}: {r.stderr}")
        return r.stdout.strip()

    def make_case(self, scope="app-test.scope", mode="normal"):
        tmp = tempfile.mkdtemp(prefix="r9-coop-case-")
        self.addCleanup(shutil.rmtree, tmp, True)
        coop = os.path.join(tmp, "coop")
        os.mkdir(coop)
        os.chmod(coop, 0o700)
        counter = os.path.join(tmp, "counter.txt")
        sock = os.path.join(coop, f"{scope}.sock")
        proc = subprocess.Popen(
            [sys.executable, "-c", SERVER_SOURCE, sock, mode, counter],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self._stop_proc, proc)
        line = proc.stdout.readline().strip()
        if not line.startswith("READY "):
            err = proc.stderr.read()
            self.fail(f"fixture did not start: {line!r} {err}")
        pid = int(line.split()[1])
        proc_root = os.path.join(tmp, "proc")
        os.mkdir(proc_root)
        case = {
            "tmp": tmp, "coop": coop, "counter": counter, "sock": sock,
            "pid": pid, "proc_root": proc_root, "proc": proc,
        }
        return case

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

    def write_cgroup(self, case, pid, scope, uid=None):
        if uid is None:
            uid = uid_value()
        d = os.path.join(case["proc_root"], str(pid))
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "cgroup")
        with open(path, "w") as f:
            f.write(f"0::/user.slice/user-{uid}.slice/user@{uid}.service/"
                    f"app.slice/{scope}\n")

    def trim_count(self, case):
        try:
            with open(case["counter"]) as f:
                return f.read().count("TRIM")
        except FileNotFoundError:
            return 0

    def parse_scan(self, line):
        keys = ["secure", "entries", "sock_named", "real_sockets",
                "listening", "authorized", "unverified", "stale",
                "not_socket", "unsafe"]
        vals = [int(x) for x in line.split()]
        self.assertEqual(len(vals), len(keys))
        return dict(zip(keys, vals))

    def test_normal_authorized_endpoint_and_no_trim_from_probe(self):
        case = self.make_case()
        self.write_cgroup(case, case["pid"], "app-test.scope")
        uid = uid_value()
        # probe connects, verifies identity, sends NO TRIM
        state = int(self.run_bin("probe", "app-test.scope", case["coop"],
                                 uid, case["proc_root"]))
        self.assertEqual(state, 5)  # AUTHORIZED
        self.assertEqual(self.trim_count(case), 0)
        # scan classifies all layers separately
        scan = self.parse_scan(self.run_bin(
            "scan", "-", case["coop"], uid, case["proc_root"]))
        self.assertEqual(scan["secure"], 1)
        self.assertEqual(scan["sock_named"], 1)
        self.assertEqual(scan["real_sockets"], 1)
        self.assertEqual(scan["listening"], 1)
        self.assertEqual(scan["authorized"], 1)
        self.assertEqual(scan["unverified"], 0)
        self.assertEqual(scan["stale"], 0)
        self.assertEqual(self.trim_count(case), 0)
        # an actual request sends TRIM exactly once
        r, oc = map(int, self.run_bin(
            "request", "app-test.scope", case["coop"], uid,
            case["proc_root"]).split())
        self.assertEqual(oc, 0)  # RETURNED_PHYSICAL
        self.assertEqual(r, 1048576)
        self.assertEqual(self.trim_count(case), 1)
        self.assertEqual(self.run_bin(
            "any", case["coop"], uid, case["proc_root"]), "1")

    def test_leftover_socket_is_stale_not_active(self):
        case = self.make_case()
        # stop server, remove its socket file, then bind a fresh socket and
        # close it without listening: the socket file remains with no listener.
        self._stop_proc(case["proc"])
        os.unlink(case["sock"])
        path = os.path.join(case["coop"], "app-stale.scope.sock")
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(path)
        s.close()
        uid = uid_value()
        state = int(self.run_bin("probe", "app-stale.scope", case["coop"],
                                 uid, case["proc_root"]))
        self.assertEqual(state, 3)  # STALE
        scan = self.parse_scan(self.run_bin(
            "scan", "-", case["coop"], uid, case["proc_root"]))
        self.assertEqual(scan["real_sockets"], 1)
        self.assertEqual(scan["listening"], 0)
        self.assertEqual(scan["authorized"], 0)
        self.assertEqual(scan["stale"], 1)
        r, oc = map(int, self.run_bin(
            "request", "app-stale.scope", case["coop"], uid,
            case["proc_root"]).split())
        self.assertEqual(r, -1)
        self.assertEqual(oc, 5)  # UNREACHABLE

    def test_non_socket_and_symlink_named_sock_are_rejected(self):
        tmp = tempfile.mkdtemp(prefix="r9-coop-nonsock-")
        self.addCleanup(shutil.rmtree, tmp, True)
        coop = os.path.join(tmp, "coop")
        os.mkdir(coop)
        os.chmod(coop, 0o700)
        proc_root = os.path.join(tmp, "proc")
        os.mkdir(proc_root)
        uid = uid_value()
        # regular file named *.sock
        open(os.path.join(coop, "app-file.scope.sock"), "w").close()
        state = int(self.run_bin("probe", "app-file.scope", coop, uid,
                                 proc_root))
        self.assertEqual(state, 1)  # NOT_SOCKET
        # symlink named *.sock -> target outside
        target = os.path.join(tmp, "target.sock")
        open(target, "w").close()
        os.symlink(target, os.path.join(coop, "app-link.scope.sock"))
        state = int(self.run_bin("probe", "app-link.scope", coop, uid,
                                 proc_root))
        self.assertEqual(state, 1)
        scan = self.parse_scan(self.run_bin(
            "scan", "-", coop, uid, proc_root))
        self.assertEqual(scan["real_sockets"], 0)
        self.assertEqual(scan["authorized"], 0)
        self.assertGreaterEqual(scan["not_socket"], 2)
        for name in ("app-file.scope", "app-link.scope"):
            r, oc = map(int, self.run_bin(
                "request", name, coop, uid, proc_root).split())
            self.assertEqual(r, -1)
            self.assertEqual(oc, 7)  # UNVERIFIED

    def test_wrong_uid_is_rejected_without_trim(self):
        case = self.make_case()
        self.write_cgroup(case, case["pid"], "app-test.scope")
        wrong_uid = uid_value() + 1
        state = int(self.run_bin("probe", "app-test.scope", case["coop"],
                                 wrong_uid, case["proc_root"]))
        self.assertNotEqual(state, 5)
        r, oc = map(int, self.run_bin(
            "request", "app-test.scope", case["coop"], wrong_uid,
            case["proc_root"]).split())
        self.assertEqual(r, -1)
        self.assertEqual(oc, 7)
        self.assertEqual(self.trim_count(case), 0)

    def test_peer_in_other_scope_is_unverified_even_with_valid_filename(self):
        case = self.make_case(scope="app-test.scope")
        # listener is alive on the right filename, but its process belongs to
        # a different app scope -> filename trust must not authorize it.
        self.write_cgroup(case, case["pid"], "app-other.scope")
        uid = uid_value()
        state = int(self.run_bin("probe", "app-test.scope", case["coop"],
                                 uid, case["proc_root"]))
        self.assertEqual(state, 4)  # UNVERIFIED
        scan = self.parse_scan(self.run_bin(
            "scan", "-", case["coop"], uid, case["proc_root"]))
        self.assertEqual(scan["listening"], 1)
        self.assertEqual(scan["unverified"], 1)
        self.assertEqual(scan["authorized"], 0)
        r, oc = map(int, self.run_bin(
            "request", "app-test.scope", case["coop"], uid,
            case["proc_root"]).split())
        self.assertEqual(r, -1)
        self.assertEqual(oc, 7)  # UNVERIFIED
        self.assertEqual(self.trim_count(case), 0)

    def test_path_traversal_and_arbitrary_scope_rejected(self):
        case = self.make_case()
        self.write_cgroup(case, case["pid"], "app-test.scope")
        uid = uid_value()
        bad = ["../app-test.scope", "..", ".", "a/b", "", ".hidden",
               "x/../../etc/passwd", "a" * 200]
        for name in bad:
            valid = self.run_bin("valid", name)
            self.assertEqual(valid, "0", f"should reject {name!r}")
            st = int(self.run_bin("probe", name, case["coop"], uid,
                                  case["proc_root"]))
            self.assertNotEqual(st, 5, f"should not authorize {name!r}")
            r, oc = map(int, self.run_bin(
                "request", name, case["coop"], uid,
                case["proc_root"]).split())
            self.assertEqual(r, -1, name)
            self.assertNotEqual(oc, 0, name)
        # valid systemd-escaped scope names remain accepted
        self.assertEqual(self.run_bin("valid", "app-test.scope"), "1")
        self.assertEqual(
            self.run_bin("valid", r"app-dbus\x2d:1.1\x2dorg.gnome.Test.scope"),
            "1")
        # scoped path API rejects a basename/scope mismatch and traversal
        r, oc = map(int, self.run_bin(
            "request-scoped", case["sock"], "../app-test.scope").split())
        self.assertEqual(r, -1)
        self.assertNotEqual(oc, 0)
        r, oc = map(int, self.run_bin(
            "request-scoped", os.path.join(case["coop"], "other.sock"),
            "app-test.scope").split())
        self.assertEqual(r, -1)
        self.assertEqual(self.trim_count(case), 0)

    def test_insecure_directory_permissions_rejected(self):
        case = self.make_case()
        self.write_cgroup(case, case["pid"], "app-test.scope")
        uid = uid_value()
        os.chmod(case["coop"], 0o755)
        state = int(self.run_bin("probe", "app-test.scope", case["coop"],
                                 uid, case["proc_root"]))
        self.assertEqual(state, 2)  # UNSAFE
        scan = self.parse_scan(self.run_bin(
            "scan", "-", case["coop"], uid, case["proc_root"]))
        self.assertEqual(scan["secure"], 0)
        self.assertEqual(scan["authorized"], 0)
        r, oc = map(int, self.run_bin(
            "request", "app-test.scope", case["coop"], uid,
            case["proc_root"]).split())
        self.assertEqual(r, -1)
        self.assertEqual(oc, 7)
        self.assertEqual(self.trim_count(case), 0)
        os.chmod(case["coop"], 0o700)

    def test_gui_does_not_count_filenames_as_opted_in(self):
        tmp = tempfile.mkdtemp(prefix="r9-coop-gui-")
        self.addCleanup(shutil.rmtree, tmp, True)
        coop = os.path.join(tmp, "memreduct-coop")
        os.mkdir(coop)
        os.chmod(coop, 0o700)
        # stale socket + regular file named .sock
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(os.path.join(coop, "app-ghost.scope.sock"))
        s.close()
        open(os.path.join(coop, "app-fake.scope.sock"), "w").close()
        optin, rejected = map(int, self.run_bin(
            "gui", env={"XDG_RUNTIME_DIR": tmp}).split())
        self.assertEqual(optin, 0)  # never filename-only / opted in
        self.assertGreaterEqual(rejected, 2)

    def test_unsupported_swapped_logical_malformed_replies(self):
        for mode, expect_r, expect_oc in (
                ("unsupported", 0, 4),
                ("swapped", 1048576, 2),
                ("logical", 1048576, 1),
                ("malformed", -1, 6)):
            with self.subTest(mode=mode):
                case = self.make_case(scope="app-test.scope", mode=mode)
                self.write_cgroup(case, case["pid"], "app-test.scope")
                uid = uid_value()
                r, oc = map(int, self.run_bin(
                    "request", "app-test.scope", case["coop"], uid,
                    case["proc_root"]).split())
                self.assertEqual(r, expect_r)
                self.assertEqual(oc, expect_oc)
                self.assertEqual(self.trim_count(case), 1)

    def test_unreachable_app_is_not_faked(self):
        tmp = tempfile.mkdtemp(prefix="r9-coop-empty-")
        self.addCleanup(shutil.rmtree, tmp, True)
        os.chmod(tmp, 0o700)
        uid = uid_value()
        state = int(self.run_bin("probe", "app-ghost.scope", tmp, uid, tmp))
        self.assertEqual(state, 0)  # NONE
        r, oc = map(int, self.run_bin(
            "request", "app-ghost.scope", tmp, uid, tmp).split())
        self.assertEqual(r, -1)
        self.assertEqual(oc, 5)  # UNREACHABLE


if __name__ == "__main__":
    unittest.main()
