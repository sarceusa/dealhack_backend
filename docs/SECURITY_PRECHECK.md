# Security pre-check (SEC-01 groundwork)

An internal check of the code and its configuration, made on 2026-12-13 on branch `feature/remaining-work`. It prepares
for the independent security review that SEC-01 requires and does not replace it. That review stays open in the
requirements ledger.

## What was checked

| Check | How | Result |
|-------|-----|--------|
| Django deployment settings | `manage.py check --deploy` with production-like settings (`DJANGO_DEBUG` off, a real secret key and MFA key) | 2 warnings: findings F5 and F6 |
| Access to every route | `manage.py view_access` (module `api/access_inventory.py`); test `api.tests_security` keeps the list clean. A check counts only when the view's own code calls it (read from its syntax tree, not its text); "own account" views are listed by name | 148 routes, none without an access check |
| Frontend dependencies | `npm audit --omit=dev` | 0 vulnerabilities |
| Python dependencies | `pip-audit -r requirements.txt`, run in a separate environment | No known vulnerabilities |
| File upload and download paths, tokens, sessions, headers, raw SQL, HTML output, committed secrets | Code review | Findings F1–F4 and F7–F9; the rest is listed under "Passed" |

### Access to the routes

| Access check | Routes |
|--------------|-------:|
| Deal: the user must be able to see the deal; changes also need edit rights (`get_deal`) | 71 |
| Administrator: the brands the user administers (`admin_orgs` and the helpers built on it) | 16 |
| Owner only (`require_owner`) | 23 |
| Seller's secure link: the token is checked before the view runs (`seller_view`) | 10 |
| The user's own account (notifications, settings, MFA, the Fathom connection and calls), listed by name in `OWN_ACCOUNT` | 15 |
| Listing examples (`require_reference_access`) | 2 |
| Public by design: sign-in, sign-out, password reset, "who is signed in", unknown API paths, the health check, Fathom's signed webhook | 8 |
| Staff only (`staff_member_required`): the reference pages under `references/` | 2 |
| Django admin site (`admin/`, staff accounts only; finding F2) | 1 |

## Findings

Severity is what the finding allows an attacker to do if nothing else stops them.

| # | Severity | Finding | Proposed fix | Status |
|---|----------|---------|--------------|--------|
| F1 | High | Nothing limits sign-in attempts. The same applies to the 6-digit MFA code at sign-in and when MFA is turned off. Passwords and codes can be guessed without limit. | Count failures per account and per IP address in the database: after 5 failures, wait 15 minutes. Allow at most 5 code tries per code window. Record each lock-out in the audit trail and show a clear message. | **Proposed, needs approval** (new model, settings and tests) |
| F2 | Medium | The Django admin (`/admin/`) can be reached from the internet with a password only. The app's MFA does not cover it, and admin users can read and change every record. | Pick one: limit `/admin/` to known IP addresses at the proxy; ask for the same TOTP code at admin sign-in; or switch the admin off in production. | **Proposed, needs approval** |
| F3 | Medium | No role has to use MFA: `MFA_REQUIRED_ROLES` is empty and waits for the client's decision. | Set `MFA_REQUIRED_ROLES=owner,admin` in production, then decide about brokers. | **Client decision** (Q6 in `DECISION_LOG.md`) |
| F4 | Medium | The Railway Postgres database has a public TCP proxy (`DATABASE_PUBLIC_URL`). It was used for the schema repair. The database can be reached from the internet with its password. | Remove the public proxy in Railway once the repair is finished. The app uses the private network address. | **Proposed** (Railway setting, made by you) |
| F5 | Low | `SECURE_SSL_REDIRECT` is off (Django warning W008). Railway's edge serves HTTPS, and HSTS (1 year, subdomains included) keeps browsers on HTTPS after their first visit. Turning the redirect on would have broken Railway's plain-HTTP health check. | `/healthz/` is now exempt from the redirect (`SECURE_REDIRECT_EXEMPT`, test `api.tests_security`). Set `DJANGO_SECURE_SSL_REDIRECT=1` on Railway. | **Prepared**; the Railway setting is made by you |
| F6 | Info | `SECURE_HSTS_PRELOAD` is not set (Django warning W021). | Submit to the browser preload list only once every subdomain is HTTPS-only. | No change |
| F7 | Low | Sessions last Django's default of 2 weeks. | End a session after 12 hours without activity (`SESSION_COOKIE_AGE`, `SESSION_SAVE_EVERY_REQUEST`). | **Client decision** (convenience versus risk; Q18 in `DECISION_LOG.md`) |
| F8 | Low | Continuous integration does not run a dependency audit. Both audits are clean today. | Add `npm audit --omit=dev` and `pip-audit` steps to `.github/workflows/ci.yml`. | **Proposed** |
| F9 | Low | Django's built-in account pages (`/accounts/...`) were served. They were an unused second sign-in and password-reset path, outside the app's email outbox and audit trail. | Removed from `config/urls.py`. Test `api.tests_security` checks they stay gone. | **Fixed** |

## Passed (no change needed)

- **Files.** Storage names are generated by the server; the uploaded name is never used as a path. Extensions come from an allow-list. Size limits apply per category, with a 25 MB cap. Downloads are sent as attachments after a check that the path stays inside the private media folder. Pictures are re-encoded without their metadata. `X-Content-Type-Options: nosniff` is set on every response.
- **Seller links.** The token is random and only its SHA-256 is stored. Links expire after 14 days and a new link revokes the old one. A picture is reachable only when it is placed in that interview. `Referrer-Policy: strict-origin-when-cross-origin` keeps the token out of other sites' logs.
- **Passwords.** Production uses PBKDF2, with at least 12 characters and Django's common-password check. "Forgot password" gives the same answer whether or not the email has an account. Reset links use Django's signed, expiring tokens.
- **Cookies and headers.** The session cookie is Secure, HttpOnly and SameSite=Lax. CSRF is enforced on the API. HSTS is set for 1 year including subdomains, and `X-Frame-Options` is DENY.
- **Secrets.** Production refuses to start without `DJANGO_SECRET_KEY` and `MFA_ENCRYPTION_KEY`. MFA secrets are encrypted at rest. No key-shaped strings were found in the repository's files.
- **Queries and HTML.** The only raw SQL is a constant (`SELECT version()`). Django templates escape their output. Email previews in the admin console are shown in a fully sandboxed frame (`sandbox=""`), so their content cannot run scripts.

## Not covered

- Penetration testing.
- The Railway and Vercel account settings (members, tokens, audit logs).
- Backups at rest.
- Load and denial-of-service behaviour.

These are for the independent review.
