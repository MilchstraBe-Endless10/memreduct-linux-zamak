#!/usr/bin/env python3
"""R16 safe zram lifecycle tool (mock/sandbox tested).

This tool is the audited replacement for the one-off R15 root scripts.  It
never runs automatically: every mutating command requires both ``--execute``
and ``--owner-approved``.  It validates device identity, refuses conflicts,
keeps repeated runs idempotent, records structured state, and stops on the
first failed step without silently continuing or forcing a swapoff.

The host zram1 is frozen by R16 policy; this script is verified only against
fixture trees and a mock command runner in tests.  No test or R16 command
runs it against the real host.
"""
import argparse
import json
import os
import pathlib
import stat
import subprocess
import sys
import time

MIB = 1024 * 1024
GIB = 1024 * MIB
DEFAULT_DEVICE = "zram1"
DEFAULT_DISKSIZE = 1 * GIB
DEFAULT_ALGORITHM = "zstd"
DEFAULT_PRIORITY = 200
DEFAULT_MEM_LIMIT = 512 * MIB
DEFAULT_RESERVE = 256 * MIB
MAX_MEM_LIMIT = 512 * MIB
RESTORE_HEADROOM = 512 * MIB
PSI_MAX_AVG10 = 10.0
MIN_MEM_AVAILABLE = 512 * MIB


def _read_text(path):
    try:
        with open(path, encoding="ascii") as fh:
            return fh.read()
    except OSError:
        return None


def _read_u64(path):
    text = _read_text(path)
    if text is None:
        return None
    try:
        return int(text.strip().split()[0])
    except (ValueError, IndexError):
        return None


def _write_text(path, value):
    with open(path, "w", encoding="ascii") as fh:
        fh.write(str(value) + "\n")


def read_meminfo(root="/"):
    out = {}
    text = _read_text(os.path.join(root, "proc/meminfo"))
    if text is None:
        return out
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].endswith(":"):
            try:
                out[parts[0][:-1]] = int(parts[1]) * 1024
            except ValueError:
                pass
    return out


def read_psi(root="/"):
    out = {}
    text = _read_text(os.path.join(root, "proc/pressure/memory"))
    if text is None:
        return out
    for line in text.splitlines():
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
    return out


def read_swaps(root="/"):
    text = _read_text(os.path.join(root, "proc/swaps"))
    if text is None:
        return None
    rows = []
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 5:
            continue
        try:
            rows.append({
                "name": parts[0],
                "type": parts[1],
                "size_kb": int(parts[2]),
                "used_kb": int(parts[3]),
                "priority": int(parts[4]),
            })
        except ValueError:
            continue
    return rows


def parse_mm_stat(text):
    if not text:
        return {}
    parts = text.strip().split()
    if len(parts) < 4:
        return {}
    keys = ("orig", "compr", "used", "limit", "max_used", "same_pages",
            "pages_compacted", "huge_pages", "huge_pages_since")
    out = {}
    for key, raw in zip(keys, parts):
        try:
            out[key] = int(raw)
        except ValueError:
            out[key] = None
    return out


def parse_io_stat(text):
    if not text:
        return {}
    parts = text.strip().split()
    keys = ("failed_reads", "failed_writes", "invalid_io", "notify_free")
    out = {}
    for key, raw in zip(keys, parts):
        try:
            out[key] = int(raw)
        except ValueError:
            out[key] = None
    return out


def selected_algorithm(text):
    if not text:
        return None
    for token in text.strip().split():
        if token.startswith("[") and token.endswith("]"):
            return token[1:-1]
    return text.strip().split()[0] if text.strip() else None


def read_zram_status(root, name):
    base = os.path.join(root, "sys/block", name)
    present = os.path.isdir(base)
    disksize = _read_u64(os.path.join(base, "disksize")) if present else None
    algo = selected_algorithm(_read_text(os.path.join(base, "comp_algorithm")))
    mm = parse_mm_stat(_read_text(os.path.join(base, "mm_stat")))
    io = parse_io_stat(_read_text(os.path.join(base, "io_stat")))
    sysfs_dev = (_read_text(os.path.join(base, "dev")) or "").strip() or None
    swaps = read_swaps(root)
    swap_entry = None
    if swaps is not None:
        for row in swaps:
            if row["name"] == f"/dev/{name}":
                swap_entry = row
                break
    used = mm.get("used")
    limit = mm.get("limit")
    room_after_reserve = None
    if used is not None and limit is not None:
        room_after_reserve = limit - used - DEFAULT_RESERVE
    physical_ratio = None
    if mm.get("orig") and used:
        physical_ratio = mm["orig"] / used
    slots_centi = None
    if swap_entry and swap_entry["size_kb"] > 0:
        slots_centi = min(10000, swap_entry["used_kb"] * 10000
                          // swap_entry["size_kb"])
    io_healthy = None
    if present and io:
        io_healthy = (io.get("failed_reads") == 0
                      and io.get("failed_writes") == 0)
    capacity_ok = None
    if room_after_reserve is not None:
        capacity_ok = room_after_reserve > 0
    healthy = None
    if io_healthy is not None and capacity_ok is not None:
        healthy = io_healthy and capacity_ok
    return {
        "name": name,
        "present": present,
        "sysfs_dev": sysfs_dev,
        "disksize": disksize,
        "algorithm": algo,
        "mm_stat": mm,
        "io_stat": io,
        "active": swap_entry is not None,
        "swap_entry": swap_entry,
        "room_after_reserve_bytes": room_after_reserve,
        "physical_ratio_orig_to_used": physical_ratio,
        "slots_used_centi": slots_centi,
        "io_healthy": io_healthy,
        "capacity_ok": capacity_ok,
        "healthy": healthy,
    }


def list_zram_devices(root):
    base = os.path.join(root, "sys/block")
    names = []
    try:
        for entry in os.listdir(base):
            if entry.startswith("zram") and entry[4:].isdigit():
                names.append(entry)
    except OSError:
        pass
    return sorted(names, key=lambda n: int(n[4:]))


def _parse_major_minor(text):
    if not text or ":" not in text:
        return None
    try:
        major, minor = text.strip().split(":", 1)
        return int(major), int(minor)
    except ValueError:
        return None


def check_device_identity(root, dev_root, name, expected_major_minor=None):
    reasons = []
    if not name.startswith("zram") or not name[4:].isdigit():
        reasons.append("invalid_device_name")
    if name == "zram0":
        reasons.append("zram0_is_protected_system_device")
    sysfs = os.path.join(root, "sys/block", name)
    sysfs_dev = (_read_text(os.path.join(sysfs, "dev")) or "").strip() or None
    mm = _parse_major_minor(sysfs_dev)
    if not os.path.isdir(sysfs):
        reasons.append("sysfs_device_missing")
    if mm is None:
        reasons.append("sysfs_dev_unreadable")
    if expected_major_minor:
        exp = _parse_major_minor(expected_major_minor)
        if exp is None or mm != exp:
            reasons.append("sysfs_dev_mismatch")
    dev_node = os.path.join(dev_root, name)
    node_exists = os.path.exists(dev_node)
    if not node_exists:
        reasons.append("dev_node_missing")
    node_major_minor = None
    if node_exists:
        try:
            st = os.stat(dev_node)
            node_major_minor = (os.major(st.st_rdev), os.minor(st.st_rdev))
            if root == "/" and not stat.S_ISBLK(st.st_mode):
                reasons.append("dev_node_not_block_device")
            elif root == "/" and mm is not None and node_major_minor != mm:
                reasons.append("dev_node_major_minor_mismatch")
        except OSError:
            reasons.append("dev_node_stat_failed")
    return {
        "ok": not reasons,
        "reasons": reasons,
        "name": name,
        "sysfs_dev": sysfs_dev,
        "sysfs_major_minor": mm,
        "dev_node": dev_node,
        "dev_node_exists": node_exists,
        "dev_node_major_minor": node_major_minor,
    }


def _config_matches(status, config):
    mm = status.get("mm_stat") or {}
    swap = status.get("swap_entry") or {}
    return (
        status.get("disksize") == config["disksize"]
        and status.get("algorithm") == config["algorithm"]
        and mm.get("limit") == config["mem_limit"]
        and swap.get("priority") == config["priority"]
    )


def check_conflicts(root, name, config):
    reasons = []
    status = read_zram_status(root, name)
    swaps = read_swaps(root)
    if swaps is None:
        reasons.append("swaps_unreadable")
        swaps = []
    if status["active"]:
        if _config_matches(status, config):
            action = "already_configured"
        else:
            action = "refuse"
            reasons.append("active_config_mismatch")
            if status.get("disksize") != config["disksize"]:
                reasons.append("disksize_mismatch")
            if status.get("algorithm") != config["algorithm"]:
                reasons.append("algorithm_mismatch")
            if (status.get("mm_stat") or {}).get("limit") != config["mem_limit"]:
                reasons.append("mem_limit_mismatch")
            if (status.get("swap_entry") or {}).get("priority") != config["priority"]:
                reasons.append("priority_mismatch")
    elif status["present"]:
        mm = status.get("mm_stat") or {}
        dirty = (status.get("disksize") not in (None, 0)
                 or mm.get("orig") not in (None, 0)
                 or mm.get("used") not in (None, 0))
        if dirty:
            action = "refuse"
            reasons.append("inactive_device_dirty")
        else:
            action = "configure_inactive"
    else:
        hot_add = os.path.join(root, "sys/class/zram-control/hot_add")
        if not os.path.exists(hot_add):
            action = "refuse"
            reasons.append("hot_add_control_missing")
        else:
            action = "hot_add_and_configure"
    for row in swaps:
        if row["name"] == f"/dev/{name}":
            continue
        if row["priority"] == config["priority"]:
            reasons.append("priority_conflict")
            break
    return {
        "ok": not reasons,
        "reasons": reasons,
        "action": action if not reasons else "refuse",
        "status": status,
    }


def _resource_snapshot(root):
    mem = read_meminfo(root)
    psi = read_psi(root)
    return {
        "mem_available_bytes": mem.get("MemAvailable"),
        "mem_total_bytes": mem.get("MemTotal"),
        "psi_some_avg10": psi.get("some_avg10"),
    }


def preflight_create(root, dev_root, name, config):
    reasons = []
    conflicts = check_conflicts(root, name, config)
    if not conflicts["ok"]:
        reasons.extend(conflicts["reasons"])
    identity = check_device_identity(root, dev_root, name)
    if conflicts["action"] == "hot_add_and_configure":
        # The device does not exist yet; identity is verified after hot_add.
        pending = {"sysfs_device_missing", "sysfs_dev_unreadable",
                   "dev_node_missing"}
        identity["reasons"] = [r for r in identity["reasons"]
                               if r not in pending]
        identity["ok"] = not identity["reasons"]
        identity["pending_hot_add"] = True
    if not identity["ok"]:
        reasons.extend(identity["reasons"])
    resources = _resource_snapshot(root)
    if resources["mem_available_bytes"] is None:
        reasons.append("meminfo_unreadable")
    elif resources["mem_available_bytes"] < MIN_MEM_AVAILABLE:
        reasons.append("mem_available_below_floor")
    if resources["psi_some_avg10"] is None:
        reasons.append("psi_unreadable")
    elif resources["psi_some_avg10"] > PSI_MAX_AVG10:
        reasons.append("psi_high")
    return {
        "ok": not reasons,
        "reasons": reasons,
        "action": conflicts["action"] if conflicts["ok"] else "refuse",
        "identity": identity,
        "conflicts": conflicts,
        "resources": resources,
    }


def _atomic_write_json(path, data):
    if not path:
        return
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)


def _run_command(args, mock_commands=False, mock_log=None):
    if mock_commands:
        if mock_log is not None:
            mock_log.append(list(args))
        return {"rc": 0, "stdout": "", "stderr": "", "mock": True}
    try:
        proc = subprocess.run(args, capture_output=True, text=True,
                              timeout=60)
        return {"rc": proc.returncode, "stdout": proc.stdout,
                "stderr": proc.stderr, "mock": False}
    except OSError as exc:
        return {"rc": 127, "stdout": "", "stderr": str(exc),
                "mock": False}


def _record_state(state_file, payload):
    payload = dict(payload)
    payload.setdefault("generated_utc", time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    _atomic_write_json(state_file, payload)
    return payload


def create_zram(root, dev_root, name, config, execute=False,
                owner_approved=False, mock_commands=False, state_file=None,
                runner=None):
    if not execute or not owner_approved:
        return {
            "ok": False,
            "refused": True,
            "reason": "execute_and_owner_approved_required",
            "side_effects": False,
        }
    pre = preflight_create(root, dev_root, name, config)
    base = {
        "command": "create",
        "device": name,
        "config": config,
        "preflight": pre,
    }
    if not pre["ok"]:
        out = dict(base, ok=False, refused=True, reason="preflight_failed",
                   side_effects=False)
        _record_state(state_file, out)
        return out
    if pre["action"] == "already_configured":
        out = dict(base, ok=True, result="already_configured",
                   side_effects=False)
        _record_state(state_file, out)
        return out

    steps = []
    mock_log = []
    run = runner or (lambda args: _run_command(
        args, mock_commands=mock_commands, mock_log=mock_log))

    def fail(step, error):
        out = dict(base, ok=False, result="failed", failed_step=step,
                   error=error, steps=steps,
                   partial_state=read_zram_status(root, name),
                   recovery_required=True,
                   safe_to_auto_rollback=False,
                   note="stopped on first failure; no swapoff or reset was "
                        "attempted; inspect partial_state before recovery")
        _record_state(state_file, out)
        return out

    if pre["action"] == "hot_add_and_configure":
        hot_add = os.path.join(root, "sys/class/zram-control/hot_add")
        try:
            _write_text(hot_add, 1)
            new_id = (_read_text(hot_add) or "").strip()
        except OSError as exc:
            return fail("hot_add", str(exc))
        steps.append({"step": "hot_add", "new_id": new_id})
        if new_id != name[4:]:
            return fail("hot_add_identity",
                        f"hot_add returned {new_id!r}, expected {name[4:]!r}")
        identity = check_device_identity(root, dev_root, name)
        if not identity["ok"]:
            return fail("post_hot_add_identity", identity["reasons"])

    base_dir = os.path.join(root, "sys/block", name)
    writes = (
        ("disksize", config["disksize"]),
        ("comp_algorithm", config["algorithm"]),
        ("mem_limit", config["mem_limit"]),
    )
    for key, value in writes:
        path = os.path.join(base_dir, key)
        try:
            _write_text(path, value)
        except OSError as exc:
            return fail(f"write_{key}", str(exc))
        steps.append({"step": f"write_{key}", "value": value})
    readback = read_zram_status(root, name)
    if readback.get("disksize") != config["disksize"]:
        return fail("verify_disksize", readback.get("disksize"))
    if readback.get("algorithm") != config["algorithm"]:
        return fail("verify_algorithm", readback.get("algorithm"))
    if (readback.get("mm_stat") or {}).get("limit") != config["mem_limit"]:
        return fail("verify_mem_limit",
                    (readback.get("mm_stat") or {}).get("limit"))

    dev_path = os.path.join(dev_root, name)
    for cmd in (["mkswap", dev_path],
                ["swapon", "-p", str(config["priority"]), dev_path]):
        res = run(cmd)
        steps.append({"step": cmd[0], "cmd": cmd, "rc": res["rc"]})
        if res["rc"] != 0:
            return fail(cmd[0], res.get("stderr") or res.get("rc"))

    final = read_zram_status(root, name)
    if not final["active"]:
        return fail("verify_swapon", "device not present in /proc/swaps")
    if (final.get("swap_entry") or {}).get("priority") != config["priority"]:
        return fail("verify_priority",
                    (final.get("swap_entry") or {}).get("priority"))
    out = dict(base, ok=True, result="configured", steps=steps,
               mock_commands=mock_commands, mock_log=mock_log,
               final_status=final, side_effects=True)
    _record_state(state_file, out)
    return out


def set_limit(root, dev_root, name, target_bytes, execute=False,
              owner_approved=False, allow_increase=False, mock_commands=False,
              state_file=None, max_bytes=MAX_MEM_LIMIT):
    if not execute or not owner_approved:
        return {
            "ok": False,
            "refused": True,
            "reason": "execute_and_owner_approved_required",
            "side_effects": False,
        }
    reasons = []
    if target_bytes <= 0:
        reasons.append("invalid_target_bytes")
    if target_bytes > max_bytes:
        reasons.append("limit_exceeds_cap")
    identity = check_device_identity(root, dev_root, name)
    if not identity["ok"]:
        reasons.extend(identity["reasons"])
    status = read_zram_status(root, name)
    if not status["active"]:
        reasons.append("device_not_active")
    current = (status.get("mm_stat") or {}).get("limit")
    if current is None:
        reasons.append("mem_limit_unreadable")
    elif target_bytes > current and not allow_increase:
        reasons.append("increase_not_authorized")
    base = {
        "command": "set-limit",
        "device": name,
        "target_bytes": target_bytes,
        "current_bytes": current,
        "identity": identity,
        "status": status,
    }
    if reasons:
        out = dict(base, ok=False, refused=True, reasons=reasons,
                   side_effects=False)
        _record_state(state_file, out)
        return out
    if current == target_bytes:
        out = dict(base, ok=True, result="already_set", side_effects=False)
        _record_state(state_file, out)
        return out
    path = os.path.join(root, "sys/block", name, "mem_limit")
    try:
        _write_text(path, target_bytes)
    except OSError as exc:
        out = dict(base, ok=False, result="failed", failed_step="write_mem_limit",
                   error=str(exc), recovery_required=True,
                   safe_to_auto_rollback=False, side_effects=True)
        _record_state(state_file, out)
        return out
    after = read_zram_status(root, name)
    if (after.get("mm_stat") or {}).get("limit") != target_bytes:
        out = dict(base, ok=False, result="failed",
                   failed_step="verify_mem_limit",
                   readback=(after.get("mm_stat") or {}).get("limit"),
                   recovery_required=True, safe_to_auto_rollback=False,
                   side_effects=True)
        _record_state(state_file, out)
        return out
    out = dict(base, ok=True, result="limit_set", final_status=after,
               side_effects=True)
    _record_state(state_file, out)
    return out


def restore_preflight(root, dev_root, name, headroom=RESTORE_HEADROOM,
                      experiment_marker=None):
    reasons = []
    identity = check_device_identity(root, dev_root, name)
    if not identity["ok"]:
        reasons.extend(identity["reasons"])
    status = read_zram_status(root, name)
    if not status["active"]:
        reasons.append("device_not_active")
    if status.get("io_healthy") is None:
        reasons.append("zram_io_unreadable")
    elif status.get("io_healthy") is False:
        reasons.append("zram_io_unhealthy")
    resources = _resource_snapshot(root)
    used = (status.get("mm_stat") or {}).get("used")
    required = None
    if used is None:
        reasons.append("zram_used_unreadable")
    else:
        required = used + headroom
        avail = resources.get("mem_available_bytes")
        if avail is None:
            reasons.append("meminfo_unreadable")
        elif avail < required:
            reasons.append("mem_available_below_used_plus_headroom")
    psi = resources.get("psi_some_avg10")
    if psi is None:
        reasons.append("psi_unreadable")
    elif psi > PSI_MAX_AVG10:
        reasons.append("psi_high")
    if experiment_marker and os.path.exists(experiment_marker):
        reasons.append("experiment_marker_present")
    return {
        "ok": not reasons,
        "safe_to_restore": not reasons,
        "reasons": reasons,
        "identity": identity,
        "status": status,
        "resources": resources,
        "required_mem_available_bytes": required,
        "headroom_bytes": headroom,
        "note": "read-only preflight; this tool never executes swapoff",
    }


def status_report(root, dev_root, name):
    return {
        "read_only": True,
        "device": name,
        "identity": check_device_identity(root, dev_root, name),
        "status": read_zram_status(root, name),
        "zram_devices": [read_zram_status(root, n)
                         for n in list_zram_devices(root)],
        "swaps": read_swaps(root),
        "resources": _resource_snapshot(root),
    }


def _config_from_args(args):
    return {
        "disksize": args.disksize,
        "algorithm": args.algorithm,
        "priority": args.priority,
        "mem_limit": args.mem_limit,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default="/", help="fixture root for mock tests")
    ap.add_argument("--dev-root", default="/dev", help="device node root")
    ap.add_argument("--device", default=DEFAULT_DEVICE)
    ap.add_argument("--state-file", default=None)
    ap.add_argument("--mock-commands", action="store_true",
                    help="record commands instead of executing them")
    sub = ap.add_subparsers(dest="command", required=True)

    sub.add_parser("status")
    sub.add_parser("preflight-create")
    p_create = sub.add_parser("create")
    p_create.add_argument("--disksize", type=int, default=DEFAULT_DISKSIZE)
    p_create.add_argument("--algorithm", default=DEFAULT_ALGORITHM)
    p_create.add_argument("--priority", type=int, default=DEFAULT_PRIORITY)
    p_create.add_argument("--mem-limit", type=int, default=DEFAULT_MEM_LIMIT)
    p_create.add_argument("--execute", action="store_true")
    p_create.add_argument("--owner-approved", action="store_true")
    p_set = sub.add_parser("set-limit")
    p_set.add_argument("--bytes", type=int, required=True)
    p_set.add_argument("--execute", action="store_true")
    p_set.add_argument("--owner-approved", action="store_true")
    p_set.add_argument("--allow-increase", action="store_true")
    p_restore = sub.add_parser("restore-preflight")
    p_restore.add_argument("--headroom", type=int, default=RESTORE_HEADROOM)
    p_restore.add_argument("--experiment-marker", default=None)
    args = ap.parse_args(argv)

    if args.command == "status":
        out = status_report(args.root, args.dev_root, args.device)
        print(json.dumps(out, indent=1, sort_keys=True))
        return 0
    if args.command == "preflight-create":
        cfg = _config_from_args(args)
        out = preflight_create(args.root, args.dev_root, args.device, cfg)
        print(json.dumps(out, indent=1, sort_keys=True))
        return 0 if out["ok"] else 2
    if args.command == "create":
        cfg = _config_from_args(args)
        out = create_zram(
            args.root, args.dev_root, args.device, cfg,
            execute=args.execute, owner_approved=args.owner_approved,
            mock_commands=args.mock_commands, state_file=args.state_file)
        print(json.dumps(out, indent=1, sort_keys=True))
        return 0 if out.get("ok") else 2
    if args.command == "set-limit":
        out = set_limit(
            args.root, args.dev_root, args.device, args.bytes,
            execute=args.execute, owner_approved=args.owner_approved,
            allow_increase=args.allow_increase,
            mock_commands=args.mock_commands, state_file=args.state_file)
        print(json.dumps(out, indent=1, sort_keys=True))
        return 0 if out.get("ok") else 2
    if args.command == "restore-preflight":
        out = restore_preflight(
            args.root, args.dev_root, args.device,
            headroom=args.headroom,
            experiment_marker=args.experiment_marker)
        print(json.dumps(out, indent=1, sort_keys=True))
        return 0 if out["ok"] else 2
    return 2


if __name__ == "__main__":
    sys.exit(main())
