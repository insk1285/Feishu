#!/usr/bin/env python3
"""One-time, reviewed Feishu Revenue member pilot. Default is read-only.

A dedicated frozen October-November 2026 analysis snapshot, not the official chart
and not a recurring writer. Create only when both named targets are absent
and the exact reviewed source digest and original monthly totals still match.
An explicit one-time recovery can populate the independently verified empty
table from run 45605295885 with the same frozen snapshot.
Never update/delete existing tables, rows, views, or dashboard blocks.
"""
import argparse
from collections import Counter
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
import re
import sys
import urllib.parse

from dashboard_drilldown_plan import (
    DrilldownError, EXCLUDE, INCLUSION, REVIEW, REVIEW_FIELDS, SOURCE_FIELDS,
    USER_FIELDS, CANONICAL_START, member_totals, plan, read_sources, review_chart_config,
    review_materialization_plan,
    text, validate_review_member, won,
)
from monthly_revenue_canonical import evidence_rows

BASE = "IpMkbUD0vaFqtYs93a3csXtdn1b"
ROOT = "/open-apis/bitable/v1/apps/" + BASE
OFFICIAL = "Monthly Tax Invoice"
OFFICIAL_ID = "tblXLFQWiEK9REZL"
TITLE = "[삭제 예정] Revenue 집계 검토 · 2026-10~11 스냅샷"  # retired; delete by hand
LEGACY_TITLE = "Revenue 집계 검토 · 2026-10 스냅샷"
# Reviewed source snapshot 2026-11-25. A count change requires a new
# review, not a silent expansion of the approved frozen cohort.
EXPECTED_COUNTS = {"2026-10":48,"2026-11":42}
MONTHS = tuple(EXPECTED_COUNTS)
EXPECTED_COUNT = sum(EXPECTED_COUNTS.values())
DEFAULT_VIEW = "01 전체 집계 원본"
RECOVERY_TABLE = "tblvAmPu7fpHHta1"
RECOVERY_DIGEST = "7d0808b8d0880564164d5c59f5e4bdceab860fdcadb1624c3f89cfd0f55608de"
# These are the only permissible business API write paths. The new table ID
# is established by the create response + unique catalog readback.
FIELD_SPECS = [{"field_name":name,"type":kind} for name,kind in REVIEW_FIELDS.items()]
OFFICIAL_METRICS = ("Invoice Count","Tax Invoice KRW Incl VAT","Net Revenue KRW Ex VAT",
                    "Net Revenue M KRW","Net Revenue K USD")


def fail(code):
    raise DrilldownError("REVENUE_PILOT_"+code)


def canonical_json(obj):
    return json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(",",":"))


def sha(obj):
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def snapshot(source):
    summary,ready=plan(source)
    ordered=[]
    official={}
    stamps={}
    for month,count in EXPECTED_COUNTS.items():
        rows=ready.get(month,[])
        if summary["months"].get(month,{}).get("state")!="VERIFIED_PUBLISHED_MONTH_MEMBERS":
            fail("SOURCE_MONTH_NOT_READY:"+month)
        if len(rows)!=count:
            fail("EXPECTED_MEMBER_COUNT_CHANGED:"+month)
        if any(USER_FIELDS & r.keys() or set(r)!=SOURCE_FIELDS or r["Month"]!=month for r in rows):
            fail("MEMBER_SCHEMA_OR_SCOPE")
        authoritative=evidence_rows({
            name:[r for r in source[name] if text(r,"Month")==month]
            for name in ("BI Revenue Net VAT Monthly","BI Revenue Lifecycle Monthly","Revenue Source Authority")})
        if len(authoritative)!=1 or authoritative[0]["Month"]!=month:
            fail("AUTHORITY_CHANGED:"+month)
        totals=member_totals(rows)["original"]
        official[month]=authoritative[0]
        if (totals["count"],totals["gross_known_krw"],totals["net_known_krw"])!=(
                official[month]["Invoice Count"],official[month]["Tax Invoice KRW Incl VAT"],
                official[month]["Net Revenue KRW Ex VAT"]):
            fail("MEMBER_AUTHORITY_MISMATCH:"+month)
        month_stamps={r["Verified At KST"] for r in rows}
        if len(month_stamps)!=1:
            fail("MEMBER_SNAPSHOT_MISMATCH:"+month)
        stamps[month]=next(iter(month_stamps))
        ordered.extend(rows)
    ordered.sort(key=lambda row:(row["Month"],row["Source Key"]))
    if len({validate_review_member(row) for row in ordered})!=EXPECTED_COUNT:
        fail("MEMBER_KEY_NOT_UNIQUE")
    digest=sha({"months":list(MONTHS),"members":ordered,
                "official":{m:{k:official[m][k] for k in OFFICIAL_METRICS} for m in MONTHS}})
    return {"rows":ordered,"digest":digest,"official":official,"stamps":stamps}


def plain(value):
    if value is None:return ""
    if isinstance(value,str):return value.strip()
    if isinstance(value,(int,float)) and not isinstance(value,bool):return str(value)
    if isinstance(value,list):
        if any(not isinstance(x,dict) or not isinstance(x.get("text"),str) for x in value):
            fail("TEXT_CELL_FORMAT")
        return "".join(x["text"] for x in value).strip()
    fail("TEXT_CELL_FORMAT")


def decimal_value(value):
    try:
        d=Decimal(plain(value).replace(",",""))
    except (InvalidOperation,ValueError):
        fail("OFFICIAL_NUMERIC_FORMAT")
    if not d.is_finite() or d<0:
        fail("OFFICIAL_NUMERIC_FORMAT")
    return d


def verify_official(records,expected,months=MONTHS):
    if set(expected)!=set(months) or not months:
        fail("OFFICIAL_SCOPE_MISMATCH")
    for month in months:
        hits=[rec for rec in records if plain(rec.get("fields",{}).get("Source Key"))=="INVOICE:"+month]
        if len(hits)!=1:
            fail("OFFICIAL_MONTH_MISSING_OR_DUPLICATE:"+month)
        row=hits[0].get("fields",{})
        if plain(row.get("Month"))!=month or not hits[0].get("record_id"):
            fail("OFFICIAL_MONTH_IDENTITY:"+month)
        for key in OFFICIAL_METRICS:
            if decimal_value(row.get(key))!=Decimal(str(expected[month][key])):
                fail("OFFICIAL_CHART_TOTAL_MISMATCH:"+month)


def check_schema(fields):
    observed={}
    ids=set()
    for f in fields:
        n,i=f.get("field_name"),f.get("field_id")
        if not isinstance(n,str) or n in observed or not isinstance(i,str) or not i or i in ids:
            fail("REVIEW_FIELD_ID_OR_NAME")
        observed[n]=f;ids.add(i)
    if set(observed)!=set(REVIEW_FIELDS) or any(observed[k].get("type")!=v for k,v in REVIEW_FIELDS.items()):
        fail("REVIEW_FIELD_SCHEMA")
    primaries=[n for n,f in observed.items() if f.get("is_primary") is True]
    if primaries!=["Invoice No"]:
        fail("REVIEW_PRIMARY_FIELD")


def normalize(record):
    f=record.get("fields")
    if not isinstance(f,dict) or set(f)-set(REVIEW_FIELDS):
        fail("REVIEW_RECORD_SCHEMA")
    rid=record.get("record_id")
    if not isinstance(rid,str) or not re.fullmatch(r"rec[A-Za-z0-9]+",rid):
        fail("REVIEW_RECORD_ID")
    out={}
    for k,kind in REVIEW_FIELDS.items():
        v=f.get(k)
        if kind==1:
            out[k]=plain(v)
        elif kind==2:
            out[k]=won(v,optional=True)
        elif kind==7:
            if v is not None and type(v) is not bool:
                fail("REVIEW_CHECKBOX_FORMAT")
            out[k]=v is True
        else:
            fail("REVIEW_FIELD_TYPE")
    if all(v in ("",None,False) for v in out.values()):
        return None
    return {**out,"record_id":rid}


def inspect_members(records,expected):
    desired={r["Source Key"]:r for r in expected}
    observed={}
    seen=set()
    blank=0
    for record in records:
        rid=record.get("record_id")
        if rid in seen:
            fail("REVIEW_RECORD_ID_DUPLICATE")
        seen.add(rid)
        row=normalize(record)
        if row is None:
            blank+=1
            continue
        key=validate_review_member(row)
        if key in observed or key not in desired:
            fail("REVIEW_MEMBER_UNEXPECTED_OR_DUPLICATE")
        if any(row[k]!=desired[key][k] for k in SOURCE_FIELDS):
            fail("REVIEW_MEMBER_READBACK_MISMATCH")
        observed[key]=row
    return observed,blank


def verify_members(records,expected):
    observed,blank=inspect_members(records,expected)
    if len(observed)!=len(expected):
        fail("REVIEW_MEMBER_SET_INCOMPLETE")
    exclusions={k for k,r in observed.items() if r[EXCLUDE]}
    totals=member_totals(expected,exclusions)
    per_month={}
    for month in MONTHS:
        subset=[r for r in expected if r["Month"]==month]
        selected_keys={r["Source Key"] for r in subset}
        month_totals=member_totals(subset,exclusions & selected_keys)
        per_month[month]={"original":month_totals["original"]["count"],
                          "excluded":month_totals["excluded"]["count"],
                          "selected":month_totals["selected"]["count"]}
    return {"members":len(observed),"excluded":len(exclusions),
            "selected":totals["selected"]["count"],"blank_nonmember_rows":blank,
            "selection_by_month":per_month}


def specs(stamps):
    if set(stamps)!=set(MONTHS):
        fail("CHART_MONTH_SCOPE")
    label=" / ".join(m+" "+stamps[m] for m in MONTHS)
    note=("**2026년 10~11월 검증 스냅샷 · "+label+"**\n"
          "공식 Revenue 그래프는 변경하지 않습니다. 10월 48건, 11월 42건의 검증 Invoice만 포함합니다. "
          "자동 갱신하지 않는 분석 전용 스냅샷입니다. 이후 신규 Invoice는 포함되지 않습니다.\n"
          "월별 그래프 점/막대 클릭 → 실제 집계 목록 확인. Revenue Invoice Review의 "
          "'01 전체 집계 원본'에서 합산 제외 체크/해제로 분석 집계를 변경하고, "
          "제외 사유를 기록할 수 있습니다. 원래 집계는 체크와 무관합니다. "
          "공유 체크박스이므로 다른 사용자에게도 영향을 줍니다. "
          "원본·결제 상태·공식 매출은 그대로 유지됩니다.")
    out=[{"name":"집계 검토 안내","type":"text","data_config":{"text":note},
          "position":{"x":0,"y":0,"w":12,"h":6}}]
    for i,(metric,label) in enumerate((("Count Unit","Invoice 건수"),("Net KRW","VAT 제외 Revenue (KRW)"))):
        for j,(selected,suffix) in enumerate(((False,"원래 집계"),(True,"분석 합계"))):
            config=review_chart_config(metric,filtered=selected)
            # Group by month over the exact frozen two-month member table.
            # Do not invent an unverified native multi-value filter operator.
            # The backend admits only MONTHS and verifies the full member set.
            out.append({"name":label+" · "+suffix,"type":"bar" if metric=="Count Unit" else "line",
                        "data_config":config,"position":{"x":j*6,"y":6+i*7,"w":6,"h":7}})
    return out


def named_id(catalog,name):
    ids=[k for k,v in catalog.items() if v==name]
    if len(ids)>1:
        fail("TARGET_NAME_AMBIGUOUS")
    return ids[0] if ids else None


def chart_diagnostic(value,expected):
    """Describe a backend chart config, retaining only known static values."""
    if isinstance(value,dict):
        return {k:chart_diagnostic(v,expected) for k,v in value.items()
                if isinstance(k,str) and re.fullmatch(r"[a-z][a-z0-9_]{0,40}",k)}
    if isinstance(value,list):
        return [chart_diagnostic(v,expected) for v in value[:16]]
    if isinstance(value,str):
        if len(value)<80 and canonical_json(value) in expected:
            return value
        return {"string_length":len(value)}
    if isinstance(value,bool) or value is None:
        return value
    return type(value).__name__


def chart_readback_config(actual,chart):
    """Map native rich-text and single-choice representations to the pilot spec."""
    if chart["type"]=="text":
        expected=chart["data_config"]["text"]
        heading,*paragraphs=expected.split("\n")
        titles=[re.escape(heading)]
        if heading.startswith("**") and heading.endswith("**"):
            titles.append(re.escape(heading[2:-2]))
        pattern=r"\s*".join(["(?:"+"|".join(titles)+")",*map(re.escape,paragraphs)])
        value=actual.get("text")
        if isinstance(value,str) and re.fullmatch(pattern+r"\s*",value):
            return {**actual,"text":expected}
        return actual
    rule=actual.get("filter")
    if not isinstance(rule,dict) or not isinstance(rule.get("conditions"),list):
        return actual
    native={"field_name":"Membership State","operator":"is","value":[INCLUSION]}
    conditions=[{**c,"value":INCLUSION} if c==native else c for c in rule["conditions"]]
    return {**actual,"filter":{**rule,"conditions":conditions}}


def prepare_refresh_generation(summary,ready,existing,required,review_digest):
    """Private in-memory desired snapshot for a NEW isolated review surface.

    Not a Feishu create or publication operation. The input must come from
    the official-parity-checked refresh_plan, not user-submitted member data.
    The frozen pilot and its record IDs are never modified.
    """
    if (not isinstance(review_digest,str) or not re.fullmatch(r"[0-9a-f]{64}",review_digest)
            or not ready or set(required)!=set(ready)):
        fail("GENERATION_SCOPE_OR_DIGEST")
    proposal,changes=review_materialization_plan(summary,ready,existing)
    if any(not proposal["months"].get(m,{}).get("analysis_enabled",False) for m in required):
        fail("GENERATION_MEMBER_HOLD")
    prior={r["Source Key"]:r for r in existing}
    members=[]
    for month in sorted(ready):
        for row in ready[month]:
            if set(row)!=SOURCE_FIELDS:
                fail("GENERATION_SOURCE_SCHEMA")
            key=validate_review_member(row)
            old=prior.get(key)
            members.append({**row,EXCLUDE:old[EXCLUDE] if old else False,
                            "제외 사유":old["제외 사유"] if old else ""})
    members.sort(key=lambda r:r["Source Key"])
    if (len({r["Source Key"] for r in members})!=len(members)
            or not set(prior)<={r["Source Key"] for r in members}
            or len(members)!=len(existing)+proposal["proposed_creates"]
            or proposal["proposed_deletes"] or proposal["manual_update_fields"]):
        fail("GENERATION_MEMBER_SET")
    counts={}
    for month in sorted(required):
        rows=[r for r in members if r["Month"]==month]
        selected={r["Source Key"] for r in rows if r[EXCLUDE]}
        totals=member_totals(rows,selected)
        if any(v["gross_unknown_count"] or v["net_unknown_count"] for v in totals.values()):
            fail("GENERATION_UNKNOWN_AMOUNT")
        counts[month]={"original":totals["original"],"excluded":totals["excluded"],
                       "selected":totals["selected"]}
    body={"schema":"REVIEW_GENERATION_V1","frozen_table":RECOVERY_TABLE,
          "official_table":OFFICIAL_ID,"review_digest":review_digest,
          "prior_digest":sha(sorted(existing,key=lambda r:r["Source Key"])),
          "members":members,"month_totals":counts}
    return {**body,"generation_digest":sha(body)}


def verify_refresh_generation_readback(fresh,approved_digest,staging_table,first,second):
    """Pure fail-closed verification of two independently supplied reads.

    The fresh manifest must be recomputed from current official source and
    frozen manual state immediately before this comparison. The caller must
    separately prove new table identity, isolation and permissions. No live
    writer, chart switch, publication, or concurrency lock is supplied.
    """
    if (not isinstance(fresh,dict) or not isinstance(approved_digest,str)
            or not re.fullmatch(r"[0-9a-f]{64}",approved_digest)):
        fail("GENERATION_APPROVAL_FORMAT")
    body={k:v for k,v in fresh.items() if k!="generation_digest"}
    if (fresh.get("schema")!="REVIEW_GENERATION_V1"
            or fresh.get("frozen_table")!=RECOVERY_TABLE or fresh.get("official_table")!=OFFICIAL_ID
            or fresh.get("generation_digest")!=approved_digest or sha(body)!=approved_digest):
        fail("GENERATION_APPROVAL_DRIFT")
    if (not isinstance(staging_table,str) or not re.fullmatch(r"tbl[A-Za-z0-9]+",staging_table)
            or staging_table in (RECOVERY_TABLE,OFFICIAL_ID)):
        fail("GENERATION_ISOLATED_TABLE_REQUIRED")
    expected=fresh["members"]
    by_key={r["Source Key"]:r for r in expected}
    if len(by_key)!=len(expected) or not expected:
        fail("GENERATION_MEMBER_SET")
    def observed(records):
        if not isinstance(records,list) or len(records)!=len(expected):
            fail("GENERATION_READBACK_COUNT")
        result={}
        ids=set()
        for raw in records:
            row=normalize(raw)
            if row is None:
                fail("GENERATION_BLANK_RECORD")
            key=validate_review_member(row)
            rid=row["record_id"]
            if rid in ids or key in result or key not in by_key:
                fail("GENERATION_READBACK_ID_OR_KEY")
            if sha({k:row[k] for k in REVIEW_FIELDS})!=sha(by_key[key]):
                fail("GENERATION_READBACK_CONTENT_OR_MANUAL_DRIFT")
            ids.add(rid)
            result[key]=row
        if set(result)!=set(by_key):
            fail("GENERATION_READBACK_MEMBERSHIP")
        return sha(sorted(result.values(),key=lambda r:r["Source Key"]))
    first_digest=observed(first)
    if observed(second)!=first_digest:
        fail("GENERATION_READBACK_RECORD_DRIFT")
    return {"state":"GENERATION_READBACK_VERIFIED_ONLY","generation_digest":approved_digest,
            "members":len(expected),"months":len(fresh["month_totals"]),
            "publication_enabled":False,"apply_allowed":False,"source_writes":0,
            "review_writes":0,"tenant_permissions":"NOT_ATTESTED",
            "chart_membership":"NOT_TESTED","atomic_switch":"NOT_IMPLEMENTED"}


def rehearse_point_selection(members):
    """In-memory expected counts for UI checks, never a UI interaction or edit."""
    before=sha(members)
    by={}
    for row in members:
        k=validate_review_member(row)
        if k in by or type(row.get(EXCLUDE)) is not bool or not isinstance(row.get("제외 사유"),str):
            fail("UI_REHEARSAL_MEMBER_OR_MANUAL_STATE")
        by[k]=row
    if not by:
        fail("UI_REHEARSAL_NO_MEMBERS")
    months=sorted({r["Month"] for r in members})
    result={}
    for month in months:
        rows=[r for r in members if r["Month"]==month]
        keys={r["Source Key"] for r in rows}
        excluded={r["Source Key"] for r in rows if r[EXCLUDE]}
        base=member_totals(rows,excluded)
        available=sorted(keys-excluded)
        selected=base["selected"]
        if any(v["gross_unknown_count"] or v["net_unknown_count"] for v in base.values()):
            fail("UI_REHEARSAL_UNKNOWN_AMOUNT")
        # Use deterministic included keys only. Existing manual decisions
        # remain unchanged; scenario membership is private and temporary.
        trials={}
        for n in (1,2):
            if len(available)<n:
                trials[str(n)]={"state":"NOT_ENOUGH_INCLUDED_MEMBERS"}
                continue
            added=set(available[:n])
            changed=member_totals(rows,excluded|added)
            delta=member_totals([by[k] for k in added])["original"]
            expected={k:selected[k]-delta[k] for k in selected}
            if (changed["original"]!=base["original"] or changed["selected"]!=expected
                    or changed["excluded"]!={k:base["excluded"][k]+delta[k] for k in delta}):
                fail("UI_REHEARSAL_TOTAL_MISMATCH")
            # Full selection across months must subtract only the target keys.
            global_excluded={r["Source Key"] for r in members if r[EXCLUDE]}
            whole=member_totals(members,global_excluded)
            trial=member_totals(members,global_excluded|added)
            if (trial["original"]!=whole["original"]
                    or trial["selected"]!={k:whole["selected"][k]-delta[k] for k in delta}):
                fail("UI_REHEARSAL_CROSS_MONTH_DRIFT")
            restored=member_totals(rows,(excluded|added)-added)
            if restored!=base:
                fail("UI_REHEARSAL_RESTORE_MISMATCH")
            trials[str(n)]={"state":"EXPECTED_ARITHMETIC_VERIFIED",
                            "selected_after":changed["selected"]["count"],
                            "restored_selected":restored["selected"]["count"]}
        result[month]={"original_count":base["original"]["count"],
                       "excluded_count":base["excluded"]["count"],
                       "selected_count":selected["count"],"trial_exclusions":trials}
    if sha(members)!=before:
        fail("UI_REHEARSAL_MUTATION")
    return result


def frozen_ui_audit(backend,page,existing,generation):
    """Read chart configuration; prepare point expectations, not a UI attestation."""
    stamps={}
    for month,count in EXPECTED_COUNTS.items():
        rows=[r for r in existing if r["Month"]==month]
        month_stamps={r["Verified At KST"] for r in rows}
        if len(rows)!=count or len(month_stamps)!=1:
            fail("UI_FROZEN_MONTH_COUNT_OR_STAMP")
        stamps[month]=next(iter(month_stamps))
    if len(existing)!=EXPECTED_COUNT:
        fail("UI_FROZEN_SCOPE")
    if generation is None:
        fail("UI_GENERATION_NOT_READY")
    charts=specs(stamps)
    backend.verify_page(page,charts)
    return {"state":"NATIVE_CONFIG_READBACK_AND_EXPECTED_SELECTION_ONLY",
            "frozen_chart_blocks":len(charts),"frozen_metric_charts":len(charts)-1,
            "frozen_expected_points":(len(charts)-1)*len(MONTHS),
            "candidate_expected_points":(len(charts)-1)*len(generation["month_totals"]),
            "frozen_months":rehearse_point_selection(existing),
            "candidate_months":rehearse_point_selection(generation["members"]),
            "browser_click_membership":"NOT_TESTED",
            "browser_edit_restore":"NOT_TESTED","tenant_permissions":"NOT_ATTESTED",
            "publication_enabled":False,"review_writes":0,"source_writes":0}


def _read_refresh_generation(source,backend,*,audit_ui=False):
    """Read-only current-source projection preview against the existing pilot.

    A ready proposal is NOT permission to append, expose new charts, or
    replace the frozen snapshot. No backend write method is called here.
    """
    summary,ready=plan(source)
    tables,pages=backend.tables(),backend.pages()
    if named_id(tables,OFFICIAL)!=OFFICIAL_ID:
        fail("REFRESH_OFFICIAL_TABLE_ID")
    table=named_id(tables,REVIEW)
    page=named_id(pages,TITLE)
    if table!=RECOVERY_TABLE or not page or named_id(pages,LEGACY_TITLE):
        fail("REFRESH_PILOT_ID_OR_SCOPE")
    check_schema(backend.fields(table))
    raw=backend.records(table)
    existing=[]
    ids=set()
    for rec in raw:
        rid=rec.get("record_id")
        if rid in ids:
            fail("REFRESH_DUPLICATE_RECORD_ID")
        ids.add(rid)
        row=normalize(rec)
        if row is not None:
            existing.append(row)
    if not existing:
        fail("REFRESH_EXISTING_MEMBERS_REQUIRED")
    # Validate actual official rows against current canonical month totals,
    # not the hard-coded 48+42 count of the frozen pilot.
    official_rows=backend.records(OFFICIAL_ID)
    expected={}
    for month,rows in ready.items():
        evidence=evidence_rows({
            name:[r for r in source[name] if text(r,"Month")==month]
            for name in ("BI Revenue Net VAT Monthly","BI Revenue Lifecycle Monthly","Revenue Source Authority")})
        if len(evidence)!=1 or evidence[0]["Month"]!=month:
            fail("REFRESH_AUTHORITY_MISMATCH")
        expected[month]=evidence[0]
    if expected:
        verify_official(official_rows,expected,tuple(sorted(expected)))
    issued=set()
    for record in official_rows:
        fields=record.get("fields",{})
        key=plain(fields.get("Source Key"))
        match=re.fullmatch(r"INVOICE:(20\d{2}-(?:0[1-9]|1[0-2]))",key)
        if not match or match[1]<CANONICAL_START:
            continue
        if plain(fields.get("Month"))!=match[1]:
            fail("REFRESH_OFFICIAL_MONTH_KEY")
        amounts=[decimal_value(fields.get(k)) for k in OFFICIAL_METRICS[:3]]
        if any(amounts):
            if not all(amounts) or match[1] in issued:
                fail("REFRESH_OFFICIAL_ISSUED_SCOPE")
            issued.add(match[1])
    proposal,changes=review_materialization_plan(summary,ready,existing)
    # Existing and nonzero published months are mandatory. A held or
    # missing month must not silently disappear from a future live chart.
    required=issued|set(ready)|{r["Month"] for r in existing}
    held={m for m in required if m not in ready or m not in issued
          or not proposal["months"].get(m,{}).get("analysis_enabled",False)}
    for m,state in summary["months"].items():
        if m>=CANONICAL_START and state.get("state") not in (
                "NO_ISSUED_POINT","VERIFIED_PUBLISHED_MONTH_MEMBERS"):
            held.add(m)
    if tables!=backend.tables() or pages!=backend.pages():
        fail("REFRESH_CATALOG_CHANGED")
    # Ignore list order but not row values/selection. No atomic snapshot
    # claim; a future apply must re-read and bind an approved exact plan.
    def records_digest(records):
        return sha(sorted(records,key=lambda r:str(r.get("record_id",""))))
    if (records_digest(raw)!=records_digest(backend.records(table)) or
            records_digest(official_rows)!=records_digest(backend.records(OFFICIAL_ID))):
        fail("REFRESH_TARGET_OR_OFFICIAL_DRIFT")
    digest=sha({"target":table,"page":page,"existing":records_digest(raw),
                "official":records_digest(official_rows),
                "ready":sorted((r for rows in ready.values() for r in rows),
                               key=lambda r:r["Source Key"]),
                "changes":changes,"held":sorted(held)})
    # Bind a prospective separate generation to the verified exact source
    # and frozen user choices. Never export the private candidate rows.
    generation=prepare_refresh_generation(summary,ready,existing,required,digest) if ready and not held else None
    ui={}
    if audit_ui:
        ui=frozen_ui_audit(backend,page,existing,generation)
        # Re-read after the separate native configuration queries. This
        # detects observed drift, but does not claim atomicity or lock users.
        if (tables!=backend.tables() or pages!=backend.pages()
                or records_digest(raw)!=records_digest(backend.records(table))
                or records_digest(official_rows)!=records_digest(backend.records(OFFICIAL_ID))):
            fail("UI_TARGET_OR_OFFICIAL_DRIFT")
    # Never output member IDs, reasons, amounts or write payloads.
    public_months={}
    for month in sorted(required|held):
        row=dict(proposal["months"].get(month,{}))
        row["projection_ready"]=bool(row.pop("analysis_enabled",False) and month not in held)
        row["publication_enabled"]=False
        public_months[month]=row
    public={**proposal,"months":public_months,"state":"REFRESH_PREVIEW_HOLD" if held or not ready
            else "REFRESH_PREVIEW_READY","held_months":sorted(held),
            "existing_members":len(existing),
            "current_verified_members":sum(len(rows) for rows in ready.values()),
            "existing_exclusions":sum(r[EXCLUDE] for r in existing),
            "review_digest":digest,"official_positive_months":len(issued),
            "generation_digest":generation["generation_digest"] if generation else None,
            "generation_members":len(generation["members"]) if generation else 0,
            "generation_state":"PRIVATE_PREVIEW_ONLY" if generation else "HOLD",
            "target_table":table,"target_dashboard":page,
            "source_writes":0,"review_writes":0,"apply_allowed":False,
            "publication_enabled":False,"snapshot_atomic":False,
            "ui_click_edit_restore":"NOT_TESTED",
            **({"ui_readiness":ui} if audit_ui else {})}
    return public,generation


def refresh_plan(source,backend,*,audit_ui=False):
    """Public aggregate only; never return private member payloads to CLI."""
    return _read_refresh_generation(source,backend,audit_ui=audit_ui)[0]


def private_stage_transaction(read_fresh, adapter, *, approved_digest,
                              target_base, target_table):
    """Create-only transaction for an already isolated, empty target.

    This is an orchestration contract, not a public CLI or a native writer.
    read_fresh must be a trusted authenticated source reader (not a cached or
    caller-supplied manifest). The injected adapter must independently
    establish target ACL and isolation via its assert_private_target method.
    Its returned fingerprint binds the complete permission and schema state.
    No live adapter is wired until that independent evidence is available.
    No automatic retry, resume, rollback, ACL change or publication.
    """
    if (not isinstance(approved_digest,str) or not re.fullmatch(r"[0-9a-f]{64}",approved_digest)
            or not isinstance(target_base,str) or not re.fullmatch(r"[A-Za-z0-9]{10,100}",target_base)
            or target_base==BASE or not isinstance(target_table,str)
            or not re.fullmatch(r"tbl[A-Za-z0-9]+",target_table)
            or target_table in (OFFICIAL_ID,RECOVERY_TABLE)):
        fail("STAGE_APPROVAL_OR_ISOLATION")
    def current():
        preview,gen=read_fresh()
        if (preview["state"]!="REFRESH_PREVIEW_READY" or gen is None
                or preview["generation_digest"]!=approved_digest
                or gen.get("generation_digest")!=approved_digest
                or gen.get("schema")!="REVIEW_GENERATION_V1"
                or gen.get("official_table")!=OFFICIAL_ID
                or gen.get("frozen_table")!=RECOVERY_TABLE
                or sha({k:v for k,v in gen.items() if k!="generation_digest"})!=approved_digest):
            fail("STAGE_APPROVED_GENERATION_DRIFT")
        return gen
    def permission():
        proof=adapter.assert_private_target(target_base,target_table)
        # A trusted provider is required. This is a change detector, not
        # evidence inferred from a table name, user input or a bool flag.
        if not isinstance(proof,str) or not re.fullmatch(r"[0-9a-f]{64}",proof):
            fail("STAGE_PERMISSION_NOT_ATTESTED")
        return proof
    fresh=current()
    members=fresh["members"]
    expected={}
    for row in members:
        key=validate_review_member(row)
        if (set(row)!=set(REVIEW_FIELDS) or key in expected
                or type(row[EXCLUDE]) is not bool
                or not isinstance(row["\uc81c\uc678 \uc0ac\uc720"],str)):
            fail("STAGE_MEMBER_SCHEMA")
        expected[key]=row
    if not expected:
        fail("STAGE_EMPTY_GENERATION")
    proof=permission()
    check_schema(adapter.fields(target_base,target_table))
    if adapter.records(target_base,target_table)!=[]:
        fail("STAGE_TARGET_NOT_EMPTY")
    # Use the exact ordered member list. Verify each committed prefix,
    # including row identity; stop without retry on unknown outcomes.
    prefix={}
    def read_prefix(want, prior):
        observed=adapter.records(target_base,target_table)
        if not isinstance(observed,list) or len(observed)!=len(want):
            fail("STAGE_PREFIX_COUNT")
        result={}
        ids=set()
        for raw in observed:
            row=normalize(raw)
            if row is None:
                fail("STAGE_PREFIX_BLANK")
            key=validate_review_member(row)
            rid=row["record_id"]
            if (key in result or key not in want or rid in ids
                    or sha({k:row[k] for k in REVIEW_FIELDS})!=sha(want[key])
                    or (key in prior and prior[key]!=rid)):
                fail("STAGE_PREFIX_CONTENT_OR_ID")
            result[key]=rid
            ids.add(rid)
        return result
    batches=0
    for start in range(0,len(members),25):
        if permission()!=proof:
            fail("STAGE_PERMISSION_DRIFT")
        # Detect prior source/manual changes before every create. The
        # provider must read fresh source data, not return a local cache.
        current()
        want={k:expected[k] for k in prefix}
        if read_prefix(want,prefix)!=prefix:
            fail("STAGE_PREFIX_DRIFT")
        batch=members[start:start+25]
        # No retry: a network error can mean a committed write.
        adapter.create_members(target_base,target_table,batch)
        want.update((r["Source Key"],r) for r in batch)
        prefix=read_prefix(want,prefix)
        batches+=1
    if permission()!=proof:
        fail("STAGE_PERMISSION_DRIFT")
    first=adapter.records(target_base,target_table)
    # Verify complete prefix and its row IDs before the second read.
    if read_prefix(expected,prefix)!=prefix:
        fail("STAGE_PREFIX_DRIFT")
    fresh=current()
    second=adapter.records(target_base,target_table)
    if permission()!=proof:
        fail("STAGE_PERMISSION_DRIFT")
    checked=verify_refresh_generation_readback(fresh,approved_digest,target_table,first,second)
    # The first read itself must still bind the observed prefix IDs.
    if {normalize(r)["Source Key"]:r["record_id"] for r in first}!=prefix:
        fail("STAGE_FINAL_ID_DRIFT")
    return {**checked,"state":"PRIVATE_STAGE_READBACK_VERIFIED_NOT_PUBLISHED",
            "review_writes":len(members),"create_batches":batches,
            "permission_attestation":"TRUSTED_ADAPTER_REQUIRED_AND_STABLE",
            "publication_enabled":False,"source_writes":0}


def staging_permission_preflight(backend):
    """Read-only role inventory; never equate role visibility with access proof."""
    result=backend.role_inventory()
    return {"state":"STAGING_PERMISSION_REVIEW_REQUIRED",
            **result,"tenant_permissions":"NOT_ATTESTED",
            "target_permissions_proven":False,"live_adapter_enabled":False,
            "apply_allowed":False,"publication_enabled":False,"business_writes":0}



def reconcile(source,backend,mode="plan",expected_digest=""):
    if mode not in {"plan","apply","resume-empty"}:
        fail("INVALID_MODE")
    if mode!="plan" and not re.fullmatch(r"[0-9a-f]{64}",expected_digest):
        fail("REVIEWED_DIGEST_REQUIRED")
    recovery=mode=="resume-empty"
    if recovery and expected_digest!=RECOVERY_DIGEST:
        fail("RECOVERY_DIGEST_MISMATCH")
    snap=snapshot(source)
    if expected_digest and expected_digest!=snap["digest"]:
        fail("SOURCE_DIGEST_CHANGED")
    tables,pages=backend.tables(),backend.pages()
    if named_id(tables,OFFICIAL)!=OFFICIAL_ID:
        fail("OFFICIAL_TABLE_ID_MISMATCH")
    verify_official(backend.records(OFFICIAL_ID),snap["official"])
    if named_id(pages,LEGACY_TITLE):
        fail("LEGACY_OCTOBER_PILOT_REQUIRES_REVIEW")
    t,p=named_id(tables,REVIEW),named_id(pages,TITLE)
    if recovery and t!=RECOVERY_TABLE:
        fail("RECOVERY_TABLE_ID_MISMATCH")
    charts=specs(snap["stamps"])
    public={"months":list(MONTHS),"members":EXPECTED_COUNT,
            "expected_members_by_month":EXPECTED_COUNTS,
            "snapshot_verified_at_kst_by_month":snap["stamps"],
            "review_digest":snap["digest"],"official_totals_parity":True,
            "target_table":t,"target_dashboard":p,"expected_new_chart_blocks":len(charts),
            "source_writes":0,"scheduled_sync":False,
            "ui_click_edit_restore":"NOT_TESTED"}
    if (t or p) and not (recovery and t and not p):
        if not t or not p:
            if mode=="apply":
                fail("PARTIAL_TARGET_REQUIRES_REVIEW")
            detail={**public,"state":"PARTIAL_TARGET_REQUIRES_REVIEW","review_writes":0,
                    "observed_members":None,"missing_members":None}
            if t:
                try:
                    check_schema(backend.fields(t))
                    rows,blank=inspect_members(backend.records(t),snap["rows"])
                except DrilldownError:
                    print("REVENUE_REVIEW_PILOT "+canonical_json(detail),file=sys.stderr)
                    raise
                detail.update(observed_members=len(rows),missing_members=EXPECTED_COUNT-len(rows),
                              observed_by_month={m:sum(row["Month"]==m for row in rows.values())
                                                 for m in MONTHS},
                              blank_nonmember_rows=blank)
            return detail
        check_schema(backend.fields(t))
        verify=verify_members(backend.records(t),snap["rows"])
        print("REVENUE_MEMBER_READBACK "+canonical_json({**verify,"target_dashboard":p,"target_table":t}))
        backend.verify_page(p,charts)
        return {**public,**verify,"state":"EXISTING_SNAPSHOT_VERIFIED_NO_WRITES","review_writes":0}
    if mode=="plan":
        return {**public,"state":"READY_NEW_REVIEW_PILOT","review_writes":0}
    # Recheck names before binding the single approved empty table or
    # creating a fresh target. Neither mode retries an ambiguous write.
    if backend.tables()!=tables or backend.pages()!=pages:
        fail("TARGET_CATALOG_CHANGED")
    if recovery:
        backend.bind_empty_recovery_table(t)
    else:
        t=backend.create_table()
        after=backend.tables()
        if t in tables or named_id(after,REVIEW)!=t or any(after.get(k)!=v for k,v in tables.items()):
            fail("TABLE_CREATE_READBACK")
    check_schema(backend.fields(t))
    initial_records=backend.records(t)
    if (recovery and initial_records) or any(normalize(r) is not None for r in initial_records):
        fail("NEW_TABLE_NOT_EMPTY")
    for i in range(0,len(snap["rows"]),25):
        backend.create_members(t,[{**r,EXCLUDE:False,"제외 사유":""}
                                  for r in snap["rows"][i:i+25]])
    verify=verify_members(backend.records(t),snap["rows"])
    if verify["excluded"]!=0:
        fail("NEW_MANUAL_STATE_CHANGED")
    verify_official(backend.records(OFFICIAL_ID),snap["official"])
    if backend.pages()!=pages:
        fail("DASHBOARD_CATALOG_CHANGED")
    p=backend.create_page()
    now_pages=backend.pages()
    if p in pages or named_id(now_pages,TITLE)!=p or any(now_pages.get(k)!=v for k,v in pages.items()):
        fail("DASHBOARD_CREATE_READBACK")
    for chart in charts:
        backend.create_block(p,chart)
    backend.verify_page(p,charts)
    final=verify_members(backend.records(t),snap["rows"])
    verify_official(backend.records(OFFICIAL_ID),snap["official"])
    # No official chart/source edits; preserve original catalogs.
    final_tables,final_pages=backend.tables(),backend.pages()
    if (any(final_tables.get(k)!=v for k,v in tables.items()) or
        any(final_pages.get(k)!=v for k,v in pages.items()) or
        named_id(final_tables,REVIEW)!=t or named_id(final_pages,TITLE)!=p):
        fail("FINAL_CATALOG_DRIFT")
    return {**public,**final,"state":"RECOVERED_FROZEN_REVIEW_PILOT" if recovery else "CREATED_FROZEN_REVIEW_PILOT",
            "target_table":t,"target_dashboard":p,"review_writes":int(not recovery)+1+len(charts)+len(snap["rows"]),
            "review_write_unit":"new resources and records; not API requests"}


class NativeBackend:
    def __init__(self,token,root,request,runner,allow_write=False,allow_empty_recovery=False):
        if root!=ROOT:
            fail("WRONG_BASE")
        self.token=token;self.request=request;self.runner=runner
        self.allow_write=allow_write;self.write_table=None;self.created_page=None
        self.allow_empty_recovery=allow_empty_recovery

    def listing(self,path,*,page_size=100):
        out=[];seen=set();cursor=None
        for _ in range(200):
            query=urllib.parse.urlencode({"page_size":page_size,**({"page_token":cursor} if cursor else {})})
            obj=self.request("GET",path+"?"+query,self.token,action="revenue_pilot_list")
            # Feishu may omit items on an empty records table. Accept only
            # an explicit zero total on the first and terminal records page.
            if (path.endswith("/records") and cursor is None and "items" not in obj
                    and type(obj.get("total")) is int and obj["total"]==0
                    and obj.get("has_more") is False and not obj.get("page_token")):
                return []
            if not isinstance(obj.get("items"),list) or type(obj.get("has_more")) is not bool:
                resource=path.rsplit("/",1)[-1]
                fail("INCOMPLETE_LIST:"+resource+":items="+type(obj.get("items")).__name__
                     +":has_more="+type(obj.get("has_more")).__name__
                     +":zero_total="+str(type(obj.get("total")) is int and obj["total"]==0))
            out.extend(obj["items"])
            if not obj["has_more"]:
                return out
            cursor=obj.get("page_token")
            if not isinstance(cursor,str) or not cursor or cursor in seen:
                fail("PAGINATION")
            seen.add(cursor)
        fail("PAGINATION_BOUND")

    def role_inventory(self):
        """Observe metadata before selecting the supported role API; never mutate ACLs."""
        from qq_mail_ingest import SafeError

        def error_code(exc):
            match=re.search(r"_(?:HTTP|CODE)_(\d+)$",str(exc))
            return int(match[1]) if match else None

        try:
            data=self.request("GET",ROOT,self.token,action="revenue_pilot_base_metadata")
        except SafeError as exc:
            return {"base_metadata_state":"UNAVAILABLE","base_metadata_error_code":error_code(exc),
                    "role_inventory_state":"NOT_QUERIED"}
        app=data.get("app") if isinstance(data,dict) else None
        if (not isinstance(app,dict) or app.get("app_token")!=BASE
                or type(app.get("is_advanced")) is not bool):
            return {"base_metadata_state":"INCOMPLETE_OR_UNSUPPORTED","role_inventory_state":"NOT_QUERIED"}
        version=app.get("advance_version")
        observed={"base_metadata_state":"OBSERVED_ONLY","base_advanced_permission_enabled":app["is_advanced"],
                  "base_advanced_permission_version":version if version in ("v1","v2") else "UNKNOWN"}
        if not app["is_advanced"]:
            return {**observed,"role_inventory_state":"ADVANCED_PERMISSION_DISABLED"}
        if version!="v2":
            return {**observed,"role_inventory_state":"ADVANCED_VERSION_REVIEW_REQUIRED"}
        try:
            roles=self.listing("/open-apis/base/v2/apps/"+BASE+"/roles",page_size=10)
        except SafeError as exc:
            return {**observed,"role_inventory_state":"UNAVAILABLE","role_error_code":error_code(exc)}
        except DrilldownError:
            return {**observed,"role_inventory_state":"INCOMPLETE_OR_UNSUPPORTED"}
        if any(not isinstance(r,dict) or not isinstance(r.get("table_roles"),list)
               or any(not isinstance(t,dict) for t in r["table_roles"]) for r in roles):
            return {**observed,"role_inventory_state":"INCOMPLETE_OR_UNSUPPORTED"}
        return {**observed,"role_inventory_state":"OBSERVED_ONLY","custom_roles":len(roles),
                "roles_with_frozen_table":sum(any(t.get("table_id")==RECOVERY_TABLE
                    for t in r["table_roles"]) for r in roles),
                "roles_with_official_table":sum(any(t.get("table_id")==OFFICIAL_ID
                    for t in r["table_roles"]) for r in roles)}

    def tables(self):
        out={}
        for r in self.listing(ROOT+"/tables"):
            i,n=r.get("table_id"),r.get("name")
            if not isinstance(i,str) or not re.fullmatch(r"tbl[A-Za-z0-9]+",i) or i in out or not isinstance(n,str):
                fail("TABLE_CATALOG_SCHEMA")
            out[i]=n
        return out

    def pages(self):
        from native_project_center import inventory
        return {k:r["name"] for k,r in inventory(self.runner,"+dashboard-list").items()}

    def fields(self,t):
        if t==OFFICIAL_ID or not re.fullmatch(r"tbl[A-Za-z0-9]+",t):
            fail("UNAPPROVED_REVIEW_SCHEMA")
        return self.listing(ROOT+"/tables/"+t+"/fields")

    def records(self,t):
        catalog=self.tables()
        if catalog.get(t) not in (REVIEW,OFFICIAL) or (catalog.get(t)==OFFICIAL and t!=OFFICIAL_ID):
            fail("UNAPPROVED_RECORD_READ")
        return self.listing(ROOT+"/tables/"+t+"/records")

    def create_table(self):
        if not self.allow_write or self.allow_empty_recovery or self.write_table or named_id(self.tables(),REVIEW):
            fail("TABLE_WRITE_NOT_AUTHORIZED")
        result=self.request("POST",ROOT+"/tables",self.token,
            data={"table":{"name":REVIEW,"default_view_name":DEFAULT_VIEW,"fields":FIELD_SPECS}},
            action="revenue_pilot_new_table")
        t=(result.get("table") or {}).get("table_id") or result.get("table_id")
        if not isinstance(t,str) or not re.fullmatch(r"tbl[A-Za-z0-9]+",t) or t==OFFICIAL_ID:
            fail("TABLE_CREATE_ID")
        self.write_table=t
        return t

    def bind_empty_recovery_table(self,t):
        if (not self.allow_write or not self.allow_empty_recovery or self.write_table
                or t!=RECOVERY_TABLE or named_id(self.tables(),REVIEW)!=t
                or named_id(self.pages(),TITLE) or named_id(self.pages(),LEGACY_TITLE)):
            fail("RECOVERY_BIND_NOT_AUTHORIZED")
        check_schema(self.fields(t))
        page=self.request("GET",ROOT+"/tables/"+t+"/records?page_size=1",self.token,
                          action="revenue_pilot_verify_empty_table")
        if (page.get("has_more") is not False or type(page.get("total")) is not int
                or page["total"]!=0 or page.get("items",[])!=[] or page.get("page_token")):
            fail("RECOVERY_TABLE_NOT_PROVEN_EMPTY")
        self.write_table=t

    def create_members(self,t,rows):
        if not self.allow_write or t!=self.write_table or named_id(self.tables(),REVIEW)!=t:
            fail("ROW_WRITE_NOT_AUTHORIZED")
        if not 1<=len(rows)<=25:
            fail("ROW_BATCH_BOUND")
        for row in rows:
            validate_review_member(row)
            if (set(row)!=set(REVIEW_FIELDS) or row["Month"] not in MONTHS
                    or row[EXCLUDE] is not False or row["제외 사유"]!=""):
                fail("ROW_CREATE_SCOPE")
        result=self.request("POST",ROOT+"/tables/"+t+"/records/batch_create",self.token,
            data={"records":[{"fields":r} for r in rows]},action="revenue_pilot_new_members")
        records=result.get("records")
        if not isinstance(records,list) or len(records)!=len(rows):
            fail("ROW_CREATE_UNVERIFIED")

    def create_page(self):
        from native_project_center import response_entity,dashboard_identity
        if not self.allow_write or not self.write_table or self.created_page or named_id(self.pages(),TITLE):
            fail("DASHBOARD_WRITE_NOT_AUTHORIZED")
        r=response_entity(self.runner("+dashboard-create","--base-token",BASE,"--name",TITLE),"dashboard")
        if r.get("name")!=TITLE:
            fail("DASHBOARD_CREATE_NAME")
        self.created_page=dashboard_identity(r)
        return self.created_page

    def create_block(self,p,chart):
        from native_project_center import inventory,response_entity
        from native_overview_dashboard import block_id,encoded
        if not self.allow_write or p!=self.created_page or named_id(self.pages(),TITLE)!=p:
            fail("CHART_WRITE_NOT_AUTHORIZED")
        current=inventory(self.runner,"+dashboard-block-list",p)
        if any(r.get("name")==chart["name"] for r in current.values()):
            fail("DUPLICATE_CHART")
        if chart["type"]!="text" and chart["data_config"].get("table_name")!=REVIEW:
            fail("CHART_WRONG_SOURCE")
        r=response_entity(self.runner("+dashboard-block-create","--base-token",BASE,
            "--dashboard-id",p,"--name",chart["name"],"--type",chart["type"],
            "--data-config",encoded(chart["data_config"]),"--position",encoded(chart["position"])),"block")
        if block_id(r) in current or r.get("name")!=chart["name"] or r.get("type")!=chart["type"]:
            fail("CHART_CREATE_READBACK")

    def verify_page(self,p,charts):
        from native_project_center import inventory,response_entity,dashboard_identity
        from native_overview_dashboard import block_id,config_patch
        r=response_entity(self.runner("+dashboard-get","--base-token",BASE,"--dashboard-id",p),"dashboard")
        if dashboard_identity(r)!=p or r.get("name")!=TITLE:
            fail("DASHBOARD_ID_MISMATCH")
        current=inventory(self.runner,"+dashboard-block-list",p)
        if len(current)!=len(charts):
            fail("CHART_COUNT_MISMATCH")
        differences=[]
        for chart in charts:
            hits=[i for i,r in current.items() if r.get("name")==chart["name"]]
            if len(hits)!=1:
                fail("CHART_NAME_MISMATCH")
            bid=hits[0]
            r=response_entity(self.runner("+dashboard-block-get","--base-token",BASE,
                "--dashboard-id",p,"--block-id",bid),"block")
            if block_id(r)!=bid or r.get("name")!=chart["name"] or r.get("type")!=chart["type"]:
                fail("CHART_IDENTITY_MISMATCH")
            actual=r.get("data_config")
            expected=chart["data_config"]
            if not isinstance(actual,dict):
                differences.append({"chart":chart["name"],"data_config":type(actual).__name__})
                continue
            changed=config_patch(chart_readback_config(actual,chart),expected)
            if changed:
                differences.append({"chart":chart["name"],"keys":sorted(changed),
                    "observed":chart_diagnostic({k:actual.get(k) for k in changed},canonical_json(expected))})
        if differences:
            print("REVENUE_CHART_READBACK "+canonical_json({"dashboard":p,"blocks":len(current),
                  "matching":len(charts)-len(differences),"differences":differences}))
            fail("CHART_CONFIG_MISMATCH")


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--mode",choices=("plan","refresh-plan","ui-audit","staging-preflight","apply","resume-empty"),default="plan")
    parser.add_argument("--expected-digest",default="")
    args=parser.parse_args()
    if os.environ.get("FEISHU_BASE_APP_TOKEN")!=BASE:
        fail("WRONG_BASE")
    writing=args.mode in ("apply","resume-empty")
    if writing and (os.environ.get("GITHUB_REF")!="refs/heads/main" or
            os.environ.get("GITHUB_EVENT_NAME")!="workflow_dispatch" or
            not re.fullmatch(r"[0-9a-f]{64}",args.expected_digest)):
        fail("APPLY_REQUIRES_REVIEWED_MAIN_DISPATCH")
    from sales_metrics_sync import sheets_session
    from qq_mail_ingest import auth,api
    from native_dashboard_cli import cli
    source=read_sources(sheets_session())
    token,root=auth()
    backend=NativeBackend(token,root,api,cli,allow_write=writing,
                          allow_empty_recovery=args.mode=="resume-empty")
    if args.mode=="staging-preflight":
        if args.expected_digest:
            fail("STAGING_PREFLIGHT_DIGEST_NOT_ACCEPTED")
        preview=refresh_plan(source,backend,audit_ui=True)
        print("REVENUE_STAGING_PREFLIGHT "+canonical_json({
            **staging_permission_preflight(backend),
            "generation_members":preview["generation_members"],
            "generation_digest":preview["generation_digest"],
            "refresh_state":preview["state"]}))
        if preview["state"]!="REFRESH_PREVIEW_READY":
            fail("STAGING_PREFLIGHT_SOURCE_HOLD")
        return
    if args.mode in ("refresh-plan","ui-audit"):
        if args.expected_digest:
            fail("REFRESH_PREVIEW_DIGEST_NOT_ACCEPTED")
        result=refresh_plan(source,backend,audit_ui=args.mode=="ui-audit")
        print("REVENUE_REVIEW_REFRESH_PREVIEW "+canonical_json(result))
        if result["state"]!="REFRESH_PREVIEW_READY":
            fail("REFRESH_PREVIEW_HOLD")
        return
    result=reconcile(source,backend,args.mode,args.expected_digest)
    print("REVENUE_REVIEW_PILOT "+canonical_json(result))
    if result["state"]=="PARTIAL_TARGET_REQUIRES_REVIEW":
        fail("PARTIAL_TARGET_REQUIRES_REVIEW")


if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("REVENUE_REVIEW_PILOT_FAILED "+(str(exc) if isinstance(exc,DrilldownError)
                                              else type(exc).__name__),file=sys.stderr)
        sys.exit(1)
