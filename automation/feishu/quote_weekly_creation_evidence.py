#!/usr/bin/env python3
"""Read-only Created Date comparison against receipt-verified detailed Quote Report.

Existing G:H source parity is a separate contract. Only exact immutable Quote
ID / unique QID bridges and consistent dates on every detail line contribute.
A missing report line never proves zero, missing approval, or inactive status.
"""
import datetime as dt
import json
import os
import re
import sys
import urllib.parse as up
from collections import Counter,defaultdict

import quote_weekly_source_parity as parity
from global_relationship_coverage import quote18,FORMATS
from sfdc_quote_report_bridge import (
    LINE_TAB,AUDIT_TAB,HEAD_TAB,verify_qq_process_report_audit,
    ReportSourceError,SHEET as REPORT_SHEET)

SPECS=((parity.WEEKLY,"H",8),(parity.APPROVALS,"F",6),
       (LINE_TAB,"Y",25),(AUDIT_TAB,"J",10),(HEAD_TAB,"O",15))
ID_STATES=(
    "ID_FORMAT_REVIEW","ID_ALIAS_OR_WEEK_CONFLICT","APPROVAL_DATE_REVIEW",
    "HEADER_ID_MISSING","HEADER_ID_OR_QID_AMBIGUOUS","APPROVAL_QID_CONFLICT",
    "DETAIL_ROWS_MISSING","DETAIL_DATE_MISSING_OR_INVALID","DETAIL_DATE_CONFLICT",
    "CREATED_AFTER_APPROVAL_OR_RECEIPT","SAME_WEEK_REPORT_DATE","EARLIER_WEEK_REPORT_DATE")
WEEK_STATES=("NO_APPROVAL_EVIDENCE","DETAIL_COVERAGE_INCOMPLETE",
             "H_SOURCE_MISSING","H_SOURCE_INVALID_OR_MISMATCH","H_REPORT_DATE_PARITY")
KNOWN=set(ID_STATES[-2:])
APPROVAL_DATE_REASONS=("APPROVAL_DATE_EMPTY","APPROVAL_DATE_NON_ISO_FORMAT",
    "APPROVAL_DATE_ISO_DATETIME_VARIANT","APPROVAL_DATE_INVALID",
    "APPROVAL_DATE_OUTSIDE_WEEK")


def approval_date_reason(value,first,last):
    """Classify without exposing date literals or relaxing the parser."""
    raw=txt(value)
    parsed=day(value,approval=True)
    if not raw:
        return "APPROVAL_DATE_EMPTY"
    if parsed is not None:
        return "" if first<=parsed<=last else "APPROVAL_DATE_OUTSIDE_WEEK"
    if re.fullmatch(r"[0-9]{1,2}/[0-9]{1,2}/[0-9]{2,4}(?:[ T].*)?",raw):
        return "APPROVAL_DATE_NON_ISO_FORMAT"
    if re.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}[ T]",raw):
        try:
            dt.datetime.fromisoformat(raw.removesuffix(" KST").replace("Z","+00:00"))
        except ValueError:
            return "APPROVAL_DATE_INVALID"
        return "APPROVAL_DATE_ISO_DATETIME_VARIANT"
    return "APPROVAL_DATE_INVALID"



class CreationAuditError(RuntimeError):
    pass


def fail(code):
    raise CreationAuditError(code)


def txt(v):
    return str(v if v is not None else "").strip()


def day(value,approval=False):
    s=txt(value)
    if approval:
        # The Approval KST ledger uses local ISO day or local datetime.
        # Do not silently reinterpret arbitrary timezone or locale formats.
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}:\d{2}(?: KST)?)?",s):
            return None
        try:
            if len(s)>10:
                return dt.datetime.fromisoformat(s.removesuffix(" KST")).date()
            return dt.date.fromisoformat(s)
        except ValueError:
            return None
    for fmt,pattern in (("%Y-%m-%d",r"\d{4}-\d{2}-\d{2}"),
                        ("%m/%d/%Y",r"\d{1,2}/\d{1,2}/\d{4}")):
        if re.fullmatch(pattern,s):
            try:return dt.datetime.strptime(s,fmt).date()
            except ValueError:return None
    return None


def rowdict(matrix,required):
    if (not matrix or not isinstance(matrix[0],list)
            or len(matrix[0])!=len(set(matrix[0])) or not set(required)<=set(matrix[0])):
        fail("CREATION_SOURCE_SCHEMA")
    headers=matrix[0]
    rows=[]
    for row in matrix[1:]:
        if not isinstance(row,list) or len(row)>len(headers):
            fail("CREATION_SOURCE_ROW_SHAPE")
        if any(txt(v) for v in row):
            rows.append(dict(zip(headers,row+[""]*(len(headers)-len(row)))))
    return rows,headers


def catalog(session):
    response=session.get("https://sheets.googleapis.com/v4/spreadsheets/"+parity.SHEET,
        params={"fields":"spreadsheetId,sheets(properties(title,sheetId,gridProperties))"},timeout=45)
    if not response.ok:
        fail("CREATION_CATALOG_HTTP_"+str(response.status_code))
    body=response.json()
    if not isinstance(body,dict) or body.get("spreadsheetId")!=parity.SHEET or parity.SHEET!=REPORT_SHEET:
        fail("CREATION_SOURCE_BOOK")
    wanted={tab:width for tab,_,width in SPECS}
    found={}
    for sheet in body.get("sheets",[]):
        prop=sheet.get("properties",{})
        tab=prop.get("title")
        if tab not in wanted:continue
        grid=prop.get("gridProperties",{})
        sid,n,w=prop.get("sheetId"),grid.get("rowCount"),grid.get("columnCount")
        if (tab in found or type(sid) is not int or sid<0 or type(n) is not int
                or not 1<=n<=10000 or type(w) is not int or w<wanted[tab]):
            fail("CREATION_GRID_BOUND")
        found[tab]=(sid,n,w)
    if set(found)!=set(wanted) or len({v[0] for v in found.values()})!=len(wanted):
        fail("CREATION_GRID_IDENTITY")
    return found


def observe(session):
    before=catalog(session)
    ranges=["'"+tab+"'!A1:"+col+str(before[tab][1]) for tab,col,_ in SPECS]
    query=up.urlencode([("ranges",r) for r in ranges]+
                       [("majorDimension","ROWS"),("valueRenderOption","FORMATTED_VALUE")])
    response=session.get("https://sheets.googleapis.com/v4/spreadsheets/"+parity.SHEET+
                         "/values:batchGet?"+query,timeout=90)
    if not response.ok:
        fail("CREATION_VALUES_HTTP_"+str(response.status_code))
    body=response.json()
    if not isinstance(body,dict) or body.get("spreadsheetId")!=parity.SHEET:
        fail("CREATION_BATCH_BOOK")
    values=body.get("valueRanges")
    if not isinstance(values,list) or len(values)!=len(SPECS):
        fail("CREATION_BATCH_INCOMPLETE")
    result=[]
    for item,(tab,col,width) in zip(values,SPECS):
        if not isinstance(item,dict) or item.get("majorDimension")!="ROWS":
            fail("CREATION_BATCH_RANGE")
        title,sep,address=txt(item.get("range")).rpartition("!")
        if (not sep or title not in (tab,"'"+tab+"'")
                or address!="A1:"+col+str(before[tab][1])):
            fail("CREATION_BATCH_RANGE")
        rows=item.get("values",[])
        if (not isinstance(rows,list) or len(rows)>before[tab][1]
                or any(not isinstance(r,list) or len(r)>width for r in rows)):
            fail("CREATION_BATCH_ROWS")
        result.append(rows)
    if catalog(session)!=before:
        fail("CREATION_GRID_CHANGED")
    return before,result


def summarize(weekly,approvals,detail,audit,headers):
    coverage=parity.audit(weekly,approvals)
    if coverage["source_conflicts"]:
        fail("CREATION_G_PARITY_HOLD")
    detail_rows,detail_head=rowdict(detail,("SFDC Quotation ID","Created Date"))
    proof=verify_qq_process_report_audit((detail_rows,detail_head),
        rowdict(audit,("Entity","Source Received KST","Content SHA256")))
    receipt=day(proof["received_kst"],approval=True)
    if receipt is None:
        fail("CREATION_RECEIPT_DATE")
    head_rows,_=rowdict(headers,("AMEA Quotation ID","Salesforce Record ID"))
    h_obj,h_qid=defaultdict(list),defaultdict(list)
    for row in head_rows:
        obj=quote18(txt(row["Salesforce Record ID"]))
        qid=txt(row["AMEA Quotation ID"])
        if obj:h_obj[obj].append(row)
        if re.fullmatch(FORMATS["QID"],qid):h_qid[qid].append(row)
    details=defaultdict(list)
    for row in detail_rows:
        details[txt(row["SFDC Quotation ID"])].append(day(row["Created Date"]))

    # Keep parity's exact raw-ID/week denominator. An alias or cross-week
    # collision is held instead of silently merging or counting it twice.
    groups=defaultdict(list)
    aliases=defaultdict(set)
    for row in approvals[1:]:
        start=parity.WEEK_STATUS.fullmatch(txt(row[5])).group(1)
        raw=txt(row[3])
        groups[(start,raw)].append(row)
        obj=quote18(raw)
        if obj:aliases[obj].add((start,raw))
    if len(groups)!=coverage["immutable_approval_sum"]:
        fail("CREATION_APPROVAL_DENOMINATOR")

    by_week=defaultdict(Counter)
    states=Counter()
    date_reasons=Counter()
    primary_date_reasons=Counter()
    for (start,raw),rows in groups.items():
        first=dt.date.fromisoformat(start)
        last=first+dt.timedelta(days=6)
        obj=quote18(raw)
        dates=[day(row[0],approval=True) for row in rows]
        if not obj:
            state="ID_FORMAT_REVIEW"
        elif len(aliases[obj])!=1:
            state="ID_ALIAS_OR_WEEK_CONFLICT"
        elif any(d is None or not first<=d<=last for d in dates):
            state="APPROVAL_DATE_REVIEW"
            reasons={approval_date_reason(row[0],first,last) for row in rows}-{""}
            if not reasons or reasons-set(APPROVAL_DATE_REASONS):
                fail("CREATION_DATE_REASON_PARTITION")
            date_reasons.update(reasons)
            primary_date_reasons[next(k for k in APPROVAL_DATE_REASONS if k in reasons)]+=1
        elif not h_obj[obj]:
            state="HEADER_ID_MISSING"
        elif len(h_obj[obj])!=1:
            state="HEADER_ID_OR_QID_AMBIGUOUS"
        else:
            header=h_obj[obj][0]
            qid=txt(header["AMEA Quotation ID"])
            # The report header uses a historically mislabeled QID column.
            # No join from AMEA project ID, name, or QID-embedded date.
            if len(h_qid[qid])!=1 or h_qid[qid][0] is not header:
                state="HEADER_ID_OR_QID_AMBIGUOUS"
            elif any(txt(r[i]).startswith("QID-") and txt(r[i])!=qid
                     for r in rows for i in (1,2)):
                state="APPROVAL_QID_CONFLICT"
            elif not details[qid]:
                state="DETAIL_ROWS_MISSING"
            elif None in details[qid]:
                state="DETAIL_DATE_MISSING_OR_INVALID"
            elif len(set(details[qid]))!=1:
                state="DETAIL_DATE_CONFLICT"
            else:
                created=details[qid][0]
                if created>min(dates) or created>receipt:
                    state="CREATED_AFTER_APPROVAL_OR_RECEIPT"
                elif first<=created<=last:
                    state="SAME_WEEK_REPORT_DATE"
                else:
                    state="EARLIER_WEEK_REPORT_DATE"
        states[state]+=1
        by_week[start][state]+=1
    if sum(states.values())!=len(groups):
        fail("CREATION_ID_PARTITION")
    if (sum(primary_date_reasons.values())!=states["APPROVAL_DATE_REVIEW"]
            or any(primary_date_reasons[k]>date_reasons[k] or
                   date_reasons[k]>states["APPROVAL_DATE_REVIEW"] for k in APPROVAL_DATE_REASONS)):
        fail("CREATION_DATE_REASON_PARTITION")

    week_rows={txt(r[0]):r for r in weekly[1:] if r and txt(r[0])}
    weeks=Counter()
    mismatch_weeks=[]
    matched_approved=matched_same_week=0
    for w in coverage["weeks"]:
        key=w["week_start"]
        counter=by_week[key]
        n=w["observed_immutable_approval_ids"]
        if sum(counter.values())!=n:fail("CREATION_WEEK_PARTITION")
        same=counter["SAME_WEEK_REPORT_DATE"]
        known=sum(counter[k] for k in KNOWN)
        raw_h=txt(week_rows[key][7] if len(week_rows[key])>7 else "")
        if not n:
            status="NO_APPROVAL_EVIDENCE"
        elif known!=n:
            status="DETAIL_COVERAGE_INCOMPLETE"
        elif not raw_h:
            status="H_SOURCE_MISSING"
        elif not parity.COUNT.fullmatch(raw_h) or int(raw_h)!=same:
            status="H_SOURCE_INVALID_OR_MISMATCH"
            source_h=int(raw_h) if parity.COUNT.fullmatch(raw_h) else None
            mismatch_weeks.append({"week_start":key,"week_end":w["week_end"],
                                   "approved_members":n,"report_same_week":same,
                                   "source_h":source_h,
                                   "delta_report_minus_h":same-source_h if source_h is not None else None})
        else:
            status="H_REPORT_DATE_PARITY"
            matched_approved+=n
            matched_same_week+=same
        weeks[status]+=1
    if sum(weeks.values())!=coverage["weekly_source_rows"]:
        fail("CREATION_WEEK_TOTAL")
    return {"approval_observations":len(groups),"weekly_rows":coverage["weekly_source_rows"],
            "detail_rows":len(detail_rows),"detail_qids":len(details),"header_rows":len(head_rows),
            "report_hash_verified":True,"report_receipt_timestamp_verified":True,
            "approval_states":{k:states[k] for k in ID_STATES},
            "week_states":{k:weeks[k] for k in WEEK_STATES},
            "approval_date_reasons":{k:date_reasons[k] for k in APPROVAL_DATE_REASONS},
            "approval_date_primary_reasons":{k:primary_date_reasons[k] for k in APPROVAL_DATE_REASONS},
            "complete_mismatch_weeks":mismatch_weeks,
            "full_parity_approved_members":matched_approved,
            "full_parity_same_week_members":matched_same_week,
            "report_date_semantics":"CREATED_DATE_IN_QUOTATION_DETAIL_REPORT",
            "live_sfdc_created_date_verified":False,"approval_completeness_proved":False,
            "source_writes":0,"target_writes":0,"atomic_snapshot_proved":False}


def run(session):
    first=observe(session)
    result=summarize(*first[1])
    if first!=observe(session):
        fail("CREATION_REPEATED_SNAPSHOT_CHANGED")
    result["repeated_snapshots_equal"]=True
    return result


def main():
    creds=parity.service_account.Credentials.from_service_account_info(
        json.loads(os.environ["GCP_SERVICE_ACCOUNT_JSON"]),
        scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
    result=run(parity.AuthorizedSession(creds))
    fixed=(("approval_observations",result["approval_observations"]),
           ("weekly_rows",result["weekly_rows"]),("detail_rows",result["detail_rows"]),
           ("detail_qids",result["detail_qids"]),("header_rows",result["header_rows"]))
    print("QUOTE_CREATED_DETAIL_POPULATION_V1 "+" ".join(f"{k}={v}" for k,v in fixed)
          +" report_hash_verified=true repeated_snapshots_equal=true source_writes=0 target_writes=0",flush=True)
    for tag,key in (("QUOTE_CREATED_DETAIL_ID_STATES_V1","approval_states"),
                    ("QUOTE_CREATED_DETAIL_WEEK_STATES_V1","week_states")):
        print(tag+" "+" ".join(f"{k}={v}" for k,v in result[key].items()),flush=True)
    print("QUOTE_CREATED_DETAIL_MATCH_V1 full_parity_approved_members="
          +str(result["full_parity_approved_members"])+" full_parity_same_week_members="
          +str(result["full_parity_same_week_members"])
          +" live_sfdc_created_date_verified=false approval_completeness_proved=false",flush=True)
    for tag,key in (("QUOTE_CREATED_DETAIL_APPROVAL_DATE_REASONS_V1","approval_date_reasons"),
                    ("QUOTE_CREATED_DETAIL_APPROVAL_DATE_PRIMARY_V1","approval_date_primary_reasons")):
        print(tag+" "+" ".join(f"{k}={v}" for k,v in result[key].items()),flush=True)
    # Bounded individual aggregate lines. No customer identifiers, raw dates
    # outside known week boundaries or source record values in logs.
    mismatches=result["complete_mismatch_weeks"]
    if len(mismatches)!=result["week_states"]["H_SOURCE_INVALID_OR_MISMATCH"]:
        fail("CREATION_MISMATCH_PARTITION")
    for row in mismatches[:100]:
        print("QUOTE_CREATED_DETAIL_MISMATCH_WEEK_V1 "+" ".join(
            f"{k}={v if v is not None else 'INVALID'}" for k,v in row.items()),flush=True)
    if len(mismatches)>100:
        print("QUOTE_CREATED_DETAIL_MISMATCH_TRUNCATED_V1 omitted="+str(len(mismatches)-100),flush=True)
    if mismatches:
        fail("CREATION_COMPLETE_WEEK_H_MISMATCH")


if __name__=="__main__":
    try:main()
    except Exception as exc:
        reason=txt(exc)
        if not (isinstance(exc,(CreationAuditError,ReportSourceError)) and re.fullmatch(r"[A-Z0-9_]{5,100}",reason)):
            reason="CREATION_AUDIT_UNAVAILABLE"
        print("QUOTE_CREATED_DETAIL_HOLD_V1 code="+reason+" type="+type(exc).__name__
              +" source_writes=0 target_writes=0",file=sys.stderr,flush=True)
        sys.exit(2)
