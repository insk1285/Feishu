"""Synthetic exact-label parser regression; no real mail or credentials."""
import unittest
import sys
import types
from unittest.mock import patch
with patch.dict(sys.modules,{"incremental_sync":types.ModuleType("incremental_sync")}):
    from quotation_approval_extract import labeled_quotation_fields

class Labels(unittest.TestCase):
    def test_amea_id_is_not_qid_name_and_suffix_is_exact(self):
        body=("Other AMEA2026010101 QID-2026-01-01-9999\n"
              "Quotation ID: AMEA2026111101-02\nQuotation Name: QID-2026-11-11-1001")
        self.assertEqual(labeled_quotation_fields(body),("AMEA2026111101-02","QID-2026-11-11-1001"))
        self.assertEqual(labeled_quotation_fields(body+"\n"+body),("AMEA2026111101-02","QID-2026-11-11-1001"))
    def test_unlabeled_or_conflicting_values_are_not_guessed(self):
        self.assertEqual(labeled_quotation_fields("AMEA2026111101 QID-2026-11-11-1001"),("",""))
        body="Quotation ID: AMEA2026111101\nQuotation Name: QID-2026-11-11-1001"
        self.assertEqual(labeled_quotation_fields(body+"\nQuotation ID: AMEA2026111101-02")[0],"")
        self.assertEqual(labeled_quotation_fields(body+"\nQuotation Name: QID-2026-11-11-1002")[1],"")

if __name__=="__main__":unittest.main()
