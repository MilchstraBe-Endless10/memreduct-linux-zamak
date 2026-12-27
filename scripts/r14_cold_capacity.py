#!/usr/bin/env python3
"""R14 read-only cold anonymous capacity probe.

Compiles the production `native/cold_anon.c` module with a tiny JSON harness,
samples the target cgroup's memory.stat/PSI over N windows, and aggregates the
windows into the conservative capacity model in `mr_cold_anon_capacity`.
It also reads the target cgroup's memory.swap.current, the zram physical
ratio (orig_data_size / mem_used_total) and compression ratio, and a legal
per-process RssAnon sum for cross-checking (never added to cgroup anon).

This script only reads /proc, /sys and the caller's cgroup files.  It never
writes a cgroup file, never changes swap/ZRAM, never starts a fixture and
never touches another user's processes.  Missing telemetry fails closed.
"""
import argparse
import glob
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
NATIVE = ROOT / "native"
MIB = 1024 * 1024
GIB = 1024 * MIB

HARNESS = r'''
#define _POSIX_C_SOURCE 200809L
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cold_anon.h"

static void print_evidence(const struct mr_cold_anon_evidence *e, int rc) {
    printf("{\"rc\":%d,\"valid\":%d,\"window_ms\":%lld,\"anon\":%lld,"
           "\"inactive\":%lld,\"active\":%lld,\"swapcached\":%lld,"
           "\"refault_per_s\":%lld,\"activate_per_s\":%lld,"
           "\"psi\":%lld,\"inactive_fraction\":%d,\"confidence\":%d,"
           "\"confidence_name\":\"%s\",\"reason\":%d,\"reason_name\":\"%s\","
           "\"estimated_cold\":%lld,\"candidate_allowed\":%d}",
           rc, e->valid, (long long)e->window_ms,
           (long long)e->anon_bytes, (long long)e->inactive_anon_bytes,
           (long long)e->active_anon_bytes, (long long)e->swapcached_bytes,
           (long long)e->refault_anon_pages_per_s,
           (long long)e->activate_anon_pages_per_s,
           (long long)e->psi_some_avg10_centi,
           e->inactive_fraction_percent, (int)e->confidence,
           mr_cold_confidence_name(e->confidence), (int)e->reason,
           mr_cold_reason_name(e->reason),
           (long long)e->estimated_cold_bytes, e->candidate_allowed);
}

static void print_capacity(const struct mr_cold_anon_capacity *c, int rc) {
    printf("{\"rc\":%d,\"valid\":%d,\"windows\":%zu,"
           "\"sufficient_windows\":%zu,\"all_windows_sufficient\":%d,"
           "\"candidate_allowed\":%d,\"confidence\":%d,"
           "\"confidence_name\":\"%s\",\"reason\":%d,\"reason_name\":\"%s\","
           "\"resident_anon\":%lld,\"active_anon_max\":%lld,"
           "\"inactive_latest\":%lld,\"inactive_min\":%lld,"
           "\"inactive_max\":%lld,\"swapcached\":%lld,"
           "\"cold_candidate\":%lld,\"cold_candidate_low\":%lld,"
           "\"cold_candidate_high\":%lld,\"unclassified_anon\":%lld,"
           "\"accounting_residual\":%lld,\"compression_cost\":%lld,"
           "\"cold_candidate_net\":%lld,\"theoretical_gross_ceiling\":%lld,"
           "\"theoretical_net_ceiling\":%lld,\"zram_ratio_orig_to_used\":%.4f,"
           "\"inactive_fraction_min\":%d,\"inactive_fraction_max\":%d,"
           "\"refault_max\":%lld,\"activate_max\":%lld,\"psi_max\":%lld,"
           "\"note\":\"%s\"}\n",
           rc, c->valid, c->windows, c->sufficient_windows,
           c->all_windows_sufficient, c->candidate_allowed,
           (int)c->confidence, mr_cold_confidence_name(c->confidence),
           (int)c->reason, mr_cold_reason_name(c->reason),
           (long long)c->resident_anon_bytes,
           (long long)c->active_anon_max_bytes,
           (long long)c->inactive_anon_latest_bytes,
           (long long)c->inactive_anon_min_bytes,
           (long long)c->inactive_anon_max_bytes,
           (long long)c->swapcached_bytes,
           (long long)c->cold_candidate_bytes,
           (long long)c->cold_candidate_low_bytes,
           (long long)c->cold_candidate_high_bytes,
           (long long)c->unclassified_anon_bytes,
           (long long)c->accounting_residual_bytes,
           (long long)c->compression_cost_bytes,
           (long long)c->cold_candidate_net_bytes,
           (long long)c->theoretical_gross_ceiling_bytes,
           (long long)c->theoretical_net_ceiling_bytes,
           c->zram_ratio_orig_to_used,
           c->inactive_fraction_min_percent,
           c->inactive_fraction_max_percent,
           (long long)c->refault_pages_per_s_max,
           (long long)c->activate_pages_per_s_max,
           (long long)c->psi_some_avg10_centi_max,
           c->note);
}

int main(int argc, char **argv) {
    if (argc < 7) return 2;
    const char *cg = argv[1];
    const char *psi = argv[2];
    uint32_t window_ms = (uint32_t)strtoul(argv[3], NULL, 10);
    size_t n = (size_t)strtoul(argv[4], NULL, 10);
    double ratio = strtod(argv[5], NULL);
    const char *mode = argv[6];
    if (n == 0 || n > 32) return 2;
    struct mr_cold_anon_evidence ev[32];
    memset(ev, 0, sizeof ev);
    int rcs[32];
    for (size_t i = 0; i < n; i++) {
        rcs[i] = mr_cold_anon_sample(cg, psi, window_ms, NULL, &ev[i]);
    }
    struct mr_cold_anon_capacity cap;
    int crc = mr_cold_anon_capacity_evaluate(ev, n, NULL, ratio, &cap);
    if (!strcmp(mode, "capacity")) {
        printf("{\"windows\":[");
        for (size_t i = 0; i < n; i++) {
            if (i) printf(",");
            print_evidence(&ev[i], rcs[i]);
        }
        printf("],\"capacity\":");
        print_capacity(&cap, crc);
        printf("}\n");
        return 0;
    }
    return 9;
}
'''


def read_text(path):
    try:
        return pathlib.Path(path).read_text(encoding="ascii")
    except OSError:
        return None


def read_u64(path):
    text = read_text(path)
    if text is None:
        return None
    try:
        return int(text.strip())
    except ValueError:
        return None


def read_meminfo():
    out = {}
    text = read_text("/proc/meminfo")
    if text is None:
        return out
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].endswith(":"):
            try:
                out[parts[0][:-1]] = int(parts[1]) * 1024
            except ValueError:
                pass
    return out


def read_swaps():
    out = []
    text = read_text("/proc/swaps")
    if text is None:
        return out
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 5:
            try:
                out.append({"name": parts[0], "type": parts[1],
                            "size_bytes": int(parts[2]) * 1024,
                            "used_bytes": int(parts[3]) * 1024,
                            "priority": int(parts[4])})
            except ValueError:
                pass
    return out


def read_zram_metrics(path):
    text = read_text(path)
    if text is None:
        return None, None, None
    try:
        vals = [int(x) for x in text.split()]
    except ValueError:
        return None, None, None
    if len(vals) < 3:
        return None, None, None
    orig, compr, used = vals[0], vals[1], vals[2]
    ratio_used = (float(orig) / float(used)) if used > 0 else None
    ratio_compr = (float(orig) / float(compr)) if compr > 0 else None
    return ratio_used, ratio_compr, used


def read_scope_stat(cg):
    out = {}
    text = read_text(os.path.join(cg, "memory.stat"))
    if text is None:
        return out
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2:
            try:
                out[parts[0]] = int(parts[1])
            except ValueError:
                pass
    return out


def proc_rss_anon_sum(cg):
    """Sum RssAnon for same-uid processes in cg.  Shared anon pages can be
    counted more than once; this is a cross-check/upper bound, never added to
    the cgroup anon counter."""
    base = cg.rstrip("/")
    rel = base
    if rel.startswith("/sys/fs/cgroup"):
        rel = rel[len("/sys/fs/cgroup"):]
    total = 0
    count = 0
    for p in glob.glob("/proc/[0-9]*"):
        cgtext = read_text(os.path.join(p, "cgroup"))
        if cgtext is None:
            continue
        path = ""
        for line in cgtext.splitlines():
            if line.startswith("0::"):
                path = line[3:].strip()
                break
        if not path:
            continue
        if path != rel and not path.startswith(rel + "/"):
            continue
        status = read_text(os.path.join(p, "status"))
        if status is None:
            continue
        for line in status.splitlines():
            if line.startswith("RssAnon:"):
                try:
                    total += int(line.split()[1]) * 1024
                    count += 1
                except (ValueError, IndexError):
                    pass
                break
    return total, count


def build_harness(build_dir):
    csrc = os.path.join(build_dir, "r14_cold_harness.c")
    with open(csrc, "w", encoding="utf-8") as f:
        f.write(HARNESS)
    binary = os.path.join(build_dir, "r14_cold_harness")
    subprocess.run(
        ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-I", str(NATIVE),
         "-o", binary, csrc, str(NATIVE / "cold_anon.c")],
        check=True, capture_output=True, text=True)
    return binary


def default_cgroup():
    uid = os.geteuid()
    return ("/sys/fs/cgroup/user.slice/user-%d.slice/user@%d.service/"
            "app.slice" % (uid, uid))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cgroup", default=None)
    ap.add_argument("--psi", default="/proc/pressure/memory")
    ap.add_argument("--zram-mm-stat", default="/sys/block/zram0/mm_stat")
    ap.add_argument("--windows", type=int, default=3)
    ap.add_argument("--window-ms", type=int, default=1000)
    ap.add_argument("--out", default=str(
        ROOT / "docs" / "evidence" / "r14" / "cold-capacity.json"))
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--stdout", action="store_true")
    args = ap.parse_args()
    if args.windows < 1 or args.windows > 32:
        ap.error("--windows must be 1..32")
    if args.window_ms < 100:
        ap.error("--window-ms must be >= 100")
    cg = args.cgroup or default_cgroup()
    label = os.path.basename(cg.rstrip("/")) or "cgroup"
    if args.plan:
        print(json.dumps({
            "read_only": True,
            "cgroup_label": label,
            "windows": args.windows,
            "window_ms": args.window_ms,
            "psi": args.psi,
            "zram_mm_stat": args.zram_mm_stat,
            "zram_physical_ratio": "orig_data_size/mem_used_total",
            "note": "no sample taken; no cgroup file written",
        }, indent=1))
        return 0
    ratio_used, ratio_compr, zram_used = read_zram_metrics(args.zram_mm_stat)
    ratio_arg = ratio_used if ratio_used is not None else 0.0
    build_dir = tempfile.mkdtemp(prefix="r14-cold-")
    try:
        binary = build_harness(build_dir)
        r = subprocess.run(
            [binary, cg, args.psi, str(args.window_ms), str(args.windows),
             "%.6f" % ratio_arg, "capacity"],
            capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            sys.stderr.write(r.stderr[-2000:])
            return 1
        harness = json.loads(r.stdout.strip())
    finally:
        shutil.rmtree(build_dir, ignore_errors=True)
    stat = read_scope_stat(cg)
    rss_anon, rss_count = proc_rss_anon_sum(cg)
    scope_swap = read_u64(os.path.join(cg, "memory.swap.current"))
    scope_current = read_u64(os.path.join(cg, "memory.current"))
    meminfo = read_meminfo()
    result = {
        "meta": {
            "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                           time.gmtime()),
            "kernel_release": os.uname().release,
            "read_only": True,
            "source": "native/cold_anon.c",
            "cgroup_label": label,
            "windows": args.windows,
            "window_ms": args.window_ms,
            "notes": [
                "Read-only sample; no cgroup file, swap/ZRAM setting or "
                "process was changed.",
                "inactive_anon is not a per-page coldness oracle; the "
                "capacity model is conservative and fail-closed.",
                "swapcached is reported separately and never added to anon; "
                "proc RssAnon sum is a cross-check, not added to cgroup anon.",
            ],
        },
        "capacity": harness["capacity"],
        "windows": harness["windows"],
        "scope": {
            "anon_bytes": stat.get("anon"),
            "inactive_anon_bytes": stat.get("inactive_anon"),
            "active_anon_bytes": stat.get("active_anon"),
            "inactive_file_bytes": stat.get("inactive_file"),
            "active_file_bytes": stat.get("active_file"),
            "swapcached_bytes": stat.get("swapcached"),
            "workingset_refault_anon": stat.get("workingset_refault_anon"),
            "workingset_activate_anon": stat.get("workingset_activate_anon"),
            "pgscan": stat.get("pgscan"),
            "pgsteal": stat.get("pgsteal"),
            "pgmajfault": stat.get("pgmajfault"),
            "anon_thp_bytes": stat.get("anon_thp"),
            "zswap_bytes": stat.get("zswap"),
            "zswapped_bytes": stat.get("zswapped"),
            "swap_current_bytes": scope_swap,
            "current_bytes": scope_current,
        },
        "proc_rss_anon_sum_bytes": rss_anon,
        "proc_rss_anon_count": rss_count,
        "proc_rss_anon_note": (
            "sum of RssAnon across same-uid processes in the cgroup; shared "
            "anonymous pages may be counted more than once; cross-check only, "
            "never added to cgroup anon"),
        "zram_ratio_orig_to_used": ratio_used,
        "zram_ratio_orig_to_compr": ratio_compr,
        "zram_physical_used_bytes": zram_used,
        "meminfo": {k: meminfo.get(k) for k in (
            "MemTotal", "MemAvailable", "SwapTotal", "SwapFree",
            "SwapCached", "AnonPages", "Cached", "Shmem",
            "Active(anon)", "Inactive(anon)", "Active(file)",
            "Inactive(file)", "SReclaimable", "SUnreclaim")},
        "swap_devices": read_swaps(),
    }
    text = json.dumps(result, indent=1, sort_keys=False)
    if args.stdout:
        print(text)
    if args.out:
        os.makedirs(os.path.dirname(args.out), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        print("wrote", args.out, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
