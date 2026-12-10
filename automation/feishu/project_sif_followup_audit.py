#!/usr/bin/env python3
"""Independent read-only SIF work-queue acceptance, aggregate outputs only.

Compare exact provider view filters and record membership to the canonical
Board, and verify approval precedence against stored SIF evidence. Receipt
labels are projection evidence, not a new bank verification.
"""
from collections import Counter
import json
import re

from project_view_coverage_readonly import (
    API, PROJECT_BOARD, request, require, extract_token, pages, get_json,
    key_index, view_conditions, value,
)
from project_sif_decision import (
    DECISION, ROUTE, STATUS, VIEWS, SUBMITTED, CHOICES, selected,
)

ROUTE_STATUS = {
    "SIF_REVIEW": {"DECISION_VALUE_REVIEW","TYPE_EVIDENCE_CONFLICT","SIF_REQUIRED",
                   "DECISION_DEFERRED","PROJECT_TYPE_UNDECIDED"},
    "PREPAYMENT_PATH": {"PREPAYMENT_PAID_VERIFIED","PAID_SIF_EXCEPTION",
                       "PREPAYMENT_PAYMENT_EVIDENCE_REVIEW","PREPAYMENT_PAYMENT_UNVERIFIED"},
    "SIF_CONFIRMED": {"SIF_SUBMISSION_EVIDENCE"},
    "SIF_APPROVED_FOLLOWUP": {"SIF_APPROVED_PRODUCTION_FOLLOWUP"},
}
SIF_FIELDS = ("Workflow Lane","PM Source Coverage","SIF State",
              "Prepayment","Prepayment Evidence",DECISION,ROUTE,STATUS)
CHOICE_LABELS = {"":"UNSELECTED","Prepayment":"PREPAYMENT","일반 SIF":"ORDINARY",
                 "확인 보류":"DEFERRED","INVALID":"INVALID"}

def fail(code):
    raise RuntimeError("SIF_AUDIT_"+code)

def field(row,name):
    return value((row.get("fields") or {}).get(name)).strip()

def snapshot(records):
    return {key:(row["record_id"],*(field(row,name) if name!=DECISION else
                selected((row.get("fields") or {}).get(name)) for name in SIF_FIELDS))
            for key,row in key_index(records).items()}

def partition(records):
    expected={route:set() for route in ROUTE_STATUS}
    counts=Counter()
    active=set()
    for key,row in key_index(records).items():
        current=field(row,"Workflow Lane")=="PRODUCTION_ACTIVE" and field(row,"PM Source Coverage")=="CURRENT_INPUT"
        if not current:
            continue
        active.add(key)
        route,status=field(row,ROUTE),field(row,STATUS)
        sif=field(row,"SIF State")
        choice=selected((row.get("fields") or {}).get(DECISION))
        counts["CHOICE_"+CHOICE_LABELS[choice]]+=1
        if route not in ROUTE_STATUS or status not in ROUTE_STATUS[route]:
            fail("ROUTE_STATUS_UNRECOGNIZED")
        # Independently enforce the two important transitions, not just
        # the stored route's own filter.
        if (sif=="APPROVED")!=(route=="SIF_APPROVED_FOLLOWUP"):
            fail("APPROVAL_PRECEDENCE_MISMATCH")
        if (sif in SUBMITTED)!=(route=="SIF_CONFIRMED"):
            fail("SUBMISSION_APPROVAL_CONFLATED")
        if route=="SIF_APPROVED_FOLLOWUP" and (choice=="Prepayment" or field(row,"Prepayment")=="YES"):
            counts["APPROVED_PREPAYMENT_FOLLOWUP"]+=1
        expected[route].add(key)
    if sum(len(keys) for keys in expected.values())!=len(active):
        fail("ACTIVE_PARTITION_INCOMPLETE")
    return expected,counts,active

def verify_filter(detail,pairs,fields):
    info,conditions=view_conditions(detail)
    if info.get("conjunction")!="and" or len(conditions)!=len(pairs):
        fail("FILTER_SHAPE_MISMATCH")
    actual=set()
    for cond in conditions:
        if not isinstance(cond,dict) or cond.get("operator")!="is":
            fail("FILTER_OPERATOR_MISMATCH")
        try:
            vals=json.loads(cond["value"]) if isinstance(cond["value"],str) else cond["value"]
        except (ValueError,KeyError,TypeError):
            fail("FILTER_VALUE_UNREADABLE")
        if not isinstance(vals,list) or len(vals)!=1 or not isinstance(vals[0],str):
            fail("FILTER_VALUE_UNREADABLE")
        actual.add((cond.get("field_id"),vals[0]))
    if any(name not in fields for name,_ in pairs):
        fail("FILTER_FIELD_MISSING")
    if actual!={(fields[name],v) for name,v in pairs}:
        fail("FILTER_CONTRACT_MISMATCH")

def audit(token,root):
    table=root+"/tables/"+PROJECT_BOARD
    matches=[r for r in pages(root+"/tables",token)
             if r.get("table_id")==PROJECT_BOARD or r.get("name")=="Project Progress Board"]
    if len(matches)!=1 or matches[0].get("table_id")!=PROJECT_BOARD or matches[0].get("name")!="Project Progress Board":
        fail("BOARD_IDENTITY")
    raw_fields=pages(table+"/fields",token)
    fields={}
    for row in raw_fields:
        name=row.get("field_name")
        if not name or name in fields:
            fail("FIELD_IDENTITY")
        fields[name]=row["field_id"]
    choice_fields=[row for row in raw_fields if row.get("field_name")==DECISION]
    if len(choice_fields)!=1 or choice_fields[0].get("type")!=3:
        fail("CHOICE_FIELD_TYPE")
    options=(choice_fields[0].get("property") or {}).get("options") or []
    if len(options)!=len(CHOICES) or {o.get("name") for o in options if isinstance(o,dict)}!=set(CHOICES):
        fail("CHOICE_OPTIONS_MISMATCH")
    catalog={}
    for row in pages(table+"/views",token):
        name=row.get("view_name")
        if not name or name in catalog:
            fail("VIEW_IDENTITY")
        catalog[name]=row
    before=pages(table+"/records",token)
    expected,counts,active=partition(before)
    seen=set()
    for spec in VIEWS:
        name,route=spec[0],spec[-1]
        pairs=list(zip(spec[1::2],spec[2::2]))
        entry=catalog.get(name)
        if not entry or entry.get("view_type")!="grid":
            fail("VIEW_MISSING_OR_TYPE_MISMATCH")
        vid=entry.get("view_id")
        if not re.fullmatch(r"vew[A-Za-z0-9]+",vid or ""):
            fail("VIEW_IDENTITY")
        response=get_json(table+"/views/"+vid,token)
        detail=response.get("view") or response
        if detail.get("view_id")!=vid or detail.get("view_name")!=name:
            fail("VIEW_DETAIL_IDENTITY")
        verify_filter(detail,pairs,fields)
        got=set(key_index(pages(table+"/records",token,{"view_id":vid})))
        if got!=expected[route] or got&seen:
            fail("VIEW_MEMBERSHIP_MISMATCH")
        seen.update(got)
    after=pages(table+"/records",token)
    if snapshot(before)!=snapshot(after):
        fail("SOURCE_CHANGED_DURING_READ")
    if seen|expected["SIF_CONFIRMED"]!=active:
        fail("VIEW_PARTITION_INCOMPLETE")
    print("SIF_FOLLOWUP_AUDIT_PASS current_active="+str(len(active))+
          " views=3 exact_filters=3 exact_membership=3 record_writes=0 bank_authority=0")
    for route,keys in sorted(expected.items()):
        print("SIF_FOLLOWUP_ROUTE_"+route+"="+str(len(keys)))
    for label,n in sorted(counts.items()):
        print("SIF_FOLLOWUP_"+label+"="+str(n))

def main():
    token=extract_token(request("POST","/open-apis/auth/v3/tenant_access_token/internal",
            body={"app_id":require("FEISHU_APP_ID"),"app_secret":require("FEISHU_APP_SECRET")}))
    audit(token,API)

if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        reason=str(exc)
        print("SIF_FOLLOWUP_AUDIT_HOLD="+(reason if re.fullmatch(r"SIF_AUDIT_[A-Z_]+",reason) else type(exc).__name__))
        raise SystemExit(1)
