#!/usr/bin/env python3
"""Mirror the Feishu Project Progress Board into the Notion 프로젝트 Projects database.

One Notion row per AMEA (board Source Key PROJECT:<AMEA>), matched by the AMEA column.
Feishu is read only. Notion rows that already exist keep any column this script does
not own (결과 요약, 링크, 날짜, 근거 links); only the board columns below are rewritten,
and only when they changed. Rows that disappear from the board are left as they are.
No finance/payment fields are copied. No candidate link is inferred from names
(PROJECT_DATA_CONTRACT: names alone are not identity).

Logs aggregate counts only.
Env: FEISHU_APP_ID, FEISHU_APP_SECRET, NOTION_TOKEN, NOTION_PARENT_PAGE
Args: --dry-run
"""
import hashlib
import os
import re
import sys
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "feishu"))
import notion_store as N  # noqa: E402

from ongoing_plan import sif_approved, COVERAGE, CURRENT

OWNED = ("SIF Approved", "프로젝트명", "AMEA", "기관", "고객", "서비스", "서비스 상세", "진행 단계", "진행률")

_LCMS = re.compile(r"lc-?ms|metabol|proteom|lipid|mass\s*spec|\bms/ms\b|untarget|targeted\s*ms|dia\b|tmt", re.I)
_NGS = re.compile(r"seq|wgs|wes|exome|genom|transcript|rna|dna|16s|18s|\bits\b|amplicon|single[\s-]*cell|10x|"
                  r"spatial|methyl|chip|atac|hi-?c|pacbio|nanopore|hifi|panel|library|metagenom|resequenc", re.I)


def services_of(text):
    t = text or ""
    out = []
    if "olink" in t.lower():
        out.append("Olink")
    if _NGS.search(t):
        out.append("NGS")
    if _LCMS.search(t):
        out.append("LC-MS")
    return out or (["기타"] if t.strip() else [])


def amea_of(fields):
    key = N.text_of(fields.get("Source Key")).strip()
    if key.startswith("PROJECT:"):
        return key[len("PROJECT:"):].strip()
    return N.text_of(fields.get("AMEA")).strip()


def to_project(fields):
    """Board record fields → Notion 프로젝트 fields (owned columns only), or None."""
    amea = amea_of(fields)
    if not amea:
        return None
    name = N.text_of(fields.get("Project")).strip()
    detail = N.text_of(fields.get("Service")).strip()
    prog = fields.get("Progress %")
    try:
        prog = None if prog in (None, "") else round(float(N.text_of(prog) if not isinstance(prog, (int, float)) else prog), 1)
    except ValueError:
        prog = None
    return {
        "SIF Approved": (N.text_of(fields.get(COVERAGE)).strip() == CURRENT
                         and N.text_of(fields.get("PM Data Check")).strip() != "CONFLICT"
                         and sif_approved(fields, N.text_of(fields.get("Workflow Lane")).strip())),
        "프로젝트명": f"{amea} {name}".strip(), "AMEA": amea,
        "기관": N.text_of(fields.get("Institution")).strip(), "고객": N.text_of(fields.get("Customer")).strip(),
        "서비스": services_of(detail + " " + name), "서비스 상세": detail,
        "진행 단계": N.text_of(fields.get("Current Stage")).strip(), "진행률": prog,
    }


def _same(a, b):
    if isinstance(a, list) or isinstance(b, list):
        return sorted(a or []) == sorted(b or [])
    if isinstance(a, float) or isinstance(b, float):
        return a is not None and b is not None and abs(float(a) - float(b)) < 0.05
    return (a or "") == (b or "")


def plan(board_rows, notion_rows):
    """→ (creates [fields], updates [(record_id, fields)], stats)."""
    by_amea = {}
    for r in notion_rows:
        a = N.text_of((r.get("fields") or {}).get("AMEA")).strip()
        if a:
            by_amea.setdefault(a, r)
    want, stats = {}, {"board": 0, "no_key": 0, "duplicate": 0}
    for f in board_rows:
        stats["board"] += 1
        p = to_project(f)
        if not p:
            stats["no_key"] += 1
        elif p["AMEA"] in want:
            stats["duplicate"] += 1
        else:
            want[p["AMEA"]] = p
    now = N.ms(datetime.now())
    creates, updates = [], []
    for amea, p in want.items():
        old = by_amea.get(amea)
        if not old:
            creates.append(p | {"Feishu 갱신 시각": now})
            continue
        of = old.get("fields") or {}
        diff = {k: v for k, v in p.items() if not _same(of.get(k), v)}
        if "서비스" in diff:  # 사람이 붙인 서비스 태그는 지우지 않음
            diff["서비스"] = list(dict.fromkeys((of.get("서비스") or []) + p["서비스"]))
            if _same(of.get("서비스"), diff["서비스"]):
                diff.pop("서비스")
        if diff:
            updates.append((old["record_id"], diff | {"Feishu 갱신 시각": now}))
    stats.update(create=len(creates), update=len(updates), unchanged=len(want) - len(creates) - len(updates))
    return creates, updates, stats


def feishu_token():
    from base_readonly_probe import request, require
    from sales_home_links import extract_token
    return extract_token(request("POST", "/open-apis/auth/v3/tenant_access_token/internal",
                                 body={"app_id": require("FEISHU_APP_ID"), "app_secret": require("FEISHU_APP_SECRET")}))


def read_board(token=None):
    from base_readonly_probe import request
    from sales_home_links import API, PROJECT_BOARD
    token = token or feishu_token()
    rows, cursor = [], ""
    for _ in range(200):
        q = {"page_size": 500} | ({"page_token": cursor} if cursor else {})
        for attempt in range(3):
            try:
                j = request("GET", f"{API}/tables/{PROJECT_BOARD}/records?" + urllib.parse.urlencode(q), token=token)
                break
            except RuntimeError:
                if attempt == 2:
                    raise
                time.sleep(2 ** attempt)
        if j.get("code") != 0:
            raise RuntimeError(f"FEISHU_READ_CODE_{j.get('code')}")
        data = j.get("data") or {}
        rows += [it.get("fields") or {} for it in data.get("items") or []]
        if not data.get("has_more"):
            return rows
        new = data.get("page_token")
        if not new or new == cursor:
            raise RuntimeError("FEISHU_BAD_PAGE_CURSOR")
        cursor = new
    raise RuntimeError("FEISHU_MAX_PAGES")


def dashboard(n):
    def matches(pid):
        return hashlib.sha256(N.norm_id(pid).encode()).hexdigest() == "4323daa8e29f10e14c9776bd466dcd3cf9bc39ef187228f653f6c516d3c13441"

    page = n.parent
    if not matches(page):
        result = n._req("POST", "/search", {"query": "Customer Target",
                        "filter": {"property": "object", "value": "page"}})
        page = next((p["id"] for p in result["results"] if matches(p["id"])), None)
        if not page:
            print("CUSTOMER_TARGET page_unavailable=1")
            return
    meta = n._req("GET", "/pages/" + page)
    if meta.get("public_url") or meta.get("archived") or meta.get("in_trash"):
        raise N.StoreError("dashboard unavailable")
    links = {}
    for table, label in ((N.T_CAND, "최초 문의"), (N.T_PROJ, "SIF Approved")):
        db = n.tid(table)
        views = [n._req("GET", "/views/" + vid, version=N.VIEWS_VERSION) for vid in n._views(db)]
        found = [v for v in views if v.get("name") == label and v.get("filter")]
        if len(found) != 1:
            raise N.StoreError("target view missing or ambiguous")
        links[label] = "https://www.notion.so/" + N.norm_id(db) + "?v=" + N.norm_id(found[0]["id"])
    path = f"/blocks/{page}/children"

    def existing():
        urls, cur = set(), None
        while True:
            data = n._req("GET", path, page_size=100, start_cursor=cur)
            for b in data["results"]:
                for t in b.get("paragraph", {}).get("rich_text", []):
                    urls.add(t.get("href") or ((t.get("text") or {}).get("link") or {}).get("url"))
            if not data.get("has_more"):
                return urls
            cur = data["next_cursor"]

    have = existing()
    parts = []
    for name, url in links.items():
        if url not in have:
            if parts:
                parts += N._rt("    ·    ")
            parts.append({"type": "text", "text": {"content": name, "link": {"url": url}}})
    if parts:
        n._req("PATCH", path, {"children": [{"object": "block", "type": "paragraph",
                "paragraph": {"rich_text": parts}}]})
        have = existing()
    if not set(links.values()) <= have:
        raise N.StoreError("shortcut verification failed")
    print(f"CUSTOMER_TARGET parent_match={int(page == n.parent)} page_verified=1 links_verified=2")


def main(argv):
    dry = "--dry-run" in argv
    need = ("FEISHU_APP_ID", "FEISHU_APP_SECRET", "NOTION_TOKEN", "NOTION_PARENT_PAGE")
    if any(not os.environ.get(k, "").strip() for k in need):
        print("FEISHU_PROJECTS_SKIPPED missing=" + ",".join(k for k in need if not os.environ.get(k, "").strip()))
        return 0
    notion = N.Notion(os.environ["NOTION_TOKEN"], os.environ["NOTION_PARENT_PAGE"])
    notion.setup(log=lambda *_: None)
    board = read_board()
    creates, updates, st = plan(board, notion.records(N.T_PROJ))
    if not dry:
        notion.create(N.T_PROJ, creates)
        notion.update(N.T_PROJ, updates)
        approved = {amea_of(f) for f in board if amea_of(f) and to_project(f)["SIF Approved"]}
        actual = {r["fields"].get("AMEA") for r in notion.records(N.T_PROJ) if r["fields"].get("SIF Approved")}
        if approved != actual:
            raise N.StoreError("approval mismatch")
        print(f"PROJECT_APPROVAL_VERIFIED rows={len(actual)}")
        dashboard(notion)
    print(("FEISHU_PROJECTS_DRY_RUN " if dry else "FEISHU_PROJECTS_PASS ")
          + " ".join(f"{k}={v}" for k, v in st.items()))
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    try:
        raise SystemExit(main(sys.argv[1:]))
    except N.StoreError as e:
        print(f"FEISHU_PROJECTS_FAILED {e}")
        raise SystemExit(1)
    except Exception as e:  # Feishu 오류: 경로·값 없이 종류만
        print(f"FEISHU_PROJECTS_FAILED {type(e).__name__} {str(e)[:60] if str(e).isupper() or str(e).startswith(('FEISHU_', 'AUTH_', 'Missing')) else ''}")
        raise SystemExit(1)
