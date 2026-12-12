#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""D2 comparable reclaim experiment: control vs file-first vs adaptive.

Runs the SAME self-built workload three times, each inside its own throwaway
systemd --user scope (never a user-app cgroup, never the whole machine), and
measures honestly what each strategy did:

  control - same load, no reclaim at all
  a       - file-first scoped reclaim (mr_bal_reclaim_run, shipped backend):
            fixed 32 MiB batches, swappiness=0, up to the budget
  b       - pressure-adaptive reclaim (mr_bal_reclaim_run_adaptive):
            batches start at 8 MiB and shrink under PSI rise; stop signals
            are PSI some ceiling, per-step refault delta, per-step yield

Both reclaim arms go through tests/d2_strategy_runner, which calls the real
shipped C backends - the experiment cannot drift from production code.

The measured chain, per arm: baseline -> requested bytes -> kernel answer
(errno per batch) -> scoped memory.stat deltas (what actually moved) ->
retention of that movement at +30/60/120 s -> PSI -> refault deltas ->
ZRAM/disk-swap cost -> foreground latency proxy (d2_latprobe) -> load
process liveness (heartbeat gaps).

Reported distinctions (hard rules):
  - requested != accepted != moved; each is reported separately;
  - "retained" is the scoped file charge staying down, not MemAvailable;
  - refault deltas are costs, reported beside any gain;
  - MemAvailable is context only and never a release count.

Safety: every write this script makes to the system is (1) creating its own
scope via systemd-run --user, (2) memory.reclaim writes inside that scope,
(3) unlinking its own workdir files. No root, no sudo, no global state, no
other process touched.

Usage:
  d2_reclaim_experiment.py --out artifacts/d2-runs/<ts> [--arms control,a,b]
      [--anon-mib 512] [--file-mib 512] [--budget-mib 256]
      [--retention-s 120] [--ramp-s 12]
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import statistics
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__))))
import mem_composition as mc  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIB = 1024 * 1024

# Strategy knobs. A mirrors the shipped defaults (mr_bal_run_config_for_
# budget batch = 32 MiB). B: small start, PSI ceiling 10% some-rate (baseline
# on this host measured 1.5-3.3%), shrink on +3pp rise over round start,
# refault stop at 32 MiB per step, yield floor 20% of the batch.
STRATEGY_A = {"batch": 32 * MIB, "max_batches": 4096}
STRATEGY_B = {
    "start": 8 * MIB, "min": 1 * MIB, "max_batches": 512,
    "psi_stop": 1000, "psi_rise": 300,
    "refault_pages": (32 * MIB) // 4096, "min_yield": 2000,
}


def log(msg):
    print("[d2 %s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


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


def user_scope_root():
    return "/sys/fs/cgroup/user.slice/user-%d.slice/user@%d.service" % (
        os.getuid(), os.getuid())


def sample_once(cgroup_path):
    snap = mc.snapshot(cgroup_path)
    cg = snap.get("cgroup") or {}
    stat = cg.get("memory_stat") or {}
    row = {
        "t_mono_ms": time.monotonic_ns() // 1_000_000,
        "wall_s": time.time(),
        "mem_available": (snap.get("meminfo") or {}).get("MemAvailable"),
        "mem_cached": (snap.get("meminfo") or {}).get("Cached"),
        "psi_mem_some_avg10": ((snap.get("psi_memory") or {}).get("some")
                               or {}).get("avg10"),
        "psi_mem_full_avg10": ((snap.get("psi_memory") or {}).get("full")
                               or {}).get("avg10"),
        "psi_cpu_some_avg10": ((snap.get("psi_cpu") or {}).get("some")
                               or {}).get("avg10"),
        "psi_io_some_avg10": ((snap.get("psi_io") or {}).get("some")
                              or {}).get("avg10"),
        "cg_memory_current": cg.get("memory_current"),
        "cg_anon": stat.get("anon"),
        "cg_file": stat.get("file"),
        "cg_inactive_file": stat.get("inactive_file"),
        "cg_active_file": stat.get("active_file"),
        "cg_refault_file_pages": stat.get("workingset_refault_file"),
        "cg_refault_anon_pages": stat.get("workingset_refault_anon"),
        "cg_pgactivate_pages": stat.get("pgactivate"),
        "pswpin_pages": (snap.get("vmstat") or {}).get("pswpin_pages"),
        "pswpout_pages": (snap.get("vmstat") or {}).get("pswpout_pages"),
        "zram_mem_used": (snap.get("zram") or {}).get("mem_used_total"),
        "zram_orig": (snap.get("zram") or {}).get("orig_data_size"),
        "zram_compr_ratio": (snap.get("zram") or {}).get("compr_ratio"),
        "swap_disk_used": sum(
            r["used_bytes"] for r in (snap.get("swap_devices") or [])
            if r.get("type") in ("file", "partition")),
        "swap_zram_used": sum(
            r["used_bytes"] for r in (snap.get("swap_devices") or [])
            if r.get("type") == "partition"),
    }
    return snap, row


class Sampler:
    """Background sampler; the action phase tightens the interval."""

    def __init__(self, cgroup_path, interval_s):
        self.cgroup = cgroup_path
        self.interval = interval_s
        self.rows = []
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def _loop(self):
        while not self.stop.is_set():
            try:
                _, row = sample_once(self.cgroup)
            except Exception as exc:  # never kill the run over one sample
                row = {"t_mono_ms": time.monotonic_ns() // 1_000_000,
                       "error": repr(exc)}
            self.rows.append(row)
            self.stop.wait(self.interval)

    def start(self):
        self.thread.start()

    def tighten(self, interval_s):
        self.interval = interval_s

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


def parse_kv(text):
    out = {}
    for line in text.splitlines():
        key, _, value = line.partition("=")
        out[key] = value
    return out


def liveness(report_path, max_gap_s):
    """Heartbeat gaps are the liveness evidence. Returns dict; a gap over the
    limit means the load process was stalled that long."""
    if not os.path.exists(report_path):
        return {"ok": False, "reason": "no report"}
    stamps = []
    with open(report_path) as fh:
        for line in fh:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            stamps.append((entry.get("t_mono_ms", 0),
                           entry.get("phase", "?")))
    if len(stamps) < 2:
        return {"ok": False, "reason": "too few heartbeats", "count": len(stamps)}
    gaps = [stamps[i + 1][0] - stamps[i][0] for i in range(len(stamps) - 1)]
    max_gap = max(gaps) if gaps else 0
    return {
        "ok": max_gap <= max_gap_s * 1000,
        "heartbeats": len(stamps),
        "max_gap_ms": max_gap,
        "max_gap_limit_ms": max_gap_s * 1000,
        "phases_seen": sorted(set(p for _, p in stamps)),
    }


def latprobe_windows(path):
    windows = []
    if not os.path.exists(path):
        return windows
    with open(path) as fh:
        for line in fh:
            try:
                windows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return windows


def window_stats(windows, t_from_ms, t_to_ms):
    picked = [w for w in windows
              if t_from_ms <= w.get("t_mono_ms", -1) < t_to_ms]
    if not picked:
        return None
    p99 = [w["p99_us"] for w in picked]
    p50 = [w["p50_us"] for w in picked]
    return {"windows": len(picked),
            "p50_us_median": int(statistics.median(p50)),
            "p99_us_median": int(statistics.median(p99)),
            "p99_us_max": max(p99)}


def run_arm(arm, tools, args, out_arm):
    """One arm: own scope, own load, own samples. Returns the run record."""
    workdir = os.path.join(os.path.expanduser("~"),
                           "d2-workdir", arm)
    shutil.rmtree(workdir, ignore_errors=True)
    os.makedirs(workdir, exist_ok=True)

    # Hot file for the latency probe: small, random, page-cache resident,
    # outside the scope (it models foreground activity, not the load).
    hotfile = os.path.join(workdir, "hotfile.bin")
    with open(hotfile, "wb") as fh:
        fh.write(os.urandom(4 * MIB))
    os.sync()

    total_s = args.ramp_s + args.action_s + args.retention_s + 15
    unit = "d2exp-%s-%d" % (arm, int(time.time()))
    loadgen_report = os.path.join(workdir, "loadgen.jsonl")
    lat_report = os.path.join(workdir, "lat.jsonl")

    log("arm %s: launching scoped load (%.0fs total)" % (arm, total_s))
    scope_proc = subprocess.Popen(
        ["systemd-run", "--user", "--unit=%s" % unit, "--scope",
         tools["d2_loadgen"],
         "--anon-mib", str(args.anon_mib), "--file-mib", str(args.file_mib),
         "--workdir", workdir, "--duration-s", str(total_s),
         "--interval-s", "1", "--report", loadgen_report],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    cgroup = os.path.join(user_scope_root(), "app.slice", unit + ".scope")

    deadline = time.time() + 20
    while not os.path.isdir(cgroup):
        if time.time() > deadline or scope_proc.poll() is not None:
            out, _ = scope_proc.communicate(timeout=10)
            raise RuntimeError("scope never appeared: %s / %s"
                               % (cgroup, out))
        time.sleep(0.2)
    log("arm %s: scope live at %s" % (arm, cgroup))

    lat_proc = subprocess.Popen(
        [tools["d2_latprobe"], hotfile, str(total_s + 2), "5", lat_report],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    sampler = Sampler(cgroup, interval_s=2.0)
    sampler.start()

    # Ramp: wait for the steady phase and a stable charge.
    ramp_end = time.time() + args.ramp_s
    while time.time() < ramp_end:
        if scope_proc.poll() is not None:
            raise RuntimeError("loadgen exited during ramp")
        time.sleep(1)
    base1, _ = sample_once(cgroup)
    time.sleep(2)
    base2, _ = sample_once(cgroup)
    base_stat = base2.get("cgroup", {}).get("memory_stat") or {}
    log("arm %s: baseline charge anon=%.1fMiB file=%.1fMiB"
        % (arm, (base_stat.get("anon") or 0) / MIB,
           (base_stat.get("file") or 0) / MIB))

    action_start_ms = time.monotonic_ns() // 1_000_000
    sampler.tighten(0.5)
    runner_record = {"arm": arm, "kind": "none"}
    if arm == "control":
        time.sleep(args.action_s)
        runner_record["note"] = "no reclaim issued (control)"
    else:
        if arm == "a":
            cmd = [tools["d2_strategy_runner"], cgroup, "a",
                   str(args.budget_mib * MIB), str(STRATEGY_A["batch"]),
                   str(STRATEGY_A["max_batches"])]
        else:
            b = STRATEGY_B
            cmd = [tools["d2_strategy_runner"], cgroup, "b",
                   str(args.budget_mib * MIB), str(b["start"]), str(b["min"]),
                   str(b["max_batches"]), str(b["psi_stop"]),
                   str(b["psi_rise"]), str(b["refault_pages"]),
                   str(b["min_yield"])]
        proc = run(cmd)
        with open(os.path.join(out_arm, "runner.txt"), "w") as fh:
            fh.write("$ " + " ".join(cmd) + "\n" + proc.stdout + proc.stderr)
        runner_record = parse_kv(proc.stdout)
        runner_record.update({"arm": arm, "kind": "reclaim",
                              "argv": cmd})
        log("arm %s: runner: status=%s stop=%s requested=%s accepted=%s"
            % (arm, runner_record.get("status"), runner_record.get("stop"),
               runner_record.get("requested"), runner_record.get("accepted")))

    action_end_ms = time.monotonic_ns() // 1_000_000
    # Attribute the reclaim window by the runner's own duration, not the
    # wall clock: a strategy-A run of 50 ms would otherwise fall between two
    # 5 s latency windows and vanish from the report.
    duration_ms = int(runner_record.get("duration_ms", "0") or 0)
    if arm != "control" and duration_ms > 0:
        action_start_ms = max(action_start_ms, action_end_ms - duration_ms)
    post, _ = sample_once(cgroup)
    post_stat = (post.get("cgroup") or {}).get("memory_stat") or {}
    sampler.tighten(2.0)

    # Retention samples: how much of the movement is still gone.
    retention = {}
    for mark in (30, 60, 120):
        if mark > args.retention_s:
            continue
        while time.monotonic_ns() // 1_000_000 < action_end_ms + mark * 1000:
            time.sleep(0.5)
        snap, _ = sample_once(cgroup)
        stat = (snap.get("cgroup") or {}).get("memory_stat") or {}
        retention["t+%ds" % mark] = {
            "file": stat.get("file"), "anon": stat.get("anon"),
            "refault_file_pages": stat.get("workingset_refault_file"),
            "psi_mem_some_avg10": ((snap.get("psi_memory") or {}).get("some")
                                   or {}).get("avg10"),
        }
        log("arm %s: t+%ds file=%.1fMiB anon=%.1fMiB refault_file=%s pages"
            % (arm, mark, (stat.get("file") or 0) / MIB,
               (stat.get("anon") or 0) / MIB,
               stat.get("workingset_refault_file")))

    # Let the loadgen finish; it owns the end of the window.
    remaining = total_s - (time.monotonic_ns() // 1_000_000
                           - action_start_ms) / 1000.0
    try:
        scope_proc.communicate(timeout=max(30.0, remaining + 30))
    except subprocess.TimeoutExpired:
        scope_proc.kill()
        scope_proc.communicate()
    lat_proc.terminate()
    lat_proc.communicate(timeout=10)
    rows = sampler.finish()

    live = liveness(loadgen_report, max_gap_s=10)
    windows = latprobe_windows(lat_report)
    lat_summary = {
        "baseline": window_stats(windows, 0, action_start_ms),
        "action": window_stats(windows, action_start_ms, action_end_ms),
        "post": window_stats(windows, action_end_ms, action_end_ms + 60_000),
    }

    write_csv(rows, os.path.join(out_arm, "samples.csv"))
    record = {
        "arm": arm,
        "schema": "d2.experiment.v1",
        "cgroup": cgroup,
        "workload": {"anon_mib": args.anon_mib, "file_mib": args.file_mib,
                     "budget_mib": args.budget_mib},
        "baseline": {"anon": base_stat.get("anon"),
                     "file": base_stat.get("file"),
                     "psi_mem_some_avg10": (
                         (base2.get("psi_memory") or {}).get("some")
                         or {}).get("avg10")},
        "runner": runner_record,
        "post_action": {"file": post_stat.get("file"),
                        "anon": post_stat.get("anon"),
                        "refault_file_pages":
                            post_stat.get("workingset_refault_file")},
        "deltas": {
            "file_moved_bytes":
                (base_stat.get("file") or 0) - (post_stat.get("file") or 0),
            "anon_moved_bytes":
                (base_stat.get("anon") or 0) - (post_stat.get("anon") or 0),
            "refault_file_pages":
                (post_stat.get("workingset_refault_file") or 0)
                - (base_stat.get("workingset_refault_file") or 0),
        },
        "retention": retention,
        "latency_proxy": lat_summary,
        "load_liveness": live,
        "loadgen_exit": scope_proc.returncode,
        "semantic_warning": mc.SEMANTIC_WARNING,
    }
    with open(os.path.join(out_arm, "run.json"), "w") as fh:
        json.dump(record, fh, indent=1)
    for name in ("loadgen.jsonl", "lat.jsonl"):
        src = os.path.join(workdir, name)
        if os.path.exists(src):
            shutil.copy(src, os.path.join(out_arm, name))
    # The workload file is up to 512 MiB; only the reports are evidence.
    shutil.rmtree(workdir, ignore_errors=True)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True)
    parser.add_argument("--arms", default="control,a,b")
    parser.add_argument("--anon-mib", type=int, default=512)
    parser.add_argument("--file-mib", type=int, default=512)
    parser.add_argument("--budget-mib", type=int, default=256)
    parser.add_argument("--retention-s", type=int, default=120)
    parser.add_argument("--ramp-s", type=int, default=12)
    parser.add_argument("--action-s", type=int, default=5)
    args = parser.parse_args()

    out_dir = os.path.abspath(args.out)
    os.makedirs(out_dir, exist_ok=True)
    tools = build_tools(out_dir)

    records = []
    for arm in [a.strip() for a in args.arms.split(",") if a.strip()]:
        out_arm = os.path.join(out_dir, arm)
        os.makedirs(out_arm, exist_ok=True)
        try:
            records.append(run_arm(arm, tools, args, out_arm))
        except Exception as exc:
            log("arm %s FAILED: %r" % (arm, exc))
            records.append({"arm": arm, "error": repr(exc)})
        # Cool-down so arms do not bleed into each other.
        time.sleep(5)

    with open(os.path.join(out_dir, "compare.json"), "w") as fh:
        json.dump({"schema": "d2.compare.v1", "runs": records,
                   "semantic_warning": mc.SEMANTIC_WARNING}, fh, indent=1)
    log("compare written to %s" % os.path.join(out_dir, "compare.json"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
