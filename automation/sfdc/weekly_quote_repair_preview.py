#!/usr/bin/env python3
"""Read-only scoped G:H repair plan; no writer, approvals, or raw artifact."""
import datetime as dt
import json
import os
import urllib.parse
from pathlib import Path

from weekly_quote_counts import quote_counts,plan_gh_repair

SRC=os.getenv("CSS_SHEET_ID","1753nq7_zX-6ae7srmJryHrFECEG5L9Mjf7JvjrbFxVY")
DST=os.getenv("SFDC_UNIFIED_SHEET_ID","1Fo0Tc6PQ3Ek0-33lmegScM_z8ST-ShUYQ0K3kD4PqnI")

def parse_date(value):
    for fmt in ("%Y-%m-%d","%m/%d/%Y","%m/%d/%y"):
        try:return dt.datetime.strptime(value[:10],fmt).date()
        except ValueError:pass
    return None

def observe(session):
    def get(url,params):
        r=session.get(url,params=params,timeout=45)
        if not r.ok:raise RuntimeError("WEEKLY_REPAIR_GET_HTTP_"+str(r.status_code))
        return r.json()
    bases={b:"https://sheets.googleapis.com/v4/spreadsheets/"+b for b in (SRC,DST)}
    meta={b:get(url,{"fields":"sheets.properties(title,sheetId,gridProperties)"}) for b,url in bases.items()}
    def read(book,tab,cols,mode):
        props=next((s["properties"] for s in meta[book]["sheets"]
                    if s["properties"]["title"]==tab),None)
        if not props:raise RuntimeError("WEEKLY_REPAIR_TAB")
        grid=props["gridProperties"]
        if not 1<=grid["rowCount"]<=5000:raise RuntimeError("WEEKLY_REPAIR_EXTENT")
        span="'"+tab+"'!A1:"+cols+str(grid["rowCount"])
        return get(bases[book]+"/values/"+urllib.parse.quote(span,safe=""),
                   {"valueRenderOption":mode}).get("values",[])
    return (read(DST,"SFDC Weekly Overview","Z","FORMULA"),
            read(DST,"SFDC Weekly Overview","Z","UNFORMATTED_VALUE"),
            read(DST,"Quote Approval Dedup","F","FORMATTED_VALUE"),
            read(SRC,"Quotation Approval List","I","FORMATTED_VALUE"),
            read(SRC,"Quotation Approval Auto","F","FORMATTED_VALUE"))

def main():
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
    creds=service_account.Credentials.from_service_account_info(
        json.loads(os.environ["GCP_SERVICE_ACCOUNT_JSON"]),
        scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
    session=AuthorizedSession(creds)
    first=observe(session)
    formulas,values,dedup,legacy,auto=first
    counts=quote_counts(dedup,legacy,auto,parse_date)
    changes,summary=plan_gh_repair(formulas,values,counts)
    if first!=observe(session):raise RuntimeError("WEEKLY_REPAIR_SNAPSHOT_CHANGED")
    summary.update(status="PREVIEW_READY_NOT_APPLIED",scope="G:H",
                   proposed_cells=len(changes),other_proposed_cells=0,
                   source_writes=0,target_writes=0,approval_required=True,
                   apply_implemented=False,repeated_snapshots_equal=True,
                   atomic_snapshot_proved=False)
    Path("weekly-quote-repair-preview.json").write_text(
        json.dumps(summary,sort_keys=True),encoding="utf-8")
    print("WEEKLY_QUOTE_REPAIR_PREVIEW="+json.dumps(summary,sort_keys=True),flush=True)

if __name__=="__main__":
    try:main()
    except Exception as exc:
        # No raw response, credentials, or customer data in failure logs.
        print("WEEKLY_QUOTE_REPAIR_HOLD="+type(exc).__name__,flush=True)
        raise SystemExit(1) from None
