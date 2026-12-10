#!/usr/bin/env python3
"""Read-only verification of Vercel Hobby team's automatic Preview settings and rolling load.

Never creates deployments, modifies projects, authenticates as a web user, or emits tokens.
"""
import json
import os
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

TEAM = "team_eklxTMfdySLBHexmheTiWGCE"
PROJECTS = {
    "CSS": "prj_OmMNFDQA3dfpAAbCdKvfFtwD9IBO",
    "Kalman Lab": "prj_l66LJnDZKiHtCAIf8fpJpTFCALji",
    "Kalman Hub": "prj_KCDIl7qLqtBloI7pjRFQk2Itq7V1",
}
KNOWN_LIMIT = 100
SFDC_PREVIEW = "prj_u1yhivUF1yQAodkOhEUSsAArmsTr"
SFDC_ROOT = "masteros/web"
SFDC_REPOSITORY = "kimtk94/Codex"  # the Vercel project is still linked there


def validate_projects(projects):
    """True only if all intended Vercel resources report Preview disabled."""
    states = {}
    for label, pid in PROJECTS.items():
        project = projects.get(label) or {}
        correct = project.get("id") == pid and project.get("accountId") == TEAM
        state = project.get("previewDeploymentsDisabled")
        sso = project.get("ssoProtection") or {}
        protected = sso.get("deploymentType") == "all_except_custom_domains"
        states[label] = {
            "project_identity_matches": bool(correct),
            "preview_deployments_disabled": state if isinstance(state, bool) else "UNKNOWN",
            "sso_protection_unchanged": protected,
        }
    return states, all(
        x["project_identity_matches"]
        and x["preview_deployments_disabled"] is True
        and x["sso_protection_unchanged"]
        for x in states.values()
    )


def assess_sfdc_preview(project):
    """Separate evidence from the existing three-project disabled-preview policy."""
    correct = (isinstance(project, dict) and project.get("id") == SFDC_PREVIEW
               and project.get("accountId") == TEAM
               and project.get("name") == "sfdc-oppo-quote-preview")
    if not correct:
        return {"status": "PROJECT_IDENTITY_HOLD", "project_identity_matches": False,
                "configuration_verified": False, "deployment_authorized": False}
    def flag(name):
        v = project.get(name)
        return v if isinstance(v, bool) else "UNKNOWN"
    link = project.get("link")
    link = link if isinstance(link, dict) else {}
    repository = (str(link.get("org", "")) + "/" + str(link.get("repo", "")))
    git_status = ("MATCH" if link.get("type") == "github"
                  and repository.casefold() == SFDC_REPOSITORY.casefold()
                  else "UNKNOWN" if not link else "MISMATCH")
    root = project.get("rootDirectory")
    root_status = "MATCH" if root == SFDC_ROOT else "UNKNOWN" if not root else "MISMATCH"
    disabled = flag("previewDeploymentsDisabled")
    affected = flag("enableAffectedProjectsDeployments")
    # An ignored-build cancellation still consumes deployment quota. A true
    # affected-project flag alone cannot prove nested workspace/branch exclusion.
    status = ("IDENTITY_OR_SCOPE_HOLD" if git_status != "MATCH" or root_status != "MATCH"
              else "PREVIEW_DISABLED_REPORTED" if disabled is True
              else "AFFECTED_SKIP_REPORTED_NOT_PROVEN" if affected is True
              else "PREVIEW_SCOPE_UNVERIFIED")
    protection = project.get("ssoProtection")
    protection = protection if isinstance(protection, dict) else {}
    mode = protection.get("deploymentType")
    known_modes = {"all", "preview", "prod_deployment_urls_and_all_previews",
                   "all_except_custom_domains"}
    return {"status": status, "project_identity_matches": True,
            "root_directory": root_status, "git_repository": git_status,
            "production_branch_is_main": (link.get("productionBranch") == "main"
                                          if link.get("productionBranch") else "UNKNOWN"),
            "preview_deployments_disabled": disabled,
            "affected_project_skip": affected,
            "ignored_build_command_present": bool(project.get("commandForIgnoringBuildStep")),
            "sso_protection_mode": mode if mode in known_modes else "UNKNOWN",
            "configuration_verified": False, "deployment_authorized": False}


def classify_usage(deployments, start_ms, now_ms):
    """Count recorded attempts only, not internal quota chargeable events."""
    records = [x for x in deployments if start_ms <= int(x.get("created") or 0) <= now_ms]
    states = Counter(str(x.get("state") or x.get("readyState") or "UNKNOWN") for x in records)
    counts = Counter(str(x.get("name") or "OTHER") for x in records)
    return {"total_attempt_records": len(records),
            "state_counts": dict(sorted(states.items())),
            "project_counts": dict(sorted(counts.items())),
            "exceeds_100_record_reference": len(records) >= KNOWN_LIMIT,
            "count_is_not_authoritative_quota_charge": True}


def fetch(url, token):
    req = urllib.request.Request(url, headers={
        "Authorization": "Bearer " + token,
        "Accept": "application/json",
        "User-Agent": "css-team-deployment-readonly-audit"})
    with urllib.request.urlopen(req, timeout=25) as rep:
        return json.load(rep)


def read_deployments(token, now):
    end_ms = int(now.timestamp() * 1000)
    start_ms = int((now - timedelta(hours=24)).timestamp() * 1000)
    collected = []
    seen = set()
    # Four six-hour UTC ranges so the first page is not silently truncated.
    for i in range(4):
        lower = start_ms + i * 6 * 3600000
        upper = start_ms + (i + 1) * 6 * 3600000
        cursor = upper
        for _ in range(8):
            qs = urllib.parse.urlencode({
                "teamId": TEAM, "limit": 100, "since": lower, "until": cursor})
            result = fetch("https://api.vercel.com/v6/deployments?" + qs, token)
            page = result.get("deployments") or []
            if not page:
                break
            for item in page:
                uid = item.get("uid") or item.get("id")
                if uid and uid not in seen:
                    seen.add(uid)
                    collected.append(item)
            if len(page) < 100:
                break
            oldest = min(int(x.get("created") or cursor) for x in page)
            if oldest <= lower or oldest >= cursor:
                raise RuntimeError("DEPLOYMENT_PAGINATION_UNTRUSTWORTHY")
            cursor = oldest - 1
        else:
            raise RuntimeError("DEPLOYMENT_PAGINATION_LIMIT")
    return collected, start_ms, end_ms


def main():
    token = os.environ.get("VERCEL_TOKEN")
    if not token:
        raise RuntimeError("VERCEL_TOKEN_MISSING")
    projects = {}
    for name, pid in PROJECTS.items():
        qs = urllib.parse.urlencode({"teamId": TEAM})
        projects[name] = fetch(
            "https://api.vercel.com/v9/projects/" + pid + "?" + qs, token)
    states, all_disabled = validate_projects(projects)
    try:
        qs = urllib.parse.urlencode({"teamId": TEAM})
        sfdc = assess_sfdc_preview(fetch(
            "https://api.vercel.com/v9/projects/" + SFDC_PREVIEW + "?" + qs, token))
    except Exception:
        # Do not leak provider payloads or affect the separate three-project gate.
        sfdc = {"status": "PROJECT_READ_HOLD", "configuration_verified": False,
                "deployment_authorized": False}
    now = datetime.now(timezone.utc)
    records, start_ms, now_ms = read_deployments(token, now)
    usage = classify_usage(records, start_ms, now_ms)
    output = {
        "checked_utc": now.isoformat(timespec="seconds"),
        "projects": states,
        "all_three_preview_disabled": all_disabled,
        "sfdc_preview_scope": sfdc,
        "rolling_24h": usage,
        "production_deployment_created": False,
        "production_approved": False,
    }
    path = Path("audit-results/css-vercel-preview-quota.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(output, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")
    print("CSS_VERCEL_PREVIEW_QUOTA=" + json.dumps(output, sort_keys=True))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as stream:
            stream.write("## Vercel team Preview generation audit\n\n")
            stream.write("| Project | Disabled Preview | Identity | SSO unchanged |\n")
            stream.write("|---|---|---|---|\n")
            for name, entry in states.items():
                stream.write(f"| {name} | {entry['preview_deployments_disabled']} | "
                             f"{entry['project_identity_matches']} | "
                             f"{entry['sso_protection_unchanged']} |\n")
            stream.write("\nSFDC Preview scope: **" + sfdc["status"] + "** (separate; deployment not authorized).\n")
            stream.write(f"\nRolling 24-hour recorded deployments: **{usage['total_attempt_records']}** "
                         "(not identical to provider quota counter).\n\n")
            stream.write("This read-only job did not deploy or promote production.\n")
    if not all_disabled:
        raise RuntimeError("PREVIEW_DISABLING_NOT_CONFIRMED")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("CSS_VERCEL_AUDIT_FAILED=" + type(exc).__name__)
        raise SystemExit(1)
