# DineBridge agent guide

## Goal and architecture

DineBridge is a multi-tenant restaurant platform. Guests scan a table QR to order, track service, play table games, pay, and receive a bill. Staff use role-based views for floor, kitchen, waiter, table and billing operations, menu management, team settings, and reports.

- **Backend** · Python 3.13–3.14, Django 5.2, Django REST Framework, and PostgreSQL 18 with SQL migrations in `db/migrations/`. Gunicorn and Uvicorn serve the ASGI app. Redis, the outbox worker, and event streams keep screens current.
- **Frontend** · React, TypeScript, and Vite in `frontend/`. The guest menu and staff portal share the API. WeasyPrint renders bill PDFs.
- **Integrations and tooling** · Razorpay checkout, reconciliation, and refunds. SMTP and WhatsApp Cloud API handle consent-based receipts. Docker Compose runs local services. pytest, Playwright Chromium, and GitHub Actions cover verification.

## Working conventions

- Make and test changes in the main `DineBridge` checkout. Check `git status` and the active branch before editing. Preserve existing local changes and untracked design notes.
- Review the relevant Phase 1–3 commits and tests when extending an established flow. Treat design documents as context and confirm requested scope against the current task.
- Prioritize functional fixes and verify them through the normal UI and API entry points. Reuse existing components and service boundaries. Keep changes focused and add regression tests for specific failures.
- Use descriptive feature or fix branch names without a `codex/` prefix. Keep related changes together, and merge dependent PRs in order after checks pass. Use agents only when requested and keep delegation limited when token cost matters.
- Keep updates short. Report what works, what was tested, what remains, and any input needed from the user.

## Status as of 2026-12-11

| Status | Work |
| --- | --- |
| Merged | Phase 1–4 PRs #1–#4 cover hardening, realtime operations, service flow, and billing foundation. |
| Merged | PR #6 completes detailed reports and table games, including Quiz Duel, report CSV exports, tax and invoice reconciliation, and report rollups. |
| Merged | PR #5 completes Razorpay checkout, merchant test payments, reconciliation and refunds, and staff and guest WhatsApp receipts. |
| Local only | The responsive portal fixes are uncommitted in the main checkout on `phase4-7-integration`. They cover report filters, Settings navigation, merchant payment layout, modal focus, and guest game controls. Review and preserve this diff before starting further work. |
| Pending | Verify genuine Razorpay Test Mode checkout and signed webhooks on a public HTTPS staging outlet. Raise a ₹1 test order and record its reference. Verify WhatsApp PDF delivery and its signed status callback using an approved template and an opted-in Meta test recipient. Configure credentials through the checkout settings or staging secret store. See [deployment instructions](docs/deployment.md#verify-the-merchant-sandbox). |

The merged feature baseline passed 946 backend tests and a ledger check covering 84 bills. The local UI pass ran 51 standard Chromium checks and checked the demo at widths from 320 to 1440 px. Payment and WhatsApp browser checks used simulated providers.

## Run and verify

- Follow the [README](README.md#local-database) to start Docker Compose, migrate PostgreSQL, provision the app and worker database roles, and start the API and worker. Run `npm ci` and `npm run dev` in `frontend/`. The usual staff URL is `http://127.0.0.1:5173/staff`.
- Set `REPORTS_ENABLED=1` and `GAMES_ENABLED=1` locally. Quiz Duel also requires the outlet's **Allow table against table** setting. In a new test outlet, confirm the first order in **Floor** or **Waiter** when its visit gate requires it.
- Run `uv run pytest -q`, verify the test ledger with `check_billing_integrity`, and run `npm --prefix frontend run build`. With the local stack up, run `E2E_REPORTS=1 E2E_GAMES=1 npm test` from `frontend/e2e`. See the [browser test guide](frontend/e2e/README.md) for provider fixtures and additional flags.

## Pitfalls to avoid

- **Tenant boundaries** · Keep PostgreSQL row-level security and role checks intact. Use the restricted app and worker roles at runtime and the owner connection through `ops` for migrations and operator commands.
- **Billing fixtures and concurrency** · Tests that commit bills must issue them through billing services so the stored content hash is valid. Keep deliberately malformed fixtures inside rolled-back tests. Preserve idempotency, signed webhook verification, and retry-safe handling of payments, refunds, and receipts.
- **Demo data and secrets** · Seed only a disposable debug database. Reuse an existing local demo login file. Keep `.env`, demo credentials, API keys, receipt keys, and webhook secrets out of Git and chat. PR #2's historical GitGuardian alerts were reviewed as false positives, and both newer PRs passed the scanner.
- **Browser state** · Use `127.0.0.1` consistently for the frontend and API. Match the browser origin to the API's CSRF configuration, and use separate browser profiles for separate guest tables. Keep browser checks independent of third-party font loading.
- **Mobile layouts** · Check at 320 px as well as desktop widths. Constrain report tables to their own scroll region, wrap long payment references, and verify keyboard focus when closing nested dialogs.
