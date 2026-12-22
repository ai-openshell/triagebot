# SPDX-License-Identifier: Apache-2.0
import dataclasses
import json
import logging
from datetime import UTC, datetime, timedelta
from types import MappingProxyType

import pytest

from tests.fakes import FakeSlack, make_cfg
from triagebot.config import Config, WorkflowConfig
from triagebot.events import Envelope
from triagebot.presenter import Presenter, RetryLater
from triagebot.run_events import RunEvents
from triagebot.slack_port import RateLimited
from triagebot.status import BAR_HEX
from triagebot.store import Item, Store

CH = "C0000000000"
USER = "U0000000000"
WEBHOOK_BOT = "B0000000001"
MENTION = "<!subteam^S0000000000>"
RUN = 42
KEY = f"run:{RUN}"
URL1 = f"https://github.com/example-org/example/actions/runs/{RUN}/attempts/1"
URL2 = f"https://github.com/example-org/example/actions/runs/{RUN}/attempts/2"
T0 = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
APP = "A0000000000"
Verdict = Envelope.AnalysisResult


def _cfg() -> Config:
    return make_cfg(
        channel_id=CH,
        app_id=APP,
        org="example-org",
        repos=("example",),
        workflows=MappingProxyType(
            {
                "release": WorkflowConfig(mode="post", mentions=(MENTION,)),
                "nightly": WorkflowConfig(mode="find", mentions=(MENTION,)),
            }
        ),
    )


class Rig:
    def __init__(self, tmp_path):
        self.cfg = _cfg()
        self.store = Store(str(tmp_path / "db.sqlite"), "T0000000000", "C0000000000")
        self.slack = FakeSlack()
        # bots.info resolves the webhook's bot to this app.
        self.slack.bot_apps[WEBHOOK_BOT] = APP
        self.presenter = Presenter(self.cfg, self.store, self.slack)
        self.clock = T0
        self.events = RunEvents(
            self.cfg, self.store, self.slack, self.presenter, lambda: self.clock
        )

    def item(self):
        return self.store.get_item(KEY)

    def notice(self):
        item = self.item()
        return self.slack.messages[(item.channel, item.ts)]

    def bot_reactions(self) -> set[str]:
        return {n for n, users in self.notice()["reactions"].items() if "BOT" in users}

    def color(self) -> str:
        return self.notice()["attachments"][0]["color"]

    def calls(self, method: str) -> list[tuple]:
        return [c for c in self.slack.calls if c[0] == method]

    def replies(self) -> list[str]:
        return [c[3] for c in self.calls("reply")]


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def outcome(
    kind: str,
    eid: str,
    attempt: int = 1,
    workflow: str = "release",
    sent_at: datetime = T0,
) -> Envelope:
    payload = Envelope.RunOutcome(
        repo="example",
        workflow=workflow,
        run_id=RUN,
        attempt=attempt,
        tag="v0.1.0",
        failed_jobs=["build (linux)"] if kind == "run_failed" else [],
        url=f"https://github.com/example-org/example/actions/runs/{RUN}/attempts/{attempt}",
    )
    return Envelope(
        schema_version=1, id=eid, sent_at=sent_at.isoformat(), **{kind: payload}
    )


def failed(eid: str = "e1", attempt: int = 1, **kw) -> Envelope:
    return outcome("run_failed", eid, attempt, **kw)


def succeeded(eid: str = "e1", attempt: int = 1, **kw) -> Envelope:
    return outcome("run_succeeded", eid, attempt, **kw)


def started(eid: str, run_id: int = RUN, attempt: int = 1) -> Envelope:
    return Envelope(
        schema_version=1,
        id=eid,
        run_analysis_started=Envelope.AnalysisStarted(run_id=run_id, attempt=attempt),
    )


def result(
    eid: str, verdict, markdown: str = "Flaky network", attempt: int = 1
) -> Envelope:
    return Envelope(
        schema_version=1,
        id=eid,
        run_analysis_result=Envelope.AnalysisResult(
            run_id=RUN, attempt=attempt, verdict=verdict, markdown=markdown
        ),
    )


def rerun(eid: str, new_attempt: int = 2, url: str = URL2) -> Envelope:
    return Envelope(
        schema_version=1,
        id=eid,
        run_rerun_started=Envelope.RerunStarted(
            run_id=RUN, new_attempt=new_attempt, url=url
        ),
    )


def _audits(caplog) -> list[dict]:
    return [
        json.loads(r.getMessage())
        for r in caplog.records
        if r.name == "triagebot.audit"
    ]


def _webhook_notice(rig: Rig, ts: str = "999.000001") -> str:
    rig.slack.seed_message(
        CH,
        {
            "ts": ts,
            "text": f"nightly failed <{URL1}|run>",
            "attachments": [],
            "thread_ts": None,
            "bot_id": WEBHOOK_BOT,
        },
    )
    return ts


def test_first_pass_posts_green_notice_with_tada_minimized(rig):
    rig.events.handle(succeeded())

    item = rig.item()
    assert item.kind == "run"
    assert item.owned
    assert item.phase == "first_pass"
    assert item.minimized
    assert item.data["bar"] == "passed"
    assert item.data["mentions"] == []
    assert rig.color() == BAR_HEX["green"]
    assert rig.bot_reactions() == {"tada"}
    assert len(rig.calls("post")) == 1
    assert rig.calls("update") == []
    assert MENTION not in json.dumps(rig.notice()["attachments"])


def test_failure_posts_red_notice_with_mentions(rig):
    rig.events.handle(failed())

    item = rig.item()
    assert item.owned
    assert not item.minimized
    assert item.data["outcome"] == "failed"
    assert item.data["repo"] == "example"
    assert rig.color() == BAR_HEX["red"]
    assert MENTION in json.dumps(rig.notice()["attachments"])
    assert "build (linux)" in json.dumps(rig.notice()["attachments"])
    assert item.controller == "bot"
    assert rig.bot_reactions() == set()
    assert rig.calls("add_reaction") == []

    rig.events.handle(started("e2"))
    assert rig.item().phase == "working"
    assert rig.item().controller == "bot"
    assert rig.bot_reactions() == {"eyes"}


def test_replayed_failure_event_posts_one_notice(rig):
    rig.slack.fail_next("post", RateLimited(5))
    with pytest.raises(RetryLater):
        rig.events.handle(failed())
    assert rig.item() is None
    rig.events.handle(failed())
    rig.events.handle(failed())

    # Two post calls: the rate-limited one and the one that landed.
    assert len(rig.calls("post")) == 2
    assert len(rig.slack.messages) == 1
    assert rig.color() == BAR_HEX["red"]
    assert rig.bot_reactions() == set()


def test_replayed_first_pass_posts_one_notice_with_tada(rig):
    rig.slack.fail_next("add_reaction", RateLimited(5))
    with pytest.raises(RetryLater):
        rig.events.handle(succeeded())
    rig.events.handle(succeeded())

    assert len(rig.calls("post")) == 1
    assert rig.bot_reactions() == {"tada"}


def test_rerun_verdict_sets_rerunning_then_amber_on_rerun_started(rig):
    rig.events.handle(failed())
    rig.events.handle(started("e2"))
    rig.events.handle(result("e3", Verdict.RERUN, markdown="**Flaky** <network>"))

    item = rig.item()
    assert item.phase == "rerunning"
    assert rig.bot_reactions() == {"rerunning-once"}
    assert rig.color() == BAR_HEX["red"]
    assert rig.replies()[0].startswith("*Failure analysis*\n")
    assert "&lt;network&gt;" in rig.replies()[0]

    rig.events.handle(rerun("e4"))

    assert rig.item().data["bar"] == "rerunning"
    assert rig.color() == BAR_HEX["amber"]
    assert rig.item().phase == "rerunning"
    assert rig.replies()[1] == f"Rerun started: <{URL2}|attempt 2>"
    assert all(c[2] == item.ts for c in rig.calls("reply"))


def test_rerun_started_does_not_link_non_github_url(rig):
    rig.events.handle(failed())
    rig.events.handle(rerun("e2", url="https://example.com/a&b"))

    assert rig.replies() == ["Rerun started: attempt 2"]


def test_replayed_analysis_result_replies_once(rig):
    rig.events.handle(failed())
    rig.events.handle(started("e2"))
    rig.slack.fail_next("add_reaction", RateLimited(5))
    with pytest.raises(RetryLater):
        rig.events.handle(result("e3", Verdict.RERUN))
    rig.events.handle(result("e3", Verdict.RERUN))

    assert len(rig.calls("reply")) == 1
    assert rig.item().phase == "rerunning"
    assert rig.bot_reactions() == {"rerunning-once"}


def test_replayed_rerun_started_replies_once(rig):
    rig.events.handle(failed())
    rig.slack.fail_next("reply", RateLimited(5))
    with pytest.raises(RetryLater):
        rig.events.handle(rerun("e2"))
    rig.events.handle(rerun("e2"))
    rig.events.handle(rerun("e2"))

    posted = [m["text"] for m in rig.slack.messages.values() if m["thread_ts"]]
    assert posted == [f"Rerun started: <{URL2}|attempt 2>"]
    # The rate-limited call and the one that landed; the second replay skips.
    assert len(rig.calls("reply")) == 2
    assert rig.color() == BAR_HEX["amber"]


def test_rerun_pass_sets_done_green(rig):
    rig.events.handle(failed())
    rig.events.handle(started("e2"))
    rig.events.handle(result("e3", Verdict.RERUN))
    rig.events.handle(rerun("e4"))
    rig.events.handle(succeeded("e5", attempt=2))

    item = rig.item()
    assert item.phase == "done"
    assert item.minimized
    assert item.data["bar"] == "passed"
    assert rig.color() == BAR_HEX["green"]
    assert rig.bot_reactions() == {"white_check_mark"}
    assert rig.replies()[-1] == f"Attempt 2 passed: <{URL2}|run>"
    assert len(rig.calls("post")) == 1


def test_failed_rerun_sets_failed_at_once(rig):
    rig.events.handle(failed())
    rig.events.handle(started("e2"))
    rig.events.handle(result("e3", Verdict.RERUN))
    rig.events.handle(rerun("e4"))
    rig.events.handle(failed("e5", attempt=2))

    item = rig.item()
    assert item.phase == "failed"
    assert item.minimized
    assert item.data["bar"] == "failed"
    assert rig.color() == BAR_HEX["red"]
    assert rig.bot_reactions() == {"x"}
    assert rig.replies()[-1] == f"Attempt 2 failed: <{URL2}|run>"
    assert len(rig.calls("post")) == 1


def test_failed_rerun_with_person_in_control_changes_no_reactions(rig):
    rig.events.handle(failed())
    rig.events.handle(started("e2"))
    rig.presenter.take_control(rig.item(), USER)
    rig.slack.calls.clear()
    rig.events.handle(failed("e3", attempt=2))

    item = rig.item()
    assert item.phase == "failed"
    assert item.controller == USER
    assert item.minimized
    assert rig.calls("add_reaction") == []
    assert rig.calls("remove_reaction") == []
    assert rig.color() == BAR_HEX["red"]


def test_failed_rerun_then_no_rerun_verdict_sets_failed(rig):
    rig.events.handle(failed())
    rig.events.handle(started("e2"))
    rig.events.handle(result("e3", Verdict.RERUN))
    rig.events.handle(rerun("e4"))
    rig.events.handle(failed("e5", attempt=2))

    assert rig.item().phase == "failed"
    assert rig.bot_reactions() == {"x"}

    rig.events.handle(started("e6", attempt=2))
    assert rig.bot_reactions() == {"eyes"}
    rig.events.handle(result("e7", Verdict.NO_RERUN, attempt=2))

    item = rig.item()
    assert item.phase == "failed"
    assert item.minimized
    assert rig.bot_reactions() == {"x"}
    assert rig.color() == BAR_HEX["red"]
    assert len(rig.calls("post")) == 1


def test_error_verdict_sets_warning(rig):
    rig.events.handle(failed())
    rig.events.handle(started("e2"))
    rig.events.handle(result("e3", Verdict.ERROR))

    assert rig.item().phase == "error"
    assert rig.bot_reactions() == {"warning"}
    assert rig.replies()[0].startswith("*Failure analysis*")


def test_find_mode_uses_webhook_message_and_never_edits_it(rig):
    ts = _webhook_notice(rig)
    rig.events.handle(failed(workflow="nightly"))
    rig.events.handle(started("e2"))
    rig.events.handle(result("e3", Verdict.RERUN))
    rig.events.handle(rerun("e4"))
    rig.events.handle(succeeded("e5", attempt=2, workflow="nightly"))

    item = rig.item()
    assert item.ts == ts
    assert not item.owned
    assert item.phase == "done"
    assert not item.minimized
    assert rig.calls("post") == []
    assert rig.calls("update") == []
    assert rig.bot_reactions() == {"white_check_mark"}
    assert len(rig.calls("reply")) == 3
    assert all(c[2] == ts for c in rig.calls("reply"))


def test_find_mode_item_is_unowned_and_gets_reactions_and_replies(rig):
    ts = _webhook_notice(rig)
    rig.events.handle(failed(workflow="nightly"))

    item = rig.item()
    assert not item.owned
    assert item.ts == ts
    assert rig.bot_reactions() == set()

    rig.events.handle(started("e2"))
    assert rig.bot_reactions() == {"eyes"}
    rig.events.handle(result("e3", Verdict.NO_RERUN))

    assert rig.item().phase == "failed"
    assert rig.bot_reactions() == {"x"}
    assert rig.replies()[0].startswith("*Failure analysis*")
    assert rig.calls("post") == []
    assert rig.calls("update") == []


def test_find_mode_first_pass_reacts_on_webhook_message(rig):
    ts = _webhook_notice(rig)
    rig.events.handle(succeeded(workflow="nightly"))

    item = rig.item()
    assert item.ts == ts
    assert not item.owned
    assert item.phase == "first_pass"
    assert rig.bot_reactions() == {"tada"}
    assert rig.calls("post") == []
    assert rig.calls("update") == []


def test_find_mode_retries_until_5_minutes_then_posts(rig):
    event = failed(workflow="nightly")
    rig.clock = T0 + timedelta(minutes=4, seconds=59)
    with pytest.raises(RetryLater):
        rig.events.handle(event)
    assert rig.item() is None
    assert rig.calls("post") == []

    rig.clock = T0 + timedelta(minutes=5)
    rig.events.handle(event)

    item = rig.item()
    assert item.owned
    assert len(rig.calls("post")) == 1
    assert rig.color() == BAR_HEX["red"]
    assert MENTION in json.dumps(rig.notice()["attachments"])


def test_find_mode_rate_limit_raises_retry_later(rig):
    rig.slack.fail_next("history", RateLimited(9))
    with pytest.raises(RetryLater) as exc:
        rig.events.handle(failed(workflow="nightly"))
    assert exc.value.retry_after == 9
    assert rig.item() is None


def test_unknown_workflow_is_ignored(rig, caplog):
    caplog.set_level(logging.INFO, logger="triagebot.audit")
    rig.events.handle(failed(workflow="other"))

    assert rig.slack.calls == []
    assert rig.item() is None
    assert _audits(caplog)[-1] == {
        "action": "ignored_unknown_workflow",
        "user": None,
        "bot_id": "",
        "channel": CH,
        "correlation_id": "e1",
    }


def test_analysis_for_unknown_run_is_ignored(rig, caplog):
    caplog.set_level(logging.INFO, logger="triagebot.audit")
    rig.events.handle(started("e1", run_id=99))
    rig.events.handle(result("e2", Verdict.RERUN))
    rig.events.handle(rerun("e3"))
    rig.events.handle(succeeded("e4", attempt=2))

    assert rig.slack.calls == []
    assert rig.store.get_item("run:99") is None
    assert rig.item() is None
    assert [a["action"] for a in _audits(caplog)] == ["ignored_unknown_item"] * 4


def test_reposted_failure_notice_stays_without_reaction(rig):
    rig.events.handle(failed())
    rig.slack.delete_message(CH, rig.item().ts)
    rig.events.handle(rerun("e2"))

    # rerun.started releases the hold after the repost, so the reaction lands
    # on the new message once and only then.
    assert len(rig.calls("post")) == 2
    assert [c[3] for c in rig.calls("add_reaction")] == ["eyes"]
    assert rig.bot_reactions() == {"eyes"}


def test_verdict_without_analysis_started_still_reacts(rig):
    rig.events.handle(failed())
    rig.events.handle(result("e2", Verdict.NO_RERUN))

    item = rig.item()
    assert item.phase == "failed"
    assert item.minimized
    assert rig.bot_reactions() == {"x"}


def test_replayed_analysis_started_adds_eyes(rig):
    rig.events.handle(failed())
    rig.slack.fail_next("add_reaction", RateLimited(5))
    with pytest.raises(RetryLater):
        rig.events.handle(started("e2"))
    rig.events.handle(started("e2"))

    assert rig.bot_reactions() == {"eyes"}


def test_rerun_pass_without_analysis_still_reacts(rig):
    rig.events.handle(failed())
    rig.events.handle(succeeded("e2", attempt=2))

    assert rig.item().phase == "done"
    assert rig.bot_reactions() == {"white_check_mark"}


def _look_alike(rig: Rig, ts: str, **kw) -> None:
    rig.slack.seed_message(
        CH,
        {"ts": ts, "text": f"see <{URL1}|run>", "attachments": [], "thread_ts": None}
        | kw,
    )


def _assert_not_adopted(rig: Rig, ts: str) -> None:
    event = failed(workflow="nightly")
    rig.clock = T0 + timedelta(minutes=1)
    with pytest.raises(RetryLater):
        rig.events.handle(event)
    assert rig.item() is None

    rig.clock = T0 + timedelta(minutes=5)
    rig.events.handle(event)
    item = rig.item()
    assert item.owned
    assert item.ts != ts
    assert len(rig.calls("post")) == 1
    assert (CH, ts) not in {(c[1], c[2]) for c in rig.calls("reply")}


def test_find_mode_ignores_look_alike_from_a_person(rig):
    _look_alike(rig, "999.000001", user=USER)
    _assert_not_adopted(rig, "999.000001")


def test_find_mode_ignores_look_alike_from_another_bot(rig):
    rig.slack.bot_apps["B0000000009"] = "A0000000009"
    _look_alike(rig, "999.000001", bot_id="B0000000009")
    _assert_not_adopted(rig, "999.000001")


def test_find_mode_ignores_own_issue_card_with_run_url(rig):
    # TriageBot's own issue card quoting the run URL from an issue body.
    rig.slack.bot_apps["B0000000000"] = "A0000000000"
    _look_alike(rig, "999.000002", bot_id="B0000000000")
    rig.store.put_item(
        Item(
            key="issue:example#7",
            kind="issue",
            channel=CH,
            ts="999.000002",
            owned=True,
            phase="working",
            controller="bot",
            minimized=False,
            data={},
        )
    )
    _assert_not_adopted(rig, "999.000002")
    assert rig.store.get_item("issue:example#7").ts == "999.000002"


def test_find_mode_ignores_webhook_message_owned_by_another_item(rig):
    ts = _webhook_notice(rig)
    rig.store.put_item(
        Item(
            key="run:7",
            kind="run",
            channel=CH,
            ts=ts,
            owned=False,
            phase="working",
            controller="bot",
            minimized=False,
            data={},
        )
    )
    _assert_not_adopted(rig, ts)


def test_replayed_find_mode_event_does_not_look_up_again(rig):
    ts = _webhook_notice(rig)
    rig.slack.fail_next("add_reaction", RateLimited(5))
    with pytest.raises(RetryLater):
        rig.events.handle(succeeded(workflow="nightly"))
    assert rig.item().ts == ts
    rig.events.handle(succeeded(workflow="nightly"))
    rig.events.handle(succeeded(workflow="nightly"))

    assert len(rig.calls("history")) == 1
    assert rig.calls("post") == []
    assert rig.item().ts == ts
    assert rig.bot_reactions() == {"tada"}


def test_replayed_find_mode_failure_does_not_look_up_again(rig):
    ts = _webhook_notice(rig)
    rig.events.handle(failed(workflow="nightly"))
    rig.events.handle(failed(workflow="nightly"))

    assert len(rig.calls("history")) == 1
    assert rig.calls("post") == []
    assert rig.item().ts == ts


def test_replayed_later_outcome_replies_once(rig):
    rig.events.handle(failed())
    rig.events.handle(started("e2"))
    rig.events.handle(result("e3", Verdict.RERUN))
    rig.events.handle(rerun("e4"))
    rig.slack.fail_next("add_reaction", RateLimited(5))
    with pytest.raises(RetryLater):
        rig.events.handle(succeeded("e5", attempt=2))
    rig.events.handle(succeeded("e5", attempt=2))

    assert rig.replies().count(f"Attempt 2 passed: <{URL2}|run>") == 1
    item = rig.item()
    assert item.phase == "done"
    assert item.minimized
    assert rig.bot_reactions() == {"white_check_mark"}
    assert rig.color() == BAR_HEX["green"]


def test_replayed_later_failure_after_update_limit_replies_once(rig):
    rig.events.handle(failed())
    rig.slack.fail_next("update", RateLimited(5))
    with pytest.raises(RetryLater):
        rig.events.handle(failed("e2", attempt=2))
    rig.events.handle(failed("e2", attempt=2))

    assert rig.replies().count(f"Attempt 2 failed: <{URL2}|run>") == 1
    assert rig.item().data["attempt"] == 2
    assert "failed (attempt 2)" in rig.notice()["text"]


def test_later_outcome_repost_shows_new_state(rig):
    rig.events.handle(failed())
    rig.slack.delete_message(CH, rig.item().ts)
    rig.events.handle(succeeded("e2", attempt=2))

    posts = rig.calls("post")
    assert len(posts) == 2
    assert posts[1][2].text == "OpenShell release v0.1.0 passed (attempt 2)"
    assert posts[1][2].attachments[0]["color"] == BAR_HEX["green"]
    assert rig.item().phase == "done"


def test_unknown_verdict_is_ignored(rig, caplog):
    rig.events.handle(failed())
    rig.slack.calls.clear()
    caplog.set_level(logging.INFO, logger="triagebot.audit")
    rig.events.handle(result("e2", Verdict.VERDICT_UNSPECIFIED))

    assert rig.slack.calls == []
    assert rig.item().phase == "working"
    assert _audits(caplog)[-1] == {
        "action": "ignored_unknown_verdict",
        "user": None,
        "bot_id": "",
        "channel": CH,
        "correlation_id": "e2",
    }


def test_unknown_repo_is_ignored(rig, caplog):
    caplog.set_level(logging.INFO, logger="triagebot.audit")
    event = failed()
    event.run_failed.repo = "other"
    rig.events.handle(event)

    assert rig.slack.calls == []
    assert rig.item() is None
    assert _audits(caplog)[-1]["action"] == "ignored_unknown_repo"
    assert _audits(caplog)[-1]["correlation_id"] == "e1"


def test_repo_matches_config_in_any_case_and_stores_config_spelling(rig):
    event = failed()
    event.run_failed.repo = "Example"
    rig.events.handle(event)

    item = rig.item()
    assert item is not None
    assert item.data["repo"] == "example"
    assert len(rig.calls("post")) == 1


def test_human_controller_keeps_reactions_off(rig):
    rig.events.handle(failed())
    rig.presenter.take_control(rig.item(), USER)
    rig.events.handle(started("e2"))
    rig.events.handle(result("e3", Verdict.RERUN))

    item = rig.item()
    assert item.controller == USER
    assert item.phase == "rerunning"
    assert rig.calls("add_reaction") == []


@pytest.mark.parametrize(
    "narrowed",
    [{"repos": ("other",)}, {"workflows": MappingProxyType({})}],
    ids=["repo removed", "workflow removed"],
)
def test_notice_stored_under_an_earlier_config_gets_no_follow_up(rig, narrowed, caplog):
    rig.events.handle(failed())
    rig.slack.calls.clear()
    cfg = dataclasses.replace(rig.cfg, **narrowed)
    events = RunEvents(
        cfg, rig.store, rig.slack, Presenter(cfg, rig.store, rig.slack), lambda: T0
    )
    caplog.set_level(logging.INFO, logger="triagebot.audit")

    events.handle(started("e2"))
    events.handle(result("e3", Verdict.RERUN))

    assert rig.slack.calls == []
    assert rig.item().phase == "working"
    assert [json.loads(r.message)["action"] for r in caplog.records] == [
        "ignored_retired_item",
        "ignored_retired_item",
    ]


def _rerun_passed(rig: Rig) -> None:
    rig.events.handle(failed())
    rig.events.handle(succeeded("e2", attempt=2))
    assert rig.color() == BAR_HEX["green"]
    assert rig.bot_reactions() == {"white_check_mark"}


def _assert_still_passed(rig: Rig) -> None:
    item = rig.item()
    assert item.phase == "done"
    assert item.data["bar"] == "passed"
    assert item.data["attempt"] == 2
    assert rig.color() == BAR_HEX["green"]
    assert rig.bot_reactions() == {"white_check_mark"}


def test_late_rerun_started_after_the_rerun_passed_changes_nothing(rig, caplog):
    caplog.set_level(logging.INFO, logger="triagebot.audit")
    _rerun_passed(rig)
    replies = len(rig.replies())

    rig.events.handle(rerun("e3", new_attempt=2))

    _assert_still_passed(rig)
    assert len(rig.replies()) == replies
    assert _audits(caplog)[-1]["action"] == "ignored_superseded_attempt"


def test_late_analysis_of_the_first_attempt_is_reported_without_status_change(rig):
    _rerun_passed(rig)

    rig.events.handle(started("e3", attempt=1))
    rig.events.handle(result("e4", Verdict.RERUN, attempt=1))

    _assert_still_passed(rig)
    assert rig.replies()[-1].startswith("*Failure analysis*")


def test_late_outcome_of_an_older_attempt_is_ignored(rig):
    rig.events.handle(failed())
    rig.events.handle(succeeded("e2", attempt=3))

    rig.events.handle(failed("e3", attempt=2))

    item = rig.item()
    assert item.phase == "done"
    assert item.data["attempt"] == 3
    assert rig.color() == BAR_HEX["green"]
    assert rig.replies()[-1].startswith("Attempt 3 passed")


def test_analysis_of_the_failed_rerun_still_moves_it_on(rig):
    rig.events.handle(failed())
    rig.events.handle(failed("e2", attempt=2))

    rig.events.handle(started("e3", attempt=2))

    assert rig.item().phase == "working"
    assert rig.bot_reactions() == {"eyes"}
