import datetime as dt
import unittest
from revenue_source_authority import build, krw, verify_written
from unittest.mock import Mock
import requests

NOW=dt.datetime(2026,10,30,21,0,tzinfo=dt.timezone(dt.timedelta(hours=9)))
L=[["Month","Actual Invoice KRW","Pending Verified KRW","Forecast KRW",
     "Combined KRW (verified + estimate)","Invoice Count"],
   ["2026-10","₩158,541,900","₩0","₩21,152,370","₩179,694,270","48"]]
N=[["Month","Issued Invoice Gross KRW (VAT incl)",
     "Issued Net Revenue KRW (VAT excl)","Issued Net Revenue kUSD @1500",
     "Issued Invoice Count","Verified Pending KRW (VAT basis unverified)",
     "Forecast KRW (estimate, separate)","Verified At KST","Evidence State"],
   ["2026-10","158541900","144129000","96.086","48","0","21152370",
    "2026-10-30 19:02:57 KST",
    "INVOICE_FILENAME_VERIFIED_NET;PENDING_VAT_UNVERIFIED"]]
H=[["2026-10 ACTUAL · PENDING · FORECAST RECONCILIATION","KRW","Interpretation"],
   ["Actual (issued invoice)","82137000","35 original invoice filename records; not payments"]]
Q=[["invoice_month","invoice_count","project_count","total_amount_krw"],
   ["2026-10","24","23","56,633,500 KRW"]]
C=[["TAX INVOICE COMPLETENESS AUDIT","Value","Interpretation"],
   ["October invoice count","24","Count original invoice numbers"]]

class SourceAuthorityTests(unittest.TestCase):
    def test_legacy_snapshot_explicitly_non_authoritative(self):
        r=build(L,N,H,Q,C,NOW)
        self.assertEqual(len(r),6)
        self.assertEqual(r[1][7],"YES")
        self.assertEqual(r[2][7],"YES")
        self.assertEqual(r[2][4],144129000)
        self.assertTrue(all(x[7]=="NO" for x in r[3:]))
        self.assertTrue(all(x[6]=="STALE_SOURCE_DO_NOT_USE" for x in r[3:]))
        self.assertEqual([x[3] for x in r[3:]],[35,24,24])
    def test_net_and_gross_mismatch_fails_closed(self):
        v=[x.copy() for x in N];v[1][1]="158541899"
        with self.assertRaisesRegex(ValueError,"PARITY"):build(L,v,H,Q,C,NOW)
    def test_no_legacy_does_not_invent_clean_sources(self):
        r=build(L,N,[],[],[],NOW)
        self.assertEqual(r[-1][6],"REVIEW_REQUIRED")
        self.assertEqual(r[-1][7],"NO")
    def test_november_does_not_inherit_october_source(self):
        next_month=dt.datetime(2026,11,1,0,30,tzinfo=dt.timezone(dt.timedelta(hours=9)))
        rows=build(L,N,H,Q,C,next_month)
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[1][0],"2026-11")
        self.assertEqual(rows[1][2],"CURRENT_MONTH_NOT_PUBLISHED")
        self.assertEqual(rows[1][7],"NO")
        self.assertEqual(rows[1][6],"SOURCE_NOT_READY")
        self.assertNotEqual(rows[1][4],158541900)

    def test_verified_zero_november_is_not_invented_and_legacy_october_excluded(self):
        next_month=dt.datetime(2026,11,1,0,30,tzinfo=dt.timezone(dt.timedelta(hours=9)))
        l=[*L,["2026-11","0","","","","0"]]
        n=[*N,["2026-11","0","0","0.000","0","","",
                 "2026-11-01 00:29:00 KST",
                 "INVOICE_FILENAME_VERIFIED_NET;PENDING_VAT_UNVERIFIED"]]
        rows=build(l,n,H,Q,C,next_month)
        self.assertEqual(rows[1][0],"2026-11")
        self.assertEqual(rows[1][2],"CANONICAL_ACTUAL_GROSS")
        self.assertEqual(rows[2][2],"CANONICAL_ISSUED_NET")
        self.assertEqual(rows[2][4],0)
        self.assertEqual(rows[2][7],"YES")
        self.assertFalse(any(x[1]=="Revenue 3-Way Audit 2026-10" for x in rows[1:]))

    def test_readback_transport_retry_does_not_rewrite(self):
        generated=build(L,N,H,Q,C,NOW)
        getter=Mock(side_effect=[requests.exceptions.ReadTimeout("private"), generated])
        sleep=Mock()
        self.assertEqual(verify_written(getter,generated,sleep),generated)
        self.assertEqual(getter.call_count,2)
        sleep.assert_called_once_with(5)
        blocked=Mock(side_effect=requests.exceptions.ConnectionError("private"))
        delays=Mock()
        with self.assertRaisesRegex(RuntimeError,"AUTHORITY_READBACK_TRANSPORT_EXHAUSTED"):
            verify_written(blocked,generated,delays)
        self.assertEqual(blocked.call_count,3)
        self.assertEqual([c.args[0] for c in delays.call_args_list],[5,15])

    def test_readback_count_amount_and_schema_conflicts_fail_closed(self):
        generated=build(L,N,H,Q,C,NOW)
        for column in (3,4,7):
            observed=[row.copy() for row in generated]
            observed[1][column]="DIFFERENT"
            getter=Mock(return_value=observed)
            with self.assertRaisesRegex(ValueError,"AUTHORITY_READBACK_ROW_MISMATCH"):
                verify_written(getter,generated,Mock())
            getter.assert_called_once()
        observed=[row.copy() for row in generated]
        observed[1].pop()
        with self.assertRaisesRegex(ValueError,"AUTHORITY_READBACK_ROW_MISMATCH"):
            verify_written(lambda:observed,generated,Mock())
        observed=[list(map(str,row)) for row in generated]
        self.assertEqual(verify_written(lambda:observed,generated,Mock()),observed)

    def test_gross_vat_excluded_separate_and_strict(self):
        self.assertEqual(krw("₩158,541,900"),158541900)
        self.assertEqual(krw("56,633,500 KRW"),56633500)
        with self.assertRaisesRegex(ValueError,"UNVERIFIED"):krw("UNKNOWN")

if __name__=="__main__":unittest.main()
