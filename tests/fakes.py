# SPDX-License-Identifier: Apache-2.0
"""Test doubles: an in-memory SlackPort and a config builder."""

from types import MappingProxyType
from typing import Any

from triagebot.config import _DEFAULT_REACTIONS, Config
from triagebot.render import Message
from triagebot.slack_port import MessageGone, SlackError


def make_cfg(**overrides: Any) -> Config:
    """A valid Config with placeholder IDs; keyword arguments replace fields."""
    fields: dict[str, Any] = {
        "team_id": "T0000000000",
        "channel_id": "C0000000000",
        "app_id": "A0000000000",
        "bot_id": "B0000000000",
        "org": "ai-openshell",
        "repos": ("openshell",),
        "workflows": {},
        "github_client_id": "Iv0000000000",
        "reactions": MappingProxyType(dict(_DEFAULT_REACTIONS)),
        "db_path": ":memory:",
        "pubsub_subscription": "projects/example-project/subscriptions/triagebot",
    }
    fields.update(overrides)
    return Config(**fields)


class FakeSlack:
    def __init__(self, bot_id: str = "B0000000000") -> None:
        self.bot_id = bot_id
        self.calls: list[tuple] = []
        # Insertion order is chronological; history returns it newest first.
        self.messages: dict[tuple[str, str], dict] = {}
        self.bot_apps: dict[str, str | None] = {}
        self._failures: dict[str, Exception] = {}
        self._counter = 0

    def fail_next(self, method: str, exc: Exception) -> None:
        self._failures[method] = exc

    def _enter(self, method: str, *args: object) -> None:
        self.calls.append((method, *args))
        exc = self._failures.pop(method, None)
        if exc is not None:
            raise exc

    def _next_ts(self) -> str:
        self._counter += 1
        return f"1000.{self._counter:06d}"

    def _get(self, channel: str, ts: str) -> dict:
        try:
            return self.messages[(channel, ts)]
        except KeyError:
            raise MessageGone("message_not_found") from None

    def post(self, channel: str, msg: Message) -> str:
        self._enter("post", channel, msg)
        ts = self._next_ts()
        self.messages[(channel, ts)] = {
            "ts": ts,
            "text": msg.text,
            "attachments": msg.attachments,
            "thread_ts": None,
            "bot_id": self.bot_id,
            "reactions": {},
        }
        return ts

    def update(self, channel: str, ts: str, msg: Message) -> None:
        self._enter("update", channel, ts, msg)
        stored = self._get(channel, ts)
        stored["text"] = msg.text
        stored["attachments"] = msg.attachments

    def reply(
        self, channel: str, thread_ts: str, text: str, *, broadcast: bool = False
    ) -> str:
        self._enter("reply", channel, thread_ts, text, broadcast)
        if (channel, thread_ts) not in self.messages:
            raise MessageGone("thread_not_found")
        ts = self._next_ts()
        self.messages[(channel, ts)] = {
            "ts": ts,
            "text": text,
            "attachments": [],
            "thread_ts": thread_ts,
            "bot_id": self.bot_id,
            "reactions": {},
        }
        return ts

    def post_text(self, channel: str, text: str) -> str:
        self._enter("post_text", channel, text)
        ts = self._next_ts()
        self.messages[(channel, ts)] = {
            "ts": ts,
            "text": text,
            "attachments": [],
            "thread_ts": None,
            "bot_id": self.bot_id,
            "reactions": {},
        }
        return ts

    def permalink(self, channel: str, ts: str) -> str:
        self._enter("permalink", channel, ts)
        self._get(channel, ts)
        return f"https://example.slack.com/archives/{channel}/p{ts.replace('.', '')}"

    def ephemeral(
        self, channel: str, user: str, text: str, *, thread_ts: str | None = None
    ) -> None:
        self._enter("ephemeral", channel, user, text, thread_ts)

    def add_reaction(self, channel: str, ts: str, name: str) -> None:
        self._enter("add_reaction", channel, ts, name)
        self._get(channel, ts)["reactions"].setdefault(name, set()).add("BOT")

    def remove_reaction(self, channel: str, ts: str, name: str) -> None:
        self._enter("remove_reaction", channel, ts, name)
        reactions = self._get(channel, ts)["reactions"]
        users = reactions.get(name)
        if users is not None:
            users.discard("BOT")
            if not users:
                del reactions[name]

    def history(self, channel: str, limit: int) -> list[dict]:
        self._enter("history", channel, limit)
        top_level = [
            {k: v for k, v in m.items() if k != "reactions"}
            for (ch, _), m in self.messages.items()
            if ch == channel and m.get("thread_ts") in (None, m["ts"])
        ]
        return top_level[::-1][:limit]

    def bot_app_id(self, bot_id: str) -> str | None:
        self._enter("bot_app_id", bot_id)
        if bot_id not in self.bot_apps:
            raise SlackError("bot_not_found")
        return self.bot_apps[bot_id]

    def react_as(self, channel: str, ts: str, name: str, user: str) -> None:
        self._get(channel, ts)["reactions"].setdefault(name, set()).add(user)

    def seed_message(self, channel: str, message: dict) -> None:
        """Register a message (e.g. a webhook post or a person's) for Find tests."""
        self.messages[(channel, message["ts"])] = {**message, "reactions": {}}

    def delete_message(self, channel: str, ts: str) -> None:
        self.messages.pop((channel, ts), None)
