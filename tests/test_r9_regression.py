"""R9 Agent E: deterministic-logic tests for the regression framework."""
import importlib.util
import os
import unittest


def load():
    spec = importlib.util.spec_from_file_location(
        "r9reg", os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "scripts", "r9_effect_regression.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class RegressionLogicTest(unittest.TestCase):
    def test_framework_loads_with_mechanisms(self):
        m = load()
        self.assertIn("--mechanism", open(m.__file__).read())

    def test_bootstrap_ci_utility_available(self):
        m = load()
        lo, hi = m.bootstrap_ci([1.0, 2.0, 3.0])
        self.assertLessEqual(lo, hi)


if __name__ == "__main__":
    unittest.main()
