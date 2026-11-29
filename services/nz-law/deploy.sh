#!/usr/bin/env bash
#
# Build and deploy the NZ law service (research/0008).
#
# Usage:
#   ./services/nz-law/deploy.sh testing                # serves chat-testing
#   ./services/nz-law/deploy.sh production             # serves chat and legal-assistant
#   ./services/nz-law/deploy.sh testing --bootstrap    # also its account, grants and secret
#
# Built from a clean, committed tree and tagged with its commit, so a running revision
# names the shared-tools commit its apps must pin (the API version must match).
set -euo pipefail
cd "$(dirname "$0")/../.."
source services/config.sh

TARGET="${1:-testing}"
BOOTSTRAP="${2:-}"

SA="nz-law@${PROJECT}.iam.gserviceaccount.com"
CORPUS_BUCKET="gs://nca-tutor-lc-corpus"
# The apps' runtime accounts. Chat's testing and production share one account.
CHAT_SA="chat-app@lachlancahill-com.iam.gserviceaccount.com"
LEGAL_SA="legal-app@nca-tutor-lc.iam.gserviceaccount.com"

case "${TARGET}" in
  production)
    SERVICE="nz-law"
    CALLERS=("${CHAT_SA}" "${LEGAL_SA}")
    ;;
  testing)
    SERVICE="nz-law-testing"
    CALLERS=("${CHAT_SA}")
    ;;
  *)
    echo "Unknown target '${TARGET}'. Use: production | testing" >&2
    exit 1
    ;;
esac

if [[ -n "$(git status --porcelain)" ]]; then
  echo "Commit first: the image is tagged with the commit it was built from." >&2
  exit 1
fi
COMMIT="$(git rev-parse --short=12 HEAD)"

# --- Once: the service's own account, its read grant on the corpus, its key ---
#
# The account holds exactly two things: read access to the corpus bucket (granted in
# nca-tutor-lc, which owns it) and the DeepInfra key for semantic search. It is not
# chat's or legal's account, so neither app's other grants reach this service.
if [[ "${BOOTSTRAP}" == "--bootstrap" ]]; then
  if ! gcloud iam service-accounts describe "${SA}" --project="${PROJECT}" >/dev/null 2>&1; then
    gcloud iam service-accounts create nz-law --project="${PROJECT}" \
      --display-name="NZ law service"
  fi
  gcloud storage buckets add-iam-policy-binding "${CORPUS_BUCKET}" \
    --member="serviceAccount:${SA}" --role=roles/storage.objectViewer --condition=None >/dev/null
  if ! gcloud secrets describe DEEPINFRA_API_KEY --project="${PROJECT}" >/dev/null 2>&1; then
    # The same DeepInfra account as the legal app, copied without printing it.
    gcloud secrets versions access latest --secret=DEEPINFRA_API_KEY --project=nca-tutor-lc |
      gcloud secrets create DEEPINFRA_API_KEY --project="${PROJECT}" --data-file=-
  fi
  gcloud secrets add-iam-policy-binding DEEPINFRA_API_KEY --project="${PROJECT}" \
    --member="serviceAccount:${SA}" --role=roles/secretmanager.secretAccessor >/dev/null
fi

IMAGE="${AR_HOST}/${PROJECT}/${AR_REPO}/nz-law:${COMMIT}"
gcloud builds submit . --project="${PROJECT}" --region="${REGION}" \
  --config=services/nz-law/cloudbuild.yaml --substitutions="_IMAGE=${IMAGE}" --quiet

# gen2 and 2 GiB: LanceDB was measured on gen2, and a reload briefly holds two
# snapshots (1.2 GiB peak, chat research/0062). 2 vCPU keeps search quick under the
# eight threads one instance serves. The startup probe passes only once the snapshot
# is loaded, so no request reaches an instance without one. min 0: idle costs nothing.
gcloud run deploy "${SERVICE}" --project="${PROJECT}" --region="${REGION}" \
  --image="${IMAGE}" --service-account="${SA}" \
  --execution-environment=gen2 --cpu=2 --memory=2Gi --cpu-boost \
  --startup-probe=httpGet.path=/healthz,periodSeconds=5,timeoutSeconds=5,failureThreshold=36 \
  --min-instances=0 --max-instances=3 --concurrency=8 --timeout=300 \
  --set-secrets=DEEPINFRA_API_KEY=DEEPINFRA_API_KEY:latest \
  --set-env-vars=LOG_LEVEL=INFO \
  --labels=commit="${COMMIT}" \
  --no-allow-unauthenticated --ingress=all --quiet

# Only the apps may call it. `--no-allow-unauthenticated` keeps allUsers off; each
# caller's account gets run.invoker on this service alone.
for caller in "${CALLERS[@]}"; do
  gcloud run services add-iam-policy-binding "${SERVICE}" --project="${PROJECT}" \
    --region="${REGION}" --member="serviceAccount:${caller}" --role=roles/run.invoker \
    --quiet >/dev/null
done

gcloud run services describe "${SERVICE}" --project="${PROJECT}" --region="${REGION}" \
  --format='value(status.url)'
