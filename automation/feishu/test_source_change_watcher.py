#!/usr/bin/env python3
"""Offline tests for the 10-minute source change watcher (no network)."""
import pathlib
import re
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import datetime as dt  # noqa: E402
from source_change_watcher import COMPONENTS, UNAVAILABLE, decide, minutes_since  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
W = ROOT / ".github/workflows"
BASE = {"feishu_source_sheet": "a", "online_project": "b", "css_revenue_sheet": "c"}


class Decide(unittest.TestCase):
    def test_first_run_records_baseline_without_dispatch(self):
        state, dispatch, save, _ = decide({}, BASE, False)
        self.assertEqual((state, dispatch, save), ("BASELINE_RECORDED", False, BASE))

    def test_unchanged_does_not_dispatch(self):
        state, dispatch, save, changed = decide(BASE, dict(BASE), False)
        self.assertEqual((state, dispatch, changed), ("UNCHANGED", False, []))
        self.assertEqual(save, BASE)

    def test_change_dispatches_and_names_component(self):
        cur = dict(BASE, online_project="b2")
        state, dispatch, save, changed = decide(BASE, cur, False)
        self.assertEqual((state, dispatch, changed), ("CHANGED_DISPATCH", True, ["online_project"]))
        self.assertEqual(save["online_project"], "b2")

    def test_busy_writer_keeps_old_state_so_change_is_retried(self):
        cur = dict(BASE, feishu_source_sheet="a2")
        state, dispatch, save, _ = decide(BASE, cur, True)
        self.assertEqual((state, dispatch, save), ("CHANGED_WRITER_BUSY", False, None))

    def test_unavailable_component_neither_triggers_nor_overwrites(self):
        cur = dict(BASE, css_revenue_sheet=UNAVAILABLE)
        state, dispatch, save, _ = decide(BASE, cur, False)
        self.assertEqual((state, dispatch), ("UNCHANGED", False))
        self.assertEqual(save["css_revenue_sheet"], "c")

    def test_all_unavailable_saves_nothing(self):
        cur = {n: UNAVAILABLE for n in COMPONENTS}
        self.assertEqual(decide(BASE, cur, False)[:3], ("ALL_SOURCES_UNAVAILABLE", False, None))


class Cooldown(unittest.TestCase):
    def test_feishu_change_waits_20_minutes_after_last_run(self):
        cur = dict(BASE, online_project="b2")
        self.assertEqual(decide(BASE, cur, False, 10)[:3], ("CHANGED_COOLDOWN", False, None))
        self.assertEqual(decide(BASE, cur, False, 25)[:2], ("CHANGED_DISPATCH", True))

    def test_css_sheet_change_waits_60_minutes_after_last_run(self):
        cur = dict(BASE, css_revenue_sheet="c2")
        self.assertEqual(decide(BASE, cur, False, 30)[:3], ("CHANGED_COOLDOWN", False, None))
        self.assertEqual(decide(BASE, cur, False, 61)[:2], ("CHANGED_DISPATCH", True))

    def test_ready_feishu_change_also_consumes_a_pending_css_change(self):
        cur = dict(BASE, online_project="b2", css_revenue_sheet="c2")
        state, dispatch, save, changed = decide(BASE, cur, False, 30)
        self.assertEqual((state, dispatch), ("CHANGED_DISPATCH", True))
        self.assertEqual(save["css_revenue_sheet"], "c2")
        self.assertEqual(changed, ["online_project", "css_revenue_sheet"])

    def test_unknown_age_does_not_block(self):
        cur = dict(BASE, css_revenue_sheet="c2")
        self.assertEqual(decide(BASE, cur, False, None)[:2], ("CHANGED_DISPATCH", True))

    def test_minutes_since(self):
        now = dt.datetime(2026, 12, 8, 14, 0, tzinfo=dt.timezone.utc)
        self.assertEqual(minutes_since("2026-12-08T13:45:00Z", now), 15)
        self.assertIsNone(minutes_since(None, now))


class WorkflowContract(unittest.TestCase):
    def setUp(self):
        self.text = (W / "feishu-source-change-watcher.yml").read_text(encoding="utf-8")

    def test_ten_minute_schedule_off_writer_minutes(self):
        import sys
        sys.path.insert(0, str(W.parents[1] / "automation" / "ops"))
        from scheduler import SCHEDULE, DISPATCH
        self.assertEqual(re.findall(r"cron:\s*['\"]([^'\"]+)['\"]", self.text), [])
        self.assertEqual(SCHEDULE["feishu-source-change-watcher.yml"], ["6-59/10 * * * *"])
        self.assertEqual(DISPATCH["feishu-source-change-watcher.yml"], {"dispatch": "true"})

    def test_dispatches_only_main_schedule_or_explicit_manual(self):
        self.assertIn("WATCHER_AUTO_DISPATCH: ${{ (github.event_name == 'schedule'", self.text)
        self.assertIn("actions: write", self.text)
        self.assertIn("github.ref == 'refs/heads/main'", self.text)

    def test_unified_keeps_its_own_schedule_and_no_workflow_run(self):
        unified = (W / "feishu-sources-unified.yml").read_text(encoding="utf-8")
        head = unified.split("permissions:", 1)[0]
        self.assertIn("schedule:", head)
        self.assertNotIn("workflow_run:", head)


if __name__ == "__main__":
    unittest.main()
