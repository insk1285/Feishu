#!/usr/bin/env python3
"""Idempotent, source-backed chart dashboards for Sales Home shortcut navigation.

Only two Feishu-native dashboard containers and their own widgets may be written.
No source Feishu records, existing dashboard widgets, or sharing controls are changed.
The user-facing shortcut link is a Base dashboard block (?table=blk...), not a grid.
"""
import html
import json
import os
import re
import sys
import time
import unicodedata

from native_dashboard_cli import (BASE, CHART_SPECS, TITLE as OVERVIEW_TITLE, MONTHLY_LIST_NAME,
                                  MONTHLY_LIST_CONFIG, cli, collect, find_named, ident)
from weekly_quote_live_chart import preflight as live_quote_preflight
from qq_mail_ingest import auth, list_all, SafeError
from setup_sales_web import list_views
from sales_native_home import HOME, table_map, target_path
from quote_dashboard_preview import BLOCK_NAME,read_preview

# Two-page layout: both trend charts and their lists live on the overview
# page (전체 현황). The old graph pages are no longer written.
CHARTS = (
    ("MONTHLY_TREND","FEISHU_SHORTCUT_MONTHLY_DASHBOARD_ID",
     OVERVIEW_TITLE,
     "월별 Revenue · VAT 제외 · M KRW (K USD)",
     "월별 Revenue 표시 기준","line","Monthly Tax Invoice"),
    ("WEEKLY_TREND","FEISHU_SHORTCUT_WEEKLY_DASHBOARD_ID",
     OVERVIEW_TITLE,
     "KOREA · Weekly Quote · 완료 4주 + 이번 주 (Count + 계산 K USD)",
     "Quote 계산 기준","combo","Weekly Quote Review"),
)


def editable_quote_url():
    """Resolve existing Feishu editable view IDs, never fabricate a view link."""
    token,root=auth()
    tables=table_map(token,root)
    tid=tables.get("Weekly Quote Review")
    if not tid:
        raise SafeError("WEEKLY_DASHBOARD_REVIEW_TABLE_NOT_FOUND")
    views=list_views(token,target_path(root,tid))
    preferred=("그래프 연동 · 최근 5주 검토","전체 Quote 목록")
    name=next((n for n in preferred if views.get(n)),None)
    if not name:
        raise SafeError("WEEKLY_DASHBOARD_REVIEW_VIEW_NOT_FOUND")
    url="https://ocnz4cb25scn.feishu.cn/base/"+BASE+"?table="+tid+"&view="+views[name]
    print("WEEKLY_DASHBOARD_EDITABLE_LIST_URL="+url+" view="+name,flush=True)
    return url


def expected_components(chart_name,note_name,kind,source,detail_url=None,preview=None):
    available={name:(typ,config) for name,typ,config in CHART_SPECS}
    if chart_name not in available or note_name not in available:
        raise RuntimeError("CHART_SHORTCUT_REFERENCE_WIDGET_MISSING")
    chart_type,chart_config=available[chart_name]
    note_type,note_config=available[note_name]
    if (chart_type!=kind or note_type!="text"
            or chart_config.get("table_name")!=source
            or not chart_config.get("group_by")
            or not chart_config.get("series")):
        raise RuntimeError("CHART_SHORTCUT_REFERENCE_SOURCE_MISMATCH")
    if kind=="combo" and source=="Weekly Quote Review" and detail_url:
        note_config=dict(note_config)
        note_config["text"]=(
            "### [실제 Quote 목록 보기 · 최근 5주 / 합산 제외 체크]("+detail_url+")\n"
            "**결정할 때 필요한 기관·서비스·공정별 샘플수·참고금액·Active 증빙을 같은 목록에서 확인하세요.**\n"
            "체크한 Quote는 목록에 남고, 그래프에서는 바로 제외됩니다. "
            "그래프는 편집형 Quote 원본을 직접 조회하며 GitHub Actions 재실행이 필요하지 않습니다. Feishu 캐시 지연 시 새로고침하세요.\n"
            "수동 체크를 해제하면 Active 또는 검증 대기 계열에 다시 포함되며, Inactive는 합산되지 않습니다."
        )
    if kind=="line" and source=="Monthly Tax Invoice":
        # No long note on the overview; the native ranking lists real,
        # source-backed months under the chart.
        return ((chart_name,kind,chart_config),
                (MONTHLY_LIST_NAME,"ranking",MONTHLY_LIST_CONFIG))
    components=((chart_name,kind,chart_config),(note_name,"text",note_config))
    if kind=="combo" and preview is not None:
        components+=(BLOCK_NAME,"text",{"text":preview}),
    return components


def blocks_by_name(rows):
    found={}
    for row in collect(rows):
        name=row.get("name")
        bid=row.get("block_id") or row.get("id")
        if not isinstance(name,str) or not isinstance(bid,str):
            continue
        if not bid.startswith(("cht","blk")):
            continue
        if name in found and found[name].get("block_id")!=row.get("block_id"):
            raise RuntimeError("CHART_SHORTCUT_DUPLICATE_COMPONENT")
        found[name]=row
    return found


def normalized_preview(text):
    # Feishu may normalize line endings, NBSP, Markdown list formatting and
    # HTML line breaks. Do not normalize digits, punctuation or currency units.
    value=unicodedata.normalize("NFC",html.unescape(text))
    value=re.sub(r"<(?:br\s*/?|/p|/div|/li)>","\n",value,flags=re.I)
    value=re.sub(r"<(?:p|div|li|h[1-6]|ul|ol)(?:\s[^>]*)?>|</(?:h[1-6]|ul|ol)>","\n",value,flags=re.I)
    value=re.sub(r"</?(?:strong|b|em|i|span)(?:\s[^>]*)?>","",value,flags=re.I)
    value=value.replace("\r\n","\n").replace("\r","\n").replace("\\n","\n")
    value=value.replace("**","")
    return "\n".join(" ".join(line.split()) for line in value.splitlines() if line.strip())


def preview_week_lines(text):
    return [re.sub(r"^[-*•]\s*","",line)
            for line in normalized_preview(text).splitlines()
            if re.match(r"^(?:[-*•]\s*)?20\d\d-\d\d-\d\d\s+시작:",line)]


def preview_text_candidates(snapshot):
    for node in collect(snapshot):
        value=node.get("data_config")
        if isinstance(value,str):
            try:value=json.loads(value)
            except json.JSONDecodeError:continue
        if not isinstance(value,dict):continue
        text=value.get("text")
        if isinstance(text,str):
            yield text
        elif isinstance(text,list) and text:
            # Some native text responses return ordered paragraphs rather
            # than one Markdown string. Accept only explicit text segments.
            parts=[part if isinstance(part,str) else
                   part.get("text") if isinstance(part,dict) else None
                   for part in text]
            if all(isinstance(part,str) for part in parts):
                yield "\n".join(parts)


def flattened_preview(text):
    """Only normalize recognized presentational separators, never money."""
    text=normalized_preview(text)
    text=re.sub(r"(?m)^#{1,6}\s+","",text)
    text=re.sub(r"(?:^|\s)[-*•]\s*(?=20\d\d-\d\d-\d\d\s+시작:)"," ",text)
    return " ".join(text.split())


def joined_preview_matches(expected,stored):
    """Feishu can omit line boundaries entirely in its text readback.

    The live shape had one line, five exact weekly substrings and a character
    deficit equal to the generated newline count. Match every expected line
    in order, including all guide text and the suffix. Only whitespace at
    known boundaries and the original heading/list markers may disappear.
    Never drop or rewrite monetary tokens or accept extra weekly rows.
    """
    lines=normalized_preview(expected).splitlines()
    if not lines:
        return False
    parts=[]
    for line in lines:
        heading=re.match(r"^(#{1,6})\s+(.+)$",line)
        bullet=re.match(r"^[-*•]\s*(20\d\d-\d\d-\d\d\s+시작:.*)$",line)
        if heading:
            parts.append(r"(?:"+re.escape(heading[1])+r"\s*)?"+re.escape(heading[2]))
        elif bullet:
            parts.append(r"(?:[-*•]\s*)?"+re.escape(bullet[1]))
        else:
            parts.append(re.escape(line))
    return re.fullmatch(r"\s*"+r"\s*".join(parts)+r"\s*",
                        normalized_preview(stored)) is not None


def preview_diagnostics(expected,candidates):
    """Structural-only diagnostics; no private content or monetary values."""
    wanted=preview_week_lines(expected)
    shapes=[]
    for candidate in candidates:
        normalized=normalized_preview(candidate)
        flat=flattened_preview(candidate)
        shapes.append({
            "chars":len(candidate),"lines":len(normalized.splitlines()),
            "date_anchors":len(re.findall(r"20\d\d-\d\d-\d\d\s+시작:",normalized)),
            "exact_week_substrings":sum(line in flat for line in wanted),
            "joined_full_body_match":joined_preview_matches(expected,candidate),
            "newline_char_deficit":len(expected)-len(candidate)-expected.count("\n"),
            "currency_marker":"M KRW (K USD)" in normalized,
            "read_only_marker":"읽기 전용" in normalized,
            "checkbox_marker":"합산 제외" in normalized,
            "html_markup":bool(re.search(r"</?(?:p|div|span|li|strong|br)\b",candidate,re.I)),
        })
    return {"expected_chars":len(expected),"expected_weeks":len(wanted),
            "candidate_shapes":shapes}


def preview_readback_matches(expected,stored):
    if normalized_preview(expected)==normalized_preview(stored):
        return True
    # Flattened provider text is accepted only if the entire body agrees.
    if flattened_preview(expected)==flattened_preview(stored):
        return True
    if joined_preview_matches(expected,stored):
        return True
    wanted=preview_week_lines(expected)
    observed=preview_week_lines(stored)
    # Require all five exact weekly rows, no stale/duplicate/extra rows.
    # Guide formatting is not financial evidence; preserve its safe meaning.
    return (len(wanted)==5 and len(set(wanted))==5 and wanted==observed
            and all(marker in normalized_preview(stored) for marker in
                    ("M KRW (K USD)","읽기 전용","합산 제외")))


def verify_currency_preview(dashboard_id,block_id,expected):
    for attempt in range(4):
        if attempt:
            time.sleep((2,4,8)[attempt-1])
        snapshot=cli("+dashboard-block-get","--base-token",BASE,
                     "--dashboard-id",dashboard_id,"--block-id",block_id)
        candidates=list(preview_text_candidates(snapshot))
        if any(preview_readback_matches(expected,text) for text in candidates):
            print("CHART_SHORTCUT_CURRENCY_PREVIEW_READBACK_PASS attempts="+str(attempt+1),flush=True)
            return
        wanted=set(preview_week_lines(expected))
        matched=max((len(wanted & set(preview_week_lines(text))) for text in candidates),default=0)
        observed=max((len(preview_week_lines(text)) for text in candidates),default=0)
        # Aggregate-only diagnosis: never print private quote amounts or URLs.
        print("CHART_SHORTCUT_CURRENCY_READBACK_RETRY attempt="+str(attempt+1)
              +" candidates="+str(len(candidates))+" matched_weeks="+str(matched)
              +" observed_weeks="+str(observed)+" expected_weeks="+str(len(wanted)),flush=True)
        print("CHART_SHORTCUT_CURRENCY_READBACK_SHAPE "+json.dumps(
              preview_diagnostics(expected,candidates),sort_keys=True),flush=True)
    raise RuntimeError("CHART_SHORTCUT_CURRENCY_PREVIEW_READBACK_FAILED")


def filter_condition(row):
    # Feishu stores a single-select "is" value as a one-item list on readback
    # (we write the scalar). Treat [x] and x as the same condition; anything
    # else (multi-item lists, other operators/fields) must still match exactly.
    if not isinstance(row,dict):
        return row
    value=row.get("value")
    if isinstance(value,list) and len(value)==1 and not isinstance(value[0],(list,dict)):
        value=value[0]
    return {"field_name":row.get("field_name"),"operator":row.get("operator"),"value":value}


def quote_config_patch(current,expected):
    # Compare documented aggregation keys, not styling keys. Never rewrite a
    # matching native series on each scheduled run (preserve UI styling).
    if not isinstance(current,dict) or current.get("table_name")!=expected["table_name"]:
        raise RuntimeError("WEEKLY_COMBO_SOURCE_CONFIG_UNREADABLE")
    if current.get("count_all") is True:
        raise RuntimeError("WEEKLY_COMBO_UNEXPECTED_AGGREGATION")
    patch={}
    for key,wanted in expected.items():
        actual=current.get(key)
        if key=="series" and isinstance(actual,list) and all(isinstance(item,dict) for item in actual):
            actual=[{k:item.get(k) for k in ("field_name","rollup")} for item in actual]
        if key=="group_by" and isinstance(actual,list) and all(isinstance(item,dict) for item in actual):
            # Documented CLI defaults only, not arbitrary normalization.
            actual=[{"field_name":item.get("field_name"),"mode":item.get("mode") or "integrated",
                     "sort":{"type":(item.get("sort") or {}).get("type"),
                             "order":(item.get("sort") or {}).get("order") or "asc"}}
                    for item in actual]
        if key=="filter" and isinstance(actual,dict) and isinstance(actual.get("conditions"),list):
            actual={"conjunction":actual.get("conjunction"),"conditions":actual["conditions"]}
            ordered=lambda value: sorted((filter_condition(row) for row in value["conditions"]),
                                         key=lambda row:json.dumps(row,sort_keys=True,ensure_ascii=False))
            if actual["conjunction"]==wanted["conjunction"] and ordered(actual)==ordered(wanted):
                continue
        if actual!=wanted:
            patch[key]=wanted
    return patch


def config_diagnostics(current,expected):
    # Only known schema names and counts; no customer values/URLs/amounts.
    patch=quote_config_patch(current,expected)
    known={item["field_name"] for item in expected["series"]}
    series=current.get("series")
    series=series if isinstance(series,list) else []
    filters=current.get("filter")
    conditions=filters.get("conditions") if isinstance(filters,dict) else []
    conditions=conditions if isinstance(conditions,list) else []
    return {"different_keys":sorted(patch),
            "observed_series_count":len(series),
            "known_series_count":sum(isinstance(item,dict) and item.get("field_name") in known for item in series),
            "unsafe_total_series_present":any(isinstance(item,dict) and item.get("field_name")=="검증 대기 포함 총액 K USD" for item in series),
            "observed_filter_count":len(conditions),
            "observed_filter_value_types":[type(item.get("value")).__name__ for item in conditions if isinstance(item,dict)]}


def read_quote_combo(dashboard_id,block_id,name):
    resp=cli("+dashboard-block-get","--base-token",BASE,
             "--dashboard-id",dashboard_id,"--block-id",block_id)
    blocks=[node["block"] for node in collect(resp) if isinstance(node.get("block"),dict)]
    if len(blocks)!=1:
        raise RuntimeError("WEEKLY_COMBO_BLOCK_UNREADABLE")
    block=blocks[0]
    if (block.get("block_id") or block.get("id"))!=block_id or block.get("name")!=name or block.get("type")!="combo":
        raise RuntimeError("WEEKLY_COMBO_BLOCK_IDENTITY_MISMATCH")
    return block.get("data_config")


def reconcile_quote_series(dashboard_id,block_id,name,expected,allow_write):
    current=read_quote_combo(dashboard_id,block_id,name)
    patch=quote_config_patch(current,expected)
    if patch:
        print("WEEKLY_COMBO_DRIFT "+json.dumps(config_diagnostics(current,expected),sort_keys=True),flush=True)
    if patch and not allow_write:
        raise RuntimeError("WEEKLY_COMBO_DATA_CONFIG_DRIFT")
    if patch:
        cli("+dashboard-block-update","--base-token",BASE,
            "--dashboard-id",dashboard_id,"--block-id",block_id,
            "--data-config",json.dumps(patch,ensure_ascii=False,separators=(",",":")))
        for attempt in range(3):
            if attempt:
                time.sleep((2,5)[attempt-1])
            current=read_quote_combo(dashboard_id,block_id,name)
            if not quote_config_patch(current,expected):
                break
            print("WEEKLY_COMBO_READBACK_DRIFT attempt="+str(attempt+1)+" "+
                  json.dumps(config_diagnostics(current,expected),sort_keys=True),flush=True)
        else:
            raise RuntimeError("WEEKLY_COMBO_DATA_CONFIG_READBACK_MISMATCH")
    print("WEEKLY_COMBO_SAFE_SERIES_READBACK_PASS data_config_writes="+str(int(bool(patch)))+
          " native_total_series=HELD_FOR_NULL_RENDER_VERIFICATION native_visual_style=UI_VERIFICATION_REQUIRED",flush=True)


def verify_components(dashboard_id,expected,allow_create):
    before=cli("+dashboard-block-list","--base-token",BASE,
               "--dashboard-id",dashboard_id)
    indexed=blocks_by_name(before)
    created=0
    for name,kind,config in expected:
        existing=indexed.get(name)
        if existing:
            if existing.get("type")!=kind:
                raise RuntimeError("CHART_SHORTCUT_WIDGET_TYPE_MISMATCH")
            if kind=="combo" and config.get("table_name")=="Weekly Quote Review":
                reconcile_quote_series(dashboard_id,existing.get("block_id") or existing.get("id"),
                                       name,config,allow_create)
            elif allow_create and kind=="text":
                cli("+dashboard-block-update","--base-token",BASE,
                    "--dashboard-id",dashboard_id,
                    "--block-id",existing.get("block_id") or existing.get("id"),
                    "--data-config",json.dumps(config,ensure_ascii=False,
                                               separators=(",",":")))
            continue
        if not allow_create:
            raise RuntimeError("CHART_SHORTCUT_REQUIRED_WIDGET_MISSING")
        cli("+dashboard-block-create","--base-token",BASE,
            "--dashboard-id",dashboard_id,"--name",name,
            "--type",kind,"--data-config",
            json.dumps(config,ensure_ascii=False,separators=(",",":")))
        created+=1
    after=cli("+dashboard-block-list","--base-token",BASE,
              "--dashboard-id",dashboard_id)
    final=blocks_by_name(after)
    for name,kind,config in expected:
        if name not in final or final[name].get("type")!=kind:
            raise RuntimeError("CHART_SHORTCUT_WIDGET_READBACK_MISMATCH")
        if kind=="combo" and config.get("table_name")=="Weekly Quote Review":
            if name in indexed:
                if (final[name].get("block_id") or final[name].get("id"))!=(indexed[name].get("block_id") or indexed[name].get("id")):
                    raise RuntimeError("WEEKLY_COMBO_BLOCK_REPLACED")
            else:
                reconcile_quote_series(dashboard_id,final[name].get("block_id") or final[name].get("id"),
                                       name,config,False)
        # The current Weekly Quote panel already embeds the editable Grid URL
        # in the chart's note (no extra duplicate widget required). Verify the
        # persisted native widget content, not merely the widget name/type.
        if kind=="text" and isinstance(config,dict) and (
                "실제 Quote 목록 보기" in config.get("text","")):
            expected_text=config["text"]
            expected_url=expected_text.split("](",1)[-1].split(")",1)[0]
            block_id=final[name].get("block_id") or final[name].get("id")
            snapshot=cli("+dashboard-block-get","--base-token",BASE,
                         "--dashboard-id",dashboard_id,"--block-id",block_id)
            fields=[node.get("data_config") for node in collect(snapshot)
                    if isinstance(node.get("data_config"),(dict,str))]
            def stored_text(obj):
                if isinstance(obj,str):
                    try:obj=json.loads(obj)
                    except json.JSONDecodeError:return ""
                return str(obj.get("text","")) if isinstance(obj,dict) else ""
            if not expected_url or not any(
                    expected_url in stored_text(item) for item in fields):
                raise RuntimeError("CHART_SHORTCUT_EDITABLE_LINK_READBACK_FAILED")
            print("CHART_SHORTCUT_EDITABLE_LIST_LINK_READBACK_PASS",flush=True)
        if name==BLOCK_NAME and kind=="text" and "M KRW (K USD)" in config.get("text",""):
            block_id=final[name].get("block_id") or final[name].get("id")
            verify_currency_preview(dashboard_id,block_id,config["text"])
    return created


def ensure_graph_dashboard(title,expected,mode,dashboards):
    dashboard_id=find_named(dashboards,title)
    if not dashboard_id and mode=="apply":
        result=cli("+dashboard-create","--base-token",BASE,"--name",title)
        dashboard_id=find_named(result,title) or ident(result)
        if not dashboard_id:
            dashboard_id=find_named(cli("+dashboard-list","--base-token",BASE),title)
    if not dashboard_id:
        if mode=="plan":
            print("CHART_SHORTCUT_PLAN_MISSING="+title+" writes=0")
            return None
        raise RuntimeError("CHART_SHORTCUT_DASHBOARD_CREATE_UNVERIFIED")
    if not dashboard_id.startswith("blk"):
        raise RuntimeError("CHART_SHORTCUT_INVALID_DASHBOARD_ID")
    created=verify_components(dashboard_id,expected,mode=="apply")
    print("CHART_SHORTCUT_DASHBOARD_PASS name="+title+" widgets="+str(len(expected))
          +" created="+str(created)+" source_data_writes=0")
    return dashboard_id


def selected_charts(scope):
    if scope=="all":
        return CHARTS
    if scope=="weekly":
        return tuple(row for row in CHARTS if row[0]=="WEEKLY_TREND")
    raise RuntimeError("CHART_SHORTCUT_UNSUPPORTED_SCOPE")


def export_dashboard_ids(ids):
    env_path=os.environ.get("GITHUB_ENV")
    if not env_path:
        raise RuntimeError("CHART_SHORTCUT_GITHUB_ENV_MISSING")
    with open(env_path,"a",encoding="utf-8") as stream:
        for name,dash_id in ids.items():
            stream.write(name+"="+dash_id+"\n")


def existing_dashboard_ids(dashboards,selected):
    result={}
    for _,env_key,title,*_ in selected:
        dash_id=find_named(dashboards,title)
        if dash_id:
            if not dash_id.startswith("blk"):
                raise RuntimeError("CHART_SHORTCUT_INVALID_DASHBOARD_ID")
            result[env_key]=dash_id
    return result


def main():
    if os.environ.get("FEISHU_BASE_APP_TOKEN")!=BASE:
        raise RuntimeError("CHART_SHORTCUT_REFUSE_OTHER_BASE")
    mode=os.environ.get("FEISHU_PORTAL_MODE","plan")
    if mode not in ("plan","apply"):
        raise RuntimeError("CHART_SHORTCUT_UNSUPPORTED_MODE")
    selected=selected_charts(os.environ.get("FEISHU_SHORTCUT_CHART_SCOPE","all"))
    dashboards=cli("+dashboard-list","--base-token",BASE)
    if mode=="apply":
        # Identity is independent from chart contents. Keep existing Home
        # destinations if a content verification holds; never claim PASS.
        existing=existing_dashboard_ids(dashboards,selected)
        export_dashboard_ids(existing)
        print("CHART_SHORTCUT_IDENTITY_EXPORT count="+str(len(existing))+" content_verification=pending")
        live_quote_preflight()  # Source validation before any chart updates.
    ids={}
    for key,env_key,title,chart_name,note_name,kind,source in selected:
        detail_url=editable_quote_url() if kind=="combo" else None
        preview=read_preview() if kind=="combo" else None
        expected=expected_components(chart_name,note_name,kind,source,detail_url,preview)
        dash_id=ensure_graph_dashboard(title,expected,mode,dashboards)
        if dash_id:
            ids[env_key]=dash_id
            print("CHART_SHORTCUT_URL_"+key+"=https://ocnz4cb25scn.feishu.cn/base/"
                  +BASE+"?table="+dash_id)
    if mode=="apply":
        if len(ids)!=len(selected):
            raise RuntimeError("CHART_SHORTCUT_DASHBOARD_PAIR_INCOMPLETE")
        export_dashboard_ids(ids)
        print("CHART_SHORTCUT_LINK_EXPORT_PASS count="+str(len(ids)))


if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("CHART_SHORTCUT_FAILED="+
              (str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__),
              file=sys.stderr)
        sys.exit(1)
