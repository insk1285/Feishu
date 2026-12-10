#!/usr/bin/env python3
import unittest
from unittest import mock
import weekly_quote_review as q
from qq_mail_ingest import SafeError

A="a0P"+"A"*12
B="a0P"+"B"*12
C="a0P"+"C"*12
NOW=q.dt.datetime(2026,11,7,16,0,tzinfo=q.KST)

def source():
    return {"Quote Approval Dedup":[
        {"SFDC Record ID":A,"Approval KST":"2026-11-05 10:00:00",
         "Quotation Name":"Active A","Quote Status":"ACTIVE","Approved AND Active":"YES"},
        {"SFDC Record ID":B,"Approval KST":"2026-11-05 11:00:00",
         "Quotation Name":"Inactive B","Quote Status":"INACTIVE","Approved AND Active":"NO"},
        {"SFDC Record ID":C,"Approval KST":"2026-11-05 12:00:00",
         "Quotation Name":"Unknown C","Quote Status":"UNKNOWN","Approved AND Active":"UNVERIFIED"},
    ],"SFDC Quote Export":[
        {"Salesforce Record ID":A+"XYZ","IsActive":"1",
         "Exported At KST":"2026-11-07 12:00:08 KST"},
        {"Salesforce Record ID":B+"XYZ","IsActive":"0",
         "Exported At KST":"2026-11-07 12:00:08 KST"},
    ]}

class PolicyTests(unittest.TestCase):
    def test_status_and_manual_checkbox(self):
        rows=q.review_rows(source(),now=NOW)
        by_id={r["SFDC Record ID"]:r for r in rows}
        self.assertEqual(len(rows),3)
        self.assertEqual(by_id[A]["합산 상태"],q.INCLUDED)
        self.assertTrue(all(row["실시간 집계용 건수"]==1 for row in rows))
        self.assertEqual(by_id[B]["제외 이유"],"NOT_ACTIVE")
        self.assertEqual(by_id[C]["제외 이유"],"ACTIVE_NOT_VERIFIED")
        approved,include=q.membership(rows)
        self.assertEqual(len(approved["2026-10-30"]),3)
        self.assertEqual(include["2026-10-30"],{A})
        checked=q.review_rows(source(),{"QUOTE_REVIEW:"+A:True},now=NOW)
        a=next(r for r in checked if r["SFDC Record ID"]==A)
        self.assertEqual(a["제외 이유"],"MANUAL_EXCLUDED")
        self.assertEqual(len(q.membership(checked)[1]["2026-10-30"]),0)

    def test_pending_stack_fields_and_transition_preserve_total(self):
        import test_quote_process_amount as f
        src=f.fixture()
        for row in src["SFDC Email Quotation Raw"]:
            row["Active"]=""
        pending=q.review_rows(f.finalize(src),now=f.NOW)[0]
        self.assertEqual(pending[q.PENDING_COUNT],1)
        self.assertEqual(pending[q.VERIFIED_COUNT],0)
        self.assertIsNone(pending["참고 금액 K USD"])
        self.assertEqual(pending[q.PENDING_AMOUNT],0.154)
        self.assertEqual(pending[q.TOTAL_AMOUNT],0.154)
        for row in src["SFDC Email Quotation Raw"]:
            row["Active"]="1"
        verified=q.review_rows(f.finalize(src),now=f.NOW)[0]
        self.assertEqual(verified[q.PENDING_COUNT],0)
        self.assertEqual(verified[q.VERIFIED_COUNT],1)
        self.assertEqual(verified[q.TOTAL_AMOUNT],pending[q.TOTAL_AMOUNT])
        self.assertIsNone(verified[q.PENDING_AMOUNT])
        held=q.review_rows(source(),now=NOW)[2]
        self.assertEqual(held[q.PENDING_COUNT],1)
        self.assertIsNone(held[q.TOTAL_AMOUNT])

    def test_conflicting_active_sources_fail_closed(self):
        data=source()
        data["SFDC Quote Export"][0]["IsActive"]="0"
        r=q.review_rows(data,now=NOW)[0]
        self.assertEqual(r["합산 상태"],q.NOT_INCLUDED)
        data=source()
        data["SFDC Quote Export"]=data["SFDC Quote Export"][1:]
        self.assertEqual(q.review_rows(data,now=NOW)[0]["제외 이유"],"ACTIVE_NOT_VERIFIED")

    def test_latest_amea_keeps_suffix_and_retires_older_quote_even_if_active(self):
        data=source()
        a,b,c=data["Quote Approval Dedup"]
        a.update({"AMEA Quotation ID":"AMEA2026110501","Quotation Name":"QID-2026-11-05-100"})
        b.update({"AMEA Quotation ID":"AMEA2026110501","Quotation Name":"QID-2026-11-06-200",
                  "Approval KST":"2026-11-06 11:00:00"})
        c.update({"AMEA Quotation ID":"AMEA2026110501-01","Quotation Name":"QID-2026-11-05-300"})
        rows=q.review_rows(data,{"QUOTE_REVIEW:"+A:True},now=NOW)
        by={r["SFDC Record ID"]:r for r in rows}
        self.assertEqual(by[A][q.VERSION_FIELD],q.SUPERSEDED)
        self.assertEqual(by[A]["Chart Window"],q.SUPERSEDED)
        self.assertEqual(by[A]["실시간 집계용 건수"],0)
        self.assertIsNone(by[A]["참고 금액 K USD"])
        self.assertEqual(by[B][q.VERSION_FIELD],q.LATEST)
        self.assertEqual(by[C][q.VERSION_FIELD],q.LATEST)
        self.assertEqual(q.membership(rows)[0],{"2026-11-06":{B},"2026-10-30":{C}})
        b["Approval KST"]=a["Approval KST"]
        with self.assertRaisesRegex(RuntimeError,"LATEST_TIMESTAMP_CONFLICT"):
            q.review_rows(data,now=NOW)

    def test_duplicate_ids_fail_closed(self):
        data=source()
        data["Quote Approval Dedup"].append(dict(data["Quote Approval Dedup"][0]))
        with self.assertRaisesRegex(SafeError,"DUPLICATE_APPROVAL_ID"):
            q.review_rows(data,now=NOW)

    def test_checkbox_readback_and_untouched_user_field(self):
        row=q.review_rows(source(),now=NOW)[0]
        old={**row,"합산 상태":"NOT_INCLUDED","제외 이유":"MANUAL_EXCLUDED",
             "합산 제외":True}
        record={"record_id":"recOld","fields":old}
        after={"record_id":"recOld","fields":{**row,"합산 제외":True}}
        with mock.patch.object(q,"list_all",return_value=[after]),\
             mock.patch.object(q,"api",return_value={"records":[{}]}) as api:
            result=q.sync_review("tok","/t",[row],[record],"now")
        self.assertTrue(result[row["Source Key"]])
        writes=api.call_args.kwargs["data"]["records"][0]["fields"]
        self.assertNotIn(q.CHECKBOX,writes)
        self.assertEqual(writes["합산 상태"],"INCLUDED")

    def test_fresh_authenticated_quotation_active_proves_four_without_old_export(self):
        records=[]
        quotes=[]
        for i in range(4):
            sid="a0P"+str(i)*12
            qid="QID-2026-11-09-41286"+str(i)
            records.append({"SFDC Record ID":sid,"Quotation Name":qid,
                "Approval KST":"2026-11-09 18:00:00",
                "Quote Status":"UNKNOWN","Approved AND Active":"UNVERIFIED"})
            quotes.extend([{"SFDC Quotation ID":qid,"Active":"1"},
                           {"SFDC Quotation ID":qid,"Active":"1"}])
        data={"Quote Approval Dedup":records,
              "SFDC Quote Export":[],
              "SFDC Email Quotation Raw":quotes,
              "SFDC Email Ingest Audit":[{"Entity":"Quotation",
                  "Source Received KST":"2026-11-09 17:00:23 KST"}]}
        current=q.dt.datetime(2026,11,9,21,0,tzinfo=q.KST)
        with mock.patch.object(q,"validate_source",return_value="SOURCE_QQ_REPORT_VERIFIED"):
            listed=q.review_rows(data,now=current)
        self.assertEqual(len(listed),4)
        self.assertTrue(all(x["합산 상태"]==q.INCLUDED for x in listed))
        self.assertTrue(all(x["Active Evidence Source"]=="QQ_3REPORT_VERIFIED"
                            for x in listed))
        self.assertEqual(len(q.membership(listed)[1]["2026-11-06"]),4)

    def test_stale_export_and_stale_mail_mean_no_value_not_zero(self):
        data=source()
        old=q.dt.datetime(2026,11,9,21,0,tzinfo=q.KST)
        with mock.patch.object(q,"validate_source",return_value="WITHHELD_3REPORT_STALE"):
            rows=q.review_rows(data,now=old)
        self.assertTrue(all(r["제외 이유"]=="ACTIVE_NOT_VERIFIED" for r in rows))
        self.assertTrue(all(r["SFDC IsActive"]=="UNVERIFIED" for r in rows))

    def test_conflicting_quotation_active_rows_are_not_certified(self):
        data={"Quote Approval Dedup":[{"SFDC Record ID":A,
               "Approval KST":"2026-11-09 18:00:00",
               "Quotation Name":"QID-2026-11-09-412860"}],
              "SFDC Email Quotation Raw":[
                  {"SFDC Quotation ID":"QID-2026-11-09-412860","Active":"1"},
                  {"SFDC Quotation ID":"QID-2026-11-09-412860","Active":"0"}],
              "SFDC Email Ingest Audit":[{"Entity":"Quotation",
                "Source Received KST":"2026-11-09 17:00:23 KST"}]}
        with mock.patch.object(q,"validate_source",return_value="SOURCE_QQ_REPORT_VERIFIED"):
            row=q.review_rows(data,now=NOW)[0]
        self.assertEqual(row["제외 이유"],"ACTIVE_NOT_VERIFIED")
        self.assertEqual(row["Active Evidence Source"],"NO_VALUE")

    def test_recent_five_week_grid_and_context_verified(self):
        import test_quote_process_amount as fixture
        src=fixture.fixture(count=1)
        for row in src["SFDC Email Quotation Raw"]:
            row["Account Name: Account Name"]="Korea Sample University"
            row["Opportunity Name: Opportunity Name"]="Project RNA"
            row["Quote Process Name"]="Sequencing"
        src["SFDC Weekly Overview"]=[
            {"week_start":(fixture.dt.date(2026,10,2)+
                 fixture.dt.timedelta(days=7*i)).isoformat(),
             "weekly_basis":("FRI_THU_IN_PROGRESS" if i==5
                             else "FRI_THU_CSS_EXISTING")}
            for i in range(6)]
        src=fixture.finalize(src)
        items=q.review_rows(src,now=fixture.NOW)
        self.assertEqual(len(items),1)
        row=items[0]
        self.assertEqual(row["기관"],"Korea Sample University")
        self.assertEqual(row["Opportunity"],"Project RNA")
        self.assertEqual(row["서비스·공정"],"Sequencing")
        self.assertEqual(row["참고 금액 K USD"],0.154)
        self.assertEqual(row["실시간 집계용 건수"],1)
        self.assertEqual(row["참고 견적 USD"],"USD 154.00")
        self.assertEqual(row["금액 근거"],"SOURCE_QQ_PROCESS_OWNER_PARITY")
        self.assertEqual(row["Chart Window"],"RECENT_4_PLUS_CURRENT")
        self.assertEqual(q.chart_window_weeks(src,fixture.NOW),
                         {"2026-10-09","2026-10-16","2026-10-23","2026-10-30","2026-11-06"})
        self.assertTrue(q.equal_source(row,dict(row)))
        self.assertTrue(q.equal_source({**row,"참고 금액 K USD":0.154},
                                       dict(row)))

    def test_real_usd_precision_never_false_zero(self):
        self.assertEqual(q.format_quote_usd(q.D("154.0000")),"USD 154.00")
        self.assertEqual(q.format_quote_usd(q.D("0.0004")),"USD 0.0004")
        self.assertEqual(q.format_quote_usd(q.D("0.01")),"USD 0.01")
        self.assertEqual(q.format_quote_usd(None),"NO_VALUE")

    def test_unverified_amount_is_empty_and_checkbox_preserved(self):
        data=source()
        a=q.review_rows(data,now=NOW)[0]
        self.assertIsNone(a["참고 금액 K USD"])
        self.assertEqual(a["참고 견적 USD"],"NO_VALUE")
        self.assertEqual(a["금액 근거"],"NO_VALUE")
        self.assertTrue(q.equal_source({**a,"참고 금액 K USD":None},a))

    def test_strict_override_reader(self):
        self.assertTrue(q.checkbox(True))
        self.assertTrue(q.checkbox("true"))
        self.assertFalse(q.checkbox("FALSE"))
        self.assertFalse(q.checkbox(""))
        with self.assertRaisesRegex(SafeError,"UNEXPECTED_SOURCE_KEY"):
            q.read_overrides([{"fields":{"Source Key":"OTHER"}}])

if __name__=="__main__":
    unittest.main()
