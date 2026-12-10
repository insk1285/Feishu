#!/usr/bin/env python3
"""Project management as a Feishu BaseApp page: charts on top, full table below.

A Base dashboard cannot hold a table, so the project-management view moves to
an App Mode page in the same Workspace as the Sales Base. Its list components
read Project Progress Board directly; a cell edited there is saved to that
same record. Only the six manual fields survive the 20-minute source sync
(sales_metrics_sync.PROJECT_MANAGEMENT_FIELDS); every other column is
rewritten from the CSS source, so the page says so next to the table.

Modes:
  probe  read-only. Reads the Base, the App (if a token is given) and its pages.
  plan   read-only. Lists the components apply would create.
  move-in  puts the Sales Base into the App's Workspace (the bot owns the
         Base, so a person cannot). Reads the Base's workspace first; a Base
         already there is left alone, one in another Workspace is refused.
  transfer-owner  fallback when the bot cannot join the Workspace: hands Base
         ownership to the one allow-listed person and keeps full_access for
         the bot, so every sync keeps working. Needs PROJECT_APP_TRANSFER=1.
  apply  creates the missing components on the page, one at a time. Never
         updates, deletes or moves an existing component, and never writes
         records. The App itself is made by a person in the Feishu UI, so it
         is owned by that person and not by the bot.
"""
import argparse
import json
import os
import subprocess
import sys

from native_overview_dashboard import SOURCE_TABLE_IDS, source_catalog
from project_sif_decision import DECISION as SIF_DECISION
from native_dashboard_cli import (
    BASE, TABLE, SIF_MISSING_CARD, SIF_NOT_SUBMITTED, UNPAID_BY_PROJECT, UNPAID_FILTER,
    PROJECT_PAGE_BLOCKS, cli, collect,
)

PAGE_NAME = "프로젝트 관리"
TABLE_LIST = "전체 프로젝트 표"
SIF_LIST = "SIF 미제출 프로젝트"
UNPAID_LIST = "미결제 프로젝트"
NOTE = "표 편집 안내"
# Same names as sales_metrics_sync.PROJECT_MANAGEMENT_FIELDS (a test pins it;
# the sync itself is not imported because of its Sheets dependencies).
EDITABLE_FIELDS = ("관리 담당", "관리 우선순위", "관리 상태", "다음 확인일", "관리 메모", SIF_DECISION)
NOTE_TEXT = (
    "**표에서 고친 값이 유지되는 열:** " + " · ".join(EDITABLE_FIELDS) + "\n"
    "공정·진행률·결제 같은 나머지 열은 20분마다 CSS 원본에서 다시 계산되어, "
    "여기서 고쳐도 다음 동기화 때 원래 값으로 돌아갑니다."
)
# Columns shown first, right after the editable ones. The full table then
# shows every other field in the table's own order; the short lists stop here.
KEY_COLUMNS = ("Project Display Name", "AMEA", "Customer", "Service", "Progress Phase",
               "Progress %", "SIF State", "Workflow Lane", "Payment State",
               "Outstanding Balance M KRW", "Next Action")
# App chart types (lark-base-app-block-data-config): no ranking, so ranked
# per-project lists become list components below.
APP_CHART_TYPES = {"column", "bar", "line", "pie", "ring", "area", "combo",
                   "scatter", "funnel", "wordCloud", "radar", "statistics"}
MODES = ("probe", "plan", "move-in", "transfer-owner", "apply")
# Same allow-list as feishu_app_owner_editor_grant.ALLOW_EMAIL.
OWNER_EMAIL = "taehoon.kim@novogene.com"


class AppError(RuntimeError):
    pass


def chart_config(config):
    """Dashboard flat config -> App multi-source config (same field semantics)."""
    source = {k: v for k, v in config.items()
              if k in {"table_name", "series", "count_all", "group_by", "filter"}}
    if "table_name" not in source or ("series" in source) == bool(source.get("count_all")):
        raise AppError("PROJECT_APP_CHART_SOURCE_INVALID")
    return {"base_token": BASE, "data_sources": [source]}


def list_config(filt=None, sort_field=None):
    config = {"base_token": BASE, "table_name": TABLE}
    if filt:
        config["filter"] = filt
    if sort_field:
        config["sort_by"] = [{"field_name": sort_field, "desc": False}]
    return config


def column(name):
    return {"type": "field", "field_name": name}


def table_fields(runner):
    """Field names of Project Progress Board in table order (metadata only)."""
    response = runner("+field-list", "--base-token", BASE, "--table-id", SOURCE_TABLE_IDS[TABLE])
    rows = source_catalog(response, "fld", ("field_id", "id"), "PROJECT_APP_FIELD_LIST_INCOMPLETE")
    names = [row["name"] for row in rows.values()]
    if len(names) != len(set(names)):
        raise AppError("PROJECT_APP_DUPLICATE_FIELD")
    return names


def list_columns(names, full):
    """Editable fields first, then key fields; the full table adds the rest."""
    missing = [n for n in (*EDITABLE_FIELDS, *KEY_COLUMNS) if n not in names]
    if missing:
        raise AppError("PROJECT_APP_FIELD_MISSING " + ",".join(missing))
    head = ["Project Display Name", *EDITABLE_FIELDS,
            *[n for n in KEY_COLUMNS if n != "Project Display Name"]]
    tail = [n for n in names if n not in head] if full else []
    return [column(n) for n in (*head, *tail)]


def with_columns(specs, names):
    out = []
    for spec in specs:
        if spec["type"] == "list":
            config = {**spec["data_config"],
                      "columns": list_columns(names, spec["name"] == TABLE_LIST)}
            spec = {**spec, "data_config": config}
        out.append(spec)
    return out


def build_specs():
    """Reading order: note, summary charts, project lists, full table."""
    charts = [(n, k, c) for n, k, c in PROJECT_PAGE_BLOCKS if k in APP_CHART_TYPES]
    specs = [{"name": NOTE, "type": "text", "data_config": {"text": NOTE_TEXT}}]
    specs += [{"name": n, "type": k, "data_config": chart_config(c)} for n, k, c in charts]
    specs += [
        {"name": SIF_LIST, "type": "list", "sub_type": "standard",
         "data_config": list_config({"conjunction": "and", "conditions": [SIF_NOT_SUBMITTED]},
                                    "Project Display Name")},
        {"name": UNPAID_LIST, "type": "list", "sub_type": "standard",
         "data_config": list_config(UNPAID_FILTER, "Project Display Name")},
        {"name": TABLE_LIST, "type": "list", "sub_type": "standard",
         "data_config": list_config(sort_field="Project Display Name")},
    ]
    names = [s["name"] for s in specs]
    if len(names) != len(set(names)):
        raise AppError("PROJECT_APP_DUPLICATE_NAME")
    if SIF_MISSING_CARD not in names or UNPAID_BY_PROJECT not in names:
        raise AppError("PROJECT_APP_SUMMARY_MISSING")
    return specs


def listing(response, keys):
    """Exactly one envelope holding one of keys and has_more; (items, token|None)."""
    rows = [r for r in collect(response) if "has_more" in r
            and any(isinstance(r.get(k), list) for k in keys)]
    if len(rows) != 1:
        raise AppError("PROJECT_APP_LIST_UNREADABLE")
    env = rows[0]
    found = [env[k] for k in keys if isinstance(env.get(k), list)]
    if len(found) != 1:
        raise AppError("PROJECT_APP_LIST_UNREADABLE")
    if env["has_more"] is False:
        return found[0], None
    token = env.get("page_token")
    if env["has_more"] is not True or not isinstance(token, str) or not token:
        raise AppError("PROJECT_APP_INCOMPLETE_LIST")
    return found[0], token


def read_all(runner, args, keys, page_size="100"):
    items, seen, token = [], set(), None
    while True:
        page = runner(*args, "--page-size", page_size, *(["--page-token", token] if token else []))
        rows, token = listing(page, keys)
        items += rows
        if token is None:
            return items
        if token in seen:
            raise AppError("PROJECT_APP_INCOMPLETE_LIST")
        seen.add(token)


def find_page(runner, app):
    pages = read_all(runner, ["+app-page-list", "--app-token", app], ("items", "pages"))
    hits = [p for p in pages if isinstance(p, dict) and p.get("name") == PAGE_NAME]
    if len(hits) > 1:
        raise AppError("PROJECT_APP_DUPLICATE_PAGE")
    if not hits:
        return None, pages
    pid = hits[0].get("page_id") or hits[0].get("id")
    if not isinstance(pid, str) or not pid:
        raise AppError("PROJECT_APP_PAGE_ID_UNREADABLE")
    return pid, pages


def block_names(runner, app, page):
    rows = read_all(runner, ["+app-block-list", "--app-token", app, "--page-id", page],
                    ("items", "blocks"))
    names = {}
    for row in rows:
        name = row.get("name") if isinstance(row, dict) else None
        if not isinstance(name, str):
            raise AppError("PROJECT_APP_BLOCK_UNREADABLE")
        if name in names:
            raise AppError("PROJECT_APP_DUPLICATE_BLOCK")
        names[name] = row.get("type")
    return names


def base_workspace(runner):
    """The Sales Base's workspace_token from +base-get ('' when in none).

    Workspace listing (+workspace-entity-list) refuses the bot identity
    ("no auth to view workspace") even for a manager, so membership is read
    from the Base itself.
    """
    rows = [r for r in collect(runner("+base-get", "--base-token", BASE))
            if "workspace_token" in r]
    if len(rows) != 1 or not isinstance(rows[0]["workspace_token"], (str, type(None))):
        raise AppError("PROJECT_APP_BASE_WORKSPACE_UNREADABLE")
    return rows[0]["workspace_token"] or ""


def move_in(runner, workspace):
    if not workspace:
        raise AppError("PROJECT_APP_WORKSPACE_TOKEN_REQUIRED")
    current = base_workspace(runner)
    if current == workspace:
        return {"base_in_workspace": True, "writes": 0}
    if current:
        # Already in another Workspace: never move it on our own.
        raise AppError("PROJECT_APP_BASE_IN_OTHER_WORKSPACE")
    runner("+workspace-move-in", "--workspace-token", workspace, "--entity-token", BASE)
    if base_workspace(runner) != workspace:
        raise AppError("PROJECT_APP_MOVE_IN_READBACK_FAILED")
    return {"base_in_workspace": True, "writes": 1, "record_writes": 0}


def drive(*args):
    """lark-cli drive call as the bot; fails closed without logging values."""
    process = subprocess.run(["lark-cli", "drive", *args, "--as", "bot", "--format", "json"],
                             text=True, capture_output=True, timeout=70)
    if process.returncode:
        raise AppError("PROJECT_APP_DRIVE_FAILED_" + args[1])
    return json.loads(process.stdout[process.stdout.find("{"):])


def transfer_owner(email, approved, run=drive):
    if email != OWNER_EMAIL:
        raise AppError("PROJECT_APP_OWNER_NOT_ALLOWED")
    if not approved:
        raise AppError("PROJECT_APP_TRANSFER_NOT_APPROVED")
    # Bot keeps full_access (remove_old_owner=false); the Base stays where it is.
    run("permission.members", "transfer_owner", "--token", BASE, "--type", "bitable",
        "--old-owner-perm", "full_access", "--stay-put",
        "--data", json.dumps({"member_type": "email", "member_id": email}), "--yes")
    return {"owner_transferred": True, "bot_perm": "full_access", "writes": 1, "record_writes": 0}


def probe(runner, app):
    base = runner("+base-get", "--base-token", BASE)
    info = [r for r in collect(base) if r.get("app_token") == BASE or r.get("base_token") == BASE]
    keys = sorted({k for r in info for k in r if "workspace" in k.lower()})
    out = {"base_readable": bool(info), "base_workspace_keys": keys}
    if app:
        runner("+app-get", "--app-token", app)
        pid, pages = find_page(runner, app)
        out.update(app_readable=True, pages=len(pages), project_page=bool(pid))
        if pid:
            out["page_blocks"] = len(block_names(runner, app, pid))
    return out


def reconcile(mode, app, runner=cli, workspace=""):
    if mode not in MODES:
        raise AppError("PROJECT_APP_BAD_MODE")
    specs = build_specs()
    if mode == "move-in":
        return move_in(runner, workspace)
    if mode == "transfer-owner":
        return transfer_owner(os.environ.get("FEISHU_NEW_OWNER_EMAIL", "").strip().lower(),
                              os.environ.get("PROJECT_APP_TRANSFER") == "1")
    if mode == "probe":
        return {**probe(runner, app), "writes": 0}
    if not app:
        raise AppError("PROJECT_APP_TOKEN_REQUIRED")
    pid, _ = find_page(runner, app)
    if not pid:
        # The person names (or renames the default) page in the UI first, so
        # this owner never creates a stray page in someone else's App.
        raise AppError("PROJECT_APP_PAGE_MISSING")
    existing = block_names(runner, app, pid)
    for spec in specs:
        if spec["name"] in existing and existing[spec["name"]] != spec["type"]:
            raise AppError("PROJECT_APP_BLOCK_TYPE_CONFLICT")
    missing = with_columns([s for s in specs if s["name"] not in existing], table_fields(runner))
    if mode == "plan":
        return {"page": pid, "missing": [s["name"] for s in missing], "writes": 0}
    # Lists first: the full table is the point of the page; charts follow.
    missing.sort(key=lambda spec: spec["type"] != "list")
    writes, failed = 0, []
    for spec in missing:  # serial: same-page creates must not overlap
        created = False
        for config in config_variants(spec):
            try:
                create_block(runner, app, pid, spec, config)
            except RuntimeError:
                now = block_names(runner, app, pid)
                if spec["name"] in now:  # the failed call still committed
                    created = True
                    break
                continue
            created = True
            break
        now = block_names(runner, app, pid)
        if not set(existing).issubset(now):
            raise AppError("PROJECT_APP_EXISTING_BLOCK_DISAPPEARED")
        if created and now.get(spec["name"]) == spec["type"]:
            writes += 1
            print("PROJECT_APP_CREATED " + spec["name"], flush=True)
        else:
            failed.append(spec["name"])
            print("PROJECT_APP_CREATE_FAILED " + spec["name"], flush=True)
        existing = now
    result = {"page": pid, "writes": writes, "failed": failed, "record_writes": 0}
    if failed:
        raise AppError("PROJECT_APP_PARTIAL " + json.dumps(result, ensure_ascii=False))
    return result


def create_block(runner, app, pid, spec, config):
    args = ["+app-block-create", "--app-token", app, "--page-id", pid,
            "--name", spec["name"], "--type", spec["type"],
            "--data-config", json.dumps(config, ensure_ascii=False)]
    if spec.get("sub_type"):
        args += ["--sub-type", spec["sub_type"]]
    runner(*args)


def config_variants(spec):
    """The spec's config, then (charts only) the same chart with its group
    sort lifted to the App's top-level sort and without the dashboard-only
    group mode. The server answered 800008006 to the dashboard form."""
    config = spec["data_config"]
    yield config
    if spec["type"] in {"text", "list"}:
        return
    source = config["data_sources"][0]
    groups = source.get("group_by") or []
    plain = [{k: v for k, v in g.items() if k not in {"mode", "sort"}} for g in groups]
    lifted = {**config, "data_sources": [{**source, **({"group_by": plain} if groups else {})}]}
    sorts = [g["sort"] for g in groups if "sort" in g]
    if sorts and spec["type"] != "statistics":
        lifted["sort"] = sorts[0]
    if lifted != config:
        yield lifted


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=MODES, default="probe")
    args = parser.parse_args()
    if os.environ.get("FEISHU_BASE_APP_TOKEN") != BASE:
        raise AppError("PROJECT_APP_REFUSE_OTHER_BASE")
    app = (os.environ.get("FEISHU_PROJECT_APP_TOKEN") or "").strip()
    workspace = (os.environ.get("FEISHU_WORKSPACE_TOKEN") or "").strip()
    print("PROJECT_APP_PASS " + json.dumps(reconcile(args.mode, app, workspace=workspace),
                                           ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("PROJECT_APP_FAILED=" + (str(exc) if isinstance(exc, RuntimeError)
              else type(exc).__name__), file=sys.stderr)
        sys.exit(1)
