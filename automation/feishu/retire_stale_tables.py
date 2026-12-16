#!/usr/bin/env python3
"""Delete Sales Base tables and dashboards that no workflow keeps current.

plan (default): read-only; reports which allowlisted items still exist, their row
counts, and that the Weekly Quote chart is on the overview dashboard.
apply: deletes only the exact allowlist below (table ID AND name must match;
dashboard ID AND name must match). Deletion cannot be undone in Feishu.
Logs carry table/dashboard names and counts only, never record content.
"""
import json
import os
import subprocess
import sys

BASE = "IpMkbUD0vaFqtYs93a3csXtdn1b"
OVERVIEW = "blkzYT2OAVQssL3Y"  # Novogene 전체 현황
MARK = "[삭제 예정] "

# (table id, table name). Reviewed 2026-12-16: no workflow updates them.
TABLES = [
    ("tblvAmPu7fpHHta1", "Revenue Invoice Review"),
    ("tblIy2hhOEGNw34E", "프로젝트 운영 · 진행 중 (Quote)"),
    ("tblhfb6lQJst2gR7", "프로젝트 운영 · 완료·결제 (Quote)"),
    ("tblPr7ROGnmfWNI5", "Automation Run History"),
]
# Old pages no code writes since both trend charts moved to the overview.
DASHBOARDS = [
    ("blkagqTkkxI8dd8c", "Novogene 통합 운영 대시보드"),
    ("blkDo2hZZajDNR87", "Novogene · Weekly Quote 그래프"),
    ("blk6h2KPqrSzEAlG", "Novogene · 월별 Revenue 그래프"),
    ("blk1nfNHczb1BOb1", "Novogene · 월별 Revenue 취소 조정"),
    ("blkGO6odxppdmI5v", "Novogene 결제 관리 대시보드"),
    ("blkBnXKdn9fxWBEm", "Novogene X 프로젝트 운영 대시보드"),
    ("blkZZqYLYjJqPKwZ", "Novogene 프로젝트 관리 센터"),
    ("blk4UhauLKTOVf1d", "Revenue 집계 검토 · 2026-10~11 스냅샷"),
]
WIDGETS = [(OVERVIEW, MARK + "SIF 상태", "pie")]
WEEKLY_CHART = "KOREA · Weekly Quote · 완료 4주 + 이번 주 (Count + 계산 K USD)"


def cli(*args):
    p = subprocess.run(["lark-cli", "base", *args, "--base-token", BASE,
                        "--as", "bot", "--format", "json"],
                       text=True, capture_output=True, timeout=90)
    if p.returncode:
        raise RuntimeError("RETIRE_CLI_FAILED_" + args[0].lstrip("+"))
    out = p.stdout.strip()
    return json.loads(out[out.find("{"):]) if "{" in out else {}


def walk(node, keys):
    """Yield (id, name, node) for dicts carrying one of the id keys and a name."""
    if isinstance(node, dict):
        ident = next((node[k] for k in keys if isinstance(node.get(k), str)), None)
        if ident and isinstance(node.get("name"), str):
            yield ident, node["name"], node
        for v in node.values():
            yield from walk(v, keys)
    elif isinstance(node, list):
        for v in node:
            yield from walk(v, keys)


def tables():
    return {i: n for i, n, _ in walk(cli("+table-list"), ("table_id", "id"))
            if i.startswith("tbl")}


def dashboards():
    return {i: n for i, n, _ in walk(cli("+dashboard-list"), ("dashboard_id", "id"))
            if i.startswith("blk")}


def widgets(dash):
    found = {}
    for i, n, node in walk(cli("+dashboard-block-list", "--dashboard-id", dash),
                           ("block_id", "id")):
        if i != dash and i.startswith(("cht", "blk")):
            found.setdefault(i, (n, node.get("type")))
    return found


def row_count(tid):
    resp = cli("+record-list", "--table-id", tid, "--limit", "200")
    data = resp.get("data", resp)
    total = data.get("total") if isinstance(data, dict) else None
    if isinstance(total, int):
        return str(total)
    items = data.get("items") or data.get("records") if isinstance(data, dict) else None
    return (str(len(items)) + ("+" if data.get("has_more") else "")) if isinstance(items, list) else "?"


def targets():
    live_t, live_d = tables(), dashboards()
    t_hits, d_hits = [], []
    for tid, name in TABLES:
        now = live_t.get(tid)
        if now is None:
            print("TABLE_ALREADY_GONE name=" + name)
        elif now != name:
            raise RuntimeError("RETIRE_TABLE_NAME_MISMATCH_" + tid)
        else:
            t_hits.append((tid, name))
    for did, name in DASHBOARDS:
        now = live_d.get(did)
        if now is None:
            print("DASHBOARD_ALREADY_GONE name=" + name)
        elif now not in (name, MARK + name):
            raise RuntimeError("RETIRE_DASHBOARD_NAME_MISMATCH_" + did)
        else:
            d_hits.append((did, now))
    w_hits = []
    for dash, name, typ in WIDGETS:
        hits = [i for i, (n, t) in widgets(dash).items() if n == name and t == typ]
        if len(hits) > 1:
            raise RuntimeError("RETIRE_WIDGET_AMBIGUOUS")
        if not hits:
            print("WIDGET_ALREADY_GONE name=" + name)
        w_hits += [(dash, hits[0], name)] if hits else []
    return t_hits, d_hits, w_hits


def weekly_chart():
    hits = [i for i, (n, t) in widgets(OVERVIEW).items() if n == WEEKLY_CHART]
    if len(hits) != 1:
        raise RuntimeError("WEEKLY_CHART_ON_OVERVIEW_" + str(len(hits)))
    data = cli("+dashboard-block-get-data", "--block-id", hits[0])
    rows = next((v for k, v in walk_lists(data) if k == "main_data"), [])
    print("WEEKLY_CHART_PRESENT dashboard=Novogene 전체 현황 points=" + str(len(rows)))


def walk_lists(node):
    if isinstance(node, dict):
        for k, v in node.items():
            if isinstance(v, list):
                yield k, v
            yield from walk_lists(v)
    elif isinstance(node, list):
        for v in node:
            yield from walk_lists(v)


def main():
    if os.environ.get("FEISHU_BASE_APP_TOKEN") != BASE:
        raise RuntimeError("RETIRE_REFUSE_OTHER_BASE")
    mode = os.environ.get("FEISHU_RETIRE_MODE", "plan")
    if mode not in {"plan", "apply"}:
        raise RuntimeError("RETIRE_BAD_MODE")
    t_hits, d_hits, w_hits = targets()
    for tid, name in t_hits:
        print("TABLE_TO_DELETE name=" + name + " rows=" + row_count(tid))
    for _, name in d_hits:
        print("DASHBOARD_TO_DELETE name=" + name)
    for _, _, name in w_hits:
        print("WIDGET_TO_DELETE name=" + name)
    weekly_chart()
    if mode == "plan":
        print("RETIRE_PLAN_PASS tables=%d dashboards=%d widgets=%d writes=0"
              % (len(t_hits), len(d_hits), len(w_hits)))
        return
    for dash, bid, name in w_hits:
        cli("+dashboard-block-delete", "--dashboard-id", dash, "--block-id", bid, "--yes")
        print("DELETED_WIDGET name=" + name)
    for did, name in d_hits:
        cli("+dashboard-delete", "--dashboard-id", did, "--yes")
        print("DELETED_DASHBOARD name=" + name)
    for tid, name in t_hits:
        cli("+table-delete", "--table-id", tid, "--yes")
        print("DELETED_TABLE name=" + name)
    left_t, left_d = tables(), dashboards()
    left_w = widgets(OVERVIEW)
    still = ([t for t, _ in TABLES if t in left_t] + [d for d, _ in DASHBOARDS if d in left_d]
             + [b for _, b, _ in w_hits if b in left_w])
    if still:
        raise RuntimeError("RETIRE_READBACK_STILL_PRESENT_" + str(len(still)))
    weekly_chart()
    print("RETIRE_APPLY_PASS tables=%d dashboards=%d widgets=%d"
          % (len(t_hits), len(d_hits), len(w_hits)))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        reason = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        print("RETIRE_FAILED=" + reason, file=sys.stderr)
        sys.exit(1)
