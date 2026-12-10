#!/usr/bin/env python3
"""Offline smoke tests for unified automation; no credentials and no API writes."""
import datetime as dt
import pathlib
import sys
import types
import unittest
from unittest.mock import MagicMock, patch
HERE=pathlib.Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
# Inject read-only service-client test stubs before importing business logic.
css=types.ModuleType("incremental_sync")
css.api=MagicMock()
css.authorize=MagicMock()
sys.modules["incremental_sync"]=css
import unified_followup_sync as q
import followup_priority as f
import mail_health as h

class BusinessRules(unittest.TestCase):
    def test_week_friday_thursday(self):
        self.assertEqual(q.week_start(dt.date(2026,10,22)),dt.date(2026,10,16))
        self.assertEqual(q.week_start(dt.date(2026,10,23)),dt.date(2026,10,23))
        self.assertEqual(q.week_start(dt.date(2027,1,1)),dt.date(2027,1,1))
    def test_record_keys(self):
        a={"id":"a0PTK00000zPtNz","name":"QID1"}
        b={"id":"a0PTK00000z8Xms","name":"QID1"}
        self.assertNotEqual(q.key(a),q.key(b))
        self.assertEqual(q.key(a),q.key(dict(a)))
    def test_active_display_requires_verified_status_and_keeps_zero(self):
        for col in ("O","P","Q"):
            self.assertEqual(q.dashboard_active_formula("'Weekly'!",col,2),
                f'=IF(AND(\'Weekly\'!R2="VERIFIED",\'Weekly\'!{col}2<>""),\'Weekly\'!{col}2,"미검증")')
        for col,row in (("G",2),("O",1),("P",True)):
            with self.assertRaises(ValueError):
                q.dashboard_active_formula("'Weekly'!",col,row)
    def test_active_cannot_be_inferred(self):
        self.assertNotIn("APPROVED","UNVERIFIED")
    def test_followup_closed_excluded(self):
        result=f.score("완료","긴급","2026-01-01","QC 확인")
        self.assertEqual(result,(0,"CLOSED"))
    def test_followup_priority(self):
        n,level=f.score("미검토","긴급","2026-01-01","QC 확인")
        self.assertGreaterEqual(n,65)
        self.assertEqual(level,"P0")
class HeartbeatReadbackTests(unittest.TestCase):
    def setUp(self):
        self.row=["CSS Mail","2026-11-30 16:20:00 KST","PASS","synthetic evidence"]

    def test_normal_write_no_extra_read(self):
        with patch.object(h,"put") as put, patch.object(h,"get") as get:
            h.publish_health("session",self.row)
            put.assert_called_once_with("session",h.DST,"Automation Health","A5",[self.row])
            get.assert_not_called()

    def test_conflict_exact_readback_no_second_write(self):
        with patch.object(h,"put",side_effect=RuntimeError("Sheets PUT HTTP=409 ABORTED")) as put, patch.object(h,"get",return_value=[self.row]) as get:
            h.publish_health("session",self.row)
            put.assert_called_once()
            get.assert_called_once_with("session",h.DST,"Automation Health","A5:D5")

    def test_conflict_different_or_empty_readback_fails_closed(self):
        for observed in ([],[["CSS Mail","older","PASS","synthetic evidence"]],[self.row[:-1]],[self.row+["extra"]]):
            with self.subTest(observed=observed), patch.object(h,"put",side_effect=RuntimeError("Sheets PUT HTTP=409 ABORTED")) as put, patch.object(h,"get",return_value=observed):
                with self.assertRaisesRegex(RuntimeError,"CSS_MAIL_HEALTH_409_READBACK_MISMATCH"):
                    h.publish_health("session",self.row)
                put.assert_called_once()

    def test_conflict_read_failure_and_other_http_fail_closed(self):
        with patch.object(h,"put",side_effect=RuntimeError("Sheets PUT HTTP=409 ABORTED")) as put, patch.object(h,"get",side_effect=RuntimeError("private")):
            with self.assertRaisesRegex(RuntimeError,"^CSS_MAIL_HEALTH_409_READBACK_UNAVAILABLE$"):
                h.publish_health("session",self.row)
            put.assert_called_once()
        with patch.object(h,"put",side_effect=RuntimeError("Sheets PUT HTTP=403 PERMISSION_DENIED")) as put, patch.object(h,"get") as get:
            with self.assertRaisesRegex(RuntimeError,"HTTP=403"):
                h.publish_health("session",self.row)
            put.assert_called_once()
            get.assert_not_called()

if __name__=="__main__":unittest.main()
