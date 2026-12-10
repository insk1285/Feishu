"""Pure immutable-ID approval counts; unknown creation dates remain blank."""
import datetime as dt
import math
from collections import defaultdict

def week(day):
    return day-dt.timedelta(days=(day.weekday()-4)%7)

def text(row, idx):
    return str(row[idx] if idx<len(row) and row[idx] is not None else "").strip()

def fields(rows, names):
    if not rows or any(rows[0].count(n)!=1 for n in names):
        raise RuntimeError("WEEKLY_QUOTE_SCHEMA")
    return [rows[0].index(n) for n in names]

def quote_counts(dedup, legacy, auto, parse_date):
    ad, rid, period=fields(dedup,["Approval KST","SFDC Record ID","Week Status"])
    approved=defaultdict(set)
    bound={}
    for row in dedup[1:]:
        if not any(str(x or "").strip() for x in row):continue
        identifier=text(row,rid)
        day=parse_date(text(row,ad))
        if not identifier or day is None:
            raise RuntimeError("WEEKLY_QUOTE_ID_OR_DATE")
        w=week(day)
        if text(row,period)!=f"{w.isoformat()} ~ {(w+dt.timedelta(days=6)).isoformat()}":
            raise RuntimeError("WEEKLY_QUOTE_PERIOD_CONFLICT")
        if identifier in bound and bound[identifier]!=w:
            raise RuntimeError("WEEKLY_QUOTE_ID_WEEK_CONFLICT")
        bound[identifier]=w
        approved[w].add(identifier)
    if not approved:raise RuntimeError("WEEKLY_QUOTE_EMPTY_EVIDENCE")
    dates=defaultdict(set)
    for rows,is_auto in ((legacy,False),(auto,True)):
        names=["salesforce_record_id","quotation_created_date"]
        if is_auto:names.append("approval_evidence")
        cols=fields(rows,names)
        for row in rows[1:]:
            identifier=text(row,cols[0])
            if identifier not in bound:continue
            if is_auto and text(row,cols[2]) not in (
                    "APPROVED_TEXT","EXISTS_IN_LEGACY","VERIFIED_LEGACY_RECORD"):
                continue
            day=parse_date(text(row,cols[1]))
            if day is not None:dates[identifier].add(day)
    result={}
    for w, ids in approved.items():
        # H requires a unique source creation date for every counted ID.
        # Do not use a Quote name, mail arrival date, or total G as a substitute.
        complete=all(len(dates[i])==1 and next(iter(dates[i]))<=w+dt.timedelta(days=6) for i in ids)
        h=sum(week(next(iter(dates[i])))==w for i in ids) if complete else ""
        result[w]=(len(ids),h)
    return result

def normalized(rows, width):
    return [(list(row)+[""]*width)[:width] for row in rows]

ACTIVE_NATIVE_HOLD="ACTIVE_QUOTE_NATIVE_SOURCE_HOLD"


def preserve_held_active_projection(old, proposed, head, formulas):
    """Keep prior numeric O:Q by exact week, never treat them as current proof.

    Only the explicitly held native-source path may call this. Do not convert
    existing formulas to RAW values. Refuse any target drift, unsupported
    Active value or mismatched identity before the caller writes.
    """
    width=len(head)
    if width!=19 or head[14:18]!=[
            "approved_active_count","approved_active_krw","approved_active_k_usd","approved_active_status"]:
        raise RuntimeError("WEEKLY_ACTIVE_PRESERVE_HEADER")
    if not old or not formulas or len(old)!=len(formulas):
        raise RuntimeError("WEEKLY_ACTIVE_PRESERVE_SNAPSHOT")
    if normalized(old,width)!=normalized(formulas,width):
        raise RuntimeError("WEEKLY_ACTIVE_PRESERVE_FORMULA_OR_DRIFT")
    if any(len(row)>width for row in old+formulas):
        raise RuntimeError("WEEKLY_ACTIVE_PRESERVE_WIDTH")
    if any(isinstance(cell,str) and cell.startswith("=") for row in formulas for cell in row):
        raise RuntimeError("WEEKLY_ACTIVE_PRESERVE_FORMULA_OR_DRIFT")
    def binding(row):
        if len(row)<2:
            raise RuntimeError("WEEKLY_ACTIVE_PRESERVE_KEY")
        try:
            start,end=map(dt.date.fromisoformat,row[:2])
        except (ValueError,TypeError):
            raise RuntimeError("WEEKLY_ACTIVE_PRESERVE_KEY") from None
        if start.weekday()!=4 or end-start!=dt.timedelta(days=6):
            raise RuntimeError("WEEKLY_ACTIVE_PRESERVE_KEY")
        return (row[0],row[1])
    prior={}
    for row in normalized(old[1:],width):
        key=binding(row)
        if key in prior:
            raise RuntimeError("WEEKLY_ACTIVE_PRESERVE_KEY")
        prior[key]=row
    result=[list(proposed[0])]
    seen=set()
    for row in proposed[1:]:
        if len(row)!=width or row[17]!=ACTIVE_NATIVE_HOLD or any(x not in ("",None) for x in row[14:17]):
            raise RuntimeError("WEEKLY_ACTIVE_PRESERVE_SCOPE")
        key=binding(row)
        if key in seen:
            raise RuntimeError("WEEKLY_ACTIVE_PRESERVE_KEY")
        seen.add(key)
        next_row=list(row)
        if key in prior:
            cells=prior[key][14:17]
            if any(x not in ("",None) and (type(x) not in (int,float) or not math.isfinite(x) or x<0)
                   for x in cells):
                raise RuntimeError("WEEKLY_ACTIVE_PRESERVE_VALUE")
            next_row[14:17]=cells
            if any(x not in ("",None) for x in cells):
                next_row[13]=str(next_row[13])+"; prior Active values retained; NOT CURRENTLY VERIFIED"
        result.append(next_row)
    if set(prior)-seen:
        raise RuntimeError("WEEKLY_ACTIVE_PRESERVE_SHRINK")
    return result


def prepare_weekly_publish(old, proposed, head, capacity, *, allow_held_active=False):
    """Only replace the owned rectangle; preserve every prior week and fail closed."""
    if not old or not proposed or proposed[0]!=head:
        raise RuntimeError("WEEKLY_PUBLISH_HEADER")
    old_head=list(old[0])
    if len(old_head)>16 and old_head[16]=="approved_active_kusd":
        old_head[16]="approved_active_k_usd"
    if old_head!=head:
        raise RuntimeError("WEEKLY_PUBLISH_HEADER")
    def keys(rows):
        values=[str(r[0]).strip() for r in rows[1:] if r and str(r[0]).strip()]
        if len(values)!=len(set(values)) or len(values)!=len(rows)-1:
            raise RuntimeError("WEEKLY_PUBLISH_KEYS")
        return set(values)
    if not keys(old).issubset(keys(proposed)) or len(proposed)<len(old):
        raise RuntimeError("WEEKLY_PUBLISH_SHRINK")
    if any(len(r)!=len(head) for r in proposed) or capacity[0]<len(proposed) or capacity[1]<len(head):
        raise RuntimeError("WEEKLY_PUBLISH_CAPACITY")
    # A reconciled week is not allowed to silently lose known approval counts.
    # A lower count or lost creation evidence may be a legitimate correction,
    # but requires a reviewed repair rather than an unattended overwrite.
    count_names=("quotation_approvals","approvals_created_in_week")
    if all(name in head for name in count_names):
        cols=[head.index(name) for name in count_names]
        by_week={str(r[0]).strip():r for r in proposed[1:]}
        def count_value(value):
            if value is None or value=="":
                return None
            if type(value) is int and value>=0:
                return value
            if type(value) is float and value.is_integer() and value>=0:
                return int(value)
            if isinstance(value,str) and value.strip().isascii() and value.strip().isdigit():
                return int(value.strip())
            raise RuntimeError("WEEKLY_PUBLISH_COUNT_FORMAT_HOLD")
        for row in old[1:]:
            before=normalized([row],len(head))[0]
            after=by_week[str(row[0]).strip()]
            for i in cols:
                prior,next_count=count_value(before[i]),count_value(after[i])
                if prior is not None and (next_count is None or next_count<prior):
                    raise RuntimeError("WEEKLY_PUBLISH_APPROVAL_REGRESSION_HOLD")
    # A valid key set does not authorize erasing another writer's existing
    # Active Quote projection. Incomplete source is UNKNOWN, not a clear.
    active_names=("approved_active_count","approved_active_krw","approved_active_k_usd")
    if all(name in head for name in active_names):
        cols=[head.index(name) for name in active_names]
        state=head.index("approved_active_status")
        by_week={str(r[0]).strip():r for r in proposed[1:]}
        for row in old[1:]:
            before=normalized([row],len(head))[0]
            after=by_week[str(row[0]).strip()]
            if any(str(before[i] if before[i] is not None else "").strip() for i in cols):
                if allow_held_active and after[state]==ACTIVE_NATIVE_HOLD:
                    if any(after[i]!=before[i] or type(after[i])!=type(before[i]) for i in cols):
                        raise RuntimeError("WEEKLY_PUBLISH_ACTIVE_PROJECTION_HOLD")
                    if tuple(after[:2])!=tuple(before[:2]):
                        raise RuntimeError("WEEKLY_PUBLISH_ACTIVE_PROJECTION_HOLD")
                    continue
                if after[state]!="VERIFIED" or any(
                        str(before[i] if before[i] is not None else "").strip()
                        and not str(after[i] if after[i] is not None else "").strip()
                        for i in cols):
                    raise RuntimeError("WEEKLY_PUBLISH_ACTIVE_PROJECTION_HOLD")
    return proposed

def verify_weekly_readback(actual, proposed, width):
    if len(actual)!=len(proposed) or normalized(actual,width)!=normalized(proposed,width):
        raise RuntimeError("WEEKLY_PUBLISH_READBACK")

def plan_gh_repair(formulas, values, counts):
    """In-memory proposal only. Never create/delete/reorder weeks or touch other cells."""
    if not formulas or not values or len(formulas)!=len(values):
        raise RuntimeError("WEEKLY_REPAIR_SNAPSHOT_SHAPE")
    if formulas[0]!=values[0] or formulas[0][:8]!=[
            "week_start","week_end","weekly_basis","opportunity_created",
            "opportunity_closed_target","opportunity_closed_won_target",
            "quotation_approvals","approvals_created_in_week"]:
        raise RuntimeError("WEEKLY_REPAIR_HEADER")
    seen=set()
    changes=[]
    summary={"weeks":0,"verified_g_weeks":0,"unknown_g_weeks":0,
             "verified_h_weeks":0,"unknown_h_weeks":0,
             "g_formula_cells":0,"h_formula_cells":0,
             "g_change_cells":0,"h_change_cells":0,
             "proposed_g_sum":0,"proposed_h_known_sum":0,
             "protected_nonblank_active_cells":0}
    for row_number,(f,v) in enumerate(zip(formulas[1:],values[1:]),2):
        if not f or not v or f[:2]!=v[:2]:
            raise RuntimeError("WEEKLY_REPAIR_ROW_BINDING")
        try:
            start,end=map(dt.date.fromisoformat,f[:2])
        except (ValueError,TypeError):
            raise RuntimeError("WEEKLY_REPAIR_DATE") from None
        if start.weekday()!=4 or end-start!=dt.timedelta(days=6) or start in seen:
            raise RuntimeError("WEEKLY_REPAIR_WEEK_KEY")
        seen.add(start)
        g,h=counts.get(start,("",""))
        if (g!="" and (type(g)!=int or g<1) or
            h!="" and (type(h)!=int or g=="" or not 0<=h<=g)):
            raise RuntimeError("WEEKLY_REPAIR_COUNT")
        summary["weeks"]+=1
        summary["protected_nonblank_active_cells"]+=sum(
            x is not None and x!="" for x in v[14:17])
        for i,label,new in ((6,"g",g),(7,"h",h)):
            summary[("unknown_" if new=="" else "verified_")+label+"_weeks"]+=1
            if new!="":summary["proposed_g_sum" if label=="g" else "proposed_h_known_sum"]+=new
            old=f[i] if i<len(f) and f[i] is not None else ""
            if isinstance(old,str) and old.startswith("="):
                summary[label+"_formula_cells"]+=1
            if old!=new:
                summary[label+"_change_cells"]+=1
                changes.append((row_number,i,new))
    if set(counts)-seen:
        raise RuntimeError("WEEKLY_REPAIR_NEW_WEEK_HOLD")
    if not seen:
        raise RuntimeError("WEEKLY_REPAIR_EMPTY")
    return changes,summary
