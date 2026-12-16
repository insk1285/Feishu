#!/usr/bin/env python3
"""Retire dashboard widgets that graph dashboards now own. Exact allowlist only.

plan (default): read-only; prints each widget name/type/id on the two dashboards.
apply: deletes only widgets whose name AND type match the allowlist below, on the
reviewed dashboards only. Never deletes Base tables, views, records or fields.
inventory: read-only; lists every dashboard in the Base with its widgets.
mark: renames the leftovers that a person deletes by hand to "[삭제 예정] ..." so
they are easy to spot. Renames only the exact items in MARK; deletes nothing.
"""
import json
import os
import subprocess
import sys

BASE = "IpMkbUD0vaFqtYs93a3csXtdn1b"
PROJECT_DASHBOARD = "blkzYT2OAVQssL3Y"   # Novogene 전체 현황
OVERVIEW_DASHBOARD = "blkagqTkkxI8dd8c"  # Novogene 통합 운영 대시보드
PROJECT_TITLE = "Novogene 전체 현황"
MARK_PREFIX = "[삭제 예정] "
OVERVIEW_TITLE = MARK_PREFIX + "Novogene 통합 운영 대시보드"

# (dashboard, widget name, widget type) that graph dashboards own now.
RETIRE = [
    (PROJECT_DASHBOARD, "KOREA · Weekly Quote · 완료 4주 + 이번 주 (Count + 계산 K USD)", "combo"),
    (PROJECT_DASHBOARD, "Quote 계산 기준", "text"),
    (PROJECT_DASHBOARD, "월별 Revenue · VAT 제외 · M KRW (K USD)", "line"),
    (PROJECT_DASHBOARD, "월별 Revenue 표시 기준", "text"),
]
# Whole Overview page is retired; its widgets are listed so the plan shows them.

# Leftovers no code owns any more; a person deletes them by hand in Feishu.
MARK_WIDGETS = [(PROJECT_DASHBOARD, "SIF 상태", "pie")]
MARK_DASHBOARDS = [
    (OVERVIEW_DASHBOARD, "Novogene 통합 운영 대시보드"),
    # Two-page layout (전체 현황 + 프로젝트 관리): no code writes these any more.
    ("blkDo2hZZajDNR87", "Novogene · Weekly Quote 그래프"),
    ("blk6h2KPqrSzEAlG", "Novogene · 월별 Revenue 그래프"),
    ("blk1nfNHczb1BOb1", "Novogene · 월별 Revenue 취소 조정"),
    ("blkGO6odxppdmI5v", "Novogene 결제 관리 대시보드"),
    ("blkBnXKdn9fxWBEm", "Novogene X 프로젝트 운영 대시보드"),
    ("blkZZqYLYjJqPKwZ", "Novogene 프로젝트 관리 센터"),
    ("blk4UhauLKTOVf1d", "Revenue 집계 검토 · 2026-10~11 스냅샷"),
]


def cli(*args):
    p = subprocess.run(["lark-cli", "base", *args, "--as", "bot", "--format", "json"],
                       text=True, capture_output=True, timeout=70)
    if p.returncode:
        raise RuntimeError("RETIRE_CLI_FAILED_" + args[0])
    out = p.stdout.strip()
    return json.loads(out[out.find("{"):]) if out else {}


def items(resp):
    found = []
    def walk(node):
        if isinstance(node, dict):
            if "block_id" in node or "id" in node:
                found.append(node)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(resp)
    return found


def widgets(dashboard):
    rows = items(cli("+dashboard-block-list", "--base-token", BASE, "--dashboard-id", dashboard))
    out = {}
    for r in rows:
        ident = r.get("block_id") or r.get("id")
        if (isinstance(ident, str) and ident.startswith(("cht", "blk")) and r.get("name")
                and ident != dashboard):
            out.setdefault(ident, (r.get("name"), r.get("type")))
    return out


def main():
    if os.environ.get("FEISHU_BASE_APP_TOKEN") != BASE:
        raise RuntimeError("RETIRE_REFUSE_OTHER_BASE")
    mode = os.environ.get("FEISHU_RETIRE_MODE", "plan")
    if mode not in {"plan", "apply", "mark", "inventory"}:
        raise RuntimeError("RETIRE_BAD_MODE")
    if mode == "inventory":
        for dash, title in sorted(dashboard_names().items(), key=lambda x: x[1]):
            found = widgets(dash)
            print("DASHBOARD name=" + title + " id=" + dash + " widgets=" + str(len(found)))
            for ident, (name, typ) in sorted(found.items(), key=lambda x: str(x[1])):
                print("  WIDGET name=" + str(name) + " type=" + str(typ))
        print("INVENTORY_PASS writes=0")
        return
    for dash, title in ((PROJECT_DASHBOARD, PROJECT_TITLE), (OVERVIEW_DASHBOARD, OVERVIEW_TITLE)):
        for ident, (name, typ) in sorted(widgets(dash).items(), key=lambda x: str(x[1])):
            print("WIDGET dashboard=" + title + " name=" + str(name) + " type=" + str(typ) +
                  " id=" + ident)
    if mode == "mark":
        mark()
        return
    targets = []
    for dash, name, typ in RETIRE:
        for ident, (wname, wtype) in widgets(dash).items():
            if wname == name and wtype == typ:
                targets.append((dash, ident, name))
    print("RETIRE_MATCHED=" + str(len(targets)) + " of " + str(len(RETIRE)) + " allowlisted")
    if mode == "plan":
        print("RETIRE_PLAN_PASS writes=0")
        return
    for dash, ident, name in targets:
        cli("+dashboard-block-delete", "--base-token", BASE, "--dashboard-id", dash,
            "--block-id", ident, "--yes")
        print("RETIRED_WIDGET name=" + name)
    left = [n for n, _ in widgets(PROJECT_DASHBOARD).values()]
    still = [n for _, _, n in RETIRE if n in left]
    if still:
        raise RuntimeError("RETIRE_READBACK_STILL_PRESENT_" + str(len(still)))
    print("RETIRE_APPLY_PASS removed=" + str(len(targets)) + " customer_rows_written=0")


def dashboard_names():
    found = {}
    def walk(node):
        if isinstance(node, dict):
            ident = node.get("dashboard_id") or node.get("id")
            if isinstance(ident, str) and ident.startswith("blk") and node.get("name"):
                found.setdefault(ident, node["name"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(cli("+dashboard-list", "--base-token", BASE))
    return found


def mark():
    renamed = 0
    for dash, name, typ in MARK_WIDGETS:
        current = widgets(dash)
        if any(n == MARK_PREFIX + name and t == typ for n, t in current.values()):
            print("MARK_ALREADY name=" + MARK_PREFIX + name)
            continue
        hits = [i for i, (n, t) in current.items() if n == name and t == typ]
        if not hits:
            print("MARK_GONE name=" + name)  # deleted by retire_stale_tables.py
            continue
        if len(hits) != 1:
            raise RuntimeError("MARK_WIDGET_MATCHED_" + str(len(hits)))
        cli("+dashboard-block-update", "--base-token", BASE, "--dashboard-id", dash,
            "--block-id", hits[0], "--name", MARK_PREFIX + name)
        renamed += 1
        print("MARKED_WIDGET name=" + MARK_PREFIX + name)
    for dash, name in MARK_DASHBOARDS:
        now = dashboard_names().get(dash)
        if now == MARK_PREFIX + name:
            print("MARK_ALREADY dashboard=" + now)
            continue
        if now is None:
            print("MARK_GONE dashboard=" + name)
            continue
        if now != name:
            raise RuntimeError("MARK_DASHBOARD_NAME_UNEXPECTED")
        cli("+dashboard-update", "--base-token", BASE, "--dashboard-id", dash,
            "--name", MARK_PREFIX + name)
        renamed += 1
        print("MARKED_DASHBOARD name=" + MARK_PREFIX + name)
    names = dashboard_names()
    left = {n for n, _ in widgets(PROJECT_DASHBOARD).values()}
    ok = all(n not in left for _, n, _ in MARK_WIDGETS) and all(
        names.get(d) in (None, MARK_PREFIX + n) for d, n in MARK_DASHBOARDS)
    if not ok:
        raise RuntimeError("MARK_READBACK_MISMATCH")
    print("MARK_PASS renamed=" + str(renamed) + " deleted=0")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        reason = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        print("RETIRE_FAILED=" + reason, file=sys.stderr)
        sys.exit(1)
