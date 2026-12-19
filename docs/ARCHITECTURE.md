# Architecture decision record — 2026-12-04

## Principles and scope
The supplied deployment requirements supersede the previously proposed Express/MongoDB server choices. Existing React components may be reused **only as frontend code**; choose Django server-rendered templates for internal/admin pages when simpler. Never share infrastructure, environment variables, logs, encryption keys, credentials, volumes, queues or storage with Sonic Wake.

## Single Droplet service layout
```
Internet → DigitalOcean Cloud Firewall → Nginx TLS → Gunicorn → Django modular app
                                                   ↘ PostgreSQL (private socket/localhost)
                                                   ↘ Redis (private socket/localhost)
                                                   ↘ Celery queue → isolated worker(s)
                                                              ↘ private file store
                            Celery beat → recovery/re-dispatch task
Backups: PostgreSQL + private artifacts → encrypted off-Droplet repository
```
Django serves templates/admin and same-origin `/api/` endpoints. No direct public database, broker, Redis or worker access. The `docker-compose.yml` in this repository is for loopback-only development. On a Droplet, use systemd processes for Gunicorn/Celery/beat and Nginx for TLS; DB and Redis can be native local services, simplifying isolation and backup. Use project-specific Unix user `dealhack`; never share with any other application.

## Modules and interfaces
- `accounts/`: Django auth; broker, seller, admin, owner RBAC; object-level deal permissions (NOT yet implemented)
- `deals/`: companies, brands, contacts, status and revision history
- `research/`: evidence intake, source hashes, provenance and verified fact store
- `interviews/`: Word interview authoring, seller answers, approvals, autosave, follow-ups
- `financials/`: audited financial line items, adjustments, reconciliation and source attachment
- `cim/`: reusable slide layouts, page render, QA, editorial review and immutable versions
- `listings/`: marketplace content, overview, 140/70/70 constraints, BBS tiers, admin handoff
- `jobs/`: idempotency keys, durable checkpoints and transactional outbox
- `governance/`: model benchmarks, data treatment, review, audit, controlled changes

**Current implementation:** the schema design is implemented as five Django apps whose table names match the design: `accounts` (organization, email-login user, membership), `deals` (deal, stored file, research item, financial review and lines), `interviews` (interview with seller invitation, question, frozen version), `collateral` (CIM and listing versions, listing info, review items, buyer Q&A pack, launch, calendar slot) and `operations` (job, AI model and call ledger, email outbox, chat, change proposal, audit event). The `dealhack` app keeps the 50 read-only listing references, services, Celery tasks and views.

## Data integrity and provenance
- CHECK constraints, unique and partial unique indexes are declared on the Django models. The project runs on PostgreSQL only.
- `operations/migrations/0002_postgres_rules.py` adds the trigger and view rules: approved/superseded/withdrawn CIM and listing versions are locked by trigger, the audit log is append-only, and four reporting views (`v_deal_overview`, `v_interview_progress`, `v_ai_cost_by_deal`, `v_problem_jobs`).
- At most one approved CIM and one approved listing per deal; no double booking of a brand's launch slot; critical findings cannot be waived.
- Audit-event links use `PROTECT`, because `SET_NULL` would need an UPDATE that the append-only trigger rejects.
- `dealhack.services.quality.enforce_publishable` blocks CIM release without an approved financial review, rendered pages, verified cited research and resolved critical findings.
- Seller answer history is not stored per edit (`row_version` only prevents overwrites); record changes in the audit log when the autosave API is built.

## Frontend migration approach
Existing React source is stored under `legacy_react_client/` as a visual/reference baseline, NOT as an operational Django-connected frontend. Migrate one module at a time (intake → interview → seller → CIM → listings → admin) to Django API+CSRF+session. Version API endpoints; tests must include actual React builds and E2E with a real PostgreSQL database. Existing HTML/CSS components may be repurposed within Django templates where simpler.

## Model selection
No predetermined cheap/free/premium percentages. Required task benchmark threshold, contract/protection validation, accuracy/cost/latency measurements and data sensitivity determine the permitted model. Prevent confidential input to endpoints whose terms permit training/reuse or retention beyond approval. Inference calls require source retention policy, audit and budget ceilings. Fail closed when no approved model passes the task benchmark.

## What is not yet shipped
As of 2026-12-11: virus checks on uploads; a production email provider (the outbox and its adapter are built); a vision review of the rendered CIM pages; scheduled backups to the owner's encrypted off-server repository (`deploy/backup.sh`, restic) and restore tests; the Google Sheets calendar (waiting for the client's access and slot rules); staging deployment; the browser end-to-end test in CI. These are explicit acceptance gates, not cosmetic polish.

## Implemented modules (December 2026)

| Area | Module | Notes |
|------|--------|-------|
| API | `backend/api/*_views.py`, `api/urls.py` | Contract of `legacy_react_client/src/lib/api.js`: no trailing slash, `{error}` on failure, mutations return `{deal, notice?}`. |
| Interview | `interviews/services.py`, `library.py`, `docx_io.py`, `invites.py`, `tailoring.py` | Library by industry + prefill; versions on every change; Word round trip; hashed seller links. |
| Seller portal | `api/seller_views.py` | Token-scoped, no login; required-question gate on submit. |
| Financials | `deals/financials.py` | Versioned reviews, deterministic reconciliation, CSV/XLSX extraction. |
| CIM | `collateral/cim.py`, `pptx_builder.py`, `render.py` | PPTX → LibreOffice PDF → page PNGs as a job; targeted revisions; approval through `enforce_publishable`. |
| Listings | `collateral/listing_rules.py`, `listings.py`, `admin_form.py`, `calendar.py` | Checks, approval, admin form, slot reservation, admin email, relaunch, 24-hour reminder (scheduler). |
| Listing writer | `collateral/listing_writer.py` | AI draft of the Marketplace Content, titles and Company Overview (job `listing_write`) and the "Ask AI to change…" box (`listing_edit`). |
| Jobs | `dealhack/tasks.py` | `@handler(kind)` registry; inline in development/tests (slow kinds in a thread), Celery in production; `run_scheduled` recovers stale jobs. |
| Email | `operations/email.py` | Deduplicated outbox with stored-file attachments; no blind resend; provider errors shown in plain words. |
| AI | `operations/ai.py` | Routing, budget, cache, ledger; `mock` provider until keys are approved. |
| MFA | `accounts/mfa.py` | TOTP with Fernet-encrypted secrets. |
| Reference data | `dealhack/reference_parsing.py` + management commands | Reads client folders at run time; nothing confidential in git. |

Adapters waiting for client credentials: SMTP/email provider (`EMAIL_*`), AI providers (`AI_PROVIDERS_ENABLED`, keys, `AiModel` rows), Google Sheets calendar (`collateral/calendar.calendar_for`).

### Listing writer (Step 4)
- **Trigger:** APPROVE CIM queues `listing_write` when there is no draft or only an untouched AI draft (`LISTING_AUTODRAFT`). GENERATE LISTING CONTENT / "Regenerate draft" start it too; the latter asks first when the broker has edited the draft.
- **Inputs:** the approved CIM's narrative pages and key figures, the business type, price and description, and the brand opener. Every identifier (company, website, owner, distinctive terms, name fragments) is replaced by a neutral phrase before anything is sent, so the copy is anonymous by construction. The 50 approved examples are never sent to a model; the prompts carry a structure guide in our own words.
- **Two calls:** (1) Marketplace Content and titles, (2) Company Overview sections, told not to repeat (1). Each reply must pass `listing_rules.check` and contain no figure missing from the sources; a refused reply is retried with the reason. The draft is saved with `overview['_generated'] = {at, job, hash}`, so an untouched AI draft can be told from a broker's edit.
- **Edit box:** `POST deals/<id>/listings/ai-edit` returns a checked preview for one part (Marketplace, titles or one section); the page applies it to the editor, which autosaves.

### Admin step and calendar (Step 5)
- **APPROVE LISTING CONTENT starts the admin step** (`listings._schedule_on_approval`): the launch keeps its reserved email blast (a re-approval) or takes the brand's next free slot; the Listing Info for Admin (DOCX) is built and emailed to the admins and the owner, broker in copy, with the copy text, all blast dates, links to Steps 2, 3 and 5, and the DOCX attached (`EmailMessage.attachments`). Changing the date, channels or extra dates in Step 5 sends it again marked "(Updated)"; the same package is never sent twice in a row (fingerprint of the form lines and the copy).
- **A taken slot moves** (`LocalCalendar._create`): the other period of that day first, then the next business days (brand holidays and time zone apply); the page says which slot was reserved instead. The database constraint `no_double_booking` is the lock between deals; `SlotTaken` only when nothing is free within 60 business days. A booked afternoon today never moves to this morning.
- **One request at a time per deal:** approval, every Step 5 change and relaunch first lock the deal row (`listings._lock_deal`), so a double click or a second tab waits and then reads the first request's result.
- **What the administrator holds:** an unchanged package is not emailed again, and the broker is told so instead of "sent". The package fingerprint (`package_hash`) covers what the administrator receives, not the rebuilt form file, so their acknowledgement stands while the package is unchanged. An administrator's tier override carries over to a re-approved listing while the tier inputs are unchanged.
- **Calendar seam:** `calendar_for(organization)` returns `LocalCalendar` today. A `GoogleSheetsCalendar` with the same `reserve` / `reserve_extra` / `next_free` methods plugs in there once the client shares a service account, the sheet layout and the slot rules; it must write the cell, read it back and only then mark the slot confirmed (`Slot.sheet_cell`). Until then the "Calendar write confirmation" row says the Google Sheet is not connected.

### Browser end-to-end test
`e2e/run.py` creates a throwaway database, seeds fictional accounts, starts the backend (mock AI, emails saved as files) and the app, runs `e2e/flow.mjs` in headless Chrome through the whole flow (Steps 1–6) and checks the saved emails. See `e2e/README.md`.

## Assistants, agents and governance (D62–D68)

| Area | Module | What it does |
|---|---|---|
| Job progress | `operations/progress.py`, `components/WorkStatus.jsx` | A deal's work from each job's own checkpoint; blockers in plain words; `GET deals/<id>/progress`. |
| Deal chat | `operations/chat.py`, `api/chat_views.py`, `pages/DealChat.jsx` | Answers from the deal's own sources with citations; change requests become suggestions for the CIM revision step. |
| Voice notes | `operations/voice.py`, `api/voice_views.py`, `pages/VoiceNotes.jsx` | Private recordings, transcription job (OpenAI Whisper), editable transcripts that feed chat and interviews. |
| Monthly report and benchmarks | `operations/reports.py`, `api/report_views.py`, `pages/Reports.jsx` | Cost per accepted output, escalation, defects, time to acceptance, development usage apart; model scores beside measured outcomes. |
| Brand marketing | `collateral/listing_rules.brand_marketing` | Per-brand seller-financing phrase, SBA policy, banned phrases, closing sentence; checked and given to the writer. |
| Launch gate | `operations/launch_gate.py` | Automatic checks plus independent sign-offs before "Declare live". |
| QA and developer agents | `operations/qa_agent.py`, `operations/health.py`, `.github/workflows/deploy.yml` | Daily and post-deploy QA runs, incidents, proposed fixes for the owner, deployment and rollback through GitHub Actions. |
