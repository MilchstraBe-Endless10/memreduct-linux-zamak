#!/usr/bin/env python3
"""R8-R3 (B): transactional install — backup, failure restore, and standalone
rollback. Everything runs in a sandbox prefix (MEMREDUCT_ZAMAK_INSTALL_PREFIX)
with mocked pkexec/pkaction: no root, no system file is ever touched."""

import os
import pathlib
import shutil
import stat
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent

# R11: the formal install path is --production-release, which installs the
# production-release GUI, the page-cache helper and its Polkit action only.
# The experimental cross-process / workingset privileged components are not
# part of the release profile and are never installed by it.
TARGETS = [
    ("/usr/bin/memreduct-zamak", "755"),
    ("/usr/libexec/memreduct-zamak-helper", "755"),
    ("/usr/share/applications/memreduct-zamak.desktop", "644"),
    ("/usr/share/licenses/memreduct-zamak/LICENSE", "644"),
    ("/usr/share/doc/memreduct-zamak/THIRD-PARTY-NOTICES.md", "644"),
    ("/usr/share/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.policy", "644"),
]
POLICY_NAME = "io.github.milchstrasse_endless10.memreduct.zamak.policy"
RELEASE_GUI_NAME = "memreduct-zamak-production-release"
FAKE_GUI_C = r"""
#include <stdint.h>
int64_t mr_production_clean_enabled(void) { return 1; }
int64_t mr_xproc_capability_enabled(void) { return 0; }
int64_t mr_crossproc_advise_enabled(void) { return 0; }
int64_t mr_workingset_gui_enabled(void) { return 0; }
void mr_start_reclaim(void) {}
void mr_reclaim_preflight(void) {}
void mr_self_reclaim(void) {}
void mr_bal_bridge_policy_plan(void) {}
void mr_bal_bridge_policy_run_batch(void) {}
void mr_bal_bridge_policy_finish(void) {}
void mr_tray_start_default(void) {}
void mr_tray_poll(void) {}
void mr_auto_gui_round(void) {}
void mr_auto_gui_last_decision(void) {}
void mr_preferences_auto_enabled(void) {}
void mr_preferences_set_auto_hysteresis(void) {}
void mr_zram_gui_refresh(void) {}
void mr_gui_show_main_window(void) {}
int main(void) { return 0; }
"""
DIRECTORIES = [
    "/usr", "/usr/libexec", "/usr/local/bin", "/usr/share",
    "/usr/share/polkit-1", "/usr/share/polkit-1/actions",
    "/usr/share/applications", "/usr/share/licenses",
    "/usr/share/doc",
]


def sha256(path):
    import hashlib
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


class InstallSandbox(unittest.TestCase):
    """Base: a sandbox repo tree + prefix + mocked polkit tools."""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="mrl-install-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.prefix = self.tmp / "sandbox"
        self._stage_repo()
        self._stage_mock_bin()
        self.env = dict(os.environ)
        self.env["MEMREDUCT_ZAMAK_INSTALL_PREFIX"] = str(self.prefix)
        self.env["PATH"] = str(self.tmp / "mock-bin") + os.pathsep + self.env["PATH"]
        self.env.pop("MEMREDUCT_ZAMAK_TEST_FAIL_AT_TARGET", None)

    # -- fixtures ------------------------------------------------------------
    def _stage_repo(self):
        repo = self.tmp / "repo"
        (repo / "build").mkdir(parents=True)
        (repo / "native").mkdir()
        (repo / "packaging/polkit-1/actions").mkdir(parents=True)
        (repo / "scripts").mkdir()
        (repo / "scripts/lib").mkdir()
        (repo / "scripts/ci").mkdir(parents=True)
        for name in ("install-arch.sh", "rollback-arch.sh", "uninstall-arch.sh"):
            shutil.copy2(ROOT / "scripts" / name, repo / "scripts" / name)
        shutil.copy2(ROOT / "scripts/lib/install_transaction.sh",
                     repo / "scripts/lib/install_transaction.sh")
        shutil.copy2(ROOT / "scripts/ci/verify-gate-disassembly.sh",
                     repo / "scripts/ci/verify-gate-disassembly.sh")
        shutil.copy2(ROOT / "scripts/check-anon-preflight.sh",
                     repo / "scripts/check-anon-preflight.sh")
        for name in ("crossproc_helper.h", "workingset_helper.h"):
            shutil.copy2(ROOT / "native" / name, repo / "native" / name)
        for name in ("io.github.milchstrasse_endless10.memreduct.zamak.policy",
                     "io.github.milchstrasse_endless10.memreduct.zamak.crossproc.policy",
                     "io.github.milchstrasse_endless10.memreduct.zamak.workingset.policy"):
            shutil.copy2(ROOT / "packaging/polkit-1/actions" / name,
                         repo / "packaging/polkit-1/actions" / name)
        shutil.copy2(ROOT / "LICENSE", repo / "LICENSE")
        shutil.copy2(ROOT / "THIRD-PARTY-NOTICES.md", repo / "THIRD-PARTY-NOTICES.md")
        shutil.copy2(ROOT / "packaging/memreduct-zamak.desktop",
                     repo / "packaging/memreduct-zamak.desktop")
        # R11 production-release artifact directory: a compiled fake ELF with
        # the exact gate bodies and required feature symbols, the page-cache
        # helper, the real Polkit policy and the accepted SHA-256 manifest.
        release = repo / "release"
        release.mkdir()
        fake_c = self.tmp / "fake_gui.c"
        fake_c.write_text(FAKE_GUI_C)
        gui = release / RELEASE_GUI_NAME
        subprocess.run(["cc", "-O2", "-o", str(gui), str(fake_c)], check=True)
        helper = release / "memreduct-zamak-helper"
        helper.write_text("#!/bin/sh\nexit 0\n")
        helper.chmod(0o755)
        shutil.copy2(ROOT / "packaging/polkit-1/actions" / POLICY_NAME,
                     release / POLICY_NAME)
        manifest = release / "production-release-sha256.txt"
        manifest.write_text(
            f"{sha256(gui)}  {RELEASE_GUI_NAME}\n"
            f"{sha256(helper)}  memreduct-zamak-helper\n"
            f"{sha256(release / POLICY_NAME)}  {POLICY_NAME}\n")
        self.release_gui = gui
        # Helper fixtures: text files carrying the exact protocol markers the
        # installer scans for; the versions come from the real headers.
        xproc_version = self._header_define(repo / "native/crossproc_helper.h",
                                            "MR_XPROC_PROTOCOL_VERSION")
        ws_version = self._header_define(repo / "native/workingset_helper.h",
                                         "MR_WORKINGSET_PROTOCOL_VERSION")
        helper = repo / "build/memreduct-zamak-helper"
        helper.write_text("#!/bin/sh\nexit 0\n")
        helper.chmod(0o755)
        xproc = repo / "build/memreduct-zamak-crossproc-helper"
        xproc.write_text(f"#!/bin/sh\n# MR_XPROC_PROTOCOL_ABI={xproc_version};\nexit 0\n")
        xproc.chmod(0o755)
        ws = repo / "build/memreduct-zamak-workingset-helper"
        ws.write_text(f"#!/bin/sh\n# MR_WORKINGSET_PROTOCOL_ABI={ws_version};\nexit 0\n")
        ws.chmod(0o755)
        self.repo = repo

    @staticmethod
    def _header_define(header, name):
        for line in header.read_text().splitlines():
            if line.startswith(f"#define {name} "):
                return line.split()[2]
        raise AssertionError(f"{name} not found in {header}")

    def _stage_mock_bin(self):
        tools = self.tmp / "mock-bin"
        tools.mkdir()
        pkexec = tools / "pkexec"
        pkexec.write_text('#!/bin/sh\nif [ "$1" = "--version" ]; then exit 0; fi\nexit 0\n')
        pkexec.chmod(0o755)
        pkaction = tools / "pkaction"
        pkaction.write_text("#!/bin/sh\nexit 0\n")
        pkaction.chmod(0o755)

    def _stage_sandbox_dirs(self):
        for directory in DIRECTORIES:
            (self.prefix / directory.lstrip("/")).mkdir(parents=True, exist_ok=True)
        (self.prefix / "var/lib").mkdir(parents=True, exist_ok=True)

    def _write_preinstall_file(self, target, content, mode="644"):
        """Place a realistic previous file at a target (owner/mode recorded)."""
        path = self.prefix / target.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        path.chmod(int(mode, 8))

    def _snapshot(self):
        state = {}
        for target, _mode in TARGETS:
            path = self.prefix / target.lstrip("/")
            if path.exists():
                state[target] = (sha256(path), oct(path.stat().st_mode & 0o7777))
        return state

    def run_install(self):
        return subprocess.run(
            ["bash", "scripts/install-arch.sh", "--production-release",
             str(self.release_gui)],
            cwd=self.repo, env=self.env,
            capture_output=True, text=True, timeout=300)

    def run_rollback(self, backup):
        return subprocess.run(["bash", "scripts/rollback-arch.sh", str(backup)],
                              cwd=self.repo, env=self.env,
                              capture_output=True, text=True, timeout=300)

    def backups(self):
        root = self.prefix / "var/lib/memreduct-zamak-backup"
        # R8-R4 (B): the root also holds the transaction lock file — only
        # timestamped backup DIRECTORIES count.
        return sorted(p for p in root.iterdir() if p.is_dir()) if root.exists() else []

    def successful_install(self, **pre):
        """Install once with optional pre-existing files; record the pre-
        install snapshot and the backup directory for rollback tests."""
        self._stage_sandbox_dirs()
        for target, content_mode in pre.items():
            self._write_preinstall_file(target, *content_mode)
        self.pre_state = self._snapshot()
        result = self.run_install()
        self.result = result
        self.assertEqual(self.result.returncode, 0,
                         self.result.stdout + self.result.stderr)
        self.backup = self.backups()[-1]


class InstallTransactionTest(InstallSandbox):
    def test_successful_install_backs_up_and_verifies(self):
        self._stage_sandbox_dirs()
        # A previous version of the M0 helper exists.
        self._write_preinstall_file("/usr/libexec/memreduct-zamak-helper",
                                    "#!/bin/sh\nold-version\n", mode="755")
        old_sha = sha256(self.prefix / "usr/libexec/memreduct-zamak-helper")
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # Every target installed with the exact mode.
        for target, mode in TARGETS:
            path = self.prefix / target.lstrip("/")
            self.assertTrue(path.is_file(), target)
            self.assertEqual(oct(path.stat().st_mode & 0o7777), f"0o{mode}", target)
        # A root:root 0700-equivalent backup exists (owner = caller in the
        # sandbox), with manifest + verified sha256sums.
        backup = self.backups()
        self.assertEqual(len(backup), 1)
        self.assertEqual(oct(backup[0].stat().st_mode & 0o7777), "0o700")
        manifest = (backup[0] / "manifest.txt").read_text()
        self.assertIn("existed\t/usr/libexec/memreduct-zamak-helper", manifest)
        self.assertIn(f"absent\t/usr/bin/memreduct-zamak\t", manifest)
        sums = (backup[0] / "sha256sums.txt").read_text()
        self.assertIn(old_sha, sums)
        # The replaced helper has new content now.
        self.assertNotEqual(sha256(self.prefix / "usr/libexec/memreduct-zamak-helper"),
                            old_sha)

    def test_mid_install_failure_restores_previous_state(self):
        self._stage_sandbox_dirs()
        self._write_preinstall_file("/usr/libexec/memreduct-zamak-helper",
                                    "#!/bin/sh\nold-version\n", mode="755")
        self._write_preinstall_file("/usr/share/licenses/memreduct-zamak/LICENSE",
                                    "old license\n", mode="644")
        before = self._snapshot()
        # Sabotage a LATER target: make the doc directory a regular file so
        # install -D of the notices fails halfway through the plan.
        sabotage = self.prefix / "usr/share/doc/memreduct-zamak"
        sabotage.parent.mkdir(parents=True, exist_ok=True)
        sabotage.write_text("not a directory\n")
        result = self.run_install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("restoring the pre-install files", result.stderr)
        # Every pre-existing target byte-identical and same mode; every
        # not-previously-existing target is gone again.
        for target, _mode in TARGETS:
            path = self.prefix / target.lstrip("/")
            if target in before:
                self.assertTrue(path.exists(), target)
                self.assertEqual(sha256(path), before[target][0], target)
                self.assertEqual(oct(path.stat().st_mode & 0o7777),
                                 before[target][1], target)
            else:
                self.assertFalse(path.exists(), f"{target} should be removed")
        # The old helper content is back, exactly.
        self.assertEqual(sha256(self.prefix / "usr/libexec/memreduct-zamak-helper"),
                         before["/usr/libexec/memreduct-zamak-helper"][0])

    def test_interrupt_injection_restores_previous_state(self):
        self._stage_sandbox_dirs()
        self._write_preinstall_file("/usr/libexec/memreduct-zamak-helper",
                                    "#!/bin/sh\nold-version\n", mode="755")
        before = self._snapshot()
        self.env["MEMREDUCT_ZAMAK_TEST_FAIL_AT_TARGET"] = (
            str(self.prefix / "usr/share/applications/memreduct-zamak.desktop"))
        result = self.run_install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SIMULATED FAILURE", result.stderr)
        for target, _mode in TARGETS:
            path = self.prefix / target.lstrip("/")
            if target in before:
                self.assertEqual(sha256(path), before[target][0], target)
            else:
                self.assertFalse(path.exists(), f"{target} should be removed")


class RollbackTest(InstallSandbox):
    def test_rollback_restores_exact_pre_install_state(self):
        self.successful_install(
            **{"/usr/libexec/memreduct-zamak-helper": ("#!/bin/sh\nold\n", "755")})
        result = self.run_rollback(self.backup)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for target, _mode in TARGETS:
            path = self.prefix / target.lstrip("/")
            if target in self.pre_state:
                self.assertTrue(path.exists(), target)
                self.assertEqual(sha256(path), self.pre_state[target][0], target)
                self.assertEqual(oct(path.stat().st_mode & 0o7777),
                                 self.pre_state[target][1], target)
            else:
                self.assertFalse(path.exists(), f"{target} should be removed")

    def test_rollback_refuses_a_missing_backup(self):
        result = self.run_rollback(self.tmp / "no-such-backup")
        self.assertEqual(result.returncode, 2)
        self.assertIn("does not exist", result.stderr)

    def test_rollback_refuses_an_incomplete_backup(self):
        self.successful_install()
        (self.backup / "sha256sums.txt").unlink()
        result = self.run_rollback(self.backup)
        self.assertEqual(result.returncode, 2)
        self.assertIn("incomplete", result.stderr)

    def test_rollback_fails_loudly_on_corrupt_backup(self):
        self.successful_install(
            **{"/usr/libexec/memreduct-zamak-helper": ("#!/bin/sh\nold\n", "755")})
        # Corrupt one backup file after the install: the recorded sha no
        # longer matches, so rollback must refuse rather than restore a
        # file it cannot vouch for.
        victim = self.backup / "files" / "memreduct-zamak-helper"
        victim.write_text("tampered\n")
        result = self.run_rollback(self.backup)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("corrupt", result.stderr + result.stdout)

    def test_rollback_failure_is_reported_with_nonzero_exit(self):
        self.successful_install(
            **{"/usr/libexec/memreduct-zamak-helper": ("#!/bin/sh\nold\n", "755")})
        # Make one restore target un-writable by making its parent immutable
        # for us: replace the libexec directory with... a file. install -m
        # into "usr/libexec" as a file path fails, the script must report
        # ROLLBACK FAILED with a non-zero exit instead of pretending.
        shutil.rmtree(self.prefix / "usr/libexec")
        (self.prefix / "usr/libexec").write_text("blocker\n")
        result = self.run_rollback(self.backup)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ROLLBACK FAILED", result.stderr)


if __name__ == "__main__":
    unittest.main()


class R4FailureMatrix(InstallSandbox):
    """R8-R4 (C): every post-install verification failure and interruption
    must restore the EXACT pre-install state — pre-existing files keep byte
    content and mode, previously-absent targets end absent, no partial files
    remain, and no run may print success when it restored (or failed to)."""

    PRE = {"/usr/libexec/memreduct-zamak-helper": ("#!/bin/sh\nold-helper\n", "755"),
           "/usr/share/licenses/memreduct-zamak/LICENSE": ("old license\n", "644")}

    def setup_full(self, **extra_env):
        self._stage_sandbox_dirs()
        for target, (content, mode) in self.PRE.items():
            self._write_preinstall_file(target, content, mode=mode)
        self.before = self._snapshot()
        self.env.update(extra_env)
        self.result = self.run_install()

    def assert_restored(self, result, out=None, err=None):
        out = result.stdout if out is None else out
        err = result.stderr if err is None else err
        self.assertNotEqual(result.returncode, 0)
        # No false success banner anywhere.
        self.assertNotIn("Run memreduct-zamak as a normal user", out)
        self.assertNotIn("Backup of the previous state", out)
        for target, _mode in TARGETS:
            path = self.prefix / target.lstrip("/")
            if target in self.before:
                self.assertTrue(path.exists(), target)
                self.assertEqual(sha256(path), self.before[target][0], "sha " + target)
                self.assertEqual(oct(path.stat().st_mode & 0o7777),
                                 self.before[target][1], "mode " + target)
            else:
                self.assertFalse(path.exists(), target + " must be absent again")

    # -- R4-01: failure during the install loop -------------------------------
    def test_r4_01_mid_install_failure_restores(self):
        self.setup_full(
            MEMREDUCT_ZAMAK_TEST_FAIL_AT_TARGET=str(
                self.prefix / "usr/share/applications/memreduct-zamak.desktop"))
        self.assertIn("restoring the pre-install files", self.result.stderr)
        self.assert_restored(self.result)

    # -- R4-02: GUI sha verification failure ----------------------------------
    def test_r4_02_gui_sha_verification_failure_restores(self):
        self.setup_full(
            MEMREDUCT_ZAMAK_TEST_TAMPER_AFTER_INSTALL=str(
                self.prefix / "usr/bin/memreduct-zamak"))
        self.assertIn("differs from the staged copy", self.result.stderr)
        self.assert_restored(self.result)

    # -- R4-03: helper sha verification failure -------------------------------
    def test_r4_03_helper_sha_verification_failure_restores(self):
        self.setup_full(
            MEMREDUCT_ZAMAK_TEST_TAMPER_AFTER_INSTALL=str(
                self.prefix / "usr/libexec/memreduct-zamak-helper"))
        self.assertIn("differs from the staged copy", self.result.stderr)
        self.assert_restored(self.result)

    # -- R4-04: owner verification failure ------------------------------------
    def test_r4_04_owner_verification_failure_restores(self):
        self.setup_full(MEMREDUCT_ZAMAK_TEST_FAIL_VERIFY="owner")
        self.assertIn("SIMULATED VERIFICATION FAILURE: owner", self.result.stderr)
        self.assert_restored(self.result)

    # -- R4-05: mode verification failure (real chmod tamper) ------------------
    def test_r4_05_mode_verification_failure_restores(self):
        self.setup_full(
            MEMREDUCT_ZAMAK_TEST_TAMPER_MODE=str(
                self.prefix / "usr/libexec/memreduct-zamak-helper"))
        self.assertIn("installed mode is 666", self.result.stderr)
        self.assert_restored(self.result)

    # -- R4-06: Polkit binding verification failure ----------------------------
    def test_r4_06_policy_binding_failure_restores(self):
        # Tamper the INSTALLED page-cache policy: the byte-compare against
        # the staged copy fails, so the transaction can never commit.
        self.setup_full(
            MEMREDUCT_ZAMAK_TEST_TAMPER_AFTER_INSTALL=str(
                self.prefix / ("usr/share/polkit-1/actions/" + POLICY_NAME)))
        self.assertIn("differs from the staged copy", self.result.stderr)
        self.assert_restored(self.result)

    # -- R4-07: pkaction query failure -----------------------------------------
    def test_r4_07_pkaction_failure_restores(self):
        (self.tmp / "mock-bin/pkaction").write_text("#!/bin/sh\nexit 1\n")
        (self.tmp / "mock-bin/pkaction").chmod(0o755)
        self.setup_full()
        self.assertIn("does not report the page-cache action", self.result.stderr)
        self.assert_restored(self.result)

    # -- R4-08: TERM mid-install ------------------------------------------------
    def test_r4_08_term_interrupt_restores(self):
        self._stage_sandbox_dirs()
        for target, (content, mode) in self.PRE.items():
            self._write_preinstall_file(target, content, mode=mode)
        self.before = self._snapshot()
        self.env["MEMREDUCT_ZAMAK_TEST_PAUSE_AFTER_TARGET"] = str(
            self.prefix / "usr/bin/memreduct-zamak")
        proc = subprocess.Popen(
            ["bash", "scripts/install-arch.sh", "--production-release",
             str(self.release_gui)], cwd=self.repo, env=self.env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        import time
        first = self.prefix / "usr/bin/memreduct-zamak"
        deadline = 300
        while not first.exists() and deadline > 0:
            time.sleep(0.1)
            deadline -= 1
        proc.send_signal(15)  # SIGTERM mid-install
        out, err = proc.communicate(timeout=120)
        self.assertNotEqual(proc.returncode, 0, out + err)
        self.assert_restored(type("R", (), {"returncode": proc.returncode,
                                            "stdout": out, "stderr": err})(),
                             out=out, err=err)

    # -- R4-09: a forged manifest is refused, never trusted ---------------------
    def test_r4_09_manifest_with_disallowed_target_is_refused(self):
        self.successful_install(
            **{"/usr/libexec/memreduct-zamak-helper": ("#!/bin/sh\nold\n", "755")})
        manifest = self.backup / "manifest.txt"
        manifest.write_text(
            "existed\t/etc/passwd\t0:0\t644\t"
            "0000000000000000000000000000000000000000000000000000000000000000\n")
        result = self.run_rollback(self.backup)
        self.assertEqual(result.returncode, 2)
        self.assertIn("outside the allowed install set", result.stderr)

    # -- R4-10: restore failure reports the backup and the manual command ------
    def test_r4_10_restore_failure_prints_backup_and_manual_command(self):
        self.successful_install(
            **{"/usr/libexec/memreduct-zamak-helper": ("#!/bin/sh\nold\n", "755")})
        # Make the restore target un-restorable: the recorded "existed"
        # entry passes every pre-check, but install(1) cannot write through
        # a directory replaced by a file, so the restore-phase verification
        # must fail loudly (non-zero, backup location, manual command).
        shutil.rmtree(self.prefix / "usr/libexec")
        (self.prefix / "usr/libexec").write_text("blocker\n")
        result = self.run_rollback(self.backup)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ROLLBACK FAILED", result.stderr)
        self.assertNotIn("Rollback complete", result.stdout + result.stderr)
        self.assertIn(str(self.backup), result.stderr)

    # -- R4-11: a committed install keeps its files and its backup --------------
    def test_r4_11_committed_install_does_not_restore(self):
        self.successful_install(
            **{"/usr/libexec/memreduct-zamak-helper": ("#!/bin/sh\nold\n", "755")})
        self.assertEqual(self.result.returncode, 0)
        self.assertIn("Installed production-release. Run memreduct-zamak", self.result.stdout)
        self.assertIn("Backup of the previous state", self.result.stdout)
        self.assertNotEqual(
            sha256(self.prefix / "usr/libexec/memreduct-zamak-helper"),
            self.pre_state["/usr/libexec/memreduct-zamak-helper"][0])
        self.assertTrue(self.backup.exists())

    # -- R4-12: two concurrent transactions must not race ------------------------
    def test_r4_12_concurrent_transactions_serialize_by_refusal(self):
        self._stage_sandbox_dirs()
        for target, (content, mode) in self.PRE.items():
            self._write_preinstall_file(target, content, mode=mode)
        self.before = self._snapshot()
        self.env["MEMREDUCT_ZAMAK_TEST_PAUSE_AFTER_TARGET"] = str(
            self.prefix / "usr/bin/memreduct-zamak")
        first = subprocess.Popen(
            ["bash", "scripts/install-arch.sh", "--production-release",
             str(self.release_gui)], cwd=self.repo, env=self.env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        import time
        time.sleep(1.5)  # first transaction now holds the lock (paused mid-install)
        second = subprocess.run(
            ["bash", "scripts/install-arch.sh", "--production-release",
             str(self.release_gui)], cwd=self.repo, env=self.env,
            capture_output=True, text=True, timeout=120)
        rollback = subprocess.run(
            ["bash", "scripts/rollback-arch.sh", str(self.backups()[0])],
            cwd=self.repo, env=self.env, capture_output=True, text=True, timeout=120)
        self.assertNotEqual(second.returncode, 0)
        self.assertIn("another install or rollback transaction is active", second.stderr)
        self.assertNotEqual(rollback.returncode, 0)
        self.assertIn("another install or rollback transaction is active", rollback.stderr)
        out, err = first.communicate(timeout=120)
        self.assertEqual(first.returncode, 0, out + err)
        # The winners' state is untouched by the losers: exactly one backup.
        self.assertEqual(len(self.backups()), 1)
