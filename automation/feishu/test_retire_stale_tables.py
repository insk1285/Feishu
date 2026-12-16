import os
import unittest
from unittest import mock

import retire_stale_tables as r


class FakeBase:
    def __init__(self):
        self.tables = {tid: name for tid, name in r.TABLES}
        self.tables["tblKeep123456"] = "Weekly Quote Review"
        self.dash = {did: name for did, name in r.DASHBOARDS[:2]}
        self.dash[r.OVERVIEW] = "Novogene 전체 현황"
        self.dash["blkDo2hZZajDNR87"] = r.MARK + "Novogene · Weekly Quote 그래프"
        self.blocks = {"chtSif": (r.MARK + "SIF 상태", "pie"),
                       "chtWeekly": (r.WEEKLY_CHART, "combo")}
        self.calls = []

    def __call__(self, *args):
        cmd = args[0]
        self.calls.append(args)
        val = dict(zip(args[1::2], args[2::2]))
        if cmd == "+table-list":
            return {"data": {"items": [{"table_id": i, "name": n} for i, n in self.tables.items()]}}
        if cmd == "+dashboard-list":
            return {"data": {"items": [{"dashboard_id": i, "name": n} for i, n in self.dash.items()]}}
        if cmd == "+dashboard-block-list":
            return {"data": {"items": [{"block_id": i, "name": n, "type": t}
                                       for i, (n, t) in self.blocks.items()]}}
        if cmd == "+record-list":
            return {"data": {"items": [{}, {}], "has_more": False}}
        if cmd == "+dashboard-block-get-data":
            return {"data": {"main_data": [1, 2, 3, 4, 5]}}
        if cmd == "+table-delete":
            del self.tables[val["--table-id"]]
        elif cmd == "+dashboard-delete":
            del self.dash[val["--dashboard-id"]]
        elif cmd == "+dashboard-block-delete":
            del self.blocks[val["--block-id"]]
        else:
            raise AssertionError(cmd)
        return {}


def run(base, mode):
    env = {"FEISHU_BASE_APP_TOKEN": r.BASE, "FEISHU_RETIRE_MODE": mode}
    with mock.patch.dict(os.environ, env), mock.patch.object(r, "cli", base):
        r.main()


class RetireStaleTablesTests(unittest.TestCase):
    def test_plan_writes_nothing(self):
        base = FakeBase()
        run(base, "plan")
        self.assertFalse([c for c in base.calls if c[0].endswith("delete")])

    def test_apply_deletes_only_allowlist(self):
        base = FakeBase()
        run(base, "apply")
        self.assertEqual(base.tables, {"tblKeep123456": "Weekly Quote Review"})
        self.assertEqual(base.dash, {r.OVERVIEW: "Novogene 전체 현황"})
        self.assertEqual(set(base.blocks), {"chtWeekly"})

    def test_apply_is_idempotent(self):
        base = FakeBase()
        run(base, "apply")
        run(base, "apply")

    def test_renamed_table_is_refused(self):
        base = FakeBase()
        base.tables["tblPr7ROGnmfWNI5"] = "Something Else"
        with self.assertRaisesRegex(RuntimeError, "TABLE_NAME_MISMATCH"):
            run(base, "apply")
        self.assertFalse([c for c in base.calls if c[0].endswith("delete")])

    def test_overview_must_keep_weekly_chart(self):
        base = FakeBase()
        del base.blocks["chtWeekly"]
        with self.assertRaisesRegex(RuntimeError, "WEEKLY_CHART"):
            run(base, "plan")

    def test_other_base_refused(self):
        with mock.patch.dict(os.environ, {"FEISHU_BASE_APP_TOKEN": "other"}):
            with self.assertRaisesRegex(RuntimeError, "OTHER_BASE"):
                r.main()


if __name__ == "__main__":
    unittest.main()
