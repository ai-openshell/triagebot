# SPDX-License-Identifier: Apache-2.0
from types import SimpleNamespace

import pytest
from slack_sdk.errors import SlackApiError

from triagebot.render import Message
from triagebot.slack_port import (
    BoltSlack,
    MessageGone,
    RateLimited,
    SlackError,
    SlackPort,
)

CH = "C0000000000"


def _err(code: str, status: int = 200, headers: dict | None = None) -> SlackApiError:
    response = SimpleNamespace(
        data={"ok": False, "error": code},
        status_code=status,
        headers=headers or {},
        get=lambda k, d=None: {"error": code}.get(k, d),
    )
    return SlackApiError(f"The request failed: {code}", response)


class _Client:
    """Stub WebClient: records calls, raises `error` if set."""

    def __init__(self, error: Exception | None = None):
        self.error = error
        self.calls: list[tuple[str, dict]] = []

    def _call(self, name: str, /, **kw):
        self.calls.append((name, kw))
        if self.error:
            raise self.error
        return {
            "ok": True,
            "ts": "1.1",
            "messages": [{"ts": "1.1"}],
            "bot": {"app_id": "A0000000000"},
            "permalink": "https://example.slack.com/archives/C0000000000/p1",
        }

    def chat_postMessage(self, **kw):
        return self._call("chat_postMessage", **kw)

    def chat_update(self, **kw):
        return self._call("chat_update", **kw)

    def chat_getPermalink(self, **kw):
        return self._call("chat_getPermalink", **kw)

    def chat_postEphemeral(self, **kw):
        return self._call("chat_postEphemeral", **kw)

    def reactions_add(self, **kw):
        return self._call("reactions_add", **kw)

    def reactions_remove(self, **kw):
        return self._call("reactions_remove", **kw)

    def conversations_history(self, **kw):
        return self._call("conversations_history", **kw)

    def bots_info(self, **kw):
        return self._call("bots_info", **kw)


def test_bolt_maps_ratelimited_to_RateLimited():
    slack = BoltSlack(_Client(_err("ratelimited", 429, {"Retry-After": "7"})))
    with pytest.raises(RateLimited) as e:
        slack.post(CH, Message("t", []))
    assert e.value.retry_after == 7
    assert e.value.code == "ratelimited"


def test_bolt_ratelimited_defaults_retry_after():
    slack = BoltSlack(_Client(_err("ratelimited", 429)))
    with pytest.raises(RateLimited) as e:
        slack.post(CH, Message("t", []))
    assert e.value.retry_after == 30


def test_bolt_http_429_with_other_error_string_is_RateLimited():
    slack = BoltSlack(_Client(_err("something_else", 429, {"retry-after": "3"})))
    with pytest.raises(RateLimited) as e:
        slack.post(CH, Message("t", []))
    assert e.value.retry_after == 3


def test_bolt_errors_do_not_chain_the_slack_api_error():
    slack = BoltSlack(_Client(_err("channel_not_found")))
    with pytest.raises(SlackError) as e:
        slack.post(CH, Message("t", []))
    assert e.value.__cause__ is None
    assert e.value.__context__ is None


def test_bolt_message_not_found_on_add_reaction_is_MessageGone():
    with pytest.raises(MessageGone):
        BoltSlack(_Client(_err("message_not_found"))).add_reaction(CH, "1.1", "eyes")


def test_bolt_thread_not_found_is_MessageGone():
    with pytest.raises(MessageGone) as e:
        BoltSlack(_Client(_err("thread_not_found"))).reply(CH, "1.0", "hi")
    assert e.value.code == "thread_not_found"


def test_bolt_declares_the_port():
    assert SlackPort in BoltSlack.__mro__


@pytest.mark.parametrize("code", ["message_not_found", "cant_update_message"])
def test_bolt_maps_message_not_found_to_MessageGone(code):
    slack = BoltSlack(_Client(_err(code)))
    with pytest.raises(MessageGone) as e:
        slack.update(CH, "1.1", Message("t", []))
    assert e.value.code == code


def test_bolt_maps_other_errors_to_SlackError_with_code():
    slack = BoltSlack(_Client(_err("channel_not_found")))
    with pytest.raises(SlackError) as e:
        slack.post(CH, Message("secret body", []))
    assert e.value.code == "channel_not_found"
    assert "secret body" not in str(e.value)


def test_bolt_reaction_idempotent_errors_are_success():
    BoltSlack(_Client(_err("already_reacted"))).add_reaction(CH, "1.1", "eyes")
    BoltSlack(_Client(_err("no_reaction"))).remove_reaction(CH, "1.1", "eyes")


def test_bolt_other_reaction_errors_raise():
    with pytest.raises(SlackError):
        BoltSlack(_Client(_err("no_reaction"))).add_reaction(CH, "1.1", "eyes")


def test_bolt_post_and_update_send_expected_arguments():
    client = _Client()
    slack = BoltSlack(client)
    msg = Message("hello", [{"color": "#fff"}])
    assert slack.post(CH, msg) == "1.1"
    slack.update(CH, "1.1", msg)
    for _, kw in client.calls:
        assert kw["text"] == "hello"
        assert kw["attachments"] == [{"color": "#fff"}]
        assert kw["unfurl_links"] is False
        assert kw["unfurl_media"] is False
    assert client.calls[1][1]["ts"] == "1.1"


def test_bolt_reply_ephemeral_history_and_bot_app_id():
    client = _Client()
    slack = BoltSlack(client)
    assert slack.reply(CH, "1.0", "hi", broadcast=True) == "1.1"
    slack.ephemeral(CH, "U0000000000", "psst", thread_ts="1.0")
    assert slack.history(CH, 5) == [{"ts": "1.1"}]
    assert slack.bot_app_id("B0000000000") == "A0000000000"
    reply, ephemeral, history, bots = (kw for _, kw in client.calls)
    assert reply["thread_ts"] == "1.0"
    assert reply["reply_broadcast"] is True
    assert ephemeral["user"] == "U0000000000"
    assert ephemeral["thread_ts"] == "1.0"
    assert history["limit"] == 5
    assert bots["bot"] == "B0000000000"


def test_card_post_and_update_turn_off_slack_auto_parsing():
    client = _Client()
    slack = BoltSlack(client)
    slack.post(CH, Message("t", []))
    slack.update(CH, "1.1", Message("t", []))
    assert [kw["parse"] for _, kw in client.calls] == ["none", "none"]


def test_bolt_post_text_unfurls_and_permalink_names_the_message():
    client = _Client()
    slack = BoltSlack(client)
    assert slack.post_text(CH, "look") == "1.1"
    link = slack.permalink(CH, "1.0")
    assert link == "https://example.slack.com/archives/C0000000000/p1"
    post, getlink = (kw for _, kw in client.calls)
    assert post == {"channel": CH, "text": "look", "unfurl_links": True}
    assert getlink == {"channel": CH, "message_ts": "1.0"}
