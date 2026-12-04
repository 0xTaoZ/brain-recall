#!/bin/sh
# Hourly job: index new session lines, then commit any change to the brain's notes.
# Both steps are append-only: the index only grows, and git keeps every old version.
set -u
BRAIN="${BRAIN_ROOT:-$HOME/.agents}"
"$(dirname "$(readlink -f "$0")")/../bin/brain-recall" ingest
if [ -d "$BRAIN/.git" ]; then
  cd "$BRAIN" || exit 1
  git add -A
  git diff --cached --quiet || git commit -q -m "Snapshot $(date -u +%Y-%m-%dT%H:%MZ)"
fi
