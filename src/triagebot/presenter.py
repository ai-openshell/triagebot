# SPDX-FileCopyrightText: Copyright (c) 2025-2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Keeps an item's Slack message in step with its stored state."""

from collections.abc import Callable
from typing import Any, cast

from triagebot.audit import audit
from triagebot.config import Config
from triagebot.render import Message, issue_card, run_notice
from triagebot.slack_port import MessageGone, RateLimited, SlackPort
from triagebot.status import (
    TERMINAL,
    IssuePhase,
    issue_bar,
    issue_status_line,
    run_bar,
)
from triagebot.store import Item, Store

BOT = "bot"
# Item.data flags: a posted message still lacks the bot's status reaction;
# the bot holds off reactions until resume_control (post(react=False)).
PENDING = "reaction_pending"
HELD = "reactions_held"


class RetryLater(Exception):
    """Slack rate-limited a call; redeliver the event after `retry_after` seconds."""

    def __init__(self, retry_after: int):
        super().__init__(f"retry after {retry_after}s")
        self.retry_after = retry_after


def _call[T](fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    try:
        return fn(*args, **kwargs)
    except RateLimited as exc:
        raise RetryLater(exc.retry_after) from None


class Presenter:
    def __init__(self, cfg: Config, store: Store, slack: SlackPort):
        self._cfg = cfg
        self._store = store
        self._slack = slack

    def _emoji(self, phase: str) -> str:
        return self._cfg.reactions[phase][0]

    def render(self, item: Item) -> Message:
        d = item.data
        if item.kind == "issue":
            state = d.get("state") or "open"
            labels = d.get("labels") or []
            line = issue_status_line(
                cast(IssuePhase, item.phase), state, labels, d.get("actor")
            )
            return issue_card(d, issue_bar(state, labels), line, item.minimized)
        return run_notice(d, run_bar(d["bar"]), d.get("mentions") or [], item.minimized)

    def _reacting(self, item: Item) -> bool:
        """True when the bot sets status reactions on this item."""
        return item.controller == BOT and not item.data.get(HELD)

    def post(self, item: Item, *, react: bool = True) -> None:
        """Post the item's message, store its ts, and add the bot's status reaction.

        With react=False no reaction is added, now or on a repost, until
        resume_control runs.
        """
        if not react:
            item.data[HELD] = True
        item.ts = _call(self._slack.post, item.channel, self.render(item))
        reacting = self._reacting(item)
        if reacting:
            # Stored with the new ts so a redelivery re-adds a reaction lost
            # to a failure below.
            item.data[PENDING] = True
        self._store.put_item(item)
        if reacting:
            _call(
                self._slack.add_reaction, item.channel, item.ts, self._emoji(item.phase)
            )
            item.data.pop(PENDING, None)
            self._store.put_item(item)

    def _settle(self, item: Item) -> None:
        """Add the current reaction if a previous post could not."""
        if not item.data.get(PENDING):
            return
        if self._reacting(item):
            self._react(item, add=self._emoji(item.phase), remove=None)
        item.data.pop(PENDING, None)
        self._store.put_item(item)

    def reply(self, item: Item, text: str, *, broadcast: bool = False) -> str | None:
        """Reply in the item's thread. Returns None if an unowned thread is gone."""
        try:
            ts = _call(
                self._slack.reply, item.channel, item.ts, text, broadcast=broadcast
            )
        except MessageGone:
            if not item.owned:
                self._gone(item)
                return None
            self.post(item)
            ts = _call(
                self._slack.reply, item.channel, item.ts, text, broadcast=broadcast
            )
        self._settle(item)
        return ts

    def _gone(self, item: Item) -> None:
        audit("message_gone", user=None, channel=item.channel, correlation_id=item.key)

    def _react(self, item: Item, *, add: str | None, remove: str | None) -> None:
        try:
            if remove is not None:
                _call(self._slack.remove_reaction, item.channel, item.ts, remove)
            if add is not None:
                _call(self._slack.add_reaction, item.channel, item.ts, add)
        except MessageGone:
            if item.owned:
                self.post(item)
            else:
                self._gone(item)

    def set_phase(self, item: Item, phase: str) -> None:
        old = item.phase
        item.phase = phase
        if phase != old and self._reacting(item):
            self._react(item, add=self._emoji(phase), remove=self._emoji(old))
        if phase in TERMINAL and item.owned and not item.minimized:
            item.minimized = True
            self.refresh(item)
        self._settle(item)
        self._store.put_item(item)

    def refresh(self, item: Item) -> None:
        if not item.owned:
            return
        msg = self.render(item)
        try:
            _call(self._slack.update, item.channel, item.ts, msg)
        except MessageGone:
            self.post(item)
        self._settle(item)
        self._store.put_item(item)

    def restore(self, item: Item) -> None:
        """Un-minimize the item's message."""
        if not item.minimized:
            return
        item.minimized = False
        self.refresh(item)

    def take_control(self, item: Item, user: str) -> None:
        if item.controller == user:
            return
        was_reacting = self._reacting(item)
        item.controller = user
        item.data.pop(PENDING, None)
        # Stored before any Slack call, so a failed call never leaves the
        # store saying the bot is in control.
        self._store.put_item(item)
        if was_reacting:
            self._react(item, add=None, remove=self._emoji(item.phase))
        self.reply(item, f"Handing control to <@{user}>")
        self._store.put_item(item)

    def resume_control(self, item: Item) -> None:
        """Hand control back to the bot and (re-)add the current phase's reaction."""
        item.controller = BOT
        item.data.pop(HELD, None)
        self._react(item, add=self._emoji(item.phase), remove=None)
        item.data.pop(PENDING, None)
        self._store.put_item(item)
