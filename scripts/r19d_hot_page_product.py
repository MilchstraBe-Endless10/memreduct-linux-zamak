#!/usr/bin/env python3
"""R19-D real-host product-side hot-file and refault-feedback validation.

Creates a bounded workload scope with cold and hot file fixtures (the hot
fixture is NOT mlocked), runs one product file-only clean against that scope,
and records scope, host and workload observations before the action,
immediately after it, and after a post-action observation window.

Safety: --plan is read-only.  --run requires --owner-approved, explicit
--out/--workroot/--commit, an unblocked real-host preflight, and only touches
the user-delegated bounded workload scope.  It never changes swap/ZRAM, never
runs drop_caches or system PAGEOUT, and never installs or overwrites system
files.
"""
import argparse
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import r19c_effect_experiment as r19c  # noqa: E402

MIB = 1024 * 1024
RAW_KEYS = (
    "file", "inactive_file", "active_file", "file_mapped", "file_dirty",
    "file_writeback", "workingset_refault_file", "workingset_refault_anon",
    "workingset_activate_file", "workingset_restore_file", "pgmajfault",
    "pgscan", "pgsteal", "pgactivate", "pgdeactivate",
)
PLAN_KEYS = (
    "cold_mib", "hot_mib", "anon_mib", "budget_mib", "max_batches",
    "request_interval_ms", "probe_bytes", "post_s", "arm",
)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def raw_scope_stat(cg):
    out = {key: None for key in RAW_KEYS}
    try:
        lines = pathlib.Path(cg, "memory.stat").read_text().splitlines()
    except OSError:
        return out
    for line in lines:
        parts = line.split()
        if len(parts) == 2 and parts[0] in out:
            try:
                out[parts[0]] = int(parts[1])
            except ValueError:
                pass
    return out


def counter_delta(before, after):
    if before is None or after is None:
        return None
    if after < before:
        return None
    return after - before


def summarize(record):
    cli = record.get("cli") or {}
    raw = record.get("raw_stat") or {}
    t0 = raw.get("t0") or {}
    t1 = raw.get("t1") or {}
    post = raw.get("post") or {}
    samples = record.get("samples") or {}
    wl0 = (samples.get("t0") or {}).get("workload") or {}
    wl1 = (samples.get("t1") or {}).get("workload") or {}
    wlp = (samples.get("post") or {}).get("workload") or {}
    stop = cli.get("stop")
    return {
        "arm": record.get("arm"),
        "scope": record.get("scope"),
        "cli_rc": record.get("cli_rc"),
        "stop": stop,
        "refault_feedback_stop": stop in (
            "refault", "refault_high", "refault_unknown"),
        "batches": cli.get("batches"),
        "requested_bytes": cli.get("requested_bytes"),
        "accepted_bytes": cli.get("accepted_bytes"),
        "scope_file_bytes_t0": t0.get("file"),
        "scope_file_bytes_t1": t1.get("file"),
        "scope_file_bytes_post": post.get("file"),
        "scope_refault_pages_t0": t0.get("workingset_refault_file"),
        "scope_refault_pages_t1": t1.get("workingset_refault_file"),
        "scope_refault_pages_post": post.get("workingset_refault_file"),
        "scope_refault_delta_pages_t1": counter_delta(
            t0.get("workingset_refault_file"),
            t1.get("workingset_refault_file")),
        "scope_refault_delta_pages_post": counter_delta(
            t0.get("workingset_refault_file"),
            post.get("workingset_refault_file")),
        "cli_scope_refault_file_pages": cli.get("scope_refault_file_pages"),
        "workload_p95_ms_t0": wl0.get("p95_ms"),
        "workload_p95_ms_t1": wl1.get("p95_ms"),
        "workload_p95_ms_post": wlp.get("p95_ms"),
        "workload_errors": (record.get("workload") or {}).get("errors"),
    }


def plan_payload(args):
    return {
        "protocol_version": "R19-D-hot-page-product-v1",
        "execution_environment": "real_host",
        "scenario": {key: getattr(args, key) for key in PLAN_KEYS},
        "hot_mlock_requested": False,
        "hot_mlock_applied": False,
        "observations": [
            "t0 before the product action",
            "t1 immediately after the product action",
            f"post +{args.post_s:g}s after t1",
        ],
        "product_command": (
            "memreduct-cli --clean --mode <arm> --no-anon --scope "
            "<workload-scope> --target-available <MemAvailable+budget> "
            "--max-request <budget> --max-batches <max-batches> --json"),
        "safety_boundaries": [
            "current real host inside the user's delegated cgroup v2 app.slice",
            "only the bounded self-owned workload scope is passed to the CLI",
            "no global drop_caches, no swapoff, no ZRAM/Swap setting changes",
            "no system PAGEOUT, no anon expansion, no root helper or daemon",
            "no mlock on the hot fixture; observations are recorded, not fabricated",
        ],
    }


def build_workload_payload(args, workdir, ready, progress, out, samples):
    fixture_bytes = (args.cold_mib + args.hot_mib + args.anon_mib) * MIB
    script = os.path.join(workdir, "probe.py")
    shutil.copyfile(str(ROOT / "scripts" / "r19c_workload.py"), script)
    payload = [
        r19c._workload_python(), script,
        "--workdir", workdir, "--ready-file", ready,
        "--progress-file", progress, "--out", out,
        "--samples-file", samples,
        "--cold-mib", str(args.cold_mib),
        "--hot-mib", str(args.hot_mib),
        "--anon-mib", str(args.anon_mib),
        "--duration", str(max(60.0, args.post_s + 30.0)),
        "--request-interval-ms", str(args.request_interval_ms),
        "--probe-bytes", str(args.probe_bytes),
        "--seed", str(args.seed),
    ]
    if r19c._has_protected_token(" ".join(payload)):
        raise RuntimeError("workload payload contains a protected process token")
    return payload, fixture_bytes


def build_cli_command(args, scope_rel, target_available):
    budget = args.budget_mib * MIB
    return [
        args.cli, "--clean", "--mode", args.arm, "--no-anon",
        "--scope", scope_rel,
        "--target-available", str(int(target_available)),
        "--max-request", str(budget),
        "--max-batches", str(args.max_batches), "--json",
    ]


def run_validation(args):
    fixture_bytes = (args.cold_mib + args.hot_mib + args.anon_mib) * MIB
    pf = r19c.preflight(args.workroot, fixture_bytes=fixture_bytes)
    if pf.get("blocked"):
        print(json.dumps({
            "refused": True,
            "reason": "real_host_preflight_blocked",
            "preflight": pf,
            "note": "no workload started; no cgroup or host setting changed",
        }, indent=1), file=sys.stderr)
        return 2
    os.makedirs(args.out, exist_ok=True)
    min_free = fixture_bytes + 512 * MIB
    workdir = r19c._neutral_workload_root(args.workroot, min_free)
    unit = f"app-r19d-hotprod-{int(time.time())}-{args.arm}"
    ready = os.path.join(workdir, "ready.json")
    progress = os.path.join(workdir, "progress.json")
    out_path = os.path.join(workdir, "workload.json")
    samples_path = os.path.join(workdir, "latency.jsonl")
    payload, _ = build_workload_payload(
        args, workdir, ready, progress, out_path, samples_path)
    cmd = ["systemd-run", "--user", "--scope", "--quiet", "-u", unit, "--"] + payload
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True)
    wait_status = r19c._wait_file(
        ready, 120.0, proc,
        min_mem_available=r19c.DEFAULT_CFG["min_host_mem_available_bytes"])
    if wait_status != "ready":
        err = ""
        try:
            err = proc.stderr.read()[:400]
        except Exception:
            pass
        if proc.poll() is None:
            proc.kill()
        raise RuntimeError(f"workload failed to become ready: {wait_status} {err!r}")
    cg = r19c.r12.scope_cgroup(unit + ".scope")
    if not cg or not os.path.isdir(cg):
        if proc.poll() is None:
            proc.kill()
        raise RuntimeError(f"workload cgroup not found: {cg}")
    fx = {
        "arm": args.arm, "unit": unit + ".scope", "cgroup": cg,
        "workdir": workdir, "proc": proc, "ready_path": ready,
        "progress_path": progress, "out_path": out_path,
        "samples_path": samples_path,
        "ready": r19c._read_json(ready) or {},
    }
    record = {
        "schema": "r19d-hot-page-product-v1",
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "commit": args.commit,
        "kernel_release": os.uname().release,
        "arm": args.arm,
        "scope": r19c._scope_rel(cg),
        "unit": fx["unit"],
        "fixture": {
            "cold_mib": args.cold_mib,
            "hot_mib": args.hot_mib,
            "anon_mib": args.anon_mib,
            "hot_mlock_requested": False,
            "hot_mlock_applied": False,
            "request_interval_ms": args.request_interval_ms,
            "probe_bytes": args.probe_bytes,
            "seed": args.seed,
        },
        "cli_path": args.cli,
        "cli_sha256": sha256_file(args.cli),
        "post_s": args.post_s,
        "ready": fx["ready"],
        "raw_stat": {},
        "samples": {},
    }
    try:
        time.sleep(1.0)
        record["raw_stat"]["t0"] = raw_scope_stat(cg)
        record["samples"]["t0"] = r19c.snapshot(
            cg, progress, fx["ready"].get("start_monotonic"),
            time.monotonic(), 1, samples_path=samples_path)
        mem0 = r19c.read_meminfo().get("MemAvailable")
        record["host_mem_available_t0"] = mem0
        if mem0 is None:
            raise RuntimeError("host MemAvailable unavailable")
        cli_cmd = build_cli_command(
            args, record["scope"], int(mem0) + args.budget_mib * MIB)
        record["command"] = cli_cmd
        t_start = time.monotonic()
        p = subprocess.run(cli_cmd, capture_output=True, text=True,
                           timeout=args.action_timeout)
        record["action_duration_s"] = time.monotonic() - t_start
        record["cli_rc"] = p.returncode
        record["cli_stdout"] = p.stdout
        record["cli_stderr"] = p.stderr
        try:
            record["cli"] = json.loads(p.stdout)
        except ValueError:
            record["cli"] = None
        record["raw_stat"]["t1"] = raw_scope_stat(cg)
        record["samples"]["t1"] = r19c.snapshot(
            cg, progress, fx["ready"].get("start_monotonic"),
            time.monotonic(), 1, samples_path=samples_path)
        time.sleep(args.post_s)
        record["raw_stat"]["post"] = raw_scope_stat(cg)
        record["samples"]["post"] = r19c.snapshot(
            cg, progress, fx["ready"].get("start_monotonic"),
            time.monotonic(), 1, samples_path=samples_path)
    finally:
        record["workload"] = r19c.stop_workload(fx) or {}
        record["summary"] = summarize(record)
        if os.path.exists(samples_path):
            shutil.copyfile(samples_path, os.path.join(args.out, "latency.jsonl"))
        result_path = os.path.join(args.out, "result.json")
        with open(result_path, "w", encoding="utf-8") as f:
            json.dump(record, f, indent=1, sort_keys=True)
        manifest = os.path.join(args.out, "manifest.sha256")
        with open(manifest, "w", encoding="utf-8") as f:
            for name in ("result.json", "latency.jsonl"):
                path = os.path.join(args.out, name)
                if os.path.exists(path):
                    f.write(f"{sha256_file(path)}  {name}\n")
    print(json.dumps(record["summary"], indent=1, sort_keys=True))
    return 0 if record.get("cli_rc") == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--owner-approved", action="store_true")
    ap.add_argument("--out", default=None)
    ap.add_argument("--workroot", default=None)
    ap.add_argument("--commit", default=None)
    ap.add_argument("--cli", default=str(ROOT / "build" / "memreduct-cli"))
    ap.add_argument("--arm", choices=("quick", "smart"), default="quick")
    ap.add_argument("--cold-mib", type=int, default=32)
    ap.add_argument("--hot-mib", type=int, default=32)
    ap.add_argument("--anon-mib", type=int, default=64)
    ap.add_argument("--budget-mib", type=int, default=128)
    ap.add_argument("--max-batches", type=int, default=8)
    ap.add_argument("--request-interval-ms", type=float, default=1.0)
    ap.add_argument("--probe-bytes", type=int, default=65536)
    ap.add_argument("--post-s", type=float, default=10.0)
    ap.add_argument("--action-timeout", type=float, default=180.0)
    ap.add_argument("--seed", type=int, default=20270101)
    args = ap.parse_args(argv)
    if args.cold_mib < 1 or args.hot_mib < 1 or args.anon_mib < 0:
        print("invalid fixture sizes", file=sys.stderr)
        return 2
    if args.budget_mib < 1 or args.max_batches < 1 or args.post_s < 0:
        print("invalid action/post settings", file=sys.stderr)
        return 2
    if args.request_interval_ms <= 0:
        print("request-interval-ms must be > 0", file=sys.stderr)
        return 2
    if args.plan:
        print(json.dumps(plan_payload(args), indent=1))
        return 0
    if not args.run:
        print("nothing to do: use --plan or --run", file=sys.stderr)
        return 2
    if not args.owner_approved:
        print("refusing to run: R19-D requires --owner-approved on the "
              "current real host", file=sys.stderr)
        return 2
    if not args.out or not args.workroot or not args.commit:
        print("refusing to run: --out, --workroot and --commit are required",
              file=sys.stderr)
        return 2
    if not os.path.isfile(args.cli) or not os.access(args.cli, os.X_OK):
        print("refusing to run: --cli is not an executable file",
              file=sys.stderr)
        return 2
    try:
        return run_validation(args)
    except RuntimeError as exc:
        print(f"R19-D run failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
