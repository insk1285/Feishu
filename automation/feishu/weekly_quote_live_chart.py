#!/usr/bin/env python3
"""Feishu native weekly chart directly on user-editable Quote Review records.

The opt-out checkbox is a native Feishu field. Chart filtering happens inside
Base without waiting for GitHub Actions to recompute the weekly KPI table.
No source, checkbox or financial data is modified by this module.
"""
import collections
from decimal import Decimal, InvalidOperation
import re

from qq_mail_ingest import SafeError, auth, list_all, plain_field
from weekly_quote_review import checkbox, VERIFIED_COUNT, PENDING_COUNT, PENDING_AMOUNT, TOTAL_AMOUNT, PENDING_EVIDENCE, AMEA_FIELD, VERSION_FIELD, LATEST, SUPERSEDED

BASE_NAME="IpMkbUD0vaFqtYs93a3csXtdn1b"
SOURCE_TABLE="Weekly Quote Review"
SUMMARY_TABLE="Weekly Quote KPI"
COUNT_FIELD="실시간 집계용 건수"
AMOUNT_FIELD="참고 금액 K USD"
WINDOW="RECENT_4_PLUS_CURRENT"
INCLUDED_FILTERS=(
    ("Chart Window","RECENT_4_PLUS_CURRENT"),
    ("Quote Status","ACTIVE"),
    ("Approved AND Active","YES"),
    ("SFDC IsActive","1"),
)
CHECKBOX_FIELD="합산 제외"

def config():
    """Native safe subset: both counts and existing verified USD amount.

    Row-level SUM of known amounts would display a partial total when any
    included price is absent, and native null/line rendering is unverified.
    Do not expose TOTAL_AMOUNT as a native total series yet. The aggregate
    SVG and summary implement exact per-week gaps from the live checkbox.
    """
    return {
        "table_name":SOURCE_TABLE,
        "series":[{"field_name":VERIFIED_COUNT,"rollup":"SUM"},
                  {"field_name":PENDING_COUNT,"rollup":"SUM"},
                  {"field_name":AMOUNT_FIELD,"rollup":"SUM"}],
        "group_by":[{"field_name":"Week Start","mode":"integrated",
                     "sort":{"type":"group","order":"asc"}}],
        "filter":{"conjunction":"and","conditions":[
            {"field_name":"Chart Window","operator":"is","value":WINDOW},
            {"field_name":CHECKBOX_FIELD,"operator":"is","value":False},
        ]},
    }

def plain(x):
    if isinstance(x,(int,float,Decimal)) and not isinstance(x,bool):
        return str(x)
    return plain_field(x).strip() if x is not None else ""

def dec(x):
    v=plain(x)
    if not v:return None
    try:
        d=Decimal(v.replace(",",""))
    except InvalidOperation:
        raise SafeError("LIVE_QUOTE_INVALID_NUMERIC_SOURCE") from None
    if not d.is_finite() or d<0:
        raise SafeError("LIVE_QUOTE_INVALID_NUMERIC_SOURCE")
    return d

def matches_live(row):
    """Never read lagged '합산 상태'; the checkbox is authoritative now."""
    return all(plain(row.get(field))==desired for field,desired in INCLUDED_FILTERS) and not checkbox(
        row.get(CHECKBOX_FIELD))

def pending_live(row):
    return (plain(row.get("Chart Window"))==WINDOW and
            plain(row.get("Quote Status"))=="UNKNOWN" and
            plain(row.get("Approved AND Active"))=="UNVERIFIED" and
            plain(row.get("SFDC IsActive"))=="UNVERIFIED" and
            not checkbox(row.get(CHECKBOX_FIELD)))


def audit_stack_fields(fields):
    if plain(fields.get(VERSION_FIELD))==SUPERSEDED:
        if (plain(fields.get("Chart Window"))!=SUPERSEDED or
            plain(fields.get("합산 상태"))!=SUPERSEDED or
            plain(fields.get("제외 이유"))!="SUPERSEDED_APPROVAL" or
            any(dec(fields.get(k))!=0 for k in (COUNT_FIELD,VERIFIED_COUNT,PENDING_COUNT)) or
            any(dec(fields.get(k)) is not None for k in (AMOUNT_FIELD,PENDING_AMOUNT,TOTAL_AMOUNT))):
            raise SafeError("LIVE_QUOTE_SUPERSEDED_ROW_NOT_ISOLATED")
        return
    state=(plain(fields.get("Quote Status")),plain(fields.get("Approved AND Active")),
           plain(fields.get("SFDC IsActive")))
    active=state==("ACTIVE","YES","1")
    pending=state==("UNKNOWN","UNVERIFIED","UNVERIFIED")
    inactive=state==("INACTIVE","NO","0")
    if not (active or pending or inactive):
        raise SafeError("LIVE_QUOTE_STACK_STATUS_INCONSISTENT")
    if dec(fields.get(VERIFIED_COUNT))!=int(active) or dec(fields.get(PENDING_COUNT))!=int(pending):
        raise SafeError("LIVE_QUOTE_STACK_COUNT_PARITY_FAILED")
    verified=dec(fields.get(AMOUNT_FIELD))
    provisional=dec(fields.get(PENDING_AMOUNT))
    total=dec(fields.get(TOTAL_AMOUNT))
    if (verified is not None and not active) or (provisional is not None and not pending):
        raise SafeError("LIVE_QUOTE_STACK_NONMEMBER_AMOUNT")
    if provisional is not None and plain(fields.get(PENDING_EVIDENCE))!="SOURCE_QQ_PROCESS_OWNER_PARITY_ACTIVE_PENDING":
        raise SafeError("LIVE_QUOTE_STACK_PENDING_AMOUNT_EVIDENCE_MISSING")
    if total!=(verified if active else provisional if pending else None):
        raise SafeError("LIVE_QUOTE_STACK_TOTAL_PARITY_FAILED")


def audit_rows(review_records,kpi_records,enforce_kpi_parity=True,require_stacked=False):
    keys=set()
    ameas=set()
    retired=0
    weeks=collections.defaultdict(lambda:{"count":0,"usd":Decimal(0),"no_amount":0})
    window_weeks=set()
    pending_count=0
    pending_known=0
    pending_missing=0
    for rec in review_records:
        fields=rec.get("fields") or {}
        key=plain(fields.get("Source Key"))
        if not key.startswith("QUOTE_REVIEW:a0P") or key in keys:
            raise SafeError("LIVE_QUOTE_SOURCE_KEY_INVALID_OR_DUPLICATE")
        keys.add(key)
        unit=dec(fields.get(COUNT_FIELD))
        version=plain(fields.get(VERSION_FIELD))
        if require_stacked:
            from quote_process_amount import AMEA_ID
            a=plain(fields.get(AMEA_FIELD))
            if not AMEA_ID.fullmatch(a) or version not in (LATEST,SUPERSEDED):
                raise SafeError("LIVE_QUOTE_AMEA_VERSION_MISSING")
            if version==SUPERSEDED:
                audit_stack_fields(fields)
                retired+=1
                continue
            if a in ameas:
                raise SafeError("LIVE_QUOTE_DUPLICATE_LATEST_AMEA")
            ameas.add(a)
        if unit!=1:
            raise SafeError("LIVE_QUOTE_COUNT_UNIT_NOT_BACKFILLED")
        if require_stacked:
            audit_stack_fields(fields)
        if pending_live(fields):
            pending_count+=1
            if dec(fields.get(PENDING_AMOUNT)) is None:
                pending_missing+=1
            else:
                pending_known+=1
        if plain(fields.get("Chart Window"))==WINDOW:
            week=plain(fields.get("Week Start"))
            if not re.fullmatch(r"20\d\d-\d\d-\d\d",week):
                raise SafeError("LIVE_QUOTE_MISSING_WEEK")
            window_weeks.add(week)
            if matches_live(fields):
                weeks[week]["count"]+=1
                amount=dec(fields.get(AMOUNT_FIELD))
                if amount is None:
                    weeks[week]["no_amount"]+=1
                else:
                    weeks[week]["usd"]+=amount
    if len(review_records)<100:
        raise SafeError("LIVE_QUOTE_SOURCE_INCOMPLETE")
    summaries={}
    for rec in kpi_records:
        f=rec.get("fields") or {}
        if plain(f.get("Chart Window"))!=WINDOW:
            continue
        week=plain(f.get("Week Start"))
        if week in summaries:
            raise SafeError("LIVE_QUOTE_WEEK_DUPLICATE")
        summaries[week]=f
    if len(summaries)!=5:
        raise SafeError("LIVE_QUOTE_EXPECT_FIVE_WEEKS")
    if not window_weeks.issubset(summaries):
        raise SafeError("LIVE_QUOTE_REVIEW_WINDOW_NOT_IN_KPI")
    for week,f in summaries.items():
        value=dec(f.get("Included Quote Count"))
        if value is None:
            raise SafeError("LIVE_QUOTE_KPI_INCLUDED_COUNT_WITHHELD")
        observed=weeks[week]["count"]
        if enforce_kpi_parity and value!=Decimal(observed):
            raise SafeError("LIVE_QUOTE_INCLUDED_COUNT_PARITY_FAILED")
        known=dec(f.get("Calculated Quote Value K USD"))
        # Some Active quotations have no certified price. Native SUM includes
        # only known amounts; the note explicitly calls it partial, not zero.
        if enforce_kpi_parity and observed>0 and known is None:
            raise SafeError("LIVE_QUOTE_KPI_MONEY_WITHHELD")
        # Source row K USD is rounded at 4 decimal places per Quote.
        if enforce_kpi_parity and known is not None and abs(known-weeks[week]["usd"])>Decimal("0.01"):
            raise SafeError("LIVE_QUOTE_AMOUNT_PARITY_FAILED")
    return {
        "total_quote_rows":len(review_records),
        "latest_amea_rows":len(ameas),
        "superseded_approval_rows":retired,
        "chart_window_quote_rows":sum(
            plain((r.get("fields") or {}).get("Chart Window"))==WINDOW
            for r in review_records),
        "week_count":len(summaries),
        "included_quote_count":sum(v["count"] for v in weeks.values()),
        "checkbox_filters":1,
        "pending_quote_count":pending_count,
        "pending_priced_count":pending_known,
        "pending_unpriced_count":pending_missing,
        "stacked_source_parity_enforced":require_stacked,
        "amount_withheld_cases":sum(v["no_amount"] for v in weeks.values()),
        "source_writes":0,
        "kpi_parity_enforced":enforce_kpi_parity,
    }

def preflight(strict=False):
    from sales_native_home import table_map, target_path
    token,root=auth()
    tables=table_map(token,root)
    if SOURCE_TABLE not in tables or SUMMARY_TABLE not in tables:
        raise SafeError("LIVE_QUOTE_TABLES_NOT_FOUND")
    review_path=target_path(root,tables[SOURCE_TABLE])
    fields=list_all(review_path+"/fields",token,"live_quote_field_types")
    types={r.get("field_name"):r.get("type") for r in fields}
    required={
        COUNT_FIELD:2,AMOUNT_FIELD:2,
        CHECKBOX_FIELD:7,"Week Start":1,"Chart Window":1,
        "SFDC IsActive":1,"Quote Status":1,"Approved AND Active":1,
        VERIFIED_COUNT:2,PENDING_COUNT:2,PENDING_AMOUNT:2,TOTAL_AMOUNT:2,PENDING_EVIDENCE:1,
        AMEA_FIELD:1,VERSION_FIELD:1,
    }
    if any(types.get(k)!=v for k,v in required.items()):
        raise SafeError("LIVE_QUOTE_SOURCE_SCHEMA_NOT_READY")
    review=list_all(review_path+"/records",token,"live_quote_review_source")
    summary=list_all(target_path(root,tables[SUMMARY_TABLE])+"/records",token,
                     "live_quote_weekly_kpi")
    out=audit_rows(review,summary,enforce_kpi_parity=strict,require_stacked=True)
    print("WEEKLY_LIVE_CHART_PREFLIGHT_PASS "+
          " ".join(str(k)+"="+str(v) for k,v in out.items()),flush=True)
    return out

if __name__=="__main__":
    import sys
    try:
        preflight(strict="--strict" in sys.argv)
    except Exception as exc:
        print("WEEKLY_LIVE_CHART_AUDIT_FAILED="+(
            str(exc) if isinstance(exc,SafeError) else type(exc).__name__),
            file=sys.stderr)
        sys.exit(1)
