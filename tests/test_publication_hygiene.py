"""No tracked file may name an authoring-machine identifier.

The repository is public. Everything tracked must stay free of the local
account name and the local mount prefix of the machines this project was
written on. The match list is deliberately exact (known-bad strings, not a
generic /home scan) so synthetic fixture paths such as /home/alice inside
tests stay legal while real machine identifiers can never come back.

docs/DESENSITIZATION-CHECKLIST.md is the one exempted file: it is the
historical record of the placeholder replacements and must quote what was
replaced. Everything else fails this test.
"""
import pathlib
import re
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent

EXEMPT_PATHS = {
    "docs/DESENSITIZATION-CHECKLIST.md",
}

# Known-bad identifiers of the authoring machines. Placeholders like
# <admin-user>, <q16-audit-worktree> or /mnt/<mount> are fine: "<" and "-"
# do not match these literal patterns.
PATTERNS = (
    re.compile(r"arlune_innersea"),
    re.compile(r"/mnt/Server_"),
)


class PublicationHygieneTest(unittest.TestCase):
    def test_no_tracked_file_leaks_local_identifiers(self):
        tracked = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files", "-z"],
            check=True, capture_output=True).stdout.decode().split("\0")
        tracked = [name for name in tracked if name]
        self.assertTrue(tracked, "git ls-files returned nothing")
        offenders = []
        for name in tracked:
            if name in EXEMPT_PATHS:
                continue
            # A tracked file deleted from the work tree has no bytes to scan
            # here; git status reports it and CI scans the committed checkout.
            if not (ROOT / name).is_file():
                continue
            text = (ROOT / name).read_bytes().decode("utf-8", errors="replace")
            for pattern in PATTERNS:
                for match in pattern.finditer(text):
                    line = text.count("\n", 0, match.start()) + 1
                    offenders.append(f"{name}:{line}: {match.group(0)}")
        self.assertEqual(
            offenders, [],
            "authoring-machine identifiers leaked:\n" + "\n".join(offenders[:20]))

    def test_exempt_file_is_still_the_documented_checklist(self):
        # The exemption exists for the replacement record only; if the file
        # disappears the allowlist must shrink with it.
        self.assertTrue(
            (ROOT / "docs/DESENSITIZATION-CHECKLIST.md").is_file(),
            "exempted file missing; drop it from EXEMPT_PATHS")


if __name__ == "__main__":
    unittest.main()
