# SPDX-License-Identifier: Apache-2.0
"""The thin interface through which the bot acts on Slack."""

from collections.abc import Callable
from typing import Any, Protocol

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from triagebot.render import Message

_DEFAULT_RETRY_AFTER = 30
_GONE = ("message_not_found", "cant_update_message", "thread_not_found")


class SlackError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class RateLimited(SlackError):
    def __init__(self, retry_after: int = _DEFAULT_RETRY_AFTER):
        super().__init__("ratelimited")
        self.retry_after = retry_after


class MessageGone(SlackError):
    """The target message no longer exists or can no longer be edited."""


class SlackPort(Protocol):
    def post(self, channel: str, msg: Message) -> str: ...

    def update(self, channel: str, ts: str, msg: Message) -> None: ...

    def reply(
        self, channel: str, thread_ts: str, text: str, *, broadcast: bool = False
    ) -> str: ...

    def post_text(self, channel: str, text: str) -> str:
        """Post plain text at the top level, with links unfurled."""
        ...

    def permalink(self, channel: str, ts: str) -> str: ...

    def ephemeral(
        self, channel: str, user: str, text: str, *, thread_ts: str | None = None
    ) -> None: ...

    def add_reaction(self, channel: str, ts: str, name: str) -> None: ...

    def remove_reaction(self, channel: str, ts: str, name: str) -> None: ...

    def history(self, channel: str, limit: int) -> list[dict]: ...

    def bot_app_id(self, bot_id: str) -> str | None: ...


def _retry_after(headers: object) -> int:
    for key, value in dict(headers or {}).items():  # type: ignore[call-overload]
        if str(key).lower() == "retry-after":
            try:
                return int(value)
            except (TypeError, ValueError):
                break
    return _DEFAULT_RETRY_AFTER


def _translate(exc: SlackApiError) -> SlackError:
    response = exc.response
    code = str(response.get("error", "unknown") if response is not None else "unknown")
    if code == "ratelimited" or getattr(response, "status_code", None) == 429:
        return RateLimited(_retry_after(getattr(response, "headers", None)))
    if code in _GONE:
        return MessageGone(code)
    return SlackError(code)


def _call(method: Callable[..., Any], **kwargs: Any) -> Any:
    """Call a WebClient method; raise our errors outside the `except` block so
    the SlackApiError (and any message text it carries) is not chained."""
    try:
        return method(**kwargs)
    except SlackApiError as exc:
        err = _translate(exc)
    raise err


class BoltSlack(SlackPort):
    def __init__(self, client: WebClient):
        self._client = client

    def post(self, channel: str, msg: Message) -> str:
        resp = _call(
            self._client.chat_postMessage,
            channel=channel,
            text=msg.text,
            attachments=msg.attachments,
            parse="none",  # no automatic links in the fallback text
            unfurl_links=False,
            unfurl_media=False,
        )
        return resp["ts"]

    def update(self, channel: str, ts: str, msg: Message) -> None:
        _call(
            self._client.chat_update,
            channel=channel,
            ts=ts,
            text=msg.text,
            attachments=msg.attachments,
            parse="none",  # no automatic links in the fallback text
            unfurl_links=False,
            unfurl_media=False,
        )

    def reply(
        self, channel: str, thread_ts: str, text: str, *, broadcast: bool = False
    ) -> str:
        resp = _call(
            self._client.chat_postMessage,
            channel=channel,
            thread_ts=thread_ts,
            text=text,
            reply_broadcast=broadcast,
            unfurl_links=False,
            unfurl_media=False,
        )
        return resp["ts"]

    def post_text(self, channel: str, text: str) -> str:
        resp = _call(
            self._client.chat_postMessage,
            channel=channel,
            text=text,
            unfurl_links=True,  # a message permalink unfurls as the message
        )
        return resp["ts"]

    def permalink(self, channel: str, ts: str) -> str:
        resp = _call(self._client.chat_getPermalink, channel=channel, message_ts=ts)
        return resp["permalink"]

    def ephemeral(
        self, channel: str, user: str, text: str, *, thread_ts: str | None = None
    ) -> None:
        kwargs: dict = {"channel": channel, "user": user, "text": text}
        if thread_ts is not None:
            kwargs["thread_ts"] = thread_ts
        _call(self._client.chat_postEphemeral, **kwargs)

    def add_reaction(self, channel: str, ts: str, name: str) -> None:
        try:
            _call(self._client.reactions_add, channel=channel, timestamp=ts, name=name)
        except SlackError as err:
            if err.code != "already_reacted":
                raise

    def remove_reaction(self, channel: str, ts: str, name: str) -> None:
        try:
            _call(
                self._client.reactions_remove, channel=channel, timestamp=ts, name=name
            )
        except SlackError as err:
            if err.code != "no_reaction":
                raise

    def history(self, channel: str, limit: int) -> list[dict]:
        resp = _call(self._client.conversations_history, channel=channel, limit=limit)
        return list(resp["messages"])

    def bot_app_id(self, bot_id: str) -> str | None:
        resp = _call(self._client.bots_info, bot=bot_id)
        return (resp.get("bot") or {}).get("app_id")
