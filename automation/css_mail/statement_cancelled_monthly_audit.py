#!/usr/bin/env python3
"""Source read-only cancellation audit and separate management projection; never tax reversal."""
import datetime as dt
import json
import re
from collections import defaultdict
from zoneinfo import ZoneInfo
from tax_invoice_extract import extract

KEY=re.compile(r"\bJ\d{3}-X\d+SC\d+-Z\d+\b",re.I)
CANCEL=re.compile(r"^\s*(?:❗\ufe0f?\s*)?(?:Notice:\s*)?Statement Cancelled\s*[–—-]",re.I)
ISSUED=re.compile(r"^\s*❗?\ufe0f?\s*Notice:\s*Invoice Issued\s*&\s*Statement Confirmed\b",re.I)
READY=re.compile(r"^\s*(?:❗\ufe0f?\s*)?(?:Action Required:\s*|Notice:\s*)?(?:Final Report & )?(?:Statement Ready For Confirmation|Revised Statement)\b",re.I)
ALLOWED={"FILENAME_PARSED","VERIFIED_LEGACY_FILENAME","EXISTS_IN_LEGACY"}
KST=ZoneInfo("Asia/Seoul")

def cell(row,i):
    return str(row[i]).strip() if i<len(row) and row[i] is not None else ""

def timestamp(value):
    try:
        t=dt.datetime.fromisoformat(value.replace("Z","+00:00"))
        return t if t.tzinfo is not None else None
    except (ValueError,AttributeError):
        return None

def exact_key(subject):
    matches=KEY.findall(subject)
    return matches[0].upper() if len(matches)==1 else None

def pending_cancelled_keys(mail,invoices, *, with_evidence=False):
    """Conservative exact-key retirement for unissued Statement only.

    Any matching issuance notice (including uncertain Extract rows) prevents
    automatic Pending cancellation. A later/simultaneous Ready or Revised
    notice requires explicit reissue review rather than reopening automatically.
    """
    cancelled=defaultdict(set)
    ready=defaultdict(set)
    invoice_keys=set()
    for row in invoices[1:]:
        key=exact_key(cell(row,6))
        if key and ISSUED.match(cell(row,6)):
            invoice_keys.add(key)
    for row in mail[1:]:
        subject=cell(row,9)
        key=exact_key(subject)
        stamp=timestamp(cell(row,5))
        if (not key or not stamp or cell(row,3).upper()!="INBOX" or
            cell(row,6).lower()!="css@novogene-amea.com" or cell(row,15)!="INBOUND" or
            cell(row,16) or not cell(row,2).isdigit() or not cell(row,4).isdigit()):
            continue
        if ISSUED.match(subject):
            invoice_keys.add(key)
        elif CANCEL.match(subject):
            cancelled[key].add(stamp)
        elif READY.match(subject):
            ready[key].add(stamp)
    result={}
    for key,stamps in cancelled.items():
        if key in invoice_keys:continue
        if len(stamps)!=1 or any(v>=max(stamps) for v in ready.get(key,())):
            raise RuntimeError("PENDING_CANCELLATION_REISSUE_REVIEW")
        if ready.get(key):
            result[key]=(max(ready[key]),next(iter(stamps)))
    return result if with_evidence else set(result)

def audit(mail,invoices):
    if not mail or mail[0][:17]!=["ingest_key","message_id","imap_uid","folder","uidvalidity","received_at","from_email","recipient_to","cc","subject","amea_numbers","h_project_numbers","sam_numbers","batch_numbers","fetched_at_utc","direction","in_reply_to"]:
        raise ValueError("CANCELLATION_MAIL_SCHEMA")
    if not invoices or invoices[0][:11]!=["invoice_number","amount_krw","project_id","h_project_number","po_reference","attachment_filename","subject","received_at","imap_uid","ingest_key","validation_status"]:
        raise ValueError("CANCELLATION_INVOICE_SCHEMA")
    cancelled=defaultdict(set)
    rejected=0
    for row in mail[1:]:
        subject=cell(row,9)
        if not CANCEL.match(subject):continue
        key=exact_key(subject)
        stamp=timestamp(cell(row,5))
        if (not key or not stamp or cell(row,3).upper()!="INBOX" or
            cell(row,6).lower()!="css@novogene-amea.com" or cell(row,15)!="INBOUND" or
            cell(row,16) or not cell(row,2).isdigit() or not cell(row,4).isdigit()):
            rejected+=1
            continue
        cancelled[key].add(stamp)
    by_key=defaultdict(dict)
    conflicts=set()
    numbers={}
    for row in invoices[1:]:
        subject=cell(row,6)
        key=exact_key(subject)
        if not key or not ISSUED.match(subject) or cell(row,10) not in ALLOWED:
            continue
        number=cell(row,0)
        stamp=timestamp(cell(row,7))
        p=extract(cell(row,5))
        try: gross=int(cell(row,1))
        except ValueError:
            conflicts.add(key);continue
        if not (re.fullmatch(r"209126\d{6}",number) and stamp and p and
                p[0]==number and p[4]==gross and gross>0 and cell(row,8)):
            conflicts.add(key);continue
        record=(stamp,gross)
        identity=(key,record)
        if number in numbers and numbers[number]!=identity:
            conflicts.update((key,numbers[number][0]))
        numbers[number]=identity
        by_key[key][number]=record
    months=defaultdict(lambda:{"invoice_count":0,"candidate_gross_krw":0,"candidate_net_krw":0})
    ambiguous=unmatched=0
    for key,events in cancelled.items():
        matched=by_key.get(key,{})
        if key in conflicts or len(matched)>1 or len(events)>1:
            ambiguous+=1;continue
        if not matched:
            unmatched+=1;continue
        stamp,gross=next(iter(matched.values()))
        if stamp>=next(iter(events)):
            ambiguous+=1;continue
        month=stamp.astimezone(KST).strftime("%Y-%m")
        item=months[month]
        item["invoice_count"]+=1
        item["candidate_gross_krw"]+=gross
        item["candidate_net_krw"]+=(gross*10+5)//11
    return {"status":"REVIEW_ONLY","month_basis":"ORIGINAL_NOTICE_RECEIVED_KST",
            "cancelled_statement_keys":len(cancelled),"rejected_notices":rejected,
            "ambiguous_keys":ambiguous,"no_matching_invoice":unmatched,
            "candidate_adjustments_by_original_month":dict(sorted(months.items())),
            "official_tax_reversal_proved":0,"business_writes":0}

TAB="BI Revenue Cancellation Adjusted"
HEAD=["Original Month","Issued Invoice Count (before adjustment)",
      "Issued Gross KRW (before adjustment)","Issued Net KRW (before adjustment)",
      "Cancellation Candidate Count","Cancellation Gross KRW","Cancellation Net KRW",
      "Adjusted Invoice Count (management)","Adjusted Gross KRW (management)",
      "Adjusted Net KRW (management)","Evidence State","Verified At KST"]

def integer(value):
    value=str(value).replace(",","").replace("₩","").strip()
    if not re.fullmatch(r"\d+",value):
        raise ValueError("CANCELLATION_PROJECTION_NUMBER_INVALID")
    return int(value)

def management_rows(report,net_rows,lifecycle_rows,now):
    """Keep canonical issued amounts separate and never invent a historical baseline."""
    if not net_rows or net_rows[0][:5]!=["Month","Issued Invoice Gross KRW (VAT incl)",
            "Issued Net Revenue KRW (VAT excl)","Issued Net Revenue kUSD @1500",
            "Issued Invoice Count"]:
        raise ValueError("CANCELLATION_NET_SCHEMA")
    if not lifecycle_rows or lifecycle_rows[0][:6]!=["Month","Actual Invoice KRW",
            "Pending Verified KRW","Forecast KRW","Combined KRW (verified + estimate)","Invoice Count"]:
        raise ValueError("CANCELLATION_LIFECYCLE_SCHEMA")
    def index(rows):
        out={}
        for row in rows[1:]:
            month=cell(row,0)
            if not month:continue
            if month in out:raise ValueError("CANCELLATION_DUPLICATE_MONTH")
            out[month]=row
        return out
    net=index(net_rows)
    life=index(lifecycle_rows)
    adjustments=report["candidate_adjustments_by_original_month"]
    result=[HEAD]
    stamp=now.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S KST")
    for month in sorted(set(net)|set(adjustments)):
        if not re.fullmatch(r"20\d{2}-(?:0[1-9]|1[0-2])",month):
            raise ValueError("CANCELLATION_MONTH_INVALID")
        adj=adjustments.get(month,{})
        n=adj.get("invoice_count",0)
        g=adj.get("candidate_gross_krw",0)
        a=adj.get("candidate_net_krw",0)
        if month not in net:
            result.append([month,"","","",n,g,a,"","","",
                           "BASELINE_NOT_AVAILABLE;CANDIDATE_ONLY",stamp])
            continue
        row=net[month]
        count,gross,amount=integer(cell(row,4)),integer(cell(row,1)),integer(cell(row,2))
        if cell(row,8)!="INVOICE_FILENAME_VERIFIED_NET;PENDING_VAT_UNVERIFIED":
            raise ValueError("CANCELLATION_NET_NOT_VERIFIED")
        if month not in life or (gross,count)!=(integer(cell(life[month],1)),integer(cell(life[month],5))):
            raise ValueError("CANCELLATION_CANONICAL_PARITY")
        if not (0<=n<=count and 0<=g<=gross and 0<=a<=amount):
            raise ValueError("CANCELLATION_EXCEEDS_CANONICAL")
        if not (count or gross or amount or n):continue
        status="MANAGEMENT_ONLY;TAX_REVERSAL_UNVERIFIED;QQ_COVERAGE_REVIEW"
        if report["ambiguous_keys"] or report["rejected_notices"] or report["no_matching_invoice"]:
            status+=";UNRESOLVED_NOTICE_REVIEW"
        result.append([month,count,gross,amount,n,g,a,count-n,gross-g,amount-a,status,stamp])
    if len(result)<2:raise ValueError("CANCELLATION_NO_MONTHLY_ROWS")
    return result

def validate_existing(previous,generated):
    if not previous:return
    if previous[0]!=HEAD:raise ValueError("CANCELLATION_FOREIGN_TAB")
    new={cell(r,0):r for r in generated[1:]}
    seen=set()
    for row in previous[1:]:
        month=cell(row,0)
        if not month or month in seen or month not in new:
            raise ValueError("CANCELLATION_PROJECTION_SHRINK_HOLD")
        seen.add(month)
        if any(integer(cell(row,i))>integer(cell(new[month],i)) for i in (4,5,6)):
            raise ValueError("CANCELLATION_PRIOR_ADJUSTMENT_REVIEW")

def verify_readback(expected,observed):
    if len(expected)!=len(observed) or observed[0]!=HEAD:
        raise ValueError("CANCELLATION_READBACK_SCHEMA")
    for a,b in zip(expected[1:],observed[1:]):
        for i in range(len(HEAD)):
            if isinstance(a[i],int):
                if integer(cell(b,i))!=a[i]:
                    raise ValueError("CANCELLATION_READBACK_AMOUNT")
            elif cell(b,i)!=a[i]:
                raise ValueError("CANCELLATION_READBACK_VALUE")

def main():
    import incremental_sync as css
    from unified_followup_sync import SRC,DST,get,put,ensure
    session=css.authorize()
    # Full source columns: staging exceeds 10k rows.
    report=audit(get(session,SRC,"CSS Git Ingest","A:R"),
                 get(session,SRC,"CSS Tax Invoice Extract","A:L"))
    print("STATEMENT_CANCELLATION_MONTHLY_AUDIT "+json.dumps(report,sort_keys=True))
    rows=management_rows(report,get(session,DST,"BI Revenue Net VAT Monthly","A1:I120"),
                         get(session,DST,"BI Revenue Lifecycle Monthly","A1:L120"),
                         dt.datetime.now(dt.timezone.utc))
    ensure(session,DST,TAB)
    previous=get(session,DST,TAB,"A:L")
    validate_existing(previous,rows)
    put(session,DST,TAB,"A1",rows,"RAW")
    verify_readback(rows,get(session,DST,TAB,"A:L"))
    print("CANCELLATION_MANAGEMENT_READBACK_PASS months="+str(len(rows)-1)+
          " canonical_invoice_writes=0 tax_reversal_writes=0")

if __name__=="__main__":
    main()
