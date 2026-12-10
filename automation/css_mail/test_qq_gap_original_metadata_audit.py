import unittest
from qq_gap_original_metadata_audit import select_targets,bound_header
from test_annual_gap_membership_audit import fixture

class OriginalGapTests(unittest.TestCase):
    def test_only_backfill_absent_from_all_sinks(self):
        args=fixture()
        self.assertEqual(len(select_targets(*args[:5])),1)
        args[4].append(["209126001037","2026-10","","2,200 KRW"])
        self.assertEqual(select_targets(*args[:5]),{})
    def test_header_requires_exact_uid_and_length(self):
        literal=b"From: css@novogene-amea.com\r\nSubject: Notice: Invoice Issued & Statement Confirmed\r\n\r\n"
        frame=b"1 (UID 41037 BODY[HEADER.FIELDS (FROM SUBJECT IN-REPLY-TO)] {"+str(len(literal)).encode()+b"}"
        rows=[(frame,literal),b")"]
        self.assertIsNotNone(bound_header("OK",rows,"41037"))
        self.assertIsNone(bound_header("OK",rows,"41038"))
        self.assertIsNone(bound_header("OK",[(frame,literal+b"x"),b")"],"41037"))

    def test_stale_inventory_diagnostic_but_invalid_scan_blocks(self):
        import datetime as dt
        from qq_gap_original_metadata_audit import diagnostic_freshness
        now=dt.datetime(2026,11,30,tzinfo=dt.timezone.utc)
        row={"year":"2026","last_run_utc":"2026-11-22T08:35:12+00:00","status":"SCAN_COMPLETE"}
        self.assertEqual(diagnostic_freshness([row],now)["status"],"STALE_INVENTORY_DIAGNOSTIC_ONLY")
        self.assertEqual(diagnostic_freshness([{**row,"last_run_utc":"2026-11-29T12:00:00+00:00"}],now)["status"],"SOURCE_FRESH")
        for change in ({"status":"FAILED"},{"last_run_utc":"2026-12-01T00:00:00+00:00"},{"last_run_utc":"bad"}):
            with self.assertRaises(ValueError):diagnostic_freshness([{**row,**change}],now)

    def test_original_failure_codes_allowlisted_and_redacted(self):
        from qq_gap_original_metadata_audit import original_failure_code, ORIGINAL_FAILURE_CODES
        for raw,code in ORIGINAL_FAILURE_CODES.items():
            with self.subTest(code=code):
                self.assertEqual(original_failure_code(ValueError(raw)),code)
        prefix="ORIGINAL_TAX_INVOICE_EMAIL_IDENTITY_UNVERIFIED"
        def identity(css="true",notice="true",reply="false",header="false"):
            return ValueError(prefix+f":sender_css={css}:sender_novogene_domain=true"
                              f":official_notice={notice}:invoice_terms=true"
                              f":subject_reply={reply}:reply_header={header}")
        for err,code in ((identity(css="false"),"ORIGINAL_SENDER_HOLD"),
                         (identity(notice="false"),"ORIGINAL_NOTICE_HOLD"),
                         (identity(reply="true"),"ORIGINAL_REPLY_HOLD"),
                         (identity(header="true"),"ORIGINAL_REPLY_HOLD"),
                         (ValueError(prefix+":private text"),"ORIGINAL_OTHER_VALIDATION_HOLD"),
                         (TypeError("private customer data"),"ORIGINAL_OTHER_VALIDATION_HOLD")):
            self.assertEqual(original_failure_code(err),code)

    def test_metadata_reason_preserves_eligibility(self):
        from qq_gap_original_metadata_audit import source_metadata_hold,prove_one
        row=["209126001037","2026-10","2200","AMEA1","H1","PO1","INBOX",
             "41037","invoice.pdf","FILENAME_PARSED"]
        self.assertIsNone(source_metadata_hold(row))
        for col,val,code in ((6,"Sent","SOURCE_FOLDER_HOLD"),
                             (7,"bad","SOURCE_UID_HOLD"),
                             (9,"UNKNOWN","SOURCE_EVIDENCE_STATE_HOLD"),
                             (3,"","SOURCE_AMEA_MISSING_HOLD"),
                             (4,"","SOURCE_CONTRACT_MISSING_HOLD"),
                             (5,"","SOURCE_PO_MISSING_HOLD"),
                             (8,"","SOURCE_FILENAME_MISSING_HOLD")):
            changed=list(row);changed[col]=val
            with self.subTest(code=code):
                self.assertEqual(source_metadata_hold(changed),code)
                # No IMAP call should occur for invalid inventory.
                self.assertEqual(prove_one(None,row[0],changed),code)
