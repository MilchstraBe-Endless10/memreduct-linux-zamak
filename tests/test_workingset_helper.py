"""Q18-C workingset helper tests.

Every test here runs unprivileged. The helper core is exercised through a
MEMREDUCT_TESTING shared library whose proc/sys roots point at writable
fixtures, whose pidfd_open is a hook, and whose process_madvise is a
recording backend — so no real process is ever advised by the fixture tests.
The only test that may reach a real process is the opt-in self-targeted run
(MEMREDUCT_REAL_WORKINGSET_TEST=1), which targets os.getpid() and nothing
else.

The point of most assertions is honesty: a budget overrun must be refused and
not silently truncated, a pressure stop must say why it stopped, and an
advised byte count must never be presented as memory freed.
"""
import ctypes
import errno
import hashlib
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent

# Status codes, mirrored from native/workingset_helper.h.
WS_OK = 0
WS_BAD_REQUEST = 1
WS_WRONG_OWNER = 2
WS_TARGET_GONE = 3
WS_IDENTITY_CHANGED = 4
WS_NOT_DELEGATED = 5
WS_UNSUPPORTED_KERNEL = 6
WS_BUDGET_REFUSED = 7
WS_PRESSURE_REFUSED = 8
WS_PARTIAL = 9
WS_IO_ERROR = 10
WS_MEASUREMENT_UNAVAILABLE = 11  # R8-R1 (A2): zero writes, evidence missing
WS_SHORT_RETURN = 12  # R8-R3 (A): kernel processed less than submitted; stopped, not retried

# Pressure reasons.
PRESSURE_NONE = 0
PRESSURE_ZRAM_NEAR_FULL = 1
PRESSURE_DISK_SWAP_ACTIVE = 2
PRESSURE_PSI_HIGH = 3
PRESSURE_MEMAVAIL_FLOOR = 4
PRESSURE_TELEMETRY_UNAVAILABLE = 5  # R8-R1 (A3)

ACTION_PROCESS = 1
ACTION_SCOPE = 2

MGLRU_UNSUPPORTED = 0
MGLRU_AVAILABLE = 1
MGLRU_UNREADABLE = 2

PROTOCOL = 1
MAX_BYTES_HARD = 1024 * 1024 * 1024
MAX_BATCHES = 64
BATCH_BYTES = 64 * 1024 * 1024
MADV_PAGEOUT = 21

STAT_FIELDS_BEFORE_START = 18  # fields 4..21 sit between comm and start_time

FORBIDDEN_IN_CORE = ('kill(', 'ptrace(', 'drop_caches', 'system(',
                     'O_WRONLY', 'O_RDWR', 'fwrite', 'unlink')

KIIB = 1024

# R8-R1 (A4): the helper now MANDATES a non-zero reserve of at least
# this floor; requests below it are refused before any read.
WS_RESERVE_FLOOR_BYTES = 512 * KIIB * KIIB


def stat_line(pid, start_time, comm='fake'):
    """A /proc/<pid>/stat line whose field 22 is start_time.

    comm is wrapped in parentheses exactly as the kernel writes it, and
    start_time must land on field 22 (18 filler fields 4..21 after the state).
    """
    fields = [f'{pid} ({comm})', 'S']
    fields.extend(['0'] * STAT_FIELDS_BEFORE_START)
    fields.append(str(start_time))
    return ' '.join(fields) + '\n'


def mapping(start, end, perms='r--p', offset='00000000', inode=0, path=''):
    line = f'{start:x}-{end:x} {perms} {offset} 00:00 {inode}'
    if path:
        line += f' {path}'
    return line + '\n'


def psi_text(some_avg300='0.00', full_avg300='0.00'):
    return (f'some avg10=0.00 avg60=0.00 avg300={some_avg300}\n'
            f'full avg10=0.00 avg60=0.00 avg300={full_avg300}\n')


def meminfo_text(mem_available_kib):
    lines = [f'MemTotal:       16384000 kB', f'MemFree:        {mem_available_kib} kB',
             f'MemAvailable:   {mem_available_kib} kB', 'Buffers:  1000 kB',
             'Cached:   2000 kB', 'SwapTotal: 15400000 kB', 'SwapFree:  600000 kB']
    return '\n'.join(lines) + '\n'


def vmstat_text(pswpin=0):
    return f'pgfault 100\npswpin {pswpin}\npswpout 5\n'


def swaps_text(names=('zram0',)):
    lines = ['Filename\t\t\t\tType\t\tSize\tUsed\tPriority']
    for name in names:
        lines.append(f'/dev/{name}                              partition\t15400000\t600000\t\t100')
    return '\n'.join(lines) + '\n'


class MockProc:
    """A writable fixture of /proc plus the /sys bits the pressure gates read."""

    def __init__(self, base):
        self.base = pathlib.Path(base)
        self.proc = self.base / 'proc'
        self.sys = self.base / 'sys'
        self.proc.mkdir(parents=True)
        self.sys.mkdir(parents=True)
        self.set_meminfo(2048000)
        (self.proc / 'pressure').mkdir()
        self.set_psi('0.00')
        self.set_vmstat(0)
        self.set_swaps(('zram0',))
        self.set_zram_mm_stat(orig=1000000000, disksize=15400000000)

    # --- /proc root fixtures -------------------------------------------
    def add(self, pid, start_time, exe_target, uid, maps=''):
        entry = self.proc / str(pid)
        entry.mkdir(exist_ok=True)
        (entry / 'stat').write_text(stat_line(pid, start_time))
        (entry / 'status').write_text(
            f'Name:\tfake\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\nGid:\t{uid}\t{uid}\t{uid}\t{uid}\n')
        os.symlink(exe_target, entry / 'exe')
        (entry / 'maps').write_text(maps)
        # R8-R1 (A5): the helper now audits the cgroup too (the crossproc
        # protection rules apply to the workingset helper as well), so the
        # fixture target lives in the invoking user's own app scope.
        (entry / 'cgroup').write_text(
            f'0::/user.slice/user-{uid}.slice/app.slice/app-fake.scope\n')
        return entry

    # --- pressure fixtures ---------------------------------------------
    def set_meminfo(self, mem_available_kib):
        (self.proc / 'meminfo').write_text(meminfo_text(mem_available_kib))

    def set_psi(self, some_avg300):
        (self.proc / 'pressure' / 'memory').write_text(psi_text(some_avg300=some_avg300))

    def set_vmstat(self, pswpin):
        (self.proc / 'vmstat').write_text(vmstat_text(pswpin))

    def set_swaps(self, names):
        (self.proc / 'swaps').write_text(swaps_text(names))

    def set_zram_mm_stat(self, orig, disksize):
        zram = self.sys / 'block' / 'zram0'
        zram.mkdir(parents=True, exist_ok=True)
        # mm_stat column 1 is orig_data_size; disksize is its own sysfs file.
        (zram / 'mm_stat').write_text(f'{orig} 5000000000 2000000000 0 0\n')
        (zram / 'disksize').write_text(f'{disksize}\n')


class WorkingSetTestCase(unittest.TestCase):
    """Shared fixture plumbing: build the TESTING library, wire the hooks."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.work = pathlib.Path(cls.temp.name)

    def build_library(self, name, defines=('-DMEMREDUCT_TESTING',)):
        target = self.work / name
        flags = ['-std=c11', '-Wall', '-Wextra', '-Werror', '-pedantic',
                 '-shared', '-fPIC', '-I', str(ROOT / 'native')]
        subprocess.run(['cc', *flags, *defines,
                        str(ROOT / 'native/workingset_helper.c'),
                        '-o', str(target)], check=True)
        return ctypes.CDLL(str(target))

    def install_hooks(self, library, proc, gone=()):
        """Pin fixture PIDs: a genuine fd except for pids declared gone."""
        if not hasattr(self, '_hook_refs'):
            self._hook_refs = []

        def _pidfd(pid):
            if pid in gone:
                ctypes.set_errno(errno.ESRCH)
                return -1
            return os.dup(0)

        # use_errno=True: the hook's set_errno(ESRCH) must survive into C.
        pidfd_cb = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int64,
                                    use_errno=True)(_pidfd)
        library.mr_workingset_set_pidfd_hook.argtypes = [ctypes.c_void_p]
        library.mr_workingset_set_pidfd_hook.restype = None
        library.mr_workingset_set_pidfd_hook(ctypes.cast(pidfd_cb, ctypes.c_void_p))
        self._hook_refs.append(pidfd_cb)

        calls = []

        # Mirror of the kernel's struct iovec on LP64: {void* base; size_t len}.
        class IovecMirror(ctypes.Structure):
            _fields_ = [('iov_base', ctypes.c_void_p), ('iov_len', ctypes.c_size_t)]

        def _madvise(pidfd, iov, vlen, advice, flags):
            length = int(iov[0].iov_len) if vlen > 0 else 0
            calls.append({'pidfd': pidfd, 'length': length, 'advice': advice})
            if self.on_madvise is not None:
                # R8-R3 (A): a callback may override the return value to
                # simulate short/zero/negative/partial kernel behaviour.
                overridden = self.on_madvise(calls[-1])
                if overridden is not None:
                    return overridden
            return length

        # use_errno=True here too: a test backend that reports failure must
        # be able to set the C errno the helper will read (R8-R3 A).
        madvise_cb = ctypes.CFUNCTYPE(
            ctypes.c_long, ctypes.c_int, ctypes.POINTER(IovecMirror),
            ctypes.c_size_t, ctypes.c_int, ctypes.c_uint, use_errno=True)(_madvise)
        library.mr_workingset_set_madvise_backend.argtypes = [ctypes.c_void_p]
        library.mr_workingset_set_madvise_backend.restype = None
        library.mr_workingset_set_madvise_backend(ctypes.cast(madvise_cb, ctypes.c_void_p))
        self._hook_refs.append(madvise_cb)
        self.madvise_calls = calls
        self.on_madvise = None

    def set_proc_env(self, proc):
        self.previous_env = {key: os.environ.get(key) for key in
                             ('MEMREDUCT_TEST_PROC_ROOT', 'MEMREDUCT_TEST_SYS_ROOT')}
        os.environ['MEMREDUCT_TEST_PROC_ROOT'] = str(proc.proc)
        os.environ['MEMREDUCT_TEST_SYS_ROOT'] = str(proc.sys)

    def restore_env(self):
        for key, value in self.previous_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def make_request(self, pid, start_time, exe_target, uid=None,
                     maps='0x1000-0x11000 r--p 00000000 00:00 0 \n',
                     max_bytes=1 * KIIB * KIIB, max_batches=8,
                     reserve_bytes=WS_RESERVE_FLOOR_BYTES,
                     scope_hash=None, region_digest=None):
        req = MrWorkingsetRequest()
        req.protocol = PROTOCOL
        req.action = ACTION_PROCESS
        req.pid = pid
        req.start_time = start_time
        req.caller_uid = os.geteuid()  # a claim only; never used as authority
        digest = hashlib.sha256(exe_target.encode()).digest()
        for i, byte in enumerate(digest):
            req.exe_digest[i] = byte
        req.exe_digest_valid = 1
        if scope_hash is None or region_digest is None:
            # Compute the same FNV-1a digest the C scan computes, so the
            # TOCTOU step 5 comparison passes. Kept in lock-step with
            # scan_maps() by the digest-shape test below.
            digest_value = python_mapping_digest(maps)
            scope_hash = digest_value if scope_hash is None else scope_hash
            region_digest = digest_value if region_digest is None else region_digest
        req.scope_hash = scope_hash
        req.region_digest = region_digest
        req.max_bytes = max_bytes
        req.max_batches = max_batches
        req.reserve_bytes = reserve_bytes
        self._pending_maps = maps
        self._pending_uid = os.geteuid() if uid is None else uid
        return req

    def provision_target(self, proc, pid, request):
        proc.add(pid, request.start_time, f'/fixture/app-{pid}', request.caller_uid
                 if request.caller_uid else os.geteuid(),
                 maps=getattr(self, '_pending_maps',
                              '0x1000-0x11000 r--p 00000000 00:00 0 \n'))
        # The fixture status file must carry the uid the request claims, so a
        # mismatch test overrides the file rather than chown'ing anything.
        (proc.proc / str(pid) / 'status').write_text(
            f'Name:\tfake\nUid:\t{request.caller_uid}\t{request.caller_uid}\t'
            f'{request.caller_uid}\t{request.caller_uid}\n')

    def run_request(self, library, request, invoking_uid=None):
        library.mr_workingset_run.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
                                              ctypes.c_void_p]
        library.mr_workingset_run.restype = ctypes.c_int
        reply = MrWorkingsetReply()
        uid = os.geteuid() if invoking_uid is None else invoking_uid
        rc = library.mr_workingset_run(ctypes.byref(request), uid, ctypes.byref(reply))
        return rc, reply


# ---------------------------------------------------------------------------
# ctypes mirrors. Sizes are NEVER hardcoded: the ABI guard asks the C compiler
# for the true sizeof() and the mirrors are checked against it.
# ---------------------------------------------------------------------------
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
        # R8-R1 (A2): validity flags for the MemAvailable pair (repurposed
        # reserved bytes; same struct size). 0 = the reading FAILED.
        ('mem_available_before_valid', ctypes.c_uint8),
        ('mem_available_after_valid', ctypes.c_uint8),
        ('psi_before_valid', ctypes.c_uint8),
        ('psi_after_valid', ctypes.c_uint8),
        ('reserved', ctypes.c_uint8 * 2),
    ]


class MrWorkingsetMglruAge(ctypes.Structure):
    _fields_ = [
        ('state', ctypes.c_uint32),
        ('generation', ctypes.c_uint32),
        ('oldest_ts_ms', ctypes.c_uint64),
        ('newest_ts_ms', ctypes.c_uint64),
    ]


FNV_OFFSET = 14695981039346656037
FNV_PRIME = 1099511628211


def python_mapping_digest(maps_text):
    """Mirror of scan_maps(): FNV-1a over eligible ranges' start/end.

    Eligible = readable, private, not a kernel-special [name] range. If the C
    scan and this mirror ever drift, the self-targeted real test fails
    closed with IDENTITY_CHANGED — which is the safe direction.
    """
    digest = FNV_OFFSET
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
                    digest = (digest * FNV_PRIME) % (1 << 64)
    return digest


class TestAbiGuard(WorkingSetTestCase):
    """Ask the C compiler for the real sizeof(); never hardcode it."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.compiler = shutil.which('cc')
        if cls.compiler is None:
            raise unittest.SkipTest('no cc compiler available')

    def probe_sizes(self):
        source = r'''
#include "workingset_helper.h"
#include <stdio.h>
int main(void) {
    printf("%zu %zu %zu\n",
           sizeof(struct mr_workingset_request),
           sizeof(struct mr_workingset_reply),
           sizeof(struct mr_workingset_mglru_age));
    return 0;
}
'''
        probe = self.work / 'abi-probe.c'
        probe.write_text(source)
        out = self.work / 'abi-probe'
        subprocess.run([self.compiler, '-std=c11', '-Wall', '-Wextra', '-Werror',
                        '-pedantic', '-I', str(ROOT / 'native'),
                        str(probe), '-o', str(out)], check=True)
        sizes = subprocess.run([str(out)], capture_output=True, text=True,
                               check=True).stdout.split()
        return tuple(int(x) for x in sizes)

    def test_ctypes_mirrors_match_c_sizes_exactly(self):
        c_request, c_reply, c_mglru = self.probe_sizes()
        self.assertEqual(ctypes.sizeof(MrWorkingsetRequest), c_request)
        self.assertEqual(ctypes.sizeof(MrWorkingsetReply), c_reply)
        self.assertEqual(ctypes.sizeof(MrWorkingsetMglruAge), c_mglru)

    def test_header_contract_constants_are_still_the_ones_documented(self):
        header = (ROOT / 'native' / 'workingset_helper.h').read_text()
        self.assertIn('#define MR_WORKINGSET_PROTOCOL_VERSION 1', header)
        self.assertIn('#define MR_WORKINGSET_MAX_BYTES_HARD', header)
        self.assertIn('#define MR_WORKINGSET_MAX_BATCHES      64u', header)
        self.assertIn('#define MR_WORKINGSET_BATCH_BYTES', header)


class TestRequestValidation(WorkingSetTestCase):
    """Structural rejection: nothing may run on a malformed request."""

    def setUp(self):
        self.proc = MockProc(self.work / f'ws-{self.id()}')
        self.library = self.build_library(f'libws-val-{self.id()}.so')
        self.install_hooks(self.library, self.proc)
        self.set_proc_env(self.proc)
        self.addCleanup(self.restore_env)

    def test_valid_process_request_passes_validation(self):
        request = self.make_request(pid=4242, start_time=4242,
                                    exe_target='/fixture/app-4242')
        self.provision_target(self.proc, 4242, request)
        library = self.library
        library.mr_workingset_validate.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
                                                   ctypes.c_void_p]
        library.mr_workingset_validate.restype = ctypes.c_int
        reply = MrWorkingsetReply()
        rc = library.mr_workingset_validate(ctypes.byref(request), os.geteuid(),
                                            ctypes.byref(reply))
        self.assertEqual(rc, WS_OK)
        self.assertEqual(reply.status, WS_OK)
        self.assertEqual(reply.protocol, PROTOCOL)

    def test_wrong_protocol_is_a_bad_request(self):
        request = self.make_request(pid=4242, start_time=4242,
                                    exe_target='/fixture/app-4242')
        request.protocol = PROTOCOL + 1
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_BAD_REQUEST)
        self.assertEqual(reply.status, WS_BAD_REQUEST)

    def test_unknown_action_is_a_bad_request(self):
        request = self.make_request(pid=4242, start_time=4242,
                                    exe_target='/fixture/app-4242')
        request.action = 99
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_BAD_REQUEST)

    def test_over_hard_budget_is_refused_not_truncated(self):
        request = self.make_request(pid=4242, start_time=4242,
                                    exe_target='/fixture/app-4242',
                                    max_bytes=MAX_BYTES_HARD + 1)
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_BUDGET_REFUSED)
        self.assertEqual(reply.status, WS_BUDGET_REFUSED)
        self.assertEqual(reply.requested_bytes, MAX_BYTES_HARD + 1,
                         'the request must be echoed, never silently reduced')
        self.assertEqual(reply.advised_bytes, 0)
        self.assertEqual(self.madvise_calls, [])

    def test_max_batches_zero_is_a_bad_request(self):
        request = self.make_request(pid=4242, start_time=4242,
                                    exe_target='/fixture/app-4242',
                                    max_batches=0)
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_BAD_REQUEST)

    def test_proc_without_digest_is_refused_not_skipped(self):
        request = self.make_request(pid=4242, start_time=4242,
                                    exe_target='/fixture/app-4242')
        request.exe_digest_valid = 0
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_BAD_REQUEST)

    def test_scope_name_shape_is_enforced(self):
        library = self.library
        library.mr_workingset_validate.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
                                                   ctypes.c_void_p]
        library.mr_workingset_validate.restype = ctypes.c_int

        def scope_status(name):
            request = MrWorkingsetRequest()
            request.protocol = PROTOCOL
            request.action = ACTION_SCOPE
            request.app_scope = name.encode()[:64]
            request.max_batches = 1
            reply = MrWorkingsetReply()
            rc = library.mr_workingset_validate(ctypes.byref(request), os.geteuid(),
                                                ctypes.byref(reply))
            return rc

        self.assertEqual(scope_status('app-editor'), WS_OK)
        self.assertEqual(scope_status('app-ed itor'), WS_BAD_REQUEST)
        self.assertEqual(scope_status('app-ed;itor'), WS_BAD_REQUEST)
        self.assertEqual(scope_status('app-$(reboot)'), WS_BAD_REQUEST)
        self.assertEqual(scope_status('app-'), WS_BAD_REQUEST)
        self.assertEqual(scope_status('editor'), WS_BAD_REQUEST)
        self.assertEqual(scope_status('app-' + 'a' * 60), WS_BAD_REQUEST)

    def test_structurally_valid_scope_run_is_not_delegated(self):
        request = MrWorkingsetRequest()
        request.protocol = PROTOCOL
        request.action = ACTION_SCOPE
        request.app_scope = b'app-editor'
        request.max_batches = 1
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_NOT_DELEGATED)
        self.assertEqual(reply.status, WS_NOT_DELEGATED)
        self.assertEqual(self.madvise_calls, [])


class TestToctou(WorkingSetTestCase):
    """The five-step review must reject a target that changed its identity."""

    def setUp(self):
        self.proc = MockProc(self.work / f'ws-{self.id()}')
        self.library = self.build_library(f'libws-toctou-{self.id()}.so')
        self.install_hooks(self.library, self.proc)
        self.set_proc_env(self.proc)
        self.addCleanup(self.restore_env)

    def test_start_time_mismatch_is_target_gone(self):
        self.proc.add(4242, start_time=999, exe_target='/fixture/app-4242',
                      uid=os.geteuid())
        request = self.make_request(pid=4242, start_time=111,
                                    exe_target='/fixture/app-4242')
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_TARGET_GONE)
        self.assertEqual(reply.error_code, errno.ESRCH)
        self.assertEqual(self.madvise_calls, [])

    def test_exe_digest_mismatch_is_identity_changed(self):
        self.proc.add(4242, start_time=4242, exe_target='/fixture/app-4242',
                      uid=os.geteuid())
        request = self.make_request(pid=4242, start_time=4242,
                                    exe_target='/somewhere/else')
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_IDENTITY_CHANGED)
        self.assertEqual(self.madvise_calls, [])

    def test_uid_mismatch_is_wrong_owner(self):
        self.proc.add(4242, start_time=4242, exe_target='/fixture/app-4242',
                      uid=os.geteuid())
        request = self.make_request(pid=4242, start_time=4242,
                                    exe_target='/fixture/app-4242')
        # The invoking uid comes from the caller of the run, NEVER from the
        # request's own caller_uid field: prove the field alone cannot pass.
        rc, reply = self.run_request(self.library, request,
                                     invoking_uid=os.geteuid() + 1)
        self.assertEqual(rc, WS_WRONG_OWNER)
        self.assertEqual(reply.error_code, errno.EACCES)
        self.assertEqual(self.madvise_calls, [])

    def test_pidfd_failure_is_target_gone(self):
        request = self.make_request(pid=7777, start_time=7777,
                                    exe_target='/fixture/app-7777')
        # No fixture entry and the hook refuses 7777 outright.
        pidfd_cb_holder = self._hook_refs[0]
        del pidfd_cb_holder  # keep flake quiet; hook already handles `gone`
        self.install_hooks(self.library, self.proc, gone=(7777,))
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_TARGET_GONE)
        self.assertEqual(reply.error_code, errno.ESRCH)
        self.assertEqual(self.madvise_calls, [])

    def test_mapping_digest_mismatch_is_identity_changed(self):
        maps = '0x1000-0x11000 r--p 00000000 00:00 0 \n'
        self.proc.add(4242, start_time=4242, exe_target='/fixture/app-4242',
                      uid=os.geteuid(), maps=maps)
        request = self.make_request(pid=4242, start_time=4242,
                                    exe_target='/fixture/app-4242',
                                    maps=maps,
                                    scope_hash=python_mapping_digest(maps) ^ 1)
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_IDENTITY_CHANGED)
        self.assertEqual(self.madvise_calls, [])

    def test_all_five_steps_pass_then_madvise_runs(self):
        maps = '0x1000-0x11000 r--p 00000000 00:00 0 \n'
        self.proc.add(4242, start_time=4242, exe_target='/fixture/app-4242',
                      uid=os.geteuid(), maps=maps)
        request = self.make_request(pid=4242, start_time=4242,
                                    exe_target='/fixture/app-4242', maps=maps)
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_OK)
        self.assertEqual(len(self.madvise_calls), 1)
        self.assertEqual(self.madvise_calls[0]['advice'], MADV_PAGEOUT)
        self.assertEqual(reply.advised_bytes, 0x10000)
        self.assertEqual(reply.accepted_bytes, 0x10000)
        self.assertEqual(reply.batches_accepted, 1)


class TestPressureGates(WorkingSetTestCase):
    """Each of the four gates has its own reason; none may be silent."""

    def setUp(self):
        self.proc = MockProc(self.work / f'ws-{self.id()}')
        self.library = self.build_library(f'libws-gate-{self.id()}.so')
        self.install_hooks(self.library, self.proc)
        self.set_proc_env(self.proc)
        self.addCleanup(self.restore_env)
        self.maps = ('0x1000-0x11000 r--p 00000000 00:00 0 \n'
                     '0x20000-0x30000 r--p 00000000 00:00 0 \n')

    def test_gate1_zram_near_full_refuses_before_anything_runs(self):
        # data/disksize = 14.7/15.4 = 95.8% >= 90%: the machine's real 2026-11
        # shape, and exactly the case where pushing more pages out is harm.
        self.proc.set_zram_mm_stat(orig=14745600000, disksize=15400000000)
        request = self.make_request(pid=4242, start_time=4242,
                                    exe_target='/fixture/app-4242', maps=self.maps)
        self.provision_target(self.proc, 4242, request)
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_PRESSURE_REFUSED)
        self.assertEqual(reply.pressure_reason, PRESSURE_ZRAM_NEAR_FULL)
        self.assertEqual(reply.stopped_by_pressure, 1)
        self.assertEqual(reply.advised_bytes, 0)
        self.assertEqual(self.madvise_calls, [])

    def test_gate1_uses_the_data_over_disksize_ratio_not_absolute_size(self):
        # Exactly 90% trips the >= gate (the boundary belongs to refusal);
        # 1 GiB used of a huge device at 58% is NOT near-full even though a
        # naive absolute-size comparison would say otherwise.
        self.proc.set_zram_mm_stat(orig=13860000000, disksize=15400000000)  # 90.0%
        request = self.make_request(pid=4242, start_time=4242,
                                    exe_target='/fixture/app-4242', maps=self.maps)
        self.provision_target(self.proc, 4242, request)
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_PRESSURE_REFUSED,
                         'exactly 90% still trips the >= gate')
        self.assertEqual(reply.pressure_reason, PRESSURE_ZRAM_NEAR_FULL)
        self.proc.set_zram_mm_stat(orig=9000000000, disksize=15400000000)  # 58%
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_OK)
        self.assertEqual(reply.pressure_reason, PRESSURE_NONE)

    def test_gate2_disk_swap_pswpin_growth_stops_mid_run(self):
        self.proc.set_swaps(('zram0', 'sda2'))
        self.proc.set_vmstat(100)
        request = self.make_request(pid=4242, start_time=4242,
                                    exe_target='/fixture/app-4242',
                                    maps=self.maps, max_bytes=0x20000)
        self.provision_target(self.proc, 4242, request)

        def after_first_madvise(_call):
            # The disk device starts taking swap-in traffic mid-run.
            self.proc.set_vmstat(500)

        self.on_madvise = after_first_madvise
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_PARTIAL)
        self.assertEqual(reply.pressure_reason, PRESSURE_DISK_SWAP_ACTIVE)
        self.assertEqual(reply.stopped_by_pressure, 1)
        self.assertEqual(reply.batches_attempted, 1)
        self.assertEqual(reply.advised_bytes, 0x10000)

    def test_gate3_psi_high_refuses_with_the_psi_reason(self):
        self.proc.set_psi('10.50')  # avg300 = 1050 centi > 1000 stop line
        request = self.make_request(pid=4242, start_time=4242,
                                    exe_target='/fixture/app-4242', maps=self.maps)
        self.provision_target(self.proc, 4242, request)
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_PRESSURE_REFUSED)
        self.assertEqual(reply.pressure_reason, PRESSURE_PSI_HIGH)
        self.assertEqual(self.madvise_calls, [])

    def test_gate4_memavail_floor_refuses_at_the_first_batch(self):
        self.proc.set_meminfo(1024)  # 1 MiB available
        request = self.make_request(pid=4242, start_time=4242,
                                    exe_target='/fixture/app-4242',
                                    maps=self.maps,
                                    reserve_bytes=WS_RESERVE_FLOOR_BYTES)
        self.provision_target(self.proc, 4242, request)
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_PRESSURE_REFUSED)
        self.assertEqual(reply.pressure_reason, PRESSURE_MEMAVAIL_FLOOR)
        self.assertEqual(reply.batches_attempted, 0)
        self.assertEqual(self.madvise_calls, [])


class TestBatchStops(WorkingSetTestCase):
    """A stop between batches reports PARTIAL plus the honest byte count."""

    def setUp(self):
        self.proc = MockProc(self.work / f'ws-{self.id()}')
        self.library = self.build_library(f'libws-batch-{self.id()}.so')
        self.install_hooks(self.library, self.proc)
        self.set_proc_env(self.proc)
        self.addCleanup(self.restore_env)
        self.maps = ('0x1000-0x11000 r--p 00000000 00:00 0 \n'
                     '0x20000-0x30000 r--p 00000000 00:00 0 \n')

    def test_pressure_rising_after_batch_one_stops_with_partial(self):
        request = self.make_request(pid=4242, start_time=4242,
                                    exe_target='/fixture/app-4242',
                                    maps=self.maps, max_bytes=0x20000)
        self.provision_target(self.proc, 4242, request)

        def after_first_madvise(_call):
            self.proc.set_psi('12.00')  # pressure surges between batches

        self.on_madvise = after_first_madvise
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_PARTIAL)
        self.assertEqual(reply.status, WS_PARTIAL)
        self.assertEqual(reply.pressure_reason, PRESSURE_PSI_HIGH)
        self.assertEqual(reply.stopped_by_pressure, 1)
        self.assertEqual(reply.batches_attempted, 1)
        self.assertEqual(reply.batches_accepted, 1)
        self.assertEqual(reply.advised_bytes, 0x10000,
                         'advised bytes must be what actually ran, not the plan')

    def test_memavail_floor_between_batches_stops_with_partial(self):
        request = self.make_request(pid=4242, start_time=4242,
                                    exe_target='/fixture/app-4242',
                                    maps=self.maps, max_bytes=0x20000,
                                    reserve_bytes=WS_RESERVE_FLOOR_BYTES)
        self.provision_target(self.proc, 4242, request)

        def after_first_madvise(_call):
            self.proc.set_meminfo(512 * 1024)  # 500 MiB: below the 512 MiB floor

        self.on_madvise = after_first_madvise
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_PARTIAL)
        self.assertEqual(reply.pressure_reason, PRESSURE_MEMAVAIL_FLOOR)
        self.assertEqual(reply.advised_bytes, 0x10000)

    def test_process_dying_mid_run_is_reported(self):
        request = self.make_request(pid=4242, start_time=4242,
                                    exe_target='/fixture/app-4242',
                                    maps=self.maps, max_bytes=0x20000)
        self.provision_target(self.proc, 4242, request)

        def after_first_madvise(_call):
            # The target exits between batches: start_time must vanish.
            (self.proc.proc / '4242' / 'stat').write_text('gone\n')

        self.on_madvise = after_first_madvise
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_TARGET_GONE)
        self.assertEqual(reply.advised_bytes, 0x10000,
                         'the first batch still happened and must be counted')


class TestMglruProbe(WorkingSetTestCase):
    """The sysfs probe: absent path -> UNSUPPORTED; present-but-featureless
    (real machine: /sys/kernel/mm/lru_gen with only enabled/min_ttl_ms) ->
    UNREADABLE, never a faked age."""

    def setUp(self):
        self.proc = MockProc(self.work / f'ws-{self.id()}')
        self.library = self.build_library(f'libws-mglru-{self.id()}.so')
        self.set_proc_env(self.proc)
        self.addCleanup(self.restore_env)

    def test_absent_mglru_is_unsupported_and_zeroed(self):
        library = self.library
        library.mr_workingset_mglru_probe.argtypes = [ctypes.c_void_p]
        library.mr_workingset_mglru_probe.restype = ctypes.c_int
        age = MrWorkingsetMglruAge()
        age.state = MGLRU_AVAILABLE  # dirtied on purpose: probe must clear it
        rc = library.mr_workingset_mglru_probe(ctypes.byref(age))
        self.assertEqual(rc, MGLRU_UNSUPPORTED)
        self.assertEqual(age.state, MGLRU_UNSUPPORTED)
        self.assertEqual(age.generation, 0)
        self.assertEqual(age.oldest_ts_ms, 0)

    def test_present_but_featureless_mglru_is_unreadable_not_faked(self):
        (self.proc.sys / 'kernel' / 'mm' / 'lru_gen').mkdir(parents=True)
        library = self.library
        library.mr_workingset_mglru_probe.argtypes = [ctypes.c_void_p]
        library.mr_workingset_mglru_probe.restype = ctypes.c_int
        age = MrWorkingsetMglruAge()
        rc = library.mr_workingset_mglru_probe(ctypes.byref(age))
        self.assertEqual(rc, MGLRU_UNREADABLE,
                         'present but unusable must not silently claim support')

    def test_no_debugfs_fallback_exists_in_the_source(self):
        source = (ROOT / 'native' / 'workingset_helper.c').read_text()
        self.assertNotIn('debugfs', source)
        self.assertNotIn('/sys/kernel/debug', source)


class TestMappingDigestShape(WorkingSetTestCase):
    """The eligible-range rule the digest covers, checked through the library."""

    def setUp(self):
        self.proc = MockProc(self.work / f'ws-{self.id()}')
        self.library = self.build_library(f'libws-digest-{self.id()}.so')
        self.set_proc_env(self.proc)
        self.addCleanup(self.restore_env)

    def test_python_mirror_agrees_with_the_c_scan(self):
        library = self.library
        library.mr_workingset_test_mapping_digest.argtypes = [ctypes.c_int64]
        library.mr_workingset_test_mapping_digest.restype = ctypes.c_uint64
        maps = ('\n'.join([
            mapping(0x10000, 0x20000, 'r--p', inode=0),                 # keep
            mapping(0x20000, 0x30000, 'r--p', inode=7, path='/lib/a.so'),  # keep
            mapping(0x30000, 0x40000, 'rw-p', inode=8, path='/lib/b.so'),  # writable file: skip
            mapping(0x40000, 0x50000, 'rw-s', inode=9, path='/lib/c.so'),  # shared: skip
            mapping(0x50000, 0x60000, 'r--p', path='[vdso]'),           # special: skip
            mapping(0x60000, 0x70000, 'r--p', path='[stack]'),          # special: skip
        ]))
        self.proc.add(4242, start_time=4242, exe_target='/fixture/app-4242',
                      uid=os.geteuid(), maps=maps)
        c_digest = library.mr_workingset_test_mapping_digest(4242)
        self.assertEqual(c_digest, python_mapping_digest(maps))

    def test_digest_changes_when_a_range_moves(self):
        library = self.library
        library.mr_workingset_test_mapping_digest.argtypes = [ctypes.c_int64]
        library.mr_workingset_test_mapping_digest.restype = ctypes.c_uint64
        maps_a = mapping(0x10000, 0x20000, 'r--p')
        maps_b = mapping(0x11000, 0x20000, 'r--p')
        self.proc.add(4242, start_time=4242, exe_target='/fixture/app-4242',
                      uid=os.geteuid(), maps=maps_a)
        digest_a = library.mr_workingset_test_mapping_digest(4242)
        self.proc.add(4243, start_time=4243, exe_target='/fixture/app-4243',
                      uid=os.geteuid(), maps=maps_b)
        digest_b = library.mr_workingset_test_mapping_digest(4243)
        self.assertNotEqual(digest_a, digest_b)


class TestSelfTargetedRealRun(unittest.TestCase):
    """Opt-in: the only real process_madvise this suite may ever issue is
    against the test process itself (MEMREDUCT_REAL_WORKINGSET_TEST=1)."""

    @classmethod
    def setUpClass(cls):
        if os.environ.get('MEMREDUCT_REAL_WORKINGSET_TEST') != '1':
            raise unittest.SkipTest(
                'set MEMREDUCT_REAL_WORKINGSET_TEST=1 to run the self-targeted probe')

    def test_run_against_our_own_pid_reports_honestly(self):
        library_dir = self.work = pathlib.Path(tempfile.mkdtemp(prefix='wsreal'))
        self.addCleanup(shutil.rmtree, library_dir, ignore_errors=True)
        target = library_dir / 'libws-prod.so'
        subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-pedantic',
                        '-shared', '-fPIC', '-I', str(ROOT / 'native'),
                        str(ROOT / 'native/workingset_helper.c'),
                        '-o', str(target)], check=True)
        library = ctypes.CDLL(str(target))

        pid = os.getpid()
        stat = pathlib.Path(f'/proc/{pid}/stat').read_text()
        start_time = int(stat.rsplit(')', 1)[1].split()[STAT_FIELDS_BEFORE_START])
        exe = os.readlink(f'/proc/{pid}/exe')
        digest = hashlib.sha256(exe.encode()).digest()
        maps_text = pathlib.Path(f'/proc/{pid}/maps').read_text()

        request = MrWorkingsetRequest()
        request.protocol = PROTOCOL
        request.action = ACTION_PROCESS
        request.pid = pid
        request.start_time = start_time
        request.caller_uid = os.geteuid()
        for i, byte in enumerate(digest):
            request.exe_digest[i] = byte
        request.exe_digest_valid = 1
        request.scope_hash = python_mapping_digest(maps_text)
        request.region_digest = request.scope_hash
        request.max_bytes = 64 * KIIB * KIIB
        request.max_batches = 1
        request.reserve_bytes = WS_RESERVE_FLOOR_BYTES

        library.mr_workingset_run.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
                                              ctypes.c_void_p]
        library.mr_workingset_run.restype = ctypes.c_int
        reply = MrWorkingsetReply()
        rc = library.mr_workingset_run(ctypes.byref(request), os.geteuid(),
                                       ctypes.byref(reply))
        self.assertIn(rc, (WS_OK, WS_PRESSURE_REFUSED, WS_PARTIAL, WS_IO_ERROR),
                      f'unexpected status {rc} from a self-targeted run')
        self.assertEqual(reply.protocol, PROTOCOL)
        self.assertLessEqual(reply.accepted_bytes, reply.advised_bytes)
        print(f'\nreal self-targeted run: status={rc} '
              f'advised={reply.advised_bytes} accepted={reply.accepted_bytes} '
              f'reason={reply.pressure_reason}')


class TestFailClosedTelemetry(WorkingSetTestCase):
    """R8-R1 (A2/A3, issue D): every refusal below must happen BEFORE any
    write lands, and a mid-run telemetry loss must stop further batches.
    The proof in every case is madvise_calls == [] or a bounded call count
    plus the explicit unavailable status."""

    def setUp(self):
        self.proc = MockProc(self.work / f'ws-{self.id()}')
        self.library = self.build_library(f'libws-fc-{self.id()}.so')
        self.install_hooks(self.library, self.proc)
        self.set_proc_env(self.proc)
        self.addCleanup(self.restore_env)
        self.maps = '0x1000-0x11000 r--p 00000000 00:00 0 \n'

    def make_valid(self, **kw):
        kw.setdefault('maps', self.maps)
        request = self.make_request(pid=4242, start_time=4242,
                                    exe_target='/fixture/app-4242', **kw)
        self.provision_target(self.proc, 4242, request)
        return request

    def test_memavail_unreadable_before_first_batch_zero_writes(self):
        # R8-R1 (A2): unreadable MemAvailable is a refusal, not "infinite".
        (self.proc.proc / 'meminfo').write_text('corrupt garbage\n')
        request = self.make_valid()
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_MEASUREMENT_UNAVAILABLE)
        self.assertEqual(reply.batches_attempted, 0)
        self.assertEqual(self.madvise_calls, [])
        self.assertEqual(reply.mem_available_before_valid, 0)

    def test_memavail_missing_file_zero_writes(self):
        (self.proc.proc / 'meminfo').unlink()
        request = self.make_valid()
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_MEASUREMENT_UNAVAILABLE)
        self.assertEqual(self.madvise_calls, [])
        self.assertEqual(reply.mem_available_before_valid, 0)

    def test_memavail_dies_after_batch_one_stops_further_batches(self):
        # Two ranges => at least two batches; the telemetry dies after the
        # first write. The second batch must NOT be issued.
        two = self.maps + '0x20000-0x30000 r--p 00000000 00:00 0 \n'
        request = self.make_valid(max_bytes=2 * 0x10000, maps=two)

        def kill_meminfo(_call):
            (self.proc.proc / 'meminfo').unlink()

        self.on_madvise = kill_meminfo
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(len(self.madvise_calls), 1,
                         'no batch may follow a lost MemAvailable reading')
        self.assertEqual(reply.batches_attempted, 1)
        self.assertIn(rc, (WS_PARTIAL, WS_MEASUREMENT_UNAVAILABLE))
        self.assertEqual(reply.pressure_reason, PRESSURE_TELEMETRY_UNAVAILABLE)

    def test_swaps_unreadable_refuses_with_telemetry_reason(self):
        # R8-R1 (A3): unreadable /proc/swaps is UNKNOWN swap state — refuse.
        (self.proc.proc / 'swaps').write_text(
            'Filename\t\tType\t\tSize\t\tUsed\t\tPriority\n'
            'garbage without valid columns\n')
        request = self.make_valid()
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_PRESSURE_REFUSED)
        self.assertEqual(reply.pressure_reason, PRESSURE_TELEMETRY_UNAVAILABLE)
        self.assertEqual(self.madvise_calls, [])

    def test_swaps_absent_is_verified_no_swap_and_runs(self):
        # The OTHER branch: a readable, EMPTY swaps file is VERIFIED no-swap;
        # gates 1-2 are legitimately skipped and the run proceeds.
        (self.proc.proc / 'swaps').write_text('Filename\t\tType\t\tSize\n')
        request = self.make_valid()
        rc, reply = self.run_request(self.library, request)
        self.assertNotEqual(rc, WS_PRESSURE_REFUSED)
        self.assertNotEqual(reply.pressure_reason, PRESSURE_TELEMETRY_UNAVAILABLE)

    def test_zram_present_but_mm_stat_missing_refuses(self):
        self.proc.set_swaps(('zram0',))
        # zram0 exists in /proc/swaps but its sysfs evidence is absent —
        # the fixture pre-populates mm_stat/disksize, so remove them.
        import shutil
        shutil.rmtree(self.proc.sys / 'block' / 'zram0')
        request = self.make_valid()
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_PRESSURE_REFUSED)
        self.assertEqual(reply.pressure_reason, PRESSURE_TELEMETRY_UNAVAILABLE)
        self.assertEqual(self.madvise_calls, [])

    def test_psi_unreadable_refuses_zero_writes(self):
        (self.proc.proc / 'pressure' / 'memory').unlink()
        request = self.make_valid()
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_PRESSURE_REFUSED)
        self.assertEqual(reply.pressure_reason, PRESSURE_TELEMETRY_UNAVAILABLE)
        self.assertEqual(self.madvise_calls, [])

    def test_pswpin_unreadable_with_disk_swap_refuses(self):
        self.proc.set_swaps(('/dev/sda2',))
        (self.proc.proc / 'vmstat').unlink()
        request = self.make_valid()
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_PRESSURE_REFUSED)
        self.assertEqual(reply.pressure_reason, PRESSURE_TELEMETRY_UNAVAILABLE)
        self.assertEqual(self.madvise_calls, [])

    def test_reserve_below_floor_is_refused_before_any_read(self):
        # R8-R1 (A4): a caller cannot waive the headroom by passing 0 (or
        # anything under the approved floor); refused with zero kernel reads
        # of the target's memory.
        request = self.make_valid(reserve_bytes=1)
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_BAD_REQUEST)
        self.assertEqual(self.madvise_calls, [])

    def test_inter_batch_maps_change_is_identity_changed(self):
        # R8-R1 (A1): a re-map between batches must invalidate the SAVED
        # ranges — the old addresses are never used after the digest moves.
        two = self.maps + '0x20000-0x30000 r--p 00000000 00:00 0 \n'
        request = self.make_valid(max_bytes=2 * 0x10000, maps=two)

        def remap(_call):
            (self.proc.proc / '4242' / 'maps').write_text(
                '0x99900000-0x99901000 r--p 00000000 00:00 0 \n')

        self.on_madvise = remap
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(len(self.madvise_calls), 1,
                         'stale ranges must not be reused')
        self.assertEqual(rc, WS_IDENTITY_CHANGED)

    def test_inter_batch_exe_change_is_identity_changed(self):
        two = self.maps + '0x20000-0x30000 r--p 00000000 00:00 0 \n'
        request = self.make_valid(max_bytes=2 * 0x10000, maps=two)

        def swap_exe(_call):
            p = self.proc.proc / '4242' / 'exe'
            p.unlink()
            p.symlink_to('/fixture/app-other')

        self.on_madvise = swap_exe
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(len(self.madvise_calls), 1)
        self.assertEqual(rc, WS_IDENTITY_CHANGED)

    def test_inter_batch_uid_flip_stops(self):
        two = self.maps + '0x20000-0x30000 r--p 00000000 00:00 0 \n'
        request = self.make_valid(max_bytes=2 * 0x10000, maps=two)

        def flip_uid(_call):
            p = self.proc.proc / '4242' / 'status'
            p.write_text('Name:\tfake\nUid:\t0\t0\t0\t0\n')

        self.on_madvise = flip_uid
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(len(self.madvise_calls), 1)
        self.assertEqual(rc, WS_WRONG_OWNER)


class TestStaticDiscipline(WorkingSetTestCase):
    """The zero-write, zero-kill discipline, enforced over the sources."""

    def test_core_sources_contain_no_forbidden_capability(self):
        for name in ('workingset_helper.c', 'workingset_main.c'):
            source = (ROOT / 'native' / name).read_text()
            for forbidden in FORBIDDEN_IN_CORE:
                self.assertNotIn(forbidden, source,
                                 f'{name} must not contain {forbidden}')

    def test_helper_core_never_touches_argv(self):
        source = (ROOT / 'native' / 'workingset_helper.c').read_text()
        self.assertNotIn('argv', source)

    def test_entry_argv_is_only_the_fixed_request_shape(self):
        source = (ROOT / 'native' / 'workingset_main.c').read_text()
        self.assertIn('strcmp(argv[1], "--request")', source)
        self.assertNotIn('popen', source)
        self.assertNotIn('execl', source)
        self.assertNotIn('execv', source)

    def test_only_the_two_declared_syscalls_are_called(self):
        source = (ROOT / 'native' / 'workingset_helper.c').read_text()
        syscall_names = []
        for line in source.splitlines():
            stripped = line.strip()
            if stripped.startswith('return syscall(') or 'syscall(__NR_' in stripped:
                if '__NR_process_madvise' in stripped:
                    syscall_names.append('process_madvise')
                elif '__NR_pidfd_open' in stripped:
                    syscall_names.append('pidfd_open')
        self.assertEqual(sorted(set(syscall_names)), ['pidfd_open', 'process_madvise'])

    def test_testing_injection_points_are_all_inside_the_ifdef(self):
        source = (ROOT / 'native' / 'workingset_helper.c').read_text()
        production = source
        for marker in ('MEMREDUCT_TEST_PROC_ROOT', 'MEMREDUCT_TEST_SYS_ROOT',
                       'mr_workingset_set_pidfd_hook', 'mr_workingset_set_madvise_backend',
                       'mr_workingset_test_set_madvise_errno',
                       'mr_workingset_test_mapping_digest'):
            self.assertIn(marker, source)
            # Strip the #ifdef blocks: the marker must not survive there.
            stripped = source.replace('#ifdef MEMREDUCT_TESTING', '\x00')
            segments = stripped.split('\x00')
            outside = segments[0]
            for segment in segments[1:]:
                if '#endif' in segment:
                    outside += segment.split('#endif', 1)[1]
                else:
                    outside += segment
            self.assertNotIn(marker, outside,
                             f'{marker} leaked outside the MEMREDUCT_TESTING guard')

    def test_run_validates_before_any_identity_work(self):
        source = (ROOT / 'native' / 'workingset_helper.c').read_text()
        run_body = source.split('int mr_workingset_run(')[1].split(
            '\nint mr_workingset_mglru_probe')[0]
        validate_pos = run_body.find('validate_request(req, reply)')
        scope_pos = run_body.find('MR_WS_ACTION_SCOPE')
        toctou_pos = run_body.find('toctou_verify(req, invoking_uid')
        self.assertGreater(validate_pos, 0)
        self.assertLess(validate_pos, toctou_pos,
                        'validation must run before the TOCTOU review')
        self.assertLess(toctou_pos, run_body.find('call_process_madvise'),
                        'the TOCTOU review must complete before the first madvise')


if __name__ == '__main__':
    unittest.main()


class TestProcessMadviseShortReturn(WorkingSetTestCase):
    """R8-R3 (A): process_madvise may return less than the submitted iovec
    length (short), zero, or a negative errno. None of these may be treated
    as a complete success, none may be silently skipped with the run ending
    OK, and nothing may be retried automatically. The shortfall is always
    visible as advised_bytes - accepted_bytes."""

    RANGE_BYTES = 0x10000  # 64 KiB per mapping

    def setUp(self):
        self.proc = MockProc(self.work / f'ws-{self.id()}')
        self.library = self.build_library(f'libws-sr-{self.id()}.so')
        self.install_hooks(self.library, self.proc)
        self.set_proc_env(self.proc)
        self.addCleanup(self.restore_env)
        self.two = ('0x1000-0x11000 r--p 00000000 00:00 0 \n'
                    '0x20000-0x30000 r--p 00000000 00:00 0 \n')

    def make_valid(self, **kw):
        kw.setdefault('maps', self.two)
        request = self.make_request(pid=4242, start_time=4242,
                                    exe_target='/fixture/app-4242',
                                    max_bytes=2 * self.RANGE_BYTES, **kw)
        self.provision_target(self.proc, 4242, request)
        return request

    def test_zero_return_is_reported_not_ok(self):
        request = self.make_valid()
        self.on_madvise = lambda call: 0
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_SHORT_RETURN)
        self.assertEqual(reply.accepted_bytes, 0)
        self.assertEqual(reply.advised_bytes, self.RANGE_BYTES)
        self.assertEqual(reply.batches_rejected, 1)
        self.assertEqual(len(self.madvise_calls), 1, 'no retry, no next batch')

    def test_short_return_accounts_the_processed_part_and_stops(self):
        request = self.make_valid()
        self.on_madvise = lambda call: call['length'] // 4
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_SHORT_RETURN)
        self.assertEqual(reply.accepted_bytes, self.RANGE_BYTES // 4)
        self.assertEqual(reply.advised_bytes, self.RANGE_BYTES)
        self.assertEqual(reply.advised_bytes - reply.accepted_bytes,
                         self.RANGE_BYTES - self.RANGE_BYTES // 4)
        self.assertEqual(len(self.madvise_calls), 1)

    def test_negative_return_is_io_error_with_errno(self):
        request = self.make_valid()

        def fail(call):
            ctypes.set_errno(errno.EIO)
            return -1

        self.on_madvise = fail
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_IO_ERROR)
        self.assertEqual(reply.error_code, errno.EIO)
        self.assertEqual(reply.accepted_bytes, 0)
        self.assertEqual(reply.advised_bytes, 0, 'a failed call advised nothing')
        self.assertEqual(len(self.madvise_calls), 1)

    def test_over_return_is_a_protocol_violation(self):
        request = self.make_valid()
        self.on_madvise = lambda call: call['length'] * 2
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_IO_ERROR)
        self.assertEqual(reply.error_code, errno.EPROTO)
        self.assertEqual(reply.batches_rejected, 1)

    def test_short_on_second_batch_never_yields_ok(self):
        # First batch fully accepted; the second comes back short. The run
        # must stop with WS_SHORT_RETURN — never OK — and the counters must
        # reflect both the full first batch and the partial second one.
        request = self.make_valid()
        state = {'calls': 0}

        def second_short(call):
            state['calls'] += 1
            if state['calls'] >= 2:
                return call['length'] // 2
            return None  # full length

        self.on_madvise = second_short
        rc, reply = self.run_request(self.library, request)
        self.assertEqual(rc, WS_SHORT_RETURN)
        self.assertEqual(len(self.madvise_calls), 2)
        self.assertEqual(reply.batches_accepted, 1)
        self.assertEqual(reply.batches_rejected, 1)
        self.assertEqual(reply.accepted_bytes,
                         self.RANGE_BYTES + self.RANGE_BYTES // 2)
        self.assertEqual(reply.advised_bytes, 2 * self.RANGE_BYTES)
        self.assertLessEqual(reply.accepted_bytes, reply.advised_bytes)

    def test_every_outcome_keeps_accepted_le_advised(self):
        # Invariant sweep: for every kernel behaviour (full, zero, partial,
        # negative) the reply must keep accepted <= advised.
        scenarios = {
            'full': lambda call: None,
            'zero': lambda call: 0,
            'partial': lambda call: call['length'] // 3,
            'negative': lambda call: (ctypes.set_errno(errno.EIO), -1)[1],
        }
        for name, behaviour in scenarios.items():
            # provision_target refuses to overwrite an existing target, and
            # each scenario needs a fresh one: drop the fixture pid dir.
            shutil.rmtree(self.proc.proc / '4242', ignore_errors=True)
            request = self.make_valid()
            self.on_madvise = behaviour
            rc, reply = self.run_request(self.library, request)
            self.assertLessEqual(reply.accepted_bytes, reply.advised_bytes,
                                 f'{name}: accepted>advised')
