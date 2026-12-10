#!/usr/bin/env python3
import datetime as dt
import unittest
from zoneinfo import ZoneInfo
import quote_process_amount as q

QID="QID-2026-11-02-410984"
QID2="QID-2026-10-12-405295"
SF="a0P"+"A"*12
NOW=dt.datetime(2026,11,7,18,12,tzinfo=ZoneInfo("Asia/Seoul"))

def fixture(count=1):
    quotation=[
      {"SFDC Quotation ID":QID,"Quotation Product ID":"QD-1",
       "Opportunity ID":"006OPP","Active":"1",
       "Unit Price USD":"20.00","Sample Quantity":"3.00",
       "Process Name: SFDC Process ID":"PROC-1"},
      {"SFDC Quotation ID":QID,"Quotation Product ID":"QD-1",
       "Opportunity ID":"006OPP","Active":"1",
       "Unit Price USD":"0.00","Sample Quantity":"3.00",
       "Process Name: SFDC Process ID":"PROC-0"},
      {"SFDC Quotation ID":QID,"Quotation Product ID":"QD-1",
       "Opportunity ID":"006OPP","Active":"1",
       "Unit Price USD":"47.00","Sample Quantity":"2.00",
       "Process Name: SFDC Process ID":"PROC-2"}]
    opportunities=[{"Opportunity ID":"006OPP",
                    "Opportunity Owner":"Kim Taehoon","Amount Currency":"KRW"}]
    approvals=[{"Approval KST":"2026-11-04 13:00:00",
                "Quotation Name":QID+" sales approved",
                "Quote Status":"ACTIVE","Approved AND Active":"YES",
                "SFDC Record ID":SF}]
    return {"SFDC Email Quotation Raw":quotation,
            "SFDC Email Opportunities Raw":opportunities,
            "SFDC Quote Export":[{"Salesforce Record ID":SF+"XYZ",
                "IsActive":"1","CurrencyIsoCode":"USD",
                "Opportunity ID":"006OPP","Exported At KST":"2026-11-07 12:00:08 KST",
                "Exclude Tax After Discount USD":""}],
            "Quote Approval Dedup":approvals,
            "Quote Portfolio":[{"Quote QID":QID,
                                "Salesforce Quote ID (18)":SF+"XYZ","Quote USD":"154.00"}],
            "SFDC Email Ingest Audit":[], "SFDC Weekly Overview":[
                {"week_start":"2026-10-30","week_end":"2026-11-05",
                 "quotation_approvals":str(count),"krw_per_usd":"1500"}]}

def finalize(src):
    audits=[]
    for entity,tab,key in (("Quotation","SFDC Email Quotation Raw","SFDC Quotation ID"),
                           ("Opportunities","SFDC Email Opportunities Raw","Opportunity ID")):
        rows=src[tab]
        audits.append({"Entity":entity,"Source Received KST":"2026-11-07 12:00:07 KST",
            "Rows":str(len(rows)),"Unique IDs":str(len({r[key] for r in rows})),
            "State":"STAGED_NOT_PROMOTED","Source Kind":"QQ IMAP",
            "Content SHA256":q.exact_source_sha(rows)})
    src["SFDC Email Ingest Audit"]=audits
    return src

def header_fixture(active="1",price="123.45",stamp="2026-11-07 12:00:07 KST"):
    src=finalize(fixture())
    src[q.HEADER_TAB]=[{q.HEADER_QID:QID,q.HEADER_SFID:SF+"XYZ",
       q.HEADER_NAME:"Synthetic descriptive project",q.HEADER_PRICE:price,
       "Opportunity ID":"006OPP","Active":active}]
    src["SFDC Email Ingest Audit"].append({"Entity":q.HEADER_ENTITY,"Source Received KST":stamp,
       "Rows":"1","Unique IDs":"1","State":"STAGED_NOT_PROMOTED","Source Kind":"QQ IMAP",
       "Content SHA256":q.exact_source_sha(src[q.HEADER_TAB])})
    return src

def upload_fixture(price="123.45",stamp="2026-11-07 13:00:00"):
    src=header_fixture(price=price)
    src[q.HEADER_UPLOAD_TAB]=src.pop(q.HEADER_TAB)
    src["SFDC Email Ingest Audit"].pop()
    fname="Synthetic quote-"+stamp.replace(" ","-").replace(":","-")+".xls"
    src[q.HEADER_UPLOAD_AUDIT]=[{"Source Kind":"USER_UPLOAD","Source File":fname,
        q.HEADER_UPLOAD_STAMP:stamp,"Rows":"1","Unique QID":"1","Unique SFDC Record ID":"1",
        "Original File SHA256":"a"*64,"Content SHA256":q.exact_source_sha(src[q.HEADER_UPLOAD_TAB]),
        "State":"STAGED_USER_UPLOAD","Timestamp Evidence":"Filename only; not QQ delivery evidence"}]
    return src

class UploadHeaderTests(unittest.TestCase):
    def test_uploaded_snapshot_uses_actual_name_price_and_provenance(self):
        import weekly_quote_review as review
        src=upload_fixture(price="0")
        headers,state=q.verified_quote_headers(src,NOW)
        self.assertEqual(state,"HEADER_VERIFIED")
        self.assertEqual(headers["origin"],"USER_UPLOAD")
        row=review.review_rows(src,now=NOW)[0]
        self.assertEqual(row["Quotation Name"],"Synthetic descriptive project")
        self.assertEqual(row["참고 금액 K USD"],0)
        self.assertEqual(row["금액 근거"],q.HEADER_UPLOAD_EVIDENCE)
        self.assertEqual(row["Active Evidence Source"],q.HEADER_UPLOAD_ACTIVE)

    def test_newer_snapshot_wins_without_combining_or_spoofing(self):
        src=upload_fixture()
        old=header_fixture(price="999")
        src[q.HEADER_TAB]=old[q.HEADER_TAB]
        src["SFDC Email Ingest Audit"].append(old["SFDC Email Ingest Audit"][-1])
        self.assertEqual(q.verified_quote_headers(src,NOW)[0]["origin"],"USER_UPLOAD")
        src["SFDC Email Ingest Audit"][-1]["Source Received KST"]="2026-11-07 14:00:00 KST"
        self.assertEqual(q.verified_quote_headers(src,NOW)[0]["origin"],"QQ IMAP")

    def test_stale_or_mismatched_upload_does_not_certify(self):
        src=upload_fixture()
        src[q.HEADER_UPLOAD_TAB][0][q.HEADER_PRICE]="987"
        self.assertEqual(q.verified_quote_headers(src,NOW),(None,"HEADER_CONTENT_OR_COUNT_MISMATCH"))
        src=upload_fixture()
        src[q.HEADER_UPLOAD_AUDIT][0]["Source Kind"]="QQ IMAP"
        self.assertEqual(q.verified_quote_headers(src,NOW),(None,"HEADER_STALE_OR_UNTRUSTED"))
        src=upload_fixture()
        self.assertIsNone(q.verified_quote_headers(src,NOW+dt.timedelta(days=3))[0])
        src=upload_fixture()
        src["Quote Approval Dedup"][0]["Approval KST"]="2026-11-07 15:00:00"
        header,_=q.verified_quote_headers(src,NOW)
        self.assertEqual(q.header_match(header,src["Quote Approval Dedup"][0]),(None,"HEADER_PRE_APPROVAL"))

class HeaderReportTests(unittest.TestCase):
    def test_nonpadded_hour_and_reapproval_latest_are_normalized(self):
        old={"AMEA Quotation ID":"AMEA2026110501","SFDC Record ID":SF,
             "Quotation Name":QID,"Approval KST":"2026-11-04 9:30:00"}
        newer={**old,"SFDC Record ID":"a0P"+"B"*12,"Quotation Name":QID2,
               "Approval KST":"2026-11-04 10:00:00"}
        latest,history=q.latest_approval_partition([old,newer],require_amea=True)
        self.assertEqual(latest[0]["Quotation Name"],QID2)
        self.assertEqual(history[0]["Approval KST"],"2026-11-04 09:30:00")

    def test_new_report_discounts_authoritative_and_display_name_with_exact_version(self):
        import weekly_quote_review as review
        import sales_metrics_sync as m
        src=header_fixture()
        rows,_=q.weekly_calculations(src,NOW)
        self.assertEqual(rows["2026-10-30"]["candidate_usd"],q.D("123.45"))
        r=review.review_rows(src,now=NOW)[0]
        self.assertEqual(r["Quote Name"],QID+" sales approved")
        self.assertEqual(r["Quotation Name"],"Synthetic descriptive project")
        self.assertEqual(r["금액 근거"],q.HEADER_EVIDENCE)
        self.assertEqual(r["참고 금액 K USD"],0.1234)
        self.assertEqual(m.weekly_rows(src,now=NOW)[0]["Calculated Quote Value K USD"],0.1234)

    def test_inactive_zero_price_and_preapproval_match(self):
        import weekly_quote_review as review
        inactive=header_fixture(active="0")
        r=review.review_rows(inactive,now=NOW)[0]
        self.assertEqual(r["Quote Status"],"INACTIVE")
        self.assertIsNone(r["참고 금액 K USD"])
        zero=header_fixture(price="0")
        self.assertEqual(review.review_rows(zero,now=NOW)[0]["참고 금액 K USD"],0)
        early=header_fixture()
        early["Quote Approval Dedup"][0]["Approval KST"]="2026-11-07 13:00:00"
        r=review.review_rows(early,now=NOW)[0]
        self.assertEqual(r["Quote Status"],"UNKNOWN")
        self.assertEqual(r["Quotation Name"],"")
        self.assertIsNone(r["참고 금액 K USD"])

    def test_invalid_hash_or_wrong_version_never_copies_name_or_price(self):
        import weekly_quote_review as review
        src=header_fixture()
        src[q.HEADER_TAB][0][q.HEADER_NAME]="not hash verified"
        r=review.review_rows(src,now=NOW)[0]
        self.assertEqual(r["Quotation Name"],"")
        self.assertEqual(r["참고 금액 K USD"],0.154)
        src=header_fixture()
        src[q.HEADER_TAB][0][q.HEADER_SFID]="a0P"+"B"*12
        src["SFDC Email Ingest Audit"][-1]["Content SHA256"]=q.exact_source_sha(src[q.HEADER_TAB])
        r=review.review_rows(src,now=NOW)[0]
        self.assertEqual(r["Quote Status"],"UNKNOWN")
        self.assertIsNone(r["참고 금액 K USD"])

class ProcessQuoteTests(unittest.TestCase):
    def test_sum_all_distinct_positive_processes_not_max_product(self):
        data=finalize(fixture())
        sums,stats=q.process_totals(data["SFDC Email Quotation Raw"])
        self.assertEqual(sums[QID]["amount_usd"],q.D("154.00"))
        self.assertEqual(stats["unique_quote_ids"],1)
        self.assertEqual(stats["candidate_quote_ids"],1)
        self.assertEqual(stats["hold_reasons"],{})
        rows,report=q.weekly_calculations(data,NOW)
        self.assertEqual(report["source_state"],"SOURCE_QQ_REPORT_VERIFIED")
        self.assertEqual(rows["2026-10-30"]["calculated_count"],1)
        self.assertEqual(rows["2026-10-30"]["hist_parity_count"],1)
        self.assertEqual(rows["2026-10-30"]["candidate_usd"],q.D("154.00"))
        self.assertEqual(rows["2026-10-30"]["amount_by_sid"][SF],q.D("154.00"))

    def test_pending_price_is_separate_and_strict_verified_amount_unchanged(self):
        data=fixture()
        for row in data["SFDC Email Quotation Raw"]:
            row["Active"]=""
        data=finalize(data)
        strict,_=q.weekly_calculations(data,NOW)
        provisional,_=q.weekly_calculations(data,NOW,allow_pending=True)
        self.assertEqual(strict["2026-10-30"]["calculated_count"],0)
        self.assertEqual(provisional["2026-10-30"]["amount_by_sid"][SF],q.D("154"))
        data["SFDC Email Quotation Raw"][0]["Active"]="0"
        data=finalize(data)
        result,_=q.weekly_calculations(data,NOW,allow_pending=True)
        self.assertEqual(result["2026-10-30"]["calculated_count"],0)
        for row in data["SFDC Email Quotation Raw"]:
            row["Active"]=""
        data["SFDC Email Opportunities Raw"][0]["Opportunity Owner"]="Other"
        result,_=q.weekly_calculations(finalize(data),NOW,allow_pending=True)
        self.assertEqual(result["2026-10-30"]["calculated_count"],0)

    def test_same_process_id_with_different_price_is_additional_charge(self):
        data=fixture()
        data["SFDC Email Quotation Raw"][2]["Process Name: SFDC Process ID"]="PROC-1"
        data["Quote Portfolio"][0]["Quote USD"]="154.00"
        data=finalize(data)
        results,_=q.weekly_calculations(data,NOW)
        self.assertEqual(results["2026-10-30"]["calculated_count"],1)

    def test_duplicate_exact_priced_process_fails_closed(self):
        data=fixture()
        data["SFDC Email Quotation Raw"].append(dict(data["SFDC Email Quotation Raw"][0]))
        data=finalize(data)
        results,source=q.weekly_calculations(data,NOW)
        self.assertEqual(source["hold_reasons"]["EXACT_DUPLICATE_CHARGE"],1)
        self.assertEqual(results["2026-10-30"]["calculated_count"],0)
        self.assertEqual(results["2026-10-30"]["issues"]["no_safe_priced_quote"],1)

    def test_zero_cost_lines_are_not_zero_value_quote(self):
        data=fixture()
        for row in data["SFDC Email Quotation Raw"]:
            row["Unit Price USD"]="0"
        data=finalize(data)
        results,source=q.weekly_calculations(data,NOW)
        self.assertEqual(source["hold_reasons"]["NO_POSITIVE_PROCESS_PRICE"],1)
        self.assertEqual(results["2026-10-30"]["calculated_count"],0)

    def test_historic_mismatch_blocks_without_arbitrary_fx(self):
        data=fixture()
        data["Quote Portfolio"][0]["Quote USD"]="983.33"
        data=finalize(data)
        results,_=q.weekly_calculations(data,NOW)
        self.assertEqual(results["2026-10-30"]["calculated_count"],0)
        self.assertEqual(results["2026-10-30"]["issues"]["historic_amount_disagrees"],1)

    def test_no_historic_portfolio_yet_calculated_with_provenance(self):
        data=fixture()
        data["Quote Portfolio"]=[]
        data=finalize(data)
        results,_=q.weekly_calculations(data,NOW)
        self.assertEqual(results["2026-10-30"]["calculated_count"],1)
        self.assertEqual(results["2026-10-30"]["without_historic_count"],1)

    def test_two_quotes_one_unverified_opportunity(self):
        data=fixture(count=2)
        more=[dict(r) for r in data["SFDC Email Quotation Raw"]]
        for row in more:
            row["SFDC Quotation ID"]=QID2
        data["SFDC Email Quotation Raw"]+=more
        data["Quote Approval Dedup"].append(
            {"Approval KST":"2026-11-04 15:00:00",
             "Quotation Name":QID2, "SFDC Record ID":"a0P"+"B"*12})
        data["SFDC Email Opportunities Raw"][0]["Opportunity Owner"]="Unknown"
        data=finalize(data)
        results,source=q.weekly_calculations(data,NOW)
        self.assertEqual(source["candidate_quote_ids"],2)
        self.assertEqual(results["2026-10-30"]["calculated_count"],0)
        self.assertEqual(results["2026-10-30"]["issues"]["opportunity_owner_unverified_or_other"],2)

    def test_sha_and_coverage_must_match_original_report(self):
        data=finalize(fixture())
        self.assertEqual(q.validate_source(data,NOW),"SOURCE_QQ_REPORT_VERIFIED")
        data["SFDC Email Quotation Raw"][0]["Unit Price USD"]="9999.00"
        self.assertEqual(q.validate_source(data,NOW),"WITHHELD_3REPORT_SHA_MISMATCH")
        data=finalize(fixture())
        data["SFDC Email Ingest Audit"][0]["Rows"]="4"
        self.assertEqual(q.validate_source(data,NOW),"WITHHELD_3REPORT_COVERAGE_MISMATCH")
        data=finalize(fixture())
        data["SFDC Email Ingest Audit"][0]["Source Received KST"]="2026-10-24 12:00:00 KST"
        self.assertEqual(q.validate_source(data,NOW),"WITHHELD_3REPORT_STALE")

    def test_quote_qid_requires_exact_one(self):
        self.assertIsNone(q.quote_id(QID+" "+QID2))
        self.assertEqual(q.quote_id("Approval "+QID),QID)
        self.assertIsNone(q.sf15("not-a-salesforce-record"))
        self.assertEqual(q.week_for("2026-11-05 12:00:00"),"2026-10-30")
        self.assertEqual(q.week_for("2026-11-07 12:00:00"),"2026-11-06")

if __name__=="__main__":
    unittest.main()
