"""Offline tests; never touch live Google Sheets."""
import contextlib
import io
import importlib.util
import os
from pathlib import Path
import unittest
from unittest.mock import patch, Mock
from googleapiclient.errors import HttpError
from httplib2 import Response

ROOT=Path(__file__).with_name("bi_mail_review_sync.py")
spec=importlib.util.spec_from_file_location("bi_mail_review_sync",ROOT)
app=importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)

class FakeValues:
    def __init__(self, records):
        self.records=records
        self.writes=[]
    def batchGet(self,spreadsheetId,ranges,valueRenderOption):
        return FakeExecute({"valueRanges":[{"range":rect,"majorDimension":"ROWS",
            "values":self.records.get(rect.split("!")[0].strip("'"),[])}
            for rect in ranges]})
    def batchUpdate(self,spreadsheetId,body):
        self.writes.append(("update",body))
        return FakeExecute({})
    def append(self,spreadsheetId,range,valueInputOption,insertDataOption,body):
        self.writes.append(("append",range,body["values"]))
        return FakeExecute({})

class FakeExecute:
    def __init__(self,result):
        self.result=result
    def execute(self):
        return self.result

class FakeSheets:
    def __init__(self,records):
        self.vals=FakeValues(records)
    def values(self):
        return self.vals

def source(uid,sender):
    row=[""]*21
    row[0]="3일"
    row[1]="10/22(목) 15:00"
    row[3]="Subject"
    row[8]=sender
    row[16]="subject"
    row[17]=uid
    row[20]="CUSTOMER_REVIEW"
    return row

def review(action,uid,sender,state="NOT_SUBMITTED"):
    return [action,sender,"10/22(목) 15:00",3,uid,"REVIEW_2D","",state,"2026-10-24","Subject"]

class ReviewSyncTests(unittest.TestCase):
    def run_case(self,records,write=False):
        fake=FakeSheets(records)
        with patch.object(app,"auth",return_value=fake),patch.dict(os.environ,{"DRY_RUN":"false" if write else "true"}):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                if write:
                    app.main()
                else:
                    app.main()
        return fake.vals.writes,out.getvalue()

    def test_read_quota_retries_only_before_writes(self):
        fake=FakeSheets({})
        original=fake.vals.batchGet
        quota=HttpError(Response({"status":"429"}),b"quota")
        with patch.object(fake.vals,"batchGet",side_effect=[Mock(execute=Mock(side_effect=quota)),original(app.BOOK,["'"+name+"'!"+rect for name,rect in ((app.REVIEW,"A2:J1250"),(app.SOURCE,"A2:U1000"),(app.MAIL,"A2:L5500"),(app.SENDERS,"A2:F1000"))],"UNFORMATTED_VALUE")]) as call, patch.object(app.time,"sleep") as sleep:
            self.assertEqual(app.read_inputs(fake),([],[],[],[]))
            self.assertEqual(call.call_count,2)
            sleep.assert_called_once_with(65)
        self.assertEqual(fake.vals.writes,[])

    def test_quota_exhausted_fails_closed(self):
        fake=FakeSheets({})
        quota=HttpError(Response({"status":"429"}),b"quota")
        with patch.object(fake.vals,"batchGet",return_value=Mock(execute=Mock(side_effect=quota))) as call, patch.object(app.time,"sleep") as sleep, patch.object(app,"auth",return_value=fake),patch.dict(os.environ,{"DRY_RUN":"false"}):
            with self.assertRaisesRegex(RuntimeError,"READ_QUOTA_HOLD"):
                app.main()
            self.assertEqual(call.call_count,3)
            self.assertEqual(sleep.call_count,2)
        self.assertEqual(fake.vals.writes,[])

    def test_misaligned_batch_fails_before_any_write(self):
        fake=FakeSheets({})
        for bad in ({"valueRanges":[]},{"valueRanges":[{"range":"'wrong'!A2:J1250"}]*4}):
            with self.subTest(bad=bad),patch.object(fake.vals,"batchGet",return_value=FakeExecute(bad)),patch.object(app,"auth",return_value=fake),patch.dict(os.environ,{"DRY_RUN":"false"}):
                with self.assertRaisesRegex(RuntimeError,"READ_ALIGNMENT_HOLD"):
                    app.main()
            self.assertEqual(fake.vals.writes,[])

    def test_non_quota_error_not_retried(self):
        fake=FakeSheets({})
        err=HttpError(Response({"status":"403"}),b"denied")
        with patch.object(fake.vals,"batchGet",return_value=Mock(execute=Mock(side_effect=err))) as call,patch.object(app.time,"sleep") as sleep:
            with self.assertRaises(HttpError):
                app.read_inputs(fake)
            self.assertEqual(call.call_count,1)
            sleep.assert_not_called()
        self.assertEqual(fake.vals.writes,[])

    def test_dry_run_does_not_write(self):
        records={app.REVIEW:[review("EXCLUDE_MAIL","inbox:1","a@test.com")],app.SOURCE:[source("inbox:1","a@test.com")],app.MAIL:[],app.SENDERS:[]}
        writes,out=self.run_case(records)
        self.assertEqual(writes,[])
        self.assertIn('"mail_exclusions_new": 1',out)

    def test_multiple_emails_from_one_sender_create_one_sender_exclusion(self):
        records={app.REVIEW:[review("EXCLUDE_SENDER","inbox:1","a@test.com"),review("EXCLUDE_SENDER","inbox:2","a@test.com")],app.SOURCE:[source("inbox:1","a@test.com"),source("inbox:2","a@test.com")],app.MAIL:[],app.SENDERS:[]}
        writes,out=self.run_case(records,True)
        sender=[w for w in writes if w[0]=="append" and app.SENDERS in w[1]]
        self.assertEqual(len(sender),1)
        self.assertEqual(len(sender[0][2]),1)
        self.assertIn('"synced": 2',out)

    def test_restore_existing_sender_flag(self):
        records={app.REVIEW:[review("RESTORE_SENDER","inbox:1","a@test.com")],app.SOURCE:[source("inbox:1","a@test.com")],app.MAIL:[],app.SENDERS:[[False,"a@test.com","exact"]]}
        writes,_=self.run_case(records,True)
        self.assertTrue(any(w[0]=="update" and any(app.SENDERS in d["range"] and d["values"]==[[True]] for d in w[1]["data"]) for w in writes))

    def test_new_uid_appears_without_overwriting_decision(self):
        records={app.REVIEW:[review("NONE","inbox:1","a@test.com")],app.SOURCE:[source("inbox:1","a@test.com"),source("inbox:2","b@test.com")],app.MAIL:[],app.SENDERS:[]}
        writes,_=self.run_case(records,True)
        add=[w for w in writes if w[0]=="append" and app.REVIEW in w[1]]
        self.assertEqual(len(add),1)
        self.assertEqual(len(add[0][2]),1)
        self.assertEqual(add[0][2][0][4],"inbox:2")
        self.assertEqual(add[0][2][0][2],"10/22(목) 15:00")
        self.assertEqual(add[0][2][0][9],"Subject")


    def test_conflicting_sender_actions_fail_closed(self):
        records={app.REVIEW:[review("EXCLUDE_SENDER","inbox:1","a@test.com"),review("RESTORE_SENDER","inbox:2","a@test.com")],app.SOURCE:[source("inbox:1","a@test.com"),source("inbox:2","a@test.com")],app.MAIL:[],app.SENDERS:[[False,"a@test.com","exact"]]}
        fake=FakeSheets(records)
        with patch.object(app,"auth",return_value=fake),patch.dict(os.environ,{"DRY_RUN":"false"}),contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,"Review actions blocked.*conflicting_sender_requests"):
                app.main()
        self.assertEqual(fake.vals.writes,[])

    def test_operational_sync_requires_a_passing_test_job(self):
        # No live Google/QQ use: verify CI dependency gate text only.
        workflow=(ROOT.parents[2]/".github"/"workflows"/"bi-mail-review-sync.yml").read_text()
        self.assertIn("  sync:\n    needs: test\n    if: ${{ github.event_name != 'pull_request' && needs.test.result == 'success'",workflow)
        self.assertIn("github.event.workflow_run.conclusion == 'success'",workflow)
        self.assertIn("github.event.workflow_run.head_branch == 'main'",workflow)

    def test_disposable_sheets_probe_requires_a_passing_test_job(self):
        workflow=(ROOT.parents[2]/".github"/"workflows"/"bi-mail-review-sync.yml").read_text()
        self.assertIn("  sheets_auth_probe:\n    needs: test\n    if: github.event_name == 'pull_request' && needs.test.result == 'success'",workflow)

    def test_backup_trigger_is_only_completed_verified_upstream_workflows(self):
        workflow=(ROOT.parents[2]/".github"/"workflows"/"bi-mail-review-sync.yml").read_text()
        self.assertIn("  workflow_run:\n    workflows: ['CSS Web Mail Body Sync', 'SFDC Three Report Mail Digestion']\n    types: [completed]",workflow)
        self.assertIn("github.event.workflow_run.name == 'CSS Web Mail Body Sync'",workflow)
        self.assertIn("github.event.workflow_run.name == 'SFDC Three Report Mail Digestion'",workflow)
        self.assertIn("github.event.workflow_run.head_branch == 'main'",workflow)
        self.assertIn("github.event.workflow_run.conclusion == 'success'",workflow)
        self.assertIn("    needs: test",workflow)
        self.assertIn("concurrency:\n  group: bi-mail-review-sync",workflow)

    def test_review_payload_and_decisions_are_not_changed_for_backup_trigger(self):
        workflow=(ROOT.parents[2]/".github"/"workflows"/"bi-mail-review-sync.yml").read_text()
        self.assertIn("DRY_RUN: ${{ github.event_name == 'workflow_dispatch' && inputs.dry_run && 'true' || 'false' }}",workflow)
        self.assertNotIn("mail.send",workflow)
        self.assertNotIn("sfdc save",workflow.lower())

    def test_synced_action_is_not_replayed(self):
        records={app.REVIEW:[review("EXCLUDE_MAIL","inbox:1","a@test.com","SYNCED:EXCLUDE_MAIL")],app.SOURCE:[source("inbox:1","a@test.com")],app.MAIL:[[False,"inbox:1"]],app.SENDERS:[]}
        writes,_=self.run_case(records,True)
        self.assertEqual(writes,[])

if __name__=="__main__":
    unittest.main()
