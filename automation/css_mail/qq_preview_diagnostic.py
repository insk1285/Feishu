#!/usr/bin/env python3
"""Publicly safe status of a captured, *readonly* QQ Backfill preview.

Never prints subprocess stderr/stdout: these may include invoice identifiers,
private IMAP folders, API response bodies, credentials or customer data.
"""
import json
import re
import datetime as dt

STAGES = (
    "START",
    "SHEETS_AUTH_READY",
    "SHEETS_METADATA_LOADED",
    "STAGING_SOURCE_LOADED",
    "CURSOR_AUDIT_LOADED",
    "LEGACY_SEED_RECONCILED",
    "IMAP_AUTHENTICATED",
    "IMAP_MAILBOXES_LISTED",
    "SOURCE_SCAN_FINISHED",
)

ERROR_CODES = (
    "BACKFILL_WRITE_MODE_INVALID",
    "BACKFILL_WRITER_APPROVAL_GATE",
    "BACKFILL_PREVIEW_SOURCE_TAB_MISSING",
    "BACKFILL_PREVIEW_AUDIT_TAB_MISSING",
    "BACKFILL_HEADER_MISMATCH",
    "CURSOR_SCHEMA_MISMATCH",
    "AUDIT_SCHEMA_MISMATCH",
    "VERIFIED_SEED_AMOUNT_CONFLICT",
    "IMAP_LIST_FAILED",
    "UIDVALIDITY_UNAVAILABLE_AFTER_STATUS",
    "QQ_BACKFILL_SEARCH_UNAVAILABLE",
    "QQ_BACKFILL_NO_INVOICE_EVIDENCE_CHECK_SUBJECT_SEARCH_OR_BODYSTRUCTURE",
    "BACKFILL_ROWS_EXCEED_LIMIT",
)
REASONS = (
    "KNOWN_UID_WITH_VALID_EVIDENCE",
    "ORIGINAL_ISSUED_PROOF_PERSISTED",
    "ORIGINAL_NONOFFICIAL_HEADER_VERIFIED",
    "FETCH_FAILED",
    "LEGACY_UID_HINT_RECHECKED",
    "LEGACY_UID_HINT_IDENTITY_UNVERIFIED",
    "ORIGINAL_HEADER_UNAVAILABLE",
    "MIME_PARSER_UNRESOLVED",
    "AMOUNT_CONFLICT",
    "ARRIVAL_VALID_ARRIVAL_DATE",
    "ARRIVAL_UNSUPPORTED_FORMAT",
    "ARRIVAL_TOKEN_ABSENT",
    "ARRIVAL_FETCH_ERROR",
)
BLOCK_CAUSE_FIELDS = (
    "NOSELECT_LIST_QUARANTINED",
    "UIDVALIDITY_MISSING_WITH_CANDIDATES",
    "UIDVALIDITY_UNSCANNED_SEARCH_CANDIDATES",
    "UIDVALIDITY_ROLE_INBOX",
    "UIDVALIDITY_ROLE_OTHER",
    "UIDVALIDITY_STATUS_OK",
    "UIDVALIDITY_STATUS_NO",
    "UIDVALIDITY_STATUS_BAD",
    "UIDVALIDITY_STATUS_OTHER",
    "UIDVALIDITY_SELECTED_RESPONSE_EMPTY",
    "UIDVALIDITY_SELECTED_RESPONSE_NONEMPTY",
    "UIDVALIDITY_STATUS_RESPONSE_EMPTY",
    "UIDVALIDITY_STATUS_RESPONSE_NONEMPTY",
    "UIDVALIDITY_STATUS_DETAIL_EMPTY",
    "UIDVALIDITY_STATUS_DETAIL_UNSUPPORTED_SHAPE",
    "UIDVALIDITY_STATUS_DETAIL_MALFORMED_ATTRIBUTE",
    "UIDVALIDITY_STATUS_DETAIL_ATTRIBUTE_ABSENT",
    "UIDVALIDITY_STATUS_DETAIL_MAILBOX_MISMATCH",
    "UIDVALIDITY_STATUS_DETAIL_INVALID_EPOCH",
    "UIDVALIDITY_STATUS_DETAIL_EPOCH_CONFLICT",
    "UIDVALIDITY_STATUS_DETAIL_MULTIPLE_FAILURES",
    "UIDVALIDITY_STATUS_DETAIL_STATUS_NOT_OK",
    "UIDVALIDITY_STATUS_DETAIL_UNKNOWN",
    "STATUS_PROBE_OK",
    "STATUS_PROBE_NO",
    "STATUS_PROBE_BAD",
    "STATUS_PROBE_OTHER",
    "STATUS_PROBE_ERROR",
    "STATUS_PROBE_EMPTY",
    "STATUS_PROBE_BYTES",
    "STATUS_PROBE_TEXT",
    "STATUS_PROBE_LITERAL",
    "STATUS_PROBE_OTHER_SHAPE",
    "STATUS_PROBE_UIDVALIDITY_TOKEN",
    "STATUS_PROBE_UIDVALIDITY_NUMERIC",
    "STATUS_PROBE_PARENTHESES",
    "STATUS_PROBE_LIST_SHAPE",
    "STATUS_PROBE_BRACKETED_CODE",
    "STATUS_PROBE_NONASCII",
    "STATUS_PROBE_ATTR_EMPTY",
    "STATUS_PROBE_ATTR_ODD",
    "STATUS_PROBE_ATTR_UNKNOWN_NAME",
    "STATUS_PROBE_ATTR_DUPLICATE_NAME",
    "STATUS_PROBE_ATTR_NONNUMERIC",
    "STATUS_PROBE_ATTR_UIDVALIDITY_ABSENT",
    "NOSELECT_ISOLATED_STATUS_PROBE_OK",
    "NOSELECT_ISOLATED_STATUS_PROBE_NO",
    "NOSELECT_ISOLATED_STATUS_PROBE_BAD",
    "NOSELECT_ISOLATED_STATUS_PROBE_OTHER",
    "NOSELECT_ISOLATED_STATUS_PROBE_ERROR",
    "NOSELECT_ISOLATED_STATUS_PROBE_EMPTY",
    "NOSELECT_ISOLATED_STATUS_PROBE_BYTES",
    "NOSELECT_ISOLATED_STATUS_PROBE_TEXT",
    "NOSELECT_ISOLATED_STATUS_PROBE_LITERAL",
    "NOSELECT_ISOLATED_STATUS_PROBE_OTHER_SHAPE",
    "NOSELECT_ISOLATED_STATUS_PROBE_UIDVALIDITY_TOKEN",
    "NOSELECT_ISOLATED_STATUS_PROBE_UIDVALIDITY_NUMERIC",
    "NOSELECT_ISOLATED_STATUS_PROBE_PARENTHESES",
    "NOSELECT_ISOLATED_STATUS_PROBE_LIST_SHAPE",
    "NOSELECT_ISOLATED_STATUS_PROBE_BRACKETED_CODE",
    "NOSELECT_ISOLATED_STATUS_PROBE_NONASCII",
    "NOSELECT_ISOLATED_STATUS_PROBE_ATTR_EMPTY",
    "NOSELECT_ISOLATED_STATUS_PROBE_ATTR_ODD",
    "NOSELECT_ISOLATED_STATUS_PROBE_ATTR_UNKNOWN_NAME",
    "NOSELECT_ISOLATED_STATUS_PROBE_ATTR_DUPLICATE_NAME",
    "NOSELECT_ISOLATED_STATUS_PROBE_ATTR_NONNUMERIC",
    "NOSELECT_ISOLATED_STATUS_PROBE_ATTR_UIDVALIDITY_ABSENT",
    "EPOCH_RESELECT_FAILED",
    "EPOCH_RESELECT_UNAVAILABLE",
    "EPOCH_RESELECT_AVAILABLE",
    "EPOCH_RESELECT_ERROR",
    "FINAL_EPOCH_UNAVAILABLE",
    "FINAL_EPOCH_CHANGED",
    "FINAL_EPOCH_DISCARDED_NEW_CANDIDATES",
    "SCAN_LIMIT_AT_FOLDER_START",
    "SCAN_LIMIT_INCOMPLETE",
    "UNRESOLVED_SOURCE_UID",
    "CONSERVATIVE_CHECKPOINT_BLOCKED",
    "FOLDER_SELECT_SKIPPED",
    "BLOCKED_MAILBOX_ROLE_ALL",
    "BLOCKED_MAILBOX_ROLE_ARCHIVE",
    "BLOCKED_MAILBOX_ROLE_SENT",
    "BLOCKED_MAILBOX_ROLE_TRASH",
    "BLOCKED_MAILBOX_ROLE_JUNK",
    "BLOCKED_MAILBOX_ROLE_DRAFTS",
    "BLOCKED_MAILBOX_ROLE_NOSELECT",
    "BLOCKED_MAILBOX_ROLE_NONEXISTENT",
    "BLOCKED_MAILBOX_ROLE_VIRTUAL",
    "BLOCKED_MAILBOX_ROLE_UNCLASSIFIED",
    "BLOCKED_SCOPE_SEARCH_INCONSISTENT",
    "BLOCKED_SCOPE_SEARCH_VERIFIED",
    "BLOCKED_SCOPE_SENDER_SUBJECT_CANDIDATES",
    "BLOCKED_SCOPE_SEARCH_UNVERIFIED",
    "NOSELECT_PRIOR_SEARCH_UNAVAILABLE",
    "NOSELECT_PRIOR_NUMERIC_UID_OVERLAP",
    "NOSELECT_PRIOR_NUMERIC_SET_EQUAL",
    "NOSELECT_PRIOR_NUMERIC_SET_DIFFERENT",
    "NOSELECT_NEGATIVE_CONTROL_NONEMPTY",
    "NOSELECT_NEGATIVE_CONTROL_EMPTY",
    "NOSELECT_NEGATIVE_CONTROL_UNVERIFIED",
    "NOSELECT_ISOLATED_AUTH_UNVERIFIED",
    "NOSELECT_ISOLATED_SELECT_REJECTED",
    "NOSELECT_ISOLATED_SELECT_OK",
    "NOSELECT_ISOLATED_EPOCH_UNAVAILABLE",
    "NOSELECT_ISOLATED_EPOCH_AVAILABLE",
    "NOSELECT_ISOLATED_EPOCH_SELECTED_RESPONSE_EMPTY",
    "NOSELECT_ISOLATED_EPOCH_SELECTED_RESPONSE_NONEMPTY",
    "NOSELECT_ISOLATED_EPOCH_SELECTED_RESPONSE_UNKNOWN",
    "NOSELECT_ISOLATED_EPOCH_STATUS_CLASS_OK",
    "NOSELECT_ISOLATED_EPOCH_STATUS_CLASS_NO",
    "NOSELECT_ISOLATED_EPOCH_STATUS_CLASS_BAD",
    "NOSELECT_ISOLATED_EPOCH_STATUS_CLASS_OTHER",
    "NOSELECT_ISOLATED_EPOCH_STATUS_CLASS_UNKNOWN",
    "NOSELECT_ISOLATED_EPOCH_STATUS_RESPONSE_EMPTY",
    "NOSELECT_ISOLATED_EPOCH_STATUS_RESPONSE_NONEMPTY",
    "NOSELECT_ISOLATED_EPOCH_STATUS_RESPONSE_UNKNOWN",
    "NOSELECT_ISOLATED_EPOCH_STATUS_DETAIL_EMPTY",
    "NOSELECT_ISOLATED_EPOCH_STATUS_DETAIL_UNSUPPORTED_SHAPE",
    "NOSELECT_ISOLATED_EPOCH_STATUS_DETAIL_MALFORMED_ATTRIBUTE",
    "NOSELECT_ISOLATED_EPOCH_STATUS_DETAIL_MAILBOX_MISMATCH",
    "NOSELECT_ISOLATED_EPOCH_STATUS_DETAIL_ATTRIBUTE_ABSENT",
    "NOSELECT_ISOLATED_EPOCH_STATUS_DETAIL_INVALID_EPOCH",
    "NOSELECT_ISOLATED_EPOCH_STATUS_DETAIL_EPOCH_CONFLICT",
    "NOSELECT_ISOLATED_EPOCH_STATUS_DETAIL_MULTIPLE_FAILURES",
    "NOSELECT_ISOLATED_EPOCH_STATUS_DETAIL_STATUS_NOT_OK",
    "NOSELECT_ISOLATED_EPOCH_STATUS_DETAIL_UNKNOWN",
    "NOSELECT_ISOLATED_SEARCH_DUPLICATE_UID",
    "NOSELECT_ISOLATED_CONTROL_UNVERIFIED",
    "NOSELECT_ISOLATED_CONTROL_NONEMPTY",
    "NOSELECT_ISOLATED_CONTROL_EMPTY",
    "NOSELECT_ISOLATED_PROBE_ERROR",
    "NOSELECT_ISOLATED_SEARCH_OK",
    "NOSELECT_ISOLATED_SEARCH_NO",
    "NOSELECT_ISOLATED_SEARCH_BAD",
    "NOSELECT_ISOLATED_SEARCH_OTHER",
    "NOSELECT_ISOLATED_SEARCH_NON_SEQUENCE",
    "NOSELECT_ISOLATED_SEARCH_EMPTY_SEQUENCE",
    "NOSELECT_ISOLATED_SEARCH_MULTI_ROW",
    "NOSELECT_ISOLATED_SEARCH_FIRST_NOT_BYTES",
    "NOSELECT_ISOLATED_SEARCH_INVALID_UID_TOKEN",
    "NOSELECT_ISOLATED_SEARCH_EMPTY",
    "NOSELECT_ISOLATED_SEARCH_NONEMPTY",
)
COUNT_FIELDS = (
    "scanned",
    "new_in_memory",
    "would_update_cursor_folders",
    "blocked",
    "sheet_writes",
    "cursor_writes",
)
ERR_TYPES = (
    "RuntimeError", "ValueError", "KeyError", "TypeError", "IndexError",
    "AttributeError", "ConnectionError", "TimeoutError", "SSLError",
    "RefreshError", "HTTPError", "IMAP4.error", "UnicodeDecodeError",
    "JSONDecodeError",
)


def classify_preview(returncode, stdout, stderr):
    """Return allowlisted statuses/counts only, without copying source lines."""
    out = str(stdout or "")
    err = str(stderr or "")
    seen = [
        line.split("QQ_SAFE_STAGE=", 1)[1].strip()
        for line in out.splitlines()
        if line.startswith("QQ_SAFE_STAGE=")
        and line.split("QQ_SAFE_STAGE=", 1)[1].strip() in STAGES
    ]
    stage = seen[-1] if seen else "NO_STAGE_MARKER"
    report = {
        "status": "HOLD",
        "last_completed_stage": stage,
        "exception_code": "UNCLASSIFIED",
        "exception_type": "UNKNOWN",
        "preview_returncode_class": (
            "EXPECTED_NOT_COMMITTED" if returncode == 2 else
            "ZERO_UNEXPECTED" if returncode == 0 else
            "OTHER_NONZERO"),
        "business_writes": 0,
    }
    for code in ERROR_CODES:
        # Whole-token guard prevents printing a custom/user-generated message.
        if re.search(r"(?<![A-Za-z0-9_])"+re.escape(code)+r"(?![A-Za-z0-9_])", err):
            report["exception_code"] = code
            break
    if report["exception_code"] == "UNCLASSIFIED":
        if re.search(r"\bSHEETS_(?:400|401|403|404|429|500|502|503)\b", err):
            report["exception_code"] = "SHEETS_HTTP_ERROR"
        elif re.search(r"\b(?:LOGIN failed|authentication failed)\b", err, re.I):
            report["exception_code"] = "IMAP_AUTH_FAILED"
    for kind in ERR_TYPES:
        if re.search(r"(?:^|\n)(?:[A-Za-z_.]+\.)?"+re.escape(kind)+r"(?::|\s*$)", err):
            report["exception_type"] = kind
            break
    prefix = "QQ_BACKFILL_PARSER_DIAGNOSTIC "
    for line in out.splitlines():
        if not line.startswith(prefix):
            continue
        try:
            data = json.loads(line[len(prefix):].split(" fallback_verified=", 1)[0])
            if isinstance(data, dict):
                report["reason_counts"] = {
                    k: int(data[k]) for k in REASONS
                    if k in data and type(data[k]) is int and data[k] >= 0
                }
        except (ValueError, TypeError):
            pass
        break
    block_reports = [line for line in out.splitlines()
                     if line.startswith("QQ_BACKFILL_BLOCK_DIAGNOSTIC ")]
    if len(block_reports) == 1:
        try:
            raw = json.loads(block_reports[0].split(" ", 1)[1])
            if isinstance(raw, dict):
                report["block_reason_counts"] = {
                    k: raw[k] for k in BLOCK_CAUSE_FIELDS
                    if k in raw and type(raw[k]) is int and 0 <= raw[k] <= 1000000
                }
        except (ValueError, TypeError):
            pass
    safe_search_lines = [line for line in out.splitlines()
                         if line.startswith("QQ_SAFE_SEARCH_FAILURE ")]
    if len(safe_search_lines) == 1:
        try:
            raw = json.loads(safe_search_lines[0].split(" ", 1)[1])
            valid = (
                isinstance(raw, dict) and
                raw.get("folder_role") in ("INBOX", "OTHER") and
                type(raw.get("folder_ordinal")) is int and
                1 <= raw["folder_ordinal"] <= 10000 and
                raw.get("criterion") in ("ISSUED", "TAX") and
                raw.get("status_class") in ("OK", "NO", "BAD", "OTHER") and
                raw.get("row_class") in ("BYTES", "NON_SEQUENCE",
                                        "EMPTY_SEQUENCE", "FIRST_NOT_BYTES", "MULTI_ROW",
                                        "INVALID_UID_TOKEN", "DUPLICATE_UID")
            )
            if valid:
                report["search_failure"] = {
                    k: raw[k] for k in (
                        "folder_role", "folder_ordinal", "criterion",
                        "status_class", "row_class")
                }
        except (ValueError, TypeError, KeyError):
            pass
    previews = [x for x in out.splitlines()
                if x.startswith("QQ_BACKFILL_PROOF_FIRST_PREVIEW ")]
    if len(previews) == 1:
        counts = {}
        for field in COUNT_FIELDS:
            match = re.search(r"\b"+field+r"=(\d+)\b", previews[0])
            if match:
                counts[field] = int(match.group(1))
        report["preview_counts"] = counts
        if (returncode == 2 and
                "QQ_BACKFILL_PREVIEW_ONLY_NOT_COMMITTED" in out and
                all(k in counts for k in COUNT_FIELDS) and
                counts["blocked"] == 0 and
                counts["sheet_writes"] == 0 and
                counts["cursor_writes"] == 0):
            report["status"] = "PASS"
            report["exception_code"] = "NONE"
    # The candidate comparison is independently diagnostic; it cannot promote
    # a blocked scan or confer replay authority. Require exact counters and keys.
    members=[line for line in out.splitlines()
             if line.startswith("QQ_PREVIEW_CANDIDATE_MEMBERSHIP ")]
    if len(members)==1 and "new_in_memory" in report.get("preview_counts",{}):
        try:
            raw=json.loads(members[0].split(" ",1)[1])
            count=raw["candidate_count"]
            keys={"extract_only","revenue_base_only","both_sinks","absent_from_both",
                  "amount_conflict","unsupported_invoice_id"}
            if (type(count) is int and 0<=count<=10000 and
                    count==report["preview_counts"]["new_in_memory"]):
                status=raw.get("status")
                if status=="DIAGNOSTIC_ONLY" and set(raw) in (
                        {"candidate_count","status","classification"},
                        {"candidate_count","status","classification","monthly"}):
                    c=raw["classification"]
                    if (isinstance(c,dict) and set(c)==keys and
                            all(type(v) is int and 0<=v<=count for v in c.values()) and
                            sum(c.values())==count):
                        report["candidate_membership"]={"status":status,"candidate_count":count,
                                                        "classification":c}
                        monthly=raw.get("monthly")
                        if isinstance(monthly,dict):
                            mc=monthly.get("classification")
                            months=monthly.get("covered_month_counts")
                            mkeys={"covered_annual_gap_member","covered_other",
                                   "not_covered","identity_or_amount_hold"}
                            monthkeys={"2026-10","2026-11","2026-12","other"}
                            if (set(monthly)=={"status","classification","covered_month_counts"}
                                and monthly["status"]=="DIAGNOSTIC_ONLY"
                                and isinstance(mc,dict) and set(mc)==mkeys
                                and isinstance(months,dict) and set(months)==monthkeys
                                and all(type(v) is int and 0<=v<=count for v in [*mc.values(),*months.values()])
                                and sum(mc.values())==count
                                and sum(months.values())==mc["covered_annual_gap_member"]+mc["covered_other"]):
                                report["candidate_membership"]["monthly"]=monthly
                            elif monthly=={"status":"UNVERIFIED","reason":"MONTHLY_PARITY_OR_SCHEMA"}:
                                report["candidate_membership"]["monthly"]=monthly
                elif status=="NO_CANDIDATES" and count==0 and set(raw)=={"candidate_count","status"}:
                    report["candidate_membership"]={"status":status,"candidate_count":0}
                elif (status=="UNVERIFIED" and set(raw)=={"candidate_count","status","reason"}
                      and raw.get("reason") in ("COUNT_MISMATCH","SOURCE_DRIFT","SOURCE_READ_OR_SCHEMA")):
                    report["candidate_membership"]={"status":status,"candidate_count":count,
                                                    "reason":raw["reason"]}
        except (ValueError,TypeError,KeyError,AttributeError):
            pass
    return report


def scan_receipt(returncode, stdout, diagnostic, started, finished, run_id, attempt, sha):
    """Identifier-free run receipt; never authoritative persisted inventory."""
    def aware_utc(value):
        if not isinstance(value, dt.datetime) or value.utcoffset() is None:
            raise ValueError("SCAN_RECEIPT_TIME_INVALID")
        return value.astimezone(dt.timezone.utc)
    start, end = aware_utc(started), aware_utc(finished)
    if end < start:
        raise ValueError("SCAN_RECEIPT_TIME_INVALID")
    if not (isinstance(run_id, str) and re.fullmatch(r"[1-9][0-9]{0,19}", run_id)
            and isinstance(attempt, str) and re.fullmatch(r"[1-9][0-9]{0,5}", attempt)
            and isinstance(sha, str) and re.fullmatch(r"[a-f0-9]{40}", sha)):
        raise ValueError("SCAN_RECEIPT_RUN_IDENTITY_INVALID")
    lines = str(stdout or "").splitlines()
    stages = [x[len("QQ_SAFE_STAGE="):] for x in lines if x.startswith("QQ_SAFE_STAGE=")]
    marker = [x for x in lines if x.startswith("QQ_BACKFILL_PROOF_FIRST_PREVIEW ")]
    pattern = (r"QQ_BACKFILL_PROOF_FIRST_PREVIEW year=2026 scanned=([0-9]{1,4})"
               r" new_in_memory=([0-9]{1,5}) would_update_cursor_folders=([0-9]{1,5})"
               r" blocked=([01]) sheet_writes=([0-9]{1,5}) cursor_writes=([0-9]{1,5})")
    match = re.fullmatch(pattern, marker[0]) if len(marker) == 1 else None
    counts = dict(zip(COUNT_FIELDS, map(int, match.groups()))) if match else {}
    exact = (bool(counts) and counts["scanned"] <= 4500
             and counts == diagnostic.get("preview_counts")
             and lines.count("QQ_BACKFILL_PREVIEW_ONLY_NOT_COMMITTED") == 1
             and tuple(stages) == STAGES
             and lines.index("QQ_SAFE_STAGE=SOURCE_SCAN_FINISHED") < lines.index(marker[0])
             < lines.index("QQ_BACKFILL_PREVIEW_ONLY_NOT_COMMITTED"))
    zero = exact and counts["sheet_writes"] == counts["cursor_writes"] == 0
    complete = (zero and counts["blocked"] == 0 and returncode == 2
                and diagnostic.get("status") == "PASS")
    status = ("PREVIEW_SCAN_COMPLETE_NOT_COMMITTED" if complete
              else "PREVIEW_SCAN_BLOCKED_NOT_COMMITTED" if zero and returncode == 2
              and counts["blocked"] == 1 else "PREVIEW_EVIDENCE_UNVERIFIED")
    return {
        "schema_version": 1, "year": 2026, "mode": "PREVIEW",
        "run_id": run_id, "run_attempt": attempt, "commit_sha": sha,
        "started_utc": start.isoformat(), "finished_utc": end.isoformat(),
        "status": status, "counts": counts if exact else {},
        "write_evidence_status": ("REPORTED_ZERO" if zero else
                                  "REPORTED_NONZERO" if exact else "UNVERIFIED"),
        "persisted_inventory_refreshed": False,
        "canonical_replay_authorized": False, "original_issue_date_proved": False,
    }


def summarize_uid_search_reply(status, rows):
    """Classify a complete SEARCH reply; never copy untrusted response data."""
    status_class = status if isinstance(status, str) and status in ("OK", "NO", "BAD") else "OTHER"
    if not isinstance(rows, (list, tuple)):
        row_class = "NON_SEQUENCE"
    elif not rows:
        row_class = "EMPTY_SEQUENCE"
    elif len(rows) != 1:
        row_class = "MULTI_ROW"
    elif not isinstance(rows[0], bytes):
        row_class = "FIRST_NOT_BYTES"
    else:
        tokens = rows[0].split()
        if any(not re.fullmatch(rb"[1-9][0-9]{0,9}", token) or
               int(token) > 4294967295 for token in tokens):
            row_class = "INVALID_UID_TOKEN"
        elif len(set(tokens)) != len(tokens):
            row_class = "DUPLICATE_UID"
        else:
            row_class = "BYTES"
    return {"status_class": status_class, "row_class": row_class}


def validated_uid_search(status, rows):
    """Accept only complete, canonical uint32 UID results, including empty lists."""
    info = summarize_uid_search_reply(status, rows)
    if info != {"status_class": "OK", "row_class": "BYTES"}:
        raise ValueError("QQ_BACKFILL_SEARCH_UNAVAILABLE")
    return set(rows[0].split())



def prioritize_inbox_mailboxes(mailboxes):
    """Deterministically inspect INBOX first without dropping other folders."""
    return sorted(mailboxes, key=lambda name: (
        0 if name.upper() == "INBOX" else 1, name.casefold()))


def summarize_status_shape(status, rows):
    """Return only fixed structural labels, never mailbox names, values or raw replies.

    Token presence is diagnostic only and is NOT mailbox-bound epoch proof.
    """
    result = {"STATUS_PROBE_" + (status if isinstance(status, str) and status in
              ("OK", "NO", "BAD") else "OTHER")}
    if not isinstance(rows, (list, tuple)):
        return result | {"STATUS_PROBE_OTHER_SHAPE"}
    for row in rows:
        if row is None or row == b"" or row == "":
            continue
        if isinstance(row, tuple):
            result.add("STATUS_PROBE_LITERAL")
            continue
        if isinstance(row, bytes):
            result.add("STATUS_PROBE_BYTES")
            if not row.isascii():
                result.add("STATUS_PROBE_NONASCII")
            raw = row.decode("ascii", "replace")
        elif isinstance(row, str):
            result.add("STATUS_PROBE_TEXT")
            if not row.isascii():
                result.add("STATUS_PROBE_NONASCII")
            raw = row
        else:
            result.add("STATUS_PROBE_OTHER_SHAPE")
            continue
        if re.search(r"\bUIDVALIDITY\b", raw, re.I):
            result.add("STATUS_PROBE_UIDVALIDITY_TOKEN")
        if re.search(r"\bUIDVALIDITY[ \t]+[0-9]+\b", raw, re.I):
            result.add("STATUS_PROBE_UIDVALIDITY_NUMERIC")
        if "(" in raw and ")" in raw:
            result.add("STATUS_PROBE_PARENTHESES")
        attr_list = re.fullmatch(r".+?\s+\(([^()]*)\)\s*", raw)
        if attr_list:
            result.add("STATUS_PROBE_LIST_SHAPE")
            fields = attr_list.group(1).split()
            allowed = {"MESSAGES", "RECENT", "UIDNEXT", "UIDVALIDITY",
                       "UNSEEN", "HIGHESTMODSEQ", "SIZE", "DELETED"}
            if not fields:
                result.add("STATUS_PROBE_ATTR_EMPTY")
            if len(fields) % 2:
                result.add("STATUS_PROBE_ATTR_ODD")
            names = [name.upper() for name in fields[::2]]
            if any(name not in allowed for name in names):
                result.add("STATUS_PROBE_ATTR_UNKNOWN_NAME")
            if len(names) != len(set(names)):
                result.add("STATUS_PROBE_ATTR_DUPLICATE_NAME")
            if any(not re.fullmatch(r"[0-9]+", value) for value in fields[1::2]):
                result.add("STATUS_PROBE_ATTR_NONNUMERIC")
            if "UIDVALIDITY" not in names:
                result.add("STATUS_PROBE_ATTR_UIDVALIDITY_ABSENT")
        if re.search(r"\[UIDVALIDITY\b", raw, re.I):
            result.add("STATUS_PROBE_BRACKETED_CODE")
    if not any(row is not None and row != b"" and row != "" for row in rows):
        result.add("STATUS_PROBE_EMPTY")
    return result


def isolated_epoch_labels(diagnostic):
    """Fixed classifications from the existing isolated epoch lookup; no raw values."""
    fields = {
        "selected_response": ("EMPTY", "NONEMPTY"),
        "status_class": ("OK", "NO", "BAD", "OTHER"),
        "status_response": ("EMPTY", "NONEMPTY"),
        "status_detail": ("EMPTY", "UNSUPPORTED_SHAPE", "MALFORMED_ATTRIBUTE", "MAILBOX_MISMATCH", "ATTRIBUTE_ABSENT", "INVALID_EPOCH", "EPOCH_CONFLICT", "MULTIPLE_FAILURES", "STATUS_NOT_OK"),
    }
    labels = []
    for key, allowed in fields.items():
        value = diagnostic.get(key)
        if value not in allowed:
            value = "UNKNOWN"
        labels.append("NOSELECT_ISOLATED_EPOCH_" + key.upper() + "_" + value)
    shapes = diagnostic.get("status_shapes", [])
    if isinstance(shapes, (list, tuple)):
        labels.extend(sorted({"NOSELECT_ISOLATED_" + shape for shape in shapes
                              if isinstance(shape, str)
                              and shape.startswith("STATUS_PROBE_")
                              and "NOSELECT_ISOLATED_" + shape in BLOCK_CAUSE_FIELDS}))
    return labels


def summarize_isolated_control_shape(status, rows):
    """Fixed diagnostic categories only; never establish mailbox identity."""
    info = summarize_uid_search_reply(status, rows)
    labels = {"NOSELECT_ISOLATED_SEARCH_" + info["status_class"]}
    shape = info["row_class"]
    if shape == "BYTES":
        shape = "NONEMPTY" if rows[0].split() else "EMPTY"
    labels.add("NOSELECT_ISOLATED_SEARCH_" + shape)
    return sorted(labels)
