# SPDX-License-Identifier: GPL-3.0-or-later
"""R10-FINAL P0 regression tests for the unified build gate.

The upstream zam 0.2.0 native object cache keys each translation unit by the
top-level .c file's own bytes and ignores transitive #include changes. The
project-level gate (scripts/zam-build.sh) fingerprints the full include
closure and selectively invalidates project-owned objects. These tests pin the
behaviours the R10-FINAL release candidate depends on:

  * a deleted or renamed dependency (header or included .c) fails cleanly,
    leaves the previous binary/state intact, and recovers on restore;
  * a failed build leaves no project object or link result that a later build
    could reuse;
  * incremental and clean builds of the same sources agree on symbols and
    behaviour;
  * the production wrapper (native/gui_window_prod.c, which #includes
    native/gui_window.c) is recompiled when ONLY the included source changes,
    without touching the wrapper file, and the final binary carries the new
    symbol; restoring the included source invalidates the object again.

All tests are nonprivileged, run in temporary directories, and never touch
the real repository's sources or the user's global cache.
"""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "zam-cache-repro"
ZAM_BUILD = REPO_ROOT / "scripts" / "zam-build.sh"

PROJECT_NAME = "zam_cache_repro"
BASELINE_BEHAVIOR = ["1", "2"]


def _tool_available() -> bool:
    needed = ("zam", "cc", "python3", "pkg-config", "sha256sum", "flock", "awk", "sed", "nm")
    return all(shutil.which(t) for t in needed)


def _sha256(path) -> str:
    out = subprocess.run(
        ["sha256sum", str(path)], stdout=subprocess.PIPE, text=True, check=True
    )
    return out.stdout.split()[0]


def _nm_symbols(binary: Path) -> set:
    out = subprocess.run(
        ["nm", "-g", "--defined-only", str(binary)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=True,
    )
    symbols = set()
    for line in out.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 3:
            symbols.add(parts[2])
    return symbols


class BuildCacheTestBase(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        if not _tool_available():
            self.skipTest(
                "zam/cc/python3/pkg-config/sha256sum/flock/awk/sed/nm not all on PATH"
            )
        self.work = Path(tempfile.mkdtemp(prefix="r10-build-cache."))
        self.addCleanup(shutil.rmtree, self.work, ignore_errors=True)

    def _make_fixture(self, name="proj") -> Path:
        dest = self.work / name
        shutil.copytree(FIXTURE, dest)
        for extra in ("run_repro.sh", "evidence-zam-0.2.0.log", "README.md"):
            candidate = dest / extra
            if candidate.exists():
                candidate.unlink()
        return dest

    def _builder(self, proj: Path, env_extra=None) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["ZAMAK_CACHE_DIR"] = str(proj / "build" / ".zam-cache")
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            ["bash", str(ZAM_BUILD), str(proj)],
            cwd=proj, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, timeout=600,
        )

    def _state(self, proj: Path) -> dict:
        raw = (proj / "build" / ".zam-build-state").read_text()
        state = {}
        for line in raw.splitlines():
            key, _, value = line.partition("=")
            state[key] = value
        for field in ("fingerprint", "output", "output_sha256"):
            self.assertIn(field, state, f"state file missing {field}:\n{raw}")
        return state

    def _log(self, proj: Path) -> str:
        return (proj / "build" / ".zam-build-last.log").read_text()

    def _binary(self, proj: Path) -> Path:
        rel = self._state(proj)["output"]
        self.assertTrue(rel.startswith("./"), f"unexpected output field: {rel!r}")
        return proj / rel[2:]

    def _behavior(self, binary: Path) -> list:
        out = subprocess.run(
            [str(binary)], cwd=binary.parent.parent,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, timeout=60,
        )
        return [line for line in out.stdout.splitlines() if line]

    def _assert_success(self, result, ctx: str):
        self.assertEqual(
            result.returncode, 0,
            f"{ctx}: zam-build.sh failed:\n{result.stdout[-4000:]}",
        )

    def _object_lines(self, proj: Path):
        pairs = []
        for line in self._log(proj).splitlines():
            m = re.match(r"^OBJECT (MISS|HIT) [0-9a-f]+ (\S+)$", line)
            if m:
                pairs.append((m.group(1), m.group(2)))
        return pairs

    def _object_miss_native(self, proj: Path) -> list:
        return [src for kind, src in self._object_lines(proj)
                if kind == "MISS" and src.startswith("native/")]

    def _invalidated_count(self, result) -> int:
        m = re.search(r"(?:invalidated|cleaned) (\d+) cache files", result.stdout)
        return int(m.group(1)) if m else -1

    def _keymap_keys(self, proj: Path) -> set:
        path = proj / "build" / ".zam-cache-keymap"
        if not path.exists():
            return set()
        keys = set()
        for line in path.read_text().splitlines():
            parts = line.split()
            if parts:
                keys.add(parts[0])
        return keys

    def _cache_files(self, proj: Path):
        cache = proj / "build" / ".zam-cache"
        if not cache.is_dir():
            return []
        return sorted(p.name for p in cache.iterdir() if p.is_file())

    def _assert_no_project_objects(self, proj: Path, keys: set):
        cache = proj / "build" / ".zam-cache"
        if not cache.is_dir():
            return
        leftovers = []
        for name in os.listdir(cache):
            if name.endswith(".obj") or name.endswith(".obj.sha256"):
                key = name[:-4] if name.endswith(".obj") else name[:-len(".obj.sha256")]
                if any(key.startswith(k) for k in keys):
                    leftovers.append(name)
            if name.endswith(".exe") or name.endswith(".exe.sha256"):
                leftovers.append(name)
        self.assertEqual(leftovers, [], f"failed build left reusable cache files: {leftovers}")

    def _baseline(self, proj: Path):
        result = self._builder(proj)
        self._assert_success(result, "baseline build")
        self.assertEqual(self._behavior(self._binary(proj)), BASELINE_BEHAVIOR)
        return result


class TestDeletedAndRenamedDependencies(BuildCacheTestBase):
    def test_deleted_included_c_fails_cleanly_and_recovers(self):
        proj = self._make_fixture()
        self._baseline(proj)
        old_state = self._state(proj)
        old_binary = self._binary(proj)
        old_sha = _sha256(old_binary)
        keys = self._keymap_keys(proj)
        self.assertTrue(keys, "baseline keymap is empty")

        b_c = proj / "native" / "b.c"
        original = b_c.read_text()
        b_c.unlink()
        result = self._builder(proj)
        self.assertNotEqual(result.returncode, 0, "deleted dependency must fail the build")
        self.assertIn("FAILED", result.stdout)
        self.assertEqual(self._state(proj), old_state, "failed build changed success state")
        self.assertTrue(old_binary.is_file() and os.access(old_binary, os.X_OK))
        self.assertEqual(_sha256(old_binary), old_sha)
        self._assert_no_project_objects(proj, keys)
        self.assertEqual(list((proj / "build").glob(f"{PROJECT_NAME}-*.prev")), [])

        b_c.write_text(original)
        result = self._builder(proj)
        self._assert_success(result, "rebuild after restoring deleted dependency")
        self.assertIn("native/a.c", self._object_miss_native(proj))
        self.assertEqual(self._behavior(self._binary(proj)), BASELINE_BEHAVIOR)

    def test_deleted_header_fails_cleanly_and_recovers(self):
        proj = self._make_fixture()
        header = proj / "native" / "shared.h"
        header.write_text(
            "/* SPDX-License-Identifier: GPL-3.0-or-later */\n"
            "#define REPRO_H_VALUE 2\n"
        )
        b_c = proj / "native" / "b.c"
        b_c.write_text(
            "/* SPDX-License-Identifier: GPL-3.0-or-later */\n"
            "#include <stdint.h>\n"
            "#include \"shared.h\"\n\n"
            "int64_t f(void) { return 1; }\n"
            "int64_t g(void) { return REPRO_H_VALUE; }\n"
        )
        self._baseline(proj)
        old_state = self._state(proj)
        old_binary = self._binary(proj)
        old_sha = _sha256(old_binary)
        keys = self._keymap_keys(proj)

        original_header = header.read_text()
        header.unlink()
        result = self._builder(proj)
        self.assertNotEqual(result.returncode, 0, "deleted header must fail the build")
        self.assertEqual(self._state(proj), old_state)
        self.assertEqual(_sha256(old_binary), old_sha)
        self._assert_no_project_objects(proj, keys)

        header.write_text(original_header)
        result = self._builder(proj)
        self._assert_success(result, "rebuild after restoring deleted header")
        self.assertIn("native/a.c", self._object_miss_native(proj))
        self.assertEqual(self._behavior(self._binary(proj)), BASELINE_BEHAVIOR)

    def test_renamed_included_c_with_updated_include_rebuilds(self):
        proj = self._make_fixture()
        self._baseline(proj)
        old_state = self._state(proj)

        old_b = proj / "native" / "b.c"
        new_b = proj / "native" / "b_renamed.c"
        old_b.rename(new_b)
        a_c = proj / "native" / "a.c"
        a_c.write_text(a_c.read_text().replace('#include "b.c"', '#include "b_renamed.c"'))

        result = self._builder(proj)
        self._assert_success(result, "rebuild after renaming included .c")
        self.assertIn("native fingerprint changed", result.stdout)
        self.assertIn("native/a.c", self._object_miss_native(proj))
        self.assertNotEqual(old_state["fingerprint"], self._state(proj)["fingerprint"])
        self.assertEqual(self._behavior(self._binary(proj)), BASELINE_BEHAVIOR)

    def test_renamed_dependency_without_include_update_fails_then_recovers(self):
        proj = self._make_fixture()
        self._baseline(proj)
        old_state = self._state(proj)
        old_binary = self._binary(proj)
        old_sha = _sha256(old_binary)

        b_c = proj / "native" / "b.c"
        moved = proj / "native" / "b_moved.c"
        b_c.rename(moved)
        result = self._builder(proj)
        self.assertNotEqual(result.returncode, 0, "dangling include must fail the build")
        self.assertEqual(self._state(proj), old_state)
        self.assertEqual(_sha256(old_binary), old_sha)

        moved.rename(b_c)
        result = self._builder(proj)
        self._assert_success(result, "rebuild after restoring renamed dependency")
        self.assertEqual(self._behavior(self._binary(proj)), BASELINE_BEHAVIOR)


class TestFailedBuildCacheHygiene(BuildCacheTestBase):
    def test_failed_build_removes_project_objects_and_link_results(self):
        proj = self._make_fixture()
        self._baseline(proj)
        old_state = self._state(proj)
        old_binary = self._binary(proj)
        old_sha = _sha256(old_binary)
        keys = self._keymap_keys(proj)
        self.assertTrue(keys)

        c_c = proj / "native" / "c.c"
        original_c = c_c.read_text()
        c_c.write_text(original_c + "\nint64_t broken((\n")
        result = self._builder(proj)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self._state(proj), old_state)
        self.assertEqual(_sha256(old_binary), old_sha)
        self._assert_no_project_objects(proj, keys)
        self.assertEqual(list((proj / "build").glob(f"{PROJECT_NAME}-*.prev")), [])

        c_c.write_text(original_c)
        result = self._builder(proj)
        self._assert_success(result, "rebuild after repairing compile error")
        misses = self._object_miss_native(proj)
        self.assertIn("native/a.c", misses)
        self.assertIn("native/c.c", misses)
        self.assertEqual(self._behavior(self._binary(proj)), BASELINE_BEHAVIOR)

    def test_failed_build_leaves_no_new_cache_objects(self):
        proj = self._make_fixture()
        self._baseline(proj)
        before = set(self._cache_files(proj))
        keys = self._keymap_keys(proj)
        self.assertTrue(keys)
        c_c = proj / "native" / "c.c"
        original_c = c_c.read_text()
        c_c.write_text(original_c + "\nint64_t broken((\n")
        result = self._builder(proj)
        self.assertNotEqual(result.returncode, 0)
        after = set(self._cache_files(proj))
        new_files = sorted(after - before)
        self.assertEqual(new_files, [], f"failed build left new cache files: {new_files}")
        # The .zm module object (e.g. `main`) is content-keyed by zam and may
        # stay; project native objects and link results must be gone.
        self._assert_no_project_objects(proj, keys)
        self.assertEqual(
            [n for n in after if n.endswith((".exe", ".exe.sha256"))],
            [],
            "failed build left link results in the cache",
        )


class TestIncrementalCleanConsistency(BuildCacheTestBase):
    def test_incremental_and_clean_builds_agree_on_symbols_and_behavior(self):
        proj = self._make_fixture("incremental")
        self._baseline(proj)
        b_c = proj / "native" / "b.c"
        b_c.write_text(
            "/* SPDX-License-Identifier: GPL-3.0-or-later */\n"
            "#include <stdint.h>\n\n"
            "int64_t f(void) { return 3; }\n"
            "int64_t g(void) { return 2; }\n"
        )
        result = self._builder(proj)
        self._assert_success(result, "incremental rebuild")
        incremental_binary = self._binary(proj)
        incremental_behavior = self._behavior(incremental_binary)
        incremental_symbols = _nm_symbols(incremental_binary)
        self.assertEqual(incremental_behavior, ["3", "2"])

        clean = self._make_fixture("clean")
        (clean / "native" / "b.c").write_text(b_c.read_text())
        result = self._builder(clean)
        self._assert_success(result, "clean rebuild")
        clean_binary = self._binary(clean)
        self.assertEqual(self._behavior(clean_binary), incremental_behavior)
        self.assertEqual(_nm_symbols(clean_binary), incremental_symbols)


class TestProductionWrapperRegression(BuildCacheTestBase):
    """The P0 production-profile regression: gui_window_prod.c includes
    gui_window.c; editing ONLY gui_window.c must rebuild the production
    wrapper object and change the final binary, without touching the wrapper."""

    def _make_production_tree(self, name: str) -> Path:
        dest = self.work / name
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / "zam.toml", dest / "zam.toml")
        shutil.copytree(REPO_ROOT / "src", dest / "src")
        shutil.copytree(REPO_ROOT / "native", dest / "native")
        toml = dest / "zam.toml"
        text = toml.read_text()
        replacements = {
            '"native/gui_test.c"': '"native/gui_runtime_prod.c"',
            '"native/async_privileged.c"': '"native/async_privileged_production.c"',
            '"native/gui_window_ci.c"': '"native/gui_window_prod.c"',
        }
        for old, new in replacements.items():
            self.assertEqual(text.count(old), 1, f"expected exactly one {old} entry")
            text = text.replace(old, new)
        toml.write_text(text)
        return dest

    def test_production_wrapper_rebuilds_when_included_gui_window_changes(self):
        proj = self._make_production_tree("production")
        gui_window = proj / "native" / "gui_window.c"
        wrapper = proj / "native" / "gui_window_prod.c"
        original_gui_window = gui_window.read_text()
        wrapper_sha = _sha256(wrapper)

        result = self._builder(proj)
        self._assert_success(result, "baseline production build")
        binary = self._binary(proj)
        self.assertNotIn("mr_r10_cache_probe", _nm_symbols(binary))
        symbols = _nm_symbols(binary)
        for forbidden in ("mr_gui_test_", "mr_ci_emit", "mr_start_reclaim_mock"):
            self.assertFalse(
                any(s.startswith(forbidden) for s in symbols),
                f"test symbol {forbidden} leaked into production binary",
            )

        # Modify ONLY the included source; the wrapper file stays byte-identical.
        probe = "\nint mr_r10_cache_probe(void) { return 0x5A5A; }\n"
        gui_window.write_text(original_gui_window + probe)
        result = self._builder(proj)
        self._assert_success(result, "production rebuild after included source change")
        self.assertIn("native fingerprint changed", result.stdout)
        self.assertGreater(self._invalidated_count(result), 0)
        self.assertIn("native/gui_window_prod.c", self._object_miss_native(proj))
        self.assertEqual(_sha256(wrapper), wrapper_sha,
                         "the production wrapper file must not be edited")
        binary = self._binary(proj)
        self.assertIn("mr_r10_cache_probe", _nm_symbols(binary),
                      "production binary did not pick up the included-source change")
        # Vendor objects must survive a project-only edit (cache hit).
        vendor_hits = [src for kind, src in self._object_lines(proj)
                       if kind == "HIT" and not src.startswith("native/")]
        self.assertTrue(vendor_hits, "vendor objects were needlessly invalidated")

        # Restore the included source; the wrapper object must invalidate again.
        gui_window.write_text(original_gui_window)
        result = self._builder(proj)
        self._assert_success(result, "production rebuild after restoring included source")
        self.assertIn("native fingerprint changed", result.stdout)
        self.assertGreater(self._invalidated_count(result), 0)
        self.assertIn("native/gui_window_prod.c", self._object_miss_native(proj))
        self.assertEqual(_sha256(wrapper), wrapper_sha)
        binary = self._binary(proj)
        self.assertNotIn("mr_r10_cache_probe", _nm_symbols(binary),
                         "restored production binary still carries the probe symbol")


if __name__ == "__main__":
    unittest.main()
