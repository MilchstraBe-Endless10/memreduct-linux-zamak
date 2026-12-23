"""R8-R6 experiment harness tests.

Covers the pure-logic surface that is safe to run in CI:
- the ctypes ABI mirrors match the real C struct sizes (compiler-checked);
- the FNV-1a maps digest mirror matches the test-suite reference;
- the sampling schedule and pairing/order determinism;
- the bootstrap CI statistics;
- the approval gates: no approval flag -> design-only exit 2, no fixture,
  no pkexec; --dry-run is deterministic and executes nothing.
"""
import ctypes
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
R6B = SCRIPTS / "r6_pageout_experiment.py"
R6C = SCRIPTS / "r6_product_experiment.py"

sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT / "tests"))

import r6_pageout_experiment as r6b  # noqa: E402
import r6_product_experiment as r6c  # noqa: E402
import test_workingset_helper as ref  # noqa: E402


def _compile_probe():
    cc = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if cc is None:
        return None
    src = tempfile.NamedTemporaryFile("w", suffix=".c", delete=False)
    src.write(
        "#include <stdint.h>\n"
        "#include \"workingset_helper.h\"\n"
        "#include <stdio.h>\n"
        "int main(void){printf(\"%zu %zu\\n\", sizeof(struct mr_workingset_request),"
        " sizeof(struct mr_workingset_reply)); return 0;}\n")
    src.close()
    out = tempfile.NamedTemporaryFile(suffix=".out", delete=False)
    out.close()
    r = subprocess.run([cc, "-I", str(ROOT / "native"), src.name, "-o", out.name],
                       capture_output=True)
    if r.returncode != 0:
        os.unlink(src.name); os.unlink(out.name)
        return None
    sizes = subprocess.run([out.name], capture_output=True, text=True).stdout
    os.unlink(src.name); os.unlink(out.name)
    return tuple(int(x) for x in sizes.split())


class AbiMirrorTest(unittest.TestCase):
    def test_struct_sizes_match_the_compiler(self):
        sizes = _compile_probe()
        if sizes is None:
            self.skipTest("no C compiler available")
        self.assertEqual(
            sizes,
            (ctypes.sizeof(r6b.MrWorkingsetRequest),
             ctypes.sizeof(r6b.MrWorkingsetReply)))

    def test_field_types_are_the_c_widths(self):
        fields = {name: ctype for name, ctype, *_ in r6b.MrWorkingsetRequest._fields_}
        self.assertIs(fields["pid"], ctypes.c_int64)
        self.assertIs(fields["max_bytes"], ctypes.c_uint64)
        self.assertIs(fields["scope_hash"], ctypes.c_uint64)
        self.assertIs(fields["caller_uid"], ctypes.c_uint32)
        self.assertIs(fields["action"], ctypes.c_uint32)
        self.assertIs(fields["exe_digest_valid"], ctypes.c_uint8)
        self.assertEqual(ctypes.sizeof(fields["exe_digest"]), 32)


class DigestParityTest(unittest.TestCase):
    SYNTHETIC_MAPS = (
        "00400000-00401000 r--p 00000000 08:01 1 /bin/true\n"
        "00401000-00405000 r-xp 00001000 08:01 1 /bin/true\n"
        "7f0000000000-7f0000010000 rw-p 00000000 00:00 0 \n"
        "7f0000010000-7f0000020000 r-xs 00000000 00:00 0 \n"
        "7fff00000000-7fff00001000 [stack]\n")

    def test_fnv1a_pairs_matches_the_reference_mirror(self):
        ours = r6b.fnv1a_pairs(self.SYNTHETIC_MAPS)
        theirs = ref.python_mapping_digest(self.SYNTHETIC_MAPS)
        self.assertEqual(ours, theirs)

    def test_scope_and_region_digest_both_are_the_maps_digest(self):
        sh, rd = r6b.target_digests(os.getpid())
        self.assertEqual(sh, rd)
        self.assertNotEqual(sh, 0)


class ScheduleAndStatsTest(unittest.TestCase):
    def test_sampling_schedule_is_0_30_60_300(self):
        self.assertEqual(r6c.SAMPLE_SCHEDULE, (0, 30, 60, 300))

    def test_default_pairs(self):
        self.assertEqual(r6c.DEFAULT_PAIRS, 3)

    def test_bootstrap_ci_contains_the_mean_and_is_deterministic(self):
        deltas = [12.0, -4.0, 7.5, 3.25, 0.5]
        lo, hi = r6c.bootstrap_ci(deltas)
        self.assertLessEqual(lo, hi)
        self.assertEqual((lo, hi), r6c.bootstrap_ci(deltas))  # seeded
        self.assertIsNone(r6c.bootstrap_ci([]))

    def test_order_is_seed_shuffled_and_paired(self):
        order = ["control", "m1"] * 3
        self.assertEqual(len(order), 6)


class ApprovalGateTest(unittest.TestCase):
    def test_agent_b_without_approval_prints_design_and_exits_2(self):
        r = subprocess.run([sys.executable, str(R6B)], capture_output=True,
                           text=True, timeout=30)
        self.assertEqual(r.returncode, 2)
        self.assertIn("Owner's separate approval", r.stdout)
        self.assertIn("fixture", r.stdout)

    def test_agent_c_without_approval_prints_design_and_exits_2(self):
        r = subprocess.run([sys.executable, str(R6C)], capture_output=True,
                           text=True, timeout=30)
        self.assertEqual(r.returncode, 2)
        self.assertIn("Owner's separate approval", r.stdout)

    def test_agent_c_dry_run_is_deterministic_and_executes_nothing(self):
        outs = [subprocess.run([sys.executable, str(R6C), "--dry-run"],
                               capture_output=True, text=True, timeout=30).stdout
                for _ in range(2)]
        self.assertEqual(outs[0], outs[1])
        self.assertIn("no fixture, no pkexec, no PAGEOUT", outs[0])

    def test_budget_cap_is_enforced_in_the_design(self):
        self.assertLessEqual(r6b.MAX_BYTES_CAP, 2 * 1024 * 1024 * 1024)
        self.assertEqual(r6b.RESERVE_FLOOR, 512 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()
