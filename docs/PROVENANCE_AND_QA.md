# Provenance, slide engine and editor quality gates

## Source records
Each input has source class (seller interview, accountant statement, SEC/web source etc.), content SHA-256, capture timestamp, company/period scope, page/paragraph/line locator, verification state and a role-authorized reviewer. Every `Fact` links to an approved source; unsupported facts never graduate to published state. Financial line items must additionally map to period, currency, source worksheet/cell, normalized units, adjustments and reconciliation formula. Each derived metric retains its full input graph; do not silently resolve conflicts.

## Controlled document lifecycle
Intake -> extracted candidate facts -> source verification -> approved facts -> broker-reviewed narrative -> layout selection -> draft PPTX -> page rendering -> geometry checks -> actual slide image evaluation -> independent Principal Editor decision -> broker approval -> locked version. Version numbers and source snapshots cannot be overwritten. A correction produces a new version. All critical findings prevent approval and delivery.

## Slide engine
- Start with reusable editable templates for cover, investment highlights, market, operations, financial tables, growth, risks, appendix.
- Use python-pptx or equivalent to generate editable objects. Export every slide to a full-resolution image via a controlled headless renderer on a worker; compare rendered bounding areas, detect clipping, overflow and missing media deterministically. Check fonts, colors and contrast; preserve layout specifications.
- Separate optional premium vision critique for difficult slide issues or subjective editorial fit. Use approved data-protection terms. The editor reviews actual rendered pages, not XML alone.
- `dealhack/services/layout.py` only implements initial deterministic geometry checks; **no actual full slide renderer or editor agent is included yet**. `enforce_publishable` intentionally rejects a CIM without rendered pages and review status.

## Email idempotency
Use `OutboundMessage.idempotency_key` unique per deal+document_version+recipient+email_kind. Begin with transactionally persisted outbound intent; worker calls an email provider supporting idempotency keys, records provider acceptance/ID, and later records verified open/submission independently. If a timeout leaves unknown provider state, **do not automatically resend** without provider lookup/reconciliation. True exactly-once delivery cannot be guaranteed by local DB transactions alone. The starter does not send email.

## Job checkpoints
Persist job state after each expensive step (source fetched, extracted, verified, slide master selected, each slide generated, slide images rendered, editor QA complete, artifact stored). Celery task redelivery must check the durable checkpoint and content hash, never blindly repeat destructive work. On lease expiry only retry with bounded attempts, unique keys and alerting. The starter currently blocks actual external jobs with a visible error rather than marking them successful.
