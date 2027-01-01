# SPDX-License-Identifier: GPL-3.0-or-later
"""Global clean hotkey (Issue #3, resources 131/132).

The preference is a sparse schema 2 boolean (default 0 keeps the canonical
36-byte file). The native bridge uses the XDG Desktop Portal GlobalShortcuts
interface; these tests drive it against a private-bus fake portal and pin the
settings/main wiring. The portal owns the key binding: the application only
reports a shortcut as active after BindShortcuts confirms it.
"""

import ctypes
import ctypes.util
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
NATIVE = ROOT / "native"
TESTS = ROOT / "tests"
PREFERENCES_SOURCE = NATIVE / "preferences_store.c"
PREFERENCES_HEADER = NATIVE / "preferences_store.h"
HOTKEY_SOURCE = NATIVE / "hotkey_bridge.c"
HOTKEY_HEADER = NATIVE / "hotkey_bridge.h"
FAKE_PORTAL = TESTS / "fake_global_shortcuts_portal.py"
MAIN_ZM = ROOT / "src" / "main.zm"
SETTINGS_ZM = ROOT / "src" / "settings_ui.zm"
RESOURCES_ZM = ROOT / "src" / "settings_resources.zm"
STATUS_DOC = ROOT / "docs" / "UI-PARITY-STATUS.md"
PRODUCT_STATUS = ROOT / "docs" / "PRODUCT-STATUS.md"
CHANGELOG = ROOT / "CHANGELOG.md"
INTERACTION_MATRIX = ROOT / "docs" / "UI_INTERACTION_MATRIX.md"
LINUX_COMPAT = ROOT / "docs" / "UI_LINUX_COMPATIBILITY.md"

DEFAULTS = b'schema=1\nlanguage=zh-CN\ntheme=light\n'
COMMITTED_DURABLE = 0
CORRUPT = 2
INVALID_ARGUMENT = 6

EVENT_ACTIVATED = 1
EVENT_BOUND = 2
EVENT_FAILED = 3
STATUS_UNAVAILABLE = 1
STATUS_PORTAL_ERROR = 2
STATUS_CANCELLED = 3
STATUS_UNBOUND = 4
STATUS_ACTIVE = 5


def compile_store(output, test_root):
    subprocess.run([
        "cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic",
        "-shared", "-fPIC", "-DMR_PREFERENCES_TESTING",
        f'-DMR_PREFERENCES_TEST_ROOT="{test_root}"',
        str(PREFERENCES_SOURCE), "-o", str(output),
    ], check=True, capture_output=True, text=True)


def compile_bridge(output):
    libs = subprocess.run(
        ["pkg-config", "--libs", "gio-2.0"],
        check=True, capture_output=True, text=True,
    ).stdout.split()
    subprocess.run([
        "cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic",
        "-shared", "-fPIC", "-DMR_HOTKEY_TESTING", str(HOTKEY_SOURCE),
        *libs, "-o", str(output),
    ], check=True, capture_output=True, text=True)


def bind_store(library):
    for name in (
        "mr_preferences_load", "mr_preferences_hotkey_clean_enable",
        "mr_preferences_set_hotkey_clean_enable", "mr_preferences_values_known",
        "mr_preferences_reset",
    ):
        fn = getattr(library, name)
        fn.restype = ctypes.c_int64
    library.mr_preferences_set_hotkey_clean_enable.argtypes = [ctypes.c_int64]
    return library


class GlobalHotkeyPreferenceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work = pathlib.Path(self.temp.name)
        self.root = self.work / "config"
        self.root.mkdir(mode=0o700)
        self.root.chmod(0o700)
        lib_path = self.work / "libpreferences.so"
        compile_store(lib_path, self.root)
        self.lib = bind_store(ctypes.CDLL(str(lib_path)))
        self.app = self.root / "memreduct-zamak"
        self.config = self.app / "preferences.conf"

    def test_default_is_sparse_36_bytes_and_off(self):
        self.assertIn(self.lib.mr_preferences_load(), (0, 1))
        self.assertEqual(self.lib.mr_preferences_hotkey_clean_enable(), 0)
        self.assertFalse(self.config.exists())
        self.assertEqual(self.lib.mr_preferences_reset(), COMMITTED_DURABLE)
        self.assertEqual(self.config.read_bytes(), DEFAULTS)
        self.assertEqual(len(self.config.read_bytes()), 36)

    def test_set_persists_sparse_field_and_reset_returns_to_36_bytes(self):
        self.assertIn(self.lib.mr_preferences_load(), (0, 1))
        self.assertEqual(
            self.lib.mr_preferences_set_hotkey_clean_enable(1),
            COMMITTED_DURABLE)
        self.assertEqual(self.lib.mr_preferences_hotkey_clean_enable(), 1)
        self.assertEqual(
            self.config.read_bytes(),
            b'schema=2\nlanguage=zh-CN\ntheme=light\nhotkey_clean_enable=1\n')
        self.assertEqual(self.lib.mr_preferences_load(), 1)
        self.assertEqual(self.lib.mr_preferences_hotkey_clean_enable(), 1)
        self.assertEqual(
            self.lib.mr_preferences_set_hotkey_clean_enable(0),
            COMMITTED_DURABLE)
        self.assertEqual(self.lib.mr_preferences_hotkey_clean_enable(), 0)
        self.assertEqual(self.config.read_bytes(), DEFAULTS)

    def test_invalid_arguments_are_rejected_without_writing(self):
        self.assertIn(self.lib.mr_preferences_load(), (0, 1))
        for bad in (2, -1, 99):
            self.assertEqual(
                self.lib.mr_preferences_set_hotkey_clean_enable(bad),
                INVALID_ARGUMENT, bad)
        self.assertFalse(self.config.exists())
        self.assertEqual(
            self.lib.mr_preferences_set_hotkey_clean_enable(1),
            COMMITTED_DURABLE)
        before = self.config.read_bytes()
        self.assertEqual(
            self.lib.mr_preferences_set_hotkey_clean_enable(2),
            INVALID_ARGUMENT)
        self.assertEqual(self.config.read_bytes(), before)

    def test_invalid_serialized_values_are_corrupt_and_duplicate_is_refused(self):
        self.app.mkdir(mode=0o700, exist_ok=True)
        self.app.chmod(0o700)
        for contents in (
            b'schema=2\nlanguage=en\ntheme=light\nhotkey_clean_enable=2\n',
            b'schema=2\nlanguage=en\ntheme=light\nhotkey_clean_enable=1\nhotkey_clean_enable=0\n',
        ):
            with self.subTest(contents=contents):
                self.config.write_bytes(contents)
                self.config.chmod(0o600)
                self.assertEqual(self.lib.mr_preferences_load(), CORRUPT)


class GlobalHotkeyBridgeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="memreduct-hotkey-")
        cls.bridge_lib = os.path.join(cls.tmp, "libhotkey_test.so")
        compile_bridge(cls.bridge_lib)
        i64 = ctypes.c_int64
        cls.lib = ctypes.CDLL(cls.bridge_lib)
        for name in ("mr_hotkey_probe", "mr_hotkey_set_enabled", "mr_hotkey_poll",
                     "mr_hotkey_active", "mr_hotkey_status"):
            fn = getattr(cls.lib, name)
            fn.argtypes = []
            fn.restype = i64
        cls.lib.mr_hotkey_set_enabled.argtypes = [i64, i64]
        cls.lib.mr_hotkey_set_enabled.restype = i64
        cls.lib.mr_hotkey_trigger.restype = ctypes.c_char_p
        cls.lib.mr_hotkey_test_reset.argtypes = []
        cls.lib.mr_hotkey_test_reset.restype = None

        glib_name = ctypes.util.find_library("glib-2.0")
        if glib_name is None:
            raise unittest.SkipTest("glib-2.0 unavailable")
        cls.glib = ctypes.CDLL(glib_name)
        cls.glib.g_main_context_iteration.argtypes = [ctypes.c_void_p, ctypes.c_int]
        cls.glib.g_main_context_iteration.restype = ctypes.c_int

        probe = subprocess.run(
            [sys.executable, "-c", "import dbus, gi"],
            capture_output=True, text=True)
        cls.portal_tools = (shutil.which("dbus-daemon") is not None and
                            probe.returncode == 0)

    @classmethod
    def tearDownClass(cls):
        cls.lib = None
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.lib.mr_hotkey_test_reset()
        self.previous_bus = os.environ.pop("DBUS_SESSION_BUS_ADDRESS", None)
        self.daemon_pid = None
        self.portal = None
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        self.lib.mr_hotkey_test_reset()
        if self.portal is not None:
            self.portal.terminate()
            try:
                self.portal.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.portal.kill()
                self.portal.wait(timeout=3)
            self.portal.stdout.close()
            self.portal.stderr.close()
        if self.daemon_pid is not None:
            try:
                os.kill(int(self.daemon_pid), 15)
            except ProcessLookupError:
                pass
        if self.previous_bus is None:
            os.environ.pop("DBUS_SESSION_BUS_ADDRESS", None)
        else:
            os.environ["DBUS_SESSION_BUS_ADDRESS"] = self.previous_bus

    def _start_portal(self, mode="success"):
        if not self.portal_tools:
            self.skipTest("dbus-daemon or python dbus/gi unavailable")
        started = subprocess.run(
            ["dbus-daemon", "--session", "--fork", "--nopidfile",
             "--print-address=1", "--print-pid=1"],
            check=True, capture_output=True, text=True)
        address, daemon_pid = started.stdout.splitlines()[:2]
        self.daemon_pid = daemon_pid
        env = dict(os.environ, DBUS_SESSION_BUS_ADDRESS=address,
                   FAKE_PORTAL_MODE=mode)
        self.portal = subprocess.Popen(
            [sys.executable, str(FAKE_PORTAL)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        ready = self.portal.stdout.readline().strip()
        if ready != "READY":
            self.fail("fake portal did not start: " + self.portal.stderr.read())
        os.environ["DBUS_SESSION_BUS_ADDRESS"] = address
        return address

    def _pump_until_event(self, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            while self.glib.g_main_context_iteration(None, 0):
                pass
            event = self.lib.mr_hotkey_poll()
            if event:
                return event
            time.sleep(0.01)
        return 0

    def _trigger(self, address, shortcut_id="clean-memory"):
        import dbus
        connection = dbus.bus.BusConnection(address)
        control = connection.get_object(
            "org.freedesktop.portal.Desktop", "/org/memreduct/TestPortal")
        control.Trigger(shortcut_id, dbus_interface="org.memreduct.TestPortal")

    def test_probe_and_enable_require_portal(self):
        self.assertEqual(self.lib.mr_hotkey_trigger(), b"Ctrl+F1")
        self.assertEqual(self.lib.mr_hotkey_probe(), 0)
        self.assertEqual(self.lib.mr_hotkey_set_enabled(1, 0), 0)
        self.assertEqual(self.lib.mr_hotkey_active(), 0)
        self.assertEqual(self.lib.mr_hotkey_status(), STATUS_UNAVAILABLE)

    def test_invalid_enabled_argument_is_rejected(self):
        self.assertEqual(self.lib.mr_hotkey_set_enabled(-1, 0), -1)
        self.assertEqual(self.lib.mr_hotkey_set_enabled(2, 0), -1)
        self.assertEqual(self.lib.mr_hotkey_active(), 0)

    def test_successful_bind_and_activation(self):
        address = self._start_portal("success")
        self.assertEqual(self.lib.mr_hotkey_probe(), 1)
        self.assertEqual(self.lib.mr_hotkey_set_enabled(1, 0), 1)
        self.assertEqual(self._pump_until_event(), EVENT_BOUND)
        self.assertEqual(self.lib.mr_hotkey_active(), 1)
        self.assertEqual(self.lib.mr_hotkey_status(), STATUS_ACTIVE)
        self.assertEqual(self.lib.mr_hotkey_trigger(), b"Ctrl+F1")
        self._trigger(address, "other-shortcut")
        self.assertEqual(self._pump_until_event(1.0), 0)
        self._trigger(address, "clean-memory")
        self.assertEqual(self._pump_until_event(), EVENT_ACTIVATED)
        self.assertEqual(self.lib.mr_hotkey_set_enabled(0, 0), 1)
        self.assertEqual(self.lib.mr_hotkey_active(), 0)

    def test_cancelled_portal_dialog_fails_honestly(self):
        self._start_portal("cancel")
        self.assertEqual(self.lib.mr_hotkey_set_enabled(1, 0), 1)
        self.assertEqual(self._pump_until_event(), EVENT_FAILED)
        self.assertEqual(self.lib.mr_hotkey_active(), 0)
        self.assertEqual(self.lib.mr_hotkey_status(), STATUS_CANCELLED)

    def test_unbound_shortcut_fails_honestly(self):
        self._start_portal("unbound")
        self.assertEqual(self.lib.mr_hotkey_set_enabled(1, 0), 1)
        self.assertEqual(self._pump_until_event(), EVENT_FAILED)
        self.assertEqual(self.lib.mr_hotkey_active(), 0)
        self.assertEqual(self.lib.mr_hotkey_status(), STATUS_UNBOUND)

    def test_portal_error_fails_honestly(self):
        self._start_portal("error")
        self.assertEqual(self.lib.mr_hotkey_set_enabled(1, 0), 1)
        self.assertEqual(self._pump_until_event(), EVENT_FAILED)
        self.assertEqual(self.lib.mr_hotkey_active(), 0)
        self.assertEqual(self.lib.mr_hotkey_status(), STATUS_PORTAL_ERROR)


class GlobalHotkeyWiringTest(unittest.TestCase):
    def test_header_declares_portal_bridge_contract(self):
        header = HOTKEY_HEADER.read_text()
        for declaration in (
            "int64_t mr_hotkey_probe(void);",
            "int64_t mr_hotkey_set_enabled(int64_t enabled, int64_t zh);",
            "int64_t mr_hotkey_poll(void);",
            "int64_t mr_hotkey_active(void);",
            "int64_t mr_hotkey_status(void);",
            "const char *mr_hotkey_trigger(void);",
        ):
            self.assertIn(declaration, header)
        self.assertIn("GlobalShortcuts", header)

    def test_resources_131_and_132_are_enabled_and_ui_returns_action_23(self):
        resources = RESOURCES_ZM.read_text()
        for rid in ("131", "132"):
            line = next(l for l in resources.splitlines()
                        if f"id == {rid}:" in l and "item(" in l)
            self.assertTrue(line.rstrip().endswith(", true)"), line)
        ui = SETTINGS_ZM.read_text()
        self.assertIn("pub fn action_toggle_hotkey() -> i64: 23", ui)
        self.assertIn("hotkey_available: bool", ui)
        self.assertIn("hotkey_enabled: bool", ui)
        self.assertIn("pub fn set_hotkey(", ui)
        self.assertIn("if id == 131: return s.hotkey_available and resource_enabled", ui)
        self.assertIn("if id == 131: return s.hotkey_enabled", ui)
        self.assertIn("elif target == 131.0:", ui)
        self.assertIn("return action_toggle_hotkey()", ui)
        self.assertIn("CI_SETTINGS_TOGGLE resource=131 hotkey_enabled=", ui)
        self.assertIn("elif target == 132.0:", ui)
        self.assertIn("CI_SETTINGS_HOTKEY_FIELD resource=132", ui)
        self.assertIn("elif s.focus == 131 and s.page == 1:", ui)
        self.assertIn("fn hotkey_field(", ui)
        self.assertIn("Global hotkey is unavailable", ui)

    def test_main_wires_portal_binding_activation_and_persistence(self):
        main = MAIN_ZM.read_text()
        for declaration in (
            "extern fn mr_hotkey_probe() -> i64",
            "extern fn mr_hotkey_set_enabled(enabled: i64, zh: i64) -> i64",
            "extern fn mr_hotkey_poll() -> i64",
            "extern fn mr_hotkey_trigger() -> string",
            "extern fn mr_preferences_hotkey_clean_enable() -> i64",
            "extern fn mr_preferences_set_hotkey_clean_enable(enabled: i64) -> i64",
        ):
            self.assertIn(declaration, main)
        self.assertIn("fn persist_hotkey_enabled(s: &mut MainWindow, on: bool):", main)
        self.assertIn("fn process_hotkey_event(s: &mut MainWindow, event: i64):", main)
        self.assertIn("let hotkey_event = mr_hotkey_poll()", main)
        self.assertIn("if hotkey_event != 0: process_hotkey_event(s, hotkey_event)", main)
        self.assertIn("let dispatched = clean_menu_row_1(s)", main)
        self.assertIn("CI_HOTKEY_ACTION action=clean_memory", main)
        self.assertIn("CI_HOTKEY_START available=", main)
        self.assertIn("elif action == 23: persist_hotkey_enabled(s, s.settings.hotkey_enabled)", main)
        self.assertIn("elif action == 23:\n        persist_hotkey_enabled(s, s.settings.hotkey_enabled)", main)
        self.assertIn("let hotkey_available = mr_hotkey_probe() == 1", main)
        self.assertIn("settings_ui.set_hotkey(&mut s.settings, s.hotkey_available, s.hotkey_enabled, s.hotkey_trigger)", main)
        self.assertIn("mr_hotkey_set_enabled(0, if s.zh: 1 else: 0)", main)
        self.assertIn("mr_preferences_set_hotkey_clean_enable(1)", main)
        self.assertIn("mr_preferences_set_hotkey_clean_enable(0)", main)

    def test_status_docs_mark_hotkey_implemented_and_keep_remaining(self):
        doc = STATUS_DOC.read_text()
        self.assertIn("Implemented in this change: Global hotkey", doc)
        self.assertIn("| Global hotkey (Windows default Ctrl+F1) | Implemented in this change |", doc)
        self.assertIn("Implemented previously: Minimize/close to tray", doc)
        self.assertIn("| Minimize to tray / tray close behavior | Implemented |", doc)
        for item in ("Tray icon/menu real-host verification", "Update check", "Full-page pixel parity vs 3.5.2"):
            self.assertIn(item, doc)
        self.assertIn("NOT PASS", doc)
        self.assertIn("v0.4.0-beta.2", doc)
        self.assertIn("GlobalShortcuts", doc)
        self.assertIn("portal", doc.lower())
        self.assertIn("全局热键", PRODUCT_STATUS.read_text())
        self.assertIn("GlobalShortcuts", PRODUCT_STATUS.read_text())
        self.assertIn("global hotkey", CHANGELOG.read_text().lower())
        self.assertIn("GlobalShortcuts", INTERACTION_MATRIX.read_text())
        self.assertIn("GlobalShortcuts", LINUX_COMPAT.read_text())


if __name__ == "__main__":
    unittest.main()
