#!/usr/bin/env python3
"""Read-only Salesforce subscription mail ingestion to isolated Google Sheets staging.

Does not modify existing imported reports, decisions, financial facts, or Salesforce.
Each source is promoted to its own staging tab only after validation.
"""
import csv
import datetime as dt
from decimal import Decimal, InvalidOperation
import email
import hashlib
import imaplib
import io
import json
import os
import re
import sys
import time
import urllib.parse
from email import policy
from email.utils import parsedate_to_datetime, parseaddr
from pathlib import Path

from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account
from openpyxl import load_workbook

from quotation_email_ingest import TableParser

SHEET = os.getenv("SFDC_UNIFIED_SHEET_ID", "1Fo0Tc6PQ3Ek0-33lmegScM_z8ST-ShUYQ0K3kD4PqnI")
KST = dt.timezone(dt.timedelta(hours=9))
SCHEMAS = {
    "Leads": {"required": {"SFDC Lead ID", "Lead ID"}, "min_rows": 50, "key": "SFDC Lead ID", "tab": "SFDC Email Leads Raw"},
    "Opportunities": {"required": {"Opportunity ID", "Stage"}, "min_rows": 100, "key": "Opportunity ID", "tab": "SFDC Email Opportunities Raw"},
    "Quotation": {"required": {"SFDC Quotation ID", "Quotation Product ID", "Opportunity ID"}, "min_rows": 100, "key": "SFDC Quotation ID", "tab": "SFDC Email Quotation Raw"},
}
CORE_REPORTS = tuple(SCHEMAS)
# Separate quote-object report, not the many-process quotation report.
HEADER_KIND = "Quotation Header"
HEADER_TAB = "SFDC Email Quotation Header Raw"
HEADER_FIELDS = ("Quotation: SFDC Quotation ID", "*Account Id", "Account Name",
    "Contact ID", "Contact Name", "Opportunity ID", "Opportunity Name",
    "Quotation: ID", "Quotation Name", "Active", "Sync CMS",
    "Exclude Tax After Discount USD", "Quotation Create Date", "Contract Creation")
REPORT_SCHEMAS = {**SCHEMAS, HEADER_KIND: {"required": set(HEADER_FIELDS), "min_rows": 100,
                         "key": "Quotation: SFDC Quotation ID", "tab": HEADER_TAB}}
AUDIT_TAB = "SFDC Email Ingest Audit"
AUDIT_HEADER = ["Entity", "Source Received KST", "Ingest Checked KST", "Rows", "Unique IDs", "Duplicate IDs", "Missing IDs", "Content SHA256", "State", "Source Kind"]

def normalize(name):
    return re.sub(r"\s+", " ", str(name or "").replace("\ufeff", "").strip()).casefold()

def unique_headers(raw, report_kind):
    """Keep duplicate Salesforce non-key columns without discarding values."""
    taken = set()
    names = []
    for column in raw:
        base = str(column).strip()
        if not base:
            raise ValueError("EMPTY_HEADER")
        key = normalize(base)
        if key not in taken:
            name = base
        else:
            # Never silently choose between conflicting primary identifiers.
            if key == normalize(REPORT_SCHEMAS[report_kind]["key"]):
                raise ValueError("DUPLICATE_PRIMARY_HEADER")
            number = 1
            while normalize(f"{base}.{number}") in taken:
                number += 1
            name = f"{base}.{number}"
        taken.add(normalize(name))
        names.append(name)
    return names

def matrix(blob, filename):
    if len(blob) > 12_000_000:
        raise ValueError("ATTACHMENT_TOO_LARGE")
    if filename.lower().endswith(".xlsx"):
        wb = load_workbook(io.BytesIO(blob), read_only=True, data_only=True)
        try:
            values = [["" if x is None else str(x).strip() for x in row] for row in wb.active.iter_rows(values_only=True)]
        finally:
            wb.close()
    else:
        probe = blob[:1024].lower()
        if b"charset=euc-kr" in probe or b"ks_c_5601" in probe:
            content = blob.decode("euc-kr")
        elif b"charset=cp949" in probe:
            content = blob.decode("cp949")
        else:
            try:
                content = blob.decode("utf-8-sig")
            except UnicodeDecodeError:
                content = blob.decode("cp949")
        if "<table" in content[:20000].lower() or "<tr" in content[:20000].lower():
            parser = TableParser()
            parser.feed(content)
            values = parser.rows
        else:
            values = list(csv.reader(io.StringIO(content)))
    values = [[("" if v is None else str(v).strip()) for v in row] for row in values if any(v is not None and str(v).strip() for v in row)]
    if len(values) < 2:
        raise ValueError("EMPTY_REPORT")
    # Salesforce HTML reports can contain a title/banner before the real table header.
    for pos, row in enumerate(values[:12]):
        names = {normalize(v) for v in row}
        if any({normalize(x) for x in conf["required"]}.issubset(names) for conf in REPORT_SCHEMAS.values()):
            columns = unique_headers(row, classify(row))
            rows = [(r + [""] * len(columns))[:len(columns)] for r in values[pos + 1:]]
            return columns, rows
    raise ValueError("UNRECOGNIZED_REPORT_SCHEMA")

def classify(columns):
    found = {normalize(c) for c in columns}
    hits = [kind for kind, cfg in REPORT_SCHEMAS.items() if {normalize(x) for x in cfg["required"]}.issubset(found)]
    if len(hits) != 1:
        raise ValueError("AMBIGUOUS_REPORT_SCHEMA")
    return hits[0]

def validate(kind, columns, rows):
    cfg = REPORT_SCHEMAS[kind]
    if len(rows) < cfg["min_rows"]:
        raise ValueError("TOO_FEW_ROWS")
    key_index = next(i for i, h in enumerate(columns) if normalize(h) == normalize(cfg["key"]))
    keys = [r[key_index] for r in rows]
    missing = sum(not value for value in keys)
    if missing:
        raise ValueError("MISSING_REQUIRED_IDS")
    unique = len(set(keys))
    duplicates = len(keys) - unique
    if kind != "Quotation" and duplicates:
        raise ValueError("DUPLICATE_PRIMARY_IDS")
    if kind == HEADER_KIND:
        names = {normalize(h): i for i, h in enumerate(columns)}
        if any(sum(normalize(h)==normalize(n) for h in columns)!=1 for n in HEADER_FIELDS):
            raise ValueError("QUOTATION_HEADER_SCHEMA")
        sid_index = names[normalize("Quotation: ID")]
        sids = [r[sid_index][:15] for r in rows]
        if len(set(sids)) != len(rows) or any(not re.fullmatch(r"a0P[A-Za-z0-9]{12}(?:[A-Za-z0-9]{3})?",r[sid_index]) for r in rows):
            raise ValueError("QUOTATION_HEADER_RECORD_ID")
        for r in rows:
            if not re.fullmatch(r"QID-\d{4}-\d{2}-\d{2}-[A-Za-z0-9]+", r[key_index],re.I):
                raise ValueError("QUOTATION_HEADER_QID")
            if not r[names[normalize("Quotation Name")]] or r[names[normalize("Active")]] not in ("0","1"):
                raise ValueError("QUOTATION_HEADER_NAME_OR_ACTIVE")
            raw=r[names[normalize("Exclude Tax After Discount USD")]].replace(",","").strip()
            try:
                number=Decimal(raw)
            except InvalidOperation:
                raise ValueError("QUOTATION_HEADER_AMOUNT") from None
            if not number.is_finite() or number<0:
                raise ValueError("QUOTATION_HEADER_AMOUNT")
    return {"rows": len(rows), "unique": unique, "duplicates": duplicates, "missing": missing}

def digest(columns, rows):
    payload = json.dumps([columns, rows], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()

def request(session, method, suffix, **kwargs):
    root = "https://sheets.googleapis.com/v4/spreadsheets/" + SHEET
    for retry in range(7):
        result = session.request(method, root + suffix, timeout=60, **kwargs)
        if result.status_code in (429, 500, 502, 503, 504) and retry < 6:
            # Respect a provider-supplied delay; avoid hammering the shared Sheets quota.
            retry_after = result.headers.get("Retry-After", "")
            try:
                delay = min(120.0, max(0.0, float(retry_after)))
            except ValueError:
                delay = min(90.0, 2.0 ** (retry + 2))
            print(f"SFDC_SHEETS_RETRY status={result.status_code} attempt={retry + 1} delay={delay:g}s", flush=True)
            time.sleep(delay)
            continue
        if not result.ok:
            raise RuntimeError("SHEETS_HTTP_" + str(result.status_code))
        return result.json() if result.content else {}

def a1(tab, range_):
    return urllib.parse.quote("'" + tab.replace("'", "''") + "'!" + range_, safe="")

def column_name(index):
    value = ""
    while index:
        index, rem = divmod(index - 1, 26)
        value = chr(65 + rem) + value
    return value

def previous_audit(session, titles):
    """Read persisted source timestamps before allowing any staging overwrite."""
    if AUDIT_TAB not in titles:
        return {}
    result = request(session, "GET", "/values/" + a1(AUDIT_TAB, "A1:J6"))
    values = result.get("values", [])
    return {row[0]: (row + [""] * 10)[:10] for row in values[1:] if row and row[0] in REPORT_SCHEMAS}

def filter_fresh(selected, previous):
    accepted = {}
    for kind, item in selected.items():
        old = previous.get(kind)
        if not old or not old[1]:
            accepted[kind] = item
            continue
        prior = old[1].replace(" KST", "")
        candidate = item["stamp"].replace(" KST", "")
        if candidate > prior or (candidate == prior and item["sha"] != old[7]):
            accepted[kind] = item
    return accepted

def write_verified(session, selected, dry_run=False, diagnostics=None):
    meta = request(session, "GET", "?fields=sheets.properties(title,sheetId,gridProperties)")
    existing = {s["properties"]["title"]: s["properties"] for s in meta.get("sheets", [])}
    previous = previous_audit(session, existing)
    selected = filter_fresh(selected, previous)
    changes = []
    for kind, item in selected.items():
        tab = REPORT_SCHEMAS[kind]["tab"]
        rows = item["rows"]
        cols = len(item["headers"])
        count = len(rows) + 1
        if tab not in existing:
            changes.append({"addSheet": {"properties": {"title": tab, "gridProperties": {"rowCount": max(100, count), "columnCount": max(26, cols)}}}})
        else:
            props = existing[tab]
            grid = props.get("gridProperties", {})
            if grid.get("rowCount", 0) < count or grid.get("columnCount", 0) < cols:
                changes.append({"updateSheetProperties": {"properties": {"sheetId": props["sheetId"], "gridProperties": {"rowCount": max(grid.get("rowCount", 0), count), "columnCount": max(grid.get("columnCount", 0), cols)}}, "fields": "gridProperties.rowCount,gridProperties.columnCount"}})
    if AUDIT_TAB not in existing:
        changes.append({"addSheet": {"properties": {"title": AUDIT_TAB, "gridProperties": {"rowCount": 100, "columnCount": 12}}}})
    if dry_run:
        return
    if changes:
        request(session, "POST", ":batchUpdate", json={"requests": changes})
    # Only staging tabs may be replaced. No existing business sheet is touched.
    for kind, item in selected.items():
        tab = REPORT_SCHEMAS[kind]["tab"]
        old_rows = existing.get(tab, {}).get("gridProperties", {}).get("rowCount", 0)
        old_cols = existing.get(tab, {}).get("gridProperties", {}).get("columnCount", 0)
        # One atomic values write including a blank tail; no pre-clear window.
        end_rows = max(old_rows, len(item["rows"]) + 1)
        end_cols = max(old_cols, len(item["headers"]))
        replacement = [item["headers"]] + item["rows"]
        replacement = [row + [""] * (end_cols - len(row)) for row in replacement]
        replacement.extend([[""] * end_cols for _ in range(end_rows - len(replacement))])
        request(session, "POST", "/values:batchUpdate", json={"valueInputOption": "RAW", "data": [{"range": "'" + tab + "'!A1:" + column_name(end_cols) + str(end_rows), "values": replacement}]})
    checked = dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST")
    audit = [AUDIT_HEADER]
    for kind in REPORT_SCHEMAS:
        item = selected.get(kind)
        if kind==HEADER_KIND and item is None and kind not in previous:
            # Optional until the newly subscribed report is first delivered.
            continue
        if item is None:
            old = previous.get(kind)
            if old:
                audit.append([kind, old[1], checked, old[3], old[4], old[5], old[6], old[7], "PRESERVED_NO_NEW_REPORT", old[9] or "QQ IMAP"])
            else:
                audit.append([kind, "", checked, 0, 0, 0, 0, "", "NO_VALID_REPORT_PRESERVED", "QQ IMAP"])
        else:
            stats = item["stats"]
            audit.append([kind, item["stamp"], checked, stats["rows"], stats["unique"], stats["duplicates"], stats["missing"], item["sha"], "STAGED_NOT_PROMOTED", "QQ IMAP"])
    if diagnostics is not None:
        state = ("NO_TRUSTED_REPORT" if not diagnostics.get("trusted_report") else
                 "LINK_ONLY_OR_NO_ATTACHMENT" if not diagnostics.get("attachment_candidates") else
                 "ATTACHMENTS_REJECTED" if not diagnostics.get("recognized") else "CANDIDATES_FOUND")
        audit.append(["DISCOVERY", checked, checked, diagnostics.get("fetched", 0),
                      diagnostics.get("trusted_report", 0), diagnostics.get("attachment_candidates", 0),
                      diagnostics.get("recognized", 0),
                      json.dumps(diagnostics.get("rejected", {}), sort_keys=True), state, "QQ IMAP"])
    request(session, "PUT", "/values/" + a1(AUDIT_TAB, "A1") + "?valueInputOption=RAW", json={"values": audit})

def trusted_report_message(sender, subject):
    """Trust only the actual subscription sender and Report results subjects.

    All attachments still undergo strict entity schema and ID validation.
    """
    address = parseaddr(str(sender))[1].strip().casefold()
    title = str(subject).strip().casefold()
    authorized = os.getenv("SFDC_REPORT_SENDER", "taehoon.kim@novogene.com").strip().casefold()
    vendor = bool(re.fullmatch(r"[^@]+@(?:[a-z0-9-]+\.)*salesforce\.com", address))
    return title.startswith("report results (") and (address == authorized or vendor)

def trusted_uids_from_headers(im, uids, batch_size=75):
    """Fetch only From/Subject in batches before downloading any full MIME body.

    Every requested UID must appear exactly once; a partial/malformed server
    response fails closed, preserving the previously staged SFDC reports.
    No untrusted message bodies are loaded by this discovery function.
    """
    if not isinstance(batch_size,int) or not 1<=batch_size<=100:
        raise ValueError("IMAP_HEADER_BATCH_SIZE_INVALID")
    ordered=sorted(uids,key=lambda x:int(x))
    allowed=set(ordered)
    seen=set()
    candidates=set()
    for offset in range(0,len(ordered),batch_size):
        batch=ordered[offset:offset+batch_size]
        ok,records=im.uid("FETCH",b",".join(batch),
                          "(UID BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])")
        if ok!="OK" or not isinstance(records,list):
            raise RuntimeError("IMAP_HEADER_BATCH_FAILED")
        for item in records:
            if not isinstance(item,tuple) or len(item)!=2:
                continue
            meta,raw=item
            match=re.search(rb"\bUID\s+([0-9]+)\b",meta or b"")
            if not match or not isinstance(raw,bytes):
                raise RuntimeError("IMAP_HEADER_ENTRY_UNREADABLE")
            uid=match.group(1)
            if uid not in allowed or uid not in batch or uid in seen:
                raise RuntimeError("IMAP_HEADER_UID_UNEXPECTED_OR_DUPLICATE")
            seen.add(uid)
            msg=email.message_from_bytes(raw,policy=policy.default)
            if trusted_report_message(str(msg.get("from","")),str(msg.get("subject",""))):
                candidates.add(uid)
        if not set(batch).issubset(seen):
            raise RuntimeError("IMAP_HEADER_BATCH_INCOMPLETE")
    return candidates,len(seen)


def collect(im, days=4, diagnostics_out=None):
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).strftime("%d-%b-%Y")
    ok, result = im.uid("SEARCH", None, "SINCE", since)
    if ok != "OK":
        raise RuntimeError("IMAP_SEARCH_FAILED")
    ok2, targeted = im.uid("SEARCH", None, "SINCE", since, "SUBJECT", '"Report results"')
    uids = set((result[0] or b"").split()[-750:])
    if ok2 == "OK":
        uids.update((targeted[0] or b"").split())
    candidates,headers_scanned=trusted_uids_from_headers(im,uids)
    selected = {}
    diagnostics = {"uids": len(uids), "fetched": headers_scanned,
                   "headers_scanned": headers_scanned,
                   "header_candidates": len(candidates), "full_body_fetched": 0,
                   "salesforce_sender": 0, "trusted_report": 0,
                   "report_no_attachments": 0, "attachment_candidates": 0,
                   "recognized": 0, "rejected": {}, "selected": {}}
    for uid in sorted(candidates, key=lambda b: int(b)):
        ok, records = im.uid("FETCH", uid, "(BODY.PEEK[])")
        if ok != "OK":
            continue
        raw = next((x[1] for x in records if isinstance(x, tuple)), None)
        if not raw:
            continue
        msg = email.message_from_bytes(raw, policy=policy.default)
        diagnostics["full_body_fetched"] += 1
        sender = str(msg.get("from", ""))
        subject = str(msg.get("subject", ""))
        if not trusted_report_message(sender, subject):
            continue
        diagnostics["salesforce_sender"] += 1
        diagnostics["trusted_report"] += 1
        if not any(str(p.get_filename() or "").lower().endswith((".xls", ".xlsx", ".csv")) for p in msg.walk()):
            diagnostics["report_no_attachments"] += 1
        try:
            when = parsedate_to_datetime(str(msg["date"]))
            if when is None or when.tzinfo is None:
                continue
            when = when.astimezone(dt.timezone.utc)
        except (ValueError, TypeError, OverflowError):
            continue
        for part in msg.walk():
            filename = str(part.get_filename() or "")
            if not filename.lower().endswith((".xls", ".xlsx", ".csv")):
                continue
            diagnostics["attachment_candidates"] += 1
            payload = part.get_payload(decode=True)
            if not payload or len(payload) > 12_000_000:
                diagnostics["rejected"]["SIZE_OR_EMPTY"] = diagnostics["rejected"].get("SIZE_OR_EMPTY", 0) + 1
                continue
            try:
                columns, rows = matrix(payload, filename)
                kind = classify(columns)
                stats = validate(kind, columns, rows)
            except (UnicodeError, ValueError, TypeError, IndexError) as exc:
                reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                if reason not in ("ATTACHMENT_TOO_LARGE", "EMPTY_REPORT", "UNRECOGNIZED_REPORT_SCHEMA", "DUPLICATE_OR_EMPTY_HEADER", "AMBIGUOUS_REPORT_SCHEMA", "TOO_FEW_ROWS", "MISSING_REQUIRED_IDS", "DUPLICATE_PRIMARY_IDS"):
                    reason = type(exc).__name__
                diagnostics["rejected"][reason] = diagnostics["rejected"].get(reason, 0) + 1
                continue
            diagnostics["recognized"] += 1
            old = selected.get(kind)
            if old is not None and when <= old["when"]:
                continue
            selected[kind] = {"when": when, "stamp": when.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S KST"), "headers": columns, "rows": rows, "stats": stats, "sha": digest(columns, rows)}
    diagnostics["selected"] = {name: item["stats"]["rows"] for name, item in selected.items()}
    print("SFDC_3REPORT_DISCOVERY=" + json.dumps(diagnostics, sort_keys=True))
    if diagnostics_out is not None:
        diagnostics_out.update(diagnostics)
    return selected

def missing_report_types(selected):
    return sorted(set(CORE_REPORTS) - set(selected))

def main():
    dry = os.getenv("SFDC_REPORT_DRY_RUN", "true").lower() != "false"
    with imaplib.IMAP4_SSL("imap.exmail.qq.com", 993, timeout=45) as im:
        im.login(os.environ["CSS_QQ_MAIL_ADDRESS"], os.environ["CSS_QQ_MAIL_AUTH_CODE"])
        im.select("INBOX", readonly=True)
        discovery = {}
        selected = collect(im, diagnostics_out=discovery)
    # Print counts and checksums; never log customer contents.
    print("SFDC_3REPORT_AUDIT=" + json.dumps({k: {"received": v["stamp"], **v["stats"], "sha256": v["sha"]} for k, v in selected.items()}, sort_keys=True))
    missing = missing_report_types(selected)
    print("SFDC_3REPORT_COVERAGE=" + json.dumps({"present": sorted(selected), "missing": missing}, sort_keys=True))
    print("SFDC_SUBSCRIPTION_COVERAGE expected=4 present="+str(len(selected))+
          " quotation_header="+("FOUND" if HEADER_KIND in selected else "NOT_RECEIVED_OR_REJECTED"))
    if dry:
        print("SFDC_3REPORT_DRY_RUN=true")
        return
    if not selected:
        print("SFDC_3REPORT_NO_VALID_ATTACHMENT; previous staging preserved")
    cred = service_account.Credentials.from_service_account_info(json.loads(os.environ["GCP_SERVICE_ACCOUNT_JSON"]), scopes=["https://www.googleapis.com/auth/spreadsheets"])
    # Record an observable heartbeat even when all three reports were missing/invalid.
    # Never clear previously staged raw records in that case.
    write_verified(AuthorizedSession(cred), selected, diagnostics=discovery)
    print("SFDC_3REPORT_STAGED=" + ",".join(sorted(selected)))
    if missing and os.getenv("SFDC_REQUIRE_ALL_REPORTS", "true").lower() == "true":
        raise RuntimeError("SFDC_REPORT_COVERAGE_INCOMPLETE_" + "_".join(missing))

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("SFDC_3REPORT_FAILED=" + type(exc).__name__, file=sys.stderr)
        raise
