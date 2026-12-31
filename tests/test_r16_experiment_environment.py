"""R16: independent experiment environment plan/preflight/prepare/cleanup.

Read-only tests for plan/preflight; prepare/cleanup tests use a fixture root
and a temporary work directory.  No VM is started, no image is downloaded,
and no host swap/ZRAM setting is changed.
"""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
import r16_experiment_environment as env  # noqa: E402
import r16_zram_lifecycle as lc  # noqa: E402

MIB = 1024 * 1024
GIB = 1024 * MIB


class FakeStat:
    def __init__(self, free_bytes):
        self.f_bavail = free_bytes // 4096
        self.f_frsize = 4096


def make_fixture(tmp, mem_total_gib=4, mem_avail_gib=1, psi=1.0):
    root = os.path.join(tmp, "root")
    os.makedirs(os.path.join(root, "proc/pressure"), exist_ok=True)
    os.makedirs(os.path.join(root, "sys/fs/cgroup"), exist_ok=True)
    os.makedirs(os.path.join(root, "sys/class/zram-control"), exist_ok=True)
    os.makedirs(os.path.join(root, "sys/block/zram0"), exist_ok=True)
    os.makedirs(os.path.join(root, "sys/block/zram1"), exist_ok=True)
    os.makedirs(os.path.join(root, "dev"), exist_ok=True)
    with open(os.path.join(root, "proc/meminfo"), "w", encoding="ascii") as fh:
        fh.write(f"MemTotal: {mem_total_gib * 1024 * 1024} kB\n"
                 f"MemAvailable: {mem_avail_gib * 1024 * 1024} kB\n")
    with open(os.path.join(root, "proc/pressure/memory"), "w",
              encoding="ascii") as fh:
        fh.write(f"some avg10={psi:.2f} avg60=1.00 avg300=1.00 total=0\n"
                 "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
    with open(os.path.join(root, "sys/fs/cgroup/cgroup.controllers"), "w",
              encoding="ascii") as fh:
        fh.write("cpuset cpu io memory pids\n")
    with open(os.path.join(root, "sys/class/zram-control/hot_add"), "w",
              encoding="ascii") as fh:
        fh.write("1\n")
    for name, dev in (("zram0", "252:0"), ("zram1", "252:1")):
        base = os.path.join(root, "sys/block", name)
        with open(os.path.join(base, "dev"), "w", encoding="ascii") as fh:
            fh.write(dev + "\n")
        with open(os.path.join(base, "disksize"), "w", encoding="ascii") as fh:
            fh.write("0\n")
        with open(os.path.join(base, "comp_algorithm"), "w",
                  encoding="ascii") as fh:
            fh.write("[zstd] lzo\n")
        with open(os.path.join(base, "mm_stat"), "w", encoding="ascii") as fh:
            fh.write("0 0 0 536870912 0 0 0 0 0\n")
        with open(os.path.join(base, "io_stat"), "w", encoding="ascii") as fh:
            fh.write("0 0 0 0\n")
        with open(os.path.join(root, "dev", name), "w", encoding="ascii") as fh:
            fh.write("mock\n")
    with open(os.path.join(root, "proc/swaps"), "w", encoding="ascii") as fh:
        fh.write("Filename\tType\tSize\tUsed\tPriority\n"
                 "/swap/swapfile\tfile\t1048576\t1024\t0\n")
    return root


def all_tools(_name):
    return "/usr/bin/mock"


def mock_runner(args):
    return {"rc": 0, "stdout": "", "stderr": "", "mock": True}


class EnvironmentTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="r16-env-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_script(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "r16_experiment_environment.py"),
             *args], capture_output=True, text=True, timeout=30)

    def test_plan_has_stage1_and_stage3_budgets(self):
        r = self.run_script("plan")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertTrue(data["read_only"])
        plan = data["plan"]
        s1 = plan["stages"]["stage1"]
        self.assertEqual(s1["vcpu"], 2)
        self.assertEqual(s1["ram_mib_min"], 2048)
        self.assertEqual(s1["ram_mib_max"], 4096)
        self.assertEqual(s1["zram_mib_min"], 512)
        self.assertEqual(s1["zram_mib_max"], 1024)
        self.assertEqual(s1["disk_swap_mib"], 1024)
        self.assertIn("independent kernel", s1["kernel"])
        s3 = plan["stages"]["stage3"]
        self.assertEqual(s3["ram_gib"], 16)
        self.assertIn("representative desktop", s3["workload"])
        self.assertIn("repeatable", s3["workload_repeatability"])
        self.assertIn("independent performance", s3["measurement"])
        self.assertGreaterEqual(
            plan["resource_budget"]["host_min_mem_available_mib"], 8192)
        self.assertIn("stop_conditions", plan)
        self.assertIn("owner_approval_required", plan)

    def test_preflight_is_read_only_and_reports_blockers(self):
        r = self.run_script("preflight")
        self.assertEqual(r.returncode, 0, r.stderr)
        pf = json.loads(r.stdout)
        self.assertTrue(pf["read_only"])
        self.assertIsInstance(pf["blocked"], bool)
        self.assertIsInstance(pf["reasons"], list)
        self.assertIn("namespaces_share_host_kernel_and_swap",
                      pf["caveats"])
        self.assertTrue(pf["r16"]["read_only"])
        self.assertTrue(pf["r16"]["no_host_changes"])
        self.assertIn("mem_available_bytes", pf["host"])
        self.assertIn("qemu-system-x86_64", pf["environment"]["binaries"])

    def test_prepare_requires_execute_owner_and_inside_flag(self):
        root = make_fixture(self.tmp)
        workdir = os.path.join(self.tmp, "work")
        out = env.prepare_environment(
            root, os.path.join(root, "dev"), workdir,
            execute=False, owner_approved=True, inside_isolated_vm=True,
            which_fn=all_tools, statvfs_fn=lambda p: FakeStat(10 * GIB))
        self.assertTrue(out["refused"])
        self.assertFalse(os.path.exists(workdir))
        out2 = env.prepare_environment(
            root, os.path.join(root, "dev"), workdir,
            execute=True, owner_approved=False, inside_isolated_vm=True,
            which_fn=all_tools, statvfs_fn=lambda p: FakeStat(10 * GIB))
        self.assertTrue(out2["refused"])
        out3 = env.prepare_environment(
            "/", "/dev", workdir, execute=True, owner_approved=True,
            inside_isolated_vm=False, which_fn=all_tools,
            statvfs_fn=lambda p: FakeStat(10 * GIB))
        self.assertTrue(out3["refused"])
        self.assertEqual(out3["reason"], "inside_isolated_vm_flag_required")
        self.assertFalse(os.path.exists(workdir))

    def test_prepare_creates_manifest_and_checks(self):
        root = make_fixture(self.tmp)
        workdir = os.path.join(self.tmp, "work")
        out = env.prepare_environment(
            root, os.path.join(root, "dev"), workdir,
            execute=True, owner_approved=True, inside_isolated_vm=True,
            which_fn=all_tools, statvfs_fn=lambda p: FakeStat(10 * GIB))
        self.assertTrue(out["ok"], out)
        self.assertTrue(out["checks"]["ok"])
        self.assertTrue(out["checks"]["cgroup_v2"])
        self.assertTrue(out["checks"]["zram_control"])
        self.assertTrue(all(out["checks"]["tools"].values()))
        self.assertTrue(os.path.exists(out["manifest"]))
        for sub in ("evidence", "fixtures", "state"):
            self.assertTrue(os.path.isdir(os.path.join(workdir, sub)))
        with open(out["manifest"], encoding="utf-8") as fh:
            manifest = json.load(fh)
        self.assertEqual(manifest["managed_by"], env.MANAGED_BY)
        self.assertTrue(manifest["ok"])
        self.assertIsNone(manifest["zram_result"])

    def test_prepare_refuses_low_memory_or_missing_cgroup(self):
        root = make_fixture(self.tmp, mem_total_gib=1, mem_avail_gib=1)
        workdir = os.path.join(self.tmp, "work")
        out = env.prepare_environment(
            root, os.path.join(root, "dev"), workdir,
            execute=True, owner_approved=True, inside_isolated_vm=True,
            which_fn=all_tools, statvfs_fn=lambda p: FakeStat(10 * GIB))
        self.assertFalse(out["ok"])
        self.assertTrue(out["refused"])
        self.assertIn("vm_mem_total_below_2gib", out["checks"]["reasons"])
        self.assertFalse(os.path.exists(workdir))
        root2 = make_fixture(self.tmp + "/b")
        os.unlink(os.path.join(root2, "sys/fs/cgroup/cgroup.controllers"))
        out2 = env.prepare_environment(
            root2, os.path.join(root2, "dev"), workdir,
            execute=True, owner_approved=True, inside_isolated_vm=True,
            which_fn=all_tools, statvfs_fn=lambda p: FakeStat(10 * GIB))
        self.assertIn("cgroup_v2_missing", out2["checks"]["reasons"])

    def test_prepare_configure_zram_delegates_to_lifecycle(self):
        root = make_fixture(self.tmp)
        workdir = os.path.join(self.tmp, "work")
        out = env.prepare_environment(
            root, os.path.join(root, "dev"), workdir,
            execute=True, owner_approved=True, inside_isolated_vm=True,
            configure_zram=True, which_fn=all_tools,
            statvfs_fn=lambda p: FakeStat(10 * GIB), runner=mock_runner)
        # The mock runner does not update /proc/swaps, so swapon verification
        # must fail closed and the manifest must record the partial result.
        self.assertFalse(out["ok"])
        self.assertEqual(out["reason"], "zram_configuration_failed")
        self.assertFalse(out["zram_result"]["ok"])
        self.assertTrue(os.path.exists(os.path.join(
            workdir, env.MANIFEST_NAME)))

    def test_cleanup_requires_manifest_and_approval(self):
        root = make_fixture(self.tmp)
        workdir = os.path.join(self.tmp, "work")
        out = env.prepare_environment(
            root, os.path.join(root, "dev"), workdir,
            execute=True, owner_approved=True, inside_isolated_vm=True,
            which_fn=all_tools, statvfs_fn=lambda p: FakeStat(10 * GIB))
        self.assertTrue(out["ok"])
        plan = env.cleanup_environment(workdir, execute=False,
                                       owner_approved=True)
        self.assertTrue(plan["refused"])
        self.assertTrue(os.path.isdir(workdir))
        done = env.cleanup_environment(workdir, execute=True,
                                       owner_approved=True)
        self.assertTrue(done["ok"])
        self.assertFalse(os.path.exists(workdir))
        other = os.path.join(self.tmp, "other")
        os.makedirs(other)
        bad = env.cleanup_environment(other, execute=True,
                                      owner_approved=True)
        self.assertTrue(bad["refused"])
        self.assertEqual(bad["reason"], "managed_manifest_missing")

    def test_cli_prepare_and_cleanup_refuse_without_approval(self):
        workdir = os.path.join(self.tmp, "work")
        r = self.run_script("prepare", "--workdir", workdir)
        self.assertEqual(r.returncode, 2)
        self.assertTrue(json.loads(r.stdout)["refused"])
        self.assertFalse(os.path.exists(workdir))
        r2 = self.run_script("cleanup", "--workdir", workdir)
        self.assertEqual(r2.returncode, 2)
        self.assertTrue(json.loads(r2.stdout)["refused"])


if __name__ == "__main__":
    unittest.main()
