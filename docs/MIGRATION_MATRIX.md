# Migration matrix: existing React/Express/MongoDB → Django/PostgreSQL

| Current area | Target | Work remaining |
|---|---|---|
| ReactJS/Vite screens | Retain or selectively replace with Django templates | Existing files preserved in `legacy_react_client/`; update session/CSRF API client, endpoints, end-to-end tests |
| Express cookie auth | Django secure sessions/RBAC | Object-level authorization, seller scoped tokens, audit and revocation still needed |
| Mongo `Deal` | PostgreSQL `Deal`, `Brokerage` | Map all fields, convert nested interview/financial/listing arrays to relational normalized tables |
| Mongo listing references | `ListingReference` JSONB with original source hashes | 50-example import command included; **original Word files remain separate** |
| Uploaded files | private filesystem/object storage + source hash | Malware scanning, quotas, retention, signed download controls, validated restore |
| Interview editing | Django interview modules + React or Django template UI | Autosave API, version conflicts, seller response tracking, real DOCX round trip |
| Financials | referenced values, reconciliations, approved evidence | CSV/XLSX import, cross-statement reconciliation, adjustments, blockers |
| CIM | layout templates + render worker + source-provenance and QC | PPTX/PDF production and full-image QA; independent Principal Editor |
| Listing and admin launch | approved versioned copy + Google Sheets integration | API permissions, compare-and-swap slot reservation, published status verification |
| Email | durable outbox + dedupe provider | Provider integration and delivery reconciliation |
| Background operations | Celery + Redis + DB checkpoints | Implement adapters and recovery E2E |
| Infrastructure | isolated single DigitalOcean Droplet | Build server, apply hardening, private backups, systemd, HTTPS, deploy and restore drill |

## Recommended order
1. DB schema and 50-example import in isolated staging; migration smoke tests.
2. Account and object authorization; test cross-deal access.
3. Broker intake and seller interview endpoints, same-origin React/Template migration.
4. Provenance and financial evidence gates.
5. Celery jobs and upload/restore; email outbox with provider idempotency.
6. PPTX/PDF render + QC + workflow orchestration.
7. Listing calendar integration, reminders, approvals, relaunch.
8. End-to-end authorization, integrity, backup/restore and rollback acceptance in staging; deploy behind protected production release gate.

Historical Mongo schema/data should be extracted only from an authorized environment with secrets removed; no live MongoDB database was available to migrate in this session.
