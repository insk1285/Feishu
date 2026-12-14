import datetime as dt
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import project_dashboard_ledger as pl  # noqa: E402

KST = pl.KST
NOW = dt.datetime(2026, 12, 15, 9, 0, tzinfo=KST)
SUBJ = "❗️Action Required: Please Submit Sample Information Form (SIF) – H209SC26110001 - Korea-Test Univ.-Lab-Cell-mRNA-Kim-AMEA2026110001"


def ledger(*mails):
    rows = [list(pl.LEDGER_HEAD)]
    for i, (subject, at, sender) in enumerate(mails):
        r = {k: "" for k in pl.LEDGER_HEAD}
        r.update(canonical_key="k%d" % i, subject=subject, received_at=at, from_email=sender)
        rows.append([r[k] for k in pl.LEDGER_HEAD])
    return rows


def dash_row(pid, stage="Library preparation", uid="12345", updated="2026-10-29T10:00:00.000000+09:00", **kw):
    r = {k: "" for k in pl.DASH_HEAD}
    r.update(project_id=pid, current_stage=stage, latest_uid=uid, last_dashboard_update=updated,
             institution="Server Inst", customer_name="Server Cust", service="WGS", project_description="desc",
             progress_percent="60", exclude="FALSE")
    r.update(kw)
    return r


def tl_row(pid, at, stage, uid="111", processed="2026-10-29T10:00:00.000000+09:00"):
    r = {k: "" for k in pl.TL_HEAD}
    order, pct = pl.STAGES[stage]
    r.update(project_id=pid, timeline_no="1", received_at=at, stage=stage, stage_order=str(order),
             progress_percent=str(pct), action_required="No", uid=uid, processed_at=processed, checkpoint="cp " + stage)
    return r


class Classify(unittest.TestCase):
    def test_learned_phrases(self):
        cases = {
            "【Novogene】You are invited to sign up for Novogene CSS": ("CSS invitation", True),
            SUBJ: ("SIF requested", True),
            "SIF Received - x - AMEA2026110001": ("SIF received", False),
            "​SIF Approved - AMEA2026110001": ("SIF approved", False),
            "Sample Received – Korea-A-B-AMEA2026110001": ("Sample QC review", True),
            "❗️Action Required: Review Sample QC Report – SAM20261101001": ("Library preparation", True),
            "❗️Notice: Library Prep & Seq Order Confirmed – LPOAM1": ("Library preparation", False),
            "❗️Action Required: Data Ready to Download – H1": ("Data ready", True),
            "❗️Notice: Data Deletion in 7 Days – H1": ("Data ready", False),
            "❗️Action Required: Final Report & Statement Ready for Confirmation – J1": ("Statement confirmation", True),
            "❗️Final Report Ready": ("Final report ready", False),
            "❗️Notice: Invoice Issued & Statement Confirmed – J1": ("Completed", False),
            "❗️Notice: Your project access will expire in 7 days": ("Unclassified", False),
        }
        for subject, want in cases.items():
            self.assertEqual(pl.classify(subject), want, subject)

    def test_identity_and_service(self):
        inst, cust, desc = pl.identity(SUBJ, "AMEA2026110001")
        self.assertEqual((inst, cust), ("Test Univ.", "Kim"))
        self.assertEqual(desc, "Korea-Test Univ.-Lab-Cell-mRNA-Kim")
        self.assertEqual(pl.service_of(desc), "mRNA-Seq")
        self.assertEqual(pl.service_of("Korea-X-16S amplicon"), "Amplicon")
        self.assertEqual(pl.service_of("Korea-X-something"), "Other")


class Plan(unittest.TestCase):
    def notices(self, *mails):
        return pl.ledger_notices(ledger(*mails))

    def test_new_project_rows(self):
        notices, mentions = self.notices(
            (SUBJ, "2026-11-03T10:00:00+09:00", "css@novogene-amea.com"),
            (SUBJ, "2026-11-03T10:00:30+09:00", "css@novogene-amea.com"),  # duplicate copy
            ("Re: " + SUBJ, "2026-11-04T10:00:00+09:00", "kim@test.ac.kr"),  # customer reply: not a notice
            ("Sample Received – Korea-Test Univ.-Lab-Cell-mRNA-Kim-AMEA2026110001", "2026-11-20T10:00:00+09:00",
             "css@novogene-amea.com"))
        self.assertEqual(len(notices), 2)
        dash = [dash_row("AMEA2026090001", stage="Completed")]
        updates, new, tl, stats = pl.plan(dash, [], notices, mentions, NOW)
        self.assertEqual(updates, {})
        self.assertEqual(len(new), 1)
        row = new[0]
        self.assertEqual(row["project_id"], "AMEA2026110001")
        self.assertEqual(row["current_stage"], "Sample QC review")
        self.assertEqual(row["progress_percent"], 40)
        self.assertEqual(row["institution"], "Test Univ.")
        self.assertEqual(row["customer_name"], "Kim")
        self.assertEqual(row["h_project_numbers"], "H209SC26110001")
        self.assertEqual(row["latest_action_required"], "Yes")
        self.assertTrue(row["latest_uid"].startswith(pl.OWN))
        self.assertIn("No update for 25 days", row["attention_reason"])
        self.assertEqual([r["timeline_no"] for r in tl], [1, 2])
        self.assertEqual(tl[1]["stage_changed"], "Yes")
        self.assertEqual(tl[1]["days_from_previous"], 17.0)
        self.assertEqual(len(pl.as_row(row, pl.DASH_HEAD)), 37)

    def test_server_row_moves_forward_only_and_keeps_identity(self):
        pid = "AMEA2026100001"
        dash = [dash_row(pid, stage="Library preparation")]
        timeline = [tl_row(pid, "2026-10-20T10:00:00+09:00", "Library preparation")]
        notices, mentions = self.notices(
            ("❗️Action Required: Data Ready to Download – H1 - Korea-New-Lab-Other-Lee-" + pid,
             "2026-11-10T10:00:00+09:00", "css@novogene-amea.com"),
            ("Old SIF Received - Korea-New-Lab-Lee-" + pid, "2026-10-01T10:00:00+09:00", "css@novogene-amea.com"))
        updates, new, tl, stats = pl.plan(dash, timeline, notices, mentions, NOW)
        self.assertEqual(new, [])
        self.assertEqual(len(tl), 1)  # the older notice is already behind the server timeline
        self.assertEqual(tl[0]["timeline_no"], 2)
        row = updates[0]
        self.assertEqual(row["current_stage"], "Data ready")
        self.assertEqual((row["institution"], row["customer_name"], row["service"]), ("Server Inst", "Server Cust", "WGS"))
        # a later lower-stage notice never moves the row back
        notices2, m2 = self.notices(("SIF Received - Korea-New-Lab-Lee-" + pid, "2026-11-11T10:00:00+09:00",
                                     "css@novogene-amea.com"))
        updates2, _, _, _ = pl.plan(dash, timeline, notices2, m2, NOW)
        self.assertEqual(updates2[0]["current_stage"], "Library preparation")

    def test_older_notice_lifts_a_misfiled_server_stage(self):
        pid = "AMEA2026100003"
        dash = [dash_row(pid, stage="SIF received")]
        timeline = [tl_row(pid, "2026-10-20T10:00:00+09:00", "SIF received")]
        notices, mentions = self.notices(("\u200bSIF Approved - Korea-A-B-Lee-" + pid, "2026-10-20T10:00:00+09:00",
                                          "css@novogene-amea.com"))
        updates, new, tl, _ = pl.plan(dash, timeline, notices, mentions, NOW)
        self.assertEqual((new, tl), ([], []))
        self.assertEqual(updates[0]["current_stage"], "SIF approved")
        self.assertEqual(updates[0]["institution"], "Server Inst")

    def test_untouched_server_row_and_idempotent_rerun(self):
        pid = "AMEA2026100002"
        dash = [dash_row(pid)]
        timeline = [tl_row(pid, "2026-10-20T10:00:00+09:00", "Library preparation")]
        updates, new, tl, _ = pl.plan(dash, timeline, [], {}, NOW)
        self.assertEqual((updates, new, tl), ({}, [], []))
        notices, mentions = self.notices((SUBJ, "2026-11-03T10:00:00+09:00", "css@novogene-amea.com"))
        _, new, tl, _ = pl.plan(dash, timeline, notices, mentions, NOW)
        dash2 = dash + [{k: str(v) for k, v in new[0].items()}]
        tl2 = timeline + [{k: str(v) for k, v in r.items()} for r in tl]
        updates3, new3, tl3, _ = pl.plan(dash2, tl2, notices, mentions, NOW)
        self.assertEqual((new3, tl3), ([], []))
        self.assertEqual(list(updates3), [1])  # own row refreshed, server row untouched

    def test_outside_window_and_unclassified_only_are_skipped(self):
        dash = [dash_row("AMEA2026100001", stage="Completed")]
        timeline = [tl_row("AMEA2026100001", "2026-10-29T10:00:00+09:00", "Completed")]
        notices, mentions = self.notices(
            # old project: seen before the server stopped, older AMEA month
            ("SIF Received - Korea-A-B-C-AMEA2025010001", "2026-03-01T10:00:00+09:00", "css@novogene-amea.com"),
            ("Data Deletion in 7 days - Korea-A-B-C-AMEA2025010001", "2026-11-01T10:00:00+09:00",
             "css@novogene-amea.com"),
            # older AMEA but first notice after the stop: a project the server never saw
            ("SIF Received - Korea-A-B-C-AMEA2026090077", "2026-11-02T10:00:00+09:00", "css@novogene-amea.com"),
            ("❗️Notice: Your project access will expire - Korea-A-B-C-AMEA2026110009", "2026-11-01T10:00:00+09:00",
             "css@novogene-amea.com"))
        _, new, tl, stats = pl.plan(dash, timeline, notices, mentions, NOW)
        self.assertEqual([r["project_id"] for r in new], ["AMEA2026090077"])
        self.assertEqual(stats["skipped_outside_window"], 2)

    def test_only_my_projects_are_added_and_others_removed(self):
        quotes = [{"Approved AMEA ID": "AMEA2026110001", "Opportunity ID": "006AAAAAAAAAAAAXYZ"},
                  {"Approved AMEA ID": "AMEA2026110002", "Opportunity ID": "006BBBBBBBBBBBB"}]
        opps = [{"Opportunity ID": "006AAAAAAAAAAAA", "Opportunity Owner": "Kim Taehoon"},
                {"Opportunity ID": "006BBBBBBBBBBBB", "Opportunity Owner": "Someone Else"}]
        mine = pl.my_projects(quotes, opps, [{"memo": "approved AMEA2026110003"}])
        self.assertEqual(mine, {"AMEA2026110001", "AMEA2026110003"})
        self.assertIsNone(pl.my_projects([], opps, []))
        other = SUBJ.replace("AMEA2026110001", "AMEA2026110002")
        notices, mentions = self.notices((SUBJ, "2026-11-03T10:00:00+09:00", "css@novogene-amea.com"),
                                         (other, "2026-11-03T10:00:00+09:00", "css@novogene-amea.com"))
        dash = [dash_row("AMEA2026100001", stage="Completed")]
        _, new, tl, stats = pl.plan(dash, [], notices, mentions, NOW, mine=mine)
        self.assertEqual([r["project_id"] for r in new], ["AMEA2026110001"])
        self.assertEqual(stats["skipped_not_mine"], 1)
        # rows this job created earlier for a colleague's project are removed; server rows never
        _, new_all, tl_all, _ = pl.plan(dash, [], notices, mentions, NOW)
        dash2 = dash + [{k: str(v) for k, v in r.items()} for r in new_all]
        tl2 = [tl_row("AMEA2026100001", "2026-10-20T10:00:00+09:00", "Completed")] + \
              [{k: str(v) for k, v in r.items()} for r in tl_all]
        drop_dash, drop_tl = pl.removals(dash2, tl2, mine)
        self.assertEqual([dash2[i]["project_id"] for i in drop_dash], ["AMEA2026110002"])
        self.assertEqual({tl2[i]["project_id"] for i in drop_tl}, {"AMEA2026110002"})
        self.assertEqual(pl.removals(dash2, tl2, None), ([], []))
        updates, new3, _, _ = pl.plan(dash2, tl2, notices, mentions, NOW, mine=mine)
        self.assertNotIn(2, updates)
        self.assertEqual(new3, [])

    def test_server_active_guard(self):
        recent = (NOW - dt.timedelta(hours=5)).isoformat()
        self.assertTrue(pl.server_active([dash_row("AMEA2026100001", updated=recent)], [], NOW))
        self.assertFalse(pl.server_active([dash_row("AMEA2026100001", updated=recent, uid="ledger:k1")], [], NOW))
        self.assertFalse(pl.server_active([dash_row("AMEA2026100001")], [], NOW))

    def test_schema_guard(self):
        with self.assertRaises(ValueError):
            pl.records([["project_id"]], pl.DASH_HEAD, pl.DASH)
        with self.assertRaises(ValueError):
            pl.ledger_notices([["subject"]])


if __name__ == "__main__":
    unittest.main()
