# SPDX-License-Identifier: GPL-3.0-or-later
"""Start minimized (Issue #3, resource 118): sparse preference and wiring.

The preference is schema 2 sparse like the other extension fields: the
default 0 keeps the canonical 36-byte file unchanged. At startup the main
window is hidden only when the tray bridge is running and a StatusNotifier
host is registered; without a host the window stays visible so it cannot
become unreachable. The tray "Show window" action restores the hidden window.
"""

import ctypes
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SOURCE = ROOT / "native" / "preferences_store.c"
HEADER = ROOT / "native" / "preferences_store.h"
GUI_WINDOW = ROOT / "native" / "gui_window.c"
TRAY_BRIDGE = ROOT / "native" / "tray_bridge.c"
TRAY_HEADER = ROOT / "native" / "tray_bridge.h"
MAIN_ZM = ROOT / "src" / "main.zm"
SETTINGS_ZM = ROOT / "src" / "settings_ui.zm"
RESOURCES_ZM = ROOT / "src" / "settings_resources.zm"
P3A = ROOT / "scripts" / "ci" / "p3a-preferences-xvfb.sh"

DEFAULTS = b'schema=1\nlanguage=zh-CN\ntheme=light\n'
COMMITTED_DURABLE = 0
CORRUPT = 2
INVALID_ARGUMENT = 6


def compile_store(output, test_root):
    subprocess.run([
        "cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic",
        "-shared", "-fPIC", "-DMR_PREFERENCES_TESTING",
        f'-DMR_PREFERENCES_TEST_ROOT="{test_root}"',
        str(SOURCE), "-o", str(output),
    ], check=True, capture_output=True, text=True)


def bind(library):
    for name in (
        "mr_preferences_load", "mr_preferences_start_minimized",
        "mr_preferences_set_start_minimized", "mr_preferences_values_known",
        "mr_preferences_reset",
    ):
        fn = getattr(library, name)
        fn.restype = ctypes.c_int64
    library.mr_preferences_set_start_minimized.argtypes = [ctypes.c_int64]
    return library


class StartMinimizedPreferenceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work = pathlib.Path(self.temp.name)
        self.root = self.work / "config"
        self.root.mkdir(mode=0o700)
        self.root.chmod(0o700)
        lib_path = self.work / "libpreferences.so"
        compile_store(lib_path, self.root)
        self.lib = bind(ctypes.CDLL(str(lib_path)))
        self.app = self.root / "memreduct-zamak"
        self.config = self.app / "preferences.conf"

    def test_default_is_sparse_36_bytes_and_off(self):
        self.assertIn(self.lib.mr_preferences_load(), (0, 1))
        self.assertEqual(self.lib.mr_preferences_start_minimized(), 0)
        self.assertFalse(self.config.exists())
        self.assertEqual(self.lib.mr_preferences_reset(), COMMITTED_DURABLE)
        self.assertEqual(self.config.read_bytes(), DEFAULTS)
        self.assertEqual(len(self.config.read_bytes()), 36)

    def test_set_persists_sparse_field_and_reset_returns_to_36_bytes(self):
        self.assertIn(self.lib.mr_preferences_load(), (0, 1))
        self.assertEqual(self.lib.mr_preferences_set_start_minimized(1), COMMITTED_DURABLE)
        self.assertEqual(self.lib.mr_preferences_start_minimized(), 1)
        self.assertEqual(self.config.read_bytes(),
                         b'schema=2\nlanguage=zh-CN\ntheme=light\nstart_minimized=1\n')
        self.assertEqual(self.lib.mr_preferences_load(), 1)
        self.assertEqual(self.lib.mr_preferences_start_minimized(), 1)
        self.assertEqual(self.lib.mr_preferences_set_start_minimized(0), COMMITTED_DURABLE)
        self.assertEqual(self.lib.mr_preferences_start_minimized(), 0)
        self.assertEqual(self.config.read_bytes(), DEFAULTS)

    def test_invalid_arguments_are_rejected_without_writing(self):
        self.assertIn(self.lib.mr_preferences_load(), (0, 1))
        for bad in (2, -1, 99):
            self.assertEqual(self.lib.mr_preferences_set_start_minimized(bad),
                             INVALID_ARGUMENT, bad)
        self.assertFalse(self.config.exists())
        self.assertEqual(self.lib.mr_preferences_set_start_minimized(1), COMMITTED_DURABLE)
        before = self.config.read_bytes()
        self.assertEqual(self.lib.mr_preferences_set_start_minimized(2), INVALID_ARGUMENT)
        self.assertEqual(self.config.read_bytes(), before)

    def test_invalid_serialized_values_are_corrupt_and_duplicate_is_refused(self):
        self.app.mkdir(mode=0o700, exist_ok=True)
        self.app.chmod(0o700)
        for contents in (
            b'schema=2\nlanguage=en\ntheme=light\nstart_minimized=2\n',
            b'schema=2\nlanguage=en\ntheme=light\nstart_minimized=1\nstart_minimized=0\n',
        ):
            with self.subTest(contents=contents):
                self.config.write_bytes(contents)
                self.config.chmod(0o600)
                self.assertEqual(self.lib.mr_preferences_load(), CORRUPT)


class StartMinimizedWiringTest(unittest.TestCase):
    def test_header_declares_start_minimized_api(self):
        header = HEADER.read_text()
        self.assertIn("int64_t mr_preferences_start_minimized(void);", header)
        self.assertIn("int64_t mr_preferences_set_start_minimized(int64_t start_minimized);", header)
        self.assertIn("tray \"Show window\" action restores it", header)

    def test_resource_118_is_enabled_and_ui_returns_action_22(self):
        resources = RESOURCES_ZM.read_text()
        line = next(l for l in resources.splitlines() if 'id == 118:' in l and 'item(' in l)
        self.assertTrue(line.rstrip().endswith(", true)"))
        ui = SETTINGS_ZM.read_text()
        self.assertIn("pub fn action_toggle_start_minimized() -> i64: 22", ui)
        self.assertIn("start_minimized: bool", ui)
        self.assertIn("if id == 118: return s.start_minimized", ui)
        self.assertIn("elif target == 118.0:", ui)
        self.assertIn("return action_toggle_start_minimized()", ui)
        self.assertIn("CI_SETTINGS_TOGGLE resource=118 start_minimized={s.start_minimized} persistence=immediate", ui)
        self.assertIn("elif s.focus == 118 and s.page == 0:", ui)
        self.assertNotIn("starting minimized would hide the window to the tray", ui)

    def test_main_wires_preference_startup_schedule_and_actions(self):
        main = MAIN_ZM.read_text()
        self.assertIn("extern fn mr_preferences_start_minimized() -> i64", main)
        self.assertIn("extern fn mr_preferences_set_start_minimized(start_minimized: i64) -> i64", main)
        self.assertIn("extern fn mr_tray_host_available() -> i64", main)
        self.assertIn("extern fn mr_gui_set_start_minimized(on: i64, tray_available: i64) -> i64", main)
        self.assertIn("fn persist_start_minimized(s: &mut MainWindow, on: bool):", main)
        self.assertIn("mr_preferences_set_start_minimized(value)", main)
        self.assertIn("elif action == 22: persist_start_minimized(s, s.settings.start_minimized)", main)
        self.assertIn("elif action == 22:\n        persist_start_minimized(s, s.settings.start_minimized)", main)
        self.assertIn("let mut initial_start_minimized = false", main)
        self.assertIn("initial_start_minimized = mr_preferences_start_minimized() == 1", main)
        self.assertIn("mr_gui_set_start_minimized(", main)
        self.assertIn("CI_START_MINIMIZED requested={initial_start_minimized} tray_started={tray_started == 1} tray_host={start_minimized_tray_host == 1} scheduled={start_minimized_scheduled != 0}", main)

    def test_native_hide_is_gated_on_tray_host_and_show_restores(self):
        gui = GUI_WINDOW.read_text()
        self.assertIn("int64_t mr_gui_set_start_minimized(int64_t on, int64_t tray_available)", gui)
        self.assertIn("start_minimized_tray_available", gui)
        on_idle = gui.split("static int on_first_idle(void *data)", 1)[1].split("\nstatic int prepare_main_geometry", 1)[0]
        self.assertIn("if (start_minimized_requested && main_window_ref != NULL)", on_idle)
        self.assertIn("if (start_minimized_tray_available)", on_idle)
        self.assertIn("gtk_widget_hide((GtkWidget *)main_window_ref);", on_idle)
        show = gui.split("int64_t mr_gui_show_main_window(void)", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("gtk_widget_show((GtkWidget *)main_window);", show)
        self.assertIn("gtk_window_present(main_window);", show)
        tray = TRAY_BRIDGE.read_text()
        self.assertIn("int64_t mr_tray_host_available(void)", tray)
        self.assertIn("IsStatusNotifierHostRegistered", tray)
        self.assertIn('getenv("DBUS_SESSION_BUS_ADDRESS")', tray)
        self.assertIn("org.kde.StatusNotifierWatcher", tray)
        self.assertIn("int64_t mr_tray_host_available(void);", TRAY_HEADER.read_text())

    def test_p3a_lane_exercises_start_minimized_persistence_and_no_host_fallback(self):
        script = P3A.read_text()
        self.assertIn("exercise_start_minimized_persists_without_tray_host", script)
        self.assertIn("start_minimized=1", script)
        self.assertIn("assert_config en light start-minimized-off", script)
        self.assertIn("DBUS_SESSION_BUS_ADDRESS", script)
        self.assertNotIn("Clicking disabled resource 118", script)


if __name__ == "__main__":
    unittest.main()
