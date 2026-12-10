# CSS Vercel deployment policy — manual only

All Git-triggered Production and Preview deployments are disabled by
`git.deploymentEnabled: false` in `apps/css-sales-workspace/vercel.json`.
This supersedes the previous branch allowlist. The user requested a
manual-only release policy on 2026-12-06.

- No automatic Git deployment on any branch.
- Manual releases require the existing explicit approval and exact SHA checks.
- Existing Production domains, data, credentials and access protection remain unchanged.
- Offline configuration tests are not proof of live Vercel event suppression.
- GitHub Actions validation is separate from deployment; no automatic release is authorized.
