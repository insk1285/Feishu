"""Convert stage evidence into a bounded, report-only mail recovery plan.

No subprocess, credentials, dispatch, business data access or writer invocation.
A candidate is not approval: several downstream workflows write review ledgers.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from mail_pipeline_stage_audit import PIPELINES

SOURCE = "css-mail-readonly.yml"
BODY = "css-web-body-sync.yml"
UNANSWERED = "css-unanswered-reply-review.yml"
BI = "bi-mail-review-sync.yml"
FOLLOWUP = "unified-sales-followup.yml"
SOURCE_REQUIRED = ("source_probe", "preflight", "metadata", "thread_headers", "canonical", "heartbeat")
DEPENDENCIES = {BODY: SOURCE, UNANSWERED: SOURCE, BI: BODY, FOLLOWUP: SOURCE}
REVIEW_BOUNDARIES = {
    BODY: "SHARED_INGEST_LOCK_AND_METADATA_REPLAY",
    UNANSWERED: "REVIEW_DECISION_LEDGER_WRITE",
    BI: "REVIEW_EXCLUSION_WRITE_AND_MANUAL_DRY_RUN_MODE",
    FOLLOWUP: "QUOTE_HISTORY_AND_FINANCIAL_DERIVATION",
}
VALID_STATES = {"STEP_SUCCESS", "FAILED", "CANCELLED", "NOT_RUN", "HOLD", "PENDING", "EVIDENCE_MISSING"}
ACTIVE = {"queued", "in_progress", "waiting", "pending", "requested"}
REPORT_MAX_AGE = timedelta(minutes=20)
SOURCE_MAX_AGE = timedelta(minutes=90)
GRACE = timedelta(minutes=15)


def when(value):
    if not isinstance(value, str):
        raise ValueError("TIMESTAMP")
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("TIMEZONE")
    return t.astimezone(timezone.utc)


def result(state, run=None, **fields):
    return {"state": state, "run_id": run["run_id"] if run else None, **fields}


def read_run(pipeline, name, now):
    if not isinstance(pipeline, dict) or pipeline.get("state") != "OBSERVED":
        return None
    r = pipeline.get("latest_run")
    if not isinstance(r, dict) or type(r.get("run_id")) is not int or r["run_id"] <= 0:
        return None
    if not isinstance(r.get("event"), str) or r["event"] not in {"schedule", "workflow_dispatch", "workflow_run", "push"}:
        return None
    if not isinstance(r.get("run_status"), str) or r["run_status"] not in ACTIVE | {"completed"}:
        return None
    if "run_conclusion" not in r or (r["run_status"] == "completed" and
            (not isinstance(r["run_conclusion"], str) or r["run_conclusion"] not in {"success", "failure", "timed_out", "cancelled",
                                        "skipped", "neutral", "action_required", "stale", "startup_failure"})):
        return None
    stages = r.get("stages")
    if not isinstance(stages, dict) or set(stages) != set(PIPELINES[name][1]):
        return None
    if any(not isinstance(v, str) or v not in VALID_STATES for v in stages.values()):
        return None
    try:
        start, end = when(r["created_at"]), when(r["updated_at"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not start <= end <= now + timedelta(minutes=2):
        return None
    return r


def proved(run, required=None):
    return bool(run and run["run_status"] == "completed" and run["run_conclusion"] == "success"
                and all(run["stages"][k] == "STEP_SUCCESS" for k in (required or run["stages"])))


def source_state(run, now):
    if run is None:
        return result("HOLD_SOURCE_EVIDENCE")
    if run.get("run_status") in ACTIVE:
        return result("WAIT_SOURCE_ACTIVE", run)
    if run.get("run_status") != "completed":
        return result("HOLD_SOURCE_STATUS", run)
    s = run["stages"]
    if proved(run) and now - when(run["updated_at"]) <= SOURCE_MAX_AGE:
        return result("SOURCE_PROVEN", run)
    if all(s[k] == "STEP_SUCCESS" for k in SOURCE_REQUIRED) and run.get("run_conclusion") in {"failure", "timed_out"}:
        return result("SOURCE_STEPS_OK_LATER_FAILURE", run,
                      first_failed_stage=next((k for k,v in s.items() if v == "FAILED"), None))
    if proved(run):
        return result("HOLD_SOURCE_STALE", run)
    return result("HOLD_SOURCE_FAILURE_OR_INCOMPLETE", run,
                  first_failed_stage=next((k for k,v in s.items() if v == "FAILED"), None))


def dependent_state(name, run, upstream, source, now):
    boundary = REVIEW_BOUNDARIES[name]
    if run is None:
        return result("HOLD_TARGET_EVIDENCE", boundary=boundary)
    if run.get("run_status") in ACTIVE:
        return result("WAIT_TARGET_ACTIVE", run, boundary=boundary)
    if run.get("run_status") != "completed":
        return result("HOLD_TARGET_STATUS", run, boundary=boundary)
    if source["state"] != "SOURCE_PROVEN":
        return result("HOLD_UPSTREAM_SOURCE", run, boundary=boundary)
    if not proved(upstream) or now - when(upstream["updated_at"]) > SOURCE_MAX_AGE:
        return result("HOLD_UPSTREAM_DEPENDENCY", run, boundary=boundary)
    if name == BI and run["event"] == "workflow_dispatch":
        return result("HOLD_MANUAL_MODE_UNVERIFIED", run, boundary=boundary)
    if any(v in {"EVIDENCE_MISSING", "HOLD", "PENDING"} for v in run["stages"].values()):
        return result("HOLD_TARGET_STEP_EVIDENCE", run, boundary=boundary)
    upstream_end = when(upstream["updated_at"])
    target_start = when(run["created_at"])
    if proved(run):
        if target_start >= upstream_end:
            return result("STEP_SUCCESS_AFTER_UPSTREAM_TIME", run, boundary=boundary)
        if now - upstream_end < GRACE:
            return result("WAIT_TRIGGER_GRACE", run, boundary=boundary)
        return result("REVIEW_POSSIBLE_TRIGGER_GAP", run, boundary=boundary)
    if run.get("run_conclusion") in {"failure", "timed_out"} and any(v == "FAILED" for v in run["stages"].values()):
        if now - upstream_end < GRACE:
            return result("WAIT_TRIGGER_GRACE", run, boundary=boundary)
        return result("REVIEW_INDEPENDENT_WORKFLOW_REPLAY", run, boundary=boundary,
                      first_failed_stage=next(k for k,v in run["stages"].items() if v == "FAILED"))
    return result("HOLD_SKIPPED_CANCELLED_OR_UNLOCALIZED", run, boundary=boundary)


def plan(report, now=None):
    now = now or datetime.now(timezone.utc)
    output = {"schema_version": 1, "checked_utc": now.isoformat(), "mode": "PLAN_ONLY",
              "dispatch_requests": 0, "business_writes": 0, "pipelines": {},
              "time_order_is_not_source_generation_proof": True}
    try:
        checked = when(report["checked_utc"])
        valid = (report["schema_version"] == 1 and report["scope"] == "GITHUB_JOB_STEP_EVIDENCE_ONLY"
                 and report["business_writes"] == 0 and report["dispatch_requests"] == 0
                 and now - REPORT_MAX_AGE <= checked <= now + timedelta(minutes=2)
                 and isinstance(report["pipelines"], dict) and set(report["pipelines"]) == set(PIPELINES))
    except (KeyError, TypeError, ValueError, OverflowError):
        valid = False
    if not valid:
        output["state"] = "HOLD_INVALID_OR_STALE_REPORT"
        output["pipelines"] = {name: result("HOLD_REPORT_EVIDENCE") for name in PIPELINES}
        return output
    runs = {name: read_run(report["pipelines"][name], name, now) for name in PIPELINES}
    source = source_state(runs[SOURCE], now)
    output["pipelines"][SOURCE] = source
    for name, upstream in DEPENDENCIES.items():
        output["pipelines"][name] = dependent_state(name, runs[name], runs[upstream], source, now)
    output["state"] = "PLAN_BUILT"
    output["review_candidates"] = sum(p["state"].startswith("REVIEW_") for p in output["pipelines"].values())
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = json.loads(args.evidence.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        report = {}
    output = plan(report)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.output.with_suffix(args.output.suffix + ".tmp")
    tmp.write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8")
    tmp.replace(args.output)
    print(output["state"], {k: v["state"] for k,v in output["pipelines"].items()})
    return int(output["state"] != "PLAN_BUILT")


if __name__ == "__main__":
    raise SystemExit(main())

