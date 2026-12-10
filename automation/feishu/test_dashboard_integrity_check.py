#!/usr/bin/env python3
"""The integrity check is read-only and compares like with like."""
import unittest
from unittest import mock

import dashboard_integrity_check as d
import native_dashboard_cli as m


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        d.results.clear()

    def test_same_config_ignores_list_wrapped_select_values_and_order(self):
        want = dict(m.UNPAID_BLOCKS[0][2])
        stored = dict(want, filter={"conjunction": "and", "conditions": [
            dict(c, value=[c["value"]]) for c in reversed(want["filter"]["conditions"])]})
        self.assertTrue(d.same_config(stored, want))
        stored["filter"]["conditions"].pop()
        self.assertFalse(d.same_config(stored, want))

    def test_structure_flags_missing_duplicate_and_unmanaged(self):
        rows = [{"name": n, "type": k, "block_id": "cht" + str(i)} for i, (n, k, _) in enumerate(m.PROJECT_PAGE_BLOCKS)]
        d.structure("project", rows, m.PROJECT_PAGE_BLOCKS)
        self.assertEqual(d.results[-1], ("project_structure", True))
        d.structure("project", rows + [{"name": "[삭제 예정] SIF 상태", "type": "pie", "block_id": "chtOld"}],
                    m.PROJECT_PAGE_BLOCKS)
        self.assertTrue(d.results[-1][1])
        d.structure("project", rows[1:] + [{"name": "foreign", "type": "bar", "block_id": "chtX"}],
                    m.PROJECT_PAGE_BLOCKS)
        self.assertFalse(d.results[-1][1])

    def test_only_read_operations(self):
        ops = set()
        def cli(*args):
            ops.add(args[0])
            if args[0] == "+dashboard-list":
                return {"items": [{"dashboard_id": "blkO", "name": m.TITLE},
                                  {"dashboard_id": "blkP", "name": m.PROJECT_PAGE_TITLE}]}
            if args[0] == "+dashboard-block-list":
                spec = m.MAIN_BLOCKS if args[args.index("--dashboard-id") + 1] == "blkO" else m.PROJECT_PAGE_BLOCKS
                return {"items": [{"name": n, "type": k, "block_id": "cht" + n} for n, k, _ in spec]}
            if args[0] == "+dashboard-block-get":
                return {"block": {"data_config": {}}}
            if args[0] == "+dashboard-block-get-data":
                return {"data": {"dimensions": [], "measures": [{"alias": "a"}], "main_data": [{"a": {"value": 1}}]}}
            raise AssertionError(args[0])
        with mock.patch.dict(d.os.environ, {"FEISHU_BASE_APP_TOKEN": m.BASE}), \
             mock.patch.object(d, "cli", side_effect=cli), self.assertRaises(SystemExit):
            d.main()
        self.assertEqual(ops, {"+dashboard-list", "+dashboard-block-list", "+dashboard-block-get",
                               "+dashboard-block-get-data"})


if __name__ == "__main__":
    unittest.main()
