import datetime as dt
import unittest
from pathlib import Path
from weekly_quote_counts import (quote_counts,prepare_weekly_publish,verify_weekly_readback,plan_gh_repair,
    preserve_held_active_projection,ACTIVE_NATIVE_HOLD)

def date(x):
    try:return dt.date.fromisoformat(x[:10])
    except ValueError:return None

W=dt.date(2026,11,27)
DH=["Approval KST","SFDC Record ID","Week Status"]
LH=["salesforce_record_id","quotation_created_date"]
AH=LH+["approval_evidence"]
D=[DH,["2026-11-28","id1","2026-11-27 ~ 2026-12-03"],
   ["2026-11-29","id2","2026-11-27 ~ 2026-12-03"]]
class TestCounts(unittest.TestCase):
    def test_independent_counts(self):
        self.assertEqual(quote_counts(D,[LH,["id1","2026-11-27"]],[AH,["id2","2026-11-20","APPROVED_TEXT"]],date),{W:(2,1)})
    def test_duplicate_and_missing_creation(self):
        self.assertEqual(quote_counts(D+[D[1]],[LH,["id1","2026-11-27"]],[AH],date),{W:(2,"")})
    def test_conflicting_creation_unknown(self):
        self.assertEqual(quote_counts(D,[LH,["id1","2026-11-27"],["id2","2026-11-20"]],[AH,["id1","2026-11-26","APPROVED_TEXT"]],date),{W:(2,"")})
    def test_wrong_period(self):
        with self.assertRaisesRegex(RuntimeError,"PERIOD_CONFLICT"):
            quote_counts([DH,["2026-11-28","id1","2026-11-20 ~ 2026-11-26"]],[LH],[AH],date)
    def test_cross_week_duplicate(self):
        with self.assertRaisesRegex(RuntimeError,"ID_WEEK_CONFLICT"):
            quote_counts(D+[["2026-11-20","id1","2026-11-20 ~ 2026-11-26"]],[LH],[AH],date)
    def test_missing_id_and_empty(self):
        for rows in ([DH],[DH,["2026-11-28","","2026-11-27 ~ 2026-12-03"]]):
            with self.assertRaises(RuntimeError):quote_counts(rows,[LH],[AH],date)
    def test_scoped_publish_no_shrink(self):
        head=["week","count"]
        old=[head,["2026-11-20",7]]
        new=[head,["2026-11-27",6],["2026-11-20",7]]
        self.assertEqual(prepare_weekly_publish(old,new,head,(3,2)),new)
        for bad in ([head,["2026-11-27",6]],[head,["2026-11-20",7],["2026-11-20",7]]):
            with self.assertRaises(RuntimeError):prepare_weekly_publish(old,bad,head,(3,2))
        with self.assertRaisesRegex(RuntimeError,"CAPACITY"):
            prepare_weekly_publish(old,new,head,(2,2))
    def test_reconciled_week_counts_cannot_silently_decrease_or_disappear(self):
        head=["week_start","quotation_approvals","approvals_created_in_week"]
        old=[head,["2026-11-20",2,1],["2026-11-13","",""]]
        for counts in ((1,1),(2,0),(2,""),("","")):
            proposed=[head,["2026-11-27",1,0],
                      ["2026-11-20",*counts],["2026-11-13","",""]]
            with self.assertRaisesRegex(RuntimeError,"APPROVAL_REGRESSION_HOLD"):
                prepare_weekly_publish(old,proposed,head,(4,3))
        good=[head,["2026-11-27",1,0],["2026-11-20",3,2],["2026-11-13",1,0]]
        self.assertEqual(prepare_weekly_publish(old,good,head,(4,3)),good)
        self.assertEqual(old[1],["2026-11-20",2,1])

    def test_known_zero_and_invalid_count_not_silently_erased(self):
        head=["week_start","quotation_approvals","approvals_created_in_week"]
        old=[head,["2026-11-20",2,0]]
        with self.assertRaisesRegex(RuntimeError,"APPROVAL_REGRESSION_HOLD"):
            prepare_weekly_publish(old,[head,["2026-11-20",2,""]],head,(2,3))
        for invalid in (True,-1,1.5,"unknown"):
            with self.assertRaisesRegex(RuntimeError,"COUNT_FORMAT_HOLD"):
                prepare_weekly_publish(old,[head,["2026-11-20",invalid,0]],head,(2,3))
        self.assertEqual(prepare_weekly_publish(old,[head,["2026-11-20",2,0]],head,(2,3)),old)

    def test_existing_active_projection_protected(self):
        head=["week_start","approved_active_count","approved_active_krw",
              "approved_active_k_usd","approved_active_status"]
        old=[head,["2026-11-20",1,100,0.1,"UNKNOWN"]]
        for row in (["2026-11-20","","","","MISSING_SOURCE"],
                    ["2026-11-20",1,100,"","VERIFIED"],
                    ["2026-11-20",1,100,0.1,"MISSING_SOURCE"]):
            with self.assertRaisesRegex(RuntimeError,"ACTIVE_PROJECTION_HOLD"):
                prepare_weekly_publish(old,[head,row],head,(3,5))
        good=[head,["2026-11-27","","","","VERIFIED"],
              ["2026-11-20",1,100,0.1,"VERIFIED"]]
        self.assertEqual(prepare_weekly_publish(old,good,head,(3,5)),good)
    def test_gh_preview_preserves_other_columns(self):
        head=["week_start","week_end","weekly_basis","opportunity_created",
              "opportunity_closed_target","opportunity_closed_won_target",
              "quotation_approvals","approvals_created_in_week"]+["other"]*9
        f=[head,["2026-11-27","2026-12-03","basis",3,4,5,"=old","=old"]+["keep"]*9,
           ["2026-11-20","2026-11-26","basis",1,2,3,0,0]]
        v=[head,list(f[1]),list(f[2])]
        v[1][6:8]=[2,2]
        changes,summary=plan_gh_repair(f,v,{W:(2,1)})
        self.assertEqual(changes,[(2,6,2),(2,7,1),(3,6,""),(3,7,"")])
        self.assertEqual(summary["protected_nonblank_active_cells"],3)
        self.assertEqual(summary["unknown_g_weeks"],1)
        self.assertEqual(f[1][8:],["keep"]*9)
        with self.assertRaisesRegex(RuntimeError,"NEW_WEEK"):
            plan_gh_repair(f,v,{dt.date(2026,12,4):(1,1)})
        v[1][0]="2026-11-20"
        with self.assertRaisesRegex(RuntimeError,"ROW_BINDING"):
            plan_gh_repair(f,v,{W:(2,1)})
    def test_readback(self):
        proposed=[["week","count"],["2026-11-27",""]]
        verify_weekly_readback([proposed[0],["2026-11-27"]],proposed,2)
        with self.assertRaisesRegex(RuntimeError,"READBACK"):
            verify_weekly_readback([proposed[0],["2026-11-27",0]],proposed,2)
    def test_css_writer_no_weekly_write(self):
        root=Path(__file__).resolve().parents[1]
        code=(root/"css_mail"/"unified_followup_sync.py").read_text(encoding="utf-8")
        self.assertNotIn('put(s,DST,"SFDC Weekly Overview"',code)
        self.assertNotIn('SFDC Weekly Overview!G',code)
        self.assertIn('enumerate(existing[1:],2)',code)
    def test_native_source_hold_does_not_clear_existing_active_values(self):
        head=["week_start","approved_active_count","approved_active_krw",
              "approved_active_k_usd","approved_active_status"]
        old=[head,["2026-11-20",3,250000,0,"VERIFIED"]]
        proposed=[head,["2026-11-20","","","","ACTIVE_QUOTE_NATIVE_SOURCE_HOLD"]]
        with self.assertRaisesRegex(RuntimeError,"ACTIVE_PROJECTION_HOLD"):
            prepare_weekly_publish(old,proposed,head,(3,5))
        # Already empty rows may remain UNKNOWN; no fabricated amounts.
        self.assertEqual(prepare_weekly_publish(proposed,proposed,head,(3,5)),proposed)
        self.assertEqual(old[1],[ "2026-11-20",3,250000,0,"VERIFIED"])
    def test_hold_retains_exact_prior_values_across_new_week_and_reorder(self):
        head=["week_start","week_end"]+["field"+str(i) for i in range(2,14)]+[
            "approved_active_count","approved_active_krw","approved_active_k_usd","approved_active_status","fx"]
        def row(start,end,active,state):
            return [start,end]+[""]*12+active+[state,1500]
        old=[head,row("2026-11-20","2026-11-26",[3,250000,0],"UNKNOWN"),
                  row("2026-11-13","2026-11-19",[4,400000,0.2],"UNKNOWN")]
        new=[head,row("2026-11-27","2026-12-03",["","",""],ACTIVE_NATIVE_HOLD),
                  row("2026-11-13","2026-11-19",["","",""],ACTIVE_NATIVE_HOLD),
                  row("2026-11-20","2026-11-26",["","",""],ACTIVE_NATIVE_HOLD)]
        out=preserve_held_active_projection(old,new,head,old)
        self.assertEqual(out[1][14:17],["","",""])
        self.assertEqual(out[2][14:17],[4,400000,0.2])
        self.assertEqual(out[3][14:17],[3,250000,0])
        self.assertTrue(all(r[17]==ACTIVE_NATIVE_HOLD for r in out[1:]))
        self.assertIn("NOT CURRENTLY VERIFIED",out[3][13])
        self.assertEqual(prepare_weekly_publish(old,out,head,(4,19),allow_held_active=True),out)
        out[3][15]=1
        with self.assertRaisesRegex(RuntimeError,"ACTIVE_PROJECTION_HOLD"):
            prepare_weekly_publish(old,out,head,(4,19),allow_held_active=True)

    def test_hold_preservation_refuses_formula_drift_or_missing_week(self):
        head=["week_start","week_end"]+["field"+str(i) for i in range(2,14)]+[
            "approved_active_count","approved_active_krw","approved_active_k_usd","approved_active_status","fx"]
        old=[head,["2026-11-20","2026-11-26"]+[""]*12+[3,100,0,"UNKNOWN",1500]]
        new=[head,["2026-11-20","2026-11-26"]+[""]*12+["","","",ACTIVE_NATIVE_HOLD,1500]]
        formulas=[list(r) for r in old]
        formulas[1][15]="=50*2"
        with self.assertRaisesRegex(RuntimeError,"FORMULA_OR_DRIFT"):
            preserve_held_active_projection(old,new,head,formulas)
        with self.assertRaisesRegex(RuntimeError,"PRESERVE_SHRINK"):
            preserve_held_active_projection(old,[head],head,old)
        old[1][15]="unverified text"
        with self.assertRaisesRegex(RuntimeError,"PRESERVE_VALUE"):
            preserve_held_active_projection(old,new,head,old)

    def test_sales_display_does_not_promote_held_prior_amounts(self):
        from sales_overview import verified_active_display
        row={"approved_active_count":3,"approved_active_krw":0,
             "approved_active_k_usd":0,"approved_active_status":ACTIVE_NATIVE_HOLD}
        self.assertEqual(verified_active_display(row),["","",""])
        row["approved_active_status"]="VERIFIED"
        self.assertEqual(verified_active_display(row),[3,0,0])
        row["approved_active_status"]="UNKNOWN"
        self.assertEqual(verified_active_display(row),["","",""])

    def test_weekly_writer_does_not_promote_legacy_quote_snapshot(self):
        import ast
        source=(Path(__file__).resolve().parent/"weekly_overview.py").read_text(encoding="utf-8")
        tree=ast.parse(source)
        calls=[n for n in ast.walk(tree) if isinstance(n,ast.Call)]
        self.assertFalse(any(isinstance(n.func,ast.Name) and n.func.id=="weekly_verified" for n in calls))
        self.assertFalse(any(isinstance(n.func,ast.Name) and n.func.id=="range_data"
            and any(isinstance(a,ast.Constant) and a.value=="Quotation" for a in n.args)
            for n in calls))
        self.assertIn("ACTIVE_QUOTE_NATIVE_SOURCE_HOLD",source)
if __name__=="__main__":unittest.main()
