"""Synthetic backend only; never connects to Sheets or Drive."""
import copy
import unittest
from contextlib import contextmanager
from canonical_thread_recovery_contract import Approval, build_plan, digest, execute_contract

SH=["s"+str(i) for i in range(18)]
TH=["t"+str(i) for i in range(27)]

def fixture():
    s=[""]*18
    s[0]="INBOX|7|9";s[1]="<synthetic@example.org>";s[2]="9";s[3]="INBOX";s[4]="7"
    s[5]="2026-12-01";s[9]="Synthetic";s[16]="<parent@example.org>";s[17]="<ref@example.org>"
    t=[""]*27;t[0]="imap:"+s[0];t[1]="CSS Git Ingest";t[2]="2";t[4]="INBOX";t[5]="9";t[6]="7"
    t[7]=s[1];t[8]=s[5];t[14]=s[9]
    return ([SH,s],[TH,t],[[]])

class FakeBackend:
    def __init__(self):
        self.snapshot=fixture();self.events=[];self.archive=None
        self.exclusive=True;self.bad_archive=False;self.drift=False
        self.write_error=False;self.bad_readback=False;self.readback_error=False
    @contextmanager
    def exclusive_window(self):
        self.events.append("lock")
        try:yield self.exclusive
        finally:self.events.append("unlock")
    def read_snapshot(self):
        self.events.append("read")
        if self.readback_error and "write" in self.events:raise OSError()
        if self.drift and self.archive is not None and "write" not in self.events:
            self.snapshot[1][1][22]="changed"
        return copy.deepcopy(self.snapshot)
    def archive_create(self,data):
        self.events.append("archive");self.archive=copy.deepcopy(data);return "synthetic"
    def archive_read(self,archive_id):
        self.events.append("archive_read");return {} if self.bad_archive else copy.deepcopy(self.archive)
    def batch_update_once(self,payload):
        self.events.append("write")
        assert payload["valueInputOption"]=="RAW"
        for item in payload["data"]:
            address=item["range"].split("!")[-1]
            assert address in ("W2","X2")
            col=22 if address[0]=="W" else 23
            value=item["values"][0][0]
            self.snapshot[1][1][col]=value
            row=self.snapshot[2][0]
            row.extend([""]*max(0,col-21-len(row)))
            row[col-22]=value
        if self.bad_readback:self.snapshot[1][1][14]="unexpected mutation"
        if self.write_error:raise OSError("ambiguous")

def approved(b):
    plan,_=build_plan(b.snapshot,SH,TH)
    return Approval(digest(plan),plan["rows"],plan["cells"])

class RecoveryContractTests(unittest.TestCase):
    def run_recovery(self,b,a=None):
        return execute_contract(b,approved(b) if a is None else a,SH,TH)
    def test_archive_first_and_readback(self):
        b=FakeBackend()
        result=self.run_recovery(b)
        self.assertEqual(result,{"status":"VERIFIED","writes":1,"cells":2,"rows":1,"archive_verified":True})
        self.assertEqual(b.events,["lock","read","archive","archive_read","read","write","read","unlock"])
        self.assertEqual(b.snapshot[1][1][22:24],b.snapshot[0][1][16:18])
        self.assertEqual(len(b.archive["preimage"]),2)
        self.assertTrue(all(c["before"]=="" for c in b.archive["preimage"]))
    def test_missing_or_stale_approval_blocks(self):
        b=FakeBackend();a=approved(b)
        b.snapshot[0][1][16]="<different@example.org>"
        with self.assertRaisesRegex(RuntimeError,"APPROVAL_MISMATCH"):self.run_recovery(b,a)
        self.assertNotIn("archive",b.events);self.assertNotIn("write",b.events)
    def test_wrong_count_blocks(self):
        b=FakeBackend();a=approved(b)
        with self.assertRaisesRegex(RuntimeError,"APPROVAL_MISMATCH"):
            self.run_recovery(b,Approval(a.plan_sha256,1,3))
        self.assertNotIn("write",b.events)
    def test_no_exclusive_window(self):
        b=FakeBackend();b.exclusive=False
        with self.assertRaisesRegex(RuntimeError,"EXCLUSIVE_WINDOW"):self.run_recovery(b)
        self.assertEqual(b.events,["lock","unlock"])
    def test_archive_failure_blocks(self):
        b=FakeBackend();b.bad_archive=True
        with self.assertRaisesRegex(RuntimeError,"ARCHIVE_READBACK"):self.run_recovery(b)
        self.assertNotIn("write",b.events)
    def test_preflight_drift_blocks(self):
        b=FakeBackend();b.drift=True
        with self.assertRaisesRegex(RuntimeError,"PREFLIGHT_DRIFT"):self.run_recovery(b)
        self.assertNotIn("write",b.events)
    def test_ambiguous_write_not_retried(self):
        b=FakeBackend();b.write_error=True
        with self.assertRaisesRegex(RuntimeError,"WRITE_OUTCOME_UNKNOWN"):self.run_recovery(b)
        self.assertEqual(b.events.count("write"),1)
    def test_collateral_change_fails_readback(self):
        b=FakeBackend();b.bad_readback=True
        with self.assertRaisesRegex(RuntimeError,"READBACK_MISMATCH"):self.run_recovery(b)
        self.assertEqual(b.events.count("write"),1)
    def test_unavailable_readback_not_retried(self):
        b=FakeBackend();b.readback_error=True
        with self.assertRaisesRegex(RuntimeError,"READBACK_UNAVAILABLE"):self.run_recovery(b)
        self.assertEqual(b.events.count("write"),1)
    def test_idempotent_repreview_no_write(self):
        b=FakeBackend();self.run_recovery(b);b.events=[]
        self.assertEqual(self.run_recovery(b),{"status":"NO_CHANGES","writes":0})
        self.assertNotIn("archive",b.events);self.assertNotIn("write",b.events)
    def test_formula_blank_blocks_plan(self):
        b=FakeBackend();b.snapshot[2][0].append('=""')
        with self.assertRaisesRegex(RuntimeError,"PREVIEW_BLOCKED"):self.run_recovery(b)
        self.assertNotIn("write",b.events)

if __name__=="__main__":unittest.main()
