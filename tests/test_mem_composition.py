# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for the D2 memory composition diagnostics module.

Every parser is tested against fixed fixture text (real snapshots from this
host, trimmed); the live-reading snapshot() is only smoke-tested for shape so
the suite stays hermetic and never touches a real cgroup.
"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import mem_composition as mc  # noqa: E402

MEMINFO_FIXTURE = """MemTotal:       16188996 kB
MemFree:          742632 kB
MemAvailable:    2979020 kB
Buffers:          193552 kB
Cached:          3676604 kB
SwapCached:       265468 kB
SwapTotal:      65938024 kB
SwapFree:       28188968 kB
Shmem:            968240 kB
Slab:            1189432 kB
SReclaimable:     562912 kB
SUnreclaim:       626520 kB
PageTables:        92164 kB
AnonPages:       9267380 kB
Mapped:          1843220 kB
Active:          6652312 kB
Inactive:        3075088 kB
Active_anon:     5212908 kB
Inactive_anon:   2201748 kB
Active_file:     1439404 kB
Inactive_file:    873340 kB
Unevictable:         428 kB
SomeUntrackedKey: 12345 kB
"""

VMSTAT_FIXTURE = """pgactivate 19682524199
pgdeactivate 79278
pgrefault_dma 0
pgrefault_normal 9258741
pgrefault_movable 12
workingset_refault_anon 15504922433
workingset_refault_file 15916121515
workingset_activate_anon 3342792357
workingset_activate_file 602826143
pswpin 2938471
pswpout 8812345
some_unknown_field 999
"""

PRESSURE_FIXTURE = """some avg10=3.34 avg60=1.80 avg300=4.29 total=79031864479
full avg10=2.56 avg60=1.35 avg300=3.72 total=63615981010
"""

MMSTAT_FIXTURE = (
    "4379217920 1204121550 1229512704 0 6698958848 34007 492421552 "
    "74213 86212316\n"
)

MMSTAT_EMPTY = "0 0 0 0 0 0 0 0 0\n"

SWAPS_FIXTURE = """Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority
/swap/swapfile                          file\t\t16194160\t4118616\t\t0
/dev/zram0                              partition\t16189436\t4487216\t\t100
/swap/swapfile2                         file        33554428\t28581896\t0
"""

CGROUP_STAT_FIXTURE = """anon 947086336
file 383385600
kernel 88608768
kernel_stack 2523136
pagetables 12550144
percpu 0
sock 12288
slab 45875200
slab_reclaimable 12840960
slab_unreclaimable 33034240
shmem 131072
file_mapped 70254592
file_dirty 4096
inactive_anon 120586240
active_anon 826421248
inactive_file 196501504
active_file 186882048
workingset_refault_anon 13837738731
workingset_refault_file 12556653429
pgactivate 18135075072
pgdeactivate 78429
zswap 0
zswapped 0
future_kernel_key 12345
"""

CGROUP_EVENTS_FIXTURE = """high 3
oom 0
oom_kill 0
"""


class TestMeminfo(unittest.TestCase):
    def test_parses_kb_to_bytes(self):
        info = mc.parse_meminfo(MEMINFO_FIXTURE)
        self.assertEqual(info["MemTotal"], 16188996 * 1024)
        self.assertEqual(info["MemAvailable"], 2979020 * 1024)

    def test_split_lru_halves(self):
        info = mc.parse_meminfo(MEMINFO_FIXTURE)
        self.assertEqual(info["Active_file"], 1439404 * 1024)
        self.assertEqual(info["Inactive_anon"], 2201748 * 1024)

    def test_slab_split(self):
        info = mc.parse_meminfo(MEMINFO_FIXTURE)
        self.assertEqual(info["Slab"], 1189432 * 1024)
        self.assertEqual(info["SReclaimable"], 562912 * 1024)
        self.assertEqual(info["SUnreclaim"], 626520 * 1024)
        self.assertEqual(
            info["Slab"], info["SReclaimable"] + info["SUnreclaim"])

    def test_unknown_keys_ignored(self):
        info = mc.parse_meminfo(MEMINFO_FIXTURE)
        self.assertNotIn("SomeUntrackedKey", info)


class TestVmstat(unittest.TestCase):
    def test_pages_and_bytes_both_kept(self):
        vm = mc.parse_vmstat(VMSTAT_FIXTURE)
        self.assertEqual(vm["pgactivate_pages"], 19682524199)
        self.assertEqual(
            vm["pgactivate"], 19682524199 * mc.PAGE_SIZE)

    def test_refault_kinds(self):
        vm = mc.parse_vmstat(VMSTAT_FIXTURE)
        self.assertEqual(vm["pgrefault_normal_pages"], 9258741)
        self.assertEqual(vm["pgrefault_dma_pages"], 0)
        self.assertEqual(vm["workingset_refault_file_pages"], 15916121515)

    def test_swap_io_counters(self):
        vm = mc.parse_vmstat(VMSTAT_FIXTURE)
        self.assertEqual(vm["pswpin_pages"], 2938471)
        self.assertEqual(vm["pswpout_pages"], 8812345)

    def test_unknown_ignored(self):
        vm = mc.parse_vmstat(VMSTAT_FIXTURE)
        self.assertNotIn("some_unknown_field_pages", vm)


class TestPressure(unittest.TestCase):
    def test_some_and_full(self):
        psi = mc.parse_pressure(PRESSURE_FIXTURE)
        self.assertAlmostEqual(psi["some"]["avg10"], 3.34)
        self.assertAlmostEqual(psi["full"]["avg300"], 3.72)
        self.assertEqual(psi["some"]["total"], 79031864479.0)

    def test_missing_full_is_absence_not_zero(self):
        psi = mc.parse_pressure("some avg10=1.00 avg60=1.00 avg300=1.00 total=5\n")
        self.assertNotIn("full", psi)


class TestMmstat(unittest.TestCase):
    def test_physical_and_ratio(self):
        zram = mc.parse_mmstat(MMSTAT_FIXTURE)
        self.assertEqual(zram["mem_used_total"], 1229512704)
        self.assertEqual(zram["orig_data_size"], 4379217920)
        self.assertAlmostEqual(zram["compr_ratio"], 4379217920 / 1229512704, places=2)

    def test_empty_zram_ratio_is_none_not_zero(self):
        zram = mc.parse_mmstat(MMSTAT_EMPTY)
        self.assertEqual(zram["mem_used_total"], 0)
        self.assertIsNone(zram["compr_ratio"])


class TestSwaps(unittest.TestCase):
    def test_rows_and_no_summing_of_kinds(self):
        rows = mc.parse_swaps(SWAPS_FIXTURE)
        self.assertEqual(len(rows), 3)
        zram_row = [r for r in rows if r["type"] == "partition"][0]
        self.assertEqual(zram_row["used_bytes"], 4487216 * 1024)
        disk = [r for r in rows if r["type"] == "file"]
        self.assertEqual(len(disk), 2)


class TestCgroup(unittest.TestCase):
    def test_stat_values(self):
        stat = mc.parse_cgroup_memorystat(CGROUP_STAT_FIXTURE)
        self.assertEqual(stat["anon"], 947086336)
        self.assertEqual(stat["inactive_file"], 196501504)
        # Working-set counters are page counts; kept under _pages so the
        # unit is never confused with the byte-valued lines above.
        self.assertEqual(
            stat["workingset_refault_file"], 12556653429)
        self.assertNotIn("future_kernel_key", stat)

    def test_events(self):
        events = mc.parse_cgroup_memory_events(CGROUP_EVENTS_FIXTURE)
        self.assertEqual(events["high"], 3)
        self.assertEqual(events["oom_kill"], 0)

    def test_simple_current(self):
        self.assertEqual(mc.parse_cgroup_simple("12345\n"), 12345)
        self.assertEqual(mc.parse_cgroup_simple(""), -1)


class TestDiagnosis(unittest.TestCase):
    def _snap(self):
        return {
            "meminfo": mc.parse_meminfo(MEMINFO_FIXTURE),
            "cgroup": {"memory_stat": mc.parse_cgroup_memorystat(
                CGROUP_STAT_FIXTURE)},
            "zram": mc.parse_mmstat(MMSTAT_FIXTURE),
            "swap_devices": mc.parse_swaps(SWAPS_FIXTURE),
        }

    def test_scales_are_disjoint_and_reasoned(self):
        diag = mc.diagnose_reclaimability(self._snap())
        scales = {c["component"]: c["scale"] for c in diag["components"]}
        self.assertEqual(
            scales["cgroup_inactive_file"], mc.SCALE_SAFE)
        self.assertEqual(
            scales["cgroup_anon"], mc.SCALE_COST)
        self.assertEqual(
            scales["cgroup_pagetables"], mc.SCALE_NOT)
        self.assertEqual(
            scales["zram_physical"], mc.SCALE_COST)
        for component in diag["components"]:
            self.assertTrue(component["reason"].strip())
        self.assertEqual(diag["safely_reclaimable_bytes"],
                         self._snap()["cgroup"]["memory_stat"]["inactive_file"])

    def test_every_component_carries_reason(self):
        diag = mc.diagnose_reclaimability(self._snap())
        self.assertGreater(len(diag["components"]), 5)
        for component in diag["components"]:
            self.assertGreater(len(component["reason"]), 20)
            self.assertIn(component["scale"],
                          (mc.SCALE_SAFE, mc.SCALE_PARTIAL,
                           mc.SCALE_NOT, mc.SCALE_COST))


class TestSnapshotShape(unittest.TestCase):
    def test_live_snapshot_shape_readonly(self):
        snap = mc.snapshot()
        self.assertEqual(snap["schema"], "d2.composition.v1")
        self.assertIn("semantic_warning", snap)
        # No writes anywhere: this test only reads /proc. Assert the parts
        # a real run depends on are present on this host.
        self.assertIsNotNone(snap["meminfo"])
        self.assertIsNotNone(snap["psi_memory"])
        self.assertTrue(json.dumps(snap))  # JSON-serialisable

    def test_snapshot_with_missing_cgroup_reports_null(self):
        snap = mc.snapshot(cgroup_path="/nonexistent/d2-fixture-cgroup")
        self.assertIsNone(snap["cgroup"]["memory_current"])
        self.assertIsNone(snap["cgroup"]["memory_stat"])


if __name__ == "__main__":
    unittest.main()
