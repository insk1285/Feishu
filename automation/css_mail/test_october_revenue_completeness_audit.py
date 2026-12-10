#!/usr/bin/env python3
"""Read-only October revenue scope: no manual eTax or unowned gap autopublish."""
import unittest
import io
from contextlib import redirect_stdout

from october_revenue_completeness_audit import (
    audit,qq_original_october,net_won,etax_evidence,gl_month,
    print_summary,safe_error_code,
)


def qq_row(invoice,gross,month="2026-10-30",project="X209SC26095539-Z01",ameax="AMEA2026091512"):
    h="H"+project[1:project.index("-")]
    r=[""]*12
    r[0]=invoice
    r[1]=str(gross)
    r[2]=ameax
    r[3]=h
    r[5]=f"TAX INVOICE-{invoice}-{h}-SQ-{ameax}-KRW{gross}.00.pdf"
    r[6]=f"❗️Notice: Invoice Issued & Statement Confirmed – J001-{project} -{invoice}"
    r[7]=month+"T16:00:21+08:00"
    r[8]="41036"
    r[9]="INBOX|1776302013|41036"
    r[10]="FILENAME_PARSED"
    return r


def etax_row(erp,cms,gross,gl,project="X209SC26095539",source="开票导入",sales="Kim Taehoon"):
    r=[""]*26
    r[2]=source;r[4]=erp;r[5]=cms;r[6]="KRW";r[9]=project
    r[15]=str(gross);r[16]=str(gl);r[25]=sales
    return r


def examples():
    qq=[["invoice_number"]]+[
        qq_row("209126001032",4526500),
        qq_row("209126001037",2453000,project="X209SC26095540-Z01",ameax="AMEA2026091513"),
    ]
    header=[""]*26
    for i,name in {2:"Source",4:"ERP Invoice Number",5:"CMS Invoice Num",6:"Currency",
                   9:"Project Number",15:"Amount",16:"GL Date",25:"Sales"}.items():
        header[i]=name
    etax=[header]+[
        etax_row("209102365","209126001037",2453000,46325,project="X209SC26095540"),
        etax_row("20910000197","",4526500,46183,source="Manual Invoice"),
        etax_row("20910000203","",28567000,46314,project="X209SC26104320",source="Manual Invoice"),
        etax_row("20910000208","",1287000,46317,project="X209SC26107211",source="Manual Invoice"),
        etax_row("20910000209","",9317000,46317,project="X209SC26107211",source="Manual Invoice"),
        etax_row("20910000204","",4366450,46316,project="X209SC26099999",source="Manual Invoice",sales="Other"),
    ]
    gap=[["Invoice Number","Issue Month","Gross KRW (VAT incl)"]]+[
        ["209126000887","2026-10","12012000"],
        ["209126001037","2026-10","2453000"],
        ["209126000984","2026-10","4438500"],
    ]
    return qq,etax,gap


class RevenueAuditTests(unittest.TestCase):
    def test_manual_candidate_three_and_cross_source_overlap(self):
        source=examples()
        found=audit(*source)
        self.assertEqual(found["status"],"REVIEW_REQUIRED")
        self.assertEqual((found["qq_count"],found["qq_gross"]),
                         (2,6979500))
        self.assertEqual(found["etax_qq_exact_match"],1)
        self.assertEqual(found["etax_qq_unmatched"],["209126001032"])
        self.assertEqual(found["manual_candidate_count"],3)
        self.assertEqual(found["manual_candidate_gross"],39171000)
        self.assertEqual(found["manual_candidate_net"],35610000)
        self.assertEqual(found["manual_erp_ids"],
                         ["20910000203","20910000208","20910000209"])
        self.assertEqual(found["gap_candidate_count"],2)
        self.assertEqual(found["gap_candidate_gross"],16450500)
        self.assertEqual(len(found["possible_double"]),1)
        self.assertEqual(found["possible_double"][0]["erp"],"20910000197")
        self.assertEqual(found["possible_double"][0]["qq_invoice"],"209126001032")
        self.assertEqual(found["hypothetical_if_manual_verified_net"],
                         found["qq_net"]+35610000)

    def test_qq_amount_is_checked_against_original_attachment(self):
        qq,etax,gap=examples()
        qq[1][1]="4526501"
        with self.assertRaisesRegex(ValueError,"QQ_GROSS_OR_UID_CONFLICT"):
            audit(qq,etax,gap)

    def test_reply_and_bad_invoice_do_not_inflate(self):
        qq,etax,gap=examples()
        reply=list(qq[1])
        reply[6]="Re: "+reply[6]
        qq.append(reply)
        self.assertEqual(audit(qq,etax,gap)["qq_count"],2)

    def test_different_erp_sales_label_not_pushed_into_personal(self):
        qq,etax,gap=examples()
        etax.append(etax_row("20910000999","",20000000,46315,
                             source="Manual Invoice",sales="Other"))
        self.assertEqual(audit(qq,etax,gap)["manual_candidate_gross"],39171000)

    def test_live_mixed_gl_date_formats(self):
        self.assertEqual(gl_month("13/11/2025"),"2025-11")
        self.assertEqual(gl_month("01/10/2026"),"2026-10")
        self.assertEqual(gl_month("2026-10-01"),"2026-10")
        self.assertEqual(gl_month(46314),"2026-10")
        for value in ("", "31/02/2026","11/13/2025","46314.5","NaN","2026-13-01"):
            with self.subTest(value=value),self.assertRaisesRegex(ValueError,"INVALID_GL_DATE"):
                gl_month(value)

    def test_mixed_gl_formats_preserve_october_totals(self):
        qq,etax,gap=examples()
        baseline=audit(qq,etax,gap)
        etax[2][16]="10/06/2026"
        etax[3][16]="19/10/2026"
        result=audit(qq,etax,gap)
        self.assertEqual(result,baseline)

    def test_schema_drift_and_currency_fail_closed(self):
        qq,etax,gap=examples()
        etax[0][16]="Other Date"
        with self.assertRaisesRegex(ValueError,"ETAX_SOURCE_SCHEMA"):
            audit(qq,etax,gap)
        qq,etax,gap=examples()
        etax[1][6]="USD"
        with self.assertRaisesRegex(ValueError,"ETAX_CURRENCY_NOT_KRW"):
            audit(qq,etax,gap)
        qq,etax,gap=examples()
        gap[0][2]="Net KRW"
        with self.assertRaisesRegex(ValueError,"GAP_SOURCE_SCHEMA"):
            audit(qq,etax,gap)

    def test_vat_rounding_per_invoice_not_aggregate_shortcut(self):
        self.assertEqual(net_won(11),10)
        self.assertEqual(net_won(222750),202500)
        self.assertEqual(net_won(8712000),7920000)
        self.assertEqual(net_won(28567000),25970000)
        self.assertEqual(net_won(1287000)+net_won(9317000),9640000)


class PublicLogBoundaryTests(unittest.TestCase):
    def test_summary_excludes_record_identifiers(self):
        report=audit(*examples())
        report["etax_qq_unmatched"]=["PRIVATE_INVOICE_SENTINEL"]
        report["manual_erp_ids"]=["PRIVATE_ERP_SENTINEL"]
        report["possible_double"]=[{"project":"PRIVATE_PROJECT_SENTINEL"}]
        report["gap_invoice_ids"]=["PRIVATE_GAP_SENTINEL"]
        buf=io.StringIO()
        with redirect_stdout(buf):
            print_summary(report)
        output=buf.getvalue()
        self.assertNotIn("PRIVATE_",output)
        self.assertIn("unmatched_count=1",output)
        self.assertIn("OCT_REVENUE_POSSIBLE_DOUBLE_COUNT review=1",output)
        self.assertIn("OCT_REVENUE_MUTATIONS=0",output)

    def test_errors_never_echo_untrusted_payload(self):
        self.assertEqual(safe_error_code(ValueError("QQ_FILENAME_INVALID_PRIVATE_SENTINEL")),
                         "QQ_FILENAME_INVALID")
        self.assertEqual(safe_error_code(ValueError("INVALID_GL_DATE")),"INVALID_GL_DATE")
        self.assertEqual(safe_error_code(ValueError("PRIVATE_SENTINEL")),"UNCLASSIFIED")
        self.assertEqual(safe_error_code(RuntimeError("PRIVATE_SENTINEL")),"UNCLASSIFIED")


if __name__=="__main__":
    unittest.main()
