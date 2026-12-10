#!/usr/bin/env python3
"""Synthetic, no-network checks of project reconciliation constraints."""
import sys
import unittest
from unittest.mock import Mock, patch
import payment_reconciliation_qc as qc
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from payment_reconciliation_qc import analyze, mapping, audit_receipt_candidates

def main():
    invoices = [["Invoice Number"], ["209126000964"], ["209126000963"]]
    feishu = [["Project ID", "Tax invoice unissued", "Payment outstanding"],
              ["X209SC26088039", "NO", "YES"], ["X209SC26096779", "YES", "NO"]]
    pairs, conflicts = mapping([["X", "H", "Status", "Evidence"],
                                ["X209SC26088039", "H209SC26088039", "VERIFIED", "Invoice 209126000964"],
                                ["X209SC26096779", "H209SC26096779", "UNVERIFIED", ""]])
    assert conflicts == 0 and pairs == {"X209SC26088039": "H209SC26088039"}
    stats, _, _ = analyze(invoices, feishu, [])
    assert stats["INVOICES"] == 2 and stats["OUTSTANDING_FLAG_PROJECTS"] == 1
    assert stats["VERIFIED_X_TO_H_BRIDGES"] == 0
    # Different ID namespaces are NOT interchangeable without explicit evidence.
    stats2, _, _ = analyze(invoices, feishu, [["X", "H", "Status", "Evidence"],
                         ["X209SC26088039", "H209SC26088039", "VERIFIED", "Document ID"],
                         ["X209SC26088039", "H209SC26012345", "VERIFIED", "Conflicting document"]])
    assert stats2["BRIDGE_CONFLICTS"] == 1 and stats2["VERIFIED_X_TO_H_BRIDGES"] == 0
    # Three side-by-side receipt tables: date, amount and CMS IDs must not
    # be read from the same column offset across all sections.
    receipts=[["Deposit Date","Customer Name","Amount (KRW)","CMS No.","Column 5",
               "Date","CMS No. [2]","Amount","Column 9","Date [2]",
               "Customer Name [2]","Amount [2]","CMS No. [3]"],
              ["45980","",1100,"209126000101",None,"8-Nov-26",
               "209126000102, 209126000103",3000,None,
               "2026-11-08","",900,"209126000104"],
              ["45980","",500,"209126000105",None,"2026-11-08",
               "209126000106",2000,None,"2026-11-08","",0,"209126000101"]]
    amounts={"209126000101":1100,"209126000102":1000,
             "209126000103":2000,"209126000104":900,
             "209126000105":800,"209126000106":2000}
    candidates=audit_receipt_candidates(receipts,amounts)
    assert candidates["RECEIPT_LINKED_INVOICE_IDS"]==6
    assert candidates["RECEIPT_DUPLICATE_REFERENCE_REVIEW"]==1
    assert candidates["RECEIPT_GROUPED_ALLOCATION_REVIEW"]==2
    assert candidates["RECEIPT_AMOUNT_MISMATCH_REVIEW"]==1
    assert candidates["RECEIPT_EXACT_AMOUNT_CANDIDATE"]==2
    bad=[row[:] for row in receipts]
    bad[0][12]="WRONG CMS COLUMN"
    try:
        audit_receipt_candidates(bad,amounts)
        assert False, "Expected source-schema fail closed"
    except RuntimeError as e:
        assert str(e)=="RECEIPT_SOURCE_HEADER_CHANGED"
    print("PAYMENT_RECONCILIATION_OFFLINE_TESTS_PASS")

class PublishSafetyTests(unittest.TestCase):
    def setUp(self):
        self.session = Mock()
        self.session.request.return_value = Mock(ok=True)
        self.stats = {"DUPLICATE_INVOICE_ID":0, "BRIDGE_CONFLICTS":0,
                      "INVOICE_SUBJECT_CONFLICTS":0}
        self.detail = [["H"]*12, ["synthetic"]+[""]*11]
        self.out = [[qc.TITLE,"synthetic","READ_ONLY_SOURCE / DERIVED_OUTPUT"],
                    ["Metric","Value","Meaning"],["Paid","UNKNOWN","No proof"]]
        self.props = {name:{"gridProperties":{"rowCount":10,"columnCount":12}}
                      for name in (qc.TITLE,qc.DETAIL_TITLE)}

    def publish(self):
        qc.publish_verified(self.session,self.props,self.stats,self.detail,self.out)

    def test_preview_preflight_never_writes(self):
        with patch.object(qc,"read_raw",side_effect=[self.detail,self.out]):
            plans,payload=qc.prepare_publish(self.session,self.props,self.stats,self.detail,self.out)
        self.assertEqual(len(plans),2)
        self.assertEqual(len(payload),2)
        self.session.request.assert_not_called()

    def test_conflict_blocks_before_any_read_or_write(self):
        for key in self.stats:
            with self.subTest(key=key), patch.object(qc,"read_raw") as read:
                self.stats[key] = 1
                with self.assertRaisesRegex(RuntimeError,"QC_CONFLICT"):
                    self.publish()
                read.assert_not_called()
                self.session.request.assert_not_called()
                self.stats[key] = 0

    def test_shrink_or_changed_header_blocks(self):
        for prior in (self.detail+[["extra"]], [["wrong"]]):
            with patch.object(qc,"read_raw",return_value=prior):
                with self.assertRaises(RuntimeError):
                    self.publish()
            self.session.request.assert_not_called()

    def test_two_outputs_one_batch_and_readback(self):
        with patch.object(qc,"read_raw",side_effect=[
                self.detail,self.out,self.detail,self.out]) as read:
            self.publish()
        self.session.request.assert_called_once()
        args = self.session.request.call_args
        self.assertEqual(args.args[0],"POST")
        self.assertTrue(args.args[1].endswith("/values:batchUpdate"))
        self.assertEqual(len(args.kwargs["json"]["data"]),2)
        self.assertEqual(args.kwargs["json"]["valueInputOption"],"RAW")
        self.assertEqual(read.call_count,4)

    def test_mismatch_after_write_not_retried(self):
        with patch.object(qc,"read_raw",side_effect=[
                self.detail,self.out,[self.detail[0],["changed"]]]):
            with self.assertRaisesRegex(RuntimeError,"QC_OUTPUT_READBACK_MISMATCH"):
                self.publish()
        self.session.request.assert_called_once()

    def test_uncertain_http_write_not_retried(self):
        self.session.request.return_value = Mock(ok=False,status_code=503)
        with patch.object(qc,"read_raw",side_effect=[self.detail,self.out]):
            with self.assertRaisesRegex(RuntimeError,"QC_WRITE_HTTP_503"):
                self.publish()
        self.session.request.assert_called_once()

    def test_receipt_manifest_count_and_identity(self):
        header = ["Source","Source Date","Synced At KST","Source ID","Rows","Schema"]
        row = ["Payment Receipt","2026-11-30","synthetic-time","synthetic-id",1,"HEADER_MATCHED"]
        receipt = [["header"],["synthetic"]]
        self.assertEqual(qc.receipt_manifest_row([header,row],receipt),row)
        for bad in (row[:4]+[2,row[5]],row[:5]+["REVIEW"]):
            with self.assertRaisesRegex(RuntimeError,"QC_RECEIPT_MANIFEST_PARITY"):
                qc.receipt_manifest_row([header,bad],receipt)
        with self.assertRaisesRegex(RuntimeError,"QC_RECEIPT_MANIFEST_IDENTITY"):
            qc.receipt_manifest_row([header,row,row],receipt)


if __name__ == "__main__":
    main()
    unittest.main()

