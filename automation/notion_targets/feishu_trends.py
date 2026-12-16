#!/usr/bin/env python3
"""Mirror two Feishu Sales Base tables into Notion tables (Feishu is read-only).

  Feishu "Weekly Quote KPI"     -> Notion "3. Weekly Quote"
  Feishu "Monthly Tax Invoice"  -> Notion "4. Monthly Revenue"

Each Notion row is keyed by its title (week start / month). Rows that no
longer exist in Feishu are archived, so the Notion table mirrors the source.
Logs carry counts only.
"""
import argparse
import os
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

import feishu_projects  # sets sys.path for the Feishu helpers
import notion_store as N

KST = timezone(timedelta(hours=9))

# Notion title -> (Feishu table, icon, [(Notion column, type, Feishu field)])
TABLES = {
    "3. Weekly Quote": ("Weekly Quote KPI", "📈", [
        ("주 시작", "title", "Week Start"),
        ("주 끝", "rich_text", "Week End"),
        ("승인 Quote", "number", "Approved Quote Count"),
        ("집계 Quote", "number", "Included Quote Count"),
        ("검증 대기", "number", "Active Unverified Quote Count"),
        ("계산 금액 K USD", "number", "Calculated Quote Value K USD"),
        ("계산 금액 M KRW", "number", "Calculated Quote Value M KRW FX"),
        ("금액 예외", "number", "Quote Amount Exception Count"),
        ("주 상태", "select", "Week Status"),
        ("그래프 구간", "select", "Chart Window"),
        ("Feishu 갱신", "rich_text", "Last Sync KST"),
    ]),
    "4. Monthly Revenue": ("Monthly Tax Invoice", "💰", [
        ("월", "title", "Month"),
        ("Invoice 건수", "number", "Invoice Count"),
        ("매출 M KRW (VAT 제외)", "number", "Net Revenue M KRW"),
        ("매출 K USD", "number", "Net Revenue K USD"),
        ("매출 KRW (VAT 제외)", "number", "Net Revenue KRW Ex VAT"),
        ("세금계산서 KRW (VAT 포함)", "number", "Tax Invoice KRW Incl VAT"),
        ("확인 상태", "select", "Coverage Status"),
        ("Feishu 갱신", "rich_text", "Last Sync KST"),
    ]),
}


def plain(v):
    """Feishu cell -> plain text (numbers kept as numbers)."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, dict):
        for k in ("text", "value", "name", "link"):
            if k in v:
                return plain(v[k])
        return ""
    if isinstance(v, list):
        parts = [plain(x) for x in v]
        if len(parts) == 1 and isinstance(parts[0], (int, float)):
            return parts[0]
        return "".join(str(p) for p in parts).strip()
    return str(v)


def as_number(v):
    v = plain(v)
    if isinstance(v, bool) or v == "":
        return None
    try:
        x = float(str(v).replace(",", ""))
    except ValueError:
        return None
    return int(x) if x.is_integer() else round(x, 2)


def as_key(v):
    """Week Start / Month may be text or a millisecond date."""
    v = plain(v)
    if isinstance(v, (int, float)) and v > 10 ** 11:
        return datetime.fromtimestamp(v / 1000, KST).strftime("%Y-%m-%d")
    return str(v).strip()


def convert(columns, fields):
    row = {}
    for name, kind, source in columns:
        raw = fields.get(source)
        if kind == "title":
            row[name] = as_key(raw)
        elif kind == "number":
            row[name] = as_number(raw)
        else:
            text = plain(raw)
            if isinstance(text, (int, float)) and source == "Week End" and text > 10 ** 11:
                text = as_key(raw)
            row[name] = str(text) if text not in (None, "") else ""
    return row


def plan(columns, source_rows, notion_rows):
    """-> (creates, updates [(record_id, changed)], archive [record_id])"""
    title = columns[0][0]
    wanted = {}
    for fields in source_rows:
        row = convert(columns, fields)
        if row[title]:
            wanted[row[title]] = row  # a duplicate key keeps the last row
    have = {}
    archive = []
    for r in notion_rows:
        key = str(r["fields"].get(title) or "").strip()
        if not key or key in have or key not in wanted:
            archive.append(r["record_id"])
        else:
            have[key] = r
    creates, updates = [], []
    for key, row in sorted(wanted.items()):
        if key not in have:
            creates.append(row)
            continue
        old = have[key]["fields"]
        changed = {k: v for k, v in row.items() if norm(old.get(k)) != norm(v)}
        if changed:
            updates.append((have[key]["record_id"], changed))
    return creates, updates, archive


def norm(v):
    if v in (None, "", []):
        return None
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


class TrendNotion(N.Notion):
    def __init__(self, token, parent):
        super().__init__(token, parent)
        for title, (_, _, columns) in TABLES.items():
            self.types[title] = {name: kind for name, kind, _ in columns}

    def ensure(self, title, apply):
        _, icon, columns = TABLES[title]
        dbs = self._children_dbs()
        db = dbs.get(title)
        props = {name: {kind: {}} for name, kind, _ in columns}
        if not db:
            if not apply:
                return None
            db = self._req("POST", "/databases", {
                "parent": {"type": "page_id", "page_id": self.parent},
                "title": N._rt(title), "icon": {"type": "emoji", "emoji": icon},
                "is_inline": False, "properties": props})["id"]
        else:
            have = self._req("GET", f"/databases/{db}")["properties"]
            missing = {k: v for k, v in props.items() if k not in have and "title" not in v}
            if missing and apply:
                self._req("PATCH", f"/databases/{db}", {"properties": missing})
        self._tables = {**(self._tables or {}), title: db}
        return db

    def archive(self, ids):
        for rid in ids:
            self._req("PATCH", f"/pages/{rid}", {"archived": True})


def read_feishu_tables(token):
    from base_readonly_probe import request
    from sales_home_links import API
    names, cursor = {}, ""
    for _ in range(20):
        q = {"page_size": 100} | ({"page_token": cursor} if cursor else {})
        j = request("GET", f"{API}/tables?" + urllib.parse.urlencode(q), token=token)
        if j.get("code") != 0:
            raise RuntimeError(f"FEISHU_TABLES_CODE_{j.get('code')}")
        data = j.get("data") or {}
        for it in data.get("items") or []:
            names.setdefault(it.get("name"), []).append(it.get("table_id"))
        if not data.get("has_more"):
            return names
        cursor = data.get("page_token") or ""
    raise RuntimeError("FEISHU_TABLES_MAX_PAGES")


def read_records(token, table_id):
    from base_readonly_probe import request
    from sales_home_links import API
    rows, cursor = [], ""
    for _ in range(50):
        q = {"page_size": 500} | ({"page_token": cursor} if cursor else {})
        for attempt in range(3):
            try:
                j = request("GET", f"{API}/tables/{table_id}/records?" + urllib.parse.urlencode(q), token=token)
                break
            except RuntimeError:
                if attempt == 2:
                    raise
                time.sleep(2 ** attempt)
        if j.get("code") != 0:
            raise RuntimeError(f"FEISHU_READ_CODE_{j.get('code')}")
        data = j.get("data") or {}
        rows += [it.get("fields") or {} for it in data.get("items") or []]
        if not data.get("has_more"):
            return rows
        cursor = data.get("page_token") or ""
    raise RuntimeError("FEISHU_MAX_PAGES")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["plan", "apply"], default="plan")
    apply = parser.parse_args().mode == "apply"
    notion = TrendNotion(os.environ["NOTION_TOKEN"], os.environ["NOTION_PARENT_PAGE"])
    token = feishu_projects.feishu_token()
    ids = read_feishu_tables(token)
    for title, (source, _, columns) in TABLES.items():
        found = ids.get(source) or []
        if len(found) != 1:
            raise RuntimeError(f"FEISHU_TABLE_NOT_UNIQUE {source} count={len(found)}")
        rows = read_records(token, found[0])
        if not rows:
            raise RuntimeError(f"FEISHU_TABLE_EMPTY {source}")
        db = notion.ensure(title, apply)
        existing = notion.records(title) if db else []
        creates, updates, archive = plan(columns, rows, existing)
        print(f"NOTION_TREND_PLAN table={source!r} source={len(rows)} notion={len(existing)} "
              f"create={len(creates)} update={len(updates)} archive={len(archive)}", flush=True)
        if not apply:
            continue
        notion.create(title, creates)
        notion.update(title, updates)
        notion.archive(archive)
        after = notion.records(title)
        again = plan(columns, rows, after)
        if any(again):
            raise RuntimeError(f"NOTION_TREND_READBACK_MISMATCH {source}")
        print(f"NOTION_TREND_APPLIED table={source!r} rows={len(after)}", flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # counts-only public logs
        print(f"NOTION_TREND_FAILED {type(exc).__name__}: {str(exc)[:160]}", file=sys.stderr)
        sys.exit(1)
