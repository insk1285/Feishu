import unittest
from annual_gap_membership_audit import audit
from test_october_revenue_completeness_audit import qq_row

def fixture():
    a="209126001032";b="209126001037"
    gap=[["Invoice Number","Issue Month","Gross KRW (VAT incl)","","","","","Review Classification","Owner Verified"],
         [a,"2026-10","1100","","","","","CSS_EXTRACT_PRESENT_CANONICAL_MISSING","NOT_VERIFIED"],
         [b,"2026-10","2200","","","","","QQ_ONLY_CSS_EXTRACT_MISSING","NOT_VERIFIED"]]
    e=[["invoice_number","amount_krw","project_id","h_project_number","po_reference","attachment_filename","subject","received_at","imap_uid","ingest_key","validation_status"],qq_row(a,1100)]
    c=[["invoice_month","issued_at","invoice_number","amount_krw"]]
    q=[["invoice_number","issued_month","amount_krw","amea_project_id","h_project_id","po_reference","imap_folder","imap_uid","filename","evidence"],
       [a,"2026-10","1100",e[1][2],e[1][3],e[1][4],"INBOX",e[1][8],"","FILENAME_PARSED"],
       [b,"2026-10","2200","","","","INBOX","41037","","FILENAME_PARSED"]]
    r=[["Invoice No","Year-Month","Issued At","Revenue KRW (Tax Invoice)"]]
    m=[["Month","Actual Invoice KRW","","","","Invoice Count"],["2026-10",1100,"","","",1]]
    n=[["Month","Issued Invoice Gross KRW (VAT incl)","Issued Net Revenue KRW (VAT excl)","","Issued Invoice Count"],["2026-10",1100,1000,"",1]]
    return [gap,e,c,q,r,m,n]

class GapTests(unittest.TestCase):
    def test_split_prevents_monthly_double_count(self):
        result=audit(*fixture())
        self.assertEqual(result["classification"],{"already_in_covered_monthly":1,"backfill_only_original_recovery":1})
    def test_reusable_monthly_membership_proves_exact_id_after_parity(self):
        from annual_gap_membership_audit import index,covered_monthly_membership
        args=fixture()
        E=index(args[1],0,1,{0:"invoice_number",1:"amount_krw"})
        self.assertEqual(covered_monthly_membership(E,args[5],args[6]),
                         {"209126001032":("2026-10",1100)})
        args[6][1][2]=1001
        with self.assertRaisesRegex(ValueError,"MONTHLY_PARITY"):
            covered_monthly_membership(E,args[5],args[6])

    def test_monthly_mismatch_and_amount_conflict_block(self):
        args=fixture();args[5][1][1]=1101
        with self.assertRaisesRegex(ValueError,"MONTHLY_PARITY"):audit(*args)
        args=fixture();args[3][1][2]="2200"
        with self.assertRaisesRegex(ValueError,"AMOUNT_CONFLICT"):audit(*args)
    def test_stale_gap_canonical_and_duplicate(self):
        args=fixture();args[2].append(["2026-10","","209126001032","1,100 KRW"])
        self.assertEqual(audit(*args)["classification"]["already_in_canonical_or_revenue_base"],1)
        args[0].append(args[0][1])
        with self.assertRaisesRegex(ValueError,"DUPLICATE_ID"):audit(*args)

    def test_canonical_krw_suffix_strict(self):
        from annual_gap_membership_audit import gross_krw
        self.assertEqual(gross_krw("4,438,500 KRW"),4438500)
        for value in ("1,100 USD","1,00 KRW","1.1 KRW","NaN"):
            with self.assertRaises(ValueError):gross_krw(value)

    def test_formatted_zero_monthly_values(self):
        args=fixture()
        args[5].append(["2026-12","₩0","","","","0"])
        args[6].append(["2026-12","0","0.00","","0"])
        self.assertEqual(audit(*args)["gap_count"],2)
        from annual_gap_membership_audit import nonnegative
        for value in ("₩0","0.00","0 KRW","0"):
            self.assertEqual(nonnegative(value),0)
        for value in ("","-1","0 USD","0.1"):
            with self.assertRaises(ValueError):nonnegative(value)
