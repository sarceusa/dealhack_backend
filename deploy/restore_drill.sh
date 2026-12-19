#!/usr/bin/env bash
set -euo pipefail
# Caution: deliberately does NOT restore over production.
# Once the operator has verified a restored copy (database, files, access rules, tests), record the drill for the
# launch gate (D67) as a separate step:  RECORD_DRILL=1 RESTORE_DRILL_FILE=/data/restore_drill.txt deploy/restore_drill.sh
if [ "${RECORD_DRILL:-}" = "1" ]; then : "${RESTORE_DRILL_FILE:?}"; date -u +%FT%TZ > "$RESTORE_DRILL_FILE"; echo "Drill recorded."; exit 0; fi
: "${RESTIC_REPOSITORY:?}"
: "${RESTIC_PASSWORD_FILE:?}"
: "${RESTORE_TARGET:?Must be a dedicated empty staging directory}"
if [[ "$RESTORE_TARGET" == '/' || -e "$RESTORE_TARGET" ]]; then echo 'Target must not exist and cannot be root' >&2; exit 2; fi
mkdir -m 0700 -p "$RESTORE_TARGET"
restic restore latest --target "$RESTORE_TARGET"
echo 'Files restored to staging target. Operator must now restore PostgreSQL to an isolated staging DB and verify hashes, app paths, access rules and tests.'
