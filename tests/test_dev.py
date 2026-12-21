# SPDX-FileCopyrightText: Copyright (c) 2025-2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.fakes import FakeSlack
from triagebot import audit, config, dev
from triagebot.dev import DevError
from triagebot.events import MAX_BYTES
from triagebot.slack_port import RateLimited

FIXTURES = Path(__file__).parent.parent / "fixtures" / "events"
CH = "C0000000000"
TOPIC = "projects/example-project/topics/triagebot"
FAKE_TOKEN = "xoxb-fake-token-for-tests"
ORDER = [
    "issue_triage_requested",
    "issue_contributor_context",
    "issue_triage_report",
    "issue_triage_failed",
    "issue_state_changed",
    "run_failed",
    "run_analysis_started",
    "run_analysis_result",
    "run_rerun_started",
    "run_succeeded",
]
CONFIG_YAML = f"""\
team_id: T0000000000
channel_id: {CH}
app_id: A0000000000
bot_id: B0000000000
webhook_bot_ids: [B0000000001]
org: example-org
repos: [openshell]
workflows:
  Release:
    mode: post
    mentions: []
github_client_id: Iv0000000000
db_path: ":memory:"
pubsub_subscription: projects/example-project/subscriptions/triagebot
"""


def fixture(name: str) -> str:
    return str(FIXTURES / f"{name}.json")


def _cfg(tmp_path: Path):
    path = tmp_path / "config.yaml"
    path.write_text(CONFIG_YAML)
    return str(path), config.load(str(path))


def _intake(tmp_path: Path, slack: FakeSlack, db: str = ":memory:"):
    _, cfg = _cfg(tmp_path)
    return dev.build_intake(cfg, slack, lambda: datetime.now(UTC), db)


def _event(tmp_path: Path, name: str, event_id: str, key: str = "k") -> str:
    path = tmp_path / name
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": event_id,
                "ordering_key": key,
                "sent_at": "2026-12-21T12:00:00Z",
                "issue_state_changed": {
                    "issue": {"repo": "openshell", "number": 1},
                    "labels": [],
                    "state": "open",
                    "actor": "octocat",
                },
            }
        )
    )
    return str(path)


class FakeIntake:
    def __init__(self, outcomes: list[str] | None = None):
        self.seen: list[tuple[bytes, str]] = []
        self._outcomes = outcomes or []

    def handle_bytes(self, data: bytes, *, message_id: str = "") -> str:
        self.seen.append((data, message_id))
        return self._outcomes.pop(0) if self._outcomes else "ack"


class FakePublisher:
    def __init__(self) -> None:
        self.sent: list[tuple[str, bytes, str]] = []

    def publish(self, topic: str, data: bytes, *, ordering_key: str):
        self.sent.append((topic, data, ordering_key))

        class Done:
            def result(self) -> str:
                return "id"

        return Done()


@pytest.fixture
def fake_slack(monkeypatch):
    """Replace the real Slack client factory; records the tokens it was given."""
    slack = FakeSlack()
    tokens: list[str] = []

    def make(token: str):
        tokens.append(token)
        return slack

    monkeypatch.setattr(dev, "_make_slack", make)
    slack.tokens = tokens  # type: ignore[attr-defined]
    return slack


def _run_main(argv: list[str]) -> SystemExit:
    with pytest.raises(SystemExit) as exc:
        dev.main(argv)
    return exc.value


# loading and validation


def test_replay_feeds_intake_in_file_order(tmp_path, capsys):
    a = _event(tmp_path, "a.json", "a")
    b = _event(tmp_path, "b.json", "b")
    intake = FakeIntake()
    outcomes = dev.replay(intake, dev.load_fixtures([b, a]))
    assert [json.loads(d)["id"] for d, _ in intake.seen] == ["b", "a"]
    assert [m for _, m in intake.seen] == ["b.json", "a.json"]
    assert outcomes == ["ack", "ack"]
    assert capsys.readouterr().out.splitlines() == [f"ack: {b}", f"ack: {a}"]


def test_replay_stops_at_the_first_file_that_is_not_acked(tmp_path, capsys):
    paths = [_event(tmp_path, f"{n}.json", n) for n in "abc"]
    intake = FakeIntake(["ack", "nack", "ack"])
    outcomes = dev.replay(intake, dev.load_fixtures(paths), lambda: "failed (Boom)")
    assert outcomes == ["ack", "nack"]
    assert len(intake.seen) == 2
    out = capsys.readouterr().out
    assert f"nack: {paths[1]}: failed (Boom)" in out
    assert "stopped" in out


def test_id_suffix_rewrites_ids(tmp_path):
    path = _event(tmp_path, "a.json", "abc")
    [(_, data)] = dev.load_fixtures([path], "-2")
    assert json.loads(data)["id"] == "abc-2"
    assert json.loads(data)["issue_state_changed"]["actor"] == "octocat"
    [(_, same)] = dev.load_fixtures([path])
    assert json.loads(same)["id"] == "abc"


def test_id_suffix_rejects_a_file_without_an_id(tmp_path):
    path = tmp_path / "a.json"
    path.write_text('{"x": 1}')
    with pytest.raises(DevError, match="no string id"):
        dev.load_fixtures([str(path)], "-2")


def test_id_suffix_rejects_invalid_json(tmp_path):
    path = tmp_path / "a.json"
    path.write_text("{not json")
    with pytest.raises(DevError, match="not valid JSON"):
        dev.load_fixtures([str(path)], "-2")


@pytest.mark.parametrize(
    "text", ["{not json", '{"x": 1}', '{"schema_version": 2, "id": "a"}']
)
def test_invalid_event_is_refused_before_anything_is_sent(tmp_path, text):
    good = _event(tmp_path, "good.json", "g")
    bad = tmp_path / "bad.json"
    bad.write_text(text)
    with pytest.raises(DevError, match=r"bad\.json: not a valid event") as exc:
        dev.load_fixtures([good, str(bad)])
    assert text not in str(exc.value)


def test_oversized_file_is_refused(tmp_path):
    big = tmp_path / "big.json"
    big.write_bytes(b" " * (MAX_BYTES + 1))
    with pytest.raises(DevError, match="too large"):
        dev.load_fixtures([str(big)])


def test_non_regular_file_is_refused(tmp_path):
    with pytest.raises(DevError, match="not a regular file"):
        dev.load_fixtures([str(tmp_path)])


def test_unreadable_file_is_a_dev_error(tmp_path):
    with pytest.raises(DevError, match="cannot be read"):
        dev.load_fixtures([str(tmp_path / "missing.json")])


def test_channel_must_match_config(tmp_path):
    _, cfg = _cfg(tmp_path)
    dev.check_channel(cfg, CH)
    with pytest.raises(DevError, match="refusing"):
        dev.check_channel(cfg, "C0000000001")


# publish


def test_publish_sends_each_file_with_its_ordering_key(tmp_path, capsys):
    path = _event(tmp_path, "a.json", "a", key="issue:x#1")
    pub = FakePublisher()
    assert dev.publish(pub, TOPIC, dev.load_fixtures([path], "-s")) == 1
    [(topic, data, key)] = pub.sent
    assert (topic, key, json.loads(data)["id"]) == (TOPIC, "issue:x#1", "a-s")
    assert capsys.readouterr().out == f"published: {path}\n"


def test_publish_rejects_a_malformed_topic(tmp_path):
    path = _event(tmp_path, "a.json", "a")
    with pytest.raises(DevError, match="--topic"):
        dev.publish(FakePublisher(), "nonsense", dev.load_fixtures([path]))


def test_publish_command_validates_files_before_the_pubsub_client_is_built(
    tmp_path, monkeypatch
):
    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    built: list[object] = []
    import google.cloud.pubsub_v1 as pubsub_v1

    monkeypatch.setattr(pubsub_v1, "PublisherClient", lambda **kw: built.append(kw))
    err = _run_main(["publish", "--topic", TOPIC, str(bad)])
    assert "not a valid event" in str(err)
    assert built == []
    err = _run_main(["publish", "--topic", "nonsense", str(bad)])
    assert "--topic" in str(err)
    assert built == []


# replay through the real handlers


def _kinds(slack: FakeSlack) -> list[str]:
    return [c[0] for c in slack.calls if c[0] in ("post", "reply", "update")]


def test_every_fixture_replays_through_the_real_handlers(tmp_path, capsys):
    slack = FakeSlack()
    intake = _intake(tmp_path, slack)
    files = [fixture(n) for n in ORDER]
    assert sorted(Path(f).stem for f in files) == sorted(
        p.stem for p in FIXTURES.glob("*.json")
    )
    outcomes = dev.replay(intake, dev.load_fixtures(files))
    assert outcomes == ["ack"] * len(ORDER)
    posts = [c for c in slack.calls if c[0] == "post"]
    replies = [c for c in slack.calls if c[0] == "reply"]
    # One card for the issue and one for the run; the rest edit or reply.
    assert [c[1] for c in posts] == [CH, CH]
    assert len(replies) >= 2
    assert all(c[1] == CH for c in replies)
    assert "update" in _kinds(slack)
    assert capsys.readouterr().out.count("ack: ") == len(ORDER)


def test_issue_events_post_one_card_then_reply_in_its_thread(tmp_path):
    slack = FakeSlack()
    intake = _intake(tmp_path, slack)
    names = ORDER[:5]
    dev.replay(intake, dev.load_fixtures([fixture(n) for n in names]))
    assert [c[0] for c in slack.calls].count("post") == 1
    top = [m for m in slack.messages.values() if m["thread_ts"] is None]
    threaded = [m for m in slack.messages.values() if m["thread_ts"] is not None]
    assert len(top) == 1
    assert threaded
    assert all(m["thread_ts"] == top[0]["ts"] for m in threaded)


def test_run_events_post_a_card_and_reply_in_its_thread(tmp_path):
    slack = FakeSlack()
    intake = _intake(tmp_path, slack)
    dev.replay(intake, dev.load_fixtures([fixture(n) for n in ORDER[5:]]))
    assert [c[0] for c in slack.calls].count("post") == 1
    assert any(m["thread_ts"] for m in slack.messages.values())


def test_run_event_without_its_card_is_acked_and_posts_nothing(tmp_path):
    slack = FakeSlack()
    intake = _intake(tmp_path, slack)
    outcomes = dev.replay(intake, dev.load_fixtures([fixture("run_analysis_result")]))
    assert outcomes == ["ack"]
    assert _kinds(slack) == []


def test_rate_limit_is_reported_as_deferred_with_the_wait(tmp_path, capsys):
    slack = FakeSlack()
    slack.fail_next("post", RateLimited(7))
    intake = _intake(tmp_path, slack)
    files = dev.load_fixtures(
        [fixture("issue_triage_requested"), fixture("run_failed")]
    )
    with dev.capture_reasons() as reasons:
        outcomes = dev.replay(intake, files, lambda: reasons.last)
    assert outcomes == ["nack"]
    out = capsys.readouterr().out
    assert "deferred (rate limited, retry after 7s)" in out
    assert "stopped" in out


def test_unexpected_error_is_reported_by_type_name_only(tmp_path, capsys):
    slack = FakeSlack()
    slack.fail_next("post", KeyError("secret-looking-content"))
    intake = _intake(tmp_path, slack)
    files = dev.load_fixtures([fixture("issue_triage_requested")])
    with dev.capture_reasons() as reasons:
        outcomes = dev.replay(intake, files, lambda: reasons.last)
    assert outcomes == ["nack"]
    out = capsys.readouterr().out
    assert "failed (KeyError)" in out
    assert "secret-looking-content" not in out


# the replay command


def test_replay_command_success_never_prints_the_token(
    tmp_path, monkeypatch, capsys, fake_slack
):
    cfg_path, _ = _cfg(tmp_path)
    monkeypatch.setenv("SLACK_BOT_TOKEN", FAKE_TOKEN)
    files = [fixture(n) for n in ORDER]
    err = _run_main(["replay", "--config", cfg_path, "--channel", CH, *files])
    assert err.code == 0
    assert fake_slack.tokens == [FAKE_TOKEN]
    out = capsys.readouterr()
    assert FAKE_TOKEN not in out.out + out.err
    assert "DEV TOOL" in out.err
    assert "REAL" in out.err
    assert "NEW cards" in out.err  # no --db
    assert out.out.count("ack: ") == len(ORDER)
    assert "post" in _kinds(fake_slack)
    assert audit._bot_id == "B0000000000"


def test_replay_command_exits_nonzero_on_a_rate_limit(
    tmp_path, monkeypatch, capsys, fake_slack
):
    cfg_path, _ = _cfg(tmp_path)
    monkeypatch.setenv("SLACK_BOT_TOKEN", FAKE_TOKEN)
    fake_slack.fail_next("post", RateLimited(3))
    err = _run_main(
        ["replay", "--config", cfg_path, "--channel", CH, fixture("run_failed")]
    )
    assert err.code == 1
    assert "deferred (rate limited, retry after 3s)" in capsys.readouterr().out


def test_wrong_channel_is_refused_before_any_slack_call(
    tmp_path, monkeypatch, fake_slack
):
    cfg_path, _ = _cfg(tmp_path)
    monkeypatch.setenv("SLACK_BOT_TOKEN", FAKE_TOKEN)
    err = _run_main(
        [
            "replay",
            "--config",
            cfg_path,
            "--channel",
            "C0000000009",
            fixture("run_failed"),
        ]
    )
    assert "refusing" in str(err)
    assert FAKE_TOKEN not in str(err)
    assert fake_slack.tokens == []
    assert fake_slack.calls == []


def test_missing_token_is_a_clean_error(tmp_path, monkeypatch, fake_slack):
    cfg_path, _ = _cfg(tmp_path)
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    monkeypatch.delenv("SLACK_BOT_TOKEN_FILE", raising=False)
    err = _run_main(
        ["replay", "--config", cfg_path, "--channel", CH, fixture("run_failed")]
    )
    assert "SLACK_BOT_TOKEN is not set" in str(err)
    assert fake_slack.tokens == []


def test_invalid_file_stops_replay_before_slack(tmp_path, monkeypatch, fake_slack):
    cfg_path, _ = _cfg(tmp_path)
    monkeypatch.setenv("SLACK_BOT_TOKEN", FAKE_TOKEN)
    bad = tmp_path / "bad.json"
    bad.write_text("{")
    err = _run_main(
        [
            "replay",
            "--config",
            cfg_path,
            "--channel",
            CH,
            fixture("run_failed"),
            str(bad),
        ]
    )
    assert "bad.json: not a valid event" in str(err)
    assert fake_slack.tokens == []
    assert fake_slack.calls == []


def test_slack_client_failure_is_a_clean_error(tmp_path, monkeypatch, capsys):
    cfg_path, _ = _cfg(tmp_path)
    monkeypatch.setenv("SLACK_BOT_TOKEN", FAKE_TOKEN)

    class Boom(Exception):
        pass

    def make(token: str):
        raise dev.DevError("Slack client failed to start (Boom)")

    monkeypatch.setattr(dev, "_make_slack", make)
    err = _run_main(
        ["replay", "--config", cfg_path, "--channel", CH, fixture("run_failed")]
    )
    assert "Slack client failed to start (Boom)" in str(err)
    assert FAKE_TOKEN not in str(err)


def test_make_slack_hides_the_failure_detail(monkeypatch):
    import slack_bolt

    class Boom(Exception):
        pass

    def app(token: str):
        raise Boom(f"detail with {FAKE_TOKEN}")

    monkeypatch.setattr(slack_bolt, "App", app)
    with pytest.raises(DevError) as exc:
        dev._make_slack(FAKE_TOKEN)
    assert str(exc.value) == "Slack client failed to start (Boom)"
    assert exc.value.__cause__ is None
    assert exc.value.__suppress_context__ or exc.value.__context__ is None


def test_db_persists_state_between_runs(tmp_path, monkeypatch, capsys, fake_slack):
    cfg_path, _ = _cfg(tmp_path)
    monkeypatch.setenv("SLACK_BOT_TOKEN", FAKE_TOKEN)
    db = str(tmp_path / "scratch.db")
    base = ["replay", "--config", cfg_path, "--channel", CH, "--db", db]

    assert _run_main([*base, fixture("run_failed")]).code == 0
    assert [c[0] for c in fake_slack.calls].count("post") == 1
    assert "NEW cards" not in capsys.readouterr().err

    # A separate invocation finds the first run's card, so it replies in its thread.
    assert _run_main([*base, fixture("run_analysis_result")]).code == 0
    assert [c[0] for c in fake_slack.calls].count("post") == 1
    assert any(m["thread_ts"] for m in fake_slack.messages.values())


def test_without_db_a_follow_up_run_does_not_find_the_card(
    tmp_path, monkeypatch, fake_slack
):
    cfg_path, _ = _cfg(tmp_path)
    monkeypatch.setenv("SLACK_BOT_TOKEN", FAKE_TOKEN)
    base = ["replay", "--config", cfg_path, "--channel", CH]
    _run_main([*base, fixture("run_failed")])
    _run_main([*base, fixture("run_analysis_result")])
    assert not any(m["thread_ts"] for m in fake_slack.messages.values())


def test_replay_has_no_token_argument():
    with pytest.raises(SystemExit):
        dev.build_parser().parse_args(["replay", "--token", "x", "--config", "c", "f"])


def test_help_says_it_is_a_dev_tool_with_in_memory_state(capsys):
    with pytest.raises(SystemExit):
        dev.build_parser().parse_args(["--help"])
    out = capsys.readouterr().out
    assert "DEV TOOL" in out
    assert "REAL" in out
    assert "one run" in out
