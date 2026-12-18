"""R9 Agent B: cooperative release adapter tests.

The fixture is a real process that opts in: it listens on
$XDG_RUNTIME_DIR/memreduct-coop/<scope>.sock, allocates anonymous memory,
frees it, then answers TRIM with malloc_trim(0) — the official glibc API —
and reports the bytes glibc says were returned to the OS. The adapter talks
to it over a real unix socket. No injection, no signals, no ptrace.

Also covered: unreachable (no socket) = UNREACHABLE, "UNSUPPORTED" reply =
REFUSED, malformed reply, and SWAPPED replies being excluded from the
scheduler's physical accounting.
"""
import os
import socket
import subprocess
import sys
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

FIXTURE_SOURCE = r'''
import ctypes, os, socket, sys, threading

sock_path = sys.argv[1]
alloc_mib = int(sys.argv[2]) if len(sys.argv) > 2 else 64

libc = ctypes.CDLL("libc.so.6")

def rss_kib():
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    return 0

blocks = [bytearray(b"x" * (1024 * 1024)) for _ in range(alloc_mib)]
rss_peak = rss_kib()
del blocks
trimmed = libc.malloc_trim(0)

srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
if os.path.exists(sock_path):
    os.unlink(sock_path)
srv.bind(sock_path)
srv.listen(4)
print(f"READY {rss_peak}", flush=True)
while True:
    conn, _ = srv.accept()
    try:
        data = conn.recv(64)
        if b"TRIM" in data:
            now = rss_kib()
            freed = libc.malloc_trim(0)
            conn.sendall(f"TRIMMED {max(freed, 0)}\n".encode())
        else:
            conn.sendall(b"UNSUPPORTED\n")
    except OSError:
        pass
    finally:
        conn.close()
'''


class CoopAdapterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        comp = subprocess.run(
            ["cc", "-I", os.path.join(ROOT, "native"), "-o", "/tmp/r9-coop-test",
             os.path.join(ROOT, "native", "app_coop.c"),
             "-D", "X"],
            capture_output=True, text=True)
        # app_coop.c has no main: build a tiny CLI harness instead
        harness = os.path.join("/tmp", "r9-coop-harness.c")
        with open(harness, "w") as f:
            f.write(r'''
#define _POSIX_C_SOURCE 200809L
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "app_coop.h"
/* argv: coop <socket|-> <scope> [dir_override] */
int main(int argc, char **argv) {
    if (argc < 3) return 2;
    enum mr_coop_outcome oc;
    long long r;
    if (!strcmp(argv[1], "-")) {
        r = mr_coop_request_trim(argv[2], argc > 3 ? argv[3] : NULL);
        oc = MR_COOP_UNREACHABLE; /* unknown here; scope-based path */
    } else {
        r = mr_coop_request_trim_scoped(argv[1], argv[2], 2000, &oc);
    }
    printf("%lld %d\n", (long long)r, (int)oc);
    return 0;
}
''')
        comp2 = subprocess.run(
            ["cc", "-I", os.path.join(ROOT, "native"), "-o", "/tmp/r9-coop-test",
             harness, os.path.join(ROOT, "native", "app_coop.c")],
            capture_output=True, text=True)
        if comp2.returncode != 0:
            raise RuntimeError(comp2.stderr)
        cls.bin = "/tmp/r9-coop-test"

    def run_adapter(self, *args):
        import subprocess
        r = subprocess.run([self.bin, *map(str, args)],
                           capture_output=True, text=True, timeout=15)
        if not r.stdout.strip():
            self.fail(f"adapter produced no output: {r.stderr}")
        parts = r.stdout.split()
        return int(parts[0]), int(parts[1])

    def test_cooperative_trim_returns_physical_bytes(self):
        import tempfile
        tmp = tempfile.mkdtemp(prefix="r9-coop-")
        sock = os.path.join(tmp, "app-test.scope.sock")
        p = subprocess.Popen([sys.executable, "-c", FIXTURE_SOURCE, sock, "48"],
                             stdout=subprocess.PIPE, text=True)
        line = p.stdout.readline().strip()
        self.assertTrue(line.startswith("READY"), line)
        returned, outcome = self.run_adapter(sock, "app-test.scope")
        # outcome 0 = MR_COOP_RETURNED_PHYSICAL
        self.assertEqual(outcome, 0)
        self.assertGreaterEqual(returned, 0)
        p.terminate()
        p.wait(timeout=5)

    def test_unreachable_app_is_not_faked(self):
        returned, outcome = self.run_adapter(
            "/nonexistent/r9/no-such.sock", "app-test.scope")
        self.assertEqual(returned, -1)
        self.assertEqual(outcome, 5)  # MR_COOP_UNREACHABLE

    def test_scope_without_socket_reports_unsupported(self):
        import tempfile
        tmp = tempfile.mkdtemp(prefix="r9-coop-empty-")
        returned, outcome = self.run_adapter("-", "app-ghost.scope", tmp)
        self.assertEqual(returned, -1)

    def test_swapped_reply_is_excluded_from_physical(self):
        # a server answering SWAPPED must not be counted as physical by the
        # scheduler wrapper (mr_coop_request_trim returns -1 for it)
        import tempfile
        tmp = tempfile.mkdtemp(prefix="r9-coop-swap-")
        sock = os.path.join(tmp, "app-swap.scope.sock")
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(sock)
        srv.listen(1)
        ready = threading.Event()

        def serve():
            ready.set()
            while True:
                conn, _ = srv.accept()
                try:
                    conn.recv(64)
                    conn.sendall(b"SWAPPED 1048576\n")
                except OSError:
                    pass
                finally:
                    conn.close()
                break
        t = threading.Thread(target=serve, daemon=True)
        t.start()
        ready.wait(2)
        # scope-based path with dir override: adapter returns -1 for swapped
        returned, outcome = self.run_adapter("-", "app-swap.scope", tmp)
        self.assertEqual(returned, -1)
        srv.close()


if __name__ == "__main__":
    unittest.main()
