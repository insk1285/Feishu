"""Pure Feishu → On-going Projects projection. No network or record logging."""
import re
from datetime import date, datetime, timedelta, timezone
import sys
from collections import Counter, defaultdict
from pathlib import Path

from notion_store import text_of

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "feishu"))
from project_data_checks import AMEA_RE, COVERAGE, CURRENT
from project_settlement import ACTIVE, ARCHIVE, PAYMENT

STATUSES = (
    "Quot Issued", "SIF Requested", "PO received", "SIF Received", "SIF Approved", "Sample Sent", "Date release",
    "State Confirm", "Payment completed", "CSS만료",
)
SERVICES = (
    "mRNA-seq", "Olink Reveal", "PMP", "Untar Metabolomics", "PML",
    "Sample return", "Proteomics", "WGS", "WGS(PacBio)", "Iso-seq",
    "Amplicon seq", "Total RNA-seq", "small RNA-seq", "Shotgun",
    "Prepayment", "For payment", "Epigenomics", "RRBS", "WEA", "WES",
    "scRNA-seq", "Special Shipment",
)
# When the board's Service cell does not map, the quote name usually carries the
# service token (e.g. "Korea-Univ-11-PMP-6Gb-..."). First match wins.
NAME_SERVICE = (
    (r"sc\s*RNA|single[\s-]*cell|10x|Flex", "scRNA-seq"),
    (r"special\s*shipment", "Special Shipment"),
    (r"\bPMP\b", "PMP"),
    (r"shotgun", "Shotgun"),
    (r"deep\s*-?\s*DIA|\bDIA\b|\bTMT\b|proteom", "Proteomics"),
    (r"metabolom", "Untar Metabolomics"),
    (r"small\s*-?\s*RNA|smal\s*RNA", "small RNA-seq"),
    (r"total\s*-?\s*RNA", "Total RNA-seq"),
    (r"m\s*RNA\s*-?\s*seq", "mRNA-seq"),
    (r"iso\s*-?\s*seq", "Iso-seq"),
    (r"amplicon|16S", "Amplicon seq"),
    (r"pac\s*bio", "WGS(PacBio)"),
    (r"\bWGS\b|whole\s*genome", "WGS"),
    (r"\bWES\b|whole\s*exome", "WES"),
    (r"\bRRBS\b", "RRBS"),
)
LANES = {ACTIVE: "진행 중", PAYMENT: "결제 확인", ARCHIVE: "보관"}
# Prepayment of the project's own quote ('2. Prepayments' 분류), a project that draws on
# another quote's prepayment, or a board prepayment flag outside my Prepayments table.
PREPAY_LABELS = ("미입금", "미사용", "일부 사용", "사용 완료", "취소", "선결제 차감", "선결제")
# A project waits ('SIF 대기', hidden) until its SIF is submitted: a prepaid one right
# away (paid at creation, samples often late), any other one from a week after its PO
# was received. Without a PO received date it does not wait.
PREPAY_WAITING = {"미입금", "미사용", "일부 사용", "사용 완료", "선결제"}
SIF_GRACE_DAYS = 7
WAIT = "SIF 대기"
SUBMITTED = "SIF 제출"
AFTER_SIF = {"sif received", "sif revision required", "sif approved", "sample received", "samples received", "sample qc review", "sample qc issue",
             "sample qc completed", "library preparation", "data ready", "final report ready",
             "statement confirmation", "completed"}
PREFIX = "[Feishu] "


def _cell(row, key):
    return text_of(row.get(key)).strip()


def _normalize(label):
    return re.sub(r"[\s()-]+", "", label.casefold())


_SERVICE = {_normalize(label): label for label in SERVICES}
_SERVICE.update({
    "untargetedmetabolomics": "Untar Metabolomics", "wholegenomesequencing": "WGS",
    "wholeexomesequencing": "WES", "pacbiowgs": "WGS(PacBio)", "mrnasequencing": "mRNA-seq",
    "totalrnasequencing": "Total RNA-seq", "smallrnasequencing": "small RNA-seq",
    "ampliconsequencing": "Amplicon seq",
})
_STAGE = {label.casefold(): label for label in STATUSES if label != "Payment completed"}
_STAGE.update({
    "quote issued": "Quot Issued", "quotation issued": "Quot Issued",
    "purchase order received": "PO received", "sample received": "Sample Sent",
    "samples received": "Sample Sent", "sample shipped": "Sample Sent",
    "data released": "Date release", "data delivered": "Date release",
    "statement confirmed": "State Confirm", "css expired": "CSS만료",
    # Feishu stages seen on the board, mapped to the template's commercial milestones.
    # Before samples arrive the deal is at least quoted; PO mail evidence lifts it to PO received.
    "contract 생성": "Quot Issued", "contract created": "Quot Issued", "contract ready": "Quot Issued",
    "statement confirmation": "State Confirm",
})
# Lab stages mean the samples are with the lab. A bare "Sample QC" still needs the board
# to report a single stage; named lab steps (library, sequencing, ...) are enough on
# their own because any sub-project in the lab means samples were sent.
# Commercial milestones in order. The sync may move a row forward along this list
# (never back). Values outside it, such as a manual "Hold" or "CSS만료", are left alone.
PROGRESSION = ("Quot Issued", "SIF Requested", "PO received", "SIF Received", "SIF Approved", "Sample Sent", "Date release", "State Confirm", "Payment completed")
LAB_STAGES = {"sample qc", "sample qc review", "sample qc issue", "library preparation",
              "library construction", "sequencing", "data qc", "bi analysis"}


def _stage_key(stage):
    return re.sub(r"^[^\w]+", "", " ".join(stage.split())).casefold()


def _name_service(name):
    for pattern, label in NAME_SERVICE:
        if re.search(pattern, name, re.I):
            return label
    return None


def _details(row, key, lane):
    name = (_cell(row, "Quote Full Name") or _cell(row, "Project Display Name")
            or _cell(row, "Project") or key)
    fields = {"프로젝트명": name, "고객명": _cell(row, "Customer"),
              "Service": _SERVICE.get(_normalize(_cell(row, "Service"))) or _name_service(name)}
    org = _cell(row, "Institution")
    if org and not re.search(r"[,\r\n]", org) and len(org) <= 100:
        fields["소속 기관"] = org

    # A stage, invoice or progress percentage cannot establish payment.
    stage = _cell(row, "Current Stage")
    if (lane == ARCHIVE and _cell(row, "Payment Owner Scope") == "MY_VERIFIED"
            and _cell(row, "Payment State") in {"PAID_VERIFIED", "PAID_SOURCE_MATCHED"}):
        fields["진행 상태"] = "Payment completed"
    elif lane in (ACTIVE, PAYMENT):
        # The template tracks commercial milestones. Keep lab stages verbatim
        # in the progress line, and never infer release from a ready report.
        status = _STAGE.get(_stage_key(stage))
        if _stage_key(stage) in LAB_STAGES and (
                _cell(row, "PM Status Check") == "STAGE_REPORTED" or _stage_key(stage) != "sample qc"):
            status = "Sample Sent"
        if status:
            fields["진행 상태"] = status
    return {k: v for k, v in fields.items() if v}


def _progress(row, lane, previous):
    parts = [LANES[lane]]
    stage = " ".join(_cell(row, "Current Stage").split())
    if stage and stage.casefold() != "payment completed":
        parts.append(stage)
    try:
        value = float(_cell(row, "Progress %").removesuffix("%"))
    except ValueError:
        value = None
    if value is not None and 0 <= value <= 100:
        parts.append(f"{value:g}%")
    line = PREFIX + " · ".join(parts)
    # Only the first line is owned. Preserve all other text, including spacing.
    if previous.startswith(PREFIX):
        _, separator, note = previous.partition("\n")
        return line + separator + note
    return line + ("\n" + previous if previous else "")


def sif_approved(row, lane):
    return lane == ACTIVE and (_cell(row, "SIF State").upper() == "APPROVED"
                                   or _stage_key(_cell(row, "Current Stage")) == "sif approved")


def sif_submitted(row, lane):
    """SIF submitted (or approved), or the project already moved past it."""
    stage = _stage_key(_cell(row, "Current Stage"))
    return (lane != ACTIVE or _cell(row, "SIF State").upper() in ("SUBMITTED", "APPROVED")
            or stage in AFTER_SIF or stage in LAB_STAGES
            or _STAGE.get(stage) in ("Sample Sent", "Date release", "State Confirm"))


def _today():
    return datetime.now(timezone(timedelta(hours=9))).date()  # KST


def created_on(key):
    """Creation date from the AMEA number (AMEAyyyymmddNN), or None."""
    hit = re.match(r"AMEA(20\d\d)(\d\d)(\d\d)\d", key, re.I)
    try:
        return date(*map(int, hit.groups())) if hit else None
    except ValueError:
        return None


def _day(value):
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def prepayment_fields(row, key, lane, prepay, today, po_received=None):
    label = (prepay or {}).get(key) or ("선결제" if _cell(row, "Prepayment").upper() == "YES" else None)
    submitted = sif_submitted(row, lane)
    po = _day(po_received)
    late = bool(po and (today - po).days >= SIF_GRACE_DAYS)
    # Submission and later lab milestones alone do not attest approval.
    approved = sif_approved(row, lane)
    return {"Prepayment": label, SUBMITTED: submitted, "SIF Approved": approved,
            WAIT: bool(not submitted and (label in PREPAY_WAITING or late))}


def plan(board_rows, notion_rows, evidence=None, prepay=None, today=None):
    """Return new fields, (page ID, changed fields) pairs and aggregate counts."""
    stats = dict.fromkeys(("board", "active", "invalid", "conflicts", "duplicates",
                           "stale", "inactive", "paused", "unchanged", "note_limit", "protected_note"), 0)
    targets = defaultdict(list)
    for record in notion_rows:
        key = _cell(record.get("fields") or {}, "AMEA No.")
        if key:
            targets[key.upper()].append(record)

    # Count both identity claims before filtering. A contradictory row must
    # block either of its keys from being treated as an unambiguous match.
    claims = Counter()
    source = {}
    for row in board_rows:
        stats["board"] += 1
        key = _cell(row, "AMEA")
        raw = _cell(row, "Source Key")
        claims.update({key.upper(), raw.removeprefix("PROJECT:").upper()} - {""})
        if not AMEA_RE.fullmatch(key) or raw != "PROJECT:" + key:
            stats["invalid"] += 1
            continue
        source[key] = row

    creates, updates = [], []
    for key, row in source.items():
        if claims[key] != 1 or len(targets[key]) > 1:
            stats["duplicates"] += 1
            continue
        if _cell(row, COVERAGE) != CURRENT:
            stats["stale"] += 1
            continue
        if _cell(row, "PM Data Check") == "CONFLICT":
            stats["conflicts"] += 1
            continue
        lane = _cell(row, "Workflow Lane")
        if lane == ACTIVE:
            stats["active"] += 1
        elif lane not in LANES or not targets[key]:
            stats["inactive"] += 1
            continue

        record = targets[key][0] if targets[key] else None
        old = record["fields"] if record else {}
        if record:
            if not record.get("record_id") or _cell(old, "AMEA No.") != key:
                stats["invalid"] += 1
                continue
            if old.get("Sync") is not True:
                stats["paused"] += 1
                continue

        # Initialize missing details once. Never replace human selections.
        details = _details(row, key, lane)
        facts = evidence.get(key, {}) if (lane == ACTIVE and evidence) else {}
        if details.get("진행 상태") in ("Quot Issued", "SIF Requested") and (
                facts.get("PO received") or facts.get("PO sent") or old.get("PO received") or old.get("PO sent")):
            details["진행 상태"] = "PO received"
        # Preserve later milestones. Only promote early rows on explicit approval.
        if sif_approved(row, lane) and details.get("진행 상태") in (
                None, "Quot Issued", "SIF Requested", "PO received", "SIF Received"):
            details["진행 상태"] = "SIF Approved"
        changes = {k: v for k, v in details.items() if not _cell(old, k)}
        new, cur = details.get("진행 상태"), _cell(old, "진행 상태")
        if new in PROGRESSION and cur in PROGRESSION and PROGRESSION.index(new) > PROGRESSION.index(cur):
            changes["진행 상태"] = new
        if facts:
            for name in ("시작", "USD", "PO received", "Sample Pickup"):
                if name in facts and old.get(name) in (None, ""):
                    changes[name] = facts[name]
            for name in ("PO sent", "Forecast"):
                if facts.get(name) is True and old.get(name) is not True:
                    changes[name] = True
        # Machine-owned: recomputed on every run.
        po_received = changes.get("PO received") or old.get("PO received")
        for name, value in prepayment_fields(row, key, lane, prepay, today or _today(), po_received).items():
            if (old.get(name) or None) != (value or None):
                changes[name] = value
        previous = text_of(old.get("진행 상황"))
        progress = _progress(row, lane, previous)
        if record and record.get("protected_note"):
            stats["protected_note"] += 1
        elif len(progress) > 20000:  # notion_store._rt would truncate the manual note
            stats["note_limit"] += 1
        elif progress != previous:
            changes["진행 상황"] = progress
        if not record:
            creates.append({"AMEA No.": key, "Sync": True, **changes})
        elif changes:
            updates.append((record["record_id"], changes))
        else:
            stats["unchanged"] += 1

    stats.update(create=len(creates), update=len(updates))
    return creates, updates, stats
