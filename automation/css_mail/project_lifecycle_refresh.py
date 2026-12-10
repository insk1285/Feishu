#!/usr/bin/env python3
"""Read-only sources -> BI lifecycle projection. Never changes the user month overrides."""
import datetime as dt
import decimal
import re
import sys
import urllib.parse
import incremental_sync as css
from unified_followup_sync import SRC, DST, KST, get, put, req, base

TAB="BI Project Lifecycle Overview"
HEAD=["Project / Sub-project","AMEA","Institution","Customer","Service",
      "Feishu Status (latest)","CSS Stage (legacy)","CSS Progress %",
      "CSS Last Email","Sample Count","Feishu Remaining TAT Days",
      "Feishu Expected Completion","Expected Revenue Month",
      "Manual Month Override (reference)","Invoice Count","Invoice Actual KRW",
      "Billing Classification","Estimated KRW (existing)",
      "Immediate Next Step","Data Timestamp / Source",
      "Open Statement Numbers","Latest Statement Notice",
      "Pending KRW Verified","Pending Amount Evidence"]
INV_STMT=re.compile(r"(J\d{3})-(X\d+SC\d+-Z\d+)",re.I)
CSS_SENDER="css@novogene-amea.com"
ACCEPTED_INVOICE={"FILENAME_PARSED","VERIFIED_LEGACY_FILENAME","EXISTS_IN_LEGACY"}
REPLY=re.compile(r"^\s*(?:re|fw|fwd|회신|답장|전달)\s*[:：]",re.I)
H=re.compile(r"H\d+SC\d+",re.I)
A=re.compile(r"AMEA\d{7,}(?:-\d{1,3})?",re.I)

def lifecycle_unformatted_readback(session,book,tab,range_a1):
    """Read generated cells as raw values to avoid currency/date display drift."""
    addr=urllib.parse.quote("'"+tab+"'!"+range_a1,safe="")
    payload=req(session,"GET",base(book)+"/values/"+addr+
                "?valueRenderOption=UNFORMATTED_VALUE")
    if not isinstance(payload,dict) or not isinstance(payload.get("values"),list):
        raise RuntimeError("LIFECYCLE_READBACK_UNAVAILABLE")
    return payload["values"]


def lifecycle_content_equal(expected,observed):
    """Fail closed on any changed/missing cell, ignoring only trailing blanks.

    Preserves RAW numeric values: Google JSON may return numeric objects.
    No customer fields, row coordinates or values are returned on mismatch.
    """
    if (not isinstance(expected,list) or not isinstance(observed,list)
            or not expected or len(expected)!=len(observed)):
        return False
    width=len(HEAD)
    def normalize(value, col):
        if value is None:
            return ""
        raw=str(value)
        if col==7 and raw.strip():
            # CSS Progress % is a numeric column. Google Sheets may persist
            # 97.0 but return 97 from UNFORMATTED_VALUE, with no real change.
            # This exception applies ONLY to progress; invoice amounts, dates,
            # stage labels, Source Keys and all other fields remain exact.
            try:
                number=decimal.Decimal(raw.strip())
            except decimal.InvalidOperation:
                pass
            else:
                if number.is_finite():
                    return number
        return raw
    for a,b in zip(expected,observed):
        if not isinstance(a,list) or not isinstance(b,list):
            return False
        if any(str(x) for x in a[width:]+b[width:] if x is not None):
            return False
        for col in range(width):
            left=normalize(a[col],col) if col<len(a) else ""
            right=normalize(b[col],col) if col<len(b) else ""
            if left!=right:
                return False
    return True


def latest_source_timestamp(rows):
    """Choose the most recent instant, not lexicographic mixed-offset ISO text."""
    values=[]
    for r in rows:
        if not r or not r[0]:
            continue
        value=dt.datetime.fromisoformat(str(r[0]).replace("Z","+00:00"))
        if value.tzinfo is None:
            value=value.replace(tzinfo=KST)
        values.append(value.astimezone(dt.timezone.utc))
    return max(values,default=None)

def present(r,i):
    return r[i] if i<len(r) else ""

def build(css_rows,feishu_rows,invoice_rows,controls,mail_rows,statement_amount_rows,
          previous_rows=None, cancelled=()):
    """Build a single project-stage and billing view from live validated inputs.

    Invoice keys are invoice numbers; Statement keys are J-number + exact X
    subproject. No payment confirmation or pending amount is ever inferred.
    """
    from tax_invoice_extract import extract
    css_amea,css_h={},{}
    for r in css_rows[1:]:
        a=present(r,4)
        if a:css_amea[a]=r
        for h in H.findall(str(present(r,5))):
            css_h[h]=r
    invoices={}
    issued_statements={}
    global_invoice={}
    verified_invoice_at={}
    for r in invoice_rows[1:]:
        number=str(present(r,0)).strip()
        status=str(present(r,10))
        subject=str(present(r,6))
        filename=str(present(r,5))
        if status not in ACCEPTED_INVOICE:continue
        if not re.fullmatch(r"209126\d{6}",number):continue
        if REPLY.match(subject) or not re.match(
            r"^\s*❗?\ufe0f?\s*Notice:\s*Invoice Issued\s*&\s*Statement Confirmed\b",
            subject,re.I):continue
        m=INV_STMT.search(subject)
        if not m:continue
        statement,x=m.group(1).upper(),m.group(2).upper()
        parsed=extract(filename)
        if not parsed or parsed[4] is None:continue
        try:amount=int(present(r,1))
        except (TypeError,ValueError):continue
        if amount<=0 or parsed[0]!=number or parsed[4]!=amount:continue
        if present(r,2) and parsed[3]!=present(r,2):
            raise RuntimeError("Invoice AMEA/file mismatch for "+number)
        if number in global_invoice:
            if global_invoice[number]!=(x,amount,statement):
                raise RuntimeError("Conflicting invoice identity: "+number)
            continue
        global_invoice[number]=(x,amount,statement)
        invoices.setdefault(x,{})[number]=amount
        issued_statements.setdefault(x,set()).add(statement)
        verified_invoice_at[x]=max(verified_invoice_at.get(x,""),str(present(r,7)))

    # CSS Git Ingest header metadata is more recent than legacy CSS timeline.
    # Search original official notices only, never RE/FW or in-reply-to.
    statement_notices={}
    source_amea_by_x={}
    stage_evidence={}
    by_h,by_amea={},{}
    for project in feishu_rows[1:]:
        project_x=str(present(project,1)).strip().upper()
        contract=str(present(project,2)).strip().upper()
        label=str(present(project,3))
        if not project_x:continue
        if contract:by_h.setdefault(contract,set()).add(project_x)
        hit=A.search(label)
        if hit:by_amea.setdefault(hit.group(0).upper(),set()).add(project_x)
    stages=[
        ("invoice issued & statement confirmed",100,"Invoice issued"),
        ("final report & statement ready for confirmation",97,"Statement confirmation"),
        ("statement ready for confirmation",97,"Statement confirmation"),
        ("final report",95,"Final report ready"),
        ("data ready to download",90,"Data ready"),
        ("sequencing completed",85,"Sequencing / production"),
        ("sequencing",80,"Sequencing / production"),
        ("library preparation",70,"Library preparation"),
        ("library prep",70,"Library preparation"),
        ("sample qc",55,"Sample QC review"),
        ("review sample qc report",55,"Sample QC review"),
        ("sample received",40,"Sample received"),
        ("sif approved",30,"SIF approved"),
        ("sif received",20,"SIF received"),
    ]
    for r in mail_rows[1:]:
        date,from_email,to,cc,subject=map(str,[present(r,i) for i in range(5)])
        direction=str(present(r,10))
        in_reply=str(present(r,11))
        if from_email.strip().lower()!=CSS_SENDER or direction!="INBOUND":
            continue
        if in_reply.strip() or REPLY.match(subject):
            continue
        m=INV_STMT.search(subject)
        if m and "statement" in subject.lower() and (
            "ready for confirmation" in subject.lower() or
            "revised statement" in subject.lower()):
            x=m.group(2).upper()
            j=m.group(1).upper()
            # Exact X-number in an original QQ notice; never guess a Feishu row.
            found_amea={v.upper() for v in A.findall(subject)}
            if len(found_amea)==1:
                source_amea_by_x.setdefault(x,set()).update(found_amea)
            prev=statement_notices.setdefault(x,{})
            if j+'-'+x not in cancelled and (j not in prev or date>prev[j]):
                prev[j]=date
        # Build the most advanced confirmed CSS milestone per project;
        # a late reminder must not roll back a completed milestone.
        hits=[x.upper() for x in re.findall(r"X\d+SC\d+-Z\d+",subject,re.I)]
        evidence_scope="direct"
        if not hits:
            evidence_scope="contract"
            linked=set()
            for h in H.findall(subject):
                linked.update(by_h.get(h.upper(),set()))
            if not linked:
                evidence_scope="AMEA"
                for a in A.findall(subject):
                    linked.update(by_amea.get(a.upper(),set()))
            hits=sorted(linked)
        if not hits:continue
        low=subject.lower()
        for term,order,label in stages:
            if term in low:
                actual_label=label if evidence_scope=="direct" else (
                    label+" [QQ "+evidence_scope+"-level]")
                for x in hits:
                    old=stage_evidence.get(x)
                    if old is None or (order,date)>(old[0],old[1]):
                        stage_evidence[x]=(order,date,actual_label)
                break

    statement_amounts={}
    for a in statement_amount_rows[1:]:
        key=str(present(a,0)).upper()
        if present(a,8)!="AMOUNT_VERIFIED" or present(a,4)!="KRW":continue
        try:amount=int(present(a,3))
        except (TypeError,ValueError):continue
        if amount<=0 or not INV_STMT.fullmatch(key):continue
        statement_amounts[key]=(amount,str(present(a,5)))
    manual={present(r,0):r for r in controls[1:] if present(r,0)}
    out=[HEAD]
    for r in feishu_rows[1:]:
        x=str(present(r,1)).strip().upper()
        if not x:continue
        project_name=str(present(r,3))
        hit=A.search(project_name)
        amea=hit.group(0) if hit else ""
        c=css_amea.get(amea) or css_h.get(str(present(r,2))) or []
        p=manual.get(x,[])
        inv=invoices.get(x,{})
        issued=issued_statements.get(x,set())
        notices=statement_notices.get(x,{})
        open_j=sorted(set(notices)-issued)
        status=str(present(r,4))
        blocked=bool(re.search(r"abnormal|awaiting feedback|cancel",status,re.I))
        completed=bool(re.search(r"settled|completed|waiting for settlement",status,re.I))
        if inv and open_j:
            billing="ISSUED + STATEMENT PENDING"
            next_step="Verify open Statement amount; follow up invoice/payment"
        elif inv:
            billing="ISSUED (BALANCE UNVERIFIED)"
            next_step="Check payment and whether other billing tranches remain"
        elif open_j:
            billing="STATEMENT READY - INVOICE PENDING"
            next_step="Verify Statement amount and confirm invoice issuance"
        elif any(k.endswith("-"+x) for k in cancelled):
            billing="STATEMENT CANCELLED - NO PENDING"
            next_step="Await new verified Statement; do not infer forecast"
        elif blocked:
            billing="BLOCKED / EXCLUDED FROM FORECAST"
            next_step="Resolve project abnormal/start status"
        elif completed:
            billing="COMPLETED - STATEMENT NOT VERIFIED"
            next_step="Verify original Statement number and total"
        else:
            billing="PROJECT FORECAST"
            next_step="Monitor stage / refresh expected completion"
        try:percentage=float(present(c,13) or 0)
        except ValueError:percentage=0
        stage=str(present(c,12) or "NOT_IN_CSS_SNAPSHOT")
        recent=stage_evidence.get(x)
        if recent:
            try:legacy_order=int(float(present(c,13) or 0))
            except ValueError:legacy_order=0
            if recent[0]>legacy_order:
                stage=recent[2]+" [QQ confirmed]"
                percentage=max(percentage,float(recent[0]))
        try:estimate=int(float(present(p,8) or present(r,15) or 0))
        except ValueError:estimate=0
        expected=present(p,6) or present(r,11)
        last_css=present(c,27)
        if recent:
            last_css=max(str(last_css or ""),str(recent[1]))
        known_pending=[]
        for j in open_j:
            record=statement_amounts.get(j+"-"+x)
            if record and record[1]==notices[j]:
                known_pending.append(record[0])
        pending_verified=sum(known_pending) if known_pending else ""
        evidence=("AMOUNT_VERIFIED "+str(len(known_pending))+"/"+str(len(open_j))
                  if open_j else "NO_OPEN_STATEMENT")
        row=[x,amea,present(c,8),present(c,9),present(c,10),status,
             stage,percentage,last_css,present(c,16),present(r,7),
             present(r,10),expected,present(p,3),len(inv),sum(inv.values()),
             billing,estimate,next_step,
             "Feishu "+str(present(r,0))+"; CSS "+str(present(c,36) or "unmatched"),
             " | ".join(open_j),
             max((notices[j] for j in open_j),default=""),
             pending_verified,evidence]
        out.append(row)
    # An original, amount-verified QQ Statement can precede the Feishu Online
    # snapshot. Retain that exact X+J as a clearly marked source-only project,
    # rather than dropping it and blocking all unrelated issued Invoice Revenue.
    # Do not invent Feishu status, forecast, customer, or relationship evidence.
    feishu_x={str(row[0]).strip().upper() for row in out[1:]}
    # A broad invoice-only join would pull historical and unrelated X records
    # into the live project registry. Retain *only* already tracked QQ-only X
    # when its verified original invoice clears the last Pending J.
    prior_qq_only=set()
    for r in (previous_rows or [])[1:]:
        x=str(present(r,0)).strip().upper()
        if (re.fullmatch(r"X\d+SC\d+-Z\d+",x)
                and str(present(r,5))=="NOT_IN_FEISHU_SOURCE"
                and "[QQ_ONLY]" in str(present(r,16))):
            prior_qq_only.add(x)
    # Independently verified unissued Statement J may still create a new
    # source-only Pending X, as before. All *new* invoice-only X remain out
    # of the project table until the Feishu source or a prior QQ-only row
    # independently supports the project identity. Their Invoice amounts
    # remain available to the separate invoice-based Actual ledger.
    candidates=set(statement_notices)|(set(invoices)&prior_qq_only)
    # Preserve prior source-only rows whose last pending J was cancelled.
    retired_x={k.split('-',1)[1] for k in cancelled}&prior_qq_only
    prior_by_x={str(present(row,0)).upper():row for row in (previous_rows or [])[1:]}
    for x in sorted(retired_x-feishu_x):
        if statement_notices.get(x) or invoices.get(x):continue
        row=list(prior_by_x[x])
        row[16]='STATEMENT CANCELLED - NO PENDING [QQ_ONLY]'
        row[18]='Await new verified Statement; cancellation retained'
        row[20:24]=['','','','NO_OPEN_STATEMENT']
        out.append(row)
        feishu_x.add(x)
    for x in sorted(candidates):
        if x in feishu_x:continue
        notices=statement_notices.get(x,{})
        inv=invoices.get(x,{})
        issued=issued_statements.get(x,set())
        open_j=sorted(set(notices)-issued)
        verified=[]
        for j in open_j:
            record=statement_amounts.get(j+"-"+x)
            if record and record[1]==notices[j]:
                verified.append(record[0])
        if not verified and (not inv or x not in prior_qq_only):
            # No verified *open* Statement or prior documented QQ-only row.
            # Never bulk-add other customers' or historical invoiced X rows.
            continue
        am_set=source_amea_by_x.get(x,set())
        amea=next(iter(am_set)) if len(am_set)==1 else ""
        # For open J, preserve its exact notice date: the independent Pending
        # reconciler checks that timestamp. For issued-only J use the timestamp
        # from the validated original invoice extraction.
        last_notice=(max(notices[j] for j in open_j)
                     if open_j else verified_invoice_at.get(x,""))
        billing=("ISSUED + STATEMENT PENDING [QQ_ONLY]" if inv and open_j
                 else "ISSUED (BALANCE UNVERIFIED) [QQ_ONLY]" if inv
                 else "STATEMENT READY - INVOICE PENDING [QQ_ONLY]")
        out.append([
            x,amea,"","","","NOT_IN_FEISHU_SOURCE",
            ("Invoice issued [QQ verified; no Feishu snapshot]" if inv
             else "Statement confirmation [QQ direct; no Feishu snapshot]"),
            100 if inv else 97,
            last_notice,"","","","",
            "",len(inv),sum(inv.values()),billing,0,
            ("Verify missing Feishu subproject; confirm balance and payment"
             if inv else "Verify missing Feishu subproject; retain original Statement evidence"),
            ("Original CSS QQ Invoice; Feishu subproject not found" if inv
             else "Original CSS QQ Statement; Feishu subproject not found"),
            " | ".join(open_j),last_notice,sum(verified) if verified else "",
            ("AMOUNT_VERIFIED "+str(len(verified))+"/"+str(len(open_j))
             if open_j else "NO_OPEN_STATEMENT")
        ])
        # The pending reconciliation remains strict: every source-verified J
        # must match exactly once; missing, changed or partial values still fail.
    if len(out)<2:raise RuntimeError("Empty lifecycle input; refusing update")
    return out

def main():
    s=css.authorize()
    from statement_cancelled_monthly_audit import pending_cancelled_keys
    mail=get(s,SRC,'CSS Git Ingest','A:R')
    if not mail or mail[0][0]!='ingest_key':raise RuntimeError('CANCELLATION_SOURCE_SCHEMA')
    sources=[
        get(s,SRC,"CSS Project Dashboard","A1:AK1000"),
        get(s,DST,"Feishu Project TAT Forecast","A1:Q2000"),
        get(s,SRC,"CSS Tax Invoice Extract","A1:L10000"),
        get(s,DST,"BI Project Month Control","A1:K2000"),
        [row[5:17] for row in mail],
        get(s,SRC,"CSS Statement Amount Extract","A1:K2000")
    ]
    for data,expected in zip(sources,["exclude","Snapshot KST","invoice_number","Sub-Project Number","received_at","statement_key"]):
        if not data or not data[0] or data[0][0]!=expected:
            raise RuntimeError("Unexpected lifecycle source header: "+expected)
    # The CSS Git Ingest already exceeds 10,000 rows. A bounded F1:Q10000
    # range falsely reports SOURCE_STALE even when newer QQ mail was synced.
    # Gate the full chain on source freshness. Never regenerate revenue with
    # a stale Feishu snapshot while recording a fresh PASS heartbeat.
    now_utc=dt.datetime.now(dt.timezone.utc)
    latest_feishu=latest_source_timestamp(sources[1][1:])
    if not latest_feishu or (now_utc-latest_feishu).total_seconds()/3600>float(__import__("os").getenv("FEISHU_SNAPSHOT_MAX_AGE_HOURS","48")):
        raise RuntimeError("FEISHU_SOURCE_STALE: refresh Feishu before project/revenue sync")
    latest_qq=latest_source_timestamp(sources[4][1:])
    if not latest_qq or (now_utc-latest_qq).total_seconds()/3600>float(__import__("os").getenv("QQ_SOURCE_MAX_AGE_HOURS","6")):
        raise RuntimeError("QQ_SOURCE_STALE: stop project/revenue refresh")
    previous=get(s,DST,TAB,"A1:X1000")
    if not previous or previous[0] not in (HEAD,HEAD[:22],HEAD[:20]):
        raise RuntimeError("Lifecycle output header changed; refusing update")
    cancelled=pending_cancelled_keys(mail,sources[2])
    result=build(*sources,previous_rows=previous,cancelled=cancelled)
    if len(previous)>len(result):
        raise RuntimeError("LIFECYCLE_SOURCE_SHRINK_HOLD previous="+str(len(previous)-1)+" current="+str(len(result)-1)+" missing="+str(len(previous)-len(result)))
    put(s,DST,TAB,"A1",result,"RAW")
    # Verify the materialized result before reporting success. A stale sheet
    # must never be presented as a completed refresh.
    observed=lifecycle_unformatted_readback(s,DST,TAB,"A1:X"+str(len(result)))
    if not lifecycle_content_equal(result,observed):
        # Never mark a partial/misplaced cell as a project or Revenue PASS.
        # Only a complete value-for-value readback may release downstream work.
        raise RuntimeError("LIFECYCLE_POST_WRITE_CONTENT_MISMATCH")
    now=dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST")
    put(s,DST,"Automation Health","A15",[[
        "Project Lifecycle",now,"PASS",
        "projects="+str(len(result)-1)+
        " linked_invoices="+str(sum(r[14]>0 for r in result[1:]))+
        " open_statements="+str(sum(bool(r[20]) for r in result[1:]))+
        " verified_pending_krw="+str(sum(r[22] for r in result[1:] if isinstance(r[22],int)))+
        " CSS_snapshot=legacy Feishu_snapshot=external"
    ]],"RAW")
    print("PROJECT_LIFECYCLE_REFRESH_PASS projects="+str(len(result)-1)+
          " issued_projects="+str(sum(r[14]>0 for r in result[1:]))+
          " open_statements="+str(sum(bool(r[20]) for r in result[1:]))+
          " verified_pending_krw="+str(sum(r[22] for r in result[1:] if isinstance(r[22],int)))+
          " updated="+dt.datetime.now(KST).isoformat(),flush=True)

if __name__=="__main__":
    try:main()
    except Exception as exc:
        print("PROJECT_LIFECYCLE_REFRESH_FAILED "+type(exc).__name__,file=sys.stderr)
        raise
