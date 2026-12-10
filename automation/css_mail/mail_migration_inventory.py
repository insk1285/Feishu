#!/usr/bin/env python3
"""Read-only mail migration inventory. No raw messages are modified."""
import json
import os
import re
import sys
import urllib.parse
import datetime as dt
import time
from email.utils import parsedate_to_datetime
from collections import Counter
from requests.exceptions import RequestException
from google.oauth2 import service_account
from google.auth.transport.requests import AuthorizedSession
from mail_keyed_read import read_keyed_rows

BOOK=os.getenv("CSS_SHEET_ID","1753nq7_zX-6ae7srmJryHrFECEG5L9Mjf7JvjrbFxVY")
# A local reader budget, not a reservation of shared Google quota.
READ_INTERVAL_SECONDS=2
QUOTA_COOLDOWN_SECONDS=65
MAX_RETRY_AFTER_SECONDS=120
MAX_ATTEMPTS=3


class InventoryReadError(RuntimeError):
    """Controlled diagnostic; never include a URL, response body or mail data."""


def quota_delay(response):
    raw=response.headers.get("Retry-After")
    if raw is None or raw=="":
        return QUOTA_COOLDOWN_SECONDS
    if not isinstance(raw,str) or len(raw)>100:
        raise InventoryReadError("RETRY_AFTER_INVALID")
    try:
        if raw.isascii() and raw.isdigit():
            seconds=int(raw)
        else:
            until=parsedate_to_datetime(raw)
            if until.tzinfo is None:
                raise ValueError("timezone")
            seconds=(until-dt.datetime.now(dt.timezone.utc)).total_seconds()
    except (ValueError,TypeError,OverflowError):
        raise InventoryReadError("RETRY_AFTER_INVALID") from None
    delay=max(QUOTA_COOLDOWN_SECONDS,seconds)
    if delay>MAX_RETRY_AFTER_SECONDS:
        raise InventoryReadError("RETRY_AFTER_BOUND")
    return delay


def fetch(session,tab,area,*,value_render_option=None):
    address=urllib.parse.quote("'"+tab+"'!"+area,safe="")
    url="https://sheets.googleapis.com/v4/spreadsheets/"+BOOK+"/values/"+address
    if value_render_option is not None:
        if value_render_option!="FORMULA":
            raise InventoryReadError("RENDER_OPTION_INVALID")
        url+="?valueRenderOption=FORMULA"
    for attempt in range(MAX_ATTEMPTS):
        # Pace actual GETs, including retries; the keyed reader is sequential.
        time.sleep(READ_INTERVAL_SECONDS)
        try:
            r=session.get(url,timeout=90)
        except RequestException:
            raise InventoryReadError("TRANSPORT_FAILED") from None
        if r.status_code==429 and attempt+1<MAX_ATTEMPTS:
            delay=quota_delay(r)
            print("CSS_MAIL_INVENTORY_QUOTA_RETRY attempt="+str(attempt+1)
                  +" wait_seconds="+str(round(delay,1)),flush=True)
            time.sleep(delay)
            continue
        if not r.ok:
            raise InventoryReadError("HTTP_"+str(r.status_code))
        try:
            payload=r.json()
            values=payload.get("values",[])
        except (ValueError,AttributeError,TypeError):
            raise InventoryReadError("INVALID_RESPONSE") from None
        if not isinstance(values,list):
            raise InventoryReadError("INVALID_RESPONSE")
        return values
    raise InventoryReadError("RETRY_EXHAUSTED")
def value(row,i):
    return str(row[i]).strip() if len(row)>i and row[i] is not None else ""
def run():
    creds=service_account.Credentials.from_service_account_info(json.loads(os.environ["CKD_DRIVE_SA_JSON"]),scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
    session=AuthorizedSession(creds)
    old=read_keyed_rows(lambda tab,area:fetch(session,tab,area),"All Emails","N")
    new=read_keyed_rows(lambda tab,area:fetch(session,tab,area),"CSS Git Ingest","R")
    if not old or old[0][:3]!=["uid","message_id","received_at"]:raise RuntimeError("LEGACY_SCHEMA_CHANGED")
    if not new or new[0][:5]!=["ingest_key","message_id","imap_uid","folder","uidvalidity"]:raise RuntimeError("STAGING_SCHEMA_CHANGED")
    legacy=[r for r in old[1:] if value(r,0)]
    staging=[r for r in new[1:] if value(r,0)]
    old_ids={value(r,1).strip().lower() for r in legacy if value(r,1)}
    new_ids={value(r,1).strip().lower() for r in staging if value(r,1)}
    old_attachments=sum(bool(value(r,9)) for r in legacy)
    old_invoice_attachments=sum(bool(re.search(r"TAX\s*INVOICE",value(r,9),re.I)) for r in legacy)
    malformed=sum(not re.fullmatch(r"[^|]+\|[0-9]+\|[0-9]+",value(r,0)) for r in staging)
    keys=[value(r,0) for r in staging]
    report={
        "legacy_rows":len(legacy),"staging_rows":len(staging),
        "legacy_distinct_message_ids":len(old_ids),"staging_distinct_message_ids":len(new_ids),
        "shared_message_ids":len(old_ids & new_ids),"legacy_only_message_ids":len(old_ids-new_ids),
        "staging_only_message_ids":len(new_ids-old_ids),
        "legacy_rows_with_attachments":old_attachments,
        "legacy_rows_with_invoice_attachments":old_invoice_attachments,
        "staging_duplicate_ingest_keys":len(keys)-len(set(keys)),
        "staging_malformed_ingest_keys":malformed,
        "legacy_missing_uidvalidity":True,
        "legacy_attachment_migration_complete":False,
        "cutover_allowed":False
    }
    print("CSS_MAIL_MIGRATION_INVENTORY "+json.dumps(report,sort_keys=True))
    if malformed or report["staging_duplicate_ingest_keys"]:return 2
    return 0
if __name__=="__main__":
    try:sys.exit(run())
    except Exception as exc:
        reason=str(exc) if isinstance(exc,InventoryReadError) else type(exc).__name__
        print("CSS_MAIL_MIGRATION_ERROR "+reason,file=sys.stderr)
        sys.exit(1)
