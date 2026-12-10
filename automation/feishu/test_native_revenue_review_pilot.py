import copy
import json
import unittest
from unittest.mock import Mock,patch
from native_revenue_review_pilot import *
import native_revenue_review_pilot as pilot
from test_dashboard_drilldown_plan import sources,inv

def fixture(counts=None):
    out={}
    offset=0
    for month,count in (EXPECTED_COUNTS if counts is None else counts).items():
        s=sources(month=month,rows=[inv("209126"+str(offset+i+1).zfill(6),month=month)
                                    for i in range(count)],
                  count=count,gross=11000*count,net=10000*count)
        for tab in ("BI Revenue Net VAT Monthly","Revenue Source Authority"):
            for r in s[tab]:
                field="Verified At KST" if tab=="BI Revenue Net VAT Monthly" else "Verified KST"
                r[field]=month+"-15 09:00:00 KST"
        s["BI Revenue Lifecycle Monthly"][0]["Snapshot KST"]=month+"-15 09:00:00 KST"
        for tab,rows in s.items():
            out.setdefault(tab,[]).extend(rows)
        offset+=count
    return out

class Fake:
    def __init__(self,source):
        self.ts={OFFICIAL_ID:OFFICIAL,"tblOriginal":"Unrelated source"}
        self.ds={"blkOriginal":"Existing Dashboard"}
        official=snapshot(source)["official"]
        self.rows={OFFICIAL_ID:[{"record_id":"recOfficial"+str(i),"fields":official[m]}
                               for i,m in enumerate(MONTHS)]}
        self.charts={}
        self.writes=[]
    def tables(self):return dict(self.ts)
    def pages(self):return dict(self.ds)
    def records(self,t):return copy.deepcopy(self.rows[t])
    def fields(self,t):
        return [{"field_name":k,"field_id":"fld"+str(i),"type":v,"is_primary":k=="Invoice No"}
                for i,(k,v) in enumerate(REVIEW_FIELDS.items())]
    def create_table(self):
        self.writes.append("table")
        self.ts["tblReview"]=REVIEW;self.rows["tblReview"]=[]
        return "tblReview"
    def bind_empty_recovery_table(self,t):
        if t!=RECOVERY_TABLE or self.rows[t]:
            fail("RECOVERY_TABLE_NOT_PROVEN_EMPTY")
    def create_members(self,t,rows):
        self.writes.append("members")
        for r in rows:
            self.rows[t].append({"record_id":"recMember"+str(len(self.rows[t])),"fields":copy.deepcopy(r)})
    def create_page(self):
        self.writes.append("page");self.ds["blkReview"]=TITLE
        return "blkReview"
    def create_block(self,p,c):
        self.writes.append("block");self.charts[c["name"]]=copy.deepcopy(c)
    def verify_page(self,p,charts):
        if self.charts!={c["name"]:c for c in charts}:fail("FAKE_CHART_DRIFT")

class RefreshPreviewTests(unittest.TestCase):
    def setUp(self):
        old=fixture()
        self.b=Fake(old)
        reconcile(old,self.b,"apply",snapshot(old)["digest"])
        self.b.ts[RECOVERY_TABLE]=self.b.ts.pop("tblReview")
        self.b.rows[RECOVERY_TABLE]=self.b.rows.pop("tblReview")
        self.b.rows[RECOVERY_TABLE][0]["fields"][EXCLUDE]=True
        self.b.rows[RECOVERY_TABLE][0]["fields"]["제외 사유"]="private review note"
        self.b.writes=[]
        self.s=fixture({"2026-10":48,"2026-11":57})
        self.b.rows[OFFICIAL_ID]=[{"record_id":"recOfficial"+str(n),"fields":r}
                                 for n,r in enumerate(evidence_rows(self.s))]

    def test_expand_90_to_105_without_writes_or_manual_loss(self):
        before=copy.deepcopy(self.b.rows)
        out=refresh_plan(self.s,self.b)
        self.assertEqual(out["state"],"REFRESH_PREVIEW_READY")
        self.assertEqual((out["existing_members"],out["current_verified_members"],
                          out["proposed_creates"],out["proposed_deletes"]),(90,105,15,0))
        self.assertEqual(out["existing_exclusions"],1)
        self.assertEqual(out["months"]["2026-10"]["selected_count"],47)
        self.assertEqual(out["months"]["2026-11"]["selected_count"],57)
        self.assertFalse(out["apply_allowed"])
        self.assertEqual(out["generation_members"],105)
        self.assertEqual(out["generation_state"],"PRIVATE_PREVIEW_ONLY")
        self.assertRegex(out["generation_digest"],r"^[0-9a-f]{64}$")
        self.assertTrue(all(not m["publication_enabled"] for m in out["months"].values()))
        self.assertEqual(self.b.rows,before)
        self.assertEqual(self.b.writes,[])
        self.assertNotIn("private review note",json.dumps(out))
        self.assertNotIn("209126000001",json.dumps(out))
        self.assertEqual(out["review_digest"],refresh_plan(self.s,self.b)["review_digest"])

    def test_ui_audit_reads_frozen_config_and_rehearses_current_members_no_writes(self):
        before=copy.deepcopy(self.b.rows)
        out=refresh_plan(self.s,self.b,audit_ui=True)
        ui=out["ui_readiness"]
        self.assertEqual(ui["frozen_chart_blocks"],5)
        self.assertEqual(ui["frozen_expected_points"],8)
        self.assertEqual(ui["candidate_expected_points"],8)
        self.assertEqual(ui["frozen_months"]["2026-11"]["original_count"],42)
        nov=ui["candidate_months"]["2026-11"]
        self.assertEqual(nov["original_count"],57)
        self.assertEqual(nov["trial_exclusions"]["1"]["selected_after"],56)
        self.assertEqual(nov["trial_exclusions"]["2"]["selected_after"],55)
        self.assertEqual(nov["trial_exclusions"]["2"]["restored_selected"],57)
        oct=ui["candidate_months"]["2026-10"]
        self.assertEqual(oct["excluded_count"],1)
        self.assertEqual(oct["trial_exclusions"]["2"]["restored_selected"],47)
        self.assertEqual(ui["browser_click_membership"],"NOT_TESTED")
        self.assertFalse(ui["publication_enabled"])
        self.assertEqual(self.b.rows,before)
        self.assertEqual(self.b.writes,[])
        self.assertNotIn("private review note",json.dumps(out))
        self.assertNotIn("209126000001",json.dumps(out))

    def test_ui_audit_detects_chart_drift(self):
        next(c for c in self.b.charts.values() if c["type"]=="line")["data_config"]["series"]=[]
        with self.assertRaisesRegex(DrilldownError,"FAKE_CHART_DRIFT"):
            refresh_plan(self.s,self.b,audit_ui=True)
        self.assertFalse(self.b.writes)

    def test_ui_audit_detects_manual_drift_after_chart_read(self):
        old=self.b.verify_page
        def drift(page,charts):
            old(page,charts)
            self.b.rows[RECOVERY_TABLE][0]["fields"]["제외 사유"]="edited during audit"
        self.b.verify_page=drift
        with self.assertRaisesRegex(DrilldownError,"UI_TARGET_OR_OFFICIAL_DRIFT"):
            refresh_plan(self.s,self.b,audit_ui=True)
        self.assertFalse(self.b.writes)

    def test_ui_rehearsal_empty_and_all_excluded(self):
        generation,_=self.generation_fixture()
        row=copy.deepcopy(generation["members"][0])
        row[EXCLUDE]=True
        month=row["Month"]
        out=rehearse_point_selection([row])[month]
        self.assertEqual(out["selected_count"],0)
        self.assertEqual(out["trial_exclusions"]["1"]["state"],"NOT_ENOUGH_INCLUDED_MEMBERS")
        with self.assertRaisesRegex(DrilldownError,"UI_REHEARSAL_NO_MEMBERS"):
            rehearse_point_selection([])
        with self.assertRaisesRegex(DrilldownError,"UI_REHEARSAL_MEMBER_OR_MANUAL_STATE"):
            rehearse_point_selection([row,row])

    def stage_fixture(self):
        preview,generation=pilot._read_refresh_generation(self.s,self.b)
        base="PrivateSyntheticBase"
        table="tblPrivateStage"
        class Stage:
            def __init__(stage):
                stage.rows=[]
                stage.batches=[]
                stage.proof="a"*64
            def assert_private_target(stage,b,t):
                if (b,t)!=(base,table):
                    raise DrilldownError("WRONG_STAGE_TARGET")
                return stage.proof
            def fields(stage,b,t):
                stage.assert_private_target(b,t)
                return self.b.fields(RECOVERY_TABLE)
            def records(stage,b,t):
                stage.assert_private_target(b,t)
                return copy.deepcopy(stage.rows)
            def create_members(stage,b,t,rows):
                stage.assert_private_target(b,t)
                stage.batches.append(len(rows))
                for row in rows:
                    stage.rows.append({"record_id":"recStage"+str(len(stage.rows)),
                                       "fields":copy.deepcopy(row)})
        stage=Stage()
        def run(**overrides):
            args={"approved_digest":preview["generation_digest"],
                  "target_base":base,"target_table":table}
            args.update(overrides)
            return private_stage_transaction(
                lambda:pilot._read_refresh_generation(self.s,self.b),stage,**args)
        return stage,run,generation

    def test_private_stage_105_exact_create_batches_and_manual_state(self):
        stage,run,generation=self.stage_fixture()
        source_before=copy.deepcopy(self.b.rows)
        result=run()
        self.assertEqual(stage.batches,[25,25,25,25,5])
        self.assertEqual(result["members"],105)
        self.assertEqual(result["review_writes"],105)
        self.assertFalse(result["publication_enabled"])
        self.assertEqual(result["tenant_permissions"],"NOT_ATTESTED")
        self.assertEqual(self.b.rows,source_before)
        self.assertEqual(self.b.writes,[])
        self.assertEqual([r["fields"] for r in stage.rows],generation["members"])
        self.assertEqual(sum(r["fields"][EXCLUDE] for r in stage.rows),1)
        self.assertNotIn("private review note",json.dumps(result))
        self.assertNotIn("209126000001",json.dumps(result))
        with self.assertRaisesRegex(DrilldownError,"STAGE_TARGET_NOT_EMPTY"):
            run()
        self.assertEqual(stage.batches,[25,25,25,25,5])

    def test_private_stage_refuses_bad_approval_or_isolation(self):
        stage,run,_=self.stage_fixture()
        for args in ({"approved_digest":"0"*64},{"target_base":BASE},
                     {"target_table":OFFICIAL_ID},{"target_table":RECOVERY_TABLE},
                     {"target_base":"invalid"}):
            with self.assertRaises(DrilldownError):
                run(**args)
        stage.proof=None
        with self.assertRaisesRegex(DrilldownError,"STAGE_PERMISSION_NOT_ATTESTED"):
            run()
        self.assertEqual(stage.batches,[])

    def test_private_stage_permission_change_stops_after_first_batch(self):
        stage,run,_=self.stage_fixture()
        old=stage.create_members
        def change(*args):
            old(*args)
            stage.proof="b"*64
        stage.create_members=change
        with self.assertRaisesRegex(DrilldownError,"STAGE_PERMISSION_DRIFT"):
            run()
        self.assertEqual(stage.batches,[25])

    def test_private_stage_source_manual_change_stops_after_first_batch(self):
        stage,run,_=self.stage_fixture()
        old=stage.create_members
        def change(*args):
            old(*args)
            self.b.rows[RECOVERY_TABLE][0]["fields"]["\uc81c\uc678 \uc0ac\uc720"]="changed"
        stage.create_members=change
        with self.assertRaisesRegex(DrilldownError,"STAGE_APPROVED_GENERATION_DRIFT"):
            run()
        self.assertEqual(stage.batches,[25])

    def test_private_stage_ambiguous_create_never_retries(self):
        stage,run,_=self.stage_fixture()
        old=stage.create_members
        def uncertain(*args):
            old(*args)
            raise TimeoutError("unknown result")
        stage.create_members=uncertain
        with self.assertRaises(TimeoutError):
            run()
        self.assertEqual(stage.batches,[25])
        with self.assertRaisesRegex(DrilldownError,"STAGE_TARGET_NOT_EMPTY"):
            run()
        self.assertEqual(stage.batches,[25])

    def test_private_stage_detects_corrupt_prefix_and_stops(self):
        stage,run,_=self.stage_fixture()
        old=stage.create_members
        def corrupt(*args):
            old(*args)
            stage.rows[-1]["fields"][EXCLUDE]=True
        stage.create_members=corrupt
        with self.assertRaisesRegex(DrilldownError,"STAGE_PREFIX_CONTENT_OR_ID"):
            run()
        self.assertEqual(stage.batches,[25])

    def generation_fixture(self):
        summary,ready=plan(self.s)
        prior=[normalize(r) for r in self.b.records(RECOVERY_TABLE)]
        preview=refresh_plan(self.s,self.b)
        generation=prepare_refresh_generation(summary,ready,prior,set(ready),preview["review_digest"])
        self.assertEqual(generation["generation_digest"],preview["generation_digest"])
        records=[{"record_id":"recStage"+str(n),"fields":copy.deepcopy(row)}
                 for n,row in enumerate(generation["members"])]
        return generation,records

    def test_generation_full_readback_preserves_exact_manual_selection(self):
        generation,rows=self.generation_fixture()
        old=normalize(self.b.rows[RECOVERY_TABLE][0])
        by={r["Source Key"]:r for r in generation["members"]}
        self.assertEqual(by[old["Source Key"]][EXCLUDE],True)
        self.assertEqual(by[old["Source Key"]]["제외 사유"],"private review note")
        self.assertEqual(len(generation["members"]),105)
        self.assertEqual(generation["month_totals"]["2026-10"]["selected"]["count"],47)
        self.assertEqual(generation["month_totals"]["2026-11"]["original"]["count"],57)
        result=verify_refresh_generation_readback(generation,generation["generation_digest"],
                "tblSyntheticStage",rows,list(reversed(rows)))
        self.assertEqual(result["state"],"GENERATION_READBACK_VERIFIED_ONLY")
        self.assertFalse(result["publication_enabled"])
        self.assertFalse(result["apply_allowed"])
        self.assertNotIn("private review note",json.dumps(result))
        self.assertFalse(self.b.writes)

    def test_generation_partial_or_changed_manual_or_money_holds(self):
        generation,rows=self.generation_fixture()
        digest=generation["generation_digest"]
        with self.assertRaisesRegex(DrilldownError,"GENERATION_READBACK_COUNT"):
            verify_refresh_generation_readback(generation,digest,"tblStage",rows[:-1],rows)
        for field,value in ((EXCLUDE,False),("제외 사유","lost"),("Gross KRW",22000)):
            changed=copy.deepcopy(rows)
            row=next(r for r in changed if r["fields"][EXCLUDE])
            row["fields"][field]=value
            with self.assertRaises(DrilldownError):
                verify_refresh_generation_readback(generation,digest,"tblStage",changed,changed)
        self.assertFalse(self.b.writes)

    def test_generation_requires_distinct_table_and_stable_readback_ids(self):
        generation,rows=self.generation_fixture()
        digest=generation["generation_digest"]
        for table in (RECOVERY_TABLE,OFFICIAL_ID,"","invalid"):
            with self.assertRaisesRegex(DrilldownError,"GENERATION_ISOLATED_TABLE_REQUIRED"):
                verify_refresh_generation_readback(generation,digest,table,rows,rows)
        changed=copy.deepcopy(rows)
        changed[0]["record_id"]="recReplaced"
        with self.assertRaisesRegex(DrilldownError,"GENERATION_READBACK_RECORD_DRIFT"):
            verify_refresh_generation_readback(generation,digest,"tblStage",rows,changed)
        changed[0]["record_id"]=changed[1]["record_id"]
        with self.assertRaisesRegex(DrilldownError,"GENERATION_READBACK_ID_OR_KEY"):
            verify_refresh_generation_readback(generation,digest,"tblStage",changed,changed)

    def test_fresh_generation_rejects_stale_approved_manual_state(self):
        generation,rows=self.generation_fixture()
        self.b.rows[RECOVERY_TABLE][0]["fields"]["제외 사유"]="updated after review"
        fresh,_=self.generation_fixture()
        self.assertNotEqual(fresh["generation_digest"],generation["generation_digest"])
        with self.assertRaisesRegex(DrilldownError,"GENERATION_APPROVAL_DRIFT"):
            verify_refresh_generation_readback(fresh,generation["generation_digest"],"tblStage",rows,rows)

    def test_new_month_does_not_require_hardcoded_counts(self):
        self.s=fixture({"2026-10":48,"2026-11":42,"2026-12":2})
        # Synthetic new-month evidence is observed on Dec 1, not the
        # fixture's usual midmonth date (which is still in the future).
        for row in self.s["CSS Tax Invoice Extract"]:
            if row["received_at"].startswith("2026-12"):
                row["received_at"]="2026-12-01T10:00:00+09:00"
                row["extracted_at_utc"]="2026-12-01T02:00:00Z"
        for tab,field in (("BI Revenue Net VAT Monthly","Verified At KST"),
                          ("Revenue Source Authority","Verified KST"),
                          ("BI Revenue Lifecycle Monthly","Snapshot KST")):
            for row in self.s[tab]:
                if row["Month"]=="2026-12":
                    row[field]="2026-12-01 18:00:00 KST"
        self.b.rows[OFFICIAL_ID]=[{"record_id":"recOfficial"+str(n),"fields":r}
                                 for n,r in enumerate(evidence_rows(self.s))]
        out=refresh_plan(self.s,self.b)
        self.assertEqual(out["proposed_creates"],2)
        self.assertEqual(out["months"]["2026-12"]["original_count"],2)
        self.assertEqual(out["state"],"REFRESH_PREVIEW_READY")
        self.assertFalse(self.b.writes)

    def test_existing_member_loss_holds_month(self):
        self.s=fixture({"2026-10":48,"2026-11":41})
        self.b.rows[OFFICIAL_ID]=[{"record_id":"recOfficial"+str(n),"fields":r}
                                 for n,r in enumerate(evidence_rows(self.s))]
        out=refresh_plan(self.s,self.b)
        self.assertEqual(out["state"],"REFRESH_PREVIEW_HOLD")
        self.assertIsNone(out["generation_digest"])
        self.assertEqual(out["generation_members"],0)
        self.assertIn("2026-11",out["held_months"])
        self.assertFalse(out["months"]["2026-11"]["projection_ready"])
        self.assertEqual(out["proposed_deletes"],0)
        self.assertFalse(self.b.writes)

    def test_official_mismatch_and_manual_drift_fail_closed(self):
        self.b.rows[OFFICIAL_ID][0]["fields"]["Invoice Count"]+=1
        with self.assertRaisesRegex(DrilldownError,"OFFICIAL_CHART_TOTAL_MISMATCH"):
            refresh_plan(self.s,self.b)
        self.b.rows[OFFICIAL_ID][0]["fields"]["Invoice Count"]-=1
        original=self.b.records
        def drift(table):
            out=original(table)
            if table==RECOVERY_TABLE:
                self.b.rows[table][0]["fields"]["제외 사유"]+="!"
            return out
        self.b.records=drift
        with self.assertRaisesRegex(DrilldownError,"REFRESH_TARGET_OR_OFFICIAL_DRIFT"):
            refresh_plan(self.s,self.b)
        self.assertFalse(self.b.writes)


class PilotTests(unittest.TestCase):
    def setUp(self):
        self.s=fixture();self.b=Fake(self.s);self.digest=snapshot(self.s)["digest"]

    def test_staging_permission_role_inventory_is_observation_only(self):
        meta={"app":{"app_token":BASE,"is_advanced":True,"advance_version":"v2","name":"private base label"}}
        roles={"items":[
            {"role_name":"private user label","table_roles":[{"table_id":RECOVERY_TABLE}]},
            {"role_name":"another label","table_roles":[{"table_id":OFFICIAL_ID}]}],
            "has_more":False}
        request=Mock(side_effect=[meta,roles])
        backend=NativeBackend(None,ROOT,request,None)
        out=staging_permission_preflight(backend)
        self.assertEqual(out["base_metadata_state"],"OBSERVED_ONLY")
        self.assertTrue(out["base_advanced_permission_enabled"])
        self.assertEqual(out["base_advanced_permission_version"],"v2")
        self.assertEqual(out["role_inventory_state"],"OBSERVED_ONLY")
        self.assertEqual(out["custom_roles"],2)
        self.assertEqual(out["roles_with_frozen_table"],1)
        self.assertEqual(out["roles_with_official_table"],1)
        self.assertFalse(out["target_permissions_proven"])
        self.assertFalse(out["live_adapter_enabled"])
        self.assertFalse(out["apply_allowed"])
        self.assertNotIn("private user label",json.dumps(out))
        self.assertNotIn("private base label",json.dumps(out))
        self.assertEqual(request.call_count,2)
        self.assertEqual(request.call_args_list[0].args,("GET",ROOT,None))
        request.assert_called_with("GET","/open-apis/base/v2/apps/"+BASE+
                                   "/roles?page_size=10",None,action="revenue_pilot_list")

    def test_staging_permission_role_unavailable_or_invalid_fails_closed(self):
        from qq_mail_ingest import SafeError
        meta={"app":{"app_token":BASE,"is_advanced":True,"advance_version":"v2"}}
        request=Mock(side_effect=[meta,SafeError("revenue_pilot_list_HTTP_400")])
        backend=NativeBackend(None,ROOT,request,None)
        out=staging_permission_preflight(backend)
        self.assertEqual(out["role_inventory_state"],"UNAVAILABLE")
        self.assertEqual(out["role_error_code"],400)
        self.assertFalse(out["apply_allowed"])
        request.side_effect=[meta,{"items":[{"role_name":"unknown"}],"has_more":False}]
        out=staging_permission_preflight(backend)
        self.assertEqual(out["role_inventory_state"],"INCOMPLETE_OR_UNSUPPORTED")
        self.assertFalse(out["target_permissions_proven"])

    def test_staging_permission_metadata_prevents_unsupported_queries(self):
        for enabled,version,expected in [
            (False,"v2","ADVANCED_PERMISSION_DISABLED"),
            (True,"v1","ADVANCED_VERSION_REVIEW_REQUIRED"),
            (True,None,"ADVANCED_VERSION_REVIEW_REQUIRED"),
        ]:
            with self.subTest(enabled=enabled,version=version):
                request=Mock(return_value={"app":{"app_token":BASE,"is_advanced":enabled,
                                                  "advance_version":version}})
                out=staging_permission_preflight(NativeBackend(None,ROOT,request,None))
                self.assertEqual(out["role_inventory_state"],expected)
                self.assertFalse(out["target_permissions_proven"])
                self.assertFalse(out["apply_allowed"])
                request.assert_called_once_with("GET",ROOT,None,action="revenue_pilot_base_metadata")

    def test_staging_permission_metadata_wrong_target_and_bad_type_hold(self):
        from qq_mail_ingest import SafeError
        for meta in ({"app":{"app_token":"wrong","is_advanced":True,"advance_version":"v2"}},
                     {"app":{"app_token":BASE,"is_advanced":"true","advance_version":"v2"}},{}):
            request=Mock(return_value=meta)
            out=staging_permission_preflight(NativeBackend(None,ROOT,request,None))
            self.assertEqual(out["base_metadata_state"],"INCOMPLETE_OR_UNSUPPORTED")
            self.assertEqual(out["role_inventory_state"],"NOT_QUERIED")
            self.assertFalse(out["apply_allowed"])
            self.assertEqual(request.call_count,1)
        request=Mock(side_effect=SafeError("revenue_pilot_base_metadata_HTTP_403"))
        out=staging_permission_preflight(NativeBackend(None,ROOT,request,None))
        self.assertEqual(out["base_metadata_error_code"],403)
        self.assertEqual(out["role_inventory_state"],"NOT_QUERIED")
        self.assertFalse(out["target_permissions_proven"])
        self.assertEqual(request.call_count,1)

    def test_plan_matches_official_and_never_writes(self):
        result=reconcile(self.s,self.b)
        self.assertEqual(result["state"],"READY_NEW_REVIEW_PILOT")
        self.assertEqual(result["members"],90)
        self.assertEqual(result["expected_members_by_month"],{"2026-10":48,"2026-11":42})
        self.assertEqual(result["review_digest"],self.digest)
        self.assertEqual(self.b.writes,[])
        self.assertNotIn("209126000001",json.dumps(result))

    def test_creation_and_existing_check_preserve_manual(self):
        original=copy.deepcopy(self.b.rows[OFFICIAL_ID])
        out=reconcile(self.s,self.b,"apply",self.digest)
        self.assertEqual(out["state"],"CREATED_FROZEN_REVIEW_PILOT")
        self.assertEqual(len(self.b.rows["tblReview"]),90)
        self.assertEqual(len(self.b.charts),5)
        self.assertEqual(self.b.rows[OFFICIAL_ID],original)
        self.assertEqual(self.b.ts["tblOriginal"],"Unrelated source")
        self.b.rows["tblReview"][0]["fields"][EXCLUDE]=True
        self.b.rows["tblReview"][0]["fields"]["제외 사유"]="manual"
        before=copy.deepcopy(self.b.rows)
        writes=list(self.b.writes)
        out=reconcile(self.s,self.b,"apply",self.digest)
        self.assertEqual(out["state"],"EXISTING_SNAPSHOT_VERIFIED_NO_WRITES")
        self.assertEqual(out["selected"],89)
        self.assertEqual(out["selection_by_month"],{
            "2026-10":{"original":48,"excluded":1,"selected":47},
            "2026-11":{"original":42,"excluded":0,"selected":42}})
        self.assertEqual(self.b.rows,before)
        self.assertEqual(self.b.writes,writes)

    def test_missing_or_wrong_digest_never_creates(self):
        for d in ("","0"*64):
            with self.assertRaises(DrilldownError):
                reconcile(self.s,self.b,"apply",d)
        self.assertEqual(self.b.writes,[])

    def test_approved_empty_table_recovery_and_completed_replay(self):
        self.b.ts[RECOVERY_TABLE]=REVIEW
        self.b.rows[RECOVERY_TABLE]=[]
        with patch("native_revenue_review_pilot.RECOVERY_DIGEST",self.digest):
            first=reconcile(self.s,self.b,"resume-empty",self.digest)
            writes=list(self.b.writes)
            second=reconcile(self.s,self.b,"resume-empty",self.digest)
        self.assertEqual(first["state"],"RECOVERED_FROZEN_REVIEW_PILOT")
        self.assertEqual(first["members"],90)
        self.assertEqual(first["review_writes"],96)
        self.assertEqual(writes,["members"]*4+["page"]+["block"]*5)
        self.assertEqual(second["review_writes"],0)
        self.assertEqual(self.b.writes,writes)

    def test_recovery_refuses_wrong_table_digest_or_any_existing_row(self):
        self.b.ts["tblOther"]=REVIEW
        with self.assertRaisesRegex(DrilldownError,"RECOVERY_DIGEST_MISMATCH"):
            reconcile(self.s,self.b,"resume-empty",self.digest)
        with patch("native_revenue_review_pilot.RECOVERY_DIGEST",self.digest):
            with self.assertRaisesRegex(DrilldownError,"RECOVERY_TABLE_ID"):
                reconcile(self.s,self.b,"resume-empty",self.digest)
            del self.b.ts["tblOther"]
            self.b.ts[RECOVERY_TABLE]=REVIEW
            self.b.rows[RECOVERY_TABLE]=[{"record_id":"recBlank","fields":{}}]
            with self.assertRaisesRegex(DrilldownError,"NOT_PROVEN_EMPTY"):
                reconcile(self.s,self.b,"resume-empty",self.digest)
        self.assertFalse(self.b.writes)

    def test_native_binding_requires_terminal_zero_and_separate_authorization(self):
        request=Mock()
        backend=NativeBackend(None,ROOT,request,None,allow_write=True)
        backend.tables=lambda:{RECOVERY_TABLE:REVIEW}
        backend.pages=lambda:{}
        backend.fields=self.b.fields
        with self.assertRaisesRegex(DrilldownError,"BIND_NOT_AUTHORIZED"):
            backend.bind_empty_recovery_table(RECOVERY_TABLE)
        request.assert_not_called()
        backend.allow_empty_recovery=True
        for page in ({},{"has_more":False,"items":[]},{"has_more":True,"total":0},
                     {"has_more":False,"total":0,"items":[{}]},{"has_more":False,"total":False}):
            request.return_value=page
            with self.assertRaisesRegex(DrilldownError,"NOT_PROVEN_EMPTY"):
                backend.bind_empty_recovery_table(RECOVERY_TABLE)
            self.assertIsNone(backend.write_table)
        request.return_value={"has_more":False,"total":0}
        backend.bind_empty_recovery_table(RECOVERY_TABLE)
        self.assertEqual(backend.write_table,RECOVERY_TABLE)
        self.assertTrue(all(call.args[0]=="GET" for call in request.call_args_list))

    def test_official_mismatch_blocks(self):
        self.b.rows[OFFICIAL_ID][0]["fields"]["Invoice Count"]=47
        with self.assertRaisesRegex(DrilldownError,"OFFICIAL_CHART_TOTAL_MISMATCH"):
            reconcile(self.s,self.b,"apply",self.digest)
        self.assertFalse(self.b.writes)

    def test_partial_target_or_ambiguous_name_blocks(self):
        self.b.ts["tblReview"]=REVIEW
        with self.assertRaisesRegex(DrilldownError,"PARTIAL_TARGET"):
            reconcile(self.s,self.b,"apply",self.digest)
        self.b.ts["tblDuplicate"]=REVIEW
        with self.assertRaisesRegex(DrilldownError,"TARGET_NAME_AMBIGUOUS"):
            reconcile(self.s,self.b)
        self.assertFalse(self.b.writes)

    def test_member_incomplete_no_dashboard_created(self):
        def incomplete(t,rows):
            self.b.rows[t].extend({"record_id":"recMember"+str(i),
                "fields":r} for i,r in enumerate(rows[:-1],len(self.b.rows[t])))
        self.b.create_members=incomplete
        with self.assertRaisesRegex(DrilldownError,"REVIEW_MEMBER_SET_INCOMPLETE"):
            reconcile(self.s,self.b,"apply",self.digest)
        self.assertNotIn(TITLE,self.b.ds.values())

    def test_partial_table_plan_counts_verified_rows_without_writes(self):
        t=self.b.create_table()
        row=snapshot(self.s)["rows"][0]
        self.b.create_members(t,[{**row,EXCLUDE:True,"제외 사유":"private reason"}])
        self.b.rows[t].append({"record_id":"recBlank","fields":{}})
        before=copy.deepcopy(self.b.rows)
        writes=list(self.b.writes)
        out=reconcile(self.s,self.b)
        self.assertEqual(out["state"],"PARTIAL_TARGET_REQUIRES_REVIEW")
        self.assertEqual((out["observed_members"],out["missing_members"]),(1,89))
        self.assertEqual(out["observed_by_month"],{"2026-10":1,"2026-11":0})
        self.assertEqual(out["blank_nonmember_rows"],1)
        self.assertNotIn("private reason",json.dumps(out))
        self.assertEqual(self.b.rows,before)
        self.assertEqual(self.b.writes,writes)
        self.b.rows[t][0]["fields"]["Net KRW"]+=1
        with self.assertRaises(DrilldownError):
            reconcile(self.s,self.b)

    def test_partial_page_plan_reports_unknown_members(self):
        self.b.ds["blkReview"]=TITLE
        out=reconcile(self.s,self.b)
        self.assertIsNone(out["observed_members"])
        self.assertEqual(out["target_dashboard"],"blkReview")
        self.assertEqual(self.b.writes,[])

    def test_only_explicit_empty_records_page_can_omit_items(self):
        path=ROOT+"/tables/tblReview/records"
        def listing(responses, resource=path):
            pages=iter(responses)
            backend=NativeBackend(None,ROOT,lambda *a,**kw:next(pages),None)
            return backend.listing(resource)
        empty={"has_more":False,"total":0}
        self.assertEqual(listing([empty]),[])
        for bad in ({},{"has_more":False},{**empty,"items":None},{**empty,"total":False},
                    {**empty,"total":2},{**empty,"page_token":"more"},{**empty,"has_more":True}):
            with self.subTest(bad=bad), self.assertRaisesRegex(DrilldownError,"INCOMPLETE_LIST"):
                listing([bad])
        with self.assertRaisesRegex(DrilldownError,"INCOMPLETE_LIST"):
            listing([empty],ROOT+"/tables")
        with self.assertRaisesRegex(DrilldownError,"INCOMPLETE_LIST"):
            listing([{"has_more":True,"items":[{}],"page_token":"next"},empty])

    def test_charts_are_month_grouped_and_selection_scoped(self):
        c=specs(snapshot(self.s)["stamps"])
        for chart in c[1:]:
            cfg=chart["data_config"]
            self.assertEqual(cfg["table_name"],REVIEW)
            self.assertEqual(cfg["group_by"][0]["field_name"],"Month")
            self.assertIn({"field_name":"Membership State","operator":"is","value":INCLUSION},
                          cfg["filter"]["conditions"])
            self.assertEqual(any(x["field_name"]==EXCLUDE for x in cfg["filter"]["conditions"]),
                             chart["name"].endswith("분석 합계"))

    def test_chart_diagnostic_reports_structure_and_hides_unexpected_labels(self):
        expected=canonical_json({"group_by":[{"field_name":"Month"}]})
        out=chart_diagnostic({"group_by":[{"field_name":"Month","title":"private note"}],
                              "text":"x"*90},expected)
        self.assertEqual(out["group_by"][0],{"field_name":"Month","title":{"string_length":12}})
        self.assertEqual(out["text"],{"string_length":90})
        self.assertNotIn("private",json.dumps(out))

    def test_native_filter_singleton_and_rich_text_preserve_chart_meaning(self):
        charts=specs(snapshot(self.s)["stamps"])
        chart=charts[-1]
        actual=copy.deepcopy(chart["data_config"])
        actual["filter"]["conditions"][0]["value"]=[INCLUSION]
        self.assertEqual(chart_readback_config(actual,chart),chart["data_config"])
        for wrong in ([INCLUSION,"other"],[],False):
            actual["filter"]["conditions"][0]["value"]=wrong
            self.assertNotEqual(chart_readback_config(actual,chart),chart["data_config"])
        actual["filter"]["conditions"][0]["value"]=[INCLUSION]
        actual["filter"]["conditions"][1]["value"]=True
        self.assertNotEqual(chart_readback_config(actual,chart),chart["data_config"])
        note=charts[0]
        original=note["data_config"]["text"]
        for rendered in (original.replace("**","").replace("\n","\n\n"),original.replace("\n","")):
            self.assertEqual(chart_readback_config({"text":rendered},note),note["data_config"])
        altered=original.replace("42건","40건")
        self.assertNotEqual(chart_readback_config({"text":altered},note),note["data_config"])

    def test_november_source_mismatch_blocks_both_months(self):
        self.s["CSS Tax Invoice Extract"].pop()
        with self.assertRaisesRegex(DrilldownError,"SOURCE_MONTH_NOT_READY:2026-11"):
            reconcile(self.s,self.b,"apply",self.digest)
        self.assertFalse(self.b.writes)

    def test_november_authority_missing_blocks(self):
        self.s["Revenue Source Authority"]=[
            r for r in self.s["Revenue Source Authority"] if r["Month"]!="2026-11"]
        with self.assertRaisesRegex(DrilldownError,"SOURCE_MONTH_NOT_READY:2026-11"):
            reconcile(self.s,self.b)
        self.assertFalse(self.b.writes)

    def test_november_official_mismatch_blocks_both_months(self):
        self.b.rows[OFFICIAL_ID][1]["fields"]["Invoice Count"]=37
        with self.assertRaisesRegex(DrilldownError,"OFFICIAL_CHART_TOTAL_MISMATCH:2026-11"):
            reconcile(self.s,self.b,"apply",self.digest)
        self.assertFalse(self.b.writes)

    def test_reviewed_count_change_requires_new_approval(self):
        count=43
        nov=sources(month="2026-11",
                    rows=[inv("209126"+str(49+i).zfill(6),month="2026-11") for i in range(count)],
                    count=count,gross=11000*count,net=10000*count)
        for tab,rows in nov.items():
            if tab=="CSS Tax Invoice Extract":
                self.s[tab]=self.s[tab][:48]+rows
            elif tab!="Revenue Invoice Base":
                self.s[tab]=[r for r in self.s[tab] if r["Month"]!="2026-11"]+rows
        with self.assertRaisesRegex(DrilldownError,"EXPECTED_MEMBER_COUNT_CHANGED:2026-11"):
            reconcile(self.s,self.b)
        self.assertFalse(self.b.writes)

    def test_previous_40_member_november_snapshot_cannot_be_adopted(self):
        count=40
        nov=sources(month="2026-11",
                    rows=[inv("209126"+str(49+i).zfill(6),month="2026-11") for i in range(count)],
                    count=count,gross=11000*count,net=10000*count)
        for tab,rows in nov.items():
            if tab=="CSS Tax Invoice Extract":
                self.s[tab]=self.s[tab][:48]+rows
            elif tab!="Revenue Invoice Base":
                self.s[tab]=[r for r in self.s[tab] if r["Month"]!="2026-11"]+rows
        with self.assertRaisesRegex(DrilldownError,"EXPECTED_MEMBER_COUNT_CHANGED:2026-11"):
            reconcile(self.s,self.b)
        self.assertFalse(self.b.writes)

    def test_legacy_october_dashboard_is_not_reused(self):
        self.b.ds["blkLegacy"]=LEGACY_TITLE
        with self.assertRaisesRegex(DrilldownError,"LEGACY_OCTOBER_PILOT_REQUIRES_REVIEW"):
            reconcile(self.s,self.b,"apply",self.digest)
        self.assertFalse(self.b.writes)

    def test_november_exclusion_and_restore_independent(self):
        reconcile(self.s,self.b,"apply",self.digest)
        row=next(r for r in self.b.rows["tblReview"] if r["fields"]["Month"]=="2026-11")
        row["fields"][EXCLUDE]=True
        out=reconcile(self.s,self.b)
        self.assertEqual(out["selection_by_month"]["2026-10"]["selected"],48)
        self.assertEqual(out["selection_by_month"]["2026-11"]["selected"],41)
        row["fields"][EXCLUDE]=False
        self.assertEqual(reconcile(self.s,self.b)["selected"],90)

if __name__=="__main__":
    unittest.main()
