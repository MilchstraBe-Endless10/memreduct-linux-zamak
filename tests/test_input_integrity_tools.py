# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for the Agent B input-integrity toolchain (scripts/ci/input-integrity-*).

These tests cover the parts that can run offline:
  - shell syntax of every lane script and the shared engine library,
  - the reconcile/resend/report engine via the scripts' --self-test mode,
  - the JSON report contract (totals/per-key/rounds/resend cap),
  - the SAFETY CONTRACT: the key mix must never contain keys that can reach
    a real memory-reclaim path (Enter/Return/F9/F10/Down),
  - the honest-labelling guard: the Hyprland lane refuses to run without
    Hyprland session evidence instead of mislabelling an Xvfb run,
  - the uinput probe compiles (kernel-layer attribution tool).
"""

import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parents[1]
CI = REPO / "scripts" / "ci"
HYPR_LANE = CI / "input-integrity-hyprland.sh"
XVFB_LANE = CI / "input-integrity-xvfb.sh"
LIB = CI / "input-integrity-lib.sh"
PROBE = CI / "uinput-probe.c"

# Keys that must never appear in the integrity key mix: on the main window
# Enter/Return can reach the clean action and F9/F10 are direct clean
# shortcuts (see src/main.zm key handler). Down opens the clean menu.
FORBIDDEN_KEYS = {"Enter", "Return", "\\r", "\\n", "F9", "F10", "Down"}


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


class ScriptSyntaxTests(unittest.TestCase):
    def test_all_integrity_scripts_pass_bash_syntax_check(self):
        for script in (HYPR_LANE, XVFB_LANE, LIB):
            with self.subTest(script=script.name):
                result = run(["bash", "-n", str(script)])
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_scripts_are_executable_and_gpl_headered(self):
        for script in (HYPR_LANE, XVFB_LANE, LIB):
            with self.subTest(script=script.name):
                self.assertTrue(os.access(script, os.X_OK), f"{script} not executable")
                head = script.read_text()[:200]
                self.assertIn("GPL-3.0-or-later", head)


class SafetyContractTests(unittest.TestCase):
    def test_key_mix_excludes_keys_that_can_reach_memory_reclaim(self):
        for script in (HYPR_LANE, XVFB_LANE):
            text = script.read_text()
            match = re.search(r"KEY_MIX=\(([^)]*)\)", text)
            self.assertIsNotNone(match, f"{script.name}: KEY_MIX array not found")
            keys = set(match.group(1).replace('"', "").split())
            self.assertEqual(keys & FORBIDDEN_KEYS, set(),
                             f"{script.name}: forbidden keys in mix: {keys & FORBIDDEN_KEYS}")

    def test_hyprland_lane_documents_enter_exclusion(self):
        text = HYPR_LANE.read_text()
        self.assertIn("Enter/Return", text)
        self.assertIn("EXCLUDED", text)


class EngineSelfTestTests(unittest.TestCase):
    def test_hyprland_lane_selftest_passes(self):
        result = run([str(HYPR_LANE), "--self-test"], timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("selftest PASS", result.stdout)

    def test_xvfb_lane_selftest_passes(self):
        result = run([str(XVFB_LANE), "--self-test"], timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("selftest PASS", result.stdout)

    def _load_selftest_report(self, artifact_dir, lane):
        """Generate the self-test report in place instead of relying on a
        checked-in generated file: CI checkouts never contain artifacts/."""
        report = REPO / "artifacts" / artifact_dir / "selftest-report.json"
        if not report.exists():
            env = dict(os.environ)
            env["ARTIFACT_DIR"] = str(REPO / "artifacts" / artifact_dir)
            result = run([str(lane), "--self-test"], env=env, timeout=120)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(report.exists(), f"missing {report}")
        return json.loads(report.read_text()), report

    def test_selftest_report_json_contract(self):
        data, path = self._load_selftest_report("input-integrity-hyprland", HYPR_LANE)
        self.assertEqual(data["totals"]["sent"], 6)
        self.assertEqual(data["totals"]["lost"], 1)
        self.assertEqual(data["totals"]["arrived_after_resend"], 1)
        self.assertEqual(data["totals"]["resends_used"], 1)
        # Resend cap is explicit and fixed at 1 by design.
        self.assertEqual(data["config"]["resend_cap"], 1)
        self.assertEqual(data["rounds"][0]["lost_keys"], ["Escape"])
        self.assertIn("loss_rate", data["totals"])

    def test_selftest_report_backend_is_labelled_not_real_hyprland(self):
        data, _ = self._load_selftest_report("input-integrity-hyprland", HYPR_LANE)
        self.assertEqual(data["backend"], "selftest")
        data_x, _ = self._load_selftest_report("input-integrity-xvfb", XVFB_LANE)
        self.assertEqual(data_x["backend"], "selftest")


class HonestLabellingTests(unittest.TestCase):
    def test_hyprland_lane_refuses_to_run_without_hyprland_session(self):
        env = dict(os.environ)
        env.pop("WAYLAND_DISPLAY", None)
        env.pop("HYPRLAND_INSTANCE_SIGNATURE", None)
        result = run([str(HYPR_LANE), "--self-test-does-not-mask-preflight"],
                     env=env, timeout=60)
        # --self-test is handled before preflight, so use a bogus mode that
        # falls through to the real-machine path and must refuse via exit 2.
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("refusing to mislabel", result.stderr + result.stdout)

    def test_xvfb_lane_sets_xtxt_backend_label(self):
        text = XVFB_LANE.read_text()
        self.assertIn("xvfb-xtxt", text)
        self.assertIn("does NOT prove", text)  # honesty boundary stated


class UinputProbeTests(unittest.TestCase):
    def test_probe_compiles_standalone(self):
        if not shutil.which("gcc"):
            self.skipTest("gcc not installed")
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "uinput-probe")
            result = run(["gcc", "-O2", "-Wall", "-o", out, str(PROBE)])
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(os.path.exists(out))

    def test_probe_documented_as_diagnostic_not_test_scorer(self):
        text = PROBE.read_text()
        self.assertIn("attribute", text)
        self.assertIn("UI_DEV_DESTROY", text)


if __name__ == "__main__":
    unittest.main()
