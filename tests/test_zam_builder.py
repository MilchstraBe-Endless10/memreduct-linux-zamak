# SPDX-License-Identifier: GPL-3.0-or-later
"""Regression tests for scripts/zam-build.sh, the unified cache-correct build
gate (R6, coordinator commit 9f1f1a7).

scripts/zam-build.sh wraps `zam build .` with a correctness gate for zam
0.2.0's native object cache, which keys objects by the .c files listed in
zam.toml [native] sources and ignores transitive #include changes. The gate:

  1. fingerprints the full transitive include closure, effective include
     arguments, compiler identity, zam version, and the whole zam.toml;
  2. always runs `zam build .` (the fingerprint never replaces the build —
     .zm business code must recompile even when no C file changed);
  3. on any native-side change, selectively invalidates exactly the project-
     owned cache objects (via the key→source keymap mined from the previous
     build log) plus cached link results, leaving vendor/.zmo objects alone;
  4. verifies the produced binary and atomically records success state
     (build/.zam-build-state) under a flock; a failed build restores the
     previous good binary and never touches the recorded state.

Every scenario below first builds a clean baseline in its own temp-directory
copy of the zam-cache-repro fixture project, then mutates one thing and
asserts on the builder's real behavior: exit codes, state-file fields, the
last-build log (OBJECT MISS/HIT lines, OUTPUT lines), binary SHA-256, and —
decisively — what the rebuilt binary actually prints when executed.

The tests are nonprivileged, run entirely in temp directories, and always pin
ZAMAK_CACHE_DIR to the project-internal build/.zam-cache so the user's global
~/.cache is never read or written. They skip when zam or the build toolchain
is unavailable (e.g. the plain unittest stage of CI before the Zamak install
step). They never touch real memory, /proc/sys/vm, or any privileged helper.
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
OUTPUT_GLOB = f"{PROJECT_NAME}-*"
STATE_FIELDS = ("fingerprint", "output", "output_sha256")

# The fixture baseline prints, one ASCII digit per line, to fd 2:
#   emit(mr_repro_f())  -> b.c's f()  = 1
#   emit(mr_repro_c())  -> c.c's g()  = 2
BASELINE_BEHAVIOR = ["1", "2"]


def _tool_available() -> bool:
    needed = ("zam", "cc", "python3", "pkg-config", "sha256sum", "flock", "awk", "sed")
    return all(shutil.which(t) for t in needed)


def _sha256(path) -> str:
    out = subprocess.run(
        ["sha256sum", str(path)], stdout=subprocess.PIPE, text=True, check=True
    )
    return out.stdout.split()[0]


class ZamBuilderGateTest(unittest.TestCase):
    """8 required scenarios + concurrent smoke + upstream-defect control."""

    maxDiff = None

    def setUp(self):
        if not _tool_available():
            self.skipTest(
                "zam/cc/python3/pkg-config/sha256sum/flock/awk/sed not all on "
                "PATH (non-privileged toolchain test)"
            )
        self.work = Path(tempfile.mkdtemp(prefix="zam-builder-test."))
        self.addCleanup(shutil.rmtree, self.work, ignore_errors=True)

    # ── harness helpers ──────────────────────────────────────────────────

    def _make_proj(self) -> Path:
        """Fresh temp copy of the repro fixture as a standalone zam project."""
        dest = self.work / f"proj-{id(self)}-{len(self._testMethodName)}" / "proj"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(FIXTURE, dest)
        # Drop evidence/script extras; only the zam project files are needed.
        for name in ("run_repro.sh", "evidence-zam-0.2.0.log", "README.md"):
            candidate = dest / name
            if candidate.exists():
                candidate.unlink()
        return dest

    def _builder(self, proj: Path) -> subprocess.CompletedProcess:
        """Run scripts/zam-build.sh against the temp project."""
        env = dict(os.environ)
        # Always pin the cache inside the temp project: neither this test
        # process nor the builder may ever touch the user's global cache.
        env["ZAMAK_CACHE_DIR"] = str(proj / "build" / ".zam-cache")
        return subprocess.run(
            ["bash", str(ZAM_BUILD), str(proj)],
            cwd=proj, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, timeout=300,
        )

    def _state(self, proj: Path) -> dict:
        raw = (proj / "build" / ".zam-build-state").read_text()
        state = {}
        for line in raw.splitlines():
            key, _, value = line.partition("=")
            state[key] = value
        for field in STATE_FIELDS:
            self.assertIn(field, state, f"state file missing {field}:\n{raw}")
        return state

    def _log(self, proj: Path) -> str:
        return (proj / "build" / ".zam-build-last.log").read_text()

    def _binary(self, proj: Path) -> Path:
        """The builder's recorded, verified output binary."""
        rel = self._state(proj)["output"]
        self.assertTrue(rel.startswith("./"), f"unexpected output field: {rel!r}")
        binary = proj / rel[2:]
        return binary

    def _behavior(self, binary: Path) -> list:
        """Run the binary directly; return its emitted lines (fd 2, combined)."""
        out = subprocess.run(
            [str(binary)], cwd=binary.parent.parent.parent,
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
        """(kind, source) for every OBJECT MISS/HIT line of the last build."""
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
        m = re.search(r"invalidated (\d+) cache files", result.stdout)
        if not m:
            return -1  # no invalidation line at all
        return int(m.group(1))

    def _baseline(self, proj: Path) -> subprocess.CompletedProcess:
        """Build the untouched fixture copy once; every scenario starts here."""
        result = self._builder(proj)
        self._assert_success(result, "baseline build")
        self.assertEqual(self._behavior(self._binary(proj)), BASELINE_BEHAVIOR)
        return result


class TestScenario1IncludedCChange(ZamBuilderGateTest):
    def test_included_c_semantic_change_rebuilds_and_relays_new_behavior(self):
        """S1: b.c is only reachable through a.c's #include; editing it must
        change the fingerprint, invalidate cache objects, MISS on a.c, and
        produce a new binary whose execution prints f()=3."""
        proj = self._make_proj()
        self._baseline(proj)
        old_state = self._state(proj)

        (proj / "native" / "b.c").write_text(
            "/* SPDX-License-Identifier: GPL-3.0-or-later */\n"
            "#include <stdint.h>\n\n"
            "int64_t f(void) { return 3; }\n"   # semantic change: 1 -> 3
            "int64_t g(void) { return 2; }\n"
        )
        result = self._builder(proj)
        self._assert_success(result, "rebuild after b.c change")

        self.assertIn("native fingerprint changed", result.stdout)
        invalidated = self._invalidated_count(result)
        self.assertGreater(
            invalidated, 0,
            f"no cache objects invalidated:\n{result.stdout[-2000:]}",
        )
        self.assertIn("native/a.c", self._object_miss_native(proj),
                      "a.c's object must MISS after its included b.c changed")
        self.assertNotEqual(old_state["fingerprint"],
                            self._state(proj)["fingerprint"])

        binary = self._binary(proj)
        self.assertNotEqual(old_state["output_sha256"], _sha256(binary),
                            "binary sha unchanged after included-file edit")
        self.assertEqual(self._behavior(binary), ["3", "2"],
                         "new binary must execute the NEW b.c behavior f()=3")


class TestScenario2SymbolRename(ZamBuilderGateTest):
    def test_symbol_rename_with_second_consumer_links_and_runs(self):
        """S2: rename g->h in b.c and update c.c (the second consumer) to call
        h. Upstream zam 0.2.0 hard-fails here (undefined reference from the
        stale a.c object, fixture stage 2). The unified builder must link
        successfully and the binary must execute h's behavior."""
        proj = self._make_proj()
        self._baseline(proj)

        (proj / "native" / "b.c").write_text(
            "/* SPDX-License-Identifier: GPL-3.0-or-later */\n"
            "#include <stdint.h>\n\n"
            "int64_t f(void) { return 1; }\n"
            "int64_t h(void) { return 5; }\n"   # renamed, new value
        )
        (proj / "native" / "c.c").write_text(
            "/* SPDX-License-Identifier: GPL-3.0-or-later */\n"
            "#include <stdint.h>\n\n"
            "int64_t h(void);\n\n"
            "int64_t mr_repro_c(void) { return h(); }\n"
        )
        result = self._builder(proj)
        self._assert_success(result, "rebuild after g->h rename")
        combined = result.stdout + self._log(proj)
        self.assertNotIn("undefined reference", combined)
        binary = self._binary(proj)
        self.assertTrue(binary.is_file() and os.access(binary, os.X_OK))
        self.assertEqual(self._behavior(binary), ["1", "5"],
                         "binary must execute the renamed h() behavior")


class TestScenario3SharedHeaderChange(ZamBuilderGateTest):
    def test_shared_header_change_propagates_to_consumers(self):
        """S3: a shared header's macro drives b.c's value; editing ONLY the
        header (no .c top-level content changes) must change the fingerprint
        and rebuild so the binary reflects the new constant."""
        proj = self._make_proj()
        (proj / "native" / "shared.h").write_text(
            "/* SPDX-License-Identifier: GPL-3.0-or-later */\n"
            "#include <stdint.h>\n"
            "#define REPRO_H_VALUE 2\n"
        )
        (proj / "native" / "b.c").write_text(
            "/* SPDX-License-Identifier: GPL-3.0-or-later */\n"
            "#include <stdint.h>\n"
            "#include \"shared.h\"\n\n"
            "int64_t f(void) { return 1; }\n"
            "int64_t g(void) { return REPRO_H_VALUE; }\n"
        )
        self._baseline(proj)
        old_state = self._state(proj)

        header = proj / "native" / "shared.h"
        header.write_text(header.read_text().replace("REPRO_H_VALUE 2",
                                                     "REPRO_H_VALUE 7"))
        result = self._builder(proj)
        self._assert_success(result, "rebuild after header change")

        self.assertIn("native fingerprint changed", result.stdout)
        self.assertGreater(self._invalidated_count(result), 0)
        self.assertIn("native/a.c", self._object_miss_native(proj))
        self.assertNotEqual(old_state["fingerprint"],
                            self._state(proj)["fingerprint"])
        binary = self._binary(proj)
        self.assertNotEqual(old_state["output_sha256"], _sha256(binary))
        self.assertEqual(self._behavior(binary), ["1", "7"],
                         "binary must reflect the header's new constant")


class TestScenario4ZmChange(ZamBuilderGateTest):
    def test_zm_change_reruns_build_without_native_invalidation(self):
        """S4 (most important this round): with every C file untouched, a .zm
        business-code change must still really run zam build (never skipped
        by the fingerprint), succeed, and its new logic must appear in the
        executed binary — while the native object cache stays untouched
        (zero OBJECT MISS on native/ units; the main module recompiles)."""
        proj = self._make_proj()
        baseline = self._baseline(proj)
        old_state = self._state(proj)

        main_zm = proj / "src" / "main.zm"
        main_zm.write_text(
            main_zm.read_text()
            + "    mr_repro_emit(mr_repro_c())\n"  # extra emitted line
        )
        result = self._builder(proj)
        self._assert_success(result, "rebuild after .zm change")

        # The build was really executed, not fingerprint-skipped.
        self.assertIn("zam-build: running zam build (cache:", result.stdout)
        self.assertNotIn("reusing existing build output", result.stdout)
        self.assertIn("native fingerprint unchanged and output verified",
                      result.stdout)
        self.assertIn("zam-build: OK (warm)", result.stdout)
        self.assertEqual(self._invalidated_count(result), -1,
                         "native cache must not be invalidated on a .zm-only "
                         f"change:\n{result.stdout[-2000:]}")
        # zam build produced a real OUTPUT and recompiled main, hitting every
        # native/ unit (verified zam 0.2.0 behavior: OBJECT MISS <key> main).
        self.assertIn("OUTPUT ", self._log(proj))
        miss_native = self._object_miss_native(proj)
        self.assertEqual(miss_native, [],
                         f"native objects recompiled on .zm-only change: {miss_native}")
        self.assertIn("main", [src for kind, src in self._object_lines(proj)
                               if kind == "MISS"],
                      "the main module must recompile after main.zm changed")

        binary = self._binary(proj)
        self.assertNotEqual(old_state["output_sha256"], _sha256(binary),
                            "binary sha unchanged after .zm business-code edit")
        self.assertEqual(self._behavior(binary), ["1", "2", "2"],
                         "executed binary must show the new .zm output logic")


class TestScenario5ManifestChange(ZamBuilderGateTest):
    def test_manifest_sources_change_alters_fingerprint(self):
        """S5: changing zam.toml [native] sources (adding a source file) must
        change the recorded fingerprint in build/.zam-build-state."""
        proj = self._make_proj()
        self._baseline(proj)
        old_state = self._state(proj)

        (proj / "native" / "d.c").write_text(
            "/* SPDX-License-Identifier: GPL-3.0-or-later */\n"
            "#include <stdint.h>\n\n"
            "int64_t mr_repro_d(void) { return 9; }\n"
        )
        toml = proj / "zam.toml"
        toml.write_text(toml.read_text().replace(
            'sources = ["native/a.c", "native/c.c"]',
            'sources = ["native/a.c", "native/c.c", "native/d.c"]',
        ))
        result = self._builder(proj)
        self._assert_success(result, "rebuild after manifest change")

        self.assertNotEqual(old_state["fingerprint"],
                            self._state(proj)["fingerprint"],
                            "fingerprint must track the [native] sources list")
        keymap = (proj / "build" / ".zam-cache-keymap").read_text()
        self.assertIn(" native/d.c", keymap,
                      "keymap must map the newly listed source after success")


class TestScenario6FailedBuild(ZamBuilderGateTest):
    def test_failed_build_preserves_state_and_previous_binary(self):
        """S6: a compile error must exit non-zero, leave the recorded success
        state untouched, and leave the previous good binary in place,
        executable, and byte-identical; fixing the error then succeeds."""
        proj = self._make_proj()
        self._baseline(proj)
        old_state = self._state(proj)
        old_binary = self._binary(proj)
        old_sha = _sha256(old_binary)
        self.assertEqual(old_state["output_sha256"], old_sha)

        c_c = proj / "native" / "c.c"
        c_c.write_text(c_c.read_text() + "\nint64_t broken((\n")
        result = self._builder(proj)
        self.assertNotEqual(
            result.returncode, 0, "broken sources must fail the builder")
        self.assertIn("FAILED — previous output restored, success state untouched",
                      result.stdout)
        self.assertIn("error", self._log(proj),
                      "compiler/linker error should be visible for diagnosis")

        # State still records the LAST SUCCESS.
        state = self._state(proj)
        self.assertEqual(old_state["fingerprint"], state["fingerprint"],
                         "failed build must not update the fingerprint")
        self.assertEqual(old_state["output_sha256"], state["output_sha256"])
        # The old artifact is restored and usable.
        self.assertTrue(old_binary.is_file(), "previous binary lost on failure")
        self.assertTrue(os.access(old_binary, os.X_OK))
        self.assertEqual(old_sha, _sha256(old_binary),
                         "previous binary was modified by a failed build")
        residue = list((proj / "build").glob(f"{OUTPUT_GLOB}.prev"))
        self.assertEqual(residue, [], f"quarantine residue left: {residue}")

        # Repairing the error makes the next build succeed again.
        c_c.write_text(
            "/* SPDX-License-Identifier: GPL-3.0-or-later */\n"
            "#include <stdint.h>\n\n"
            "int64_t g(void);\n\n"
            "int64_t mr_repro_c(void) { return g(); }\n"
        )
        result = self._builder(proj)
        self._assert_success(result, "rebuild after repair")
        self.assertEqual(self._behavior(self._binary(proj)), BASELINE_BEHAVIOR)


class TestScenario7MissingOutput(ZamBuilderGateTest):
    def test_deleted_output_is_rebuilt(self):
        """S7: if the recorded output binary disappears, the next builder run
        must rebuild it: rc=0, executable binary present, and it runs."""
        proj = self._make_proj()
        self._baseline(proj)

        for binary in (proj / "build").glob(OUTPUT_GLOB):
            binary.unlink()
        result = self._builder(proj)
        self._assert_success(result, "rebuild after output deletion")

        self.assertIn("zam-build: running zam build (cache:", result.stdout)
        self.assertIn("OUTPUT ", self._log(proj))
        binary = self._binary(proj)
        self.assertTrue(binary.is_file() and os.access(binary, os.X_OK),
                        "rebuilt binary missing or not executable")
        self.assertEqual(self._state(proj)["output_sha256"], _sha256(binary))
        self.assertEqual(self._behavior(binary), BASELINE_BEHAVIOR)


class TestScenario8RepeatedBuilds(ZamBuilderGateTest):
    def test_repeated_builds_always_run_zam_and_stay_warm(self):
        """S8: two consecutive builds of identical sources must BOTH really
        run zam build (never fingerprint-skip), and the second must ride the
        warm cache: no invalidation and OBJECT HIT on the native units."""
        proj = self._make_proj()
        first = self._baseline(proj)
        self.assertIn("zam-build: running zam build (cache:", first.stdout)
        first_state = self._state(proj)

        second = self._builder(proj)
        self._assert_success(second, "second identical build")
        # Really ran zam build again — and did NOT skip via fingerprint.
        self.assertIn("zam-build: running zam build (cache:", second.stdout)
        self.assertNotIn("reusing existing build output", second.stdout)
        self.assertIn("native fingerprint unchanged and output verified",
                      second.stdout)
        self.assertIn("zam-build: OK (warm)", second.stdout)
        self.assertEqual(self._invalidated_count(second), -1,
                         "identical rebuild must not invalidate the cache")

        hits = [src for kind, src in self._object_lines(proj) if kind == "HIT"]
        self.assertIn("native/a.c", hits)
        self.assertIn("native/c.c", hits)
        self.assertIn("main", hits)
        self.assertEqual(self._state(proj)["output_sha256"],
                         first_state["output_sha256"])
        self.assertEqual(self._behavior(self._binary(proj)), BASELINE_BEHAVIOR)


class TestConcurrentBuilders(ZamBuilderGateTest):
    def test_concurrent_builders_serialize_to_valid_state(self):
        """Smoke: two builders racing from a cold start must both succeed
        (flock serializes state/cache mutation), leave an atomically valid
        state file, no .tmp/.prev residue, and a runnable binary."""
        proj = self._make_proj()
        env = dict(os.environ)
        env["ZAMAK_CACHE_DIR"] = str(proj / "build" / ".zam-cache")
        procs = [
            subprocess.Popen(
                ["bash", str(ZAM_BUILD), str(proj)],
                cwd=proj, env=env,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True,
            )
            for _ in range(2)
        ]
        outs = [p.communicate(timeout=300)[0] for p in procs]
        for rc, out in zip((p.returncode for p in procs), outs):
            self.assertEqual(rc, 0, f"concurrent builder failed:\n{out[-3000:]}")

        state = self._state(proj)  # parses => atomically written, not torn
        binary = self._binary(proj)
        self.assertTrue(binary.is_file() and os.access(binary, os.X_OK))
        self.assertEqual(state["output_sha256"], _sha256(binary))
        self.assertEqual(self._behavior(binary), BASELINE_BEHAVIOR)
        residue = sorted(
            p.name for p in (proj / "build").iterdir()
            if ".tmp." in p.name or p.name.endswith(".prev")
        )
        self.assertEqual(residue, [], f"temp/quarantine residue: {residue}")


class TestUpstreamDefectControl(ZamBuilderGateTest):
    def test_bare_zam_build_serves_stale_included_c(self):
        """Control (self-evidence): bare `zam build .` with a fresh cache
        reproduces the upstream defect this gate exists for — after b.c
        changes it reports OBJECT HIT for a.c and the binary still prints the
        OLD f()=1. If this ever fails, zam fixed its cache key upstream:
        retire the gate's rebuild branch together with the fixture."""
        proj = self._make_proj()
        env = dict(os.environ)
        env["ZAMAK_CACHE_DIR"] = str(self.work / ".bare-fresh-cache")
        out = subprocess.run(["zam", "build", "."], cwd=proj, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, timeout=300)
        self.assertEqual(out.returncode, 0, out.stdout[-4000:])

        (proj / "native" / "b.c").write_text(
            "#include <stdint.h>\n\n"
            "int64_t f(void) { return 3; }\n"
            "int64_t g(void) { return 2; }\n"
        )
        out = subprocess.run(["zam", "build", "."], cwd=proj, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, timeout=300)
        self.assertEqual(out.returncode, 0, out.stdout[-4000:])
        self.assertRegex(out.stdout, r"OBJECT HIT [0-9a-f]+ native/a\.c",
                         "expected the upstream stale-object defect")
        output = re.findall(r"^OUTPUT (\S+)$", out.stdout, re.M)[-1]
        binary = (proj / output[2:]) if output.startswith("./") else (proj / output)
        self.assertEqual(self._behavior(binary), ["1", "2"],
                         "bare zam still links the OLD b.c: defect reproduced")


if __name__ == "__main__":
    unittest.main()
