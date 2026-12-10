#!/usr/bin/env python3
"""Explicit, scoped flat-source preservation and recovery; never certify payment."""
import datetime as dt
import json
import sys
import urllib.parse
from collections import Counter
from zoneinfo import ZoneInfo
from latest_four_mirror_parity import (BOOK, evaluate, fetch_mirror_snapshot,
    fetch_receipt_delta_mirror, flat_source_delta, manifest_map, receipt_snapshot_stability)
from latest_source_sync import shape,text
from receipt_archive_storage import store_archive
from receipt_recovery_writer import recovery

FORMATS={"prepayment":"Prepayments","outstanding":"Payment Outstanding"}


def prepare(fmt,grid,mirror,report,stable):
    if fmt not in FORMATS.values():raise RuntimeError("FLAT_FORMAT_UNAUTHORIZED")
    delta=flat_source_delta(fmt,grid,mirror,report.get("row_count"),stable)
    if delta["status"]!="FLAT_READONLY_DELTA_VERIFIED":raise RuntimeError("FLAT_DELTA_HOLD")
    if set(report.get("checks",[]))-{"MIRROR_SOURCE_ID_NOT_LATEST","MIRROR_SOURCE_DATE_NOT_LATEST"}:
        raise RuntimeError("FLAT_MANIFEST_HOLD")
    h,rows,_=shape([[text(v) for v in r] for r in grid])
    width=delta["common_width"]
    def key(row):return tuple(row[:width]+[""]*max(0,width-len(row)))
    remaining=Counter(key(row) for row in rows)
    old_only=[]
    for n,row in enumerate(mirror[1:],2):
        k=key(row)
        if remaining[k]:remaining[k]-=1
        else:old_only.append(n)
    if len(old_only)!=delta["old_only"] or sum(remaining.values())!=delta["latest_only"]:
        raise RuntimeError("FLAT_ARCHIVE_MEMBERSHIP")
    bundle={"version":1,"source_format":fmt,"old_mirror":mirror,
            "old_only_sheet_rows":old_only,"common_width":width}
    return delta,h,rows,bundle


def run_scoped(api,fmt,mode,grid,mirror,report,manifest,latest,recheck):
    if mode not in ("archive","preview","apply"):raise RuntimeError("FLAT_MODE")
    stable=recheck()
    delta,h,rows,bundle=prepare(fmt,grid,mirror,report,stable)
    meta=manifest_map(manifest)[fmt]
    if meta["date"]>latest["date"]:raise RuntimeError("FLAT_DATE_REGRESSION")
    result={"format":fmt,"delta":delta,"payment_certified":False}
    if delta["full_ordered_content_equal"] and not report["checks"]:
        result.update(status="FLAT_ALREADY_CURRENT_VERIFIED",mirror_writes=0)
        return result
    if mode=="archive":
        proof=store_archive(api,bundle,meta,latest)
        result.update(status=proof["status"],archive=proof,mirror_writes=0)
    else:
        proof=recovery(api,bundle,latest,h,rows,manifest,recheck,mode,fmt=fmt)
        result.update(status=proof["status"],recovery=proof)
    return result


def main(slug,mode):
    from project_status_sync import SHEET,api,google
    from sheets_tab_discovery import api as feishu,TOKEN
    from latest_four_formats import select
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
    import os
    fmt=FORMATS.get(slug)
    if fmt is None or SHEET!=BOOK or mode not in ("archive","preview","apply"):
        raise RuntimeError("FLAT_SCOPE_UNAUTHORIZED")
    session=AuthorizedSession(service_account.Credentials.from_service_account_info(
        json.loads(os.environ["CKD_DRIVE_SA_JSON"]),
        scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"]))
    manifest,headers=fetch_mirror_snapshot(session)
    auth=feishu("/open-apis/auth/v3/tenant_access_token/internal",payload={
        "app_id":os.environ["FEISHU_APP_ID"],"app_secret":os.environ["FEISHU_APP_SECRET"]})
    bearer=auth["tenant_access_token"]
    prefix="/open-apis/sheets/v3/spreadsheets/"+urllib.parse.quote(TOKEN,safe="")
    def identify():
        tabs=feishu(prefix+"/sheets/query",bearer).get("sheets")
        selected,_=select(tabs,dt.datetime.now(ZoneInfo("Asia/Seoul")).date())
        item=(selected or {}).get(fmt,{})
        found=[x for x in tabs if x.get("sheet_id")==item.get("sheet_id")]
        if len(found)!=1:raise RuntimeError("FLAT_IDENTITY")
        gp=found[0].get("grid_properties",{})
        return selected,item,(item["sheet_id"],item["date"],gp.get("row_count"),gp.get("column_count"))
    selected,item,identity=identify()
    reports,_=evaluate(selected,manifest,headers)
    report=next(x for x in reports if x["format"]==fmt)
    def read(sid,height,width):
        if type(height) is not int or type(width) is not int or not 2<=height<=10000 or not 17<=width<=52:raise RuntimeError("FLAT_BOUNDS")
        last=chr(64+width) if width<=26 else "A"+chr(64+width-26)
        span=urllib.parse.quote(sid+"!A1:"+last+str(height),safe="!:")
        grid=(feishu("/open-apis/sheets/v2/spreadsheets/"+urllib.parse.quote(TOKEN,safe="")+"/values/"+span,bearer).get("valueRange") or {}).get("values")
        if not isinstance(grid,list) or len(grid)>height or any(not isinstance(r,list) or len(r)>width for r in grid):raise RuntimeError("FLAT_GRID")
        return grid
    grid=read(identity[0],identity[2],identity[3])
    mirror_read=lambda:fetch_receipt_delta_mirror(session,manifest,fmt)
    mirror=mirror_read()
    recheck=lambda:receipt_snapshot_stability(grid,mirror,read,mirror_read,lambda:identify()[2],identity)
    writer=google()
    result=run_scoped(lambda method,suffix,**kw:api(writer,method,suffix,**kw),
        fmt,mode,grid,mirror,report,manifest,item,recheck)
    print("FLAT_RECOVERY "+json.dumps(result,sort_keys=True),flush=True)
    return 0 if result["status"] in ("ARCHIVE_STORED_VERIFIED","ARCHIVE_ALREADY_VERIFIED",
        "ARCHIVE_FOUND_VERIFIED_AFTER_UNCERTAIN_POST","RECOVERY_PREVIEW_READY",
        "RECOVERY_WRITTEN_VERIFIED","FLAT_ALREADY_CURRENT_VERIFIED") else 1


if __name__=="__main__":
    try:
        if len(sys.argv)!=3:raise RuntimeError("FLAT_ARGS")
        raise SystemExit(main(*sys.argv[1:]))
    except Exception:
        print("FLAT_RECOVERY_HOLD",flush=True)
        raise SystemExit(1)
