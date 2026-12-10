"""Synthetic exact-child linkage and conservative forecast aggregation."""
import copy
import datetime as dt
import json
import unittest
import active_project_tat_audit as a
import online_project_tat_forecast as t
import test_project_health_check as f

NOW=dt.datetime(2026,11,24,12,tzinfo=f.h.KST)
def row(x=f.X,contract=f.H,state="Sequencing",days=3,stamp="2026-11-24 10:00:00"):
    data={"Snapshot KST":stamp,"Sub-Project Number":x,"Contract Number":contract,
          "Project Status":state,"Source Remaining TAT Days":days}
    plan=t.plan({"Project Status":state,"Remaining Lead Time-Calendar Days":days},dt.date.fromisoformat(stamp[:10]))
    data.update({"TAT Basis":plan[2],"Forecast Completion Date":plan[1].isoformat() if plan[1] else "",
                 "Forecast Category":plan[3]})
    return [data.get(k,"") for k in t.HEAD]

def run(tables=None,rows=None,now=NOW):
    return a.assess(f.fixture() if tables is None else tables,[t.HEAD,*([row()] if rows is None else rows)],now)

class ActiveEvidence(unittest.TestCase):
    def test_exact_current_chain_and_date(self):
        tables=f.fixture()
        before=copy.deepcopy(tables)
        result=run(tables)
        self.assertEqual(result["counts"]["forecast_readiness"],{"SOURCE_TAT_PARENT":1})
        self.assertEqual(result["counts"]["forecast_horizon"],{"DAYS_0_7":1})
        self.assertEqual(result["counts"]["sam_chain"],{"EXACT_OBSERVED_SAMPLES":1})
        self.assertEqual(tables,before)
        self.assertNotIn(f.P,json.dumps(result))
        self.assertNotIn(f.X,json.dumps(result))
        self.assertNotIn(f.H,json.dumps(result))

    def test_multi_child_max_and_missing_child_holds_parent(self):
        tables=f.fixture()
        tables[f.h.REGISTRY].append(f.registry(f.X2))
        tables[f.h.LINKS].extend([f.link("H_X","EXACT_FEISHU_ONLINE",contract=f.H,x=f.X2),
                                  f.link("AMEA_X","EXACT_LIFECYCLE",f.P,f.H,f.X2)])
        self.assertEqual(run(tables)["counts"]["forecast_readiness"],{"CHILD_EVIDENCE_REVIEW":1})
        both=run(tables,[row(),row(f.X2,days=15)])
        self.assertEqual(both["counts"]["forecast_horizon"],{"DAYS_15_PLUS":1})
        blocked=run(tables,[row(),row(f.X2,state="Sample QC Failed")])
        self.assertEqual(blocked["counts"]["forecast_readiness"],{"CHILD_EVIDENCE_REVIEW":1})
        self.assertEqual(blocked["counts"]["forecast_horizon"],{})

    def test_h_mismatch_duplicate_stale_and_shared_chain_fail_closed(self):
        for rows in ([row(contract="H209SC26000002")],[row(),row()]):
            self.assertEqual(run(rows=rows)["counts"]["forecast_readiness"],{"CHILD_EVIDENCE_REVIEW":1})
        self.assertEqual(run(now=NOW+dt.timedelta(days=3))["counts"]["forecast_readiness"],{"TAT_SNAPSHOT_REVIEW":1})
        tables=f.fixture()
        tables[f.h.LINKS].append(f.link("AMEA_H","EXACT_CSS",f.Q,f.H))
        self.assertEqual(run(tables)["counts"]["forecast_readiness"],{"CHAIN_REVIEW":1})

    def test_completed_status_is_not_an_actual_date(self):
        result=run(rows=[row(state="Project Completed")])
        self.assertEqual(result["counts"]["forecast_readiness"],{"ALL_CHILD_COMPLETED_STATUS_REVIEW":1})
        self.assertEqual(result["counts"]["forecast_horizon"],{})

if __name__=="__main__":unittest.main()
