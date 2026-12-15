#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""R7 memory diagnostics engine (contract docs/R7-SHARED-CONTRACT.md §1).

Three jobs, all strictly read-only (every open is O_RDONLY, nothing here
ever writes to /proc, /sys or a cgroupfs directory):

1. System profile (§1.1): one SysSnapshot of the whole machine from
   /proc/meminfo, /proc/pressure/memory, /sys/block/zram0/mm_stat,
   /proc/swaps and /proc/vmstat (pgactivate + workingset_refault rates).

2. cgroup v2 attribution (§1.2/§1.3): enumerate the user's LEAF scopes
   (systemd *.scope units and app@*.service units under
   user.slice/user-<uid>.slice/user@<uid>.service/{app,session}.slice and
   directly under user@<uid>.service), read memory.current / memory.stat /
   memory.pressure for each, and check the anti-double-counting invariant
   sum(scope.memory.current) <= user-<uid>.slice memory.current. Ancestors
   are never listed as scopes and never added into one.

3. Time dimension (§1.4): --watch keeps a 600-sample ring at 1 s intervals,
   persists every sample as JSONL, and fills per-scope delta_10s/60s/300s
   plus stock/increment rankings.

Every parser is a pure function of text so the unit tests run on fixture
text; only the *_live functions touch the real system.

Unknown is -1, never 0 (docs/R7-SHARED-CONTRACT.md §1.1). A missing file is
a measurement we do not have; writing 0 would silently deflate sums and
rankings. Callers that need "no change" vs "not measured" must keep the -1.

Calibres (scripts/mem_composition.py, kept separate here too):
  - SysSnapshot is the machine. ScopeSnapshot is one cgroup charge.
  - The two are NEVER added, compared or substituted for each other.
  - zram fields are cost accountings (compressed pool occupancy), not gains.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import deque

PAGE_SIZE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
UNKNOWN = -1
RING_CAPACITY = 600          # §1.4: >= 600 samples in the ring
WATCH_INTERVAL_S = 1.0       # §1.4: 1 s cadence
SCHEMA_SNAPSHOT = "r7.diagnostics.snapshot.v1"
SCHEMA_REPORT = "r7.diagnostics.report.v1"

MEMINFO_KEYS = (
    "MemTotal", "MemAvailable", "AnonPages", "Cached", "Shmem",
    "Active", "Inactive", "Active_anon", "Inactive_anon",
    "Active_file", "Inactive_file", "Slab", "SReclaimable",
    "PageTables", "KernelStack",
)


# ---------------------------------------------------------------- readers --

def read_text(path: str) -> str | None:
    """Read one file strictly O_RDONLY; unreadable is None, never ''."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return None
    try:
        chunks = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
    except OSError:
        return None
    finally:
        os.close(fd)
    return b"".join(chunks).decode("utf-8", errors="replace")


# ---------------------------------------------------------------- parsers --
# Pure text -> data. Unreadable / absent / malformed -> UNKNOWN (-1).

def parse_meminfo(text: str | None) -> dict:
    """'/proc/meminfo' rows to BYTES? No: to kB exactly as reported. Unknown
    keys are -1 so a future kernel removing a line cannot fake a zero."""
    out = {key: UNKNOWN for key in MEMINFO_KEYS}
    if text is None:
        return out
    for line in text.splitlines():
        parts = line.split(":")
        if len(parts) != 2:
            continue
        # Split-listing fields have two kernel spellings: the real
        # /proc/meminfo form "Active(file)" and the documentation form
        # "Active_file". Normalize to the underscore form; never guess.
        key = parts[0].strip()
        if "(" in key and key.endswith(")"):
            key = key[:key.index("(")] + "_" + key[key.index("(") + 1:-1]
        if key not in MEMINFO_KEYS:
            continue
        fields = parts[1].split()
        if len(fields) < 2 or fields[1] != "kB":
            continue  # malformed: stays -1
        try:
            value = int(fields[0])
        except ValueError:
            continue
        if value < 0:
            continue  # negative is not a measurement
        out[key] = value
    return out


def parse_pressure_centi(text: str | None, row: str) -> int:
    """avg10 of one PSI row ('some'/'full') in centi-percent; -1 unknown."""
    if text is None:
        return UNKNOWN
    for line in text.splitlines():
        parts = line.split()
        if not parts or parts[0] != row:
            continue
        for field in parts[1:]:
            if "=" not in field:
                continue
            name, raw = field.split("=", 1)
            if name != "avg10":
                continue
            try:
                value = float(raw)
            except ValueError:
                return UNKNOWN
            if value < 0:
                return UNKNOWN
            return int(round(value * 100))
        break
    return UNKNOWN


def parse_mmstat(text: str | None) -> tuple[int, int]:
    """/sys/block/zram0/mm_stat columns 0/1 (orig_data_size,
    compr_data_size) in bytes; each -1 when absent. Contract fields are
    KiB; conversion happens in the snapshot builder."""
    if text is None:
        return (UNKNOWN, UNKNOWN)
    fields = text.split()
    out = []
    for index in (0, 1):
        if len(fields) <= index:
            out.append(UNKNOWN)
            continue
        try:
            value = int(fields[index])
        except ValueError:
            value = UNKNOWN
        if value < 0:
            value = UNKNOWN
        out.append(value)
    return (out[0], out[1])


def parse_swaps(text: str | None) -> tuple[int, int]:
    """/proc/swaps partition/file rows, (total_kib, used_kib). zram devices
    are EXCLUDED: their compressed pages are already counted by mm_stat;
    summing both would double-count the same physical RAM."""
    if text is None:
        return (UNKNOWN, UNKNOWN)
    total = 0
    used = 0
    lines = text.splitlines()
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < 5:
            continue
        if parts[1] not in ("partition", "file"):
            continue
        if parts[0].startswith("/dev/zram"):
            continue
        try:
            size = int(parts[2])
            used_kib = int(parts[3])
        except ValueError:
            continue
        if size < 0 or used_kib < 0:
            continue
        total += size
        used += used_kib
    return (total, used)


def parse_vmstat_pages(text: str | None, *keys: str) -> int:
    """Sum of vmstat page counters, or -1 if ANY component is missing or
    malformed. A partial refault number would understate the cost signal:
    unknown components are never summed as 0."""
    if text is None:
        return UNKNOWN
    values = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        try:
            values[parts[0]] = int(parts[1])
        except ValueError:
            continue
    total = 0
    for key in keys:
        value = values.get(key)
        if value is None or value < 0:
            return UNKNOWN
        total += value
    return total


def vmstat_refault_pages(text: str | None) -> int:
    """workingset_refault_anon+file, falling back to the older
    pgrefault_dma/normal/movable triple; -1 when the kernel ships neither
    complete set."""
    series = parse_vmstat_pages(
        text, "workingset_refault_anon", "workingset_refault_file")
    if series >= 0:
        return series
    return parse_vmstat_pages(
        text, "pgrefault_dma", "pgrefault_normal", "pgrefault_movable")


def compute_rate_kib_per_s(before: int, after: int, dt_s: float) -> int:
    """Pages-counter delta -> KiB/s over the window. Unknown ends or a
    degenerate window -> -1: an unknown rate is not a zero rate."""
    if before < 0 or after < 0 or dt_s <= 0 or after < before:
        return UNKNOWN
    return int((after - before) * PAGE_SIZE / 1024.0 / dt_s)


def parse_cgroup_simple(text: str | None) -> int:
    """One-integer cgroup file (memory.current), bytes; -1 unknown."""
    if text is None:
        return UNKNOWN
    fields = text.split()
    if not fields:
        return UNKNOWN
    try:
        value = int(fields[0])
    except ValueError:
        return UNKNOWN
    return value if value >= 0 else UNKNOWN


MEMORY_STAT_KEYS = (
    "anon", "file", "inactive_file", "active_file", "sock", "slab",
    "zswap", "zswapped",
)


def parse_memory_stat(text: str | None) -> dict:
    """memory.stat subset (bytes). Keys the kernel does not expose stay -1."""
    out = {key: UNKNOWN for key in MEMORY_STAT_KEYS}
    if text is None:
        return out
    for line in text.splitlines():
        parts = line.split()
        if len(parts) != 2 or parts[0] not in out:
            continue
        try:
            value = int(parts[1])
        except ValueError:
            continue
        if value >= 0:
            out[parts[0]] = value
    return out


def app_name_from_scope(unit_name: str) -> str:
    """Naming heuristic: chromium-1234.scope -> chromium,
    app-gnome-firefox-9.scope -> gnome-firefox, app@1000123.service -> app.
    scope_path stays the authoritative identity."""
    name = unit_name
    if name.endswith(".scope"):
        name = name[: -len(".scope")]
    elif name.endswith(".service"):
        name = name[: -len(".service")]
    if name.startswith("app-"):
        name = name[len("app-"):]
    cut = None
    at = name.rfind("@")
    dash = name.rfind("-")
    for sep in (at, dash):
        if sep > 0 and name[sep + 1:].isdigit():
            cut = sep
            break
    if cut is not None:
        name = name[:cut]
    return name


# ------------------------------------------------------------ snapshots ----

def sys_snapshot(proc_dir: str = "/proc", zram_path: str = "/sys/block/zram0",
                 window_s: float = 1.0, timestamp: float | None = None) -> dict:
    """Whole-machine SysSnapshot (contract §1.1), all values KiB except
    PSI (centi-percent), rates (KiB/s over `window_s`) and timestamp.

    The vmstat rate window actually waits `window_s` between two reads:
    a snapshot that claims motion must measure motion. Pure parsing lives
    in the functions above; this is the only live-system part besides the
    scope functions, and everything it touches is read O_RDONLY.
    """
    meminfo = parse_meminfo(read_text(os.path.join(proc_dir, "meminfo")))
    pressure_text = read_text(os.path.join(proc_dir, "pressure", "memory"))
    mm_orig, mm_compr = parse_mmstat(read_text(os.path.join(zram_path, "mm_stat")))
    swap_total, swap_used = parse_swaps(read_text(os.path.join(proc_dir, "swaps")))

    vm_before = read_text(os.path.join(proc_dir, "vmstat"))
    if window_s and window_s > 0:
        time.sleep(window_s)
    vm_after = read_text(os.path.join(proc_dir, "vmstat")) if vm_before is not None else None

    pgactivate_rate = compute_rate_kib_per_s(
        parse_vmstat_pages(vm_before, "pgactivate"),
        parse_vmstat_pages(vm_after, "pgactivate"),
        window_s)
    refault_rate = compute_rate_kib_per_s(
        vmstat_refault_pages(vm_before), vmstat_refault_pages(vm_after),
        window_s)

    cached = meminfo["Cached"]
    shmem = meminfo["Shmem"]
    cached_file = cached - shmem if cached >= 0 and shmem >= 0 else UNKNOWN

    return {
        "timestamp_unix": int(time.time() if timestamp is None else timestamp),
        "memtotal_kib": meminfo["MemTotal"],
        "memavailable_kib": meminfo["MemAvailable"],
        "anon_kib": meminfo["AnonPages"],
        "cached_file_kib": cached_file,
        "shmem_kib": shmem,
        "active_file_kib": meminfo["Active_file"],
        "inactive_file_kib": meminfo["Inactive_file"],
        "active_anon_kib": meminfo["Active_anon"],
        "inactive_anon_kib": meminfo["Inactive_anon"],
        "slab_kib": meminfo["Slab"],
        "sreclaimable_kib": meminfo["SReclaimable"],
        "page_tables_kib": meminfo["PageTables"],
        "kernel_stack_kib": meminfo["KernelStack"],
        "psi_some_avg10_centi": parse_pressure_centi(pressure_text, "some"),
        "psi_full_avg10_centi": parse_pressure_centi(pressure_text, "full"),
        "zram_used_orig_kib": _bytes_to_kib(mm_orig),
        "zram_used_compr_kib": _bytes_to_kib(mm_compr),
        "swap_total_kib": swap_total,
        "swap_used_kib": swap_used,
        "pgactivate_kib_per_s": pgactivate_rate,
        "pgrefault_kib_per_s": refault_rate,
        # 1/true only when meminfo itself was readable: without it nothing
        # machine-wide can be shown honestly.
        "ok": meminfo["MemTotal"] > 0 and meminfo["MemAvailable"] >= 0,
    }


def _bytes_to_kib(value: int) -> int:
    # Contract fields are KiB; mm_stat is bytes. Truncation below 1 KiB is
    # a rounding record, not a lost measurement.
    return UNKNOWN if value < 0 else value // 1024


def scope_snapshot(scope_dir: str) -> dict:
    """One leaf scope's ScopeSnapshot (contract §1.2), bytes. Deltas are
    filled by the watch ring; a bare snapshot leaves them -1."""
    current = parse_cgroup_simple(read_text(os.path.join(scope_dir, "memory.current")))
    stat = parse_memory_stat(read_text(os.path.join(scope_dir, "memory.stat")))
    pressure_text = read_text(os.path.join(scope_dir, "memory.pressure"))
    zram_cost = stat["zswapped"]
    if zram_cost < 0:
        zram_cost = stat["zswap"]  # older kernels; else stays -1
    return {
        "scope_path": scope_dir,
        "app_name": app_name_from_scope(os.path.basename(scope_dir)),
        "memory_current_bytes": current,
        "anon_bytes": stat["anon"],
        "file_bytes": stat["file"],
        "inactive_file_bytes": stat["inactive_file"],
        "active_file_bytes": stat["active_file"],
        "sock_bytes": stat["sock"],
        "slab_bytes": stat["slab"],
        "zram_cost_bytes": zram_cost,
        "psi_some_avg10_centi": parse_pressure_centi(pressure_text, "some"),
        "delta_10s_bytes": UNKNOWN,
        "delta_60s_bytes": UNKNOWN,
        "delta_300s_bytes": UNKNOWN,
    }


def user_slice_dir(cgroup_root: str, uid: int) -> str:
    return os.path.join(cgroup_root, "user.slice", f"user-{uid}.slice")


def user_at_dir(cgroup_root: str, uid: int) -> str:
    return os.path.join(user_slice_dir(cgroup_root, uid), f"user@{uid}.service")


def enumerate_leaf_scope_dirs(cgroup_root: str, uid: int) -> list[str]:
    """LEAF scope directories only (contract §1.3).

    Scanned parents (those that exist):
      user@<uid>.service/app.slice, .../session.slice and user@<uid>.service
      itself (direct scopes like session-*.scope).

    Leaves are *.scope units and app@*.service units. An app@<n>.service
    directory that contains child *.scope dirs defers to its children: the
    parent's memory.current is an ancestor aggregate that INCLUDES them,
    and listing both would charge every page twice.

    Ancestor slices (user.slice, user-<uid>.slice, user@<uid>.service,
    app.slice, session.slice) are NEVER returned here; they only serve as
    the attribution denominator.
    """
    user_at = user_at_dir(cgroup_root, uid)
    parents = [
        os.path.join(user_at, "app.slice"),
        os.path.join(user_at, "session.slice"),
        user_at,
    ]
    leaves: list[str] = []
    for parent in parents:
        try:
            entries = sorted(os.listdir(parent))
        except OSError:
            continue
        for name in entries:
            if not (name.endswith(".scope") or
                    (name.startswith("app@") and name.endswith(".service"))):
                continue
            full = os.path.join(parent, name)
            if not os.path.isdir(full):
                continue
            if name.startswith("app@"):
                children = [
                    c for c in sorted(_safe_listdir(full))
                    if c.endswith(".scope")
                    and os.path.isdir(os.path.join(full, c))
                ]
                if children:
                    leaves.extend(os.path.join(full, c) for c in children)
                    continue
            leaves.append(full)
    return leaves


def _safe_listdir(path: str) -> list[str]:
    try:
        return os.listdir(path)
    except OSError:
        return []


def attribution(user_slice_current: int, scopes: list[dict]) -> dict:
    """§1.3 anti-double-counting check, fail-closed: an unreadable
    denominator or an unreadable leaf makes the check FAIL (False) and the
    sum UNKNOWN, because 'cannot verify' must be surfaced, not waved
    through. Equal to the boundary counts as consistent."""
    currents = [s["memory_current_bytes"] for s in scopes]
    any_unknown = any(c < 0 for c in currents)
    verifiable = user_slice_current >= 0 and not any_unknown and len(scopes) > 0
    total = sum(currents) if verifiable else (
        UNKNOWN if any_unknown else 0)
    if not verifiable:
        consistent = False
    else:
        consistent = total <= user_slice_current
    return {
        "rule": "sum(scope.memory.current) <= user-<uid>.slice memory.current",
        "user_slice_memory_current_bytes": user_slice_current,
        "sum_scope_memory_current_bytes": total,
        "attribution_consistent": consistent,
        "verifiable": verifiable,
    }


def collect_scopes(cgroup_root: str, uid: int) -> tuple[list[dict], dict]:
    """Live scope list + attribution result against user-<uid>.slice."""
    dirs = enumerate_leaf_scope_dirs(cgroup_root, uid)
    scopes = [scope_snapshot(d) for d in dirs]
    user_current = parse_cgroup_simple(read_text(
        os.path.join(user_slice_dir(cgroup_root, uid), "memory.current")))
    return scopes, attribution(user_current, scopes)


# ------------------------------------------------------------- watch ring --

class DiagnosticsRing:
    """§1.4: in-memory ring of RING_CAPACITY samples at 1 s cadence.

    Each sample: {"t": unix_seconds, "sys": SysSnapshot, "scopes": [...]}.
    Deltas are computed against the NEWEST sample that is at or before
    (now - window): a delta_60s over a watch that ran 30 s is -1 (window
    not covered), never a shorter-window number wearing its name.
    """

    def __init__(self, capacity: int = RING_CAPACITY):
        self.samples: deque = deque(maxlen=capacity)

    def push(self, sample: dict) -> None:
        self.samples.append(sample)

    def delta(self, scope_path: str, window_s: float, now: float) -> int:
        if len(self.samples) < 2:
            return UNKNOWN
        baseline = None
        for sample in self.samples:
            if sample["t"] <= now - window_s:
                baseline = sample
            else:
                break
        if baseline is None:
            return UNKNOWN
        current = self.samples[-1]
        before = _scope_current_in(baseline, scope_path)
        after = _scope_current_in(current, scope_path)
        if before < 0 or after < 0:
            return UNKNOWN
        return after - before

    def apply_deltas(self, scopes: list[dict]) -> None:
        now = self.samples[-1]["t"] if self.samples else time.time()
        for scope in scopes:
            scope["delta_10s_bytes"] = self.delta(scope["scope_path"], 10.0, now)
            scope["delta_60s_bytes"] = self.delta(scope["scope_path"], 60.0, now)
            scope["delta_300s_bytes"] = self.delta(scope["scope_path"], 300.0, now)


def _scope_current_in(sample: dict, scope_path: str) -> int:
    for scope in sample["scopes"]:
        if scope["scope_path"] == scope_path:
            return scope["memory_current_bytes"]
    return UNKNOWN


def watch_once(ring: DiagnosticsRing, cgroup_root: str, uid: int,
               window_s: float = WATCH_INTERVAL_S) -> dict:
    """One watch tick. The sys rate window doubles as the cadence: the
    caller sleeps only the remainder, so ticks land on 1 s."""
    sample = {
        "t": time.time(),
        "sys": sys_snapshot(window_s=window_s),
        "scopes": [scope_snapshot(d) for d in
                   enumerate_leaf_scope_dirs(cgroup_root, uid)],
    }
    ring.push(sample)
    return sample


def write_jsonl_line(handle, payload: dict) -> None:
    handle.write(json.dumps(payload, separators=(",", ":")) + "\n")
    handle.flush()


def rankings(scopes: list[dict]) -> dict:
    """§1.4 rankings. Unknown entries (-1) are excluded from a ranking and
    listed under 'unknown' instead of sorted as if they were zero."""
    known = [s for s in scopes if s["memory_current_bytes"] >= 0]
    unknown = [s["scope_path"] for s in scopes if s["memory_current_bytes"] < 0]
    by_stock = [s["scope_path"] for s in
                sorted(known, key=lambda s: s["memory_current_bytes"], reverse=True)]
    known_delta = [s for s in scopes if s["delta_60s_bytes"] >= 0]
    by_delta = [s["scope_path"] for s in
                sorted(known_delta, key=lambda s: s["delta_60s_bytes"], reverse=True)]
    return {
        "by_memory_current_desc": by_stock,
        "by_delta_60s_desc": by_delta,
        "unknown_memory_current": unknown,
    }


# ------------------------------------------------------------------ CLI ----

def build_snapshot_document(cgroup_root: str, uid: int, ring: DiagnosticsRing | None = None) -> dict:
    system = sys_snapshot(window_s=1.0)
    scopes, attr = collect_scopes(cgroup_root, uid)
    if ring is not None:
        ring.apply_deltas(scopes)
    return {
        "schema": SCHEMA_SNAPSHOT,
        "system": system,
        "scopes": scopes,
        "attribution": attr,
        "rankings": rankings(scopes),
        "page_size": PAGE_SIZE,
        "ring_capacity": RING_CAPACITY,
    }


def cmd_watch(args) -> int:
    """--watch [seconds]: ring at 1 s, JSONL persistence, final snapshot."""
    duration = args.watch if args.watch is not None else args.watch_seconds
    ring = DiagnosticsRing()
    handle = open(args.jsonl_out, "a", encoding="utf-8") if args.jsonl_out else None
    started = time.monotonic()
    ticks = 0
    try:
        while time.monotonic() - started < duration:
            tick_start = time.monotonic()
            sample = watch_once(ring, args.cgroup_root, args.uid)
            if handle is not None:
                write_jsonl_line(handle, {"type": "sample", **sample})
            ticks += 1
            remaining = WATCH_INTERVAL_S - (time.monotonic() - tick_start)
            if remaining > 0:
                time.sleep(remaining)
    finally:
        if handle is not None:
            handle.close()
    document = build_snapshot_document(args.cgroup_root, args.uid, ring=ring)
    document["watch"] = {"duration_s": duration, "ticks": ticks,
                         "ring_samples": len(ring.samples),
                         "jsonl_out": args.jsonl_out or ""}
    json.dump(document, sys.stdout, indent=1)
    sys.stdout.write("\n")
    return 0


def cmd_report(args) -> int:
    """--report: full memory-composition report on stdout.

    Uses a --window (default 10 s) two-sample measurement so per-scope
    window deltas and the vmstat rates are real, not -1. The window deltas
    live in the 'window' section; the contract's delta_10s/60s/300s stay
    -1 here because only a watch ring can fill them honestly.
    """
    baseline_scopes, _ = collect_scopes(args.cgroup_root, args.uid)
    system = sys_snapshot(window_s=max(args.window, 1.0))
    scopes, attr = collect_scopes(args.cgroup_root, args.uid)
    window_deltas = {}
    for base, now_scope in zip(baseline_scopes, scopes):
        if base["scope_path"] != now_scope["scope_path"]:
            continue  # set changed mid-window; do not fabricate a delta
        before = base["memory_current_bytes"]
        after = now_scope["memory_current_bytes"]
        window_deltas[now_scope["scope_path"]] = (
            after - before if before >= 0 and after >= 0 else UNKNOWN)
    report = {
        "schema": SCHEMA_REPORT,
        "timestamp_unix": system["timestamp_unix"],
        "page_size": PAGE_SIZE,
        "system": system,
        "scopes": scopes,
        "attribution": attr,
        "rankings": rankings(scopes),
        "window": {
            "duration_s": args.window,
            "per_scope_delta_bytes": window_deltas,
            "note": "scope memory.current difference over the report window; "
                    "delta_10s/60s/300s require a watch ring and stay -1 here",
        },
        "notes": [
            "SysSnapshot is the machine; scope values are cgroup charges; "
            "the two are never added or compared.",
            "zram fields are cost accountings (compressed pool), not gains.",
            "unknown fields are -1, never 0.",
        ],
    }
    json.dump(report, sys.stdout, indent=1)
    sys.stdout.write("\n")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="R7 read-only memory diagnostics (contract §1). "
                    "Never writes to /proc, /sys or cgroupfs.")
    parser.add_argument("--cgroup-root", default="/sys/fs/cgroup",
                        help="cgroup v2 mount root (default /sys/fs/cgroup)")
    parser.add_argument("--uid", type=int, default=None,
                        help="user whose scopes to attribute (default: current uid)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--json", action="store_true",
                      help="print one SysSnapshot + scopes + attribution as JSON")
    mode.add_argument("--watch", nargs="?", const=600.0, type=float,
                      default=None, metavar="SECONDS",
                      help="watch mode: %d-sample ring at 1 s, print final snapshot" % RING_CAPACITY)
    mode.add_argument("--report", action="store_true",
                      help="print a full memory-composition report as JSON")
    parser.add_argument("--watch-seconds", type=float, default=600.0,
                        help="watch duration when --watch is given bare (default 600)")
    parser.add_argument("--jsonl-out", default=None,
                        help="append every watch sample as one JSONL line to this file")
    parser.add_argument("--window", type=float, default=10.0,
                        help="report measurement window in seconds (default 10)")
    args = parser.parse_args(argv)
    if args.uid is None:
        args.uid = os.getuid()

    if args.json:
        document = build_snapshot_document(args.cgroup_root, args.uid)
        json.dump(document, sys.stdout, indent=1)
        sys.stdout.write("\n")
        return 0
    if args.watch is not None:
        return cmd_watch(args)
    return cmd_report(args)


if __name__ == "__main__":
    sys.exit(main())
