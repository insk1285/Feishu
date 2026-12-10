#!/usr/bin/env python3
"""Read-only, source-derived Quote list on the Weekly native dashboard.

Dashboard CLI does not support creating interactive Grid view blocks.
Use actual Feishu records for preview and link to the same editable View.
"""
import collections
import os
import re
from pathlib import Path
from decimal import Decimal as D
from weekly_quote_live_chart import matches_live, pending_live, dec, AMOUNT_FIELD, SUMMARY_TABLE
from weekly_quote_review import PENDING_AMOUNT, TOTAL_AMOUNT
from qq_mail_ingest import SafeError,auth,list_all,plain_field
from setup_sales_web import list_views
from sales_native_home import table_map,target_path
from weekly_quote_review import checkbox

TABLE="Weekly Quote Review"
VIEW="그래프 연동 · 최근 5주 검토"
BLOCK_NAME="실제 Quote 목록 · 최근 5주 (체크 상태)"
WINDOW="RECENT_4_PLUS_CURRENT"
MAX_ENTRIES=90
MAX_TEXT=26000

def val(fields,key,limit=85):
    s=plain_field(fields.get(key)).replace("|","/").replace("\r"," ").replace("\n"," ").strip()
    return s[:limit]+("…" if len(s)>limit else "") if s else "-"

def extract(records):
    seen=set()
    rows=[]
    for item in records:
        f=item.get("fields") or {}
        if val(f,"Chart Window")!=WINDOW:
            continue
        key=val(f,"Source Key")
        if not key.startswith("QUOTE_REVIEW:a0P") or key in seen:
            raise SafeError("QUOTE_PREVIEW_DUPLICATE_OR_MISSING_ID")
        seen.add(key)
        week=val(f,"Week Start")
        if not re.fullmatch(r"20\d\d-\d\d-\d\d",week):
            raise SafeError("QUOTE_PREVIEW_INVALID_WEEK")
        rows.append((week,val(f,"Approval KST",28),key,f))
    if not rows:
        raise SafeError("QUOTE_PREVIEW_NO_RECENT_RECORDS")
    rows.sort(key=lambda x:(x[0],x[1],x[2]),reverse=True)
    if len({x[0] for x in rows})>5:
        raise SafeError("QUOTE_PREVIEW_WINDOW_OVER_FIVE_WEEKS")
    return rows

def display_number(value):
    formatted = format(value, "f")
    return formatted.rstrip("0").rstrip(".") if "." in formatted else formatted


def weekly_kpis(records):
    result = {}
    for record in records:
        f = record.get("fields") or {}
        if val(f, "Chart Window") != WINDOW:
            continue
        week = val(f, "Week Start")
        if not re.fullmatch(r"20\d\d-\d\d-\d\d", week) or week in result:
            raise SafeError("QUOTE_PREVIEW_KPI_WEEK_INVALID_OR_DUPLICATE")
        result[week] = f
    if len(result) != 5:
        raise SafeError("QUOTE_PREVIEW_KPI_EXPECT_FIVE_WEEKS")
    return result


def currency_pair(group, kpi):
    """Reuse both source-backed KPI units and the recorded reporting FX.

    A changed checkbox, missing amount or mismatched KPI is not zero.
    """
    if kpi is None:
        return "금액 검증 대기"
    included = [f for f in group if matches_live(f)]
    if (dec(kpi.get("Approved Quote Count")) != len(group) or
            dec(kpi.get("Included Quote Count")) != len(included)):
        return "금액 검증 대기 (KPI/원본 건수 불일치)"
    prices = [dec(f.get(AMOUNT_FIELD)) for f in included]
    known = [v for v in prices if v is not None]
    usd = dec(kpi.get("Calculated Quote Value K USD"))
    krw = dec(kpi.get("Calculated Quote Value M KRW FX"))
    fx = dec(kpi.get("Reporting KRW Per USD"))
    if not known or usd is None or krw is None or fx is None or fx <= 0:
        return "금액 미확인" if included else "금액 없음 (합산 대상 0건)"
    # Per-quote chart amounts and weekly totals are rounded to 4 decimals.
    if (abs(sum(known, D(0)) - usd) > max(D("0.01"), D("0.00005") * len(known))
            or abs(krw - usd * fx / 1000) > max(D("0.0002"), fx * D("0.0000001") + D("0.0001"))):
        return "금액 검증 대기 (통화/원본 합계 불일치)"
    suffix = " / 부분 집계 " + str(len(known)) + "/" + str(len(included)) + "건" if len(known) < len(included) else ""
    return (display_number(krw) + " M KRW (" + display_number(usd) + " K USD)"
            + " / 1 USD=" + display_number(fx) + " KRW" + suffix)


def pending_summary(group,kpi):
    members=[f for f in group if matches_live(f) or pending_live(f)]
    pending=[f for f in members if pending_live(f)]
    prices=[dec(f.get(TOTAL_AMOUNT)) for f in members]
    known=[v for v in prices if v is not None]
    missing=len(prices)-len(known)
    fx=dec(kpi.get("Reporting KRW Per USD")) if kpi else None
    result="검증 대기 "+str(len(pending))+"건"
    if missing:
        result+=" / 검증 대기 포함 총액 미확인 (점선 미표시)"
        if known and fx is not None and fx>0:
            usd=sum(known,D(0))
            result+=" / 확인된 금액 "+display_number((usd*fx/1000).quantize(D("0.0001")))+" M KRW ("+display_number(usd)+" K USD)"
        result+=" / 금액 미확인 "+str(missing)+"건"
    elif known and fx is not None and fx>0:
        usd=sum(known,D(0))
        result+=" / 검증 대기 포함 총액 "+display_number((usd*fx/1000).quantize(D("0.0001")))+" M KRW ("+display_number(usd)+" K USD)"
    elif members:
        result+=" / 검증 대기 포함 총액 미확인 (점선 미표시)"
    else:
        result+=" / 합산 대상 없음"
    return result


def render(rows,link,kpis=None):
    """Operational summary, NOT a fake editable markdown grid.

    A real edit/popup route now exists in 00 영업 홈 > 바로가기 > 바로 편집.
    Avoid raw pseudo-checkboxes and markdown links that Feishu renders inert.
    """
    if not link.startswith("https://ocnz4cb25scn.feishu.cn/base/") or "&view=vew" not in link:
        raise SafeError("QUOTE_PREVIEW_INVALID_EDITABLE_LINK")
    if len(rows)>MAX_ENTRIES:
        raise SafeError("QUOTE_PREVIEW_TOO_MANY_RECORDS_REFUSE_SILENT_TRUNCATION")
    headings=[
        "## 실제 Quote 검토 · 편집 방법",
        "**이 대시보드의 텍스트 요약은 읽기 전용입니다. 체크박스나 셀을 여기서 수정할 수 없습니다.**",
        "**수정하려면:** 00 영업 홈 → 바로가기 → WEEKLY_TREND 행 → 파란색 '✎ Weekly Quote 편집 · 합산 제외' 클릭",
        "해당 버튼은 실제 Feishu 'Weekly Quote Review'의 최근 5주 그리드를 엽니다.",
        "그리드에서 '합산 제외' 체크박스를 수정하거나 Quote Name 셀 오른쪽의 아이콘으로 상세 팝업을 열어 수정할 수 있습니다.",
        "Active 미확인 견적은 검증 대기 건수에 표시합니다. 하나라도 합산 대상 금액이 없으면 주간 총액은 미확인이며 점선은 표시하지 않습니다. Native 그래프의 총액 계열은 빈값 표시 검증 전까지 보류합니다. 금액은 예상 견적이며 실제 Revenue가 아닙니다.",
        "",
        "### 최근 5주 원본 건수 및 금액 · M KRW (K USD) (읽기 전용 요약)",
    ]
    grouped=collections.defaultdict(list)
    for week,_,_,fields in rows:
        grouped[week].append(fields)
    kpis = kpis or {}
    if kpis and not set(grouped).issubset(kpis):
        raise SafeError("QUOTE_PREVIEW_REVIEW_WEEK_NOT_IN_KPI")
    for week in sorted(set(grouped) | set(kpis), reverse=True):
        group=grouped[week]
        included=sum(matches_live(f) for f in group)
        excluded=sum(checkbox(f.get("합산 제외")) for f in group)
        kpi=kpis.get(week)
        approved = str(len(group)) if kpi is None or dec(kpi.get("Approved Quote Count")) == len(group) else "미확인"
        headings.append(
            "- "+week+" 시작: 승인 "+approved+"건 / 합산 "+str(included)+
            "건 / 체크 제외 "+str(excluded)+"건 / "+currency_pair(group,kpi)+" / "+pending_summary(group,kpi)
        )
    headings.append("")
    headings.append("그래프는 원본 Quote Review의 합산 제외 체크를 직접 반영합니다. "
                    "반면 이 읽기 전용 설명과 Weekly Quote KPI 집계표는 다음 데이터 동기화 시 갱신됩니다.")
    result=chr(10).join(headings)
    if len(result)>MAX_TEXT:
        raise SafeError("QUOTE_PREVIEW_TEXT_LIMIT_EXCEEDED")
    return result

def read_preview():
    token,root=auth()
    catalog=table_map(token,root)
    tid=catalog.get(TABLE)
    if not tid:
        raise SafeError("QUOTE_PREVIEW_TABLE_MISSING")
    path=target_path(root,tid)
    view=list_views(token,path).get(VIEW)
    if not view:
        raise SafeError("QUOTE_PREVIEW_EDITABLE_VIEW_MISSING")
    link="https://ocnz4cb25scn.feishu.cn/base/IpMkbUD0vaFqtYs93a3csXtdn1b?table="+tid+"&view="+view
    records=list_all(path+"/records",token,"weekly_quote_dashboard_preview")
    rows=extract(records)
    kpi_id=catalog.get(SUMMARY_TABLE)
    if not kpi_id:
        raise SafeError("QUOTE_PREVIEW_KPI_TABLE_MISSING")
    kpis=weekly_kpis(list_all(target_path(root,kpi_id)+"/records",token,"weekly_quote_currency_kpi"))
    result=render(rows,link,kpis)
    from weekly_quote_stacked_visual import aggregate, render_svg
    chart=aggregate(rows,kpis)
    missing=sum(row["total_missing"]>0 for row in chart)
    if any(row["total_missing"] and row["total"] is not None for row in chart):
        raise SafeError("WEEKLY_TOTAL_GAP_PROOF_FAILED")
    svg=render_svg(chart)
    output=os.environ.get("FEISHU_WEEKLY_QUOTE_SVG_PATH")
    if output:
        Path(output).write_text(svg,encoding="utf-8")
    print("WEEKLY_STACKED_GAP_PROOF weeks="+str(len(chart))+
          " incomplete_weeks="+str(missing)+
          " suppressed_total_points="+str(missing)+
          " native_total_series=HELD_FOR_NULL_RENDER_VERIFICATION source_writes=0",flush=True)
    lines=[line for line in result.splitlines() if line.startswith("- ")]
    paired=sum(" M KRW (" in line for line in lines)
    partial=sum("부분 집계" in line for line in lines)
    print("QUOTE_PREVIEW_DUAL_CURRENCY weeks="+str(len(kpis))+" paired="+str(paired)+
          " partial="+str(partial)+" withheld_or_empty="+str(len(kpis)-paired)+" source_writes=0",flush=True)
    print("QUOTE_PREVIEW_SOURCE_PASS rows="+str(len(rows))+
          " weeks="+str(len(set(x[0] for x in rows)))+
          " latest="+rows[0][0]+" edits_to_source=0",flush=True)
    print("QUOTE_PREVIEW_EDITABLE_URL="+link,flush=True)
    return result
