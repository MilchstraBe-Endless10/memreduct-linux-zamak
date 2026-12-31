"""R21: anon/ZRAM productization policy, audit fields, and read-only preflight.

These tests are deterministic and non-privileged: fake-root preflight fixtures,
CLI help/conflict checks, source contracts, and documentation presence.  No
test touches a live cgroup, Swap, ZRAM, or /proc/sys/vm/drop_caches.
"""

import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
NATIVE = ROOT / "native"
SCRIPTS = ROOT / "scripts"
PRODUCT_C = (NATIVE / "product_clean.c").read_text(encoding="utf-8")
PRODUCT_H = (NATIVE / "product_clean.h").read_text(encoding="utf-8")
BRIDGE_C = (NATIVE / "balance_bridge.c").read_text(encoding="utf-8")
CLI_C = (NATIVE / "memreduct_cli.c").read_text(encoding="utf-8")
MAIN_ZM = (ROOT / "src" / "main.zm").read_text(encoding="utf-8")
INSTALL_SH = (SCRIPTS / "install-arch.sh").read_text(encoding="utf-8")
PREFLIGHT_SH = (SCRIPTS / "check-anon-preflight.sh").read_text(encoding="utf-8")


def _parse_output(text):
    values = {}
    for line in text.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key] = value
    return values


class AnonPreflightScriptTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="r21-preflight-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = self.tmp / "root"
        (self.root / "sys/fs/cgroup").mkdir(parents=True)
        (self.root / "proc").mkdir(parents=True)
        (self.root / "sys/block/zram0").mkdir(parents=True)
        (self.root / "sys/fs/cgroup/cgroup.controllers").write_text(
            "cpu memory pids\n")
        (self.root / "proc/swaps").write_text(
            "Filename\tType\tSize\tUsed\tPriority\n"
            "/dev/zram0\tpartition\t1048576\t0\t100\n")
        self.write_zram("zram0", disksize=1024 * 1024 * 1024,
                        orig=512 * 1024 * 1024, compr=128 * 1024 * 1024,
                        used=128 * 1024 * 1024, limit=512 * 1024 * 1024,
                        failed_reads=0, failed_writes=0)

    def write_zram(self, name, **values):
        path = self.root / "sys/block" / name
        path.mkdir(parents=True, exist_ok=True)
        (path / "disksize").write_text(f"{values['disksize']}\n")
        (path / "mm_stat").write_text(
            f"{values['orig']} {values['compr']} {values['used']} "
            f"{values['limit']} {values['used']} 0 0 0 0\n")
        (path / "io_stat").write_text(
            f"{values['failed_reads']} {values['failed_writes']} 0 0\n")

    def run_preflight(self):
        env = os.environ.copy()
        env["ANON_PREFLIGHT_ROOT"] = str(self.root)
        ran = subprocess.run(
            ["bash", str(SCRIPTS / "check-anon-preflight.sh")],
            env=env, capture_output=True, text=True, timeout=30)
        return ran, _parse_output(ran.stdout)

    def test_healthy_fake_root_is_ready_and_read_only(self):
        ran, v = self.run_preflight()
        self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
        self.assertEqual(v["anon_policy"], "opt_in")
        self.assertEqual(v["anon_default"], "off")
        self.assertEqual(v["cgroup_v2"], "yes")
        self.assertEqual(v["swap_status"], "readable")
        self.assertEqual(v["swap_devices"], "1")
        self.assertEqual(v["disk_swap"], "no")
        self.assertEqual(v["zram_devices"], "1")
        self.assertEqual(v["zram_healthy_devices"], "1")
        self.assertEqual(v["zram_unhealthy_devices"], "0")
        self.assertEqual(v["zram_unknown_devices"], "0")
        self.assertEqual(v["zram_swap_devices"], "1")
        self.assertEqual(v["zram_room_logical_bytes"], str(512 * 1024 * 1024))
        self.assertEqual(v["zram_room_anon_bytes"], str(512 * 1024 * 1024))
        self.assertEqual(v["zram_room_physical_bytes"], str(128 * 1024 * 1024))
        self.assertEqual(v["anon_runtime_ready"], "yes")
        self.assertEqual(v["install"], "not_run")

    def test_unhealthy_zram_fails_closed(self):
        self.write_zram("zram0", disksize=1024 * 1024 * 1024,
                        orig=0, compr=0, used=0, limit=0,
                        failed_reads=2, failed_writes=0)
        ran, v = self.run_preflight()
        self.assertNotEqual(ran.returncode, 0)
        self.assertEqual(v["zram_healthy_devices"], "0")
        self.assertEqual(v["zram_unhealthy_devices"], "1")
        self.assertEqual(v["anon_runtime_ready"], "no")

    def test_malformed_mm_stat_is_unknown_and_fails_closed(self):
        (self.root / "sys/block/zram0/mm_stat").write_text("1 2\n")
        ran, v = self.run_preflight()
        self.assertNotEqual(ran.returncode, 0)
        self.assertEqual(v["zram_healthy_devices"], "0")
        self.assertEqual(v["zram_unknown_devices"], "1")
        self.assertEqual(v["anon_runtime_ready"], "unknown")

    def test_full_zram_pool_is_not_ready(self):
        cases = (
            # Finite memory limit fully consumed.
            dict(disksize=1024 * 1024 * 1024, orig=0, compr=0,
                 used=512 * 1024 * 1024, limit=512 * 1024 * 1024),
            # Unlimited device with no logical room left.
            dict(disksize=1024 * 1024 * 1024, orig=1024 * 1024 * 1024,
                 compr=128 * 1024 * 1024, used=128 * 1024 * 1024, limit=0),
        )
        for values in cases:
            self.write_zram("zram0", failed_reads=0, failed_writes=0,
                            **values)
            ran, v = self.run_preflight()
            self.assertNotEqual(ran.returncode, 0, values)
            self.assertEqual(v["zram_room_anon_bytes"], "0", values)
            self.assertEqual(v["anon_runtime_ready"], "no", values)

    def test_missing_telemetry_stays_unknown_and_fails_closed(self):
        empty = self.tmp / "empty-root"
        empty.mkdir()
        env = os.environ.copy()
        env["ANON_PREFLIGHT_ROOT"] = str(empty)
        ran = subprocess.run(
            ["bash", str(SCRIPTS / "check-anon-preflight.sh")],
            env=env, capture_output=True, text=True, timeout=30)
        v = _parse_output(ran.stdout)
        self.assertNotEqual(ran.returncode, 0)
        self.assertEqual(v["cgroup_v2"], "unknown")
        self.assertEqual(v["swap_status"], "unknown")
        self.assertEqual(v["zram_devices"], "0")
        self.assertEqual(v["anon_runtime_ready"], "unknown")
        self.assertEqual(v["anon_policy"], "opt_in")
        self.assertEqual(v["install"], "not_run")

    def test_unreadable_zram_is_unknown_not_zero(self):
        (self.root / "sys/block/zram0/io_stat").unlink()
        ran, v = self.run_preflight()
        self.assertNotEqual(ran.returncode, 0)
        self.assertEqual(v["zram_unknown_devices"], "1")
        self.assertEqual(v["anon_runtime_ready"], "unknown")

    def test_disk_swap_is_reported_separately(self):
        (self.root / "proc/swaps").write_text(
            "Filename\tType\tSize\tUsed\tPriority\n"
            "/dev/zram0\tpartition\t1048576\t0\t100\n"
            "/dev/sda2\tpartition\t2097152\t0\t-2\n")
        ran, v = self.run_preflight()
        self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
        self.assertEqual(v["swap_devices"], "2")
        self.assertEqual(v["disk_swap"], "yes")
        self.assertEqual(v["zram_swap_devices"], "1")

    def test_script_contains_no_host_mutation_commands(self):
        for forbidden in ("swapoff", "drop_caches", "sysctl -w", "mkfs",
                          "modprobe", "echo 1 >", "tee ", "rm -", "install "):
            self.assertNotIn(forbidden, PREFLIGHT_SH)


class CliOptInTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if shutil.which("cc") is None:
            raise unittest.SkipTest("no C compiler")
        cls._tmp = tempfile.TemporaryDirectory(prefix="r21-cli-")
        root = pathlib.Path(cls._tmp.name)
        cls.bin = root / "memreduct-cli"
        subprocess.run(
            ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
             "-pedantic", "-I", str(NATIVE),
             str(NATIVE / "memreduct_cli.c"),
             str(NATIVE / "product_clean.c"),
             str(NATIVE / "balance_exec.c"),
             str(NATIVE / "anon_reclaim.c"),
             str(NATIVE / "balance_reclaim.c"),
             str(NATIVE / "balance_policy.c"),
             "-o", str(cls.bin)],
            check=True, capture_output=True, text=True)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def run_cli(self, *args):
        return subprocess.run([str(self.bin), *args], capture_output=True,
                              text=True, timeout=30)

    def test_help_documents_opt_in_and_default_off(self):
        ran = self.run_cli("--help")
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertIn("--allow-anon", ran.stderr)
        self.assertIn("--no-anon", ran.stderr)
        self.assertIn("opt in", ran.stderr)
        self.assertIn("default", ran.stderr)

    def test_conflicting_anon_flags_are_rejected_before_any_round(self):
        ran = self.run_cli("--clean", "--allow-anon", "--no-anon")
        self.assertEqual(ran.returncode, 2, ran.stdout + ran.stderr)
        self.assertIn("--allow-anon", ran.stderr)
        self.assertEqual(ran.stdout, "")

    def test_cli_source_reports_policy_and_readable_stops(self):
        for needle in (
            "stop_reason_text",
            "recent anonymous page refaults exceeded the safety threshold",
            "the recent anonymous refault counter was unreadable or reset",
            "int effective_allow_anon = allow_anon && mode != MR_PC_QUICK ? 1 : 0;",
            "cfg.allow_anon = effective_allow_anon;",
            '\\"anon_policy\\":\\"opt_in\\"',
            '\\"allow_anon\\":%d',
            '\\"stop_reason\\":\\"',
            "anon policy: opt-in",
            "stop reason: %s",
        ):
            self.assertIn(needle, CLI_C, needle)


class ProductPolicyContractTest(unittest.TestCase):
    def test_engine_default_is_off_and_quick_is_always_off(self):
        self.assertIn("if (pc.allow_anon < 0) pc.allow_anon = 0;", PRODUCT_C)
        self.assertIn("if (pc.cfg.mode == MR_PC_QUICK) pc.allow_anon = 0;",
                      PRODUCT_C)
        self.assertNotIn("pc.cfg.mode == MR_PC_QUICK ? 0 : 1", PRODUCT_C)
        self.assertIn("opt-in default off", PRODUCT_H)

    def test_gui_confirmation_is_explicit_opt_in_and_quick_stays_file_only(self):
        self.assertIn(
            "cfg.allow_anon = (cfg.mode == MR_PC_SMART || cfg.mode == MR_PC_DEEP) ? 1 : 0;",
            BRIDGE_C)
        self.assertIn("GUI confirmation page is the explicit opt-in", BRIDGE_C)
        deep = BRIDGE_C.split("static void *mr_deep_worker")[1].split(
            "int64_t mr_bal_bridge_deep_start")[0]
        self.assertIn("Deep's two-step F10 acknowledgement is the explicit opt-in",
                      deep)
        self.assertIn("cfg.allow_anon = 1;", deep)
        for phrase in (
            "file pages + opt-in cold anon after Execute.",
            "文件页 + 冷匿名页（点击执行即启用）。",
            "opt-in cold anon",
            "可选冷匿名页",
            "Impact: low-risk file-only; no anonymous reclaim or swap.",
        ):
            self.assertIn(phrase, MAIN_ZM, phrase)

    def test_release_preflight_reports_anon_policy_and_readiness(self):
        self.assertIn("anon_policy=opt_in", INSTALL_SH)
        self.assertIn("anon_default=off", INSTALL_SH)
        self.assertIn("anon_runtime_ready=%s", INSTALL_SH)
        self.assertIn("check-anon-preflight.sh", INSTALL_SH)

    def test_docs_and_unreleased_notes_state_boundaries(self):
        doc = (ROOT / "docs" / "R21-PRODUCTIZATION.md").read_text(
            encoding="utf-8")
        for phrase in ("opt-in", "真实主机受控", "不宣称净收益",
                       "check-anon-preflight.sh"):
            self.assertIn(phrase, doc)
        for name, phrases in (
            ("v0.4.0-beta.2.en.md", ("public beta", "opt-in",
                                     "Real-host validation and claims",
                                     "does not claim net memory gain")),
            ("v0.4.0-beta.2.zh-CN.md", ("公开测试版", "opt-in", "真实主机验证与声明边界",
                                        "不宣称净收益")),
        ):
            text = (ROOT / "docs" / "release-notes" / name).read_text(
                encoding="utf-8")
            for phrase in phrases:
                self.assertIn(phrase, text, (name, phrase))


if __name__ == "__main__":
    unittest.main()
