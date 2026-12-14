# Unsplash stock photos for the CIM (IMG-01) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** On the CIM Images tab the broker searches Unsplash, adds a free photo to the deal's pictures with private provenance, and places it like any uploaded picture.

**Architecture:** A server-side Unsplash client (`collateral/stock.py`) searches with the secret key, filters and maps results, re-reads a chosen photo by id, downloads it from `images.unsplash.com` only and returns the bytes plus provenance. Two deal-scoped endpoints wrap it; the photo is stored through the existing `save_upload` (metadata stripped), and a job triggers Unsplash's download endpoint. The React Images panel gets a search box, hotlinked results with credits, and hotlinked thumbnails for Unsplash files.

**Tech Stack:** Django 5 + PostgreSQL, `urllib.request` (as `operations/ai.py`), React (Vite), node:test.

**Spec:** `docs/superpowers/specs/2026-12-13-unsplash-stock-images-design.md`

## Global Constraints

- Key only from `settings.UNSPLASH_ACCESS_KEY` (env `UNSPLASH_ACCESS_KEY`); never logged, serialized or sent to the browser.
- Requests: `https://api.unsplash.com`, headers `Authorization: Client-ID <key>`, `Accept-Version: v1`, `User-Agent: DealHack/1.0`; timeout 15 s (downloads 30 s).
- Links back to Unsplash carry `utm_source=<UNSPLASH_APP_NAME>&utm_medium=referral` (`UNSPLASH_APP_NAME` default `dealhack`).
- Images downloaded only from `https://images.unsplash.com/`; download-trigger calls only to `https://api.unsplash.com/`.
- Unsplash+ photos (`premium` or `plus` true, or an image host other than `images.unsplash.com`) are never listed or added.
- No credit printed in the CIM; provenance private (D38).
- Copy: source label `Free stock (Unsplash)`; credit `Photo by <name> on Unsplash`; panel note "Use the company's own pictures first. Stock photos show the industry: they must not look like the company's own premises, staff or products."; not connected: "Free stock search: add an Unsplash access key (UNSPLASH_ACCESS_KEY)."
- Tests never call Unsplash: patch `collateral.stock.urllib.request.urlopen`.
- No commits (the user's rule). PostgreSQL only.

## Review Focus

1. A query naming the business, website (with or without `www.`) or owner in any letter case → 400, and Unsplash is never called. (Task 1: `test_a_query_naming_the_business_is_refused_and_not_sent`.)
2. Unsplash answering 403 with `X-Ratelimit-Remaining: 0`, or 401, or a network error → a 503 with a plain message, never a 500. (Task 1: `test_rate_limit_and_errors_are_plain_503s`.)
3. A page posting the id of an Unsplash+ photo, or Unsplash returning an image URL on another host → refused, nothing stored. (Task 1: `test_plus_photos_and_foreign_hosts_are_refused`.)
4. The same photo added twice → the existing file is returned, one download trigger only. (Task 2: `test_the_same_photo_twice_is_one_file_and_one_trigger`.)
5. The download trigger failing → the photo stays added; the job records the error and retries. (Task 2: `test_a_failed_download_trigger_never_undoes_the_add`.)

---

### Task 1: Unsplash client and provenance storage

**Files:**
- Create: `backend/collateral/stock.py`
- Modify: `backend/deals/models.py` (StoredFile), create `backend/deals/migrations/0011_storedfile_provenance.py`
- Modify: `backend/config/settings.py` (after the MFA block): `UNSPLASH_ACCESS_KEY`, `UNSPLASH_APP_NAME`
- Modify: `backend/collateral/images.py` (`SOURCES`, `set_placement`, module docstring)
- Modify: `backend/api/serializers.py` (`serialize_file`)
- Test: `backend/api/tests_stock_images.py` (class `StockClientTest(ApiTestBase)`)

**Interfaces:**
- Produces (`collateral/stock.py`):
  - `class StockError(Exception)` with `.status` (400 default).
  - `connected() -> bool`.
  - `suggested_query(deal) -> str`: `deal.industry` lower-cased with any identifier `listing_rules._leaks` finds removed; `''` if nothing remains.
  - `search(deal, query: str, slot: str) -> dict`: `{'query', 'total', 'results': [{'id', 'thumb', 'width', 'height', 'alt', 'photographer', 'profileUrl', 'photoUrl'}]}`. `slot` 'cover' → `orientation=squarish`, else `portrait`; `per_page=24`, `content_filter=high`. Query trimmed, 1–100 chars.
  - `fetch(photo_id: str) -> tuple[bytes, dict]`: GET `/photos/<id>`, download `urls.raw + '&w=2400&fm=jpg&q=85'` (at most 15 MB); provenance `{'provider': 'unsplash', 'id', 'photographer', 'profileUrl', 'photoUrl', 'thumbUrl', 'downloadLocation', 'licence': 'Unsplash License', 'addedAt'}` (profile and photo URLs with utm; `thumbUrl` = `urls.small`). Id must match `^[A-Za-z0-9_-]{1,40}$`.
  - `utm(url: str) -> str`; `UNSPLASH_HOME = utm('https://unsplash.com/')`.
- Produces: `StoredFile.provenance = models.JSONField(default=dict, blank=True)`; `images.SOURCES['unsplash'] = 'Free stock (Unsplash)'`; `serialize_file` adds `'credit': {'photographer', 'profileUrl', 'photoUrl', 'thumbUrl', 'unsplashUrl'}` for image files whose `provenance.provider == 'unsplash'`.

- [ ] **Step 1: Write the failing tests** (fake `urlopen` returning JSON bodies and headers; one fixture photo `{'id': 'abc123', 'width': 4000, 'height': 3000, 'alt_description': 'pouring wax', 'urls': {'raw': 'https://images.unsplash.com/photo-1?ixid=x', 'small': 'https://images.unsplash.com/photo-1?ixid=x&w=400'}, 'links': {'html': 'https://unsplash.com/photos/abc123', 'download_location': 'https://api.unsplash.com/photos/abc123/download?ixid=x'}, 'user': {'name': 'Ana Field', 'links': {'html': 'https://unsplash.com/@anafield'}}, 'premium': False}`)
  - `test_search_maps_results_with_credits_and_utm_links`: result fields as above; `profileUrl == 'https://unsplash.com/@anafield?utm_source=dealhack&utm_medium=referral'`; the request URL has `orientation=squarish` for 'cover', `portrait` for 'page', `content_filter=high`, header `Authorization == 'Client-ID test-key'`.
  - `test_plus_photos_and_foreign_hosts_are_refused`: a premium result is left out of `search`; `fetch` of a premium photo and of a photo whose `urls.raw` is `https://evil.example/x.jpg` raise `StockError`; nothing downloaded.
  - `test_a_query_naming_the_business_is_refused_and_not_sent`: queries with the company name upper-cased, the website without `www.`, the seller's name → `StockError` status 400; `urlopen` not called.
  - `test_rate_limit_and_errors_are_plain_503s`: 403 with `X-Ratelimit-Remaining: 0` → status 503, message contains "hourly limit"; 401 → 503 "access key"; `URLError` → 503.
  - `test_without_a_key_search_says_how_to_connect`: `UNSPLASH_ACCESS_KEY=''` → `connected()` False; `search` raises 503 with "UNSPLASH_ACCESS_KEY".
  - `test_suggested_query_uses_the_industry_without_identifiers`.
  - `test_unsplash_source_is_set_only_by_the_stock_flow`: `set_placement` with source 'unsplash' on an uploaded file → `ImageError`; on a file with `source_platform='unsplash'`, another source → `ImageError`.
- [ ] **Step 2: Run** `cd backend && ../.venv/Scripts/python manage.py test --noinput api.tests_stock_images` — Expected: ImportError / failures.
- [ ] **Step 3: Implement** `stock.py` as specified; `_get(url, params=None) -> (payload, headers)` wraps `urllib.request.urlopen` (HTTPError 401/403/429 → 503 messages; other errors → 503 "Unsplash did not answer"). Migration adds `provenance`. `images.set_placement` guards the `unsplash` source as tested. `serialize_file` adds `credit`.
- [ ] **Step 4: Run** the same command — Expected: OK.

### Task 2: Endpoints, download trigger job, audit

**Files:**
- Modify: `backend/api/cim_views.py` (two views), `backend/api/urls.py`
- Modify: `backend/collateral/stock.py` (job handler), `backend/dealhack/tasks.py` (`register_handlers` imports `collateral.stock`)
- Test: `backend/api/tests_stock_images.py` (class `StockApiTest(ApiTestBase)`)

**Interfaces:**
- Consumes: Task 1's `stock.search`, `stock.fetch`, `stock.connected`, `stock.suggested_query`, `StockError`; `api.views.save_upload(deal, upload, 'image', user)`.
- Produces:
  - `GET deals/<uuid:deal_id>/images/stock` → `stock_search`: without `q` → `{'connected', 'suggested', 'unsplashUrl'}`; with `q` and `slot` → `{'connected', 'query', 'total', 'results', 'unsplashUrl'}`. `get_deal` (read).
  - `POST deals/<uuid:deal_id>/images/stock` `{photoId}` → `stock_add`: stores the file (`original_name = f'unsplash-{photo_id}.jpg'`, `source_platform='unsplash'`, `license_name='Unsplash License'`, `license_url=photoUrl`, `provenance`), creates job `kind='unsplash_download'`, `idempotency_key=f'unsplash-download:{stored.id}'`, enqueues it, audits `cim.stock_image_added` `{'file', 'photo'}`, returns `deal_response(deal, notice='Photo added. Choose where it appears below.')` (reused file: `'This photo is already on the deal.'`). `get_deal` (edit).
  - `@handler('unsplash_download') def trigger_download(job)`: GETs the file's `provenance['downloadLocation']` (host must be `api.unsplash.com`) with the Client-ID.

- [ ] **Step 1: Write the failing tests**
  - `test_search_endpoint_and_access`: another brand's broker → 404; without `q` → `connected` and `suggested`; with `q` → results.
  - `test_adding_a_photo_stores_it_with_private_provenance`: 201/200; the file in `deal.files` has `source == 'unsplash'`, `credit.photographer == 'Ana Field'`; `StoredFile.provenance['id'] == 'abc123'`; the trigger URL was called with `Client-ID`; AuditEvent `cim.stock_image_added` exists.
  - `test_an_added_photo_is_placed_like_an_upload`: PATCH `files/<id>/image` `{use: 'cover', source: 'unsplash'}` → 200 (fixture image 2400×1800 meets the cover minimum).
  - `test_the_same_photo_twice_is_one_file_and_one_trigger`.
  - `test_a_failed_download_trigger_never_undoes_the_add`: trigger raises `URLError` → the add still returns the file; the job is not `succeeded`.
  - `test_the_owner_cannot_add` → 403.
- [ ] **Step 2: Run** the module — Expected: failures (404 routes).
- [ ] **Step 3: Implement** the views, routes and handler as specified.
- [ ] **Step 4: Run** the module, then `api.tests_security` (the access inventory must list both routes as `deal`) — Expected: OK.

### Task 3: Images panel, docs

**Files:**
- Create: `legacy_react_client/src/lib/stock.js`, `legacy_react_client/src/lib/stock.test.js`
- Modify: `legacy_react_client/src/components/ImagePanel.jsx`, `legacy_react_client/src/styles/deal.css`
- Modify: `docs/REQUIREMENTS_LEDGER.csv` (IMG-01), `docs/DECISION_LOG.md` (D52; D38 "Free-stock search waits for an image provider" → "Free stock: D52"), `docs/TEST_PLAN.md` (row + counts), `.env.example` (`UNSPLASH_ACCESS_KEY=`, `UNSPLASH_APP_NAME=dealhack`)

**Interfaces:**
- Consumes: Task 2's endpoints; `credit` on image files.
- Produces: `fitsSlot(photo: {width, height}, slot: 'cover'|'page') -> boolean` (cover ≥ 1000×900, page ≥ 700×800, the same minimums as `collateral/images.MIN_SIZE`).

- [ ] **Step 1: Write the failing test** `stock.test.js`: `fitsSlot({width:1200,height:900},'cover')` true; `({width:999,height:2000},'cover')` false; `({width:700,height:800},'page')` true; `({width:690,height:900},'page')` false.
- [ ] **Step 2: Run** `cd legacy_react_client && npm run test` — Expected: the new test fails (module missing).
- [ ] **Step 3: Implement** `fitsSlot`; in `ImagePanel.jsx` a "Find a free stock photo" block: query input pre-filled from `suggested`, Cover/Page choice, Search; a grid of hotlinked `thumb` images, each with the credit (links open in a new tab, `rel="noopener noreferrer"`), "Too small for the cover/page" when `!fitsSlot`, and **Use this photo** (POST, then `updateFrom`). The panel note and the not-connected text as in Global Constraints. Image rows of Unsplash files show `credit.thumbUrl` as the thumbnail, the credit line, and the source select fixed to "Free stock (Unsplash)".
- [ ] **Step 4: Run** `npm run test` and `npm run build` — Expected: all pass, build OK.
- [ ] **Step 5: Docs** as listed; D52: "Free stock photos (IMG-01): Unsplash search on the CIM Images tab, server-side with the secret key; queries naming the business, website or owner are refused; Unsplash+ photos excluded; the chosen photo is re-read by id, downloaded from Unsplash's image server only, stripped of metadata and stored with private provenance (photographer, links, licence, date); the download endpoint is triggered by a job; credit shown in the app, not printed in the CIM. Production use needs Unsplash's approval (1,000 requests/hour); confirm with Unsplash that embedding the photo in the PowerPoint/PDF is fine." IMG-01 → Implemented+Tested, blocked_by "Unsplash access key; production approval".
- [ ] **Step 6: Verify** full backend suite, `npm run test`, `npm run build`, `e2e/run.py` (62 checks); screenshot the panel at 1440 and 390 (not-connected state; a real search with a generic query once the key is in `.env`).
