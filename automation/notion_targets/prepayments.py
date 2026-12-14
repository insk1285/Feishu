#!/usr/bin/env python3
"""Notion '2. Prepayments' <- Feishu 'Prepayments' (latest dated sheet, mirrored to Google Sheets).

Prepayments are kept apart from the On-going projects. Each prepayment invoice of my
sales name becomes one row, classified and checked against its own numbers:

  used       = sum of the 'Amount Recognised' amounts ('<amount> recognised', one per use)
  remaining  = Invoice Amount (VAT incl.) - used
               (holds for every row today: all 'Yes' rows have used == invoice, every
                'Remaining Prepayment (KRW)' equals invoice - used)

  분류  취소 | 미입금 | 미사용 | 일부 사용 | 사용 완료
  확인  정상 | 완료 표시 누락 (fully used, flag blank) | 완료 표시 오류 (flag Yes, money left)
        | 잔액 불일치 (Feishu remaining != computed) | 미입금 사용 (used before payment)

Feishu and the Sheets mirror are read only. Rows that leave the source are kept with
Sync off. Logs hold counts only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys
import urllib.parse

import notion_store as N

TITLE = "2. Prepayments"
UNIFIED_BOOK = "1Fo0Tc6PQ3Ek0-33lmegScM_z8ST-ShUYQ0K3kD4PqnI"
SOURCE_TAB = "Feishu Latest Prepayments"
SOURCE_HEAD = ("Customer Name", "ERP Invoice Number", "Contact Person", "Project Number", "Quotation Number",
               "Invoice Date", "Invoice Amount", "Payment Status", "Prepayment Fully Utilised?",
               "Remaining Prepayment (KRW)", "Credit Note Issued?", "Amount Recognised",
               "Cross-quote/ entity usage?", "Sales")
COLUMNS = {
    "AMEA No.": "title", "분류": "select", "확인": "select", "고객": "rich_text", "담당자": "rich_text",
    "송장 금액": "number", "사용 금액": "number", "잔액": "number", "Feishu 잔액": "number",
    "송장일": "date", "입금일": "date", "사용 프로젝트": "rich_text", "Credit Note": "rich_text",
    "프로젝트 번호": "rich_text", "ERP Invoice": "rich_text", "Sync": "checkbox",
}
CLASSES = ("미입금", "미사용", "일부 사용", "사용 완료", "취소")
CLASS_COLORS = ("red", "gray", "yellow", "green", "default")
CHECKS = ("정상", "완료 표시 누락", "완료 표시 오류", "잔액 불일치", "미입금 사용")
CHECK_COLORS = ("green", "orange", "red", "red", "orange")
AMEA = re.compile(r"AMEA\d{7,}(?:-\d{1,3})?", re.I)
MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                      "nov", "dec"), 1)}


def clean(v):
    return re.sub(r"\s+", " ", str(v or "")).strip()


def amount(v):
    t = re.sub(r"[^\d.\-]", "", clean(v))
    try:
        return float(t) if t not in ("", "-", ".", "-.") else None
    except ValueError:
        return None


def day(v):
    """'10-Dec-2026', '18-Sept-2026', '2026-12-10', '2026/12/10', '2026.12.10' or epoch ms -> 'YYYY-MM-DD'."""
    t = clean(v)
    m = re.fullmatch(r"(\d{1,2})[- ]([A-Za-z]{3,9})[- ](\d{4})", t)
    if m and m[2][:3].lower() in MONTHS:
        y, mo, d = int(m[3]), MONTHS[m[2][:3].lower()], int(m[1])
    elif (m := re.match(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", t)):
        y, mo, d = int(m[1]), int(m[2]), int(m[3])
    elif re.fullmatch(r"\d{12,13}", t):
        return dt.datetime.fromtimestamp(int(t) / 1000, dt.timezone(dt.timedelta(hours=9))).date().isoformat()
    else:
        return None
    try:
        return dt.date(y, mo, d).isoformat()
    except ValueError:
        return None


def recognised(v):
    return [float(x.replace(",", "")) for x in re.findall(r"([\d,]+(?:\.\d+)?)\s*recogni", clean(v), re.I)]


def classify(r):
    """Source row (dict) -> Notion fields."""
    inv = amount(r.get("Invoice Amount"))
    used = sum(recognised(r.get("Amount Recognised")))
    left = None if inv is None else round(inv - used)
    feishu_left = amount(r.get("Remaining Prepayment (KRW)"))
    flag = clean(r.get("Prepayment Fully Utilised?")).casefold()
    paid = day(r.get("Payment Status"))
    tol = max(2.0, (inv or 0) * 0.001)
    if flag == "cancelled":
        cls = "취소"
    elif not paid and not clean(r.get("Payment Status")):
        cls = "미입금"
    elif left is not None and left <= tol:
        cls = "사용 완료"
    elif used == 0:
        cls = "미사용"
    else:
        cls = "일부 사용"
    if cls == "취소":
        check = "정상"
    elif cls == "미입금" and used > 0:
        check = "미입금 사용"
    elif flag == "yes" and left is not None and left > tol:
        check = "완료 표시 오류"
    elif flag != "yes" and cls == "사용 완료":
        check = "완료 표시 누락"
    elif feishu_left is not None and left is not None and abs(feishu_left - left) > tol:
        check = "잔액 불일치"
    else:
        check = "정상"
    quote = clean(r.get("Quotation Number")).upper()
    used_by = sorted({a.upper() for a in AMEA.findall(clean(r.get("Cross-quote/ entity usage?")))} - {quote})
    return {
        "AMEA No.": quote, "분류": cls, "확인": check, "고객": clean(r.get("Customer Name")),
        "담당자": clean(r.get("Contact Person")), "송장 금액": inv, "사용 금액": round(used), "잔액": left,
        "Feishu 잔액": feishu_left, "송장일": day(r.get("Invoice Date")), "입금일": paid,
        "사용 프로젝트": ", ".join(used_by), "Credit Note": clean(r.get("Credit Note Issued?")),
        "프로젝트 번호": clean(r.get("Project Number")),
        "ERP Invoice": clean(r.get("ERP Invoice Number")) or quote + "|" + clean(r.get("Invoice Date")),
        "Sync": True}


def source_rows(values, sales):
    """Sheets values (header first) -> my prepayment rows."""
    if not values or not set(SOURCE_HEAD) <= {clean(h) for h in values[0]}:
        raise N.StoreError("prepayment source schema")
    head = [clean(h) for h in values[0]]
    rows = [dict(zip(head, r)) for r in values[1:]]
    mine = [r for r in rows if clean(r.get("Sales")).casefold() == sales.casefold()
            and AMEA.fullmatch(clean(r.get("Quotation Number")))]
    keys = [classify(r)["ERP Invoice"] for r in mine]
    if len(keys) != len(set(keys)):
        raise N.StoreError("duplicate prepayment key")
    return [classify(r) for r in mine]


def plan(source, existing):
    """-> creates, updates [(record_id, changed fields)]."""
    by_key = {}
    for row in existing:
        key = row["fields"].get("ERP Invoice")
        if key in by_key:
            raise N.StoreError("duplicate prepayment row")
        by_key[key] = row
    creates, updates = [], []
    for fields in source:
        old = by_key.pop(fields["ERP Invoice"], None)
        if old is None:
            creates.append(fields)
            continue
        diff = {k: v for k, v in fields.items() if old["fields"].get(k) != v}
        if diff:
            updates.append((old["record_id"], diff))
    for row in by_key.values():  # left the source: keep, mark
        if row["fields"].get("Sync"):
            updates.append((row["record_id"], {"Sync": False}))
    return creates, updates


class PrepaymentNotion(N.Notion):
    def __init__(self, token, parent_page):
        super().__init__(token, parent_page)
        self.types[TITLE] = dict(COLUMNS)
        self.step = "parent"

    def _to_prop(self, ty, v):
        if ty == "date":
            return {"date": {"start": v} if v else None}
        return super()._to_prop(ty, v)

    @staticmethod
    def _from_prop(p):
        if p.get("type") == "date":
            return (p.get("date") or {}).get("start")
        return N.Notion._from_prop(p)

    def prepare(self, apply):
        dbs = self._children_dbs()
        db = dbs.get(TITLE)
        if not db:
            if not apply:
                return False
            self.step = "create_database"
            props = {k: {ty: {}} for k, ty in COLUMNS.items()}
            props["분류"]["select"]["options"] = [{"name": n, "color": c} for n, c in zip(CLASSES, CLASS_COLORS)]
            props["확인"]["select"]["options"] = [{"name": n, "color": c} for n, c in zip(CHECKS, CHECK_COLORS)]
            for k in ("송장 금액", "사용 금액", "잔액", "Feishu 잔액"):
                props[k]["number"] = {"format": "number_with_commas"}
            db = self._req("POST", "/databases", {
                "parent": {"type": "page_id", "page_id": self.parent}, "title": N._rt(TITLE),
                "icon": {"type": "emoji", "emoji": "💳"}, "is_inline": False, "properties": props})["id"]
        self._tables = {TITLE: db}
        self.step = "validate_schema"
        meta = self._req("GET", f"/databases/{db}")
        if (meta.get("public_url") or meta.get("archived") or meta.get("in_trash")
                or any(meta["properties"].get(k, {}).get("type") != ty for k, ty in COLUMNS.items())):
            raise N.StoreError("unexpected or public destination")
        return True


def read_source(sales):
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "css_mail"))
    import incremental_sync as src
    s = src.authorize()
    a1 = urllib.parse.quote(f"'{SOURCE_TAB}'!A1:AZ5000", safe="")
    values = src.api(s, "GET", f"https://sheets.googleapis.com/v4/spreadsheets/{UNIFIED_BOOK}/values/{a1}"
                     ).get("values", [])
    return source_rows(values, sales)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["plan", "apply"], default="plan")
    args = parser.parse_args()
    notion = None
    try:
        source = read_source(os.environ.get("PREPAYMENT_SALES", "Taehoon"))
        notion = PrepaymentNotion(os.environ["NOTION_TOKEN"], os.environ["NOTION_PARENT_PAGE"])
        exists = notion.prepare(args.mode == "apply")
        existing = notion.records(TITLE) if exists else []
        creates, updates = plan(source, existing)
        cls = dict(zip(CLASSES, ("unpaid", "unused", "partly_used", "fully_used", "cancelled")))
        chk = dict(zip(CHECKS, ("ok", "flag_missing", "flag_wrong", "balance_mismatch", "used_unpaid")))
        print("PREPAYMENT_PLAN", f"mode={args.mode} source={len(source)} existing={len(existing)}",
              f"create={len(creates)} update={len(updates)}",
              " ".join(f"{cls[c]}={sum(r['분류'] == c for r in source)}" for c in CLASSES),
              " ".join(f"check_{chk[c]}={sum(r['확인'] == c for r in source)}" for c in CHECKS),
              f"invoice_dated={sum(bool(r['송장일']) for r in source)} paid_dated={sum(bool(r['입금일']) for r in source)}")
        if args.mode != "apply":
            return 0
        notion.step = "write"
        notion.create(TITLE, creates)
        notion.update(TITLE, updates)
        after = notion.records(TITLE)
        again = plan(source, after)
        if again[0] or again[1]:
            raise N.StoreError("readback mismatch")
        print(f"PREPAYMENT_READBACK rows={len(after)} pending=0")
    except Exception as exc:
        match = re.match(r"Notion 오류 (\d{3}) ", str(exc))
        print("PREPAYMENT_FAILED", "step=" + (notion.step if notion else "source"),
              "error=" + type(exc).__name__, "http=" + (match[1] if match else "-"),
              str(exc) if isinstance(exc, N.StoreError) and not match else "")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
