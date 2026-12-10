#!/usr/bin/env python3
"""Fail-closed reconciliation of verified QQ historical evidence vs CSS invoice list."""
import json
import os
import re
import sys
import time
import urllib.parse
from collections import Counter

SHEET = os.getenv("CSS_SHEET_ID", "1753nq7_zX-6ae7srmJryHrFECEG5L9Mjf7JvjrbFxVY")
YEAR = os.getenv("BACKFILL_YEAR", "2026")

def readonly_get(session, url, *, phase="ROW_READ", **kwargs):
    """Bounded GET-only retry for explicit transient HTTP statuses."""
    allowed_phases={"ROW_READ","INGEST_INDEX","INGEST_BATCH","NAMED_READ"}
    if phase not in allowed_phases:
        raise ValueError("READ_PHASE_INVALID")
    for attempt in range(3):
        response=session.get(url,timeout=70,**kwargs)
        code=getattr(response,"status_code",None)
        if isinstance(code,int) and 400<=code<=599:
            print("QQ_INVOICE_READ_HTTP phase="+phase+" status="+str(code)+
                  " attempt="+str(attempt+1),flush=True)
        if code not in (429,500,502,503,504) or attempt==2:
            response.raise_for_status()
            return response
        # A Sheets 429 can span an entire quota window. The old 1s/2s
        # retries were exhausted inside that window. Cool down only for 429;
        # keep the short retry policy for transient server errors.
        delay=(60+5*attempt) if code==429 else 2**attempt
        retry_after=getattr(response,"headers",{}).get("Retry-After")
        if retry_after is not None:
            value=str(retry_after).strip()
            max_wait=90 if code==429 else 10
            # Respect server advice or stop; never shorten a requested wait.
            if not re.fullmatch(r"[0-9]{1,4}",value) or int(value)>max_wait:
                response.raise_for_status()
            delay=max(delay,int(value))
        if code==429:
            print("QQ_INVOICE_READ_COOLDOWN phase="+phase+
                  " seconds="+str(delay),flush=True)
        time.sleep(delay)
    raise RuntimeError("READ_RETRY_EXHAUSTED")


def load_rows(session, tab, bound):
    address = urllib.parse.quote("'" + tab + "'!A1:N" + str(bound), safe="")
    url = "https://sheets.googleapis.com/v4/spreadsheets/" + SHEET + "/values/" + address
    response = readonly_get(session, url)
    rows = response.json().get("values", [])
    if not rows:
        raise RuntimeError("EMPTY_SOURCE_" + tab)
    headers = rows[0]
    return [dict(zip(headers, row)) for row in rows[1:] if any(str(v).strip() for v in row)]

def money(raw):
    normalized = re.sub(r"[^0-9.-]", "", str(raw or ""))
    if not normalized:
        raise ValueError("EMPTY_INVOICE_AMOUNT")
    value = float(normalized)
    if not value.is_integer() or value < 0:
        raise ValueError("INVALID_INVOICE_AMOUNT")
    return int(value)

def index(rows, number_field, amount_field, year_field):
    data, collisions = {}, []
    for row in rows:
        inv = str(row.get(number_field, "")).strip()
        month = str(row.get(year_field, "")).strip()
        if not month.startswith(YEAR + "-"):
            continue
        if not re.fullmatch(r"\d{10,15}", inv):
            raise ValueError("INVALID_INVOICE_NUMBER")
        amount = money(row.get(amount_field))
        if inv in data and data[inv] != amount:
            collisions.append(inv)
        data[inv] = amount
    return data, collisions

def union_scope_diagnostic(evidence, canonical, extracted):
    """Counts only: compare all QQ IDs against a derived CSS union.

    Extract receipt months are KST observation dates, never official issue dates.
    This is not a canonical ledger or authority to promote financial records.
    Exclude ambiguous duplicate or invalid source identities from the comparison.
    """
    from datetime import datetime, timezone, timedelta
    month_pattern = re.compile(re.escape(YEAR) + r"-(?:0[1-9]|1[0-2])")
    def month_ok(value):
        return bool(month_pattern.fullmatch(str(value or "").strip()))

    def unique(rows):
        result, blocked = {}, set()
        invalid = 0
        for row in rows:
            key = str(row.get("invoice_number") or "").strip()
            if not re.fullmatch(r"\d{10,15}", key):
                invalid += 1
                continue
            if key in result or key in blocked:
                blocked.add(key)
                result.pop(key, None)
            else:
                result[key] = row
        return result, blocked, invalid

    qq, qdup, qi = unique(evidence)
    css, cdup, ci = unique(canonical)
    ext, edup, ei = unique(extracted)
    blocked = qdup | cdup | edup
    unverified = 0
    amount_invalid = 0
    def record(row, month):
        nonlocal amount_invalid
        try:
            amount = money(row.get("amount_krw"))
            if amount <= 0:
                raise ValueError("NONPOSITIVE_AMOUNT")
        except (ValueError, OverflowError):
            amount_invalid += 1
            return None
        return (month, amount)

    q_valid = {}
    for key, row in qq.items():
        if key in blocked:
            continue
        month = str(row.get("issued_month") or "").strip()
        if month_ok(month):
            value = record(row, month)
            if value is not None:
                q_valid[key] = value

    c_union = {}
    for key, row in css.items():
        if key in blocked:
            continue
        month = str(row.get("invoice_month") or "").strip()
        if month_ok(month):
            value = record(row, month)
            if value is not None:
                c_union[key] = value

    overlap_amount_conflict = overlap_month_conflict = 0
    for key, row in ext.items():
        if key in blocked:
            continue
        if row.get("validation_status") not in {
                "FILENAME_PARSED", "VERIFIED_LEGACY_FILENAME", "EXISTS_IN_LEGACY"}:
            unverified += 1
            continue
        try:
            stamp = datetime.fromisoformat(str(row.get("received_at") or "").replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                raise ValueError("NAIVE_RECEIPT")
            month = stamp.astimezone(timezone(timedelta(hours=9))).strftime("%Y-%m")
        except (TypeError, ValueError, OverflowError):
            unverified += 1
            continue
        if not month_ok(month):
            continue
        value = record(row, month)
        if value is None:
            continue
        if key in c_union:
            overlap_amount_conflict += int(c_union[key][1] != value[1])
            overlap_month_conflict += int(c_union[key][0] != value[0])
        # Preserve legacy month on overlap; never silently overwrite disagreements.
        else:
            c_union[key] = value

    shared = set(c_union) & set(q_valid)
    css_absent = set(c_union) - set(qq)
    qq_nonqualifying = (set(c_union) & set(qq)) - set(q_valid)
    qq_month_unqualified = {k for k in qq_nonqualifying
                            if not month_ok(qq[k].get("issued_month"))}
    qq_amount_unqualified = qq_nonqualifying - qq_month_unqualified
    qq_only = set(q_valid) - set(c_union)
    # Any ID present in unverified CSS rows is not a proven source absence.
    css_any = set(css) | set(ext)
    qq_only_absent = qq_only - css_any
    qq_only_unqualified = qq_only & css_any
    month_counts = {}
    for label, keys, source in (
        ("css_absent_from_qq", css_absent, c_union),
        ("qq_month_unqualified", qq_month_unqualified, c_union),
        ("qq_amount_unqualified", qq_amount_unqualified, c_union),
        ("qq_only_qualified", qq_only, q_valid)):
        month_counts[label] = dict(sorted(Counter(source[k][0] for k in keys).items()))

    shared_amount_conflicts = sum(c_union[k][1] != q_valid[k][1] for k in shared)
    shared_month_conflicts = sum(c_union[k][0] != q_valid[k][0] for k in shared)
    result = {
        "basis": "CSS_LIST_PLUS_VALIDATED_EXTRACT_KST_RECEIPT;NOT_OFFICIAL_ISSUE_DATE",
        "qq_all_unique_ids": len(set(qq) - blocked),
        "qq_year_qualified": len(q_valid),
        "css_union_qualified": len(c_union),
        "shared_qualified": len(shared),
        "css_absent_from_qq": len(css_absent),
        "qq_month_unqualified": len(qq_month_unqualified),
        "qq_amount_unqualified": len(qq_amount_unqualified),
        "qq_only_qualified": len(qq_only),
        "qq_only_absent_from_all_css": len(qq_only_absent),
        "qq_only_css_unqualified": len(qq_only_unqualified),
        "qq_nonqualifying_absent_from_css_union": len((set(qq) - blocked) - set(q_valid) - set(c_union)),
        "shared_amount_conflicts": shared_amount_conflicts,
        "shared_month_conflicts": shared_month_conflicts,
        "css_extract_amount_conflicts": overlap_amount_conflict,
        "css_extract_month_conflicts": overlap_month_conflict,
        "ambiguous_duplicate_ids": len(blocked),
        "invalid_id_rows": qi + ci + ei,
        "invalid_amount_rows": amount_invalid,
        "extract_unverified_rows": unverified,
        "by_month": month_counts,
        "official_issue_date_proved": False,
        "business_writes": 0,
    }
    result["status"] = "HOLD" if (
        not c_union or not q_valid or css_absent or qq_nonqualifying or qq_only
        or shared_amount_conflicts or shared_month_conflicts
        or overlap_amount_conflict or overlap_month_conflict
        or blocked or qi or ci or ei or amount_invalid or unverified
    ) else "MATCHED_SCOPE_ONLY"
    return result


def summarize(evidence, canonical, extracted):
    """Count source scope gaps without publishing customer/invoice identifiers."""
    a, a_conflict = index(evidence, "invoice_number", "amount_krw", "issued_month")
    b, b_conflict = index(canonical, "invoice_number", "amount_krw", "invoice_month")
    missing_in_css = set(a) - set(b)
    missing_in_qq = set(b) - set(a)
    mismatch = {key for key in set(a) & set(b) if a[key] != b[key]}
    qq_month = {str(row.get("invoice_number", "")).strip(): str(row.get("issued_month", "")).strip()
                for row in evidence if str(row.get("issued_month", "")).startswith(YEAR + "-")}
    css_month = {str(row.get("invoice_number", "")).strip(): str(row.get("invoice_month", "")).strip()
                 for row in canonical if str(row.get("invoice_month", "")).startswith(YEAR + "-")}
    missing_months = Counter(qq_month.get(key, "UNKNOWN") for key in missing_in_css)
    missing_reverse_months = Counter(css_month.get(key, "UNKNOWN") for key in missing_in_qq)
    qq_provenance = {str(row.get("invoice_number", "")).strip(): str(row.get("evidence", "")).strip()
                     for row in evidence if str(row.get("issued_month", "")).startswith(YEAR + "-")}
    missing_provenance = Counter(qq_provenance.get(key, "UNKNOWN") for key in missing_in_css)

    extracted_index = {}
    duplicate_extract_numbers = set()
    for row in extracted:
        invoice = str(row.get("invoice_number", "")).strip()
        if not invoice or invoice not in missing_in_css:
            continue
        if invoice in extracted_index:
            duplicate_extract_numbers.add(invoice)
        else:
            extracted_index[invoice] = row
    extract_overlap = 0
    extract_amount_match = 0
    extract_amount_conflict = 0
    extract_status_counts = Counter()
    source_by_invoice = {
        str(item.get("invoice_number", "")).strip(): item
        for item in evidence
        if str(item.get("issued_month", "")).startswith(YEAR + "-")
    }
    # Matching an invoice number and gross amount is not enough to post Revenue.
    # Preserve separate lineage checks for project, contract, PO and mailbox UID.
    identity_fields = (
        ("project_id", "amea_project_id", "project_id"),
        ("h_project_id", "h_project_id", "h_project_number"),
        ("po_reference", "po_reference", "po_reference"),
        ("imap_uid", "imap_uid", "imap_uid"),
    )
    identity_match = Counter()
    identity_conflict = Counter()
    identity_missing = Counter()
    fully_matching = 0
    for invoice in missing_in_css:
        if invoice not in extracted_index:
            continue
        extract_overlap += 1
        row = extracted_index[invoice]
        extract_status_counts[str(row.get("validation_status", "")) or "UNSPECIFIED"] += 1
        source_row = source_by_invoice.get(invoice, {})
        all_fields_match = True
        for label, q_field, e_field in identity_fields:
            left = str(source_row.get(q_field, "")).strip().upper()
            right = str(row.get(e_field, "")).strip().upper()
            if not left or not right:
                identity_missing[label] += 1
                all_fields_match = False
            elif left != right:
                identity_conflict[label] += 1
                all_fields_match = False
            else:
                identity_match[label] += 1
        if all_fields_match:
            fully_matching += 1
        try:
            amount = money(row.get("amount_krw"))
        except ValueError:
            extract_amount_conflict += 1
        else:
            if amount == a[invoice]:
                extract_amount_match += 1
            else:
                extract_amount_conflict += 1

    result = {
        "year": YEAR,
        "union_scope_diagnostic": union_scope_diagnostic(evidence, canonical, extracted),
        "qq_evidence": len(a), "css_invoices": len(b),
        "missing_in_css": len(missing_in_css), "missing_in_qq": len(missing_in_qq),
        "amount_mismatch": len(mismatch),
        "duplicate_amount_conflicts": len(a_conflict) + len(b_conflict),
        "qq_latest_invoice_month": max(qq_month.values(), default=None),
        "css_latest_invoice_month": max(css_month.values(), default=None),
        "missing_in_css_by_month": dict(sorted(missing_months.items())),
        "missing_in_qq_by_month": dict(sorted(missing_reverse_months.items())),
        "missing_in_css_evidence_types": dict(sorted(missing_provenance.items())),
        "extract_crosscheck": {
            "source": "CSS Tax Invoice Extract (derived view; not independent original proof)",
            "found": extract_overlap, "amount_matches": extract_amount_match,
            "amount_conflicts": extract_amount_conflict,
            "not_found": len(missing_in_css) - extract_overlap,
            "duplicate_numbers": len(duplicate_extract_numbers),
            "validation_statuses": dict(sorted(extract_status_counts.items())),
            "identity_fields_matching": dict(sorted(identity_match.items())),
            "identity_fields_conflicting": dict(sorted(identity_conflict.items())),
            "identity_fields_unavailable": dict(sorted(identity_missing.items())),
            "all_four_lineage_fields_matching": fully_matching,
            "original_mail_verified": False,
        },
        "scope_warning": "A QQ-only key is not proof of an unpaid invoice. Verify original notice, UID and downstream ledger lineage before posting revenue.",
    }
    failed = bool(not a or not b or missing_in_css or missing_in_qq or mismatch
                  or a_conflict or b_conflict or extract_amount_conflict
                  or duplicate_extract_numbers or identity_conflict
                  or result["union_scope_diagnostic"]["status"] == "HOLD")
    return result, failed


def main():
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
    credentials = service_account.Credentials.from_service_account_info(
        json.loads(os.environ["CKD_DRIVE_SA_JSON"]),
        scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"],
    )
    session = AuthorizedSession(credentials)
    evidence = load_rows(session, "QQ 2026 Invoice Backfill", 10000)
    canonical = load_rows(session, "CSS Tax Invoice List", 2000)
    # Read-only auxiliary evidence, never used to insert rows or infer payments.
    extracted = load_rows(session, "CSS Tax Invoice Extract", 2000)
    result, failed = summarize(evidence, canonical, extracted)
    print("QQ_CSS_INVOICE_PARITY " + json.dumps(result, ensure_ascii=False, sort_keys=True))
    if failed:
        print("QQ_CSS_INVOICE_PARITY_FAILED", file=sys.stderr)
        return 2
    print("QQ_CSS_INVOICE_PARITY_PASS")
    return 0

if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print("QQ_CSS_INVOICE_PARITY_ERROR " + type(exc).__name__, file=sys.stderr)
        sys.exit(1)
