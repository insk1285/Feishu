#!/usr/bin/env python3
"""Reconcile current SFDC three-report Quote PROCESS charges, without unsafe FX.

The Email Quotation report contains one row per process, not per Quotation.
The only monetary candidate is SUM(Unit Price USD * Sample Quantity) for all
distinct priced process lines in one QID. Zero-price lines are legitimate.
A duplicate exact priced process, mismatched historical quote, unverified owner,
stale snapshot, or missing source evidence is excluded. Not invoiced Revenue.
"""
import collections
import datetime as dt
import decimal
import hashlib
import json
import re
from zoneinfo import ZoneInfo

D=decimal.Decimal
KST=ZoneInfo("Asia/Seoul")
QID=re.compile(r"QID-\d{4}-\d{2}-\d{2}-[A-Za-z0-9]+",re.I)
SFID=re.compile(r"a0P[A-Za-z0-9]{12}(?:[A-Za-z0-9]{3})?")
APPROVED_SOURCE_STATES={"STAGED_NOT_PROMOTED","PRESERVED_NO_NEW_REPORT"}
MY_SALES_OWNER="Kim Taehoon"

def cell(row,key):
    return str(row.get(key) or "").strip()

def amount(text):
    value=str(text or "").replace(",","").strip()
    if not re.fullmatch(r"-?\d+(?:\.\d+)?",value):
        return None
    try:
        number=D(value)
        return number if number.is_finite() else None
    except decimal.InvalidOperation:
        return None

def quote_id(text):
    found={m.group().upper() for m in QID.finditer(str(text or ""))}
    return next(iter(found)) if len(found)==1 else None

def sf15(text):
    text=str(text or "").strip()
    return text[:15] if SFID.fullmatch(text) else None

def week_for(date_text):
    try:
        date=dt.date.fromisoformat(str(date_text)[:10])
    except ValueError:
        return None
    return (date-dt.timedelta(days=(date.weekday()-4)%7)).isoformat()

def source_fresh(stamp,now,max_hours=48):
    try:
        when=dt.datetime.strptime(str(stamp or "").replace(" KST","").strip(),
                                  "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST)
    except ValueError:
        return False
    age=(now-when).total_seconds()
    return 0<=age<=max_hours*3600

def exact_source_sha(rows):
    """Reproduce the SFDC 3-report importer digest, retaining all trailing blanks."""
    if not rows:
        return None
    keys=list(rows[0])
    matrix=[[cell(item,key) for key in keys] for item in rows]
    return hashlib.sha256(json.dumps([keys,matrix],ensure_ascii=False,
                     separators=(",",":")).encode("utf-8")).hexdigest()

def validate_source(source,now):
    """Fail closed against the authenticated QQ report ingest manifest."""
    reports=(("Quotation","SFDC Email Quotation Raw","SFDC Quotation ID"),
             ("Opportunities","SFDC Email Opportunities Raw","Opportunity ID"))
    audit=source.get("SFDC Email Ingest Audit",[])
    for entity,tab,key in reports:
        rows=source.get(tab,[])
        records=[r for r in audit if cell(r,"Entity")==entity]
        if len(records)!=1 or not rows:
            return "WITHHELD_3REPORT_SOURCE_MISSING"
        record=records[0]
        if cell(record,"State") not in APPROVED_SOURCE_STATES:
            return "WITHHELD_3REPORT_INGEST_STATUS"
        if cell(record,"Source Kind")!="QQ IMAP":
            return "WITHHELD_3REPORT_UNTRUSTED_ORIGIN"
        if not source_fresh(cell(record,"Source Received KST"),now):
            return "WITHHELD_3REPORT_STALE"
        counted=amount(cell(record,"Rows"))
        unique=amount(cell(record,"Unique IDs"))
        ids=[cell(row,key) for row in rows]
        if any(not v for v in ids) or counted!=len(rows) or unique!=len(set(ids)):
            return "WITHHELD_3REPORT_COVERAGE_MISMATCH"
        digest=cell(record,"Content SHA256")
        if not re.fullmatch(r"[a-fA-F0-9]{64}",digest):
            return "WITHHELD_3REPORT_SHA_MISSING"
        if exact_source_sha(rows).lower()!=digest.lower():
            return "WITHHELD_3REPORT_SHA_MISMATCH"
    return "SOURCE_QQ_REPORT_VERIFIED"

def process_totals(rows, allow_pending=False):
    """Build QID quotes, never summing quote-level converted totals.

    An exact duplicate priced process is a HOLD; a repeated process name with
    different pricing/quantity is valid and charged independently.
    """
    by_qid=collections.defaultdict(lambda:{"opportunities":set(),"active":set(),
                                             "ids":set(),"sum":D(0),"positive":0,
                                             "bad":set()})
    for row in rows:
        qid=cell(row,"SFDC Quotation ID").upper()
        state=by_qid[qid]
        if not QID.fullmatch(qid):
            state["bad"].add("MALFORMED_QID")
        state["opportunities"].add(cell(row,"Opportunity ID"))
        state["active"].add(cell(row,"Active").lower())
        price=amount(cell(row,"Unit Price USD"))
        qty=amount(cell(row,"Sample Quantity"))
        if price is None or qty is None or price<0 or qty<=0:
            state["bad"].add("INVALID_PROCESS_PRICE_OR_QTY")
            continue
        if price==0:
            continue
        product=cell(row,"Quotation Product ID")
        process=cell(row,"Process Name: SFDC Process ID")
        if not product or not process:
            state["bad"].add("MISSING_CHARGED_PROCESS_ID")
            continue
        identity=(product,process,price,qty)
        if identity in state["ids"]:
            state["bad"].add("EXACT_DUPLICATE_CHARGE")
            continue
        state["ids"].add(identity)
        state["sum"]+=price*qty
        state["positive"]+=1
    accepted={}
    reasons=collections.Counter()
    for qid,entry in by_qid.items():
        if len(entry["opportunities"])!=1 or "" in entry["opportunities"]:
            entry["bad"].add("AMBIGUOUS_OPPORTUNITY")
        # A separate provisional price calculation may accept a uniformly
        # missing Active flag. Mixed, contradictory or known inactive flags
        # must never enter either price series.
        pending_ok = allow_pending and entry["active"] in ({""}, {"unknown"}, {"unverified"})
        if entry["active"]!={"1"} and not pending_ok:
            entry["bad"].add("NOT_UNIQUELY_ACTIVE")
        if not entry["positive"]:
            entry["bad"].add("NO_POSITIVE_PROCESS_PRICE")
        if entry["bad"]:
            reasons.update(entry["bad"])
            continue
        accepted[qid]={"opportunity":next(iter(entry["opportunities"])),
                       "amount_usd":entry["sum"]}
    return accepted,{"unique_quote_ids":len(by_qid),
                     "candidate_quote_ids":len(accepted),
                     "held_quote_ids":len(by_qid)-len(accepted),
                     "hold_reasons":dict(reasons)}

def owner_lookup(rows):
    mapping=collections.defaultdict(set)
    for row in rows:
        oid=cell(row,"Opportunity ID")
        if oid:
            mapping[oid].add(cell(row,"Opportunity Owner"))
    return mapping

def historic_quote_map(rows):
    result=collections.defaultdict(list)
    for row in rows:
        qid=cell(row,"Quote QID").upper()
        if qid:
            result[qid].append((sf15(cell(row,"Salesforce Quote ID (18)")),
                                amount(cell(row,"Quote USD"))))
    return result

def prepare(source,now,allow_pending=False):
    guard=validate_source(source,now)
    if guard!="SOURCE_QQ_REPORT_VERIFIED":
        return {},{"source_state":guard}
    result,stats=process_totals(source["SFDC Email Quotation Raw"],allow_pending=allow_pending)
    return result,{"source_state":guard,**stats}

AMEA_ID=re.compile(r"AMEA\d{10}(?:-\d+)?",re.I)

def approval_amea(row):
    raw=cell(row,"AMEA Quotation ID")
    return raw.upper() if AMEA_ID.fullmatch(raw) else None

def approval_stamp(raw):
    try:
        text=str(raw or "").strip().replace(" KST","").replace("Z","+00:00")
        # Historical Sheet has valid KST hours stored without a leading zero.
        text=re.sub(r"^(\d{4}-\d{2}-\d{2}[ T])(\d):",r"\g<1>0\2:",text)
        when=dt.datetime.fromisoformat(text)
    except (ValueError,TypeError):
        return None
    return (when if when.tzinfo is not None else when.replace(tzinfo=KST)).astimezone(KST)

def latest_approval_partition(rows,require_amea=False):
    """Quotation ID (AMEA), never Quotation Name (QID), is the business key.

    Preserve exact suffixes. Conflicting latest timestamps or cross-business
    immutable IDs fail closed. Legacy in-memory callers without the AMEA
    column keep their existing behavior; the production writer requires it.
    """
    rows=list(rows)
    if not require_amea and not any("AMEA Quotation ID" in r for r in rows):
        return rows,[]
    groups=collections.defaultdict(list)
    sid_map={}
    qid_map={}
    for row in rows:
        a=approval_amea(row)
        sid=sf15(cell(row,"SFDC Record ID"))
        qid=quote_id(cell(row,"Quotation Name"))
        when=approval_stamp(cell(row,"Approval KST"))
        if not a or not sid or not qid or when is None:
            raise RuntimeError("AMEA_APPROVAL_ID_OR_TIMESTAMP_INVALID")
        if (sid in sid_map and sid_map[sid]!=(a,qid)) or (qid in qid_map and qid_map[qid]!=(a,sid)):
            raise RuntimeError("AMEA_APPROVAL_CROSSWALK_CONFLICT")
        sid_map[sid]=(a,qid)
        qid_map[qid]=(a,sid)
        groups[a].append((when,sid,qid,row))
    latest=[]; superseded=[]
    for a,events in groups.items():
        max_time=max(e[0] for e in events)
        top=[e for e in events if e[0]==max_time]
        if len({(e[1],e[2]) for e in top})!=1:
            raise RuntimeError("AMEA_APPROVAL_LATEST_TIMESTAMP_CONFLICT")
        # For duplicate copies of the same approval keep the original
        # canonical row; canonical evidence arrives before supplements.
        winner=top[0]
        latest.append({**winner[3],"AMEA Quotation ID":a,
                       "Approval KST":winner[0].strftime("%Y-%m-%d %H:%M:%S")})
        old={}
        for when,sid,qid,row in events:
            if sid==winner[1]:continue
            if sid not in old or when>old[sid][0]:
                old[sid]=(when,row)
        for when,row in old.values():
            superseded.append({**row,"AMEA Quotation ID":a,
                               "Approval KST":when.strftime("%Y-%m-%d %H:%M:%S")})
    return latest,superseded

HEADER_ENTITY="Quotation Header"
HEADER_TAB="SFDC Email Quotation Header Raw"
HEADER_QID="Quotation: SFDC Quotation ID"
HEADER_SFID="Quotation: ID"
HEADER_NAME="Quotation Name"
HEADER_PRICE="Exclude Tax After Discount USD"
HEADER_EVIDENCE="SOURCE_QQ_QUOTATION_HEADER_DISCOUNTED_USD"
HEADER_UPLOAD_TAB="SFDC Quotation Header Upload"
HEADER_UPLOAD_AUDIT="SFDC Quotation Header Upload Audit"
HEADER_UPLOAD_EVIDENCE="SOURCE_USER_UPLOAD_QUOTATION_HEADER_DISCOUNTED_USD"
HEADER_UPLOAD_ACTIVE="USER_UPLOAD_QUOTATION_HEADER_VERIFIED"
HEADER_UPLOAD_STAMP="Report Timestamp KST (filename)"

def verified_quote_headers(source,now):
    """An independently staged one-row-per-quote report, never process totals.

    A report must be fresh, hash-exact, unique by both version keys, and have
    a valid price and explicit Active. The existing opportunity report is
    independently verified by validate_source before owner-specific use.
    """
    # Keep the manual upload separate from the authenticated QQ manifest.
    # Its filename time is an explicitly user-supplied snapshot time, not
    # evidence of a mail delivery. Never combine rows across snapshots.
    candidates=[]
    mail_audits=[r for r in source.get("SFDC Email Ingest Audit",[]) if cell(r,"Entity")==HEADER_ENTITY]
    upload_audits=source.get(HEADER_UPLOAD_AUDIT,[])
    for origin,rows,records,time_field in (
        ("QQ IMAP",source.get(HEADER_TAB,[]),mail_audits,"Source Received KST"),
        ("USER_UPLOAD",source.get(HEADER_UPLOAD_TAB,[]),upload_audits,HEADER_UPLOAD_STAMP),
    ):
        if not rows and not records:
            continue
        if len(records)!=1:
            return None,"HEADER_CONTENT_OR_COUNT_MISMATCH"
        audit=records[0]
        received=approval_stamp(cell(audit,time_field))
        if received is None:
            return None,"HEADER_STALE_OR_UNTRUSTED"
        candidates.append((received,origin=="QQ IMAP",origin,rows,audit,time_field))
    if not candidates:
        return None,"HEADER_NOT_RECEIVED"
    received,_,origin,rows,audit,time_field=max(candidates,key=lambda x:(x[0],x[1]))
    if not rows:
        return None,"HEADER_CONTENT_OR_COUNT_MISMATCH"
    if cell(audit,"Source Kind")!=origin or not source_fresh(cell(audit,time_field),now):
        return None,"HEADER_STALE_OR_UNTRUSTED"
    if origin=="QQ IMAP":
        if cell(audit,"State") not in APPROVED_SOURCE_STATES:
            return None,"HEADER_STALE_OR_UNTRUSTED"
        unique_fields=("Unique IDs",)
    else:
        # The exact filename-derived time and original-file digest provide
        # provenance, while Content SHA256 protects all imported cells.
        stamp_in_name=re.search(r"-(\d{4}-\d{2}-\d{2})-(\d{2})-(\d{2})-(\d{2})\.xls[x]?$",cell(audit,"Source File"),re.I)
        if (cell(audit,"State")!="STAGED_USER_UPLOAD" or not stamp_in_name or
                cell(audit,"Timestamp Evidence")!="Filename only; not QQ delivery evidence" or
                not re.fullmatch(r"[a-fA-F0-9]{64}",cell(audit,"Original File SHA256")) or
                cell(audit,time_field)!=stamp_in_name[1]+" "+":".join(stamp_in_name.groups()[1:])):
            return None,"HEADER_STALE_OR_UNTRUSTED"
        unique_fields=("Unique QID","Unique SFDC Record ID")
    if validate_source(source,now)!="SOURCE_QQ_REPORT_VERIFIED":
        return None,"HEADER_OWNER_SOURCE_NOT_VERIFIED"
    if (amount(cell(audit,"Rows"))!=len(rows) or
            any(amount(cell(audit,key))!=len(rows) for key in unique_fields) or
            exact_source_sha(rows)!=cell(audit,"Content SHA256").lower()):
        return None,"HEADER_CONTENT_OR_COUNT_MISMATCH"
    sid_map={};qid_map={}
    for row in rows:
        sid=sf15(cell(row,HEADER_SFID))
        qid=cell(row,HEADER_QID).upper()
        price=amount(cell(row,HEADER_PRICE))
        name=cell(row,HEADER_NAME)
        flag=cell(row,"Active")
        if (not sid or not QID.fullmatch(qid) or sid in sid_map or qid in qid_map
                or price is None or price<0 or flag not in ("0","1") or not name):
            return None,"HEADER_SCHEMA_OR_ID_CONFLICT"
        entry={"sid":sid,"qid":qid,"name":name,"active":flag,
               "amount_usd":price,"opportunity":cell(row,"Opportunity ID"),
               "amount_evidence":HEADER_EVIDENCE if origin=="QQ IMAP" else HEADER_UPLOAD_EVIDENCE,
               "active_evidence":"QQ_QUOTATION_HEADER_VERIFIED" if origin=="QQ IMAP" else HEADER_UPLOAD_ACTIVE}
        sid_map[sid]=entry
        qid_map[qid]=entry
    return {"sid":sid_map,"qid":qid_map,
            "received":received,"origin":origin,
            "owners":owner_lookup(source.get("SFDC Email Opportunities Raw",[]))},"HEADER_VERIFIED"

def header_match(headers,approval):
    """Return verified exact match, explicit conflict, or absent.

    Never accept a row of a different QID/Record ID or a snapshot older than
    the latest approval. When the same version is found with a conflict,
    callers hold rather than silently use an older process-based price.
    """
    if headers is None:
        return None,"HEADER_UNAVAILABLE"
    sid=sf15(cell(approval,"SFDC Record ID"))
    qid=quote_id(cell(approval,"Quotation Name"))
    a=headers["sid"].get(sid);b=headers["qid"].get(qid)
    if a is None and b is None:
        return None,"HEADER_NO_MATCH"
    if a is None or b is None or a is not b:
        return None,"HEADER_ID_CONFLICT"
    when=approval_stamp(cell(approval,"Approval KST"))
    if when is None or headers["received"] is None or headers["received"]<when:
        return None,"HEADER_PRE_APPROVAL"
    if headers["owners"].get(a["opportunity"],set())!={MY_SALES_OWNER}:
        return None,"HEADER_OWNER_UNVERIFIED"
    return a,"HEADER_EXACT"

def weekly_calculations(source,now,included_sids=None,allow_pending=False):
    """Return week-level *calculated estimate* and exceptions, not booked revenue."""
    candidates,source_info=prepare(source,now,allow_pending=allow_pending)
    owners=owner_lookup(source.get("SFDC Email Opportunities Raw",[]))
    history=historic_quote_map(source.get("Quote Portfolio",[]))
    headers,header_state=verified_quote_headers(source,now)
    source_info["header_state"]=header_state
    source_info["header_origin"]=headers["origin"] if headers else "UNAVAILABLE"
    approval_rows={}
    approvals=collections.defaultdict(dict)
    issues=collections.defaultdict(collections.Counter)
    latest,_=latest_approval_partition(source.get("Quote Approval Dedup",[]))
    for row in latest:
        week=week_for(cell(row,"Approval KST"))
        if not week:
            continue
        sid=sf15(cell(row,"SFDC Record ID"))
        qid=quote_id(cell(row,"Quotation Name"))
        if not sid or not qid:
            issues[week]["invalid_approval_identifier"]+=1
            continue
        prior=approvals[week].get(sid)
        if prior and prior!=qid:
            issues[week]["conflicting_sf_id_qid"]+=1
            approvals[week][sid]=None
        else:
            approvals[week][sid]=qid
            approval_rows[(week,sid)]=row
    results={}
    for wk,seen in approvals.items():
        result={"source_state":source_info["source_state"],
                "approval_ids":len(seen),"calculated_count":0,
                "created_in_week_count":sum(
                    1 for qid in seen.values() if qid and
                    week_for(qid[4:14])==wk),
                "candidate_usd":D(0),"amount_by_sid":{},
                 "issues":collections.Counter(issues[wk]),
                "hist_parity_count":0,"without_historic_count":0}
        if source_info["source_state"]!="SOURCE_QQ_REPORT_VERIFIED":
            results[wk]=result
            continue
        qids=list(seen.values())
        if None in qids or len(set(qids))!=len(qids):
            result["issues"]["qid_sf_crosswalk_ambiguous"]+=1
            results[wk]=result
            continue
        for sid,qid in seen.items():
            if included_sids is not None and sid not in included_sids:
                result["issues"]["inactive_or_manually_excluded"]+=1
                continue
            header,header_status=header_match(headers,approval_rows[(wk,sid)])
            if header:
                if header["active"]!="1":
                    result["issues"]["header_not_active"]+=1
                    continue
                result["calculated_count"]+=1
                result["candidate_usd"]+=header["amount_usd"]
                result["amount_by_sid"][sid]=header["amount_usd"]
                continue
            if header_status not in ("HEADER_UNAVAILABLE","HEADER_NO_MATCH"):
                result["issues"][header_status.lower()]+=1
                continue
            if cell(approval_rows[(wk,sid)],"Approval Evidence")=="APPROVED_TEXT_QQ_MAIL_REPORT_PENDING":
                result["issues"]["approval_report_pending"]+=1
                continue
            quote=candidates.get(qid)
            if not quote:
                result["issues"]["no_safe_priced_quote"]+=1
                continue
            quote_owners=owners.get(quote["opportunity"],set())
            if quote_owners!={MY_SALES_OWNER}:
                result["issues"]["opportunity_owner_unverified_or_other"]+=1
                continue
            past=history.get(qid,[])
            if past:
                distinct=set(past)
                if len(distinct)!=1:
                    result["issues"]["historic_quote_conflict"]+=1
                    continue
                old_sf,old_price=next(iter(distinct))
                if old_sf!=sid or old_price is None or old_price<0:
                    result["issues"]["historic_immutable_id_or_price_mismatch"]+=1
                    continue
                new=quote["amount_usd"]
                if abs(old_price-new)>max(D("1"),new*D("0.02")):
                    result["issues"]["historic_amount_disagrees"]+=1
                    continue
                result["hist_parity_count"]+=1
            else:
                result["without_historic_count"]+=1
            result["calculated_count"]+=1
            result["candidate_usd"]+=quote["amount_usd"]
            result["amount_by_sid"][sid]=quote["amount_usd"]
        results[wk]=result
    return results,source_info
