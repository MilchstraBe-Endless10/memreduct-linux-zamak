#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""D2 read-only memory composition diagnostics.

One module, two jobs, both strictly read-only:

1. Snapshot the real memory composition of this machine from /proc, /sys and
   (optionally) one cgroup v2 directory, as plain dicts ready for JSON.

2. Turn a snapshot into a reclaimability diagnosis: which components a
   file-first, app-scoped reclaim can actually move, which it must not touch,
   and why. This is the data model the GUI shows instead of a single
   meaningless "freed GB" number.

Every parser is a pure function of text so it can be unit-tested against
fixture snapshots; only snapshot() touches the live system, and it only ever
opens files O_RDONLY.

---- metric semantics (NOT interchangeable, do not add or subtract them) ----

RSS      Resident set of ONE process (smaps rollup / statm). Double-counts
         shared pages across processes. Not a machine quantity.
PSS      RSS with shared pages divided among sharers. Closer to "what this
         process really costs", still a per-process number.
memory.current
         The cgroup v2 memory charge of one scope: anon + file + sock + slab
         + kernel charged to that scope. NOT "process memory", NOT free RAM.
MemAvailable
         The kernel's own estimate of what could be handed out without
         swapping. The only one of these four that answers "can I start a new
         app". Estimation, includes reclaimable cache, changes by itself.
Anon pages
         malloc/stack/heap of processes. A swappiness=0 file-first reclaim
         (this project's only reclaim primitive) never takes them by design;
         they leave RAM only via swap-out, which is a cost we measure, not a
         benefit we promise.
File-backed pages
         Page cache charged to a scope (code, data, mmap'd files, read()
         cache). Clean ones are the safe targets of file-first reclaim.
Active/Inactive (file|anon)
         LRU halves. inactive_file is the best cold-page estimate available
         in cgroup memory.stat; active_file is the working set the kernel
         keeps. The labels are list state, not a guarantee a page is cold.
Slab / SReclaimable / SUnreclaim
         Kernel object caches. SReclaimable *could* be dropped via global
         drop_caches, which this product refuses to do (debug-level, machine
         wide). Treated as NOT actionable.
PageTables
         Kernel memory holding page tables. Grows with mapped memory; no
         userspace-safe per-scope reclaim exists.
ZRAM (mem_used_total)
         Physically used RAM by the zram device for compressed swap pages
         (mm_stat column 3). "Swap used" on a zram machine is therefore still
         physical RAM, at a compression ratio (mm_stat orig/mem_used_total).
         A reclaim that pushes anon to zram does NOT free physical memory
         unless the compressed size is smaller than the pages were -- the
         accounting below keeps them separate so no report can confuse them.
Disk swap (files/partitions)
         Real block-device swap. Cost, not benefit: reading it back is I/O
         the user feels.
PSI (some/full, cpu + memory + io)
         Pressure Stall Information: fraction of time tasks were stalled.
         "some" = at least one task stalled, "full" = every non-idle task
         stalled. avg10/60/300 are window averages, total is microseconds.
         This is the user-experience signal, not a memory amount.
Refault (pgactivate/pgdeactivate/pgrefault_*, workingset_refault_*)
         A refault is a page that was reclaimed and then faulted back in --
         direct evidence the reclaim cost the user something. Deltas over the
         reclaim window are the honesty check on any "released" claim.
cgroup memory.stat
         Per-scope anon/file/sock/slab/slog breakdown. The scoped deltas
         before/after a reclaim are the ONLY honest measure of what moved;
         whole-machine MemAvailable drifts on its own (measured +14..+260 MiB
         on this host with zero writes).
"""

from __future__ import annotations

import json
import os
import sys

PAGE_SIZE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096

# The warning the GUI must show whenever it displays more than one of the
# quantities below. Kept as data so the same string reaches JSON and docs.
SEMANTIC_WARNING = (
    "RSS, PSS, cgroup memory.current and MemAvailable measure different "
    "things and are not interchangeable or additive: RSS double-counts "
    "shared pages, PSS is per-process, memory.current is one cgroup's "
    "charge, MemAvailable is a whole-machine estimate of freeable memory."
)


# ---------------------------------------------------------------- parsers --

def parse_meminfo(text: str) -> dict:
    """Parse /proc/meminfo (values are kB). Returns only the keys this
    product reasons about; unknown lines are ignored on purpose so a future
    kernel cannot break the parser."""
    out = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        key = parts[0].rstrip(":")
        try:
            value = int(parts[1])
        except ValueError:
            continue
        if key in (
            "MemTotal", "MemFree", "MemAvailable", "Cached", "SwapCached",
            "SwapTotal", "SwapFree", "Shmem", "Slab", "SReclaimable",
            "SUnreclaim", "PageTables", "AnonPages", "Mapped",
            "Active", "Inactive", "Active_anon", "Inactive_anon",
            "Active_file", "Inactive_file", "Unevictable",
        ):
            # meminfo is reported in kB on every Linux with these fields.
            out[key] = value * 1024
    return out


def parse_vmstat(text: str) -> dict:
    """Parse /proc/vmstat. Page-count fields are converted to bytes with the
    running kernel's page size; totals keep their native count under key
    `<name>_pages` so a delta computed in pages can be compared exactly."""
    out = {}
    wanted = (
        "pgactivate", "pgdeactivate",
        "pgrefault_dma", "pgrefault_normal", "pgrefault_movable",
        "workingset_refault_anon", "workingset_refault_file",
        "workingset_activate_anon", "workingset_activate_file",
        "workingset_restore_anon", "workingset_restore_file",
        "pswpin", "pswpout",
    )
    for line in text.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        key, raw = parts
        try:
            value = int(raw)
        except ValueError:
            continue
        if key in wanted:
            out[key + "_pages"] = value
            out[key] = value * PAGE_SIZE
    return out


def parse_pressure(text: str) -> dict:
    """Parse one /proc/pressure/<resource> file (cgroup v2 PSI format).
    Returns {"some": {...}, "full": {...}} with avg10/60/300 in percent
    (floats) and total in microseconds. 'full' may be absent on some
    resources; a missing line is absence, not zero."""
    out = {}
    for line in text.splitlines():
        parts = line.split()
        if not parts:
            continue
        kind = parts[0]
        entry = {}
        for field in parts[1:]:
            if "=" not in field:
                continue
            name, raw = field.split("=", 1)
            try:
                entry[name] = float(raw)
            except ValueError:
                continue
        out[kind] = entry
    return out


def parse_mmstat(text: str) -> dict:
    """Parse /sys/block/zram0/mm_stat (bytes unless noted).

    Columns: orig_data_size, compr_data_size, mem_used_total, mem_limit,
    max_used_total, same_pages (count), pages_stored (count), huge_pages
    (count), huge_pages_failed (count; kernel dependent, may be absent).

    mem_used_total is the physical RAM the device holds right now.
    compr_ratio = orig_data_size / mem_used_total when the denominator is
    non-zero; it answers "how much RAM does this swapped page cost", never
    "how much memory did we free".
    """
    parts = text.split()
    names = [
        "orig_data_size", "compr_data_size", "mem_used_total", "mem_limit",
        "max_used_total", "same_pages", "pages_stored", "huge_pages",
        "huge_pages_failed",
    ]
    out = {}
    for name, raw in zip(names, parts):
        try:
            out[name] = int(raw)
        except (ValueError, TypeError):
            continue
    used = out.get("mem_used_total", 0)
    orig = out.get("orig_data_size", 0)
    out["compr_ratio"] = round(orig / used, 3) if used > 0 else None
    return out


def parse_swaps(text: str) -> list:
    """Parse /proc/swaps: per-device swap usage. Rows: path, type, size kB,
    used kB, priority. On a zram machine the zram0 row is compressed RAM
    (see mm_stat for the physical cost), file/partition rows are block I/O
    backed. The two are reported separately and never summed."""
    rows = []
    lines = text.strip().splitlines()
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < 5:
            continue
        try:
            rows.append({
                "path": parts[0],
                "type": parts[1],
                "size_bytes": int(parts[2]) * 1024,
                "used_bytes": int(parts[3]) * 1024,
                "priority": int(parts[4]),
            })
        except ValueError:
            continue
    return rows


def parse_cgroup_memorystat(text: str) -> dict:
    """Parse a cgroup v2 memory.stat. All values in bytes. Lines this module
    reasons about are kept; unknown lines ignored (kernel adds keys over
    time)."""
    wanted = (
        "anon", "file", "kernel", "kernel_stack", "pagetables", "percpu",
        "sock", "slab", "slab_reclaimable", "slab_unreclaimable",
        "shmem", "file_mapped", "file_dirty", "file_writeback",
        "anon_thp", "file_thp", "inactive_anon", "active_anon",
        "inactive_file", "active_file", "unevictable",
        # Working-set and scan counters. Kept under their native names but
        # these are PAGE counts, not bytes (the anon/file lines above are
        # bytes); consumers name them *_pages when building rows.
        "workingset_refault_anon", "workingset_refault_file",
        "workingset_activate_anon", "workingset_activate_file",
        "workingset_restore_anon", "workingset_restore_file",
        "pgactivate", "pgdeactivate", "pgscan", "pgsteal",
        "pgfault", "pgmajfault", "pswpin", "pswpout",
        "zswap", "zswapped", "zswpin", "zswpout",
    )
    out = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        key = parts[0]
        if key not in wanted:
            continue
        try:
            out[key] = int(parts[1])
        except ValueError:
            continue
    return out


def parse_cgroup_simple(text: str) -> int:
    """Parse a single-integer cgroup file (memory.current, memory.events
    values used here come from their own parser)."""
    raw = text.strip().split()[0] if text.strip() else ""
    try:
        return int(raw)
    except ValueError:
        return -1


def parse_cgroup_memory_events(text: str) -> dict:
    """Parse cgroup v2 memory.events (counters: oom, oom_kill, high, ...).
    Counts are per-cgroup since boot of that cgroup; deltas over a window
    are what matters."""
    out = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        try:
            out[parts[0]] = int(parts[1])
        except ValueError:
            continue
    return out


# --------------------------------------------------------------- snapshot --

def _read(path):
    try:
        with open(path, "r") as handle:
            return handle.read()
    except OSError as exc:
        return None


def snapshot(cgroup_path: str | None = None,
             zram_path: str = "/sys/block/zram0") -> dict:
    """Read the live system, read-only. cgroup_path is ONE cgroup directory
    (typically the app scope being diagnosed); missing/unreadable files are
    recorded as null with a note, never defaulted to zero -- zero is a
    measurement, missing is not."""
    snap = {
        "schema": "d2.composition.v1",
        "page_size": PAGE_SIZE,
        "semantic_warning": SEMANTIC_WARNING,
        "warnings": [],
    }
    proc = "/proc"
    meminfo = _read(os.path.join(proc, "meminfo"))
    if meminfo is None:
        snap["warnings"].append("meminfo unreadable")
        snap["meminfo"] = None
    else:
        snap["meminfo"] = parse_meminfo(meminfo)
    vmstat = _read(os.path.join(proc, "vmstat"))
    snap["vmstat"] = parse_vmstat(vmstat) if vmstat is not None else None
    if vmstat is None:
        snap["warnings"].append("vmstat unreadable")
    for resource in ("memory", "cpu", "io"):
        text = _read(os.path.join(proc, "pressure", resource))
        key = "psi_" + resource
        snap[key] = parse_pressure(text) if text is not None else None
        if text is None:
            snap["warnings"].append("psi " + resource + " unreadable")
    swaps = _read(os.path.join(proc, "swaps"))
    snap["swap_devices"] = parse_swaps(swaps) if swaps is not None else None
    if swaps is None:
        snap["warnings"].append("/proc/swaps unreadable")
    mmstat = _read(os.path.join(zram_path, "mm_stat"))
    if mmstat is not None:
        snap["zram"] = parse_mmstat(mmstat)
        snap["zram"]["device"] = zram_path
    else:
        snap["zram"] = None
        snap["warnings"].append("zram mm_stat unreadable or absent")
    if cgroup_path is not None:
        cgroup = {}
        current = _read(os.path.join(cgroup_path, "memory.current"))
        cgroup["memory_current"] = (
            parse_cgroup_simple(current) if current is not None else None)
        stat = _read(os.path.join(cgroup_path, "memory.stat"))
        cgroup["memory_stat"] = (
            parse_cgroup_memorystat(stat) if stat is not None else None)
        events = _read(os.path.join(cgroup_path, "memory.events"))
        cgroup["memory_events"] = (
            parse_cgroup_memory_events(events) if events is not None else None)
        pressure = _read(os.path.join(cgroup_path, "memory.pressure"))
        cgroup["memory_pressure"] = (
            parse_pressure(pressure) if pressure is not None else None)
        snap["cgroup"] = cgroup
        snap["cgroup_path"] = cgroup_path
    return snap


# -------------------------------------------------- reclaimability model --

# Scales used by the diagnosis. "not_reclaimable" is a hard answer, not a
# probability: the shipped reclaim primitive is a cgroup v2 memory.reclaim
# write with swappiness=0 against one app scope, and nothing else.
SCALE_SAFE = "safe_file_first"      # file-first scoped reclaim targets this
SCALE_PARTIAL = "partial_risk"      # may move, with user-visible cost risk
SCALE_NOT = "not_reclaimable"       # no safe userspace primitive touches this
SCALE_COST = "cost_not_benefit"     # moving it = swap I/O, not a release


def diagnose_reclaimability(snap: dict) -> dict:
    """Classify the components of a snapshot against the ONE primitive this
    product has. Output is data for the GUI: every component carries its size,
    a reclaimability scale and the reason, so 'why not' is always shown."""
    components = []
    meminfo = snap.get("meminfo") or {}
    stat = ((snap.get("cgroup") or {}).get("memory_stat")) or {}

    if stat.get("inactive_file") is not None:
        components.append({
            "component": "cgroup_inactive_file",
            "bytes": stat["inactive_file"],
            "scale": SCALE_SAFE,
            "reason": "inactive page cache of this scope; the prime target "
                      "of a swappiness=0 file-first memory.reclaim. List "
                      "membership is an estimate of coldness, not a promise.",
        })
    if stat.get("active_file") is not None:
        components.append({
            "component": "cgroup_active_file",
            "bytes": stat["active_file"],
            "scale": SCALE_PARTIAL,
            "reason": "page cache this scope is likely reusing; reclaiming "
                      "it risks refaults of the app's working set.",
        })
    if stat.get("anon") is not None:
        components.append({
            "component": "cgroup_anon",
            "bytes": stat["anon"],
            "scale": SCALE_COST,
            "reason": "anonymous memory is untouched by swappiness=0 "
                      "file-first reclaim by design; it can only leave RAM "
                      "via swap-out (zram compresses it, disk swap costs "
                      "I/O). Never reported as freed.",
        })
    if stat.get("sock") is not None:
        components.append({
            "component": "cgroup_sock",
            "bytes": stat["sock"],
            "scale": SCALE_NOT,
            "reason": "socket buffers; no safe userspace per-scope primitive.",
        })
    if stat.get("slab") is not None:
        components.append({
            "component": "cgroup_slab",
            "bytes": stat["slab"],
            "scale": SCALE_NOT,
            "reason": "kernel slab charged to the scope; only a global "
                      "drop_caches would drop SReclaimable, which this "
                      "product refuses (debug-level, machine-wide).",
        })
    if stat.get("pagetables") is not None:
        components.append({
            "component": "cgroup_pagetables",
            "bytes": stat["pagetables"],
            "scale": SCALE_NOT,
            "reason": "page tables are kernel memory; no per-scope "
                      "userspace reclaim exists.",
        })
    if stat.get("kernel") is not None:
        components.append({
            "component": "cgroup_kernel",
            "bytes": stat["kernel"],
            "scale": SCALE_NOT,
            "reason": "general kernel memory of the scope; not reclaimable "
                      "from userspace.",
        })

    sreclaimable = meminfo.get("SReclaimable")
    if sreclaimable is not None:
        components.append({
            "component": "system_sreclaimable",
            "bytes": sreclaimable,
            "scale": SCALE_NOT,
            "reason": "counted in MemAvailable by the kernel itself; "
                      "dropping it needs global drop_caches, which is out of "
                      "product scope. Not an actionable target.",
        })
    if meminfo.get("MemAvailable") is not None:
        components.append({
            "component": "system_mem_available",
            "bytes": meminfo["MemAvailable"],
            "scale": SCALE_NOT,
            "reason": "an estimate, not a pile of pages; shown for context "
                      "only and never as a release count.",
        })
    zram = snap.get("zram") or {}
    if zram.get("mem_used_total") is not None:
        components.append({
            "component": "zram_physical",
            "bytes": zram["mem_used_total"],
            "scale": SCALE_COST,
            "reason": "physical RAM currently spent holding compressed swap "
                      "(ratio %.2f). Pushing more anon here changes the "
                      "shape of memory use; it is a cost accounting, not a "
                      "release." % (zram.get("compr_ratio") or 0.0),
        })
    disk_swap = sum(
        row["used_bytes"] for row in (snap.get("swap_devices") or [])
        if row.get("type") in ("file", "partition"))
    if disk_swap:
        components.append({
            "component": "disk_swap_used",
            "bytes": disk_swap,
            "scale": SCALE_COST,
            "reason": "pages on block-device swap; reading them back costs "
                      "user-visible I/O. A size, never a benefit.",
        })

    return {
        "schema": "d2.diagnosis.v1",
        "components": components,
        "semantic_warning": SEMANTIC_WARNING,
        "primitive": "cgroup-v2 memory.reclaim <bytes> swappiness=0 "
                     "against one exact app scope (nothing else)",
        "safely_reclaimable_bytes": sum(
            c["bytes"] for c in components if c["scale"] == SCALE_SAFE),
        "not_reclaimable_bytes": sum(
            c["bytes"] for c in components if c["scale"] == SCALE_NOT),
    }


def main(argv):
    """CLI: print a JSON snapshot (and optional diagnosis) for this machine."""
    cgroup = argv[1] if len(argv) > 1 else None
    snap = snapshot(cgroup)
    snap["diagnosis"] = diagnose_reclaimability(snap)
    json.dump(snap, sys.stdout, indent=1)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
