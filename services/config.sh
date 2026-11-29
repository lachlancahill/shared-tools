# Names shared by the deploy scripts of every shared service. Sourced, not run.
#
# The shared-services project (research/0008 D2) holds services that several of
# Lachlan's personal apps call. Never the clinic app's: its data stays in its project.

PROJECT="shared-services-lc"
# us-central1: beside the NZ corpus bucket and every app that calls these services.
REGION="us-central1"
# The open billing account the other personal projects use, looked up rather than
# written here: this repository is public.
BILLING_ACCOUNT="$(gcloud billing accounts list --filter=open=true --format='value(name.basename())' --limit=1)"
AR_REPO="services"
AR_HOST="${REGION}-docker.pkg.dev"
# The monthly budget, in the billing account's currency (NZD). Billing emails the
# account's admins at half and all of it.
BUDGET_AMOUNT="20NZD"
