"""Pure logic: per-target mail status from the Canonical Mail Ledger + Unanswered Emails Auto.

No network, no Google/Notion imports, so it is unit-testable offline.
A target is an email address (kim@lab.org) or a whole domain (@lab.org).
"""
import datetime as dt
import re
from email.utils import getaddresses

KST = dt.timezone(dt.timedelta(hours=9))  # same default as css_mail/incremental_sync.py
MAIL_STATUS = {"never_sent": "보낸 적 없음", "sent": "보낸 적 있음", "reply_needed": "답장 필요"}

# Canonical Mail Ledger column contract (css_mail/canonical_mail_reader.py HEAD)
LEDGER_HEAD = ["canonical_key", "source_table", "source_row", "legacy_uid", "imap_folder", "imap_uid", "uidvalidity",
               "message_id", "received_at", "from_name", "from_email", "recipient_to", "cc", "reply_to", "subject",
               "attachments", "attachment_count", "amea_numbers", "h_project_numbers", "sam_numbers", "direction",
               "fetched_at_utc", "in_reply_to", "references", "migration_state", "owner_verification", "invoice_numbers"]


def addresses(value):
    return {a.strip().casefold() for _, a in getaddresses([str(value or "")]) if "@" in a}


def domain_of(addr):
    return "@" + addr.rsplit("@", 1)[-1]


def when(value):
    try:
        parsed = dt.datetime.fromisoformat(str(value).strip())
    except (ValueError, TypeError):
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=KST)).astimezone(dt.timezone.utc)


def to_ms(d):
    return int(d.timestamp() * 1000) if d else None


def normalize_target(value):
    v = str(value or "").strip().casefold()
    if re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", v):
        return v
    if re.fullmatch(r"@?[a-z0-9\-]+(\.[a-z0-9\-]+)+", v):
        return "@" + v.lstrip("@")
    return None


# ----------------------------------------------------------------- ledger
def ledger_messages(rows, delegates=()):
    """Canonical Mail Ledger rows (header first) → unique messages.

    All source tables are used (legacy history included); duplicates are removed by
    Message-ID, else by canonical_key. Messages from `delegates` that were sent to
    external recipients count as our outbound mail (same rule as unanswered_auto.py).
    """
    if not rows or [str(x).strip() for x in rows[0]] != LEDGER_HEAD:
        raise RuntimeError("CANONICAL_SCHEMA_MISMATCH")
    delegates = {d.casefold() for d in delegates}
    out, seen = [], set()
    for row in rows[1:]:
        r = dict(zip(LEDGER_HEAD, [str(x) if x is not None else "" for x in row] + [""] * (len(LEDGER_HEAD) - len(row))))
        direction = r["direction"].strip().upper()
        if direction not in ("INBOUND", "OUTBOUND"):
            continue
        key = r["message_id"].strip().casefold() or r["canonical_key"].strip()
        if not key or key in seen:
            continue
        seen.add(key)
        at = when(r["received_at"])
        if not at:
            continue
        msg = {"direction": direction, "at": at, "subject": r["subject"],
               "from": addresses(r["from_email"]), "rcpt": addresses(r["recipient_to"]) | addresses(r["cc"])}
        if direction == "INBOUND" and msg["from"] & delegates and any(a not in delegates for a in msg["rcpt"]):
            msg = dict(msg, direction="OUTBOUND")
        out.append(msg)
    return out


class MailIndex:
    """address/@domain → sent and received message times."""

    def __init__(self, messages, own_addresses=()):
        own = {a.casefold() for a in own_addresses}
        self.sent, self.recv = {}, {}
        for m in messages:
            if m["direction"] == "OUTBOUND":
                keys = {a for a in m["rcpt"] if a not in own}
                bucket = self.sent
            else:
                keys = {a for a in m["from"] if a not in own}
                bucket = self.recv
            for k in keys | {domain_of(a) for a in keys}:
                bucket.setdefault(k, []).append(m["at"])
        for b in (self.sent, self.recv):
            for v in b.values():
                v.sort()

    def status(self, target):
        sent, recv = self.sent.get(target, []), self.recv.get(target, [])
        last_sent, last_recv = (sent[-1] if sent else None), (recv[-1] if recv else None)
        if not sent:
            status = "never_sent"
        elif last_recv and last_recv > last_sent:
            status = "reply_needed"
        else:
            status = "sent"
        return {"status": status, "sent_count": len(sent), "recv_count": len(recv),
                "last_sent_ms": to_ms(last_sent), "last_recv_ms": to_ms(last_recv),
                # they wrote to us after our first mail → 회신함
                "replied_after_send": bool(sent and last_recv and last_recv > sent[0])}


# ----------------------------------------------------------------- unanswered
def unanswered_index(rows):
    """'Unanswered Emails Auto' rows (dicts, unanswered_auto.HEADER) → address/@domain → summary."""
    idx = {}
    for r in rows:
        if str(r.get("exclude", "")).strip().upper() in ("TRUE", "YES", "1"):
            continue
        m = re.match(r"\s*(\d+)", str(r.get("waiting_days", "")))
        days = int(m.group(1)) if m else 0
        for a in addresses(r.get("from_email")):
            for k in (a, domain_of(a)):
                s = idx.setdefault(k, {"count": 0, "max_days": 0, "latest_subject": "", "_min_days": None})
                s["count"] += 1
                s["max_days"] = max(s["max_days"], days)
                if s["_min_days"] is None or days < s["_min_days"]:
                    s["_min_days"], s["latest_subject"] = days, str(r.get("subject", ""))[:200]
    return idx


# ----------------------------------------------------------------- Notion row update
def desired_fields(state, mail, unanswered, auto_state=True):
    f = {"메일 상태": MAIL_STATUS[mail["status"]], "보낸 횟수": mail["sent_count"], "받은 횟수": mail["recv_count"],
         "마지막 발송": mail["last_sent_ms"], "마지막 수신": mail["last_recv_ms"],
         "미회신 건수": unanswered["count"] if unanswered else 0,
         "미회신 최장 대기(일)": unanswered["max_days"] if unanswered else 0,
         "미회신 최근 제목": unanswered["latest_subject"] if unanswered else ""}
    if auto_state:  # never downgrade; never touch 후보/고객/제외
        if state in ("Target", "연락함") and mail["replied_after_send"]:
            f["상태"] = "회신함"
        elif state == "Target" and mail["sent_count"]:
            f["상태"] = "연락함"
    return f


def _same(a, b, key):
    if key in ("마지막 발송", "마지막 수신"):  # Notion keeps minute precision
        return (a // 60000 if a else None) == (b // 60000 if b else None)
    if isinstance(a, (int, float)) or isinstance(b, (int, float)):
        return (a or 0) == (b or 0)
    return (a or "") == (b or "")


def changes(current, desired):
    """Only the fields that differ (so unchanged rows cost no Notion API call)."""
    return {k: v for k, v in desired.items() if not _same(current.get(k), v, k)}
