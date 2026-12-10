import datetime as dt
import sqlite3
import unittest
from unittest.mock import patch

import th_qq_schedule_recovery as recovery

NOW = dt.datetime(2026, 12, 2, 18, tzinfo=dt.timezone.utc)


def record(age, run_id, event="schedule", state="completed", conclusion="success"):
    stamp = (NOW - dt.timedelta(minutes=age)).isoformat()
    return dict(id=run_id, event=event, status=state, conclusion=conclusion,
                head_branch="main", created_at=stamp, updated_at=stamp)


class THRecoveryTest(unittest.TestCase):
    def test_time_boundary(self):
        for age, expected in [(89, "RECENT_RUN"), (90, "MISSED_TICKS")]:
            result = recovery.assess(recovery.QQ_SYNC, [record(age, 1)], NOW, lambda *_: "SYNC")
            self.assertEqual(result, (expected, 1))

    def test_opt_in_css_gap_and_default_boundary(self):
        gap = dt.timedelta(minutes=45)
        for age, expected in [(44, "RECENT_RUN"), (45, "MISSED_TICKS"), (60, "MISSED_TICKS")]:
            self.assertEqual(recovery.assess(recovery.CSS_SOURCE, [record(age, 1)], NOW,
                                            lambda *_: "SYNC", gap=gap), (expected, 1))
        self.assertEqual(recovery.assess(recovery.CSS_SOURCE, [record(45, 1)], NOW,
                                        lambda *_: "SYNC"), ("RECENT_RUN", 1))

    def test_recent_green_requires_actual_job_proof(self):
        for workflow in recovery.COMPANIONS:
            self.assertEqual(recovery.assess(workflow, [record(5, 1)], NOW,
                                            lambda *_: "UNVERIFIED"), ("EVIDENCE_MISSING", 1))

    def test_opt_in_cooldown_preserves_unique_anchor(self):
        gap = dt.timedelta(minutes=45)
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE attempts (workflow TEXT, anchor INTEGER, at REAL, PRIMARY KEY(workflow,anchor))")
            self.assertTrue(recovery.reserve(db, recovery.CSS_SOURCE, 1, NOW, gap=gap))
            self.assertFalse(recovery.reserve(db, recovery.CSS_SOURCE, 2, NOW + dt.timedelta(minutes=44), gap=gap))
            self.assertFalse(recovery.reserve(db, recovery.CSS_SOURCE, 1, NOW + gap, gap=gap))
            self.assertTrue(recovery.reserve(db, recovery.CSS_SOURCE, 2, NOW + gap, gap=gap))

    def test_body_sync_blocks_css_recovery(self):
        calls = []
        def recent(name):
            calls.append(name)
            return [record(1, 9, state="in_progress")] if name == "css-web-body-sync.yml" else []
        with patch.object(recovery, "recent_runs", side_effect=recent), \
             patch.object(recovery, "api", return_value={"total_count": 0, "workflow_runs": []}):
            self.assertTrue(recovery.busy(recovery.CSS_SOURCE))
            self.assertIn("css-web-body-sync.yml", calls)
            calls.clear()
            self.assertFalse(recovery.busy(recovery.QQ_SYNC))
            self.assertNotIn("css-web-body-sync.yml", calls)

    def test_active_or_failed_blocks_replay(self):
        for r, state in [(record(100, 1, state="pending"), "ACTIVE_OR_UNKNOWN_RUN"),
                         (record(100, 1, conclusion="failure"), "PREVIOUS_RUN_NEEDS_REVIEW")]:
            self.assertEqual(recovery.assess(recovery.CSS_SOURCE, [r], NOW)[0], state)

    def test_recent_manual_sync_can_recover_after_a_failed_schedule(self):
        runs = [record(150, 1, conclusion="failure"), record(20, 2, "workflow_dispatch")]
        self.assertEqual(recovery.assess(recovery.QQ_SYNC, runs, NOW, lambda *_: "SYNC"), ("RECENT_RUN", 2))

    def test_manual_probe_does_not_mask_a_missed_tick(self):
        runs = [record(300, 1), record(5, 2, "workflow_dispatch")]
        def verify(workflow, run):
            return "SYNC" if run["event"] == "schedule" else "NO_SYNC"
        self.assertEqual(recovery.assess(recovery.QQ_SYNC, runs, NOW, verify), ("MISSED_TICKS", 1))

    def test_missing_or_unproved_history(self):
        self.assertEqual(recovery.assess(recovery.CSS_SOURCE, [], NOW)[0], "NO_SCHEDULE_HISTORY")
        self.assertEqual(recovery.assess(recovery.QQ_SYNC, [record(100, 1)], NOW, lambda *_: "UNVERIFIED")[0],
                         "EVIDENCE_MISSING")

    def test_css_requires_unique_completed_collection_steps(self):
        steps = [dict(name=name, status="completed", conclusion="success")
                 for name in recovery.CSS_SOURCE_STEPS]
        job = dict(name="css-mail", status="completed", conclusion="success", steps=steps)
        with patch.object(recovery, "api", return_value=dict(total_count=1, jobs=[job])):
            self.assertEqual(recovery.proof(recovery.CSS_SOURCE, record(100, 1)), "SYNC")
            steps.append(steps[0])
            self.assertEqual(recovery.proof(recovery.CSS_SOURCE, record(100, 1)), "UNVERIFIED")

    def test_same_anchor_and_cooldown(self):
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE attempts (workflow TEXT, anchor INTEGER, at REAL, PRIMARY KEY(workflow,anchor))")
            self.assertTrue(recovery.reserve(db, recovery.CSS_SOURCE, 1, NOW))
            self.assertFalse(recovery.reserve(db, recovery.CSS_SOURCE, 2, NOW))
            later = NOW + recovery.GAP
            self.assertFalse(recovery.reserve(db, recovery.CSS_SOURCE, 1, later))
            self.assertTrue(recovery.reserve(db, recovery.CSS_SOURCE, 2, later))
            self.assertTrue(recovery.reserve(db, recovery.QQ_SYNC, 1, NOW))

    def test_preview_busy_and_changed_anchor_do_not_dispatch(self):
        with patch.object(recovery, "history", return_value=[]), patch.object(recovery, "assess") as assess, \
             patch.object(recovery, "busy") as busy, patch.object(recovery, "gh") as gh:
            assess.return_value = ("MISSED_TICKS", 123)
            recovery.check(recovery.QQ_SYNC, None, False)
            busy.assert_not_called()
            busy.return_value = True
            recovery.check(recovery.QQ_SYNC, None, True)
            busy.return_value = False
            assess.side_effect = [("MISSED_TICKS", 123), ("RECENT_RUN", 124)]
            recovery.check(recovery.QQ_SYNC, None, True)
            gh.assert_not_called()

    def test_unfiltered_feed_prevents_second_dispatch_during_index_lag(self):
        old = record(300, 1)
        running = record(5, 2, "workflow_dispatch", state="in_progress", conclusion=None)
        def filtered(path):
            if "/runs?" not in path:
                return {"state": "active", "path": ".github/workflows/" + recovery.QQ_SYNC}
            rows = [old] if "event=schedule" in path else []
            return {"workflow_runs": rows, "total_count": len(rows)}
        with patch.object(recovery, "api", side_effect=filtered), patch.object(recovery, "recent_runs", return_value=[running]):
            rows = recovery.history(recovery.QQ_SYNC)
            self.assertEqual(recovery.assess(recovery.QQ_SYNC, rows, NOW)[0], "ACTIVE_OR_UNKNOWN_RUN")
            self.assertTrue(recovery.busy(recovery.QQ_SYNC))

    def test_recent_feed_overrides_outdated_result_for_same_run(self):
        previous = record(200, 8)
        retry = dict(previous, status="in_progress", conclusion=None)
        def filtered(path):
            if "/runs?" not in path:
                return {"state": "active", "path": ".github/workflows/" + recovery.CSS_SOURCE}
            rows = [previous] if "event=schedule" in path else []
            return {"workflow_runs": rows, "total_count": len(rows)}
        with patch.object(recovery, "api", side_effect=filtered), patch.object(recovery, "recent_runs", return_value=[retry]):
            rows = recovery.history(recovery.CSS_SOURCE)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["status"], "in_progress")

    def test_allowlisted_dispatch_and_unknown_result(self):
        with patch.object(recovery, "history", return_value=[]), \
             patch.object(recovery, "assess", return_value=("MISSED_TICKS", 1)), \
             patch.object(recovery, "busy", return_value=False), patch.object(recovery, "reserve", return_value=True), \
             patch.object(recovery, "gh") as gh:
            for workflow in recovery.COMPANIONS:
                gh.return_value = "https://github.com/insk1285/Feishu/actions/runs/1234"
                self.assertEqual(recovery.check(workflow, None, True)["run_id"], 1234)
                args = ["workflow", "run", workflow, "--repo", recovery.REPO, "--ref", "main"]
                if workflow == recovery.QQ_SYNC:
                    args += ["-f", "mode=sync"]
                gh.assert_called_with(*args)
            gh.side_effect = RuntimeError("synthetic")
            self.assertEqual(recovery.check(recovery.QQ_SYNC, None, True)["state"], "DISPATCH_OUTCOME_UNKNOWN")


if __name__ == "__main__":
    unittest.main()
