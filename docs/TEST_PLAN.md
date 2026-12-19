# Acceptance tests and results

## Static/source checks performed in this package
- Valid Python source parse for Django backend/migration/utility modules.
- Valid fixture JSON with exactly 50 unique `DH-LIST-###` references and 64-character source SHA-256s.
- Django models include referential constraints for facts, source evidence, documents, jobs and outbox.
- Job and outbound idempotency keys are unique at database schema level; external deliverability remains blocked.
- Slide geometry/financial tier/model selection rules can be exercised using plain Python, with Django installed for ORM rule suite.

## Outstanding live execution tests (not marked passed)
- Install pinned Django/Postgres/Celery dependencies; run `manage.py check`, migration consistency and Django tests.
- Run PostgreSQL 17 + Redis 7 staging, import 50 examples, repeat import to check idempotency; view via staff-only browser.
- Create/switch roles and test cross-company/cross-deal access, record source facts and block publications with unresolved evidence or QC defects.
- Run Celery broker failure, duplicate delivery, crash after checkpoint, lease expiry, stalled job recovery tests.
- Run huge/malicious file rejection, virus scan, retention, download and unauthorized file tests.
- Verify outbound provider dedup/timeout reconciliation, calendar write collision, CIM page rendering and full visual editor acceptance.
- Complete encrypted off-Droplet backup and **actual** restore drill, record RTO/RPO.
- Deploy staging and run the browser end-to-end test there, with the Google Sheets step once connected.

## Automated suite status (2026-12-13)

- **Backend:** `cd backend; ..\.venv\Scripts\python manage.py test`. 878 tests on PostgreSQL 17, all passing, including a
  real LibreOffice render.
- **Frontend:** `cd legacy_react_client; npm run test`. 169 node tests of the page logic in `src/lib/*.test.js`, all
  passing. `npm run build` must also pass.
- **Browser end-to-end:** `.venv\Scripts\python e2e\run.py` (below). Last run 2026-12-13 on this PC: all 62 checks
  passing (browser and saved emails).

| Module | Covers |
|--------|--------|
| `api/tests.py`, `api/tests_brand_access.py`, `accounts/tests.py`, `api/tests_mfa.py` | Auth, CSRF, deal creation, permissions per brand, unknown routes, MFA. |
| `api/tests_interview*.py`, `interviews/tests_*.py`, `api/tests_seller*.py` | Interview generation, prefill, AI suggestions, the editor, images, tables, charts, AI edit box, Word round trip, seller links and the seller's additions, stale saves. |
| `api/tests_status.py` | The deal statuses named in the client's email and the truthful "✓ SENT" (accepted, failed, outbox). |
| `api/tests_financials.py`, `api/tests_workbook.py` | Reconciliation, readiness, spreadsheet extraction. |
| `api/tests_cim*.py` | Readiness gate, outline, financial pages, AI writer, Principal Editor (text and page images), revisions, render, approval lock. |
| `api/tests_listings.py`, `api/tests_listing_writer.py` | Listing checks, AI listing draft and edit box, approval, relaunch, reminders. |
| `api/tests_admin_package.py`, `api/tests_calendar_auto.py` | Admin email recipients and contents, DOCX attachment, blast line, channels, tier refresh; approval reserving the slot, a taken slot moving, "(Updated)" re-sends. |
| `api/tests_phase2.py`, `api/tests_phase3.py`, `api/tests_phase4.py`, `api/tests_prototype.py`, `api/tests_scheduler.py` | Launch states, bundle, Q&A, consoles, notifications, scheduler and job recovery. |
| `operations/tests_ai.py`, `operations/tests_ai_reliability.py` | Routing order, confidential filter, cache, escalation, budget block, cost ledger, retries, rate limits, real-before-mock. |
| `api/tests_qa_writer.py` | Buyer Q&A AI drafts: only empty answers, "needs check", rejected figures and leaks, no approved CIM. |
| `api/tests_learning_scope.py` | Correction scope (company, industry, brand, platform) and learning candidates by scope. |
| `api/tests_costs.py`, `operations/tests_budget.py` | AI cost by agent and workflow, development calls apart, budget alerts once per limit. |
| `api/tests_financials_pdf.py` | Financial PDFs: table and line layouts, page note, negatives, scans, AI fallback checked against the page. |
| `api/tests_interview_editorial.py` | Interview editorial review: each code check, AI findings, Fixed/Dismiss, sending not blocked. |
| `api/tests_stock_images.py`, `src/lib/stock.test.js` | Free stock photos (Unsplash, faked): search and credits, queries naming the business refused, Unsplash+ and other hosts refused, limits and errors as 503s, add with private provenance, one file and one download trigger per photo, slot size. |
| `api/tests_interview_pdf_import.py` | Completed interview as PDF: the workbook layout, N/A, labels, scans, the seller and broker routes, a real Word-to-PDF round trip (LibreOffice). |
| `operations/tests_openai.py` | OpenAI routing (faked): cheapest model for routine work, top model for the CIM, OpenAI only (a named Groq is ignored), web search through the Responses API, waits, key errors, ai_check. |
| `api/tests_fathom.py`, `api/tests_folders.py` | Fathom (faked): key, encryption, webhook signature, matching, Meetings actions, privacy, automatic folders, sync; deal folders. |
| `api/tests_cim_titles.py` | Long CIM page titles shrink to fit their box. |
| `api/tests_security.py` | Every API view checks access or is listed public; removed `/accounts/` pages; health check outside the HTTPS redirect. |
| `dealhack/tests/*.py`, `deals/tests_*.py` | Schema rules, reference parsers on synthetic documents, website reading, automatic research. |

## Browser end-to-end test

`e2e/run.py` runs the client's workflow (Steps 1–6) in headless Chrome. It uses a throwaway database
(`dealhack_e2e_demo`), fictional accounts, the mock AI, real LibreOffice, and emails saved as files. It then checks the
saved emails and drops the database. `e2e/README.md` lists each check and what the run needs. It is run before each
delivery to the client. It is not in CI yet, because the runner needs Chrome and LibreOffice.

Still manual: the Google Sheets calendar step (not connected), and review of the screenshots in `e2e/out/shots`.
