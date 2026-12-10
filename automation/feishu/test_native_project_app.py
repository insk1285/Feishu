import unittest

import native_project_app as m


def page(items, key="items"):
    return {"data": {key: items, "has_more": False}}


class FakeRunner:
    def __init__(self, blocks=None, pages=None, workspace=""):
        self.workspace = workspace
        self.blocks = list(blocks or [])
        self.pages = pages if pages is not None else [{"page_id": "pge1", "name": m.PAGE_NAME}]
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        op = args[0]
        if op == "+app-page-list":
            return page(self.pages)
        if op == "+app-block-list":
            return page(self.blocks)
        if op == "+app-block-create":
            a = dict(zip(args[1::2], args[2::2]))
            self.blocks.append({"name": a["--name"], "type": a["--type"]})
            return {"data": {"block": {"block_id": "wgt" + str(len(self.blocks))}}}
        if op == "+field-list":
            names = [*m.EDITABLE_FIELDS, *m.KEY_COLUMNS, "Source Key", "Evidence"]
            return {"data": {"fields": [{"field_id": "fld%d" % i, "name": n}
                                        for i, n in enumerate(names)], "total": len(names)}}
        if op == "+workspace-move-in":
            self.workspace = dict(zip(args[1::2], args[2::2]))["--workspace-token"]
            return {"data": {}}
        if op == "+base-get":
            return {"data": {"app": {"app_token": m.BASE, "workspace_token": self.workspace}}}
        if op == "+app-get":
            return {"data": {"app": {}}}
        raise AssertionError(op)


class SpecTests(unittest.TestCase):
    def test_specs_have_full_table_last_and_no_ranking(self):
        specs = m.build_specs()
        self.assertEqual(specs[-1]["name"], m.TABLE_LIST)
        self.assertNotIn("filter", specs[-1]["data_config"])
        self.assertTrue(all(s["type"] != "ranking" for s in specs))
        for s in specs:
            if s["type"] not in {"text", "list"}:
                self.assertEqual(s["data_config"]["base_token"], m.BASE)
                self.assertEqual(len(s["data_config"]["data_sources"]), 1)

    def test_note_names_every_editable_field(self):
        for name in m.EDITABLE_FIELDS:
            self.assertIn(name, m.NOTE_TEXT)

    def test_editable_fields_match_sync_guard(self):
        with open("sales_metrics_sync.py", encoding="utf-8") as f:
            src = f.read()
        for name in m.EDITABLE_FIELDS[:5]:  # 6th is SIF_DECISION, imported by both
            self.assertIn('"' + name + '"', src)


class ReconcileTests(unittest.TestCase):
    def test_plan_is_read_only(self):
        r = FakeRunner()
        out = m.reconcile("plan", "app1", r)
        self.assertEqual(out["writes"], 0)
        self.assertEqual(len(out["missing"]), len(m.build_specs()))
        self.assertFalse([c for c in r.calls if c[0] == "+app-block-create"])

    def test_apply_creates_only_missing_serially(self):
        r = FakeRunner(blocks=[{"name": m.NOTE, "type": "text"}])
        out = m.reconcile("apply", "app1", r)
        self.assertEqual(out["writes"], len(m.build_specs()) - 1)
        creates = [c for c in r.calls if c[0] == "+app-block-create"]
        self.assertIn("--sub-type", creates[0])  # lists first
        self.assertEqual(m.reconcile("apply", "app1", r)["writes"], 0)

    def test_type_conflict_stops(self):
        r = FakeRunner(blocks=[{"name": m.TABLE_LIST, "type": "bar"}])
        with self.assertRaises(m.AppError):
            m.reconcile("apply", "app1", r)

    def test_missing_page_never_created(self):
        r = FakeRunner(pages=[])
        with self.assertRaisesRegex(m.AppError, "PAGE_MISSING"):
            m.reconcile("apply", "app1", r)
        self.assertFalse([c for c in r.calls if "create" in c[0]])

    def test_probe_without_app(self):
        out = m.reconcile("probe", "", FakeRunner(workspace="w"))
        self.assertEqual(out["writes"], 0)
        self.assertIn("workspace_token", out["base_workspace_keys"])


class FailingChart(FakeRunner):
    """Rejects any chart that still carries a group 'mode'."""
    def __call__(self, *args):
        if args[0] == "+app-block-create" and '"mode"' in dict(zip(args[1::2], args[2::2]))["--data-config"]:
            self.calls.append(args)
            raise RuntimeError("FEISHU_CLI_COMMAND_FAILED_+app-block-create")
        return super().__call__(*args)


class FallbackTests(unittest.TestCase):
    def test_chart_retried_without_mode_with_top_level_sort(self):
        r = FailingChart()
        out = m.reconcile("apply", "app1", r)
        self.assertEqual(out["failed"], [])
        self.assertEqual(out["writes"], len(m.build_specs()))
        import json
        ok = [json.loads(dict(zip(c[1::2], c[2::2]))["--data-config"]) for c in r.calls
              if c[0] == "+app-block-create" and "프로젝트 공정별 현황" in c][-1]
        self.assertEqual(ok["sort"], {"type": "group", "order": "asc"})
        self.assertNotIn("mode", ok["data_sources"][0]["group_by"][0])

    def test_partial_failure_keeps_going_and_reports(self):
        class AllChartsFail(FakeRunner):
            def __call__(self, *args):
                if args[0] == "+app-block-create" and dict(zip(args[1::2], args[2::2]))["--type"] not in {"list", "text"}:
                    raise RuntimeError("x")
                return super().__call__(*args)
        r = AllChartsFail()
        with self.assertRaisesRegex(m.AppError, "PARTIAL"):
            m.reconcile("apply", "app1", r)
        self.assertIn(m.TABLE_LIST, {b["name"] for b in r.blocks})


class ColumnTests(unittest.TestCase):
    def test_full_table_has_every_field_editable_first(self):
        names = ["Source Key", *m.KEY_COLUMNS, *m.EDITABLE_FIELDS, "Evidence"]
        cols = [c["field_name"] for c in m.list_columns(names, True)]
        self.assertEqual(sorted(cols), sorted(names))
        self.assertEqual(cols[0], "Project Display Name")
        self.assertEqual(cols[1:1 + len(m.EDITABLE_FIELDS)], list(m.EDITABLE_FIELDS))

    def test_short_list_stops_at_key_columns(self):
        names = [*m.KEY_COLUMNS, *m.EDITABLE_FIELDS, "Evidence"]
        cols = [c["field_name"] for c in m.list_columns(names, False)]
        self.assertNotIn("Evidence", cols)

    def test_missing_field_stops(self):
        with self.assertRaisesRegex(m.AppError, "FIELD_MISSING"):
            m.list_columns(list(m.KEY_COLUMNS), True)

    def test_apply_sends_columns(self):
        r = FakeRunner()
        m.reconcile("apply", "app1", r)
        import json
        last = [c for c in r.calls if c[0] == "+app-block-create"
                and m.TABLE_LIST in c][0]
        cfg = json.loads(dict(zip(last[1::2], last[2::2]))["--data-config"])
        self.assertEqual(cfg["columns"][0], {"type": "field", "field_name": "Project Display Name"})


class TransferTests(unittest.TestCase):
    def test_only_allow_listed_and_approved(self):
        calls = []
        with self.assertRaises(m.AppError):
            m.transfer_owner("someone@else.com", True, lambda *a: calls.append(a))
        with self.assertRaises(m.AppError):
            m.transfer_owner(m.OWNER_EMAIL, False, lambda *a: calls.append(a))
        self.assertEqual(calls, [])

    def test_keeps_bot_full_access(self):
        calls = []
        m.transfer_owner(m.OWNER_EMAIL, True, lambda *a: calls.append(a))
        args = calls[0]
        self.assertIn("full_access", args)
        self.assertNotIn("--remove-old-owner", args)


class MoveInTests(unittest.TestCase):
    def test_moves_once_then_noop(self):
        r = FakeRunner()
        self.assertEqual(m.reconcile("move-in", "", r, workspace="w")["writes"], 1)
        self.assertEqual(m.reconcile("move-in", "", r, workspace="w")["writes"], 0)
        self.assertEqual(sum(c[0] == "+workspace-move-in" for c in r.calls), 1)

    def test_other_workspace_is_refused(self):
        r = FakeRunner(workspace="other")
        with self.assertRaisesRegex(m.AppError, "OTHER_WORKSPACE"):
            m.reconcile("move-in", "", r, workspace="w")
        self.assertFalse([c for c in r.calls if c[0] == "+workspace-move-in"])

    def test_needs_workspace(self):
        with self.assertRaises(m.AppError):
            m.reconcile("move-in", "", FakeRunner())

    def test_pages_listed_under_pages_key(self):
        self.assertEqual(m.listing({"data": {"pages": [1], "has_more": False}},
                                   ("items", "pages")), ([1], None))


if __name__ == "__main__":
    unittest.main()
