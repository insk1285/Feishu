"""Offline tests for the HOLD gate and the Integrity HOLD Board policy."""
import json
import os
import pathlib
import subprocess
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import hold_gate  # noqa: E402
from integrity_hold_board import EXPECTED, evaluate, failed, parse_records  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
GATE = str(pathlib.Path(hold_gate.__file__).resolve())
NOW = "2026-12-08T00:00:00Z"


def run_gate(rc, text, board):
    code = f"import sys; print({text!r}); sys.exit({rc})"
    env = dict(os.environ, HOLD_BOARD="true" if board else "false")
    p = subprocess.run([sys.executable, GATE, "quote_source", "--", sys.executable, "-c", code],
                       capture_output=True, text=True, env=env)
    line = next(l for l in p.stdout.splitlines() if l.startswith("HOLD_RECORD "))
    assert "{" not in line and "}" not in line, line
    rec = parse_records(["2026-12-08T00:00:00.1Z " + line])["quote_source"]
    return p.returncode, rec


class GateTests(unittest.TestCase):
    def test_outside_board_exit_code_is_unchanged(self):
        for rc in (0, 1, 2, 3):
            self.assertEqual(run_gate(rc, "x", board=False)[0], rc)

    def test_board_softens_only_hold(self):
        self.assertEqual(run_gate(2, "Blockers: A_STALE", board=True)[0], 0)
        self.assertEqual(run_gate(1, "CODE=BAD_THING", board=True)[0], 1)
        self.assertEqual(run_gate(0, "ok", board=True)[0], 0)

    def test_blocker_codes_from_existing_audit_output(self):
        lines = [
            "Blockers: SFDC_QUOTE_EXPORT_STALE_OR_MISSING, OWNER_SCOPE_UNVERIFIED_IN_APPROVAL_EVIDENCE",
            "QUOTE_SOURCE_AUDIT_STATUS=HOLD blockers=SFDC_QUOTE_EXPORT_STALE_OR_MISSING",
            "MAIL_ONLY_FAILURE_STAGE=BACKFILL_FRESHNESS CODE=BACKFILL_AUDIT_STALE",
            "ETAX_SOURCE_STATUS: BLOCKED_MONTHLY_SOURCE_UNVERIFIED",
            "QQ_CSS_INVOICE_PARITY_FAILED",
            'CSS_INVOICE_FRESHNESS {"backfill_scan_freshness": "STALE", "n": 3}',
            "free text with private@example.com and 209126000001",
        ]
        self.assertEqual(hold_gate.blockers(lines), [
            "BACKFILL_AUDIT_STALE", "BACKFILL_SCAN_FRESHNESS_STALE",
            "BLOCKED_MONTHLY_SOURCE_UNVERIFIED", "OWNER_SCOPE_UNVERIFIED_IN_APPROVAL_EVIDENCE",
            "QQ_CSS_INVOICE_PARITY_FAILED", "SFDC_QUOTE_EXPORT_STALE_OR_MISSING"])

    def test_hold_without_codes_is_still_recorded(self):
        self.assertEqual(run_gate(2, "nothing", board=True)[1]["blockers"], ["HOLD_UNSPECIFIED"])

    def test_upstream_hold_skips_command_and_records_why(self):
        env = dict(os.environ, HOLD_BOARD="true", HOLD_UPSTREAM="etax_crosswalk=HOLD")
        p = subprocess.run([sys.executable, GATE, "etax_personal_qq", "--", sys.executable, "-c",
                            "print('RAN'); raise SystemExit(1)"], capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 0)
        self.assertNotIn("RAN", p.stdout)
        self.assertIn("state=HOLD rc=2 blockers=UPSTREAM_ETAX_CROSSWALK_NOT_PASS", p.stdout)
        env["HOLD_UPSTREAM"] = "etax_crosswalk=PASS"
        p = subprocess.run([sys.executable, GATE, "etax_personal_qq", "--", sys.executable, "-c",
                            "print('RAN')"], capture_output=True, text=True, env=env)
        self.assertIn("RAN", p.stdout)

    def test_state_is_exposed_as_step_output(self):
        import tempfile
        with tempfile.NamedTemporaryFile("r", suffix=".out") as out:
            env = dict(os.environ, HOLD_BOARD="true", GITHUB_OUTPUT=out.name)
            subprocess.run([sys.executable, GATE, "quote_source", "--", sys.executable, "-c",
                            "raise SystemExit(2)"], env=env, capture_output=True)
            self.assertEqual(open(out.name).read(), "state=HOLD\n")

    def test_rejects_bad_usage(self):
        self.assertEqual(hold_gate.main(["g", "Bad-Id", "--", "true"]), 64)


def recs(**states):
    out = {a: {"state": "PASS", "blockers": []} for a in EXPECTED}
    out.update(states)
    return out


class BoardTests(unittest.TestCase):
    def test_first_run_is_baseline_and_green(self):
        rows, s, state = evaluate(recs(quote_source={"state": "HOLD", "blockers": ["X_STALE"]}), [], None, NOW)
        self.assertFalse(failed(s))
        self.assertEqual(state, {"quote_source|X_STALE": NOW})
        self.assertIn("BASELINE", [r[4] for r in rows])

    def test_known_blocker_stays_green_new_one_fails_once(self):
        prev = {"quote_source|X_STALE": "2026-12-01T00:00:00Z"}
        _, s, state = evaluate(recs(quote_source={"state": "HOLD", "blockers": ["X_STALE"]}), [], prev, NOW)
        self.assertFalse(failed(s))
        cur = recs(quote_source={"state": "HOLD", "blockers": ["X_STALE", "Y_MISSING"]})
        _, s, state = evaluate(cur, [], prev, NOW)
        self.assertTrue(failed(s))
        self.assertEqual(s["new"], ["quote_source|Y_MISSING"])
        _, s, _ = evaluate(cur, [], state, NOW)
        self.assertFalse(failed(s))

    def test_resolved_blocker_is_reported_not_failed(self):
        prev = {"quote_source|X_STALE": "2026-12-01T00:00:00Z"}
        rows, s, state = evaluate(recs(), [], prev, NOW)
        self.assertEqual(s["resolved"], ["quote_source|X_STALE"])
        self.assertFalse(failed(s))
        self.assertEqual(state, {})
        self.assertIn("RESOLVED", [r[4] for r in rows])

    def test_error_failed_job_and_missing_audit_always_fail(self):
        _, s, _ = evaluate(recs(parity_keys={"state": "ERROR", "blockers": []}), [], {}, NOW)
        self.assertTrue(failed(s))
        _, s, _ = evaluate(recs(), ["payment / etax"], {}, NOW)
        self.assertTrue(failed(s))
        partial = recs()
        del partial["etax_monthly"]
        prev = {"etax_monthly|A_STALE": "2026-12-01T00:00:00Z"}
        _, s, state = evaluate(partial, [], prev, NOW)
        self.assertTrue(failed(s))
        self.assertEqual(s["missing"], ["etax_monthly"])
        # A missing audit cannot make its blockers look resolved.
        self.assertEqual(s["resolved"], [])
        self.assertIn("etax_monthly|A_STALE", state)

    def test_parse_records_only_takes_printed_lines(self):
        good = '2026-12-08T00:00:00.1Z HOLD_RECORD audit=quote_source state=HOLD rc=2 blockers=A_B_C,D_E_F'
        echoed = '2026-12-08T00:00:00.1Z [36;1mecho HOLD_RECORD audit=quote_source state=HOLD rc=2 blockers=X_Y_Z'
        passed = '2026-12-08T00:00:00.1Z HOLD_RECORD audit=parity_keys state=PASS rc=0 blockers=-'
        self.assertEqual(parse_records([good, echoed, passed]),
                         {"quote_source": {"state": "HOLD", "blockers": ["A_B_C", "D_E_F"]},
                          "parity_keys": {"state": "PASS", "blockers": []}})
        with self.assertRaises(ValueError):
            parse_records(['2026-12-08T00:00:00Z HOLD_RECORD audit=other state=HOLD rc=2 blockers=-'])
        # Masked JSON from the old format is never accepted as a record.
        self.assertEqual(parse_records(['2026-12-08T00:00:00Z HOLD_RECORD=***"audit":"quote_source"***']), {})


class WorkflowContractTests(unittest.TestCase):
    def test_every_expected_audit_is_wrapped_once_and_board_calls_its_workflow(self):
        board = (WORKFLOWS / "integrity-hold-board.yml").read_text(encoding="utf-8")
        for audit, workflow in EXPECTED.items():
            text = (WORKFLOWS / workflow).read_text(encoding="utf-8")
            self.assertEqual(text.count(f"hold_gate.py {audit} -- "), 1, audit)
            self.assertIn(f"uses: ./.github/workflows/{workflow}", board)

    def test_audits_lost_their_own_schedule_and_board_mode_is_opt_in(self):
        for workflow in set(EXPECTED.values()):
            text = (WORKFLOWS / workflow).read_text(encoding="utf-8")
            trigger = text.split("\npermissions:", 1)[0]
            self.assertNotIn("\n  schedule:", trigger, workflow)
            self.assertNotIn("\n  workflow_run:", trigger, workflow)
            self.assertIn("\n  workflow_call:\n", trigger, workflow)
            self.assertIn("        default: false\n", trigger, workflow)
            for line in text.splitlines():
                if "HOLD_BOARD:" in line:
                    self.assertIn("${{ inputs.board == true && 'true' || 'false' }}", line)

    def test_payment_chain_steps_wait_for_their_upstream(self):
        text = (WORKFLOWS / "feishu-payment-audit.yml").read_text(encoding="utf-8")
        for audit, up in (("etax_personal_qq", "etax_crosswalk"), ("etax_manual_review", "etax_personal_qq")):
            self.assertIn(f"        id: {up}\n", text)
            step = text.split(f"hold_gate.py {audit} -- ", 1)[1].split("      - name:", 1)[0]
            self.assertIn(f"HOLD_UPSTREAM: {up}=${{{{ steps.{up}.outputs.state }}}}", step)

    def test_board_owns_the_schedule_and_runs_tests_first(self):
        board = (WORKFLOWS / "integrity-hold-board.yml").read_text(encoding="utf-8")
        from scheduler import SCHEDULE
        self.assertIn("integrity-hold-board.yml", SCHEDULE)
        self.assertIn("with: {board: true}", board)
        self.assertIn("needs.tests.result == 'success'", board)
        self.assertNotIn("HOLD_BOARD: 'true'", board)


if __name__ == "__main__":
    unittest.main()
