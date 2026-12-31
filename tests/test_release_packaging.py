"""Release packaging stays bound to the accepted production-release profile.

The release PKGBUILD installs prebuilt artifacts from the release tarball; it
must not drift from the installer's production-release target list, and it
must keep the installed bytes identical to the accepted artifacts (no strip).
The packaging script must stay syntax-clean and the release inputs must exist.
"""
import pathlib
import re
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
INSTALL = ROOT / "scripts" / "install-arch.sh"
PACKAGE_SCRIPT = ROOT / "scripts" / "package-release.sh"
PKGBUILD_RELEASE = ROOT / "packaging" / "PKGBUILD.release"
INSTALL_DOC = ROOT / "packaging" / "RELEASE-INSTALL.md"
RELEASE_READY = ROOT / "docs" / "RELEASE-READY.md"
VERSION = "0.3.0-beta.1"
TARBALL = f"memreduct-zamak-{VERSION}-x86_64.tar.gz"


def _release_targets():
    """The six targets the installer writes in --production-release mode."""
    text = INSTALL.read_text(encoding="utf-8")
    start = text.index("plan_add /usr/bin/memreduct-zamak")
    end = text.index("if ((have_xproc)); then", start)
    return re.findall(r"^plan_add (/\S+) (\d+) ", text[start:end], re.MULTILINE)


class ReleasePackagingTest(unittest.TestCase):
    def test_release_inputs_exist(self):
        for path in (
            PACKAGE_SCRIPT,
            PKGBUILD_RELEASE,
            INSTALL_DOC,
            RELEASE_READY,
            ROOT / "docs" / "release-notes" / f"v{VERSION}.zh-CN.md",
            ROOT / "docs" / "release-notes" / f"v{VERSION}.en.md",
        ):
            self.assertTrue(path.is_file(), f"missing release input: {path}")

    def test_package_script_is_syntax_clean(self):
        result = subprocess.run(["bash", "-n", str(PACKAGE_SCRIPT)],
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_pkgbuild_release_pins_the_tarball_and_installs_the_release_targets(self):
        text = PKGBUILD_RELEASE.read_text(encoding="utf-8")
        self.assertIn("pkgver=0.3.0beta1", text)
        self.assertIn(TARBALL, text)
        self.assertRegex(text, r"sha256sums=\('[0-9a-f]{64}'\)")
        self.assertIn("!strip", text,
                      "release PKGBUILD must not strip: installed bytes must equal the accepted artifacts")
        self.assertNotIn("SKIP", text,
                         "release PKGBUILD must pin the tarball checksum")
        targets = _release_targets()
        self.assertEqual(len(targets), 6, f"unexpected release target count: {targets}")
        joined = re.sub(r"\\\n\s*", " ", text)
        for path, mode in targets:
            self.assertIn(path, text, f"release PKGBUILD does not install {path}")
            self.assertRegex(joined, rf"install -Dm0?{mode}\b[^\n]*{re.escape(path)}",
                             f"release PKGBUILD install mode for {path} differs from {mode}")

    def test_release_notes_name_the_version_and_limitations(self):
        for name in (f"v{VERSION}.zh-CN.md", f"v{VERSION}.en.md"):
            text = (ROOT / "docs" / "release-notes" / name).read_text(encoding="utf-8")
            self.assertIn(VERSION, text)
            self.assertIn("3.5.2", text)
            self.assertRegex(text, r"(?i)pagout|PAGEOUT")
            self.assertRegex(text, r"(?i)MemAvailable")
            self.assertNotRegex(text, r"一键释放\s*\d+\s*GB|free\s+\d+\s*GB\s+in\s+one\s+click")


if __name__ == "__main__":
    unittest.main()
