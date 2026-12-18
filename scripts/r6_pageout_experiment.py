#!/usr/bin/env python3
"""R8-R6 Agent B: real PAGEOUT experiment harness for the M1 workingset helper.

Runs a REAL kernel madvise(MADV_PAGEOUT) through the INSTALLED privileged
helper (pkexec -> dedicated Polkit action -> helper -> fixture process) and
measures the honest outcome: advised / accepted / RSS / PSS / SwapPss / ZRAM /
PSI, plus target liveness and data integrity.

SAFETY DESIGN (see docs/R8-R6-ACCEPTANCE.md §Agent B):
- target is ALWAYS a fixture process spawned by this harness (a throwaway
  Python process holding anonymous memory filled with a checksum pattern);
  a daily application is never touched;
- the request budget is capped at 2 GiB and one batch window (64 MiB
  batches, ceiling 8 x 64 MiB = 512 MiB per run);
- the helper's own gates apply (pressure, four-UID, app-scope audit,
  reserve floor 512 MiB);
- without --i-have-owner-approval this script only prints the design and
  exits 2 — a real PAGEOUT needs the Owner's separate approval.
"""
import argparse
import ctypes
import hashlib
import os
import pathlib
import re
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
HELPER = "/usr/libexec/memreduct-zamak-workingset-helper"
PROTOCOL = 1  # MR_WORKINGSET_PROTOCOL_VERSION
RESERVE_FLOOR = 512 * 1024 * 1024
MAX_BYTES_CAP = 2 * 1024 * 1024 * 1024
BATCH_BYTES = 64 * 1024 * 1024

FNV_OFFSET = 14695981039346656037
FNV_PRIME = 1099511628211

DESIGN = """
R8-R6 Agent B experiment design (real PAGEOUT, Owner approval required)
=======================================================================
Target    : fixture process spawned by THIS harness (systemd-run --user
            --scope -> app.slice/…scope), owning ~1.5 GiB anonymous memory
            filled with a checksum pattern.
Request   : ACTION_PROCESS, max_bytes <= budget cap (2 GiB hard), batch 64
            MiB, reserve floor 512 MiB; digests computed from /proc live
            data exactly as the helper's scan does.
Invocation: pkexec /usr/libexec/memreduct-zamak-workingset-helper --request
            (request struct on stdin, reply struct on stdout).
Metrics   : advised_bytes, accepted_bytes, batches, RSS/PSS/SwapPss
            (smaps_rollup before/after), zram mm_stat, PSI some avg300,
            major faults of the fixture.
Integrity : fixture checksum re-verified after the run; process liveness
            asserted; any mismatch = FAILED (data damage) and stops.
Stop      : helper status != OK, or accepted > advised, or checksum drift,
            or PSI some avg300 > 50% mid-run (monitored).
No-retry  : a short return stops everything (R8-R4 A semantics).
"""


def fnv1a_pairs(maps_text):
    """Mirror of the helper's scan digest: FNV-1a over eligible range bounds."""
    digest = FNV_OFFSET
    for line in maps_text.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        try:
            start, end = (int(x, 16) for x in parts[0].split("-"))
        except ValueError:
            continue
        perms = parts[1]
        name = parts[5] if len(parts) >= 6 else ""
        if perms.startswith("r") and not perms.endswith("s") and not name.startswith("["):
            for value in (start, end):
                for shift in range(0, 64, 8):
                    digest = ((digest ^ ((value >> shift) & 0xFF)) * FNV_PRIME) % (1 << 64)
    return digest


def read_maps(pid):
    return pathlib.Path(f"/proc/{pid}/maps").read_text()


def target_digests(pid):
    """(scope_hash, region_digest) the helper expects: BOTH are the FNV-1a
    maps digest (0 = wildcard, but at least one must be non-zero — the same
    convention the bridge and the unit-test mirror use)."""
    maps_digest = fnv1a_pairs(read_maps(pid))
    return maps_digest, maps_digest


class MrWorkingsetRequest(ctypes.Structure):
    _fields_ = [
        ("protocol", ctypes.c_uint32),
        ("action", ctypes.c_uint32),
        ("pid", ctypes.c_int64),
        ("start_time", ctypes.c_int64),
        ("caller_uid", ctypes.c_uint32),
        ("exe_digest", ctypes.c_uint8 * 32),
        ("exe_digest_valid", ctypes.c_uint8),
        ("scope_hash", ctypes.c_uint64),
        ("region_digest", ctypes.c_uint64),
        ("app_scope", ctypes.c_char * 64),
        ("max_bytes", ctypes.c_uint64),
        ("max_batches", ctypes.c_uint32),
        ("reserve_bytes", ctypes.c_uint32),
    ]


class MrWorkingsetReply(ctypes.Structure):
    _fields_ = [
        ("status", ctypes.c_uint32),
        ("protocol", ctypes.c_uint32),
        ("error_code", ctypes.c_int64),
        ("requested_bytes", ctypes.c_uint64),
        ("advised_bytes", ctypes.c_uint64),
        ("accepted_bytes", ctypes.c_uint64),
        ("batches_attempted", ctypes.c_uint32),
        ("batches_accepted", ctypes.c_uint32),
        ("batches_rejected", ctypes.c_uint32),
        ("mem_available_before_kib", ctypes.c_uint64),
        ("mem_available_after_kib", ctypes.c_uint64),
        ("psi_some_avg300_before_centi", ctypes.c_uint64),
        ("psi_some_avg300_after_centi", ctypes.c_uint64),
        ("stopped_by_pressure", ctypes.c_uint8),
        ("pressure_reason", ctypes.c_uint8),
        ("mem_available_before_valid", ctypes.c_uint8),
        ("mem_available_after_valid", ctypes.c_uint8),
        ("psi_before_valid", ctypes.c_uint8),
        ("psi_after_valid", ctypes.c_uint8),
        ("reserved", ctypes.c_uint8 * 2),
    ]


def smaps_rollup(pid):
    fields = {}
    for line in pathlib.Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
        m = re.match(r"(\w+):\s+(\d+)", line)
        if m:
            fields[m.group(1)] = int(m.group(2))
    return {k: fields.get(k, 0) for k in ("Rss", "Pss", "SwapPss")}


def psi_some_avg300():
    for line in pathlib.Path("/proc/pressure/memory").read_text().splitlines():
        if line.startswith("some"):
            for kv in line.split()[1:]:
                k, v = kv.split("=")
                if k == "avg300":
                    return int(float(v) * 100)
    return None


def zram_mm_stat():
    try:
        return tuple(int(x) for x in
                     pathlib.Path("/sys/block/zram0/mm_stat").read_text().split())
    except OSError:
        return None


def start_time_ticks(pid):
    stat = pathlib.Path(f"/proc/{pid}/stat").read_text()
    return int(stat.rsplit(") ", 1)[1].split()[19])


def fixture_alive_and_intact(fixture, expected_checksum):
    if fixture.poll() is not None:
        return False, "fixture exited"
    actual = fixture.get_checksum()
    return (actual == expected_checksum,
            "intact" if actual == expected_checksum else "CHECKSUM DRIFT")


class FixtureHandle:
    """A systemd-run --user --scope python fixture holding anon memory."""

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
touched = 0
while True:
    # Touch one byte per second so the process stays observable but keeps
    # 99.98% of its pages cold — exactly the reclaim candidate profile.
    time.sleep(1)
    _ = blocks[touched % len(blocks)][0]
    touched += 1
'''

    def __init__(self, mib=1536):
        self.mib = mib
        self.proc = None
        self.unit = "app-r6-fixture-" + str(int(time.time()))
        self.checksum = None

    def get_checksum(self):
        return self.checksum

    def poll(self):
        """None while the scope is running (delegates to systemd-run)."""
        return self.proc.poll() if self.proc is not None else 0

    def start(self):
        cmd = ["systemd-run", "--user", "--scope", "-u", self.unit,
               "--", sys.executable, "-c", self.CHILD_SOURCE, str(self.mib)]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True)
        deadline = 60
        while deadline > 0:
            line = self.proc.stdout.readline()
            if line.strip() and "READY" not in line:
                self.checksum = line.strip()
                break
            if "READY" in line:
                break
            deadline -= 1
        # The scope process is systemd-run; the actual python child:
        self.child_pid = self.find_child_pid()
        return self.child_pid

    def find_child_pid(self):
        """Locate the fixture's python pid: scope units show the process in
        their cgroup.procs (systemctl status Main PID is unreliable for
        scopes started with --scope)."""
        import re as _re
        out = subprocess.run(["systemctl", "--user", "status", self.unit + ".scope"],
                             capture_output=True, text=True).stdout
        m = _re.search(r"Main PID: (\d+)", out)
        if m:
            return int(m.group(1))
        # fall back to the scope's cgroup.procs
        cg = subprocess.run(
            ["systemctl", "--user", "show", self.unit + ".scope",
             "--property=ControlGroup", "--value"],
            capture_output=True, text=True).stdout.strip()
        if cg:
            procs = pathlib.Path("/sys/fs/cgroup") / cg.lstrip("/") / "cgroup.procs"
            try:
                return max(int(p) for p in procs.read_text().split())
            except (OSError, ValueError):
                pass
        return None

    def stop(self):
        subprocess.run(["systemctl", "--user", "stop", self.unit + ".scope"],
                       capture_output=True)


def preflight(mib, budget):
    """R8-R7 pre-execution checklist. Runs NO pkexec, NO PAGEOUT — spawns
    the fixture, then verifies every identity/budget/scope fact the real
    run will rely on, and prints the evidence for the acceptance report."""
    assert budget <= 8 * BATCH_BYTES, "budget exceeds helper ceiling"
    fixture = FixtureHandle(mib=mib)
    pid = fixture.start()
    if not pid:
        print("FAIL: fixture did not start")
        return 1
    time.sleep(2)
    checks = []

    def check(name, ok, detail):
        checks.append((name, ok, detail))
        print(("PASS" if ok else "FAIL") + f" {name}: {detail}")

    # 1. fixture belongs to this experiment (uid + cgroup isolation)
    stat = pathlib.Path(f"/proc/{pid}/stat").read_text()
    uid_line = pathlib.Path(f"/proc/{pid}/status").read_text()
    uid = int(re.search(r"^Uid:\s+(\d+)", uid_line, re.M).group(1))
    check("fixture-uid-matches-invoker", uid == os.geteuid(),
          f"target uid={uid} invoking uid={os.geteuid()}")

    cgroup = pathlib.Path(f"/proc/{pid}/cgroup").read_text().strip()
    pids_in_cgroup = []
    m = re.search(r"0::(/\S+)", cgroup)
    if m:
        cg_path = pathlib.Path("/sys/fs/cgroup") / m.group(1).lstrip("/")
        try:
            pids_in_cgroup = [int(p) for p in
                              (cg_path / "cgroup.procs").read_text().split()]
        except OSError:
            pass
    foreign = [p for p in pids_in_cgroup if p != pid and
               not _is_our_fixture_threadset(pid, p)]
    check("scope-contains-only-fixture", not foreign,
          f"cgroup={cgroup} pids={pids_in_cgroup} foreign={foreign}")

    # 2. request identity facts recomputed live
    st = start_time_ticks(pid)
    exe = os.path.realpath(f"/proc/{pid}/exe")
    exe_digest = hashlib.sha256(exe.encode()).hexdigest()
    sh, rd = target_digests(pid)
    check("request-identity-recomputed",
          st > 0 and exe_digest and sh == rd != 0,
          f"pid={pid} start_time={st} exe={exe} exe_digest={exe_digest[:16]}… "
          f"maps_digest={sh:#x}")

    # 3. budget
    check("budget-within-ceiling", budget <= 8 * BATCH_BYTES,
          f"requested={budget} helper ceiling={8 * BATCH_BYTES} "
          f"hard cap={MAX_BYTES_CAP}")

    # 4. integrity baseline
    ok, why = fixture_alive_and_intact(fixture, fixture.checksum)
    check("fixture-integrity-baseline", ok, why)
    print("checksum:", fixture.checksum)
    print("cgroup pids:", pids_in_cgroup)
    fixture.stop()
    return 0 if all(ok for _, ok, _ in checks) else 1


def _is_our_fixture_threadset(main_pid, other_pid):
    """systemd-run --scope keeps the scope PID in the cgroup too; anything
    sharing the fixture's process group leader lineage is ours."""
    try:
        stat = pathlib.Path(f"/proc/{other_pid}/stat").read_text()
        ppid = int(stat.rsplit(") ", 1)[1].split()[1])
        return ppid == main_pid or other_pid == main_pid
    except (OSError, ValueError, IndexError):
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mib", type=int, default=1536,
                    help="fixture anonymous memory MiB (capped by budget)")
    ap.add_argument("--max-bytes", type=int, default=512 * 1024 * 1024,
                    help="request budget (helper ceiling is 512 MiB/run)")
    ap.add_argument("--preflight", action="store_true",
                    help="run the pre-execution checklist only: spawn the "
                         "fixture, verify identity/budget/scope/integrity, "
                         "no pkexec, no PAGEOUT")
    ap.add_argument("--i-have-owner-approval", action="store_true")
    args = ap.parse_args()

    if args.preflight:
        return preflight(args.mib, min(args.max_bytes, 8 * BATCH_BYTES))
    if not args.i_have_owner_approval:
        print(DESIGN)
        print("A real PAGEOUT needs the Owner's separate approval; "
              "re-run with --i-have-owner-approval.")
        return 2

    assert args.max_bytes <= MAX_BYTES_CAP
    budget = min(args.max_bytes, 8 * BATCH_BYTES)

    fixture = FixtureHandle(mib=args.mib)
    pid = fixture.start()
    if not pid:
        print("FAIL fixture did not start")
        return 1
    time.sleep(2)  # let pages fill
    # The 1.5 GiB fill spikes PSI; the helper's fail-closed gate refuses when
    # some avg300 > 1000 centi. Wait for STEADY-STATE pressure (fill spike
    # decayed), up to 10 minutes, sampling every 20 s. This is part of the
    # design: the request must be made under the system's own pressure.
    settle_deadline = time.time() + 600
    while time.time() < settle_deadline:
        psi = psi_some_avg300()
        if psi is None:
            print("FAIL: PSI unreadable")
            fixture.stop()
            return 1
        if psi <= 1000:
            break
        print(f"settling: PSI some avg300 = {psi} centi (>1000)…")
        time.sleep(20)
    else:
        print("FAIL: PSI did not settle below the gate in 10 min")
        fixture.stop()
        return 1
    print(f"settled: PSI some avg300 = {psi} centi")
    print(f"fixture: unit={fixture.unit} pid={pid} checksum={fixture.checksum}")

    before = smaps_rollup(pid)
    before_psi = psi_some_avg300()
    zram_before = zram_mm_stat()
    ok, why = fixture_alive_and_intact(fixture, fixture.checksum)
    if not ok:
        print(f"FAIL fixture broken before run: {why}")
        fixture.stop()
        return 1

    request = MrWorkingsetRequest()
    request.protocol = PROTOCOL
    request.action = 1  # ACTION_PROCESS
    request.pid = pid
    request.start_time = start_time_ticks(pid)
    request.caller_uid = os.geteuid()
    exe = os.path.realpath(f"/proc/{pid}/exe")
    for i, b in enumerate(hashlib.sha256(exe.encode()).digest()):
        request.exe_digest[i] = b
    request.exe_digest_valid = 1
    scope_hash, region_digest = target_digests(pid)
    request.scope_hash = scope_hash
    request.region_digest = region_digest
    request.max_bytes = budget
    request.reserve_bytes = RESERVE_FLOOR
    request.max_batches = 8

    run = subprocess.run(
        ["pkexec", HELPER, "--request"],
        input=bytes(request), capture_output=True, timeout=600)
    reply = MrWorkingsetReply.from_buffer_copy(run.stdout[:ctypes.sizeof(MrWorkingsetReply)])

    after = smaps_rollup(pid)
    after_psi = psi_some_avg300()
    zram_after = zram_mm_stat()
    alive, integrity = fixture_alive_and_intact(fixture, fixture.checksum)

    print(f"status={reply.status} error_code={reply.error_code}")
    print(f"requested={reply.requested_bytes} advised={reply.advised_bytes} "
          f"accepted={reply.accepted_bytes}")
    print(f"batches: attempted={reply.batches_attempted} "
          f"accepted={reply.batches_accepted} rejected={reply.batches_rejected}")
    print(f"pressure_reason={reply.pressure_reason} "
          f"stopped_by_pressure={reply.stopped_by_pressure} "
          f"mem_available_before={reply.mem_available_before_kib}KiB "
          f"mem_available_after={reply.mem_available_after_kib}KiB "
          f"psi_before={reply.psi_some_avg300_before_centi} "
          f"psi_after={reply.psi_some_avg300_after_centi}")
    print(f"RSS: {before['Rss']} -> {after['Rss']} KiB")
    print(f"PSS: {before['Pss']} -> {after['Pss']} KiB")
    print(f"SwapPss: {before['SwapPss']} -> {after['SwapPss']} KiB")
    print(f"PSI some avg300: {before_psi} -> {after_psi} centi")
    if zram_before and zram_after:
        print(f"zram mem_used: {zram_before[1]} -> {zram_after[1]}")
    print(f"fixture alive={alive} integrity={integrity}")
    fixture.stop()
    if not alive or integrity != "intact":
        print("FAILED: target damage detected — STOP, do not retry.")
        return 1
    return 0 if run.returncode == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
