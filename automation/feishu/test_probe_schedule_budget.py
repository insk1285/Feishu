#!/usr/bin/env python3
"""Schedule budget for read-only Feishu probes and Run History reconciliation.

These workflows only read sources or reconcile run status, but each scheduled
start still spends Feishu and shared Google Sheets quota that the writer
pipelines also need. The cadences below were lowered from every 30 minutes
(336 scheduled starts per day) to 64 per day. This test keeps the budget from
creeping back and keeps each probe inside its monitoring window.
"""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
W = ROOT / ".github/workflows"

# workflow file -> maximum scheduled starts per day
BUDGET = {
    "feishu-base-readonly.yml": 4,
    "feishu-base-three-tables.yml": 4,
    "feishu-two-sheets-readonly.yml": 4,
    "feishu-sheets-discovery.yml": 8,
    "feishu-latest-four.yml": 8,
    "feishu-latest-four-schema.yml": 12,
    "feishu-automation-run-history.yml": 24,
}
TOTAL_BUDGET = 64

# Writer slots that compete for the same Sheets/Feishu quota: (minute, hours).
WRITER_SLOTS = {
    "feishu-sources-unified.yml",
    "sfdc-three-report-email-digestion.yml",
    "qq-mail-feishu-sync.yml",
}


def crons(name):
    """Own crons plus those the Repository Scheduler runs for this workflow."""
    import sys
    sys.path.insert(0, str(ROOT / "automation/ops"))
    from scheduler import SCHEDULE
    text = (W / name).read_text(encoding="utf-8")
    return re.findall(r"cron:\s*['\"]([^'\"]+)['\"]", text) + list(SCHEDULE.get(name, []))


def expand(field, lo, hi):
    out = set()
    for part in field.split(","):
        step = 1
        if "/" in part:
            part, step = part.split("/")
            step = int(step)
        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            a, b = map(int, part.split("-"))
        else:
            a = int(part)
            b = hi if step != 1 else a
        out.update(range(a, b + 1, step))
    return out


def slots(name):
    """Set of (hour, minute) daily start times; only daily-uniform crons."""
    result = set()
    for c in crons(name):
        minute, hour, dom, month, dow = c.split()
        assert (dom, month, dow) == ("*", "*", "*"), (name, c)
        for h in expand(hour, 0, 23):
            for m in expand(minute, 0, 59):
                result.add((h, m))
    return result


class ProbeScheduleBudget(unittest.TestCase):
    def test_each_probe_within_budget_and_still_scheduled(self):
        for name, limit in BUDGET.items():
            with self.subTest(name=name):
                n = len(slots(name))
                self.assertGreater(n, 0, "probe must keep a schedule (failure signal)")
                self.assertLessEqual(n, limit)

    def test_total_budget(self):
        self.assertLessEqual(sum(len(slots(n)) for n in BUDGET), TOTAL_BUDGET)

    def test_schema_audit_meets_central_health_window(self):
        health = (ROOT / "automation/ops/publish_central_workflow_health.py").read_text(encoding="utf-8")
        m = re.search(r'"feishu-latest-four-schema\.yml",(\d+)', health)
        self.assertIsNotNone(m)
        window_h = int(m.group(1))
        times = sorted(h * 60 + mi for h, mi in slots("feishu-latest-four-schema.yml"))
        gaps = [b - a for a, b in zip(times, times[1:])] + [times[0] + 1440 - times[-1]]
        # Leave at least one hour for GitHub scheduler delay and run time.
        self.assertLessEqual(max(gaps), (window_h - 1) * 60)

    def test_run_history_keeps_event_driven_updates(self):
        text = (W / "feishu-automation-run-history.yml").read_text(encoding="utf-8")
        head = text.split("permissions:", 1)[0]
        self.assertIn("workflow_run:", head)
        self.assertIn("types: [requested, in_progress, completed]", head)

    def test_probes_avoid_writer_start_minutes(self):
        writer = set()
        for name in WRITER_SLOTS:
            writer |= slots(name)
        for name in BUDGET:
            with self.subTest(name=name):
                self.assertFalse(slots(name) & writer)


if __name__ == "__main__":
    unittest.main()
