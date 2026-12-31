"""R11: production-release install entry and preflight.

The formal install path is `scripts/install-arch.sh --production-release
ABSOLUTE_GUI_PATH` (preflight: `--check-production-release`). These tests pin:

- the default path refuses the CI-hook build (build/memreduct_zamak-*);
- the preflight proves the profile from the ELF: gate bodies by disassembly
  (pagecache=1, crossproc/advise/workingset=0), the required feature symbols,
  no test hooks, helper/policy pairing and the accepted SHA-256 manifest;
- a release install writes only the six release targets (no experimental
  cross-process / workingset helpers or policies);
- a sandbox install / rollback / reinstall round-trips byte-exactly.
"""
import os
import pathlib
import shutil
import subprocess
import unittest

from tests.test_install_rollback import (
    FAKE_GUI_C,
    POLICY_NAME,
    RELEASE_GUI_NAME,
    InstallSandbox,
    sha256,
)

ROOT = pathlib.Path(__file__).resolve().parent.parent


class ProductionReleasePreflightTest(InstallSandbox):
    def _check(self, gui=None):
        return subprocess.run(
            ["bash", "scripts/install-arch.sh", "--check-production-release",
             str(gui or self.release_gui)],
            cwd=self.repo, env=self.env, capture_output=True, text=True,
            timeout=120)

    def _rebuild_manifest(self):
        release = self.repo / "release"
        manifest = release / "production-release-sha256.txt"
        manifest.write_text(
            f"{sha256(release / RELEASE_GUI_NAME)}  {RELEASE_GUI_NAME}\n"
            f"{sha256(release / 'memreduct-zamak-helper')}  memreduct-zamak-helper\n"
            f"{sha256(release / POLICY_NAME)}  {POLICY_NAME}\n")

    def _compile_fake(self, source):
        release = self.repo / "release"
        csrc = self.tmp / "variant.c"
        csrc.write_text(source)
        gui = release / RELEASE_GUI_NAME
        subprocess.run(["cc", "-O2", "-o", str(gui), str(csrc)], check=True)
        self._rebuild_manifest()
        return gui

    def test_preflight_passes_on_a_valid_release_artifact(self):
        r = self._check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Production-release preflight passed", r.stdout)
        self.assertIn("profile=production-release", r.stdout)
        self.assertIn("pagecache_gate=enabled", r.stdout)
        self.assertIn("crossproc_gate=disabled", r.stdout)
        self.assertIn("anon_policy=opt_in", r.stdout)
        self.assertIn("anon_default=off", r.stdout)
        self.assertIn("anon_runtime_ready=", r.stdout)
        self.assertIn("no_test_hooks=true", r.stdout)
        self.assertIn("install=not_run", r.stdout)

    def test_default_install_refuses_the_ci_hook_build(self):
        r = subprocess.run(["bash", "scripts/install-arch.sh"], cwd=self.repo,
                           env=self.env, capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 2)
        self.assertIn("CI-hook build", r.stderr)
        self.assertIn("--production-release", r.stderr)

    def test_preflight_refuses_disabled_pagecache_gate(self):
        gui = self._compile_fake(FAKE_GUI_C.replace(
            "int64_t mr_production_clean_enabled(void) { return 1; }",
            "int64_t mr_production_clean_enabled(void) { return 0; }"))
        r = self._check(gui)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("gate disassembly check failed", r.stderr)

    def test_preflight_refuses_enabled_crossproc_gate(self):
        gui = self._compile_fake(FAKE_GUI_C.replace(
            "int64_t mr_xproc_capability_enabled(void) { return 0; }",
            "int64_t mr_xproc_capability_enabled(void) { return 1; }"))
        r = self._check(gui)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("gate disassembly check failed", r.stderr)

    def test_preflight_refuses_test_hook_strings(self):
        gui = self._compile_fake(FAKE_GUI_C.replace(
            "int main(void) { return 0; }",
            'const char *hook = "MEMREDUCT_CI";\n'
            "int main(void) { return hook[0] == 0; }"))
        r = self._check(gui)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("test hook", r.stderr)

    def test_preflight_refuses_missing_feature_symbol(self):
        gui = self._compile_fake(FAKE_GUI_C.replace(
            "void mr_tray_start_default(void) {}\n", ""))
        r = self._check(gui)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("missing required feature symbol: mr_tray_start_default",
                      r.stderr)

    def test_preflight_refuses_manifest_mismatch(self):
        gui = self.repo / "release" / RELEASE_GUI_NAME
        with open(gui, "ab") as f:
            f.write(b"\0")
        r = self._check(gui)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("SHA-256 does not match the accepted manifest", r.stderr)

    def test_preflight_refuses_policy_without_pinned_helper_path(self):
        policy = self.repo / "release" / POLICY_NAME
        policy.write_text(policy.read_text().replace(
            "/usr/libexec/memreduct-zamak-helper", "/usr/libexec/other-helper"))
        self._rebuild_manifest()
        r = self._check()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("does not pin the page-cache helper path", r.stderr)

    def test_preflight_refuses_experimental_helper_marker(self):
        helper = self.repo / "release" / "memreduct-zamak-helper"
        helper.write_text("#!/bin/sh\n# MR_XPROC_PROTOCOL_ABI=1;\nexit 0\n")
        self._rebuild_manifest()
        r = self._check()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("experimental protocol marker", r.stderr)


class ProductionReleaseInstallTest(InstallSandbox):
    def test_release_install_writes_only_the_six_release_targets(self):
        self._stage_sandbox_dirs()
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Installed production-release", result.stdout)
        self.assertIn("experimental cross-process / workingset helpers are not installed",
                      result.stdout)
        for target in ("/usr/libexec/memreduct-zamak-crossproc-helper",
                       "/usr/libexec/memreduct-zamak-workingset-helper",
                       "/usr/share/polkit-1/actions/"
                       "io.github.milchstrasse_endless10.memreduct.zamak.crossproc.policy",
                       "/usr/share/polkit-1/actions/"
                       "io.github.milchstrasse_endless10.memreduct.zamak.workingset.policy"):
            self.assertFalse((self.prefix / target.lstrip("/")).exists(), target)
        # Installed GUI equals the accepted artifact byte for byte.
        self.assertEqual(
            sha256(self.prefix / "usr/bin/memreduct-zamak"),
            sha256(self.repo / "release" / RELEASE_GUI_NAME))

    def test_release_install_rollback_reinstall_round_trip(self):
        self._stage_sandbox_dirs()
        self._write_preinstall_file("/usr/bin/memreduct-zamak",
                                    "#!/bin/sh\nold-gui\n", mode="755")
        old_sha = sha256(self.prefix / "usr/bin/memreduct-zamak")
        first = self.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        backup = self.backups()[-1]
        installed_sha = sha256(self.prefix / "usr/bin/memreduct-zamak")
        self.assertNotEqual(installed_sha, old_sha)
        rollback = self.run_rollback(backup)
        self.assertEqual(rollback.returncode, 0, rollback.stdout + rollback.stderr)
        self.assertEqual(sha256(self.prefix / "usr/bin/memreduct-zamak"), old_sha)
        reinstall = self.run_install()
        self.assertEqual(reinstall.returncode, 0, reinstall.stdout + reinstall.stderr)
        self.assertEqual(sha256(self.prefix / "usr/bin/memreduct-zamak"),
                         installed_sha)


if __name__ == "__main__":
    unittest.main()
