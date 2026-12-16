"""Smoke test for the container benchmark, independent of the C++ toolchain."""
import types
import unittest
from pathlib import Path
import importlib.util


spec = importlib.util.spec_from_file_location("containers", Path(__file__).with_name("containers.py"))
containers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(containers)


class List(list):
    pass


class Dict(dict):
    pass


class BadList(List):
    def pop(self):
        return super().pop(0)


def run(l=List):
    demo = types.SimpleNamespace(__name__="demo", List=l, Dict=Dict)
    return containers.benchmark(demo, 128, 7, 42)


class TestBench(unittest.TestCase):
    def test_standard(self):
        result = run()
        self.assertEqual(len(result["cases"]), 11)
        for row in result["cases"]:
            pairs = row["samples"]
            self.assertEqual(len(pairs), 7)
            self.assertEqual(sum(first for first, x, y in pairs), 3)
            self.assertEqual(row["ratio"], sorted(y/x for first, x, y in pairs)[3])
            self.assertEqual(row["passed"], row["ratio"] < 1.30)
            self.assertLessEqual(row["p10"], row["ratio"])
            self.assertLessEqual(row["ratio"], row["p90"])

    def test_wrong_order_is_rejected(self):
        with self.assertRaises(AssertionError):
            run(BadList)

    def test_alias_is_rejected(self):
        with self.assertRaises(ValueError):
            run(list)


if __name__ == "__main__":
    unittest.main()
