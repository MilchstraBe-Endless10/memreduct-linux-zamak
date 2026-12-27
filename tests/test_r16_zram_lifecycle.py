"""R16: safe zram lifecycle tool (scripts/r16_zram_lifecycle.py).

All tests use a fake /proc + /sys + /dev tree and a mock command runner.
No test touches the real host swap/ZRAM configuration or runs mkswap/swapon.
"""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
import r16_zram_lifecycle as lc  # noqa: E402

MIB = 1024 * 1024
GIB = 1024 * MIB


class LifecycleFixture:
    def __init__(self, tmp, active=False, zram1_dirty=False):
        self.root = os.path.join(tmp, "root")
        self.dev_root = os.path.join(self.root, "dev")
        os.makedirs(os.path.join(self.root, "proc/pressure"), exist_ok=True)
        os.makedirs(os.path.join(self.root, "sys/class/zram-control"),
                    exist_ok=True)
        os.makedirs(self.dev_root, exist_ok=True)
        self.write("proc/meminfo",
                   "MemTotal: 4194304 kB\nMemAvailable: 1048576 kB\n")
        self.write("proc/pressure/memory",
                   "some avg10=1.00 avg60=1.00 avg300=1.00 total=0\n"
                   "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
        self.write("sys/class/zram-control/hot_add", "1\n")
        self.make_zram("zram0", dev="252:0", disksize=16 * GIB,
                       orig=1 * GIB, compr=256 * MIB, used=256 * MIB,
                       limit=0, max_used=512 * MIB, algo="[zstd] lzo")
        self.make_zram("zram1", dev="252:1",
                       disksize=(1 * GIB if (active or zram1_dirty) else 0),
                       orig=(100 * MIB if active else 0),
                       compr=(50 * MIB if active else 0),
                       used=(40 * MIB if active else 0),
                       limit=512 * MIB,
                       max_used=(50 * MIB if active else 0),
                       algo="[zstd] lzo")
        self.write("dev/zram0", "mock\n")
        self.write("dev/zram1", "mock\n")
        swaps = ["Filename\tType\tSize\tUsed\tPriority"]
        swaps.append("/swap/swapfile\tfile\t1048576\t1024\t0")
        swaps.append("/dev/zram0\tpartition\t16777216\t16384\t100")
        if active:
            swaps.append("/dev/zram1\tpartition\t1048576\t1024\t200")
        self.write("proc/swaps", "\n".join(swaps) + "\n")

    def write(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="ascii") as fh:
            fh.write(text)

    def make_zram(self, name, dev, disksize, orig, compr, used, limit,
                  max_used, algo):
        base = f"sys/block/{name}"
        self.write(f"{base}/dev", dev + "\n")
        self.write(f"{base}/disksize", f"{disksize}\n")
        self.write(f"{base}/comp_algorithm", algo + "\n")
        self.write(f"{base}/mm_stat",
                   f"{orig} {compr} {used} {limit} {max_used} 0 0 0 0\n")
        self.write(f"{base}/io_stat", "0 0 0 0\n")

    def config(self, **over):
        cfg = {
            "disksize": 1 * GIB,
            "algorithm": "zstd",
            "priority": 200,
            "mem_limit": 512 * MIB,
        }
        cfg.update(over)
        return cfg


def mock_swapon_runner(fixture, fail_on=None, calls=None):
    def run(args):
        if calls is not None:
            calls.append(list(args))
        if fail_on and args[0] == fail_on:
            return {"rc": 1, "stdout": "", "stderr": "injected failure",
                    "mock": True}
        if args[0] == "swapon":
            dev = args[-1]
            name = os.path.basename(dev)
            path = os.path.join(fixture.root, "proc/swaps")
            with open(path, "a", encoding="ascii") as fh:
                fh.write(f"/dev/{name}\tpartition\t1048576\t1024\t200\n")
        return {"rc": 0, "stdout": "", "stderr": "", "mock": True}
    return run


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="r16-lifecycle-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_status_reports_identity_capacity_and_room(self):
        fx = LifecycleFixture(self.tmp, active=True)
        out = lc.status_report(fx.root, fx.dev_root, "zram1")
        self.assertTrue(out["read_only"])
        self.assertTrue(out["identity"]["ok"])
        st = out["status"]
        self.assertTrue(st["active"])
        self.assertEqual(st["disksize"], 1 * GIB)
        self.assertEqual(st["algorithm"], "zstd")
        self.assertEqual(st["room_after_reserve_bytes"],
                         512 * MIB - 40 * MIB - 256 * MIB)
        self.assertAlmostEqual(st["physical_ratio_orig_to_used"], 2.5)
        self.assertTrue(st["io_healthy"])
        self.assertTrue(st["capacity_ok"])
        self.assertTrue(st["healthy"])
        self.assertEqual([d["name"] for d in out["zram_devices"]],
                         ["zram0", "zram1"])

    def test_identity_rejects_zram0_missing_node_and_dev_mismatch(self):
        fx = LifecycleFixture(self.tmp, active=True)
        r0 = lc.check_device_identity(fx.root, fx.dev_root, "zram0")
        self.assertFalse(r0["ok"])
        self.assertIn("zram0_is_protected_system_device", r0["reasons"])
        os.unlink(os.path.join(fx.dev_root, "zram1"))
        r1 = lc.check_device_identity(fx.root, fx.dev_root, "zram1")
        self.assertIn("dev_node_missing", r1["reasons"])
        fx.write("dev/zram1", "mock\n")
        r2 = lc.check_device_identity(fx.root, fx.dev_root, "zram1",
                                      expected_major_minor="252:9")
        self.assertIn("sysfs_dev_mismatch", r2["reasons"])

    def test_conflict_active_mismatch_refuses(self):
        fx = LifecycleFixture(self.tmp, active=True)
        cfg = fx.config(priority=100)
        c = lc.check_conflicts(fx.root, "zram1", cfg)
        self.assertFalse(c["ok"])
        self.assertEqual(c["action"], "refuse")
        self.assertIn("active_config_mismatch", c["reasons"])
        self.assertIn("priority_mismatch", c["reasons"])
        pre = lc.preflight_create(fx.root, fx.dev_root, "zram1", cfg)
        self.assertFalse(pre["ok"])

    def test_conflict_inactive_dirty_refuses(self):
        fx = LifecycleFixture(self.tmp, active=False, zram1_dirty=True)
        c = lc.check_conflicts(fx.root, "zram1", fx.config())
        self.assertFalse(c["ok"])
        self.assertEqual(c["action"], "refuse")
        self.assertIn("inactive_device_dirty", c["reasons"])

    def test_conflict_priority_collision_refuses(self):
        fx = LifecycleFixture(self.tmp, active=False)
        with open(os.path.join(fx.root, "proc/swaps"), "a",
                  encoding="ascii") as fh:
            fh.write("/dev/zram9\tpartition\t1048576\t1024\t200\n")
        c = lc.check_conflicts(fx.root, "zram1", fx.config())
        self.assertFalse(c["ok"])
        self.assertIn("priority_conflict", c["reasons"])

    def test_create_requires_execute_and_owner_approval(self):
        fx = LifecycleFixture(self.tmp, active=False)
        calls = []
        out = lc.create_zram(fx.root, fx.dev_root, "zram1", fx.config(),
                             execute=False, owner_approved=True,
                             runner=mock_swapon_runner(fx, calls=calls))
        self.assertTrue(out["refused"])
        self.assertEqual(out["reason"],
                         "execute_and_owner_approved_required")
        self.assertEqual(calls, [])
        out2 = lc.create_zram(fx.root, fx.dev_root, "zram1", fx.config(),
                              execute=True, owner_approved=False,
                              runner=mock_swapon_runner(fx, calls=calls))
        self.assertTrue(out2["refused"])
        self.assertEqual(calls, [])
        self.assertEqual(lc.read_zram_status(fx.root, "zram1")["disksize"], 0)

    def test_create_inactive_device_idempotent_and_records_state(self):
        fx = LifecycleFixture(self.tmp, active=False)
        state = os.path.join(self.tmp, "state.json")
        calls = []
        out = lc.create_zram(fx.root, fx.dev_root, "zram1", fx.config(),
                             execute=True, owner_approved=True,
                             state_file=state,
                             runner=mock_swapon_runner(fx, calls=calls))
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["result"], "configured")
        self.assertEqual([c[0] for c in calls], ["mkswap", "swapon"])
        self.assertEqual(calls[1][-1], os.path.join(fx.dev_root, "zram1"))
        self.assertTrue(os.path.exists(state))
        with open(state, encoding="utf-8") as fh:
            saved = json.load(fh)
        self.assertEqual(saved["result"], "configured")
        self.assertTrue(saved["final_status"]["active"])
        calls.clear()
        out2 = lc.create_zram(fx.root, fx.dev_root, "zram1", fx.config(),
                              execute=True, owner_approved=True,
                              state_file=state,
                              runner=mock_swapon_runner(fx, calls=calls))
        self.assertTrue(out2["ok"])
        self.assertEqual(out2["result"], "already_configured")
        self.assertFalse(out2["side_effects"])
        self.assertEqual(calls, [])

    def test_create_failure_stops_and_records_partial_state(self):
        fx = LifecycleFixture(self.tmp, active=False)
        state = os.path.join(self.tmp, "state.json")
        calls = []
        out = lc.create_zram(fx.root, fx.dev_root, "zram1", fx.config(),
                             execute=True, owner_approved=True,
                             state_file=state,
                             runner=mock_swapon_runner(fx, fail_on="swapon",
                                                       calls=calls))
        self.assertFalse(out["ok"])
        self.assertEqual(out["result"], "failed")
        self.assertEqual(out["failed_step"], "swapon")
        self.assertEqual([c[0] for c in calls], ["mkswap", "swapon"])
        self.assertTrue(out["recovery_required"])
        self.assertFalse(out["safe_to_auto_rollback"])
        self.assertIn("partial_state", out)
        self.assertTrue(os.path.exists(state))
        with open(state, encoding="utf-8") as fh:
            saved = json.load(fh)
        self.assertEqual(saved["failed_step"], "swapon")
        self.assertNotIn("swapoff", [c[0] for c in calls])

    def test_create_hot_add_identity_mismatch_refuses(self):
        fx = LifecycleFixture(self.tmp, active=False)
        shutil.rmtree(os.path.join(fx.root, "sys/block/zram1"))
        os.unlink(os.path.join(fx.dev_root, "zram1"))
        fx.write("sys/class/zram-control/hot_add", "2\n")
        pre = lc.preflight_create(fx.root, fx.dev_root, "zram1", fx.config())
        self.assertTrue(pre["ok"], pre)
        self.assertEqual(pre["action"], "hot_add_and_configure")
        orig_write = lc._write_text

        def keep_hot_add(path, value):
            if path.endswith("hot_add"):
                return
            return orig_write(path, value)

        with mock.patch.object(lc, "_write_text", side_effect=keep_hot_add):
            out = lc.create_zram(fx.root, fx.dev_root, "zram1", fx.config(),
                                 execute=True, owner_approved=True,
                                 runner=mock_swapon_runner(fx))
        self.assertFalse(out["ok"])
        self.assertEqual(out["failed_step"], "hot_add_identity")
        self.assertIn("expected '1'", out["error"])

    def test_create_hot_add_post_identity_failure_stops(self):
        fx = LifecycleFixture(self.tmp, active=False)
        shutil.rmtree(os.path.join(fx.root, "sys/block/zram1"))
        os.unlink(os.path.join(fx.dev_root, "zram1"))
        out = lc.create_zram(fx.root, fx.dev_root, "zram1", fx.config(),
                             execute=True, owner_approved=True,
                             runner=mock_swapon_runner(fx))
        self.assertFalse(out["ok"])
        self.assertEqual(out["failed_step"], "post_hot_add_identity")

    def test_set_limit_idempotent_and_refuses_increase_or_cap(self):
        fx = LifecycleFixture(self.tmp, active=True)
        out = lc.set_limit(fx.root, fx.dev_root, "zram1", 512 * MIB,
                           execute=True, owner_approved=True)
        self.assertTrue(out["ok"])
        self.assertEqual(out["result"], "already_set")
        self.assertFalse(out["side_effects"])
        inc = lc.set_limit(fx.root, fx.dev_root, "zram1", 600 * MIB,
                           execute=True, owner_approved=True,
                           max_bytes=1 * GIB)
        self.assertFalse(inc["ok"])
        self.assertIn("increase_not_authorized", inc["reasons"])
        cap = lc.set_limit(fx.root, fx.dev_root, "zram1", 1 * GIB,
                           execute=True, owner_approved=True,
                           allow_increase=True)
        self.assertFalse(cap["ok"])
        self.assertIn("limit_exceeds_cap", cap["reasons"])
        bad = lc.set_limit(fx.root, fx.dev_root, "zram1", 0,
                           execute=True, owner_approved=True)
        self.assertFalse(bad["ok"])
        self.assertIn("invalid_target_bytes", bad["reasons"])

    def test_restore_preflight_requires_headroom_psi_and_no_marker(self):
        fx = LifecycleFixture(self.tmp, active=True)
        out = lc.restore_preflight(fx.root, fx.dev_root, "zram1")
        self.assertTrue(out["ok"], out)
        self.assertTrue(out["safe_to_restore"])
        self.assertEqual(out["required_mem_available_bytes"],
                         40 * MIB + 512 * MIB)
        fx.write("proc/meminfo",
                 "MemTotal: 4194304 kB\nMemAvailable: 102400 kB\n")
        low = lc.restore_preflight(fx.root, fx.dev_root, "zram1")
        self.assertFalse(low["ok"])
        self.assertIn("mem_available_below_used_plus_headroom",
                      low["reasons"])
        fx.write("proc/meminfo",
                 "MemTotal: 4194304 kB\nMemAvailable: 1048576 kB\n")
        fx.write("proc/pressure/memory",
                 "some avg10=12.00 avg60=1.00 avg300=1.00 total=0\n")
        high = lc.restore_preflight(fx.root, fx.dev_root, "zram1")
        self.assertIn("psi_high", high["reasons"])
        fx.write("proc/pressure/memory",
                 "some avg10=1.00 avg60=1.00 avg300=1.00 total=0\n")
        marker = os.path.join(self.tmp, "experiment.active")
        open(marker, "w").close()
        marked = lc.restore_preflight(fx.root, fx.dev_root, "zram1",
                                      experiment_marker=marker)
        self.assertIn("experiment_marker_present", marked["reasons"])

    def test_cli_status_and_refusals(self):
        fx = LifecycleFixture(self.tmp, active=True)
        script = str(SCRIPTS / "r16_zram_lifecycle.py")
        r = subprocess.run(
            [sys.executable, script, "--root", fx.root,
             "--dev-root", fx.dev_root, "status"],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertTrue(data["read_only"])
        self.assertTrue(data["status"]["active"])
        r2 = subprocess.run(
            [sys.executable, script, "--root", fx.root,
             "--dev-root", fx.dev_root, "create"],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(r2.returncode, 2)
        self.assertTrue(json.loads(r2.stdout)["refused"])
        r3 = subprocess.run(
            [sys.executable, script, "--root", fx.root,
             "--dev-root", fx.dev_root, "restore-preflight"],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertTrue(json.loads(r3.stdout)["safe_to_restore"])


if __name__ == "__main__":
    unittest.main()
