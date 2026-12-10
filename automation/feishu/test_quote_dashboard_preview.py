#!/usr/bin/env python3
import unittest
import quote_dashboard_preview as p
from qq_mail_ingest import SafeError
LINK="https://ocnz4cb25scn.feishu.cn/base/IpMkbUD0vaFqtYs93a3csXtdn1b?table=tblabc&view=vewxyz"
def record(key,week,checked=False,status="INCLUDED"):
    return {"fields":{"Source Key":"QUOTE_REVIEW:"+key,"Chart Window":"RECENT_4_PLUS_CURRENT",
      "Quote Name":"Test Quote","기관":"Test Institute","서비스·공정":"mRNA",
      "샘플수(공정별)":"4","참고 견적 USD":"1000","합산 제외":checked,
      "합산 상태":status,"SFDC IsActive":"1","Quote Status":"ACTIVE","Approved AND Active":"YES","참고 금액 K USD":1,"Week Start":week,
      "Approval KST":week+" 10:00:00"}}
class PreviewTests(unittest.TestCase):
    def test_verified_rows_and_link(self):
        rows=p.extract([record("a0P"+"A"*12,"2026-11-06"),
                        record("a0P"+"B"*12,"2026-10-30",True,"NOT_INCLUDED")])
        text=p.render(rows,LINK)
        for term in ("읽기 전용","수정하려면","WEEKLY_TREND","Weekly Quote 편집",
                     "합산 제외","승인 1건","합산 1건","체크 제외 1건"):
            self.assertIn(term,text)
        for fake_control in ("☐","☑","| 제외 |","[견적 목록 열기"):
            self.assertNotIn(fake_control,text)
    def test_dual_currency_uses_existing_kpi_and_live_checkbox(self):
        row=record("a0P"+"A"*12,"2026-11-06")["fields"]
        kpi={"Approved Quote Count":1,"Included Quote Count":1,
             "Calculated Quote Value K USD":1,"Calculated Quote Value M KRW FX":1.5,
             "Reporting KRW Per USD":1500}
        self.assertIn("1.5 M KRW (1 K USD)",p.currency_pair([row],kpi))
        row["합산 제외"]=True
        self.assertIn("검증 대기",p.currency_pair([row],kpi))
        row["합산 제외"]=False
        kpi["Calculated Quote Value M KRW FX"]=2
        self.assertIn("검증 대기",p.currency_pair([row],kpi))

    def test_unknown_price_is_not_zero_and_partial_is_labeled(self):
        row=record("a0P"+"A"*12,"2026-11-06")["fields"]
        missing=dict(record("a0P"+"B"*12,"2026-11-06")["fields"],**{"참고 금액 K USD":None})
        kpi={"Approved Quote Count":2,"Included Quote Count":2,
             "Calculated Quote Value K USD":1,"Calculated Quote Value M KRW FX":1.5,
             "Reporting KRW Per USD":1500}
        self.assertIn("부분 집계 1/2건",p.currency_pair([row,missing],kpi))
        kpi["Calculated Quote Value K USD"]=None
        self.assertEqual(p.currency_pair([row,missing],kpi),"금액 미확인")
        self.assertNotIn("0 M KRW",p.currency_pair([row,missing],kpi))

    def test_missing_pending_price_withholds_total_not_verified_amount(self):
        from weekly_quote_review import TOTAL_AMOUNT, PENDING_AMOUNT
        row=record("a0P"+"A"*12,"2026-11-06")["fields"]
        row[TOTAL_AMOUNT]=1
        pending=record("a0P"+"B"*12,"2026-11-06")["fields"]
        pending.update({"Quote Status":"UNKNOWN","Approved AND Active":"UNVERIFIED",
                        "SFDC IsActive":"UNVERIFIED",p.AMOUNT_FIELD:None,
                        TOTAL_AMOUNT:None,PENDING_AMOUNT:None})
        kpi={"Reporting KRW Per USD":1500}
        text=p.pending_summary([row,pending],kpi)
        self.assertIn("총액 미확인 (점선 미표시)",text)
        self.assertIn("확인된 금액 1.5 M KRW (1 K USD)",text)
        self.assertIn("금액 미확인 1건",text)
        self.assertNotIn("총액 1.5",text)
        pending[TOTAL_AMOUNT]=2
        self.assertIn("총액 4.5 M KRW (3 K USD)",p.pending_summary([row,pending],kpi))
        pending[TOTAL_AMOUNT]=None
        pending["합산 제외"]=True
        self.assertIn("총액 1.5 M KRW",p.pending_summary([row,pending],kpi))

    def test_bad_source_rejected(self):
        row=record("a0P"+"A"*12,"2026-11-06")
        with self.assertRaisesRegex(SafeError,"DUPLICATE"):
            p.extract([row,row])
        with self.assertRaisesRegex(SafeError,"INVALID_EDITABLE_LINK"):
            p.render([("2026-11-06","", "k",row["fields"])],"https://example.net")
if __name__=="__main__":
    unittest.main()
