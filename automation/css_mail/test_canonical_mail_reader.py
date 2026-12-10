import unittest
from unittest.mock import patch
import canonical_mail_reader as adapter
from mail_keyed_read import read_keyed_rows
from canonical_reader_live_audit import (classify_difference, difference_counts, thread_monitor,
    compare_observed, diagnostic_reason)
from canonical_thread_preview import preview
class CanonicalMailReaderTests(unittest.TestCase):
    def test_maps_staging_and_ignores_legacy(self):
        l=[""]*27;l[0]="legacy:All Emails:2";l[1]="All Emails";l[7]="<legacy@id>"
        s=[""]*27;s[0]="imap:INBOX|123|456";s[1]="CSS Git Ingest";s[4]="INBOX";s[5]="456";s[6]="123";s[7]="<new@id>";s[8]="2026-10-28T10:00:00+00:00";s[10]="contact@example.org";s[11]="taehoon.kim@novogene.com";s[14]="Test";s[20]="INBOUND"
        with patch.object(adapter.src,"api",side_effect=[{"values":[[adapter.HEAD[0]],[l[0]],[s[0]]]},{"values":[adapter.HEAD,l,s]},{"values":[[adapter.HEAD[0]],[l[0]],[s[0]]]}]):
            rows=adapter.read_staging_compatible(object())
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[1][0],"INBOX|123|456")
        self.assertEqual(rows[1][1],"<new@id>")
        self.assertEqual(rows[1][15],"INBOUND")
    def test_adapter_can_use_same_paced_reader_for_all_pages(self):
        from unittest.mock import Mock
        data=[adapter.HEAD,["legacy:All Emails:2","All Emails"]]
        keys=[[adapter.HEAD[0]],["legacy:All Emails:2"]]
        fetch=Mock(side_effect=[keys,data,keys])
        with patch.object(adapter.src,"api") as default:
            self.assertEqual(adapter.read_canonical_rows(object(),fetcher=fetch),data)
        default.assert_not_called()
        self.assertEqual([c.args for c in fetch.call_args_list],
                         [(adapter.TAB,"A:A"),(adapter.TAB,"A1:AA2"),(adapter.TAB,"A:A")])
    def test_invalid_header_fails(self):
        with patch.object(adapter.src,"api",return_value={"values":[["wrong"]]}):
            with self.assertRaisesRegex(RuntimeError,"CANONICAL_SCHEMA_MISMATCH"):
                adapter.read_staging_compatible(object())

class KeyedMailReadTests(unittest.TestCase):
    def test_beyond_old_ceilings_and_physical_row_offsets(self):
        keys = [["key"]] + [[str(i)] for i in range(2, 60003)]
        keys[49999] = []
        keys[59999] = []
        calls = []
        def fetch(tab, area):
            calls.append(area)
            if area == "A:A":
                return keys
            start, end = (int(x) for x in __import__("re").findall(r"\d+", area))
            rows = [row + ["payload"] if row else [] for row in keys[start-1:end]]
            while rows and not rows[-1]:
                rows.pop()
            return rows
        rows = read_keyed_rows(fetch, "test", "N", page_rows=5000)
        self.assertEqual(len(rows), 60002)
        self.assertEqual(rows[49999], [])
        self.assertEqual(rows[59999], [])
        self.assertEqual(rows[60001], ["60002","payload"])
        self.assertIn("A60001:N60002", calls)
        self.assertEqual(calls.count("A:A"), 2)

    def test_page_omission_fails_closed(self):
        def fetch(tab, area):
            return [["key"], ["1"], ["2"]] if area == "A:A" else [["key"], ["1"]]
        with self.assertRaisesRegex(RuntimeError, "MAIL_PAGE_KEY_DRIFT"):
            read_keyed_rows(fetch, "test", "N")

    def test_source_growth_during_read_fails_closed(self):
        from unittest.mock import Mock
        fetch = Mock(side_effect=[[["key"],["1"]], [["key"],["1","data"]], [["key"],["1"],["2"]]])
        with self.assertRaisesRegex(RuntimeError, "MAIL_KEY_SNAPSHOT_DRIFT"):
            read_keyed_rows(fetch, "test", "N")

    def test_key_only_read_rechecks_and_does_not_fetch_payload(self):
        from unittest.mock import Mock
        rows = [["key"], ["1"], [], ["3"]]
        fetch = Mock(return_value=rows)
        self.assertEqual(read_keyed_rows(fetch,"test","A"),rows)
        self.assertEqual([call.args for call in fetch.call_args_list],[("test","A:A"),("test","A:A")])

    def test_empty_sheet_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, "MAIL_KEY_COLUMN_MISSING"):
            read_keyed_rows(lambda tab, area: [], "test", "N")


class InventoryQuotaTests(unittest.TestCase):
    def test_429_waits_for_quota_window_then_reads_same_range(self):
        from unittest.mock import Mock
        import mail_migration_inventory as inventory
        session=Mock()
        limited=Mock(status_code=429,headers={},ok=False)
        good=Mock(status_code=200,ok=True)
        good.json.return_value={"values":[["key"],["synthetic"]]}
        session.get.side_effect=[limited,good]
        with patch.object(inventory.time,"sleep") as sleep:
            self.assertEqual(inventory.fetch(session,"Test","A1:A2"),[["key"],["synthetic"]])
        self.assertEqual([c.args[0] for c in sleep.call_args_list],[2,65,2])
        self.assertEqual(session.get.call_count,2)
        self.assertEqual(session.get.call_args_list[0],session.get.call_args_list[1])
        session.post.assert_not_called()
        session.put.assert_not_called()

    def test_retry_after_bound_and_nonquota_errors_do_not_retry(self):
        from unittest.mock import Mock
        import mail_migration_inventory as inventory
        for status,headers,reason in ((429,{"Retry-After":"121"},"RETRY_AFTER_BOUND"),
                                      (429,{"Retry-After":"bad"},"RETRY_AFTER_INVALID"),
                                      (403,{},"HTTP_403"),(503,{},"HTTP_503")):
            session=Mock()
            session.get.return_value=Mock(status_code=status,headers=headers,ok=False)
            with patch.object(inventory.time,"sleep") as sleep:
                with self.assertRaisesRegex(inventory.InventoryReadError,reason):
                    inventory.fetch(session,"Test","A1:A2")
            session.get.assert_called_once()
            sleep.assert_called_once_with(2)

    def test_longer_server_cooldown_and_exhaustion(self):
        from unittest.mock import Mock
        import mail_migration_inventory as inventory
        session=Mock()
        session.get.return_value=Mock(status_code=429,headers={"Retry-After":"90"},ok=False)
        with patch.object(inventory.time,"sleep") as sleep:
            with self.assertRaisesRegex(inventory.InventoryReadError,"HTTP_429"):
                inventory.fetch(session,"Test","A1:A2")
        self.assertEqual(session.get.call_count,3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list],[2,90,2,90,2])

    def test_formula_read_keeps_render_option_and_rejects_other_options(self):
        from unittest.mock import Mock
        import mail_migration_inventory as inventory
        session=Mock()
        session.get.return_value=Mock(status_code=200,ok=True)
        session.get.return_value.json.return_value={"values":[["=synthetic"]]}
        with patch.object(inventory.time,"sleep"):
            self.assertEqual(inventory.fetch(session,"Test","W2:X2",value_render_option="FORMULA"),
                             [["=synthetic"]])
            self.assertTrue(session.get.call_args.args[0].endswith("?valueRenderOption=FORMULA"))
            with self.assertRaisesRegex(inventory.InventoryReadError,"RENDER_OPTION_INVALID"):
                inventory.fetch(session,"Test","A1:A2",value_render_option="OTHER")
        session.get.assert_called_once()

    def test_transport_exception_is_not_retried_or_exposed(self):
        from unittest.mock import Mock
        from requests.exceptions import ConnectionError
        import mail_migration_inventory as inventory
        session=Mock()
        session.get.side_effect=ConnectionError("private payload")
        with patch.object(inventory.time,"sleep"):
            with self.assertRaisesRegex(inventory.InventoryReadError,"^TRANSPORT_FAILED$"):
                inventory.fetch(session,"Test","A1:A2")
        session.get.assert_called_once()


class AuditMembershipDiagnosticsTests(unittest.TestCase):
    def test_membership_hold_reports_both_counts_without_simulation(self):
        import json
        import time
        row=tuple(["synthetic"]+[""]*17)
        before={"private-key-1":row,"private-key-2":row}
        target={"private-key-1":row,"private-key-3":row}
        with patch("canonical_reader_live_audit.preview") as preview_mock:
            repair,monitor,summary=compare_observed([],[],[],before,target,1.0,time.monotonic(),None)
        preview_mock.assert_not_called()
        self.assertEqual((summary["source_rows"],summary["adapter_rows"]), (2,2))
        self.assertEqual((summary["missing_keys"],summary["extra_keys"]), (1,1))
        self.assertEqual((repair["status"],monitor["status"],summary["status"]),("HOLD",)*3)
        self.assertFalse(repair["simulation_performed"])
        self.assertFalse(repair["apply_allowed"])
        self.assertFalse(summary["cutover_allowed"])
        self.assertNotIn("private-key",json.dumps([repair,monitor,summary]))

    def test_known_preview_error_holds_even_when_adapter_fields_match(self):
        import time
        row=tuple(["synthetic"]+[""]*17)
        before={"key":row}
        with patch("canonical_reader_live_audit.preview",side_effect=RuntimeError("PREVIEW_FORMULA_EXTENT")):
            repair,_,summary=compare_observed([],[],[],before,before,1.0,time.monotonic(),None)
        self.assertEqual(repair["reason"],"PREVIEW_FORMULA_EXTENT")
        self.assertEqual(summary["status"],"HOLD")
        self.assertFalse(repair["simulation_performed"])

    def test_only_known_static_diagnostics_exposed(self):
        for code in ("PREVIEW_KEY_MEMBERSHIP","CANONICAL_SCHEMA_MISMATCH","STAGING_CONTENT_DRIFT"):
            self.assertEqual(diagnostic_reason(RuntimeError(code)),code)
        self.assertEqual(diagnostic_reason(RuntimeError("private@example.invalid")),"RuntimeError")


class CanonicalDifferenceTests(unittest.TestCase):
    def test_exact_and_strip_only(self):
        self.assertEqual(classify_difference("same", "same"), "EXACT")
        self.assertEqual(classify_difference("  <id@example.org>\n", "<id@example.org>"),
                         "SOURCE_STRIP_ONLY")
        self.assertEqual(classify_difference("value", " value "), "EDGE_WHITESPACE_OTHER")

    def test_line_endings_and_header_unfold(self):
        self.assertEqual(classify_difference("a\r\nb", "a\nb"), "LINE_ENDINGS_ONLY")
        self.assertEqual(classify_difference("a\r\n b", "a b"), "HEADER_UNFOLD_ONLY")

    def test_content_and_identity_not_waived(self):
        self.assertEqual(classify_difference("<A@example.org>", "<a@example.org>"), "CASE_ONLY")
        self.assertEqual(classify_difference("a", ""), "TARGET_VALUE_MISSING")
        self.assertEqual(classify_difference("", "a"), "TARGET_VALUE_ADDED")
        self.assertEqual(classify_difference("a b", "ab"), "CONTENT_DIFFERENCE")

    def test_aggregate_counts_unique_rows(self):
        a = {"k1": (" a", "b"), "k2": ("x", "z")}
        b = {"k1": ("a", "B"), "k2": ("x", "")}
        fields, cats, affected, non_strip = difference_counts(a,b,["one","two"])
        self.assertEqual(dict(fields), {"one":1,"two":2})
        self.assertEqual(cats["one"]["SOURCE_STRIP_ONLY"], 1)
        self.assertEqual(cats["two"]["CASE_ONLY"], 1)
        self.assertEqual(cats["two"]["TARGET_VALUE_MISSING"], 1)
        self.assertEqual((affected, non_strip), (2,2))


class ThreadPreviewTests(unittest.TestCase):
    def fixtures(self):
        s = [""]*18
        s[0]="INBOX|7|9";s[1]=" <id@example.org> ";s[2]="9";s[3]="INBOX";s[4]="7"
        s[5]="2026-12-01";s[9]="Subject";s[16]=" <parent@example.org> ";s[17]="<ref@example.org>"
        t=[""]*27;t[0]="imap:"+s[0];t[1]="CSS Git Ingest";t[2]="2";t[4]="INBOX";t[5]="9";t[6]="7"
        t[7]=s[1].strip();t[8]=s[5];t[14]=s[9]
        return [adapter.src.COLS,s],[adapter.HEAD,t]

    def test_blank_fields_only_exact_source_value(self):
        s,t=self.fixtures()
        result, simulated=preview(s,t,adapter.src.COLS,adapter.HEAD,[[]])
        self.assertEqual(result["eligible_cells"],2)
        self.assertEqual(result["eligible_rows"],1)
        self.assertEqual(simulated[1][22:24],s[1][16:18])
        self.assertEqual(t[1][22:24],["",""])
        self.assertFalse(result["apply_allowed"])

    def test_existing_value_and_formula_not_overwritten(self):
        s,t=self.fixtures()
        t[1][22]="existing"
        result, simulated=preview(s,t,adapter.src.COLS,adapter.HEAD,[["existing",'=""']])
        self.assertEqual(result["eligible_cells"],0)
        self.assertEqual(result["blocked_cells"],1)
        self.assertEqual(simulated,t)

    def test_identity_mismatch_blocks_both_fields(self):
        s,t=self.fixtures()
        t[1][7]="<different@example.org>"
        result,_=preview(s,t,adapter.src.COLS,adapter.HEAD,[[]])
        self.assertEqual(result["blocked_reasons"],{"IDENTITY_UNVERIFIED":2})

    def test_duplicate_key_fails_closed(self):
        s,t=self.fixtures()
        with self.assertRaisesRegex(RuntimeError,"PREVIEW_TARGET_DUPLICATE"):
            preview(s,t+[t[1]],adapter.src.COLS,adapter.HEAD,[[]])

    def test_missing_key_fails_closed(self):
        s,t=self.fixtures()
        with self.assertRaisesRegex(RuntimeError,"PREVIEW_KEY_MEMBERSHIP"):
            preview(s,t[:1],adapter.src.COLS,adapter.HEAD,[])


class ThreadMonitorTests(unittest.TestCase):
    def test_missing_fields_hold_even_if_known_historical(self):
        report=thread_monitor({"references":{"TARGET_VALUE_MISSING":190},
                               "in_reply_to":{"TARGET_VALUE_MISSING":190}},0,0)
        self.assertEqual(report["status"],"HOLD")
        self.assertEqual(report["thread_missing_cells"],380)
        self.assertFalse(report["apply_allowed"])

    def test_strip_only_thread_monitor_pass_not_strict_parity(self):
        report=thread_monitor({"references":{"SOURCE_STRIP_ONLY":59}},0,0)
        self.assertEqual(report["status"],"PASS")
        self.assertEqual(report["thread_non_strip_cells"],0)

    def test_other_differences_and_key_drift_hold(self):
        self.assertEqual(thread_monitor({"references":{"CASE_ONLY":1}},0,0)
                         ["thread_other_difference_cells"],1)
        self.assertEqual(thread_monitor({},1,0)["status"],"HOLD")
        self.assertEqual(thread_monitor({},0,1)["status"],"HOLD")

    def test_writer_groups_same_and_audit_is_separate(self):
        from pathlib import Path
        import re
        workflows=Path(__file__).resolve().parents[2]/".github"/"workflows"
        names=("css-mail-readonly.yml","css-canonical-mail-shadow-load.yml",
               "css-mail-migration-inventory.yml")
        texts=[(workflows/name).read_text(encoding="utf-8") for name in names]
        groups=[re.search(r"^  group: (.+)$",text,re.M).group(1) for text in texts]
        # PR policy checks use a separate group; scheduled/manual production
        # still shares the canonical writer lock exactly.
        self.assertEqual(groups[0], "${{ github.event_name == 'pull_request' && format('css-qq-writer-policy-pr-{0}', github.event.pull_request.number) || 'css-qq-mail-readonly' }}")
        self.assertEqual(groups[1], "css-qq-mail-readonly")
        self.assertNotEqual(groups[1], groups[2])
        self.assertNotEqual(groups[0], groups[2])
        self.assertTrue(all("cancel-in-progress: false" in text for text in texts))
        self.assertIn("schedule:",texts[2])
        self.assertIn("workflow_dispatch:",texts[2])
        self.assertNotIn("\\n  push:",texts[2].replace("\\r",""))
        self.assertNotRegex(texts[2],r"(?m)^  push:")
        self.assertIn("run: python automation/css_mail/canonical_reader_live_audit.py",texts[2])
        self.assertNotIn("mail_shadow_load.py",texts[2])

if __name__=="__main__":unittest.main()
