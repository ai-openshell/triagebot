# SPDX-License-Identifier: Apache-2.0
"""Turns `issue.*` queue events into Slack actions."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from triagebot.config import Config, configured_repo
from triagebot.events import Envelope
from triagebot.presenter import BOT, OWED, Presenter
from triagebot.render import markdown_reply, reassessing
from triagebot.store import Item, Store, issue_key

_TITLES = {
    "issue_contributor_context": "Contributor context",
    "issue_triage_report": "Triage report",
    "issue_triage_failed": "Triage failed",
}

# A card posted more recently than this is near enough the bottom of the channel
# that a broadcast thread reply brings it into view; an older one is linked.
RECENT_CARD = timedelta(hours=24)
# Item.data key: a reset in progress, stored before its first Slack call:
# {"triage_id": new id, "requested": bool, "notices": [still to send]}.
# "notices" is absent until the reset decides them.
_RESET = "reset"


class IssueEvents:
    def __init__(
        self,
        cfg: Config,
        store: Store,
        presenter: Presenter,
        now: Callable[[], datetime],
    ):
        self._cfg = cfg
        self._store = store
        self._presenter = presenter
        self._now = now

    def _audit(self, action: str, env: Envelope) -> None:
        self._presenter.audit_event(action, env.id)

    def handle(self, env: Envelope) -> None:
        kind = env.WhichOneof("payload")
        ref: Envelope.IssueRef = getattr(env, kind).issue
        # Act only on configured repos, keyed by the config's spelling, so a
        # differently cased event never makes a second card.
        repo = configured_repo(self._cfg, ref.repo)
        if repo is None:
            self._audit("ignored_unknown_repo", env)
            return
        key = issue_key(repo, ref.number)
        if kind == "issue_triage_requested":
            self._triage_requested(env, repo, key)
        elif kind in _TITLES:
            self._triage_text(env, kind, key)
        else:
            self._state_changed(env, key)

    def _triage_requested(self, env: Envelope, repo: str, key: str) -> None:
        p = env.issue_triage_requested
        data = {
            "repo": repo,
            "number": p.issue.number,
            "title": p.title,
            "author": p.author,
            "labels": list(p.labels),
            "body_excerpt": p.body_excerpt,
            "url": p.url,
            "state": "open",
            "actor": None,
            "triage_id": p.triage_id,
        }
        item = self._store.get_item(key)
        if item is not None:
            # The request carries labels only; open or closed stays as stored.
            data["state"] = item.data.get("state") or "open"
            data["actor"] = item.data.get("actor")
            data["actor_slack"] = item.data.get("actor_slack")
        if item is None:
            item = Item(
                key=key,
                kind="issue",
                channel=self._cfg.channel_id,
                ts="",
                owned=True,
                phase="working",
                controller=BOT,
                minimized=False,
                data=data,
            )
            # The request this event answers is the one waiting when it first
            # arrived; one made while posting is retried stays for its own event.
            self._store.see_pending(env.id, key)
            self._presenter.post(item)
            self._store.take_seen_pending(env.id)
            self._audit("posted_card", env)
            return

        if item.data.get("triage_id") == p.triage_id:
            # Redelivery after a partial failure: finish the first post's
            # reaction if nothing has moved on, and never post again.
            self._store.take_seen_pending(env.id)
            if item.phase == "working" and item.controller == BOT:
                self._presenter.resume_control(item)
            return

        reset = item.data.get(_RESET)
        fresh = not reset or reset.get("triage_id") != p.triage_id
        if fresh:
            reset = {"triage_id": p.triage_id}
        # Keep the old triage_id stored until the reset is complete, so a
        # redelivery after a partial failure runs the whole reset again.
        data["triage_id"] = item.data.get("triage_id")
        data[_RESET] = reset
        # A reaction removal still owed (the ticker retries it) survives.
        unreact = item.data.get(OWED, {}).get("unreact")
        if unreact:
            data[OWED] = {"unreact": unreact}
        item.data = data
        item.minimized = False
        if fresh:
            # Consume the Slack request this reset answers in the transaction
            # that saves the checkpoint. None means the factory re-triaged on
            # its own, most often after the reporter added information. A
            # request made after this point is not this reset's.
            self._store.put_item_taking_pending(
                item, lambda found: reset.update(requested=found)
            )
        else:
            self._store.put_item(item)
        self._presenter.set_phase(item, "working")
        self._presenter.resume_control(item)
        self._presenter.refresh(item)
        self._bring_into_view(item, reset)
        item.data.pop(_RESET, None)
        item.data["triage_id"] = p.triage_id
        self._store.put_item(item)
        self._audit("reset_card", env)

    def _bring_into_view(self, item: Item, reset: dict) -> None:
        """Send the reset's notices still owed, recording each as it lands."""
        if reset["requested"]:
            return
        if "notices" not in reset:
            posted = datetime.fromtimestamp(float(item.ts), UTC)
            recent = self._now() - posted < RECENT_CARD
            reset["notices"] = ["broadcast"] if recent else ["link", "reply"]
            self._store.put_item(item)
        line = reassessing(item.data)
        while reset["notices"]:
            notice = reset["notices"][0]
            if notice == "link":
                self._presenter.link_card(item, line)
            else:
                self._presenter.reply(item, line, broadcast=notice == "broadcast")
            reset["notices"].pop(0)
            self._store.put_item(item)

    def _triage_text(self, env: Envelope, kind: str, key: str) -> None:
        p: Envelope.TriageText = getattr(env, kind)
        item = self._store.get_item(key)
        if item is None:
            self._audit("ignored_unknown_item", env)
            return
        if item.data.get("triage_id") != p.triage_id:
            self._audit("ignored_stale_triage", env)
            return

        self._presenter.reply_once(
            item, env.id, markdown_reply(_TITLES[kind], p.markdown)
        )

        if kind == "issue_contributor_context":
            return
        if kind == "issue_triage_failed":
            self._presenter.set_phase(item, "error")
        elif item.phase == "working":
            self._presenter.set_phase(item, "waiting")
        # The card states the phase. Not conditional on the change above, so
        # a redelivery after a rate limit still updates it.
        self._presenter.refresh(item)

    def _state_changed(self, env: Envelope, key: str) -> None:
        p = env.issue_state_changed
        item = self._store.get_item(key)
        if item is None:
            self._audit("ignored_unknown_item", env)
            return

        self._presenter.issue_state(
            item, p.state or "open", list(p.labels), p.actor or None
        )
        self._audit("updated_card", env)
