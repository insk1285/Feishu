import copy
from datetime import datetime, timedelta, timezone
import unittest
import mail_pipeline_recovery_plan as m

NOW = datetime(2026,12,4,5,50,tzinfo=timezone.utc)


def at(minutes):
    return (NOW-timedelta(minutes=minutes)).isoformat()


def run(name, start=25, end=22, event="schedule", conclusion="success"):
    return {"run_id": list(m.PIPELINES).index(name)+1, "event": event, "created_at": at(start),
            "updated_at": at(end), "run_status": "completed", "run_conclusion": conclusion,
            "stages": dict.fromkeys(m.PIPELINES[name][1], "STEP_SUCCESS")}


def report():
    runs = {name: run(name) for name in m.PIPELINES}
    runs[m.SOURCE] = run(m.SOURCE, 35, 30)
    runs[m.BODY] = run(m.BODY, 29, 26)
    runs[m.BI] = run(m.BI, 25, 22)
    return {"schema_version": 1, "checked_utc": at(0), "scope": "GITHUB_JOB_STEP_EVIDENCE_ONLY",
            "business_writes": 0, "dispatch_requests": 0,
            "pipelines": {k: {"state": "OBSERVED", "latest_run": r} for k,r in runs.items()}}


def target(r, name):
    return r["pipelines"][name]["latest_run"]


class RecoveryPlanTests(unittest.TestCase):
    def states(self, r):
        return {k:v["state"] for k,v in m.plan(r,NOW)["pipelines"].items()}

    def test_healthy_temporal_order_not_generation_proof(self):
        p=m.plan(report(), NOW)
        self.assertEqual(p["review_candidates"],0)
        self.assertTrue(p["time_order_is_not_source_generation_proof"])
        self.assertEqual(p["pipelines"][m.SOURCE]["state"],"SOURCE_PROVEN")
        self.assertEqual(p["pipelines"][m.BI]["state"],"STEP_SUCCESS_AFTER_UPSTREAM_TIME")

    def test_failure_after_collection_preserved_no_replay(self):
        r=report()
        s=target(r,m.SOURCE)
        s["run_conclusion"]="failure"
        s["stages"]["invoice"]="FAILED"
        s["stages"]["revenue"]="NOT_RUN"
        p=m.plan(r,NOW)
        self.assertEqual(p["pipelines"][m.SOURCE]["state"],"SOURCE_STEPS_OK_LATER_FAILURE")
        self.assertTrue(all(p["pipelines"][k]["state"]=="HOLD_UPSTREAM_SOURCE" for k in m.DEPENDENCIES))

    def test_failed_target_independent_replay_review_only(self):
        r=report()
        t=target(r,m.UNANSWERED)
        t["run_conclusion"]="failure"
        t["stages"]["unanswered_60d"]="FAILED"
        p=m.plan(r,NOW)
        self.assertEqual(p["pipelines"][m.UNANSWERED]["state"],"REVIEW_INDEPENDENT_WORKFLOW_REPLAY")
        self.assertEqual(p["pipelines"][m.UNANSWERED]["boundary"],"REVIEW_DECISION_LEDGER_WRITE")
        self.assertEqual((p["dispatch_requests"],p["business_writes"]),(0,0))

    def test_active_target_never_replay(self):
        r=report()
        target(r,m.UNANSWERED)["run_status"]="in_progress"
        self.assertEqual(self.states(r)[m.UNANSWERED],"WAIT_TARGET_ACTIVE")

    def test_active_source_blocks_downstream(self):
        r=report()
        target(r,m.SOURCE)["run_status"]="in_progress"
        self.assertEqual(self.states(r)[m.BODY],"HOLD_UPSTREAM_SOURCE")

    def test_manual_bi_green_not_write_proof(self):
        r=report()
        target(r,m.BI)["event"]="workflow_dispatch"
        self.assertEqual(self.states(r)[m.BI],"HOLD_MANUAL_MODE_UNVERIFIED")

    def test_trigger_gap_and_grace(self):
        r=report()
        target(r,m.UNANSWERED).update(created_at=at(45),updated_at=at(40))
        self.assertEqual(self.states(r)[m.UNANSWERED],"REVIEW_POSSIBLE_TRIGGER_GAP")
        target(r,m.SOURCE).update(created_at=at(12),updated_at=at(10))
        self.assertEqual(self.states(r)[m.UNANSWERED],"WAIT_TRIGGER_GRACE")

    def test_bi_dependency_failure(self):
        r=report()
        target(r,m.BODY)["stages"]["body_cache"]="FAILED"
        target(r,m.BODY)["run_conclusion"]="failure"
        self.assertEqual(self.states(r)[m.BI],"HOLD_UPSTREAM_DEPENDENCY")

    def test_cancelled_and_skipped_not_replay_candidates(self):
        r=report()
        target(r,m.UNANSWERED).update(run_conclusion="cancelled")
        target(r,m.UNANSWERED)["stages"]["unanswered_60d"]="CANCELLED"
        self.assertEqual(self.states(r)[m.UNANSWERED],"HOLD_SKIPPED_CANCELLED_OR_UNLOCALIZED")
        target(r,m.UNANSWERED).update(run_conclusion="success")
        target(r,m.UNANSWERED)["stages"]["unanswered_60d"]="NOT_RUN"
        self.assertEqual(self.states(r)[m.UNANSWERED],"HOLD_SKIPPED_CANCELLED_OR_UNLOCALIZED")

    def test_stale_malformed_future_report_fails_closed(self):
        for patch in ({"checked_utc":at(21)},{"checked_utc":at(-10)},{"schema_version":2},{"business_writes":1}):
            r=report(); r.update(patch)
            p=m.plan(r,NOW)
            self.assertEqual(p["state"],"HOLD_INVALID_OR_STALE_REPORT")
            self.assertTrue(all(v["state"]=="HOLD_REPORT_EVIDENCE" for v in p["pipelines"].values()))

    def test_malformed_run_and_stale_source(self):
        r=report()
        del target(r,m.SOURCE)["updated_at"]
        self.assertEqual(self.states(r)[m.SOURCE],"HOLD_SOURCE_EVIDENCE")
        r=report()
        target(r,m.SOURCE).update(created_at=at(100),updated_at=at(91))
        self.assertEqual(self.states(r)[m.SOURCE],"HOLD_SOURCE_STALE")

    def test_missing_conclusion_in_upstream_cannot_raise_or_approve(self):
        r=report()
        del target(r,m.BODY)["run_conclusion"]
        self.assertEqual(self.states(r)[m.BODY],"HOLD_TARGET_EVIDENCE")
        self.assertEqual(self.states(r)[m.BI],"HOLD_UPSTREAM_DEPENDENCY")

    def test_unhashable_run_metadata_fails_closed(self):
        for field in ("run_status", "run_conclusion", "event"):
            r=report()
            target(r,m.SOURCE)[field]=[]
            self.assertEqual(self.states(r)[m.SOURCE],"HOLD_SOURCE_EVIDENCE")

    def test_exact_stage_keys_and_states(self):
        r=report()
        target(r,m.BODY)["stages"]["unexpected"]="STEP_SUCCESS"
        self.assertEqual(self.states(r)[m.BODY],"HOLD_TARGET_EVIDENCE")
        r=report()
        target(r,m.BODY)["stages"]["body_cache"]="UNKNOWN"
        self.assertEqual(self.states(r)[m.BODY],"HOLD_TARGET_EVIDENCE")


if __name__=="__main__":
    unittest.main()

