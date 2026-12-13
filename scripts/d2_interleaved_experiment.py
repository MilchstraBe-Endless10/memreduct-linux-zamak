#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""D2 load-robust interleaved reclaim experiment (methodology upgrade of
scripts/d2_reclaim_experiment.py).

Why this exists
---------------
The D2 rounds ran the arms *sequentially* (control, then A, then B), so each
arm experienced a different slice of ambient background load: measured arm
baselines differed by 0.29%..20.13% PSI mem-some. On a machine that never has
an idle window, the A-vs-B difference therefore mixes in background drift.
This script fixes the *method*, not the conclusion: it never waits for idle.

Method upgrades (all implemented here, none require root)
---------------------------------------------------------
1. Interleaved paired design: arm scopes run *concurrently* for the whole
   level; short reclaim actions alternate A/B/C each round with the arm order
   rotated across rounds (control is always first within a round so that it
   anchors the "no action" window). Background drift now hits all arms
   equally instead of one arm per wall-clock slice.
2. Self-relative metrics: the primary endpoint is each arm's own cgroup
   memory.stat delta (file/anon), its own workingset_refault_file, and a
   latency probe process that runs *inside* the measured cgroup. Global
   quantities are covariates, never the verdict.
3. PSI stratification + adjustment: a 200 ms PSI timeline (global cpu/memory/
   io some+full plus per-cgroup memory.pressure) is sampled for the whole
   level; rounds are stratified by ambient PSI (<2 / 2-10 / >10% some avg10)
   and a PSI-adjusted A-vs-control difference is computed by simple OLS
   detrending (statistical limitation is stated in the output).
4. Controlled pressure mode: the experiment brings its own stressor - a
   loadgen in *its own* cgroup at parameterised low/medium/high pressure -
   so every level is a complete interleaved A/B study at a known, reproducible
   pressure setting. Conclusions become insensitive to "how busy the machine
   happened to be".
5. Statistics: N rounds -> median / IQR / per-round detail. No single-round
   claims. Underpowered strata are marked, not hidden.
6. Pre-registered rejection rules (REJECTION_RULES below), applied verbatim,
   rejection counts reported.

Safety (identical boundary to d2_reclaim_experiment.py)
-------------------------------------------------------
Every cgroup used here is created by this script under the user's own
delegated cgroup subtree (user@<uid>.service/app.slice/d2il-*/...), populated
only with processes this script spawned (its own loadgens and latency
probes), and removed on exit. memory.reclaim is written only to those
self-built leaf cgroups via the shipped backend (tests/d2_strategy_runner ->
native/balance_reclaim.c). No root, no sudo, no drop_caches, no swapoff, no
user application cgroup, no global state, no system configuration change.

Usage:
  d2_interleaved_experiment.py --out artifacts/d2-interleaved-<ts>
      [--rounds 6] [--budget-mib 256] [--levels low,medium,high]
      [--ramp-s 10] [--round-pace-s 2] [--retention-tail-s 60]
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__))))
import mem_composition as mc  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIB = 1024 * 1024
PAGE = 4096

# Pre-registered rejection rules (section 6 of the methodology). A round is
# rejected when any rule fires; rejections are reported, never silently
# dropped. These are fixed before looking at outcome data.
REJECTION_RULES = (
    "R1: runner process exited non-zero",
    "R2: reclaim machinery failure: runner status unsupported/no_scope/"
    "bad_request/invalid, stop=error (memory.reclaim write failure), "
    "non-zero error_code other than EAGAIN (EAGAIN is the kernel honestly "
    "answering 'nothing reclaimable now' and is kept as data), or "
    "capability gate unavailable",
    "R3: arm memory.stat file/anon unreadable at round pre- or post-sample",
    "R4: loadgen heartbeat gap exceeding the ambient-aware validity limit "
    "(10 s + 2 s per ambient-PSI percentage point) overlapping the round "
    "window",
    "R5: memory.events oom_kill > 0 in any self-built cgroup (level aborted)",
)

# Backend outcomes that mean the machinery failed (vs. the kernel honestly
# answering 'nothing more to reclaim' or a guard firing, which are DATA,
# not defects). From mr_bal_run_status_name/mr_bal_stop_name in
# native/balance_reclaim.c.
# D2-B (issue #33) adds two more guard stop names, 'global_psi_absolute' and
# 'local_psi_unavailable'. Both are stop signals, NOT machinery failures:
# the guard refused before (or between) writes, exactly like 'stall_rising',
# so they stay in the record as data and are not rejection rules. The raw
# stop_reason string is always kept verbatim in the round record.
MACHINERY_FAIL_STATUSES = ("unsupported", "no_scope", "bad_request", "invalid")
LEGIT_RUN_STATUSES = ("ok", "partial", "stopped")

# Shipped-backend strategy knobs, same as the D2 experiment so results are
# comparable: A = file-first fixed 32 MiB batch, B = adaptive 8->1 MiB with
# PSI/refault/yield stop signals.
STRATEGY_A = {"batch": 32 * MIB, "max_batches": 4096}
STRATEGY_B = {
    "start": 8 * MIB, "min": 1 * MIB, "max_batches": 512,
    "psi_stop": 1000, "psi_rise": 300,
    "refault_pages": (32 * MIB) // 4096, "min_yield": 2000,
}

# Controlled pressure levels: our own stressor cgroup parameters. Each value
# is (anon-mib, re-touch-interval-s) for d2_loadgen run with file-mib 0.
# The press cgroup additionally gets memory.max = anon-mib + 256 MiB so the
# stressor is self-limiting: it generates real pressure (its own anon is
# swapped and reclaimed inside its own cgroup) without being able to push
# the machine toward a global OOM.
# Calibration (pre-outcome-analysis, from the pilot + calib2 runs kept in
# artifacts/): the treatment is MEMORY pressure, not CPU/bandwidth starvation
# - full-footprint touch loops at 1-2 s intervals starved the measurement
# arms' CPU (their own heartbeats stalled 35-120 s, tripping R4 against our
# own confounder). The stressor therefore runs at nice 19 and slower touch
# rates; the reclaim/swap churn inside memory.max does the work.
PRESSURE_LEVELS = {
    "low": (1024, 10),
    "medium": (2560, 5),
    "high": (3072, 2),
}

# PSI stratification edges on ambient memory PSI some avg10 (%), fixed ex ante.
PSI_STRATA = ((0.0, 2.0, "<2"), (2.0, 10.0, "2-10"), (10.0, 1e9, ">10"))


def log(msg):
    print("[d2il %s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


# ---------------------------------------------------------------------------
# Pure analysis functions (unit-tested against fixtures in
# tests/test_d2_interleaved_analysis.py; no system access).
# ---------------------------------------------------------------------------

def median_iqr(values):
    """Median, quartiles and IQR of a numeric list; None fields when empty."""
    if not values:
        return {"n": 0, "median": None, "q1": None, "q3": None, "iqr": None}
    ordered = sorted(values)
    n = len(ordered)
    def q(p):
        if n == 1:
            return ordered[0]
        pos = p * (n - 1)
        lo = int(pos)
        hi = min(lo + 1, n - 1)
        frac = pos - lo
        return ordered[lo] * (1 - frac) + ordered[hi] * frac
    q1, med, q3 = q(0.25), statistics.median(ordered), q(0.75)
    return {"n": n, "median": med, "q1": q1, "q3": q3, "iqr": q3 - q1}


def paired_difference(rounds, arm_x, arm_y, key, arm_field="arms"):
    """Per-round x-y differences of one per-arm outcome, paired by round
    index (the interleaving makes rounds the pairing unit). Skips rounds
    where either arm is missing or the round was rejected."""
    diffs = []
    for rnd in rounds:
        if rnd.get("rejected"):
            continue
        arms = rnd.get(arm_field) or {}
        ax, ay = arms.get(arm_x), arms.get(arm_y)
        if not ax or not ay:
            continue
        vx, vy = ax.get(key), ay.get(key)
        if vx is None or vy is None:
            continue
        diffs.append({"round": rnd.get("round"), "diff": vx - vy})
    return diffs


def stratify(rounds, psi_key="ambient_psi_mem_some", edges=PSI_STRATA):
    """Bucket rounds by the ambient PSI covariate. Buckets stay in round
    order. Rounds lacking the covariate are bucketed as 'missing'."""
    out = {label: [] for _, _, label in edges}
    out["missing"] = []
    for rnd in rounds:
        psi = rnd.get(psi_key)
        if psi is None:
            out["missing"].append(rnd)
            continue
        for lo, hi, label in edges:
            if lo <= psi < hi:
                out[label].append(rnd)
                break
        else:
            out["missing"].append(rnd)
    return out


def ols_psi_adjusted(pairs):
    """Simple OLS y = a + b*x on (psi, outcome-difference) pairs. Returns
    intercept a (the PSI-adjusted difference at psi=0), slope b (drift per
    percentage point of ambient PSI), and n.

    Statistical limitation (stated, not hidden): two-parameter OLS on a small
    n, no robust variance, no higher-order terms; b is a linear detrend, not
    a causal PSI coefficient. Used only to sanity-check the raw paired
    difference, never as the sole verdict."""
    pts = [(x, y) for x, y in pairs if x is not None and y is not None]
    n = len(pts)
    if n < 3:
        return {"n": n, "intercept": None, "slope": None,
                "note": "n<3: PSI adjustment not estimable"}
    sx = sum(x for x, _ in pts)
    sy = sum(y for _, y in pts)
    sxx = sum(x * x for x, _ in pts)
    sxy = sum(x * y for x, y in pts)
    denom = n * sxx - sx * sx
    if denom == 0:
        return {"n": n, "intercept": None, "slope": None,
                "note": "zero PSI variance: adjustment not estimable"}
    slope = (n * sxy - sx * sy) / denom
    intercept = (sy - slope * sx) / n
    return {"n": n, "intercept": intercept, "slope": slope,
            "note": "linear detrend only; small-n, non-robust"}


def r4_gap_limit_ms(ambient_psi_percent):
    """Ambient-aware R4 validity limit for one round's heartbeat stalls.

    Calibration (ex ante, before outcome comparison; third and final
    calibration of this rule): the D2 fixed 10 s threshold was calibrated at
    ambient PSI <= 20% and, applied verbatim on a never-idle machine running
    at PSI 25-63%, rejected every round unconditionally - a measurement rule
    that rejects everything on the target environment measures nothing.
    Expected scheduler starvation grows with ambient pressure, so the limit
    is 10 s + 2 s per PSI percentage point (equals the D2 threshold at
    PSI 0, the calibrated ambient of the original experiment). Applied
    uniformly to all arms; raw gap windows are reported beside it so a
    reviewer can apply a stricter reading."""
    if ambient_psi_percent is None:
        return 10_000
    return int((10 + 2 * ambient_psi_percent) * 1000)


def apply_rejection_rules(rounds, gap_windows_by_arm, oom_kill_seen):
    """Preregistered rules R1-R5. gap_windows_by_arm maps arm -> list of
    (start_ms, end_ms) stall windows (all gaps > 2 s are recorded); R4
    rejects a round whose window overlaps a stall longer than the round's
    ambient-aware limit (r4_gap_limit_ms). oom_kill_seen trips R5 for every
    round of the level."""
    rejected = 0
    for rnd in rounds:
        reasons = []
        if oom_kill_seen:
            reasons.append("R5:oom_kill")
        window = rnd.get("window_ms") or {}
        w_start, w_end = window.get("start", 0), window.get("end", 0)
        arms = rnd.get("arms") or {}
        for arm_rec in arms.values():
            runner = arm_rec.get("runner") or {}
            if runner:
                if int(runner.get("exit", 0) or 0) != 0:
                    reasons.append("R1:runner_exit")
                status = runner.get("status")
                if status in MACHINERY_FAIL_STATUSES:
                    reasons.append("R2:status_%s" % status)
                if runner.get("stop") == "error":
                    reasons.append("R2:stop_error")
                error_code = int(runner.get("error_code", 0) or 0)
                if error_code != 0 and error_code != 11:  # 11 = EAGAIN: data
                    reasons.append("R2:error_code_%s" % error_code)
                if runner.get("caps") == "unavailable":
                    reasons.append("R2:caps_unavailable")
            if not arm_rec.get("stats_readable", False):
                reasons.append("R3:stats_unreadable")
        limit = r4_gap_limit_ms(rnd.get("ambient_psi_mem_some"))
        for arm, windows in (gap_windows_by_arm or {}).items():
            for g_start, g_end in windows:
                if g_end - g_start > limit \
                        and g_start <= w_end and w_start <= g_end:
                    reasons.append("R4:heartbeat_%s_%.1fs_limit_%.0fs"
                                   % (arm, (g_end - g_start) / 1000.0,
                                      limit / 1000.0))
                    break
        if reasons:
            rnd["rejected"] = True
            rnd["rejection_reasons"] = sorted(set(reasons))
            rejected += 1
        else:
            rnd["rejected"] = False
            rnd["rejection_reasons"] = []
    return rejected


def summarize_level(level_name, rounds):
    """Section-5 statistics for one pressure level: per-arm medians/IQR,
    paired differences vs control, PSI strata, PSI-adjusted difference."""
    per_arm_keys = ("file_moved_bytes", "anon_moved_bytes",
                    "refault_file_pages", "file_retention_bytes")
    arms_summary = {}
    for arm in ("control", "a", "b"):
        vals = {k: [ (r["arms"].get(arm) or {}).get(k)
                     for r in rounds
                     if not r.get("rejected")
                     and (r["arms"].get(arm) or {}).get(k) is not None]
                for k in per_arm_keys}
        arms_summary[arm] = {k: median_iqr(v) for k, v in vals.items()}

    comparisons = {}
    for x, y, name in (("a", "control", "a_vs_control"),
                       ("b", "control", "b_vs_control"),
                       ("b", "a", "b_vs_a")):
        comp = {}
        for key in per_arm_keys:
            diffs = paired_difference(rounds, x, y, key)
            comp[key] = {
                "per_round": diffs,
                "median_iqr": median_iqr([d["diff"] for d in diffs]),
            }
        psi_pairs = [(r.get("ambient_psi_mem_some"),
                      next((d["diff"] for d in comp["file_moved_bytes"]
                            ["per_round"] if d["round"] == r.get("round")),
                           None)) for r in rounds]
        comp["psi_adjusted_file_moved"] = ols_psi_adjusted(psi_pairs)
        comparisons[name] = comp

    strata = {}
    for label, bucket in stratify(rounds).items():
        if label == "missing":
            continue
        strata[label] = {
            "n_rounds": len(bucket),
            "a_vs_control_file_moved": median_iqr(
                [d["diff"] for d in paired_difference(
                    bucket, "a", "control", "file_moved_bytes")]),
            "b_vs_control_file_moved": median_iqr(
                [d["diff"] for d in paired_difference(
                    bucket, "b", "control", "file_moved_bytes")]),
        }
        if len(bucket) < 3:
            strata[label]["note"] = "underpowered stratum (n<3), descriptive only"

    rejected = [r for r in rounds if r.get("rejected")]
    return {
        "level": level_name,
        "n_rounds_total": len(rounds),
        "n_rounds_rejected": len(rejected),
        "rejection_reasons_seen": sorted(
            {reason for r in rejected for reason in r.get("rejection_reasons", [])}),
        "arms": arms_summary,
        "comparisons": comparisons,
        "psi_strata": strata,
    }


# ---------------------------------------------------------------------------
# Orchestrator (touches the system only inside its own cgroups).
# ---------------------------------------------------------------------------

def user_cgroup_root():
    return "/sys/fs/cgroup/user.slice/user-%d.slice/user@%d.service" % (
        os.getuid(), os.getuid())


def app_slice():
    return os.path.join(user_cgroup_root(), "app.slice")


def run(cmd, **kw):
    log("$ " + " ".join(cmd))
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def build_tools(out_dir):
    build = os.path.join(out_dir, "build")
    os.makedirs(build, exist_ok=True)
    tools = {}
    for name, sources in (
        ("d2_loadgen", ["tests/d2_loadgen.c"]),
        ("d2_latprobe", ["tests/d2_latprobe.c"]),
        ("d2_strategy_runner", ["tests/d2_strategy_runner.c",
                                "native/balance_reclaim.c",
                                "native/balance_policy.c"]),
    ):
        path = os.path.join(build, name)
        proc = run(["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                    "-pedantic", "-I", os.path.join(ROOT, "native")]
                   + [os.path.join(ROOT, s) for s in sources] + ["-o", path])
        if proc.returncode != 0:
            raise RuntimeError("build failed: %s\n%s" % (name, proc.stderr))
        tools[name] = path
    return tools


def read_stat(path):
    """Read a cgroup kv file into a dict; None values stay None on error so a
    missing measurement can never become a fake 0."""
    try:
        with open(path) as fh:
            text = fh.read()
    except OSError:
        return None
    out = {}
    for line in text.splitlines():
        key, _, value = line.partition(" ")
        try:
            out[key] = int(value.split()[0])
        except (ValueError, IndexError):
            out[key] = value or None
    return out


def sample_pressure_file(path):
    try:
        with open(path) as fh:
            text = fh.read()
    except OSError:
        return None
    out = {}
    for line in text.splitlines():
        kind, _, rest = line.partition(" ")
        fields = dict(f.split("=") for f in rest.split() if "=" in f)
        out[kind] = {k: (float(v) if "." in v else int(v))
                     for k, v in fields.items()}
    return out


class Timeline:
    """200 ms sampler of global PSI + per-cgroup stats + auxiliary vmstat."""

    def __init__(self, cgroups, interval_s=0.2):
        self.cgroups = cgroups  # name -> dir
        self.interval = interval_s
        self.rows = []
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def _loop(self):
        while not self.stop.is_set():
            row = {"t_mono_ms": time.monotonic_ns() // 1_000_000,
                   "wall_s": time.time()}
            for kind in ("cpu", "memory", "io"):
                psi = sample_pressure_file("/proc/pressure/%s" % kind)
                if psi:
                    for side in ("some", "full"):
                        avg10 = (psi.get(side) or {}).get("avg10")
                        if avg10 is not None:
                            row["psi_%s_%s_avg10" % (kind, side)] = avg10
            try:
                with open("/proc/vmstat") as fh:
                    vm = {}
                    for line in fh:
                        k, _, v = line.partition(" ")
                        vm[k] = int(v)
                for key in ("pgrefault", "pgactivate", "pgdeactivate",
                            "pswpin", "pswpout"):
                    row["vmstat_" + key] = vm.get(key)
            except OSError:
                pass
            for name, cg in self.cgroups.items():
                try:
                    with open(os.path.join(cg, "memory.current")) as fh:
                        row["%s_current" % name] = int(fh.read())
                except (OSError, ValueError):
                    row["%s_current" % name] = None
                stat = read_stat(os.path.join(cg, "memory.stat"))
                if stat:
                    for key in ("anon", "file", "inactive_file",
                                "active_file", "workingset_refault_file",
                                "pgactivate"):
                        row["%s_%s" % (name, key)] = stat.get(key)
                events = read_stat(os.path.join(cg, "memory.events"))
                if events:
                    row["%s_oom_kill" % name] = events.get("oom_kill", 0)
                press = sample_pressure_file(
                    os.path.join(cg, "memory.pressure"))
                if press:
                    some = (press.get("some") or {}).get("avg10")
                    row["%s_psi_mem_some_avg10" % name] = some
            self.rows.append(row)
            self.stop.wait(self.interval)

    def start(self):
        self.thread.start()

    def finish(self):
        self.stop.set()
        self.thread.join(timeout=10)
        return self.rows


def write_csv(rows, path):
    keys = []
    for row in rows:
        for key in row:
            if key not in keys:
                keys.append(key)
    with open(path, "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=keys)
        writer.writeheader()
        writer.writerows(rows)


def spawn_into_cgroup(cmd, cgroup_dir, **popen_kw):
    """Spawn a child, move it into our own cgroup *before* it execs, then
    run. Race-free go-file handshake: the wrapper shell polls for a marker
    file and only execs once it exists; the parent creates the marker only
    after writing the pid into cgroup.procs. No page of the real workload is
    charged outside the cgroup. (A preexec_fn SIGSTOP protocol has a fatal
    stop/CONT race - CONT delivered before the child stops is a no-op, the
    child then stops forever - and preexec_fn itself deadlocks on the exec
    pipe.)"""
    fd, gofile = tempfile.mkstemp(prefix="d2il-go-")
    os.close(fd)
    os.unlink(gofile)  # must not exist before relocation
    wrapped = ["sh", "-c", 'while [ ! -e "$0" ]; do sleep 0.05; done;'
                          ' exec "$@"', gofile] + cmd
    proc = subprocess.Popen(wrapped, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, **popen_kw)
    with open(os.path.join(cgroup_dir, "cgroup.procs"), "w") as fh:
        fh.write(str(proc.pid))
    with open(gofile, "w") as fh:
        fh.write("go")
    return proc


def heartbeat_gap_windows(report_path, start_offset_ms=0, max_gap_ms=2_000):
    """Loadgen heartbeat timestamps are RELATIVE to the loadgen's own start;
    round windows are absolute CLOCK_MONOTONIC ms. start_offset_ms converts:
    it is the loadgen's start on the same monotonic clock (recorded right
    before the process was spawned). Returns [(gap_start, gap_end), ...] in
    absolute ms for every consecutive-heartbeat gap exceeding max_gap_ms."""
    if not os.path.exists(report_path):
        return []
    stamps = []
    with open(report_path) as fh:
        for line in fh:
            try:
                stamps.append(int(json.loads(line).get("t_mono_ms", 0))
                              + start_offset_ms)
            except (json.JSONDecodeError, ValueError, TypeError):
                continue
    windows = []
    for i in range(len(stamps) - 1):
        gap = stamps[i + 1] - stamps[i]
        if gap > max_gap_ms:
            windows.append((stamps[i], stamps[i + 1]))
    return windows


def analyze_latprobe(path, round_windows):
    """Per-round latency statistics from one in-cgroup probe's JSON lines
    (the probe prints absolute mono_ms itself, so only round windows are
    needed). Returns [{round, n_windows, p50_us_median, p99_us_median,
    p99_us_max}]. The probe prints absolute CLOCK_MONOTONIC ms, matching
    round windows; a 5 s probe window that started before the round still
    covers part of it, hence the -5000 slack."""
    if not os.path.exists(path):
        return []
    rows = []
    with open(path) as fh:
        for line in fh:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    out = []
    for rnd in round_windows:
        w = rnd.get("window_ms") or {}
        w_start, w_end = w.get("start", 0), w.get("end", 0)
        picked = [r for r in rows
                  if r.get("t_mono_ms", -1) >= w_start - 5000
                  and r.get("t_mono_ms", -1) <= w_end]
        if not picked:
            out.append({"round": rnd.get("round"), "n_windows": 0,
                        "p50_us_median": None, "p99_us_median": None,
                        "p99_us_max": None, "note": "no probe window in round"})
            continue
        out.append({
            "round": rnd.get("round"),
            "n_windows": len(picked),
            "p50_us_median": int(statistics.median(r["p50_us"] for r in picked)),
            "p99_us_median": int(statistics.median(r["p99_us"] for r in picked)),
            "p99_us_max": max(r["p99_us"] for r in picked),
        })
    return out


PSI_TELEMETRY_PREFIX = "PSI_TELEMETRY_JSON "


def parse_runner_output(text):
    """Parse the runner's key=value lines; the fixed-prefix telemetry line
    (D2-B, issue #33) is captured as parsed JSON under 'psi_telemetry'. A
    malformed line is recorded verbatim under 'psi_telemetry_parse_error'
    instead of silently disappearing. The kv 'stop=' value (the raw stop
    reason string, e.g. 'global_psi_absolute'/'local_psi_unavailable') is kept
    unchanged; the telemetry dict carries the same name again plus the PSI
    decision log samples. A/B arm scheduling is untouched."""
    out = {}
    for line in text.splitlines():
        if line.startswith(PSI_TELEMETRY_PREFIX):
            payload = line[len(PSI_TELEMETRY_PREFIX):]
            try:
                out["psi_telemetry"] = json.loads(payload)
            except json.JSONDecodeError:
                out["psi_telemetry_parse_error"] = payload[:500]
            continue
        key, _, value = line.partition("=")
        out[key] = value
    return out


def runner_argv(kind, tools, budget_bytes):
    if kind == "a":
        return [tools["d2_strategy_runner"], "@CG@", "a",
                str(budget_bytes), str(STRATEGY_A["batch"]),
                str(STRATEGY_A["max_batches"])]
    return [tools["d2_strategy_runner"], "@CG@", "b",
            str(budget_bytes), str(STRATEGY_B["start"]), str(STRATEGY_B["min"]),
            str(STRATEGY_B["max_batches"]), str(STRATEGY_B["psi_stop"]),
            str(STRATEGY_B["psi_rise"]), str(STRATEGY_B["refault_pages"]),
            str(STRATEGY_B["min_yield"])]


def cleanup_stale_cgroups():
    """Remove empty d2il-* cgroup dirs left by earlier crashed runs of this
    script. rmdir only succeeds on empty cgroups, so live work is untouchable
    and only our own prefix is considered."""
    removed = []
    for name in os.listdir(app_slice()):
        if not name.startswith("d2il-"):
            continue
        path = os.path.join(app_slice(), name)
        for child in ("press", "control", "a", "b"):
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


def run_level(level_name, tools, args, out_level):
    """One complete interleaved study at one controlled pressure level."""
    press_mib, press_interval = PRESSURE_LEVELS[level_name]
    stale = cleanup_stale_cgroups()
    if stale:
        log("removed stale empty cgroups from earlier runs: %s" % stale)
    stamp = "%d" % int(time.time())
    parent = os.path.join(app_slice(), "d2il-%s-%s" % (level_name, stamp))
    cgs = {name: os.path.join(parent, name)
           for name in ("press", "control", "a", "b")}

    # Workload files are 3 x file-mib of real disk writes: they must go to a
    # real filesystem, not a nearly-full tmpfs (tmpfs pages are shmem, not
    # reclaimable page cache, and would corrupt the very metric under test).
    workdir = os.path.join(os.path.expanduser("~"),
                           "d2il-work-%s-%s" % (level_name, stamp))
    shutil.rmtree(workdir, ignore_errors=True)
    os.makedirs(workdir)
    hotfiles = {}
    for arm in ("control", "a", "b"):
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
    # Self-limit the pressure source (our own cgroup only; see
    # PRESSURE_LEVELS note). Best-effort: if the write fails the level still
    # runs, but the fact is recorded.
    pressure_limit_note = None
    try:
        with open(os.path.join(cgs["press"], "memory.max"), "w") as fh:
            fh.write(str((press_mib + 256) * MIB))
    except OSError as exc:
        pressure_limit_note = repr(exc)

    total_s = args.ramp_s + args.rounds * (3 * args.round_pace_s + 3) \
        + args.retention_tail_s + 30
    level_start_ms = time.monotonic_ns() // 1_000_000
    procs = {}
    reports = {}
    lat_reports = {}
    oom_kill_seen = False
    try:
        # Self-built pressure source: anon-only, parameterised rate.
        reports["press"] = os.path.join(workdir, "press.jsonl")
        procs["press"] = spawn_into_cgroup(
            ["nice", "-n", "19", tools["d2_loadgen"],
             "--anon-mib", str(press_mib),
             "--file-mib", "0", "--workdir", workdir,
             "--duration-s", str(total_s), "--interval-s", str(press_interval),
             "--report", reports["press"]], cgs["press"])

        # The three arms run concurrently for the whole level.
        for arm in ("control", "a", "b"):
            os.makedirs(os.path.join(workdir, "load-" + arm), exist_ok=True)
            reports[arm] = os.path.join(workdir, "load-%s.jsonl" % arm)
            procs[arm] = spawn_into_cgroup(
                [tools["d2_loadgen"], "--anon-mib", str(args.arm_anon_mib),
                 "--file-mib", str(args.arm_file_mib), "--workdir",
                 os.path.join(workdir, "load-" + arm),
                 "--duration-s", str(total_s), "--interval-s", "1",
                 "--report", reports[arm]], cgs[arm])

        # Latency probes live INSIDE the measured cgroups (method upgrade 2).
        for arm in ("control", "a", "b"):
            lat_reports[arm] = os.path.join(workdir, "lat-%s.jsonl" % arm)
            procs["lat-" + arm] = spawn_into_cgroup(
                [tools["d2_latprobe"], hotfiles[arm], str(total_s), "5",
                 lat_reports[arm]], cgs[arm])

        log("level %s: cgroups live at %s (pressure %d MiB / %ds)"
            % (level_name, parent, press_mib, press_interval))

        timeline = Timeline(cgs, interval_s=0.2)
        timeline.start()
        time.sleep(args.ramp_s)

        # Adaptive ramp: rounds start only when each arm's file charge has
        # stabilised (<=2% drift over 2 s), so the fill phase is over and
        # the steady working set is what the rounds measure. Hard cap 60 s.
        stabilize_deadline = time.monotonic() + 60
        while time.monotonic() < stabilize_deadline:
            charges = {}
            stable = True
            for arm in ("control", "a", "b"):
                s1 = read_stat(os.path.join(cgs[arm], "memory.stat"))
                time.sleep(1.0)
                s2 = read_stat(os.path.join(cgs[arm], "memory.stat"))
                f1 = (s1 or {}).get("file")
                f2 = (s2 or {}).get("file")
                charges[arm] = (f1, f2)
                if f1 is None or f2 is None or f2 <= 0 \
                        or abs((f1 or 0) - f2) / f2 > 0.02:
                    stable = False
            if stable:
                break
        log("level %s: ramp done (stable file charge: %s)"
            % (level_name, {k: "%d->%d" % v for k, v in charges.items()}))

        def arm_snapshot(cg):
            stat = read_stat(os.path.join(cg, "memory.stat"))
            events = read_stat(os.path.join(cg, "memory.events"))
            readable = bool(stat) and stat.get("file") is not None \
                and stat.get("anon") is not None
            return stat, events, readable

        rounds = []
        last_arm_rec = {"control": None, "a": None, "b": None}
        for r in range(args.rounds):
            # Rotate the arm order across rounds; control anchors the start
            # of each round (method upgrade 1: interleave + randomise).
            orders = [("control", "a", "b"), ("control", "b", "a")]
            order = orders[r % len(orders)]
            round_start_ms = time.monotonic_ns() // 1_000_000
            rec = {"level": level_name, "round": r, "order": list(order),
                   "arms": {}}
            for arm in order:
                cg = cgs[arm]
                pre_stat, pre_events, pre_ok = arm_snapshot(cg)
                pre_ms = time.monotonic_ns() // 1_000_000
                runner_rec = None
                if arm in ("a", "b"):
                    argv = runner_argv(arm, tools, args.budget_mib * MIB)
                    argv[1] = cg
                    proc = run(argv)
                    runner_rec = parse_runner_output(proc.stdout)
                    runner_rec.update({"exit": proc.returncode, "argv": argv,
                                       "stderr_tail": proc.stderr[-500:]})
                post_ms = time.monotonic_ns() // 1_000_000
                post_stat, post_events, post_ok = arm_snapshot(cg)
                arm_rec = {
                    "stats_readable": pre_ok and post_ok,
                    "pre": {"file": pre_stat.get("file") if pre_stat else None,
                            "anon": pre_stat.get("anon") if pre_stat else None,
                            "workingset_refault_file":
                                pre_stat.get("workingset_refault_file")
                                if pre_stat else None},
                    "post": {"file": post_stat.get("file") if post_stat else None,
                             "anon": post_stat.get("anon") if post_stat else None,
                             "workingset_refault_file":
                                 post_stat.get("workingset_refault_file")
                                 if post_stat else None},
                    "runner": runner_rec,
                }
                if pre_stat and post_stat and pre_ok and post_ok:
                    arm_rec["file_moved_bytes"] = (
                        pre_stat.get("file", 0) - post_stat.get("file", 0))
                    arm_rec["anon_moved_bytes"] = (
                        pre_stat.get("anon", 0) - post_stat.get("anon", 0))
                    arm_rec["refault_file_pages"] = (
                        (post_stat.get("workingset_refault_file") or 0)
                        - (pre_stat.get("workingset_refault_file") or 0))
                if pre_events or post_events:
                    arm_rec["oom_kill_events"] = max(
                        (pre_events or {}).get("oom_kill", 0),
                        (post_events or {}).get("oom_kill", 0))
                    if arm_rec["oom_kill_events"]:
                        oom_kill_seen = True
                if last_arm_rec[arm] is not None:
                    # Retention, self-relative: how much of the previous
                    # round's movement is still gone when this round starts.
                    prev = last_arm_rec[arm]
                    if prev.get("post") and prev["post"].get("file") is not None \
                            and arm_rec["post"].get("file") is not None:
                        prev["file_retention_bytes"] = (
                            prev["post"]["file"] - arm_rec["post"]["file"])
                last_arm_rec[arm] = arm_rec
                rec["arms"][arm] = arm_rec
                time.sleep(args.round_pace_s)
            round_end_ms = time.monotonic_ns() // 1_000_000
            window = [row for row in timeline.rows
                      if round_start_ms <= row["t_mono_ms"] <= round_end_ms
                      and row.get("psi_memory_some_avg10") is not None]
            rec["ambient_psi_mem_some"] = (
                sum(row["psi_memory_some_avg10"] for row in window)
                / len(window)) if window else None
            rec["ambient_psi_cpu_some_avg10"] = (
                sum(row["psi_cpu_some_avg10"] for row in window
                    if row.get("psi_cpu_some_avg10") is not None)
                / max(1, len([row for row in window
                              if row.get("psi_cpu_some_avg10") is not None])))
            rec["window_ms"] = {"start": round_start_ms,
                                "end": round_end_ms}
            rounds.append(rec)
            log("level %s round %d: order=%s ambient_psi=%.2f%% "
                "A file_moved=%s B file_moved=%s"
                % (level_name, r, order, rec.get("ambient_psi_mem_some") or -1,
                   (rec["arms"].get("a") or {}).get("file_moved_bytes"),
                   (rec["arms"].get("b") or {}).get("file_moved_bytes")))

        # Tail retention on the last movement of each reclaim arm.
        tail = {}
        for mark in (30, args.retention_tail_s):
            if mark > args.retention_tail_s:
                continue
            deadline = time.monotonic_ns() // 1_000_000 + mark * 1000
            while time.monotonic_ns() // 1_000_000 < deadline:
                time.sleep(0.5)
            snap = {}
            for arm in ("control", "a", "b"):
                stat, _, _ = arm_snapshot(cgs[arm])
                snap[arm] = {"file": stat.get("file") if stat else None,
                             "anon": stat.get("anon") if stat else None,
                             "workingset_refault_file":
                                 stat.get("workingset_refault_file")
                                 if stat else None}
            tail["t+%ds" % mark] = snap
            log("level %s tail t+%ds: a.file=%s b.file=%s"
                % (level_name, mark, snap["a"]["file"], snap["b"]["file"]))
        time.sleep(2)

        rows = timeline.finish()

        gap_windows = {arm: heartbeat_gap_windows(reports[arm],
                                                  start_offset_ms=level_start_ms)
                       for arm in ("control", "a", "b", "press")}
        n_rejected = apply_rejection_rules(rounds, gap_windows, oom_kill_seen)
        summary = summarize_level(level_name, rounds)
        summary["pre_registered_rejection_rules"] = list(REJECTION_RULES)
        summary["n_rounds_rejected"] = n_rejected
        summary["heartbeat_gap_windows_ms"] = gap_windows
        summary["oom_kill_seen"] = oom_kill_seen
        summary["tail_retention"] = tail
        summary["latency_probe_in_cgroup"] = {
            arm: analyze_latprobe(lat_reports[arm], rounds)
            for arm in ("control", "a", "b")}
        summary["pressure"] = {"level": level_name, "anon_mib": press_mib,
                               "interval_s": press_interval,
                               "memory_max_bytes": (press_mib + 256) * MIB,
                               "memory_max_write_note": pressure_limit_note}
        summary["arm_workload"] = {"anon_mib": args.arm_anon_mib,
                                   "file_mib": args.arm_file_mib,
                                   "budget_mib": args.budget_mib}

        write_csv(rows, os.path.join(out_level, "timeline.csv"))
        with open(os.path.join(out_level, "rounds.json"), "w") as fh:
            json.dump({"schema": "d2.interleaved.rounds.v1",
                       "pre_registered_rejection_rules": list(REJECTION_RULES),
                       "rounds": rounds}, fh, indent=1)
        with open(os.path.join(out_level, "summary.json"), "w") as fh:
            json.dump({"schema": "d2.interleaved.summary.v1",
                       "semantic_warning": mc.SEMANTIC_WARNING,
                       **summary}, fh, indent=1)
        for arm in ("control", "a", "b", "press"):
            src = reports[arm]
            if os.path.exists(src):
                shutil.copy(src, os.path.join(out_level, os.path.basename(src)))
        for arm in ("control", "a", "b"):
            if os.path.exists(lat_reports[arm]):
                shutil.copy(lat_reports[arm],
                            os.path.join(out_level, os.path.basename(lat_reports[arm])))
        log("level %s done: %d rounds, %d rejected"
            % (level_name, len(rounds), n_rejected))
        return summary
    finally:
        for proc in procs.values():
            if proc.poll() is None:
                proc.terminate()
        time.sleep(1)
        for proc in procs.values():
            if proc.poll() is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
        for proc in procs.values():
            try:
                proc.communicate(timeout=10)
            except Exception:
                pass
        shutil.rmtree(workdir, ignore_errors=True)
        for name in ("b", "a", "control", "press"):
            try:
                os.rmdir(cgs[name])
            except OSError:
                pass
        try:
            os.rmdir(parent)
        except OSError:
            pass


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True)
    parser.add_argument("--rounds", type=int, default=6)
    parser.add_argument("--budget-mib", type=int, default=256)
    parser.add_argument("--arm-anon-mib", type=int, default=512)
    parser.add_argument("--arm-file-mib", type=int, default=512)
    parser.add_argument("--levels", default="low,medium,high")
    parser.add_argument("--ramp-s", type=int, default=10)
    parser.add_argument("--round-pace-s", type=float, default=2.0)
    parser.add_argument("--retention-tail-s", type=int, default=60)
    args = parser.parse_args()

    for level in args.levels.split(","):
        if level.strip() not in PRESSURE_LEVELS:
            parser.error("unknown level %r (choose from %s)"
                         % (level, sorted(PRESSURE_LEVELS)))

    out_dir = os.path.abspath(args.out)
    os.makedirs(out_dir, exist_ok=True)
    tools = build_tools(out_dir)

    summaries = []
    for level in [lv.strip() for lv in args.levels.split(",") if lv.strip()]:
        out_level = os.path.join(out_dir, level)
        os.makedirs(out_level, exist_ok=True)
        try:
            summaries.append(run_level(level, tools, args, out_level))
        except Exception as exc:
            log("level %s FAILED: %r" % (level, exc))
            summaries.append({"level": level, "error": repr(exc)})
        time.sleep(5)  # cool-down between levels

    overall = {
        "schema": "d2.interleaved.overall.v1",
        "method": {
            "design": "interleaved paired A/B/C, arm order rotated, "
                      "concurrent scopes, controlled pressure levels",
            "primary_endpoint": "per-arm cgroup memory.stat file delta "
                                "(self-relative), in-cgroup latency probe",
            "rejection_rules": list(REJECTION_RULES),
            "psi_strata_percent": [list(s) for s in PSI_STRATA],
            "statistical_note": "median/IQR over rounds; PSI adjustment is a "
                                "simple linear detrend, not a causal model",
            "semantic_warning": mc.SEMANTIC_WARNING,
        },
        "levels": summaries,
    }
    with open(os.path.join(out_dir, "overall.json"), "w") as fh:
        json.dump(overall, fh, indent=1)
    log("overall written to %s" % os.path.join(out_dir, "overall.json"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
