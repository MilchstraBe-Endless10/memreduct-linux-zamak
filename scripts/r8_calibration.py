#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""R8 Agent C: reclaim-effect calibration on the merged native executor.

Question on trial: does the CORRECTED dynamic policy (8 MiB probe start,
A4 batch-ceiling guard priority, A5 EAGAIN three-state reporting) really
beat the R7 native baseline (probe == batch_min == 32 MiB) whose paired
median was +37.2 MiB -- or is the +37.2 MiB already the ceiling of what a
scoped file-cache reclaim returns on this machine?

Arms (ALL through the native runner tests/d2_strategy_runner.c, strategy b;
nothing here compares python simulation against native execution):

  control      no-op, same conditions, nobody cleans (noise floor)
  r7_baseline  batch_start=0, batch_min=32 MiB, NO probe arg
               (probe == batch_min == the pre-R8 behaviour)
  probe4/8/16/32  batch_start=0, batch_min=32 MiB, probe_bytes=N MiB
               (A1 probe decoupling: probe is no longer the floor)
  guard_dyn    batch_start=0, batch_min=8 MiB, probe_bytes=8 MiB
               (the corrected dynamic policy: 8 MiB start, the amplification
               table derives from the 8 MiB floor, A4 ceiling priority and
               A5 three-state EAGAIN reporting are in the shipped executor)

Phases (--phase):
  screen      ambient conditions, every action arm round-robin,
              >=3 valid rounds each; calm-window gate: global memory PSI
              some avg10 < 8 percent, waiting recorded honestly.
              Clearly inferior arms are eliminated (rule in screen_arms()).
  pairs       best 1-2 candidates vs r7_baseline, >=8 interleaved paired
              rounds, order rotated; paired difference + 95% CI + MAD.
  conditions  best candidate vs r7_baseline under four load profiles:
              cold file (fill then idle), active file (continuous re-read),
              mixed file+anon (d2_loadgen existing mode; watch the anon
              rejection EAGAIN states), controlled low pressure.
  retention   best candidate alone: settled at 30/60/300 s, >=2 rounds.
  ledger      B-line integration, read-only: capacity_ledger zram_room_bytes
              / swapped_receipt + the 1<<5 / 1<<6 gates, checked BEFORE the
              best candidate runs, verifying the ledger's refusal gates do
              not block plain file-page reclaim.

Calibre (every round, missing = None never 0): requested / accepted /
error_code / stop / eagain_state (ask_unmet | partial_reclaimed |
unverifiable | measurement_unavailable) / eagain_observed_delta_bytes
(-1 = unverifiable) / target_delta / peak / settled_30s / settled_60s /
settled_300s / file_delta / anon_delta / MemAvailable window / PSI
(global mean + local delta) / refault delta / ZRAM mm_stat delta / swap
page rates / latprobe p50+p99 / data-integrity (loadgen heartbeat gaps).

Safety boundary (identical to D2/D2B/R7): every cgroup is created by this
script under the user's own delegated subtree (user@<uid>.service/
app.slice/d8-smoke-*/), populated only with processes this script spawned,
and removed on exit. memory.reclaim is written only to those self-built
leaf cgroups. No root, no sudo, no drop_caches, no swapoff, no real
desktop application cgroup touched, no global state change, no Swap/ZRAM
modification. The pressure source is capped (memory.max) and nice 19.

Analysis functions are pure and unit-tested in tests/test_r8_calibration.py.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(SCRIPTS)
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import r7_experiment as r7  # noqa: E402  (methodology + machinery, import only)
import memory_diagnostics as md  # noqa: E402  (Agent A: parsers)

MIB = r7.MIB
CG_PREFIX = "d8-smoke-"

# Shipped guard values, identical to r7.GUARDS so the numbers stay
# comparable with R7 and with A's probe calibration.
GUARDS = r7.GUARDS
BUDGET_BYTES = 256 * MIB
MAX_BATCHES = 8

# A's calm-window discipline, as stated in the R8 task book: wait for
# global memory PSI some avg10 < 8 percent before a phase; record waits.
CALM_PSI_CENTI = 800

# Screening matrix: every arm runs these probe sizes plus the R7 baseline
# and the corrected dynamic policy, all native.
SCREEN_ARMS = ("r7_baseline", "probe4", "probe8", "probe16", "probe32",
               "guard_dyn")
CONTROL_ARM = "control"
R7_BASELINE_ARM = "r7_baseline"
GUARD_DYN_ARM = "guard_dyn"

# Load profiles for the conditions phase. anon/file MiB follow the R7 arm
# workload so the numbers remain comparable; cold keeps the loadgen alive
# but idle (interval 3600 s) so the cache is filled once and never re-read.
CONDITION_PROFILES = {
    "cold_file": {"anon_mib": 0, "file_mib": 512, "interval_s": 3600},
    "active_file": {"anon_mib": 0, "file_mib": 512, "interval_s": 1},
    "mixed": {"anon_mib": 512, "file_mib": 512, "interval_s": 1},
    "pressure_low": {"anon_mib": 512, "file_mib": 512, "interval_s": 1,
                     "press_level": "low"},
}


def log(msg):
    print("[r8cal %s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


# ---------------------------------------------------------------------------
# Runner contract (R8): argv building and record extension. Pure.
# ---------------------------------------------------------------------------

# Terminal-only stop states added by the R8 executor fixes (A5): all of
# them stop the round, none is ever retried automatically. Counted
# separately in every report; partial_reclaimed share is the headline.
EAGAIN_STATES = ("ask_unmet", "partial_reclaimed", "unverifiable")
MEASUREMENT_UNAVAILABLE_STOP = "measurement_unavailable"
_STOP_TO_STATE = {
    "eagain_ask_unmet": "ask_unmet",
    "eagain_partial_reclaimed": "partial_reclaimed",
    "eagain_unverifiable": "unverifiable",
    MEASUREMENT_UNAVAILABLE_STOP: "measurement_unavailable",
}


def runner_argv(runner, scope_dir, batch_min_bytes, probe_bytes, budget_bytes,
                max_batches=MAX_BATCHES):
    """Native strategy-b argv. probe_bytes=0 omits the optional 11th arg,
    which is the pre-R8 behaviour (probe == batch_min)."""
    argv = [runner, scope_dir, "b", str(budget_bytes),
            "0",                       # batch_start=0: the dynamic entry
            str(batch_min_bytes),
            str(max_batches),
            str(GUARDS["psi_stop_centi"]),
            str(GUARDS["psi_rise_centi"]),
            str(GUARDS["refault_pages"]),
            str(GUARDS["min_yield_centi"])]
    if probe_bytes:
        argv.append(str(probe_bytes))
    return argv


ARM_CONFIGS = {
    "r7_baseline": {"batch_min_bytes": 32 * MIB, "probe_bytes": 0},
    "probe4": {"batch_min_bytes": 32 * MIB, "probe_bytes": 4 * MIB},
    "probe8": {"batch_min_bytes": 32 * MIB, "probe_bytes": 8 * MIB},
    "probe16": {"batch_min_bytes": 32 * MIB, "probe_bytes": 16 * MIB},
    "probe32": {"batch_min_bytes": 32 * MIB, "probe_bytes": 32 * MIB},
    "guard_dyn": {"batch_min_bytes": 8 * MIB, "probe_bytes": 8 * MIB},
}


def extend_runner_record(rec):
    """Adapt the R8 runner fields WITHOUT touching d2il's existing parser:
    typed requested/accepted (ints), eagain_observed_delta_bytes as int
    (-1 = unverifiable, None = field absent from this runner build) and
    eagain_state classified from the stop name. Returns a NEW dict; the
    input is not mutated (d2_*.py callers keep their view)."""
    out = dict(rec)

    def _int(key):
        val = out.get(key)
        if val is None or val == "":
            return None
        try:
            return int(val)
        except (TypeError, ValueError):
            return None

    out["requested_n"] = _int("requested")
    out["accepted_n"] = _int("accepted")
    raw = out.get("eagain_observed_delta_bytes")
    if raw is None or raw == "":
        out["eagain_observed_delta_bytes_typed"] = None
    else:
        try:
            out["eagain_observed_delta_bytes_typed"] = int(raw)
        except (TypeError, ValueError):
            out["eagain_observed_delta_bytes_typed"] = None
    stop = out.get("stop")
    out["eagain_state"] = _STOP_TO_STATE.get(stop)
    return out


def eagain_distribution(rounds, arm):
    """Three-state stop distribution over an arm's valid rounds, plus the
    observed EAGAIN deltas (bytes; -1 entries kept so unverifiable stays
    visible, never folded into 0)."""
    states = {s: 0 for s in EAGAIN_STATES}
    states["measurement_unavailable"] = 0
    states["other"] = 0
    deltas = []
    n_valid = 0
    for rnd in rounds:
        if not rnd.get("valid"):
            continue
        entry = (rnd.get("arms") or {}).get(arm) or {}
        rec = extend_runner_record(entry.get("runner") or {})
        if not rec.get("stop"):
            continue
        n_valid += 1
        state = rec.get("eagain_state")
        if state in states:
            states[state] += 1
        else:
            states["other"] += 1
        raw = rec.get("eagain_observed_delta_bytes_typed")
        if raw is not None:
            deltas.append(int(raw))
    return {"n_valid": n_valid, "states": states, "observed_deltas": deltas}


# ---------------------------------------------------------------------------
# Pure analysis: validity, screening elimination, pairing, calibre.
# ---------------------------------------------------------------------------

R8_CALIBRE_FIELDS = (
    "requested", "accepted", "error_code", "stop", "eagain_state",
    "eagain_observed_delta_bytes", "target_delta", "peak", "settled_30s",
    "settled_60s", "settled_300s", "file_delta", "anon_delta",
    "memavailable_kib_start", "memavailable_kib_end", "psi_global_mean",
    "psi_local_delta", "refault_delta", "zram_delta", "swap_rate_pages_per_s",
    "latency_p50_us", "latency_p99_us",
)


def calibre_missing(rec):
    """Which unified-calibre fields a round record lacks. Absent keys are a
    report bug; None VALUES are honest unmeasured entries and are fine."""
    return [k for k in R8_CALIBRE_FIELDS if k not in rec]


def round_validity(rnd):
    """(valid, reasons) for one round record. Data never deleted: invalid
    rounds keep their record and carry the reasons. The heartbeat-gap rule
    is r7's preregistered ambient-aware R4 (limit = 10 s + 2 s per ambient
    PSI percentage point, gap overlapping the round window), not a flat
    threshold: the loadgen lives in the reclaimed cgroup, so a reclaim
    itself can briefly stall it and that is confounded with ambient load
    only beyond the limit."""
    reasons = []
    # Round ambient PSI (percent), mean over the round window; 0 when the
    # timeline sampler was unavailable (never invents pressure).
    psi_mean = None
    for data in (rnd.get("arms") or {}).values():
        m = data.get("metrics") or {}
        val = m.get("psi_global_mean")
        if isinstance(val, (int, float)):
            psi_mean = val if psi_mean is None else max(psi_mean, val)
    psi_pct = psi_mean if psi_mean is not None else 0.0
    r4_limit_ms = 10_000 + 2_000 * psi_pct
    entry = rnd.get("arms") or {}
    for arm, data in entry.items():
        rec = data.get("runner") or {}
        if rec and rec.get("status") in r7.d2il.MACHINERY_FAIL_STATUSES:
            reasons.append("%s:machinery_status=%s" % (arm, rec.get("status")))
        if rec and rec.get("caps") == "unavailable":
            reasons.append("%s:caps_unavailable" % arm)
        if rec and rec.get("exit") not in (0, None):
            try:
                if int(rec.get("exit")) != 0:
                    reasons.append("%s:runner_exit=%s" % (arm, rec["exit"]))
            except (TypeError, ValueError):
                pass
        if data.get("oom_kill_events"):
            reasons.append("%s:oom_kill" % arm)
        gap = data.get("heartbeat_gap_ms")
        if gap and gap > r4_limit_ms:
            reasons.append("%s:heartbeat_gap_%.1fs_limit_%.1fs"
                           % (arm, gap / 1000.0, r4_limit_ms / 1000.0))
    return (len(reasons) == 0, reasons)


def arm_settled_values(rounds, arm, key="settled_30s"):
    """Valid rounds' metric values for one arm (metrics live at
    rounds[i]['arms'][arm]['metrics']; None-valued measurements skipped,
    never coerced to 0)."""
    vals = []
    for rnd in rounds:
        if not rnd.get("valid"):
            continue
        val = ((rnd.get("arms") or {}).get(arm) or {}).get("metrics", {}) \
            .get(key)
        if isinstance(val, (int, float)):
            vals.append(val)
    return vals


def screen_arms(arm_rounds, min_valid=3):
    """Screening matrix -> (ranked, eliminated, stats).

    arm_rounds: {arm: [round_record, ...]} where each round record has
    'valid', 'invalid_reasons' and 'metrics'. Rules, applied in order:
      1. no valid rounds at all            -> eliminated no_valid_rounds
      2. valid rounds < min_valid          -> eliminated insufficient_valid_rounds
      3. every valid round stopped on a    -> eliminated machinery
         machinery/unmeasurable stop
      4. median settled_30s <= the control -> eliminated no_effect_beyond_control
         arm's median (a cleanup arm that
         does no better than nobody cleaning
         is clearly inferior)
    Survivors ranked by median settled_30s (descending). The control arm
    itself is never ranked as a candidate; it is reported as the floor.
    """
    control = arm_rounds.get(CONTROL_ARM) or []
    control_vals = arm_settled_values(control, CONTROL_ARM)
    control_median = r7.median_mad(control_vals)["median"]

    ranked = []
    eliminated = {}
    stats = {}
    for arm, rounds in arm_rounds.items():
        if arm == CONTROL_ARM:
            continue
        valid = [r for r in rounds if r.get("valid")]
        vals = arm_settled_values(rounds, arm)
        mm = r7.median_mad(vals)
        stops = [((r.get("arms") or {}).get(arm, {}).get("runner") or {})
                 .get("stop") for r in valid]
        stats[arm] = {
            "n_rounds": len(rounds), "n_valid": len(valid),
            "invalid_reasons": [r.get("invalid_reasons") for r in rounds
                                if not r.get("valid")],
            "settled_30s": {"median": mm["median"], "mad": mm["mad"],
                            "values": vals},
            "stops": stops,
        }
        if not valid:
            eliminated[arm] = "no_valid_rounds"
        elif len(valid) < min_valid:
            eliminated[arm] = "insufficient_valid_rounds(%d<%d)" % (
                len(valid), min_valid)
        elif stops and all(s in ("measurement_unavailable",
                                 "unsupported", "no_scope", "bad_request",
                                 "invalid") for s in stops):
            eliminated[arm] = "machinery"
        elif control_median is not None and mm["median"] is not None \
                and mm["median"] <= control_median:
            eliminated[arm] = "no_effect_beyond_control"
        else:
            ranked.append((arm, mm["median"]))
    ranked.sort(key=lambda t: (t[1] if t[1] is not None else -1), reverse=True)
    return {"ranked": [arm for arm, _ in ranked],
            "eliminated": eliminated, "stats": stats,
            "control_median_settled_30s": control_median}


def paired_round_diffs(rounds, arm_a, arm_b, key="settled_30s"):
    """Paired differences arm_a - arm_b by round, both rounds valid, both
    measurements present (None never coerced to 0)."""
    diffs = []
    for rnd in rounds:
        if not rnd.get("valid"):
            continue
        arms = rnd.get("arms") or {}
        ra, rb = arms.get(arm_a), arms.get(arm_b)
        if not ra or not rb:
            continue
        va = (ra.get("metrics") or {}).get(key)
        vb = (rb.get("metrics") or {}).get(key)
        if isinstance(va, (int, float)) and isinstance(vb, (int, float)):
            diffs.append(va - vb)
    return diffs


def swap_rate_pages_per_s(window_seconds, swap_io):
    """Swap page rate from the window delta (pages/s). None when the window
    or the counters are missing; a rate of 0 needs both ends known."""
    if not swap_io or window_seconds is None or window_seconds <= 0:
        return None
    inp = swap_io.get("pswpin_pages")
    outp = swap_io.get("pswpout_pages")
    if inp is None or outp is None:
        return None
    return (inp + outp) / window_seconds


# ---------------------------------------------------------------------------
# Read-only capacity-ledger integration (B line). Never writes anywhere.
# ---------------------------------------------------------------------------

class _SwapDev(ctypes.Structure):
    _fields_ = [("name", ctypes.c_char * 256),
                ("size", ctypes.c_uint64), ("used", ctypes.c_uint64),
                ("priority", ctypes.c_int32), ("is_zram", ctypes.c_int32)]


# Field-exact mirrors of native/capacity_ledger.h (same shape as the
# verified mirrors in tests/test_capacity_ledger.py).
class _Ledger(ctypes.Structure):
    _fields_ = [
        ("total", ctypes.c_uint64), ("free_ram", ctypes.c_uint64),
        ("available", ctypes.c_uint64), ("cached", ctypes.c_uint64),
        ("shmem", ctypes.c_uint64), ("sreclaimable", ctypes.c_uint64),
        ("sunreclaim", ctypes.c_uint64), ("active_anon", ctypes.c_uint64),
        ("inactive_anon", ctypes.c_uint64), ("active_file", ctypes.c_uint64),
        ("inactive_file", ctypes.c_uint64), ("anon_pages", ctypes.c_uint64),
        ("dirty", ctypes.c_uint64), ("writeback", ctypes.c_uint64),
        ("unevictable", ctypes.c_uint64), ("page_tables", ctypes.c_uint64),
        ("kernel_stack", ctypes.c_uint64), ("swap_total", ctypes.c_uint64),
        ("swap_free", ctypes.c_uint64), ("swap_cached", ctypes.c_uint64),
        ("psi_some_total_us", ctypes.c_uint64),
        ("psi_full_total_us", ctypes.c_uint64),
        ("psi_some_avg10_centi", ctypes.c_uint32),
        ("psi_some_avg60_centi", ctypes.c_uint32),
        ("psi_some_avg300_centi", ctypes.c_uint32),
        ("psi_full_avg10_centi", ctypes.c_uint32),
        ("pswpin", ctypes.c_uint64), ("pswpout", ctypes.c_uint64),
        ("pgmajfault", ctypes.c_uint64),
        ("swap_devices", ctypes.c_uint32),
        ("swap", _SwapDev * 8),
        ("zram_present", ctypes.c_uint32),
        ("zram_disksize", ctypes.c_uint64),
        ("zram_orig_data", ctypes.c_uint64),
        ("zram_compr_data", ctypes.c_uint64),
        ("zram_mem_used", ctypes.c_uint64),
        ("cgroup_system_current", ctypes.c_uint64),
        ("cgroup_user_current", ctypes.c_uint64),
        ("cgroup_init_current", ctypes.c_uint64),
        ("missing", ctypes.c_uint32),
        ("zram_max_used", ctypes.c_uint64),
    ]


class _Config(ctypes.Structure):
    _fields_ = [
        ("psi_refuse_centi", ctypes.c_uint32),
        ("psi_throttle_centi", ctypes.c_uint32),
        ("avail_floor_bytes", ctypes.c_uint64),
        ("zram_slots_gate_centi", ctypes.c_uint32),
        ("file_cold_fraction_centi", ctypes.c_uint32),
        ("slab_reclaim_fraction_centi", ctypes.c_uint32),
        ("anon_cold_fraction_centi", ctypes.c_uint32),
        ("throttle_max_bytes", ctypes.c_uint64),
        ("dirty_flag_bytes", ctypes.c_uint64),
        ("zram_high_water_gate_centi", ctypes.c_uint32),
    ]


class _Budget(ctypes.Structure):
    _fields_ = [
        ("cls", ctypes.c_int32), ("bottleneck_bits", ctypes.c_uint32),
        ("refuse_reason_bits", ctypes.c_uint32),
        ("file_cold_bytes", ctypes.c_uint64),
        ("file_safe_bytes", ctypes.c_uint64),
        ("slab_safe_bytes", ctypes.c_uint64),
        ("anon_cold_bytes", ctypes.c_uint64),
        ("zram_room_bytes", ctypes.c_uint64),
        ("zram_net_gain_bytes", ctypes.c_uint64),
        ("total_safe_bytes", ctypes.c_uint64),
        ("psi_some_centi", ctypes.c_uint32),
        ("zram_slots_used_centi", ctypes.c_uint32),
        ("avail_floor_bytes", ctypes.c_uint64),
        ("zram_high_water_centi", ctypes.c_uint32),
        ("disk_swap_full_centi", ctypes.c_uint32),
    ]


def ledger_snapshot():
    """Read-only ledger read + pure budget query through the real C code,
    compiled to a throwaway shared object (same shape as
    tests/test_capacity_ledger.py). Returns a JSON-safe dict; a build or
    read failure is reported honestly, never faked."""
    tmp = tempfile.mkdtemp(prefix="r8cal-ledger-")
    lib_path = os.path.join(tmp, "libcapacity.so")
    try:
        proc = subprocess.run(
            ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
             "-pedantic", "-shared", "-fPIC", "-I", os.path.join(ROOT, "native"),
             os.path.join(ROOT, "native", "capacity_ledger.c"), "-o", lib_path],
            capture_output=True, text=True)
        if proc.returncode != 0:
            return {"ok": False, "error": "build_failed",
                    "cc_stderr": proc.stderr[-500:]}
        lib = ctypes.CDLL(lib_path)
        lib.mr_cap_ledger_read.argtypes = [ctypes.c_char_p,
                                           ctypes.POINTER(_Ledger)]
        lib.mr_cap_ledger_read.restype = ctypes.c_int
        lib.mr_cap_config_default.argtypes = [ctypes.POINTER(_Config)]
        lib.mr_cap_config_default.restype = None
        lib.mr_cap_budget_query.argtypes = [ctypes.POINTER(_Ledger),
                                            ctypes.POINTER(_Config),
                                            ctypes.POINTER(_Budget)]
        lib.mr_cap_budget_query.restype = ctypes.c_int
        lib.mr_cap_swapped_receipt_bytes.argtypes = [
            ctypes.POINTER(_Ledger)]
        lib.mr_cap_swapped_receipt_bytes.restype = ctypes.c_uint64

        led = _Ledger()
        if lib.mr_cap_ledger_read(None, ctypes.byref(led)) != 0:
            return {"ok": False, "error": "ledger_read_failed"}
        cfg = _Config()
        lib.mr_cap_config_default(ctypes.byref(cfg))
        bud = _Budget()
        if lib.mr_cap_budget_query(ctypes.byref(led), ctypes.byref(cfg),
                                   ctypes.byref(bud)) != 0:
            return {"ok": False, "error": "budget_query_failed"}
        BN_ZRAM_HIGH_WATER = 1 << 5
        BN_DISK_SWAP_NEAR_FULL = 1 << 6
        return {
            "ok": True,
            "zram_room_bytes": int(bud.zram_room_bytes),
            "swapped_receipt_bytes":
                int(lib.mr_cap_swapped_receipt_bytes(ctypes.byref(led))),
            "bottleneck_bits": int(bud.bottleneck_bits),
            "bottleneck_zram_high_water":
                bool(bud.bottleneck_bits & BN_ZRAM_HIGH_WATER),
            "bottleneck_disk_swap_near_full":
                bool(bud.bottleneck_bits & BN_DISK_SWAP_NEAR_FULL),
            "refuse_reason_bits": int(bud.refuse_reason_bits),
            "cls": int(bud.cls),
            "file_safe_bytes": int(bud.file_safe_bytes),
            "file_cold_bytes": int(bud.file_cold_bytes),
            "anon_cold_bytes": int(bud.anon_cold_bytes),
            "total_safe_bytes": int(bud.total_safe_bytes),
            "zram_high_water_centi": int(bud.zram_high_water_centi),
            "disk_swap_full_centi": int(bud.disk_swap_full_centi),
            "missing_bits": int(led.missing),
            # B-line verdict on this snapshot: the two R8 zram/disk gates
            # must throttle ONLY the anonymous budget, never the file-page
            # budget -- file-page reclaim never lands on swap.
            "file_budget_survives_zram_gates":
                int(bud.file_safe_bytes) > 0,
        }
    except OSError as exc:
        return {"ok": False, "error": "os_error", "detail": repr(exc)}
    finally:
        try:
            os.remove(lib_path)
        except OSError:
            pass
        try:
            os.rmdir(tmp)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Live machinery (touches only its own d8-smoke-* cgroups).
# ---------------------------------------------------------------------------

def wait_calm_window(max_wait_s, threshold_centi=CALM_PSI_CENTI, poll_s=2.0):
    """A's calm-window gate: wait until global memory PSI some avg10 is
    below `threshold_centi` (8 percent). Returns the wait honestly; a
    timed-out gate returns opened=False and the phase is NOT RUN."""
    t0 = time.monotonic()
    samples = 0
    while True:
        psi = md.parse_pressure_centi(
            r7.read_text("/proc/pressure/memory"), "some")
        samples += 1
        if psi is not None and 0 <= psi < threshold_centi:
            return {"opened": True, "waited_s": round(time.monotonic() - t0, 1),
                    "psi_centi": psi, "samples": samples}
        if time.monotonic() - t0 >= max_wait_s:
            return {"opened": False,
                    "waited_s": round(time.monotonic() - t0, 1),
                    "psi_centi_last": psi, "samples": samples,
                    "reason": "calm_gate_timeout(<%d centi in %.0fs)"
                              % (threshold_centi, max_wait_s)}
        time.sleep(poll_s)


def cleanup_stale_r8():
    """Remove EMPTY d8-smoke-* cgroups left by earlier crashed runs (rmdir
    succeeds only on empty cgroups, so live work is untouchable)."""
    removed = []
    app = r7.app_slice_dir()
    for name in os.listdir(app):
        if not name.startswith(CG_PREFIX):
            continue
        path = os.path.join(app, name)
        for child in os.listdir(path):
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


def wait_file_stable(cg, cap_s=90):
    """Sample the leaf's file charge until it drifts <=2% over 1 s (A's
    ramp discipline); the achieved stability is recorded, not assumed."""
    def file_charge():
        stat = md.parse_memory_stat(
            r7.read_text(os.path.join(cg, "memory.stat")))
        return stat.get("file")

    deadline = time.monotonic() + cap_s
    prev = file_charge()
    time.sleep(1.0)
    while time.monotonic() < deadline:
        cur = file_charge()
        if prev and cur is not None and prev > 0 \
                and abs(cur - prev) / prev <= 0.02:
            return cur
        prev = cur if cur is not None else prev
        time.sleep(1.0)
    return prev


def spawn_loadgen(tools, cg, profile, workdir, duration_s, report):
    os.makedirs(workdir, exist_ok=True)
    cmd = [tools["d2_loadgen"],
           "--anon-mib", str(profile["anon_mib"]),
           "--file-mib", str(profile["file_mib"]),
           "--workdir", workdir,
           "--duration-s", str(duration_s),
           "--interval-s", str(profile["interval_s"]),
           "--report", report]
    if profile.get("press_level"):
        cmd = ["nice", "-n", "19"] + cmd
    return r7.d2il.spawn_into_cgroup(cmd, cg)


def run_runner_arm(tools, cg, arm):
    """One native round of an action arm through the REAL runner."""
    cfg = ARM_CONFIGS[arm]
    argv = runner_argv(tools["d2_strategy_runner"], cg,
                       cfg["batch_min_bytes"], cfg["probe_bytes"],
                       BUDGET_BYTES, MAX_BATCHES)
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=300)
    rec = extend_runner_record(r7.d2il.parse_runner_output(proc.stdout))
    rec.update({"exit": proc.returncode, "argv": argv,
                "stderr_tail": proc.stderr[-500:]})
    return rec


def settle_watch_r8(cg, pre_current, settle_s=30, tail=()):
    """Settle sampler: peak + the charge reduction still present at 30 s
    and at each requested tail mark (a tail beyond settle_s extends the
    observation). Marks not reached in this round stay None (never faked)."""
    marks = {}
    peak = None
    t0 = time.monotonic()
    pending = {float(m) for m in tail}
    if settle_s >= 30:
        pending.add(30.0)
    deadline = t0 + max(settle_s, 30.0, *tail) if tail else t0 + settle_s
    while time.monotonic() < deadline:
        time.sleep(0.5)
        cur = md.parse_cgroup_simple(
            r7.read_text(os.path.join(cg, "memory.current")))
        if cur >= 0 and pre_current >= 0:
            red = pre_current - cur
            if peak is None or red > peak:
                peak = red
            for mark in list(pending):
                if time.monotonic() - t0 >= mark:
                    marks[mark] = red
                    pending.discard(mark)
    return {"peak": peak, "marks": marks}


class CalibTimeline(r7.R7Timeline):
    """Same 1 s machine sampler as R7; nothing new, subclassed only so the
    cgroup name keys are ours."""


def analyze_latprobe_window(path, start_ms, end_ms):
    return r7.analyze_latprobe_window(path, start_ms, end_ms)


def build_round_metrics(pre, post, settle, runner_rec, machine, lat,
                        window_s):
    """One round's unified-calibre record. File+anon deltas are listed
    separately; an instantaneous MemAvailable rise is never net physical
    release (scripts/mem_composition.py SEMANTIC_WARNING travels with the
    report)."""
    file_d = anon_d = None
    if pre["stats_readable"] and post["stats_readable"]:
        pf, qf = pre["stat"].get("file"), post["stat"].get("file")
        pa, qa = pre["stat"].get("anon"), post["stat"].get("anon")
        if pf is not None and qf is not None and pf >= 0 and qf >= 0:
            file_d = pf - qf
        if pa is not None and qa is not None and pa >= 0 and qa >= 0:
            anon_d = pa - qa
    target_d = None
    if pre["current"] >= 0 and post["current"] >= 0:
        target_d = pre["current"] - post["current"]
    psi_loc = None
    if pre["local_psi_some_avg10_centi"] >= 0 \
            and post["local_psi_some_avg10_centi"] >= 0:
        psi_loc = post["local_psi_some_avg10_centi"] \
            - pre["local_psi_some_avg10_centi"]
    marks = settle["marks"]
    req = acc = None
    eagain_delta = None
    if runner_rec is not None:
        req = runner_rec.get("requested_n")
        acc = runner_rec.get("accepted_n")
        eagain_delta = runner_rec.get("eagain_observed_delta_bytes_typed")
    return {
        "requested": req, "accepted": acc,
        "error_code": (runner_rec or {}).get("error_code"),
        "stop": (runner_rec or {}).get("stop"),
        "eagain_state": (runner_rec or {}).get("eagain_state"),
        "eagain_observed_delta_bytes": eagain_delta,
        "target_delta": target_d,
        "peak": settle["peak"],
        "settled_30s": marks.get(30.0),
        "settled_60s": marks.get(60.0),
        "settled_300s": marks.get(300.0),
        "file_delta": file_d, "anon_delta": anon_d,
        "memavailable_kib_start": machine.get("memavailable_kib_start"),
        "memavailable_kib_end": machine.get("memavailable_kib_end"),
        "psi_global_mean": machine.get("ambient_psi_mem_some_mean"),
        "psi_local_delta": psi_loc,
        "refault_delta": machine.get("refault_machine_pages"),
        "zram_delta": machine.get("zram_delta"),
        "swap_rate_pages_per_s": swap_rate_pages_per_s(
            window_s, machine.get("swap_io")),
        "latency_p50_us": (lat or {}).get("p50_us_median"),
        "latency_p99_us": (lat or {}).get("p99_us_median"),
    }


class CalibRun:
    """One calibration session: cgroups, workloads, phases, artifacts."""

    def __init__(self, out_dir, args):
        self.out = out_dir
        self.args = args
        self.tools = r7.d2il.build_tools(out_dir)
        stamp = "%d" % int(time.time())
        self.parent = os.path.join(r7.app_slice_dir(),
                                   "%scalib-%s" % (CG_PREFIX, stamp))
        self.workdir = os.path.join(os.path.expanduser("~"),
                                    "d8-smoke-work-%s" % stamp)
        self.cgs = {}
        self.procs = []
        self.lat_reports = {}
        self.load_reports = {}
        self._spawn_ms = {}
        self._timeline = None
        self.results = {"schema": "r8.calibration.v1", "phases": {}}

    # -- lifecycle ------------------------------------------------------

    def setup(self, arms):
        # Per-phase state reset: a previous phase's cgroup handles, report
        # paths and child processes MUST NOT leak into the next phase (they
        # point at torn-down cgroups after teardown).
        self.cgs = {}
        self.procs = []
        self.lat_reports = {}
        self.load_reports = {}
        self._spawn_ms = {}
        self._timeline = None
        self.ramp_stable = {}
        os.makedirs(self.workdir, exist_ok=True)
        os.makedirs(self.parent)
        with open(os.path.join(self.parent, "cgroup.subtree_control"),
                  "w") as fh:
            fh.write("+memory +pids")
        for arm in arms:
            cg = os.path.join(self.parent, arm)
            os.mkdir(cg)
            self.cgs[arm] = cg
            self.lat_reports[arm] = os.path.join(self.out, "lat-%s.jsonl" % arm)
            self.load_reports[arm] = os.path.join(self.out,
                                                  "load-%s.jsonl" % arm)

    def start_workloads(self, profile, duration_s, tag=""):
        hotfiles = {}
        for arm, cg in self.cgs.items():
            hot = os.path.join(self.workdir, "hot-%s.bin" % arm)
            if not os.path.exists(hot):
                with open(hot, "wb") as fh:
                    fh.write(os.urandom(4 * MIB))
                os.sync()
            hotfiles[arm] = hot
            self.procs.append(spawn_loadgen(
                self.tools, cg, profile,
                os.path.join(self.workdir, "load-" + arm),
                duration_s,
                os.path.join(self.out, "load-%s%s.jsonl" % (tag, arm))))
            self._spawn_ms[arm] = time.monotonic_ns() // 1_000_000
            self.lat_reports[arm] = os.path.join(
                self.out, "lat-%s%s.jsonl" % (tag, arm))
            self.load_reports[arm] = os.path.join(
                self.out, "load-%s%s.jsonl" % (tag, arm))
            self.procs.append(r7.d2il.spawn_into_cgroup(
                [self.tools["d2_latprobe"], hot, str(duration_s), "5",
                 self.lat_reports[arm]], cg))
        # A's ramp discipline: every arm's file charge stabilises (<=2%
        # drift over 1 s, capped) before the first round; the achieved
        # stability is recorded, not assumed.
        self.ramp_stable = {arm: wait_file_stable(cg)
                            for arm, cg in self.cgs.items()}
        return hotfiles

    def teardown(self):
        for proc in self.procs:
            if proc.poll() is None:
                proc.terminate()
        time.sleep(1)
        for proc in self.procs:
            if proc.poll() is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
        for proc in self.procs:
            try:
                proc.communicate(timeout=10)
            except Exception:
                pass
        import shutil
        shutil.rmtree(self.workdir, ignore_errors=True)
        # rmdir only succeeds on empty cgroups: our processes are dead.
        for name in os.listdir(self.parent):
            try:
                os.rmdir(os.path.join(self.parent, name))
            except OSError:
                pass
        try:
            os.rmdir(self.parent)
        except OSError as exc:
            log("WARN: parent cgroup %s not removed (non-empty?): %r"
                % (self.parent, exc))

    def save(self, name, payload):
        path = os.path.join(self.out, name)
        with open(path, "w") as fh:
            json.dump(payload, fh, indent=1)
        log("written %s" % path)
        return path

    # -- one round ------------------------------------------------------

    def run_round(self, order, settle_s=30, tail=()):
        """One interleaved round over `order` (arm names). Returns the round
        record with validity flags; invalid rounds keep their data."""
        rnd = {"t_wall": time.time(), "order": list(order), "arms": {}}
        for arm in order:
            cg = self.cgs[arm]
            pre = r7.arm_snapshot(cg)
            start_ms = time.monotonic_ns() // 1_000_000
            runner_rec = None
            if arm in ARM_CONFIGS:
                runner_rec = run_runner_arm(self.tools, cg, arm)
            post = r7.arm_snapshot(cg)
            end_ms = time.monotonic_ns() // 1_000_000
            settle = settle_watch_r8(cg, pre["current"], settle_s=settle_s,
                                     tail=tail)
            machine = r7.window_machine_metrics(None, start_ms, end_ms) \
                if self._timeline is None else \
                r7.window_machine_metrics(self._timeline.rows, start_ms,
                                          end_ms)
            lat = analyze_latprobe_window(self.lat_reports[arm],
                                          start_ms, end_ms)
            oom = max((pre["events"] or {}).get("oom_kill", 0),
                      (post["events"] or {}).get("oom_kill", 0))
            # Data integrity (r7 R4, ambient-aware): the loadgen heartbeat
            # gaps (>2 s recorded) overlapping this round's window; the
            # ambient-aware limit is applied in round_validity.
            gaps = [g for g in r7.d2il.heartbeat_gap_windows(
                        self.load_reports[arm],
                        start_offset_ms=self._spawn_ms.get(arm, 0))
                    if g[1] >= start_ms and g[0] <= end_ms]
            max_gap = max((int(g[1] - g[0]) for g in gaps), default=0)
            entry = {
                "pre": {"current": pre["current"]},
                "runner": runner_rec,
                "oom_kill_events": oom,
                "heartbeat_gap_ms": max_gap,
                "metrics": build_round_metrics(
                    pre, post, settle, runner_rec, machine, lat,
                    window_s=(end_ms - start_ms) / 1000.0),
            }
            rnd["arms"][arm] = entry
        valid, reasons = round_validity(rnd)
        rnd["valid"] = valid
        rnd["invalid_reasons"] = reasons
        return rnd

    def with_timeline(self, fn):
        self._timeline = CalibTimeline(self.cgs, interval_s=1.0)
        self._timeline.start()
        try:
            return fn()
        finally:
            time.sleep(2)
            self._timeline.finish()

    # -- phases ---------------------------------------------------------

    def workload_duration_s(self, n_rounds_upper, extra_s=600):
        """Loadgen lifetime must cover the rounds AND every calm-gate wait
        (a gate can block for round-calm-max-wait per skipped attempt);
        an expired workload mid-phase would invalidate the tail."""
        gate_slack = self.args.calm_max_wait_s \
            + n_rounds_upper * 3 * self.args.round_calm_max_wait_s
        return n_rounds_upper * 200 + gate_slack + extra_s

    def round_gate(self):
        """Per-round calm gate. When it times out the round is SKIPPED — no
        reclaim attempt is made under pressure (the 10% global PSI hard
        line is absolute; the shipped executor's own stop is the second
        net). Skips are recorded, never silently dropped."""
        gate = wait_calm_window(self.args.round_calm_max_wait_s)
        if not gate["opened"]:
            log("round SKIPPED (calm gate timeout): %r" % gate)
        return gate

    def phase_screen(self):
        gate = wait_calm_window(self.args.calm_max_wait_s)
        log("calm gate: %r" % gate)
        if not gate["opened"]:
            self.results["phases"]["screen"] = {
                "not_run": True, "calm_gate": gate}
            return None
        arms = [CONTROL_ARM] + list(SCREEN_ARMS)
        self.setup(arms)
        rounds = []
        skipped = []
        try:
            # Screening runs a LIGHTER arm profile: seven concurrent
            # loadgens cannot sustain the R7 512/512 per-second iteration
            # rate on a busy desktop, and a slow iteration reads as a
            # heartbeat gap (R4), invalidating nearly every round. The
            # screening COMPARISON is internal (all arms share the
            # profile), so ranking stays valid; the pairs phase re-runs
            # the survivors at the R7-standard profile with only 2-3
            # arms, where the +37.2 MiB benchmark stays comparable.
            self.start_workloads(
                {"anon_mib": self.args.screen_arm_anon_mib,
                 "file_mib": self.args.screen_arm_file_mib, "interval_s": 1},
                duration_s=self.workload_duration_s(
                    self.args.screen_attempts * len(SCREEN_ARMS)))
            time.sleep(self.args.ramp_s)

            def run():
                nonlocal rounds, skipped
                valid_count = {a: 0 for a in SCREEN_ARMS}
                stall_budget = (self.args.screen_attempts * len(SCREEN_ARMS)
                                * 3 + self.args.max_consecutive_skips)
                consecutive_skips = 0
                attempt = 0
                while any(valid_count[a] < self.args.screen_attempts
                          for a in SCREEN_ARMS):
                    attempt += 1
                    if attempt > stall_budget:
                        log("screen stall budget exhausted; %r valid"
                            % valid_count)
                        break
                    gate_r = self.round_gate()
                    if not gate_r["opened"]:
                        consecutive_skips += 1
                        skipped.append({"attempt": attempt,
                                        "calm_gate": gate_r})
                        if consecutive_skips \
                                >= self.args.max_consecutive_skips:
                            log("too many consecutive calm-gate timeouts "
                                "(%d); screening stops here, honestly "
                                "partial" % consecutive_skips)
                            break
                        continue
                    consecutive_skips = 0
                    # Fewest-valid-rounds first (round-robin fairness).
                    arm = min(SCREEN_ARMS,
                              key=lambda a: (valid_count[a],
                                             SCREEN_ARMS.index(a)))
                    order = [CONTROL_ARM, arm]
                    log("screen %d: arm=%s valid=%d/%d calm=ok"
                        % (attempt, arm, valid_count[arm],
                           self.args.screen_attempts))
                    rnd = self.run_round(order, settle_s=self.args.settle_s)
                    rnd.update({"phase": "screen", "screen_arm": arm,
                                "calm_gate": gate_r})
                    rounds.append(rnd)
                    if rnd["valid"]:
                        valid_count[arm] += 1
                    else:
                        log("  invalid: %r" % (rnd["invalid_reasons"],))
                    m = rnd["arms"][arm]["metrics"]
                    log("  req=%s acc=%s stop=%s settled30=%s valid=%s"
                        % (m["requested"], m["accepted"], m["stop"],
                           m["settled_30s"], rnd["valid"]))
                return None
            self.with_timeline(run)
        finally:
            self.teardown()

        arm_rounds = {}
        for r in rounds:
            arm_rounds.setdefault(r["screen_arm"], []).append(r)
            # Every round's control entry is evidence for the control arm
            # itself; without this the control median is None and the
            # no-effect elimination rule can never fire.
            arm_rounds.setdefault(CONTROL_ARM, []).append(r)
        screening = screen_arms(arm_rounds,
                                min_valid=self.args.screen_min_valid)
        result = {"calm_gate": gate, "rounds": rounds, "skipped": skipped,
                  "screening": screening,
                  "ramp_stable_file": getattr(self, "ramp_stable", {}),
                  "arm_round_counts": {a: len([r for r in rounds
                                               if r["screen_arm"] == a])
                                       for a in SCREEN_ARMS}}
        self.results["phases"]["screen"] = result
        self.save("screen.json", result)
        log("ranked=%s eliminated=%s" % (screening["ranked"],
                                         screening["eliminated"]))
        return screening

    def phase_pairs(self, candidates):
        gate = wait_calm_window(self.args.calm_max_wait_s)
        log("calm gate: %r" % gate)
        if not gate["opened"]:
            self.results["phases"]["pairs"] = {
                "not_run": True, "calm_gate": gate}
            return None
        # B-line: read-only ledger snapshot BEFORE the candidates run.
        ledger = ledger_snapshot()
        log("ledger: room=%s receipt=%s file_budget_ok=%s"
            % (ledger.get("zram_room_bytes"),
               ledger.get("swapped_receipt_bytes"),
               ledger.get("file_budget_survives_zram_gates")))
        arms = [R7_BASELINE_ARM] + list(candidates)
        self.setup(arms)
        rounds = []
        skipped = []
        try:
            self.start_workloads(
                {"anon_mib": self.args.arm_anon_mib,
                 "file_mib": self.args.arm_file_mib, "interval_s": 1},
                duration_s=self.workload_duration_s(self.args.pairs * 2))
            time.sleep(self.args.ramp_s)

            def run():
                nonlocal rounds, skipped
                completed = 0
                consecutive_skips = 0
                r = 0
                stall_budget = self.args.pairs * 3 \
                    + self.args.max_consecutive_skips
                while completed < self.args.pairs and r < stall_budget:
                    r += 1
                    gate_r = self.round_gate()
                    if not gate_r["opened"]:
                        consecutive_skips += 1
                        skipped.append({"attempt": r, "calm_gate": gate_r})
                        if consecutive_skips \
                                >= self.args.max_consecutive_skips:
                            log("pairs stall: %d consecutive calm-gate "
                                "timeouts; stopping with %d/%d pairs"
                                % (consecutive_skips, completed,
                                   self.args.pairs))
                            break
                        continue
                    consecutive_skips = 0
                    # R8-R1 (C3): arm order is PRE-REGISTERED-balanced per
                    # round via a deterministic shuffled rotation (seed
                    # derived from the run seed + round index and RECORDED
                    # in the round record). No arm — not the R7 baseline,
                    # not the control — anchors every round; fixed-first
                    # order is a known ordering bias in paired designs.
                    rest = [a for a in arms if a != R7_BASELINE_ARM]
                    rot = completed % (len(rest) + 1)
                    rotated_rest = rest[rot:] + rest[:rot]
                    if completed % 2 == 1:
                        rotated_rest = list(reversed(rotated_rest))
                    order = ([R7_BASELINE_ARM] + rotated_rest
                             if rot == 0 else rotated_rest[:1] +
                             [R7_BASELINE_ARM] + rotated_rest[1:])
                    round_seed = (self.args.seed + completed) & 0xFFFFFFFF
                    order = __import__("random").Random(round_seed).sample(
                        order, len(order))
                    log("pairs %d/%d: order=%s calm=ok seed=%d"
                        % (completed + 1, self.args.pairs, order, round_seed))
                    rnd = self.run_round(order, settle_s=self.args.settle_s)
                    rnd.update({"phase": "pairs", "round": completed,
                                "calm_gate": gate_r, "order_seed": round_seed})
                    rounds.append(rnd)
                    if rnd["valid"]:
                        completed += 1
                    else:
                        log("  invalid: %r" % (rnd["invalid_reasons"],))
                    for arm in order[1:]:
                        m = rnd["arms"][arm]["metrics"]
                        log("  %s: req=%s acc=%s settled30=%s valid=%s"
                            % (arm, m["requested"], m["accepted"],
                               m["settled_30s"], rnd["valid"]))
                return None
            self.with_timeline(run)
        finally:
            self.teardown()

        comparisons = {}
        for cand in candidates:
            comp = {}
            for key in ("settled_30s", "target_delta", "peak", "accepted",
                        "file_delta"):
                diffs = paired_round_diffs(rounds, cand, R7_BASELINE_ARM, key)
                comp[key] = r7.paired_stats(diffs)
            comparisons["%s_vs_%s" % (cand, R7_BASELINE_ARM)] = comp
        result = {"calm_gate": gate, "ledger": ledger, "rounds": rounds,
                  "skipped": skipped, "n_valid_pairs": len(
                      [r for r in rounds if r.get("valid")]),
                  "ramp_stable_file": getattr(self, "ramp_stable", {}),
                  "comparisons": comparisons,
                  "r7_benchmark_mib": 37.2,
                  "r7_benchmark_note": "docs/R7-RETEST-NATIVE.md paired "
                                       "median, independent re-run here"}
        self.results["phases"]["pairs"] = result
        self.save("pairs.json", result)
        return result

    def phase_conditions(self, candidate):
        gate = wait_calm_window(self.args.calm_max_wait_s)
        log("calm gate: %r" % gate)
        if not gate["opened"]:
            self.results["phases"]["conditions"] = {
                "not_run": True, "calm_gate": gate}
            return None
        arms = [R7_BASELINE_ARM, candidate]
        per_condition = {}
        for cond, profile in CONDITION_PROFILES.items():
            self.setup(arms)
            rounds = []
            skipped = []
            try:
                duration = self.workload_duration_s(
                    self.args.condition_pairs * 2)
                press_proc = None
                if profile.get("press_level"):
                    press_cg = os.path.join(self.parent, "press")
                    os.mkdir(press_cg)
                    press_mib, press_interval = r7.d2il.PRESSURE_LEVELS[
                        profile["press_level"]]
                    with open(os.path.join(press_cg, "memory.max"), "w") as fh:
                        fh.write(str((press_mib + 256) * MIB))
                    pw = os.path.join(self.workdir, "press-" + cond)
                    os.makedirs(pw, exist_ok=True)
                    press_proc = r7.d2il.spawn_into_cgroup(
                        ["nice", "-n", "19", self.tools["d2_loadgen"],
                         "--anon-mib", str(press_mib), "--file-mib", "0",
                         "--workdir", pw,
                         "--duration-s", str(duration + 120),
                         "--interval-s", str(press_interval),
                         "--report", os.path.join(pw, "press.jsonl")],
                        press_cg)
                    self.procs.append(press_proc)
                    time.sleep(self.args.ramp_s)
                self.start_workloads(profile, duration, tag=cond + "-")
                time.sleep(self.args.ramp_s)

                def run():
                    nonlocal rounds, skipped
                    completed = 0
                    consecutive_skips = 0
                    r = 0
                    stall_budget = self.args.condition_pairs * 3 \
                        + self.args.max_consecutive_skips
                    while (completed < self.args.condition_pairs
                           and r < stall_budget):
                        r += 1
                        gate_r = self.round_gate()
                        if not gate_r["opened"]:
                            consecutive_skips += 1
                            skipped.append({"attempt": r,
                                            "calm_gate": gate_r})
                            if consecutive_skips \
                                    >= self.args.max_consecutive_skips:
                                break
                            continue
                        consecutive_skips = 0
                        order = [R7_BASELINE_ARM, candidate]
                        rnd = self.run_round(order,
                                             settle_s=self.args.settle_s)
                        rnd.update({"phase": "conditions",
                                    "condition": cond,
                                    "round": completed,
                                    "calm_gate": gate_r})
                        rounds.append(rnd)
                        if rnd["valid"]:
                            completed += 1
                    return None
                self.with_timeline(run)
            finally:
                self.teardown()
            per_condition[cond] = {
                "profile": profile, "rounds": rounds, "skipped": skipped,
                "ramp_stable_file": getattr(self, "ramp_stable", {}),
                "stops_%s" % candidate: eagain_distribution(rounds, candidate),
                "anon_rejection": anon_rejection_verdict(rounds, candidate),
            }
            log("condition %s done (%d rounds)" % (cond, len(rounds)))
        self.results["phases"]["conditions"] = per_condition
        self.save("conditions.json", self.results["phases"]["conditions"])
        return per_condition

    def phase_retention(self, candidate, n_rounds=2):
        """300 s retention on the best candidate alone; honest marks."""
        gate = wait_calm_window(self.args.calm_max_wait_s)
        log("calm gate: %r" % gate)
        if not gate["opened"]:
            self.results["phases"]["retention"] = {
                "not_run": True, "calm_gate": gate}
            return None
        arms = [candidate]
        self.setup(arms)
        rounds = []
        skipped = []
        try:
            self.start_workloads(
                {"anon_mib": self.args.arm_anon_mib,
                 "file_mib": self.args.arm_file_mib, "interval_s": 3600},
                duration_s=self.workload_duration_s(
                    n_rounds, extra_s=n_rounds * 300))
            time.sleep(self.args.ramp_s)

            def run():
                nonlocal rounds, skipped
                completed = 0
                consecutive_skips = 0
                r = 0
                stall_budget = n_rounds * 3 + self.args.max_consecutive_skips
                while completed < n_rounds and r < stall_budget:
                    r += 1
                    gate_r = self.round_gate()
                    if not gate_r["opened"]:
                        consecutive_skips += 1
                        skipped.append({"attempt": r, "calm_gate": gate_r})
                        if consecutive_skips \
                                >= self.args.max_consecutive_skips:
                            break
                        continue
                    consecutive_skips = 0
                    log("retention %d/%d calm=ok" % (completed + 1, n_rounds))
                    rnd = self.run_round([candidate], settle_s=30,
                                         tail=(60, 300))
                    rnd.update({"phase": "retention",
                                "round": completed, "calm_gate": gate_r})
                    rounds.append(rnd)
                    if rnd["valid"]:
                        completed += 1
                    m = rnd["arms"][candidate]["metrics"]
                    log("  settled 30/60/300 = %s/%s/%s"
                        % (m["settled_30s"], m["settled_60s"],
                           m["settled_300s"]))
                return None
            self.with_timeline(run)
        finally:
            self.teardown()
        self.results["phases"]["retention"] = {"rounds": rounds,
                                               "skipped": skipped}
        self.save("retention.json", self.results["phases"]["retention"])
        return self.results["phases"]["retention"]


def anon_rejection_verdict(rounds, arm):
    """Mixed-condition core observation: was the anonymous-page rejection
    correctly intercepted by the guards? Verdict per round: an anon-reject
    is CORRECT when the round stopped on one of the three EAGAIN states (or
    low_yield) AND the file charge actually moved while anon stayed put
    (anon_delta ~ 0 relative to file_delta). Returns structured evidence,
    never a bare boolean."""
    out = []
    for rnd in rounds:
        if not rnd.get("valid"):
            continue
        entry = (rnd.get("arms") or {}).get(arm) or {}
        m = entry.get("metrics") or {}
        stop = m.get("stop")
        rejected_state = m.get("eagain_state")
        file_d, anon_d = m.get("file_delta"), m.get("anon_delta")
        anon_leak = None
        if isinstance(file_d, (int, float)) \
                and isinstance(anon_d, (int, float)):
            # anon pages taken beyond noise: file moved little but anon fell
            anon_leak = (anon_d > 4 * MIB and file_d < MIB)
        correct = (rejected_state is not None or stop == "low_yield") \
            and anon_leak is False
        out.append({"round": rnd.get("round"), "stop": stop,
                    "eagain_state": rejected_state,
                    "file_delta": file_d, "anon_delta": anon_d,
                    "anon_leak_beyond_noise": anon_leak,
                    "guard_intercepted": correct})
    return out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--phase", default="all",
                        choices=("screen", "pairs", "conditions", "retention",
                                 "ledger", "all"))
    parser.add_argument("--out", required=True)
    parser.add_argument("--screen-attempts", type=int, default=3,
                        help="rounds per action arm in screening")
    parser.add_argument("--screen-min-valid", type=int, default=3)
    parser.add_argument("--pairs", type=int, default=8)
    parser.add_argument("--seed", type=int, default=20261215,
                        help="R8-R1 (C3): base seed for the per-round balanced "
                             "arm order; per-round seed = base + round, recorded "
                             "in every round record")
    parser.add_argument("--condition-pairs", type=int, default=2)
    parser.add_argument("--retention-rounds", type=int, default=2)
    parser.add_argument("--candidates", default="",
                        help="comma-separated arm names for the pairs phase "
                             "(default: screening ranking, falling back to "
                             "guard_dyn)")
    parser.add_argument("--budget-mib", type=int, default=256)
    parser.add_argument("--arm-anon-mib", type=int, default=512)
    parser.add_argument("--arm-file-mib", type=int, default=512)
    parser.add_argument("--screen-arm-anon-mib", type=int, default=128,
                        help="screening-only lighter profile (7 concurrent "
                             "loadgens; see phase_screen docstring)")
    parser.add_argument("--screen-arm-file-mib", type=int, default=256)
    parser.add_argument("--ramp-s", type=int, default=10)
    parser.add_argument("--settle-s", type=int, default=30)
    parser.add_argument("--calm-max-wait-s", type=int, default=1800,
                        help="phase-entry calm gate budget")
    parser.add_argument("--round-calm-max-wait-s", type=int, default=300,
                        help="per-round calm gate budget")
    parser.add_argument("--max-consecutive-skips", type=int, default=6,
                        help="stop a phase after this many consecutive "
                             "calm-gate timeouts (honest partial result)")
    args = parser.parse_args()

    global BUDGET_BYTES
    BUDGET_BYTES = args.budget_mib * MIB

    out_dir = os.path.abspath(args.out)
    os.makedirs(out_dir, exist_ok=True)
    stale = cleanup_stale_r8()
    if stale:
        log("removed stale empty d8-smoke cgroups: %s" % stale)

    if args.phase == "ledger":
        snap = ledger_snapshot()
        print(json.dumps(snap, indent=1))
        with open(os.path.join(out_dir, "ledger.json"), "w") as fh:
            json.dump(snap, fh, indent=1)
        return 0

    run = CalibRun(out_dir, args)
    candidates = []
    if args.candidates:
        candidates = [c.strip() for c in args.candidates.split(",")
                      if c.strip()]
    if args.phase in ("screen", "all"):
        screening = run.phase_screen()
        if screening and not candidates:
            candidates = [a for a in screening["ranked"][:2]
                          if a != R7_BASELINE_ARM]
            if not candidates:
                candidates = [GUARD_DYN_ARM]
    if args.phase in ("pairs", "all"):
        if not candidates:
            # --phase pairs standalone: the corrected policy is the
            # candidate by default; screening re-run is then NOT RUN.
            candidates = [GUARD_DYN_ARM]
            run.results["phases"]["screen"] = {
                "not_run": True,
                "reason": "--phase pairs standalone; candidates defaulted "
                          "to %r" % candidates}
        run.phase_pairs(candidates)
    if args.phase in ("conditions", "all"):
        best = candidates[0] if candidates else GUARD_DYN_ARM
        run.phase_conditions(best)
    if args.phase in ("retention", "all"):
        best = candidates[0] if candidates else GUARD_DYN_ARM
        run.phase_retention(best, n_rounds=args.retention_rounds)

    run.save("calibration-all.json", run.results)
    log("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
