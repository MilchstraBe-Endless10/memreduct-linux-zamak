"""R9.2 P1: forensic accuracy tests for scripts/r9_1_slab_verify.py.

No real cgroup/Slab experiment is run here. Tests cover:
- REAL whole-tree SHA-256 comparison and fixture tamper detection
  (modified / deleted / added / non-regular file);
- exact sampling order: checksum before -> snapshot before -> write ->
  snapshot immediately after -> reread -> checksum after -> snapshot after
  reread;
- the immediate snapshot (not the post-reread one) feeds \"reclaimed\";
- actual write() return / EAGAIN is recorded and affects the verdict.
"""
import errno
import importlib.util
import os
import shutil
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_script():
    path = os.path.join(ROOT, "scripts", "r9_1_slab_verify.py")
    spec = importlib.util.spec_from_file_location("r9_1_slab_verify", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class SlabVerifyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = load_script()

    def make_tree(self):
        tmp = tempfile.mkdtemp(prefix="r9-slab-test-")
        self.addCleanup(shutil.rmtree, tmp, True)
        tree = os.path.join(tmp, "tree")
        os.makedirs(os.path.join(tree, "d0"))
        os.makedirs(os.path.join(tree, "d1"))
        for rel, data in (("d0/a.bin", b"AAAA"),
                          ("d0/b.bin", b"BBBB"),
                          ("d1/c.bin", b"CCCC")):
            with open(os.path.join(tree, rel), "wb") as f:
                f.write(data)
        return tree

    # --- fixture integrity / tamper detection --------------------------------
    def test_checksum_unchanged_and_real_sha256_compare(self):
        tree = self.make_tree()
        before = self.m.checksum_tree(tree)
        after = self.m.checksum_tree(tree)
        self.assertIsNotNone(before["sha256"])
        self.assertEqual(len(before["sha256"]), 64)
        self.assertEqual(before["files"], 3)
        self.assertTrue(before["ok"] and after["ok"])
        cmp = self.m.compare_integrity(before, after)
        self.assertTrue(cmp["checksum_unchanged"])
        self.assertFalse(cmp["tamper_detected"])
        self.assertEqual(cmp["sha256_before"], cmp["sha256_after"])

    def test_fixture_tamper_modified_file_detected(self):
        tree = self.make_tree()
        before = self.m.checksum_tree(tree)
        with open(os.path.join(tree, "d0/a.bin"), "wb") as f:
            f.write(b"AAAX")
        after = self.m.checksum_tree(tree)
        cmp = self.m.compare_integrity(before, after)
        self.assertFalse(cmp["checksum_unchanged"])
        self.assertTrue(cmp["tamper_detected"])
        self.assertNotEqual(cmp["sha256_before"], cmp["sha256_after"])

    def test_fixture_tamper_delete_and_add_detected(self):
        tree = self.make_tree()
        before = self.m.checksum_tree(tree)
        os.unlink(os.path.join(tree, "d1/c.bin"))
        after_del = self.m.checksum_tree(tree)
        cmp = self.m.compare_integrity(before, after_del)
        self.assertTrue(cmp["tamper_detected"])
        self.assertEqual(cmp["files_after"], 2)
        with open(os.path.join(tree, "d1/extra.bin"), "wb") as f:
            f.write(b"EXTRA")
        after_add = self.m.checksum_tree(tree)
        cmp2 = self.m.compare_integrity(after_del, after_add)
        self.assertTrue(cmp2["tamper_detected"])

    def test_fixture_tamper_non_regular_entry_detected(self):
        tree = self.make_tree()
        before = self.m.checksum_tree(tree)
        os.unlink(os.path.join(tree, "d0/b.bin"))
        os.symlink(os.path.join(tree, "d0/a.bin"),
                   os.path.join(tree, "d0/b.bin"))
        after = self.m.checksum_tree(tree)
        self.assertFalse(after["ok"])
        cmp = self.m.compare_integrity(before, after)
        self.assertTrue(cmp["tamper_detected"])

    def test_fixture_same_size_path_move_detected(self):
        tree = self.make_tree()
        before = self.m.checksum_tree(tree)
        os.rename(os.path.join(tree, "d0/a.bin"),
                  os.path.join(tree, "d1/a.bin"))
        after = self.m.checksum_tree(tree)
        cmp = self.m.compare_integrity(before, after)
        self.assertTrue(cmp["tamper_detected"])
        self.assertEqual(cmp["files_after"], cmp["files_before"])

    # --- sampling order / separate snapshots ---------------------------------
    def test_measure_records_phase_order_and_uses_immediate_snapshot(self):
        m = self.m
        calls = []

        def snap_before(cgroup, proc_root="/proc"):
            calls.append("snapshot_before_request")
            return {"memory_current": 1000, "slab_reclaimable": 500,
                    "inactive_file": 400, "file": 500,
                    "mem_available_kib": 9000, "psi_some_centi": 100,
                    "t": 1.0}

        def snap_immediate(cgroup, proc_root="/proc"):
            calls.append("snapshot_immediately_after_request")
            return {"memory_current": 800, "slab_reclaimable": 450,
                    "inactive_file": 350, "file": 400,
                    "mem_available_kib": 9002, "psi_some_centi": 120,
                    "t": 2.0}

        def snap_reread(cgroup, proc_root="/proc"):
            calls.append("snapshot_after_reread")
            return {"memory_current": 700, "slab_reclaimable": 440,
                    "inactive_file": 300, "file": 350,
                    "mem_available_kib": 9003, "psi_some_centi": 130,
                    "t": 3.0}

        snaps = iter([snap_before, snap_immediate, snap_reread])

        def read_snapshot(cgroup, proc_root="/proc"):
            fn = next(snaps)
            return fn(cgroup, proc_root)

        checks = iter([
            {"sha256": "a" * 64, "files": 3, "ok": True, "errors": []},
            {"sha256": "a" * 64, "files": 3, "ok": True, "errors": []},
        ])

        def checksum_tree(root):
            calls.append("checksum")
            return next(checks)

        write_result = {
            "requested_bytes": 300,
            "request_text": "300 swappiness=0\n",
            "requested_bytes_written": 19,
            "write_return": 19,
            "write_errno": 0,
            "write_error": None,
            "write_ok": True,
            "write_seconds": 0.0,
            "note": "fake",
        }

        def write_reclaim(cgroup, requested_bytes):
            calls.append("write_request")
            return dict(write_result)

        def timed_reread(root):
            calls.append("reread_after_request")
            return 0.1, 3

        def settle_fn():
            calls.append("settle")
            return 184

        with mock.patch.object(m, "read_snapshot", read_snapshot), \
             mock.patch.object(m, "checksum_tree", checksum_tree), \
             mock.patch.object(m, "write_reclaim", write_reclaim), \
             mock.patch.object(m, "timed_reread", timed_reread):
            report = m.measure("/fake/cgroup", "/fake/root", "/proc",
                               requested_bytes=300, settle_fn=settle_fn)

        expected = [
            "settle",
            "checksum",
            "snapshot_before_request",
            "write_request",
            "snapshot_immediately_after_request",
            "reread_after_request",
            "checksum",
            "snapshot_after_reread",
        ]
        self.assertEqual(calls, expected)
        self.assertEqual(report["sampling_order"], [
            "settle", "checksum_before", "snapshot_before_request",
            "write_request", "snapshot_immediately_after_request",
            "reread_after_request", "checksum_after",
            "snapshot_after_reread",
        ])
        # three distinct snapshots preserved
        s = report["snapshots"]
        self.assertEqual(s["before_request"]["memory_current"], 1000)
        self.assertEqual(s["immediately_after_request"]["memory_current"], 800)
        self.assertEqual(s["after_reread"]["memory_current"], 700)
        # reclaimed uses BEFORE - IMMEDIATE (not the post-reread 700)
        self.assertEqual(
            report["reclaimed"]["scope_memory_current_delta_bytes"], 200)
        self.assertEqual(
            report["reclaimed"]["scope_slab_delta_bytes"], 50)
        self.assertEqual(
            report["post_reread_delta"]["scope_memory_current_delta_bytes"],
            300)
        self.assertEqual(
            report["reclaimed"]["basis"],
            "before_request - immediately_after_request")
        self.assertTrue(report["integrity"]["checksum_unchanged"])
        self.assertFalse(report["integrity"]["tamper_detected"])

    def test_measure_marks_tamper_when_checksums_differ(self):
        m = self.m
        snap = {"memory_current": 1000, "slab_reclaimable": 500,
                "inactive_file": 400, "file": 500,
                "mem_available_kib": 9000, "psi_some_centi": 100, "t": 1.0}
        checks = iter([
            {"sha256": "b" * 64, "files": 3, "ok": True, "errors": []},
            {"sha256": "c" * 64, "files": 3, "ok": True, "errors": []},
        ])
        writes = {
            "requested_bytes": 100, "request_text": "100 swappiness=0\n",
            "requested_bytes_written": 19, "write_return": 19,
            "write_errno": 0, "write_error": None, "write_ok": True,
            "write_seconds": 0.0, "note": "fake",
        }
        with mock.patch.object(m, "read_snapshot", lambda *a, **k: dict(snap)), \
             mock.patch.object(m, "checksum_tree",
                               lambda root: next(checks)), \
             mock.patch.object(m, "write_reclaim",
                               lambda *a, **k: dict(writes)), \
             mock.patch.object(m, "timed_reread", lambda root: (0.1, 3)):
            report = m.measure("/fake", "/fake", "/proc",
                               requested_bytes=100, settle_fn=lambda: 184)
        self.assertTrue(report["integrity"]["tamper_detected"])
        self.assertFalse(report["integrity"]["checksum_unchanged"])

    def test_write_reclaim_records_real_write_return_and_eagain(self):
        m = self.m
        tmp = tempfile.mkdtemp(prefix="r9-slab-write-")
        self.addCleanup(shutil.rmtree, tmp, True)
        cgroup = os.path.join(tmp, "cg")
        os.mkdir(cgroup)
        reclaim = os.path.join(cgroup, "memory.reclaim")
        open(reclaim, "w").close()
        ok = m.write_reclaim(cgroup, 8192)
        self.assertTrue(ok["write_ok"])
        self.assertEqual(ok["write_return"], len(ok["request_text"].encode()))
        self.assertEqual(ok["write_errno"], 0)
        self.assertIsNone(ok["write_error"])
        # the exact text written is bytes (not divided by 1024)
        self.assertEqual(ok["request_text"], "8192 swappiness=0\n")
        with open(reclaim) as f:
            self.assertEqual(f.read(), "8192 swappiness=0\n")
        # EAGAIN must be recorded, not raised
        with mock.patch("os.write", side_effect=OSError(
                errno.EAGAIN, "Resource temporarily unavailable")):
            fail = m.write_reclaim(cgroup, 8192)
        self.assertFalse(fail["write_ok"])
        self.assertEqual(fail["write_return"], -1)
        self.assertEqual(fail["write_errno"], errno.EAGAIN)
        self.assertEqual(fail["write_error"], "EAGAIN")

    def test_eagain_verdict_is_failure_not_verified(self):
        m = self.m
        snap = {"memory_current": 1000, "slab_reclaimable": 500,
                "inactive_file": 400, "file": 500,
                "mem_available_kib": 9000, "psi_some_centi": 100, "t": 1.0}
        good = {"sha256": "d" * 64, "files": 3, "ok": True, "errors": []}
        fail = {
            "requested_bytes": 1000, "request_text": "1000 swappiness=0\n",
            "requested_bytes_written": 20, "write_return": -1,
            "write_errno": errno.EAGAIN, "write_error": "EAGAIN",
            "write_ok": False, "write_seconds": 0.0, "note": "fake",
        }
        with mock.patch.object(m, "read_snapshot", lambda *a, **k: dict(snap)), \
             mock.patch.object(m, "checksum_tree", lambda root: dict(good)), \
             mock.patch.object(m, "write_reclaim",
                               lambda *a, **k: dict(fail)), \
             mock.patch.object(m, "timed_reread", lambda root: (0.1, 3)):
            report = m.measure("/fake", "/fake", "/proc",
                               requested_bytes=1000, settle_fn=lambda: 184)
        self.assertFalse(report["request"]["write_ok"])
        self.assertIn("EAGAIN", report["slab_candidate_verdict"])
        self.assertTrue(report["slab_candidate_verdict"].startswith("FAILED"))

    def test_read_snapshot_reads_fake_proc_and_cgroup(self):
        m = self.m
        tmp = tempfile.mkdtemp(prefix="r9-slab-snap-")
        self.addCleanup(shutil.rmtree, tmp, True)
        cg = os.path.join(tmp, "cg")
        os.mkdir(cg)
        with open(os.path.join(cg, "memory.stat"), "w") as f:
            f.write("file 10\ninactive_file 7\nactive_file 3\n"
                    "slab_reclaimable 5\n")
        with open(os.path.join(cg, "memory.current"), "w") as f:
            f.write("99\n")
        proc = os.path.join(tmp, "proc")
        os.makedirs(os.path.join(proc, "pressure"))
        with open(os.path.join(proc, "meminfo"), "w") as f:
            f.write("MemTotal: 100\nMemAvailable: 77 kB\n")
        with open(os.path.join(proc, "pressure", "memory"), "w") as f:
            f.write("some avg10=12.34 avg60=0.00 avg300=0.00 total=0\n")
        snap = m.read_snapshot(cg, proc)
        self.assertEqual(snap["memory_current"], 99)
        self.assertEqual(snap["file"], 10)
        self.assertEqual(snap["inactive_file"], 7)
        self.assertEqual(snap["slab_reclaimable"], 5)
        self.assertEqual(snap["mem_available_kib"], 77)
        self.assertEqual(snap["psi_some_centi"], 1234)

    def test_cli_dry_run_still_works(self):
        import subprocess
        script = os.path.join(ROOT, "scripts", "r9_1_slab_verify.py")
        r = subprocess.run(["python3", script, "--dry-run"],
                           capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("SHA-256", r.stdout)


if __name__ == "__main__":
    unittest.main()
