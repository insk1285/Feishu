import copy
import hashlib
import json
import unittest
from unittest.mock import Mock,patch

import quote_weekly_creation_evidence as c
import quote_weekly_source_parity as parity
from global_relationship_coverage import quote18

Q1="QID-2026-11-27-000001"
Q2="QID-2026-11-20-000002"
ID1="a0P123456789012"
ID2="a0P123456789013"
W="2026-11-27 ~ 2026-12-03"


def receipt(detail):
    headers,rows=detail[0],detail[1:]
    return [["Entity","Source Received KST","Ingest Checked KST","Rows","Unique IDs",
             "Duplicate IDs","Missing IDs","Content SHA256","State","Source Kind"],
            ["Quotation","2026-12-02 17:00:09 KST","2026-12-02 17:15:09 KST",
             str(len(rows)),str(len({r[0] for r in rows})),
             str(len(rows)-len({r[0] for r in rows})),"0",
             hashlib.sha256(json.dumps([headers,rows],ensure_ascii=False,
                               separators=(",",":")).encode()).hexdigest(),
             "STAGED_NOT_PROMOTED","QQ IMAP"]]


def fixture():
    weekly=[parity.HEAD_WEEK,["2026-11-27","2026-12-03","basis","0","0","0","2","1"],
            ["2026-11-20","2026-11-26","basis","0","0","0"]]
    approvals=[parity.HEAD_APPROVAL,
               ["2026-11-28 10:00:00","",Q1,ID1,"APPROVED_TEXT",W],
               ["2026-11-29","",Q2,quote18(ID2),"APPROVED_TEXT",W]]
    detail=[["SFDC Quotation ID","Created Date"],[Q1,"11/27/2026"],
            [Q1,"2026-11-27"],[Q2,"11/20/2026"]]
    headers=[["AMEA Quotation ID","Salesforce Record ID"],[Q1,quote18(ID1)],[Q2,ID2]]
    return [weekly,approvals,detail,receipt(detail),headers]


def summarize(data):
    data[3]=receipt(data[2])
    return c.summarize(*data)


class CreationTests(unittest.TestCase):
    def test_exact_unique_id_and_consistent_date(self):
        out=summarize(fixture())
        self.assertEqual(out["approval_observations"],2)
        self.assertEqual(out["approval_states"]["SAME_WEEK_REPORT_DATE"],1)
        self.assertEqual(out["approval_states"]["EARLIER_WEEK_REPORT_DATE"],1)
        self.assertEqual(out["week_states"]["H_REPORT_DATE_PARITY"],1)
        self.assertEqual(out["week_states"]["NO_APPROVAL_EVIDENCE"],1)
        self.assertEqual(out["full_parity_approved_members"],2)
        self.assertEqual(out["full_parity_same_week_members"],1)
        self.assertFalse(out["live_sfdc_created_date_verified"])
        self.assertEqual(out["target_writes"],0)
        for identifier in (Q1,Q2,ID1,ID2):
            self.assertNotIn(identifier,json.dumps(out))

    def test_partial_detail_never_compares_h_or_imputes_zero(self):
        d=fixture();d[2].pop()
        out=summarize(d)
        self.assertEqual(out["approval_states"]["DETAIL_ROWS_MISSING"],1)
        self.assertEqual(out["week_states"]["DETAIL_COVERAGE_INCOMPLETE"],1)
        self.assertEqual(out["full_parity_approved_members"],0)

    def test_missing_and_conflicting_detail_dates(self):
        for value,state in (("","DETAIL_DATE_MISSING_OR_INVALID"),
                            ("11/26/2026","DETAIL_DATE_CONFLICT"),
                            ("garbage","DETAIL_DATE_MISSING_OR_INVALID")):
            d=fixture();d[2][2][1]=value
            self.assertEqual(summarize(d)["approval_states"][state],1)

    def test_future_creation_or_qid_literal_not_used_as_date(self):
        d=fixture();d[2][1][1]=d[2][2][1]="12/01/2026"
        self.assertEqual(summarize(d)["approval_states"]["CREATED_AFTER_APPROVAL_OR_RECEIPT"],1)
        d=fixture();d[2][1][1]=d[2][2][1]=""
        self.assertEqual(summarize(d)["approval_states"]["DETAIL_DATE_MISSING_OR_INVALID"],1)

    def test_ambiguous_header_and_approval_qid_conflict(self):
        d=fixture();d[4].append([Q1,quote18(ID2)])
        self.assertEqual(summarize(d)["approval_states"]["HEADER_ID_OR_QID_AMBIGUOUS"],2)
        d=fixture();d[1][1][2]=Q2
        self.assertEqual(summarize(d)["approval_states"]["APPROVAL_QID_CONFLICT"],1)
        d=fixture();d[4].pop()
        self.assertEqual(summarize(d)["approval_states"]["HEADER_ID_MISSING"],1)

    def test_id_aliases_and_wrong_week_stay_review(self):
        d=fixture();r=copy.deepcopy(d[1][1]);r[3]=quote18(ID1)
        d[1].append(r);d[0][1][6]="3"
        self.assertEqual(summarize(d)["approval_states"]["ID_ALIAS_OR_WEEK_CONFLICT"],2)
        d=fixture();d[1][1][0]="2026-11-26"
        self.assertEqual(summarize(d)["approval_states"]["APPROVAL_DATE_REVIEW"],1)
        d=fixture();d[1][1][3]="bad_id"
        self.assertEqual(summarize(d)["approval_states"]["ID_FORMAT_REVIEW"],1)

    def test_complete_week_h_mismatch_and_missing(self):
        d=fixture();d[0][1][7]="2"
        self.assertEqual(summarize(d)["week_states"]["H_SOURCE_INVALID_OR_MISMATCH"],1)
        d[0][1][7]=""
        self.assertEqual(summarize(d)["week_states"]["H_SOURCE_MISSING"],1)

    def test_approval_date_diagnostics_do_not_relax_parser(self):
        for raw,state in (("","APPROVAL_DATE_EMPTY"),
                          ("11/28/2026","APPROVAL_DATE_NON_ISO_FORMAT"),
                          ("2026-11-28 10:00","APPROVAL_DATE_ISO_DATETIME_VARIANT"),
                          ("2026-02-30","APPROVAL_DATE_INVALID"),
                          ("2026-11-26","APPROVAL_DATE_OUTSIDE_WEEK")):
            with self.subTest(raw=raw):
                d=fixture();d[1][1][0]=raw
                out=summarize(d)
                self.assertEqual(out["approval_states"]["APPROVAL_DATE_REVIEW"],1)
                self.assertEqual(out["approval_date_reasons"][state],1)
                self.assertEqual(out["approval_date_primary_reasons"][state],1)
                self.assertEqual(sum(out["approval_date_primary_reasons"].values()),1)
                self.assertEqual(out["week_states"]["DETAIL_COVERAGE_INCOMPLETE"],1)
                self.assertNotIn(ID1,json.dumps(out))

    def test_date_reasons_overlap_but_primary_counts_once(self):
        d=fixture()
        d[1][1][0]=""
        row=copy.deepcopy(d[1][1]);row[0]="2026-11-26"
        d[1].append(row)
        out=summarize(d)
        self.assertEqual(out["approval_date_reasons"]["APPROVAL_DATE_EMPTY"],1)
        self.assertEqual(out["approval_date_reasons"]["APPROVAL_DATE_OUTSIDE_WEEK"],1)
        self.assertEqual(sum(out["approval_date_reasons"].values()),2)
        self.assertEqual(sum(out["approval_date_primary_reasons"].values()),1)
        self.assertEqual(out["approval_states"]["APPROVAL_DATE_REVIEW"],1)

    def test_explicit_approval_qid_column_conflict_holds(self):
        d=fixture();d[1][1][1]=Q2
        self.assertEqual(summarize(d)["approval_states"]["APPROVAL_QID_CONFLICT"],1)
        d=fixture();d[1][1][1]="AMEA2026000001"
        self.assertEqual(summarize(d)["approval_states"]["SAME_WEEK_REPORT_DATE"],1)

    def test_mismatch_details_are_aggregate_and_bounded_to_complete_week(self):
        d=fixture();d[0][1][7]="2"
        out=summarize(d)
        self.assertEqual(out["complete_mismatch_weeks"],[{
            "week_start":"2026-11-27","week_end":"2026-12-03",
            "approved_members":2,"report_same_week":1,"source_h":2,
            "delta_report_minus_h":-1}])
        self.assertNotIn(ID1,json.dumps(out))
        self.assertNotIn(Q1,json.dumps(out))
        d[0][1][7]="private-invalid-cell"
        out=summarize(d)
        self.assertIsNone(out["complete_mismatch_weeks"][0]["source_h"])
        self.assertNotIn("private-invalid-cell",json.dumps(out))
        d[2].pop()
        self.assertEqual(summarize(d)["complete_mismatch_weeks"],[])

    def test_receipt_digest_must_match(self):
        d=fixture();d[2][1][1]="11/26/2026"
        with self.assertRaisesRegex(c.ReportSourceError,"HASH_MISMATCH"):
            c.summarize(*d)

    def test_repeated_snapshot_drift_holds(self):
        d=fixture();new=copy.deepcopy(d);new[0][1][7]="2"
        with patch.object(c,"observe",side_effect=[({},d),({},new)]):
            with self.assertRaisesRegex(c.CreationAuditError,"REPEATED_SNAPSHOT_CHANGED"):
                c.run(Mock())

    def test_exact_dynamic_grid_range_binding_and_change(self):
        data=fixture()
        cat={tab:(i,120+i,26) for i,(tab,_,_) in enumerate(c.SPECS)}
        ranges=[{"range":"'"+tab+"'!A1:"+col+str(cat[tab][1]),"majorDimension":"ROWS","values":rows}
                for (tab,col,_),rows in zip(c.SPECS,data)]
        session=Mock()
        session.get.return_value.ok=True
        session.get.return_value.json.return_value={"spreadsheetId":parity.SHEET,"valueRanges":ranges}
        with patch.object(c,"catalog",side_effect=[cat,cat]):
            self.assertEqual(c.observe(session),(cat,data))
        wrong=copy.deepcopy(cat);wrong[c.LINE_TAB]=(2,999,26)
        with patch.object(c,"catalog",side_effect=[cat,wrong]):
            with self.assertRaisesRegex(c.CreationAuditError,"GRID_CHANGED"):c.observe(session)
        ranges[2]["range"]="'wrong'!A1:Y122"
        with patch.object(c,"catalog",return_value=cat):
            with self.assertRaisesRegex(c.CreationAuditError,"BATCH_RANGE"):c.observe(session)

    def test_catalog_refuses_unbounded_or_duplicate_sheet(self):
        rows=[{"properties":{"title":tab,"sheetId":i,
                             "gridProperties":{"rowCount":1000,"columnCount":26}}}
              for i,(tab,_,_) in enumerate(c.SPECS)]
        session=Mock();session.get.return_value.ok=True
        session.get.return_value.json.return_value={"spreadsheetId":parity.SHEET,"sheets":rows}
        self.assertEqual(len(c.catalog(session)),5)
        rows[2]["properties"]["gridProperties"]["rowCount"]=10001
        with self.assertRaisesRegex(c.CreationAuditError,"GRID_BOUND"):c.catalog(session)


if __name__=="__main__":unittest.main()
