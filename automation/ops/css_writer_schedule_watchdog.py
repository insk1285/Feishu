#!/usr/bin/env python3
"""GitHub Actions recurring writer watchdog. Only existing authorized pipeline may run.

The independent cron protects against delayed/missed GitHub schedule ticks.
No customer data is queried by this script. An eligible stale *previously
successful* Feishu writer can be dispatched at most once per cooldown;
the existing unified workflow retains its tests, concurrency and approval
scope. QQ historical ingestion is monitored only, never auto-dispatched.
"""
import datetime as dt
import json
import os
from pathlib import Path
import sys
import urllib.error
import urllib.parse
import urllib.request

UTC = dt.timezone.utc
FEISHU = "feishu-sources-unified.yml"
QQ = "qq-mail-2026-backfill.yml"
QQ_SYNC = "qq-mail-feishu-sync.yml"
CSS_SOURCE = "css-mail-readonly.yml"
CSS_SOURCE_STEPS = (
    "Read-only QQ IMAP probe",
    "Sync inbound and sent mail metadata to CSS staging",
    "Mirror new QQ mail into canonical ledger (append only)",
    "Verify mail ingestion heartbeat in Google Sheets",
)
QQ_SYNC_WARN_HOURS = 1.5
QQ_SYNC_CRITICAL_HOURS = 3
REPO = "insk1285/Feishu"
WRITER_MAX_AGE_HOURS = 6
QQ_MAX_AGE_HOURS = 12
RETRY_COOLDOWN_HOURS = 3
ACTIVE = {"requested", "queued", "pending", "waiting", "in_progress"}
VALID_EVENTS = {"schedule", "workflow_dispatch"}
SCHEDULER_BOT = "github-actions[bot]"
SCHEDULER_TITLE = "scheduled "


def is_scheduled(run):
    """A GitHub cron tick, or a Repository Scheduler dispatch of one.

    The scheduler (automation/ops/scheduler.py) dispatches with the GITHUB_TOKEN
    and a scheduler_tick input that sets run-name "scheduled <tick>". A person
    cannot produce that actor, so manual runs still never count as a tick.
    """
    if run.get("event") == "schedule":
        return True
    actor = (run.get("triggering_actor") or {}).get("login")
    return (run.get("event") == "workflow_dispatch" and actor == SCHEDULER_BOT
            and str(run.get("display_title") or "").startswith(SCHEDULER_TITLE))


def timestamp(value):
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo else None


def inspect(runs, now, max_age_hours, cooldown_hours=RETRY_COOLDOWN_HOURS,
            verified_applied_ids=None):
    """Fail closed on incomplete history and *unverified* manual/dispatch runs.

    A completed workflow_dispatch alone only proves unit tests might have run.
    The recoverer's success counts as fresh materialization only when all
    downstream jobs were separately verified as successful via the Jobs API.
    """
    verified_applied_ids = frozenset(verified_applied_ids or ())
    if now.tzinfo is None:
        raise ValueError("WATCHDOG_NOW_TZ_REQUIRED")
    if not isinstance(runs, list):
        return {"state": "RUN_HISTORY_UNVERIFIED", "last_success_age_hours": None,
                "last_attempt_age_hours": None, "eligible": False}
    selected = []
    for run in runs:
        if not isinstance(run, dict):
            return {"state": "RUN_HISTORY_UNVERIFIED", "last_success_age_hours": None,
                    "last_attempt_age_hours": None, "eligible": False}
        if run.get("event") not in VALID_EVENTS or run.get("head_branch") != "main":
            continue
        at = timestamp(run.get("created_at"))
        if at is None or at > now + dt.timedelta(minutes=5):
            return {"state": "RUN_HISTORY_UNVERIFIED", "last_success_age_hours": None,
                    "last_attempt_age_hours": None, "eligible": False}
        selected.append((at,run))
    if not selected:
        return {"state": "NO_PRODUCTION_HISTORY_HOLD", "last_success_age_hours": None,
                "last_attempt_age_hours": None, "eligible": False}
    selected.sort(key=lambda pair: pair[0], reverse=True)
    newest, latest = selected[0]
    age = (now-newest).total_seconds()/3600
    scheduled_good = [at for at,run in selected
                      if is_scheduled(run)
                      and run.get("status") == "completed" and run.get("conclusion") == "success"]
    applied_good = [at for at,run in selected
                    if run.get("event") == "workflow_dispatch" and not is_scheduled(run)
                    and run.get("status") == "completed" and run.get("conclusion") == "success"
                    and type(run.get("id")) is int and run["id"] in verified_applied_ids]
    # Preserve the independent scheduled-success baseline: never create a
    # new autonomous writer from a standalone unverified manual job success.
    schedule_at = max(scheduled_good) if scheduled_good else None
    recovered_at = max(applied_good) if applied_good else None
    last_good = max([t for t in (schedule_at,recovered_at) if t is not None],
                    default=None)
    success_age = (now-last_good).total_seconds()/3600 if last_good else None
    details = {"last_success_age_hours": round(success_age,2) if success_age is not None else None,
               "last_attempt_age_hours": round(age,2), "eligible": False,
               "verified_recovered_success": bool(recovered_at and (not schedule_at or
                                                                     recovered_at > schedule_at))}
    if latest.get("status") in ACTIVE:
        return dict(details,state="RUNNING" if age <= max_age_hours else "STALLED_RUN_HOLD")
    if latest.get("status") != "completed" or latest.get("conclusion") not in {
            "success", "failure", "cancelled", "timed_out", "action_required", "skipped"}:
        return dict(details,state="RUN_HISTORY_UNVERIFIED")
    # The latest failed writer must not be hidden behind a previous PASS,
    # even while that prior PASS is still within the normal cadence window.
    if latest.get("conclusion") != "success" and age < cooldown_hours:
        return dict(details,state="RECENT_FAILURE_HOLD")
    if success_age is not None and success_age <= max_age_hours:
        if latest.get("conclusion") != "success":
            return dict(details,state="LATEST_FAILURE_HOLD")
        return dict(details,state=("RECENT_VERIFIED_RECOVERY_SUCCESS"
                                   if details["verified_recovered_success"]
                                   else "RECENT_SCHEDULE_SUCCESS"))
    if schedule_at is None:
        return dict(details,state="NO_SUCCESS_BASELINE_HOLD")
    if age < cooldown_hours:
        return dict(details,state="COOLDOWN_WAIT" if latest.get("conclusion") == "success"
                    else "RECENT_FAILURE_HOLD")
    return dict(details,state="STALE_WRITER_ELIGIBLE",eligible=True)


def request_json(repo, workflow, token):
    if repo != REPO:
        raise ValueError("WATCHDOG_REPO_NOT_ALLOWLISTED")
    if workflow not in (FEISHU, QQ, QQ_SYNC, CSS_SOURCE):
        raise ValueError("WATCHDOG_WORKFLOW_NOT_ALLOWLISTED")
    # Separately query each production event: a busy repository with dozens
    # of PR test runs must not evict the older scheduled success baseline from
    # the first API page and thereby permanently disable safe recovery.
    base = ("https://api.github.com/repos/" + repo + "/actions/workflows/" +
            urllib.parse.quote(workflow, safe="") + "/runs")
    merged = {}
    for event in ("schedule", "workflow_dispatch"):
        query = urllib.parse.urlencode({"branch": "main", "event": event, "per_page": 40})
        req = urllib.request.Request(base + "?" + query, headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"})
        with urllib.request.urlopen(req, timeout=20) as response:
            payload = json.load(response)
        if not isinstance(payload, dict) or not isinstance(payload.get("workflow_runs"), list):
            raise RuntimeError("WORKFLOW_RUN_HISTORY_INCOMPLETE")
        # API search parameters must actually be reflected by returned events.
        for item in payload["workflow_runs"]:
            if (not isinstance(item, dict) or item.get("event") != event
                    or item.get("head_branch") != "main"):
                raise RuntimeError("WORKFLOW_RUN_HISTORY_SCOPE_INVALID")
            run_id = item.get("id")
            if type(run_id) is not int or run_id <= 0:
                raise RuntimeError("WORKFLOW_RUN_ID_INVALID")
            if run_id in merged:
                raise RuntimeError("WORKFLOW_RUN_DUPLICATE_ID")
            merged[run_id] = item
    return list(merged.values())


def scheduled_sync_health(runs, now, job_fetch, required_jobs, required_steps=()):
    """Scheduled execution only; no manual/push success substitutes for a tick."""
    result = {"state": "RUN_HISTORY_UNVERIFIED", "schedule_age_hours": None,
              "run_id": None, "auto_dispatch": False}
    if not isinstance(runs, list) or now.tzinfo is None:
        return result
    selected = []
    seen = set()
    for run in runs:
        if not isinstance(run, dict):
            return result
        if not is_scheduled(run) or run.get("head_branch") != "main":
            continue
        stamp = timestamp(run.get("created_at"))
        rid = run.get("id")
        if stamp is None or stamp > now or type(rid) is not int or rid <= 0 or rid in seen:
            return result
        seen.add(rid)
        selected.append((stamp, rid, run))
    if not selected:
        return dict(result, state="NO_SCHEDULE_HISTORY_HOLD")
    stamp, rid, run = max(selected, key=lambda x: (x[0], x[1]))
    age = (now-stamp).total_seconds()/3600
    result.update(schedule_age_hours=round(age, 2), run_id=rid)
    if run.get("status") in ACTIVE:
        return dict(result, state="STALLED_RUN_HOLD" if age >= QQ_SYNC_CRITICAL_HOURS else "RUNNING")
    if run.get("status") != "completed":
        return result
    if run.get("conclusion") != "success":
        return dict(result, state="LATEST_SCHEDULE_FAILURE_HOLD")
    try:
        jobs = job_fetch(rid)
        if not isinstance(jobs, list) or any(not isinstance(j, dict) for j in jobs):
            return dict(result, state="JOB_EVIDENCE_HOLD")
        required = set(required_jobs)
        matches = [j for j in jobs if j.get("name") in required]
        if (len(matches) != len(required) or {j.get("name") for j in matches} != required
                or any(j.get("status") != "completed" or j.get("conclusion") != "success" for j in matches)):
            return dict(result, state="JOB_EVIDENCE_HOLD")
        if required_steps:
            if len(matches) != 1 or not isinstance(matches[0].get("steps"),list):
                return dict(result, state="JOB_EVIDENCE_HOLD")
            steps=matches[0]["steps"]
            if any(not isinstance(step,dict) for step in steps):
                return dict(result, state="JOB_EVIDENCE_HOLD")
            required=set(required_steps)
            matched=[step for step in steps if step.get("name") in required]
            if (len(matched)!=len(required) or {step.get("name") for step in matched}!=required
                    or any(step.get("status")!="completed" or step.get("conclusion")!="success"
                           for step in matched)):
                return dict(result,state="JOB_EVIDENCE_HOLD")
    except Exception:
        return dict(result, state="JOB_EVIDENCE_HOLD")
    state = ("STALE_CRITICAL" if age >= QQ_SYNC_CRITICAL_HOURS else
             "STALE_WARNING" if age >= QQ_SYNC_WARN_HOURS else "RECENT_SCHEDULE_EXECUTION")
    return dict(result, state=state)


def qq_sync_health(runs, now, job_fetch):
    return scheduled_sync_health(runs,now,job_fetch,("feishu","mail_audit"))


def css_source_health(runs, now, job_fetch):
    """Verify CSS's distinct scheduled job plus collection/heartbeat steps.

    A green execution does not establish source timestamp freshness, mailbox
    completeness, or successful downstream financial reconciliation.
    """
    return scheduled_sync_health(runs,now,job_fetch,("css-mail",),CSS_SOURCE_STEPS)


def qq_sync_jobs(repo, token, rid):
    if repo != REPO or type(rid) is not int or rid <= 0:
        raise ValueError("QQ_SYNC_JOB_SCOPE_INVALID")
    url = "https://api.github.com/repos/"+repo+"/actions/runs/"+str(rid)+"/jobs?per_page=40"
    request = urllib.request.Request(url, headers={
        "Authorization":"Bearer "+token, "Accept":"application/vnd.github+json",
        "X-GitHub-Api-Version":"2022-11-28"})
    with urllib.request.urlopen(request, timeout=20) as response:
        payload = json.load(response)
    jobs = payload.get("jobs")
    if not isinstance(jobs,list) or type(payload.get("total_count")) is not int or payload["total_count"] != len(jobs):
        raise RuntimeError("QQ_SYNC_JOB_HISTORY_INCOMPLETE")
    return jobs


def applied_dispatch_job_ids(repo, token, runs, now,
                             window_hours=WRITER_MAX_AGE_HOURS):
    """Confirm that a successful workflow_dispatch actually ran all writers.

    GitHub may mark a manual CI-only run green while ingest/payment/monthly
    were skipped. Never count such a run as successful recovery.
    """
    if repo != REPO or not isinstance(runs, list):
        raise ValueError("RECOVERY_RUN_LIST_UNVERIFIED")
    verified = set()
    for run in runs:
        if (not isinstance(run, dict) or run.get("event") != "workflow_dispatch"
                or run.get("head_branch") != "main"
                or run.get("status") != "completed"
                or run.get("conclusion") != "success"):
            continue
        created = timestamp(run.get("created_at"))
        if created is None:
            raise RuntimeError("RECOVERY_RUN_TIMESTAMP_UNVERIFIED")
        if created > now + dt.timedelta(minutes=5):
            raise RuntimeError("RECOVERY_RUN_TIMESTAMP_FUTURE")
        if now - created > dt.timedelta(hours=window_hours):
            continue
        run_id = run.get("id")
        if type(run_id) is not int or run_id <= 0:
            raise RuntimeError("RECOVERY_RUN_ID_UNVERIFIED")
        url = ("https://api.github.com/repos/" + repo +
               "/actions/runs/" + str(run_id) + "/jobs?per_page=40")
        request = urllib.request.Request(url, headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"})
        with urllib.request.urlopen(request, timeout=20) as response:
            payload = json.load(response)
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise RuntimeError("RECOVERY_JOBS_UNVERIFIED")
        jobs = payload["jobs"]
        if payload.get("total_count", 0) > len(jobs):
            raise RuntimeError("RECOVERY_JOBS_TRUNCATED")
        success = {job.get("name") for job in jobs
                   if isinstance(job, dict) and job.get("status") == "completed"
                   and job.get("conclusion") == "success"}
        if {"ingest", "payment", "lifecycle", "monthly"} <= success:
            verified.add(run_id)
    return verified


def dispatch_existing_writer(repo, token):
    if repo != REPO:
        raise ValueError("WATCHDOG_REPO_NOT_ALLOWLISTED")
    url="https://api.github.com/repos/"+repo+"/actions/workflows/"+FEISHU+"/dispatches"
    body=json.dumps({"ref":"main","inputs":{"apply":"true"}}).encode("utf-8")
    req=urllib.request.Request(url,method="POST",data=body,headers={
        "Authorization":"Bearer "+token,"Accept":"application/vnd.github+json",
        "Content-Type":"application/json","X-GitHub-Api-Version":"2022-11-28"})
    with urllib.request.urlopen(req,timeout=20) as response:
        if response.status != 204:
            raise RuntimeError("WRITER_DISPATCH_NOT_ACCEPTED")


def reconcile(feishu_runs,qq_runs,now,auto_dispatch=False,dispatch=None,
              verified_applied_ids=None):
    """No dispatch if unknown, busy, failed recently, or no verified schedule baseline."""
    feishu=inspect(feishu_runs,now,WRITER_MAX_AGE_HOURS,
                   verified_applied_ids=verified_applied_ids)
    qq=inspect(qq_runs,now,QQ_MAX_AGE_HOURS)
    result={"feishu":feishu,"qq_2026":qq,"dispatch_state":"NOT_REQUESTED",
            "feishu_writer_owned_by_existing_unified_workflow":True,
            "qq_historical_auto_replay":False,"financial_original_writes":False,
            "customer_mail_sends":False}
    if feishu["eligible"] and auto_dispatch:
        if dispatch is None:
            result["dispatch_state"]="DISPATCH_DEPENDENCY_UNAVAILABLE"
        else:
            dispatch()
            result["dispatch_state"]="EXISTING_FEISHU_WRITER_REQUESTED"
    elif feishu["eligible"]:
        result["dispatch_state"]="ELIGIBLE_REPORT_ONLY"
    return result


def main():
    path=Path("audit-results/css-writer-watchdog.json")
    path.parent.mkdir(parents=True,exist_ok=True)
    now=dt.datetime.now(UTC)
    result={"checked_utc":now.isoformat(),"state":"RUN_HISTORY_UNVERIFIED",
            "dispatch_state":"NOT_REQUESTED"}
    try:
        token=os.environ["GITHUB_TOKEN"]
        repo=os.environ.get("GITHUB_REPOSITORY","")
        if repo != REPO or not token or os.environ.get("GITHUB_REF") != "refs/heads/main":
            raise ValueError("WATCHDOG_GITHUB_SCOPE_UNAVAILABLE")
        feishu_runs=request_json(repo,FEISHU,token)
        qq_runs=request_json(repo,QQ,token)
        verified = applied_dispatch_job_ids(repo,token,feishu_runs,now)
        auto=os.environ.get("CSS_WATCHDOG_AUTO_DISPATCH","false").lower()=="true"
        result=reconcile(feishu_runs,qq_runs,now,auto,
                         lambda:dispatch_existing_writer(repo,token),
                         verified_applied_ids=verified)
        # The QQ 2026 mail backfill is retired (off the schedule), so its run age
        # is no longer a health signal. Its last runs stay visible in Actions.
        result["qq_2026"]={"state":"RETIRED","eligible":False,
                           "last_attempt_age_hours":None,"last_success_age_hours":None,
                           "verified_recovered_success":False}
        # Read-only QQ status is isolated from the existing Feishu dispatch decision.
        try:
            result["qq_sync"] = qq_sync_health(request_json(repo, QQ_SYNC, token), now,
                                                lambda rid: qq_sync_jobs(repo, token, rid))
        except Exception:
            result["qq_sync"] = {"state":"RUN_HISTORY_UNVERIFIED", "schedule_age_hours":None,
                                 "run_id":None, "auto_dispatch":False}
        try:
            result["css_source"] = css_source_health(request_json(repo,CSS_SOURCE,token),now,
                                                       lambda rid: qq_sync_jobs(repo,token,rid))
        except Exception:
            result["css_source"] = {"state":"RUN_HISTORY_UNVERIFIED","schedule_age_hours":None,
                                    "run_id":None,"auto_dispatch":False}
        result["checked_utc"]=now.isoformat()
    except Exception as exc:
        result={"checked_utc":now.isoformat(),"state":"RUN_HISTORY_UNVERIFIED",
                "dispatch_state":"NOT_REQUESTED","error_type":type(exc).__name__}
    path.write_text(json.dumps(result,indent=2,sort_keys=True)+"\n",encoding="utf-8")
    print("CSS_RECURRING_WATCHDOG "+json.dumps(result,sort_keys=True))
    summary=os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary,"a",encoding="utf-8") as out:
            out.write("## Recurring ingestion health (schedule vs independent watchdog)\n\n")
            out.write("Existing Feishu unified Writer only; no new writer. QQ 2026 backfill retired.\n\n")
            out.write("| Pipeline | Health state | Last verified writer/schedule success age (h) | Last attempt age (h) |\n")
            out.write("|---|---|---:|---:|\n")
            for name in ("feishu","qq_2026"):
                item=result.get(name) or {}
                out.write("| "+name+" | "+str(item.get("state","RUN_HISTORY_UNVERIFIED"))+
                          " | "+str(item.get("last_success_age_hours"))+
                          " | "+str(item.get("last_attempt_age_hours"))+" |\n")
            sync = result.get("qq_sync") or {}
            out.write("\nQQ general sync (scheduled execution only, no replay): **"+
                      str(sync.get("state","RUN_HISTORY_UNVERIFIED"))+"**, scheduled age (h): "+
                      str(sync.get("schedule_age_hours"))+"\\n")
            css = result.get("css_source") or {}
            out.write("\nCSS QQ source (scheduled collection and heartbeat execution only): **"+
                      str(css.get("state","RUN_HISTORY_UNVERIFIED"))+"**, scheduled age (h): "+
                      str(css.get("schedule_age_hours"))+"\\n")
            out.write("\nRecovery: **"+result.get("dispatch_state","NOT_REQUESTED")+
                      "**. No SFDC, QQ replay, payment or original finance writes.\n")
    if "feishu" not in result or "qq_2026" not in result:
        return 2
    if result["dispatch_state"]=="EXISTING_FEISHU_WRITER_REQUESTED":
        print("::warning title=Missing Feishu schedule recovered::Requested existing guarded writer after cooldown")
    severe={"RUN_HISTORY_UNVERIFIED","NO_PRODUCTION_HISTORY_HOLD",
            "NO_SUCCESS_BASELINE_HOLD","STALLED_RUN_HOLD",
            "RECENT_FAILURE_HOLD","LATEST_FAILURE_HOLD","COOLDOWN_WAIT"}
    if result["feishu"]["state"] in severe or result["qq_2026"]["state"] in severe:
        return 2
    # QQ schedule stale and writer dispatch problems remain actionable P0.
    if (result["qq_2026"]["state"]=="STALE_WRITER_ELIGIBLE"
            or result["dispatch_state"]=="DISPATCH_DEPENDENCY_UNAVAILABLE"
            or (result["feishu"]["state"]=="STALE_WRITER_ELIGIBLE"
                and result["dispatch_state"]!="EXISTING_FEISHU_WRITER_REQUESTED")):
        return 2
    sync_state = (result.get("qq_sync") or {}).get("state")
    if sync_state == "STALE_WARNING":
        print("::warning title=QQ general sync stale::Scheduled run age exceeds 90 minutes; no replay")
    elif sync_state not in {"RECENT_SCHEDULE_EXECUTION", "RUNNING"}:
        print("::error title=QQ general sync HOLD::Scheduled execution or job evidence unavailable or stale; no replay")
        return 2
    css_state=(result.get("css_source") or {}).get("state")
    if css_state=="STALE_WARNING":
        print("::warning title=CSS QQ source stale::Scheduled run age exceeds 90 minutes; report only")
    elif css_state not in {"RECENT_SCHEDULE_EXECUTION","RUNNING"}:
        print("::error title=CSS QQ source HOLD::Scheduled collection or heartbeat evidence unavailable or stale; no replay")
        return 2
    return 0


if __name__=="__main__":
    sys.exit(main())
