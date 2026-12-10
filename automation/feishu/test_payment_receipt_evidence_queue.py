#!/usr/bin/env python3
"""Credential-free receipt evidence queue tests; no customer rows and no writes."""
import unittest
from unittest.mock import Mock, patch
import requests
import payment_receipt_evidence_queue as queue
from payment_receipt_evidence_queue import (
    HEAD, parse_day, source_snapshot, build, assert_existing_qc,
)

INVOICE_HEAD=[
    "Invoice Number","Quotation ID","SFDC Quote ID","AMEA Project ID",
    "Institution","Invoice Date","Invoice Amount (KRW)",
]
RECEIPT_HEAD=[
    "Deposit Date","Customer Name","Amount (KRW)","CMS No.","Column 5",
    "Date","CMS No. [2]","Amount","Column 9","Date [2]",
    "Customer Name [2]","Amount [2]","CMS No. [3]",
]
OUTSTANDING_HEAD=[
    "Customer Name","ERP Invoice Number","Contact Person","Invoice Type",
    "PO Number","Project Number","CMS Invoice Number",
]
MANIFEST_HEAD=[
    "Source","Source Date","Synced At KST","Source ID",
    "Rows","Schema","Meaning",
]

def invoice(num, amount=1100, issued="2026-10-01"):
    return [num,"AMEA2026100101","","AMEA2026100101",
            "Synthetic",issued,"%s KRW" % amount]

def source(values):
    return [
        MANIFEST_HEAD,
        ["Payment Receipt","2026-10-31","2026-11-08T22:37:29+09:00",
         "synthetic",str(len(values)-1),"HEADER_MATCHED","Review"],
    ]

def rec(date=None, amount=None, number=None,
        date2=None, amount2=None, number2=None,
        date3=None, amount3=None, number3=None):
    row=[""]*13
    for di,ai,ci,d,a,n in [
        (0,2,3,date,amount,number),
        (5,7,6,date2,amount2,number2),
        (9,11,12,date3,amount3,number3),
    ]:
        row[di]=d or ""
        row[ai]=a if a is not None else ""
        row[ci]=n or ""
    return row

class ReceiptQueueTests(unittest.TestCase):
    def data(self):
        ids=["209126%06d" % x for x in range(101,114)]
        invoices=[INVOICE_HEAD]+[invoice(v) for v in ids]
        invoices[7][5]="2026-10-15"  # Pre-issuance receipt
        invoices[13][5]=""          # Issue date not available
        receipts=[
            RECEIPT_HEAD,
            rec("2026-10-20",1100,ids[0],
                "2026-10-20",2200,ids[1]+", "+ids[2],
                "2026-10-20",1100,ids[3]),
            rec("2026-10-21",1100,ids[3],
                "2026-10-22",1000,ids[4],
                "2026-09-01",1100,ids[6]),
            rec("2026-10-22",1100,ids[7],
                "2026-11-01",1100,ids[8],
                "2026-10-23",1100,ids[9]+"-01"),
            rec("",1100,ids[10],
                "2026-10-24","",ids[11],
                "2026-10-24",1100,ids[12]),
        ]
        outstanding=[
            OUTSTANDING_HEAD,
            ["","","","","","","209126000108"],
        ]
        return invoices,receipts,outstanding,source(receipts)

    def test_source_snapshot_and_date_formats(self):
        self.assertEqual(parse_day("2026-10-31").isoformat(),"2026-10-31")
        self.assertEqual(parse_day("27-Apr-26").isoformat(),"2026-04-27")
        self.assertEqual(parse_day("1-June-2026").isoformat(),"2026-06-01")
        self.assertEqual(parse_day("45980").isoformat(),"2025-11-19")
        a=self.data()
        self.assertEqual(source_snapshot(a[3],a[1]).isoformat(),"2026-10-31")
        broken=source(a[1]);broken[1][4]="9999"
        with self.assertRaisesRegex(RuntimeError,"RECEIPT_MANIFEST_ROW_PARITY_FAILED"):
            source_snapshot(broken,a[1])

    def test_all_classes_and_no_paid_inference(self):
        rows,counts=build(*self.data())
        self.assertEqual(rows[0],HEAD)
        self.assertEqual(len(rows),14)
        actual={r[0]:r for r in rows[1:]}
        def status(i):
            return actual["209126%06d" % i][9]
        self.assertEqual(status(101),"EXACT_AMOUNT_DATE_RECEIPT_CANDIDATE")
        self.assertEqual(status(102),"GROUPED_ALLOCATION_REVIEW")
        self.assertEqual(status(103),"GROUPED_ALLOCATION_REVIEW")
        self.assertEqual(status(104),"DUPLICATE_REFERENCE_REVIEW")
        self.assertEqual(status(105),"RECEIPT_AMOUNT_MISMATCH_REVIEW")
        self.assertEqual(status(106),"NO_RECEIPT_REFERENCE")
        self.assertEqual(status(107),"RECEIPT_BEFORE_ISSUANCE_REVIEW")
        self.assertEqual(status(108),"RECEIPT_OUTSTANDING_CONFLICT_REVIEW")
        self.assertEqual(status(109),"RECEIPT_AFTER_SNAPSHOT_REVIEW")
        self.assertEqual(status(110),"RECEIPT_CMS_SUFFIX_REVIEW")
        self.assertEqual(status(111),"RECEIPT_DATE_MISSING_REVIEW")
        self.assertEqual(status(112),"RECEIPT_AMOUNT_MISSING_REVIEW")
        self.assertEqual(status(113),"RECEIPT_DATE_MISSING_REVIEW")
        self.assertEqual(sum(counts.values()),13)
        self.assertTrue(all(row[12]=="OWNER_NOT_VERIFIED" and row[13]=="UNKNOWN"
                            for row in rows[1:]))
        self.assertEqual(actual["209126000108"][11],"YES")

    def test_suffixed_cms_with_amount_mismatch_is_amount_review(self):
        invoices,receipts,outstanding,manifest=self.data()
        invoices.append(invoice("209126000114",amount=1100))
        receipts.append(rec("2026-10-25",900,"209126000114-01"))
        manifest=source(receipts)
        rows,counts=build(invoices,receipts,outstanding,manifest)
        entry=next(row for row in rows[1:] if row[0]=="209126000114")
        self.assertEqual(entry[9],"RECEIPT_AMOUNT_MISMATCH_REVIEW")
        self.assertEqual(counts["RECEIPT_AMOUNT_MISMATCH_REVIEW"],2)
        self.assertEqual(entry[13],"UNKNOWN")

    def test_qc_crosscheck_fail_closed(self):
        rows,counts=build(*self.data())
        qc=[
            ["Invoice records",13],["Receipt linked invoice IDs",11],
            ["Receipt single-ID exact-amount candidates",1],
            ["Receipt grouped-allocation review",2],
            ["Receipt duplicate-ID review",1],
            ["Receipt amount mismatch review",1],
            ["Invoice-level verified paid count","UNKNOWN"],
        ]
        # This synthetic input includes additional date/cross-source exceptions,
        # so production parity intentionally remains fail-closed.
        with self.assertRaisesRegex(RuntimeError,"EXISTING_RECEIPT_QC_PARITY_FAILED"):
            assert_existing_qc(qc,rows,counts)
        for row in qc:
            if row[0]=="Receipt linked invoice IDs":
                row[1]=12
        self.assertEqual(counts["NO_RECEIPT_REFERENCE"],1)
        qc[-1][1]="1"
        with self.assertRaisesRegex(RuntimeError,"PAID_STATUS_NOT_PROVEN"):
            # Parity must pass before checking forbidden paid promotion.
            qc[2][1]=counts["EXACT_AMOUNT_DATE_RECEIPT_CANDIDATE"]
            qc[3][1]=counts["GROUPED_ALLOCATION_REVIEW"]
            qc[4][1]=counts["DUPLICATE_REFERENCE_REVIEW"]
            qc[5][1]=counts["RECEIPT_AMOUNT_MISMATCH_REVIEW"]
            assert_existing_qc(qc,rows,counts)


class ReceiptTransportTests(unittest.TestCase):
    def test_transient_read_recovers(self):
        read = Mock(side_effect=[requests.exceptions.ReadTimeout(),
                                 requests.exceptions.ConnectionError(), ["OK"]])
        sleep = Mock()
        self.assertEqual(queue.read_with_retry(read, "QC", sleep), ["OK"])
        self.assertEqual(read.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [5, 15])

    def test_nontransport_failure_is_not_retried(self):
        read = Mock(side_effect=RuntimeError("SHEETS_HTTP_403"))
        sleep = Mock()
        with self.assertRaisesRegex(RuntimeError, "SHEETS_HTTP_403"):
            queue.read_with_retry(read, "QC", sleep)
        read.assert_called_once()
        sleep.assert_not_called()

    def fixtures(self):
        invoices, receipts, outstanding, manifest = ReceiptQueueTests().data()
        rows, counts = build(invoices, receipts, outstanding, manifest)
        qc = [
            ["Invoice records", len(rows)-1],
            ["Receipt linked invoice IDs", len(rows)-1-counts["NO_RECEIPT_REFERENCE"]],
            ["Receipt single-ID exact-amount candidates", counts["EXACT_AMOUNT_DATE_RECEIPT_CANDIDATE"]],
            ["Receipt grouped-allocation review", counts["GROUPED_ALLOCATION_REVIEW"]],
            ["Receipt duplicate-ID review", counts["DUPLICATE_REFERENCE_REVIEW"]],
            ["Receipt amount mismatch review", counts["RECEIPT_AMOUNT_MISMATCH_REVIEW"]],
            ["Invoice-level verified paid count", "UNKNOWN"],
        ]
        sources = {
            "Payment & Tax Invoice": invoices,
            "Feishu Latest Receipts": receipts,
            "Feishu Latest Outstanding": outstanding,
            "Feishu Source Manifest": manifest,
            "Payment Reconciliation QC": qc,
            queue.TAB: rows,
        }
        metadata = {"sheets":[{"properties":{"title": title}} for title in sources]}
        return sources, metadata

    def test_exhausted_qc_get_prevents_any_write(self):
        sources, metadata = self.fixtures()
        session = Mock()
        def get(s, title, rng):
            if title == "Payment Reconciliation QC":
                raise requests.exceptions.ReadTimeout()
            return sources[title]
        with patch.object(queue, "request", return_value=metadata), \
             patch.object(queue, "value_range", side_effect=get) as reads, \
             patch.object(queue.time, "sleep") as sleep, \
             patch.object(queue, "write_once") as write:
            with self.assertRaisesRegex(RuntimeError, "TRANSPORT_EXHAUSTED_QC"):
                queue.run_queue(session)
        self.assertEqual(sum(c.args[1] == "Payment Reconciliation QC"
                             for c in reads.call_args_list), 3)
        self.assertEqual(sleep.call_count, 2)
        write.assert_not_called()

    def test_post_write_timeout_does_not_repeat_put(self):
        sources, metadata = self.fixtures()
        session = Mock()
        def get(s, title, rng):
            if title == queue.TAB and rng != "A1:O2000":
                raise requests.exceptions.ReadTimeout()
            return sources[title]
        with patch.object(queue, "request", return_value=metadata), \
             patch.object(queue, "value_range", side_effect=get), \
             patch.object(queue, "raw_readback", side_effect=requests.exceptions.ReadTimeout()), \
             patch.object(queue.time, "sleep"), \
             patch.object(queue, "write_once") as write:
            with self.assertRaisesRegex(RuntimeError, "TRANSPORT_EXHAUSTED_POST_WRITE"):
                queue.run_queue(session)
        write.assert_called_once()
        self.assertEqual(write.call_args.args[1], "PUT")

    def test_snapshot_drift_prevents_write(self):
        for tab in ("Feishu Source Manifest", "Payment Reconciliation QC"):
            with self.subTest(tab=tab):
                sources, metadata = self.fixtures()
                seen = 0
                def get(session, title, rng):
                    nonlocal seen
                    if title == tab:
                        seen += 1
                        if seen == 2:
                            return sources[title] + [["changed"]]
                    return sources[title]
                with patch.object(queue, "request", return_value=metadata), \
                     patch.object(queue, "value_range", side_effect=get), \
                     patch.object(queue, "write_once") as write:
                    with self.assertRaisesRegex(RuntimeError, "SOURCE_SNAPSHOT_CHANGED"):
                        queue.run_queue(Mock())
                write.assert_not_called()

    def test_full_readback_detects_same_class_amount_or_date_corruption(self):
        sources, metadata = self.fixtures()
        for col, value in ((3, 999), (4, "2026-10-01"), (13, 0)):
            with self.subTest(col=col):
                observed = [list(row) for row in sources[queue.TAB]]
                observed[1][col] = value
                with patch.object(queue, "request", return_value=metadata), \
                     patch.object(queue, "value_range", side_effect=lambda s,t,r: sources[t]), \
                     patch.object(queue, "raw_readback", return_value=observed), \
                     patch.object(queue, "write_once") as write:
                    with self.assertRaisesRegex(RuntimeError, "READBACK_VALUE_FAILED"):
                        queue.run_queue(Mock())
                write.assert_called_once()

    def test_full_readback_success_and_trailing_empty(self):
        sources, metadata = self.fixtures()
        with patch.object(queue, "request", return_value=metadata), \
             patch.object(queue, "value_range", side_effect=lambda s,t,r: sources[t]), \
             patch.object(queue, "raw_readback", return_value=sources[queue.TAB]), \
             patch.object(queue, "write_once") as write:
            queue.run_queue(Mock())
        write.assert_called_once()
        queue.assert_full_readback([[""] * 15], [[]])

    def test_missing_target_does_not_create_sheet(self):
        sources, metadata = self.fixtures()
        metadata["sheets"] = [s for s in metadata["sheets"]
                              if s["properties"]["title"] != queue.TAB]
        with patch.object(queue, "request", return_value=metadata), \
             patch.object(queue, "value_range", side_effect=lambda s,t,r: sources[t]), \
             patch.object(queue, "write_once") as write:
            with self.assertRaisesRegex(RuntimeError, "TARGET_MISSING"):
                queue.run_queue(Mock())
        write.assert_not_called()

    def test_preview_never_writes_and_reports_aggregate(self):
        sources, metadata = self.fixtures()
        observed = [list(row) for row in sources[queue.TAB]]
        observed[1][9] = "OLD_CLASS"
        with patch.object(queue, "request", return_value=metadata), \
             patch.object(queue, "value_range", side_effect=lambda s,t,r: sources[t]), \
             patch.object(queue, "raw_readback", return_value=observed), \
             patch.object(queue, "write_once") as write, \
             patch("builtins.print") as log:
            queue.run_queue(Mock(), preview=True)
        write.assert_not_called()
        payload = log.call_args.args[0]
        self.assertIn('"class_differences": 1', payload)
        self.assertIn('"target_writes": 0', payload)
        self.assertNotIn(observed[1][0], payload)

    def test_preview_missing_identity_holds_without_write(self):
        sources, metadata = self.fixtures()
        with patch.object(queue, "request", return_value=metadata), \
             patch.object(queue, "value_range", side_effect=lambda s,t,r: sources[t]), \
             patch.object(queue, "raw_readback", return_value=sources[queue.TAB][:-1]), \
             patch.object(queue, "write_once") as write:
            with self.assertRaisesRegex(RuntimeError, "PREVIEW_IDENTITY_HOLD"):
                queue.run_queue(Mock(), preview=True)
        write.assert_not_called()

    def test_uncertain_write_is_not_retried(self):
        session = Mock()
        session.request.side_effect = requests.exceptions.ReadTimeout()
        with self.assertRaises(requests.exceptions.ReadTimeout):
            queue.write_once(session, "PUT", "/values/synthetic", json={"values":[]})
        session.request.assert_called_once()

    def test_http_failure_write_is_not_retried(self):
        session = Mock()
        session.request.return_value = Mock(ok=False, status_code=503)
        with self.assertRaisesRegex(RuntimeError, "RECEIPT_WRITE_HTTP_503"):
            queue.write_once(session, "POST", ":batchUpdate", json={"requests":[]})
        session.request.assert_called_once()

if __name__=="__main__":
    unittest.main()
