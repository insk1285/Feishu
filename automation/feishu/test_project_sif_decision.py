"""Synthetic decision/receipt transitions. No business data."""
import copy
import unittest
import project_sif_decision as m

ROW={"PM Source Coverage":"CURRENT_INPUT","Workflow Lane":"PRODUCTION_ACTIVE",
     "SIF State":"NOT_VERIFIED","Prepayment":"NOT_VERIFIED","Current Stage":"Waiting PO/Payment"}
EVIDENCE={"Payment Invoice No":"1234567890","Bank Receipt Reference":"bank-proof",
          "Verified Invoice KRW":1100000,"Verified Received KRW":1100000,
          "Receipt Verified At":"2026-12-08","Receipt Verified By":"reviewer",
          "Receipt Source":"BANK_RECEIPT","Receipt Verification Status":"VERIFIED"}
BILLING={"Payment Invoice No":"1234567890","Invoice Gross KRW":1100000,
         "Outstanding Balance KRW":0}

def run(choice=None,row=None,evidence=None,billing=None):
    return m.derive(ROW if row is None else row,
                    {m.DECISION:choice},evidence or {},billing or {})

class SifDecisionTests(unittest.TestCase):
    def test_manual_prepayment_is_not_paid_and_excludes_only_sif_review(self):
        self.assertEqual(run(),{m.ROUTE:"SIF_REVIEW",m.STATUS:"PROJECT_TYPE_UNDECIDED"})
        self.assertEqual(run("Prepayment"),{m.ROUTE:"PREPAYMENT_PATH",m.STATUS:"PREPAYMENT_PAYMENT_UNVERIFIED"})
        self.assertEqual(run("일반 SIF")[m.STATUS],"SIF_REQUIRED")
        self.assertEqual(run("확인 보류")[m.STATUS],"DECISION_DEFERRED")
        self.assertEqual(run({"name":"Prepayment"})[m.ROUTE],"PREPAYMENT_PATH")
        self.assertEqual(run("unknown option")[m.STATUS],"DECISION_VALUE_REVIEW")
        self.assertEqual(run("Prepayment",row=dict(ROW,**{"Workflow Lane":"PAYMENT_FOLLOWUP"}))[m.ROUTE],"OUT_OF_SCOPE")

    def test_fully_paid_active_project_gets_exception_even_before_production(self):
        for state in ("Waiting PO/Payment","Sample QC","Sequencing"):
            row=dict(ROW,**{"Current Stage":state})
            before=copy.deepcopy(row)
            self.assertEqual(run(row=row,evidence=EVIDENCE,billing=BILLING),
                             {m.ROUTE:"PREPAYMENT_PATH",m.STATUS:"PAID_SIF_EXCEPTION"})
            self.assertEqual(run("Prepayment",row,EVIDENCE,BILLING)[m.STATUS],"PREPAYMENT_PAID_VERIFIED")
            self.assertEqual(row,before)

    def test_invoice_only_zero_balance_partial_or_stale_proof_never_paid(self):
        for proof,billing in [
            ({},BILLING),
            (dict(EVIDENCE,**{"Verified Received KRW":100}),BILLING),
            (dict(EVIDENCE,**{"Receipt Verification Status":"SOURCE_RECHECK_REQUIRED"}),BILLING),
            (EVIDENCE,dict(BILLING,**{"Payment Invoice No":"1234567891"})),
            (EVIDENCE,dict(BILLING,**{"Invoice Gross KRW":1200000})),
            (EVIDENCE,dict(BILLING,**{"Outstanding Balance KRW":None})),
            (EVIDENCE,dict(BILLING,**{"Outstanding Balance KRW":100})),
        ]:
            self.assertEqual(run(evidence=proof,billing=billing)[m.ROUTE],"SIF_REVIEW")
            self.assertNotIn(run("Prepayment",evidence=proof,billing=billing)[m.STATUS],
                             {"PREPAYMENT_PAID_VERIFIED","PAID_SIF_EXCEPTION"})

    def test_approval_reopens_followup_regardless_of_prepayment_or_receipt(self):
        for choice in (None,"Prepayment","일반 SIF","확인 보류"):
            for source in (False,True):
                for proof,billing in (({},{}),(EVIDENCE,BILLING)):
                    with self.subTest(choice=choice,source=source,paid=bool(proof)):
                        row=dict(ROW,**{"SIF State":"APPROVED",
                            "Prepayment":"YES" if source else "NOT_VERIFIED",
                            "Prepayment Evidence":"FEISHU_EXACT_QUOTE" if source else "NOT_VERIFIED"})
                        before=copy.deepcopy(row)
                        self.assertEqual(run(choice,row,proof,billing),
                            {m.ROUTE:"SIF_APPROVED_FOLLOWUP",m.STATUS:"SIF_APPROVED_PRODUCTION_FOLLOWUP"})
                        self.assertEqual(row,before)
        self.assertEqual(run("Prepayment",dict(ROW,**{"SIF State":"SUBMITTED"}))[m.ROUTE],"SIF_CONFIRMED")
        self.assertEqual(run("Prepayment",dict(ROW,**{"SIF State":"APPROVED","Workflow Lane":"PAID_ARCHIVED"}))[m.ROUTE],"OUT_OF_SCOPE")
        self.assertEqual(run("Prepayment",dict(ROW,**{"SIF State":"APPROVED","PM Source Coverage":"CARRYOVER_REVIEW"}))[m.ROUTE],"OUT_OF_SCOPE")

    def test_source_prepayment_and_real_sif_evidence_keep_distinct(self):
        source=dict(ROW,**{"Prepayment":"YES","Prepayment Evidence":"FEISHU_EXACT_QUOTE"})
        self.assertEqual(run(row=source)[m.ROUTE],"PREPAYMENT_PATH")
        self.assertEqual(run("일반 SIF",source)[m.STATUS],"TYPE_EVIDENCE_CONFLICT")
        self.assertEqual(run("Prepayment",dict(source,**{"SIF State":"SUBMITTED"}))[m.ROUTE],"SIF_CONFIRMED")
        self.assertEqual(run("Prepayment",dict(source,**{"PM Source Coverage":"CARRYOVER_REVIEW"}))[m.STATUS],"SOURCE_REVIEW")

if __name__=="__main__":unittest.main()
