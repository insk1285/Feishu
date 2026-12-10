# Feishu

Feishu (Lark) Base and CSS sales automation for the Novogene sales and project
dashboards: Feishu, CSS mail (QQ), SFDC, leads, quotes, payments and the
repository scheduler. Copied from kimtk94/Codex at commit ffdc524; Kalman, NBA
and the Codex repository-governance workflows stay there.

Do not add pricing, customer data or internal manuals to this public repository.

## Cutover from kimtk94/Codex

The scheduler here dispatches nothing until the repository variable
`SCHEDULER_ENABLED` is `true`, so the two repositories never write to the same
Feishu tables at once. To switch over:

1. In kimtk94/Codex, disable the **Repository Scheduler** and
   **CSS QQ Inbox/Sent Intake Only** workflows (Actions, workflow, `...`, Disable).
2. Here, create the `TaehoonServer` environment and add the secrets and
   variables the workflows read (see below).
3. Set the repository variable `SCHEDULER_ENABLED=true` and run
   **Repository Scheduler** once by hand; it re-arms itself every 20 minutes.

Secrets: `FEISHU_APP_ID`, `FEISHU_APP_SECRET`, `FEISHU_BASE_APP_TOKEN`,
`CKD_DRIVE_SA_JSON`, `GCP_SA_KEY`, `GCP_SERVICE_ACCOUNT_JSON`,
`CSS_QQ_MAIL_ADDRESS`, `CSS_QQ_MAIL_AUTH_CODE`, `CSS_SFDC_SMOKE_OPPO_ID`,
`CSS_SFDC_SMOKE_QUOTE_ID`, `JIIN_CRM_APP_PASSWORD`, `JIIN_CRM_OAUTH_ACCESS_TOKEN`,
`QQ_REPLAY_PRIVATE_JOURNAL_READ_TOKEN`, `QQ_REPLAY_PRIVATE_JOURNAL_REPO`,
`VERCEL_TOKEN`.

Variables: `FEISHU_SALES_BASE_APP_TOKEN`, `CSS_SHEET_ID`,
`FEISHU_SFDC_BRIDGE_ENABLED`, `JIIN_CRM_AUTH_METHOD`, `JIIN_CRM_IMAP_HOST`,
`JIIN_CRM_IMAP_PORT`, `JIIN_CRM_READY`, `QQ_REPLAY_REVIEW_SHEET_ID`,
`SCHEDULER_ENABLED`.

Still tied to kimtk94: the Vercel project for `masteros/web` and
`apps/css-sales-workspace`, and the private QQ journal repository
`kimtk94/qq-private-invoice-receipts`.

Some copied tests need `google-auth` or files that stayed in kimtk94/Codex, so a
bare local `unittest discover` reports those as errors; each workflow installs
and runs its own tests.
