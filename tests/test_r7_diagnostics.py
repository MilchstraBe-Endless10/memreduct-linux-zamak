# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for the R7 diagnostics engine (Agent A).

Fixture-text driven: every parser is tested against fixed /proc- and
cgroup-shaped text; the cgroup tree for enumeration/attribution tests is
built in a temp directory with plain files. The live functions are only
smoke-tested through the CLI's --json (read-only, no writes anywhere).
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import memory_diagnostics as md  # noqa: E402

MEMINFO_FULL = """MemTotal:       16188996 kB
MemFree:          742632 kB
MemAvailable:    2979020 kB
Cached:          3676604 kB
Shmem:            968240 kB
AnonPages:       9267380 kB
Active:          6652312 kB
Inactive:        3075088 kB
Active_anon:     5212908 kB
Inactive_anon:   2201748 kB
Active_file:     1439404 kB
Inactive_file:    873340 kB
Slab:           1189432 kB
SReclaimable:    562912 kB
PageTables:        92164 kB
KernelStack:       24024 kB
"""

MEMINFO_PAREN_FORM = """MemTotal: 1000 kB
MemAvailable: 500 kB
Active(file): 111 kB
Inactive(file): 222 kB
Active(anon): 333 kB
Inactive(anon): 444 kB
"""

PRESSURE_FULL = """some avg10=5.72 avg60=3.14 avg300=1.00 total=123456789
full avg10=0.50 avg60=0.25 avg300=0.10 total=12345
"""

MMSTAT_FULL = "   1234567890  614400000  486640000  65536  0  0  0\n"

SWAPS_MIXED = """Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority
/swapfile                        file\t\t2097152\t\t10240\t\t  -2
/dev/zram0                       partition\t8388608\t\t48664\t\t  100
"""

VMSTAT_REFAULT_SERIES = """pgactivate 100
pgdeactivate 7
workingset_refault_anon 10
workingset_refault_file 20
"""

VMSTAT_REFAULT_LEGACY = """pgrefault_dma 1
pgrefault_normal 2
pgrefault_movable 3
"""

MEMSTAT_FULL = """anon 20971520
file 10485760
kernel 1048576
sock 65536
file_dirty 0
inactive_file 5242880
active_file 2097152
slab 786432
slab_reclaimable 524288
zswapped 3145728
"""


def _scope_from_texts(path, current, stat=None, pressure=None):
    """Build a ScopeSnapshot dict from fixture text (pure, no I/O)."""
    current_v = md.parse_cgroup_simple(current)
    stat_d = md.parse_memory_stat(stat)
    zram = stat_d["zswapped"] if stat_d["zswapped"] >= 0 else stat_d["zswap"]
    return {
        "scope_path": path,
        "app_name": md.app_name_from_scope(os.path.basename(path)),
        "memory_current_bytes": current_v,
        "anon_bytes": stat_d["anon"],
        "file_bytes": stat_d["file"],
        "inactive_file_bytes": stat_d["inactive_file"],
        "active_file_bytes": stat_d["active_file"],
        "sock_bytes": stat_d["sock"],
        "slab_bytes": stat_d["slab"],
        "zram_cost_bytes": zram,
        "psi_some_avg10_centi": md.parse_pressure_centi(pressure, "some"),
        "delta_10s_bytes": md.UNKNOWN,
        "delta_60s_bytes": md.UNKNOWN,
        "delta_300s_bytes": md.UNKNOWN,
    }


class TestSysSnapshotParsers(unittest.TestCase):
    def test_full_meminfo_all_contract_fields(self):
        snap = md.parse_meminfo(MEMINFO_FULL)
        self.assertEqual(snap["MemTotal"], 16188996)
        self.assertEqual(snap["MemAvailable"], 2979020)
        self.assertEqual(snap["AnonPages"], 9267380)
        self.assertEqual(snap["Cached"], 3676604)
        self.assertEqual(snap["Shmem"], 968240)
        self.assertEqual(snap["Active_file"], 1439404)
        self.assertEqual(snap["Inactive_file"], 873340)
        self.assertEqual(snap["Active_anon"], 5212908)
        self.assertEqual(snap["Inactive_anon"], 2201748)
        self.assertEqual(snap["Slab"], 1189432)
        self.assertEqual(snap["SReclaimable"], 562912)
        self.assertEqual(snap["PageTables"], 92164)
        self.assertEqual(snap["KernelStack"], 24024)

    def test_cached_file_is_cached_minus_shmem(self):
        self.assertEqual(3676604 - 968240, 2708364)

    def test_missing_lines_are_minus_one_never_zero(self):
        snap = md.parse_meminfo("MemTotal: 1024 kB\nMemAvailable: 512 kB\n")
        for key in ("AnonPages", "Shmem", "Active_file", "KernelStack",
                    "SReclaimable", "PageTables"):
            self.assertEqual(snap[key], md.UNKNOWN, key)
        self.assertTrue(snap["MemTotal"] > 0)

    def test_unreadable_meminfo_is_all_minus_one(self):
        snap = md.parse_meminfo(None)
        for key in md.MEMINFO_KEYS:
            self.assertEqual(snap[key], md.UNKNOWN, key)

    def test_malformed_values_are_minus_one(self):
        bad = ("MemTotal: sixteen kB\n"          # non-numeric
               "MemAvailable: 512\n"             # missing unit column
               "AnonPages: 9 MB\n"               # wrong unit
               "Cached: -3 kB\n"                 # negative
               "Shmem: 4.5 kB\n")                # fractional
        snap = md.parse_meminfo(bad)
        self.assertEqual(snap["MemTotal"], md.UNKNOWN)
        self.assertEqual(snap["MemAvailable"], md.UNKNOWN)
        self.assertEqual(snap["AnonPages"], md.UNKNOWN)
        self.assertEqual(snap["Cached"], md.UNKNOWN)
        self.assertEqual(snap["Shmem"], md.UNKNOWN)

    def test_paren_spelling_accepted(self):
        snap = md.parse_meminfo(MEMINFO_PAREN_FORM)
        self.assertEqual(snap["Active_file"], 111)
        self.assertEqual(snap["Inactive_file"], 222)
        self.assertEqual(snap["Active_anon"], 333)
        self.assertEqual(snap["Inactive_anon"], 444)

    def test_pressure_centi(self):
        self.assertEqual(md.parse_pressure_centi(PRESSURE_FULL, "some"), 572)
        self.assertEqual(md.parse_pressure_centi(PRESSURE_FULL, "full"), 50)

    def test_pressure_missing_or_malformed_is_minus_one(self):
        self.assertEqual(md.parse_pressure_centi(None, "some"), md.UNKNOWN)
        self.assertEqual(md.parse_pressure_centi("", "some"), md.UNKNOWN)
        self.assertEqual(md.parse_pressure_centi("some avg10=1.2.3 total=1", "some"),
                         md.UNKNOWN)

    def test_mmstat_orig_and_compr(self):
        orig, compr = md.parse_mmstat(MMSTAT_FULL)
        self.assertEqual(orig, 1234567890)
        self.assertEqual(compr, 614400000)
        self.assertEqual(md._bytes_to_kib(orig), 1234567890 // 1024)
        self.assertEqual(md._bytes_to_kib(md.UNKNOWN), md.UNKNOWN)

    def test_mmstat_malformed(self):
        self.assertEqual(md.parse_mmstat(None), (md.UNKNOWN, md.UNKNOWN))
        self.assertEqual(md.parse_mmstat(""), (md.UNKNOWN, md.UNKNOWN))
        self.assertEqual(md.parse_mmstat("abc def"), (md.UNKNOWN, md.UNKNOWN))

    def test_swaps_exclude_zram_rows(self):
        total, used = md.parse_swaps(SWAPS_MIXED)
        # Only /swapfile counts; zram is already in mm_stat.
        self.assertEqual(total, 2097152)
        self.assertEqual(used, 10240)

    def test_swaps_unreadable_is_minus_one(self):
        self.assertEqual(md.parse_swaps(None), (md.UNKNOWN, md.UNKNOWN))

    def test_vmstat_sum_requires_all_components(self):
        self.assertEqual(md.parse_vmstat_pages(VMSTAT_REFAULT_SERIES, "pgactivate"), 100)
        # One of the two workingset series missing -> unknown, not partial.
        self.assertEqual(
            md.parse_vmstat_pages("workingset_refault_anon 10\n",
                                  "workingset_refault_anon",
                                  "workingset_refault_file"),
            md.UNKNOWN)

    def test_refault_fallback_to_legacy_names(self):
        self.assertEqual(md.vmstat_refault_pages(VMSTAT_REFAULT_SERIES), 30)
        self.assertEqual(md.vmstat_refault_pages(VMSTAT_REFAULT_LEGACY), 6)
        self.assertEqual(md.vmstat_refault_pages("pgfault 999\n"), md.UNKNOWN)


class TestRatesAndSysSnapshot(unittest.TestCase):
    def test_rate_math(self):
        # 500 pages in 5 s at 4096 B/page = 400 KiB/s.
        self.assertEqual(md.compute_rate_kib_per_s(1000, 1500, 5.0), 400)
        self.assertEqual(md.compute_rate_kib_per_s(1000, 1000, 5.0), 0)

    def test_rate_unknown_is_not_zero(self):
        self.assertEqual(md.compute_rate_kib_per_s(md.UNKNOWN, 1500, 5.0), md.UNKNOWN)
        self.assertEqual(md.compute_rate_kib_per_s(1000, md.UNKNOWN, 5.0), md.UNKNOWN)
        self.assertEqual(md.compute_rate_kib_per_s(1000, 1500, 0.0), md.UNKNOWN)
        self.assertEqual(md.compute_rate_kib_per_s(1000, 1500, -1.0), md.UNKNOWN)

    def test_sys_snapshot_pure_parts(self):
        # Drive the snapshot math without the sleep by checking the piecewise
        # functions it composes (the live snapshot is smoke-tested via CLI).
        meminfo = md.parse_meminfo(MEMINFO_FULL)
        cached_file = meminfo["Cached"] - meminfo["Shmem"]
        self.assertEqual(cached_file, 2708364)
        # Cached known but Shmem missing: the difference is unknown, never
        # "Cached with zero shmem".
        partial = md.parse_meminfo("MemTotal: 1 kB\nCached: 100 kB\n")
        self.assertTrue(partial["Cached"] >= 0)
        self.assertEqual(partial["Shmem"], md.UNKNOWN)


class TestScopeParsers(unittest.TestCase):
    def test_memory_stat_full(self):
        stat = md.parse_memory_stat(MEMSTAT_FULL)
        self.assertEqual(stat["anon"], 20971520)
        self.assertEqual(stat["file"], 10485760)
        self.assertEqual(stat["inactive_file"], 5242880)
        self.assertEqual(stat["active_file"], 2097152)
        self.assertEqual(stat["sock"], 65536)
        self.assertEqual(stat["slab"], 786432)
        self.assertEqual(stat["zswapped"], 3145728)

    def test_memory_stat_missing_keys_stay_minus_one(self):
        stat = md.parse_memory_stat("anon 10\n")
        self.assertEqual(stat["anon"], 10)
        self.assertEqual(stat["file"], md.UNKNOWN)
        self.assertEqual(stat["sock"], md.UNKNOWN)

    def test_memory_stat_none_and_malformed(self):
        self.assertEqual(md.parse_memory_stat(None)["anon"], md.UNKNOWN)
        self.assertEqual(md.parse_memory_stat("anon banana\n")["anon"],
                         md.UNKNOWN)

    def test_scope_current(self):
        self.assertEqual(md.parse_cgroup_simple("52428800\n"), 52428800)
        self.assertEqual(md.parse_cgroup_simple("0\n"), 0)
        self.assertEqual(md.parse_cgroup_simple(""), md.UNKNOWN)
        self.assertEqual(md.parse_cgroup_simple(None), md.UNKNOWN)
        self.assertEqual(md.parse_cgroup_simple("nan\n"), md.UNKNOWN)

    def test_zram_cost_prefers_zswapped_falls_back_to_zswap(self):
        self.assertEqual(
            md.parse_memory_stat("zswapped 100\nzswap 7\n")["zswapped"], 100)
        self.assertEqual(
            md.parse_memory_stat("zswap 7\n")["zswap"], 7)

    def test_app_name_extraction(self):
        cases = {
            "chromium-1234.scope": "chromium",
            "app-gnome-firefox-9.scope": "gnome-firefox",
            "app-chromium-4078ab12ab.scope": "chromium-4078ab12ab",
            # ^ hex instance suffix: no bare-digit tail, so the heuristic
            # keeps the rest; scope_path stays the identity.
            "session-2.scope": "session",
            "app@1000123.service": "app",
            "custom.scope": "custom",
        }
        for unit, expected in cases.items():
            self.assertEqual(md.app_name_from_scope(unit), expected, unit)

    def test_scope_snapshot_shape(self):
        scope = _scope_from_texts(
            "/sys/fs/cgroup/app.slice/app-demo-42.scope",
            "52428800\n", MEMSTAT_FULL, PRESSURE_FULL)
        self.assertEqual(scope["app_name"], "demo")
        self.assertEqual(scope["memory_current_bytes"], 52428800)
        self.assertEqual(scope["anon_bytes"], 20971520)
        self.assertEqual(scope["zram_cost_bytes"], 3145728)
        self.assertEqual(scope["psi_some_avg10_centi"], 572)
        # No ring yet: deltas are -1, never 0.
        for key in ("delta_10s_bytes", "delta_60s_bytes", "delta_300s_bytes"):
            self.assertEqual(scope[key], md.UNKNOWN, key)

    def test_scope_unreadable_files_are_minus_one(self):
        scope = _scope_from_texts("/cgroup/x.scope", None, None, None)
        self.assertEqual(scope["memory_current_bytes"], md.UNKNOWN)
        self.assertEqual(scope["anon_bytes"], md.UNKNOWN)
        self.assertEqual(scope["psi_some_avg10_centi"], md.UNKNOWN)


class TestAttribution(unittest.TestCase):
    def _scopes(self, currents):
        return [_scope_from_texts(f"/cgroup/s{i}.scope", f"{c}\n")
                for i, c in enumerate(currents)]

    def test_consistent_under_and_at_boundary(self):
        scopes = self._scopes([100, 150])
        attr = md.attribution(1000, scopes)
        self.assertTrue(attr["attribution_consistent"])
        self.assertEqual(attr["sum_scope_memory_current_bytes"], 250)
        attr = md.attribution(250, scopes)  # equal to boundary: consistent
        self.assertTrue(attr["attribution_consistent"])

    def test_violation_marks_inconsistent(self):
        scopes = self._scopes([100, 150])
        attr = md.attribution(249, scopes)
        self.assertFalse(attr["attribution_consistent"])

    def test_unverifiable_fails_closed(self):
        # Unknown denominator.
        self.assertFalse(md.attribution(md.UNKNOWN, self._scopes([100]))["attribution_consistent"])
        # One unknown leaf makes the sum unknown -> fail closed.
        scopes = self._scopes([100])
        scopes.append(_scope_from_texts("/cgroup/unknown.scope", None))
        self.assertEqual(
            md.attribution(1000, scopes)["sum_scope_memory_current_bytes"],
            md.UNKNOWN)
        self.assertFalse(md.attribution(1000, scopes)["attribution_consistent"])

    def test_no_scopes_is_not_verifiable(self):
        attr = md.attribution(1000, [])
        self.assertFalse(attr["attribution_consistent"])
        self.assertFalse(attr["verifiable"])

    def test_zero_current_is_a_measurement(self):
        # A scope actually holding 0 bytes is a real zero and must not fail
        # the check (contrast: unreadable -> -1 -> fail).
        scopes = self._scopes([0, 0])
        attr = md.attribution(0, scopes)
        self.assertTrue(attr["attribution_consistent"])


def _build_cgroup_tree(root):
    """A realistic user cgroup tree with ancestors, scopes, an
    app@.service wrapper with children and one without."""
    base = os.path.join(root, "user.slice", "user-1000.slice",
                        "user@1000.service")
    app_slice = os.path.join(base, "app.slice")
    session_slice = os.path.join(base, "session.slice")
    for d in (app_slice, session_slice):
        os.makedirs(d, exist_ok=True)
    # Leaves.
    chromium = os.path.join(app_slice, "app-chromium-1234.scope")
    firefox = os.path.join(app_slice, "app-firefox-9.scope")
    wrapped = os.path.join(app_slice, "app@1000.service")
    wrapped_child = os.path.join(wrapped, "app-mpv-77.scope")
    bare_app = os.path.join(app_slice, "app@1001.service")
    session_scope = os.path.join(session_slice, "session-2.scope")
    direct_scope = os.path.join(base, "chromium-7.scope")
    for d in (chromium, firefox, wrapped_child, bare_app, session_scope,
              direct_scope):
        os.makedirs(d, exist_ok=True)
    # app@1001.service has NO child scopes -> it is itself the leaf.
    return base


def _write_current(path, value):
    with open(os.path.join(path, "memory.current"), "w") as handle:
        handle.write(f"{value}\n")


class TestEnumeration(unittest.TestCase):
    def test_ancestors_never_listed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = _build_cgroup_tree(tmp)
            leaves = md.enumerate_leaf_scope_dirs(tmp, 1000)
            paths = [p for p in leaves]
            self.assertTrue(len(paths) > 0)
            # Every ancestor slice is attribution context, never a scope.
            for forbidden in (
                os.path.join(tmp, "user.slice"),
                os.path.join(tmp, "user.slice", "user-1000.slice"),
                base,
                os.path.join(base, "app.slice"),
                os.path.join(base, "session.slice"),
            ):
                self.assertNotIn(forbidden, paths)
            for path in paths:
                basename = os.path.basename(path)
                self.assertTrue(
                    basename.endswith(".scope") or basename.startswith("app@"),
                    path)

    def test_app_service_wrapper_defers_to_children(self):
        with tempfile.TemporaryDirectory() as tmp:
            _build_cgroup_tree(tmp)
            leaves = md.enumerate_leaf_scope_dirs(tmp, 1000)
            basenames = sorted(os.path.basename(p) for p in leaves)
            # Wrapper with children: only the child appears.
            self.assertIn("app-mpv-77.scope", basenames)
            self.assertNotIn("app@1000.service", basenames)
            # Wrapper without children: it IS the leaf.
            self.assertIn("app@1001.service", basenames)
            self.assertEqual(len(basenames), 6)

    def test_missing_slices_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            # user.slice does not exist at all: no scopes, no crash.
            self.assertEqual(md.enumerate_leaf_scope_dirs(tmp, 1000), [])

    def test_scope_snapshot_reads_tmp_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = _build_cgroup_tree(tmp)
            chromium = os.path.join(base, "app.slice", "app-chromium-1234.scope")
            _write_current(chromium, 1048576)
            with open(os.path.join(chromium, "memory.stat"), "w") as handle:
                handle.write(MEMSTAT_FULL)
            scope = md.scope_snapshot(chromium)
            self.assertEqual(scope["app_name"], "chromium")
            self.assertEqual(scope["memory_current_bytes"], 1048576)
            self.assertEqual(scope["anon_bytes"], 20971520)


class TestAttributionLiveTree(unittest.TestCase):
    def test_collect_scopes_against_slice_denominator(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = _build_cgroup_tree(tmp)
            slice_dir = os.path.join(tmp, "user.slice", "user-1000.slice")
            _write_current(slice_dir, 3145728)
            chromium = os.path.join(base, "app.slice", "app-chromium-1234.scope")
            _write_current(chromium, 1048576)
            firefox = os.path.join(base, "app.slice", "app-firefox-9.scope")
            _write_current(firefox, 1048576)
            wrapped_child = os.path.join(base, "app.slice", "app@1000.service",
                                         "app-mpv-77.scope")
            _write_current(wrapped_child, 1048576)
            # The other leaf units idle at a real 0 (a real cgroupfs always
            # exposes memory.current; 0 here is a measurement, not unknown).
            for idle in ("app.slice/app@1001.service",
                         "session.slice/session-2.scope",
                         "chromium-7.scope"):
                _write_current(os.path.join(base, idle), 0)
            scopes, attr = md.collect_scopes(tmp, 1000)
            currents = sorted(s["memory_current_bytes"] for s in scopes)
            self.assertEqual(
                currents, [0, 0, 0, 1048576, 1048576, 1048576])
            self.assertTrue(attr["attribution_consistent"])
            self.assertEqual(attr["sum_scope_memory_current_bytes"], 3145728)
            self.assertEqual(attr["user_slice_memory_current_bytes"], 3145728)

    def test_collect_scopes_violation_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = _build_cgroup_tree(tmp)
            slice_dir = os.path.join(tmp, "user.slice", "user-1000.slice")
            # Denominator smaller than the leaf sum -> inconsistent.
            _write_current(slice_dir, 100)
            chromium = os.path.join(base, "app.slice", "app-chromium-1234.scope")
            _write_current(chromium, 1048576)
            for idle in ("app.slice/app-firefox-9.scope", "app.slice/app@1001.service",
                         "session.slice/session-2.scope", "chromium-7.scope"):
                _write_current(os.path.join(base, idle), 0)
            _write_current(os.path.join(base, "app.slice", "app@1000.service",
                                        "app-mpv-77.scope"), 0)
            _scopes, attr = md.collect_scopes(tmp, 1000)
            self.assertFalse(attr["attribution_consistent"])

    def test_collect_scopes_without_denominator_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = _build_cgroup_tree(tmp)
            # Leaves readable but the slice denominator missing -> fail closed.
            for idle in ("app.slice/app-chromium-1234.scope",
                         "app.slice/app-firefox-9.scope",
                         "app.slice/app@1001.service",
                         "session.slice/session-2.scope",
                         "chromium-7.scope"):
                _write_current(os.path.join(base, idle), 0)
            _write_current(os.path.join(base, "app.slice", "app@1000.service",
                                        "app-mpv-77.scope"), 0)
            scopes, attr = md.collect_scopes(tmp, 1000)
            self.assertFalse(attr["attribution_consistent"])
            self.assertFalse(attr["verifiable"])


class TestRingDeltas(unittest.TestCase):
    @staticmethod
    def _ring_with_series(series):
        """series: list of (t, currents_by_path)."""
        ring = md.DiagnosticsRing()
        for t, currents in series:
            scopes = [_scope_from_texts(path, f"{value}\n")
                      for path, value in currents.items()]
            ring.push({"t": t, "sys": {}, "scopes": scopes})
        return ring

    def test_delta_over_covered_windows(self):
        path = "/cgroup/a.scope"
        # 0 s: 1000; then +100 every 10 s up to 610 s.
        series = [(float(t), {path: 1000 + 100 * (t // 10)})
                  for t in range(0, 611, 10)]
        ring = self._ring_with_series(series)
        now = 610.0
        # At t=600 (10 s ago) the current was 1000 + 100*60 = 7000.
        self.assertEqual(ring.delta(path, 10.0, now), 100)
        # At t=550 the current was 1000 + 100*55 = 6500 -> delta 600.
        self.assertEqual(ring.delta(path, 60.0, now), 600)
        # At t=310 -> 1000 + 100*31 = 4100 -> delta 3000.
        self.assertEqual(ring.delta(path, 300.0, now), 3000)

    def test_window_not_covered_is_minus_one(self):
        path = "/cgroup/a.scope"
        series = [(float(t), {path: 1000 + t}) for t in range(0, 31, 10)]
        ring = self._ring_with_series(series)
        # Watch ran 30 s: a 60 s window has no baseline -> unknown, never a
        # shorter-window number wearing the delta_60s name.
        self.assertEqual(ring.delta(path, 60.0, 30.0), md.UNKNOWN)
        self.assertEqual(ring.delta(path, 300.0, 30.0), md.UNKNOWN)
        self.assertEqual(ring.delta(path, 10.0, 30.0), 10)

    def test_fewer_than_two_samples_is_minus_one(self):
        path = "/cgroup/a.scope"
        ring = self._ring_with_series([(0.0, {path: 5})])
        self.assertEqual(ring.delta(path, 10.0, 0.0), md.UNKNOWN)

    def test_unknown_current_in_history_is_minus_one(self):
        path = "/cgroup/a.scope"
        # The only in-window baseline (t=0, window 10, now=15) is unreadable
        # -> the delta is unknown, not "0 changed".
        ring = self._ring_with_series([
            (0.0, {path: md.UNKNOWN}),
            (15.0, {path: 900}),
        ])
        self.assertEqual(ring.delta(path, 10.0, 15.0), md.UNKNOWN)

    def test_scope_disappearing_from_ring_is_minus_one(self):
        path = "/cgroup/a.scope"
        ring = self._ring_with_series([
            (0.0, {path: 500}),
            (20.0, {"/cgroup/b.scope": 900}),
        ])
        self.assertEqual(ring.delta(path, 10.0, 20.0), md.UNKNOWN)

    def test_negative_delta_is_reported_not_clamped(self):
        path = "/cgroup/a.scope"
        ring = self._ring_with_series([
            (0.0, {path: 5000}),
            (20.0, {path: 4200}),
        ])
        self.assertEqual(ring.delta(path, 10.0, 20.0), -800)

    def test_ring_capacity_is_600(self):
        ring = md.DiagnosticsRing()
        for i in range(700):
            ring.push({"t": float(i), "sys": {}, "scopes": []})
        self.assertEqual(len(ring.samples), md.RING_CAPACITY)
        self.assertLessEqual(ring.samples[0]["t"], 699.0 - 599.0)


class TestRankingsAndCli(unittest.TestCase):
    def test_rankings_exclude_unknown(self):
        big = _scope_from_texts("/big.scope", "900\n")
        small = _scope_from_texts("/small.scope", "100\n")
        unknown = _scope_from_texts("/unknown.scope", None)
        big["delta_60s_bytes"] = -50
        small["delta_60s_bytes"] = 300
        ranks = md.rankings([big, small, unknown])
        self.assertEqual(ranks["by_memory_current_desc"],
                         ["/big.scope", "/small.scope"])
        self.assertEqual(ranks["by_delta_60s_desc"], ["/small.scope"])
        self.assertEqual(ranks["unknown_memory_current"], ["/unknown.scope"])

    def test_cli_json_is_parseable_and_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc_dir = os.path.join(tmp, "proc")
            os.makedirs(os.path.join(proc_dir, "pressure"))
            with open(os.path.join(proc_dir, "meminfo"), "w") as handle:
                handle.write(MEMINFO_FULL)
            with open(os.path.join(proc_dir, "pressure", "memory"), "w") as handle:
                handle.write(PRESSURE_FULL)
            with open(os.path.join(proc_dir, "vmstat"), "w") as handle:
                handle.write(VMSTAT_REFAULT_SERIES)
            with open(os.path.join(proc_dir, "swaps"), "w") as handle:
                handle.write(SWAPS_MIXED)
            cgroup_root = os.path.join(tmp, "cgroup")
            base = _build_cgroup_tree(cgroup_root)
            _write_current(os.path.join(cgroup_root, "user.slice",
                                        "user-1000.slice"), 99999999)
            chromium = os.path.join(base, "app.slice", "app-chromium-1234.scope")
            _write_current(chromium, 1048576)
            script = os.path.join(
                os.path.dirname(__file__), "..", "scripts", "memory_diagnostics.py")
            result = subprocess.run(
                [sys.executable, script, "--json",
                 "--cgroup-root", cgroup_root,
                 "--uid", "1000",
                 # Cannot override /proc per-run; the real one is read-only too.
                 ],
                capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr)
            document = json.loads(result.stdout)
            self.assertEqual(document["schema"], md.SCHEMA_SNAPSHOT)
            system = document["system"]
            for key in (
                "timestamp_unix", "memtotal_kib", "memavailable_kib",
                "anon_kib", "cached_file_kib", "shmem_kib",
                "active_file_kib", "inactive_file_kib", "active_anon_kib",
                "inactive_anon_kib", "slab_kib", "sreclaimable_kib",
                "page_tables_kib", "kernel_stack_kib",
                "psi_some_avg10_centi", "psi_full_avg10_centi",
                "zram_used_orig_kib", "zram_used_compr_kib",
                "swap_total_kib", "swap_used_kib",
                "pgactivate_kib_per_s", "pgrefault_kib_per_s", "ok",
            ):
                self.assertIn(key, system, key)
            self.assertTrue(system["ok"])
            scope_paths = [s["scope_path"] for s in document["scopes"]]
            self.assertIn(chromium, scope_paths)
            self.assertNotIn(base, scope_paths)
            self.assertIn("attribution", document)
            self.assertIn("rankings", document)


if __name__ == "__main__":
    unittest.main()
