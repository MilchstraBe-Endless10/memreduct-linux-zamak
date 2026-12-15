#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""R7 four-arm real-effect experiment framework (Agent C, R7 task book).

Experiments
-----------
a  no-op control: same conditions, NO reclaim anywhere; the whole timeline
   (MemAvailable / file / inactive_file / anon / refault / PSI / ZRAM /
   swap) is observed, and consecutive no-op windows give the NOISE FLOOR
   every later claim of "improvement beyond noise" is judged against.
b  current production strategy: file-first + memory.reclaim, FIXED batch
   (batch_start == batch_min = 32 MiB) with the shipped guards (global/local
   PSI, refault, min-yield) -- driven through tests/d2_strategy_runner.c
   with its argv contract unchanged.
c  new dynamic strategy: batch sizes adapted by ACCEPTANCE RATE (first
   batch is a probe; accepted/requested >= 80% -> next batch x2, 40-80% ->
   hold, < 40% -> halve; guards identical to b). This is the CLI equivalent
   of Agent B's planner and is labelled as an EQUIVALENCE ASSUMPTION in
   every report until the planner lands and the coordinator re-runs.
d  high-pressure conditions: the D2B controlled loadgen levels
   low/medium/high (self-capped via memory.max, nice 19), measuring
   strategy effectiveness, stop correctness, refault, ZRAM cost and the
   impact on a bystander probe that is NOT reclaimed.

Unified metric calibre (all recorded, missing = None never 0):
  requested / accepted / target_delta / peak / settled_30s / settled_60s /
  refault_delta / zram_delta / swap_io / psi_delta / latency.
peak and settled are strictly separate numbers; `requested` is never called
`released`; an instantaneous MemAvailable rise is never called net physical
release (scripts/mem_composition.py SEMANTIC_WARNING travels with the data).

Methodology (interleaved paired rounds, self-relative metrics, PSI strata,
rejection rules R1-R5) is imported verbatim from
scripts/d2_interleaved_experiment.py -- this script never modifies it.
Parsers for /proc, /sys and cgroup text come from Agent A's
scripts/memory_diagnostics.py (pure text->value functions).

Safety (identical boundary to the D2/D2B experiments): every cgroup is
created by this script under the user's own delegated subtree
(user@<uid>.service/app.slice/d7-smoke-*/), populated only with processes
this script spawned, and removed on exit. memory.reclaim is written only to
those self-built leaf cgroups. No root, no sudo, no drop_caches, no swapoff,
no real desktop application cgroup touched, no global state change. The
pressure source is capped (memory.max) and runs at nice 19.

Usage:
  r7_experiment.py --exp a|b|c|d --pairs N --out DIR [--levels low,medium,high]
                   [--budget-mib 256] [--ramp-s 10] [--settle-s 30]
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import statistics
import subprocess
import sys
import threading
import time

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(SCRIPTS)
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import mem_composition as mc  # noqa: E402  (Agent C: metric calibres)
import memory_diagnostics as md  # noqa: E402  (Agent A: parsers)


def _load_d2il():
    spec = importlib.util.spec_from_file_location(
        "d2il_r7", os.path.join(SCRIPTS, "d2_interleaved_experiment.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


d2il = _load_d2il()  # methodology owner: pure analysis + runner plumbing

MIB = 1024 * 1024
CG_PREFIX = "d7-smoke-"          # cgroup discipline per d2b_local_psi_smoke.py
ARM_CONTROL = "control"          # no-op arm (experiment A is this arm alone)
ARM_B = "b_fixed"                # fixed batch + shipped guards
ARM_C = "c_dyn"                  # acceptance-rate dynamic batches (+ guards)

EXPERIMENT_ARMS = {
    "a": [ARM_CONTROL],
    "b": [ARM_CONTROL, ARM_B],
    "c": [ARM_CONTROL, ARM_C],
    "d": [ARM_CONTROL, ARM_B, ARM_C],
}

# Unified calibre fields (task book section 2). Every per-arm round record
# carries ALL of them; a measurement that was not taken is None, never 0.
METRIC_FIELDS = (
    "requested", "accepted", "target_delta", "peak",
    "settled_30s", "settled_60s", "refault_delta", "zram_delta",
    "swap_io", "psi_delta", "latency",
)

# Shipped guard values, identical to d2il.STRATEGY_B so results are
# comparable across D2/D2B/R7.
GUARDS = {
    "psi_stop_centi": 1000,        # global memory PSI some avg10 >= 10.00%
    "psi_rise_centi": 300,         # in-run local PSI rise >= 3.00%
    "refault_pages": (32 * MIB) // 4096,
    "min_yield_centi": 2000,       # accepted/requested floor 20%
}
STRATEGY_B_FIXED = {             # fixed 32 MiB batch + guards above
    "batch_bytes": 32 * MIB,
    "max_batches": 512,          # total budget is the real cap
}
STRATEGY_C_DYN = {               # acceptance-rate adaptation
    "probe_bytes": 8 * MIB,      # first batch: probe
    "batch_min_bytes": 1 * MIB,
    "batch_max_bytes": 32 * MIB,
    "max_batches": 64,
    "grow_ratio": 0.8,           # accepted/requested >= 0.80 -> x2
    "hold_ratio": 0.4,           # 0.40..0.80 -> hold; < 0.40 -> halve
    "zero_accept_streak_stop": 2,
}

# Guard stop names (native/balance_reclaim.c closed vocabulary) that mean
# "the guard refused further work": DATA, and they end the C batch loop too
# (guards identical to B). stop=none means the batch finished its budget.
GUARD_STOPS = ("stall_rising", "refault", "low_yield",
               "global_psi_absolute", "local_psi_unavailable")


def log(msg):
    print("[r7 %s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


# ---------------------------------------------------------------------------
# Pure analysis functions (unit-tested against fixtures in
# tests/test_r7_experiment.py; no system access).
# ---------------------------------------------------------------------------

def median_mad(values):
    """Median and MAD (median absolute deviation, raw not scaled). None
    fields when empty; single value -> mad 0."""
    if not values:
        return {"n": 0, "median": None, "mad": None}
    med = statistics.median(values)
    mad = statistics.median([abs(v - med) for v in values])
    return {"n": len(values), "median": med, "mad": mad}


def percentile(values, p):
    """Linear-interpolated percentile (p in 0..100); None when empty."""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (p / 100.0) * (len(ordered) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    frac = pos - lo
    return ordered[lo] * (1 - frac) + ordered[hi] * frac


def paired_stats(diffs):
    """Paired-difference summary: n / median / MAD / P50 / P95 / mean /
    95% CI (normal approximation mean +/- 1.96 * SE).

    Stated limitation: with n < 30 the normal approximation is optimistic
    and the CI is a rough guide, not an inference; it is reported beside
    median/MAD, never instead of them."""
    if not diffs:
        return {"n": 0, "median": None, "mad": None, "p50": None, "p95": None,
                "mean": None, "ci95": [None, None],
                "note": "normal-approximation CI; small n, non-robust"}
    vals = [d for d in diffs if d is not None]
    mm = median_mad(vals)
    out = {"n": mm["n"], "median": mm["median"], "mad": mm["mad"],
           "p50": percentile(vals, 50), "p95": percentile(vals, 95),
           "mean": statistics.fmean(vals) if vals else None,
           "ci95": [None, None],
           "note": "normal-approximation CI; small n, non-robust"}
    if len(vals) >= 2:
        se = statistics.stdev(vals) / (len(vals) ** 0.5)
        out["ci95"] = [out["mean"] - 1.96 * se, out["mean"] + 1.96 * se]
    return out


def effectiveness(paired_diffs, noise_diffs, min_frac=0.7, min_pairs=8):
    """Verdict: does the cleanup arm improve beyond the no-op noise floor,
    reproducibly across pairs?

    improvement = arm-minus-control paired differences (positive = the
    cleanup arm ended with MORE charge reduction than the no-op arm in the
    same round). noise = no-op-vs-no-op consecutive-window differences from
    experiment A (positive = charge fell anyway). "Beyond noise" = median
    improvement > noise median + 2 x noise MAD. "Reproducible" = that
    fraction of pairs with improvement beyond the threshold is >= min_frac.
    Returns effective True/False, or None with a reason when underpowered
    (never fabricates a verdict from too few pairs)."""
    n_eff = len([d for d in paired_diffs if d is not None])
    n_noise = len([d for d in noise_diffs if d is not None])
    if n_eff < min_pairs or n_noise < min_pairs:
        return {"effective": None, "verdict": "insufficient",
                "n_effect": n_eff, "n_noise": n_noise,
                "reason": "needs >= %d effect pairs and >= %d noise pairs"
                          % (min_pairs, min_pairs)}
    eff_mm = median_mad(paired_diffs)
    noise_mm = median_mad(noise_diffs)
    threshold = (noise_mm["median"] or 0.0) + 2.0 * (noise_mm["mad"] or 0.0)
    beyond = [d for d in paired_diffs if d is not None and d > threshold]
    frac = len(beyond) / n_eff
    effective = eff_mm["median"] > threshold and frac >= min_frac
    return {"effective": effective,
            "verdict": "effective" if effective else "not_effective",
            "n_effect": n_eff, "n_noise": n_noise,
            "median_improvement": eff_mm["median"],
            "noise_median": noise_mm["median"], "noise_mad": noise_mm["mad"],
            "beyond_noise_threshold": threshold,
            "frac_pairs_beyond_noise": frac,
            "min_frac_required": min_frac}


def next_batch_after_accept(batch, accepted, requested, batch_min, batch_max,
                            grow_ratio=0.8, hold_ratio=0.4):
    """Experiment C rule (task book): acceptance ratio of the finished batch
    decides the NEXT requested batch: >=80% x2, 40-80% hold, <40% halve,
    clamped to [batch_min, batch_max]. Pure function; ratio of a batch that
    requested nothing counts as 0 (nothing was accepted into the kernel)."""
    if batch <= 0:
        return batch_min
    ratio = (accepted / requested) if requested and requested > 0 else 0.0
    if ratio >= grow_ratio:
        nxt = batch * 2
    elif ratio >= hold_ratio:
        nxt = batch
    else:
        nxt = batch // 2
    return max(batch_min, min(batch_max, nxt))


def build_metrics_record(requested=None, accepted=None, target_delta=None,
                         peak=None, settled_30s=None, settled_60s=None,
                         refault_delta=None, zram_delta=None, swap_io=None,
                         psi_delta=None, latency=None, **extra):
    """One unified-calibre per-arm record. Guarantees every METRIC_FIELDS
    key exists; missing measurements are None (never faked to 0). Extra
    context keys are preserved under 'extra' so they cannot be mistaken for
    the calibre fields."""
    rec = {
        "requested": requested,          # bytes asked of memory.reclaim
        "accepted": accepted,            # bytes the kernel reports accepted
        "target_delta": target_delta,    # scope memory.current pre-post, + = charge reduced
        "peak": peak,                    # max instantaneous charge reduction during settle window
        "settled_30s": settled_30s,      # charge reduction still present at t+30s
        "settled_60s": settled_60s,      # same at t+60s (tail rounds only; None otherwise)
        "refault_delta": refault_delta,  # scope workingset_refault_file pages delta
        "zram_delta": zram_delta,        # {"orig_kib","compr_kib"} machine window delta
        "swap_io": swap_io,              # {"pswpin_pages","pswpout_pages"} machine window delta
        "psi_delta": psi_delta,          # {"local_some_avg10_centi","global_some_avg10_mean"}
        "latency": latency,              # in-cgroup probe {"p50_us_median","p99_us_median"}
    }
    if extra:
        rec["extra"] = extra
    return rec


def aggregate_c_batches(batch_records):
    """Fold experiment C's per-batch runner records into ONE runner-shaped
    record so the R1/R2 rejection rules can be applied unchanged. Machinery
    failures surface even if a later batch succeeded; stop_reason is the
    last guard stop seen (the reason the loop ended)."""
    if not batch_records:
        return None
    agg = {"batches": batch_records,
           "exit": 0,
           "status": batch_records[-1].get("status"),
           "stop": batch_records[-1].get("stop"),
           "requested": sum(int(r.get("requested", 0) or 0)
                            for r in batch_records),
           "accepted": sum(int(r.get("accepted", 0) or 0)
                           for r in batch_records),
           "error_code": 0, "caps": "ok",
           "n_batches": len(batch_records)}
    for rec in batch_records:
        if int(rec.get("exit", 0) or 0) != 0:
            agg["exit"] = int(rec["exit"])
        status = rec.get("status")
        if status in d2il.MACHINERY_FAIL_STATUSES:
            agg["status"] = status
        if rec.get("stop") == "error":
            agg["stop"] = "error"
        code = int(rec.get("error_code", 0) or 0)
        if code != 0 and code != 11:
            agg["error_code"] = code
        if rec.get("caps") == "unavailable":
            agg["caps"] = "unavailable"
    return agg


def runner_argv_b_fixed(runner, scope_dir, budget_bytes):
    """Current production strategy through the runner: strategy b with
    batch_start == batch_min (fixed 32 MiB batch) and the shipped guards.
    Argv contract of tests/d2_strategy_runner.c unchanged."""
    return [runner, scope_dir, "b", str(budget_bytes),
            str(STRATEGY_B_FIXED["batch_bytes"]),
            str(STRATEGY_B_FIXED["batch_bytes"]),
            str(STRATEGY_B_FIXED["max_batches"]),
            str(GUARDS["psi_stop_centi"]), str(GUARDS["psi_rise_centi"]),
            str(GUARDS["refault_pages"]), str(GUARDS["min_yield_centi"])]


def runner_argv_batch(runner, scope_dir, batch_bytes):
    """One guarded batch of exactly `batch_bytes` for experiment C's loop:
    strategy b, max_batches=1, same guard values as B."""
    return [runner, scope_dir, "b", str(batch_bytes), str(batch_bytes),
            str(batch_bytes), "1", str(GUARDS["psi_stop_centi"]),
            str(GUARDS["psi_rise_centi"]), str(GUARDS["refault_pages"]),
            str(GUARDS["min_yield_centi"])]


# ---------------------------------------------------------------------------
# Machine timeline (1 s cadence, Agent A parsers, read-only).
# ---------------------------------------------------------------------------

def read_text(path):
    try:
        with open(path) as fh:
            return fh.read()
    except OSError:
        return None


class R7Timeline:
    """1 s sampler of the machine (MemAvailable / anon / file halves /
    PSI / ZRAM / swap / vmstat) plus per-self-built-cgroup charge and local
    PSI. Every value goes through Agent A's parsers; unknown stays -1."""

    def __init__(self, cgroups, interval_s=1.0):
        self.cgroups = cgroups
        self.interval = interval_s
        self.rows = []
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def _loop(self):
        proc = "/proc"
        while not self.stop.is_set():
            row = {"t_mono_ms": time.monotonic_ns() // 1_000_000,
                   "wall_s": time.time()}
            meminfo = md.parse_meminfo(read_text(os.path.join(proc, "meminfo")))
            for key in ("MemTotal", "MemAvailable", "AnonPages", "Cached",
                        "Shmem", "Active_file", "Inactive_file"):
                row["meminfo_" + key] = meminfo.get(key)
            row["cached_file_kib"] = (
                meminfo["Cached"] - meminfo["Shmem"]
                if meminfo.get("Cached", -1) >= 0
                and meminfo.get("Shmem", -1) >= 0 else md.UNKNOWN)
            ptext = read_text(os.path.join(proc, "pressure", "memory"))
            row["psi_mem_some_avg10_centi"] = md.parse_pressure_centi(ptext, "some")
            row["psi_mem_full_avg10_centi"] = md.parse_pressure_centi(ptext, "full")
            vm = read_text(os.path.join(proc, "vmstat"))
            for key in ("pgactivate", "pswpin", "pswpout"):
                row["vmstat_" + key] = md.parse_vmstat_pages(vm, key)
            row["vmstat_workingset_refault_file"] = md.parse_vmstat_pages(
                vm, "workingset_refault_file")
            orig, compr = md.parse_mmstat(read_text("/sys/block/zram0/mm_stat"))
            row["zram_orig_kib"] = (orig // 1024) if orig >= 0 else md.UNKNOWN
            row["zram_compr_kib"] = (compr // 1024) if compr >= 0 else md.UNKNOWN
            _total, used = md.parse_swaps(read_text(os.path.join(proc, "swaps")))
            row["swap_used_kib"] = used
            for name, cg in self.cgroups.items():
                row["%s_current" % name] = md.parse_cgroup_simple(
                    read_text(os.path.join(cg, "memory.current")))
                ltext = read_text(os.path.join(cg, "memory.pressure"))
                row["%s_psi_some_avg10_centi" % name] = (
                    md.parse_pressure_centi(ltext, "some"))
            self.rows.append(row)
            self.stop.wait(self.interval)

    def start(self):
        self.thread.start()

    def finish(self):
        self.stop.set()
        self.thread.join(timeout=10)
        return self.rows


def window_machine_metrics(rows, start_ms, end_ms):
    """Machine-level covariates over one round window. zram_delta/swap_io/
    refault are deltas across the window (unknown ends propagate as None,
    never 0). memavailable fields are whole-machine estimates: their
    instantaneous rise is NEVER net physical release."""
    win = [r for r in rows if start_ms <= r["t_mono_ms"] <= end_ms]
    if not win:
        return {"n_samples": 0}
    first, last = win[0], win[-1]

    def delta(key):
        a, b = first.get(key), last.get(key)
        return (b - a) if a is not None and b is not None and a >= 0 and b >= 0 else None

    psis = [r["psi_mem_some_avg10_centi"] for r in win
            if r.get("psi_mem_some_avg10_centi") is not None
            and r["psi_mem_some_avg10_centi"] >= 0]
    return {
        "n_samples": len(win),
        "ambient_psi_mem_some_mean": (
            statistics.fmean(psis) / 100.0 if psis else None),
        "memavailable_kib_start": first.get("meminfo_MemAvailable"),
        "memavailable_kib_end": last.get("meminfo_MemAvailable"),
        "memavailable_kib_peak": max(
            (r["meminfo_MemAvailable"] for r in win
             if r.get("meminfo_MemAvailable") is not None
             and r["meminfo_MemAvailable"] >= 0), default=None),
        "zram_delta": {"orig_kib": delta("zram_orig_kib"),
                       "compr_kib": delta("zram_compr_kib")},
        "swap_io": {"pswpin_pages": delta("vmstat_pswpin"),
                    "pswpout_pages": delta("vmstat_pswpout")},
        "refault_machine_pages": delta("vmstat_workingset_refault_file"),
        "inactive_file_kib_start": first.get("meminfo_Inactive_file"),
        "inactive_file_kib_end": last.get("meminfo_Inactive_file"),
    }


# ---------------------------------------------------------------------------
# Orchestrator (touches the system only inside its own d7-smoke-* cgroups).
# ---------------------------------------------------------------------------

def app_slice_dir():
    return d2il.app_slice()


def cleanup_stale_cgroups():
    """Remove empty d7-smoke-* cgroup dirs left by earlier crashed runs.
    rmdir only succeeds on empty cgroups, so live work is untouchable and
    only our own prefix is considered (d2b discipline)."""
    removed = []
    app = app_slice_dir()
    for name in os.listdir(app):
        if not name.startswith(CG_PREFIX):
            continue
        path = os.path.join(app, name)
        for child in ("press", ARM_CONTROL, ARM_B, ARM_C, "byst"):
            try:
                os.rmdir(os.path.join(path, child))
            except OSError:
                pass
        try:
            os.rmdir(path)
            removed.append(name)
        except OSError:
            pass
    return removed


def arm_snapshot(cg):
    """Read-only pre/post sample of one self-built cgroup. -1/None propagate
    as unknown; nothing is faked to 0. Uses Agent A's parsers."""
    stat = md.parse_memory_stat(read_text(os.path.join(cg, "memory.stat")))
    current = md.parse_cgroup_simple(read_text(os.path.join(cg, "memory.current")))
    events = mc.parse_cgroup_memory_events(
        read_text(os.path.join(cg, "memory.events")))
    local_psi = md.parse_pressure_centi(
        read_text(os.path.join(cg, "memory.pressure")), "some")
    readable = current >= 0 and stat.get("file", -1) >= 0 \
        and stat.get("anon", -1) >= 0
    return {"current": current, "stat": stat, "events": events,
            "local_psi_some_avg10_centi": local_psi,
            "stats_readable": readable}


def run_b_arm(runner, cg, budget_bytes):
    """Experiment B: one fixed-batch guarded run."""
    argv = runner_argv_b_fixed(runner, cg, budget_bytes)
    proc = subprocess.run(argv, capture_output=True, text=True)
    rec = d2il.parse_runner_output(proc.stdout)
    rec.update({"exit": proc.returncode, "argv": argv,
                "stderr_tail": proc.stderr[-500:]})
    return rec


def run_c_arm(runner, cg, budget_bytes):
    """Experiment C: probe batch, then acceptance-rate adaptation. The
    shipped guards run inside every batch (identical values to B); a guard
    stop ends the whole C run. CLI equivalent of Agent B's planner --
    labelled as an equivalence assumption, never as the planner itself."""
    batch_records = []
    batch = STRATEGY_C_DYN["probe_bytes"]
    total_req = total_acc = 0
    zero_streak = 0
    loop_stop = None
    for _ in range(STRATEGY_C_DYN["max_batches"]):
        if total_req + batch > budget_bytes:
            loop_stop = "budget_exhausted"
            break
        if batch < STRATEGY_C_DYN["batch_min_bytes"]:
            loop_stop = "batch_floor"
            break
        argv = runner_argv_batch(runner, cg, batch)
        proc = subprocess.run(argv, capture_output=True, text=True)
        rec = d2il.parse_runner_output(proc.stdout)
        rec.update({"exit": proc.returncode, "argv": argv,
                    "stderr_tail": proc.stderr[-500:]})
        batch_records.append(rec)
        req = int(rec.get("requested", 0) or 0)
        acc = int(rec.get("accepted", 0) or 0)
        total_req += req
        total_acc += acc
        stop = rec.get("stop")
        status = rec.get("status")
        if status in d2il.MACHINERY_FAIL_STATUSES or rec.get("stop") == "error":
            loop_stop = "machinery_error"
            break
        if stop in GUARD_STOPS and stop != "low_yield":
            loop_stop = "guard:%s" % stop
            break
        if stop == "low_yield" or (req == 0 and acc == 0):
            zero_streak += 1
            if zero_streak >= STRATEGY_C_DYN["zero_accept_streak_stop"]:
                loop_stop = "guard:low_yield"
                break
        else:
            zero_streak = 0
        if total_req >= budget_bytes:
            loop_stop = "budget_exhausted"
            break
        batch = next_batch_after_accept(
            batch, acc, req, STRATEGY_C_DYN["batch_min_bytes"],
            STRATEGY_C_DYN["batch_max_bytes"], STRATEGY_C_DYN["grow_ratio"],
            STRATEGY_C_DYN["hold_ratio"])
    if loop_stop is None:
        loop_stop = "max_batches"
    agg = aggregate_c_batches(batch_records) or {}
    agg.update({"loop_stop": loop_stop, "requested": total_req,
                "accepted": total_acc,
                "equivalence_assumption":
                    "CLI equivalent of the B planner; planner re-run pending"})
    return agg


def settle_watch(cg, pre_current, settle_s, tail60=False):
    """Sample the arm's memory.current every 0.5 s for `settle_s` after the
    action. peak = max instantaneous reduction vs pre (strictly separate
    from settled); settled_30s = reduction still present at t+30s;
    settled_60s only when tail60 (otherwise None -- never faked)."""
    peak = None
    settled_30s = None
    settled_60s = None
    deadline = time.monotonic() + settle_s
    t0 = time.monotonic()
    marked_30 = False
    while time.monotonic() < deadline:
        time.sleep(0.5)
        cur = md.parse_cgroup_simple(read_text(os.path.join(cg, "memory.current")))
        if cur >= 0 and pre_current >= 0:
            reduction = pre_current - cur
            if peak is None or reduction > peak:
                peak = reduction
            if not marked_30 and (time.monotonic() - t0) >= 30.0:
                settled_30s = reduction
                marked_30 = True
    if tail60:
        extra = max(0.0, 60.0 - settle_s)  # top the observation up to 60 s
        deadline = time.monotonic() + extra
        while time.monotonic() < deadline:
            time.sleep(0.5)
        cur = md.parse_cgroup_simple(read_text(os.path.join(cg, "memory.current")))
        if cur >= 0 and pre_current >= 0:
            settled_60s = pre_current - cur
    return {"peak": peak, "settled_30s": settled_30s, "settled_60s": settled_60s}


def build_arm_metrics(pre, post, settle, action_rec, machine, latency):
    """Assemble one arm's unified-calibre record from its samples."""
    refault_pre = (pre["stat"] or {}).get("workingset_refault_file") \
        if pre.get("stat") else None
    refault_post = (post["stat"] or {}).get("workingset_refault_file") \
        if post.get("stat") else None
    refault_delta = None
    if refault_pre is not None and refault_post is not None \
            and refault_pre >= 0 and refault_post >= 0:
        refault_delta = refault_post - refault_pre
    target_delta = None
    if pre["current"] >= 0 and post["current"] >= 0:
        target_delta = pre["current"] - post["current"]
    psi_local_delta = None
    if pre["local_psi_some_avg10_centi"] >= 0 \
            and post["local_psi_some_avg10_centi"] >= 0:
        psi_local_delta = post["local_psi_some_avg10_centi"] \
            - pre["local_psi_some_avg10_centi"]
    requested = accepted = None
    if action_rec is not None:
        requested = int(action_rec.get("requested", 0) or 0)
        accepted = int(action_rec.get("accepted", 0) or 0)
    return build_metrics_record(
        requested=requested,
        accepted=accepted,
        target_delta=target_delta,
        peak=settle["peak"],
        settled_30s=settle["settled_30s"],
        settled_60s=settle["settled_60s"],
        refault_delta=refault_delta,
        zram_delta=machine["zram_delta"] if machine else None,
        swap_io=machine["swap_io"] if machine else None,
        psi_delta={"local_some_avg10_centi": psi_local_delta,
                   "global_some_avg10_mean":
                       machine.get("ambient_psi_mem_some_mean") if machine else None},
        latency=latency,
        file_delta=(pre["stat"].get("file") - post["stat"].get("file")
                    if pre["stats_readable"] and post["stats_readable"]
                    and pre["stat"].get("file", -1) >= 0
                    and post["stat"].get("file", -1) >= 0 else None),
        anon_delta=(pre["stat"].get("anon") - post["stat"].get("anon")
                    if pre["stats_readable"] and post["stats_readable"]
                    and pre["stat"].get("anon", -1) >= 0
                    and post["stat"].get("anon", -1) >= 0 else None),
        machine_memavailable_kib_peak=(
            machine.get("memavailable_kib_peak") if machine else None),
        machine_refault_pages=(
            machine.get("refault_machine_pages") if machine else None),
        machine_inactive_file_kib_start=(
            machine.get("inactive_file_kib_start") if machine else None),
        machine_inactive_file_kib_end=(
            machine.get("inactive_file_kib_end") if machine else None),
    )


def spawn_latprobe(tools, cg, hotfile, total_s, workdir, name):
    report = os.path.join(workdir, "lat-%s.jsonl" % name)
    proc = d2il.spawn_into_cgroup(
        [tools["d2_latprobe"], hotfile, str(total_s), "5", report], cg)
    return proc, report


def consecutive_noise_diffs(rounds, arm, key):
    """Experiment A noise floor: differences of CONSECUTIVE no-op windows
    (round i+1 minus round i) of one calibre field of the no-op arm.
    Positive = the charge fell anyway with nobody cleaning. These diffs are
    the noise every effectiveness verdict is judged against."""
    diffs = []
    prev = None
    for r in rounds:
        if r.get("rejected"):
            continue
        arm_rec = (r.get("arms") or {}).get(arm)
        if not arm_rec:
            continue
        val = arm_rec["metrics"].get(key)
        val = val if isinstance(val, (int, float)) else None
        if prev is not None and val is not None:
            diffs.append(val - prev)
        prev = val
    return diffs


def run_experiment(exp, tools, args, out_dir):
    """One complete experiment: interleaved paired rounds over its arms."""
    arms = EXPERIMENT_ARMS[exp]
    stale = cleanup_stale_cgroups()
    if stale:
        log("removed stale empty d7-smoke cgroups: %s" % stale)
    stamp = "%d" % int(time.time())
    parent = os.path.join(app_slice_dir(), "%s%s-%s" % (CG_PREFIX, exp, stamp))
    cgs = {name: os.path.join(parent, name) for name in arms}
    cgs["byst"] = os.path.join(parent, "byst")

    workdir = os.path.join(os.path.expanduser("~"),
                           "d7-work-%s-%s" % (exp, stamp))
    shutil.rmtree(workdir, ignore_errors=True)
    os.makedirs(workdir)
    hotfiles = {}
    for arm in list(arms) + ["byst"]:
        hot = os.path.join(workdir, "hot-%s.bin" % arm)
        with open(hot, "wb") as fh:
            fh.write(os.urandom(4 * MIB))
        os.sync()
        hotfiles[arm] = hot

    os.makedirs(parent)
    with open(os.path.join(parent, "cgroup.subtree_control"), "w") as fh:
        fh.write("+memory +pids")
    for cg in cgs.values():
        os.mkdir(cg)

    press_cfg = None
    if exp == "d":
        press_levels = [lv.strip() for lv in args.levels.split(",") if lv.strip()]
    else:
        press_levels = [None]  # ambient conditions only; A/B/C add no stressor

    per_level = []
    all_procs = []      # every process we spawned: killed on any exit path
    extra_cgs = []      # press cgroups created per level
    try:
        for level in press_levels:
            press_cfg = None
            press_cg = None
            press_proc = None
            if level is not None:
                press_mib, press_interval = d2il.PRESSURE_LEVELS[level]
                press_cg = os.path.join(parent, "press")
                os.mkdir(press_cg)
                try:
                    with open(os.path.join(press_cg, "memory.max"), "w") as fh:
                        fh.write(str((press_mib + 256) * MIB))
                except OSError as exc:
                    press_cfg = {"note": "memory.max write failed: %r" % exc}
                press_cfg = {
                    "level": level, "anon_mib": press_mib,
                    "interval_s": press_interval,
                    "memory_max_bytes": (press_mib + 256) * MIB,
                    **(press_cfg or {})}
                workdir_press = os.path.join(workdir, "press-" + str(level))
                os.makedirs(workdir_press, exist_ok=True)
                press_report = os.path.join(workdir_press, "press.jsonl")
                press_proc = d2il.spawn_into_cgroup(
                    ["nice", "-n", "19", tools["d2_loadgen"],
                     "--anon-mib", str(press_mib), "--file-mib", "0",
                     "--workdir", workdir_press,
                     "--duration-s", str(args.pairs * 240 + 600),
                     "--interval-s", str(press_interval),
                     "--report", press_report], press_cg)
                extra_cgs.append(press_cg)
                all_procs.append(press_proc)
                time.sleep(args.ramp_s)

            # Arm workload processes run for the whole level (interleaving).
            total_s = args.ramp_s + args.pairs * (args.settle_s * len(arms) + 30) + 120
            procs = {}
            reports = {}
            lat_reports = {}
            for arm in list(arms) + ["byst"]:
                os.makedirs(os.path.join(workdir, "load-" + arm), exist_ok=True)
                reports[arm] = os.path.join(workdir, "load-%s.jsonl" % arm)
                procs[arm] = d2il.spawn_into_cgroup(
                    [tools["d2_loadgen"], "--anon-mib", str(args.arm_anon_mib),
                     "--file-mib", str(args.arm_file_mib),
                     "--workdir", os.path.join(workdir, "load-" + arm),
                     "--duration-s", str(total_s), "--interval-s", "1",
                     "--report", reports[arm]], cgs[arm])
                lat_reports[arm] = os.path.join(workdir, "lat-%s.jsonl" % arm)
                procs["lat-" + arm] = d2il.spawn_into_cgroup(
                    [tools["d2_latprobe"], hotfiles[arm], str(total_s), "5",
                     lat_reports[arm]], cgs[arm])
            all_procs.extend(procs.values())

            log("exp %s level %s: cgroups live at %s arms=%s"
                % (exp, level, parent, arms))

            timeline = R7Timeline(cgs, interval_s=1.0)
            timeline.start()
            time.sleep(args.ramp_s)

            # Adaptive ramp: rounds start when each arm's file charge has
            # stabilised (<=2% drift over 1 s), hard cap 60 s.
            stabilize_deadline = time.monotonic() + 60
            stable = False
            while time.monotonic() < stabilize_deadline:
                stable = True
                for arm in arms:
                    s1 = md.parse_memory_stat(
                        read_text(os.path.join(cgs[arm], "memory.stat")))
                    time.sleep(1.0)
                    s2 = md.parse_memory_stat(
                        read_text(os.path.join(cgs[arm], "memory.stat")))
                    f1, f2 = s1.get("file", -1), s2.get("file", -1)
                    if f1 < 0 or f2 <= 0 or abs(f1 - f2) / f2 > 0.02:
                        stable = False
                if stable:
                    break
            log("exp %s level %s: ramp done (file stable=%s)" % (exp, level, stable))

            rounds = []
            oom_kill_seen = False
            level_start_ms = time.monotonic_ns() // 1_000_000
            for r in range(args.pairs):
                # Rotate arm order across rounds; control anchors round start.
                base_order = [ARM_CONTROL] + [a for a in arms if a != ARM_CONTROL]
                order = base_order if r % 2 == 0 else \
                    [ARM_CONTROL] + list(reversed(base_order[1:]))
                round_start_ms = time.monotonic_ns() // 1_000_000
                rec = {"experiment": exp, "level": level, "round": r,
                       "order": list(order), "arms": {}}
                last_round = (r == args.pairs - 1)
                for arm in order:
                    pre = arm_snapshot(cgs[arm])
                    action_rec = None
                    if arm == ARM_B:
                        action_rec = run_b_arm(tools["d2_strategy_runner"],
                                               cgs[arm], args.budget_mib * MIB)
                    elif arm == ARM_C:
                        action_rec = run_c_arm(tools["d2_strategy_runner"],
                                               cgs[arm], args.budget_mib * MIB)
                    post = arm_snapshot(cgs[arm])
                    oom = max((pre["events"] or {}).get("oom_kill", 0),
                              (post["events"] or {}).get("oom_kill", 0))
                    if oom:
                        oom_kill_seen = True
                    settle = settle_watch(cgs[arm], pre["current"],
                                          args.settle_s, tail60=last_round)
                    round_end_ms = time.monotonic_ns() // 1_000_000
                    machine = window_machine_metrics(
                        timeline.rows, round_start_ms, round_end_ms)
                    lat = analyze_latprobe_window(lat_reports[arm],
                                                  round_start_ms, round_end_ms)
                    rec["arms"][arm] = {
                        "stats_readable": pre["stats_readable"] and post["stats_readable"],
                        "pre": pre, "post": post,
                        "runner": action_rec,
                        "metrics": build_arm_metrics(pre, post, settle,
                                                     action_rec, machine, lat),
                        "oom_kill_events": oom,
                    }
                    log("exp %s level %s round %d arm %s: req=%s acc=%s "
                        "target_delta=%s peak=%s settled30=%s"
                        % (exp, level, r, arm,
                           rec["arms"][arm]["metrics"]["requested"],
                           rec["arms"][arm]["metrics"]["accepted"],
                           rec["arms"][arm]["metrics"]["target_delta"],
                           rec["arms"][arm]["metrics"]["peak"],
                           rec["arms"][arm]["metrics"]["settled_30s"]))
                rounds.append(rec)

            time.sleep(2)
            rows = timeline.finish()

            gap_windows = {arm: d2il.heartbeat_gap_windows(
                reports[arm], start_offset_ms=level_start_ms)
                for arm in list(arms) + ["byst"]}
            n_rejected = d2il.apply_rejection_rules(rounds, gap_windows,
                                                    oom_kill_seen)
            summary = summarize(exp, level, rounds)
            summary.update({
                "n_rounds_rejected": n_rejected,
                "rejection_rules": list(d2il.REJECTION_RULES),
                "heartbeat_gap_windows_ms": gap_windows,
                "oom_kill_seen": oom_kill_seen,
                "pressure": press_cfg,
                "arm_workload": {"anon_mib": args.arm_anon_mib,
                                 "file_mib": args.arm_file_mib,
                                 "budget_mib": args.budget_mib},
                "stabilised_before_rounds": stable,
            })
            d2il.write_csv(rows, os.path.join(out_dir, "timeline-%s.csv"
                                              % (level or "ambient")))
            with open(os.path.join(out_dir, "rounds-%s.json"
                                   % (level or "ambient")), "w") as fh:
                json.dump({"schema": "r7.experiment.rounds.v1",
                           "experiment": exp, "level": level,
                           "rounds": rounds}, fh, indent=1)
            with open(os.path.join(out_dir, "summary-%s.json"
                                   % (level or "ambient")), "w") as fh:
                json.dump({"schema": "r7.experiment.summary.v1",
                           "semantic_warning": mc.SEMANTIC_WARNING,
                           **summary}, fh, indent=1)
            per_level.append(summary)
            if press_proc is not None:
                if press_proc.poll() is None:
                    press_proc.terminate()
                try:
                    press_proc.communicate(timeout=10)
                except Exception:
                    pass
                try:
                    os.rmdir(press_cg)  # only succeeds once empty
                except OSError:
                    pass
            time.sleep(5)  # cool-down between levels
    finally:
        for proc in all_procs:
            if proc.poll() is None:
                proc.terminate()
        time.sleep(1)
        for proc in all_procs:
            if proc.poll() is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
        for proc in all_procs:
            try:
                proc.communicate(timeout=10)
            except Exception:
                pass
        shutil.rmtree(workdir, ignore_errors=True)
        for cg in list(cgs.values()) + extra_cgs:
            try:
                os.rmdir(cg)
            except OSError:
                pass
        try:
            os.rmdir(parent)
        except OSError:
            pass

    # process cleanup happens via the atexit-style block below
    return per_level


def analyze_latprobe_window(path, start_ms, end_ms):
    """In-cgroup probe windows overlapping one round window (same shape as
    d2il.analyze_latprobe but keyed by our absolute round windows)."""
    if not os.path.exists(path):
        return None
    rows = []
    with open(path) as fh:
        for line in fh:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    picked = [r for r in rows
              if r.get("t_mono_ms", -1) >= start_ms - 5000
              and r.get("t_mono_ms", -1) <= end_ms]
    if not picked:
        return None
    return {"p50_us_median": int(statistics.median(r["p50_us"] for r in picked)),
            "p99_us_median": int(statistics.median(r["p99_us"] for r in picked)),
            "p99_us_max": max(r["p99_us"] for r in picked),
            "n_windows": len(picked)}


METRIC_STAT_KEYS = ("requested", "accepted", "target_delta", "peak",
                    "settled_30s", "settled_60s")


def summarize(exp, level, rounds):
    """Per-arm median/MAD/P50/P95 of the scalar calibre fields + paired
    differences vs control (paired by round, rejected rounds excluded).
    Experiment A additionally gets its consecutive-window noise floor."""
    def scalar(metrics, key):
        val = metrics.get(key)
        return val if isinstance(val, (int, float)) else None

    arms_summary = {}
    for arm in EXP_ARMS_ORDER(rounds):
        vals = {}
        for key in METRIC_STAT_KEYS:
            vals[key] = [scalar(r["arms"][arm]["metrics"], key)
                         for r in rounds
                         if not r.get("rejected") and arm in r["arms"]
                         and scalar(r["arms"][arm]["metrics"], key) is not None]
        arms_summary[arm] = {k: {"median_mad": median_mad(v),
                                 "p50": percentile(v, 50),
                                 "p95": percentile(v, 95)}
                             for k, v in vals.items()}
    comparisons = {}
    for arm in EXP_ARMS_ORDER(rounds):
        if arm == ARM_CONTROL:
            continue
        comp = {}
        for key in ("target_delta", "accepted", "peak", "settled_30s",
                    "refault_delta"):
            pairs = []
            for r in rounds:
                if r.get("rejected"):
                    continue
                ma, mc_ = r["arms"].get(arm), r["arms"].get(ARM_CONTROL)
                if not ma or not mc_:
                    continue
                va = scalar(ma["metrics"], key)
                vc = scalar(mc_["metrics"], key)
                if va is None or vc is None:
                    continue
                pairs.append(va - vc)
            comp[key] = paired_stats(pairs)
        comparisons["%s_vs_control" % arm] = comp
    noise = {}
    for key in ("target_delta", "peak", "settled_30s"):
        diffs = consecutive_noise_diffs(rounds, ARM_CONTROL, key)
        noise[key] = paired_stats(diffs)
    return {"experiment": exp, "level": level, "n_rounds": len(rounds),
            "arms": arms_summary, "comparisons": comparisons,
            "noop_noise_floor": noise}


def EXP_ARMS_ORDER(rounds):
    out = []
    for r in rounds:
        for arm in r["arms"]:
            if arm not in out:
                out.append(arm)
    return out


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--exp", required=True, choices=sorted(EXPERIMENT_ARMS))
    parser.add_argument("--pairs", type=int, default=8)
    parser.add_argument("--out", required=True)
    parser.add_argument("--levels", default="low,medium,high",
                        help="experiment d pressure levels")
    parser.add_argument("--budget-mib", type=int, default=256)
    parser.add_argument("--arm-anon-mib", type=int, default=512)
    parser.add_argument("--arm-file-mib", type=int, default=512)
    parser.add_argument("--ramp-s", type=int, default=10)
    parser.add_argument("--settle-s", type=int, default=30)
    args = parser.parse_args()

    out_dir = os.path.abspath(args.out)
    os.makedirs(out_dir, exist_ok=True)
    tools = d2il.build_tools(out_dir)

    log("experiment %s: %d pairs, arms %s" % (args.exp, args.pairs,
                                              EXPERIMENT_ARMS[args.exp]))
    summaries = run_experiment(args.exp, tools, args, out_dir)

    overall = {
        "schema": "r7.experiment.overall.v1",
        "experiment": args.exp,
        "method": {
            "design": "interleaved paired rounds, arm order rotated, "
                      "concurrent self-built scopes, unified calibre fields",
            "calibre_fields": list(METRIC_FIELDS),
            "rejection_rules": list(d2il.REJECTION_RULES),
            "semantic_warning": mc.SEMANTIC_WARNING,
            "equivalence_assumption_exp_c":
                "experiment C is the CLI equivalent of the B planner "
                "(acceptance-rate batch adaptation); planner re-run pending",
        },
        "levels": summaries,
    }
    with open(os.path.join(out_dir, "overall.json"), "w") as fh:
        json.dump(overall, fh, indent=1)
    log("overall written to %s" % os.path.join(out_dir, "overall.json"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
