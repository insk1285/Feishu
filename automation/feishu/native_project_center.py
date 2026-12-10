#!/usr/bin/env python3
"""Provision a project-only native dashboard, without duplicating records.

Plan/verify are read-only. Apply creates missing components only. An existing
page requires its reviewed ID. Repair-sort can set only the missing sort on
the reviewed outstanding chart. Source records and views are never written.
"""
import argparse
import math
import os
import re
import sys

from native_dashboard_cli import BASE, TABLE, cli, collect, validate_dashboard_layout
from native_overview_dashboard import (
    SOURCE_TABLE_IDS, block_id, config_patch, encoded, verify_source_schema,
)
from project_data_checks import COVERAGE, CURRENT, CARRYOVER

TABLE_ID = SOURCE_TABLE_IDS[TABLE]

TITLE = "[삭제 예정] Novogene 프로젝트 관리 센터"  # retired; delete by hand
OUTSTANDING_CHART = "상태별 미수금 (M KRW)"
MODES = ("plan", "verify", "apply", "repair-sort", "view-order")
LEGACY_PAYMENT_TITLES = {
    "내 담당 결제 확인": "결제 관리 건수",
    "내 담당 결제 상태": "결제 상태별 건수",
    "내 담당 미수금 (M KRW)": "상태별 미수금 (M KRW)",
    "내 담당 결제 위험 HIGH": "결제 위험 HIGH",
    "내 담당 입금 검증 보관 기록": "입금 검증 보관 기록",
    "내 담당 결제 이전 원본 보존": "결제 이전 원본 보존",
    "내 담당 결제 기록 미분류": "결제 기록 미분류",
}

ACTIVE, PAYMENT, ARCHIVE = "PRODUCTION_ACTIVE", "PAYMENT_FOLLOWUP", "PAID_ARCHIVED"


def cond(field, value=None, operator="is"):
    item = {"field_name": field, "operator": operator}
    if operator not in {"isEmpty", "isNotEmpty"}:
        item["value"] = value
    return item


def scope(lane, *conditions, coverage=CURRENT):
    base = [cond("Workflow Lane", lane)]
    if lane in {PAYMENT, ARCHIVE}:
        base.append(cond("Payment Owner Scope", "MY_VERIFIED"))
    # Current input membership is not a source-freshness certificate. Retained
    # rows stay visible in dedicated counts and old views, never in current KPI.
    if coverage is not None:
        base.append(cond(COVERAGE, coverage))
    return {"conjunction": "and", "conditions": [*base, *conditions]}


def spec(name, kind, config, x, y, w, h):
    return {"name": name, "type": kind, "data_config": config,
            "position": dict(x=x, y=y, w=w, h=h)}


def count(name, filt, x, y):
    return spec(name, "statistics", {
        "table_name": TABLE, "count_all": True, "filter": filt,
        "number_format": {"formatName": "digital", "precision": 0},
    }, x, y, 3, 4)


def distribution(name, field, filt, x, y, kind="bar"):
    return spec(name, kind, {
        "table_name": TABLE, "count_all": True, "filter": filt,
        "group_by": [{"field_name": field, "mode": "integrated",
                      "sort": {"type": "group", "order": "asc"}}],
    }, x, y, 6, 7)


def navigation_note():
    # Official CLI v1.0.99 text blocks do not support Markdown links.
    # Native clickable shortcuts must be verified separately in the UI.
    return (
        "# Project Management Center\n"
        "결제 집계는 모든 Sales Base 열람자에게 같은 값을 표시합니다. 원본에서 담당이 확인된 행(MY_VERIFIED)이 대상입니다.\n"
        "**업무:** Project Progress Board의 01 오늘 확인 · 00 관리 작업대 · "
        "02 관리 칸반 · 03 확인 일정\n"
        "**위험:** 04 위험 검토 · PM Risk / PM Issue / PM Recommended Action\n"
        "**데이터:** 05 연결 충돌 · 06 연결 확인 · 07 이전 원본 보존\n"
        "**상세:** 진행 중 프로젝트 · 완료 · 결제 관리 · 결제 완료 · 보관"
    )


def build_specs():
    items = [
        spec("업무 안내", "text", {"text": navigation_note()}, 0, 0, 12, 5),
        count("보드상 진행 중", scope(ACTIVE), 0, 5),
        count("자동 위험 HIGH", scope(ACTIVE, cond("PM Risk", "HIGH")), 3, 5),
        count("원본 확인 UNKNOWN", scope(ACTIVE, cond("PM Risk", "UNKNOWN")), 6, 5),
        count("결제 관리 건수", scope(PAYMENT), 9, 5),
        distribution("프로젝트 공정 분포", "Progress Phase", scope(ACTIVE), 0, 9),
        distribution("자동 위험 신호 분포", "PM Risk", scope(ACTIVE), 6, 9, "pie"),
        distribution("자동 이슈 유형", "PM Issue", scope(ACTIVE), 0, 16),
        distribution("진행 중 SIF 상태", "SIF State", scope(ACTIVE), 6, 16, "pie"),
        distribution("결제 상태별 건수", "Payment State", scope(PAYMENT), 0, 23, "pie"),
        spec(OUTSTANDING_CHART, "bar", {
            "table_name": TABLE, "filter": scope(PAYMENT),
            "series": [{"field_name": "Outstanding Balance M KRW", "rollup": "SUM"}],
            "group_by": [{"field_name": "Payment State", "mode": "integrated",
                          "sort": {"type": "value", "order": "desc"}}],
        }, 6, 23, 6, 7),
        count("위험 신호 미계산", scope(ACTIVE, cond("PM Risk", operator="isEmpty")), 0, 30),
        count("결제 위험 HIGH", scope(PAYMENT, cond("PM Risk", "HIGH")), 3, 30),
        count("입금 검증 보관 기록", scope(ARCHIVE, coverage=None), 6, 30),
        count("진행 기록 미분류", scope(ACTIVE, cond(COVERAGE, operator="isEmpty"), coverage=None), 9, 30),
        distribution("현재 입력 연결 검토", "PM Data Check", scope(ACTIVE), 0, 34, "pie"),
        distribution("현재 입력 상태 근거", "PM Status Check", scope(ACTIVE), 6, 34),
        count("진행 이전 원본 보존", scope(ACTIVE, coverage=CARRYOVER), 0, 41),
        count("결제 이전 원본 보존", scope(PAYMENT, coverage=CARRYOVER), 3, 41),
        count("결제 기록 미분류",
              scope(PAYMENT, cond(COVERAGE, operator="isEmpty"), coverage=None), 6, 41),
        spec("해석 및 범위", "text", {"text": (
            "진행·결제 지표는 마지막 동기화 입력에 포함된 행만 집계합니다. "
            "보존·미분류 기록과 보관 이력은 별도로 표시하며 입력 포함은 원본 최신성 인증이 아닙니다. "
            "CHECKED는 제한된 Quote ID/Lifecycle 검토 통과이며 H·SAM·메일·결제 전체 검증이 아닙니다. "
            "HANDOFF_SIGNAL_ONLY는 결과 또는 정산 준비 신호이며 고객 전달 증명이 아닙니다. "
            "HIGH는 확인 이슈의 조치 우선순위이며 "
            "납기 초과 판정이 아닙니다. MONITOR도 정상 납기를 보장하지 않습니다. "
            "UNKNOWN·미계산은 검토 대상입니다. 결제는 원본 담당 확인 범위에서 집계하며 "
            "미확인 잔액은 0원 확정이 아닙니다. 오늘 확인과 일정은 사람이 입력한 확인일 기준입니다."
        )}, 0, 45, 12, 6),
    ]
    validate_dashboard_layout(
        [(r["name"], r["type"], r["data_config"]) for r in items],
        {r["name"]: r["position"] for r in items},
    )
    return items


def dashboard_identity(row):
    # API identifiers are opaque; do not reject unrelated ID formats.
    values = [row[key] for key in ("dashboard_id", "id") if key in row]
    if not values or any(not isinstance(v, str) or not v for v in values):
        raise RuntimeError("PROJECT_CENTER_DASHBOARD_ID_UNREADABLE")
    if len(set(values)) != 1:
        raise RuntimeError("PROJECT_CENTER_DASHBOARD_ID_CONFLICT")
    return values[0]


def response_entity(response, key):
    rows = [r[key] for r in collect(response) if isinstance(r.get(key), dict)]
    if len(rows) != 1:
        raise RuntimeError("PROJECT_CENTER_ENTITY_RESPONSE_UNREADABLE")
    return rows[0]


def inventory(runner, operation, dashboard_id=None):
    """Require a complete items/has_more catalog."""
    result, seen, token = {}, set(), None
    while True:
        args = [operation, "--base-token", BASE, "--page-size", "100"]
        if dashboard_id:
            args += ["--dashboard-id", dashboard_id]
        if token:
            args += ["--page-token", token]
        response = runner(*args)
        envelopes = [r for r in collect(response)
                     if isinstance(r.get("items"), list) and "has_more" in r]
        if len(envelopes) != 1:
            raise RuntimeError("PROJECT_CENTER_LIST_UNREADABLE")
        listing = envelopes[0]
        for row in listing["items"]:
            if not isinstance(row, dict):
                raise RuntimeError("PROJECT_CENTER_LIST_UNREADABLE")
            ident = block_id(row) if dashboard_id else dashboard_identity(row)
            if not ident or ident in result:
                raise RuntimeError("PROJECT_CENTER_INVALID_OR_DUPLICATE_ID")
            if not dashboard_id and not isinstance(row.get("name"), str):
                raise RuntimeError("PROJECT_CENTER_DASHBOARD_NAME_UNREADABLE")
            result[ident] = row
        if listing["has_more"] is False:
            return result
        token = listing.get("page_token")
        if listing["has_more"] is not True or not isinstance(token, str) or not token or token in seen:
            raise RuntimeError("PROJECT_CENTER_INCOMPLETE_LIST")
        seen.add(token)


def locate(runner):
    rows = inventory(runner, "+dashboard-list")
    found = [ident for ident, row in rows.items() if row.get("name") == TITLE]
    if len(found) > 1:
        raise RuntimeError("PROJECT_CENTER_DUPLICATE_TITLE")
    return found[0] if found else None


def current_block_title(row):
    title = row.get("name")
    return LEGACY_PAYMENT_TITLES.get(title, title)


def readback_config(actual, target):
    """Recognize native display encodings without changing chart membership."""
    expected = target["data_config"]
    if target["type"] == "text":
        value = actual.get("text")
        if not isinstance(value, str):
            return actual
        lines = []
        for line in expected["text"].splitlines():
            rendered = re.sub(r"^#{1,6} ", "", line)
            rendered = re.sub(r"\*\*([^*]+)\*\*", r"\1", rendered)
            lines.append("(?:" + re.escape(line) + "|" + re.escape(rendered) + ")")
        if re.fullmatch(r"\s*".join(lines) + r"\s*", value):
            return {**actual, "text": expected["text"]}
        return actual
    rule = actual.get("filter")
    if not isinstance(rule, dict) or not isinstance(rule.get("conditions"), list):
        return actual
    # Only an exact singleton equivalent to the requested 'is' condition
    # gets its expected encoding. Extra conditions and keys stay visible.
    singleton = {
        encoded({**c, "value": [c["value"]]}): c for c in expected["filter"]["conditions"]
        if c.get("operator") == "is" and isinstance(c.get("value"), str)
    }
    conditions = [singleton.get(encoded(c), c) for c in rule["conditions"]]
    return {**actual, "filter": {**rule, "conditions": conditions}}


def read_managed_config(runner, ident, bid, listed_name, target):
    response = runner("+dashboard-block-get", "--base-token", BASE,
                      "--dashboard-id", ident, "--block-id", bid)
    blocks = [r["block"] for r in collect(response) if isinstance(r.get("block"), dict)]
    if len(blocks) != 1 or block_id(blocks[0]) != bid:
        raise RuntimeError("PROJECT_CENTER_BLOCK_ID_MISMATCH")
    block = blocks[0]
    if block.get("name") != listed_name or block.get("type") != target["type"]:
        raise RuntimeError("PROJECT_CENTER_BLOCK_IDENTITY_CHANGED")
    current = block.get("data_config")
    if not isinstance(current, dict):
        raise RuntimeError("PROJECT_CENTER_CONFIG_UNREADABLE")
    if target["type"] != "text" and current.get("table_name") != TABLE:
        raise RuntimeError("PROJECT_CENTER_WRONG_SOURCE")
    return current


def inspect(runner, ident, specs, diagnostics=None):
    data = runner("+dashboard-get", "--base-token", BASE, "--dashboard-id", ident)
    found = response_entity(data, "dashboard")
    if dashboard_identity(found) != ident or found.get("name") != TITLE:
        raise RuntimeError("PROJECT_CENTER_PAGE_ID_MISMATCH")
    rows = inventory(runner, "+dashboard-block-list", ident)
    managed, missing, drift = {}, [], []
    for target in specs:
        name = target["name"]
        matches = [i for i, r in rows.items() if current_block_title(r) == name]
        if len(matches) > 1:
            raise RuntimeError("PROJECT_CENTER_DUPLICATE_BLOCK")
        if not matches:
            missing.append(target)
            continue
        bid = matches[0]
        current = read_managed_config(runner, ident, bid, rows[bid].get("name"), target)
        changed = config_patch(readback_config(current, target), target["data_config"])
        if rows[bid].get("name") != name or changed:
            drift.append(name)
            if diagnostics is not None:
                from native_revenue_review_pilot import canonical_json, chart_diagnostic
                diagnostics[name] = chart_diagnostic(
                    {key: current.get(key) for key in changed}, canonical_json(target["data_config"]))
        managed[name] = bid
    return rows, managed, missing, drift


def observed_order(response):
    """Summarize the native chart result in server order; only emit counts and status."""
    data = response.get("data") if isinstance(response, dict) else None
    if not isinstance(data, dict):
        raise RuntimeError("PROJECT_CENTER_CHART_RESULT_SCHEMA")
    dims, measures, rows = (data.get(k) for k in ("dimensions", "measures", "main_data"))
    if not (isinstance(dims, list) and isinstance(measures, list) and len(dims) == len(measures) == 1
            and isinstance(dims[0], dict) and isinstance(measures[0], dict) and isinstance(rows, list)
            and dims[0].get("field_name") == "Payment State"
            and measures[0].get("field_name") == "Outstanding Balance M KRW"
            and measures[0].get("aggregation") == "sum"):
        raise RuntimeError("PROJECT_CENTER_CHART_RESULT_SCHEMA")
    dim, metric = dims[0].get("alias"), measures[0].get("alias")
    if not (isinstance(dim, str) and dim and isinstance(metric, str) and metric and dim != metric):
        raise RuntimeError("PROJECT_CENTER_CHART_RESULT_SCHEMA")
    values, groups = [], set()
    for row in rows:
        if not (isinstance(row, dict) and isinstance(row.get(dim), dict)
                and "value" in row[dim] and isinstance(row.get(metric), dict)):
            raise RuntimeError("PROJECT_CENTER_CHART_RESULT_SCHEMA")
        group, value = encoded(row[dim]["value"]), row[metric].get("value")
        if group in groups or type(value) not in (float, int) or not math.isfinite(value):
            raise RuntimeError("PROJECT_CENTER_CHART_RESULT_AMBIGUOUS")
        groups.add(group)
        values.append(value)
    order = "INSUFFICIENT_VARIATION"
    if len(set(values)) > 1:
        order = "DESCENDING" if all(a >= b for a, b in zip(values, values[1:])) else "NOT_DESCENDING"
    return {"groups": len(groups), "observed_order": order}


def reconcile(mode="plan", expected_id="", runner=cli):
    if mode not in MODES:
        raise RuntimeError("PROJECT_CENTER_BAD_MODE")
    if mode in {"repair-sort", "view-order"} and not expected_id:
        raise RuntimeError("PROJECT_CENTER_REVIEW_EXISTING_ID_FIRST")
    specs = build_specs()
    verify_source_schema(runner, [s for s in specs if s["type"] != "text"])
    ident = locate(runner)
    if expected_id and ident != expected_id:
        raise RuntimeError("PROJECT_CENTER_EXPECTED_ID_MISMATCH")
    created = False
    if not ident:
        if mode == "verify":
            raise RuntimeError("PROJECT_CENTER_PAGE_MISSING")
        if mode == "plan":
            return {"dashboard": None, "missing": len(specs), "drift": 0, "writes": 0}
        response = runner("+dashboard-create", "--base-token", BASE, "--name", TITLE)
        new_page = response_entity(response, "dashboard")
        ident = dashboard_identity(new_page)
        if new_page.get("name") != TITLE or locate(runner) != ident:
            raise RuntimeError("PROJECT_CENTER_CREATE_READBACK_FAILED")
        created = True
    diagnostics = {} if mode == "plan" else None
    rows, managed, missing, drift = inspect(runner, ident, specs, diagnostics)
    if mode == "plan":
        result = {"dashboard": ident, "missing": len(missing), "drift": len(drift), "writes": 0}
        if diagnostics:
            result["drift_details"] = diagnostics
        return result
    if mode in {"repair-sort", "view-order"}:
        if missing or (drift and drift != [OUTSTANDING_CHART]):
            raise RuntimeError("PROJECT_CENTER_CONFIG_REVIEW_REQUIRED")
        target = next(s for s in specs if s["name"] == OUTSTANDING_CHART)
        bid = managed[OUTSTANDING_CHART]
        current = read_managed_config(runner, ident, bid, OUTSTANDING_CHART, target)
        patch = config_patch(readback_config(current, target), target["data_config"])
        group = target["data_config"]["group_by"][0]
        without_sort = [{key: value for key, value in group.items() if key != "sort"}]
        if patch and (set(patch) != {"group_by"} or current.get("group_by") != without_sort):
            raise RuntimeError("PROJECT_CENTER_SORT_REPAIR_PRECONDITION")
        if mode == "view-order":
            data = runner("+dashboard-block-get-data", "--base-token", BASE, "--block-id", bid)
            return {"dashboard": ident, "missing": 0, "drift": len(drift), "writes": 0,
                    "outstanding_chart": observed_order(data)}
        if not patch:
            return {"dashboard": ident, "missing": 0, "drift": 0, "writes": 0}
        runner("+dashboard-block-update", "--base-token", BASE, "--dashboard-id", ident,
               "--block-id", bid, "--data-config", encoded(patch))
        after, final_managed, final_missing, final_drift = inspect(runner, ident, specs)
        if (not set(rows).issubset(after) or managed != final_managed or final_missing
                or final_drift or locate(runner) != ident):
            raise RuntimeError("PROJECT_CENTER_SORT_WRITE_SENT_READBACK_FAILED")
        return {"dashboard": ident, "missing": 0, "drift": 0, "writes": 1}
    if mode == "verify":
        if missing or drift:
            raise RuntimeError("PROJECT_CENTER_CONFIG_REVIEW_REQUIRED")
        return {"dashboard": ident, "missing": 0, "drift": 0, "writes": 0}
    if not created and expected_id != ident:
        raise RuntimeError("PROJECT_CENTER_REVIEW_EXISTING_ID_FIRST")
    if drift:
        raise RuntimeError("PROJECT_CENTER_CONFIG_REVIEW_REQUIRED")
    # Sequential create. Existing pages keep their UI-owned positions.
    created_ids = {}
    for target in missing:
        current = inventory(runner, "+dashboard-block-list", ident)
        # Confirm prior writes before creating another block. An invisible
        # write may be partially committed; stop rather than accumulating more.
        if not set(created_ids.values()).issubset(current) or not set(rows).issubset(current):
            raise RuntimeError("PROJECT_CENTER_READBACK_FAILED")
        if any(current[bid].get("name") != name for name, bid in created_ids.items()):
            raise RuntimeError("PROJECT_CENTER_READBACK_FAILED")
        if any(current_block_title(r) == target["name"] for r in current.values()):
            raise RuntimeError("PROJECT_CENTER_CONCURRENT_CREATE_REVIEW")
        args = ["+dashboard-block-create", "--base-token", BASE, "--dashboard-id", ident,
                "--name", target["name"], "--type", target["type"],
                "--data-config", encoded(target["data_config"])]
        if created:
            args += ["--position", encoded(target["position"])]
        response = runner(*args)
        block = response_entity(response, "block")
        bid = block_id(block)
        if bid in current or bid in created_ids.values():
            raise RuntimeError("PROJECT_CENTER_CREATE_ID_COLLISION")
        if block.get("name") != target["name"] or block.get("type") != target["type"]:
            raise RuntimeError("PROJECT_CENTER_CREATE_BLOCK_MISMATCH")
        created_ids[target["name"]] = bid
    final, final_managed, still_missing, final_drift = inspect(runner, ident, specs)
    if (still_missing or final_drift or not set(rows).issubset(final)
            or any(final_managed.get(n) != i for n, i in {**managed, **created_ids}.items())):
        raise RuntimeError("PROJECT_CENTER_READBACK_FAILED")
    if locate(runner) != ident:
        raise RuntimeError("PROJECT_CENTER_PAGE_CHANGED")
    # Report server auto-layout differences rather than move existing blocks.
    layout_review = created and any(
        final[final_managed[s["name"]]].get("position") != s["position"] for s in specs)
    return {"dashboard": ident, "missing": 0, "drift": 0,
            "writes": int(created) + len(missing), "layout_review": layout_review}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=MODES, default="plan")
    parser.add_argument("--expected-dashboard-id", default="")
    args = parser.parse_args()
    if os.environ.get("FEISHU_BASE_APP_TOKEN") != BASE:
        raise RuntimeError("PROJECT_CENTER_REFUSE_OTHER_BASE")
    output = reconcile(args.mode, args.expected_dashboard_id)
    print("PROJECT_CENTER_PASS " + encoded(output))
    # Do not fabricate a browser URL for an unverified API ID format.
    if output.get("dashboard") and output["dashboard"].startswith("blk"):
        print("PROJECT_CENTER_URL=https://ocnz4cb25scn.feishu.cn/base/" + BASE
              + "?table=" + output["dashboard"])
    print("PROJECT_CENTER_RECORD_WRITES=0")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("PROJECT_CENTER_FAILED=" + (str(exc) if isinstance(exc, RuntimeError)
              else type(exc).__name__), file=sys.stderr)
        sys.exit(1)
