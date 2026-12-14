#!/usr/bin/env python3
"""'CSS Project Dashboard' + 'CSS Project Timeline' <- Canonical Mail Ledger CSS notices.

The server program that wrote these two tabs stopped on 2026-10-29, so the Feishu
Project Progress Board (built from the Dashboard rows) and Notion lost every newer
project. This job rebuilds the same rows from the CSS system notices that the mail
ledger already holds, using the rules learned from the server's own 4,829 timeline
rows:

  notice          ledger mail from the CSS system domain whose subject holds an AMEA
  stage           from the subject phrase (STAGE_RULES); current_stage = highest stage
  identity        subject piece holding the AMEA, e.g. 'Korea-<institution>-...-<customer>-AMEA..'
                  institution = 2nd '-' part, customer = part before the AMEA,
                  project_description = the piece without the AMEA

Ownership. Rows the server wrote keep every identity/sample column; only their stage
columns move, and only forward, when a newer notice exists. Rows and updates written
here carry uid / latest_uid 'ledger:<canonical_key>' and are recomputed on every run.
New rows only for my projects: an SFDC opportunity owned by MY_SALES_OWNER (Quote Portfolio
-> SFDC Email Opportunities Raw) or an AMEA in my 'Quotation Approval Auto'. The ledger also
holds CSS notices of colleagues' projects. Rows this job created for any other project are
removed again (with their timeline rows); server rows are never removed.
If the server writes again (a non-ledger row updated within SERVER_ACTIVE_HOURS) the
job writes nothing. Logs hold counts only (public repository).

Modes: plan (default, no writes) | apply.
"""
from __future__ import annotations

import collections
import datetime as dt
import os
import re
import sys
import urllib.parse

DASH = "CSS Project Dashboard"
TIMELINE = "CSS Project Timeline"
DASH_HEAD = [
    "exclude", "exclude_reason", "attention", "attention_reason", "project_id", "h_project_numbers",
    "sam_numbers", "batch_numbers", "institution", "customer_name", "service", "project_description",
    "current_stage", "progress_percent", "latest_checkpoint", "latest_action_required", "planned_samples",
    "received_samples", "qc_samples", "library_samples", "sequencing_samples", "released_samples",
    "latest_confirmed_samples", "sample_difference", "first_email_at", "sample_received_at",
    "days_since_sample_received", "latest_email_at", "days_since_update", "sla_warning_days",
    "sla_urgent_days", "sla_enabled", "email_count", "checkpoint_count", "latest_subject", "latest_uid",
    "last_dashboard_update"]
TL_HEAD = [
    "project_id", "timeline_no", "received_at", "days_from_previous", "stage", "stage_order",
    "progress_percent", "stage_changed", "checkpoint", "action_required", "sample_count", "planned_samples",
    "h_project_numbers", "sam_numbers", "batch_numbers", "institution", "service", "project_description",
    "subject", "from_email", "to", "cc", "uid", "processed_at"]
LEDGER_HEAD = [
    "canonical_key", "source_table", "source_row", "legacy_uid", "imap_folder", "imap_uid", "uidvalidity",
    "message_id", "received_at", "from_name", "from_email", "recipient_to", "cc", "reply_to", "subject",
    "attachments", "attachment_count", "amea_numbers", "h_project_numbers", "sam_numbers", "direction",
    "fetched_at_utc", "in_reply_to", "references", "migration_state", "owner_verification", "invoice_numbers"]

KST = dt.timezone(dt.timedelta(hours=9))
SYSTEM_DOMAIN = "novogene-amea.com"
OWN = "ledger:"
SERVER_ACTIVE_HOURS = 72
SLA_WARNING, SLA_URGENT = 14, 30
MAX_NEW_TIMELINE = 4000
UNIFIED_BOOK = "1Fo0Tc6PQ3Ek0-33lmegScM_z8ST-ShUYQ0K3kD4PqnI"
MY_SALES_OWNER = "Kim Taehoon"
AMEA = re.compile(r"AMEA\d{7,}(?:-\d{1,3})?", re.I)
H_NUM = re.compile(r"\bH\d{3}[A-Z]{2,4}\d{6,}\b", re.I)
SAM_NUM = re.compile(r"\bSAM\d{8,}\b", re.I)

# (stage order, progress %) exactly as the server used them
STAGES = {
    "Unclassified": (0, 0), "CSS invitation": (5, 5), "SIF requested": (10, 10), "SIF received": (20, 15),
    "SIF revision required": (25, 15), "SIF approved": (30, 20), "Sample received": (40, 30),
    "Sample QC review": (50, 40), "Sample QC issue": (55, 40), "Sample QC completed": (60, 50),
    "Library preparation": (70, 60), "Data ready": (90, 90), "Final report ready": (95, 95),
    "Statement confirmation": (97, 97), "Completed": (110, 100), "Terminated": (999, 0)}
# First match wins: longer phrases before their shorter forms.
STAGE_RULES = [
    (r"invited to (sign up|access projects)", "CSS invitation", True),
    (r"sample information form has been returned|please revise sif", "SIF revision required", True),
    (r"(submit|fill up) (your )?sample information", "SIF requested", True),
    (r"sif approved|sample information form is approv", "SIF approved", False),
    (r"sif received|submitted a sample information", "SIF received", False),
    (r"sample qc report", "Library preparation", True),
    (r"samples? received", "Sample QC review", True),
    (r"lib(rary)? prep & seq order", "Library preparation", False),
    (r"final report (&|and) statement (is )?ready|statement (is )?ready (on css|for confirmation)",
     "Statement confirmation", True),
    (r"final report (is )?ready", "Final report ready", False),
    (r"statement (is )?confirmed|invoice issued", "Completed", False),
    (r"data ready to download", "Data ready", True),
    (r"sequencing data ready|data release|data deletion|reminder to download|data storage extension",
     "Data ready", False),
    (r"\bterminat", "Terminated", True),
]
SERVICE_RULES = [
    (r"sn ?rna|single[- ]?nucle", "Single-nucleus RNA-Seq"),
    (r"sc ?rna|single[- ]?cell|\b10x\b", "Single-cell RNA-Seq"),
    (r"nanopore|\bont\b", "Nanopore"),
    (r"metabolom", "Metabolomics"),
    (r"proteom|\bdia\b|\btmt\b|olink", "Proteomics"),
    (r"metagenom|shotgun", "Metagenome"),
    (r"amplicon|\b16s\b|\b18s\b|\bits\b", "Amplicon"),
    (r"\bwgs\b|whole genome|reseq", "WGS"),
    (r"mrna|rna[- ]?seq|transcriptom|lncrna", "mRNA-Seq"),
]


def clean(v):
    return re.sub(r"\s+", " ", str(v or "").replace("​", "")).strip()


def yes(flag):
    return "Yes" if flag else "No"


def parse_at(value):
    value = clean(value)
    if not value:
        return None
    try:
        when = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=KST)


def short(when):
    return when.astimezone(KST).strftime("%Y-%m-%d %H:%M")


def classify(subject):
    """(stage, action_required) of a CSS notice subject."""
    s = clean(subject).casefold()
    flagged = "action required" in s
    for pattern, stage, action in STAGE_RULES:
        if re.search(pattern, s):
            return stage, action or flagged
    return "Unclassified", flagged


def identity(subject, amea):
    """institution, customer, description from the ' - ' piece that holds the AMEA."""
    pieces = re.split(r"\s+[-–—]\s+", clean(subject))
    seg = next((p for p in pieces if amea.casefold() in p.casefold()), "")
    if not seg:
        return None
    bits = [b.strip() for b in seg.split("-")]
    at = next((i for i, b in enumerate(bits) if amea.casefold() in b.casefold()), -1)
    if at < 2:
        return None
    institution = bits[1] if bits[0].casefold() in ("korea", "kr") else ""
    description = clean(AMEA.sub("", seg)).strip("- ")
    return institution, bits[at - 1], description


def service_of(text):
    t = clean(text).casefold()
    return next((name for pattern, name in SERVICE_RULES if re.search(pattern, t)), "Other")


def ledger_notices(rows):
    """Ledger rows (header first) -> CSS notices, one per (AMEA, subject, minute)."""
    if not rows or [clean(x) for x in rows[0][:len(LEDGER_HEAD)]] != LEDGER_HEAD:
        raise ValueError("LEDGER_SCHEMA_UNEXPECTED")
    seen, out, mentions = set(), [], collections.Counter()
    for raw in rows[1:]:
        r = dict(zip(LEDGER_HEAD, list(raw) + [""] * (len(LEDGER_HEAD) - len(raw))))
        subject = clean(r["subject"])
        ameas = sorted({a.upper() for a in AMEA.findall(subject + " " + clean(r["amea_numbers"]))})
        for a in ameas:
            mentions[a] += 1
        sender = clean(r["from_email"]).casefold()
        when = parse_at(r["received_at"])
        if not ameas or len(ameas) > 3 or when is None or not sender.endswith("@" + SYSTEM_DOMAIN):
            continue
        for a in ameas:
            if not AMEA.search(subject) or a.casefold() not in subject.casefold():
                continue
            key = (a, subject.casefold(), short(when))
            if key in seen:
                continue
            seen.add(key)
            stage, action = classify(subject)
            out.append({
                "project_id": a, "at": when, "subject": subject, "stage": stage, "action": action,
                "from_email": clean(r["from_email"]), "to": clean(r["recipient_to"]), "cc": clean(r["cc"]),
                "uid": OWN + clean(r["canonical_key"]),
                "h": sorted({x.upper() for x in H_NUM.findall(subject + " " + clean(r["h_project_numbers"]))}),
                "sam": sorted({x.upper() for x in SAM_NUM.findall(subject + " " + clean(r["sam_numbers"]))}),
                "identity": identity(subject, a)})
    out.sort(key=lambda n: (n["project_id"], n["at"]))
    return out, mentions


def records(rows, head, tab):
    if not rows or [clean(x) for x in rows[0][:len(head)]] != head:
        raise ValueError(tab.upper().replace(" ", "_") + "_SCHEMA_UNEXPECTED")
    return [dict(zip(head, [clean(x) for x in r] + [""] * (len(head) - len(r)))) for r in rows[1:]]


def server_active(dash, timeline, now):
    limit = now - dt.timedelta(hours=SERVER_ACTIVE_HOURS)
    for r, uid, at in [(r, "latest_uid", "last_dashboard_update") for r in dash] + \
                      [(r, "uid", "processed_at") for r in timeline]:
        when = parse_at(r[at])
        if not r[uid].startswith(OWN) and when and when > limit:
            return True
    return False


def my_projects(quotes, opportunities, approvals):
    """AMEAs of my SFDC opportunities or my quote approvals. None if the owner sources are empty."""
    if not quotes or not opportunities:
        return None
    owner = collections.defaultdict(set)
    for r in opportunities:
        oid = clean(r.get("Opportunity ID"))[:15]
        if oid:
            owner[oid].add(clean(r.get("Opportunity Owner")))
    mine = set()
    for q in quotes:
        amea = clean(q.get("Approved AMEA ID")).upper()
        if amea and MY_SALES_OWNER in owner.get(clean(q.get("Opportunity ID"))[:15], ()):
            mine.add(amea)
    for r in approvals:
        for v in r.values():
            mine.update(a.upper() for a in AMEA.findall(str(v)))
    return mine


def own_created(dash, timeline):
    """Projects whose dashboard row and every timeline row were written by this job."""
    tl = collections.defaultdict(list)
    for r in timeline:
        tl[r["project_id"].upper()].append(r["uid"])
    return {r["project_id"].upper() for r in dash
            if r["latest_uid"].startswith(OWN) and tl.get(r["project_id"].upper())
            and all(u.startswith(OWN) for u in tl[r["project_id"].upper()])}


def removals(dash, timeline, mine):
    """Row indexes (dashboard, timeline) of rows this job created for projects that are not mine."""
    if mine is None:
        return [], []
    drop = own_created(dash, timeline) - mine
    return ([i for i, r in enumerate(dash) if r["project_id"].upper() in drop],
            [i for i, r in enumerate(timeline) if r["project_id"].upper() in drop])


def plan(dash, timeline, notices, mentions, now, mine=None):
    """-> (row updates {index: dashboard row}, new dashboard rows, new timeline rows, stats)."""
    checkpoint = {}
    for stage in STAGES:
        texts = collections.Counter(r["checkpoint"] for r in timeline if r["stage"] == stage and r["checkpoint"])
        checkpoint[stage] = texts.most_common(1)[0][0] if texts else stage
    by_tl = collections.defaultdict(list)
    for r in timeline:
        by_tl[r["project_id"].upper()].append(r)
    by_notice = collections.defaultdict(list)
    for n in notices:
        by_notice[n["project_id"]].append(n)
    dash_at = {r["project_id"].upper(): i for i, r in enumerate(dash) if r["project_id"]}
    known_uids = {r["uid"] for r in timeline if r["uid"].startswith(OWN)}

    # New rows only for projects the server could not have seen: first notice after the
    # server's last timeline notice, or an AMEA from its newest month onward. Notices about
    # older projects (deletion reminders, access expiry) would only add finished work.
    server_at = [parse_at(r["received_at"]) for r in timeline if not r["uid"].startswith(OWN)]
    cutoff = max((x for x in server_at if x), default=None)
    newest_month = max((r["project_id"].upper()[4:10] for r in dash
                        if AMEA.fullmatch(r["project_id"]) and not r["latest_uid"].startswith(OWN)), default="")
    created = own_created(dash, timeline)
    updates, new_dash, new_tl = {}, [], []
    stats = collections.Counter()
    for pid in sorted(set(by_notice) | {k for k, i in dash_at.items() if dash[i]["latest_uid"].startswith(OWN)}):
        old_tl = sorted(by_tl.get(pid, []), key=lambda r: (parse_at(r["received_at"]) or now, r["timeline_no"]))
        last_at = max((parse_at(r["received_at"]) for r in old_tl if parse_at(r["received_at"])), default=None)
        if mine is not None and pid not in mine and (pid not in dash_at or pid in created):
            stats["skipped_not_mine"] += 1
            continue
        first_seen = min(n["at"] for n in by_notice[pid]) if by_notice.get(pid) else None
        if pid not in dash_at and (all(n["stage"] == "Unclassified" for n in by_notice[pid]) or not (
                (cutoff and first_seen and first_seen > cutoff) or (newest_month and pid[4:10] >= newest_month))):
            stats["skipped_outside_window"] += 1
            continue
        fresh = [n for n in by_notice.get(pid, []) if n["uid"] not in known_uids and (last_at is None or n["at"] > last_at)]
        if len(new_tl) + len(fresh) > MAX_NEW_TIMELINE:
            stats["deferred_projects"] += 1
            continue
        # timeline rows for the new notices
        prev_at = last_at
        prev_stage = old_tl[-1]["stage"] if old_tl else ""
        number = max((int(float(r["timeline_no"] or 0)) for r in old_tl), default=0)
        ident = collections.Counter(n["identity"] for n in by_notice.get(pid, []) if n["identity"])
        inst, cust, desc = ident.most_common(1)[0][0] if ident else ("", "", "")
        row = dash[dash_at[pid]] if pid in dash_at else None
        if row:
            inst, cust, desc = row["institution"] or inst, row["customer_name"] or cust, row["project_description"] or desc
        service = row["service"] if row and row["service"] else service_of(desc)
        hs = sorted({x for n in by_notice.get(pid, []) for x in n["h"]})
        sams = sorted({x for n in by_notice.get(pid, []) for x in n["sam"]})
        added = []
        for n in fresh:
            number += 1
            order, pct = STAGES[n["stage"]]
            added.append({
                "project_id": pid, "timeline_no": number, "received_at": n["at"].astimezone(KST).isoformat(),
                "days_from_previous": round((n["at"] - prev_at).total_seconds() / 86400, 1) if prev_at else "",
                "stage": n["stage"], "stage_order": order, "progress_percent": pct,
                "stage_changed": yes(n["stage"] != prev_stage), "checkpoint": checkpoint[n["stage"]],
                "action_required": yes(n["action"]), "sample_count": "", "planned_samples": "",
                "h_project_numbers": ", ".join(n["h"]), "sam_numbers": ", ".join(n["sam"]), "batch_numbers": "",
                "institution": inst, "service": service, "project_description": desc,
                "subject": n["subject"], "from_email": n["from_email"], "to": n["to"], "cc": n["cc"],
                "uid": n["uid"], "processed_at": now.isoformat()})
            prev_at, prev_stage = n["at"], n["stage"]
        new_tl += added

        # dashboard state from every known timeline row of the project
        events = [{"stage": r["stage"], "at": parse_at(r["received_at"]), "action": r["action_required"] == "Yes",
                   "subject": r["subject"], "uid": r["uid"]} for r in old_tl] + \
                 [{"stage": r["stage"], "at": parse_at(r["received_at"]), "action": r["action_required"] == "Yes",
                   "subject": r["subject"], "uid": r["uid"]} for r in added]
        events = [e for e in events if e["at"]]
        if not events:
            continue
        reached = [e for e in events if e["stage"] != "Unclassified"]
        top = max(reached, key=lambda e: STAGES.get(e["stage"], (0, 0))[0])["stage"] if reached else "Unclassified"
        # Every ledger notice counts for the stage, also ones older than the server's last
        # row: the server filed many 'SIF Approved' mails as 'SIF received'.
        order = lambda st: STAGES.get(st, (0, 0))[0]  # noqa: E731
        heard = max((n["stage"] for n in by_notice.get(pid, []) if n["stage"] != "Unclassified"),
                    key=order, default="Unclassified")
        if order(heard) > order(top):
            top = heard
        last = events[-1]
        days = round((now - last["at"]).total_seconds() / 86400, 1)
        received = [e["at"] for e in events if e["stage"] in ("Sample received", "Sample QC review")]
        if row and not row["latest_uid"].startswith(OWN):
            if not added and order(heard) <= order(row["current_stage"]):
                continue  # server row, nothing newer: leave it untouched
            old_order = STAGES.get(row["current_stage"], (0, 0))[0]
            if STAGES.get(top, (0, 0))[0] < old_order:
                top = row["current_stage"]
            stats["server_rows_advanced" if top != row["current_stage"] else "server_rows_touched"] += 1
        reasons = []
        if last["action"]:
            reasons.append("Latest email requires action")
        if top == "Sample QC issue":
            reasons.append("Sample QC issue")
        if days >= SLA_WARNING and top not in ("Completed", "Terminated"):
            reasons.append("No update for " + str(int(days)) + " days")
        state = {
            "attention": yes(reasons), "attention_reason": " | ".join(reasons),
            "current_stage": top, "progress_percent": STAGES.get(top, (0, 0))[1],
            "latest_checkpoint": checkpoint.get(last["stage"], last["stage"]),
            "latest_action_required": yes(last["action"]),
            "latest_email_at": short(last["at"]), "days_since_update": days,
            "email_count": max(mentions.get(pid, 0), len(events)), "checkpoint_count": len(events),
            "latest_subject": last["subject"], "latest_uid": last["uid"] if last["uid"].startswith(OWN)
            else OWN + "carry",
            "last_dashboard_update": now.isoformat()}
        if row:
            merged = dict(row, **state)
            updates[dash_at[pid]] = merged
        else:
            first = events[0]["at"]
            merged = {k: "" for k in DASH_HEAD}
            merged.update(state, exclude="FALSE", project_id=pid, h_project_numbers=", ".join(hs),
                          sam_numbers=", ".join(sams), institution=inst, customer_name=cust, service=service,
                          project_description=desc, first_email_at=short(first),
                          sample_received_at=short(received[0]) if received else "",
                          days_since_sample_received=round((now - received[0]).total_seconds() / 86400, 1)
                          if received else "",
                          sla_warning_days=SLA_WARNING, sla_urgent_days=SLA_URGENT, sla_enabled="Yes")
            new_dash.append(merged)
            stats["months_" + pid[4:10]] += 1
    stats["cutoff_" + (cutoff.astimezone(KST).strftime("%Y%m%d") if cutoff else "none")] = 1
    stats["newest_month_" + (newest_month or "none")] = 1
    stats.update(new_projects=len(new_dash), dashboard_updates=len(updates), timeline_rows=len(new_tl))
    return updates, new_dash, new_tl, stats


# ---------------------------------------------------------------- Sheets I/O
def _io():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import incremental_sync as src
    import canonical_mail_reader as canonical
    return src, canonical


def read_tab(src, s, tab, cols):
    a1 = urllib.parse.quote(f"'{tab}'!A1:{cols}", safe="")
    return src.api(s, "GET", src.endpoint("/values/" + a1)).get("values", [])


def as_row(record, head):
    return ["" if record.get(k) is None else record.get(k) for k in head]


def main():
    mode = (sys.argv[1] if len(sys.argv) > 1 else os.environ.get("MODE", "plan")).strip().lower()
    if mode not in ("plan", "apply"):
        raise SystemExit("mode must be plan or apply")
    src, canonical = _io()
    s = src.authorize()
    now = dt.datetime.now(KST)
    dash = records(read_tab(src, s, DASH, "AK"), DASH_HEAD, DASH)
    timeline = records(read_tab(src, s, TIMELINE, "X"), TL_HEAD, TIMELINE)
    notices, mentions = ledger_notices(canonical.read_canonical_rows(s))
    if server_active(dash, timeline, now):
        print("CSS_PROJECT_LEDGER_SKIP reason=SERVER_ACTIVE writes=0")
        return 0
    def unified(tab):
        a1 = urllib.parse.quote(f"'{tab}'!A1:AZ20000", safe="")
        rows = src.api(s, "GET", f"https://sheets.googleapis.com/v4/spreadsheets/{UNIFIED_BOOK}/values/{a1}"
                       ).get("values", [])
        return [dict(zip(rows[0], r)) for r in rows[1:]] if rows else []
    approvals = read_tab(src, s, "Quotation Approval Auto", "AZ")
    mine = my_projects(unified("Quote Portfolio"), unified("SFDC Email Opportunities Raw"),
                       [dict(zip(approvals[0], r)) for r in approvals[1:]] if approvals else [])
    drop_dash, drop_tl = removals(dash, timeline, mine)
    updates, new_dash, new_tl, stats = plan(dash, timeline, notices, mentions, now,
                                            mine=mine if mine is not None else set())
    stats.update(my_projects=len(mine) if mine is not None else -1,
                 remove_rows=len(drop_dash), remove_timeline=len(drop_tl))
    newest = max((n["at"] for n in notices), default=None)
    print("CSS_PROJECT_LEDGER_PLAN mode=" + mode + " notices=" + str(len(notices)) +
          " newest_notice=" + (short(newest) if newest else "-") + " " +
          " ".join(f"{k}={v}" for k, v in sorted(stats.items())))
    quality = collections.Counter()
    for r in new_dash:
        quality["inst_" + ("ok" if r["institution"] else "blank")] += 1
        quality["cust_" + ("ok" if r["customer_name"] else "blank")] += 1
        quality["svc_" + r["service"].replace(" ", "_")] += 1
        quality["stage_" + r["current_stage"].replace(" ", "_")] += 1
    stages_of = collections.defaultdict(set)
    for r in new_tl:
        stages_of[r["project_id"]].add(r["stage"])
    for r in new_dash:
        if r["current_stage"] == "Completed":
            seen = stages_of[r["project_id"]]
            quality["completed_month_" + r["project_id"][4:10]] += 1
            quality["completed_with_" + ("data" if "Data ready" in seen else "sample" if seen & {
                "Sample QC review", "Library preparation"} else "only_" + str(len(seen)))] += 1
    print("CSS_PROJECT_LEDGER_NEW_ROWS " + " ".join(f"{k}={v}" for k, v in sorted(quality.items())))
    if mode != "apply":
        return 0
    data = [{"range": f"'{DASH}'!A{i + 2}:AK{i + 2}", "values": [as_row(r, DASH_HEAD)]}
            for i, r in sorted(updates.items())]
    for start in range(0, len(data), 200):
        src.api(s, "POST", src.endpoint("/values:batchUpdate"),
                json={"valueInputOption": "RAW", "data": data[start:start + 200]})
    for tab, head, last, rows in ((DASH, DASH_HEAD, "AK", new_dash), (TIMELINE, TL_HEAD, "X", new_tl)):
        for start in range(0, len(rows), 500):
            a1 = urllib.parse.quote(f"'{tab}'!A1:{last}1", safe="")
            src.api(s, "POST", src.endpoint(f"/values/{a1}:append?valueInputOption=RAW&insertDataOption=INSERT_ROWS"),
                    json={"values": [as_row(r, head) for r in rows[start:start + 500]]})
    if drop_dash or drop_tl:  # bottom-up, after the in-place updates and appends above
        meta = src.api(s, "GET", src.endpoint("?fields=sheets.properties(sheetId,title)"))
        ids = {x["properties"]["title"]: x["properties"]["sheetId"] for x in meta.get("sheets", [])}
        requests = [{"deleteDimension": {"range": {"sheetId": ids[tab], "dimension": "ROWS",
                                                   "startIndex": i + 1, "endIndex": i + 2}}}
                    for tab, rows in ((DASH, drop_dash), (TIMELINE, drop_tl)) for i in sorted(rows, reverse=True)]
        src.api(s, "POST", src.endpoint(":batchUpdate"), json={"requests": requests})
    after = records(read_tab(src, s, DASH, "AK"), DASH_HEAD, DASH)
    ids = collections.Counter(r["project_id"].upper() for r in after if r["project_id"])
    dup = sum(1 for v in ids.values() if v > 1)
    print(f"CSS_PROJECT_LEDGER_APPLIED dashboard_rows={len(after)} duplicates={dup} "
          f"updated={len(updates)} added={len(new_dash)} timeline_added={len(new_tl)} "
          f"removed={len(drop_dash)} timeline_removed={len(drop_tl)}")
    return 1 if dup else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # never echo response bodies or row content
        print("CSS_PROJECT_LEDGER_FAILED error=" + type(exc).__name__ +
              (" " + str(exc) if isinstance(exc, ValueError) else ""))
        sys.exit(1)
