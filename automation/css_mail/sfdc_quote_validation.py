#!/usr/bin/env python3
"""Quote Active/amount reconciliation with strict Salesforce-export provenance.

Only Salesforce Quote object exports with stable identifiers and explicit Active
may promote approved quotes. Opportunity-stage values never substitute for IsActive.
"""
import datetime as dt
import re
from collections import defaultdict
import incremental_sync as css
from unified_followup_sync import DST, KST, get, put, ensure, base

REQUIRED={
    "salesforce record id":("salesforce record id","sfdc quotation id","quote id","quotation record id"),
    "active":("isactive","is active","active"),
    "amount":("total amount","grand total","exclude tax after discount usd","quotation total","quote amount"),
    "currency":("currency","currencyisocode","quote currency"),
    "opportunity id":("opportunity id","related opportunity id")
}
def norm(v):return " ".join(str(v or "").strip().casefold().replace("_"," ").split())
def indices(headers):
    names={norm(v):i for i,v in enumerate(headers)}
    out={}
    for key,options in REQUIRED.items():
        matched=[names[k] for k in options if k in names]
        if len(set(matched))==1:out[key]=matched[0]
    return out
def missing(headers):
    valid=indices(headers)
    return [k for k in REQUIRED if k not in valid]
def active(v):
    value=str(v).strip().lower()
    return True if value in ("true","yes","1","active") else False if value in ("false","no","0","inactive") else None
def amount(v):
    cleaned=re.sub("[,₩$ ]","",str(v or ""))
    if not re.fullmatch(r"-?\d+(?:\.\d+)?",cleaned):return None
    val=float(cleaned)
    return val if val>=0 else None
def canonical_quote_id(value):
    """Validate the case-sensitive Quotation record ID and its optional checksum."""
    rid=str(value or "").strip()
    if not re.fullmatch(r"a0P[A-Za-z0-9]{12}(?:[A-Za-z0-9]{3})?",rid):
        return None
    stem=rid[:15]
    alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZ012345"
    suffix="".join(alphabet[sum(1<<j for j,ch in enumerate(stem[i:i+5])
                                if "A"<=ch<="Z")] for i in (0,5,10))
    canonical=stem+suffix
    return canonical if len(rid)==15 or rid==canonical else None

def main():
    s=css.authorize()
    rows=get(s,DST,"SFDC Quote Export","A1:O5000")
    if len(rows)<=1:
        rows=get(s,DST,"Quotation","A1:Z1000")
    if not rows:raise RuntimeError("SFDC_QUOTATION_SOURCE_NOT_FOUND")
    absent=missing(rows[0]);ensure(s,DST,"Automation Health")
    timestamp=dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST")
    if absent:
        put(s,DST,"Automation Health","A3",[["SFDC Quote",timestamp,"BLOCKED_EXPORT_MISSING_FIELDS",", ".join(absent)]])
        print("SFDC_ACTIVE_VALIDATION_BLOCKED missing="+",".join(absent)+" rows="+str(len(rows)-1))
        return
    fields=indices(rows[0])
    by_id=defaultdict(list)
    for row in rows[1:]:
        row=row+[""]*max(0,len(rows[0])-len(row))
        rid=str(row[fields["salesforce record id"]]).strip()
        key=canonical_quote_id(rid)
        if key is not None:by_id[key].append(row)
    approvals=get(s,DST,"Quote Approval Dedup","A1:K2000")
    if not approvals:raise RuntimeError("APPROVED_QUOTE_LIST_NOT_FOUND")
    output=[["Quote Status","Currency","Amount Native","Approved AND Active","Verified Amount KRW","Verified Amount kUSD"]]
    summary=defaultdict(lambda:{"count":0,"krw":0.0,"kusd":0.0})
    matched=0;ambiguous=0
    for r in approvals[1:]:
        rid=r[3] if len(r)>3 else ""
        matches=by_id.get(canonical_quote_id(rid),[])
        values=["UNKNOWN","","","UNVERIFIED","",""]
        if len(matches)>1:ambiguous+=1
        elif len(matches)==1:
            hit=matches[0];is_active=active(hit[fields["active"]])
            val=amount(hit[fields["amount"]]);curr=str(hit[fields["currency"]]).strip().upper()
            valid=(is_active is not None and val is not None and curr in ("KRW","USD") and bool(str(hit[fields["opportunity id"]]).strip()))
            if valid:
                matched+=1
                values=["ACTIVE" if is_active else "INACTIVE",curr,val,"YES" if is_active else "NO",val if is_active and curr=="KRW" else "",round(val/1000,4) if is_active and curr=="USD" else ""]
                if is_active:
                    period=r[5] if len(r)>5 else ""
                    summary[period]["count"]+=1
                    summary[period]["krw"]+=val if curr=="KRW" else 0
                    summary[period]["kusd"]+=val/1000 if curr=="USD" else 0
        output.append(values)
    # Append to generated quote table only; original approval and source fields stay intact.
    meta=css.api(s,"GET",base(DST)+"?fields=sheets.properties(title,sheetId,gridProperties)")
    prop=next((x["properties"] for x in meta.get("sheets",[]) if x["properties"]["title"]=="Quote Approval Dedup"),None)
    if not prop:raise RuntimeError("QUOTE_TAB_MISSING")
    if prop.get("gridProperties",{}).get("columnCount",0)<17:
        css.api(s,"POST",base(DST)+":batchUpdate",json={"requests":[{"updateSheetProperties":{"properties":{"sheetId":prop["sheetId"],"gridProperties":{"columnCount":17}},"fields":"gridProperties.columnCount"}}]})
    put(s,DST,"Quote Approval Dedup","L1",output)
    # Propagate verified quote attributes by the stable Salesforce Quote ID.
    # Unified backfill runs first; keep unverified relationships blank.
    master=[["Account ID","Account Name","Contact ID","Contact Name","Opportunity ID","Opportunity Name","Quote Record ID","AMEA Quotation ID","Quote Approval","Quote Active","Quote Amount","Currency","Relation Verification","Last Updated KST"]]
    for idx,r in enumerate(approvals[1:],1):
        rid=r[3] if len(r)>3 else ""
        matches=by_id.get(canonical_quote_id(rid),[])
        rec=["","","","","","","", "", "APPROVED","UNVERIFIED","","","QUOTE_ID_VERIFIED_RELATION_UNVERIFIED",r[0] if r else ""]
        rec[6]=rid
        rec[7]=r[1] if len(r)>1 else ""
        if len(matches)==1:
            hit=matches[0]
            flag=active(hit[fields["active"]])
            val=amount(hit[fields["amount"]])
            curr=str(hit[fields["currency"]]).strip().upper()
            opp=str(hit[fields["opportunity id"]]).strip()
            if flag is not None and val is not None and curr in ("USD","KRW") and opp:
                rec[4]=opp
                # Account / researcher attributes come only from the same Quote report record.
                if len(hit)>10:rec[0]=str(hit[10]).strip()
                if len(hit)>11:rec[1]=str(hit[11]).strip()
                if len(hit)>12:rec[2]=str(hit[12]).strip()
                if len(hit)>13:rec[3]=str(hit[13]).strip()
                if len(hit)>14:rec[5]=str(hit[14]).strip()
                rec[9]="ACTIVE" if flag else "INACTIVE"
                rec[10]=val
                rec[11]=curr
                rec[12]="QUOTE_ID_AND_OPPORTUNITY_ID_VERIFIED"
        master.append(rec)
    ensure(s,DST,"Sales Master")
    put(s,DST,"Sales Master","A1",master,"RAW")
    ensure(s,DST,"Weekly Performance")
    week_rows=[["Week Start","Week End","Approved Quotes","Approved and Active Quotes","Active KRW","Active kUSD","Invoices Issued","Invoice KRW","Data Quality"]]
    per_week=defaultdict(int)
    for r in approvals[1:]:
        period=r[5] if len(r)>5 else ""
        per_week[period]+=1
    for period,total in sorted(per_week.items(),reverse=True):
        parts=period.split(" ~ ")
        if len(parts)!=2:continue
        srow=summary.get(period,{"count":0,"krw":0.0,"kusd":0.0})
        week_rows.append([parts[0],parts[1],total,srow["count"],round(srow["krw"],2),round(srow["kusd"],4),"","","PARTIAL_SFDC_QUOTE_VERIFICATION" if matched<len(approvals)-1 else "VERIFIED"])
    put(s,DST,"Weekly Performance","A1",week_rows,"RAW")
    ensure(s,DST,"SFDC Import QC")
    put(s,DST,"SFDC Import QC","A3",[["SFDC Quote","SFDC Quote Export",timestamp,len(rows)-1,len(by_id),sum(len(v)-1 for v in by_id.values()),sum(not (r[fields["salesforce record id"]] if len(r)>fields["salesforce record id"] else "") for r in rows[1:]),"","PARTIAL" if matched<len(approvals)-1 else "PASS","Approved matched="+str(matched)+" ambiguous="+str(ambiguous)]],"RAW")
    # Weekly Overview has one writer (weekly_overview.py). Do not update its
    # header or O:Q projection from this legacy partial Quote validation.
    put(s,DST,"Automation Health","A3",[["SFDC Quote",timestamp,"VALIDATED_PARTIAL","matched="+str(matched)+" ambiguous="+str(ambiguous)+" source_rows="+str(len(rows)-1)]])
    print("SFDC_ACTIVE_VALIDATION_PASS matched="+str(matched)+" ambiguous="+str(ambiguous))
if __name__=="__main__":main()
