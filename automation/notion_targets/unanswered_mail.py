"""Notion '5. 미회신 메일' <- CSS sheet 'Unanswered Emails Auto' (one row per mail).

Every unanswered inbound mail is listed, whether or not its sender is in the
candidate table. Rows are keyed by the mail's uid; a mail that leaves the sheet
list (it was answered or excluded) is archived. '답장 스킵' is the owner's tick
and is never written here. Logs carry counts only.
"""
import datetime as dt
import re
import time
import unicodedata
from collections import Counter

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
    "원문 위치": ("rich_text", "_body_cell"),
    "본문 미리보기": ("rich_text", "_preview"),
}
OWNER = {"답장 스킵": {"checkbox": {}}, "수신": {"formula": {"expression": SHORT}}}
_DISPLAY = re.compile(r"(\d{1,2})/(\d{1,2})\D+(\d{1,2}):(\d{2})")


def body_cells(ids):
    if ids[:1] != [["Mail UID"]]:
        raise N.StoreError("unexpected preview schema")
    cells = {}
    for i, row in enumerate(ids[1:], 2):
        uid = str(row[0]).lower() if row else ""
        if re.fullmatch(r"inbox:[0-9]+", uid):
            cells[uid] = "" if uid in cells else f"D{i}"
    return cells


def inline_preview(body):
    text = display_text(body)
    return text if len(text) <= 200 else text[:199].rstrip() + "…"


def attach_body_cells(session, src, rows):
    from urllib.parse import urlencode
    sheet = "1Fo0Tc6PQ3Ek0-33lmegScM_z8ST-ShUYQ0K3kD4PqnI"
    url = "https://sheets.googleapis.com/v4/spreadsheets/" + sheet
    meta = src.api(session, "GET", url + "?fields=sheets.properties(sheetId,title)")
    if not any(t["properties"].get("sheetId") == 126171000 and
               t["properties"].get("title") == "미회신 메일 보기" for t in meta["sheets"]):
        raise N.StoreError("mail cache tab mismatch")
    query = urlencode({"ranges": "'미회신 메일 보기'!D1:E10000"})
    values = src.api(session, "GET", url + "/values:batchGet?" + query)["valueRanges"][0]["values"]
    if not values or values[0] != ["메일 본문  ·  최대 1,000자", "Mail UID"] or len(values)<2:
        raise N.StoreError("mail preview schema or data unavailable")
    cells = body_cells([r[1:2] for r in values])
    for row in rows:
        uid = str(row.get("uid", "")).strip().lower()
        cell = cells.get(uid, "")
        row["_body_cell"] = cell
        row["_preview"] = inline_preview(values[int(cell[1:])-1][0]) if cell else ""
    print(f"INLINE_PREVIEWS populated={sum(bool(r['_preview']) for r in rows)} "
          f"max_chars={max((len(r['_preview']) for r in rows), default=0)}")
    print(f"MAIL_BODY_LINKS linked={sum(bool(r['_body_cell']) for r in rows)} total={len(rows)}")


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


def display_text(value):
    # Compare single-line display fields without touching identity or owner fields.
    text = unicodedata.normalize("NFC", str(value or ""))
    return " ".join(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b\ufeff]", "", text).split())


def convert(row, today):
    out = {k: str(row.get(src) or "").strip()[:1900] for k, (_, src) in COLUMNS.items() if src}
    if "_body_cell" not in row:
        out.pop("원문 위치", None)
    if "_preview" not in row:
        out.pop("본문 미리보기", None)
    for key in ("제목", "보낸 사람", "받는 사람", "프로젝트"):
        out[key] = display_text(out[key])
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
    if key in ("제목", "보낸 사람", "받는 사람", "프로젝트"):
        return display_text(a) == display_text(b)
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


def guard(rows, existing, archive):
    # The upstream sheet is cleared before refill. Never treat a partial snapshot
    # as authority to retire a large part of the destination.
    if not rows or len(rows) >= 1599 or any(not str(r.get("uid") or "").strip() for r in rows):
        raise N.StoreError("unanswered source empty, truncated or missing uid")
    if archive and (len(archive) == len(existing) or len(archive) > max(3, len(existing) // 5)):
        raise N.StoreError("unanswered archive limit exceeded")


class ReadbackMismatch(N.StoreError):
    pass


def sync(token, parent, sheet_rows, today=None, dry=False):
    today = today or dt.datetime.now(KST).date()
    notion = MailNotion(token, parent)
    if not dry:
        notion.ensure()
    existing = notion.records(TITLE) if TITLE in notion.tables() else []
    creates, updates, archive = plan(sheet_rows, existing, today)
    print(f"UNANSWERED_MAIL_PLAN source={len(sheet_rows)} notion={len(existing)} "
          f"create={len(creates)} update={len(updates)} archive={len(archive)}", flush=True)
    guard(sheet_rows, existing, archive)
    if dry:
        return
    notion.create(TITLE, creates)
    notion.update(TITLE, updates)
    notion.archive(archive)
    for attempt, delay in enumerate((0, 2, 5), 1):
        if delay:
            time.sleep(delay)
        current = notion.records(TITLE)
        new, changed, stale = plan(sheet_rows, current, today)
        if not (new or changed or stale):
            print(f"UNANSWERED_MAIL_APPLIED rows={len(current)}", flush=True)
            return
        # Public logs: fixed column names and counts only, never values or IDs.
        counts = Counter(k for _, fields in changed for k in fields)
        print(f"UNANSWERED_MAIL_DIFF attempt={attempt} create={len(new)} update={len(changed)} "
              f"archive={len(stale)} fields={dict(counts)}", flush=True)
    raise ReadbackMismatch("unanswered mail readback mismatch")
