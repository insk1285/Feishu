#!/usr/bin/env python3
"""Per-Quote review policy: full list, strict ACTIVE gate, manual opt-out.

Feishu owns the "합산 제외" checkbox; SFDC/QQ source owns all other fields.
Do not infer active from an approval alone. Unknown is NOT included.
"""
import collections
import datetime as dt
import re

from qq_mail_ingest import SafeError, api, list_all, plain_field
from quote_process_amount import (
    sf15, quote_id, week_for, validate_source, source_fresh, KST, weekly_calculations, D,
    latest_approval_partition, approval_amea, verified_quote_headers, header_match, HEADER_EVIDENCE,
)

TABLE="Weekly Quote Review"
CHECKBOX="합산 제외"
INCLUDED="INCLUDED"
NOT_INCLUDED="NOT_INCLUDED"
VERIFIED_COUNT="검증 완료 건수"
PENDING_COUNT="검증 대기 건수"
PENDING_AMOUNT="검증 대기 금액 K USD"
TOTAL_AMOUNT="검증 대기 포함 총액 K USD"
PENDING_EVIDENCE="검증 대기 금액 근거"
STACK_FIELDS=((VERIFIED_COUNT,2),(PENDING_COUNT,2),(PENDING_AMOUNT,2),(TOTAL_AMOUNT,2),(PENDING_EVIDENCE,1))
AMEA_FIELD="Quotation ID (AMEA)"
VERSION_FIELD="승인본 상태"
LATEST="LATEST"
SUPERSEDED="SUPERSEDED"
REPORT_NAME_FIELD="Quotation Name"
VERSION_FIELDS=((AMEA_FIELD,1),(VERSION_FIELD,1),(REPORT_NAME_FIELD,1))
SCHEMA=[
    ("Quote Name",1),  # Primary column for human-friendly native grid
    ("Source Key",1),
    ("Week Start",1),
    ("Approval KST",1),
    ("SFDC Record ID",1),
    ("Quote Status",1),
    ("Approved AND Active",1),
    ("SFDC IsActive",1),
    ("Active Evidence Source",1),
    ("Active Evidence KST",1),
    ("Chart Window",1), ("기관",1), ("Opportunity",1),
    ("서비스·공정",1), ("샘플수(공정별)",1),
    ("참고 금액 K USD",2), ("참고 견적 USD",1), ("금액 근거",1),
    ("실시간 집계용 건수",2),
    *STACK_FIELDS,
    *VERSION_FIELDS,
    (CHECKBOX,7),
    ("합산 상태",1),
    ("제외 이유",1),
    ("Last Sync KST",1),
]
VIEW_SPECS=(
    ("그래프 연동 · 최근 5주 검토","Chart Window","RECENT_4_PLUS_CURRENT"),
    ("전체 Quote 목록",VERSION_FIELD,LATEST),
    ("합산 대상 Quote","합산 상태",INCLUDED),
    ("합산 제외 · 미확인","합산 상태",NOT_INCLUDED),
)


def cell(row,key):
    return str(row.get(key) or "").strip()


def checkbox(value):
    """Feishu reads checkbox as JSON bool; do not turn ambiguous text into yes."""
    if isinstance(value,bool):
        return value
    if isinstance(value,list) and len(value)==1:
        return checkbox(value[0])
    return value in ("true","TRUE","1",1)


def read_overrides(records):
    result={}
    for rec in records:
        fields=rec.get("fields") or {}
        key=plain_field(fields.get("Source Key")).strip()
        if not key:
            continue
        if key in result:
            raise SafeError("WEEKLY_REVIEW_DUPLICATE_SOURCE_KEY")
        if not key.startswith("QUOTE_REVIEW:a0P"):
            raise SafeError("WEEKLY_REVIEW_UNEXPECTED_SOURCE_KEY")
        result[key]=checkbox(fields.get(CHECKBOX))
    return result


def chart_window_weeks(source,now):
    """Mirror Weekly KPI's 4 closed Friday weeks + 1 ongoing week."""
    valid={}
    for entry in source.get("SFDC Weekly Overview",[]):
        week=cell(entry,"week_start")
        if not re.fullmatch(r"20\d{2}-\d{2}-\d{2}",week):
            continue
        try:
            date=dt.date.fromisoformat(week)
        except ValueError:
            continue
        if date.weekday()!=4:
            continue
        if week in valid:
            raise SafeError("WEEKLY_REVIEW_DUPLICATE_WEEK")
        valid[week]="IN_PROGRESS" in cell(entry,"weekly_basis").upper()
    if valid:
        closed=sorted((w for w,p in valid.items() if not p),reverse=True)[:4]
        running=sorted((w for w,p in valid.items() if p),reverse=True)[:1]
        return set(closed+running)
    # Unit fixtures without a weekly overview still get a safe 5-week scope;
    # production report weeks always follow the verified KPI overview.
    today=dt.date.fromisoformat(week_for(now.date().isoformat()))
    return {(today-dt.timedelta(days=7*n)).isoformat() for n in range(5)}


def format_quote_usd(amount):
    """At least cents, but never round a nonzero subcent amount to zero."""
    if amount is None:
        return "NO_VALUE"
    cents=amount.quantize(D("0.01"))
    return "USD "+(format(cents,"f") if amount==cents
                    else format(amount.normalize(),"f"))


def quote_k_usd(amount):
    """Same decimal quantization as the Weekly KPI; avoid binary float ties."""
    return float((amount/D(1000)).quantize(D("0.0001"))) if amount is not None else None


def quote_detail(rows):
    """Use the latest authenticated QQ Report for decision context only."""
    if not rows:
        return {"기관":"","Opportunity":"","서비스·공정":"",
                "샘플수(공정별)":""}
    account={cell(r,"Account Name: Account Name") for r in rows}
    opportunity={cell(r,"Opportunity Name: Opportunity Name") for r in rows}
    services=sorted({cell(r,"Quote Process Name") or
                     cell(r,"Quotation Process Name") for r in rows} - {""})
    quantity=sorted({cell(r,"Sample Quantity") for r in rows} - {""})
    return {
        "기관":next(iter(account)) if len(account)==1 else "원본 불일치·검토",
        "Opportunity":next(iter(opportunity)) if len(opportunity)==1 else "원본 불일치·검토",
        "서비스·공정":" / ".join(services),
        "샘플수(공정별)":" / ".join(quantity),
    }


def review_rows(source,overrides=None,now=None):
    """Review ALL approvals using authenticated, timely SFDC Quote Active proof.

    Preferred: 17:00 authenticated QQ Quotation report with process-row Active
    uniformly 1 or 0 for an exact immutable QID.
    Fallback: timely direct Salesforce Quote Export with independently matched
    Quote Status. A stale October export must NEVER turn a November unknown
    quote into 0/Inactive. Manual exclusions always take precedence.
    """
    overrides=overrides or {}
    now=now or dt.datetime.now(KST)
    approval, superseded=latest_approval_partition(source.get("Quote Approval Dedup",[]))
    headers,header_state=verified_quote_headers(source,now)
    state=validate_source(source,now)
    verified_mail=state=="SOURCE_QQ_REPORT_VERIFIED"
    source_stamps=[cell(r,"Source Received KST")
                   for r in source.get("SFDC Email Ingest Audit",[])
                   if cell(r,"Entity")=="Quotation"]
    receipt=source_stamps[0] if len(source_stamps)==1 else ""
    raw_states=collections.defaultdict(set)
    detail_by_qid=collections.defaultdict(list)
    if verified_mail:
        for row in source["SFDC Email Quotation Raw"]:
            qid=quote_id(cell(row,"SFDC Quotation ID"))
            if qid:
                raw_states[qid].add(cell(row,"Active").lower())
                detail_by_qid[qid].append(row)
    amounts_by_week,amount_info=weekly_calculations(source,now)
    amount_by_sid={sid:amount
                   for week in amounts_by_week.values()
                   for sid,amount in week["amount_by_sid"].items()}
    if amount_info["source_state"]!="SOURCE_QQ_REPORT_VERIFIED":
        amount_by_sid={}
    # The existing verified price is unchanged. Separately price candidates
    # with missing Active only when the same authenticated process/owner/
    # historic identity checks pass. Missing report amounts remain null.
    provisional={}
    if verified_mail:
        provisional_weeks,provisional_info=weekly_calculations(source,now,allow_pending=True)
        if provisional_info["source_state"]=="SOURCE_QQ_REPORT_VERIFIED":
            provisional={sid:money for week in provisional_weeks.values()
                         for sid,money in week["amount_by_sid"].items()}
    shown_weeks=chart_window_weeks(source,now)
    exported={}
    for row in source.get("SFDC Quote Export",[]):
        sid=sf15(cell(row,"Salesforce Record ID"))
        if not sid:
            raise SafeError("WEEKLY_REVIEW_INVALID_EXPORT_ID")
        if sid in exported:
            raise SafeError("WEEKLY_REVIEW_DUPLICATE_EXPORT_ID")
        exported[sid]=row
    output={}
    for row in approval:
        sid=sf15(cell(row,"SFDC Record ID"))
        week=week_for(cell(row,"Approval KST"))
        if not sid or not sid.startswith("a0P") or not week:
            raise SafeError("WEEKLY_REVIEW_INVALID_APPROVAL_ID_OR_WEEK")
        key="QUOTE_REVIEW:"+sid
        if key in output:
            raise SafeError("WEEKLY_REVIEW_DUPLICATE_APPROVAL_ID")
        qid=quote_id(cell(row,"Quotation Name"))
        # An unparseable QID remains visible, but cannot prove Active.
        # Never infer its identity or delete the approved-list entry.
        raw_flag=raw_states.get(qid,set()) if verified_mail and qid else set()
        evidence_source=""
        evidence_when=""
        if verified_mail:
            # An ambiguous/missing QID or contradictory Active rows is NO_VALUE.
            flag=next(iter(raw_flag)) if len(raw_flag)==1 else ""
            flag=flag if flag in ("0","1") else ""
            if flag:
                evidence_source="QQ_3REPORT_VERIFIED"
                evidence_when=receipt
        else:
            old=exported.get(sid,{})
            flag=cell(old,"IsActive").lower()
            fresh=source_fresh(cell(old,"Exported At KST"),now)
            status=cell(row,"Quote Status").upper()
            approved=cell(row,"Approved AND Active").upper()
            # Missing/inconsistent historical snapshot cannot prove Active.
            consistent=(flag=="1" and status=="ACTIVE" and approved=="YES") or (
                        flag=="0" and status=="INACTIVE" and approved=="NO")
            flag=flag if fresh and consistent else ""
            if flag:
                evidence_source="FRESH_SFDC_EXPORT"
                evidence_when=cell(old,"Exported At KST")
        header,header_status=header_match(headers,row)
        if header:
            flag=header["active"]
            evidence_source=header["active_evidence"]
            evidence_when=headers["received"].strftime("%Y-%m-%d %H:%M:%S KST")
        elif (header_status not in ("HEADER_UNAVAILABLE","HEADER_NO_MATCH") or
              cell(row,"Approval Evidence")=="APPROVED_TEXT_QQ_MAIL_REPORT_PENDING"):
            flag=evidence_source=evidence_when=""
        status="ACTIVE" if flag=="1" else "INACTIVE" if flag=="0" else "UNKNOWN"
        approved="YES" if flag=="1" else "NO" if flag=="0" else "UNVERIFIED"
        manual=bool(overrides.get(key,False))
        if manual:
            reason="MANUAL_EXCLUDED"
        elif flag=="0":
            reason="NOT_ACTIVE"
        elif flag=="1":
            reason=""
        else:
            reason="ACTIVE_NOT_VERIFIED"
        detail=quote_detail(detail_by_qid.get(qid,[])) if verified_mail else quote_detail([])
        amount=amount_by_sid.get(sid) if flag=="1" else None
        pending_amount=provisional.get(sid) if (not flag and header_status in ("HEADER_UNAVAILABLE","HEADER_NO_MATCH") and cell(row,"Approval Evidence")!="APPROVED_TEXT_QQ_MAIL_REPORT_PENDING") else None
        combined=amount if flag=="1" else pending_amount if not flag else None
        output[key]={
            "Source Key":key,
            "Week Start":week,
            "Approval KST":cell(row,"Approval KST"),
            "Quote Name":cell(row,"Quotation Name"),
            REPORT_NAME_FIELD:header["name"] if header else "",
            AMEA_FIELD:approval_amea(row) or "",
            VERSION_FIELD:LATEST,
            "SFDC Record ID":sid,
            "Quote Status":status,
            "Approved AND Active":approved,
            "SFDC IsActive":flag or "UNVERIFIED",
            "Active Evidence Source":evidence_source or "NO_VALUE",
            "Active Evidence KST":evidence_when,
            "Chart Window":("RECENT_4_PLUS_CURRENT" if week in shown_weeks else "HISTORY"),
            # Feishu native chart sums this 1 per immutable approved Quote;
            # Active + manual exclusion gates are applied by chart filters,
            # without waiting for GitHub Actions after a checkbox edit.
            "실시간 집계용 건수":1,
            # These measures are independent of user checkbox state.
            # The native chart applies the live checkbox filter to all four.
            VERIFIED_COUNT:int(flag=="1"),
            PENDING_COUNT:int(not flag),
            PENDING_AMOUNT:quote_k_usd(pending_amount),
            TOTAL_AMOUNT:quote_k_usd(combined),
            PENDING_EVIDENCE:"SOURCE_QQ_PROCESS_OWNER_PARITY_ACTIVE_PENDING" if pending_amount is not None else "NO_VALUE",
            **detail,
            "참고 금액 K USD":quote_k_usd(amount),
            "참고 견적 USD":format_quote_usd(amount),
            "금액 근거":((header["amount_evidence"] if header else "SOURCE_QQ_PROCESS_OWNER_PARITY") if amount is not None
                        else "NO_VALUE"),
            "합산 상태":NOT_INCLUDED if reason else INCLUDED,
            "제외 이유":reason,
        }
    for row in superseded:
        sid=sf15(cell(row,"SFDC Record ID"))
        key="QUOTE_REVIEW:"+sid
        if key in output:
            raise SafeError("WEEKLY_REVIEW_SUPERSEDED_KEY_CONFLICT")
        output[key]={"Source Key":key,"Week Start":week_for(cell(row,"Approval KST")),
            "Approval KST":cell(row,"Approval KST"),"Quote Name":cell(row,"Quotation Name"),
            "SFDC Record ID":sid,AMEA_FIELD:approval_amea(row),VERSION_FIELD:SUPERSEDED,
            REPORT_NAME_FIELD:"",
            # Historical approval remains stored; do not claim Inactive.
            "Chart Window":SUPERSEDED,"Quote Status":"UNKNOWN","Approved AND Active":"UNVERIFIED",
            "SFDC IsActive":"UNVERIFIED","Active Evidence Source":"SUPERSEDED_APPROVAL",
            "Active Evidence KST":"","실시간 집계용 건수":0,
            VERIFIED_COUNT:0,PENDING_COUNT:0,PENDING_AMOUNT:None,TOTAL_AMOUNT:None,
            PENDING_EVIDENCE:"NO_VALUE",**quote_detail([]),"참고 금액 K USD":None,
            "참고 견적 USD":"NO_VALUE","금액 근거":"NO_VALUE",
            "합산 상태":SUPERSEDED,"제외 이유":"SUPERSEDED_APPROVAL"}
    print("QUOTE_HEADER_REVIEW state="+header_state+" origin="+(headers["origin"] if headers else "UNAVAILABLE")+" name_matched="+str(sum(bool(r.get(REPORT_NAME_FIELD)) for r in output.values()))+
          " direct_price="+str(sum(r.get("금액 근거") in {HEADER_EVIDENCE,"SOURCE_USER_UPLOAD_QUOTATION_HEADER_DISCOUNTED_USD"} for r in output.values())),flush=True)
    print("QUOTE_AMEA_LATEST_PASS latest="+str(len(approval))+
          " superseded="+str(len(superseded))+" retained_history="+str(len(output)))
    print("QUOTE_REVIEW_SOURCE_PASS total="+str(len(output))
          +" included="+str(sum(r["합산 상태"]==INCLUDED for r in output.values()))
          +" excluded="+str(sum(r["합산 상태"]==NOT_INCLUDED for r in output.values()))
          +" active_unverified="+str(sum(r["제외 이유"]=="ACTIVE_NOT_VERIFIED" for r in output.values()))
          +" active_evidence="+("QQ_3REPORT_VERIFIED" if verified_mail else "FALLBACK_OR_NO_VALUE")
          +" manual="+str(sum(bool(overrides.get(k,False)) for k in output)))
    return list(output.values())


def membership(rows):
    """Guard duplicate week+ID; include only explicit ACTIVE and unexcluded."""
    approved=collections.defaultdict(set)
    included=collections.defaultdict(set)
    for row in rows:
        if row.get(VERSION_FIELD)==SUPERSEDED:
            continue
        week=row["Week Start"]
        sid=row["SFDC Record ID"]
        if sid in approved[week]:
            raise SafeError("WEEKLY_REVIEW_DUPLICATE_WEEK_MEMBER")
        approved[week].add(sid)
        if row["합산 상태"]==INCLUDED:
            included[week].add(sid)
    return approved,included


def equal_source(before,row):
    for name,value in row.items():
        observed=before.get(name)
        if value is None and observed in (None,"",[]):
            continue
        if isinstance(value,(int,float)) and not isinstance(value,bool):
            try:
                if abs(float(observed)-float(value))<0.00005:
                    continue
            except (ValueError,TypeError):
                pass
        if plain_field(observed).strip()!=str(value).strip():
            return False
    return True


def sync_review(token,path,desired,existing,now):
    """Batch source-owned writes only: keep user checkbox in all updates."""
    indexed={}
    for record in existing:
        fields=record.get("fields") or {}
        key=plain_field(fields.get("Source Key")).strip()
        if not key or key in indexed:
            raise SafeError("WEEKLY_REVIEW_INVALID_OR_DUPLICATE_RECORD")
        indexed[key]=record
    creates=[]; updates=[]; unchanged=0
    desired_keys={r["Source Key"] for r in desired}
    if len(desired_keys)!=len(desired):
        raise SafeError("WEEKLY_REVIEW_DUPLICATE_DESIRED_KEY")
    # Previously retired records may remain for audit if the upstream
    # evidence table is compacted. Never leave an unexplained live extra.
    for key,rec in indexed.items():
        fields=rec.get("fields") or {}
        if key not in desired_keys and (plain_field(fields.get(VERSION_FIELD))!=SUPERSEDED or
                                      plain_field(fields.get("Chart Window"))!=SUPERSEDED):
            raise SafeError("WEEKLY_REVIEW_UNEXPLAINED_EXISTING_APPROVAL")
    for row in desired:
        key=row["Source Key"]
        old=indexed.get(key)
        fields=(old.get("fields") or {}) if old else {}
        if old and equal_source(fields,row):
            unchanged+=1
            continue
        patch={**row,"Last Sync KST":now}
        if old:
            updates.append({"record_id":old["record_id"],"fields":patch})
        else:
            # Checkbox defaults to false only on insert; subsequent syncs
            # never send this user-owned field (including false).
            creates.append({"fields":{**patch,CHECKBOX:False}})
    for action,items in (("batch_create",creates),("batch_update",updates)):
        for start in range(0,len(items),25):
            chunk=items[start:start+25]
            resp=api("POST",path+"/records/"+action,token,
                     data={"records":chunk},action="weekly_review_"+action)
            if len(resp.get("records") or [])!=len(chunk):
                raise SafeError("WEEKLY_REVIEW_BATCH_WRITE_UNVERIFIED")
    after=list_all(path+"/records",token,"weekly_review_readback")
    found={}
    for rec in after:
        key=plain_field((rec.get("fields") or {}).get("Source Key")).strip()
        if not key or key in found:
            raise SafeError("WEEKLY_REVIEW_READBACK_DUPLICATE")
        found[key]=rec.get("fields") or {}
    for row in desired:
        key=row["Source Key"]
        if key not in found or not equal_source(found[key],row):
            raise SafeError("WEEKLY_REVIEW_READBACK_MISMATCH")
    prior_flags=read_overrides(existing)
    result_flags=read_overrides(after)
    if not set(prior_flags).issubset(result_flags):
        raise SafeError("WEEKLY_REVIEW_HISTORY_RECORD_LOST")
    for key in set(prior_flags)&set(result_flags):
        if prior_flags[key]!=result_flags[key]:
            raise SafeError("WEEKLY_REVIEW_MANUAL_OVERRIDE_LOST")
    print("WEEKLY_REVIEW_SYNC_PASS desired="+str(len(desired))
          +" created="+str(len(creates))+" updated="+str(len(updates))
          +" unchanged="+str(unchanged)+" manual_preserved=PASS")
    return result_flags
