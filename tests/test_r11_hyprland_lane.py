"""R11: regression for the p3a-recovery-gui-hyprland.sh app-pid resolution race.

The lane launches the CI binary through env/stdbuf and resolves the real app
process from $!. The old inline version raced: ps could read "stdbuf" before
exec, pgrep -P found no child yet, and `[[ -n "$resolved" ]] && app_pid=...`
returned 1 under `set -e`, killing the lane before it typed a single key.

This test extracts resolve_app_pid() from the real script and drives it under
`set -euo pipefail` with fake ps/pgrep tools that reproduce the race.
"""
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
LANE = ROOT / "scripts/ci/p3a-recovery-gui-hyprland.sh"


def _extract_function(text, name):
    start = text.index(f"{name}() {{")
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    raise AssertionError(f"unterminated function {name}")


class HyprlandLanePidResolutionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="r11-lane-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.state = self.tmp / "state"
        self.state.mkdir()
        self.function = _extract_function(LANE.read_text(), "resolve_app_pid")
        self.script = self.tmp / "drive.sh"
        self.script.write_text(
            "set -euo pipefail\n"
            + self.function + "\n"
            "app_pid=100\n"
            "resolve_app_pid\n"
            "printf '%s\\n' \"$app_pid\"\n"
        )
        self.env = dict(os.environ)
        self.env["PATH"] = str(self.bin) + os.pathsep + self.env["PATH"]
        self.env["FAKE_STATE"] = str(self.state)

    def _write_tool(self, name, body):
        path = self.bin / name
        path.write_text("#!/usr/bin/env bash\n" + body)
        path.chmod(0o755)

    def _run(self):
        return subprocess.run(["bash", str(self.script)], capture_output=True,
                              text=True, timeout=30, env=self.env)

    def test_race_ps_reads_stdbuf_before_exec_then_app(self):
        counter = self.state / "ps-count"
        self._write_tool("ps", f'''
n=$(cat "{counter}" 2>/dev/null || echo 0)
n=$((n + 1))
echo "$n" > "{counter}"
if (( n <= 2 )); then echo "stdbuf"; else echo "memreduct-zamak"; fi
''')
        self._write_tool("pgrep", "exit 1\n")
        r = self._run()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "100")

    def test_child_process_is_resolved(self):
        self._write_tool("ps", '''
if [[ "$*" == *" -p 100"* ]]; then echo "stdbuf"; else echo "memreduct-zamak"; fi
''')
        self._write_tool("pgrep", "echo 4242\n")
        r = self._run()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "4242")

    def test_unresolvable_process_fails_instead_of_silently_continuing(self):
        self._write_tool("ps", "echo stdbuf\n")
        self._write_tool("pgrep", "exit 1\n")
        r = self._run()
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "")

    def test_lane_no_longer_uses_set_e_unsafe_and_pattern(self):
        text = LANE.read_text()
        self.assertNotIn('[[ -n "$resolved" ]] && app_pid="$resolved"', text)
        self.assertIn("resolve_app_pid || {", text)


if __name__ == "__main__":
    unittest.main()
