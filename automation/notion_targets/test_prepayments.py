import unittest

import prepayments as pp

HEAD = list(pp.SOURCE_HEAD)


def row(**kw):
    base = {"Customer Name": "Univ", "ERP Invoice Number": "100", "Contact Person": "Kim", "Project Number": "H1",
            "Quotation Number": "AMEA2026110001", "Invoice Date": "2026-11-03", "Invoice Amount": "1,100,000",
            "Payment Status": "10-Dec-2026", "Prepayment Fully Utilised?": "", "Remaining Prepayment (KRW)": "",
            "Credit Note Issued?": "", "Amount Recognised": "", "Cross-quote/ entity usage?": "", "Sales": "Taehoon"}
    base.update(kw)
    return base


class Classify(unittest.TestCase):
    def test_classes_and_checks(self):
        cases = [
            (row(**{"Prepayment Fully Utilised?": "Yes", "Amount Recognised": "1,100,000 recognised"}), "사용 완료", "정상"),
            (row(**{"Amount Recognised": "600,000 recognised\n500,000 recognised"}), "사용 완료", "완료 표시 누락"),
            (row(**{"Prepayment Fully Utilised?": "Yes", "Amount Recognised": "600,000 recognised"}), "일부 사용", "완료 표시 오류"),
            (row(**{"Amount Recognised": "600,000 recognised", "Remaining Prepayment (KRW)": "500,000"}), "일부 사용", "정상"),
            (row(**{"Amount Recognised": "600,000 recognised", "Remaining Prepayment (KRW)": "400,000"}), "일부 사용", "잔액 불일치"),
            (row(**{"Remaining Prepayment (KRW)": "1,100,000"}), "미사용", "정상"),
            (row(**{"Payment Status": ""}), "미입금", "정상"),
            (row(**{"Payment Status": "", "Amount Recognised": "100,000 recognised"}), "미입금", "미입금 사용"),
            (row(**{"Prepayment Fully Utilised?": "Cancelled", "Payment Status": ""}), "취소", "정상"),
        ]
        for r, cls, check in cases:
            f = pp.classify(r)
            self.assertEqual((f["분류"], f["확인"]), (cls, check), r)

    def test_fields(self):
        f = pp.classify(row(**{"Amount Recognised": "600,000 recognised",
                               "Cross-quote/ entity usage?": "AMEA2026110001, AMEA2026120002",
                               "Payment Status": "18-Sept-2026"}))
        self.assertEqual((f["송장 금액"], f["사용 금액"], f["잔액"]), (1100000.0, 600000, 500000))
        self.assertEqual(f["입금일"], "2026-09-18")
        self.assertEqual(f["송장일"], "2026-11-03")
        self.assertEqual(f["사용 프로젝트"], "AMEA2026120002")
        self.assertEqual(pp.day("1765324800000"), "2025-12-10")
        self.assertIsNone(pp.day("soon"))


class Source(unittest.TestCase):
    def values(self, *rows):
        return [HEAD] + [[r[h] for h in HEAD] for r in rows]

    def test_only_my_rows_and_schema(self):
        rows = pp.source_rows(self.values(row(), row(**{"Sales": "Juyeon", "ERP Invoice Number": "200"})), "Taehoon")
        self.assertEqual([r["ERP Invoice"] for r in rows], ["100"])
        with self.assertRaises(pp.N.StoreError):
            pp.source_rows([["Sales"]], "Taehoon")
        with self.assertRaises(pp.N.StoreError):
            pp.source_rows(self.values(row(), row()), "Taehoon")

    def test_plan(self):
        src = pp.source_rows(self.values(row(), row(**{"ERP Invoice Number": "101"})), "Taehoon")
        creates, updates = pp.plan(src, [])
        self.assertEqual((len(creates), updates), (2, []))
        existing = [{"record_id": "a", "fields": dict(src[0])},
                    {"record_id": "b", "fields": dict(src[1], **{"잔액": 1})},
                    {"record_id": "c", "fields": dict(src[1], **{"ERP Invoice": "gone"})}]
        creates, updates = pp.plan(src, existing)
        self.assertEqual(creates, [])
        self.assertEqual(updates, [("b", {"잔액": src[1]["잔액"]}), ("c", {"Sync": False})])


if __name__ == "__main__":
    unittest.main()
