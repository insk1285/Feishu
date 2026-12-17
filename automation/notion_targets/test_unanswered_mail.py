"""Synthetic rows only."""
import datetime as dt
import unittest
from unittest.mock import patch

import unanswered_mail as um

TODAY = dt.date(2026, 12, 16)


def sheet(uid, subject="견적 문의", days="1일", when="12/15(화) 14:05", **extra):
    return {"uid": uid, "subject": subject, "from_email": "a@lab.org", "waiting_days": days,
            "received_at": when, "to": "me@x.com", "project_ids": "", "exclude": "FALSE", **extra}


class ConvertTests(unittest.TestCase):
    def test_received_time_and_year(self):
        self.assertEqual(um.received(sheet("1"), TODAY), "2026-12-15T14:05:00+09:00")
        self.assertEqual(um.received(sheet("1", when="12/30(수) 09:00"), TODAY), "2025-12-30T09:00:00+09:00")
        self.assertIsNone(um.received(sheet("1", when=""), TODAY))

    def test_convert(self):
        row = um.convert(sheet("inbox:9", days="3일"), TODAY)
        self.assertEqual((row["키"], row["대기(일)"], row["제목"]), ("inbox:9", 3, "견적 문의"))


class PlanTests(unittest.TestCase):
    def test_create_update_archive_and_excluded(self):
        rows = [sheet("inbox:1", days="2일"), sheet("inbox:2"), sheet("inbox:3", exclude="TRUE")]
        notion = [
            {"record_id": "a", "fields": {**um.convert(sheet("inbox:1"), TODAY),
                                          "받은 시각": "2026-12-15T14:05:00.000+09:00"}},
            {"record_id": "b", "fields": {"키": "inbox:old"}},
        ]
        creates, updates, archive = um.plan(rows, notion, TODAY)
        self.assertEqual([c["키"] for c in creates], ["inbox:2"])
        self.assertEqual(updates, [("a", {"대기(일)": 2})])
        self.assertEqual(archive, ["b"])

    def test_subject_that_looks_like_a_date_is_text(self):
        rows = [sheet("inbox:1", subject="[RNA-seq] 2026-12-15 샘플 안내 및 엑셀 표기 관련")]
        creates, _, _ = um.plan(rows, [], TODAY)
        after = [{"record_id": "x", "fields": {**creates[0], "제목": "[RNA-seq] 다른 제목 2026-12-15 및 기타"}}]
        _, updates, _ = um.plan(rows, after, TODAY)
        self.assertEqual(list(updates[0][1]), ["제목"])

    def test_display_equivalence(self):
        self.assertTrue(um._same("A\u00a0B", "A\t B", "제목"))
        self.assertTrue(um._same("가", "\u1100\u1161", "제목"))
        self.assertFalse(um._same("a b", "ab", "제목"))
        self.assertFalse(um._same("a  b", "a b", "키"))

    def test_partial_source_blocked_before_write(self):
        with patch.object(um, "MailNotion") as cls:
            n = cls.return_value
            n.tables.return_value = {um.TITLE: "db"}
            n.records.return_value = [{"record_id": str(i), "fields": {"키": str(i)}} for i in range(354)]
            for rows in ([], [sheet("1")], [sheet("")], [sheet("1")] * 1599):
                with self.assertRaises(um.N.StoreError):
                    um.sync("t", "p", rows, TODAY)
            n.archive.assert_not_called()
            n.update.assert_not_called()
            n.create.assert_not_called()
            um.guard([sheet("1")], n.records.return_value, ["2"])

    def test_readback_retries_reads_only(self):
        row = sheet("1")
        old = [{"record_id": "r", "fields": {"키": "1"}}]
        after = [{"record_id": "r", "fields": um.convert(row, TODAY)}]
        with patch.object(um, "MailNotion") as cls, patch.object(um.time, "sleep"):
            n = cls.return_value
            n.tables.return_value = {um.TITLE: "db"}
            n.records.side_effect = [old, old, after]
            um.sync("t", "p", [row], TODAY)
            n.update.assert_called_once()
            n.records.side_effect = [old] * 4
            with self.assertRaises(um.N.StoreError):
                um.sync("t", "p", [row], TODAY)

    def test_body_cells(self):
        ids = [["Mail UID"], ["inbox:1"], [], ["inbox:2"], ["inbox:1"], ["sent:7"], ["inbox:8"]]
        self.assertEqual(um.body_cells(ids), {"inbox:1": "", "inbox:2": "D4", "inbox:8": "D7"})
        with self.assertRaises(um.N.StoreError):
            um.body_cells([])
        row = sheet("inbox:2")
        old = dict(um.convert(row, TODAY), **{"답장 스킵": True, "회신 예정": True})
        row["_body_cell"] = "D4"
        self.assertEqual(um.plan([row], [{"record_id":"x", "fields":old}], TODAY),
                         ([], [("x", {"원문 위치":"D4"})], []))

    def test_inline_limit(self):
        for n in (199, 200, 201, 1000):
            text = um.inline_preview("한"*n)
            self.assertEqual(len(text), min(n, 200))
            self.assertEqual(text.endswith("…"), n > 200)
        self.assertEqual(um.inline_preview("  a\n b  "), "a b")

    def test_verified_previews(self):
        from unittest.mock import Mock
        src = Mock()
        src.api.side_effect = [
            {"sheets":[{"properties":{"sheetId":126171000, "title":"미회신 메일 보기"}}]},
            {"valueRanges":[{"values":[["메일 본문  ·  최대 1,000자","Mail UID"],
             ["x","inbox:1"], [], ["한"*220,"inbox:2"], ["y","inbox:1"]]}]}]
        rows = [sheet("inbox:1"), sheet("inbox:2"), sheet("inbox:3")]
        um.attach_body_cells(None, src, rows)
        self.assertEqual([r["_preview"] for r in rows], ["","한"*199+"…",""])
        self.assertEqual(rows[1]["_body_cell"], "D4")
        existing = [{"record_id":"r", "fields":um.convert(rows[1], TODAY)}]
        self.assertEqual(um.plan([rows[1]], existing, TODAY), ([],[],[]))
        self.assertEqual(um.plan([sheet("inbox:2")], existing, TODAY), ([],[],[]))

    def test_idempotent(self):
        rows = [sheet("inbox:1")]
        creates, _, _ = um.plan(rows, [], TODAY)
        after = [{"record_id": "x", "fields": dict(creates[0])}]
        self.assertEqual(um.plan(rows, after, TODAY), ([], [], []))


if __name__ == "__main__":
    unittest.main()
