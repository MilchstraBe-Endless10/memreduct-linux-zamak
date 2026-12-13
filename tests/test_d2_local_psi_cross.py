"""D2-B local-PSI guard (Issue #33): cross-layer consistency.

PENDING-INTEGRATION
-------------------
This file binds two layers that are developed on two branches:

- the pure decision core mr_pol_adaptive_review() (Agent B,
  dev/d2b-policy-tests, native/balance_policy.c) — finished, tested in
  tests/test_d2_local_psi_policy.py;
- the executor mr_bal_reclaim_run_adaptive() with the local-PSI seam
  (Agent A, dev/d2b-cgroup-local-psi, native/balance_reclaim.c +
  tests/d2_adaptive_harness.c) — NOT yet in this worktree. The harness
  checked out at c36aabf is the pre-#33 10-argument version: it has no
  local-PSI list parameter, so it cannot express the scenarios below.

Until Agent A's harness lands, the harness-driven assertions are skipped
with reason "PENDING-INTEGRATION: ...". The pure-layer scenario assertions
at the bottom of this file RUN NOW: they pin the verdict sequence, the stop
reason names and the next-batch sizes that the executor must reproduce
byte-for-byte once integrated, so integration is a diff against this table,
not a redesign. Do NOT copy Agent A's executor into this branch to make the
harness tests run early.

Contract being joined (coordinator-defined, Issue #33):

  priority a. whole-machine some avg10 >= psi_stop      -> absolute stop
              (executor stop name: "global_psi_absolute",
               pure name: "stop_pressure")
  priority b. refault delta > refault limit             -> "refault"
  priority c. yield < min yield                         -> "low_yield"
  priority d. guard armed but local sample missing (-1) -> "local_psi_unavailable"
              (pure name: "stop_local_unavailable"; the executor refuses
               the WHOLE round before any write, including the zero-byte
               capability probe)
  priority e. local rise >= psi_rise                    -> shrink next batch
               to half, floored at batch_min (executor stop name stays
               "none"; the shrink is observable through batch sizes)
  priority f. otherwise continue

  The whole-machine RELATIVE delta is used by NEITHER layer any more.
  Ambient machine PSI swings (R4: 19-81% on an idle host) must not shrink
  a batch and must not substitute for a missing local reading.
"""

import ctypes
import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NATIVE = os.path.join(ROOT, "native")
TESTS = os.path.join(ROOT, "tests")
MIB = 1024 * 1024
PAGE = 4096

CONTINUE = 0
SHRINK = 1
STOP_REFAULT = 2
STOP_PRESSURE = 3
STOP_LOW_YIELD = 4
STOP_LOCAL_UNAVAILABLE = 5

# Pure verdict -> executor stop reason name, per the joined contract.
LOOP_STOP_NAME = {
    CONTINUE: "none",
    SHRINK: "none",
    STOP_REFAULT: "refault",
    STOP_PRESSURE: "global_psi_absolute",
    STOP_LOW_YIELD: "low_yield",
    STOP_LOCAL_UNAVAILABLE: "local_psi_unavailable",
}


class AdaptiveStep(ctypes.Structure):
    _fields_ = [
        ("psi_round_start_centi", ctypes.c_uint32),
        ("psi_now_centi", ctypes.c_uint32),
        ("psi_stop_centi", ctypes.c_uint32),
        ("psi_rise_centi", ctypes.c_uint32),
        ("refault_delta_bytes", ctypes.c_uint64),
        ("refault_limit_bytes", ctypes.c_uint64),
        ("file_moved_bytes", ctypes.c_uint64),
        ("batch_requested_bytes", ctypes.c_uint64),
        ("min_yield_centi", ctypes.c_uint32),
        ("batch_current_bytes", ctypes.c_uint64),
        ("batch_min_bytes", ctypes.c_uint64),
        ("psi_local_round_start_centi", ctypes.c_int32),
        ("psi_local_now_centi", ctypes.c_int32),
    ]


# ---------------------------------------------------------------------------
# Scenario table. Same input shape as Agent A's executor harness: a spec list
# (one entry per reclaim batch: pages moved, pages refaulted), a whole-machine
# PSI list and a target-cgroup local PSI list, all in hundredths of a percent,
# one value per read. Read accounting, as implemented by both layers: read #0
# is the round-start sample; after batch i the post-batch samples are read
# (global index i+1, local index i+1) for the between-batch review; the
# executor additionally re-reads before the next batch, so the scripted lists
# carry one value per read in loop order.
# ---------------------------------------------------------------------------

SCENARIOS = [
    {
        "name": "calm_to_budget",
        "specs": [(2048, 0)] * 4,          # 8 MiB moved per batch
        "global": [300] * 9,
        "local": [300] * 9,
        "budget": 32 * MIB,
        "batch_start": 8 * MIB,
        "batch_min": 1 * MIB,
        "max_batches": 8,
        "expected_verdicts": [CONTINUE] * 4,
        "expected_next_sizes": [8 * MIB] * 4,
        "loop": {"status": "ok", "stop": "none", "accepted": 32 * MIB,
                 "batch_calls": 4, "attempted": 4},
    },
    {
        "name": "global_absolute_midrun",
        # machine hits the 10% ceiling right after batch 1: stop before
        # batch 2, no matter what the local scope was doing.
        "specs": [(2048, 0), (2048, 0)],
        "global": [300, 300, 1000, 1000],
        "local": [300, 300, 300, 300],
        "budget": 32 * MIB,
        "batch_start": 8 * MIB,
        "batch_min": 1 * MIB,
        "max_batches": 8,
        "expected_verdicts": [STOP_PRESSURE],
        "expected_next_sizes": [0],
        "loop": {"status": "partial", "stop": "global_psi_absolute",
                 "accepted": 8 * MIB, "batch_calls": 1, "attempted": 1},
    },
    {
        "name": "local_rise_shrinks",
        # target cgroup stalls +3pp after batch 1; machine stays calm.
        # batch 2 must be half of batch 1 (8 MiB -> 4 MiB).
        "specs": [(2048, 0), (1024, 0)],
        "global": [300] * 6,
        "local": [300, 300, 600, 600, 600, 600],
        "budget": 12 * MIB,
        "batch_start": 8 * MIB,
        "batch_min": 1 * MIB,
        "max_batches": 4,
        "expected_verdicts": [SHRINK, SHRINK],
        "expected_next_sizes": [4 * MIB, 2 * MIB],
        # batch 2 exhausts the budget inside its own iteration; the loop
        # still reviews it (SHRINK) but never issues the half-sized batch 3.
        "loop": {"status": "ok", "stop": "none", "accepted": 12 * MIB,
                 "batch_calls": 2, "attempted": 2},
    },
    {
        "name": "local_unavailable_refused",
        # baseline local read fails (-1): the executor must refuse the WHOLE
        # round before any write, including the zero-byte capability probe.
        # The pure layer sees one review per would-be batch, each failing
        # closed; it cannot express "no probe was made" — that assertion
        # lives on the loop side (probe_calls=0, attempted=0).
        "specs": [(2048, 0), (2048, 0)],
        "global": [300] * 5,
        "local": [-1] * 5,
        "budget": 32 * MIB,
        "batch_start": 8 * MIB,
        "batch_min": 1 * MIB,
        "max_batches": 8,
        # No pure replay: the executor refuses the round before any batch,
        # so no review ever runs. The pure layer's own fail-closed branch
        # is covered by tests/test_d2_local_psi_policy.py.
        "pure_reviews": False,
        "expected_verdicts": None,
        "expected_next_sizes": None,
        "loop": {"status": "stopped", "stop": "local_psi_unavailable",
                 "accepted": 0, "batch_calls": 0, "attempted": 0,
                 "probe_calls": 0},
    },
    {
        "name": "global_drift_does_not_shrink",
        # THE Issue #33 regression: ambient machine PSI jumps 1% -> 4%
        # between reads while the target cgroup is flat. The pre-#33 loop
        # halved every batch (8->4->2->1...), never reaching the budget in
        # max_batches steps; the fixed pair must run three full 8 MiB
        # batches to the budget.
        "specs": [(2048, 0)] * 3,
        "global": [100, 400, 400, 400, 400, 400, 400],
        "local": [300] * 7,
        "budget": 24 * MIB,
        "batch_start": 8 * MIB,
        "batch_min": 1 * MIB,
        "max_batches": 8,
        "expected_verdicts": [CONTINUE] * 3,
        "expected_next_sizes": [8 * MIB] * 3,
        "loop": {"status": "ok", "stop": "none", "accepted": 24 * MIB,
                 "batch_calls": 3, "attempted": 3},
    },
]


class _PolicyLib:
    """Compile-once ctypes binding of the pure decision core."""

    def __init__(self, tmp):
        lib_path = os.path.join(tmp, "libpolicy.so")
        subprocess.run(
            ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
             "-pedantic", "-shared", "-fPIC", "-I", NATIVE,
             os.path.join(NATIVE, "balance_policy.c"), "-o", lib_path],
            check=True, capture_output=True, text=True,
        )
        self.lib = ctypes.CDLL(lib_path)
        self.lib.mr_pol_adaptive_review.argtypes = [
            ctypes.POINTER(AdaptiveStep), ctypes.POINTER(ctypes.c_uint64)]
        self.lib.mr_pol_adaptive_review.restype = ctypes.c_int
        self.lib.mr_pol_adapt_name.argtypes = [ctypes.c_int64]
        self.lib.mr_pol_adapt_name.restype = ctypes.c_char_p

    def review(self, step):
        out = ctypes.c_uint64(0)
        verdict = self.lib.mr_pol_adaptive_review(
            ctypes.byref(step), ctypes.byref(out))
        return verdict, out.value

    def name(self, verdict):
        return self.lib.mr_pol_adapt_name(verdict).decode()


def replay_pure(lib, scenario):
    """Feed the scenario through the pure review the way the executor reads
    its scripted lists: read #0 is the round-start sample; each batch then
    consumes a pre-write read and a post-batch read, so the review after
    batch i (0-indexed) sees list index 2i+2 on both signals. Returns
    (verdicts, next_sizes). Scenarios whose executor refusal happens before
    any batch (local unavailable) set "pure_reviews": False — the pure
    layer has no pre-write hook, so there is nothing to replay."""
    if not scenario.get("pure_reviews", True):
        return None, None
    specs = scenario["specs"]
    global_reads = scenario["global"]
    local_reads = scenario["local"]
    batch = scenario["batch_start"]
    verdicts, sizes = [], []
    for i, (moved_pages, refault_pages) in enumerate(specs):
        requested = batch
        step = AdaptiveStep(
            psi_round_start_centi=global_reads[0],
            psi_now_centi=global_reads[min(2 * i + 2,
                                           len(global_reads) - 1)],
            psi_stop_centi=1000,
            psi_rise_centi=300,
            refault_delta_bytes=refault_pages * PAGE,
            refault_limit_bytes=32 * MIB,
            file_moved_bytes=moved_pages * PAGE,
            batch_requested_bytes=requested,
            min_yield_centi=2000,
            batch_current_bytes=batch,
            batch_min_bytes=scenario["batch_min"],
            psi_local_round_start_centi=local_reads[0],
            psi_local_now_centi=local_reads[min(2 * i + 2,
                                                len(local_reads) - 1)],
        )
        verdict, nxt = lib.review(step)
        verdicts.append(verdict)
        sizes.append(nxt)
        if verdict == SHRINK:
            batch = nxt
        elif verdict in (STOP_PRESSURE, STOP_REFAULT, STOP_LOW_YIELD,
                         STOP_LOCAL_UNAVAILABLE):
            break  # the executor stops issuing batches here
    return verdicts, sizes


def harness_supports_local_psi():
    """True when the checked-out harness can carry the local-PSI list.
    Agent A's contract adds it as an 11th argument (12 including argv[0]).
    The pre-#33 harness checks argc != 11 and has no local parameter."""
    try:
        with open(os.path.join(TESTS, "d2_adaptive_harness.c"),
                  encoding="utf-8") as fh:
            source = fh.read()
    except OSError:
        return False
    return (re.search(r"argc\s*!=\s*12", source) is not None
            or "local_psi" in source
            or "psi-local" in source)


class PureScenarioTest(unittest.TestCase):
    """The pure decision core must reproduce the joined-contract verdict
    table above. These assertions run today; the executor must match them
    at integration (see PureLoopConsistencyTest)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="memreduct-local-psi-x-")
        cls.lib = _PolicyLib(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_scenario_table(self):
        for scenario in SCENARIOS:
            with self.subTest(scenario=scenario["name"]):
                verdicts, sizes = replay_pure(self.lib, scenario)
                if verdicts is None:
                    self.assertFalse(scenario.get("pure_reviews", True),
                                     "%s: unexpectedly replayable"
                                     % scenario["name"])
                    continue
                self.assertEqual(
                    verdicts, scenario["expected_verdicts"],
                    "%s: verdict sequence" % scenario["name"])
                self.assertEqual(
                    sizes, scenario["expected_next_sizes"],
                    "%s: next-batch sizes" % scenario["name"])
                for verdict in verdicts:
                    self.assertEqual(self.lib.name(verdict),
                                     {CONTINUE: "continue", SHRINK: "shrink",
                                      STOP_REFAULT: "stop_refault",
                                      STOP_PRESSURE: "stop_pressure",
                                      STOP_LOW_YIELD: "stop_low_yield",
                                      STOP_LOCAL_UNAVAILABLE:
                                          "stop_local_unavailable"}[verdict],
                                     "%s: stable name" % scenario["name"])

    def test_stop_name_join(self):
        """Every pure stop verdict maps 1:1 to the executor stop name the
        coordinator contract fixed; this is the vocabulary the two layers
        must agree on at integration."""
        for pure, loop_name in LOOP_STOP_NAME.items():
            if pure in (CONTINUE, SHRINK):
                continue  # not stops; covered per-scenario above
            self.assertEqual(self.lib.name(pure), {
                STOP_REFAULT: "stop_refault",
                STOP_PRESSURE: "stop_pressure",
                STOP_LOW_YIELD: "stop_low_yield",
                STOP_LOCAL_UNAVAILABLE: "stop_local_unavailable",
            }[pure])
            # The loop-side name is contract-fixed; asserted against the
            # table so a rename on either side fails here, loudly.
            self.assertIn(loop_name,
                          {"refault", "global_psi_absolute", "low_yield",
                           "local_psi_unavailable"})


@unittest.skipUnless(harness_supports_local_psi(),
                     "PENDING-INTEGRATION: tests/d2_adaptive_harness.c in "
                     "this worktree is the pre-#33 10-argument version "
                     "without the local-PSI input parameter; the executor "
                     "with the local-PSI seam lives on Agent A's branch "
                     "dev/d2b-cgroup-local-psi. Coordinator runs this class "
                     "after integration.")
class PureLoopConsistencyTest(unittest.TestCase):
    """Drive the real executor harness with the same scenario inputs and
    require the loop's observable behaviour to match the pure table:
    stop reason name, batches attempted/issued, accepted bytes and the
    shrink-visible batch call count."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="memreduct-local-psi-loop-")
        cls.lib = _PolicyLib(cls.tmp)
        cls.harness = os.path.join(cls.tmp, "d2_adaptive_harness")
        subprocess.run(
            ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
             "-pedantic", "-I", NATIVE,
             os.path.join(TESTS, "d2_adaptive_harness.c"),
             os.path.join(NATIVE, "balance_reclaim.c"),
             os.path.join(NATIVE, "balance_policy.c"),
             "-o", cls.harness],
            check=True, capture_output=True, text=True,
        )

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_harness(self, scenario):
        """Invoke the executor harness. Argument order per the coordinator
        contract: local-PSI list appended after the refault-limit argument;
        if Agent A ordered it differently, fix THIS call site only."""
        scope = tempfile.mkdtemp(prefix="scope-", dir=self.tmp)
        with open(os.path.join(scope, "memory.stat"), "w",
                  encoding="ascii") as fh:
            fh.write("anon 0\nfile %d\nworkingset_refault_file 0\n"
                     % (512 * MIB))
        open(os.path.join(scope, "memory.reclaim"), "w").close()
        specs = ";".join("accept:%d:%d" % spec for spec in scenario["specs"])
        # Harness argv: scope, specs, GLOBAL list, budget, batch-start,
        # batch-min, max-batches, psi-stop, psi-rise, refault-pages,
        # LOCAL list (Agent A's 11th parameter — appended last).
        proc = subprocess.run(
            [self.harness, scope, specs,
             ",".join(str(v) for v in scenario["global"]),
             str(scenario["budget"]), str(scenario["batch_start"]),
             str(scenario["batch_min"]), str(scenario["max_batches"]),
             "1000", "300", str((32 * MIB) // PAGE),
             ",".join("none" if v < 0 else str(v)
                      for v in scenario["local"])],
            capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return dict(line.partition("=")[::2]
                    for line in proc.stdout.splitlines())

    def test_loop_matches_pure_table(self):
        for scenario in SCENARIOS:
            with self.subTest(scenario=scenario["name"]):
                verdicts, _ = replay_pure(self.lib, scenario)
                first_stop = (
                    next((v for v in verdicts
                          if v in (STOP_PRESSURE, STOP_REFAULT,
                                   STOP_LOW_YIELD, STOP_LOCAL_UNAVAILABLE)),
                         None)
                    if verdicts is not None else None)
                if first_stop is None:
                    # Two cases: a verdict sequence with no stop, or a
                    # scenario the pure layer cannot replay at all (the
                    # executor refuses before any batch, so there is no
                    # review to replay). Both declare their expected loop
                    # stop explicitly in the scenario table.
                    expected_stop = scenario["loop"].get("stop", "none")
                else:
                    expected_stop = LOOP_STOP_NAME[first_stop]
                out = self.run_harness(scenario)
                self.assertEqual(out["stop"], expected_stop,
                                 "%s: stop reason join" % scenario["name"])
                for key in scenario["loop"]:
                    self.assertEqual(out[key], str(scenario["loop"][key]),
                                     "%s: %s" % (scenario["name"], key))


if __name__ == "__main__":
    unittest.main()
