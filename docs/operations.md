# Operating TriageBot

TriageBot is one Python process. It pulls factory events from a Pub/Sub subscription and listens to Slack over Socket Mode; both connections are outbound, so it needs no inbound port.

This repository holds a base with placeholders. The real config, the Secret and the cluster overlay (image, workload-identity annotation, storage class) live in a private repository; its kustomization uses `deploy/k8s` as a base. Nothing in this repository names a real workspace, channel, project or cluster.

## What is in `deploy/`

| File | Purpose |
|------|---------|
| `Dockerfile` | Image: `python:3.12-slim`, deps from `uv.lock`, non-root user (UID 10001), exec-form `triagebot` entrypoint. Build from the repo root: `docker build -f deploy/Dockerfile .` |
| `k8s/` | ServiceAccount, Deployment, PVC and a kustomization. |
| `pubsub.sh` | Creates the schema, topic, subscription, dead-letter topic and IAM grants. |
| `slack-app-manifest.yaml` | The Slack app: scopes, events, Socket Mode. |

## Settings

Config is a YAML file named by `TRIAGEBOT_CONFIG` (see `config.example.yaml`; the Deployment reads it from a ConfigMap `triagebot-config`, key `config.yaml`, at `/etc/triagebot/config.yaml`).

Secrets are environment variables. Each may instead be given as `NAME_FILE`, the path of a file holding the value (for a mounted secret store). Never put them in the config or the image.

| Variable | Holds |
|----------|-------|
| `SLACK_BOT_TOKEN` | The bot token (`xoxb-...`). |
| `SLACK_APP_TOKEN` | The Socket Mode app-level token (`xapp-...`, scope `connections:write`). |
| `GITHUB_APP_CLIENT_SECRET` | The GitHub App's client secret. |
| `TOKEN_ENCRYPTION_KEY` | A Fernet key that encrypts maintainers' stored GitHub tokens. Generate one with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. |

The Deployment reads them from a Secret `triagebot-secrets` with keys `slack-bot-token`, `slack-app-token`, `github-app-client-secret` and `token-encryption-key`.

The process logs at INFO and logs actions and IDs only. Leave it there: third-party libraries log request payloads at DEBUG.

## Runtime shape

- **One replica, strategy `Recreate`.** There is one Socket Mode connection, one SQLite writer, one GitHub token refresher and in-memory per-key ordering. Never run two at once, not even during a rollout.
- **A persistent volume at `/data`** holds the SQLite file (`db_path: /data/triagebot.db`). Losing it loses the card, thread and token-link state.
- **Shutdown.** On SIGTERM the process stops taking queue messages, lets running handlers finish and exits 0. `terminationGracePeriodSeconds` is 60; waits end at once on SIGTERM and need no extra time.
- **Hardening.** Non-root, read-only root filesystem (writable `/data` and `/tmp` only), all capabilities dropped, no privilege escalation, default seccomp profile.
- **Image pinning.** Base images are pinned by tag, not digest; dependabot's `docker` entry for `deploy/` proposes updates.

## Pub/Sub

`deploy/pubsub.sh` is idempotent. Run it with `gcloud` signed in to an account that can administer Pub/Sub:

```shell
PROJECT=example-project \
BOT_SERVICE_ACCOUNT=triagebot@example-project.iam.gserviceaccount.com \
FACTORY_SERVICE_ACCOUNT=factory@example-project.iam.gserviceaccount.com \
deploy/pubsub.sh
```

It sets up:

- The schema `triagebot-events`, from `proto/triagebot/v1/envelope.proto` (`Envelope`), and a topic with the same name using it with JSON encoding.
- The subscription `triagebot`: message ordering on (publishers set `ordering_key`, such as `issue:<repo>#<n>` or `run:<run_id>`), 7-day retention, 60 s ack deadline, exponential-backoff retry (10 s minimum, 600 s maximum), and a dead-letter topic after 20 delivery attempts. A second subscription keeps dead-lettered messages for inspection.
- IAM: the Pub/Sub service agent may publish to the dead-letter topic and subscribe on the subscription; the bot's service account has `roles/pubsub.subscriber` on the subscription only; the factory's service account (if given) has `roles/pubsub.publisher` on the topic only. It prints the resulting bindings.

The names are overridable (`SCHEMA`, `TOPIC`, `SUBSCRIPTION`, `DEAD_LETTER_TOPIC`, `DEAD_LETTER_SUBSCRIPTION`). `pubsub_subscription` in the config must name the subscription as `projects/<project>/subscriptions/<name>`.

## Slack

1. Create the app from `deploy/slack-app-manifest.yaml`. It has Socket Mode on, the events `app_mention` and `reaction_added`, no slash commands and only the scopes the bot uses:

   | Scope | Used for |
   |-------|----------|
   | `chat:write` | `chat.postMessage`, `chat.update`, `chat.postEphemeral` |
   | `app_mentions:read` | the `app_mention` event |
   | `channels:history` | `conversations.history` (finding the webhook's notices) |
   | `reactions:read` | the `reaction_added` event |
   | `reactions:write` | `reactions.add`, `reactions.remove` |
   | `users:read` | `bots.info` (maps a webhook poster to its app) |

   `auth.test` needs no scope. The scopes cover public channels only; a private channel would need further scopes (for example `groups:history`), which the manifest does not request.
2. Create an app-level token with `connections:write` and install the app to the workspace.
3. Put the bot token and the app token in the Secret, and the team, channel, app and bot IDs in the private config.
4. **Invite the bot to each configured channel yourself** (`/invite @TriageBot`). The bot cannot join a channel: its scopes do not allow it. The bot acts only in channels listed in the config and never looks a channel up by name.

## GitHub App

The bot makes label changes as the requesting maintainer, using that person's user-to-server token. Create the GitHub App with:

- Repository permission **Issues: read and write**.
- **Device flow enabled.**
- **Expire user authorization tokens: on** (user-to-server token expiry), so every token has a refresh token.

Install it on the configured repositories, and put its client ID in the config (`github_client_id`) and its client secret in `GITHUB_APP_CLIENT_SECRET`.

## Prerequisites before go-live

These are the open items from the design. Each needs a person outside this repository:

1. Security approval of the cluster and its secret store, and of GitHub code and secret scanning as the repository's scanning.
2. An agreed way for the factory's workflows to publish to the queue and authenticate (a factory concern; the publisher needs only the topic's publish role).
3. A decision on whether OpenShell providers can hold per-user refresh tokens. Until then the bot keeps them, encrypted, in its SQLite file.
4. The GitHub App above, created and installed by an organization owner.

## Trying it with the dev tool

`triagebot-dev` feeds the sample events in `fixtures/events/` to the handlers. **It posts real messages**: `replay` writes to the real Slack channel in the config, and `publish` sends to a real Pub/Sub topic. Use a test channel and a test project.

```shell
# Real Slack posts. Needs SLACK_BOT_TOKEN (or SLACK_BOT_TOKEN_FILE) in the environment.
triagebot-dev replay --config config.yaml --channel C0000000000 \
  --db /tmp/scratch.db --id-suffix=-try1 \
  fixtures/events/issue_triage_requested.json fixtures/events/issue_triage_report.json

# Real Pub/Sub messages, using your own Google credentials.
triagebot-dev publish --topic projects/example-project/topics/triagebot-events \
  --id-suffix=-try1 fixtures/events/issue_triage_requested.json
```

- `--channel` must equal `channel_id` in the config, or the tool refuses.
- Without `--db`, state is in memory: each run posts new cards, so send related events in one run, in order. With `--db PATH`, state persists in that file between runs; use a scratch file, never the bot's own database.
- `--id-suffix` appends to every event ID so a fixture can be sent again. Write it as `--id-suffix=-try1`: a value starting with `-` must be attached with `=`, or the argument parser reads it as an option.
- Run `triagebot-dev --help` for the rest.

## Checking the deployment files

```shell
docker build -f deploy/Dockerfile -t triagebot:dev .
docker run --rm --entrypoint python triagebot:dev -c "import triagebot.app"
bash -n deploy/pubsub.sh
kubectl kustomize deploy/k8s            # renders the base
kubectl apply -k deploy/k8s --dry-run=client   # needs the overlay's ConfigMap and Secret to run for real
```

Apply the manifests with `-k` (kustomize), not `-f deploy/k8s/`: the directory also holds the kustomization file, which `-f` cannot apply.
