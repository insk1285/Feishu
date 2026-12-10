#!/usr/bin/env python3
"""Reconcile confirmed QQ approval mail into transient Weekly Quote evidence.

Never overwrite the canonical Google Sheet 'Quote Approval Dedup'. All
enrichment is in memory before Feishu KPI / review calculation. Require
latest authenticated SFDC QQ 3-report, immutable Salesforce Quote ID,
one QID->Opportunity mapping and Opportunity Owner exactly Kim Taehoon.
APPROVED_TEXT does not by itself prove Active or any money amount.
"""
import collections
import datetime as dt
from zoneinfo import ZoneInfo
from quote_process_amount import sf15,quote_id,week_for,validate_source,cell,MY_SALES_OWNER,approval_amea,AMEA_ID,approval_stamp

KST=ZoneInfo("Asia/Seoul")

def stamp(raw):
    return approval_stamp(raw)

def supplement(source,now=None,window_days=21):
    now=now or dt.datetime.now(KST)
    if now.tzinfo is None:raise RuntimeError("APPROVAL_RECONCILE_TIMEZONE_REQUIRED")
    current=list(source.get("Quote Approval Dedup",[]))
    auto=source.get("Quotation Approval Auto",[])
    if not auto:
        print("QUOTE_APPROVAL_AUTO_NO_NEW_SOURCE",flush=True)
        return current,{"added":0,"reason":"AUTO_SOURCE_EMPTY"}
    verified=validate_source(source,now)=="SOURCE_QQ_REPORT_VERIFIED"
    current_sid={}
    current_qid={}
    canonical_by_sid={}
    known_ameas=set()
    for row in current:
        sid=sf15(cell(row,"SFDC Record ID"))
        qid=quote_id(cell(row,"Quotation Name"))
        if not sid or not qid:
            continue
        if sid in current_sid and current_sid[sid]!=qid:
            raise RuntimeError("APPROVAL_DEDUP_SFID_CONFLICT")
        if qid in current_qid and current_qid[qid]!=sid:
            raise RuntimeError("APPROVAL_DEDUP_QID_CONFLICT")
        current_sid[sid]=qid
        current_qid[qid]=sid
        canonical_by_sid[sid]=row
        if approval_amea(row):known_ameas.add(approval_amea(row))
    raw=collections.defaultdict(set)
    for row in source.get("SFDC Email Quotation Raw",[]):
        qid=quote_id(cell(row,"SFDC Quotation ID"))
        oid=cell(row,"Opportunity ID")
        if qid and oid:raw[qid].add(oid)
    owner=collections.defaultdict(set)
    for row in source.get("SFDC Email Opportunities Raw",[]):
        oid=cell(row,"Opportunity ID")
        if oid:owner[oid].add(cell(row,"Opportunity Owner"))
    added=0
    counts=collections.Counter()
    used_ingest=set()
    for row in sorted(auto,key=lambda r:cell(r,"approval_mail_at_kst")):
        if cell(row,"review_status")!="APPROVED" or cell(row,"approval_evidence")!="APPROVED_TEXT":
            counts["unapproved_or_unverified_mail"]+=1
            continue
        key=cell(row,"ingest_key")
        if not key or key in used_ingest:
            counts["duplicate_or_missing_ingest_key"]+=1
            continue
        used_ingest.add(key)
        when=stamp(cell(row,"approval_mail_at_kst"))
        if not when or not (dt.timedelta(0)<=now-when<=dt.timedelta(days=window_days)):
            counts["outside_recent_window"]+=1
            continue
        sid=sf15(cell(row,"salesforce_record_id"))
        qid=quote_id(cell(row,"quotation_name"))
        if not sid or not qid or not AMEA_ID.fullmatch(cell(row,"quotation_id")):
            counts["invalid_immutable_approval_id"]+=1
            continue
        if sid in current_sid or qid in current_qid:
            if (sid in current_sid and current_sid[sid]!=qid) or (
                    qid in current_qid and current_qid[qid]!=sid):
                raise RuntimeError("APPROVAL_MAIL_CONFLICTS_CANONICAL_SFID")
            old=canonical_by_sid.get(sid,{})
            before=stamp(cell(old,"Approval KST"))
            if not before or when<=before:
                counts["already_counted"]+=1
                continue
            if approval_amea(old)!=cell(row,"quotation_id").upper():
                raise RuntimeError("APPROVAL_MAIL_AMEA_CONFLICT")
            # Same immutable quote reapproved: approval timestamp changes,
            # and current price/Active is still verified separately.
        opps=raw.get(qid,set())
        known_amea=cell(row,"quotation_id").upper() in known_ameas
        report_pending=not verified or len(opps)!=1
        if report_pending:
            if not known_amea:
                counts["quote_to_opportunity_not_exact"]+=1
                continue
            counts["known_amea_reapproval_report_pending"]+=1
        elif owner.get(next(iter(opps)),set())!={MY_SALES_OWNER}:
            if known_amea:
                raise RuntimeError("APPROVAL_MAIL_KNOWN_AMEA_OWNER_CONFLICT")
            counts["not_my_verified_opportunity"]+=1
            continue
        week=week_for(when.date().isoformat())
        if not week:
            raise RuntimeError("APPROVAL_WEEK_INVALID")
        start=dt.date.fromisoformat(week)
        last=start+dt.timedelta(days=6)
        item={
            "Approval KST":when.strftime("%Y-%m-%d %H:%M:%S"),
            "AMEA Quotation ID":cell(row,"quotation_id"),
            "Quotation Name":qid,
            "SFDC Record ID":sid,
            "Approval Evidence":"APPROVED_TEXT_QQ_MAIL_REPORT_PENDING" if report_pending else "APPROVED_TEXT_QQ_MAIL",
            "Week Status":start.isoformat()+" ~ "+last.isoformat(),
            "Active":"UNVERIFIED",
            "Quote Status":"UNKNOWN",
            "Approved AND Active":"UNVERIFIED",
            "Currency":"",
            "Verified Amount kUSD":"",
        }
        current.append(item)
        canonical_by_sid[sid]=item
        current_sid[sid]=qid
        current_qid[qid]=sid
        added+=1
    stats={"added":added,"recent_approved_mail_candidates":sum(
           1 for x in auto if x.get("review_status")=="APPROVED"),
           "held":dict(counts),"canonical_rows_unchanged":len(source.get("Quote Approval Dedup",[])),
           "effective_approval_rows":len(current)}
    print("QUOTE_APPROVAL_MAIL_RECONCILED added="+str(added)+
          " existing="+str(stats["canonical_rows_unchanged"])+
          " effective="+str(stats["effective_approval_rows"])+
          " held="+str(dict(counts))+" source_sheet_writes=0",flush=True)
    return current,stats
