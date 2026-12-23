#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Builds the image with Cloud Build and pushes it to Artifact Registry, tagged
# with the current commit. Prints the pushed image's digest.
#
#   IMAGE=us-central1-docker.pkg.dev/example-project/example-repo/triagebot \
#   deploy/build.sh
#
# The build runs in Google Cloud, as the project's Cloud Build service account;
# `gcloud` needs only permission to submit builds. .gcloudignore limits the
# upload to the files the image needs.
set -euo pipefail

: "${IMAGE:?set IMAGE to <region>-docker.pkg.dev/<project>/<repository>/triagebot}"
if [[ ! "${IMAGE}" =~ ^([a-z0-9-]+)-docker\.pkg\.dev/([a-z0-9-]+)/[a-z0-9-]+/[a-z0-9-]+$ ]]; then
  echo "build.sh: IMAGE must be <region>-docker.pkg.dev/<project>/<repository>/<name>, without a tag" >&2
  exit 1
fi
REGION="${BASH_REMATCH[1]}"
PROJECT="${BASH_REMATCH[2]}"

cd "$(dirname "${BASH_SOURCE[0]}")/.."
if [[ -n "$(git status --porcelain)" ]]; then
  echo "build.sh: commit or discard local changes first; the tag names the commit" >&2
  exit 1
fi
TAGGED="${IMAGE}:$(git rev-parse HEAD)"

config="$(mktemp)"
trap 'rm -f "${config}"' EXIT
cat >"${config}" <<CONFIG
steps:
  - name: gcr.io/cloud-builders/docker
    args: [build, -f, deploy/Dockerfile, -t, "${TAGGED}", .]
images: ["${TAGGED}"]
options:
  logging: CLOUD_LOGGING_ONLY
CONFIG

gcloud builds submit . --project="${PROJECT}" --region="${REGION}" \
  --config="${config}" --suppress-logs >&2
gcloud artifacts docker images describe "${TAGGED}" --project="${PROJECT}" \
  --format='value(image_summary.fully_qualified_digest)'
