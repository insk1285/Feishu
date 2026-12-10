"""Synthetic only: no mailbox or Sheets credentials."""
import unittest
import datetime as dt
from unittest.mock import Mock

from full_mailbox_coverage_audit import (mailbox_coverage, select_readonly,
    scoped_uid_counts, read_scoped_uids, audit_scopes, search_intersection_counts,
    header_observation, summarize_headers, unmatched_uids, control_keys,
    historical_control_uids, approval_local_audit)


class CoverageTests(unittest.TestCase):
    def probe(self, rows, counts=(b"2", b"2"), epochs=("7", "7"), status="OK",
              keys=None):
        im = Mock()
        im.select.side_effect = [("OK", [count]) for count in counts]
        im.uid.return_value = (status, rows)
        epoch = Mock(side_effect=epochs)
        result = mailbox_coverage(im, "INBOX", "INBOX",
                                  {"INBOX|7|1"} if keys is None else keys, epoch)
        self.assertTrue(all(c.kwargs == {"readonly": True}
                            for c in im.select.call_args_list))
        self.assertEqual(im.uid.call_count, 2)
        self.assertTrue(all(c.args == ("SEARCH", None, "ALL")
                            for c in im.uid.call_args_list))
        return result

    def test_exact_epoch_and_uid_membership(self):
        self.assertEqual(self.probe([b"1 2"]), {
            "folder": "INBOX", "imap_total": 2, "staging_covered": 1,
            "not_in_staging": 1, "uidvalidity_present": True})
        self.assertEqual(self.probe([b"1 2"], keys={"INBOX|8|1", "SENT|7|2"})
                         ["not_in_staging"], 2)

    def test_empty_mailbox_is_valid(self):
        self.assertEqual(self.probe([b""], counts=(b"0", b"0"))
                         ["imap_total"], 0)

    def test_malformed_or_incomplete_search_is_rejected(self):
        for rows in ([b"1", b"2"], [b"1 1"], [b"1 4294967296"],
                     [b"1 0"], [b"01 2"], [], [None]):
            with self.subTest(rows=rows), self.assertRaisesRegex(
                    ValueError, "SEARCH_UNAVAILABLE"):
                self.probe(rows)
        with self.assertRaisesRegex(ValueError, "SEARCH_UNAVAILABLE"):
            self.probe([b"1 2"], status="NO")
        with self.assertRaisesRegex(RuntimeError, "SEARCH_INCOMPLETE"):
            self.probe([b"1"])

    def test_epoch_or_count_changes_are_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "EPOCH_CHANGED"):
            self.probe([b"1 2"], epochs=("7", "8"))
        with self.assertRaisesRegex(RuntimeError, "COUNT_CHANGED"):
            self.probe([b"1 2"], counts=(b"2", b"3"))

    def test_same_count_uid_replacement_is_rejected(self):
        im = Mock()
        im.select.return_value = ("OK", [b"2"])
        im.uid.side_effect = [("OK", [b"1 2"]), ("OK", [b"1 3"])]
        with self.assertRaisesRegex(RuntimeError, "MAILBOX_UID_SET_CHANGED"):
            mailbox_coverage(im, "INBOX", "INBOX", set(), Mock(return_value="7"))
        self.assertEqual(im.uid.call_count, 2)

    def test_second_search_malformed_is_rejected(self):
        im = Mock()
        im.select.return_value = ("OK", [b"2"])
        im.uid.side_effect = [("OK", [b"1 2"]), ("OK", [b"1 1"])]
        with self.assertRaisesRegex(ValueError, "SEARCH_UNAVAILABLE"):
            mailbox_coverage(im, "INBOX", "INBOX", set(), Mock(return_value="7"))

    def test_select_count_and_epoch_fail_closed(self):
        for rows in ([b""], [b"01"], [b"1", b"2"], [None], [b"4294967296"]):
            im = Mock()
            im.select.return_value = ("OK", rows)
            epoch = Mock()
            with self.assertRaisesRegex(RuntimeError, "COUNT_UNVERIFIED"):
                select_readonly(im, "INBOX", epoch)
            epoch.assert_not_called()
        im = Mock()
        im.select.return_value = ("OK", [b"1"])
        with self.assertRaisesRegex(RuntimeError, "UIDVALIDITY_UNAVAILABLE"):
            select_readonly(im, "INBOX", Mock(side_effect=RuntimeError(
                "UIDVALIDITY_UNAVAILABLE")))
        im.uid.assert_not_called()


    def test_scoped_counts_are_exclusive_and_epoch_bound(self):
        counts = scoped_uid_counts({b"1", b"2", b"3"}, "INBOX", "7",
                                   {"INBOX|7|1", "INBOX|8|2"}, {"1", "2"})
        self.assertEqual(counts, {"imap_total": 3, "staging_exact": 1,
                                  "legacy_only_provisional": 1, "unmatched_both": 1})
        self.assertNotIn("INBOX|", str(counts))

    def test_scope_rejects_changed_or_outside_full_set(self):
        im = Mock()
        im.uid.side_effect = [("OK", [b"1"]), ("OK", [b"2"])]
        with self.assertRaisesRegex(RuntimeError, "SCOPED_UID_SET_CHANGED"):
            read_scoped_uids(im, {b"1", b"2"}, ("SINCE", "01-Jan-2026"))
        im.uid.side_effect = None
        im.uid.return_value = ("OK", [b"3"])
        with self.assertRaisesRegex(RuntimeError, "SCOPED_UID_NOT_IN_FULL_SET"):
            read_scoped_uids(im, {b"1", b"2"}, ("SINCE", "01-Jan-2026"))

    def test_scope_dates_friday_thursday_and_inbox_only(self):
        scopes = audit_scopes(dt.date(2026,12,4), "INBOX")
        self.assertEqual(scopes["internaldate_2026"],
                         ("SINCE","01-Jan-2026","BEFORE","01-Jan-2027"))
        self.assertEqual(scopes["current_week_approval_subject"][:4],
                         ("SINCE","04-Dec-2026","BEFORE","11-Dec-2026"))
        self.assertNotIn("current_week_approval_subject",
                         audit_scopes(dt.date(2026,12,7), "SENT"))

    def test_scoped_mailbox_observation_is_readonly(self):
        im = Mock()
        im.select.return_value = ("OK", [b"2"])
        im.uid.side_effect = [("OK",[b"1 2"]),("OK",[b"1 2"]),
                              ("OK",[b"2"]),("OK",[b"2"]),("OK",[b"1 2"])]
        result = mailbox_coverage(im, "INBOX", "INBOX", {"INBOX|7|1"},
                   Mock(return_value="7"), legacy_uids={"2"},
                   scopes={"internaldate_2026": ("SINCE","01-Jan-2026")})
        self.assertEqual(result["scopes"]["internaldate_2026"],
                         {"imap_total":1,"staging_exact":0,
                          "legacy_only_provisional":1,"unmatched_both":0})
        self.assertTrue(all(c.kwargs == {"readonly":True} for c in im.select.call_args_list))
        self.assertTrue(all(c.args[0]=="SEARCH" for c in im.uid.call_args_list))


    def test_independent_search_detects_combined_extra_and_missing(self):
        self.assertEqual(search_intersection_counts({b"1",b"3"}, {b"1",b"2"}, {b"1",b"2",b"3"}),
            {"combined":2,"independent_intersection":2,"combined_only":1,
             "intersection_only":1,"state":"SEARCH_CRITERIA_REVIEW"})

    def test_header_read_is_bound_and_kst_scoped(self):
        im = Mock()
        im.uid.return_value = ("OK", [(b'1 (UID 7 INTERNALDATE "04-Dec-2026 01:00:00 +0000" BODY[HEADER.FIELDS (DATE SUBJECT)] {99}',
            b"Date: Thu, 03 Dec 2026 16:00:00 +0000\r\nSubject: For Approval Quotation Alert\r\n\r\n"), b")"])
        start,end=dt.date(2026,12,4),dt.date(2026,12,11)
        self.assertEqual(header_observation(im,b"7",start,end),"SUBJECT_AND_BOTH_DATES_MATCH")
        self.assertEqual(header_observation(im,b"8",start,end),"FETCH_IDENTITY_REVIEW")
        self.assertIn("BODY.PEEK[HEADER.FIELDS",im.uid.call_args.args[2])
        self.assertNotIn("BODY.PEEK[]",im.uid.call_args.args[2])

    def test_header_scope_distinguishes_internaldate_and_header_date(self):
        im=Mock()
        im.uid.return_value=("OK",[(b'1 (UID 7 INTERNALDATE "04-Dec-2026 01:00:00 +0000"',
            b"Date: Thu, 03 Dec 2026 01:00:00 +0000\r\nSubject: For Approval Quotation Alert\r\n\r\n"),b")"])
        self.assertEqual(header_observation(im,b"7",dt.date(2026,12,4),dt.date(2026,12,11)),
                         "SUBJECT_INTERNALDATE_ONLY")

    def test_bounded_header_check_never_samples_as_complete(self):
        im=Mock()
        result=summarize_headers(im,{str(i).encode() for i in range(1,102)},dt.date(2026,12,4),dt.date(2026,12,11))
        self.assertEqual(result["state"],"HEADER_LIMIT_HOLD")
        self.assertEqual(result["checked"],0)
        im.uid.assert_not_called()
        self.assertEqual(unmatched_uids({b"1",b"2",b"3"},"INBOX","7",{"INBOX|7|1"},{"2"}),{b"3"})


    def test_small_header_failures_are_review_not_observed(self):
        import full_mailbox_coverage_audit as audit
        from unittest.mock import patch
        start,end=dt.date(2026,12,4),dt.date(2026,12,11)
        for state in ("FETCH_UNAVAILABLE","FETCH_IDENTITY_REVIEW",
                      "HEADER_MISSING_OR_DUPLICATE","HEADER_DATE_UNVERIFIED"):
            with self.subTest(state=state):
                with patch.object(audit,"header_observation",side_effect=["SUBJECT_NOT_MATCHED",state]):
                    result=audit.summarize_week_headers(Mock(),{b"1",b"2"},start,end)
                self.assertEqual(result["state"],"HEADER_REVIEW")
                self.assertEqual(result["checked"],2)
                self.assertEqual(sum(result["counts"].values()),2)

    def test_week_headers_use_exact_bounded_peek_batches(self):
        import full_mailbox_coverage_audit as audit
        start, end = dt.date(2026,12,4), dt.date(2026,12,11)
        uids = {str(i).encode() for i in range(1,145)}
        def fetch(op, uid_set, fields):
            self.assertEqual((op,fields), ("FETCH",audit.HEADER_FETCH))
            selected = uid_set.split(b",")
            self.assertLessEqual(len(selected),25)
            return "OK", [(b'1 (UID '+u+b' INTERNALDATE "04-Dec-2026 01:00:00 +0000"',
                           b'Date: Fri, 04 Dec 2026 01:00:00 +0000\r\nSubject: hello\r\n\r\n')
                          for u in reversed(selected)]+[b")"]
        im = Mock()
        im.uid.side_effect = fetch
        result = audit.summarize_week_headers(im,uids,start,end)
        self.assertEqual((result["checked"],result["counts"],im.uid.call_count),
                         (144,{"SUBJECT_NOT_MATCHED":144},6))
        for problem in ("missing","duplicate","foreign"):
            def bad(*args):
                status,rows=fetch(*args)
                if problem=="missing": del rows[0]
                elif problem=="duplicate": rows.insert(0,rows[0])
                else: rows[0]=(b'1 (UID 999999 INTERNALDATE "x"',b"")
                return status,rows
            im.uid.side_effect=bad
            with self.assertRaisesRegex(RuntimeError,"WEEK_HEADER_BATCH_"):
                audit.summarize_week_headers(im,uids,start,end)
        im.reset_mock()
        result=audit.summarize_week_headers(im,{str(i).encode() for i in range(1,514)},start,end)
        self.assertEqual((result["state"],result["checked"]),("HEADER_LIMIT_HOLD",0))
        im.uid.assert_not_called()

    def test_controls_are_bound_to_exact_staging_keys(self):
        keys=[["ingest_key"],["INBOX|7|1"],["INBOX|7|2"],["INBOX|8|3"]]
        subjects=[["subject"],["For Approval Quotation Alert"],["ordinary"],["For Approval Quotation Alert"]]
        expected={r[0] for r in keys[1:]}
        positive=control_keys(keys,subjects,expected)
        self.assertEqual(historical_control_uids({b"1",b"2",b"3"},"INBOX","7",positive,set()),{b"1"})
        with self.assertRaisesRegex(RuntimeError,"CONTROL_SOURCE_KEYS_CHANGED"):
            control_keys(keys,subjects,{"INBOX|7|1"})

    def test_local_filter_uses_full_date_set_not_server_subject(self):
        from unittest.mock import patch
        im=Mock()
        local={"candidates":2,"checked":2,"state":"OBSERVED","counts":{"SUBJECT_NOT_MATCHED":1,"SUBJECT_AND_BOTH_DATES_MATCH":1}}
        control={"candidates":1,"checked":1,"state":"OBSERVED","counts":{"SUBJECT_OUTSIDE_WEEK":1}}
        with patch("full_mailbox_coverage_audit.summarize_headers",side_effect=[local,control]) as summary:
            result=approval_local_audit(im,{b"1",b"2"},{b"1"},{b"1",b"3"},{b"1",b"2"},dt.date(2026,12,4),dt.date(2026,12,11),{b"3"})
        self.assertEqual(summary.call_args_list[0].args[1],{b"1",b"2"})
        self.assertEqual(result["negative_control_hits_in_window"],2)
        self.assertEqual(result["historical_positive_matched"],1)
        self.assertEqual(result["approval_events_certified"],0)
        self.assertEqual(result["server_subject_search_state"],"NEGATIVE_CONTROL_MATCH_REVIEW")

    def test_server_search_control_state_never_promotes_approval(self):
        from unittest.mock import patch
        local={"candidates":1,"checked":1,"state":"OBSERVED","counts":{"SUBJECT_NOT_MATCHED":1}}
        positive={"candidates":1,"checked":1,"state":"OBSERVED","counts":{"SUBJECT_OUTSIDE_WEEK":1}}
        empty={"candidates":0,"checked":0,"state":"OBSERVED","counts":{}}
        for controls,subjects,negative,control,expected in (
            ({b"3"},{b"3"},set(),positive,"CONTROLS_OBSERVED_NOT_CERTIFIED"),
            ({b"3"},set(),set(),positive,"POSITIVE_CONTROL_UNVERIFIED"),
            (set(),set(),set(),empty,"POSITIVE_CONTROL_UNVERIFIED"),
            ({b"3"},{b"3"},{b"9"},positive,"NEGATIVE_CONTROL_MATCH_REVIEW"),
        ):
            with self.subTest(expected=expected):
                with patch("full_mailbox_coverage_audit.summarize_headers",side_effect=[local,control]):
                    result=approval_local_audit(Mock(),{b"1"},set(),subjects,negative,
                        dt.date(2026,12,4),dt.date(2026,12,11),controls)
                self.assertEqual(result["server_subject_search_state"],expected)
                self.assertEqual(result["approval_events_certified"],0)


if __name__ == "__main__":
    unittest.main()
