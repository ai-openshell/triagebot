<!-- SPDX-License-Identifier: Apache-2.0 -->

# How TriageBot works with the factory

The OpenShell software factory runs the agents and workflows; TriageBot shows their results in Slack and turns maintainers' decisions there into changes on GitHub. The two never call each other: events reach TriageBot through a one-way queue, and decisions reach the factory through GitHub labels.

The [design](design.md) has the event types, commands and status rules; the [operations guide](operations.md) has install and configuration steps.

## What runs where

- **One process.** TriageBot runs as a one-replica Kubernetes StatefulSet from the Helm chart in `deploy/helm/triagebot`. It keeps a SQLite database on the StatefulSet's volume: which Slack message belongs to which issue or run, processed event IDs, and maintainers' linked GitHub accounts with encrypted tokens. A replacement pod starts only after the old one is gone, so two copies never run at once.
- **Outbound connections only.** TriageBot listens to Slack over Socket Mode, pulls events from a Pub/Sub subscription, and calls GitHub's REST API. It opens no port and has no Service.
- **No LLM.** TriageBot runs no model and starts no workflows. The factory's agents run in OpenShell sandboxes, in a separate workspace of the same cluster, and never talk to Slack.

## The round trip

```mermaid
sequenceDiagram
  participant GH as GitHub
  participant F as Factory
  participant Q as Pub/Sub topic
  participant TB as TriageBot
  participant S as Slack
  GH->>F: issue labeled state:triage-needed
  F->>Q: issue.triage_requested
  Q->>TB: pull
  TB->>S: post card
  F->>Q: issue.contributor_context, issue.triage_report
  Q->>TB: pull
  TB->>S: reply in the card's thread
  S->>TB: @TriageBot accept (from a maintainer)
  TB->>GH: change labels as that maintainer
  GH->>F: label event
  F->>Q: issue.state_changed
  Q->>TB: pull
  TB->>S: update card
```

## From GitHub to Slack

1. An issue gets the `state:triage-needed` label. The factory reacts to it; how it watches GitHub and which workflows it runs live in the factory, not here.
2. The factory's agents do the triage work and its workflows publish events to the `triagebot-events` Pub/Sub topic. The topic carries a protobuf schema (`proto/triagebot/v1/envelope.proto`), so Pub/Sub rejects anything that doesn't match it.
3. TriageBot pulls each event, skips one it has already processed, and turns it into Slack actions: it posts the issue's card, replies in the card's thread with the contributor context and triage report, and updates the card's color bar and reactions as the issue's labels and state change.

Release runs follow the same path: the factory publishes `run.*` events for a failed or passed run, its analysis and any rerun, and TriageBot replies in the notice's thread. Depending on the workflow's mode in the config, TriageBot posts the first notice itself, or the workflow posts it through the Slack incoming webhook and TriageBot finds and adopts it. See [F4](design.md#f4-release-run).

TriageBot formats each event type with its own template. It shows the Markdown agents supply but never acts on its text.

## From Slack to GitHub

1. A maintainer @mentions TriageBot in a card's thread to accept, validate, ask for information on or decline the issue, or asks it to `triage` an issue.
2. TriageBot checks, asking GitHub each time, that the repo is configured, that the person has linked their GitHub account, that their login is in the repo's `MAINTAINERS.md` on `main`, and that they can change labels. If any check fails or GitHub doesn't answer, it refuses and says why.
3. TriageBot changes the issue's labels, closes it for `decline`, and posts any comment, all with that maintainer's own GitHub token, so GitHub records the change as theirs. A `triage` request removes `state:triage-needed` if the issue has it, then adds it, which starts step 1 of the path above. For an issue that is already decided, TriageBot asks for confirmation first; see the [usage guide](usage.md#start-triage).
4. TriageBot updates the card once GitHub confirms the change. The factory sees the label change on GitHub and acts on it, and reports it back as `issue.state_changed`.

Linking and the full decision table are in [Commands and identity](design.md#commands-and-identity) and [F2](design.md#f2-decisions).

## Credentials and trust

- TriageBot holds the Slack bot token, the Socket Mode app token, the GitHub App's client secret, and a key that encrypts maintainers' stored GitHub tokens. The factory holds none of them.
- The queue is one-way. Factory workflows can only publish to the topic, and only TriageBot's subscription can read it. TriageBot never writes to it.
- TriageBot makes no change on GitHub under its own identity. Every label change, close and comment uses the requesting maintainer's token, and the GitHub App requests only issue permissions.

How factory workflows publish to the topic and authenticate is a factory concern ([open items](design.md#open-items)). See [Security](design.md#security) for scopes and logging.

## When things fail

- **The queue stream ends** or **the Slack connection stays down** for about four minutes: the process exits with status 1 and Kubernetes restarts it. On SIGTERM it finishes running handlers and exits 0.
- **Slack does not replay** mentions or reactions sent while TriageBot was disconnected.
- **Queue events wait, up to a limit.** An event still pending on the subscription is delivered again after a restart, and one that Slack rate-limits is retried before later events for the same item. After 20 failed deliveries Pub/Sub moves an event to the dead-letter topic; a restart does not bring it back. Inspect those through the dead-letter subscription that `deploy/pubsub.sh` creates. See [The queue](design.md#the-queue).
