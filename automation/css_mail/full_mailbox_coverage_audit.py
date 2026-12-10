#!/usr/bin/env python3
"""Read-only current INBOX/Sent UID audit; never modifies staging or cursors."""
import imaplib
import datetime as dt
from collections import Counter
from email import policy
from email.parser import BytesHeaderParser
from email.utils import parsedate_to_datetime
import json
import os
import re
import urllib.parse

from qq_preview_diagnostic import validated_uid_search


def selected_epoch(im, folder):
    from qq_historical_invoice_backfill_2026_safe import resolve_uidvalidity
    return resolve_uidvalidity(im, folder)


def select_readonly(im, folder, epoch_reader):
    if not folder or any(c in folder for c in ('"', '\\', '\r', '\n', '\x00')):
        raise RuntimeError("MAILBOX_NAME_UNSUPPORTED")
    status, rows = im.select('"' + folder + '"', readonly=True)
    if status != "OK":
        raise RuntimeError("SELECT_FAILED")
    if (not isinstance(rows, (list, tuple)) or len(rows) != 1
            or not isinstance(rows[0], bytes)
            or not re.fullmatch(rb"0|[1-9][0-9]{0,9}", rows[0])
            or int(rows[0]) > 4294967295):
        raise RuntimeError("SELECT_COUNT_UNVERIFIED")
    return epoch_reader(im, folder), int(rows[0])



def scoped_uid_counts(uids, folder, epoch, keys, legacy_uids):
    """Legacy UID matching is provisional; never label it verified identity."""
    exact = {u for u in uids if folder + "|" + epoch + "|" + u.decode("ascii") in keys}
    provisional = {u for u in uids if u.decode("ascii") in legacy_uids}
    return {"imap_total": len(uids), "staging_exact": len(exact),
            "legacy_only_provisional": len(provisional - exact),
            "unmatched_both": len(uids - exact - provisional)}


def read_scoped_uids(im, all_uids, criteria):
    status, rows = im.uid("SEARCH", None, *criteria)
    found = validated_uid_search(status, rows)
    if not found.issubset(all_uids):
        raise RuntimeError("SCOPED_UID_NOT_IN_FULL_SET")
    status, rows = im.uid("SEARCH", None, *criteria)
    if validated_uid_search(status, rows) != found:
        raise RuntimeError("SCOPED_UID_SET_CHANGED")
    return found


def imap_day(day):
    months = ("Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec")
    return f"{day.day:02d}-{months[day.month-1]}-{day.year:04d}"


def audit_scopes(today, role):
    # IMAP SINCE/BEFORE use server INTERNALDATE calendar dates, not Date headers.
    start = today - dt.timedelta(days=(today.weekday()-4)%7)
    scopes = {"internaldate_2026": ("SINCE", "01-Jan-2026", "BEFORE", "01-Jan-2027")}
    if role == "INBOX":
        scopes["current_week_approval_subject"] = (
            "SINCE", imap_day(start), "BEFORE", imap_day(start+dt.timedelta(days=7)),
            "SUBJECT", '"For Approval Quotation Alert"')
    return scopes



KST = dt.timezone(dt.timedelta(hours=9))
APPROVAL_SUBJECT = re.compile(r"for\s+approval\s+quotation\s+alert", re.I)
HEADER_LIMIT = 100
WEEK_HEADER_LIMIT = 512
HEADER_BATCH = 25
HEADER_FETCH = "(UID INTERNALDATE BODY.PEEK[HEADER.FIELDS (DATE SUBJECT)])"


def search_intersection_counts(combined, dates, subjects):
    independent = dates & subjects
    return {"combined": len(combined), "independent_intersection": len(independent),
            "combined_only": len(combined-independent),
            "intersection_only": len(independent-combined),
            "state": "MATCH" if combined == independent else "SEARCH_CRITERIA_REVIEW"}


def header_observation(im, uid, start, end):
    """Read only Date and Subject, never log headers or identifiers."""
    status, rows = im.uid("FETCH", uid, HEADER_FETCH)
    if status != "OK" or not isinstance(rows, (list, tuple)):
        return "FETCH_UNAVAILABLE"
    literals = [r for r in rows if isinstance(r, tuple)]
    if len(literals) != 1 or len(literals[0]) != 2:
        return "FETCH_SHAPE_REVIEW"
    return classify_header(uid, *literals[0], start, end)


def classify_header(uid, meta, raw, start, end):
    if not isinstance(meta, bytes) or not isinstance(raw, bytes) or len(raw) > 32768:
        return "FETCH_SHAPE_REVIEW"
    bound = re.findall(rb"\bUID ([1-9][0-9]*)\b", meta)
    internal = re.findall(rb'\bINTERNALDATE "([^"]+)"', meta)
    if bound != [uid] or len(internal) != 1:
        return "FETCH_IDENTITY_REVIEW"
    try:
        arrival = dt.datetime.strptime(internal[0].decode("ascii"), "%d-%b-%Y %H:%M:%S %z")
        h = BytesHeaderParser(policy=policy.default).parsebytes(raw)
        dates = h.get_all("Date", [])
        subjects = h.get_all("Subject", [])
        if len(dates) != 1 or len(subjects) != 1:
            return "HEADER_MISSING_OR_DUPLICATE"
        date = parsedate_to_datetime(str(dates[0]))
        if date is None or date.tzinfo is None:
            return "HEADER_DATE_UNVERIFIED"
        subject_match = bool(APPROVAL_SUBJECT.search(str(subjects[0])))
        internal_kst = start <= arrival.astimezone(KST).date() < end
        date_kst = start <= date.astimezone(KST).date() < end
        if subject_match and internal_kst and date_kst:
            return "SUBJECT_AND_BOTH_DATES_MATCH"
        if subject_match and internal_kst:
            return "SUBJECT_INTERNALDATE_ONLY"
        if subject_match and date_kst:
            return "SUBJECT_HEADER_DATE_ONLY"
        if subject_match:
            return "SUBJECT_OUTSIDE_WEEK"
        return "SUBJECT_NOT_MATCHED"
    except (ValueError, TypeError, OverflowError, UnicodeError):
        return "HEADER_PARSE_REVIEW"


def summarize_headers(im, uids, start, end):
    # Never select a biased subset and report it as complete.
    if len(uids) > HEADER_LIMIT:
        return {"candidates": len(uids), "checked": 0, "state": "HEADER_LIMIT_HOLD", "counts": {}}
    counts = Counter(header_observation(im, uid, start, end) for uid in sorted(uids))
    state = "OBSERVED" if all(k.startswith("SUBJECT_") for k in counts) else "HEADER_REVIEW"
    return {"candidates": len(uids), "checked": len(uids), "state": state,
            "counts": dict(sorted(counts.items()))}


def summarize_week_headers(im, uids, start, end):
    """Cover a known weekly UID set in bounded, read-only requests."""
    if len(uids) <= HEADER_LIMIT:
        return summarize_headers(im, uids, start, end)
    if len(uids) > WEEK_HEADER_LIMIT:
        return {"candidates": len(uids), "checked": 0, "state": "HEADER_LIMIT_HOLD", "counts": {}}
    ordered = sorted(uids, key=int)
    counts = Counter()
    for offset in range(0, len(ordered), HEADER_BATCH):
        batch = ordered[offset:offset + HEADER_BATCH]
        status, rows = im.uid("FETCH", b",".join(batch), HEADER_FETCH)
        if status != "OK" or not isinstance(rows, (list, tuple)):
            raise RuntimeError("WEEK_HEADER_BATCH_UNAVAILABLE")
        observed = {}
        for item in rows:
            if isinstance(item, bytes) and item.strip() in (b")", b""):
                continue
            if not isinstance(item, tuple) or len(item) != 2 or not isinstance(item[0], bytes):
                raise RuntimeError("WEEK_HEADER_BATCH_SHAPE")
            meta, raw = item
            ids = re.findall(rb"\bUID ([1-9][0-9]*)\b", meta)
            if len(ids) != 1 or ids[0] not in batch or ids[0] in observed:
                raise RuntimeError("WEEK_HEADER_BATCH_IDENTITY")
            observed[ids[0]] = classify_header(ids[0], meta, raw, start, end)
        if set(observed) != set(batch):
            raise RuntimeError("WEEK_HEADER_BATCH_INCOMPLETE")
        counts.update(observed.values())
    state = "OBSERVED" if all(k.startswith("SUBJECT_") for k in counts) else "HEADER_REVIEW"
    return {"candidates": len(uids), "checked": sum(counts.values()), "state": state,
            "counts": dict(sorted(counts.items()))}


def unmatched_uids(uids, folder, epoch, keys, legacy_uids):
    return {u for u in uids if folder+"|"+epoch+"|"+u.decode("ascii") not in keys
            and u.decode("ascii") not in legacy_uids}



def control_keys(key_rows, subject_rows, expected_keys):
    """Exact staging keys only; no subject or identifier leaves memory."""
    if not key_rows or key_rows[0] != ["ingest_key"] or not subject_rows or subject_rows[0] != ["subject"]:
        raise RuntimeError("CONTROL_SOURCE_SCHEMA")
    if len(subject_rows) > len(key_rows):
        raise RuntimeError("CONTROL_SOURCE_ROW_MISMATCH")
    keys = [str(r[0]) for r in key_rows[1:] if r and r[0]]
    if len(keys) != len(set(keys)) or set(keys) != expected_keys:
        raise RuntimeError("CONTROL_SOURCE_KEYS_CHANGED")
    return {str(r[0]) for i,r in enumerate(key_rows[1:],1)
            if r and r[0] and i < len(subject_rows) and subject_rows[i]
            and APPROVAL_SUBJECT.search(str(subject_rows[i][0]))}


def historical_control_uids(uids, folder, epoch, positive_keys, dates):
    candidates = {u for u in uids-dates
                  if folder+"|"+epoch+"|"+u.decode("ascii") in positive_keys}
    # Deliberately bounded control; not a historical coverage estimate.
    return set(sorted(candidates, key=lambda u:int(u), reverse=True)[:3])


def approval_local_audit(im, dates, combined, subjects, negative, start, end, controls):
    local = summarize_week_headers(im, dates, start, end)
    positive = summarize_headers(im, controls, start, end)
    matched = sum(v for k,v in positive["counts"].items() if k.startswith("SUBJECT_") and k != "SUBJECT_NOT_MATCHED")
    # A matching server intersection does not validate SUBJECT search when the
    # negative control also matches. Preserve local counts without promotion.
    trust = ("NEGATIVE_CONTROL_MATCH_REVIEW" if negative else
             "POSITIVE_CONTROL_UNVERIFIED" if not controls or matched != len(controls)
             or controls - subjects else "CONTROLS_OBSERVED_NOT_CERTIFIED")
    return {"date_window_total":len(dates), "server_subject_search_state":trust,
            "server_subject_hits_in_window":len(dates & subjects),
            "server_combined_hits":len(combined), "negative_control_hits_in_window":len(dates & negative),
            "negative_control_hits_all":len(negative),
            "local_date_window_headers":local, "historical_positive_control":positive,
            "historical_positive_matched":matched,
            "historical_control_server_hits":len(controls & subjects),
            "approval_events_certified":0}


def mailbox_coverage(im, folder, role, keys, epoch_reader=selected_epoch, *, legacy_uids=None, scopes=None, today=None, positive_keys=None):
    epoch, count = select_readonly(im, folder, epoch_reader)
    status, rows = im.uid("SEARCH", None, "ALL")
    uids = validated_uid_search(status, rows)
    final_epoch, final_count = select_readonly(im, folder, epoch_reader)
    if final_epoch != epoch:
        raise RuntimeError("MAILBOX_EPOCH_CHANGED")
    if count != len(uids) or final_count != count:
        raise RuntimeError("MAILBOX_COUNT_CHANGED_OR_SEARCH_INCOMPLETE")
    # Equal counts can hide an expunge followed by a new delivery.
    # Compare a second complete UID set before publishing observed coverage.
    status, rows = im.uid("SEARCH", None, "ALL")
    if validated_uid_search(status, rows) != uids:
        raise RuntimeError("MAILBOX_UID_SET_CHANGED")
    missing = sum(folder + "|" + epoch + "|" + uid.decode("ascii") not in keys
                  for uid in uids)
    result = {"folder": role, "imap_total": len(uids),
              "staging_covered": len(uids) - missing, "not_in_staging": missing,
              "uidvalidity_present": True}
    if legacy_uids is not None:
        result["legacy_union"] = scoped_uid_counts(uids, folder, epoch, keys, legacy_uids)
        result["scopes"] = {}
        observed = {}
        for label, criteria in (scopes or {}).items():
            found = read_scoped_uids(im, uids, criteria)
            observed[label] = found
            result["scopes"][label] = scoped_uid_counts(found, folder, epoch, keys, legacy_uids)
        if today is not None:
            start = today - dt.timedelta(days=(today.weekday()-4)%7)
            end = start + dt.timedelta(days=7)
            missing_uids = unmatched_uids(uids, folder, epoch, keys, legacy_uids)
            if role == "INBOX" and "current_week_approval_subject" in observed:
                combined = observed["current_week_approval_subject"]
                dates = read_scoped_uids(im, uids, ("SINCE", imap_day(start), "BEFORE", imap_day(end)))
                subjects = read_scoped_uids(im, uids, ("SUBJECT", '"For Approval Quotation Alert"'))
                result["approval_search_crosscheck"] = search_intersection_counts(combined, dates, subjects)
                candidates = combined | (dates & subjects)
                if positive_keys is None:
                    result["approval_candidate_headers"] = summarize_headers(im, candidates, start, end)
                else:
                    negative = read_scoped_uids(im, uids, ("SUBJECT", '"QQAUDITCONTROLNOEXPECTEDMATCH9F54D7C2"'))
                    controls = historical_control_uids(uids, folder, epoch, positive_keys, dates)
                    result["approval_local_filter_audit"] = approval_local_audit(
                        im, dates, combined, subjects, negative, start, end, controls)
                # Keep these categories mutually exclusive and avoid fetching the same header twice
                # in the unmatched cohort unless it is required by its separate count.
                result["unmatched_approval_candidate_headers"] = summarize_headers(im, missing_uids & candidates, start, end)
                result["other_unmatched_headers"] = summarize_headers(im, missing_uids - candidates, start, end)
            else:
                result["other_unmatched_headers"] = summarize_headers(im, missing_uids, start, end)
        end_epoch, end_count = select_readonly(im, folder, epoch_reader)
        status, rows = im.uid("SEARCH", None, "ALL")
        if end_epoch != epoch or end_count != count or validated_uid_search(status, rows) != uids:
            raise RuntimeError("MAILBOX_CHANGED_DURING_SCOPED_AUDIT")
    return result


def audit():
    import incremental_sync as src
    from legacy_uid_full_coverage import read_legacy_keys
    s = src.authorize()
    q = urllib.parse.quote("'" + src.TAB + "'!A:A", safe="")
    raw = src.api(s, "GET", src.endpoint("/values/" + q)).get("values", [])
    if not raw or raw[0] != [src.COLS[0]]:
        raise RuntimeError("STAGING_SCHEMA_MISMATCH")
    keys = {str(r[0]) for r in raw[1:] if r and r[0]}
    ranges = [f"'{src.TAB}'!A:A", f"'{src.TAB}'!J:J"]
    query = urllib.parse.urlencode([("ranges",r) for r in ranges])
    batch = src.api(s, "GET", src.endpoint("/values:batchGet")+"?"+query).get("valueRanges", [])
    if len(batch) != 2:
        raise RuntimeError("CONTROL_SOURCE_RANGE_MISMATCH")
    positive_keys = control_keys(batch[0].get("values",[]), batch[1].get("values",[]), keys)
    legacy = read_legacy_keys(s)
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).date()
    with imaplib.IMAP4_SSL("imap.exmail.qq.com", 993, timeout=45) as im:
        im.login(os.environ["CSS_QQ_MAIL_ADDRESS"], os.environ["CSS_QQ_MAIL_AUTH_CODE"])
        folders = src.folder_names(im)
        selectable = [(f, t) for f, t in folders
                      if not re.search(r"\\noselect\b", t.split(")", 1)[0])]
        inbox = [f for f, _ in selectable if f.upper() == "INBOX"]
        sent = [f for f, t in selectable if
                re.search(r"\\sent\b", t.split(")", 1)[0])
                or f.lower() in ("sent messages", "sent", "sent items")]
        if len(inbox) != 1 or len(sent) != 1 or inbox[0] == sent[0]:
            raise RuntimeError("MAILBOX_SCOPE_AMBIGUOUS")
        results = [mailbox_coverage(im, folder, role, keys,
                   legacy_uids=legacy.get(role, set()), scopes=audit_scopes(today, role), today=today, positive_keys=positive_keys)
                   for role, folder in (("INBOX", inbox[0]), ("SENT", sent[0]))]
    print("QQ_FULL_MAILBOX_UID_COVERAGE " + json.dumps({
        "folders": results,
        "all_uids_in_staging": all(x["not_in_staging"] == 0 for x in results),
        "scope_note": "Current INBOX/Sent only; staging and legacy snapshots precede IMAP observation. Scoped dates use IMAP INTERNALDATE, not KST Date headers. Subject candidates and bounded header observations are not approved events. No body fetched. Legacy lacks epoch; no atomic snapshot, MIME or historical archive completeness proof.",
        "source_writes": 0
    }, sort_keys=True))


if __name__ == "__main__":
    audit()
