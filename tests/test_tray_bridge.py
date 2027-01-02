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
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NATIVE = os.path.join(ROOT, "native")
TESTS = os.path.join(ROOT, "tests")


def _cc(*sources, out, shared=True, extra=(), libs=()):
    cmd = ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic"]
    if shared:
        cmd += ["-shared", "-fPIC"]
    cmd += list(extra) + list(sources) + list(libs) + ["-o", out]
    subprocess.run(cmd, check=True, capture_output=True, text=True)


class TrayBridgeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="memreduct-tray-")
        cls.stub_lib = os.path.join(cls.tmp, "libtray_stub.so")
        _cc(os.path.join(TESTS, "tray_stub.c"), out=cls.stub_lib)
        gio_cflags = subprocess.run(
            ["pkg-config", "--cflags", "gio-2.0"],
            check=True, capture_output=True, text=True,
        ).stdout.split()
        gio_libs = subprocess.run(
            ["pkg-config", "--libs", "gio-2.0"],
            check=True, capture_output=True, text=True,
        ).stdout.split()
        cls.bridge_lib = os.path.join(cls.tmp, "libtray_test.so")
        _cc(os.path.join(TESTS, "tray_gtk_stub.c"),
            os.path.join(NATIVE, "tray_bridge.c"),
            out=cls.bridge_lib,
            extra=["-DMR_TRAY_TESTING",
                   f'-DMR_TRAY_TEST_LIB="{cls.stub_lib}"',
                   "-I", NATIVE, "-ldl", *gio_cflags],
            libs=gio_libs)
        i64 = ctypes.c_int64

        cls.lib = ctypes.CDLL(cls.bridge_lib)
        for name in ("mr_tray_probe", "mr_tray_start_default", "mr_tray_update",
                     "mr_tray_poll", "mr_tray_host_available",
                     "mr_tray_test_activate_show",
                     "mr_tray_test_activate_clean", "mr_tray_test_activate_quit",
                     "mr_tray_test_activate_settings",
                     "mr_tray_test_activate_website",
                     "mr_tray_test_activate_about",
                     "mr_tray_test_reset", "mr_tray_test_history_len",
                     "tray_gtk_menu_child_count",
                     "tray_gtk_child_is_separator", "tray_gtk_child_sensitive",
                     "tray_gtk_connect_count", "tray_gtk_connect_child_index",
                     "tray_gtk_stub_reset"):
            fn = getattr(cls.lib, name)
            fn.argtypes = []
            fn.restype = i64
        cls.lib.mr_tray_update.argtypes = [i64, i64, i64, i64]
        cls.lib.mr_tray_test_history_at.argtypes = [i64]
        cls.lib.mr_tray_test_history_at.restype = i64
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
        cls.stub.tray_stub_theme_path.restype = ctypes.c_char_p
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
        self.runtime = tempfile.mkdtemp(prefix="memreduct-tray-runtime-")
        self.previous_runtime = os.environ.get("XDG_RUNTIME_DIR")
        os.environ["XDG_RUNTIME_DIR"] = self.runtime
        self.previous_bus = os.environ.pop("DBUS_SESSION_BUS_ADDRESS", None)
        self.addCleanup(self._restore_runtime)

    def _restore_runtime(self):
        if self.previous_runtime is None:
            os.environ.pop("XDG_RUNTIME_DIR", None)
        else:
            os.environ["XDG_RUNTIME_DIR"] = self.previous_runtime
        if self.previous_bus is None:
            os.environ.pop("DBUS_SESSION_BUS_ADDRESS", None)
        else:
            os.environ["DBUS_SESSION_BUS_ADDRESS"] = self.previous_bus
        shutil.rmtree(self.runtime, ignore_errors=True)

    def _status(self):
        return self.lib.mr_tray_test_status_text().decode("utf-8")

    def test_tray_host_probe_requires_session_bus_and_host(self):
        self.assertEqual(self.lib.mr_tray_host_available(), 0)
        os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/nonexistent/memreduct-bus"
        try:
            self.assertEqual(self.lib.mr_tray_host_available(), 0)
        finally:
            os.environ.pop("DBUS_SESSION_BUS_ADDRESS", None)

    def test_tray_host_probe_detects_registered_status_notifier_host(self):
        daemon = shutil.which("dbus-daemon")
        if daemon is None:
            self.skipTest("dbus-daemon unavailable")
        probe = subprocess.run(
            [sys.executable, "-c", "import dbus, gi"], capture_output=True, text=True)
        if probe.returncode != 0:
            self.skipTest("python3 dbus/gi unavailable")
        watcher_source = r"""
import dbus, dbus.service, dbus.mainloop.glib
from gi.repository import GLib
dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
bus = dbus.SessionBus()
name = dbus.service.BusName("org.kde.StatusNotifierWatcher", bus)
class Watcher(dbus.service.Object):
    @dbus.service.method("org.freedesktop.DBus.Properties", in_signature="ss", out_signature="v")
    def Get(self, iface, prop):
        if prop == "IsStatusNotifierHostRegistered":
            return dbus.Boolean(True)
        raise dbus.exceptions.DBusException("unknown property")
    @dbus.service.method("org.kde.StatusNotifierWatcher", in_signature="s", out_signature="")
    def RegisterStatusNotifierItem(self, service):
        pass
    @dbus.service.method("org.kde.StatusNotifierWatcher", in_signature="", out_signature="b")
    def IsStatusNotifierHostRegistered(self):
        return True
Watcher(bus, "/StatusNotifierWatcher")
print("READY", flush=True)
GLib.MainLoop().run()
"""
        started = subprocess.run(
            [daemon, "--session", "--fork", "--nopidfile", "--print-address=1", "--print-pid=1"],
            check=True, capture_output=True, text=True)
        address, daemon_pid = started.stdout.splitlines()[:2]
        watcher = subprocess.Popen(
            [sys.executable, "-c", watcher_source],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=dict(os.environ, DBUS_SESSION_BUS_ADDRESS=address))
        try:
            ready = watcher.stdout.readline().strip()
            if ready != "READY":
                watcher.terminate()
                try:
                    watcher.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    watcher.kill()
                    watcher.wait(timeout=3)
                self.fail("fake watcher did not start: " + watcher.stderr.read())
            os.environ["DBUS_SESSION_BUS_ADDRESS"] = address
            available = 0
            for _ in range(50):
                available = self.lib.mr_tray_host_available()
                if available == 1:
                    break
                time.sleep(0.02)
            self.assertEqual(available, 1)
        finally:
            os.environ.pop("DBUS_SESSION_BUS_ADDRESS", None)
            watcher.terminate()
            try:
                watcher.wait(timeout=3)
            except subprocess.TimeoutExpired:
                watcher.kill()
                watcher.wait(timeout=3)
            watcher.stdout.close()
            watcher.stderr.close()
            try:
                os.kill(int(daemon_pid), 15)
            except ProcessLookupError:
                pass

    def _icon(self):
        return self.stub.tray_stub_last_icon().decode("utf-8")

    def _theme_path(self):
        return self.stub.tray_stub_theme_path().decode("utf-8")

    def _icon_png(self, icon_name):
        return os.path.join(self._theme_path(), icon_name + ".png")

    @staticmethod
    def _decode_png(path):
        with open(path, "rb") as handle:
            data = handle.read()
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            raise AssertionError("missing PNG signature")
        offset = 8
        idat = b""
        width = height = 0
        while offset < len(data):
            length = struct.unpack(">I", data[offset:offset + 4])[0]
            kind = data[offset + 4:offset + 8]
            payload = data[offset + 8:offset + 8 + length]
            crc = struct.unpack(">I", data[offset + 8 + length:offset + 12 + length])[0]
            if zlib.crc32(kind + payload) & 0xFFFFFFFF != crc:
                raise AssertionError("bad chunk CRC")
            if kind == b"IHDR":
                width, height = struct.unpack(">II", payload[:8])
            elif kind == b"IDAT":
                idat += payload
            offset += 12 + length
        raw = zlib.decompress(idat)
        stride = 1 + width * 4
        rows = []
        for y in range(height):
            row = raw[y * stride:(y + 1) * stride]
            if row[0] != 0:
                raise AssertionError("unexpected filter byte")
            rows.append(row[1:])
        return width, height, rows

    def _label(self, index):
        return self.lib.tray_gtk_child_label(index).decode("utf-8")

    # -- probe / start ---------------------------------------------------

    def test_probe_resolves_stub_library(self):
        self.assertEqual(self.lib.mr_tray_probe(), 1)

    def test_start_builds_documented_menu(self):
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.assertEqual(self.lib.tray_gtk_menu_child_count(), 10)
        self.assertEqual(self._label(0), "内存 —")
        self.assertEqual(self.lib.tray_gtk_child_sensitive(0), 0)
        self.assertEqual(self.lib.tray_gtk_child_is_separator(1), 1)
        self.assertEqual(self._label(2), "显示主窗口")
        self.assertEqual(self._label(3), "立即清理")
        self.assertEqual(self.lib.tray_gtk_child_is_separator(4), 1)
        self.assertEqual(self._label(5), "设置...")
        self.assertEqual(self._label(6), "项目网站")
        self.assertEqual(self._label(7), "关于")
        self.assertEqual(self.lib.tray_gtk_child_is_separator(8), 1)
        self.assertEqual(self._label(9), "退出")
        self.assertEqual(self.stub.tray_stub_menu_set(), 1)
        self.assertEqual(self.stub.tray_stub_title_set(), 1)
        self.assertEqual(self.stub.tray_stub_status(), 1)
        self.assertEqual(self.stub.tray_stub_new_calls(), 1)

    def test_start_is_idempotent(self):
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.assertEqual(self.lib.mr_tray_start_default(0), 1)
        self.assertEqual(self.stub.tray_stub_new_calls(), 1)

    def test_actions_bind_to_show_clean_help_quit(self):
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.assertEqual(self.lib.tray_gtk_connect_count(), 6)
        for index in range(6):
            self.assertEqual(self.lib.tray_gtk_connect_signal(index).decode("utf-8"),
                             "activate")
        self.assertEqual(self.lib.tray_gtk_connect_child_index(0), 2)
        self.assertEqual(self.lib.tray_gtk_connect_child_index(1), 3)
        self.assertEqual(self.lib.tray_gtk_connect_child_index(2), 5)
        self.assertEqual(self.lib.tray_gtk_connect_child_index(3), 6)
        self.assertEqual(self.lib.tray_gtk_connect_child_index(4), 7)
        self.assertEqual(self.lib.tray_gtk_connect_child_index(5), 9)

    # -- update: status text, tiers, language ----------------------------

    def test_update_renders_sample_and_warning_icon(self):
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.assertEqual(self.lib.mr_tray_update(1070, 1, 320, 1), 1)
        self.assertEqual(self._status(), "内存 10.7% · 压力 3.2% 偏高")
        self.assertEqual(self._icon(), "memreduct-spark-t1-1")
        self.assertTrue(os.path.isfile(self._icon_png("memreduct-spark-t1-1")))

    def test_update_danger_icon_and_high_word(self):
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.assertEqual(self.lib.mr_tray_update(9350, 2, 600, 1), 1)
        self.assertEqual(self._status(), "内存 93.5% · 压力 6.0% 过高")
        self.assertEqual(self._icon(), "memreduct-spark-t2-1")
        self.assertTrue(os.path.isfile(self._icon_png("memreduct-spark-t2-1")))

    def test_update_normal_icon_and_elevated_word(self):
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.assertEqual(self.lib.mr_tray_update(5200, 0, 100, 1), 1)
        self.assertEqual(self._status(), "内存 52.0% · 压力 1.0% 偏高")
        self.assertEqual(self._icon(), "memreduct-spark-t0-1")
        self.assertTrue(os.path.isfile(self._icon_png("memreduct-spark-t0-1")))

    # -- sparkline: PNG icon, ring, fallback ------------------------------

    def test_sparkline_icon_is_a_valid_32x32_png_in_the_theme_path(self):
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.assertEqual(self._theme_path(),
                         os.path.join(self.runtime, "memreduct-zamak-tray"))
        self.assertEqual(self.lib.mr_tray_update(5000, 0, 0, 1), 1)
        width, height, rows = self._decode_png(self._icon_png("memreduct-spark-t0-1"))
        self.assertEqual((width, height), (32, 32))
        # The first sample sits at the left edge of the plot area (x = 2)
        # and 50 % maps to y = 29 - 5000*27/10000 = 16; the tier-0 colour is
        # the green line.
        pixel = rows[16][2 * 4:2 * 4 + 4]
        self.assertEqual(tuple(pixel), (0x3f, 0xb9, 0x50, 0xff))
        # The background stays transparent.
        self.assertEqual(tuple(rows[0][0:4]), (0, 0, 0, 0))

    def test_sparkline_colour_follows_the_tier(self):
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.assertEqual(self.lib.mr_tray_update(5000, 0, 0, 1), 1)
        self.assertEqual(self.lib.mr_tray_update(9500, 2, 0, 1), 1)
        self.assertEqual(self._icon(), "memreduct-spark-t2-2")
        self.assertFalse(os.path.exists(self._icon_png("memreduct-spark-t0-1")))
        _, _, rows = self._decode_png(self._icon_png("memreduct-spark-t2-2"))
        colours = {tuple(row[x * 4:x * 4 + 4]) for row in rows for x in range(32)}
        self.assertIn((0xf4, 0x43, 0x36, 0xff), colours)
        self.assertNotIn((0x3f, 0xb9, 0x50, 0xff), colours)

    def test_sparkline_history_ring_matches_the_samples_and_wraps(self):
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        for index in range(61):
            self.assertEqual(self.lib.mr_tray_update(1000 + index * 100, 0, 0, 1), 1)
        self.assertEqual(self.lib.mr_tray_test_history_len(), 60)
        self.assertEqual(self.lib.mr_tray_test_history_at(0), 1100)
        self.assertEqual(self.lib.mr_tray_test_history_at(59), 7000)
        self.assertEqual(self.lib.mr_tray_test_history_at(60), -1)
        self.assertEqual(self._icon(), "memreduct-spark-t0-61")

    def test_sparkline_falls_back_to_tier_icon_when_icon_dir_is_unusable(self):
        blocker = os.path.join(self.runtime, "not-a-directory")
        with open(blocker, "w", encoding="utf-8") as handle:
            handle.write("x")
        os.environ["XDG_RUNTIME_DIR"] = blocker
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.assertEqual(self._theme_path(), "")
        self.assertEqual(self.lib.mr_tray_update(1070, 1, 320, 1), 1)
        self.assertEqual(self._icon(), "dialog-warning")
        self.assertEqual(self.lib.mr_tray_update(9350, 2, 600, 1), 1)
        self.assertEqual(self._icon(), "dialog-error")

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
        self.assertEqual(self._label(5), "Settings...")
        self.assertEqual(self._label(6), "Website")
        self.assertEqual(self._label(7), "About")
        self.assertEqual(self._label(9), "Quit")
        self.assertEqual(self.lib.mr_tray_update(520, 0, 240, 0), 1)
        self.assertEqual(self._status(), "Memory 5.2% · PSI 2.4% elevated")

    def test_update_before_start_fails(self):
        self.assertEqual(self.lib.mr_tray_update(100, 0, 0, 1), -1)

    # -- poll semantics ---------------------------------------------------

    def test_poll_empty_returns_zero(self):
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.assertEqual(self.lib.mr_tray_poll(), 0)

    def test_poll_show_clean_help_quit_then_consumed(self):
        self.assertEqual(self.lib.mr_tray_start_default(1), 1)
        self.lib.mr_tray_test_activate_show()
        self.assertEqual(self.lib.mr_tray_poll(), 1)
        self.assertEqual(self.lib.mr_tray_poll(), 0)
        self.lib.mr_tray_test_activate_clean()
        self.assertEqual(self.lib.mr_tray_poll(), 3)
        self.assertEqual(self.lib.mr_tray_poll(), 0)
        self.lib.mr_tray_test_activate_settings()
        self.assertEqual(self.lib.mr_tray_poll(), 4)
        self.assertEqual(self.lib.mr_tray_poll(), 0)
        self.lib.mr_tray_test_activate_website()
        self.assertEqual(self.lib.mr_tray_poll(), 5)
        self.assertEqual(self.lib.mr_tray_poll(), 0)
        self.lib.mr_tray_test_activate_about()
        self.assertEqual(self.lib.mr_tray_poll(), 6)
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
