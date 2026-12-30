#!/usr/bin/env python3
"""R14 isolated-environment experiment plan / preflight / dry-run (historical archive).

Historical note: the old environment preconditions in this script are obsolete
and no longer block current validation.  Use r19c_effect_experiment.py for the
current real-host controlled mode.

The host has no suitable isolated Linux VM environment in R14 (no qemu/virsh,
no accessible container runtime, and the host is under memory pressure).
This script therefore only plans and probes read-only; it never starts a VM,
never creates a multi-GiB fixture, never writes a cgroup and never changes a
host swap/ZRAM setting.  A real isolated run requires an existing VM
environment, an approved resource budget and explicit Owner approval.
"""
import argparse
import json
import os
import pathlib
import shutil
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
MIB = 1024 * 1024
GIB = 1024 * MIB

PLAN = {
    "purpose": "verify swap-backend selection and cold-anon reclaim in a "
               "truly isolated Linux VM without changing the host",
    "scenarios": [
        "ZRAM-only swap (zram0 priority 100, no disk swap)",
        "ZRAM + disk swap coexistence (zram0 priority 100, disk swap priority 0)",
        "different swap priorities (zram higher/lower/equal)",
        "per-CPU swap cluster behavior (controlled swap activation order, "
        "single-CPU vs multi-CPU allocation)",
        "different cold anonymous capacities and compression ratios",
        "active reclaim (memory.reclaim) vs kernel natural reclaim",
    ],
    "controls": [
        "same VM image/kernel/config across arms",
        "randomized balanced block order; control arm with no reclaim",
        "no host swap/ZRAM/cgroup changes; all changes confined to VM",
    ],
    "resource_budget": {
        "vm_vcpu": 2,
        "vm_ram_mib": 2048,
        "vm_disk_gib": 4,
        "vm_zram_mib": 512,
        "vm_disk_swap_mib": 1024,
        "fixture_anon_mib": 64,
        "fixture_file_mib": 32,
        "host_min_mem_available_mib": 8192,
        "host_min_disk_free_gib": 10,
        "host_requirement": "KVM + qemu-system-x86_64 or an existing "
                            "isolated VM/container runtime with its own kernel",
    },
    "preflight_checks": [
        "isolated runtime present and usable",
        "existing VM image available (do not download a large image)",
        "host MemAvailable >= 8 GiB and disk free >= 10 GiB",
        "host memory pressure not elevated",
        "no host swap/ZRAM configuration change required",
    ],
    "stop_conditions": [
        "host MemAvailable < 512 MiB or PSI some avg10 > 10%",
        "VM zram failed reads/writes > 0 or zram unhealthy",
        "disk swap growth > 8 MiB/s or unexpected disk backend",
        "data integrity verification failure",
        "any host swap/ZRAM/cgroup configuration change",
        "resource budget exceeded or VM start fails",
    ],
    "no_side_effect_validation": [
        "--plan/--preflight/--dry-run only read files and binaries",
        "no VM is started, no fixture is created, no cgroup is written",
        "real --run requires an existing isolated environment, "
        "--owner-approved, and a separate approved resource budget",
    ],
    "owner_approval_required": [
        "allocating an isolated VM (CPU/RAM/disk)",
        "running any real anonymous-page swap-out experiment",
        "any host swap/ZRAM configuration change (not part of this plan)",
    ],
}


def read_meminfo():
    out = {}
    try:
        with open("/proc/meminfo", encoding="ascii") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2 and parts[0].endswith(":"):
                    try:
                        out[parts[0][:-1]] = int(parts[1]) * 1024
                    except ValueError:
                        pass
    except OSError:
        pass
    return out


def read_psi():
    out = {}
    try:
        with open("/proc/pressure/memory", encoding="ascii") as f:
            for line in f:
                parts = line.split()
                if parts:
                    for p in parts[1:]:
                        if "=" in p:
                            k, v = p.split("=", 1)
                            try:
                                out[f"{parts[0]}_{k}"] = float(v)
                            except ValueError:
                                pass
    except OSError:
        pass
    return out


def disk_free_bytes(path="/"):
    try:
        st = os.statvfs(path)
        return st.f_bavail * st.f_frsize
    except OSError:
        return None


def existing_images():
    """Count common VM image files without recording private paths."""
    dirs = [
        "/var/lib/libvirt/images",
        os.path.expanduser("~/.local/share/libvirt/images"),
        os.path.expanduser("~/VMs"),
    ]
    count = 0
    for d in dirs:
        if not os.path.isdir(d):
            continue
        try:
            for name in os.listdir(d):
                if name.endswith((".qcow2", ".img", ".raw", ".iso")):
                    count += 1
        except OSError:
            pass
    return count


def preflight():
    mem = read_meminfo()
    psi = read_psi()
    mem_avail = mem.get("MemAvailable")
    disk_free = disk_free_bytes("/")
    bins = {b: bool(shutil.which(b)) for b in (
        "qemu-system-x86_64", "qemu-img", "virsh", "virt-install",
        "docker", "podman", "systemd-nspawn", "lxc-start", "incus",
        "multipass", "vagrant", "limactl", "firecracker",
        "cloud-hypervisor", "unshare", "bwrap")}
    kvm = os.path.exists("/dev/kvm")
    docker_socket = os.path.exists("/var/run/docker.sock")
    images = existing_images()
    reasons = []
    if not (bins["qemu-system-x86_64"] and kvm):
        reasons.append("no_qemu_kvm")
    if not (bins["virsh"] or bins["virt-install"]):
        reasons.append("no_libvirt")
    if not (bins["docker"] and docker_socket and os.access(
            "/var/run/docker.sock", os.R_OK | os.W_OK)):
        reasons.append("no_accessible_container_runtime")
    if not (bins["podman"] or bins["incus"] or bins["lxc-start"]):
        reasons.append("no_other_vm_runtime")
    if images == 0:
        reasons.append("no_existing_vm_image")
    if mem_avail is None or mem_avail < 8 * GIB:
        reasons.append("host_mem_available_below_8gib")
    if disk_free is None or disk_free < 10 * GIB:
        reasons.append("host_disk_free_below_10gib")
    if psi.get("some_avg10", 0.0) > 10.0:
        reasons.append("host_psi_high")
    # systemd-nspawn/unshare/bwrap share the host kernel and swap; they
    # cannot verify swap backend selection or per-CPU swap clusters.
    caveats = ["namespaces_share_host_kernel_and_swap"]
    return {
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "read_only": True,
        "blocked": bool(reasons),
        "reasons": reasons,
        "caveats": caveats,
        "host": {
            "kernel_release": os.uname().release,
            "mem_total_bytes": mem.get("MemTotal"),
            "mem_available_bytes": mem_avail,
            "disk_free_bytes": disk_free,
            "cpu_count": os.cpu_count(),
            "psi": psi,
        },
        "environment": {
            "binaries": bins,
            "kvm_device": kvm,
            "docker_socket_present": docker_socket,
            "existing_vm_image_count": images,
            "namespaces_share_host_kernel": True,
        },
        "note": "No VM was started and no host setting was changed. "
                "systemd-nspawn/unshare/bwrap share the host kernel and swap "
                "and are not sufficient for swap-backend experiments.",
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--preflight", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--owner-approved", action="store_true")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    if args.plan:
        print(json.dumps({"read_only": True, "plan": PLAN}, indent=1))
        return 0
    if args.preflight:
        pf = preflight()
        text = json.dumps(pf, indent=1)
        if args.out:
            os.makedirs(os.path.dirname(args.out), exist_ok=True)
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(text + "\n")
            print("wrote", args.out, file=sys.stderr)
        else:
            print(text)
        return 0
    if args.run:
        if not args.owner_approved:
            print("refusing to run: isolated experiment requires "
                  "--owner-approved and an approved resource budget",
                  file=sys.stderr)
            return 2
        pf = preflight()
        if pf["blocked"]:
            print(json.dumps({
                "refused": True,
                "reason": "isolated_environment_blocked",
                "preflight": pf,
                "note": "no VM started; no host setting changed",
            }, indent=1), file=sys.stderr)
            return 2
        print("refusing to run: R14 only provides the plan/preflight; a real "
              "isolated VM run needs a separate approved execution step",
              file=sys.stderr)
        return 2
    pf = preflight()
    print(json.dumps({
        "dry_run": True,
        "read_only": True,
        "plan": PLAN,
        "preflight": pf,
        "would_run": False,
        "note": "no VM started, no fixture created, no cgroup written; "
                "real execution requires an existing isolated environment, "
                "an approved resource budget and --run --owner-approved",
    }, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
