# SPDX-License-Identifier: Apache-2.0
import json
import logging

import pytest

from tests.fakes import FakeSlack, make_cfg
from triagebot.presenter import Presenter, RetryLater
from triagebot.slack_port import RateLimited
from triagebot.status import BAR_HEX
from triagebot.store import Item, Store

CH = "C0000000000"
USER = "U0000000000"


@pytest.fixture
def parts(tmp_path):
    store = Store(str(tmp_path / "db.sqlite"), "T0000000000", "C0000000000")
    slack = FakeSlack()
    return store, slack, Presenter(make_cfg(channel_id=CH), store, slack)


def _run_item(**kw) -> Item:
    fields = {
        "key": "run:42",
        "kind": "run",
        "channel": CH,
        "ts": "",
        "owned": True,
        "phase": "working",
        "controller": "bot",
        "minimized": False,
        "data": {
            "workflow": "release",
            "tag": "v0.0.1",
            "attempt": 1,
            "outcome": "failed",
            "failed_jobs": ["build"],
            "url": "https://github.com/example-org/example/actions/runs/42",
            "mentions": [],
            "bar": "failed",
        },
    }
    fields.update(kw)
    return Item(**fields)


def _bot(slack, ts) -> set[str]:
    reactions = slack.messages[(CH, ts)]["reactions"]
    return {n for n, users in reactions.items() if "BOT" in users}


def test_post_and_refresh_render_run_items(parts):
    store, slack, presenter = parts
    item = _run_item()
    presenter.post(item)
    assert slack.messages[(CH, item.ts)]["attachments"][0]["color"] == BAR_HEX["red"]
    assert _bot(slack, item.ts) == {"eyes"}

    item.data["bar"] = "rerunning"
    presenter.refresh(item)
    assert slack.messages[(CH, item.ts)]["attachments"][0]["color"] == BAR_HEX["amber"]
    assert store.get_item("run:42").data["bar"] == "rerunning"


def test_take_and_resume_control(parts):
    store, slack, presenter = parts
    item = _run_item()
    presenter.post(item)

    presenter.take_control(item, USER)
    assert _bot(slack, item.ts) == set()
    reply = [c for c in slack.calls if c[0] == "reply"][-1]
    assert reply[2:] == (item.ts, f"Handing control to <@{USER}>", False)
    assert store.get_item("run:42").controller == USER

    presenter.set_phase(item, "rerunning")
    assert _bot(slack, item.ts) == set()

    presenter.resume_control(item)
    assert _bot(slack, item.ts) == {"rerunning-once"}
    assert store.get_item("run:42").controller == "bot"


def test_take_control_stores_controller_before_slack_calls(parts):
    store, slack, presenter = parts
    item = _run_item()
    presenter.post(item)
    slack.fail_next("reply", RateLimited(3))

    with pytest.raises(RetryLater):
        presenter.take_control(item, USER)

    assert store.get_item("run:42").controller == USER


def test_restore_unminimizes(parts):
    store, slack, presenter = parts
    item = _run_item()
    presenter.post(item)
    presenter.set_phase(item, "failed")
    assert store.get_item("run:42").minimized

    presenter.restore(item)
    assert not store.get_item("run:42").minimized
    assert (
        "• build"
        in slack.messages[(CH, item.ts)]["attachments"][0]["blocks"][0]["text"]["text"]
    )


def test_unowned_item_is_never_edited(parts, caplog):
    caplog.set_level(logging.INFO, logger="triagebot.audit")
    store, slack, presenter = parts
    item = _run_item(owned=False, ts="500.000001")

    presenter.set_phase(item, "failed")  # message missing: audited, not reposted
    assert [c[0] for c in slack.calls] == ["remove_reaction"]
    assert not store.get_item("run:42").minimized
    assert json.loads(caplog.records[-1].getMessage())["action"] == "message_gone"


def test_reaction_on_deleted_owned_message_reposts(parts):
    store, slack, presenter = parts
    item = _run_item()
    presenter.post(item)
    old = item.ts
    slack.delete_message(CH, old)

    presenter.set_phase(item, "rerunning")
    assert item.ts != old
    assert store.get_item("run:42").ts == item.ts
    assert _bot(slack, item.ts) == {"rerunning-once"}


def test_post_without_reaction_waits_for_resume_control(parts):
    store, slack, presenter = parts
    item = _run_item()
    presenter.post(item, react=False)
    assert item.controller == "bot"
    assert _bot(slack, item.ts) == set()

    presenter.set_phase(item, "rerunning")
    slack.delete_message(CH, item.ts)
    presenter.refresh(item)  # reposts, still without a reaction
    assert _bot(slack, item.ts) == set()
    assert [c for c in slack.calls if c[0] in ("add_reaction", "remove_reaction")] == []

    presenter.resume_control(item)
    assert _bot(slack, item.ts) == {"rerunning-once"}
    stored = store.get_item("run:42")
    assert stored.controller == "bot"
    assert "reactions_held" not in stored.data


def test_rate_limit_on_reaction_raises_retry_later(parts):
    _, slack, presenter = parts
    item = _run_item()
    presenter.post(item)
    slack.fail_next("remove_reaction", RateLimited(3))
    with pytest.raises(RetryLater) as exc:
        presenter.set_phase(item, "rerunning")
    assert exc.value.retry_after == 3


@pytest.mark.parametrize("path", ["refresh", "reply", "set_phase"])
def test_reposted_card_gets_its_reaction_after_a_rate_limit(parts, path):
    store, slack, presenter = parts
    item = _run_item()
    presenter.post(item)
    old_ts = item.ts
    slack.delete_message(CH, old_ts)

    def act(it: Item) -> None:
        if path == "refresh":
            presenter.refresh(it)
        elif path == "reply":
            presenter.reply(it, "Hello")
        else:
            presenter.set_phase(it, "rerunning")

    # The replacement post lands; only its reaction is rate-limited.
    slack.fail_next("add_reaction", RateLimited(3))
    with pytest.raises(RetryLater):
        act(item)
    replacement = store.get_item("run:42")
    assert replacement.ts != old_ts and _bot(slack, replacement.ts) == set()

    act(store.get_item("run:42"))  # the event is delivered again

    final = store.get_item("run:42")
    assert final.ts == replacement.ts
    assert len([c for c in slack.calls if c[0] == "post"]) == 2
    expected = "rerunning-once" if path == "set_phase" else "eyes"
    assert _bot(slack, final.ts) == {expected}
    assert "owed" not in final.data


def test_owed_reaction_is_dropped_once_a_person_has_control(parts):
    store, slack, presenter = parts
    item = _run_item()
    slack.fail_next("add_reaction", RateLimited(3))
    with pytest.raises(RetryLater):
        presenter.post(item)
    presenter.take_control(store.get_item("run:42"), USER)

    final = store.get_item("run:42")
    assert _bot(slack, final.ts) == set()
    assert "owed" not in final.data
