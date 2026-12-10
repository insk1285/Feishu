#!/usr/bin/env python3
"""Read-only aggregate audit of unlinked 2026 QQ mail from the NEW Feishu Base.

Source mail comes from Feishu QQ Mail Intake, never Google Sheets. Existing
SFDC/Project sheets are matching references only. No private addresses, subject
lines, message IDs, record IDs, or individual records are printed.

Output is deliberately counts and overlap statistics: can guide later updates
without silently attaching an email to the wrong customer or project.
"""
import collections
import datetime as dt
import json
import os
import re
import sys
import urllib.parse
from zoneinfo import ZoneInfo

from qq_mail_ingest import auth, find_table, list_all, plain_field, SMOKE_KEY, SafeError
from mail_classification_2026 import email_set, since_2026, CSS
from mail_identity_2026 import (
    build_index, decorate, load_references, mail_contact, mail_project,
    PROJECT_RE, H_RE, KST,
)

DIRECTION = ("INBOUND", "OUTBOUND")
PERSONAL_DOMAINS = {
    "gmail.com", "naver.com", "daum.net", "hanmail.net", "kakao.com",
    "outlook.com", "hotmail.com", "yahoo.com", "qq.com", "163.com",
    "icloud.com", "me.com", "live.com", "msn.com",
}


def internal_only(sender, recipients):
    addresses = set(sender) | set(recipients)
    if not addresses:
        return False
    return all(x.rsplit("@",1)[-1] == "novogene.com" or
               x.rsplit("@",1)[-1] == "novogene-amea.com"
               for x in addresses if "@" in x)


def messages(rows, idx, now):
    source = []
    keys = set()
    for record in rows:
        f = {k:plain_field(v) for k,v in (record.get("fields") or {}).items()}
        key=f.get("Mail Key","")
        if key==SMOKE_KEY:
            continue
        if not key or key in keys:
            raise SafeError("AUDIT_BAD_OR_DUPLICATE_MAIL_KEY")
        keys.add(key)
        if not since_2026(f.get("Received At")):
            continue
        source.append((f, decorate(f,idx,now)))
    return source


def unique_linked_parent(parent_id, by_message_id, relationships):
    # Refuse unknown/duplicated Message-ID and unverified parent links.
    if not parent_id:
        return None
    parents=by_message_id.get(parent_id.strip().lower(), [])
    if len(parents)!=1:
        return None
    record=relationships[parents[0]]
    if record["Review State"]=="REVIEW" or record["Relationship Status"]!="LINKED":
        return None
    if record["Project Link"]!="PROJECT_ID_EXACT":
        return None
    return record


# Only fixed, code-defined labels can reach public aggregate logs.
ROLES = {"OUTBOUND", "DATE_OR_DIRECTION_REVIEW", "CSS_AUTOMATED_NOTICE",
         "SYSTEM_REPORT", "INTERNAL_MAIL", "EXTERNAL_INBOUND_CANDIDATE",
         "SENDER_MISSING"}
CONTACT_LINKS = {"MULTIPLE_CONTACT_CANDIDATES", "EMAIL_EXACT_CONTACT",
                 "LEAD_EMAIL_CANDIDATE", "NOT_MATCHED"}
PROJECT_LINKS = {"MULTIPLE_PROJECTS_REVIEW", "PROJECT_ID_CONFLICT_REVIEW",
                 "PROJECT_ID_EXACT", "PROJECT_ID_UNMATCHED", "NO_PROJECT_ID"}
REVIEW_EVIDENCE = {"CONFLICTING_CONVERTED_LEAD_IDS",
                   "CONTACT_PROJECT_ACCOUNT_CONFLICT",
                   "QUOTE_PORTFOLIO_EXPORT_REFERENCE_REVIEW",
                   "MULTIPLE_QUOTE_OPPORTUNITY_CANDIDATES",
                   "CSS_WITHOUT_EXACT_PROJECT"}


def fixed(value, allowed):
    return value if value in allowed else "OTHER"


def aware(value):
    try:
        stamp=dt.datetime.fromisoformat(str(value or "").replace("Z","+00:00"))
        return stamp if stamp.tzinfo is not None else None
    except (TypeError, ValueError):
        return None


def external_participants(mail):
    addresses=email_set(mail.get("From"))|email_set(mail.get("To"))|email_set(mail.get("CC"))
    return {a for a in addresses if "@" in a and a.rsplit("@",1)[-1] not in
            {"novogene.com","novogene-amea.com","novogene.cn"}}


def parent_cross_evidence(child, parent_mail, parent_relation, idx):
    """Exclusive review-only result. A reply pointer alone is not identity."""
    t, p = aware(child.get("Received At")), aware(parent_mail.get("Received At"))
    if t is None or p is None or t<=p:
        return "TIME_UNVERIFIED"
    if not external_participants(child)&external_participants(parent_mail):
        return "EXTERNAL_PARTICIPANT_UNVERIFIED"
    body=(child.get("Body Excerpt") or "").upper()
    tokens=set(PROJECT_RE.findall(body))|set(H_RE.findall(body))
    if not tokens:
        return "BODY_PROJECT_ABSENT"
    target=str(parent_relation.get("Project ID") or "").strip().upper()
    if not target:
        return "PARENT_PROJECT_UNVERIFIED"
    for ident in tokens:
        refs=idx["projects"].get(ident,[]) if ident.startswith("AMEA") else idx["h_ids"].get(ident,[])
        candidates={str(x.get("project_id") or "").strip().upper() for x in refs}
        if candidates!={target}:
            return "BODY_PROJECT_CONFLICT_OR_UNKNOWN"
    return "THREE_CHECKS_REVIEW_ONLY"


def body_cross_evidence(mail, idx):
    """Review-only body evidence: every token must resolve to one project,
    then require an exact customer participant and reference consistency.
    Never treat body text (including quoted content) as an authoritative link."""
    body=(mail.get("Body Excerpt") or "").upper()
    tokens=set(PROJECT_RE.findall(body))|set(H_RE.findall(body))
    if not tokens:return "NO_BODY_TOKEN"
    targets=set()
    references=[]
    for ident in tokens:
        rows=idx["projects"].get(ident,[]) if ident.startswith("AMEA") else idx["h_ids"].get(ident,[])
        ids={str(x.get("project_id") or "").strip().upper() for x in rows}
        if len(ids)!=1 or "" in ids:return "TOKEN_UNRESOLVED_OR_AMBIGUOUS"
        targets.update(ids)
        references.extend(rows)
    if len(targets)!=1:return "MULTIPLE_PROJECTS"
    target=next(iter(targets))
    canonical=idx["projects"].get(target,[])
    if not canonical:return "CANONICAL_PROJECT_MISSING"
    # Distinct reference rows must not silently disagree on customer or account.
    identity={(str(x.get("customer_name") or "").strip().casefold(),
               str(x.get("institution") or "").strip().casefold()) for x in canonical+references}
    if len(identity)!=1:return "PROJECT_REFERENCE_CONFLICT"
    customer,institution=next(iter(identity))
    if not customer or not institution:return "PROJECT_CUSTOMER_UNVERIFIED"
    direction=mail.get("Direction")
    if direction not in DIRECTION:return "DIRECTION_UNVERIFIED"
    candidates=email_set(mail.get("From")) if direction=="INBOUND" else email_set(mail.get("To"))|email_set(mail.get("CC"))
    candidates=candidates&external_participants(mail)
    matches=[]
    for address in candidates:
        contacts=idx["contacts"].get(address,[])
        if len(contacts)!=1:continue
        contact=contacts[0]
        # No name-only or domain-only acceptance; require exact contact
        # email reference AND exact name and institution text.
        if (str(contact.get("name") or "").strip().casefold()==customer
                and str(contact.get("account") or "").strip().casefold()==institution):
            matches.append(address)
    if len(matches)!=1:return "EXACT_PARTICIPANT_UNVERIFIED"
    return "BODY_CONTACT_PROJECT_REVIEW_ONLY"


def summarize(src, idx):
    counter = collections.Counter()
    linked_by_message_id = collections.defaultdict(list)
    identity = {}
    mail_by_key = {}
    domain_accounts = collections.defaultdict(set)
    for address, contacts in idx["contacts"].items():
        domain = address.rsplit("@",1)[-1] if "@" in address else ""
        if domain and domain not in PERSONAL_DOMAINS:
            for contact in contacts:
                if contact.get("account"):
                    domain_accounts[domain].add(contact["account"])
    for mail, relation in src:
        key = mail["Mail Key"]
        identity[key] = relation
        mail_by_key[key] = mail
        mid = mail.get("Message ID", "").strip().lower()
        if mid:
            linked_by_message_id[mid].append(key)
    for mail, relation in src:
        state=relation["Relationship Status"]
        direction=mail.get("Direction","")
        sender=email_set(mail.get("From"))
        recipients=email_set(mail.get("To"))|email_set(mail.get("CC"))
        css = CSS in sender and direction=="INBOUND"
        category=relation["Primary Category"]
        counter["TOTAL_2026"]+=1
        counter["STATE_"+state]+=1
        counter["DIRECTION_"+direction]+=1
        counter["CATEGORY_"+category]+=1
        if state in ("REVIEW", "UNMATCHED"):
            counter[state+"_ROLE_"+fixed(relation.get("Mail Role"), ROLES)]+=1
        if state=="REVIEW":
            counter["REVIEW_CONTACT_"+fixed(relation.get("Contact Link"), CONTACT_LINKS)]+=1
            counter["REVIEW_PROJECT_"+fixed(relation.get("Project Link"), PROJECT_LINKS)]+=1
            reasons=set(str(relation.get("Evidence") or "").split(", ")) & REVIEW_EVIDENCE
            for reason in reasons:
                counter["REVIEW_REASON_"+reason]+=1
            if not reasons:
                counter["REVIEW_REASON_NO_EXPLICIT_EVIDENCE_CODE"]+=1
            if relation.get("Project Link")=="PROJECT_ID_EXACT":
                counter["REVIEW_EXACT_PROJECT_TOTAL"]+=1
                counter["REVIEW_EXACT_PROJECT_CONTACT_"+fixed(relation.get("Contact Link"), CONTACT_LINKS)]+=1
                # Exclusive precedence for workload triage, not cause exclusivity.
                priority=next((x for x in (
                    "CONTACT_PROJECT_ACCOUNT_CONFLICT",
                    "CONFLICTING_CONVERTED_LEAD_IDS",
                    "QUOTE_PORTFOLIO_EXPORT_REFERENCE_REVIEW",
                    "MULTIPLE_QUOTE_OPPORTUNITY_CANDIDATES") if x in reasons),
                    "CONTACT_CANDIDATE_REVIEW" if relation.get("Contact Link") in
                    ("LEAD_EMAIL_CANDIDATE","MULTIPLE_CONTACT_CANDIDATES")
                    else "OTHER_REVIEW")
                counter["REVIEW_EXACT_PROJECT_TRIAGE_"+priority]+=1
        if state!="UNMATCHED":
            continue
        one_body=False
        counter["UNMATCHED_CATEGORY_"+category]+=1
        counter["UNMATCHED_DIRECTION_"+direction]+=1
        if css:
            counter["UNMATCHED_CSS"]+=1
        elif category=="SYSTEM_REPORT":
            counter["UNMATCHED_SYSTEM_REPORT"]+=1
        elif internal_only(sender,recipients):
            counter["UNMATCHED_INTERNAL_ONLY"]+=1
        else:
            counter["UNMATCHED_EXTERNAL_OTHER"]+=1
        if not mail.get("Subject"):
            counter["UNMATCHED_EMPTY_SUBJECT"]+=1
        if not mail.get("Body Excerpt"):
            counter["UNMATCHED_EMPTY_BODY_EXCERPT"]+=1
        primary_correspondents = (sender-{CSS}) if direction=="INBOUND" else recipients
        known = [x for x in primary_correspondents if idx["contacts"].get(x)]
        lead = [x for x in primary_correspondents if idx["leads"].get(x)]
        if known:
            counter["UNMATCHED_HAS_CONTACT_EMAIL_REFERENCE"]+=1
        elif lead:
            counter["UNMATCHED_HAS_LEAD_EMAIL_REFERENCE"]+=1
        else:
            counter["UNMATCHED_NO_EMAIL_REFERENCE"]+=1
        subject=(mail.get("Subject") or "").upper()
        body=(mail.get("Body Excerpt") or "").upper()
        subject_ids=set(PROJECT_RE.findall(subject))|set(H_RE.findall(subject))
        body_ids=set(PROJECT_RE.findall(body))|set(H_RE.findall(body))
        if not subject_ids:
            counter["UNMATCHED_NO_SUBJECT_PROJECT_ID"]+=1
        if body_ids and not subject_ids:
            counter["UNMATCHED_BODY_ONLY_PROJECT_CANDIDATE"]+=1
            possible=set()
            for ident in body_ids:
                for candidate in idx["projects"].get(ident,[]) if ident.startswith("AMEA") else idx["h_ids"].get(ident,[]):
                    possible.add(candidate.get("project_id"))
            if len(possible)==1:
                counter["UNMATCHED_BODY_ONLY_ONE_PROJECT_CANDIDATE"]+=1
                one_body=True
            elif len(possible)>1:
                counter["UNMATCHED_BODY_ONLY_MULTIPLE_PROJECTS"]+=1
        # A parent match is a review candidate, never an inferred identity.
        parent=unique_linked_parent(mail.get("In Reply To"),linked_by_message_id,identity)
        if parent:
            counter["UNMATCHED_EXACT_PARENT_PROJECT_CANDIDATE"]+=1
            parent_key=linked_by_message_id[mail["In Reply To"].strip().lower()][0]
            result=parent_cross_evidence(mail,mail_by_key[parent_key],parent,idx)
            counter["UNMATCHED_PARENT_CROSS_"+result]+=1
        # Unique domain account coverage is diagnostic only; generic/department
        # emails and domain synonyms are not customer identity proof.
        domains={a.rsplit("@",1)[-1] for a in primary_correspondents if "@" in a}
        candidates={tuple(domain_accounts[d]) for d in domains if len(domain_accounts[d])==1}
        if len(candidates)==1:
            counter["UNMATCHED_UNIQUE_DOMAIN_ACCOUNT_CANDIDATE"]+=1
        # Exclusive, conservative queues: strongest observed review hint first.
        # Never promote a parent/body/domain candidate to a linked identity.
        tier = ("PARENT_REVIEW" if parent else "BODY_ONE_PROJECT_REVIEW" if one_body
                else "DOMAIN_ONLY_REVIEW" if len(candidates)==1 else "NO_STRONG_HINT")
        counter["UNMATCHED_TRIAGE_"+tier]+=1
        if tier=="BODY_ONE_PROJECT_REVIEW":
            counter["UNMATCHED_BODY_CROSS_"+body_cross_evidence(mail,idx)]+=1
    return dict(sorted(counter.items()))


def main():
    if os.environ.get("FEISHU_BASE_APP_TOKEN","").strip() != "IpMkbUD0vaFqtYs93a3csXtdn1b":
        raise SafeError("AUDIT_REFUSE_OTHER_BASE")
    token,root=auth()
    tid=find_table(token,root)
    if not tid:
        raise SafeError("MAIL_INTAKE_MISSING")
    path=root+"/tables/"+urllib.parse.quote(tid,safe="")+"/records"
    records=list_all(path,token,"identity_gap_mail_read")
    references=load_references()
    idx=build_index(references)
    rows=messages(records,idx,dt.datetime.now(KST))
    metrics=summarize(rows,idx)
    print("IDENTITY_GAP_AUDIT="+json.dumps(metrics,sort_keys=True))
    print("IDENTITY_GAP_AUDIT_PASS mail_writes=0 sheet_writes=0 private_payload_logs=0")


if __name__=="__main__":
    try:
        main()
    except Exception as error:
        reason=str(error) if isinstance(error, SafeError) else type(error).__name__
        print("IDENTITY_GAP_AUDIT_FAILED:"+reason,file=sys.stderr)
        sys.exit(1)
