"""Offline tests: ledger → per-target mail status → Notion row changes (no network, synthetic data)."""
import datetime as dt
import io
import os
import sys
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import target_logic as tl  # noqa: E402
from test_notion_store import FakeNotion  # noqa: E402
import notion_store as N  # noqa: E402

OWN = "css@example.com"
NOW = dt.datetime.now(tl.KST).replace(microsecond=0)


def ago(days):
    return (NOW - dt.timedelta(days=days)).isoformat()


def row(mid, direction, days, frm, to, subject="Quote", cc="", table="CSS Git Ingest", amea="", h="", sam=""):
    r = dict.fromkeys(tl.LEDGER_HEAD, "")
    r.update(canonical_key="imap:" + mid, source_table=table, message_id=mid, direction=direction,
             received_at=ago(days), from_email=frm, recipient_to=to, cc=cc, subject=subject, amea_numbers=amea,
             h_project_numbers=h, sam_numbers=sam)
    return [r[k] for k in tl.LEDGER_HEAD]


LEDGER = [tl.LEDGER_HEAD,
          row("<1>", "OUTBOUND", 20, OWN, "Kim <kim@lab.org>"),
          row("<1>", "OUTBOUND", 20, OWN, "kim@lab.org", table="Legacy"),          # duplicate (legacy copy)
          row("<2>", "INBOUND", 5, "kim@lab.org", OWN, "Re: Quote"),
          row("<3>", "OUTBOUND", 10, OWN, "x@other.org", cc="lee@lab.org"),       # cc counts as sent
          row("<4>", "INBOUND", 3, "park@new.org", OWN),                          # never sent to park
          row("<5>", "INBOUND", 2, "jiin@example.com", OWN, cc="choi@client.org"),  # delegate → our outbound
          row("<6>", "NOTE", 1, OWN, "kim@lab.org")]                              # ignored direction


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.idx = tl.MailIndex(tl.ledger_messages(LEDGER, ["jiin@example.com"]), {OWN})

    def test_schema_guard(self):
        with self.assertRaises(RuntimeError):
            tl.ledger_messages([["wrong"]])

    def test_reply_needed_after_customer_wrote_back(self):
        s = self.idx.status("kim@lab.org")
        self.assertEqual((s["status"], s["sent_count"], s["recv_count"], s["replied_after_send"]),
                         ("reply_needed", 1, 1, True))

    def test_cc_and_domain_targets(self):
        self.assertEqual(self.idx.status("lee@lab.org")["status"], "sent")
        d = self.idx.status("@lab.org")
        self.assertEqual((d["sent_count"], d["recv_count"]), (2, 1))

    def test_old_last_mail_is_stale_not_reply_needed(self):
        idx = tl.MailIndex(tl.ledger_messages([tl.LEDGER_HEAD,
            row("<o1>", "OUTBOUND", 200, OWN, "old@lab.org"), row("<o2>", "INBOUND", 31, "old@lab.org", OWN),
            row("<n1>", "OUTBOUND", 200, OWN, "new@lab.org"), row("<n2>", "INBOUND", 29, "new@lab.org", OWN)]), {OWN})
        self.assertEqual(idx.status("old@lab.org")["status"], "stale_received")
        self.assertEqual(idx.status("new@lab.org")["status"], "reply_needed")
        self.assertEqual(tl.MAIL_STATUS["stale_received"], "오래된 수신")
        self.assertEqual(tl.MAIL_STATUS, N.MAIL_STATUS)

    def test_default_delegate_reply_counts_as_ours(self):
        idx = tl.MailIndex(tl.ledger_messages([tl.LEDGER_HEAD,
            row("<d1>", "INBOUND", 5, "kim@lab.org", OWN),
            row("<d2>", "INBOUND", 4, tl.DEFAULT_DELEGATES[0], OWN, cc="kim@lab.org")], tl.DEFAULT_DELEGATES), {OWN})
        self.assertEqual(idx.status("kim@lab.org")["status"], "sent")

    def test_any_colleague_reply_counts_as_ours(self):
        idx = tl.MailIndex(tl.ledger_messages([tl.LEDGER_HEAD,
            row("<c1>", "INBOUND", 5, "kim@lab.org", OWN),
            row("<c2>", "INBOUND", 4, "pm.lee@novogene.com", "kim@lab.org", cc=OWN),
            row("<c3>", "INBOUND", 5, "park@lab.org", OWN),
            row("<c4>", "INBOUND", 4, "css@novogene-amea.com", "park@lab.org")]), {OWN})
        self.assertEqual(idx.status("kim@lab.org")["sent_count"], 1)
        self.assertEqual(idx.status("park@lab.org")["sent_count"], 0)  # system sender is not a reply

    def test_never_sent_and_delegate(self):
        self.assertEqual(self.idx.status("unknown@example.org")["status"], "never_sent")
        incoming = self.idx.status("park@new.org")
        self.assertEqual(incoming["status"], "first_inquiry")
        want = tl.desired_fields("Target", incoming, None)
        self.assertEqual(want["메일 상태"], "최초 문의")
        self.assertNotIn("상태", want)
        self.assertEqual((want["보낸 횟수"], want["받은 횟수"]), (0, 1))
        self.assertEqual(self.idx.status("choi@client.org")["sent_count"], 1)
        self.assertEqual(self.idx.status(OWN)["sent_count"], 0)  # own address never a target match

    def test_normalize_target(self):
        self.assertEqual(tl.normalize_target(" Kim@Lab.org "), "kim@lab.org")
        self.assertEqual(tl.normalize_target("lab.org"), "@lab.org")
        self.assertIsNone(tl.normalize_target("홍길동"))


class RowUpdateTests(unittest.TestCase):
    def test_unanswered_summary(self):
        idx = tl.unanswered_index([
            {"waiting_days": "12일", "from_email": "kim@lab.org", "subject": "old"},
            {"waiting_days": "3일", "from_email": "kim@lab.org", "subject": "new"},
            {"waiting_days": "40일", "from_email": "kim@lab.org", "subject": "x", "exclude": "TRUE"}])
        self.assertEqual(idx["kim@lab.org"], {"count": 2, "max_days": 12, "latest_subject": "new", "_min_days": 3})
        self.assertEqual(idx["@lab.org"]["count"], 2)

    def test_state_steps_up_only(self):
        sent = {"status": "sent", "sent_count": 1, "recv_count": 0, "last_sent_ms": 1, "last_recv_ms": None,
                "replied_after_send": False}
        replied = dict(sent, status="reply_needed", replied_after_send=True)
        self.assertEqual(tl.desired_fields("Target", sent, None)["상태"], "연락함")
        self.assertEqual(tl.desired_fields("연락함", replied, None)["상태"], "회신함")
        for state in ("후보", "회신함", "고객"):
            self.assertNotIn("상태", tl.desired_fields(state, replied, None))
        self.assertNotIn("상태", tl.desired_fields("Target", sent, None, auto_state=False))

    def test_changes_ignore_equal_values(self):
        cur = {"보낸 횟수": 2, "마지막 발송": 1797222360000, "미회신 최근 제목": None, "메일 상태": "보낸 적 있음"}
        want = {"보낸 횟수": 2, "마지막 발송": 1797222365000, "미회신 최근 제목": "", "메일 상태": "답장 필요"}
        self.assertEqual(tl.changes(cur, want), {"메일 상태": "답장 필요"})


class CustomerLinkTests(unittest.TestCase):
    P = {"AMEA0000001-1": "p1", "AMEA0000001-2": "p2", "AMEA0000002": "p3", "AMEA0000009": "p9"}

    def index(self, *rows):
        return tl.ProjectIndex(tl.ledger_messages([tl.LEDGER_HEAD, *rows]), {OWN})

    def test_exact_outside_party_and_sub_projects(self):
        idx = self.index(
            row("<a>", "OUTBOUND", 9, OWN, "kim@lab.org", cc="boss@example.com, sales@example.com",
                subject="Quotation AMEA0000001"),                                     # bare → all sub-projects
            row("<b>", "INBOUND", 8, "lee@lab.org", OWN, subject="Re: data", amea="AMEA0000002"),
            row("<c>", "OUTBOUND", 7, OWN, "park@x.org", subject="Statement",
                amea="AMEA0000002;AMEA0000003;AMEA0000004;AMEA0000005"),             # lists too many projects
            row("<d>", "OUTBOUND", 6, OWN, ", ".join(f"u{i}@m.org" for i in range(11)), subject="AMEA0000009"),
        )
        self.assertEqual(idx.projects("kim@lab.org", self.P), {"p1", "p2"})
        self.assertEqual(idx.projects("lee@lab.org", self.P), {"p3"})
        self.assertEqual(idx.projects("park@x.org", self.P), set())
        self.assertEqual(idx.projects("u1@m.org", self.P), set())                    # mass mail
        self.assertEqual(idx.projects("sales@example.com", self.P), set())            # our own domain
        self.assertEqual(idx.projects("@lab.org", self.P), set())                     # never by domain
        sub = self.index(row("<e>", "OUTBOUND", 5, OWN, "kim@lab.org", amea="AMEA0000001-2"))
        self.assertEqual(sub.projects("kim@lab.org", self.P), {"p2"})

    def test_production_numbers_mark_past_customers(self):
        idx = self.index(
            row("<p1>", "OUTBOUND", 900, OWN, "old@lab.org", subject="Re: Sample QC results- SAM20240910022 - H209SC24090660"),
            row("<p2>", "INBOUND", 800, "old@lab.org", OWN, h="H209SC24110001", sam="SAM20241101001"),
            row("<p3>", "OUTBOUND", 10, OWN, "quote@lab.org", subject="Quotation AMEA2026000001"),   # quote only
            row("<p4>", "OUTBOUND", 9, OWN, "stmt@lab.org", h="H209SC1000001;H209SC1000002;H209SC1000003;H209SC1000004"),
        )
        count, first = idx.order_summary("old@lab.org")
        self.assertEqual(count, 2)                                   # two H numbers; SAM not double-counted
        self.assertEqual(first, tl.to_ms(tl.when(ago(900))))
        self.assertEqual(idx.order_summary("quote@lab.org"), (0, None))
        self.assertEqual(idx.order_summary("stmt@lab.org"), (0, None))  # statement listing many projects
        self.assertEqual(tl.customer_fields("Target", [], set(), orders=(2, 5))["상태"], "고객")
        self.assertNotIn("상태", tl.customer_fields("Target", [], set(), orders=(0, None)))

    def test_region_from_institution(self):
        for org, region in [("경북대학교 내과학", "대구·경북"), ("연세대학교 소아과학교실 | -", "서울"),
                            ("연세대학교 원주의과대학", "강원"), ("동국대학교 WISE캠퍼스", "경북"),
                            ("인하대학교 화학", "인천"), ("UNIST", "울산"), ("가천대학교 생화학", "경기·인천"),
                            ("Unknown Institute", None), ("", None), (None, None)]:
            self.assertEqual(tl.region_of(org), region, org)

    def test_customer_fields_keep_manual_links_and_respect_exclusion(self):
        base = {"프로젝트 번호 수": 0, "첫 프로젝트 메일": None}
        self.assertEqual(tl.customer_fields("후보", ["m"], {"p1"}), {"고객 프로젝트": ["m", "p1"], "상태": "고객", **base})
        self.assertEqual(tl.customer_fields("제외", [], {"p1"}), {"고객 프로젝트": ["p1"], **base})
        self.assertEqual(tl.customer_fields("Target", ["m"], set()), {"고객 프로젝트": ["m"], **base})
        self.assertEqual(tl.customer_fields("Target", [], {"p1"}, auto_state=False), {"고객 프로젝트": ["p1"], **base})


class EndToEndTests(unittest.TestCase):
    """target_mail_status.main with fake Sheets modules and a fake Notion."""

    def run_main(self, notion, argv=()):
        fakes = {
            "incremental_sync": types.SimpleNamespace(authorize=lambda: object()),
            "canonical_mail_reader": types.SimpleNamespace(read_canonical_rows=lambda s: globals()["LEDGER"]),
            "unanswered_auto": types.SimpleNamespace(OUTPUT="Unanswered Emails Auto", table=lambda s, tab, col, end: [
                {"waiting_days": "5일", "from_email": "kim@lab.org", "subject": "Re: Quote"}]),
        }
        import target_mail_status as tms
        env = {"NOTION_TOKEN": "t", "NOTION_PARENT_PAGE": "p", "CSS_QQ_MAIL_ADDRESS": OWN,
               "NOTION_TARGET_DELEGATES": "jiin@example.com"}
        out = io.StringIO()
        with mock.patch.dict(sys.modules, fakes), mock.patch.dict(os.environ, env), \
                mock.patch.object(tms, "Notion", lambda *a: notion), redirect_stdout(out):
            self.assertEqual(tms.main(list(argv)), 0)
        return out.getvalue()

    def setUp(self):
        self.n = FakeNotion()
        self.n.setup(log=lambda *_: None)
        self.n.upsert({"candidates": [{"email": "kim@lab.org", "state": "Target"},
                                      {"email": "park@new.org", "state": "Target"},
                                      {"email": "@lab.org", "state": "후보"},
                                      {"email": "gone@lab.org", "state": "제외"}]}, log=lambda *_: None)

    def fields(self, email):
        return next(r["fields"] for r in self.n.records(N.T_CAND) if r["fields"]["이메일"] == email)

    def test_writes_status_and_is_quiet_on_rerun(self):
        log = self.run_main(self.n)
        kim = self.fields("kim@lab.org")
        self.assertEqual((kim["상태"], kim["메일 상태"], kim["보낸 횟수"], kim["미회신 건수"], kim["미회신 최근 제목"]),
                         ("회신함", "답장 필요", 1, 1, "Re: Quote"))
        self.assertEqual(self.fields("park@new.org")["상태"], "Target")
        self.assertEqual(self.fields("@lab.org")["상태"], "후보")          # 후보 is never auto-promoted
        self.assertIsNone(self.fields("gone@lab.org").get("메일 상태"))  # 제외 untouched
        self.assertIn("rows_changed=3", log)
        self.assertNotIn("kim@lab.org", log)                              # public logs: counts only
        self.assertIn("rows_changed=0", self.run_main(self.n))

    def test_links_customer_projects(self):
        pid = self.n.create(N.T_PROJ, [{"프로젝트명": "AMEA0000001-1 Study", "AMEA": "AMEA0000001-1"}])[0]["record_id"]
        extra = row("<9>", "OUTBOUND", 4, OWN, "park@new.org", subject="Contract AMEA0000001")
        with mock.patch(__name__ + ".LEDGER", LEDGER + [extra]):
            log = self.run_main(self.n)
        park = self.fields("park@new.org")
        self.assertEqual((park["상태"], park["고객 프로젝트"]), ("고객", [pid]))
        self.assertFalse(self.fields("kim@lab.org").get("고객 프로젝트"))
        self.assertIn("linked=1", log)
        self.assertNotIn("AMEA0000001", log)

    def test_region_filled_only_when_blank(self):
        self.n.upsert({"candidates": [{"email": "a@knu.ac.kr", "org": "경북대학교 약리학"},
                                      {"email": "b@knu.ac.kr", "org": "경북대학교", "region": "대구"}]}, log=lambda *_: None)
        log = self.run_main(self.n)
        self.assertEqual(self.fields("a@knu.ac.kr")["지역"], "대구·경북")
        self.assertEqual(self.fields("b@knu.ac.kr")["지역"], "대구")
        self.assertIn("region_filled=1", log)

    def test_dry_run_writes_nothing(self):
        log = self.run_main(self.n, ["--dry-run"])
        self.assertIn("DRY_RUN", log)
        self.assertEqual(self.fields("kim@lab.org")["상태"], "Target")

    def test_skips_without_notion_secrets(self):
        import target_mail_status as tms
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"NOTION_TOKEN": "", "NOTION_PARENT_PAGE": ""}), redirect_stdout(out):
            self.assertEqual(tms.main([]), 0)
        self.assertIn("SKIPPED", out.getvalue())


class SkipTests(unittest.TestCase):
    T = 1_800_000_000_000

    def test_skip_stays_until_new_mail(self):
        cur = {"답장 스킵": True, "마지막 수신": self.T + 30_000}
        self.assertFalse(tl.skip_cleared(cur, {"마지막 수신": self.T, "미회신 건수": 2}))  # same minute
        self.assertTrue(tl.skip_cleared(cur, {"마지막 수신": self.T + 120_000, "미회신 건수": 2}))

    def test_skip_ends_when_nothing_unanswered(self):
        cur = {"답장 스킵": True, "마지막 수신": self.T}
        self.assertTrue(tl.skip_cleared(cur, {"마지막 수신": self.T, "미회신 건수": 0}))
        self.assertFalse(tl.skip_cleared(cur, {"마지막 수신": self.T}))  # unanswered tab unreadable

    def test_unchecked_is_left_alone(self):
        self.assertFalse(tl.skip_cleared({"마지막 수신": self.T}, {"마지막 수신": self.T + 999_999, "미회신 건수": 0}))


if __name__ == "__main__":
    unittest.main()
