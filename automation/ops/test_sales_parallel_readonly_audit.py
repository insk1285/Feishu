"""No-credentials regression of preserved SFDC report evidence gate."""
import datetime as dt
import unittest
from unittest.mock import Mock, patch
from sales_parallel_readonly_audit import verified_report_stage, run_lead, Reader, KST

NOW=dt.datetime(2026,10,30,18,30,tzinfo=KST)

class ReportStageTests(unittest.TestCase):
    def record(self, state="PRESERVED_NO_NEW_REPORT"):
        return {"State":state,
                "Content SHA256":"a"*64,
                "Source Received KST":"2026-10-30 12:00:05 KST",
                "Ingest Checked KST":"2026-10-30 15:25:40 KST",
                "Rows":"493","Unique IDs":"493","Missing IDs":"0"}

    def test_preserved_and_new_staging_are_accepted(self):
        self.assertTrue(verified_report_stage(self.record(),NOW))
        self.assertTrue(verified_report_stage(self.record("STAGED_NOT_PROMOTED"),NOW))

    def test_missing_digest_or_unsupported_state_fails_closed(self):
        row=self.record();row["Content SHA256"]=""
        self.assertFalse(verified_report_stage(row,NOW))
        self.assertFalse(verified_report_stage(self.record("NO_VALID_REPORT_PRESERVED"),NOW))

    def test_stale_original_report_cannot_pass_fresh_ingest_timestamp(self):
        row=self.record();row["Source Received KST"]="2026-10-25 12:00:05 KST"
        self.assertFalse(verified_report_stage(row,NOW))

    def test_ids_and_missing_record_guard(self):
        row=self.record();row["Missing IDs"]="1"
        self.assertFalse(verified_report_stage(row,NOW))
        row=self.record();row["Unique IDs"]="494"
        self.assertFalse(verified_report_stage(row,NOW))

class FullLeadPolicyTests(unittest.TestCase):
    class Reader:
        def __init__(self):
            stamp = "2026-10-30 12:00:05 KST"
            checked = "2026-10-30 15:25:40 KST"
            self.data = {
                "SFDC Email Ingest Audit": [
                    ["Entity","Rows","Unique IDs","Missing IDs","State","Content SHA256","Source Received KST","Ingest Checked KST"],
                    *[[x,"1093","1093","0","STAGED_NOT_PROMOTED","a"*64,stamp,checked]
                      for x in ("Leads","Opportunities","Quotation")]],
                "SFDC Email Leads Raw": [["SFDC Lead ID"]],
                "Lead My Sent Audit": [["Lead ID","My Mail Status","Description Class","Latest QQ Outbound Checked",
                                        "Created Date","Lead Status","Opportunity ID","Email"]],
                "NBA Action Pool": [["Source","Record ID","Verification","Snapshot Date"]],
                "Lead Decision Ledger": [["Lead ID","Decision"],["L2","EXCLUDED"]],
                "NBA Decision Checkboxes": [["Source","Record ID","Done"],["LEAD","L3","TRUE"]],
            }
            self.calls = []
            for i in range(1093):
                rid = "L"+str(i)
                status = "NO_PERSONAL_OUTBOUND_EVIDENCE" if i < 5 else "SENT_AFTER_LEAD_CONFIRMED"
                created = "2025-10-29" if i == 0 else "2025-10-30" if i == 1 else "2026-10-30"
                self.data["SFDC Email Leads Raw"].append([rid])
                self.data["Lead My Sent Audit"].append([rid,status,"PRESENT",NOW.isoformat(),created,"New","","test@example.invalid"])
                if i in (1,4):
                    self.data["NBA Action Pool"].append(["LEAD",rid,status,"2026-10-30"])
        def rows(self, tab, area):
            self.calls.append((tab,area))
            return self.data[tab]
        def batch_rows(self, ranges):
            return {tab: self.rows(tab,area) for tab,area in ranges}


    def test_full_cohort_age_boundary_and_persistent_decisions(self):
        r = self.Reader()
        self.assertTrue(run_lead(r,NOW))
        self.assertIn(("SFDC Email Leads Raw","A1:W"),r.calls)
        self.assertIn(("Lead My Sent Audit","A1:T"),r.calls)
        self.assertIn(("NBA Action Pool","A1:N"),r.calls)

    def test_old_or_blocked_candidate_reentry_fails(self):
        for rid in ("L0","L2","L3"):
            r = self.Reader()
            r.data["NBA Action Pool"].append(["LEAD",rid,"NO_PERSONAL_OUTBOUND_EVIDENCE","2026-10-30"])
            with self.assertRaisesRegex(ValueError,"NBA_PERSONAL_LEAD_QUEUE_PARITY"):
                run_lead(r,NOW)

    def test_missing_eligible_candidate_fails(self):
        r = self.Reader()
        r.data["NBA Action Pool"].pop()
        with self.assertRaisesRegex(ValueError,"NBA_PERSONAL_LEAD_QUEUE_PARITY"):
            run_lead(r,NOW)

    def test_duplicate_or_mismatched_full_source_fails(self):
        for tab in ("SFDC Email Leads Raw","Lead My Sent Audit"):
            r = self.Reader()
            r.data[tab][-1][0] = "L0"
            with self.assertRaisesRegex(ValueError,"LEAD_ID_PARITY"):
                run_lead(r,NOW)

    def test_unknown_candidate_age_fails(self):
        r = self.Reader()
        r.data["Lead My Sent Audit"][5][4] = ""
        with self.assertRaisesRegex(ValueError,"LEAD_CREATED_DATE_UNVERIFIED"):
            run_lead(r,NOW)

class BatchReadTests(unittest.TestCase):
    def reader(self):
        r = Reader.__new__(Reader)
        r.session = Mock()
        return r

    def reply(self, code, payload=None, headers=None):
        r = Mock(status_code=code, headers=headers or {})
        r.json.return_value = payload or {}
        return r

    @patch("sales_parallel_readonly_audit.time.sleep")
    def test_429_then_batch_success(self, sleep):
        r = self.reader()
        r.session.get.side_effect = [
            self.reply(429, headers={"Retry-After":"8"}),
            self.reply(200, {"valueRanges":[{"range":"'Lead My Sent Audit'!A1:T2000","values":[["Lead ID"]]}]})]
        self.assertEqual(r.batch_rows([("Lead My Sent Audit","A1:T")]), {"Lead My Sent Audit":[["Lead ID"]]})
        self.assertEqual(r.session.get.call_count,2)
        sleep.assert_called_once_with(8)

    @patch("sales_parallel_readonly_audit.time.sleep")
    def test_quota_exhaustion_fails_closed(self, sleep):
        r = self.reader()
        r.session.get.return_value = self.reply(429)
        with self.assertRaisesRegex(RuntimeError,"^SHEETS_HTTP_429$"):
            r.batch_rows([("Lead My Sent Audit","A1:T")])
        self.assertEqual(r.session.get.call_count,4)
        self.assertEqual(sleep.call_count,3)

    @patch("sales_parallel_readonly_audit.time.sleep")
    def test_no_retry_for_forbidden_or_long_cooldown(self,sleep):
        for reply, error in [(self.reply(403),"SHEETS_HTTP_403"),
                             (self.reply(429,headers={"Retry-After":"120"}),"SHEETS_RETRY_AFTER_EXCEEDS_BUDGET")]:
            r = self.reader()
            r.session.get.return_value = reply
            with self.assertRaisesRegex(RuntimeError,error):
                r.batch_rows([("Lead My Sent Audit","A1:T")])
            self.assertEqual(r.session.get.call_count,1)
        sleep.assert_not_called()

    def test_wrong_or_partial_batch_fails_closed(self):
        for parts, error in [([], "SHEETS_BATCH_INCOMPLETE"),
                             ([{"range":"Other!A1:T","values":[]}],"SHEETS_BATCH_RANGE_MISMATCH")]:
            r = self.reader()
            r.session.get.return_value = self.reply(200,{"valueRanges":parts})
            with self.assertRaisesRegex(ValueError,error):
                r.batch_rows([("Lead My Sent Audit","A1:T")])

if __name__=="__main__":
    unittest.main()
