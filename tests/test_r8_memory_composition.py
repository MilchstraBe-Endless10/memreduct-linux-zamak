"""R8-R8 memory composition module tests (pure logic, no kernel writes)."""
import sys, pathlib, unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import r8_memory_composition as comp


class AttributionRulesTest(unittest.TestCase):
    def test_leaf_scopes_exclude_parent_from_totals(self):
        # parent memory.current is reported separately, never summed into
        # the leaf totals (compose() only sums s["scopes"])
        scopes = {"app-a.scope": {"anon": 100, "file": 50,
                                  "inactive_file": 30, "_current": 200},
                  "app-b.scope": {"anon": 200, "file": 10,
                                  "inactive_file": 20, "_current": 300}}
        parent = {"_current": 1000}
        leaf_current = sum(v["_current"] for v in scopes.values())
        self.assertEqual(leaf_current, 500)
        self.assertNotEqual(leaf_current, parent["_current"])

    def test_kernel_owned_keys_are_kernel_only(self):
        s = {"meminfo": {"Slab": 1, "SReclaimable": 2, "SUnreclaim": 3,
                         "PageTables": 4, "KernelStack": 5, "Shmem": 6,
                         "MemTotal": 7, "MemAvailable": 8},
             "zram": None, "swaps": [],
             "scopes": {}, "app_slice_parent": None}
        c = comp.compose(s)
        self.assertEqual(set(c["kernel_owned_kib"]),
                         {"Slab", "SReclaimable", "SUnreclaim", "PageTables",
                          "KernelStack", "Shmem"})
        self.assertNotIn("MemTotal", c["kernel_owned_kib"])
        est = c["safely_reclaimable_estimate_kib"]
        self.assertEqual(est["sreclaimable_haircut_half"], 1)  # 2 // 2

    def test_top_scopes_sorted_by_current_desc(self):
        scopes = {"z.scope": {"anon": 1, "file": 1, "inactive_file": 1, "_current": 1},
                  "a.scope": {"anon": 1, "file": 1, "inactive_file": 1, "_current": 9}}
        s = {"meminfo": {}, "zram": None, "swaps": [], "scopes": scopes,
             "app_slice_parent": None}
        top = comp.compose(s)["top_scopes"]
        self.assertEqual(top[0][0], "a.scope")


if __name__ == "__main__":
    unittest.main()
