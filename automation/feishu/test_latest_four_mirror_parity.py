"""Synthetic, credential-free tests of Feishu mirror and latest source identity."""
import json,pathlib,sys,unittest
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).parent))
from latest_four_mirror_parity import MIRRORS,validate_structure,evaluate,fetch_mirror_snapshot

def headers():
 return {
 "Payment Outstanding":["Customer Name","ERP Invoice Number","Contact Person","Invoice Type","PO Number","Project Number","CMS Invoice Number","Quotation Number","e-tax Number","Sales","Invoice Date","Due Date","Invoice Amount","Balance","Payment Method","Remark","Expected Date"],
 "Payment Receipt":["Deposit Date","Customer Name","Amount (KRW)","CMS No.","Column 5","Date","CMS No. [2]","Amount","Column 9","Date [2]","Customer Name [2]","Amount [2]","CMS No. [3]"],
 "eTax Invoice":["Comments","Org Name","Source","Type","ERP Invoice Number","CMS Invoice Num","Currency","Exchange Rate","PO Number","Project Number","Quotation Number","Customer Number","Customer Name","Customer VAT","Contact Person","Amount","GL Date","Accounting","Balancing Segment","Profit Segment","Cost Center Segment","Nature Account Segment","Order Number","CRM Order Number","Comments [2]","Sales","Payment Method","Contact Email for e-Tax","Remark","Expected payment date","Paid?\nYes ?","Status","e-Tax issued?","Remark [2]","Payment Link Sent?"],
 "Prepayments":["N/O","Customer Name","ERP Invoice Number","Contact Person","Project Number","Quotation Number","Invoice Date","Invoice Amount","Payment Status","Prepayment Fully Utilised?","Remaining Prepayment (KRW)","CMS Invoice Number","ERP Number","CN Month","Credit Note Issued?","Amount Recognised","Cross-quote/ entity usage?","Payment Method/ Remarks","Sales"],
 }

def selected():
 return {name:{"date":"2026-10-26","sheet_id":"id"+str(i)} for i,name in enumerate(MIRRORS)}

def manifest():
 return [["Source","Source Date","Synced At KST","Source ID","Rows","Schema","Meaning"]]+[
  [name,"2026-10-26","2026-10-30T08:54+09:00","id"+str(i),"123","HEADER_MATCHED","Never paid proof"]
  for i,name in enumerate(MIRRORS)]

class MirrorParityTest(unittest.TestCase):
 def test_actual_four_mirror_panel_positions(self):
  for name,row in headers().items():
   self.assertEqual(validate_structure(name,row),"MIRROR_STRUCTURAL_MATCH",name)
 def test_outstanding_inserted_column_preserves_exact_name_contract(self):
  h=headers()["Payment Outstanding"]
  h.insert(12,"Currency")
  self.assertEqual(validate_structure("Payment Outstanding",h),"MIRROR_STRUCTURAL_MATCH")
  self.assertEqual(validate_structure("Payment Outstanding",list(reversed(h))),"MIRROR_STRUCTURAL_MATCH")
 def test_outstanding_requires_all_exact_payment_and_owner_fields(self):
  for name in ("Invoice Amount","Balance","CMS Invoice Number","Quotation Number","Sales"):
   for replacement in ("Unknown column",name.lower()):
    with self.subTest(name=name,replacement=replacement):
     h=headers()["Payment Outstanding"]
     h[h.index(name)]=replacement
     self.assertEqual(validate_structure("Payment Outstanding",h),"OUTSTANDING_REQUIRED_FIELD_MISSING")
 def test_outstanding_critical_duplicate_beyond_old_core_is_blocked(self):
  for label in ("Invoice Amount"," invoice amount ","Invoice Amount [2]","Balance [3]"):
   with self.subTest(label=label):
    h=headers()["Payment Outstanding"]+[label]
    self.assertIn(validate_structure("Payment Outstanding",h),
      ("CANONICAL_DUPLICATE_FIELD","OUTSTANDING_REQUIRED_FIELD_AMBIGUOUS"))
 def test_shifted_outstanding_still_blocks_stale_source_identity(self):
  h=headers();h["Payment Outstanding"].insert(12,"Currency")
  s=selected();s["Payment Outstanding"]={"sheet_id":"new-tab","date":"2026-11-01"}
  rows,blocked=evaluate(s,manifest(),h)
  self.assertEqual(blocked,["Payment Outstanding"])
  self.assertEqual(rows[0]["checks"],["MIRROR_SOURCE_ID_NOT_LATEST","MIRROR_SOURCE_DATE_NOT_LATEST"])
  self.assertEqual(rows[0]["latest_source_date"],"2026-11-01")
  self.assertEqual(rows[0]["mirror_source_date"],"2026-10-26")
  self.assertEqual(rows[0]["mirror_synced_at"],"2026-10-30T08:54:00+09:00")
 def test_invalid_metadata_is_not_copied_to_public_diagnostics(self):
  m=manifest();m[1][1]="PRIVATE_DATE_SENTINEL";m[1][2]="PRIVATE_TIMESTAMP_SENTINEL"
  rows,blocked=evaluate(selected(),m,headers())
  self.assertIn("Payment Outstanding",blocked)
  self.assertIsNone(rows[0]["source_date"])
  self.assertIsNone(rows[0]["mirror_source_date"])
  self.assertIsNone(rows[0]["mirror_synced_at"])
  self.assertNotIn("PRIVATE_",json.dumps(rows))
 def test_outstanding_width_empty_and_core_duplicate_guards_remain(self):
  self.assertEqual(validate_structure("Payment Outstanding",headers()["Payment Outstanding"][:16]),"CANONICAL_WIDTH_MISSING")
  h=headers()["Payment Outstanding"];h[2]=""
  self.assertEqual(validate_structure("Payment Outstanding",h),"CANONICAL_EMPTY_FIELD")
  h=headers()["Payment Outstanding"];h[2]=h[3]
  self.assertEqual(validate_structure("Payment Outstanding",h),"CANONICAL_DUPLICATE_FIELD")
 def test_identical_latest_ids_are_still_raw_unverified(self):
  rows,blocked=evaluate(selected(),manifest(),headers())
  self.assertEqual(blocked,[])
  self.assertEqual(len(rows),4)
  self.assertTrue(all(r["status"]=="MIRROR_MATCH_RAW_UNVERIFIED" for r in rows))
 def test_raw_source_id_or_date_change_blocks_stale_mirror(self):
  s=selected();s["Payment Receipt"]["sheet_id"]="new-tab"
  rows,blocked=evaluate(s,manifest(),headers())
  self.assertIn("Payment Receipt",blocked)
  self.assertIn("MIRROR_SOURCE_ID_NOT_LATEST",rows[1]["checks"])
  s=selected();s["eTax Invoice"]["date"]="2026-10-27"
  _,blocked=evaluate(s,manifest(),headers())
  self.assertIn("eTax Invoice",blocked)
 def test_independent_receipt_panels_not_one_payment_amount(self):
  h=headers();h["Payment Receipt"][7],h["Payment Receipt"][11]=h["Payment Receipt"][11],h["Payment Receipt"][7]
  self.assertEqual(validate_structure("Payment Receipt",h["Payment Receipt"]),
   "CRITICAL_FIELD_MISMATCH_AT_COL_8")
 def test_duplicate_or_missing_canonical_field_blocks(self):
  h=headers()["eTax Invoice"];h[14]=h[15]
  self.assertEqual(validate_structure("eTax Invoice",h),"CANONICAL_DUPLICATE_FIELD")
  self.assertEqual(validate_structure("Payment Receipt",["Deposit Date"]),"CANONICAL_WIDTH_MISSING")
 def test_etax_paid_and_issued_are_independent_fields(self):
  h=headers()["eTax Invoice"];h[32],h[33]=h[33],h[32]
  self.assertEqual(validate_structure("eTax Invoice",h),"CRITICAL_FIELD_MISMATCH_AT_COL_33")
 def test_unverified_mirror_manifest_is_blocked(self):
  m=manifest();m[2][5]="UNVERIFIED"
  rows,blocked=evaluate(selected(),m,headers())
  self.assertIn("Payment Receipt",blocked)
  self.assertIn("MIRROR_MANIFEST_SCHEMA_NOT_MATCHED",rows[1]["checks"])
 def test_duplicate_manifest_record_is_error(self):
  m=manifest();m.append(m[2])
  with self.assertRaisesRegex(RuntimeError,"SOURCE_MANIFEST_DUPLICATE_FORMAT"):
   evaluate(selected(),m,headers())


class MirrorBatchReadTests(unittest.TestCase):
 class FakeResponse:
  def __init__(self,code=200,group=None):
   self.status_code=code
   self.group=group or []
  def raise_for_status(self):
   if self.status_code>=400:raise RuntimeError("HTTP_"+str(self.status_code))
  def json(self):
   return {"valueRanges":self.group}
 class FakeClient:
  def __init__(self,replies):
   self.replies=list(replies)
   self.calls=[]
  def get(self,url,**kwargs):
   self.calls.append({"url":url,**kwargs})
   response=self.replies.pop(0)
   if isinstance(response,Exception):raise response
   return response
 def success(self):
  values=[{"values":manifest()}]
  values.extend({"values":[value]} for value in headers().values())
  return self.FakeResponse(200,values)
 def test_one_batch_replaces_five_individual_header_fetches(self):
  client=self.FakeClient([self.success()])
  m,h=fetch_mirror_snapshot(client)
  self.assertEqual(len(client.calls),1)
  self.assertEqual(len(client.calls[0]["params"]),5)
  self.assertEqual(m,manifest())
  self.assertEqual(h,headers())
 def test_transient_timeout_and_http_503_are_retried(self):
  class ReadTimeout(Exception):pass
  client=self.FakeClient([ReadTimeout(),self.FakeResponse(503),self.success()])
  with patch("latest_four_mirror_parity.time.sleep") as sleep:
   m,h=fetch_mirror_snapshot(client)
  self.assertEqual(len(client.calls),3)
  self.assertEqual(sleep.call_count,2)
  self.assertEqual(h,headers())
 def test_no_retry_for_403(self):
  client=self.FakeClient([self.FakeResponse(403),self.success()])
  with self.assertRaisesRegex(RuntimeError,"HTTP_403"):
   fetch_mirror_snapshot(client)
  self.assertEqual(len(client.calls),1)
 def test_short_batch_is_not_approved(self):
  client=self.FakeClient([self.FakeResponse(200,[{"values":manifest()}])])
  with self.assertRaisesRegex(RuntimeError,"MIRROR_BATCH_READ_INCOMPLETE"):
   fetch_mirror_snapshot(client)

class FlatSourcePreviewTests(unittest.TestCase):
 def stable(self):
  return {"status":"REPEATED_OBSERVATIONS_EQUAL","identity_equal":True,"source_equal":True,"mirror_equal":True}
 def test_prepayment_delta(self):
  from latest_four_mirror_parity import flat_source_delta
  h=headers()["Prepayments"]
  old=[h+["Column 20"],["PRIVATE_A"],["PRIVATE_A"],["PRIVATE_OLD"]]
  new=[h,["PRIVATE_A"],["PRIVATE_A"],["PRIVATE_NEW"]]
  result=flat_source_delta("Prepayments",new,old,3,self.stable())
  self.assertEqual(result["status"],"FLAT_READONLY_DELTA_VERIFIED")
  self.assertEqual((result["unchanged"],result["old_only"],result["latest_only"]),(2,1,1))
  self.assertEqual(result["old_duplicate_excess"],1)
  self.assertFalse(result["replacement_approved"])
  self.assertNotIn("PRIVATE_",json.dumps(result))
 def test_unsafe_tail_and_snapshot_hold(self):
  from latest_four_mirror_parity import flat_source_delta
  h=headers()["Prepayments"]
  old=[h+["Tail"],["x"]+[""]*18+["retained"]]
  new=[h,["x"]]
  self.assertEqual(flat_source_delta("Prepayments",new,old,1,self.stable())["reason"],"FLAT_COMMON_PROJECTION")
  self.assertEqual(flat_source_delta("Prepayments",new,[h,["x"]],1,{})["reason"],"FLAT_SNAPSHOT_UNSTABLE")
 def test_outstanding_exact_readback_and_formula_hold(self):
  from latest_four_mirror_parity import flat_source_delta
  h=headers()["Payment Outstanding"]
  new=[h,["x"]]
  result=flat_source_delta("Payment Outstanding",new,new,1,self.stable())
  self.assertTrue(result["full_ordered_content_equal"])
  self.assertEqual(result["unchanged"],1)
  self.assertEqual(flat_source_delta("Payment Outstanding",new,[h,["=1+1"]],1,self.stable())["reason"],"FLAT_VALUE_TYPE_OR_FORMULA")


class FlatRecoveryScopeTests(unittest.TestCase):
 def test_scoped_archive_preserves_all_rows_and_namespace(self):
  from flat_source_recovery import prepare
  from receipt_archive_storage import archive_payload
  h=headers()["Prepayments"]
  old=[h+["Column 20"],["PRIVATE_OLD"],["same"]]
  latest=[h,["same"],["new"]]
  stable={"status":"REPEATED_OBSERVATIONS_EQUAL","identity_equal":True,"source_equal":True,"mirror_equal":True}
  report={"row_count":2,"checks":["MIRROR_SOURCE_DATE_NOT_LATEST"]}
  delta,_,_,bundle=prepare("Prepayments",latest,old,report,stable)
  self.assertEqual(bundle["old_mirror"],old)
  self.assertEqual(bundle["old_only_sheet_rows"],[2])
  meta={"id":"old","date":"2026-11-23","synced_at":"stamp","schema":"HEADER_MATCHED","rows":"2"}
  title,_=archive_payload(bundle,meta,{"sheet_id":"new","date":"2026-11-30"})
  self.assertTrue(title.startswith("Prepayment Archive v1 "))
  with self.assertRaisesRegex(RuntimeError,"FLAT_FORMAT_UNAUTHORIZED"):
   prepare("eTax Invoice",latest,old,report,stable)
 def test_same_identity_content_drift_does_not_bypass_archive(self):
  from flat_source_recovery import run_scoped
  from unittest.mock import Mock
  fmt="Payment Outstanding";h=headers()[fmt]
  m=manifest()
  m[1][4]="1"
  old=[h,["old"]];new=[h,["new"]]
  stable={"status":"REPEATED_OBSERVATIONS_EQUAL","identity_equal":True,"source_equal":True,"mirror_equal":True}
  api=Mock(return_value={"sheets":[]})
  result=run_scoped(api,fmt,"preview",new,old,{"row_count":1,"checks":[]},m,selected()[fmt],lambda:stable)
  self.assertEqual(result["status"],"HOLD")
  self.assertTrue(all(call.args[0]=="GET" for call in api.call_args_list))
  api.reset_mock()
  result=run_scoped(api,fmt,"apply",new,new,{"row_count":1,"checks":[]},m,selected()[fmt],lambda:stable)
  self.assertEqual(result["status"],"FLAT_ALREADY_CURRENT_VERIFIED")
  api.assert_not_called()


class ReceiptRecoveryPreviewTests(unittest.TestCase):
 def fixtures(self):
  from latest_four_mirror_parity import receipt_recovery_preview
  latest=selected()
  sid=latest["Payment Receipt"]["sheet_id"]
  original=[{"sheet_id":sid,"grid_properties":{"row_count":30,"column_count":13}}]
  raw_header=["Deposit Date","Customer Name","Amount (KRW)","CMS No.",None,
              "Date","CMS No.","Amount",None,"Date","Customer Name","Amount","CMS No."]
  grid=[["PRIVATE_TITLE"],raw_header,
        ["2026-10-26","PRIVATE_CUSTOMER",100,"PRIVATE_ID"]]
  return receipt_recovery_preview,latest,original,grid

 def test_valid_latest_receipt_can_be_previewed_without_etax_or_writes(self):
  preview,s,o,grid=self.fixtures()
  from unittest.mock import Mock
  reader=Mock(return_value=grid)
  result=preview(o,s,{"row_count":540},reader)
  self.assertEqual(result["status"],"PREVIEW_READY_NOT_COMMITTED")
  self.assertEqual(result["projected_rows"],1)
  self.assertEqual(result["projected_columns"],13)
  self.assertEqual(result["mirror_manifest_rows"],540)
  self.assertFalse(result["payment_certified"])
  self.assertEqual((result["source_writes"],result["mirror_writes"]),(0,0))
  reader.assert_called_once_with(s["Payment Receipt"]["sheet_id"],30,13)
  self.assertNotIn("PRIVATE_",json.dumps(result))

 def test_raw_header_or_incorrect_row_selection_blocks(self):
  preview,s,o,grid=self.fixtures()
  broken=[list(r) for r in grid]
  broken[1][2]={"text":"PRIVATE_LABEL"}
  self.assertEqual(preview(o,s,{},lambda *_:broken)["reason"],"RECEIPT_RAW_HEADER_BLOCKED")
  misleading=[["Customer Name","Amount","Project Number","Invoice Number","Currency"]]+grid[1:]
  self.assertEqual(preview(o,s,{},lambda *_:misleading)["reason"],"RECEIPT_PROJECTION_BLOCKED")

 def test_invalid_source_or_read_error_never_approved_or_logged(self):
  preview,s,o,grid=self.fixtures()
  self.assertEqual(preview(o+o,s,{},lambda *_:grid)["reason"],"RECEIPT_SOURCE_ID_UNVERIFIED")
  o[0]["grid_properties"]["row_count"]=10001
  self.assertEqual(preview(o,s,{},lambda *_:grid)["reason"],"RECEIPT_SOURCE_BOUNDS_UNVERIFIED")
  o[0]["grid_properties"]["row_count"]=30
  def broken(*_):raise RuntimeError("PRIVATE_SOURCE_RESPONSE")
  result=preview(o,s,{},broken)
  self.assertEqual(result["status"],"HOLD")
  self.assertNotIn("PRIVATE_",json.dumps(result))

class ReceiptRecoveryDeltaTests(unittest.TestCase):
 def test_delta_counts_multiplicity_and_does_not_certify(self):
  from latest_four_mirror_parity import receipt_recovery_delta
  h=headers()["Payment Receipt"]
  old=["2026-10-26","PRIVATE_OLD","100","PRIVATE_ID"]
  new=["2026-10-27","PRIVATE_NEW","200","PRIVATE_ID"]
  result=receipt_recovery_delta(h,[old,new,new],[h,old,old],2)
  self.assertEqual(result["core_13"],{"unchanged":1,"old_only":1,"latest_only":2,
                    "old_duplicate_rows":1,"latest_duplicate_rows":1})
  self.assertEqual(result["full_row"],result["core_13"])
  self.assertFalse(result["payment_certified"])
  self.assertEqual(result["mirror_writes"],0)
  self.assertNotIn("PRIVATE_",json.dumps(result))
 def test_manifest_count_mismatch_and_core_header_drift_hold(self):
  from latest_four_mirror_parity import receipt_recovery_delta
  h=headers()["Payment Receipt"]
  with self.assertRaisesRegex(RuntimeError,"COUNT_OR_SHAPE"):
   receipt_recovery_delta(h,[["x"]],[h,["y"]],2)
  changed=list(h);changed[4]="private separator"
  with self.assertRaisesRegex(RuntimeError,"CORE_HEADER_CHANGED"):
   receipt_recovery_delta(h,[["x"]],[changed,["y"]],1)
  with self.assertRaisesRegex(RuntimeError,"UNNAMED_DATA"):
   receipt_recovery_delta(h,[["x"]],[h,[""]*len(h)+["PRIVATE_ORPHAN"]],1)
  result=receipt_recovery_delta(h+["Tail"],[["x"]],[h,["x"]],1)
  self.assertIsNone(result["full_row"])
 def test_tail_drift_preserves_populated_unmapped_columns_and_redacts_labels(self):
  from latest_four_mirror_parity import receipt_recovery_delta
  h=headers()["Payment Receipt"]
  old=h+["PRIVATE_OLD","PRIVATE_MOVED","Column 16"]
  new=h+["PRIVATE_MOVED","PRIVATE_NEW","Column 17"]
  result=receipt_recovery_delta(new,[[""]*13+["value","x","y"]],
                                [old,[""]*13+["a","b","c"]],1)
  tail=result["tail_evidence"]
  self.assertFalse(result["full_headers_equal"])
  self.assertIsNone(result["full_row"])
  self.assertFalse(tail["mapping_approved"])
  self.assertEqual(tail["old_populated_unmapped_positions"],2)
  self.assertEqual(tail["changed_positions"][1]["old_label_latest_position"],14)
  self.assertNotIn("PRIVATE_",json.dumps(tail))
 def test_tail_duplicate_labels_never_infer_unique_mapping(self):
  from latest_four_mirror_parity import receipt_tail_evidence
  h=headers()["Payment Receipt"]
  result=receipt_tail_evidence(h+["Label","Label"],[[""]*13+["x","y"]],
                               h+["Label","Other"],[[""]*13+["x","y"]])
  self.assertFalse(result["changed_positions"][0]["latest_label_unique_in_old"])
  self.assertFalse(result["mapping_approved"])
 def test_common_projection_empty_removed_tail_compares_all_shared_cells(self):
  from latest_four_mirror_parity import receipt_recovery_delta
  h=headers()["Payment Receipt"]+[f"Tail {i}" for i in range(14,21)]
  old_header=h+[f"Column {i}" for i in range(21,53)]
  old=["PRIVATE_ROW"]+[""]*18+["old"]
  new=["PRIVATE_ROW"]+[""]*18+["new"]
  same=["PRIVATE_SAME"]
  result=receipt_recovery_delta(h,[new,same,same],[old_header,old,same],2)
  common=result["common_projection"]
  self.assertEqual(common["status"],"EXACT_PROJECTED_DELTA_ONLY")
  self.assertEqual(common["width"],20)
  self.assertEqual(result["core_13"]["unchanged"],2)
  self.assertEqual(common["row_counts"],{"unchanged":1,"old_only":1,"latest_only":2,
                      "old_duplicate_rows":0,"latest_duplicate_rows":1})
  self.assertEqual(common["old_only_preservation_required"],1)
  self.assertTrue(common["duplicate_review_required"])
  self.assertFalse(common["replacement_approved"])
  self.assertIsNone(result["full_row"])
  self.assertNotIn("PRIVATE_",json.dumps(result))
 def test_common_projection_refuses_populated_removed_or_added_tail(self):
  from latest_four_mirror_parity import receipt_recovery_delta
  h=headers()["Payment Receipt"]
  for latest,old,newrows,oldrows in (
      (h,h+["Tail"],[["x"]],[["x"]+[""]*12+[0]]),
      (h+["Tail"],h,[["x"]+[""]*12+[False]],[["x"]])):
   with self.subTest(latest_width=len(latest)):
    common=receipt_recovery_delta(latest,newrows,[old]+oldrows,1)["common_projection"]
    self.assertEqual(common["status"],"HOLD")
    self.assertIsNone(common["row_counts"])
    self.assertEqual(common["old_rows_with_excluded_values"]+common["latest_rows_with_excluded_values"],1)
    self.assertFalse(common["replacement_approved"])
 def test_common_projection_refuses_different_shared_headers(self):
  from latest_four_mirror_parity import receipt_recovery_delta
  h=headers()["Payment Receipt"]
  common=receipt_recovery_delta(h+["New"],[["x"]],[h+["Old"],["x"]],1)["common_projection"]
  self.assertEqual(common["status"],"HOLD")
  self.assertFalse(common["prefix_headers_equal"])
  self.assertIsNone(common["row_counts"])
 def test_panel_duplicates_preserve_multiplicity_and_ignore_blank_panels(self):
  from latest_four_mirror_parity import receipt_panel_duplicate_evidence
  a=["PRIVATE_DATE","PRIVATE_NAME","100","PRIVATE_CMS"]
  b=["","","","","","PRIVATE_DATE","PRIVATE_CMS","200"]
  result=receipt_panel_duplicate_evidence([a,a,b],[a,a,a,b,b])
  self.assertEqual(result["panels"][0]["shared_duplicate_excess"],1)
  self.assertEqual(result["panels"][0]["latest_duplicate_excess"],2)
  self.assertEqual(result["panels"][1]["latest_duplicate_excess"],1)
  self.assertEqual(result["panels"][2]["latest_nonempty"],0)
  self.assertFalse(result["deduplication_approved"])
  self.assertNotIn("PRIVATE_",json.dumps(result))
 def test_snapshot_stability_checks_source_mirror_and_identity(self):
  from latest_four_mirror_parity import receipt_snapshot_stability
  identity=("PRIVATE_ID","2026-11-30",30,20)
  raw=[["PRIVATE_RAW",0]]
  mirror=[["PRIVATE_MIRROR"]]
  result=receipt_snapshot_stability(raw,mirror,lambda *a:raw,lambda:mirror,lambda:identity,identity)
  self.assertEqual(result["status"],"REPEATED_OBSERVATIONS_EQUAL")
  self.assertFalse(result["replacement_approved"])
  self.assertNotIn("PRIVATE_",json.dumps(result))
  for latest,other in (([["PRIVATE_RAW",False]],mirror),(raw,[["changed"]])):
   result=receipt_snapshot_stability(raw,mirror,lambda *a:latest,lambda:other,lambda:identity,identity)
   self.assertEqual(result["status"],"HOLD")
  with patch("builtins.print") as printer:
   def broken():raise RuntimeError("PRIVATE_ERROR")
   result=receipt_snapshot_stability(raw,mirror,lambda *a:raw,broken,lambda:identity,identity)
   self.assertEqual(result["reason"],"RECEIPT_SNAPSHOT_REREAD_UNVERIFIED")
   self.assertNotIn("PRIVATE_",json.dumps(result))
   printer.assert_not_called()
 def test_snapshot_identity_drift_after_reread_blocks(self):
  from latest_four_mirror_parity import receipt_snapshot_stability
  from unittest.mock import Mock
  identity=("PRIVATE_ID","2026-11-30",30,20)
  current=Mock(side_effect=[identity,("changed","2026-11-30",30,20)])
  reader=Mock(return_value=[["x"]])
  result=receipt_snapshot_stability([["x"]],[["y"]],reader,lambda:[["y"]],current,identity)
  self.assertEqual(result["status"],"HOLD")
  self.assertFalse(result["identity_equal"])
  reader.assert_called_once_with("PRIVATE_ID",30,20)
 def test_archive_preserves_entire_ordered_snapshot_and_duplicate_occurrences(self):
  from latest_four_mirror_parity import build_receipt_archive,receipt_archive_plan
  h=headers()["Payment Receipt"]+["Tail"]
  old_header=h+["Column 15"]
  a=["PRIVATE_A",0];b=["PRIVATE_B",False]
  mirror=[old_header,a,b,a]
  latest=[a,["PRIVATE_NEW"]]
  stable={"status":"REPEATED_OBSERVATIONS_EQUAL","identity_equal":True,
          "source_equal":True,"mirror_equal":True}
  bundle=build_receipt_archive(h,latest,mirror,3,stable)
  self.assertEqual(bundle["old_mirror"],mirror)
  self.assertEqual(bundle["old_only_sheet_rows"],[3,4])
  self.assertIs(type(bundle["old_mirror"][2][1]),bool)
  self.assertIsNot(bundle["old_mirror"],mirror)
  self.assertEqual(bundle,json.loads(json.dumps(bundle)))
  plan=receipt_archive_plan(h,latest,mirror,3,stable)
  self.assertEqual(plan["status"],"PRESERVATION_PLAN_READY_NOT_STORED")
  self.assertEqual(plan["full_snapshot_rows"],3)
  self.assertEqual(plan["old_only_rows"],2)
  self.assertFalse(plan["archive_written"])
  self.assertFalse(plan["storage_readback_verified"])
  self.assertFalse(plan["replacement_approved"])
  self.assertNotIn("PRIVATE_",json.dumps(plan))
 def test_archive_requires_stability_and_safe_common_projection(self):
  from latest_four_mirror_parity import receipt_archive_plan
  h=headers()["Payment Receipt"]
  stable={"status":"REPEATED_OBSERVATIONS_EQUAL","identity_equal":True,
          "source_equal":True,"mirror_equal":True}
  for state in ({},dict(stable,mirror_equal=False)):
   plan=receipt_archive_plan(h,[["x"]],[h,["x"]],1,state)
   self.assertEqual(plan["reason"],"RECEIPT_ARCHIVE_STABILITY_REQUIRED")
  plan=receipt_archive_plan(h,[["x"]],[h+["Tail"],["x"]+[""]*12+[0]],1,stable)
  self.assertEqual(plan["reason"],"RECEIPT_ARCHIVE_COMMON_PROJECTION_REQUIRED")
  self.assertFalse(plan["replacement_approved"])
 def test_archive_empty_old_only_does_not_discard_snapshot(self):
  from latest_four_mirror_parity import build_receipt_archive
  h=headers()["Payment Receipt"]
  stable={"status":"REPEATED_OBSERVATIONS_EQUAL","identity_equal":True,
          "source_equal":True,"mirror_equal":True}
  mirror=[h,["x"],["x"]]
  bundle=build_receipt_archive(h,[["x"],["x"],["y"]],mirror,2,stable)
  self.assertEqual(bundle["old_only_sheet_rows"],[])
  self.assertEqual(bundle["old_mirror"],mirror)
 def test_private_archive_create_once_and_exact_readback(self):
  from receipt_archive_storage import archive_payload,store_archive
  bundle={"version":1,"old_mirror":[["Header"],["PRIVATE_VALUE",False]],
          "old_only_sheet_rows":[2],"common_width":1}
  meta={"id":"PRIVATE_ID","date":"2026-11-23","synced_at":"2026-11-30T09:00+09:00",
        "schema":"HEADER_MATCHED","rows":"1"}
  latest={"sheet_id":"PRIVATE_NEW","date":"2026-11-30"}
  title,expected=archive_payload(bundle,meta,latest)
  state={"props":[],"values":[],"posts":0}
  def api(method,suffix,**kw):
   if method=="POST":
    state["posts"]+=1
    a,b=kw["json"]["requests"]
    state["props"]=[{"properties":a["addSheet"]["properties"]}]
    state["values"]=[[r["values"][0]["userEnteredValue"]["stringValue"]]
                     for r in b["updateCells"]["rows"]]
    return {}
   if suffix.startswith("?"):return {"sheets":state["props"]}
   return {"values":state["values"]}
  first=store_archive(api,bundle,meta,latest)
  self.assertTrue(first["storage_readback_verified"])
  self.assertEqual(state["values"],expected)
  self.assertEqual(state["props"][0]["properties"]["title"],title)
  second=store_archive(api,bundle,meta,latest)
  self.assertEqual(second["status"],"ARCHIVE_ALREADY_VERIFIED")
  self.assertEqual(state["posts"],1)
  state["values"]=[["corrupt"]]
  self.assertEqual(store_archive(api,bundle,meta,latest)["reason"],"ARCHIVE_EXISTING_CONTENT_MISMATCH")
  self.assertEqual(state["posts"],1)
  self.assertNotIn("PRIVATE_",json.dumps(first))
  self.assertFalse(first["replacement_approved"])
 def test_private_archive_uncertain_post_only_readback_never_replayed(self):
  from receipt_archive_storage import store_archive
  bundle={"version":1,"old_mirror":[["H"],["PRIVATE_VALUE"]],"old_only_sheet_rows":[2],"common_width":1}
  meta={"id":"x","date":"2026-11-23","synced_at":"2026-11-30","schema":"HEADER_MATCHED","rows":"1"}
  latest={"sheet_id":"y","date":"2026-11-30"}
  calls=[]
  def api(method,suffix,**kw):
   calls.append(method)
   if method=="POST":raise RuntimeError("PRIVATE_ERROR")
   return {"sheets":[]}
  result=store_archive(api,bundle,meta,latest)
  self.assertEqual(calls,["GET","POST","GET"])
  self.assertFalse(result["storage_readback_verified"])
  self.assertNotIn("PRIVATE_",json.dumps(result))
 def test_recovery_preview_apply_and_other_manifest_rows_preserved(self):
  from receipt_recovery_writer import recovery
  from receipt_archive_storage import archive_payload
  h=headers()["Payment Receipt"]
  old=[h,["PRIVATE_OLD"]];new=[["PRIVATE_NEW"],["PRIVATE_NEW2"]]
  manifest_rows=[["Source","Source Date","Synced At KST","Source ID","Rows","Schema","Meaning"],
    ["Payment Receipt","2026-11-23","2026-11-30T09:00+09:00","old","1","HEADER_MATCHED","proof"],
    ["Other","2026-11-23","stamp","other","2","HEADER_MATCHED","other meaning"]]
  from latest_four_mirror_parity import manifest_map
  latest={"sheet_id":"new","date":"2026-11-30"}
  bundle={"version":1,"old_mirror":old,"old_only_sheet_rows":[2],"common_width":13}
  title,archive=archive_payload(bundle,manifest_map(manifest_rows)["Payment Receipt"],latest)
  state={"target":old,"manifest":manifest_rows,"archive":archive,"posts":0}
  stable={"status":"REPEATED_OBSERVATIONS_EQUAL","identity_equal":True,"source_equal":True,"mirror_equal":True}
  props=[{"title":"Feishu Latest Receipts","sheetId":1,"gridProperties":{"rowCount":100,"columnCount":52}},
         {"title":"Feishu Source Manifest","sheetId":2,"gridProperties":{"rowCount":100,"columnCount":7}},
         {"title":title,"sheetId":3,"gridProperties":{"rowCount":len(archive),"columnCount":1}}]
  def api(method,suffix,**kw):
   if suffix.startswith("?"):return {"sheets":[{"properties":p} for p in props]}
   if method=="POST":
    state["posts"]+=1
    requests=kw["json"]["requests"]
    if len(requests)==3:
     grow=requests.pop(0)["updateSheetProperties"]
     self.assertEqual(grow["properties"]["sheetId"],1)
     props[0]["gridProperties"]=grow["properties"]["gridProperties"]
    a,b=requests
    self.assertEqual([a["updateCells"]["range"]["sheetId"],b["updateCells"]["range"]["sheetId"]],[1,2])
    self.assertEqual(b["updateCells"]["range"]["startColumnIndex"],1)
    def decode(req):return [[v["userEnteredValue"]["stringValue"] for v in r["values"]] for r in req["updateCells"]["rows"]]
    state["target"]=decode(a)
    state["manifest"]=[list(r) for r in manifest_rows]
    state["manifest"][1][1:6]=decode(b)[0]
    return {}
   from urllib.parse import unquote
   addr=unquote(suffix)
   return {"values":state["target"] if "Feishu Latest Receipts" in addr else state["manifest"] if "Feishu Source Manifest" in addr else state["archive"]}
  def run(mode,check=lambda:stable):
   return recovery(api,bundle,latest,h,new,manifest_rows,check,mode)
  self.assertEqual(run("preview")["status"],"RECOVERY_PREVIEW_READY")
  self.assertEqual(state["posts"],0)
  self.assertEqual(run("apply",lambda:{})["reason"],"SOURCE_DRIFT")
  self.assertEqual(state["posts"],0)
  state["archive"]=[["corrupt"]]
  self.assertEqual(run("apply")["reason"],"ARCHIVE_CONTENT")
  state["archive"]=archive
  state["target"]=[h,["=1+1"]]
  self.assertEqual(run("apply")["reason"],"TARGET_FORMULA_OR_TYPE")
  state["target"]=old
  result=run("apply")
  self.assertEqual(result["status"],"RECOVERY_WRITTEN_VERIFIED")
  self.assertTrue(result["readback_verified"])
  self.assertEqual(state["posts"],1)
  self.assertEqual(state["manifest"][2],manifest_rows[2])
  self.assertFalse(result["payment_certified"])
  self.assertNotIn("PRIVATE_",json.dumps(result))
  # Repeat against a fresh, physically undersized generated target.
  state["target"]=old
  state["manifest"]=manifest_rows
  props[0]["gridProperties"]={"rowCount":2,"columnCount":52}
  preview=run("preview")
  self.assertEqual(preview["status"],"RECOVERY_PREVIEW_READY")
  self.assertTrue(preview["capacity_growth_required"])
  self.assertEqual(preview["target_rows_after"],3)
  self.assertEqual(preview["target_requests"],3)
  self.assertEqual(state["posts"],1)
  result=run("apply")
  self.assertEqual(result["status"],"RECOVERY_WRITTEN_VERIFIED")
  self.assertEqual(props[0]["gridProperties"]["rowCount"],3)
  self.assertEqual(state["posts"],2)
  self.assertEqual(state["manifest"][2],manifest_rows[2])
 def test_current_receipt_requires_exact_content_and_stable_manifest(self):
  from latest_four_mirror_parity import receipt_current_readback
  h=headers()["Payment Receipt"]
  rows=[["PRIVATE_ROW"],["PRIVATE_ROW"]]
  report={"status":"MIRROR_MATCH_RAW_UNVERIFIED","checks":[],"row_count":2}
  stable={"status":"REPEATED_OBSERVATIONS_EQUAL","identity_equal":True,"source_equal":True,"mirror_equal":True}
  result=receipt_current_readback(h,rows,[h]+rows,report,stable)
  self.assertEqual(result["status"],"RECOVERY_ALREADY_CURRENT_VERIFIED")
  self.assertEqual(result["mirror_writes"],0)
  self.assertTrue(result["readback_verified"])
  self.assertNotIn("PRIVATE_",json.dumps(result))
  for mirror in ([h,["PRIVATE_CHANGED"],rows[1]],[h]+rows+[["extra"]],[h,["=1+1"],rows[1]]):
   self.assertEqual(receipt_current_readback(h,rows,mirror,report,stable)["reason"],"CURRENT_CONTENT_MISMATCH")
  self.assertEqual(receipt_current_readback(h,rows,[h]+rows,dict(report,row_count=1),stable)["reason"],"CURRENT_MANIFEST_UNVERIFIED")
  self.assertEqual(receipt_current_readback(h,rows,[h]+rows,report,dict(stable,mirror_equal=False))["reason"],"CURRENT_SNAPSHOT_UNSTABLE")
 def test_current_receipt_preview_does_not_invoke_writer(self):
  from unittest.mock import Mock
  from latest_source_sync import shape,text
  preview,s,o,grid=ReceiptRecoveryPreviewTests().fixtures()
  h,rows,_=shape([[text(v) for v in r] for r in grid])
  sid=s["Payment Receipt"]["sheet_id"]
  identity=(sid,s["Payment Receipt"]["date"],30,13)
  writer=Mock(side_effect=AssertionError("write prohibited"))
  report={"status":"MIRROR_MATCH_RAW_UNVERIFIED","checks":[],"row_count":1}
  result=preview(o,s,report,lambda *_:grid,lambda:[h]+rows,lambda:identity,
                 recovery_writer=writer,verify_current=True)
  self.assertEqual(result["recovery"]["status"],"RECOVERY_ALREADY_CURRENT_VERIFIED")
  writer.assert_not_called()
 def test_manifest_race_blocks_delta(self):
  from latest_four_mirror_parity import fetch_receipt_delta_mirror
  m=manifest();changed=manifest();changed[2][1]="2026-10-27"
  fake=MirrorBatchReadTests.FakeClient([MirrorBatchReadTests.FakeResponse(200,
       [{"values":changed},{"values":[headers()["Payment Receipt"],["x"]]}])])
  with self.assertRaisesRegex(RuntimeError,"MANIFEST_CHANGED"):
   fetch_receipt_delta_mirror(fake,m)
 def test_delta_error_preserves_projection_but_not_write_approval(self):
  preview,s,o,grid=ReceiptRecoveryPreviewTests().fixtures()
  def fail():raise RuntimeError("PRIVATE_RESPONSE")
  result=preview(o,s,{"row_count":1},lambda *_:grid,fail)
  self.assertEqual(result["status"],"PREVIEW_READY_NOT_COMMITTED")
  self.assertEqual(result["delta"]["status"],"HOLD")
  self.assertNotIn("PRIVATE_",json.dumps(result))

if __name__=="__main__":unittest.main()

