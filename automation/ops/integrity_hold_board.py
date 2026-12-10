#!/usr/bin/env python3
"""Integrity HOLD Board: one status for the fail-closed read-only audits.

The board workflow calls each audit as a reusable workflow with HOLD_BOARD=true.
This script then reads the ``HOLD_RECORD`` lines from the same run's job logs,
compares blocker codes with the previous board state, publishes the table to
the private "Integrity HOLD" tab with readback, and fails only when:
  - a blocker appears that the previous run did not have (NEW),
  - any audit ERRORed or any called job failed, or
  - an expected audit produced no record (coverage gap).
A blocker that persists stays visible on the sheet without turning the run red.
"""
import datetime as dt
import json
import os
import pathlib
import re
import sys
from urllib.parse import quote

import requests

REPO = "insk1285/Feishu"
BOOK = "1Fo0Tc6PQ3Ek0-33lmegScM_z8ST-ShUYQ0K3kD4PqnI"
TAB = "Integrity HOLD"
KST = dt.timezone(dt.timedelta(hours=9))
STATE_PATH = pathlib.Path(os.environ.get("HOLD_STATE_PATH", "hold-state/board.json"))
HEADERS = ["Audit", "Workflow", "State", "Blocker", "Change", "First Seen UTC",
           "Checked KST", "Board Run URL"]

# audit id -> workflow file. Every id must report on every board run.
EXPECTED = {
    "drive_sink_freshness": "css-drive-source-sink-freshness.yml",
    "quote_source": "feishu-quote-source-audit.yml",
    "sfdc_3report_value": "sfdc-3report-quote-value-audit.yml",
    "mail_only_invoice": "css-qq-tax-invoice-mail-only-audit.yml",
    "payment_schema": "feishu-payment-audit.yml",
    "etax_dated": "feishu-payment-audit.yml",
    "etax_crosswalk": "feishu-payment-audit.yml",
    "etax_personal_qq": "feishu-payment-audit.yml",
    "etax_manual_review": "feishu-payment-audit.yml",
    "etax_monthly": "feishu-payment-audit.yml",
    "parity_keys": "qq-css-invoice-parity.yml",
    "parity_freshness": "qq-css-invoice-parity.yml",
    "parity_targeted_proof": "qq-css-invoice-parity.yml",
}
RECORD = re.compile(r"^\S+Z HOLD_RECORD audit=([a-z0-9_]+) state=([A-Z]+) rc=(-?[0-9]+) blockers=(\S+)\s*$")
CODE = re.compile(r"^[A-Z][A-Z0-9_]{3,79}$")


def parse_records(lines):
    out = {}
    for line in lines:
        m = RECORD.match(line.rstrip("\r\n"))
        if not m:
            continue
        audit, state, _rc, raw = m.groups()
        rec = {"state": state}
        if audit not in EXPECTED or state not in {"PASS", "HOLD", "ERROR"}:
            raise ValueError("HOLD_RECORD_INVALID")
        codes = [] if raw == "-" else raw.split(",")
        if not all(isinstance(c, str) and CODE.match(c) for c in codes):
            raise ValueError("HOLD_RECORD_CODE_INVALID")
        out[audit] = {"state": rec["state"], "blockers": sorted(set(codes))}
    return out


def evaluate(records, failed_jobs, previous, now_iso):
    """Return (rows, summary, next_state). previous maps 'audit|code' -> first seen."""
    baseline = previous is None
    previous = previous or {}
    current = {}
    errors, missing, new = [], [], []
    rows = []
    for audit, workflow in EXPECTED.items():
        rec = records.get(audit)
        if rec is None:
            missing.append(audit)
            rows.append([audit, workflow, "MISSING", "", "COVERAGE_GAP", "", None, None])
            continue
        if rec["state"] == "ERROR":
            errors.append(audit)
        if rec["state"] == "PASS":
            rows.append([audit, workflow, "PASS", "", "", "", None, None])
            continue
        for code in rec["blockers"] or ["NO_CODE"]:
            key = audit + "|" + code
            first = previous.get(key)
            if first is None:
                first = now_iso
                change = "BASELINE" if baseline else "NEW"
                if not baseline and rec["state"] == "HOLD":
                    new.append(key)
            else:
                change = "KNOWN"
            current[key] = first
            rows.append([audit, workflow, rec["state"], code, change, first, None, None])
    resolved = sorted(set(previous) - set(current))
    for key in resolved:
        audit, code = key.split("|", 1)
        rows.append([audit, EXPECTED.get(audit, ""), "CLEARED", code, "RESOLVED", previous[key], None, None])
    summary = {"new": sorted(new), "resolved": resolved, "errors": sorted(errors),
               "missing": sorted(missing), "failed_jobs": sorted(failed_jobs),
               "holds": len(current), "baseline": baseline}
    # A missing audit keeps its previous blockers so it cannot look "resolved".
    next_state = dict(current)
    for key, first in previous.items():
        if key.split("|", 1)[0] in missing:
            next_state[key] = first
    if missing:
        summary["resolved"] = [k for k in resolved if k.split("|", 1)[0] not in missing]
    return rows, summary, next_state


def failed(summary):
    return bool(summary["new"] or summary["errors"] or summary["missing"] or summary["failed_jobs"])


def github_get(path, **params):
    token = os.environ["GITHUB_TOKEN"]
    r = requests.get("https://api.github.com/repos/" + REPO + path, params=params, timeout=40,
                     headers={"Authorization": "Bearer " + token,
                              "Accept": "application/vnd.github+json"})
    r.raise_for_status()
    return r


def run_jobs(run_id):
    jobs, page = [], 1
    while True:
        batch = github_get(f"/actions/runs/{run_id}/jobs", per_page=100, page=page).json()["jobs"]
        jobs.extend(batch)
        if len(batch) < 100:
            return jobs
        page += 1


def google_session():
    from publish_central_workflow_health import google_client
    return google_client()


def publish(session, rows):
    base = "https://sheets.googleapis.com/v4/spreadsheets/" + BOOK
    meta = session.get(base, params={"fields": "sheets.properties(title,sheetId,gridProperties)"}, timeout=35)
    meta.raise_for_status()
    props = [x["properties"] for x in meta.json().get("sheets", [])
             if x.get("properties", {}).get("title") == TAB]
    need = max(len(rows) + 20, 100)
    if not props:
        session.post(base + ":batchUpdate", json={"requests": [{"addSheet": {"properties": {
            "title": TAB, "gridProperties": {"rowCount": need, "columnCount": len(HEADERS),
                                             "frozenRowCount": 1}}}}]}, timeout=35).raise_for_status()
    else:
        grid = props[0].get("gridProperties", {})
        if grid.get("rowCount", 0) < need or grid.get("columnCount", 0) < len(HEADERS):
            raise ValueError("INTEGRITY_HOLD_TAB_CAPACITY_INVALID")
    clear = base + "/values/" + quote("'" + TAB + "'!A1:H", safe="") + ":clear"
    session.post(clear, timeout=35).raise_for_status()
    loc = base + "/values/" + quote("'" + TAB + "'!A1:H" + str(len(rows)), safe="")
    session.put(loc, params={"valueInputOption": "RAW"}, json={"values": rows}, timeout=45).raise_for_status()
    check = session.get(loc, timeout=45)
    check.raise_for_status()
    if check.json().get("values") != rows:
        raise RuntimeError("INTEGRITY_HOLD_READBACK_MISMATCH")


def main():
    run_id = int(os.environ["GITHUB_RUN_ID"])
    self_job = os.environ.get("BOARD_JOB_NAME", "board")
    now = dt.datetime.now(dt.timezone.utc)
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    jobs = [j for j in run_jobs(run_id) if j["name"] != self_job]
    failed_jobs = [j["name"] for j in jobs if j.get("conclusion") == "failure"]
    lines = []
    for job in jobs:
        if job.get("status") == "completed" and job.get("conclusion") in {"success", "failure"}:
            lines.extend(github_get(f"/actions/jobs/{job['id']}/logs").text.splitlines())
    records = parse_records(lines)
    previous = json.loads(STATE_PATH.read_text()) if STATE_PATH.exists() else None
    rows, summary, next_state = evaluate(records, failed_jobs, previous, now_iso)
    checked = now.astimezone(KST).strftime("%Y-%m-%d %H:%M KST")
    url = f"https://github.com/{REPO}/actions/runs/{run_id}"
    table = [HEADERS] + [r[:6] + [checked, url] for r in rows]
    publish(google_session(), table)
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(next_state, sort_keys=True))
    print("INTEGRITY_HOLD_BOARD=" + json.dumps(summary, sort_keys=True))
    with open(os.environ.get("GITHUB_STEP_SUMMARY", os.devnull), "a", encoding="utf-8") as s:
        s.write("### Integrity HOLD Board\n\n| Audit | State | Blocker | Change |\n|---|---|---|---|\n")
        for r in rows:
            s.write(f"| {r[0]} | {r[2]} | {r[3]} | {r[4]} |\n")
    return 1 if failed(summary) else 0


if __name__ == "__main__":
    sys.exit(main())
