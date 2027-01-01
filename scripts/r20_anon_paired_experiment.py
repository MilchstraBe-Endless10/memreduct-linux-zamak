#!/usr/bin/env python3
"""R20 real-host paired anon/ZRAM effect validation: plan/preflight/analyze/run.

Protocol summary:
  - runs on the current real machine inside the user's delegated cgroup v2
    subtree, using bounded self-owned workload scopes and the product's
    explicit opt-in anon reclaim path (`--allow-anon`);
  - arms: control (no cleanup) and anon (product Smart with `--allow-anon`);
  - randomized balanced blocks; every block contains control and anon exactly
    once in a seeded order;
  - each arm starts the same bounded anon fixture, primes inactive_anon with
    a reversible per-scope memory.high write and immediately restores max;
  - observations at T0 (before action), T1 (after action), +30s, +60s, +300s
    on host, scope and workload; all windows carry monotonic start/end and
    sample count; incomplete windows are unknown;
  - primary host analysis: control-adjusted difference-in-differences for
    host MemAvailable at T1/30/60/300 with mean/median/stdev/95% CI and
    retained invalid/anomalous blocks;
  - mechanism endpoint: control-adjusted scope-local anon reduction at T1;
  - safety: scope-local refault, workload latency/errors and the host
    MemAvailable hard floor remain real-time safety gates; host-wide PSI,
    refault, swap/ZRAM and disk-swap activity are recorded and reported as
    control-adjusted descriptive outcomes; a pilot or incomplete experiment
    never claims host net benefit.

Safety: --plan, --preflight, --dry-run and --analyze are read-only and never
start a workload, write a cgroup or touch swap/ZRAM.  --run refuses unless
preflight is unblocked, --owner-approved is passed, and explicit
--out/--workroot/--commit plus an executable --cli are given.
"""
import argparse
import csv
import hashlib
import json
import os
import pathlib
import random
import shutil
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
MIB = 1024 * 1024
GIB = 1024 * MIB
sys.path.insert(0, str(SCRIPTS))
import r12_anon_experiment as r12  # noqa: E402
import r19c_effect_experiment as r19c  # noqa: E402

ARMS = ("control", "anon")
POST_LABELS = ("t1", "30", "60", "300")
SAMPLE_KEYS = ("t0",) + POST_LABELS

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
    "scope_anon_delta",
    "scope_inactive_anon_delta",
    "scope_active_anon_delta",
    "scope_swap_current_delta",
    "scope_current_delta",
    "scope_file_delta",
    "scope_workingset_refault_file_delta",
    "scope_workingset_refault_anon_delta",
    "swap_used_delta",
    "zram_used_delta",
    "zram_orig_delta",
    "zram_compr_delta",
    "workload_p95_ms_delta",
    "workload_p99_ms_delta",
    "workload_errors_delta",
)

DEFAULT_CFG = dict(r19c.DEFAULT_CFG)
DEFAULT_CFG.update({
    "required_blocks": 10,
    "min_mechanism_blocks": 3,
    "min_mem_available_benefit_bytes": 8 * MIB,
    "min_scope_anon_reduction_bytes": 8 * MIB,
    "min_prime_inactive_anon_bytes": 40 * MIB,
})

CLI_FATAL_STOPS_R20 = set(r19c.CLI_FATAL_STOPS) | {
    "refault_high", "refault_unknown",
}
CLI_REFUSED_STOPS_R20 = set(r19c.CLI_REFUSED_STOPS) | {"no_anon"}


def merge_cfg(cfg=None):
    out = dict(DEFAULT_CFG)
    if cfg:
        out.update(cfg)
    return out


def _num(obj, *path):
    return r19c._num(obj, *path)


def make_plan(seed=20270101, blocks=10, arms=ARMS, samples_s=(0, 30, 60, 300),
              cold_mib=1, hot_mib=1, anon_mib=96, budget_mib=64,
              max_batches=3, age_s=0.0, prime_high_mib=80,
              min_prime_inactive_mib=40, cfg=None, pilot=False):
    if blocks < 1:
        raise ValueError("blocks must be >= 1")
    arms = list(arms)
    if arms != list(ARMS) or len(set(arms)) != len(arms):
        raise ValueError("arms must be exactly control and anon")
    if cold_mib < 1 or hot_mib < 1 or anon_mib < 1:
        raise ValueError("invalid fixture sizes")
    if budget_mib < 1 or max_batches < 1 or age_s < 0:
        raise ValueError("invalid action/age settings")
    if prime_high_mib < 1 or prime_high_mib >= anon_mib:
        raise ValueError("prime_high_mib must be >= 1 and < anon_mib")
    if min_prime_inactive_mib < 1 or min_prime_inactive_mib > anon_mib:
        raise ValueError("min_prime_inactive_mib out of range")
    rng = random.Random(seed)
    order = []
    for _ in range(blocks):
        perm = list(arms)
        rng.shuffle(perm)
        order.append(perm)
    merged = merge_cfg(cfg)
    return {
        "protocol_version": "R20-anon-paired-v1-pilot" if pilot else "R20-anon-paired-v1",
        "execution_environment": "real_host",
        "pilot": bool(pilot),
        "design": "randomized balanced blocks: every block contains control "
                  "and anon exactly once; within-block order shuffled by "
                  "recorded seed",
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
            "prime": {
                "method": "scope_memory_high_then_max",
                "high_mib": prime_high_mib,
                "min_inactive_anon_mib": min_prime_inactive_mib,
                "restore_high": "max",
                "timeout_s": 10.0,
            },
        },
        "action": {
            "anon": "memreduct-cli --clean --mode smart --allow-anon --scope "
                    "<workload-scope> --target-available "
                    "<t0_mem_available + budget_bytes> --max-request <budget> "
                    "--max-batches <max-batches> --json",
            "control": "no cleanup; same workload, priming and observation "
                       "schedule",
            "budget_mib": budget_mib,
            "max_batches": max_batches,
            "target_rule": "explicit --target-available = max(T0 "
                           "MemAvailable, action-time MemAvailable) + "
                           "budget_bytes, with one retry on zero-action "
                           "target_met from a host-background jump; never "
                           "increases budget or relaxes protection gates",
            "allow_anon": True,
            "no_anon": False,
            "no_drop_caches": True,
            "no_swap_zram_changes": True,
        },
        "analysis_config": merged,
        "host_background_policy": "recorded_and_control_adjusted_not_a_blocking_gate",
        "primary_metric": "mem_available_delta",
        "mechanism_metric": "scope_anon_delta",
        "timepoint_rule": "T0 before action; T1 after action; +30/+60/+300 "
                          "seconds after T1; all windows record monotonic "
                          "start/end and sample count",
        "acceptance": {
            "required_blocks": merged["required_blocks"],
            "min_mechanism_blocks": merged["min_mechanism_blocks"],
            "benefit": "control-adjusted MemAvailable mean >= "
                       "min_mem_available_benefit_bytes and 95% CI low > 0 "
                       "at T1; 30/60/300 reported separately",
            "mechanism": "control-adjusted scope anon delta mean <= "
                         "-min_scope_anon_reduction_bytes and 95% CI high < 0 "
                         "at T1 with at least min_mechanism_blocks valid pairs",
            "safety": "real-host: no scope-local refault, workload latency/"
                      "error or host MemAvailable hard-floor gate violation; "
                      "host-wide PSI/refault/swap/ZRAM recorded and "
                      "control-adjusted",
            "inconclusive": "incomplete blocks/windows/observations or "
                            "benefit cannot be distinguished from natural drift",
            "fail": "any safety gate violation or explicit protocol failure",
        },
        "safety_boundaries": [
            "current real host inside the user's delegated cgroup v2 app.slice",
            "only existing bounded per-scope anon reclaim path with explicit "
            "--allow-anon; no global drop_caches",
            "no swapoff, ZRAM creation/removal/resize, swappiness/priority/"
            "mem_limit changes",
            "no system PAGEOUT, no kill/freeze/inject, no root helper/daemon",
            "per-scope memory.high is written only on the throwaway workload "
            "scope and restored to max before T0; no host setting changes",
            "stop on any safety gate; never chase an 8-9 GiB used-memory target",
            "missing/invalid observations remain unknown; never fabricate data",
        ],
        "owner_approval_required": [
            "running a real anon reclaim effect experiment on the current host",
        ],
        "claims": {
            "net_benefit": False,
            "scope_anon_reduction": False,
            "sustained_benefit": False,
            "performance_improvement": False,
        },
    }


def preflight(workroot=None, fixture_bytes=0):
    pf = r19c.preflight(workroot, fixture_bytes=fixture_bytes)
    pf["safety"]["allow_anon"] = True
    pf["safety"]["no_anon"] = False
    pf["note"] = ("Read-only preflight on the current real host; no workload "
                  "was run, no cgroup was written and no swap/ZRAM setting "
                  "was changed.")
    return pf


def _scope_rel(cg):
    return r19c._scope_rel(cg)


def _read_scope_stat(cg):
    return r19c._read_scope_memory_stat(cg)


def _read_scope_swap_current(cg):
    try:
        with open(os.path.join(cg, "memory.swap.current"), encoding="ascii") as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def prime_inactive_anon(cg, fixture, timeout_s=None):
    """Prime inactive_anon with a reversible per-scope memory.high write."""
    prime = fixture["prime"]
    target = int(prime["high_mib"]) * MIB
    min_inactive = int(prime["min_inactive_anon_mib"]) * MIB
    timeout = float(prime.get("timeout_s", 10.0) if timeout_s is None
                    else timeout_s)
    info = {
        "method": "scope_memory_high_then_max",
        "high_target_bytes": target,
        "min_inactive_anon_bytes": min_inactive,
        "high_written": False,
        "max_restored": False,
        "before": {},
        "after": {},
        "waited_ms": None,
        "ok": False,
        "reason": None,
    }
    before = _read_scope_stat(cg)
    info["before"] = {
        "anon": before.get("anon"),
        "inactive_anon": before.get("inactive_anon"),
        "active_anon": before.get("active_anon"),
        "swap_current": _read_scope_swap_current(cg),
    }
    high_path = os.path.join(cg, "memory.high")
    started = time.monotonic()
    try:
        with open(high_path, "w", encoding="ascii") as f:
            f.write(str(target))
        info["high_written"] = True
    except OSError as exc:
        info["reason"] = f"memory_high_write_failed:{exc}"
    if info["high_written"]:
        try:
            while time.monotonic() - started < timeout:
                stat = _read_scope_stat(cg)
                inactive = stat.get("inactive_anon")
                if inactive is not None and inactive >= min_inactive:
                    break
                time.sleep(0.05)
        finally:
            try:
                with open(high_path, "w", encoding="ascii") as f:
                    f.write("max")
                info["max_restored"] = True
            except OSError as exc:
                info["reason"] = f"memory_high_restore_failed:{exc}"
    info["waited_ms"] = round((time.monotonic() - started) * 1000.0, 3)
    after = _read_scope_stat(cg)
    info["after"] = {
        "anon": after.get("anon"),
        "inactive_anon": after.get("inactive_anon"),
        "active_anon": after.get("active_anon"),
        "swap_current": _read_scope_swap_current(cg),
    }
    if info["reason"] is None:
        inactive = after.get("inactive_anon")
        anon = after.get("anon")
        if inactive is None or anon is None:
            info["reason"] = "missing_scope_anon_stats"
        elif inactive < min_inactive:
            info["reason"] = (
                f"inactive_anon_below_threshold:{inactive}<{min_inactive}")
        elif not info["max_restored"]:
            info["reason"] = "memory_high_not_restored"
        else:
            info["ok"] = True
    return info


def classify_cli_result(rc, parsed):
    out = r19c.classify_cli_result(rc, parsed)
    if not isinstance(parsed, dict):
        return out
    stop = parsed.get("stop")
    if stop in CLI_FATAL_STOPS_R20:
        out.update({
            "valid": False,
            "fatal": True,
            "stop": stop,
            "reasons": [f"cli_safety_stop:{stop}"],
        })
        return out
    if stop in CLI_REFUSED_STOPS_R20:
        out.update({
            "valid": False,
            "no_action": True,
            "stop": stop,
            "reasons": [f"cli_refused:{stop}"],
        })
    return out


def metric_value(rec, label, metric):
    samples = rec.get("samples") or {}
    base = samples.get("t0")
    sample = samples.get(label)
    if not isinstance(base, dict) or not isinstance(sample, dict):
        return None
    b_scope = base.get("scope") or {}
    s_scope = sample.get("scope") or {}
    mapping = {
        "scope_anon_delta": ("anon", r19c._gauge_delta),
        "scope_inactive_anon_delta": ("inactive_anon", r19c._gauge_delta),
        "scope_active_anon_delta": ("active_anon", r19c._gauge_delta),
        "scope_workingset_refault_anon_delta": (
            "workingset_refault_anon", r19c._counter_delta),
    }
    if metric in mapping:
        key, fn = mapping[metric]
        return fn(_num(b_scope, key), _num(s_scope, key))
    return r19c.metric_value(rec, label, metric)


def action_summary(rec):
    arm = rec.get("arm")
    action = rec.get("action") or {}
    if arm == "control":
        return {"kind": "none", "rc": action.get("rc"),
                "duration_s": action.get("duration_s")}
    result = action.get("result")
    if not isinstance(result, dict):
        result = {}
    accepted = _num(result, "accepted_bytes")
    observed_anon = _num(result, "observed_anon_bytes")
    requested = _num(result, "requested_bytes")
    cand = result.get("candidate_audit")
    eligible = 0
    if isinstance(cand, list):
        eligible = sum(1 for c in cand if isinstance(c, dict) and
                       c.get("eligible"))
    ratio = None
    if accepted is not None and observed_anon is not None and observed_anon > 0:
        ratio = accepted / observed_anon
    return {
        "kind": action.get("kind", "cli"),
        "rc": action.get("rc"),
        "status": result.get("status"),
        "stop": result.get("stop"),
        "execution_outcome_name": result.get("execution_outcome_name"),
        "anon_policy": result.get("anon_policy"),
        "allow_anon": result.get("allow_anon"),
        "target_kind": result.get("target_kind"),
        "target_bytes": result.get("target_bytes"),
        "classification": action.get("classification"),
        "requested_bytes": requested,
        "accepted_bytes": accepted,
        "observed_anon_bytes": observed_anon,
        "accepted_over_observed": ratio,
        "kernel_accepted_without_scope_observation": bool(
            accepted is not None and accepted > 0 and
            observed_anon is not None and observed_anon == 0),
        "batches": _num(result, "batches"),
        "candidate_count": result.get("candidate_count"),
        "eligible_candidates": eligible,
        "duration_ms": result.get("duration_ms"),
        "scope_anon_delta_bytes": result.get("scope_anon_delta_bytes"),
        "scope_swap_delta_bytes": result.get("scope_swap_delta_bytes"),
        "scope_refault_anon_pages": result.get("scope_refault_anon_pages"),
        "host_mem_available_delta": result.get("mem_available_delta"),
        "host_swap_out_pages": result.get("swap_out_pages"),
        "host_refault_anon_pages": result.get("refault_anon_pages"),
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
    base_claims = {
        "net_benefit_claimed": False,
        "scope_anon_reduction_claimed": False,
        "sustained_benefit_claimed": False,
        "performance_improvement_claimed": False,
    }
    if not records:
        return {
            "protocol_version": "R20-anon-paired-v1",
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
            "complete_blocks": 0,
            "mechanism_supported": False,
            "mechanism_verdict": "INCONCLUSIVE",
            "arm_verdicts": {},
            "action_summary": {},
            "claims": dict(base_claims, note="no records: NOT RUN, no claim"),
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
    action_summaries = {"control": [], "anon": []}
    for block in sorted(blocks, key=lambda x: str(x)):
        arms = blocks[block]
        ctrl = arms.get("control")
        if isinstance(ctrl, dict):
            action_summaries["control"].append(action_summary(ctrl))
        rec = arms.get("anon")
        if isinstance(rec, dict):
            action_summaries["anon"].append(action_summary(rec))
        entry = {
            "block": block,
            "arm": "anon",
            "valid": True,
            "invalid_reasons": [],
            "missing_metrics": [],
            "adjusted": {},
            "safety": {"violations": [], "missing": []},
            "action": action_summary(rec) if isinstance(rec, dict) else None,
            "benefit": {},
        }
        if isinstance(rec, dict) and rec.get("safety_stop"):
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
                        if not e["valid"]:
                            continue
                        v = e["adjusted"].get(label, {}).get(metric)
                        if v is not None:
                            vals.append(v)
                aggregate[arm][label][metric] = r19c.summarize(vals)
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
        ok = len(entries) == 1 and isinstance(arms.get("control"), dict)
        for e in entries:
            if not e["valid"] or e["missing_metrics"]:
                ok = False
        if ok:
            complete_blocks += 1
    complete = (complete_blocks >= cfg["required_blocks"] and
                len(blocks) >= cfg["required_blocks"] and
                not duplicates)
    safety_fail = bool(global_safety_stops)
    entries = [e for e in per_block if e["arm"] == "anon"]
    valid_entries = [e for e in entries if e["valid"]]
    safety_violations = []
    missing_safety = []
    for e in entries:
        safety_violations.extend(e["safety"]["violations"])
        missing_safety.extend(e["safety"]["missing"])
    if safety_violations:
        safety_fail = True
    t1_mem = aggregate["anon"]["t1"]["mem_available_delta"]
    benefit_supported = bool(
        t1_mem["n"] >= cfg["required_blocks"] and
        t1_mem["mean"] is not None and
        t1_mem["mean"] >= cfg["min_mem_available_benefit_bytes"] and
        t1_mem["ci95_low"] is not None and
        t1_mem["ci95_low"] > 0)
    t1_anon = aggregate["anon"]["t1"]["scope_anon_delta"]
    scope_anon_reduction_supported = bool(
        t1_anon["n"] >= cfg["min_mechanism_blocks"] and
        t1_anon["mean"] is not None and
        t1_anon["mean"] <= -cfg["min_scope_anon_reduction_bytes"] and
        t1_anon["ci95_high"] is not None and
        t1_anon["ci95_high"] < 0)
    mechanism_complete = bool(
        len(valid_entries) >= cfg["min_mechanism_blocks"] and
        all(not e["missing_metrics"] for e in valid_entries))
    mechanism_supported = bool(
        not safety_fail and mechanism_complete and
        scope_anon_reduction_supported)
    mechanism_verdict = ("FAIL" if safety_fail else
                         "PASS" if mechanism_supported else "INCONCLUSIVE")
    duration = []
    for label in labels:
        s = aggregate["anon"][label]["mem_available_delta"]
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
    else:
        verdict = "INCONCLUSIVE"
    reasons = []
    if duplicates:
        reasons.append("duplicate_arm_records")
    if complete_blocks < cfg["required_blocks"]:
        reasons.append(
            f"incomplete_blocks:{complete_blocks}/{cfg['required_blocks']}")
    if not complete:
        if not any("incomplete_blocks" in r for r in reasons):
            reasons.append("incomplete_protocol")
    if safety_fail:
        reasons.append("safety_gate_violation")
        verdict = "FAIL"
    elif not complete:
        verdict = "INCONCLUSIVE"
    elif benefit_supported:
        verdict = "PASS"
    else:
        verdict = "INCONCLUSIVE"
        reasons.append("benefit_not_distinguishable_from_drift")
    if pilot and verdict != "FAIL":
        if verdict == "PASS":
            verdict = "INCONCLUSIVE"
        if "pilot_only_no_benefit_claim" not in reasons:
            reasons.append("pilot_only_no_benefit_claim")
    arm_verdict = {
        "arm": "anon",
        "verdict": verdict,
        "complete": arm_complete,
        "valid_blocks": len(valid_entries),
        "required_blocks": cfg["required_blocks"],
        "benefit_supported_at_t1": benefit_supported,
        "benefit_supported_labels": duration,
        "sustained_through": sustained_through,
        "safety_violations": safety_violations,
        "missing_safety_observations": sorted(set(missing_safety)),
        "t1_mem_available_adjusted": t1_mem,
        "t1_scope_anon_adjusted": t1_anon,
        "scope_anon_reduction_supported": scope_anon_reduction_supported,
        "mechanism_verdict": mechanism_verdict,
    }
    if verdict == "PASS":
        next_step = ("control-adjusted host MemAvailable benefit at T1 with "
                     "no safety violation; report all timepoint CIs and do "
                     "not claim sustained or universal benefit from one run")
    elif verdict == "FAIL":
        next_step = "stop; investigate safety gate failure before further runs"
    elif mechanism_supported:
        next_step = ("scope-local anon reduction supported without safety "
                     "violations; do not claim host net benefit; complete "
                     "remaining paired blocks before any net-benefit claim")
    else:
        next_step = ("do not claim net benefit; complete missing blocks/"
                     "windows or repeat on the current real host with "
                     "sufficient signal")
    return {
        "protocol_version": "R20-anon-paired-v1",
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
        "arm_verdicts": {"anon": arm_verdict},
        "action_summary": action_summaries,
        "analysis_config": cfg,
        "claims": {
            "net_benefit_claimed": bool(verdict == "PASS" and not pilot),
            "scope_anon_reduction_claimed": mechanism_supported,
            "sustained_benefit_claimed": False,
            "performance_improvement_claimed": False,
            "note": "difference-in-differences descriptive result; host PASS "
                    "means control-adjusted MemAvailable benefit with no "
                    "safety gate violation in this real-host experiment, not "
                    "a universal sustained or performance claim; mechanism "
                    "PASS means control-adjusted scope anon reduction without "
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


def start_workload(block, arm, args, plan, cfg=None):
    fixture = plan["fixture"]
    min_free = ((fixture["cold_mib"] + fixture["hot_mib"]) * MIB +
                512 * MIB)
    workdir = r19c._neutral_workload_root(
        getattr(args, "workroot", None), min_free)
    script = os.path.join(workdir, "probe.py")
    shutil.copyfile(str(ROOT / "scripts" / "r19c_workload.py"), script)
    unit = f"app-r20-anon-{int(time.time())}-{block}-{arm}"
    ready = os.path.join(workdir, "ready.json")
    progress = os.path.join(workdir, "progress.json")
    out = os.path.join(workdir, "workload.json")
    samples = os.path.join(workdir, "latency.jsonl")
    python = r19c._workload_python()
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
    if r19c._has_protected_token(" ".join(payload)):
        shutil.rmtree(workdir, ignore_errors=True)
        raise RuntimeError("workload path contains a protected process token")
    cmd = ["systemd-run", "--user", "--scope", "--quiet", "-u", unit, "--"] + payload
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True)
    floor = (cfg or DEFAULT_CFG)["min_host_mem_available_bytes"]
    wait_status = r19c._wait_file(ready, 120.0, proc,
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


def run_arm(block, arm, args, cfg, plan):
    fixture = plan["fixture"]
    fixture_bytes = ((fixture["cold_mib"] + fixture["hot_mib"] +
                      fixture["anon_mib"]) * MIB)
    need_mem = cfg["min_host_mem_available_bytes"] + fixture_bytes
    mem_avail = r19c.read_meminfo().get("MemAvailable")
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
            "comparability": None, "no_action": False, "priming": None,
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
            "comparability": None, "no_action": False, "priming": None,
        }
    record = {
        "block": block, "arm": arm, "unit": fx["unit"],
        "scope_rel": _scope_rel(fx["cgroup"]), "ready": fx["ready"],
        "valid": True, "invalid_reasons": [], "safety_stop": None,
        "samples": {}, "action": None, "workload": None,
        "comparability": None, "no_action": False, "priming": None,
    }
    try:
        priming = prime_inactive_anon(fx["cgroup"], fixture)
        record["priming"] = priming
        if not priming["ok"]:
            record["valid"] = False
            record["invalid_reasons"].append("anon_priming_failed")
            record["action"] = {"kind": "skipped_priming_failed"}
            return record
        prime_done = time.monotonic()
        record["prime_done_monotonic"] = prime_done
        if fixture.get("age_s", 0) > 0:
            time.sleep(fixture["age_s"])
        time.sleep(0.25)
        t0_start = time.monotonic()
        t0 = r19c.snapshot(fx["cgroup"], fx["progress_path"],
                           prime_done, t0_start, 1,
                           samples_path=fx["samples_path"])
        record["samples"]["t0"] = t0
        t0_gate = r19c._safety_gate(t0, t0, cfg)
        comparable = True
        comp_reasons = list(t0_gate)
        if _num(t0, "host", "mem_available") is None:
            comp_reasons.append("missing_host_mem_available")
        if _num(t0, "scope", "anon") is None:
            comp_reasons.append("missing_scope_anon")
        inactive_anon = _num(t0, "scope", "inactive_anon")
        if inactive_anon is None:
            comp_reasons.append("missing_scope_inactive_anon")
        elif inactive_anon < cfg["min_prime_inactive_anon_bytes"]:
            comp_reasons.append("inactive_anon_below_mechanism_floor")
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
                    mem_now = r19c.read_meminfo().get("MemAvailable")
                    target_available = r19c._action_target_available(
                        mem_avail_t0, mem_now, budget_bytes)
                    if target_available is None:
                        target_available = int(mem_avail_t0) + budget_bytes
                    cmd = [args.cli, "--clean", "--mode", "smart",
                           "--allow-anon", "--scope", record["scope_rel"],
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
                    "kind": "cli", "mode": "smart_anon", "rc": r.returncode,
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
                    if parsed.get("allow_anon") != 1:
                        record["valid"] = False
                        record["invalid_reasons"].append("anon_not_enabled")
                    cand = parsed.get("candidate_audit")
                    if not isinstance(cand, list):
                        record["valid"] = False
                        record["invalid_reasons"].append(
                            "missing_candidate_audit")
                    else:
                        eligible_scope = any(
                            isinstance(c, dict) and
                            c.get("scope") == record["scope_rel"] and
                            c.get("eligible") and
                            c.get("phase") == "anon" for c in cand)
                        batches = parsed.get("batch_records")
                        acted_scope = isinstance(batches, list) and any(
                            isinstance(b, dict) and
                            b.get("scope") == record["scope_rel"] and
                            (_num(b, "requested_bytes") or 0) > 0
                            for b in batches)
                        accepted = _num(parsed, "accepted_bytes") or 0
                        observed_anon = _num(
                            parsed, "observed_anon_bytes") or 0
                        acted = acted_scope and accepted > 0 and not cls["no_action"]
                        if not eligible_scope and not acted:
                            record["valid"] = False
                            record["invalid_reasons"].append(
                                "workload_scope_not_eligible")
                        if accepted > 0 and observed_anon <= 0:
                            record["valid"] = False
                            record["invalid_reasons"].append(
                                "zero_observed_anon")
                        scope_anon_delta = _num(
                            parsed, "scope_anon_delta_bytes")
                        if accepted > 0 and (
                                scope_anon_delta is None or
                                scope_anon_delta >= 0):
                            record["valid"] = False
                            record["invalid_reasons"].append(
                                "scope_anon_not_reduced")
            except subprocess.TimeoutExpired:
                cls = classify_cli_result(1, None)
                record["action"] = {
                    "kind": "cli", "mode": "smart_anon", "rc": None,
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
        t1 = r19c.snapshot(fx["cgroup"], fx["progress_path"],
                           action_start, t1_end, 1,
                           samples_path=fx["samples_path"])
        record["samples"]["t1"] = t1
        live_host_io = arm != "control"
        if not record["safety_stop"]:
            gate = (r19c._safety_gate(t1, t0, cfg) +
                    r19c._runtime_gate(t1, t0, t0, cfg,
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
                    probe = r19c._host_probe(fx["samples_path"], probe_mono, now,
                                             cg=fx["cgroup"])
                    gate = (r19c._safety_gate(probe, t0, cfg) +
                            r19c._runtime_gate(probe, t0, probe_snap, cfg,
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
                snap = r19c.snapshot(fx["cgroup"], fx["progress_path"],
                                     prev_mono, end_mono, 1,
                                     samples_path=fx["samples_path"])
                record["samples"][label] = snap
                gate = (r19c._safety_gate(snap, t0, cfg) +
                        r19c._runtime_gate(snap, t0, prev_snap, cfg,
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
        final = r19c.stop_workload(fx)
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
                     prime_high_mib=args.prime_high_mib,
                     min_prime_inactive_mib=args.min_prime_inactive_mib,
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
        "workload_version": "R20-anon-paired-v1",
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
                    help="allow fewer than 10 blocks for real-host validation; "
                         "analysis still requires 10 blocks for a host PASS "
                         "and pilot runs never claim net benefit")
    ap.add_argument("--out", default=None)
    ap.add_argument("--workroot", default=None)
    ap.add_argument("--cli", default=str(ROOT / "build" / "memreduct-cli"))
    ap.add_argument("--seed", type=int, default=20270101)
    ap.add_argument("--blocks", type=int, default=10)
    ap.add_argument("--cold-mib", type=int, default=1)
    ap.add_argument("--hot-mib", type=int, default=1)
    ap.add_argument("--anon-mib", type=int, default=96)
    ap.add_argument("--prime-high-mib", type=int, default=80)
    ap.add_argument("--min-prime-inactive-mib", type=int, default=40)
    ap.add_argument("--budget-mib", type=int, default=64)
    ap.add_argument("--max-batches", type=int, default=3)
    ap.add_argument("--age", type=float, default=0.0)
    ap.add_argument("--settle-s", type=float, default=300.0)
    ap.add_argument("--action-timeout", type=float, default=180.0)
    ap.add_argument("--commit", default=None)
    ap.add_argument("--image", default="real-host")
    ap.add_argument("--keep-workdir", action="store_true")
    args = ap.parse_args(argv)
    plan_kwargs = dict(
        seed=args.seed, blocks=args.blocks, cold_mib=args.cold_mib,
        hot_mib=args.hot_mib, anon_mib=args.anon_mib,
        budget_mib=args.budget_mib, max_batches=args.max_batches,
        age_s=args.age, prime_high_mib=args.prime_high_mib,
        min_prime_inactive_mib=args.min_prime_inactive_mib,
        cfg={"real_host": True}, pilot=args.pilot)
    if args.plan:
        print(json.dumps({"read_only": True, "plan": make_plan(**plan_kwargs)},
                         indent=1))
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
            print("refusing to run: R20 anon paired experiment requires "
                  "--owner-approved on the current real host", file=sys.stderr)
            return 2
        if not args.out or not args.workroot:
            print("refusing to run: --out and --workroot are required",
                  file=sys.stderr)
            return 2
        if not args.commit:
            print("refusing to run: --commit is required for traceability",
                  file=sys.stderr)
            return 2
        if not args.cli or not os.path.isfile(args.cli) or not os.access(args.cli, os.X_OK):
            print("refusing to run: --cli must be an executable file",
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
        pf = preflight(args.workroot, fixture_bytes=fixture_bytes)
        if pf["blocked"]:
            print(json.dumps({
                "refused": True,
                "reason": "real_host_preflight_blocked",
                "preflight": pf,
                "note": "no workload started; no cgroup or host setting changed",
            }, indent=1), file=sys.stderr)
            return 2
        run_experiment(args, merge_cfg())
        return 0
    pf = preflight(args.workroot, fixture_bytes=fixture_bytes)
    print(json.dumps({
        "dry_run": True,
        "read_only": True,
        "plan": make_plan(**plan_kwargs),
        "preflight": pf,
        "would_run": False,
        "note": "no workload started, no cgroup written, no swap/ZRAM change; "
                "real execution on the current host requires --owner-approved, "
                "--out, --workroot, --commit and an executable --cli",
    }, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
