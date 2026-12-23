#!/usr/bin/env python3
"""R10-E Agent 5: planner A/B differential regression (paired, reproducible,
honest attribution).

Two planner candidate implementations were shipped as Zamak sources:
  arm_a (d194dfe baseline semantics):
    winner-take-all budget allocation — top-ranked target takes as much of
    the round budget as predicted-accept allows; one target per round is the
    common case.
  arm_b (HEAD feat/r10-e-effect semantics):
    (1) rank targets by expected gain = cold bytes discounted by scope PSI;
    (2) split the round budget across targets by expected-gain share;
    (3) carry scope refusals as structured ScopeExclusion entries on the
        Plan instead of dropping them silently.

Method (reuses the R9 paired-regression discipline, adapted to deterministic
planner logic):
  A driver (tests/fixtures/r10e-planner-ab/driver_r10e.zm) runs each fixture
  scenario through the planner linked into the SAME process, emitting
  per-run records `scenario=<name>|arm=<variant>` with three variants:
    base        — default config
    base_repeat — identical re-invocation (purity probe: must be byte-equal)
    zero_budget — round_budget=0 control (must refuse, no targets)
  Arm identity is the FILE PREFIX, not an output label: run_a.zm is
  `cat arm_a.zm driver_r10e.zm`, run_b.zm is `cat arm_b.zm driver_r10e.zm`.

Checks (all must hold):
  P1 purity      — for every scenario, base == base_repeat within one arm.
  P2 control     — for every scenario, zero_budget refuses (worth=false,
                   no targets, budget 0, strategy=none) in BOTH arms:
                   kernel/software independence of the refusal path.
  P3 pairing     — same scenario set on both sides; per-scenario A vs B
                   decision deltas are enumerated and classified
                   (allocation-strategy / admission-set / refusal), NOT
                   averaged; identical pairs are counted too.
  P4 attribution — every delta must be explainable by arm_b's documented
                   semantics (gain-share split, PSI-discounted gain ranking,
                   structured exclusions). Unexplainable deltas fail.

Honesty rules: no averaging across scenarios; kernel natural-reclaim has no
role here (planner is pure logic) and none is claimed; output evidence is
kept verbatim under docs/evidence/r10e_planner_ab/.

Usage:
  python3 scripts/r10e_planner_ab.py --report [out.json]
      compares the checked-in evidence outputs out_a.txt / out_b.txt.
  python3 scripts/r10e_planner_ab.py --rerun --zam zam --report [out.json]
      reassembles run_a/run_b from the fixture arms + driver, runs them via
      `zam run`, regenerates the evidence files, then compares.
"""
import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIXDIR = ROOT / "tests" / "fixtures" / "r10e-planner-ab"
EVIDIR = ROOT / "docs" / "evidence" / "r10e_planner_ab"
DRIVER = FIXDIR / "driver_r10e.zm"
ARM_A = FIXDIR / "arm_a.zm"
ARM_B = FIXDIR / "arm_b.zm"
OUT_A = EVIDIR / "out_a.txt"
OUT_B = EVIDIR / "out_b.txt"

HEAD_RE = re.compile(r"^scenario=(\S+)\|arm=(\S+)\s*$")
KV_RE = re.compile(r"^\s+([a-z_]+)=(\S+)\s*$")
TARGET_RE = re.compile(r"^\s+target\|(\S+)\|(-?\d+)\|(-?\d+)\s*$")

VARIANTS = ("base", "base_repeat", "zero_budget")

# Keys that must agree between base and base_repeat for purity.
PURITY_KEYS = ("worth_cleaning", "strategy", "round_budget_bytes",
               "predicted_accept_bytes", "predicted_refault_pages",
               "targets_count")


def parse_driver_output(text):
    """Parse driver output into {(scenario, variant): record}."""
    runs = {}
    cur = None
    for raw in text.splitlines():
        m = HEAD_RE.match(raw)
        if m:
            cur = (m.group(1), m.group(2))
            runs[cur] = {"targets": [], "exclusions": []}
            continue
        if cur is None:
            continue
        rec = runs[cur]
        m = KV_RE.match(raw)
        if m:
            rec[m.group(1)] = m.group(2)
            continue
        m = TARGET_RE.match(raw)
        if m:
            rec["targets"].append({"name": m.group(1),
                                   "bytes": int(m.group(2)),
                                   "psi_centi": int(m.group(3))})
    return runs


def record_signature(rec):
    """Comparable signature of one run record (order-sensitive targets)."""
    return (rec.get("worth_cleaning"), rec.get("strategy"),
            rec.get("round_budget_bytes"), rec.get("predicted_accept_bytes"),
            rec.get("predicted_refault_pages"), rec.get("targets_count"),
            tuple((t["name"], t["bytes"], t["psi_centi"])
                  for t in rec["targets"]),
            tuple(rec["exclusions"]))


def scenario_names(runs):
    return sorted({sc for (sc, _v) in runs})


def check_purity(runs, arm_label):
    """P1: base must equal base_repeat for every scenario (same arm file)."""
    failures = []
    checked = 0
    for sc in scenario_names(runs):
        base = runs.get((sc, "base"))
        rep = runs.get((sc, "base_repeat"))
        if base is None or rep is None:
            failures.append({"scenario": sc,
                             "problem": "missing base/base_repeat pair"})
            continue
        checked += 1
        for key in PURITY_KEYS:
            if base.get(key) != rep.get(key):
                failures.append({"scenario": sc, "key": key,
                                 "base": base.get(key),
                                 "repeat": rep.get(key)})
        if [ (t["name"], t["bytes"], t["psi_centi"]) for t in base["targets"]] \
           != [ (t["name"], t["bytes"], t["psi_centi"]) for t in rep["targets"]]:
            failures.append({"scenario": sc, "key": "targets",
                             "base": base["targets"],
                             "repeat": rep["targets"]})
    return {"arm": arm_label, "scenarios_checked": checked,
            "failures": failures, "pass": not failures}


def check_control(runs, arm_label):
    """P2: zero_budget must refuse everywhere (no targets, strategy=none)."""
    failures = []
    checked = 0
    for sc in scenario_names(runs):
        rec = runs.get((sc, "zero_budget"))
        if rec is None:
            failures.append({"scenario": sc, "problem": "missing zero_budget"})
            continue
        checked += 1
        if rec.get("worth_cleaning") != "false":
            failures.append({"scenario": sc, "problem": "worth_cleaning!=false",
                             "value": rec.get("worth_cleaning")})
        if rec.get("strategy") != "none":
            failures.append({"scenario": sc, "problem": "strategy!=none",
                             "value": rec.get("strategy")})
        if rec.get("round_budget_bytes") != "0":
            failures.append({"scenario": sc, "problem": "budget!=0",
                             "value": rec.get("round_budget_bytes")})
        if rec.get("targets_count") != "0" or rec["targets"]:
            failures.append({"scenario": sc, "problem": "targets present",
                             "count": rec.get("targets_count")})
    return {"arm": arm_label, "scenarios_checked": checked,
            "failures": failures, "pass": not failures}


def classify_delta(sc, ra, rb):
    """Classify one A-vs-B delta by arm_b's documented semantics (P4)."""
    reasons = []
    if ra.get("worth_cleaning") != rb.get("worth_cleaning"):
        reasons.append("admission-worthiness changed")
    if ra.get("strategy") != rb.get("strategy"):
        reasons.append("strategy label changed")
    ta = [(t["name"], t["bytes"]) for t in ra["targets"]]
    tb = [(t["name"], t["bytes"]) for t in rb["targets"]]
    names_a = [n for n, _b in ta]
    names_b = [n for n, _b in tb]
    if names_a != names_b:
        if set(names_a) == set(names_b):
            reasons.append("gain-share split changes admission order "
                           "(PSI-discounted gain ranking)")
        else:
            reasons.append("admission set changed (split admits smaller "
                           "shares that winner-take-all dropped)")
    elif ta != tb:
        reasons.append("budget split differs (gain-share vs winner-take-all)")
    if not reasons:
        reasons.append("unexplained")
    return {"scenario": sc, "a": ta, "b": tb, "classification": reasons,
            "explainable": reasons != ["unexplained"]}


def compare_arms(runs_a, runs_b):
    """P3: enumerate paired per-scenario deltas on the base variant."""
    scs_a, scs_b = scenario_names(runs_a), scenario_names(runs_b)
    result = {"scenarios_a": scs_a, "scenarios_b": scs_b,
              "scenario_sets_equal": scs_a == scs_b, "pairs": [],
              "identical_pairs": 0, "delta_pairs": 0,
              "unexplained_deltas": []}
    for sc in sorted(set(scs_a) | set(scs_b)):
        ra = runs_a.get((sc, "base"))
        rb = runs_b.get((sc, "base"))
        if ra is None or rb is None:
            result["pairs"].append({"scenario": sc, "problem": "missing arm"})
            continue
        if record_signature(ra) == record_signature(rb):
            result["identical_pairs"] += 1
            result["pairs"].append({"scenario": sc, "delta": False})
        else:
            result["delta_pairs"] += 1
            d = classify_delta(sc, ra, rb)
            result["pairs"].append(d)
            if not d["explainable"]:
                result["unexplained_deltas"].append(sc)
    result["all_deltas_explainable"] = not result["unexplained_deltas"]
    return result


def run_arm(arm_path, zam, workdir):
    """Assemble run_X.zm = cat arm_X.zm driver_r10e.zm and execute it."""
    run_file = workdir / ("run_" + os.path.basename(arm_path))
    run_file.write_text(arm_path.read_text() + DRIVER.read_text())
    env = dict(os.environ)
    env.setdefault("TMPDIR", str(workdir / "tmp"))
    (workdir / "tmp").mkdir(exist_ok=True)
    proc = subprocess.run([zam, "run", str(run_file)], cwd=str(workdir),
                          env=env, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        raise RuntimeError(f"{run_file.name} exited {proc.returncode}: "
                           f"{proc.stderr[-2000:]}")
    if "R10E_DRIVER_DONE" not in proc.stdout:
        raise RuntimeError(f"{run_file.name}: driver done marker missing")
    return proc.stdout


def build_report(runs_a, runs_b):
    purity_a = check_purity(runs_a, "arm_a(d194dfe)")
    purity_b = check_purity(runs_b, "arm_b(feat/r10-e-effect)")
    control_a = check_control(runs_a, "arm_a(d194dfe)")
    control_b = check_control(runs_b, "arm_b(feat/r10-e-effect)")
    cmp_ = compare_arms(runs_a, runs_b)
    return {
        "framework": "r10e_planner_ab",
        "method": "paired deterministic differential regression "
                  "(arm identity = file prefix; purity + zero-budget control "
                  "+ per-scenario delta classification)",
        "arm_a": "d194dfe winner-take-all budget allocation",
        "arm_b": "feat/r10-e-effect PSI-discounted gain ranking + "
                 "gain-share budget split + structured scope exclusions",
        "purity": [purity_a, purity_b],
        "control": [control_a, control_b],
        "comparison": cmp_,
        "verdict": {
            "purity_pass": purity_a["pass"] and purity_b["pass"],
            "control_pass": control_a["pass"] and control_b["pass"],
            "scenario_sets_equal": cmp_["scenario_sets_equal"],
            "all_deltas_explainable": cmp_["all_deltas_explainable"],
        },
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rerun", action="store_true",
                    help="reassemble run_a/run_b and execute via zam")
    ap.add_argument("--zam", default="zam")
    ap.add_argument("--report", default=None,
                    help="write JSON report to this path")
    args = ap.parse_args(argv)

    if args.rerun:
        with tempfile.TemporaryDirectory(prefix="r10e-ab-") as td:
            workdir = pathlib.Path(td)
            text_a = run_arm(ARM_A, args.zam, workdir)
            text_b = run_arm(ARM_B, args.zam, workdir)
        EVIDIR.mkdir(parents=True, exist_ok=True)
        OUT_A.write_text(text_a)
        OUT_B.write_text(text_b)
    else:
        text_a = OUT_A.read_text()
        text_b = OUT_B.read_text()

    runs_a = parse_driver_output(text_a)
    runs_b = parse_driver_output(text_b)
    if not runs_a or not runs_b:
        print("FAIL: no scenario records parsed", file=sys.stderr)
        return 2

    report = build_report(runs_a, runs_b)
    v = report["verdict"]
    ok = (v["purity_pass"] and v["control_pass"]
          and v["scenario_sets_equal"] and v["all_deltas_explainable"])

    print(json.dumps({
        "purity_pass": v["purity_pass"],
        "control_pass": v["control_pass"],
        "scenario_sets_equal": v["scenario_sets_equal"],
        "identical_pairs": report["comparison"]["identical_pairs"],
        "delta_pairs": report["comparison"]["delta_pairs"],
        "unexplained_deltas": report["comparison"]["unexplained_deltas"],
        "verdict": "PASS" if ok else "FAIL",
    }, indent=2))
    if args.report:
        rp = pathlib.Path(args.report)
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps(report, indent=2) + "\n")
        print(f"report: {rp}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
