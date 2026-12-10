import copy
import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
import project_owner_review_view as m

def rec(i,lane="PAYMENT_FOLLOWUP",owner="OWNER_UNVERIFIED"):
    return {"record_id":"rec"+str(i),"fields":{"Source Key":"KEY"+str(i),
                  "Workflow Lane":lane,"Payment Owner Scope":owner}}

class Fake:
    def __init__(self):
        self.fields=[{"field_name":n,"field_id":"fld"+str(i),"type":1}
                     for i,(n,_) in enumerate(m.FILTER)]
        self.expected=m.expected_filters(self.fields)
        self.rows=[rec(1),rec(2,owner="MY_VERIFIED"),rec(3,owner="OTHER_SALES"),
                   rec(4,lane="PRODUCTION_ACTIVE")]
        self.views={"Existing":{"view_id":"vewOld","view_name":"Existing","view_type":"grid","property":{}}}
        self.writes=[]
    def pages(self,path,token,extra=None):
        if path==m.API+"/tables":return [{"name":"Project Progress Board","table_id":m.PROJECT_BOARD}]
        if path.endswith("/fields"):return self.fields
        if path.endswith("/views"):return copy.deepcopy(list(self.views.values()))
        if path.endswith("/records"):return self.rows[:1] if extra else self.rows
        raise AssertionError(path)
    def detail(self,path,token):
        return {"view":copy.deepcopy(next(r for r in self.views.values() if r["view_id"]==path.rsplit("/",1)[1]))}
    def write(self,method,path,token,body):
        self.writes.append((method,path,body))
        if method=="POST":
            self.views[m.PENDING]={"view_id":"vewNew","view_name":m.PENDING,"view_type":"grid","property":{}}
            return {"view":{"view_id":"vewNew"}}
        row=self.views.pop(m.PENDING)
        row.update(body)
        self.views[m.TITLE]=row
        return {}
    def run(self,mode):
        out=io.StringIO()
        with patch.object(m,"pages",side_effect=self.pages),patch.object(m,"get_json",side_effect=self.detail),patch.object(m,"write",side_effect=self.write),redirect_stdout(out):
            m.reconcile("synthetic",mode)
        return out.getvalue()

class ReviewViewTests(unittest.TestCase):
    def test_plan_then_create_once_and_verify_exact_membership(self):
        f=Fake()
        self.assertIn("OWNER_VIEW_PLAN count=1",f.run("plan"))
        self.assertEqual(f.writes,[])
        self.assertIn("OWNER_VIEW_APPLY_PASS count=1 created=1",f.run("apply"))
        self.assertEqual([r[0] for r in f.writes],["POST","PATCH"])
        self.assertEqual(f.views["Existing"]["view_id"],"vewOld")
        self.assertIn("OWNER_VIEW_READY count=1 created=0",f.run("apply"))
        self.assertEqual(len(f.writes),2)

    def test_equivalent_existing_view_not_duplicated(self):
        f=Fake()
        f.views["Existing"]["property"]={"filter_info":f.expected}
        self.assertIn("EQUIVALENT_EXISTING count=1",f.run("apply"))
        self.assertEqual(f.writes,[])

    def test_final_drift_or_unknown_type_never_written(self):
        f=Fake()
        f.views[m.TITLE]={"view_id":"vewNew","view_name":m.TITLE,"view_type":"grid","property":{}}
        with self.assertRaisesRegex(RuntimeError,"FINAL_DRIFT"):
            f.run("apply")
        self.assertEqual(f.writes,[])

    def test_transport_rejects_record_deletion_or_unrelated_path(self):
        with patch.object(m,"request") as req:
            for method,path,body in [
                ("DELETE",m.TABLE_PATH+"/records/rec1",{}),
                ("PATCH",m.TABLE_PATH+"/records/rec1",{"view_name":m.TITLE,"property":{}}),
                ("POST",m.TABLE_PATH+"/views",{"view_name":"Other","view_type":"grid"})]:
                with self.assertRaisesRegex(RuntimeError,"WRITE_FORBIDDEN"):
                    m.write(method,path,"token",body)
            req.assert_not_called()

if __name__=="__main__":unittest.main()
