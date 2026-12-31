#!/usr/bin/env python3
"""R15 fixture distribution analysis (read-only; no reclaim, no swap).

Generates the deterministic fixture buffers through the real LOADGEN code,
dumps each buffer to a temporary file, and measures an offline zstd ratio as
a design check.  This is NOT a zram marginal compression measurement; the
formal zram measurement requires an approved phase 2 experiment.
"""
import argparse
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
import r12_anon_experiment as r12  # noqa: E402

DISTRIBUTIONS = ("high", "medium", "low", "mixed")


def run_loadgen(distribution, anon_mib, file_mib, seed, dump_path):
    workdir = tempfile.mkdtemp(prefix="r15-fixture-analysis-")
    try:
        proc = subprocess.Popen(
            [sys.executable, "-c", r12.LOADGEN, str(anon_mib), str(file_mib),
             workdir, distribution, "none", "0.0", str(seed)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True)
        ready = proc.stdout.readline().strip()
        if not ready.startswith("READY"):
            err = proc.stderr.read()[:400]
            proc.kill()
            raise RuntimeError(f"fixture failed: {ready!r} {err!r}")
        proc.stdin.write("VERIFY\n")
        proc.stdin.flush()
        verify = proc.stdout.readline().strip()
        proc.stdin.write("DUMP " + dump_path + "\n")
        proc.stdin.flush()
        dumped = proc.stdout.readline().strip()
        proc.stdin.write("QUIT\n")
        proc.stdin.flush()
        proc.wait(timeout=30)
        err = proc.stderr.read()
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()
        if proc.returncode != 0:
            raise RuntimeError(f"fixture rc={proc.returncode}: {err}")
        return ready, verify, dumped
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def zstd_ratio(data, zstd_bin, level):
    if not zstd_bin or not shutil.which(zstd_bin):
        return None, None
    p = subprocess.run([zstd_bin, f"-{level}", "-q", "-c"], input=data,
                       capture_output=True)
    if p.returncode != 0:
        return None, None
    return len(data) / len(p.stdout), len(p.stdout)


def analyze_preliminary(path):
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    out = {"evidence": str(pathlib.Path(path).relative_to(ROOT)),
           "arms": {}}
    for rec in d.get("records", []):
        if rec.get("arm") != "anon":
            continue
        t0 = rec.get("samples", {}).get("t0", {}).get("zram", {})
        im = rec.get("samples", {}).get("immediate", {}).get("zram", {})
        fields = ("orig", "compr", "used", "same_pages", "huge_pages",
                  "huge_pages_since", "pages_compacted")
        deltas = {k: im.get(k, 0) - t0.get(k, 0) for k in fields}
        action = {}
        try:
            action = json.loads(rec.get("action", {}).get("stdout", "{}"))
        except ValueError:
            pass
        out["arms"]["anon"] = {
            "t0": {k: t0.get(k) for k in fields},
            "immediate": {k: im.get(k) for k in fields},
            "deltas": deltas,
            "orig_to_used": (deltas["orig"] / deltas["used"]
                             if deltas["used"] > 0 else None),
            "orig_to_compr": (deltas["orig"] / deltas["compr"]
                              if deltas["compr"] > 0 else None),
            "action": {k: action.get(k) for k in (
                "requested", "accepted", "anon_drop", "file_drop",
                "zram_orig_delta", "zram_compr_delta", "zram_used_delta",
                "disk_swap_used_delta", "preflight_zram_delta",
                "preflight_pswpout", "backend_name", "risk_name")},
        }
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--anon-mib", type=int, default=4)
    ap.add_argument("--file-mib", type=int, default=1)
    ap.add_argument("--seed", type=int, default=20261228)
    ap.add_argument("--zstd", default="zstd")
    ap.add_argument("--zstd-level", type=int, default=3)
    ap.add_argument("--out", default=str(
        ROOT / "docs" / "evidence" / "r15" /
        "fixture-distribution-analysis.json"))
    args = ap.parse_args()
    result = {
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "read_only": True,
        "note": "offline zstd ratios are a fixture design check, not a zram "
                "marginal compression measurement; no reclaim or swap action",
        "anon_mib": args.anon_mib,
        "file_mib": args.file_mib,
        "seed": args.seed,
        "zstd_level": args.zstd_level,
        "distributions": {},
    }
    with tempfile.TemporaryDirectory(prefix="r15-analysis-") as td:
        for dist in DISTRIBUTIONS:
            dump = os.path.join(td, dist + ".bin")
            ready, verify, dumped = run_loadgen(
                dist, args.anon_mib, args.file_mib, args.seed, dump)
            data = pathlib.Path(dump).read_bytes()
            ratio, compressed = zstd_ratio(data, args.zstd,
                                           args.zstd_level)
            zeros = data.count(0)
            result["distributions"][dist] = {
                "ready": ready,
                "verify": verify,
                "dumped": dumped,
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "zero_fraction": zeros / len(data) if data else 0.0,
                "offline_zstd_ratio": ratio,
                "offline_zstd_bytes": compressed,
            }
    result["preliminary_compression_analysis"] = analyze_preliminary(
        ROOT / "docs" / "evidence" / "r15" /
        "phase2-cold-anon-preliminary2.json")
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1)
        f.write("\n")
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
