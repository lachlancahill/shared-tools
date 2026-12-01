#!/usr/bin/env bash
#
# Build and deploy one code execution service (chat-kit's sandbox, research/0007 D7).
#
# One implementation: workspace services run beside their apps; the shared web
# deployment has neither workspace access nor code endpoints.
#
# Usage:
#   ./services/sandbox/deploy.sh PROJECT REGION SERVICE CALLERS BUCKET EGRESS [--bootstrap]
#
#   PROJECT         the app's GCP project
#   REGION          where the app runs; the sandbox runs beside it
#   SERVICE         this sandbox's Cloud Run service name
#   CALLERS         a local Cloud Run service name or comma-separated service account emails
#   BUCKET          the app's workspace bucket (no gs://), or `-` for the shared web service
#   EGRESS          `open`: model code reaches the internet (and fetch_url, browse).
#                   `off`: it reaches nothing but Google's APIs, for an app whose
#                   workspaces hold data that must not leave (research/0007 D7)
#
# The service is reachable by IAM alone: `--no-allow-unauthenticated` and an ID token
# the app mints (`chat_kit/sandbox.py`). Its own account holds nothing: each request
# brings a token scoped to one workspace's prefix of the bucket.
set -euo pipefail
cd "$(dirname "$0")"

if [[ $# -lt 6 ]]; then
  sed -n '2,24p' "$0" >&2
  exit 1
fi
PROJECT="$1"
REGION="$2"
SERVICE="$3"
IFS=, read -ra CALLERS <<< "$4"
WORKSPACE_BUCKET="$5"
EGRESS="$6"
BOOTSTRAP="${7:-}"
WEB_ONLY=false
if [[ "${WORKSPACE_BUCKET}" == "-" ]]; then
  if [[ "${EGRESS}" != "open" ]]; then
    echo "The web-only service requires open egress." >&2
    exit 1
  fi
  WEB_ONLY=true
  WORKSPACE_BUCKET=""
fi

CALLER_ACCOUNTS=()
for caller in "${CALLERS[@]}"; do
  if [[ "${caller}" != *@* ]]; then
    caller="$(gcloud run services describe "${caller}" --project="${PROJECT}" \
      --region="${REGION}" --format='value(spec.template.spec.serviceAccountName)')"
  fi
  if [[ "${caller}" != *@*.gserviceaccount.com ]]; then
    echo "Invalid caller service account: ${caller}" >&2
    exit 1
  fi
  CALLER_ACCOUNTS+=("${caller}")
done
if [[ ${#CALLER_ACCOUNTS[@]} -eq 0 ]]; then
  echo "At least one caller service account is required." >&2
  exit 1
fi

# One conversation per instance, so this is also the cap on concurrent code users:
# a cost circuit-breaker on the most expensive thing an app runs.
MAX_INSTANCES=3
SANDBOX_SA="chat-sandbox@${PROJECT}.iam.gserviceaccount.com"
# Egress off is Direct VPC egress for all traffic into a network of the sandbox's own with
# no route out: no Cloud NAT and no firewall rule, so nothing public answers. Private Google
# Access on its subnet keeps Cloud Storage, which the sandbox reads each workspace from with
# its scoped token. Created by --bootstrap; a /26 is what Direct VPC egress asks for.
NETWORK="chat-sandbox"
SUBNET="chat-sandbox"
SUBNET_RANGE="10.8.0.0/26"

case "${EGRESS}" in
  open) NETWORK_ANNOTATIONS="" ;;
  off)
    NETWORK_ANNOTATIONS="        run.googleapis.com/network-interfaces: '[{\"network\":\"${NETWORK}\",\"subnetwork\":\"${SUBNET}\"}]'
        run.googleapis.com/vpc-access-egress: all-traffic"
    ;;
  *)
    echo "EGRESS must be open or off, not '${EGRESS}'." >&2
    exit 1
    ;;
esac

if [[ "${BOOTSTRAP}" == "--bootstrap" ]]; then
  echo "Creating the service account and, for workspace deployments, the bucket..."
  gcloud iam service-accounts describe "${SANDBOX_SA}" --project="${PROJECT}" >/dev/null 2>&1 ||
    gcloud iam service-accounts create chat-sandbox --project="${PROJECT}" \
      --display-name="Code execution service" \
      --description="Runs model-authored code. Holds no keys and no grants."
  if [[ "${WEB_ONLY}" == "false" ]]; then
    gcloud storage buckets describe "gs://${WORKSPACE_BUCKET}" --project="${PROJECT}" >/dev/null 2>&1 ||
      gcloud storage buckets create "gs://${WORKSPACE_BUCKET}" --project="${PROJECT}" \
        --location="${REGION}" --uniform-bucket-level-access
  fi
fi

if [[ "${EGRESS}" == "off" && "${BOOTSTRAP}" == "--bootstrap" ]]; then
  gcloud services enable compute.googleapis.com --project="${PROJECT}"
  gcloud compute networks describe "${NETWORK}" --project="${PROJECT}" >/dev/null 2>&1 ||
    gcloud compute networks create "${NETWORK}" --project="${PROJECT}" --subnet-mode=custom
  gcloud compute networks subnets describe "${SUBNET}" --project="${PROJECT}" \
    --region="${REGION}" >/dev/null 2>&1 ||
    gcloud compute networks subnets create "${SUBNET}" --project="${PROJECT}" \
      --network="${NETWORK}" --region="${REGION}" --range="${SUBNET_RANGE}" \
      --enable-private-ip-google-access
fi

if [[ "${EGRESS}" == "off" ]]; then
  # Checked, not assumed: a NAT on this network would quietly turn egress back on.
  if [[ -n "$(gcloud compute routers list --project="${PROJECT}" --regions="${REGION}" \
      --filter="network~/${NETWORK}$ AND nats:*" --format='value(name)')" ]]; then
    echo "ERROR: a Cloud NAT serves network ${NETWORK} in ${REGION}; egress would not be off." >&2
    exit 1
  fi
  gcloud compute networks subnets update "${SUBNET}" --project="${PROJECT}" --region="${REGION}" \
    --enable-private-ip-google-access --quiet >/dev/null
fi

# --- Build, into the repository Cloud Run's source deploys already create ---
AR_HOST="${REGION}-docker.pkg.dev"
gcloud artifacts repositories describe cloud-run-source-deploy --project="${PROJECT}" \
  --location="${REGION}" >/dev/null 2>&1 ||
  gcloud artifacts repositories create cloud-run-source-deploy --project="${PROJECT}" \
    --location="${REGION}" --repository-format=docker
IMAGE="${AR_HOST}/${PROJECT}/cloud-run-source-deploy/${SERVICE}:$(date +%Y%m%d-%H%M%S)"
echo "Building ${IMAGE}..."
gcloud builds submit . --project="${PROJECT}" --tag="${IMAGE}" --quiet

# --- Shape: the whole service, declaratively (service.yaml) ---
RENDERED="$(mktemp)"
ANNOTATIONS="$(mktemp)"
trap 'rm -f "${RENDERED}" "${ANNOTATIONS}"' EXIT
printf '%s' "${NETWORK_ANNOTATIONS}" > "${ANNOTATIONS}"
# The network lines, or none, in place of the placeholder line: awk reads them from a file,
# because a value it is handed with -v may not hold a newline.
awk -v file="${ANNOTATIONS}" '
  /__NETWORK_ANNOTATIONS__/ { while ((getline line < file) > 0) print line; next }
  { print }
' service.yaml | sed \
  -e "s|__SERVICE__|${SERVICE}|g" \
  -e "s|__REGION__|${REGION}|g" \
  -e "s|__MAX_INSTANCES__|${MAX_INSTANCES}|g" \
  -e "s|__SANDBOX_SA__|${SANDBOX_SA}|g" \
  -e "s|__SANDBOX_IMAGE__|${IMAGE}|g" \
  -e "s|__WORKSPACE_BUCKET__|${WORKSPACE_BUCKET}|g" \
  -e "s|__WEB_ONLY__|${WEB_ONLY}|g" > "${RENDERED}"
if grep -q '__[A-Z_]*__' "${RENDERED}"; then
  echo "ERROR: unrendered placeholders remain:" >&2
  grep -o '__[A-Z_]*__' "${RENDERED}" | sort -u >&2
  exit 1
fi
gcloud run services replace "${RENDERED}" --project="${PROJECT}" --region="${REGION}" --quiet

# --- Access: re-asserted on every deploy, because `services replace` leaves IAM alone ---
gcloud run services remove-iam-policy-binding "${SERVICE}" --project="${PROJECT}" \
  --region="${REGION}" --member="allUsers" --role="roles/run.invoker" --quiet >/dev/null 2>&1 || true
for caller in "${CALLER_ACCOUNTS[@]}"; do
  gcloud run services add-iam-policy-binding "${SERVICE}" --project="${PROJECT}" \
    --region="${REGION}" --member="serviceAccount:${caller}" --role="roles/run.invoker" \
    --quiet >/dev/null
  echo "Invoker: ${caller}"
done

URL="$(gcloud run services describe "${SERVICE}" --project="${PROJECT}" --region="${REGION}" \
  --format='value(status.url)')"
echo "Deployed ${SERVICE} (egress ${EGRESS}): ${URL}"
if [[ "${WEB_ONLY}" == "true" ]]; then
  echo "Give the apps WEB_TOOLS_BASE_URL=${URL}."
  exit 0
fi

# The sandbox's own account holds nothing on the bucket, or model code could mint its
# token and read every workspace. The app holds object admin, so deleting a
# conversation deletes its files; and deleted means deleted, so soft delete is off.
gcloud storage buckets remove-iam-policy-binding "gs://${WORKSPACE_BUCKET}" \
  --member="serviceAccount:${SANDBOX_SA}" --role="roles/storage.objectAdmin" --quiet \
  >/dev/null 2>&1 || true
if gcloud storage buckets get-iam-policy "gs://${WORKSPACE_BUCKET}" --format=json |
    grep -q "serviceAccount:${SANDBOX_SA}"; then
  echo "ERROR: ${SANDBOX_SA} still holds a role on gs://${WORKSPACE_BUCKET}." >&2
  exit 1
fi
gcloud storage buckets update "gs://${WORKSPACE_BUCKET}" --clear-soft-delete --quiet >/dev/null
for caller in "${CALLER_ACCOUNTS[@]}"; do
  gcloud storage buckets add-iam-policy-binding "gs://${WORKSPACE_BUCKET}" \
    --member="serviceAccount:${caller}" --role="roles/storage.objectAdmin" --quiet >/dev/null
done
echo "Give the app SANDBOX_BASE_URL=${URL} and WORKSPACE_BUCKET=${WORKSPACE_BUCKET}."
