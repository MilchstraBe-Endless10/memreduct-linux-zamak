"""Every path install-arch.sh writes must be removed by uninstall-arch.sh.

The two scripts are the supported Arch install/uninstall pair (PRD F-07). The
failure this test exists for is real and was shipped: install-arch.sh also
installs the Q18-F workingset helper to /usr/local/bin, and uninstall-arch.sh
did not list it, so a "successful" uninstall left a root-owned privileged
helper on the machine. A leftover root helper is not cosmetic -- it keeps an
action reachable after the user believes the product is gone.

The test reads both scripts with the same regexes the shell uses: install
targets are the absolute quoted paths in install-arch.sh (they appear either
as a *_target variable or as the second argument of install(1)), and removals
are the absolute paths in uninstall-arch.sh's rm lines. It asserts set
coverage, not line identity, so reordering the list stays legal.

User data is the other half of the contract: uninstall must NOT remove
~/.config/memreduct-zamak/preferences.conf. Removing the binary is the
product's job; deleting a user's chosen settings is not.
"""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
INSTALL = ROOT / "scripts" / "install-arch.sh"
UNINSTALL = ROOT / "scripts" / "uninstall-arch.sh"

# Absolute install targets are system paths under these prefixes. Nothing in
# install-arch.sh writes outside them (the scripts refuse to run as non-root
# for anything else), so the prefix filter also keeps /tmp staging paths out.
_SYSTEM_PREFIXES = ("/usr/", "/etc/", "/opt/", "/var/")
_QUOTED_ABS = re.compile(r"['\"](/[A-Za-z0-9_./-]+)['\"]")
# uninstall-arch.sh lists its paths unquoted (they contain no whitespace), so
# the removal parser needs the bare form as well.
_BARE_ABS = re.compile(r"(/(?:usr|etc|opt|var)/[A-Za-z0-9_./-]+)")


def _read(path):
    return path.read_text(encoding="utf-8")


def install_targets(text):
    targets = set()
    for match in _QUOTED_ABS.finditer(text):
        value = match.group(1)
        if value.startswith(_SYSTEM_PREFIXES):
            targets.add(value)
    return targets


def _logical_lines(text):
    """Join backslash continuations so a wrapped rm list is one command."""
    joined, pending = [], ""
    for line in text.splitlines():
        if line.rstrip().endswith("\\"):
            pending += line.rstrip()[:-1] + " "
            continue
        joined.append(pending + line)
        pending = ""
    if pending:
        joined.append(pending)
    return joined


def uninstall_removals(text):
    removals = set()
    for line in _logical_lines(text):
        stripped = line.strip()
        # Only rm(1) lines delete; echo/printf text and comments do not.
        if not stripped.startswith("rm -f"):
            continue
        for match in _QUOTED_ABS.finditer(stripped):
            removals.add(match.group(1))
        for match in _BARE_ABS.finditer(stripped):
            removals.add(match.group(1))
    return removals


class InstallUninstallParity(unittest.TestCase):
    def setUp(self):
        self.install_text = _read(INSTALL)
        self.uninstall_text = _read(UNINSTALL)

    def test_uninstall_covers_every_installed_path(self):
        installed = install_targets(self.install_text)
        removed = uninstall_removals(self.uninstall_text)
        self.assertTrue(installed, "no install targets parsed; the parser is broken")
        missing = sorted(installed - removed)
        self.assertEqual(
            missing,
            [],
            "uninstall-arch.sh does not remove: " + ", ".join(missing),
        )

    def test_workingset_helper_is_covered(self):
        # The regression this file exists for, named explicitly so a future
        # refactor cannot quietly drop it again.
        helper = "/usr/local/bin/memreduct-zamak-workingset-helper"
        self.assertIn(helper, install_targets(self.install_text))
        self.assertIn(helper, uninstall_removals(self.uninstall_text))

    def test_uninstall_keeps_user_preferences(self):
        # Product decision: uninstall removes the program, not the user's
        # chosen language/theme/auto settings. Wiping them is a separate,
        # explicitly requested action that this script must never take.
        for removal in uninstall_removals(self.uninstall_text):
            self.assertNotIn(
                "/.config",
                removal,
                "uninstall-arch.sh must not delete user configuration: " + removal,
            )
        self.assertNotIn("preferences.conf", self.uninstall_text)

    def test_no_duplicate_removals(self):
        lines = [l.strip() for l in self.uninstall_text.splitlines() if l.strip().startswith("rm -f")]
        paths = [m.group(1) for line in lines for m in _QUOTED_ABS.finditer(line)]
        self.assertEqual(sorted(paths), sorted(set(paths)), "duplicate path in uninstall list")


if __name__ == "__main__":
    unittest.main()
