#!/usr/bin/env python3
"""R16 independent experiment environment plan / preflight / prepare / cleanup.

Historical archive: old environment preconditions in this script are obsolete
and no longer block current validation; use r19c_effect_experiment.py for
the current real-host controlled mode.

Read-only by default.  ``prepare`` only runs with ``--execute`` and
``--owner-approved`` inside an explicitly marked isolated VM (or a fixture
root used by tests); it never starts a VM, downloads an image, or changes the
host swap/ZRAM configuration.  The current host has no approved isolated
environment, so R16 only delivers the executable preparation path.
"""
import argparse
import json
import os
import pathlib
import shutil
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
import r14_isolated_experiment as r14  # noqa: E402
import r16_zram_lifecycle as lc  # noqa: E402

MIB = 1024 * 1024
GIB = 1024 * MIB
MANAGED_BY = "r16_experiment_environment"
MANIFEST_NAME = "environment-manifest.json"

PLAN = {
    "purpose": "prepare an isolated Linux VM/physical machine for the R15/R16 "
               "representative fixture and formal 3-block/300s effect experiment",
    "stages": {
        "stage1": {
            "name": "mechanism and causal validation",
            "vcpu": 2,
            "ram_mib_min": 2048,
            "ram_mib_max": 4096,
            "zram_mib_min": 512,
            "zram_mib_max": 1024,
            "disk_swap_mib": 1024,
            "kernel": "independent kernel; as close as practical to target "
                      "7.2.15-1-omarchy",
            "harness": "existing r12/r13/r15 fixture and effect harness",
        },
        "stage3": {
            "name": "capacity validation",
            "ram_gib": 16,
            "workload": "representative desktop application workload",
            "swap": "controllable ZRAM and disk swap",
            "workload_repeatability": "repeatable workload and access patterns",
            "measurement": "independent performance and data-integrity "
                           "measurement",
        },
    },
    "resource_budget": {
        "vm_vcpu": 2,
        "vm_ram_mib": 2048,
        "vm_ram_mib_max": 4096,
        "vm_disk_gib": 4,
        "vm_zram_mib": 512,
        "vm_zram_mib_max": 1024,
        "vm_disk_swap_mib": 1024,
        "fixture_anon_mib": 64,
        "fixture_file_mib": 32,
        "fixture_budget_mib": 32,
        "fixture_batch_mib": 16,
        "host_min_mem_available_mib": 8192,
        "host_min_disk_free_gib": 10,
        "host_requirement": "existing authorized VM/physical machine with its "
                            "own kernel; KVM + qemu-system-x86_64 or an "
                            "existing isolated VM runtime; existing image",
    },
    "provisioning_steps": [
        "Owner approves the isolated environment, resource budget and "
        "experiment scope; record approval.",
        "Use an existing authorized VM/physical machine or existing image; "
        "do not download a large image and do not start a large VM on the "
        "current high-pressure host.",
        "Verify independent kernel, cgroup v2, PSI, zram-control, mkswap, "
        "swapon, swapoff, python3, cc and git inside the isolated environment.",
        "Create a managed work directory and environment manifest with "
        "scripts/r16_experiment_environment.py prepare --execute "
        "--owner-approved --inside-isolated-vm.",
        "Configure the dedicated zram device with "
        "scripts/r16_zram_lifecycle.py create --execute --owner-approved "
        "(or prepare --configure-zram) only inside the isolated environment.",
        "Configure the 1 GiB disk swap inside the isolated environment; "
        "record device, priority, size and kernel configuration.",
        "Run the read-only preflight and the R15/R16 fixture/effect harness; "
        "keep invalid samples and stop on any guard.",
        "Clean up only the managed work directory and destroy/stop the "
        "isolated environment after evidence is copied out.",
    ],
    "preflight_checks": [
        "isolated runtime present and usable (qemu/KVM or existing VM)",
        "existing VM image available; no large image download",
        "host MemAvailable >= 8 GiB and disk free >= 10 GiB",
        "host memory pressure not elevated",
        "inside isolated VM: independent kernel, cgroup v2, PSI, zram-control",
        "inside isolated VM: mkswap/swapon/swapoff/python3/cc/git present",
        "inside isolated VM: MemTotal >= 2 GiB and disk free >= 4 GiB",
    ],
    "stop_conditions": [
        "host MemAvailable < 512 MiB or PSI some avg10 > 10%",
        "VM zram failed reads/writes > 0 or zram unhealthy",
        "disk swap growth > 8 MiB/s or unexpected disk backend",
        "data integrity verification failure",
        "any host swap/ZRAM/cgroup configuration change",
        "resource budget exceeded or VM start fails",
        "owner approval missing or scope unclear",
    ],
    "owner_approval_required": [
        "allocating an isolated VM or physical machine (CPU/RAM/disk)",
        "running any real anonymous-page swap-out experiment",
        "any host swap/ZRAM configuration change (not part of this plan)",
        "stage 3 capacity expansion to 16 GiB representative workload",
    ],
    "no_side_effect_validation": [
        "plan/preflight/cleanup-without-execute only read files and binaries",
        "prepare without --execute/--owner-approved/--inside-isolated-vm "
        "refuses before creating a work directory",
        "no VM is started, no image is downloaded, no host setting is changed",
    ],
}


def _read_meminfo(root="/"):
    out = {}
    try:
        with open(os.path.join(root, "proc/meminfo"), encoding="ascii") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2 and parts[0].endswith(":"):
                    try:
                        out[parts[0][:-1]] = int(parts[1]) * 1024
                    except ValueError:
                        pass
    except OSError:
        pass
    return out


def _read_psi(root="/"):
    out = {}
    try:
        with open(os.path.join(root, "proc/pressure/memory"),
                  encoding="ascii") as fh:
            for line in fh:
                parts = line.split()
                if not parts:
                    continue
                for item in parts[1:]:
                    if "=" not in item:
                        continue
                    key, value = item.split("=", 1)
                    try:
                        out[f"{parts[0]}_{key}"] = float(value)
                    except ValueError:
                        pass
    except OSError:
        pass
    return out


def preflight(root="/"):
    base = r14.preflight()
    mem = _read_meminfo(root)
    psi = _read_psi(root)
    base["r16"] = {
        "read_only": True,
        "no_host_changes": True,
        "environment_ready": not base["blocked"],
        "blocked_reasons": list(base["reasons"]),
        "note": "R16 does not start a VM or download an image; an approved "
                "isolated environment is still required for formal runs",
    }
    base["host"]["mem_available_bytes"] = mem.get("MemAvailable",
                                                   base["host"].get(
                                                       "mem_available_bytes"))
    base["host"]["psi"] = psi or base["host"].get("psi")
    return base


def _check_tools(which_fn):
    names = ("mkswap", "swapon", "swapoff", "python3", "cc", "git")
    return {name: bool(which_fn(name)) for name in names}


def _disk_free(path, statvfs_fn):
    try:
        st = statvfs_fn(path)
        return st.f_bavail * st.f_frsize
    except OSError:
        return None


def check_environment(root, workdir, which_fn=None, statvfs_fn=None):
    which_fn = which_fn or shutil.which
    statvfs_fn = statvfs_fn or os.statvfs
    reasons = []
    mem = _read_meminfo(root)
    psi = _read_psi(root)
    mem_total = mem.get("MemTotal")
    mem_avail = mem.get("MemAvailable")
    if mem_total is None:
        reasons.append("meminfo_unreadable")
    elif mem_total < 2 * GIB:
        reasons.append("vm_mem_total_below_2gib")
    if mem_avail is None:
        reasons.append("mem_available_unreadable")
    elif mem_avail < 512 * MIB:
        reasons.append("vm_mem_available_below_512mib")
    if not psi:
        reasons.append("psi_unreadable")
    elif psi.get("some_avg10", 0.0) > 10.0:
        reasons.append("vm_psi_high")
    cgroup_v2 = os.path.exists(os.path.join(root, "sys/fs/cgroup/cgroup.controllers"))
    if not cgroup_v2:
        reasons.append("cgroup_v2_missing")
    zram_control = os.path.exists(
        os.path.join(root, "sys/class/zram-control/hot_add"))
    zram_block = os.path.isdir(os.path.join(root, "sys/block/zram0"))
    if not (zram_control or zram_block):
        reasons.append("zram_control_missing")
    tools = _check_tools(which_fn)
    missing_tools = [name for name, ok in tools.items() if not ok]
    if missing_tools:
        reasons.append("missing_tools:" + ",".join(missing_tools))
    disk_free = _disk_free(workdir, statvfs_fn)
    if disk_free is None:
        reasons.append("disk_free_unreadable")
    elif disk_free < 4 * GIB:
        reasons.append("vm_disk_free_below_4gib")
    return {
        "ok": not reasons,
        "reasons": reasons,
        "mem_total_bytes": mem_total,
        "mem_available_bytes": mem_avail,
        "psi": psi,
        "cgroup_v2": cgroup_v2,
        "zram_control": zram_control,
        "zram_block": zram_block,
        "tools": tools,
        "disk_free_bytes": disk_free,
        "kernel_release": os.uname().release,
    }


def _atomic_write_json(path, data):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)


def prepare_environment(root, dev_root, workdir, execute=False,
                        owner_approved=False, inside_isolated_vm=False,
                        configure_zram=False, device="zram1",
                        disksize=lc.DEFAULT_DISKSIZE,
                        algorithm=lc.DEFAULT_ALGORITHM,
                        priority=lc.DEFAULT_PRIORITY,
                        mem_limit=lc.DEFAULT_MEM_LIMIT,
                        mock_commands=False, state_file=None,
                        which_fn=None, statvfs_fn=None, runner=None):
    if not execute or not owner_approved:
        return {
            "ok": False,
            "refused": True,
            "reason": "execute_and_owner_approved_required",
            "side_effects": False,
        }
    if root == "/" and not inside_isolated_vm:
        return {
            "ok": False,
            "refused": True,
            "reason": "inside_isolated_vm_flag_required",
            "side_effects": False,
        }
    checks = check_environment(root, workdir, which_fn=which_fn,
                               statvfs_fn=statvfs_fn)
    if not checks["ok"]:
        return {
            "ok": False,
            "refused": True,
            "reason": "environment_checks_failed",
            "checks": checks,
            "side_effects": False,
        }
    os.makedirs(workdir, exist_ok=True)
    for sub in ("evidence", "fixtures", "state"):
        os.makedirs(os.path.join(workdir, sub), exist_ok=True)
    manifest = {
        "managed_by": MANAGED_BY,
        "workdir": os.path.abspath(workdir),
        "root": root,
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "plan": PLAN,
        "checks": checks,
        "configure_zram": bool(configure_zram),
        "zram_result": None,
    }
    zram_result = None
    if configure_zram:
        cfg = {
            "disksize": disksize,
            "algorithm": algorithm,
            "priority": priority,
            "mem_limit": mem_limit,
        }
        zram_result = lc.create_zram(
            root, dev_root, device, cfg, execute=True, owner_approved=True,
            mock_commands=mock_commands,
            state_file=state_file or os.path.join(workdir, "state",
                                                  "zram-state.json"),
            runner=runner)
        manifest["zram_result"] = zram_result
        if not zram_result.get("ok"):
            manifest["ok"] = False
            manifest["reason"] = "zram_configuration_failed"
            _atomic_write_json(os.path.join(workdir, MANIFEST_NAME), manifest)
            return {
                "ok": False,
                "refused": False,
                "reason": "zram_configuration_failed",
                "workdir": workdir,
                "checks": checks,
                "zram_result": zram_result,
                "side_effects": True,
            }
    manifest["ok"] = True
    _atomic_write_json(os.path.join(workdir, MANIFEST_NAME), manifest)
    return {
        "ok": True,
        "workdir": workdir,
        "manifest": os.path.join(workdir, MANIFEST_NAME),
        "checks": checks,
        "zram_result": zram_result,
        "side_effects": True,
    }


def cleanup_environment(workdir, execute=False, owner_approved=False):
    manifest_path = os.path.join(workdir, MANIFEST_NAME)
    try:
        with open(manifest_path, encoding="utf-8") as fh:
            manifest = json.load(fh)
    except (OSError, ValueError):
        return {
            "ok": False,
            "refused": True,
            "reason": "managed_manifest_missing",
            "side_effects": False,
        }
    if manifest.get("managed_by") != MANAGED_BY:
        return {
            "ok": False,
            "refused": True,
            "reason": "not_managed_by_r16",
            "side_effects": False,
        }
    if os.path.abspath(manifest.get("workdir", "")) != os.path.abspath(workdir):
        return {
            "ok": False,
            "refused": True,
            "reason": "manifest_workdir_mismatch",
            "side_effects": False,
        }
    if not execute or not owner_approved:
        return {
            "ok": False,
            "refused": True,
            "reason": "execute_and_owner_approved_required",
            "workdir": workdir,
            "would_remove": [MANIFEST_NAME, "evidence", "fixtures", "state"],
            "side_effects": False,
        }
    shutil.rmtree(workdir)
    return {
        "ok": True,
        "result": "removed",
        "workdir": workdir,
        "side_effects": True,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default="/")
    ap.add_argument("--dev-root", default="/dev")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("plan")
    p_pf = sub.add_parser("preflight")
    p_pf.add_argument("--out", default=None)
    p_prep = sub.add_parser("prepare")
    p_prep.add_argument("--workdir", required=True)
    p_prep.add_argument("--execute", action="store_true")
    p_prep.add_argument("--owner-approved", action="store_true")
    p_prep.add_argument("--inside-isolated-vm", action="store_true")
    p_prep.add_argument("--configure-zram", action="store_true")
    p_prep.add_argument("--device", default="zram1")
    p_prep.add_argument("--disksize", type=int, default=lc.DEFAULT_DISKSIZE)
    p_prep.add_argument("--algorithm", default=lc.DEFAULT_ALGORITHM)
    p_prep.add_argument("--priority", type=int, default=lc.DEFAULT_PRIORITY)
    p_prep.add_argument("--mem-limit", type=int, default=lc.DEFAULT_MEM_LIMIT)
    p_prep.add_argument("--mock-commands", action="store_true")
    p_prep.add_argument("--state-file", default=None)
    p_clean = sub.add_parser("cleanup")
    p_clean.add_argument("--workdir", required=True)
    p_clean.add_argument("--execute", action="store_true")
    p_clean.add_argument("--owner-approved", action="store_true")
    args = ap.parse_args(argv)

    if args.command == "plan":
        print(json.dumps({"read_only": True, "plan": PLAN}, indent=1,
                         sort_keys=True))
        return 0
    if args.command == "preflight":
        out = preflight(args.root)
        text = json.dumps(out, indent=1, sort_keys=True)
        if args.out:
            os.makedirs(os.path.dirname(os.path.abspath(args.out)),
                        exist_ok=True)
            with open(args.out, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")
        else:
            print(text)
        return 0
    if args.command == "prepare":
        out = prepare_environment(
            args.root, args.dev_root, args.workdir,
            execute=args.execute, owner_approved=args.owner_approved,
            inside_isolated_vm=args.inside_isolated_vm,
            configure_zram=args.configure_zram, device=args.device,
            disksize=args.disksize, algorithm=args.algorithm,
            priority=args.priority, mem_limit=args.mem_limit,
            mock_commands=args.mock_commands, state_file=args.state_file)
        print(json.dumps(out, indent=1, sort_keys=True))
        return 0 if out.get("ok") else 2
    if args.command == "cleanup":
        out = cleanup_environment(args.workdir, execute=args.execute,
                                  owner_approved=args.owner_approved)
        print(json.dumps(out, indent=1, sort_keys=True))
        return 0 if out.get("ok") else 2
    return 2


if __name__ == "__main__":
    sys.exit(main())
