"""Synthetic evidence only. No remote calls."""
from contextlib import redirect_stdout
from datetime import datetime
import io
import unittest
from unittest.mock import patch

import ongoing_evidence as ev
from ongoing_po_review import review_blocks
from ongoing_plan import plan
from ongoing_projects import sync
from test_ongoing_plan import KEY, board, page
from test_ongoing_projects import Tracker

NOW = datetime(2026, 12, 14, 12, tzinfo=ev.KST)
PROJECTS = {KEY: board()}


def notice(title, shared=False, stamp="2026-12-10T15:01:00Z", **attrs):
    return {"Mail Key": "a" * 64, "Direction": "INBOUND", "Received At": stamp,
            "Subject": title + " " + KEY, "From": ev.crm.SENDER if shared else ev.po.CSS,
            "Source Account": ev.crm.ACCOUNT if shared else "", "Source Filter": "EXACT_FROM_CRM",
            **attrs}


def quote(**attrs):
    return {"Quotation ID (AMEA)": KEY, "승인본 상태": "LATEST", "SFDC Record ID": "a0P123456789012",
            "Source Key": "QUOTE_REVIEW:a0P123456789012", "Quote Name": "QID-2026-12-01-18",
            "Quotation Name": "Study", "Approval KST": "2026-12-03 10:00:00", "SFDC IsActive": "1",
            "Quote Status": "ACTIVE", "Approved AND Active": "YES", "합산 상태": "INCLUDED",
            "금액 근거": ev.quotes.HEADER_EVIDENCE, "Active Evidence Source": "QQ_QUOTATION_HEADER_VERIFIED",
            "Active Evidence KST": "2026-12-14 08:10:00 KST", "참고 견적 USD": "USD 2345.67", **attrs}


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))

    def test_first_ready_in_korea_and_explicit_milestones(self):
        owner = [notice("Notice: Contract Ready", stamp="2026-12-11T23:00:00Z"),
                 notice("Contract Created", stamp="2026-12-08T01:00:00Z"), notice("Contract Ready"),
                 notice("Sample Pickup Date: 2026-12-16"), notice("PO received", stamp="2026-12-12T15:00:00Z")]
        shared = [notice("Purchase Order has been uploaded", True)]
        self.assertEqual(ev.mail_facts(owner, shared, PROJECTS, NOW)[KEY],
                         {"시작": "2026-12-11", "PO received": "2026-12-13",
                          "Sample Pickup": "2026-12-16", "PO sent": True})

    def test_invalid_or_unowned_contract(self):
        for bad in [notice("Contract Ready", True), notice("Cancelled Contract Ready"),
                    notice("Re: Contract Ready"), notice("Contract Ready AMEA9999999"),
                    notice("Contract Ready", **{"In Reply To": "thread"}),
                    notice("Contract Ready", **{"From": "other@example.test"}),
                    notice("Contract Ready", **{"Subject": "Contract Ready " + KEY[:-2]}),
                    notice("Contract Ready", stamp="2026-12-05")]:
            self.assertEqual(ev.mail_facts([bad], [notice("PO uploaded", True)], PROJECTS, NOW), {})

    def test_sent_requires_original_positive_jiin_notice_after_contract(self):
        owner = [notice("Contract Ready"), notice("PO uploaded"), notice("Sample received")]
        shared = [notice(s, True) for s in (
            "FW: PO uploaded", "PO not uploaded", "PO uploaded?", "PO upload request", "PO upload failed",
            "PO approved", "PO sent", "Please send PO", "Final Report Ready", "Statement Issued",
            "PO uploaded AMEA1234567")]
        shared.extend([notice("PO uploaded", True, "2026-12-01T10:00:00Z"),
                       notice("PO uploaded", True, **{"Source Account": "other@example.test"}),
                       notice("PO uploaded", True, **{"Source Filter": "ANY"}),
                       notice("PO uploaded", True, **{"From": "wrong@example.test"})])
        self.assertEqual(ev.mail_facts(owner, shared, PROJECTS, NOW)[KEY], {"시작": "2026-12-11"})
        shared.append(notice("Purchase order received", True))
        self.assertEqual(ev.mail_facts(owner, shared, PROJECTS, NOW)[KEY],
                         {"시작": "2026-12-11", "PO received": "2026-12-11"})

    def test_jiin_system_upload_in_original_body(self):
        owner = [notice("Contract Ready")]
        for body, sent in [
            ("We have sent the PO to the customer.", False),
            ("We have uploaded the PO.", True),
            ("The purchase order has been uploaded.", True),
            ("Please confirm whether the PO has been uploaded.", False),
            ("If we have uploaded the PO, disregard this.", False),
            ("PO received and confirmed.", False),
            ("Original message: We have uploaded the PO.", False),
            ("We have uploaded the PO for AMEA0000001.", False),
            ("The PO was not uploaded.", False),
            ("Please send the PO.", False),
        ]:
            shared = [notice("PO notification", True, **{"Body Excerpt": body})]
            actual = ev.mail_facts(owner, shared, PROJECTS, NOW)
            self.assertEqual(actual[KEY].get("PO sent", False), sent, body)

    def test_new_po_system_notice_distinct_from_requests_and_reminders(self):
        owner = [notice("Contract Ready")]
        for subject, body, expected in [
            ("New PO", "Please review the PO.", False),
            ("New Purchase Order", "Please sign the purchase order.", False),
            ("New PO", "We have not received the PO.", False),
            ("New PO", "Please upload a new PO.", False),
            ("New PO request", "", False),
            ("PO Reminder", "Please provide the PO.", False),
            ("New project with PO", "", False),
            ("PO signed", "", False),
        ]:
            event = notice(subject, True, **{"Body Excerpt": body})
            result = ev.mail_facts(owner, [event], PROJECTS, NOW)[KEY]
            self.assertEqual(result.get("PO sent", False), expected, subject)
            self.assertNotIn("PO received", result)

    def test_jiin_crm_templates_learned_from_review_page(self):
        owner = [notice("Contract Ready", stamp="2026-12-09T01:00:00Z")]
        body = "Dear Novogene Team members, The New PO has been recorded, please access to CMS and take a look."
        cases = [
            # A: new PO recorded (Korean institute names can arrive as '?' runs)
            ([notice("New PO has been recorded -PO 12 ????? ?????? for X University", True,
                     "2026-12-10T03:00:00Z", **{"Body Excerpt": body})], "2026-12-10"),
            # B: allocation of the original PO to sub-projects
            ([notice("PO allocated to subproject - X Univ.", True, "2026-12-11T03:00:00Z",
                     **{"Body Excerpt": "The original PO has been allocated to sub-projects."})], "2026-12-11"),
        ]
        for shared, day in cases:
            facts = ev.mail_facts(owner, shared, PROJECTS, NOW)[KEY]
            self.assertEqual((facts.get("PO sent"), facts.get("PO received")), (True, day), shared[0]["Subject"])
        # C: reminder means the PO is still missing
        reminder = notice("Payment/PO Reminder - X", True, "2026-12-10T03:00:00Z", **{
            "Body Excerpt": "This project has been initiated now but has not received payment/PO yet."})
        facts = ev.mail_facts(owner, [reminder], PROJECTS, NOW)[KEY]
        self.assertNotIn("PO sent", facts)
        self.assertNotIn("PO received", facts)
        # earliest of A and B, and nothing before the contract
        early = notice("New PO has been recorded", True, "2026-12-08T03:00:00Z")
        both = [early, cases[1][0][0], cases[0][0][0]]
        self.assertEqual(ev.mail_facts(owner, both, PROJECTS, NOW)[KEY]["PO received"], "2026-12-10")

    def test_private_review_masks_project_identifiers_and_variable_content(self):
        samples = [(str(i), "new_order", NOW, f"New PO record AMEA1234567-{i}",
                    f"Please review the PO for {name}. Contact user@example.org") for i, name
                   in enumerate(("Alpha", "Beta", "Gamma"))]
        blocks = review_blocks(samples)
        text = str(blocks)
        self.assertIn("New PO record", text)
        self.assertIn("Please review", text)
        for private in ("AMEA", "Gamma", "example.org"):
            self.assertNotIn(private, text)

    def test_unique_latest_owner_verified_usd_only(self):
        self.assertEqual(ev.quote_prices([quote(), quote(**{"승인본 상태": "SUPERSEDED"})], PROJECTS, NOW),
                         {KEY: 2345.67})
        for delta in [{"참고 견적 USD": "KRW 500"}, {"참고 견적 USD": "USD 0"},
                      {"금액 근거": "SOURCE_QQ_PROCESS_OWNER_PARITY"}, {"합산 제외": True},
                      {"Approved AND Active": "UNVERIFIED"}, {"SFDC IsActive": "0"},
                      {"Source Key": "different"}, {"승인본 상태": "SUPERSEDED"},
                      {"Quotation ID (AMEA)": KEY[:-2]}, {"Active Evidence KST": "2026-12-01 03:45:00"}]:
            self.assertEqual(ev.quote_prices([quote(**delta)], PROJECTS, NOW), {})
        for other in [quote(), quote(**{"Quotation ID (AMEA)": "AMEA0000002"})]:
            self.assertEqual(ev.quote_prices([quote(), other], PROJECTS, NOW), {})
        changed = {KEY: board(**{"Quote Match State": "SFDC_EXACT_VERIFIED", "Quote Full Name": "Older"})}
        self.assertEqual(ev.quote_prices([quote()], changed, NOW), {})

    def test_manual_fields_pause_and_inactive_protected(self):
        evidence = {KEY: {"시작": "2026-12-01", "USD": 50, "PO sent": True, "Forecast": True}}
        old = page(**{"USD": 0, "시작": "2025-01-01", "PO sent": True, "Forecast": True})
        diff = plan([board()], [old], evidence)[1][0][1]
        self.assertFalse(set(diff) & set(evidence[KEY]))
        self.assertEqual(plan([board()], [page(Sync=False)], evidence)[1], [])
        inactive = board(**{"Workflow Lane": "PAYMENT_FOLLOWUP"})
        self.assertNotIn("USD", plan([inactive], [page()], evidence)[1][0][1])

    @patch.dict(ev.os.environ, {"FEISHU_KR_FORECAST_URL": ""})
    def test_source_to_date_only_readback_and_repeat(self):
        tables = {ev.OWNER_MAIL: [notice("Contract Ready")], ev.crm.TABLE: [notice("PO uploaded", True)],
                  ev.review.TABLE: [quote()]}

        def pages(path, token, query=None):
            if not query:
                return [{"name": name, "table_id": str(i)} for i, name in enumerate(tables)]
            values = list(tables.values())[int(path.split("/")[-2])]
            return [{"fields": row} for row in values]

        with patch.object(ev, "pages", pages), patch.object(ev, "datetime") as clock:
            clock.now.return_value = NOW
            evidence = ev.read_evidence("test", [board()])
        notion = Tracker()
        sync(notion, [board()], apply=True)
        sync(notion, [board()], apply=True, evidence=evidence)
        values = next(notion.rows())["fields"]
        self.assertEqual((values["시작"], values["USD"], values["PO sent"]), ("2026-12-11", 2345.67, True))
        notion.writes.clear()
        sync(notion, [board()], apply=True, evidence=evidence)
        self.assertEqual(notion.writes, [])
