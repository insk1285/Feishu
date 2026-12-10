#!/usr/bin/env python3
"""Idempotent, isolated Feishu Lead views with source/sink parity checks.

Four explicitly managed, source-verified grid views, filtered to recent-year eligible Leads.
Never sends email, edits SFDC/QQ, creates an Account, deletes records, or
modifies other Feishu tables/views. Safe read-only mode by default.
"""
import argparse
import json
import sys
from collections import Counter

import lead_mail_description_sync as lead
import lead_eligibility as age
from sales_home_links import API, BASE, pages, request
from base_readonly_probe import SafeFeishuHTTPError, safe_provider_code

TABLE = lead.TABLE
MAIL_CLASS = "메일 발송 증거 없음"
AFTER_CLASS = "발송 확인 (Lead 생성 후)"
BEFORE_CLASS = "Lead 생성 전만 발송"
VIEWS = (
    ("01 · 발송 증거 없음 · Description 있음", MAIL_CLASS, "있음"),
    ("02 · 발송 증거 없음 · Description 없음", MAIL_CLASS, "없음"),
    ("06 · 최근 1년 · Lead 생성 후 발송 확인", AFTER_CLASS, None),
    ("07 · 최근 1년 · Lead 생성 전만 발송", BEFORE_CLASS, None),
)
CHECK_FIELDS = (
    "Lead ID", "고객명", "Account (고객 입력 원문)", "Email",
    "Lead Created", "Lead Status", "Description", "Description 있음",
    "내 메일 연락 여부", "연락 구분", "생성 후 발송 횟수",
    "생성 전 발송 횟수", "최근 발송일", "메일 증거 Message-ID",
    "메일 수신 유형", "처리 방향", "메일 원본 확인시각",
)

def expected_ids(rows, description, mail_class=MAIL_CLASS):
    today=age.today_kst()
    return {key for key, fields in rows.items()
            if fields["연락 구분"] == mail_class
            and (description is None or fields["Description 있음"] == description)
            and age.eligibility(fields,today) == "eligible"}

def filter_definition(field_ids, description, mail_class=MAIL_CLASS):
    conditions = [
        {"field_id": field_ids["연락 구분"], "operator": "is",
         "value": json.dumps([mail_class], ensure_ascii=False)},
        {"field_id": field_ids[age.ELIGIBILITY_FIELD], "operator": "is",
         "value": json.dumps([age.LABELS["eligible"]], ensure_ascii=False)},
    ]
    if description is not None:
        conditions.append({
            "field_id": field_ids["Description 있음"], "operator": "is",
            "value": json.dumps([description], ensure_ascii=False),
        })
    return {"conjunction": "and", "conditions": conditions}

def filter_diagnostics(observed, wanted):
    """Fixed reason codes and counts only; never log native IDs or values."""
    def canonical(value):
        if not isinstance(value, dict):
            return None, "NOT_OBJECT"
        if value.get("conjunction") != "and":
            return None, "CONJUNCTION"
        conditions = value.get("conditions")
        if not isinstance(conditions, list) or not conditions:
            return None, "CONDITIONS_SHAPE"
        result = {}
        for item in conditions:
            if not isinstance(item, dict):
                return None, "TERM_SHAPE"
            if item.get("operator") != "is":
                return None, "OPERATOR"
            field = item.get("field_id")
            if not isinstance(field, str) or not field:
                return None, "FIELD_SHAPE"
            if field in result:
                return None, "DUPLICATE_FIELD"
            if item.get("conditions") or item.get("children"):
                return None, "NESTED_TERM"
            val = item.get("value")
            try:
                parsed = json.loads(val) if isinstance(val, str) else val
            except (TypeError, ValueError):
                return None, "VALUE_JSON"
            if (not isinstance(parsed, list) or len(parsed) != 1
                    or not isinstance(parsed[0], str) or not parsed[0]):
                return None, "VALUE_SHAPE"
            result[field] = parsed[0]
        return result, "VALID"

    expected, expected_state = canonical(wanted)
    actual, actual_state = canonical(observed)
    result = {"state": "MATCH", "observed_state": actual_state,
              "expected_state": expected_state, "missing_fields": None,
              "extra_fields": None, "value_mismatches": None}
    if expected is None or actual is None:
        result["state"] = "INVALID_EXPECTED" if expected is None else "INVALID_OBSERVED"
        return result
    result["missing_fields"] = len(expected.keys() - actual.keys())
    result["extra_fields"] = len(actual.keys() - expected.keys())
    result["value_mismatches"] = sum(
        actual[k] != expected[k] for k in actual.keys() & expected.keys())
    if actual != expected:
        result["state"] = "CONTRACT_MISMATCH"
    return result


def filter_matches(observed, wanted):
    """Compare the exact flat filter contract; malformed or duplicate terms never pass."""
    return filter_diagnostics(observed, wanted)["state"] == "MATCH"


def check_parity(source, feishu):
    if len(source) < 450 or len(source) != len(feishu):
        raise RuntimeError("LEAD_SOURCE_SINK_ROW_COUNT_MISMATCH")
    if set(source) != set(feishu):
        raise RuntimeError("LEAD_SOURCE_SINK_ID_MISMATCH")
    for key, row in source.items():
        fields = feishu[key]
        for field in CHECK_FIELDS:
            if lead.norm(fields.get(field)) != row[field]:
                raise RuntimeError("LEAD_SOURCE_SINK_VALUE_MISMATCH")
    return Counter((r["연락 구분"], r["Description 있음"]) for r in source.values())

VIEW_OPERATIONS = {"GET_VIEW": "GET", "CREATE_VIEW": "POST", "PATCH_FILTER": "PATCH"}


def view_call(operation, path, token, body=None):
    """One existing request only; emit fixed operation and safe error metadata."""
    if operation not in VIEW_OPERATIONS:
        raise RuntimeError("LEAD_VIEW_OPERATION_INVALID")
    try:
        result = request(VIEW_OPERATIONS[operation], path, token=token,
                         body=body, safe_http_errors=True)
    except SafeFeishuHTTPError as exc:
        print("LEAD_VIEW_API_FAILURE operation="+operation+" http="+exc.status+
              " code="+exc.provider_code, file=sys.stderr, flush=True)
        raise RuntimeError("LEAD_VIEW_API_REQUEST_FAILED") from None
    if not isinstance(result, dict) or result.get("code") != 0:
        code = safe_provider_code(result.get("code") if isinstance(result, dict) else None)
        print("LEAD_VIEW_API_FAILURE operation="+operation+" http=NONE code="+code,
              file=sys.stderr, flush=True)
        raise RuntimeError("LEAD_VIEW_API_REQUEST_FAILED")
    return result.get("data") or {}


def get_one_view(root, token, view_id):
    data = view_call("GET_VIEW", root + "/views/" + view_id, token)
    view = data.get("view") or {}
    if view.get("view_id") != view_id:
        raise RuntimeError("LEAD_VIEW_READBACK_ID_MISMATCH")
    return view

def visible_ids(records):
    """Return unique visible Lead keys; never emit keys in diagnostic output."""
    actual = set()
    for record in records:
        key = lead.norm((record.get("fields") or {}).get("Lead ID"))
        if not key or key in actual:
            raise RuntimeError("LEAD_VIEW_DUPLICATE_OR_MISSING_KEY")
        actual.add(key)
    return actual


def membership_delta(actual, expected, universe):
    """Counts only. A preview cannot certify an incorrect filter."""
    if not actual <= universe or not expected <= universe:
        raise RuntimeError("LEAD_VIEW_PREVIEW_OUTSIDE_SOURCE")
    return {"visible": len(actual), "expected": len(expected),
            "matched": len(actual & expected),
            "extra": len(actual - expected), "missing": len(expected - actual),
            "filter_verified": False, "source_writes": 0, "target_writes": 0}


def final_view_acceptance(before, after, expected, visible, filters_verified):
    """Pure value/record-preservation gate. Exact all-four partition required."""
    names={x[0] for x in VIEWS}
    if set(expected)!=names or set(visible)!=names or set(filters_verified)!=names:
        raise RuntimeError("LEAD_REPAIR_VIEW_SCOPE_HOLD")
    if before!=after:
        raise RuntimeError("LEAD_REPAIR_RECORDS_CHANGED")
    if any(filters_verified[n] is not True or expected[n]!=visible[n] for n in names):
        raise RuntimeError("LEAD_REPAIR_VIEW_MEMBERSHIP_HOLD")
    if any(not expected[n]<=set(before) for n in names):
        raise RuntimeError("LEAD_REPAIR_OUTSIDE_SOURCE")
    if sum(len(expected[n]) for n in names)!=len(set().union(*expected.values())):
        raise RuntimeError("LEAD_REPAIR_VIEW_OVERLAP")
    return {"records_preserved":len(before),"views_verified":len(names),
            "visible_total":sum(len(x) for x in visible.values()),
            "record_writes":0,"view_scope_only":True}


def main(apply=False, require_verified=False):
    # Google source freshness is checked before ANY Feishu write.
    source = lead.sheets_data()
    token = lead.auth()
    tables = [r for r in pages(API + "/tables", token) if r.get("name") == TABLE]
    if len(tables) != 1:
        raise RuntimeError("EXACTLY_ONE_LEAD_TABLE_REQUIRED")
    table_id = tables[0].get("table_id")
    root = API + "/tables/" + table_id
    fields = list(pages(root + "/fields", token))
    ids = {f.get("field_name"): f.get("field_id") for f in fields
           if f.get("type") in ((1, 3) if f.get("field_name") in lead.SINGLE_SELECT_OPTIONS else (1,)) and f.get("field_id")}
    if not {"연락 구분", "Description 있음", age.ELIGIBILITY_FIELD} <= set(ids):
        raise RuntimeError("LEAD_FILTER_FIELDS_MISSING_OR_WRONG_TYPE")

    originals = list(pages(root + "/records", token))
    observed = {}
    for rec in originals:
        row = rec.get("fields") or {}
        key = lead.norm(row.get("Lead ID"))
        if not key or key in observed or not rec.get("record_id"):
            raise RuntimeError("FEISHU_LEAD_KEY_DUPLICATED_OR_MISSING")
        observed[key] = row
    counts = check_parity(source, observed)
    today=age.today_kst()
    for key,row in source.items():
        if lead.norm(observed[key].get(age.ELIGIBILITY_FIELD)) != age.label(row,today):
            raise RuntimeError("LEAD_CONTACT_ELIGIBILITY_SINK_MISMATCH")
    current_eligibility=age.stats(source.values(),today)
    print("LEAD_CONTACT_AGE_WINDOW="+json.dumps(current_eligibility,ensure_ascii=False),flush=True)
    print("LEAD_VIEWS_SOURCE_SINK_PARITY_PASS=" +
          json.dumps({"records": len(source),
            "mail_no_evidence_desc_present": counts[(MAIL_CLASS, "있음")],
            "mail_no_evidence_desc_missing": counts[(MAIL_CLASS, "없음")]},
            ensure_ascii=False), flush=True)

    views = list(pages(root + "/views", token))
    names = [v.get("view_name") for v in views]
    verified_count = 0
    for name, mail_class, description in VIEWS:
        if names.count(name) > 1:
            raise RuntimeError("DUPLICATE_MANAGED_LEAD_VIEW")
        matches = [v for v in views if v.get("view_name") == name]
        view_id = matches[0].get("view_id") if matches else None
        wanted = filter_definition(ids, description, mail_class)
        if not view_id and not apply:
            print("LEAD_VIEW_MISSING_DRY_RUN=" + name, flush=True)
            continue
        if not view_id:
            result = view_call("CREATE_VIEW", root + "/views", token,
                body={"view_name": name, "view_type": "grid"})
            new = result.get("view") or {}
            view_id = new.get("view_id") or result.get("view_id")
            if not view_id:
                raise RuntimeError("CREATED_LEAD_VIEW_ID_MISSING")
        view = get_one_view(root, token, view_id)
        if view.get("view_type") != "grid" or view.get("view_name") != name:
            raise RuntimeError("LEAD_VIEW_TYPE_OR_NAME_CHANGED")
        diagnostic = filter_diagnostics((view.get("property") or {}).get("filter_info"), wanted)
        if diagnostic["state"] != "MATCH":
            print("LEAD_VIEW_FILTER_DIAGNOSTIC=" + json.dumps(diagnostic, sort_keys=True), flush=True)
            if not apply:
                print("LEAD_VIEW_FILTER_NEEDS_UPDATE=" + name, flush=True)
                before = (view.get("property") or {}).get("filter_info")
                actual = visible_ids(pages(root + "/records", token, {"view_id": view_id}))
                after = get_one_view(root, token, view_id)
                if (after.get("property") or {}).get("filter_info") != before:
                    raise RuntimeError("LEAD_VIEW_PREVIEW_FILTER_CHANGED")
                delta = membership_delta(actual, expected_ids(source, description, mail_class), set(source))
                print("LEAD_VIEW_MEMBERSHIP_PREVIEW=" + json.dumps(delta, sort_keys=True), flush=True)
                continue
            view_call("PATCH_FILTER", root + "/views/" + view_id,
                token, body={"property": {"filter_info": wanted}})
            view = get_one_view(root, token, view_id)
            if not filter_matches((view.get("property") or {}).get("filter_info"), wanted):
                raise RuntimeError("LEAD_VIEW_FILTER_READBACK_MISMATCH")
        actual_ids = set()
        for record in pages(root + "/records", token, {"view_id": view_id}):
            key = lead.norm((record.get("fields") or {}).get("Lead ID"))
            if not key or key in actual_ids:
                raise RuntimeError("LEAD_VIEW_DUPLICATE_OR_MISSING_KEY")
            actual_ids.add(key)
        expected = expected_ids(source, description, mail_class)
        if actual_ids != expected:
            raise RuntimeError("LEAD_VIEW_VISIBLE_RECORD_MISMATCH")
        verified_count += 1
        print("LEAD_VIEW_VERIFIED=" + json.dumps({"view": name, "count": len(expected),
            "url": f"https://ocnz4cb25scn.feishu.cn/base/{BASE}?table={table_id}&view={view_id}"},
            ensure_ascii=False), flush=True)
    if apply:
        # Do not certify a partially applied or concurrently changed set.
        final_source=lead.sheets_data()
        if final_source!=source or age.today_kst()!=today:
            raise RuntimeError("LEAD_REPAIR_SOURCE_CHANGED")
        final_records={}
        for rec in pages(root+"/records",token):
            key=lead.norm((rec.get("fields") or {}).get("Lead ID"))
            if not key or key in final_records or not rec.get("record_id"):
                raise RuntimeError("LEAD_REPAIR_RECORD_KEY_HOLD")
            final_records[key]=rec
        initial_records={lead.norm((r.get("fields") or {}).get("Lead ID")):r for r in originals}
        final_views=list(pages(root+"/views",token))
        expected,visible,verified={},{},{}
        for name,mail_class,description in VIEWS:
            found=[v for v in final_views if v.get("view_name")==name]
            if len(found)!=1 or not found[0].get("view_id"):
                raise RuntimeError("LEAD_REPAIR_VIEW_SCOPE_HOLD")
            vid=found[0]["view_id"]
            first=get_one_view(root,token,vid)
            visible[name]=visible_ids(pages(root+"/records",token,{"view_id":vid}))
            second=get_one_view(root,token,vid)
            wanted=filter_definition(ids,description,mail_class)
            verified[name]=(first==second and first.get("view_type")=="grid"
                and first.get("view_name")==name
                and filter_matches((first.get("property") or {}).get("filter_info"),wanted))
            expected[name]=expected_ids(source,description,mail_class)
        result=final_view_acceptance(initial_records,final_records,expected,visible,verified)
        print("LEAD_REPAIR_FINAL_ACCEPTANCE="+json.dumps(result,sort_keys=True),flush=True)
    complete = verified_count == len(VIEWS)
    print(f"LEAD_VIEW_AUDIT_PASS={int(complete)} MODE=" + ("APPLY" if apply else "READ_ONLY"), flush=True)
    print(f"LEAD_VIEW_COUNT_VERIFIED={verified_count}", flush=True)
    if not complete and (require_verified or apply):
        raise RuntimeError("LEAD_VIEW_VERIFICATION_INCOMPLETE")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--require-verified", action="store_true", help="Fail an audit if a managed view needs repair")
    arg = parser.parse_args()
    try:
        main(arg.apply, arg.require_verified)
    except Exception as exc:
        print("LEAD_VIEW_SYNC_FAILED=" + str(exc), file=sys.stderr)
        sys.exit(1)
