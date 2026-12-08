#!/usr/bin/env bash
set -euo pipefail
: "${PGHOST:?PGHOST is required}"
: "${PGDATABASE:?PGDATABASE is required}"
: "${PGUSER:?PGUSER is required}"
: "${PRIVATE_MEDIA_ROOT:?PRIVATE_MEDIA_ROOT is required}"
: "${RESTIC_REPOSITORY:?RESTIC_REPOSITORY is required}"
: "${RESTIC_PASSWORD_FILE:?RESTIC_PASSWORD_FILE is required}"
command -v pg_dump >/dev/null
command -v restic >/dev/null
umask 077
TEMP_DIR=$(mktemp -d)
trap 'rm -rf "$TEMP_DIR"' EXIT
pg_dump -Fc -f "$TEMP_DIR/dealhack.dump"
# This operation needs an OWNER-CONFIGURED ENCRYPTED, OFF-DROPLET restic repository.
restic backup "$TEMP_DIR/dealhack.dump" "$PRIVATE_MEDIA_ROOT" --tag dealhack
restic check --read-data-subset=1/30
# Record success for the owner's System health page (BACKUP_STATUS_FILE in the app environment).
if [ -n "${BACKUP_STATUS_FILE:-}" ]; then date -u +%FT%TZ > "$BACKUP_STATUS_FILE"; fi
