"""Read-only Feishu evidence for the active Notion tracker. Log counts only."""
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal
import json
import os
import re

from ongoing_plan import ACTIVE, _cell
from ongoing_forecast import read_forecast
import contract_po_tracker as po
import jiin_crm_filtered_ingest as crm
import jiin_crm_source_audit
import po_body_multiplicity_audit as po_body
import quote_process_amount as quotes
import weekly_quote_review as review
from jiin_crm_sif_po_audit import REPLY
from mail_classification_2026 import KST, since_2026
from project_data_checks import AMEA_RE, COVERAGE, CURRENT
from qq_mail_ingest import SMOKE_KEY, TABLE as OWNER_MAIL
from sales_home_links import API, pages

READY = re.compile(r"\bcontract\s+(?:is\s+)?ready\b", re.I)
ORDER = po_body.PO_TOKEN.pattern
UPLOADED = re.compile(
    rf"{ORDER}\s+(?:file\s+)?(?:(?:has\s+been|was|is)\s+)?(?:successfully\s+)?uploaded\b"
    rf"|\b(?:has|have)\s+(?:successfully\s+)?uploaded\s+(?:(?:a|the|your)\s+)?{ORDER}"
    rf"|{ORDER}\s+upload\s+(?:completed|successful|succeeded)\b", re.I)
UPLOAD_NOTICE = re.compile(rf"{ORDER}\s+upload\s+(?:notification|notice)\b", re.I)
NEW_ORDER = re.compile(rf"\bnew[\s:：-]+(?:electronic\s+)?{ORDER}", re.I)
ORDER_ACTION = re.compile(
    rf"\b(?:need|send|submit|provide|create|awaiting|waiting\s+for|require|upload)\s+(?:a\s+)?new\s+{ORDER}"
    rf"|{ORDER}\s+(?:is\s+)?(?:needed|required|missing|not\s+uploaded|has\s+not\s+been\s+uploaded)\b",
    re.I)
RECEIVED = re.compile(ORDER + r"\s+(?:(?:has\s+been|was|is)\s+)?(?:successfully\s+)?received\b", re.I)
UNCERTAIN = re.compile(
    r"[?？]|\b(?:not|no|never|yet|if|when|please|kindly|request\w*|remind\w*|pending|"
    r"awaiting|missing|needed|required|cancell?ed|failed|failure|rejected|void|draft|"
    r"reschedule\w*|planned|expected|will|should|can|could|whether|unsuccessful\w*|"
    r"would|might|must|without|unless|until|once|unsent|false)\b", re.I)
PICKUP = re.compile(r"\bsample\s+pick[- ]?up(?:\s+date)?\s*[:：]\s*(\d{4}-\d\d-\d\d)\b", re.I)
DIRECT_PRICE = {
    quotes.HEADER_EVIDENCE: "QQ_QUOTATION_HEADER_VERIFIED",
    quotes.HEADER_UPLOAD_EVIDENCE: quotes.HEADER_UPLOAD_ACTIVE,
}


def quote_prices(rows, projects, now):
    """Use the owner-checked latest header amount in USD, never the rounded K USD column."""
    latest = defaultdict(list)
    ids = Counter()
    qids = Counter()
    for row in rows:
        if _cell(row, review.VERSION_FIELD) != review.LATEST:
            continue
        key = _cell(row, review.AMEA_FIELD)
        latest[key].append(row)
        ids[quotes.sf15(_cell(row, "SFDC Record ID"))] += 1
        qids[quotes.quote_id(_cell(row, "Quote Name"))] += 1

    prices, counts = {}, Counter()
    for key, project in projects.items():
        if len(latest[key]) != 1:
            counts["missing_or_ambiguous"] += 1
            continue
        row = latest[key][0]
        sid = quotes.sf15(_cell(row, "SFDC Record ID"))
        qid = quotes.quote_id(_cell(row, "Quote Name"))
        if (not sid or not qid or ids[sid] != 1 or qids[qid] != 1
                or _cell(row, "Source Key") != "QUOTE_REVIEW:" + sid):
            counts["identity"] += 1
            continue
        if (_cell(row, "Approved AND Active") != "YES" or _cell(row, "SFDC IsActive") != "1"
                or _cell(row, "Quote Status") != "ACTIVE" or review.checkbox(row.get(review.CHECKBOX))
                or _cell(row, "합산 상태") != review.INCLUDED):
            counts["inactive_or_excluded"] += 1
            continue
        source = DIRECT_PRICE.get(_cell(row, "금액 근거"))
        if not source or _cell(row, "Active Evidence Source") != source:
            counts["no_direct_price"] += 1
            continue
        stamp = _cell(row, "Active Evidence KST")
        approved = quotes.approval_stamp(_cell(row, "Approval KST"))
        if not quotes.source_fresh(stamp, now) or not approved or quotes.approval_stamp(stamp) < approved:
            counts["stale"] += 1
            continue
        name = _cell(project, "Quote Full Name")
        if (_cell(project, "Quote Match State") == "SFDC_EXACT_VERIFIED"
                and name not in {_cell(row, "Quote Name"), _cell(row, review.REPORT_NAME_FIELD)}):
            counts["different_quote"] += 1
            continue
        raw = re.fullmatch(r"USD (\d+(?:\.\d+)?)", _cell(row, "참고 견적 USD"))
        price = Decimal(raw[1]) if raw else None
        if not price or price > 10**12 or Decimal(str(float(price))) != price:
            counts["invalid_usd"] += 1
            continue
        prices[key] = float(price)
    print("ONGOING_QUOTE", f"verified={len(prices)}", *[f"{k}={v}" for k, v in sorted(counts.items())])
    return prices


def po_notice(subject, body, key):
    """Classify system events. Upload notices are independent of customer receipt."""
    if not po_body.PO_TOKEN.search(subject) and not po_body.PO_TOKEN.search(body):
        return None
    if {item.upper() for item in po.AMEA.findall(body)} - {key}:
        return "ambiguous"
    if re.search(r"(?i)(?:original message|wrote:|\bfrom:|\bsubject:|>)", body):
        return "quoted"
    if po_body.NEGATED.search(subject) or po_body.NEGATED.search(body):
        return "missing"
    combined = subject + " " + body
    if re.search(r"\b(?:reject\w*|declined|failed|cancell?ed|revoked)\b", subject, re.I):
        return "rejected"
    if re.search(r"\b(?:remind\w*|overdue|missing|outstanding|follow.up)\b", subject, re.I):
        return "reminder"
    if ORDER_ACTION.search(combined):
        return "request"
    # "Contract No." is an identifier label rather than a negation.
    title = re.sub(r"\b(?:contract|project|quotation|po)\s+no[.:：]", "", subject, flags=re.I)
    if not UNCERTAIN.search(title):
        if UPLOADED.search(subject) or UPLOAD_NOTICE.search(subject):
            return "uploaded"
        # The CRM sends a new-order notification on registration. A request
        # to review the existing order may appear in the same message.
        if NEW_ORDER.search(subject):
            return "new_po"
        for sentence in re.split(r"(?<=[.!?。？])\s+", body):
            if UPLOADED.search(sentence) and not UNCERTAIN.search(sentence) and len(body) < po_body.CUT:
                return "uploaded"
    if re.search(r"\b(?:signed|executed|e-signed)\b", subject, re.I) and not UNCERTAIN.search(subject):
        return "signed_notice"
    if re.search(r"\b(?:sign|signature|signing)\b", subject, re.I):
        return "signature_request"
    if re.search(r"\b(?:verify|verification|review|audit|approve|approval|check|confirm)\b", subject, re.I):
        return "review"
    if re.search(r"\bupload\w*\b", combined, re.I):
        return "upload_mention"
    if po_body.REQUEST.search(combined):
        return "request"
    return "other"


def notice_category(subject):
    """Group CRM titles without logging customer-specific subject text."""
    if re.search(r"\bremind\w*\b", subject, re.I):
        return "payment_reminder" if re.search(r"\bpayment\b", subject, re.I) else "reminder"
    if NEW_ORDER.search(subject):
        return "new_order"
    if re.search(r"\bnew\b", subject, re.I):
        return "new_event"
    return "other_event"


def report_po(events, starts):
    """Aggregate original system notice types, including repeats and latest by project."""
    messages = Counter()
    projects = defaultdict(set)
    latest = Counter()
    for key, notices in events.items():
        if key not in starts:
            continue
        eligible = [(at, kind) for at, kind in notices if at >= starts[key]]
        if not eligible:
            continue
        for _, kind in eligible:
            messages[kind] += 1
            projects[kind].add(key)
        last = max(at for at, _ in eligible)
        kinds = {kind for at, kind in eligible if at == last}
        latest[next(iter(kinds)) if len(kinds) == 1 else "conflict"] += 1
    print(f"ONGOING_PO_TOTAL messages={sum(messages.values())} projects={sum(latest.values())}")
    for kind in sorted(messages.keys() | latest.keys()):
        print(f"ONGOING_PO_TYPE kind={kind} messages={messages[kind]} projects={len(projects[kind])} latest={latest[kind]}")


def mail_facts(owner, jiin, projects, now):
    """Original owner Contract Ready establishes scope. Jiin provides PO evidence only."""
    starts, receipts, notices, pickups = {}, defaultdict(list), defaultdict(list), defaultdict(set)
    titles = defaultdict(list)
    signals = defaultdict(Counter)
    counts = Counter()
    for rows, shared in ((owner, False), (jiin, True)):
        for row in rows:
            subject = _cell(row, "Subject")
            key = po.unique_project(subject)
            if (key not in projects or _cell(row, "Mail Key") in ("", SMOKE_KEY)
                    or _cell(row, "Direction") != "INBOUND" or REPLY.match(subject)
                    or _cell(row, "In Reply To") or not since_2026(_cell(row, "Received At"))):
                continue
            when = po.parse_time(_cell(row, "Received At"))
            if not when or when > now:
                continue
            if shared:
                if (_cell(row, "Source Account") != crm.ACCOUNT or _cell(row, "Source Filter") != "EXACT_FROM_CRM"
                        or not crm.source_sender(_cell(row, "From"))):
                    continue
                counts["jiin_matched"] += 1
            elif _cell(row, "Source Account") == crm.ACCOUNT or not po.exact_sender(row, po.CSS):
                continue
            body = _cell(row, "Body Excerpt") if shared else ""
            if shared:
                kind = po_notice(subject, body, key)
                if kind:
                    notices[key].append((when, kind))
                    category = notice_category(subject)
                    titles[key].append((when, category))
                    signals[category][kind] += 1
                    for label in ("new", "task", "contract", "application", "submission", "file", "document",
                                  "message", "action", "receive", "sales", "project", "customer", "information",
                                  "record", "request", "no", "please", "need", "system", "required", "approval",
                                  "assign", "dispatch", "generate", "finish", "invoice", "change", "result",
                                  "status", "arriv", "return", "e-mail", "mail", "to-do", "delivery"):
                        if re.search(r"\b" + label + r"\w*\b", subject, re.I):
                            signals[category]["title_" + label] += 1
                    for label in ("sign", "submit", "approve", "review", "click", "received", "send", "attach",
                                  "collect", "provide", "create", "check", "verify", "confirm", "pending",
                                  "download", "complete", "view", "available", "new", "process", "upload"):
                        if re.search(r"\b" + label + r"\w*\b", body, re.I):
                            signals[category]["body_" + label] += 1
            if po_body.PO_TOKEN.search(subject):
                counts["jiin_po" if shared else "owner_po"] += 1
            if UNCERTAIN.search(subject):
                continue
            if not shared and READY.search(subject) and not po.CONTRACT_NEGATIVE.search(subject):
                starts[key] = min(starts.get(key, when), when)
            if RECEIVED.search(subject):
                receipts[key].append(when)
            if not shared:
                for value in PICKUP.findall(subject):
                    try:
                        pickups[key].add(date.fromisoformat(value))
                    except ValueError:
                        continue

    result = {}
    for key, start in starts.items():
        day = start.astimezone(KST).date()
        fields = {"시작": day.isoformat()}
        received = [at for at in receipts[key] if at >= start]
        if received:
            fields["PO received"] = min(received).astimezone(KST).date().isoformat()
        if any(at >= start and kind in {"uploaded", "new_po"} for at, kind in notices[key]):
            fields["PO sent"] = True
        if len(pickups[key]) == 1 and min(pickups[key]) >= day:
            fields["Sample Pickup"] = min(pickups[key]).isoformat()
        result[key] = fields
    report_po(titles, starts)
    for category, totals in sorted(signals.items()):
        print("ONGOING_PO_SIGNALS", category, *[f"{k}={v}" for k, v in sorted(totals.items())])
    print("ONGOING_MAIL", f"contracts={len(starts)}", f"jiin_matched={counts['jiin_matched']}",
          f"jiin_po={counts['jiin_po']}", f"owner_po={counts['owner_po']}")
    return result


def read_evidence(token, board):
    projects = {_cell(row, "AMEA"): row for row in board
                if _cell(row, "Workflow Lane") == ACTIVE and _cell(row, COVERAGE) == CURRENT
                and AMEA_RE.fullmatch(_cell(row, "AMEA")) and _cell(row, "PM Data Check") != "CONFLICT"}
    if not projects:
        return {}
    tables = list(pages(API + "/tables", token))

    def records(name, columns, condition=None):
        path = po.find_source(token, API, tables, name)
        query = {"page_size": 500, "field_names": json.dumps(columns, ensure_ascii=False)}
        if condition:
            query["filter"] = condition
        return pages(path + "/records", token, query)

    mail = ["Mail Key", "Received At", "Direction", "From", "Subject", "In Reply To"]
    shared = list(records(crm.TABLE, mail + ["Source Account", "Source Filter", "Body Excerpt"]))
    total = jiin_crm_source_audit.summarize(shared)
    print(f"ONGOING_JIIN verified_rows={total}", flush=True)
    now = datetime.now(KST)
    # Limit the large QQ inbox to subjects containing a candidate project number.
    # The full, case-insensitive AMEA match and source checks still run locally.
    numbers = sorted({key.removeprefix("AMEA").split("-")[0] for key in projects})
    terms = [f'CurrentValue.[Subject].contains("{number}")' for number in numbers]
    condition = "OR(" + ",".join(terms) + ")" if len(terms) > 1 else terms[0]
    owner = (r["fields"] for r in records(OWNER_MAIL, mail, condition if len(condition) < 2000 else None))
    evidence = mail_facts(owner, (r["fields"] for r in shared), projects, now)
    fields = ["Source Key", review.AMEA_FIELD, review.VERSION_FIELD, "SFDC Record ID", "Quote Name",
              review.REPORT_NAME_FIELD, "Approval KST", "Quote Status", "Approved AND Active",
              "SFDC IsActive", "Active Evidence Source", "Active Evidence KST", "참고 견적 USD",
              "금액 근거", review.CHECKBOX, "합산 상태"]
    prices = quote_prices((r["fields"] for r in records(review.TABLE, fields)), projects, now)
    for key, price in prices.items():
        evidence.setdefault(key, {})["USD"] = price
    url = os.environ.get("FEISHU_KR_FORECAST_URL", "").strip()
    if url:
        sif = records("Project SIF Monitor", ["Source Key", "Contract No", "AMEA"])
        for key in read_forecast(token, url, (r["fields"] for r in sif), projects):
            evidence.setdefault(key, {})["Forecast"] = True
    return evidence
