"""Static regression for CSS mail writer event authorization; no live I/O."""
from pathlib import Path
import unittest
import yaml
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "automation" / "ops"))
from scheduler import SCHEDULE, DISPATCH

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/css-mail-readonly.yml"


class WriterTriggerPolicyTests(unittest.TestCase):
    def setUp(self):
        self.doc = yaml.load(WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)

    def test_no_push_or_workflow_run_writer_trigger(self):
        self.assertEqual(set(self.doc["on"]), {"pull_request", "workflow_dispatch"})

    def test_existing_schedule_and_manual_dispatch_preserved(self):
        # The cadence lives in the Repository Scheduler, which dispatches as the bot.
        self.assertNotIn("schedule", self.doc["on"])
        self.assertEqual(SCHEDULE["css-mail-readonly.yml"], ["7,37 * * * *"])
        self.assertEqual(DISPATCH["css-mail-readonly.yml"], {})
        self.assertIn("workflow_dispatch", self.doc["on"])
        self.assertEqual(self.doc["concurrency"]["group"],
            "${{ github.event_name == 'pull_request' && format('css-qq-writer-policy-pr-{0}', github.event.pull_request.number) || 'css-qq-mail-readonly' }}")
        self.assertEqual(self.doc["concurrency"]["cancel-in-progress"], "false")

    def test_writer_requires_main_and_authorized_event(self):
        self.assertEqual(self.doc["jobs"]["css-mail"]["if"],
            "github.ref == 'refs/heads/main' && (github.event_name == 'schedule' || github.event_name == 'workflow_dispatch')")

    def test_pr_job_has_no_production_environment_or_credentials(self):
        job = self.doc["jobs"]["offline-trigger-policy"]
        self.assertEqual(job["if"], "github.event_name == 'pull_request'")
        self.assertNotIn("environment", job)
        self.assertNotIn("env", job)
        self.assertEqual(job["permissions"], {"contents":"read"})
        self.assertNotIn("secrets.", str(job))
        self.assertNotIn("incremental_sync.py", str(job))

    def test_pr_paths_are_narrow_and_job_set_explicit(self):
        self.assertEqual(set(self.doc["on"]["pull_request"]["paths"]),
            {".github/workflows/css-mail-readonly.yml", "automation/ops/test_css_mail_writer_trigger.py",
             "automation/css_mail/quotation_approval_extract.py", "automation/css_mail/test_quotation_approval_labels.py"})
        self.assertEqual(set(self.doc["jobs"]), {"offline-trigger-policy","css-mail"})


if __name__ == "__main__":
    unittest.main()
