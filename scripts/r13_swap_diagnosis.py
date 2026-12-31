#!/usr/bin/env python3
"""R13 read-only swap backend diagnosis.

Compiles the production `native/swap_backend.c` module with a tiny JSON
harness, takes two read-only snapshots of /proc, /sys/block/zram0 and the
caller's own cgroup separated by --window-ms, and writes the observed
backend/risk assessment to docs/evidence/r13/swap-backend-diagnosis.json.

This script never writes a swap/ZRAM setting, never calls swapon/swapoff,
never changes a priority and never touches another user's cgroup.  It only
reads files that are world-readable on the target host; when a file is
missing the module fails closed (risk=unknown) and the JSON says so.
"""
import argparse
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
#include <time.h>
#include "swap_backend.h"

static void clean(char *dst, size_t cap, const char *src) {
    size_t j = 0;
    if (!src) src = "";
    for (size_t i = 0; src[i] && j + 1 < cap; i++) {
        char c = src[i];
        if (c == '"' || c == '\\' || c == '\n' || c == '\r' || c == '\t')
            c = '_';
        dst[j++] = c;
    }
    dst[j] = '\0';
}

static void print_snapshot(const struct mr_swap_backend *b) {
    char alg[64], bdev[160], reason[200];
    clean(alg, sizeof alg, b->zram.comp_algorithm);
    clean(bdev, sizeof bdev, b->zram.backing_dev);
    clean(reason, sizeof reason, b->reason);
    printf("{\"t_ms\":%lld,\"fail_closed\":%d,\"reason\":\"%s\","
           "\"device_count\":%zu,\"devices\":[",
           (long long)b->t_ms, b->fail_closed, reason, b->device_count);
    for (size_t i = 0; i < b->device_count; i++) {
        char name[160], type[32];
        clean(name, sizeof name, b->devices[i].name);
        clean(type, sizeof type, b->devices[i].type);
        printf("%s{\"name\":\"%s\",\"type\":\"%s\",\"kind\":%d,"
               "\"kind_name\":\"%s\",\"size_bytes\":%llu,"
               "\"used_bytes\":%llu,\"priority\":%d}",
               i ? "," : "", name, type, (int)b->devices[i].kind,
               mr_swap_kind_name(b->devices[i].kind),
               (unsigned long long)b->devices[i].size_bytes,
               (unsigned long long)b->devices[i].used_bytes,
               (int)b->devices[i].priority);
    }
    printf("],\"zram_swap_size_bytes\":%llu,\"zram_swap_used_bytes\":%llu,"
           "\"disk_swap_size_bytes\":%llu,\"disk_swap_used_bytes\":%llu,"
           "\"total_swap_size_bytes\":%llu,\"total_swap_used_bytes\":%llu,"
           "\"total_swap_free_bytes\":%llu,"
           "\"mem_total_bytes\":%llu,\"mem_available_bytes\":%llu,"
           "\"swap_total_bytes\":%llu,\"swap_free_bytes\":%llu,"
           "\"swap_cached_bytes\":%llu,\"anon_pages_bytes\":%llu,"
           "\"cached_bytes\":%llu,\"shmem_bytes\":%llu,"
           "\"sreclaimable_bytes\":%llu,\"sunreclaim_bytes\":%llu,"
           "\"page_tables_bytes\":%llu,"
           "\"pswpin_pages\":%llu,\"pswpout_pages\":%llu,"
           "\"pgmajfault\":%llu,\"workingset_refault_anon\":%llu,"
           "\"workingset_refault_file\":%llu,"
           "\"workingset_activate_anon\":%llu,"
           "\"workingset_restore_anon\":%llu,"
           "\"pgsteal_anon\":%llu,\"pgscan_anon\":%llu,"
           "\"psi_some_avg10_centi\":%lld,\"psi_some_avg60_centi\":%lld,"
           "\"psi_some_avg300_centi\":%lld,\"psi_full_avg10_centi\":%lld,"
           "\"zram\":{\"present\":%d,\"readable\":%d,\"initstate\":%d,"
           "\"compressed_writeback\":%d,\"mem_limit_readable\":%d,"
           "\"disksize_bytes\":%llu,\"orig_bytes\":%llu,"
           "\"compr_bytes\":%llu,\"used_bytes\":%llu,"
           "\"limit_bytes\":%llu,\"max_used_bytes\":%llu,"
           "\"same_pages\":%llu,\"pages_compacted\":%llu,"
           "\"huge_pages\":%llu,\"huge_pages_since\":%llu,"
           "\"failed_reads\":%llu,\"failed_writes\":%llu,"
           "\"invalid_io\":%llu,\"notify_free\":%llu,"
           "\"bd_count\":%llu,\"bd_reads\":%llu,\"bd_writes\":%llu,"
           "\"rotational\":%d,\"discard_max_bytes\":%llu,"
           "\"comp_algorithm\":\"%s\",\"backing_dev\":\"%s\"},"
           "\"zram_logical_free_bytes\":%llu,"
           "\"zram_physical_used_bytes\":%llu,"
           "\"zram_physical_headroom_bytes\":%llu,"
           "\"zram_limit_unlimited\":%d,"
           "\"zram_ratio_orig_to_compr\":%.4f,"
           "\"zram_ratio_orig_to_used\":%.4f,"
           "\"disk_swap_free_bytes\":%llu,"
           "\"cgroup_readable\":%d,\"cg_swap_current_bytes\":%llu,"
           "\"cg_swap_max_bytes\":%llu,\"cg_swap_max_unlimited\":%d,"
           "\"cg_swap_events_high\":%llu,\"cg_swap_events_max\":%llu,"
           "\"cg_swap_events_fail\":%llu,\"cg_anon_bytes\":%llu,"
           "\"cg_inactive_anon_bytes\":%llu,\"cg_active_anon_bytes\":%llu,"
           "\"cg_swapcached_bytes\":%llu,"
           "\"cg_workingset_refault_anon\":%llu,"
           "\"cg_workingset_activate_anon\":%llu,"
           "\"cg_workingset_restore_anon\":%llu,"
           "\"cg_pgscan\":%llu,\"cg_pgsteal\":%llu}",
           (unsigned long long)b->zram_swap_size_bytes,
           (unsigned long long)b->zram_swap_used_bytes,
           (unsigned long long)b->disk_swap_size_bytes,
           (unsigned long long)b->disk_swap_used_bytes,
           (unsigned long long)b->total_swap_size_bytes,
           (unsigned long long)b->total_swap_used_bytes,
           (unsigned long long)b->total_swap_free_bytes,
           (unsigned long long)b->mem_total_bytes,
           (unsigned long long)b->mem_available_bytes,
           (unsigned long long)b->swap_total_bytes,
           (unsigned long long)b->swap_free_bytes,
           (unsigned long long)b->swap_cached_bytes,
           (unsigned long long)b->anon_pages_bytes,
           (unsigned long long)b->cached_bytes,
           (unsigned long long)b->shmem_bytes,
           (unsigned long long)b->sreclaimable_bytes,
           (unsigned long long)b->sunreclaim_bytes,
           (unsigned long long)b->page_tables_bytes,
           (unsigned long long)b->pswpin_pages,
           (unsigned long long)b->pswpout_pages,
           (unsigned long long)b->pgmajfault,
           (unsigned long long)b->workingset_refault_anon,
           (unsigned long long)b->workingset_refault_file,
           (unsigned long long)b->workingset_activate_anon,
           (unsigned long long)b->workingset_restore_anon,
           (unsigned long long)b->pgsteal_anon,
           (unsigned long long)b->pgscan_anon,
           (long long)b->psi_some_avg10_centi,
           (long long)b->psi_some_avg60_centi,
           (long long)b->psi_some_avg300_centi,
           (long long)b->psi_full_avg10_centi,
           b->zram.present, b->zram.readable, b->zram.initstate,
           b->zram.compressed_writeback, b->zram.mem_limit_readable,
           (unsigned long long)b->zram.disksize_bytes,
           (unsigned long long)b->zram.orig_bytes,
           (unsigned long long)b->zram.compr_bytes,
           (unsigned long long)b->zram.used_bytes,
           (unsigned long long)b->zram.limit_bytes,
           (unsigned long long)b->zram.max_used_bytes,
           (unsigned long long)b->zram.same_pages,
           (unsigned long long)b->zram.pages_compacted,
           (unsigned long long)b->zram.huge_pages,
           (unsigned long long)b->zram.huge_pages_since,
           (unsigned long long)b->zram.failed_reads,
           (unsigned long long)b->zram.failed_writes,
           (unsigned long long)b->zram.invalid_io,
           (unsigned long long)b->zram.notify_free,
           (unsigned long long)b->zram.bd_count,
           (unsigned long long)b->zram.bd_reads,
           (unsigned long long)b->zram.bd_writes,
           b->zram.rotational,
           (unsigned long long)b->zram.discard_max_bytes,
           alg, bdev,
           (unsigned long long)b->zram_logical_free_bytes,
           (unsigned long long)b->zram_physical_used_bytes,
           (unsigned long long)b->zram_physical_headroom_bytes,
           b->zram_limit_unlimited,
           b->zram_ratio_orig_to_compr, b->zram_ratio_orig_to_used,
           (unsigned long long)b->disk_swap_free_bytes,
           b->cgroup_readable,
           (unsigned long long)b->cg_swap_current_bytes,
           (unsigned long long)b->cg_swap_max_bytes,
           b->cg_swap_max_unlimited,
           (unsigned long long)b->cg_swap_events_high,
           (unsigned long long)b->cg_swap_events_max,
           (unsigned long long)b->cg_swap_events_fail,
           (unsigned long long)b->cg_anon_bytes,
           (unsigned long long)b->cg_inactive_anon_bytes,
           (unsigned long long)b->cg_active_anon_bytes,
           (unsigned long long)b->cg_swapcached_bytes,
           (unsigned long long)b->cg_workingset_refault_anon,
           (unsigned long long)b->cg_workingset_activate_anon,
           (unsigned long long)b->cg_workingset_restore_anon,
           (unsigned long long)b->cg_pgscan,
           (unsigned long long)b->cg_pgsteal);
}

static void sleep_ms(long ms) {
    if (ms <= 0) return;
    struct timespec ts;
    ts.tv_sec = ms / 1000;
    ts.tv_nsec = (ms % 1000) * 1000000L;
    while (nanosleep(&ts, &ts) != 0) {}
}

int main(int argc, char **argv) {
    if (argc < 6) return 2;
    const char *proc = argv[1];
    const char *sys = argv[2];
    const char *cg = argv[3][0] ? argv[3] : NULL;
    long window = atol(argv[4]);
    const char *mode = argv[5];
    if (!strcmp(mode, "read")) {
        struct mr_swap_backend b;
        int rc = mr_swap_backend_read(&b, proc, sys, cg);
        printf("{\"rc\":%d,\"snapshot\":", rc);
        print_snapshot(&b);
        printf("}\n");
        return 0;
    }
    if (!strcmp(mode, "diagnose")) {
        struct mr_swap_backend b, a;
        int rc0 = mr_swap_backend_read(&b, proc, sys, cg);
        sleep_ms(window);
        int rc1 = mr_swap_backend_read(&a, proc, sys, cg);
        struct mr_swap_backend_config cfg;
        mr_swap_backend_config_default(&cfg);
        struct mr_swap_backend_assessment as;
        int rc2 = mr_swap_backend_assess(&b, &a, &cfg, &as);
        char reason[200];
        clean(reason, sizeof reason, as.reason);
        printf("{\"rc\":[%d,%d,%d],\"before\":", rc0, rc1, rc2);
        print_snapshot(&b);
        printf(",\"after\":");
        print_snapshot(&a);
        printf(",\"assessment\":{\"valid\":%d,\"fail_closed\":%d,"
               "\"window_ms\":%lld,\"pswpout_delta_pages\":%lld,"
               "\"pswpin_delta_pages\":%lld,\"pswpout_pages_per_s\":%lld,"
               "\"pswpin_pages_per_s\":%lld,"
               "\"zram_orig_delta_bytes\":%lld,"
               "\"zram_compr_delta_bytes\":%lld,"
               "\"zram_used_delta_bytes\":%lld,"
               "\"zram_swap_used_delta_bytes\":%lld,"
               "\"disk_swap_used_delta_bytes\":%lld,"
               "\"mem_available_delta_bytes\":%lld,"
               "\"psi_some_avg10_centi\":%lld,"
               "\"zram_receiving\":%d,\"disk_swap_receiving\":%d,"
               "\"backend_observed\":%d,\"backend_name\":\"%s\","
               "\"risk\":%d,\"risk_name\":\"%s\",\"zram_healthy\":%d,"
               "\"zram_only_observed\":%d,"
               "\"cgroup_observed\":%d,"
               "\"cg_swap_current_delta_bytes\":%lld,"
               "\"zram_logical_free_bytes\":%lld,"
               "\"zram_physical_used_bytes\":%lld,"
               "\"zram_physical_headroom_bytes\":%lld,"
               "\"zram_limit_unlimited\":%d,"
               "\"zram_ratio_orig_to_compr\":%.4f,"
               "\"zram_ratio_orig_to_used\":%.4f,"
               "\"zram_marginal_ratio_orig_to_used\":%.4f,"
               "\"zram_marginal_ratio_orig_to_compr\":%.4f,"
               "\"reason\":\"%s\"}}\n",
               as.valid, as.fail_closed, (long long)as.window_ms,
               (long long)as.pswpout_delta_pages,
               (long long)as.pswpin_delta_pages,
               (long long)as.pswpout_pages_per_s,
               (long long)as.pswpin_pages_per_s,
               (long long)as.zram_orig_delta_bytes,
               (long long)as.zram_compr_delta_bytes,
               (long long)as.zram_used_delta_bytes,
               (long long)as.zram_swap_used_delta_bytes,
               (long long)as.disk_swap_used_delta_bytes,
               (long long)as.mem_available_delta_bytes,
               (long long)as.psi_some_avg10_centi,
               as.zram_receiving, as.disk_swap_receiving,
               (int)as.backend_observed,
               mr_swap_backend_name(as.backend_observed),
               (int)as.risk, mr_swap_risk_name(as.risk), as.zram_healthy,
               as.zram_only_observed,
               as.cgroup_observed,
               (long long)as.cg_swap_current_delta_bytes,
               (long long)as.zram_logical_free_bytes,
               (long long)as.zram_physical_used_bytes,
               (long long)as.zram_physical_headroom_bytes,
               as.zram_limit_unlimited,
               as.zram_ratio_orig_to_compr, as.zram_ratio_orig_to_used,
               as.zram_marginal_ratio_orig_to_used,
               as.zram_marginal_ratio_orig_to_compr,
               reason);
        return 0;
    }
    return 9;
}
'''


def build_harness(build_dir):
    csrc = os.path.join(build_dir, "r13_diag_harness.c")
    with open(csrc, "w", encoding="utf-8") as f:
        f.write(HARNESS)
    binary = os.path.join(build_dir, "r13_diag_harness")
    subprocess.run(
        ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-I", str(NATIVE),
         "-o", binary, csrc, str(NATIVE / "swap_backend.c")],
        check=True, capture_output=True, text=True)
    return binary


def cgroup_dir():
    uid = os.geteuid()
    return "/sys/fs/cgroup/user.slice/user-%d.slice/user@%d.service" % (
        uid, uid)


def interpret(diag):
    before = diag["before"]
    after = diag["after"]
    a = diag["assessment"]
    zram = after["zram"]
    notes = []
    zram_static = (a["zram_orig_delta_bytes"] == 0 and
                   a["zram_used_delta_bytes"] == 0 and
                   a["zram_swap_used_delta_bytes"] == 0)
    disk_growing = a["disk_swap_used_delta_bytes"] > 0
    if zram_static and disk_growing:
        notes.append(
            "During the sampling window zram0 counters stayed flat while "
            "disk swap usage grew; the observed backend for new swap-out "
            "activity is disk.")
    if (a.get("cgroup_observed") and
            a.get("cg_swap_current_delta_bytes", 0) > 0 and disk_growing):
        notes.append(
            "The target cgroup's memory.swap.current grew by %d bytes in "
            "the same window, tracking disk swap growth; this is "
            "scope-specific swap-out evidence, not only global noise." %
            a["cg_swap_current_delta_bytes"])
    elif a["zram_receiving"] and not a["disk_swap_receiving"]:
        notes.append(
            "During the sampling window zram0 counters grew and disk swap "
            "usage did not; the observed backend is zram.")
    elif a["zram_receiving"] and a["disk_swap_receiving"]:
        notes.append(
            "During the sampling window both zram0 and disk swap grew; the "
            "observed backend is mixed.")
    elif (a["pswpout_delta_pages"] > 0 and zram_static and
          a["disk_swap_used_delta_bytes"] != 0):
        notes.append(
            "Swap-out activity was observed (pswpout +%d pages) while "
            "zram0 counters stayed flat and disk swap occupancy changed by "
            "%d bytes; new swap-out did not enter zram0 in this window, "
            "but net occupancy did not grow because swap-in/free exceeded "
            "swap-out, so the module fails closed (backend unknown)." % (
                a["pswpout_delta_pages"],
                a["disk_swap_used_delta_bytes"]))
    elif not a["zram_receiving"] and not a["disk_swap_receiving"]:
        notes.append(
            "No swap-out activity was observed in the window; the backend "
            "is unknown and the module fails closed.")
    if zram.get("limit_bytes", 0) == 0:
        notes.append(
            "zram0 mem_limit is 0 (unlimited) or unreadable; physical "
            "headroom is not bounded by a configured zram limit.")
    if zram.get("backing_dev") == "none":
        notes.append("zram0 has no backing device (no writeback target).")
    if zram.get("compressed_writeback", 0) == 0:
        notes.append("zram0 compressed_writeback is disabled.")
    if zram.get("failed_reads", 0) == 0 and zram.get("failed_writes", 0) == 0:
        notes.append(
            "zram0 io_stat shows no failed reads or failed writes in this "
            "snapshot.")
    notes.append(
        "A healthy zram compression ratio does not prove new anonymous "
        "pages enter zram; the kernel's swap allocator chooses the backend.")
    notes.append(
        "Physical cost uses orig_data_size / mem_used_total; the marginal "
        "ratio of newly added pages is delta orig / delta used (and delta "
        "orig / delta compr for compression), reported as 0 when no positive "
        "delta is available.")
    notes.append(
        "The kernel per-CPU swap cluster cache was not read directly; the "
        "disk-vs-zram allocation explanation is an inference from observed "
        "deltas and kernel source (mm/swapfile.c: swap_alloc_fast uses the "
        "per-CPU percpu_swap_cluster; swap_alloc_slow rotates by "
        "swap_avail_head; SWP_SOLIDSTATE devices populate the per-CPU "
        "cluster).  It is not a proven root cause without kernel tracing or "
        "a controlled isolated-VM experiment.")
    notes.append(
        "zram_only_observed is an observation label only: ZRAM received new "
        "swap, disk swap did not grow, zram is healthy and risk is LOW.  It "
        "is not a causal guarantee that a particular scope's pages went to "
        "ZRAM; the cgroup swap-current delta is reported separately.")
    notes.append(
        "inactive_anon under MGLRU may be 0 even when pages are cold; it is "
        "not an exact cold capacity.")
    return {
        "zram_static_during_window": zram_static,
        "disk_swap_growing": disk_growing,
        "pswpout_delta_pages": a["pswpout_delta_pages"],
        "pswpin_delta_pages": a["pswpin_delta_pages"],
        "pswpout_pages_per_s": a["pswpout_pages_per_s"],
        "pswpin_pages_per_s": a["pswpin_pages_per_s"],
        "disk_swap_used_delta_bytes": a["disk_swap_used_delta_bytes"],
        "mem_available_delta_bytes": a["mem_available_delta_bytes"],
        "new_swap_observed_in_zram": bool(a["zram_receiving"]),
        "new_swap_observed_on_disk": bool(a["disk_swap_receiving"]),
        "zram_logical_free_gib": round(
            a["zram_logical_free_bytes"] / GIB, 3),
        "zram_physical_used_mib": round(
            a["zram_physical_used_bytes"] / MIB, 1),
        "zram_ratio_orig_to_compr": a["zram_ratio_orig_to_compr"],
        "zram_ratio_orig_to_used": a["zram_ratio_orig_to_used"],
        "zram_marginal_ratio_orig_to_used":
            a["zram_marginal_ratio_orig_to_used"],
        "zram_marginal_ratio_orig_to_compr":
            a["zram_marginal_ratio_orig_to_compr"],
        "zram_limit_unlimited": bool(a["zram_limit_unlimited"]),
        "zram_mem_limit_readable": bool(zram.get("mem_limit_readable")),
        "backend_observed": a["backend_name"],
        "risk": a["risk_name"],
        "zram_only_observed": bool(a["zram_only_observed"]),
        "caveats": notes,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--window-ms", type=int, default=2000)
    ap.add_argument("--samples", type=int, default=1)
    ap.add_argument("--proc-root", default="/proc")
    ap.add_argument("--sys-root", default="/sys")
    ap.add_argument("--cgroup-dir", default=None)
    ap.add_argument("--out", default=str(
        ROOT / "docs" / "evidence" / "r13" / "swap-backend-diagnosis.json"))
    ap.add_argument("--stdout", action="store_true")
    args = ap.parse_args()
    if args.window_ms < 100:
        ap.error("--window-ms must be >= 100")
    if args.samples < 1 or args.samples > 60:
        ap.error("--samples must be 1..60")
    build_dir = tempfile.mkdtemp(prefix="r13-diag-")
    series = []
    try:
        binary = build_harness(build_dir)
        cg = args.cgroup_dir if args.cgroup_dir is not None else cgroup_dir()
        for _ in range(args.samples):
            r = subprocess.run(
                [binary, args.proc_root, args.sys_root, cg,
                 str(args.window_ms), "diagnose"],
                capture_output=True, text=True, timeout=60)
            if r.returncode != 0:
                sys.stderr.write(r.stderr[-2000:])
                return 1
            diag = json.loads(r.stdout.strip())
            a = diag["assessment"]
            series.append({
                "before_t_ms": diag["before"]["t_ms"],
                "after_t_ms": diag["after"]["t_ms"],
                "window_ms": a["window_ms"],
                "pswpout_delta_pages": a["pswpout_delta_pages"],
                "pswpin_delta_pages": a["pswpin_delta_pages"],
                "pswpout_pages_per_s": a["pswpout_pages_per_s"],
                "pswpin_pages_per_s": a["pswpin_pages_per_s"],
                "zram_orig_delta_bytes": a["zram_orig_delta_bytes"],
                "zram_compr_delta_bytes": a["zram_compr_delta_bytes"],
                "zram_used_delta_bytes": a["zram_used_delta_bytes"],
                "zram_marginal_ratio_orig_to_used":
                    a["zram_marginal_ratio_orig_to_used"],
                "zram_marginal_ratio_orig_to_compr":
                    a["zram_marginal_ratio_orig_to_compr"],
                "zram_swap_used_delta_bytes":
                    a["zram_swap_used_delta_bytes"],
                "disk_swap_used_delta_bytes":
                    a["disk_swap_used_delta_bytes"],
                "cg_swap_current_delta_bytes":
                    a.get("cg_swap_current_delta_bytes", 0),
                "cgroup_observed": a.get("cgroup_observed", 0),
                "mem_available_delta_bytes":
                    a["mem_available_delta_bytes"],
                "psi_some_avg10_centi": a["psi_some_avg10_centi"],
                "backend_name": a["backend_name"],
                "risk_name": a["risk_name"],
                "reason": a["reason"],
            })
    finally:
        shutil.rmtree(build_dir, ignore_errors=True)
    result = {
        "meta": {
            "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                           time.gmtime()),
            "kernel_release": os.uname().release,
            "window_ms": args.window_ms,
            "read_only": True,
            "source": "native/swap_backend.c",
            "notes": [
                "Read-only snapshot; no swap/ZRAM setting, priority, "
                "capacity or cgroup file was changed.",
                "Device names are kernel-reported swap device names; no "
                "user name, host name or private mount prefix is recorded.",
            ],
        },
        "before": diag["before"],
        "after": diag["after"],
        "assessment": diag["assessment"],
        "series": series,
        "interpretation": interpret(diag),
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
