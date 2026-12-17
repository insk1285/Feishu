"""Synthetic Feishu and Notion records only."""
import unittest

import ongoing_plan as op

KEY = "AMEA0000001-2"


def board(key=KEY, **changes):
    return {"Source Key": "PROJECT:" + key, "AMEA": key, "PM Source Coverage": "CURRENT_INPUT",
            "Workflow Lane": "PRODUCTION_ACTIVE", "Quote Full Name": "Study",
            "Institution": [{"text": "Lab"}], "Customer": "Contact", "Service": "mRNASeq",
            "Current Stage": "QC", "Progress %": 0, **changes}


def page(**fields):
    return {"record_id": "row", "fields": {"AMEA No.": KEY, "Sync": True, **fields}}


class SifWaitTests(unittest.TestCase):
    TODAY = op.date(2026, 12, 15)

    def test_migrate_grouped_rows_without_regression(self):
        for target in ("SIF Requested", "SIF Received", "SIF Approved"):
            source = board(**{"Current Stage": target.lower()})
            old = page(**{"진행 상태": "Quot Issued"})
            patch = op.plan([source], [old])[1][0][1]
            self.assertEqual(patch["진행 상태"], target)
            old["fields"].update(patch)
            self.assertFalse(op.plan([source], [old])[1])
        for current in ("PO received", "Sample Sent", "Payment completed", "Hold"):
            edits = op.plan([source], [page(**{"진행 상태": current})])[1]
            self.assertEqual(edits[0][1].get("진행 상태", current),
                             "SIF Approved" if current == "PO received" else current)

    def test_approval_requires_explicit_evidence(self):
        for state, stage, expected in [("SUBMITTED", "SIF received", False), ("", "Sample QC", False),
                                       ("APPROVED", "Sample QC", True), ("", "SIF Approved", True)]:
            row = board(**{"SIF State": state, "Current Stage": stage})
            fields = op.plan([row], [])[0][0]
            self.assertEqual(bool(fields.get("SIF Approved")), expected)
            if expected:
                self.assertTrue(fields["SIF 제출"])
                self.assertFalse(fields.get("SIF 대기"))
        old = page(**{"SIF Approved": True})
        edit = op.plan([board(**{"SIF State": "SUBMITTED", "Current Stage": "SIF received"})], [old])[1]
        self.assertIs(edit[0][1]["SIF Approved"], False)

    def fields(self, prepay=None, key=KEY, po=None, **row):
        evidence = {key: {"PO received": po}} if po else None
        create, = op.plan([board(key, **{"Source Key": "PROJECT:" + key, **row})], [], evidence, prepay=prepay,
                          today=self.TODAY)[0]
        return {k: create.get(k) for k in ("Prepayment", "SIF 제출", "SIF 대기")}

    def test_prepaid_project_waits_until_sif_submitted(self):
        waiting = self.fields({KEY: "미사용"}, **{"Current Stage": "SIF requested"})
        self.assertEqual(waiting, {"Prepayment": "미사용", "SIF 제출": None, "SIF 대기": True})
        for stage in ("SIF received", "SIF approved", "Sample QC review", "Library preparation", "Data ready"):
            self.assertEqual(self.fields({KEY: "미사용"}, **{"Current Stage": stage})["SIF 대기"], None)
        submitted = self.fields({KEY: "일부 사용"}, **{"Current Stage": "SIF requested", "SIF State": "SUBMITTED"})
        self.assertEqual(submitted, {"Prepayment": "일부 사용", "SIF 제출": True, "SIF 대기": None})

    def test_any_project_waits_a_week_after_po_received(self):
        stage = {"Current Stage": "CSS invitation"}
        self.assertEqual(self.fields(None, "AMEA2026110101", **stage)["SIF 대기"], None)    # no PO: never waits
        self.assertEqual(self.fields(None, "AMEA2026110101", po="2026-12-09", **stage)["SIF 대기"], None)  # 6 days
        self.assertEqual(self.fields(None, "AMEA2026110101", po="2026-12-08", **stage)["SIF 대기"], True)  # 7 days
        self.assertEqual(self.fields(None, "AMEA2026110101", po="2026-11-01",
                                     **{"Current Stage": "SIF received"})["SIF 대기"], None)
        self.assertEqual(op.created_on("AMEA2026133101"), None)

    def test_po_date_already_in_notion_counts(self):
        old = page(**{"PO received": "2026-12-01", "SIF 대기": False})
        _, updates, _ = op.plan([board(**{"Current Stage": "CSS invitation"})], [old], today=self.TODAY)
        self.assertIs(updates[0][1]["SIF 대기"], True)

    def test_labels_from_board_flag_and_drawn_prepayments(self):
        self.assertEqual(self.fields(None, **{"Current Stage": "SIF requested", "Prepayment": "YES"})["SIF 대기"], True)
        self.assertEqual(self.fields({KEY: "선결제 차감"}, **{"Current Stage": "SIF requested"}),
                         {"Prepayment": "선결제 차감", "SIF 제출": None, "SIF 대기": None})
        self.assertEqual(self.fields({KEY: "취소"}, **{"Current Stage": "SIF requested"})["SIF 대기"], None)

    def test_submission_reopens_a_hidden_row(self):
        old = page(**{"Prepayment": "미사용", "SIF 제출": False, "SIF 대기": True})
        _, updates, _ = op.plan([board(**{"Current Stage": "SIF received"})], [old], prepay={KEY: "미사용"})
        changes = updates[0][1]
        self.assertEqual((changes["SIF 제출"], changes["SIF 대기"]), (True, False))


class OngoingPlanTests(unittest.TestCase):
    def test_active_projection_and_repeat(self):
        rows = [board(**{"USD": 1, "PO Evidence": "REPORT_STATEMENT_INFERRED",
                         "PO sent": True, "Sample Pickup": "unverified", "Last Sync KST": "today"})]
        creates, updates, stats = op.plan(rows, [])
        self.assertEqual(creates, [{
            "AMEA No.": KEY, "프로젝트명": "Study", "고객명": "Contact", "소속 기관": "Lab",
            "Service": "mRNA-seq", "Sync": True, "진행 상황": "[Feishu] 진행 중 · QC · 0%",
        }])
        self.assertEqual((updates, stats["active"], stats["create"]), ([], 1, 1))
        creates, updates, stats = op.plan(rows, [page(**creates[0])])
        self.assertEqual((creates, updates, stats["unchanged"]), ([], [], 1))

    def test_missing_and_ambiguous_fields(self):
        for name, expected in [("Display", "Display"), ("", KEY)]:
            row = board(**{"Quote Full Name": "", "Project Display Name": name,
                           "Institution": "Lab, Lab", "Customer": "", "Service": "WGS + WES",
                           "Progress %": "NaN", "Current Stage": "Sample\nQC"})
            create = op.plan([row], [])[0][0]
            self.assertEqual(create, {"AMEA No.": KEY, "Sync": True, "프로젝트명": expected,
                                      "SIF 제출": True, "진행 상황": "[Feishu] 진행 중 · Sample QC"})
        for option in op.SERVICES:
            self.assertEqual(op.plan([board(Service=option)], [])[0][0]["Service"], option)

    def test_learned_stage_milestones_fill_blank_status(self):
        reported = {"PM Status Check": "STAGE_REPORTED"}
        for stage, expected in [("🟡 Contract 생성", "Quot Issued"), ("SIF requested", "SIF Requested"),
                                ("SIF received", "SIF Received"), ("Sample QC issue", "Sample Sent"),
                                ("Library preparation", "Sample Sent"), ("Statement confirmation", "State Confirm")]:
            self.assertEqual(op.plan([board(**{"Current Stage": stage, **reported})], [])[0][0]["진행 상태"],
                             expected, stage)
        mixed = board(**{"Current Stage": "Library preparation", "PM Status Check": "MIXED_X_STAGES"})
        self.assertEqual(op.plan([mixed], [])[0][0]["진행 상태"], "Sample Sent")  # named lab step is enough
        # PO mail evidence lifts a pre-sample stage to PO received
        po = {KEY: {"PO received": "2026-12-10", "PO sent": True}}
        update = op.plan([board(**{"Current Stage": "SIF requested"})], [page()], po)[1][0][1]
        self.assertEqual((update["진행 상태"], update["PO received"], update["PO sent"]),
                         ("PO received", "2026-12-10", True))
        # milestones move forward only; values outside the milestone list are never replaced
        lab = board(**{"Current Stage": "Library preparation", **reported})
        for current, expected in [("Quot Issued", "Sample Sent"), ("PO received", "Sample Sent"),
                                  ("Hold", None), ("CSS만료", None), ("State Confirm", None),
                                  ("Sample Sent", None)]:
            updates = op.plan([lab], [page(**{"진행 상태": current})], po)[1]
            self.assertEqual((updates[0][1] if updates else {}).get("진행 상태"), expected, current)
        sif = board(**{"Current Stage": "SIF requested"})
        self.assertEqual(op.plan([sif], [page(**{"진행 상태": "Quot Issued"})], po)[1][0][1]["진행 상태"],
                         "PO received")
        self.assertEqual(op.plan([sif], [page(**{"진행 상태": "Quot Issued"})])[1][0][1]["진행 상태"], "SIF Requested")
        self.assertNotIn("진행 상태", op.plan([sif], [page(**{"진행 상태": "Sample Sent"})], po)[1][0][1])

    def test_service_falls_back_to_quote_name(self):
        for name, expected in [("Korea-Yonsei Univ.-11-PMP-6Gb-Han-AMEA1", "PMP"),
                               ("Korea-Jeju Univ.-1-Special Shipment-Kang-AMEA1", "Special Shipment"),
                               ("Korea-Konkuk Univ.-6-ShotgunMetagenome-5Gb-WOBI", "Shotgun"),
                               ("Korea-Dongguk Univ.-2-mouse-scRNA-seq-120Gb-WOBI", "scRNA-seq"),
                               ("Korea-LAB-8-mouse-FFPE-scRNASeq-Flex-WOBI", "scRNA-seq"),
                               ("Korea-CAU-6-human-DeepDIA-WBI", "Proteomics"),
                               ("Korea-X-21-ExosomalSmalRNASeq-WOBI", "small RNA-seq"),
                               ("Korea-X-6-human-mRNASeq-6Gb", "mRNA-seq"), ("Korea-X-1-Consulting", None)]:
            row = board(**{"Service": "", "Quote Full Name": name})
            self.assertEqual(op.plan([row], [])[0][0].get("Service"), expected, name)
        self.assertEqual(op.plan([board(**{"Quote Full Name": "X-PMP"})], [])[0][0]["Service"], "mRNA-seq")

    def test_invalid_stale_conflicting_and_duplicate_keys_are_skipped(self):
        for fields, counter in [
            ({"Source Key": "PROJECT:AMEA0000002"}, "invalid"), ({"AMEA": ""}, "invalid"),
            ({"PM Source Coverage": "CARRYOVER_REVIEW"}, "stale"),
            ({"PM Source Coverage": ""}, "stale"), ({"PM Data Check": "CONFLICT"}, "conflicts"),
            ({"Workflow Lane": "UNKNOWN"}, "inactive"),
        ]:
            creates, updates, stats = op.plan([board(**fields)], [page()])
            self.assertEqual((creates, updates, stats[counter]), ([], [], 1))
        for source, target in [
            ([board(), board()], []),
            ([board(), board(**{"PM Source Coverage": "CARRYOVER_REVIEW"})], [page()]),
            ([board(), board(**{"AMEA": "AMEA0000002"})], []),
            ([board()], [page(), page()]),
        ]:
            creates, updates, stats = op.plan(source, target)
            self.assertEqual((creates, updates, stats["duplicates"]), ([], [], 1))

    def test_manual_notes_status_and_sync_control(self):
        row = board(**{"Current Stage": "Sample Sent", "Progress %": "42.5%"})
        old = page(**{"진행 상황": "  담당자 메모\n둘째 줄\n", "진행 상태": "PO received", "고객명": "Manual",
                      "프로젝트명": "Name", "Service": "WES", "USD": 5, "Forecast": True})
        changes = op.plan([row], [old])[1][0][1]
        self.assertEqual(changes, {"소속 기관": "Lab", "진행 상태": "Sample Sent", "SIF 제출": True,  # PO received → forward
                                   "진행 상황": "[Feishu] 진행 중 · Sample Sent · 42.5%\n  담당자 메모\n둘째 줄\n"})
        old["fields"].update(changes)
        row["Progress %"] = 85
        self.assertEqual(op.plan([row], [old])[1], [
            ("row", {"진행 상황": "[Feishu] 진행 중 · Sample Sent · 85%\n  담당자 메모\n둘째 줄\n"})])
        for value in [False, None, "true"]:
            old["fields"]["Sync"] = value
            self.assertEqual(op.plan([row], [old])[2]["paused"], 1)
        self.assertEqual(op.plan([], [old])[:2], ([], []))

    def test_explicit_milestones_only(self):
        for stage, expected in [
            ("Quote issued", "Quot Issued"), ("Sample Received", "Sample Sent"),
            ("Sample QC", "Sample Sent"), ("Data released", "Date release"),
            ("Statement confirmed", "State Confirm"), ("Sample QC Failed", None),
            ("Waiting PO/Payment", None), ("Report Ready", None), ("Sequencing", "Sample Sent"),
        ]:
            row = board(**{"Current Stage": stage, "PM Status Check": "STAGE_REPORTED",
                           "Service": "Whole Genome Sequencing"})
            fields = op.plan([row], [])[0][0]
            self.assertEqual(fields.get("진행 상태"), expected)
            self.assertEqual(fields["Service"], "WGS")
        mixed = board(**{"Current Stage": "Sample QC", "PM Status Check": "MIXED_X_STAGES"})
        self.assertNotIn("진행 상태", op.plan([mixed], [])[0][0])

    def test_no_truncation_of_manual_note(self):
        row = page(**{"진행 상황": "a" * 20000})
        _, updates, stats = op.plan([board()], [row])
        self.assertNotIn("진행 상황", updates[0][1])
        self.assertEqual(stats["note_limit"], 1)

    def test_stage_is_not_payment_and_inactive_rows_never_created(self):
        direct = board(**{"Current Stage": "Sample Sent"})
        self.assertEqual(op.plan([direct], [])[0][0]["진행 상태"], "Sample Sent")
        paid = board(**{"Current Stage": "Payment completed", "Progress %": 100,
                        "Payment Owner Scope": "MY_VERIFIED", "Payment State": "PAID_VERIFIED"})
        for lane in ("PRODUCTION_ACTIVE", "PAYMENT_FOLLOWUP", "PAID_ARCHIVED"):
            paid["Workflow Lane"] = lane
            if lane != "PRODUCTION_ACTIVE":
                self.assertEqual(op.plan([paid], [])[:2], ([], []))
            fields = op.plan([paid], [page()])[1][0][1]
            self.assertEqual(fields.get("진행 상태"), "Payment completed" if lane == "PAID_ARCHIVED" else None)
        for changes in [{"Payment State": ""}, {"Payment Owner Scope": "OWNER_UNVERIFIED"}]:
            fields = op.plan([paid | changes], [page()])[1][0][1]
            self.assertNotIn("진행 상태", fields)


if __name__ == "__main__":
    unittest.main()
