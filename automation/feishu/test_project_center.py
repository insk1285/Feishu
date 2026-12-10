"""Offline synthetic tests: project risk and native page ownership."""
import copy
import json
import unittest
import native_project_center as page
from project_center_rules import derive_signals, SIGNAL_FIELDS


def row(**overrides):
    return {"Workflow Lane": "PRODUCTION_ACTIVE", "Current Stage": "Sequencing",
            "Progress Phase": "04 시퀀싱", "SIF State": "NOT_VERIFIED", **overrides}


class RiskTests(unittest.TestCase):
    def test_explicit_stage_high(self):
        for stage in ("Abnormal", "Resending Sample", "Sample QC Failed", "Lib QC Failed"):
            self.assertEqual(derive_signals(row(**{"Current Stage": stage}))["PM Risk"], "HIGH")
        self.assertEqual(derive_signals(row(**{"Current Stage": "not abnormal"}))["PM Risk"], "MONITOR")

    def test_late_sif_not_blocker(self):
        self.assertEqual(derive_signals(row())["PM Risk"], "MONITOR")

    def test_early_sif_and_prepayment(self):
        early = row(**{"Progress Phase": "01 계약/SIF", "Current Stage": "SIF requested"})
        self.assertEqual(derive_signals(early)["PM Issue"], "SIF_EVIDENCE_REVIEW")
        early["Prepayment"] = "YES"
        self.assertEqual(derive_signals(early)["PM Risk"], "MONITOR")

    def test_approved_prepayment_followup_and_later_stage_priority(self):
        early=row(**{"Prepayment":"YES","SIF State":"APPROVED",
                    "SIF 관리 구분":"SIF_APPROVED_FOLLOWUP",
                    "Progress Phase":"01 계약/SIF","Current Stage":"SIF Approved"})
        self.assertEqual(derive_signals(early)["PM Issue"],"SIF_APPROVED_START_FOLLOWUP")
        self.assertEqual(derive_signals(early)["PM Risk"],"MEDIUM")
        early.update({"Progress Phase":"04 시퀀싱","Current Stage":"Sequencing"})
        self.assertEqual(derive_signals(early)["PM Issue"],"STAGE_MONITOR")
        early["Current Stage"]="Sample QC Failed"
        self.assertEqual(derive_signals(early)["PM Risk"],"HIGH")
        early["Current Stage"]="Awaiting Feedback(BI form)"
        self.assertEqual(derive_signals(early)["PM Issue"],"BI_FORM_FEEDBACK")

    def test_blockers(self):
        for stage in ("Awaiting Feedback(Project Start)", "Awaiting Feedback(BI form)",
                      "Waiting PO/payment", "Add-seq"):
            self.assertEqual(derive_signals(row(**{"Current Stage": stage}))["PM Risk"], "MEDIUM")

    def test_unknown_not_normal(self):
        self.assertEqual(derive_signals({})["PM Risk"], "UNKNOWN")
        self.assertEqual(derive_signals(row(**{"Progress Phase": "진행 단계 미확인"}))["PM Risk"], "UNKNOWN")
        self.assertEqual(derive_signals(row(**{"Quote Match State": "MULTIPLE_QUOTE_REVIEW"}))["PM Risk"], "UNKNOWN")

    def test_partial_completion_high(self):
        self.assertEqual(derive_signals(row(**{"Completion Evidence": "PARTIAL_SUBPROJECT_COMPLETION_REVIEW"}))["PM Risk"], "HIGH")

    def test_payment_scope_and_conflict(self):
        item = row(**{"Workflow Lane": "PAYMENT_FOLLOWUP",
                      "Payment State": "SOURCE_RECEIPT_RECHECK_REQUIRED"})
        self.assertEqual(derive_signals(item)["PM Risk"], "UNKNOWN")
        item["Payment Owner Scope"] = "MY_VERIFIED"
        self.assertEqual(derive_signals(item)["PM Risk"], "HIGH")
        item["Payment State"] = "RECEIPT_NOT_VERIFIED"
        self.assertEqual(derive_signals(item)["PM Risk"], "MEDIUM")

    def test_archive_and_no_manual_writes(self):
        item = row(**{"Workflow Lane": "PAID_ARCHIVED", "관리 상태": "진행 중",
                      "관리 메모": "manual", "다음 확인일": "2026-11-25"})
        before = copy.deepcopy(item)
        values = derive_signals(item)
        self.assertEqual(values["PM Risk"], "CLOSED")
        self.assertEqual(set(values), set(SIGNAL_FIELDS))
        self.assertEqual(item, before)


class FakeCLI:
    def __init__(self):
        self.specs = page.build_specs()
        self.dashboard = None
        self.blocks = {}
        self.calls = []
        self.bad_type = False
        self.ignore_create = False
        self.preserve = {"dashboard_id": "dsh_existing", "name": "Different page"}
        self.other = []

    @property
    def writes(self):
        return [call for call in self.calls if call[0].endswith(("-create", "-update"))]

    def __call__(self, *args):
        self.calls.append(args)
        op = args[0]
        vals = dict(zip(args[1::2], args[2::2]))
        assert vals["--base-token"] == page.BASE
        if "--dashboard-id" in vals:
            assert self.dashboard and vals["--dashboard-id"] == self.dashboard["dashboard_id"]
        if op == "+table-list":
            return {"tables": [{"id": page.TABLE_ID, "name": page.TABLE}], "total": 1}
        if op == "+field-list":
            from native_overview_dashboard import required_fields
            fields = required_fields([x for x in self.specs if x["type"] != "text"])[page.TABLE]
            result = [{"id": "fld" + str(i), "name": n, "type": t}
                      for i, (n, t) in enumerate(fields.items())]
            if self.bad_type:
                result[0]["type"] = "number"
            return {"fields": result, "total": len(result)}
        if op == "+dashboard-list":
            return {"items": [self.preserve, *self.other] + ([self.dashboard] if self.dashboard else []),
                    "has_more": False}
        if op == "+dashboard-create":
            assert vals["--name"] == page.TITLE
            self.dashboard = {"dashboard_id": "blkNew", "name": page.TITLE}
            return {"dashboard": self.dashboard}
        if op == "+dashboard-get":
            return {"dashboard": copy.deepcopy(self.dashboard)}
        if op == "+dashboard-block-list":
            return {"items": [copy.deepcopy(x) for x in self.blocks.values()], "has_more": False}
        if op == "+dashboard-block-get":
            return {"block": copy.deepcopy(self.blocks[vals["--block-id"]])}
        if op == "+dashboard-block-update":
            self.blocks[vals["--block-id"]]["data_config"].update(json.loads(vals["--data-config"]))
            return {"updated": True}
        if op == "+dashboard-block-create":
            bid = "cht" + str(len(self.blocks))
            if not self.ignore_create:
                self.blocks[bid] = {"block_id": bid, "name": vals["--name"], "type": vals["--type"],
                                    "data_config": json.loads(vals["--data-config"]),
                                    "position": json.loads(vals.get("--position", "{}"))}
            return {"block": {"block_id": bid, "name": vals["--name"], "type": vals["--type"]}}
        raise AssertionError("forbidden call: " + op)


class PageTests(unittest.TestCase):
    def test_observed_order_uses_server_sequence_and_distinguishes_ties(self):
        def response(values):
            return {"data": {"dimensions": [{"field_name": "Payment State", "alias": "d"}],
                             "measures": [{"field_name": "Outstanding Balance M KRW",
                                           "aggregation": "sum", "alias": "m"}],
                             "main_data": [{"d": {"value": str(i)}, "m": {"value": n}}
                                           for i, n in enumerate(values)]}}
        for values, expected in [([8, 8, 2], "DESCENDING"), ([2, 8], "NOT_DESCENDING"),
                                 ([], "INSUFFICIENT_VARIATION"), ([1, 1], "INSUFFICIENT_VARIATION")]:
            self.assertEqual(page.observed_order(response(values)),
                             {"groups": len(values), "observed_order": expected})
        for value in (None, True, float("nan"), "2"):
            with self.assertRaisesRegex(RuntimeError, "AMBIGUOUS"):
                page.observed_order(response([value]))
        bad = response([8, 2])
        bad["data"]["main_data"][1]["d"] = {"value": "0"}
        with self.assertRaisesRegex(RuntimeError, "AMBIGUOUS"):
            page.observed_order(bad)

    def test_view_order_preserves_metadata_drift_and_never_writes(self):
        cli = FakeCLI()
        page.reconcile("apply", runner=cli)
        block = next(b for b in cli.blocks.values() if b["name"] == page.OUTSTANDING_CHART)
        del block["data_config"]["group_by"][0]["sort"]
        def read(*args):
            if args[0] == "+dashboard-block-get-data":
                self.assertEqual(args, ("+dashboard-block-get-data", "--base-token", page.BASE,
                                        "--block-id", block["block_id"]))
                return {"data": {"dimensions": [{"field_name": "Payment State", "alias": "d"}],
                                 "measures": [{"aggregation": "sum", "alias": "m",
                                               "field_name": "Outstanding Balance M KRW"}],
                                 "main_data": []}}
            return cli(*args)
        before = len(cli.writes)
        result = page.reconcile("view-order", "blkNew", read)
        self.assertEqual((result["drift"], result["writes"]), (1, 0))
        block["data_config"]["filter"]["conditions"].pop()
        with self.assertRaisesRegex(RuntimeError, "PRECONDITION"):
            page.reconcile("view-order", "blkNew", read)
        self.assertEqual(len(cli.writes), before)

    def test_repair_sets_only_absent_outstanding_sort_and_verify_is_read_only(self):
        cli = FakeCLI()
        page.reconcile("apply", runner=cli)
        block = next(b for b in cli.blocks.values() if b["name"] == page.OUTSTANDING_CHART)
        original = copy.deepcopy(cli.blocks)
        del block["data_config"]["group_by"][0]["sort"]
        before = len(cli.writes)
        self.assertEqual(page.reconcile("repair-sort", "blkNew", cli)["writes"], 1)
        self.assertEqual(cli.blocks, original)
        self.assertEqual(cli.writes[-1][-4:-1], ("--block-id", block["block_id"], "--data-config"))
        self.assertEqual(list(json.loads(cli.writes[-1][-1])), ["group_by"])
        self.assertEqual(page.reconcile("repair-sort", "blkNew", cli)["writes"], 0)
        self.assertEqual(page.reconcile("verify", "blkNew", cli)["drift"], 0)
        self.assertEqual(len(cli.writes), before + 1)

    def test_repair_refuses_wrong_page_other_drift_and_edited_scope_or_sort(self):
        cli = FakeCLI()
        for expected in ("", "blkNew"):
            with self.assertRaises(RuntimeError):
                page.reconcile("repair-sort", expected, cli)
        self.assertFalse(cli.writes)
        page.reconcile("apply", runner=cli)
        block = next(b for b in cli.blocks.values() if b["name"] == page.OUTSTANDING_CHART)
        cfg = block["data_config"]
        before = len(cli.writes)
        cfg["group_by"][0]["sort"]["order"] = "asc"
        with self.assertRaisesRegex(RuntimeError, "SORT_REPAIR_PRECONDITION"):
            page.reconcile("repair-sort", "blkNew", cli)
        del cfg["group_by"][0]["sort"]
        cfg["filter"]["conditions"].pop()
        with self.assertRaisesRegex(RuntimeError, "SORT_REPAIR_PRECONDITION"):
            page.reconcile("repair-sort", "blkNew", cli)
        cli.blocks.pop("cht0")
        with self.assertRaisesRegex(RuntimeError, "CONFIG_REVIEW"):
            page.reconcile("repair-sort", "blkNew", cli)
        self.assertEqual(len(cli.writes), before)

    def test_repair_detects_unpersisted_sort_after_one_request(self):
        cli = FakeCLI()
        page.reconcile("apply", runner=cli)
        block = next(b for b in cli.blocks.values() if b["name"] == page.OUTSTANDING_CHART)
        del block["data_config"]["group_by"][0]["sort"]
        attempts = []
        def no_update(*args):
            if args[0] == "+dashboard-block-update":
                attempts.append(args)
                return {"updated": True}
            return cli(*args)
        with self.assertRaisesRegex(RuntimeError, "SORT_WRITE_SENT_READBACK_FAILED"):
            page.reconcile("repair-sort", "blkNew", no_update)
        self.assertEqual(len(attempts), 1)

    def test_native_singletons_and_rendered_text_verify_without_writes(self):
        cli = FakeCLI()
        page.reconcile("apply", runner=cli)
        for block in cli.blocks.values():
            config = block["data_config"]
            for condition in config.get("filter", {}).get("conditions", []):
                if condition["operator"] == "is":
                    condition["value"] = [condition["value"]]
            if block["name"] == "업무 안내":
                config["text"] = config["text"].removeprefix("# ").replace("**", "").replace("\n", "")
        before = len(cli.writes)
        self.assertEqual(page.reconcile("verify", runner=cli)["drift"], 0)
        payment = next(b for b in cli.blocks.values() if b["name"] == "결제 관리 건수")
        owner = next(c for c in payment["data_config"]["filter"]["conditions"] if c["field_name"] == "Payment Owner Scope")
        owner["value"].append("other private value")
        result = page.reconcile("plan", runner=cli)
        self.assertEqual(result["drift"], 1)
        self.assertIn("filter", result["drift_details"]["결제 관리 건수"])
        self.assertNotIn("other private value", json.dumps(result))
        with self.assertRaisesRegex(RuntimeError, "CONFIG_REVIEW"):
            page.reconcile("verify", runner=cli)
        self.assertEqual(len(cli.writes), before)

    def test_readback_never_discards_real_text_or_filter_changes(self):
        specs = {s["name"]: s for s in page.build_specs()}
        note = specs["업무 안내"]
        modified = {"text": note["data_config"]["text"].replace("MY_VERIFIED", "ALL")}
        self.assertEqual(page.readback_config(modified, note), modified)
        payment = specs["결제 관리 건수"]
        changed = copy.deepcopy(payment["data_config"])
        condition = changed["filter"]["conditions"][0]
        condition["value"] = [condition["value"]]
        condition["operator"] = "isNot"
        self.assertEqual(page.readback_config(changed, payment), changed)

    def test_shared_payment_titles_and_legacy_block_preservation(self):
        self.assertIn("모든 Sales Base 열람자", page.navigation_note())
        cli = FakeCLI()
        page.reconcile("apply", runner=cli)
        block = next(row for row in cli.blocks.values() if row["name"] == "결제 관리 건수")
        block["name"] = "내 담당 결제 확인"
        plan = page.reconcile("plan", runner=cli)
        self.assertEqual((plan["missing"], plan["drift"]), (0, 1))
        writes = len(cli.writes)
        with self.assertRaisesRegex(RuntimeError, "CONFIG_REVIEW"):
            page.reconcile("apply", "blkNew", cli)
        self.assertEqual(len(cli.writes), writes)

    def test_project_only_and_owner_scoped(self):
        for s in page.build_specs():
            if s["type"] == "text":
                continue
            c = s["data_config"]
            self.assertEqual(c["table_name"], page.TABLE)
            f = {x["field_name"]: x.get("value") for x in c["filter"]["conditions"]}
            if f["Workflow Lane"] != "PRODUCTION_ACTIVE":
                self.assertEqual(f["Payment Owner Scope"], "MY_VERIFIED")
            else:
                self.assertNotIn("Payment Owner Scope", f)
            self.assertNotEqual(s["type"], "ranking")

    def test_current_and_carryover_are_disjoint_and_archive_is_historical(self):
        specs = {s["name"]:s for s in page.build_specs()}
        def filters(name):
            return specs[name]["data_config"]["filter"]["conditions"]
        for name in ("보드상 진행 중", "자동 위험 HIGH", "결제 관리 건수",
                     "현재 입력 연결 검토", "현재 입력 상태 근거", "상태별 미수금 (M KRW)"):
            self.assertIn(page.cond(page.COVERAGE, page.CURRENT), filters(name))
        for name in ("진행 이전 원본 보존", "결제 이전 원본 보존"):
            self.assertIn(page.cond(page.COVERAGE, page.CARRYOVER), filters(name))
        self.assertFalse(any(c["field_name"]==page.COVERAGE
                             for c in filters("입금 검증 보관 기록")))
        self.assertIn(page.cond(page.COVERAGE, operator="isEmpty"), filters("진행 기록 미분류"))

    def test_text_guidance_uses_only_supported_markdown(self):
        note = page.navigation_note()
        self.assertNotIn("](", note)
        self.assertIn("01 오늘 확인", note)
        self.assertIn("04 위험 검토", note)

    def test_conflicting_dashboard_identifiers_fail(self):
        with self.assertRaisesRegex(RuntimeError, "DASHBOARD_ID_CONFLICT"):
            page.dashboard_identity({"id": "one", "dashboard_id": "two"})

    def test_plan_read_only(self):
        cli = FakeCLI()
        result = page.reconcile("plan", runner=cli)
        self.assertEqual(result["missing"], len(cli.specs))
        self.assertEqual(cli.writes, [])

    def test_create_verify_idempotent(self):
        cli = FakeCLI()
        result = page.reconcile("apply", runner=cli)
        self.assertEqual(result["writes"], 1 + len(cli.specs))
        self.assertFalse(result["layout_review"])
        self.assertEqual(cli.preserve["name"], "Different page")
        self.assertEqual(page.reconcile("verify", runner=cli)["writes"], 0)
        writes_before = len(cli.writes)
        self.assertEqual(page.reconcile("apply", "blkNew", cli)["writes"], 0)
        self.assertEqual(len(cli.writes), writes_before)

    def test_unreviewed_existing_id_rejected(self):
        cli = FakeCLI()
        cli.dashboard = {"dashboard_id": "blkNew", "name": page.TITLE}
        with self.assertRaisesRegex(RuntimeError, "REVIEW_EXISTING_ID"):
            page.reconcile("apply", runner=cli)
        self.assertEqual(cli.writes, [])

    def test_duplicate_title_and_schema_drift_stop_writes(self):
        cli = FakeCLI()
        cli.dashboard = {"dashboard_id": "blkNew", "name": page.TITLE}
        cli.other = [{"dashboard_id": "blkDuplicate", "name": page.TITLE}]
        with self.assertRaisesRegex(RuntimeError, "DUPLICATE_TITLE"):
            page.reconcile("apply", runner=cli)
        self.assertEqual(cli.writes, [])
        cli = FakeCLI()
        cli.bad_type = True
        with self.assertRaisesRegex(RuntimeError, "SOURCE_FIELD_TYPE"):
            page.reconcile("apply", runner=cli)
        self.assertEqual(cli.writes, [])

    def test_apply_does_not_modify_drift_or_user_blocks(self):
        cli = FakeCLI()
        page.reconcile("apply", runner=cli)
        cli.blocks["chtUser"] = {"block_id": "chtUser", "name": "User note", "type": "text"}
        self.assertEqual(page.reconcile("apply", "blkNew", cli)["writes"], 0)
        cli.blocks["cht1"]["data_config"]["filter"]["conditions"][0]["value"] = "PAID_ARCHIVED"
        before = len(cli.writes)
        with self.assertRaisesRegex(RuntimeError, "CONFIG_REVIEW"):
            page.reconcile("apply", "blkNew", cli)
        self.assertEqual(len(cli.writes), before)
        self.assertIn("chtUser", cli.blocks)

    def test_missing_creation_readback_fails(self):
        cli = FakeCLI()
        cli.ignore_create = True
        with self.assertRaisesRegex(RuntimeError, "READBACK_FAILED"):
            page.reconcile("apply", runner=cli)
        self.assertEqual(len(cli.writes), 2)  # page and only the first block

    def test_recovery_preserves_layout(self):
        cli = FakeCLI()
        page.reconcile("apply", runner=cli)
        old = copy.deepcopy(cli.blocks["cht0"])
        cli.blocks.pop("cht" + str(len(cli.specs) - 1))
        result = page.reconcile("apply", "blkNew", cli)
        self.assertEqual(result["writes"], 1)
        self.assertEqual(cli.blocks["cht0"], old)
        self.assertNotIn("--position", cli.writes[-1])


if __name__ == "__main__":
    unittest.main()
