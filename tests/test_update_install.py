# SPDX-License-Identifier: GPL-3.0-or-later
"""User-confirmed update download, verification and user-level install.

Covers the native ``update_install`` bridge (fixed GitHub Release asset URLs,
bounded HTTPS/redirect handling, SHA-256 and embedded manifest/SHA256SUMS
binding, gzip/tar validation, atomic ``$HOME/.local/bin`` install with backup
and rollback, refusal of symlinks/unsafe directories, and test-only seams),
plus the menu-402 confirmation/progress modal wiring and documentation.
"""

import ctypes
import gzip
import hashlib
import io
import pathlib
import re
import subprocess
import tarfile
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
NATIVE = ROOT / "native"
INSTALL_SOURCE = NATIVE / "update_install.c"
INSTALL_HEADER = NATIVE / "update_install.h"
UPDATE_SOURCE = NATIVE / "update_check.c"
MAIN_ZM = ROOT / "src" / "main.zm"
ZAM_TOML = ROOT / "zam.toml"
CHANGELOG = ROOT / "CHANGELOG.md"
STATUS_DOC = ROOT / "docs" / "UI-PARITY-STATUS.md"
PRODUCT_STATUS = ROOT / "docs" / "PRODUCT-STATUS.md"
INTERACTION_MATRIX = ROOT / "docs" / "UI_INTERACTION_MATRIX.md"
LINUX_COMPAT = ROOT / "docs" / "UI_LINUX_COMPATIBILITY.md"

STATUS_IDLE = 0
STATUS_DOWNLOADING_CHECKSUM = 1
STATUS_DOWNLOADING_ARCHIVE = 2
STATUS_VERIFYING = 3
STATUS_INSTALLING = 4
STATUS_INSTALLED = 5
STATUS_ERROR = 6

ERROR_NONE = 0
ERROR_NETWORK = 1
ERROR_HTTP = 2
ERROR_CHECKSUM_FORMAT = 3
ERROR_CHECKSUM_MISMATCH = 4
ERROR_ARCHIVE = 5
ERROR_MANIFEST = 6
ERROR_TARGET = 7
ERROR_IO = 8
ERROR_THREAD = 9
ERROR_ARGUMENT = 10
ERROR_RESPONSE = 11
ERROR_TOO_LARGE = 12

MAX_CHECKSUM_BYTES = 4096
MAX_ARCHIVE_BYTES = 32 * 1024 * 1024
GUI_NAME = "memreduct-zamak-production-release"
MANIFEST_NAME = "production-release-sha256.txt"
SUMS_NAME = "SHA256SUMS"


def sha256_hex(data):
    return hashlib.sha256(data).hexdigest()


def build_release(version="0.4.0-beta.3", gui=None, manifest_gui_hash=None,
                  sums_gui_hash=None, sums_manifest_hash=None,
                  include_gui=True, include_manifest=True, include_sums=True,
                  root_name=None, extra_entries=(), duplicate_gui=False,
                  truncate=None, tar_override=None, checksum_override=None,
                  checksum_name_override=None, checksum_format=None):
    gui = b"#!/bin/sh\necho new-gui\n" if gui is None else gui
    helper = b"helper-bytes"
    policy = b"policy-bytes"
    root = root_name or f"memreduct-zamak-{version}-x86_64/"
    manifest_lines = [
        f"{sha256_hex(gui)}  {GUI_NAME}",
        f"{sha256_hex(helper)}  memreduct-zamak-helper",
        f"{sha256_hex(policy)}  io.github.milchstrasse_endless10.memreduct.zamak.policy",
    ]
    if manifest_gui_hash is not None:
        manifest_lines[0] = f"{manifest_gui_hash}  {GUI_NAME}"
    manifest = ("\n".join(manifest_lines) + "\n").encode()
    files = {
        GUI_NAME: gui,
        MANIFEST_NAME: manifest,
        "memreduct-zamak-helper": helper,
        "io.github.milchstrasse_endless10.memreduct.zamak.policy": policy,
    }
    sums_lines = []
    for name, data in files.items():
        digest = sha256_hex(data)
        if name == GUI_NAME and sums_gui_hash is not None:
            digest = sums_gui_hash
        if name == MANIFEST_NAME and sums_manifest_hash is not None:
            digest = sums_manifest_hash
        sums_lines.append(f"{digest}  {name}")
    sums = ("\n".join(sums_lines) + "\n").encode()
    files[SUMS_NAME] = sums

    tar_buffer = io.BytesIO()
    with tarfile.open(fileobj=tar_buffer, mode="w",
                      format=tarfile.USTAR_FORMAT) as archive:
        directory = tarfile.TarInfo(root)
        directory.type = tarfile.DIRTYPE
        directory.mode = 0o755
        archive.addfile(directory)
        for name in (GUI_NAME, MANIFEST_NAME, SUMS_NAME,
                     "memreduct-zamak-helper",
                     "io.github.milchstrasse_endless10.memreduct.zamak.policy"):
            if name == GUI_NAME and not include_gui:
                continue
            if name == MANIFEST_NAME and not include_manifest:
                continue
            if name == SUMS_NAME and not include_sums:
                continue
            data = files[name]
            info = tarfile.TarInfo(root + name)
            info.size = len(data)
            info.mode = 0o755 if name == GUI_NAME else 0o644
            archive.addfile(info, io.BytesIO(data))
        if duplicate_gui and include_gui:
            info = tarfile.TarInfo(root + GUI_NAME)
            info.size = len(gui)
            info.mode = 0o755
            archive.addfile(info, io.BytesIO(gui))
        for name, data in extra_entries:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(data))
    raw_tar = tar_override if tar_override is not None else tar_buffer.getvalue()
    if truncate is not None:
        raw_tar = raw_tar[:truncate]
    tar_bytes = gzip.compress(raw_tar, mtime=0)
    asset_name = f"memreduct-zamak-{version}-x86_64.tar.gz"
    if checksum_override is not None:
        checksum = checksum_override
    else:
        line_name = checksum_name_override or asset_name
        digest = sha256_hex(tar_bytes)
        if checksum_format == "uppercase":
            checksum = f"{digest.upper()}  {line_name}\n".encode()
        elif checksum_format == "binary":
            checksum = f"{digest} *{line_name}\n".encode()
        elif checksum_format == "single-space":
            checksum = f"{digest} {line_name}\n".encode()
        elif checksum_format == "crlf":
            checksum = f"{digest}  {line_name}\r\n".encode()
        else:
            checksum = f"{digest}  {line_name}\n".encode()
    return tar_bytes, checksum, asset_name, gui


def compile_library(output, testing):
    libs = subprocess.run(
        ["pkg-config", "--libs", "gio-2.0"],
        check=True, capture_output=True, text=True,
    ).stdout.split()
    command = [
        "cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic",
        "-shared", "-fPIC",
    ]
    if testing:
        command.append("-DMR_UPDATE_INSTALL_TESTING")
    command.extend([
        str(UPDATE_SOURCE), str(INSTALL_SOURCE), *libs, "-pthread",
        "-o", str(output),
    ])
    subprocess.run(command, check=True, capture_output=True, text=True)


def bind_library(library, testing):
    i64 = ctypes.c_int64
    library.mr_update_install_start.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    library.mr_update_install_start.restype = i64
    for name in (
        "mr_update_install_status", "mr_update_install_error",
        "mr_update_install_backup_present",
    ):
        getattr(library, name).argtypes = []
        getattr(library, name).restype = i64
    for name in (
        "mr_update_install_installed_path", "mr_update_install_sha256",
    ):
        getattr(library, name).argtypes = []
        getattr(library, name).restype = ctypes.c_char_p
    if testing:
        for name in (
            "mr_update_install_test_reset",
            "mr_update_install_test_resolve_redirect",
        ):
            getattr(library, name).restype = i64
        library.mr_update_install_test_reset.argtypes = []
        library.mr_update_install_test_set_checksum_fetch.argtypes = [
            i64, ctypes.c_char_p]
        library.mr_update_install_test_set_checksum_fetch.restype = None
        library.mr_update_install_test_set_archive_fetch.argtypes = [
            i64, ctypes.c_void_p, ctypes.c_size_t]
        library.mr_update_install_test_set_archive_fetch.restype = None
        library.mr_update_install_test_set_install_root.argtypes = [
            ctypes.c_char_p]
        library.mr_update_install_test_set_install_root.restype = None
        library.mr_update_install_test_fail_after_backup.argtypes = [i64]
        library.mr_update_install_test_fail_after_backup.restype = None
        library.mr_update_install_test_resolve_redirect.argtypes = [
            ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t,
            ctypes.c_char_p, ctypes.c_size_t]
    return library


class UpdateInstallBridgeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        lib_path = pathlib.Path(cls.tmp.name) / "libupdate_install_test.so"
        compile_library(lib_path, testing=True)
        cls.lib = bind_library(ctypes.CDLL(str(lib_path)), testing=True)

    def setUp(self):
        self.assertTrue(self.lib.mr_update_install_test_reset())
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name) / "home"
        self.root.mkdir(mode=0o700)
        self.root.chmod(0o700)
        self.lib.mr_update_install_test_set_install_root(
            str(self.root).encode())

    def tearDown(self):
        self._wait_terminal()
        self.lib.mr_update_install_test_reset()

    def _wait_terminal(self, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = self.lib.mr_update_install_status()
            if status not in (
                STATUS_DOWNLOADING_CHECKSUM, STATUS_DOWNLOADING_ARCHIVE,
                STATUS_VERIFYING, STATUS_INSTALLING,
            ):
                return status
            time.sleep(0.005)
        self.fail("update install worker did not finish")

    def _set_archive(self, http_status, data):
        if data is None:
            self.lib.mr_update_install_test_set_archive_fetch(
                http_status, None, 0)
            return
        buffer = ctypes.create_string_buffer(data, len(data))
        self.lib.mr_update_install_test_set_archive_fetch(
            http_status, ctypes.cast(buffer, ctypes.c_void_p), len(data))

    def _start(self, version="0.4.0-beta.3", tag=None, current="0.4.0-beta.2"):
        return self.lib.mr_update_install_start(
            (tag if tag is not None else f"v{version}").encode(),
            current.encode())

    def _run(self, tar_bytes, checksum, version="0.4.0-beta.3", tag=None,
             current="0.4.0-beta.2"):
        self.lib.mr_update_install_test_set_checksum_fetch(200, checksum)
        self._set_archive(200, tar_bytes)
        self.assertEqual(self._start(version, tag, current), 1)
        return self._wait_terminal()

    def _path(self):
        return self.lib.mr_update_install_installed_path().decode()

    def _sha(self):
        return self.lib.mr_update_install_sha256().decode()

    def _assert_error(self, expected, expected_error):
        self.assertEqual(expected, STATUS_ERROR)
        self.assertEqual(self.lib.mr_update_install_error(), expected_error)
        self.assertEqual(self._path(), "")
        self.assertEqual(self._sha(), "")

    def test_fixture_installs_only_gui_binary_with_verified_hash(self):
        tar_bytes, checksum, _asset, gui = build_release()
        self.assertEqual(self._run(tar_bytes, checksum), STATUS_INSTALLED)
        self.assertEqual(self.lib.mr_update_install_error(), ERROR_NONE)
        target = self.root / ".local" / "bin" / "memreduct-zamak"
        self.assertEqual(self._path(), str(target))
        self.assertEqual(self._sha(), sha256_hex(gui))
        self.assertEqual(self.lib.mr_update_install_backup_present(), 0)
        self.assertTrue(target.is_file())
        self.assertFalse(target.is_symlink())
        self.assertEqual(target.read_bytes(), gui)
        self.assertEqual(target.stat().st_mode & 0o777, 0o755)
        entries = sorted(p.name for p in target.parent.iterdir())
        self.assertEqual(entries, ["memreduct-zamak"])

    def test_second_install_preserves_previous_binary_as_backup(self):
        first_tar, first_sum, _asset, first_gui = build_release(gui=b"old-gui")
        self.assertEqual(self._run(first_tar, first_sum), STATUS_INSTALLED)
        target = self.root / ".local" / "bin" / "memreduct-zamak"
        backup = self.root / ".local" / "bin" / "memreduct-zamak.backup"
        second_gui = b"new-gui-bytes"
        second_tar, second_sum, _asset, _gui = build_release(gui=second_gui)
        self.assertEqual(self._run(second_tar, second_sum), STATUS_INSTALLED)
        self.assertEqual(self.lib.mr_update_install_backup_present(), 1)
        self.assertEqual(target.read_bytes(), second_gui)
        self.assertEqual(backup.read_bytes(), first_gui)
        self.assertEqual(self._sha(), sha256_hex(second_gui))
        third_gui = b"third-gui-bytes"
        third_tar, third_sum, _asset, _gui = build_release(gui=third_gui)
        self.assertEqual(self._run(third_tar, third_sum), STATUS_INSTALLED)
        self.assertEqual(self.lib.mr_update_install_backup_present(), 1)
        self.assertEqual(target.read_bytes(), third_gui)
        self.assertEqual(backup.read_bytes(), second_gui)
        self.assertEqual(self._sha(), sha256_hex(third_gui))

    def test_failed_after_backup_restores_previous_binary(self):
        first_tar, first_sum, _asset, first_gui = build_release(gui=b"old-gui")
        self.assertEqual(self._run(first_tar, first_sum), STATUS_INSTALLED)
        target = self.root / ".local" / "bin" / "memreduct-zamak"
        backup = self.root / ".local" / "bin" / "memreduct-zamak.backup"
        second_tar, second_sum, _asset, _gui = build_release(gui=b"new-gui")
        self.lib.mr_update_install_test_fail_after_backup(1)
        self._assert_error(
            self._run(second_tar, second_sum), ERROR_IO)
        self.assertEqual(self.lib.mr_update_install_backup_present(), 0)
        self.assertEqual(target.read_bytes(), first_gui)
        self.assertFalse(backup.exists())
        self.assertEqual(
            sorted(p.name for p in target.parent.iterdir()),
            ["memreduct-zamak"])

    def test_checksum_accepts_uppercase_binary_crlf_and_single_space(self):
        for fmt in ("uppercase", "binary", "single-space", "crlf"):
            with self.subTest(fmt=fmt):
                tar_bytes, checksum, _asset, gui = build_release(
                    checksum_format=fmt)
                self.assertEqual(self._run(tar_bytes, checksum), STATUS_INSTALLED)
                self.assertEqual(self._sha(), sha256_hex(gui))

    def test_checksum_format_and_size_errors(self):
        tar_bytes, checksum, asset, _gui = build_release()
        digest = checksum.split()[0].decode()
        bad_bodies = {
            "wrong-name": f"{digest}  wrong-name.tar.gz\n".encode(),
            "short-hash": f"{digest[:-1]}  {asset}\n".encode(),
            "invalid-hex": f"{'z' * 64}  {asset}\n".encode(),
            "missing-separator": f"{digest}{asset}\n".encode(),
            "extra-line": checksum + checksum,
            "empty": b"\n",
            "bad-extra-line": checksum + b"not-a-digest\n",
        }
        for label, body in bad_bodies.items():
            with self.subTest(label=label):
                self.lib.mr_update_install_test_set_checksum_fetch(200, body)
                self._set_archive(200, tar_bytes)
                self.assertEqual(self._start(), 1)
                self._assert_error(self._wait_terminal(),
                                   ERROR_CHECKSUM_FORMAT)
                self.assertFalse((self.root / ".local").exists())
        self.lib.mr_update_install_test_set_checksum_fetch(
            200, b"a" * (MAX_CHECKSUM_BYTES + 1))
        self._set_archive(200, tar_bytes)
        self.assertEqual(self._start(), 1)
        self._assert_error(self._wait_terminal(), ERROR_TOO_LARGE)
        self.assertFalse((self.root / ".local").exists())

    def test_checksum_mismatch_discards_download(self):
        tar_bytes, checksum, _asset, _gui = build_release()
        other_tar, _other_sum, _asset, _gui = build_release(gui=b"different")
        self.lib.mr_update_install_test_set_checksum_fetch(200, checksum)
        self._set_archive(200, other_tar)
        self.assertEqual(self._start(), 1)
        self._assert_error(self._wait_terminal(), ERROR_CHECKSUM_MISMATCH)
        self.assertFalse((self.root / ".local").exists())

    def test_network_http_and_too_large_errors(self):
        tar_bytes, checksum, _asset, _gui = build_release()
        cases = [
            ("checksum-network", 0, checksum, 200, tar_bytes,
             ERROR_NETWORK),
            ("checksum-http", 404, checksum, 200, tar_bytes, ERROR_HTTP),
            ("archive-network", 200, checksum, 0, tar_bytes, ERROR_NETWORK),
            ("archive-http", 200, checksum, 500, tar_bytes, ERROR_HTTP),
        ]
        for label, checksum_status, checksum_body, archive_status, archive_body, expected in cases:
            with self.subTest(label=label):
                self.lib.mr_update_install_test_set_checksum_fetch(
                    checksum_status, checksum_body)
                self._set_archive(archive_status, archive_body)
                self.assertEqual(self._start(), 1)
                self._assert_error(self._wait_terminal(), expected)
                self.assertFalse((self.root / ".local").exists())
        self.lib.mr_update_install_test_set_checksum_fetch(200, checksum)
        self.lib.mr_update_install_test_set_archive_fetch(
            200, None, MAX_ARCHIVE_BYTES + 1)
        self.assertEqual(self._start(), 1)
        self._assert_error(self._wait_terminal(), ERROR_TOO_LARGE)
        self.assertFalse((self.root / ".local").exists())

    def test_archive_tar_and_manifest_validation_failures(self):
        cases = []
        garbage = b"not-a-gzip"
        garbage_sum = (
            f"{sha256_hex(garbage)}  "
            f"memreduct-zamak-0.4.0-beta.3-x86_64.tar.gz\n").encode()
        cases.append(("garbage-gzip", garbage, garbage_sum, ERROR_ARCHIVE))
        truncated_tar, truncated_sum, _asset, _gui = build_release(
            truncate=100)
        cases.append(("truncated-tar", truncated_tar, truncated_sum,
                      ERROR_ARCHIVE))
        for label, kwargs in (
            ("missing-gui", {"include_gui": False}),
            ("missing-manifest", {"include_manifest": False}),
            ("missing-sums", {"include_sums": False}),
            ("duplicate-gui", {"duplicate_gui": True}),
            ("wrong-root", {"root_name": "other-root/"}),
            ("path-traversal", {"extra_entries": (("../evil", b"x"),)}),
        ):
            tar_bytes, checksum, _asset, _gui = build_release(**kwargs)
            cases.append((label, tar_bytes, checksum, ERROR_ARCHIVE))
        for label, kwargs in (
            ("manifest-gui-mismatch", {"manifest_gui_hash": "0" * 64}),
            ("sums-gui-mismatch", {"sums_gui_hash": "1" * 64}),
            ("sums-manifest-mismatch", {"sums_manifest_hash": "2" * 64}),
        ):
            tar_bytes, checksum, _asset, _gui = build_release(**kwargs)
            cases.append((label, tar_bytes, checksum, ERROR_MANIFEST))
        # Rebuild a tar whose manifest content is malformed but self-consistent.
        malformed = b"not a valid manifest line\n"
        manifest_hash = sha256_hex(malformed)
        tar_buffer = io.BytesIO()
        with tarfile.open(fileobj=tar_buffer, mode="w",
                          format=tarfile.USTAR_FORMAT) as archive:
            root = "memreduct-zamak-0.4.0-beta.3-x86_64/"
            for name, data in (
                (GUI_NAME, b"gui"),
                (MANIFEST_NAME, malformed),
                (SUMS_NAME, (
                    f"{sha256_hex(b'gui')}  {GUI_NAME}\n"
                    f"{manifest_hash}  {MANIFEST_NAME}\n").encode()),
            ):
                info = tarfile.TarInfo(root + name)
                info.size = len(data)
                info.mode = 0o755 if name == GUI_NAME else 0o644
                archive.addfile(info, io.BytesIO(data))
        malformed_tar = gzip.compress(tar_buffer.getvalue(), mtime=0)
        malformed_sum = (
            f"{sha256_hex(malformed_tar)}  "
            f"memreduct-zamak-0.4.0-beta.3-x86_64.tar.gz\n").encode()
        cases.append(("malformed-manifest", malformed_tar, malformed_sum,
                      ERROR_MANIFEST))
        for label, tar_bytes, checksum, expected in cases:
            with self.subTest(label=label):
                self.assertTrue(self.lib.mr_update_install_test_reset())
                self.lib.mr_update_install_test_set_install_root(
                    str(self.root).encode())
                self.lib.mr_update_install_test_set_checksum_fetch(
                    200, checksum)
                self._set_archive(200, tar_bytes)
                self.assertEqual(self._start(), 1)
                self._assert_error(self._wait_terminal(), expected)
                self.assertFalse((self.root / ".local").exists())

    def test_existing_target_and_backup_safety_refusals(self):
        tar_bytes, checksum, _asset, _gui = build_release()
        bin_dir = self.root / ".local" / "bin"
        bin_dir.mkdir(parents=True, mode=0o755)
        bin_dir.chmod(0o755)
        victim = self.root / "victim"
        victim.write_bytes(b"victim-original")

        def run_case(label, setup, expected=ERROR_TARGET):
            with self.subTest(label=label):
                self.assertTrue(self.lib.mr_update_install_test_reset())
                self.lib.mr_update_install_test_set_install_root(
                    str(self.root).encode())
                for p in (bin_dir / "memreduct-zamak",
                          bin_dir / "memreduct-zamak.backup"):
                    if p.is_symlink() or p.exists():
                        p.unlink()
                setup()
                self.lib.mr_update_install_test_set_checksum_fetch(200, checksum)
                self._set_archive(200, tar_bytes)
                self.assertEqual(self._start(), 1)
                self._assert_error(self._wait_terminal(), expected)

        def symlink_target():
            (bin_dir / "memreduct-zamak").symlink_to(victim)

        run_case("target-symlink", symlink_target)
        self.assertTrue((bin_dir / "memreduct-zamak").is_symlink())
        self.assertEqual(victim.read_bytes(), b"victim-original")

        def symlink_backup():
            (bin_dir / "memreduct-zamak").write_bytes(b"old-gui")
            (bin_dir / "memreduct-zamak.backup").symlink_to(victim)

        run_case("backup-symlink", symlink_backup)
        self.assertEqual((bin_dir / "memreduct-zamak").read_bytes(), b"old-gui")
        self.assertTrue((bin_dir / "memreduct-zamak.backup").is_symlink())
        self.assertEqual(victim.read_bytes(), b"victim-original")

        def group_writable_target():
            (bin_dir / "memreduct-zamak").write_bytes(b"old-gui")
            (bin_dir / "memreduct-zamak").chmod(0o664)

        run_case("target-group-writable", group_writable_target)
        self.assertEqual((bin_dir / "memreduct-zamak").read_bytes(), b"old-gui")

        def directory_target():
            (bin_dir / "memreduct-zamak").mkdir()

        run_case("target-directory", directory_target)
        self.assertTrue((bin_dir / "memreduct-zamak").is_dir())

    def test_unsafe_install_roots_and_directories_refused(self):
        tar_bytes, checksum, _asset, _gui = build_release()
        victim_dir = pathlib.Path(self.temp.name) / "victim-dir"
        victim_dir.mkdir(mode=0o700)

        def run_with_root(label, root_value, expected=ERROR_TARGET,
                          prepare=None, cleanup=None):
            with self.subTest(label=label):
                self.assertTrue(self.lib.mr_update_install_test_reset())
                self.lib.mr_update_install_test_set_install_root(
                    str(root_value).encode() if isinstance(root_value, pathlib.Path)
                    else root_value.encode())
                if prepare is not None:
                    prepare()
                self.lib.mr_update_install_test_set_checksum_fetch(200, checksum)
                self._set_archive(200, tar_bytes)
                self.assertEqual(self._start(), 1)
                self._assert_error(self._wait_terminal(), expected)
                if cleanup is not None:
                    cleanup()

        link_root = pathlib.Path(self.temp.name) / "link-root"
        link_root.symlink_to(victim_dir)
        run_with_root("symlink-root", link_root)
        self.assertFalse((victim_dir / ".local").exists())

        run_with_root("relative-root", "relative/home")
        run_with_root("dotdot-root", "/tmp/../tmp/home")
        run_with_root("root-slash", "/")
        run_with_root("long-root", "/" + "a" * 5000)

        def group_writable_home():
            self.root.chmod(0o770)

        run_with_root("group-writable-home", self.root,
                      prepare=group_writable_home,
                      cleanup=lambda: self.root.chmod(0o700))
        self.assertFalse((self.root / ".local").exists())

        def local_symlink():
            (self.root / ".local").symlink_to(victim_dir)

        run_with_root("local-symlink", self.root, prepare=local_symlink)
        self.assertFalse((victim_dir / "bin").exists())
        (self.root / ".local").unlink()

        def local_is_file():
            (self.root / ".local").write_bytes(b"not-a-dir")

        run_with_root("local-is-file", self.root, prepare=local_is_file)
        (self.root / ".local").unlink()

        def bin_group_writable():
            (self.root / ".local" / "bin").mkdir(parents=True, mode=0o777)
            (self.root / ".local" / "bin").chmod(0o777)

        run_with_root("bin-group-writable", self.root,
                      prepare=bin_group_writable)
        self.assertFalse((self.root / ".local" / "bin" / "memreduct-zamak").exists())

    def test_start_validation_and_recovery_after_error(self):
        tar_bytes, checksum, _asset, _gui = build_release()
        self.lib.mr_update_install_test_set_checksum_fetch(200, checksum)
        self._set_archive(200, tar_bytes)
        for tag, current in (
            ("v0.4.0-beta.3", "not-a-version"),
            ("not-a-version", "0.4.0-beta.2"),
            ("v0.4.0-beta.2", "0.4.0-beta.2"),
            ("v0.4.0-beta.1", "0.4.0-beta.2"),
            ("v0.4.0-beta.3/../evil", "0.4.0-beta.2"),
            ("v0.4.0-beta.3%2f", "0.4.0-beta.2"),
            ("v0.4.0-beta.3\n", "0.4.0-beta.2"),
            ("", "0.4.0-beta.2"),
        ):
            with self.subTest(tag=tag, current=current):
                self.assertEqual(
                    self.lib.mr_update_install_start(tag.encode(),
                                                     current.encode()), -1)
        self.assertEqual(self.lib.mr_update_install_status(), STATUS_IDLE)
        self.assertFalse((self.root / ".local").exists())

        # A failed fetch is recoverable with a corrected fixture.
        self.lib.mr_update_install_test_set_checksum_fetch(500, checksum)
        self.assertEqual(self._start(), 1)
        self._assert_error(self._wait_terminal(), ERROR_HTTP)
        self.assertEqual(self._run(tar_bytes, checksum), STATUS_INSTALLED)

    def test_redirect_allowlist(self):
        i64 = ctypes.c_int64
        self.lib.mr_update_install_test_resolve_redirect.restype = i64
        host = ctypes.create_string_buffer(128)
        path = ctypes.create_string_buffer(2048)

        def resolve(location, host_buf=host, host_cap=128,
                    path_buf=path, path_cap=2048):
            return self.lib.mr_update_install_test_resolve_redirect(
                location.encode(), host_buf, host_cap, path_buf, path_cap)

        self.assertEqual(resolve(
            "https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/"
            "releases/download/v0.4.0-beta.3/"
            "memreduct-zamak-0.4.0-beta.3-x86_64.tar.gz"), 0)
        self.assertEqual(host.value, b"github.com")
        self.assertTrue(path.value.startswith(b"/MilchstraBe-Endless10/"))

        signed = (
            "https://release-assets.githubusercontent.com/"
            "github-production-release-asset/123456/abcdef?"
            "sp=r&sv=2024-11-05&sr=b&se=2027-01-02T00%3A00%3A00Z&"
            "sig=abc%2Fdef%3D")
        self.assertEqual(resolve(signed), 0)
        self.assertEqual(host.value,
                         b"release-assets.githubusercontent.com")
        self.assertEqual(path.value, signed.split(
            "release-assets.githubusercontent.com", 1)[1].encode())
        self.assertEqual(resolve("https://objects.githubusercontent.com/a/b"), 0)
        self.assertEqual(host.value, b"objects.githubusercontent.com")
        self.assertEqual(resolve("https://github.com"), 0)
        self.assertEqual(path.value, b"/")

        for bad in (
            "",
            "http://github.com/path",
            "https://evil.example/path",
            "https://github.com.evil.example/path",
            "https://evilgithub.com/path",
            "https://user@github.com/path",
            "https://github.com:443/path",
            "https://github.com/path#fragment",
            "https://github.com/path with space",
            "https://github.com/path\nX: y",
            "https://github.com?query=1",
            "https://github.com/" + "a" * 2100,
            "https://github.com/" + "a" * 3000,
            "relative/path",
        ):
            with self.subTest(bad=bad[:60]):
                self.assertEqual(resolve(bad), -1)
        self.assertEqual(resolve("https://github.com/a", host_buf=host,
                                 host_cap=8), -1)
        self.assertEqual(resolve("https://github.com/abc", path_buf=path,
                                 path_cap=4), -1)

    def test_no_temporary_files_left_on_error_or_success(self):
        tar_bytes, checksum, _asset, _gui = build_release()
        bad_sum = checksum.replace(checksum.split()[0], b"0" * 64, 1)
        self.lib.mr_update_install_test_set_checksum_fetch(200, bad_sum)
        self._set_archive(200, tar_bytes)
        self.assertEqual(self._start(), 1)
        self.assertEqual(self._wait_terminal(), STATUS_ERROR)
        self.assertFalse((self.root / ".local").exists())
        self.assertEqual(self._run(tar_bytes, checksum), STATUS_INSTALLED)
        bin_dir = self.root / ".local" / "bin"
        for entry in bin_dir.iterdir():
            self.assertNotIn(".tmp", entry.name)


class UpdateInstallProductionSurfaceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.lib_path = pathlib.Path(cls.tmp.name) / "libupdate_install_prod.so"
        compile_library(cls.lib_path, testing=False)
        cls.lib = bind_library(ctypes.CDLL(str(cls.lib_path)), testing=False)
        cls.symbols = subprocess.run(
            ["nm", "-D", "--defined-only", str(cls.lib_path)],
            check=True, capture_output=True, text=True,
        ).stdout

    def test_production_build_exposes_only_public_install_api(self):
        for name in (
            "mr_update_install_start",
            "mr_update_install_status",
            "mr_update_install_error",
            "mr_update_install_installed_path",
            "mr_update_install_sha256",
            "mr_update_install_backup_present",
        ):
            self.assertIn(name, self.symbols)
        self.assertNotIn("mr_update_install_test_", self.symbols)
        self.assertFalse(hasattr(self.lib, "mr_update_install_test_reset"))

    def test_production_source_has_no_shell_root_or_system_path_write(self):
        source = INSTALL_SOURCE.read_text()
        stripped = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
        stripped = re.sub(r"//[^\n]*", "", stripped)
        for forbidden in (
            "system(", "popen(", "fork(", "execl", "execv", "execve(",
            "posix_spawn", "pkexec", "sudo", "/usr/", "/etc/", "/var/",
        ):
            self.assertNotIn(forbidden, stripped, forbidden)
        for required in (
            "openat2", "O_NOFOLLOW", "RESOLVE_BENEATH", "renameat",
            "fsync", "memreduct-zamak.backup",
            "release-assets.githubusercontent.com",
            "g_zlib_decompressor_new", "mr_update_check_compare_versions",
        ):
            self.assertIn(required, source, required)
        header = INSTALL_HEADER.read_text()
        self.assertIn("#ifdef MR_UPDATE_INSTALL_TESTING", header)
        self.assertIn("mr_update_install_test_reset", header)
        self.assertIn("Zero production test hooks", header)
        self.assertIn("MR_UPDATE_INSTALL_TESTING", header)

    def test_zam_manifest_and_main_modal_wiring(self):
        self.assertIn('"native/update_install.c"', ZAM_TOML.read_text())
        main = MAIN_ZM.read_text()
        for required in (
            "extern fn mr_update_install_start(tag: &string, current_version: &string) -> i64",
            "extern fn mr_update_install_status() -> i64",
            "extern fn mr_update_install_error() -> i64",
            "extern fn mr_update_install_installed_path() -> string",
            "extern fn mr_update_install_sha256() -> string",
            "extern fn mr_update_install_backup_present() -> i64",
            "fn open_update_confirm(s: &mut MainWindow):",
            "fn close_update_modal(s: &mut MainWindow):",
            "fn move_update_focus(s: &mut MainWindow, direction: i64):",
            "fn start_update_install(s: &mut MainWindow):",
            "fn process_update_install(s: &mut MainWindow):",
            "fn draw_update_modal(",
            "fn update_panel(s: &MainWindow) -> ui.Rect:",
            "fn update_confirm_button(s: &MainWindow, index: i64) -> ui.Rect:",
            "fn update_close_button(s: &MainWindow) -> ui.Rect:",
            "fn update_recheck_button(s: &MainWindow) -> ui.Rect:",
            "if s.update_view == 1:",
            "if s.update_view == 2:",
            "if s.update_view != 0:\n        draw_update_modal(",
            "if update_install_busy(s):",
            "CI_EXIT blocked=update-install-running",
            "CI_WINDOW_CLOSE blocked=update-install-running",
            "process_update_install(s)",
        ):
            self.assertIn(required, main)
        self.assertIn(
            "elif target == 402.0:\n"
            "        s.popup = 0\n"
            "        s.menu = 0\n"
            "        if s.update_status == 3 and s.update_latest_tag != \"\":\n"
            "            open_update_confirm(s)\n"
            "        else:\n"
            "            start_update_check(s, true)", main)
        confirm = main.split("fn open_update_confirm", 1)[1].split(
            "fn close_update_modal", 1)[0]
        self.assertIn("s.update_focus = 2", confirm)
        self.assertIn("s.update_view = 1", confirm)
        self.assertIn("s.update_view = 2", confirm)
        install = main.split("fn start_update_install", 1)[1].split(
            "fn process_update_install", 1)[0]
        self.assertIn("if s.test_mode:", install)
        self.assertIn(
            "CI_UPDATE_INSTALL action=install started=false network=false install=false test_mode=true",
            install)
        self.assertIn("mr_update_install_start(s.update_latest_tag, UPDATE_CURRENT_VERSION)",
                      install)
        modal_draw = main.split("fn draw_update_modal", 1)[1].split(
            "fn xproc_bytes", 1)[0]
        self.assertIn("s.update_focus == 2", modal_draw)
        self.assertIn("Release page", modal_draw)
        self.assertIn("Check again", modal_draw)
        self.assertIn("memreduct-zamak.backup", modal_draw)
        self.assertIn("running copy and system package files were not replaced",
                      modal_draw)
        process = main.split("fn process_update_install", 1)[1].split(
            "fn start_update_check", 1)[0]
        self.assertIn("mr_update_install_installed_path()", process)
        self.assertIn("mr_update_install_sha256()", process)
        self.assertIn("mr_update_install_backup_present()", process)
        self.assertIn("auto_run=false", process)
        auto = main.split("fn process_update_check", 1)[1].split(
            "fn open_project_website", 1)[0]
        self.assertNotIn("mr_update_install_start", auto)
        self.assertNotIn("start_update_install", auto)
        self.assertNotIn("open_update_confirm", auto)
        self.assertIn("nothing was downloaded or installed automatically",
                      main)
        self.assertIn("未自动下载或安装", main)

    def test_docs_record_user_confirmed_install_and_keep_parity_open(self):
        changelog = CHANGELOG.read_text()
        self.assertIn("update_install", changelog)
        self.assertIn("user-level", changelog.lower())
        product = PRODUCT_STATUS.read_text()
        self.assertIn("native/update_install", product)
        self.assertIn("SHA-256", product)
        status = STATUS_DOC.read_text()
        self.assertIn("update_install", status)
        self.assertIn("NOT PASS", status)
        matrix = INTERACTION_MATRIX.read_text()
        self.assertIn("update_install", matrix)
        compat = LINUX_COMPAT.read_text()
        self.assertIn("update_install", compat)


if __name__ == "__main__":
    unittest.main()
