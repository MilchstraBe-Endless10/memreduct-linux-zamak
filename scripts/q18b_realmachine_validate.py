#!/usr/bin/env python3
"""Q18-B real-machine validation driver (t15).

Runs the product's own policy chain (mr_bal_bridge_policy_plan / run_batch /
continue) against the REAL session cgroup discovered from /proc/self/cgroup -
no mock, no session-root override, no /proc/sys writes, no drop_caches, no
swap operations, no process kills. The only kernel write is memory.reclaim on
the user's own session scope through the product executor, which is the
product path this validation exists to exercise.

Phases, all wall-clock stamped:
  1. zero-write control window (30 s) - natural drift baseline
  2. capacity ledger + budget gate reading (q18/a mirror, host = /)
  3. policy round: plan -> [run_batch -> continue]* until the policy stops
  4. t+30 and t+300 settled samples
Every sample records MemAvailable, PSI some/full avg10, pswpin/pswpout deltas,
zram data/compr/used, and the session cgroup's own file/anon counters.
"""
import ctypes
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NATIVE = os.path.join(ROOT, "native")
# The capacity-ledger mirror compiles from this repo's own native/ since the
# Q18 integration merged it; Q18A_NATIVE remains an override for the old
# cross-worktree usage (pointing at a separate q18/a checkout).
CAP_NATIVE = os.environ.get("Q18A_NATIVE", NATIVE)
MIB = 1024 * 1024

BRIDGE_SOURCES = [
    "balance_bridge.c", "balance_gui.c", "balance_exec.c",
    "balance_snapshot.c", "balance_plan.c", "balance_reclaim.c",
    "balance_policy.c",
]

LOG = []


def log(msg):
    stamp = time.strftime("%H:%M:%S")
    line = "[%s] %s" % (stamp, msg)
    LOG.append(line)
    print(line, flush=True)


# ---------------------------------------------------------------- telemetry

def read_meminfo():
    out = {}
    with open("/proc/meminfo") as fh:
        for line in fh:
            key, _, rest = line.partition(":")
            out[key] = int(rest.strip().split()[0])  # kB
    return out


def read_psi():
    some = full = None
    with open("/proc/pressure/memory") as fh:
        for line in fh:
            if line.startswith("some "):
                for tok in line.split():
                    if tok.startswith("avg10="):
                        some = float(tok[6:])
            elif line.startswith("full "):
                for tok in line.split():
                    if tok.startswith("avg10="):
                        full = float(tok[6:])
    return some, full


def read_vmstat():
    out = {}
    with open("/proc/vmstat") as fh:
        for line in fh:
            k, _, v = line.partition(" ")
            out[k] = int(v)
    return out


def read_zram():
    # mm_stat: orig_data_size compr_data_size mem_used_total ...
    try:
        with open("/sys/block/zram0/mm_stat") as fh:
            parts = fh.read().split()
        return dict(orig=int(parts[0]), compr=int(parts[1]), used=int(parts[2]))
    except OSError:
        return dict(orig=-1, compr=-1, used=-1)


def session_root():
    with open("/proc/self/cgroup") as fh:
        for line in fh:
            if line.startswith("0::"):
                rel = line[3:].strip()
                at = rel.find("/user@")
                dot = rel.find(".service")
                if at >= 0 and dot > at:
                    return "/sys/fs/cgroup" + rel[: dot + len(".service")]
    return None


def read_session_scope(root):
    """file/anon bytes from the session cgroup's own memory.stat."""
    stat = {}
    try:
        with open(os.path.join(root, "memory.stat")) as fh:
            for line in fh:
                k, _, v = line.partition(" ")
                stat[k] = int(v)
    except OSError:
        return None
    # cgroup v2 memory.stat values are BYTES (kernel cgroup-v2 docs).
    return stat


def snapshot(tag, pswpin0=0, pswpout0=0, session0=None):
    mi = read_meminfo()
    some, full = read_psi()
    vs = read_vmstat()
    zr = read_zram()
    root = session_root()
    stat = read_session_scope(root) if root else {}
    return dict(
        tag=tag, t=time.time(),
        avail_bytes=mi.get("MemAvailable", 0) * 1024,
        cached_kib=mi.get("Cached", 0),
        inactive_file_kib=mi.get("Inactive(file)", 0),
        psi_some=some, psi_full=full,
        pswpin=vs.get("pswpin", 0), pswpout=vs.get("pswpout", 0),
        pswpin_delta=vs.get("pswpin", 0) - pswpin0,
        pswpout_delta=vs.get("pswpout", 0) - pswpout0,
        zram_orig=zr["orig"], zram_compr=zr["compr"], zram_used=zr["used"],
        session_file=stat.get("file", -1) if stat else -1,
        session_anon=stat.get("anon", -1) if stat else -1,
        session_inactive=stat.get("inactive_file", -1) if stat else -1,
        session_root=root,
    )


def show(s, prev=None):
    log("%s: avail=%.2f MiB PSI some=%.2f full=%.2f pswpin+%d pswpout+%d "
        "zram[orig=%.2fG compr=%.2fG used=%.2fG] session[file=%.1fM anon=%.1fM] root=%s"
        % (s["tag"], s["avail_bytes"] / MIB,
           s["psi_some"] if s["psi_some"] is not None else -1,
           s["psi_full"] if s["psi_full"] is not None else -1,
           s["pswpin_delta"], s["pswpout_delta"],
           s["zram_orig"] / (1024**3), s["zram_compr"] / (1024**3),
           s["zram_used"] / (1024**3),
           s["session_file"] / MIB if s["session_file"] >= 0 else -1,
           s["session_anon"] / MIB if s["session_anon"] >= 0 else -1,
           s["session_root"]))


def wait_for_quiet(max_wait_s=600):
    """Pre-check: the machine must be calm before the policy round.

    'Calm' = PSI some avg10 < 8% AND pswpin rate < 200 pages/s over a 5 s
    window (200/s = 800 KiB/s of pages being pulled back). The t15 first run
    hit stop=swapping because an outside load was paging 5.8M pages in 5 min;
    the product correctly refused, so the driver itself now waits for the
    window the product is willing to work in. Returns (ok, last_psi,
    last_swap_rate)."""
    deadline = time.time() + max_wait_s
    last = None
    while time.time() < deadline:
        vs_a = read_vmstat()
        time.sleep(5)
        some, _ = read_psi()
        vs_b = read_vmstat()
        rate = (vs_b.get("pswpin", 0) - vs_a.get("pswpin", 0)) / 5.0
        last = (some, rate)
        log("quiet-check: psi_some=%.2f pswpin_rate=%.0f pages/s"
            % (some if some is not None else -1, rate))
        if some is not None and some < 8.0 and rate < 200:
            return True, some, rate
    return False, (last[0] if last else None), (last[1] if last else -1)


# ------------------------------------------------------- capacity gate (A)--

class SwapDev(ctypes.Structure):
    _fields_ = [("name", ctypes.c_char * 256), ("size", ctypes.c_uint64),
                ("used", ctypes.c_uint64), ("priority", ctypes.c_int32),
                ("is_zram", ctypes.c_int32)]


class Ledger(ctypes.Structure):
    _fields_ = [
        ("total", ctypes.c_uint64), ("free_ram", ctypes.c_uint64),
        ("available", ctypes.c_uint64), ("cached", ctypes.c_uint64),
        ("shmem", ctypes.c_uint64), ("sreclaimable", ctypes.c_uint64),
        ("sunreclaim", ctypes.c_uint64), ("active_anon", ctypes.c_uint64),
        ("inactive_anon", ctypes.c_uint64), ("active_file", ctypes.c_uint64),
        ("inactive_file", ctypes.c_uint64), ("anon_pages", ctypes.c_uint64),
        ("dirty", ctypes.c_uint64), ("writeback", ctypes.c_uint64),
        ("unevictable", ctypes.c_uint64), ("page_tables", ctypes.c_uint64),
        ("kernel_stack", ctypes.c_uint64), ("swap_total", ctypes.c_uint64),
        ("swap_free", ctypes.c_uint64), ("swap_cached", ctypes.c_uint64),
        ("psi_some_total_us", ctypes.c_uint64),
        ("psi_full_total_us", ctypes.c_uint64),
        ("psi_some_avg10_centi", ctypes.c_uint32),
        ("psi_some_avg60_centi", ctypes.c_uint32),
        ("psi_some_avg300_centi", ctypes.c_uint32),
        ("psi_full_avg10_centi", ctypes.c_uint32),
        ("pswpin", ctypes.c_uint64), ("pswpout", ctypes.c_uint64),
        ("pgmajfault", ctypes.c_uint64), ("swap_devices", ctypes.c_uint32),
        ("swap", SwapDev * 8), ("zram_present", ctypes.c_uint32),
        ("zram_disksize", ctypes.c_uint64), ("zram_orig_data", ctypes.c_uint64),
        ("zram_compr_data", ctypes.c_uint64), ("zram_mem_used", ctypes.c_uint64),
        ("cgroup_system_current", ctypes.c_uint64),
        ("cgroup_user_current", ctypes.c_uint64),
        ("cgroup_init_current", ctypes.c_uint64),
        ("missing", ctypes.c_uint32),
    ]


class CapConfig(ctypes.Structure):
    _fields_ = [
        ("psi_refuse_centi", ctypes.c_uint32),
        ("psi_throttle_centi", ctypes.c_uint32),
        ("avail_floor_bytes", ctypes.c_uint64),
        ("zram_slots_gate_centi", ctypes.c_uint32),
        ("file_cold_fraction_centi", ctypes.c_uint32),
        ("slab_reclaim_fraction_centi", ctypes.c_uint32),
        ("anon_cold_fraction_centi", ctypes.c_uint32),
        ("throttle_max_bytes", ctypes.c_uint64),
        ("dirty_flag_bytes", ctypes.c_uint64),
    ]


class Budget(ctypes.Structure):
    _fields_ = [
        ("cls", ctypes.c_int32), ("bottleneck_bits", ctypes.c_uint32),
        ("refuse_reason_bits", ctypes.c_uint32),
        ("file_cold_bytes", ctypes.c_uint64),
        ("file_safe_bytes", ctypes.c_uint64),
        ("slab_safe_bytes", ctypes.c_uint64),
        ("anon_cold_bytes", ctypes.c_uint64),
        ("zram_room_bytes", ctypes.c_uint64),
        ("zram_net_gain_bytes", ctypes.c_uint64),
        ("total_safe_bytes", ctypes.c_uint64),
        ("psi_some_centi", ctypes.c_uint32),
        ("zram_slots_used_centi", ctypes.c_uint32),
        ("avail_floor_bytes", ctypes.c_uint64),
    ]


def capacity_gate_reading():
    tmp = tempfile.mkdtemp(prefix="mr_cap_t15_")
    so = os.path.join(tmp, "libcap.so")
    subprocess.run(
        ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic",
         "-shared", "-fPIC", "-I", CAP_NATIVE,
         os.path.join(CAP_NATIVE, "capacity_ledger.c"), "-o", so],
        check=True, capture_output=True, text=True)
    lib = ctypes.CDLL(so)
    led, cfg, bud = Ledger(), CapConfig(), Budget()
    lib.mr_cap_ledger_read.argtypes = [ctypes.c_char_p, ctypes.POINTER(Ledger)]
    lib.mr_cap_ledger_read.restype = ctypes.c_int
    lib.mr_cap_config_default.argtypes = [ctypes.POINTER(CapConfig)]
    lib.mr_cap_config_default.restype = None
    lib.mr_cap_budget_query.argtypes = [ctypes.POINTER(Ledger),
                                        ctypes.POINTER(CapConfig),
                                        ctypes.POINTER(Budget)]
    lib.mr_cap_budget_query.restype = ctypes.c_int
    lib.mr_cap_class_name.argtypes = [ctypes.c_int]
    lib.mr_cap_class_name.restype = ctypes.c_char_p
    lib.mr_cap_ledger_read(None, ctypes.byref(led))
    lib.mr_cap_config_default(ctypes.byref(cfg))
    lib.mr_cap_budget_query(ctypes.byref(led), ctypes.byref(cfg), ctypes.byref(bud))
    return dict(
        cls=bud.cls, cls_name=lib.mr_cap_class_name(bud.cls).decode(),
        psi_some_centi=bud.psi_some_centi,
        file_cold=bud.file_cold_bytes, file_safe=bud.file_safe_bytes,
        slab_safe=bud.slab_safe_bytes, anon_cold=bud.anon_cold_bytes,
        zram_room=bud.zram_room_bytes, zram_net=bud.zram_net_gain_bytes,
        total_safe=bud.total_safe_bytes,
        bottleneck=bud.bottleneck_bits, refuse=bud.refuse_reason_bits,
        missing=led.missing,
    )


# ---------------------------------------------------------- bridge library --

def build_bridge():
    out = os.path.join(tempfile.gettempdir(), "mr_t15_bridge_%d.so" % os.getpid())
    cmd = (["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic",
            "-shared", "-fPIC", "-I", NATIVE]
           + [os.path.join(NATIVE, s) for s in BRIDGE_SOURCES] + ["-o", out])
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    return out


def bind(lib):
    V = ctypes.c_int64
    P = ctypes.c_char_p
    U = ctypes.c_uint64
    u32 = ctypes.c_uint32
    sig = {
        "mr_bal_bridge_scan_scopes": ([], V),
        "mr_bal_bridge_scope_name": ([V], P),
        "mr_bal_bridge_scope_label": ([V], P),
        "mr_bal_bridge_scope_file_bytes": ([V], V),
        "mr_bal_bridge_scope_root": ([], P),
        "mr_bal_bridge_session_root": ([], P),
        "mr_bal_bridge_policy_enroll": ([V], V),
        "mr_bal_bridge_policy_enrolled_count": ([], V),
        "mr_bal_bridge_policy_enroll_clear": ([], None),
        "mr_bal_bridge_policy_plan": ([], V),
        "mr_bal_bridge_policy_run_batch": ([], V),
        "mr_bal_bridge_policy_continue": ([], V),
        "mr_bal_bridge_policy_finish": ([], None),
        "mr_bal_bridge_policy_verdict": ([], V),
        "mr_bal_bridge_policy_stop": ([], V),
        "mr_bal_bridge_policy_scope_index": ([], V),
        "mr_bal_bridge_policy_request_bytes": ([], V),
        "mr_bal_bridge_policy_cold_file_bytes": ([], V),
        "mr_bal_bridge_policy_batches_issued": ([], V),
        "mr_bal_bridge_policy_requested_total": ([], V),
        "mr_bal_bridge_policy_observed_bytes": ([], V),
        "mr_bal_bridge_policy_stop_name": ([], P),
        "mr_bal_bridge_policy_verdict_name": ([], P),
        "mr_bal_bridge_policy_scope_reason": ([V], P),
        "mr_bal_bridge_result_status_code": ([], V),
        "mr_bal_bridge_result_stop_code": ([], V),
        "mr_bal_bridge_result_requested_value": ([], V),
        "mr_bal_bridge_result_accepted_value": ([], V),
        "mr_bal_bridge_result_peak_gain_bytes": ([], V),
        "mr_bal_bridge_result_settled_gain_bytes": ([], V),
        "mr_bal_bridge_result_zram_delta_compressed_bytes": ([], V),
        "mr_bal_bridge_result_zram_delta_used_bytes": ([], V),
        "mr_bal_bridge_result_psi_before_centi": ([], V),
        "mr_bal_bridge_result_psi_after_centi": ([], V),
        "mr_bal_bridge_result_psi_peak_centi": ([], V),
        "mr_bal_bridge_result_settle_ms": ([], V),
        "mr_bal_bridge_test_set_policy_pressure": ([V, V], None),
        "mr_bal_bridge_test_set_policy_cancel": ([ctypes.c_int32], None),
        "mr_bal_bridge_test_set_policy_swapin": ([V], None),
        "mr_bal_bridge_test_set_policy_memory": ([V, V], None),
    }
    for name, (args, res) in sig.items():
        fn = getattr(lib, name)
        fn.argtypes = args
        fn.restype = res


class ScopeView(ctypes.Structure):
    _fields_ = [("file_bytes", ctypes.c_int64), ("anon_bytes", ctypes.c_int64),
                ("current_bytes", ctypes.c_int64), ("eligible", ctypes.c_int64)]


def scope_view(lib, i):
    v = ScopeView()
    fn = lib.mr_bal_bridge_scope_view
    fn.argtypes = [ctypes.c_int64, ctypes.POINTER(ScopeView)]
    fn.restype = ctypes.c_int
    fn(i, ctypes.byref(v))
    return v


def main():
    log("t15 real-machine validation start; worktree %s" % ROOT)
    vs0 = read_vmstat()
    s0 = snapshot("t0-baseline", vs0.get("pswpin", 0), vs0.get("pswpout", 0))
    show(s0)

    # --- phase 1: zero-write control (30 s), machine left alone -------------
    log("phase 1: zero-write control window (30 s, no product write)")
    s0b = dict(s0)
    ctrl_samples = [s0]
    for i in range(6):
        time.sleep(5)
        cs = snapshot("control+%ds" % ((i + 1) * 5), vs0.get("pswpin", 0),
                      vs0.get("pswpout", 0))
        ctrl_samples.append(cs)
    ctrl = ctrl_samples[-1]
    ctrl_drift = ctrl["avail_bytes"] - s0b["avail_bytes"]
    log("control drift after 30 s: %+0.2f MiB (psi some %.2f -> %.2f)"
        % (ctrl_drift / MIB, s0["psi_some"], ctrl["psi_some"]))

    # --- phase 1.5: wait for a window the product is willing to work in -----
    ok, psi_q, rate_q = wait_for_quiet(600)
    if not ok:
        log("machine never went quiet within 600 s (last psi_some=%s, "
            "pswpin_rate=%s pages/s). Proceeding anyway: the policy's own "
            "guards will decide, and a refusal is itself valid data."
            % (psi_q, rate_q))

    # --- phase 2: capacity gate --------------------------------------------
    log("phase 2: capacity ledger + budget gate (host /)")
    gate = capacity_gate_reading()
    log("gate: cls=%s(%d) psi_some=%d centi total_safe=%.2f MiB "
        "file_safe=%.2f MiB slab_safe=%.2f MiB zram_room=%.2f MiB "
        "zram_net=%.2f MiB bottleneck_bits=%#x refuse_bits=%#x missing=%#x"
        % (gate["cls_name"], gate["cls"], gate["psi_some_centi"],
           gate["total_safe"] / MIB, gate["file_safe"] / MIB,
           gate["slab_safe"] / MIB, gate["zram_room"] / MIB,
           gate["zram_net"] / MIB, gate["bottleneck"], gate["refuse"],
           gate["missing"]))

    # --- phase 3: policy round ----------------------------------------------
    log("phase 3: product policy chain (real session cgroup, no override)")
    so = build_bridge()
    lib = ctypes.CDLL(so)
    bind(lib)

    # The executor's stop thresholds are the policy's own; no fixture pins
    # anywhere. Every override below is pinned to "read the host".
    lib.mr_bal_bridge_test_set_policy_pressure(-1, -1)
    lib.mr_bal_bridge_test_set_policy_cancel(0)
    lib.mr_bal_bridge_test_set_policy_swapin(-1)
    lib.mr_bal_bridge_test_set_policy_memory(-1, -1)

    count = lib.mr_bal_bridge_scan_scopes()
    log("scanned scopes: %d (root=%s)" % (count, lib.mr_bal_bridge_scope_root().decode()))
    ranked = []
    for i in range(count):
        name = lib.mr_bal_bridge_scope_name(i).decode()
        label = lib.mr_bal_bridge_scope_label(i).decode()
        v = scope_view(lib, i)
        fb = lib.mr_bal_bridge_scope_file_bytes(i)
        reason_idx = -1  # filled after enroll below
        ranked.append((i, name, label, v, fb))
        log("  scope[%d] %s (%s): file=%.1f MiB view.file=%.1f anon=%.1f eligible=%d"
            % (i, name, label, fb / MIB if fb >= 0 else -1,
               v.file_bytes / MIB, v.anon_bytes / MIB, v.eligible))
    log("ranking note: 'file' here is the raw inactive_file the OLD policy "
        "would have ranked on; the discount the NEW policy applies is only "
        "visible through the policy's own decision, logged below.")

    lib.mr_bal_bridge_policy_enroll_clear()
    enrolled = 0
    for (i, name, label, v, fb) in ranked:
        if lib.mr_bal_bridge_policy_enroll(i) == 1:
            enrolled += 1
            log("  enrolled scope[%d] %s" % (i, name))
    log("enrolled: %d" % enrolled)

    # NOTE: no policy_scope_reason() calls before plan() - that function
    # fills evidence internally, and the FIRST evidence fill establishes the
    # swap-in baseline (returns 0). Production calls plan() as the first
    # fill, so the driver must too, or begin() would judge a 1-2 s window
    # that production never sees. Skip reasons are logged after the round
    # opens, against the same config/scope data.

    vs1 = read_vmstat()
    started = lib.mr_bal_bridge_policy_plan() == 1
    log("policy_plan -> %s stop=%s verdict=%s scope=%d request=%.1f MiB"
        % ("go" if started else "refuse",
           lib.mr_bal_bridge_policy_stop_name().decode(),
           lib.mr_bal_bridge_policy_verdict_name().decode(),
           lib.mr_bal_bridge_policy_scope_index(),
           lib.mr_bal_bridge_policy_request_bytes() / MIB))
    for k in range(enrolled):
        reason = lib.mr_bal_bridge_policy_scope_reason(k).decode()
        log("  post-plan skip reason[%d]: %s" % (k, reason))
    if not started:
        log("policy refused to start; the stop name above is the policy's "
            "own verdict, recorded as data.")
    else:
        batches = 0
        while batches < 12:
            # Captain's red line: if PSI crosses 12% mid-round, abort the
            # round. The policy's own peak band already stops sooner (round
            # start + 8 pp); this is the outer circuit breaker, and hitting
            # it is itself a pass, not a failure.
            psi_now, _ = read_psi()
            if psi_now is not None and psi_now >= 12.0:
                log("RED LINE: host PSI some avg10 %.2f >= 12%% before batch "
                    "%d - aborting round (circuit breaker, counts as pass)."
                    % (psi_now, batches + 1))
                break
            rb = lib.mr_bal_bridge_policy_run_batch()
            batches += 1
            acc = lib.mr_bal_bridge_result_accepted_value()
            req = lib.mr_bal_bridge_result_requested_value()
            peak = lib.mr_bal_bridge_result_psi_peak_centi()
            log("batch %d: requested=%.1f MiB accepted=%.1f MiB "
                "psi_peak=%d centi status=%d stop_code=%d"
                % (batches, req / MIB, acc / MIB, peak,
                   lib.mr_bal_bridge_result_status_code(),
                   lib.mr_bal_bridge_result_stop_code()))
            s_mid = snapshot("after-batch-%d" % batches, vs1.get("pswpin", 0),
                             vs1.get("pswpout", 0))
            show(s_mid)
            cont = lib.mr_bal_bridge_policy_continue() == 1
            log("policy_continue -> %s stop=%s verdict=%s next_scope=%d "
                "next_request=%.1f MiB"
                % ("continue" if cont else "stop",
                   lib.mr_bal_bridge_policy_stop_name().decode(),
                   lib.mr_bal_bridge_policy_verdict_name().decode(),
                   lib.mr_bal_bridge_policy_scope_index(),
                   lib.mr_bal_bridge_policy_request_bytes() / MIB))
            if not cont:
                break
        log("round done: batches=%d requested_total=%.1f MiB observed=%.1f MiB"
            % (batches,
               lib.mr_bal_bridge_policy_requested_total() / MIB,
               lib.mr_bal_bridge_policy_observed_bytes() / MIB))
    lib.mr_bal_bridge_policy_finish()

    # --- phase 4: settled samples -------------------------------------------
    s_run_end = snapshot("run-end", vs0.get("pswpin", 0), vs0.get("pswpout", 0))
    show(s_run_end)
    log("settling 30 s ...")
    time.sleep(30)
    s30 = snapshot("t+30", vs0.get("pswpin", 0), vs0.get("pswpout", 0))
    show(s30)
    log("settling further 270 s (t+300 total) ...")
    time.sleep(270)
    s300 = snapshot("t+300", vs0.get("pswpin", 0), vs0.get("pswpout", 0))
    show(s300)

    log("=== summary (honest deltas vs t0) ===")
    for tag, s in (("t+30", s30), ("t+300", s300)):
        d = s["avail_bytes"] - s0["avail_bytes"]
        log("%s: avail delta vs t0 = %+0.2f MiB | psi some %.2f -> %.2f | "
            "pswpin %+d pswpout %+d | zram compr %+0.2f MiB used %+0.2f MiB "
            "| session file %+0.1f MiB"
            % (tag, d / MIB, s0["psi_some"], s["psi_some"],
               s["pswpin_delta"], s["pswpout_delta"],
               (s["zram_compr"] - s0["zram_compr"]) / MIB,
               (s["zram_used"] - s0["zram_used"]) / MIB,
               (s["session_file"] - s0["session_file"]) / MIB
               if s["session_file"] >= 0 and s0["session_file"] >= 0 else 0))
    log("control(30 s zero-write) drift was %+0.2f MiB; the settled number "
        "must be read against it, not against zero." % (ctrl_drift / MIB))

    out_path = os.path.join(ROOT, "docs", "Q18-B-REALMACHINE-RUN-LOG.md")
    with open(out_path, "w") as fh:
        fh.write("# Q18-B real-machine run log (t15, %s)\n\n" % time.strftime("%Y-%m-%d %H:%M"))
        fh.write("```\n" + "\n".join(LOG) + "\n```\n")
    log("run log written to %s" % out_path)


if __name__ == "__main__":
    main()
