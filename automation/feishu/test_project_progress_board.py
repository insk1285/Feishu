#!/usr/bin/env python3
"""Source-backed project-by-project Feishu native web verification."""
import unittest
from project_progress_board import prepare_project_board,percent,bar,progress_phase,PROGRESS_PHASES
from project_settlement import FINAL_INVOICE_HANDOFF,FINAL_INVOICE_PHASE,FINAL_INVOICE_STAGE,finalize


PID="AMEA2026100751"
BASE={"Source Key":"PROJECT:"+PID,"AMEA":PID,"Project":"Korea-Yonsei-5-mRNA-AMEA2026100751",
      "Institution":"Yonsei Univ.","Customer":"Park","Service":"mRNASeq","Current Stage":"Sample Received",
      "Progress %":40,"SIF State":"NOT_VERIFIED","Next Action":"Please submit SIF","Evidence":"CSS PROJECT"}
def sources(**more):
    base={"CSS Project Dashboard":[{"project_id":PID,"current_stage":"Sample Received",
        "project_description":"Korea-Yonsei-5-mRNA-AMEA2026100751"}],
      "CSS Contract-SIF Tracker":[], "Quote Portfolio":[],
      "Feishu Latest Prepayments":[], "BI Project Lifecycle Overview":[]}
    return {**base,**more}

class ProjectBoardTests(unittest.TestCase):
    def test_full_exact_sfdc_quote_name_and_progress_bar(self):
        q="Korea-Yonsei-33-16SV4V5-WOBI-Prof.LeeTaeKwon-ParkSoHee-AMEA2026100751"
        r=prepare_project_board(sources(**{"Quote Portfolio":[
            {"Approved AMEA ID":PID,"Quote Name":q,"Active":"ACTIVE","Approval Match":"APPROVED"}
        ]}),[BASE])[0]
        self.assertEqual(r["Quote Full Name"],q)
        self.assertEqual(r["Quote Match State"],"SFDC_EXACT_VERIFIED")
        self.assertEqual(r["Progress Bar"],"████░░░░░░  40%")
        self.assertEqual(r["Progress %"],40)
        self.assertEqual(r["Progress Phase"],"02 샘플/QC")

    def test_prepaid_sif_waiver_still_follows_sample(self):
        sif={"project_id":PID,"Prepayment":"TRUE","Status":"SIF requested"}
        r=prepare_project_board(sources(**{"CSS Contract-SIF Tracker":[sif]}),[BASE])[0]
        self.assertEqual(r["Prepayment"],"YES")
        self.assertEqual(r["SIF State"],"WAIVED_PREPAYMENT")
        self.assertIn("SIF 면제",r["Next Action"])

    def test_submitted_sif_advances_and_tracks_followup(self):
        sif={"project_id":PID,"Prepayment":"TRUE","Status":"SIF received",
             "sif_first_seen_at":"2026-11-06"}
        r=prepare_project_board(sources(**{"CSS Contract-SIF Tracker":[sif]}),[BASE])[0]
        self.assertEqual(r["SIF State"],"SUBMITTED")
        self.assertIn("후속 공정",r["Next Action"])

    def test_invoice_does_not_automatically_complete_production(self):
        row={**BASE,"Current Stage":"Invoice issued","Progress %":100}
        r=prepare_project_board(sources(**{"CSS Project Dashboard":[
            {"project_id":PID,"current_stage":"Invoice issued"}
        ]}),[row])[0]
        self.assertNotIn("Progress %",r)
        self.assertEqual(r["Progress Bar"],"미확인")

    def test_verified_final_invoice_overrides_stale_sif_and_online_wait(self):
        old={**BASE,"Current Stage":"Awaiting Feedback(Project Start)","Progress %":20}
        css={"project_id":PID,"current_stage":"SIF approved"}
        inv=self.invoice_lifecycle()
        row=prepare_project_board(sources(**{"CSS Project Dashboard":[css],
            "BI Project Lifecycle Overview":[inv]}),[old])[0]
        self.assertEqual(row["Current Stage"],FINAL_INVOICE_STAGE)
        self.assertEqual(row["Progress Phase"],FINAL_INVOICE_PHASE)
        self.assertEqual(row["Progress %"],100)
        self.assertEqual(row["Completion Evidence"],FINAL_INVOICE_HANDOFF)
        self.assertEqual(row["Workflow Lane"],"PAYMENT_FOLLOWUP")
        self.assertEqual(row["Payment State"],"RECEIPT_NOT_VERIFIED")
        self.assertEqual(row["PM Status Check"],"FINAL_INVOICE_VERIFIED")
        self.assertIn("REVIEW_FINAL_INVOICE_VS_ONLINE",row["PM Check Reasons"])
        self.assertIn("최종 Invoice",row["Next Action"])
        self.assertEqual(inv["Feishu Status (latest)"],"Awaiting Feedback(Project Start)")

    def invoice_lifecycle(self,**changes):
        return {"AMEA":PID,"Project / Sub-project":"X209SC26102746-Z01",
            "CSS Stage (legacy)":FINAL_INVOICE_STAGE,
            "Feishu Status (latest)":"Awaiting Feedback(Project Start)",
            "Invoice Count":"1","Invoice Actual KRW":"1000000",
            "Billing Classification":"ISSUED (BALANCE UNVERIFIED)",
            "Open Statement Numbers":"","Pending Amount Evidence":"NO_OPEN_STATEMENT",
            "Pending KRW Verified":"",**changes}

    def test_partial_invoice_or_cross_project_or_invalid_proof_never_closes(self):
        css={"project_id":PID,"current_stage":"SIF approved"}
        partial=self.invoice_lifecycle(**{"Billing Classification":"ISSUED + STATEMENT PENDING",
            "Open Statement Numbers":"J002","Pending Amount Evidence":"AMOUNT_VERIFIED 1/1"})
        second=self.invoice_lifecycle(**{"Project / Sub-project":"X209SC26102746-Z02",
            "CSS Stage (legacy)":"Library preparation","Invoice Count":"0","Invoice Actual KRW":"0"})
        foreign=self.invoice_lifecycle(AMEA="AMEA2026010101")
        for rows in ([partial],[self.invoice_lifecycle(),second],
                     [self.invoice_lifecycle(),foreign],
                     [self.invoice_lifecycle(),self.invoice_lifecycle()],
                     [self.invoice_lifecycle(**{"Invoice Count":"0"})],
                     [self.invoice_lifecycle(**{"Feishu Status (latest)":"Cancelled"})],
                     [self.invoice_lifecycle(**{"CSS Stage (legacy)":"Invoice issued"})]):
            with self.subTest(rows=len(rows)):
                row=prepare_project_board(sources(**{"CSS Project Dashboard":[css],
                    "BI Project Lifecycle Overview":rows}),[BASE])[0]
                self.assertNotEqual(row["Completion Evidence"],FINAL_INVOICE_HANDOFF)
                self.assertEqual(row["Workflow Lane"],"PRODUCTION_ACTIVE")
                self.assertNotEqual(row.get("Progress %"),100)

    def test_final_invoice_prepaid_requires_real_handoff_and_all_children(self):
        second=self.invoice_lifecycle(**{"Project / Sub-project":"X209SC26102746-Z02"})
        row=prepare_project_board(sources(**{
            "CSS Contract-SIF Tracker":[{"project_id":PID,"Prepayment":"YES","Status":"SIF approved"}],
            "BI Project Lifecycle Overview":[self.invoice_lifecycle(),second]}),[BASE])[0]
        self.assertEqual(row["Completion Evidence"],FINAL_INVOICE_HANDOFF)
        self.assertEqual(row["Workflow Lane"],"PAYMENT_FOLLOWUP")
        self.assertEqual(row["Prepayment"],"YES")
        self.assertEqual(row["SIF State"],"APPROVED")
        # Invoice is the final pre-payment milestone, not bank evidence.
        self.assertEqual(finalize(row,{})["Workflow Lane"],"PAYMENT_FOLLOWUP")

    def test_css_fallback_does_not_claim_salesforce_verification(self):
        r=prepare_project_board(sources(),[BASE])[0]
        self.assertEqual(r["Quote Match State"],"CSS_ORIGINAL_UNVERIFIED")
        self.assertTrue(r["Quote Full Name"].startswith("Korea-Yonsei"))

    def test_multiple_valid_quotations_retained_and_flagged(self):
        r=prepare_project_board(sources(**{"Quote Portfolio":[
          {"Approved AMEA ID":PID,"Quote Name":"Q1","Active":"ACTIVE","Approval Match":"APPROVED"},
          {"Approved AMEA ID":PID,"Quote Name":"Q2","Active":"ACTIVE","Approval Match":"APPROVED"},
          {"Approved AMEA ID":PID,"Quote Name":"Wrong","Active":"ACTIVE","Approval Match":"NOT_APPROVED"}
        ]}),[BASE])[0]
        self.assertEqual(r["Quote Match State"],"MULTIPLE_QUOTE_REVIEW")
        self.assertEqual(r["Quote Full Name"],"Q1\nQ2")

    def test_unrelated_prepayment_fails_closed(self):
        r=prepare_project_board(sources(**{"Feishu Latest Prepayments":[{
          "Quotation Number":"AMEA2026999999","Project Number":"X209SC26090000"
        }]}),[BASE])[0]
        self.assertEqual(r["Prepayment"],"NOT_VERIFIED")

    def test_exact_x_prepayment_only_on_unique_subproject_parent(self):
        life={"AMEA":PID,"Project / Sub-project":"X209SC26102746-Z01"}
        prep={"Quotation Number":"AMEA2026100751-01","Project Number":"X209SC26102746"}
        r=prepare_project_board(sources(**{"BI Project Lifecycle Overview":[life],
          "Feishu Latest Prepayments":[prep]}),[BASE])[0]
        self.assertEqual(r["Prepayment"],"YES")
        self.assertEqual(r["Prepayment Evidence"],"FEISHU_UNIQUE_X")

    def test_po_report_is_inferred_not_po_mail_verified(self):
        life={"AMEA":PID,"CSS Stage (legacy)":"Final report ready"}
        r=prepare_project_board(sources(**{"BI Project Lifecycle Overview":[life]}),[BASE])[0]
        self.assertEqual(r["PO Evidence"],"REPORT_STATEMENT_INFERRED")

    def test_grouping_by_physical_stage_not_comparative_rank(self):
        sample={
            "SIF approved":"01 계약/SIF",
            "Sample Received":"02 샘플/QC",
            "Library QC":"03 라이브러리",
            "Sequencing run":"04 시퀀싱",
            "Data Ready":"05 데이터/리포트",
            "Final Report Ready":"05 데이터/리포트",
            "Invoice Issued":"진행 단계 미확인",
            "Statement confirmed":"진행 단계 미확인",
            "":"진행 단계 미확인",
        }
        self.assertEqual(len(PROGRESS_PHASES),7)
        for stage,expected in sample.items():
            with self.subTest(stage=stage):
                self.assertEqual(progress_phase(stage),expected)
    def test_no_invented_progress_from_sif_or_invoice(self):
        raw={**BASE,"Current Stage":"Invoice issued","Progress %":100}
        item=prepare_project_board(sources(**{"CSS Project Dashboard":[
            {"project_id":PID,"current_stage":"Invoice issued"}]}),[raw])[0]
        self.assertEqual(item["Progress Phase"],"진행 단계 미확인")
        self.assertNotIn("Progress %",item)

    def test_clamp_invalid_progress(self):
        self.assertIsNone(percent("-1"))
        self.assertIsNone(percent("103"))
        self.assertEqual(bar(None),"미확인")

if __name__=="__main__":
    unittest.main()
