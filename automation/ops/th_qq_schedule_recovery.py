"""TH fallback for missed CSS and General QQ schedules. Uses the signed-in gh CLI."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile

from css_writer_schedule_watchdog import ACTIVE, CSS_SOURCE, CSS_SOURCE_STEPS, FEISHU, QQ, QQ_SYNC, REPO, timestamp

GAP = timedelta(minutes=90)
CSS_GAP_CHOICES = (45, 60, 90)
COMPANIONS = {CSS_SOURCE: FEISHU, QQ_SYNC: QQ}
# Body sync shares the CSS ingestion lock and staging writer.
ACTIVITY_GUARDS = {CSS_SOURCE: (FEISHU, "css-web-body-sync.yml"), QQ_SYNC: (QQ,)}


def gh(*args):
    result = subprocess.run(["gh", *args], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=60)
    if result.returncode:
        raise RuntimeError("GH_REQUEST_FAILED")
    return result.stdout


def api(path):
    return json.loads(gh("api", f"repos/{REPO}/{path}"))


def recent_runs(workflow):
    # GitHub's search-backed event/status filters can lag the unfiltered feed.
    # The live workflow feed returned an in-progress job absent in both filters.
    payload = api(f"actions/workflows/{workflow}/runs?per_page=100")
    rows = payload["workflow_runs"]
    if not isinstance(rows, list) or len(rows) != min(100, payload["total_count"]):
        raise ValueError("INCOMPLETE_RECENT_RUNS")
    for row in rows:
        if type(row["id"]) != int or not row["status"] or not row["event"] or not row["head_branch"]:
            raise ValueError("UNEXPECTED_RECENT_RUN")
    return rows


def history(workflow):
    prefix = f"actions/workflows/{workflow}"
    info = api(prefix)
    if info.get("state") != "active" or info.get("path") != ".github/workflows/" + workflow:
        raise ValueError("WORKFLOW_DISABLED_OR_CHANGED")
    runs = []
    events = ["schedule", "workflow_dispatch"]
    if workflow == CSS_SOURCE:
        events.append("push")
    for event in events:
        payload = api(f"{prefix}/runs?branch=main&event={event}&per_page=10")
        batch = payload["workflow_runs"]
        if len(batch) != min(10, payload["total_count"]):
            raise ValueError("INCOMPLETE_HISTORY")
        for r in batch:
            if r["head_branch"] != "main" or r["event"] != event or type(r["id"]) != int:
                raise ValueError("UNEXPECTED_RUN")
        runs.extend(batch)
    by_id = {r["id"]: r for r in runs}
    for r in recent_runs(workflow):
        if r["head_branch"] == "main" and r["event"] in events:
            by_id[r["id"]] = r
    return list(by_id.values())


def finished(job):
    return job.get("status") == "completed" and job.get("conclusion") == "success"


def proof(workflow, run):
    payload = api(f"actions/runs/{run['id']}/jobs?filter=latest&per_page=100")
    jobs = payload["jobs"]
    if payload["total_count"] != len(jobs):
        return "UNVERIFIED"
    required = ["css-mail"] if workflow == CSS_SOURCE else ["feishu", "mail_audit"]
    by_name = {name: [j for j in jobs if j["name"] == name] for name in required}
    if any(len(matches) != 1 or not finished(matches[0]) for matches in by_name.values()):
        return "UNVERIFIED"
    if workflow == CSS_SOURCE:
        steps = by_name["css-mail"][0]["steps"]
        for step in CSS_SOURCE_STEPS:
            matches = [s for s in steps if s["name"] == step]
            if len(matches) != 1 or not finished(matches[0]):
                return "UNVERIFIED"
    elif run["event"] == "workflow_dispatch":
        # All three manual modes can have green jobs. Inspect the emitted result
        # privately. A manual probe/smoke cannot reset the collection clock.
        job_id = str(by_name["feishu"][0]["id"])
        log = gh("run", "view", "--repo", REPO, "--job", job_id, "--log")
        if "FEISHU_MAIL_SYNC_PASS added=" not in log:
            if "PROBE_PASS_WRITES_0" in log or "SMOKE_ONLY_CUSTOMER_RECORD_WRITES_0" in log:
                return "NO_SYNC"
            return "UNVERIFIED"
    return "SYNC"


def assess(workflow, runs, now, verify=proof, gap=GAP):
    if not any(r["event"] == "schedule" for r in runs):
        return "NO_SCHEDULE_HISTORY", None
    if any(r["status"] != "completed" for r in runs):
        return "ACTIVE_OR_UNKNOWN_RUN", None
    for r in sorted(runs, key=lambda item: item["created_at"], reverse=True):
        start, end = timestamp(r["created_at"]), timestamp(r["updated_at"])
        if not start or not end or end < start or end > now + timedelta(minutes=2):
            return "INVALID_RUN_TIME", None
        if r["conclusion"] != "success":
            return "PREVIOUS_RUN_NEEDS_REVIEW", r["id"]
        status = verify(workflow, r)
        if status == "NO_SYNC":
            continue
        if status != "SYNC":
            return "EVIDENCE_MISSING", r["id"]
        return ("MISSED_TICKS" if now - end >= gap else "RECENT_RUN"), r["id"]
    return "NO_VERIFIED_BASELINE", None


def busy(workflow):
    for name in (workflow, *ACTIVITY_GUARDS[workflow]):
        if any(r["status"] != "completed" and r["event"] != "pull_request" for r in recent_runs(name)):
            return True
        for state in sorted(ACTIVE):
            page = api(f"actions/workflows/{name}/runs?branch=main&status={state}&per_page=1")
            total = page["total_count"]
            if type(total) != int or total < 0 or len(page["workflow_runs"]) != min(total, 1):
                raise ValueError("INCOMPLETE_ACTIVITY")
            if total:
                return True
    return False


def reserve(db, workflow, anchor, now, gap=GAP):
    # Commit before dispatch. A timeout, process death or a second invocation
    # cannot resend the same generation. Only a new successful sync re-arms it.
    with db:
        db.execute("BEGIN IMMEDIATE")
        last = db.execute("SELECT max(at) FROM attempts WHERE workflow=?", (workflow,)).fetchone()[0]
        if last is not None and now.timestamp() - last < gap.total_seconds():
            return False
        result = db.execute("INSERT OR IGNORE INTO attempts VALUES (?,?,?)",
                            (workflow, anchor, now.timestamp()))
        return result.rowcount == 1


def check(workflow, db, apply, gap=GAP):
    now = datetime.now(timezone.utc)
    runs = history(workflow)
    state, anchor = assess(workflow, runs, now, gap=gap)
    end = next((timestamp(r["updated_at"]) for r in runs if r["id"] == anchor), None)
    result = {"state": state, "anchor": anchor,
              "gap_minutes": int(gap.total_seconds() / 60),
              "anchor_age_minutes": round((now - end).total_seconds() / 60, 1) if end else None}
    if state != "MISSED_TICKS" or not apply:
        return result
    if busy(workflow) or assess(workflow, history(workflow), datetime.now(timezone.utc), gap=gap) != (state, anchor):
        return dict(result, state="RUN_ACTIVITY_CHANGED")
    if not reserve(db, workflow, anchor, datetime.now(timezone.utc), gap=gap):
        return dict(result, state="ALREADY_REQUESTED_OR_COOLDOWN")
    args = ["workflow", "run", workflow, "--repo", REPO, "--ref", "main"]
    if workflow == QQ_SYNC:
        args.extend(["-f", "mode=sync"])
    try:
        output = gh(*args).strip()
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        return dict(result, state="DISPATCH_OUTCOME_UNKNOWN")
    prefix = "https://github.com/" + REPO + "/actions/runs/"
    rid = output[len(prefix):] if output.startswith(prefix) else ""
    return dict(result, state="REQUESTED", run_id=int(rid) if rid.isdecimal() else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--css-gap-minutes", type=int, choices=CSS_GAP_CHOICES, default=90,
                        help="Opt-in CSS recovery threshold/cooldown; general QQ stays at 90 minutes")
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--gh-directory", type=Path, help="Installed gh directory for the Windows task")
    args = parser.parse_args()
    if args.gh_directory:
        os.environ["PATH"] = str(args.gh_directory) + os.pathsep + os.environ.get("PATH", "")
    args.state_dir.mkdir(parents=True, exist_ok=True)
    report = {"checked_utc": datetime.now(timezone.utc).isoformat(), "apply": args.apply, "workflows": {}}
    with sqlite3.connect(args.state_dir / "requests.sqlite3") as db:
        db.execute("CREATE TABLE IF NOT EXISTS attempts (workflow TEXT, anchor INTEGER, at REAL, PRIMARY KEY(workflow,anchor))")
        for workflow in COMPANIONS:
            try:
                gap = timedelta(minutes=args.css_gap_minutes) if workflow == CSS_SOURCE else GAP
                result = check(workflow, db, args.apply, gap=gap)
            except (KeyError, TypeError, ValueError, OSError, RuntimeError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
                result = {"state": "CHECK_FAILED", "error_class": type(exc).__name__}
            report["workflows"][workflow] = result
    content = json.dumps(report, sort_keys=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=args.state_dir, encoding="utf-8", delete=False) as f:
        f.write(content)
    os.replace(f.name, args.state_dir / ("latest.json" if args.apply else "preview.json"))
    print(content)
    return int(any(r["state"] in {"CHECK_FAILED", "DISPATCH_OUTCOME_UNKNOWN"}
                   for r in report["workflows"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
