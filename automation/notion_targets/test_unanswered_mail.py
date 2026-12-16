"""Synthetic rows only."""
import datetime as dt
import unittest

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

    def test_idempotent(self):
        rows = [sheet("inbox:1")]
        creates, _, _ = um.plan(rows, [], TODAY)
        after = [{"record_id": "x", "fields": dict(creates[0])}]
        self.assertEqual(um.plan(rows, after, TODAY), ([], [], []))


if __name__ == "__main__":
    unittest.main()
