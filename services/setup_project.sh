#!/usr/bin/env bash
#
# Create the shared-services project once (research/0008 D2): billing, the APIs the
# services need, an image repository that cleans itself up, and a budget alert.
# Safe to run again: each step checks before it creates.
#
# Usage: ./services/setup_project.sh
set -euo pipefail
source "$(dirname "$0")/config.sh"

if ! gcloud projects describe "${PROJECT}" >/dev/null 2>&1; then
  gcloud projects create "${PROJECT}" --name="shared-services"
fi
gcloud billing projects link "${PROJECT}" --billing-account="${BILLING_ACCOUNT}" >/dev/null

gcloud services enable --project="${PROJECT}" \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  secretmanager.googleapis.com \
  iam.googleapis.com \
  billingbudgets.googleapis.com

if ! gcloud artifacts repositories describe "${AR_REPO}" --location="${REGION}" \
  --project="${PROJECT}" >/dev/null 2>&1; then
  gcloud artifacts repositories create "${AR_REPO}" --repository-format=docker \
    --location="${REGION}" --project="${PROJECT}"
fi
# Every deploy pushes an image; keep the recent ones and anything tagged keep-*.
gcloud artifacts repositories set-cleanup-policies "${AR_REPO}" --location="${REGION}" \
  --project="${PROJECT}" --policy="$(dirname "$0")/artifact-cleanup-policy.json" --quiet >/dev/null

# Scale-to-zero services should cost cents; a runaway caller is what this catches.
# The budget API's quota is charged to this project, not whichever gcloud has selected.
if ! gcloud billing budgets list --billing-account="${BILLING_ACCOUNT}" \
  --billing-project="${PROJECT}" \
  --format="value(displayName)" | grep -qx "${PROJECT}"; then
  gcloud billing budgets create --billing-account="${BILLING_ACCOUNT}" \
    --billing-project="${PROJECT}" --display-name="${PROJECT}" --budget-amount="${BUDGET_AMOUNT}" \
    --filter-projects="projects/${PROJECT}" \
    --threshold-rule=percent=0.5 --threshold-rule=percent=1.0
fi
