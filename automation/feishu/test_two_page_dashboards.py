#!/usr/bin/env python3
"""Two-page apply: moved widgets leave the overview only after the project page has them."""
import os
import unittest
from unittest import mock

import native_dashboard_cli as m


class FakeFeishu:
    def __init__(self, project_page_exists=False, fail_create=None):
        self.pages = {"blkOverview": m.LEGACY_TITLE}
        if project_page_exists:
            self.pages["blkProject"] = m.PROJECT_PAGE_TITLE
        self.blocks = {"blkOverview": [], "blkProject": []}
        self.fail_create = fail_create
        self.deleted = []
        self.content_updates = []
        n = 0
        for name, kind, _ in [*m.MAIN_BLOCKS, *[(x, k, c) for x, k, c in m.PROJECT_PAGE_BLOCKS
                                                if x in m.PROJECT_PAGE_NAMES]]:
            n += 1
            self.blocks["blkOverview"].append(
                {"name": name, "type": kind, "block_id": "cht" + str(n), "position": {"x": 0, "y": 100 + n, "w": 1, "h": 1}})
        self.blocks["blkOverview"].append(
            {"name": "[삭제 예정] SIF 상태", "type": "pie", "block_id": "chtOld", "position": {"x": 0, "y": 99, "w": 1, "h": 1}})
        self.n = n

    def cli(self, *args):
        op = args[0]
        val = lambda k: args[args.index(k) + 1]
        if op == "+dashboard-list":
            return {"items": [{"dashboard_id": d, "name": t} for d, t in self.pages.items()]}
        if op == "+dashboard-update":
            self.pages[val("--dashboard-id")] = val("--name")
            return {}
        if op == "+dashboard-create":
            self.pages["blkProject"] = val("--name")
            return {"dashboard": {"dashboard_id": "blkProject", "name": val("--name")}}
        if op == "+dashboard-block-list":
            return {"items": [dict(b) for b in self.blocks[val("--dashboard-id")]]}
        if op == "+dashboard-block-create":
            if self.fail_create and val("--name") == self.fail_create:
                raise RuntimeError("FEISHU_CLI_COMMAND_FAILED_+dashboard-block-create")
            self.n += 1
            self.blocks[val("--dashboard-id")].append(
                {"name": val("--name"), "type": val("--type"), "block_id": "cht" + str(self.n),
                 "position": {"x": 0, "y": 100 + self.n, "w": 1, "h": 1}})
            return {}
        if op == "+dashboard-block-update":
            if "--data-config" in args:
                self.content_updates.append(val("--block-id"))
            if "--position" in args:
                import json
                for b in self.blocks[val("--dashboard-id")]:
                    if b["block_id"] == val("--block-id"):
                        b["position"] = json.loads(val("--position"))
            return {}
        raise AssertionError(op)

    def delete(self, page, block):
        self.deleted.append((page, block))
        self.blocks[page] = [b for b in self.blocks[page] if b["block_id"] != block]


def run(fake):
    env = {"FEISHU_BASE_APP_TOKEN": m.BASE, "FEISHU_DASHBOARD_MODE": "apply"}
    with mock.patch.dict(os.environ, env), \
         mock.patch.object(m, "cli", side_effect=fake.cli), \
         mock.patch.object(m, "delete_dashboard_block", side_effect=fake.delete), \
         mock.patch.object(m, "live_quote_preflight"), \
         mock.patch.object(m, "read_sfdc_source_notice", return_value="as-of"):
        m.main()


class TwoPageTests(unittest.TestCase):
    def test_creates_project_page_moves_widgets_and_keeps_unmanaged(self):
        fake = FakeFeishu()
        run(fake)
        over = {b["name"] for b in fake.blocks["blkOverview"]}
        proj = {b["name"] for b in fake.blocks["blkProject"]}
        self.assertEqual(over, {n for n, _, _ in m.MAIN_BLOCKS} | {"[삭제 예정] SIF 상태"})
        self.assertEqual(proj, {n for n, _, _ in m.PROJECT_PAGE_BLOCKS})
        self.assertEqual(len(fake.deleted), len(m.PROJECT_PAGE_NAMES))
        self.assertTrue(all(p == "blkOverview" for p, _ in fake.deleted))

    def test_nothing_deleted_when_project_page_write_fails(self):
        fake = FakeFeishu(project_page_exists=True, fail_create=m.SIF_MISSING_LIST)
        with self.assertRaises(RuntimeError):
            run(fake)
        self.assertEqual(fake.deleted, [])

    def test_second_run_deletes_nothing(self):
        fake = FakeFeishu()
        run(fake)
        fake.deleted.clear()
        run(fake)
        self.assertEqual(fake.deleted, [])

    def test_raced_duplicates_on_project_page_are_trimmed_to_one(self):
        fake = FakeFeishu()
        run(fake)
        name, kind, _ = m.PROJECT_PAGE_BLOCKS[-1]
        fake.blocks["blkProject"].append(
            {"name": name, "type": kind, "block_id": "chtDup", "position": {"x": 0, "y": 300, "w": 1, "h": 1}})
        fake.deleted.clear()
        run(fake)
        self.assertEqual(fake.deleted, [("blkProject", "chtDup")])
        self.assertEqual(sum(b["name"] == name for b in fake.blocks["blkProject"]), 1)

    def test_quote_texts_are_created_once_and_never_overwritten(self):
        fake = FakeFeishu()
        run(fake)
        ids = {b["block_id"] for b in fake.blocks["blkOverview"] if b["name"] in m.CONTENT_OWNED_ELSEWHERE}
        self.assertEqual(len(ids), 2)
        fake.content_updates.clear()
        run(fake)
        self.assertFalse(ids & set(fake.content_updates))

    def test_overview_is_renamed_in_place_never_recreated(self):
        fake = FakeFeishu()
        self.assertEqual(m.find_named({"items": [{"dashboard_id": "blkOverview", "name": m.LEGACY_TITLE}]},
                                      m.TITLE), "blkOverview")
        run(fake)
        self.assertEqual(fake.pages["blkOverview"], m.TITLE)
        self.assertEqual(sorted(fake.pages), ["blkOverview", "blkProject"])


if __name__ == "__main__":
    unittest.main()
