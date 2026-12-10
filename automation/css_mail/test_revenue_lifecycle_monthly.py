"""Offline reconciliation: Actual + verified open Statements + unmatched Forecast."""
import datetime as dt
import unittest
from revenue_lifecycle_monthly import compute,reconcile_pending,assert_written_totals,merge_recomputed_with_forecast_retirements,HEAD

def invoice(number,amount):
    return [number,str(amount),"AMEA2026092127","H209SC260910566","SQ",
            "TAX INVOICE-"+number+"-H209SC260910566-SQ-AMEA2026092127-KRW"+str(amount)+".00.pdf",
            "❗️Notice: Invoice Issued & Statement Confirmed – J001-X209SC260910566-Z01 -"+number+
            " - H209SC260910566 - AMEA2026092127",
            "2026-10-28T12:00:00+08:00","40000","INBOX|1776302013|40000",
            "FILENAME_PARSED","2026-10-28T13:00:00+00:00"]

def project(x,billing,estimate=0,open_j="",pending="",verified="NO_OPEN_STATEMENT"):
    r=[""]*24
    r[0]=x
    r[12]="2026-10"
    r[16]=billing;r[17]=estimate;r[20]=open_j;r[22]=pending;r[23]=verified
    return r

class RevenueLifecycleTests(unittest.TestCase):
    def test_forecast_only_old_month_is_zeroed_and_explicitly_retired(self):
        previous=[list(HEAD),
                  ["2026-10",1000000,0,0,1000000,1,0,0,0,0,
                   "INVOICES_VERIFIED_FORECAST_ESTIMATED","OLD"],
                  ["2027-02",0,0,800000,800000,0,0,0,1,0,
                   "INVOICES_VERIFIED_FORECAST_ESTIMATED","OLD"]]
        current=[list(HEAD),
                 ["2026-10",1000000,0,0,1000000,1,0,0,0,0,
                  "INVOICES_VERIFIED_FORECAST_ESTIMATED","NEW"]]
        updated=merge_recomputed_with_forecast_retirements(
            previous,current,"2026-11-18 11:20:00 KST")
        self.assertEqual(len(updated),len(previous))
        old_only=next(r for r in updated[1:] if r[0]=="2027-02")
        self.assertEqual(old_only[1:10],[0]*9)
        self.assertEqual(old_only[10],"FORECAST_RETIRED_NO_CURRENT_SOURCE")
        self.assertEqual(old_only[11],"2026-11-18 11:20:00 KST")
        self.assertEqual(updated[1],current[1])
        # Repeated execution cannot reintroduce an old forecast.
        second=merge_recomputed_with_forecast_retirements(
            updated,current,"2026-11-18 11:25:00 KST")
        self.assertEqual(second[-1][1:10],[0]*9)

    def test_protected_invoice_pending_or_open_statement_never_disappears(self):
        current=[list(HEAD),["2026-10",1000,0,0,1000,1,0,0,0,0,"Q","NOW"]]
        for column in (1,2,5,6,7,9):
            old_row=["2026-11",0,0,500,500,0,0,0,1,0,"Q","OLD"]
            old_row[column]=1
            with self.subTest(column=column):
                with self.assertRaisesRegex(RuntimeError,"FINANCIAL_EVIDENCE_BLOCK"):
                    merge_recomputed_with_forecast_retirements(
                        [list(HEAD),old_row],current,"NOW")

    def test_verified_last_pending_month_retirement(self):
        from revenue_lifecycle_monthly import cancelled_pending_month_proof
        from statement_cancelled_monthly_audit import pending_cancelled_keys
        key="J001-X209SC260910567-Z01"
        def mail(subject,uid,stamp):
            row=[""]*18
            row[2]=uid;row[3]="INBOX";row[4]="123";row[5]=stamp
            row[6]="css@novogene-amea.com";row[9]=subject;row[15]="INBOUND"
            return row
        notice="2026-10-28T10:00:00+09:00"
        subject="Statement Ready For Confirmation – "+key
        messages=[["ingest_key"],mail(subject,"10",notice),
                  mail("Statement Cancelled – "+key,"11","2026-11-02T10:00:00+09:00")]
        events=pending_cancelled_keys(messages,[["invoice_number"]],with_evidence=True)
        statements=[["statement_key"],[key,key[5:],"J001","220000","KRW",notice,"10","123",
                    "AMOUNT_VERIFIED","2026-10-29T12:00:00+09:00",subject]]
        header=[""]*15;header[6]="Statement State";header[14]="Statement ID"
        record=[""]*15;record[2]=key[5:];record[5]="220000"
        record[6]="STATEMENT_CANCELLED_UNISSUED";record[11]="CANCELLED_NO_PENDING_NO_ACTUAL"
        record[14]=key
        proof=cancelled_pending_month_proof(statements,[header,record],events,messages)
        old=[HEAD,["2026-10",0,220000,0,220000,0,1,0,0,0,"Q","2026-11-01 12:00:00 KST"]]
        current=[HEAD,["2026-11",1000,0,0,1000,1,0,0,0,0,"Q","NOW"]]
        stamp="2026-11-03 12:00:00 KST"
        prior={"2026-10":(old[1][11],{key:220000})}
        result=merge_recomputed_with_forecast_retirements(old,current,stamp,proof,prior)
        self.assertEqual(result[1][1:10],[0]*9)
        self.assertEqual(result[1][10],"PENDING_RETIRED_VERIFIED_CANCELLATION")
        self.assertEqual(merge_recomputed_with_forecast_retirements(result,current,stamp,proof),result)
        for missing in ({},{"2026-10":(old[1][11],{"J002-"+key[5:]:220000})},
                        {"2026-10":("2026-11-01 11:00:00 KST",{key:220000})}):
            with self.assertRaisesRegex(RuntimeError,"FINANCIAL_EVIDENCE_BLOCK"):
                merge_recomputed_with_forecast_retirements(old,current,stamp,proof,missing)
        for col in (1,2,3,5,6,7,8,9):
            changed=[HEAD,list(old[1])];changed[1][col]+=1
            with self.subTest(col=col), self.assertRaisesRegex(RuntimeError,"FINANCIAL_EVIDENCE_BLOCK"):
                merge_recomputed_with_forecast_retirements(changed,current,stamp,proof,prior)
        late=[HEAD,list(old[1])];late[1][11]="2026-11-02 12:00:00 KST"
        with self.assertRaisesRegex(RuntimeError,"FINANCIAL_EVIDENCE_BLOCK"):
            merge_recomputed_with_forecast_retirements(late,current,stamp,proof,prior)
        statements[1][6]="99"
        self.assertEqual(cancelled_pending_month_proof(statements,[header,record],events,messages),{})
        with self.assertRaisesRegex(RuntimeError,"FINANCIAL_EVIDENCE_BLOCK"):
            merge_recomputed_with_forecast_retirements(old,current,stamp,{})

    def test_membership_history_preserves_changes_and_unknowns(self):
        from revenue_lifecycle_monthly import membership_history,membership_index
        key="J001-X209SC260910567-Z01"
        row=["2026-10",0,220000,0,220000,0,1,0,0,0,"Q","2026-11-01 12:00:00 KST"]
        history=membership_history([], [HEAD,row], {"2026-10":{key:220000}})
        self.assertEqual(membership_index(history)["2026-10"],(row[11],{key:220000}))
        row[11]="2026-11-01 13:00:00 KST"
        history=membership_history(history,[HEAD,row],{"2026-10":{key:220000}})
        self.assertEqual(len(history),2)
        row[2]=row[4]=0;row[7]=1;row[11]="2026-11-01 14:00:00 KST"
        with self.assertRaisesRegex(RuntimeError,"TOTAL_MISMATCH"):
            membership_history(history,[HEAD,row],{})
        changed=membership_history(history,[HEAD,row],{"2026-10":{key:None}})
        self.assertEqual(len(changed),3)
        self.assertEqual(changed[1],history[1])
        self.assertEqual(membership_index(changed)["2026-10"][1],{key:None})
        with self.assertRaisesRegex(RuntimeError,"TIME_CONFLICT"):
            membership_history(changed,[HEAD,row],{"2026-10":{"J002-"+key[5:]:None}})

    def test_new_source_month_replaces_old_retired_month(self):
        old=[list(HEAD),["2027-02",0,0,0,0,0,0,0,0,0,
                        "FORECAST_RETIRED_NO_CURRENT_SOURCE","OLD"]]
        new=[list(HEAD),["2027-02",0,0,100,100,0,0,0,1,0,
                        "INVOICES_VERIFIED_FORECAST_ESTIMATED","NOW"]]
        result=merge_recomputed_with_forecast_retirements(old,new,"NOW")
        self.assertEqual(result,new)

    def test_month_merge_rejects_duplicates_invalid_dates_or_numbers(self):
        old=[list(HEAD),["2027-02",0,0,100,100,0,0,0,1,0,"Q","OLD"]]
        with self.assertRaisesRegex(RuntimeError,"DUPLICATE_OR_MISSING_MONTH"):
            merge_recomputed_with_forecast_retirements(
                old,[list(HEAD),old[1],old[1]],"NOW")
        with self.assertRaisesRegex(RuntimeError,"MONTH_INVALID"):
            merge_recomputed_with_forecast_retirements(
                [list(HEAD),["2027-99"]], [list(HEAD),["2026-10"]],"NOW")
        malformed=list(old[1]);malformed[1]="AMOUNT_UNKNOWN"
        with self.assertRaisesRegex(RuntimeError,"NUMBER_UNVERIFIED"):
            merge_recomputed_with_forecast_retirements(
                [list(HEAD),malformed],[list(HEAD),["2026-10"]],"NOW")

    def test_monthly_snapshot_timestamp_must_be_materialized(self):
        expected=[HEAD,["2026-11",1000,0,200,1200,1,0,0,1,0,
                        "INVOICES_VERIFIED_FORECAST_ESTIMATED",
                        "2026-11-17 21:35:00 KST"]]
        observed=[HEAD,list(expected[1])]
        assert_written_totals(expected,observed)
        observed[1][11]="2026-11-14 19:45:59 KST"
        with self.assertRaisesRegex(RuntimeError,"MONTHLY_WRITE_SNAPSHOT_MISMATCH"):
            assert_written_totals(expected,observed)
        observed[1][11]=""
        with self.assertRaisesRegex(RuntimeError,"MONTHLY_WRITE_SNAPSHOT_MISMATCH"):
            assert_written_totals(expected,observed)
        observed[1][11]=expected[1][11]
        expected[1][11]=""
        with self.assertRaisesRegex(RuntimeError,"MONTHLY_WRITE_SNAPSHOT_MISMATCH"):
            assert_written_totals(expected,observed)

    def test_monthly_snapshot_formatting_does_not_hide_amount_mismatch(self):
        expected=[HEAD,["2026-11",1000,0,200,1200,1,0,0,1,0,
                        "INVOICES_VERIFIED_FORECAST_ESTIMATED",
                        "2026-11-17 21:35:00 KST"]]
        observed=[HEAD,["2026-11","1,000","0","200","1,200",
                        "1","0","0","1","0",
                        "INVOICES_VERIFIED_FORECAST_ESTIMATED",
                        "2026-11-17 21:35:00 KST"]]
        assert_written_totals(expected,observed)
        observed[1][1]="1,001"
        with self.assertRaisesRegex(RuntimeError,"MONTHLY_WRITE_VALUE_MISMATCH"):
            assert_written_totals(expected,observed)

    def test_three_way_without_issued_forecast_duplicate(self):
        iv=[["invoice_number"],invoice("209126000989",1320000)]
        life=[["Project / Sub-project"],
              project("X209SC260910566-Z01","ISSUED (BALANCE UNVERIFIED)",estimate=2000000),
              project("X209SC260910567-Z01","STATEMENT READY - INVOICE PENDING",
                      estimate=300000,open_j="J001",pending=220000,verified="AMOUNT_VERIFIED 1/1"),
              project("X209SC260910568-Z01","PROJECT FORECAST",estimate=500000),
              project("X209SC260910569-Z01","BLOCKED / EXCLUDED FROM FORECAST",estimate=600000)]
        out=compute(iv,life,dt.datetime(2026,10,29,tzinfo=dt.timezone.utc))
        oct_row=next(x for x in out[1:] if x[0]=="2026-10")
        self.assertEqual(oct_row[1:5],[1320000,220000,500000,2040000])
        self.assertEqual(oct_row[5:10],[1,1,0,1,0])

    def test_unverified_statement_amount_is_not_assumed_zero_revenue(self):
        life=[["Project / Sub-project"],
              project("X209SC260910567-Z01","STATEMENT READY - INVOICE PENDING",
                      estimate=300000,open_j="J001",pending="",verified="AMOUNT_VERIFIED 0/1")]
        out=compute([["invoice_number"]],life,dt.datetime(2026,10,29,tzinfo=dt.timezone.utc))
        row=out[1]
        self.assertEqual(row[2],0)
        self.assertEqual(row[7],1)
        self.assertEqual(row[10],"PENDING_AMOUNTS_UNVERIFIED")

    def test_october_statement_not_misclassified_as_december_pending(self):
        life = [["Project / Sub-project"],
                project("X209SC26065705-Z01",
                        "ISSUED + STATEMENT PENDING",
                        open_j="J002", pending="22704000",
                        verified="AMOUNT_VERIFIED 1/1")]
        life[1][12] = "2026-12"  # Feishu estimated completion month
        life[1][21] = "2026-10-26T15:22:52+08:00"  # Original J002 notice
        out = compute([["invoice_number"]], life,
                      dt.datetime(2026, 10, 29, tzinfo=dt.timezone.utc))
        oct_row = next(r for r in out[1:] if r[0] == "2026-10")
        self.assertEqual(oct_row[2], 22704000)
        self.assertEqual(oct_row[6], 1)
        self.assertFalse(any(r[0] == "2026-12" and r[2] for r in out[1:]))

    def test_latest_six_november_invoices_rebuild_stale_lifecycle_month(self):
        invoices=[["invoice_number"]]
        amounts=[1287000,1721500,665500,34587300,222750,8712000]
        numbers=["209126001054","209126001053","209126001051",
                 "209126001058","209126001072","209126001077"]
        for number,value in zip(numbers,amounts):
            row=invoice(number,value)
            row[7]="2026-11-06T17:46:05+09:00"
            invoices.append(row)
        monthly=compute(invoices,[["Project / Sub-project"]],
                        dt.datetime(2026,11,8,tzinfo=dt.timezone.utc))
        nov=next(row for row in monthly[1:] if row[0]=="2026-11")
        self.assertEqual(nov[1],47196050)
        self.assertEqual(nov[5],6)
        self.assertEqual((nov[2],nov[3]),(0,0))
        self.assertEqual(nov[4],47196050)

    def test_unverified_j_remains_unknown_without_blocking_issued_actual(self):
        x="X209SC26086342-Z01"
        life=project(x,"ISSUED + STATEMENT PENDING",open_j="J004",
                     pending="",verified="AMOUNT_VERIFIED 0/1")
        life[12]="2026-11"
        life[21]="2026-11-11T11:30:21+08:00"
        monthly=compute([["invoice_number"]],[["Project / Sub-project"],life],
                        dt.datetime(2026,11,11,tzinfo=dt.timezone.utc))
        november=next(row for row in monthly[1:] if row[0]=="2026-11")
        self.assertEqual((november[2],november[6],november[7]),(0,1,1))
        statements=[["statement_key","","","","","","","","validation_status","",""]]
        reconciled=reconcile_pending(statements,[["invoice_number"]],
                                     [["Project / Sub-project"],life],monthly)
        self.assertEqual(reconciled,(0,0))

    def test_unverified_j_requires_explicit_unknown_count(self):
        x="X209SC26086342-Z01"
        life=project(x,"STATEMENT READY - INVOICE PENDING",open_j="J004",
                     pending="",verified="AMOUNT_VERIFIED 0/1")
        life[12]="2026-11"
        life[21]="2026-11-11T11:30:21+08:00"
        monthly=compute([["invoice_number"]],[["Project / Sub-project"],life],
                        dt.datetime(2026,11,11,tzinfo=dt.timezone.utc))
        monthly[1][7]=0
        statements=[["statement_key","","","","","","","","validation_status","",""]]
        with self.assertRaisesRegex(RuntimeError,"MONTHLY_PENDING_SOURCE_MISMATCH"):
            reconcile_pending(statements,[["invoice_number"]],
                              [["Project / Sub-project"],life],monthly)

    def test_invoice_number_conflict_fails_closed(self):
        inv=[["invoice_number"],invoice("209126000989",1320000),invoice("209126000989",1320000)]
        inv[2][7]="2026-11-04T12:00:00+08:00"
        with self.assertRaises(RuntimeError):
            compute(inv,[["Project / Sub-project"]],dt.datetime(2026,10,29,tzinfo=dt.timezone.utc))

if __name__=="__main__":
    unittest.main()
