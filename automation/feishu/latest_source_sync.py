#!/usr/bin/env python3
"""Mirror newest authorized Feishu sources into private generated Sheets; no Feishu writes."""
import datetime as dt
import json
import os
import re
import urllib.parse
from collections import Counter
from zoneinfo import ZoneInfo
from latest_four_formats import classify, select
from sheets_tab_discovery import api as feishu, TOKEN
from base_readonly_probe import request, require
from payment_table_audit import list_pages

DESTS={'Payment Outstanding':'Feishu Latest Outstanding','Payment Receipt':'Feishu Latest Receipts','Prepayments':'Feishu Latest Prepayments','eTax Invoice':'Feishu Latest eTax','Online-Project':'Feishu Latest Online'}
LIMIT=10000
HISTORY='Feishu eTax History'
HISTORY_DATE='Source Sheet Date'
# Only what reconciliation reads: keeps the tab narrow (readback is A:AZ) and
# copies no customer names or remarks.
HISTORY_COLUMNS=('CMS Invoice Num','Quotation Number','Project Number','Amount','Sales')

def text(value):
    if value is None:return ''
    if isinstance(value,list):return ' '.join(text(v) for v in value)
    if isinstance(value,dict):return text(value.get('text',value.get('name',value.get('value',json.dumps(value,ensure_ascii=False)))))
    return str(value)
def norm(value):return re.sub(r'[^a-z0-9]','',text(value).lower())
def shape(grid):
    """Find a real header within title rows; otherwise preserve the grid as raw columns."""
    known={'projectnumber','subprojectnumber','projectno','contractnumber','invoicenumber','customername','currency','amount','paymentamount','quotationnumber'}
    scores=[sum(norm(c) in known for c in r) for r in grid[:20]]
    index=max(range(len(scores)),key=scores.__getitem__) if scores else 0
    identified=bool(scores and scores[index]>=2)
    width=max((len(r) for r in grid),default=0)
    if not width:raise RuntimeError('EMPTY_SOURCE')
    base=grid[index] if identified else ['Column '+str(i+1) for i in range(width)]
    seen=Counter();headers=[]
    for i in range(width):
        h=text(base[i]).strip() if i<len(base) else ''
        h=h or 'Column '+str(i+1);seen[h]+=1
        headers.append(h if seen[h]==1 else h+' ['+str(seen[h])+']')
    rows=[r+['']*(width-len(r)) for r in grid[index+1:] if any(text(v).strip() for v in r)] if identified else [r+['']*(width-len(r)) for r in grid if any(text(v).strip() for v in r)]
    return headers,rows,'HEADER_MATCHED' if identified else 'RAW_GRID_REVIEW'
def snapshot_readback_equal(expected, observed):
    """Compare every generated cell after a Sheets readback, no values logged.

    Sheets values API trims trailing empty cells in returned rows; only those
    empty cells can be ignored. Differences inside rows, extra nonempty cells,
    reordered rows and changed field values must fail closed.
    """
    if (not isinstance(expected, list) or not isinstance(observed, list)
            or not expected or len(expected) != len(observed)):
        return False
    if not all(isinstance(r, list) for r in expected + observed):
        return False
    width = max((len(r) for r in expected), default=0)
    if width <= 0:
        return False
    for source_row, mirror_row in zip(expected, observed):
        if any(text(v) for v in mirror_row[width:]):
            return False
        source = [text(v) for v in source_row[:width]]
        mirrored = [text(v) for v in mirror_row[:width]]
        source += [''] * (width - len(source))
        mirrored += [''] * (width - len(mirrored))
        if source != mirrored:
            return False
    return True


def validate_etax_raw_header(grid):
    """Require the existing independent eTax raw schema before any projection."""
    from latest_four_schema_audit import header_fingerprint, validate_header_scope
    if len(grid) < 2 or not isinstance(grid[1], list):
        raise RuntimeError("ETAX_RAW_HEADER_MISSING")
    header = grid[1]
    try:
        _, _, duplicates = header_fingerprint(header)
        validate_header_scope("eTax Invoice", header, duplicates)
    except RuntimeError:
        # Never echo a raw header or private cell.
        raise RuntimeError("ETAX_RAW_HEADER_BLOCKED") from None


def read_grid(token,tab):
    count=int(tab.get('grid_properties',{}).get('row_count') or LIMIT)
    cols=int(tab.get('grid_properties',{}).get('column_count') or 52)
    if count>LIMIT or cols>52:raise RuntimeError('SOURCE_EXCEEDS_BOUNDS')
    span=urllib.parse.quote(tab['sheet_id']+'!A1:AZ'+str(count),safe='!:')
    data=feishu('/open-apis/sheets/v2/spreadsheets/'+TOKEN+'/values/'+span,token)
    return (data.get('valueRange') or {}).get('values') or []


def etax_history(token,tabs,today):
    """Every monthly eTax worksheet, projected onto the reconciliation columns.

    Paid invoices leave Outstanding, and only the newest eTax month is
    mirrored, so older paid invoices had no invoice row to reconcile against.
    A month whose header does not pass the same eTax checks is skipped
    (counted, never echoed); it cannot block the latest mirror.
    """
    from latest_four_mirror_parity import validate_structure
    months=sorted(((match[1],t) for t in tabs if isinstance(t.get('title'),str)
                   for match in [classify(t['title'],today)] if match and match[0]=='eTax Invoice'),
                  key=lambda x:x[0])
    headers=[HISTORY_DATE]+list(HISTORY_COLUMNS)
    rows=[];skipped=0
    for day,tab in months:
        grid=read_grid(token,tab)
        try:
            validate_etax_raw_header(grid)
        except RuntimeError:
            skipped+=1;continue
        names,body,schema=shape([[text(v) for v in r] for r in grid])
        if (schema!='HEADER_MATCHED' or validate_structure('eTax Invoice',names)!='MIRROR_STRUCTURAL_MATCH'
                or not set(HISTORY_COLUMNS).issubset(names)):
            skipped+=1;continue
        for r in body:
            row=dict(zip(names,r))
            if row['CMS Invoice Num'].strip():
                rows.append([day.isoformat()]+[row[h] for h in HISTORY_COLUMNS])
    print('ETAX_HISTORY months='+str(len(months))+' skipped='+str(skipped)+' rows='+str(len(rows)))
    if not rows:raise RuntimeError('ETAX_HISTORY_EMPTY')
    return headers,rows


def collect():
    now=dt.datetime.now(ZoneInfo('Asia/Seoul'));stamp=now.isoformat()
    auth=feishu('/open-apis/auth/v3/tenant_access_token/internal',payload={'app_id':require('FEISHU_APP_ID'),'app_secret':require('FEISHU_APP_SECRET')})
    token=auth.get('tenant_access_token')
    if not token:raise RuntimeError('AUTH_FAILED')
    tabs=feishu('/open-apis/sheets/v3/spreadsheets/'+TOKEN+'/sheets/query',token).get('sheets')
    selected,_=select(tabs,now.date())
    if selected is None:raise RuntimeError('MISSING_LATEST_FORMAT')
    snapshots={}
    for fmt,item in selected.items():
        tab=next(t for t in tabs if t['sheet_id']==item['sheet_id'])
        grid=read_grid(token,tab)
        if fmt == "eTax Invoice":
            # Reject before text() can erase type evidence, and before publish().
            validate_etax_raw_header(grid)
        headers,rows,schema=shape([[text(v) for v in r] for r in grid])
        if fmt == "eTax Invoice":
            from latest_four_mirror_parity import validate_structure
            if schema != "HEADER_MATCHED" or validate_structure(fmt, headers) != "MIRROR_STRUCTURAL_MATCH":
                raise RuntimeError("ETAX_PROJECTED_HEADER_BLOCKED")
        if not rows:raise RuntimeError('EMPTY_SOURCE_REFUSE_OVERWRITE')
        snapshots[fmt]={'title':DESTS[fmt],'headers':headers,'rows':rows,'schema':schema,'source_date':item['date'],'source_id':item['sheet_id'],'synced_at':stamp}
    headers,rows=etax_history(token,tabs,now.date())
    snapshots['eTax History']={'title':HISTORY,'headers':headers,'rows':rows,'schema':'HEADER_MATCHED','source_date':now.date().isoformat(),'source_id':'ALL_ETAX_MONTHS','synced_at':stamp}
    prefix='/open-apis/bitable/v1/apps/'+urllib.parse.quote(require('FEISHU_BASE_APP_TOKEN'),safe='')
    tables=list(list_pages(prefix+'/tables',token));matches=[t for t in tables if t.get('name')=='Online-Project']
    if len(matches)!=1:raise RuntimeError('ONLINE_SOURCE_AMBIGUOUS')
    root=prefix+'/tables/'+matches[0]['table_id']
    fields=list(list_pages(root+'/fields',token));records=list(list_pages(root+'/records',token))
    ids=[r.get('record_id') for r in records]
    if not ids or not all(ids) or len(set(ids))!=len(ids):raise RuntimeError('ONLINE_RECORD_IDS_INVALID')
    headers=['Feishu Record ID']+[f['field_name'] for f in fields]
    rows=[[r['record_id']]+[text((r.get('fields') or {}).get(h)) for h in headers[1:]] for r in records]
    snapshots['Online-Project']={'title':DESTS['Online-Project'],'headers':headers,'rows':rows,'schema':'BASE_FIELDS','source_date':now.date().isoformat(),'source_id':matches[0]['table_id'],'synced_at':stamp}
    return snapshots

def publish(session,snapshots):
    from project_status_sync import api,SHEET
    manifest=[['Source','Source Date','Synced At KST','Source ID','Rows','Schema','Meaning']]
    tables={}
    for fmt,s in snapshots.items():
        tables[s['title']]=[s['headers']]+s['rows']
        meaning={'Payment Outstanding':'Outstanding snapshot; absence is not payment evidence','Payment Receipt':'Receipt evidence; no automatic invoice settlement','Prepayments':'Prepayment evidence; not issued revenue','eTax Invoice':'eTax source; issuance requires explicit evidence','Online-Project':'Project status; forecast is not revenue','eTax History':''}[fmt]
        if fmt=='eTax History':continue  # its own tab; manifest readers expect the five sources
        manifest.append([fmt,s['source_date'],s['synced_at'],s['source_id'],len(s['rows']),s['schema'],meaning])
    tables['Feishu Source Manifest']=manifest
    meta=api(session,'GET','?fields=sheets.properties')
    props={s['properties']['title']:s['properties'] for s in meta.get('sheets',[])}
    requests=[];nextid=2036102801
    used={p['sheetId'] for p in props.values()}
    for title,rows in tables.items():
        width=max(map(len,rows));height=len(rows)
        if title not in props:
            while nextid in used:nextid+=1
            p={'sheetId':nextid,'title':title,'gridProperties':{'rowCount':height+10,'columnCount':width,'frozenRowCount':1}}
            requests.append({'addSheet':{'properties':p}});props[title]=p;used.add(nextid)
        else:
            p=props[title];grid=p.get('gridProperties',{})
            requests.append({'updateSheetProperties':{'properties':{'sheetId':p['sheetId'],'gridProperties':{'rowCount':max(height+10,grid.get('rowCount',0)),'columnCount':max(width,grid.get('columnCount',0))}},'fields':'gridProperties.rowCount,gridProperties.columnCount'}})
        grid=p.get('gridProperties',{});endrow=max(height,grid.get('rowCount',height));endcol=max(width,grid.get('columnCount',width))
        # One atomic batch replaces generated cells, including stale trailing rows.
        requests.append({'updateCells':{'range':{'sheetId':p['sheetId'],'startRowIndex':0,'endRowIndex':endrow,'startColumnIndex':0,'endColumnIndex':endcol},'rows':[{'values':[{'userEnteredValue':{'stringValue':text(v)}} for v in r]} for r in rows],'fields':'userEnteredValue'}})
    api(session,'POST',':batchUpdate',json={'requests':requests})
    # Verify row counts and chosen source versions without logging customer values.
    for title,rows in tables.items():
        addr=urllib.parse.quote("'"+title+"'!A1:AZ"+str(len(rows)),safe='')
        got=api(session,'GET','/values/'+addr).get('values',[])
        if len(got)!=len(rows):raise RuntimeError('READBACK_ROW_COUNT_MISMATCH')
        if not snapshot_readback_equal(rows,got):
            # Never log original cells, row identifiers or customer values.
            raise RuntimeError('READBACK_CONTENT_MISMATCH')
    print('FEISHU_LATEST_SYNC_PASS sources='+str(len(snapshots))+' rows='+str(sum(len(x['rows']) for x in snapshots.values())))
    for fmt,s in snapshots.items(): print('SOURCE',fmt,'DATE',s['source_date'],'ROWS',len(s['rows']),'SCHEMA',s['schema'])
    return snapshots

def main():
    from project_status_sync import google
    return publish(google(),collect())
if __name__=='__main__':
    try:main()
    except Exception as exc:
        print('FEISHU_LATEST_SYNC_FAILED '+type(exc).__name__);raise SystemExit(1)
