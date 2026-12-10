import unittest
from pathlib import Path
import mail_pipeline_stage_audit as audit

W = "css-mail-readonly.yml"
STAMP = "2026-12-04T05:00:00Z"


def row(rid=1, event="schedule", branch="main", status="completed", conclusion="success", repo=audit.REPO):
    return dict(id=rid, event=event, head_branch=branch, status=status, conclusion=conclusion,
                head_repository={"full_name": repo}, created_at=STAMP)


def step(name, conclusion="success", status="completed"):
    return dict(name=name, conclusion=conclusion, status=status)


def job(rid=1, status="completed", conclusion="success", steps=None):
    return dict(name="css-mail", run_id=rid, status=status, conclusion=conclusion,
                steps=steps if steps is not None else [step(n) for ns in audit.PIPELINES[W][1].values() for n in ns])


def page(key, rows):
    return {key: rows, "total_count": len(rows)}


class StageAuditTests(unittest.TestCase):
    def test_all_expected_stage_names_match_workflow(self):
        root = Path(__file__).resolve().parents[2] / ".github" / "workflows"
        for workflow, (job_name, spec) in audit.PIPELINES.items():
            content = (root / workflow).read_text(encoding="utf-8")
            self.assertIn("  " + job_name + ":", content)
            for names in spec.values():
                for name in names:
                    self.assertEqual(content.count("- name: " + name + "\n"), 1)

    def test_filters_pr_other_branch_and_fork(self):
        runs = [row(1), row(2, "pull_request"), row(3, branch="dev"), row(4, repo="fork/Codex"), row(5, "workflow_dispatch")]
        self.assertEqual([r["id"] for r in audit.recent_runs(W, lambda _: page("workflow_runs", runs))], [5, 1])

    def test_partial_pipeline_success_is_preserved(self):
        j = job(conclusion="failure")
        for s in j["steps"]:
            if s["name"] == audit.PIPELINES[W][1]["invoice"][0]:
                s["conclusion"] = "failure"
            elif s["name"] == audit.PIPELINES[W][1]["revenue"][-1]:
                s["conclusion"] = "skipped"
        r = audit.run_evidence(W, row(conclusion="failure"), lambda _: page("jobs", [j]))
        self.assertEqual(r["first_failed_stage"], "invoice")
        self.assertEqual(r["stages"]["canonical"], "STEP_SUCCESS")
        self.assertEqual(r["stages"]["revenue"], "NOT_RUN")
        self.assertFalse(r["unlocalized_failure"])

    def test_missing_duplicate_wrong_run_never_green(self):
        for j in [job(rid=2), job(steps=[]), job(steps=[step("Read-only QQ IMAP probe")]*2)]:
            r = audit.run_evidence(W, row(), lambda _: page("jobs", [j]))
            self.assertEqual(r["stages"]["source_probe"], "EVIDENCE_MISSING")
        r = audit.run_evidence(W, row(), lambda _: page("jobs", [job(), job()]))
        self.assertEqual(r["stages"]["source_probe"], "EVIDENCE_MISSING")

    def test_active_and_skipped_distinct(self):
        r = audit.run_evidence(W, row(status="in_progress", conclusion=None), lambda _: page("jobs", []))
        self.assertEqual(r["stages"]["metadata"], "PENDING")
        r = audit.run_evidence(W, row(), lambda _: page("jobs", [job(conclusion="skipped", steps=[])]))
        self.assertEqual(r["stages"]["metadata"], "NOT_RUN")

    def test_latest_failure_and_prior_success_distinct(self):
        def fetch(path):
            if "/workflows/" in path:
                return page("workflow_runs", [row(2, conclusion="failure"), row(1)])
            if "/runs/2/" in path:
                return page("jobs", [job(2, conclusion="failure", steps=[step(audit.PIPELINES[W][1]["metadata"][0], "failure")])])
            return page("jobs", [job(1)])
        r = audit.audit_pipeline(W, fetch)
        self.assertEqual(r["stages"]["metadata"]["latest_state"], "FAILED")
        self.assertEqual(r["stages"]["metadata"]["last_step_success_run_id"], 1)

    def test_setup_failure_unlocalized(self):
        r = audit.run_evidence(W, row(conclusion="failure"), lambda _: page("jobs", [job(conclusion="failure", steps=[])]))
        self.assertTrue(r["unlocalized_failure"])

    def test_incomplete_page_fails_closed(self):
        with self.assertRaises(ValueError):
            audit.exact_page({"total_count": 3, "jobs": [job()]}, "jobs", 100)

    def test_api_error_isolated_and_no_dispatch(self):
        calls = []
        def fetch(path):
            calls.append(path)
            raise RuntimeError("private detail")
        r = audit.audit(fetch)
        self.assertEqual(r["dispatch_requests"], 0)
        self.assertEqual(r["business_writes"], 0)
        self.assertTrue(all(x["state"] == "EVIDENCE_UNAVAILABLE" for x in r["pipelines"].values()))
        self.assertNotIn("private detail", str(r))
        self.assertEqual(len(calls), 5)


if __name__ == "__main__":
    unittest.main()

