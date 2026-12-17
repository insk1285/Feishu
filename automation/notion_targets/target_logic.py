"""Pure logic: per-target mail status from the Canonical Mail Ledger + Unanswered Emails Auto.

No network, no Google/Notion imports, so it is unit-testable offline.
A target is an email address (kim@lab.org) or a whole domain (@lab.org).
"""
import datetime as dt
import re
from email.utils import getaddresses

KST = dt.timezone(dt.timedelta(hours=9))  # same default as css_mail/incremental_sync.py
MAIL_STATUS = {"first_inquiry": "최초 문의", "never_sent": "보낸 적 없음", "sent": "보낸 적 있음", "reply_needed": "답장 필요",
               "stale_received": "오래된 수신"}
# Their last mail is only a reply to do within this window (same as unanswered_auto's
# action_unanswered_max_age_days). Older ones are usually closing "thank you" mails.
REPLY_WINDOW_DAYS = 30
# Colleagues whose customer mail is CC'd to this inbox; their replies count as ours
# (same set as css_mail/unanswered_auto.py).
DEFAULT_DELEGATES = ("jiin.yoo@novogene.com", "masiyuan8900@novogene.com")

# Canonical Mail Ledger column contract (css_mail/canonical_mail_reader.py HEAD)
LEDGER_HEAD = ["canonical_key", "source_table", "source_row", "legacy_uid", "imap_folder", "imap_uid", "uidvalidity",
               "message_id", "received_at", "from_name", "from_email", "recipient_to", "cc", "reply_to", "subject",
               "attachments", "attachment_count", "amea_numbers", "h_project_numbers", "sam_numbers", "direction",
               "fetched_at_utc", "in_reply_to", "references", "migration_state", "owner_verification", "invoice_numbers"]


AMEA = re.compile(r"\bAMEA\d{7,}(?:-\d{1,3})?\b", re.I)
# Production numbers exist only once a project runs (H-project and sample batch numbers),
# so unlike a quotation AMEA they show a real order, also for projects older than the board.
ORDER = re.compile(r"\b(?:H\d{3}[A-Z]{2,4}\d{6,}|SAM\d{8,})\b", re.I)
MAX_PROJECTS_PER_MAIL = 3   # statements/summaries that list many projects say nothing about who owns which
MAX_PEOPLE_PER_MAIL = 10    # mass mail


def amea_numbers(*values):
    return {m.upper() for v in values for m in AMEA.findall(str(v or ""))}


# 기관 이름의 첫 단어 → 지역. 196명 지역 명단과 같은 표기(경북대는 대구·경북 등).
REGION = {
    "DGIST": "대구", "POSTECH": "경북", "UNIST": "울산", "KAIST": "대전", "GIST": "광주",
    "경북대학교": "대구·경북", "경상국립대학교": "경남", "계명대학교": "대구", "국립경국대학교": "경북",
    "국립창원대학교": "경남", "대구가톨릭대학교": "대구·경북", "대구한의대학교": "경북", "영남대학교": "경북",
    "인제대학교": "경남", "한국뇌연구원": "대구", "부산대학교": "부산", "동아대학교": "부산", "울산대학교": "울산",
    "연세대학교": "서울", "이화여자대학교": "서울", "숙명여자대학교": "서울", "서강대학교": "서울",
    "서울대학교": "서울", "고려대학교": "서울", "한양대학교": "서울", "중앙대학교": "서울", "경희대학교": "서울",
    "건국대학교": "서울", "가톨릭대학교": "서울", "성균관대학교": "서울·경기", "아주대학교": "경기",
    "인하대학교": "인천", "인천대학교": "인천", "가천대학교": "경기·인천", "제주대학교": "제주",
    "충남대학교": "대전", "충북대학교": "충북", "전남대학교": "광주", "전북대학교": "전북", "강원대학교": "강원",
    "한림대학교": "강원", "동국대학교": "서울",
}
# 캠퍼스 이름이 있으면 그 지역이 우선
CAMPUS = ((r"원주|미래캠퍼스", "강원"), (r"경주|WISE", "경북"), (r"세종", "세종"), (r"ERICA|안산", "경기"),
          (r"수원|자연과학캠퍼스", "경기"))


def region_of(org):
    org = str(org or "").strip()
    head = re.split(r"[\s|(]", org)[0] if org else ""
    if head not in REGION:
        return None
    for pattern, region in CAMPUS:
        if re.search(pattern, org):
            return region
    return REGION[head]


def order_numbers(*values):
    return {m.upper() for v in values for m in ORDER.findall(str(v or ""))}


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
               "from": addresses(r["from_email"]), "rcpt": addresses(r["recipient_to"]) | addresses(r["cc"]),
               "amea": amea_numbers(r["amea_numbers"], r["subject"]),
               "orders": order_numbers(r["h_project_numbers"], r["sam_numbers"], r["subject"])}
        # A colleague's mail to a customer (delivered here via CC) is our reply too.
        if direction == "INBOUND" and (msg["from"] & delegates or (msg["from"] and all(map(colleague, msg["from"])))) \
                and any(not internal(a) for a in msg["rcpt"]):
            msg = dict(msg, direction="OUTBOUND")
        out.append(msg)
    return out


INTERNAL_DOMAINS = ("@novogene.com", "@novogene-amea.com")
SYSTEM_SENDERS = {"css@novogene-amea.com"}


def internal(addr):
    return addr.endswith(INTERNAL_DOMAINS)


def colleague(addr):
    return internal(addr) and addr not in SYSTEM_SENDERS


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

    def status(self, target, now=None):
        sent, recv = self.sent.get(target, []), self.recv.get(target, [])
        last_sent, last_recv = (sent[-1] if sent else None), (recv[-1] if recv else None)
        now = now or dt.datetime.now(dt.timezone.utc)
        if not sent:
            status = "first_inquiry" if recv else "never_sent"
        elif last_recv and last_recv > last_sent:
            recent = now - last_recv <= dt.timedelta(days=REPLY_WINDOW_DAYS)
            status = "reply_needed" if recent else "stale_received"
        else:
            status = "sent"
        return {"status": status, "sent_count": len(sent), "recv_count": len(recv),
                "last_sent_ms": to_ms(last_sent), "last_recv_ms": to_ms(last_recv),
                # they wrote to us after our first mail → 회신함
                "replied_after_send": bool(sent and last_recv and last_recv > sent[0])}


class ProjectIndex:
    """exact address → AMEA numbers of project mail exchanged with that address.

    Only exact addresses (never @domain), only the outside party of the message,
    and only mail that names at most MAX_PROJECTS_PER_MAIL projects.
    """

    def __init__(self, messages, own_addresses=()):
        own = {a.casefold() for a in own_addresses}
        own_domains = {domain_of(a) for a in own}
        self.by_address, self.orders, self.first = {}, {}, {}
        for m in messages:
            ameas = m.get("amea") or set()
            if len({a.split("-")[0] for a in ameas}) > MAX_PROJECTS_PER_MAIL:
                ameas = set()
            orders = {o for o in m.get("orders") or () if o.startswith("H")} or set(m.get("orders") or ())
            if len(orders) > MAX_PROJECTS_PER_MAIL:
                orders = set()
            if not ameas and not orders:
                continue
            people = m["rcpt"] if m["direction"] == "OUTBOUND" else m["from"]
            people = {a for a in people if a not in own and domain_of(a) not in own_domains}
            if len(people) > MAX_PEOPLE_PER_MAIL:
                continue
            for a in people:
                if ameas:
                    self.by_address.setdefault(a, set()).update(ameas)
                if orders:
                    self.orders.setdefault(a, set()).update(orders)
                    if a not in self.first or m["at"] < self.first[a]:
                        self.first[a] = m["at"]

    def order_summary(self, target):
        """→ (distinct production numbers, first such mail in ms) for an exact address."""
        ids = self.orders.get(target, set())
        h = {o for o in ids if o.startswith("H")}
        return len(h or ids), to_ms(self.first.get(target))

    def projects(self, target, project_ids):
        """project_ids: Notion AMEA → page id. A bare AMEA in mail covers all its sub-projects."""
        found = set()
        for amea in self.by_address.get(target, ()):
            if amea in project_ids:
                found.add(project_ids[amea])
            elif "-" not in amea:
                found.update(pid for key, pid in project_ids.items() if key.split("-")[0] == amea)
        return found


def customer_fields(state, current_links, found_links, auto_state=True, orders=(0, None)):
    """Add project links (never remove manual ones). A candidate with a linked project or a
    production number (H-project / SAM) in mail becomes 고객 unless 제외."""
    links = set(current_links or ()) | set(found_links)
    count, first = orders
    f = {"고객 프로젝트": sorted(links), "프로젝트 번호 수": count, "첫 프로젝트 메일": first}
    if auto_state and (found_links or count) and state not in ("고객", "제외"):
        f["상태"] = "고객"
    return f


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
         "미회신 최근 제목": unanswered["latest_subject"] if unanswered else "",
         # Days since the newest unanswered mail: what matters now, not the oldest thread.
         "미회신 최근 대기(일)": unanswered["_min_days"] if unanswered else None}
    if auto_state:  # never downgrade; never touch 후보/고객/제외
        if state in ("Target", "연락함") and mail["replied_after_send"]:
            f["상태"] = "회신함"
        elif state == "Target" and mail["sent_count"]:
            f["상태"] = "연락함"
    return f


def _same(a, b, key):
    if isinstance(a, list) or isinstance(b, list):
        return sorted(a or []) == sorted(b or [])
    if key in ("마지막 발송", "마지막 수신", "첫 프로젝트 메일"):  # Notion keeps minute precision
        return (a // 60000 if a else None) == (b // 60000 if b else None)
    if isinstance(a, (int, float)) or isinstance(b, (int, float)):
        return (a or 0) == (b or 0)
    return (a or "") == (b or "")


def skip_cleared(current, desired):
    """'답장 스킵' (a person's 'no reply needed') ends when the contact writes again
    or nothing is left unanswered."""
    if current.get("답장 스킵") is not True:
        return False
    old, new = current.get("마지막 수신"), desired.get("마지막 수신")
    if new and (new // 60000) > ((old or 0) // 60000):
        return True
    return "미회신 건수" in desired and not desired["미회신 건수"]


def changes(current, desired):
    """Only the fields that differ (so unchanged rows cost no Notion API call)."""
    return {k: v for k, v in desired.items() if not _same(current.get(k), v, k)}
