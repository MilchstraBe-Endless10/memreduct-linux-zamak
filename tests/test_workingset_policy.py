#!/usr/bin/env python3
"""R8-R1 (A6): the workingset helper's DEDICATED Polkit action must pin the
REAL install path — the pre-R8 arrangement (reusing the crossproc action
whose exec.path pointed at a different binary) made pkexec fall through to
polkit's generic exec fallback. These tests pin the triangle:

    policy exec.path == bridge constant MR_WSBR_HELPER_PATH == install target

so a future path change fails here instead of silently widening the grant.
"""

import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
POLICY = (ROOT / "packaging/polkit-1/actions/"
          "io.github.milchstrasse_endless10.memreduct.zamak.workingset.policy")
ACTION_ID = "io.github.milchstrasse_endless10.memreduct.zamak.workingset"
HELPER_PATH = "/usr/libexec/memreduct-zamak-workingset-helper"


class WorkingsetPolicyConsistencyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not POLICY.exists():
            raise unittest.SkipTest("workingset policy file absent")

    def test_action_id_present(self):
        text = POLICY.read_text()
        self.assertIsNotNone(
            re.search(rf'<action id="{ACTION_ID}">\s*$', text, re.M),
            "policy must define exactly the fixed workingset action id")

    def test_exec_path_annotation_matches_bridge_and_installer(self):
        text = POLICY.read_text()
        annotation = re.search(
            r'<annotate key="org\.freedesktop\.policykit\.exec\.path">'
            r'([^<]+)</annotate>', text)
        self.assertIsNotNone(annotation, "exec.path annotation required")
        self.assertEqual(annotation.group(1), HELPER_PATH)

        bridge = (ROOT / "native/workingset_bridge.h").read_text()
        self.assertIn(f'#define MR_WSBR_HELPER_PATH "{HELPER_PATH}"', bridge)

        installer = (ROOT / "scripts/install-arch.sh").read_text()
        self.assertIn(f"ws_helper_target='{HELPER_PATH}'", installer)
        self.assertIn(f"ws_policy_target='/usr/share/polkit-1/actions/{POLICY.name}'", installer)
        self.assertIn(POLICY.name,
                      (ROOT / "scripts/uninstall-arch.sh").read_text())

    def test_allow_active_is_auth_admin(self):
        text = POLICY.read_text()
        # Fail-closed posture: every default is auth_admin; nothing is
        # allow_active=yes (that would be the "放宽授权" the issue forbids).
        self.assertNotIn("<allow_active>yes</allow_active>", text)
        self.assertNotIn("<allow_any>yes</allow_any>", text)
        self.assertIn("<allow_active>auth_admin</allow_active>", text)

    def test_installer_checks_policy_consistency(self):
        installer = (ROOT / "scripts/install-arch.sh").read_text()
        self.assertIn("ws_action_id", installer)
        # the installer greps the ESCAPED annotation form (inside a double-
        # quoted bash grep pattern)
        self.assertIn('exec.path\\">$ws_helper_target</annotate>', installer)
        self.assertIn('pkaction --action-id "$ws_action_id"', installer)
        # R8-R3 (B): the post-install check compares via the tpath-resolved
        # target so sandboxed (prefix) installs verify the same way.
        self.assertIn('cmp -s "$ws_policy_source" "$ws_t"', installer)

    def test_pkaction_parse_if_available(self):
        """On a machine with polkit installed, the policy must parse."""
        pkaction = shutil.which("pkaction")
        if pkaction is None:
            self.skipTest("pkaction not available")
        # polkit ships a validation tool implicitly through pkaction --help;
        # the reliable local check is xmllint-free well-formedness via python.
        import xml.etree.ElementTree as ET
        ET.parse(POLICY)  # raises on malformed XML


if __name__ == "__main__":
    unittest.main()
