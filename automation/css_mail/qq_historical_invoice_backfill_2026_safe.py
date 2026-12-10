#!/usr/bin/env python3
"""QQ invoice evidence writer: read-only source IMAP, guarded Google Sheets outputs."""
import datetime as dt, imaplib, json, os, re, sys, urllib.parse
from collections import Counter
from email.parser import BytesParser
from email.policy import default
from invoice_fallback import corroborated_filename
from google.oauth2 import service_account
from google.auth.transport.requests import AuthorizedSession
from tax_invoice_extract import extract,bodystructure_filenames,imap_bodystructure_chunks
from qq_safe_backfill_ingest import evaluate_candidate,safe_folder_checkpoint
from qq_preview_diagnostic import summarize_uid_search_reply, prioritize_inbox_mailboxes, summarize_status_shape, summarize_isolated_control_shape, validated_uid_search, isolated_epoch_labels

SHEET=os.getenv("CSS_SHEET_ID","1753nq7_zX-6ae7srmJryHrFECEG5L9Mjf7JvjrbFxVY")
TAB=os.getenv("BACKFILL_TAB","QQ Historical Invoice Backfill")
CURSOR_TAB=os.getenv("BACKFILL_CURSOR_TAB","QQ Backfill Cursor")
AUDIT_TAB=os.getenv("BACKFILL_AUDIT_TAB","QQ Backfill Audit")
HEAD=["invoice_number","issued_month","amount_krw","amea_project_id","h_project_id","po_reference","imap_folder","imap_uid","filename","evidence","backfill_utc"]
def call(session,method,path,**kw):
    url="https://sheets.googleapis.com/v4/spreadsheets/"+SHEET+path
    resp=session.request(method,url,timeout=65,**kw)
    if not resp.ok:raise RuntimeError("SHEETS_"+str(resp.status_code)+" "+resp.text[:220])
    return resp.json() if resp.content else {}
def _valid_uidvalidity(value):
    """IMAP UIDVALIDITY is a nonzero unsigned 32-bit integer."""
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,9}", value):
        return None
    return value if int(value) <= 4294967295 else None


def resolve_uidvalidity(im, folder, diagnostic=None):
    """Require explicit, unambiguous mailbox epoch evidence; otherwise HOLD."""
    status, values = im.response("UIDVALIDITY")
    values = values or []
    if diagnostic is not None:
        diagnostic["selected_response"] = "NONEMPTY" if any(values) else "EMPTY"
    epochs = set()
    invalid = False
    for value in values:
        if value:
            raw = value.decode("ascii", "replace") if isinstance(value, bytes) else str(value)
            match = re.fullmatch(r"(?:UIDVALIDITY\s+)?([0-9]+)", raw.strip(), re.I)
            epoch = _valid_uidvalidity(match.group(1)) if match else None
            if epoch:
                epochs.add(epoch)
            else:
                invalid = True
    if len(epochs) == 1 and not invalid:
        return next(iter(epochs))
    if len(epochs) > 1:
        raise RuntimeError("UIDVALIDITY_UNAVAILABLE_AFTER_STATUS")
    quoted = '"' + folder.replace('"', '') + '"'
    status, values = im.status(quoted, "(UIDVALIDITY)")
    if diagnostic is not None:
        diagnostic["status_class"] = (
            status if isinstance(status, str) and status in ("OK", "NO", "BAD")
            else "OTHER")
        diagnostic["status_response"] = "NONEMPTY" if any(values or []) else "EMPTY"
        # Keep only structural classifications, never the raw STATUS response.
        diagnostic["status_shapes"] = sorted(summarize_status_shape(status, values))
    # Bind the final attribute list to the requested mailbox. Only INBOX
    # is case-insensitive under IMAP; other mailbox names are exact.
    if diagnostic is not None:
        diagnostic["status_detail"] = "EMPTY"
    if status == "OK":
        status_epochs = set()
        failures = set()
        for value in values or []:
            if not value:
                continue
            if not isinstance(value, (bytes, str)):
                failures.add("UNSUPPORTED_SHAPE")
                continue
            raw = value.decode("ascii", "replace") if isinstance(value, bytes) else value
            # STATUS may return several standard numeric attributes in
            # one list. Parse the complete list, not a substring or a
            # mailbox name that happens to contain the word UIDVALIDITY.
            match = re.fullmatch(r'(.+?)\s+\(([^()]*)\)\s*', raw, re.I)
            if not match:
                failures.add("MALFORMED_ATTRIBUTE")
                continue
            mailbox = match.group(1)
            if mailbox.startswith('"') and mailbox.endswith('"'):
                mailbox = mailbox[1:-1]
            elif not re.fullmatch(r'[^\s"(){}\\]+', mailbox):
                failures.add("UNSUPPORTED_SHAPE")
                continue
            # Escaped/undecodable mailbox names need independent evidence.
            if "\\" in mailbox or '"' in mailbox or "\ufffd" in mailbox:
                failures.add("UNSUPPORTED_SHAPE")
                continue
            if mailbox != folder and not (mailbox.upper() == folder.upper() == "INBOX"):
                failures.add("MAILBOX_MISMATCH")
                continue
            fields = match.group(2).split()
            attrs = {}
            allowed = {"MESSAGES", "RECENT", "UIDNEXT", "UIDVALIDITY",
                       "UNSEEN", "HIGHESTMODSEQ", "SIZE", "DELETED"}
            if not fields or len(fields) % 2:
                failures.add("MALFORMED_ATTRIBUTE")
                continue
            for name, value in zip(fields[::2], fields[1::2]):
                name = name.upper()
                if name not in allowed or name in attrs or not re.fullmatch(r"[0-9]+", value):
                    failures.add("MALFORMED_ATTRIBUTE")
                    break
                attrs[name] = value
            else:
                if "UIDVALIDITY" not in attrs:
                    failures.add("ATTRIBUTE_ABSENT")
                    continue
                epoch = _valid_uidvalidity(attrs["UIDVALIDITY"])
                if epoch:
                    status_epochs.add(epoch)
                else:
                    failures.add("INVALID_EPOCH")
                continue
            # A partially parsed list must never provide epoch evidence.
            continue
        if len(status_epochs) > 1 or (epochs and status_epochs and epochs != status_epochs):
            failures.add("EPOCH_CONFLICT")
        if len(status_epochs) == 1 and not failures:
            return next(iter(status_epochs))
        if diagnostic is not None:
            diagnostic["status_detail"] = (
                next(iter(failures)) if len(failures) == 1 else
                "MULTIPLE_FAILURES" if failures else "EMPTY")
    elif diagnostic is not None:
        diagnostic["status_detail"] = "STATUS_NOT_OK"
    raise RuntimeError("UIDVALIDITY_UNAVAILABLE_AFTER_STATUS")

def probe_noselect_isolated(folder):
    """Fresh authenticated session, no prior selected mailbox; diagnostic only."""
    labels=[]
    try:
        with imaplib.IMAP4_SSL("imap.exmail.qq.com",993,timeout=20) as probe:
            status,_=probe.login(os.environ["CSS_QQ_MAIL_ADDRESS"],os.environ["CSS_QQ_MAIL_AUTH_CODE"])
            if status!="OK":
                return ["NOSELECT_ISOLATED_AUTH_UNVERIFIED"]
            status,_=probe.select('"'+folder.replace('"','')+'"',readonly=True)
            if status!="OK":
                return ["NOSELECT_ISOLATED_SELECT_REJECTED"]
            labels.append("NOSELECT_ISOLATED_SELECT_OK")
            epoch_diag={}
            try:
                resolve_uidvalidity(probe,folder,epoch_diag)
            except RuntimeError as exc:
                if str(exc)!="UIDVALIDITY_UNAVAILABLE_AFTER_STATUS":
                    raise
                labels.append("NOSELECT_ISOLATED_EPOCH_UNAVAILABLE")
                labels.extend(isolated_epoch_labels(epoch_diag))
            else:
                labels.append("NOSELECT_ISOLATED_EPOCH_AVAILABLE")
            status,rows=probe.uid("SEARCH",None,"NOT","ALL")
            labels.extend(summarize_isolated_control_shape(status, rows))
            try:
                control=validated_uid_search(status,rows)
            except ValueError:
                labels.append("NOSELECT_ISOLATED_CONTROL_UNVERIFIED")
            else:
                labels.append("NOSELECT_ISOLATED_CONTROL_NONEMPTY" if control
                              else "NOSELECT_ISOLATED_CONTROL_EMPTY")
    except (imaplib.IMAP4.error,OSError,ValueError,TypeError,RuntimeError):
        labels.append("NOSELECT_ISOLATED_PROBE_ERROR")
    return labels


CANDIDATE_SINK_CLASSES = ("extract_only", "revenue_base_only", "both_sinks",
                          "absent_from_both", "amount_conflict", "unsupported_invoice_id")


def candidate_sink_summary(candidates, extracted, revenue):
    """Membership only, not issuance proof or permission to replay."""
    from annual_gap_membership_audit import index, gross_krw, value
    if len(extracted)>=10001 or len(revenue)>=10001:
        raise ValueError("CANDIDATE_SINK_RANGE_CAP")
    e=index(extracted,0,1,{0:"invoice_number",1:"amount_krw"})
    r=index(revenue,0,3,{0:"Invoice No",3:"Revenue KRW (Tax Invoice)"})
    counts=dict.fromkeys(CANDIDATE_SINK_CLASSES,0)
    for inv,row in candidates.items():
        if not re.fullmatch(r"209126\d{6}",inv):
            counts["unsupported_invoice_id"]+=1
            continue
        amount=gross_krw(value(row,2))
        if ((inv in e and gross_krw(value(e[inv],1))!=amount) or
            (inv in r and gross_krw(value(r[inv],3))!=amount)):
            label="amount_conflict"
        elif inv in e and inv in r:
            label="both_sinks"
        elif inv in e:
            label="extract_only"
        elif inv in r:
            label="revenue_base_only"
        else:
            label="absent_from_both"
        counts[label]+=1
    return counts


def read_candidate_sinks(session):
    from unified_followup_sync import DST,get
    return (get(session,SHEET,"CSS Tax Invoice Extract","A1:L10001"),
            get(session,DST,"Revenue Invoice Base","A1:R10001"),
            get(session,SHEET,"CSS Tax Invoice List","A1:N10001"),
            get(session,DST,"CSS Invoice Gap Review","A1:L10001"),
            get(session,DST,"BI Revenue Lifecycle Monthly","A1:L1001"),
            get(session,DST,"BI Revenue Net VAT Monthly","A1:I1001"))


def candidate_monthly_summary(candidates, extracted, revenue, canonical, gaps, monthly, net):
    """Exact overlap with the annual audit; never a new revenue authorization."""
    from annual_gap_membership_audit import index, gross_krw, value, covered_monthly_membership
    if any(len(rows)>=10001 for rows in (extracted,revenue,canonical,gaps)) or any(
            len(rows)>=1001 for rows in (monthly,net)):
        raise ValueError("CANDIDATE_MONTHLY_RANGE_CAP")
    e=index(extracted,0,1,{0:"invoice_number",1:"amount_krw",5:"attachment_filename",
                          6:"subject",7:"received_at",8:"imap_uid",10:"validation_status"})
    r=index(revenue,0,3,{0:"Invoice No",3:"Revenue KRW (Tax Invoice)"})
    c=index(canonical,2,3,{0:"invoice_month",2:"invoice_number",3:"amount_krw"})
    g=index(gaps,0,2,{0:"Invoice Number",1:"Issue Month",2:"Gross KRW (VAT incl)",
                     7:"Review Classification",8:"Owner Verified"})
    verified=covered_monthly_membership(e,monthly,net)
    counts=dict.fromkeys(("covered_annual_gap_member","covered_other",
                          "not_covered","identity_or_amount_hold"),0)
    months=dict.fromkeys(("2026-10","2026-11","2026-12","other"),0)
    for inv,row in candidates.items():
        if not re.fullmatch(r"209126\d{6}",inv):
            counts["identity_or_amount_hold"]+=1
            continue
        amount=gross_krw(value(row,2))
        if any(inv in table and gross_krw(value(table[inv],col))!=amount
               for table,col in ((e,1),(r,3),(c,3),(g,2))):
            counts["identity_or_amount_hold"]+=1
        elif inv not in verified:
            counts["not_covered"]+=1
        else:
            counts["covered_annual_gap_member" if inv in g and inv not in c and inv not in r
                   else "covered_other"]+=1
            month=verified[inv][0]
            months[month if month in months else "other"]+=1
    return {"classification":counts,"covered_month_counts":months}


def preview_candidate_membership(session,candidates,expected):
    result={"candidate_count":expected,"status":"UNVERIFIED",
            "reason":"COUNT_MISMATCH"}
    if len(candidates)!=expected:
        return result
    if not candidates:
        return {"candidate_count":0,"status":"NO_CANDIDATES"}
    try:
        before=read_candidate_sinks(session)
        counts=candidate_sink_summary(candidates,*before[:2])
        monthly={"status":"UNVERIFIED","reason":"MONTHLY_PARITY_OR_SCHEMA"}
        try:
            monthly={"status":"DIAGNOSTIC_ONLY",**candidate_monthly_summary(candidates,*before)}
        except Exception:
            # Sink membership is still independently useful; no claim of monthly parity.
            pass
        after=read_candidate_sinks(session)
        if before!=after:
            result["reason"]="SOURCE_DRIFT"
            return result
    except Exception:
        # Do not include raw errors, ranges, identifiers or financial values.
        result["reason"]="SOURCE_READ_OR_SCHEMA"
        return result
    return {"candidate_count":expected,"status":"DIAGNOSTIC_ONLY",
            "classification":counts,"monthly":monthly}


def google_sheet_scopes(mode):
    """PREVIEW must use a read-only OAuth token, even for a writer SA."""
    if mode=="PREVIEW":
        return ["https://www.googleapis.com/auth/spreadsheets.readonly"]
    if mode=="APPLY":
        # Only historical non-2026 routes can reach this; the separate
        # hard-HOLD guard rejects 2026 before tokens are requested.
        return ["https://www.googleapis.com/auth/spreadsheets"]
    raise RuntimeError("BACKFILL_WRITE_MODE_INVALID")


def guard_2026_stage_apply(mode, year, tab):
    """Permanent fail-closed 2026 source gate until approved atomic writer exists.

    No environment variable, workflow dispatch input or review-sheet text may
    bypass this. This guard must be revised in a separately approved PR only
    after authenticated per-case consent, all-writer exclusion and receipts.
    It is intentionally checked before any service-account or IMAP access.
    """
    if mode=="APPLY" and (year==2026 or tab=="QQ 2026 Invoice Backfill"):
        raise RuntimeError("QQ_2026_APPLY_HARD_HOLD_WRITER_EXCLUSION_UNVERIFIED")


def main():
    mode=os.getenv("BACKFILL_WRITE_MODE","PREVIEW").strip().upper()
    if mode not in ("PREVIEW","APPLY"):
        raise RuntimeError("BACKFILL_WRITE_MODE_INVALID")
    if mode=="APPLY" and os.getenv("BACKFILL_STAGE_WRITES_APPROVED","")!="YES":
        raise RuntimeError("BACKFILL_WRITER_APPROVAL_GATE")
    try:
        requested_year=int(os.getenv("BACKFILL_YEAR","2025"))
    except ValueError:
        raise RuntimeError("BACKFILL_YEAR_INVALID") from None
    guard_2026_stage_apply(mode,requested_year,TAB)
    print("QQ_SAFE_STAGE=START",flush=True)
    cred=service_account.Credentials.from_service_account_info(
        json.loads(os.environ["CKD_DRIVE_SA_JSON"]),
        scopes=google_sheet_scopes(mode))
    s=AuthorizedSession(cred)
    print("QQ_SAFE_STAGE=SHEETS_AUTH_READY",flush=True)
    meta=call(s,"GET","?fields=sheets.properties.title")
    print("QQ_SAFE_STAGE=SHEETS_METADATA_LOADED",flush=True)
    if TAB not in {x["properties"]["title"] for x in meta["sheets"]}:
        if mode=="PREVIEW":
            raise RuntimeError("BACKFILL_PREVIEW_SOURCE_TAB_MISSING")
        call(s,"POST",":batchUpdate",json={"requests":[{"addSheet":{"properties":{"title":TAB,"gridProperties":{"rowCount":3000,"columnCount":12,"frozenRowCount":1}}}}]})
    quote=lambda rng:urllib.parse.quote("'"+TAB+"'!"+rng,safe="")
    old=call(s,"GET","/values/"+quote("A1:K10000")).get("values",[])
    print("QQ_SAFE_STAGE=STAGING_SOURCE_LOADED",flush=True)
    if old and old[0]!=HEAD:raise RuntimeError("BACKFILL_HEADER_MISMATCH")
    by_invoice={str(row[0]):row for row in old[1:] if row and row[0]}
    year=requested_year
    # Checkpoint per year, folder, and UIDVALIDITY to avoid repeated capped scans.
    tabs={x["properties"]["title"] for x in meta["sheets"]}
    for tab in (CURSOR_TAB,AUDIT_TAB):
        if tab not in tabs:
            if mode=="PREVIEW":
                raise RuntimeError("BACKFILL_PREVIEW_AUDIT_TAB_MISSING")
            call(s,"POST",":batchUpdate",json={"requests":[{"addSheet":{"properties":{"title":tab,"gridProperties":{"rowCount":1000,"columnCount":8,"frozenRowCount":1}}}}]})
    def read_tab(tab,area):
        address=urllib.parse.quote("'"+tab+"'!"+area,safe="")
        return call(s,"GET","/values/"+address).get("values",[])
    cursor_header=["year","folder","uidvalidity","last_uid","updated_utc"]
    history=read_tab(CURSOR_TAB,"A1:E1000")
    if history and history[0]!=cursor_header:raise RuntimeError("CURSOR_SCHEMA_MISMATCH")
    cursors={(int(row[0]),row[1]):row[:5] for row in history[1:] if len(row)>=4 and row[0].isdigit() and row[3].isdigit()}
    audit_header=["year","last_run_utc","status","candidates","scanned","filename_candidates","parsed_invoices","new_invoices"]
    audits=read_tab(AUDIT_TAB,"A1:H1000")
    if audits and audits[0]!=audit_header:raise RuntimeError("AUDIT_SCHEMA_MISMATCH")
    audit_by_year={str(row[0]):row for row in audits[1:] if row and row[0]}
    print("QQ_SAFE_STAGE=CURSOR_AUDIT_LOADED",flush=True)

    # Verified source evidence is available independently of QQ BODYSTRUCTURE:
    # preserve existing invoices, and skip already-reconciled IMAP UIDs.
    # Existing historical rows were already validated; avoid refetching them.
    # These UID hints never advance the cursor and do not imply full coverage.
    known_uids={(str(r[6]),str(r[7])) for r in by_invoice.values()
                if len(r)>7 and r[6] and str(r[7]).isdigit()}
    seeded=0
    if year==2026:
        # The canonical legacy invoice ledger covers Jan-Oct 2026; the newer
        # CSS Tax Invoice Extract is only a partial 90-row derived view.
        source=call(s,"GET","/values/"+urllib.parse.quote("'CSS Tax Invoice List'!A1:N1000",safe="")).get("values",[])
        fields=source[0] if source else []
        for values in source[1:]:
            item=dict(zip(fields,values))
            inv=str(item.get("invoice_number","")).strip()
            month=str(item.get("invoice_month","")).strip()
            amount=re.sub(r"[^0-9]","",str(item.get("amount_krw","")))
            if not (inv and month.startswith("2026-") and amount.isdigit()):continue
            source_uid=str(item.get("uid","")).strip()
            folder,_,uid=source_uid.partition(":")
            folder="INBOX" if folder.lower()=="inbox" else folder
            if folder and uid:known_uids.add((folder,uid))
            if inv in by_invoice:
                if len(by_invoice[inv])>2 and str(by_invoice[inv][2])!=amount:
                    raise RuntimeError("VERIFIED_SEED_AMOUNT_CONFLICT")
                continue
            by_invoice[inv]=[inv,month,amount,item.get("project_id",""),
                item.get("h_project_number",""),item.get("po_reference",""),
                folder,uid,item.get("attachment_filename",""),
                "CSS_TAX_INVOICE_LIST_VERIFIED_LEGACY",dt.datetime.now(dt.timezone.utc).isoformat()]
            seeded+=1
        print("QQ_BACKFILL_SEEDED year=2026 verified_existing="+str(seeded)+
              " known_uids="+str(len(known_uids)),flush=True)
        # Never write seeded evidence before IMAP preflight and source review.
        # Persist the merged in-memory rows once, before the safe cursor.
    print("QQ_SAFE_STAGE=LEGACY_SEED_RECONCILED",flush=True)
    seed_ids=set(by_invoice) if mode=="PREVIEW" and year==2026 else set()
    scanned=0; matches=0; fetched=0; folders=0; filename_candidates=0; filename_parsed=0
    limit=int(os.getenv("BACKFILL_MAX_MATCHES","2500"))
    unfinished=False; prior_skipped=0; last_by_folder={}
    reject_reasons=Counter()
    fallback_matched=0
    no_uidvalidity_folders=0
    preview_block_reasons=Counter()

    with imaplib.IMAP4_SSL("imap.exmail.qq.com",993,timeout=60) as im:
        im.login(os.environ["CSS_QQ_MAIL_ADDRESS"],os.environ["CSS_QQ_MAIL_AUTH_CODE"])
        print("QQ_SAFE_STAGE=IMAP_AUTHENTICATED",flush=True)
        status,listing=im.list()
        if status!="OK":raise RuntimeError("IMAP_LIST_FAILED")
        print("QQ_SAFE_STAGE=IMAP_MAILBOXES_LISTED",flush=True)
        names=[]
        mailbox_flags={}
        for item in listing or []:
            line=item.decode("utf-8","replace")
            mt=re.search(r' (?:"([^"]+)"|([^ "]+))$',line)
            if mt:
                name=mt.group(1) or mt.group(2)
                names.append(name)
                flags=re.match(r'^\(([^()]*)\)',line)
                mailbox_flags[name]=set(flags.group(1).lower().split()) if flags else set()
        # On historical backfills, prioritize INBOX over Sent Messages: source
        # invoice notifications arrive inbound; a capped scan must not spend
        # the entire run on outgoing quotations or statements.
        # Inspect INBOX before other mailboxes for both 2025 and 2026.
        # Keep scanning ALL other folders; any failed SEARCH stays a HOLD.
        names=prioritize_inbox_mailboxes(names)
        last_bound_search=None
        isolated_probe_attempted=False
        for folder in names:
            # A LIST-declared non-selectable mailbox must never enter the
            # primary IMAP selection/search path, even if a broken server
            # returns EXAMINE OK or a plausible epoch. Preserve full-scope HOLD.
            # Other listed folders (including descendants) remain in names.
            if (mode=="PREVIEW" and year==2026 and
                    "\\noselect" in mailbox_flags.get(folder,set())):
                unfinished=True
                preview_block_reasons["NOSELECT_LIST_QUARANTINED"]+=1
                if not isolated_probe_attempted:
                    isolated_probe_attempted=True
                    for label in probe_noselect_isolated(folder):
                        preview_block_reasons[label]+=1
                continue
            prior_bound_search=last_bound_search
            last_bound_search=None
            status,_=im.select('"'+folder.replace('"','')+'"',readonly=True)
            if status!="OK":
                # A failed EXAMINE cannot establish folder coverage.
                # Fail closed for 2026 PREVIEW; legacy APPLY is unchanged.
                preview_block_reasons["FOLDER_SELECT_SKIPPED"]+=1
                if mode=="PREVIEW" and year==2026:
                    unfinished=True
                continue
            folders+=1
            uidvalidity_probe={}
            try:
                uidvalidity=resolve_uidvalidity(im, folder, uidvalidity_probe)
            except RuntimeError as exc:
                if str(exc)!="UIDVALIDITY_UNAVAILABLE_AFTER_STATUS":raise
                uidvalidity=""
                no_uidvalidity_folders+=1
                print("QQ_BACKFILL_WARNING UIDVALIDITY unavailable; cursor disabled for folder="+str(folders),flush=True)
            old_cursor=cursors.get((year,folder))
            checkpoint=int(old_cursor[3]) if uidvalidity and old_cursor and old_cursor[2]==uidvalidity else 0
            start=f"01-Jan-{year}";end=f"01-Jan-{year+1}"
            # Broad subject search to find invoice notifications independent of sender.
            found=set()
            for phrase in ('Invoice Issued','TAX INVOICE'):
                status,found_rows=im.uid("SEARCH",None,"SINCE",start,"BEFORE",end,"SUBJECT",'"'+phrase+'"')
                strict_preview = mode=="PREVIEW" and year==2026
                if strict_preview:
                    try:
                        verified_uids=validated_uid_search(status,found_rows)
                        invalid=False
                    except ValueError:
                        invalid=True
                else:
                    invalid=status!="OK" or not found_rows or not isinstance(found_rows[0],bytes)
                if invalid:
                    # Public logs contain allowlisted classifications, not raw IMAP data.
                    summary=summarize_uid_search_reply(status,found_rows)
                    print("QQ_SAFE_SEARCH_FAILURE "+json.dumps({
                        "folder_role": "INBOX" if folder.upper()=="INBOX" else "OTHER",
                        "folder_ordinal": folders,
                        "criterion": "ISSUED" if phrase=="Invoice Issued" else "TAX",
                        **summary},sort_keys=True),flush=True)
                    raise RuntimeError("QQ_BACKFILL_SEARCH_UNAVAILABLE")
                found.update(verified_uids if strict_preview else found_rows[0].split())
            if mode=="PREVIEW" and year==2026 and uidvalidity and len(found)<=100000:
                last_bound_search=found
            matches+=len(found)
            print("QQ_BACKFILL_FOLDER folder_count="+str(folders)+" candidates="+str(len(found)),flush=True)
            eligible=[u for u in sorted(found,key=lambda x:int(x)) if int(u)>checkpoint]
            # Missing UIDVALIDITY is not an incomplete scan when this folder has no candidates.
            # For folders with candidates, retain failure until identity/cursor safety is resolved.
            if not uidvalidity and eligible:
                unfinished=True
                preview_block_reasons["UIDVALIDITY_MISSING_WITH_CANDIDATES"]+=1
                # Count skipped search candidates, not unique invoices or actual lost mail.
                preview_block_reasons["UIDVALIDITY_UNSCANNED_SEARCH_CANDIDATES"]+=len(eligible)
                # Diagnose the blocked mailbox scope without trusting an
                # unbound UID or narrowing the authoritative scan.
                if mode=="PREVIEW" and year==2026:
                    flags=mailbox_flags.get(folder,set())
                    known_flags={"\\all":"ALL","\\archive":"ARCHIVE",
                                 "\\sent":"SENT","\\trash":"TRASH",
                                 "\\junk":"JUNK","\\drafts":"DRAFTS",
                                 "\\noselect":"NOSELECT","\\nonexistent":"NONEXISTENT",
                                 "\\virtual":"VIRTUAL"}
                    roles={label for flag,label in known_flags.items() if flag in flags}
                    for role in roles or {"UNCLASSIFIED"}:
                        preview_block_reasons["BLOCKED_MAILBOX_ROLE_"+role]+=1
                    if "\\noselect" in flags:
                        # Numeric UID overlap across folders is only a diagnostic:
                        # it is never evidence of shared message identity.
                        if prior_bound_search is None:
                            preview_block_reasons["NOSELECT_PRIOR_SEARCH_UNAVAILABLE"]+=1
                        else:
                            preview_block_reasons["NOSELECT_PRIOR_NUMERIC_UID_OVERLAP"]+=len(found & prior_bound_search)
                            label=("NOSELECT_PRIOR_NUMERIC_SET_EQUAL" if found==prior_bound_search
                                   else "NOSELECT_PRIOR_NUMERIC_SET_DIFFERENT")
                            preview_block_reasons[label]+=1
                        # NOT ALL cannot match any message in a conforming
                        # SEARCH. Nonempty output indicates unreliable search
                        # semantics, not a reason to exclude this mailbox.
                        try:
                            control_status,control_rows=im.uid("SEARCH",None,"NOT","ALL")
                            if (control_status!="OK" or not isinstance(control_rows,(list,tuple))
                                or len(control_rows)!=1 or not isinstance(control_rows[0],bytes)
                                or any(not re.fullmatch(rb"[1-9][0-9]{0,9}",v)
                                       for v in control_rows[0].split())):
                                raise ValueError("NOSELECT_CONTROL_UNVERIFIED")
                            if control_rows[0].split():
                                preview_block_reasons["NOSELECT_NEGATIVE_CONTROL_NONEMPTY"]+=1
                                if not isolated_probe_attempted:
                                    isolated_probe_attempted=True
                                    for label in probe_noselect_isolated(folder):
                                        preview_block_reasons[label]+=1
                            else:
                                preview_block_reasons["NOSELECT_NEGATIVE_CONTROL_EMPTY"]+=1
                        except (imaplib.IMAP4.error,OSError,ValueError,TypeError):
                            preview_block_reasons["NOSELECT_NEGATIVE_CONTROL_UNVERIFIED"]+=1
                    try:
                        scoped=set()
                        for phrase in ('Invoice Issued','TAX INVOICE'):
                            probe_status,probe_rows=im.uid(
                                "SEARCH",None,"SINCE",start,"BEFORE",end,
                                "FROM",'"css@novogene-amea.com"',"SUBJECT",'"'+phrase+'"')
                            scoped.update(validated_uid_search(probe_status,probe_rows))
                        if not scoped.issubset(found):
                            preview_block_reasons["BLOCKED_SCOPE_SEARCH_INCONSISTENT"]+=1
                        else:
                            preview_block_reasons["BLOCKED_SCOPE_SEARCH_VERIFIED"]+=1
                            preview_block_reasons["BLOCKED_SCOPE_SENDER_SUBJECT_CANDIDATES"]+=len(scoped)
                    except (imaplib.IMAP4.error,OSError,ValueError,TypeError):
                        preview_block_reasons["BLOCKED_SCOPE_SEARCH_UNVERIFIED"]+=1
                # Independently inspect the alternate STATUS response shape,
                # only in PREVIEW and only for a blocked folder with candidates.
                # Never use this reply to recover epoch, cursor, or eligibility.
                if mode=="PREVIEW":
                    try:
                        probe_status, probe_rows=im.status(
                            '"'+folder.replace('"','')+'"',
                            "(MESSAGES UIDVALIDITY UIDNEXT)")
                        for label in summarize_status_shape(probe_status, probe_rows):
                            preview_block_reasons[label]+=1
                    except (imaplib.IMAP4.error, OSError, ValueError, TypeError):
                        preview_block_reasons["STATUS_PROBE_ERROR"]+=1
                # One bounded read-only EXAMINE retry tests whether the epoch
                # was transiently absent. Never use the result for this scan:
                # the original SEARCH was not bound to that retry's epoch.
                if mode=="PREVIEW":
                    try:
                        retry_status,_=im.select('"'+folder.replace('"','')+'"',readonly=True)
                        if retry_status!="OK":
                            preview_block_reasons["EPOCH_RESELECT_FAILED"]+=1
                        else:
                            try:
                                resolve_uidvalidity(im,folder)
                            except RuntimeError as exc:
                                if str(exc)!="UIDVALIDITY_UNAVAILABLE_AFTER_STATUS":
                                    raise
                                preview_block_reasons["EPOCH_RESELECT_UNAVAILABLE"]+=1
                            else:
                                preview_block_reasons["EPOCH_RESELECT_AVAILABLE"]+=1
                    except (imaplib.IMAP4.error,OSError,ValueError,TypeError):
                        preview_block_reasons["EPOCH_RESELECT_ERROR"]+=1
                preview_block_reasons[
                    "UIDVALIDITY_ROLE_INBOX" if folder.upper()=="INBOX"
                    else "UIDVALIDITY_ROLE_OTHER"
                ]+=1
                for label, probe_key, allowed in (
                    ("STATUS", "status_class", ("OK","NO","BAD","OTHER")),
                    ("SELECTED_RESPONSE", "selected_response", ("EMPTY","NONEMPTY")),
                    ("STATUS_RESPONSE", "status_response", ("EMPTY","NONEMPTY")),
                    ("STATUS_DETAIL", "status_detail", ("EMPTY","UNSUPPORTED_SHAPE",
                     "MALFORMED_ATTRIBUTE","ATTRIBUTE_ABSENT","MAILBOX_MISMATCH",
                     "INVALID_EPOCH","EPOCH_CONFLICT","MULTIPLE_FAILURES","STATUS_NOT_OK","UNKNOWN")),
                ):
                    value=uidvalidity_probe.get(probe_key)
                    if value not in allowed: value=allowed[-1]
                    preview_block_reasons["UIDVALIDITY_"+label+"_"+value]+=1
            prior_skipped+=len(found)-len(eligible)
            if scanned>=limit and eligible:
                unfinished=True
                preview_block_reasons["SCAN_LIMIT_AT_FOLDER_START"]+=1
            # Process the sorted source UIDs, but preserve a retryable hole
            # instead of silently advancing the cursor before FETCH/parsing.
            processed_uids=[]
            outcomes={}
            if not uidvalidity and eligible:
                unfinished=True
                continue
            # A 2026 PREVIEW folder must not influence later folders until
            # its final mailbox epoch recheck succeeds. Copy the maps (rows
            # are never mutated by evaluate_candidate); keep scan/parse
            # counters as attempted work, but roll back provisional new rows.
            prior_folder_state=None
            if mode=="PREVIEW" and year==2026:
                prior_folder_state=(by_invoice,known_uids,fetched)
                by_invoice=dict(by_invoice)
                known_uids=set(known_uids)
            for uid in eligible:
                if scanned>=limit:
                    unfinished=True
                    break
                uid_int=int(uid)
                uid_text=uid.decode("ascii")
                legacy_hint=(folder,uid_text) in known_uids
                # Legacy rows do not carry UIDVALIDITY. A reused numeric UID
                # is not current-epoch evidence. In 2026 PREVIEW, independently
                # read the original instead of trusting that shortcut.
                recheck_hint=mode=="PREVIEW" and year==2026 and legacy_hint
                already_evidenced=legacy_hint and not recheck_hint
                if recheck_hint:
                    reject_reasons["LEGACY_UID_HINT_RECHECKED"]+=1
                if not already_evidenced:
                    scanned+=1
                state, staged, diag=evaluate_candidate(
                    im,uid_text,folder,already_evidenced,
                    imap_bodystructure_chunks,bodystructure_filenames,
                    extract,corroborated_filename,by_invoice)
                if recheck_hint and state in (
                    "ORIGINAL_ISSUED_PROOF_PERSISTED",
                    "ORIGINAL_NONOFFICIAL_HEADER_VERIFIED"):
                    expected_ids={str(row[0]) for row in by_invoice.values()
                                  if len(row)>7 and (str(row[6]),str(row[7]))==(folder,uid_text)}
                    observed_ids={str(row[0]) for row in staged}
                    # A matching legacy hint must resolve to its old invoice
                    # identity, not just a valid but unrelated issued notice.
                    if not expected_ids or not expected_ids.issubset(observed_ids):
                        state="LEGACY_UID_HINT_IDENTITY_UNVERIFIED"
                        staged=[]
                processed_uids.append(uid_int)
                outcomes[uid_int]=state
                reject_reasons[state]+=1
                if "arrival_metadata_state" in diag:
                    reject_reasons["ARRIVAL_"+diag["arrival_metadata_state"]]+=1
                if state=="ORIGINAL_ISSUED_PROOF_PERSISTED":
                    # Per-message staging is atomic in memory: if any
                    # attachment conflicts, none of its invoice rows are added.
                    for row in staged:
                        filename_candidates+=1
                        filename_parsed+=1
                        if row[9]=="SUBJECT_CORROBORATED_FILENAME":
                            fallback_matched+=1
                        if row[0] not in by_invoice:
                            by_invoice[row[0]]=row
                            fetched+=1
                    known_uids.add((folder,uid_text))
                if state not in (
                    "KNOWN_UID_WITH_VALID_EVIDENCE",
                    "ORIGINAL_ISSUED_PROOF_PERSISTED",
                    "ORIGINAL_NONOFFICIAL_HEADER_VERIFIED"):
                    unfinished=True
                    preview_block_reasons["UNRESOLVED_SOURCE_UID"]+=1
                    # Stop at the first unresolved UID. Later UID successes
                    # must not move the durable cursor across this gap.
                    break
            # PREVIEW is evidence only: independently reselect the mailbox
            # after SEARCH/FETCH before reporting a clean epoch-bound scan.
            # Do not change the legacy APPLY path or persist any checkpoint.
            if mode=="PREVIEW" and uidvalidity:
                try:
                    final_status,_=im.select('"'+folder.replace('"','')+'"',readonly=True)
                    final_epoch=resolve_uidvalidity(im,folder) if final_status=="OK" else None
                except (imaplib.IMAP4.error,OSError,ValueError,TypeError,RuntimeError):
                    final_epoch=None
                if not final_epoch or final_epoch!=uidvalidity:
                    unfinished=True
                    preview_block_reasons[
                        "FINAL_EPOCH_UNAVAILABLE" if not final_epoch else "FINAL_EPOCH_CHANGED"
                    ]+=1
                    # Discard provisional rows and hints before the next
                    # independently selected folder. A stale epoch must not
                    # create false duplicates or amount conflicts there.
                    if prior_folder_state is not None:
                        previous_rows,previous_hints,previous_fetched=prior_folder_state
                        preview_block_reasons["FINAL_EPOCH_DISCARDED_NEW_CANDIDATES"]+=(
                            fetched-previous_fetched)
                        by_invoice,known_uids,fetched=(
                            previous_rows,previous_hints,previous_fetched)
                        last_bound_search=None
                    # Never propose a cursor for a folder with unstable identity.
                    continue
            if processed_uids:
                decision=safe_folder_checkpoint(checkpoint,processed_uids,outcomes)
                if decision["checkpoint_safe"]>checkpoint:
                    last_by_folder[folder]=(
                        uidvalidity,decision["checkpoint_safe"])
                if decision["blocked"]:
                    unfinished=True
                    preview_block_reasons["CONSERVATIVE_CHECKPOINT_BLOCKED"]+=1
            if scanned>=limit and len(processed_uids)<len(eligible):
                unfinished=True
                preview_block_reasons["SCAN_LIMIT_INCOMPLETE"]+=1
        im.logout()
    print("QQ_SAFE_STAGE=SOURCE_SCAN_FINISHED",flush=True)
    print("QQ_BACKFILL_BLOCK_DIAGNOSTIC "+json.dumps(dict(sorted(preview_block_reasons.items())),sort_keys=True),flush=True)
    print("QQ_BACKFILL_PARSER_DIAGNOSTIC "+json.dumps(dict(sorted(reject_reasons.items())),sort_keys=True)+" fallback_verified="+str(fallback_matched),flush=True)
    print("QQ_BACKFILL_DIAGNOSTIC year="+str(year)+" folders="+str(folders)+" matches="+str(matches)+" scanned="+str(scanned)+" attachment_candidates="+str(filename_candidates)+" parsed_invoices="+str(filename_parsed)+" new="+str(fetched),flush=True)
    if not by_invoice and (matches==0 or (scanned>0 and filename_parsed==0)):
        raise RuntimeError("QQ_BACKFILL_NO_INVOICE_EVIDENCE_CHECK_SUBJECT_SEARCH_OR_BODYSTRUCTURE")
    values=[HEAD]+list(by_invoice.values())
    if len(values)>10000:raise RuntimeError("BACKFILL_ROWS_EXCEED_LIMIT")
    if mode=="PREVIEW":
        if year==2026:
            candidates={k:v for k,v in by_invoice.items() if k not in seed_ids}
            membership=preview_candidate_membership(s,candidates,fetched)
            print("QQ_PREVIEW_CANDIDATE_MEMBERSHIP "+json.dumps(membership,sort_keys=True),flush=True)
        # The scan used read-only IMAP and Sheets GET only: no JSON payload
        # contains raw invoices, customers or UID identifiers in CI output.
        print("QQ_BACKFILL_PROOF_FIRST_PREVIEW year="+str(year)+
              " scanned="+str(scanned)+
              " new_in_memory="+str(fetched)+
              " would_update_cursor_folders="+str(len(last_by_folder))+
              " blocked="+str(int(unfinished))+
              " sheet_writes=0 cursor_writes=0",flush=True)
        # A preview has not updated the QQ Backfill source or audit cursor.
        # Exit nonzero even on a clean probe so upstream chain consumers do
        # not misread it as an authoritative successful data collection.
        print("QQ_BACKFILL_PREVIEW_ONLY_NOT_COMMITTED",flush=True)
        sys.exit(2)
    call(s,"PUT","/values/"+quote("A1")+"?valueInputOption=RAW",json={"values":values})
    # Write invoice evidence first. Only then persist scan cursors and audit.
    now=dt.datetime.now(dt.timezone.utc).isoformat()
    for folder,(uidval,last_uid) in last_by_folder.items():
        cursors[(year,folder)]=[str(year),folder,uidval,str(last_uid),now]
    cursor_values=[cursor_header]+[cursors[key] for key in sorted(cursors)]
    if len(cursor_values)>1000:raise RuntimeError("CURSOR_CAPACITY")
    def sheet_a1(tab):
        return urllib.parse.quote("'"+tab+"'!A1",safe="")
    call(s,"PUT","/values/"+sheet_a1(CURSOR_TAB)+"?valueInputOption=RAW",json={"values":cursor_values})
    status_label="PARTIAL_SCAN" if unfinished else "SCAN_COMPLETE"
    audit_by_year[str(year)]=[str(year),now,status_label,matches,scanned,filename_candidates,filename_parsed,fetched]
    audit_values=[audit_header]+[audit_by_year[key] for key in sorted(audit_by_year)]
    call(s,"PUT","/values/"+sheet_a1(AUDIT_TAB)+"?valueInputOption=RAW",json={"values":audit_values})
    print("QQ_BACKFILL_"+status_label+" year="+str(year)+" folders="+str(folders)+" candidates="+str(matches)+" scanned="+str(scanned)+" new="+str(fetched)+" total="+str(len(by_invoice))+" checkpoint_folders="+str(len(last_by_folder))+" prior_skipped="+str(prior_skipped)+" missing_uidvalidity_folders="+str(no_uidvalidity_folders))
    # A partial scan must never appear as a successful complete backfill in Actions.
    # Keep persisted evidence/cursors for incremental continuation, but fail the run.
    if unfinished:
        print("QQ_BACKFILL_INCOMPLETE: audit and cursors preserved; rerun required",file=sys.stderr,flush=True)
        sys.exit(2)
if __name__=="__main__":main()
