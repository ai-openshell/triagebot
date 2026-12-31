# SPDX-License-Identifier: Apache-2.0
"""A person's status reaction on an item's message: take control, or end the item."""

from typing import get_args

from triagebot.audit import audit
from triagebot.config import Config
from triagebot.presenter import BOT, Presenter, RetryLater, eligible
from triagebot.slack_port import SlackError
from triagebot.status import TERMINAL, IssuePhase, reaction_status
from triagebot.store import Store

_ISSUE_PHASES = frozenset(get_args(IssuePhase))


class Reactions:
    def __init__(
        self, cfg: Config, store: Store, presenter: Presenter, bot_user_id: str
    ):
        self._cfg = cfg
        self._store = store
        self._presenter = presenter
        self._bot_user_id = bot_user_id

    def on_reaction_added(self, event: dict) -> None:
        target = event.get("item") or {}
        user = event.get("user")
        if target.get("type") != "message" or not user or user == self._bot_user_id:
            return
        channel = target.get("channel")
        if channel != self._cfg.channel_id:
            return
        status = reaction_status(event.get("reaction", ""), self._cfg.reactions)
        if status is None:
            return
        item = self._store.get_item_by_ts(channel, target.get("ts", ""))
        if item is None or not eligible(self._cfg, item):
            return

        if item.kind == "issue":
            # An issue has no failed/first_pass/rerunning phase; a person's
            # failed marks it done.
            status = "done" if status == "failed" else status
            if status not in _ISSUE_PHASES:
                return
        elif status in ("waiting", "needs_info"):
            return  # issue-only phases mean nothing on a release notice

        terminal = status in TERMINAL
        if not terminal and item.controller != BOT:
            return  # a person already has control; nothing to change
        action = "reaction_terminal" if terminal else "reaction_take_control"
        correlation_id = event.get("event_ts") or item.key
        # Stored first: Slack does not redeliver this event, so a rate limit
        # below must not lose the person's decision. The ticker settles the rest.
        if item.controller == BOT:
            self._presenter.hand_over(item, user)
        if terminal:
            self._presenter.end(item, status)
        try:
            self._presenter.settle(item)
        except RetryLater:
            audit(
                "reaction_rate_limited",
                user=user,
                channel=channel,
                correlation_id=correlation_id,
            )
            return
        except SlackError:
            audit(
                "reaction_failed",
                user=user,
                channel=channel,
                correlation_id=correlation_id,
            )
            return
        audit(action, user=user, channel=channel, correlation_id=correlation_id)
