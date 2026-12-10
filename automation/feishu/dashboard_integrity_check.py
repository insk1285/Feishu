#!/usr/bin/env python3
"""Read-only integrity check of the two dashboard pages (전체 현황, 프로젝트 관리).

Checks, without any write:
  1. structure  - each page holds exactly its code-owned widgets, once, with the right type
  2. config     - stored source table, series, grouping and filter match the code spec
  3. numbers    - cross-checks between widgets computed by Feishu itself
  4. text       - the as-of line and the Quote texts are filled, not placeholders

The repository is public, so logs carry only check names, PASS/FAIL and counts
of mismatches. No project names, amounts or other customer values are printed.
"""
import json
import os
import sys
from decimal import Decimal, InvalidOperation

from native_dashboard_cli import (
    BASE, TITLE, PROJECT_PAGE_TITLE, MAIN_BLOCKS, PROJECT_PAGE_BLOCKS, SIF_MISSING_CARD,
    SIF_MISSING_LIST, UNPAID_BY_PROJECT, MONTHLY_LIST_NAME, QUOTE_NOTE_NAME,
    QUOTE_PREVIEW_NAME, cli, collect, find_named,
)

REVENUE_LINE = "월별 Revenue · VAT 제외 · M KRW (K USD)"
results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok)))
    print("INTEGRITY_" + ("PASS" if ok else "FAIL") + " check=" + name + (" " + detail if detail else ""),
          flush=True)


def blocks(page):
    rows = {}
    for r in collect(cli("+dashboard-block-list", "--base-token", BASE, "--dashboard-id", page)):
        bid = r.get("block_id") or r.get("id")
        if isinstance(bid, str) and bid.startswith(("cht", "blk")) and bid != page and r.get("name"):
            rows.setdefault(bid, r)
    return list(rows.values())


def structure(label, rows, spec):
    names = [r["name"] for r in rows]
    want = {n: k for n, k, _ in spec}
    missing = [n for n in want if n not in names]
    dup = [n for n in want if names.count(n) > 1]
    wrong = [r["name"] for r in rows if r["name"] in want and r.get("type") != want[r["name"]]]
    extra = [n for n in names if n not in want and not n.startswith("[삭제 예정]")]
    marked = [n for n in names if n.startswith("[삭제 예정]")]
    check(label + "_structure", not (missing or dup or wrong or extra),
          "expected=" + str(len(want)) + " missing=" + str(len(missing)) + " duplicate=" +
          str(len(dup)) + " wrong_type=" + str(len(wrong)) + " unmanaged=" + str(len(extra)) +
          " marked_for_deletion=" + str(len(marked)))
    # Widget names are configuration, not customer data.
    for n in missing + dup + wrong + extra:
        print("INTEGRITY_DETAIL page=" + label + " widget=" + n, flush=True)
    return {r["name"]: r.get("block_id") or r.get("id") for r in rows}


def stored_config(page, bid):
    snap = cli("+dashboard-block-get", "--base-token", BASE, "--dashboard-id", page, "--block-id", bid)
    for node in collect(snap):
        cfg = node.get("data_config")
        if isinstance(cfg, str):
            try:
                cfg = json.loads(cfg)
            except ValueError:
                continue
        if isinstance(cfg, dict):
            return cfg
    return None


def cond_key(c):
    v = c.get("value")
    if isinstance(v, list) and len(v) == 1:
        v = v[0]
    return json.dumps([c.get("field_name"), c.get("operator"), v], ensure_ascii=False)


def same_config(stored, want):
    if not isinstance(stored, dict) or stored.get("table_name") != want.get("table_name"):
        return False
    if sorted((s.get("field_name"), str(s.get("rollup")).upper()) for s in stored.get("series") or []) != \
       sorted((s["field_name"], s["rollup"].upper()) for s in want.get("series") or []):
        return False
    if [g.get("field_name") for g in stored.get("group_by") or []] != \
       [g["field_name"] for g in want.get("group_by") or []]:
        return False
    if bool(stored.get("count_all")) != bool(want.get("count_all")):
        return False
    have = sorted(cond_key(c) for c in (stored.get("filter") or {}).get("conditions") or [])
    need = sorted(cond_key(c) for c in (want.get("filter") or {}).get("conditions") or [])
    return have == need


def configs(label, page, ids, spec):
    bad = 0
    total = 0
    for name, kind, want in spec:
        if kind == "text" or name not in ids:
            continue
        total += 1
        if not same_config(stored_config(page, ids[name]), want):
            bad += 1
            print("INTEGRITY_DETAIL page=" + label + " config_mismatch=" + name, flush=True)
    check(label + "_config", bad == 0, "widgets=" + str(total) + " mismatched=" + str(bad))


def num(v):
    try:
        return Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None


def data(bid):
    """Feishu-computed values: list of (dimension value or None, [measure values])."""
    resp = cli("+dashboard-block-get-data", "--base-token", BASE, "--block-id", bid)
    d = resp.get("data") if isinstance(resp, dict) else None
    if not isinstance(d, dict) or not isinstance(d.get("main_data"), list):
        raise RuntimeError("UNREADABLE")
    dims = [x.get("alias") for x in d.get("dimensions") or []]
    meas = [x.get("alias") for x in d.get("measures") or []]
    out = []
    for row in d["main_data"]:
        val = lambda a: (row.get(a) or {}).get("value") if isinstance(row.get(a), dict) else row.get(a)
        out.append((val(dims[0]) if dims else None, [num(val(a)) for a in meas]))
    return out


def single(bid):
    rows = data(bid)
    if len(rows) != 1 or not rows[0][1] or rows[0][1][0] is None:
        raise RuntimeError("UNREADABLE")
    return rows[0][1][0]


def total(rows, i=0):
    return sum((r[1][i] or Decimal(0)) for r in rows)


def numbers(ov, pj):
    def run(name, fn):
        try:
            ok, detail = fn()
            check(name, ok, detail)
        except Exception as exc:
            check(name, False, "reason=" + (str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__))

    near = lambda a, b: abs(a - b) <= Decimal("0.05")
    run("progress_known_plus_unknown_equals_all", lambda: (
        single(ov["진행률 확인 건수"]) + single(ov["진행률 미확인 건수"]) == single(ov["전체 프로젝트"]), ""))
    run("stage_bar_total_equals_all_projects", lambda: (
        total(data(pj["프로젝트 공정별 현황"])) == single(ov["전체 프로젝트"]), ""))
    def sif():
        rows = data(pj[SIF_MISSING_LIST])
        return len(rows) == int(single(pj[SIF_MISSING_CARD])), "list_rows_vs_card=" + (
            "equal" if len(rows) == int(single(pj[SIF_MISSING_CARD])) else "differ")
    run("sif_list_matches_sif_card", sif)
    def unpaid():
        bars = data(pj[UNPAID_BY_PROJECT])
        ok_sum = near(total(bars), single(ov["미결제 미수 잔액 (M KRW)"]))
        ok_cnt = len(bars) <= int(single(ov["미결제 프로젝트"]))
        return ok_sum and ok_cnt, "sum_matches=" + str(ok_sum) + " projects_within_count=" + str(ok_cnt)
    run("unpaid_by_project_matches_totals", unpaid)
    def revenue():
        line = {m: v[0] for m, v in data(ov[REVENUE_LINE])}
        lst = {m: v[0] for m, v in data(ov[MONTHLY_LIST_NAME])}
        common = [m for m in lst if m in line]
        bad = [m for m in common if not near(line[m] or Decimal(0), lst[m] or Decimal(0))]
        return bool(common) and not bad and len(common) == len(lst), (
            "months_compared=" + str(len(common)) + " mismatched=" + str(len(bad)))
    run("revenue_month_list_matches_chart", revenue)
    def x_projects():
        allx = single(pj["내 X 프로젝트 건수"])
        ok = (single(pj["정확 연결된 내 X"]) <= allx
              and total(data(pj["내 X 프로젝트 상태별 현황"])) == allx
              and total(data(pj["내 X 연결 상태"])) == allx)
        return ok, ""
    run("x_project_breakdowns_add_up", x_projects)


def texts(ov):
    def text_of(bid):
        cfg = stored_config(TITLE_ID[0], bid)
        return str((cfg or {}).get("text", ""))
    asof = text_of(ov["운영 안내"])
    check("asof_line_filled", "SFDC Report 기준시각" in asof and "Payment·eTax 원본 기준일" in asof)
    note = text_of(ov[QUOTE_NOTE_NAME])
    check("quote_link_note_filled", "실제 Quote 목록 보기" in note and "준비 중" not in note)
    preview = text_of(ov[QUOTE_PREVIEW_NAME])
    check("quote_list_filled", len(preview) > 40 and "준비 중" not in preview)


TITLE_ID = [None]


def main():
    if os.environ.get("FEISHU_BASE_APP_TOKEN") != BASE:
        raise RuntimeError("INTEGRITY_REFUSE_OTHER_BASE")
    listing = cli("+dashboard-list", "--base-token", BASE)
    overview, project = find_named(listing, TITLE), find_named(listing, PROJECT_PAGE_TITLE)
    check("both_pages_exist", overview and project)
    if not (overview and project):
        raise RuntimeError("INTEGRITY_PAGES_MISSING")
    TITLE_ID[0] = overview
    ov = structure("overview", blocks(overview), MAIN_BLOCKS)
    pj = structure("project", blocks(project), PROJECT_PAGE_BLOCKS)
    configs("overview", overview, ov, MAIN_BLOCKS)
    configs("project", project, pj, PROJECT_PAGE_BLOCKS)
    numbers(ov, pj)
    texts(ov)
    failed = [n for n, ok in results if not ok]
    print("INTEGRITY_SUMMARY checks=" + str(len(results)) + " failed=" + str(len(failed)) +
          " writes=0", flush=True)
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("INTEGRITY_FAILED=" + (str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__),
              file=sys.stderr)
        sys.exit(1)
