#!/usr/bin/env python3
"""Management-only cancellation chart on the overview page. Read-only here.

Two-page layout: the chart lives on the overview page, which native_dashboard_cli
owns (it creates and places the chart). This step checks the source parity and
the stored chart config, and never writes widgets or Base records.
"""
import json
import os
from native_dashboard_cli import (BASE, TITLE, CANCEL_COMPARE_NAME as COMPARE,
                                  CANCEL_COMPARE_CONFIG, CANCEL_AMOUNTS as AMOUNTS,
                                  cli, collect, find_named)
from monthly_revenue_cancellation_sync import TABLE, SOURCE, FIELDS, project, index_target


def components():
    return {COMPARE:("column",CANCEL_COMPARE_CONFIG)}


def preflight():
    from qq_mail_ingest import auth, list_all
    from sales_metrics_sync import (table_catalog,table_path,sheets_session,req_sheet,
                                    UNIFIED_SHEET,equivalent)
    from monthly_revenue_actual_sync import read_canonical_sources
    expected=project(req_sheet(sheets_session(),UNIFIED_SHEET,SOURCE,120),
                     read_canonical_sources())
    token,root=auth()
    ids=table_catalog(token,root).get(TABLE,[])
    if len(ids)!=1:raise RuntimeError("CANCEL_CHART_TARGET_NOT_READY")
    path=table_path(root,ids[0])
    fields=list_all(path+"/fields",token,"cancel_chart_schema")
    types={f.get("field_name"):f.get("type") for f in fields}
    if len(types)!=len(fields) or any(types.get(k)!=v for k,v in FIELDS):
        raise RuntimeError("CANCEL_CHART_SCHEMA")
    records=index_target(list_all(path+"/records",token,"cancel_chart_source"),expected)
    if set(records)!={r["Source Key"] for r in expected} or any(
        not equivalent(records[r["Source Key"]]["fields"],r) for r in expected):
        raise RuntimeError("CANCEL_CHART_SOURCE_PARITY")
    print("CANCEL_CHART_SOURCE_PASS months="+str(len(expected)))

def block_index(payload):
    out={}
    for node in collect(payload):
        key=node.get("block_id") or node.get("id")
        if not isinstance(key,str) or not key.startswith(("cht","blk")) or "type" not in node:
            continue
        name=node.get("name")
        if name not in components():
            continue  # shared overview page: other owners' widgets are fine
        if name in out:
            raise RuntimeError("CANCEL_CHART_FOREIGN_OR_DUPLICATE_BLOCK")
        if node["type"]!=components()[name][0]:
            raise RuntimeError("CANCEL_CHART_BLOCK_TYPE")
        out[name]=key
    return out

def normalized_config(value):
    if isinstance(value,str):
        try:return json.loads(value)
        except ValueError:return None
    return value

def contains(actual,expected):
    if isinstance(expected,dict):
        return isinstance(actual,dict) and all(k in actual and contains(actual[k],v)
                                              for k,v in expected.items())
    if isinstance(expected,list):
        return isinstance(actual,list) and len(actual)==len(expected) and all(
            contains(a,b) for a,b in zip(actual,expected))
    return actual==expected

def verify_config(did,bid,expected):
    payload=cli("+dashboard-block-get","--base-token",BASE,"--dashboard-id",did,"--block-id",bid)
    configs=[normalized_config(n.get("data_config")) for n in collect(payload)
             if "data_config" in n]
    # Verify the stored source, series, filter, and grouping, not merely name/type.
    if not any(contains(c,expected) for c in configs):
        raise RuntimeError("CANCEL_CHART_CONFIG_READBACK_MISMATCH")

def reconcile(did,mode):
    before=block_index(cli("+dashboard-block-list","--base-token",BASE,"--dashboard-id",did))
    if mode=="plan":
        for name,bid in before.items():verify_config(did,bid,components()[name][1])
        print("CANCEL_CHART_PLAN existing="+str(len(before))+" writes=0")
        return
    # Never writes: the overview owner creates and places the chart.
    for name,bid in before.items():verify_config(did,bid,components()[name][1])
    if set(before)!=set(components()):
        print("CANCEL_CHART_PENDING_OWNER missing="+str(len(set(components())-set(before)))+" writes=0")
        return
    print("CANCEL_CHART_READBACK_PASS blocks="+str(len(before))+" source_record_writes=0")
    print("CANCEL_CHART_URL=https://ocnz4cb25scn.feishu.cn/base/"+BASE+"?table="+did)

def main():
    if os.getenv("FEISHU_BASE_APP_TOKEN")!=BASE:
        raise RuntimeError("CANCEL_CHART_UNKNOWN_BASE")
    mode=os.getenv("FEISHU_DASHBOARD_MODE","plan")
    if mode not in ("plan","apply"):raise RuntimeError("CANCEL_CHART_MODE")
    preflight()
    did=find_named(cli("+dashboard-list","--base-token",BASE),TITLE)
    if not did or not did.startswith("blk"):raise RuntimeError("CANCEL_CHART_DASHBOARD_READBACK")
    reconcile(did,mode)

if __name__=="__main__":
    main()
