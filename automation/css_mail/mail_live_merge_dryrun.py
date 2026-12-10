#!/usr/bin/env python3
"""Run production canonical mail overlap plan. Strictly read-only."""
import json,os,sys
from google.oauth2 import service_account
from google.auth.transport.requests import AuthorizedSession
from mail_migration_inventory import fetch,BOOK
from mail_canonical_merge_plan import plan
from mail_keyed_read import read_keyed_rows

def main():
    cred=service_account.Credentials.from_service_account_info(json.loads(os.environ["CKD_DRIVE_SA_JSON"]),scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
    s=AuthorizedSession(cred)
    old=read_keyed_rows(lambda tab,area:fetch(s,tab,area),"All Emails","N")
    staging=read_keyed_rows(lambda tab,area:fetch(s,tab,area),"CSS Git Ingest","R")
    result=plan(old,staging)
    print("CSS_MAIL_LIVE_MERGE_PLAN "+json.dumps(result,sort_keys=True))
    if result["cutover_allowed"] or result["automatic_deletion_allowed"]:
        raise RuntimeError("UNSAFE_CUTOVER_FLAG")
    return 0
if __name__=="__main__":
    try:sys.exit(main())
    except Exception as e:
        print("CSS_MAIL_LIVE_MERGE_ERROR "+type(e).__name__+":"+str(e)[:160],file=sys.stderr)
        sys.exit(1)
