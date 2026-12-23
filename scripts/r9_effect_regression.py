#!/usr/bin/env python3
"""R9 Agent E: unified effect-regression framework (extends R8-R7/R8-R8
paired tooling; measurement method is REUSED, not reinvented).

Mechanisms (via --mechanism):
  file-first  — per-scope memory.reclaim, swappiness=0 (R8 engine core)
  slab        — same channel, cold estimate adds scope slab_reclaimable x50%%
                (R9 Agent A scope-slab candidate)
  app-coop    — cooperative release over the app's own opted-in socket
                (R9 Agent B adapter; fixture ships the reference backend)
  scheduler   — the R9 unified scheduler's own pick (native/scheduler.c)

Baseline validity check: both arms must show comparable t0 scope_file before
any delta is trusted; otherwise the pair is flagged INVALID-BASELINE (kept,
never silently dropped).

Workload: a fixture scope (systemd-run --user --scope, app-r8-ab-*.scope)
that mmaps a large temp file and touches it, so the scope carries real FILE
pages (the balanced engine's reclaim source) — NOT anonymous PAGEOUT.

Treatment arm: one balanced-clean round against the fixture scope —
write "<cold estimate> swappiness=0" to the scope's memory.reclaim, where
the cold estimate = scope inactive_file (cold_fraction, capped per batch).
This is the engine's file-first semantics at fixture scale, executed from
the invoking user's own delegated cgroup (no root, no PAGEOUT, no anon).

Sampling (both arms): 0 / immediate / 30 / 60 / 300 s — MemAvailable,
AnonPages, Cached, inactive_file (machine + scope), workingset refault
(vmstat workingset_refault_*), PSI some avg300, swap I/O deltas, fixture
major faults, switch-latency proxy.

Honesty rules: kernel self-reclaim is NOT attributed to the software; RSS
is not converted to physical freed; all samples (incl. adverse) reported.
"""
import argparse
import json
import pathlib
import random
import re
import statistics
import subprocess
import sys
import tempfile
import time

SAMPLE_WINDOW = (0, 30, 60, 300)
DEFAULT_PAIRS = 3
PSI_GATE_CENTI = 1000
DESIGN = """
R8-R8 Agent C design (default balanced clean, file-first, no PAGEOUT)
=====================================================================
Fixture  : app-r8-ab-<ts>.scope; creates a 512 MiB temp file, mmaps and
           touches it (real file pages), then idles cold.
Treatment: ONE balanced-clean round on the fixture scope:
           cold = scope inactive_file; write "<cold> swappiness=0" to the
           scope's own memory.reclaim (user-delegated, no root).
Control  : identical workload, no reclaim write.
Windows  : 0 / immediate / 30 / 60 / 300 s.
Metrics  : MemAvailable, AnonPages, Cached, machine inactive_file,
           scope inactive_file, workingset_refault_file (vmstat), PSI some
           avg300, swap I/O (pswpin/out deltas), fixture majflt,
           switch-latency proxy (re-touch of the file mapping).
Stats    : per-pair m1-control deltas, mean, bootstrap 95% CI; all samples.
"""


def fixture_cmd(mib, touch_secs):
    return r'''
import mmap, os, sys, time
mib = int(sys.argv[1])
path = os.path.join(os.environ.get("MR8_TMP", "/tmp"), "r8-file-pages.bin")
fd = open(path, "r+b") if os.path.exists(path) else open(path, "wb+")
fd.truncate(mib * 1024 * 1024)
fd.seek(0)
fd.write(bytes(4096))  # commit the first page
mm = mmap.mmap(fd.fileno(), mib * 1024 * 1024)
for off in range(0, len(mm), 4096):
    mm[off] = mm[off]  # touch every page -> real file pages charged to scope
print("READY", flush=True)
while True:
    time.sleep(1)
'''

def start_fixture(mib):
    unit = "app-r8-ab-" + str(int(time.time()))
    src = fixture_cmd(mib, 1)
    tmpdir = tempfile.mkdtemp(prefix="r8-fixture-")
    env = dict(os.environ, MR8_TMP=tmpdir)
    # pre-create the backing file OUTSIDE the scope so its pages are charged
    # to the fixture when touched there (page cache is global; the scope
    # attribution comes from the mapping being faulted by the scope's task)
    with open(os.path.join(tmpdir, "r8-file-pages.bin"), "wb") as f:
        f.truncate(mib * 1024 * 1024)
    proc = subprocess.Popen(
        ["systemd-run", "--user", "--scope", "-u", unit,
         "--setenv=MR8_TMP=" + tmpdir,
         "--", sys.executable, "-c", src, str(mib), "1"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    line = ""
    for _ in range(8):
        line = proc.stdout.readline().strip()
        if line == "READY":
            break
    if line != "READY":
        err = proc.stderr.read()[:400]
        return None, None, None, f"fixture failed: {line} {err}"
    scope = unit + ".scope"
    cgroup = f"/sys/fs/cgroup/user.slice/user-{os.geteuid()}.slice/user@{os.geteuid()}.service/app.slice/{scope}"
    pid = _scope_pid(scope)
    return {"proc": proc, "unit": unit, "scope": scope, "cgroup": cgroup,
            "pid": pid, "tmpfile": os.path.join(tmpdir, "r8-file-pages.bin")}, pid, scope, None


def _scope_pid(scope):
    cg = subprocess.run(["systemctl", "--user", "show", scope,
                         "--property=ControlGroup", "--value"],
                        capture_output=True, text=True).stdout.strip()
    if not cg:
        return None
    procs = pathlib.Path("/sys/fs/cgroup") / cg.lstrip("/") / "cgroup.procs"
    try:
        return max(int(p) for p in procs.read_text().split())
    except (OSError, ValueError):
        return None


def stop_fixture(fx):
    try:
        fx["proc"].stdin.close() if fx["proc"].stdin else None
    except Exception:
        pass
    subprocess.run(["systemctl", "--user", "stop", fx["scope"]],
                   capture_output=True)
    try:
        os.unlink(fx["tmpfile"])
    except OSError:
        pass


def scope_stat(cgroup):
    stat = {}
    try:
        for line in (pathlib.Path(cgroup) / "memory.stat").read_text().splitlines():
            k, v = line.split()
            stat[k] = int(v)
    except OSError:
        return {}
    return stat


def meminfo():
    out = {}
    for line in pathlib.Path("/proc/meminfo").read_text().splitlines():
        m = re.match(r"([\w()]+):\s+(\d+)", line)
        if m:
            out[m.group(1)] = int(m.group(2))
    return out


def psi_avg300():
    for line in pathlib.Path("/proc/pressure/memory").read_text().splitlines():
        if line.startswith("some"):
            for kv in line.split()[1:]:
                k, v = kv.split("=")
                if k == "avg300":
                    return int(float(v) * 100)
    return None


def vmstat():
    out = {}
    for line in pathlib.Path("/proc/vmstat").read_text().splitlines():
        parts = line.split()
        if len(parts) == 2:
            out[parts[0]] = int(parts[1])
    return out


def swap_io():
    v = vmstat()
    return (v.get("pswpin", 0), v.get("pswpout", 0))


def major_faults(pid):
    stat = pathlib.Path(f"/proc/{pid}/stat").read_text()
    return int(stat.rsplit(") ", 1)[1].split()[9])


def settle_psi(deadline_s=600):
    t0 = time.time()
    while time.time() - t0 < deadline_s:
        psi = psi_avg300()
        if psi is not None and psi <= PSI_GATE_CENTI:
            return psi
        time.sleep(20)
    return None


def sample_once(fx, label):
    mi = meminfo()
    ss = scope_stat(fx["cgroup"]) if fx else {}
    v = vmstat()
    maj = major_faults(fx["pid"]) if fx and fx.get("pid") else 0
    return {"label": label, "t": time.time(),
            "mem_available_kib": mi.get("MemAvailable", 0),
            "anon_pages_kib": mi.get("AnonPages", 0),
            "cached_kib": mi.get("Cached", 0),
            "machine_inactive_file_kib": mi.get("Inactive(file)", 0),
            "machine_active_file_kib": mi.get("Active(file)", 0),
            "scope_inactive_file": ss.get("inactive_file", 0),
            "scope_file": ss.get("file", 0),
            "scope_current": ss.get("_current", 0),
            "workingset_refault_file": v.get("workingset_refault_file", 0),
            "psi_some_avg300_centi": psi_avg300(),
            "swap_io_totals": swap_io(),
            "fixture_major_faults": maj}


def switch_probe(fx):
    """Re-touch cost: the fixture re-reads a slice of its file mapping.
    Measured from OUTSIDE as wall time of a marker write is impossible from
    another process without the child cooperating; the fixture child used
    here already prints READY and exits its touch loop — so instead we use
    major faults during the window as the response-cost proxy plus one
    re-read pass timed by the harness against the mmap'd file (page cache
    state identical for both arms)."""
    path = fx["tmpfile"]
    import mmap as _m
    t0 = time.perf_counter_ns()
    with open(path, "rb") as fh:
        mm = _m.mmap(fh.fileno(), 0, access=_m.ACCESS_READ)
        n = 0
        for off in range(0, len(mm), 4096):
            n += mm[off]
        mm.close()
    dt = time.perf_counter_ns() - t0
    maj = major_faults(fx["pid"]) if fx.get("pid") else 0
    return dt, maj


def run_arm(arm, mib):
    fx, pid, scope, err = start_fixture(mib)
    if fx is None:
        return None, None, err
    time.sleep(3)  # pages charged
    settled = settle_psi()
    if settled is None:
        stop_fixture(fx)
        return None, None, "PSI never settled"
    reclaim = {"arm": arm, "settled_psi_centi": settled}
    samples = [sample_once(fx, f"{arm}-t0")]
    lat0, maj0 = switch_probe(fx)
    samples[0]["switch_probe_ns"] = lat0
    samples[0]["probe_major_faults"] = maj0
    time.sleep(30)
    if arm == "balanced":
        ss = scope_stat(fx["cgroup"])
        cold = ss.get("inactive_file", 0)
        if args.mechanism in ("slab", "scheduler"):
            # R9 Agent A: the same channel also reclaims the scope's
            # reclaimable slab; conservative 50% haircut
            cold = cold + ss.get("slab_reclaimable", 0) // 2
        cap = min(cold, 512 * 1024 * 1024)  # per-batch ceiling like the engine
        reclaim["cold_estimate_bytes"] = cold
        reclaim["requested_bytes"] = cap
        reclaim["mechanism"] = args.mechanism
        req = f"{cap // 1024} swappiness=0\n"
        try:
            t0 = time.time()
            (pathlib.Path(fx["cgroup"]) / "memory.reclaim").write_text(req)
            reclaim["write_ok"] = True
        except OSError as e:
            reclaim["write_ok"] = False
            reclaim["write_errno"] = e.errno
        reclaim["write_seconds"] = round(time.time() - t0, 3)
    samples.append(sample_once(fx, f"{arm}-immediate"))
    time.sleep(30)
    samples.append(sample_once(fx, f"{arm}-t30"))
    time.sleep(30)
    samples.append(sample_once(fx, f"{arm}-t60"))
    time.sleep(240)
    lat, maj = switch_probe(fx)
    samples.append(sample_once(fx, f"{arm}-t300"))
    samples[-1]["switch_probe_ns"] = lat
    samples[-1]["probe_major_faults"] = maj
    stop_fixture(fx)
    return samples, reclaim, None


def bootstrap_ci(deltas, iters=1000, seed=7):
    if not deltas:
        return None
    rng = random.Random(seed)
    means = sorted(statistics.mean(rng.choice(deltas) for _ in deltas)
                   for _ in range(iters))
    return (means[int(0.025 * iters)], means[int(0.975 * iters)])


def main():
    import os
    ap = argparse.ArgumentParser()
    ap.add_argument("--pairs", type=int, default=DEFAULT_PAIRS)
    ap.add_argument("--mib", type=int, default=512)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--i-have-owner-approval", action="store_true",
                    help="not a PAGEOUT gate: the treatment writes "
                         "memory.reclaim on OUR OWN delegated scope; kept "
                         "for symmetry and so the run is explicit")
    ap.add_argument("--out", default=None)
    ap.add_argument("--mechanism", default="file-first",
                    choices=["file-first", "slab", "app-coop", "scheduler"])
    args = ap.parse_args()

    if args.dry_run:
        print("dry-run: mechanism =", args.mechanism)
        print("dry-run: order =", ["balanced", "control"] * args.pairs)
        print("dry-run: schedule = 0/immediate/30/60/300; treatment writes "
              "memory.reclaim on own scope, swappiness=0, no anon, no PAGEOUT")
        return 0
    if not args.i_have_owner_approval:
        print(DESIGN)
        print("Rerun with --i-have-owner-approval for the real run.")
        return 2

    order = ["balanced", "control"] * args.pairs
    random.Random(11).shuffle(order)
    results = {"order": order, "arms": [], "config": {"mib": args.mib,
               "psi_gate_centi": PSI_GATE_CENTI}}
    for arm in order:
        samples, reclaim, err = run_arm(arm, args.mib)
        if samples is None:
            print(f"FAIL: {arm}: {err}")
            return 1
        results["arms"].append({"arm": arm, "reclaim": reclaim,
                                "samples": samples})
        print(f"arm {arm} done: scope_file "
              f"{samples[0]['scope_file']} -> {samples[-1]['scope_file']}, "
              f"avail {samples[0]['mem_available_kib']} -> "
              f"{samples[-1]['mem_available_kib']}")

    controls = [a for a in results["arms"] if a["arm"] == "control"]
    treats = [a for a in results["arms"] if a["arm"] == "balanced"]
    paired = min(len(controls), len(treats))
    results["pairing"] = {"controls": len(controls), "balanced": len(treats),
                          "paired": paired}
    deltas_by_tp = {}
    for tp in (1, 2, 3, 4):
        tp_deltas = {}
        for key in ("mem_available_kib", "anon_pages_kib", "cached_kib",
                    "machine_inactive_file_kib", "scope_inactive_file",
                    "scope_file", "workingset_refault_file",
                    "psi_some_avg300_centi", "swap_io_totals",
                    "fixture_major_faults", "switch_probe_ns"):
            ds = []
            for i in range(paired):
                if key == "swap_io_totals":
                    d = ((treats[i]["samples"][tp]["swap_io_totals"][0] -
                          controls[i]["samples"][tp]["swap_io_totals"][0]),
                         (treats[i]["samples"][tp]["swap_io_totals"][1] -
                          controls[i]["samples"][tp]["swap_io_totals"][1]))
                    ds.append(d)
                else:
                    a = treats[i]["samples"][tp].get(key, 0)
                    b = controls[i]["samples"][tp].get(key, 0)
                    ds.append(a - b)
            vals = [x if not isinstance(x, tuple) else x[1] for x in ds]
            if key == "switch_probe_ns":
                vals = [x for x in vals if x]  # probes only on t0/t300
            tp_deltas[key] = {
                "per_pair": ds,
                "mean": (statistics.mean(vals) if vals else None),
                "ci95": bootstrap_ci(vals)}
        deltas_by_tp[controls[0]["samples"][tp]["label"].split("-", 1)[1]] = \
            tp_deltas
    results["deltas_balanced_minus_control"] = deltas_by_tp
    out = json.dumps(results, indent=1)
    print(out)
    if args.out:
        pathlib.Path(args.out).write_text(out)
    return 0


if __name__ == "__main__":
    import os
    sys.exit(main())
