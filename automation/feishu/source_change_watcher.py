#!/usr/bin/env python3
"""Run the Unified Feishu writer soon after its sources change.

Every 10 minutes this reads small fingerprints of the Unified chain's inputs:

* the Feishu source spreadsheet (Payment Outstanding, Receipts, Prepayments,
  eTax dated tabs): its spreadsheet revision;
* the Feishu ``Online-Project`` table: a hash of its records;
* the CSS Google Sheet used for revenue: its Drive ``modifiedTime``.

None of these are written by the Unified chain, so its own run cannot
retrigger the watcher. When a fingerprint differs from the last consumed one,
the existing ``feishu-sources-unified.yml`` is dispatched with ``apply=true``,
the same path the recovery watchdog already uses. The 3-hour schedule of the
Unified workflow stays as a safety net.

Only hashes, component names and fixed state codes are printed or stored:
no customer values, record contents, tokens or URLs.
"""
import datetime as dt
import hashlib
import json
import os
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

REPO = "insk1285/Feishu"
UNIFIED = "feishu-sources-unified.yml"
CSS_SHEET_DEFAULT = "1753nq7_zX-6ae7srmJryHrFECEG5L9Mjf7JvjrbFxVY"
COMPONENTS = ("feishu_source_sheet", "online_project", "css_revenue_sheet")
UNAVAILABLE = "UNAVAILABLE"
# Minimum minutes since the last Unified run before a change may start another.
# The CSS revenue Sheet is also written by the mail sync jobs all day, so its
# change signal is rate-limited much harder than the two Feishu sources.
MIN_GAP_MINUTES = {"feishu_source_sheet": 20, "online_project": 20, "css_revenue_sheet": 60}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def decide(previous, current, unified_busy, age_minutes=None):
    """Return (state, dispatch, save, changed).

    ``age_minutes`` is the time since the last Unified run started (None if
    unknown or never). Each component has its own minimum gap.

    ``previous``/``current`` map component -> hash or UNAVAILABLE.
    A component that is unavailable now keeps its previous hash, so a transient
    read failure neither triggers a run nor loses a pending change.
    """
    merged = dict(previous or {})
    for name in COMPONENTS:
        value = current.get(name, UNAVAILABLE)
        if value != UNAVAILABLE:
            merged[name] = value
    if not any(current.get(n, UNAVAILABLE) != UNAVAILABLE for n in COMPONENTS):
        return "ALL_SOURCES_UNAVAILABLE", False, None, []
    if not previous:
        return "BASELINE_RECORDED", False, merged, []
    changed = [n for n in COMPONENTS
               if current.get(n, UNAVAILABLE) != UNAVAILABLE
               and previous.get(n) != current[n]]
    if not changed:
        return "UNCHANGED", False, merged, []
    if unified_busy:
        # Keep the old state so the next tick sees the change again.
        return "CHANGED_WRITER_BUSY", False, None, changed
    ready = [n for n in changed if age_minutes is None or age_minutes >= MIN_GAP_MINUTES[n]]
    if not ready:
        return "CHANGED_COOLDOWN", False, None, changed
    # The dispatched run reads every source, so it consumes all pending changes.
    return "CHANGED_DISPATCH", True, merged, changed


# ---------------------------------------------------------------- readers
def feishu_token():
    from base_readonly_probe import request, require
    auth = request("POST", "/open-apis/auth/v3/tenant_access_token/internal",
                   body={"app_id": require("FEISHU_APP_ID"),
                         "app_secret": require("FEISHU_APP_SECRET")})
    if auth.get("code") != 0 or not auth.get("tenant_access_token"):
        raise RuntimeError("AUTH_FAILED")
    return auth["tenant_access_token"]


def read_feishu_source_sheet(token):
    from base_readonly_probe import request
    from sheets_tab_discovery import TOKEN
    resp = request("GET", "/open-apis/sheets/v2/spreadsheets/" + TOKEN + "/metainfo",
                   token=token)
    if resp.get("code") != 0:
        raise RuntimeError("API_CODE")
    data = resp.get("data") or {}
    revision = (data.get("properties") or {}).get("revision")
    sheets = sorted((s.get("sheetId"), s.get("title"), s.get("rowCount"))
                    for s in data.get("sheets") or [])
    if revision is None and not sheets:
        raise RuntimeError("EMPTY_METAINFO")
    return digest({"revision": revision, "sheets": sheets})


def read_online_project(token):
    from base_readonly_probe import require
    from payment_table_audit import list_pages
    prefix = "/open-apis/bitable/v1/apps/" + urllib.parse.quote(
        require("FEISHU_BASE_APP_TOKEN"), safe="")
    matches = [t for t in list_pages(prefix + "/tables", token)
               if t.get("name") == "Online-Project"]
    if len(matches) != 1:
        raise RuntimeError("ONLINE_SOURCE_AMBIGUOUS")
    root = prefix + "/tables/" + matches[0]["table_id"]
    records = sorted(((r.get("record_id"), r.get("fields") or {})
                      for r in list_pages(root + "/records", token)),
                     key=lambda item: str(item[0]))
    return digest(records)


def read_css_sheet_modified():
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
    raw = os.environ.get("GCP_SERVICE_ACCOUNT_JSON", "")
    if not raw:
        raise RuntimeError("GCP_SERVICE_ACCOUNT_JSON_MISSING")
    creds = service_account.Credentials.from_service_account_info(
        json.loads(raw), scopes=["https://www.googleapis.com/auth/drive.metadata.readonly"])
    sheet = os.environ.get("CSS_SHEET_ID", CSS_SHEET_DEFAULT)
    resp = AuthorizedSession(creds).get(
        "https://www.googleapis.com/drive/v3/files/" + sheet,
        params={"fields": "modifiedTime,version", "supportsAllDrives": "true"}, timeout=20)
    if not resp.ok:
        raise RuntimeError("DRIVE_HTTP_" + str(resp.status_code))
    body = resp.json()
    return digest({"modifiedTime": body.get("modifiedTime"), "version": body.get("version")})


def read_components():
    current, errors = {}, {}
    try:
        token = feishu_token()
    except Exception as exc:  # noqa: BLE001 - report fixed code only
        token = None
        errors["feishu_auth"] = type(exc).__name__
    readers = {
        "feishu_source_sheet": (lambda: read_feishu_source_sheet(token)) if token else None,
        "online_project": (lambda: read_online_project(token)) if token else None,
        "css_revenue_sheet": read_css_sheet_modified,
    }
    for name, reader in readers.items():
        if reader is None:
            current[name] = UNAVAILABLE
            continue
        try:
            current[name] = reader()
        except Exception as exc:  # noqa: BLE001
            current[name] = UNAVAILABLE
            errors[name] = str(exc) if str(exc).isupper() else type(exc).__name__
    return current, errors


# ---------------------------------------------------------------- GitHub
def github(method, path, token, body=None):
    req = urllib.request.Request(
        "https://api.github.com/repos/" + REPO + path, method=method,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers={"Authorization": "Bearer " + token,
                 "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json",
                 "X-GitHub-Api-Version": "2022-11-28"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.status, (json.load(resp) if resp.status != 204 else None)


def unified_state(token, now=None):
    """(busy, minutes since the latest Unified run started or None)."""
    for status in ("queued", "in_progress", "waiting", "pending"):
        _, body = github("GET", "/actions/workflows/" + UNIFIED + "/runs?branch=main&per_page=5&status="
                         + status, token)
        if (body or {}).get("total_count"):
            return True, 0.0
    _, body = github("GET", "/actions/workflows/" + UNIFIED + "/runs?branch=main&per_page=1", token)
    runs = (body or {}).get("workflow_runs") or []
    return False, minutes_since(runs[0].get("created_at") if runs else None, now)


def minutes_since(created_at, now=None):
    if not created_at:
        return None
    now = now or dt.datetime.now(dt.timezone.utc)
    created = dt.datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    return (now - created).total_seconds() / 60


def dispatch_unified(token):
    status, _ = github("POST", "/actions/workflows/" + UNIFIED + "/dispatches", token,
                       {"ref": "main", "inputs": {"apply": "true"}})
    if status != 204:
        raise RuntimeError("WRITER_DISPATCH_NOT_ACCEPTED")


def main():
    state_path = pathlib.Path(os.environ.get("WATCHER_STATE_PATH", "watcher-state/fingerprint.json"))
    previous = {}
    if state_path.exists():
        try:
            previous = json.loads(state_path.read_text(encoding="utf-8")).get("fingerprint") or {}
        except (ValueError, OSError):
            previous = {}
    current, errors = read_components()
    gh_token = os.environ.get("GITHUB_TOKEN", "")
    auto = os.environ.get("WATCHER_AUTO_DISPATCH", "false").lower() == "true"
    busy, age = unified_state(gh_token) if gh_token else (False, None)
    state, dispatch, save, changed = decide(previous, current, busy, age)
    if dispatch and not auto:
        state, dispatch = "CHANGED_REPORT_ONLY", False
    if dispatch:
        dispatch_unified(gh_token)
    report = {"state": state, "changed": changed,
              "available": sorted(n for n in COMPONENTS if current.get(n) != UNAVAILABLE),
              "errors": errors, "saved": save is not None}
    if save is not None and state != "CHANGED_REPORT_ONLY":
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps({"fingerprint": save}, sort_keys=True), encoding="utf-8")
    print("FEISHU_SOURCE_WATCHER " + json.dumps(report, sort_keys=True))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write("Source watcher: `" + state + "` changed=" + ",".join(changed or ["-"]) + "\n")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as fh:
            fh.write("save=" + ("true" if report["saved"] and state != "CHANGED_REPORT_ONLY" else "false") + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
