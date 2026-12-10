#!/usr/bin/env python3
"""Offline regression tests for Lead outgoing-email audit guards."""
import ast
import datetime
import pathlib
import unittest

SOURCE = pathlib.Path("automation/css/lead_sent_audit_refresh.py")
TREE = ast.parse(SOURCE.read_text(encoding="utf-8"))
FUNCTIONS = [n for n in TREE.body if isinstance(n, ast.FunctionDef)]
DATE = next(n for n in FUNCTIONS if n.name == "date")
VAL = next(n for n in FUNCTIONS if n.name == "val")
PARITY = next(n for n in FUNCTIONS if n.name == "followup_id_parity")
FRESHNESS = next(n for n in FUNCTIONS if n.name == "freshness_class")
OVERLAP = next(n for n in FUNCTIONS if n.name == "summarize_cutoff_overlap")
ELIGIBLE = next(n for n in FUNCTIONS if n.name == "eligible_write_freshness")
namespace = {"datetime": datetime}
exec(compile(ast.Module(body=[DATE,VAL,PARITY,FRESHNESS,OVERLAP,ELIGIBLE], type_ignores=[]), str(SOURCE), "exec"), namespace)

class LeadAuditSafetyTest(unittest.TestCase):
    def test_freshness_class_distinguishes_missing_future_and_threshold(self):
        now=datetime.datetime(2026,11,30,tzinfo=datetime.timezone.utc)
        classify=namespace["freshness_class"]
        for timestamp, expected in (
            (None,"MISSING"),
            (now,"FRESH"),
            (now-datetime.timedelta(days=2),"FRESH"),
            (now-datetime.timedelta(days=2,seconds=1),"STALE"),
            (now+datetime.timedelta(seconds=1),"FUTURE"),
        ):
            self.assertEqual(classify(timestamp,now),expected)

    def test_admitted_outbound_freshness_gate(self):
        now=datetime.datetime(2026,11,30,tzinfo=datetime.timezone.utc)
        stale=now-datetime.timedelta(days=3)
        future=now+datetime.timedelta(seconds=1)
        for historical, admitted, expected in (
            (None,None,"MISSING"),
            (stale,None,"STALE"),
            (stale,stale,"STALE"),
            (now,None,"FRESH"),
            (stale,now,"FRESH"),
            (now-datetime.timedelta(days=2),None,"FRESH"),
            (now,future,"FUTURE"),
            (future,now,"FUTURE"),
        ):
            with self.subTest(expected=expected,historical=historical,admitted=admitted):
                self.assertEqual(namespace["eligible_write_freshness"](historical,admitted,now),expected)

    def test_admitted_stage_excludes_cutoff_and_guard_precedes_both_writers(self):
        source=SOURCE.read_text(encoding="utf-8")
        self.assertLess(source.index("if historical_cutoff and at<=historical_cutoff:"),
                        source.index("admitted_stage_latest=at"))
        self.assertIn("eligible_write_freshness(historical_outbound_latest,admitted_stage_latest,observed_at)",source)
        self.assertIn('if eligible_freshness!="FRESH":',source)
        self.assertIn("if not dry and (updates or sf_updates):",source)
        self.assertLess(source.index("Lead admitted outbound evidence is not fresh; refusing writes"),
                        source.index("api.batchUpdate"))

    def test_freshness_provenance_is_not_coverage_or_write_authority(self):
        source=SOURCE.read_text(encoding="utf-8")
        for field in ("historical_feed","staging_feed","historical_eligible_outbound",
                      "staging_eligible_outbound","combined_feed"):
            self.assertIn('"'+field+'":freshness_class(',source)
        self.assertIn('"coverage_proved":False',source)
        self.assertIn("if not dry and source_stale:",source)
        self.assertIn("if historical_cutoff and at<=historical_cutoff:",source)

    def test_cutoff_overlap_counts_only_and_no_identity_claim(self):
        parse=namespace["date"]
        a=("one@example.invalid",parse("2026-11-23T10:00:00+09:00"))
        b=("two@example.invalid",parse("2026-11-23T10:00:00+09:00"))
        same=("one@example.invalid",parse("2026-11-23T01:00:00Z"))
        result=namespace["summarize_cutoff_overlap"]({a},[same,b,b])
        self.assertEqual(result, {
            "excluded_recipient_events":3,
            "excluded_unique_recipient_time_pairs":2,
            "excluded_pairs_also_in_historical":1,
            "excluded_pairs_not_in_historical":1,
            "immutable_identity_proved":False,
            "coverage_proved":False})
        self.assertNotIn("example.invalid",str(result))
        empty=namespace["summarize_cutoff_overlap"]([],[])
        self.assertEqual(empty["excluded_recipient_events"],0)
        self.assertFalse(empty["coverage_proved"])

    def test_naive_timestamp_uses_kst(self):
        self.assertEqual(namespace["date"]("2026-10-26T12:00:00").utcoffset(), datetime.timedelta(hours=9))

    def test_explicit_offset_preserved(self):
        self.assertEqual(namespace["date"]("2026-10-26T12:00:00+08:00").utcoffset(), datetime.timedelta(hours=8))

    def test_invalid_timestamp_is_not_evidence(self):
        self.assertIsNone(namespace["date"]("not-a-date"))

    def test_duplicate_guards_and_source_headers_present(self):
        source = SOURCE.read_text(encoding="utf-8")
        for expected in ("Duplicate audit Lead ID", "Duplicate source Lead ID", "Unexpected email evidence columns"):
            self.assertIn(expected, source)

    def test_full_cohort_parity_beyond_legacy_limit(self):
        rows=[["Lead ID"]]+[[f"test-{i}"] for i in range(1100)]
        result=namespace["followup_id_parity"](rows,rows)
        self.assertEqual(result, {"followup_ids":1100,"audit_ids":1100,
                                 "followup_only":0,"audit_only":0,"id_sets_equal":True})

    def test_same_count_different_ids_is_not_parity(self):
        result=namespace["followup_id_parity"]([["Lead ID"],["a"]],
                                             [["Lead ID"],["b"]])
        self.assertFalse(result["id_sets_equal"])
        self.assertEqual((result["followup_only"],result["audit_only"]),(1,1))
        self.assertNotIn("Lead ID",str(result))

    def test_duplicate_ids_fail_closed(self):
        rows=[["Lead ID"],["a"],["a"]]
        for left,right in ((rows,[["Lead ID"],["a"]]),([["Lead ID"],["a"]],rows)):
            with self.assertRaisesRegex(RuntimeError,"Duplicate"):
                namespace["followup_id_parity"](left,right)

    def test_readonly_dry_run_and_legacy_write_boundary(self):
        source=SOURCE.read_text(encoding="utf-8")
        self.assertIn("spreadsheets.readonly",source)
        self.assertIn('if not parity["id_sets_equal"]:',source)
        self.assertIn("len(leads)>600 or len(audits)>600 or len(sf_evidence)>599",source)
        self.assertLess(source.index("Lead follow-up exceeds existing write boundary"),source.index("api.batchUpdate"))
        self.assertNotIn('"A1:G600"',source)
        self.assertNotIn('"A1:E600"',source)

    def test_formula_error_sent_count_is_safe(self):
        source = SOURCE.read_text(encoding='utf-8')
        self.assertIn("str(val(old,3) or '0').isdigit() else 0", source)

    def test_stale_source_blocks_scheduled_writes(self):
        source = SOURCE.read_text(encoding="utf-8")
        self.assertIn("if not dry and source_stale:", source)
        self.assertIn("raise RuntimeError('Lead audit source is stale; refusing writes')", source)
        self.assertLess(source.index("if not dry and source_stale:"), source.index("if not dry:"))

    def test_independent_reconciliation_and_default_dry_run(self):
        source = SOURCE.read_text(encoding="utf-8")
        self.assertIn('if not dry:', source)
        self.assertIn('if sf_updates:', source)
        self.assertIn('os.getenv("DRY_RUN","true")', source)
        self.assertNotIn('if not dry and updates:', source)

if __name__ == "__main__":
    unittest.main()
