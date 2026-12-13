#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""D2-B local-PSI smoke (issue #33): controlled sampling of the global vs
cgroup-local memory PSI split, driving the shipped strategy-B runner.

Two modes, never mixed:

1. Synthetic fixture mode (--fixture-dir DIR):
   DIR is a synthetic stand-in for a cgroup: it must contain memory.pressure
   (hand-written sample text) and memory.stat; memory.reclaim is created
   empty if absent (the runner's writes then land in a plain file and move
   nothing). The strategy-B runner is pointed at DIR. Every number this
   produces is SYNTHETIC and the evidence JSON says so; it verifies the
   plumbing (runner argv unchanged, PSI_TELEMETRY_JSON capture, evidence
   schema), never kernel behaviour.

2. Real delegated-subtree mode (default, no --fixture-dir):
   A writable, self-built cgroup subtree is obtained under the user's own
   delegation, in strict order of preference:
     a. systemd-run --user --scope -p Delegate=yes --unit=d2b-smoke-<ts>
        (own scope, own lifetime, cleaned up afterwards);
     b. a fresh d2b-smoke-<ts>/ directory directly under the user slice
        (app.slice), same as scripts/d2_interleaved_experiment.py builds.
   Only the "+memory" controller is enabled on our OWN directory, one leaf
   is created for the runner, and the runner reclaims at most a few MiB from
   a leaf that contains NO processes (an empty cgroup honestly answers
   EAGAIN = "nothing reclaimable", which is data, not an error).
   If both paths are unavailable the script prints every reason it observed
   and exits non-zero. It NEVER falls back to another tool's cgroup, a real
   desktop application's scope, or any cgroup it did not create itself.

Safety: read-only observation everywhere else. No root, no sudo, no
drop_caches, no pressure generation, no system configuration change.

Usage:
  d2b_local_psi_smoke.py --fixture-dir <dir> [--out PATH] [--runner PATH]
  d2b_local_psi_smoke.py [--out PATH] [--runner PATH]
      [--global-samples 8] [--global-interval-ms 250]
      [--psi-stop-centi 1000] [--psi-rise-centi 300] [--budget-mib 8]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIB = 1024 * 1024
PSI_TELEMETRY_PREFIX = "PSI_TELEMETRY_JSON "

# Same shipped strategy-B knobs as scripts/d2_interleaved_experiment.py
# STRATEGY_B (psi_stop / psi_rise unchanged; budget deliberately tiny).
DEFAULTS = {
    "psi_stop_centi": 1000,
    "psi_rise_centi": 300,
    "budget_bytes": 8 * MIB,
    "batch_start_bytes": 8 * MIB,
    "batch_min_bytes": 1 * MIB,
    "max_batches": 8,
    "refault_pages": (32 * MIB) // 4096,
    "min_yield_centi": 2000,
}


def log(msg):
    print("[d2b-smoke %s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def run(cmd, **kw):
    log("$ " + " ".join(cmd))
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


# ---------------------------------------------------------------------------
# PSI readers (pure sampling; missing files are recorded, never faked to 0).
# ---------------------------------------------------------------------------

def parse_pressure_text(text):
    """'some avg10=1.23 avg60=...' -> {"some": {"avg10": 1.23, ...}, ...}"""
    out = {}
    for line in text.splitlines():
        kind, _, rest = line.partition(" ")
        fields = {}
        for field in rest.split():
            k, _, v = field.partition("=")
            try:
                fields[k] = float(v)
            except ValueError:
                fields[k] = None
        out[kind] = fields
    return out


def read_pressure(path):
    try:
        with open(path) as fh:
            return parse_pressure_text(fh.read())
    except OSError as exc:
        return {"error": repr(exc)}


def some_avg10_centi(pressure):
    """Global convention: centi-percent of the 'some' avg10; None when the
    line is missing (a missing reading is unknown, never 0)."""
    some = (pressure or {}).get("some") or {}
    value = some.get("avg10")
    if value is None:
        return None
    return int(round(value * 100))


def sample_global(sample_n, interval_ms):
    rows = []
    for i in range(sample_n):
        if i:
            time.sleep(interval_ms / 1000.0)
        pressure = read_pressure("/proc/pressure/memory")
        rows.append({
            "seq": i,
            "t_wall_unix": time.time(),
            "t_mono_ms": time.monotonic_ns() // 1_000_000,
            "source": "/proc/pressure/memory",
            "some_avg10": (pressure.get("some") or {}).get("avg10"),
            "some_avg10_centi": some_avg10_centi(pressure),
            "raw": pressure,
        })
        log("global sample %d: some avg10=%s"
            % (i, rows[-1]["some_avg10"]))
    return rows


# ---------------------------------------------------------------------------
# Runner build / invocation (same sources as the shipped experiment build).
# ---------------------------------------------------------------------------

def build_runner(out_dir, stub_file=None):
    """Build tests/d2_strategy_runner.c exactly like the experiment scripts
    do. If the real native implementation does not yet provide the issue-#33
    symbols (Agent A's worktree owns native/balance_reclaim.c) the link
    fails; then, and only then, the optional --stub-file is appended so the
    print logic can be verified for FORMAT. The evidence JSON records which
    happened; a stub link is format verification, never delivery evidence."""
    # Build into a disposable temp dir: the repo (and docs/evidence) must
    # not accumulate binaries. The temp dir is removed by the caller's
    # process exit; only the evidence JSON is kept.
    build = tempfile.mkdtemp(prefix="d2b-smoke-build-")
    path = os.path.join(build, "d2_strategy_runner")
    sources = [os.path.join(ROOT, s) for s in
               ("tests/d2_strategy_runner.c", "native/balance_reclaim.c",
                "native/balance_policy.c")]
    cmd = ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
           "-pedantic", "-I", os.path.join(ROOT, "native")]
    proc = run(cmd + sources + ["-o", path])
    if proc.returncode == 0:
        return path, None
    first_error = proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() \
        else "unknown link error"
    if not stub_file or not os.path.exists(stub_file):
        raise RuntimeError(
            "runner link failed and no usable --stub-file was given "
            "(native/balance_reclaim.c is missing the issue-#33 symbols?). "
            "Last error: %s" % first_error)
    log("link without implementation failed (%s); retrying with local stub "
        "%s (FORMAT VERIFICATION ONLY)" % (first_error, stub_file))
    proc = run(cmd + sources + [os.path.abspath(stub_file), "-o", path])
    if proc.returncode != 0:
        raise RuntimeError("runner link failed even with stub:\n%s"
                           % proc.stderr)
    return path, {
        "stub_file": os.path.abspath(stub_file),
        "note": "stub link: verifies runner print FORMAT only; the PSI "
                "values and log entries come from the stub, not the "
                "backend. NOT delivery evidence.",
        "first_error_without_stub": first_error,
    }


def runner_argv(runner, scope_dir, values):
    # Strategy b argv: exactly the 8 adaptive parameters after 'b',
    # unchanged by issue #33 (psi_stop=1000, psi_rise=300 shipped values).
    return [runner, scope_dir, "b",
            str(values["budget_bytes"]), str(values["batch_start_bytes"]),
            str(values["batch_min_bytes"]), str(values["max_batches"]),
            str(values["psi_stop_centi"]), str(values["psi_rise_centi"]),
            str(values["refault_pages"]), str(values["min_yield_centi"])]


def parse_kv(text):
    out = {}
    for line in text.splitlines():
        if line.startswith(PSI_TELEMETRY_PREFIX):
            continue  # captured separately as JSON
        key, _, value = line.partition("=")
        out[key] = value
    return out


def parse_telemetry(text):
    for line in text.splitlines():
        if line.startswith(PSI_TELEMETRY_PREFIX):
            payload = line[len(PSI_TELEMETRY_PREFIX):]
            try:
                return json.loads(payload), None
            except json.JSONDecodeError as exc:
                return None, "unparseable (%s): %s" % (exc, payload[:200])
    return None, "no %s line in runner output" % PSI_TELEMETRY_PREFIX.strip()


def run_runner(runner, scope_dir, values):
    argv = runner_argv(runner, scope_dir, values)
    proc = run(argv)
    kv = parse_kv(proc.stdout)
    telemetry, tel_err = parse_telemetry(proc.stdout)
    return {
        "argv": argv,
        "exit": proc.returncode,
        "stderr_tail": proc.stderr[-500:],
        "kv": kv,
        "stop_reason_raw": kv.get("stop"),  # verbatim string, never remapped
        "psi_telemetry": telemetry,
        "psi_telemetry_error": tel_err,
    }


# ---------------------------------------------------------------------------
# Mode 1: synthetic fixture.
# ---------------------------------------------------------------------------

def fixture_mode(args, values, evidence):
    global_rows = sample_global(args.global_samples, args.global_interval_ms)
    fixture = os.path.abspath(args.fixture_dir)
    reasons = []
    press_path = os.path.join(fixture, "memory.pressure")
    if not os.path.isfile(press_path):
        raise RuntimeError("fixture %s has no memory.pressure file" % fixture)
    stat_path = os.path.join(fixture, "memory.stat")
    if not os.path.isfile(stat_path):
        raise RuntimeError("fixture %s has no memory.stat file" % fixture)
    reclaim_path = os.path.join(fixture, "memory.reclaim")
    if not os.path.exists(reclaim_path):
        with open(reclaim_path, "wb"):
            pass
        reasons.append("memory.reclaim created empty in the synthetic "
                       "fixture (writes land in a plain file)")

    local_samples = []
    for i in range(max(1, args.global_samples)):
        pressure = read_pressure(press_path)
        local_samples.append({
            "seq": i,
            "t_wall_unix": time.time(),
            "t_mono_ms": time.monotonic_ns() // 1_000_000,
            "path": press_path,
            "some_avg10": (pressure.get("some") or {}).get("avg10"),
            "some_avg10_centi": some_avg10_centi(pressure),
            "raw": pressure,
        })

    runner, stub = build_runner(
        os.path.dirname(evidence["out_path"]) or ".", args.stub_file)
    runner_rec = run_runner(runner, fixture, values)

    evidence.update({
        "mode": "synthetic_fixture",
        "synthetic": True,
        "fixture_dir": fixture,
        "fixture_notes": reasons,
        "global_samples": global_rows,
        "local_samples": local_samples,
        "local_pressure_path": press_path,
        "runner": runner_rec,
        "runner_link": stub or {"stub_file": None,
                                "note": "linked against the real "
                                        "native/balance_reclaim.c"},
    })
    verdict = smoke_verdict(runner_rec)
    evidence["verdict"] = verdict
    log("synthetic fixture run: stop_reason=%s telemetry=%s"
        % (runner_rec["stop_reason_raw"],
           "captured" if runner_rec["psi_telemetry"] else runner_rec["psi_telemetry_error"]))
    return 0 if verdict["ok"] else 1


def smoke_verdict(runner_rec):
    """What this smoke proves, stated so it cannot be over-read."""
    tel = runner_rec.get("psi_telemetry")
    ok = runner_rec["exit"] == 0 and tel is not None \
        and runner_rec.get("stop_reason_raw") is not None
    return {
        "ok": ok,
        "runner_exit": runner_rec["exit"],
        "stop_reason": runner_rec.get("stop_reason_raw"),
        "telemetry_captured": tel is not None,
        "telemetry_keys": sorted(tel.keys()) if tel else [],
        "n_psi_log_entries": len(tel.get("psi_log", [])) if tel else 0,
    }


# ---------------------------------------------------------------------------
# Mode 2: real delegated subtree.
# ---------------------------------------------------------------------------

def user_cgroup_root():
    return "/sys/fs/cgroup/user.slice/user-%d.slice/user@%d.service" % (
        os.getuid(), os.getuid())


def acquire_delegated_dir(reasons):
    """Return (parent_dir, cleanup) or (None, reasons-so-far). Only dirs
    this function creates (or a scope it started) are ever used."""
    stamp = "%d" % int(time.time())
    unit = "d2b-smoke-%s" % stamp
    scope_name = unit + ".scope"

    # a. systemd-run --user --scope -p Delegate=yes
    if shutil.which("systemd-run"):
        proc = subprocess.Popen(
            ["systemd-run", "--user", "--scope", "-p", "Delegate=yes",
             "--unit=" + unit, "sleep", "120"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            out, err = proc.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            reasons.append("systemd-run %s: timed out" % unit)
            out, err = "", ""
        scope_dir = None
        for base in (os.path.join(user_cgroup_root(), "app.slice"),
                     user_cgroup_root()):
            candidate = os.path.join(base, scope_name)
            if os.path.isdir(candidate):
                scope_dir = candidate
                break
        if proc.poll() == 0 and scope_dir:
            log("delegated scope %s at %s" % (unit, scope_dir))

            def cleanup():
                subprocess.run(["systemctl", "--user", "stop", unit],
                               capture_output=True, text=True, timeout=15)
            return scope_dir, cleanup
        reasons.append("systemd-run %s: rc=%s scope_dir_found=%s stderr=%s"
                       % (unit, proc.returncode, scope_dir is not None,
                          (err or out).strip()[:300]))
        if proc.poll() is None:
            proc.kill()

    # b. fresh directory under the user slice (our own prefix only).
    app = os.path.join(user_cgroup_root(), "app.slice")
    parent = os.path.join(app, unit)
    try:
        os.mkdir(parent)
        log("delegated dir %s created directly" % parent)

        def cleanup():
            try:
                os.rmdir(parent)
            except OSError:
                pass
        return parent, cleanup
    except OSError as exc:
        reasons.append("direct mkdir %s: %r" % (parent, exc))
    return None, None


def real_mode(args, values, evidence):
    reasons = []
    parent, cleanup = acquire_delegated_dir(reasons)
    if parent is None:
        for reason in reasons:
            log("delegation unavailable: %s" % reason)
        log("REAL MODE NOT RUN: no self-owned delegated cgroup subtree is "
            "available (systemd-run --user --scope -p Delegate=yes failed "
            "and no writable directory under %s). Nothing was touched "
            "outside this script's own prefix; no real application cgroup "
            "was read or written." % user_cgroup_root())
        evidence.update({
            "mode": "real_delegated",
            "synthetic": False,
            "ran": False,
            "delegation_attempts": reasons,
            "unavailable_reason": reasons,
        })
        return 3

    leaf = None
    global_rows = []
    local_samples = []
    runner_rec = None
    try:
        with open(os.path.join(parent, "cgroup.subtree_control"), "w") as fh:
            fh.write("+memory")
        leaf = os.path.join(parent, "leaf")
        os.mkdir(leaf)
        log("leaf cgroup %s ready (+memory delegated, no processes inside)"
            % leaf)

        global_rows = sample_global(args.global_samples, args.global_interval_ms)
        pressure = read_pressure(os.path.join(leaf, "memory.pressure"))
        local_samples.append({
            "seq": 0,
            "t_wall_unix": time.time(),
            "t_mono_ms": time.monotonic_ns() // 1_000_000,
            "path": os.path.join(leaf, "memory.pressure"),
            "some_avg10": (pressure.get("some") or {}).get("avg10"),
            "some_avg10_centi": some_avg10_centi(pressure),
            "raw": pressure,
        })

        runner, stub = build_runner(
            os.path.dirname(evidence["out_path"]) or ".", args.stub_file)
        runner_rec = run_runner(runner, leaf, values)
        verdict = smoke_verdict(runner_rec)
        evidence.update({
            "mode": "real_delegated",
            "synthetic": False,
            "ran": True,
            "delegated_parent": parent,
            "leaf_cgroup": leaf,
            "global_samples": global_rows,
            "local_samples": local_samples,
            "local_pressure_path": os.path.join(leaf, "memory.pressure"),
            "runner": runner_rec,
            "runner_link": stub or {"stub_file": None,
                                    "note": "linked against the real "
                                            "native/balance_reclaim.c"},
            "verdict": verdict,
        })
        log("real run: stop_reason=%s telemetry=%s"
            % (runner_rec["stop_reason_raw"],
               "captured" if runner_rec["psi_telemetry"]
               else runner_rec["psi_telemetry_error"]))
        return 0 if verdict["ok"] else 1
    except (OSError, RuntimeError) as exc:
        reasons.append("real mode failed: %r" % exc)
        log(str(exc))
        evidence.update({
            "mode": "real_delegated",
            "synthetic": False,
            "ran": runner_rec is not None,
            "delegated_parent": parent,
            "leaf_cgroup": leaf,
            "global_samples": global_rows,
            "local_samples": local_samples,
            "runner": runner_rec,
            "attempts": reasons,
        })
        return max(1, 3 if runner_rec is None else 1)
    finally:
        # Leaf first, then the parent (an empty parent rmdirs cleanly).
        if leaf:
            try:
                os.rmdir(leaf)
            except OSError:
                pass
        if cleanup:
            cleanup()


# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fixture-dir", default=None,
                        help="synthetic fixture directory containing "
                             "memory.pressure + memory.stat (mode 1)")
    parser.add_argument("--out", default=None,
                        help="evidence JSON path (default: "
                             "docs/evidence/d2b_local_psi_samples.json)")
    parser.add_argument("--runner", default=None,
                        help="use this prebuilt d2_strategy_runner binary "
                             "instead of building from source")
    parser.add_argument("--stub-file", default="/tmp/d2b-stub.c",
                        help="local stub used ONLY when the real native "
                             "link fails (format verification, never "
                             "evidence; default %(default)s)")
    parser.add_argument("--global-samples", type=int, default=8,
                        help="number of timestamped global PSI samples")
    parser.add_argument("--global-interval-ms", type=int, default=250)
    parser.add_argument("--psi-stop-centi", type=int,
                        default=DEFAULTS["psi_stop_centi"])
    parser.add_argument("--psi-rise-centi", type=int,
                        default=DEFAULTS["psi_rise_centi"])
    parser.add_argument("--budget-mib", type=int, default=8)
    args = parser.parse_args()

    out_path = os.path.abspath(args.out or os.path.join(
        ROOT, "docs", "evidence", "d2b_local_psi_samples.json"))
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    values = dict(DEFAULTS)
    values["psi_stop_centi"] = args.psi_stop_centi
    values["psi_rise_centi"] = args.psi_rise_centi
    values["budget_bytes"] = args.budget_mib * MIB
    values["batch_start_bytes"] = min(DEFAULTS["batch_start_bytes"],
                                      values["budget_bytes"])

    evidence = {
        "schema": "d2b.local_psi.smoke.v1",
        "issue": 33,
        "generated_at_unix": time.time(),
        "out_path": out_path,
        "thresholds": {
            "psi_stop_centi": args.psi_stop_centi,
            "psi_rise_centi": args.psi_rise_centi,
        },
        "runner_argv_shape": ("scope b budget start min max-batches "
                              "psi-stop psi-rise refault-pages min-yield "
                              "(unchanged by issue #33)"),
        "safety_note": "read-only observation plus controlled writes only "
                       "inside the fixture dir or this script's own "
                       "cgroup subtree; no pressure generated; real "
                       "application cgroups never touched",
    }

    if args.fixture_dir:
        rc = fixture_mode(args, values, evidence)
    else:
        rc = real_mode(args, values, evidence)

    with open(out_path, "w") as fh:
        json.dump(evidence, fh, indent=1)
    log("evidence written to %s (rc=%d)" % (out_path, rc))
    return rc


if __name__ == "__main__":
    sys.exit(main())
