# CSS project tabs from the mail ledger

The server program that wrote `CSS Project Dashboard` and `CSS Project Timeline`
stopped on 2026-10-29. The Feishu Project Progress Board is built from the Dashboard
rows, and Notion reads that board, so projects quoted after October never appeared.

`project_dashboard_ledger.py` (workflow `css-project-dashboard-ledger.yml`, run by the
repository scheduler every 3 hours, 20 minutes before `feishu-sources-unified`) rebuilds
those rows from the CSS system notices (`@novogene-amea.com`) in the Canonical Mail Ledger.

| What | Rule (learned from the server's 4,829 timeline rows) |
|---|---|
| Stage | subject phrase → `STAGE_RULES`; order/progress % identical to the server |
| Current stage | highest stage reached (the server's rule for 402 of 404 rows) |
| Action required | phrase rule or a `❗️Action Required` subject; latest notice decides |
| Institution / customer | the subject piece holding the AMEA: `Korea-<institution>-…-<customer>-AMEA…` |
| Description | that piece without the AMEA |
| Service | keywords in the description, else `Other` |
| Sample counts | not in subjects: left blank (no reader uses them) |

Ownership and safety
- Server rows keep their identity and sample columns; stage columns only move forward,
  and only when a newer notice exists.
- Rows and updates written here carry `ledger:<canonical_key>` in `uid` / `latest_uid`.
- New rows only for projects the server never saw (first notice after its last timeline
  notice, or an AMEA from its newest month on).
- If a non-ledger row was written in the last 72 hours (the server is back), nothing is written.
- Logs hold counts only.
