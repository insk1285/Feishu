#!/usr/bin/env python3
"""Read-only parity: latest Feishu sheet IDs vs verified Google mirror header layouts.
Structural checks do NOT certify bank payments, invoice issuance, or raw Feishu headers.
Never log cell data or private labels.
"""
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.parse
from zoneinfo import ZoneInfo
from latest_payment_bridge import REQUIRED_OUT

BOOK="1Fo0Tc6PQ3Ek0-33lmegScM_z8ST-ShUYQ0K3kD4PqnI"
MIRRORS={
 "Payment Outstanding":("Feishu Latest Outstanding",17,{1:"Customer Name",2:"ERP Invoice Number",6:"Project Number",13:"Invoice Amount",14:"Balance"}),
 "Payment Receipt":("Feishu Latest Receipts",13,{1:"Deposit Date",2:"Customer Name",3:"Amount (KRW)",4:"CMS No.",6:"Date",7:"CMS No. [2]",8:"Amount",10:"Date [2]",11:"Customer Name [2]",12:"Amount [2]",13:"CMS No. [3]"}),
 "eTax Invoice":("Feishu Latest eTax",35,{1:"Comments",5:"ERP Invoice Number",10:"Project Number",16:"Amount",26:"Sales",31:"Paid? Yes ?",32:"Status",33:"e-Tax issued?"}),
 "Prepayments":("Feishu Latest Prepayments",19,{1:"N/O",2:"Customer Name",3:"ERP Invoice Number",8:"Invoice Amount",9:"Payment Status",11:"Remaining Prepayment (KRW)",19:"Sales"}),
}

def norm(value):
 return " ".join(str(value or "").casefold().split())

def validate_structure(fmt,header):
 if fmt not in MIRRORS:return "UNKNOWN_FORMAT"
 _tab,width,expected=MIRRORS[fmt]
 if len(header)<width:return "CANONICAL_WIDTH_MISSING"
 core=[norm(v) for v in header[:width]]
 if any(not v for v in core):return "CANONICAL_EMPTY_FIELD"
 if len(set(core))!=len(core):return "CANONICAL_DUPLICATE_FIELD"
 if fmt=="Payment Outstanding":
  # The flat ledger is consumed by exact field name, not column number.
  # Keep every payment/ownership key mandatory after harmless column inserts.
  # Receipt and eTax panels below still require their fixed positions.
  required=REQUIRED_OUT|set(expected.values())
  all_fields=[norm(v) for v in header]
  nonempty=[v for v in all_fields if v]
  if len(set(nonempty))!=len(nonempty):return "CANONICAL_DUPLICATE_FIELD"
  for name in sorted(required):
   # shape() suffixes repeated source headers with [2], [3], ... . Those
   # alternatives remain ambiguous even when the first spelling is present.
   candidates=[v for v in all_fields if
    re.sub(r"\s*\[\d+\]$","",v)==norm(name)]
   if len(candidates)>1:return "OUTSTANDING_REQUIRED_FIELD_AMBIGUOUS"
   if name not in header:return "OUTSTANDING_REQUIRED_FIELD_MISSING"
  return "MIRROR_STRUCTURAL_MATCH"
 for pos,name in expected.items():
  if core[pos-1]!=norm(name):return "CRITICAL_FIELD_MISMATCH_AT_COL_"+str(pos)
 return "MIRROR_STRUCTURAL_MATCH"

def manifest_map(rows):
 if not rows or rows[0][:4]!=["Source","Source Date","Synced At KST","Source ID"]:
  raise RuntimeError("SOURCE_MANIFEST_SCHEMA_CHANGED")
 found={}
 for r in rows[1:]:
  if not r or r[0] not in MIRRORS:continue
  name=str(r[0])
  if name in found:raise RuntimeError("SOURCE_MANIFEST_DUPLICATE_FORMAT")
  found[name]={"date":str(r[1]) if len(r)>1 else "",
   "synced_at":str(r[2]) if len(r)>2 else "",
   "id":str(r[3]) if len(r)>3 else "",
   "rows":str(r[4]) if len(r)>4 else "",
   "schema":str(r[5]) if len(r)>5 else ""}
 return found

def safe_date(value):
 try:return dt.date.fromisoformat(value).isoformat()
 except (TypeError,ValueError):return None

def safe_timestamp(value):
 try:
  parsed=dt.datetime.fromisoformat(value)
  return parsed.isoformat() if parsed.tzinfo is not None else None
 except (TypeError,ValueError):return None

def evaluate(selected,manifest_rows,headers):
 manifest=manifest_map(manifest_rows)
 reports=[];blocked=[]
 for fmt,(tab,width,expected) in MIRRORS.items():
  meta=manifest.get(fmt,{});live=selected.get(fmt,{})
  problems=[]
  if not live.get("sheet_id") or not live.get("date"):problems.append("FEISHU_LATEST_SOURCE_NOT_IDENTIFIED")
  if not meta.get("id") or not meta.get("date"):problems.append("GOOGLE_MIRROR_MANIFEST_MISSING")
  if live.get("sheet_id") and meta.get("id") and live["sheet_id"]!=meta["id"]:
   problems.append("MIRROR_SOURCE_ID_NOT_LATEST")
  if live.get("date") and meta.get("date") and live["date"]!=meta["date"]:
   problems.append("MIRROR_SOURCE_DATE_NOT_LATEST")
  if meta.get("schema")!="HEADER_MATCHED":problems.append("MIRROR_MANIFEST_SCHEMA_NOT_MATCHED")
  if not meta.get("rows","").isdigit():problems.append("MIRROR_MANIFEST_ROW_COUNT_MISSING")
  structure=validate_structure(fmt,headers.get(fmt,[]))
  if structure!="MIRROR_STRUCTURAL_MATCH":problems.append(structure)
  if problems:blocked.append(fmt)
  reports.append({"format":fmt,"status":"MIRROR_PARITY_BLOCKED" if problems else "MIRROR_MATCH_RAW_UNVERIFIED",
    "checks":problems,"source_date":safe_date(meta.get("date")),
    "latest_source_date":safe_date(live.get("date")),
    "mirror_source_date":safe_date(meta.get("date")),
    "mirror_synced_at":safe_timestamp(meta.get("synced_at")),
    "row_count":int(meta["rows"]) if meta.get("rows","").isdigit() else None,
    "core_columns":width})
 return reports,blocked

def fetch_mirror_snapshot(client):
 """Read five evidence headers together, with bounded retries for GET only."""
 ranges=["'Feishu Source Manifest'!A1:G10"]+[
  "'"+tab+"'!A1:AZ1" for tab,_,__ in MIRRORS.values()]
 url="https://sheets.googleapis.com/v4/spreadsheets/"+BOOK+"/values:batchGet"
 for attempt in range(4):
  try:
   resp=client.get(url,params=[("ranges",r) for r in ranges],timeout=40)
   if resp.status_code in (429,500,502,503,504) and attempt<3:
    time.sleep(1+attempt*2)
    continue
   resp.raise_for_status()
   got=resp.json().get("valueRanges",[])
   if len(got)!=len(ranges):raise RuntimeError("MIRROR_BATCH_READ_INCOMPLETE")
   return got[0].get("values",[]),{
    name:records.get("values",[[]])[0]
    for name,records in zip(MIRRORS,list(got[1:]))
    if records.get("values")}
  except Exception as error:
   transient=type(error).__name__ in ("ReadTimeout","ConnectTimeout","ConnectionError","TimeoutError")
   if not transient or attempt==3:raise
   time.sleep(1+attempt*2)
 raise RuntimeError("MIRROR_BATCH_READ_EXHAUSTED")

def receipt_tail_evidence(headers,rows,old_headers,old_rows):
 """Report structural drift and old/new populated tails without exposing labels."""
 from collections import Counter
 def clean(h):
  return "" if h is None else str(h)
 def stable_label(h):
  # Generated placeholders and dedup suffixes are not semantic identifiers.
  return bool(h.strip()) and not re.fullmatch(r"Column [0-9]+",h,re.I) and not re.search(r" \[[0-9]+\]$",h)
 old=[clean(v) for v in old_headers]
 new=[clean(v) for v in headers]
 old_counts=Counter(old)
 new_counts=Counter(new)
 def populated(data,pos):
  return sum(1 for row in data if len(row)>=pos and row[pos-1] is not None and str(row[pos-1])!="")
 evidence=[]
 for pos in range(14,max(len(old),len(new))+1):
  left=old[pos-1] if pos<=len(old) else ""
  right=new[pos-1] if pos<=len(new) else ""
  if left==right:continue
  entry={"position":pos,"old_populated_rows":populated(old_rows,pos),
         "latest_populated_rows":populated(rows,pos),
         "old_header_present":bool(left),"latest_header_present":bool(right),
         "old_label_unique_in_latest":bool(stable_label(left) and old_counts[left]==new_counts[left]==1),
         "latest_label_unique_in_old":bool(stable_label(right) and old_counts[right]==new_counts[right]==1)}
  # Positions are diagnostics only, not an approved mapping.
  if entry["old_label_unique_in_latest"]:entry["old_label_latest_position"]=new.index(left)+1
  if entry["latest_label_unique_in_old"]:entry["latest_label_old_position"]=old.index(right)+1
  evidence.append(entry)
 return {"status":"DIAGNOSTIC_ONLY","old_width":len(old),"latest_width":len(new),
         "changed_positions":evidence,
         "old_populated_unmapped_positions":sum(e["old_populated_rows"]>0 and not e["old_label_unique_in_latest"] for e in evidence),
         "mapping_approved":False}


def receipt_panel_duplicate_evidence(old_rows,latest_rows):
 """Exact panel tuple multiplicities only; never infer a payment identity."""
 from collections import Counter
 def panel_counts(rows,start,end):
  keys=[]
  for row in rows:
   part=tuple("" if v is None else str(v) for v in row[start:end])
   part=part+("",)*(end-start-len(part))
   if any(part):keys.append(part)
  counts=Counter(keys)
  return counts
 reports=[]
 for name,start,end in (("panel_1",0,4),("panel_2",5,8),("panel_3",9,13)):
  old=panel_counts(old_rows,start,end)
  new=panel_counts(latest_rows,start,end)
  old_dup=Counter({k:v-1 for k,v in old.items() if v>1})
  new_dup=Counter({k:v-1 for k,v in new.items() if v>1})
  reports.append({"panel":name,"old_nonempty":sum(old.values()),
   "latest_nonempty":sum(new.values()),"old_duplicate_excess":sum(old_dup.values()),
   "latest_duplicate_excess":sum(new_dup.values()),
   "shared_duplicate_excess":sum((old_dup&new_dup).values())})
 return {"status":"EXACT_PANEL_TUPLES_ONLY","panels":reports,"deduplication_approved":False}


def receipt_snapshot_stability(first_grid,first_mirror,reader,mirror_reader,identity_reader,
                               expected_identity):
 """Two bounded observations; no claim of transactional snapshot isolation."""
 result={"status":"HOLD","identity_equal":False,"source_equal":False,
         "mirror_equal":False,"replacement_approved":False}
 try:
  result["identity_equal"]=identity_reader()==expected_identity
  if not result["identity_equal"]:
   result["reason"]="RECEIPT_SOURCE_IDENTITY_CHANGED"
   return result
  # JSON comparison preserves scalar types and row order, unlike Python ==.
  def exact(a,b):
   return json.dumps(a,sort_keys=True,allow_nan=False)==json.dumps(b,sort_keys=True,allow_nan=False)
  result["source_equal"]=exact(first_grid,reader(*expected_identity[:1],*expected_identity[2:]))
  result["mirror_equal"]=exact(first_mirror,mirror_reader())
  result["identity_equal"]=identity_reader()==expected_identity
  if all(result[k] for k in ("identity_equal","source_equal","mirror_equal")):
   result["status"]="REPEATED_OBSERVATIONS_EQUAL"
  else:
   result["reason"]="RECEIPT_SNAPSHOT_CHANGED"
 except Exception:
  result["reason"]="RECEIPT_SNAPSHOT_REREAD_UNVERIFIED"
 return result


def receipt_recovery_delta(headers,rows,mirror,expected_count):
 """Compare private rows in memory. No row identities, amounts or values leave."""
 from collections import Counter
 if (type(expected_count) is not int or not 1<=expected_count<=10000 or
     not isinstance(mirror,list) or len(mirror)!=expected_count+1 or
     any(not isinstance(row,list) or len(row)>52 for row in mirror)):
  raise RuntimeError("RECEIPT_MIRROR_COUNT_OR_SHAPE_UNVERIFIED")
 if validate_structure("Payment Receipt",mirror[0])!="MIRROR_STRUCTURAL_MATCH":
  raise RuntimeError("RECEIPT_MIRROR_HEADER_UNVERIFIED")
 if any(any(v is not None and str(v)!="" for v in row[len(mirror[0]):]) for row in mirror[1:]):
  raise RuntimeError("RECEIPT_MIRROR_UNNAMED_DATA")
 def key(row,width):
  cells=tuple("" if v is None else str(v) for v in row[:width])
  return cells+("",)*(width-len(cells))
 def counts(width):
  old=Counter(key(row,width) for row in mirror[1:])
  new=Counter(key(row,width) for row in rows)
  return {"unchanged":sum((old&new).values()),"old_only":sum((old-new).values()),
          "latest_only":sum((new-old).values()),
          "old_duplicate_rows":sum(v-1 for v in old.values()),
          "latest_duplicate_rows":sum(v-1 for v in new.values())}
 # Canonical panel headers must be identical before position-based comparison.
 if key(headers,13)!=key(mirror[0],13):
  raise RuntimeError("RECEIPT_MIRROR_CORE_HEADER_CHANGED")
 width=max(len(headers),len(mirror[0]))
 full_headers_equal=key(headers,width)==key(mirror[0],width)
 # Exact shared prefix plus empty excluded tails permits a diagnostic
 # projected comparison, not a semantic mapping or replacement approval.
 common_width=min(len(headers),len(mirror[0]))
 def populated_tail(data):
  return sum(any(v is not None and str(v)!="" for v in row[common_width:]) for row in data)
 old_tail=populated_tail(mirror[1:])
 latest_tail=populated_tail(rows)
 prefix_equal=(headers[:common_width]==mirror[0][:common_width])
 common={"status":"HOLD","width":common_width,
         "prefix_headers_equal":prefix_equal,
         "old_rows_with_excluded_values":old_tail,
         "latest_rows_with_excluded_values":latest_tail,
         "row_counts":None,"replacement_approved":False}
 if prefix_equal and not old_tail and not latest_tail:
  delta=counts(common_width)
  if (delta["unchanged"]+delta["old_only"]!=expected_count or
      delta["unchanged"]+delta["latest_only"]!=len(rows)):
   raise RuntimeError("RECEIPT_COMMON_COUNT_MISMATCH")
  common.update(status="EXACT_PROJECTED_DELTA_ONLY",row_counts=delta,
                old_only_preservation_required=delta["old_only"],
                duplicate_review_required=bool(delta["old_duplicate_rows"] or delta["latest_duplicate_rows"]))
 return {"status":"DELTA_ONLY_NOT_WRITE_APPROVAL","core_13":counts(13),
         "common_projection":common,
         "panel_duplicates":receipt_panel_duplicate_evidence(mirror[1:],rows),
         "full_headers_equal":full_headers_equal,
         "tail_evidence":receipt_tail_evidence(headers,rows,mirror[0],mirror[1:]),
         "full_row":counts(width) if full_headers_equal else None,
         "old_rows":expected_count,"latest_rows":len(rows),
         "payment_certified":False,"mirror_writes":0}


def build_receipt_archive(headers,rows,mirror,expected_count,stability):
 """Private in-memory preservation bundle; never serialize it to logs/artifacts.

 Preserve the whole old ordered mirror, including duplicate occurrences and
 original scalar types. Row numbers designate old-only occurrences under the
 existing projected comparison, not deleted payments or semantic identities.
 """
 from collections import Counter
 if (stability.get("status")!="REPEATED_OBSERVATIONS_EQUAL" or
     not all(stability.get(k) is True for k in ("identity_equal","source_equal","mirror_equal"))):
  raise RuntimeError("RECEIPT_ARCHIVE_STABILITY_REQUIRED")
 common=receipt_recovery_delta(headers,rows,mirror,expected_count)["common_projection"]
 if common["status"]!="EXACT_PROJECTED_DELTA_ONLY":
  raise RuntimeError("RECEIPT_ARCHIVE_COMMON_PROJECTION_REQUIRED")
 width=common["width"]
 def key(row):
  cells=tuple("" if v is None else str(v) for v in row[:width])
  return cells+("",)*(width-len(cells))
 remaining=Counter(key(row) for row in rows)
 old_only=[]
 matched=0
 for sheet_row,row in enumerate(mirror[1:],2):
  k=key(row)
  if remaining[k]:
   remaining[k]-=1
   matched+=1
  else:old_only.append(sheet_row)
 counts=common["row_counts"]
 if (matched!=counts["unchanged"] or len(old_only)!=counts["old_only"] or
     sum(remaining.values())!=counts["latest_only"] or
     matched+len(old_only)!=expected_count):
  raise RuntimeError("RECEIPT_ARCHIVE_MEMBERSHIP_MISMATCH")
 # Roundtrip copy, not a persistent archive or storage readback.
 bundle={"version":1,"old_mirror":mirror,"old_only_sheet_rows":old_only,
         "common_width":width}
 return json.loads(json.dumps(bundle,allow_nan=False))


def receipt_archive_plan(headers,rows,mirror,expected_count,stability):
 """Return aggregate-only plan; private bundle stays in process memory."""
 result={"status":"HOLD","archive_written":False,"storage_readback_verified":False,
         "replacement_approved":False}
 try:
  bundle=build_receipt_archive(headers,rows,mirror,expected_count,stability)
  result.update(status="PRESERVATION_PLAN_READY_NOT_STORED",
                full_snapshot_rows=len(bundle["old_mirror"])-1,
                full_snapshot_columns=len(bundle["old_mirror"][0]),
                old_only_rows=len(bundle["old_only_sheet_rows"]),
                common_width=bundle["common_width"])
 except RuntimeError as exc:
  allowed={"RECEIPT_ARCHIVE_STABILITY_REQUIRED","RECEIPT_ARCHIVE_COMMON_PROJECTION_REQUIRED",
           "RECEIPT_ARCHIVE_MEMBERSHIP_MISMATCH"}
  result["reason"]=str(exc) if str(exc) in allowed else "RECEIPT_ARCHIVE_PLAN_UNVERIFIED"
 except Exception:
  result["reason"]="RECEIPT_ARCHIVE_PLAN_UNVERIFIED"
 return result


def flat_source_delta(fmt,grid,mirror,expected_count,stability):
 """Independent bounded comparison; no financial inference or write approval."""
 from collections import Counter
 from latest_four_schema_audit import header_fingerprint,validate_header_scope
 from latest_source_sync import shape,text
 from receipt_recovery_writer import exact_grid
 result={"status":"HOLD","source_writes":0,"mirror_writes":0,"payment_certified":False,"replacement_approved":False}
 try:
  if fmt not in ("Prepayments","Payment Outstanding"):raise RuntimeError("FLAT_FORMAT")
  if any(not isinstance(g,list) or not 2<=len(g)<=10001 or any(not isinstance(r,list) or len(r)>52 for r in g) for g in (grid,mirror)):
   raise RuntimeError("FLAT_GRID")
  if type(expected_count) is not int or len(mirror)!=expected_count+1:raise RuntimeError("FLAT_MANIFEST_COUNT")
  try:
   _,_,pairs=header_fingerprint(grid[0])
   scope=validate_header_scope(fmt,grid[0],pairs)
  except RuntimeError:raise RuntimeError("FLAT_RAW_HEADER") from None
  normalized=[[text(v) for v in r] for r in grid]
  h,rows,schema=shape(normalized)
  expected_h,_,_=shape([normalized[0]+[""]*(len(h)-len(normalized[0]))])
  expected_rows=[r+[""]*(len(h)-len(r)) for r in normalized[1:] if any(v.strip() for v in r)]
  if schema!="HEADER_MATCHED" or h!=expected_h or rows!=expected_rows or not rows:raise RuntimeError("FLAT_PROJECTION")
  if any(validate_structure(fmt,header)!="MIRROR_STRUCTURAL_MATCH" for header in (h,mirror[0])):raise RuntimeError("FLAT_CANONICAL_HEADER")
  if any(not isinstance(v,str) or v.startswith("=") for r in mirror+[h]+rows for v in r):raise RuntimeError("FLAT_VALUE_TYPE_OR_FORMULA")
  if any(any(v!="" for v in r[len(mirror[0]):]) for r in mirror[1:]):raise RuntimeError("FLAT_UNNAMED_DATA")
  width=min(len(h),len(mirror[0]))
  def tail(data):return sum(any(v!="" for v in r[width:]) for r in data)
  result.update(raw_scope=scope,old_rows=expected_count,latest_rows=len(rows),
                old_columns=len(mirror[0]),latest_columns=len(h),common_width=width,
                prefix_headers_equal=h[:width]==mirror[0][:width],
                old_rows_with_excluded_values=tail(mirror[1:]),latest_rows_with_excluded_values=tail(rows),
                full_ordered_content_equal=exact_grid([h]+rows,mirror),
                repeated_observations_equal=stability.get("status")=="REPEATED_OBSERVATIONS_EQUAL" and all(stability.get(k) is True for k in ("identity_equal","source_equal","mirror_equal")))
  if not result["repeated_observations_equal"]:raise RuntimeError("FLAT_SNAPSHOT_UNSTABLE")
  if not result["prefix_headers_equal"] or result["old_rows_with_excluded_values"] or result["latest_rows_with_excluded_values"]:raise RuntimeError("FLAT_COMMON_PROJECTION")
  def key(r):return tuple(r[:width]+[""]*max(0,width-len(r)))
  old,new=Counter(key(r) for r in mirror[1:]),Counter(key(r) for r in rows)
  common,old_only,new_only=sum((old&new).values()),sum((old-new).values()),sum((new-old).values())
  if common+old_only!=expected_count or common+new_only!=len(rows):raise RuntimeError("FLAT_COUNT_CONSERVATION")
  result.update(status="FLAT_READONLY_DELTA_VERIFIED",unchanged=common,old_only=old_only,latest_only=new_only,
                old_duplicate_excess=sum(v-1 for v in old.values()),latest_duplicate_excess=sum(v-1 for v in new.values()))
 except Exception as exc:
  allowed={"FLAT_FORMAT","FLAT_GRID","FLAT_MANIFEST_COUNT","FLAT_RAW_HEADER","FLAT_PROJECTION","FLAT_CANONICAL_HEADER","FLAT_VALUE_TYPE_OR_FORMULA","FLAT_UNNAMED_DATA","FLAT_SNAPSHOT_UNSTABLE","FLAT_COMMON_PROJECTION","FLAT_COUNT_CONSERVATION"}
  result["reason"]=str(exc) if isinstance(exc,RuntimeError) and str(exc) in allowed else "FLAT_UNVERIFIED"
 return result


def fetch_receipt_delta_mirror(client,initial_manifest,fmt="Payment Receipt"):
 if fmt not in ("Payment Receipt","Prepayments","Payment Outstanding"):raise RuntimeError("MIRROR_FORMAT_UNSUPPORTED")
 ranges=["'Feishu Source Manifest'!A1:G10","'"+MIRRORS[fmt][0]+"'!A1:AZ10002"]
 url="https://sheets.googleapis.com/v4/spreadsheets/"+BOOK+"/values:batchGet"
 for attempt in range(3):
  try:
   resp=client.get(url,params=[("ranges",r) for r in ranges],timeout=45)
   if resp.status_code in (429,500,502,503,504) and attempt<2:
    time.sleep(1+attempt*2)
    continue
   resp.raise_for_status()
   group=resp.json().get("valueRanges",[])
   if len(group)!=2:raise RuntimeError("RECEIPT_DELTA_BATCH_INCOMPLETE")
   if manifest_map(group[0].get("values",[]))!=manifest_map(initial_manifest):
    raise RuntimeError("RECEIPT_DELTA_MANIFEST_CHANGED")
   return group[1].get("values",[])
  except Exception as exc:
   transient=type(exc).__name__ in ("ReadTimeout","ConnectTimeout","ConnectionError","TimeoutError")
   if not transient or attempt==2:raise
   time.sleep(1+attempt*2)
 raise RuntimeError("RECEIPT_DELTA_READ_EXHAUSTED")


def receipt_current_readback(headers,rows,mirror,report,stability):
 """Same source identity alone is insufficient: certify exact ordered content."""
 from receipt_recovery_writer import exact_grid
 result={"status":"HOLD","mirror_writes":0,"readback_verified":False,"payment_certified":False}
 if (report.get("status")!="MIRROR_MATCH_RAW_UNVERIFIED" or report.get("checks") or
     type(report.get("row_count")) is not int or report["row_count"]!=len(rows)):
  result["reason"]="CURRENT_MANIFEST_UNVERIFIED"
  return result
 if (stability.get("status")!="REPEATED_OBSERVATIONS_EQUAL" or
     not all(stability.get(k) is True for k in ("identity_equal","source_equal","mirror_equal"))):
  result["reason"]="CURRENT_SNAPSHOT_UNSTABLE"
  return result
 if (not isinstance(mirror,list) or len(mirror)!=len(rows)+1 or
     any(not isinstance(r,list) or len(r)>52 for r in mirror) or
     any(not isinstance(v,str) or v.startswith("=") for r in mirror for v in r) or
     not exact_grid([headers]+rows,mirror)):
  result["reason"]="CURRENT_CONTENT_MISMATCH"
  return result
 result.update(status="RECOVERY_ALREADY_CURRENT_VERIFIED",readback_verified=True,
               verified_rows=len(rows),verified_columns=len(headers))
 return result


def receipt_recovery_preview(originals,selected,report,reader,mirror_reader=None,identity_reader=None,archive_writer=None,recovery_writer=None,verify_current=False):
 """Isolated, bounded read-only projection rehearsal, never an acceptance gate.

 Use the exact latest raw Receipt worksheet and row 2. Only aggregate shape
 counts leave memory; no payment certification or mirror/manifest writes.
 """
 from latest_four_schema_audit import header_fingerprint,validate_header_scope
 from latest_source_sync import shape,text,snapshot_readback_equal
 result={"status":"HOLD","source_writes":0,"mirror_writes":0,
         "payment_certified":False,"mirror_manifest_rows":report.get("row_count")}
 try:
  item=selected.get("Payment Receipt",{})
  matches=[s for s in originals if s.get("sheet_id")==item.get("sheet_id")]
  if not item.get("sheet_id") or len(matches)!=1 or safe_date(item.get("date")) is None:
   raise RuntimeError("RECEIPT_SOURCE_ID_UNVERIFIED")
  gp=matches[0].get("grid_properties",{})
  height,width=gp.get("row_count"),gp.get("column_count")
  if type(height) is not int or type(width) is not int or not 2<=height<=10000 or not 13<=width<=52:
   raise RuntimeError("RECEIPT_SOURCE_BOUNDS_UNVERIFIED")
  grid=reader(item["sheet_id"],height,width)
  if (not isinstance(grid,list) or not 2<=len(grid)<=height or
      any(not isinstance(row,list) or len(row)>width for row in grid)):
   raise RuntimeError("RECEIPT_GRID_INVALID")
  try:
   _,_,pairs=header_fingerprint(grid[1])
   validate_header_scope("Payment Receipt",grid[1],pairs)
  except RuntimeError:
   raise RuntimeError("RECEIPT_RAW_HEADER_BLOCKED") from None
  normalized=[[text(v) for v in row] for row in grid]
  headers,rows,schema=shape(normalized)
  # Independently prove the generic projection selected row 2 exactly.
  # A title row or a data row must never become the financial header.
  expected_headers,_,_=shape([normalized[1]+[""]*(len(headers)-len(normalized[1]))])
  expected_rows=[row+[""]*(len(headers)-len(row)) for row in normalized[2:]
                 if any(v.strip() for v in row)]
  if (schema!="HEADER_MATCHED" or headers!=expected_headers or not rows or
      not snapshot_readback_equal([headers]+expected_rows,[headers]+rows) or
      validate_structure("Payment Receipt",headers)!="MIRROR_STRUCTURAL_MATCH"):
   raise RuntimeError("RECEIPT_PROJECTION_BLOCKED")
  result.update(status="PREVIEW_READY_NOT_COMMITTED",source_date=item["date"],
                projected_rows=len(rows),projected_columns=len(headers))
  if mirror_reader is not None:
   try:
    first_mirror=mirror_reader()
    if verify_current:
     stable=receipt_snapshot_stability(grid,first_mirror,reader,mirror_reader,
         identity_reader,(item["sheet_id"],item["date"],height,width)) if identity_reader is not None else {}
     result["stability"]=stable
     result["recovery"]=receipt_current_readback(headers,rows,first_mirror,report,stable)
     return result
    result["delta"]=receipt_recovery_delta(headers,rows,first_mirror,report.get("row_count"))
    if identity_reader is not None:
     result["stability"]=receipt_snapshot_stability(grid,first_mirror,reader,mirror_reader,
         identity_reader,(item["sheet_id"],item["date"],height,width))
     result["archive_plan"]=receipt_archive_plan(headers,rows,first_mirror,
         report.get("row_count"),result["stability"])
     if archive_writer is not None and result["archive_plan"]["status"]=="PRESERVATION_PLAN_READY_NOT_STORED":
      bundle=build_receipt_archive(headers,rows,first_mirror,report.get("row_count"),result["stability"])
      result["archive_storage"]=archive_writer(bundle,item)
     if recovery_writer is not None and result["archive_plan"]["status"]=="PRESERVATION_PLAN_READY_NOT_STORED":
      bundle=build_receipt_archive(headers,rows,first_mirror,report.get("row_count"),result["stability"])
      result["recovery"]=recovery_writer(bundle,item,headers,rows,
          lambda:receipt_snapshot_stability(grid,first_mirror,reader,mirror_reader,
              identity_reader,(item["sheet_id"],item["date"],height,width)))
   except Exception as exc:
    code=str(exc) if isinstance(exc,RuntimeError) else ""
    allowed={"RECEIPT_MIRROR_COUNT_OR_SHAPE_UNVERIFIED","RECEIPT_MIRROR_HEADER_UNVERIFIED",
             "RECEIPT_MIRROR_CORE_HEADER_CHANGED","RECEIPT_MIRROR_UNNAMED_DATA","RECEIPT_DELTA_BATCH_INCOMPLETE",
             "RECEIPT_DELTA_MANIFEST_CHANGED"}
    result["delta"]={"status":"HOLD","reason":code if code in allowed else "RECEIPT_DELTA_READ_UNVERIFIED"}
 except Exception as exc:
  known={"RECEIPT_SOURCE_ID_UNVERIFIED","RECEIPT_SOURCE_BOUNDS_UNVERIFIED",
         "RECEIPT_GRID_INVALID","RECEIPT_RAW_HEADER_BLOCKED","RECEIPT_PROJECTION_BLOCKED"}
  code=str(exc) if isinstance(exc,RuntimeError) else ""
  result["reason"]=code if code in known else "RECEIPT_READ_OR_PROJECTION_UNVERIFIED"
 return result


def main(archive_only=False,recovery_mode=None):
 # Deferred import: synthetic unit tests require no live tokens or packages.
 from google.oauth2 import service_account
 from google.auth.transport.requests import AuthorizedSession
 from latest_four_formats import select
 from sheets_tab_discovery import api,TOKEN
 credentials=os.environ.get("CKD_DRIVE_SA_JSON")
 if not credentials:raise RuntimeError("GOOGLE_MIRROR_CREDENTIALS_MISSING")
 auth=service_account.Credentials.from_service_account_info(json.loads(credentials),
  scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
 session=AuthorizedSession(auth)
 manifest,headers=fetch_mirror_snapshot(session)
 feishu_auth=api("/open-apis/auth/v3/tenant_access_token/internal",payload={
   "app_id":os.environ["FEISHU_APP_ID"],"app_secret":os.environ["FEISHU_APP_SECRET"]})
 endpoint="/open-apis/sheets/v3/spreadsheets/"+urllib.parse.quote(TOKEN,safe="")+"/sheets/query"
 originals=api(endpoint,feishu_auth["tenant_access_token"]).get("sheets")
 if not isinstance(originals,list):raise RuntimeError("FEISHU_SOURCE_LIST_UNAVAILABLE")
 selected,_=select(originals,dt.datetime.now(ZoneInfo("Asia/Seoul")).date())
 if selected is None:raise RuntimeError("FEISHU_LATEST_FOUR_NOT_FOUND")
 reports,blocked=evaluate(selected,manifest,headers)
 for item in reports:print("FEISHU_MIRROR_PARITY "+json.dumps(item,sort_keys=True))
 receipt=next(item for item in reports if item["format"]=="Payment Receipt")
 stale=any(code in receipt["checks"] for code in (
     "MIRROR_SOURCE_DATE_NOT_LATEST","MIRROR_SOURCE_ID_NOT_LATEST"))
 if stale or recovery_mode:
  verify_current=bool(recovery_mode and not stale)
  def read_receipt(sheet_id,height,width):
   last=chr(64+width) if width<=26 else "A"+chr(64+width-26)
   span=urllib.parse.quote(sheet_id+"!A1:"+last+str(height),safe="!:")
   root="/open-apis/sheets/v2/spreadsheets/"+urllib.parse.quote(TOKEN,safe="")
   response=api(root+"/values/"+span,feishu_auth["tenant_access_token"])
   return (response.get("valueRange") or {}).get("values")
  def receipt_identity():
   current=api(endpoint,feishu_auth["tenant_access_token"]).get("sheets")
   if not isinstance(current,list):raise RuntimeError("RECEIPT_SOURCE_LIST_UNAVAILABLE")
   fresh,_=select(current,dt.datetime.now(ZoneInfo("Asia/Seoul")).date())
   item=(fresh or {}).get("Payment Receipt",{})
   matches=[s for s in current if s.get("sheet_id")==item.get("sheet_id")]
   if len(matches)!=1:raise RuntimeError("RECEIPT_SOURCE_ID_UNVERIFIED")
   gp=matches[0].get("grid_properties",{})
   return (item.get("sheet_id"),item.get("date"),gp.get("row_count"),gp.get("column_count"))
  archive_writer=None
  recovery_writer=None
  if recovery_mode and not verify_current:
   from receipt_recovery_writer import private_recovery_writer
   recovery_writer=private_recovery_writer(manifest,recovery_mode)
  if archive_only:
   from receipt_archive_storage import private_archive_writer
   archive_writer=private_archive_writer(manifest_map(manifest)["Payment Receipt"])
  preview=receipt_recovery_preview(originals,selected,receipt,read_receipt,
       lambda:fetch_receipt_delta_mirror(session,manifest),receipt_identity,archive_writer,recovery_writer,verify_current)
  print("RECEIPT_RECOVERY_PREVIEW "+json.dumps(preview,sort_keys=True),flush=True)
  if recovery_mode:
   if preview.get("recovery",{}).get("status") in ("RECOVERY_PREVIEW_READY","RECOVERY_WRITTEN_VERIFIED","RECOVERY_ALREADY_CURRENT_VERIFIED"):return 0
   raise RuntimeError("RECEIPT_RECOVERY_HOLD")
  if archive_only:
   storage=preview.get("archive_storage",{})
   if storage.get("storage_readback_verified") is True:return 0
   raise RuntimeError("RECEIPT_ARCHIVE_STORAGE_HOLD")
 if archive_only or recovery_mode:raise RuntimeError("RECEIPT_ARCHIVE_NOT_REQUIRED_OR_UNVERIFIED")
 for fmt in ("Payment Outstanding","Prepayments"):
  diagnostic={"status":"HOLD","mirror_writes":0,"payment_certified":False}
  try:
   item=selected[fmt]
   def identity():
    current=api(endpoint,feishu_auth["tenant_access_token"]).get("sheets")
    fresh,_=select(current,dt.datetime.now(ZoneInfo("Asia/Seoul")).date())
    entry=(fresh or {}).get(fmt,{})
    found=[x for x in current if x.get("sheet_id")==entry.get("sheet_id")]
    if len(found)!=1:raise RuntimeError("FLAT_IDENTITY")
    gp=found[0].get("grid_properties",{})
    return (entry["sheet_id"],entry["date"],gp.get("row_count"),gp.get("column_count"))
   ident=identity()
   if ident[:2]!=(item["sheet_id"],item["date"]):raise RuntimeError("FLAT_IDENTITY")
   def read_flat(sid,height,width):
    if type(height) is not int or type(width) is not int or not 2<=height<=10000 or not 17<=width<=52:raise RuntimeError("FLAT_BOUNDS")
    last=chr(64+width) if width<=26 else "A"+chr(64+width-26)
    span=urllib.parse.quote(sid+"!A1:"+last+str(height),safe="!:")
    root="/open-apis/sheets/v2/spreadsheets/"+urllib.parse.quote(TOKEN,safe="")
    rows=(api(root+"/values/"+span,feishu_auth["tenant_access_token"]).get("valueRange") or {}).get("values")
    if not isinstance(rows,list) or len(rows)>height or any(not isinstance(r,list) or len(r)>width for r in rows):raise RuntimeError("FLAT_GRID")
    return rows
   grid=read_flat(ident[0],ident[2],ident[3])
   mirror_read=lambda:fetch_receipt_delta_mirror(session,manifest,fmt)
   mirror=mirror_read()
   stable=receipt_snapshot_stability(grid,mirror,read_flat,mirror_read,identity,ident)
   report=next(r for r in reports if r["format"]==fmt)
   diagnostic=flat_source_delta(fmt,grid,mirror,report["row_count"],stable)
  except Exception:
   diagnostic["reason"]="FLAT_READ_OR_IDENTITY_UNVERIFIED"
  print("FLAT_SOURCE_PREVIEW "+json.dumps({"format":fmt,**diagnostic},sort_keys=True),flush=True)
 print("MIRROR_ROLE: STRUCTURAL_CROSS_CHECK; RAW_HEADER_GATE_NOT_OVERRIDDEN")
 print("SETTLEMENT_CERTIFIED: NO; ISSUANCE_CERTIFIED: NO; SOURCE_WRITES: 0")
 if blocked:raise RuntimeError("MIRROR_PARITY_BLOCKED_FORMATS="+",".join(blocked))
 print("MIRROR_PARITY_PASS_RAW_STILL_UNVERIFIED")
 return 0

if __name__=="__main__":
 try:sys.exit(main())
 except Exception as exc:
  reason=str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__
  print("FEISHU_MIRROR_PARITY_FAILED: "+reason[:200],file=sys.stderr)
  sys.exit(1)

