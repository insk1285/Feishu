#!/usr/bin/env python3
"""Offline evidence-only Quote count regression suite."""
import unittest
from unittest.mock import patch
import copy
import quote_weekly_source_parity as parity
from quote_weekly_source_parity import audit, HEAD_WEEK, HEAD_APPROVAL

def week(start,end,count):
    return [start,end,"FRI_THU_CSS_EXISTING","0","0","0",count,"0"]
def approval(week,number):
    return ["2026-10-31 10:00:00","AMEA2026103101",
            "QID-2026-10-31-000001",number,"APPROVED_TEXT",
            week+" ~ 2026-11-05"]

class WeeklyCoverageTests(unittest.TestCase):
    def setup_rows(self):
        weekly=[HEAD_WEEK,week("2026-10-30","2026-11-05","2"),
                week("2026-10-23","2026-10-29","")]
        approved=[HEAD_APPROVAL,approval("2026-10-30","a0P-1"),
                  approval("2026-10-30","a0P-2"),
                  approval("2026-10-30","a0P-2")]
        return weekly,approved

    def test_exact_evidence_and_unknown_not_zero(self):
        weekly,approved=self.setup_rows()
        result=audit(weekly,approved)
        self.assertEqual(result["weekly_source_rows"],2)
        self.assertEqual(result["verified_weeks"],1)
        self.assertEqual(result["coverage_gaps"],1)
        self.assertEqual(result["source_conflicts"],0)
        self.assertEqual(result["source_approved_sum"],2)
        self.assertEqual(result["immutable_approval_sum"],2)
        self.assertEqual(result["gap_weeks"],["2026-10-23"])
        unknown=next(x for x in result["weeks"]
                     if x["week_start"]=="2026-10-23")
        self.assertIsNone(unknown["source_approved_count"])
        self.assertTrue(result["zero_is_not_imputed"])

    def test_trailing_omitted_cells_remain_unverified(self):
        weekly,approved=self.setup_rows()
        weekly[2]=weekly[2][:6]  # Google values API trims trailing empty fields.
        result=audit(weekly,approved)
        self.assertEqual(result["coverage_gaps"],1)
        self.assertIsNone(result["weeks"][1]["source_approved_count"])
        self.assertEqual(result["weeks"][1]["status"],"UNVERIFIED_SOURCE_GAP")

    def test_zero_must_be_explicit_in_source(self):
        weekly,approved=self.setup_rows()
        weekly[2][6]="0"
        result=audit(weekly,approved)
        self.assertEqual(result["verified_weeks"],2)
        self.assertEqual(result["coverage_gaps"],0)

    def test_count_disagreement_is_conflict(self):
        weekly,approved=self.setup_rows()
        weekly[1][6]="1"
        result=audit(weekly,approved)
        self.assertEqual(result["source_conflicts"],1)
        self.assertEqual(result["weeks"][0]["status"],"WEEKLY_COUNT_SOURCE_CONFLICT")

    def test_missing_count_with_positive_evidence_is_not_zero(self):
        weekly,approved=self.setup_rows()
        approved.append(["2026-10-24","AMEA2026102401","QID","a0P-3",
                         "APPROVED_TEXT","2026-10-23 ~ 2026-10-29"])
        result=audit(weekly,approved)
        self.assertEqual(result["source_conflicts"],1)
        self.assertEqual(result["weeks"][1]["status"],
                         "MISSING_COUNT_WITH_APPROVAL_EVIDENCE")
        self.assertIsNone(result["weeks"][1]["source_approved_count"])

    def test_duplicate_week_fails(self):
        weekly,approved=self.setup_rows()
        weekly.append(weekly[1][:])
        with self.assertRaisesRegex(RuntimeError,"DUPLICATE_WEEKLY_SOURCE_WEEK"):
            audit(weekly,approved)

    def test_approval_outside_week_fails(self):
        weekly,approved=self.setup_rows()
        approved[1][5]="2026-10-29 ~ 2026-11-05"
        with self.assertRaisesRegex(RuntimeError,"APPROVAL_WEEK_RANGE_NOT_FRIDAY_THURSDAY"):
            audit(weekly,approved)

class SourceExtentTests(unittest.TestCase):
    class Response:
        ok = True
        def __init__(self, data):
            self.data = data
        def json(self):
            return self.data

    def catalog(self, weekly=2000, approvals=3000):
        return {"spreadsheetId": parity.SHEET, "sheets": [
            {"properties": {"title": name, "sheetId": sid,
                            "gridProperties": {"rowCount": n, "columnCount": 26}}}
            for name, sid, n in ((parity.WEEKLY, 1, weekly), (parity.APPROVALS, 2, approvals))]}

    def session(self, *catalogs):
        from unittest.mock import Mock
        session = Mock()
        session.get.side_effect = [self.Response(c) for c in catalogs]
        return session

    def test_reads_actual_extent_past_old_fixed_limits(self):
        catalog = self.catalog()
        session = self.session(catalog, catalog)
        # A synthetic approval beyond the former 1600-row cutoff must be read.
        weekly = [HEAD_WEEK, week("2026-10-30","2026-11-05","1")]
        approved = [HEAD_APPROVAL] + [approval("2026-10-30","a0P-1")]*1600
        with patch.object(parity, "read_values", side_effect=[weekly,approved]) as read:
            rows, extents = parity.read_full_sources(session)
            self.assertEqual([c.args[2] for c in read.call_args_list], ["A1:H2000","A1:F3000"])
        self.assertEqual(len(rows[1]),1601)
        self.assertEqual(extents[parity.APPROVALS],3000)
        self.assertEqual(parity.audit(*rows)["source_conflicts"],0)

    def test_extent_limit_holds_before_values_read(self):
        session = self.session(self.catalog(approvals=parity.MAX_GRID_ROWS+1))
        with patch.object(parity,"read_values") as read:
            with self.assertRaisesRegex(RuntimeError,"GRID_INVALID_OR_OUT_OF_BOUNDS"):
                parity.read_full_sources(session)
            read.assert_not_called()

    def test_duplicate_missing_and_wrong_book_rejected(self):
        for case in ("duplicate", "missing", "wrong_book", "columns", "same_id"):
            data = self.catalog()
            if case == "duplicate":
                data["sheets"].append(copy.deepcopy(data["sheets"][0]))
            elif case == "missing":
                data["sheets"].pop()
            elif case == "wrong_book":
                data["spreadsheetId"] = "synthetic-other"
            elif case == "columns":
                data["sheets"][1]["properties"]["gridProperties"]["columnCount"] = 5
            else:
                data["sheets"][1]["properties"]["sheetId"] = 1
            with self.subTest(case=case), self.assertRaises(RuntimeError):
                parity.source_extents(self.session(data))

    def test_changed_grid_fails_even_if_values_parse(self):
        session = self.session(self.catalog(), self.catalog(approvals=3001))
        with patch.object(parity,"read_values",side_effect=[[HEAD_WEEK],[HEAD_APPROVAL]]):
            with self.assertRaisesRegex(RuntimeError,"WEEKLY_SOURCE_GRID_CHANGED"):
                parity.read_full_sources(session)

    def test_response_outside_allocated_bounds_rejected(self):
        session = self.session(self.catalog(weekly=1))
        with patch.object(parity,"read_values",return_value=[HEAD_WEEK, ["extra"]]):
            with self.assertRaisesRegex(RuntimeError,"WEEKLY_SOURCE_RESPONSE_OUT_OF_BOUNDS"):
                parity.read_full_sources(session)


if __name__=="__main__":
    unittest.main()
