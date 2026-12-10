#!/usr/bin/env python3
"""Source evidence and numeric correctness tests for Feishu KPI pages."""
import copy
import unittest
from unittest import mock

import sales_metrics_sync as m
import setup_sales_web as web
from qq_mail_ingest import SafeError


class MetricsTests(unittest.TestCase):
    def test_transient_google_sheets_429_recovers_without_stale_fallback(self):
        class Response:
            def __init__(self,status,rows=None):
                self.status_code=status
                self.ok=status==200
                self.headers={}
                self._rows=rows or []
            def json(self):
                return {"values":self._rows}
        valid=[["week_start","week_end","quotation_approvals",
                "approvals_created_in_week","krw_per_usd"],
               ["2026-11-06","2026-11-12","0","0","1500"]]
        session=mock.Mock()
        session.get.side_effect=[Response(429),Response(503),Response(200,valid)]
        with mock.patch.object(m.time,"sleep") as nap:
            rows=m.req_sheet(session,"book","SFDC Weekly Overview",10)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["quotation_approvals"],"0")
        self.assertEqual(session.get.call_count,3)
        self.assertEqual(nap.call_count,2)

    def test_google_sheets_read_timeout_recovers_with_fresh_response(self):
        from requests.exceptions import ReadTimeout
        response=mock.Mock(status_code=200,ok=True)
        response.json.return_value={"values":[["Month"],["2026-11"]]}
        session=mock.Mock()
        session.get.side_effect=[ReadTimeout("redacted"),response]
        with mock.patch.object(m.time,"sleep") as nap:
            rows=m.req_sheet(session,"book","BI Revenue Cancellation Adjusted",10)
        self.assertEqual(rows,[{"Month":"2026-11"}])
        self.assertEqual(session.get.call_count,2)
        nap.assert_called_once_with(2.0)

    def test_google_sheets_timeout_exhaustion_fails_closed(self):
        from requests.exceptions import ReadTimeout
        session=mock.Mock()
        session.get.side_effect=ReadTimeout("redacted")
        with mock.patch.object(m.time,"sleep") as nap:
            with self.assertRaisesRegex(SafeError,"SHEETS_READ_TIMEOUT_"):
                m.req_sheet(session,"book","BI Revenue Cancellation Adjusted",10)
        self.assertEqual(session.get.call_count,3)
        self.assertEqual(nap.call_count,2)

    def test_timeout_then_permanent_http_error_stops(self):
        from requests.exceptions import ReadTimeout
        session=mock.Mock()
        session.get.side_effect=[ReadTimeout("redacted"),mock.Mock(status_code=403,ok=False)]
        with mock.patch.object(m.time,"sleep") as nap:
            with self.assertRaisesRegex(SafeError,"SHEETS_READ_FAILED_.*_403"):
                m.req_sheet(session,"book","BI Revenue Cancellation Adjusted",10)
        self.assertEqual(session.get.call_count,2)
        nap.assert_called_once()

    def test_permanent_google_sheets_error_does_not_retry(self):
        class Response:
            ok=False
            status_code=403
            headers={}
        session=mock.Mock()
        session.get.return_value=Response()
        with mock.patch.object(m.time,"sleep") as nap:
            with self.assertRaisesRegex(SafeError,"SHEETS_READ_FAILED_.*_403"):
                m.req_sheet(session,"book","SFDC Weekly Overview",10)
        session.get.assert_called_once()
        nap.assert_not_called()

    def test_payment_views_are_exact_owner_scoped(self):
        definitions=m.VIEW_SPECS["Project Progress Board"]
        views={row[0]:row for row in definitions}
        for name,lane in (("10 완료 · 결제 관리","PAYMENT_FOLLOWUP"),
                          ("11 결제 완료 · 보관","PAID_ARCHIVED")):
            self.assertEqual(views[name][1:],
                ("Workflow Lane",lane,"Payment Owner Scope","MY_VERIFIED"))
        self.assertIn(("Payment Owner Scope",1),
                      m.SCHEMAS["Project Progress Board"])

    def test_sif_number_alone_is_not_submission(self):
        source={
            "CSS Project Dashboard":[{"project_id":"AMEA2026012345","institution":"U",
                "customer_name":"Customer","current_stage":"Sample QC","progress_percent":"20"}],
            "CSS Contract-SIF Tracker":[{
                "record_id":"123","project_id":"AMEA2026012345","Institution":"U","AMEA No.":"AMEA2026012345",
                "SIF No.":"SIF123","Status":"Contract Ready",
                "sif_first_seen_at":"", "Contract No.":"CX",
            }],
            "BI Project Lifecycle Overview":[],
        }
        row=m.project_rows(source)[0]
        self.assertEqual(row["SIF State"],"NUMBER_ONLY_REVIEW")
        self.assertEqual(row["SIF Approved"],"NOT_VERIFIED")
        source["CSS Contract-SIF Tracker"][0]["sif_first_seen_at"]="2026-11-04"
        row=m.project_rows(source)[0]
        self.assertEqual(row["SIF State"],"SUBMITTED_EVIDENCE")

    def test_sif_approved_is_separate_evidence(self):
        source={
            "CSS Project Dashboard":[{"project_id":"AMEA2026012345","institution":"U",
                "customer_name":"Customer","current_stage":"Sample QC","progress_percent":"20"}],
            "CSS Contract-SIF Tracker":[{
                "record_id":"124","project_id":"AMEA2026012345","AMEA No.":"AMEA2026012345","SIF No.":"SIF123",
                "Status":"SIF Approved","sif_first_seen_at":"2026-11-01"
            }],
            "BI Project Lifecycle Overview":[{"AMEA":"AMEA2026012345",
                "CSS Progress %":"30","Feishu Status (latest)":"Sample QC"}]
        }
        row=m.project_rows(source)[0]
        self.assertEqual(row["SIF State"],"APPROVED")
        self.assertEqual(row["Progress %"],20.0)

    def test_prepayment_waives_sif_and_submitted_advances(self):
        pid="AMEA2026100751"
        base={"CSS Project Dashboard":[{"project_id":pid,"current_stage":"SIF requested",
             "progress_percent":"10","latest_action_required":"Please submit SIF"}],
              "CSS Contract-SIF Tracker":[{"project_id":pid,"Prepayment":"TRUE",
               "Status":"SIF requested","Next Action":"SIF 제출 확인"}],
              "BI Project Lifecycle Overview":[],"Feishu Latest Prepayments":[]}
        r=m.project_rows(base)[0]
        self.assertEqual(r["SIF State"],"WAIVED_PREPAYMENT")
        self.assertIn("SIF 제출 필수 아님",r["Next Action"])
        base["CSS Contract-SIF Tracker"][0].update(
            {"Status":"SIF received","sif_first_seen_at":"2026-11-06"})
        r=m.project_rows(base)[0]
        self.assertEqual(r["SIF State"],"SUBMITTED_EVIDENCE")
        self.assertIn("후속 공정",r["Next Action"])

    def test_exact_quotation_prepayment_waives_without_css_tracker(self):
        pid="AMEA2026100751"
        data={"CSS Project Dashboard":[{"project_id":pid,"current_stage":"SIF requested",
             "progress_percent":"10","latest_action_required":"SIF 제출 확인"}],
              "CSS Contract-SIF Tracker":[],"BI Project Lifecycle Overview":[],
              "Feishu Latest Prepayments":[{"Quotation Number":pid}]}
        r=m.project_rows(data)[0]
        self.assertEqual(r["SIF State"],"WAIVED_PREPAYMENT")
        self.assertIn("SIF 제출 필수 아님",r["Next Action"])

    def test_board_unchanged_does_not_repeat_405_row_readback(self):
        row={"Source Key":"PROJECT:AMEA2026100751","AMEA":"AMEA2026100751",
             "Progress %":40,"Quote Full Name":"Full Quote"}
        old={"record_id":"r1","fields":{**row,"Last Sync KST":"previous"}}
        with mock.patch.object(m,"list_all",return_value=[old]) as listing, mock.patch.object(m,"api") as api:
            result=m.sync_board_table("token","/tables/t1",[row])
        self.assertEqual(result,(0,0,1))
        listing.assert_called_once()
        api.assert_not_called()

    def test_transient_503_readback_retries_but_bad_schema_does_not(self):
        with mock.patch.object(m,"list_all",side_effect=[
                SafeError("project_board_readback_HTTP_503"),[{"record_id":"r1"}]
             ]) as listing,mock.patch.object(m.time,"sleep") as sleep:
            values=m.board_list_with_retry("token","/tables/t","project_board_readback")
        self.assertEqual(len(values),1)
        self.assertEqual(listing.call_count,2)
        sleep.assert_called_once()
        with mock.patch.object(m,"list_all",side_effect=SafeError("SHEETS_SCHEMA_MISMATCH")) as listing,\
             mock.patch.object(m.time,"sleep") as sleep:
            with self.assertRaisesRegex(SafeError,"SCHEMA_MISMATCH"):
                m.board_list_with_retry("token","/tables/t","project_board_readback")
            listing.assert_called_once()
            sleep.assert_not_called()

    def test_monthly_current_actuals_override_legacy_without_rewriting_history(self):
        from test_monthly_revenue_canonical import source as verified_source
        src=verified_source()
        src["Revenue Invoice Base"]=[
            {"Invoice No":"old-sept","Year-Month":"2026-09",
             "Revenue KRW (Tax Invoice)":"1100000",
             "Net Revenue KRW (VAT excl; per invoice)":"1000000"},
            {"Invoice No":"old-oct","Year-Month":"2026-10",
             "Revenue KRW (Tax Invoice)":"56633500",
             "Net Revenue KRW (VAT excl; per invoice)":"51485000"},
        ]
        src["CSS Invoice Monthly Summary"]=[
            {"invoice_month":"2026-10","invoice_count":"24",
             "total_amount_krw":"56633500 KRW"}]
        result=m.monthly_rows(src)
        rows={r["Month"]:r for r in result}
        self.assertEqual(set(rows),{"2026-09","2026-10","2026-11"})
        self.assertEqual(rows["2026-10"]["Invoice Count"],48)
        self.assertEqual(rows["2026-10"]["Net Revenue M KRW"],144.129)
        self.assertEqual(rows["2026-11"]["Invoice Count"],4)
        self.assertEqual(rows["2026-11"]["Net Revenue M KRW"],34.783)
        self.assertEqual(rows["2026-09"]["Invoice Count"],1)
        self.assertEqual(rows["2026-09"]["Net Revenue M KRW"],1)
        self.assertIsNone(rows["2026-10"]["CSS Source Invoice Count"])
        self.assertNotIn("2026-12",rows)

    def test_partial_canonical_authority_cannot_fallback_to_stale(self):
        src={"Revenue Invoice Base":[
                {"Invoice No":"old-oct","Year-Month":"2026-10",
                 "Revenue KRW (Tax Invoice)":"1100000",
                 "Net Revenue KRW (VAT excl; per invoice)":"1000000"}],
             "CSS Invoice Monthly Summary":[],
             "BI Revenue Net VAT Monthly":[{"Month":"2026-10"}]}
        with self.assertRaisesRegex(SafeError,"MONTHLY_CANONICAL_AUTHORITY_BLOCKED"):
            m.monthly_rows(src)

    def test_monthly_dedup_and_vat_separated(self):
        source={
            "Revenue Invoice Base":[
                {"Invoice No":"I1","Year-Month":"2026-10",
                 "Revenue KRW (Tax Invoice)":"1,100","Net Revenue KRW (VAT excl; per invoice)":"1,000"},
                {"Invoice No":"I1","Year-Month":"2026-10",
                 "Revenue KRW (Tax Invoice)":"1,100","Net Revenue KRW (VAT excl; per invoice)":"1,000"},
                {"Invoice No":"I2","Year-Month":"2026-10",
                 "Revenue KRW (Tax Invoice)":"2,200","Net Revenue KRW (VAT excl; per invoice)":"2,000"},
            ],
            "CSS Invoice Monthly Summary":[{"invoice_month":"2026-10",
                "invoice_count":"2","total_amount_krw":"3,300 KRW"}],
        }
        row=m.monthly_rows(source)[0]
        self.assertEqual(row["Invoice Count"],2)
        self.assertEqual(row["Tax Invoice KRW Incl VAT"],3300)
        self.assertEqual(row["Net Revenue KRW Ex VAT"],3000)
        self.assertEqual(row["Net Revenue M KRW"],0.003)
        self.assertEqual(row["Coverage Status"],"SOURCE_SCOPE_MATCH")

    def test_integer_field_formatter_only_touches_count_fields(self):
        fields=[{"field_name":name,"field_id":"fld"+str(i),"type":2,
                 "property":{"formatter":"0.0"},"ui_type":"Number"}
                for i,name in enumerate(sorted(
                    m.COUNT_FIELD_FORMATS["Weekly Quote KPI"]))]
        calls=[]
        def fake_api(method,url,token,data,action):
            calls.append((method,url,data,action))
            return {"field":{"field_name":data["field_name"],
                             "property":data["property"]}}
        updated=[{**r,"property":{"formatter":"0"}} for r in fields]
        with mock.patch.object(m,"api",side_effect=fake_api), \
             mock.patch.object(m,"list_all",return_value=updated):
            m.ensure_integer_field_display("tok","/tables/t",
                                           "Weekly Quote KPI",fields)
        self.assertEqual(len(calls),len(m.COUNT_FIELD_FORMATS['Weekly Quote KPI']))
        self.assertTrue(all(c[0]=="PUT" and
                            c[2]["property"]=={"formatter":"0"}
                            for c in calls))
        self.assertTrue(all("Value" not in c[2]["field_name"]
                            for c in calls))
        with mock.patch.object(m,"api") as mutate, \
             mock.patch.object(m,"list_all",return_value=updated):
            m.ensure_integer_field_display("tok","/tables/t",
                "Weekly Quote KPI",updated)
            mutate.assert_not_called()

    def test_money_units_and_integer_display_without_mutating_raw(self):
        self.assertEqual(m.scaled_m_krw(125000000),125)
        self.assertIsInstance(m.scaled_m_krw(125000000),int)
        self.assertEqual(m.scaled_m_krw(125500000),125.5)
        self.assertEqual(m.scaled_m_krw(12345678),12.3457)
        self.assertEqual(m.scaled_k_usd(39000),39)
        self.assertEqual(m.scaled_k_usd(39100),39.1)
        self.assertEqual(m.scaled_k_usd(1000),1)
        self.assertIsInstance(m.scaled_k_usd(1000),int)
        self.assertIn(("Net Revenue M KRW",2),m.SCHEMAS["Monthly Tax Invoice"])
        self.assertIn(("Verified Quote Value M KRW FX",2),m.SCHEMAS["Weekly Quote KPI"])
        self.assertIn(("Invoice Gross M KRW",2),m.SCHEMAS["Project Progress Board"])
        self.assertIn(("Outstanding Balance M KRW",2),m.SCHEMAS["Project Progress Board"])

    def test_conflicting_invoice_key_blocks_all(self):
        source={
            "Revenue Invoice Base":[
                {"Invoice No":"I1","Year-Month":"2026-10",
                 "Revenue KRW (Tax Invoice)":"1100","Net Revenue KRW (VAT excl; per invoice)":"1000"},
                {"Invoice No":"I1","Year-Month":"2026-10",
                 "Revenue KRW (Tax Invoice)":"2200","Net Revenue KRW (VAT excl; per invoice)":"2000"},
            ],
            "CSS Invoice Monthly Summary":[],
        }
        with self.assertRaisesRegex(SafeError,"MONTHLY_CONFLICTING_INVOICE_ID"):
            m.monthly_rows(source)

    def test_korea_chart_last_four_completed_and_oct_nov_labels(self):
        fridays=["2026-10-02","2026-10-09","2026-10-16",
                 "2026-10-23","2026-10-30","2026-11-06"]
        source={
            "SFDC Weekly Overview":[{
                "week_start":week,
                "week_end":(m.dt.date.fromisoformat(week)+
                            m.dt.timedelta(days=6)).isoformat(),
                "weekly_basis":"FRI_THU_IN_PROGRESS" if week=="2026-11-06"
                               else "FRI_THU_CSS_EXISTING",
                "quotation_approvals":"5",
                "approvals_created_in_week":"4",
                "krw_per_usd":"1500",
            } for week in fridays],
            "Quotation Approval List":[],
            "Quote Portfolio":[],
        }
        rows=m.weekly_rows(source)
        shown=[r for r in rows if r["Chart Window"]=="RECENT_4_PLUS_CURRENT"]
        self.assertEqual(len(shown),5)
        self.assertEqual([r["Chart Week Label"] for r in sorted(
            shown,key=lambda r:r["Week Start"])],
            ["2026-10-09 · Oct W2","2026-10-16 · Oct W3",
             "2026-10-23 · Oct W4","2026-10-30 · Nov W1",
             "2026-11-06 · Nov W2 · 진행 중"])
        self.assertIn("2026-11-06",[r["Week Start"] for r in shown])
        self.assertEqual(rows[0]["Chart Window"],"RECENT_4_PLUS_CURRENT")
        self.assertEqual(rows[0]["Chart Week Label"],"2026-11-06 · Nov W2 · 진행 중")
        self.assertEqual(rows[-1]["Chart Window"],"HISTORY")
        self.assertTrue(all(r["Approved Quote Count"]==5 for r in shown))
        self.assertTrue(all(r["Verified Quote Value K USD"] is None for r in shown))
        self.assertTrue(all(r["Amount Status"]=="WITHHELD_QUOTE_OBJECT_EXPORT_MISSING" for r in shown))
    def test_chart_lexical_labels_sort_across_new_year(self):
        weeks=["2026-12-18","2026-12-25","2027-01-01","2027-01-08","2027-01-15"]
        source={"SFDC Weekly Overview":[{
            "week_start":week,
            "week_end":(m.dt.date.fromisoformat(week)+m.dt.timedelta(days=6)).isoformat(),
            "weekly_basis":"FRI_THU_IN_PROGRESS" if week==weeks[-1] else "FRI_THU_CSS_EXISTING",
            "quotation_approvals":"0", "approvals_created_in_week":"0",
            "krw_per_usd":"1500"} for week in weeks],
            "Quote Approval Dedup":[],"SFDC Quote Export":[]}
        rows=m.weekly_rows(source)
        names=[r["Chart Week Label"] for r in rows if r["Chart Window"]=="RECENT_4_PLUS_CURRENT"]
        self.assertEqual(sorted(names),[
            r["Chart Week Label"] for r in sorted(rows,key=lambda r:r["Week Start"])])
        self.assertEqual(len(names),5)
        self.assertTrue(all(x.startswith(("2026-","2027-")) for x in names))

    def test_chart_label_requires_friday_start(self):
        self.assertEqual(m.quote_chart_week_label("2026-10-30"),"Nov W1")
        self.assertEqual(m.quote_chart_week_label("2026-10-09"),"Oct W2")
        self.assertEqual(m.quote_chart_week_label("2026-11-06"),"Nov W2")
        self.assertEqual(m.quote_chart_week_label("2026-11-07"),"")
        self.assertEqual(m.quote_chart_week_label("not-a-date"),"")

    def _verified_quote_fixture(self, count=3):
        sf15="a0PAbCdEfGhIjKl"
        return {"SFDC Weekly Overview":[{"week_start":"2026-10-30",
                    "week_end":"2026-11-05","quotation_approvals":str(count),
                    "approvals_created_in_week":"2","weekly_basis":"FRI_THU_CSS_EXISTING",
                    "krw_per_usd":"1500"}],
                "Quote Approval Dedup":[{"Approval KST":"2026-11-05 12:00:00",
                    "SFDC Record ID":sf15,"Quotation Name":"Quotation",
                    "Quote Status":"ACTIVE","Approved AND Active":"YES"}],
                "SFDC Quote Export":[{"Salesforce Record ID":sf15+"XYZ",
                    "IsActive":"1","Exclude Tax After Discount USD":"1000",
                    "CurrencyIsoCode":"USD","Opportunity ID":"006OPP",
                    "Exported At KST":"2026-11-07 12:00:08 KST"}],
                "SFDC Email Opportunities Raw":[{"Opportunity ID":"006OPP",
                    "Opportunity Owner":"Kim Taehoon"}],
                "SFDC Email Ingest Audit":[{"Entity":"Opportunities",
                    "Source Received KST":"2026-11-07 12:00:24 KST",
                    "State":"STAGED_NOT_PROMOTED"}]}
    def _now(self):
        return m.dt.datetime(2026,11,7,16,0,tzinfo=m.KST)

    def test_count_survives_stale_quote_export_and_old_quote_portfolio(self):
        source=self._verified_quote_fixture(count=1)
        source["SFDC Quote Export"][0]["Exported At KST"]="2026-10-24 18:00:08 KST"
        source["Quote Portfolio"]=[{"Salesforce Quote ID (18)":"a0PAbCdEfGhIjKlXYZ",
                                   "Active":"ACTIVE","Quote USD":"2500000"}]
        row=m.weekly_rows(source,now=self._now())[0]
        self.assertEqual(row["Approved Quote Count"],1)
        self.assertIsNone(row["Verified Amount Quote Count"])
        self.assertIsNone(row["Unmatched Amount Count"])
        self.assertIsNone(row["Included Quote Count"])
        self.assertEqual(row["Active Coverage Status"],"NO_VALUE_ACTIVE_STATUS")
        self.assertEqual(row["Amount Status"],"WITHHELD_QUOTE_OBJECT_EXPORT_STALE")
        self.assertIsNone(row["Verified Quote Value KRW FX"])
        self.assertIsNone(row["Verified Quote Value M KRW FX"])
        self.assertIsNone(row["Verified Quote Value K USD"])

    def test_quote_object_partial_and_money_value(self):
        source=self._verified_quote_fixture(count=3)
        # Need complete approval evidence for the 3 weekly approved records.
        for char in ("A","B"):
            sid="a0P"+char*12
            source["Quote Approval Dedup"].append(
                {"Approval KST":"2026-11-05 13:00:00","SFDC Record ID":sid})
        row=m.weekly_rows(source,now=self._now())[0]
        self.assertEqual(row["Verified Amount Quote Count"],1)
        # Two approvals without Active evidence stay on the list but are not a
        # monetary or chart-count exception.
        self.assertEqual(row["Included Quote Count"],1)
        self.assertEqual(row["Excluded Quote Count"],2)
        self.assertEqual(row["Unmatched Amount Count"],0)
        self.assertEqual(row["Amount Status"],"VERIFIED_ALL")
        self.assertEqual(row["Verified Quote Value KRW FX"],1500000)
        self.assertEqual(row["Verified Quote Value M KRW FX"],1.5)
        self.assertEqual(row["Verified Quote Value K USD"],1)
        self.assertIsInstance(row["Verified Quote Value K USD"],int)

    def test_sf_15_18_id_join_with_case_sensitivity(self):
        source=self._verified_quote_fixture(count=1)
        sf15=source["Quote Approval Dedup"][0]["SFDC Record ID"]
        self.assertEqual(m.salesforce_id15(sf15+"XYZ"),sf15)
        row=m.weekly_rows(source,now=self._now())[0]
        self.assertEqual(row["Amount Status"],"VERIFIED_ALL")
        self.assertEqual(row["Verified Amount Quote Count"],1)
        self.assertEqual(row["Verified Quote Value KRW FX"],1500000)
        source["Quote Approval Dedup"][0]["SFDC Record ID"]=sf15.swapcase()
        with self.assertRaisesRegex(SafeError,"INVALID_APPROVAL_ID"):
            m.weekly_rows(source,now=self._now())

    def test_incomplete_approvals_and_wrong_owner_cannot_publish_money(self):
        source=self._verified_quote_fixture(count=2)
        row=m.weekly_rows(source,now=self._now())[0]
        self.assertEqual(row["Amount Status"],"WITHHELD_APPROVAL_COUNT_MISMATCH")
        self.assertIsNone(row["Verified Quote Value K USD"])
        source["SFDC Weekly Overview"][0]["quotation_approvals"]="1"
        source["SFDC Email Opportunities Raw"][0]["Opportunity Owner"]="Other Sales"
        row=m.weekly_rows(source,now=self._now())[0]
        self.assertEqual(row["Amount Status"],"NO_QUOTE_VALUE")
        self.assertEqual(row["Unmatched Amount Count"],1)
        self.assertIsNone(row["Verified Quote Value K USD"])

    def test_stale_owner_snapshot_fails_closed(self):
        source=self._verified_quote_fixture(count=1)
        source["SFDC Email Ingest Audit"][0]["Source Received KST"]="2026-10-24 12:00:24 KST"
        row=m.weekly_rows(source,now=self._now())[0]
        self.assertEqual(row["Amount Status"],"WITHHELD_OPPORTUNITY_OWNER_SNAPSHOT_STALE")
        self.assertIsNone(row["Verified Quote Value K USD"])

    def test_no_quote_price_cannot_be_zero(self):
        source={"SFDC Weekly Overview":[{"week_start":"2026-10-30",
                    "week_end":"2026-11-05","quotation_approvals":"3",
                    "approvals_created_in_week":"3","krw_per_usd":"1500"}],
                "Quote Approval Dedup":[]}
        row=m.weekly_rows(source,now=self._now())[0]
        self.assertEqual(row["Amount Status"],"WITHHELD_QUOTE_OBJECT_EXPORT_MISSING")
        self.assertIsNone(row["Unmatched Amount Count"])
        self.assertIsNone(row["Included Quote Count"])
        self.assertIsNone(row["Verified Quote Value KRW FX"])


    def test_quote_process_price_calculation_is_separate_from_verified_money(self):
        import test_quote_process_amount as fixture
        source=fixture.finalize(fixture.fixture(count=1))
        # Active is confirmed by the Quote export even though no value is
        # present on that Quote object; an independently audited process price
        # may still be estimated, but never represented as verified Quote USD.
        row=m.weekly_rows(source,now=fixture.NOW)[0]
        self.assertEqual(row["Approved Quote Count"],1)
        self.assertEqual(row["Calculated Quote Count"],1)
        self.assertEqual(row["Quote Amount Exception Count"],0)
        self.assertEqual(row["Calculated Quote Value K USD"],0.154)
        self.assertEqual(row["Calculated Quote Value M KRW FX"],0.231)
        self.assertEqual(row["Amount Status"],"PROCESS_PRICE_CALCULATED_COMPLETE")
        self.assertEqual(row["Quote Calculation Source"],
            "PROCESS_PRICE_CALCULATED_COMPLETE / SOURCE_QQ_REPORT_VERIFIED / count=IMMUTABLE_APPROVAL_DEDUP / active_only=TRUE / manual_exclude=ON / coverage=VERIFIED_ACTIVE_SCOPE")
        self.assertIsNone(row["Verified Quote Value K USD"])
        self.assertIsNone(row["Verified Quote Value KRW FX"])

    def test_partial_price_with_missing_owner_and_count_kept(self):
        import test_quote_process_amount as fixture
        source=fixture.fixture(count=2)
        source["Quote Approval Dedup"].append({
            "Approval KST":"2026-11-04 12:00:00",
            "SFDC Record ID":"a0P"+"B"*12,
            "Quotation Name":"QID-2026-11-02-45678",
            "Quote Status":"ACTIVE","Approved AND Active":"YES"})
        source["SFDC Quote Export"].append({
            "Salesforce Record ID":"a0P"+"B"*12+"XYZ",
            "IsActive":"1","CurrencyIsoCode":"USD",
            "Opportunity ID":"006OPP","Exported At KST":"2026-11-07 12:00:08 KST"})
        source=fixture.finalize(source)
        row=m.weekly_rows(source,now=fixture.NOW)[0]
        self.assertEqual(row["Approved Quote Count"],2)
        self.assertEqual(row["Included Quote Count"],1)
        self.assertEqual(row["Active Unverified Quote Count"],1)
        self.assertEqual(row["Calculated Quote Count"],1)
        # Missing current QID in authenticated report is unverified Active,
        # not a confirmed priced-Quote exception.
        self.assertEqual(row["Quote Amount Exception Count"],0)
        self.assertEqual(row["Amount Status"],"PROCESS_PRICE_CALCULATED_COMPLETE")
        self.assertEqual(row["Calculated Quote Value K USD"],0.154)

    def test_stale_or_bad_quotation_source_wipes_calculated_estimates(self):
        import test_quote_process_amount as fixture
        source=fixture.finalize(fixture.fixture(count=1))
        source["SFDC Email Quotation Raw"][0]["Unit Price USD"]="9999.99"
        row=m.weekly_rows(source,now=fixture.NOW)[0]
        self.assertEqual(row["Approved Quote Count"],1)
        self.assertEqual(row["Calculated Quote Count"],0)
        self.assertEqual(row["Quote Amount Exception Count"],1)
        self.assertIsNone(row["Calculated Quote Value K USD"])
        self.assertIn("WITHHELD_3REPORT_SHA_MISMATCH",row["Quote Calculation Source"])

    def test_weekly_active_only_manual_exclude_controls_chart_count_and_value(self):
        import test_quote_process_amount as fixture
        from weekly_quote_review import review_rows
        source=fixture.finalize(fixture.fixture(count=1))
        active=m.weekly_rows(source,now=fixture.NOW)[0]
        self.assertEqual(active["Approved Quote Count"],1)
        self.assertEqual(active["Included Quote Count"],1)
        self.assertEqual(active["Excluded Quote Count"],0)
        self.assertEqual(active["Calculated Quote Count"],1)
        self.assertEqual(active["Calculated Quote Value K USD"],0.154)
        sid=source["Quote Approval Dedup"][0]["SFDC Record ID"]
        manual=review_rows(source,{"QUOTE_REVIEW:"+sid:True},now=fixture.NOW)
        excluded=m.weekly_rows(source,now=fixture.NOW,review=manual)[0]
        self.assertEqual(excluded["Approved Quote Count"],1)
        self.assertEqual(excluded["Included Quote Count"],0)
        self.assertEqual(excluded["Excluded Quote Count"],1)
        self.assertEqual(excluded["Calculated Quote Count"],0)
        self.assertEqual(excluded["Quote Amount Exception Count"],0)
        self.assertIsNone(excluded["Calculated Quote Value K USD"])
        self.assertIsNone(excluded["Verified Quote Value K USD"])
        self.assertIn("NO_ELIGIBLE_ACTIVE_QUOTES",excluded["Quote Calculation Source"])
        source["SFDC Email Quotation Raw"][0]["Active"]="0"
        source["SFDC Email Quotation Raw"][1]["Active"]="0"
        source["SFDC Email Quotation Raw"][2]["Active"]="0"
        source=fixture.finalize(source)
        inactive=m.weekly_rows(source,now=fixture.NOW)[0]
        self.assertEqual(inactive["Included Quote Count"],0)
        self.assertIsNone(inactive["Calculated Quote Value K USD"])

    def test_approved_four_but_active_missing_is_no_value_not_zero(self):
        import test_quote_process_amount as fixture
        source=fixture.finalize(fixture.fixture(count=4))
        source["SFDC Quote Export"]=[]
        source["Quote Approval Dedup"]=[]
        for i in range(4):
            source["Quote Approval Dedup"].append({
                "Approval KST":"2026-11-09 18:20:00",
                "SFDC Record ID":"a0P"+str(i)*12,
                "Quotation Name":"QID-2026-11-09-41286"+str(i),
                "Quote Status":"UNKNOWN","Approved AND Active":"UNVERIFIED"})
        source["SFDC Weekly Overview"]=[{
            "week_start":"2026-11-06","week_end":"2026-11-12",
            "quotation_approvals":"0","approvals_created_in_week":"0",
            "weekly_basis":"FRI_THU_IN_PROGRESS","krw_per_usd":"1500"}]
        # Source report is validated, but does not contain these four QIDs:
        # no falsely asserted Active=0 or money=0.
        row=m.weekly_rows(source,now=fixture.NOW)[0]
        self.assertEqual(row["Approved Quote Count"],4)
        self.assertIsNone(row["Included Quote Count"])
        self.assertIsNone(row["Calculated Quote Count"])
        self.assertIsNone(row["Quote Amount Exception Count"])
        self.assertEqual(row["Active Unverified Quote Count"],4)
        self.assertEqual(row["Active Coverage Status"],"NO_VALUE_ACTIVE_STATUS")
        self.assertIn("NO_VALUE_ACTIVE_STATUS",row["Quote Calculation Source"])
        self.assertIsNone(row["Calculated Quote Value K USD"])

    def test_monthly_revenue_unchanged_by_quote_process_logic(self):
        # This mutation is read-only and must not alter VAT exclusion logic.
        self.assertEqual(m.currency(m.D("1100")/m.D("1.1")),1000)
        self.assertEqual(m.scaled_m_krw(1000000),1)
        self.assertEqual(m.scaled_k_usd(1000),1)

    def test_zero_approval_period_no_keyerror_and_no_price(self):
        import test_quote_process_amount as fixture
        source=fixture.finalize(fixture.fixture(count=1))
        source["SFDC Weekly Overview"].append({
            "week_start":"2026-11-06","week_end":"2026-11-12",
            "quotation_approvals":"0","approvals_created_in_week":"0",
            "weekly_basis":"FRI_THU_IN_PROGRESS","krw_per_usd":"1500"})
        items={r["Week Start"]:r for r in m.weekly_rows(source,now=fixture.NOW)}
        zero=items["2026-11-06"]
        self.assertEqual(zero["Approved Quote Count"],0)
        self.assertEqual(zero["Calculated Quote Count"],0)
        self.assertEqual(zero["Quote Amount Exception Count"],0)
        self.assertIn("NO_APPROVALS",zero["Quote Calculation Source"])
        self.assertIsNone(zero["Calculated Quote Value K USD"])
        self.assertEqual(zero["Chart Window"],"RECENT_4_PLUS_CURRENT")
        self.assertIn("진행 중",zero["Chart Week Label"])
        self.assertEqual(items["2026-10-30"]["Calculated Quote Count"],1)

    def test_shifted_weekly_count_repaired_from_dedup(self):
        import test_quote_process_amount as fixture
        source=fixture.finalize(fixture.fixture(count=1))
        # The historical Weekly Overview column was one week behind.
        source["SFDC Weekly Overview"][0]["quotation_approvals"]="0"
        source["SFDC Weekly Overview"][0]["approvals_created_in_week"]="0"
        row=m.weekly_rows(source,now=fixture.NOW)[0]
        self.assertEqual(row["Approved Quote Count"],1)
        self.assertEqual(row["Created In Week Count"],1)
        self.assertEqual(row["Calculated Quote Count"],1)
        self.assertEqual(row["Quote Amount Exception Count"],0)
        self.assertIn("count=IMMUTABLE_APPROVAL_DEDUP",row["Quote Calculation Source"])
        self.assertEqual(row["Calculated Quote Value K USD"],0.154)

    def test_reapproval_moves_amea_to_new_week_and_old_week_is_proven_zero(self):
        import test_quote_process_amount as fixture
        source=fixture.fixture(count=1)
        old=source["Quote Approval Dedup"][0]
        old["AMEA Quotation ID"]="AMEA2026110501"
        source["Quote Approval Dedup"].append({**old,
            "Approval KST":"2026-11-06 15:00:00",
            "Quotation Name":"QID-2026-11-06-999999","SFDC Record ID":"a0P"+"B"*12})
        source["SFDC Weekly Overview"].append({
            "week_start":"2026-11-06","week_end":"2026-11-12",
            "quotation_approvals":"0","approvals_created_in_week":"0",
            "weekly_basis":"FRI_THU_IN_PROGRESS","krw_per_usd":"1500"})
        found={r["Week Start"]:r for r in m.weekly_rows(fixture.finalize(source),now=fixture.NOW)}
        self.assertEqual(found["2026-10-30"]["Approved Quote Count"],0)
        self.assertIsNone(found["2026-10-30"]["Calculated Quote Value K USD"])
        self.assertEqual(found["2026-11-06"]["Approved Quote Count"],1)
        self.assertEqual(found["2026-11-06"]["Active Unverified Quote Count"],1)
        self.assertIsNone(found["2026-11-06"]["Calculated Quote Value K USD"])

    def test_corrected_counts_keep_zero_unseen_current_week(self):
        import test_quote_process_amount as fixture
        source=fixture.finalize(fixture.fixture(count=1))
        source["SFDC Weekly Overview"][0]["quotation_approvals"]="0"
        source["SFDC Weekly Overview"].append({
            "week_start":"2026-11-06","week_end":"2026-11-12",
            "quotation_approvals":"0","approvals_created_in_week":"0",
            "weekly_basis":"FRI_THU_IN_PROGRESS","krw_per_usd":"1500"})
        found={r["Week Start"]:r for r in m.weekly_rows(source,now=fixture.NOW)}
        self.assertEqual(found["2026-10-30"]["Approved Quote Count"],1)
        self.assertEqual(found["2026-11-06"]["Approved Quote Count"],0)
        self.assertIsNone(found["2026-11-06"]["Calculated Quote Value K USD"])

    def test_missing_historical_quote_count_is_retained_not_zero(self):
        source={"SFDC Weekly Overview":[{
            "week_start":"2025-04-25","week_end":"2025-05-01",
            "weekly_basis":"FRI_THU_CSS_EXISTING",
            "quotation_approvals":"","approvals_created_in_week":"",
            "krw_per_usd":""}], "Quote Approval Dedup":[],
            "SFDC Quote Export":[]}
        rows=m.weekly_rows(source)
        self.assertEqual(len(rows),1)
        row=rows[0]
        self.assertEqual(row["Source Key"],"QUOTE:2025-04-25")
        self.assertIsNone(row["Approved Quote Count"])
        self.assertIsNone(row["Quote Amount Exception Count"])
        self.assertIsNone(row["Created In Week Count"])
        self.assertIsNone(row["Calculated Quote Value K USD"])
        self.assertIsNone(row["Verified Quote Value K USD"])
        self.assertEqual(row["Amount Status"],
                         "WITHHELD_WEEKLY_APPROVAL_COUNT_MISSING")
        self.assertIn("Zero must not",row["Evidence"])
        self.assertEqual(row["Chart Window"],"RECENT_4_PLUS_CURRENT")

    def test_95_week_coverage_survives_ten_blank_count_slots(self):
        first=m.dt.date(2025,1,10)
        weeks=[]
        for n in range(95):
            start=first+m.dt.timedelta(days=7*n)
            week=start.isoformat()
            weeks.append({"week_start":week,
                          "week_end":(start+m.dt.timedelta(days=6)).isoformat(),
                          "weekly_basis":"FRI_THU_CSS_EXISTING",
                          "quotation_approvals":"" if n in set(range(0,10)) else "2",
                          "approvals_created_in_week":"",
                          "krw_per_usd":"1500"})
        source={"SFDC Weekly Overview":weeks,
                "Quote Approval Dedup":[],"SFDC Quote Export":[]}
        rows=m.weekly_rows(source)
        self.assertEqual(len(rows),95)
        self.assertEqual(sum(r["Approved Quote Count"] is None for r in rows),10)
        self.assertEqual(sum(r["Approved Quote Count"]==2 for r in rows),85)
        self.assertEqual(len({r["Source Key"] for r in rows}),95)
        self.assertTrue(all(r["Approved Quote Count"] is None
                        or isinstance(r["Approved Quote Count"],int) for r in rows))

    def test_malformed_weekly_approval_count_must_fail_not_disappear(self):
        source={"SFDC Weekly Overview":[{
            "week_start":"2025-04-25","week_end":"2025-05-01",
            "weekly_basis":"FRI_THU_CSS_EXISTING",
            "quotation_approvals":"unknown"}],
            "Quote Approval Dedup":[],"SFDC Quote Export":[]}
        with self.assertRaisesRegex(SafeError,"WEEKLY_APPROVAL_COUNT_NOT_NUMERIC"):
            m.weekly_rows(source)

    def test_existing_stale_week_count_is_cleared_and_readback_verified(self):
        old={"record_id":"rec1","fields":{
            "Source Key":"QUOTE:2025-04-25","Approved Quote Count":5,
            "Amount Status":"VERIFIED_ALL","Last Sync KST":"2026-10-01"}}
        cleared={"record_id":"rec1","fields":{
            "Source Key":"QUOTE:2025-04-25","Approved Quote Count":None,
            "Amount Status":"WITHHELD_WEEKLY_APPROVAL_COUNT_MISSING"}}
        desired={"Source Key":"QUOTE:2025-04-25",
                 "Approved Quote Count":None,
                 "Amount Status":"WITHHELD_WEEKLY_APPROVAL_COUNT_MISSING"}
        with mock.patch.object(m,"list_all",side_effect=[[old],[cleared]]) as listing,\
             mock.patch.object(m,"api") as api:
            result=m.sync_table("token","/tables/weekly",[desired],120)
        self.assertEqual(result,(0,1,0))
        self.assertEqual(listing.call_count,2)
        api.assert_called_once()
        self.assertIn("metric_record_update",str(api.call_args))

    def test_quote_readback_rejects_old_non_null_count_after_clear(self):
        old={"record_id":"rec1","fields":{
            "Source Key":"QUOTE:2025-04-25","Approved Quote Count":5}}
        desired={"Source Key":"QUOTE:2025-04-25",
                 "Approved Quote Count":None}
        with mock.patch.object(m,"list_all",side_effect=[[old],[old]]),\
             mock.patch.object(m,"api"):
            with self.assertRaisesRegex(SafeError,"QUOTE_KPI_READBACK_MISMATCH"):
                m.sync_table("token","/tables/weekly",[desired],120)

    def test_equivalent_numeric_and_text_ignores_timestamp(self):
        old={"Invoice Count":2.0,"Source Key":[{"text":"INVOICE:2026-10"}],
             "Last Sync KST":"old"}
        new={"Invoice Count":2,"Source Key":"INVOICE:2026-10","Last Sync KST":"new"}
        self.assertTrue(m.equivalent(old,new))
        self.assertFalse(m.equivalent(old,{**new,"Invoice Count":3}))
        self.assertFalse(m.equivalent({"Verified Quote Value K USD":12.4},
                                     {"Verified Quote Value K USD":None}))
        self.assertTrue(m.equivalent({"Verified Quote Value K USD":None},
                                    {"Verified Quote Value K USD":None}))


class ProjectPaymentWriteTests(unittest.TestCase):
    PID="AMEA2026100751"
    MANAGEMENT={
        "관리 담당":[{"id":"ou_manual_owner"}],
        "관리 우선순위":"높음", "관리 상태":"대기",
        "다음 확인일":1795474800000, "관리 메모":"고객 확인 후 다음 일정 합의",
        m.SIF_DECISION:"Prepayment",
    }

    def row(self,completion="CSS_EXPLICIT_FINAL_HANDOFF"):
        return {"Source Key":"PROJECT:"+self.PID,"AMEA":self.PID,
                "Completion Evidence":completion,"Next Action":"샘플 진행 확인"}

    def current(self,balance="0",receipt_amount="1100000"):
        import test_latest_payment_bridge as fixture
        matches,billing,_=m.build_payment_evidence(
            fixture.sources(outs=[fixture.out(balance=balance)],
                            rec=[fixture.receipt(amount=receipt_amount)]),
            fixture.manifest(),fixture.NOW)
        return matches,billing

    def previous(self,manual_source=None):
        matches,billing=self.current()
        evidence=copy.deepcopy(matches[self.PID])
        evidence.update({"Receipt Source Snapshot Date":"2026-10-01",
                         "Outstanding Source Snapshot Date":"2026-10-02"})
        if manual_source:
            evidence.update({"Receipt Source":manual_source,
                "Receipt Verification Status":"VERIFIED",
                "Bank Receipt Reference":"independent-bank-reference",
                "Receipt Verified By":"independent-reviewer"})
        return {**self.row(),**billing[self.PID],**evidence,
                "Outstanding Balance M KRW":0,"Invoice Gross M KRW":1.1,
                "Workflow Lane":"PAID_ARCHIVED",
                "Payment State":"PAID_VERIFIED" if manual_source else "PAID_SOURCE_MATCHED"}

    def sync(self,old,desired=None,matches=None,billing=None,tamper=None):
        records=[] if old is None else [{"record_id":"r1","fields":copy.deepcopy(old)}]
        writes=[]
        reads=[]
        def listing(path,token,action):
            reads.append(action)
            result=copy.deepcopy(records)
            if action=="project_board_readback" and tamper:
                tamper(result)
            return result
        def api(method,path,token,data,action):
            self.assertEqual(method,"POST")
            writes.append(copy.deepcopy(data["records"]))
            for incoming in data["records"]:
                if path.endswith("batch_create"):
                    records.append({"record_id":"r"+str(len(records)+1),
                                    "fields":copy.deepcopy(incoming["fields"])})
                else:
                    record=next(r for r in records if r["record_id"]==incoming["record_id"])
                    record["fields"].update(copy.deepcopy(incoming["fields"]))
            return {"records":copy.deepcopy(data["records"])}
        with mock.patch.object(m,"list_all",side_effect=listing), \
             mock.patch.object(m,"api",side_effect=api), \
             mock.patch.object(m,"timestamp",return_value="2026-11-07T09:00:00+09:00"):
            result=m.sync_board_table("token","/table",[desired or self.row()],matches,billing)
        return records[0]["fields"],writes,result,reads

    def test_positive_current_balance_reopens_old_auto_archive(self):
        previous=self.previous()
        matches,billing=self.current(balance="1100000")
        self.assertEqual(matches,{})
        stored,writes,result,reads=self.sync(previous,matches=matches,billing=billing)
        self.assertEqual(stored["Workflow Lane"],"PAYMENT_FOLLOWUP")
        self.assertEqual(stored["Payment State"],"SOURCE_RECEIPT_RECHECK_REQUIRED")
        self.assertEqual(stored["PM Risk"],"HIGH")
        self.assertEqual(stored["PM Issue"],"PAYMENT_EVIDENCE_CONFLICT")
        self.assertEqual(stored["Receipt Verification Status"],"SOURCE_RECHECK_REQUIRED")
        self.assertEqual(stored["Outstanding Balance KRW"],1100000)
        self.assertEqual(stored["Outstanding Balance M KRW"],1.1)
        for field in ("Bank Receipt Reference","Verified Received KRW",
                      "Receipt Verified At","Receipt Source Snapshot Date"):
            self.assertEqual(stored[field],previous[field])
        self.assertEqual(result,(0,1,0))
        self.assertEqual(reads,["project_board_existing","project_board_readback"])

    def test_absent_current_auto_match_never_uses_stored_proof(self):
        for balance in ("0","",None):
            with self.subTest(balance=balance):
                matches,billing=self.current(balance=balance or "",receipt_amount="500000")
                self.assertEqual(matches,{})
                if balance is None:
                    billing={}
                previous=self.previous()
                # Feishu rich-text values/whitespace must not bypass invalidation.
                previous["Receipt Source"]=[{"text":" "+m.SOURCE_RECEIPT+" "}]
                stored,_,_,_=self.sync(previous,matches=matches,billing=billing)
                self.assertEqual(stored["Workflow Lane"],"PAYMENT_FOLLOWUP")
                self.assertEqual(stored["Payment State"],"SOURCE_RECEIPT_RECHECK_REQUIRED")
                if balance!="0":
                    self.assertIsNone(stored["Outstanding Balance KRW"])
                    self.assertIsNone(stored["Outstanding Balance M KRW"])
                if balance is None:
                    self.assertIsNone(stored["Invoice Gross KRW"])
                    self.assertIsNone(stored["Invoice Gross M KRW"])
                    self.assertEqual(stored["Payment Owner Scope"],"OWNER_UNVERIFIED")

    def test_current_exact_receipt_restores_archive_and_clears_stale_balance(self):
        previous=self.previous()
        previous.update({"Receipt Verification Status":"SOURCE_RECHECK_REQUIRED",
                         "Outstanding Balance KRW":1100000,"Outstanding Balance M KRW":1.1})
        matches,billing=self.current(balance="")
        stored,_,_,_=self.sync(previous,matches=matches,billing=billing)
        self.assertEqual(stored["Workflow Lane"],"PAID_ARCHIVED")
        self.assertEqual(stored["Payment State"],"PAID_SOURCE_MATCHED")
        self.assertEqual(stored["Receipt Verification Status"],"SOURCE_EXACT_VERIFIED")
        self.assertIsNone(stored["Outstanding Balance KRW"])
        self.assertIsNone(stored["Outstanding Balance M KRW"])

    def test_positive_balance_blocks_even_a_supplied_current_receipt(self):
        matches,_=self.current()
        _,billing=self.current(balance="1100000")
        stored,_,_,_=self.sync(None,matches=matches,billing=billing)
        self.assertEqual(stored["Workflow Lane"],"PAYMENT_FOLLOWUP")
        self.assertEqual(stored["Payment State"],"RECEIPT_OUTSTANDING_REVIEW")

    def test_partial_subproject_completion_does_not_archive_with_receipt(self):
        matches,billing=self.current()
        stored,_,_,_=self.sync(self.previous(),
            desired=self.row("PARTIAL_SUBPROJECT_COMPLETION_REVIEW"),
            matches=matches,billing=billing)
        self.assertEqual(stored["Workflow Lane"],"PRODUCTION_ACTIVE")
        self.assertIn("전체 종료 전환 보류",stored["Next Action"])

    def test_bank_and_erp_conflicts_preserve_all_manual_evidence(self):
        for source in ("BANK_RECEIPT","ERP_CASH_RECEIPT"):
            with self.subTest(source=source):
                previous=self.previous(source)
                _,billing=self.current(balance="1100000")
                billing[self.PID]["Payment Invoice No"]="209126000992"
                stored,writes,_,_=self.sync(previous,billing=billing)
                self.assertEqual(stored["Workflow Lane"],"PAYMENT_FOLLOWUP")
                self.assertEqual(stored["Payment State"],"MANUAL_RECEIPT_OUTSTANDING_REVIEW")
                self.assertIn("수동 입금 증빙 보존",stored["Next Action"])
                for field in m.EVIDENCE_FIELDS:
                    self.assertEqual(stored[field],previous[field])
                self.assertTrue(set(m.EVIDENCE_FIELDS).isdisjoint(writes[0][0]["fields"]))

    def test_manual_verification_does_not_require_automatic_source_match(self):
        for balance in ("0",""):
            with self.subTest(balance=balance):
                previous=self.previous("BANK_RECEIPT")
                _,billing=self.current(balance=balance)
                stored,_,_,_=self.sync(previous,matches={},billing=billing)
                self.assertEqual(stored["Workflow Lane"],"PAID_ARCHIVED")
                self.assertEqual(stored["Payment State"],"PAID_VERIFIED")

    def test_older_manual_attestation_cannot_close_new_invoice_scope(self):
        for changed in ({"Payment Invoice No":"209126000992"},
                        {"Invoice Gross KRW":2200000}):
            with self.subTest(changed=changed):
                previous=self.previous("ERP_CASH_RECEIPT")
                _,billing=self.current()
                billing[self.PID].update(changed)
                stored,_,_,_=self.sync(previous,billing=billing)
                self.assertEqual(stored["Workflow Lane"],"PAYMENT_FOLLOWUP")
                self.assertEqual(stored["Payment State"],"MANUAL_RECEIPT_INVOICE_REVIEW")
                for field in m.EVIDENCE_FIELDS:
                    self.assertEqual(stored[field],previous[field])

    def test_manual_invoice_order_alone_is_not_a_scope_conflict(self):
        previous=self.previous("BANK_RECEIPT")
        previous["Payment Invoice No"]="209126000991;209126000992"
        _,billing=self.current()
        billing[self.PID]["Payment Invoice No"]="209126000992; 209126000991"
        stored,_,_,_=self.sync(previous,billing=billing)
        self.assertEqual(stored["Workflow Lane"],"PAID_ARCHIVED")
        self.assertEqual(stored["Payment State"],"PAID_VERIFIED")

    def test_auto_receipt_never_replaces_complete_or_incomplete_manual_proof(self):
        for amount in (1100000,500000):
            with self.subTest(received=amount):
                previous=self.previous("BANK_RECEIPT")
                previous["Verified Received KRW"]=amount
                matches,billing=self.current()
                stored,writes,_,_=self.sync(previous,matches=matches,billing=billing)
                expected="PAID_VERIFIED" if amount==1100000 else "PAYMENT_EVIDENCE_REVIEW"
                self.assertEqual(stored["Payment State"],expected)
                for field in m.EVIDENCE_FIELDS:
                    self.assertEqual(stored[field],previous[field])
                self.assertTrue(set(m.EVIDENCE_FIELDS).isdisjoint(writes[0][0]["fields"]))

    def test_unverified_bank_and_erp_drafts_are_not_replaced_by_auto_proof(self):
        for source,status in (("BANK_RECEIPT","PENDING"),("ERP_CASH_RECEIPT","")):
            with self.subTest(source=source,status=status):
                previous=self.previous(source)
                previous["Receipt Verification Status"]=status
                matches,billing=self.current()
                stored,writes,_,_=self.sync(previous,matches=matches,billing=billing)
                self.assertEqual(stored["Workflow Lane"],"PAYMENT_FOLLOWUP")
                self.assertEqual(stored["Payment State"],"PAYMENT_EVIDENCE_REVIEW")
                for field in m.EVIDENCE_FIELDS:
                    self.assertEqual(stored[field],previous[field])
                self.assertTrue(set(m.EVIDENCE_FIELDS).isdisjoint(writes[0][0]["fields"]))

    def test_manual_workbench_fields_never_enter_record_payload(self):
        self.assertEqual(set(self.MANAGEMENT),m.PROJECT_MANAGEMENT_FIELDS)
        for existing in (False,True):
            with self.subTest(existing=existing):
                previous={**self.previous(),**self.MANAGEMENT} if existing else None
                injected={name:"unexpected source-owned value" for name in self.MANAGEMENT}
                desired={**self.row(),**injected}
                matches,billing=self.current()
                matches[self.PID].update(injected)
                billing[self.PID].update(injected)
                billing[self.PID]["Payment Owner Scope"]="OTHER_SALES"
                stored,writes,_,_=self.sync(previous,desired,matches,billing)
                for batch in writes:
                    for record in batch:
                        self.assertTrue(set(self.MANAGEMENT).isdisjoint(record["fields"]))
                for name,value in self.MANAGEMENT.items():
                    if existing:
                        self.assertEqual(stored[name],value)
                    else:
                        self.assertNotIn(name,stored)
                self.assertEqual(stored["Payment Owner Scope"],"OTHER_SALES")
                self.assertEqual(desired,{**self.row(),**injected})

    def test_prepaid_before_start_is_not_archived_and_user_choice_is_preserved(self):
        row={**self.row(completion="NOT_VERIFIED"),"PM Source Coverage":"CURRENT_INPUT",
             "SIF State":"NOT_VERIFIED","Prepayment":"NOT_VERIFIED",
             "Progress Phase":"01 계약/SIF","Current Stage":"Contract Ready"}
        previous={**self.previous(),m.SIF_DECISION:"Prepayment"}
        matches,billing=self.current()
        stored,writes,_,_=self.sync(previous,desired=row,matches=matches,billing=billing)
        self.assertEqual(stored["Workflow Lane"],"PRODUCTION_ACTIVE")
        self.assertEqual(stored[m.SIF_ROUTE],"PREPAYMENT_PATH")
        self.assertEqual(stored[m.SIF_REVIEW_STATUS],"PREPAYMENT_PAID_VERIFIED")
        self.assertEqual(stored["SIF State"],"NOT_VERIFIED")
        self.assertEqual(stored[m.SIF_DECISION],"Prepayment")
        self.assertTrue(all(m.SIF_DECISION not in rec["fields"] for batch in writes for rec in batch))
        # Receipt evidence is not a prerequisite for choosing the type.
        stored,_,_,_=self.sync(previous,desired=row,matches={},billing={})
        self.assertEqual(stored[m.SIF_REVIEW_STATUS],"PREPAYMENT_PAYMENT_UNVERIFIED")
        self.assertEqual(stored["Workflow Lane"],"PRODUCTION_ACTIVE")

    def test_prepaid_sif_approval_transitions_to_followup_without_reopening_payment(self):
        row={**self.row(completion="NOT_VERIFIED"),"PM Source Coverage":"CURRENT_INPUT",
             "SIF State":"NOT_VERIFIED","Prepayment":"YES","Prepayment Evidence":"CSS_PREPAYMENT_FLAG",
             "Progress Phase":"01 계약/SIF","Current Stage":"Contract Ready"}
        matches,billing=self.current()
        previous={**self.previous(),m.SIF_DECISION:"Prepayment"}
        stored,_,_,_=self.sync(previous,desired=row,matches=matches,billing=billing)
        self.assertEqual(stored[m.SIF_ROUTE],"PREPAYMENT_PATH")
        before=copy.deepcopy(stored)
        row.update({"SIF State":"APPROVED","Current Stage":"SIF Approved"})
        stored,writes,_,_=self.sync(stored,desired=row,matches=matches,billing=billing)
        self.assertEqual(stored[m.SIF_ROUTE],"SIF_APPROVED_FOLLOWUP")
        self.assertEqual(stored["PM Issue"],"SIF_APPROVED_START_FOLLOWUP")
        self.assertEqual(stored["Workflow Lane"],"PRODUCTION_ACTIVE")
        for name in ("Payment State","Verified Received KRW","Receipt Verification Status",m.SIF_DECISION):
            self.assertEqual(stored[name],before[name])
        self.assertTrue(all(m.SIF_DECISION not in rec["fields"] for batch in writes for rec in batch))

    def test_manual_only_edit_and_reopened_archive_are_idempotent(self):
        _,billing=self.current(balance="1100000")
        stored,_,_,_=self.sync(self.previous(),billing=billing)
        stored.update(self.MANAGEMENT)
        stored["관리 메모"]="사용자가 후속 메모를 수정함"
        again,writes,result,reads=self.sync(stored,billing=billing)
        self.assertEqual(result,(0,0,1))
        self.assertEqual(writes,[])
        self.assertEqual(reads,["project_board_existing"])
        self.assertEqual(again["관리 메모"],stored["관리 메모"])

    def test_current_unknown_progress_clears_previous_number(self):
        old={**self.previous(),"Progress %":80}
        desired={**self.row(),"PM Source Coverage":"CURRENT_INPUT"}
        stored,writes,_,_=self.sync(old,desired=desired)
        self.assertIsNone(stored["Progress %"])
        self.assertIsNone(writes[0][0]["fields"]["Progress %"])

    def test_carryover_only_updates_advisory_fields_and_preserves_timestamp(self):
        current={**self.row(),"PM Source Coverage":"CURRENT_INPUT"}
        # Existing different canonical project is absent from this input.
        stale_pid="AMEA2026000002"
        previous={"Source Key":"PROJECT:"+stale_pid,"AMEA":stale_pid,
                  "Workflow Lane":"PAID_ARCHIVED","Payment State":"PAID_VERIFIED",
                  "Last Sync KST":"previous","관리 메모":"keep",
                  "PM Quote Link":"EXACT_QUOTE_SNAPSHOT","Progress %":100}
        stored,writes,result,_=self.sync(previous,desired=current)
        # creates happen before updates. The old row stays first.
        self.assertEqual(stored["Workflow Lane"],previous["Workflow Lane"])
        self.assertEqual(stored["Payment State"],previous["Payment State"])
        self.assertEqual(stored["Last Sync KST"],"previous")
        self.assertEqual(stored["관리 메모"],"keep")
        self.assertEqual(stored["Progress %"],100)
        self.assertEqual(stored["PM Source Coverage"],"CARRYOVER_REVIEW")
        self.assertEqual(stored["PM Quote Link"],"NOT_RECHECKED")
        self.assertEqual(set(writes[-1][0]["fields"]),set(m.DATA_FIELDS))
        self.assertEqual(result[:2],(1,1))

    def test_reopened_payment_state_requires_successful_readback(self):
        _,billing=self.current(balance="1100000")
        def stale_readback(records):
            records[0]["fields"]["Workflow Lane"]="PAID_ARCHIVED"
        with self.assertRaisesRegex(SafeError,"PROJECT_BOARD_READBACK_MISMATCH"):
            self.sync(self.previous(),billing=billing,tamper=stale_readback)


class MetadataTests(unittest.TestCase):
    @staticmethod
    def fields(table):
        return [{"field_name":name,"type":kind,"field_id":"fld"+str(i),
                 "property":copy.deepcopy(m.SIF_CHOICE_SPEC["property"]) if name==m.SIF_DECISION else {"formatter":"0" if name in
                     m.COUNT_FIELD_FORMATS.get(table,set()) else "0.00"}}
                for i,(name,kind) in enumerate(m.SCHEMAS[table])]

    @staticmethod
    def views(table,fields):
        ids={row["field_name"]:row["field_id"] for row in fields}
        catalog=[];details={}
        for i,spec in enumerate(m.VIEW_SPECS[table]):
            vid="vew"+str(i)
            row={"view_name":spec[0],"view_id":vid}
            catalog.append(row)
            conditions=[{"field_id":ids[name],"operator":"is",
                         "value":m.json.dumps([value])}
                        for name,value in zip(spec[1::2],spec[2::2]) if name]
            details[vid]={**row,"property":{"filter_info":{
                "conjunction":"and","conditions":conditions}}}
        return catalog,details

    def test_one_page_steady_state_uses_49_metadata_reads_without_writes(self):
        """Prior 46 reads + three SIF work-queue view details."""
        root="/base";catalog=[];responses={};details={};reads=[]
        for i,table in enumerate(m.SCHEMAS):
            tid="tbl"+str(i);path=root+"/tables/"+tid
            catalog.append({"name":table,"table_id":tid})
            fields=self.fields(table)
            views,by_id=self.views(table,fields)
            responses[path+"/fields"]=fields
            responses[path+"/views"]=views
            details.update({path+"/views/"+vid:view for vid,view in by_id.items()})
        responses[root+"/tables"]=catalog
        def listing(url,token,action):
            reads.append((action,url))
            return copy.deepcopy(responses[url])
        def api(method,url,token,**kwargs):
            self.assertEqual(method,"GET","unchanged metadata must not be written")
            reads.append((method,url))
            return {"view":copy.deepcopy(details[url])}
        with mock.patch.object(m,"list_all",side_effect=listing), \
             mock.patch.object(web,"list_all",side_effect=listing), \
             mock.patch.object(web,"get_fields",side_effect=lambda token,path:
                               listing(path+"/fields",token,"view_fields")), \
             mock.patch.object(m,"api",side_effect=api), \
             mock.patch.object(web,"api",side_effect=api):
            paths=m.ensure_tables("token",root)
            m.setup_views("token",paths)
        self.assertEqual(set(paths),set(m.SCHEMAS))
        self.assertEqual(len(reads),49)
        self.assertEqual(sum(url.endswith("/views") for _,url in reads),10)
        self.assertEqual(sum(action=="GET" for action,_ in reads),28)

    def test_quote_scope_does_not_provision_pm_fields_or_risk_view(self):
        table="Project Progress Board"
        fields=[row for row in self.fields(table)
                if row["field_name"] not in (*m.SIGNAL_FIELDS,*m.DATA_FIELDS,*(n for n,_ in m.SIF_DECISION_SCHEMA))]
        specs=tuple(spec for spec in m.VIEW_SPECS[table] if spec[0] not in {
            "04 위험 검토","05 연결 충돌","06 연결 확인","07 이전 원본 보존",*m.SIF_VIEW_NAMES})
        with mock.patch.dict(m.SCHEMAS,{table:m.SCHEMAS[table]},clear=True), \
             mock.patch.object(m,"table_catalog",return_value={table:["tbl1"]}), \
             mock.patch.object(m,"list_all",return_value=fields), \
             mock.patch.object(m,"api") as mutation:
            self.assertEqual(m.ensure_tables("token","/base",scope="quote"),
                             {table:"/base/tables/tbl1"})
            mutation.assert_not_called()
        # Keep the risk spec in the real view contract. Build a fixture without
        # its fields or view, then exercise quote scope against that fixture.
        with mock.patch.dict(m.VIEW_SPECS,{table:specs},clear=True):
            catalog,details=self.views(table,fields)
        with mock.patch.dict(m.VIEW_SPECS,{table:m.VIEW_SPECS[table]},clear=True), \
             mock.patch.object(web,"get_fields",return_value=fields), \
             mock.patch.object(web,"list_all",return_value=catalog), \
             mock.patch.object(web,"api",side_effect=lambda method,url,token,**kw:
                               {"view":details[url.rsplit("/",1)[-1]]}) as getter, \
             mock.patch.object(m,"api") as mutation:
            m.setup_views("token",{table:"/table"},scope="quote")
            self.assertEqual(getter.call_count,len(specs))
            mutation.assert_not_called()

    def test_duplicate_project_signal_field_fails_before_mutation(self):
        table="Project Progress Board"
        fields=self.fields(table)
        field=next(row for row in fields if row["field_name"]=="PM Risk")
        with mock.patch.dict(m.SCHEMAS,{table:m.SCHEMAS[table]},clear=True), \
             mock.patch.object(m,"table_catalog",return_value={table:["tbl1"]}), \
             mock.patch.object(m,"list_all",return_value=[*fields,{**field,"field_id":"fldDuplicate"}]), \
             mock.patch.object(m,"api") as mutation:
            with self.assertRaisesRegex(SafeError,"PROJECT_SIGNAL_SCHEMA_REVIEW_REQUIRED"):
                m.ensure_tables("token","/base",scope="operations")
            mutation.assert_not_called()

    def test_sif_schema_migration_preserves_other_fields_and_choice_options(self):
        table=m.PROJECT_BOARD_TABLE;complete=self.fields(table)
        new={name for name,_ in m.SIF_DECISION_SCHEMA}
        before=[row for row in complete if row["field_name"] not in new]
        with mock.patch.dict(m.SCHEMAS,{table:m.SCHEMAS[table]},clear=True), \
             mock.patch.object(m,"table_catalog",return_value={table:["tbl1"]}), \
             mock.patch.object(m,"list_all",side_effect=[before,complete]), \
             mock.patch.object(m,"api",return_value={}) as api:
            m.ensure_tables("token","/base",scope="operations")
            self.assertEqual(api.call_count,3)
            self.assertEqual({c.kwargs["data"]["field_name"] for c in api.call_args_list},new)
            choice=next(c.kwargs["data"] for c in api.call_args_list if c.kwargs["data"]["field_name"]==m.SIF_DECISION)
            self.assertEqual(choice,m.SIF_CHOICE_SPEC)
            self.assertNotIn("default_value",choice)
        self.assertEqual([v[-1] for v in m.SIF_VIEWS],["SIF_REVIEW","PREPAYMENT_PATH","SIF_APPROVED_FOLLOWUP"])

    def test_weekly_stack_and_version_migration_creates_only_declared_fields(self):
        table=m.QUOTE_REVIEW_TABLE;complete=self.fields(table)
        stack={name for name,_ in (*m.QUOTE_STACK_FIELDS,*m.QUOTE_VERSION_FIELDS)}
        self.assertEqual(len(stack),8)
        before=[row for row in complete if row["field_name"] not in stack]
        for scope in ("quote","all"):
            with self.subTest(scope=scope), \
                 mock.patch.dict(m.SCHEMAS,{table:m.SCHEMAS[table]},clear=True), \
                 mock.patch.object(m,"table_catalog",return_value={table:["tbl1"]}), \
                 mock.patch.object(m,"list_all",side_effect=[before,complete]) as listing, \
                 mock.patch.object(m,"api",return_value={}) as api:
                m.ensure_tables("token","/base",scope=scope)
                self.assertEqual(listing.call_count,2)
                self.assertEqual(api.call_count,8)
                self.assertEqual({c.kwargs["data"]["field_name"] for c in api.call_args_list},stack)
                self.assertTrue(all(c.args[0]=="POST" and c.args[1]=="/base/tables/tbl1/fields" for c in api.call_args_list))
        with mock.patch.dict(m.SCHEMAS,{table:m.SCHEMAS[table]},clear=True), \
             mock.patch.object(m,"table_catalog",return_value={table:["tbl1"]}), \
             mock.patch.object(m,"list_all",return_value=before), \
             mock.patch.object(m,"api") as api:
            m.ensure_tables("token","/base",scope="operations")
            api.assert_not_called()

    def test_field_creation_requires_fresh_schema_readback(self):
        table="Monthly Tax Invoice";complete=self.fields(table)
        before=[row for row in complete if row["field_name"]!="Net Revenue M KRW"]
        for readback,valid in ((complete,True),(before,False)):
            with self.subTest(persisted=valid), \
                 mock.patch.dict(m.SCHEMAS,{table:m.SCHEMAS[table]},clear=True), \
                 mock.patch.object(m,"table_catalog",return_value={table:["tbl1"]}), \
                 mock.patch.object(m,"list_all",side_effect=[before,readback]) as listing, \
                 mock.patch.object(m,"api",return_value={}) as api:
                if valid:
                    m.ensure_tables("token","/base")
                else:
                    with self.assertRaisesRegex(SafeError,"METRIC_SCHEMA_MISMATCH"):
                        m.ensure_tables("token","/base")
                self.assertEqual(listing.call_count,2)
                api.assert_called_once()
                self.assertEqual(api.call_args.args[0],"POST")

    def test_wrong_schema_type_stops_before_mutation(self):
        table="Monthly Tax Invoice";fields=self.fields(table)
        fields[0]["type"]=2
        with mock.patch.dict(m.SCHEMAS,{table:m.SCHEMAS[table]},clear=True), \
             mock.patch.object(m,"table_catalog",return_value={table:["tbl1"]}), \
             mock.patch.object(m,"list_all",return_value=fields), \
             mock.patch.object(m,"api") as api:
            with self.assertRaisesRegex(SafeError,"METRIC_SCHEMA_TYPE_MISMATCH"):
                m.ensure_tables("token","/base")
            api.assert_not_called()

    def test_invisible_created_table_is_not_accepted(self):
        table="Project SIF Monitor"
        with mock.patch.dict(m.SCHEMAS,{table:m.SCHEMAS[table]},clear=True), \
             mock.patch.object(m,"table_catalog",return_value={}) as catalog, \
             mock.patch.object(m,"api",return_value={"table_id":"tbl1"}), \
             mock.patch.object(m,"list_all") as fields:
            with self.assertRaisesRegex(SafeError,"METRIC_TABLE_CREATE_READBACK_FAILED"):
                m.ensure_tables("token","/base")
            self.assertEqual(catalog.call_count,2)
            fields.assert_not_called()

    def test_unchanged_integer_formats_validate_initial_live_fields(self):
        table="Weekly Quote KPI";fields=self.fields(table)
        with mock.patch.object(m,"api") as api,mock.patch.object(m,"list_all") as listing:
            m.ensure_integer_field_display("token","/table",table,fields)
            api.assert_not_called();listing.assert_not_called()
            broken=[row for row in fields if row["field_name"]!="Approved Quote Count"]
            with self.assertRaisesRegex(SafeError,"METRIC_NUMERIC_FORMAT_SOURCE_MISSING"):
                m.ensure_integer_field_display("token","/table",table,broken)

    def test_formatter_put_still_requires_successful_response_and_readback(self):
        table="Monthly Tax Invoice";before=self.fields(table)
        before[2]["property"]={"formatter":"0.0"}
        response={"field":{"field_name":"Invoice Count","property":{"formatter":"0"}}}
        with mock.patch.object(m,"api",return_value=response), \
             mock.patch.object(m,"list_all",return_value=before) as listing:
            with self.assertRaisesRegex(SafeError,"METRIC_INTEGER_FIELD_FORMAT_READBACK_FAILED"):
                m.ensure_integer_field_display("token","/table",table,before)
            listing.assert_called_once()
        with mock.patch.object(m,"api",return_value={}), \
             mock.patch.object(m,"list_all") as listing:
            with self.assertRaisesRegex(SafeError,"METRIC_NUMERIC_FORMAT_UPDATE_UNVERIFIED"):
                m.ensure_integer_field_display("token","/table",table,before)
            listing.assert_not_called()

    def test_final_view_catalog_rejects_deleted_renamed_replaced_and_duplicate_views(self):
        table="Project Progress Board";fields=self.fields(table)
        catalog,details=self.views(table,fields)
        changed=[
            catalog[1:],
            [{**catalog[0],"view_name":"renamed"},*catalog[1:]],
            [{**catalog[0],"view_id":"vewReplacement"},*catalog[1:]],
            [*catalog,{**catalog[0],"view_id":"vewDuplicate"}],
        ]
        for final in changed:
            with self.subTest(final=final[0]), \
                 mock.patch.dict(m.VIEW_SPECS,{table:m.VIEW_SPECS[table]},clear=True), \
                 mock.patch.object(web,"get_fields",return_value=fields), \
                 mock.patch.object(web,"list_all",side_effect=[catalog,final]), \
                 mock.patch.object(web,"api",side_effect=lambda method,url,token,**kw:
                                   {"view":details[url.rsplit("/",1)[-1]]}), \
                 mock.patch.object(m,"api") as mutation:
                with self.assertRaisesRegex(SafeError,
                        "METRIC_VIEW_CATALOG_READBACK_MISMATCH|DUPLICATE_OR_EMPTY_VIEW_METADATA"):
                    m.setup_views("token",{table:"/table"})
                mutation.assert_not_called()

    def test_duplicate_initial_view_names_fail_before_individual_reads(self):
        table="Project SIF Monitor";fields=self.fields(table)
        catalog,_=self.views(table,fields)
        with mock.patch.dict(m.VIEW_SPECS,{table:m.VIEW_SPECS[table]},clear=True), \
             mock.patch.object(web,"get_fields",return_value=fields), \
             mock.patch.object(web,"list_all",return_value=[*catalog,catalog[0]]), \
             mock.patch.object(web,"api") as api:
            with self.assertRaisesRegex(SafeError,"DUPLICATE_OR_EMPTY_VIEW_METADATA"):
                m.setup_views("token",{table:"/table"})
            api.assert_not_called()

    def test_deleted_existing_view_fails_instead_of_recreating_its_id(self):
        table="Project SIF Monitor";fields=self.fields(table)
        catalog,_=self.views(table,fields)
        with mock.patch.dict(m.VIEW_SPECS,{table:m.VIEW_SPECS[table]},clear=True), \
             mock.patch.object(web,"get_fields",return_value=fields), \
             mock.patch.object(web,"list_all",return_value=catalog), \
             mock.patch.object(web,"api",side_effect=SafeError("VIEW_DELETED")) as api:
            with self.assertRaisesRegex(SafeError,"VIEW_DELETED"):
                m.setup_views("token",{table:"/table"})
            api.assert_called_once()
            self.assertEqual(api.call_args.args[0],"GET")

    def test_missing_view_is_relisted_before_creation(self):
        table="Project SIF Monitor";fields=self.fields(table)
        catalog,details=self.views(table,fields)
        def api(method,url,token,**kwargs):
            self.assertEqual(method,"GET","concurrently created view must be reused")
            return {"view":details[url.rsplit("/",1)[-1]]}
        with mock.patch.dict(m.VIEW_SPECS,{table:m.VIEW_SPECS[table]},clear=True), \
             mock.patch.object(web,"get_fields",return_value=fields), \
             mock.patch.object(web,"list_all",side_effect=[catalog[1:],catalog,catalog]) as listing, \
             mock.patch.object(web,"api",side_effect=api):
            m.setup_views("token",{table:"/table"})
            self.assertEqual(listing.call_count,3)

    def test_invisible_created_view_is_not_accepted(self):
        table="Project SIF Monitor";fields=self.fields(table)
        with mock.patch.dict(m.VIEW_SPECS,{table:(m.VIEW_SPECS[table][0],)},clear=True), \
             mock.patch.object(web,"get_fields",return_value=fields), \
             mock.patch.object(web,"list_all",return_value=[]), \
             mock.patch.object(web,"api",return_value={}) as api:
            with self.assertRaisesRegex(SafeError,"VIEW_CREATE_NOT_VERIFIED"):
                m.setup_views("token",{table:"/table"})
            api.assert_called_once()
            self.assertEqual(api.call_args.args[0],"POST")

    def test_filtered_view_keeps_owner_condition_and_verifies_patch(self):
        table="Project Progress Board";fields=self.fields(table)
        spec=m.VIEW_SPECS[table][2]
        with mock.patch.dict(m.VIEW_SPECS,{table:(spec,)},clear=True):
            catalog,details=self.views(table,fields)
            final=details["vew0"]
            pending={**final,"view_name":"설정중_"+spec[0],"property":{}}
            for readback,valid in ((final,True),(pending,False)):
                with self.subTest(persisted=valid), \
                     mock.patch.object(web,"get_fields",return_value=fields), \
                     mock.patch.object(web,"list_all",side_effect=[
                         [{"view_name":pending["view_name"],"view_id":"vew0"}],catalog]), \
                     mock.patch.object(web,"api",side_effect=[{"view":pending},{"view":readback}]), \
                     mock.patch.object(m,"api",return_value={}) as patch:
                    if valid:
                        m.setup_views("token",{table:"/table"})
                    else:
                        with self.assertRaisesRegex(SafeError,"METRIC_FILTER_READBACK_FAILED"):
                            m.setup_views("token",{table:"/table"})
                    patch.assert_called_once()
                    conditions=patch.call_args.kwargs["data"]["property"]["filter_info"]["conditions"]
                    self.assertEqual(conditions,final["property"]["filter_info"]["conditions"])
                    self.assertEqual(len(conditions),2)


if __name__=="__main__":
    unittest.main()
