#!/usr/bin/env python3
"""R19-C real-host effect experiment: protocol, preflight, analysis and guarded run.

Protocol summary:
  - runs on the current real machine inside the user's delegated cgroup v2
    subtree, using a bounded synthetic workload scope and the product's
    existing per-scope file reclaim path;
  - arms: control (no cleanup), quick (file-only product Quick), smart
    (file-only product Smart with R19-B.1 candidate scoring);
  - randomized balanced blocks, at least 10 blocks, each block runs every arm
    exactly once in a seeded order;
  - observations at T0 (before action), T1 (after action), +30s, +60s, +300s
    on host, scope and workload; all windows carry monotonic start/end and
    sample count; incomplete windows are unknown;
  - primary analysis: control-adjusted difference-in-differences for host
    MemAvailable at T1/30/60/300, with mean/median/stdev/95% CI and retained
    invalid/anomalous blocks;
  - safety: in real-host mode host-wide PSI, refault and swap I/O are
    recorded and evaluated as control-adjusted descriptive outcomes instead
    of runtime aborts; scope-local refault, workload latency/errors and the
    host MemAvailable hard floor remain real-time safety gates; a single
    experiment never claims sustained benefit or universal performance
    improvement.

Safety: --plan, --preflight, --dry-run and --analyze are read-only and never
start a workload, write a cgroup or touch swap/ZRAM.  --run refuses unless
preflight is unblocked, --owner-approved is passed, and explicit
--out/--workroot/--commit are given.
"""
import argparse
import csv
import hashlib
import json
import math
import os
import pathlib
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
MIB = 1024 * 1024
GIB = 1024 * MIB
sys.path.insert(0, str(SCRIPTS))
import r12_anon_experiment as r12  # noqa: E402

ARMS = ("control", "quick", "smart")
POST_LABELS = ("t1", "30", "60", "300")
SAMPLE_KEYS = ("t0",) + POST_LABELS
T_CRIT = {
    1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447,
    7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228, 11: 2.201, 12: 2.179,
    13: 2.160, 14: 2.145, 15: 2.131, 16: 2.120, 17: 2.110, 18: 2.101,
    19: 2.093, 20: 2.086, 21: 2.080, 22: 2.074, 23: 2.069, 24: 2.064,
    25: 2.060, 26: 2.056, 27: 2.052, 28: 2.048, 29: 2.045, 30: 2.042,
}

METRICS = (
    "mem_available_delta",
    "mem_free_delta",
    "cached_delta",
    "anon_pages_delta",
    "psi_some_avg10_delta",
    "psi_full_avg10_delta",
    "psi_some_total_delta",
    "psi_full_total_delta",
    "refault_file_pages_per_s",
    "refault_anon_pages_per_s",
    "pswpin_pages_per_s",
    "pswpout_pages_per_s",
    "scope_file_delta",
    "scope_inactive_file_delta",
    "scope_active_file_delta",
    "scope_current_delta",
    "scope_swap_current_delta",
    "scope_workingset_refault_file_delta",
    "swap_used_delta",
    "zram_used_delta",
    "zram_orig_delta",
    "zram_compr_delta",
    "workload_p95_ms_delta",
    "workload_p99_ms_delta",
    "workload_errors_delta",
)

SAFETY_METRICS = (
    "psi_some_avg10_delta",
    "psi_full_avg10_delta",
    "refault_file_pages_per_s",
    "refault_anon_pages_per_s",
    "pswpin_pages_per_s",
    "pswpout_pages_per_s",
    "workload_p95_ms_delta",
    "workload_errors_delta",
)

DEFAULT_CFG = {
    "required_blocks": 10,
    "min_mem_available_benefit_bytes": 8 * MIB,
    "min_scope_file_reduction_bytes": 8 * MIB,
    "max_psi_some_avg10": 10.0,
    "max_psi_full_avg10": 5.0,
    "max_psi_some_avg10_increase": 1.0,
    "max_psi_full_avg10_increase": 1.0,
    "max_refault_file_pages_per_s": 64.0,
    "max_refault_anon_pages_per_s": 64.0,
    "scope_refault_min_window_s": 5.0,
    "max_swap_pages_per_s": 2000.0,
    "max_workload_p95_increase_ms": 5.0,
    "max_workload_p95_increase_fraction": 0.10,
    "max_workload_errors": 0,
    "min_host_mem_available_bytes": 512 * MIB,
    "poll_interval_s": 0.5,
}

PROTECTED_WORKLOAD_TOKENS = (
    "hyprland", "waybar", "swaync", "mako", "dunst", "pipewire",
    "wireplumber", "pulseaudio", "pipewire-pulse", "xdg-desktop-portal",
    "gnome-shell", "plasmashell", "kwin", "xwayland", "dbus-daemon",
    "systemd", "capy", "dsh", "mrl", "memreduct", "sway", "i3",
    "xfce4-panel", "lxqt-panel", "polkit", "gvfs", "tracker",
    "kded", "ksmserver", "gnome-session", "mpv", "vlc", "ffplay",
    "obs", "gstreamer", "spotify", "rhythmbox", "totem", "celluloid",
    "audacious", "cmus", "pavucontrol", "alsamixer",
)

CLI_FATAL_STOPS = {
    "refault", "pressure_worse", "swap_io", "psi_rose", "zram_unhealthy",
    "disk_swap_active", "error", "cancelled", "telemetry_missing",
    "no_progress", "identity_changed", "write_error", "short_write",
    "zram_cost", "eagain_ask_unmet", "eagain_partial_reclaimed",
    "eagain_unverifiable",
}
CLI_REFUSED_STOPS = {
    "refused", "not_delegated", "wrong_owner", "scope_gone",
    "scope_permission", "scope_open_failed", "busy", "pressure_baseline",
    "no_target", "no_anon", "no_cold_pages",
}


def merge_cfg(cfg=None):
    out = dict(DEFAULT_CFG)
    if cfg:
        out.update(cfg)
    return out


def read_meminfo():
    out = {}
    try:
        with open("/proc/meminfo", encoding="ascii") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2 and parts[0].endswith(":"):
                    try:
                        out[parts[0][:-1]] = int(parts[1]) * 1024
                    except ValueError:
                        pass
    except OSError:
        pass
    return out


def read_psi():
    out = {}
    try:
        with open("/proc/pressure/memory", encoding="ascii") as f:
            for line in f:
                parts = line.split()
                if parts:
                    for p in parts[1:]:
                        if "=" in p:
                            k, v = p.split("=", 1)
                            try:
                                out[f"{parts[0]}_{k}"] = float(v)
                            except ValueError:
                                pass
    except OSError:
        pass
    return out


def disk_free_bytes(path="/"):
    try:
        st = os.statvfs(path)
        return st.f_bavail * st.f_frsize
    except OSError:
        return None


def cgroup_v2_available():
    return os.path.exists("/sys/fs/cgroup/cgroup.controllers")


def delegated_memory_cgroup():
    """Check the current user's delegated app.slice has memory available."""
    uid = os.getuid()
    candidates = [
        pathlib.Path("/sys/fs/cgroup/user.slice") /
        f"user-{uid}.slice" / f"user@{uid}.service" / "app.slice",
        pathlib.Path("/sys/fs/cgroup/user.slice") /
        f"user-{uid}.slice" / f"user@{uid}.service",
    ]
    for path in candidates:
        controllers = path / "cgroup.controllers"
        subtree = path / "cgroup.subtree_control"
        try:
            ctrl = controllers.read_text(encoding="ascii").split()
            sub = subtree.read_text(encoding="ascii").split()
        except OSError:
            continue
        if "memory" in ctrl and os.access(subtree, os.W_OK):
            return {
                "available": True,
                "path": str(path),
                "controllers": ctrl,
                "subtree_control": sub,
            }
    return {"available": False, "path": None, "controllers": [],
            "subtree_control": []}


def preflight(workroot=None, fixture_bytes=0):
    mem = read_meminfo()
    disk = disk_free_bytes("/")
    psi = read_psi()
    delegated = delegated_memory_cgroup()
    staging = _select_staging_base(workroot, 2 * GIB)
    reasons = []
    warnings = []
    fixture_bytes = max(0, int(fixture_bytes or 0))
    hard_floor = DEFAULT_CFG["min_host_mem_available_bytes"]
    if not cgroup_v2_available():
        reasons.append("no_cgroup_v2")
    if not delegated["available"]:
        reasons.append("no_delegated_memory_cgroup")
    mem_total = mem.get("MemTotal")
    mem_avail = mem.get("MemAvailable")
    if mem_total is None or mem_total < 2 * GIB:
        reasons.append("host_mem_total_below_2gib")
    if mem_avail is None or mem_avail < hard_floor:
        reasons.append("host_mem_available_below_hard_floor")
    elif fixture_bytes > 0 and mem_avail < hard_floor + fixture_bytes:
        reasons.append("host_mem_available_below_fixture_headroom")
    elif mem_avail < 1 * GIB:
        warnings.append("host_mem_available_below_1gib")
    if disk is None or disk < 2 * GIB:
        reasons.append("host_disk_free_below_2gib")
    if not staging["base"]:
        if staging["reason"] == "host_staging_disk_free_below_min":
            reasons.append("host_staging_disk_free_below_2gib")
        else:
            reasons.append("no_neutral_non_tmpfs_staging_path")
    if psi.get("some_avg10", 0.0) > 10.0:
        warnings.append("host_psi_high")
    if not shutil.which("systemd-run"):
        reasons.append("no_systemd_run")
    if not shutil.which("systemctl"):
        reasons.append("no_systemctl")
    return {
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "read_only": True,
        "blocked": bool(reasons),
        "reasons": reasons,
        "warnings": warnings,
        "execution_environment": "real_host",
        "host_background_policy": "recorded_and_control_adjusted_not_a_blocking_gate",
        "host": {
            "kernel_release": os.uname().release,
            "mem_total_bytes": mem_total,
            "mem_available_bytes": mem_avail,
            "disk_free_bytes": disk,
            "cpu_count": os.cpu_count(),
            "psi": psi,
        },
        "local_capacity": {
            "cgroup_v2": cgroup_v2_available(),
            "delegated_memory_cgroup": delegated,
            "staging": staging,
            "systemd_run": bool(shutil.which("systemd-run")),
            "systemctl": bool(shutil.which("systemctl")),
        },
        "safety": {
            "workload_scope": "user-delegated cgroup v2 app.slice",
            "max_budget_mib": 128,
            "no_anon": True,
            "no_drop_caches": True,
            "no_swap_zram_changes": True,
            "stop_on_safety_gate": True,
            "host_background_policy": "recorded_and_control_adjusted_not_a_blocking_gate",
        },
        "note": "Read-only preflight on the current real host; no workload "
                "was run, no cgroup was written and no swap/ZRAM setting was "
                "changed.",
    }


def make_plan(seed=20261229, blocks=10, arms=ARMS, samples_s=(0, 30, 60, 300),
              cold_mib=256, hot_mib=16, anon_mib=64, budget_mib=128,
              max_batches=8, age_s=5.0, cfg=None, pilot=False):
    if blocks < 1:
        raise ValueError("blocks must be >= 1")
    arms = list(arms)
    if "control" not in arms or len(set(arms)) != len(arms):
        raise ValueError("arms must be unique and include control")
    if cold_mib < 1 or hot_mib < 1 or anon_mib < 0:
        raise ValueError("invalid fixture sizes")
    if budget_mib < 1 or max_batches < 1 or age_s < 0:
        raise ValueError("invalid action/age settings")
    rng = random.Random(seed)
    order = []
    for _ in range(blocks):
        perm = list(arms)
        rng.shuffle(perm)
        order.append(perm)
    return {
        "protocol_version": "R19-C-v1-pilot" if pilot else "R19-C-v1",
        "execution_environment": "real_host",
        "pilot": bool(pilot),
        "design": "randomized balanced blocks: every block contains each arm "
                  "exactly once; within-block order shuffled by recorded seed",
        "seed": seed,
        "blocks": blocks,
        "arms": arms,
        "order": order,
        "samples_s": list(samples_s),
        "sample_keys": list(SAMPLE_KEYS),
        "post_action_labels": list(POST_LABELS),
        "fixture": {
            "cold_mib": cold_mib,
            "hot_mib": hot_mib,
            "anon_mib": anon_mib,
            "cold_cold_mode": "madv-cold",
            "hot_mlock": True,
            "workload_script": "scripts/r19c_workload.py",
            "age_s": age_s,
        },
        "action": {
            "quick": "memreduct-cli --clean --mode quick --no-anon --scope "
                     "<workload-scope> --target-available "
                     "<t0_mem_available + budget_bytes> --max-request <budget> "
                     "--max-batches <max-batches> --json",
            "smart": "memreduct-cli --clean --mode smart --no-anon --scope "
                     "<workload-scope> --target-available "
                     "<t0_mem_available + budget_bytes> --max-request <budget> "
                     "--max-batches <max-batches> --json",
            "control": "no cleanup; same workload and observation schedule",
            "budget_mib": budget_mib,
            "max_batches": max_batches,
            "target_rule": "explicit --target-available = max(T0 "
                           "MemAvailable, action-time MemAvailable) + "
                           "budget_bytes, with one retry on zero-action "
                           "target_met from a host-background jump; "
                           "capacity-appropriate on the real host and avoids "
                           "Smart's 9 GiB used default; never increases "
                           "budget or relaxes protection gates",
            "no_anon": True,
            "no_drop_caches": True,
            "no_swap_zram_changes": True,
        },
        "analysis_config": merge_cfg(cfg),
        "host_background_policy": "recorded_and_control_adjusted_not_a_blocking_gate",
        "primary_metric": "mem_available_delta",
        "timepoint_rule": "T0 before action; T1 after action; +30/+60/+300 "
                          "seconds after T1; all windows record monotonic "
                          "start/end and sample count",
        "acceptance": {
            "required_blocks": merge_cfg(cfg)["required_blocks"],
            "benefit": "control-adjusted MemAvailable mean >= "
                       "min_mem_available_benefit_bytes and 95% CI low > 0 "
                       "at T1; 30/60/300 reported separately",
            "safety": "real-host: no scope-local refault, workload latency/error or host MemAvailable hard-floor gate violation; host-wide PSI/refault/swap recorded and control-adjusted",
            "inconclusive": "incomplete blocks/windows/observations or "
                            "benefit cannot be distinguished from natural drift",
            "fail": "any safety gate violation or explicit protocol failure",
        },
        "safety_boundaries": [
            "current real host inside the user's delegated cgroup v2 app.slice",
            "only existing bounded per-scope file reclaim path; no global drop_caches",
            "no swapoff, ZRAM creation/removal/resize, swappiness/priority/mem_limit changes",
            "no system PAGEOUT, no anon expansion, no kill/freeze/inject, no root helper/daemon",
            "stop on any safety gate; never chase an 8-9 GiB used-memory target",
            "missing/invalid observations remain unknown; never fabricate data",
        ],
        "owner_approval_required": [
            "running a real reclaim effect experiment on the current host",
        ],
        "claims": {
            "sustained_benefit": False,
            "performance_improvement": False,
        },
    }


def _num(obj, *path):
    cur = obj
    for key in path:
        if not isinstance(cur, dict) or key not in cur:
            return None
        cur = cur[key]
    if isinstance(cur, bool) or not isinstance(cur, (int, float)):
        return None
    if isinstance(cur, float) and (math.isnan(cur) or math.isinf(cur)):
        return None
    return cur


def _counter_delta(base, cur):
    if base is None or cur is None or cur < base:
        return None
    return cur - base


def _gauge_delta(base, cur):
    if base is None or cur is None:
        return None
    return cur - base


def metric_value(rec, label, metric):
    samples = rec.get("samples") or {}
    base = samples.get("t0")
    sample = samples.get(label)
    if not isinstance(base, dict) or not isinstance(sample, dict):
        return None
    b_host = base.get("host") or {}
    s_host = sample.get("host") or {}
    b_scope = base.get("scope") or {}
    s_scope = sample.get("scope") or {}
    b_wl = base.get("workload") or {}
    s_wl = sample.get("workload") or {}
    elapsed = None
    b_mono = _num(base, "monotonic")
    s_mono = _num(sample, "monotonic")
    if b_mono is not None and s_mono is not None and s_mono > b_mono:
        elapsed = s_mono - b_mono
    if metric == "mem_available_delta":
        return _gauge_delta(_num(b_host, "mem_available"),
                            _num(s_host, "mem_available"))
    if metric == "mem_free_delta":
        return _gauge_delta(_num(b_host, "mem_free"),
                            _num(s_host, "mem_free"))
    if metric == "cached_delta":
        return _gauge_delta(_num(b_host, "cached"), _num(s_host, "cached"))
    if metric == "anon_pages_delta":
        return _gauge_delta(_num(b_host, "anon_pages"),
                            _num(s_host, "anon_pages"))
    if metric == "psi_some_avg10_delta":
        return _gauge_delta(_num(b_host, "psi_some_avg10"),
                            _num(s_host, "psi_some_avg10"))
    if metric == "psi_full_avg10_delta":
        return _gauge_delta(_num(b_host, "psi_full_avg10"),
                            _num(s_host, "psi_full_avg10"))
    if metric == "psi_some_total_delta":
        return _counter_delta(_num(b_host, "psi_some_total"),
                              _num(s_host, "psi_some_total"))
    if metric == "psi_full_total_delta":
        return _counter_delta(_num(b_host, "psi_full_total"),
                              _num(s_host, "psi_full_total"))
    if metric in ("refault_file_pages_per_s", "refault_anon_pages_per_s"):
        key = "refault_file" if metric.startswith("refault_file") else "refault_anon"
        d = _counter_delta(_num(b_host, key), _num(s_host, key))
        if d is None or elapsed is None or elapsed <= 0:
            return None
        return d / elapsed
    if metric in ("pswpin_pages_per_s", "pswpout_pages_per_s"):
        key = "pswpin" if metric.startswith("pswpin") else "pswpout"
        d = _counter_delta(_num(b_host, key), _num(s_host, key))
        if d is None or elapsed is None or elapsed <= 0:
            return None
        return d / elapsed
    if metric == "scope_file_delta":
        return _gauge_delta(_num(b_scope, "file"), _num(s_scope, "file"))
    if metric == "scope_inactive_file_delta":
        return _gauge_delta(_num(b_scope, "inactive_file"),
                            _num(s_scope, "inactive_file"))
    if metric == "scope_active_file_delta":
        return _gauge_delta(_num(b_scope, "active_file"),
                            _num(s_scope, "active_file"))
    if metric == "scope_current_delta":
        return _gauge_delta(_num(b_scope, "current"),
                            _num(s_scope, "current"))
    if metric == "scope_swap_current_delta":
        return _gauge_delta(_num(b_scope, "swap_current"),
                            _num(s_scope, "swap_current"))
    if metric == "scope_workingset_refault_file_delta":
        return _counter_delta(_num(b_scope, "workingset_refault_file"),
                              _num(s_scope, "workingset_refault_file"))
    if metric == "swap_used_delta":
        return _gauge_delta(_num(b_host, "swap_used"),
                            _num(s_host, "swap_used"))
    if metric == "zram_used_delta":
        return _gauge_delta(_num(b_host, "zram_used"),
                            _num(s_host, "zram_used"))
    if metric == "zram_orig_delta":
        return _gauge_delta(_num(b_host, "zram_orig"),
                            _num(s_host, "zram_orig"))
    if metric == "zram_compr_delta":
        return _gauge_delta(_num(b_host, "zram_compr"),
                            _num(s_host, "zram_compr"))
    if metric == "workload_p95_ms_delta":
        return _gauge_delta(_num(b_wl, "p95_ms"), _num(s_wl, "p95_ms"))
    if metric == "workload_p99_ms_delta":
        return _gauge_delta(_num(b_wl, "p99_ms"), _num(s_wl, "p99_ms"))
    if metric == "workload_errors_delta":
        return _counter_delta(_num(b_wl, "errors"), _num(s_wl, "errors"))
    return None


def summarize(vals):
    n = len(vals)
    if n == 0:
        return {"n": 0, "mean": None, "median": None, "stdev": None,
                "sem": None, "ci95_low": None, "ci95_high": None,
                "min": None, "max": None}
    mean = sum(vals) / n
    median = statistics.median(vals)
    stdev = statistics.stdev(vals) if n > 1 else None
    sem = (stdev / math.sqrt(n)) if stdev is not None else None
    t = T_CRIT.get(n - 1, 1.96)
    ci_low = (mean - t * sem) if sem is not None else None
    ci_high = (mean + t * sem) if sem is not None else None
    return {"n": n, "mean": mean, "median": median, "stdev": stdev,
            "sem": sem, "ci95_low": ci_low, "ci95_high": ci_high,
            "min": min(vals), "max": max(vals)}


def _has_protected_token(path):
    low = str(path).lower()
    return any(token in low for token in PROTECTED_WORKLOAD_TOKENS)


def _filesystem_type(path):
    try:
        real = os.path.realpath(path)
        best_mount = ""
        best_type = None
        with open("/proc/mounts", encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) < 3:
                    continue
                mount = parts[1].replace("\\040", " ")
                prefix = mount.rstrip("/") + "/"
                if (real == mount or real.startswith(prefix)) and \
                        len(mount) > len(best_mount):
                    best_mount = mount
                    best_type = parts[2]
        return best_type
    except OSError:
        return None


def _staging_candidates(workroot=None):
    out = []
    if workroot:
        out.append(workroot)
    out.extend(("/var/tmp", "/tmp"))
    seen = set()
    for base in out:
        if base in seen:
            continue
        seen.add(base)
        yield base


def _select_staging_base(workroot=None, min_free_bytes=2 * GIB):
    low_free = False
    saw_candidate = False
    for base in _staging_candidates(workroot):
        if not os.path.isdir(base) or not os.access(base, os.W_OK):
            continue
        if _has_protected_token(base):
            continue
        fs_type = _filesystem_type(base)
        if fs_type == "tmpfs":
            continue
        saw_candidate = True
        free = disk_free_bytes(base)
        if free is None or free < min_free_bytes:
            low_free = True
            continue
        return {
            "base": base,
            "filesystem": fs_type,
            "free_bytes": free,
            "min_free_bytes": min_free_bytes,
            "reason": None,
        }
    reason = ("host_staging_disk_free_below_min" if low_free
              else "no_neutral_non_tmpfs_staging_path")
    return {
        "base": None,
        "filesystem": None,
        "free_bytes": None,
        "min_free_bytes": min_free_bytes,
        "reason": reason,
    }


def _neutral_workload_root(workroot=None, min_free_bytes=2 * GIB):
    selected = _select_staging_base(workroot, min_free_bytes)
    if not selected["base"]:
        raise RuntimeError(
            f"no neutral non-tmpfs workload staging path with "
            f"{min_free_bytes} free bytes: {selected['reason']}; provide a "
            f"file-backed --workroot with capacity or make /var/tmp writable")
    for _ in range(20):
        path = tempfile.mkdtemp(prefix="r19c-arm-", dir=selected["base"])
        if not _has_protected_token(path):
            return path
        shutil.rmtree(path, ignore_errors=True)
    raise RuntimeError("workload staging path contains a protected token")


def _workload_python():
    candidates = ["/usr/bin/python3", "/usr/local/bin/python3",
                  shutil.which("python3"), sys.executable]
    for cand in candidates:
        if (cand and os.path.isfile(cand) and os.access(cand, os.X_OK) and
                not _has_protected_token(cand)):
            return cand
    raise RuntimeError("no python executable outside protected path tokens")


def _percentile(sorted_vals, pct):
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    idx = (len(sorted_vals) - 1) * pct / 100.0
    lo = int(idx)
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = idx - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _read_window_latency(samples_path, window_start, window_end):
    out = {"n": 0, "ok": 0, "errors": 0, "mean_ms": None,
           "p50_ms": None, "p95_ms": None, "p99_ms": None,
           "max_ms": None, "last_monotonic": None}
    if (not samples_path or window_start is None or window_end is None or
            window_end <= window_start):
        return out
    latencies = []
    errors = 0
    count = 0
    last_t = None
    try:
        with open(samples_path, encoding="ascii") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                t = rec.get("t")
                if not isinstance(t, (int, float)) or isinstance(t, bool):
                    continue
                if t < window_start or t > window_end:
                    continue
                count += 1
                if last_t is None or t > last_t:
                    last_t = t
                if rec.get("ok"):
                    ms = rec.get("ms")
                    if isinstance(ms, (int, float)) and not isinstance(ms, bool):
                        latencies.append(float(ms))
                    else:
                        errors += 1
                else:
                    errors += 1
    except OSError:
        return out
    out["n"] = count
    out["ok"] = len(latencies)
    out["errors"] = errors
    out["last_monotonic"] = last_t
    if latencies:
        ordered = sorted(latencies)
        out["mean_ms"] = sum(ordered) / len(ordered)
        out["p50_ms"] = _percentile(ordered, 50)
        out["p95_ms"] = _percentile(ordered, 95)
        out["p99_ms"] = _percentile(ordered, 99)
        out["max_ms"] = ordered[-1]
    return out


def classify_cli_result(rc, parsed):
    out = {"valid": True, "fatal": False, "no_action": False,
           "reasons": [], "stop": None, "status": None,
           "batches": None, "requested_bytes": None, "accepted_bytes": None}
    if not isinstance(parsed, dict):
        out["valid"] = False
        out["fatal"] = True
        out["stop"] = "execution_error" if rc != 0 else "cli_json_parse_failed"
        out["reasons"].append("cli_execution_error")
        return out
    stop = parsed.get("stop")
    status = parsed.get("status")
    out["stop"] = stop
    out["status"] = status
    out["batches"] = _num(parsed, "batches")
    out["requested_bytes"] = _num(parsed, "requested_bytes")
    out["accepted_bytes"] = _num(parsed, "accepted_bytes")
    if status in (2, 4) or stop in CLI_FATAL_STOPS:
        out["valid"] = False
        out["fatal"] = True
        if stop in CLI_FATAL_STOPS:
            out["reasons"].append(f"cli_safety_stop:{stop}")
        else:
            out["reasons"].append(f"cli_error_status:{status}")
        return out
    if status == 3 or stop in CLI_REFUSED_STOPS:
        out["valid"] = False
        out["no_action"] = True
        if stop in CLI_REFUSED_STOPS:
            out["reasons"].append(f"cli_refused:{stop}")
        else:
            out["reasons"].append(f"cli_refused_status:{status}")
        return out
    if rc != 0:
        out["valid"] = False
        out["fatal"] = True
        out["stop"] = "execution_error"
        out["reasons"].append("cli_execution_error")
        return out
    batches = out["batches"] or 0
    requested = out["requested_bytes"] or 0
    accepted = out["accepted_bytes"] or 0
    if batches <= 0 or requested <= 0:
        out["valid"] = False
        out["no_action"] = True
        out["reasons"].append("no_action_trial")
        return out
    if accepted <= 0:
        out["valid"] = False
        out["no_action"] = True
        out["reasons"].append("zero_accepted_trial")
        return out
    return out


def _runtime_gate(snap, baseline, prev, cfg, include_host_io=True,
                  scope_baseline=None):
    reasons = []
    host = snap.get("host") or {}
    prev_host = prev.get("host") or {}
    real_host = bool(cfg.get("real_host"))
    s_mono = _num(snap, "monotonic")
    p_mono = _num(prev, "monotonic")
    if (include_host_io and not real_host and s_mono is not None and
            p_mono is not None and s_mono > p_mono):
        elapsed = s_mono - p_mono
        for key, limit, name in (
            ("refault_file", cfg["max_refault_file_pages_per_s"],
             "refault_file"),
            ("refault_anon", cfg["max_refault_anon_pages_per_s"],
             "refault_anon"),
            ("pswpin", cfg["max_swap_pages_per_s"], "pswpin"),
            ("pswpout", cfg["max_swap_pages_per_s"], "pswpout"),
        ):
            pv = _num(prev_host, key)
            cv = _num(host, key)
            if pv is not None and cv is not None and cv >= pv:
                rate = (cv - pv) / elapsed
                if rate > limit:
                    reasons.append(f"{name}_rate={rate}>{limit}")
    if (include_host_io and real_host and s_mono is not None and
            p_mono is not None and s_mono > p_mono):
        scope = snap.get("scope") or {}
        prev_scope = prev.get("scope") or {}
        base_snap = scope_baseline if isinstance(scope_baseline, dict) else prev
        base_scope = base_snap.get("scope") or {}
        base_mono = _num(base_snap, "monotonic")
        elapsed = (s_mono - base_mono) if base_mono is not None else None
        min_window = float(cfg.get("scope_refault_min_window_s", 5.0))
        missing_scope = []
        for key, limit, name in (
            ("workingset_refault_file",
             cfg["max_refault_file_pages_per_s"], "scope_refault_file"),
            ("workingset_refault_anon",
             cfg["max_refault_anon_pages_per_s"], "scope_refault_anon"),
        ):
            bv = _num(base_scope, key)
            pv = _num(prev_scope, key)
            cv = _num(scope, key)
            if bv is None or pv is None or cv is None:
                missing_scope.append(name)
            elif cv < pv or cv < bv:
                reasons.append(
                    f"{name}_reset={cv}<{min(pv, bv)}")
            elif elapsed is not None and elapsed >= min_window:
                rate = (cv - bv) / elapsed
                if rate > limit:
                    reasons.append(f"{name}_rate={rate}>{limit}")
        if missing_scope:
            reasons.append(
                "scope_refault_telemetry_missing=" + ",".join(missing_scope))
    wl = snap.get("workload") or {}
    b_wl = baseline.get("workload") or {}
    p95 = _num(wl, "p95_ms")
    b_p95 = _num(b_wl, "p95_ms")
    if p95 is not None and b_p95 is not None:
        allowed = cfg["max_workload_p95_increase_ms"]
        if b_p95 > 0:
            allowed = max(allowed,
                          cfg["max_workload_p95_increase_fraction"] * b_p95)
        if p95 - b_p95 > allowed:
            reasons.append(f"workload_p95_increase_ms={p95 - b_p95}>{allowed}")
    errs = _num(wl, "errors")
    b_errs = _num(b_wl, "errors")
    if errs is not None and b_errs is not None:
        if errs - b_errs > cfg["max_workload_errors"]:
            reasons.append(f"workload_errors_increase={errs - b_errs}")
    return reasons


def _read_scope_memory_stat(cg):
    out = {}
    if not cg:
        return out
    try:
        with open(os.path.join(cg, "memory.stat"), encoding="ascii") as f:
            for line in f:
                parts = line.split()
                if len(parts) == 2:
                    try:
                        out[parts[0]] = int(parts[1])
                    except ValueError:
                        pass
    except OSError:
        pass
    return out


def _host_probe(samples_path, window_start, window_end, cg=None):
    mem = read_meminfo()
    psi = read_psi()
    vm = r12.read_vmstat()
    wl = _read_window_latency(samples_path, window_start, window_end)
    scope = _read_scope_memory_stat(cg)
    return {
        "monotonic": time.monotonic(),
        "host": {
            "mem_available": mem.get("MemAvailable"),
            "psi_some_avg10": psi.get("some_avg10"),
            "psi_full_avg10": psi.get("full_avg10"),
            "pswpin": vm.get("pswpin"),
            "pswpout": vm.get("pswpout"),
            "refault_file": vm.get("workingset_refault_file"),
            "refault_anon": vm.get("workingset_refault_anon"),
        },
        "scope": {
            "workingset_refault_file": scope.get("workingset_refault_file"),
            "workingset_refault_anon": scope.get("workingset_refault_anon"),
        },
        "workload": wl,
    }


def action_summary(rec):
    action = rec.get("action") or {}
    arm = rec.get("arm")
    if arm == "control":
        return {"kind": "none", "rc": action.get("rc"),
                "duration_s": action.get("duration_s")}
    result = action.get("result")
    if not isinstance(result, dict):
        result = {}
    accepted = _num(result, "accepted_bytes")
    observed = _num(result, "observed_file_bytes")
    requested = _num(result, "requested_bytes")
    batches = _num(result, "batches")
    cand = result.get("candidate_audit")
    eligible = 0
    if isinstance(cand, list):
        eligible = sum(1 for c in cand if isinstance(c, dict) and
                       c.get("eligible"))
    ratio = None
    if accepted is not None and observed is not None and observed > 0:
        ratio = accepted / observed
    return {
        "kind": action.get("kind", "cli"),
        "rc": action.get("rc"),
        "status": result.get("status"),
        "stop": result.get("stop"),
        "execution_outcome_name": result.get("execution_outcome_name"),
        "target_kind": result.get("target_kind"),
        "target_bytes": result.get("target_bytes"),
        "classification": action.get("classification"),
        "requested_bytes": requested,
        "accepted_bytes": accepted,
        "observed_file_bytes": observed,
        "accepted_over_observed": ratio,
        "kernel_accepted_without_scope_observation": bool(
            accepted is not None and accepted > 0 and
            observed is not None and observed == 0),
        "batches": batches,
        "candidate_count": result.get("candidate_count"),
        "eligible_candidates": eligible,
        "duration_ms": result.get("duration_ms"),
        "scope_file_delta_bytes": result.get("scope_file_delta_bytes"),
        "host_mem_available_delta": result.get("mem_available_delta"),
    }


def evaluate_safety(entry, rec, ctrl, cfg):
    violations = []
    missing = []
    samples = rec.get("samples") or {}
    c_samples = ctrl.get("samples") or {}
    for label in POST_LABELS:
        sample = samples.get(label)
        c_sample = c_samples.get(label)
        if not isinstance(sample, dict) or not isinstance(c_sample, dict):
            continue
        host = sample.get("host") or {}
        c_host = c_sample.get("host") or {}
        if not cfg.get("real_host"):
            psi_some = _num(host, "psi_some_avg10")
            psi_full = _num(host, "psi_full_avg10")
            if psi_some is None or psi_full is None:
                missing.append(f"{label}:psi")
            else:
                if psi_some > cfg["max_psi_some_avg10"]:
                    violations.append(f"{label}:psi_some_avg10={psi_some}")
                if psi_full > cfg["max_psi_full_avg10"]:
                    violations.append(f"{label}:psi_full_avg10={psi_full}")
            for metric, limit, name in (
                ("psi_some_avg10_delta", cfg["max_psi_some_avg10_increase"],
                 "psi_some_increase"),
                ("psi_full_avg10_delta", cfg["max_psi_full_avg10_increase"],
                 "psi_full_increase"),
                ("refault_file_pages_per_s",
                 cfg["max_refault_file_pages_per_s"], "refault_file"),
                ("refault_anon_pages_per_s",
                 cfg["max_refault_anon_pages_per_s"], "refault_anon"),
                ("pswpin_pages_per_s", cfg["max_swap_pages_per_s"], "pswpin"),
                ("pswpout_pages_per_s", cfg["max_swap_pages_per_s"], "pswpout"),
            ):
                adj = entry["adjusted"].get(label, {}).get(metric)
                if adj is None:
                    missing.append(f"{label}:{metric}")
                elif adj > limit:
                    violations.append(f"{label}:{name}={adj}>{limit}")
        p95_adj = entry["adjusted"].get(label, {}).get("workload_p95_ms_delta")
        c_wl = c_sample.get("workload") or {}
        c_p95 = _num(c_wl, "p95_ms")
        if p95_adj is None:
            missing.append(f"{label}:workload_p95_ms_delta")
        else:
            allowed = cfg["max_workload_p95_increase_ms"]
            if c_p95 is not None and c_p95 > 0:
                allowed = max(allowed,
                              cfg["max_workload_p95_increase_fraction"] * c_p95)
            if p95_adj > allowed:
                violations.append(
                    f"{label}:workload_p95_increase_ms={p95_adj}>{allowed}")
        err_adj = entry["adjusted"].get(label, {}).get("workload_errors_delta")
        if err_adj is None:
            missing.append(f"{label}:workload_errors_delta")
        elif err_adj > cfg["max_workload_errors"]:
            violations.append(f"{label}:workload_errors={err_adj}")
    return violations, sorted(set(missing))


def evaluate_control_host_io(ctrl, cfg):
    if cfg.get("real_host"):
        return []
    violations = []
    for label in POST_LABELS:
        for metric, limit, name in (
            ("refault_file_pages_per_s",
             cfg["max_refault_file_pages_per_s"], "refault_file"),
            ("refault_anon_pages_per_s",
             cfg["max_refault_anon_pages_per_s"], "refault_anon"),
            ("pswpin_pages_per_s", cfg["max_swap_pages_per_s"], "pswpin"),
            ("pswpout_pages_per_s", cfg["max_swap_pages_per_s"], "pswpout"),
        ):
            value = metric_value(ctrl, label, metric)
            if value is not None and value > limit:
                violations.append(f"{label}:{name}={value}>{limit}")
    return violations


def analyze(records, cfg=None, required_blocks=None, pilot=False):
    cfg = merge_cfg(cfg)
    if required_blocks is not None:
        cfg["required_blocks"] = int(required_blocks)
    pilot = bool(pilot)
    records = list(records or [])
    if not records:
        return {
            "n_records": 0,
            "n_blocks": 0,
            "required_blocks": cfg["required_blocks"],
            "verdict": "NOT_RUN",
            "reasons": ["no_records"],
            "labels": list(POST_LABELS),
            "metrics": list(METRICS),
            "per_block": [],
            "aggregate": {},
            "invalid_samples": [],
            "anomalies": [],
            "global_safety_stops": [],
            "safety_fail": False,
            "complete": False,
            "arm_verdicts": {},
            "action_summary": {},
            "claims": {"net_benefit_claimed": False,
                       "sustained_benefit_claimed": False,
                       "performance_improvement_claimed": False,
                       "note": "no records: NOT RUN, no benefit claim"},
            "next_step": "run the protocol on the current real host with Owner approval",
        }
    blocks = {}
    duplicates = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        block = rec.get("block")
        arm = rec.get("arm")
        if block is None or arm is None:
            continue
        bucket = blocks.setdefault(block, {})
        if arm in bucket:
            duplicates.append({"block": block, "arm": arm})
            continue
        bucket[arm] = rec
    labels = list(POST_LABELS)
    global_safety_stops = []
    for rec in records:
        if isinstance(rec, dict) and rec.get("safety_stop"):
            global_safety_stops.append({
                "block": rec.get("block"),
                "arm": rec.get("arm"),
                "safety_stop": rec.get("safety_stop"),
            })
    per_block = []
    action_summaries = {"control": [], "quick": [], "smart": []}
    for block in sorted(blocks, key=lambda x: str(x)):
        arms = blocks[block]
        ctrl = arms.get("control")
        if isinstance(ctrl, dict):
            action_summaries["control"].append(action_summary(ctrl))
        for arm in ("quick", "smart"):
            rec = arms.get(arm)
            entry = {
                "block": block,
                "arm": arm,
                "valid": True,
                "invalid_reasons": [],
                "missing_metrics": [],
                "adjusted": {},
                "safety": {"violations": [], "missing": []},
                "action": action_summary(rec) if isinstance(rec, dict) else None,
                "benefit": {},
            }
            if isinstance(rec, dict):
                action_summaries[arm].append(action_summary(rec))
                if rec.get("safety_stop"):
                    entry["safety"]["violations"].append(
                        f"safety_stop:{rec['safety_stop']}")
            if rec is None:
                entry["valid"] = False
                entry["invalid_reasons"].append("missing_arm")
            elif not rec.get("valid", True):
                entry["valid"] = False
                entry["invalid_reasons"].extend(
                    rec.get("invalid_reasons") or ["arm_invalid"])
            if ctrl is None:
                entry["valid"] = False
                entry["invalid_reasons"].append("missing_control")
            elif not ctrl.get("valid", True):
                entry["valid"] = False
                entry["invalid_reasons"].append("control_invalid")
                entry["invalid_reasons"].extend(
                    ctrl.get("invalid_reasons") or [])
            if isinstance(ctrl, dict) and ctrl.get("safety_stop"):
                entry["valid"] = False
                entry["invalid_reasons"].append("control_safety_stop")
            if isinstance(ctrl, dict):
                control_io_violations = evaluate_control_host_io(ctrl, cfg)
                if control_io_violations:
                    entry["valid"] = False
                    entry["invalid_reasons"].extend(
                        f"control_host_io_violation:{v}"
                        for v in control_io_violations)
            have_pair = isinstance(rec, dict) and isinstance(ctrl, dict)
            if have_pair:
                for label in SAMPLE_KEYS:
                    for side, obj in (("arm", rec), ("control", ctrl)):
                        sample = (obj.get("samples") or {}).get(label)
                        if not isinstance(sample, dict):
                            entry["valid"] = False
                            entry["invalid_reasons"].append(
                                f"missing_{side}_sample_{label}")
                        elif sample.get("window_complete") is False:
                            entry["valid"] = False
                            entry["invalid_reasons"].append(
                                f"incomplete_{side}_window_{label}")
            if have_pair:
                for label in labels:
                    entry["adjusted"][label] = {}
                    for metric in METRICS:
                        av = metric_value(rec, label, metric)
                        cv = metric_value(ctrl, label, metric)
                        if av is None or cv is None:
                            entry["adjusted"][label][metric] = None
                            entry["missing_metrics"].append(
                                f"{label}:{metric}")
                        else:
                            entry["adjusted"][label][metric] = av - cv
                violations, safety_missing = evaluate_safety(
                    entry, rec, ctrl, cfg)
                entry["safety"]["violations"] = (
                    list(entry["safety"]["violations"]) + violations)
                entry["safety"]["missing"] = safety_missing
                if safety_missing:
                    entry["missing_metrics"].extend(
                        f"safety:{m}" for m in safety_missing)
                entry["missing_metrics"] = sorted(set(entry["missing_metrics"]))
                if entry["valid"]:
                    mem = entry["adjusted"]["t1"].get("mem_available_delta")
                    entry["benefit"] = {
                        "t1_adjusted_mem_available_delta": mem,
                        "meets_threshold": bool(
                            mem is not None and
                            mem >= cfg["min_mem_available_benefit_bytes"]),
                    }
            per_block.append(entry)
    aggregate = {}
    for arm in ARMS:
        aggregate[arm] = {}
        for label in labels:
            aggregate[arm][label] = {}
            for metric in METRICS:
                vals = []
                for rec in records:
                    if rec.get("arm") != arm:
                        continue
                    if arm == "control":
                        v = metric_value(rec, label, metric)
                    else:
                        v = None
                    if v is not None:
                        vals.append(v)
                if arm != "control":
                    vals = []
                    for e in per_block:
                        if e["arm"] != arm or not e["valid"]:
                            continue
                        v = e["adjusted"].get(label, {}).get(metric)
                        if v is not None:
                            vals.append(v)
                aggregate[arm][label][metric] = summarize(vals)
    anomalies = []
    invalid_samples = []
    for e in per_block:
        if (not e["valid"] or e["invalid_reasons"] or
                e["safety"]["violations"] or e["missing_metrics"]):
            item = {
                "block": e["block"],
                "arm": e["arm"],
                "invalid": not e["valid"],
                "invalid_reasons": e["invalid_reasons"],
                "safety_violations": e["safety"]["violations"],
                "missing_metrics": e["missing_metrics"],
            }
            anomalies.append(item)
            if not e["valid"]:
                invalid_samples.append(item)
    complete_blocks = 0
    for block in sorted(blocks, key=lambda x: str(x)):
        arms = blocks[block]
        entries = [e for e in per_block if e["block"] == block]
        ok = len(entries) == 2
        for e in entries:
            if not e["valid"] or e["missing_metrics"]:
                ok = False
        if ok and isinstance(arms.get("control"), dict):
            complete_blocks += 1
    complete = (complete_blocks >= cfg["required_blocks"] and
                len(blocks) >= cfg["required_blocks"] and
                not duplicates)
    arm_verdicts = {}
    safety_fail = bool(global_safety_stops)
    any_supported = False
    for arm in ("quick", "smart"):
        entries = [e for e in per_block if e["arm"] == arm]
        valid_entries = [e for e in entries if e["valid"]]
        safety_violations = []
        missing_safety = []
        for e in entries:
            safety_violations.extend(e["safety"]["violations"])
            missing_safety.extend(e["safety"]["missing"])
        if safety_violations:
            safety_fail = True
        t1 = aggregate[arm]["t1"]["mem_available_delta"]
        benefit_supported = bool(
            t1["n"] >= cfg["required_blocks"] and
            t1["mean"] is not None and
            t1["mean"] >= cfg["min_mem_available_benefit_bytes"] and
            t1["ci95_low"] is not None and t1["ci95_low"] > 0)
        t1_scope_file = aggregate[arm]["t1"]["scope_file_delta"]
        scope_reduction_supported = bool(
            t1_scope_file["n"] >= cfg["required_blocks"] and
            t1_scope_file["mean"] is not None and
            t1_scope_file["mean"] <=
            -cfg["min_scope_file_reduction_bytes"] and
            t1_scope_file["ci95_high"] is not None and
            t1_scope_file["ci95_high"] < 0)
        duration = []
        for label in labels:
            s = aggregate[arm][label]["mem_available_delta"]
            if (s["n"] >= cfg["required_blocks"] and s["mean"] is not None and
                    s["mean"] > 0 and s["ci95_low"] is not None and
                    s["ci95_low"] > 0):
                duration.append(label)
        sustained_through = None
        for label in labels:
            if label in duration:
                sustained_through = label
            else:
                break
        arm_complete = (len(valid_entries) >= cfg["required_blocks"] and
                        all(not e["missing_metrics"] for e in valid_entries))
        if safety_violations:
            verdict = "FAIL"
        elif not arm_complete:
            verdict = "INCONCLUSIVE"
        elif benefit_supported:
            verdict = "PASS"
            any_supported = True
        else:
            verdict = "INCONCLUSIVE"
        if safety_violations:
            mechanism_verdict = "FAIL"
        elif not arm_complete:
            mechanism_verdict = "INCONCLUSIVE"
        elif scope_reduction_supported:
            mechanism_verdict = "PASS"
        else:
            mechanism_verdict = "INCONCLUSIVE"
        arm_verdicts[arm] = {
            "verdict": verdict,
            "complete": arm_complete,
            "valid_blocks": len(valid_entries),
            "required_blocks": cfg["required_blocks"],
            "benefit_supported_at_t1": benefit_supported,
            "benefit_supported_labels": duration,
            "sustained_through": sustained_through,
            "safety_violations": safety_violations,
            "missing_safety_observations": sorted(set(missing_safety)),
            "t1_mem_available_adjusted": t1,
            "t1_scope_file_adjusted": t1_scope_file,
            "scope_reduction_supported": scope_reduction_supported,
            "mechanism_verdict": mechanism_verdict,
        }
    mechanism_supported = bool(
        complete and not safety_fail and
        all(arm_verdicts[a]["scope_reduction_supported"] and
            arm_verdicts[a]["complete"] and
            not arm_verdicts[a]["safety_violations"]
            for a in ("quick", "smart")))
    mechanism_verdict = ("FAIL" if safety_fail else
                         "PASS" if mechanism_supported else "INCONCLUSIVE")
    reasons = []
    if duplicates:
        reasons.append("duplicate_arm_records")
    if complete_blocks < cfg["required_blocks"]:
        reasons.append(
            f"incomplete_blocks:{complete_blocks}/{cfg['required_blocks']}")
    if not complete:
        if "incomplete_blocks" not in " ".join(reasons):
            reasons.append("incomplete_protocol")
    if safety_fail:
        reasons.append("safety_gate_violation")
        verdict = "FAIL"
    elif not complete:
        verdict = "INCONCLUSIVE"
    elif (arm_verdicts["quick"]["verdict"] == "PASS" and
          arm_verdicts["smart"]["verdict"] == "PASS"):
        verdict = "PASS"
    elif any(v["verdict"] == "FAIL" for v in arm_verdicts.values()):
        verdict = "FAIL"
    else:
        verdict = "INCONCLUSIVE"
        if any_supported:
            reasons.append("partial_arm_support")
        else:
            reasons.append("benefit_not_distinguishable_from_drift")
    if pilot and verdict == "PASS":
        verdict = "INCONCLUSIVE"
        reasons.append("pilot_only_no_benefit_claim")
    if verdict == "PASS":
        next_step = ("proceed to R20 evaluation with caveats; report the "
                     "per-timepoint CIs and do not claim sustained benefit "
                     "from one experiment")
    elif verdict == "FAIL":
        next_step = "stop; investigate safety gate failure before any R20 work"
    elif verdict == "NOT_RUN":
        next_step = "run on the current real host with Owner approval"
    elif mechanism_supported:
        next_step = ("scope-local file reduction supported without safety "
                     "violations; do not claim host net benefit; repeat/expand "
                     "host-benefit measurement with sufficient signal before "
                     "any net-benefit claim")
    else:
        next_step = ("do not claim net benefit; complete missing blocks/windows "
                     "or repeat on the current real host with sufficient signal")
    return {
        "n_records": len(records),
        "n_blocks": len(blocks),
        "required_blocks": cfg["required_blocks"],
        "complete_blocks": complete_blocks,
        "complete": complete,
        "verdict": verdict,
        "pilot": pilot,
        "real_host": bool(cfg.get("real_host")),
        "host_background_policy": (
            "recorded_and_control_adjusted_not_a_blocking_gate"
            if cfg.get("real_host") else "absolute_host_gates"),
        "reasons": reasons,
        "labels": labels,
        "metrics": list(METRICS),
        "per_block": per_block,
        "aggregate": aggregate,
        "invalid_samples": invalid_samples,
        "anomalies": anomalies,
        "global_safety_stops": global_safety_stops,
        "safety_fail": safety_fail,
        "mechanism_supported": mechanism_supported,
        "mechanism_verdict": mechanism_verdict,
        "arm_verdicts": arm_verdicts,
        "action_summary": action_summaries,
        "analysis_config": cfg,
        "claims": {
            "net_benefit_claimed": (verdict == "PASS" and not pilot),
            "scope_file_reduction_claimed": mechanism_supported,
            "sustained_benefit_claimed": False,
            "performance_improvement_claimed": False,
            "note": "difference-in-differences descriptive result; host "
                    "PASS means control-adjusted MemAvailable benefit with no "
                    "safety gate violation in this real-host experiment, not "
                    "a universal sustained or performance claim; mechanism "
                    "PASS means control-adjusted scope file reduction without "
                    "safety gate violations and is not a host net-benefit "
                    "claim; pilot runs never claim net benefit",
        },
        "next_step": next_step,
    }


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _read_scope_extra(cg):
    out = {}
    try:
        lines = pathlib.Path(cg, "memory.events").read_text().splitlines()
        for line in lines:
            parts = line.split()
            if len(parts) == 2:
                try:
                    out[parts[0]] = int(parts[1])
                except ValueError:
                    pass
    except OSError:
        pass
    try:
        lines = pathlib.Path(cg, "memory.pressure").read_text().splitlines()
        for line in lines:
            parts = line.split()
            if not parts:
                continue
            kind = parts[0]
            for item in parts[1:]:
                if "=" in item:
                    k, v = item.split("=", 1)
                    try:
                        out[f"pressure_{kind}_{k}"] = float(v)
                    except ValueError:
                        pass
    except OSError:
        pass
    return out


def snapshot(cg, progress_path, window_start, window_end, samples,
             samples_path=None):
    snap = r12.snapshot(cg)
    mem = snap.get("meminfo") or {}
    psi = snap.get("psi") or {}
    vm = snap.get("vmstat") or {}
    zram = snap.get("zram") or {}
    swaps = snap.get("swaps") or []
    scope = snap.get("scope") or {}
    extra = _read_scope_extra(cg)
    progress = _read_json(progress_path) or {}
    swap_used = None
    if swaps:
        try:
            swap_used = sum(int(s.get("used_kb", 0)) * 1024 for s in swaps)
        except (TypeError, ValueError):
            swap_used = None
    now_mono = time.monotonic()
    wl = _read_window_latency(samples_path, window_start, window_end)
    wl_fresh = False
    if (wl["n"] > 0 and wl["last_monotonic"] is not None and
            window_start is not None and window_end is not None and
            window_end > window_start):
        window_len = window_end - window_start
        tolerance = min(3.0, max(0.05, 0.25 * window_len))
        wl_fresh = wl["last_monotonic"] >= window_end - tolerance
    complete = bool(window_start is not None and window_end is not None and
                    window_end > window_start and samples > 0 and wl_fresh)
    return {
        "monotonic": now_mono,
        "wall_unix": time.time(),
        "window_start_monotonic": window_start,
        "window_end_monotonic": window_end,
        "window_samples": samples,
        "window_complete": complete,
        "workload_window_fresh": wl_fresh,
        "host": {
            "mem_total": mem.get("MemTotal"),
            "mem_available": mem.get("MemAvailable"),
            "mem_free": mem.get("MemFree"),
            "cached": mem.get("Cached"),
            "anon_pages": mem.get("AnonPages"),
            "swap_cached": mem.get("SwapCached"),
            "psi_some_avg10": psi.get("some_avg10"),
            "psi_some_avg60": psi.get("some_avg60"),
            "psi_some_avg300": psi.get("some_avg300"),
            "psi_some_total": psi.get("some_total"),
            "psi_full_avg10": psi.get("full_avg10"),
            "psi_full_avg60": psi.get("full_avg60"),
            "psi_full_avg300": psi.get("full_avg300"),
            "psi_full_total": psi.get("full_total"),
            "pswpin": vm.get("pswpin"),
            "pswpout": vm.get("pswpout"),
            "major_faults": vm.get("pgmajfault"),
            "refault_file": vm.get("workingset_refault_file"),
            "refault_anon": vm.get("workingset_refault_anon"),
            "swap_used": swap_used,
            "zram_orig": zram.get("orig"),
            "zram_compr": zram.get("compr"),
            "zram_used": zram.get("used"),
            "zram_disksize": zram.get("disksize"),
        },
        "scope": {
            "current": scope.get("current"),
            "swap_current": scope.get("swap_current"),
            "file": scope.get("file"),
            "anon": scope.get("anon"),
            "inactive_file": scope.get("inactive_file"),
            "active_file": scope.get("active_file"),
            "inactive_anon": scope.get("inactive_anon"),
            "active_anon": scope.get("active_anon"),
            "file_dirty": scope.get("file_dirty"),
            "file_writeback": scope.get("file_writeback"),
            "workingset_refault_file": scope.get("workingset_refault_file"),
            "workingset_refault_anon": scope.get("workingset_refault_anon"),
            "events_high": extra.get("high"),
            "events_max": extra.get("max"),
            "events_oom": extra.get("oom"),
            "events_oom_kill": extra.get("oom_kill"),
            "pressure_some_avg10": extra.get("pressure_some_avg10"),
            "pressure_full_avg10": extra.get("pressure_full_avg10"),
        },
        "workload": {
            "requests": wl["n"],
            "ok": wl["ok"],
            "errors": wl["errors"],
            "p50_ms": wl["p50_ms"],
            "p95_ms": wl["p95_ms"],
            "p99_ms": wl["p99_ms"],
            "max_ms": wl["max_ms"],
            "mean_ms": wl["mean_ms"],
            "last_monotonic": wl["last_monotonic"],
            "updated_monotonic": progress.get("updated_monotonic"),
            "samples_file": samples_path,
        },
    }


def _scope_rel(cg):
    root = "/sys/fs/cgroup"
    if cg.startswith(root + "/"):
        cg = cg[len(root) + 1:]
    marker = "/app.slice/"
    if marker in cg:
        return cg.split(marker, 1)[1]
    return os.path.basename(cg)


def _wait_file(path, timeout_s, proc=None, min_mem_available=None):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if os.path.exists(path):
            return "ready"
        if min_mem_available is not None:
            mem = read_meminfo().get("MemAvailable")
            if mem is None or mem < min_mem_available:
                return "low_mem"
        if proc is not None and proc.poll() is not None:
            return "ready" if os.path.exists(path) else "exited"
        time.sleep(0.2)
    return "ready" if os.path.exists(path) else "timeout"


def start_workload(block, arm, args, plan, cfg=None):
    fixture = plan["fixture"]
    min_free = ((fixture["cold_mib"] + fixture["hot_mib"]) * MIB +
                512 * MIB)
    workdir = _neutral_workload_root(
        getattr(args, "workroot", None), min_free)
    script = os.path.join(workdir, "probe.py")
    shutil.copyfile(str(ROOT / "scripts" / "r19c_workload.py"), script)
    unit = f"app-r19c-exp-{int(time.time())}-{block}-{arm}"
    ready = os.path.join(workdir, "ready.json")
    progress = os.path.join(workdir, "progress.json")
    out = os.path.join(workdir, "workload.json")
    samples = os.path.join(workdir, "latency.jsonl")
    python = _workload_python()
    payload = [
        python, script,
        "--workdir", workdir, "--ready-file", ready,
        "--progress-file", progress, "--out", out,
        "--samples-file", samples,
        "--cold-mib", str(fixture["cold_mib"]),
        "--hot-mib", str(fixture["hot_mib"]),
        "--anon-mib", str(fixture["anon_mib"]),
        "--duration", str(max(330.0, args.settle_s + 30.0)),
    ]
    if fixture.get("hot_mlock", False):
        payload.append("--mlock-hot")
    if _has_protected_token(" ".join(payload)):
        shutil.rmtree(workdir, ignore_errors=True)
        raise RuntimeError("workload path contains a protected process token")
    cmd = ["systemd-run", "--user", "--scope", "--quiet", "-u", unit, "--"] + payload
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True)
    floor = (cfg or DEFAULT_CFG)["min_host_mem_available_bytes"]
    wait_status = _wait_file(ready, 120.0, proc,
                             min_mem_available=floor)
    if wait_status != "ready":
        err = ""
        try:
            err = proc.stderr.read()[:400]
        except Exception:
            pass
        if proc.poll() is None:
            proc.kill()
        shutil.rmtree(workdir, ignore_errors=True)
        if wait_status == "low_mem":
            raise RuntimeError(
                "host MemAvailable below hard floor during workload "
                "initialization")
        raise RuntimeError(f"workload failed to become ready: {err!r}")
    cg = r12.scope_cgroup(unit + ".scope")
    if not cg or not os.path.isdir(cg):
        if proc.poll() is None:
            proc.kill()
        shutil.rmtree(workdir, ignore_errors=True)
        raise RuntimeError(f"workload cgroup not found: {cg}")
    return {"arm": arm, "unit": unit + ".scope", "cgroup": cg,
            "workdir": workdir, "proc": proc, "ready_path": ready,
            "progress_path": progress, "out_path": out,
            "samples_path": samples,
            "ready": _read_json(ready) or {}}

def stop_workload(fx):
    proc = fx["proc"]
    unit = fx["unit"]
    killed = False
    try:
        r = subprocess.run(["systemctl", "--user", "kill",
                            "--signal=SIGTERM", unit],
                           capture_output=True, text=True, timeout=10)
        killed = r.returncode == 0
    except Exception:
        pass
    if not killed and proc.poll() is None:
        proc.terminate()
    deadline = time.monotonic() + 45.0
    while time.monotonic() < deadline and not os.path.exists(fx["out_path"]):
        if proc.poll() is not None and not os.path.exists(fx["out_path"]):
            break
        time.sleep(0.2)
    if not os.path.exists(fx["out_path"]) and proc.poll() is None:
        proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
    try:
        subprocess.run(["systemctl", "--user", "stop", unit],
                       capture_output=True, text=True, timeout=10)
    except Exception:
        pass
    return _read_json(fx["out_path"])


def _safety_gate(snap, baseline, cfg):
    host = snap.get("host") or {}
    base = baseline.get("host") or {}
    reasons = []
    if not cfg.get("real_host"):
        psi_some = _num(host, "psi_some_avg10")
        psi_full = _num(host, "psi_full_avg10")
        b_some = _num(base, "psi_some_avg10")
        b_full = _num(base, "psi_full_avg10")
        if psi_some is None or psi_full is None:
            reasons.append("missing_psi")
        else:
            if psi_some > cfg["max_psi_some_avg10"]:
                reasons.append(f"psi_some_avg10={psi_some}")
            if psi_full > cfg["max_psi_full_avg10"]:
                reasons.append(f"psi_full_avg10={psi_full}")
            if b_some is not None and psi_some > b_some + cfg["max_psi_some_avg10_increase"]:
                reasons.append(f"psi_some_increase={psi_some - b_some}")
            if b_full is not None and psi_full > b_full + cfg["max_psi_full_avg10_increase"]:
                reasons.append(f"psi_full_increase={psi_full - b_full}")
    mem_avail = _num(host, "mem_available")
    if mem_avail is None:
        reasons.append("missing_mem_available")
    elif mem_avail < cfg["min_host_mem_available_bytes"]:
        reasons.append(f"mem_available={mem_avail}")
    return reasons


def _action_target_available(mem_avail_t0, mem_avail_now, budget_bytes):
    base = mem_avail_t0
    if mem_avail_now is not None and (base is None or
                                      mem_avail_now > base):
        base = mem_avail_now
    if base is None:
        return None
    return int(base) + int(budget_bytes)


def run_arm(block, arm, args, cfg, plan):
    fixture = plan["fixture"]
    fixture_bytes = ((fixture["cold_mib"] + fixture["hot_mib"] +
                      fixture["anon_mib"]) * MIB)
    need_mem = cfg["min_host_mem_available_bytes"] + fixture_bytes
    mem_avail = read_meminfo().get("MemAvailable")
    if mem_avail is None or mem_avail < need_mem:
        reason = (f"mem_available={mem_avail}<hard_floor_plus_fixture="
                  f"{need_mem}")
        return {
            "block": block, "arm": arm, "unit": None,
            "scope_rel": None, "ready": {},
            "valid": False, "invalid_reasons": ["host_mem_available_prestart"],
            "safety_stop": {
                "source": "host", "at": "before_start",
                "reasons": [reason],
            },
            "samples": {}, "action": None, "workload": None,
            "comparability": None, "no_action": False,
        }
    try:
        fx = start_workload(block, arm, args, plan, cfg)
    except RuntimeError as exc:
        return {
            "block": block, "arm": arm, "unit": None,
            "scope_rel": None, "ready": {},
            "valid": False, "invalid_reasons": ["workload_start_failed"],
            "safety_stop": {
                "source": "host", "at": "start",
                "reasons": [str(exc)],
            },
            "samples": {}, "action": None, "workload": None,
            "comparability": None, "no_action": False,
        }
    record = {
        "block": block, "arm": arm, "unit": fx["unit"],
        "scope_rel": _scope_rel(fx["cgroup"]), "ready": fx["ready"],
        "valid": True, "invalid_reasons": [], "safety_stop": None,
        "samples": {}, "action": None, "workload": None,
        "comparability": None, "no_action": False,
    }
    try:
        fixture = plan["fixture"]
        if fixture.get("age_s", 0) > 0:
            time.sleep(fixture["age_s"])
        t0_start = time.monotonic()
        t0 = snapshot(fx["cgroup"], fx["progress_path"],
                      fx["ready"].get("start_monotonic"), t0_start, 1,
                      samples_path=fx["samples_path"])
        record["samples"]["t0"] = t0
        t0_gate = _safety_gate(t0, t0, cfg)
        comparable = True
        comp_reasons = list(t0_gate)
        if _num(t0, "host", "mem_available") is None:
            comp_reasons.append("missing_host_mem_available")
        if _num(t0, "scope", "file") is None:
            comp_reasons.append("missing_scope_file")
        if _num(t0, "workload", "p95_ms") is None:
            comp_reasons.append("missing_workload_latency")
        if not t0.get("window_complete", False):
            comp_reasons.append("incomplete_t0_window")
        if comp_reasons:
            comparable = False
            record["valid"] = False
            record["invalid_reasons"].extend(comp_reasons)
        record["comparability"] = {
            "comparable": comparable, "reasons": sorted(set(comp_reasons))}
        if not comparable:
            record["action"] = {"kind": "skipped_not_comparable"}
            return record
        action_start = time.monotonic()
        if arm == "control":
            time.sleep(1.0)
            record["action"] = {
                "kind": "none", "rc": 0,
                "duration_s": time.monotonic() - action_start,
            }
        else:
            budget_bytes = int(plan["action"]["budget_mib"]) * MIB
            max_batches = int(plan["action"]["max_batches"])
            mem_avail_t0 = _num(t0, "host", "mem_available")
            attempts = []
            try:
                r = None
                parsed = None
                for attempt in range(2):
                    mem_now = read_meminfo().get("MemAvailable")
                    target_available = _action_target_available(
                        mem_avail_t0, mem_now, budget_bytes)
                    if target_available is None:
                        target_available = int(mem_avail_t0) + budget_bytes
                    cmd = [args.cli, "--clean", "--mode", arm, "--no-anon",
                           "--scope", record["scope_rel"],
                           "--target-available", str(target_available),
                           "--max-request", str(budget_bytes),
                           "--max-batches", str(max_batches), "--json"]
                    r = subprocess.run(cmd, capture_output=True, text=True,
                                       timeout=args.action_timeout)
                    parsed = None
                    try:
                        parsed = json.loads(r.stdout)
                    except ValueError:
                        parsed = None
                    attempts.append({
                        "target_available": target_available,
                        "rc": r.returncode,
                        "status": (parsed or {}).get("status")
                        if isinstance(parsed, dict) else None,
                        "stop": (parsed or {}).get("stop")
                        if isinstance(parsed, dict) else None,
                        "batches": (parsed or {}).get("batches")
                        if isinstance(parsed, dict) else None,
                        "accepted_bytes": (parsed or {}).get("accepted_bytes")
                        if isinstance(parsed, dict) else None,
                    })
                    if (attempt == 0 and isinstance(parsed, dict) and
                            parsed.get("status") == 0 and
                            parsed.get("stop") == "target_met" and
                            (parsed.get("batches") or 0) == 0):
                        continue
                    break
                cls = classify_cli_result(r.returncode, parsed)
                record["action"] = {
                    "kind": "cli", "mode": arm, "rc": r.returncode,
                    "duration_s": time.monotonic() - action_start,
                    "result": parsed,
                    "classification": cls,
                    "stderr": r.stderr[-1000:],
                    "attempts": attempts,
                }
                if not cls["valid"]:
                    record["valid"] = False
                    record["invalid_reasons"].extend(cls["reasons"])
                if cls["no_action"]:
                    record["no_action"] = True
                if cls["fatal"]:
                    record["safety_stop"] = {
                        "source": "cli", "at": "action",
                        "stop": cls["stop"], "status": cls["status"],
                        "reasons": cls["reasons"],
                    }
                if isinstance(parsed, dict):
                    cand = parsed.get("candidate_audit")
                    if not isinstance(cand, list):
                        record["valid"] = False
                        record["invalid_reasons"].append(
                            "missing_candidate_audit")
                    else:
                        eligible_scope = any(
                            isinstance(c, dict) and
                            c.get("scope") == record["scope_rel"] and
                            c.get("eligible") for c in cand)
                        batches = parsed.get("batch_records")
                        acted_scope = isinstance(batches, list) and any(
                            isinstance(b, dict) and
                            b.get("scope") == record["scope_rel"] and
                            (_num(b, "requested_bytes") or 0) > 0
                            for b in batches)
                        accepted = _num(parsed, "accepted_bytes") or 0
                        acted = acted_scope and accepted > 0 and not cls["no_action"]
                        if not eligible_scope and not acted:
                            record["valid"] = False
                            record["invalid_reasons"].append(
                                "workload_scope_not_eligible")
            except subprocess.TimeoutExpired:
                cls = classify_cli_result(1, None)
                record["action"] = {
                    "kind": "cli", "mode": arm, "rc": None,
                    "duration_s": time.monotonic() - action_start,
                    "result": None, "classification": cls,
                    "stderr": "timeout",
                }
                record["valid"] = False
                record["invalid_reasons"].extend(cls["reasons"])
                record["safety_stop"] = {
                    "source": "cli", "at": "action", "stop": "timeout",
                    "status": None, "reasons": cls["reasons"],
                }
        t1_end = time.monotonic()
        t1 = snapshot(fx["cgroup"], fx["progress_path"],
                      action_start, t1_end, 1,
                      samples_path=fx["samples_path"])
        record["samples"]["t1"] = t1
        live_host_io = arm != "control"
        if not record["safety_stop"]:
            gate = (_safety_gate(t1, t0, cfg) +
                    _runtime_gate(t1, t0, t0, cfg,
                                  include_host_io=live_host_io,
                                  scope_baseline=t1))
            if gate:
                record["safety_stop"] = {
                    "source": "host", "at": "t1", "reasons": gate,
                    "previous": "t0",
                }
                record["valid"] = False
                record["invalid_reasons"].append("safety_stop_t1")
        prev_mono = t1_end
        prev_label = "t1"
        prev_snap = t1
        if not record["safety_stop"]:
            for label, secs in (("30", 30.0), ("60", 60.0), ("300", 300.0)):
                target = t1_end + secs
                poll_s = max(0.05, float(cfg.get("poll_interval_s", 0.5)))
                probe_mono = prev_mono
                probe_snap = prev_snap
                stopped = False
                while time.monotonic() < target:
                    time.sleep(min(poll_s, max(0.05, target - time.monotonic())))
                    now = time.monotonic()
                    probe = _host_probe(fx["samples_path"], probe_mono, now,
                                        cg=fx["cgroup"])
                    gate = (_safety_gate(probe, t0, cfg) +
                            _runtime_gate(probe, t0, probe_snap, cfg,
                                          include_host_io=live_host_io,
                                          scope_baseline=t1))
                    if gate:
                        record["safety_stop"] = {
                            "source": "host",
                            "at": f"during_{label}",
                            "reasons": gate,
                            "previous": prev_label,
                            "monotonic": now,
                            "probe": probe,
                        }
                        record["valid"] = False
                        record["invalid_reasons"].append(
                            f"safety_stop_during_{label}")
                        stopped = True
                        break
                    probe_mono = now
                    probe_snap = probe
                if stopped:
                    break
                end_mono = time.monotonic()
                snap = snapshot(fx["cgroup"], fx["progress_path"],
                                prev_mono, end_mono, 1,
                                samples_path=fx["samples_path"])
                record["samples"][label] = snap
                gate = (_safety_gate(snap, t0, cfg) +
                        _runtime_gate(snap, t0, prev_snap, cfg,
                                      include_host_io=live_host_io,
                                      scope_baseline=t1))
                if gate:
                    record["safety_stop"] = {
                        "source": "host", "at": label, "reasons": gate,
                        "previous": prev_label,
                    }
                    record["valid"] = False
                    record["invalid_reasons"].append(f"safety_stop_{label}")
                    break
                prev_mono = end_mono
                prev_label = label
                prev_snap = snap
    finally:
        final = stop_workload(fx)
        record["workload"] = final or {}
        if not final:
            record["valid"] = False
            record["invalid_reasons"].append("missing_workload_final")
        elif not (final.get("verify") or {}).get("ok"):
            record["valid"] = False
            record["invalid_reasons"].append("workload_integrity_failed")
        if args.out and os.path.exists(fx["samples_path"]):
            try:
                os.makedirs(args.out, exist_ok=True)
                raw_path = os.path.join(
                    args.out, f"latency-block-{block}-{arm}.jsonl")
                shutil.copyfile(fx["samples_path"], raw_path)
                record["latency_samples_file"] = raw_path
                h = hashlib.sha256()
                with open(raw_path, "rb") as rf:
                    for chunk in iter(lambda: rf.read(1024 * 1024), b""):
                        h.update(chunk)
                record["latency_samples_sha256"] = h.hexdigest()
            except OSError:
                pass
        if args.keep_workdir:
            record["workdir"] = fx["workdir"]
        else:
            shutil.rmtree(fx["workdir"], ignore_errors=True)
    return record

def _csv_rows(records):
    yield ["block", "arm", "label", "metric", "value"]
    for rec in records:
        for label in POST_LABELS:
            for metric in METRICS:
                yield [rec.get("block"), rec.get("arm"), label, metric,
                       metric_value(rec, label, metric)]


def write_outputs(out_dir, plan, records, analysis, meta):
    os.makedirs(out_dir, exist_ok=True)
    files = {}
    plan_path = os.path.join(out_dir, "plan.json")
    with open(plan_path, "w", encoding="utf-8") as f:
        json.dump(plan, f, indent=1, sort_keys=True)
    files["plan.json"] = plan_path
    records_path = os.path.join(out_dir, "records.json")
    with open(records_path, "w", encoding="utf-8") as f:
        json.dump({"meta": meta, "records": records}, f, indent=1,
                  sort_keys=True)
    files["records.json"] = records_path
    analysis_path = os.path.join(out_dir, "analysis.json")
    with open(analysis_path, "w", encoding="utf-8") as f:
        json.dump(analysis, f, indent=1, sort_keys=True)
    files["analysis.json"] = analysis_path
    csv_path = os.path.join(out_dir, "samples.csv")
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        for row in _csv_rows(records):
            w.writerow(row)
    files["samples.csv"] = csv_path
    manifest = []
    for name, path in files.items():
        h = hashlib.sha256()
        with open(path, "rb") as f:
            while True:
                block = f.read(1024 * 1024)
                if not block:
                    break
                h.update(block)
        manifest.append(f"{h.hexdigest()}  {name}")
    manifest_path = os.path.join(out_dir, "manifest.sha256")
    with open(manifest_path, "w", encoding="utf-8") as f:
        f.write("\n".join(manifest) + "\n")
    return files


def run_experiment(args, cfg):
    pilot = bool(getattr(args, "pilot", False))
    cfg = merge_cfg(cfg)
    cfg["real_host"] = True
    fixture_bytes = ((args.cold_mib + args.hot_mib + args.anon_mib) * MIB)
    plan = make_plan(seed=args.seed, blocks=args.blocks,
                     cold_mib=args.cold_mib, hot_mib=args.hot_mib,
                     anon_mib=args.anon_mib, budget_mib=args.budget_mib,
                     max_batches=args.max_batches, age_s=args.age,
                     cfg=cfg, pilot=pilot)
    meta = {
        "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "kernel_release": os.uname().release,
        "commit": args.commit,
        "image": args.image,
        "owner_approved": True,
        "execution_environment": "real_host",
        "pilot": pilot,
        "cli": args.cli,
        "preflight": preflight(args.workroot,
                               fixture_bytes=fixture_bytes),
        "workload_script": "scripts/r19c_workload.py",
        "workload_version": "R19-C-v1",
    }
    os.makedirs(args.workroot, exist_ok=True)
    records = []
    for block, order in enumerate(plan["order"]):
        for arm in order:
            print(f"== block {block} arm {arm} ==", flush=True)
            rec = run_arm(block, arm, args, cfg, plan)
            records.append(rec)
            analysis = analyze(records, cfg, required_blocks=10,
                               pilot=pilot)
            write_outputs(args.out, plan, records, analysis, meta)
    analysis = analyze(records, cfg, required_blocks=10, pilot=pilot)
    write_outputs(args.out, plan, records, analysis, meta)
    return analysis


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--preflight", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--analyze", default=None,
                    help="read a JSON records file or a result JSON object")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--owner-approved", action="store_true")
    ap.add_argument("--pilot", action="store_true",
                    help="allow fewer than 10 blocks for real-host pilot "
                         "validation; analysis still requires 10 blocks and "
                         "never claims benefit")
    ap.add_argument("--out", default=None)
    ap.add_argument("--workroot", default=None)
    ap.add_argument("--cli", default=str(ROOT / "build" / "memreduct-cli"))
    ap.add_argument("--seed", type=int, default=20261229)
    ap.add_argument("--blocks", type=int, default=10)
    ap.add_argument("--cold-mib", type=int, default=256)
    ap.add_argument("--hot-mib", type=int, default=16)
    ap.add_argument("--anon-mib", type=int, default=64)
    ap.add_argument("--budget-mib", type=int, default=128)
    ap.add_argument("--max-batches", type=int, default=8)
    ap.add_argument("--age", type=float, default=5.0)
    ap.add_argument("--settle-s", type=float, default=300.0)
    ap.add_argument("--action-timeout", type=float, default=180.0)
    ap.add_argument("--commit", default=None)
    ap.add_argument("--image", default="real-host")
    ap.add_argument("--keep-workdir", action="store_true")
    args = ap.parse_args(argv)
    if args.plan:
        print(json.dumps({"read_only": True, "plan": make_plan(
            seed=args.seed, blocks=args.blocks, cold_mib=args.cold_mib,
            hot_mib=args.hot_mib, anon_mib=args.anon_mib,
            budget_mib=args.budget_mib, max_batches=args.max_batches,
            age_s=args.age, cfg={"real_host": True},
            pilot=args.pilot)}, indent=1))
        return 0
    fixture_bytes = ((args.cold_mib + args.hot_mib + args.anon_mib) * MIB)
    if args.preflight:
        print(json.dumps(preflight(args.workroot,
                                   fixture_bytes=fixture_bytes), indent=1))
        return 0
    if args.analyze:
        data = _read_json(args.analyze)
        if data is None:
            print("cannot read analyze input", file=sys.stderr)
            return 2
        records = data.get("records", data) if isinstance(data, dict) else data
        if not isinstance(records, list):
            print("analyze input must contain records list", file=sys.stderr)
            return 2
        cfg = data.get("analysis_config") if isinstance(data, dict) else None
        cfg = dict(cfg) if isinstance(cfg, dict) else {}
        meta = (data.get("meta") or {}) if isinstance(data, dict) else {}
        if meta.get("execution_environment") == "real_host":
            cfg["real_host"] = True
        pilot = bool(meta.get("pilot"))
        print(json.dumps(analyze(records, cfg or None, pilot=pilot), indent=1))
        return 0
    if args.run:
        if not args.owner_approved:
            print("refusing to run: R19-C requires --owner-approved on the "
                  "current real host", file=sys.stderr)
            return 2
        pf = preflight(args.workroot, fixture_bytes=fixture_bytes)
        if pf["blocked"]:
            print(json.dumps({
                "refused": True,
                "reason": "real_host_preflight_blocked",
                "preflight": pf,
                "note": "no workload started; no cgroup or host setting changed",
            }, indent=1), file=sys.stderr)
            return 2
        if not args.out or not args.workroot:
            print("refusing to run: --out and --workroot are required",
                  file=sys.stderr)
            return 2
        if args.blocks < 1:
            print("refusing to run: at least 1 block is required",
                  file=sys.stderr)
            return 2
        if args.blocks < 10 and not args.pilot:
            print("refusing to run: at least 10 paired blocks are required "
                  "unless --pilot is passed for real-host validation",
                  file=sys.stderr)
            return 2
        if args.pilot and args.blocks >= 10:
            print("refusing to run: --pilot requires fewer than 10 blocks; "
                  "omit --pilot for the full 10-block protocol",
                  file=sys.stderr)
            return 2
        if not args.commit:
            print("refusing to run: --commit is required for traceability",
                  file=sys.stderr)
            return 2
        run_experiment(args, merge_cfg())
        return 0
    pf = preflight(args.workroot, fixture_bytes=fixture_bytes)
    print(json.dumps({
        "dry_run": True,
        "read_only": True,
        "plan": make_plan(seed=args.seed, blocks=args.blocks,
                          cold_mib=args.cold_mib, hot_mib=args.hot_mib,
                          anon_mib=args.anon_mib, budget_mib=args.budget_mib,
                          max_batches=args.max_batches, age_s=args.age,
                          cfg={"real_host": True}, pilot=args.pilot),
        "preflight": pf,
        "would_run": False,
        "note": "no workload started, no cgroup written, no swap/ZRAM change; "
                "real execution on the current host requires --owner-approved, "
                "--out, --workroot and --commit",
    }, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
