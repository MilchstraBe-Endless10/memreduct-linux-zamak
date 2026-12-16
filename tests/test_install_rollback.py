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

GUI_NAME = "memreduct_zamak-deadbeefcafe"
TARGETS = [
    ("/usr/bin/memreduct-zamak", "755"),
    ("/usr/libexec/memreduct-zamak-helper", "755"),
    ("/usr/share/applications/memreduct-zamak.desktop", "644"),
    ("/usr/share/licenses/memreduct-zamak/LICENSE", "644"),
    ("/usr/share/doc/memreduct-zamak/THIRD-PARTY-NOTICES.md", "644"),
    ("/usr/share/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.policy", "644"),
    ("/usr/libexec/memreduct-zamak-crossproc-helper", "755"),
    ("/usr/share/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.crossproc.policy", "644"),
    ("/usr/libexec/memreduct-zamak-workingset-helper", "755"),
    ("/usr/share/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.workingset.policy", "644"),
]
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
        for name in ("install-arch.sh", "rollback-arch.sh", "uninstall-arch.sh"):
            shutil.copy2(ROOT / "scripts" / name, repo / "scripts" / name)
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
        # Fake GUI binary: any executable file matching the build/ name pattern.
        gui = repo / "build" / GUI_NAME
        gui.write_text("#!/bin/sh\nexit 0\n")
        gui.chmod(0o755)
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
        return subprocess.run(["bash", "scripts/install-arch.sh"],
                              cwd=self.repo, env=self.env,
                              capture_output=True, text=True, timeout=300)

    def run_rollback(self, backup):
        return subprocess.run(["bash", "scripts/rollback-arch.sh", str(backup)],
                              cwd=self.repo, env=self.env,
                              capture_output=True, text=True, timeout=300)

    def backups(self):
        root = self.prefix / "var/lib/memreduct-zamak-backup"
        return sorted(root.iterdir()) if root.exists() else []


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
    def successful_install(self, **pre):
        self._stage_sandbox_dirs()
        for target, content_mode in pre.items():
            self._write_preinstall_file(target, *content_mode)
        self.pre_state = self._snapshot()
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.backup = self.backups()[-1]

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
