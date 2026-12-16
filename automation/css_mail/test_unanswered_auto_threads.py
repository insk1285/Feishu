import datetime as dt
import unittest

import unanswered_auto as ua


def mail(direction, at, subject, frm, to, mid="", irt="", refs=""):
    return {"direction": direction, "received_at": at, "subject": subject, "from_email": frm,
            "recipient_to": to, "cc": "", "message_id": mid, "in_reply_to": irt, "references": refs,
            "ingest_key": mid or subject, "imap_uid": mid or subject}


class ThreadReplyTests(unittest.TestCase):
    def setUp(self):
        now = dt.datetime.now(dt.timezone.utc)
        self.t_in = (now - dt.timedelta(days=5)).isoformat()
        self.t_out = (now - dt.timedelta(days=4)).isoformat()
        self.inbound = mail("INBOUND", self.t_in, "샘플 문의", "prof@uni.ac.kr", "me@novogene-amea.com",
                            mid="<a1@uni.ac.kr>")

    def run_case(self, outbound):
        return ua.candidates([self.inbound] + outbound, [], [])

    def test_unreplied_stays(self):
        self.assertEqual(len(self.run_case([])), 1)

    def test_same_subject_reply_still_matches(self):
        out = mail("OUTBOUND", self.t_out, "RE: 샘플 문의", "me@novogene-amea.com", "prof@uni.ac.kr")
        self.assertEqual(self.run_case([out]), [])

    def test_reply_with_changed_subject_matches_by_header(self):
        out = mail("OUTBOUND", self.t_out, "견적서 송부드립니다", "me@novogene-amea.com", "prof@uni.ac.kr",
                   mid="<b1@novogene>", irt="<a1@uni.ac.kr>", refs="<a1@uni.ac.kr>")
        self.assertEqual(self.run_case([out]), [])
        self.assertEqual(ua.candidates.last_stats.get("THREAD_HEADER_REPLIED"), 1)

    def test_header_reply_before_inbound_does_not_count(self):
        early = (dt.datetime.fromisoformat(self.t_in) - dt.timedelta(days=1)).isoformat()
        out = mail("OUTBOUND", early, "다른 제목", "me@novogene-amea.com", "prof@uni.ac.kr",
                   irt="<a1@uni.ac.kr>")
        self.assertEqual(len(self.run_case([out])), 1)

    def test_any_colleague_reply_counts(self):
        out = mail("INBOUND", self.t_out, "RE: 샘플 문의", "pm.kim@novogene.com", "prof@uni.ac.kr")
        out["cc"] = "me@novogene-amea.com"
        self.assertEqual(self.run_case([out]), [])

    def test_system_sender_is_not_a_reply(self):
        out = mail("INBOUND", self.t_out, "RE: 샘플 문의", "css@novogene-amea.com", "prof@uni.ac.kr")
        self.assertEqual(len(self.run_case([out])), 1)

    def test_unrelated_thread_does_not_count(self):
        out = mail("OUTBOUND", self.t_out, "다른 제목", "me@novogene-amea.com", "prof@uni.ac.kr",
                   irt="<zzz@other>")
        self.assertEqual(len(self.run_case([out])), 1)


if __name__ == "__main__":
    unittest.main()
