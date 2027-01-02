#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Static contract tests for the UI pixel baseline and real-host evidence."""

import py_compile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "ci" / "compare_ui_pixel_baseline.py"
REAL_HOST_SCRIPT = ROOT / "scripts" / "ci" / "real-host-tray-verify.py"
WORKFLOW = ROOT / ".github" / "workflows" / "windows-ui-reference.yml"
BASELINE_DOC = ROOT / "docs" / "UI-PIXEL-BASELINE.md"
STATUS_DOC = ROOT / "docs" / "UI-PARITY-STATUS.md"


class UiPixelBaselineTest(unittest.TestCase):
    def test_comparator_compiles_and_uses_baseline_verdict(self):
        py_compile.compile(str(SCRIPT), doraise=True)
        source = SCRIPT.read_text()
        self.assertIn("BASELINE_ONLY; NOT PIXEL PASS", source)
        self.assertIn("WINDOWS_DARK_ZH_MIXED_LANGUAGE", source)
        self.assertIn("DIMENSION_MISMATCH; NOT PIXEL PASS", source)
        self.assertIn("client_origin_in_window", source)

    def test_x11_csd_geometry_contract_is_pinned(self):
        native = (ROOT / "native" / "gui_window.c").read_text()
        self.assertIn("measure_x11_csd_insets", native)
        self.assertIn("GdkX11Display", native)
        p2c = (ROOT / "scripts" / "ci" / "p2c-settings-xvfb.sh").read_text()
        self.assertIn("expected 347", p2c)
        self.assertIn("expected 568", p2c)
        self.assertIn("full_w - 10", p2c)
        p2b = (ROOT / "scripts" / "ci" / "p2b-production-xvfb.sh").read_text()
        self.assertIn("readonly expected_width=347", p2b)
        self.assertIn("readonly min_height=425", p2b)

    def test_real_host_script_compiles_and_exposes_verification_modes(self):
        py_compile.compile(str(REAL_HOST_SCRIPT), doraise=True)
        source = REAL_HOST_SCRIPT.read_text()
        for mode in ("ci-actions", "prod", "start-minimized", "zh", "close-to-tray", "sparkline-soak"):
            self.assertIn(f'"{mode}"', source)
        self.assertIn("IsStatusNotifierHostRegistered", source)
        self.assertIn("hl.dsp.window.close", source)
        self.assertIn("REAL_HOST_SPARKLINE_SOAK_OK", source)

    def test_windows_reference_workflow_is_opt_in_and_pinned(self):
        workflow = WORKFLOW.read_text()
        self.assertIn("windows-2022", workflow)
        self.assertIn("scripts/ci/windows-native-baseline.ps1", workflow)
        self.assertIn("windows-native-3.5.2-reference", workflow)
        self.assertIn("workflow_dispatch", workflow)
        self.assertIn("pull_request", workflow)
        self.assertIn("paths:", workflow)
        self.assertIn("retention-days: 14", workflow)

    def test_baseline_doc_records_provenance_and_no_pass_claim(self):
        doc = BASELINE_DOC.read_text()
        for expected in (
            "53265350237",
            "windows-native-3.5.2-reference",
            "2f5c55d15f69a2c88859e036b16c6f4c971e1968",
            "dd55a81d56e8c32918e5190b2ec2a1f2a7edbbca884627439b4b619fdfb5602d",
            "53259767123",
            "18450272945",
            "558×335",
            "BASELINE_ONLY; NOT PIXEL PASS",
            "DIMENSION_MISMATCH; NOT PIXEL PASS",
            "WINDOWS_DARK_ZH_MIXED_LANGUAGE",
            "17.9779%",
            "73.6714%",
            "7.1749%",
            "72.0173%",
            "347×425",
            "568×391",
            "e381636ad6817c34c87a0d206d6109713de359f81b985882bfd1eab82bfcce0b",
            "v0.4.0-beta.2",
        ):
            self.assertIn(expected, doc)

    def test_status_doc_records_real_host_evidence_and_baseline(self):
        status = STATUS_DOC.read_text()
        self.assertIn("Implemented in this change: Real-host tray verification and pixel baseline", status)
        self.assertIn("Implemented in this change: Update check", status)
        self.assertIn("| Tray icon/menu real-host verification | VERIFIED |", status)
        self.assertIn("memreduct-spark-t1-64.png", status)
        self.assertIn("ABOUT_PIXEL_AE 4338.21", status)
        self.assertIn("53265350237", status)
        self.assertIn("docs/UI-PIXEL-BASELINE.md", status)
        self.assertIn("NOT PASS", status)
        self.assertIn("v0.4.0-beta.2", status)


if __name__ == "__main__":
    unittest.main()
