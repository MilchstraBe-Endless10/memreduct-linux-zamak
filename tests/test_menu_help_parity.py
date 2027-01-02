# SPDX-License-Identifier: GPL-3.0-or-later
"""Main menu, Help > Website/About and tray menu actions (Issue #3).

These tests pin the native URI bridge (only explicit https URLs reach GIO),
the main-window menu wiring to already implemented settings/autostart/start-
minimized actions, the honest About modal, the tray menu additions, and the
status documentation that keeps update check and pixel parity open.
"""

import ctypes
import pathlib
import subprocess
import tempfile
import tomllib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN_ZM = ROOT / "src" / "main.zm"
URI_SOURCE = ROOT / "native" / "uri_open.c"
URI_HEADER = ROOT / "native" / "uri_open.h"
TRAY_HEADER = ROOT / "native" / "tray_bridge.h"
TRAY_SOURCE = ROOT / "native" / "tray_bridge.c"
STATUS_DOC = ROOT / "docs" / "UI-PARITY-STATUS.md"
PRODUCT_STATUS = ROOT / "docs" / "PRODUCT-STATUS.md"
CHANGELOG = ROOT / "CHANGELOG.md"
INTERACTION_MATRIX = ROOT / "docs" / "UI_INTERACTION_MATRIX.md"
LINUX_COMPAT = ROOT / "docs" / "UI_LINUX_COMPATIBILITY.md"
README = ROOT / "README.md"
ZAM_TOML = ROOT / "zam.toml"
PROJECT_URL = "https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak"

URI_STUB = r"""
#include <stddef.h>
typedef struct _GError GError;
static char last_uri[1024];
static int launch_result = 1;
static int error_free_calls = 0;
static int error_object = 0;

int g_app_info_launch_default_for_uri(const char *uri, void *context, GError **error)
{
    (void)context;
    size_t i = 0;
    if (uri != NULL) {
        for (; uri[i] != '\0' && i + 1 < sizeof(last_uri); i++) {
            last_uri[i] = uri[i];
        }
    }
    last_uri[i] = '\0';
    if (!launch_result && error != NULL) {
        *error = (GError *)&error_object;
    }
    return launch_result;
}

void g_error_free(GError *error)
{
    if (error == (GError *)&error_object) {
        error_free_calls++;
    }
}

const char *mr_uri_test_last(void) { return last_uri; }
void mr_uri_test_set_result(int result) { launch_result = result; }
int mr_uri_test_error_free_calls(void) { return error_free_calls; }
void mr_uri_test_reset(void)
{
    last_uri[0] = '\0';
    launch_result = 1;
    error_free_calls = 0;
}
"""


class UriOpenBridgeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        stub_path = pathlib.Path(cls.tmp.name) / "uri_stub.c"
        stub_path.write_text(URI_STUB)
        lib_path = pathlib.Path(cls.tmp.name) / "liburi_test.so"
        subprocess.run([
            "cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic",
            "-shared", "-fPIC", "-I", str(ROOT / "native"),
            str(URI_SOURCE), str(stub_path), "-o", str(lib_path),
        ], check=True, capture_output=True, text=True)
        cls.lib = ctypes.CDLL(str(lib_path))
        cls.lib.mr_uri_open.argtypes = [ctypes.c_char_p]
        cls.lib.mr_uri_open.restype = ctypes.c_int64
        cls.lib.mr_uri_test_last.restype = ctypes.c_char_p
        cls.lib.mr_uri_test_set_result.argtypes = [ctypes.c_int]
        cls.lib.mr_uri_test_error_free_calls.restype = ctypes.c_int

    def setUp(self):
        self.lib.mr_uri_test_reset()

    def _last(self):
        return self.lib.mr_uri_test_last().decode("utf-8")

    def test_rejects_non_https_and_unsafe_uris_before_launch(self):
        for bad in (
            None,
            b"",
            b"http://github.com/MilchstraBe-Endless10/memreduct-linux-zamak",
            b"https://",
            b"https://github.com/a b",
            b"https://github.com/a\nb",
            b"https://github.com/a\x7fb",
            b"https://" + b"a" * 600,
            b"file:///etc/passwd",
            b"javascript:alert(1)",
        ):
            with self.subTest(uri=bad):
                self.assertEqual(self.lib.mr_uri_open(bad), 0)
                self.assertEqual(self._last(), "")
                self.assertEqual(self.lib.mr_uri_test_error_free_calls(), 0)

    def test_opens_valid_https_url_through_default_handler(self):
        url = PROJECT_URL.encode()
        self.assertEqual(self.lib.mr_uri_open(url), 1)
        self.assertEqual(self._last(), PROJECT_URL)
        self.assertEqual(self.lib.mr_uri_test_error_free_calls(), 0)

    def test_reports_launch_failure_and_frees_error(self):
        self.lib.mr_uri_test_set_result(0)
        self.assertEqual(self.lib.mr_uri_open(PROJECT_URL.encode()), 0)
        self.assertEqual(self._last(), PROJECT_URL)
        self.assertEqual(self.lib.mr_uri_test_error_free_calls(), 1)


class MainMenuAndHelpSourceTest(unittest.TestCase):
    def setUp(self):
        self.main = MAIN_ZM.read_text()

    def test_help_constants_and_native_bridge_declaration(self):
        self.assertIn('const ABOUT_VERSION: string = "0.4.0"', self.main)
        self.assertIn(f'const PROJECT_URL: string = "{PROJECT_URL}"', self.main)
        self.assertIn("extern fn mr_uri_open(uri: &string) -> i64", self.main)
        self.assertIn("int64_t mr_uri_open(const char *uri);", URI_HEADER.read_text())
        self.assertIn("g_app_info_launch_default_for_uri", URI_SOURCE.read_text())
        self.assertIn('"native/uri_open.c"', ZAM_TOML.read_text())

    def test_about_version_matches_manifest_and_project_url_matches_readme(self):
        manifest = tomllib.loads(ZAM_TOML.read_text())
        self.assertEqual(manifest["project"]["version"], "0.4.0")
        self.assertIn(PROJECT_URL, README.read_text())
        self.assertIn(f'const PROJECT_URL: string = "{PROJECT_URL}"', self.main)

    def test_main_menu_rows_are_enabled_and_checked_from_existing_state(self):
        for expected in (
            'draw_menu_item(s, p, &row1, 201.0, label(s.zh, "Always on top", "窗口始终置顶"), true, fg, disabled, hot)',
            'draw_menu_check(p, &row1, s.always_on_top, fg)',
            'draw_menu_item(s, p, &row3, 203.0, label(s.zh, "Confirm memory cleaning start", "清理前确认"), true, fg, disabled, hot)',
            'draw_menu_check(p, &row3, s.confirm_clear, fg)',
            'draw_menu_item(s, p, &row1, 301.0, label(s.zh, "Load on system startup", "开机启动"), true, fg, disabled, hot)',
            'draw_menu_check(p, &row1, s.autostart, fg)',
            'draw_menu_item(s, p, &row2, 302.0, label(s.zh, "Start minimized", "最小化启动"), true, fg, disabled, hot)',
            'draw_menu_check(p, &row2, s.start_minimized, fg)',
            'draw_menu_item(s, p, &row1, 401.0, label(s.zh, "Website", "项目网站"), true, fg, disabled, hot)',
            'draw_menu_item(s, p, &row3, 403.0, label(s.zh, "About", "关于"), true, fg, disabled, hot)',
            'draw_menu_shortcut(p, &row3, "F1", fg)',
        ):
            self.assertIn(expected, self.main)

    def test_activate_routes_menu_rows_to_real_actions(self):
        activate = self.main.split("fn activate(s: &mut MainWindow, target: f64):", 1)[1]
        for expected in (
            "persist_always_on_top(s, not s.always_on_top)",
            "persist_confirm_clear(s, not s.confirm_clear)",
            "persist_autostart(s, not s.autostart)",
            "persist_start_minimized(s, not s.start_minimized)",
            "open_project_website(s)",
            "open_about(s)",
        ):
            self.assertIn(expected, activate)
        self.assertNotIn("This Windows setting is not available yet", activate)
        self.assertNotIn("This startup/update action is not implemented", activate)
        self.assertNotIn("This help action is not implemented", activate)

    def test_update_check_menu_rows_are_enabled_and_user_confirmed(self):
        self.assertIn('draw_menu_item(s, p, &row4, 304.0, label(s.zh, "Periodically check for updates (recommended)", "自动检查更新（推荐）"), true, fg, disabled, hot)', self.main)
        self.assertIn("draw_menu_check(p, &row4, s.check_updates, fg)", self.main)
        self.assertIn('draw_menu_item(s, p, &row2, 402.0, label(s.zh, "Check for updates", "检查更新"), true, fg, disabled, hot)', self.main)
        self.assertIn("persist_check_updates(s, not s.check_updates)", self.main)
        self.assertIn("start_update_check(s, true)", self.main)
        self.assertIn("open_update_release(s)", self.main)
        self.assertNotIn("Update check is not implemented; no network request was made.", self.main)
        self.assertNotIn("更新检查尚未实现；未发起网络请求。", self.main)

    def test_f1_opens_about_and_modal_owns_input(self):
        key_fn = self.main.split("fn key(s: &mut MainWindow, event: &ui.Key):", 1)[1]
        key_fn = key_fn.split("fn settings_key(", 1)[0]
        self.assertIn('elif name == "F1":\n        open_about(s)', key_fn)
        self.assertIn("if s.about_view == 1:", key_fn)
        hit_fn = self.main.split("fn hit(s: &MainWindow, x: f64, y: f64) -> f64:", 1)[1]
        self.assertIn("if s.about_view == 1:", hit_fn)
        self.assertIn("about_close_button(s).contains(x, y): return 980.0", hit_fn)
        activate = self.main.split("fn activate(s: &mut MainWindow, target: f64):", 1)[1]
        self.assertIn("if s.about_view == 1:\n        if target == 980.0: close_about(s)", activate)

    def test_about_modal_reports_independent_port_and_attribution(self):
        about = self.main.split("fn draw_about(", 1)[1].split("\nfn ", 1)[0]
        for expected in (
            "About Mem Reduct Linux",
            "关于 Mem Reduct Linux",
            "Mem Reduct Linux — Zamak Native",
            "about_version_text(s.zh)",
            "Unofficial Linux-native port. Not affiliated with or endorsed by Henry++.",
            "非官方 Linux 原生移植，与 Henry++ 无隶属或背书关系。",
            "UI/interaction baseline: Mem Reduct 3.5.2 by Henry++ (GPL-3.0).",
            "License: GPL-3.0-or-later",
            "PROJECT_URL",
        ):
            self.assertIn(expected, about)
        self.assertNotIn("Donate", about)
        self.assertNotIn("捐赠", about)

    def test_website_uses_native_bridge_and_skips_browser_in_test_mode(self):
        helper = self.main.split("fn open_project_website(", 1)[1].split("\nfn ", 1)[0]
        self.assertIn("mr_uri_open(PROJECT_URL)", helper)
        self.assertIn("CI_HELP_ACTION action=website", helper)
        self.assertIn("launched=false test_mode=true", helper)
        self.assertIn("Could not open the project website; no browser was launched.", helper)

    def test_tray_poll_actions_route_to_settings_website_about(self):
        tick = self.main.split("fn tick(s: &mut MainWindow):", 1)[1]
        tick = tick.split("fn ", 1)[0]
        for expected in (
            "elif tray_action == 4:",
            "CI_TRAY_ACTION action=settings requested=true",
            "set_settings_open(s, true)",
            "elif tray_action == 5:",
            "CI_TRAY_ACTION action=website requested=true",
            "open_project_website(s)",
            "elif tray_action == 6:",
            "CI_TRAY_ACTION action=about requested=true",
            "open_about(s)",
        ):
            self.assertIn(expected, tick)

    def test_tray_bridge_documents_six_actions_and_new_poll_codes(self):
        header = TRAY_HEADER.read_text()
        self.assertIn("Settings..., Website, About", header)
        self.assertIn("4 = settings", header)
        self.assertIn("5 = website", header)
        self.assertIn("6 = about", header)
        source = TRAY_SOURCE.read_text()
        for expected in (
            "take_settings_request",
            "take_website_request",
            "take_about_request",
            'is_zh ? "设置..." : "Settings..."',
            'is_zh ? "项目网站" : "Website"',
            'is_zh ? "关于" : "About"',
        ):
            self.assertIn(expected, source)


class MenuHelpDocsTest(unittest.TestCase):
    def test_status_doc_marks_menu_help_implemented_and_keeps_remaining(self):
        doc = STATUS_DOC.read_text()
        self.assertIn("Implemented in this change: Main menu, Help and tray actions", doc)
        self.assertIn("Implemented previously: Global hotkey", doc)
        self.assertIn("| Global hotkey (Windows default Ctrl+F1) | Implemented |", doc)
        self.assertIn("| Main menu settings/help actions | Implemented |", doc)
        self.assertIn("| Website / About | Implemented |", doc)
        for item in (
            "Tray icon/menu real-host verification | VERIFIED",
            "Update check | Implemented",
            "Full-page pixel parity vs 3.5.2 | NOT PASS",
            "Implemented in this change: Real-host tray verification and pixel baseline",
            "docs/UI-PIXEL-BASELINE.md",
        ):
            self.assertIn(item, doc)
        self.assertIn("v0.4.0-beta.2", doc)

    def test_product_status_and_changelog_record_menu_help_parity(self):
        product = PRODUCT_STATUS.read_text()
        self.assertIn("主菜单、帮助与托盘菜单", product)
        self.assertIn("About", product)
        self.assertIn("Website", product)
        changelog = CHANGELOG.read_text()
        self.assertIn("Help > Website", changelog)
        self.assertIn("About", changelog)
        self.assertIn("Settings/Website/About", changelog)

    def test_matrix_and_compatibility_update_help_and_tray_rows(self):
        matrix = INTERACTION_MATRIX.read_text()
        self.assertIn("| IDM_WEBSITE=164；IDM_TRAY_WEBSITE=172 |", matrix)
        self.assertIn("Implemented: opens the reviewed project URL", matrix)
        self.assertIn("| IDM_ABOUT=166；IDM_TRAY_ABOUT=173 |", matrix)
        self.assertIn("Implemented: About modal", matrix)
        self.assertIn("IDM_TRAY_SETTINGS=171", matrix)
        self.assertIn("Tray Settings/Website/About", matrix)
        compat = LINUX_COMPAT.read_text()
        self.assertIn("Tray menu has Show window/Clean now/Settings/Website/About/Quit", compat)


if __name__ == "__main__":
    unittest.main()
