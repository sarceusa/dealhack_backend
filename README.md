# DealHack — Django/PostgreSQL architecture starter

**Status:** Django/PostgreSQL backend serving the React client for the whole broker journey: deal intake → generated Seller Interview (edit, Word export/import, approve, email the seller a secure link) → seller portal → financials and readiness gate → CIM pages (editable PowerPoint, LibreOffice PDF, page images, targeted revisions, approval lock) → listing content checks and approval → Listing Info for Admin form, launch slot, admin email → relaunch. External services run on local stand-ins until the client supplies credentials: file-based email outbox, deterministic mock AI provider, database launch calendar. See `docs/REQUIREMENTS_LEDGER.csv` and `docs/DECISION_LOG.md`.

## Architecture decision
- **One isolated DigitalOcean Droplet** with separate OS service accounts and network restrictions; no Sonic Wake service, secret, account, storage, database or logging shared with DealHack.
- **Django 5.2 LTS + PostgreSQL** for modular backend, server-rendered internal reference tools, Django admin, migrations and transactional integrity. Retain React UI source for phased adapter migration, or replace individual views with Django templates when it reduces total maintenance.
- **Redis + Celery worker + Celery beat** for checkpoints, review jobs, PPTX creation, research and large import tasks. Never claim exactly-once external email without provider-level deduplication and reconciliation.
- **Private files** outside web root; separate encrypted backup destination, verified restore, retention and least-privilege download authorization. Filesystem private storage in development; production provider selection still pending.
- **Fact/source provenance** makes approved, identifiable inputs mandatory for publication. Quality gates require actual rendered pages, automated layout review and sign-off before release.
- **Task-based model selection** informed by benchmark and permitted data handling; no allocation percentages or unapproved 'free tier' data reuse.

## Local development (Windows, PostgreSQL installed locally)
```powershell
python -m venv .venv; .venv\Scripts\pip install -r requirements.txt
copy .env.example .env   # set POSTGRES_HOST=127.0.0.1 and your own passwords; never commit .env
cd backend
..\.venv\Scripts\python manage.py migrate
..\.venv\Scripts\python manage.py createsuperuser
..\.venv\Scripts\python manage.py runserver          # API on :8000
cd ..\legacy_react_client; npm install; npm run dev     # UI on :5173 (proxies /api)
```
- Jobs run inline in development (`JOBS_INLINE=1`), so Redis is optional. With Redis: `celery -A config worker -P solo -l info` and `celery -A config beat -l info` (from `backend/`; `-P solo` is required on Windows).
- Emails are written as `.eml` files to `backend/private_media/outbox/`.
- CIM PDF rendering needs LibreOffice (`soffice`); standard install locations are detected, or set `SOFFICE_PATH`. The first render warms a profile (about a minute), later renders take seconds.

### Reference data (read from the client folders at run time; never committed)
```powershell
cd backend
..\.venv\Scripts\python manage.py import_question_library "E:\DealHack\DealHack_Complete_Engineer_Handoff_UPDATEDA_OLD_SELLER_INTERVIEWS_LEGACY_QUESTION_BANK"
..\.venv\Scripts\python manage.py parse_listing_examples "E:\DealHack\DealHack_Listing_Workflow_And_Approved_Content_Package\listing info email extraction"
..\.venv\Scripts\python manage.py import_listing_examples private_mediaeference\listing_examples.json
..\.venv\Scripts\python manage.py import_approved_copy "E:\DealHack\DealHack_Listing_Workflow_And_Approved_Content_Package\Approved_Listing_Copy_Clean"
```
Expected: 38 files / 2,496 questions, 50 listing examples, 50 approved copy examples.

## Verification
`cd backend; ..\.venv\Scripts\python manage.py test` runs 570 tests against PostgreSQL (2026-12-11; the real LibreOffice render test is skipped when LibreOffice is absent). `cd legacy_react_client; npm run test` runs the frontend's 96 node tests. The browser end-to-end test of the whole flow is `e2e/run.py` (see `e2e/README.md`). CI: `.github/workflows/ci.yml`.

Not built yet (needs client input): production AI providers, Google Sheets calendar, SMTP provider, research agent, buyer Q&A, deal chat/voice, malware scanning, production deployment.

Documentation:
- `docs/ARCHITECTURE.md` — boundaries, model design and migration phases
- `docs/DROPLET_DEPLOYMENT.md` — security, GitHub, environment parity, service lifecycle
- `docs/BACKUPS_RESTORE.md` — backup/restore runbook and drill
- `docs/PROVENANCE_AND_QA.md` — hard release gates
- `docs/MIGRATION_MATRIX.md` — Node/Mongo to Django/Postgres work map
- `docs/TEST_PLAN.md` — acceptance plan and what remains unverified
- `docs/CHANGE_SUMMARY.md` — requirement-by-requirement implemented vs pending

## Source control
`.github/workflows/ci.yml` runs migrations checks, the PostgreSQL test suite (with LibreOffice) and the React build. It does not create the repository, enable branch protection, or configure a secret store. Replace CODEOWNERS placeholders with real teams and require checks in repository rules. Dependency ranges in `requirements.txt` are not a fully resolved lockfile; generate a reviewed, hashed lock before production.
