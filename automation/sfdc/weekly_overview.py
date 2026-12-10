#!/usr/bin/env python3
"""Weekly operational rollup, anchored to existing CSS Quotation Weekly Summary (Fri-Thu)."""
import collections
import datetime as dt
import json
import re
import urllib.parse
from followup_stage1 import auth,call,SOURCE_ID,OUTPUT_ID
from opportunity_quote_mirror import range_data
from approved_active_quote import RATE
from weekly_quote_counts import (quote_counts,prepare_weekly_publish,verify_weekly_readback,
    preserve_held_active_projection)

TAB="SFDC Weekly Overview"
HEAD=["week_start","week_end","weekly_basis","opportunity_created","opportunity_closed_target","opportunity_closed_won_target","quotation_approvals","approvals_created_in_week","approval_invoice_count","realized_invoice_amount_krw","active_quote_count","quote_active_unknown","source","data_quality","approved_active_count","approved_active_krw","approved_active_k_usd","approved_active_status","krw_per_usd"]
KST=dt.timezone(dt.timedelta(hours=9))
def get(row,i):
    return str(row[i]).strip() if i is not None and i<len(row) and row[i] is not None else ""
def index(header,key):
    try:return header.index(key)
    except ValueError:return None
def parse_date(x):
    x=str(x or "").strip()
    if not x:return None
    for fmt in ("%Y-%m-%d","%m/%d/%Y","%-m/%-d/%Y","%m/%d/%y"):
        try:return dt.datetime.strptime(x[:10],fmt).date()
        except ValueError:pass
    for fmt in ("%Y-%m-%dT%H:%M:%S","%Y-%m-%d %H:%M:%S"):
        try:return dt.datetime.strptime(x[:19],fmt).date()
        except ValueError:pass
    return None
def numeric(x):
    try:return int(float(str(x or "0").replace(",","")))
    except ValueError:return 0
def week_start(day):
    return day-dt.timedelta(days=(day.weekday()-4)%7)
def main():
    sess=auth()
    op=range_data(sess,OUTPUT_ID,"SFDC Opportunity Raw",2000)
    css=range_data(sess,SOURCE_ID,"Quotation Weekly Summary",2000)
    audits=range_data(sess,OUTPUT_ID,"SFDC Quote Link Audit",40)
    approvals=range_data(sess,SOURCE_ID,"Quotation Approval List",2000)
    auto_approvals=range_data(sess,SOURCE_ID,"Quotation Approval Auto",2000)
    invoices=range_data(sess,SOURCE_ID,"CSS Tax Invoice List",2000)
    dedup=range_data(sess,OUTPUT_ID,"Quote Approval Dedup",2000)
    # The legacy Quotation mirror is Opportunity-shaped; the existing Quote
    # Export is USD-converted, not a verified native-KRW Quote snapshot.
    # Do not certify Active amounts until the native source contract is reviewed.
    # Prior O:Q are retained by exact week and marked HOLD, not verified.
    approved_values,approved_state={},"ACTIVE_QUOTE_NATIVE_SOURCE_HOLD"
    if not op or not css:raise RuntimeError("Required weekly source missing")
    oh=op[0]; ch=css[0]
    if not {"week_start","week_end","quotation_count"}.issubset(set(ch)):
        raise RuntimeError("CSS weekly source schema incompatible")
    created,closed,won=collections.Counter(),collections.Counter(),collections.Counter()
    for row in op[1:]:
        d=parse_date(get(row,index(oh,"Created Date")))
        if d:created[week_start(d)]+=1
        close=parse_date(get(row,index(oh,"Close Date")))
        if close:
            wk=week_start(close)
            closed[wk]+=1
            if get(row,index(oh,"Stage")).strip().lower()=="closed won":won[wk]+=1
    all_week={}
    for row in css[1:]:
        begin=parse_date(get(row,index(ch,"week_start")))
        end=parse_date(get(row,index(ch,"week_end")))
        if not begin or end!=begin+dt.timedelta(days=6):continue
        all_week[begin]=row
    # Stable-ID quote approvals and issued invoices are authoritative for all
    # Fri–Thu weeks, including weeks absent from legacy CSS weekly summaries.
    quote_by_week=quote_counts(dedup, approvals, auto_approvals, parse_date)
    invoice_by_week=collections.defaultdict(dict)
    if invoices and {"issued_at","invoice_number","amount_krw"}.issubset(set(invoices[0])):
        ih=invoices[0]
        for entry in invoices[1:]:
            issued=parse_date(get(entry,index(ih,"issued_at")))
            number=get(entry,index(ih,"invoice_number"))
            if issued and number:
                invoice_by_week[week_start(issued)].setdefault(number,entry)
    today=dt.datetime.now(KST).date()
    current=week_start(today)
    keys=sorted(set(created)|set(closed)|set(all_week)|set(quote_by_week)|set(invoice_by_week)|{current},reverse=True)
    def current_items(source,date_col,key_cols):
        if not source or any(k not in source[0] for k in [date_col]+key_cols):return None
        header=source[0]
        found={}
        for entry in source[1:]:
            day=parse_date(get(entry,index(header,date_col)))
            if day is None or not current<=day<=today:continue
            key=tuple(get(entry,index(header,k)) for k in key_cols)
            if all(key):found.setdefault(key,entry)
        return list(found.values())
    invoice_items=current_items(invoices,"issued_at",["invoice_number"])
    def invoice_amount(x):
        m=re.search(r"-?\d+(?:\.\d+)?",str(x or "").replace(",",""))
        return int(float(m.group())) if m else 0
    result=[HEAD]
    for wk in keys:
        w=all_week.get(wk,[])
        value=lambda key:get(w,index(ch,key))
        is_current=wk==current and today<=wk+dt.timedelta(days=6)
        # An absent approval week is UNKNOWN, never an inferred zero or legacy total.
        acount,created_count=quote_by_week.get(wk,("",""))
        icount=numeric(value("realized_invoice_count")) if w else ""
        iamount=value("realized_amount_krw") if w else ""
        if is_current and invoice_items is not None:
            icount=len(invoice_items)
            iamount=sum(invoice_amount(get(x,index(invoices[0],"amount_krw"))) for x in invoice_items)
        if wk in invoice_by_week:
            icount=len(invoice_by_week[wk])
            iamount=sum(invoice_amount(get(x,index(invoices[0],"amount_krw"))) for x in invoice_by_week[wk].values())
        result.append([wk.isoformat(),(wk+dt.timedelta(days=6)).isoformat(),"FRI_THU_IN_PROGRESS" if is_current else "FRI_THU_CSS_EXISTING",
            created[wk],closed[wk],won[wk],
            acount,created_count,icount,iamount,
            "", "", "SFDC_Auto Oppo list + CSS Quotation Weekly Summary",
            "IN PROGRESS: event-level CSS approvals and tax invoices (deduplicated); SFDC snapshot may be stale; Active unverified" if is_current else "Quote Active not in snapshot; invoice realized from CSS source; Close Date is target, not actual close",
            approved_values[wk][0] if approved_state=="VERIFIED" and wk in approved_values else "",
            approved_values[wk][1] if approved_state=="VERIFIED" and wk in approved_values else "",
            approved_values[wk][2] if approved_state=="VERIFIED" and wk in approved_values else "",
            approved_state,RATE])
    audit={get(r,0):get(r,1) for r in audits[1:] if len(r)>1}
    # Do not spread global Active status across weeks: Quote's date and status are not both known.
    root="https://sheets.googleapis.com/v4/spreadsheets/"+OUTPUT_ID
    meta=call(sess,"GET",root+"?fields=sheets.properties",stage="weekly_metadata")
    grid=next((x["properties"].get("gridProperties",{}) for x in meta["sheets"]
               if x["properties"]["title"]==TAB),None)
    if grid is None:raise RuntimeError("WEEKLY_PUBLISH_TARGET_MISSING")
    def target(span):
        return root+"/values/"+urllib.parse.quote("'"+TAB+"'!"+span,safe="")
    def read_target():
        return call(sess,"GET",target("A:S")+"?valueRenderOption=UNFORMATTED_VALUE",
                    stage="weekly_prepost_read").get("values",[])
    # The write reorders the owned A:S rows by week. Refuse to detach any
    # additional manual columns from their original row keys.
    def column_name(n):
        name=""
        while n:
            n,mod=divmod(n-1,26)
            name=chr(65+mod)+name
        return name
    columns=grid.get("columnCount",0)
    if type(columns) is not int or not 19<=columns<=100:
        raise RuntimeError("WEEKLY_PUBLISH_COLUMN_SCOPE_HOLD")
    def read_extra():
        if columns==19:
            return []
        return call(sess,"GET",target("T:"+column_name(columns))+"?valueRenderOption=FORMULA",
                    stage="weekly_extra_column_preflight").get("values",[])
    def check_extra():
        if any(cell not in ("",None) for r in read_extra() for cell in r):
            raise RuntimeError("WEEKLY_PUBLISH_EXTRA_COLUMNS_HOLD")
    check_extra()
    old=read_target()
    formulas=call(sess,"GET",target("A:S")+"?valueRenderOption=FORMULA",
                  stage="weekly_formula_preflight").get("values",[])
    result=preserve_held_active_projection(old,result,HEAD,formulas)
    prepare_weekly_publish(old,result,HEAD,(grid.get("rowCount",0),grid.get("columnCount",0)),
                           allow_held_active=True)
    if read_target()!=old:
        raise RuntimeError("WEEKLY_PUBLISH_TARGET_CHANGED")
    check_extra()
    # Never clear the tab. One scoped RAW PUT; followup_stage1.call never retries writes.
    call(sess,"PUT",target("A1:S"+str(len(result)))+"?valueInputOption=RAW",
         json={"majorDimension":"ROWS","values":result},stage="weekly_scoped_publish")
    verify_weekly_readback(read_target(),result,len(HEAD))
    print("WEEKLY_OVERVIEW_READBACK_PASS rows="+str(len(result)-1)
          +" active_state="+approved_state
          +" retained_active_cells="+str(sum(x not in ("",None) for r in result[1:] for x in r[14:17])),
          flush=True)
    print(json.dumps({"weeks":len(result)-1,"opportunity_rows":len(op)-1,
        "quotation_active_unknown_global":audit.get("unknown_status","UNAVAILABLE"),
        "latest_week":str(keys[0]) if keys else None}))
if __name__=="__main__":main()
