# SPDX-License-Identifier: GPL-3.0-or-later
"""R10-FINAL release-acceptance guards.

These tests pin the release-process invariants that are easy to lose when a
candidate is assembled by hand:

  * the P3A preference ABI script must refuse a missing production binary
    with a non-zero exit (NOT RUN), never exit 0 and let a release report
    mistake "no binary" for PASS;
  * every production build script must route through the unified cache gate
    (scripts/zam-build.sh), never a bare `zam build .`;
  * the settings UI must pass the stored auto-rule values to the dialog
    instead of collapsing them to `!= 0` (the R10-F bug that made the four
    numeric knobs appear checked on open and lose their state on restart).
"""

import pathlib
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


class ReleaseAcceptanceGuards(unittest.TestCase):
    def test_p3a_abi_missing_binary_is_not_run_not_pass(self):
        script = ROOT / "scripts" / "ci" / "p3a-preferences-abi.sh"
        result = subprocess.run(
            ["bash", str(script), "/nonexistent/memreduct-production-binary"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60,
        )
        self.assertEqual(
            result.returncode, 2,
            "missing production binary must be a setup/NOT RUN exit (2), "
            f"never 0/PASS:\n{result.stdout}",
        )
        self.assertNotIn("LEG A", result.stdout)
        self.assertTrue(
            "Production executable missing" in result.stdout
            or "Missing ABI test command" in result.stdout,
            "exit 2 must name the missing binary or a missing ABI tool:\n"
            f"{result.stdout}",
        )

    def test_p3a_abi_script_syntax(self):
        script = ROOT / "scripts" / "ci" / "p3a-preferences-abi.sh"
        result = subprocess.run(
            ["bash", "-n", str(script)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_production_build_scripts_route_through_unified_gate(self):
        for name in (
            "build-production-gui.sh",
            "build-production-clean-gui.sh",
            "build-production-crossproc-gui.sh",
        ):
            text = (ROOT / "scripts" / "ci" / name).read_text()
            self.assertIn('"$root/scripts/zam-build.sh"', text,
                          f"{name} does not call the unified build gate")
            code = "\n".join(
                line for line in text.splitlines()
                if not line.lstrip().startswith("#")
            )
            self.assertNotIn("zam build .", code,
                             f"{name} still invokes a bare zam build")

    def test_settings_ui_receives_stored_auto_values_not_booleans(self):
        main = (ROOT / "src" / "main.zm").read_text()
        for knob in (
            "auto_hysteresis",
            "auto_interval_enable",
            "auto_interval_min",
            "auto_psi_guard_centi",
            "auto_mechanism_mask",
        ):
            self.assertNotIn(
                f"mr_preferences_{knob}() != 0", main,
                f"main.zm collapses {knob} to a boolean; the dialog must "
                "receive the stored value",
            )
        ui = (ROOT / "src" / "settings_ui.zm").read_text()
        for fn in (
            "next_auto_hysteresis",
            "next_auto_interval_enable",
            "next_auto_interval_min",
            "next_auto_psi_guard_centi",
            "next_auto_mechanism_mask",
        ):
            self.assertIn(f"pub fn {fn}(", ui)


if __name__ == "__main__":
    unittest.main()
