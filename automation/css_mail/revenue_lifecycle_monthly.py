#!/usr/bin/env python3
"""Month-indexed Actual/Pending/Forecast from the linked project lifecycle.

Invoice numbers: actual only. Original unissued J Statements: pending only.
Unbilled projects without Statement: estimate only. No duplicate X forecasts.
Only >=2026-10 is treated as covered by this validated new QQ source.
"""
import datetime as dt
import decimal
import json
import re
import sys

import incremental_sync as css
from tax_invoice_extract import extract
from unified_followup_sync import DST, SRC, KST, get, put, req, base, ensure

TAB="BI Revenue Lifecycle Monthly"
HEAD=["Month","Actual Invoice KRW","Pending Verified KRW","Forecast KRW",
      "Combined KRW (verified + estimate)","Invoice Count","Open Statement Count",
      "Pending Amount Unknown","Forecast Projects","Partial Billing Reviews",
      "Data Quality","Snapshot KST"]
ALLOWED={"FILENAME_PARSED","VERIFIED_LEGACY_FILENAME","EXISTS_IN_LEGACY"}
FIRST="2026-10"
MEMBERS_TAB="BI Revenue Pending Membership"
MEMBERS_HEAD=["Month","Snapshot KST","J+X membership JSON"]

def cell(r,n):
    return str(r[n]) if n<len(r) and r[n] is not None else ""

def month_of(v):
    if not v:return ""
    try:
        return dt.datetime.fromisoformat(str(v).replace("Z","+00:00")).astimezone(KST).strftime("%Y-%m")
    except ValueError:
        return ""

def compute(invoice_rows,lifecycle_rows,now):
    invoices={}
    for row in invoice_rows[1:]:
        number=cell(row,0)
        if cell(row,10) not in ALLOWED or not re.fullmatch(r"209126\d{6}",number):
            continue
        subject=cell(row,6)
        if re.match(r"^\s*(?:re|fw|fwd|회신|답장|전달)\s*[:：]",subject,re.I):
            continue
        if not re.match(r"^\s*❗?\ufe0f?\s*Notice:\s*Invoice Issued\s*&\s*Statement Confirmed\b",subject,re.I):
            continue
        result=extract(cell(row,5))
        if not result or result[4] is None:continue
        try:amount=int(cell(row,1))
        except ValueError:continue
        if number!=result[0] or amount!=result[4] or amount<=0:
            raise RuntimeError("Invoice filename amount mismatch: "+number)
        month=month_of(cell(row,7))
        if not month:raise RuntimeError("Unknown original invoice issue date: "+number)
        if month<FIRST:continue
        if number in invoices and invoices[number]!=(month,amount):
            raise RuntimeError("Duplicate invoice amount or date conflict: "+number)
        invoices[number]=(month,amount)

    buckets={}
    def bucket(month):
        if month not in buckets:
            buckets[month]={"actual":0,"invoice":0,"pending":0,"open":0,
                            "unknown":0,"forecast":0,"forecast_n":0,"partial":0}
        return buckets[month]
    for month,amount in invoices.values():
        p=bucket(month);p["actual"]+=amount;p["invoice"]+=1

    seen_projects=set()
    for row in lifecycle_rows[1:]:
        x=cell(row,0).upper()
        if not x:continue
        if x in seen_projects:raise RuntimeError("Duplicate project lifecycle row: "+x)
        seen_projects.add(x)
        billing=cell(row,16)
        month=cell(row,12)
        if not re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])",month or ""):
            month=month_of(cell(row,21)) or "UNSCHEDULED"
        if month!="UNSCHEDULED" and month<FIRST:continue
        open_j=[j.strip() for j in cell(row,20).split("|") if j.strip()]
        p=bucket(month)
        if open_j:
            # Pending belongs to original Statement notice month, not Feishu forecast.
            pending_month=month_of(cell(row,21)) or month
            p=bucket(pending_month)
            p["open"]+=len(open_j)
            label=cell(row,23)
            m=re.fullmatch(r"AMOUNT_VERIFIED (\d+)/(\d+)",label)
            verified_n=int(m.group(1)) if m else 0
            if not m or int(m.group(2))!=len(open_j) or verified_n>len(open_j):
                raise RuntimeError("Inconsistent pending verification status for "+x)
            p["unknown"]+=len(open_j)-verified_n
            pending_value=cell(row,22)
            if verified_n:
                try:value=int(float(pending_value))
                except ValueError:raise RuntimeError("Missing verified pending amount for "+x)
                if value<=0:raise RuntimeError("Nonpositive verified pending for "+x)
                p["pending"]+=value
        if "ISSUED" in billing and open_j:
            p["partial"]+=1
        if (not open_j and "ISSUED" not in billing and
            billing in ("PROJECT FORECAST","COMPLETED - STATEMENT NOT VERIFIED")):
            try:estimate=int(float(cell(row,17) or 0))
            except ValueError:estimate=0
            if estimate>0:
                p["forecast"]+=estimate
                p["forecast_n"]+=1

    stamp=now.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S KST")
    rows=[HEAD]
    for month in sorted(buckets,key=lambda k:(k=="UNSCHEDULED",k)):
        p=buckets[month]
        if not any(p.values()):continue
        quality=("PENDING_AMOUNTS_UNVERIFIED" if p["unknown"]
                 else "INVOICES_VERIFIED_FORECAST_ESTIMATED")
        rows.append([month,p["actual"],p["pending"],p["forecast"],
                     p["actual"]+p["pending"]+p["forecast"],p["invoice"],
                     p["open"],p["unknown"],p["forecast_n"],p["partial"],
                     quality,stamp])
    if not rows[1:]:raise RuntimeError("No covered revenue rows")
    return rows


def reconcile_pending(statement_rows, invoice_rows, lifecycle_rows, monthly_rows, cancelled=(), *, membership=None):
    """Fail closed unless each source-verified J+X appears once in monthly Pending.

    Three independent layers must agree: QQ original Statement evidence,
    lifecycle open J installments, and published monthly aggregates.
    """
    if not statement_rows or cell(statement_rows[0], 0)!="statement_key" or (
            len(statement_rows[0])<11 or cell(statement_rows[0], 8)!="validation_status"):
        raise RuntimeError("STATEMENT_SOURCE_SCHEMA_INVALID")
    pattern=re.compile(r"(J\d{3})-(X\d+SC\d+-Z\d+)",re.I)
    reply=re.compile(r"^\s*(?:re|fw|fwd|회신|답장|전달)\s*[:：]",re.I)
    invoice_notice=re.compile(
        r"^\s*❗?\ufe0f?\s*Notice:\s*Invoice Issued\s*&\s*Statement Confirmed\b",re.I)
    issued=set()
    for row in invoice_rows[1:]:
        subject=cell(row,6)
        if cell(row,10) not in ALLOWED or reply.match(subject) or not invoice_notice.match(subject):
            continue
        parsed=extract(cell(row,5))
        try: amount=int(cell(row,1))
        except ValueError: continue
        if not parsed or parsed[0]!=cell(row,0) or parsed[4]!=amount or amount<=0:
            raise RuntimeError("INVOICE_EVIDENCE_CONFLICT "+cell(row,0))
        m=pattern.search(subject)
        if m:issued.add(m.group(1).upper()+"-"+m.group(2).upper())

    source={}
    for row in statement_rows[1:]:
        key=cell(row,0).strip().upper()
        if cell(row,8)!="AMOUNT_VERIFIED" or cell(row,4)!="KRW":
            continue
        if not pattern.fullmatch(key) or not cell(row,6) or not cell(row,7):
            raise RuntimeError("INVALID_VERIFIED_STATEMENT_KEY_OR_UID "+key)
        if key in issued or key in cancelled:continue
        try: amount=int(cell(row,3))
        except ValueError: raise RuntimeError("INVALID_VERIFIED_STATEMENT_AMOUNT "+key)
        notice=cell(row,5)
        notice_month=month_of(notice)
        if amount<=0 or not notice_month or key not in cell(row,10).upper():
            raise RuntimeError("INVALID_VERIFIED_STATEMENT_EVIDENCE "+key)
        record=(amount,notice_month,notice)
        if key in source and source[key]!=record:
            raise RuntimeError("CONFLICTING_STATEMENT_SOURCE "+key)
        source[key]=record

    lifecycle={}
    all_keys=set()
    expected={}
    for row in lifecycle_rows[1:]:
        x=cell(row,0).upper()
        js=[j.strip().upper() for j in cell(row,20).split("|") if j.strip()]
        if not js:continue
        keys=[j+"-"+x for j in js]
        if len(set(keys))!=len(keys):
            raise RuntimeError("DUPLICATE_PROJECT_STATEMENT "+x)
        if any(k in issued or k in all_keys or k in cancelled for k in keys):
            raise RuntimeError("ISSUED_OR_DUPLICATE_PENDING "+x)
        all_keys.update(keys)
        known=[k for k in keys if k in source]
        missing=[k for k in keys if k not in source]
        # An open Statement with unverified amount is a real unresolved
        # Pending item, NOT a 0-KRW actual and NOT a reason to discard
        # independently verified issued invoices.
        label="AMOUNT_VERIFIED "+str(len(known))+"/"+str(len(keys))
        if cell(row,23)!=label:
            raise RuntimeError("OPEN_STATEMENT_VERIFICATION_STATE_MISMATCH "+x)
        amount=sum(source[k][0] for k in known)
        raw=cell(row,22).strip()
        if not raw and amount==0:
            recorded=0
        else:
            try:recorded=int(float(raw))
            except ValueError:raise RuntimeError("LIFECYCLE_PENDING_AMOUNT_MISSING "+x)
        if recorded!=amount:
            raise RuntimeError("LIFECYCLE_PENDING_SOURCE_AMOUNT_MISMATCH "+x)
        notice=cell(row,21)
        month=month_of(notice) or cell(row,12)
        if not re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])",month):
            raise RuntimeError("OPEN_STATEMENT_MONTH_UNVERIFIED "+x)
        if known:
            months={source[k][1] for k in known}
            if len(months)!=1 or month not in months:
                raise RuntimeError("MULTI_MONTH_PROJECT_PENDING_NEEDS_PER_J_MONTH_ALLOCATION "+x)
            if not missing and notice!=max(source[k][2] for k in known):
                raise RuntimeError("LIFECYCLE_STATEMENT_NOTICE_DATE_MISMATCH "+x)
        slot=expected.setdefault(month,[0,0,0])
        slot[0]+=amount
        slot[1]+=len(keys)
        slot[2]+=len(missing)
        if membership is not None:
            members=membership.setdefault(month,{})
            for k in keys:members[k]=source[k][0] if k in source else None
        for k in known:lifecycle[k]=source[k]
    if set(source)!=set(lifecycle):
        raise RuntimeError("SOURCE_STATEMENT_MISSING_FROM_LIFECYCLE "+
                           ",".join(sorted(set(source)-set(lifecycle))[:10]))

    published={cell(r,0):r for r in monthly_rows[1:]}
    for month in set(expected)|set(published):
        amount,open_count,unknown=expected.get(month,[0,0,0])
        actual=published.get(month,[])
        if (int(cell(actual,2) or 0)!=amount or
                int(cell(actual,6) or 0)!=open_count or
                int(cell(actual,7) or 0)!=unknown):
            raise RuntimeError("MONTHLY_PENDING_SOURCE_MISMATCH "+month)
    print("PENDING_RECONCILED verified="+str(len(source))+
          " unverified_open="+str(sum(x[2] for x in expected.values()))+
          " basis=STATEMENT_NOT_ACTUAL",flush=True)
    return len(source),sum(v[0] for v in source.values())


def assert_written_totals(rows, observed):
    """Check materialized formatted Sheet totals before sending a PASS heartbeat."""
    if len(observed)!=len(rows) or observed[0]!=HEAD:
        raise RuntimeError("MONTHLY_WRITE_SCHEMA_MISMATCH")
    for expected,got in zip(rows[1:],observed[1:]):
        if cell(got,0)!=str(expected[0]):
            raise RuntimeError("MONTHLY_WRITE_MONTH_MISMATCH")
        for col in range(1,10):
            raw=cell(got,col)
            if not raw or not re.fullmatch(r"-?\d+",re.sub(r"[₩,\s]","",raw)):
                raise RuntimeError("MONTHLY_WRITE_FORMAT_INVALID "+str(expected[0]))
            value=int(re.sub(r"[₩,\s]","",raw))
            if value!=int(expected[col]):
                raise RuntimeError("MONTHLY_WRITE_VALUE_MISMATCH "+str(expected[0])+" col="+str(col))
        if cell(got,10)!=str(expected[10]):
            raise RuntimeError("MONTHLY_WRITE_QUALITY_MISMATCH "+str(expected[0]))
        if not cell(expected,11) or cell(got,11)!=cell(expected,11):
            # A correct amount with an old snapshot must never be a current PASS.
            raise RuntimeError("MONTHLY_WRITE_SNAPSHOT_MISMATCH")


def cancelled_pending_month_proof(statements, ledger, events, mail):
    """Collect only independently verified, retired J+X amount evidence.

    This is not a substitute for historical per-J membership. The merge
    additionally requires a post-snapshot cancellation and exact old totals.
    """
    from statement_cancelled_monthly_audit import exact_key, timestamp, READY
    if not events:
        return {}
    if (not ledger or len(ledger[0])<15 or cell(ledger[0],14)!="Statement ID"
            or cell(ledger[0],6)!="Statement State"):
        raise RuntimeError("CANCELLED_PENDING_LEDGER_SCHEMA")
    indexed={}
    for row in ledger[1:]:
        key=cell(row,14).strip().upper()
        if key not in events:continue
        if key in indexed:raise RuntimeError("CANCELLED_PENDING_LEDGER_DUPLICATE")
        indexed[key]=row
    # Bind verified original amount to the exact source notice UID/UIDVALIDITY.
    notices=set()
    for row in mail[1:]:
        key=exact_key(cell(row,9))
        if key not in events:continue
        if (cell(row,3).upper()=="INBOX" and
            cell(row,6).lower()=="css@novogene-amea.com" and
            cell(row,15)=="INBOUND" and not cell(row,16) and
            cell(row,2).isdigit() and cell(row,4).isdigit() and
            timestamp(cell(row,5))==events[key][0] and
            READY.match(cell(row,9))):
            notices.add((key,cell(row,2),cell(row,4)))
    proof={}
    seen=set()
    for row in statements[1:]:
        key=cell(row,0).strip().upper()
        if key not in events:continue
        if key in seen:raise RuntimeError("CANCELLED_PENDING_SOURCE_DUPLICATE")
        seen.add(key)
        old=indexed.get(key,[])
        notice,cancel=events[key]
        verified=timestamp(cell(row,9))
        try:amount=int(cell(row,3))
        except ValueError:continue
        if (cell(row,8)!="AMOUNT_VERIFIED" or cell(row,4)!="KRW" or amount<=0
            or exact_key(cell(row,10))!=key or timestamp(cell(row,5))!=notice
            or (key,cell(row,6),cell(row,7)) not in notices
            or not verified or verified<notice
            or cell(old,6)!="STATEMENT_CANCELLED_UNISSUED"
            or cell(old,11)!="CANCELLED_NO_PENDING_NO_ACTUAL"
            or cell(old,5)!=str(amount) or any(cell(old,i) for i in (7,8,9))
            or cell(old,2).upper()!=cell(row,1).upper()
            or key!=cell(row,2).upper()+"-"+cell(row,1).upper()):
            continue
        month=notice.astimezone(KST).strftime("%Y-%m")
        if month<FIRST:continue
        proof.setdefault(month,[]).append((key,amount,verified,cancel))
    return proof


def membership_index(history):
    """Validate append/replace history; index latest snapshot per month."""
    if not history:return {}
    if history[0]!=MEMBERS_HEAD:raise RuntimeError("PENDING_MEMBERSHIP_SCHEMA")
    latest={}
    for row in history[1:]:
        if len(row)!=3:raise RuntimeError("PENDING_MEMBERSHIP_ROW")
        month,stamp,encoded=row
        if not re.fullmatch(r"20[0-9]{2}-(?:0[1-9]|1[0-2])",month):
            if month!="UNSCHEDULED":raise RuntimeError("PENDING_MEMBERSHIP_MONTH")
        try:
            dt.datetime.strptime(stamp,"%Y-%m-%d %H:%M:%S KST")
            entries=json.loads(encoded,object_pairs_hook=_unique_pairs)
        except (ValueError,TypeError):raise RuntimeError("PENDING_MEMBERSHIP_INVALID")
        if not isinstance(entries,dict) or any(
            not re.fullmatch(r"J\d{3}-X\d+SC\d+-Z\d+",k) or
            (v is not None and (type(v) is not int or v<=0))
            for k,v in entries.items()):
            raise RuntimeError("PENDING_MEMBERSHIP_INVALID")
        if month in latest and stamp<=latest[month][0]:
            raise RuntimeError("PENDING_MEMBERSHIP_TIME_CONFLICT")
        latest[month]=(stamp,entries)
    return latest


def _unique_pairs(pairs):
    result={}
    for key,value in pairs:
        if key in result:raise ValueError("duplicate JSON member")
        result[key]=value
    return result


def membership_history(history, rows, membership):
    """Keep changed compositions; refresh only the latest unchanged entry."""
    latest=membership_index(history)
    out=[list(r) for r in history] if history else [MEMBERS_HEAD]
    last={r[0]:i for i,r in enumerate(out[1:],1)}
    for row in rows[1:]:
        month,stamp=cell(row,0),cell(row,11)
        entries=membership.get(month,{})
        if (len(entries)!=int(row[6]) or
            sum(v is None for v in entries.values())!=int(row[7]) or
            sum(v for v in entries.values() if v is not None)!=int(row[2])):
            raise RuntimeError("PENDING_MEMBERSHIP_TOTAL_MISMATCH")
        record=[month,stamp,json.dumps(entries,sort_keys=True,separators=(",",":"))]
        if month in latest:
            old_stamp,old_entries=latest[month]
            if stamp<old_stamp or (stamp==old_stamp and entries!=old_entries):
                raise RuntimeError("PENDING_MEMBERSHIP_TIME_CONFLICT")
            if entries==old_entries:
                out[last[month]]=record
                continue
        out.append(record)
    if len(out)>2000 or any(len(r[2])>45000 for r in out[1:]):
        raise RuntimeError("PENDING_MEMBERSHIP_CAPACITY")
    membership_index(out)
    return out


def merge_recomputed_with_forecast_retirements(old, new, stamp, cancellation_proof=None, prior_membership=None):
    """Keep old-only month keys, but clear unsupported *forecast* only rows.

    Never remove an issued Invoice or unverified Statement. A fully verified
    Pending-only month may retire only with matching cancellation evidence.
    All current source months are replaced from recomputed canonical amounts.
    No old monetary value is copied into a new month.
    """
    if not old or old[0]!=HEAD or not new or new[0]!=HEAD:
        raise RuntimeError("MONTHLY_MERGE_SCHEMA_INVALID")
    def as_number(row, index):
        raw=cell(row,index).strip().replace(",","").replace("₩","")
        if not raw:
            return decimal.Decimal(0)
        try:
            amount=decimal.Decimal(raw)
        except decimal.InvalidOperation:
            raise RuntimeError("MONTHLY_OLD_ONLY_NUMBER_UNVERIFIED")
        if not amount.is_finite() or amount<0:
            raise RuntimeError("MONTHLY_OLD_ONLY_NUMBER_INVALID")
        return amount
    def index_months(rows):
        found={}
        for record in rows[1:]:
            month=cell(record,0)
            if not month or month in found:
                raise RuntimeError("MONTHLY_MERGE_DUPLICATE_OR_MISSING_MONTH")
            if month!="UNSCHEDULED" and not re.fullmatch(r"20[0-9]{2}-(?:0[1-9]|1[0-2])",month):
                raise RuntimeError("MONTHLY_MERGE_MONTH_INVALID")
            found[month]=record
        return found
    previous=index_months(old)
    current=index_months(new)
    retired=0
    cancelled_retired=0
    cancellation_proof=cancellation_proof or {}
    prior_membership=prior_membership or {}
    for month,row in previous.items():
        if month in current:
            continue
        # Historical Actual, any invoice or any open/pending evidence MUST
        # never be zeroed just to make a green pipeline.
        protected=(1,2,5,6,7,9)
        if any(as_number(row,col)>0 for col in protected):
            # Do not use aggregate equality alone: cancellation must be newer
            # than the old publication and amount verification must predate it.
            try:
                prior=dt.datetime.strptime(cell(row,11),"%Y-%m-%d %H:%M:%S KST").replace(tzinfo=KST)
                now=dt.datetime.strptime(stamp,"%Y-%m-%d %H:%M:%S KST").replace(tzinfo=KST)
            except ValueError:
                raise RuntimeError("MONTHLY_OLD_ONLY_FINANCIAL_EVIDENCE_BLOCK")
            evidence=[e for e in cancellation_proof.get(month,()) if e[2]<=prior<e[3]<=now]
            keys={e[0] for e in evidence}
            prior_stamp,prior_entries=prior_membership.get(month,("",{}))
            if (month=="UNSCHEDULED" or month<FIRST or
                any(as_number(row,i)!=0 for i in (1,3,5,7,8,9)) or
                as_number(row,2)<=0 or as_number(row,6)<=0 or
                as_number(row,4)!=as_number(row,2) or
                prior_stamp!=cell(row,11) or prior_entries!={e[0]:e[1] for e in evidence} or
                len(evidence)!=len(keys) or len(keys)!=as_number(row,6) or
                sum(e[1] for e in evidence)!=as_number(row,2)):
                raise RuntimeError("MONTHLY_OLD_ONLY_FINANCIAL_EVIDENCE_BLOCK")
            current[month]=[month,0,0,0,0,0,0,0,0,0,
                            "PENDING_RETIRED_VERIFIED_CANCELLATION",stamp]
            cancelled_retired+=1
            continue
        if cell(row,10)=="PENDING_RETIRED_VERIFIED_CANCELLATION":
            current[month]=[month,0,0,0,0,0,0,0,0,0,cell(row,10),stamp]
            continue
        # Other old values can only represent forecast. The previous
        # workbook is backed up. Retain the month identity as an explicit
        # zero-value retired projection, without changing any current month.
        current[month]=[month,0,0,0,0,0,0,0,0,0,
                        "FORECAST_RETIRED_NO_CURRENT_SOURCE",stamp]
        retired+=1
    ordered=sorted(current,key=lambda k:(k=="UNSCHEDULED",k))
    result=[HEAD]+[current[month] for month in ordered]
    if len(result)<len(old):
        raise RuntimeError("MONTHLY_MERGE_SHRINK_UNEXPECTED")
    print("MONTHLY_FORECAST_RETIRED_MONTHS="+str(retired)+
          " pending_cancelled_retired="+str(cancelled_retired)+
          " old_months="+str(len(previous))+
          " current_source_months="+str(len(new)-1)+
          " preserved_month_keys="+str(len(result)-1),flush=True)
    return result


def main():
    s=css.authorize()
    invoices=get(s,SRC,"CSS Tax Invoice Extract","A1:L10000")
    lifecycle=get(s,DST,"BI Project Lifecycle Overview","A1:X1000")
    statements=get(s,SRC,"CSS Statement Amount Extract","A1:K2000")
    from statement_cancelled_monthly_audit import pending_cancelled_keys
    mail=get(s,SRC,'CSS Git Ingest','A:R')
    if not mail or mail[0][0]!='ingest_key':raise RuntimeError('CANCELLATION_SOURCE_SCHEMA')
    events=pending_cancelled_keys(mail,invoices,with_evidence=True)
    cancelled=set(events)
    stamp=dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST")
    try:
        old=get(s,DST,TAB,"A1:L100")
        if not invoices or invoices[0][0]!="invoice_number":
            raise RuntimeError("Invoice source unavailable")
        if not lifecycle or lifecycle[0][0]!="Project / Sub-project" or len(lifecycle[0])!=24:
            raise RuntimeError("Lifecycle source not updated with pending amount evidence")
        if not old or old[0]!=HEAD:raise RuntimeError("Monthly revenue schema mismatch")
        now=dt.datetime.strptime(stamp,"%Y-%m-%d %H:%M:%S KST").replace(tzinfo=KST)
        rows=compute(invoices,lifecycle,now)
        members={}
        count,total=reconcile_pending(statements,invoices,lifecycle,rows,cancelled,membership=members)
        # The separate generated tab keeps existing M:Q formulas untouched.
        ensure(s,DST,MEMBERS_TAB)
        history=get(s,DST,MEMBERS_TAB,"A:C")
        prior=membership_index(history)
        # A forecast-only month can disappear when the original project's
        # expected completion changes. Never drop an old month silently;
        # retain its identity as an explicit zeroed forecast retirement.
        proof={}
        if events:
            ledger=get(s,DST,"CSS Batch Statement Ledger","A1:O200")
            proof=cancelled_pending_month_proof(statements,ledger,events,mail)
        rows=merge_recomputed_with_forecast_retirements(old,rows,stamp,proof,prior)
        reconcile_pending(statements,invoices,lifecycle,rows,cancelled)
        if len(rows)<len(old):
            raise RuntimeError("Refuse to shrink existing monthly revenue ledger")
        oct_row=next((r for r in rows[1:] if r[0]=="2026-10"),None)
        if not oct_row:raise RuntimeError("October 2026 monthly evidence missing")
        next_history=membership_history(history,rows,members)
        # Publish both ranges together; no separate financial/membership write.
        req(s,"POST",base(DST)+"/values:batchUpdate",json={
            "valueInputOption":"RAW","data":[
                {"range":"'"+TAB+"'!A1","values":rows},
                {"range":"'"+MEMBERS_TAB+"'!A1","values":next_history}]})
        check=get(s,DST,TAB,"A1:L"+str(len(rows)))
        assert_written_totals(rows,check)
        observed=get(s,DST,MEMBERS_TAB,"A:C")
        if observed!=next_history:raise RuntimeError("PENDING_MEMBERSHIP_READBACK_MISMATCH")
        put(s,DST,"Automation Health","A16",[[
            "Revenue Lifecycle",stamp,"PASS",
            "oct_invoice_count="+str(oct_row[5])+
            " oct_actual_krw="+str(oct_row[1])+
            " oct_pending_verified_krw="+str(oct_row[2])+
            " oct_forecast_krw="+str(oct_row[3])+
            " source_pending_count="+str(count)+
            " source_pending_krw="+str(total)+
            " unresolved_pending_count="+str(sum(r[7] for r in rows[1:]))
        ]],"RAW")
    except Exception as exc:
        put(s,DST,"Automation Health","A16",[[
            "Revenue Lifecycle",stamp,"FAIL",
            "SOURCE_PENDING_RECONCILE_FAILED "+type(exc).__name__+" "+str(exc)[:180]
        ]],"RAW")
        raise
    print("REVENUE_LIFECYCLE_MONTHLY_PASS October_invoice_count="+str(oct_row[5])+
          " October_actual_krw="+str(oct_row[1])+
          " October_pending_verified_krw="+str(oct_row[2])+
          " source_pending_count="+str(count)+
          " source_pending_krw="+str(total),flush=True)

if __name__=="__main__":
    try:main()
    except Exception as exc:
        print("REVENUE_LIFECYCLE_MONTHLY_FAILED "+type(exc).__name__,file=sys.stderr)
        raise
