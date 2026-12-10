#!/usr/bin/env python3
"""Create-once Receipt archive inside the existing private operational workbook.

Never writes the active mirror, manifest, Feishu, or payment/revenue records.
No payload, row identities, digest or private metadata are printed.
"""
import hashlib
import json
import urllib.parse

CHUNK=30000
MAX_CHUNKS=300
PREFIX="Receipt Archive v1 "
MARKER="RECEIPT_ARCHIVE_JSON_V1"


def archive_payload(bundle,old_meta,latest):
    if (bundle.get("version")!=1 or not bundle.get("old_mirror") or
        not old_meta.get("id") or not old_meta.get("date") or
        not old_meta.get("synced_at") or old_meta.get("schema")!="HEADER_MATCHED" or
        str(len(bundle["old_mirror"])-1)!=str(old_meta.get("rows")) or
        not latest.get("sheet_id") or not latest.get("date")):
        raise RuntimeError("ARCHIVE_METADATA_UNVERIFIED")
    payload={"archive_version":1,"old_manifest":old_meta,
             "latest_source":{"id":latest["sheet_id"],"date":latest["date"]},
             "preservation":bundle}
    encoded=json.dumps(payload,ensure_ascii=True,sort_keys=True,separators=(",",":"),allow_nan=False)
    digest=hashlib.sha256(encoded.encode("ascii")).hexdigest()
    chunks=[encoded[i:i+CHUNK] for i in range(0,len(encoded),CHUNK)]
    if not 1<=len(chunks)<=MAX_CHUNKS:raise RuntimeError("ARCHIVE_SIZE_LIMIT")
    fmt=bundle.get("source_format","Payment Receipt")
    prefixes={"Payment Receipt":PREFIX,"Prepayments":"Prepayment Archive v1 ",
              "Payment Outstanding":"Outstanding Archive v1 "}
    if fmt not in prefixes:raise RuntimeError("ARCHIVE_FORMAT_UNAUTHORIZED")
    return prefixes[fmt]+digest[:32],[[MARKER]]+[[part] for part in chunks]


def store_archive(api_call,bundle,old_meta,latest):
    result={"status":"HOLD","archive_written":False,
            "storage_readback_verified":False,"replacement_approved":False}
    try:
        title,expected=archive_payload(bundle,old_meta,latest)
        def properties():
            meta=api_call("GET","?fields=sheets.properties")
            return [item["properties"] for item in meta.get("sheets",[])]
        def verify(props):
            matches=[p for p in props if p.get("title")==title]
            if len(matches)!=1:return False
            grid=matches[0].get("gridProperties",{})
            if grid.get("rowCount")!=len(expected) or grid.get("columnCount")!=1:return False
            address=urllib.parse.quote("'"+title+"'!A1:A"+str(len(expected)),safe="")
            got=api_call("GET","/values/"+address+"?valueRenderOption=UNFORMATTED_VALUE").get("values",[])
            return got==expected
        props=properties()
        exists=any(p.get("title")==title for p in props)
        if exists:
            if not verify(props):
                result["reason"]="ARCHIVE_EXISTING_CONTENT_MISMATCH"
                return result
            result.update(status="ARCHIVE_ALREADY_VERIFIED",storage_readback_verified=True)
            return result
        used={p.get("sheetId") for p in props}
        sid=2037000000
        while sid in used:sid+=1
        if sid>=2147483647:raise RuntimeError("ARCHIVE_SHEET_ID_LIMIT")
        requests=[{"addSheet":{"properties":{"sheetId":sid,"title":title,
                      "gridProperties":{"rowCount":len(expected),"columnCount":1}}}},
                  {"updateCells":{"start":{"sheetId":sid,"rowIndex":0,"columnIndex":0},
                    "rows":[{"values":[{"userEnteredValue":{"stringValue":r[0]}}]} for r in expected],
                    "fields":"userEnteredValue"}}]
        # Single atomic create+populate. A transport error may mean committed:
        # do not repeat POST; only verify by reading back the immutable title.
        acknowledged=False
        try:
            api_call("POST",":batchUpdate",json={"requests":requests})
            acknowledged=True
        except Exception:
            pass
        if not verify(properties()):
            result["reason"]="ARCHIVE_CREATE_OR_READBACK_UNVERIFIED"
            return result
        result.update(status="ARCHIVE_STORED_VERIFIED" if acknowledged else "ARCHIVE_FOUND_VERIFIED_AFTER_UNCERTAIN_POST",
                      archive_written=acknowledged,storage_readback_verified=True)
    except Exception:
        result["reason"]="ARCHIVE_STORAGE_UNVERIFIED"
    return result


def private_archive_writer(old_meta):
    from latest_four_mirror_parity import BOOK
    from project_status_sync import SHEET,api,google
    if SHEET!=BOOK:raise RuntimeError("ARCHIVE_DESTINATION_NOT_AUTHORIZED")
    session=google()
    return lambda bundle,latest:store_archive(lambda method,suffix,**kw:api(session,method,suffix,**kw),
                                              bundle,old_meta,latest)


if __name__=="__main__":
    try:
        from latest_four_mirror_parity import main
        raise SystemExit(main(archive_only=True))
    except Exception:
        print("RECEIPT_ARCHIVE_ONLY_HOLD",flush=True)
        raise SystemExit(1)
