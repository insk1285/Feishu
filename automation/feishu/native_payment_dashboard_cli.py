#!/usr/bin/env python3
"""Feishu-native project/payment dashboards. No Vercel and no record mutation.

The existing production dashboard is scoped to PRODUCTION_ACTIVE.
The new Payment Dashboard includes only PAYMENT_FOLLOWUP in detail widgets
and a separate count of PAID_ARCHIVED without exposing archived project rows.
"""
import json
import os
import sys
from native_dashboard_cli import (BASE,TABLE,TITLE,PROJECT_PAGE_TITLE,BLOCKS,cli,collect,
                                  ident,find_named)

PAYMENT_TITLE="[삭제 예정] Novogene 결제 관리 대시보드"  # retired page; never written

OWNER_FIELD="Payment Owner Scope"
MINE="MY_VERIFIED"
def filter_lane(lane):
    # Fail closed: never show teammates' invoices or unverified sales tags.
    return {"conjunction":"and","conditions":[
        {"field_name":"Workflow Lane","operator":"is","value":lane},
        {"field_name":OWNER_FIELD,"operator":"is","value":MINE}]}
def filter_and(*conditions):
    return {"conjunction":"and","conditions":list(conditions)}
def condition(field,operator,value=None):
    c={"field_name":field,"operator":operator}
    if operator not in {"isEmpty","isNotEmpty"}:c["value"]=value
    return c

PROJECT_BLOCKS={}
for name,typ,config in BLOCKS:
    if typ=="text" or config.get("table_name")!=TABLE:continue
    previous=(config.get("filter") or {}).get("conditions") or []
    active=condition("Workflow Lane","is","PRODUCTION_ACTIVE")
    PROJECT_BLOCKS[name]=filter_and(*(previous if active in previous
                                    else [*previous,active]))

PAYMENT_BLOCKS=[
    ("결제 업무 안내","text",{"text":"# Novogene · 결제 대시보드\n**내 담당자(Kim Taehoon) 원본 일치 건만 표시합니다.** 완료된 프로젝트는 이 화면에서 Invoice·미수금·Receipt를 추적합니다. 결제 완료 건은 운영 목록에서 숨기되 Feishu Base에 보관합니다.\n**표시 기준:** KRW 금액은 백만원(M KRW), 건수는 정수. 원본 Invoice/Receipt는 원 단위로 보존합니다.\n**결제 완료 판정:** 최신 날짜의 Payment Receipt + CMS Invoice + AMEA/X + VAT 포함 금액/입금일 정확 일치. Outstanding 잔액이 충돌하면 자동 완료하지 않습니다."}),
    ("결제 확인 대기 프로젝트","statistics",{
        "table_name":TABLE,"count_all":True,
        "filter":filter_lane("PAYMENT_FOLLOWUP")}),
    ("결제 대기 Invoice 총액 (M KRW)","statistics",{
        "table_name":TABLE,
        "series":[{"field_name":"Invoice Gross M KRW","rollup":"SUM"}],
        "filter":filter_lane("PAYMENT_FOLLOWUP")}),
    ("결제 대기 미수 잔액 (M KRW)","statistics",{
        "table_name":TABLE,
        "series":[{"field_name":"Outstanding Balance M KRW","rollup":"SUM"}],
        "filter":filter_lane("PAYMENT_FOLLOWUP")}),
    ("입금 확인 · 보관 건수","statistics",{
        "table_name":TABLE,"count_all":True,
        "filter":filter_lane("PAID_ARCHIVED")}),
    ("결제 대기 · Quote Full Name","ranking",{
        "table_name":TABLE,"count_all":True,
        "group_by":[{"field_name":"Project Display Name","mode":"integrated",
                     "sort":{"type":"value","order":"desc"}}],
        "limit_size":500,"filter":filter_lane("PAYMENT_FOLLOWUP")}),
    ("결제 대기 상태 분포","pie",{
        "table_name":TABLE,"count_all":True,
        "group_by":[{"field_name":"Payment State","mode":"integrated"}],
        "filter":filter_lane("PAYMENT_FOLLOWUP")}),
    ("결제 대기 프로젝트 미수금 (M KRW)","bar",{
        "table_name":TABLE,
        "series":[{"field_name":"Outstanding Balance M KRW","rollup":"SUM"}],
        "group_by":[{"field_name":"Project Display Name","mode":"integrated",
                     "sort":{"type":"value","order":"desc"}}],
        "filter":filter_lane("PAYMENT_FOLLOWUP")}),
]
# Counts: official Dashboard statistics.number_format with precision 0.
for _name,_kind,_config in PAYMENT_BLOCKS:
    if _kind=="statistics" and _config.get("count_all"):
        _config["number_format"]={"formatName":"digital","precision":0}

LEGACY_PAYMENT_NAMES={
    "결제 대기 Invoice 총액 (M KRW)":"결제 대기 Invoice 총액 (연결 확인분)",
    "결제 대기 미수 잔액 (M KRW)":"결제 대기 미수 잔액 (원본 확인분)",
    "결제 대기 프로젝트 미수금 (M KRW)":"결제 대기 프로젝트 미수금",
}

def block_id(row):
    for key in ("block_id","id"):
        value=row.get(key)
        if isinstance(value,str) and value.startswith(("cht","blk")):
            return value
    return None

def find_block(rows,name):
    matching={}
    for row in collect(rows):
        if row.get("name")==name and block_id(row):
            matching[block_id(row)]=row
    if len(matching)>1:raise RuntimeError("DUPLICATE_PAYMENT_DASHBOARD_BLOCK")
    return next(iter(matching.values())) if matching else None

def ensure_dashboard(name):  # unused since the Payment page retired
    listing=cli("+dashboard-list","--base-token",BASE)
    current=find_named(listing,name)
    if current:return current,False
    created=cli("+dashboard-create","--base-token",BASE,"--name",name)
    current=find_named(created,name) or ident(created)
    if not current:
        current=find_named(cli("+dashboard-list","--base-token",BASE),name)
    if not current:raise RuntimeError("PAYMENT_DASHBOARD_CREATION_NOT_VERIFIED")
    return current,True

def main():
    if os.environ.get("FEISHU_BASE_APP_TOKEN")!=BASE:
        raise RuntimeError("REFUSE_OTHER_BASE")
    mode=os.environ.get("FEISHU_PAYMENT_DASHBOARD_MODE","plan")
    if mode not in {"plan","apply"}:raise RuntimeError("BAD_MODE")
    # Two-page layout: the Payment page is retired. Its totals live on the
    # overview page and its per-project list on the project page, both owned
    # by native_dashboard_cli. This step only re-applies the active-lane scope.
    listing=cli("+dashboard-list","--base-token",BASE)
    pages=[find_named(listing,TITLE),find_named(listing,PROJECT_PAGE_TITLE)]
    if not pages[0]:raise RuntimeError("PRODUCTION_DASHBOARD_MISSING")
    print("FEISHU_PAYMENT_DASHBOARD_SOURCE_PASS overview_existing=True project_page_existing="+
          str(bool(pages[1])))
    if mode=="plan":
        print("FEISHU_PAYMENT_DASHBOARD_PLAN_PASS updated_production_filters="+
              str(len(PROJECT_BLOCKS))+" writes=0")
        return
    rows={page:cli("+dashboard-block-list","--base-token",BASE,"--dashboard-id",page)
          for page in pages if page}
    updated=0
    for name,flt in PROJECT_BLOCKS.items():
        hits=[(page,find_block(r,name)) for page,r in rows.items() if find_block(r,name)]
        if len(hits)!=1:raise RuntimeError("PRODUCTION_PROJECT_BLOCK_NOT_FOUND")
        page,block=hits[0]
        print("FEISHU_PAYMENT_UPDATE_START scope=production kind=filter name="+name,flush=True)
        try:
            cli("+dashboard-block-update","--base-token",BASE,
                "--dashboard-id",page,"--block-id",block_id(block),
                "--data-config",json.dumps({"filter":flt},ensure_ascii=False,separators=(",",":")))
        except RuntimeError as exc:
            raise RuntimeError("PRODUCTION_FILTER_UPDATE_FAILED name="+name) from exc
        updated+=1
    print("FEISHU_PROJECT_PAYMENT_DASHBOARDS_PASS production_filters="+str(updated)+
          " payment_page=retired source=Feishu_Base source_record_writes=0 VERCEL_REQUIRED=FALSE")

if __name__=="__main__":
    try:main()
    except Exception as e:
        print("FEISHU_PAYMENT_DASHBOARD_FAILED="+
              (str(e) if isinstance(e,RuntimeError) else type(e).__name__),file=sys.stderr)
        sys.exit(1)
