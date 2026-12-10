#!/usr/bin/env python3
"""Read-only gap membership audit. A canonical gap is not necessarily new Revenue."""
import json
import re
from collections import Counter,defaultdict
from october_revenue_completeness_audit import won,net_won,kst_month,ALLOWED,NOTICE,REPLY
from tax_invoice_extract import extract
from revenue_lifecycle_monthly import FIRST

def value(row,i):
    return str(row[i]).strip() if i<len(row) and row[i] is not None else ""

def gross_krw(raw):
    # Legacy canonical Sheets values explicitly carry a KRW suffix.
    text=str(raw).strip()
    if not re.fullmatch(r"(?:₩\s*)?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.0+)?(?:\s+KRW)?",text):
        raise ValueError("GAP_AUDIT_INVALID_KRW_FORMAT")
    return won(re.sub(r"\s+KRW$","",text))

def index(rows,key,amount,required):
    if not rows or any(value(rows[0],i)!=label for i,label in required.items()):
        raise ValueError("GAP_AUDIT_SCHEMA")
    out={}
    for row in rows[1:]:
        if not any(value(row,i) for i in range(len(row))):continue
        inv=value(row,key)
        if not inv:continue
        if not re.fullmatch(r"209126\d{6}",inv):continue
        if inv in out:raise ValueError("GAP_AUDIT_DUPLICATE_ID")
        gross_krw(value(row,amount))
        out[inv]=row
    return out

def monthly_index(rows,required):
    if not rows or any(value(rows[0],i)!=label for i,label in required.items()):
        raise ValueError("GAP_AUDIT_MONTHLY_SCHEMA")
    out={}
    for row in rows[1:]:
        month=value(row,0)
        if not month:continue
        if month in out:raise ValueError("GAP_AUDIT_DUPLICATE_MONTH")
        out[month]=row
    return out

def nonnegative(v):
    text=str(v).strip()
    # A numeric zero with Sheets currency formatting is still a known zero.
    if re.fullmatch(r"(?:₩\s*)?0(?:\.0+)?(?:\s+KRW)?",text):
        return 0
    return gross_krw(text)

def covered_monthly_membership(E,monthly,net):
    """Return exact verified IDs only after covered gross/net/count parity."""
    M=monthly_index(monthly,{0:"Month",1:"Actual Invoice KRW",5:"Invoice Count"})
    N=monthly_index(net,{0:"Month",1:"Issued Invoice Gross KRW (VAT incl)",2:"Issued Net Revenue KRW (VAT excl)",4:"Issued Invoice Count"})
    verified={}
    totals=defaultdict(lambda:[0,0,0])
    for inv,row in E.items():
        subject=value(row,6)
        if value(row,10) not in ALLOWED or REPLY.match(subject) or not NOTICE.match(subject):continue
        p=extract(value(row,5))
        amount=won(value(row,1))
        if not p or p[0]!=inv or p[4]!=amount or not value(row,8):
            raise ValueError("GAP_AUDIT_EXTRACT_EVIDENCE")
        month=kst_month(value(row,7))
        if month<FIRST:continue
        verified[inv]=(month,amount)
        t=totals[month];t[0]+=amount;t[1]+=net_won(amount);t[2]+=1
    # Only infer Monthly membership after all covered source totals reconcile.
    for month in set(totals)|set(M)|set(N):
        expected=totals.get(month,[0,0,0])
        m=M.get(month,[]);n=N.get(month,[])
        if not m or not n:
            if any(expected) or (m and any(nonnegative(value(m,i)) for i in (1,5))) or (n and any(nonnegative(value(n,i)) for i in (1,2,4))):
                raise ValueError("GAP_AUDIT_MONTHLY_MISSING")
            continue
        if [nonnegative(value(m,1)),nonnegative(value(m,5))]!=[expected[0],expected[2]] or [nonnegative(value(n,i)) for i in (1,2,4)]!=expected:
            raise ValueError("GAP_AUDIT_MONTHLY_PARITY")
    return verified


def audit(gaps,extracted,canonical,backfill,base_rows,monthly,net):
    G=index(gaps,0,2,{0:"Invoice Number",1:"Issue Month",2:"Gross KRW (VAT incl)",7:"Review Classification",8:"Owner Verified"})
    E=index(extracted,0,1,{0:"invoice_number",1:"amount_krw",5:"attachment_filename",6:"subject",7:"received_at",8:"imap_uid",10:"validation_status"})
    C=index(canonical,2,3,{0:"invoice_month",2:"invoice_number",3:"amount_krw"})
    B=index(backfill,0,2,{0:"invoice_number",1:"issued_month",2:"amount_krw",7:"imap_uid",9:"evidence"})
    R=index(base_rows,0,3,{0:"Invoice No",1:"Year-Month",3:"Revenue KRW (Tax Invoice)"})
    verified=covered_monthly_membership(E,monthly,net)
    counts=Counter()
    lineage=Counter()
    month_counts=Counter()
    for inv,row in G.items():
        amount=gross_krw(value(row,2))
        for table,col in ((E,1),(C,3),(B,2),(R,3)):
            if inv in table and gross_krw(value(table[inv],col))!=amount:
                raise ValueError("GAP_AUDIT_AMOUNT_CONFLICT")
        if inv in C or inv in R:
            counts["already_in_canonical_or_revenue_base"]+=1
        elif inv in verified:
            counts["already_in_covered_monthly"]+=1
            month_counts[verified[inv][0]]+=1
        elif inv in E:
            counts["extract_outside_covered_or_unverified"]+=1
        elif inv in B:
            counts["backfill_only_original_recovery"]+=1
        else:
            counts["source_missing_hold"]+=1
        if inv in E and inv in B:
            pairs=((2,3),(3,4),(4,5),(8,7))
            if all(value(E[inv],i) and value(E[inv],i).upper()==value(B[inv],j).upper() for i,j in pairs):
                lineage["four_fields_match"]+=1
            else:lineage["lineage_review"]+=1
    return {"status":"REVIEW_REQUIRED" if G else "NO_GAP_REVIEW_ROWS",
            "gap_count":len(G),"classification":dict(counts),
            "monthly_member_counts":dict(month_counts),"lineage":dict(lineage),
            "source_writes":0,"revenue_writes":0}

def main():
    import os
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
    from unified_followup_sync import SRC,DST,get
    creds=service_account.Credentials.from_service_account_info(
        json.loads(os.environ["GCP_SERVICE_ACCOUNT_JSON"]),
        scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
    s=AuthorizedSession(creds)
    report=audit(get(s,DST,"CSS Invoice Gap Review","A:L"),
                 get(s,SRC,"CSS Tax Invoice Extract","A:L"),
                 get(s,SRC,"CSS Tax Invoice List","A:N"),
                 get(s,SRC,"QQ 2026 Invoice Backfill","A:K"),
                 get(s,DST,"Revenue Invoice Base","A:R"),
                 get(s,DST,"BI Revenue Lifecycle Monthly","A:L"),
                 get(s,DST,"BI Revenue Net VAT Monthly","A:I"))
    print("ANNUAL_GAP_MEMBERSHIP "+json.dumps(report,sort_keys=True),flush=True)

if __name__=="__main__":
    main()
