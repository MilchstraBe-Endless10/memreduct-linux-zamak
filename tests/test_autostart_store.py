# SPDX-License-Identifier: GPL-3.0-or-later
"""User-level XDG autostart bridge and UI wiring tests (Issue #3, resource 117).

The bridge must only ever create/remove the exact user-owned file
  $XDG_CONFIG_HOME/autostart/memreduct-zamak.desktop
(or $HOME/.config/... when XDG_CONFIG_HOME is unset/relative), must never
follow symlinks, and must never require root. The UI tests pin the settings
action, startup state seeding and honest remaining-item status.
"""

import ctypes
import os
import pathlib
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
SOURCE = ROOT / "native" / "autostart_store.c"
HEADER = ROOT / "native" / "autostart_store.h"
MAIN_ZM = ROOT / "src" / "main.zm"
SETTINGS_ZM = ROOT / "src" / "settings_ui.zm"
RESOURCES_ZM = ROOT / "src" / "settings_resources.zm"

OK = 0
INVALID_ARGUMENT = 1
BLOCKED_PATH = 2
UNSAFE_OBJECT = 3
IO_ERROR = 4


def compile_bridge(output, test_root=None):
    command = [
        "cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic",
        "-shared", "-fPIC", str(SOURCE), "-o", str(output),
    ]
    if test_root is not None:
        command.insert(1, f'-DMR_AUTOSTART_TEST_ROOT="{test_root}"')
    subprocess.run(command, check=True, capture_output=True, text=True)


def bind_api(library):
    library.mr_autostart_enabled.restype = ctypes.c_int64
    library.mr_autostart_set_enabled.argtypes = [ctypes.c_int64]
    library.mr_autostart_set_enabled.restype = ctypes.c_int64
    return library


class AutostartStoreTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work = pathlib.Path(self.temp.name)
        self.root = self.work / "config"
        self.root.mkdir(mode=0o700)
        self.root.chmod(0o700)
        self.library_path = self.work / "libautostart-test.so"
        compile_bridge(self.library_path, self.root)
        self.lib = bind_api(ctypes.CDLL(str(self.library_path)))
        self.dir = self.root / "autostart"
        self.entry = self.dir / "memreduct-zamak.desktop"

    def test_disabled_by_default_and_enable_creates_owned_user_entry(self):
        self.assertEqual(self.lib.mr_autostart_enabled(), 0)
        self.assertFalse(self.entry.exists())
        self.assertEqual(self.lib.mr_autostart_set_enabled(1), OK)
        self.assertEqual(self.lib.mr_autostart_enabled(), 1)
        info = self.entry.lstat()
        self.assertTrue(stat.S_ISREG(info.st_mode), "entry must be a regular file")
        self.assertFalse(self.entry.is_symlink())
        self.assertEqual(info.st_uid, os.geteuid())
        self.assertEqual(info.st_mode & (stat.S_IWGRP | stat.S_IWOTH), 0)
        self.assertEqual(stat.S_IMODE(self.dir.lstat().st_mode), 0o700)
        text = self.entry.read_text()
        for required in (
            "[Desktop Entry]",
            "Type=Application",
            "Name=Mem Reduct",
            "Exec=\"",
            "X-GNOME-Autostart-enabled=true",
            "Terminal=false",
        ):
            self.assertIn(required, text)
        exec_line = next(line for line in text.splitlines() if line.startswith("Exec="))
        self.assertTrue(exec_line.startswith('Exec="') and exec_line.endswith('"'))
        self.assertIn("/", exec_line)

    def test_disable_removes_owned_entry_and_is_idempotent(self):
        self.assertEqual(self.lib.mr_autostart_set_enabled(1), OK)
        self.assertTrue(self.entry.is_file())
        self.assertEqual(self.lib.mr_autostart_set_enabled(0), OK)
        self.assertEqual(self.lib.mr_autostart_enabled(), 0)
        self.assertFalse(self.entry.exists())
        self.assertEqual(self.lib.mr_autostart_set_enabled(0), OK)
        self.assertFalse(self.entry.exists())

    def test_invalid_argument_is_rejected_without_side_effects(self):
        self.assertEqual(self.lib.mr_autostart_set_enabled(2), INVALID_ARGUMENT)
        self.assertEqual(self.lib.mr_autostart_set_enabled(-1), INVALID_ARGUMENT)
        self.assertFalse(self.entry.exists())
        self.assertEqual(self.lib.mr_autostart_enabled(), 0)

    def test_symlink_entry_is_refused_and_victim_is_untouched(self):
        self.dir.mkdir(mode=0o700)
        victim = self.work / "victim.conf"
        victim.write_text("keep me\n")
        victim.chmod(0o600)
        self.entry.symlink_to(victim)
        self.assertEqual(self.lib.mr_autostart_enabled(), -UNSAFE_OBJECT)
        self.assertEqual(self.lib.mr_autostart_set_enabled(1), UNSAFE_OBJECT)
        self.assertEqual(self.lib.mr_autostart_set_enabled(0), UNSAFE_OBJECT)
        self.assertEqual(victim.read_text(), "keep me\n")
        self.assertTrue(self.entry.is_symlink())

    def test_symlink_autostart_dir_is_refused(self):
        outside = self.work / "outside"
        outside.mkdir(mode=0o700)
        self.dir.symlink_to(outside)
        self.assertEqual(self.lib.mr_autostart_enabled(), -UNSAFE_OBJECT)
        self.assertEqual(self.lib.mr_autostart_set_enabled(1), UNSAFE_OBJECT)
        self.assertFalse((outside / "memreduct-zamak.desktop").exists())

    def test_group_writable_directory_and_entry_are_refused(self):
        self.dir.mkdir(mode=0o700)
        self.dir.chmod(0o770)
        self.assertEqual(self.lib.mr_autostart_set_enabled(1), UNSAFE_OBJECT)
        self.assertFalse(self.entry.exists())
        self.dir.chmod(0o700)
        self.entry.write_text("sentinel\n")
        self.entry.chmod(0o664)
        self.assertEqual(self.lib.mr_autostart_enabled(), -UNSAFE_OBJECT)
        self.assertEqual(self.lib.mr_autostart_set_enabled(0), UNSAFE_OBJECT)
        self.assertTrue(self.entry.exists())
        self.assertEqual(self.entry.read_text(), "sentinel\n")

    def test_group_writable_config_root_is_refused(self):
        self.root.chmod(0o777)
        self.assertEqual(self.lib.mr_autostart_enabled(), -UNSAFE_OBJECT)
        self.assertEqual(self.lib.mr_autostart_set_enabled(1), UNSAFE_OBJECT)
        self.assertFalse(self.entry.exists())

    def test_symlink_config_root_is_refused(self):
        target = self.work / "real-config"
        target.mkdir(mode=0o700)
        link = self.work / "config-link"
        link.symlink_to(target)
        symlink_library = self.work / "libautostart-root-symlink.so"
        compile_bridge(symlink_library, link)
        lib = bind_api(ctypes.CDLL(str(symlink_library)))
        self.assertEqual(lib.mr_autostart_enabled(), -UNSAFE_OBJECT)
        self.assertEqual(lib.mr_autostart_set_enabled(1), UNSAFE_OBJECT)
        self.assertFalse((target / "autostart" / "memreduct-zamak.desktop").exists())

    def test_missing_config_root_is_blocked(self):
        missing_library = self.work / "libautostart-missing.so"
        compile_bridge(missing_library, self.work / "does-not-exist")
        lib = bind_api(ctypes.CDLL(str(missing_library)))
        self.assertEqual(lib.mr_autostart_enabled(), -BLOCKED_PATH)
        self.assertEqual(lib.mr_autostart_set_enabled(1), BLOCKED_PATH)
        self.assertFalse((self.work / "does-not-exist").exists())

    def test_xdg_config_home_and_home_fallback_resolution(self):
        env_library = self.work / "libautostart-env.so"
        compile_bridge(env_library)
        lib = bind_api(ctypes.CDLL(str(env_library)))
        xdg = self.work / "xdg"
        xdg.mkdir(mode=0o700)
        home = self.work / "home"
        home.mkdir(mode=0o700)
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(xdg), "HOME": str(home)}):
            self.assertEqual(lib.mr_autostart_enabled(), 0)
            self.assertEqual(lib.mr_autostart_set_enabled(1), OK)
            self.assertTrue((xdg / "autostart" / "memreduct-zamak.desktop").is_file())
            self.assertEqual(lib.mr_autostart_set_enabled(0), OK)
        (home / ".config").mkdir(mode=0o700)
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "", "HOME": str(home)}):
            self.assertEqual(lib.mr_autostart_set_enabled(1), OK)
            self.assertTrue((home / ".config" / "autostart" / "memreduct-zamak.desktop").is_file())
            self.assertEqual(lib.mr_autostart_set_enabled(0), OK)

    def test_relative_xdg_falls_back_to_home_config(self):
        env_library = self.work / "libautostart-relative.so"
        compile_bridge(env_library)
        lib = bind_api(ctypes.CDLL(str(env_library)))
        home = self.work / "home-relative"
        home.mkdir(mode=0o700)
        (home / ".config").mkdir(mode=0o700)
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "relative/config", "HOME": str(home)}):
            self.assertEqual(lib.mr_autostart_set_enabled(1), OK)
            self.assertTrue((home / ".config" / "autostart" / "memreduct-zamak.desktop").is_file())


class AutostartUiWiringTest(unittest.TestCase):
    def test_header_and_source_keep_scalar_ffi_and_owned_path(self):
        header = HEADER.read_text()
        source = SOURCE.read_text()
        self.assertIn("int64_t mr_autostart_enabled(void);", header)
        self.assertIn("int64_t mr_autostart_set_enabled(int64_t enabled);", header)
        self.assertIn('$XDG_CONFIG_HOME/autostart/memreduct-zamak.desktop', header)
        self.assertIn('"memreduct-zamak.desktop"', source)
        self.assertIn("O_NOFOLLOW", source)
        self.assertIn("AT_SYMLINK_NOFOLLOW", source)
        self.assertIn("readlink(\"/proc/self/exe\"", source)
        self.assertNotIn("system(", source)
        self.assertNotIn("popen(", source)
        self.assertNotIn("pkexec", source)
        self.assertNotIn("sudo", source)

    def test_manifest_lists_autostart_store(self):
        self.assertIn('"native/autostart_store.c"', (ROOT / "zam.toml").read_text())

    def test_resources_117_and_118_are_enabled_and_others_stay_disabled(self):
        resources = RESOURCES_ZM.read_text()
        for enabled_id in (117, 118):
            line = next(l for l in resources.splitlines() if f'id == {enabled_id}:' in l and 'item(' in l)
            self.assertTrue(line.rstrip().endswith(", true)"), line)
        for disabled_id in (119, 121):
            line = next(l for l in resources.splitlines() if f'id == {disabled_id}:' in l and 'item(' in l)
            self.assertTrue(line.rstrip().endswith(", false)"), line)

    def test_main_wires_native_autostart_and_settings_action(self):
        main = MAIN_ZM.read_text()
        self.assertIn("extern fn mr_autostart_enabled() -> i64", main)
        self.assertIn("extern fn mr_autostart_set_enabled(enabled: i64) -> i64", main)
        self.assertIn("fn persist_autostart(s: &mut MainWindow, on: bool):", main)
        self.assertIn("mr_autostart_set_enabled(value)", main)
        self.assertIn("CI_AUTOSTART enabled={actual} requested={value} status={result}", main)
        self.assertIn("elif action == 21: persist_autostart(s, s.settings.autostart)", main)
        self.assertIn("elif action == 21:\n        persist_autostart(s, s.settings.autostart)", main)
        self.assertIn("let initial_autostart = mr_autostart_enabled() == 1", main)
        self.assertIn("s.autostart = mr_autostart_enabled() == 1", main)
        self.assertIn("settings_initial(test_mode, initial_always_on_top, initial_confirm_clear, initial_autostart, initial_start_minimized, preferences_status)", main)
        self.assertIn("CI_AUTOSTART enabled={initial_autostart} source=entry", main)

    def test_settings_ui_toggles_autostart_and_reports_action(self):
        ui = SETTINGS_ZM.read_text()
        self.assertIn("pub fn action_toggle_autostart() -> i64: 21", ui)
        self.assertIn("autostart: bool", ui)
        self.assertIn("if id == 117: return s.autostart", ui)
        self.assertIn("elif target == 117.0:", ui)
        self.assertIn("return action_toggle_autostart()", ui)
        self.assertIn("CI_SETTINGS_TOGGLE resource=117 autostart={s.autostart} persistence=immediate", ui)
        self.assertIn("elif s.focus == 117 and s.page == 0:", ui)
        self.assertNotIn("Not implemented: loading at login needs a session autostart entry", ui)

    def test_p3a_lane_exercises_explicit_user_level_autostart_toggle(self):
        script = (ROOT / "scripts" / "ci" / "p3a-preferences-xvfb.sh").read_text()
        self.assertIn("exercise_autostart_toggle_is_user_level", script)
        self.assertIn('autostart_file="$test_xdg/autostart/memreduct-zamak.desktop"', script)
        self.assertIn("enabled_file_created=true", script)
        self.assertIn("disabled_file_removed=true", script)
        self.assertNotIn("Clicking disabled resource 117", script)

    def test_status_doc_marks_autostart_and_start_minimized_implemented(self):
        doc = (ROOT / "docs" / "UI-PARITY-STATUS.md").read_text()
        self.assertIn("Autostart (Load on system startup)", doc)
        self.assertIn("Start minimized", doc)
        self.assertIn("| Start minimized | Implemented in this change |", doc)
        self.assertIn("| Minimize to tray / tray close behavior | NOT IMPLEMENTED |", doc)
        self.assertIn("Shift+Tab reverse navigation", doc)


if __name__ == "__main__":
    unittest.main()
