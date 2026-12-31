"""R18: default clean targets are real targets, not only labels.

The GUI shows "default 9.0 GiB" for smart and "default 8.0 GiB" for deep
when the user has not stored a target preference.  Those defaults must be
sent to the product engine as an active used-memory target; quick clean stays
file-only with no target.  Deep clean must also state its performance impact
before the second F10/menu press starts it.
"""
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
MAIN = ROOT / "src" / "main.zm"


class DefaultTargetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = MAIN.read_text(encoding="utf-8")

    def test_smart_and_deep_defaults_are_active_targets(self):
        kind = self.source.split("fn smart_target_kind_for(")[1].split("fn smart_apply_target(")[0]
        self.assertIn("if s.smart_mode == 3: return 0", kind)
        self.assertIn("\n    1\n", kind)
        self.assertNotIn("if s.smart_target_tenths > 0: return 1", kind)
        bytes_fn = self.source.split("fn smart_target_bytes_for(")[1].split("fn smart_target_kind_for(")[0]
        self.assertIn("if tenths <= 0:", bytes_fn)
        self.assertIn("if s.smart_mode == 2: 80 else: 90", bytes_fn)
        self.assertIn("tenths * 1073741824 // 10", bytes_fn)

    def test_default_target_labels_match_the_engine_defaults(self):
        text = self.source.split("fn smart_target_text(")[1].split("fn smart_target_adjust(")[0]
        self.assertIn("default 8.0 GiB", text)
        self.assertIn("default 9.0 GiB", text)
        self.assertIn("none (quick file-only)", text)


    def test_result_panel_opens_for_deep_runs_too(self):
        block = self.source.split("fn smart_open_result(")[1].split("fn smart_settle_step(")[0]
        self.assertIn("s.smart_view = 1", block)
        self.assertIn("s.smart_phase = smart_clean_ui.PHASE_RESULT", block)

    def test_executing_page_shows_cancel_without_fold_overlap(self):
        block = self.source.split("elif s.smart_phase == smart_clean_ui.PHASE_EXECUTING:")[1].split("elif s.smart_phase == smart_clean_ui.PHASE_RESULT:")[0]
        self.assertIn("smart_cancel_rect(&panel)", block)
        self.assertIn("return", block)
        hit = self.source.split("if s.smart_phase == smart_clean_ui.PHASE_EXECUTING:")[1].split("if smart_fold_rect", 1)[0]
        self.assertIn("return 965.0", hit)
        self.assertIn("return 960.0", hit)

    def test_cancel_keeps_the_cancelled_stop_reason(self):
        block = self.source.split("fn smart_execute_step(")[1].split("fn populate_smart_result(")[0]
        cancel = block.split("if s.smart_cancel_requested:")[1].split("return", 1)[0]
        self.assertIn("mr_bal_bridge_policy_cancel()", cancel)
        self.assertIn("smart_finish_run(s)", cancel)
        self.assertNotIn("smart_cancel_requested = false", cancel)

    def test_deep_ack_states_performance_impact(self):
        block = self.source.split("elif target == 104.0:")[1].split("elif target == 103.0:")[0]
        self.assertIn("may use swap/I/O, slow apps", block)
        self.assertIn("可能增加 Swap/I/O、变慢应用", block)


if __name__ == "__main__":
    unittest.main()
