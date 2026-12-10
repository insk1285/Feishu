"""Integration-style writer tests using fake QQ IMAP and in-memory Google Sheets.

Never contacts a real mailbox, downloads files or writes live worksheets.
"""
import contextlib
import io
import os
from pathlib import Path
import sys
import unittest
from unittest import mock
from urllib.parse import unquote

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
sys.path.insert(0,str(HERE.parent.parent))
from automation.css_mail import qq_historical_invoice_backfill_2026_safe as writer
from automation.css_mail import qq_historical_invoice_backfill as legacy_writer

ISSUER="css@novogene-amea.com"
SUBJECT="Notice: Invoice Issued & Statement Confirmed"


def attachment(inv,amt=1000):
    return "TAX INVOICE-%s-H209SC26065705-SQ-AMEA2026042239-KRW%d.00.pdf" % (inv,amt)


class FakeMail:
    def __init__(self,invoice_by_uid,body_fail=None,header_fail=None,epoch="123"):
        self.invoices=invoice_by_uid
        self.body_fail=set(body_fail or ())
        self.header_fail=set(header_fail or ())
        self.epoch=epoch
        self.calls=[]
        self.selected_readonly=False

    def __enter__(self):return self
    def __exit__(self,*args):return False
    def login(self,*args):return "OK",[]
    def list(self):return "OK",[b'(\\HasNoChildren) "/" "INBOX"']
    def select(self,folder,readonly=False):
        self.selected_readonly=readonly
        return "OK",[]
    def response(self,key):
        assert key=="UIDVALIDITY"
        return "OK",[self.epoch.encode()]
    def status(self,*args):
        return "OK",[b'INBOX (UIDVALIDITY %s)'%self.epoch.encode()]
    def uid(self,cmd,uid,query,*args):
        assert self.selected_readonly
        if cmd=="SEARCH":
            assert uid is None
            return "OK",[b" ".join(str(i).encode() for i in sorted(self.invoices))]
        assert cmd=="FETCH"
        self.calls.append((int(uid),query))
        idx=int(uid)
        if "HEADER.FIELDS" in query:
            if idx in self.header_fail:
                return "NO",[]
            hdr=("From: CSS <%s>\r\nSubject: %s\r\n\r\n"%(
                ISSUER,SUBJECT)).encode()
            return "OK",[(b"head",hdr)]
        if query=="(BODYSTRUCTURE)":
            if idx in self.body_fail:
                return "NO",[]
            names=self.invoices[idx]
            content=b" ".join(('"%s"'%n).encode() for n in names)
            return "OK",[(b"frame",content)]
        if query=="(INTERNALDATE)":
            return "OK",[b'1 (INTERNALDATE "2-Nov-2026 08:00:00 +0900")']
        raise AssertionError("Unknown FETCH action")
    def logout(self):return "BYE",[]


class FakeSheet:
    def __init__(self,initial=None,initial_cursor=100,raise_on_cursor_once=False):
        self.qq=[writer.HEAD]+list(initial or [])
        self.cursor=[["year","folder","uidvalidity","last_uid","updated_utc"],
                     ["2026","INBOX","123",str(initial_cursor),"2026-11-20T00:00:00Z"]]
        self.audit=[["year","last_run_utc","status","candidates","scanned",
                     "filename_candidates","parsed_invoices","new_invoices"]]
        self.puts=[]
        self.raise_on_cursor_once=raise_on_cursor_once

    def call(self,session,method,path,**kw):
        key=unquote(path)
        if method=="GET" and key=="?fields=sheets.properties.title":
            return {"sheets":[{"properties":{"title":n}} for n in
                (writer.TAB,writer.CURSOR_TAB,writer.AUDIT_TAB,
                 "CSS Tax Invoice List")]}
        if method=="GET" and key.startswith("/values/"):
            if writer.TAB in key:
                return {"values":self.qq}
            if writer.CURSOR_TAB in key:
                return {"values":self.cursor}
            if writer.AUDIT_TAB in key:
                return {"values":self.audit}
            if "CSS Tax Invoice List" in key:
                return {"values":[["invoice_number","invoice_month","amount_krw",
                                   "uid","project_id","h_project_number",
                                   "po_reference"]]}
            raise AssertionError("Unexpected read: %s"%key)
        if method=="PUT" and key.startswith("/values/"):
            values=kw["json"]["values"]
            if writer.CURSOR_TAB in key and self.raise_on_cursor_once:
                self.raise_on_cursor_once=False
                raise RuntimeError("SYNTHETIC_CURSOR_SAVE_FAILURE")
            if writer.TAB in key:
                self.qq=[list(x) for x in values]
                label="EVIDENCE"
            elif writer.CURSOR_TAB in key:
                self.cursor=[list(x) for x in values]
                label="CURSOR"
            elif writer.AUDIT_TAB in key:
                self.audit=[list(x) for x in values]
                label="AUDIT"
            else:
                raise AssertionError("Unexpected writer tab")
            self.puts.append(label)
            return {}
        raise AssertionError("Unexpected API %s %s"%(method,key))


def run_writer(mail, sheets, mode="APPLY", approved=True, output=None):
    with mock.patch.dict(os.environ,{
        "BACKFILL_WRITE_MODE":mode,
        "BACKFILL_STAGE_WRITES_APPROVED":"YES" if approved else "NO",
        "CKD_DRIVE_SA_JSON":"{}",
        "CSS_QQ_MAIL_ADDRESS":"test@example.invalid",
        "CSS_QQ_MAIL_AUTH_CODE":"offline-placeholder",
        "BACKFILL_YEAR":"2026",
        "BACKFILL_TAB":"QQ 2026 Invoice Backfill",
        "BACKFILL_MAX_MATCHES":"100"
    }),mock.patch.object(
        writer.service_account.Credentials,"from_service_account_info",
        return_value=object()
    ),mock.patch.object(
        writer,"AuthorizedSession",return_value=object()
    ),mock.patch.object(
        writer,"call",new=sheets.call
    ),mock.patch.object(
        writer.imaplib,"IMAP4_SSL",return_value=mail
    ),mock.patch.object(
        writer,"guard_2026_stage_apply",return_value=None
    ),mock.patch.object(
        writer,"read_candidate_sinks",return_value=(
            [["invoice_number","amount_krw"]],
            [["Invoice No","Year-Month","","Revenue KRW (Tax Invoice)"]])
    ),contextlib.redirect_stdout(output if output is not None else io.StringIO()):
        # Existing integration tests exercise the legacy all-or-nothing writer
        # using only fake Sheets/IMAP; this explicit test-only override NEVER
        # exists in production. Production APPLY is separately hard-blocked.
        return writer.main()


class WriterIntegrationTests(unittest.TestCase):
    def test_first_failed_uid_remains_retryable_after_evidence_put(self):
        mail=FakeMail({101:[attachment("209126000701")],
                       102:[attachment("209126000702")],
                       103:[attachment("209126000703")]},body_fail={102})
        sheets=FakeSheet()
        with self.assertRaises(SystemExit) as exc:
            run_writer(mail,sheets)
        self.assertEqual(exc.exception.code,2)
        self.assertEqual(sheets.puts,["EVIDENCE","CURSOR","AUDIT"])
        self.assertEqual(sheets.cursor[1][3],"101")
        self.assertEqual(len(sheets.qq),2)  # header plus verified UID 101
        self.assertFalse(any(uid==103 for uid,_ in mail.calls))
        self.assertEqual(sheets.audit[1][2],"PARTIAL_SCAN")

    def test_two_invoices_from_one_mail_are_staged_and_checkpointed(self):
        mail=FakeMail({101:[attachment("209126000701"),
                            attachment("209126000702",2000)]})
        sheets=FakeSheet()
        run_writer(mail,sheets)
        self.assertEqual(len(sheets.qq),3)
        self.assertEqual(sheets.cursor[1][3],"101")
        self.assertEqual(sheets.audit[1][2],"SCAN_COMPLETE")
        self.assertTrue(all(row[1]=="" for row in sheets.qq[1:]))
        self.assertEqual(sheets.puts,["EVIDENCE","CURSOR","AUDIT"])

    def test_replay_after_failed_cursor_write_is_idempotent(self):
        first=FakeMail({101:[attachment("209126000701")]})
        sheets=FakeSheet(raise_on_cursor_once=True)
        with self.assertRaisesRegex(RuntimeError,"SYNTHETIC_CURSOR_SAVE_FAILURE"):
            run_writer(first,sheets)
        self.assertEqual(len(sheets.qq),2)
        self.assertEqual(sheets.cursor[1][3],"100")
        second=FakeMail({101:[attachment("209126000701")]})
        run_writer(second,sheets)
        self.assertEqual(sheets.cursor[1][3],"101")
        self.assertEqual(len(sheets.qq),2)
        self.assertFalse(any(q=="(BODYSTRUCTURE)" for _,q in second.calls))

    def test_amount_conflict_will_not_advance_checkpoint(self):
        existing=["209126000701","","1200","AMEA2026042239","H209SC26065705",
                  "SQ","INBOX","99","existing.pdf","FILENAME_PARSED","now"]
        mail=FakeMail({101:[attachment("209126000701",1000)]})
        sheets=FakeSheet(initial=[existing])
        with self.assertRaises(SystemExit) as exc:
            run_writer(mail,sheets)
        self.assertEqual(exc.exception.code,2)
        self.assertEqual(sheets.cursor[1][3],"100")
        self.assertEqual(sheets.qq[1][2],"1200")
        self.assertEqual(len(sheets.qq),2)

    def test_preview_of_valid_source_never_writes_sheets_or_cursor(self):
        mail=FakeMail({101:[attachment("209126000701")]})
        sheets=FakeSheet()
        with self.assertRaises(SystemExit) as outcome:
            run_writer(mail,sheets,mode="PREVIEW",approved=False)
        self.assertEqual(outcome.exception.code,2)  # not committed
        self.assertEqual(sheets.puts,[])
        self.assertEqual(sheets.cursor[1][3],"100")
        self.assertEqual(len(sheets.qq),1)
        self.assertTrue(any(x=="(BODYSTRUCTURE)" for _,x in mail.calls))

    def test_candidate_membership_partitions_exact_ids_without_writes(self):
        from automation.css_mail.qq_preview_diagnostic import classify_preview
        mail=FakeMail({101:[attachment("209126000701")]})
        sheets=FakeSheet()
        output=io.StringIO()
        with self.assertRaises(SystemExit) as outcome:
            run_writer(mail,sheets,mode="PREVIEW",approved=False,output=output)
        report=classify_preview(outcome.exception.code,output.getvalue(),"")
        m=report["candidate_membership"]
        self.assertEqual(m["candidate_count"],1)
        self.assertEqual(m["classification"]["absent_from_both"],1)
        self.assertNotIn("209126000701",str(m))
        self.assertEqual(sheets.puts,[])

        ids=["20912600070"+str(i) for i in range(1,7)]
        cand={k:[k,"","1000"] for k in ids}
        cand["12345678"]=["12345678","","1000"]
        e=[["invoice_number","amount_krw"],[ids[0],"1000"],[ids[2],"1000"],[ids[4],"2000"]]
        r=[["Invoice No","Year-Month","","Revenue KRW (Tax Invoice)"],
           [ids[1],"","","1000"],[ids[2],"","","1000"],[ids[4],"","","1000"]]
        expected={"extract_only":1,"revenue_base_only":1,"both_sinks":1,
                  "absent_from_both":2,"amount_conflict":1,"unsupported_invoice_id":1}
        self.assertEqual(writer.candidate_sink_summary(cand,e,r),expected)
        with mock.patch.object(writer,"read_candidate_sinks",side_effect=[(e,r),(e,r+[["new"]])]):
            self.assertEqual(writer.preview_candidate_membership(None,cand,7)["reason"],"SOURCE_DRIFT")
        with mock.patch.object(writer,"read_candidate_sinks",side_effect=RuntimeError("private")):
            result=writer.preview_candidate_membership(None,cand,7)
            self.assertEqual(result["reason"],"SOURCE_READ_OR_SCHEMA")
            self.assertNotIn("private",str(result))
        with mock.patch.object(writer,"read_candidate_sinks",return_value=(e,r)) as read:
            result=writer.preview_candidate_membership(None,cand,7)
            self.assertEqual(result["classification"],expected)
            self.assertEqual(read.call_count,2)
        with self.assertRaises(ValueError):
            writer.candidate_sink_summary(cand,e+[e[1]],r)
        self.assertEqual(writer.preview_candidate_membership(None,cand,8)["reason"],"COUNT_MISMATCH")

    def test_monthly_candidate_overlap_requires_gross_net_count_parity(self):
        from test_annual_gap_membership_audit import fixture
        gap,e,c,q,r,m,n=fixture()
        inv=e[1][0]
        missing="209126001999"
        candidates={inv:[inv,"","1100"],missing:[missing,"","2200"]}
        snapshot=(e,r,c,gap,m,n)
        result=writer.candidate_monthly_summary(candidates,*snapshot)
        self.assertEqual(result["classification"],{
            "covered_annual_gap_member":1,"covered_other":0,
            "not_covered":1,"identity_or_amount_hold":0})
        self.assertEqual(result["covered_month_counts"]["2026-10"],1)
        with mock.patch.object(writer,"read_candidate_sinks",return_value=snapshot):
            report=writer.preview_candidate_membership(None,candidates,2)
            self.assertEqual(report["monthly"]["classification"],result["classification"])
        m[1][1]=1101
        with mock.patch.object(writer,"read_candidate_sinks",return_value=snapshot):
            report=writer.preview_candidate_membership(None,candidates,2)
            self.assertEqual(report["classification"]["extract_only"],1)
            self.assertEqual(report["monthly"],{"status":"UNVERIFIED","reason":"MONTHLY_PARITY_OR_SCHEMA"})
        m[1][1]=1100
        c.append(["2026-10","",inv,"1100"])
        self.assertEqual(writer.candidate_monthly_summary(candidates,*snapshot)["classification"]["covered_other"],1)
        c[-1][-1]="2200"
        self.assertEqual(writer.candidate_monthly_summary(candidates,*snapshot)["classification"]["identity_or_amount_hold"],1)

    def test_preview_failed_folder_select_is_incomplete_even_with_verified_inbox(self):
        class FailedOtherMail(FakeMail):
            def list(self):
                return "OK",[b'() "/" "INBOX"',b'() "/" "Other"']
            def select(self,folder,readonly=False):
                if folder=='"Other"':
                    return "NO",[]
                return super().select(folder,readonly)
        mail=FailedOtherMail({101:[attachment("209126000701")]})
        sheets=FakeSheet()
        output=io.StringIO()
        with self.assertRaises(SystemExit) as result:
            run_writer(mail,sheets,mode="PREVIEW",approved=False,output=output)
        self.assertEqual(result.exception.code,2)
        self.assertIn('"FOLDER_SELECT_SKIPPED": 1',output.getvalue())
        self.assertIn("new_in_memory=1",output.getvalue())
        self.assertIn("blocked=1 sheet_writes=0 cursor_writes=0",output.getvalue())
        self.assertEqual(sheets.puts,[])
        self.assertEqual(sheets.cursor[1][3],"100")

    def test_preview_legacy_uid_hint_requires_current_original_identity(self):
        old=["209126000701","","1000","AMEA2026042239","H209SC26065705",
             "SQ","INBOX","101","old.pdf","FILENAME_PARSED","now"]
        for epoch in ("123","456"):
            for current_id,blocked in (("209126000701",False),
                                       ("209126000702",True)):
                with self.subTest(epoch=epoch,blocked=blocked):
                    mail=FakeMail({101:[attachment(current_id)]},epoch=epoch)
                    sheets=FakeSheet(initial=[old])
                    output=io.StringIO()
                    with self.assertRaises(SystemExit) as result:
                        run_writer(mail,sheets,mode="PREVIEW",approved=False,output=output)
                    self.assertEqual(result.exception.code,2)
                    self.assertTrue(any(q=="(BODYSTRUCTURE)" for _,q in mail.calls))
                    self.assertIn('"LEGACY_UID_HINT_RECHECKED": 1',output.getvalue())
                    self.assertIn("blocked="+str(int(blocked)),output.getvalue())
                    if blocked:
                        self.assertIn('"LEGACY_UID_HINT_IDENTITY_UNVERIFIED": 1',output.getvalue())
                        self.assertIn("would_update_cursor_folders=0",output.getvalue())
                    self.assertEqual(sheets.puts,[])
                    self.assertEqual(sheets.cursor[1][3],"100")

    def test_preview_final_epoch_recheck_blocks_changed_or_missing_epoch(self):
        class ChangedMail(FakeMail):
            def __init__(self, final_epoch):
                super().__init__({101:[attachment("209126000701")]})
                self.final_epoch=final_epoch
                self.select_count=0
            def select(self,folder,readonly=False):
                self.select_count+=1
                if self.select_count==2:
                    self.epoch=self.final_epoch
                return super().select(folder,readonly)
        for epoch,label in (("456","FINAL_EPOCH_CHANGED"),
                            ("","FINAL_EPOCH_UNAVAILABLE")):
            with self.subTest(label=label):
                mail=ChangedMail(epoch)
                sheets=FakeSheet()
                output=io.StringIO()
                with self.assertRaises(SystemExit) as outcome:
                    run_writer(mail,sheets,mode="PREVIEW",approved=False,output=output)
                self.assertEqual(outcome.exception.code,2)
                self.assertEqual(mail.select_count,2)
                self.assertEqual(sheets.puts,[])
                self.assertIn('"'+label+'": 1',output.getvalue())
                self.assertIn("would_update_cursor_folders=0 blocked=1",output.getvalue())
                self.assertIn("new_in_memory=0",output.getvalue())
                self.assertIn('"FINAL_EPOCH_DISCARDED_NEW_CANDIDATES": 1',output.getvalue())

    def test_unstable_folder_does_not_poison_later_stable_folder(self):
        from automation.css_mail.qq_preview_diagnostic import classify_preview
        class TwoFolders(FakeMail):
            def __init__(self):
                super().__init__({})
                self.selections={}
            def list(self):
                return "OK",[b'() "/" "INBOX"',b'() "/" "Other"']
            def select(self,folder,readonly=False):
                self.selections[folder]=self.selections.get(folder,0)+1
                if folder=='"INBOX"':
                    self.epoch="123" if self.selections[folder]==1 else "456"
                    self.invoices={101:[attachment("209126000701",1000)]}
                else:
                    self.epoch="789"
                    self.invoices={201:[attachment("209126000701",2000)]}
                return super().select(folder,readonly)
        mail=TwoFolders()
        sheets=FakeSheet()
        output=io.StringIO()
        with self.assertRaises(SystemExit) as result:
            run_writer(mail,sheets,mode="PREVIEW",approved=False,output=output)
        self.assertEqual(result.exception.code,2)
        diagnostic=classify_preview(result.exception.code,output.getvalue(),"")
        self.assertEqual(diagnostic["status"],"HOLD")
        self.assertEqual(diagnostic["preview_counts"]["new_in_memory"],1)
        self.assertEqual(diagnostic["preview_counts"]["would_update_cursor_folders"],1)
        self.assertEqual(diagnostic["block_reason_counts"]["FINAL_EPOCH_CHANGED"],1)
        self.assertEqual(diagnostic["block_reason_counts"]["FINAL_EPOCH_DISCARDED_NEW_CANDIDATES"],1)
        self.assertNotIn("AMOUNT_CONFLICT",diagnostic["reason_counts"])
        self.assertEqual(sheets.puts,[])
        self.assertEqual(sheets.cursor[1][3],"100")
        self.assertEqual(len(sheets.qq),1)

    def test_epoch_parser_requires_explicit_nonzero_unambiguous_epoch(self):
        cases = [
            ([b"123"], [], "123"),
            ([b"UIDVALIDITY 4294967295"], [], "4294967295"),
            ([None], [b'"Archive 2026" (UIDVALIDITY 456)'], None),
            ([b"unrelated 2026"], [b'"Archive 2026" (UIDVALIDITY 456)'], None),
            ([b"unrelated 2026"], [b'"Archive UIDVALIDITY 456" (MESSAGES 8)'], None),
            ([b"0"], [b"INBOX (UIDVALIDITY 0)"], None),
            ([b"4294967296"], [b"INBOX (UIDVALIDITY 4294967296)"], None),
            ([b"123", b"456"], [b"INBOX (UIDVALIDITY 123)"], None),
            ([None], [b"INBOX (UIDVALIDITY 123)", b"INBOX (UIDVALIDITY 456)"], None),
            ([b"123", b"bad"], [b"INBOX (UIDVALIDITY 456)"], None),
            ([b"123abc"], [], None),
        ]
        for selected, status_values, expected in cases:
            with self.subTest(selected=selected, status_values=status_values):
                mail = mock.Mock()
                mail.response.return_value = ("UIDVALIDITY", selected)
                mail.status.return_value = ("OK", status_values)
                if expected is None:
                    with self.assertRaisesRegex(RuntimeError, "UIDVALIDITY_UNAVAILABLE_AFTER_STATUS"):
                        writer.resolve_uidvalidity(mail, "INBOX")
                else:
                    self.assertEqual(writer.resolve_uidvalidity(mail, "INBOX"), expected)

    def test_status_epoch_is_bound_to_exact_mailbox(self):
        cases = [
            ("Archive 2026", [b'"Archive 2026" (UIDVALIDITY 456)'], "456", None),
            ("INBOX", [b'inbox (UIDVALIDITY 456)'], "456", None),
            ("Archive", [b'archive (UIDVALIDITY 456)'], None, "MAILBOX_MISMATCH"),
            ("INBOX", [b'Other (UIDVALIDITY 456)'], None, "MAILBOX_MISMATCH"),
            ("INBOX", [b'INBOX (MESSAGES 10)'], None, "ATTRIBUTE_ABSENT"),
            ("INBOX", [b'INBOX (MESSAGES 12 UIDVALIDITY 123456)'], "123456", None),
            ("Archive 2026", [b'"Archive 2026" (UIDNEXT 100 UIDVALIDITY 456 UNSEEN 0)'], "456", None),
            ("INBOX", [b'INBOX (UIDVALIDITY 1 UIDVALIDITY 2)'], None, "MALFORMED_ATTRIBUTE"),
            ("INBOX", [b'INBOX (UIDVALIDITY 1 MESSAGES)'], None, "MALFORMED_ATTRIBUTE"),
            ("INBOX", [b'INBOX (UIDVALIDITY 1 PRIVATE 123)'], None, "MALFORMED_ATTRIBUTE"),
            ("INBOX", [b'Other (MESSAGES 12 UIDVALIDITY 123456)'], None, "MAILBOX_MISMATCH"),
            ("INBOX", [b'INBOX (MESSAGES 12 UIDVALIDITY 4294967296)'], None, "INVALID_EPOCH"),
            ("INBOX", [b'INBOX (UIDVALIDITY nil)'], None, "MALFORMED_ATTRIBUTE"),
            ("INBOX", [b'INBOX (UIDVALIDITY 0)'], None, "INVALID_EPOCH"),
            ("INBOX", [b'INBOX (UIDVALIDITY 1)', b'INBOX (UIDVALIDITY 2)'], None, "EPOCH_CONFLICT"),
            ("INBOX", [b'INBOX (UIDVALIDITY 1)', b'Other (UIDVALIDITY 1)'], None, "MAILBOX_MISMATCH"),
            ("INBOX", [(b'private literal', b'private value')], None, "UNSUPPORTED_SHAPE"),
        ]
        for folder, values, expected, detail in cases:
            with self.subTest(folder=folder, detail=detail):
                mail = mock.Mock()
                mail.response.return_value = ("UIDVALIDITY", [None])
                mail.status.return_value = ("OK", values)
                diagnostic = {}
                if expected is None:
                    with self.assertRaisesRegex(RuntimeError, "UIDVALIDITY_UNAVAILABLE_AFTER_STATUS"):
                        writer.resolve_uidvalidity(mail, folder, diagnostic)
                    self.assertEqual(diagnostic["status_detail"], detail)
                else:
                    self.assertEqual(writer.resolve_uidvalidity(mail, folder, diagnostic), expected)
                self.assertNotIn("private", str(diagnostic))

    def test_missing_epoch_does_not_trust_blank_saved_epoch_or_hide_candidates(self):
        from automation.css_mail.qq_preview_diagnostic import classify_preview
        mail=FakeMail({101:[attachment("209126000701")],
                       102:[attachment("209126000702")]},epoch="")
        sheets=FakeSheet(initial_cursor=200)
        sheets.cursor[1][2]=""
        output=io.StringIO()
        with self.assertRaises(SystemExit) as outcome:
            run_writer(mail,sheets,mode="PREVIEW",approved=False,output=output)
        result=classify_preview(outcome.exception.code,output.getvalue(),"")
        self.assertEqual(result["status"],"HOLD")
        self.assertEqual(result["block_reason_counts"]["UIDVALIDITY_MISSING_WITH_CANDIDATES"],1)
        self.assertEqual(result["block_reason_counts"]["UIDVALIDITY_UNSCANNED_SEARCH_CANDIDATES"],2)
        self.assertEqual(result["preview_counts"]["scanned"],0)
        self.assertEqual(sheets.puts,[])
        self.assertEqual(mail.calls,[])
        self.assertEqual(sheets.cursor[1][3],"200")

    def test_blocked_mailbox_scope_probe_never_authorizes_fetch_or_cursor(self):
        from automation.css_mail.qq_preview_diagnostic import classify_preview
        class ScopeMail(FakeMail):
            def __init__(self, reply):
                super().__init__({101:[attachment("209126000701")]},epoch="")
                self.reply=reply
            def list(self):
                return "OK",[b'(\\All) "/" "Private Folder"']
            def uid(self,cmd,uid,query,*args):
                if cmd=="SEARCH" and "FROM" in args:
                    return self.reply
                return super().uid(cmd,uid,query,*args)
        cases=[
            (("OK",[b"101"]),"BLOCKED_SCOPE_SEARCH_VERIFIED",1),
            (("OK",[b""]),"BLOCKED_SCOPE_SEARCH_VERIFIED",0),
            (("OK",[b"999"]),"BLOCKED_SCOPE_SEARCH_INCONSISTENT",None),
            (("NO",[]),"BLOCKED_SCOPE_SEARCH_UNVERIFIED",None),
        ]
        for reply,label,count in cases:
            with self.subTest(label=label,count=count):
                mail=ScopeMail(reply)
                sheets=FakeSheet()
                output=io.StringIO()
                with self.assertRaises(SystemExit) as outcome:
                    run_writer(mail,sheets,mode="PREVIEW",approved=False,output=output)
                result=classify_preview(outcome.exception.code,output.getvalue(),"")
                self.assertEqual(result["status"],"HOLD")
                reasons=result["block_reason_counts"]
                self.assertEqual(reasons["BLOCKED_MAILBOX_ROLE_ALL"],1)
                self.assertEqual(reasons[label],1)
                if count is not None:
                    self.assertEqual(reasons["BLOCKED_SCOPE_SENDER_SUBJECT_CANDIDATES"],count)
                self.assertEqual(mail.calls,[])
                self.assertEqual(sheets.puts,[])
                self.assertNotIn("Private Folder",str(result))

    def test_invalid_primary_search_never_fetches_or_writes(self):
        from automation.css_mail.qq_preview_diagnostic import classify_preview
        class MalformedSearchMail(FakeMail):
            def __init__(self,reply):
                super().__init__({101:[attachment("209126000701")]})
                self.reply=reply
            def uid(self,cmd,uid,query,*args):
                if cmd=="SEARCH" and "TAX INVOICE" in str(args):
                    return self.reply
                return super().uid(cmd,uid,query,*args)
        for rows,label in (([b"101",b"102"],"MULTI_ROW"),
                           ([b"101 101"],"DUPLICATE_UID"),
                           ([b"4294967296"],"INVALID_UID_TOKEN")):
            with self.subTest(label=label):
                mail=MalformedSearchMail(("OK",rows))
                sheets=FakeSheet()
                output=io.StringIO()
                before=[list(r) for r in sheets.cursor]
                with self.assertRaisesRegex(RuntimeError,"QQ_BACKFILL_SEARCH_UNAVAILABLE"):
                    run_writer(mail,sheets,mode="PREVIEW",approved=False,output=output)
                result=classify_preview(1,output.getvalue(),"RuntimeError: QQ_BACKFILL_SEARCH_UNAVAILABLE")
                self.assertEqual(result["status"],"HOLD")
                self.assertEqual(result["search_failure"]["row_class"],label)
                self.assertEqual(result["search_failure"]["criterion"],"TAX")
                self.assertEqual(mail.calls,[])
                self.assertEqual(sheets.puts,[])
                self.assertEqual(sheets.cursor,before)

    def test_noselect_isolated_before_primary_select_even_with_valid_epoch(self):
        from automation.css_mail.qq_preview_diagnostic import classify_preview
        class NoSelectMail(FakeMail):
            def __init__(self):
                super().__init__({101:[attachment("209126000701")]})
                self.selected=[]
            def list(self):
                return "OK",[b'(\\HasNoChildren) "/" "INBOX"',
                             b'(\\Noselect) "/" "Private Folder"',
                             b'(\\HasNoChildren) "/" "Private Folder/Child"']
            def select(self,folder,readonly=False):
                self.selected.append(folder)
                assert folder!='"Private Folder"', "Never select NOSELECT in primary session"
                return super().select(folder,readonly)
        for labels in (
                ["NOSELECT_ISOLATED_SELECT_REJECTED"],
                ["NOSELECT_ISOLATED_SELECT_OK","NOSELECT_ISOLATED_EPOCH_AVAILABLE",
                 "NOSELECT_ISOLATED_CONTROL_EMPTY"],
                ["NOSELECT_ISOLATED_SELECT_OK","NOSELECT_ISOLATED_EPOCH_UNAVAILABLE",
                 "NOSELECT_ISOLATED_CONTROL_UNVERIFIED"]):
            with self.subTest(labels=labels):
                mail=NoSelectMail()
                sheets=FakeSheet()
                output=io.StringIO()
                with mock.patch.object(writer,"probe_noselect_isolated",return_value=labels) as isolated:
                    with self.assertRaises(SystemExit) as outcome:
                        run_writer(mail,sheets,mode="PREVIEW",approved=False,output=output)
                isolated.assert_called_once_with("Private Folder")
                result=classify_preview(outcome.exception.code,output.getvalue(),"")
                self.assertEqual(result["status"],"HOLD")
                self.assertEqual(result["block_reason_counts"]["NOSELECT_LIST_QUARANTINED"],1)
                for label in labels:
                    self.assertEqual(result["block_reason_counts"][label],1)
                self.assertIn('"INBOX"',mail.selected)
                self.assertIn('"Private Folder/Child"',mail.selected)
                self.assertEqual(sheets.puts,[])
                self.assertNotIn("Private Folder",str(result))

    def test_noselect_isolated_probe_never_fetches_or_selects_prior_mailbox(self):
        cases=[
            ("NO",None,None,["NOSELECT_ISOLATED_SELECT_REJECTED"]),
            ("OK","",("OK",[b"101"]),["NOSELECT_ISOLATED_SELECT_OK","NOSELECT_ISOLATED_EPOCH_UNAVAILABLE","NOSELECT_ISOLATED_EPOCH_SELECTED_RESPONSE_EMPTY","NOSELECT_ISOLATED_EPOCH_STATUS_CLASS_OK","NOSELECT_ISOLATED_EPOCH_STATUS_RESPONSE_NONEMPTY","NOSELECT_ISOLATED_EPOCH_STATUS_DETAIL_MALFORMED_ATTRIBUTE","NOSELECT_ISOLATED_STATUS_PROBE_ATTR_EMPTY","NOSELECT_ISOLATED_STATUS_PROBE_ATTR_UIDVALIDITY_ABSENT","NOSELECT_ISOLATED_STATUS_PROBE_BYTES","NOSELECT_ISOLATED_STATUS_PROBE_LIST_SHAPE","NOSELECT_ISOLATED_STATUS_PROBE_OK","NOSELECT_ISOLATED_STATUS_PROBE_PARENTHESES","NOSELECT_ISOLATED_SEARCH_NONEMPTY","NOSELECT_ISOLATED_SEARCH_OK","NOSELECT_ISOLATED_CONTROL_NONEMPTY"]),
            ("OK","123",("OK",[b""]),["NOSELECT_ISOLATED_SELECT_OK","NOSELECT_ISOLATED_EPOCH_AVAILABLE","NOSELECT_ISOLATED_SEARCH_EMPTY","NOSELECT_ISOLATED_SEARCH_OK","NOSELECT_ISOLATED_CONTROL_EMPTY"]),
            ("OK","123",("NO",[]),["NOSELECT_ISOLATED_SELECT_OK","NOSELECT_ISOLATED_EPOCH_AVAILABLE","NOSELECT_ISOLATED_SEARCH_EMPTY_SEQUENCE","NOSELECT_ISOLATED_SEARCH_NO","NOSELECT_ISOLATED_CONTROL_UNVERIFIED"]),
        ]
        for select_status,epoch,control,expected in cases:
            with self.subTest(expected=expected):
                probe=mock.MagicMock()
                probe.__enter__.return_value=probe
                probe.login.return_value=("OK",[])
                probe.select.return_value=(select_status,[])
                probe.response.return_value=("OK",[epoch.encode()]) if epoch else ("OK",[])
                probe.status.return_value=("OK",[b'"Private Folder" ()'])
                probe.uid.return_value=control
                with mock.patch.dict(os.environ,{"CSS_QQ_MAIL_ADDRESS":"test@example.invalid","CSS_QQ_MAIL_AUTH_CODE":"offline-placeholder"}), mock.patch.object(writer.imaplib,"IMAP4_SSL",return_value=probe) as connect:
                    self.assertEqual(writer.probe_noselect_isolated("Private Folder"),expected)
                connect.assert_called_once_with("imap.exmail.qq.com",993,timeout=20)
                probe.select.assert_called_once_with('"Private Folder"',readonly=True)
                if select_status=="NO":
                    probe.uid.assert_not_called()
                else:
                    probe.uid.assert_called_once_with("SEARCH",None,"NOT","ALL")

    def test_noselect_epoch_failure_detail_and_strict_control_are_diagnostic(self):
        cases=[
            (("NO",[b"private mailbox"]), "STATUS_NOT_OK", [b"1 1"], "DUPLICATE_UID"),
            (("OK",[b'"Other" (UIDVALIDITY 123)']), "MAILBOX_MISMATCH", [b"4294967296"], "INVALID_UID_TOKEN"),
            (("OK",[b'"Private Folder" (MESSAGES 0)']), "ATTRIBUTE_ABSENT", [b"0"], "INVALID_UID_TOKEN"),
        ]
        for status,detail,control,shape in cases:
            with self.subTest(detail=detail):
                probe=mock.MagicMock()
                probe.__enter__.return_value=probe
                probe.login.return_value=("OK",[])
                probe.select.return_value=("OK",[])
                probe.response.return_value=("OK",[])
                probe.status.return_value=status
                probe.uid.return_value=("OK",control)
                with mock.patch.dict(os.environ,{"CSS_QQ_MAIL_ADDRESS":"test@example.invalid","CSS_QQ_MAIL_AUTH_CODE":"offline-placeholder"}),mock.patch.object(writer.imaplib,"IMAP4_SSL",return_value=probe):
                    labels=writer.probe_noselect_isolated("Private Folder")
                self.assertIn("NOSELECT_ISOLATED_EPOCH_STATUS_DETAIL_"+detail,labels)
                self.assertIn("NOSELECT_ISOLATED_SEARCH_"+shape,labels)
                self.assertIn("NOSELECT_ISOLATED_CONTROL_UNVERIFIED",labels)
                self.assertNotIn("Private Folder",str(labels))
                self.assertNotIn("4294967296",str(labels))
                probe.status.assert_called_once()
                probe.uid.assert_called_once_with("SEARCH",None,"NOT","ALL")

    def test_isolated_status_shape_uses_existing_reply_without_relaxing_hold(self):
        for response,shape in (
            (b'"Private Folder" ()',"ATTR_EMPTY"),
            (b'"Private Folder" (UIDVALIDITY nil)',"ATTR_NONNUMERIC"),
            (b'"Private Folder" (UIDVALIDITY 1 UIDVALIDITY 2)',"ATTR_DUPLICATE_NAME"),
            (b'"Private Folder" (UIDVALIDITY)',"ATTR_ODD"),
            (b'private@example.invalid',"BYTES")):
            with self.subTest(shape=shape):
                probe=mock.MagicMock()
                probe.__enter__.return_value=probe
                probe.login.return_value=("OK",[])
                probe.select.return_value=("OK",[])
                probe.response.return_value=("OK",[])
                probe.status.return_value=("OK",[response])
                probe.uid.return_value=("NO",[])
                with mock.patch.dict(os.environ,{"CSS_QQ_MAIL_ADDRESS":"test@example.invalid","CSS_QQ_MAIL_AUTH_CODE":"offline-placeholder"}),mock.patch.object(writer.imaplib,"IMAP4_SSL",return_value=probe):
                    labels=writer.probe_noselect_isolated("Private Folder")
                self.assertIn("NOSELECT_ISOLATED_EPOCH_UNAVAILABLE",labels)
                self.assertIn("NOSELECT_ISOLATED_STATUS_PROBE_"+shape,labels)
                self.assertIn("NOSELECT_ISOLATED_CONTROL_UNVERIFIED",labels)
                self.assertNotIn("private@example.invalid",str(labels))
                self.assertNotIn("Private Folder",str(labels))
                probe.status.assert_called_once_with('"Private Folder"',"(UIDVALIDITY)")
                probe.uid.assert_called_once_with("SEARCH",None,"NOT","ALL")

    def test_reselect_epoch_recovery_is_diagnostic_only(self):
        from automation.css_mail.qq_preview_diagnostic import classify_preview
        class RecoveringMail(FakeMail):
            selects=0
            def select(self,folder,readonly=False):
                assert readonly
                self.selects+=1
                if self.selects==2:
                    self.epoch="123"
                return super().select(folder,readonly=readonly)
        mail=RecoveringMail({101:[attachment("209126000701")]},epoch="")
        sheets=FakeSheet()
        output=io.StringIO()
        with self.assertRaises(SystemExit) as outcome:
            run_writer(mail,sheets,mode="PREVIEW",approved=False,output=output)
        result=classify_preview(outcome.exception.code,output.getvalue(),"")
        self.assertEqual(mail.selects,2)
        self.assertEqual(result["status"],"HOLD")
        self.assertEqual(result["block_reason_counts"]["EPOCH_RESELECT_AVAILABLE"],1)
        self.assertEqual(result["preview_counts"]["scanned"],0)
        self.assertEqual(mail.calls,[])
        self.assertEqual(sheets.puts,[])

    def test_preview_of_unresolved_mail_stays_readonly_and_fails(self):
        mail=FakeMail({101:[attachment("209126000701")]},body_fail={101})
        sheets=FakeSheet()
        # Existing fail-closed NO_INVOICE_EVIDENCE check correctly rejects a
        # source run without any trusted invoice. PREVIEW still cannot write.
        with self.assertRaisesRegex(RuntimeError,"QQ_BACKFILL_NO_INVOICE_EVIDENCE"):
            run_writer(mail,sheets,mode="PREVIEW",approved=False)
        self.assertEqual(sheets.puts,[])
        self.assertEqual(sheets.cursor[1][3],"100")

    def test_apply_requires_explicit_second_gate(self):
        mail=FakeMail({101:[attachment("209126000701")]})
        sheets=FakeSheet()
        with self.assertRaisesRegex(RuntimeError,"BACKFILL_WRITER_APPROVAL_GATE"):
            run_writer(mail,sheets,mode="APPLY",approved=False)
        self.assertEqual(sheets.puts,[])
        self.assertEqual(mail.calls,[])

    def test_production_2026_apply_hard_hold_even_with_yes(self):
        """The actual main() refuses APPLY before auth, network or Sheets."""
        for tab,year in (("QQ 2026 Invoice Backfill","2026"),
                         ("QQ Historical Invoice Backfill","2026"),
                         ("QQ 2026 Invoice Backfill","2025")):
            with self.subTest(year=year,tab=tab):
                with mock.patch.dict(os.environ,{
                    "BACKFILL_WRITE_MODE":"APPLY",
                    "BACKFILL_STAGE_WRITES_APPROVED":"YES",
                    "BACKFILL_YEAR":year,
                }),mock.patch.object(writer,"TAB",tab),mock.patch.object(
                    writer.service_account.Credentials,"from_service_account_info",
                    side_effect=AssertionError("should not load credentials")
                ),mock.patch.object(
                    writer.imaplib,"IMAP4_SSL",
                    side_effect=AssertionError("should not open IMAP")
                ):
                    with self.assertRaisesRegex(
                        RuntimeError,"QQ_2026_APPLY_HARD_HOLD_WRITER_EXCLUSION_UNVERIFIED"
                    ):
                        writer.main()

    def test_legacy_writer_2026_hard_hold_before_credentials(self):
        for year,tab in (("2026","QQ Historical Invoice Backfill"),
                         ("2025","QQ 2026 Invoice Backfill")):
            with self.subTest(year=year,tab=tab):
                with mock.patch.dict(os.environ,{"BACKFILL_YEAR":year}), mock.patch.object(
                    legacy_writer,"TAB",tab
                ),mock.patch.object(
                    legacy_writer.service_account.Credentials,
                    "from_service_account_info",
                    side_effect=AssertionError("legacy writer should not authenticate")
                ):
                    with self.assertRaisesRegex(
                            RuntimeError,"QQ_LEGACY_2026_APPLY_HARD_HOLD_UNVERIFIED_WRITER"):
                        legacy_writer.main()

    def test_legacy_2025_path_remains_eligible(self):
        legacy_writer.guard_legacy_2026_target(
            2025,"QQ Historical Invoice Backfill")

    def test_preview_oauth_uses_readonly_scope(self):
        readonly=writer.google_sheet_scopes("PREVIEW")
        self.assertEqual(readonly,[
            "https://www.googleapis.com/auth/spreadsheets.readonly"])
        self.assertNotIn("https://www.googleapis.com/auth/spreadsheets",readonly)

    def test_historical_apply_scope_is_separate_from_2026_hard_hold(self):
        self.assertEqual(writer.google_sheet_scopes("APPLY"),[
            "https://www.googleapis.com/auth/spreadsheets"])
        with self.assertRaisesRegex(
            RuntimeError,"QQ_2026_APPLY_HARD_HOLD_WRITER_EXCLUSION_UNVERIFIED"):
            writer.guard_2026_stage_apply("APPLY",2026,"QQ 2026 Invoice Backfill")

    def test_2025_legacy_route_and_2026_preview_remain_eligible(self):
        for mode,year,tab in (
            ("PREVIEW",2026,"QQ 2026 Invoice Backfill"),
            ("APPLY",2025,"QQ Historical Invoice Backfill"),
        ):
            writer.guard_2026_stage_apply(mode,year,tab)

    def test_unverified_mail_must_not_mutate_issued_month(self):
        mail=FakeMail({101:[attachment("209126000701")]})
        sheets=FakeSheet()
        run_writer(mail,sheets)
        self.assertEqual(sheets.qq[1][1],"")
        self.assertEqual(sheets.qq[1][9],"FILENAME_PARSED")


if __name__=="__main__":
    unittest.main()
