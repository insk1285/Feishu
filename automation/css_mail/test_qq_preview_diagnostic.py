"""Synthetic-only redaction and readiness tests; never use live credentials."""
import json
import datetime as dt
import unittest
from automation.css_mail.qq_preview_diagnostic import classify_preview, summarize_uid_search_reply, prioritize_inbox_mailboxes, summarize_status_shape


class ScanReceiptTests(unittest.TestCase):
    def receipt(self, output, returncode=2, **kwargs):
        from automation.css_mail.qq_preview_diagnostic import scan_receipt
        start=dt.datetime(2026,12,1,tzinfo=dt.timezone.utc)
        args=dict(started=start,finished=start+dt.timedelta(seconds=20),
                  run_id="12345",attempt="1",sha="a"*40)
        args.update(kwargs)
        return scan_receipt(returncode, output, classify_preview(returncode,output,""), **args)

    def output(self, blocked=0, writes=0):
        from automation.css_mail.qq_preview_diagnostic import STAGES
        return "\n".join([*("QQ_SAFE_STAGE="+s for s in STAGES),
            f"QQ_BACKFILL_PROOF_FIRST_PREVIEW year=2026 scanned=12 new_in_memory=1 would_update_cursor_folders=1 blocked={blocked} sheet_writes={writes} cursor_writes=0",
            "QQ_BACKFILL_PREVIEW_ONLY_NOT_COMMITTED"])

    def test_clean_receipt_is_run_bound_but_not_persisted_inventory(self):
        r=self.receipt(self.output()+"\nprivate@example.invalid")
        self.assertEqual(r["status"],"PREVIEW_SCAN_COMPLETE_NOT_COMMITTED")
        self.assertEqual(r["write_evidence_status"],"REPORTED_ZERO")
        self.assertEqual(r["counts"]["scanned"],12)
        self.assertEqual(r["run_id"],"12345")
        self.assertFalse(r["persisted_inventory_refreshed"])
        self.assertFalse(r["canonical_replay_authorized"])
        self.assertNotIn("private",json.dumps(r))

    def test_blocked_receipt_preserves_hold_and_write_status(self):
        r=self.receipt(self.output(blocked=1))
        self.assertEqual(r["status"],"PREVIEW_SCAN_BLOCKED_NOT_COMMITTED")
        self.assertEqual(r["write_evidence_status"],"REPORTED_ZERO")
        r=self.receipt(self.output(writes=1))
        self.assertEqual(r["status"],"PREVIEW_EVIDENCE_UNVERIFIED")
        self.assertEqual(r["write_evidence_status"],"REPORTED_NONZERO")

    def test_ambiguous_scope_counts_and_stage_order_not_promoted(self):
        clean=self.output()
        cases=[clean.replace("year=2026","year=2025"),
               clean.replace("scanned=12","scanned=4501"),
               clean.replace("QQ_SAFE_STAGE=START\n",""),
               clean+"\nQQ_BACKFILL_PREVIEW_ONLY_NOT_COMMITTED",
               clean.replace("blocked=0","blocked=0 extra=private"),
               clean.replace("QQ_SAFE_STAGE=START","QQ_SAFE_STAGE=SOURCE_SCAN_FINISHED")]
        for case in cases:
            r=self.receipt(case)
            self.assertEqual(r["status"],"PREVIEW_EVIDENCE_UNVERIFIED")
            self.assertFalse(r["persisted_inventory_refreshed"])
        self.assertEqual(self.receipt(clean,returncode=0)["status"],"PREVIEW_EVIDENCE_UNVERIFIED")

    def test_invalid_identity_and_clock_fail_closed(self):
        for changes in ({"run_id":"private"}, {"sha":"bad"}, {"attempt":"0"},
                        {"finished":dt.datetime(2025,1,1,tzinfo=dt.timezone.utc)}):
            with self.assertRaises(ValueError):
                self.receipt(self.output(),**changes)


class SafePreviewDiagnosticTests(unittest.TestCase):
    def test_pre_seed_failure_classifies_phase_and_known_error(self):
        raw="QQ_SAFE_STAGE=START\nQQ_SAFE_STAGE=SHEETS_AUTH_READY\n"
        stderr='Traceback:\nRuntimeError: BACKFILL_HEADER_MISMATCH invoice=SECRET_CUSTOMER-9019\n'
        report=classify_preview(1,raw,stderr)
        self.assertEqual(report["last_completed_stage"],"SHEETS_AUTH_READY")
        self.assertEqual(report["exception_code"],"BACKFILL_HEADER_MISMATCH")
        self.assertEqual(report["status"],"HOLD")
        self.assertNotIn("SECRET_CUSTOMER",json.dumps(report))

    def test_valid_preview_requires_exact_zero_write_marker(self):
        output="\n".join([
            "QQ_SAFE_STAGE=SOURCE_SCAN_FINISHED",
            "QQ_BACKFILL_PARSER_DIAGNOSTIC {\"KNOWN_UID_WITH_VALID_EVIDENCE\": 3, \"CLIENT_ID\": \"ACME\"} fallback_verified=0",
            "QQ_BACKFILL_PROOF_FIRST_PREVIEW year=2026 scanned=2 new_in_memory=0 would_update_cursor_folders=1 blocked=0 sheet_writes=0 cursor_writes=0",
            "QQ_BACKFILL_PREVIEW_ONLY_NOT_COMMITTED"])
        r=classify_preview(2,output,"")
        self.assertEqual(r["status"],"PASS")
        self.assertEqual(r["preview_counts"]["scanned"],2)
        self.assertEqual(r["reason_counts"],{"KNOWN_UID_WITH_VALID_EVIDENCE":3})
        self.assertEqual(r["exception_code"],"NONE")
        self.assertNotIn("CLIENT_ID",json.dumps(r))
        self.assertNotIn("ACME",json.dumps(r))

    def test_returncode_2_without_preview_never_passes(self):
        r=classify_preview(2,"QQ_SAFE_STAGE=IMAP_MAILBOXES_LISTED","")
        self.assertEqual(r["status"],"HOLD")
        self.assertEqual(r["exception_code"],"UNCLASSIFIED")

    def test_preview_marked_blocked_cannot_pass(self):
        txt="QQ_BACKFILL_PROOF_FIRST_PREVIEW year=2026 scanned=3 new_in_memory=0 would_update_cursor_folders=0 blocked=1 sheet_writes=0 cursor_writes=0\nQQ_BACKFILL_PREVIEW_ONLY_NOT_COMMITTED"
        self.assertEqual(classify_preview(2,txt,"")["status"],"HOLD")

    def test_known_sheet_http_error_is_abstracted(self):
        r=classify_preview(1,"QQ_SAFE_STAGE=SHEETS_AUTH_READY",
            'RuntimeError: SHEETS_403 { "customer":"PERSON_PRIVATE", "email":"person@sample.invalid" }')
        self.assertEqual(r["exception_code"],"SHEETS_HTTP_ERROR")
        self.assertNotIn("PERSON_PRIVATE",json.dumps(r))
        self.assertNotIn("sample.invalid",json.dumps(r))

    def test_unknown_exception_does_not_escape(self):
        r=classify_preview(1,"QQ_SAFE_STAGE=IMAP_AUTHENTICATED",
            "ValueError: User password SECRET123 and client bank 200053")
        self.assertEqual(r["exception_code"],"UNCLASSIFIED")
        self.assertEqual(r["exception_type"],"ValueError")
        self.assertNotIn("SECRET123",json.dumps(r))
        self.assertNotIn("200053",json.dumps(r))

    def test_invalid_stage_marker_not_reflected(self):
        r=classify_preview(1,"QQ_SAFE_STAGE=PRIVATE_EMAIL_customer@example.com\nQQ_SAFE_STAGE=START","")
        self.assertEqual(r["last_completed_stage"],"START")
        self.assertNotIn("customer@example.com",json.dumps(r))

    def test_unknown_reason_is_not_exposed(self):
        r=classify_preview(1,"QQ_BACKFILL_PARSER_DIAGNOSTIC "+
            json.dumps({"UNKNOWN_PRIVATE_VALUE":"SAMPLE_NAME",
                        "FETCH_FAILED":2, "AMOUNT_CONFLICT":1, "READ_UID":433}),
            "")
        self.assertEqual(r["reason_counts"],{"FETCH_FAILED":2,"AMOUNT_CONFLICT":1})
        self.assertNotIn("READ_UID",json.dumps(r))
        self.assertNotIn("SAMPLE_NAME",json.dumps(r))

    def test_cannot_pass_if_writes_detected_or_missing(self):
        for vals in ("sheet_writes=1 cursor_writes=0","sheet_writes=0",
                     "sheet_writes=0 cursor_writes=1"):
            txt=("QQ_BACKFILL_PROOF_FIRST_PREVIEW year=2026 scanned=1 new_in_memory=0 "
                 "would_update_cursor_folders=0 blocked=0 "+vals+
                 "\nQQ_BACKFILL_PREVIEW_ONLY_NOT_COMMITTED")
            self.assertEqual(classify_preview(2,txt,"")["status"],"HOLD")


    def test_search_response_uses_allowlisted_status_and_shape(self):
        cases = [
            ("OK", [b""], {"status_class":"OK","row_class":"BYTES"}),
            ("NO", None, {"status_class":"NO","row_class":"NON_SEQUENCE"}),
            ("BAD", [], {"status_class":"BAD","row_class":"EMPTY_SEQUENCE"}),
            ("CUSTOMER_private@invalid.example", [b"AMOUNT_1234"],
             {"status_class":"OTHER","row_class":"INVALID_UID_TOKEN"}),
            ("OK", ["UID customer@example.com"],
             {"status_class":"OK","row_class":"FIRST_NOT_BYTES"}),
        ]
        for status, rows, expected in cases:
            observed = summarize_uid_search_reply(status, rows)
            self.assertEqual(observed, expected)
            payload = json.dumps(observed)
            self.assertNotIn("CUSTOMER", payload)
            self.assertNotIn("AMOUNT", payload)
            self.assertNotIn("customer@example.com", payload)


    def test_strict_search_rejects_truncation_duplicates_and_out_of_range(self):
        from automation.css_mail.qq_preview_diagnostic import validated_uid_search
        self.assertEqual(validated_uid_search("OK",[b""]),set())
        self.assertEqual(validated_uid_search("OK",[b"1 4294967295"]),{b"1",b"4294967295"})
        for status,rows,label in (
            ("OK",[b"1",b"2"],"MULTI_ROW"),
            ("OK",[b"1 1"],"DUPLICATE_UID"),
            ("OK",[b"4294967296"],"INVALID_UID_TOKEN"),
            ("OK",[b"0"],"INVALID_UID_TOKEN"),
            ("OK",[b"01"],"INVALID_UID_TOKEN"),
            ("OK",[b"private@example.invalid"],"INVALID_UID_TOKEN"),
            ("NO",[b"1"],"BYTES")):
            with self.subTest(label=label,status=status):
                self.assertEqual(summarize_uid_search_reply(status,rows)["row_class"],label)
                with self.assertRaisesRegex(ValueError,"QQ_BACKFILL_SEARCH_UNAVAILABLE"):
                    validated_uid_search(status,rows)
                payload={"folder_role":"INBOX","folder_ordinal":1,
                         "criterion":"ISSUED","status_class":status,"row_class":label}
                report=classify_preview(1,"QQ_SAFE_SEARCH_FAILURE "+json.dumps(payload),"")
                self.assertEqual(report["search_failure"],payload)
                self.assertEqual(report["status"],"HOLD")
                self.assertNotIn("private",json.dumps(report))

    def test_search_failure_is_reported_without_raw_identifiers(self):
        payload = {"folder_role":"OTHER", "folder_ordinal":3,
                   "criterion":"TAX", "status_class":"BAD",
                   "row_class":"EMPTY_SEQUENCE",
                   "folder":"SECRET_PERSONAL_FOLDER", "uid":9981,
                   "invoice":"SECRET_INVOICE"}
        text = "QQ_SAFE_STAGE=IMAP_MAILBOXES_LISTED\nQQ_SAFE_SEARCH_FAILURE " + json.dumps(payload)
        report = classify_preview(1, text, "RuntimeError: QQ_BACKFILL_SEARCH_UNAVAILABLE")
        self.assertEqual(report["search_failure"], {
            "folder_role":"OTHER", "folder_ordinal":3,
            "criterion":"TAX", "status_class":"BAD",
            "row_class":"EMPTY_SEQUENCE"})
        self.assertEqual(report["status"], "HOLD")
        self.assertNotIn("SECRET", json.dumps(report))
        self.assertNotIn("9981", json.dumps(report))

    def test_malformed_search_failure_is_not_echoed(self):
        for payload in (
            {"folder_role":"client@example.com", "folder_ordinal":2,
             "criterion":"ISSUED", "status_class":"NO", "row_class":"BYTES"},
            {"folder_role":"INBOX", "folder_ordinal":"PRIVATE_UID",
             "criterion":"ISSUED", "status_class":"NO", "row_class":"BYTES"},
        ):
            result=classify_preview(1,"QQ_SAFE_SEARCH_FAILURE "+json.dumps(payload),"")
            self.assertNotIn("search_failure", result)
            self.assertEqual(result["status"],"HOLD")
    def test_inbox_first_keeps_every_mailbox_and_does_not_mutate(self):
        original = ["Sent Messages", "Later", "INBOX", "Archive"]
        expected = ["INBOX", "Archive", "Later", "Sent Messages"]
        self.assertEqual(prioritize_inbox_mailboxes(original), expected)
        self.assertEqual(original, ["Sent Messages", "Later", "INBOX", "Archive"])

    def test_inbox_first_handles_empty_and_lowercase(self):
        self.assertEqual(prioritize_inbox_mailboxes([]), [])
        self.assertEqual(prioritize_inbox_mailboxes(["Other", "inbox", "Else"]),
                         ["inbox", "Else", "Other"])

    def test_block_reasons_are_allowlisted_and_cannot_change_hold(self):
        payload = {
            "UIDVALIDITY_MISSING_WITH_CANDIDATES": 2,
            "SCAN_LIMIT_INCOMPLETE": 0,
            "UNRESOLVED_SOURCE_UID": 1,
            "FOLDER_SELECT_SKIPPED": 3,
            "PRIVATE_UID_171": 999,
            "CONSERVATIVE_CHECKPOINT_BLOCKED": "SECRET_INVOICE",
        }
        output = ("QQ_SAFE_STAGE=SOURCE_SCAN_FINISHED\n"
                  + "QQ_BACKFILL_BLOCK_DIAGNOSTIC " + json.dumps(payload) + "\n"
                  + "QQ_BACKFILL_PROOF_FIRST_PREVIEW year=2026 scanned=4 new_in_memory=1 "
                  + "would_update_cursor_folders=1 blocked=1 sheet_writes=0 cursor_writes=0\n"
                  + "QQ_BACKFILL_PREVIEW_ONLY_NOT_COMMITTED")
        result = classify_preview(2, output, "")
        self.assertEqual(result["block_reason_counts"], {
            "UIDVALIDITY_MISSING_WITH_CANDIDATES": 2,
            "SCAN_LIMIT_INCOMPLETE": 0,
            "UNRESOLVED_SOURCE_UID": 1,
            "FOLDER_SELECT_SKIPPED": 3,
        })
        self.assertEqual(result["status"], "HOLD")
        self.assertNotIn("SECRET_INVOICE", json.dumps(result))
        self.assertNotIn("PRIVATE_UID_171", json.dumps(result))

    def test_uidvalidity_probe_enumerates_only_safe_categories(self):
        probe = {
            "UIDVALIDITY_MISSING_WITH_CANDIDATES": 1,
            "UIDVALIDITY_ROLE_OTHER": 1,
            "UIDVALIDITY_STATUS_NO": 1,
            "UIDVALIDITY_SELECTED_RESPONSE_EMPTY": 1,
            "UIDVALIDITY_STATUS_RESPONSE_NONEMPTY": 1,
            "UIDVALIDITY_STATUS_DETAIL_MAILBOX_MISMATCH": 1,
            "UIDVALIDITY_STATUS_DETAIL_PRIVATE_FOLDER": 1,
            "PRIVATE_FOLDER": "client@example.com",
            "UIDVALIDITY": "SECRET_IMAP_IDENTIFIER"
        }
        raw = "QQ_BACKFILL_BLOCK_DIAGNOSTIC " + json.dumps(probe)
        result = classify_preview(1, raw, "")
        self.assertEqual(result["block_reason_counts"]["UIDVALIDITY_ROLE_OTHER"],1)
        self.assertEqual(result["block_reason_counts"]["UIDVALIDITY_STATUS_NO"],1)
        self.assertEqual(result["block_reason_counts"]["UIDVALIDITY_STATUS_RESPONSE_NONEMPTY"],1)
        self.assertEqual(result["block_reason_counts"]["UIDVALIDITY_STATUS_DETAIL_MAILBOX_MISMATCH"],1)
        self.assertNotIn("PRIVATE_FOLDER",json.dumps(result))
        self.assertNotIn("SECRET_IMAP_IDENTIFIER",json.dumps(result))
        self.assertEqual(result["status"],"HOLD")

    def test_malformed_block_diagnostic_cannot_claim_pass(self):
        out = ("QQ_BACKFILL_BLOCK_DIAGNOSTIC not-json\n"
               "QQ_BACKFILL_PROOF_FIRST_PREVIEW year=2026 scanned=1 new_in_memory=0 "
               "would_update_cursor_folders=0 blocked=1 sheet_writes=0 cursor_writes=0\n"
               "QQ_BACKFILL_PREVIEW_ONLY_NOT_COMMITTED")
        result = classify_preview(2, out, "RuntimeError: SECRET")
        self.assertNotIn("block_reason_counts", result)
        self.assertEqual(result["status"], "HOLD")


class StatusShapeTests(unittest.TestCase):
    def test_numeric_and_list_shape_without_private_values(self):
        result = summarize_status_shape("OK",[b'"private@example.invalid" (MESSAGES 23 UIDVALIDITY 987654 UIDNEXT 12)'])
        self.assertEqual(result, {"STATUS_PROBE_OK","STATUS_PROBE_BYTES",
                                 "STATUS_PROBE_UIDVALIDITY_TOKEN","STATUS_PROBE_UIDVALIDITY_NUMERIC",
                                 "STATUS_PROBE_PARENTHESES","STATUS_PROBE_LIST_SHAPE"})
        self.assertNotIn("987654", str(result))
        self.assertNotIn("private", str(result))

    def test_malformed_status_attributes_are_fixed_labels_only(self):
        cases = (
            (b'"private" ()', {"EMPTY", "UIDVALIDITY_ABSENT"}),
            (b'"private" (MESSAGES 9 UIDNEXT)', {"ODD", "UIDVALIDITY_ABSENT"}),
            (b'"private" (PRIVATE_FIELD 98765)', {"UNKNOWN_NAME", "UIDVALIDITY_ABSENT"}),
            (b'"private" (MESSAGES 1 MESSAGES 2)', {"DUPLICATE_NAME", "UIDVALIDITY_ABSENT"}),
            (b'"private" (UIDVALIDITY NIL)', {"NONNUMERIC"}),
        )
        for row, expected in cases:
            with self.subTest(expected=expected):
                result = summarize_status_shape("OK", [row])
                self.assertEqual({x.removeprefix("STATUS_PROBE_ATTR_") for x in result
                                  if x.startswith("STATUS_PROBE_ATTR_")}, expected)
                self.assertNotIn("private", str(result))
                self.assertNotIn("98765", str(result))
                self.assertNotIn("PRIVATE_FIELD", str(result))

    def test_literal_and_bracketed_response_classification(self):
        result = summarize_status_shape("OK",[(b"private", b"987654"),b"[UIDVALIDITY 123]"])
        self.assertIn("STATUS_PROBE_LITERAL",result)
        self.assertIn("STATUS_PROBE_BRACKETED_CODE",result)
        self.assertNotIn("123",str(result))

    def test_empty_and_untrusted_status(self):
        self.assertEqual(summarize_status_shape("OK",[None,b""]),{"STATUS_PROBE_OK","STATUS_PROBE_EMPTY"})
        self.assertEqual(summarize_status_shape("private",None),{"STATUS_PROBE_OTHER","STATUS_PROBE_OTHER_SHAPE"})

    def test_public_classifier_does_not_promote_status_probe(self):
        out = ("QQ_BACKFILL_BLOCK_DIAGNOSTIC " + json.dumps({
                "STATUS_PROBE_UIDVALIDITY_NUMERIC":1,"STATUS_PROBE_LIST_SHAPE":1,
                "STATUS_PROBE_ATTR_UIDVALIDITY_ABSENT":1,
                "STATUS_PROBE_private":1}) +
               "\nQQ_BACKFILL_PROOF_FIRST_PREVIEW year=2026 scanned=1 new_in_memory=0 "
               "would_update_cursor_folders=0 blocked=1 sheet_writes=0 cursor_writes=0"
               "\nQQ_BACKFILL_PREVIEW_ONLY_NOT_COMMITTED")
        result = classify_preview(2,out,"")
        self.assertEqual(result["status"],"HOLD")
        self.assertEqual(result["block_reason_counts"],
                         {"STATUS_PROBE_UIDVALIDITY_NUMERIC":1,"STATUS_PROBE_LIST_SHAPE":1,
                          "STATUS_PROBE_ATTR_UIDVALIDITY_ABSENT":1})



class IsolatedControlShapeTests(unittest.TestCase):
    def test_fixed_status_and_response_shape(self):
        from automation.css_mail.qq_preview_diagnostic import summarize_isolated_control_shape
        for status, rows, expected_status, shape in (
            ("OK", [b""], "OK", "EMPTY"),
            ("OK", [b"123 456"], "OK", "NONEMPTY"),
            ("NO", None, "NO", "NON_SEQUENCE"),
            ("BAD", [], "BAD", "EMPTY_SEQUENCE"),
            ("OK", [b"", b""], "OK", "MULTI_ROW"),
            ("OK", [None], "OK", "FIRST_NOT_BYTES"),
            ("OK", [b"private@example.invalid"], "OK", "INVALID_UID_TOKEN"),
            ("private@example.invalid", [b"987654"], "OTHER", "NONEMPTY"),
        ):
            with self.subTest(shape=shape):
                labels = summarize_isolated_control_shape(status, rows)
                self.assertEqual(set(labels), {
                    "NOSELECT_ISOLATED_SEARCH_" + expected_status,
                    "NOSELECT_ISOLATED_SEARCH_" + shape})
                self.assertNotIn("private", str(labels))
                self.assertNotIn("987654", str(labels))

    def test_isolated_epoch_labels_are_fixed_and_redacted(self):
        from automation.css_mail.qq_preview_diagnostic import isolated_epoch_labels
        labels=isolated_epoch_labels({"selected_response":"EMPTY","status_class":"NO",
            "status_response":"NONEMPTY","status_detail":"private@example.invalid"})
        self.assertEqual(labels,[
            "NOSELECT_ISOLATED_EPOCH_SELECTED_RESPONSE_EMPTY",
            "NOSELECT_ISOLATED_EPOCH_STATUS_CLASS_NO",
            "NOSELECT_ISOLATED_EPOCH_STATUS_RESPONSE_NONEMPTY",
            "NOSELECT_ISOLATED_EPOCH_STATUS_DETAIL_UNKNOWN"])
        out=("QQ_BACKFILL_BLOCK_DIAGNOSTIC "+json.dumps({k:1 for k in labels})+
            "\nQQ_BACKFILL_PROOF_FIRST_PREVIEW year=2026 scanned=1 new_in_memory=0 "
            "would_update_cursor_folders=0 blocked=1 sheet_writes=0 cursor_writes=0\n"
            "QQ_BACKFILL_PREVIEW_ONLY_NOT_COMMITTED")
        report=classify_preview(2,out,"")
        self.assertEqual(report["status"],"HOLD")
        self.assertEqual(report["block_reason_counts"],{k:1 for k in labels})
        self.assertNotIn("private",str(report))

    def test_isolated_status_shapes_are_allowlisted_and_do_not_promote_hold(self):
        from automation.css_mail.qq_preview_diagnostic import isolated_epoch_labels
        labels=isolated_epoch_labels({"status_shapes":["STATUS_PROBE_ATTR_EMPTY",
            "STATUS_PROBE_ATTR_EMPTY","STATUS_PROBE_PRIVATE",123,{"private":1}]})
        self.assertIn("NOSELECT_ISOLATED_STATUS_PROBE_ATTR_EMPTY",labels)
        self.assertEqual(labels.count("NOSELECT_ISOLATED_STATUS_PROBE_ATTR_EMPTY"),1)
        self.assertNotIn("PRIVATE",str(labels))
        out=("QQ_BACKFILL_BLOCK_DIAGNOSTIC "+json.dumps({k:1 for k in labels})+
            "\nQQ_BACKFILL_PROOF_FIRST_PREVIEW year=2026 scanned=1 new_in_memory=0 "
            "would_update_cursor_folders=0 blocked=1 sheet_writes=0 cursor_writes=0\n"
            "QQ_BACKFILL_PREVIEW_ONLY_NOT_COMMITTED")
        result=classify_preview(2,out,"")
        self.assertEqual(result["status"],"HOLD")
        self.assertEqual(result["block_reason_counts"],{k:1 for k in labels})

    def test_candidate_membership_counts_cannot_promote_or_disclose(self):
        marker=("QQ_BACKFILL_PROOF_FIRST_PREVIEW year=2026 scanned=1 new_in_memory=1 "
                "would_update_cursor_folders=0 blocked=1 sheet_writes=0 cursor_writes=0\n"
                "QQ_BACKFILL_PREVIEW_ONLY_NOT_COMMITTED")
        counts={"extract_only":1,"revenue_base_only":0,"both_sinks":0,"absent_from_both":0,
                "amount_conflict":0,"unsupported_invoice_id":0}
        valid={"candidate_count":1,"status":"DIAGNOSTIC_ONLY","classification":counts}
        def report(payload):
            return classify_preview(2,marker+"\nQQ_PREVIEW_CANDIDATE_MEMBERSHIP "+json.dumps(payload),"")
        self.assertEqual(report(valid)["candidate_membership"],valid)
        self.assertEqual(report(valid)["status"],"HOLD")
        for bad in ({**valid,"candidate_count":2},
                    {**valid,"classification":{**counts,"extract_only":True}},
                    {**valid,"classification":{**counts,"absent_from_both":1}},
                    {**valid,"private":"customer@example.invalid"},
                    {"candidate_count":1,"status":"UNVERIFIED","reason":"private"}):
            self.assertNotIn("candidate_membership",report(bad))
            self.assertNotIn("private",json.dumps(report(bad)))

    def test_monthly_candidate_membership_requires_exact_aggregate_partition(self):
        marker=("QQ_BACKFILL_PROOF_FIRST_PREVIEW year=2026 scanned=1 new_in_memory=1 "
                "would_update_cursor_folders=0 blocked=1 sheet_writes=0 cursor_writes=0\n"
                "QQ_BACKFILL_PREVIEW_ONLY_NOT_COMMITTED")
        counts={"extract_only":1,"revenue_base_only":0,"both_sinks":0,"absent_from_both":0,
                "amount_conflict":0,"unsupported_invoice_id":0}
        mc={"covered_annual_gap_member":1,"covered_other":0,"not_covered":0,"identity_or_amount_hold":0}
        months={"2026-10":1,"2026-11":0,"2026-12":0,"other":0}
        valid={"status":"DIAGNOSTIC_ONLY","classification":mc,"covered_month_counts":months}
        def report(m):
            raw={"candidate_count":1,"status":"DIAGNOSTIC_ONLY","classification":counts,"monthly":m}
            return classify_preview(2,marker+"\nQQ_PREVIEW_CANDIDATE_MEMBERSHIP "+json.dumps(raw),"")
        self.assertEqual(report(valid)["candidate_membership"]["monthly"],valid)
        self.assertEqual(report(valid)["status"],"HOLD")
        for bad in ({**valid,"covered_month_counts":{**months,"2026-11":1}},
                    {**valid,"classification":{**mc,"covered_annual_gap_member":True}},
                    {**valid,"private":"customer@example.invalid"}):
            self.assertNotIn("monthly",report(bad)["candidate_membership"])
            self.assertNotIn("private",json.dumps(report(bad)))

    def test_public_shape_labels_do_not_promote_hold(self):
        out = ("QQ_BACKFILL_BLOCK_DIAGNOSTIC " + json.dumps({
            "NOSELECT_ISOLATED_SEARCH_NO": 1,
            "NOSELECT_ISOLATED_SEARCH_NON_SEQUENCE": 1,
            "NOSELECT_ISOLATED_SEARCH_PRIVATE": 123}) +
            "\nQQ_BACKFILL_PROOF_FIRST_PREVIEW year=2026 scanned=1 new_in_memory=0 "
            "would_update_cursor_folders=0 blocked=1 sheet_writes=0 cursor_writes=0\n"
            "QQ_BACKFILL_PREVIEW_ONLY_NOT_COMMITTED")
        report = classify_preview(2, out, "")
        self.assertEqual(report["status"], "HOLD")
        self.assertEqual(report["block_reason_counts"], {
            "NOSELECT_ISOLATED_SEARCH_NO": 1,
            "NOSELECT_ISOLATED_SEARCH_NON_SEQUENCE": 1})

if __name__=="__main__":
    unittest.main()
