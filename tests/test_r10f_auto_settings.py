"""R10-F: the five auto-rule knobs (settings IDs 160-164) ride slots 7..11.

Covers exactly what the settings UI wires up in main.zm (persist_auto_* ->
mr_preferences_set_auto_*): round-trip durability across a fresh library,
sparse serialization (lines only when != default), out-of-range rejection,
the interval_enable=0 "uncheck" erasure, and reset-to-default. Everything is
rooted in a TemporaryDirectory; no kernel or privileged operation is touched.
"""
import ctypes
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULTS = b'schema=1\nlanguage=zh-CN\ntheme=light\n'

COMMITTED_DURABLE = 0
INVALID_ARGUMENT = 6
STAGE_COMPLETE = 14
ERROR_NONE = 0

# (getter, expected value) and (setter, store slot) pairs mirror
# preferences_store.c:1862-1900 and the main.zm persist_auto_* functions.
GETTERS = (
    ('mr_preferences_auto_hysteresis', 12),
    ('mr_preferences_auto_interval_enable', 1),
    ('mr_preferences_auto_interval_min', 45),
    ('mr_preferences_auto_psi_guard_centi', 5500),
    ('mr_preferences_auto_mechanism_mask', 3),
)
SETTERS = (
    ('mr_preferences_set_auto_hysteresis', 7),
    ('mr_preferences_set_auto_interval_enable', 8),
    ('mr_preferences_set_auto_interval_min', 9),
    ('mr_preferences_set_auto_psi_guard_centi', 10),
    ('mr_preferences_set_auto_mechanism_mask', 11),
)
DEFAULTS_KNOBS = (10, 0, 30, 4000, 1)

# Non-canonical payload after setting all five knobs away from default.
EXPECTED_EXTENDED = (
    b'schema=2\nlanguage=zh-CN\ntheme=light\n'
    b'auto_hysteresis=12\n'
    b'auto_interval_enable=1\n'
    b'auto_interval_min=45\n'
    b'auto_psi_guard_centi=5500\n'
    b'auto_mechanism_mask=3\n'
)


def compile_store(output, test_root):
    subprocess.run(
        ['cc', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror', '-pedantic',
         '-shared', '-fPIC',
         '-DMR_PREFERENCES_TESTING', f'-DMR_PREFERENCES_TEST_ROOT="{test_root}"',
         str(ROOT / 'native/preferences_store.c'), '-o', str(output)],
        check=True, capture_output=True, text=True)


def bind_api(library):
    for name, _ in GETTERS:
        getattr(library, name).restype = ctypes.c_int64
    for name, _ in SETTERS:
        function = getattr(library, name)
        function.restype = ctypes.c_int64
        function.argtypes = [ctypes.c_int64]
    for name in ('mr_preferences_load', 'mr_preferences_reset',
                 'mr_preferences_last_stage', 'mr_preferences_last_error'):
        getattr(library, name).restype = ctypes.c_int64
    return library


class TestAutoRuleKnobs(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work = pathlib.Path(self.temp.name)
        self.root = self.work / 'config'
        self.root.mkdir(mode=0o700)
        self.root.chmod(0o700)
        self.app = self.root / 'memreduct-zamak'
        self.config = self.app / 'preferences.conf'

    def make_config(self, contents=DEFAULTS):
        self.app.mkdir(mode=0o700, exist_ok=True)
        self.app.chmod(0o700)
        self.config.write_bytes(contents)
        self.config.chmod(0o600)

    def build_lib(self):
        path = self.work / 'libprefs.so'
        compile_store(path, self.root)
        return bind_api(ctypes.CDLL(str(path)))

    def set_all(self, lib):
        values = (12, 1, 45, 5500, 3)
        for (setter, _), value in zip(SETTERS, values):
            function = getattr(lib, setter)
            result = function(value)
            self.assertEqual(result, COMMITTED_DURABLE, (setter, value))
            self.assertEqual(lib.mr_preferences_last_stage(), STAGE_COMPLETE)
            self.assertEqual(lib.mr_preferences_last_error(), ERROR_NONE)

    def test_defaults_before_any_load(self):
        """The store's initial state carries the upstream defaults."""
        lib = self.build_lib()
        for (getter, _), expected in zip(GETTERS, DEFAULTS_KNOBS):
            self.assertEqual(getattr(lib, getter)(), expected, getter)

    def test_round_trip_persists_non_default_values(self):
        """Set all five knobs; they commit durably and serialize sparsely."""
        self.make_config()
        lib = self.build_lib()
        self.assertEqual(lib.mr_preferences_load(), 1)  # VALID
        self.set_all(lib)
        for (getter, expected) in GETTERS:
            self.assertEqual(getattr(lib, getter)(), expected, getter)
        self.assertEqual(self.config.read_bytes(), EXPECTED_EXTENDED)

    def test_fresh_library_reads_back_what_was_persisted(self):
        """A brand-new .so (fresh process state) reloads the five lines."""
        self.make_config()
        lib = self.build_lib()
        self.assertEqual(lib.mr_preferences_load(), 1)
        self.set_all(lib)

        fresh = self.work / 'libprefs-fresh.so'
        compile_store(fresh, self.root)
        fresh_lib = bind_api(ctypes.CDLL(str(fresh)))
        self.assertEqual(fresh_lib.mr_preferences_load(), 1)
        for (getter, expected) in GETTERS:
            self.assertEqual(getattr(fresh_lib, getter)(), expected, getter)

    def test_out_of_range_values_are_rejected_without_writing(self):
        """Boundary violations return INVALID_ARGUMENT and leave the file alone."""
        self.make_config()
        lib = self.build_lib()
        self.assertEqual(lib.mr_preferences_load(), 1)
        violations = [
            ('mr_preferences_set_auto_hysteresis', 4),
            ('mr_preferences_set_auto_hysteresis', 21),
            ('mr_preferences_set_auto_interval_enable', 2),
            ('mr_preferences_set_auto_interval_min', 4),
            ('mr_preferences_set_auto_interval_min', 1441),
            ('mr_preferences_set_auto_psi_guard_centi', 0),
            ('mr_preferences_set_auto_psi_guard_centi', 10001),
            ('mr_preferences_set_auto_mechanism_mask', 0),
            ('mr_preferences_set_auto_mechanism_mask', 16),
        ]
        for setter, value in violations:
            with self.subTest(setter=setter, value=value):
                self.assertEqual(getattr(lib, setter)(value), INVALID_ARGUMENT)
                self.assertEqual(self.config.read_bytes(), DEFAULTS)

    def test_interval_enable_uncheck_erases_the_line(self):
        """Writing interval_enable=0 (the default) removes the 1 line again."""
        self.make_config()
        lib = self.build_lib()
        self.assertEqual(lib.mr_preferences_load(), 1)
        self.assertEqual(lib.mr_preferences_set_auto_interval_enable(1),
                         COMMITTED_DURABLE)
        self.assertIn(b'auto_interval_enable=1\n', self.config.read_bytes())
        self.assertEqual(lib.mr_preferences_set_auto_interval_enable(0),
                         COMMITTED_DURABLE)
        self.assertEqual(lib.mr_preferences_auto_interval_enable(), 0)
        self.assertEqual(self.config.read_bytes(), DEFAULTS)

    def test_reset_restores_defaults_and_shrinks_file(self):
        """After a reset the knobs and the file go back to the default shape."""
        self.make_config()
        lib = self.build_lib()
        self.assertEqual(lib.mr_preferences_load(), 1)
        self.set_all(lib)
        self.assertEqual(self.config.read_bytes(), EXPECTED_EXTENDED)
        lib.mr_preferences_reset()
        for (getter, _), expected in zip(GETTERS, DEFAULTS_KNOBS):
            self.assertEqual(getattr(lib, getter)(), expected, getter)
        self.assertEqual(self.config.read_bytes(), DEFAULTS)

    def test_ui_cycle_values_persist_and_reload(self):
        """The values the settings UI cycles to (15/1/60/5000/3) round-trip
        through the same store and are read back by a fresh library."""
        self.make_config()
        lib = self.build_lib()
        self.assertEqual(lib.mr_preferences_load(), 1)
        ui_values = (15, 1, 60, 5000, 3)
        for (setter, _), value in zip(SETTERS, ui_values):
            self.assertEqual(getattr(lib, setter)(value), COMMITTED_DURABLE)
        expected = (
            b'schema=2\nlanguage=zh-CN\ntheme=light\n'
            b'auto_hysteresis=15\n'
            b'auto_interval_enable=1\n'
            b'auto_interval_min=60\n'
            b'auto_psi_guard_centi=5000\n'
            b'auto_mechanism_mask=3\n'
        )
        self.assertEqual(self.config.read_bytes(), expected)

        fresh = self.work / 'libprefs-ui-fresh.so'
        compile_store(fresh, self.root)
        fresh_lib = bind_api(ctypes.CDLL(str(fresh)))
        self.assertEqual(fresh_lib.mr_preferences_load(), 1)
        for (getter, _), value in zip(GETTERS, ui_values):
            self.assertEqual(getattr(fresh_lib, getter)(), value, getter)


if __name__ == '__main__':
    unittest.main()