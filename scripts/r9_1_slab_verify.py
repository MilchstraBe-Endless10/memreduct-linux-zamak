#!/usr/bin/env python3
"""R9.1 Task A / R9.2 forensic fix: real slab-reclaim verification through the
scope channel.

Fixture scope (app-r9-slab-<ts>.scope, user's own delegated cgroup — no
root): builds a tree of thousands of small files, then stats/reads all of
them, which charges dentry/inode slab to the scope's memory.stat
(slab_reclaimable). Then ONE balanced-clean write to the scope's own
memory.reclaim with the R9 scope-slab estimate (inactive_file +
slab_reclaimable x 50%).

Forensic requirements (R9.2):
  - compute the REAL SHA-256 of the fixture tree BEFORE the operation and
    re-compute it AFTER, comparing the two; never hard-code
    checksum_unchanged=True;
  - keep three separate snapshots: before_request, immediately_after_request
    and after_reread; never substitute the post-reread memory.current for
    the immediate post-request result;
  - record the actual os.write() return value / errno (e.g. EAGAIN) rather
    than assuming success;
  - preserve historical raw observations; this code only produces new
    measurements and does not retroactively validate old data.

Measured, separated exactly as required:
  requested   — bytes asked of memory.reclaim (actual write string recorded)
  write       — actual os.write() return / errno (e.g. EAGAIN)
  reclaimed   — scope memory.current BEFORE − IMMEDIATELY AFTER the request
  post-reread — before vs after the re-read pass, kept in its own field
  MemAvail Δ  — machine delta (explicitly NOT attributed to the software)

Also measured: dentry/inode REBUILD cost (re-read of the same tree before vs
after reclaim, wall time) and data integrity (SHA-256 of the whole tree
before/after — reclaiming slab must never damage data).
"""
import argparse
import errno
import hashlib
import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

PSI_GATE_CENTI = 1000
FILES = 20000
FILE_SIZE = 512


def meminfo(proc_root="/proc"):
    out = {}
    path = pathlib.Path(proc_root) / "meminfo"
    for line in path.read_text().splitlines():
        m = re.match(r"([\w()]+):\s+(\d+)", line)
        if m:
            out[m.group(1)] = int(m.group(2))
    return out


def psi_some_centi(proc_root="/proc"):
    path = pathlib.Path(proc_root) / "pressure" / "memory"
    try:
        text = path.read_text()
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("some"):
            for kv in line.split()[1:]:
                if "=" not in kv:
                    continue
                k, v = kv.split("=", 1)
                if k == "avg10":
                    return int(round(float(v) * 100))
    return None


def psi_avg300(proc_root="/proc"):
    path = pathlib.Path(proc_root) / "pressure" / "memory"
    try:
        text = path.read_text()
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("some"):
            for kv in line.split()[1:]:
                if "=" not in kv:
                    continue
                k, v = kv.split("=", 1)
                if k == "avg300":
                    return int(float(v) * 100)
    return None


def scope_stat(cgroup):
    stat = {}
    for line in (pathlib.Path(cgroup) / "memory.stat").read_text().splitlines():
        k, v = line.split()
        stat[k] = int(v)
    stat["_current"] = int((pathlib.Path(cgroup) / "memory.current").read_text())
    return stat


def read_snapshot(cgroup, proc_root="/proc"):
    """One complete, phase-timed snapshot: cgroup counters + machine
    MemAvailable/PSI from the same moment."""
    s = scope_stat(cgroup)
    mi = meminfo(proc_root)
    snap = {
        "memory_current": s["_current"],
        "slab_reclaimable": s.get("slab_reclaimable", 0),
        "inactive_file": s.get("inactive_file", 0),
        "file": s.get("file", 0),
        "mem_available_kib": mi.get("MemAvailable"),
        "psi_some_centi": psi_some_centi(proc_root),
        "t": time.time(),
    }
    return snap


def settle(proc_root="/proc"):
    t0 = time.time()
    while time.time() - t0 < 600:
        p = psi_avg300(proc_root)
        if p is not None and p <= PSI_GATE_CENTI:
            return p
        time.sleep(20)
    return None


BUILD_SOURCE = r'''
import os, sys
root = sys.argv[1]
files = int(sys.argv[2])
size = int(sys.argv[3])
os.makedirs(root, exist_ok=True)
data = (b"R9SLAB" * size)[:size]
for i in range(files):
    d = os.path.join(root, f"d{i % 100:03d}")
    if not os.path.isdir(d):
        os.mkdir(d)
    with open(os.path.join(d, f"f{i:06d}.bin"), "wb") as f:
        f.write(data)
print("BUILT", flush=True)
# populate dentry/inode cache charged to THIS scope
import time
t0 = time.perf_counter()
count = 0
for dirpath, dirnames, filenames in os.walk(root):
    for name in filenames:
        p = os.path.join(dirpath, name)
        os.stat(p)
        with open(p, "rb") as f:
            f.read(64)
        count += 1
dt = time.perf_counter() - t0
print(f"TOUCHED {count} {dt:.3f}", flush=True)
# stay alive: the scope must persist or its charged memory is released
import time
while True:
    time.sleep(5)
'''


def start_fixture(files, size, workdir):
    unit = "app-r9-slab-" + str(int(time.time()))
    src = BUILD_SOURCE
    root = os.path.join(workdir, "tree")
    proc = subprocess.Popen(
        ["systemd-run", "--user", "--scope", "-u", unit,
         "--setenv=MR9_ROOT=" + root,
         "--", sys.executable, "-c", src, root, str(files), str(size)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    touched = None
    t0 = time.time()
    while time.time() - t0 < 300:
        line = proc.stdout.readline().strip()
        if line.startswith("TOUCHED"):
            touched = line.split()[1:]
            break
    uid = os.geteuid()
    cgroup = (f"/sys/fs/cgroup/user.slice/user-{uid}.slice/"
              f"user@{uid}.service/app.slice/{unit}.scope")
    return {"proc": proc, "unit": unit, "cgroup": cgroup, "root": root,
            "touched": touched}


def checksum_tree(root):
    """Return a whole-tree SHA-256 plus file count and error status.

    The hash covers relative paths, entry types, file sizes and full file
    contents, so a modified, added, removed, truncated or non-regular entry
    changes the digest (and non-regular/unreadable entries also set ok=False).
    """
    root_path = pathlib.Path(root)
    h = hashlib.sha256()
    files = 0
    ok = True
    errors = []
    if not root_path.is_dir():
        return {"sha256": None, "files": 0, "ok": False,
                "errors": ["root is not a directory"]}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        rel_dir = os.path.relpath(dirpath, root)
        h.update(b"D" + rel_dir.encode("utf-8", "surrogateescape") + b"\0")
        for name in filenames:
            p = os.path.join(dirpath, name)
            rel = os.path.relpath(p, root)
            try:
                lst = os.lstat(p)
            except OSError as e:
                ok = False
                errors.append(f"{rel}: {e}")
                h.update(b"E" + rel.encode("utf-8", "surrogateescape") + b"\0")
                continue
            if not stat.S_ISREG(lst.st_mode):
                ok = False
                errors.append(f"{rel}: not a regular file")
                h.update(b"N" + rel.encode("utf-8", "surrogateescape") + b"\0")
                continue
            try:
                with open(p, "rb") as f:
                    data = f.read()
            except OSError as e:
                ok = False
                errors.append(f"{rel}: {e}")
                h.update(b"E" + rel.encode("utf-8", "surrogateescape") + b"\0")
                continue
            files += 1
            h.update(b"F" + rel.encode("utf-8", "surrogateescape") + b"\0")
            h.update(str(len(data)).encode("ascii") + b"\0")
            h.update(data)
            h.update(b"\0")
    return {"sha256": h.hexdigest(), "files": files, "ok": ok,
            "errors": errors}


def compare_integrity(before, after):
    unchanged = bool(
        before.get("ok") and after.get("ok") and
        before.get("sha256") is not None and
        before.get("sha256") == after.get("sha256") and
        before.get("files") == after.get("files"))
    return {
        "sha256_before": before.get("sha256"),
        "sha256_after": after.get("sha256"),
        "files_before": before.get("files", 0),
        "files_after": after.get("files", 0),
        "checksum_unchanged": unchanged,
        "tamper_detected": not unchanged,
        "errors_before": before.get("errors", []),
        "errors_after": after.get("errors", []),
    }


def write_reclaim(cgroup, requested_bytes):
    """Issue ONE os.write() to memory.reclaim and record its real return.

    A kernel refusal such as EAGAIN is a result to record, not an exception
    that hides the measurement. request_text is the exact byte string written.
    """
    path = pathlib.Path(cgroup) / "memory.reclaim"
    # cgroup v2 memory.reclaim accepts a byte count (optional parameters).
    text = f"{int(requested_bytes)} swappiness=0\n"
    data = text.encode("ascii")
    result = {
        "requested_bytes": int(requested_bytes),
        "request_text": text,
        "requested_bytes_written": len(data),
        "write_return": -1,
        "write_errno": 0,
        "write_error": None,
        "write_ok": False,
        "write_seconds": 0.0,
    }
    t0 = time.perf_counter()
    fd = None
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CLOEXEC)
        ret = os.write(fd, data)
        result["write_return"] = int(ret)
        result["write_ok"] = int(ret) == len(data)
        if not result["write_ok"]:
            result["write_error"] = "short-write"
    except OSError as e:
        result["write_return"] = -1
        result["write_errno"] = e.errno or 0
        result["write_error"] = errno.errorcode.get(
            e.errno, f"errno-{e.errno}" if e.errno else str(e))
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        result["write_seconds"] = round(time.perf_counter() - t0, 6)
    result["note"] = ("write_return is the actual os.write() return; "
                      "write_errno/write_error record e.g. EAGAIN; the "
                      "kernel does not report per-call reclaimed bytes")
    return result


def timed_reread(root):
    t0 = time.perf_counter()
    n = 0
    for dirpath, _, filenames in os.walk(root):
        for name in filenames:
            p = os.path.join(dirpath, name)
            os.stat(p)
            with open(p, "rb") as f:
                f.read(64)
            n += 1
    return round(time.perf_counter() - t0, 3), n


def measure(cgroup, root, proc_root="/proc", requested_bytes=None,
            settle_fn=None):
    """Run one measurement with explicit phase ordering.

    Order is recorded in report["sampling_order"]:
      settle -> checksum_before -> snapshot_before_request -> write_request ->
      snapshot_immediately_after_request -> reread_after_request ->
      checksum_after -> snapshot_after_reread
    """
    order = []
    settled = (settle_fn if settle_fn is not None else settle)()
    order.append("settle")
    if settled is None:
        raise RuntimeError("PSI never settled")

    checksum_before = checksum_tree(root)
    order.append("checksum_before")

    snapshot_before = read_snapshot(cgroup, proc_root)
    order.append("snapshot_before_request")

    if requested_bytes is None:
        cold = (snapshot_before.get("inactive_file", 0) +
                snapshot_before.get("slab_reclaimable", 0) // 2)
        requested_bytes = min(cold, 512 * 1024 * 1024)

    write_result = write_reclaim(cgroup, requested_bytes)
    order.append("write_request")

    # Immediate post-request snapshot BEFORE any re-read / checksum pass:
    # this is the only snapshot used for the "reclaimed" deltas.
    snapshot_immediate = read_snapshot(cgroup, proc_root)
    order.append("snapshot_immediately_after_request")

    cold_time, n_read2 = timed_reread(root)
    order.append("reread_after_request")

    checksum_after = checksum_tree(root)
    order.append("checksum_after")

    snapshot_reread = read_snapshot(cgroup, proc_root)
    order.append("snapshot_after_reread")

    def delta(a, b, key):
        av = a.get(key)
        bv = b.get(key)
        if av is None or bv is None:
            return None
        return av - bv

    report = {
        "psi_settled_centi": settled,
        "sampling_order": order,
        "snapshots": {
            "before_request": snapshot_before,
            "immediately_after_request": snapshot_immediate,
            "after_reread": snapshot_reread,
        },
        "request": write_result,
        "reclaimed": {
            "basis": "before_request - immediately_after_request",
            "scope_memory_current_delta_bytes":
                delta(snapshot_before, snapshot_immediate, "memory_current"),
            "scope_slab_delta_bytes":
                delta(snapshot_before, snapshot_immediate, "slab_reclaimable"),
            "scope_file_delta_bytes":
                delta(snapshot_before, snapshot_immediate, "file"),
            "mem_available_delta_kib":
                delta(snapshot_before, snapshot_immediate, "mem_available_kib"),
        },
        "post_reread_delta": {
            "basis": "before_request - after_reread (SEPARATE; never "
                     "substituted for the immediate result)",
            "scope_memory_current_delta_bytes":
                delta(snapshot_before, snapshot_reread, "memory_current"),
            "scope_slab_delta_bytes":
                delta(snapshot_before, snapshot_reread, "slab_reclaimable"),
            "scope_file_delta_bytes":
                delta(snapshot_before, snapshot_reread, "file"),
            "mem_available_delta_kib":
                delta(snapshot_before, snapshot_reread, "mem_available_kib"),
        },
        "integrity": compare_integrity(checksum_before, checksum_after),
        "rebuild_cost": {
            "touch_pass_seconds": None,  # filled by main from fixture output
            "post_reclaim_reread_seconds": cold_time,
            "files_reread": n_read2,
            "note": "the post-reclaim read rebuilds dentry/inode entries from "
                    "the (unchanged) directory tree; no data was touched by "
                    "the harness before the immediate reclaim deltas were taken",
        },
    }
    if not write_result["write_ok"]:
        report["slab_candidate_verdict"] = (
            "FAILED: write returned "
            + str(write_result["write_error"]) +
            " (no bytes accepted)")
    elif (report["reclaimed"]["scope_slab_delta_bytes"] or 0) > 0:
        report["slab_candidate_verdict"] = "VERIFIED"
    else:
        report["slab_candidate_verdict"] = (
            "FAILED: slab_reclaimable did not drop; scope-slab loses its "
            "default-candidate claim")
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--files", type=int, default=FILES)
    ap.add_argument("--size", type=int, default=FILE_SIZE)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    if args.dry_run:
        print("dry-run: fixture builds", args.files, "files; one write to"
              " scope memory.reclaim with inactive_file + slab_reclaimable/2;"
              " real SHA-256 before/after; separate before/immediate/reread"
              " snapshots; actual write return/EAGAIN recorded; no root,"
              " no PAGEOUT, no global drop_caches")
        return 0

    base = os.path.expanduser("~/.cache")
    os.makedirs(base, exist_ok=True)
    workdir = tempfile.mkdtemp(prefix="r9-slab-", dir=base)
    fx = start_fixture(args.files, args.size, workdir)
    ok = True
    try:
        print("fixture:", fx["unit"], "touched:", fx["touched"])
        time.sleep(2)
        report = measure(fx["cgroup"], fx["root"], "/proc",
                         settle_fn=settle)
        report["rebuild_cost"]["touch_pass_seconds"] = (
            fx["touched"][1] if fx["touched"] else None)
        print(json.dumps(report, indent=1, ensure_ascii=False))
        if args.out:
            pathlib.Path(args.out).write_text(
                json.dumps(report, indent=1, ensure_ascii=False))
        ok = (report["integrity"]["checksum_unchanged"] and
              report["request"]["write_ok"])
    finally:
        subprocess.run(["systemctl", "--user", "stop", fx["unit"]],
                       capture_output=True)
        shutil.rmtree(workdir, ignore_errors=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
