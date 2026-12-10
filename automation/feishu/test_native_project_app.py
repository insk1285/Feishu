import unittest

import native_project_app as m


def page(items, key="items"):
    return {"data": {key: items, "has_more": False}}


class FakeRunner:
    def __init__(self, blocks=None, pages=None, entities=None):
        self.entities = list(entities or [])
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
        if op == "+workspace-entity-list":
            assert "30" in args
            return {"data": {"entities": self.entities, "has_more": False}}
        if op == "+workspace-move-in":
            self.entities.append({"token": dict(zip(args[1::2], args[2::2]))["--entity-token"]})
            return {"data": {}}
        if op == "+base-get":
            return {"data": {"app": {"app_token": m.BASE, "workspace_token": "w"}}}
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
        self.assertIn("--sub-type", creates[-1])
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
        out = m.reconcile("probe", "", FakeRunner())
        self.assertEqual(out["writes"], 0)
        self.assertIn("workspace_token", out["base_workspace_keys"])


class MoveInTests(unittest.TestCase):
    def test_moves_once_then_noop(self):
        r = FakeRunner()
        self.assertEqual(m.reconcile("move-in", "", r, workspace="w")["writes"], 1)
        self.assertEqual(m.reconcile("move-in", "", r, workspace="w")["writes"], 0)
        self.assertEqual(sum(c[0] == "+workspace-move-in" for c in r.calls), 1)

    def test_needs_workspace(self):
        with self.assertRaises(m.AppError):
            m.reconcile("move-in", "", FakeRunner())

    def test_pages_listed_under_pages_key(self):
        self.assertEqual(m.listing({"data": {"pages": [1], "has_more": False}},
                                   ("items", "pages")), ([1], None))


if __name__ == "__main__":
    unittest.main()
