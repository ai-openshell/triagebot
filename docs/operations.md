# Operating TriageBot

TriageBot is one Python process. It pulls factory events from a Pub/Sub subscription and listens to Slack over Socket Mode; both connections are outbound, so it needs no inbound port.

It deploys with the Helm chart in `deploy/helm/triagebot`. Nothing in this repository names a real workspace, channel, project or cluster; a private values file supplies them:

```
helm upgrade --install triagebot deploy/helm/triagebot -f <private values file>
```

| Value | Holds |
|-------|-------|
| `image.repository`, `image.tag` | The image built from `deploy/Dockerfile`. |
| `config` | The bot's config, rendered to the mounted `config.yaml`. Leave out `db_path`: the chart sets it to a file on the database volume. |
| `serviceAccount.annotations` | The workload identity binding to the Google service account allowed to pull from the subscription. |
| `existingSecret` | The name of a Secret you create, with the keys `slack-bot-token`, `slack-app-token`, `github-app-client-secret` and `token-encryption-key`. |
| `persistence.*` | Size, storage class and access mode of the database volume. Install-time only; see [Storage](#storage). |

## Settings

Config is a YAML file named by `TRIAGEBOT_CONFIG` (see `config.example.yaml`). The chart writes it from the `config` value.

Secrets are environment variables. Each may instead be given as `NAME_FILE`, the path of a file holding the value (for a mounted secret store). Never put them in the config or the image.

| Variable | Holds |
|----------|-------|
| `SLACK_BOT_TOKEN` | The bot token (`xoxb-...`). |
| `SLACK_APP_TOKEN` | The Socket Mode app-level token (`xapp-...`, scope `connections:write`). |
| `GITHUB_APP_CLIENT_SECRET` | The GitHub App's client secret. |
| `TOKEN_ENCRYPTION_KEY` | A Fernet key that encrypts maintainers' stored GitHub tokens. Generate one with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. |

Losing the `/data` volume loses card, thread and token-link state.

The Slack library reconnects a dropped Socket Mode connection by itself. If no session has answered a ping for three minutes, which is about four minutes after the last answered ping, the process logs `Slack connection down` and exits with status 1, and Kubernetes restarts it. Slack does not replay mentions or reactions sent while the bot was disconnected.

The bot runs as a one-replica StatefulSet, which claims the volume and starts a replacement pod only after the old one is gone. The claim's access mode defaults to `ReadWriteOncePod`, so only one pod can mount the database; the storage class must be a CSI driver that supports that mode. `helm uninstall` leaves the claim, and its data, in place.

## Storage

Kubernetes does not let a StatefulSet's volume claim template change, so `helm upgrade` fails if any `persistence` value differs from the one the release was installed with. Keep those values as installed.

- **To grow the volume,** on a storage class that allows expansion, edit the claim directly (`kubectl edit pvc data-<release>-triagebot-0`, raising `spec.resources.requests.storage`) and leave `persistence.size` in the values file unchanged.
- **To change the storage class or access mode,** plan a data migration: stop the bot, copy the database file to a volume of the new kind, uninstall the release, delete the old claim, and install again with the new values and the copied data.

## Pub/Sub

Run `deploy/pubsub.sh` (usage in its header) with `gcloud` signed in to a Pub/Sub admin. On a rerun it stops, before changing anything, if an existing topic or subscription is bound to a different schema or topic. `pubsub_subscription` in the config must name the subscription as `projects/<project>/subscriptions/<name>`.

## Slack

1. Create the app from `deploy/slack-app-manifest.yaml` (scopes: [design](design.md#security)). The scopes cover public channels only.
2. Create an app-level token with `connections:write` and install the app to the workspace.
3. Put the bot token and the app token in the Secret, and the team, channel, app and bot IDs in the private config.
4. **Invite the bot to each configured channel yourself** (`/invite @TriageBot`). The bot cannot join a channel: its scopes do not allow it. The bot acts only in channels listed in the config and never looks a channel up by name.
5. **Add the custom emoji the status reactions use.** The defaults `:waiting-for-someone-to-do-something:` and `:rerunning-once:` are not standard Slack emoji. Add them to the workspace, or name others under `reactions` in the config; the bot cannot add a reaction whose emoji does not exist.
6. **For each workflow in `find` mode, attach the app's incoming webhook to the channel.** That workflow posts its first notice through the webhook, and the bot adopts the message only if this app's webhook posted it.

## GitHub App

The bot makes label changes as the requesting maintainer, using that person's user-to-server token. Create the GitHub App with:

- Repository permission **Issues: read and write**.
- **Device flow enabled.**
- **Expire user authorization tokens: on** (user-to-server token expiry), so every token has a refresh token.

Install it on the configured repositories, and put its client ID in the config (`github_client_id`) and its client secret in `GITHUB_APP_CLIENT_SECRET`.

## Go-live

Go-live waits on the [open items](design.md#open-items). For local testing, see `triagebot-dev --help`.
