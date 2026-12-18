#!/usr/bin/env python3
"""R8-R8 Agent A: whole-machine memory composition diagnostics.

Read-only. Separates:
- machine totals (meminfo, zram, swap) from APPLICATION attribution;
- STOCK counters (one instant) from WINDOW deltas (two samples N seconds
  apart — what changed while we watched, not how much has accumulated);
- leaf app scopes from parent slices (parents are reported but never
  double-counted into the application total);
- attributable application memory from kernel memory that belongs to no
  application (slab, page tables, kernel stack — reported as kernel, never
  assigned to an app).

The "safely reclaimable" estimate is the sum of leaf-scope inactive_file
(the file-first reclaim source the balance engine targets) plus
SReclaimable with a conservative haircut, each labelled with what the
kernel would do anyway under pressure.
"""
import argparse
import json
import pathlib
import re
import time

APP_SLICE = "/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/app.slice"


def meminfo():
    out = {}
    for line in pathlib.Path("/proc/meminfo").read_text().splitlines():
        m = re.match(r"([\w()]+):\s+(\d+)", line)
        if m:
            out[m.group(1)] = int(m.group(2))  # kB
    return out


def zram():
    try:
        vals = [int(x) for x in
                pathlib.Path("/sys/block/zram0/mm_stat").read_text().split()]
        disksize = int(pathlib.Path("/sys/block/zram0/disksize").read_text())
        # mm_stat: orig, compr, mem_used, mem_limit, max_used, ... (KiB)
        return {"disksize_kib": disksize // 1024,
                "orig_kib": vals[0], "compr_kib": vals[1],
                "mem_used_kib": vals[2],
                "ratio": round(vals[0] / vals[1], 2) if vals[1] else None}
    except (OSError, ValueError, IndexError):
        return None


def swaps():
    rows = []
    lines = pathlib.Path("/proc/swaps").read_text().splitlines()[1:]
    for line in lines:
        parts = line.split()
        rows.append({"path": parts[0], "type": parts[1],
                     "size_kib": int(parts[2]), "used_kib": int(parts[3])})
    return rows


def read_memstat(path):
    stat = {}
    try:
        for line in (path / "memory.stat").read_text().splitlines():
            k, v = line.split()
            stat[k] = int(v)
    except OSError:
        return None
    try:
        stat["_current"] = int((path / "memory.current").read_text())
    except OSError:
        return None
    return stat


def app_scopes(uid):
    """Leaf application scopes: children of app.slice. Parents (app.slice,
    user@1000.service, user.slice) are EXCLUDED from the per-app total to
    avoid double counting; their memory.current is reported separately."""
    base = pathlib.Path(APP_SLICE.format(uid=uid))
    if not base.is_dir():
        return {}, None
    parent = read_memstat(base)
    scopes = {}
    for child in sorted(base.iterdir()):
        if child.is_dir():
            stat = read_memstat(child)
            if stat:
                scopes[child.name] = stat
    return scopes, parent


def sample(uid):
    info = meminfo()
    scopes, parent = app_scopes(uid)
    return {"t": time.time(),
            "meminfo": info, "zram": zram(), "swaps": swaps(),
            "scopes": scopes, "app_slice_parent": parent}


def compose(s):
    """Build the human-readable composition with attribution rules."""
    mi = s["meminfo"]
    leaf_anon = sum(v.get("anon", 0) for v in s["scopes"].values())
    leaf_file = sum(v.get("file", 0) for v in s["scopes"].values())
    leaf_inactive_file = sum(v.get("inactive_file", 0)
                             for v in s["scopes"].values())
    leaf_active_file = sum(v.get("active_file", 0)
                           for v in s["scopes"].values())
    leaf_current = sum(v["_current"] for v in s["scopes"].values())
    z = s["zram"] or {}
    # kernel memory that belongs to no application:
    kernel_owned = {
        "Slab": mi.get("Slab", 0),
        "SReclaimable": mi.get("SReclaimable", 0),
        "SUnreclaim": mi.get("SUnreclaim", 0),
        "PageTables": mi.get("PageTables", 0),
        "KernelStack": mi.get("KernelStack", 0),
        "Shmem": mi.get("Shmem", 0),  # tmpfs: reclaimable only by dropping
    }
    comp = {
        "machine_totals_kib": {
            "MemTotal": mi.get("MemTotal", 0),
            "MemAvailable": mi.get("MemAvailable", 0),
            "AnonPages": mi.get("AnonPages", 0),
            "Active_anon": mi.get("Active(anon)", 0),
            "Inactive_anon": mi.get("Inactive(anon)", 0),
            "Active_file": mi.get("Active(file)", 0),
            "Inactive_file": mi.get("Inactive(file)", 0),
            "Cached": mi.get("Cached", 0),
            "Shmem": mi.get("Shmem", 0),
            "Slab": mi.get("Slab", 0),
            "SReclaimable": mi.get("SReclaimable", 0),
            "SUnreclaim": mi.get("SUnreclaim", 0),
            "PageTables": mi.get("PageTables", 0),
            "KernelStack": mi.get("KernelStack", 0),
        },
        "zram": z,
        "swaps": s["swaps"],
        "app_attribution_kib": {
            "leaf_scope_count": len(s["scopes"]),
            "leaf_anon": leaf_anon,
            "leaf_file": leaf_file,
            "leaf_inactive_file": leaf_inactive_file,
            "leaf_active_file": leaf_active_file,
            "leaf_memory_current": leaf_current,
            "app_slice_parent_memory_current":
                (s["app_slice_parent"] or {}).get("_current"),
            "note": "leaf scopes only; parents never added into totals",
        },
        "kernel_owned_kib": kernel_owned,
        "safely_reclaimable_estimate_kib": {
            "leaf_inactive_file": leaf_inactive_file,
            "sreclaimable_haircut_half": mi.get("SReclaimable", 0) // 2,
            "note": ("inactive_file is file-first reclaim material the "
                     "kernel would evict on its own under pressure; "
                     "SReclaimable haircut is conservative — half"),
        },
        "top_scopes": sorted(
            ((name, v.get("anon", 0), v.get("file", 0),
              v.get("inactive_file", 0), v["_current"])
             for name, v in s["scopes"].items()),
            key=lambda t: t[4], reverse=True)[:8],
    }
    return comp


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--uid", type=int, default=os.geteuid() if hasattr(os, "geteuid") else 1000)
    ap.add_argument("--window", type=int, default=10,
                    help="seconds between the two samples (delta window)")
    ap.add_argument("--json", default=None)
    args = ap.parse_args()

    s1 = sample(args.uid)
    time.sleep(args.window)
    s2 = sample(args.uid)

    c1, c2 = compose(s1), compose(s2)
    delta = {"window_seconds": args.window}
    keys = [("machine_totals_kib", k) for k in c1["machine_totals_kib"]] + \
           [("app_attribution_kib", k) for k in c1["app_attribution_kib"]]
    for section, key in keys:
        a, b = c1[section].get(key, 0), c2[section].get(key, 0)
        if isinstance(a, str) or isinstance(b, str):
            continue  # note strings are not numeric
        d = b - a
        if d or section == "app_attribution_kib":
            delta[f"{section}.{key}"] = d
    # per-scope window deltas (stock vs delta separation)
    scope_delta = {}
    for name in s1["scopes"]:
        if name in s2["scopes"]:
            a, b = s1["scopes"][name], s2["scopes"][name]
            scope_delta[name] = {k: b.get(k, 0) - a.get(k, 0)
                                 for k in ("anon", "file", "inactive_file",
                                           "_current")}
    delta["per_scope"] = scope_delta

    report = {"stock": c1, "window_delta": delta}
    text = json.dumps(report, indent=1, ensure_ascii=False)
    print(text)
    if args.json:
        pathlib.Path(args.json).write_text(text)


if __name__ == "__main__":
    import os
    main()
