# Using TriageBot

TriageBot acts on GitHub issues on your behalf from Slack: it labels, comments on and closes them as you, so GitHub records each change under your name. It also posts what the factory's triage agent finds.

You talk to it by mentioning it. `@TriageBot help` shows the short version of this page.

## Before you start

Send `@TriageBot link` once. TriageBot replies, visible only to you, with a code to enter at github.com/login/device. It links you if you can change labels on at least one repository it serves.

To act on an issue you must also be listed in that repository's `MAINTAINERS.md`.

`@TriageBot unlink` deletes your stored GitHub token and the link.

## Cards

Each issue in triage gets one message in the channel, its card, with everything about it in the card's thread: who opened it, the triage report, and the decisions people make.

The bar beside a card shows the issue's state on GitHub:

| Bar | Means |
| --- | --- |
| Red | Needs triage |
| Amber | Valid with the decision pending, or waiting for the reporter |
| Green | Accepted |
| Grey | Closed |

The reaction on a card shows how it is being handled in Slack. The [design](design.md#item-status) lists them.

## Start triage

In the channel:

```
@TriageBot triage <issue>
```

`<issue>` is a number, `repo#number` or an issue URL. A bare number means `ai-openshell/openshell`.

TriageBot marks the issue for triage. The card appears when the factory picks it up, followed by the contributor context and the triage report in its thread.

If the issue already has a card, TriageBot brings it back into view. If it was already decided, TriageBot asks you to confirm before triaging again.

To run triage again on a card's issue, reply in its thread:

```
@TriageBot triage
```

When triage runs again, the card's reaction clears until the factory starts, then shows 👀.

When the factory triages an issue again on its own, most often after the reporter answers a needs-info request, TriageBot says "Reassessing" and brings the card back into view: a broadcast reply in its thread for a card posted in the last day, or a new channel message showing the card for an older one.

## Decide

Reply in the card's thread with one of these. Text after the command is posted on the issue as a comment from you.

| Command | What happens |
| --- | --- |
| `@TriageBot accept [comment]` | Labels the issue `state:accepted`. The factory acts on that label. |
| `@TriageBot valid [comment]` | Labels the issue `state:validated` and `ready-for:human`. It is a real issue; whether to accept it is decided later. |
| `@TriageBot needs-info <comment>` | Labels the issue `state:needs-info` and leaves it open. The comment says what you need from the reporter. |
| `@TriageBot decline <comment>` | Closes the issue as not planned. The comment says why. |

`needs-info` and `decline` require a comment. Each decision removes the other triage labels.

TriageBot reacts with 👍 when it starts on your request and replies in the thread with what it did. If it refuses, it reacts with 👎 and says why: you are not linked, not a maintainer of that repository, or GitHub did not allow the change.

In a comment, links keep their text and address, and a mention of a person becomes their GitHub handle when they have linked one. No Slack identifier reaches GitHub.

## Changes made on GitHub

Labeling or closing an issue on GitHub works too. The card follows the issue whichever side the change was made on.

## More

- [Design](design.md): every behavior in detail.
- [Operating TriageBot](operations.md): deployment and settings.
