# SPDX-License-Identifier: GPL-3.0-or-later
"""UI parity guards for the real X11 Shift+Tab reverse-navigation path.

The GTK/libui key bridge rewrites both Tab and ISO_Left_Tab to the same AT
scancode, so libui reports "Tab" for both. The app therefore relies on a
synchronous native pending flag to distinguish reverse Tab. These tests pin
that contract, the app-side focus helpers, the P2E real-X11 injections and the
honest status documentation for the still-open parity items.
"""

import pathlib
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN_ZM = ROOT / "src" / "main.zm"
SETTINGS_ZM = ROOT / "src" / "settings_ui.zm"
NATIVE = ROOT / "native" / "gui_window.c"
P2E = ROOT / "scripts" / "ci" / "p2e-return-key-focus-xvfb.sh"
STATUS_DOC = ROOT / "docs" / "UI-PARITY-STATUS.md"


class NativeShiftTabBridgeTests(unittest.TestCase):
    def setUp(self):
        self.source = NATIVE.read_text()

    def test_bridge_tracks_iso_left_tab_and_shifted_tab(self):
        self.assertIn("#define MR_GDK_SHIFT_MASK (1u << 0)", self.source)
        self.assertIn("static int canvas_shift_tab_pending;", self.source)
        self.assertIn("key->keyval == MR_GDK_KEY_ISO_Left_Tab", self.source)
        self.assertIn("key->keyval == MR_GDK_KEY_Tab", self.source)
        self.assertIn("key->state & MR_GDK_SHIFT_MASK", self.source)

    def test_pending_flag_is_set_before_delivery_and_cleared_after(self):
        snooper = self.source.split("static int canvas_key_snooper(", 1)[1]
        delivery = snooper.split("gtk_widget_event(area, (void *)fixed);", 1)[0]
        after = snooper.split("gtk_widget_event(area, (void *)fixed);", 1)[1]
        self.assertIn("canvas_shift_tab_pending =", delivery)
        self.assertIn("canvas_shift_tab_pending = 0;", after.split("gdk_event_free", 1)[0])

    def test_take_shift_tab_reads_and_clears_pending(self):
        self.assertIn("int64_t mr_gui_take_shift_tab(void)", self.source)
        fn = self.source.split("int64_t mr_gui_take_shift_tab(void)", 1)[1]
        body = fn.split("\n}\n", 1)[0]
        self.assertIn("canvas_shift_tab_pending", body)
        self.assertIn("canvas_shift_tab_pending = 0;", body)

    def test_libui_scancode_rewrite_is_unchanged_for_both_keys(self):
        self.assertIn(
            "    case MR_GDK_KEY_Tab:\n"
            "    case MR_GDK_KEY_ISO_Left_Tab:\n"
            "        return 0x0F;",
            self.source,
        )


class MainReverseTabTests(unittest.TestCase):
    def setUp(self):
        self.source = MAIN_ZM.read_text()

    def test_native_query_is_declared_and_used(self):
        self.assertIn("extern fn mr_gui_take_shift_tab() -> i64", self.source)
        helper = self.source.split("fn reverse_tab_event(", 1)[1].split("\nfn ", 1)[0]
        self.assertIn("mr_gui_take_shift_tab() != 0", helper)
        settings = self.source.split("fn settings_key(", 1)[1].split("\nfn ", 1)[0]
        self.assertIn("mr_gui_take_shift_tab() != 0", settings)
        self.assertIn('name = "Shift+Tab"', settings)

    def test_normalized_key_maps_iso_left_tab(self):
        normalized = self.source.split("fn normalized_key_name(", 1)[1].split("\nfn ", 1)[0]
        self.assertIn('if name == "ISO_Left_Tab": return "Shift+Tab"', normalized)

    def test_prev_focus_and_reverse_cycle_helpers(self):
        self.assertIn("fn prev_focus_index(focus: f64) -> f64:", self.source)
        self.assertIn("if prev < 0.0: return 4.0", self.source)
        self.assertIn("fn is_shift_tab(name: &string) -> bool:", self.source)
        self.assertIn("fn step_xproc_focus(view: i64, focus: i64, direction: i64) -> i64:", self.source)
        self.assertIn("fn move_xproc_focus(s: &mut MainWindow, direction: i64):", self.source)

    def test_main_key_uses_reverse_focus_and_xproc_direction(self):
        key_fn = self.source.split("fn key(s: &mut MainWindow, event: &ui.Key):", 1)[1]
        key_fn = key_fn.split("fn settings_key(", 1)[0]
        self.assertIn("let shift_tab = reverse_tab_event(&name)", key_fn)
        self.assertIn("s.focus = if shift_tab: prev_focus_index(s.focus) else: next_focus_index(s.focus)", key_fn)
        self.assertIn("move_xproc_focus(s, if shift_tab: -1 else: 1)", key_fn)
        self.assertIn("elif name == \"Tab\" or shift_tab:", key_fn)
        self.assertIn("elif name == \"Tab\" or name == \"\\t\" or shift_tab:", key_fn)
        self.assertNotIn("move_xproc_focus(s)", key_fn)

    def test_zam_unit_tests_cover_reverse_helpers(self):
        tests = self.source.split("fn test_reverse_tab_and_xproc_focus_cycle():", 1)[1].split("\nfn ", 1)[0]
        self.assertIn("prev_focus_index(0.0) == 4.0", tests)
        self.assertIn("prev_focus_index(4.0) == 3.0", tests)
        self.assertIn("is_shift_tab(\"ISO_Left_Tab\")", tests)
        self.assertIn("step_xproc_focus(1, 0, -1) == 3", tests)
        self.assertIn("step_xproc_focus(2, 7, 1) == 0", tests)


class SettingsReverseTabTests(unittest.TestCase):
    def test_settings_key_normalizes_native_shift_tab_before_ui(self):
        main = MAIN_ZM.read_text()
        settings_key = main.split("fn settings_key(", 1)[1].split("\nfn ", 1)[0]
        self.assertIn("normalized_key_name(event.name())", settings_key)
        self.assertIn("if name == \"Tab\" and mr_gui_take_shift_tab() != 0: name = \"Shift+Tab\"", settings_key)
        self.assertIn("settings_ui.key(&mut s.settings, name, s.zh)", settings_key)

    def test_settings_ui_accepts_both_reverse_tab_names(self):
        ui = SETTINGS_ZM.read_text()
        top = ui.split("pub fn key(s: &mut State, name: string, zh: bool) -> i64:", 1)[1]
        self.assertIn('elif name == "Shift+Tab" or name == "ISO_Left_Tab":', top)


class P2EAndDocsTests(unittest.TestCase):
    def test_p2e_injects_real_x11_reverse_tab_on_both_windows(self):
        script = P2E.read_text()
        self.assertIn("xdotool key --clearmodifiers ISO_Left_Tab", script)
        self.assertIn("xdotool key --clearmodifiers shift+Tab", script)
        self.assertIn("wait_new_marker 'CI_FOCUS value=4.0'", script)
        self.assertIn("wait_new_marker 'CI_SETTINGS_KEY name=Shift+Tab page_idd=101 focus=100'", script)
        self.assertIn("wait_new_marker 'CI_SETTINGS_KEY name=Tab page_idd=101 focus=105'", script)
        self.assertIn("no clean activation", script)

    def test_p2e_script_syntax(self):
        result = subprocess.run(["bash", "-n", str(P2E)], capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_status_doc_keeps_remaining_items_honest(self):
        doc = STATUS_DOC.read_text()
        self.assertIn("Shift+Tab reverse navigation", doc)
        for item in (
            "Global hotkey",
            "Autostart (Load on system startup)",
            "Start minimized",
            "Minimize to tray",
            "Update check",
            "Full-page pixel parity vs 3.5.2",
        ):
            self.assertIn(item, doc)
        self.assertIn("NOT PASS", doc)
        self.assertIn("v0.4.0-beta.2", doc)
        self.assertIn("Implemented in this change: Main menu, Help and tray actions", doc)
        self.assertIn("Implemented previously: Global hotkey", doc)
        self.assertIn("Implemented previously: user-level XDG autostart", doc)
        self.assertIn("Implemented previously: Start minimized", doc)
        self.assertIn("Start minimized | Implemented", doc)
        self.assertIn("Implemented previously: Minimize/close to tray", doc)
        self.assertIn("Minimize to tray / tray close behavior | Implemented", doc)

    def test_changelog_and_product_status_record_shift_tab(self):
        self.assertIn("Shift+Tab reverse navigation", (ROOT / "CHANGELOG.md").read_text())
        self.assertIn("Shift+Tab 反向导航", (ROOT / "docs" / "PRODUCT-STATUS.md").read_text())


if __name__ == "__main__":
    unittest.main()
