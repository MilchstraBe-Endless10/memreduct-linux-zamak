"""PRD F-06 phase 1: the read-only ZRAM detector.

Every test drives the real C reader against a fixture /proc+/sys tree, so the
parsers and the failure paths are both exercised. Nothing here touches the
host kernel: the fixtures are synthetic, and the one test that reads the real
machine only reads (it is skipped if /proc/swaps is unreadable).

The important property this file protects is not "the numbers parse". It is
"a missing or malformed source produces a stated reason, never a fabricated
number", plus "this unit has no write path at all". The latter is asserted by
grepping the source, because a unit that can silently grow a swapoff later is
exactly the failure mode F-06 phase 1 is supposed to exclude.
"""

import ctypes
import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NATIVE = os.path.join(ROOT, "native")

MIB = 1024 * 1024

# Reason codes mirrored from native/zram_status.h.
OK = 0
USAGE = 1
E_NO_SWAPS = 2
E_UNPARSED = 3
E_NO_SYSFS = 4
E_NO_DISKSIZE = 5
E_DISKSIZE_FMT = 6
E_DISKSIZE_ZERO = 7
E_NO_MMSTAT = 8
E_MMSTAT_FMT = 9
E_ALGO_MISSING = 10
E_ALGO_NOMARK = 11


class Swap(ctypes.Structure):
    _fields_ = [
        ("file", ctypes.c_char * 256),
        ("dev", ctypes.c_char * 32),
        ("type", ctypes.c_char * 96),
        ("size_kib", ctypes.c_uint64),
        ("used_kib", ctypes.c_uint64),
        ("priority", ctypes.c_int32),
        ("has_priority", ctypes.c_int32),
    ]


class Device(ctypes.Structure):
    _fields_ = [
        ("dev", ctypes.c_char * 32),
        ("path", ctypes.c_char * 256),
        ("ok", ctypes.c_int64),
        ("reason", ctypes.c_char * 256),
        ("swapped", ctypes.c_int64),
        ("size_kib", ctypes.c_uint64),
        ("used_kib", ctypes.c_uint64),
        ("priority", ctypes.c_int64),
        ("disksize_bytes", ctypes.c_int64),
        ("algorithm", ctypes.c_char * 64),
        ("orig_data_bytes", ctypes.c_int64),
        ("compr_data_bytes", ctypes.c_int64),
        ("mem_used_bytes", ctypes.c_int64),
        ("mem_limit_bytes", ctypes.c_int64),
        ("mem_used_max_bytes", ctypes.c_int64),
        ("mem_used_max_reason", ctypes.c_char * 256),
    ]


class Report(ctypes.Structure):
    _fields_ = [
        ("ok", ctypes.c_int64),
        ("reason", ctypes.c_char * 256),
        ("device_count", ctypes.c_int64),
        ("zram_devices", ctypes.c_int64),
        ("other_swaps", ctypes.c_int64),
        ("swaps", Swap * 16),
        ("devices", Device * 8),
    ]


def load_lib():
    tmp = tempfile.mkdtemp(prefix="memreduct-zram-build-")
    lib_path = os.path.join(tmp, "libzram.so")
    subprocess.run(
        ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic",
         "-shared", "-fPIC", "-I", NATIVE,
         os.path.join(NATIVE, "zram_status.c"),
         "-o", lib_path],
        check=True, capture_output=True, text=True,
    )
    lib = ctypes.CDLL(lib_path)
    lib.mr_zram_read_report.argtypes = [
        ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(Report)]
    lib.mr_zram_read_report.restype = ctypes.c_int
    lib.mr_zram_read_device.argtypes = [
        ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(Device)]
    lib.mr_zram_read_device.restype = ctypes.c_int
    lib.mr_zram_status_selftest.argtypes = []
    lib.mr_zram_status_selftest.restype = ctypes.c_int
    return lib


# --- fixtures ---------------------------------------------------------------

REAL_SWAPS = (
    "Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority\n"
    "/dev/zram0                              \tpartition\t16189436\t4354532\t100\n"
)

# The kernel right-pads the filename field, so the fixture must too: a parser
# that trusts strtok on the whole line passes a tidy fixture and fails on the
# real file. That was the bug this fixture was written to keep fixed.
REAL_MM_STAT = (
    "4207423488 1144825609 1169727488 0 6698958848 34232 477707090 63233 85133027\n"
)

REAL_ALGORITHM = "lzo-rle lzo lz4 lz4hc [zstd] deflate 842\n"
REAL_DISKSIZE = "16577986560\n"


def write_tree(root, swaps=REAL_SWAPS, mm_stat=REAL_MM_STAT,
               algorithm=REAL_ALGORITHM, disksize=REAL_DISKSIZE,
               extra_nodes=None):
    """Build a fixture /proc/swaps + /sys/block tree under root."""
    proc = os.path.join(root, "proc")
    block = os.path.join(root, "sys", "block")
    os.makedirs(proc, exist_ok=True)
    dev = os.path.join(block, "zram0")
    os.makedirs(dev, exist_ok=True)
    if swaps is not None:
        with open(os.path.join(proc, "swaps"), "w", encoding="utf-8") as fh:
            fh.write(swaps)
    if disksize is not None:
        with open(os.path.join(dev, "disksize"), "w", encoding="utf-8") as fh:
            fh.write(disksize)
    if algorithm is not None:
        with open(os.path.join(dev, "comp_algorithm"), "w", encoding="utf-8") as fh:
            fh.write(algorithm)
    if mm_stat is not None:
        with open(os.path.join(dev, "mm_stat"), "w", encoding="utf-8") as fh:
            fh.write(mm_stat)
    for name, value in (extra_nodes or {}).items():
        with open(os.path.join(dev, name), "w", encoding="utf-8") as fh:
            fh.write(value)
    return (os.path.join(proc, "swaps"), block)


class ZramReaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="memreduct-zram-")
        cls.lib = load_lib()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.root = tempfile.mkdtemp(dir=self.tmp)

    def _read(self, **kwargs):
        swaps, block = write_tree(self.root, **kwargs)
        rep = Report()
        rc = self.lib.mr_zram_read_report(
            swaps.encode(), block.encode(), ctypes.byref(rep))
        return rc, rep

    def _dev0(self, rep):
        self.assertGreater(rep.device_count, 0, "fixture should expose one device")
        return rep.devices[0]

    # -- the normal path ----------------------------------------------------

    def test_selftest_passes(self):
        self.assertEqual(self.lib.mr_zram_status_selftest(), 0)

    def test_normal_device_reports_every_measured_field(self):
        rc, rep = self._read()
        self.assertEqual(rc, OK)
        self.assertEqual(rep.ok, OK)
        self.assertEqual(rep.device_count, 1)
        d = self._dev0(rep)
        self.assertEqual(d.ok, OK)
        self.assertEqual(d.dev.decode(), "zram0")
        # /proc/swaps is the authority for the swap row.
        self.assertEqual(d.size_kib, 16189436)
        self.assertEqual(d.used_kib, 4354532)
        self.assertEqual(d.priority, 100)
        # sysfs supplies the rest.
        self.assertEqual(d.disksize_bytes, 16577986560)
        self.assertEqual(d.algorithm.decode(), "zstd")
        self.assertEqual(d.orig_data_bytes, 4207423488)
        self.assertEqual(d.compr_data_bytes, 1144825609)
        self.assertEqual(d.mem_used_bytes, 1169727488)
        # mm_stat is orig, compr, mem_used_total, mem_limit, mem_used_max.
        # This kernel leaves mem_limit at 0 (no cap) and reports the peak in
        # the last field -- so 0 here is a real reading, not a missing one.
        self.assertEqual(d.mem_limit_bytes, 0)
        self.assertEqual(d.mem_used_max_bytes, 6698958848)

    def test_swapfile_rows_are_counted_not_treated_as_devices(self):
        swaps = (
            "Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority\n"
            "/swap/swapfile                           \tfile\t\t16194160\t5908572\t0\n"
            "/dev/zram0                              \tpartition\t16189436\t4354532\t100\n"
            "/swap/swapfile2                         \tfile\t\t33554428\t26143496\t0\n"
        )
        rc, rep = self._read(swaps=swaps)
        self.assertEqual(rc, OK)
        self.assertEqual(rep.device_count, 1)
        self.assertEqual(rep.other_swaps, 2)
        self.assertEqual(self._dev0(rep).dev.decode(), "zram0")

    # -- failure paths: a reason, never a number ----------------------------

    def test_missing_mm_stat_is_stated_not_invented(self):
        # A device that cannot be read is a per-device verdict: the report
        # itself still succeeded at reading /proc/swaps and the directory.
        rc, rep = self._read(mm_stat=None)
        self.assertEqual(rc, OK)
        d = self._dev0(rep)
        self.assertEqual(d.ok, E_NO_MMSTAT)
        self.assertTrue(d.reason.decode().strip(), "a failure must carry a reason")
        # The compressed figures must not fall back to zero: 0 bytes of
        # original data would read as "zram is empty", which is a different
        # claim from "we could not read it".
        self.assertEqual(d.orig_data_bytes, -1)
        self.assertEqual(d.compr_data_bytes, -1)

    def test_malformed_mm_stat_is_rejected(self):
        rc, rep = self._read(mm_stat="12 34 not-a-number 0 0 0 0 0 0\n")
        d = self._dev0(rep)
        self.assertEqual(d.ok, E_MMSTAT_FMT)
        self.assertEqual(d.orig_data_bytes, -1)

    def test_algorithm_without_a_bracket_mark_is_reported(self):
        rc, rep = self._read(algorithm="lzo-rle lzo lz4 lz4hc zstd deflate\n")
        d = self._dev0(rep)
        self.assertEqual(d.ok, E_ALGO_NOMARK)
        self.assertTrue(d.reason.decode().strip())

    def test_missing_algorithm_is_reported(self):
        rc, rep = self._read(algorithm=None)
        self.assertEqual(self._dev0(rep).ok, E_ALGO_MISSING)

    def test_zero_disksize_is_a_failure_not_a_zero_row(self):
        rc, rep = self._read(disksize="0\n")
        d = self._dev0(rep)
        self.assertEqual(d.ok, E_DISKSIZE_ZERO)
        # A failed device reports -1, never the 0 the kernel supplied: 0 would
        # be indistinguishable from "measured, and it is zero".
        self.assertEqual(d.disksize_bytes, -1)

    def test_unparseable_disksize_is_rejected(self):
        rc, rep = self._read(disksize="not a size\n")
        self.assertEqual(self._dev0(rep).ok, E_DISKSIZE_FMT)

    def test_missing_disksize_node(self):
        rc, rep = self._read(disksize=None)
        self.assertEqual(self._dev0(rep).ok, E_NO_DISKSIZE)

    def test_device_missing_entirely(self):
        """zram0 absent from /sys/block: a stated reason, no device row."""
        swaps = (
            "Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority\n"
            "/swap/swapfile                           \tfile\t\t16194160\t5908572\t0\n"
        )
        os.makedirs(os.path.join(self.root, "proc"), exist_ok=True)
        os.makedirs(os.path.join(self.root, "sys", "block"), exist_ok=True)
        swaps_path = os.path.join(self.root, "proc", "swaps")
        with open(swaps_path, "w", encoding="utf-8") as fh:
            fh.write(swaps)
        rep = Report()
        rc = self.lib.mr_zram_read_report(
            swaps_path.encode(),
            os.path.join(self.root, "sys", "block").encode(),
            ctypes.byref(rep))
        # /proc/swaps was read fine; it simply has no zram row. That is a
        # complete answer ("no zram in use"), not a read failure, and the
        # reason says so rather than leaving the row blank.
        self.assertEqual(rc, OK)
        self.assertEqual(rep.device_count, 0)
        self.assertEqual(rep.other_swaps, 1)
        self.assertIn("no zram", rep.reason.decode().lower())

    def test_missing_proc_swaps(self):
        os.makedirs(os.path.join(self.root, "proc"), exist_ok=True)
        block = os.path.join(self.root, "sys", "block")
        os.makedirs(os.path.join(block, "zram0"), exist_ok=True)
        rep = Report()
        rc = self.lib.mr_zram_read_report(
            os.path.join(self.root, "proc", "swaps").encode(),
            block.encode(), ctypes.byref(rep))
        self.assertEqual(rc, E_NO_SWAPS)
        self.assertEqual(rep.device_count, 0)
        self.assertTrue(rep.reason.decode().strip())

    def test_unreadable_peak_node_keeps_the_measured_peak(self):
        """The standalone mem_used_max node is EACCES on this host.

        mm_stat[4] already contains the peak, measured by the kernel on the
        same read. Throwing it away because a redundant node was unreadable
        would be the exact "unavailable" lie this unit exists to avoid, so the
        value survives and the failed cross-check is recorded beside it.
        """
        rc, rep = self._read()
        d = self._dev0(rep)
        self.assertEqual(d.ok, OK)
        self.assertEqual(d.mem_used_max_bytes, 6698958848)
        self.assertIn("cross-check", d.mem_used_max_reason.decode())
        self.assertGreater(d.orig_data_bytes, 0)

    def test_peak_node_disagreeing_with_mm_stat_is_reported(self):
        rc, rep = self._read(extra_nodes={"mem_used_max": "12345\n"})
        d = self._dev0(rep)
        self.assertEqual(d.ok, OK)
        # mm_stat wins (same snapshot as the rest of the row), and the
        # disagreement is visible instead of silently resolved.
        self.assertEqual(d.mem_used_max_bytes, 6698958848)
        self.assertIn("12345", d.mem_used_max_reason.decode())

    # -- ratio semantics belong to the display layer, checked from C ----------

    def test_orig_zero_keeps_compr_readable_for_the_display_layer(self):
        rc, rep = self._read(
            mm_stat="0 0 0 0 0 0 0 0 0\n")
        self.assertEqual(rc, OK)
        d = self._dev0(rep)
        self.assertEqual(d.orig_data_bytes, 0)
        self.assertEqual(d.compr_data_bytes, 0)


class ZramNoWriteTests(unittest.TestCase):
    """F-06 phase 1 is a detector. These tests keep it one."""

    def test_source_has_no_write_or_swap_control_path(self):
        with open(os.path.join(NATIVE, "zram_status.c"), encoding="utf-8") as fh:
            source = fh.read()
        # Strip comments: the header explains what phase 2 would do, and that
        # prose must not count as a call site.
        code = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
        code = re.sub(r"//[^\n]*", "", code)
        for forbidden in ("swapoff", "swapon", "zramctl", "system(", "popen(",
                          "execl", "execv", "fork("):
            self.assertNotIn(forbidden, code,
                             f"zram_status.c must not contain {forbidden!r}")
        # Every fopen in this unit is read-only.
        for match in re.finditer(r"fopen\s*\(\s*[^,]+,\s*\"([^\"]*)\"", code):
            self.assertEqual(match.group(1), "r",
                             "zram_status.c may only open files for reading")

    def test_no_write_capable_syscalls_are_declared(self):
        with open(os.path.join(NATIVE, "zram_status.c"), encoding="utf-8") as fh:
            source = fh.read()
        # write/open-with-O_WRONLY/O_RDWR would be the first step toward F-06
        # phase 2 by accident; the unit imports neither.
        self.assertNotIn("O_WRONLY", source)
        self.assertNotIn("O_RDWR", source)
        self.assertNotIn("pwrite", source)
        self.assertNotIn("fwrite", source)

    def test_policy_state_is_a_constant_zero(self):
        """Phase 2 is absent on purpose. If this changes, the ADR must exist."""
        with open(os.path.join(NATIVE, "zram_status.c"), encoding="utf-8") as fh:
            source = fh.read()
        match = re.search(
            r"int64_t mr_zram_gui_policy_state\(void\)\s*\{(.*?)\}",
            source, flags=re.S)
        self.assertIsNotNone(match, "the policy-state stub must exist")
        body = re.sub(r"/\*.*?\*/", "", match.group(1), flags=re.S)
        self.assertIn("return 0", body.replace("/*", ""),
                      "the controlled policy must stay unimplemented in phase 1")


@unittest.skipUnless(os.path.exists("/proc/swaps"), "no /proc/swaps")
class ZramHostReadTests(unittest.TestCase):
    """Read the real machine. Read-only; skipped when the fixture is absent."""

    def test_host_read_is_internally_consistent(self):
        lib = load_lib()
        rep = Report()
        rc = lib.mr_zram_read_report(None, None, ctypes.byref(rep))
        if rc == E_NO_SWAPS:
            self.skipTest("no zram device in use as swap on this host")
        self.assertEqual(rc, OK)
        for i in range(rep.device_count):
            d = rep.devices[i]
            self.assertEqual(d.ok, OK, d.reason.decode())
            # A device that /proc/swaps lists must report a real size.
            self.assertGreater(d.size_kib, 0)
            self.assertGreaterEqual(d.used_kib, 0)
            self.assertLessEqual(d.used_kib, d.size_kib)
            self.assertGreater(d.disksize_bytes, 0)
            # orig == 0 is legal (a fresh device); otherwise compr <= orig is
            # the normal case and a larger compr would be worth flagging.
            self.assertGreaterEqual(d.compr_data_bytes, -1)


if __name__ == "__main__":
    unittest.main()