#!/usr/bin/env python3
"""Regression tests for privacy-safe root-cause counts and conservative candidates."""
import unittest
import datetime as dt
from zoneinfo import ZoneInfo

import mail_identity_gap_audit as audit
from mail_identity_2026 import build_index, decorate

NOW=dt.datetime(2026,11,5,21,0,tzinfo=ZoneInfo("Asia/Seoul"))


def rows():
    idx=build_index({
        "contacts":[{"Email":"someone@univ.example","First Name":"가나",
                     "Last Name":"","Account Name":"기관"}],
        "leads":[],
        "quotes":[],
        "projects":[{"project_id":"AMEA2026042239",
                     "h_project_numbers":"H209SC26065705",
                     "institution":"기관","customer_name":"가나"}],
    })
    def item(key,subject,from_addr,body="",date="2026-02-06T10:00:00+09:00",
             message_id="",in_reply_to=""):
        return {"Mail Key":key,"Subject":subject,
                "From":from_addr,"To":"sales@novogene.com",
                "Direction":"INBOUND","Received At":date,
                "Body Excerpt":body,"Message ID":message_id,
                "In Reply To":in_reply_to}
    source=[
        item("a"*64,"Sample QC AMEA2026042239","someone@univ.example",
             message_id="<known@example.org>"),
        item("b"*64,"Hello","unknown@example.org","Need help AMEA2026042239",
             in_reply_to="<known@example.org>"),
        item("c"*64,"Report results (Contacts)","internal@novogene.com"),
        item("d"*64,"2025 email","unknown@example.org",date="2025-12-31T23:00:00+09:00"),
    ]
    return idx,[{"record_id":"rec_"+str(i),"fields":s} for i,s in enumerate(source)]


class GapTests(unittest.TestCase):
    def test_counts_body_and_thread_cannot_auto_link(self):
        idx,source=rows()
        src=audit.messages(source,idx,NOW)
        self.assertEqual(len(src),3)
        metrics=audit.summarize(src,idx)
        self.assertEqual(metrics["TOTAL_2026"],3)
        self.assertEqual(metrics["STATE_UNMATCHED"],2)
        self.assertEqual(metrics["UNMATCHED_BODY_ONLY_PROJECT_CANDIDATE"],1)
        self.assertEqual(metrics["UNMATCHED_BODY_ONLY_ONE_PROJECT_CANDIDATE"],1)
        self.assertEqual(metrics["UNMATCHED_EXACT_PARENT_PROJECT_CANDIDATE"],1)
        candidate=next(r for m,r in src if m["Mail Key"]=="b"*64)
        self.assertEqual(candidate["Project ID"],"")
        self.assertEqual(candidate["Relationship Status"],"UNMATCHED")

    def test_triage_is_exclusive_for_overlapping_parent_and_body_hints(self):
        idx, source=rows()
        metrics=audit.summarize(audit.messages(source,idx,NOW),idx)
        self.assertEqual(metrics["UNMATCHED_TRIAGE_PARENT_REVIEW"],1)
        self.assertEqual(metrics["UNMATCHED_TRIAGE_NO_STRONG_HINT"],1)
        self.assertNotIn("UNMATCHED_TRIAGE_BODY_ONE_PROJECT_REVIEW",metrics)
        self.assertEqual(sum(v for k,v in metrics.items()
                             if k.startswith("UNMATCHED_TRIAGE_")),metrics["STATE_UNMATCHED"])

    def test_review_counts_use_fixed_labels_and_do_not_expose_evidence(self):
        idx,source=rows()
        src=audit.messages(source,idx,NOW)
        mail,relation=src[1]
        relation=dict(relation, **{"Relationship Status":"REVIEW",
            "Mail Role":"private-role", "Contact Link":"LEAD_EMAIL_CANDIDATE",
            "Project Link":"PROJECT_ID_UNMATCHED",
            "Evidence":"CSS_WITHOUT_EXACT_PROJECT, private-evidence"})
        metrics=audit.summarize([(mail,relation)],idx)
        self.assertEqual(metrics["REVIEW_ROLE_OTHER"],1)
        self.assertEqual(metrics["REVIEW_CONTACT_LEAD_EMAIL_CANDIDATE"],1)
        self.assertEqual(metrics["REVIEW_PROJECT_PROJECT_ID_UNMATCHED"],1)
        self.assertEqual(metrics["REVIEW_REASON_CSS_WITHOUT_EXACT_PROJECT"],1)
        self.assertFalse(any("private" in k for k in metrics))
        self.assertNotIn("STATE_LINKED",metrics)

    def test_parent_cross_evidence_conservative_and_exclusive(self):
        idx,source=rows()
        parent=dict(source[0]["fields"])
        child=dict(source[1]["fields"], **{"Received At":"2026-02-07T10:00:00+09:00",
                                            "From":"someone@univ.example"})
        rel=decorate(parent,idx,NOW)
        self.assertEqual(audit.parent_cross_evidence(child,parent,rel,idx),
                         "THREE_CHECKS_REVIEW_ONLY")
        self.assertEqual(audit.parent_cross_evidence(dict(child, **{"Received At":parent["Received At"]}),parent,rel,idx),
                         "TIME_UNVERIFIED")
        self.assertEqual(audit.parent_cross_evidence(dict(child, **{"From":"unknown@example.org"}),parent,rel,idx),
                         "EXTERNAL_PARTICIPANT_UNVERIFIED")
        self.assertEqual(audit.parent_cross_evidence(dict(child, **{"Body Excerpt":""}),parent,rel,idx),
                         "BODY_PROJECT_ABSENT")
        self.assertEqual(audit.parent_cross_evidence(dict(child, **{"Body Excerpt":"AMEA2026042239 AMEA2026049999"}),parent,rel,idx),
                         "BODY_PROJECT_CONFLICT_OR_UNKNOWN")
        original=audit.messages(source,idx,NOW)
        metrics=audit.summarize(original,idx)
        self.assertEqual(metrics["UNMATCHED_PARENT_CROSS_TIME_UNVERIFIED"],1)
        self.assertEqual(sum(v for k,v in metrics.items() if k.startswith("UNMATCHED_PARENT_CROSS_")),
                         metrics["UNMATCHED_EXACT_PARENT_PROJECT_CANDIDATE"])

    def test_exact_project_review_partition_preserves_conflict(self):
        idx,source=rows()
        mail,relation=audit.messages(source,idx,NOW)[0]
        relation=dict(relation, **{"Relationship Status":"REVIEW",
            "Evidence":"CONTACT_PROJECT_ACCOUNT_CONFLICT, CONFLICTING_CONVERTED_LEAD_IDS"})
        metrics=audit.summarize([(mail,relation)],idx)
        self.assertEqual(metrics["REVIEW_EXACT_PROJECT_TOTAL"],1)
        self.assertEqual(metrics["REVIEW_EXACT_PROJECT_TRIAGE_CONTACT_PROJECT_ACCOUNT_CONFLICT"],1)
        self.assertEqual(sum(v for k,v in metrics.items() if k.startswith("REVIEW_EXACT_PROJECT_TRIAGE_")),1)
        self.assertEqual(metrics["REVIEW_REASON_CONFLICTING_CONVERTED_LEAD_IDS"],1)
        self.assertNotIn("STATE_LINKED",metrics)

    def test_body_cross_evidence_all_tokens_and_exact_contact(self):
        idx,source=rows()
        mail=dict(source[1]["fields"])
        self.assertEqual(audit.body_cross_evidence(mail,idx),"EXACT_PARTICIPANT_UNVERIFIED")
        self.assertEqual(audit.body_cross_evidence(dict(mail, **{"Body Excerpt":"AMEA2026042239 AMEA2026049999"}),idx),
                         "TOKEN_UNRESOLVED_OR_AMBIGUOUS")
        # Synthetic reference with explicitly known contact representation.
        project=idx["projects"]["AMEA2026042239"][0]
        contact={"name":project["customer_name"],"account":project["institution"]}
        idx["contacts"]["someone@univ.example"]=[contact]
        mail["From"]="someone@univ.example"
        self.assertEqual(audit.body_cross_evidence(mail,idx),"BODY_CONTACT_PROJECT_REVIEW_ONLY")
        idx["contacts"]["someone@univ.example"].append(dict(contact))
        self.assertEqual(audit.body_cross_evidence(mail,idx),"EXACT_PARTICIPANT_UNVERIFIED")
        self.assertEqual(audit.body_cross_evidence(dict(mail, **{"Body Excerpt":""}),idx),"NO_BODY_TOKEN")

    def test_duplicate_mail_key_fails(self):
        idx,rs=rows()
        with self.assertRaisesRegex(Exception,"AUDIT_BAD_OR_DUPLICATE_MAIL_KEY"):
            audit.messages([rs[0],rs[0]],idx,NOW)

    def test_generic_css_not_contact(self):
        idx,_=rows()
        src={"Mail Key":"1"*64,"Subject":"Sample QC AMEA2026042239",
             "From":"css@novogene-amea.com","Direction":"INBOUND",
             "Received At":"2026-11-03T10:00:00+09:00"}
        r=decorate(src,idx,NOW)
        self.assertEqual(r["Project Link"],"PROJECT_ID_EXACT")
        self.assertNotEqual(r["Contact Link"],"EMAIL_EXACT_CONTACT")


if __name__=="__main__":
    unittest.main()
