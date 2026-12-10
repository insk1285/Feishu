#!/usr/bin/env python3
"""Centralize selected GitHub Actions outcomes in one dedicated Sheets status tab.

Strictly a status ledger: no user mail, sales CRM mutation or source-sheet edits.
A successful workflow run is NOT formal task acceptance.
"""
import base64
import datetime as dt
import json
import os
import re
import sys
from urllib.parse import quote
import requests

REPO="insk1285/Feishu"
BOOK="1Fo0Tc6PQ3Ek0-33lmegScM_z8ST-ShUYQ0K3kD4PqnI"
TAB="Automation Workflow Runs"
UTC=dt.timezone.utc
KST=dt.timezone(dt.timedelta(hours=9))
HEADERS=["Workflow","Domain","Run State","Last Run UTC","Age Hours",
         "GitHub Run URL","Event","Checked KST","Verification Boundary","Workflow File"]
# A status row never claims user-facing email was sent or SFDC values saved.
from css_writer_schedule_watchdog import qq_sync_health, QQ_SYNC, css_source_health, CSS_SOURCE, CSS_SOURCE_STEPS, is_scheduled

WORKFLOWS=(
 ("QQ Mail Source","Mail",CSS_SOURCE,1.5,"Scheduled CSS collection/canonical append/heartbeat execution only; manual or push recovery cannot certify schedule; source freshness separately required"),
 ("SFDC 3-Report Ingest","Report","sfdc-three-report-email-digestion.yml",8,"3-report staging; not Salesforce writeback"),
 ("Lead Personal Audit","Lead","lead-unsent-gap-refresh.yml",8,"Exact personal sender evidence; no emails sent"),
 ("NBA Pipeline","Follow-up","nba-verified-pool-pipeline.yml",8,"Pool validation and approved scheduled staging"),
 ("Email Decision Sync","Mail","sfdc-email-decisions-sync.yml",4,"QQ/SFDC review-ledger parity; no user sends"),
 ("BI Mail Review Sync","Mail","bi-mail-review-sync.yml",4,"QQ mail exclusion decision audit; test and apply tracked separately"),
 ("Revenue / Parallel QA","Revenue","parallel-sales-verification.yml",12,"Read-only 4-track verification; not bank receipt"),
 ("Verified Net Revenue VAT","Revenue","css-revenue-net-vat.yml",12,"Source invoice filename + monthly gross parity; VAT-exclusive; not cash receipt"),
 ("Feishu Schema Audit","Payment","feishu-latest-four-schema.yml",4,"Raw table schema QA; failures block payment certification"),
 ("Integrity HOLD Board","Payment","integrity-hold-board.yml",12,"Runs payment/eTax, parity, quote, 3-report, mail-only and Drive freshness audits; HOLD blockers listed in Integrity HOLD tab; red only for NEW blocker or ERROR"),
 ("Feishu Project Sync","Projects","feishu-project-sync.yml",24,"Legacy workflow; replaced by Feishu Unified; not current project source proof"),
 ("Feishu Unified Writer","Payment","feishu-sources-unified.yml",6,"ACTIVE schedule 8/day. Exact source-to-mirror postcheck required; successful CI-only dispatch is NOT a writer materialization, no bank proof"),
 ("Feishu Recovery Watchdog","Automation","css-recurring-sources-watchdog.yml",6,"ACTIVE 3h check plus independent workflow_run; completed tests alone do not prove monitor/dispatch or source parity"),
 ("CSS Original/Mirror Audit","Audit","css-live-freshness-evidence.yml",8,"ACTIVE scheduled 4/day; snapshot mismatches remain HOLD, green job is not business acceptance"),
 ("QQ 2026 Historical Backfill","Mail","qq-mail-2026-backfill.yml",12,"ACTIVE 6h guarded backfill; skipped writer means no ingestion; historical UID missing is NOT customer leads"),
 ("Web Body Sync","Web","css-web-body-sync.yml",24,"Source-body caching/availability, not browser E2E"),
 ("CSS API Source Contract","Web","css-source-backed-api-contract.yml",36,"Real Sheets + local handler contract; NOT Vercel OAuth/Preview E2E"),
 ("Web Console CI","Web","css-central-operations-console-tests.yml",72,"Mock/static tests only; authenticated E2E pending"),
 ("CSS P0 Parallel","Automation","css-p0-parallel-verification.yml",18,"Eight independent execution results; none is formal acceptance"),
 ("CSS Release Policy","Release","css-vercel-build-scope-guard.yml",30,"CSS Production auto-deploy denied; Vercel Preview E2E not certified"),
 ("Operational Acceptance","Acceptance","css-operational-acceptance.yml",12,"Source readiness flags; payment and Preview RELEASE may remain BLOCK"),
 ("Payment Reconciliation","Payment","sales-payment-reconciliation.yml",24,"Derived finance QC, receipt and ownership not certified"),
 ("QQ General Mail Sync","Mail",QQ_SYNC,1.5,"Scheduled sync and independent mail audit execution only; no full UID/body completeness or auto replay"),

)


def parse_time(raw):
    if not raw:raise ValueError("EMPTY_RUN_TIMESTAMP")
    return dt.datetime.fromisoformat(raw.replace("Z","+00:00")).astimezone(UTC)


def evaluate_runs(runs, now, threshold_hours):
    valid=[r for r in runs if r.get("head_branch")=="main"]
    valid.sort(key=lambda r:r.get("created_at") or "",reverse=True)
    if not valid:
        return "NOT_RUN","",None,"",None
    top=valid[0]
    if top.get("status")!="completed":
        return "IN_PROGRESS",top.get("updated_at") or top.get("created_at") or "",None,top.get("event") or "",top
    t=parse_time(top.get("updated_at") or top.get("created_at"))
    age=round((now-t).total_seconds()/3600,1)
    conclusion=top.get("conclusion")
    status={"success":"PASS_EXECUTION_ONLY","failure":"FAILED","cancelled":"CANCELLED",
            "timed_out":"FAILED","action_required":"BLOCKED",
            "skipped":"SKIPPED"}.get(conclusion,"UNVERIFIED")
    if age>threshold_hours and status=="PASS_EXECUTION_ONLY":
        status="STALE"
    return status,t.strftime("%Y-%m-%dT%H:%M:%SZ"),age,top.get("event") or "",top


def bi_job_result(jobs):
    """Return only job conclusions; never infer user mail or CRM write success."""
    if not isinstance(jobs,list):
        return "JOB_DETAILS_UNAVAILABLE"
    by_name={}
    for job in jobs:
        if not isinstance(job,dict):continue
        name=job.get("name")
        if name in ("test","sync"):
            if name in by_name:
                return "AMBIGUOUS_JOB_DETAILS_REVIEW"
            by_name[name]=job.get("conclusion") if job.get("status")=="completed" else "in_progress"
    sync=by_name.get("sync","not_seen")
    checks=by_name.get("test","not_seen")
    # A successful operational sync never overrides a failed test run; overall
    # workflow state remains FAILED, with the factual job-level distinction.
    return "BI_JOB_DETAILS_SYNC_"+str(sync).upper()+"_TEST_"+str(checks).upper()


def github_job_fetch(run_id):
    if not isinstance(run_id,int) or run_id<=0:
        raise ValueError("INVALID_ACTIONS_RUN_ID")
    gh=os.environ.get("GITHUB_TOKEN")
    if not gh:raise RuntimeError("GITHUB_READ_TOKEN_MISSING")
    url="https://api.github.com/repos/"+REPO+"/actions/runs/"+str(run_id)+"/jobs"
    response=requests.get(url,headers={"Accept":"application/vnd.github+json",
        "Authorization":"Bearer "+gh,"X-GitHub-Api-Version":"2022-11-28"},
        params={"per_page":60},timeout=25)
    response.raise_for_status()
    result=response.json()
    jobs=result.get("jobs")
    if not isinstance(jobs,list) or result.get("total_count",0)>len(jobs):
        raise RuntimeError("INCOMPLETE_ACTIONS_JOB_EVIDENCE")
    return jobs


def latest_recent_success_evidence(runs, now, max_hours=12):
    """Evidence for an overlapping succeeded run, not a status override."""
    candidates=[]
    for x in runs:
        if x.get("head_branch")!="main" or x.get("status")!="completed" or x.get("conclusion")!="success":
            continue
        rid=x.get("id")
        if not isinstance(rid,int) or rid<=0:continue
        try:
            stamp=parse_time(x.get("updated_at") or x.get("created_at"))
            age=round((now-stamp).total_seconds()/3600,1)
        except (ValueError,TypeError):
            continue
        if 0<=age<=max_hours:
            candidates.append((stamp,rid,age))
    if not candidates:return "NO_RECENT_SUCCESS_EVIDENCE"
    stamp,rid,age=max(candidates)
    return "RECENT_SUCCESS_RUN_ID="+str(rid)+"; AGE_H="+str(age)+"; CANCELLED_OR_SKIPPED_NOT_CERTIFIED"


def feishu_writer_job_result(jobs):
    """Return fixed-label proof of executed jobs, never actual finance acceptance.

    GitHub marks a manual no-apply run green when only tests executed.
    Only all-four writer jobs completed successfully can be labeled as a
    successful materialization *execution*. Original source parity is still
    independently checked inside the ingest stage.
    """
    if not isinstance(jobs,list):
        return "JOB_DETAILS_UNAVAILABLE"
    required={"ingest","payment","lifecycle","monthly"}
    observed={}
    for job in jobs:
        if not isinstance(job,dict):return "JOB_DETAILS_UNAVAILABLE"
        name=job.get("name")
        if name in required:
            if name in observed:return "AMBIGUOUS_JOB_DETAILS_REVIEW"
            observed[name]=job.get("conclusion") if job.get("status")=="completed" else "in_progress"
    if observed.keys() != required:
        return "INCOMPLETE_WRITER_JOB_EVIDENCE"
    if all(status=="success" for status in observed.values()):
        return "ALL_FOUR_WRITER_JOBS_SUCCESS"
    if all(status=="skipped" for status in observed.values()):
        return "CI_ONLY_NO_APPLY"
    if "failure" in observed.values() or "timed_out" in observed.values():
        return "WRITER_JOB_FAILED"
    if "in_progress" in observed.values():return "WRITER_IN_PROGRESS"
    return "PARTIAL_WRITER_SCOPE_HOLD"


def watchdog_monitor_job_result(jobs):
    """A green tests-only watchdog run has not performed scheduled monitoring."""
    if not isinstance(jobs,list):
        return "JOB_DETAILS_UNAVAILABLE"
    matches=[j for j in jobs if isinstance(j,dict) and j.get("name")=="monitor"]
    if len(matches)!=1:
        return "MONITOR_JOB_AMBIGUOUS_OR_MISSING"
    job=matches[0]
    if job.get("status")!="completed":
        return "MONITOR_IN_PROGRESS"
    return {"success":"MONITOR_EXECUTED",
            "skipped":"MONITOR_SKIPPED",
            "failure":"MONITOR_FAILED",
            "cancelled":"MONITOR_CANCELLED"}.get(job.get("conclusion"),
                                                   "MONITOR_UNVERIFIED")


MAIL_MARKERS = {
    "css_added": re.compile(r"CSS_MAIL_SYNC_PASS new=(\d+) existing_keys=\d+ fetched_headers=\d+ direction=(?:both|inbound|outbound)"),
    "css_heartbeat": re.compile(r"CSS_MAIL_HEALTH_PASS latest_message=\S+ latest_ingest=([0-9T:.+Z-]+) age_hours=[\d.]+ stale_threshold_hours=[\d.]+"),
    "general_added": re.compile(r"FEISHU_MAIL_SYNC_PASS added=(\d+) scanned=\d+"),
    "general_readback": re.compile(r"MAIL_SINK_READBACK_PASS records=(\d+) smoke=\d+ duplicate_keys=0 writes=0"),
}


def mail_markers(lines):
    """Keep only complete, timestamped aggregate output lines from the job."""
    result = {}
    for line in lines:
        stamp, _, message = line.partition(" ")
        if not re.fullmatch(r"\d{4}-\d\d-\d\dT[\d:.]+Z", stamp):
            continue
        for name, pattern in MAIL_MARKERS.items():
            match = pattern.fullmatch(message)
            if match:
                if name in result:
                    raise ValueError("AMBIGUOUS_MAIL_OUTPUT")
                result[name] = match.group(1)
    return result


def github_mail_markers(job_id):
    if type(job_id) is not int or job_id <= 0:
        raise ValueError("INVALID_JOB_ID")
    url = f"https://api.github.com/repos/{REPO}/actions/jobs/{job_id}/logs"
    with requests.get(url, headers={"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"]},
                      stream=True, timeout=30) as response:
        response.raise_for_status()
        return mail_markers(line.decode("utf-8", errors="replace") for line in response.iter_lines())


def mail_data_evidence(filename, runs, now, job_fetch, marker_fetch):
    """A collector's own output plus independent readback; manual probes have no sync marker."""
    events = {"workflow_dispatch", "schedule"}
    if filename == CSS_SOURCE:
        events.add("push")
    candidates = [r for r in runs if r.get("head_branch") == "main" and r.get("event") in events
                  and r.get("status") == "completed" and r.get("conclusion") == "success"]
    for run in sorted(candidates, key=lambda r: r["created_at"], reverse=True)[:3]:
        rid = run["id"]
        if type(rid) is not int or rid <= 0:
            raise ValueError("INVALID_RUN_ID")
        jobs = job_fetch(rid)
        required = ("css-mail",) if filename == CSS_SOURCE else ("feishu", "mail_audit")
        matched = [j for j in jobs if j["name"] in required]
        if (len(matched) != len(required) or {j["name"] for j in matched} != set(required)
                or any(j["status"] != "completed" or j["conclusion"] != "success" for j in matched)):
            continue
        by_name = {j["name"]: j for j in matched}
        if filename == CSS_SOURCE:
            job = by_name["css-mail"]
            steps = [s for s in job["steps"] if s["name"] in CSS_SOURCE_STEPS]
            if (len(steps) != len(CSS_SOURCE_STEPS) or {s["name"] for s in steps} != set(CSS_SOURCE_STEPS)
                    or any(s["status"] != "completed" or s["conclusion"] != "success" for s in steps)):
                continue
            marks = marker_fetch(job["id"])
            if not {"css_added", "css_heartbeat"} <= marks.keys():
                continue
            ingest = parse_time(marks["css_heartbeat"])
            checked = parse_time(job["completed_at"])
            if ingest > checked:
                continue
            detail = f"added={marks['css_added']} last_ingest_utc={ingest.isoformat()}"
        else:
            marks = marker_fetch(by_name["feishu"]["id"])
            if "general_added" not in marks:
                continue
            audit = by_name["mail_audit"]
            stored = marker_fetch(audit["id"]).get("general_readback")
            if stored is None or int(stored) < int(marks["general_added"]):
                continue
            checked = parse_time(audit["completed_at"])
            detail = f"added={marks['general_added']} stored={stored} duplicate_keys=0"
        if parse_time(run["created_at"]) <= checked <= now:
            return f"DATA_READBACK {run['event']} #{rid} checked_utc={checked.isoformat()} {detail}"
    return "DATA_READBACK_UNVERIFIED"


def make_rows(fetch, now, job_fetch=None, marker_fetch=None):
    rows=[]
    seen=set()
    for label,group,filename,threshold,boundary in WORKFLOWS:
        if filename in seen:raise ValueError("DUPLICATE_WORKFLOW_FILENAME")
        seen.add(filename)
        runs=fetch(filename)
        source_runs=runs
        if filename in (QQ_SYNC,CSS_SOURCE):
            runs=[r for r in runs if is_scheduled(r) and r.get("head_branch")=="main"]
        state,time,age,event,run=evaluate_runs(runs,now,threshold)
        url=""
        if run:
            rid=run.get("id")
            if not isinstance(rid,int) or rid<=0:raise ValueError("INVALID_ACTIONS_RUN_ID")
            url="https://github.com/"+REPO+"/actions/runs/"+str(rid)
        detail=boundary
        if state in ("CANCELLED","SKIPPED"):
            detail=detail+"; "+latest_recent_success_evidence(runs,now)
        if filename=="bi-mail-review-sync.yml" and run is not None:
            if job_fetch is None:
                detail=boundary+"; BI_JOB_DETAILS_NOT_FETCHED"
            else:
                try:
                    detail=boundary+"; "+bi_job_result(job_fetch(run["id"]))
                except (requests.RequestException,RuntimeError,ValueError):
                    # Keep run-level FAILED/STALE unchanged if job API unavailable.
                    detail=boundary+"; BI_JOB_DETAILS_UNAVAILABLE"
        if filename=="feishu-sources-unified.yml" and run is not None:
            if job_fetch is None:
                detail=boundary+"; MATERIALIZATION_JOB_SCOPE_UNVERIFIED"
            else:
                try:
                    proof=feishu_writer_job_result(job_fetch(run["id"]))
                except (requests.RequestException,RuntimeError,ValueError):
                    proof="JOB_DETAILS_UNAVAILABLE"
                detail=boundary+"; "+proof
                if state in ("PASS_EXECUTION_ONLY","STALE"):
                    if proof=="CI_ONLY_NO_APPLY":
                        state="NO_APPLY"
                    elif proof!="ALL_FOUR_WRITER_JOBS_SUCCESS":
                        state="UNVERIFIED_WRITER_SCOPE"
        if filename=="css-recurring-sources-watchdog.yml" and run is not None:
            if job_fetch is None:
                detail=boundary+"; MONITOR_JOB_SCOPE_UNVERIFIED"
            else:
                try:
                    proof=watchdog_monitor_job_result(job_fetch(run["id"]))
                except (requests.RequestException,RuntimeError,ValueError):
                    proof="JOB_DETAILS_UNAVAILABLE"
                detail=boundary+"; "+proof
                if state in ("PASS_EXECUTION_ONLY","STALE"):
                    if proof=="MONITOR_SKIPPED":
                        state="NO_MONITOR"
                    elif proof!="MONITOR_EXECUTED":
                        state="UNVERIFIED_MONITOR_SCOPE"
        if filename in (QQ_SYNC,CSS_SOURCE):
            health = qq_sync_health if filename==QQ_SYNC else css_source_health
            proof = health(runs,now,job_fetch or (lambda rid: None))
            if proof["run_id"] is not None:
                selected=[r for r in runs if r.get("id")==proof["run_id"]]
                if len(selected)!=1:
                    raise RuntimeError("SCHEDULE_PROOF_RUN_MISMATCH")
                _,time,_,event,run=evaluate_runs(selected,now,threshold)
                url="https://github.com/"+REPO+"/actions/runs/"+str(proof["run_id"])
            detail = boundary+"; "+proof["state"]
            age = proof["schedule_age_hours"]
            sync_states = {"RECENT_SCHEDULE_EXECUTION":"PASS_EXECUTION_ONLY",
                           "STALE_WARNING":"STALE","STALE_CRITICAL":"STALE",
                           "RUNNING":"IN_PROGRESS","STALLED_RUN_HOLD":"STALE",
                           "NO_SCHEDULE_HISTORY_HOLD":"NOT_RUN",
                           "LATEST_SCHEDULE_FAILURE_HOLD":"FAILED"}
            state = sync_states.get(proof["state"],"UNVERIFIED_WRITER_SCOPE")
            if marker_fetch and job_fetch:
                try:
                    evidence = mail_data_evidence(filename, source_runs, now, job_fetch, marker_fetch)
                except (requests.RequestException, RuntimeError, ValueError, KeyError, TypeError):
                    evidence = "DATA_READBACK_UNAVAILABLE"
                detail += "; " + evidence
        rows.append([label,group,state,time,str(age) if age is not None else "",
                     url,event,now.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S KST"),
                     detail,filename])
    return [HEADERS]+rows


# Fetch active recurring production events separately so PR/push CI traffic
# cannot hide the last *scheduled* materialization or monitoring execution.
# Legacy workflows keep the original behavior for backward compatibility.
RECURRING_EVENTS={
    "feishu-sources-unified.yml": ("schedule","workflow_dispatch"),
    "css-recurring-sources-watchdog.yml": ("schedule","workflow_dispatch","workflow_run"),
    "css-live-freshness-evidence.yml": ("schedule","workflow_dispatch"),
    "qq-mail-2026-backfill.yml": ("schedule","workflow_dispatch"),
    QQ_SYNC: ("schedule", None),
    CSS_SOURCE: ("schedule", None),
}


def github_fetch(filename):
    gh=os.environ.get("GITHUB_TOKEN")
    if not gh:raise RuntimeError("GITHUB_READ_TOKEN_MISSING")
    url="https://api.github.com/repos/"+REPO+"/actions/workflows/"+quote(filename)+"/runs"
    events=RECURRING_EVENTS.get(filename, (None,))
    by_id={}
    for event in events:
        params={"branch":"main","per_page":40 if event else 12}
        mail_feed = filename in (CSS_SOURCE, QQ_SYNC) and event is None
        if mail_feed:
            # Search-backed event filters can lag the workflow's unfiltered feed.
            params = {"per_page": 50}
        if event:params["event"]=event
        response=requests.get(url,headers={"Accept":"application/vnd.github+json",
            "Authorization":"Bearer "+gh,"X-GitHub-Api-Version":"2022-11-28"},
            params=params,timeout=35)
        response.raise_for_status()
        data=response.json()
        rows=data.get("workflow_runs")
        if not isinstance(rows,list):raise RuntimeError("GITHUB_WORKFLOW_RUNS_MISSING")
        page_ids=set()
        for row in rows:
            if not isinstance(row,dict):raise RuntimeError("GITHUB_WORKFLOW_RUN_INVALID")
            if event and (row.get("event")!=event or row.get("head_branch")!="main"):
                raise RuntimeError("GITHUB_PRODUCTION_RUN_SCOPE_INVALID")
            rid=row.get("id")
            if type(rid) is not int or rid<=0 or rid in page_ids or (rid in by_id and not mail_feed):
                raise RuntimeError("GITHUB_WORKFLOW_RUN_ID_INVALID")
            page_ids.add(rid)
            if mail_feed:
                if row.get("head_branch")!="main" or row.get("event") not in ("schedule","workflow_dispatch","push"):
                    continue
            by_id[rid] = row
    return list(by_id.values())


def google_client():
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession

    raw=os.environ.get("CKD_DRIVE_SA_JSON")
    if not raw:raise RuntimeError("SHEET_WRITER_CREDENTIAL_MISSING")
    try:
        info=json.loads(raw)
    except (ValueError,TypeError):
        info=json.loads(base64.b64decode(raw))
    creds=service_account.Credentials.from_service_account_info(
        info,scopes=["https://www.googleapis.com/auth/spreadsheets"])
    return AuthorizedSession(creds)


def publish(session, rows):
    base="https://sheets.googleapis.com/v4/spreadsheets/"+BOOK
    metadata=session.get(base,params={"fields":"sheets.properties(title,sheetId,gridProperties)"},timeout=35)
    metadata.raise_for_status()
    options=[x["properties"] for x in metadata.json().get("sheets",[])
             if x.get("properties",{}).get("title")==TAB]
    if options:
        props=options[0]
        if props.get("gridProperties",{}).get("columnCount",0)<len(HEADERS):
            raise ValueError("WORKFLOW_HEALTH_COLUMN_CAPACITY_INVALID")
    else:
        create=session.post(base+":batchUpdate",json={"requests":[{"addSheet":{
            "properties":{"title":TAB,"gridProperties":{"rowCount":100,
                "columnCount":len(HEADERS),"frozenRowCount":1}}}}]},timeout=35)
        create.raise_for_status()
    location=base+"/values/"+quote("'"+TAB+"'!A1:J"+str(len(rows)),safe="")
    up=session.put(location,params={"valueInputOption":"RAW"},
        json={"values":rows},timeout=45)
    up.raise_for_status()
    check=session.get(location,timeout=45)
    check.raise_for_status()
    if check.json().get("values")!=rows:
        raise RuntimeError("CENTRAL_RUN_STATUS_READBACK_MISMATCH")
    return sum(r[2]=="FAILED" for r in rows[1:])


def main():
    now=dt.datetime.now(UTC)
    rows=make_rows(github_fetch,now,job_fetch=github_job_fetch,marker_fetch=github_mail_markers)
    if len(rows)!=len(WORKFLOWS)+1:
        raise RuntimeError("WORKFLOW_COVERAGE_INVALID")
    failures=publish(google_client(),rows)
    print("CENTRAL_WORKFLOW_STATUS=WRITTEN READBACK_VERIFIED=true "+
          "TRACKED="+str(len(WORKFLOWS))+" FAILURES="+str(failures))
    # Recording a failed upstream workflow is an expected, valuable audit
    # outcome; it must not be mislabeled as failure of the publisher itself.


if __name__=="__main__":
    try:main()
    except Exception as e:
        print("CENTRAL_WORKFLOW_PUBLISH_FAILED="+type(e).__name__,file=sys.stderr)
        sys.exit(1)
