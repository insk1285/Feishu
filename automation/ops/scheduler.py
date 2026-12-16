#!/usr/bin/env python3
"""Single repository scheduler.

GitHub ran only about 1 in 10 of this repository's declared cron starts
(143 of 1,494 in 24h on 2026-12-08), because it holds over 100 schedules.
Workflows listed in SCHEDULE keep their original cron expressions here
instead of in their own ``on.schedule``. This script runs from one cron in
scheduler.yml (or an external workflow_dispatch). For each workflow it finds
the latest tick of its cron at or before now; if no main-branch
schedule/workflow_dispatch run was created since that tick, it dispatches
one. Missed ticks therefore catch up once, never in a burst per tick.

A workflow is listed either because it does not branch on the event name
and takes no inputs, or (DISPATCH) because the given inputs reproduce its
former schedule behavior. test_scheduler.py keeps both rules.
"""
import datetime as dt
import json
import os
import sys
import time

REPO = "insk1285/Feishu"
UTC = dt.timezone.utc
MAX_DISPATCH_PER_RUN = 15  # catch-up after an outage is spread over runs
# Space dispatches so the Sheets/Feishu readers they start do not hit the
# per-minute Google Sheets read quota (HTTP 429) together. 15 x 12s = 3 min.
DISPATCH_SPACING_SECONDS = 12
LOOKBACK_DAYS = 8

# workflow file -> cron expressions (UTC), in priority order:
# mail and SFDC chain first, then sheets/Feishu, then dashboards and audits.
SCHEDULE = {
    "css-mail-readonly.yml": ["7,37 * * * *"],
    "qq-mail-feishu-sync.yml": ["13,43 * * * *"],
    "bi-mail-review-sync.yml": ["17,47 * * * *"],
    "feishu-source-change-watcher.yml": ["6-59/10 * * * *"],
    "feishu-weekly-quote-checkbox.yml": ["4-59/10 * * * *"],
    "feishu-sources-unified.yml": ["25 0,3,6,9,12,15,18,21 * * *"],
    "feishu-sfdc-command-queue.yml": ["*/10 * * * *"],
    "sfdc-three-report-email-digestion.yml": ["50 0,3,8 * * *", "20 1,4,9,10,11 * * *"],
    "feishu-quote-report-email-sync.yml": ["40 * * * *"],
    "feishu-mail-feed-periods.yml": ["17 */2 * * *"],
    "feishu-mail-identity-2026.yml": ["43 0,3,6,9,12,15,18,21 * * *"],
    "feishu-mail-link-review-2026.yml": ["31 1,13 * * *"],
    "jiin-crm-only-feishu-ingest.yml": ["29 1,7,13,19 * * *"],
    "jiin-crm-sif-po-audit.yml": ["50 1 * * *"],
    "feishu-x-project-registry.yml": ["9 2,8,14,20 * * *"],
    "feishu-native-dashboard.yml": ["15 1,7,13,19 * * *"],
    "feishu-native-kpi-dashboard.yml": ["57 0,6,12,18 * * *"],
    "feishu-native-sales-home.yml": ["41 0,6,12,18 * * *"],
    "lead-outreach-chain.yml": ["40 2,9 * * 1-5"],
    "lead-unsent-gap-refresh.yml": ["10 1 * * 1-5"],
    "feishu-lead-manual-checkboxes.yml": ["25 3 * * 1-5"],
    "quote-weekly-source-parity.yml": ["10 3,15 * * *"],
    "sfdc-contact-lookup-readiness.yml": ["15 0,3,8 * * 1-5"],
    "css-central-workflow-health.yml": ["17 0,3,6,9,12,15,18,21 * * *"],
    "css-recurring-sources-watchdog.yml": ["40 2,5,8,11,14,17,20,23 * * *"],
    "lead-sent-audit-validation.yml": ["17,47 * * * *"],
    "feishu-lead-action-delta.yml": ["5,35 0-9 * * 1-5"],
    "sfdc-email-decisions-sync.yml": ["7,37 * * * *"],
    "sfdc_api_free_followup.yml": ["7,37 * * * *"],
    "unified-sales-followup.yml": ["17,47 * * * *"],
    "sfdc-quotation-email-import.yml": ["25 * * * *"],
    "sfdc-quote-status-audit.yml": ["22,52 * * * *"],
    "sfdc-quote-contact-candidate-audit.yml": ["27,57 * * * *"],
    "bi-service-reconcile.yml": ["15,45 * * * *"],
    "mail-pipeline-stage-evidence.yml": ["25,55 * * * *"],
    "css-raw-mail-checkpoint-health.yml": ["12 * * * *"],
    "jiin-crm-checkpoint-health.yml": ["5 * * * *"],
    "css-web-body-sync.yml": ["47 0,6,12,18 * * *"],
    "css-project-web-export-v4.yml": ["25 23,3,8 * * *"],
    "contract-po-tracker.yml": ["15 2,10 * * *"],
    "feishu-latest-four.yml": ["10 2,5,8,11,14,17,20,23 * * *"],
    "feishu-latest-four-schema.yml": ["35 */2 * * *"],
    "feishu-sheets-discovery.yml": ["5 1,4,7,10,13,16,19,22 * * *"],
    "feishu-base-readonly.yml": ["5 */6 * * *"],
    "feishu-base-three-tables.yml": ["35 1,7,13,19 * * *"],
    "feishu-two-sheets-readonly.yml": ["45 2,8,14,20 * * *"],
    "integrity-hold-board.yml": ["20 0,4,9 * * *"],
    "css-live-freshness-evidence.yml": ["12 1,7,13,19 * * *"],
    "css-mail-migration-inventory.yml": ["55 2 * * *"],
    "css-october-revenue-completeness.yml": ["35 0,8 * * *"],
    "css-operational-acceptance.yml": ["10 23,3,8 * * *"],
    "css-p0-parallel-verification.yml": ["20 0,8 * * *"],
    "css-parallel-four-track-audit.yml": ["35 15 * * *"],
    "css-personal-invoice-receipt-audit.yml": ["50 2 * * *"],
    "css-preview-release-readonly.yml": ["30 0 * * *"],
    "css-sfdc-report-sink-parity.yml": ["55 0,4,9 * * *"],
    "css-source-backed-api-contract.yml": ["15 0 * * *"],
    "css-unanswered-reply-review.yml": ["20 0,7 * * 1-5"],
    "css-vercel-build-scope-guard.yml": ["40 1 * * *"],
    "feishu-etax-tracking-original-proof.yml": ["45 0 * * *"],
    "feishu-mail-identity-gap-audit.yml": ["21 1,13 * * *"],
    "lead-sent-dates.yml": ["45 8 * * 1-5"],
    "parallel-sales-verification.yml": ["5 2,5,10 * * *"],
    "payment-receipt-evidence-review.yml": ["50 0 * * *"],
    "po-body-multiplicity-audit.yml": ["50 2,11 * * *"],
    "po-original-mime-review.yml": ["55 1 * * *"],
    "po-project-gap-audit.yml": ["15 2,11 * * *"],
    "qq-2025-invoice-backfill.yml": ["20 3 * * *"],
    "qq-2026-invoice-backfill.yml": ["31 1 * * *"],
    "qq-replay-writer-boundary-audit.yml": ["45 2 * * *"],
    "sfdc-2026-krw-price-candidates.yml": ["25 12 * * *"],
    "sfdc-oppo-quote-popular-patterns.yml": ["15 12 * * *"],
    "sif-evidence-tracker.yml": ["25 1,9 * * *"],
    # Writes Monthly Revenue Cancellation; its workflow_run chain never fires.
    "css-revenue-net-vat.yml": ["40 1,9,17 * * *"],
    "sif-po-issue-diagnosis.yml": ["45 2,11 * * *"],
    "ckd-drive-intake.yml": ["7,37 * * * *"],
    # Notion trackers. Their workflow_run chains never fire after a scheduler-dispatched
    # run (GITHUB_TOKEN events start no new runs), so they are ticked here.
    "notion-target-mail-status.yml": ["20,50 * * * *"],
    "notion-ongoing-projects.yml": ["28,58 * * * *"],
    "notion-daily-digest.yml": ["0 23 * * *"],
    # 20 minutes before feishu-sources-unified (:25), which builds the board from these tabs
    "css-project-dashboard-ledger.yml": ["5 0,3,6,9,12,15,18,21 * * *"],
    # after feishu-sources-unified (:25) refreshed the Prepayments mirror
    "notion-prepayments.yml": ["45 0,3,6,9,12,15,18,21 * * *"],
}

# Workflows that branch on the event or need inputs to act like a cron tick.
# Each declares a ``scheduler_tick`` input and a run-name "scheduled <tick>";
# these inputs reproduce exactly what their former schedule event did.
# Health checks count only such runs started by github-actions[bot] as ticks
# (css_writer_schedule_watchdog.is_scheduled).
DISPATCH = {
    "css-mail-readonly.yml": {},
    "qq-mail-feishu-sync.yml": {"mode": "sync"},
    "bi-mail-review-sync.yml": {"dry_run": "false"},
    "feishu-source-change-watcher.yml": {"dispatch": "true"},
    "feishu-weekly-quote-checkbox.yml": {"apply": "true"},
    "feishu-sources-unified.yml": {"apply": "true"},
    "lead-sent-audit-validation.yml": {"apply_audit": "true"},
    "feishu-lead-action-delta.yml": {"apply": "true"},
    "ckd-drive-intake.yml": {},
    "feishu-sfdc-command-queue.yml": {"mode": "pull"},
    "sfdc-three-report-email-digestion.yml": {"apply_staging": "true"},
    "feishu-quote-report-email-sync.yml": {"mode": "sync"},
    "feishu-mail-feed-periods.yml": {"mode": "apply"},
    "feishu-mail-identity-2026.yml": {"mode": "apply"},
    "feishu-mail-link-review-2026.yml": {"mode": "apply"},
    "jiin-crm-only-feishu-ingest.yml": {"mode": "apply"},
    "jiin-crm-sif-po-audit.yml": {},
    "feishu-x-project-registry.yml": {"mode": "apply"},
    "feishu-native-dashboard.yml": {"mode": "apply"},
    "feishu-native-kpi-dashboard.yml": {"mode": "apply"},
    "feishu-native-sales-home.yml": {"mode": "apply"},
    "lead-outreach-chain.yml": {"apply": "true"},
    "lead-unsent-gap-refresh.yml": {"apply_snapshot": "true"},
    "feishu-lead-manual-checkboxes.yml": {},
    "quote-weekly-source-parity.yml": {},
    "sfdc-contact-lookup-readiness.yml": {},
    "css-central-workflow-health.yml": {},
    "css-recurring-sources-watchdog.yml": {"apply_stale_writer": "true"},
    "notion-ongoing-projects.yml": {"mode": "apply"},
    "notion-daily-digest.yml": {"dry_run": "false"},
    "css-project-dashboard-ledger.yml": {"mode": "apply"},
    "notion-prepayments.yml": {"mode": "apply"},
    "css-revenue-net-vat.yml": {"publish_feishu": "true"},
}
BOT = "github-actions[bot]"

# Verified workflow-level production concurrency groups. GitHub allows only
# one pending run per group; submitting all members together cancels work.
SHARED_GROUPS = (
    ("css-mail-readonly.yml", "css-web-body-sync.yml"),
    ("feishu-weekly-quote-checkbox.yml", "sfdc_api_free_followup.yml",
     "unified-sales-followup.yml", "sfdc-quotation-email-import.yml",
     "feishu-sources-unified.yml"),
)
# Independent QQ report subscription is not rescheduled here, but shares the writer lock.
SHARED_EXTERNAL_GUARDS = {"feishu-weekly-quote-checkbox.yml": ("sfdc-three-report-email-digestion.yml",)}
GROUP_FOR = {w: g for g in SHARED_GROUPS for w in g}
STALE_QUEUE_AGE = dt.timedelta(hours=12)


def expand(field, lo, hi):
    out = set()
    for part in field.split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/")
            step = int(s)
        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            a, b = map(int, part.split("-"))
        else:
            a = int(part)
            b = hi if step != 1 else a
        if not (lo <= a <= b <= hi) or step < 1:
            raise ValueError("CRON_FIELD_INVALID")
        out.update(range(a, b + 1, step))
    return out


def parse(cron):
    f = cron.split()
    if len(f) != 5:
        raise ValueError("CRON_INVALID")
    dow = {d % 7 for d in expand(f[4], 0, 7)}
    return (expand(f[0], 0, 59), expand(f[1], 0, 23), expand(f[2], 1, 31),
            expand(f[3], 1, 12), dow, f[2] == "*", f[4] == "*")


def matches(spec, t):
    mi, hr, dom, mon, dow, dom_any, dow_any = spec
    if t.minute not in mi or t.hour not in hr or t.month not in mon:
        return False
    d_ok, w_ok = t.day in dom, (t.isoweekday() % 7) in dow
    if dom_any or dow_any:
        return d_ok and w_ok
    return d_ok or w_ok  # cron OR rule when both day fields are restricted


def last_tick(crons, now):
    """Latest minute <= now matching any of the crons, or None."""
    specs = [parse(c) for c in crons]
    t = now.replace(second=0, microsecond=0)
    for _ in range(LOOKBACK_DAYS * 24 * 60):
        if any(matches(s, t) for s in specs):
            return t
        t -= dt.timedelta(minutes=1)
    return None


def due(workflow, crons, now, runs):
    """runs: recent runs of this workflow (GitHub API dicts)."""
    tick = last_tick(crons, now)
    if tick is None:
        return False, None
    for r in runs:
        if r.get("head_branch") != "main" or r.get("event") not in ("schedule", "workflow_dispatch"):
            continue
        # Any active main-branch dispatch blocks another writer, including
        # the TH recovery task and a manually triggered sync. A completed
        # manual smoke/probe still does not certify the scheduled tick.
        if r.get("status") != "completed":
            return False, tick
        # For input-driven workflows a manual run (e.g. a smoke test) is not a tick.
        if (workflow in DISPATCH and r.get("event") == "workflow_dispatch"
                and (r.get("triggering_actor") or {}).get("login") != BOT):
            continue
        created = dt.datetime.strptime(r["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        if created >= tick:
            return False, tick
    return True, tick


def api(method, path, **kw):
    import requests  # imported here so the table can be read without it
    r = requests.request(method, "https://api.github.com/repos/" + REPO + path, timeout=30,
                         headers={"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"],
                                  "Accept": "application/vnd.github+json"}, **kw)
    r.raise_for_status()
    return r


def utc_time(value):
    return dt.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def production_run(r):
    return r.get("head_branch") == "main" and r.get("event") != "pull_request"


def superseded_empty_queue(run, history, now, job_count):
    """Ignore only a demonstrably superseded, jobless old queued entry.

    A real job, an unknown state, recent update, or any unavailable evidence
    retains the original hold. Never cancel or mutate a workflow run here.
    """
    if (not production_run(run) or run.get("status") != "queued"
            or type(run.get("id")) is not int or not run.get("updated_at")):
        return False
    updated = utc_time(run["updated_at"])
    if now - updated < STALE_QUEUE_AGE:
        return False
    if not any(production_run(x) and x.get("event") in ("schedule", "workflow_dispatch")
               and x.get("status") == "completed" and x.get("conclusion") == "success"
               and utc_time(x["created_at"]) > updated for x in history):
        return False
    count = job_count(run["id"])
    return type(count) is int and count == 0


def clean_history(history, now, job_count):
    result = []
    for r in history:
        if superseded_empty_queue(r, history, now, job_count):
            print("SCHEDULER_SUPERSEDED_EMPTY_QUEUE run_id=" + str(r["id"]))
        else:
            result.append(r)
    return result


def shared_group_pick(group, histories, now):
    # Include workflow_run and push runs that may use the same production lock.
    # A queued/running member means no new member of this group is dispatched.
    if any(production_run(r) and r.get("status") != "completed"
           for w in group for r in histories[w]):
        return None
    candidates = []
    for order, w in enumerate(group):
        go, tick = due(w, SCHEDULE[w], now, histories[w])
        if not go:
            continue
        # Prefer least recently completed non-cancelled production attempt.
        # This avoids a frequently due checkbox starving the other writers.
        starts = [utc_time(r["created_at"]) for r in histories[w]
                  if production_run(r) and r.get("status") == "completed"
                  and r.get("event") in ("schedule", "workflow_dispatch", "workflow_run")
                  and r.get("conclusion") not in ("cancelled", "skipped", None)]
        last = max(starts, default=dt.datetime.min.replace(tzinfo=UTC))
        candidates.append((last, tick, order, w))
    return min(candidates)[-1] if candidates else None


def main():
    now = dt.datetime.now(UTC)
    dispatched, skipped, errors = [], 0, []
    histories, processed_groups = {}, set()

    def count_jobs(run_id):
        return api("GET", f"/actions/runs/{run_id}/jobs",
                   params={"per_page": 1}).json()["total_count"]

    def history(workflow):
        if workflow not in histories:
            rows = api("GET", f"/actions/workflows/{workflow}/runs",
                       params={"branch": "main", "per_page": 20}).json()["workflow_runs"]
            # Restrict stale-queue recovery to verified shared production locks.
            # All other workflows keep the original conservative active-run gate.
            histories[workflow] = (clean_history(rows, now, count_jobs)
                                   if workflow in GROUP_FOR else rows)
        return histories[workflow]

    def dispatch(workflow):
        go, tick = due(workflow, SCHEDULE[workflow], now, history(workflow))
        if not go:
            return False
        if dispatched:
            time.sleep(DISPATCH_SPACING_SECONDS)
        body = {"ref": "main"}
        if workflow in DISPATCH:
            body["inputs"] = dict(DISPATCH[workflow], scheduler_tick=f"{tick:%Y-%m-%dT%H:%MZ}")
        api("POST", f"/actions/workflows/{workflow}/dispatches", json=body)
        dispatched.append(workflow)
        print(f"SCHEDULER_DISPATCH {workflow} tick={tick:%Y-%m-%dT%H:%MZ}")
        return True

    for workflow in SCHEDULE:
        if len(dispatched) >= MAX_DISPATCH_PER_RUN:
            break
        group = GROUP_FOR.get(workflow)
        if group is not None and group in processed_groups:
            continue
        try:
            if group is not None:
                processed_groups.add(group)
                external_busy = any(production_run(r) and r.get("status") != "completed"
                                    for name in SHARED_EXTERNAL_GUARDS.get(group[0], ())
                                    for r in history(name))
                pick = None if external_busy else shared_group_pick(
                    group, {w: history(w) for w in group}, now)
                if pick is None:
                    skipped += len(group)
                    print("SCHEDULER_SHARED_GROUP_HOLD " + group[0])
                    continue
                skipped += len(group) - 1
                dispatch(pick)
            elif not dispatch(workflow):
                skipped += 1
        except Exception as exc:  # incomplete group evidence must fail closed
            errors.append(workflow)
            print(f"SCHEDULER_ERROR {workflow} {type(exc).__name__}")
    print("SCHEDULER_SUMMARY " + json.dumps({"dispatched": len(dispatched), "not_due": skipped,
                                            "errors": len(errors)}, sort_keys=True).replace("{", "(").replace("}", ")"))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
