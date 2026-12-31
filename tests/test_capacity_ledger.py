"""Capacity ledger: dual-accounting budget and refusal logic (Q18 line A).

Every test drives the real C code either through a fixture /proc+/sys tree or
through the pure budget query, so parsers and policy are both exercised.
No test touches the host kernel. The machine numbers embedded here come from
the captain-collected read-only sample committed at 7d52dba
(docs/Q18-A-SAMPLE-20261126T2305.md); the Active/Inactive(file) split was not
in that sample, so the fixture reconstructs it with the sum pinned to
Cached - Shmem and says so instead of claiming a reading that does not exist.
"""

import ctypes
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NATIVE = os.path.join(ROOT, "native")

KIB = 1024
MIB = 1024 * KIB
GIB = 1024 * MIB

# enum + bit constants mirrored from capacity_ledger.h
MISSING_MEMINFO = 1 << 0
MISSING_PSI = 1 << 1
MISSING_VMSTAT = 1 << 2
MISSING_SWAPS = 1 << 3
MISSING_ZRAM = 1 << 4

CLS_REFUSE = 0
CLS_THROTTLE = 1
CLS_ALLOW = 2

BN_PSI = 1 << 0
BN_ZRAM_SLOTS = 1 << 1
BN_AVAIL_FLOOR = 1 << 2
BN_DIRTY = 1 << 3
BN_ZRAM_RATIO = 1 << 4
BN_ZRAM_HIGH_WATER = 1 << 5      # R8 (B4)
BN_SWAP_TELEMETRY = 1 << 7       # R8-R1 (B1): /proc/swaps unreadable -> anon refused
BN_DISK_SWAP_NEAR_FULL = 1 << 6  # R8 (B4)

RR_PSI_HIGH = 1 << 0
RR_MISSING = 1 << 1
RR_AVAIL_FLOOR = 1 << 2
RR_NOTHING = 1 << 3


class SwapDev(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_char * 256),
        ("size", ctypes.c_uint64),      # kB as reported by /proc/swaps
        ("used", ctypes.c_uint64),      # kB
        ("priority", ctypes.c_int32),
        ("is_zram", ctypes.c_int32),
    ]


class Ledger(ctypes.Structure):
    _fields_ = [
        ("total", ctypes.c_uint64),
        ("free_ram", ctypes.c_uint64),
        ("available", ctypes.c_uint64),
        ("cached", ctypes.c_uint64),
        ("shmem", ctypes.c_uint64),
        ("sreclaimable", ctypes.c_uint64),
        ("sunreclaim", ctypes.c_uint64),
        ("active_anon", ctypes.c_uint64),
        ("inactive_anon", ctypes.c_uint64),
        ("active_file", ctypes.c_uint64),
        ("inactive_file", ctypes.c_uint64),
        ("anon_pages", ctypes.c_uint64),
        ("dirty", ctypes.c_uint64),
        ("writeback", ctypes.c_uint64),
        ("unevictable", ctypes.c_uint64),
        ("page_tables", ctypes.c_uint64),
        ("kernel_stack", ctypes.c_uint64),
        ("swap_total", ctypes.c_uint64),
        ("swap_free", ctypes.c_uint64),
        ("swap_cached", ctypes.c_uint64),
        ("psi_some_total_us", ctypes.c_uint64),
        ("psi_full_total_us", ctypes.c_uint64),
        ("psi_some_avg10_centi", ctypes.c_uint32),
        ("psi_some_avg60_centi", ctypes.c_uint32),
        ("psi_some_avg300_centi", ctypes.c_uint32),
        ("psi_full_avg10_centi", ctypes.c_uint32),
        ("pswpin", ctypes.c_uint64),
        ("pswpout", ctypes.c_uint64),
        ("pgmajfault", ctypes.c_uint64),
        ("swap_devices", ctypes.c_uint32),
        ("swap", SwapDev * 8),
        ("zram_present", ctypes.c_uint32),
        ("zram_disksize", ctypes.c_uint64),
        ("zram_orig_data", ctypes.c_uint64),
        ("zram_compr_data", ctypes.c_uint64),
        ("zram_mem_used", ctypes.c_uint64),
        ("cgroup_system_current", ctypes.c_uint64),
        ("cgroup_user_current", ctypes.c_uint64),
        ("cgroup_init_current", ctypes.c_uint64),
        ("missing", ctypes.c_uint32),
        # R8 (B4), append-only: mm_stat column 5 (mem_used_max, bytes).
        ("zram_max_used", ctypes.c_uint64),
        # R18 appended multi-device ZRAM fields.
        ("zram_device_count", ctypes.c_uint32),
        ("zram_healthy_count", ctypes.c_uint32),
        ("zram_unhealthy_count", ctypes.c_uint32),
        ("zram_swap_healthy_count", ctypes.c_uint32),
        ("zram_swap_unhealthy_count", ctypes.c_uint32),
        ("zram_total_disksize", ctypes.c_uint64),
        ("zram_total_orig", ctypes.c_uint64),
        ("zram_total_compr", ctypes.c_uint64),
        ("zram_total_used", ctypes.c_uint64),
        ("zram_total_max_used", ctypes.c_uint64),
        ("zram_swap_size", ctypes.c_uint64),
        ("zram_swap_used", ctypes.c_uint64),
        ("zram_room_anon", ctypes.c_uint64),
        ("zram_room_physical", ctypes.c_uint64),
        ("zram_room_logical", ctypes.c_uint64),
        ("zram_unlimited", ctypes.c_uint32),
    ]


class Config(ctypes.Structure):
    _fields_ = [
        ("psi_refuse_centi", ctypes.c_uint32),
        ("psi_throttle_centi", ctypes.c_uint32),
        ("avail_floor_bytes", ctypes.c_uint64),
        ("zram_slots_gate_centi", ctypes.c_uint32),
        ("file_cold_fraction_centi", ctypes.c_uint32),
        ("slab_reclaim_fraction_centi", ctypes.c_uint32),
        ("anon_cold_fraction_centi", ctypes.c_uint32),
        ("throttle_max_bytes", ctypes.c_uint64),
        ("dirty_flag_bytes", ctypes.c_uint64),
        # R8 (B4), append-only.
        ("zram_high_water_gate_centi", ctypes.c_uint32),
    ]


class Budget(ctypes.Structure):
    _fields_ = [
        ("cls", ctypes.c_int32),
        ("bottleneck_bits", ctypes.c_uint32),
        ("refuse_reason_bits", ctypes.c_uint32),
        ("file_cold_bytes", ctypes.c_uint64),
        ("file_safe_bytes", ctypes.c_uint64),
        ("slab_safe_bytes", ctypes.c_uint64),
        ("anon_cold_bytes", ctypes.c_uint64),
        ("zram_room_bytes", ctypes.c_uint64),
        ("zram_net_gain_bytes", ctypes.c_uint64),
        ("total_safe_bytes", ctypes.c_uint64),
        ("psi_some_centi", ctypes.c_uint32),
        ("zram_slots_used_centi", ctypes.c_uint32),
        ("avail_floor_bytes", ctypes.c_uint64),
        # R8 (B4), append-only.
        ("zram_high_water_centi", ctypes.c_uint32),
        ("disk_swap_full_centi", ctypes.c_uint32),
        # R18 appended.
        ("zram_room_anon_bytes", ctypes.c_uint64),
        ("zram_unhealthy_devices", ctypes.c_uint32),
    ]


def load_lib():
    tmp = tempfile.mkdtemp(prefix="memreduct-cap-build-")
    lib_path = os.path.join(tmp, "libcapacity.so")
    subprocess.run(
        ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic",
         "-shared", "-fPIC", "-I", NATIVE,
         os.path.join(NATIVE, "capacity_ledger.c"),
         "-o", lib_path],
        check=True, capture_output=True, text=True,
    )
    lib = ctypes.CDLL(lib_path)
    lib.mr_cap_ledger_read.argtypes = [ctypes.c_char_p, ctypes.POINTER(Ledger)]
    lib.mr_cap_ledger_read.restype = ctypes.c_int
    lib.mr_cap_cgroup_scope_stat.argtypes = [
        ctypes.c_char_p,
        ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(ctypes.c_uint64),
        ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(ctypes.c_uint64)]
    lib.mr_cap_cgroup_scope_stat.restype = ctypes.c_int
    lib.mr_cap_config_default.argtypes = [ctypes.POINTER(Config)]
    lib.mr_cap_config_default.restype = None
    lib.mr_cap_budget_query.argtypes = [
        ctypes.POINTER(Ledger), ctypes.POINTER(Config), ctypes.POINTER(Budget)]
    lib.mr_cap_budget_query.restype = ctypes.c_int
    lib.mr_cap_kernel_gap_bytes.argtypes = [ctypes.POINTER(Ledger)]
    lib.mr_cap_kernel_gap_bytes.restype = ctypes.c_uint64
    lib.mr_cap_swapped_receipt_bytes.argtypes = [ctypes.POINTER(Ledger)]
    lib.mr_cap_swapped_receipt_bytes.restype = ctypes.c_uint64
    for name in ("mr_cap_class_name", "mr_cap_bottleneck_name",
                 "mr_cap_refuse_reason_name", "mr_cap_missing_name"):
        getattr(lib, name).argtypes = [ctypes.c_uint32]
        getattr(lib, name).restype = ctypes.c_char_p
    return lib


# --- the 23:05 captain-collected sample (commit 7d52dba), kB fields ---------
SAMPLE_2305 = dict(
    total_kib=16189928, free_kib=619528, avail_kib=982152,
    cached_kib=1527740, shmem_kib=103840, sreclaim_kib=254976,
    # Active/Inactive(file) split is NOT in the 23:05 sample; reconstructed
    # with the sum pinned to Cached - Shmem = 1423900 kB (stated, not claimed).
    active_file_kib=590976,
    inactive_file_kib=832924,
    active_anon_kib=0, inactive_anon_kib=0,
    anon_pages_kib=6428792, dirty_kib=1040, writeback_kib=1348,
    page_tables_kib=462664, kernel_stack_kib=76128,
    swap_total_kib=32383596, swap_free_kib=754692,
)
SAMPLE_PSI_SOME_AVG10_CENTI = 1828
SAMPLE_ZRAM_DISKSIZE = 16577986560
SAMPLE_ZRAM_ORIG = 15065001984
SAMPLE_ZRAM_COMPR = 4939217519
SAMPLE_ZRAM_MEM_USED = 5044236288
SAMPLE_ZRAM_SWAP_SIZE_KIB = 16189436
SAMPLE_ZRAM_SWAP_USED_KIB = 16189304
SAMPLE_SWAPFILE_SIZE_KIB = 16194160
SAMPLE_SWAPFILE_USED_KIB = 15439384
SAMPLE_CG_SYSTEM = 499908608
SAMPLE_CG_USER = 8510046208
SAMPLE_CG_INIT = 4632576


def write_sample_tree(root):
    """Build a fixture tree with the same layout the C reader walks on a real
    host: <root>/proc, <root>/sys/fs/cgroup, <root>/sys/block/zram0."""
    proc = os.path.join(root, "proc")
    os.makedirs(os.path.join(proc, "pressure"), exist_ok=True)
    d = dict(SAMPLE_2305)
    lines = [
        f"MemTotal:       {d['total_kib']} kB",
        f"MemFree:        {d['free_kib']} kB",
        f"MemAvailable:   {d['avail_kib']} kB",
        f"Cached:         {d['cached_kib']} kB",
        "SwapCached:        21876 kB",
        f"Active(anon):   {d['active_anon_kib']} kB",
        f"Inactive(anon): {d['inactive_anon_kib']} kB",
        f"Active(file):   {d['active_file_kib']} kB",
        f"Inactive(file): {d['inactive_file_kib']} kB",
        "Unevictable:       62616 kB",
        f"Dirty:          {d['dirty_kib']} kB",
        f"Writeback:      {d['writeback_kib']} kB",
        f"AnonPages:      {d['anon_pages_kib']} kB",
        f"Shmem:          {d['shmem_kib']} kB",
        f"SReclaimable:   {d['sreclaim_kib']} kB",
        "SUnreclaim:     681580 kB",
        f"KernelStack:    {d['kernel_stack_kib']} kB",
        f"PageTables:     {d['page_tables_kib']} kB",
        f"SwapTotal:      {d['swap_total_kib']} kB",
        f"SwapFree:       {d['swap_free_kib']} kB",
    ]
    with open(os.path.join(proc, "meminfo"), "w", encoding="ascii") as fh:
        fh.write("\n".join(lines) + "\n")
    with open(os.path.join(proc, "pressure", "memory"), "w",
              encoding="ascii") as fh:
        fh.write("some avg10=18.28 avg60=18.24 avg300=10.08 "
                 "total=19438460104\n")
        fh.write("full avg10=15.40 avg60=14.52 avg300=7.86 "
                 "total=16619206027\n")
    with open(os.path.join(proc, "vmstat"), "w", encoding="ascii") as fh:
        fh.write("pswpin 4244326304\npswpout 4551085749\n"
                 "pgmajfault 4364238489\n")
    with open(os.path.join(proc, "swaps"), "w", encoding="ascii") as fh:
        fh.write("Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority\n")
        fh.write(f"/swap/swapfile                          file\t\t"
                 f"{SAMPLE_SWAPFILE_SIZE_KIB}\t{SAMPLE_SWAPFILE_USED_KIB}\t0\n")
        fh.write(f"/dev/zram0                              partition\t"
                 f"{SAMPLE_ZRAM_SWAP_SIZE_KIB}\t{SAMPLE_ZRAM_SWAP_USED_KIB}"
                 f"\t100\n")
    zram = os.path.join(root, "sys", "block", "zram0")
    os.makedirs(zram, exist_ok=True)
    with open(os.path.join(zram, "disksize"), "w", encoding="ascii") as fh:
        fh.write(f"{SAMPLE_ZRAM_DISKSIZE}\n")
    with open(os.path.join(zram, "mm_stat"), "w", encoding="ascii") as fh:
        fh.write(f"{SAMPLE_ZRAM_ORIG} {SAMPLE_ZRAM_COMPR} "
                 f"{SAMPLE_ZRAM_MEM_USED} 0 6150242304 123319 325689360\n")
    cg = os.path.join(root, "sys", "fs", "cgroup")
    for name, val in (("system.slice", SAMPLE_CG_SYSTEM),
                      ("user.slice", SAMPLE_CG_USER),
                      ("init.scope", SAMPLE_CG_INIT)):
        d2 = os.path.join(cg, name)
        os.makedirs(d2, exist_ok=True)
        with open(os.path.join(d2, "memory.current"), "w",
                  encoding="ascii") as fh:
            fh.write(f"{val}\n")


def make_sample_ledger(**over):
    """Synthetic ledger carrying the 23:05 machine numbers; pure, no I/O."""
    sample = dict(SAMPLE_2305)
    sample.update(over)
    led = Ledger()
    led.total = sample["total_kib"] * KIB
    led.free_ram = sample["free_kib"] * KIB
    led.available = sample["avail_kib"] * KIB
    led.cached = sample["cached_kib"] * KIB
    led.shmem = sample["shmem_kib"] * KIB
    led.sreclaimable = sample["sreclaim_kib"] * KIB
    led.sunreclaim = 681580 * KIB
    led.active_anon = sample["active_anon_kib"] * KIB
    led.inactive_anon = sample["inactive_anon_kib"] * KIB
    led.active_file = sample["active_file_kib"] * KIB
    led.inactive_file = sample["inactive_file_kib"] * KIB
    led.anon_pages = sample["anon_pages_kib"] * KIB
    led.dirty = sample["dirty_kib"] * KIB
    led.writeback = sample["writeback_kib"] * KIB
    led.unevictable = 62616 * KIB
    led.page_tables = sample["page_tables_kib"] * KIB
    led.kernel_stack = sample["kernel_stack_kib"] * KIB
    led.swap_total = sample["swap_total_kib"] * KIB
    led.swap_free = sample["swap_free_kib"] * KIB
    led.swap_cached = 21876 * KIB
    led.psi_some_avg10_centi = SAMPLE_PSI_SOME_AVG10_CENTI
    led.psi_some_total_us = 19438460104
    led.psi_full_total_us = 16619206027
    led.pswpin = 4244326304
    led.pswpout = 4551085749
    led.pgmajfault = 4364238489
    s1 = led.swap[0]
    s1.name = b"/swap/swapfile"
    s1.size = SAMPLE_SWAPFILE_SIZE_KIB
    s1.used = SAMPLE_SWAPFILE_USED_KIB
    s1.priority = 0
    s1.is_zram = 0
    s2 = led.swap[1]
    s2.name = b"/dev/zram0"
    s2.size = SAMPLE_ZRAM_SWAP_SIZE_KIB
    s2.used = SAMPLE_ZRAM_SWAP_USED_KIB
    s2.priority = 100
    s2.is_zram = 1
    led.swap_devices = 2
    led.zram_present = 1
    led.zram_disksize = SAMPLE_ZRAM_DISKSIZE
    led.zram_orig_data = SAMPLE_ZRAM_ORIG
    led.zram_compr_data = SAMPLE_ZRAM_COMPR
    led.zram_mem_used = SAMPLE_ZRAM_MEM_USED
    # R8-R1 (B2): a healthy synthetic machine carries a valid mm_stat column
    # 5 (mem_used_max ≈ 37% of disksize). A zero here now means UNKNOWN and
    # refuses the anon budget — the two allow-tests below rely on this.
    led.zram_max_used = SAMPLE_ZRAM_DISKSIZE * 37 // 100
    led.cgroup_system_current = SAMPLE_CG_SYSTEM
    led.cgroup_user_current = SAMPLE_CG_USER
    led.cgroup_init_current = SAMPLE_CG_INIT
    return led


class LedgerParserTest(unittest.TestCase):
    """Fixture-tree tests: the parsers read the fake /proc like the real one."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="memreduct-cap-")
        cls.lib = load_lib()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.root = tempfile.mkdtemp(dir=self.tmp)
        write_sample_tree(self.root)

    def _read(self):
        led = Ledger()
        rc = self.lib.mr_cap_ledger_read(self.root.encode(), ctypes.byref(led))
        self.assertEqual(rc, 0)
        return led

    def test_meminfo_kb_to_bytes(self):
        led = self._read()
        self.assertEqual(led.total, SAMPLE_2305["total_kib"] * KIB)
        self.assertEqual(led.available, SAMPLE_2305["avail_kib"] * KIB)
        self.assertEqual(led.anon_pages, SAMPLE_2305["anon_pages_kib"] * KIB)
        self.assertEqual(led.sreclaimable, SAMPLE_2305["sreclaim_kib"] * KIB)
        self.assertEqual(led.missing & MISSING_MEMINFO, 0)

    def test_psi_centi_percent(self):
        led = self._read()
        self.assertEqual(led.psi_some_avg10_centi, 1828)
        self.assertEqual(led.psi_full_avg10_centi, 1540)
        self.assertEqual(led.psi_some_total_us, 19438460104)
        self.assertEqual(led.missing & MISSING_PSI, 0)

    def test_mm_stat_max_used_parsed(self):
        """R8 (B4): mm_stat column 5 (mem_used_max) is the zram pool's
        high-water mark; the ledger must carry it, not just the current pool."""
        led = self._read()
        self.assertEqual(led.zram_max_used, 6150242304)
        self.assertEqual(led.zram_orig_data, SAMPLE_ZRAM_ORIG)
        self.assertEqual(led.zram_mem_used, SAMPLE_ZRAM_MEM_USED)

    def test_swaps_two_devices(self):
        led = self._read()
        self.assertEqual(led.swap_devices, 2)
        names = [led.swap[i].name.decode() for i in range(led.swap_devices)]
        self.assertEqual(names[0], "/swap/swapfile")
        self.assertEqual(names[1], "/dev/zram0")
        self.assertEqual(led.swap[0].is_zram, 0)
        self.assertEqual(led.swap[1].is_zram, 1)
        self.assertEqual(led.swap[1].priority, 100)
        self.assertEqual(led.swap[0].priority, 0)
        self.assertEqual(led.swap[0].used, SAMPLE_SWAPFILE_USED_KIB)
        self.assertEqual(led.swap[1].used, SAMPLE_ZRAM_SWAP_USED_KIB)
        self.assertEqual(led.missing & MISSING_SWAPS, 0)

    def test_zram_mm_stat_bytes(self):
        """zram mm_stat 字段单位是字节，不是 kB——任务卡点名的坑。"""
        led = self._read()
        self.assertEqual(led.zram_present, 1)
        self.assertEqual(led.zram_disksize, SAMPLE_ZRAM_DISKSIZE)
        self.assertEqual(led.zram_orig_data, SAMPLE_ZRAM_ORIG)
        self.assertEqual(led.zram_compr_data, SAMPLE_ZRAM_COMPR)
        self.assertEqual(led.zram_mem_used, SAMPLE_ZRAM_MEM_USED)
        self.assertEqual(led.missing & MISSING_ZRAM, 0)

    def test_mm_stat_parser_marks_truncated_line_missing(self):
        """R8-R1 (B2): 解析层——截断的 mm_stat 行（缺第 5 列）置 MISSING_ZRAM，
        高水位未知，绝不默认 0 放行。"""
        root = self.root  # the per-test sample tree; overwrite mm_stat
        zram = pathlib.Path(root) / 'sys' / 'block' / 'zram0'
        (zram / 'mm_stat').write_text('1000000000 5000000000 2000000000\n')
        led = self._read()
        self.assertNotEqual(led.missing & MISSING_ZRAM, 0)
        self.assertEqual(led.zram_max_used, 0)

    def test_cgroup_top_currents(self):
        led = self._read()
        self.assertEqual(led.cgroup_system_current, SAMPLE_CG_SYSTEM)
        self.assertEqual(led.cgroup_user_current, SAMPLE_CG_USER)
        self.assertEqual(led.cgroup_init_current, SAMPLE_CG_INIT)
        self.assertEqual(led.missing, 0)

    def test_missing_sources_are_reported_not_zeroed(self):
        root = tempfile.mkdtemp(dir=self.tmp)
        led = Ledger()
        self.lib.mr_cap_ledger_read(root.encode(), ctypes.byref(led))
        self.assertNotEqual(led.missing & MISSING_MEMINFO, 0)
        self.assertNotEqual(led.missing & MISSING_PSI, 0)
        self.assertNotEqual(led.missing & MISSING_ZRAM, 0)

    def test_cgroup_scope_stat_resident_vs_swapped(self):
        scope = os.path.join(self.root, "sys", "fs", "cgroup", "app-test.scope")
        os.makedirs(scope)
        with open(os.path.join(scope, "memory.current"), "w") as fh:
            fh.write("100000000\n")
        with open(os.path.join(scope, "memory.swap.current"), "w") as fh:
            fh.write("700000000\n")
        with open(os.path.join(scope, "memory.stat"), "w") as fh:
            fh.write("anon 90000000\nfile 8000000\nslab_reclaimable 0\n")
        cur = ctypes.c_uint64()
        swap = ctypes.c_uint64()
        anon = ctypes.c_uint64()
        file_b = ctypes.c_uint64()
        rc = self.lib.mr_cap_cgroup_scope_stat(
            scope.encode(), ctypes.byref(cur), ctypes.byref(swap),
            ctypes.byref(anon), ctypes.byref(file_b))
        self.assertEqual(rc, 0)
        self.assertEqual(cur.value, 100000000)      # resident (billed)
        self.assertEqual(swap.value, 700000000)     # swapped out, not in current
        self.assertEqual(anon.value, 90000000)
        self.assertEqual(file_b.value, 8000000)


class BudgetLogicTest(unittest.TestCase):
    """Pure budget_query tests over synthetic ledgers; no filesystem."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="memreduct-cap-")
        cls.lib = load_lib()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.lib = type(self).lib
        self.cfg = Config()
        self.bud = Budget()
        self.lib.mr_cap_config_default(ctypes.byref(self.cfg))

    def _query(self, led, cfg=None):
        cfg = cfg or self.cfg
        rc = self.lib.mr_cap_budget_query(
            ctypes.byref(led), ctypes.byref(cfg), ctypes.byref(self.bud))
        self.assertEqual(rc, 0)
        return self.bud

    # -- the core cases ----------------------------------------------------

    def test_sample2305_high_psi_refuses(self):
        """基线 PSI some avg10=18.28（≥12% 拒绝档）→ 拒绝。任务卡点名的
        第一手验证案例：高压机器必须拿拒绝档，不许硬清。"""
        led = make_sample_ledger()
        bud = self._query(led)
        self.assertEqual(bud.cls, CLS_REFUSE)
        self.assertNotEqual(bud.refuse_reason_bits & RR_PSI_HIGH, 0)
        self.assertEqual(bud.total_safe_bytes, 0)
        self.assertNotEqual(bud.bottleneck_bits & BN_PSI, 0)
        # 拒绝档同时报告 zram 槽位与 floor 的状态，不把 PSI 当唯一瓶颈
        self.assertNotEqual(bud.bottleneck_bits & BN_ZRAM_SLOTS, 0)
        self.assertEqual(bud.bottleneck_bits & BN_AVAIL_FLOOR, 0)  # 0.94>0.5

    def test_healthy_machine_allows_with_budget(self):
        led = make_sample_ledger()
        led.psi_some_avg10_centi = 200  # 2.00%: healthy band
        led.available = 4 * GIB
        bud = self._query(led)
        self.assertEqual(bud.cls, CLS_ALLOW)
        self.assertEqual(bud.refuse_reason_bits, 0)
        self.assertGreater(bud.total_safe_bytes, 0)
        file_cold = (SAMPLE_2305["active_file_kib"]
                     + SAMPLE_2305["inactive_file_kib"]
                     - SAMPLE_2305["dirty_kib"]
                     - SAMPLE_2305["writeback_kib"]) * KIB
        self.assertEqual(bud.file_cold_bytes, file_cold)
        self.assertEqual(bud.file_safe_bytes, file_cold * 60 // 100)
        self.assertEqual(bud.slab_safe_bytes,
                         SAMPLE_2305["sreclaim_kib"] * KIB * 50 // 100)
        # zram 槽位 99.999% ≥ 99.5% 门限 → anon 候选被门掉
        self.assertGreaterEqual(bud.zram_slots_used_centi,
                                self.cfg.zram_slots_gate_centi)
        self.assertEqual(bud.total_safe_bytes,
                         bud.file_safe_bytes + bud.slab_safe_bytes)

    def test_throttle_band_caps_at_max(self):
        led = make_sample_ledger()
        led.psi_some_avg10_centi = 900  # 9.0%: throttle band (8%..12%)
        led.available = 2 * GIB
        # R8 (B4): the 23:05 fixture's disk swapfile is 95% full, which now
        # trips BN_DISK_SWAP_NEAR_FULL and refuses the anon budget. This test
        # is about the throttle cap, so give disk swap headroom first.
        led.swap[0].used = SAMPLE_SWAPFILE_SIZE_KIB // 10
        bud = self._query(led)
        self.assertEqual(bud.cls, CLS_THROTTLE)
        self.assertEqual(bud.total_safe_bytes, self.cfg.throttle_max_bytes)
        self.assertNotEqual(bud.bottleneck_bits & BN_PSI, 0)
        self.assertEqual(bud.refuse_reason_bits, 0)

    def test_throttle_under_cap(self):
        led = make_sample_ledger()
        led.psi_some_avg10_centi = 900
        led.available = 2 * GIB
        led.swap[0].used = SAMPLE_SWAPFILE_SIZE_KIB // 10  # R8 (B4): see above
        cfg = Config()
        self.lib.mr_cap_config_default(ctypes.byref(cfg))
        cfg.throttle_max_bytes = 100 * MIB
        bud = self._query(led, cfg)
        self.assertEqual(bud.cls, CLS_THROTTLE)
        self.assertGreater(bud.total_safe_bytes, 0)
        self.assertLessEqual(bud.total_safe_bytes, 100 * MIB)

    def test_avail_floor_refuses(self):
        led = make_sample_ledger()
        led.psi_some_avg10_centi = 100  # healthy PSI
        led.available = 300 * MIB       # below the 512 MiB floor
        bud = self._query(led)
        self.assertEqual(bud.cls, CLS_REFUSE)
        self.assertNotEqual(bud.refuse_reason_bits & RR_AVAIL_FLOOR, 0)
        self.assertNotEqual(bud.bottleneck_bits & BN_AVAIL_FLOOR, 0)
        self.assertEqual(bud.bottleneck_bits & BN_PSI, 0)  # PSI healthy here

    def test_missing_evidence_refuses(self):
        led = make_sample_ledger()
        led.psi_some_avg10_centi = 100
        led.missing = MISSING_PSI
        bud = self._query(led)
        self.assertEqual(bud.cls, CLS_REFUSE)
        self.assertNotEqual(bud.refuse_reason_bits & RR_MISSING, 0)

    def test_swaps_unreadable_refuses_anon_budget(self):
        """R8-R1 (B1): /proc/swaps 不可读 = swap 状态未知。未知不是安全：
        匿名预算被拒（BN_SWAP_TELEMETRY），文件页回收不受 swap 影响、保留。"""
        led = make_sample_ledger()
        led.psi_some_avg10_centi = 100
        led.missing = MISSING_SWAPS
        bud = self._query(led)
        self.assertNotEqual(bud.cls, CLS_REFUSE)  # not a whole-refusal case
        self.assertNotEqual(bud.bottleneck_bits & BN_SWAP_TELEMETRY, 0)
        self.assertEqual(bud.total_safe_bytes,
                         bud.file_safe_bytes + bud.slab_safe_bytes)

    def test_mm_stat_truncated_high_water_unknown_refuses_anon(self):
        """R8-R1 (B2): mm_stat 缺第 5 列（mem_used_max）→ 高水位未知 →
        匿名预算拒绝；绝不把高水位默认为 0 后放行。"""
        led = make_sample_ledger()
        led.psi_some_avg10_centi = 100
        led.zram_max_used = 0          # what a truncated mm_stat leaves
        bud = self._query(led)
        self.assertNotEqual(bud.cls, CLS_REFUSE)
        self.assertNotEqual(bud.bottleneck_bits & BN_ZRAM_HIGH_WATER, 0)
        self.assertEqual(bud.total_safe_bytes,
                         bud.file_safe_bytes + bud.slab_safe_bytes)

    def test_meminfo_vanishes_mid_life_missing_bit(self):
        """R8-R1 (B3): MemAvailable 缺失/损坏 → MISSING_MEMINFO → 全量拒绝
        （Gate 1 在任何写之前）。"""
        led = make_sample_ledger()
        led.missing = MISSING_MEMINFO
        bud = self._query(led)
        self.assertEqual(bud.cls, CLS_REFUSE)
        self.assertNotEqual(bud.refuse_reason_bits & RR_MISSING, 0)
        self.assertEqual(bud.total_safe_bytes, 0)

    def test_swapped_receipt_excluded_from_budget(self):
        """已换出的 14.72 GiB（磁盘 swapfile）+ zram 压缩数据 4.70 GiB 是
        过去回收的收据，绝不能出现在可释放预算里。"""
        led = make_sample_ledger()
        led.psi_some_avg10_centi = 100
        led.available = 4 * GIB
        receipt = self.lib.mr_cap_swapped_receipt_bytes(ctypes.byref(led))
        expect = ((SAMPLE_SWAPFILE_USED_KIB
                   + SAMPLE_ZRAM_MEM_USED // KIB) * KIB)
        self.assertEqual(receipt, expect)
        self.assertGreater(receipt, 19 * GIB)
        bud = self._query(led)
        self.assertGreater(bud.total_safe_bytes, 0)
        self.assertLess(bud.total_safe_bytes, receipt)
        self.assertLessEqual(
            bud.total_safe_bytes,
            bud.file_safe_bytes + bud.slab_safe_bytes + bud.anon_cold_bytes)

    def test_zram_slots_full_gates_anon(self):
        """zram 槽位 99.999% ≥ 99.5% 门限 → anon 候选被门掉，即使 PSI 低。"""
        led = make_sample_ledger()
        led.psi_some_avg10_centi = 100
        led.available = 4 * GIB
        led.inactive_anon = 1 * GIB
        bud = self._query(led)
        self.assertEqual(bud.cls, CLS_ALLOW)
        self.assertNotEqual(bud.bottleneck_bits & BN_ZRAM_SLOTS, 0)
        self.assertGreater(bud.anon_cold_bytes, 0)
        self.assertEqual(bud.total_safe_bytes,
                         bud.file_safe_bytes + bud.slab_safe_bytes)

    def test_multi_zram_slots_use_highest_occupancy_not_last_row(self):
        """R16: zram0 + zram1 coexist.  The slot gate must use the highest
        occupancy across all zram swap rows, not whichever row happens to be
        last in /proc/swaps.  Here zram0 is nearly full and zram1 is mostly
        empty; the old last-row-wins loop would report zram1's low occupancy
        and let the anon budget through."""
        led = make_sample_ledger()
        led.psi_some_avg10_centi = 100
        led.available = 4 * GIB
        led.inactive_anon = 1 * GIB
        # zram0: 99.999% full (sample row), zram1: 10% used, listed after zram0
        z = led.swap[2]
        z.name = b"/dev/zram1"
        z.size = 1 * GIB // KIB
        z.used = z.size // 10
        z.priority = 200
        z.is_zram = 1
        led.swap_devices = 3
        bud = self._query(led)
        self.assertEqual(bud.cls, CLS_ALLOW)
        self.assertEqual(bud.zram_slots_used_centi, 9999)
        self.assertNotEqual(bud.bottleneck_bits & BN_ZRAM_SLOTS, 0)
        self.assertGreater(bud.anon_cold_bytes, 0)
        self.assertEqual(bud.total_safe_bytes,
                         bud.file_safe_bytes + bud.slab_safe_bytes)

    def test_multi_zram_slots_use_highest_occupancy_when_zram1_first(self):
        """R16: same gate with zram1 listed before zram0.  zram1 is nearly
        full, zram0 is mostly empty; the old last-row-wins loop would report
        zram0's low occupancy and let the anon budget through."""
        led = make_sample_ledger()
        led.psi_some_avg10_centi = 100
        led.available = 4 * GIB
        led.inactive_anon = 1 * GIB
        # zram0 mostly empty
        led.swap[1].used = led.swap[1].size // 10
        # zram1 nearly full, listed before zram0
        z = led.swap[2]
        z.name = b"/dev/zram1"
        z.size = 1 * GIB // KIB
        z.used = z.size * 999 // 1000
        z.priority = 200
        z.is_zram = 1
        led.swap[1], led.swap[2] = led.swap[2], led.swap[1]
        led.swap_devices = 3
        bud = self._query(led)
        self.assertEqual(bud.cls, CLS_ALLOW)
        self.assertEqual(bud.zram_slots_used_centi, 9989)
        self.assertNotEqual(bud.bottleneck_bits & BN_ZRAM_SLOTS, 0)
        self.assertGreater(bud.anon_cold_bytes, 0)
        self.assertEqual(bud.total_safe_bytes,
                         bud.file_safe_bytes + bud.slab_safe_bytes)

    def test_zram_room_bytes_stays_zram0_physical_room_not_sum(self):
        """R16: zram_room_bytes is zram0 physical room from mm_stat; it must
        not become a sum of logical free space across zram0 and zram1."""
        led = make_sample_ledger()
        led.psi_some_avg10_centi = 100
        led.available = 4 * GIB
        z = led.swap[2]
        z.name = b"/dev/zram1"
        z.size = 1 * GIB // KIB
        z.used = z.size // 10
        z.priority = 200
        z.is_zram = 1
        led.swap_devices = 3
        bud = self._query(led)
        self.assertEqual(bud.zram_room_bytes,
                         SAMPLE_ZRAM_DISKSIZE - SAMPLE_ZRAM_MEM_USED)

    def test_zram_high_water_refuses_anon(self):
        """R8 (B4): mm_stat mem_used_max ≥ 90% of disksize — the pool has
        already proven it can grow back to capacity, so the anonymous
        (advanced-reclaim) budget is refused. File/slab stay eligible."""
        led = make_sample_ledger()
        led.psi_some_avg10_centi = 100
        led.available = 4 * GIB
        led.inactive_anon = 1 * GIB
        led.swap[0].used = SAMPLE_SWAPFILE_SIZE_KIB // 10  # disk swap healthy
        led.swap[1].used = SAMPLE_ZRAM_SWAP_SIZE_KIB // 2  # slots free
        led.zram_max_used = SAMPLE_ZRAM_DISKSIZE * 9 // 10  # exactly 90%
        bud = self._query(led)
        self.assertEqual(bud.cls, CLS_ALLOW)
        self.assertNotEqual(bud.bottleneck_bits & BN_ZRAM_HIGH_WATER, 0)
        self.assertEqual(bud.zram_high_water_centi, 9000)
        self.assertEqual(bud.total_safe_bytes,
                         bud.file_safe_bytes + bud.slab_safe_bytes)

    def test_zram_high_water_below_gate_allows_anon(self):
        """R8 (B4): 40% high water (this machine today) must not trip the
        gate; the anon budget survives."""
        led = make_sample_ledger()
        led.psi_some_avg10_centi = 100
        led.available = 4 * GIB
        led.inactive_anon = 1 * GIB
        led.swap[0].used = SAMPLE_SWAPFILE_SIZE_KIB // 10
        led.swap[1].used = SAMPLE_ZRAM_SWAP_SIZE_KIB // 2
        led.zram_max_used = SAMPLE_ZRAM_DISKSIZE * 4 // 10  # exactly 40%
        bud = self._query(led)
        self.assertEqual(bud.cls, CLS_ALLOW)
        self.assertEqual(bud.bottleneck_bits & BN_ZRAM_HIGH_WATER, 0)
        self.assertEqual(bud.zram_high_water_centi, 4000)
        self.assertEqual(bud.total_safe_bytes,
                         bud.file_safe_bytes + bud.slab_safe_bytes
                         + bud.anon_cold_bytes)

    def test_disk_swap_near_full_refuses_anon(self):
        """R8 (B4): a non-zram swap device ≥95% full — no disk-swap headroom,
        so extra swap-out pressure risks thrash. The anon budget is refused;
        file-page reclaim never lands on swap and stays."""
        led = make_sample_ledger()
        led.psi_some_avg10_centi = 100
        led.available = 4 * GIB
        led.inactive_anon = 1 * GIB
        led.swap[0].used = SAMPLE_SWAPFILE_SIZE_KIB * 9500 // 10000  # 95%
        led.swap[1].used = SAMPLE_ZRAM_SWAP_SIZE_KIB // 2
        bud = self._query(led)
        self.assertEqual(bud.cls, CLS_ALLOW)
        self.assertNotEqual(bud.bottleneck_bits & BN_DISK_SWAP_NEAR_FULL, 0)
        self.assertEqual(bud.disk_swap_full_centi, 9500)
        self.assertEqual(bud.total_safe_bytes,
                         bud.file_safe_bytes + bud.slab_safe_bytes)

    def test_disk_swap_headroom_keeps_anon(self):
        """R8 (B4): disk swap 33% full (this machine's swapfile today) is not
        a risk by itself; the anon budget survives when zram is also healthy."""
        led = make_sample_ledger()
        led.psi_some_avg10_centi = 100
        led.available = 4 * GIB
        led.inactive_anon = 1 * GIB
        led.swap[0].used = SAMPLE_SWAPFILE_SIZE_KIB // 3
        led.swap[1].used = SAMPLE_ZRAM_SWAP_SIZE_KIB // 2
        bud = self._query(led)
        self.assertEqual(bud.cls, CLS_ALLOW)
        self.assertEqual(bud.bottleneck_bits & BN_DISK_SWAP_NEAR_FULL, 0)
        self.assertEqual(bud.disk_swap_full_centi, 3333)
        self.assertEqual(bud.total_safe_bytes,
                         bud.file_safe_bytes + bud.slab_safe_bytes
                         + bud.anon_cold_bytes)

    def test_zram_free_slots_allow_anon(self):
        led = make_sample_ledger()
        led.psi_some_avg10_centi = 100
        led.available = 4 * GIB
        led.inactive_anon = 1 * GIB
        led.swap[1].used = SAMPLE_ZRAM_SWAP_SIZE_KIB // 2  # ~50% slots
        # R8 (B4): the 23:05 fixture's disk swapfile is 95% full, which now
        # trips BN_DISK_SWAP_NEAR_FULL and refuses the anon budget. This test
        # is about free zram slots, so give disk swap headroom first.
        led.swap[0].used = SAMPLE_SWAPFILE_SIZE_KIB // 10
        bud = self._query(led)
        self.assertEqual(bud.cls, CLS_ALLOW)
        self.assertEqual(bud.bottleneck_bits & BN_ZRAM_SLOTS, 0)
        self.assertEqual(bud.total_safe_bytes,
                         bud.file_safe_bytes + bud.slab_safe_bytes
                         + bud.anon_cold_bytes)
        self.assertGreater(bud.zram_room_bytes, 0)
        self.assertGreater(bud.zram_net_gain_bytes, 0)
        self.assertLess(bud.zram_net_gain_bytes, bud.zram_room_bytes)

    def test_zram_net_gain_vs_room(self):
        """净赚公式：room × (1 − compr/orig)。23:05 的 3.05:1 下 10.74 GiB
        room 的净赚上界 ≈ 7.2 GiB——只对 anon 页成立且被槽位门控，
        不是 file/slab 预算的一部分，也绝不是「能释放这么多 RAM」。"""
        led = make_sample_ledger()
        bud = self._query(led)
        room = SAMPLE_ZRAM_DISKSIZE - SAMPLE_ZRAM_MEM_USED
        self.assertEqual(bud.zram_room_bytes, room)
        k = (SAMPLE_ZRAM_ORIG - SAMPLE_ZRAM_COMPR) * 1000 // SAMPLE_ZRAM_ORIG
        self.assertEqual(bud.zram_net_gain_bytes, room * k // 1000)

    def test_kernel_gap_accounting(self):
        """used = 顶层 cgroup 三项 + 内核侧。23:05 采样上这个差值是 6.11 GiB，
        其中 4.70 GiB 是 zram 压缩数据本身——计费 vs 实占的核对。"""
        led = make_sample_ledger()
        gap = self.lib.mr_cap_kernel_gap_bytes(ctypes.byref(led))
        used = (SAMPLE_2305["total_kib"] - SAMPLE_2305["avail_kib"]) * KIB
        cgroups = SAMPLE_CG_SYSTEM + SAMPLE_CG_USER + SAMPLE_CG_INIT
        self.assertEqual(gap, used - cgroups)
        self.assertGreater(gap, SAMPLE_ZRAM_MEM_USED)

    def test_empty_candidates_refuse_nothing(self):
        led = make_sample_ledger()
        led.psi_some_avg10_centi = 100
        led.available = 4 * GIB
        led.active_file = 0
        led.inactive_file = 0
        led.sreclaimable = 0
        led.inactive_anon = 0
        led.swap[1].used = SAMPLE_ZRAM_SWAP_SIZE_KIB // 2  # open anon gate
        bud = self._query(led)
        self.assertEqual(bud.cls, CLS_REFUSE)
        self.assertNotEqual(bud.refuse_reason_bits & RR_NOTHING, 0)

    def test_dirty_inflight_is_advisory(self):
        led = make_sample_ledger()
        led.psi_some_avg10_centi = 100
        led.available = 4 * GIB
        led.dirty = 100 * MIB   # ≥ 64 MiB flag
        led.writeback = 0
        bud = self._query(led)
        self.assertNotEqual(bud.cls, CLS_REFUSE)
        self.assertNotEqual(bud.bottleneck_bits & BN_DIRTY, 0)

    def test_names_roundtrip(self):
        self.assertEqual(
            self.lib.mr_cap_class_name(CLS_ALLOW).decode(), "allow")
        self.assertEqual(
            self.lib.mr_cap_class_name(CLS_REFUSE).decode(), "refuse")
        self.assertEqual(
            self.lib.mr_cap_bottleneck_name(BN_PSI).decode(), "psi")
        self.assertEqual(
            self.lib.mr_cap_refuse_reason_name(RR_PSI_HIGH).decode(),
            "psi_above_refuse")
        self.assertEqual(
            self.lib.mr_cap_missing_name(MISSING_ZRAM).decode(), "zram")


class SampleBudgetTest(unittest.TestCase):
    """23:05 真机账本喂给纯预算逻辑：拒绝档 + 三类候选的理论值留在报告里。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="memreduct-cap-")
        cls.lib = load_lib()
        cls.cfg = Config()
        cls.lib.mr_cap_config_default(ctypes.byref(cls.cfg))
        cls.bud = Budget()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_sample_ledger_verdict_and_candidates(self):
        led = make_sample_ledger()
        rc = type(self).lib.mr_cap_budget_query(
            ctypes.byref(led), ctypes.byref(self.cfg), ctypes.byref(self.bud))
        self.assertEqual(rc, 0)
        bud = self.bud
        self.assertEqual(bud.cls, CLS_REFUSE)
        self.assertNotEqual(bud.refuse_reason_bits & RR_PSI_HIGH, 0)
        # 门控前的候选值仍然可见，供报告展示「条件更好时有什么」
        self.assertEqual(
            bud.file_cold_bytes, (590976 + 832924 - 1040 - 1348) * KIB)
        self.assertEqual(
            bud.file_safe_bytes, (590976 + 832924 - 1040 - 1348) * KIB * 60 // 100)
        self.assertEqual(
            bud.slab_safe_bytes, 254976 * KIB * 50 // 100)
        self.assertEqual(bud.psi_some_centi, 1828)
        self.assertGreaterEqual(bud.zram_slots_used_centi, 9999)


if __name__ == "__main__":
    unittest.main()
