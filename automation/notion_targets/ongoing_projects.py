#!/usr/bin/env python3
"""Maintain the dedicated On-going Projects database. Feishu is read-only."""
import argparse
import os
import re
import time
from urllib.parse import unquote

import feishu_projects
import notion_store as N
from ongoing_plan import PREPAY_LABELS, SERVICES, STATUSES, plan
from ongoing_evidence import read_evidence

TITLE = "1. On-going Projects"
# Column order and widths follow the template. Normalize its trailing space in Forecast.
COLUMNS = {
    "시작": ("date", 121), "AMEA No.": ("rich_text", 124), "프로젝트명": ("title", 738),
    "진행 상태": ("select", 156), "Service": ("select", 121), "소속 기관": ("select", 100),
    "고객명": ("rich_text", 124), "USD": ("number", 100), "PO received": ("date", 119),
    "PO sent": ("checkbox", 94), "Sync": ("checkbox", 79), "Forecast": ("checkbox", 97),
    "Sample Pickup": ("date", 149), "진행 상황": ("rich_text", 200),
    "SIF Approved": ("checkbox", 130),
    "Prepayment": ("select", 120), "SIF 제출": ("checkbox", 90), "SIF 대기": ("checkbox", 100),
}
PREPAY_TITLE = "2. Prepayments"
# Several prepayment invoices on one quote: show the one that needs attention first.
PREPAY_RANK = ("미입금", "미사용", "일부 사용", "사용 완료", "취소")
QUICK = ("시작", "소속 기관", "PO received", "Service", "진행 상태", "Forecast")
OPTIONS = {
    "진행 상태": (STATUSES, "yellow gray brown purple green default blue green red orange"),
    "Service": (SERVICES, "blue red default pink purple yellow orange green gray brown "
                          "yellow red yellow pink default pink orange brown orange red purple gray"),
    "Prepayment": (PREPAY_LABELS, "red gray yellow green default blue purple"),
}
WAITING = "SIF 대기"
# Columns and the view renamed in place (rename keeps their values and the view's filter).
RENAMED = {"Prepayment 대기": "SIF 대기", "SIF 승인": "SIF 제출"}


GROUP_VIEW = "진행 상태별 프로젝트"
ORDER_FIELD = "진행 순서 (자동)"
DISPLAY = ("Quot Issued", "SIF Requested", "SIF Received", "SIF Approved", "PO received",
           "Sample Sent", "Date release", "State Confirm", "CSS만료", "Hold", "Payment completed")


def status_rank(option):
    # Keep custom options in their relative order before the two terminal groups.
    names = [name.casefold() for name in DISPLAY]
    label = " ".join(option["name"].split()).casefold()
    return names.index(label) if label in names else names.index("hold") - 0.5


def is_status_group(group, pid):
    return (group.get("type") == "select"
            and unquote(group.get("property_id", "")) == unquote(pid))


def restore_group(group, props):
    pid = props["진행 상태"]["id"]
    if is_status_group(group, pid):
        return None
    helper = props.get(ORDER_FIELD) or {}
    if (group.get("type") != "formula" or helper.get("type") != "formula"
            or unquote(group.get("property_id", "")) != unquote(helper.get("id", "-"))):
        return None  # Leave unrelated user grouping alone.
    return {"type": "select", "property_id": pid, "sort": {"type": "manual"},
            "hide_empty_groups": group.get("hide_empty_groups", True)}


def ensure_order(n):
    # Linked tables live in other databases. Scope changes to the named table on our source.
    n.step = "order_source"
    db = n.tables().get(TITLE)
    if not db:
        return
    path = "/databases/" + db
    meta = n._req("GET", path)
    if meta.get("public_url") or meta.get("archived") or meta.get("in_trash"):
        raise N.StoreError("invalid project database")
    props = meta["properties"]
    ds, = n._req("GET", path, version=N.DATA_SOURCE_VERSION)["data_sources"]
    n.step = "order_views"
    found, cur = [], None
    while True:
        result = n._req("GET", "/views", version=N.VIEWS_VERSION, data_source_id=ds["id"],
                        page_size=100, start_cursor=cur)
        for ref in result["results"]:
            if ref.get("name") and ref["name"].strip() != GROUP_VIEW:
                continue
            v = n._req("GET", "/views/" + ref["id"], version=N.VIEWS_VERSION)
            if v["name"].strip() == GROUP_VIEW and v["type"] == "table" and v["data_source_id"] == ds["id"]:
                found.append(v)
        if not result.get("has_more"):
            break
        cur = result["next_cursor"]
    print(f"PROJECT_ORDER_TARGET found={len(found)}", flush=True)
    if len(found) != 1:
        return
    view, = found
    group = view["configuration"].get("group_by") or {}
    new = restore_group(group, props)
    pid = props["진행 상태"]["id"]
    if not new and not is_status_group(group, pid):
        return
    options = props["진행 상태"]["select"]["options"]
    wanted = sorted(options, key=status_rank)
    if options != wanted:
        n.step = "status_options"
        ordered = [{"id": o["id"], "name": o["name"]} for o in wanted]
        n._req("PATCH", path, {"properties": {"진행 상태": {"select": {"options": ordered}}}})
    url = "/views/" + view["id"]
    if new:
        n.step = "restore_status_select"
        n._req("PATCH", url, {"configuration": {"type": "table", "group_by": new}},
               version=N.VIEWS_VERSION)
    n.step = "verify_status_select"
    after = n._req("GET", url, version=N.VIEWS_VERSION)
    if not is_status_group(after["configuration"]["group_by"], pid):
        raise N.StoreError("status group mismatch")
    if any(view.get(k) != after.get(k) for k in ("filter", "sorts")):
        raise N.StoreError("view settings changed")
    def columns(v):
        return [(p["property_id"], p.get("visible"), p.get("width"))
                for p in v["configuration"].get("properties", [])]
    same_columns = columns(view) == columns(after)
    helper = props.get(ORDER_FIELD) or {}
    expr = helper.get("formula", {}).get("expression", "")
    if helper.get("type") == "formula" and all(f"{i:02} · {label}" in expr
                                                for i, label in enumerate(DISPLAY, 1)):
        n.step = "remove_number_helper"
        n._req("PATCH", path, {"properties": {ORDER_FIELD: None}})
    final = n._req("GET", path)["properties"]
    actual = final["진행 상태"]["select"]["options"]
    colors = {o["id"]: o.get("color") for o in options}
    labels = [" ".join(o["name"].split()).casefold() for o in actual]
    pos = lambda name: labels.index(name) + 1 if name in labels else 0
    print(f"WORKFLOW_ORDER approved={pos('sif approved')} po={pos('po received')} "
          f"hold={pos('hold')} payment={pos('payment completed')} total={len(labels)}", flush=True)
    print(f"PROJECT_SELECT_VERIFIED native=1 filters=1 columns={int(same_columns)} "
          f"helper_removed={int(ORDER_FIELD not in final)} "
          f"colors={int(colors == {o['id']: o.get('color') for o in actual})} "
          f"order={int([o['name'] for o in actual] == [o['name'] for o in wanted])} "
          f"options={len(actual)}", flush=True)


def schema():
    props = {name: {kind: {}} for name, (kind, _) in COLUMNS.items()}
    for name, (labels, colors) in OPTIONS.items():
        props[name]["select"]["options"] = [
            {"name": label, "color": color} for label, color in zip(labels, colors.split(), strict=True)
        ]
    return props


def views(props):
    def pid(name):
        return props[name]["id"]

    table = {"type": "table", "frozen_column_index": -1, "properties": [
        {"property_id": pid(name), "visible": name != "Sample Pickup", "width": width}
        for name, (_, width) in COLUMNS.items()]}
    return {
        # Prepaid projects waiting for SIF approval are hidden here and listed apart.
        "표": {
            "configuration": table,
            "quick_filters": {name: {} for name in QUICK},
            "filter": {"property": WAITING, "checkbox": {"equals": False}},
        },
        WAITING: {
            "configuration": table,
            "filter": {"property": WAITING, "checkbox": {"equals": True}},
        },
        "SIF Approved": {
            "configuration": table,
            "filter": {"property": "SIF Approved", "checkbox": {"equals": True}},
        },
        "캘린더": {
            "configuration": {"type": "calendar", "date_property_id": pid("Sample Pickup")},
            "quick_filters": {"Sample Pickup": {"date": {"next_week": {}}}},
        },
    }


class OngoingNotion(N.Notion):
    """Never run setup() for the unrelated candidate, evidence or project databases."""

    def __init__(self, token, parent_page):
        super().__init__(token, parent_page)
        self.types[TITLE] = {k: v[0] for k, v in COLUMNS.items()}
        self.step = "parent"
        self.absent = set()

    # This tracker stores calendar days, without an instant or a time-zone shift.
    def _to_prop(self, ty, v):
        if ty == "date" and isinstance(v, str):
            return {"date": {"start": v}}
        return super()._to_prop(ty, v)

    @staticmethod
    def _from_prop(p):
        if p.get("type") == "date":
            return (p.get("date") or {}).get("start")
        return N.Notion._from_prop(p)

    def pages(self, path, query=False):
        cursor = None
        seen = set()
        while True:
            args = {"page_size": 100}
            if cursor:
                args["start_cursor"] = cursor
            page = self._req("POST", path, args) if query else self._req("GET", path, **args)
            yield from page["results"]
            if not page["has_more"]:
                return
            cursor = page.get("next_cursor")
            if not cursor or cursor in seen:
                raise N.StoreError("pagination")
            seen.add(cursor)

    def prepare(self, apply):
        ids = [b["id"] for b in self.pages(f"/blocks/{self.parent}/children")
               if b.get("type") == "child_database" and b["child_database"]["title"] == TITLE]
        if len(ids) > 1:
            raise N.StoreError("duplicate database")
        is_new = not ids
        if is_new:
            if not apply:
                return False
            self.step = "create_database"
            created = self._req("POST", "/databases", {
                "parent": {"type": "page_id", "page_id": self.parent},
                "title": N._rt(TITLE), "icon": {"type": "emoji", "emoji": "✨"},
                "is_inline": False, "properties": schema(),
            })
            ids.append(created["id"])
        db = ids[0]
        self._tables = {TITLE: db}
        self.step = "validate_schema"
        meta = self._req("GET", f"/databases/{db}")
        props = meta["properties"]
        rename = {old: new for old, new in RENAMED.items() if old in props and new not in props}
        if rename and apply:
            self.step = "rename_columns"
            self._req("PATCH", f"/databases/{db}", {"properties": {o: {"name": n} for o, n in rename.items()}})
            props = self._req("GET", f"/databases/{db}")["properties"]
        elif rename:
            print(f"ONGOING_SCHEMA_PENDING renames={len(rename)}")
            props = {rename.get(k, k): v for k, v in props.items()}
        absent = [k for k in COLUMNS if k not in props]
        if (meta.get("public_url") or meta.get("archived") or meta.get("in_trash")
                or any(props[k].get("type") != ty for k, (ty, _) in COLUMNS.items() if k in props)):
            raise N.StoreError("unexpected or public destination")
        if absent and apply:
            self.step = "add_columns"
            full = schema()
            self._req("PATCH", f"/databases/{db}", {"properties": {k: full[k] for k in absent}})
            props = self._req("GET", f"/databases/{db}")["properties"]
        elif absent:
            print(f"ONGOING_SCHEMA_PENDING columns={len(absent)}")  # plan mode: added on apply
            self.absent = set(absent)
            print(f"ONGOING_SCHEMA created=0 columns={len(props)}")
            return True
        for name, (labels, colors) in OPTIONS.items():
            have = props[name]["select"].get("options", [])
            missing = [(label, color) for label, color in zip(labels, colors.split(), strict=True)
                       if label not in {o["name"] for o in have}]
            if missing and apply:
                # Add new labels only; keep every existing option (and its ID) as it is.
                self.step = "add_select_options"
                self._req("PATCH", f"/databases/{db}", {"properties": {name: {"select": {"options": [
                    {"name": o["name"]} for o in have] + [{"name": label, "color": color} for label, color in missing]}}}})
                props = self._req("GET", f"/databases/{db}")["properties"]
            elif missing:
                print(f"ONGOING_SCHEMA_PENDING options={len(missing)}")  # plan mode: added on apply
        print(f"ONGOING_SCHEMA created={int(is_new)} columns={len(props)}")
        self.ensure_views(db, props, apply, is_new)
        return True

    def ensure_views(self, db, props, apply, is_new):
        self.step = "list_views"
        sources = self._req("GET", f"/databases/{db}", version=N.DATA_SOURCE_VERSION)["data_sources"]
        if len(sources) != 1:
            raise N.StoreError("ambiguous source")
        ds = sources[0]["id"]
        existing = [self._req("GET", f"/views/{vid}", version=N.VIEWS_VERSION) for vid in self._views(db)]
        missing = 0
        columns = shortcuts = calendar_filter = 0
        reused = False
        for name, spec in views(props).items():
            kind = spec["configuration"]["type"]
            found = [v for v in existing if v["name"] == name]
            old = [v for v in existing if RENAMED.get(v["name"]) == name]
            if not found and len(old) == 1 and not is_new:
                if apply:
                    self.step = "rename_view"
                    old[0] = self._req("PATCH", "/views/" + old[0]["id"], {"name": name}, version=N.VIEWS_VERSION)
                    found = old
                else:
                    missing += 1
                    continue
            if len(found) > 1:
                raise N.StoreError("duplicate view")
            if found and not is_new:
                view = found[0]
                if spec.get("filter") and not view.get("filter"):
                    if apply:
                        self.step = "filter_" + name
                        view = self._req("PATCH", "/views/" + view["id"], {"filter": spec["filter"]},
                                         version=N.VIEWS_VERSION)
                    else:
                        missing += 1
            elif not apply:
                missing += 1
                continue
            elif kind == "table" and not reused and len(existing) == 1 and existing[0]["type"] == "table" and (
                    is_new or existing[0]["name"] in ("Default view", "기본 보기", "")):
                reused = True  # Notion's own first view becomes the first table, once
                self.step = "default_table"
                view = self._req("PATCH", "/views/" + existing[0]["id"],
                                 {"name": name, **spec}, version=N.VIEWS_VERSION)
            else:
                self.step = "create_" + kind
                view = self._req("POST", "/views", {"name": name, "database_id": db,
                                 "data_source_id": ds, "type": kind, **spec}, version=N.VIEWS_VERSION)
            self.step = "check_" + kind
            if not found or is_new:
                view = self._req("GET", "/views/" + view["id"], version=N.VIEWS_VERSION)
            config = view.get("configuration") or {}
            if kind == "table" and name == "표":
                columns = len(config.get("properties") or [])
                shortcuts = len(view.get("quick_filters") or {})
            else:
                calendar_filter = int(bool(view.get("quick_filters") or view.get("filter")))
            if (view["type"] != kind or view["name"] != name or view["data_source_id"] != ds
                    or (kind == "calendar" and unquote(config.get("date_property_id", "")) !=
                        unquote(props["Sample Pickup"]["id"]))):
                raise N.StoreError("view mismatch")
        print(f"ONGOING_VIEWS ready={len(views(props)) - missing} missing={missing} columns={columns} "
              f"quick_filters={shortcuts} calendar_filter={calendar_filter}")

    def rows(self):
        for pg in self.pages(f"/databases/{self.tid(TITLE)}/query", query=True):
            if pg.get("archived") or pg.get("in_trash"):
                continue
            props = pg["properties"]
            # Page queries can truncate rich text or lose formatting on a plain-text rewrite.
            note = props["진행 상황"]["rich_text"]
            protected = len(note) >= 25 or any(
                r.get("type") != "text" or r.get("href") or
                any(v and v != "default" for v in r.get("annotations", {}).values()) for r in note)
            yield {"record_id": pg["id"], "protected_note": protected,
                   "fields": {k: self._from_prop(props[k]) for k in COLUMNS if k in props}}


def prepayment_labels(notion):
    """AMEA -> Prepayment label from my '2. Prepayments' table (empty if it does not exist)."""
    db = notion._children_dbs().get(PREPAY_TITLE)
    if not db:
        return {}
    own, drawn = {}, set()
    for pg in notion.pages(f"/databases/{db}/query", query=True):
        if pg.get("archived") or pg.get("in_trash"):
            continue
        f = {k: N.Notion._from_prop(v) for k, v in pg["properties"].items()}
        if f.get("Sync") is not True:
            continue
        key, label = str(f.get("AMEA No.") or "").strip().upper(), f.get("분류")
        if key and label in PREPAY_RANK:
            if key not in own or PREPAY_RANK.index(label) < PREPAY_RANK.index(own[key]):
                own[key] = label
        if label != "취소":
            drawn.update(x.strip().upper() for x in str(f.get("사용 프로젝트") or "").split(",") if x.strip())
    return {**{k: "선결제 차감" for k in drawn}, **own}


def sync(notion, board, apply=False, evidence=None, prepay=None):
    if not board:
        raise N.StoreError("empty Feishu input")
    notion.step = "parent"
    exists = notion.prepare(apply)
    notion.step = "read_projects"
    rows = list(notion.rows()) if exists else []
    creates, updates, stats = plan(board, rows, evidence, prepay)
    changes = creates + [fields for _, fields in updates]
    for name, field in (("start", "시작"), ("usd", "USD"), ("received", "PO received"),
                        ("sent", "PO sent"), ("pickup", "Sample Pickup"), ("forecast", "Forecast"),
                        ("prepayment", "Prepayment"), ("sif", "SIF 제출"), ("approved", "SIF Approved"), ("waiting", "SIF 대기")):
        stats[name] = sum(field in fields for fields in changes)
    print("ONGOING_PLAN", f"existing={len(rows)}", " ".join(f"{k}={v}" for k, v in stats.items()), flush=True)
    if not apply:
        return
    notion.step = "create_projects"
    new = notion.create(TITLE, creates)
    notion.step = "update_projects"
    notion.update(TITLE, updates)
    notion.step = "verify_projects"
    expected = [(r["record_id"], r["fields"]) for r in new] + updates
    if len(new) != len(creates):
        raise N.StoreError("missing create response")
    # The query index may lag a successful write. Retry the read only, never the write.
    for delay in (0, 1, 2, 4):
        if delay:
            time.sleep(delay)
        after = list(notion.rows())
        index = {r["record_id"]: r["fields"] for r in after}
        missing = sum(rid not in index for rid, _ in expected)
        different = sum(any(index[rid].get(k) != v for k, v in fields.items())
                        for rid, fields in expected if rid in index)
        add, edit, _ = plan(board, after, evidence, prepay)
        if not (missing or different or add or edit):
            break
        print(f"ONGOING_READBACK missing={missing} different={different} pending={len(add) + len(edit)}")
    else:
        raise N.StoreError("readback mismatch")
    before = {r["record_id"]: r["fields"].get("진행 상태") for r in rows}
    groups = [f.get("진행 상태") for f in index.values()]
    moved = sum(before.get(rid) == "Quot Issued" and f.get("진행 상태") != "Quot Issued"
                for rid, f in index.items())
    remaining = sum(f.get("진행 상태") == "Quot Issued" and
                    bool(re.search(r"·\s*SIF (requested|received|approved)\b",
                                   str(f.get("진행 상황") or "").split("\n")[0], re.I))
                    for f in index.values())
    print(f"ONGOING_GROUPS moved_from_quote={moved} quote={groups.count('Quot Issued')} "
          f"requested={groups.count('SIF Requested')} received={groups.count('SIF Received')} "
          f"approved={groups.count('SIF Approved')} sif_in_quote={remaining}")
    print(f"ONGOING_READBACK rows={len(after)} verified={len(expected)} pending=0",
          " ".join(f"{label}={sum(bool(row.get(field)) for row in index.values())}"
                   for label, field in (("sync", "Sync"), ("progress", "진행 상황"),
                                        ("status", "진행 상태"), ("service", "Service"),
                                        ("title", "프로젝트명"), ("key", "AMEA No."),
                                        ("org", "소속 기관"), ("customer", "고객명"),
                                        ("start", "시작"), ("usd", "USD"), ("received", "PO received"),
                                        ("sent", "PO sent"), ("pickup", "Sample Pickup"),
                                        ("forecast", "Forecast"), ("prepayment", "Prepayment"),
                                        ("approved", "SIF Approved"), ("waiting", "SIF 대기"))))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["plan", "apply", "po-samples", "mail-samples"], default="plan")
    args = parser.parse_args()
    notion = None
    try:
        notion = OngoingNotion(os.environ["NOTION_TOKEN"], os.environ["NOTION_PARENT_PAGE"])
        if args.mode == "apply":
            ensure_order(notion)
        notion.step = "read_feishu"
        token = feishu_projects.feishu_token()
        board = feishu_projects.read_board(token)
        notion.step = "read_evidence"
        if args.mode == "mail-samples":
            import ongoing_mail_review as review
            rows = []
            projects = read_evidence(token, board, owner_sink=rows)
            notion.step = "private_mail_review"
            review.publish(notion, review.collect(rows, projects))
            return 0
        if args.mode == "po-samples":
            from ongoing_po_review import publish
            if not notion.prepare(False):
                raise N.StoreError("Tracker missing")
            samples = []
            read_evidence(token, board, samples)
            notion.step = "private_po_review"
            publish(notion, samples)
            return 0
        evidence = read_evidence(token, board)
        notion.step = "read_prepayments"
        prepay = prepayment_labels(notion)
        sync(notion, board, args.mode == "apply", evidence, prepay)
    except Exception as exc:
        # Notion HTTP messages can contain project data. Log only the stage and status.
        match = re.match(r"Notion 오류 (\d{3}) ", str(exc))
        print("ONGOING_FAILED", "step=" + (notion.step if notion else "config"),
              "error=" + type(exc).__name__, "http=" + (match[1] if match else "-"))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
