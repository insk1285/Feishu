#!/usr/bin/env python3
"""Offline contract tests for three Salesforce subscription report imports."""
import io
import sys
import pathlib
import unittest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from three_report_email_ingest import matrix, classify, validate, digest, filter_fresh, missing_report_types, trusted_report_message
from three_report_relationship_qc import compare

class ReportIngestTests(unittest.TestCase):
    def fixture(self, kind, count):
        if kind == "Leads":
            headers = ["SFDC Lead ID", "Lead ID", "Opportunity ID.1", "Description"]
            rows = [[f"00Q{i:05d}", f"Lead-{i}", "", f"Inquiry {i}"] for i in range(count)]
        elif kind == "Opportunities":
            headers = ["Opportunity ID", "Lead Converted ID", "Stage"]
            rows = [[f"Opp-{i}", f"Lead-{i}", "Prospective"] for i in range(count)]
        else:
            headers = ["SFDC Quotation ID", "Quotation Product ID", "Opportunity ID", "Quote Process Name"]
            rows = [[f"QID-{i//3}", f"QD-{i//2}", f"Opp-{i//3}", "Sequencing"] for i in range(count)]
        text = "<table><tr>" + "".join("<th>" + h + "</th>" for h in headers) + "</tr>"
        text += "".join("<tr>" + "".join("<td>" + v + "</td>" for v in row) + "</tr>" for row in rows) + "</table>"
        return text.encode("utf-8"), headers, rows

    def test_all_three_schemas(self):
        for kind, count in (("Leads", 60), ("Opportunities", 110), ("Quotation", 120)):
            with self.subTest(kind=kind):
                blob, headers, rows = self.fixture(kind, count)
                found_headers, found_rows = matrix(blob, "sf.xls")
                self.assertEqual(classify(found_headers), kind)
                stats = validate(kind, found_headers, found_rows)
                self.assertEqual(stats["rows"], count)
                self.assertEqual(stats["missing"], 0)
                self.assertEqual(digest(found_headers, found_rows), digest(headers, rows))
    def test_fourth_quote_header_separate_from_process_report(self):
        from three_report_email_ingest import HEADER_FIELDS, HEADER_KIND, SCHEMAS, REPORT_SCHEMAS
        self.assertEqual(set(SCHEMAS),{"Leads","Opportunities","Quotation"})
        self.assertEqual(set(REPORT_SCHEMAS),set(SCHEMAS)|{HEADER_KIND})
        headers=list(HEADER_FIELDS)
        def record(i):
            data={"Quotation: SFDC Quotation ID":"QID-2026-12-09-"+str(100000+i),
                  "Quotation: ID":"a0P"+str(i).zfill(12),
                  "Quotation Name":"synthetic project "+str(i),
                  "Opportunity ID":"Opp-"+str(i),"Active":"1","Sync CMS":"0",
                  "Exclude Tax After Discount USD":"0" if i==0 else "123.45",
                  "Quotation Create Date":"2026-12-09"}
            return [data.get(h,"") for h in headers]
        rows=[record(i) for i in range(100)]
        html="<table><tr>"+"".join("<th>"+h+"</th>" for h in headers)+"</tr>"
        html+="".join("<tr>"+"".join("<td>"+v+"</td>" for v in r)+"</tr>" for r in rows)+"</table>"
        h,r=matrix(html.encode(),"synthetic quotation header.xls")
        self.assertEqual(classify(h),HEADER_KIND)
        self.assertEqual(validate(HEADER_KIND,h,r)["unique"],100)
        for col,value,reason in (("Quotation: ID",r[0][headers.index("Quotation: ID")],"RECORD_ID"),
                                ("Active","unknown","NAME_OR_ACTIVE"),
                                ("Exclude Tax After Discount USD","-1","AMOUNT")):
            changed=[row[:] for row in r]
            changed[1][headers.index(col)]=value
            with self.assertRaisesRegex(ValueError,reason):
                validate(HEADER_KIND,h,changed)
        self.assertEqual(missing_report_types({k:{} for k in ("Leads","Opportunities","Quotation")}),[])

    def test_conflicting_lead_ids_rejected(self):
        _, headers, rows = self.fixture("Leads", 60)
        rows[-1][0] = rows[0][0]
        with self.assertRaisesRegex(ValueError, "DUPLICATE_PRIMARY_IDS"):
            validate("Leads", headers, rows)
    def test_missing_opportunity_id_rejected(self):
        _, headers, rows = self.fixture("Opportunities", 110)
        rows[0][0] = ""
        with self.assertRaisesRegex(ValueError, "MISSING_REQUIRED_IDS"):
            validate("Opportunities", headers, rows)
    def test_truncated_export_rejected(self):
        _, headers, rows = self.fixture("Quotation", 120)
        with self.assertRaisesRegex(ValueError, "TOO_FEW_ROWS"):
            validate("Quotation", headers, rows[:4])
    def test_quote_process_duplicates_allowed(self):
        _, headers, rows = self.fixture("Quotation", 120)
        stats = validate("Quotation", headers, rows)
        self.assertLess(stats["unique"], stats["rows"])
        self.assertGreater(stats["duplicates"], 0)
    def test_freshness_prevents_rollback(self):
        prior={"Leads":["Leads","2026-10-26 12:00:00 KST","","","","","","hash1","",""]}
        older={"Leads":{"stamp":"2026-10-26 08:00:00 KST","sha":"hash0"}}
        self.assertEqual(filter_fresh(older,prior),{})
        same={"Leads":{"stamp":"2026-10-26 12:00:00 KST","sha":"hash1"}}
        self.assertEqual(filter_fresh(same,prior),{})
        newer={"Leads":{"stamp":"2026-10-26 17:00:00 KST","sha":"hash2"}}
        self.assertEqual(filter_fresh(newer,prior),newer)

    def test_relation_audit_counts_process_rows_and_unique_quotes(self):
        leads=[["Lead ID"],["Lead-1"]]
        opportunities=[["Opportunity ID","Lead Converted ID"],["Opp-1","Lead-1"]]
        quotes=[["SFDC Quotation ID","Opportunity ID"],["Q-1","Opp-1"],["Q-1","Opp-1"],["Q-2","Opp-missing"],["Q-3",""]]
        result=compare(leads, opportunities, quotes)
        self.assertEqual(result["quotation_process_rows"],4)
        self.assertEqual(result["unique_quote_ids"],3)
        self.assertEqual(result["linked_quote_rows"],2)
        self.assertEqual(result["unique_quote_ids_with_link_issue"],2)
        self.assertEqual(result["qc"],"REVIEW")

    def test_missing_report_types_are_explicit(self):
        self.assertEqual(missing_report_types({}), ["Leads", "Opportunities", "Quotation"])
        self.assertEqual(missing_report_types({"Quotation": {}}), ["Leads", "Opportunities"])
        self.assertEqual(missing_report_types({kind: {} for kind in ("Leads", "Opportunities", "Quotation")}), [])

    def test_actual_qq_subscription_sender(self):
        self.assertTrue(trusted_report_message("Taehoon <taehoon.kim@novogene.com>", "Report results (Automation | Leads)"))
        self.assertTrue(trusted_report_message("taehoon.kim@novogene.com", "Report results (Copy of Automation | Opportunities)"))
        self.assertTrue(trusted_report_message("taehoon.kim@novogene.com", "Report results (Automation | Quotation)"))
        self.assertFalse(trusted_report_message("salesforce@novogene.com", "Report results (Automation | Leads)"))
        self.assertFalse(trusted_report_message("taehoon.kim@novogene.com", "New enquiry, please follow up ASAP"))
        self.assertFalse(trusted_report_message("spoof@other.example", "Report results (Automation | Leads)"))

    def test_lead_export_duplicate_opportunity_id_is_lossless(self):
        headers = ["SFDC Lead ID", "Lead ID", "Opportunity ID", "Opportunity ID", "Description"]
        rows = [[f"00Q-{i}", f"Lead-{i}", f"Opp-A-{i}", f"Opp-B-{i}", "hello"] for i in range(60)]
        html = "<table><tr>" + "".join("<th>"+h+"</th>" for h in headers) + "</tr>"
        html += "".join("<tr>"+"".join("<td>"+v+"</td>" for v in row)+"</tr>" for row in rows)+"</table>"
        actual_headers, actual_rows = matrix(html.encode(), "Leads.xls")
        self.assertEqual(actual_headers, ["SFDC Lead ID", "Lead ID", "Opportunity ID", "Opportunity ID.1", "Description"])
        self.assertEqual(actual_rows[0][2:4], ["Opp-A-0", "Opp-B-0"])
        self.assertEqual(validate(classify(actual_headers), actual_headers, actual_rows)["rows"], 60)

    def test_duplicate_primary_key_header_is_rejected(self):
        from three_report_email_ingest import unique_headers
        with self.assertRaisesRegex(ValueError, "DUPLICATE_PRIMARY_HEADER"):
            unique_headers(["SFDC Lead ID", "SFDC Lead ID", "Lead ID"], "Leads")

    def test_sfdc_lead_id_not_raw_crm_id_join(self):
        leads=[["Lead ID","SFDC Lead ID"],["00QTEST","Lead-2025-01-01-12345"]]
        opps=[["Opportunity ID","Lead Converted ID"],["Opp-1","Lead-2025-01-01-12345"]]
        quotes=[["SFDC Quotation ID","Opportunity ID"],["Q1","Opp-1"]]
        audit=compare(leads,opps,quotes)
        self.assertEqual(audit["lead_join_field"],"SFDC Lead ID")
        self.assertEqual(audit["opportunities_without_matching_export_lead"],0)
        self.assertEqual(audit["qc"],"PASS")

    def test_unknown_attachment_rejected(self):
        with self.assertRaisesRegex(ValueError, "UNRECOGNIZED_REPORT_SCHEMA"):
            matrix(b"<table><tr><th>Other</th><th>Amount</th></tr><tr><td>A</td><td>100</td></tr></table>", "x.xls")

if __name__ == "__main__":
    unittest.main()
