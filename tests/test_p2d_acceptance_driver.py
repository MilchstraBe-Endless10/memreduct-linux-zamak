#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""P2d real-Hyprland acceptance driver · static safety and integrity tests.

These tests do not run the GUI. They assert that the P2d acceptance driver
stays inside its authorized input envelope, so a future edit cannot quietly
add a destructive activation (menu targets 102/103/104, F9/F10, the clean
button, or the auto-clean popup target 205) or lose the compositor-syntax
fixes that this lane depends on.
"""

import subprocess
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DRIVER = REPO / "scripts" / "ci" / "p2d-hyprland-acceptance.sh"


class P2dDriverSafetyTest(unittest.TestCase):
    def setUp(self):
        self.assertTrue(DRIVER.is_file(), f"missing driver: {DRIVER}")
        self.text = DRIVER.read_text(encoding="utf-8")

    def test_script_passes_bash_n(self):
        proc = subprocess.run(
            ["bash", "-n", str(DRIVER)], capture_output=True, text=True
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_no_destructive_menu_targets_sent(self):
        # The only Return target this driver may attempt is the pure-UI theme
        # item 202; 102 (exit) / 103 (balanced) / 104 (deep) / 205 (auto-clean
        # popup) must never appear as sent targets.
        for forbidden in ("102", "103", "104", "205"):
            self.assertNotIn(
                f"return-activates-{forbidden}",
                self.text,
                f"driver must not activate target {forbidden}",
            )
        self.assertNotIn("key Return" + " # F9", self.text)

    def test_no_f9_f10_injection(self):
        self.assertNotRegex(self.text, r'wtype[^\n]*-k[^\n]*"?(F9|F10)"?')

    def test_returns_capped_at_three(self):
        self.assertIn("return_tries < 3", self.text)

    def test_focus_and_close_use_address_prefix(self):
        # Hyprland 0.56.2 Lua dispatch silently fails without the address:
        # prefix (found live in this acceptance round).
        self.assertIn('window = \\"address:$1\\"', self.text)

    def test_wm_close_only_via_compositor(self):
        # Closing must go through hl.dsp.window.close, never through an
        # in-app destructive action.
        self.assertIn("hl.dsp.window.close", self.text)

    def test_memreduct_ci_channel_is_the_marker_lane(self):
        self.assertIn("MEMREDUCT_CI=1", self.text)

    def test_isolated_config_gate_is_enforced(self):
        # The driver must refuse to run against a config dir that is not an
        # isolated 0700 directory (preferences load gate answers load_status=6
        # otherwise, and the user's real ~/.config must never be touched).
        self.assertIn("== 700", self.text)
        self.assertIn("load_status=6", self.text)


if __name__ == "__main__":
    unittest.main()
