"""Daily to-do page in Notion ('오늘 할 일'), rebuilt from the Notion tables. Logs counts only.

Reads 후보 Candidates and 1. On-going Projects (both kept current by the other syncs) and
rewrites one private child page under the parent page. Nothing is sent anywhere else.

    python3 daily_digest.py            # rewrite the page
    python3 daily_digest.py --dry-run  # print section counts only
"""
import datetime as dt
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from notion_store import T_CAND, Notion, StoreError, _iso_to_ms, _rt  # noqa: E402

TITLE = "오늘 할 일"
ONGOING = "1. On-going Projects"
KST = dt.timezone(dt.timedelta(hours=9))
LIMIT = 15              # rows shown per section
STALE_DAYS = 180        # Priority A contacted longer ago than this
PO_DAYS = 7             # PO received within this many days
DAY_MS = 86_400_000


def _ms(v):
    if isinstance(v, (int, float)):
        return int(v)
    return _iso_to_ms(v) if v else None


def _days(now_ms, v):
    v = _ms(v)
    return (now_ms - v) // DAY_MS if v else None


def _who(f):
    name, org = str(f.get("이름") or "").strip(), str(f.get("기관") or "").strip()
    return " · ".join(x for x in (name or str(f.get("이메일") or ""), org) if x)


def build(cands, ongoing, now):
    """→ [(section title, explanation, [(page id, text)], total)]. Pure; no network."""
    now_ms = int(now.timestamp() * 1000)
    live = [r for r in cands if (r["fields"].get("상태") or "") != "제외" and not r["fields"].get("수신거부")]

    def line(r, extra):
        return r["record_id"], f"{_who(r['fields'])} — {extra}"

    actionable = [r for r in live if not r["fields"].get("답장 스킵")]
    reply = sorted((r for r in actionable if r["fields"].get("메일 상태") == "답장 필요"),
                   key=lambda r: -(_ms(r["fields"].get("마지막 수신")) or 0))
    customers = [r for r in reply if r["fields"].get("상태") == "고객"]
    others = [r for r in reply if r["fields"].get("상태") != "고객"]
    shown = {r["record_id"] for r in reply}
    waiting = sorted((r for r in actionable if (r["fields"].get("미회신 건수") or 0) > 0 and r["record_id"] not in shown),
                     key=lambda r: (r["fields"].get("미회신 최근 대기(일)") is None,
                                    r["fields"].get("미회신 최근 대기(일)") or 0))
    stale = sorted((r for r in live if r["fields"].get("우선순위") in ("A+", "A")
                    and (_days(now_ms, r["fields"].get("마지막 발송")) or 0) > STALE_DAYS),
                   key=lambda r: _ms(r["fields"].get("마지막 발송")) or 0)
    po = sorted((r for r in ongoing if (d := _days(now_ms, r["fields"].get("PO received"))) is not None
                 and 0 <= d <= PO_DAYS), key=lambda r: -(_ms(r["fields"].get("PO received")) or 0))

    def recv(r):
        d = _days(now_ms, r["fields"].get("마지막 수신"))
        return f"마지막 수신 {d}일 전" if d is not None else "수신일 모름"

    def po_line(r):
        f = r["fields"]
        day = dt.datetime.fromtimestamp(_ms(f["PO received"]) / 1000, KST).date().isoformat()
        text = " · ".join(str(x) for x in (f.get("AMEA No."), f.get("프로젝트명"), f.get("고객명")) if x)
        return r["record_id"], f"{text} — PO received {day}"

    sections = [
        ("고객 · 답장 필요", "고객이 마지막으로 보낸 메일에 아직 답하지 않았습니다.",
         [line(r, recv(r)) for r in customers]),
        ("답장 필요", "후보가 마지막으로 보낸 메일에 아직 답하지 않았습니다.", [line(r, recv(r)) for r in others]),
        ("미회신 메일", "Unanswered Emails Auto에 남아 있는 메일입니다.",
         [line(r, f"최근 미회신 {r['fields'].get('미회신 최근 대기(일)')}일 전: {r['fields'].get('미회신 최근 제목') or ''}") for r in waiting]),
        (f"Priority A · 연락 {STALE_DAYS}일 넘음", "다시 연락할 때가 된 주요 후보입니다.",
         [line(r, f"마지막 발송 {_days(now_ms, r['fields'].get('마지막 발송'))}일 전") for r in stale]),
        (f"최근 {PO_DAYS}일 PO", "On-going Projects에 새로 PO가 들어온 프로젝트입니다.", [po_line(r) for r in po]),
    ]
    return [(t, why, rows[:LIMIT], len(rows)) for t, why, rows in sections]


def blocks(sections, now):
    def para(parts, color="default"):
        return {"object": "block", "type": "paragraph", "paragraph": {"rich_text": parts, "color": color}}

    out = [para(_rt(f"{now.astimezone(KST):%Y-%m-%d %H:%M} KST 기준 · 매일 아침 자동으로 다시 씁니다. "
                    "이 페이지에 적은 내용은 다음 실행 때 지워집니다."), "gray")]
    for title, why, rows, total in sections:
        out.append({"object": "block", "type": "heading_2",
                    "heading_2": {"rich_text": _rt(f"{title} ({total})")}})
        out.append(para(_rt(why), "gray"))
        if not rows:
            out.append(para(_rt("없음")))
        for pid, text in rows:
            out.append({"object": "block", "type": "bulleted_list_item", "bulleted_list_item": {"rich_text": [
                {"type": "mention", "mention": {"page": {"id": pid}}},
                {"type": "text", "text": {"content": " " + text[:1900]}}]}})
        if total > len(rows):
            out.append(para(_rt(f"외 {total - len(rows)}건은 Notion 보기에서 확인하세요."), "gray"))
    return out


def _children(n, block_id):
    out, cur = [], None
    while True:
        j = n._req("GET", f"/blocks/{block_id}/children", page_size=100, start_cursor=cur)
        out += j.get("results", [])
        if not j.get("has_more"):
            return out
        cur = j.get("next_cursor")


def publish(n, content):
    """Create the page once, then replace its blocks. The page stays private under the parent."""
    pages = [b["id"] for b in _children(n, n.parent)
             if b.get("type") == "child_page" and b["child_page"]["title"] == TITLE]
    if len(pages) > 1:
        raise StoreError("Duplicate digest page")
    if pages:
        page = pages[0]
        if n._req("GET", f"/pages/{page}").get("public_url"):
            raise StoreError("Digest page is public")
        for b in _children(n, page):
            n._req("DELETE", f"/blocks/{b['id']}")
    else:
        page = n._req("POST", "/pages", {"parent": {"page_id": n.parent}, "icon": {"type": "emoji", "emoji": "📋"},
                                         "properties": {"title": {"title": _rt(TITLE)}}})["id"]
    for i in range(0, len(content), 100):
        n._req("PATCH", f"/blocks/{page}/children", {"children": content[i:i + 100]})
    return page


def main(argv):
    if not (os.environ.get("NOTION_TOKEN") and os.environ.get("NOTION_PARENT_PAGE")):
        print("DAILY_DIGEST_SKIPPED reason=NOTION_TOKEN/NOTION_PARENT_PAGE not configured")
        return 0
    n = Notion(os.environ["NOTION_TOKEN"], os.environ["NOTION_PARENT_PAGE"])
    now = dt.datetime.now(dt.timezone.utc)
    ongoing = n.records(ONGOING) if ONGOING in n.tables() else []
    sections = build(n.records(T_CAND), ongoing, now)
    counts = " ".join(f"s{i + 1}={total}" for i, (_, _, _, total) in enumerate(sections))
    if "--dry-run" in argv:
        print("DAILY_DIGEST_DRY_RUN " + counts)
        return 0
    content = blocks(sections, now)
    publish(n, content)
    print(f"DAILY_DIGEST_PASS blocks={len(content)} " + counts)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except StoreError as e:
        print("DAILY_DIGEST_FAILED " + str(e).split(" — ")[0][:300], file=sys.stderr)
        sys.exit(1)
