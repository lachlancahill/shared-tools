#!/usr/bin/env bash
#
# Call a deployed NZ law service as an app would, with your own identity token
# (a project owner may invoke it): health, a read, a search, a check. Read-only;
# no semantic search, so it costs nothing.
#
# Usage: ./services/nz-law/smoke.sh testing | production
set -euo pipefail
source "$(dirname "$0")/../config.sh"
SERVICE="nz-law"
if [[ "${1:-testing}" == "testing" ]]; then SERVICE="nz-law-testing"; fi
URL="$(gcloud run services describe "${SERVICE}" --project="${PROJECT}" --region="${REGION}" \
  --format='value(status.url)')"
TOKEN="$(gcloud auth print-identity-token)"
call() {
  curl -sS --fail-with-body -w '\n[%{http_code} in %{time_total}s]\n' \
    -H "Authorization: Bearer ${TOKEN}" -H "NZ-Law-API: 1" -H "Content-Type: application/json" "$@"
}

echo "== ${URL}"
call "${URL}/health"
call "${URL}/v1/tools/nz_read" -d '{"citation": "HCR r 8.4"}' | head -c 400; echo
call "${URL}/v1/tools/nz_keyword_search" -d '{"query": "\"natural justice\"", "limit": 2}' |
  head -c 400; echo
call "${URL}/v1/check" -d '{"messages": [{"role": "assistant", "content": "See Hansen v R [2007] NZSC 7 at [104] and NZBORA s 5."}]}' |
  head -c 600; echo
echo "== a call without the version header must be refused (409)"
curl -sS -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer ${TOKEN}" \
  -X POST -H "Content-Type: application/json" -d '{"citation": "r 8.4"}' "${URL}/v1/tools/nz_read"
