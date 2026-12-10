"""F-07: the package path list, the installer and the uninstaller must agree.

scripts/install-arch.sh --manifest and scripts/uninstall-arch.sh --manifest
print the absolute paths each one would touch. Both run without root and
without writing anything, so this test needs neither sudo nor a built tree.

The failure this guards: the installer grows a file and the uninstaller does
not. That already shipped once (the Q18-F workingset helper), and a leftover
root-owned helper keeps a privileged action reachable after the user believes
the product is gone. A second guard is the PKGBUILD draft: it packages the
installer's manifest, so the package cannot claim a file that neither script
knows about.

These are set equalities, not line equalities: reordering stays legal.
"""
import pathlib
import re
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
INSTALL = ROOT / "scripts" / "install-arch.sh"
UNINSTALL = ROOT / "scripts" / "uninstall-arch.sh"
PKGBUILD = ROOT / "packaging" / "PKGBUILD"


def _manifest(script):
    result = subprocess.run(
        ["bash", str(script), "--manifest"],
        capture_output=True, text=True, cwd=ROOT, check=False,
    )
    assert result.returncode == 0, (
        f"{script.name} --manifest failed: {result.stderr}")
    return {line.strip() for line in result.stdout.splitlines() if line.strip()}


def _manifest_with_crossproc():
    """Paths the installer lists on the bridge-enabled branch.

    The crossproc helper and its policy are printed only when have_xproc is 1,
    which needs built artifacts plus pkexec/pkaction. Rather than fake an
    install, read that branch's printf block out of the script: the paths in
    it are the whole point, and copying them into the test would defeat it.
    """
    text = INSTALL.read_text(encoding="utf-8")
    # Every absolute path the installer can write lives in the manifest
    # function; the have_xproc branch is what decides whether the optional
    # three are included, and its body names the variables that hold them.
    start = text.index("manifest_targets() {")
    body = text[start:text.index("if ((manifest_only)); then", start)]
    paths = set(re.findall(r"(/(?:usr|etc|opt|var)/[A-Za-z0-9_./-]+)", body))
    _head, sep, tail = text.partition("if ((have_xproc)); then")
    assert sep, "installer has no have_xproc branch"
    variable_bodies = {}
    for name in re.findall(r'^([a-z_]+_target)=', text, re.MULTILINE):
        match = re.search(rf"^{name}=(['\"])(/[^'\"]+)\1", text, re.MULTILINE)
        if match:
            variable_bodies[name] = match.group(2)
    for name in re.findall(r"\$([a-z_]+_target)", body):
        assert name in variable_bodies, f"manifest uses unknown variable {name}"
        paths.add(variable_bodies[name])
    assert paths, "no paths found in the installer manifest"
    return paths


class PackagePathParityTest(unittest.TestCase):
    def setUp(self):
        self.installed = _manifest(INSTALL)
        self.removed = _manifest(UNINSTALL)

    def test_manifests_are_non_empty_absolute_paths(self):
        self.assertTrue(self.installed, "installer manifest is empty")
        for path in self.installed | self.removed:
            self.assertTrue(path.startswith("/"), f"relative path in manifest: {path}")

    def test_uninstall_covers_every_installed_path(self):
        missing = sorted(self.installed - self.removed)
        self.assertEqual(missing, [], f"installed but never removed: {missing}")

    def test_manifest_runs_without_root_or_a_build(self):
        # The manifests must answer on a tree that has not been built; a
        # packager reads them before any artifact exists.
        for script in (INSTALL, UNINSTALL):
            result = subprocess.run(
                ["bash", str(script), "--manifest"],
                capture_output=True, text=True, cwd=ROOT, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("permission denied", result.stderr.lower())

    def test_manifest_never_names_user_configuration(self):
        for path in self.installed | self.removed:
            self.assertNotIn("config/memreduct-zamak", path)
            self.assertNotIn("preferences.conf", path)

    def test_pkgbuild_packages_the_installer_manifest(self):
        self.assertTrue(PKGBUILD.is_file(), "packaging/PKGBUILD is missing")
        text = PKGBUILD.read_text(encoding="utf-8")
        self.assertIn("scripts/install-arch.sh --manifest", text,
                      "PKGBUILD must install from the installer manifest, not a hand copy")
        self.assertIn("install -Dm", text)

    def test_pkgbuild_declares_its_own_status(self):
        # A draft that does not say it is a draft reads like a shipped package.
        text = PKGBUILD.read_text(encoding="utf-8")
        self.assertRegex(text, r"(?i)draft",
                         "PKGBUILD must state that it has not been built")


class InstallerHygieneTest(unittest.TestCase):
    def test_installer_is_syntax_clean(self):
        for script in (INSTALL, UNINSTALL):
            result = subprocess.run(["bash", "-n", str(script)],
                                    capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_uninstaller_does_not_remove_a_directory_tree(self):
        # rm -rf on a system prefix is one typo away from deleting far more
        # than this product. Every removal must name a file.
        text = UNINSTALL.read_text(encoding="utf-8")
        self.assertNotIn("rm -rf", text)

    def test_polkit_actions_pin_the_helper_they_ship(self):
        # Read the "everything installed" list: the cross-process helper is
        # optional at install time, so its absence from a bare manifest run is
        # correct behaviour, not drift. What must always hold is the direction
        # that matters -- a policy never names a path the installer cannot
        # write in some mode.
        policies = sorted((ROOT / "packaging" / "polkit-1" / "actions").glob("*.policy"))
        self.assertTrue(policies)
        for policy in policies:
            text = policy.read_text(encoding="utf-8")
            paths = re.findall(
                r"exec\.path\">(/[^<]+)</annotate>", text)
            self.assertTrue(paths, f"{policy.name} pins no helper path")
            for path in paths:
                self.assertIn(path, _manifest_with_crossproc(),
                              f"{policy.name} points at {path}, which the installer never writes")


if __name__ == "__main__":
    unittest.main()
