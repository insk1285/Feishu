import datetime as dt
import unittest
import json
from css_parallel_audit import audit_lead,audit_revenue,KST,LEAD_AUDIT_RANGES,MONTHLY_HEADER,MEMBERS_HEADER,REVENUE_AUDIT_RANGES

NOW=dt.datetime(2026,10,29,23,30,tzinfo=KST)


class ParallelAuditTests(unittest.TestCase):
    def lead_data(self):
        report=[["Entity","","","","","","","",""],
                ["Leads","2026-10-29 12:00:03 KST","2026-10-29 12:05:00 KST","493","493","0","0","aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","STAGED_NOT_PROMOTED"],
                ["Opportunities","2026-10-29 12:00:08 KST","2026-10-29 12:05:00 KST","700","700","0","0","bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","STAGED_NOT_PROMOTED"],
                ["Quotation","2026-10-29 12:00:14 KST","2026-10-29 12:05:00 KST","3794","818","0","0","cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc","STAGED_NOT_PROMOTED"]]
        head=[""]*23;head[22]="SFDC Lead ID"
        raw=[head]
        ph=[""]*20;ph[0]="Lead ID";ph[14]="My Mail Status"
        personal=[ph]
        pool=[["","","","Source","Record ID","","","","","","","Verification"]]
        for i in range(493):
            raw.append([""]*22+["L"+str(i)])
            row=[""]*20;row[0]="L"+str(i);row[14]=(
                "SENT_AFTER_LEAD_CONFIRMED" if i<235 else
                "SENT_BEFORE_LEAD_ONLY" if i<244 else
                "NO_PERSONAL_OUTBOUND_EVIDENCE")
            row[18]="2026-10-29T18:45:01+09:00";row[7]="New"
            personal.append(row)
            if i>=235:
                p=[""]*14;p[3]="LEAD";p[4]=row[0];p[11]=row[14]
                pool.append(p)
        return report,raw,personal,pool,[["Metric","Value"],["Lead records","478"]]

    def test_lead_parity_and_legacy_warning(self):
        r=audit_lead(*self.lead_data(),NOW)
        self.assertEqual(r["no_personal_outbound"],249)
        self.assertEqual(r["nba_leads"],258)
        self.assertEqual(r["result"],"PASS_WITH_REVIEW")

    def test_live_four_column_analytics_uses_latest_not_legacy_pilot(self):
        d=list(self.lead_data())
        d[4]=[
            ["SFDC 3-REPORT ANALYTICS","Live formulas from imported pilot"],
            ["Metric","Pilot (legacy)","Latest QQ staged","Difference (latest - pilot)"],
            ["Lead records","478","493","15"],
            ["Opportunity records","693","700","7"],
            ["Unique quotation IDs","805","818","13"],
            ["Quotation process rows","3741","3794","53"],
        ]
        self.assertEqual(audit_lead(*d,NOW)["result"],"PASS")
        # A frozen historical 478 is not a reason to label latest as stale.

    def test_live_analytics_mismatch_blocks_instead_of_falsely_passing(self):
        d=list(self.lead_data())
        d[4]=[
            ["SFDC 3-REPORT ANALYTICS","Live formulas from imported pilot"],
            ["Metric","Pilot (legacy)","Latest QQ staged","Difference (latest - pilot)"],
            ["Lead records","478","478","0"],
            ["Opportunity records","693","700","7"],
            ["Unique quotation IDs","805","818","13"],
            ["Quotation process rows","3741","3794","53"],
        ]
        with self.assertRaisesRegex(ValueError,"latest differs"):
            audit_lead(*d,NOW)

    def test_preserved_no_new_report_accepted_with_fresh_source(self):
        d=list(self.lead_data())
        for r in d[0][1:]:
            r[8]="PRESERVED_NO_NEW_REPORT"
        self.assertEqual(audit_lead(*d,NOW)["result"],"PASS_WITH_REVIEW")

    def test_preserved_without_hash_is_not_verified(self):
        d=list(self.lead_data())
        d[0][1][8]="PRESERVED_NO_NEW_REPORT"
        d[0][1][7]=""
        with self.assertRaisesRegex(ValueError,"staging evidence invalid"):
            audit_lead(*d,NOW)

    def test_lead_fails_if_sent_requeued(self):
        d=list(self.lead_data())
        row=[""]*14;row[3]="LEAD";row[4]="L0";row[11]="SENT_AFTER_LEAD_CONFIRMED"
        d[3].append(row)
        with self.assertRaisesRegex(ValueError,"mismatch|contacted"):
            audit_lead(*d,NOW)

    def test_full_lead_cohort_exceeds_both_legacy_limits(self):
        report, raw, personal, pool, analytics = self.lead_data()
        for i in range(493, 1093):
            raw.append([""]*22+["L"+str(i)])
            row = personal[-1].copy()
            row[0] = "L"+str(i)
            personal.append(row)
        report[1][3] = report[1][4] = "1093"
        self.assertEqual(audit_lead(report, raw, personal, pool, analytics, NOW)["leads"], 1093)
        self.assertIn("'SFDC Email Leads Raw'!A1:W", LEAD_AUDIT_RANGES)
        self.assertIn("'Lead My Sent Audit'!A1:T", LEAD_AUDIT_RANGES)
        self.assertIn("'NBA Action Pool'!A1:N", LEAD_AUDIT_RANGES)
        self.assertTrue(all(not r[-1].isdigit() for r in LEAD_AUDIT_RANGES))

    def test_duplicate_raw_report_id_fails(self):
        d = self.lead_data()
        d[1].append(d[1][-1].copy())
        with self.assertRaisesRegex(ValueError, "IDs differ"):
            audit_lead(*d, NOW)

    def test_equal_counts_different_ids_fail(self):
        d = self.lead_data()
        d[1][-1][-1] = "different-synthetic-id"
        with self.assertRaisesRegex(ValueError, "IDs differ"):
            audit_lead(*d, NOW)

    def test_duplicate_report_header_fails(self):
        d = self.lead_data()
        d[1][0][0] = "SFDC Lead ID"
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            audit_lead(*d, NOW)

    def revenue_data(self):
        h=MONTHLY_HEADER.copy()
        r=[""]*17;r[0]="2026-10";r[1]="₩82,137,000";r[2]="₩67,743,500"
        r[3]="₩21,152,370";r[6]="2";r[7]="0";r[9]="1";r[11]="2026-10-29 18:53:45 KST"
        r[12]="149880500";r[15]="99.920"
        head=[""]*20
        for i,v in {4:"Statement Event KST",5:"Statement Amount KRW",7:"Invoice Number",
                    11:"Revenue Treatment",14:"Statement ID",16:"Tax Invoice Issuance Watch (KST)"}.items():
            head[i]=v
        s1=[""]*20;s1[4]="2026-10-23 10:00:00 KST";s1[5]="67000000";s1[11]="PENDING_VERIFIED_NOT_ACTUAL"
        s1[14]="J001-X000SC000-Z01";s1[16]="AUTO_ISSUE_OVERDUE_REVIEW"
        s2=[""]*20;s2[4]="2026-10-27 10:00:00 KST";s2[5]="743500";s2[11]="PENDING_VERIFIED_NOT_ACTUAL"
        s2[14]="J002-X000SC000-Z01";s2[16]="AUTO_ISSUE_SCHEDULED"
        fx=[["Setting","Value"],["Reporting FX KRW per USD","1500"]]
        membership=[MEMBERS_HEADER.copy(),[r[0],r[11],json.dumps({s1[14]:67000000,s2[14]:743500})]]
        return [h,r],[head,s1,s2],fx,membership

    def test_revenue_parity_and_overdue_flag(self):
        r=audit_revenue(*self.revenue_data(),NOW)
        self.assertEqual(r["verified_billing_krw"],149880500)
        self.assertEqual(r["overdue_review"],1)

    def test_revenue_duplicate_installment_fails(self):
        d=self.revenue_data()
        d[1][2][14]=d[1][1][14]
        with self.assertRaisesRegex(ValueError,"duplicate"):
            audit_revenue(*d,NOW)

    def test_month_rollover(self):
        d=self.revenue_data()
        r=d[0][1].copy()
        r[0]="2026-11";r[11]="2026-11-01 00:01:00 KST"
        for i in (1,2,3,6,7,9,12,15):r[i]="0"
        d[0].append(r)
        d[3].append([r[0],r[11],"{}"])
        result=audit_revenue(*d,dt.datetime(2026,11,1,0,30,tzinfo=KST))
        self.assertEqual(result["pending_installments"],0)
        self.assertEqual(result["all_months_verified_pending_installments"],2)

    def test_unknown_count_separate(self):
        d=self.revenue_data()
        entries=json.loads(d[3][1][2]);entries["J003-X000SC000-Z01"]=None
        d[3][1][2]=json.dumps(entries)
        d[0][1][6]="3";d[0][1][7]="1"
        r=audit_revenue(*d,NOW)
        self.assertEqual(r["pending_installments"],2)
        self.assertEqual(r["all_months_unknown_pending_installments"],1)

    def test_same_amount_wrong_identity_fails(self):
        d=self.revenue_data()
        d[1][1][14]="J099-X000SC000-Z01"
        with self.assertRaisesRegex(ValueError,"membership/month/amount"):
            audit_revenue(*d,NOW)

    def test_wrong_month_fails(self):
        d=self.revenue_data()
        d[1][1][4]="2026-09-30 10:00:00 KST"
        with self.assertRaisesRegex(ValueError,"membership/month/amount"):
            audit_revenue(*d,NOW)

    def test_snapshot_mismatch_fails(self):
        d=self.revenue_data()
        d[3][1][1]="2026-10-29 18:00:00 KST"
        with self.assertRaisesRegex(ValueError,"snapshot mismatch"):
            audit_revenue(*d,NOW)

    def test_unknown_invoice_fails(self):
        d=self.revenue_data()
        entries=json.loads(d[3][1][2]);entries["J003-X000SC000-Z01"]=None
        d[3][1][2]=json.dumps(entries);d[0][1][6]="3";d[0][1][7]="1"
        row=[""]*20;row[14]="J003-X000SC000-Z01";row[7]="synthetic-issued"
        d[1].append(row)
        with self.assertRaisesRegex(ValueError,"already has Invoice"):
            audit_revenue(*d,NOW)

    def test_no_fixed_row_caps(self):
        self.assertIn("'CSS Batch Statement Ledger'!A1:T",REVENUE_AUDIT_RANGES)
        self.assertIn("'BI Revenue Pending Membership'!A1:C",REVENUE_AUDIT_RANGES)

if __name__=="__main__":
    unittest.main()
