"""R7 smart-clean panel (Agent D): the pure GUI-logic half.

Layers, both fixture-driven, nothing alive:

  1. src/smart_clean_ui.zm — the pure panel logic (classification, rows,
     RunRecord, telemetry JSON, stop-reason mapping, fold state machine).
     Exercised through `zam test . smart_clean_ui`, the same way
     tests/test_r7_planner.py exercises the planner core.

  2. The wiring contract in src/main.zm, asserted here as source facts:
     the clean button enters the smart flow, the execution reuses the
     existing balance_exec bridge calls in the flow_execute order, the
     GUI thread never sleeps (no sample_sys() call on the tick path),
     and the CI mock source is the only snapshot source in test mode.

Nothing in this file reads /proc, writes a cgroup, or touches a window:
it is safe to run in any CI container.
"""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SMART_ZM = ROOT / "src" / "smart_clean_ui.zm"
MAIN_ZM = ROOT / "src" / "main.zm"
DIAG_ZM = ROOT / "src" / "diagnostics.zm"

# The full stop-name set of the executor (native/balance_policy.c,
# mr_pol_stop_name). The .zm mapping must cover every one of them.
EXECUTOR_STOP_NAMES = [
    "none", "target_met", "refault", "pressure_worse", "telemetry_missing",
    "cancelled", "cooldown", "no_trigger", "budget_spent", "no_target",
    "pressure_baseline", "pressure_peak", "swapping", "no_gain",
]


def _zam_testSuite(filter_name: str) -> tuple[int, str]:
    cache = tempfile.mkdtemp(prefix="zamak-smart-ui-")
    try:
        env = dict(os.environ, ZAMAK_CACHE_DIR=cache)
        ran = subprocess.run(["zam", "test", ".", filter_name],
                             cwd=ROOT, env=env,
                             capture_output=True, text=True, timeout=1200)
        return ran.returncode, ran.stdout + ran.stderr
    finally:
        shutil.rmtree(cache, ignore_errors=True)


class TestSmartCleanUiZamCore(unittest.TestCase):
    """The .zm panel logic, via its own zam test fixtures."""

    @unittest.skipUnless(shutil.which("zam"), "zam toolchain not installed")
    def test_smart_clean_ui_zam_suite_passes(self):
        code, output = _zam_testSuite("smart_clean_ui")
        self.assertEqual(code, 0, f"zam test . smart_clean_ui failed:\n{output[-4000:]}")
        # The filter must actually have run the smart_clean_ui fixtures —
        # a silent "no tests matched" would prove nothing.
        self.assertIn("smart_clean_ui.", output)
        self.assertRegex(output, r"test result: ok\. \d+ passed")
        self.assertIn("0 failed", output)

    def test_panel_module_is_pure_no_fs_no_env_no_clock(self):
        source = SMART_ZM.read_text()
        code = "\n".join(l for l in source.splitlines() if not l.strip().startswith("#"))
        self.assertNotIn("use std/fs", code)
        self.assertNotIn("use std/env", code)
        self.assertNotIn("fs.read", code)
        self.assertNotIn("fs.write", code)
        self.assertNotIn("env.var", code)
        self.assertNotIn("time.time", code)
        self.assertNotIn("time.sleep", code)
        # Sampling lives in main.zm; the module must not even name /proc
        # outside a comment.
        self.assertNotIn("/proc/", code)
        self.assertNotIn("/sys/fs/cgroup/", code.split("fixture_sys")[0].split("mock_sys_summary")[0])

    def test_module_never_records_an_instantaneous_peak(self):
        # The result headline must be a settled observation: the RunRecord
        # and the telemetry JSON have no peak field at all.
        code = "\n".join(l for l in SMART_ZM.read_text().splitlines()
                         if not l.strip().startswith("#"))
        # "pressure_peak" is the executor's own stop name and must stay;
        # anything else named peak (a recorded instantaneous peak) must not.
        self.assertNotIn("peak", code.lower().replace("pressure_peak", ""))

    def test_record_json_schema_has_every_contract_field(self):
        # docs/R7-SHARED-CONTRACT.md result fields, all present in the
        # telemetry writer — requested is NEVER named "released".
        for key in [
            "pre_available_bytes", "pre_psi_centi", "pre_refault_pages",
            "pre_zram_compr_kib", "requested_bytes", "accepted_bytes",
            "target_delta_bytes", "batches", "stop_name", "verdict_name",
            "settled_30s_bytes", "settled_60s_bytes", "refault_delta_pages",
            "zram_cost_delta_kib", "psi_after_centi", "done_30", "done_60",
        ]:
            self.assertIn(f'"{key}"', SMART_ZM.read_text())
        source = SMART_ZM.read_text()
        self.assertNotIn('"released"', source)
        self.assertNotIn("released_bytes", source)


class TestStopReasonMapping(unittest.TestCase):
    """Every executor stop name has a user sentence; unknowns still answer."""

    def test_mapping_covers_every_executor_stop_name(self):
        source = SMART_ZM.read_text()
        for name in EXECUTOR_STOP_NAMES:
            self.assertIn(f'if name == "{name}"', source,
                          f"stop_reason_text misses the executor stop '{name}'")

    def test_mapping_source_names_the_authoritative_switch(self):
        source = SMART_ZM.read_text()
        self.assertIn("native/balance_policy.c", source)
        self.assertIn("mr_pol_stop_name", source)

    def test_early_stop_set_is_subset_of_executor_names(self):
        source = SMART_ZM.read_text()
        block = source.split("pub fn stopped_early_name")[1].split("pub fn stop_reason_text")[0]
        for name in ["refault", "pressure_worse", "pressure_peak",
                     "pressure_baseline", "telemetry_missing", "cancelled",
                     "swapping", "no_gain"]:
            self.assertIn(f'"{name}"', block)
        for name in ["budget_spent", "none", "target_met", "cooldown",
                     "no_trigger", "no_target"]:
            self.assertNotIn(f'if name == "{name}"', block)


class TestMainWindowWiring(unittest.TestCase):
    """The one-click wiring, asserted as source facts on src/main.zm."""

    def setUp(self):
        self.source = MAIN_ZM.read_text()

    def test_clean_button_targets_enter_the_smart_flow(self):
        # Targets 19 and 20 (the big canvas button and its arrow) both call
        # smart_open; flow_open stays for the menu paths.
        block = self.source.split("elif target == 20.0:")[1].split("elif target == 960.0:")[0]
        self.assertIn("smart_open(s)", block)
        self.assertNotIn("flow_open(s)", block)
        block19 = self.source.split("elif target == 19.0:")[1].split("elif target == 960.0:")[0]
        self.assertIn("smart_open(s)", block19)

    def test_execution_reuses_the_existing_authorized_path(self):
        # The smart execution start mirrors flow_execute's enrollment: same
        # refresh, eligible-only enrollment, action-record bracket. No new
        # privilege surface, no second write path.
        for call in ["bal_refresh(s)", "bal_rescan(s)",
                     "mr_bal_bridge_policy_enroll_clear()",
                     "mr_bal_bridge_scope_refresh(i) == 1",
                     "mr_bal_bridge_scope_eligible() == 1",
                     "mr_bal_bridge_policy_enroll(i)",
                     "mr_bal_bridge_action_begin()",
                     "mr_bal_bridge_action_close_auto()",
                     "mr_bal_bridge_policy_plan()",
                     "mr_bal_bridge_policy_run_batch()",
                     "mr_bal_bridge_policy_continue()",
                     "mr_bal_bridge_policy_finish()"]:
            self.assertIn(call, self.source)
        # The gates and the four-step flow are untouched.
        self.assertIn("fn flow_execute(s: &mut MainWindow):", self.source)
        self.assertIn("fn flow_refresh_risk(s: &mut MainWindow):", self.source)

    def test_gui_thread_never_sleeps_on_the_smart_path(self):
        # Sampling must be tick-paced: sample_sys() (which sleeps one
        # second) must not be called anywhere in main.zm.
        self.assertNotIn("diagnostics.sample_sys", self.source)
        self.assertNotIn("time.sleep", self.source)

    def test_declined_branch_executes_nothing(self):
        block = self.source.split("fn smart_decline(")[1].split("fn smart_execute_start(")[0]
        self.assertIn("PHASE_DECLINED", block)
        self.assertNotIn("policy_run_batch", block)
        self.assertNotIn("policy_enroll", block)

    def test_mock_source_only_in_test_mode(self):
        # The CI fixture may only feed the panel when test_mode is on: the
        # flag is seeded from test_mode at open time and the analyze step
        # branches on it for both the sampling and the plan.
        open_block = self.source.split("fn smart_open(")[1].split("fn smart_close(")[0]
        self.assertIn("s.smart_mock = s.test_mode", open_block)
        block = self.source.split("fn smart_analyze_step(")[1].split("fn smart_decline(")[0]
        self.assertIn("s.smart_mock", block)
        self.assertIn("mock_sys_summary", block)
        self.assertNotIn("planner.plan(&smart_clean_ui.mock_sys_summary()", self.source.split("fn smart_execute_start(")[1].split("fn smart_finish_run(")[0])

    def test_interactive_contract_targets_unchanged(self):
        # 102 (exit), 103 (balanced picker), 104 (deep clean) keep their
        # semantics; F9/F10 reach the same menu actions.
        self.assertIn('elif target == 104.0:', self.source)
        block104 = self.source.split("elif target == 104.0:")[1].split("elif target == 103.0:")[0]
        self.assertIn("Deep clean", block104)
        block103 = self.source.split("elif target == 103.0:")[1].split("elif target == 102.0:")[0]
        self.assertIn("s.bal_view = 1", block103)
        block102 = self.source.split("elif target == 102.0:")[1].split("elif target == 201.0")[0]
        self.assertIn("ui.quit()", block102)
        self.assertIn('name == "F9"', self.source)
        self.assertIn('name == "F10"', self.source)

    def test_canvas_contract_untouched(self):
        # The smart panel draws inside the pulse-panel footprint; the
        # 337x369 canvas constants stay in ui_geometry (whose tests pin
        # them) and are not overridden anywhere in main.zm.
        self.assertNotIn("smart_panel_rect", self.source)  # reuses pulse_panel_rect
        self.assertIn("ui_geometry.pulse_panel_rect(s.width, s.height)",
                      self.source.split("fn draw_smart_panel(")[1].split("fn smart_fit(")[0])
        # No hard-coded window size may appear in the smart functions.
        smart_half = self.source.split("# ---- R7 smart clean")[1].split("fn value(")[0]
        smart_code = "\n".join(l for l in smart_half.splitlines() if not l.strip().startswith("#"))
        self.assertNotIn("337", smart_code)
        self.assertNotIn("369", smart_code)


class TestTelemetryPersistence(unittest.TestCase):
    """Result-page persistence: user cache dir, never preferences.conf."""

    def test_telemetry_writes_to_the_cache_dir_only(self):
        source = MAIN_ZM.read_text()
        dir_block = source.split("fn smart_cache_dir(")[1].split("fn smart_write_telemetry(")[0]
        self.assertIn("XDG_CACHE_HOME", dir_block)
        self.assertIn(".cache", dir_block)
        write_block = "\n".join(l for l in source.split("fn smart_write_telemetry(")[1].split("fn smart_fit(")[0].splitlines()
                                if not l.strip().startswith("#"))
        write_code = write_block.lower().replace("never preferences.conf", "")
        self.assertIn("smart_clean_ui.TELEMETRY_DIR", write_block)
        self.assertIn("smart_clean_ui.TELEMETRY_FILE", write_block)
        # The only file the block names is the telemetry JSON under the
        # cache dir; no preferences path anywhere.
        self.assertNotIn("preferences.conf", write_block.split("#")[0])
        self.assertNotIn("mr_preferences", write_block)

    def test_preferences_conf_is_never_touched_by_smart_code(self):
        # The only preferences writes stay in the existing persist_* helpers.
        source = MAIN_ZM.read_text()
        smart_half = source.split("fn smart_open(")[1]
        self.assertNotIn("mr_preferences_set", smart_half.split("fn value(")[0])


class TestDiagnosticsBinding(unittest.TestCase):
    """The panel binds A's snapshots and B's plan without forking them."""

    def test_panel_binds_the_shared_diagnostics_module(self):
        source = SMART_ZM.read_text()
        self.assertIn("use diagnostics", source)
        self.assertIn("use planner", source)
        self.assertIn("diagnostics.SysSnapshot", source)
        self.assertIn("planner.SysSummary", source)
        self.assertIn("planner.config_default()", source)

    def test_estimate_is_the_scope_inactive_file_sum(self):
        source = SMART_ZM.read_text()
        self.assertIn("inactive_file_bytes", source)
        self.assertIn("safe_reclaim_estimate_bytes", source)
        self.assertIn("estimate_from_summaries", source)

    def test_main_does_not_reimplement_the_planner(self):
        # No planner decision logic may be duplicated in main.zm: the only
        # planner entry point used there is plan() itself.
        source = MAIN_ZM.read_text()
        self.assertIn("planner.plan(", source)
        self.assertNotIn("worth_cleaning =", source.replace(
            source[source.find("s.smart_plan.worth_cleaning"):source.find("s.smart_plan.worth_cleaning")], ""))


if __name__ == "__main__":
    unittest.main()
