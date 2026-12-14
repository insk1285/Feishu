"""Offline tests for notion_store against an in-memory fake of the Notion API (no network)."""
import re
import sys
import unittest
import uuid
import urllib.error
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import notion_store as N  # noqa: E402

PARENT = "https://www.notion.so/Customer-discovery-" + "a" * 32


class FakeNotion(N.Notion):
    """Implements the handful of endpoints notion_store uses, storing Notion-shaped values."""

    def __init__(self):
        super().__init__("test-token", PARENT)
        self.dbs, self.pages, self.calls, self.views, self.versions = {}, {}, 0, {}, []
        self.views_broken = False

    def _req(self, method, path, body=None, **params):
        self.calls += 1
        self.versions.append((path.split("/")[1], params.get("version", N.NOTION_VERSION)))
        if path.startswith("/views"):
            if self.views_broken:
                raise N.StoreError("Notion 오류 400 (/views): unsupported")
            if method == "POST":
                assert params["version"] == N.VIEWS_VERSION
                assert body["data_source_id"] == "ds-" + body["database_id"] and body["type"] == "table"
                i = str(uuid.uuid4())
                self.views[i] = body
                return {"id": i}
            if path == "/views":
                return {"results": [{"object": "view", "id": k} for k, v in self.views.items()
                                    if v["database_id"] == params["database_id"]], "has_more": False}
            return {"object": "view", "id": path.split("/")[2], "name": self.views[path.split("/")[2]]["name"]}
        if path == f"/blocks/{self.parent}/children":
            return {"results": [{"type": "child_database", "id": k, "child_database": {"title": v["title"]}}
                                for k, v in self.dbs.items()], "has_more": False}
        if path == "/databases" and method == "POST":
            assert body["parent"]["page_id"] == self.parent
            i = str(uuid.uuid4())
            self.dbs[i] = {"title": body["title"][0]["text"]["content"], "props": {}}
            self._add(i, body["properties"])
            return {"id": i}
        m = re.fullmatch(r"/databases/([\w-]+)(/query)?", path)
        if m:
            i, query = m.groups()
            if query:
                return {"results": [{"id": k, "properties": {p: v for p, v in pg.items() if p != "_db"}}
                                    for k, pg in self.pages.items() if pg["_db"] == i], "has_more": False}
            if method == "GET":
                return {"properties": self.dbs[i]["props"], "data_sources": [{"id": "ds-" + i, "name": "x"}]}
            for k, v in body["properties"].items():
                if "name" in v:
                    self.dbs[i]["props"][v["name"]] = self.dbs[i]["props"].pop(k)
            self._add(i, {k: v for k, v in body["properties"].items() if "name" not in v})
            return {}
        if path == "/pages" and method == "POST":
            db, i = body["parent"]["database_id"], str(uuid.uuid4())
            self.pages[i] = {"_db": db}
            self._write(i, body["properties"])
            return {"id": i}
        m = re.fullmatch(r"/pages/([\w-]+)", path)
        if m and method == "PATCH":
            self._write(m.group(1), body["properties"])
            return {}
        raise AssertionError((method, path))

    def _add(self, i, props):
        for k, v in props.items():
            ty = next(iter(v))
            old = self.dbs[i]["props"].get(k, {})
            self.dbs[i]["props"][k] = {"type": ty, ty: v[ty], **({"id": old["id"]} if "id" in old else {})}
            if ty == "relation":  # Notion auto-creates the reverse property with a generated name
                tgt = v[ty]["database_id"]
                self.dbs[tgt]["props"][f"Related to {self.dbs[i]['title']} ({k})"] = {
                    "type": "relation", "relation": {"database_id": i}}

    def _write(self, page, props):
        db = self.pages[page]["_db"]
        for k, v in props.items():
            assert k in self.dbs[db]["props"], k
            ty = self.dbs[db]["props"][k]["type"]
            val = v[ty]
            if ty in ("title", "rich_text"):
                val = [{"plain_text": x["text"]["content"]} for x in val]
            self.pages[page][k] = {"type": ty, ty: val}


class NotionStoreTests(unittest.TestCase):
    def test_setup_is_idempotent_and_names_reverse_relations(self):
        n = FakeNotion()
        n.setup(log=lambda *_: None)
        calls = n.calls
        logs = []
        n.setup(log=logs.append)
        self.assertEqual(set(n.tables()), {N.T_CAND, N.T_EVID, N.T_PROJ})
        self.assertTrue(all("있음" in m for m in logs), logs)
        cand = next(d for d in n.dbs.values() if d["title"] == N.T_CAND)["props"]
        self.assertIn("근거", cand)
        self.assertIn("미회신 건수", cand)
        self.assertEqual(cand["마지막 연락 후(일)"]["formula"]["expression"],
                         'dateBetween(now(), prop("마지막 발송"), "days")')
        self.assertEqual(N.Notion._from_prop({"type": "formula", "formula": {"type": "number", "number": 12}}), 12)
        self.assertLess(n.calls - calls, 12 + sum(2 + len(v) for v in N.VIEWS.values()))  # 뷰 목록·이름 확인 포함

    def test_setup_adds_missing_columns_to_existing_database(self):
        n = FakeNotion()
        n.setup(log=lambda *_: None)
        cand = next(d for d in n.dbs.values() if d["title"] == N.T_CAND)["props"]
        cand.pop("미회신 최근 제목")
        n.setup(log=lambda *_: None)
        self.assertIn("미회신 최근 제목", cand)

    def test_upsert_merges_by_email_and_dedupes_evidence(self):
        n = FakeNotion()
        n.setup(log=lambda *_: None)
        s1 = n.upsert({"project": {"name": "P1", "services": ["Olink"]}, "candidates": [
            {"email": "A@x.org", "name": "A", "services": ["Olink"],
             "evidence": [{"summary": "paper", "link": "https://pubmed.ncbi.nlm.nih.gov/1/", "date": "2026-10-01"}]},
            {"email": "not-an-email"}, {"email": "@lab.org", "services": ["NGS"]}]}, log=lambda *_: None)
        self.assertEqual((s1["new"], s1["skipped"], s1["evidence"]), (2, 1, 1))
        s2 = n.upsert({"candidates": [{"email": "a@x.org", "org": "X", "services": ["NGS"], "evidence": [
            {"summary": "paper", "link": "https://pubmed.ncbi.nlm.nih.gov/1/"}, {"summary": "run", "project": "P2"}]}]},
            log=lambda *_: None)
        self.assertEqual((s2["new"], s2["merged"], s2["evidence"]), (0, 1, 1))
        a = next(c for c in n.candidates() if c["email"] == "a@x.org")
        n.upsert({"candidates": [{"email": "a@x.org", "region": "경남", "verify": "검증 대기", "priority": "A"}]},
                 log=lambda *_: None)
        a2 = next(c for c in n.candidates() if c["email"] == "a@x.org")
        self.assertEqual((a2["region"], a2["verify"], a2["priority"]), ("경남", "검증 대기", "A"))
        self.assertEqual((a["services"], a["org"], a["state"]), (["Olink", "NGS"], "X", "후보"))
        self.assertEqual(len(n.records(N.T_EVID)), 2)
        self.assertEqual({r["fields"]["프로젝트명"] for r in n.records(N.T_PROJ)}, {"P1", "P2"})

    def test_update_round_trips_values(self):
        n = FakeNotion()
        n.setup(log=lambda *_: None)
        n.upsert({"candidates": [{"email": "b@y.org"}]}, log=lambda *_: None)
        rid = n.candidates()[0]["id"]
        n.update(N.T_CAND, [(rid, {"상태": "Target", "보낸 횟수": 3, "마지막 발송": 1797222360000,
                                   "미회신 최근 제목": "Re: quote", "수신거부": True})])
        f = n.records(N.T_CAND)[0]["fields"]
        self.assertEqual((f["상태"], f["보낸 횟수"], f["마지막 발송"], f["미회신 최근 제목"], f["수신거부"]),
                         ("Target", 3, 1797222360000, "Re: quote", True))

    def test_views_created_once_with_valid_filters(self):
        n = FakeNotion()
        logs = []
        n.setup(log=logs.append)
        names = [v["name"] for v in n.views.values()]
        self.assertEqual(sorted(names), sorted(x[0] for specs in N.VIEWS.values() for x in specs))
        self.assertEqual(sum("뷰 생성" in m for m in logs), len(names))
        db_title = {i: d["title"] for i, d in n.dbs.items()}

        def walk(f, props, depth=0):
            if "and" in f or "or" in f:
                self.assertLessEqual(depth, 1)  # Notion: 최대 2단계 중첩
                for x in f.get("and") or f.get("or"):
                    walk(x, props, depth + 1)
            else:
                self.assertIn(f["property"], props)
                ty = props[f["property"]]["type"]
                self.assertIn(ty if ty != "formula" else "formula", f)
                if ty in ("select", "multi_select"):
                    val = f[ty].get("equals") or f[ty].get("contains") or f[ty].get("does_not_equal")
                    if val is not None:
                        self.assertIn(val, [o["name"] for o in props[f["property"]][ty]["options"]])
        for v in n.views.values():
            props = n.dbs[v["database_id"]]["props"]
            self.assertIn(v["name"], [x[0] for x in N.VIEWS[db_title[v["database_id"]]]])
            walk(v["filter"], props)
            for srt in v.get("sorts", []):
                self.assertIn(srt["property"], props)
        n.setup(log=lambda *_: None)
        self.assertEqual(len(n.views), len(names))  # 다시 실행해도 중복 없음

    def test_views_failure_is_logged_not_raised(self):
        n = FakeNotion()
        n.views_broken = True
        logs = []
        n.setup(log=logs.append)
        self.assertTrue(any("뷰 건너뜀" in m for m in logs))
        self.assertEqual(set(n.tables()), {N.T_CAND, N.T_EVID, N.T_PROJ})

    def test_error_messages_hide_ids(self):
        self.assertEqual(N._HEX_ID.sub("<id>", "/blocks/436b22ddcef980ea9031ed03a24270cd/children 436b22dd-cef9-80ea-9031-ed03a24270cd"),
                         "/blocks/<id>/children <id>")

    def test_unknown_post_result_does_not_duplicate_creates(self):
        for path in ("/pages", "/databases", "/views"):
            with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("timeout")) as call:
                with self.assertRaises(urllib.error.URLError):
                    N.Notion("test-token", PARENT)._req("POST", path, {})
                self.assertEqual(call.call_count, 1)
        with patch("time.sleep"), patch("urllib.request.urlopen",
                                        side_effect=urllib.error.URLError("timeout")) as call:
            with self.assertRaises(urllib.error.URLError):
                N.Notion("test-token", PARENT)._req("POST", "/databases/dummy/query", {})
            self.assertEqual(call.call_count, 5)

    def test_parent_page_id_from_url(self):
        self.assertEqual(N.norm_id("https://www.notion.so/x/Page-0123456789abcdef0123456789ABCDEF?pvs=4"),
                         "0123456789abcdef0123456789abcdef")
        with self.assertRaises(N.StoreError):
            N.norm_id("no id here")


if __name__ == "__main__":
    unittest.main()
