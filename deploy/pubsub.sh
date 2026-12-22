#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Creates (or updates) the Pub/Sub resources TriageBot reads from. Safe to rerun.
#
#   PROJECT=example-project \
#   BOT_SERVICE_ACCOUNT=triagebot@example-project.iam.gserviceaccount.com \
#   FACTORY_SERVICE_ACCOUNT=factory@example-project.iam.gserviceaccount.com \
#   deploy/pubsub.sh
#
# Required: PROJECT, BOT_SERVICE_ACCOUNT (gets subscribe rights on the
# subscription only). Optional: FACTORY_SERVICE_ACCOUNT (gets publish-only
# rights on the topic).
set -euo pipefail

: "${PROJECT:?set PROJECT to the Google Cloud project ID}"
: "${BOT_SERVICE_ACCOUNT:?set BOT_SERVICE_ACCOUNT to the bot service account email}"
FACTORY_SERVICE_ACCOUNT="${FACTORY_SERVICE_ACCOUNT:-}"
SCHEMA=triagebot-events
TOPIC=triagebot-events
SUBSCRIPTION=triagebot
DEAD_LETTER_TOPIC=triagebot-events-dead-letter
DEAD_LETTER_SUBSCRIPTION=triagebot-events-dead-letter

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROTO="${ROOT}/proto/triagebot/v1/envelope.proto"

g() { gcloud pubsub "$@" --project "${PROJECT}"; }
die() { echo "pubsub.sh: $*" >&2; exit 1; }

# Succeeds if the resource exists, fails if it does not. Any other failure
# (authentication, permission, network) stops the script.
exists() {
  local err
  if err="$(g "$@" --format=none 2>&1 >/dev/null)"; then
    return 0
  fi
  if grep -Eqi 'NOT_FOUND|not found' <<<"${err}"; then
    return 1
  fi
  echo "${err}" >&2
  die "gcloud pubsub $* failed for a reason other than not found"
}

# Stops unless an existing resource is bound to what this script would create.
expect() {
  [[ "$2" == "$3" ]] || die "$1 is '$2', expected '$3'; fix or replace it"
}
value() { g "$1" describe "$2" --format="value($3)"; }

TOPIC_PATH="projects/${PROJECT}/topics/${TOPIC}"
DEAD_LETTER_TOPIC_PATH="projects/${PROJECT}/topics/${DEAD_LETTER_TOPIC}"

# Check everything that exists before changing anything.
have_topic=0 have_subscription=0 have_dead_letter_subscription=0
if exists topics describe "${TOPIC}"; then
  have_topic=1
  expect "topic ${TOPIC} schema" "$(value topics "${TOPIC}" schemaSettings.schema)" \
    "projects/${PROJECT}/schemas/${SCHEMA}"
  expect "topic ${TOPIC} encoding" "$(value topics "${TOPIC}" schemaSettings.encoding)" JSON
fi
if exists subscriptions describe "${SUBSCRIPTION}"; then
  have_subscription=1
  expect "subscription ${SUBSCRIPTION} topic" "$(value subscriptions "${SUBSCRIPTION}" topic)" \
    "${TOPIC_PATH}"
  # Ordering cannot be turned on later. gcloud prints a true flag as "True".
  ordering="$(value subscriptions "${SUBSCRIPTION}" enableMessageOrdering | tr '[:upper:]' '[:lower:]')"
  expect "subscription ${SUBSCRIPTION} message ordering" "${ordering}" true
fi
if exists subscriptions describe "${DEAD_LETTER_SUBSCRIPTION}"; then
  have_dead_letter_subscription=1
  expect "subscription ${DEAD_LETTER_SUBSCRIPTION} topic" \
    "$(value subscriptions "${DEAD_LETTER_SUBSCRIPTION}" topic)" "${DEAD_LETTER_TOPIC_PATH}"
fi

# The topic's schema is the repo's protobuf Envelope, JSON-encoded.
if ! exists schemas describe "${SCHEMA}"; then
  g schemas create "${SCHEMA}" --type=protocol-buffer --definition-file="${PROTO}"
fi
if ! exists topics describe "${DEAD_LETTER_TOPIC}"; then
  g topics create "${DEAD_LETTER_TOPIC}"
fi
if (( ! have_topic )); then
  g topics create "${TOPIC}" --schema="${SCHEMA}" --message-encoding=json
fi

# Keeps dead-lettered messages so an operator can inspect them. Nothing pulls
# from it between incidents, so it must not expire when idle.
if (( have_dead_letter_subscription )); then
  g subscriptions update "${DEAD_LETTER_SUBSCRIPTION}" --expiration-period=never
else
  g subscriptions create "${DEAD_LETTER_SUBSCRIPTION}" --topic="${DEAD_LETTER_TOPIC}" \
    --expiration-period=never
fi

SETTINGS=(
  --min-retry-delay=10s --max-retry-delay=600s
  --dead-letter-topic="${DEAD_LETTER_TOPIC_PATH}"
  --max-delivery-attempts=20
  --expiration-period=never
)
if (( have_subscription )); then
  g subscriptions update "${SUBSCRIPTION}" "${SETTINGS[@]}"
else
  g subscriptions create "${SUBSCRIPTION}" --topic="${TOPIC}" \
    --enable-message-ordering "${SETTINGS[@]}"
fi

# Dead-lettering is done by the Pub/Sub service agent: it publishes to the
# dead-letter topic and acknowledges on the subscription.
PROJECT_NUMBER="$(gcloud projects describe "${PROJECT}" --format=value\(projectNumber\))"
PUBSUB_AGENT="serviceAccount:service-${PROJECT_NUMBER}@gcp-sa-pubsub.iam.gserviceaccount.com"
g topics add-iam-policy-binding "${DEAD_LETTER_TOPIC}" \
  --member="${PUBSUB_AGENT}" --role=roles/pubsub.publisher >/dev/null
g subscriptions add-iam-policy-binding "${SUBSCRIPTION}" \
  --member="${PUBSUB_AGENT}" --role=roles/pubsub.subscriber >/dev/null

# The bot pulls from its subscription and nothing else.
g subscriptions add-iam-policy-binding "${SUBSCRIPTION}" \
  --member="serviceAccount:${BOT_SERVICE_ACCOUNT}" \
  --role=roles/pubsub.subscriber >/dev/null

# The factory side publishes to the topic and nothing else.
if [[ -n "${FACTORY_SERVICE_ACCOUNT}" ]]; then
  g topics add-iam-policy-binding "${TOPIC}" \
    --member="serviceAccount:${FACTORY_SERVICE_ACCOUNT}" \
    --role=roles/pubsub.publisher >/dev/null
fi
