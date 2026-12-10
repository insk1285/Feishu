#!/usr/bin/env python3
"""Focused, read-only evidence audit: current active projects, exact H-X and TAT.

No business writes, no public project IDs or dates, no inferred link/owner.
A parent's forecast is the max of all exact currently observed child forecasts.
A missing/blocked child or unverified chain withholds the parent's forecast.
This is observed coverage, not proof that every real child exists in sources.
"""
from collections import Counter, defaultdict
import datetime as dt
import json
import os
import re
import sys
import urllib.parse

import project_health_check as h
import online_project_tat_forecast as t

SCHEMAS={name:h.SCHEMAS[name] for name in (h.BOARD,h.REGISTRY,h.LINKS)}
SCHEMAS[h.BOARD]=("Source Key","AMEA",h.COVERAGE,"Workflow Lane","Current Stage","Progress Phase","PM Risk","PM Issue")
PHASES={"01 계약/SIF","02 샘플/QC","03 라이브러리","04 시퀀싱","05 데이터/리포트"}
RISKS={"HIGH","MEDIUM","UNKNOWN","MONITOR","CLOSED"}
ISSUES={"ABNORMAL","SAMPLE_RESEND","SAMPLE_QC_FAILED","LIB_QC_FAILED","QC_FAILED",
        "START_FEEDBACK","BI_FORM_FEEDBACK","PO_PAYMENT_WAIT","ADD_SEQ","SIF_EVIDENCE_REVIEW",
        "PREPAYMENT_START_REVIEW","PREPAYMENT_PAYMENT_REVIEW","SIF_APPROVED_START_FOLLOWUP",
        "SUBPROJECT_COMPLETION_REVIEW","QUOTE_LINK_REVIEW","PHASE_UNVERIFIED","STAGE_MONITOR"}
MAX_SNAPSHOT_AGE=dt.timedelta(hours=48)

def tat_index(grid,now):
    if not grid or grid[0]!=t.HEAD or len(grid)>=t.CAPACITY:
        raise h.HealthError("ACTIVE_TAT_HEADER_OR_CAPACITY")
    rows=defaultdict(list)
    stamps=set()
    for raw in grid[1:]:
        if len(raw)!=len(t.HEAD):
            raise h.HealthError("ACTIVE_TAT_ROW_SCHEMA")
        row=dict(zip(t.HEAD,raw))
        try:
            stamp=dt.datetime.strptime(str(row["Snapshot KST"]),"%Y-%m-%d %H:%M:%S").replace(tzinfo=h.KST)
        except (ValueError,TypeError):
            raise h.HealthError("ACTIVE_TAT_SNAPSHOT_FORMAT")
        stamps.add(stamp)
        x=str(row["Sub-Project Number"]).strip()
        if h.X_RE.fullmatch(x):
            rows[x].append(row)
    if len(stamps)!=1:
        raise h.HealthError("ACTIVE_TAT_MIXED_OR_EMPTY_SNAPSHOT")
    stamp=next(iter(stamps))
    age=now-stamp
    return rows,("FRESH_GENERATED_SNAPSHOT" if dt.timedelta(0)<=age<=MAX_SNAPSHOT_AGE else "STALE_OR_FUTURE_SNAPSHOT"),stamp.date()

def child_forecast(row,h_contract,now,snapshot_date):
    if str(row["Contract Number"]).strip()!=h_contract:
        return "H_CONTRACT_MISMATCH",None
    state=str(row["Project Status"]).strip()
    if state.casefold() in t.BLOCKED_CASEFOLD or str(row["TAT Basis"]).startswith("BLOCKED_"):
        return "BLOCKED",None
    canonical=t.STAGES_CASEFOLD.get(state.casefold())
    if canonical in ("Project Completed","Waiting for Settlement","Settled"):
        if row["Forecast Category"]=="COMPLETED":
            return "COMPLETED_STATUS_ONLY",None
        return "CATEGORY_MISMATCH",None
    if canonical is None or row["Forecast Category"]!="FORECAST":
        return "UNMAPPED_OR_EXCLUDED",None
    expected=t.plan({"Project Status":state,"Remaining Lead Time-Calendar Days":row["Source Remaining TAT Days"]},snapshot_date)
    basis=str(row["TAT Basis"])
    try:date=dt.date.fromisoformat(str(row["Forecast Completion Date"]))
    except (ValueError,TypeError):return "DATE_UNVERIFIED",None
    if basis not in {"SOURCE_REMAINING_TAT","STAGE_ESTIMATE"} or expected[2]!=basis or expected[1]!=date:
        return "DATE_OR_BASIS_MISMATCH",None
    return ("SOURCE_TAT" if basis=="SOURCE_REMAINING_TAT" else "STAGE_ESTIMATE"),date

def assess(tables,grid,now):
    boards=h.index(tables[h.BOARD],"Source Key")
    pids={}
    for key,row in boards.items():
        pid=h.get(row,"AMEA")
        if not h.AMEA_RE.fullmatch(pid) or key!="PROJECT:"+pid or pid in pids:
            raise h.HealthError("ACTIVE_TAT_BOARD_IDENTITY")
        pids[pid]=row
    regs=h.index(h.current(h.index(tables[h.REGISTRY],"Source Key").values()),"X Project")
    links=list(h.current(h.index(tables[h.LINKS],"Source Key").values()))
    if any(not h.X_RE.fullmatch(x) or h.get(r,"Source Key")!="X:"+x for x,r in regs.items()):
        raise h.HealthError("ACTIVE_TAT_REGISTRY_IDENTITY")
    lineage=h.LineageEvidence(regs,links)
    tat,status,stamp_date=tat_index(grid,now)
    counts={k:Counter() for k in ("coverage","phase","risk","issue","x_chain","sam_chain",
                                  "forecast_readiness","child_evidence","forecast_horizon")}
    active=0
    for pid,b in sorted(pids.items()):
        if h.get(b,"Workflow Lane")!="PRODUCTION_ACTIVE":continue
        active+=1
        cov=h.safe_code(h.get(b,h.COVERAGE),{h.CURRENT,"CARRYOVER_REVIEW"})
        counts["coverage"][cov]+=1
        counts["phase"][h.safe_code(h.get(b,"Progress Phase"),PHASES)]+=1
        counts["risk"][h.safe_code(h.get(b,"PM Risk"),RISKS)]+=1
        counts["issue"][h.safe_code(h.get(b,"PM Issue"),ISSUES)]+=1
        chain=lineage.check(pid)
        counts["x_chain"][chain["x_state"]]+=1
        counts["sam_chain"][chain["sam_state"]]+=1
        if cov!=h.CURRENT:
            ready="SOURCE_COVERAGE_REVIEW"
        elif chain["x_state"]!="EXACT_OBSERVED_CHAIN":
            ready="CHAIN_REVIEW"
        elif status!="FRESH_GENERATED_SNAPSHOT":
            ready="TAT_SNAPSHOT_REVIEW"
        elif h.get(b,"Current Stage").casefold() in t.BLOCKED_CASEFOLD:
            ready="BOARD_BLOCKED"
        else:
            dates=[]
            child=[]
            for x in sorted(chain["exact_x"]):
                candidates=tat.get(x,[])
                if len(candidates)!=1:
                    label,date=("TAT_MISSING" if not candidates else "TAT_DUPLICATE"),None
                else:
                    label,date=child_forecast(candidates[0],h.get(regs[x],"H Contract"),now,stamp_date)
                counts["child_evidence"][label]+=1
                child.append(label)
                if date is not None:dates.append(date)
            allowed={"SOURCE_TAT","STAGE_ESTIMATE","COMPLETED_STATUS_ONLY"}
            if any(c not in allowed for c in child):
                ready="CHILD_EVIDENCE_REVIEW"
            elif not dates:
                ready="ALL_CHILD_COMPLETED_STATUS_REVIEW"
            else:
                ready="STAGE_ESTIMATE_PARENT" if "STAGE_ESTIMATE" in child else "SOURCE_TAT_PARENT"
                days=(max(dates)-now.date()).days
                counts["forecast_horizon"]["DATE_ELAPSED_RECHECK" if days<0 else "DAYS_0_7" if days<=7 else "DAYS_8_14" if days<=14 else "DAYS_15_PLUS"]+=1
        counts["forecast_readiness"][ready]+=1
    if not active or any(sum(counts[k].values())!=active for k in
                         ("coverage","phase","risk","issue","x_chain","sam_chain","forecast_readiness")):
        raise h.HealthError("ACTIVE_TAT_PARTITION_FAILED")
    return {"active_projects":active,"tat_snapshot_state":status,
            "counts":{k:dict(sorted(v.items())) for k,v in counts.items()},
            "business_writes":0,"source_freshness_certified":0,"forecast_is_commitment":0}

def read_tat():
    from project_status_sync import api
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
    creds=service_account.Credentials.from_service_account_info(
        json.loads(os.environ["GCP_SERVICE_ACCOUNT_JSON"]),
        scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
    session=AuthorizedSession(creds)
    path="/values/"+urllib.parse.quote("'"+t.DEST+"'!A1:S"+str(t.CAPACITY),safe="")+"?valueRenderOption=UNFORMATTED_VALUE"
    raw=api(session,"GET",path)
    if str(raw.get("range","")).split("!",1)[0].strip("'")!=t.DEST:
        raise h.HealthError("ACTIVE_TAT_TAB_IDENTITY")
    return t.normalized_grid(raw.get("values",[]),len(t.HEAD))

def main():
    from qq_mail_ingest import auth,api
    if os.environ.get("FEISHU_BASE_APP_TOKEN")!=h.BASE:
        raise h.HealthError("ACTIVE_TAT_WRONG_BASE")
    token,root=auth()
    tables=h.read_tables(api,token,root,schemas=SCHEMAS)
    result=assess(tables,read_tat(),dt.datetime.now(h.KST))
    for dimension,counts in result["counts"].items():
        for code,n in counts.items():
            print("ACTIVE_PROJECT_"+dimension.upper()+"_"+code+"="+str(n))
    print("ACTIVE_PROJECT_TAT_AUDIT_PASS projects="+str(result["active_projects"])+
          " snapshot="+result["tat_snapshot_state"]+" business_writes=0 forecast_is_commitment=0")

if __name__=="__main__":
    try:main()
    except Exception as exc:
        reason=str(exc)
        print("ACTIVE_PROJECT_TAT_HOLD="+(reason if re.fullmatch(r"(?:ACTIVE_TAT|HEALTH)_[A-Z_]+",reason) else type(exc).__name__))
        sys.exit(1)
