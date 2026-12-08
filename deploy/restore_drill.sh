#!/usr/bin/env bash
set -euo pipefail
# Caution: deliberately does NOT restore over production.
: "${RESTIC_REPOSITORY:?}"
: "${RESTIC_PASSWORD_FILE:?}"
: "${RESTORE_TARGET:?Must be a dedicated empty staging directory}"
if [[ "$RESTORE_TARGET" == '/' || -e "$RESTORE_TARGET" ]]; then echo 'Target must not exist and cannot be root' >&2; exit 2; fi
mkdir -m 0700 -p "$RESTORE_TARGET"
restic restore latest --target "$RESTORE_TARGET"
echo 'Files restored to staging target. Operator must now restore PostgreSQL to an isolated staging DB and verify hashes, app paths, access rules and tests.'
