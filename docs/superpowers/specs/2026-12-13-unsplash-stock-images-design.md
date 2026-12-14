# Free stock photos from Unsplash for the CIM (IMG-01): design

Approved by the user on 2026-12-13 ("you can use https://unsplash.com/ … I don't need printing a small photo credit in CIM").

## Intent
IMG-01 (SOW): "Prioritize supplied and authorized company imagery; then vetted free commercial-use assets; log
license/provenance privately." RES-03: no misrepresented corporate imagery. Until now the CIM Images tab only took
uploads; "free stock search needs an image provider" was the open gap. The user chose Unsplash.

## Goals
- On the CIM Images tab, the broker searches Unsplash and adds a photo to the deal's pictures. It is then placed on the
  cover or a page exactly like an uploaded picture (existing size check, crop, new CIM version, Principal Editor review).
- Provenance is kept privately on the file: provider, photo id, photographer and links, licence, date.
- Unsplash's API guidelines are met: the access key stays on the server; photos shown in the app use Unsplash's image
  URLs (hotlinking) with the credit "Photo by <name> on Unsplash" (links with `utm_source=<app>&utm_medium=referral`);
  the download endpoint is triggered when a photo is added.

## Non-goals and anti-goals
- No credit printed in the CIM (user's decision; D38 keeps provenance out of buyer material; the licence does not
  require it).
- No automatic picking or placing of photos; the broker chooses.
- No other providers, no stock photos in the Seller Interview.
- Anti-goal: a search that reveals the deal. The query must never contain the business name, website or owner.
- Anti-goal: a stock photo passed off as the company's own premises, staff or products (RES-03).
- Anti-goal: paid Unsplash+ photos. They are filtered out.

## Constraints
- Unsplash, read 2026-12-13: `GET https://api.unsplash.com/search/photos`, header `Authorization: Client-ID <key>`,
  `Accept-Version: v1`; demo apps 50 requests/hour, production 1,000 after approval; hotlink `photo.urls`; trigger
  `photo.links.download_location` with the Client-ID when a photo is used; attribution with utm links; Unsplash License:
  commercial use without permission; no selling unaltered copies or replicating Unsplash.
- Key in the git-ignored root `.env` / Railway variables as `UNSPLASH_ACCESS_KEY`; never logged or sent to the browser.
- PostgreSQL only; tests never call Unsplash (a fake HTTP layer).

## Approaches
1. **Server-side search and add (chosen).** The browser asks our API; the server calls Unsplash with the key, filters
   and maps results; adding a photo re-reads it from Unsplash by id, downloads it from `images.unsplash.com` only, stores
   it like an upload, and triggers the download endpoint in a job. Keeps the key secret, checks the query for leaks,
   and never trusts photo data from the page.
2. Browser calls Unsplash directly: would expose the key; rejected.
3. Broker downloads from unsplash.com and uploads by hand with source "Licensed": works today but no provenance link,
   no download trigger, no query check; rejected as the main path (still possible).

## Decisions (user's, as approved)
- Search box on the CIM Images tab, pre-filled from the deal's industry, filtered to the slot's shape.
- Query refused when it names the business, website or owner.
- Server re-reads the photo, downloads from Unsplash's image server only, strips metadata (existing picture cleaning),
  saves source "Free stock (Unsplash)" with a private licence note, pings the download endpoint.
- Credit shown in the app, not printed in the CIM.
- Panel note: stock photos show the industry; they must not look like the company's own premises, staff or products.
- Without a key: "add an Unsplash access key".

## Left to the builder (my calls, stated in the plan)
- Orientation per slot: cover (aspect 0.95) → `squarish`, page (0.85) → `portrait`; `content_filter=high`; 24 results.
- Download size: `urls.raw` + `&w=2400&fm=jpg&q=85` (keeps `ixid`); at most 15 MB; host must be `images.unsplash.com`.
- Provenance in a new `StoredFile.provenance` JSON field; the source `unsplash` can only be set by this flow.
- The download trigger runs as a job (retried, never blocks the broker).
- Open point for production approval: confirm with api@unsplash.com that embedding the chosen photo in the generated
  PowerPoint/PDF (a download, triggered) is fine under the hotlinking guideline.
