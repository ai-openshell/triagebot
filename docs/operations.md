# Operating TriageBot

TriageBot is one Python process. It pulls factory events from a Pub/Sub subscription and listens to Slack over Socket Mode; both connections are outbound, so it needs no inbound port.

The private overlay uses `deploy/k8s` as its base; nothing here names a real workspace, channel, project or cluster. Apply it with `-k` (kustomize), not `-f deploy/k8s/`: the directory also holds the kustomization file, which `-f` cannot apply.

## Settings

Config is a YAML file named by `TRIAGEBOT_CONFIG` (see `config.example.yaml`).

Secrets are environment variables. Each may instead be given as `NAME_FILE`, the path of a file holding the value (for a mounted secret store). Never put them in the config or the image.

| Variable | Holds |
|----------|-------|
| `SLACK_BOT_TOKEN` | The bot token (`xoxb-...`). |
| `SLACK_APP_TOKEN` | The Socket Mode app-level token (`xapp-...`, scope `connections:write`). |
| `GITHUB_APP_CLIENT_SECRET` | The GitHub App's client secret. |
| `TOKEN_ENCRYPTION_KEY` | A Fernet key that encrypts maintainers' stored GitHub tokens. Generate one with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. |

Losing the `/data` volume loses card, thread and token-link state.

The volume claim uses `ReadWriteOncePod`, so only one pod can mount the database: a replacement cannot start until the old pod is gone. The overlay's storage class must be a CSI driver that supports that access mode.

## Pub/Sub

Run `deploy/pubsub.sh` (usage in its header) with `gcloud` signed in to a Pub/Sub admin. On a rerun it stops, before changing anything, if an existing topic or subscription is bound to a different schema or topic. `pubsub_subscription` in the config must name the subscription as `projects/<project>/subscriptions/<name>`.

## Slack

1. Create the app from `deploy/slack-app-manifest.yaml` (scopes: [design](design.md#security)). The scopes cover public channels only.
2. Create an app-level token with `connections:write` and install the app to the workspace.
3. Put the bot token and the app token in the Secret, and the team, channel, app and bot IDs in the private config.
4. **Invite the bot to each configured channel yourself** (`/invite @TriageBot`). The bot cannot join a channel: its scopes do not allow it. The bot acts only in channels listed in the config and never looks a channel up by name.

## GitHub App

The bot makes label changes as the requesting maintainer, using that person's user-to-server token. Create the GitHub App with:

- Repository permission **Issues: read and write**.
- **Device flow enabled.**
- **Expire user authorization tokens: on** (user-to-server token expiry), so every token has a refresh token.

Install it on the configured repositories, and put its client ID in the config (`github_client_id`) and its client secret in `GITHUB_APP_CLIENT_SECRET`.

## Go-live

Go-live waits on the [open items](design.md#open-items). For local testing, see `triagebot-dev --help`.
