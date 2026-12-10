import os
import unittest
from unittest import mock

import retire_superseded_dashboard_widgets as m


def fresh():
    dash = {d: n for d, n in m.MARK_DASHBOARDS}
    dash[m.PROJECT_DASHBOARD] = "Novogene 프로젝트 운영 대시보드"
    return {"dash": dash, "pie": "SIF 상태"}


class MarkTest(unittest.TestCase):
    def fake(self, state):
        def cli(*args):
            op = args[0]
            if op == "+dashboard-list":
                return {"items": [{"dashboard_id": d, "name": n} for d, n in state["dash"].items()]}
            if op == "+dashboard-block-list":
                return {"items": [{"block_id": "chtSif", "name": state["pie"], "type": "pie"},
                                  {"block_id": "chtKeep", "name": "전체 프로젝트", "type": "statistics"}]}
            if op == "+dashboard-block-update":
                self.assertEqual(args[args.index("--block-id") + 1], "chtSif")
                state["pie"] = args[args.index("--name") + 1]
                return {}
            if op == "+dashboard-update":
                d = args[args.index("--dashboard-id") + 1]
                self.assertIn(d, [x for x, _ in m.MARK_DASHBOARDS])
                state["dash"][d] = args[args.index("--name") + 1]
                return {}
            raise AssertionError("unexpected " + op)
        return cli

    def test_mark_renames_only_listed_items_and_is_idempotent(self):
        state = fresh()
        with mock.patch.object(m, "cli", side_effect=self.fake(state)):
            m.mark()
            self.assertEqual(state["pie"], "[삭제 예정] SIF 상태")
            for d, n in m.MARK_DASHBOARDS:
                self.assertEqual(state["dash"][d], m.MARK_PREFIX + n)
            self.assertEqual(state["dash"][m.PROJECT_DASHBOARD], "Novogene 프로젝트 운영 대시보드")
            m.mark()

    def test_two_kept_pages_are_never_marked(self):
        ids = [d for d, _ in m.MARK_DASHBOARDS]
        self.assertNotIn(m.PROJECT_DASHBOARD, ids)
        self.assertNotIn("blkUqfJ4pYjT8wYx", ids)  # Novogene 프로젝트 관리

    def test_mark_refuses_unexpected_dashboard_name(self):
        state = fresh()
        state["dash"][m.OVERVIEW_DASHBOARD] = "다른 이름"
        with mock.patch.object(m, "cli", side_effect=self.fake(state)):
            with self.assertRaisesRegex(RuntimeError, "MARK_DASHBOARD_NAME_UNEXPECTED"):
                m.mark()

    def test_mode_mark_never_deletes(self):
        state = fresh()
        with mock.patch.dict(os.environ, {"FEISHU_BASE_APP_TOKEN": m.BASE, "FEISHU_RETIRE_MODE": "mark"}), \
             mock.patch.object(m, "cli", side_effect=self.fake(state)) as call:
            m.main()
        self.assertNotIn("+dashboard-block-delete", [c.args[0] for c in call.call_args_list])

    def test_inventory_is_read_only(self):
        state = fresh()
        with mock.patch.dict(os.environ, {"FEISHU_BASE_APP_TOKEN": m.BASE, "FEISHU_RETIRE_MODE": "inventory"}), \
             mock.patch.object(m, "cli", side_effect=self.fake(state)) as call:
            m.main()
        ops = {c.args[0] for c in call.call_args_list}
        self.assertEqual(ops, {"+dashboard-list", "+dashboard-block-list"})


if __name__ == "__main__":
    unittest.main()
