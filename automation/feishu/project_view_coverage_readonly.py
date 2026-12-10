#!/usr/bin/env python3
"""Read-only Feishu Quote-first project view coverage and exclusion triage.

Never prints customer/project identifiers, free-text source values, invoice
amounts, contact information, raw filter values, tokens or Feishu row payloads.
Does not call any Feishu business write endpoint; POST is used only for auth.
"""
import collections
import datetime as dt
import json
import os
import re
import time
import urllib.error
import urllib.parse
from zoneinfo import ZoneInfo

from base_readonly_probe import request, require
from project_quote_operating_sync import (TABLES, PAID_VIEW, value,
                                         validate_sources)
from sales_home_links import API, PROJECT_BOARD, extract_token, require_success

READ_MAX_RETRIES = 2
TRANSIENT_HTTP_CODES = (429, 500, 502, 503, 504)
VIEW_IDS = {"ACTIVE": TABLES["active"][1],
            "BILLING": TABLES["billing"][1],
            "ARCHIVED": PAID_VIEW}
FIELD_WHITELIST = {
    "Source Key": "SOURCE_KEY",
    "Quote Full Name": "QUOTE_NAME",
    "Payment State": "PAYMENT_STATE",
    "Workflow Lane": "WORKFLOW_LANE",
    "Payment Owner Scope": "PAYMENT_OWNER_SCOPE",
    "Receipt Verification Status": "RECEIPT_VERIFICATION",
    "Bank Receipt Reference": "BANK_RECEIPT_REFERENCE",
    "Completion Evidence": "COMPLETION_EVIDENCE",
    "Current Stage": "CURRENT_STAGE",
    "Progress %": "PROGRESS",
    "Invoice Gross M KRW": "INVOICE_GROSS",
    "Outstanding Balance M KRW": "OUTSTANDING",
    "Quote Match State": "QUOTE_MATCH",
    "Last Sync KST": "LAST_SYNC",
}
ALLOWED_OPERATORS = {
    "is", "isNot", "contains", "doesNotContain", "isEmpty", "isNotEmpty",
    "greater", "less", "equal", "notEqual", "in", "notIn", "between",
}


def get_json(path, token):
    """Retry same GET only on transient transport conditions; no write retry."""
    for attempt in range(READ_MAX_RETRIES + 1):
        try:
            return require_success(request("GET", path, token=token), "READ_ONLY")
        except (urllib.error.URLError, TimeoutError, ConnectionResetError):
            retry = True
        except RuntimeError as exc:
            retry = any(str(exc).startswith("HTTP " + str(code) + " from ")
                        for code in TRANSIENT_HTTP_CODES)
            if not retry:
                raise
        if attempt >= READ_MAX_RETRIES:
            raise RuntimeError("READ_ONLY_TRANSIENT_RETRY_EXHAUSTED") from None
        time.sleep(min(1 << attempt, 2))
    raise RuntimeError("READ_ONLY_UNREACHABLE")


def pages(path, token, extra=None):
    """Verify cursor and record identity continuity before yielding full list."""
    rows, cursor, seen = [], "", set()
    for _ in range(1000):
        params = {"page_size": 100}
        if extra:
            params.update(extra)
        if cursor:
            params["page_token"] = cursor
        qs = urllib.parse.urlencode(params)
        result = get_json(path + "?" + qs, token)
        items = result.get("items") or []
        for item in items:
            identity = item.get("record_id") or item.get("field_id") or item.get("view_id") or item.get("table_id")
            if not identity or identity in seen:
                raise RuntimeError("READ_ONLY_PAGE_DUPLICATE_OR_EMPTY_ID")
            seen.add(identity)
        rows.extend(items)
        if not result.get("has_more"):
            return rows
        new_cursor = result.get("page_token")
        if not new_cursor or new_cursor == cursor:
            raise RuntimeError("READ_ONLY_BAD_PAGE_CURSOR")
        cursor = new_cursor
    raise RuntimeError("READ_ONLY_MAX_PAGES_EXCEEDED")


def key_index(records):
    result = {}
    for row in records:
        f = row.get("fields") or {}
        key = value(f.get("Source Key")).upper()
        if not key or key in result or not row.get("record_id"):
            raise RuntimeError("SOURCE_PROJECT_KEY_INTEGRITY_BLOCK")
        result[key] = row
    return result


def membership(original, views):
    if len(original) < 100:
        raise RuntimeError("SOURCE_PROJECT_COUNT_UNEXPECTED")
    all_records = key_index(original)
    view_keys = {}
    for name, rows in views.items():
        ix = key_index(rows)
        if not set(ix).issubset(all_records):
            raise RuntimeError("VIEW_HAS_MISSING_SOURCE_KEYS")
        view_keys[name] = set(ix)
    for left in VIEW_IDS:
        for right in VIEW_IDS:
            if left < right and (view_keys[left] & view_keys[right]):
                raise RuntimeError("PROJECT_VIEW_OVERLAP_" + left + "_" + right)
    outside = set(all_records) - set().union(*view_keys.values())
    if sum(len(v) for v in view_keys.values()) + len(outside) != len(all_records):
        raise RuntimeError("PROJECT_VIEW_COVERAGE_ACCOUNTING_BLOCK")
    return all_records, view_keys, outside


def operational_exclusion_reasons(original_index, outside):
    """Classify exact owner/lane labels, never infer payment or new assignment.

    Three operational views are not the entire Base. Other-owner projects are
    deliberately outside the verified-owner billing/archive views; preserve
    unknown owners separately from the explicit OTHER_SALES scope.
    """
    reasons = collections.Counter()
    coverage = collections.Counter()
    for key in outside:
        fields = original_index[key].get("fields") or {}
        lane = value(fields.get("Workflow Lane")).strip()
        owner = value(fields.get("Payment Owner Scope")).strip()
        source = value(fields.get("PM Source Coverage")).strip()
        coverage[source if source in {"CURRENT_INPUT", "CARRYOVER_REVIEW"} else "UNCLASSIFIED"] += 1
        if lane == "PRODUCTION_ACTIVE":
            reason = "ACTIVE_MEMBERSHIP_REVIEW"
        elif lane in {"PAYMENT_FOLLOWUP", "PAID_ARCHIVED"}:
            reason = {
                "MY_VERIFIED": "VERIFIED_OWNER_MEMBERSHIP_REVIEW",
                "OTHER_SALES": "OTHER_OWNER_SCOPE",
                "OWNER_UNVERIFIED": "OWNER_EVIDENCE_REVIEW",
            }.get(owner, "OWNER_SCOPE_UNCLASSIFIED")
        else:
            reason = "LANE_UNCLASSIFIED"
        reasons[reason] += 1
    if sum(reasons.values()) != len(outside) or sum(coverage.values()) != len(outside):
        raise RuntimeError("PROJECT_OUTSIDE_PARTITION_INCOMPLETE")
    return dict(sorted(reasons.items())), dict(sorted(coverage.items()))


RISK_LABELS = {"HIGH", "MEDIUM", "UNKNOWN", "MONITOR", "CLOSED"}
MANUAL_STATES = {"미착수": "NOT_STARTED", "진행 중": "IN_PROGRESS",
                 "대기": "WAITING", "확인 완료": "REVIEW_DONE"}
KST = ZoneInfo("Asia/Seoul")


def manual_date(raw):
    """Feishu date field milliseconds or an exact ISO date; never guess."""
    if raw is None or raw == "":
        return None, "MISSING"
    try:
        if type(raw) in (int, float) and 10**11 <= raw < 10**14:
            return dt.datetime.fromtimestamp(raw / 1000, KST).date(), "VALID"
        if isinstance(raw, str) and re.fullmatch(r"20\d\d-\d\d-\d\d", raw):
            return dt.date.fromisoformat(raw), "VALID"
    except (ValueError, OverflowError, OSError):
        pass
    return None, "INVALID"


def manual_owner(raw):
    # Do not log or retain names/IDs. A typed Feishu person cell must contain
    # an actual ID; a display-name-only or malformed cell is review evidence.
    if raw is None or raw == "" or raw == []:
        return "MISSING"
    if isinstance(raw, list) and len(raw) == 1 and isinstance(raw[0], dict):
        identifier = raw[0].get("id") or raw[0].get("open_id") or raw[0].get("user_id")
        if isinstance(identifier, str) and identifier.strip():
            return "PRESENT"
    return "UNVERIFIED"


def active_triage(records, today):
    """Current-active work queue evidence; manual dates are not SLA promises."""
    counters = {key: collections.Counter() for key in
                ("COVERAGE", "RISK", "MANUAL_STATE", "MANUAL_OWNER",
                 "MANUAL_DATE", "NEXT_REVIEW_BUCKET")}
    for record in records:
        fields = record.get("fields") or {}
        get = lambda name: value(fields.get(name)).strip()
        if get("Workflow Lane") != "PRODUCTION_ACTIVE":
            raise RuntimeError("PROJECT_ACTIVE_MEMBERSHIP_DRIFT")
        cov = get("PM Source Coverage")
        cov = cov if cov in {"CURRENT_INPUT", "CARRYOVER_REVIEW"} else "UNCLASSIFIED"
        risk = get("PM Risk")
        risk = risk if risk in RISK_LABELS else "UNCOMPUTED_OR_UNRECOGNIZED"
        state = MANUAL_STATES.get(get("관리 상태"), "UNSET_OR_UNRECOGNIZED")
        owner = manual_owner(fields.get("관리 담당"))
        date, date_status = manual_date(fields.get("다음 확인일"))
        if date_status == "VALID":
            date_status = "PAST" if date < today else "TODAY" if date == today else "FUTURE"
        if cov != "CURRENT_INPUT":
            bucket = "SOURCE_REVIEW"
        elif risk == "HIGH":
            bucket = "HIGH_RISK"
        elif state != "REVIEW_DONE" and date_status in {"PAST", "TODAY"}:
            bucket = "MANUAL_REVIEW_DUE"
        elif risk in {"UNKNOWN", "CLOSED", "UNCOMPUTED_OR_UNRECOGNIZED"}:
            bucket = "RISK_EVIDENCE_REVIEW"
        elif risk == "MEDIUM":
            bucket = "FOLLOWUP_SIGNAL"
        elif state != "REVIEW_DONE" and (owner != "PRESENT" or date_status in {"MISSING", "INVALID"}):
            bucket = "MANUAL_PLAN_REVIEW"
        else:
            bucket = "MONITOR"
        for key, label in (("COVERAGE",cov),("RISK",risk),("MANUAL_STATE",state),
                           ("MANUAL_OWNER",owner),("MANUAL_DATE",date_status),
                           ("NEXT_REVIEW_BUCKET",bucket)):
            counters[key][label] += 1
    if any(sum(counts.values()) != len(records) for counts in counters.values()):
        raise RuntimeError("PROJECT_ACTIVE_TRIAGE_PARTITION_FAILED")
    return {key: dict(sorted(counts.items())) for key, counts in counters.items()}


def payment_bucket(raw):
    v = value(raw).lower().strip()
    if not v:
        return "MISSING"
    if re.search(r"unpaid|not paid|outstanding|미납|미수|입금 전", v):
        return "UNPAID_LIKE_NOT_BANK_VERIFIED"
    if re.search(r"partial|partially|일부|부분", v):
        return "PARTIAL_LIKE_NOT_BANK_VERIFIED"
    if v in ("paid", "payment completed", "fully paid", "결제 완료", "입금 완료", "완납"):
        return "PAID_LIKE_NOT_BANK_VERIFIED"
    if re.search(r"pending|waiting|미확인|대기|unknown", v):
        return "PENDING_OR_UNVERIFIED"
    return "OTHER_UNVERIFIED"


def stage_bucket(raw):
    v = value(raw).lower().strip()
    if not v:
        return "MISSING"
    checks = (
        ("SIF_OR_PREP", r"\bsif\b|prepayment|contract|po request"),
        ("SAMPLE_OR_QC", r"sample|\bqc\b|quality|입고|접수|검수"),
        ("LIBRARY", r"library|라이브러리"),
        ("SEQUENCING", r"sequenc|시퀀싱"),
        ("ANALYSIS", r"analy|bioinfo|분석"),
        ("DATA_OR_REPORT", r"data ready|report|statement|납품"),
        ("COMPLETE_LIKE", r"complet|finish|완료|종료"),
    )
    for label, regex in checks:
        if re.search(regex, v):
            return label
    return "OTHER_STAGE"


def quantity_bucket(raw):
    v = value(raw)
    if not v or v in ("-", "—", "no value", "N/A"):
        return "MISSING"
    try:
        from decimal import Decimal
        number = Decimal(v.replace(",", "").replace("₩", ""))
        if not number.is_finite() or number < 0:
            return "INVALID"
        return "ZERO" if number == 0 else "POSITIVE_UNVERIFIED"
    except Exception:
        return "INVALID"


def progress_bucket(raw):
    v = value(raw)
    if not v or v in ("-", "—", "no value", "N/A"):
        return "MISSING"
    try:
        from decimal import Decimal
        n = Decimal(v.replace("%", "").replace(",", ""))
        if not n.is_finite() or n < 0 or n > 100:
            return "INVALID"
        if n == 100:
            return "EXACT_100"
        if n == 0:
            return "EXACT_0"
        if n < 25:
            return "1_TO_24"
        if n < 50:
            return "25_TO_49"
        if n < 75:
            return "50_TO_74"
        return "75_TO_99"
    except Exception:
        return "INVALID"


def quote_bucket(raw):
    v = value(raw).upper().strip()
    if not v:
        return "MISSING"
    if v == "SFDC_EXACT_VERIFIED":
        return "EXACT_VERIFIED_LABEL_ONLY"
    if "UNMATCH" in v or "NO_MATCH" in v:
        return "UNMATCHED_LABEL_ONLY"
    if "HOLD" in v or "REVIEW" in v or "PENDING" in v:
        return "REVIEW_OR_HOLD"
    return "OTHER_OR_UNVERIFIED"


def workflow_bucket(raw):
    v = value(raw).lower().strip()
    if not v:
        return "MISSING"
    if re.search(r"archive|paid|receipt", v):
        return "ARCHIVED_OR_PAID_LIKE_UNVERIFIED"
    if re.search(r"bill|invoice|payment|outstanding|미수|결제", v):
        return "BILLING_LIKE"
    if re.search(r"complet|finish|완료|종료|done", v):
        return "COMPLETED_LIKE"
    if re.search(r"active|progress|ongoing|진행", v):
        return "ACTIVE_LIKE"
    if re.search(r"hold|review|pending|대기", v):
        return "HOLD_OR_PENDING"
    return "OTHER_LANE"


def present_bucket(raw):
    return "PRESENT_UNVERIFIED" if value(raw) else "MISSING"


def receipt_bucket(raw):
    v = value(raw).strip().upper()
    if not v:
        return "MISSING"
    if v == "VERIFIED":
        return "VERIFIED_LABEL_ONLY"
    if "PENDING" in v or "REVIEW" in v:
        return "REVIEW_OR_PENDING"
    return "OTHER_NOT_BANK_VERIFIED"


def classify(records):
    dimensions = {
        "PAYMENT": ("Payment State", payment_bucket),
        "STAGE": ("Current Stage", stage_bucket),
        "PROGRESS": ("Progress %", progress_bucket),
        "INVOICE_GROSS": ("Invoice Gross M KRW", quantity_bucket),
        "OUTSTANDING": ("Outstanding Balance M KRW", quantity_bucket),
        "QUOTE_MATCH": ("Quote Match State", quote_bucket),
        "LANE": ("Workflow Lane", workflow_bucket),
        "PAYMENT_OWNER": ("Payment Owner Scope", present_bucket),
        "COMPLETION_EVIDENCE": ("Completion Evidence", present_bucket),
        "RECEIPT_STATUS": ("Receipt Verification Status", receipt_bucket),
        "BANK_REFERENCE": ("Bank Receipt Reference", present_bucket),
    }
    results = {}
    for name, (field, classifier) in dimensions.items():
        counts = collections.Counter(classifier((r.get("fields") or {}).get(field))
                                     for r in records)
        if sum(counts.values()) != len(records):
            raise RuntimeError("PROJECT_AGGREGATE_COUNT_MISMATCH")
        results[name] = dict(sorted(counts.items()))
    return results


def view_conditions(view):
    prop = view.get("property") or {}
    if isinstance(prop, str):
        try:
            prop = json.loads(prop)
        except (ValueError, TypeError):
            raise RuntimeError("VIEW_PROPERTY_UNPARSEABLE")
    if not isinstance(prop, dict):
        raise RuntimeError("VIEW_PROPERTY_INVALID")
    info = prop.get("filter_info") or {}
    if not isinstance(info, dict):
        raise RuntimeError("VIEW_FILTER_INVALID")
    conditions = info.get("conditions") or []
    if not isinstance(conditions, list):
        raise RuntimeError("VIEW_CONDITIONS_INVALID")
    return info, conditions


def safe_filter_comparison(view, field_names, original_index, actual_view_keys, outside):
    """Simulate exact equality filters and compare against provider membership.

    If unsupported, report only a reason label and avoid exclusion claims.
    Neither raw condition values nor source records are logged.
    """
    info, conditions = view_conditions(view)
    if not conditions or str(info.get("conjunction") or "").lower() != "and":
        return {"SIMULATION": "UNSUPPORTED_NO_AND_FILTERS"}
    compiled = []
    for condition in conditions:
        field_name = field_names.get(condition.get("field_id"))
        if field_name not in FIELD_WHITELIST or condition.get("operator") != "is":
            return {"SIMULATION": "UNSUPPORTED_FIELD_OR_OPERATOR"}
        options = condition.get("value")
        if isinstance(options, str):
            try:
                options = json.loads(options)
            except (ValueError, TypeError):
                return {"SIMULATION": "UNSUPPORTED_VALUE_FORMAT"}
        if not isinstance(options, list) or not options or not all(
                isinstance(v, (str, int, float, bool)) for v in options):
            return {"SIMULATION": "UNSUPPORTED_VALUE_FORMAT"}
        compiled.append((field_name, {str(x).strip() for x in options}))
    predicted = set()
    for key, record in original_index.items():
        fields = record.get("fields") or {}
        if all(value(fields.get(field)).strip() in opts for field, opts in compiled):
            predicted.add(key)
    if predicted != actual_view_keys:
        return {"SIMULATION": "UNVERIFIED_MISMATCH",
                "PREDICTED_ONLY": len(predicted - actual_view_keys),
                "ACTUAL_ONLY": len(actual_view_keys - predicted)}
    result = {"SIMULATION": "MATCHES_PROVIDER_VIEW"}
    for idx, (field, opts) in enumerate(compiled, 1):
        matched = sum(value((original_index[key].get("fields") or {}).get(field)).strip() in opts
                      for key in outside)
        label = FIELD_WHITELIST[field]
        result["FILTER_" + str(idx) + "_" + label + "_OUTSIDE_MATCH"] = matched
        result["FILTER_" + str(idx) + "_" + label + "_OUTSIDE_FAIL"] = len(outside) - matched
    return result


def filter_metadata(view, field_names):
    info, conditions = view_conditions(view)
    result = collections.Counter()
    result["FILTER_CONDITIONS"] = len(conditions)
    result["FILTER_PRESENT"] = 1 if conditions else 0
    conjunction = str(info.get("conjunction") or "").lower()
    result["CONJUNCTION_" + (conjunction.upper() if conjunction in ("and", "or") else "OTHER")] = 1
    for cond in conditions:
        if not isinstance(cond, dict):
            raise RuntimeError("VIEW_CONDITION_INVALID")
        field_name = field_names.get(cond.get("field_id"), "")
        field = FIELD_WHITELIST.get(field_name, "OTHER_FIELD")
        operator = str(cond.get("operator") or "")
        operator_label = operator if operator in ALLOWED_OPERATORS else "OTHER"
        result["FILTER_" + field + "_" + operator_label] += 1
        # NEVER print condition 'value'; values could contain free-text customer data.
    return dict(sorted(result.items()))


def audit(token, root):
    table_path = root + "/tables/" + PROJECT_BOARD
    all_records = pages(table_path + "/records", token)
    view_records = {label: pages(table_path + "/records", token, {"view_id": view_id})
                    for label, view_id in VIEW_IDS.items()}
    original_index, view_keys, outside = membership(all_records, view_records)
    print("PROJECT_COVERAGE_TOTAL=" + str(len(all_records)))
    for name in VIEW_IDS:
        print("PROJECT_COVERAGE_" + name + "=" + str(len(view_keys[name])))
    print("PROJECT_COVERAGE_OUTSIDE_ALL_VIEWS=" + str(len(outside)))
    print("PROJECT_COVERAGE_OUTSIDE_PCT=" +
          str(round(100 * len(outside) / len(all_records), 2)))
    print("PROJECT_COVERAGE_KEY_UNIQUENESS_PASS=1")
    print("PROJECT_COVERAGE_OUTSIDE_THREE_OPERATIONAL_VIEWS="+str(len(outside)))
    reasons, coverage = operational_exclusion_reasons(original_index, outside)
    for reason, count in reasons.items():
        print("PROJECT_OUTSIDE_REASON_"+reason+"="+str(count))
    for label, count in coverage.items():
        print("PROJECT_OUTSIDE_SOURCE_COVERAGE_"+label+"="+str(count))
    print("PROJECT_OUTSIDE_REVIEW_REQUIRED="+str(len(outside)-reasons.get("OTHER_OWNER_SCOPE",0)))
    print("PROJECT_OUTSIDE_PARTITION_PASS no_owner_assignment=1 no_payment_inference=1")
    active = [original_index[key] for key in view_keys["ACTIVE"]]
    triage = active_triage(active, dt.datetime.now(KST).date())
    for dimension, labels in triage.items():
        for label, count in labels.items():
            print("PROJECT_ACTIVE_TRIAGE_"+dimension+"_"+label+"="+str(count))
    print("PROJECT_ACTIVE_TRIAGE_PASS records="+str(len(active))+
          " manual_due_not_delivery_deadline=1 record_writes=0")
    for label in ("OUTSIDE", "ACTIVE", "BILLING", "ARCHIVED"):
        keys = outside if label == "OUTSIDE" else view_keys[label]
        records = [original_index[key] for key in keys]
        print("PROJECT_COHORT_" + label + "_COUNT=" + str(len(records)))
        for field, cats in classify(records).items():
            for cat, count in cats.items():
                print("PROJECT_COHORT_" + label + "_" + field + "_" + cat + "=" + str(count))
    fields = pages(table_path + "/fields", token)
    field_names = {field["field_id"]: field.get("field_name") for field in fields}
    for label, view_id in VIEW_IDS.items():
        detail = get_json(table_path + "/views/" + urllib.parse.quote(view_id, safe=""), token)
        view = detail.get("view") or detail
        if not isinstance(view, dict) or view.get("view_id") != view_id:
            raise RuntimeError("PROJECT_VIEW_DETAIL_ID_MISMATCH")
        for name, count in filter_metadata(view, field_names).items():
            print("PROJECT_VIEW_" + label + "_" + name + "=" + str(count))
        for name, count in safe_filter_comparison(
                view, field_names, original_index, view_keys[label], outside).items():
            print("PROJECT_VIEW_" + label + "_" + name + "=" + str(count))
    print("PROJECT_VIEW_COVERAGE_AUDIT_PASS read_only=1 record_writes=0 "
          "raw_customer_values_logged=0 paid_state_not_bank_verified=1")


def main():
    if os.environ.get("FEISHU_PROJECT_VIEW_AUDIT_MODE", "plan") != "plan":
        raise RuntimeError("PROJECT_VIEW_READ_ONLY_MODE_REQUIRED")
    auth = request("POST", "/open-apis/auth/v3/tenant_access_token/internal",
                   body={"app_id": require("FEISHU_APP_ID"),
                         "app_secret": require("FEISHU_APP_SECRET")})
    token = extract_token(auth)
    audit(token, API)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Never log HTTP paths, tokens, original Feishu records or customer fields.
        print("PROJECT_VIEW_COVERAGE_BLOCK=" + type(exc).__name__)
        raise SystemExit(1)
