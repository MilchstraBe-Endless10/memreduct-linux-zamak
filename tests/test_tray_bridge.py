"""Tray bridge smoke: menu structure, zh/en wording, icon tier, poll semantics.

Drives the real native/tray_bridge.c against two test doubles:
- tests/tray_stub.c compiled into a shared library that stands in for
  libayatana-appindicator3 (loaded via the bridge's own dlopen path with
  -DMR_TRAY_TEST_LIB, so the production library search is exercised). Its
  tray_stub_* introspection symbols are loaded directly from that library.
- tests/tray_gtk_stub.c linked into the bridge test object, recording the
  GtkMenu structure, labels, sensitivity, signal connects and exposing them
  through the tray_gtk_* introspection helpers.

No GTK, no appindicator, no display server is needed. Quantity convention:
percent_hundredths / psi_centi are percentages times 100 (10.7% -> 1070),
negative psi_centi means PSI unknown.
"""

import ctypes
import os
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NATIVE = os.path.join(ROOT, "native")
TESTS = os.path.join(ROOT, "tests")


def _cc(*sources, out, shared=True, extra=()):
    cmd = ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic"]
    if shared:
        cmd += ["-shared", "-fPIC"]
    cmd += list(extra) + list(sources) + ["-o", out]
    subprocess.run(cmd, check=True, capture_output=True, text=True)


class TrayBridgeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="memreduct-tray-")
        cls.stub_lib = os.path.join(cls.tmp, "libtray_stub.so")
        _cc(os.path.join(TESTS, "tray_stub.c"), out=cls.stub_lib)
        cls.bridge_lib = os.path.join(cls.tmp, "libtray_test.so")
        _cc(os.path.join(TESTS, "tray_gtk_stub.c"),
            os.path.join(NATIVE, "tray_bridge.c"),
            out=cls.bridge_lib,
            extra=["-DMR_TRAY_TESTING",
                   f'-DMR_TRAY_TEST_LIB="{cls.stub_lib}"',
                   "-I", NATIVE, "-ldl"])
        i64 = ctypes.c_int64

        cls.lib = ctypes.CDLL(cls.bridge_lib)
        for name in ("mr_tray_probe", "mr_tray_start_default", "mr_tray_update",
                     "mr_tray_poll", "mr_tray_test_activate_show",
                     "mr_tray_test_activate_clean", "mr_tray_test_activate_quit",
                     "mr_tray_test_reset", "tray_gtk_menu_child_count",
                     "tray_gtk_child_is_separator", "tray_gtk_child_sensitive",
                     "tray_gtk_connect_count", "tray_gtk_connect_child_index",
                     "tray_gtk_stub_reset"):
            fn = getattr(cls.lib, name)
            fn.argtypes = []
            fn.restype = i64
        cls.lib.mr_tray_update.argtypes = [i64, i64, i64, i64]
        for name in ("tray_gtk_child_label", "tray_gtk_connect_signal"):
            fn = getattr(cls.lib, name)
            fn.argtypes = [ctypes.c_int]
            fn.restype = ctypes.c_char_p
        cls.lib.mr_tray_test_status_text.restype = ctypes.c_char_p

        cls.stub = ctypes.CDLL(cls.stub_lib)
        for name in ("tray_stub_menu_set", "tray_stub_title_set",
                     "tray_stub_status", "tray_stub_new_calls"):
            fn = getattr(cls.stub, name)
            fn.argtypes = []
            fn.restype = i64
        cls.stub.tray_stub_last_icon.restype = ctypes.c_char_p
        cls.stub.tray_stub_reset.argtypes = []
        cls.stub.tray_stub_reset.restype = None

    @classmethod
    def tearDownClass(cls):
        cls.lib = None
        cls.stub = None

    def setUp(self):
        self.lib.mr_tray_test_reset()
        self.lib.tray_gtk_stub_reset()
        self.stub.tray_stub_reset()

    def _status(self):
        return self.lib.mr_tray_test_status_text().decode("utf-8")

    def _icon(self):
        return self.stub.tray_stub_last_icon().decode("utf-8")

    def _label(self, index):
        return self.lib.tray_gtk_child_label(index).decode("utf-8")

    # -- probe / start ---------------------------------------------------

    def test_probe_resolves_stub_library(self):
        self.assertEqual(self.lib.mr_tray_probe(), 1)

    def test_start_builds_documented_menu(self):
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.assertEqual(self.lib.tray_gtk_menu_child_count(), 6)
        self.assertEqual(self._label(0), "内存 —")
        self.assertEqual(self.lib.tray_gtk_child_sensitive(0), 0)
        self.assertEqual(self.lib.tray_gtk_child_is_separator(1), 1)
        self.assertEqual(self._label(2), "显示主窗口")
        self.assertEqual(self._label(3), "立即清理")
        self.assertEqual(self.lib.tray_gtk_child_is_separator(4), 1)
        self.assertEqual(self._label(5), "退出")
        self.assertEqual(self.stub.tray_stub_menu_set(), 1)
        self.assertEqual(self.stub.tray_stub_title_set(), 1)
        self.assertEqual(self.stub.tray_stub_status(), 1)
        self.assertEqual(self.stub.tray_stub_new_calls(), 1)

    def test_start_is_idempotent(self):
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.assertEqual(self.lib.mr_tray_start_default(0), 1)
        self.assertEqual(self.stub.tray_stub_new_calls(), 1)

    def test_actions_bind_to_show_clean_quit(self):
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.assertEqual(self.lib.tray_gtk_connect_count(), 3)
        self.assertEqual(self.lib.tray_gtk_connect_signal(0).decode("utf-8"),
                         "activate")
        self.assertEqual(self.lib.tray_gtk_connect_child_index(0), 2)
        self.assertEqual(self.lib.tray_gtk_connect_child_index(1), 3)
        self.assertEqual(self.lib.tray_gtk_connect_child_index(2), 5)

    # -- update: status text, tiers, language ----------------------------

    def test_update_renders_sample_and_warning_icon(self):
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.assertEqual(self.lib.mr_tray_update(1070, 1, 320, 1), 1)
        self.assertEqual(self._status(), "内存 10.7% · 压力 3.2% 偏高")
        self.assertEqual(self._icon(), "dialog-warning")

    def test_update_danger_icon_and_high_word(self):
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.assertEqual(self.lib.mr_tray_update(9350, 2, 600, 1), 1)
        self.assertEqual(self._status(), "内存 93.5% · 压力 6.0% 过高")
        self.assertEqual(self._icon(), "dialog-error")

    def test_update_normal_icon_and_elevated_word(self):
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.assertEqual(self.lib.mr_tray_update(5200, 0, 100, 1), 1)
        self.assertEqual(self._status(), "内存 52.0% · 压力 1.0% 偏高")
        self.assertEqual(self._icon(), "utilities-system-monitor")

    def test_update_clamps_out_of_range_percent(self):
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.assertEqual(self.lib.mr_tray_update(10700, 0, 0, 1), 1)
        self.assertEqual(self._status(), "内存 100.0% · 压力 0.0% 平稳")

    def test_update_psi_unknown_keeps_suffix_once_measured(self):
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.assertEqual(self.lib.mr_tray_update(1070, 0, -1, 1), 1)
        self.assertEqual(self._status(), "内存 10.7% · 压力未知")

    def test_placeholder_stays_bare_when_nothing_measured(self):
        # The initial face: neither percent nor PSI has ever arrived, so the
        # dash row must not grow a PSI suffix.
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.assertEqual(self._status(), "内存 —")
        self.assertEqual(self.lib.mr_tray_update(-1, 0, -1, 1), 1)
        self.assertEqual(self._status(), "内存 —")

    def test_language_switch_relabels_rows_and_status(self):
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.assertEqual(self.lib.mr_tray_update(1070, 0, -1, 0), 1)
        self.assertEqual(self._status(), "Memory 10.7% · PSI unknown")
        self.assertEqual(self._label(2), "Show window")
        self.assertEqual(self._label(3), "Clean now")
        self.assertEqual(self._label(5), "Quit")
        self.assertEqual(self.lib.mr_tray_update(520, 0, 240, 0), 1)
        self.assertEqual(self._status(), "Memory 5.2% · PSI 2.4% elevated")

    def test_update_before_start_fails(self):
        self.assertEqual(self.lib.mr_tray_update(100, 0, 0, 1), -1)

    # -- poll semantics ---------------------------------------------------

    def test_poll_empty_returns_zero(self):
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.assertEqual(self.lib.mr_tray_poll(), 0)

    def test_poll_show_clean_quit_then_consumed(self):
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.lib.mr_tray_test_activate_show()
        self.assertEqual(self.lib.mr_tray_poll(), 1)
        self.assertEqual(self.lib.mr_tray_poll(), 0)
        self.lib.mr_tray_test_activate_clean()
        self.assertEqual(self.lib.mr_tray_poll(), 3)
        self.assertEqual(self.lib.mr_tray_poll(), 0)
        self.lib.mr_tray_test_activate_quit()
        self.assertEqual(self.lib.mr_tray_poll(), 2)
        self.assertEqual(self.lib.mr_tray_poll(), 0)

    def test_poll_prioritizes_quit_over_clean(self):
        # One poll consumes at most one flag; quit outranks clean.
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.lib.mr_tray_test_activate_quit()
        self.lib.mr_tray_test_activate_clean()
        self.assertEqual(self.lib.mr_tray_poll(), 2)
        self.assertEqual(self.lib.mr_tray_poll(), 3)
        self.assertEqual(self.lib.mr_tray_poll(), 0)


if __name__ == "__main__":
    unittest.main()
