#!/usr/bin/env python3
"""Offline, synthetic-only regression tests for read-only Invoice parity triage."""
import json
import unittest
from unittest import mock

from automation.css_mail import qq_invoice_parity_audit as audit


class ReadonlyRetryTests(unittest.TestCase):
    def response(self,code,headers=None):
        result=mock.Mock(status_code=code,headers=headers or {})
        if code>=400:
            result.raise_for_status.side_effect=RuntimeError("private HTTP response")
        return result

    def test_transient_retries_get_only_then_success(self):
        session=mock.Mock()
        ok=self.response(200)
        session.get.side_effect=[self.response(429,{"Retry-After":"3"}),self.response(503),ok]
        with mock.patch.object(audit.time,"sleep") as sleep, mock.patch("builtins.print") as log:
            result=audit.readonly_get(session,"private-url",phase="INGEST_BATCH",params=[("ranges","private")])
        self.assertIs(result,ok)
        self.assertEqual(session.get.call_count,3)
        self.assertEqual(sleep.call_args_list,[mock.call(60),mock.call(2)])
        self.assertNotIn("private",str(log.call_args_list))
        session.post.assert_not_called()
        session.put.assert_not_called()

    def test_permanent_errors_and_long_retry_after_stop(self):
        for code,headers in ((403,{}),(404,{}),(409,{}),(429,{"Retry-After":"91"}),(503,{"Retry-After":"Wed, 01 Jan 2027 00:00:00 GMT"})):
            with self.subTest(code=code,headers=headers):
                session=mock.Mock()
                session.get.return_value=self.response(code,headers)
                with mock.patch.object(audit.time,"sleep") as sleep:
                    with self.assertRaisesRegex(RuntimeError,"private HTTP response"):
                        audit.readonly_get(session,"private-url")
                session.get.assert_called_once()
                sleep.assert_not_called()

    def test_quota_retry_after_respected_within_budget(self):
        session=mock.Mock()
        session.get.side_effect=[self.response(429,{"Retry-After":"75"}),self.response(200)]
        with mock.patch.object(audit.time,"sleep") as sleep:
            audit.readonly_get(session,"private-url")
        sleep.assert_called_once_with(75)
        self.assertEqual(session.get.call_count,2)
        session.post.assert_not_called()

    def test_retry_exhaustion_preserves_failure(self):
        session=mock.Mock()
        session.get.return_value=self.response(429)
        with mock.patch.object(audit.time,"sleep") as sleep:
            with self.assertRaises(RuntimeError):
                audit.readonly_get(session,"private-url")
        self.assertEqual(session.get.call_count,3)
        self.assertEqual(sleep.call_args_list,[mock.call(60),mock.call(65)])

class InvoiceGapTriageTests(unittest.TestCase):
    def setUp(self):
        self.old_year = audit.YEAR
        audit.YEAR = "2026"

    def tearDown(self):
        audit.YEAR = self.old_year

    @staticmethod
    def qq(number, month, amount=1000, evidence="FILENAME_PARSED"):
        return {"invoice_number": number, "issued_month": month,
                "amount_krw": str(amount), "evidence": evidence}

    @staticmethod
    def css(number, month, amount=1000):
        return {"invoice_number": number, "invoice_month": month,
                "amount_krw": str(amount)}

    @staticmethod
    def extracted(number, amount=1000, status="FILENAME_PARSED"):
        return {"invoice_number": number, "amount_krw": str(amount),
                "validation_status": status}

    def test_reconciles_month_and_extract_without_identifiers(self):
        evidence = [self.qq("1111111111", "2026-09"),
                    self.qq("2222222222", "2026-10"),
                    self.qq("3333333333", "2026-11"),
                    self.qq("4444444444", "2025-12")]
        canonical = [self.css("1111111111", "2026-09")]
        extracted = [self.extracted("2222222222")]
        result, failed = audit.summarize(evidence, canonical, extracted)
        self.assertTrue(failed)
        self.assertEqual(result["qq_evidence"], 3)
        self.assertEqual(result["missing_in_css"], 2)
        self.assertEqual(result["missing_in_css_by_month"],
                         {"2026-10": 1, "2026-11": 1})
        self.assertEqual(result["qq_latest_invoice_month"], "2026-11")
        self.assertEqual(result["css_latest_invoice_month"], "2026-09")
        self.assertEqual(result["extract_crosscheck"]["found"], 1)
        self.assertEqual(result["extract_crosscheck"]["amount_matches"], 1)
        self.assertEqual(result["extract_crosscheck"]["not_found"], 1)
        self.assertNotIn("2222222222", json.dumps(result))
        self.assertNotIn("3333333333", json.dumps(result))
        self.assertNotIn("examples", result)

    def test_matching_source_passes(self):
        record = self.qq("1111111111", "2026-10")
        result, failed = audit.summarize([record],
                                        [self.css("1111111111", "2026-10")], [])
        self.assertFalse(failed)
        self.assertEqual(result["missing_in_css"], 0)

    def test_different_amount_in_originals_fails(self):
        result, failed = audit.summarize(
            [self.qq("1111111111", "2026-10", amount=1000)],
            [self.css("1111111111", "2026-10", amount=900)], [])
        self.assertTrue(failed)
        self.assertEqual(result["amount_mismatch"], 1)

    def test_extracted_conflict_not_considered_corroboration(self):
        result, failed = audit.summarize([self.qq("1111111111", "2026-11")],
                                         [self.css("2222222222", "2026-11")],
                                         [self.extracted("1111111111", amount=900)])
        self.assertTrue(failed)
        self.assertEqual(result["extract_crosscheck"]["amount_conflicts"], 1)

    def test_duplicated_extracted_invoice_is_held(self):
        result, failed = audit.summarize(
            [self.qq("1111111111", "2026-11")],
            [self.css("2222222222", "2026-11")],
            [self.extracted("1111111111"), self.extracted("1111111111")])
        self.assertTrue(failed)
        self.assertEqual(result["extract_crosscheck"]["duplicate_numbers"], 1)

    def test_empty_sources_fail_closed(self):
        result, failed = audit.summarize([], [], [])
        self.assertTrue(failed)
        self.assertEqual(result["qq_evidence"], 0)

    def test_invalid_invoice_id_never_leaks_suffix(self):
        with self.assertRaisesRegex(ValueError, "^INVALID_INVOICE_NUMBER$"):
            audit.summarize([self.qq("SENSITIVE1234", "2026-11")], [], [])


    def test_all_four_lineage_keys_crosschecked_before_promotion(self):
        source=self.qq("1111111111", "2026-11")
        source.update({"amea_project_id":"AMEA-TEST", "h_project_id":"H-TEST",
                       "po_reference":"PO-TEST", "imap_uid":"100"})
        extracted=self.extracted("1111111111")
        extracted.update({"project_id":"AMEA-TEST","h_project_number":"H-TEST",
                          "po_reference":"PO-TEST", "imap_uid":"100"})
        result, failed=audit.summarize([source],
                                       [self.css("2222222222", "2026-11")],
                                       [extracted])
        self.assertTrue(failed)
        self.assertEqual(result["extract_crosscheck"]["all_four_lineage_fields_matching"],1)
        self.assertEqual(result["extract_crosscheck"]["identity_fields_conflicting"],{})
        self.assertFalse(result["extract_crosscheck"]["original_mail_verified"])

    def test_matching_amount_but_conflicting_uid_stays_hold(self):
        source=self.qq("1111111111", "2026-11")
        source.update({"amea_project_id":"AMEA-TEST", "h_project_id":"H-TEST",
                       "po_reference":"PO-TEST", "imap_uid":"100"})
        extracted=self.extracted("1111111111")
        extracted.update({"project_id":"AMEA-TEST","h_project_number":"H-TEST",
                          "po_reference":"PO-TEST", "imap_uid":"200"})
        result, failed=audit.summarize([source],
                                       [self.css("2222222222", "2026-11")],
                                       [extracted])
        self.assertTrue(failed)
        self.assertEqual(result["extract_crosscheck"]["amount_matches"],1)
        self.assertEqual(result["extract_crosscheck"]["identity_fields_conflicting"],{"imap_uid":1})
        self.assertEqual(result["extract_crosscheck"]["all_four_lineage_fields_matching"],0)


    def test_union_scope_separates_missing_from_blank_month(self):
        qq = [self.qq("1111111111", "2026-10"),
              self.qq("2222222222", ""),
              self.qq("5555555555", "2026-11"),
              self.qq("6666666666", "2025-12")]
        css = [self.css("1111111111", "2026-10"),
               self.css("3333333333", "2026-10")]
        ext = self.extracted("2222222222")
        ext["received_at"] = "2026-10-31T16:00:00Z"
        d = audit.union_scope_diagnostic(qq, css, [ext])
        self.assertEqual(d["css_union_qualified"], 3)
        self.assertEqual(d["qq_all_unique_ids"], 4)
        self.assertEqual(d["shared_qualified"], 1)
        self.assertEqual(d["css_absent_from_qq"], 1)
        self.assertEqual(d["qq_month_unqualified"], 1)
        self.assertEqual(d["by_month"]["qq_month_unqualified"], {"2026-11": 1})
        self.assertEqual(d["qq_only_qualified"], 1)
        self.assertEqual(d["qq_nonqualifying_absent_from_css_union"], 1)
        self.assertEqual(d["status"], "HOLD")
        self.assertFalse(d["official_issue_date_proved"])
        self.assertEqual(d["business_writes"], 0)
        self.assertNotIn("2222222222", json.dumps(d))

    def test_union_scope_does_not_override_legacy_month_or_conflicts(self):
        qq = [self.qq("1111111111", "2026-11")]
        css = [self.css("1111111111", "2026-10")]
        ext = self.extracted("1111111111", 1100)
        ext["received_at"] = "2026-11-02T00:00:00+09:00"
        d = audit.union_scope_diagnostic(qq, css, [ext])
        self.assertEqual(d["shared_month_conflicts"], 1)
        self.assertEqual(d["css_extract_amount_conflicts"], 1)
        self.assertEqual(d["css_extract_month_conflicts"], 1)
        self.assertEqual(d["status"], "HOLD")

    def test_union_scope_invalid_month_duplicate_and_unverified_extract_hold(self):
        qq = [self.qq("1111111111", "2026-13"),
              self.qq("2222222222", "2026-10"),
              self.qq("2222222222", "2026-10"),
              self.qq("3333333333", "2026-10")]
        css = [self.css("1111111111", "2026-10"),
               self.css("2222222222", "2026-10")]
        ext = self.extracted("3333333333")
        ext["received_at"] = "2026-10-01T00:00:00"
        d = audit.union_scope_diagnostic(qq, css, [ext])
        self.assertEqual(d["ambiguous_duplicate_ids"], 1)
        self.assertEqual(d["qq_month_unqualified"], 1)
        self.assertEqual(d["css_absent_from_qq"], 0)
        self.assertEqual(d["extract_unverified_rows"], 1)
        self.assertEqual(d["qq_only_css_unqualified"], 1)
        self.assertEqual(d["qq_only_absent_from_all_css"], 0)
        self.assertEqual(d["status"], "HOLD")

    def test_shared_month_drift_fails_even_when_legacy_counts_match(self):
        result, failed = audit.summarize(
            [self.qq("1111111111", "2026-11")],
            [self.css("1111111111", "2026-10")], [])
        self.assertEqual(result["missing_in_css"], 0)
        self.assertEqual(result["union_scope_diagnostic"]["shared_month_conflicts"], 1)
        self.assertTrue(failed)



if __name__ == "__main__":
    unittest.main()
