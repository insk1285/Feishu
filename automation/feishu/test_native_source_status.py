#!/usr/bin/env python3
"""Dashboard freshness banner must never confuse rendered time and source time."""
import datetime as dt
import unittest
from native_dashboard_cli import KST, source_status_notice, feishu_source_notice

HEADER=["Entity","Source Received KST","Ingest Checked KST","Rows",
        "Unique IDs","Duplicate IDs","Missing IDs","Content SHA256",
        "State","Source Kind"]

def audit(received="2026-11-07 17:00:07 KST"):
    return [HEADER]+[[name,received,"2026-11-08 02:48:03 KST","200","100",
                      "100","0","a"*64,"PRESERVED_NO_NEW_REPORT","QQ IMAP"]
                      for name in ("Leads","Opportunities","Quotation")]

class DashboardSourceNoticeTests(unittest.TestCase):
    def test_sunday_dashboard_shows_saturday_asof_not_live(self):
        now=dt.datetime(2026,11,8,10,17,tzinfo=KST)
        note,age=source_status_notice(audit(),now)
        self.assertGreater(age,1000)
        self.assertIn("11/07 17:00",note)
        self.assertIn("2026-11-08",note)
        self.assertIn("수신 지연",note)
        self.assertIn("화면 갱신",note)
        self.assertNotIn("최신화 완료",note)

    def test_same_day_recent_report_is_clearly_time_bounded(self):
        now=dt.datetime(2026,11,7,17,40,tzinfo=KST)
        note,age=source_status_notice(audit(),now)
        self.assertEqual(age,39)
        self.assertIn("최근 수신본",note)
        self.assertIn("11/07 17:00",note)

    def test_missing_entity_does_not_show_misleading_source(self):
        rows=audit()[:-1]
        with self.assertRaisesRegex(ValueError,"MISSING_ENTITY"):
            source_status_notice(rows,dt.datetime(2026,11,8,10,17,tzinfo=KST))

    def test_bad_origin_rejected(self):
        rows=audit()
        rows[1][9]="UNVERIFIED_MAIL"
        with self.assertRaisesRegex(ValueError,"UNTRUSTED"):
            source_status_notice(rows,dt.datetime(2026,11,8,10,17,tzinfo=KST))

    def test_duplicate_entity_rejected(self):
        rows=audit()
        rows.append(rows[1][:])
        with self.assertRaisesRegex(ValueError,"DUPLICATE"):
            source_status_notice(rows,dt.datetime(2026,11,8,10,17,tzinfo=KST))


def manifest(date="2026-12-07",synced="2026-12-08T13:56:10+09:00"):
    rows=[["Source","Source Date","Synced At KST","Source ID","Rows","Schema","Meaning"]]
    for name in ("Payment Outstanding","Payment Receipt","Prepayments","eTax Invoice"):
        rows.append([name,date,synced,"x","1","S","m"])
    rows.append(["Online-Project","2026-12-08",synced,"t","1","BASE_FIELDS","m"])
    return rows


class PaymentSourceNoticeTests(unittest.TestCase):
    now=dt.datetime(2026,12,9,0,40,tzinfo=KST)

    def test_shows_each_source_date_and_mirror_time(self):
        note,days=feishu_source_notice(manifest(),self.now)
        self.assertEqual(days,2)
        for text in ("Outstanding 12/07","Receipt 12/07","Prepayments 12/07",
                     "eTax 12/07","12/08 13:56","최근 원본 반영","입금 확인이 아닙니다"):
            self.assertIn(text,note)

    def test_old_source_is_flagged(self):
        rows=manifest()
        rows[2][1]="2026-11-23"
        note,days=feishu_source_notice(rows,self.now)
        self.assertEqual(days,16)
        self.assertIn("Receipt 11/23",note)
        self.assertIn("지연 가능",note)

    def test_missing_duplicate_future_and_naive_rejected(self):
        cases=(
            ("MISSING_SOURCE",lambda r:r.pop(1)),
            ("DUPLICATE",lambda r:r.append(r[1][:])),
            ("IN_FUTURE",lambda r:r[1].__setitem__(1,"2026-12-10")),
            ("TIMESTAMP",lambda r:r[1].__setitem__(2,"2026-12-08 13:56")),
            ("SCHEMA",lambda r:r[0].__setitem__(1,"Date")),
        )
        for code,mutate in cases:
            with self.subTest(code=code):
                rows=manifest()
                mutate(rows)
                with self.assertRaisesRegex(ValueError,code):
                    feishu_source_notice(rows,self.now)

if __name__=="__main__":
    unittest.main()
