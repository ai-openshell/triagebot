# SPDX-License-Identifier: Apache-2.0
import dataclasses
import json
from types import MappingProxyType

import pytest

from tests.fakes import FakeSlack, make_cfg
from triagebot.config import WorkflowConfig
from triagebot.presenter import Presenter
from triagebot.reactions import Reactions
from triagebot.slack_port import RateLimited, SlackError
from triagebot.store import Item, Store

CH = "C0000000000"
PERSON = "U0000000001"
OTHER = "U0000000002"
BOT_USER = "U0000000099"


class Rig:
    def __init__(self, tmp_path):
        self.cfg = make_cfg(
            channel_id=CH,
            org="example-org",
            repos=("example",),
            workflows=MappingProxyType(
                {"release": WorkflowConfig(mode="post", mentions=())}
            ),
        )
        self.store = Store(str(tmp_path / "db.sqlite"), "T0000000000", "C0000000000")
        self.slack = FakeSlack()
        self.presenter = Presenter(self.cfg, self.store, self.slack)
        self.reactions = Reactions(self.cfg, self.store, self.presenter, BOT_USER)

    def post_issue(self, owned: bool = True) -> Item:
        item = Item(
            key="issue:example#7",
            kind="issue",
            channel=CH,
            ts="",
            owned=owned,
            phase="working",
            controller="bot",
            minimized=False,
            data={
                "repo": "example",
                "number": 7,
                "title": "Example title",
                "author": "octocat",
                "url": "https://github.com/example-org/example/issues/7",
                "labels": ["state:triage-needed"],
                "state": "open",
            },
        )
        self.presenter.post(item)
        return item

    def post_run(self, owned: bool = True) -> Item:
        item = Item(
            key="run:1",
            kind="run",
            channel=CH,
            ts="",
            owned=owned,
            phase="rerunning",
            controller="bot",
            minimized=False,
            data={
                "repo": "example",
                "workflow": "release",
                "tag": "v1",
                "outcome": "failed",
                "attempt": 1,
                "url": "https://github.com/example-org/example/actions/runs/1",
                "bar": "failed",
                "mentions": [],
            },
        )
        self.presenter.post(item)
        return item

    def event(self, item: Item, name: str, user: str = PERSON, **over) -> dict:
        ev = {
            "type": "reaction_added",
            "user": user,
            "reaction": name,
            "item": {"type": "message", "channel": item.channel, "ts": item.ts},
            "event_ts": "2000.000001",
        }
        ev.update(over)
        return ev

    def react(self, item: Item, name: str, user: str = PERSON, **over) -> None:
        self.slack.react_as(item.channel, item.ts, name, user)
        self.reactions.on_reaction_added(self.event(item, name, user, **over))

    def stored(self, key: str) -> Item:
        item = self.store.get_item(key)
        assert item is not None
        return item

    def calls(self, method: str) -> list[tuple]:
        return [c for c in self.slack.calls if c[0] == method]

    def bot_reactions(self, item: Item) -> set[str]:
        msg = self.slack.messages[(item.channel, item.ts)]
        return {n for n, users in msg["reactions"].items() if "BOT" in users}


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def _audits(caplog) -> list[dict]:
    return [
        json.loads(r.getMessage())
        for r in caplog.records
        if r.name == "triagebot.audit"
    ]


def test_person_eyes_takes_control_and_bot_reaction_removed(rig, caplog):
    caplog.set_level("INFO", logger="triagebot.audit")
    item = rig.post_issue()
    assert rig.bot_reactions(item) == {"eyes"}
    rig.react(item, "warning")

    stored = rig.stored(item.key)
    assert stored.controller == PERSON
    assert rig.bot_reactions(item) == set()
    replies = rig.calls("reply")
    assert len(replies) == 1
    assert f"<@{PERSON}>" in replies[0][3]
    assert _audits(caplog)[-1] == {
        "action": "reaction_take_control",
        "user": PERSON,
        "bot_id": "",
        "channel": CH,
        "correlation_id": "2000.000001",
    }


def test_person_check_minimizes_and_changes_no_labels(rig, caplog):
    caplog.set_level("INFO", logger="triagebot.audit")
    item = rig.post_issue()
    rig.react(item, "white_check_mark")

    stored = rig.stored(item.key)
    assert stored.phase == "done"
    assert stored.minimized is True
    assert stored.controller == PERSON
    assert stored.data["labels"] == ["state:triage-needed"]
    assert rig.calls("update")
    # The person's reaction is the status: the bot adds no copy of it.
    assert rig.bot_reactions(item) == set()
    assert [c for c in rig.calls("add_reaction") if c[3] == "white_check_mark"] == []
    assert _audits(caplog)[-1]["action"] == "reaction_terminal"


def test_bot_own_reaction_ignored(rig):
    item = rig.post_issue()
    rig.react(item, "warning", user=BOT_USER)
    assert rig.stored(item.key).controller == "bot"
    assert rig.calls("reply") == []


def test_thumbsup_ignored(rig):
    item = rig.post_issue()
    rig.react(item, "+1")
    assert rig.stored(item.key).controller == "bot"
    assert rig.calls("reply") == []


def test_reaction_on_thread_reply_ignored(rig):
    item = rig.post_issue()
    reply_ts = rig.slack.reply(CH, item.ts, "hello")
    rig.slack.react_as(CH, reply_ts, "white_check_mark", PERSON)
    rig.reactions.on_reaction_added(
        {
            "type": "reaction_added",
            "user": PERSON,
            "reaction": "white_check_mark",
            "item": {"type": "message", "channel": CH, "ts": reply_ts},
            "event_ts": "2000.000002",
        }
    )
    stored = rig.stored(item.key)
    assert stored.phase == "working"
    assert stored.controller == "bot"


def test_reaction_in_unconfigured_channel_ignored(rig):
    item = rig.post_issue()
    ev = rig.event(item, "warning")
    ev["item"]["channel"] = "C0000000009"
    rig.reactions.on_reaction_added(ev)
    assert rig.stored(item.key).controller == "bot"


def test_second_person_does_not_steal_control(rig):
    item = rig.post_issue()
    rig.react(item, "warning", user=PERSON)
    rig.react(item, "eyes", user=OTHER)
    assert rig.stored(item.key).controller == PERSON
    assert len(rig.calls("reply")) == 1


def test_person_x_on_run_notice_marks_failed_and_minimizes_owned(rig):
    item = rig.post_run()
    rig.react(item, "x")
    stored = rig.stored(item.key)
    assert stored.phase == "failed"
    assert stored.minimized is True
    assert stored.controller == PERSON
    assert rig.calls("update")


def test_terminal_reaction_on_unowned_notice_does_not_edit(rig):
    item = rig.post_run(owned=False)
    rig.react(item, "x")
    stored = rig.stored(item.key)
    assert stored.phase == "failed"
    assert stored.minimized is False
    assert rig.calls("update") == []


def test_rate_limited_is_audited_not_raised(rig, caplog):
    caplog.set_level("INFO", logger="triagebot.audit")
    item = rig.post_issue()
    rig.slack.fail_next("remove_reaction", RateLimited(5))
    rig.react(item, "warning")
    assert _audits(caplog)[-1]["action"] == "reaction_rate_limited"
    # Control passes before any Slack call, so the store never lags behind.
    assert rig.stored(item.key).controller == PERSON


def _minimized(rig, item) -> bool:
    return len(rig.slack.messages[(CH, item.ts)]["attachments"][0]["blocks"]) == 1


@pytest.mark.parametrize("failing", ["remove_reaction", "update", "reply"])
def test_terminal_reaction_survives_a_rate_limit_and_the_ticker_finishes(
    rig, caplog, failing
):
    caplog.set_level("INFO", logger="triagebot.audit")
    item = rig.post_issue()
    rig.slack.fail_next(failing, RateLimited(5))
    rig.react(item, "white_check_mark")

    # Slack will not send the reaction again: the decision is already stored.
    stored = rig.stored(item.key)
    assert (stored.phase, stored.controller, stored.minimized) == ("done", PERSON, True)
    assert _audits(caplog)[-1]["action"] == "reaction_rate_limited"

    rig.presenter.settle_owed()

    assert _minimized(rig, item)
    assert rig.bot_reactions(item) == set()
    thread = [m["text"] for m in rig.slack.messages.values() if m["thread_ts"]]
    assert thread == [f"Handing control to <@{PERSON}>"]
    assert "owed" not in rig.stored(item.key).data
    n_calls = len(rig.slack.calls)
    rig.presenter.settle_owed()
    assert len(rig.slack.calls) == n_calls


def test_slack_error_keeps_the_decision_and_the_ticker_gives_up_once(rig, caplog):
    caplog.set_level("INFO", logger="triagebot.audit")
    item = rig.post_issue()
    rig.slack.fail_next("update", SlackError("boom"))
    rig.react(item, "white_check_mark")

    stored = rig.stored(item.key)
    assert (stored.phase, stored.controller, stored.minimized) == ("done", PERSON, True)
    assert rig.bot_reactions(item) == set()
    assert _audits(caplog)[-1]["action"] == "reaction_failed"

    rig.slack.fail_next("update", SlackError("boom"))
    rig.presenter.settle_owed()
    assert _audits(caplog)[-1]["action"] == "settle_failed"
    assert "owed" not in rig.stored(item.key).data


def test_slack_error_is_audited_not_raised(rig, caplog):
    caplog.set_level("INFO", logger="triagebot.audit")
    item = rig.post_issue()
    rig.slack.fail_next("remove_reaction", SlackError("boom"))
    rig.react(item, "warning")
    assert _audits(caplog)[-1] == {
        "action": "reaction_failed",
        "user": PERSON,
        "bot_id": "",
        "channel": CH,
        "correlation_id": "2000.000001",
    }


def test_person_x_on_owned_open_issue_ends_it_as_done(rig):
    item = rig.post_issue()
    rig.react(item, "x")
    stored = rig.stored(item.key)
    assert stored.phase == "done"
    assert stored.minimized is True
    assert stored.controller == PERSON
    assert rig.calls("update")


def test_tada_on_issue_ignored(rig):
    item = rig.post_issue()
    before = rig.stored(item.key)
    n_calls = len(rig.slack.calls)
    rig.react(item, "tada")
    assert rig.stored(item.key) == before
    assert len(rig.slack.calls) == n_calls


@pytest.mark.parametrize(
    "emoji", ["waiting-for-someone-to-do-something", "hourglass_flowing_sand"]
)
def test_issue_only_emoji_on_run_ignored(rig, emoji):
    item = rig.post_run()
    before = rig.stored(item.key)
    n_calls = len(rig.slack.calls)
    rig.react(item, emoji)
    assert rig.stored(item.key) == before
    assert len(rig.slack.calls) == n_calls


def test_second_person_terminal_reaction_ends_item_keeps_control(rig):
    item = rig.post_issue()
    rig.react(item, "warning", user=PERSON)
    rig.react(item, "white_check_mark", user=OTHER)
    stored = rig.stored(item.key)
    assert stored.phase == "done"
    assert stored.minimized is True
    assert stored.controller == PERSON
    assert len(rig.calls("reply")) == 1


@pytest.mark.parametrize(
    "narrowed",
    [{"repos": ("other",)}, {"workflows": MappingProxyType({})}],
    ids=["repo removed", "workflow removed"],
)
def test_reaction_on_a_notice_whose_repo_or_workflow_left_the_config_is_ignored(
    rig, narrowed
):
    item = rig.post_run()
    cfg = dataclasses.replace(rig.cfg, **narrowed)
    rig.reactions = Reactions(
        cfg, rig.store, Presenter(cfg, rig.store, rig.slack), BOT_USER
    )
    before = rig.stored(item.key)
    n_calls = len(rig.slack.calls)
    rig.react(item, "x")
    assert rig.stored(item.key) == before
    assert len(rig.slack.calls) == n_calls


def test_owed_calls_for_a_repo_that_left_the_config_are_dropped_unsent(rig):
    item = rig.post_issue()
    rig.slack.fail_next("remove_reaction", RateLimited(5))
    rig.react(item, "warning")
    assert "owed" in rig.stored(item.key).data
    cfg = dataclasses.replace(rig.cfg, repos=("other",))
    n_calls = len(rig.slack.calls)

    Presenter(cfg, rig.store, rig.slack).settle_owed()

    assert len(rig.slack.calls) == n_calls
    assert "owed" not in rig.stored(item.key).data
