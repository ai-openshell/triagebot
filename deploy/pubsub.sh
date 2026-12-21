#!/usr/bin/env bash
# SPDX-FileCopyrightText: Copyright (c) 2025-2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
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
# rights on the topic), and the names below.
set -euo pipefail

: "${PROJECT:?set PROJECT to the Google Cloud project ID}"
: "${BOT_SERVICE_ACCOUNT:?set BOT_SERVICE_ACCOUNT to the bot service account email}"
FACTORY_SERVICE_ACCOUNT="${FACTORY_SERVICE_ACCOUNT:-}"
SCHEMA="${SCHEMA:-triagebot-events}"
TOPIC="${TOPIC:-triagebot-events}"
SUBSCRIPTION="${SUBSCRIPTION:-triagebot}"
DEAD_LETTER_TOPIC="${DEAD_LETTER_TOPIC:-${TOPIC}-dead-letter}"
DEAD_LETTER_SUBSCRIPTION="${DEAD_LETTER_SUBSCRIPTION:-${TOPIC}-dead-letter}"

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

# The topic's schema is the repo's protobuf Envelope, JSON-encoded.
if ! exists schemas describe "${SCHEMA}"; then
  g schemas create "${SCHEMA}" --type=protocol-buffer --definition-file="${PROTO}"
fi

if ! exists topics describe "${DEAD_LETTER_TOPIC}"; then
  g topics create "${DEAD_LETTER_TOPIC}"
fi
if ! exists subscriptions describe "${DEAD_LETTER_SUBSCRIPTION}"; then
  # Keeps dead-lettered messages so an operator can inspect them.
  g subscriptions create "${DEAD_LETTER_SUBSCRIPTION}" \
    --topic="${DEAD_LETTER_TOPIC}" --message-retention-duration=7d
fi

if exists topics describe "${TOPIC}"; then
  topic_schema="$(g topics describe "${TOPIC}" --format='value(schemaSettings.schema)')"
  topic_encoding="$(g topics describe "${TOPIC}" --format='value(schemaSettings.encoding)')"
  if [[ "${topic_schema##*/}" != "${SCHEMA}" || "${topic_encoding}" != "JSON" ]]; then
    die "topic ${TOPIC} exists without schema ${SCHEMA} and JSON encoding; fix or replace it"
  fi
else
  g topics create "${TOPIC}" --schema="${SCHEMA}" --message-encoding=json
fi

# Ordering and retention are set only at creation (ordering cannot be turned
# on later); the ack deadline, retry policy and dead-letter policy are also
# applied on rerun.
RETRY_AND_DEAD_LETTER=(
  --ack-deadline=60
  --min-retry-delay=10s --max-retry-delay=600s
  --dead-letter-topic="projects/${PROJECT}/topics/${DEAD_LETTER_TOPIC}"
  --max-delivery-attempts=20
)
if exists subscriptions describe "${SUBSCRIPTION}"; then
  ordering="$(g subscriptions describe "${SUBSCRIPTION}" --format='value(enableMessageOrdering)')"
  if [[ "${ordering}" != "True" && "${ordering}" != "true" ]]; then
    die "subscription ${SUBSCRIPTION} exists without message ordering, which cannot be enabled later; delete and recreate it"
  fi
  g subscriptions update "${SUBSCRIPTION}" "${RETRY_AND_DEAD_LETTER[@]}"
else
  g subscriptions create "${SUBSCRIPTION}" --topic="${TOPIC}" \
    --enable-message-ordering --message-retention-duration=7d \
    "${RETRY_AND_DEAD_LETTER[@]}"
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

echo "IAM bindings:"
g subscriptions get-iam-policy "${SUBSCRIPTION}"
g topics get-iam-policy "${TOPIC}"
g topics get-iam-policy "${DEAD_LETTER_TOPIC}"
