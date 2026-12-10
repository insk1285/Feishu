#!/usr/bin/env python3
"""Inspect only header shape of newest four Feishu Sheets tabs; never print cell values."""
import datetime as dt
import hashlib
import json
import os
import sys
import urllib.parse
from zoneinfo import ZoneInfo
from sheets_tab_discovery import api, TOKEN
from latest_four_formats import select, classify

def nontext_header_positions(header):
    """Allowlisted type and position only; no values, object keys or repr."""
    result = []
    for position, cell in enumerate(header, 1):
        if cell is None or isinstance(cell, str):
            continue
        kind = ("BOOLEAN" if isinstance(cell, bool) else
                "NUMBER" if isinstance(cell, (int, float)) else
                "OBJECT" if isinstance(cell, dict) else
                "ARRAY" if isinstance(cell, list) else "OTHER")
        result.append({"position": position, "type": kind})
    return result


def array_header_evidence(value, previous):
    """Structure only; no raw value, arbitrary object key or text emitted."""
    if not isinstance(value, list):
        return {"status": "NOT_ARRAY"}
    counts = {}
    text_segments = []
    text_only = bool(value)
    for item in value:
        kind = ("TEXT" if isinstance(item, str) else
                "NULL" if item is None else
                "BOOLEAN" if isinstance(item, bool) else
                "NUMBER" if isinstance(item, (int, float)) else
                "OBJECT" if isinstance(item, dict) else
                "ARRAY" if isinstance(item, list) else "OTHER")
        counts[kind] = counts.get(kind, 0) + 1
        if isinstance(item, str):
            text_segments.append(item)
        elif (isinstance(item, dict) and set(item).issubset({"type", "text"})
              and item.get("type") == "text" and isinstance(item.get("text"), str)):
            text_segments.append(item["text"])
        else:
            text_only = False
    prior_text = isinstance(previous, str) and bool(previous.strip())
    same = bool(text_only and prior_text and
                " ".join("".join(text_segments).casefold().split()) ==
                " ".join(previous.casefold().split()))
    return {"status":"DIAGNOSTIC_ONLY","element_count":len(value),
            "element_types":counts,"plain_text_segments_only":text_only,
            "previous_nonempty_text":prior_text,"previous_label_match":same}


def previous_etax_sheet(sheets, today, current_date):
    candidates = []
    for sheet in sheets:
        match = classify(sheet["title"], today)
        if match and match[0]=="eTax Invoice" and match[1].isoformat()<current_date:
            candidates.append((match[1],sheet["sheet_id"]))
    if not candidates:
        return None
    newest=max(d for d,_ in candidates)
    winners=[sid for d,sid in candidates if d==newest]
    return winners[0] if len(winners)==1 else None


def header_fingerprint(header):
    """Return only structural evidence; never disclose raw header labels."""
    # Feishu API can return JSON null for merged / unfilled header cells.
    # str(None) = "None" created false duplicate clusters across 52 columns.
    # Accept only text/null; non-text header structures are not trustworthy.
    if any(cell is not None and not isinstance(cell,str) for cell in header):
        raise RuntimeError("HEADER_CELL_NON_TEXT_TYPE")
    normalized = [str(x).strip().casefold() if x is not None else "" for x in header]
    if not any(normalized):
        raise RuntimeError("Empty header")
    seen = {}
    duplicates = []
    for pos, val in enumerate(normalized, start=1):
        if not val:
            continue
        if val in seen:
            duplicates.append((seen[val], pos))
        else:
            seen[val] = pos
    digest = hashlib.sha256(chr(31).join(normalized).encode()).hexdigest()[:16]
    return digest, len(header), duplicates


# The source's row 1 is a merged title/grouping row for these two tabs.
# Read row 2, independently confirmed against the first six raw rows.
PANEL_HEADER_ROW={"Payment Receipt":2,"eTax Invoice":2}
RECEIPT_EXPECTED={
 1:"Deposit Date",2:"Customer Name",3:"Amount (KRW)",4:"CMS No.",
 6:"Date",7:"CMS No.",8:"Amount",
 10:"Date",11:"Customer Name",12:"Amount",13:"CMS No."
}
ETAX_EXPECTED={
 1:"Comments",5:"ERP Invoice Number",10:"Project Number",16:"Amount",
 25:"Comments",26:"Sales",29:"Remark",31:"Paid? Yes ?",
 32:"Status",33:"e-Tax issued?",34:"Remark"
}
def canonical_label(label):
    return " ".join(str(label or "").casefold().split())

def etax_critical_field_evidence(header):
    """Report only position/state for paid, status and issued fields.

    Run independently of the full raw header gate: an unrelated rich-text
    cell must not mask simultaneous changes in the financial status columns.
    No raw labels, normalization of objects, or mapping approval.
    """
    report = []
    for pos in (31, 32, 33):
        expected = canonical_label(ETAX_EXPECTED[pos])
        matches = [i for i, value in enumerate(header, 1)
                   if isinstance(value, str) and canonical_label(value) == expected]
        value = header[pos - 1] if len(header) >= pos else None
        if value is None or (isinstance(value, str) and not value.strip()):
            kind = "EMPTY_OR_MISSING"
        elif not isinstance(value, str):
            kind = "NON_TEXT"
        elif canonical_label(value) == expected:
            kind = "EXPECTED_LABEL"
        else:
            kind = "DIFFERENT_TEXT"
        report.append({"position": pos, "cell_state": kind,
                       "expected_label_positions": matches})
    return {"status": "DIAGNOSTIC_ONLY", "fields": report}


def etax_identifier(value):
    """Exact digit identifiers only; numeric conversion is diagnostic, not approval."""
    import re
    if value is None or (isinstance(value,str) and not value.strip()):
        return None,"EMPTY"
    if isinstance(value,str):
        v=value.strip()
        if re.fullmatch(r"[0-9]{10,15}",v):return v,"DIGIT_TEXT"
        return None,"OTHER_TEXT"
    if type(value) is int or (type(value) is float and value.is_integer() and 0<=value<=999999999999999):
        v=str(int(value))
        if re.fullmatch(r"[0-9]{10,15}",v):return v,"SAFE_INTEGER"
    if type(value) in (int,float):return None,"UNSAFE_NUMBER"
    if type(value) is bool:return None,"BOOLEAN"
    return None,"NONSCALAR"


def etax_dated_crosswalk(previous, latest):
    """Read-only exact header/row diagnostics, not an approved field mapping.

    Inputs are bounded A1:AZ snapshots, with row 2 as the only header.
    No raw labels, invoice IDs, cell values, or hashes leave this function.
    """
    from collections import Counter
    result={"status":"HOLD","mapping_approved":False,"payment_certified":False,
            "issuance_certified":False}
    if any(not isinstance(grid,list) or not 2<=len(grid)<=10000 or
           any(not isinstance(r,list) or len(r)>52 for r in grid)
           for grid in (previous,latest)):
        result["reason"]="ETAX_CROSSWALK_GRID_INVALID"
        return result
    old,new=previous[1],latest[1]
    def label(v):return canonical_label(v) if isinstance(v,str) else ""
    def index(h):
        positions={}
        for pos,v in enumerate(h,1):
            if label(v):positions.setdefault(label(v),[]).append(pos)
        return positions
    oi,ni=index(old),index(new)
    def nonempty(v):return v is not None and (not isinstance(v,str) or bool(v.strip()))
    def at(r,p):return r[p-1] if 0<p<=len(r) else None
    def data(grid):return [r for r in grid[2:] if any(nonempty(v) for v in r)]
    od,nd=data(previous),data(latest)
    def occupied(rows,p):return sum(nonempty(at(r,p)) for r in rows)
    fields=[]
    for p in range(1,len(old)+1):
        key=label(old[p-1])
        matches=ni.get(key,[]) if key else []
        unique=bool(key and len(oi[key])==1 and len(matches)==1)
        if unique and matches[0]==p:continue
        fields.append({"previous_position":p,"previous_label_unique":bool(key and len(oi[key])==1),
                       "latest_exact_label_positions":matches,
                       "previous_populated_rows":occupied(od,p),
                       "latest_same_position_populated_rows":occupied(nd,p),
                       "unique_exact_label_match":unique})
    result.update(status="DIAGNOSTIC_ONLY",previous_data_rows=len(od),latest_data_rows=len(nd),
                  previous_header_width=len(old),latest_header_width=len(new),
                  changed_or_ambiguous_previous_positions=fields,
                  latest_unmatched_text_positions=[p for p,v in enumerate(new,1) if label(v) and label(v) not in oi],
                  latest_nontext_positions=nontext_header_positions(new))
    # ERP and CMS are independent exact identifiers. Do not pair rows by
    # customer, row order, amount, or a fuzzy label. Exclude ambiguous keys.
    key_names=("ERP Invoice Number","CMS Invoice Num")
    positions=[]
    for name in key_names:
        k=canonical_label(name)
        if len(oi.get(k,[]))!=1 or len(ni.get(k,[]))!=1:
            result["row_overlap"]={"status":"HOLD","reason":"ETAX_KEY_HEADER_UNVERIFIED"}
            return result
        positions.append((oi[k][0],ni[k][0]))
    def keys(rows,cols):
        out={}
        for r in rows:
            vals=tuple(etax_identifier(at(r,p))[0] for p in cols)
            if all(v is not None for v in vals):out.setdefault(vals,[]).append(r)
        return out
    def profile(rows,p):
        return dict(Counter(etax_identifier(at(r,p))[1] for r in rows))
    def overlap(a,b):
        shared=[k for k in a.keys()&b.keys() if len(a[k])==len(b[k])==1]
        return {"previous_valid_key_rows":sum(map(len,a.values())),
                "latest_valid_key_rows":sum(map(len,b.values())),
                "previous_duplicate_key_groups":sum(len(v)>1 for v in a.values()),
                "latest_duplicate_key_groups":sum(len(v)>1 for v in b.values()),
                "shared_unique_keys":len(shared)},shared
    independent=[]
    for kind,(op,np) in zip(("ERP","CMS"),positions):
        report,_=overlap(keys(od,[op]),keys(nd,[np]))
        independent.append({"key_type":kind,"previous_position":op,"latest_position":np,
                            "previous_types":profile(od,op),"latest_types":profile(nd,np),**report})
    result["identifier_evidence"]={"status":"DIAGNOSTIC_ONLY","independent_keys":independent,
                                   "numeric_conversion_approved":False}
    a=keys(od,[p for p,_ in positions]);b=keys(nd,[p for _,p in positions])
    combined,shared=overlap(a,b)
    comparisons=[]
    for old_pos in (28,31,32,33,34):
        k=label(at(old,old_pos))
        candidates=ni.get(k,[]) if k and len(oi[k])==1 else []
        if len(candidates)!=1:continue
        p=candidates[0]
        pairs=[(at(a[key][0],old_pos),at(b[key][0],p)) for key in shared]
        comparisons.append({"previous_position":old_pos,"latest_position":p,
                            "matched_rows":len(pairs),
                            "exact_nonempty_scalar_equal":sum(isinstance(x,str) and isinstance(y,str) and bool(x.strip()) and x==y for x,y in pairs),
                            "both_blank":sum(not nonempty(x) and not nonempty(y) for x,y in pairs)})
    result["row_overlap"]={"status":"EXACT_UNIQUE_KEY_DIAGNOSTIC_ONLY",
        "previous_valid_key_rows":sum(map(len,a.values())),"latest_valid_key_rows":sum(map(len,b.values())),
        "previous_duplicate_key_groups":sum(len(v)>1 for v in a.values()),
        "latest_duplicate_key_groups":sum(len(v)>1 for v in b.values()),
        "shared_unique_keys":len(shared),"field_comparisons":comparisons}
    return result


def panel_for_position(pos):
    if 1<=pos<=4:return 1
    if 6<=pos<=8:return 2
    if 10<=pos<=13:return 3
    return 0

def validate_panelled_header(fmt,header,duplicates):
    if fmt=="Payment Receipt":
        width,expected=13,RECEIPT_EXPECTED
        # Other panels must never share an ambiguous column. A/B, F/H,
        # J/M are independent amounts, dates and CMS identifiers.
        for first,second in duplicates:
            p1,p2=panel_for_position(first),panel_for_position(second)
            if not p1 or not p2 or p1==p2:
                raise RuntimeError("Duplicate within Receipt panel at "+str(second))
        for gap in (5,9):
            if gap<=len(header) and header[gap-1] is not None and str(header[gap-1]).strip():
                raise RuntimeError("Receipt separator unexpectedly populated at "+str(gap))
    elif fmt=="eTax Invoice":
        width,expected=35,ETAX_EXPECTED
        # The only expected repeated names are Comments and Remark.
        # Any other pair remains blocked pending raw Feishu source review.
        if not set(duplicates).issubset({(1,25),(29,34)}):
            raise RuntimeError("Unapproved duplicate eTax label positions")
    else:
        raise RuntimeError("UNKNOWN_PANELLED_FORMAT")
    if any(cell is not None and str(cell).strip() for cell in header[width:]):
        raise RuntimeError("Additional unapproved panel/header columns")
    for pos,label in expected.items():
        if canonical_label(header[pos-1]) != canonical_label(label):
            raise RuntimeError("Header label mismatch at canonical position "+str(pos))
    return "PASS_PANELLED_RAW_SCHEMA_ONLY"

def validate_header_scope(fmt, header, duplicates):
    """Permit duplicate noncanonical formula tails only after verified core.

    Payment Outstanding core is columns 1-17, Prepayments 1-19. Receipt
    multi-panel and eTax core conflicts must remain blocked for review.
    """
    # Never turn a mostly empty row into PASS after removing spurious null
    # duplicates: all financial core fields must remain visibly populated.
    required = {
        "Payment Outstanding": tuple(range(1,18)),
        "Prepayments": tuple(range(1,20)),
        "Payment Receipt": (1,2,3,4,6,7,8,10,11,12,13),
        "eTax Invoice": tuple(range(1,36))
    }.get(fmt)
    if required is None: raise RuntimeError("UNKNOWN_FEISHU_FORMAT")
    missing = [p for p in required if p>len(header) or
               header[p-1] is None or not str(header[p-1]).strip()]
    if missing:
        raise RuntimeError("Missing canonical header in "+fmt+
                           " column_positions="+",".join(map(str,missing)))
    if fmt in PANEL_HEADER_ROW:
        return validate_panelled_header(fmt,header,duplicates)
    if not duplicates:
        return "PASS"
    core_width = {"Payment Outstanding": 17, "Prepayments": 19}.get(fmt)
    if core_width:
        canonical = [str(x).strip() for x in header[:core_width]]
        if len(canonical) == core_width and all(canonical) and all(
                a > core_width and b > core_width for a, b in duplicates):
            return "REVIEW_NONCANONICAL_TRAILING_DUPLICATES"
    positions = ",".join(str(a)+":"+str(b) for a,b in duplicates)
    raise RuntimeError("Duplicate nonempty header in "+fmt+
                       " duplicate_column_pairs="+positions)


def main():
    print("STAGE: authenticate",flush=True)
    auth=api("/open-apis/auth/v3/tenant_access_token/internal",payload={
        "app_id":os.environ["FEISHU_APP_ID"],"app_secret":os.environ["FEISHU_APP_SECRET"]})
    bearer=auth.get("tenant_access_token")
    if not bearer: raise RuntimeError("AUTH_TOKEN_MISSING")
    root="/open-apis/sheets/v3/spreadsheets/"+urllib.parse.quote(TOKEN,safe="")
    print("STAGE: sheets_list",flush=True)
    sheets=api(root+"/sheets/query",bearer).get("sheets")
    if not isinstance(sheets,list): raise RuntimeError("Sheet listing unavailable")
    selected,unclassified=select(sheets,dt.datetime.now(ZoneInfo("Asia/Seoul")).date())
    if selected is None: raise RuntimeError("Exactly four formats required")
    print("FORMAT_COUNT:",len(selected))
    trailing_reviews=0
    panelled_confirmed=0
    blocked_formats=[]
    for fmt,entry in sorted(selected.items()):
        # A2 is the actual per-column header for Receipt/eTax; A1 contains
        # merged titles and must not be interpreted as column definitions.
        header_row=PANEL_HEADER_ROW.get(fmt,1)
        span=urllib.parse.quote(entry["sheet_id"]+"!A"+str(header_row)+":AZ"+str(header_row),safe="!:")
        value_root="/open-apis/sheets/v2/spreadsheets/"+urllib.parse.quote(TOKEN,safe="")
        print("STAGE: header_read FORMAT:",fmt,flush=True)
        result=api(value_root+"/values/"+span,bearer)
        value_range=result.get("valueRange")
        if not isinstance(value_range,dict): raise RuntimeError("VALUE_RANGE_MISSING")
        values=value_range.get("values") or []
        header=values[0] if values else []
        # Header type counts help distinguish null merged cells from genuine
        # duplicate labels. Only structural counts leave the runner.
        type_counts = {}
        for cell in header:
            key = "NULL" if cell is None else ("TEXT" if isinstance(cell,str) else "OTHER")
            type_counts[key] = type_counts.get(key,0)+1
        print("FORMAT:",fmt,"HEADER_CELL_TYPES:",type_counts)
        nontext = nontext_header_positions(header)
        if nontext:
            print("HEADER_NON_TEXT_STRUCTURE:",fmt,
                  json.dumps({"row":header_row,"cells":nontext},sort_keys=True),flush=True)
        if fmt=="eTax Invoice":
            print("ETAX_CRITICAL_FIELD_EVIDENCE:",
                  json.dumps(etax_critical_field_evidence(header),sort_keys=True),flush=True)
        if fmt=="eTax Invoice" and len(header)>=28 and isinstance(header[27],list):
            # Only the affected header cell, from the previous dated raw tab.
            # Comparison cannot approve the current header or mirror.
            prior=None
            prior_sid=previous_etax_sheet(sheets,dt.datetime.now(ZoneInfo("Asia/Seoul")).date(),entry["date"])
            if prior_sid:
                try:
                    prior_span=urllib.parse.quote(prior_sid+"!AB2:AB2",safe="!:")
                    prior_rows=(api(value_root+"/values/"+prior_span,bearer).get("valueRange") or {}).get("values") or []
                    if len(prior_rows)==1 and len(prior_rows[0])==1:
                        prior=prior_rows[0][0]
                except Exception:
                    pass
            print("ETAX_AB2_ARRAY_EVIDENCE:",
                  json.dumps(array_header_evidence(header[27],prior),sort_keys=True),flush=True)
        if fmt=="eTax Invoice":
            crosswalk={"status":"HOLD","mapping_approved":False}
            try:
                prior_sid=previous_etax_sheet(sheets,dt.datetime.now(ZoneInfo("Asia/Seoul")).date(),entry["date"])
                def bounded_grid(sid):
                    matches=[t for t in sheets if t.get("sheet_id")==sid]
                    if not sid or len(matches)!=1:raise RuntimeError("ETAX_SOURCE_ID_UNVERIFIED")
                    gp=matches[0].get("grid_properties",{})
                    height,width=gp.get("row_count"),gp.get("column_count")
                    if type(height) is not int or type(width) is not int or not 2<=height<=10000 or not 1<=width<=52:
                        raise RuntimeError("ETAX_SOURCE_BOUNDS_UNVERIFIED")
                    last=chr(64+width) if width<=26 else "A"+chr(64+width-26)
                    interval=urllib.parse.quote(sid+"!A1:"+last+str(height),safe="!:")
                    grid=(api(value_root+"/values/"+interval,bearer).get("valueRange") or {}).get("values")
                    if not isinstance(grid,list) or not 2<=len(grid)<=height or any(not isinstance(r,list) or len(r)>width for r in grid):
                        raise RuntimeError("ETAX_GRID_UNVERIFIED")
                    return grid
                if prior_sid:
                    before=bounded_grid(prior_sid)
                    after=bounded_grid(entry["sheet_id"])
                    # API may omit trailing empty cells on differently sized reads.
                    def trim(h):
                        out=list(h)
                        while out and out[-1] is None:out.pop()
                        return out
                    if trim(after[1])!=trim(header):raise RuntimeError("ETAX_HEADER_READ_DRIFT")
                    crosswalk=etax_dated_crosswalk(before,after)
                else:crosswalk["reason"]="ETAX_PREVIOUS_SOURCE_NOT_UNIQUE"
            except Exception:
                crosswalk={"status":"HOLD","reason":"ETAX_CROSSWALK_READ_UNVERIFIED","mapping_approved":False}
            print("ETAX_DATED_CROSSWALK:",json.dumps(crosswalk,sort_keys=True),flush=True)
        try:
            fingerprint,width,duplicates=header_fingerprint(header)
            print("FORMAT:",fmt,"HEADER_COLUMNS:",width,"HEADER_FINGERPRINT:",fingerprint)
            scope=validate_header_scope(fmt,header,duplicates)
        except RuntimeError as exc:
            blocked_formats.append(fmt)
            print("SCHEMA_HEADER_BLOCKED:",fmt,str(exc),flush=True)
            continue
        if scope=="PASS_PANELLED_RAW_SCHEMA_ONLY":
            panelled_confirmed+=1
            print("SCHEMA_HEADER_PANELLED:",fmt,"ROW:",header_row,
                  "VALIDATED_PANELS:",3 if fmt=="Payment Receipt" else 1,
                  "FINANCIAL_VERIFICATION: NOT_PERFORMED")
        elif scope != "PASS":
            trailing_reviews += 1
            core={"Payment Outstanding":17,"Prepayments":19}[fmt]
            print("SCHEMA_HEADER_REVIEW:",fmt,
                  "CANONICAL_COLUMNS: 1-"+str(core)+" UNIQUE_NONEMPTY",
                  "TRAILING_DUPLICATES:",len(duplicates),
                  "FIRST_LAST_DUPLICATE:",duplicates[0],duplicates[-1])
    if blocked_formats:
        print("SCHEMA_AUDIT: REVIEW_REQUIRED")
        print("CELL_CONTENT_LOGGING: DISABLED")
        raise RuntimeError("HEADER_VALIDATION_BLOCKED_FORMATS="+",".join(blocked_formats))
    print("SCHEMA_AUDIT:", "PASS_STRUCTURAL_PANELLED_RAW_HEADER_ONLY" if panelled_confirmed else
           ("PASS_CANONICAL_REVIEW_TRAILING" if trailing_reviews else "PASS"))
    print("CELL_CONTENT_LOGGING: DISABLED")
    print("PAYMENT_CERTIFIED: NO; ETAX_ISSUANCE_CERTIFIED: NO")
    print("BASE_WRITES: 0")
if __name__=="__main__":
    try: main()
    except Exception as exc:
        diagnostic=str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__
        print("SCHEMA_AUDIT_FAILED:",diagnostic,file=sys.stderr)
        sys.exit(1)
