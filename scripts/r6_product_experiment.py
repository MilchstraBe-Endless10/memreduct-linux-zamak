#!/usr/bin/env python3
"""R8-R6 Agent C: interleaved paired experiment — control (no reclaim) vs M1
(real workingset PAGEOUT via the installed helper), same workload, same
sampling schedule (0 / 30 / 60 / 300 s), same fixture.

Measures per arm: MemAvailable, fixture RSS/PSS/SwapPss, major faults,
PSI some avg300, and an app-switch-latency proxy (wall time for the fixture
to re-touch a slice of its coldest pages — the cost a user feels when
switching back to a cleaned app).

Reports ALL pairs (no cherry-picking), mean deltas and a bootstrap CI of the
control-vs-M1 difference.

Without --i-have-owner-approval the script prints the design (and, with
--dry-run, the deterministic schedule it WOULD use) and exits 2 — a real
PAGEOUT needs the Owner's separate approval.
"""
import argparse
import json
import pathlib
import random
import statistics
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from r6_pageout_experiment import (  # noqa: E402
    FixtureHandle, fixture_alive_and_intact, psi_some_avg300,
    smaps_rollup, zram_mm_stat,
)

SAMPLE_SCHEDULE = (0, 30, 60, 300)
DEFAULT_PAIRS = 3
DESIGN = """
R8-R6 Agent C design (interleaved paired, Owner approval required)
==================================================================
Arms      : control (workload + idle wait, NO reclaim) vs M1 (workload +
            one real PAGEOUT through the installed helper at t=+30s).
Workload  : the Agent B fixture — throwaway process, ~1.5 GiB anonymous
            memory, checksum pattern, mostly cold pages.
Schedule  : t=0 baseline sample; t=30 reclaim (M1 arm only) / idle (control);
            samples at 0/30/60/300 s after start in BOTH arms.
Pa        ir order: interleaved (C,M,M,C,... alternating, seeded shuffle);
            DEFAULT_PAIRS=3 pairs; every pair reported.
Switch    : at each sample the fixture re-touches a fixed slice of cold
            pages; wall time of that touch = switch-latency proxy; major
            faults read from /proc/<pid>/stat before/after each touch.
Stats     : per-pair M1-minus-control deltas; mean delta; bootstrap CI
            (1000 resamples of pairs, percentile 2.5/97.5).
Integrity : checksum + liveness asserted after every arm; any drift = FAILED.
"""


def major_faults(pid):
    stat = pathlib.Path(f"/proc/{pid}/stat").read_text()
    parts = stat.rsplit(") ", 1)[1].split()
    return int(parts[9])  # majflt (field 10 of stat, 0-based aftercomm)


def swap_io_totals():
    """Machine-wide cumulative (pswpin, pswpout) pages from /proc/vmstat —
    delta between samples = swap I/O caused in that window."""
    pin = pout = 0
    for line in pathlib.Path("/proc/vmstat").read_text().splitlines():
        if line.startswith("pswpin "):
            pin = int(line.split()[1])
        elif line.startswith("pswpout "):
            pout = int(line.split()[1])
    return (pin, pout)


def mem_available_kib():
    for line in pathlib.Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1])
    return 0


class FixtureProxy:
    """FixtureHandle + a switch-latency probe the child executes on demand.

    The child prints READY, then waits for lines "TOUCH <pages>" on stdin,
    touches that many cold pages across its blocks, prints the elapsed
    nanoseconds and its majflt delta, then resumes waiting.
    """

    CHILD_SOURCE = r'''
import hashlib, sys, time
mib = int(sys.argv[1])
blocks = []
pattern = (b"R6PAGEOUT" * (1024 * 1024 // 10))[:1024 * 1024]
for _ in range(mib):
    blocks.append(bytearray(pattern))
h = hashlib.sha256()
for b in blocks:
    h.update(b)
print(h.hexdigest(), flush=True)
print("READY", flush=True)
while True:
    line = sys.stdin.readline()
    if not line:
        break
    parts = line.split()
    if parts[0] != "TOUCH":
        continue
    count = min(int(parts[1]), len(blocks) * len(blocks[0]))
    per = max(1, count // len(blocks))
    t0 = time.perf_counter_ns()
    for b in blocks:
        for i in range(0, per * 4096, 4096):
            b[i] = b[i]  # touch
    dt = time.perf_counter_ns() - t0
    print(f"TOUCHED {dt}", flush=True)
'''

    def __init__(self, mib=1536):
        self.handle = FixtureHandle.__new__(FixtureHandle)
        self.handle.mib = mib
        self.handle.unit = "app-r6-product-" + str(int(time.time()))
        self.handle.proc = None
        self.handle.checksum = None
        self.source = self.CHILD_SOURCE

    def start(self):
        import os
        cmd = ["systemd-run", "--user", "--scope", "-u", self.handle.unit,
               "--", sys.executable, "-c", self.source, str(self.handle.mib)]
        self.handle.proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True)
        line = self.handle.proc.stdout.readline().strip()
        self.handle.checksum = line
        ready = self.handle.proc.stdout.readline().strip()
        self.child_pid = self.handle.find_child_pid()
        return self.child_pid if ready == "READY" else None

    def stop(self):
        self.handle.stop()

    def get_checksum(self):
        return self.handle.checksum

    def touch_probe(self, pages=2048):
        maj_before = major_faults(self.child_pid)
        self.handle.proc.stdin.write(f"TOUCH {pages}\n")
        self.handle.proc.stdin.flush()
        line = self.handle.proc.stdout.readline()
        dt_ns = int(line.split()[1])
        maj_after = major_faults(self.child_pid)
        return dt_ns, maj_after - maj_before


def sample_once(proxy, fixture_pid, label):
    sample = {
        "label": label,
        "t": time.time(),
        "mem_available_kib": mem_available_kib(),
        "psi_some_avg300_centi": psi_some_avg300(),
        "zram_mem_used": (zram_mm_stat() or [None, None])[1],
        "swap_io_totals": swap_io_totals(),
    }
    r = smaps_rollup(fixture_pid)
    sample.update({"rss_kib": r["Rss"], "pss_kib": r["Pss"],
                   "swappss_kib": r["SwapPss"]})
    dt_ns, faults = proxy.touch_probe()
    sample.update({"switch_latency_ns": dt_ns, "switch_major_faults": faults})
    return sample


def settle_wait(deadline_seconds=600):
    """Symmetric pre-action settle for BOTH arms: wait until the helper's
    own PSI gate would allow a request (some avg300 <= 1000 centi). The
    fixture fill itself causes swap activity; without this wait the M1 arm
    would be refused for a reason unrelated to the treatment."""
    deadline = time.time() + deadline_seconds
    while time.time() < deadline:
        psi = psi_some_avg300()
        if psi is not None and psi <= 1000:
            return psi
        time.sleep(20)
    return None


def run_arm(arm, mib):
    """One arm of one pair. Returns (samples, reclaim_info, integrity_ok)."""
    proxy = FixtureProxy(mib=mib)
    pid = proxy.start()
    if not pid:
        return None, None, "fixture failed to start"
    time.sleep(2)
    settled = settle_wait()
    if settled is None:
        proxy.stop()
        return None, None, "PSI never settled below the helper gate"
    reclaim = {"arm": arm, "settled_psi_centi": settled}
    samples = [sample_once(proxy, pid, f"{arm}-t0")]
    time.sleep(30)
    if arm == "m1":
        import ctypes, os, hashlib
        from r6_pageout_experiment import (MrWorkingsetRequest,
                                           MrWorkingsetReply, HELPER,
                                           RESERVE_FLOOR, target_digests,
                                           start_time_ticks)
        req = MrWorkingsetRequest()
        req.protocol = 1
        req.action = 1
        req.pid = pid
        req.start_time = start_time_ticks(pid)
        req.caller_uid = os.geteuid()
        req.exe_digest_valid = 1
        exe = os.path.realpath(f"/proc/{pid}/exe")
        for i, b in enumerate(hashlib.sha256(exe.encode()).digest()):
            req.exe_digest[i] = b
        sh, rd = target_digests(pid)
        req.scope_hash, req.region_digest = sh, rd
        req.max_bytes = 8 * 64 * 1024 * 1024
        req.reserve_bytes = RESERVE_FLOOR
        req.max_batches = 8
        run = subprocess.run(["pkexec", HELPER, "--request"],
                             input=bytes(req), capture_output=True, timeout=600)
        reply = MrWorkingsetReply.from_buffer_copy(
            run.stdout[:ctypes.sizeof(MrWorkingsetReply)])
        reclaim.update({
            "status": reply.status, "error_code": reply.error_code,
            "requested_bytes": reply.requested_bytes,
            "advised_bytes": reply.advised_bytes,
            "accepted_bytes": reply.accepted_bytes,
            "batches_attempted": reply.batches_attempted,
            "batches_accepted": reply.batches_accepted,
            "batches_rejected": reply.batches_rejected,
            "pressure_reason": reply.pressure_reason,
            "mem_available_before_kib": reply.mem_available_before_kib,
            "mem_available_after_kib": reply.mem_available_after_kib,
        })
    samples.append(sample_once(proxy, pid, f"{arm}-immediate"))
    time.sleep(30)
    samples.append(sample_once(proxy, pid, f"{arm}-t30"))
    time.sleep(30)
    samples.append(sample_once(proxy, pid, f"{arm}-t60"))
    time.sleep(240)
    samples.append(sample_once(proxy, pid, f"{arm}-t300"))
    alive, integrity = fixture_alive_and_intact(proxy.handle, proxy.handle.checksum)
    proxy.stop()
    return samples, reclaim, (alive and integrity == "intact")


def bootstrap_ci(deltas, iters=1000, seed=7):
    if not deltas:
        return None
    rng = random.Random(seed)
    means = []
    for _ in range(iters):
        means.append(statistics.mean(rng.choice(deltas) for _ in deltas))
    means.sort()
    return (means[int(0.025 * len(means))], means[int(0.975 * len(means))])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pairs", type=int, default=DEFAULT_PAIRS)
    ap.add_argument("--mib", type=int, default=1536)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--i-have-owner-approval", action="store_true")
    ap.add_argument("--out", default=None, help="write JSON results here")
    args = ap.parse_args()

    if args.dry_run:
        order = ["control", "m1"] * args.pairs
        print("dry-run: deterministic pair order =", order)
        print("dry-run: schedule per arm = 0/30/60/300 s; M1 reclaim at +30 s")
        print("dry-run: no fixture, no pkexec, no PAGEOUT executed")
        return 0
    if not args.i_have_owner_approval:
        print(DESIGN)
        print("A real PAGEOUT needs the Owner's separate approval; "
              "re-run with --i-have-owner-approval.")
        return 2

    order = ["control", "m1"] * args.pairs
    random.Random(42).shuffle(order)  # seeded, reported, reproducible
    results = {"order": order, "pairs": []}
    for arm in order:
        samples, reclaim, ok = run_arm(arm, args.mib)
        if samples is None:
            print(f"FAIL: {arm} arm could not start: {ok}")
            return 1
        if not ok:
            print("FAILED: integrity/liveness drift detected — stop, no retry.")
            return 1
        results["pairs"].append({"arm": arm, "reclaim": reclaim,
                                 "samples": samples})
        print(f"arm {arm} done: "
              f"rss_t0={samples[0]['rss_kib']} rss_t300={samples[-1]['rss_kib']}")

    # The arms run in a SHUFFLED order (results["order"]), so pairs are NOT
    # adjacent in results["pairs"]: pair the k-th control with the k-th m1 in
    # execution order. (R8-R7 bug: the first version took pairs[2i] /
    # pairs[2i+1] positionally, which mis-paired every shuffled run.)
    controls = [p for p in results["pairs"] if p["arm"] == "control"]
    m1s = [p for p in results["pairs"] if p["arm"] == "m1"]
    paired = min(len(controls), len(m1s))
    results["pairing"] = {"controls": len(controls), "m1s": len(m1s),
                          "paired": paired}
    results["deltas_by_timepoint"] = {}
    for tp in (1, 2, 3, 4):  # immediate, t30, t60, t300
        key_deltas = {}
        for key in ("rss_kib", "mem_available_kib", "switch_latency_ns",
                    "switch_major_faults", "psi_some_avg300_centi",
                    "swappss_kib"):
            pair_deltas = []
            for i in range(paired):
                control = controls[i]["samples"]
                m1 = m1s[i]["samples"]
                pair_deltas.append(m1[tp][key] - control[tp][key])
            key_deltas[key] = {"per_pair": pair_deltas,
                               "mean": statistics.mean(pair_deltas) if pair_deltas else None,
                               "ci95": bootstrap_ci(pair_deltas)}
        results["deltas_by_timepoint"][controls[0]["samples"][tp]["label"].split("-", 1)[1]] = key_deltas

    out = json.dumps(results, indent=1)
    print(out)
    if args.out:
        pathlib.Path(args.out).write_text(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
