#!/usr/bin/env python3
"""R13 effect-experiment method (plan / preflight / dry-run / analyze / run).

Method corrections over R12:
  - randomized balanced blocks: every block contains control, file and anon
    exactly once, with the within-block order shuffled by a recorded seed;
  - comparability checks before an arm runs (PSI, swap-out rate, disk-swap
    growth, zram health, MemAvailable); a non-comparable arm is retained as
    an invalid sample with its reasons instead of being silently dropped;
  - sampling at t0 / immediate / 30 / 60 / 300 s; the integrity re-read
    (SHA-256 verify) happens AFTER the 300 s sample and is reported
    separately from the sustained samples;
  - control-adjusted per-block deltas (arm minus the same block's control)
    with mean/median/stdev/95% CI; a single experiment never claims
    sustained benefit or performance improvement.

Safety: --plan, --preflight, --dry-run and --analyze are read-only and do
not start fixtures or write any cgroup.  --run starts throwaway user scopes
(app-r13-exp-*) and requires an approved experiment plan plus
--owner-approved; without it the script refuses before doing anything.
"""
import argparse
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
NATIVE = ROOT / "native"
SCRIPTS = ROOT / "scripts"
MIB = 1024 * 1024
GIB = 1024 * MIB

sys.path.insert(0, str(SCRIPTS))
import r12_anon_experiment as r12  # noqa: E402  (read-only snapshot helpers)

DEFAULT_CFG = {
    "min_mem_available_bytes": 512 * MIB,
    "max_psi_some_avg10": 10.0,
    "max_pswpout_pages_per_s": 2000.0,
    "min_zram_ratio": 1.2,
    "max_disk_swap_bytes_per_s": 8 * MIB,
    "min_inactive_fraction_percent": 40,
    "sufficient_inactive_fraction_percent": 60,
    "max_refault_pages_per_s": 64.0,
    "max_activate_pages_per_s": 32.0,
    "max_cold_psi_some_avg10": 5.0,
    "min_candidate_bytes": 16 * MIB,
    "cold_fraction_percent": 50,
}

T_CRIT = {
    1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447,
    7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228, 11: 2.201, 12: 2.179,
    13: 2.160, 14: 2.145, 15: 2.131, 16: 2.120, 17: 2.110, 18: 2.101,
    19: 2.093, 20: 2.086, 21: 2.080, 22: 2.074, 23: 2.069, 24: 2.064,
    25: 2.060, 26: 2.056, 27: 2.052, 28: 2.048, 29: 2.045, 30: 2.042,
}

METRICS = (
    "scope_anon_delta",
    "scope_file_delta",
    "scope_swap_current_delta",
    "major_faults_delta",
    "mem_available_delta",
    "zram_orig_delta",
    "zram_used_delta",
    "zram_physical_delta",
    "zram_logical_delta",
    "zram_compr_delta",
    "zram_swap_used_delta",
    "disk_swap_used_delta",
    "psi_some_avg10",
    "pswpout_delta",
    "pswpin_delta",
    "refault_anon_delta",
)

LABELS = ("immediate", "30", "60", "300")

STAGES = {
    1: {"label": "small", "anon_mib": 64, "file_mib": 32,
        "budget_mib": 32, "batch_mib": 16},
    2: {"label": "medium", "anon_mib": 192, "file_mib": 64,
        "budget_mib": 128, "batch_mib": 32},
    3: {"label": "large", "anon_mib": 384, "file_mib": 128,
        "budget_mib": 256, "batch_mib": 32},
}
ESCALATION_RULE = (
    "start at stage 1 (small); stage N+1 is allowed only after stage N "
    "passes safety checks and resources are sufficient; every real run "
    "requires explicit Owner approval")


def merge_cfg(cfg=None):
    out = dict(DEFAULT_CFG)
    if cfg:
        out.update(cfg)
    return out


def make_plan(seed=20261227, blocks=3, arms=("control", "file", "anon"),
              samples_s=(0, 30, 60, 300), anon_mib=384, file_mib=128,
              budget_mib=256, batch_mib=32, stage=None,
              distribution="high", cold_mode="none", active_fraction=0.0,
              fixture_seed=20261228, max_attempts=1):
    if stage is not None:
        if stage not in STAGES:
            raise ValueError("stage must be 1, 2 or 3")
        st = STAGES[stage]
        anon_mib = st["anon_mib"]
        file_mib = st["file_mib"]
        budget_mib = st["budget_mib"]
        batch_mib = st["batch_mib"]
    if distribution not in ("high", "medium", "low", "mixed"):
        raise ValueError("distribution must be high, medium, low or mixed")
    if cold_mode not in ("none", "madv-cold", "natural-age"):
        raise ValueError("cold_mode must be none, madv-cold or natural-age")
    if not (0.0 <= active_fraction <= 1.0):
        raise ValueError("active_fraction must be between 0 and 1")
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")
    arms = list(arms)
    rng = random.Random(seed)
    order = []
    for _ in range(blocks):
        perm = list(arms)
        rng.shuffle(perm)
        order.append(perm)
    return {
        "design": "randomized balanced blocks: each block contains each arm "
                  "exactly once; within-block order shuffled by seed",
        "seed": seed,
        "blocks": blocks,
        "arms": arms,
        "order": order,
        "samples_s": list(samples_s),
        "fixture": {"anon_mib": anon_mib, "file_mib": file_mib,
                    "distribution": distribution, "cold_mode": cold_mode,
                    "active_fraction": active_fraction,
                    "fixture_seed": fixture_seed},
        "budget_mib": budget_mib,
        "batch_mib": batch_mib,
        "stage": stage,
        "max_attempts": max_attempts,
        "retry_policy": "no automatic retry; invalid samples are retained",
        "stages": STAGES,
        "escalation_rule": ESCALATION_RULE,
        "verify_after_last_sample": True,
        "single_experiment_claims": {
            "sustained_benefit": False,
            "performance_improvement": False,
        },
    }


def disk_used_bytes(snap):
    total = 0
    for d in snap.get("swaps", []):
        if "zram" not in d.get("name", ""):
            total += int(d.get("used_kb", 0)) * 1024
    return total


def zram_swap_used_bytes(snap):
    total = 0
    for d in snap.get("swaps", []):
        if "zram" in d.get("name", ""):
            total += int(d.get("used_kb", 0)) * 1024
    return total


def zram_ratio(snap):
    z = snap.get("zram", {})
    compr = z.get("compr", 0)
    if compr <= 0:
        return 0.0
    return float(z.get("orig", 0)) / float(compr)


def marginal_ratio(before, after, denominator):
    """Marginal ratio of newly added zram pages: delta orig / delta denom.

    denominator is "used" (physical cost, orig_data_size/mem_used_total) or
    "compr" (compression ratio).  Returns None when either delta is not
    positive; never fabricates a ratio from unchanged counters.
    """
    zb = before.get("zram", {})
    za = after.get("zram", {})
    od = za.get("orig", 0) - zb.get("orig", 0)
    dd = za.get(denominator, 0) - zb.get(denominator, 0)
    if od <= 0 or dd <= 0:
        return None
    return float(od) / float(dd)


def check_comparability(before, after, cfg=None):
    cfg = merge_cfg(cfg)
    window_ms = max(0.0, (after.get("t", 0) - before.get("t", 0)) * 1000.0)
    checks = {}
    mem = after.get("meminfo", {}).get("MemAvailable")
    checks["mem_available_ok"] = (
        mem is not None and mem >= cfg["min_mem_available_bytes"])
    psi = after.get("psi", {}).get("some_avg10")
    checks["psi_ok"] = (
        psi is not None and psi <= cfg["max_psi_some_avg10"])
    out_d = (after.get("vmstat", {}).get("pswpout", 0) -
             before.get("vmstat", {}).get("pswpout", 0))
    rate = out_d * 1000.0 / window_ms if window_ms > 0 else None
    checks["pswpout_rate_ok"] = (
        rate is not None and rate <= cfg["max_pswpout_pages_per_s"])
    z = after.get("zram", {})
    ratio = zram_ratio(after)
    checks["zram_healthy_ok"] = (
        z.get("compr", 0) > 0 and ratio >= cfg["min_zram_ratio"] and
        z.get("failed_reads", 0) == 0 and z.get("failed_writes", 0) == 0)
    disk_d = disk_used_bytes(after) - disk_used_bytes(before)
    disk_rate = (disk_d / (window_ms / 1000.0)) if window_ms > 0 else None
    checks["disk_swap_rate_ok"] = (
        disk_rate is not None and
        disk_rate <= cfg["max_disk_swap_bytes_per_s"])
    reasons = [k for k, v in checks.items() if not v]
    return {
        "comparable": not reasons,
        "checks": checks,
        "reasons": reasons,
        "window_ms": window_ms,
        "pswpout_pages_per_s": rate,
        "disk_swap_bytes_per_s": disk_rate,
        "zram_ratio": ratio,
    }


def metric_value(rec, label, metric):
    samples = rec.get("samples", {})
    s = samples.get(label)
    b = samples.get("t0")
    if not isinstance(s, dict) or not isinstance(b, dict):
        return None
    if metric == "scope_anon_delta":
        return s.get("scope", {}).get("anon", 0) - b.get("scope", {}).get("anon", 0)
    if metric == "scope_file_delta":
        return s.get("scope", {}).get("file", 0) - b.get("scope", {}).get("file", 0)
    if metric == "scope_swap_current_delta":
        sv = s.get("scope", {}).get("swap_current")
        bv = b.get("scope", {}).get("swap_current")
        return None if sv is None or bv is None else sv - bv
    if metric == "major_faults_delta":
        sv = s.get("scope", {}).get("pgmajfault")
        bv = b.get("scope", {}).get("pgmajfault")
        return None if sv is None or bv is None else sv - bv
    if metric == "mem_available_delta":
        return (s.get("meminfo", {}).get("MemAvailable", 0) -
                b.get("meminfo", {}).get("MemAvailable", 0))
    if metric == "zram_orig_delta":
        return s.get("zram", {}).get("orig", 0) - b.get("zram", {}).get("orig", 0)
    if metric == "zram_used_delta":
        return s.get("zram", {}).get("used", 0) - b.get("zram", {}).get("used", 0)
    if metric == "zram_physical_delta":
        return s.get("zram", {}).get("used", 0) - b.get("zram", {}).get("used", 0)
    if metric == "zram_logical_delta":
        return s.get("zram", {}).get("orig", 0) - b.get("zram", {}).get("orig", 0)
    if metric == "zram_compr_delta":
        return s.get("zram", {}).get("compr", 0) - b.get("zram", {}).get("compr", 0)
    if metric == "zram_swap_used_delta":
        return zram_swap_used_bytes(s) - zram_swap_used_bytes(b)
    if metric == "disk_swap_used_delta":
        return disk_used_bytes(s) - disk_used_bytes(b)
    if metric == "psi_some_avg10":
        return s.get("psi", {}).get("some_avg10")
    if metric == "pswpout_delta":
        return (s.get("vmstat", {}).get("pswpout", 0) -
                b.get("vmstat", {}).get("pswpout", 0))
    if metric == "pswpin_delta":
        return (s.get("vmstat", {}).get("pswpin", 0) -
                b.get("vmstat", {}).get("pswpin", 0))
    if metric == "refault_anon_delta":
        return (s.get("scope", {}).get("workingset_refault_anon", 0) -
                b.get("scope", {}).get("workingset_refault_anon", 0))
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


def analyze(records, cfg=None):
    cfg = merge_cfg(cfg)
    blocks = {}
    for rec in records:
        blocks.setdefault(rec.get("block", 0), {})[rec.get("arm")] = rec
    labels = [l for l in LABELS
              if any(l in r.get("samples", {}) for r in records)]
    per_block = []
    for block in sorted(blocks):
        arms = blocks[block]
        ctrl = arms.get("control")
        for arm in ("file", "anon"):
            rec = arms.get(arm)
            entry = {
                "block": block,
                "arm": arm,
                "valid": True,
                "invalid_reasons": [],
                "adjusted": {},
            }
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
                entry["invalid_reasons"].extend(
                    ["control_invalid"] +
                    list(ctrl.get("invalid_reasons") or []))
            if entry["valid"]:
                for label in labels:
                    if (label not in rec.get("samples", {}) or
                            label not in ctrl.get("samples", {})):
                        entry["valid"] = False
                        entry["invalid_reasons"].append(
                            "missing_sample_" + label)
                        break
                    entry["adjusted"][label] = {}
                    for m in METRICS:
                        av = metric_value(rec, label, m)
                        cv = metric_value(ctrl, label, m)
                        entry["adjusted"][label][m] = (
                            None if av is None or cv is None else av - cv)
            per_block.append(entry)
    aggregate = {}
    for arm in ("file", "anon"):
        aggregate[arm] = {}
        for label in labels:
            aggregate[arm][label] = {}
            for m in METRICS:
                vals = []
                for e in per_block:
                    if e["arm"] != arm or not e["valid"]:
                        continue
                    v = e["adjusted"].get(label, {}).get(m)
                    if v is not None:
                        vals.append(v)
                aggregate[arm][label][m] = summarize(vals)
    verify = {}
    for arm in ("control", "file", "anon"):
        recs = [r for r in records if r.get("arm") == arm and r.get("verify")]
        oks = [r["verify"].get("ok") for r in recs]
        anon_ms = [r["verify"].get("anon_ms") for r in recs
                   if isinstance(r["verify"].get("anon_ms"), (int, float))]
        file_ms = [r["verify"].get("file_ms") for r in recs
                   if isinstance(r["verify"].get("file_ms"), (int, float))]
        verify[arm] = {
            "n": len(recs),
            "ok_count": sum(1 for x in oks if x),
            "integrity_ok_count": sum(1 for x in oks if x),
            "integrity_ok_all": bool(recs) and all(bool(x) for x in oks),
            "anon_ms_mean": (sum(anon_ms) / len(anon_ms)) if anon_ms else None,
            "file_ms_mean": (sum(file_ms) / len(file_ms)) if file_ms else None,
            "anon_ms_max": max(anon_ms) if anon_ms else None,
            "file_ms_max": max(file_ms) if file_ms else None,
        }
    invalid = [e for e in per_block if not e["valid"]]
    return {
        "n_records": len(records),
        "n_blocks": len(blocks),
        "labels": labels,
        "per_block": per_block,
        "aggregate": aggregate,
        "invalid_samples": invalid,
        "invalid_count": len(invalid),
        "verify": verify,
        "verify_note": "integrity re-read happens after the last sustained "
                       "sample and is reported separately",
        "claims": {
            "sustained_benefit": False,
            "performance_improvement": False,
            "note": "a single experiment is descriptive only; sustained "
                    "benefit or performance improvement is not claimed",
        },
    }


def preflight(cfg=None, window_ms=200, cgroup=None, zram_path="/sys/block/zram0"):
    cfg = merge_cfg(cfg)
    cg = cgroup or ("/sys/fs/cgroup/user.slice/user-%d.slice/"
                    "user@%d.service" % (os.geteuid(), os.geteuid()))
    before = r12.snapshot(cg, zram_path=zram_path)
    time.sleep(max(0.05, window_ms / 1000.0))
    after = r12.snapshot(cg, zram_path=zram_path)
    comp = check_comparability(before, after, cfg)
    scope = after.get("scope", {})
    anon = scope.get("anon", 0)
    inactive = scope.get("inactive_anon", 0)
    frac = int(inactive * 100 / anon) if anon > 0 else 0
    dt = max(0.001, after.get("t", 0) - before.get("t", 0))
    refault_rate = (scope.get("workingset_refault_anon", 0) -
                    before.get("scope", {}).get("workingset_refault_anon", 0)) / dt
    activate_rate = (scope.get("workingset_activate_anon", 0) -
                     before.get("scope", {}).get(
                         "workingset_activate_anon", 0)) / dt
    psi = after.get("psi", {}).get("some_avg10")
    estimated = 0
    if anon <= 0 or frac < cfg["min_inactive_fraction_percent"]:
        confidence, reason = "none", "low_inactive"
    elif refault_rate > cfg["max_refault_pages_per_s"]:
        confidence, reason = "none", "high_refault"
    elif activate_rate > cfg["max_activate_pages_per_s"]:
        confidence, reason = "none", "high_activate"
    elif psi is None or psi > cfg["max_cold_psi_some_avg10"]:
        confidence, reason = "weak", "high_psi"
    elif frac >= cfg["sufficient_inactive_fraction_percent"]:
        confidence, reason = "sufficient", "sufficient"
        estimated = inactive * cfg["cold_fraction_percent"] // 100
    else:
        confidence, reason = "weak", "insufficient_evidence"
    cold = {
        "confidence": confidence,
        "reason": reason,
        "inactive_fraction_percent": frac,
        "refault_pages_per_s": refault_rate,
        "activate_pages_per_s": activate_rate,
        "observed_inactive_anon_bytes": inactive,
        "estimated_cold_bytes": estimated,
        "candidate_allowed": (
            confidence == "sufficient" and
            estimated >= cfg["min_candidate_bytes"]),
    }
    z = after.get("zram", {})
    zram = {
        "readable": bool(z),
        "ratio_orig_to_compr": zram_ratio(after),
        "logical_free_bytes": max(0, z.get("disksize", 0) - z.get("orig", 0)),
        "physical_used_bytes": z.get("used", 0),
        "failed_reads": z.get("failed_reads", 0),
        "failed_writes": z.get("failed_writes", 0),
    }
    reasons = list(comp["reasons"])
    if not cold["candidate_allowed"]:
        reasons.append("cold_evidence_" + confidence)
    ok = comp["comparable"] and cold["candidate_allowed"]
    scope_swap_delta = None
    if ("swap_current" in scope and
            "swap_current" in before.get("scope", {})):
        scope_swap_delta = (scope.get("swap_current", 0) -
                            before.get("scope", {}).get("swap_current", 0))
    return {
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "kernel_release": os.uname().release,
        "read_only": True,
        "window_ms": window_ms,
        "ok": ok,
        "comparability": comp,
        "cold": cold,
        "zram": zram,
        "scope_swap_current_delta_bytes": scope_swap_delta,
        "recommendation": ("conditions_acceptable_for_owner_review" if ok
                           else "do_not_run_anon_arm"),
        "reasons": reasons,
    }


def build_harnesses(build_dir):
    anon_bin = os.path.join(build_dir, "r12_anon_harness")
    file_bin = os.path.join(build_dir, "r12_file_harness")
    subprocess.run(
        ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-I", str(NATIVE),
         "-o", anon_bin, str(ROOT / "tests" / "r12_anon_harness.c"),
         str(NATIVE / "anon_reclaim.c")],
        check=True, capture_output=True, text=True)
    subprocess.run(
        ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-I", str(NATIVE),
         "-o", file_bin, str(ROOT / "tests" / "r12_file_harness.c"),
         str(NATIVE / "balance_reclaim.c"),
         str(NATIVE / "balance_policy.c")],
        check=True, capture_output=True, text=True)
    return anon_bin, file_bin


def fixture_config(args):
    return {
        "distribution": args.distribution,
        "cold_mode": args.cold_mode,
        "active_fraction": args.active_fraction,
        "fixture_seed": args.fixture_seed,
        "age_s": args.age,
    }


def start_fixture_r13(arm, block, args, workroot):
    workdir = tempfile.mkdtemp(prefix=f"r13-{arm}-", dir=workroot)
    unit = f"app-r13-exp-{int(time.time())}-{block}-{arm}"
    proc = subprocess.Popen(
        ["systemd-run", "--user", "--scope", "--quiet", "-u", unit, "--",
         sys.executable, "-c", r12.LOADGEN, str(args.anon_mib),
         str(args.file_mib), workdir, args.distribution, args.cold_mode,
         str(args.active_fraction), str(args.fixture_seed)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True)
    line = proc.stdout.readline().strip()
    if not line.startswith("READY"):
        err = proc.stderr.read()[:400]
        proc.kill()
        raise RuntimeError(f"fixture failed: {line!r} {err!r}")
    parts = line.split()
    cg = r12.scope_cgroup(unit + ".scope")
    if not cg or not os.path.isdir(cg):
        proc.kill()
        raise RuntimeError(f"fixture cgroup not found: {cg}")
    fixture = fixture_config(args)
    if len(parts) >= 9:
        fixture.update({
            "active_bytes": int(parts[6]),
            "cold_bytes": int(parts[7]),
            "madv_cold_applied": parts[8] == "1",
        })
    return {"arm": arm, "unit": unit + ".scope", "cgroup": cg,
            "workdir": workdir, "proc": proc, "ready": parts,
            "fixture": fixture}


def run_arm_r13(block, arm, args, cfg, anon_bin, file_bin):
    fx = start_fixture_r13(arm, block, args, args.workroot)
    record = {"block": block, "arm": arm, "unit": fx["unit"],
              "cgroup": fx["cgroup"], "ready": fx["ready"],
              "fixture": fx.get("fixture", {}), "valid": True,
              "invalid_reasons": [], "comparability": None, "action": None,
              "samples": {}, "marginal": {}, "verify": None}
    try:
        time.sleep(args.age)
        pre = r12.snapshot(fx["cgroup"], zram_path=args.zram_path)
        time.sleep(1.0)
        t0 = r12.snapshot(fx["cgroup"], zram_path=args.zram_path)
        record["samples"]["t0"] = t0
        comp = check_comparability(pre, t0, cfg)
        record["comparability"] = comp
        if not comp["comparable"]:
            record["valid"] = False
            record["invalid_reasons"].extend(comp["reasons"])
            record["action"] = {"kind": "skipped_not_comparable"}
        else:
            scope = t0["scope"]
            if arm == "control":
                record["action"] = {"kind": "none"}
            elif arm == "file":
                budget = min(scope.get("inactive_file", 0),
                             args.budget_mib * MIB)
                budget = (budget // (args.batch_mib * MIB)) * (
                    args.batch_mib * MIB)
                if budget >= args.batch_mib * MIB:
                    r = subprocess.run(
                        [file_bin, fx["cgroup"], str(budget),
                         str(args.batch_mib * MIB),
                         str(max(1, budget // (args.batch_mib * MIB))),
                         "1200"],
                        capture_output=True, text=True, timeout=120)
                    record["action"] = {
                        "kind": "file_first", "budget": budget,
                        "rc": r.returncode, "stdout": r.stdout.strip(),
                        "stderr": r.stderr.strip()[:400]}
                else:
                    record["action"] = {"kind": "file_first",
                                        "skipped": "no inactive_file"}
            elif arm == "anon":
                budget = min(scope.get("anon", 0) * 50 // 100,
                             args.budget_mib * MIB)
                budget = (budget // (args.batch_mib * MIB)) * (
                    args.batch_mib * MIB)
                if budget >= args.batch_mib * MIB:
                    r = subprocess.run(
                        [anon_bin, fx["cgroup"], str(budget),
                         str(args.batch_mib * MIB),
                         str(max(1, budget // (args.batch_mib * MIB))),
                         "200", "1200", "800", "120", str(32 * MIB),
                         "20000", str(16 * MIB), "50", "/proc/swaps",
                         os.path.join(args.zram_path, "mm_stat"),
                         os.path.join(args.zram_path, "disksize")],
                        capture_output=True, text=True, timeout=120)
                    record["action"] = {
                        "kind": "anon", "budget": budget,
                        "rc": r.returncode, "stdout": r.stdout.strip(),
                        "stderr": r.stderr.strip()[:400]}
                else:
                    record["action"] = {"kind": "anon",
                                        "skipped": "no resident anon"}
        record["samples"]["immediate"] = r12.snapshot(fx["cgroup"], zram_path=args.zram_path)
        for label, secs in (("30", 30), ("60", 60), ("300", 300)):
            if secs > args.settle:
                continue
            target = t0["t"] + secs
            while time.time() < target:
                time.sleep(min(5.0, max(0.2, target - time.time())))
            record["samples"][label] = r12.snapshot(fx["cgroup"], zram_path=args.zram_path)
        if "t0" in record["samples"]:
            base = record["samples"]["t0"]
            for label in ("immediate", "30", "60", "300"):
                s = record["samples"].get(label)
                if isinstance(s, dict):
                    record["marginal"][label] = {
                        "orig_to_used": marginal_ratio(base, s, "used"),
                        "orig_to_compr": marginal_ratio(base, s, "compr"),
                    }
        record["verify"] = r12.verify_fixture(fx)
    finally:
        r12.stop_fixture(fx)
    return record


def run_experiment(args, cfg):
    os.makedirs(args.workroot, exist_ok=True)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    plan = make_plan(seed=args.seed, blocks=args.blocks,
                     samples_s=(0, 30, 60, 300), anon_mib=args.anon_mib,
                     file_mib=args.file_mib, budget_mib=args.budget_mib,
                     batch_mib=args.batch_mib, stage=args.stage,
                     distribution=args.distribution, cold_mode=args.cold_mode,
                     active_fraction=args.active_fraction,
                     fixture_seed=args.fixture_seed,
                     max_attempts=args.max_attempts)
    build_dir = tempfile.mkdtemp(prefix="r13-build-")
    anon_bin, file_bin = build_harnesses(build_dir)
    result = {
        "meta": {
            "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "kernel": os.uname().release,
            "owner_approved": True,
            "stage": args.stage,
            "previous_stage_passed": bool(args.previous_stage_passed),
            "cold_anon": args.cold_mode == "madv-cold",
            "fixture_config": fixture_config(args),
            "plan": plan,
        },
        "records": [],
    }
    for block, order in enumerate(plan["order"]):
        for arm in order:
            print(f"== block {block} arm {arm} ==", flush=True)
            rec = run_arm_r13(block, arm, args, cfg, anon_bin, file_bin)
            result["records"].append(rec)
            with open(args.out, "w", encoding="utf-8") as f:
                json.dump(result, f, indent=1)
    result["analysis"] = analyze(result["records"], cfg)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1)
    shutil.rmtree(build_dir, ignore_errors=True)
    print("wrote", args.out, flush=True)
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--preflight", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--analyze", metavar="PATH")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--owner-approved", action="store_true")
    ap.add_argument("--seed", type=int, default=20261227)
    ap.add_argument("--blocks", type=int, default=3)
    ap.add_argument("--stage", type=int, choices=(1, 2, 3), default=1)
    ap.add_argument("--previous-stage-passed", action="store_true")
    ap.add_argument("--anon-mib", type=int, default=None)
    ap.add_argument("--file-mib", type=int, default=None)
    ap.add_argument("--budget-mib", type=int, default=None)
    ap.add_argument("--batch-mib", type=int, default=None)
    ap.add_argument("--age", type=int, default=12)
    ap.add_argument("--settle", type=int, default=300)
    ap.add_argument("--window-ms", type=int, default=200)
    ap.add_argument("--distribution",
                    choices=("high", "medium", "low", "mixed"),
                    default="high")
    ap.add_argument("--cold-mode",
                    choices=("none", "madv-cold", "natural-age"),
                    default=None)
    ap.add_argument("--active-fraction", type=float, default=0.0)
    ap.add_argument("--fixture-seed", type=int, default=20261228)
    ap.add_argument("--max-attempts", type=int, default=1)
    ap.add_argument("--workroot", default=os.path.expanduser(
        "~/.capy/work/r13-fixture"))
    ap.add_argument("--zram-path", default="/sys/block/zram0")
    ap.add_argument("--out", default=str(ROOT / "artifacts" / "r13" /
                                         "r13-effect-experiment.json"))
    args = ap.parse_args()
    if args.cold_mode is None:
        args.cold_mode = ("madv-cold" if
                          os.environ.get("R15_COLD_ANON") == "1" else "none")
    if args.max_attempts < 1:
        print("refusing: --max-attempts must be >= 1", file=sys.stderr)
        return 2
    cfg = merge_cfg()
    st = STAGES[args.stage]
    args.anon_mib = (args.anon_mib if args.anon_mib is not None
                     else st["anon_mib"])
    args.file_mib = (args.file_mib if args.file_mib is not None
                     else st["file_mib"])
    args.budget_mib = (args.budget_mib if args.budget_mib is not None
                       else st["budget_mib"])
    args.batch_mib = (args.batch_mib if args.batch_mib is not None
                      else st["batch_mib"])
    if args.plan:
        print(json.dumps(make_plan(seed=args.seed, blocks=args.blocks,
                                   anon_mib=args.anon_mib,
                                   file_mib=args.file_mib,
                                   budget_mib=args.budget_mib,
                                   batch_mib=args.batch_mib,
                                   stage=args.stage,
                                   distribution=args.distribution,
                                   cold_mode=args.cold_mode,
                                   active_fraction=args.active_fraction,
                                   fixture_seed=args.fixture_seed,
                                   max_attempts=args.max_attempts), indent=1))
        return 0
    if args.preflight:
        print(json.dumps(preflight(cfg, args.window_ms, zram_path=args.zram_path), indent=1))
        return 0
    if args.analyze:
        with open(args.analyze, encoding="utf-8") as f:
            data = json.load(f)
        records = data.get("records", data if isinstance(data, list) else [])
        print(json.dumps(analyze(records, cfg), indent=1))
        return 0
    if args.run:
        if not args.owner_approved:
            print("refusing to run: R13/R14 requires an approved experiment "
                  "plan and --owner-approved before any real anonymous-swap "
                  "experiment", file=sys.stderr)
            return 2
        if args.stage > 1 and not args.previous_stage_passed:
            print("refusing to run: stage %d requires --previous-stage-passed "
                  "(previous stage safety passed and resources sufficient)"
                  % args.stage, file=sys.stderr)
            return 2
        run_experiment(args, cfg)
        return 0
    plan = make_plan(seed=args.seed, blocks=args.blocks,
                     anon_mib=args.anon_mib, file_mib=args.file_mib,
                     budget_mib=args.budget_mib, batch_mib=args.batch_mib,
                     stage=args.stage, distribution=args.distribution,
                     cold_mode=args.cold_mode,
                     active_fraction=args.active_fraction,
                     fixture_seed=args.fixture_seed,
                     max_attempts=args.max_attempts)
    print(json.dumps({
        "dry_run": True,
        "read_only": True,
        "plan": plan,
        "preflight": preflight(cfg, args.window_ms, zram_path=args.zram_path),
        "would_run": False,
        "note": "no fixture started, no cgroup written; real execution "
                "requires an approved plan and --run --owner-approved",
    }, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
