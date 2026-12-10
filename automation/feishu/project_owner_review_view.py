#!/usr/bin/env python3
"""One reviewed Project Progress Board grid; no record/owner/payment writes."""
import json
import os
import re
import time
import urllib.parse

from base_readonly_probe import request, require
from project_view_coverage_readonly import pages, get_json, key_index, view_conditions
from project_quote_operating_sync import value
from sales_home_links import API, PROJECT_BOARD, extract_token, require_success

TITLE = "14 완료 · 담당 근거 확인"
PENDING = "설정중_" + TITLE
TABLE_PATH = API + "/tables/" + PROJECT_BOARD
FILTER = (("Workflow Lane", "PAYMENT_FOLLOWUP"),
          ("Payment Owner Scope", "OWNER_UNVERIFIED"))
CALENDAR_ID = "vewmYMuKkO"

def expected_filters(fields):
    result=[]
    for name, target in FILTER:
        matches=[f for f in fields if f.get("field_name")==name]
        if len(matches)!=1 or matches[0].get("type")!=1 or not matches[0].get("field_id"):
            raise RuntimeError("OWNER_VIEW_FIELD_SCHEMA")
        result.append({"field_id":matches[0]["field_id"],"operator":"is",
                       "value":json.dumps([target],ensure_ascii=False)})
    return {"conjunction":"and","conditions":result}

def exact_filter(view, expected):
    info, conditions=view_conditions(view)
    if info.get("conjunction")!="and" or len(conditions)!=2:
        return False
    def terms(rows):
        out=[]
        for row in rows:
            if not isinstance(row,dict) or row.get("operator")!="is":return None
            raw=row.get("value")
            try:
                vals=json.loads(raw) if isinstance(raw,str) else raw
            except (ValueError,TypeError):return None
            if not isinstance(vals,list) or len(vals)!=1 or not isinstance(vals[0],str):return None
            out.append((row.get("field_id"),vals[0]))
        return set(out)
    return terms(conditions)==terms(expected["conditions"])

def catalog(token):
    rows=pages(TABLE_PATH+"/views",token)
    result={}
    for row in rows:
        name, vid=row.get("view_name"),row.get("view_id")
        if not isinstance(name,str) or not name or name in result or not re.fullmatch(r"vew[A-Za-z0-9]+",vid or ""):
            raise RuntimeError("OWNER_VIEW_CATALOG_IDENTITY")
        result[name]=row
    return result

def detail(token,row):
    vid=row["view_id"]
    d=get_json(TABLE_PATH+"/views/"+vid,token)
    d=d.get("view") or d
    if d.get("view_id")!=vid or d.get("view_name")!=row.get("view_name"):
        raise RuntimeError("OWNER_VIEW_DETAIL_IDENTITY")
    return d

def verify_table(token):
    records=pages(API+"/tables",token)
    exact=[r for r in records if r.get("table_id")==PROJECT_BOARD or r.get("name")=="Project Progress Board"]
    if len(exact)!=1 or exact[0].get("table_id")!=PROJECT_BOARD or exact[0].get("name")!="Project Progress Board":
        raise RuntimeError("OWNER_VIEW_TABLE_IDENTITY")

def predicted_members(records):
    idx=key_index(records)
    return {key for key,row in idx.items()
            if all(value((row.get("fields") or {}).get(name))==target for name,target in FILTER)}

def view_members(token, vid):
    # Compare to a fresh canonical read after metadata change. Concurrent
    # business changes cause a hold rather than false completeness.
    source=pages(TABLE_PATH+"/records",token)
    expected=predicted_members(source)
    got=set(key_index(pages(TABLE_PATH+"/records",token,{"view_id":vid})))
    if got!=expected:
        raise RuntimeError("OWNER_VIEW_MEMBERSHIP_MISMATCH")
    return len(got)

def write(method,path,token,body):
    # No generic writer interface or retries. Only exact pending grid create
    # and final title/filter patch on an explicitly validated view ID.
    if method=="POST":
        if path!=TABLE_PATH+"/views" or body!={"view_name":PENDING,"view_type":"grid"}:
            raise RuntimeError("OWNER_VIEW_WRITE_FORBIDDEN")
    elif method=="PATCH":
        if not re.fullmatch(re.escape(TABLE_PATH)+r"/views/vew[A-Za-z0-9]+",path) or body.get("view_name")!=TITLE or set(body)!={"view_name","property"}:
            raise RuntimeError("OWNER_VIEW_WRITE_FORBIDDEN")
    else:
        raise RuntimeError("OWNER_VIEW_WRITE_FORBIDDEN")
    return require_success(request(method,path,token=token,body=body),"OWNER_VIEW_METADATA_WRITE")

def reconcile(token,mode):
    if mode not in {"plan","apply"}:
        raise RuntimeError("OWNER_VIEW_MODE")
    verify_table(token)
    expected=expected_filters(pages(TABLE_PATH+"/fields",token))
    original=catalog(token)
    if TITLE in original and PENDING in original:
        raise RuntimeError("OWNER_VIEW_DUPLICATE_PENDING")
    for name,row in original.items():
        if name in (TITLE,PENDING):continue
        typ=row.get("view_type")
        # Known calendar uses an unsupported API enum; it is not a grid.
        if row["view_id"]==CALENDAR_ID:continue
        if not typ:
            raise RuntimeError("OWNER_VIEW_UNKNOWN_TYPE")
        if typ=="grid":
            existing=detail(token,row)
            if exact_filter(existing,expected):
                print("OWNER_VIEW_EQUIVALENT_EXISTING count="+str(view_members(token,row["view_id"]))+" created=0 record_writes=0")
                return
        elif typ=="unknown":
            raise RuntimeError("OWNER_VIEW_UNKNOWN_TYPE")
    if TITLE in original:
        existing=detail(token,original[TITLE])
        if existing.get("view_type")!="grid" or not exact_filter(existing,expected):
            raise RuntimeError("OWNER_VIEW_FINAL_DRIFT_REVIEW")
        print("OWNER_VIEW_READY count="+str(view_members(token,original[TITLE]["view_id"]))+" created=0 record_writes=0")
        return
    prospective=len(predicted_members(pages(TABLE_PATH+"/records",token)))
    if mode=="plan":
        print("OWNER_VIEW_PLAN count="+str(prospective)+" pending_exists="+str(int(PENDING in original))+" record_writes=0 metadata_writes=0")
        return
    created=0
    if PENDING not in original:
        # Ensure no catalog change before creation; concurrent manual edits
        # and a new equivalent view are held for a fresh inspection.
        if catalog(token)!=original:
            raise RuntimeError("OWNER_VIEW_CATALOG_CHANGED")
        response=write("POST",TABLE_PATH+"/views",token,{"view_name":PENDING,"view_type":"grid"})
        created=1
        after_create=catalog(token)
        if PENDING not in after_create or TITLE in after_create:
            raise RuntimeError("OWNER_VIEW_CREATE_READBACK")
        vid=after_create[PENDING]["view_id"]
        reported=(response.get("view") or {}).get("view_id")
        if reported and reported!=vid:
            raise RuntimeError("OWNER_VIEW_CREATE_IDENTITY")
        pending=after_create[PENDING]
    else:
        pending=original[PENDING]
        vid=pending["view_id"]
    current=detail(token,pending)
    _, conditions=view_conditions(current)
    if current.get("view_type")!="grid" or (conditions and not exact_filter(current,expected)):
        raise RuntimeError("OWNER_VIEW_PENDING_DRIFT_REVIEW")
    write("PATCH",TABLE_PATH+"/views/"+vid,token,
          {"view_name":TITLE,"property":{"filter_info":expected}})
    for attempt in range(3):
        if attempt:time.sleep((2,4)[attempt-1])
        final=catalog(token)
        if TITLE in final and final[TITLE]["view_id"]==vid and PENDING not in final and exact_filter(detail(token,final[TITLE]),expected):
            break
    else:
        raise RuntimeError("OWNER_VIEW_FILTER_READBACK")
    if any(name!=PENDING and (name not in final or final[name]["view_id"]!=row["view_id"]) for name,row in original.items()):
        raise RuntimeError("OWNER_VIEW_EXISTING_IDENTITY_CHANGED")
    print("OWNER_VIEW_APPLY_PASS count="+str(view_members(token,vid))+" created="+str(created)+" record_writes=0 owner_updates=0 payment_updates=0")

def main():
    token=extract_token(request("POST","/open-apis/auth/v3/tenant_access_token/internal",
                                body={"app_id":require("FEISHU_APP_ID"),"app_secret":require("FEISHU_APP_SECRET")}))
    reconcile(token,os.environ.get("PROJECT_OWNER_VIEW_MODE","plan"))

if __name__=="__main__":
    try:main()
    except Exception as exc:
        # Fixed own reason codes only; never emit provider data or paths.
        reason=str(exc)
        print("OWNER_VIEW_BLOCK="+(reason if re.fullmatch(r"OWNER_VIEW_[A-Z_]+",reason) else type(exc).__name__))
        raise SystemExit(1)
