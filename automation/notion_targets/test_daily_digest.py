"""Synthetic rows only. No network."""
import datetime as dt
import unittest

import daily_digest as d

NOW = dt.datetime(2026, 12, 15, 0, tzinfo=dt.timezone.utc)
MS = int(NOW.timestamp() * 1000)
DAY = d.DAY_MS


def cand(pid, **f):
    return {"record_id": pid, "fields": {"이메일": pid + "@lab.org", "이름": pid.upper(), "기관": "Lab", **f}}


class FakePages:
    def __init__(self, existing=None, public=False):
        self.parent, self.blocks, self.public, self.calls = "parent", {"parent": []}, public, []
        if existing:
            self.blocks["parent"].append({"id": "page", "type": "child_page", "child_page": {"title": d.TITLE}})
            self.blocks["page"] = [{"id": f"old{i}"} for i in range(existing)]

    def _req(self, method, path, body=None, **params):
        self.calls.append((method, path))
        parts = path.strip("/").split("/")
        if method == "GET" and parts[0] == "blocks":
            return {"results": list(self.blocks.get(parts[1], [])), "has_more": False}
        if method == "GET" and parts[0] == "pages":
            return {"public_url": "https://x" if self.public else None}
        if method == "DELETE":
            self.blocks["page"] = [b for b in self.blocks["page"] if b["id"] != parts[1]]
            return {}
        if method == "POST" and path == "/pages":
            self.blocks["parent"].append({"id": "page", "type": "child_page", "child_page": {"title": d.TITLE}})
            self.blocks["page"] = []
            return {"id": "page"}
        if method == "PATCH":
            self.blocks[parts[1]] += body["children"]
            return {}
        raise AssertionError(path)


class DigestTests(unittest.TestCase):
    def test_skip_only_suppresses_reply_sections(self):
        rows = [cand("x", **{"답장 스킵": True, "메일 상태": "답장 필요", "미회신 건수": 2}),
                cand("y", **{"답장 스킵": True, "미회신 건수": 1})]
        self.assertEqual([s[3] for s in d.build(rows, [], NOW)[:3]], [0, 0, 0])
        rows[0]["fields"]["답장 스킵"] = False
        self.assertEqual(d.build(rows, [], NOW)[1][3], 1)

    def test_sections(self):
        cands = [
            cand("c1", 상태="고객", **{"메일 상태": "답장 필요", "마지막 수신": MS - 2 * DAY}),
            cand("c2", 상태="연락함", **{"메일 상태": "답장 필요", "마지막 수신": MS - 1 * DAY, "미회신 건수": 2}),
            cand("c3", **{"미회신 건수": 1, "미회신 최장 대기(일)": 9}),
            cand("c4", 우선순위="A", **{"마지막 발송": MS - 200 * DAY}),
            cand("c5", 우선순위="A", **{"마지막 발송": MS - 20 * DAY}),
            cand("c6", 우선순위="B", **{"마지막 발송": MS - 400 * DAY}),
            cand("c7", 상태="제외", **{"메일 상태": "답장 필요"}),
            cand("c8", 수신거부=True, **{"메일 상태": "답장 필요"}),
        ]
        ongoing = [{"record_id": "p1", "fields": {"AMEA No.": "AMEA0000001", "PO received": MS - 3 * DAY}},
                   {"record_id": "p2", "fields": {"PO received": MS - 30 * DAY}}, {"record_id": "p3", "fields": {}}]
        got = [(t.split(" (")[0], [pid for pid, _ in rows], total) for t, _, rows, total in d.build(cands, ongoing, NOW)]
        self.assertEqual(got, [("고객 · 답장 필요", ["c1"], 1), ("답장 필요", ["c2"], 1), ("미회신 메일", ["c3"], 1),
                               (f"Priority A · 연락 {d.STALE_DAYS}일 넘음", ["c4"], 1),
                               (f"최근 {d.PO_DAYS}일 PO", ["p1"], 1)])
        rows = [cand(f"x{i}", **{"메일 상태": "답장 필요"}) for i in range(d.LIMIT + 5)]
        section = d.build(rows, [], NOW)[1]
        self.assertEqual((len(section[2]), section[3]), (d.LIMIT, d.LIMIT + 5))
        text = str(d.blocks(d.build(rows, [], NOW), NOW))
        self.assertIn("외 5건", text)
        self.assertIn("'mention': {'page': {'id': 'x0'}}", text)

    def test_publish_creates_then_replaces(self):
        content = d.blocks(d.build([], [], NOW), NOW)
        fake = FakePages()
        d.publish(fake, content)
        self.assertEqual(len(fake.blocks["page"]), len(content))
        fake = FakePages(existing=3)
        big = content * 30
        d.publish(fake, big)
        self.assertEqual(len(fake.blocks["page"]), len(big))
        self.assertNotIn(("POST", "/pages"), fake.calls)
        self.assertTrue(all(len(b) for b in fake.blocks["page"]))
        with self.assertRaises(d.StoreError):
            d.publish(FakePages(existing=1, public=True), content)


if __name__ == "__main__":
    unittest.main()
