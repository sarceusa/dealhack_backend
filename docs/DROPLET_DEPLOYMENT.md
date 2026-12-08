# Isolated DigitalOcean Droplet — production deployment runbook

**This is a plan, not a claim of a hardened, deployed Droplet.** Platform-specific choices need infrastructure owner review.

## Isolation and secure baseline
1. Create a **dedicated** DigitalOcean project/VPC and Ubuntu 24.04 LTS Droplet with no Sonic Wake integration, accounts, data volumes, token, env vars, logs, filesystem, bucket, DB, runtime or backup destination. Restrict DigitalOcean project access to named operators.
2. Enable DigitalOcean Cloud Firewall: inbound `443/tcp` public; `80/tcp` only if needed for HTTP→HTTPS and ACME; `22/tcp` only from fixed admin IPs or VPN. No internet-facing PostgreSQL `5432` or Redis `6379`. Apply corresponding host firewall rules.
3. Disable SSH root login and password auth, use key-based non-root sudo account with MFA on DigitalOcean/GitHub. Patch OS via unattended security updates. Time sync and disk alerts. Disable unused services.
4. Create dedicated Unix `dealhack` service user with no login shell; `umask 077`; private storage `0700` outside web root; DB role scoped only to DealHack DB. Separate environment file readable only by service user (0400); preferably deploy secrets via approved secret store; do not commit any secret.
5. Install Nginx + approved TLS certificate automation; enforce HTTPS, HSTS after validated TLS, strict cookies, request limits and forwarded header trust only from local reverse proxy. Avoid permissive CORS; React and Django share same origin. Scan dependencies, uploads and OS packages.
6. Use Gunicorn systemd unit, Celery worker unit and separate scheduler/beat unit; service restart policy, start-order dependencies, graceful shutdown, memory/cpu constraints and logs without confidential payloads. Keep Redis/PostgreSQL restricted to loopback or Unix sockets. Monitor free disk, DB capacity, queue age and failed jobs.
7. Use staging environment with same OS/packages/service configurations, distinct credentials, datasets, bucket, hostname, DB and network. Never copy production confidential source to staging without approved sanitization.

## GitHub controls
- One private, version-controlled DealHack GitHub repository; protect `main` (no force-push/delete, mandatory PR, minimum two reviewers for security/infra modifications, required unit/integration/security checks, stale-review dismissal). Use CODEOWNERS for backend/infra/security.
- Store only source, safe fixtures and nonsecret configuration templates. Enable secret scanning/push protection and dependency update alerts if entitlement permits. Store deployment keys/tokens in a secure vault; use short-lived credentials where supported; do not print secrets in CI.
- CI: lint + migration consistency + dependency audit + unit tests + test DB migrations + E2E + restore simulation; signed artifacts/checksums and audited deployment approvals. Restrict production deployment workflow to protected branch/environment approvals.
- Rollback must include DB migration plan; backup before release; distinguish backward-compatible and irreversible migrations.

## Service lifecycle
Example systemd unit templates are under `deploy/systemd/`. Replace `/opt/dealhack` and paths with real installed, owner-reviewed paths. **Do not use these units until the app and OS are fully configured.**

## Environment parity checklist
`Python` release and pinned dependency lock, Django settings, PostgreSQL major version/collation/timezone, Redis persistence, Celery concurrency, Nginx size/timeouts, Node build output (if React retained), malware scanner, private media storage permissions, job settings, feature flags, email dry-run/real provider isolation, and backup encryption each must have staging-parity evidence.

## Sign-off before DNS cutover
Security approval, real DB migration tests, authorization tests for each role and cross-deal isolation, CSRF/cookie review, upload/restore test, email idempotency/reconciliation test, slide render QA, quota/rate limits, monitoring and full workflow E2E. No production data before these pass.
