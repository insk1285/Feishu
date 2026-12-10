"""Read-only stage evidence for the mail pipeline. Never dispatch or write business data."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess

REPO = "insk1285/Feishu"
EVENTS = {"schedule", "workflow_dispatch", "workflow_run", "push"}
# Stable allowlisted stage IDs; values are exact production job/step names.
PIPELINES = {
    "css-mail-readonly.yml": ("css-mail", {
        "source_probe": ("Validate QQ Mail configuration", "Read-only QQ IMAP probe"),
        "preflight": ("Install Google Sheets client", "Compile CSS mail Python scripts", "Verify QQ source, timezone and VAT guard regressions"),
        "metadata": ("Sync inbound and sent mail metadata to CSS staging",),
        "thread_headers": ("Backfill verified mail thread headers (Q:R only)",),
        "canonical": ("Mirror new QQ mail into canonical ledger (append only)",),
        "heartbeat": ("Verify mail ingestion heartbeat in Google Sheets",),
        "operations": ("Build mail-only operations review (no SFDC updates)",),
        "legacy_unanswered": ("Build unanswered email review using existing exclusions",),
        "quote_evidence": ("Collect quotation approval evidence without amounts",),
        "invoice": ("Extract TAX INVOICE amounts from attachment filenames",),
        "statement": ("Verify pending Statement totals from original QQ emails",),
        "project_lifecycle": ("Verify project and billing lifecycle invariants (offline)", "Refresh linked project progress and billing overview"),
        "revenue": ("Validate revenue stage transitions and deduplication (offline)", "Publish Actual Pending Forecast revenue by month"),
    }),
    "css-web-body-sync.yml": ("sync", {
        "body_metadata": ("Sync latest QQ Inbox and Sent metadata first",),
        "body_cache": ("Fetch verified owner Inbox and Sent bodies into web cache",),
        "body_health": ("Publish distinct web body backfill health to central sheet",),
    }),
    "css-unanswered-reply-review.yml": ("update-review", {
        "unanswered_60d": ("Publish separate 60-day review and source evidence counts",),
    }),
    "bi-mail-review-sync.yml": ("sync", {
        "bi_review": ("Sync reviewer exclusions and new mail",),
    }),
    "unified-sales-followup.yml": ("sync", {
        "quote_history": ("Backfill quote approvals and preserve weekly history",),
        "quote_validation": ("Verify Salesforce Quote Active and native-currency amounts",),
        "followup_priority": ("Rebuild follow-up priority from CSS Action Center",),
    }),
}
STATES = {"success": "STEP_SUCCESS", "failure": "FAILED", "cancelled": "CANCELLED", "skipped": "NOT_RUN", "timed_out": "FAILED", "action_required": "HOLD"}


def api(path):
    p = subprocess.run(["gh", "api", "repos/" + REPO + "/" + path], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=45)
    if p.returncode:
        raise RuntimeError("GH_READ_FAILED")
    return json.loads(p.stdout)


def exact_page(payload, key, limit):
    rows, count = payload[key], payload["total_count"]
    if type(count) is not int or count < 0 or not isinstance(rows, list) or len(rows) != min(count, limit):
        raise ValueError("INCOMPLETE_PAGE")
    return rows


def recent_runs(workflow, fetch=api, depth=3):
    if workflow not in PIPELINES or not 1 <= depth <= 5:
        raise ValueError("SCOPE")
    rows = exact_page(fetch("actions/workflows/" + workflow + "/runs?per_page=30"), "workflow_runs", 30)
    good = []
    seen = set()
    for r in rows:
        rid = r["id"]
        if type(rid) is not int or rid <= 0 or rid in seen:
            raise ValueError("BAD_RUN_ID")
        seen.add(rid)
        if r["head_branch"] == "main" and r["event"] in EVENTS and (r.get("head_repository") or {}).get("full_name") == REPO:
            stamp = datetime.fromisoformat(r["created_at"].replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                raise ValueError("BAD_TIMESTAMP")
            good.append((stamp, r))
    return [r for _, r in sorted(good, key=lambda x: (x[0], x[1]["id"]), reverse=True)[:depth]]


def stage_status(job, required):
    if job is None:
        return "EVIDENCE_MISSING"
    if job.get("status") == "completed" and job.get("conclusion") == "skipped":
        return "NOT_RUN"
    steps = job.get("steps")
    if not isinstance(steps, list):
        return "EVIDENCE_MISSING"
    states = []
    for name in required:
        matches = [s for s in steps if s.get("name") == name]
        if len(matches) > 1:
            return "EVIDENCE_MISSING"
        if not matches:
            states.append("PENDING" if job.get("status") in {"queued", "in_progress", "waiting", "pending", "requested"} else "EVIDENCE_MISSING")
            continue
        s = matches[0]
        states.append(STATES.get(s.get("conclusion"), "EVIDENCE_MISSING") if s.get("status") == "completed" else
                      "PENDING" if s.get("status") in {"queued", "in_progress", "waiting", "pending", "requested"} else "EVIDENCE_MISSING")
    for priority in ("EVIDENCE_MISSING", "FAILED", "CANCELLED", "HOLD", "NOT_RUN", "PENDING"):
        if priority in states:
            return priority
    return "STEP_SUCCESS" if states and all(s == "STEP_SUCCESS" for s in states) else "EVIDENCE_MISSING"


def run_evidence(workflow, run, fetch=api):
    name, spec = PIPELINES[workflow]
    rid = run["id"]
    jobs = exact_page(fetch(f"actions/runs/{rid}/jobs?filter=latest&per_page=100"), "jobs", 100)
    matches = [j for j in jobs if j.get("name") == name]
    job = matches[0] if len(matches) == 1 else None
    if job is not None and job.get("run_id") != rid:
        job = None
    stages = {k: stage_status(job, steps) for k, steps in spec.items()}
    if not matches and run.get("status") in {"queued", "in_progress", "waiting", "pending", "requested"}:
        stages = dict.fromkeys(spec, "PENDING")
    return {"run_id": rid, "event": run["event"], "created_at": run["created_at"],
            "updated_at": run.get("updated_at"),
            "run_status": run.get("status"), "run_conclusion": run.get("conclusion"),
            "stages": stages,
            "first_failed_stage": next((k for k, v in stages.items() if v == "FAILED"), None),
            "unlocalized_failure": run.get("conclusion") in {"failure", "timed_out"} and not any(v == "FAILED" for v in stages.values())}


def audit_pipeline(workflow, fetch=api, depth=3):
    runs = recent_runs(workflow, fetch, depth)
    evidence = [run_evidence(workflow, r, fetch) for r in runs]
    latest = evidence[0] if evidence else None
    stages = {}
    for key in PIPELINES[workflow][1]:
        prior = next((r for r in evidence if r["stages"][key] == "STEP_SUCCESS"), None)
        stages[key] = {"latest_state": latest["stages"][key] if latest else "EVIDENCE_MISSING",
                       "last_step_success_run_id": prior["run_id"] if prior else None,
                       "last_step_success_run_created_at": prior["created_at"] if prior else None}
    return {"state": "OBSERVED" if latest else "NO_PRODUCTION_RUN_IN_WINDOW",
            "latest_run": latest, "runs_checked": len(evidence), "stages": stages}


def audit(fetch=api, depth=3):
    result = {"schema_version": 1, "checked_utc": datetime.now(timezone.utc).isoformat(),
              "scope": "GITHUB_JOB_STEP_EVIDENCE_ONLY", "business_writes": 0,
              "dispatch_requests": 0, "pipelines": {}}
    for workflow in PIPELINES:
        try:
            result["pipelines"][workflow] = audit_pipeline(workflow, fetch, depth)
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, subprocess.TimeoutExpired):
            result["pipelines"][workflow] = {"state": "EVIDENCE_UNAVAILABLE"}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--depth", type=int, choices=range(1, 6), default=3)
    args = parser.parse_args()
    report = audit(depth=args.depth)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.output.with_suffix(args.output.suffix + ".tmp")
    tmp.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    tmp.replace(args.output)
    for workflow, p in report["pipelines"].items():
        print(workflow, p["state"], (p.get("latest_run") or {}).get("run_id"),
              {k: v["latest_state"] for k, v in p.get("stages", {}).items()})
    return int(any(p["state"] != "OBSERVED" for p in report["pipelines"].values()))


if __name__ == "__main__":
    raise SystemExit(main())

