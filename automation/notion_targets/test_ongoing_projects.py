"""Offline tracker setup and write/readback contracts, using synthetic data."""
import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from urllib.parse import unquote

import ongoing_projects as op
from notion_store import StoreError, VIEWS_VERSION
from test_notion_store import FakeNotion, PARENT
from test_ongoing_plan import board


class Tracker(op.OngoingNotion):
    """Use the shared fake for storage, adding Notion's default view and empty properties."""

    def __init__(self):
        super().__init__("test", PARENT)
        self.api = FakeNotion()
        self.writes = []
        self.public = self.hide_rows = False

    def _req(self, method, path, body=None, **params):
        if method != "GET" and not path.endswith("/query"):
            self.writes.append((method, path))
        views = self.api.views
        if path.startswith("/views"):
            assert params["version"] == VIEWS_VERSION
            if method == "POST":
                assert body["data_source_id"] == "ds-" + body["database_id"]
                vid = str(len(views))
                views[vid] = {"id": vid, **body}
                return {"id": vid}
            if path != "/views":
                view = views[path.split("/")[-1]]
                if method == "PATCH":
                    view.update(body)
                if view["type"] == "calendar":
                    cfg = view["configuration"]
                    cfg["date_property_id"] = unquote(cfg["date_property_id"])
                return view
        result = self.api._req(method, path, body, **params)
        if path == "/databases" and method == "POST":
            db = result["id"]
            views["0"] = {"id": "0", "name": "Default view", "type": "table",
                          "database_id": db, "data_source_id": "ds-" + db}
            for i, field in enumerate(self.api.dbs[db]["props"].values()):
                field["id"] = f"p%3A{i}"
        elif path.startswith("/databases/") and method == "GET":
            result["public_url"] = "https://example.invalid" if self.public else None
        elif path.endswith("/query"):
            if self.hide_rows:
                result["results"] = []
            for page in result["results"]:
                for name, (kind, _) in op.COLUMNS.items():
                    empty = {"title": [], "rich_text": [], "checkbox": False}.get(kind)
                    prop = page["properties"].setdefault(name, {"type": kind, kind: empty})
                    if kind in ("title", "rich_text"):
                        for segment in prop[kind]:
                            segment.setdefault("type", "text")
        return result


class TrackerTests(unittest.TestCase):
    def setUp(self):
        self.n = Tracker()
        self.log = io.StringIO()
        self.enterContext(redirect_stdout(self.log))

    def test_group_order(self):
        self.assertEqual(set(op.DISPLAY), set(op.STATUSES) | {"Hold"})
        self.assertEqual(op.DISPLAY[1:5], ("SIF Requested", "SIF Received", "SIF Approved", "PO received"))
        names = ["Hold ", "PO received", "Other", "Payment Completed", "SIF Approved", "Extra"]
        options = [{"name": name} for name in names]
        self.assertEqual([x["name"] for x in sorted(options, key=op.status_rank)],
                         ["SIF Approved", "PO received", "Other", "Extra", "Hold ", "Payment Completed"])
        props = {"진행 상태": {"id": "status"}, op.ORDER_FIELD: {"type": "formula", "id": "x%3Ay"}}
        group = op.restore_group({"type": "formula", "property_id": "x:y", "hide_empty_groups": False}, props)
        self.assertEqual(group, {"type": "select", "property_id": "status",
                                 "sort": {"type": "manual"}, "hide_empty_groups": False})
        self.assertIsNone(op.restore_group(group, props))
        self.assertIsNone(op.restore_group({"type": "formula", "property_id": "other"}, props))

    def test_plan_then_first_apply_and_repeat(self):
        n = self.n
        op.sync(n, [board()])
        self.assertEqual(n.writes, [])
        op.sync(n, [board()], apply=True)
        self.assertEqual(len(n.api.dbs), 1)
        db, = n.api.dbs.values()
        self.assertEqual((db["title"], len(db["props"])), ("1. On-going Projects", 18))
        props = db["props"]
        self.assertEqual(len(props["진행 상태"]["select"]["options"]), 10)
        self.assertEqual(len(props["Service"]["select"]["options"]), 22)
        table, waiting, approved, cal = sorted(n.api.views.values(), key=lambda v: ("표", "SIF 대기", "SIF Approved", "캘린더").index(v["name"]))
        self.assertEqual(table["filter"], {"property": "SIF 대기", "checkbox": {"equals": False}})
        self.assertEqual(waiting["filter"], {"property": "SIF 대기", "checkbox": {"equals": True}})
        self.assertEqual(approved["filter"], {"property": "SIF Approved", "checkbox": {"equals": True}})
        cols = table["configuration"]["properties"]
        self.assertEqual([unquote(c["property_id"]) for c in cols],
                         [unquote(props[k]["id"]) for k in op.COLUMNS])
        self.assertEqual([c["width"] for c in cols if not c["visible"]], [149])
        self.assertEqual(set(table["quick_filters"]), {"시작", "소속 기관", "PO received", "Service", "진행 상태", "Forecast"})
        self.assertEqual(cal["configuration"]["date_property_id"], unquote(props["Sample Pickup"]["id"]))
        self.assertEqual(cal["quick_filters"], {"Sample Pickup": {"date": {"next_week": {}}}})
        self.assertIn("pending=0", self.log.getvalue())
        self.assertNotIn("Study", self.log.getvalue())
        n.writes.clear()
        op.sync(n, [board(Customer="Another", **{"Progress %": 20})])
        op.sync(n, [board()], apply=True)
        self.assertEqual(n.writes, [])

    def test_preserve_memo_formatting_and_pause(self):
        n = self.n
        op.sync(n, [board()], apply=True)
        page, = n.api.pages.values()
        note = page["진행 상황"]["rich_text"][0]
        note.update(plain_text="manual", annotations={"bold": True})
        page["고객명"]["rich_text"][0]["plain_text"] = "Owner"
        n.writes.clear()
        newer = [board(**{"Progress %": 45})]
        op.sync(n, newer, apply=True)
        del note["annotations"]
        page["Sync"]["checkbox"] = False
        op.sync(n, newer, apply=True)
        self.assertEqual(n.writes, [])
        page["Sync"]["checkbox"] = True
        op.sync(n, newer, apply=True)
        fields = next(n.rows())["fields"]
        self.assertEqual(fields["고객명"], "Owner")
        self.assertTrue(fields["진행 상황"].endswith("45%\nmanual"))

    def test_unsafe_destination_refused_before_writes(self):
        n = self.n
        n.prepare(True)
        n.writes.clear()
        n.public = True
        with self.assertRaises(StoreError):
            op.sync(n, [board()], apply=True)
        n.public = False
        db, = n.api.dbs.values()
        n.api.dbs["other"] = db
        with self.assertRaisesRegex(StoreError, "duplicate database"):
            op.sync(n, [board()], apply=True)
        self.assertEqual(n.writes, [])

    def test_new_select_options_are_added_on_apply_only(self):
        n = self.n
        n.prepare(True)
        db, = n.api.dbs.values()
        options = db["props"]["Service"]["select"]["options"]
        removed = options.pop()
        with redirect_stdout(io.StringIO()) as out:
            self.assertTrue(n.prepare(False))
        self.assertIn("ONGOING_SCHEMA_PENDING options=1", out.getvalue())
        self.assertNotIn(removed["name"], [o["name"] for o in options])
        n.prepare(True)
        names = [o["name"] for o in db["props"]["Service"]["select"]["options"]]
        self.assertEqual((len(names), names[-1]), (22, removed["name"]))

    def test_delayed_index_only_retries_reads(self):
        self.n.hide_rows = True
        with patch("ongoing_projects.time.sleep", side_effect=lambda _: setattr(self.n, "hide_rows", False)):
            op.sync(self.n, [board()], apply=True)
        self.assertIn("missing=1", self.log.getvalue())
        self.assertIn("verified=1 pending=0", self.log.getvalue())
        self.assertEqual(self.n.writes.count(("POST", "/pages")), 1)

    @patch("ongoing_projects.time.sleep")
    def test_missing_readback_is_not_success(self, sleep):
        self.n.hide_rows = True
        with self.assertRaisesRegex(StoreError, "readback"):
            op.sync(self.n, [board()], apply=True)
        self.assertNotIn("pending=0", self.log.getvalue())
        self.assertEqual(sleep.call_count, 3)
        self.assertEqual(self.n.writes.count(("POST", "/pages")), 1)
