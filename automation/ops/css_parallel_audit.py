#!/usr/bin/env python3
"""Independent, read-only gate checks for parallel CSS automation jobs.

No PII, sheet writes, Salesforce mutations or email sends. Emits compact
machine-verifiable evidence for GitHub Actions and requires the latest source
schemas to match. Fail closed on absent/invalid source records.
"""
import argparse
import datetime as dt
import json
import os
import re
from pathlib import Path

from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account

SHEET = "1Fo0Tc6PQ3Ek0-33lmegScM_z8ST-ShUYQ0K3kD4PqnI"
KST = dt.timezone(dt.timedelta(hours=9))
LEAD_AUDIT_RANGES = (
    "'SFDC Email Ingest Audit'!A1:J",
    "'SFDC Email Leads Raw'!A1:W",
    "'Lead My Sent Audit'!A1:T",
    "'NBA Action Pool'!A1:N",
    "'SFDC 3Report Analytics'!A1:D",
)

STATUSES = {"SENT_AFTER_LEAD_CONFIRMED", "SENT_BEFORE_LEAD_ONLY",
            "NO_PERSONAL_OUTBOUND_EVIDENCE"}


def dateparse(text):
    value = str(text or "").removesuffix(" KST").strip()
    try:
        result = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Date format invalid") from exc
    return result if result.tzinfo else result.replace(tzinfo=KST)


def currency(value):
    try:
        return int(str(value or "0").replace("₩", "").replace(",", "").strip())
    except ValueError as exc:
        raise ValueError("Invalid currency amount") from exc


def rowvalue(row, offset):
    return str(row[offset]).strip() if len(row) > offset and row[offset] is not None else ""


def assert_fresh(value, now, max_hours=72):
    age = now.astimezone(KST)-dateparse(value).astimezone(KST)
    if age < -dt.timedelta(hours=2) or age > dt.timedelta(hours=max_hours):
        raise ValueError("Stale or future-dated source timestamp")


def audit_lead(report, raw_leads, personal, pool, analytics, now):
    if not report or rowvalue(report[0],0)!="Entity":
        raise ValueError("SFDC 3-report ingest audit absent")
    if not raw_leads or "SFDC Lead ID" not in raw_leads[0]:
        raise ValueError("SFDC Lead Report schema missing")
    if not personal or rowvalue(personal[0],0)!="Lead ID" or rowvalue(personal[0],14)!="My Mail Status":
        raise ValueError("Personal Lead audit schema missing")
    if not pool or rowvalue(pool[0],3)!="Source" or rowvalue(pool[0],4)!="Record ID":
        raise ValueError("NBA Pool schema missing")
    if raw_leads[0].count("SFDC Lead ID") != 1:
        raise ValueError("Ambiguous SFDC Lead ID header")
    ix = raw_leads[0].index("SFDC Lead ID")
    raw_ids = [rowvalue(r,ix) for r in raw_leads[1:] if rowvalue(r,ix)]
    leads = set(raw_ids)
    audit = [r for r in personal[1:] if rowvalue(r,0)]
    ids = [rowvalue(r,0) for r in audit]
    personal_ids = set(ids)
    parity = {
        "report_ids": len(leads), "personal_ids": len(personal_ids),
        "report_duplicates": len(raw_ids)-len(leads),
        "personal_duplicates": len(ids)-len(personal_ids),
        "report_only": len(leads-personal_ids),
        "personal_only": len(personal_ids-leads),
    }
    print("STRICT_LEAD_ID_PARITY="+json.dumps(parity,sort_keys=True),flush=True)
    if (parity["report_duplicates"] or parity["personal_duplicates"]
            or personal_ids!=leads or len(ids)<450):
        raise ValueError("Personal audit Lead IDs differ from current SFDC Report")
    source = {rowvalue(r,0):r for r in report[1:] if rowvalue(r,0) in ("Leads","Opportunities","Quotation")}
    if set(source)!=set(("Leads","Opportunities","Quotation")):
        raise ValueError("Missing one of three SFDC subscription reports")
    for name in source:
        r=source[name]
        if (rowvalue(r,8) not in {"STAGED_NOT_PROMOTED","PRESERVED_NO_NEW_REPORT"}
            or currency(rowvalue(r,6))!=0
            or not re.fullmatch(r"[0-9a-f]{64}",rowvalue(r,7))
            or currency(rowvalue(r,3))<=0 or currency(rowvalue(r,4))<=0):
            raise ValueError("SFDC Report staging evidence invalid")
        assert_fresh(rowvalue(r,1),now)
        assert_fresh(rowvalue(r,2),now)
    if currency(rowvalue(source["Leads"],3))!=len(ids):
        raise ValueError("Lead ingest record-count mismatch")
    qq_times={rowvalue(r,18) for r in audit}
    if len(qq_times)!=1:
        raise ValueError("Inconsistent QQ personal sent audit snapshots")
    assert_fresh(next(iter(qq_times)),now)
    counts={state:0 for state in STATUSES}
    for r in audit:
        state=rowvalue(r,14)
        if state not in counts:
            raise ValueError("Unknown personal sent evidence state")
        counts[state]+=1
    excluded={rowvalue(r,0) for r in audit if rowvalue(r,7).upper() in
              ("QUALIFIED","CONVERTED","CLOSED","UNQUALIFIED") or rowvalue(r,8)}
    pool_leads=[r for r in pool[1:] if rowvalue(r,3)=="LEAD" and rowvalue(r,4)]
    key=[rowvalue(r,4) for r in pool_leads]
    if len(set(key))!=len(key):
        raise ValueError("Duplicate Lead in NBA Pool")
    evidence={rowvalue(r,0):rowvalue(r,14) for r in audit}
    if any(evidence.get(rowvalue(r,4))!=rowvalue(r,11)
           or rowvalue(r,4) in excluded for r in pool_leads):
        raise ValueError("Personal Lead evidence mismatch leaked into NBA Pool")
    if any(evidence.get(x)=="SENT_AFTER_LEAD_CONFIRMED" for x in key):
        raise ValueError("Already contacted Lead requeued")
    warnings=[]
    # Column B is deliberately a frozen historical pilot. On the live four-
    # column dashboard C is "Latest QQ staged" and D is its delta from B.
    # Never mistake a historical baseline for a stale current source.
    if analytics and rowvalue(analytics[0],0)=="SFDC 3-REPORT ANALYTICS":
        if len(analytics)<3 or analytics[1][:4]!=[
                "Metric","Pilot (legacy)","Latest QQ staged",
                "Difference (latest - pilot)"]:
            raise ValueError("Current SFDC Analytics schema changed")
        observed={rowvalue(r,0):r for r in analytics[2:] if rowvalue(r,0)}
        expected={
            "Lead records":len(ids),
            "Opportunity records":currency(rowvalue(source["Opportunities"],3)),
            "Unique quotation IDs":currency(rowvalue(source["Quotation"],4)),
            "Quotation process rows":currency(rowvalue(source["Quotation"],3)),
        }
        for metric,value in expected.items():
            record=observed.get(metric)
            if not record or len(record)<4:
                raise ValueError("Current SFDC Analytics metric missing: "+metric)
            try:
                pilot=currency(rowvalue(record,1))
                latest=currency(rowvalue(record,2))
                delta=int(rowvalue(record,3).replace(",",""))
            except ValueError as exc:
                raise ValueError("Current SFDC Analytics metric invalid: "+metric) from exc
            if latest!=value or delta!=latest-pilot:
                raise ValueError("Current SFDC Analytics latest differs from staged: "+metric)
    elif analytics:
        warnings.append("Historical two-column SFDC Analytics needs current staged comparison")
    return {
        "track":"report_lead","result":"PASS_WITH_REVIEW" if warnings else "PASS",
        "leads":len(ids),"opportunities":currency(rowvalue(source["Opportunities"],4)),
        "quotes_unique":currency(rowvalue(source["Quotation"],4)),
        "sent_after":counts["SENT_AFTER_LEAD_CONFIRMED"],
        "prior_only":counts["SENT_BEFORE_LEAD_ONLY"],
        "no_personal_outbound":counts["NO_PERSONAL_OUTBOUND_EVIDENCE"],
        "nba_leads":len(pool_leads),
        "warnings":warnings,
        "qq_snapshot":next(iter(qq_times)),
    }


MONTHLY_HEADER = ["Month","Actual Invoice KRW","Pending Verified KRW","Forecast KRW",
    "Combined KRW (verified + estimate)","Invoice Count","Open Statement Count",
    "Pending Amount Unknown","Forecast Projects","Partial Billing Reviews","Data Quality",
    "Snapshot KST","Verified Billing KRW (Actual + Pending)","Invoice kUSD (KRW@FX)",
    "Verified Pending kUSD (KRW@FX)","Verified Billing kUSD (A+P)","Forecast kUSD (Estimate)"]
MEMBERS_HEADER = ["Month","Snapshot KST","J+X membership JSON"]
REVENUE_AUDIT_RANGES = ("'BI Revenue Lifecycle Monthly'!A1:Q",
                        "'CSS Batch Statement Ledger'!A1:T",
                        "'Revenue FX Settings'!A1:C5",
                        "'BI Revenue Pending Membership'!A1:C")
MONTH = re.compile(r"20[0-9]{2}-(?:0[1-9]|1[0-2])")
STATEMENT = re.compile(r"J\d{3}-X\d+SC\d+-Z\d+")


def unique_json_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate pending membership key")
        result[key] = value
    return result


def exact_nonnegative(row, idx):
    value = rowvalue(row, idx)
    if not value:
        raise ValueError("Missing required revenue number")
    amount = currency(value)
    if amount < 0:
        raise ValueError("Negative revenue number")
    return amount


def pending_month_parity(monthly, ledger, membership):
    if not monthly or monthly[0] != MONTHLY_HEADER:
        raise ValueError("Revenue Monthly schema invalid")
    required = {4:"Statement Event KST",5:"Statement Amount KRW",7:"Invoice Number",
                11:"Revenue Treatment",14:"Statement ID",16:"Tax Invoice Issuance Watch (KST)"}
    if not ledger or any(rowvalue(ledger[0],i)!=v for i,v in required.items()):
        raise ValueError("Batch Statement Ledger schema invalid")
    if not membership or membership[0] != MEMBERS_HEADER:
        raise ValueError("Pending membership schema invalid")
    latest = {}
    for r in membership[1:]:
        if not any(r): continue
        if len(r)!=3:
            raise ValueError("Pending membership row invalid")
        month, stamp, encoded = r
        if not isinstance(month,str) or not (MONTH.fullmatch(month) or month=="UNSCHEDULED"):
            raise ValueError("Pending membership month invalid")
        moment = dt.datetime.strptime(stamp,"%Y-%m-%d %H:%M:%S KST").replace(tzinfo=KST)
        entries = json.loads(encoded,object_pairs_hook=unique_json_pairs)
        if not isinstance(entries,dict) or any(not STATEMENT.fullmatch(k) or
              (v is not None and (type(v) is not int or v<=0)) for k,v in entries.items()):
            raise ValueError("Pending membership data invalid")
        if month in latest and moment<=latest[month][0]:
            raise ValueError("Pending membership timestamp conflict")
        latest[month]=(moment,stamp,entries)
    months, known, unknown, counts = {}, {}, set(), {}
    for r in monthly[1:]:
        if not any(r): continue
        month=rowvalue(r,0)
        if not (MONTH.fullmatch(month) or month=="UNSCHEDULED") or month in months:
            raise ValueError("Duplicate or invalid revenue month")
        months[month]=r
        if month not in latest or rowvalue(r,11)!=latest[month][1]:
            raise ValueError("Pending membership snapshot mismatch")
        entries=latest[month][2]
        if (len(entries)!=exact_nonnegative(r,6) or
            sum(v is None for v in entries.values())!=exact_nonnegative(r,7) or
            sum(v for v in entries.values() if v is not None)!=exact_nonnegative(r,2)):
            raise ValueError("Pending membership totals mismatch")
        if exact_nonnegative(r,12)!=exact_nonnegative(r,1)+exact_nonnegative(r,2):
            raise ValueError("Revenue Actual+Pending parity invalid")
        for k,v in entries.items():
            if k in known or k in unknown:
                raise ValueError("Duplicate pending installment across months")
            if v is None:
                unknown.add(k)
            else:
                known[k]=(month,v)
        counts[month]=sum(v is not None for v in entries.values())
    if set(months)!=set(latest):
        raise ValueError("Pending membership month scope mismatch")
    original, ledger_ids, watches = {}, set(), {}
    for r in ledger[1:]:
        if not any(r): continue
        stmt=rowvalue(r,14)
        if stmt:
            if stmt in ledger_ids:
                raise ValueError("Missing/duplicate pending Statement installment ID")
            ledger_ids.add(stmt)
        if stmt in unknown and rowvalue(r,7):
            raise ValueError("Unknown pending Statement already has Invoice ID")
        if rowvalue(r,11)!="PENDING_VERIFIED_NOT_ACTUAL":
            continue
        if not STATEMENT.fullmatch(stmt) or stmt in original:
            raise ValueError("Missing/duplicate pending Statement installment ID")
        if rowvalue(r,7):
            raise ValueError("Pending Statement already has Invoice ID")
        date=rowvalue(r,4)
        if not date or not re.match(r"^\d{4}-\d{2}-\d{2}",date):
            raise ValueError("Pending Statement date invalid")
        month=dateparse(date).astimezone(KST).strftime("%Y-%m")
        amount=exact_nonnegative(r,5)
        if amount==0:
            raise ValueError("Nonpositive verified pending amount")
        original[stmt]=(month,amount)
        watches[stmt]=rowvalue(r,16)
    if original!=known:
        raise ValueError("Pending original Statement membership/month/amount mismatch")
    return months, counts, watches, len(unknown)


def audit_revenue(monthly,ledger,fx_sheet,membership,now):
    months, counts, watches, unknown_count = pending_month_parity(monthly,ledger,membership)
    if len(fx_sheet)<2 or rowvalue(fx_sheet[1],0)!="Reporting FX KRW per USD":
        raise ValueError("Reporting FX setting missing")
    import math
    fx=float(rowvalue(fx_sheet[1],1))
    if not math.isfinite(fx) or fx<=0:
        raise ValueError("Nonpositive reporting FX")
    current=now.astimezone(KST).strftime("%Y-%m")
    target=months.get(current)
    if not target:
        raise ValueError("No current-month Revenue snapshot")
    actual,pending,forecast=[exact_nonnegative(target,i) for i in (1,2,3)]
    verified=exact_nonnegative(target,12)
    k= float(rowvalue(target,15))
    if not math.isfinite(k) or abs(k-(verified/fx/1000))>0.002:
        raise ValueError("Reporting FX kUSD parity invalid")
    assert_fresh(rowvalue(target,11),now)
    warnings=[]
    overdue=sum(x=="AUTO_ISSUE_OVERDUE_REVIEW" for x in watches.values())
    if overdue:
        warnings.append("Original invoice evidence still required for overdue Statements")
    if unknown_count:
        warnings.append("Unknown pending amounts remain uncertified")
    partial=exact_nonnegative(target,9)
    if partial:
        warnings.append("Partial invoice allocation reviews not finalized")
    return {
        "track":"revenue","result":"PASS_WITH_REVIEW" if warnings else "PASS",
        "month":current,"invoice_actual_krw":actual,"verified_pending_krw":pending,
        "verified_billing_krw":verified,"forecast_separate_krw":forecast,
        "pending_installments":counts[current],"overdue_review":overdue,
        "all_months_verified_pending_installments":sum(counts.values()),
        "all_months_unknown_pending_installments":unknown_count,
        "pending_months_checked":len(months),
        "scope":"DERIVED_LEDGER_MEMBERSHIP_PARITY_NOT_ORIGINAL_IMAP_PROOF",
        "partial_allocation_reviews":partial,"reporting_fx_krw_usd":fx,
        "warnings":warnings
    }


def read_google(ranges):
    secret=os.environ.get("CKD_DRIVE_SA_JSON")
    if not secret:
        raise ValueError("Missing CKD_DRIVE_SA_JSON (not a success)")
    config=json.loads(secret)
    creds=service_account.Credentials.from_service_account_info(config,
        scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
    session=AuthorizedSession(creds)
    reply=session.get(
        "https://sheets.googleapis.com/v4/spreadsheets/"+SHEET+"/values:batchGet",
        params=[("ranges",r) for r in ranges]+[("valueRenderOption","FORMATTED_VALUE")],
        timeout=45)
    reply.raise_for_status()
    found=reply.json().get("valueRanges",[])
    if len(found)!=len(ranges):
        raise ValueError("Google Sheet range response incomplete")
    return [part.get("values",[]) for part in found]


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("track",choices=("lead","revenue"))
    args=parser.parse_args()
    now=dt.datetime.now(KST)
    if args.track=="lead":
        v=read_google(LEAD_AUDIT_RANGES)
        result=audit_lead(*v,now)
    else:
        v=read_google(REVENUE_AUDIT_RANGES)
        result=audit_revenue(*v,now)
        if v!=read_google(REVENUE_AUDIT_RANGES):
            raise ValueError("Revenue audit source snapshot changed")
    output=Path("audit-results")
    output.mkdir(exist_ok=True)
    (output/(args.track+".json")).write_text(
        json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print("PARALLEL_AUDIT_RESULT="+json.dumps(result,ensure_ascii=False))


if __name__=="__main__":
    main()
