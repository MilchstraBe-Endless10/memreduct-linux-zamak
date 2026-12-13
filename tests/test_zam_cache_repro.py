# SPDX-License-Identifier: GPL-3.0-or-later
"""Regression tests for the zam 0.2.0 native object-cache defect and the
scripts/zam-build.sh project-level workaround.

Defect (PR #24 evidence, Agent C round 2): zam 0.2.0 keys each native object
by the content of the .c file listed in zam.toml [native] sources and does not
track transitive #include changes. A change to a header or to a .c file that
only reaches the compiler through another .c's #include (gui_window.c via
gui_window_ci.c) is silently ignored: the stale object is reused and, in the
worst case, the link fails with an undefined reference.

The tests are nonprivileged, run entirely in temp directories, and skip when
zam or a C compiler is unavailable (e.g. the plain unittest stage of CI before
the Zamak install step). They never touch real memory, /proc/sys/vm, or any
privileged helper.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "zam-cache-repro"
ZAM_BUILD = REPO_ROOT / "scripts" / "zam-build.sh"


def _tool_available() -> bool:
    return all(shutil.which(t) for t in ("zam", "cc", "sha256sum"))


class ZamCacheReproTest(unittest.TestCase):
    def setUp(self):
        if not _tool_available():
            self.skipTest("zam/cc/sha256sum not on PATH (non-privileged toolchain test)")
        self.work = Path(tempfile.mkdtemp(prefix="zam-cache-repro-test."))
        self.addCleanup(shutil.rmtree, self.work, ignore_errors=True)

    def _copy_fixture(self):
        dest = self.work / "proj"
        shutil.copytree(FIXTURE, dest)
        # Drop evidence/script extras; only the zam project files are needed.
        for name in ("run_repro.sh", "evidence-zam-0.2.0.log", "README.md"):
            candidate = dest / name
            if candidate.exists():
                candidate.unlink()
        return dest

    def _run(self, cmd, cwd):
        env = dict(os.environ)
        # Each project copy gets its own cache dir via the wrapper; make the
        # plain-zam invocations deterministic too.
        env["ZAMAK_CACHE_DIR"] = str(cwd / ".zamcache")
        return subprocess.run(
            cmd, cwd=cwd, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, timeout=300,
        )

    def test_repro_script_documents_both_failure_modes(self):
        """run_repro.sh must reproduce stale-object reuse AND the link failure.

        If zam ever fixes the cache key upstream, this test fails on purpose:
        update run_repro.sh and this test together, and retire the workaround
        once the pinned zam version is >= the fix.
        """
        result = self._run(["bash", str(FIXTURE / "run_repro.sh")], cwd=self.work)
        self.assertEqual(
            result.returncode, 0,
            "repro script did not reproduce both defect stages:\n" + result.stdout[-4000:],
        )
        self.assertIn("STAGE 1 REPRODUCED", result.stdout)
        self.assertIn("STAGE 2 REPRODUCED", result.stdout)

    def test_zam_build_wrapper_rebuilds_after_deep_include_change(self):
        """scripts/zam-build.sh must rebuild and produce correct output when a
        transitively-included file changes (the gate's core guarantee).
        Since 9f1f1a7 the gate selectively invalidates the project-owned
        cache objects instead of wiping a fresh ZAMAK_CACHE_DIR wholesale."""
        proj = self._copy_fixture()
        out = self._run(["bash", str(ZAM_BUILD), str(proj)], cwd=proj)
        self.assertEqual(out.returncode, 0, out.stdout[-4000:])

        # Rewrite b.c (NOT listed in zam.toml; reached only via a.c's include).
        (proj / "native" / "b.c").write_text(
            "#include <stdint.h>\n\nint64_t f(void) { return 7; }\n"
            "int64_t g(void) { return 2; }\n"
        )
        out = self._run(["bash", str(ZAM_BUILD), str(proj)], cwd=proj)
        self.assertEqual(out.returncode, 0, out.stdout[-4000:])
        self.assertIn("invalidating project-owned cache objects", out.stdout)

        binary = sorted((proj / "build").glob("zam_cache_repro-*"))
        self.assertTrue(binary, "no GUI output binary after workaround rebuild")
        behavior = self._run([str(binary[-1])], cwd=proj)
        self.assertEqual(
            behavior.stdout[:1], "7",
            "binary still links the stale b.c after the workaround rebuild",
        )

    def test_zam_build_wrapper_reuses_unchanged_closure(self):
        """When nothing in the include closure changed, the gate must stay
        warm: it still runs zam build, but reuses the recorded success state
        instead of invalidating the native cache."""
        proj = self._copy_fixture()
        first = self._run(["bash", str(ZAM_BUILD), str(proj)], cwd=proj)
        self.assertEqual(first.returncode, 0, first.stdout[-4000:])
        second = self._run(["bash", str(ZAM_BUILD), str(proj)], cwd=proj)
        self.assertEqual(second.returncode, 0, second.stdout[-4000:])
        self.assertIn("native fingerprint unchanged and output verified",
                      second.stdout)
        self.assertIn("zam-build: OK (warm)", second.stdout)


if __name__ == "__main__":
    unittest.main()
