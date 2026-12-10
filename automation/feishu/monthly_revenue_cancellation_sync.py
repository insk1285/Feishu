#!/usr/bin/env python3
"""Separate, management-only Statement cancellation projection; never official tax reversal."""
import re
from monthly_revenue_canonical import money, verified_at, valid_month, RevenueEvidenceError

TABLE="Monthly Revenue Cancellation"
SOURCE="BI Revenue Cancellation Adjusted"
FIELDS=[
    ("Source Key",1),("Month",1),("Issued Invoice Count",2),
    ("Issued Gross KRW",2),("Issued Net Revenue KRW",2),
    ("Cancellation Count",2),("Cancellation Gross KRW",2),
    ("Cancellation Net Revenue KRW",2),("Adjusted Invoice Count",2),
    ("Adjusted Gross KRW",2),("Adjusted Net Revenue KRW",2),
    ("Evidence State",1),("Verified At KST",1),("Last Sync KST",1)]
INPUT=["Original Month","Issued Invoice Count (before adjustment)",
       "Issued Gross KRW (before adjustment)","Issued Net KRW (before adjustment)",
       "Cancellation Candidate Count","Cancellation Gross KRW","Cancellation Net KRW",
       "Adjusted Invoice Count (management)","Adjusted Gross KRW (management)",
       "Adjusted Net KRW (management)","Evidence State","Verified At KST"]
MANAGEMENT="MANAGEMENT_ONLY;TAX_REVERSAL_UNVERIFIED;QQ_COVERAGE_REVIEW"
CANDIDATE="BASELINE_NOT_AVAILABLE;CANDIDATE_ONLY"

def project(rows,canonical):
    official={r["Month"]:r for r in canonical}
    if len(official)!=len(canonical) or not official:
        raise RevenueEvidenceError("CANCEL_CANONICAL_DUPLICATE_OR_EMPTY")
    result=[]
    seen=set()
    for row in rows:
        if not set(INPUT).issubset(row):
            raise RevenueEvidenceError("CANCEL_SCHEMA")
        month=row[INPUT[0]]
        if not valid_month(month) or month in seen:
            raise RevenueEvidenceError("CANCEL_MONTH_INVALID")
        seen.add(month)
        stamp=verified_at(row[INPUT[11]])
        n,g,a=(money(row[k],"CANCEL") for k in INPUT[4:7])
        if (n==0 and (g or a)) or (n>0 and min(g,a)<=0) or abs(g*10-a*11)>5*n:
            raise RevenueEvidenceError("CANCEL_VAT_PARITY")
        status=row[INPUT[10]]
        if status==CANDIDATE:
            if month in official or n==0 or any(str(row[k]).strip() for k in INPUT[1:4]+INPUT[7:10]):
                raise RevenueEvidenceError("CANCEL_CANDIDATE_BASELINE_CONFLICT")
            before=after=(None,None,None)
        else:
            if status not in (MANAGEMENT,MANAGEMENT+";UNRESOLVED_NOTICE_REVIEW") or month not in official:
                raise RevenueEvidenceError("CANCEL_MANAGEMENT_STATUS")
            before=tuple(money(row[k],"CANCEL_BASELINE") for k in INPUT[1:4])
            after=tuple(money(row[k],"CANCEL_ADJUSTED") for k in INPUT[7:10])
            c=official[month]
            if before!=(c["Invoice Count"],c["Tax Invoice KRW Incl VAT"],c["Net Revenue KRW Ex VAT"]):
                raise RevenueEvidenceError("CANCEL_OFFICIAL_PARITY")
            if after!=tuple(x-y for x,y in zip(before,(n,g,a))) or min(after)<0:
                raise RevenueEvidenceError("CANCEL_SUBTRACTION_MISMATCH")
        values=[ "CANCEL_MGMT:"+month,month,*before,n,g,a,*after,status,stamp]
        result.append(dict(zip((name for name,_ in FIELDS),values)))
    if not set(official).issubset(seen) or not result or len(result)>24:
        raise RevenueEvidenceError("CANCEL_MONTH_COVERAGE")
    return sorted(result,key=lambda r:r["Month"])

def index_target(records,desired):
    from sales_metrics_sync import raw_value
    from qq_mail_ingest import SafeError
    allowed={r["Source Key"] for r in desired}
    found={}
    for rec in records:
        fields=rec.get("fields") or {}
        key=raw_value(fields.get("Source Key")).strip()
        # Do not adopt or delete unrelated or blank records automatically.
        if key not in allowed or key in found or not rec.get("record_id"):
            raise SafeError("CANCEL_TARGET_FOREIGN_OR_DUPLICATE_RECORD")
        found[key]=rec
    return found

def guard_prior(records, desired):
    """Never overwrite prior adjustments from a stale or regressed source."""
    from sales_metrics_sync import raw_value
    from qq_mail_ingest import SafeError
    for row in desired:
        previous=records.get(row["Source Key"])
        if not previous:continue
        fields=previous.get("fields") or {}
        try:
            stamp=verified_at(raw_value(fields.get("Verified At KST")).strip())
            if stamp>row["Verified At KST"]:
                raise SafeError("CANCEL_TARGET_SOURCE_STALE")
            for name in ("Cancellation Count","Cancellation Gross KRW",
                         "Cancellation Net Revenue KRW"):
                if money(raw_value(fields.get(name)),"CANCEL_PRIOR")>row[name]:
                    raise SafeError("CANCEL_TARGET_PRIOR_ADJUSTMENT_REVIEW")
            if raw_value(fields.get("Evidence State")).startswith(MANAGEMENT) and row["Evidence State"]==CANDIDATE:
                raise SafeError("CANCEL_TARGET_BASELINE_REGRESSION")
        except RevenueEvidenceError as exc:
            raise SafeError("CANCEL_TARGET_PRIOR_EVIDENCE_INVALID") from exc


def main():
    import os
    from qq_mail_ingest import SafeError,auth,api,list_all
    from sales_metrics_sync import (EXPECTED_BASE,UNIFIED_SHEET,req_sheet,sheets_session,
                                    table_catalog,table_path,sync_table,equivalent)
    from monthly_revenue_actual_sync import read_canonical_sources
    if os.environ.get("FEISHU_BASE_APP_TOKEN")!=EXPECTED_BASE:
        raise SafeError("CANCEL_UNKNOWN_BASE")
    mode=os.environ.get("FEISHU_METRIC_MODE","plan")
    if mode not in ("plan","apply"):raise SafeError("CANCEL_BAD_MODE")
    desired=project(req_sheet(sheets_session(),UNIFIED_SHEET,SOURCE,120),read_canonical_sources())
    token,root=auth()
    catalog=table_catalog(token,root)
    ids=catalog.get(TABLE,[])
    if len(ids)>1:raise SafeError("CANCEL_TARGET_DUPLICATE")
    if not ids:
        if mode=="plan":
            print("CANCEL_MANAGEMENT_PLAN target_missing=1 months="+str(len(desired)))
            return
        api("POST",root+"/tables",token,data={"table":{
            "name":TABLE,"default_view_name":"Management Only",
            "fields":[{"field_name":name,"type":kind} for name,kind in FIELDS]}},
            action="cancel_management_create_table")
        ids=table_catalog(token,root).get(TABLE,[])
        if len(ids)!=1:raise SafeError("CANCEL_TARGET_CREATE_READBACK")
    path=table_path(root,ids[0])
    fields=list_all(path+"/fields",token,"cancel_management_schema")
    schema={f.get("field_name"):f.get("type") for f in fields}
    if len(schema)!=len(fields) or any(schema.get(k)!=v for k,v in FIELDS):
        raise SafeError("CANCEL_TARGET_SCHEMA")
    before=index_target(list_all(path+"/records",token,"cancel_management_before"),desired)
    guard_prior(before,desired)
    if mode=="plan":
        print("CANCEL_MANAGEMENT_PLAN months="+str(len(desired))+" existing="+str(len(before)))
        return
    counts=sync_table(token,path,desired,limit=24)
    if sum(counts)!=len(desired):raise SafeError("CANCEL_TARGET_PARTIAL")
    after=index_target(list_all(path+"/records",token,"cancel_management_readback"),desired)
    if set(after)!={r["Source Key"] for r in desired} or any(
        not equivalent(after[r["Source Key"]]["fields"],r) for r in desired):
        raise SafeError("CANCEL_TARGET_READBACK")
    print("CANCEL_MANAGEMENT_READBACK_PASS months="+str(len(desired))+
          " official_invoice_writes=0 other_tables_written=0")

if __name__=="__main__":
    main()
