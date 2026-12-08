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
Full CRUD/role permissions for deals; private authenticated file-streaming; MIME/virus checks; seller link issuance; complete interviews; financial reconciliation; external research; PPTX full layout/render/visual QC; provider email; actual backup encryption and restore tests; Sheets integration; staging deployment. These are explicit acceptance gates, not cosmetic polish.

## Implemented modules (December 2026)

| Area | Module | Notes |
|------|--------|-------|
| API | `backend/api/*_views.py`, `api/urls.py` | Contract of `legacy_react_client/src/lib/api.js`: no trailing slash, `{error}` on failure, mutations return `{deal, notice?}`. |
| Interview | `interviews/services.py`, `library.py`, `docx_io.py`, `invites.py`, `tailoring.py` | Library by industry + prefill; versions on every change; Word round trip; hashed seller links. |
| Seller portal | `api/seller_views.py` | Token-scoped, no login; required-question gate on submit. |
| Financials | `deals/financials.py` | Versioned reviews, deterministic reconciliation, CSV/XLSX extraction. |
| CIM | `collateral/cim.py`, `pptx_builder.py`, `render.py` | PPTX → LibreOffice PDF → page PNGs as a job; targeted revisions; approval through `enforce_publishable`. |
| Listings | `collateral/listing_rules.py`, `listings.py`, `admin_form.py`, `calendar.py` | Checks, approval, admin form, slot reservation, admin email, relaunch, 24-hour reminder (beat). |
| Jobs | `dealhack/tasks.py` | `@handler(kind)` registry; inline in development/tests, Celery in production. |
| Email | `operations/email.py` | Deduplicated outbox; no blind resend. |
| AI | `operations/ai.py` | Routing, budget, cache, ledger; `mock` provider until keys are approved. |
| MFA | `accounts/mfa.py` | TOTP with Fernet-encrypted secrets. |
| Reference data | `dealhack/reference_parsing.py` + management commands | Reads client folders at run time; nothing confidential in git. |

Adapters waiting for client credentials: SMTP/email provider (`EMAIL_*`), AI providers (`AI_PROVIDERS_ENABLED`, keys, `AiModel` rows), Google Sheets calendar (`collateral/calendar.calendar_for`).
