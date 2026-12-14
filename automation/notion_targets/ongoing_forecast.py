"""Match the configured KR Monthly Forecast view to owner projects. Read-only."""
from collections import defaultdict
import json
import re
from urllib.parse import urlencode

from ongoing_plan import _cell
from contract_po_tracker import AMEA, H_PROJECT
from project_data_checks import AMEA_RE
from two_sheets_readonly import request

VIEW_LINK = re.compile(
    r"https://ocnz4cb25scn\.jp\.feishu\.cn/sheets/([a-zA-Z0-9]+)"
    r"\?table=(tbl[a-zA-Z0-9]+)&view=(vew[a-zA-Z0-9]+)"
)


def view_rows(token, url):
    match = VIEW_LINK.fullmatch(url.strip())
    if not match:
        raise ValueError("Invalid forecast link")
    book, table, view = match.groups()
    # A Sheets URL identifies the containing workbook. Each embedded Base has
    # its own app token. Resolve only the table in the configured view link.
    meta = request(f"/open-apis/sheets/v2/spreadsheets/{book}/metainfo", token=token)
    apps = []
    for sheet in meta["sheets"]:
        block = sheet.get("blockInfo") or {}
        app, _, table_id = block.get("blockToken", "").rpartition("_")
        if (block.get("blockType") == "BITABLE_BLOCK" and table_id == table
                and re.fullmatch(r"[A-Za-z0-9]+", app)):
            apps.append(app)
    if len(apps) != 1:
        raise ValueError("Missing or ambiguous embedded forecast table")
    path = f"/open-apis/bitable/v1/apps/{apps[0]}/tables/{table}/records"
    query = {"view_id": view, "page_size": 500,
             "field_names": json.dumps(["Sales", "Contract No.", "Project Name"])}
    seen = set()
    while True:
        data = request(path + "?" + urlencode(query), token=token)
        for item in data.get("items") or []:
            yield item["fields"]
        if not data["has_more"]:
            break
        cursor = data.get("page_token")
        if not cursor or cursor in seen:
            raise ValueError("Invalid forecast cursor")
        seen.add(cursor)
        query["page_token"] = cursor


def forecast_keys(rows, sif_rows, projects):
    """Accept a single AMEA or an unambiguous exact contract join; reject conflicts."""
    contracts = defaultdict(set)
    for row in sif_rows:
        number = _cell(row, "Contract No").upper()
        key = _cell(row, "AMEA")
        if H_PROJECT.fullmatch(number):
            valid = AMEA_RE.fullmatch(key) and _cell(row, "Source Key") == "PROJECT:" + key
            contracts[number].add(key if valid else None)

    found = set()
    total = owned = ambiguous = 0
    for row in rows:
        total += 1
        if _cell(row, "Sales").casefold() != "taehoon kim":
            continue
        owned += 1
        name = _cell(row, "Project Name")
        number = _cell(row, "Contract No.").upper()
        ids = {key.upper() for key in AMEA.findall(name + " " + number)}
        ids.update(contracts.get(number, ()))
        if len(ids) != 1 or None in ids:
            ambiguous += 1
            continue
        key = ids.pop()
        if key in projects:
            found.add(key)
    print(f"ONGOING_FORECAST rows={total} sales_match={owned} unresolved={ambiguous} matched={len(found)}")
    return found


def error_code(exc):
    # The Sheets and Base APIs use different numeric error namespaces.
    if re.fullmatch(r"(?:HTTP_STATUS_\d{3}_)?FEISHU_CODE_(?:\d+|UNKNOWN|UNPARSEABLE)", str(exc)):
        return str(exc)
    return type(exc).__name__


def read_forecast(token, url, sif_rows, projects):
    # An unavailable view cannot authorize a partial page of matches or clear a check.
    try:
        return forecast_keys(view_rows(token, url), sif_rows, projects)
    except (KeyError, ValueError, RuntimeError, OSError) as exc:
        print(f"ONGOING_FORECAST_UNAVAILABLE error={error_code(exc)}")
    return set()
