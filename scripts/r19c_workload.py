#!/usr/bin/env python3
"""R19-C reproducible file-first workload and request-latency probe.

This script runs on the current real host inside a bounded systemd user scope
created by the R19-C harness.  It creates:

  - a cold file-backed fixture (mmap + MADV_COLD) that the product engine may
    reclaim;
  - a small hot file read by a periodic request-latency probe;
  - an optional resident anonymous buffer that is never reclaimed by R19-C
    (the experiment runs Quick/Smart with --no-anon).

It never touches swap/ZRAM settings, cgroups, or global drop_caches.  All
files are written under --workdir.  Progress is written atomically so the
experiment harness can sample latency at T0/T1/+30/+60/+300; the final JSON
contains P50/P95/P99, errors, hashes and monotonic timestamps.
"""
import argparse
import ctypes
import hashlib
import json
import mmap
import os
import random
import signal
import sys
import threading
import time

MIB = 1024 * 1024
PAGE = 4096
MADV_COLD = 20


def percentile(sorted_vals, pct):
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    idx = (len(sorted_vals) - 1) * pct / 100.0
    lo = int(idx)
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = idx - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def latency_summary(samples):
    if not samples:
        return {"n": 0, "mean_ms": None, "p50_ms": None, "p95_ms": None,
                "p99_ms": None, "max_ms": None}
    ordered = sorted(samples)
    return {
        "n": len(ordered),
        "mean_ms": sum(ordered) / len(ordered),
        "p50_ms": percentile(ordered, 50),
        "p95_ms": percentile(ordered, 95),
        "p99_ms": percentile(ordered, 99),
        "max_ms": ordered[-1],
    }


def atomic_json(path, payload):
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=1, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def deterministic_chunk(seed, size=1024 * 1024):
    rng = random.Random(seed)
    return rng.randbytes(size)


def write_fixture(path, mib, seed):
    chunk = deterministic_chunk(seed)
    total = mib * MIB
    with open(path, "wb") as f:
        remaining = total
        while remaining > 0:
            n = min(remaining, len(chunk))
            f.write(chunk[:n])
            remaining -= n
        f.flush()
        os.fsync(f.fileno())
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            block = f.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def make_cold_mapping(path, size):
    fd = os.open(path, os.O_RDONLY)
    mapping = mmap.mmap(fd, size, access=mmap.ACCESS_COPY)
    # Touch the mapping so the pages are resident, then mark them cold.
    if size > 0:
        _ = mapping[0]
        _ = mapping[size - 1]
    libc = ctypes.CDLL("libc.so.6", use_errno=True)
    applied = False
    if size > 0:
        arr = (ctypes.c_char * size).from_buffer(mapping)
        addr = ctypes.addressof(arr)
        aligned = (addr + PAGE - 1) & ~(PAGE - 1)
        end = (addr + size) & ~(PAGE - 1)
        if end > aligned:
            rc = libc.madvise(ctypes.c_void_p(aligned),
                              ctypes.c_size_t(end - aligned),
                              ctypes.c_int(MADV_COLD))
            applied = (rc == 0)
    return fd, mapping, applied


def hash_bytes(buf):
    return hashlib.sha256(buf).hexdigest()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--ready-file", required=True)
    ap.add_argument("--progress-file", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--samples-file", default=None)
    ap.add_argument("--cold-mib", type=int, default=256)
    ap.add_argument("--hot-mib", type=int, default=16)
    ap.add_argument("--mlock-hot", action="store_true",
                    help="lock hot fixture pages so host/product reclaim cannot evict the synthetic hot working set")
    ap.add_argument("--anon-mib", type=int, default=64)
    ap.add_argument("--duration", type=float, default=310.0)
    ap.add_argument("--seed", type=int, default=20261229)
    ap.add_argument("--probe-bytes", type=int, default=65536)
    ap.add_argument("--request-interval-ms", type=float, default=10.0)
    ap.add_argument("--progress-interval-s", type=float, default=1.0)
    ap.add_argument("--age-s", type=float, default=0.0)
    args = ap.parse_args(argv)

    if args.cold_mib < 1 or args.hot_mib < 1:
        print("cold-mib and hot-mib must be >= 1", file=sys.stderr)
        return 2
    if args.anon_mib < 0 or args.duration <= 0:
        print("invalid anon-mib or duration", file=sys.stderr)
        return 2
    if args.probe_bytes < PAGE or args.probe_bytes > args.hot_mib * MIB:
        print("probe-bytes must fit in hot fixture", file=sys.stderr)
        return 2
    os.makedirs(args.workdir, exist_ok=True)
    cold_path = os.path.join(args.workdir, "cold.bin")
    hot_path = os.path.join(args.workdir, "hot.bin")
    samples_path = (args.samples_file if args.samples_file
                    else os.path.join(args.workdir, "latency.jsonl"))
    os.makedirs(os.path.dirname(os.path.abspath(samples_path)), exist_ok=True)

    start_mono = time.monotonic()
    start_utc = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    cold_sha = write_fixture(cold_path, args.cold_mib, args.seed)
    hot_sha = write_fixture(hot_path, args.hot_mib, args.seed + 1)

    anon = bytearray(args.anon_mib * MIB)
    for off in range(0, len(anon), PAGE):
        anon[off] = (off // PAGE) & 0xff
    anon_sha = hash_bytes(anon) if len(anon) else hashlib.sha256(b"").hexdigest()

    cold_fd, cold_map, madv_cold = make_cold_mapping(
        cold_path, args.cold_mib * MIB)
    hot_fd = os.open(hot_path, os.O_RDONLY)
    # Warm the hot file once so probes measure cache-hit request latency.
    with open(hot_path, "rb") as f:
        while f.read(1024 * 1024):
            pass
    hot_size = args.hot_mib * MIB
    hot_map = None
    hot_buf = None
    hot_mlock_requested = bool(args.mlock_hot)
    hot_mlock_applied = False
    if hot_mlock_requested:
        hot_map = mmap.mmap(hot_fd, hot_size, access=mmap.ACCESS_COPY)
        for off in range(0, hot_size, PAGE):
            _ = hot_map[off]
        hot_buf = ctypes.c_char.from_buffer(hot_map)
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        rc = libc.mlock(ctypes.c_void_p(ctypes.addressof(hot_buf)),
                        ctypes.c_size_t(hot_size))
        if rc != 0:
            err = ctypes.get_errno()
            print(f"mlock hot fixture failed: errno {err}", file=sys.stderr)
            hot_buf = None
            try:
                hot_map.close()
            except Exception:
                pass
            os.close(hot_fd)
            os.close(cold_fd)
            cold_map.close()
            return 2
        hot_mlock_applied = True
    rng = random.Random(args.seed + 2)
    max_offset = max(0, hot_size - args.probe_bytes)
    if max_offset:
        max_offset = (max_offset // PAGE) * PAGE

    stop_event = threading.Event()
    exit_reason = {"reason": "duration"}

    def handle_signal(signum, _frame):
        exit_reason["reason"] = f"signal:{signum}"
        stop_event.set()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    fixture_info = {
        "cold_mib": args.cold_mib,
        "hot_mib": args.hot_mib,
        "anon_mib": args.anon_mib,
        "seed": args.seed,
        "probe_bytes": args.probe_bytes,
        "request_interval_ms": args.request_interval_ms,
        "madv_cold_applied": bool(madv_cold),
        "hot_mlock_requested": hot_mlock_requested,
        "hot_mlock_applied": hot_mlock_applied,
        "cold_sha256": cold_sha,
        "hot_sha256": hot_sha,
        "anon_sha256": anon_sha,
    }
    samples_file = open(samples_path, "w", encoding="ascii", buffering=1)
    ready = {
        "pid": os.getpid(),
        "start_monotonic": start_mono,
        "start_utc": start_utc,
        "workdir": os.path.abspath(args.workdir),
        "samples_file": os.path.abspath(samples_path),
        "fixture": fixture_info,
    }
    samples = []
    errors = 0
    last_progress = 0.0
    last_sample_mono = start_mono
    interval_s = max(0.0, args.request_interval_ms / 1000.0)
    progress_payload = {
        "pid": os.getpid(),
        "start_monotonic": start_mono,
        "updated_monotonic": time.monotonic(),
        "requests": 0,
        "errors": 0,
        "last_sample_monotonic": start_mono,
        "latency": latency_summary([]),
        "samples_file": os.path.abspath(samples_path),
        "fixture": fixture_info,
    }
    atomic_json(args.progress_file, progress_payload)
    atomic_json(args.ready_file, ready)

    if args.age_s > 0:
        time.sleep(args.age_s)
    loop_start = time.monotonic()

    while not stop_event.is_set():
        now = time.monotonic()
        if now - loop_start >= args.duration:
            break
        offset = rng.randrange(0, max_offset + 1, PAGE) if max_offset else 0
        t0 = time.perf_counter_ns()
        sample_t = time.monotonic()
        ok = True
        latency_ms = None
        try:
            data = os.pread(hot_fd, args.probe_bytes, offset)
            if len(data) != args.probe_bytes:
                errors += 1
                ok = False
            else:
                latency_ms = (time.perf_counter_ns() - t0) / 1e6
                samples.append(latency_ms)
        except OSError:
            errors += 1
            ok = False
        last_sample_mono = sample_t
        samples_file.write(json.dumps({
            "t": sample_t,
            "ms": latency_ms,
            "ok": ok,
        }, separators=(",", ":")) + "\n")
        now = time.monotonic()
        if now - last_progress >= max(0.1, args.progress_interval_s):
            progress_payload.update({
                "updated_monotonic": now,
                "last_sample_monotonic": last_sample_mono,
                "requests": len(samples) + errors,
                "errors": errors,
                "latency": latency_summary(samples),
            })
            atomic_json(args.progress_file, progress_payload)
            last_progress = now
        if interval_s > 0:
            remaining = args.duration - (time.monotonic() - loop_start)
            if remaining <= 0:
                break
            stop_event.wait(min(interval_s, remaining))

    end_mono = time.monotonic()
    final_cold = hashlib.sha256()
    with open(cold_path, "rb") as f:
        while True:
            block = f.read(1024 * 1024)
            if not block:
                break
            final_cold.update(block)
    final_hot = hashlib.sha256()
    with open(hot_path, "rb") as f:
        while True:
            block = f.read(1024 * 1024)
            if not block:
                break
            final_hot.update(block)
    final_anon_sha = hash_bytes(anon) if len(anon) else hashlib.sha256(b"").hexdigest()
    summary = latency_summary(samples)
    samples_file.flush()
    samples_file.close()
    result = {
        "pid": os.getpid(),
        "start_monotonic": start_mono,
        "end_monotonic": end_mono,
        "start_utc": start_utc,
        "duration_s": end_mono - start_mono,
        "exit_reason": exit_reason["reason"],
        "requests": len(samples) + errors,
        "completed_requests": len(samples),
        "errors": errors,
        "latency": summary,
        "samples_file": os.path.abspath(samples_path),
        "last_sample_monotonic": last_sample_mono,
        "fixture": fixture_info,
        "verify": {
            "cold_sha256": final_cold.hexdigest(),
            "hot_sha256": final_hot.hexdigest(),
            "anon_sha256": final_anon_sha,
            "cold_ok": final_cold.hexdigest() == cold_sha,
            "hot_ok": final_hot.hexdigest() == hot_sha,
            "anon_ok": final_anon_sha == anon_sha,
            "ok": (final_cold.hexdigest() == cold_sha and
                   final_hot.hexdigest() == hot_sha and
                   final_anon_sha == anon_sha),
        },
        "progress_file": os.path.abspath(args.progress_file),
    }
    atomic_json(args.out, result)
    try:
        hot_buf = None
        if hot_map is not None:
            hot_map.close()
        os.close(hot_fd)
        os.close(cold_fd)
        cold_map.close()
    except OSError:
        pass
    print("STOPPED", result["exit_reason"], len(samples), errors, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
