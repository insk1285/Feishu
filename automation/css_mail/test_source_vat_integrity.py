#!/usr/bin/env python3
"""Offline regressions: genuine QQ key format, timezone-safe freshness, net-of-VAT BI."""
import datetime as dt
import unittest
from unittest.mock import Mock, patch
import incremental_sync as sheets

from mail_checkpoint_health_audit import valid_ingest_key, live_source_unhealthy
from project_lifecycle_refresh import latest_source_timestamp
from bi_service_reconcile import net_summary_from_gross_fact, CATEGORIES


class IntegrityTests(unittest.TestCase):
    def test_real_qq_ingest_key_shapes(self):
        self.assertTrue(valid_ingest_key("INBOX|1790000001|42442"))
        self.assertTrue(valid_ingest_key("Sent Messages|1790000001|22777"))
        for key in ("INBOX|bad|123", "INBOX|42", "INBOX|42|7|8", ""):
            self.assertFalse(valid_ingest_key(key))

    def test_historical_mail_archive_does_not_fail_fresh_cursor(self):
        # Legacy mail may be 11+ days behind; only active QQ cursor age gates.
        self.assertFalse(live_source_unhealthy(0, 0, 1.1, 24))
        self.assertTrue(live_source_unhealthy(1, 0, 1.1, 24))
        self.assertTrue(live_source_unhealthy(0, 1, 1.1, 24))
        self.assertTrue(live_source_unhealthy(0, 0, 24.1, 24))
        self.assertTrue(live_source_unhealthy(0, 0, None, 24))

    def test_qq_latest_uses_instant_not_offset_string(self):
        rows=[["2026-10-30T23:43:52+09:00"],["2026-10-30T20:24:42+00:00"]]
        self.assertEqual(dt.datetime(2026,10,30,20,24,42,tzinfo=dt.timezone.utc),
                         latest_source_timestamp(rows))
        self.assertIsNone(latest_source_timestamp([]))

    def test_net_summary_retains_10_percent_vat_exclusion(self):
        result=net_summary_from_gross_fact([
            ("mRNA",1100, 1100/1500),
            ("mRNA",2200, 2200/1500),
            ("WGS/WES",5500, 5500/1500),
        ])
        d={r[0]:r for r in result}
        self.assertEqual(len(CATEGORIES),len(result))
        self.assertEqual(["mRNA",2,3000],d["mRNA"][:3])
        self.assertEqual(["WGS/WES",1,5000],d["WGS/WES"][:3])
        self.assertAlmostEqual(2.0,d["mRNA"][3],places=6)

    def test_vat_noninteger_and_bad_service_fail_closed(self):
        with self.assertRaisesRegex(RuntimeError,"VAT_NET_NOT_EXACT_INTEGER"):
            net_summary_from_gross_fact([("mRNA",1,0.001)])
        with self.assertRaisesRegex(RuntimeError,"INVALID_GROSS_FACT_RECORD"):
            net_summary_from_gross_fact([("Not a real category",1100,0.7)])


class SheetsQuotaTests(unittest.TestCase):
    def response(self, code, retry_after=None):
        r = Mock(status_code=code, ok=code == 200, content=b"{}", headers={})
        if retry_after is not None:
            r.headers["Retry-After"] = retry_after
        r.json.return_value = {"values": []} if code == 200 else {"error": {"status": "RESOURCE_EXHAUSTED"}}
        return r

    def test_get_retry_recovers_and_respects_retry_after(self):
        session = Mock()
        session.request.side_effect = [self.response(429, "25"), self.response(200)]
        with patch.object(sheets.time, "sleep") as sleep, patch.object(sheets.random, "uniform", return_value=0):
            self.assertEqual(sheets.api(session, "GET", "synthetic"), {"values": []})
        self.assertEqual(session.request.call_count, 2)
        sleep.assert_called_once_with(25)

    def test_get_quota_retry_is_bounded(self):
        session = Mock()
        session.request.return_value = self.response(429)
        with patch.object(sheets.time, "sleep") as sleep, patch.object(sheets.random, "uniform", return_value=0):
            with self.assertRaisesRegex(RuntimeError, "HTTP=429"):
                sheets.api(session, "GET", "synthetic")
        self.assertEqual(session.request.call_count, 4)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [10, 20, 40])

    def test_no_mutation_or_other_error_retry(self):
        for method, code in [("POST", 429), ("PUT", 429), ("PATCH", 429),
                             ("DELETE", 429), ("GET", 403), ("GET", 503)]:
            with self.subTest(method=method, code=code):
                session = Mock()
                session.request.return_value = self.response(code)
                with patch.object(sheets.time, "sleep") as sleep:
                    with self.assertRaises(RuntimeError):
                        sheets.api(session, method, "synthetic")
                session.request.assert_called_once()
                sleep.assert_not_called()

    def test_unsupported_retry_after_fails_closed(self):
        for header in ("61", "invalid", "999999", "-1"):
            session = Mock()
            session.request.return_value = self.response(429, header)
            with patch.object(sheets.time, "sleep") as sleep:
                with self.assertRaisesRegex(RuntimeError, "HTTP=429"):
                    sheets.api(session, "GET", "synthetic")
            session.request.assert_called_once()
            sleep.assert_not_called()

    def test_shadow_read_uses_retry_and_append_does_not(self):
        from mail_shadow_load import call
        session=Mock()
        session.request.side_effect=[self.response(429,"60"),self.response(200)]
        with patch.object(sheets.time,"sleep") as sleep:
            self.assertEqual(call(session,"GET","/values/synthetic"),{"values":[]})
        sleep.assert_called_once_with(60)
        self.assertEqual(session.request.call_args.kwargs["timeout"],90)
        session=Mock()
        session.request.return_value=self.response(429)
        with patch.object(sheets.time,"sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError,"HTTP=429"):
                call(session,"POST","/values/synthetic:append",json={"values":[["x"]]})
        session.request.assert_called_once()
        sleep.assert_not_called()

    def test_transport_failure_not_retried(self):
        session = Mock()
        session.request.side_effect = TimeoutError("synthetic")
        with patch.object(sheets.time, "sleep") as sleep:
            with self.assertRaises(TimeoutError):
                sheets.api(session, "GET", "synthetic")
        session.request.assert_called_once()
        sleep.assert_not_called()


if __name__=="__main__":
    unittest.main()
