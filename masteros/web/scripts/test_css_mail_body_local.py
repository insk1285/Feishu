#!/usr/bin/env python3
"""Pure unit tests: the local viewer reads one cached, verified UID, not arbitrary mail."""
import pathlib
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parent))
import css_mail_local as m

KEY="INBOX|177|901"
UID="inbox:901"
def provider(session,book,tab,area):
    if tab==m.QUEUE and area=="K1:O2000":
        return [["Mail UID","Last Possible Outbound (KST)","To","Cc","Canonical Ingest Key"],
                [UID,"","other@novogene.com","taehoon.kim@novogene.com",KEY]]
    if tab=="CSS Mail Inbox Raw" and area=="A:A":
        return [["Mail UID"],[UID]]
    if tab=="CSS Mail Inbox Raw" and area=="A2:V2":
        return [[UID,"",KEY]+[""]*6+["원본 본문 <html> literal, do not render HTML"]+[""]*11+["WEB_REVIEW_CACHE"]]
    raise AssertionError("Unexpected source "+tab+" "+area)

class BodyTests(unittest.TestCase):
    def test_body_matches_exact_queue_uid_and_reads_one_cached_row(self):
        with patch.object(m,"fetch",side_effect=provider):
            result=m.read_mail_body(object(),KEY,UID)
        self.assertEqual(result["status"],"PASS")
        self.assertEqual(result["uid"],UID)
        self.assertIn("<html>",result["body"])
        self.assertEqual(result["bodyStatus"],"WEB_REVIEW_CACHE")
    def test_uid_reuse_or_missing_canonical_key_is_rejected(self):
        for key in ("INBOX|178|901",""):
            def changed(session,book,tab,area):
                rows=provider(session,book,tab,area)
                if area=="A2:V2":
                    rows[0][2]=key
                return rows
            with patch.object(m,"fetch",side_effect=changed):
                with self.assertRaisesRegex(ValueError,"MAIL_BODY_CANONICAL_KEY_MISMATCH"):
                    m.read_mail_body(object(),KEY,UID)

    def test_duplicate_uid_after_old_fixed_limit_is_rejected(self):
        def duplicate(session,book,tab,area):
            if area=="A:A":
                return [["Mail UID"],[UID]]+[[]]*10000+[[UID]]
            return provider(session,book,tab,area)
        with patch.object(m,"fetch",side_effect=duplicate):
            with self.assertRaisesRegex(ValueError,"MAIL_BODY_DUPLICATE_UID"):
                m.read_mail_body(object(),KEY,UID)

    def test_batch_reuses_queue_and_index_and_limits_body(self):
        calls=[]
        def counted(session,book,tab,area):
            calls.append(area)
            return provider(session,book,tab,area)
        row=provider(None,m.SFDC,"CSS Mail Inbox Raw","A2:V2")[0]
        row[9]="x"*13000
        with patch.object(m,"fetch",side_effect=counted),patch.object(m,"fetch_body_batch",return_value={2:[row]}) as batch:
            result=m.read_mail_body_candidates(object(),[{"key":KEY,"uid":UID}])
        self.assertEqual(calls,["K1:O2000","A:A"])
        self.assertEqual(batch.call_count,1)
        self.assertEqual(len(result["items"][0]["body"]),12000)
        self.assertTrue(result["items"][0]["bodyTruncated"])
        self.assertTrue(result["items"][0]["bodyIdentityVerified"])

    def test_batch_mismatch_never_exposes_body(self):
        row=provider(None,m.SFDC,"CSS Mail Inbox Raw","A2:V2")[0]
        row[2]="INBOX|178|901"
        with patch.object(m,"fetch",side_effect=provider),patch.object(m,"fetch_body_batch",return_value={2:[row]}):
            result=m.read_mail_body_candidates(object(),[{"key":KEY,"uid":UID}])
        item=result["items"][0]
        self.assertEqual(item["bodyStatus"],"BODY_IDENTITY_UNVERIFIED")
        self.assertFalse(item["bodyIdentityVerified"])
        self.assertEqual(item["body"],"")

    def test_batch_rejects_duplicate_and_oversized_requests(self):
        item={"key":KEY,"uid":UID}
        for items in ([],[item,item],[{"key":f"INBOX|177|{i}","uid":f"inbox:{i}"} for i in range(11)]):
            with self.assertRaises(ValueError):
                m.validate_request({"mode":"body_candidates","items":items})

    def test_batch_response_two_rows_verified_in_one_get(self):
        from unittest.mock import Mock
        from urllib.parse import urlparse,parse_qs
        session=Mock()
        ranges=["'CSS Mail Inbox Raw'!A2:V2","'CSS Mail Inbox Raw'!A8:V8"]
        session.get.return_value.json.return_value={"valueRanges":[
            {"range":ranges[0],"values":[["inbox:901"]]},
            {"range":ranges[1],"values":[["inbox:902"]]}]}
        self.assertEqual(m.fetch_body_batch(session,[2,8]),{2:[["inbox:901"]],8:[["inbox:902"]]})
        session.get.assert_called_once()
        self.assertEqual(parse_qs(urlparse(session.get.call_args.args[0]).query)["ranges"],ranges)

    def test_batch_response_wrong_range_rejected(self):
        from unittest.mock import Mock
        session=Mock()
        session.get.return_value.json.return_value={"valueRanges":[{"range":"'CSS Mail Inbox Raw'!A3:V3","values":[[]]}]}
        with self.assertRaisesRegex(ValueError,"BODY_BATCH_RESPONSE_RANGE"):
            m.fetch_body_batch(session,[2])
        self.assertEqual(session.get.call_count,1)

    def test_arbitrary_mail_uid_rejected(self):
        with self.assertRaisesRegex(ValueError,"MAIL_BODY_ID_INVALID"):
            m.read_mail_body(object(),KEY,"sent:901")
        with patch.object(m,"fetch",side_effect=provider):
            with self.assertRaisesRegex(ValueError,"MAIL_BODY_QUEUE_UID_CHANGED"):
                m.read_mail_body(object(),"INBOX|177|902",UID)
    def test_missing_cache_returns_explicit_empty_reason(self):
        def unavailable(session,book,tab,area):
            if tab==m.QUEUE:return provider(session,book,tab,area)
            return [["Mail UID"]]
        with patch.object(m,"fetch",side_effect=unavailable):
            result=m.read_mail_body(object(),KEY,UID)
        self.assertEqual(result["bodyStatus"],"NOT_CACHED")
        self.assertFalse(result["body"])
    def test_body_request_is_read_only_and_bounded(self):
        m.validate_request({"mode":"body","uid":UID,"key":KEY})
        for arg in [
            {"mode":"body","uid":"inbox:abc","key":KEY},
            {"mode":"body","uid":UID,"key":"evil\nurl"},
            {"mode":"body","uid":UID,"key":KEY,"action":"SKIP_MAIL"},
        ]:
            with self.assertRaises(ValueError):
                m.validate_request(arg)

if __name__=="__main__":unittest.main()
