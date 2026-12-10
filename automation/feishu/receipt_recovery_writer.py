#!/usr/bin/env python3
"""Explicit Receipt-only recovery. No payment/issuance certification.
Use only the existing authorized workbook and verified immutable archive.
"""
import datetime as dt
import urllib.parse
from zoneinfo import ZoneInfo
from receipt_archive_storage import archive_payload
from latest_four_mirror_parity import BOOK,manifest_map


def exact_grid(left,right):
    """Permit only Sheets trailing empty cells, not type/value/order changes."""
    def trim(row):
        row=list(row)
        while row and row[-1]=="":row.pop()
        return row
    def rows(grid):
        result=[trim(row) for row in grid]
        while result and not result[-1]:result.pop()
        return result
    return rows(left)==rows(right) and all(isinstance(v,str) for r in left+right for v in r)


def recovery(api,bundle,latest,headers,rows,initial_manifest,recheck,mode,fmt="Payment Receipt"):
    result={"status":"HOLD","mirror_write_acknowledged":False,
            "readback_verified":False,"payment_certified":False}
    try:
        if mode not in ("preview","apply"):raise RuntimeError("MODE")
        old=bundle["old_mirror"]
        targets={"Payment Receipt":"Feishu Latest Receipts","Prepayments":"Feishu Latest Prepayments",
                 "Payment Outstanding":"Feishu Latest Outstanding"}
        if fmt not in targets or bundle.get("source_format","Payment Receipt")!=fmt:
            raise RuntimeError("FORMAT_UNAUTHORIZED")
        old_meta=manifest_map(initial_manifest)[fmt]
        title,expected=archive_payload(bundle,old_meta,latest)
        props=[s["properties"] for s in api("GET","?fields=sheets.properties").get("sheets",[])]
        def prop(name):
            found=[p for p in props if p.get("title")==name]
            if len(found)!=1:raise RuntimeError("SHEET_IDENTITY")
            return found[0]
        arc=prop(title);ap=arc["gridProperties"]
        if ap["rowCount"]!=len(expected) or ap["columnCount"]!=1:raise RuntimeError("ARCHIVE_SHAPE")
        def read(name,range_,render="UNFORMATTED_VALUE"):
            addr=urllib.parse.quote("'"+name+"'!"+range_,safe="")
            return api("GET","/values/"+addr+"?valueRenderOption="+render).get("values",[])
        if read(title,"A1:A"+str(len(expected)))!=expected:raise RuntimeError("ARCHIVE_CONTENT")
        result["archive_verified"]=True
        target=targets[fmt];mt="Feishu Source Manifest"
        p=prop(target);m=prop(mt);gp=p["gridProperties"];mg=m["gridProperties"]
        if not 13<=gp["columnCount"]<=52 or not 2<=gp["rowCount"]<=10002:
            raise RuntimeError("TARGET_BOUNDS")
        if not 7<=mg["columnCount"]<=52 or not 2<=mg["rowCount"]<=10002:
            raise RuntimeError("MANIFEST_BOUNDS")
        def col(n):return chr(64+n) if n<=26 else "A"+chr(64+n-26)
        target_range="A1:"+col(gp["columnCount"])+str(gp["rowCount"])
        manifest_range="A1:"+col(mg["columnCount"])+str(mg["rowCount"])
        new=[headers]+rows
        height=max(len(old),len(new));width=max(len(old[0]),len(headers))
        if height>10001 or width>52:raise RuntimeError("TARGET_CAPACITY")
        grown_rows=max(height,gp["rowCount"])
        grown_cols=max(width,gp["columnCount"])
        growth=grown_rows!=gp["rowCount"] or grown_cols!=gp["columnCount"]
        result.update(target_rows_before=gp["rowCount"],target_rows_required=height,
                      target_rows_after=grown_rows,target_columns_before=gp["columnCount"],
                      target_columns_after=grown_cols,capacity_growth_required=growth)
        post_target_range="A1:"+col(grown_cols)+str(grown_rows)
        if any(len(r)>width for r in new+old):raise RuntimeError("ROW_WIDTH")
        if any(not isinstance(v,str) or v.startswith("=") for r in new for v in r):
            raise RuntimeError("NEW_VALUE_UNVERIFIED")
        def read_preflight():
            latest_props=[v["properties"] for v in api("GET","?fields=sheets.properties").get("sheets",[])]
            for expected_prop in (p,m,arc):
                found=[v for v in latest_props if v.get("title")==expected_prop["title"]]
                if len(found)!=1 or found[0].get("sheetId")!=expected_prop["sheetId"] or found[0].get("gridProperties")!=expected_prop["gridProperties"]:
                    raise RuntimeError("TARGET_METADATA_CHANGED")
            current=read(target,target_range,"FORMULA")
            manifest=read(mt,manifest_range,"FORMULA")
            # Generated source panels are string-only; refuse formulas, extra
            # populated cells or edits anywhere in the existing target grid.
            if any(not isinstance(v,str) or v.startswith("=") for r in current for v in r):
                raise RuntimeError("TARGET_FORMULA_OR_TYPE")
            if not exact_grid(old,current) or not exact_grid(initial_manifest,manifest):
                raise RuntimeError("PRECONDITION_CHANGED")
            return manifest
        manifest=read_preflight()
        positions=[i for i,r in enumerate(manifest) if r and r[0]==fmt]
        if len(positions)!=1:raise RuntimeError("MANIFEST_ROW")
        i=positions[0]
        if len(manifest[i])!=7:raise RuntimeError("MANIFEST_WIDTH")
        updated=list(manifest[i])
        updated[1:6]=[latest["date"],dt.datetime.now(ZoneInfo("Asia/Seoul")).isoformat(),
                     latest["sheet_id"],str(len(rows)),"HEADER_MATCHED"]
        next_manifest=[list(r) for r in manifest];next_manifest[i]=updated
        def cells(data):
            return [{"values":[{"userEnteredValue":{"stringValue":v}} for v in r]} for r in data]
        requests=[{"updateCells":{"range":{"sheetId":p["sheetId"],"startRowIndex":0,
              "endRowIndex":height,"startColumnIndex":0,"endColumnIndex":width},
              "rows":cells(new),"fields":"userEnteredValue"}},
          {"updateCells":{"range":{"sheetId":m["sheetId"],"startRowIndex":i,
              "endRowIndex":i+1,"startColumnIndex":1,"endColumnIndex":6},
              "rows":cells([updated[1:6]]),"fields":"userEnteredValue"}}]
        if growth:
            requests.insert(0,{"updateSheetProperties":{"properties":{"sheetId":p["sheetId"],
                "gridProperties":{"rowCount":grown_rows,"columnCount":grown_cols}},
                "fields":"gridProperties.rowCount,gridProperties.columnCount"}})
        stable=recheck()
        if stable.get("status")!="REPEATED_OBSERVATIONS_EQUAL" or not all(
            stable.get(k) is True for k in ("identity_equal","source_equal","mirror_equal")):
            raise RuntimeError("SOURCE_DRIFT")
        read_preflight()
        result.update(old_rows=len(old)-1,new_rows=len(rows),archive_verified=True,
                      old_only_preserved=len(bundle["old_only_sheet_rows"]),
                      target_requests=len(requests),other_manifest_rows_unchanged=True)
        if mode=="preview":
            result["status"]="RECOVERY_PREVIEW_READY"
            return result
        # No replay on uncertain POST. Only readback may establish result.
        try:
            api("POST",":batchUpdate",json={"requests":requests})
            result["mirror_write_acknowledged"]=True
        except Exception:
            pass
        post_props=[v["properties"] for v in api("GET","?fields=sheets.properties").get("sheets",[])]
        found=[v for v in post_props if v.get("title")==target]
        if len(found)!=1 or found[0].get("sheetId")!=p["sheetId"] or found[0].get("gridProperties",{}).get("rowCount")!=grown_rows or found[0].get("gridProperties",{}).get("columnCount")!=grown_cols:
            raise RuntimeError("POST_CAPACITY_MISMATCH")
        if not exact_grid(new,read(target,post_target_range,"FORMULA")) or not exact_grid(next_manifest,read(mt,manifest_range,"FORMULA")):
            raise RuntimeError("POST_READBACK_MISMATCH")
        # Confirm the archive itself still matches.
        if read(title,"A1:A"+str(len(expected)))!=expected:raise RuntimeError("POST_ARCHIVE_MISMATCH")
        result.update(status="RECOVERY_WRITTEN_VERIFIED",readback_verified=True)
    except Exception as exc:
        allowed={"MODE","FORMAT_UNAUTHORIZED","SHEET_IDENTITY","ARCHIVE_SHAPE","ARCHIVE_CONTENT","TARGET_BOUNDS",
                 "MANIFEST_BOUNDS","TARGET_CAPACITY","TARGET_METADATA_CHANGED","POST_CAPACITY_MISMATCH","ROW_WIDTH","NEW_VALUE_UNVERIFIED",
                 "TARGET_FORMULA_OR_TYPE","PRECONDITION_CHANGED","MANIFEST_ROW","MANIFEST_WIDTH",
                 "SOURCE_DRIFT","POST_READBACK_MISMATCH","POST_ARCHIVE_MISMATCH"}
        result["reason"]=str(exc) if str(exc) in allowed else "RECOVERY_UNVERIFIED"
    return result


def private_recovery_writer(manifest,mode):
    from project_status_sync import SHEET,api,google
    if SHEET!=BOOK:raise RuntimeError("RECOVERY_DESTINATION_NOT_AUTHORIZED")
    session=google()
    return lambda bundle,latest,headers,rows,recheck:recovery(
        lambda method,suffix,**kw:api(session,method,suffix,**kw),
        bundle,latest,headers,rows,manifest,recheck,mode)


if __name__=="__main__":
    import sys
    try:
        from latest_four_mirror_parity import main
        if len(sys.argv)!=2 or sys.argv[1] not in ("preview","apply"):raise RuntimeError("MODE")
        raise SystemExit(main(recovery_mode=sys.argv[1]))
    except Exception:
        print("RECEIPT_RECOVERY_ONLY_HOLD",flush=True)
        raise SystemExit(1)
