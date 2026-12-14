"""Private, on-demand list of mail subject templates for active On-going projects.

Used to learn which owner-inbox mails carry milestones (e.g. sample pickup). Writes one
private Notion page under the tracker parent; logs counts only. Project numbers, other
numbers and addresses are masked; calendar dates are kept so the date position is visible.
"""
from collections import Counter, defaultdict
import re

import notion_store as N
import contract_po_tracker as po

TITLE = "On-going Mail Review"
DATE = re.compile(r"\b\d{4}[-./]\d{1,2}[-./]\d{1,2}\b|\b\d{1,2}[/.]\d{1,2}\b")


def mask(subject):
    keep = {}

    def hold(m):  # private-use placeholder without digits, so the number mask skips it
        token = chr(0xE000 + len(keep))
        keep[token] = m[0]
        return token

    text = DATE.sub(hold, subject)
    text = re.sub(r"\S+@\S+", "<mail>", text)
    text = po.AMEA.sub("<AMEA>", text)
    text = re.sub(r"[A-Za-z]*\d[\w-]*", "#", text)
    for k, v in keep.items():
        text = text.replace(k, v)
    return " ".join(text.split())[:300]


def template(subject):
    text = re.sub(r"^(?:(?:re|fw|fwd|회신|전달)\s*[:：]\s*)+", "", mask(subject), flags=re.I)
    return DATE.sub("<date>", text).casefold()


def collect(rows, projects):
    groups, example, keys = Counter(), {}, defaultdict(set)
    for row in rows:
        subject = str(row.get("Subject") or "")
        key = po.unique_project(subject)
        if key not in projects:
            continue
        t = (str(row.get("Direction") or ""), template(subject))
        groups[t] += 1
        keys[t].add(key)
        example.setdefault(t, mask(subject))
    return [(t, n, len(keys[t]), example[t]) for t, n in groups.most_common()]


def publish(notion, items, limit=150):
    parent = notion._req("GET", f"/pages/{notion.parent}")
    if parent.get("public_url") or parent.get("archived") or parent.get("in_trash"):
        raise N.StoreError("Unexpected parent")
    old = [b["id"] for b in notion.pages(f"/blocks/{notion.parent}/children")
           if b.get("type") == "child_page" and b["child_page"]["title"] == TITLE]
    for page in old:  # rebuilt on each request
        notion._req("PATCH", f"/pages/{page}", {"in_trash": True})
    blocks = [{"object": "block", "type": "paragraph", "paragraph": {"rich_text": N._rt(
        "진행 중 프로젝트(AMEA)가 제목에 있는 본인 메일함 메일의 제목 유형입니다. "
        "방향 · 메일 수 · 프로젝트 수 · 예시 제목 순이며, 번호와 주소는 가렸고 날짜는 남겼습니다.")}}]
    for (direction, _), n, k, sample in items[:limit]:
        blocks.append({"object": "block", "type": "bulleted_list_item", "bulleted_list_item": {
            "rich_text": N._rt(f"{direction or '-'} · {n}통 · {k}건 · {sample}")}})
    page = notion._req("POST", "/pages", {"parent": {"page_id": notion.parent},
                                          "properties": {"title": {"title": N._rt(TITLE)}}, "children": blocks[:100]})
    for i in range(100, len(blocks), 100):
        notion._req("PATCH", f"/blocks/{page['id']}/children", {"children": blocks[i:i + 100]})
    if notion._req("GET", f"/pages/{page['id']}").get("public_url"):
        raise N.StoreError("Review page is public")
    print(f"ONGOING_MAIL_REVIEW templates={len(items)} shown={min(len(items), limit)}")
