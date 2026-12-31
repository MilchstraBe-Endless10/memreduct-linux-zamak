"""R18 clean target preference: sparse schema-2 field and validation."""

import ctypes
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULTS = b'schema=1\nlanguage=zh-CN\ntheme=light\n'
COMMITTED_DURABLE = 0
INVALID_ARGUMENT = 6


def compile_store(output, test_root):
    subprocess.run([
        'cc', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror', '-pedantic',
        '-shared', '-fPIC', '-DMR_PREFERENCES_TESTING',
        f'-DMR_PREFERENCES_TEST_ROOT="{test_root}"',
        str(ROOT / 'native/preferences_store.c'), '-o', str(output),
    ], check=True, capture_output=True, text=True)


def bind(library):
    for name in ('mr_preferences_load', 'mr_preferences_clean_target_tenths',
                 'mr_preferences_set_clean_target_tenths',
                 'mr_preferences_values_known', 'mr_preferences_reset'):
        fn = getattr(library, name)
        fn.restype = ctypes.c_int64
    library.mr_preferences_set_clean_target_tenths.argtypes = [ctypes.c_int64]
    return library


class CleanTargetPreferenceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work = pathlib.Path(self.temp.name)
        self.root = self.work / 'config'
        self.root.mkdir(mode=0o700)
        self.root.chmod(0o700)
        lib_path = self.work / 'libpreferences.so'
        compile_store(lib_path, self.root)
        self.lib = bind(ctypes.CDLL(str(lib_path)))
        self.app = self.root / 'memreduct-zamak'
        self.config = self.app / 'preferences.conf'

    def test_default_is_sparse_36_bytes_and_zero_tenths(self):
        self.assertIn(self.lib.mr_preferences_load(), (0, 1))
        self.assertEqual(self.lib.mr_preferences_clean_target_tenths(), 0)
        self.assertFalse(self.config.exists())
        # Creating the file with the default value stays byte-identical to
        # schema 1 (36 bytes).
        self.assertEqual(self.lib.mr_preferences_set_clean_target_tenths(0), COMMITTED_DURABLE)
        self.assertEqual(self.config.read_bytes(), DEFAULTS)
        self.assertEqual(len(self.config.read_bytes()), 36)

    def test_set_persists_sparse_field_and_reset_returns_to_36_bytes(self):
        self.assertIn(self.lib.mr_preferences_load(), (0, 1))
        self.assertEqual(self.lib.mr_preferences_set_clean_target_tenths(90), COMMITTED_DURABLE)
        self.assertEqual(self.lib.mr_preferences_clean_target_tenths(), 90)
        self.assertEqual(self.config.read_bytes(),
                         b'schema=2\nlanguage=zh-CN\ntheme=light\nclean_target_tenths=90\n')
        # A fresh load in the same process keeps the value.
        self.assertEqual(self.lib.mr_preferences_load(), 1)
        self.assertEqual(self.lib.mr_preferences_clean_target_tenths(), 90)
        # Zero clears the extension and returns to the canonical 36 bytes.
        self.assertEqual(self.lib.mr_preferences_set_clean_target_tenths(0), COMMITTED_DURABLE)
        self.assertEqual(self.lib.mr_preferences_clean_target_tenths(), 0)
        self.assertEqual(self.config.read_bytes(), DEFAULTS)

    def test_range_validation_rejects_out_of_range_values(self):
        self.assertIn(self.lib.mr_preferences_load(), (0, 1))
        for bad in (1, 39, 161, -10):
            self.assertEqual(self.lib.mr_preferences_set_clean_target_tenths(bad),
                             INVALID_ARGUMENT, bad)
        self.assertFalse(self.config.exists())
        self.assertEqual(self.lib.mr_preferences_set_clean_target_tenths(40), COMMITTED_DURABLE)
        self.assertEqual(self.lib.mr_preferences_set_clean_target_tenths(160), COMMITTED_DURABLE)
        self.assertEqual(self.lib.mr_preferences_clean_target_tenths(), 160)

    def test_invalid_serialized_value_falls_back_to_default(self):
        self.app.mkdir(mode=0o700, exist_ok=True)
        self.app.chmod(0o700)
        self.config.write_bytes(
            b'schema=2\nlanguage=en\ntheme=light\nclean_target_tenths=999\n')
        self.config.chmod(0o600)
        self.assertEqual(self.lib.mr_preferences_load(), 1)
        self.assertEqual(self.lib.mr_preferences_clean_target_tenths(), 0)


if __name__ == '__main__':
    unittest.main()
