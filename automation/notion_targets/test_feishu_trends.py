import unittest

import feishu_trends as T

WEEK = T.TABLES["3. Weekly Quote"][2]
MONTH = T.TABLES["4. Monthly Revenue"][2]


class ConvertTests(unittest.TestCase):
    def test_text_list_and_numbers(self):
        row = T.convert(MONTH, {"Month": [{"text": "2026-11", "type": "text"}],
                                "Invoice Count": 12, "Net Revenue M KRW": 41.5,
                                "Coverage Status": "PASS"})
        self.assertEqual(row["월"], "2026-11")
        self.assertEqual(row["Invoice 건수"], 12)
        self.assertEqual(row["매출 M KRW (VAT 제외)"], 41.5)
        self.assertEqual(row["확인 상태"], "PASS")
        self.assertIsNone(row["매출 K USD"])

    def test_week_start_ms_date(self):
        from datetime import datetime
        ms = int(datetime(2026, 12, 11, tzinfo=T.KST).timestamp() * 1000)
        row = T.convert(WEEK, {"Week Start": ms, "Week End": ms})
        self.assertEqual(row["주 시작"], "2026-12-11")
        self.assertEqual(row["주 끝"], "2026-12-11")


class PlanTests(unittest.TestCase):
    def test_create_update_archive(self):
        source = [{"Month": "2026-10", "Invoice Count": 5},
                  {"Month": "2026-11", "Invoice Count": 7}]
        notion = [
            {"record_id": "a", "fields": {"월": "2026-10", "Invoice 건수": 5.0}},
            {"record_id": "b", "fields": {"월": "2026-11", "Invoice 건수": 6}},
            {"record_id": "c", "fields": {"월": "2025-01", "Invoice 건수": 1}},
            {"record_id": "d", "fields": {"월": "2026-10", "Invoice 건수": 5}},
        ]
        creates, updates, archive = T.plan(MONTH, source, notion)
        self.assertEqual(creates, [])
        self.assertEqual(updates, [("b", {"Invoice 건수": 7})])
        self.assertEqual(sorted(archive), ["c", "d"])

    def test_new_rows_and_idempotent(self):
        source = [{"Month": "2026-12", "Net Revenue K USD": 10.25}]
        creates, updates, archive = T.plan(MONTH, source, [])
        self.assertEqual(len(creates), 1)
        after = [{"record_id": "x", "fields": dict(creates[0])}]
        self.assertEqual(T.plan(MONTH, source, after), ([], [], []))


if __name__ == "__main__":
    unittest.main()
