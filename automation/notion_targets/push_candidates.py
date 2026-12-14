#!/usr/bin/env python3
"""Upload candidates (e.g. found by Claude from PubMed) into the Notion 후보 database.

Run LOCALLY. The candidate JSON holds personal contact data: keep it outside this
public repository (it is never committed; see README).

  python automation/notion_targets/push_candidates.py C:\\work\\olink.json --env C:\\work\\notion.env [--dry-run]

--env file lines: NOTION_TOKEN=...  NOTION_PARENT_PAGE=<page URL>   (or set them as environment variables)

Same email → one row: services are merged, empty name/org/country filled, evidence de-duplicated
by (candidate, link). New people start as 상태=후보.

JSON:
{"project": {"name": "Olink 고객 발굴 2026-12", "services": ["Olink"], "summary": "...", "link": "https://..."},
 "candidates": [{"email": "kim@univ.ac.kr", "name": "Kim", "org": "OO University", "country": "KR", "region": "경남", "verify": "검증 대기",
   "services": ["Olink"], "memo": "...",
   "evidence": [{"summary": "Olink Explore plasma cohort paper, corresponding author", "source_type": "논문",
                 "link": "https://pubmed.ncbi.nlm.nih.gov/12345678/", "date": "2026-10-01"}]}]}
"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from notion_store import Notion, StoreError  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def load_env(path):
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def main(argv):
    args, i = [], 0
    while i < len(argv):
        if argv[i] == "--env":
            load_env(argv[i + 1]); i += 2; continue
        if not argv[i].startswith("--"):
            args.append(argv[i])
        i += 1
    if not args:
        sys.exit(__doc__)
    payload = json.loads(Path(args[0]).read_text(encoding="utf-8"))
    cands = payload.get("candidates") or []
    print(f"후보 {len(cands)}명, 근거 {sum(len(c.get('evidence') or []) for c in cands)}건")
    if "--dry-run" in argv:
        for c in cands:
            print(f"  {c.get('email')}  {c.get('name', '')}  {c.get('services')}")
        return
    if not (os.environ.get("NOTION_TOKEN") and os.environ.get("NOTION_PARENT_PAGE")):
        sys.exit("NOTION_TOKEN / NOTION_PARENT_PAGE 가 필요합니다 (--env 파일 또는 환경변수).")
    notion = Notion(os.environ["NOTION_TOKEN"], os.environ["NOTION_PARENT_PAGE"])
    notion.setup(log=lambda *_: None)
    s = notion.upsert(payload)
    print(f"완료: 새 후보 {s['new']}, 기존과 합침 {s['merged']}, 근거 추가 {s['evidence']}, 건너뜀 {s['skipped']}")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except StoreError as e:
        sys.exit(f"실패: {e}")
