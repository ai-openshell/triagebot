# SPDX-FileCopyrightText: Copyright (c) 2025-2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
import pytest

from tests.fakes import FakeSlack
from triagebot.render import Message
from triagebot.slack_port import MessageGone, SlackError

CH = "C0000000000"


def test_posted_messages_appear_in_history_newest_first_with_bot_id():
    slack = FakeSlack()
    first = slack.post(CH, Message("one", [{"a": 1}]))
    second = slack.post(CH, Message("two", []))
    history = slack.history(CH, 10)
    assert [m["ts"] for m in history] == [second, first]
    assert history[1]["text"] == "one"
    assert history[1]["attachments"] == [{"a": 1}]
    assert history[0]["bot_id"] == "B0000000000"
    assert slack.history(CH, 1)[0]["ts"] == second
    assert slack.history("C0000000001", 10) == []


def test_bot_id_is_configurable():
    slack = FakeSlack(bot_id="B0000000001")
    slack.post(CH, Message("x", []))
    assert slack.history(CH, 1)[0]["bot_id"] == "B0000000001"


def test_replies_are_in_messages_but_not_history():
    slack = FakeSlack()
    ts = slack.post(CH, Message("x", []))
    reply_ts = slack.reply(CH, ts, "hi")
    assert (CH, reply_ts) in slack.messages
    assert [m["ts"] for m in slack.history(CH, 10)] == [ts]


def test_seeded_messages_are_in_messages_and_history_and_reactable():
    slack = FakeSlack()
    slack.seed_message(CH, {"ts": "1.1", "text": "t", "user": "U0000000000"})
    assert slack.messages[(CH, "1.1")]["reactions"] == {}
    assert slack.history(CH, 10)[0]["user"] == "U0000000000"
    slack.add_reaction(CH, "1.1", "eyes")
    slack.react_as(CH, "1.1", "eyes", "U0000000000")
    assert slack.messages[(CH, "1.1")]["reactions"]["eyes"] == {"BOT", "U0000000000"}


def test_unknown_message_raises_message_gone():
    slack = FakeSlack()
    for call in (
        lambda: slack.update(CH, "9.9", Message("x", [])),
        lambda: slack.add_reaction(CH, "9.9", "eyes"),
        lambda: slack.remove_reaction(CH, "9.9", "eyes"),
    ):
        with pytest.raises(MessageGone) as e:
            call()
        assert e.value.code == "message_not_found"
    with pytest.raises(MessageGone) as e:
        slack.reply(CH, "9.9", "hi")
    assert e.value.code == "thread_not_found"


def test_delete_message_removes_it_everywhere():
    slack = FakeSlack()
    ts = slack.post(CH, Message("x", []))
    slack.delete_message(CH, ts)
    assert slack.history(CH, 10) == []
    with pytest.raises(MessageGone):
        slack.update(CH, ts, Message("y", []))


def test_bot_app_id_unknown_bot_raises_and_none_entry_is_allowed():
    slack = FakeSlack()
    slack.bot_apps["B0000000002"] = None
    assert slack.bot_app_id("B0000000002") is None
    with pytest.raises(SlackError) as e:
        slack.bot_app_id("B0000000003")
    assert e.value.code == "bot_not_found"
