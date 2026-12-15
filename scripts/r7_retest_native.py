#!/usr/bin/env python3
"""R7 post-merge retest: the NATIVE dynamic batch entry, for real.

Agent C's experiment C drove a CLI *equivalent* of the planner (python
acceptance-rate loop over fixed-batch runner calls) because the native
dynamic entry (batch_start_bytes == 0) had not merged yet.  The planner and
the dynamic entry ARE merged now (PR #37), so this driver re-runs the same
ambient interleaved-pair design with the REAL shipped code path:

    d2_strategy_runner <scope> b <budget> 0 <batch-min> <max-batches> ...

i.e. strategy b with batch_start=0: the first batch is a probe (== batch
min), later batches follow the merged acceptance-rate table (>=80% -> 4x min,
40-80% -> 2x min, <40% -> min + stiffen).  Guards are the shipped values,
identical to experiment B/C (r7_experiment.GUARDS).

Nothing here changes scripts/r7_experiment.py: this driver imports it and
swaps only the C-arm runner function.  Control arm and pairing discipline
(order rotation, ramp stabilisation, settle windows, calibre fields) are the
experiment C code path, so the numbers stay comparable.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import r7_experiment as r7  # noqa: E402  (methodology owner + machinery)

MIB = r7.MIB

# The merged native dynamic entry as shipped (native/balance_reclaim.c):
# batch_start=0 selects the dynamic table; batch_min is the probe size and
# the floor; 4x min is the hard probe cap.  max_batches bounds the round.
NATIVE_DYN = {
    "batch_start_bytes": 0,      # THE merged semantic under retest
    "batch_min_bytes": 32 * MIB,
    "max_batches": 8,
}


def runner_argv_native_dyn(runner, scope_dir, budget_bytes):
    """Strategy b with batch_start=0 through the unchanged runner argv."""
    return [runner, scope_dir, "b", str(budget_bytes),
            str(NATIVE_DYN["batch_start_bytes"]),
            str(NATIVE_DYN["batch_min_bytes"]),
            str(NATIVE_DYN["max_batches"]),
            str(r7.GUARDS["psi_stop_centi"]),
            str(r7.GUARDS["psi_rise_centi"]),
            str(r7.GUARDS["refault_pages"]),
            str(r7.GUARDS["min_yield_centi"])]


def run_native_dyn_arm(runner, cg, budget_bytes):
    argv = runner_argv_native_dyn(runner, cg, budget_bytes)
    import subprocess
    proc = subprocess.run(argv, capture_output=True, text=True)
    rec = r7.d2il.parse_runner_output(proc.stdout)
    rec.update({"exit": proc.returncode, "argv": argv,
                "stderr_tail": proc.stderr[-500:],
                "native_dynamic": True,
                "retest_note": "merged batch_start=0 entry (PR #37)"})
    return rec


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", type=int, default=8)
    parser.add_argument("--out", required=True)
    parser.add_argument("--budget-mib", type=int, default=256)
    parser.add_argument("--arm-anon-mib", type=int, default=512)
    parser.add_argument("--arm-file-mib", type=int, default=512)
    parser.add_argument("--ramp-s", type=int, default=10)
    parser.add_argument("--settle-s", type=int, default=30)
    args = parser.parse_args()

    os.makedirs(args.out, exist_ok=True)
    tools = r7.d2il.build_tools(args.out)
    # Swap the C arm for the real native dynamic entry; keep control pairing.
    r7.run_c_arm = run_native_dyn_arm
    per_level = r7.run_experiment("c", tools, args, args.out)
    with open(os.path.join(args.out, "retest-summary.json"), "w") as fh:
        json.dump({"schema": "r7.retest.native.v1",
                   "native_dynamic": NATIVE_DYN,
                   "guards": r7.GUARDS,
                   "levels": per_level}, fh, indent=1)
    print(json.dumps(per_level, indent=1))


if __name__ == "__main__":
    main()
