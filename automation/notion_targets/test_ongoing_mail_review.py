"""Synthetic subjects only. No network."""
import unittest

import ongoing_plan  # noqa: F401  (adds the feishu folder to the import path)
import ongoing_mail_review as mr

KEY = "AMEA2026092814"


class MailReviewTests(unittest.TestCase):
    def test_mask_keeps_dates_and_hides_numbers(self):
        s = mr.mask(f"Sample Pickup Date: 2026-12-16 {KEY} SAM20261123 kim@lab.org 12/18")
        self.assertEqual(s, "Sample Pickup Date: 2026-12-16 <AMEA> # <mail> 12/18")

    def test_collect_groups_templates_per_active_project(self):
        rows = [{"Subject": f"Sample Pickup Date: 2026-12-1{i} {KEY}", "Direction": "INBOUND"} for i in range(3)]
        rows += [{"Subject": f"RE: Sample Pickup Date: 2026-12-19 {KEY}", "Direction": "INBOUND"},
                 {"Subject": "Sample Pickup Date: 2026-12-19 AMEA2026000001", "Direction": "INBOUND"}]
        items = mr.collect(rows, {KEY: {}})
        self.assertEqual(len(items), 1)
        (direction, _), n, projects, sample = items[0]
        self.assertEqual((direction, n, projects), ("INBOUND", 4, 1))
        self.assertIn("2026-12-10", sample)


if __name__ == "__main__":
    unittest.main()
