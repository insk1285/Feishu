#!/usr/bin/env python3
"""Refresh NBA Action Pool from existing Google Sheets sources, preserving decisions.

No changes to NBA Decision Checkboxes. Does not send mail or modify SFDC.
Stops safely before writing if candidate count exceeds pool grid capacity.
"""
import os
import json
import time
from googleapiclient.errors import HttpError
from datetime import date, datetime, timedelta, timezone
from googleapiclient.discovery import build
from nba_google_auth import auth
from today_action_v2 import mail_rows
from today_action_top10 import css_rows
from personal_lead_priority import personal_lead_rows

BOOK = os.getenv("NBA_SHEET_ID", "1Fo0Tc6PQ3Ek0-33lmegScM_z8ST-ShUYQ0K3kD4PqnI")
MAIL_BOOK = os.getenv("CSS_SHEET_ID", "1753nq7_zX-6ae7srmJryHrFECEG5L9Mjf7JvjrbFxVY")
FIELDS = ["Rank", "Priority", "Score", "Source", "Record ID", "Institution",
          "Customer", "Project ID", "Issue", "Next Action", "Due/Event Date",
          "Verification", "Source Tab", "Snapshot Date"]


def fetch(api, book, tab, bound):
    # Retry only idempotent reads and only transient HTTP statuses.
    for attempt in range(3):
        try:
            result = api.values().get(spreadsheetId=book, range=f"'{tab}'!A1:{bound}",
                                      valueRenderOption="FORMATTED_VALUE").execute()
            break
        except HttpError as exc:
            status = int(exc.resp.status)
            if status not in (429, 500, 502, 503, 504) or attempt == 2:
                raise RuntimeError(f"NBA_SOURCE_READ_FAILED status={status} attempts={attempt+1}") from None
            print(f"NBA_SOURCE_READ_RETRY status={status} attempt={attempt+1}", flush=True)
            time.sleep(2 ** attempt)
    matrix = result.get("values", [])
    if not matrix:
        raise ValueError(f"Source tab empty: {tab}")
    names = matrix[0]
    return [dict(zip(names, (row + [""] * len(names))[:len(names)])) for row in matrix[1:]]


def build_candidates(css, leads, mail, today):
    values = css_rows(css, today) + personal_lead_rows(leads, today) + mail_rows(mail)
    unique = {}
    for row in values:
        source, record_id = str(row.get("Source", "")).strip(), str(row.get("Record ID", "")).strip()
        if not source or not record_id:
            continue
        identity = (source.upper(), record_id.upper())
        if identity not in unique or int(row["Score"]) > int(unique[identity]["Score"]):
            unique[identity] = row
    ranked = sorted(unique.values(), key=lambda r: (-int(r["Score"]), r["Source"], r["Record ID"]))
    result = []
    for idx, item in enumerate(ranked, 1):
        result.append([idx, item.get("Priority", ""), int(item.get("Score", 0)),
            item["Source"], item["Record ID"], item.get("Institution", ""),
            item.get("Customer", ""), item.get("Project ID", ""), item.get("Issue", ""),
            item.get("Action", ""), item.get("Due Date", ""), item.get("Verification", ""),
            item.get("Source Tab", ""), today.isoformat()])
    return result


def source_rows(metadata, title):
    """Use native grid capacity, never a stale row cap, for completeness gates.

    A missing/unbounded tab cannot be interpreted as a complete Lead audit.
    Keep the 10,000 row safety limit until a separately reviewed pagination
    design exists; do not silently truncate at a lower historical default.
    """
    sheets = metadata.get("sheets")
    if not isinstance(sheets, list):
        raise ValueError("NBA_SOURCE_GRID_METADATA_UNAVAILABLE")
    matches = [s.get("properties") or {} for s in sheets
               if (s.get("properties") or {}).get("title") == title]
    if len(matches) != 1:
        raise ValueError("NBA_SOURCE_TAB_MISSING_OR_AMBIGUOUS")
    grid = matches[0].get("gridProperties") or {}
    count = grid.get("rowCount")
    if type(count) is not int or count < 1 or count > 10000:
        raise ValueError("NBA_SOURCE_GRID_SIZE_UNVERIFIED")
    return count


def full_lead_id_parity(leads, sf):
    """Count all populated rows; never log private Lead IDs."""
    def collect(rows, key):
        populated = [r for r in rows if any(str(v or "").strip() for v in r.values())]
        ids = [str(r.get(key) or "").strip().upper() for r in populated]
        nonempty = [i for i in ids if i]
        unique = set(nonempty)
        return unique, len(populated), len(ids)-len(nonempty), len(nonempty)-len(unique)

    audited, audit_rows, audit_blank, audit_duplicates = collect(leads, "Lead ID")
    latest, source_rows_count, source_blank, source_duplicates = collect(sf, "SFDC Lead ID")
    equal = bool(latest) and audited == latest
    return {
        "source_rows": source_rows_count, "audit_rows": audit_rows,
        "source_ids": len(latest), "audit_ids": len(audited),
        "source_only": len(latest-audited), "audit_only": len(audited-latest),
        "source_blank_ids": source_blank, "audit_blank_ids": audit_blank,
        "source_duplicate_ids": source_duplicates, "audit_duplicate_ids": audit_duplicates,
        "id_sets_equal": equal,
        "valid": equal and not any((source_blank, audit_blank, source_duplicates, audit_duplicates)),
    }


def lead_pool_drift(expected, observed):
    """Compare current generated Lead membership and evidence, aggregate only."""
    if not observed or observed[0][:9] != FIELDS[3:12]:
        return {"state":"POOL_SCHEMA_UNVERIFIED"}
    valid = {"NO_PERSONAL_OUTBOUND_EVIDENCE", "SENT_BEFORE_LEAD_ONLY"}
    def collect(rows, source_col, id_col, status_col):
        result = {}
        invalid = duplicates = 0
        for row in rows:
            def cell(i):
                return str(row[i] or "").strip().upper() if len(row)>i else ""
            if cell(source_col) != "LEAD":
                continue
            ident, status = cell(id_col), cell(status_col)
            if not ident or status not in valid:
                invalid += 1
                continue
            if ident in result:
                duplicates += 1
                continue
            result[ident] = status
        return result, invalid, duplicates
    wanted, ei, ed = collect(expected, 3, 4, 11)
    actual, ai, ad = collect(observed[1:], 0, 1, 8)
    missing = wanted.keys() - actual.keys()
    extra = actual.keys() - wanted.keys()
    mismatch = sum(wanted[k] != actual[k] for k in wanted.keys() & actual.keys())
    equal = not any((missing, extra, mismatch, ei, ed, ai, ad))
    return {"state":"MATCH_OBSERVED" if equal else "DRIFT_REVIEW",
            "expected_lead_ids":len(wanted),"observed_lead_ids":len(actual),
            "missing":len(missing),"extra":len(extra),"mail_status_mismatch":mismatch,
            "expected_invalid":ei,"expected_duplicates":ed,
            "observed_invalid":ai,"observed_duplicates":ad}


def sync(api, dry_run=True):
    today = date.today()
    metadata = api.get(
        spreadsheetId=BOOK,
        fields="sheets(properties(title,gridProperties(rowCount)))",
    ).execute()
    leads = fetch(api, BOOK, "Lead My Sent Audit",
                  "T" + str(source_rows(metadata, "Lead My Sent Audit")))
    sf = fetch(api, BOOK, "SFDC Email Leads Raw",
               "W" + str(source_rows(metadata, "SFDC Email Leads Raw")))
    # Fail closed if the personal audit is stale or does not cover the latest
    # report: avoid publishing false "never contacted" first-email tasks.
    parity = full_lead_id_parity(leads, sf)
    print("NBA_FULL_LEAD_ID_PARITY=" + json.dumps(parity, sort_keys=True), flush=True)
    if not parity["valid"]:
        raise ValueError("Personal sent audit IDs do not match latest SFDC Lead Report or row integrity failure")
    # Health is a label/value ledger rather than a conventional table.
    state_matrix = api.values().get(spreadsheetId=BOOK,
        range="'Automation Health'!A1:D40", valueRenderOption="FORMATTED_VALUE"
        ).execute().get("values", [])
    status = next((r for r in state_matrix if r and r[0] == "Lead My Sent Audit"), None)
    if not status or len(status)<3 or status[2]!="PASS_VERIFIED":
        raise ValueError("Personal sent audit health is not verified")
    time_values = [str(r.get("Latest QQ Outbound Checked","")).strip() for r in leads]
    if not time_values or any(t!=time_values[0] for t in time_values):
        raise ValueError("Personal QQ freshness timestamp missing or inconsistent")
    try:
        last_qq = datetime.fromisoformat(time_values[0].replace("Z","+00:00"))
    except ValueError as exc:
        raise ValueError("Personal QQ freshness timestamp malformed") from exc
    if last_qq.tzinfo is None or abs((datetime.now(timezone.utc)-last_qq).total_seconds())>72*3600:
        raise ValueError("Personal QQ outbound audit stale")
    css = fetch(api, BOOK, "BI Followup Unified",
                "W" + str(source_rows(metadata, "BI Followup Unified")))
    mail = fetch(api, MAIL_BOOK, "BI Unanswered Triage", "U1200")
    rows = build_candidates(css, leads, mail, today)
    # Protect durable decisions: NEVER requeue a checked or explicitly
    # excluded record on the next pool refresh.
    checkbox_matrix = api.values().get(spreadsheetId=BOOK,
        range="'NBA Decision Checkboxes'!A1:C" +
              str(source_rows(metadata, "NBA Decision Checkboxes")),
        valueRenderOption="UNFORMATTED_VALUE").execute().get("values", [])
    if not checkbox_matrix or checkbox_matrix[0][:2] != ["Source","Record ID"]:
        raise ValueError("Persistent decision checkbox ledger unavailable")
    completed = {(str(x[0]).strip().upper(),str(x[1]).strip().upper())
                 for x in checkbox_matrix[1:] if len(x)>2 and
                 str(x[2]).strip().upper() in {"TRUE","1","DONE","YES"}}
    decision_rows = fetch(api, BOOK, "Lead Decision Ledger",
                          "G" + str(source_rows(metadata, "Lead Decision Ledger")))
    blocked = {"DONE","CLOSED","EXCLUDED","SKIP","RESOLVED"}
    excluded = {("LEAD",str(x.get("Lead ID","")).strip().upper())
                for x in decision_rows
                if str(x.get("Decision","")).strip().upper() in blocked}
    rows = [x for x in rows if (str(x[3]).upper(),str(x[4]).upper())
            not in completed|excluded]
    contacted = {str(r.get("Lead ID", "")).strip().upper() for r in leads
                 if str(r.get("My Mail Status", "")).strip().upper()
                 == "SENT_AFTER_LEAD_CONFIRMED"}
    leaks = [r[4] for r in rows if r[3] == "LEAD" and str(r[4]).upper() in contacted]
    if leaks:
        # Public CI logs must not reveal private SFDC Lead identifiers.
        raise ValueError("CONFIRMED_SENT_LEAD_REENTRY_BLOCKED_COUNT_" + str(len(leaks)))
    # Re-rank after excluded/checked records have been removed.
    for index, item in enumerate(rows, 1):
        item[0] = index
    grid = source_rows(metadata, "NBA Action Pool")
    if not rows or len(rows) + 1 > grid:
        raise ValueError(f"Unsafe candidate count={len(rows)} exceeds pool capacity={grid}")
    if dry_run:
        print(f"NBA_POOL_DRY_RUN={len(rows)} GRID={grid}")
        try:
            observed = api.values().get(spreadsheetId=BOOK,
                range=f"'NBA Action Pool'!D1:L{grid}",
                valueRenderOption="FORMATTED_VALUE").execute().get("values", [])
            drift = lead_pool_drift(rows, observed)
        except Exception:
            # Diagnostic-only read: do not log arbitrary API payload or IDs.
            drift = {"state":"POOL_READ_UNAVAILABLE"}
        print("NBA_LEAD_POOL_DRIFT="+json.dumps(drift,sort_keys=True),flush=True)
        return len(rows)
    # One values batch update: never clear the active pool before its replacement is ready.
    # Blank stale A:N tail in the same request; leave O:P and checkbox ledger untouched.
    replacement = rows + [[""] * len(FIELDS) for _ in range(grid - 1 - len(rows))]
    api.values().batchUpdate(
        spreadsheetId=BOOK,
        body={"valueInputOption":"RAW","data":[{
            "range":f"'NBA Action Pool'!A2:N{grid}",
            "values":replacement,
        }]},
    ).execute()
    # Read back the actual stable Source/Record ID pairs before reporting PASS.
    observed = api.values().get(spreadsheetId=BOOK,
        range=f"'NBA Action Pool'!D2:E{len(rows)+1}",
        valueRenderOption="FORMATTED_VALUE").execute().get("values", [])
    expected_keys = [(str(r[3]).strip().upper(),str(r[4]).strip().upper()) for r in rows]
    actual_keys = [(str(r[0]).strip().upper(),str(r[1]).strip().upper())
                   for r in observed if len(r)>=2 and str(r[0]).strip()]
    if actual_keys != expected_keys:
        raise ValueError("NBA pool readback mismatched candidate stable IDs")
    lead_first = sum(r[3]=="LEAD" and r[11]=="NO_PERSONAL_OUTBOUND_EVIDENCE" for r in rows)
    lead_prior = sum(r[3]=="LEAD" and r[11]=="SENT_BEFORE_LEAD_ONLY" for r in rows)
    print(f"NBA_POOL_UPDATED={len(rows)} DECISIONS_UNCHANGED=true "
          f"PERSONAL_LEAD_FIRST={lead_first} PERSONAL_LEAD_PRIOR_ONLY={lead_prior} "
          "READBACK_VERIFIED=true")
    return len(rows)


def main():
    sync(auth(), dry_run=os.getenv("NBA_DRY_RUN", "true").lower() != "false")


if __name__ == "__main__":
    main()
