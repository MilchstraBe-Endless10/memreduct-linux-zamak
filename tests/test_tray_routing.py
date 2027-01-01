# SPDX-License-Identifier: GPL-3.0-or-later
"""Minimize/close to tray (Issue #3): live-host gated window routing.

The main window hides to the tray on close or minimize only when the tray
bridge started and a StatusNotifier host is confirmed at action time. Without
a host, close exits and minimize stays in the taskbar. Tray Quit and File > Exit
remain unconditional exits, and busy cleanup/helper guards still run first.
"""

import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
GUI_WINDOW = ROOT / "native" / "gui_window.c"
MAIN_ZM = ROOT / "src" / "main.zm"
TRAY_BRIDGE = ROOT / "native" / "tray_bridge.c"
STATUS_DOC = ROOT / "docs" / "UI-PARITY-STATUS.md"
CHANGELOG = ROOT / "CHANGELOG.md"
PRODUCT_STATUS = ROOT / "docs" / "PRODUCT-STATUS.md"


class TrayRoutingNativeTests(unittest.TestCase):
    def test_gui_window_declares_state_handler_hide_and_restore(self):
        gui = GUI_WINDOW.read_text()
        self.assertIn("typedef struct {\n    int type;\n    GdkWindow *window;\n    signed char send_event;\n    unsigned int changed_mask;\n    unsigned int new_window_state;\n} MrGdkEventWindowState;", gui)
        self.assertIn("#define MR_GDK_WINDOW_STATE_ICONIFIED (1u << 1)", gui)
        self.assertIn("int64_t mr_gui_set_tray_routing(int64_t enabled)", gui)
        self.assertIn("int64_t mr_gui_take_main_minimize_request(void)", gui)
        self.assertIn("int64_t mr_gui_hide_main_window(void)", gui)
        self.assertIn('"window-state-event"', gui)
        hide = gui.split("int64_t mr_gui_hide_main_window(void)", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("main_minimize_requested = 0;", hide)
        self.assertIn("gtk_widget_hide((GtkWidget *)main_window);", hide)
        show = gui.split("int64_t mr_gui_show_main_window(void)", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("main_minimize_requested = 0;", show)
        self.assertIn("gtk_widget_show((GtkWidget *)main_window);", show)
        self.assertIn("gtk_window_present(main_window);", show)

    def test_state_handler_records_only_iconified_events(self):
        gui = GUI_WINDOW.read_text()
        handler = gui.split("static int on_main_window_state(", 1)[1].split("\nstatic int install_main_state_handler", 1)[0]
        self.assertIn("if (!tray_routing_enabled || event == NULL)", handler)
        self.assertIn("(state->new_window_state & MR_GDK_WINDOW_STATE_ICONIFIED) != 0", handler)
        self.assertIn("main_minimize_requested = 1;", handler)
        self.assertIn("main_minimize_requested = 0;", handler)
        self.assertIn("return 0;", handler)
        routing = gui.split("int64_t mr_gui_set_tray_routing(int64_t enabled)", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("(void)install_main_state_handler();", routing)
        self.assertIn("tray_routing_enabled && main_state_handler_connected ? 1 : 0", routing)

    def test_tray_bridge_host_probe_is_shared_and_read_only(self):
        tray = TRAY_BRIDGE.read_text()
        self.assertIn("int64_t mr_tray_host_available(void)", tray)
        self.assertIn("IsStatusNotifierHostRegistered", tray)
        self.assertIn('getenv("DBUS_SESSION_BUS_ADDRESS")', tray)
        self.assertIn("org.kde.StatusNotifierWatcher", tray)


class TrayRoutingMainTests(unittest.TestCase):
    def test_main_declares_externs_and_live_host_guarded_helper(self):
        main = MAIN_ZM.read_text()
        self.assertIn("extern fn mr_gui_hide_main_window() -> i64", main)
        self.assertIn("extern fn mr_gui_set_tray_routing(enabled: i64) -> i64", main)
        self.assertIn("extern fn mr_gui_take_main_minimize_request() -> i64", main)
        self.assertIn("tray_routing: bool", main)
        helper = main.split("fn hide_main_to_tray(s: &mut MainWindow, source: string) -> bool:", 1)[1].split("\nfn close_window_with_tray", 1)[0]
        self.assertIn("if not s.tray_routing:", helper)
        self.assertIn("if mr_tray_host_available() != 1:", helper)
        self.assertIn('CI_TRAY_ROUTE action=hide_to_tray source={source} hidden=false tray_host=false', helper)
        self.assertIn("if s.settings_open: set_settings_open(s, false)", helper)
        self.assertIn("let hidden = mr_gui_hide_main_window() != 0", helper)
        self.assertIn('CI_TRAY_ROUTE action=hide_to_tray source={source} hidden={hidden} tray_host=true', helper)
        self.assertIn("return hidden", helper)

    def test_close_and_minimize_routing_preserve_busy_guards_and_quit(self):
        main = MAIN_ZM.read_text()
        close = main.split("fn close_window_with_tray(s: &mut MainWindow, allow_tray: bool):", 1)[1].split("\nfn close_window(", 1)[0]
        self.assertLess(close.index("if xproc_operation_busy(s):"), close.index('hide_main_to_tray(s, "close")'))
        self.assertLess(close.index("if clean_operation_busy(s.clean_state):"), close.index('hide_main_to_tray(s, "close")'))
        self.assertIn('if allow_tray and s.tray_routing and hide_main_to_tray(s, "close"):', close)
        self.assertIn("fn close_window(s: &mut MainWindow):\n    close_window_with_tray(s, true)", main)
        self.assertIn("fn tray_quit_window(s: &mut MainWindow):\n    close_window_with_tray(s, false)", main)
        tick = main.split("fn tick(s: &mut MainWindow):", 1)[1].split("fn settings_scroll_tick", 1)[0]
        self.assertIn("if mr_gui_take_main_minimize_request() != 0:", tick)
        self.assertIn("if clean_operation_busy(s.clean_state) or xproc_operation_busy(s):", tick)
        self.assertIn('hide_main_to_tray(s, "minimize")', tick)
        self.assertIn("elif tray_action == 2:\n        if s.test_mode: mr_runtime_emit(\"CI_TRAY_ACTION action=quit requested=true\")\n        tray_quit_window(s)", tick)

    def test_startup_enables_routing_only_when_tray_started(self):
        main = MAIN_ZM.read_text()
        self.assertIn("let tray_routing = mr_gui_set_tray_routing(if tray_started == 1: 1 else: 0)", main)
        self.assertIn("state.tray_routing = tray_routing == 1", main)
        self.assertIn("CI_TRAY_ROUTING enabled={state.tray_routing} tray_started={tray_started == 1} scheduled={tray_routing == 1}", main)
        self.assertLess(main.index("let tray_routing = mr_gui_set_tray_routing"), main.index("app.run(window, state)"))


class TrayRoutingDocsTests(unittest.TestCase):
    def test_status_doc_marks_minimize_to_tray_implemented_and_keeps_remaining(self):
        doc = STATUS_DOC.read_text()
        self.assertIn("Implemented in this change: Minimize/close to tray", doc)
        self.assertIn("| Minimize to tray / tray close behavior | Implemented in this change |", doc)
        self.assertIn("| Start minimized | Implemented |", doc)
        for item in ("Global hotkey", "Tray icon/menu real-host verification", "Update check", "Full-page pixel parity vs 3.5.2"):
            self.assertIn(item, doc)
        self.assertIn("NOT PASS", doc)
        self.assertIn("v0.4.0-beta.2", doc)
        self.assertIn("mr_tray_host_available()", doc)
        self.assertIn("mr_gui_set_tray_routing", doc)

    def test_changelog_and_product_status_record_tray_routing(self):
        self.assertIn("minimize/close to tray", CHANGELOG.read_text())
        self.assertIn("最小化/关闭到托盘", PRODUCT_STATUS.read_text())


if __name__ == "__main__":
    unittest.main()
