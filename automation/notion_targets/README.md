# Notion Target mail status

Keeps a Notion candidate/Target list up to date with the QQ (Tencent Exmail) mail history that
`automation/css_mail` already collects. No new mail credentials: it reads the private Google Sheet
written by `css-mail-readonly.yml`.

```
QQ Exmail ──css-mail-readonly.yml──▶ Sheet: Canonical Mail Ledger, Unanswered Emails Auto
                                              │ (read only)
                     notion-target-mail-status.yml (after each successful mail sync)
                                              ▼
                      Notion: 후보 Candidates ← 근거 Evidence → 프로젝트 Projects
```

## Notion databases (created automatically under one parent page)

- **후보 Candidates**: one row per email address or `@domain`.
  - Edited by people (or `push_candidates.py`): 서비스 (Olink / NGS / LC-MS / 기타), 상태 (후보 → Target → 연락함 → 회신함 → 고객 / 제외), 이름, 기관, 담당자, 메모, 수신거부.
  - Written by the workflow: 메일 상태 (보낸 적 없음 / 보낸 적 있음 / 답장 필요), 보낸·받은 횟수, 마지막 발송·수신, 미회신 건수, 미회신 최장 대기(일), 미회신 최근 제목, 메일 갱신 시각.
- **근거 Evidence**: why someone is a candidate (paper, project result, …), related to the candidate and the project.
- **프로젝트 Projects**: the project results the candidates were found from.

## How the workflow decides

- **보낸 적 있음**: any OUTBOUND ledger mail with the target in To/Cc (legacy history included, de-duplicated by Message-ID). Mail from `NOTION_TARGET_DELEGATES` colleagues to external recipients also counts, as in `unanswered_auto.py`.
- **답장 필요**: the target's latest INBOUND mail is newer than our latest OUTBOUND mail.
- **미회신**: rows of the existing `Unanswered Emails Auto` tab (same exclusions), summarised per address/domain. If that tab cannot be read, these columns are left unchanged.
- **상태 step-up**: Target → 연락함 once mail was sent; Target/연락함 → 회신함 once they wrote after our first mail. Never downgrades; 후보 / 고객 / 제외 are not touched. Set `NOTION_TARGET_AUTO_STATE=false` to disable.
- Rows marked 제외 are skipped. Only changed rows are written.

## Setup

1. Create a Notion internal integration (https://www.notion.so/my-integrations) with read, update and insert content capabilities.
2. Create a parent page in Notion and add the integration under `⋯ → Connections`.
3. Add two secrets to the `TaehoonServer` environment: `NOTION_TOKEN` (integration secret) and `NOTION_PARENT_PAGE` (the page URL).
4. Run **Notion Target Mail Status** once from the Actions tab. The databases are created on the first run. Until the secrets exist, the job exits green with `NOTION_TARGET_STATUS_SKIPPED`.

## Adding candidates (local)

Candidate files hold personal contact data. Keep them **outside this public repository**.

```
python automation/notion_targets/push_candidates.py C:\work\olink.json --env C:\work\notion.env --dry-run
python automation/notion_targets/push_candidates.py C:\work\olink.json --env C:\work\notion.env
```

The same email merges into one row (services merged, evidence de-duplicated). New people start as 후보.

## Privacy and limits

- Logs and job summaries contain aggregate counts only.
- Coverage equals the ledger's coverage. A missing reply outside the collected window is not proof of no reply.
- Do not rename Notion properties or select options; adding properties and views is fine.

## Tests

`python -m unittest discover -s automation/notion_targets -p "test_*.py"`. Offline only: a fake Notion API and synthetic mail.
