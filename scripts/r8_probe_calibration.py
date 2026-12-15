#!/usr/bin/env python3
"""R8 A1 calibration: probe-batch sizing on the real merged executor.

The R7 native retest (docs/R7-RETEST-NATIVE.md) showed the dynamic entry
works but the probe batch == batch_min (32 MiB) rejects wholesale on
"no cold pages" in 5 of 8 rounds. R8 decouples the probe (probe_bytes)
from the floor. This driver measures which probe size actually learns
something on a real cgroup: probe sizes 4/8/16/32 MiB, >=3 rounds each,
against a self-built cgroup filled with file cache by tests/d2_loadgen.c.

Per round:
  - a FRESH leaf cgroup under the user's own delegated subtree
    (user@<uid>.service/app.slice/d8-probe-*/), populated only by a
    d2_loadgen this script spawned (anon + clean file cache);
  - the arm's file charge is sampled until it stabilises (<=2% drift
    over 1 s, hard cap 90 s), so every probe starts from comparable load;
  - one native dynamic round through d2_strategy_runner (the REAL merged
    path): strategy b, batch_start=0, batch_min=32 MiB, the R7 retest's
    factory guards, probe_bytes the only variable;
  - record probe_accept_centi, the write sequence (probe size + the
    derived first real batch = the amplification behaviour), stop reason
    and the honest target delta.

Safety boundary (identical to the D2/D2B/R7 experiments): every cgroup is
created by this script under the user's own delegated subtree, populated
only with processes this script spawned, and removed on exit.
memory.reclaim is written only to those self-built leaf cgroups. No root,
no sudo, no drop_caches, no swapoff, no real desktop application cgroup
touched, no global state change, no Swap/ZRAM modification.
"""
import argparse
import json
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import r7_experiment as r7  # noqa: E402  (machinery + GUARDS owner)
import memory_diagnostics as md  # noqa: E402

MIB = r7.MIB

PROBE_SIZES_MIB = [4, 8, 16, 32]
CG_PREFIX = "d8-probe-"
LOADGEN_ANON_MIB = 256
LOADGEN_FILE_MIB = 512
BUDGET_BYTES = 256 * MIB
BATCH_MIN = 32 * MIB
MAX_BATCHES = 8
STABILISE_CAP_S = 90


def log(msg):
    print("[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def read_file_charge(cg):
    stat = md.parse_memory_stat(r7.read_text(os.path.join(cg, "memory.stat")))
    return stat.get("file")


def wait_until_stable(cg, cap_s=STABILISE_CAP_S):
    """Sample the leaf's file charge until it drifts <=2% over 1 s."""
    deadline = time.monotonic() + cap_s
    prev = read_file_charge(cg)
    time.sleep(1.0)
    while time.monotonic() < deadline:
        cur = read_file_charge(cg)
        if prev and cur is not None and prev > 0:
            drift = abs(cur - prev) / prev
            if drift <= 0.02:
                return cur
        prev = cur if cur is not None else prev
        time.sleep(1.0)
    return prev


def run_one_round(tools, parent, workdir, probe_bytes, index):
    leaf = os.path.join(parent, "leaf-%d" % index)
    os.mkdir(leaf)
    proc = None
    try:
        round_workdir = os.path.join(workdir, "round-%d" % index)
        os.makedirs(round_workdir, exist_ok=True)
        report = os.path.join(round_workdir, "loadgen.jsonl")
        proc = r7.d2il.spawn_into_cgroup(
            [tools["d2_loadgen"],
             "--anon-mib", str(LOADGEN_ANON_MIB),
             "--file-mib", str(LOADGEN_FILE_MIB),
             "--workdir", round_workdir,
             "--duration-s", "300", "--interval-s", "1",
             "--report", report], leaf)
        stable_file = wait_until_stable(leaf)

        argv = [tools["d2_strategy_runner"], leaf, "b", str(BUDGET_BYTES),
                "0", str(BATCH_MIN), str(MAX_BATCHES),
                str(r7.GUARDS["psi_stop_centi"]),
                str(r7.GUARDS["psi_rise_centi"]),
                str(r7.GUARDS["refault_pages"]),
                str(r7.GUARDS["min_yield_centi"]),
                str(probe_bytes)]
        import subprocess
        t0 = time.monotonic()
        ran = subprocess.run(argv, capture_output=True, text=True, timeout=300)
        elapsed_s = time.monotonic() - t0
        rec = r7.d2il.parse_runner_output(ran.stdout)
        rec.update({"exit": ran.returncode, "stderr_tail": ran.stderr[-300:],
                    "elapsed_s": round(elapsed_s, 2),
                    "probe_bytes": probe_bytes,
                    "file_at_start": stable_file})
        # honest target delta from the runner's own before/after readings
        fb, fa = rec.get("file_before"), rec.get("file_after_runner")
        try:
            rec["target_delta"] = int(fb) - int(fa)
        except (TypeError, ValueError):
            rec["target_delta"] = None
        # write sequence: [caps-probe "0", probe batch, first real batch, ...]
        try:
            writes = [int(x) for x in rec.get("writes", "").split(",") if x]
        except ValueError:
            writes = []
        rec["write_sequence"] = writes
        rec["probe_write"] = writes[1] if len(writes) > 1 else None
        rec["first_real_batch"] = writes[2] if len(writes) > 2 else None
        return leaf, rec
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:
                proc.kill()
        # rmdir only succeeds on an empty cgroup: our processes are dead.
        try:
            os.rmdir(leaf)
        except OSError as exc:
            log("WARN: leaf cgroup %s not removed: %r" % (leaf, exc))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True)
    parser.add_argument("--rounds-per-size", type=int, default=3)
    parser.add_argument("--sizes-mib", default=",".join(
        str(s) for s in PROBE_SIZES_MIB))
    args = parser.parse_args()

    sizes = [int(s) for s in args.sizes_mib.split(",") if s]
    os.makedirs(args.out, exist_ok=True)
    tools = r7.d2il.build_tools(args.out)

    stale = r7.cleanup_stale_cgroups()
    if stale:
        log("removed stale empty d7-smoke cgroups: %s" % stale)
    stamp = "%d" % int(time.time())
    parent = os.path.join(r7.app_slice_dir(), "%s%s" % (CG_PREFIX, stamp))
    os.makedirs(parent)
    with open(os.path.join(parent, "cgroup.subtree_control"), "w") as fh:
        fh.write("+memory +pids")
    workdir = os.path.join(os.path.expanduser("~"), "d8-probe-work-%s" % stamp)
    os.makedirs(workdir)

    log("calibration cgroup: %s sizes=%s rounds/size=%s"
        % (parent, sizes, args.rounds_per_size))
    rounds = []
    index = 0
    try:
        # Round-robin the sizes so ambient drift decorrelates from size.
        plan = [(size, rep) for rep in range(args.rounds_per_size)
                for size in sizes]
        for size, rep in plan:
            index += 1
            log("round %d/%d: probe=%dMiB (rep %d)"
                % (index, len(plan), size, rep + 1))
            leaf, rec = run_one_round(tools, parent, workdir,
                                      size * MIB, index)
            rec["round"] = index
            rec["rep"] = rep
            rounds.append(rec)
            log("  stop=%s probe_accept=%s first_real=%s accepted=%s"
                % (rec.get("stop"), rec.get("probe_accept_centi"),
                   rec.get("first_real_batch"), rec.get("accepted")))
            time.sleep(5)  # settle between rounds
    finally:
        # Any leftover leaf rmdir'd here (empty cgroups only).
        for name in os.listdir(parent):
            try:
                os.rmdir(os.path.join(parent, name))
            except OSError:
                pass
        try:
            os.rmdir(parent)
        except OSError as exc:
            log("WARN: parent cgroup %s not removed (non-empty?): %r"
                % (parent, exc))
        shutil.rmtree(workdir, ignore_errors=True)

    # ---- summary -----------------------------------------------------
    summary = {"schema": "r8.probe.calibration.v1",
               "batch_min_bytes": BATCH_MIN,
               "budget_bytes": BUDGET_BYTES,
               "guards": r7.GUARDS,
               "loadgen": {"anon_mib": LOADGEN_ANON_MIB,
                           "file_mib": LOADGEN_FILE_MIB},
               "rounds": rounds}
    by_size = {}
    for size in sizes:
        rs = [r for r in rounds if r.get("probe_bytes") == size * MIB]
        acc = [int(r["probe_accept_centi"]) for r in rs
               if r.get("probe_accept_centi") not in (None, "-1")
               and str(r.get("probe_accept_centi")).lstrip("-").isdigit()]
        by_size[str(size)] = {
            "rounds": len(rs),
            "probe_accept_centi": acc,
            "probe_writes": [r.get("probe_write") for r in rs],
            "first_real_batches": [r.get("first_real_batch") for r in rs],
            "stops": [r.get("stop") for r in rs],
            "accepted_bytes": [r.get("accepted") for r in rs],
            "target_deltas": [r.get("target_delta") for r in rs],
        }
    summary["by_size"] = by_size
    out_path = os.path.join(args.out, "probe-calibration.json")
    with open(out_path, "w") as fh:
        json.dump(summary, fh, indent=1)
    print(json.dumps(by_size, indent=1))
    log("written %s" % out_path)


if __name__ == "__main__":
    main()
