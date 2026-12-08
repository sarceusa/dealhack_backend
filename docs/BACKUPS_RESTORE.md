# Backups and tested restore

A single Droplet disk snapshot is **not** sufficient for database point-in-time integrity or recoverable private documents. Use independent, encrypted, off-Droplet backups with documented retention.

## Backup process (design)
- Snapshot PostgreSQL with `pg_dump -Fc` into a private temporary directory; include the schema, data, migration state, object IDs and latest audit sequence.
- Back up the private file store **and** a manifest containing SHA-256 hashes and source-to-artifact mappings.
- Encrypt and upload both with a per-project restic repository or approved protected object storage using dedicated DealHack keys, credentials and bucket. Do not share Sonic Wake destinations.
- Use least-privilege backup credentials and limited retention/rotation; verify scheduled job exits and alert on failures. Keep the backup store outside the Droplet region/failure domain when the DR policy requires it.

## Restore rehearsal (mandatory before go-live)
1. Choose a recent immutable backup; record backup ID and timestamp.
2. Restore into an **isolated staging host** with a new database and separate storage directory. Never overwrite live data during a drill.
3. Run `pg_restore` and Django migrations/checks, validate referential integrity and row counts, verify at least a representative sample of source SHA-256s and exported DOCX/PPTX files.
4. Restart a staging worker; ensure jobs marked `succeeded` are not executed again. Reconcile pending outbox entries manually if their external provider status is ambiguous.
5. Re-run role/access, complete workflow and source-to-financial citation tests; document RTO, RPO, identified gaps, owners and corrective actions.
6. Date the drill, attach evidence, and only then mark recoverability verified.

### Starter scripts
See `deploy/backup.sh` and `deploy/restore_drill.sh`. They intentionally fail unless explicit environment variables and tools are configured. Neither has been executed on a live backup destination in this environment.
