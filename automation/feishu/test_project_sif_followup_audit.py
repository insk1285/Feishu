"""Synthetic-only proof of approval precedence and exact live membership."""
import copy
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
import project_sif_followup_audit as a

def rec(i,sif,route,status,choice=None,active=True):
    return {"record_id":"rec"+str(i),"fields":{
        "Source Key":"PROJECT:synthetic"+str(i),
        "Workflow Lane":"PRODUCTION_ACTIVE" if active else "PAID_ARCHIVED",
        "PM Source Coverage":"CURRENT_INPUT","SIF State":sif,
        a.ROUTE:route,a.STATUS:status,a.DECISION:choice}}

class Fake:
    def __init__(self):
        self.rows=[
            rec(1,"APPROVED","SIF_APPROVED_FOLLOWUP","SIF_APPROVED_PRODUCTION_FOLLOWUP","Prepayment"),
            rec(2,"NOT_VERIFIED","SIF_REVIEW","PROJECT_TYPE_UNDECIDED"),
            rec(3,"WAIVED_PREPAYMENT","PREPAYMENT_PATH","PREPAYMENT_PAYMENT_UNVERIFIED","Prepayment"),
            rec(4,"SUBMITTED","SIF_CONFIRMED","SIF_SUBMISSION_EVIDENCE"),
            rec(5,"APPROVED","OUT_OF_SCOPE","NON_ACTIVE",active=False)]
        self.names={n:"fld"+str(i) for i,n in enumerate(a.SIF_FIELDS)}
        self.fields=[{"field_name":n,"field_id":fid,"type":3 if n==a.DECISION else 1,
                     "property":{"options":[{"name":x} for x in a.CHOICES]} if n==a.DECISION else {}}
                    for n,fid in self.names.items()]
        self.views={}
        for i,spec in enumerate(a.VIEWS):
            self.views["vew"+str(i)]={"view_id":"vew"+str(i),"view_name":spec[0],"view_type":"grid",
                "property":{"filter_info":{"conjunction":"and","conditions":[
                {"field_id":self.names[n],"operator":"is","value":json.dumps([v])}
                for n,v in zip(spec[1::2],spec[2::2])]}}}
        self.members={"vew0":[self.rows[1]],"vew1":[self.rows[2]],"vew2":[self.rows[0]]}
        self.reads=0
        self.change=False
    def pages(self,path,token,extra=None):
        if path.endswith("/tables"):
            return [{"name":"Project Progress Board","table_id":a.PROJECT_BOARD}]
        if path.endswith("/fields"):return copy.deepcopy(self.fields)
        if path.endswith("/views"):return list(copy.deepcopy(self.views).values())
        if path.endswith("/records"):
            if extra:return copy.deepcopy(self.members[extra["view_id"]])
            self.reads+=1
            rows=copy.deepcopy(self.rows)
            if self.change and self.reads>1:
                rows[1]["fields"][a.DECISION]="확인 보류"
            return rows
        raise AssertionError("unexpected read")
    def run(self):
        with patch.object(a,"pages",side_effect=self.pages),patch.object(a,"get_json",side_effect=lambda path,token:{"view":copy.deepcopy(self.views[path.rsplit("/",1)[-1]])}),redirect_stdout(io.StringIO()) as out:
            a.audit("synthetic",a.API)
        return out.getvalue()

class Tests(unittest.TestCase):
    def test_all_three_live_views_and_submission_partition(self):
        f=Fake()
        output=f.run()
        self.assertIn("current_active=4 views=3 exact_filters=3 exact_membership=3",output)
        self.assertIn("APPROVED_PREPAYMENT_FOLLOWUP=1",output)
        self.assertIn("ROUTE_SIF_CONFIRMED=1",output)
        self.assertNotIn("synthetic",output)

    def test_approved_prepaid_cannot_hide_even_when_views_match_stored_route(self):
        f=Fake()
        f.rows[0]["fields"].update({a.ROUTE:"PREPAYMENT_PATH",a.STATUS:"PREPAYMENT_PAID_VERIFIED"})
        with self.assertRaisesRegex(RuntimeError,"APPROVAL_PRECEDENCE_MISMATCH"):
            f.run()

    def test_submission_not_approval(self):
        f=Fake()
        f.rows[0]["fields"]["SIF State"]="SUBMITTED"
        with self.assertRaisesRegex(RuntimeError,"APPROVAL_PRECEDENCE_MISMATCH"):
            f.run()

    def test_missing_approved_member_filter_drift_and_concurrent_change_hold(self):
        for fault in ("membership","filter","change"):
            f=Fake()
            if fault=="membership":f.members["vew2"]=[]
            elif fault=="filter":f.views["vew2"]["property"]["filter_info"]["conditions"][-1]["value"]='["PREPAYMENT_PATH"]'
            else:f.change=True
            with self.subTest(fault=fault),self.assertRaises(RuntimeError):
                f.run()

if __name__=="__main__":unittest.main()
