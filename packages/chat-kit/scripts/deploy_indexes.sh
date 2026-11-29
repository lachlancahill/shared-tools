#!/usr/bin/env bash
#
# Create the Firestore composite indexes the kit's queries need, in one app's database.
#
# Firestore needs a composite index for any query that filters on one field and orders
# by another; without it the query fails at runtime (a 500 on the chat page that works
# locally against a small dataset: chat research/debug/2026-07-18). The queries are the
# kit's, so the list is too: every app runs this against its own database before its
# first deploy on the kit.
#
# Usage: deploy_indexes.sh <project> <database>
# Safe to re-run: an index that exists is reported and skipped. It never prunes.
set -euo pipefail

PROJECT="$1"
DATABASE="$2"

create_index() {
  local description="$1"; shift
  echo "--- ${description}"
  gcloud firestore indexes composite create --project="${PROJECT}" \
    --database="${DATABASE}" "$@" --async 2>&1 | tail -1 || echo "  (already exists, or failed: see above)"
}

# data/conversations.py: every chat of a user, newest first (the search palette's names).
create_index "conversations: user_id + updated_at" \
  --collection-group=conversations \
  --field-config=field-path=user_id,order=ascending \
  --field-config=field-path=updated_at,order=descending

# data/conversations.py: the sidebar (project_id == null) and a project's own chats.
create_index "conversations: user_id + project_id + updated_at" \
  --collection-group=conversations \
  --field-config=field-path=user_id,order=ascending \
  --field-config=field-path=project_id,order=ascending \
  --field-config=field-path=updated_at,order=descending

echo
echo "Index builds are asynchronous; a query against a CREATING index still fails. Now:"
gcloud firestore indexes composite list --project="${PROJECT}" \
  --database="${DATABASE}" --format='value(name,state)' | sed 's/^/  /'
