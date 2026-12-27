#!/usr/bin/env python3
"""R12 controlled fixture experiment: file-first vs anonymous reclaim.

One throwaway user scope per arm (systemd-run --user --scope, app-r12-exp-*)
holds a self-built workload: N MiB of anonymous pages plus M MiB of real
file-backed page cache on a disk filesystem. Nothing touches any user
application, any other cgroup, swap/ZRAM configuration or a privileged helper.

Arms:
  control  no reclaim write at all (machine noise baseline)
  file     the existing production-release file-first engine
           (native/balance_reclaim.c, swappiness=0, 32 MiB batches)
  anon     the R12 anonymous reclaim executor
           (native/anon_reclaim.c, swappiness=200, 32 MiB batches)

Sampling at t0 / immediate / 30 / 60 / 300 s: /proc/meminfo, PSI, vmstat,
zram mm_stat, /proc/swaps, the fixture scope's memory.stat. At the end the
fixture re-reads its own anonymous buffer and file (forcing swap-in / disk
read), measures the latency and verifies both SHA-256 checksums.

Honesty rules: kernel self-reclaim is not attributed to the software; the
net physical estimate is (scope anon drop - zram used growth) and is an
observation, not a promise; every sample (including adverse ones) is kept.

R13 note: this script is kept for the historical R12 record.  New real
anonymous-swap experiments require an approved experiment plan and explicit
Owner approval; pass --owner-approved only after that approval exists.  The
R13 method (randomized balanced blocks, comparability checks, control-
adjusted analysis) lives in scripts/r13_effect_experiment.py.
"""
import argparse
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
NATIVE = ROOT / "native"
MIB = 1024 * 1024
GIB = 1024 * MIB

LOADGEN = r"""
import ctypes, hashlib, mmap, os, random, sys, threading, time
anon_mib = int(sys.argv[1]); file_mib = int(sys.argv[2]); workdir = sys.argv[3]
distribution = sys.argv[4] if len(sys.argv) > 4 else "high"
cold_mode = sys.argv[5] if len(sys.argv) > 5 else (
    "madv-cold" if os.environ.get("R15_COLD_ANON") == "1" else "none")
active_fraction = float(sys.argv[6]) if len(sys.argv) > 6 else 0.0
fixture_seed = int(sys.argv[7]) if len(sys.argv) > 7 else 20261228
if distribution not in ("high", "medium", "low", "mixed"):
    raise SystemExit("invalid distribution: " + distribution)
if cold_mode not in ("none", "madv-cold", "natural-age"):
    raise SystemExit("invalid cold_mode: " + cold_mode)
if not (0.0 <= active_fraction <= 1.0):
    raise SystemExit("invalid active_fraction")
rng = random.Random(fixture_seed)
buf = bytearray(anon_mib * MIB)
page = 4096
for p in range(len(buf) // page):
    off = p * page
    d = distribution if distribution != "mixed" else ("high", "medium", "low")[p % 3]
    if d == "high":
        buf[off] = p & 0xff
    elif d == "medium":
        buf[off:off + page] = rng.randbytes(page // 2) + b"\0" * (page // 2)
    else:
        buf[off:off + page] = rng.randbytes(page)
anon_sum = hashlib.sha256(buf).hexdigest()
path = os.path.join(workdir, "workload.bin")
chunk = bytes((i * 7) & 0xff for i in range(65536))
with open(path, "wb") as f:
    for _ in range(file_mib * 16):
        f.write(chunk)
    f.flush(); os.fsync(f.fileno())
with open(path, "rb") as f:
    file_sum = hashlib.sha256(f.read()).hexdigest()
libc = ctypes.CDLL("libc.so.6", use_errno=True)
active_bytes = (int(len(buf) * active_fraction) // page) * page
cold_bytes = len(buf) - active_bytes
madv_cold_applied = False
if cold_mode == "madv-cold" and cold_bytes > 0:
    abuf = (ctypes.c_char * len(buf)).from_buffer(buf)
    aaddr = ctypes.addressof(abuf)
    start = aaddr + active_bytes
    aligned = (start + page - 1) & ~(page - 1)
    end = (aaddr + len(buf)) & ~(page - 1)
    if end > aligned:
        rc = libc.madvise(ctypes.c_void_p(aligned),
                          ctypes.c_size_t(end - aligned), ctypes.c_int(20))
        madv_cold_applied = (rc == 0)
fd = os.open(path, os.O_RDONLY)
mm = mmap.mmap(fd, file_mib * MIB, access=mmap.ACCESS_COPY)
_ = mm[0]
marr = (ctypes.c_char * (file_mib * MIB)).from_buffer(mm)
maddr = ctypes.addressof(marr)
maligned = (maddr + 4095) & ~4095
mlen = ((file_mib * MIB) - (maligned - maddr)) & ~4095
if mlen > 0:
    libc.madvise(ctypes.c_void_p(maligned), ctypes.c_size_t(mlen),
                 ctypes.c_int(20))
stop_event = threading.Event()
def touch_active():
    while not stop_event.is_set():
        if active_bytes > 0:
            total = 0
            for i in range(0, active_bytes, page):
                total += buf[i]
        stop_event.wait(0.5)
thread = None
if active_bytes > 0:
    thread = threading.Thread(target=touch_active, daemon=True)
    thread.start()
print("READY", len(buf), anon_sum[:16], file_sum[:16],
      distribution, cold_mode, active_bytes, cold_bytes,
      1 if madv_cold_applied else 0, flush=True)
for line in sys.stdin:
    cmd = line.strip()
    if cmd == "VERIFY":
        stop_event.set()
        if thread is not None:
            thread.join(timeout=2.0)
        t0 = time.monotonic()
        s = hashlib.sha256(buf).hexdigest()
        t1 = time.monotonic()
        with open(path, "rb") as f:
            fs = hashlib.sha256(f.read()).hexdigest()
        t2 = time.monotonic()
        print("VERIFY", round((t1 - t0) * 1000, 1), int(s == anon_sum),
              round((t2 - t1) * 1000, 1), int(fs == file_sum), flush=True)
    elif cmd.startswith("DUMP "):
        out_path = cmd[5:].strip()
        with open(out_path, "wb") as f:
            f.write(buf)
        print("DUMPED", len(buf), flush=True)
    elif cmd == "QUIT":
        stop_event.set()
        if thread is not None:
            thread.join(timeout=2.0)
        break
""".replace("MIB", str(MIB))


def read_meminfo():
    out = {}
    with open("/proc/meminfo", encoding="ascii") as f:
        for line in f:
            parts = line.split()
            if len(parts) >= 2 and parts[0].endswith(":"):
                try:
                    out[parts[0][:-1]] = int(parts[1]) * 1024
                except ValueError:
                    pass
    return out


def read_psi():
    out = {}
    try:
        with open("/proc/pressure/memory", encoding="ascii") as f:
            for line in f:
                parts = line.split()
                if not parts:
                    continue
                kind = parts[0]
                for p in parts[1:]:
                    if "=" in p:
                        k, v = p.split("=", 1)
                        try:
                            out[f"{kind}_{k}"] = float(v)
                        except ValueError:
                            pass
    except OSError:
        pass
    return out


def read_vmstat():
    keys = ("pswpin", "pswpout", "pgmajfault", "workingset_refault_anon",
            "workingset_refault_file", "pgsteal_anon", "pgsteal_file",
            "pgscan_anon", "pgscan_file", "pgsteal_proactive",
            "pgscan_proactive")
    out = {}
    try:
        with open("/proc/vmstat", encoding="ascii") as f:
            for line in f:
                parts = line.split()
                if len(parts) == 2 and parts[0] in keys:
                    out[parts[0]] = int(parts[1])
    except OSError:
        pass
    return out


def read_zram(zram_path="/sys/block/zram0"):
    out = {}
    try:
        with open(os.path.join(zram_path, "mm_stat"), encoding="ascii") as f:
            vals = [int(x) for x in f.read().split()]
        names = ("orig", "compr", "used", "limit", "max_used", "same_pages",
                 "pages_compacted", "huge_pages", "huge_pages_since")
        out = dict(zip(names, vals))
    except (OSError, ValueError):
        pass
    try:
        with open(os.path.join(zram_path, "disksize"), encoding="ascii") as f:
            out["disksize"] = int(f.read().strip())
    except (OSError, ValueError):
        pass
    return out


def read_swaps():
    out = []
    try:
        with open("/proc/swaps", encoding="ascii") as f:
            next(f)
            for line in f:
                parts = line.split()
                if len(parts) >= 5:
                    out.append({"name": parts[0], "type": parts[1],
                                "size_kb": int(parts[2]),
                                "used_kb": int(parts[3]),
                                "prio": int(parts[4])})
    except (OSError, ValueError):
        pass
    return out


def read_scope(cg):
    out = {}
    try:
        out["current"] = int(pathlib.Path(cg, "memory.current").read_text())
    except (OSError, ValueError):
        pass
    try:
        out["swap_current"] = int(
            pathlib.Path(cg, "memory.swap.current").read_text())
    except (OSError, ValueError):
        pass
    try:
        for line in pathlib.Path(cg, "memory.stat").read_text().splitlines():
            parts = line.split()
            if len(parts) == 2:
                try:
                    out[parts[0]] = int(parts[1])
                except ValueError:
                    pass
    except OSError:
        pass
    return out


def snapshot(cg, zram_path="/sys/block/zram0"):
    return {
        "t": time.time(),
        "meminfo": read_meminfo(),
        "psi": read_psi(),
        "vmstat": read_vmstat(),
        "zram": read_zram(zram_path),
        "swaps": read_swaps(),
        "scope": read_scope(cg),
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


def scope_cgroup(unit):
    cg = subprocess.run(
        ["systemctl", "--user", "show", unit, "--property=ControlGroup",
         "--value"], capture_output=True, text=True).stdout.strip()
    if not cg:
        return None
    return "/sys/fs/cgroup/" + cg.lstrip("/")


def start_fixture(arm, anon_mib, file_mib, workroot):
    workdir = tempfile.mkdtemp(prefix=f"r12-{arm}-", dir=workroot)
    unit = f"app-r12-exp-{int(time.time())}-{arm}"
    proc = subprocess.Popen(
        ["systemd-run", "--user", "--scope", "--quiet", "-u", unit, "--",
         sys.executable, "-c", LOADGEN, str(anon_mib), str(file_mib), workdir],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True)
    line = proc.stdout.readline().strip()
    if not line.startswith("READY"):
        err = proc.stderr.read()[:400]
        proc.kill()
        raise RuntimeError(f"fixture failed: {line!r} {err!r}")
    parts = line.split()
    cg = scope_cgroup(unit + ".scope")
    if not cg or not os.path.isdir(cg):
        proc.kill()
        raise RuntimeError(f"fixture cgroup not found: {cg}")
    return {"arm": arm, "unit": unit + ".scope", "cgroup": cg,
            "workdir": workdir, "proc": proc, "ready": parts}


def stop_fixture(fx):
    proc = fx["proc"]
    try:
        if proc.stdin:
            proc.stdin.write("QUIT\n")
            proc.stdin.flush()
    except (BrokenPipeError, OSError):
        pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    try:
        subprocess.run(["systemctl", "--user", "stop", fx["unit"]],
                       capture_output=True, text=True, timeout=10)
    except Exception:
        pass


def verify_fixture(fx):
    proc = fx["proc"]
    proc.stdin.write("VERIFY\n")
    proc.stdin.flush()
    line = proc.stdout.readline().strip()
    parts = line.split()
    if len(parts) != 5 or parts[0] != "VERIFY":
        return {"raw": line, "ok": False}
    return {"anon_ms": float(parts[1]), "anon_ok": parts[2] == "1",
            "file_ms": float(parts[3]), "file_ok": parts[4] == "1",
            "ok": parts[2] == "1" and parts[4] == "1"}


def run_arm(arm, args, anon_bin, file_bin):
    fx = start_fixture(arm, args.anon_mib, args.file_mib, args.workroot)
    record = {"arm": arm, "unit": fx["unit"], "cgroup": fx["cgroup"],
              "ready": fx["ready"], "samples": {}, "action": None,
              "verify": None}
    try:
        time.sleep(args.age)
        t0 = snapshot(fx["cgroup"])
        record["samples"]["t0"] = t0
        scope = t0["scope"]
        action = {"arm": arm, "kind": "none"}
        if arm == "file":
            budget = min(scope.get("inactive_file", 0), args.budget_mib * MIB)
            budget = (budget // (args.batch_mib * MIB)) * (args.batch_mib * MIB)
            if budget >= args.batch_mib * MIB:
                r = subprocess.run(
                    [file_bin, fx["cgroup"], str(budget),
                     str(args.batch_mib * MIB),
                     str(max(1, budget // (args.batch_mib * MIB))), "1200"],
                    capture_output=True, text=True, timeout=120)
                action = {"kind": "file_first", "budget": budget,
                          "rc": r.returncode, "stdout": r.stdout.strip(),
                          "stderr": r.stderr.strip()[:400]}
            else:
                action = {"kind": "file_first", "skipped": "no inactive_file"}
        elif arm == "anon":
            # The executor caps the request at resident anon * 50% (the
            # kernel's LRU decides which pages are cold; MGLRU does not
            # populate inactive_anon the way the legacy LRU did).
            budget = min(scope.get("anon", 0) * 50 // 100,
                         args.budget_mib * MIB)
            budget = (budget // (args.batch_mib * MIB)) * (args.batch_mib * MIB)
            if budget >= args.batch_mib * MIB:
                r = subprocess.run(
                    [anon_bin, fx["cgroup"], str(budget),
                     str(args.batch_mib * MIB),
                     str(max(1, budget // (args.batch_mib * MIB))), "200",
                     "1200", "800", "120", str(32 * MIB), "20000",
                     str(16 * MIB), "50", "/proc/swaps"],
                    capture_output=True, text=True, timeout=120)
                action = {"kind": "anon", "budget": budget,
                          "rc": r.returncode, "stdout": r.stdout.strip(),
                          "stderr": r.stderr.strip()[:400]}
            else:
                action = {"kind": "anon", "skipped": "no resident anon"}
        record["action"] = action
        record["samples"]["immediate"] = snapshot(fx["cgroup"])
        for label, secs in (("30", 30), ("60", 60), ("300", 300)):
            if secs > args.settle:
                continue
            target = t0["t"] + secs
            while time.time() < target:
                time.sleep(min(5.0, max(0.2, target - time.time())))
            record["samples"][label] = snapshot(fx["cgroup"])
        record["verify"] = verify_fixture(fx)
    finally:
        stop_fixture(fx)
    return record


def delta(sample, base, path):
    a = sample
    b = base
    for key in path:
        a = a.get(key, {}) if isinstance(a, dict) else {}
        b = b.get(key, {}) if isinstance(b, dict) else {}
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a - b
    return None


def summarize(record):
    base = record["samples"]["t0"]
    out = {}
    for label, s in record["samples"].items():
        if label == "t0":
            continue
        out[label] = {
            "mem_available_delta": delta(s, base, ["meminfo", "MemAvailable"]),
            "anon_delta": delta(s, base, ["scope", "anon"]),
            "file_delta": delta(s, base, ["scope", "file"]),
            "inactive_anon_delta": delta(s, base, ["scope", "inactive_anon"]),
            "inactive_file_delta": delta(s, base, ["scope", "inactive_file"]),
            "zram_orig_delta": delta(s, base, ["zram", "orig"]),
            "zram_compr_delta": delta(s, base, ["zram", "compr"]),
            "zram_used_delta": delta(s, base, ["zram", "used"]),
            "psi_some_avg10": s["psi"].get("some_avg10"),
            "psi_some_avg10_delta": delta(s, base, ["psi", "some_avg10"]),
            "pswpin_delta": delta(s, base, ["vmstat", "pswpin"]),
            "pswpout_delta": delta(s, base, ["vmstat", "pswpout"]),
            "pgmajfault_delta": delta(s, base, ["vmstat", "pgmajfault"]),
            "refault_anon_delta": delta(s, base, ["vmstat",
                                                  "workingset_refault_anon"]),
            "refault_file_delta": delta(s, base, ["vmstat",
                                                  "workingset_refault_file"]),
        }
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--anon-mib", type=int, default=384)
    ap.add_argument("--file-mib", type=int, default=128)
    ap.add_argument("--budget-mib", type=int, default=256)
    ap.add_argument("--batch-mib", type=int, default=32)
    ap.add_argument("--age", type=int, default=12)
    ap.add_argument("--settle", type=int, default=300)
    ap.add_argument("--arms", default="control,file,anon")
    ap.add_argument("--workroot", default=os.path.expanduser(
        "~/.capy/work/r12-fixture"))
    ap.add_argument("--out", default=str(ROOT / "artifacts" / "r12" /
                                         "r12-anon-experiment.json"))
    ap.add_argument("--owner-approved", action="store_true",
                    help="required for any real fixture run (R13 gate)")
    args = ap.parse_args()
    if not args.owner_approved:
        print("refusing to run: R13 requires an approved experiment plan and "
              "--owner-approved before any real anonymous-swap experiment",
              file=sys.stderr)
        return 2
    os.makedirs(args.workroot, exist_ok=True)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    build_dir = tempfile.mkdtemp(prefix="r12-build-")
    anon_bin, file_bin = build_harnesses(build_dir)
    result = {"meta": {
        "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "kernel": os.uname().release,
        "anon_mib": args.anon_mib, "file_mib": args.file_mib,
        "budget_mib": args.budget_mib, "batch_mib": args.batch_mib,
        "age_s": args.age, "settle_s": args.settle,
        "arms": args.arms.split(","),
        "baseline": snapshot("/sys/fs/cgroup"),
    }, "arms": {}}
    for arm in args.arms.split(","):
        print(f"== arm {arm} ==", flush=True)
        rec = run_arm(arm, args, anon_bin, file_bin)
        rec["summary"] = summarize(rec)
        result["arms"][arm] = rec
        print(json.dumps({"arm": arm, "action": rec["action"],
                          "verify": rec["verify"],
                          "summary": rec["summary"]}, indent=1), flush=True)
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(result, f, indent=1)
    print("wrote", args.out, flush=True)


if __name__ == "__main__":
    sys.exit(main())
