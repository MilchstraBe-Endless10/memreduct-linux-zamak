"""Q18-F workingset GUI bridge tests.

The bridge is the unprivileged GUI side of the Q18-C helper contract. These
tests run it through a MEMREDUCT_TESTING shared library against the same
writable /proc fixture style the helper tests use, plus fixture pkexec/helper
binaries for the spawn chain. Nothing here touches a real privileged path.

Core honesty points under test:
  - the bridge's re-derived digests are byte-identical to the helper's own
    scan (drift means a fail-closed IDENTITY_CHANGED at run time);
  - a not-enabled build refuses locally before any spawn;
  - the reply struct is believed only when the protocol field and the child's
    exit code agree with it; anything else is OUTCOME_UNKNOWN;
  - exactly one request is written, once, and nothing is retried.
"""
import ctypes
import hashlib
import os
import pathlib
import shutil
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent

# Bridge enums, mirrored from native/workingset_bridge.h.
WSBR_START_OK = 0
WSBR_START_BUSY = 1
WSBR_START_BAD_REQUEST = 2
WSBR_START_LAUNCH_FAILED = 3

WSBR_POLL_IDLE = -2
WSBR_POLL_RUNNING = -1
WSBR_POLL_ACCEPTED = 0
WSBR_POLL_PARTIAL = 1
WSBR_POLL_REFUSED = 2
WSBR_POLL_WRONG_OWNER = 3
WSBR_POLL_TARGET_GONE = 4
WSBR_POLL_IDENTITY_CHANGED = 5
WSBR_POLL_UNSUPPORTED = 6
WSBR_POLL_BUDGET_REFUSED = 7
WSBR_POLL_PRESSURE_REFUSED = 8
WSBR_POLL_IO_ERROR = 9
WSBR_POLL_BAD_REQUEST = 10
WSBR_POLL_AUTH_UNATTRIBUTED = 11
WSBR_POLL_LAUNCH_FAILED = 12
WSBR_POLL_OUTCOME_UNKNOWN = 13
WSBR_POLL_REFUSED_LOCAL = 14
WSBR_POLL_AUTH_CANCELLED = 15
WSBR_POLL_AUTH_FAILED = 16
WSBR_POLL_CANCELLED_UNKNOWN = 17

WSBR_PREFLIGHT_READY = 0
WSBR_PREFLIGHT_NEED_HELPER = 1
WSBR_PREFLIGHT_HELPER_PROTOCOL = 2
WSBR_PREFLIGHT_NEED_PKEXEC = 3

PROTOCOL = 1
MAX_BYTES_HARD = 1024 * 1024 * 1024
MAX_BATCHES = 64

WS_OK = 0
WS_PARTIAL = 9

HELPER_MARKER = "MR_WORKINGSET_PROTOCOL_ABI=1;"
ENV_HELPER = "MEMREDUCT_TEST_WSBR_HELPER"
ENV_PKEXEC = "MEMREDUCT_TEST_WSBR_PKEXEC"
ENV_POLICY = "MEMREDUCT_TEST_WSBR_POLICY"
ENV_PROC_ROOT = "MEMREDUCT_TEST_PROC_ROOT"


def python_mapping_digest(maps_text):
    """Mirror of scan_maps(): FNV-1a over eligible ranges' start/end.

    Duplicated from tests/test_workingset_helper.py on purpose (each test file
    is self-contained there); the digest-parity tests below pin all three
    implementations — helper C scan, bridge C scan, this Python mirror — to
    one another.
    """
    digest = 14695981039346656037
    for line in maps_text.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        try:
            start, end = (int(x, 16) for x in parts[0].split('-'))
        except ValueError:
            continue
        perms = parts[1]
        name = parts[5] if len(parts) >= 6 else ''
        if perms.startswith('r') and not perms.endswith('s') and not name.startswith('['):
            for value in (start, end):
                for shift in range(0, 64, 8):
                    digest ^= (value >> shift) & 0xFF
                    digest = (digest * 1099511628211) % (1 << 64)
    return digest


class MrWorkingsetRequest(ctypes.Structure):
    _fields_ = [
        ('protocol', ctypes.c_uint32),
        ('action', ctypes.c_uint32),
        ('pid', ctypes.c_int64),
        ('start_time', ctypes.c_int64),
        ('caller_uid', ctypes.c_uint32),
        ('exe_digest', ctypes.c_uint8 * 32),
        ('exe_digest_valid', ctypes.c_uint8),
        ('scope_hash', ctypes.c_uint64),
        ('region_digest', ctypes.c_uint64),
        ('app_scope', ctypes.c_char * 64),
        ('max_bytes', ctypes.c_uint64),
        ('max_batches', ctypes.c_uint32),
        ('reserve_bytes', ctypes.c_uint32),
    ]


class MrWorkingsetReply(ctypes.Structure):
    _fields_ = [
        ('status', ctypes.c_uint32),
        ('protocol', ctypes.c_uint32),
        ('error_code', ctypes.c_int64),
        ('requested_bytes', ctypes.c_uint64),
        ('advised_bytes', ctypes.c_uint64),
        ('accepted_bytes', ctypes.c_uint64),
        ('batches_attempted', ctypes.c_uint32),
        ('batches_accepted', ctypes.c_uint32),
        ('batches_rejected', ctypes.c_uint32),
        ('mem_available_before_kib', ctypes.c_uint64),
        ('mem_available_after_kib', ctypes.c_uint64),
        ('psi_some_avg300_before_centi', ctypes.c_uint64),
        ('psi_some_avg300_after_centi', ctypes.c_uint64),
        ('stopped_by_pressure', ctypes.c_uint8),
        ('pressure_reason', ctypes.c_uint8),
        ('reserved', ctypes.c_uint8 * 6),
    ]


class BridgeTestCase(unittest.TestCase):
    """Builds the bridge library once and pins the ABI against the compiler."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile_TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.work = pathlib.Path(cls.temp.name)
        cls.request_size, cls.reply_size = cls.compile_sizeof_probe()
        cls.lib = cls.build_bridge_library('wsbr_enabled.so',
                                           'native/production_workingset_gate_enabled.c')
        cls.lib_disabled = cls.build_bridge_library(
            'wsbr_disabled.so', 'native/production_workingset_gate_default.c')
        # Explicit argtypes everywhere: without them ctypes passes Python ints
        # as 32-bit values, and the upper half of a 64-bit parameter is
        # garbage — which silently corrupts max_bytes and the digests.
        for lib in (cls.lib, cls.lib_disabled):
            lib.mr_wsbr_start.argtypes = [
                ctypes.c_int64, ctypes.c_int64, ctypes.c_int64,
                ctypes.c_void_p,  # const uint8_t *exe_digest
                ctypes.c_uint64, ctypes.c_uint64,
                ctypes.c_int64, ctypes.c_int64, ctypes.c_int64,
            ]
            lib.mr_wsbr_start.restype = ctypes.c_int64
            for name in ('mr_wsbr_poll', 'mr_wsbr_cancel', 'mr_wsbr_preflight',
                         'mr_wsbr_local_refusal', 'mr_wsbr_enabled'):
                getattr(lib, name).argtypes = []
                getattr(lib, name).restype = ctypes.c_int64

    @classmethod
    def compile_sizeof_probe(cls):
        source = cls.work / 'sizeof_probe.c'
        source.write_text(
            '#include <stdio.h>\n'
            '#include "workingset_helper.h"\n'
            'int main(void) { printf("%zu %zu\\n", sizeof(struct mr_workingset_request),'
            ' sizeof(struct mr_workingset_reply)); return 0; }\n')
        binary = cls.work / 'sizeof_probe'
        subprocess.run(['cc', '-std=c11', '-I', str(ROOT / 'native'),
                        str(source), '-o', str(binary)], check=True)
        out = subprocess.run([str(binary)], capture_output=True, text=True,
                             check=True).stdout.split()
        return int(out[0]), int(out[1])

    @classmethod
    def build_bridge_library(cls, name, gate_source):
        target = cls.work / name
        flags = ['-std=c11', '-Wall', '-Wextra', '-Werror', '-pedantic',
                 '-shared', '-fPIC', '-I', str(ROOT / 'native'),
                 '-DMEMREDUCT_TESTING']
        subprocess.run(['cc', *flags, str(ROOT / 'native/workingset_bridge.c'),
                        str(ROOT / native_path(gate_source)), '-o', str(target)],
                       check=True)
        return ctypes.CDLL(str(target))

    def set_env(self, key, value):
        previous = os.environ.get(key)
        os.environ[key] = value
        self.addCleanup(self.restore_env, key, previous)

    def restore_env(self, key, previous):
        if previous is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = previous

    def set_policy_fixture(self, helper_path):
        """R8-R1 (A6): preflight verifies the dedicated Polkit action's
        exec.path against the helper path it will spawn. Tests stage a policy
        fixture whose annotation matches the TEST helper path; negative cases
        mutate it to prove the check rejects drift."""
        policy = self.work / 'workingset.policy'
        policy.write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<vendor>\n'
            '  <action id="io.github.milchstrasse_endless10.memreduct.zamak.workingset">\n'
            '    <annotate key="org.freedesktop.policykit.exec.path">%s</annotate>\n'
            '  </action>\n'
            '</vendor>\n' % helper_path)
        self.set_env(ENV_POLICY, str(policy))
        return policy


def tempfile_TemporaryDirectory():
    import tempfile
    return tempfile.TemporaryDirectory()


def native_path(rel):
    return ROOT / rel


class TestAbiGuard(BridgeTestCase):
    """ctypes mirrors are never hardcoded: ask the compiler for sizeof()."""

    def test_request_mirror_matches_compiler(self):
        self.assertEqual(ctypes.sizeof(MrWorkingsetRequest), self.request_size)

    def test_reply_mirror_matches_compiler(self):
        self.assertEqual(ctypes.sizeof(MrWorkingsetReply), self.reply_size)

    def test_reply_fits_bridge_buffer(self):
        # The bridge's fixed stdout buffer must hold exactly one reply struct.
        self.assertLessEqual(self.reply_size, 1024)


class TestDigestParity(BridgeTestCase):
    """Bridge digest primitives must be byte-identical to the helper's scan."""

    MAPS = (
        '00400000-00410000 r--p 00000000 00:00 0  /fixture/app\n'
        '00410000-00420000 rw-p 00000000 00:00 0  /fixture/app\n'
        '00420000-00430000 r--s 00000000 00:00 0  /shared.so\n'
        '00430000-00440000 r--p 00000000 00:00 0  [vdso]\n'
        '00440000-00450000 --xp 00000000 00:00 0  /fixture/app\n'
        '7f0000000000-7f0000010000 r--p 00000000 08:01 123 /usr/lib/libbig.so\n'
        '7f0000010000-7f0000020000 rw-p 00000000 00:00 0 \n'
    )

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        flags = ['-std=c11', '-Wall', '-Wextra', '-Werror', '-pedantic',
                 '-shared', '-fPIC', '-I', str(ROOT / 'native'),
                 '-DMEMREDUCT_TESTING']
        target = cls.work / 'helper_so.so'
        subprocess.run(['cc', *flags, str(ROOT / 'native/workingset_helper.c'),
                        '-o', str(target)], check=True)
        cls.helper_lib = ctypes.CDLL(str(target))

    def setUp(self):
        self.proc = self.work / 'proc-parity'
        entry = self.proc / '4242'
        entry.mkdir(parents=True, exist_ok=True)
        (entry / 'maps').write_text(self.MAPS)
        exe_target = '/fixture/app-4242'
        if (entry / 'exe').is_symlink() or (entry / 'exe').exists():
            (entry / 'exe').unlink()
        os.symlink(exe_target, entry / 'exe')
        self.exe_target = exe_target
        previous = os.environ.get(ENV_PROC_ROOT)
        os.environ[ENV_PROC_ROOT] = str(self.proc)
        self.addCleanup(self.restore_proc_root, previous)

    def restore_proc_root(self, previous):
        if previous is None:
            os.environ.pop(ENV_PROC_ROOT, None)
        else:
            os.environ[ENV_PROC_ROOT] = previous

    def test_mapping_digest_matches_helper_scan(self):
        self.helper_lib.mr_workingset_test_mapping_digest.argtypes = [ctypes.c_int64]
        self.helper_lib.mr_workingset_test_mapping_digest.restype = ctypes.c_uint64
        helper_digest = self.helper_lib.mr_workingset_test_mapping_digest(4242)

        self.lib.mr_wsbr_test_mapping_digest.argtypes = [ctypes.c_int64]
        self.lib.mr_wsbr_test_mapping_digest.restype = ctypes.c_int64
        bridge_digest = self.lib.mr_wsbr_test_mapping_digest(4242)

        self.assertEqual(bridge_digest, ctypes.c_int64(helper_digest).value)
        self.assertEqual(bridge_digest, python_mapping_digest(self.MAPS))

    def test_compute_identity_returns_exe_sha256_and_mapping_digest(self):
        self.lib.mr_wsbr_compute_identity.argtypes = [
            ctypes.c_int64,
            ctypes.POINTER(ctypes.c_uint8 * 32),
            ctypes.POINTER(ctypes.c_uint64),
        ]
        self.lib.mr_wsbr_compute_identity.restype = ctypes.c_int64
        digest = (ctypes.c_uint8 * 32)()
        mapping = ctypes.c_uint64()
        rc = self.lib.mr_wsbr_compute_identity(4242, ctypes.byref(digest),
                                               ctypes.byref(mapping))
        self.assertEqual(rc, 0)
        self.assertEqual(bytes(digest), hashlib.sha256(self.exe_target.encode()).digest())
        self.assertEqual(mapping.value, python_mapping_digest(self.MAPS))

    def test_compute_identity_refuses_missing_target(self):
        self.lib.mr_wsbr_compute_identity.argtypes = [
            ctypes.c_int64,
            ctypes.POINTER(ctypes.c_uint8 * 32),
            ctypes.POINTER(ctypes.c_uint64),
        ]
        self.lib.mr_wsbr_compute_identity.restype = ctypes.c_int64
        digest = (ctypes.c_uint8 * 32)()
        mapping = ctypes.c_uint64()
        rc = self.lib.mr_wsbr_compute_identity(999999, ctypes.byref(digest),
                                               ctypes.byref(mapping))
        self.assertEqual(rc, -1)


class TestStartValidation(BridgeTestCase):
    """Local refusals must fire before any spawn, with a named reason."""

    def setUp(self):
        self.lib_disabled.mr_wsbr_local_refusal.restype = ctypes.c_int64
        self.lib_disabled.mr_wsbr_local_refusal_name.restype = ctypes.c_char_p

    def start_disabled(self, **overrides):
        args = {
            'pid': 4242,
            'start_time': 12345,
            'uid': os.geteuid(),
            'exe_digest': b'\x01' * 32,
            'scope_hash': 0xdeadbeef,
            'region_digest': 0xdeadbeef,
            'max_bytes': 64 * 1024 * 1024,
            'max_batches': 8,
            'reserve_bytes': 0,
        }
        args.update(overrides)
        self.lib_disabled.mr_wsbr_start.restype = ctypes.c_int64
        return self.lib_disabled.mr_wsbr_start(
            args['pid'], args['start_time'], args['uid'], args['exe_digest'],
            ctypes.c_uint64(args['scope_hash']),
            ctypes.c_uint64(args['region_digest']),
            args['max_bytes'], args['max_batches'], args['reserve_bytes'])

    def test_disabled_build_refuses_locally(self):
        self.assertEqual(self.start_disabled(), WSBR_START_BAD_REQUEST)
        self.assertEqual(self.lib_disabled.mr_wsbr_local_refusal(), 5)  # NOT_ENABLED
        self.assertEqual(self.lib_disabled.mr_wsbr_local_refusal_name(), b'not_enabled')

    def test_bad_pid_refused(self):
        self.assertEqual(self.start_disabled(pid=1), WSBR_START_BAD_REQUEST)
        self.assertEqual(self.lib_disabled.mr_wsbr_local_refusal(), 1)  # BAD_PID

    def test_bad_start_time_refused(self):
        self.assertEqual(self.start_disabled(start_time=0), WSBR_START_BAD_REQUEST)
        self.assertEqual(self.lib_disabled.mr_wsbr_local_refusal(), 2)

    def test_zero_digest_refused(self):
        self.assertEqual(self.start_disabled(scope_hash=0), WSBR_START_BAD_REQUEST)
        self.assertEqual(self.lib_disabled.mr_wsbr_local_refusal(), 8)  # BAD_DIGEST

    def test_mismatched_digest_fields_refused(self):
        result = self.start_disabled(scope_hash=1, region_digest=2)
        self.assertEqual(result, WSBR_START_BAD_REQUEST)
        self.assertEqual(self.lib_disabled.mr_wsbr_local_refusal(), 8)

    def test_budget_over_hard_ceiling_refused(self):
        self.assertEqual(self.start_disabled(max_bytes=MAX_BYTES_HARD + 1),
                         WSBR_START_BAD_REQUEST)
        self.assertEqual(self.lib_disabled.mr_wsbr_local_refusal(), 3)  # BAD_BUDGET

    def test_batches_over_ceiling_refused(self):
        self.assertEqual(self.start_disabled(max_batches=MAX_BATCHES + 1),
                         WSBR_START_BAD_REQUEST)

    def test_null_digest_refused(self):
        self.lib_disabled.mr_wsbr_start.restype = ctypes.c_int64
        rc = self.lib_disabled.mr_wsbr_start(
            4242, 12345, os.geteuid(), None,
            ctypes.c_uint64(1), ctypes.c_uint64(1), 1024, 2, 0)
        self.assertEqual(rc, WSBR_START_BAD_REQUEST)
        self.assertEqual(self.lib_disabled.mr_wsbr_local_refusal(), 8)

    def test_poll_idle_when_never_started(self):
        self.lib_disabled.mr_wsbr_poll.restype = ctypes.c_int64
        self.assertEqual(self.lib_disabled.mr_wsbr_poll(), WSBR_POLL_IDLE)


class TestPreflight(BridgeTestCase):
    """The installed chain is checked read-only before anything is launched."""

    def setUp(self):
        self.bin_dir = self.work / 'bin'
        self.bin_dir.mkdir(exist_ok=True)
        self.helper_path = self.bin_dir / 'helper'
        self.pkexec_path = self.bin_dir / 'pkexec'
        # Class-level work dir is shared: drop leftovers from earlier tests so
        # every case starts from an empty chain.
        for leftover in (self.helper_path, self.pkexec_path):
            if leftover.is_symlink() or leftover.exists():
                leftover.unlink()
        self.set_env(ENV_HELPER, str(self.helper_path))
        self.set_env(ENV_PKEXEC, str(self.pkexec_path))
        self.set_policy_fixture(str(self.helper_path))
        self.write_pkexec_ok()

    def write_helper(self, marker=True, mode=0o755):
        body = b'#!/bin/sh\nexit 0\n'
        if marker:
            body += HELPER_MARKER.encode() + b'\n'
        self.helper_path.write_bytes(body)
        self.helper_path.chmod(mode)

    def write_pkexec_ok(self):
        self.pkexec_path.write_bytes(b'#!/bin/sh\nexit 0\n')
        self.pkexec_path.chmod(0o755)

    def preflight(self):
        self.lib.mr_wsbr_preflight.restype = ctypes.c_int64
        return self.lib.mr_wsbr_preflight()

    def test_ready_chain(self):
        self.write_helper()
        self.assertEqual(self.preflight(), WSBR_PREFLIGHT_READY)

    def test_missing_helper(self):
        self.assertEqual(self.preflight(), WSBR_PREFLIGHT_NEED_HELPER)

    def test_helper_without_marker_is_incompatible(self):
        self.write_helper(marker=False)
        self.assertEqual(self.preflight(), WSBR_PREFLIGHT_HELPER_PROTOCOL)

    def test_writable_helper_refused(self):
        self.write_helper(mode=0o775)
        self.assertEqual(self.preflight(), WSBR_PREFLIGHT_NEED_HELPER)

    def test_symlinked_helper_refused(self):
        real = self.bin_dir / 'real-helper'
        real.write_bytes(b'x' * 64 + HELPER_MARKER.encode() + b'\n')
        real.chmod(0o755)
        if self.helper_path.exists() or self.helper_path.is_symlink():
            self.helper_path.unlink()
        self.helper_path.symlink_to(real)
        self.assertEqual(self.preflight(), WSBR_PREFLIGHT_NEED_HELPER)

    def test_missing_pkexec(self):
        self.write_helper()
        self.pkexec_path.unlink()
        self.assertEqual(self.preflight(), WSBR_PREFLIGHT_NEED_PKEXEC)

    def test_start_refuses_when_helper_missing(self):
        # preflight inside start() must refuse with not_installed.
        self.lib.mr_wsbr_start.restype = ctypes.c_int64
        self.lib.mr_wsbr_local_refusal.restype = ctypes.c_int64
        digest = (ctypes.c_uint8 * 32).from_buffer_copy(b'\x02' * 32)
        rc = self.lib.mr_wsbr_start(4242, 12345, os.geteuid(), digest,
                                    ctypes.c_uint64(7), ctypes.c_uint64(7),
                                    1024 * 1024, 2, 0)
        self.assertEqual(rc, WSBR_START_BAD_REQUEST)
        self.assertEqual(self.lib.mr_wsbr_local_refusal(), 4)  # NOT_INSTALLED


class TestRealHelperArtifact(BridgeTestCase):
    """The REAL shipped binary must satisfy the preflight contract.

    The fixture helpers above prove the scan logic; only compiling
    workingset_main.c + workingset_helper.c with production flags proves the
    shipped artifact actually carries the marker the installer and this
    bridge scan for. Without this, a marker regression ships silently and
    every install / mode-3 button refuses forever.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if shutil.which('cc') is None:
            raise unittest.SkipTest('C compiler unavailable')
        binary = cls.work / 'memreduct-zamak-workingset-helper'
        subprocess.run(
            ['cc', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror', '-pedantic',
             '-fstack-protector-strong', '-D_FORTIFY_SOURCE=2',
             str(ROOT / 'native/workingset_main.c'),
             str(ROOT / 'native/workingset_helper.c'),
             '-o', str(binary)],
            check=True)
        cls.helper = binary

    @staticmethod
    def expected_marker():
        version = ''
        for line in (ROOT / 'native/workingset_helper.h').read_text().splitlines():
            if line.startswith('#define MR_WORKINGSET_PROTOCOL_VERSION '):
                version = line.split()[-1].strip()
                break
        return f'MR_WORKINGSET_PROTOCOL_ABI={version};'.encode()

    def test_binary_carries_the_protocol_marker(self):
        self.assertRegex(self.expected_marker().decode(), r'^MR_WORKINGSET_PROTOCOL_ABI=[0-9]+;$')
        self.assertIn(self.expected_marker(), self.helper.read_bytes())

    def test_preflight_accepts_the_real_helper(self):
        pkexec = self.work / 'pkexec'
        pkexec.write_bytes(b'#!/bin/sh\nexit 0\n')
        pkexec.chmod(0o755)
        self.set_env(ENV_HELPER, str(self.helper))
        self.set_env(ENV_PKEXEC, str(pkexec))
        self.set_policy_fixture(str(self.helper))
        self.lib.mr_wsbr_preflight.restype = ctypes.c_int64
        self.assertEqual(self.lib.mr_wsbr_preflight(), WSBR_PREFLIGHT_READY)


class FakePkexec:
    """A compiled stand-in for pkexec: consumes one request struct, dumps it,
    optionally sleeps, then answers with a reply struct and an exit code."""

    SOURCE = r'''
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include "workingset_helper.h"

/* The bridge scans the file it is about to launch for this marker, so the
 * stand-in must carry it exactly like the real helper binary does. */
static const char protocol_marker[] =
    "MR_WORKINGSET_PROTOCOL_ABI=" "1" ";";

int main(void)
{
    (void)protocol_marker;
    struct mr_workingset_request request;
    memset(&request, 0, sizeof(request));
    size_t got = fread(&request, 1, sizeof(request), stdin);
    const char *dump = getenv("FAKE_WSBR_REQUEST_DUMP");
    if (dump != NULL && dump[0] != '\0') {
        FILE *out = fopen(dump, "wb");
        if (out != NULL) {
            fwrite(&request, 1, sizeof(request), out);
            fclose(out);
        }
    }
    if (got != sizeof(request)) {
        return 9;
    }
    const char *sleep_ms = getenv("FAKE_WSBR_SLEEP_MS");
    if (sleep_ms != NULL && sleep_ms[0] != '\0') {
        long ms = strtol(sleep_ms, NULL, 10);
        struct timespec pause = { ms / 1000L, (ms % 1000L) * 1000000L };
        while (nanosleep(&pause, &pause) == -1 && errno == EINTR) {
        }
    }
    const char *no_reply = getenv("FAKE_WSBR_NO_REPLY");
    if (no_reply == NULL || no_reply[0] == '\0') {
        struct mr_workingset_reply reply;
        memset(&reply, 0, sizeof(reply));
        reply.protocol = MR_WORKINGSET_PROTOCOL_VERSION;
        const char *protocol = getenv("FAKE_WSBR_REPLY_PROTOCOL");
        if (protocol != NULL && protocol[0] != '\0') {
            reply.protocol = (uint32_t)strtoul(protocol, NULL, 10);
        }
        const char *status = getenv("FAKE_WSBR_STATUS");
        reply.status = status != NULL ? (uint32_t)strtoul(status, NULL, 10) : MR_WS_OK;
        reply.requested_bytes = request.max_bytes;
        reply.advised_bytes = request.max_bytes / 2u;
        reply.accepted_bytes = request.max_bytes / 2u;
        reply.batches_attempted = 1u;
        reply.batches_accepted = reply.status == MR_WS_OK ? 1u : 0u;
        reply.mem_available_before_kib = 2048000u;
        reply.mem_available_after_kib = 2088960u;
        fwrite(&reply, 1, sizeof(reply), stdout);
        fflush(stdout);
    }
    const char *exit_code = getenv("FAKE_WSBR_EXIT");
    if (exit_code != NULL && exit_code[0] != '\0') {
        return (int)strtol(exit_code, NULL, 10);
    }
    const char *status = getenv("FAKE_WSBR_STATUS");
    unsigned long value = status != NULL ? strtoul(status, NULL, 10) : 0u;
    return value == MR_WS_OK ? 0 : 1;
}
'''

    def __init__(self, work):
        self.path = work / 'fake-pkexec'
        source = work / 'fake_pkexec.c'
        source.write_text(self.SOURCE)
        subprocess.run(['cc', '-std=c11', '-I', str(ROOT / 'native'),
                        str(source), '-o', str(self.path)], check=True)


class TestEndToEnd(BridgeTestCase):
    """The real bridge code drives a fixture pkexec/helper over real pipes."""

    def setUp(self):
        self.fake = FakePkexec(self.work)
        self.set_env(ENV_HELPER, str(self.fake.path))
        self.set_env(ENV_PKEXEC, str(self.fake.path))
        self.set_policy_fixture(str(self.fake.path))
        self.dump_path = self.work / 'request-dump.bin'
        self.set_env('FAKE_WSBR_REQUEST_DUMP', str(self.dump_path))
        self.clear_env('FAKE_WSBR_STATUS')
        self.clear_env('FAKE_WSBR_EXIT')
        self.clear_env('FAKE_WSBR_SLEEP_MS')
        self.clear_env('FAKE_WSBR_NO_REPLY')
        self.clear_env('FAKE_WSBR_REPLY_PROTOCOL')
        self.lib.mr_wsbr_poll.restype = ctypes.c_int64
        self.lib.mr_wsbr_start.restype = ctypes.c_int64
        self.lib.mr_wsbr_cancel.restype = ctypes.c_int64
        # The child outliving one test would poison the next (one-flight
        # state lives in the library): always settle before tearDown.
        self.addCleanup(self.settle)

    def settle(self, timeout_s=5.0):
        """Poll until terminal (or timeout), cancelling a still-running child.

        poll() is WNOHANG by design — a single call right after start can
        legitimately answer RUNNING, so terminal assertions must wait."""
        import time
        deadline = time.monotonic() + timeout_s
        result = self.lib.mr_wsbr_poll()
        while result == WSBR_POLL_RUNNING and time.monotonic() < deadline:
            time.sleep(0.01)
            result = self.lib.mr_wsbr_poll()
        if result == WSBR_POLL_RUNNING:
            self.lib.mr_wsbr_cancel()
            deadline = time.monotonic() + timeout_s
            while result == WSBR_POLL_RUNNING and time.monotonic() < deadline:
                time.sleep(0.01)
                result = self.lib.mr_wsbr_poll()
        return result

    def set_env(self, key, value):
        previous = os.environ.get(key)
        os.environ[key] = value
        self.addCleanup(self.restore_env, key, previous)

    def clear_env(self, key):
        previous = os.environ.get(key)
        os.environ.pop(key, None)
        self.addCleanup(self.restore_env, key, previous)

    def restore_env(self, key, previous):
        if previous is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = previous

    def start(self, pid=4242, scope_hash=0xdeadbeefcafe, max_bytes=64 * 1024 * 1024):
        digest = (ctypes.c_uint8 * 32).from_buffer_copy(
            hashlib.sha256(b'/fixture/app-4242').digest())
        return self.lib.mr_wsbr_start(
            pid, 12345, os.geteuid(), digest,
            ctypes.c_uint64(scope_hash), ctypes.c_uint64(scope_hash),
            max_bytes, 8, 0)

    def test_accepted_run_reports_helper_fields(self):
        self.assertEqual(self.start(), WSBR_START_OK)
        self.assertEqual(self.settle(), WSBR_POLL_ACCEPTED)

        # Exactly sizeof(request) bytes were written, with the reviewed values.
        raw = self.dump_path.read_bytes()
        self.assertEqual(len(raw), self.request_size)
        sent = MrWorkingsetRequest.from_buffer_copy(raw)
        self.assertEqual(sent.protocol, PROTOCOL)
        self.assertEqual(sent.action, 1)  # MR_WS_ACTION_PROCESS
        self.assertEqual(sent.pid, 4242)
        self.assertEqual(sent.start_time, 12345)
        self.assertEqual(sent.caller_uid, os.geteuid())
        self.assertEqual(bytes(sent.exe_digest),
                         hashlib.sha256(b'/fixture/app-4242').digest())
        self.assertEqual(sent.exe_digest_valid, 1)
        self.assertEqual(sent.scope_hash, 0xdeadbeefcafe)
        self.assertEqual(sent.region_digest, 0xdeadbeefcafe)
        self.assertEqual(sent.max_bytes, 64 * 1024 * 1024)
        self.assertEqual(sent.max_batches, 8)

        # Result accessors read the helper's own answer.
        self.lib.mr_wsbr_result_advised_bytes.restype = ctypes.c_int64
        self.assertEqual(self.lib.mr_wsbr_result_advised_bytes(), 32 * 1024 * 1024)
        self.lib.mr_wsbr_result_mem_available_before_kib.restype = ctypes.c_int64
        self.assertEqual(self.lib.mr_wsbr_result_mem_available_before_kib(), 2048000)

    def test_poll_is_idle_again_after_terminal(self):
        self.assertEqual(self.start(), WSBR_START_OK)
        self.assertEqual(self.settle(), WSBR_POLL_ACCEPTED)
        self.assertEqual(self.lib.mr_wsbr_poll(), WSBR_POLL_IDLE)

    def test_partial_status_maps_to_partial(self):
        os.environ['FAKE_WSBR_STATUS'] = str(WS_PARTIAL)
        self.assertEqual(self.start(), WSBR_START_OK)
        self.assertEqual(self.settle(), WSBR_POLL_PARTIAL)

    def test_exit_code_and_status_must_agree(self):
        # exit 0 with a failure status is a broken chain, not a weaker answer.
        os.environ['FAKE_WSBR_STATUS'] = '8'
        os.environ['FAKE_WSBR_EXIT'] = '0'
        self.assertEqual(self.start(), WSBR_START_OK)
        self.assertEqual(self.settle(), WSBR_POLL_OUTCOME_UNKNOWN)

    def test_unexpected_exit_code_is_unknown(self):
        os.environ['FAKE_WSBR_EXIT'] = '2'
        self.assertEqual(self.start(), WSBR_START_OK)
        self.assertEqual(self.settle(), WSBR_POLL_OUTCOME_UNKNOWN)

    def test_wrong_reply_protocol_is_unknown(self):
        os.environ['FAKE_WSBR_REPLY_PROTOCOL'] = '99'
        self.assertEqual(self.start(), WSBR_START_OK)
        self.assertEqual(self.settle(), WSBR_POLL_OUTCOME_UNKNOWN)

    def test_truncated_reply_is_unknown(self):
        os.environ['FAKE_WSBR_NO_REPLY'] = '1'
        self.assertEqual(self.start(), WSBR_START_OK)
        self.assertEqual(self.settle(), WSBR_POLL_OUTCOME_UNKNOWN)

    def test_authorization_cancelled(self):
        os.environ['FAKE_WSBR_EXIT'] = '126'
        self.assertEqual(self.start(), WSBR_START_OK)
        self.assertEqual(self.settle(), WSBR_POLL_AUTH_CANCELLED)

    def test_authorization_failed(self):
        os.environ['FAKE_WSBR_EXIT'] = '127'
        self.assertEqual(self.start(), WSBR_START_OK)
        self.assertEqual(self.settle(), WSBR_POLL_AUTH_FAILED)

    def test_second_start_is_busy_while_running(self):
        os.environ['FAKE_WSBR_SLEEP_MS'] = '20000'
        self.assertEqual(self.start(), WSBR_START_OK)
        self.assertEqual(self.lib.mr_wsbr_poll(), WSBR_POLL_RUNNING)
        self.assertEqual(self.start(pid=4243), WSBR_START_BUSY)
        # Settle the run for the cleanup path.
        self.lib.mr_wsbr_cancel()
        deadline = 0
        while self.lib.mr_wsbr_poll() == WSBR_POLL_RUNNING and deadline < 100:
            deadline += 1

    def test_cancel_marks_unknown(self):
        os.environ['FAKE_WSBR_SLEEP_MS'] = '20000'
        self.assertEqual(self.start(), WSBR_START_OK)
        self.assertEqual(self.lib.mr_wsbr_cancel(), 0)
        # SIGTERM delivery is asynchronous; wait for the reap.
        import time
        result = self.lib.mr_wsbr_poll()
        deadline = time.monotonic() + 5.0
        while result == WSBR_POLL_RUNNING and time.monotonic() < deadline:
            time.sleep(0.01)
            result = self.lib.mr_wsbr_poll()
        self.assertEqual(result, WSBR_POLL_CANCELLED_UNKNOWN)
        self.assertEqual(self.lib.mr_wsbr_poll(), WSBR_POLL_IDLE)


class TestSourceDiscipline(BridgeTestCase):
    """The bridge must stay a literal-argv spawner with no shell, no writes."""

    def test_bridge_source_has_no_shell_or_write_paths(self):
        text = (ROOT / 'native/workingset_bridge.c').read_text()
        for token in ('system(', 'popen(', '/bin/sh', 'execl(', 'execv',
                      'O_WRONLY', 'O_RDWR', 'unlink(', 'fork()'):
            self.assertNotIn(token, text)

    def test_marker_literal_is_present_and_versioned(self):
        # Both sides derive the marker from the shared header macro, so a
        # protocol bump cannot desync the scan from the helper constant.
        text = (ROOT / 'native/workingset_bridge.c').read_text()
        self.assertIn('MR_WORKINGSET_PROTOCOL_MARKER', text)
        helper_header = (ROOT / 'native/workingset_helper.h').read_text()
        self.assertIn('"MR_WORKINGSET_PROTOCOL_ABI="', helper_header)
        self.assertIn('MR_WORKINGSET_PROTOCOL_STRINGIFY(MR_WORKINGSET_PROTOCOL_VERSION)',
                      helper_header)
        core = (ROOT / 'native/workingset_helper.c').read_text()
        self.assertIn('mr_workingset_protocol_marker[] = MR_WORKINGSET_PROTOCOL_MARKER', core)
        header = (ROOT / 'native/workingset_bridge.h').read_text()
        self.assertIn('MR_WSBR_HELPER_PATH "/usr/libexec/', header)
        self.assertIn('memreduct-zamak-workingset-helper', header)


if __name__ == '__main__':
    unittest.main()


class TestSnapshot(BridgeTestCase):
    """The scalar GUI contract: pin one pid, then re-verify at start time."""

    def setUp(self):
        self.proc = self.work / 'proc-snapshot'
        entry = self.proc / '5150'
        entry.mkdir(parents=True, exist_ok=True)
        maps = '0x2000-0x3000 r--p 00000000 00:00 0 \n'
        (entry / 'maps').write_text(maps)
        (entry / 'stat').write_text(
            f'5150 (snap) S ' + ' '.join(['0'] * 18) + ' 98765\n')
        (entry / 'status').write_text(
            f'Name:\tsnap\nUid:\t{os.geteuid()}\t{os.geteuid()}\t'
            f'{os.geteuid()}\t{os.geteuid()}\n')
        exe_target = '/fixture/app-5150'
        if (entry / 'exe').is_symlink() or (entry / 'exe').exists():
            (entry / 'exe').unlink()
        os.symlink(exe_target, entry / 'exe')
        previous = os.environ.get(ENV_PROC_ROOT)
        os.environ[ENV_PROC_ROOT] = str(self.proc)
        self.addCleanup(self.restore_proc_root, previous)

        for lib in (self.lib, self.lib_disabled):
            lib.mr_wsbr_snapshot_clear.restype = None
            lib.mr_wsbr_snapshot_select.argtypes = [ctypes.c_int64]
            lib.mr_wsbr_snapshot_select.restype = ctypes.c_int64
            for name in ('mr_wsbr_snapshot_pid', 'mr_wsbr_snapshot_start_time',
                         'mr_wsbr_snapshot_uid', 'mr_wsbr_snapshot_mapping_digest',
                         'mr_wsbr_snapshot_start'):
                fn = getattr(lib, name)
                fn.restype = ctypes.c_int64
                if name == 'mr_wsbr_snapshot_start':
                    fn.argtypes = [ctypes.c_int64] * 3
        self.lib.mr_wsbr_local_refusal.restype = ctypes.c_int64

    def restore_proc_root(self, previous):
        if previous is None:
            os.environ.pop(ENV_PROC_ROOT, None)
        else:
            os.environ[ENV_PROC_ROOT] = previous

    def test_select_pins_identity_scalars(self):
        self.assertEqual(self.lib.mr_wsbr_snapshot_select(5150), 0)
        self.assertEqual(self.lib.mr_wsbr_snapshot_pid(), 5150)
        self.assertEqual(self.lib.mr_wsbr_snapshot_start_time(), 98765)
        self.assertEqual(self.lib.mr_wsbr_snapshot_uid(), os.geteuid())
        expected = python_mapping_digest('0x2000-0x3000 r--p 00000000 00:00 0 \n')
        self.assertEqual(self.lib.mr_wsbr_snapshot_mapping_digest(), expected)

    def test_select_refuses_missing_process(self):
        self.assertEqual(self.lib.mr_wsbr_snapshot_select(5151), -1)
        self.assertEqual(self.lib.mr_wsbr_snapshot_pid(), -1)

    def test_clear_invalidates_readers(self):
        self.lib.mr_wsbr_snapshot_clear()
        self.assertEqual(self.lib.mr_wsbr_snapshot_pid(), -1)
        self.assertEqual(self.lib.mr_wsbr_snapshot_start_time(), -1)

    def test_start_without_snapshot_refuses(self):
        self.lib.mr_wsbr_snapshot_clear()
        rc = self.lib.mr_wsbr_snapshot_start(1024 * 1024, 2, 0)
        self.assertEqual(rc, WSBR_START_BAD_REQUEST)
        self.assertEqual(self.lib.mr_wsbr_local_refusal(), 6)  # BAD_IDENTITY

    def test_start_with_drifted_identity_refuses(self):
        self.lib.mr_wsbr_snapshot_select(5150)
        # The process re-maps between selection and confirm.
        (self.proc / '5150' / 'maps').write_text(
            '0x2000-0x4000 r--p 00000000 00:00 0 \n')
        rc = self.lib.mr_wsbr_snapshot_start(1024 * 1024, 2, 0)
        self.assertEqual(rc, WSBR_START_BAD_REQUEST)
        self.assertEqual(self.lib.mr_wsbr_local_refusal(), 6)

    def test_start_with_gone_process_refuses(self):
        self.lib.mr_wsbr_snapshot_select(5150)
        # Remove the whole proc entry.
        import shutil
        shutil.rmtree(self.proc / '5150')
        rc = self.lib.mr_wsbr_snapshot_start(1024 * 1024, 2, 0)
        self.assertEqual(rc, WSBR_START_BAD_REQUEST)
