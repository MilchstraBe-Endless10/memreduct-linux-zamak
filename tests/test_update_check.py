# SPDX-License-Identifier: GPL-3.0-or-later
"""Update check (Issue #3, resources 121/304/402).

Covers the sparse schema-2 ``check_updates`` preference (default 1 keeps the
canonical 36-byte file), the native asynchronous GitHub Releases Atom check
(version comparison, parsing, error states and bounded GIO HTTPS fetch), and
the settings/main wiring including user-confirmed release-page opening.
"""

import ctypes
import pathlib
import subprocess
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
NATIVE = ROOT / "native"
PREFERENCES_SOURCE = NATIVE / "preferences_store.c"
PREFERENCES_HEADER = NATIVE / "preferences_store.h"
UPDATE_SOURCE = NATIVE / "update_check.c"
UPDATE_HEADER = NATIVE / "update_check.h"
MAIN_ZM = ROOT / "src" / "main.zm"
SETTINGS_ZM = ROOT / "src" / "settings_ui.zm"
RESOURCES_ZM = ROOT / "src" / "settings_resources.zm"
STATUS_DOC = ROOT / "docs" / "UI-PARITY-STATUS.md"
PRODUCT_STATUS = ROOT / "docs" / "PRODUCT-STATUS.md"
CHANGELOG = ROOT / "CHANGELOG.md"
INTERACTION_MATRIX = ROOT / "docs" / "UI_INTERACTION_MATRIX.md"
LINUX_COMPAT = ROOT / "docs" / "UI_LINUX_COMPATIBILITY.md"
ZAM_TOML = ROOT / "zam.toml"

DEFAULTS = b"schema=1\nlanguage=zh-CN\ntheme=light\n"
COMMITTED_DURABLE = 0
NO_CHANGE = 1
CORRUPT = 2
VALID = 1
ABSENT = 0
INVALID_ARGUMENT = 6

STATUS_IDLE = 0
STATUS_CHECKING = 1
STATUS_UP_TO_DATE = 2
STATUS_AVAILABLE = 3
STATUS_ERROR = 4

ERROR_NONE = 0
ERROR_NETWORK = 1
ERROR_HTTP = 2
ERROR_RESPONSE = 3
ERROR_TOO_LARGE = 4
ERROR_VERSION = 5
ERROR_THREAD = 6
ERROR_ARGUMENT = 7

RELEASE_PREFIX = (
    "https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/"
    "releases/tag/"
)


def compile_store(output, test_root):
    subprocess.run([
        "cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic",
        "-shared", "-fPIC", "-DMR_PREFERENCES_TESTING",
        f'-DMR_PREFERENCES_TEST_ROOT="{test_root}"',
        str(PREFERENCES_SOURCE), "-o", str(output),
    ], check=True, capture_output=True, text=True)


def bind_store(library):
    for name in (
        "mr_preferences_load", "mr_preferences_check_updates",
        "mr_preferences_set_check_updates", "mr_preferences_values_known",
        "mr_preferences_reset",
    ):
        fn = getattr(library, name)
        fn.restype = ctypes.c_int64
    library.mr_preferences_set_check_updates.argtypes = [ctypes.c_int64]
    return library


def atom_feed(tag, extra_entries=()):
    entries = [
        f"""  <entry>
    <id>tag:github.com,2008:Repository/1432898283/{tag}</id>
    <updated>2026-12-31T20:19:26Z</updated>
    <link rel="alternate" type="text/html" href="{RELEASE_PREFIX}{tag}"/>
    <title>Mem Reduct Zamak {tag}</title>
    <content type="html">&lt;h1&gt;Release {tag}&lt;/h1&gt;</content>
  </entry>"""
    ]
    entries.extend(extra_entries)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<feed xmlns="http://www.w3.org/2005/Atom" xml:lang="en-US">\n'
        '  <id>tag:github.com,2008:https://github.com/'
        'MilchstraBe-Endless10/memreduct-linux-zamak/releases</id>\n'
        '  <link type="text/html" rel="alternate" '
        f'href="{RELEASE_PREFIX}v9.9.9"/>\n'
        '  <title>Release notes from memreduct-linux-zamak</title>\n'
        + "\n".join(entries)
        + "\n</feed>\n"
    )


class UpdateCheckPreferenceTest(unittest.TestCase):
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

    def test_default_is_sparse_36_bytes_and_enabled(self):
        self.assertIn(self.lib.mr_preferences_load(), (ABSENT, VALID))
        self.assertEqual(self.lib.mr_preferences_check_updates(), 1)
        self.assertFalse(self.config.exists())
        self.assertEqual(self.lib.mr_preferences_reset(), COMMITTED_DURABLE)
        self.assertEqual(self.config.read_bytes(), DEFAULTS)
        self.assertEqual(len(self.config.read_bytes()), 36)

    def test_opt_out_persists_sparse_field_and_reset_returns_to_36_bytes(self):
        self.assertIn(self.lib.mr_preferences_load(), (ABSENT, VALID))
        self.assertEqual(self.lib.mr_preferences_set_check_updates(0), COMMITTED_DURABLE)
        self.assertEqual(self.lib.mr_preferences_check_updates(), 0)
        self.assertEqual(
            self.config.read_bytes(),
            b"schema=2\nlanguage=zh-CN\ntheme=light\ncheck_updates=0\n")
        self.assertEqual(self.lib.mr_preferences_load(), VALID)
        self.assertEqual(self.lib.mr_preferences_check_updates(), 0)
        self.assertEqual(self.lib.mr_preferences_set_check_updates(1), COMMITTED_DURABLE)
        self.assertEqual(self.lib.mr_preferences_check_updates(), 1)
        self.assertEqual(self.config.read_bytes(), DEFAULTS)

    def test_invalid_arguments_are_rejected_without_writing(self):
        self.assertIn(self.lib.mr_preferences_load(), (ABSENT, VALID))
        for bad in (2, -1, 99):
            self.assertEqual(
                self.lib.mr_preferences_set_check_updates(bad),
                INVALID_ARGUMENT, bad)
        self.assertFalse(self.config.exists())
        self.assertEqual(self.lib.mr_preferences_set_check_updates(0), COMMITTED_DURABLE)
        before = self.config.read_bytes()
        self.assertEqual(self.lib.mr_preferences_set_check_updates(2), INVALID_ARGUMENT)
        self.assertEqual(self.config.read_bytes(), before)

    def test_invalid_serialized_values_are_corrupt_and_duplicate_is_refused(self):
        self.app.mkdir(mode=0o700, exist_ok=True)
        self.app.chmod(0o700)
        for contents in (
            b"schema=2\nlanguage=en\ntheme=light\ncheck_updates=2\n",
            b"schema=2\nlanguage=en\ntheme=light\ncheck_updates=0\ncheck_updates=1\n",
        ):
            with self.subTest(contents=contents):
                self.config.write_bytes(contents)
                self.config.chmod(0o600)
                self.assertEqual(self.lib.mr_preferences_load(), CORRUPT)

    def test_explicit_enabled_value_is_accepted(self):
        self.app.mkdir(mode=0o700, exist_ok=True)
        self.app.chmod(0o700)
        self.config.write_bytes(
            b"schema=2\nlanguage=en\ntheme=light\ncheck_updates=1\n")
        self.config.chmod(0o600)
        self.assertEqual(self.lib.mr_preferences_load(), VALID)
        self.assertEqual(self.lib.mr_preferences_check_updates(), 1)
        self.assertEqual(self.lib.mr_preferences_set_check_updates(1), COMMITTED_DURABLE)
        self.assertEqual(self.config.read_bytes(), b"schema=1\nlanguage=en\ntheme=light\n")


class UpdateCheckBridgeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        lib_path = pathlib.Path(cls.tmp.name) / "libupdate_test.so"
        libs = subprocess.run(
            ["pkg-config", "--libs", "gio-2.0"],
            check=True, capture_output=True, text=True,
        ).stdout.split()
        subprocess.run([
            "cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic",
            "-shared", "-fPIC", "-DMR_UPDATE_CHECK_TESTING",
            str(UPDATE_SOURCE), *libs, "-pthread", "-o", str(lib_path),
        ], check=True, capture_output=True, text=True)
        cls.lib = ctypes.CDLL(str(lib_path))
        i64 = ctypes.c_int64
        cls.lib.mr_update_check_compare_versions.argtypes = [
            ctypes.c_char_p, ctypes.c_char_p]
        cls.lib.mr_update_check_compare_versions.restype = i64
        cls.lib.mr_update_check_start.argtypes = [ctypes.c_char_p]
        cls.lib.mr_update_check_start.restype = i64
        for name in (
            "mr_update_check_status", "mr_update_check_error",
            "mr_update_check_test_reset",
        ):
            getattr(cls.lib, name).argtypes = []
            getattr(cls.lib, name).restype = i64
        cls.lib.mr_update_check_test_set_fetch.argtypes = [
            ctypes.c_int64, ctypes.c_char_p]
        cls.lib.mr_update_check_test_set_fetch.restype = None
        cls.lib.mr_update_check_test_set_raw_fetch.argtypes = [ctypes.c_char_p]
        cls.lib.mr_update_check_test_set_raw_fetch.restype = None
        for name in ("mr_update_check_latest_tag", "mr_update_check_release_url"):
            getattr(cls.lib, name).argtypes = []
            getattr(cls.lib, name).restype = ctypes.c_char_p

    def setUp(self):
        self.assertTrue(self.lib.mr_update_check_test_reset())

    def tearDown(self):
        self._wait_terminal()
        self.lib.mr_update_check_test_reset()

    def _wait_terminal(self, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = self.lib.mr_update_check_status()
            if status != STATUS_CHECKING:
                return status
            time.sleep(0.005)
        self.fail("update check worker did not finish")

    def _start_and_wait(self, current=b"0.4.0-beta.2"):
        self.assertEqual(self.lib.mr_update_check_start(current), 1)
        return self._wait_terminal()

    def _tag(self):
        return self.lib.mr_update_check_latest_tag().decode("utf-8")

    def _url(self):
        return self.lib.mr_update_check_release_url().decode("utf-8")

    def test_semver_comparison_handles_prerelease_and_build_metadata(self):
        cases = [
            (b"0.4.0-beta.2", b"v0.4.0-beta.2", 0),
            (b"0.4.0-beta.2", b"0.4.0-beta.3", -1),
            (b"0.4.0-beta.2", b"0.4.0", -1),
            (b"0.4.0", b"0.4.0-beta.2", 1),
            (b"0.3.9", b"0.4.0", -1),
            (b"1.0.0", b"0.9.9", 1),
            (b"1.0.0-alpha.2", b"1.0.0-alpha.10", -1),
            (b"1.0.0-1", b"1.0.0-alpha", -1),
            (b"1.0.0-alpha", b"1.0.0-alpha.1", -1),
            (b"1.0.0+build.1", b"1.0.0+build.2", 0),
            (b"v0.4.0-beta.2", b"0.4.0-beta.2+sha", 0),
        ]
        for left, right, expected in cases:
            with self.subTest(left=left, right=right):
                self.assertEqual(
                    self.lib.mr_update_check_compare_versions(left, right),
                    expected)

    def test_invalid_versions_return_minus_two(self):
        for bad in (
            b"", b"v", b"1.2", b"1.2.3.4", b"01.2.3", b"1.02.3",
            b"1.2.03", b"1.2.3-", b"1.2.3-alpha..1", b"1.2.3-01",
            b"1.2.3+a..b", b"1.2.3+bad!", b"1.2.3 alpha", b"1.2.3\n",
        ):
            with self.subTest(version=bad):
                self.assertEqual(
                    self.lib.mr_update_check_compare_versions(bad, b"1.2.3"),
                    -2)
                self.assertEqual(
                    self.lib.mr_update_check_compare_versions(b"1.2.3", bad),
                    -2)

    def test_invalid_current_version_is_rejected_before_fetch(self):
        self.lib.mr_update_check_test_set_fetch(200, atom_feed("v0.4.0-beta.3").encode())
        self.assertEqual(self.lib.mr_update_check_start(b"not-a-version"), -1)
        self.assertEqual(self.lib.mr_update_check_status(), STATUS_IDLE)
        self.assertEqual(self.lib.mr_update_check_error(), ERROR_NONE)
        self.assertEqual(self._tag(), "")

    def test_current_release_is_up_to_date(self):
        self.lib.mr_update_check_test_set_fetch(200, atom_feed("v0.4.0-beta.2").encode())
        self.assertEqual(self._start_and_wait(), STATUS_UP_TO_DATE)
        self.assertEqual(self.lib.mr_update_check_error(), ERROR_NONE)
        self.assertEqual(self._tag(), "v0.4.0-beta.2")
        self.assertEqual(self._url(), RELEASE_PREFIX + "v0.4.0-beta.2")

    def test_newer_release_is_available_and_ignores_feed_level_link(self):
        self.lib.mr_update_check_test_set_fetch(200, atom_feed("v0.4.0-beta.3").encode())
        self.assertEqual(self._start_and_wait(), STATUS_AVAILABLE)
        self.assertEqual(self.lib.mr_update_check_error(), ERROR_NONE)
        self.assertEqual(self._tag(), "v0.4.0-beta.3")
        self.assertEqual(self._url(), RELEASE_PREFIX + "v0.4.0-beta.3")

    def test_newer_stable_release_is_available_over_prerelease(self):
        self.lib.mr_update_check_test_set_fetch(200, atom_feed("v0.4.0").encode())
        self.assertEqual(self._start_and_wait(), STATUS_AVAILABLE)
        self.assertEqual(self._tag(), "v0.4.0")

    def test_older_release_is_not_reported_as_an_update(self):
        self.lib.mr_update_check_test_set_fetch(200, atom_feed("v0.4.0-beta.1").encode())
        self.assertEqual(self._start_and_wait(), STATUS_UP_TO_DATE)
        self.assertEqual(self._tag(), "v0.4.0-beta.1")

    def test_network_http_and_parse_errors_are_distinct(self):
        cases = [
            (0, atom_feed("v0.4.0-beta.3"), ERROR_NETWORK),
            (500, atom_feed("v0.4.0-beta.3"), ERROR_HTTP),
            (200, "not an atom feed", ERROR_RESPONSE),
            (200, "<feed><entry></entry></feed>", ERROR_RESPONSE),
        ]
        for http_status, body, expected in cases:
            with self.subTest(http_status=http_status, body=body[:30]):
                self.assertTrue(self.lib.mr_update_check_test_reset())
                self.lib.mr_update_check_test_set_fetch(
                    http_status, body.encode("utf-8"))
                self.assertEqual(self._start_and_wait(), STATUS_ERROR)
                self.assertEqual(self.lib.mr_update_check_error(), expected)
                self.assertEqual(self._tag(), "")
                self.assertEqual(self._url(), "")

    def test_unparseable_release_tag_is_a_version_error(self):
        self.lib.mr_update_check_test_set_fetch(200, atom_feed("not-semver").encode())
        self.assertEqual(self._start_and_wait(), STATUS_ERROR)
        self.assertEqual(self.lib.mr_update_check_error(), ERROR_VERSION)
        self.assertEqual(self._tag(), "")

    def test_raw_http_parser_handles_chunked_and_content_length(self):
        atom = atom_feed("v0.4.0-beta.3").encode("utf-8")
        first = len(atom) // 3
        second = len(atom) // 3
        chunks = (atom[:first], atom[first:first + second], atom[first + second:])
        chunked = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
        for chunk in chunks:
            chunked += f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n"
        chunked += b"0\r\n\r\n"
        self.lib.mr_update_check_test_set_raw_fetch(chunked)
        self.assertEqual(self._start_and_wait(), STATUS_AVAILABLE)
        self.assertEqual(self._tag(), "v0.4.0-beta.3")

        self.assertTrue(self.lib.mr_update_check_test_reset())
        raw = (b"HTTP/1.1 200 OK\r\nContent-Length: " +
               str(len(atom)).encode() + b"\r\n\r\n" + atom)
        self.lib.mr_update_check_test_set_raw_fetch(raw)
        self.assertEqual(self._start_and_wait(), STATUS_AVAILABLE)
        self.assertEqual(self._url(), RELEASE_PREFIX + "v0.4.0-beta.3")

        self.assertTrue(self.lib.mr_update_check_test_reset())
        self.lib.mr_update_check_test_set_raw_fetch(
            b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
        self.assertEqual(self._start_and_wait(), STATUS_ERROR)
        self.assertEqual(self.lib.mr_update_check_error(), ERROR_HTTP)

        self.assertTrue(self.lib.mr_update_check_test_reset())
        self.lib.mr_update_check_test_set_raw_fetch(
            b"HTTP/1.1 200 OK\r\nContent-Length: 999\r\n\r\nshort")
        self.assertEqual(self._start_and_wait(), STATUS_ERROR)
        self.assertEqual(self.lib.mr_update_check_error(), ERROR_RESPONSE)

    def test_oversized_chunked_body_is_rejected_as_too_large(self):
        self.lib.mr_update_check_test_set_raw_fetch(
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n90000\r\n")
        self.assertEqual(self._start_and_wait(), STATUS_ERROR)
        self.assertEqual(self.lib.mr_update_check_error(), ERROR_TOO_LARGE)
        self.assertEqual(self._tag(), "")

    def test_untrusted_release_url_is_rejected(self):
        body = atom_feed("v0.4.0-beta.3").replace(
            RELEASE_PREFIX, "https://evil.example/releases/tag/")
        self.lib.mr_update_check_test_set_fetch(200, body.encode())
        self.assertEqual(self._start_and_wait(), STATUS_ERROR)
        self.assertEqual(self.lib.mr_update_check_error(), ERROR_RESPONSE)
        self.assertEqual(self._url(), "")


class UpdateCheckSourceTest(unittest.TestCase):
    def setUp(self):
        self.main = MAIN_ZM.read_text()
        self.ui = SETTINGS_ZM.read_text()
        self.resources = RESOURCES_ZM.read_text()

    def test_native_bridge_uses_bounded_https_fetch_and_no_shell(self):
        header = UPDATE_HEADER.read_text()
        source = UPDATE_SOURCE.read_text()
        for declaration in (
            "int64_t mr_update_check_compare_versions(const char *left, const char *right);",
            "int64_t mr_update_check_start(const char *current_version);",
            "int64_t mr_update_check_status(void);",
            "int64_t mr_update_check_error(void);",
            "const char *mr_update_check_latest_tag(void);",
            "const char *mr_update_check_release_url(void);",
        ):
            self.assertIn(declaration, header)
        for expected in (
            "g_socket_client_new",
            "g_socket_client_set_tls",
            "g_socket_client_connect_to_host",
            "/MilchstraBe-Endless10/memreduct-linux-zamak/releases.atom",
            "MR_UPDATE_MAX_RAW_BYTES",
            "MR_UPDATE_MAX_BODY_BYTES",
            "MR_UPDATE_CONNECT_TIMEOUT_SECONDS",
            "pthread_create",
            "g_output_stream_write_all",
            "g_input_stream_read",
            "#ifdef MR_UPDATE_CHECK_TESTING",
        ):
            self.assertIn(expected, source)
        for forbidden in ("system(", "popen(", "pkexec", "sudo", "getenv("):
            self.assertNotIn(forbidden, source)
        self.assertIn('"native/update_check.c"', ZAM_TOML.read_text())

    def test_preferences_store_declares_sparse_check_updates_field(self):
        header = PREFERENCES_HEADER.read_text()
        source = PREFERENCES_SOURCE.read_text()
        self.assertIn("int64_t mr_preferences_check_updates(void);", header)
        self.assertIn("int64_t mr_preferences_set_check_updates(int64_t enabled);", header)
        self.assertIn('memcmp(field, "check_updates", 13)', source)
        self.assertIn("MR_CHECK_UPDATES_DEFAULT 1", source)
        self.assertIn("check_updates=%d", source)
        self.assertIn("store_transaction(16, enabled, 0)", source)

    def test_resource_121_is_enabled_and_settings_returns_action_24(self):
        line = next(l for l in self.resources.splitlines() if "id == 121:" in l and "item(" in l)
        self.assertTrue(line.rstrip().endswith(", true)"))
        self.assertIn("pub fn action_toggle_update_check() -> i64: 24", self.ui)
        self.assertIn("check_updates: bool", self.ui)
        self.assertIn("pub fn set_update_check(s: &mut State, enabled: bool):", self.ui)
        self.assertIn("if id == 121: return s.check_updates", self.ui)
        self.assertIn("elif target == 121.0:", self.ui)
        self.assertIn("return action_toggle_update_check()", self.ui)
        self.assertIn("CI_SETTINGS_TOGGLE resource=121 check_updates={s.check_updates} persistence=immediate", self.ui)
        self.assertIn("elif s.focus == 121 and s.page == 0:", self.ui)
        self.assertNotIn("this product has no network component", self.ui)
        self.assertNotIn("未实现：本产品无联网组件", self.ui)

    def test_main_wires_async_check_schedule_manual_action_and_user_confirmed_release(self):
        for declaration in (
            "extern fn mr_preferences_check_updates() -> i64",
            "extern fn mr_preferences_set_check_updates(enabled: i64) -> i64",
            "extern fn mr_update_check_start(current_version: &string) -> i64",
            "extern fn mr_update_check_status() -> i64",
            "extern fn mr_update_check_error() -> i64",
            "extern fn mr_update_check_latest_tag() -> string",
            "extern fn mr_update_check_release_url() -> string",
        ):
            self.assertIn(declaration, self.main)
        for expected in (
            'const UPDATE_CURRENT_VERSION: string = "0.4.0-beta.2"',
            "const UPDATE_AUTO_DELAY_MS: i64 = 5000",
            "const UPDATE_AUTO_INTERVAL_MS: i64 = 86400000",
            "fn persist_check_updates(s: &mut MainWindow, on: bool):",
            "fn start_update_check(s: &mut MainWindow, manual: bool):",
            "fn process_update_check(s: &mut MainWindow):",
            "fn open_update_release(s: &mut MainWindow):",
            "mr_preferences_set_check_updates(value)",
            "CI_PREFERENCE_SAVE field=check_updates value={value}",
            "CI_UPDATE_PREFERENCE enabled={s.check_updates}",
            "process_update_check(s)",
            "start_update_check(s, false)",
            "start_update_check(s, true)",
            "if s.update_status == 3 and s.update_latest_tag != \"\":",
            "open_update_release(s)",
            "mr_uri_open(url)",
            "elif action == 24: persist_check_updates(s, s.settings.check_updates)",
            "elif action == 24:\n        persist_check_updates(s, s.settings.check_updates)",
            "CI_UPDATE_START enabled={initial_check_updates} current={UPDATE_CURRENT_VERSION}",
            "Update check is skipped in test mode; no network request was made.",
            "测试模式跳过更新检查；未发起网络请求。",
            "nothing was downloaded or installed",
            "未自动下载或安装",
        ):
            self.assertIn(expected, self.main)
        self.assertNotIn("Update check is not implemented; no network request was made.", self.main)
        self.assertNotIn("更新检查尚未实现；未发起网络请求。", self.main)
        self.assertIn("if s.test_mode:\n        s.update_manual = manual", self.main)
        self.assertIn("let opened = mr_uri_open(url) != 0", self.main)
        self.assertIn('draw_menu_item(s, p, &row4, 304.0, label(s.zh, "Periodically check for updates (recommended)", "自动检查更新（推荐）"), true, fg, disabled, hot)', self.main)
        self.assertIn("draw_menu_check(p, &row4, s.check_updates, fg)", self.main)
        self.assertIn('draw_menu_item(s, p, &row2, 402.0, label(s.zh, "Check for updates", "检查更新"), true, fg, disabled, hot)', self.main)
        self.assertIn("elif target == 304.0:\n        s.popup = 0\n        s.menu = 0\n        persist_check_updates(s, not s.check_updates)", self.main)
        self.assertIn("elif target == 402.0:\n        s.popup = 0\n        s.menu = 0\n        if s.update_status == 3 and s.update_latest_tag != \"\":\n            open_update_confirm(s)\n        else:\n            start_update_check(s, true)", self.main)
        self.assertIn("fn open_update_confirm(s: &mut MainWindow):", self.main)
        self.assertIn("fn start_update_install(s: &mut MainWindow):", self.main)
        self.assertIn("process_update_install(s)", self.main)

    def test_auto_check_skips_test_mode_and_runs_only_when_enabled(self):
        tick = self.main.split("fn tick(s: &mut MainWindow):", 1)[1]
        tick = tick.split("fn ", 1)[0]
        self.assertIn("process_update_check(s)", tick)
        self.assertIn("if not s.check_updates:", tick)
        self.assertIn("elif not s.test_mode:", tick)
        self.assertIn("if s.elapsed_ms >= s.update_next_ms and s.update_status != 1:", tick)
        self.assertIn("start_update_check(s, false)", tick)
        self.assertIn("if s.test_mode:", self.main.split("fn start_update_check", 1)[1].split("fn process_update_check", 1)[0])
        self.assertIn("CI_UPDATE_CHECK action=manual started=false network=false test_mode=true", self.main)

    def test_docs_record_update_check_implemented_and_keep_pixel_parity_open(self):
        status = STATUS_DOC.read_text()
        self.assertIn("Implemented in this change: Update check", status)
        self.assertIn("| Update check | Implemented |", status)
        self.assertIn("releases.atom", status)
        self.assertIn("NOT PASS", status)
        self.assertIn("v0.4.0-beta.2", status)
        product = PRODUCT_STATUS.read_text()
        self.assertIn("更新检查", product)
        self.assertIn("releases.atom", product)
        changelog = CHANGELOG.read_text()
        self.assertIn("update check", changelog.lower())
        self.assertIn("releases.atom", changelog)
        matrix = INTERACTION_MATRIX.read_text()
        self.assertIn("IDM_CHECKUPDATES_CHK=163", matrix)
        self.assertIn("IDM_CHECKUPDATES=165", matrix)
        self.assertIn("IDC_CHECKUPDATES_CHK=121", matrix)
        compat = LINUX_COMPAT.read_text()
        self.assertIn("Update check", compat)


if __name__ == "__main__":
    unittest.main()
