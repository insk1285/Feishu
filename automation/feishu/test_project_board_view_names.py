#!/usr/bin/env python3
"""Numbered Project Progress Board view names and previous-name compatibility."""
import re
import unittest
from unittest import mock

import project_board_views as pbv
import sales_metrics_sync as m
import setup_sales_web as web
from qq_mail_ingest import SafeError


class Names(unittest.TestCase):
    def test_numbers_continue_the_existing_sequence_without_gaps(self):
        specs = [row[0] for row in m.VIEW_SPECS[pbv.TABLE]]
        numbers = sorted(int(n[:2]) for n in specs if re.match(r"\d\d ", n))
        # 00-03 are manual management views owned by project_management_setup;
        # later numbered views (e.g. 15-17 SIF decision views) may be added.
        self.assertEqual(numbers[:10], list(range(4, 14)))
        self.assertEqual(len(numbers), len(set(numbers)))
        self.assertEqual(len(specs), len(set(specs)))

    def test_every_rename_has_a_unique_previous_name_and_keeps_the_filter(self):
        self.assertEqual(len(pbv.RENAMES), 6)
        self.assertEqual(len(set(pbv.RENAMES.values())), 6)
        names = {row[0] for row in m.VIEW_SPECS[pbv.TABLE]}
        self.assertTrue(set(pbv.RENAMES) <= names)
        self.assertFalse(set(pbv.RENAMES.values()) & names)

    def test_lookup_accepts_current_and_previous_name(self):
        self.assertEqual(pbv.lookup({"10 완료 · 결제 관리": "vewA"}, "10 완료 · 결제 관리"), "vewA")
        self.assertEqual(pbv.lookup({"완료 · 결제 관리": "vewA"}, "10 완료 · 결제 관리"), "vewA")
        self.assertIsNone(pbv.lookup({"다른 view": "vewB"}, "10 완료 · 결제 관리"))
        self.assertIsNone(pbv.lookup({}, "00 관리 작업대"))

    def test_other_table_with_same_view_name_is_not_renamed(self):
        sif = [row[0] for row in m.VIEW_SPECS["Project SIF Monitor"]]
        self.assertIn("Prepayment · SIF 면제", sif)


class SetupViewsRename(unittest.TestCase):
    """The renamed view keeps its ID; a missing new name never creates a view."""

    def run_setup(self, existing_name):
        table = pbv.TABLE
        spec = ("10 완료 · 결제 관리", "Workflow Lane", "PAYMENT_FOLLOWUP",
                "Payment Owner Scope", "MY_VERIFIED")
        fields = {"Workflow Lane": "fldLane", "Payment Owner Scope": "fldOwner"}
        conds = [{"field_id": "fldLane", "operator": "is", "value": '["PAYMENT_FOLLOWUP"]'},
                 {"field_id": "fldOwner", "operator": "is", "value": '["MY_VERIFIED"]'}]
        state = {"name": existing_name}
        calls = []

        def get_view(token, path, view_id):
            return {"view_id": view_id, "view_name": state["name"],
                    "property": {"filter_info": {"conjunction": "and", "conditions": conds}}}

        def api(method, url, token, **kw):
            calls.append((method, url, kw.get("data")))
            if method == "PATCH" and "view_name" in kw["data"]:
                state["name"] = kw["data"]["view_name"]
            return {}

        with mock.patch.dict(m.VIEW_SPECS, {table: (spec,)}, clear=True), \
             mock.patch.object(web, "field_map", return_value=fields, create=True), \
             mock.patch.object(web, "list_views", side_effect=lambda t, p: {state["name"]: "vewPay"}), \
             mock.patch.object(web, "get_view", side_effect=get_view), \
             mock.patch.object(web, "resolve_view", side_effect=AssertionError("must not create")), \
             mock.patch.object(m, "api", side_effect=api):
            m.setup_views("token", {table: "/tables/tblBoard"})
        return calls, state

    def test_previous_name_is_renamed_in_place_once(self):
        calls, state = self.run_setup("완료 · 결제 관리")
        self.assertEqual(state["name"], "10 완료 · 결제 관리")
        renames = [c for c in calls if c[0] == "PATCH" and c[2] == {"view_name": "10 완료 · 결제 관리"}]
        self.assertEqual(len(renames), 1)
        self.assertTrue(renames[0][1].endswith("/views/vewPay"))

    def test_already_numbered_view_needs_no_rename(self):
        calls, _ = self.run_setup("10 완료 · 결제 관리")
        self.assertEqual([c for c in calls if c[2] == {"view_name": "10 완료 · 결제 관리"}], [])


if __name__ == "__main__":
    unittest.main()
