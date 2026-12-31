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

import json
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

# The stop-name sets the mapping must cover: the policy layer
# (native/balance_policy.c mr_pol_stop_name) and the executor layer
# (native/balance_reclaim.c mr_bal_stop_name, R8 appended values). The .zm
# mapping is by NAME, never by number, so both sets live here.
EXECUTOR_STOP_NAMES = [
    "none", "target_met", "refault", "pressure_worse", "telemetry_missing",
    "cancelled", "cooldown", "no_trigger", "budget_spent", "no_target",
    "pressure_baseline", "pressure_peak", "swapping", "no_gain",
]

# R8 appended executor names (Agent A, append-only ABI): the fail-closed
# measurement state and the three EAGAIN states that replace the folded
# "no cold pages" report.
R8_EXECUTOR_STOP_NAMES = [
    "measurement_unavailable", "eagain_ask_unmet",
    "eagain_partial_reclaimed", "eagain_unverifiable",
]

# R20 appended product engine stop names for recent anonymous refault guards.
R20_EXECUTOR_STOP_NAMES = ["refault_high", "refault_unknown"]


def _zam_testSuite(filter_name: str) -> tuple[int, str]:
    # R8-R1: the default cache, exactly like CI. An ISOLATED mkdtemp cache
    # deterministically trips a zam cache defect here (fresh cache + the
    # smart_clean_ui filter rebuilds the full vendor link, then fails with
    # "corrupt cache entry" for the binary it just produced) — recorded in
    # R8-R1-REMEDIATION-REPORT.md as an upstream zam issue, not worked
    # around by mocking anything.
    ran = subprocess.run(["zam", "test", ".", filter_name],
                         cwd=ROOT, capture_output=True, text=True, timeout=1200)
    return ran.returncode, ran.stdout + ran.stderr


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
            "pre_zram_compr_kib", "pre_snapshot_phase",
            "host_counter_window", "host_counter_samples",
            "requested_bytes", "accepted_bytes",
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
        for name in EXECUTOR_STOP_NAMES + R8_EXECUTOR_STOP_NAMES + R20_EXECUTOR_STOP_NAMES:
            self.assertIn(f'if name == "{name}"', source,
                          f"stop_reason_text misses the executor stop '{name}'")

    def test_r20_refault_stops_have_chinese_and_english_text(self):
        block = SMART_ZM.read_text().split("pub fn stop_reason_text")[1].split(
            "pub fn execution_outcome_text")[0]
        for phrase in (
            "Stopped early: recent anonymous page refaults exceeded the safety threshold.",
            "提前停止：最近匿名页回读超过安全阈值。",
            "Stopped early: the recent anonymous refault counter was unreadable or reset.",
            "提前停止：最近匿名页回读计数不可读或发生重置。",
        ):
            self.assertIn(phrase, block)

    def test_unknown_stop_name_has_an_explicit_fallback(self):
        # R8: a stop name the UI does not know yet must render as
        # "unknown stop reason" + the raw name, never silence.
        source = SMART_ZM.read_text()
        self.assertIn("Unknown stop reason", source)
        self.assertIn("未知停止原因", source)

    def test_mapping_source_names_the_authoritative_switch(self):
        source = SMART_ZM.read_text()
        self.assertIn("native/balance_policy.c", source)
        self.assertIn("mr_pol_stop_name", source)

    def test_early_stop_set_is_subset_of_executor_names(self):
        source = SMART_ZM.read_text()
        block = source.split("pub fn stopped_early_name")[1].split("pub fn stop_reason_text")[0]
        for name in ["refault", "refault_high", "refault_unknown",
                     "pressure_worse", "pressure_peak",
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
        # smart_open; the retired four-step flow panel is fully gone (R8
        # dead-code removal, call-chain-audited).
        block = self.source.split("elif target == 20.0:")[1].split("elif target == 960.0:")[0]
        self.assertIn("smart_open(s)", block)
        self.assertNotIn("flow_open(s)", block)
        block19 = self.source.split("elif target == 19.0:")[1].split("elif target == 960.0:")[0]
        self.assertIn("smart_open(s)", block19)

    def test_retired_flow_panel_is_dead_code_free(self):
        # R8: flow_open had no callers after R7. The panel, its step machine
        # and its rect functions are removed; what survives is the risk
        # evidence read (flow_refresh_risk), reused by the confirmation page.
        for gone in ["fn flow_open(", "fn flow_execute(",
                     "fn flow_advance_to_scope(", "fn draw_flow_panel("]:
            self.assertNotIn(gone, self.source)
        self.assertNotIn("flow_view", self.source)
        self.assertNotIn("flow_step", self.source)
        # ui_geometry, comments stripped (the retirement note may name the
        # removed functions in prose; the CODE may not).
        geometry_code = "\n".join(
            l for l in (ROOT / "src" / "ui_geometry.zm").read_text().splitlines()
            if not l.strip().startswith("#"))
        for gone in ["flow_primary_rect", "flow_close_rect"]:
            self.assertNotIn(gone, geometry_code)
        # Still alive, still used.
        self.assertIn("fn flow_refresh_risk(s: &mut MainWindow):", self.source)
        self.assertIn("flow_row_y", geometry_code)

    def test_execution_reuses_the_existing_authorized_path(self):
        # The smart execution start mirrors the retired flow_execute's
        # enrollment: same refresh, eligible-only enrollment, action-record
        # bracket. No new privilege surface, no second write path.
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
        # The confirmation page reuses the flow's risk evidence read, and the
        # gates are untouched.
        confirm_block = self.source.split("fn smart_confirm_start(")[1].split("fn smart_confirm_execute(")[0]
        self.assertIn("flow_refresh_risk(s)", confirm_block)
        self.assertNotIn("policy_enroll", confirm_block)
        self.assertNotIn("policy_run_batch", confirm_block)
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

    def test_confirm_page_enrolls_and_executes_nothing(self):
        # R8: the plan being "worth it" is not enough — the user confirms the
        # scope first (PHASE_CONFIRM), and nothing is enrolled/executed until
        # smart_confirm_execute passes the same risk gate.
        source = self.source
        self.assertIn("PHASE_CONFIRM", source)
        start_block = source.split("fn smart_confirm_start(")[1].split("fn smart_execute_cancel(")[0]
        self.assertNotIn("policy_enroll", start_block)
        self.assertNotIn("policy_run_batch", start_block)
        exec_block = source.split("fn smart_confirm_execute(")[1].split("fn smart_confirm_cancel(")[0]
        self.assertIn("flow_risk_ok", exec_block)
        self.assertIn("smart_execute_start(s)", exec_block)

    def test_executing_page_cancel_stops_further_batches(self):
        # R8: the executing page has a Cancel button; the current batch
        # finishes, no further batch is issued, and the record honestly says
        # "cancelled" instead of the last batch's policy stop.
        source = self.source
        cancel_fn = source.split("fn smart_execute_cancel(")[1].split("fn smart_decline(")[0]
        self.assertIn("smart_cancel_requested = true", cancel_fn)
        step_block = source.split("fn smart_execute_step(")[1].split("fn smart_finish_run(")[0]
        self.assertIn("smart_cancel_requested", step_block)
        finish_block = source.split("fn smart_finish_run(")[1].split("fn smart_open_result(")[0]
        self.assertIn('s.smart_stop = "cancelled"', finish_block)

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


class TestAdvancedWorkingsetEntry(unittest.TestCase):
    """R8: the smart panel's advanced (working-set PAGEOUT) entry."""

    def setUp(self):
        self.source = MAIN_ZM.read_text()

    def test_entry_is_wired_with_its_own_target(self):
        # Entry line drawn on the terminal pages, target 962, sub-page with
        # back (963) and pick-a-process (964).
        self.assertIn("fn smart_adv_entry_visible(s: &MainWindow) -> bool:", self.source)
        self.assertIn("fn smart_adv_entry_rect(panel: &ui.Rect) -> ui.Rect:", self.source)
        self.assertIn("fn draw_smart_adv_page(", self.source)
        for target in ["elif target == 962.0:", "elif target == 963.0:",
                       "elif target == 964.0:"]:
            self.assertIn(target, self.source)

    def test_disabled_build_gets_an_honest_page_not_a_dead_button(self):
        # mr_wsbr_enabled()==0 (default production profile): the page says
        # the build does not include the feature and how it ships; the entry
        # itself stays reachable (no grey-dead button).
        adv_block = self.source.split("fn draw_smart_adv_page(")[1].split("fn smart_draw_advanced(")[0]
        self.assertIn("mr_wsbr_enabled()", adv_block)
        self.assertIn("此构建未启用高级工作集回收", adv_block)
        self.assertIn("m1-opt-in-candidate", adv_block)

    def test_page_labels_scope_risk_and_authorization(self):
        adv_block = self.source.split("fn draw_smart_adv_page(")[1].split("fn smart_draw_advanced(")[0]
        self.assertIn("MADV_PAGEOUT", adv_block)
        self.assertIn("pkexec", adv_block)
        self.assertIn("Polkit", adv_block)
        self.assertIn("ZRAM", adv_block)

    def test_picker_hands_off_to_the_existing_xproc_flow(self):
        # The advanced entry reuses the cross-process picker and its whole
        # confirm/run/cancel/result chain; nothing is duplicated.
        block = self.source.split("fn smart_adv_open_picker(")[1].split("fn smart_phase_title(")[0]
        self.assertIn("xproc_scan(s)", block)
        self.assertIn("choose_xproc_mode(s, 2)", block)
        self.assertIn("xproc_workingset_available(s)", block)
        # The handoff must not enroll or execute anything itself.
        self.assertNotIn("policy_enroll", block)
        self.assertNotIn("mr_wsbr_snapshot_start", block)

    def test_wsbr_ffi_contract_functions_are_called_by_the_chain(self):
        # B's contract: the bridge calls the wsbr FFI; the GUI must not
        # re-implement any of it.
        for fn in ["mr_wsbr_enabled()", "mr_wsbr_preflight()",
                   "mr_wsbr_snapshot_select(", "mr_wsbr_snapshot_start(",
                   "mr_wsbr_poll()", "mr_wsbr_cancel()"]:
            self.assertIn(fn, self.source)


class TestResultPageFourNumbers(unittest.TestCase):
    """R8: requested / advised / accepted / settled are four numbers."""

    def setUp(self):
        self.source = MAIN_ZM.read_text()

    def test_wsbr_result_page_shows_four_separate_numbers(self):
        # B's reply contract (workingset_helper.h): requested (clamped ask
        # echoed back), advised (handed to MADV_PAGEOUT), accepted (what the
        # syscall reported) — three different numbers, plus the helper's
        # MemAvailable pair. R8-R1 (C1): that pair is an IMMEDIATE before/
        # after observation and must be labelled as such — never "settled".
        # Never merged into one "released" figure.
        wsbr_block = self.source.split("# Q18-F workingset result page. R8 contract:")[1].split("elif s.xproc_mode_choice == 0:")[0]
        self.assertIn("mr_wsbr_result_requested_bytes()", self.source)
        self.assertIn("mr_wsbr_result_advised_bytes()", self.source)
        self.assertIn("mr_wsbr_result_accepted_bytes()", self.source)
        # The page reads the three stored numbers (filled in xproc_finish).
        self.assertIn("s.xproc_advised_bytes", wsbr_block)
        self.assertIn("s.xproc_after_wsbr_accepted", wsbr_block)
        self.assertIn("Requested", wsbr_block)
        self.assertIn("Advised", wsbr_block)
        self.assertIn("Accepted", wsbr_block)
        # R8-R1 (C1): the immediate pair is labelled as immediate; the
        # "Settled" wording is banned from this page.
        self.assertIn("immediate before→after, NOT settled", wsbr_block)
        self.assertNotIn("Settled MemAvailable", wsbr_block)
        self.assertNotIn("稳态 MemAvailable", wsbr_block)
        # R8-R1 (A2): an invalid reading is shown as unavailable, not 0 KiB.
        self.assertIn("mem_before_valid", self.source)
        self.assertIn("unavailable", wsbr_block)
        # The old merged line ("Helper advised: X of Y") is gone.
        self.assertNotIn("Helper advised", wsbr_block)

    def test_wsbr_requested_comes_from_the_helper_echo(self):
        # R8 fix: the requested number is the helper's own echo, not the
        # candidate's private-resident estimate.
        self.assertNotIn("s.xproc_requested_bytes = s.xproc_target_bytes", self.source)
        finish_block = self.source.split("fn xproc_finish(")[1].split("fn xproc_start_selected(")[0]
        self.assertIn("s.xproc_requested_bytes = mr_wsbr_result_requested_bytes()", finish_block)

    def test_wsbr_reserve_is_nonzero_production_floor(self):
        # R8-R1 (A4): the GUI passes the approved non-zero reserve to every
        # workingset start; a literal 0 reserve (the pre-R8 call) is banned —
        # the helper would (rightly) refuse it, and the intent was to waive
        # the floor.
        self.assertIn("mr_wsbr_snapshot_start(budget, 8, mr_workingset_reserve_bytes())", self.source)
        self.assertNotIn("mr_wsbr_snapshot_start(budget, 8, 0)", self.source)

    def test_wsbr_budget_choices_respect_helper_ceiling(self):
        # R8-R1 (A7): the 1 GiB choice can never execute (8×64 MiB = 512 MiB
        # helper schedule); the UI clamps the workingset-mode budget and says
        # so in the limit text.
        self.assertIn("fn xproc_wsbr_budget_ceiling", self.source)
        self.assertIn("helper batch ceiling (8×64 MiB)", self.source)
        self.assertIn("if mode == 2: min(xproc_budget_limit(choice), xproc_wsbr_budget_ceiling())", self.source)

    def test_smart_result_page_keeps_requested_accepted_settled_apart(self):
        result_code = "\n".join(
            l for l in self.source.split("fn smart_draw_result(")[1].split("fn smart_draw_advanced(")[0].splitlines()
            if not l.strip().startswith("#"))
        self.assertIn("Requested", result_code)
        self.assertIn("accepted", result_code)
        self.assertIn("Settled", result_code)
        # No "released" wording anywhere on the result page.
        self.assertNotIn("released", result_code.lower())


class TestR19ResultAttributionUi(unittest.TestCase):
    """R19-A: execution / scope / host observations stay separate in the UI."""

    def setUp(self):
        self.main = MAIN_ZM.read_text()
        self.smart = SMART_ZM.read_text()

    def test_schema2_telemetry_separates_execution_scope_host_and_zram(self):
        for key in (
            "schema", "deprecated_fields", "execution_outcome_name",
            "execution_outcome_code", "scope_observation_valid",
            "scope_file_delta_bytes", "scope_anon_delta_bytes",
            "scope_swap_delta_bytes", "scope_refault_file_pages",
            "scope_observation_source", "scope_observation_window",
            "host_observation_valid", "host_mem_available_delta",
            "host_mem_free_delta", "host_swap_cached_delta",
            "host_psi_before_centi", "host_swap_in_pages",
            "host_swap_out_pages", "host_refault_anon_pages",
            "host_refault_file_pages", "host_settled_30s_delta",
            "host_settled_60s_delta", "host_settled_300s_delta",
            "host_observation_source", "host_observation_window",
            "host_counter_window", "host_counter_samples",
            "pre_snapshot_phase",
            "causal_attribution_possible", "zram_device_count",
            "zram_devices",
        ):
            self.assertIn(key, self.smart)
        writer = self.smart.split("pub fn telemetry_json(")[1].split("fn json_num(")[0]
        self.assertIn('\\"schema\\":2', writer)
        self.assertIn('\\"format\\":\\"memreduct-gui-smart-clean\\"', writer)
        self.assertIn('\\"deprecated_fields\\"', writer)
        self.assertIn('\\"pre_snapshot_phase\\"', writer)
        self.assertIn('\\"host_counter_window\\"', writer)
        self.assertIn('\\"host_counter_samples\\"', writer)
        self.assertIn('\\"anon_net_estimate_bytes\\":-1', writer)
        self.assertIn('\\"total_net_estimate_bytes\\":-1', writer)
        self.assertNotIn('\\"outcome_name\\":', writer)
        self.assertIn("test_r19_telemetry_schema2_round_trip", self.smart)
        self.assertIn("test_r19_schema1_legacy_outcome_is_preserved", self.smart)

    def test_schema2_zram_sample_is_valid_json(self):
        block = self.smart.split("fn test_r19_telemetry_schema2_round_trip")[1].split("fn test_r19_schema1")[0]
        self.assertNotIn("{{", block)
        line = next((l for l in block.splitlines() if "let zsample =" in l), None)
        self.assertIsNotNone(line)
        expr = line.split("=", 1)[1].strip()
        parts = []
        for token in expr.split("+"):
            token = token.strip()
            if token == "ob":
                parts.append("{")
            elif token == "cb":
                parts.append("}")
            elif token.startswith('"') and token.endswith('"'):
                parts.append(json.loads(token))
            else:
                self.fail(f"unexpected zsample token: {token!r}")
        sample = "".join(parts)
        parsed = json.loads(sample)
        self.assertEqual([d["name"] for d in parsed], ["zram0", "zram1"])
        self.assertEqual([d["used_delta"] for d in parsed], [-1024, 2048])

    def test_main_result_card_keeps_r18_layout_and_removes_net_estimate(self):
        summary = self.main.split("fn draw_result_summary(")[1].split("fn draw_detail_block(")[0]
        for phrase in (
            "Host estimated used before cleanup", "Target memory usage",
            "Target gap reduction (observed)", "Still short of target",
            "Scope file pages change", "Scope anon pages change",
            "Batches executed", "Stop reason:",
            "清理范围文件页变化", "清理范围匿名页变化",
            "清理前整机估算已用内存",
        ):
            self.assertIn(phrase, summary)
        for banned in ("net estimate", "净收益", "净释放", "File pages reduced",
                       "Anonymous pages reduced"):
            self.assertNotIn(banned, summary)
        self.assertIn("Host observation; natural fluctuation and background load not excluded", summary)
        self.assertIn("整机观测值，尚未排除自然波动与背景负载", summary)

    def test_main_details_group_execution_scope_host_zram_and_validity(self):
        details = self.main.split("fn draw_result_details(")[1].split("fn smart_draw_result_panel(")[0]
        for phrase in (
            "Execution facts", "Scope observation", "Host observation",
            "ZRAM devices (host observation)", "Data validity",
            "Causal attribution: ", "not possible", "Host settled MemAvailable: immediate",
            "+30s", "+60s", "+300s", "ZRAM per-device",
            "执行事实", "目标范围观测", "整机观测", "数据有效性",
        ):
            self.assertIn(phrase, details)
        for banned in ("net estimate", "净收益", "净释放", "ZRAM physical cost",
                       "partial_gain", "net_observed"):
            self.assertNotIn(banned, details)
        self.assertIn("smart_zram_devices_text", details)
        self.assertIn("ZRAM per-device: ", details)
        self.assertIn("draw_detail_block_lines", details)
        self.assertIn("more devices (see JSON/CLI)", details)
        self.assertIn("其余", details)
        self.assertIn("result_observation(s.smart_done30, s.smart_settled30, s.zh)", details)
        self.assertIn("result_observation(s.smart_done60, s.smart_settled60, s.zh)", details)
        self.assertIn("result_observation(s.smart_done300, s.smart_settled300, s.zh)", details)

    def test_result_and_xproc_buttons_use_text_in_centering(self):
        result_button = self.main.split("fn result_button(")[1].split("fn result_status_phrase(")[0]
        self.assertIn("p.text_in(rect, text, fg, size=8.5, bold=false, align=ui.CENTER)", result_button)
        self.assertNotIn("rect.h - 13.0", result_button)
        xproc_button = self.main.split("fn xproc_button(")[1].split("fn draw_xproc(")[0]
        self.assertIn("p.text_in(&inner, text, fg, size=8.0, bold=false, align=ui.LEFT)", xproc_button)
        self.assertIn("p.text_in(&inner, text, disabled, size=8.0, bold=false, align=ui.LEFT)", xproc_button)
        self.assertNotIn("rect.h - 13.0", xproc_button)
        step_button = self.main.split("fn draw_smart_step_button(")[1].split("fn smart_confirm_panel_rect(")[0]
        self.assertIn("p.text_in(rect, text, fg, size=8.0, bold=false, align=ui.CENTER)", step_button)

    def test_main_wires_r19_bridge_getters_and_fields(self):
        for getter in (
            "mr_bal_bridge_product_execution_outcome_code()",
            "mr_bal_bridge_product_execution_outcome_name()",
            "mr_bal_bridge_product_scope_observation_valid()",
            "mr_bal_bridge_product_scope_file_delta_bytes()",
            "mr_bal_bridge_product_scope_anon_delta_bytes()",
            "mr_bal_bridge_product_scope_swap_delta_bytes()",
            "mr_bal_bridge_product_host_observation_valid()",
            "mr_bal_bridge_product_host_mem_free_delta()",
            "mr_bal_bridge_product_host_psi_before_centi()",
            "mr_bal_bridge_product_host_swap_in_pages()",
            "mr_bal_bridge_product_host_counter_window()",
            "mr_bal_bridge_product_host_counter_samples()",
            "mr_bal_bridge_product_host_swap_out_pages()",
            "mr_bal_bridge_product_causal_attribution_possible()",
            "mr_bal_bridge_product_zram_device_count()",
            "mr_bal_bridge_product_zram_devices_json()",
            "mr_bal_bridge_product_zram_devices_text()",
        ):
            self.assertIn(getter, self.main)
        populate = self.main.split("fn populate_smart_result(")[1].split("fn smart_finish_run(")[0]
        auto = self.main.split("fn populate_auto_smart_result(")[1].split("fn open_auto_result(")[0]
        for block in (populate, auto):
            self.assertIn("mr_bal_bridge_product_scope_observation_valid()", block)
            self.assertIn("mr_bal_bridge_product_host_observation_valid()", block)
            self.assertIn("mr_bal_bridge_product_zram_devices_text()", block)
            self.assertIn("mr_bal_bridge_product_causal_attribution_possible()", block)

    def test_main_telemetry_writes_deprecated_net_fields_as_minus_one(self):
        write = self.main.split("fn smart_write_telemetry(")[1].split("fn smart_fit(")[0]
        self.assertIn("r.anon_net_estimate_bytes = -1", write)
        self.assertIn("r.total_net_estimate_bytes = -1", write)
        self.assertIn("r.execution_outcome_name = s.smart_execution_outcome", write)
        self.assertIn("r.execution_outcome_code = s.smart_execution_outcome_code", write)
        self.assertIn("r.scope_observation_valid = s.smart_scope_observation_valid", write)
        self.assertIn("r.host_observation_valid = s.smart_host_observation_valid", write)
        self.assertIn("r.causal_attribution_possible = s.smart_causal_attribution_possible", write)
        self.assertIn("r.zram_device_count = s.smart_zram_device_count", write)
        self.assertIn("r.zram_devices_json = s.smart_zram_devices_json", write)
        self.assertNotIn("r.outcome_name", write)

    def test_result_status_and_details_use_execution_outcome_text(self):
        status = self.main.split("fn result_status_phrase(")[1].split("fn result_stop_box_text(")[0]
        self.assertIn("execution_outcome_text", status)
        details = self.main.split("fn draw_result_details(")[1].split("fn smart_draw_result_panel(")[0]
        self.assertIn("execution_outcome_text", details)
        self.assertIn("Execution facts", details)

    def test_main_result_stop_box_covers_r20_refault_stops(self):
        block = self.main.split("fn result_stop_box_text(")[1].split(
            "fn result_headline_label(")[0]
        for name in R20_EXECUTOR_STOP_NAMES:
            self.assertIn(f'if n == "{name}"', block)
        for phrase in (
            "Recent anonymous page refaults exceeded the safety threshold; further reclaim was stopped.",
            "最近匿名页回读超过安全阈值，已停止进一步回收。",
            "The recent anonymous refault counter was unreadable or reset; further reclaim was stopped.",
            "最近匿名页回读计数不可读或发生重置，已停止进一步回收。",
        ):
            self.assertIn(phrase, block)

    def test_no_net_gain_wording_in_result_ui(self):
        for banned in ("net estimate", "净收益", "净释放", "partial_gain", "net_observed",
                       "Steady gain", "稳态净增", "Transient peak", "瞬时峰值"):
            self.assertNotIn(banned, self.main)
        writer = self.smart.split("pub fn telemetry_json(")[1].split("fn json_num(")[0]
        self.assertNotIn("partial_gain", writer)
        self.assertNotIn('\\"outcome_name\\":', writer)
        self.assertIn('\\"deprecated_fields\\"', writer)

    def test_declined_result_is_execution_refused_not_net_gain(self):
        decline = self.main.split("fn smart_decline(")[1].split("fn smart_execute_start(")[0]
        self.assertIn('s.smart_execution_outcome = "refused"', decline)
        self.assertIn("s.smart_execution_outcome_code = 1", decline)
        self.assertIn("s.smart_scope_observation_valid = 0", decline)
        self.assertIn("s.smart_host_observation_valid = 0", decline)
        self.assertNotIn("net", decline.lower().replace("never", ""))


class TestProductionResponsiveness(unittest.TestCase):
    """R8: the GUI stays responsive; cancel reaches the helper."""

    def test_smart_flow_runs_on_the_tick_not_a_tight_loop(self):
        source = MAIN_ZM.read_text()
        self.assertIn("elif s.smart_phase == smart_clean_ui.PHASE_EXECUTING: smart_execute_step(s)", source)
        self.assertNotIn("time.sleep", source)

    def test_wsbr_poll_and_cancel_stay_on_the_existing_paths(self):
        # The advanced recycle's poll loop is the existing GLib-timeout tick
        # (app.every), and cancel goes straight to mr_wsbr_cancel.
        source = MAIN_ZM.read_text()
        self.assertIn("app.every(1000, tick)", source)
        self.assertIn("mr_wsbr_poll()", source)
        cancel_block = source.split("fn xproc_request_cancel(")[1].split("fn clean_progress_status(")[0]
        self.assertIn("mr_wsbr_cancel()", cancel_block)


if __name__ == "__main__":
    unittest.main()
