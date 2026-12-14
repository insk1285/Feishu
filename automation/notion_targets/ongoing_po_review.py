"""Private, on-demand samples of original CRM notifications for classification."""
from collections import defaultdict
import re

import notion_store as N

TITLE = "PO Mail Review · Jiin"
KINDS = (("new_order", "신규 PO 기록"), ("other_event", "같은 프로젝트의 PO 안내"),
         ("payment_reminder", "결제 리마인더"))


def excerpt(text, common):
    """Retain only repeated template wording; omit links, identifiers and numbers."""
    text = re.sub(r"(?:https?://|www\.)\S+|\S+@\S+|[\w.-]*\d[\w.-]*", "…", text, flags=re.I)
    text = re.sub(r"[\w-]+", lambda m: m[0] if m[0].casefold() in common else "…", text)
    return re.sub(r"(?:…[\s.,:_/-]*){2,}", "… ", text).strip()[:350]


def review_blocks(samples):
    by_type = defaultdict(dict)
    coverage = defaultdict(set)
    for key, category, when, subject, body in sorted(samples, key=lambda item: item[2]):
        by_type[category][key] = (when, subject, body)
        coverage[key].add(category)
    blocks = []

    def add(kind, text):
        blocks.append({"object": "block", "type": kind, kind: {"rich_text": N._rt(text)}})

    add("paragraph", "Jiin이 CRM에서 받은 시스템 알림입니다. PO 업로드 시 발송되는 유형을 골라 주세요. "
        "시간은 한국 기준이며 … 표시는 고객명·번호 등 생략한 부분입니다.")
    for letter, (category, label) in zip("ABC", KINDS):
        group = by_type[category]
        if len(group) < 3:
            continue
        seen = defaultdict(set)
        for key, (_, subject, body) in group.items():
            for word in re.findall(r"[\w-]+", (subject + " " + body).casefold()):
                seen[word].add(key)
        common = {word for word, keys in seen.items() if len(keys) >= max(3, len(group) * 0.8)}
        chosen = max(group, key=lambda key: (len(coverage[key]), key))
        when, subject, body = group[chosen]
        add("heading_2", f"{letter}  {label} · {len(group)}개 프로젝트")
        add("paragraph", when.strftime("%Y-%m-%d %H:%M KST"))
        add("paragraph", "제목  " + excerpt(subject, common))
        add("quote", excerpt(body, common) or "본문 생략")
    if len(blocks) == 1:
        raise N.StoreError("No eligible groups")
    return blocks


def publish(notion, samples):
    """Create once below the private tracker parent. Never log page or mail data."""
    parent = notion._req("GET", f"/pages/{notion.parent}")
    if parent.get("public_url") or parent.get("archived") or parent.get("in_trash"):
        raise N.StoreError("Unexpected parent")
    pages = [item["id"] for item in notion.pages(f"/blocks/{notion.parent}/children")
             if item.get("type") == "child_page" and item["child_page"]["title"] == TITLE]
    if len(pages) > 1:
        raise N.StoreError("Duplicate review page")
    blocks = review_blocks(samples)
    if not pages:
        page = notion._req("POST", "/pages", {
            "parent": {"page_id": notion.parent}, "properties": {"title": {"title": N._rt(TITLE)}},
            "children": blocks,
        })
        pages.append(page["id"])
    result = notion._req("GET", f"/pages/{pages[0]}")
    actual = list(notion.pages(f"/blocks/{pages[0]}/children"))
    if result.get("public_url") or len(actual) < len(blocks):
        raise N.StoreError("Review readback failed")
    print("ONGOING_PO_REVIEW private=1 examples=" + str((len(blocks) - 1) // 4))
