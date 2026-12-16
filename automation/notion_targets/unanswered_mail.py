"""Notion '5. 미회신 메일' <- CSS sheet 'Unanswered Emails Auto' (one row per mail).

Every unanswered inbound mail is listed, whether or not its sender is in the
candidate table. Rows are keyed by the mail's uid; a mail that leaves the sheet
list (it was answered or excluded) is archived. '답장 스킵' is the owner's tick
and is never written here. Logs carry counts only.
"""
import datetime as dt
import re

import notion_store as N

TITLE = "5. 미회신 메일"
KST = dt.timezone(dt.timedelta(hours=9))
SHORT = 'if(empty(prop("받은 시각")), "", formatDate(prop("받은 시각"), "YY.MM.DD HH:mm"))'
# Notion column -> (type, sheet column or None for owner-kept columns)
COLUMNS = {
    "제목": ("title", "subject"),
    "보낸 사람": ("rich_text", "from_email"),
    "받은 시각": ("date", None),
    "대기(일)": ("number", None),
    "프로젝트": ("rich_text", "project_ids"),
    "받는 사람": ("rich_text", "to"),
    "키": ("rich_text", "uid"),
}
OWNER = {"답장 스킵": {"checkbox": {}}, "수신": {"formula": {"expression": SHORT}}}
_DISPLAY = re.compile(r"(\d{1,2})/(\d{1,2})\D+(\d{1,2}):(\d{2})")


def received(row, today):
    """'12/15(월) 13:02' + today -> KST ISO datetime (the sheet omits the year)."""
    hit = _DISPLAY.search(str(row.get("received_at") or ""))
    if not hit:
        return None
    month, day, hour, minute = map(int, hit.groups())
    for year in (today.year, today.year - 1):
        try:
            at = dt.datetime(year, month, day, hour, minute, tzinfo=KST)
        except ValueError:
            continue
        if at.date() <= today:
            return at.isoformat()
    return None


def waiting(row):
    hit = re.match(r"\s*(\d+)", str(row.get("waiting_days") or ""))
    return int(hit.group(1)) if hit else None


def convert(row, today):
    out = {k: str(row.get(src) or "").strip()[:1900] for k, (_, src) in COLUMNS.items() if src}
    out["제목"] = out["제목"] or "(제목 없음)"
    if not out["키"]:
        out["키"] = (out["보낸 사람"] + "|" + out["제목"])[:300]
    out["받은 시각"] = received(row, today)
    out["대기(일)"] = waiting(row)
    return out


def wanted_rows(sheet_rows, today):
    wanted = {}
    for row in sheet_rows:
        if str(row.get("exclude", "")).strip().upper() in ("TRUE", "YES", "1"):
            continue
        r = convert(row, today)
        wanted.setdefault(r["키"], r)
    return wanted


def _instant(v):
    try:
        return dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None


def _same(a, b, key=None):
    if a in (None, "") and b in (None, ""):
        return True
    if key == "받은 시각":  # Notion echoes the instant in its own format
        return _instant(a) is not None and _instant(a) == _instant(b)
    return a == b


def plan(sheet_rows, notion_rows, today):
    """-> (creates, updates [(record_id, changed)], archive [record_id])"""
    wanted = wanted_rows(sheet_rows, today)
    have, archive = {}, []
    for r in notion_rows:
        key = str(r["fields"].get("키") or "")
        if not key or key in have or key not in wanted:
            archive.append(r["record_id"])
        else:
            have[key] = r
    creates, updates = [], []
    for key, row in wanted.items():
        if key not in have:
            creates.append(row)
            continue
        old = have[key]["fields"]
        changed = {k: v for k, v in row.items() if not _same(old.get(k), v, k)}
        if changed:
            updates.append((have[key]["record_id"], changed))
    return creates, updates, archive


class MailNotion(N.Notion):
    def __init__(self, token, parent):
        super().__init__(token, parent)
        self.types[TITLE] = {k: ty for k, (ty, _) in COLUMNS.items()}

    def _to_prop(self, ty, v):
        if ty == "date" and isinstance(v, str):
            return {"date": {"start": v}}
        return super()._to_prop(ty, v)

    @staticmethod
    def _from_prop(p):
        if p.get("type") == "date":
            return (p.get("date") or {}).get("start")
        return N.Notion._from_prop(p)

    def records(self, table_name):
        out, cur = [], None
        while True:
            body = {"page_size": 100} | ({"start_cursor": cur} if cur else {})
            j = self._req("POST", f"/databases/{self.tid(table_name)}/query", body)
            for pg in j.get("results", []):
                if not (pg.get("archived") or pg.get("in_trash")):
                    out.append({"record_id": pg["id"], "fields": {
                        k: self._from_prop(p) for k, p in (pg.get("properties") or {}).items() if k in COLUMNS}})
            if not j.get("has_more"):
                return out
            cur = j.get("next_cursor")

    def ensure(self):
        db = self._children_dbs().get(TITLE)
        props = {k: {ty: {}} for k, (ty, _) in COLUMNS.items()} | OWNER
        if not db:
            db = self._req("POST", "/databases", {
                "parent": {"type": "page_id", "page_id": self.parent},
                "title": N._rt(TITLE), "icon": {"type": "emoji", "emoji": "📨"},
                "is_inline": False, "properties": props})["id"]
        else:
            meta = self._req("GET", f"/databases/{db}")
            if meta.get("public_url") or any(meta["properties"].get(k, {}).get("type") not in (None, ty)
                                             for k, (ty, _) in COLUMNS.items()):
                raise N.StoreError("unexpected or public destination")
            missing = {k: v for k, v in props.items() if k not in meta["properties"] and "title" not in v}
            if missing:
                self._req("PATCH", f"/databases/{db}", {"properties": missing})
        self._tables = {**(self._tables or {}), TITLE: db}

    def archive(self, ids):
        for rid in ids:
            self._req("PATCH", f"/pages/{rid}", {"archived": True})


def sync(token, parent, sheet_rows, today=None, dry=False):
    today = today or dt.datetime.now(KST).date()
    notion = MailNotion(token, parent)
    if not dry:
        notion.ensure()
    existing = notion.records(TITLE) if notion._tables else []
    creates, updates, archive = plan(sheet_rows, existing, today)
    if not sheet_rows and len(existing) > 20:
        raise N.StoreError("unanswered list empty; refusing to archive every row")
    print(f"UNANSWERED_MAIL_PLAN source={len(sheet_rows)} notion={len(existing)} "
          f"create={len(creates)} update={len(updates)} archive={len(archive)}", flush=True)
    if dry:
        return
    notion.create(TITLE, creates)
    notion.update(TITLE, updates)
    notion.archive(archive)
    add, edit, drop = plan(sheet_rows, notion.records(TITLE), today)
    if add or drop:
        raise N.StoreError(f"unanswered mail readback mismatch missing={len(add)} stale={len(drop)}")
    if edit:  # Notion may normalize a value; report which columns, never the values
        cols = sorted({k for _, changed in edit for k in changed})
        print(f"UNANSWERED_MAIL_READBACK_DIFF rows={len(edit)} columns={','.join(cols)}", flush=True)
    print(f"UNANSWERED_MAIL_APPLIED rows={len(creates) + len(existing) - len(archive)}", flush=True)
