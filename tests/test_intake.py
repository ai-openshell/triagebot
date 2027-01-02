# SPDX-License-Identifier: Apache-2.0
import dataclasses
import json
import logging
import signal
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from cryptography.fernet import Fernet
from google.protobuf import json_format

from tests.fakes import FakeSlack, make_cfg
from triagebot import app
from triagebot import audit as audit_module
from triagebot.config import Config
from triagebot.events import Envelope
from triagebot.intake import (
    BLOCK_TIMEOUT,
    ERROR_BACKOFF,
    MAX_RETRY_WAIT,
    Intake,
    SlackEvents,
)
from triagebot.issue_events import IssueEvents
from triagebot.presenter import Presenter, RetryLater
from triagebot.run_events import RunEvents
from triagebot.slack_port import RateLimited
from triagebot.store import Store

CH = "C0000000000"
TEAM = "T0000000000"
USER = "U0000000000"
KEY7 = "issue:example#7"
SECRET_TEXT = "do-not-log-this"


def _cfg(db_path: str = ":memory:") -> Config:
    return make_cfg(
        team_id=TEAM,
        channel_id=CH,
        org="example-org",
        repos=("example",),
        db_path=db_path,
    )


def _bytes(env: Envelope) -> bytes:
    if not env.sent_at:
        env.sent_at = "2026-12-21T12:00:00Z"
    return json_format.MessageToJson(env).encode()


def _ref(number: int) -> Envelope.IssueRef:
    return Envelope.IssueRef(repo="example", number=number)


def requested(eid: str = "e1", number: int = 7) -> bytes:
    return _bytes(
        Envelope(
            schema_version=1,
            id=eid,
            ordering_key=f"issue:example#{number}",
            issue_triage_requested=Envelope.TriageRequested(
                issue=_ref(number),
                triage_id="t1",
                title="Example title",
                author="octocat",
                body_excerpt="Example body",
                url=f"https://github.com/example-org/example/issues/{number}",
            ),
        )
    )


def state_changed(eid: str, number: int = 7) -> bytes:
    return _bytes(
        Envelope(
            schema_version=1,
            id=eid,
            ordering_key=f"issue:example#{number}",
            issue_state_changed=Envelope.StateChanged(
                issue=_ref(number), labels=["state:accepted"], state="open"
            ),
        )
    )


def analysis_started(eid: str = "r1") -> bytes:
    return _bytes(
        Envelope(
            schema_version=1,
            id=eid,
            ordering_key="run:42",
            run_analysis_started=Envelope.AnalysisStarted(run_id=42, attempt=1),
        )
    )


class Rig:
    def __init__(self, tmp_path):
        self.cfg = _cfg()
        self.store = Store(str(tmp_path / "db.sqlite"), TEAM, "C0000000000")
        self.slack = FakeSlack()
        self.presenter = Presenter(self.cfg, self.store, self.slack)
        self.issue = IssueEvents(
            self.cfg, self.store, self.presenter, lambda: datetime.now(UTC)
        )
        self.run = RunEvents(
            self.cfg, self.store, self.slack, self.presenter, lambda: datetime.now(UTC)
        )
        self.log: list = []
        self.intake = Intake(
            self.store,
            self.issue,
            self.run,
            sleep=lambda s: self.log.append(("sleep", s)),
        )

    def calls(self, method: str) -> list[tuple]:
        return [c for c in self.slack.calls if c[0] == method]

    def deliver(self, data: bytes, key: str = KEY7, message_id: str = "m1") -> None:
        self.intake.on_message(FakeMessage(data, self.log, message_id, key))


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


class Recorder:
    """Stands in for IssueEvents / RunEvents / Requests / Reactions."""

    def __init__(self, error: Exception | None = None):
        self.seen: list = []
        self.error = error
        self.during: Callable[[], object] | None = None

    def handle(self, env: Envelope) -> None:
        self.seen.append(env.id)
        if self.during is not None:
            self.during()
        if self.error is not None:
            raise self.error

    def on_mention(self, event: dict) -> None:
        self.seen.append(("mention", event.get("ts")))
        if self.during is not None:
            self.during()
        if self.error is not None:
            raise self.error

    def on_reaction_added(self, event: dict) -> None:
        self.seen.append(("reaction", event.get("reaction")))


class FakeMessage:
    def __init__(
        self, data: bytes, log: list, message_id: str = "m1", ordering_key: str = KEY7
    ):
        self.data = data
        self.message_id = message_id
        self.ordering_key = ordering_key
        self._log = log

    def ack(self) -> None:
        self._log.append("ack")

    def nack(self) -> None:
        self._log.append("nack")


def _audits(caplog) -> list[dict]:
    return [
        json.loads(r.getMessage())
        for r in caplog.records
        if r.name == "triagebot.audit"
    ]


def _no_content_logged(caplog, *texts: str) -> None:
    for record in caplog.records:
        line = record.getMessage() + str(record.exc_info or "")
        for text in texts:
            assert text not in line


def _stub_intake(tmp_path, issue=None, run=None, **kwargs) -> Intake:
    store = Store(str(tmp_path / "db.sqlite"), TEAM, "C0000000000")
    return Intake(store, issue or Recorder(), run or Recorder(), **kwargs)  # type: ignore[arg-type]


# --- handle_bytes ---------------------------------------------------------


def test_duplicate_event_handled_once(rig):
    data = requested()
    assert rig.intake.handle_bytes(data) == "ack"
    assert rig.intake.handle_bytes(data) == "ack"
    assert len(rig.calls("post")) == 1


def test_retry_later_nacks_and_records_nothing(rig):
    rig.slack.fail_next("post", RateLimited(7))
    assert rig.intake.handle_bytes(requested()) == "nack"
    assert not rig.store.has_event("queue:e1")

    assert rig.intake.handle_bytes(requested()) == "ack"
    assert len(rig.calls("post")) == 2
    assert rig.store.get_item(KEY7) is not None


def test_event_recorded_only_after_handler_returns(tmp_path):
    issue = Recorder()
    i = _stub_intake(tmp_path, issue)
    store = i._store
    issue.during = lambda: issue.seen.append(store.has_event("queue:e1"))
    assert i.handle_bytes(requested()) == "ack"
    assert issue.seen == ["e1", False]
    assert store.has_event("queue:e1")


def test_crash_mid_handler_reruns_on_redelivery(tmp_path):
    """A process killed mid-handler left nothing recorded: the redelivery runs."""
    path = str(tmp_path / "db.sqlite")
    first = Recorder(error=KeyboardInterrupt())  # stands in for the kill
    with pytest.raises(KeyboardInterrupt):
        Intake(Store(path, TEAM, "C0000000000"), first, Recorder()).handle_bytes(
            requested()
        )  # type: ignore[arg-type]

    second = Recorder()
    restarted = Intake(Store(path, TEAM, "C0000000000"), second, Recorder())  # type: ignore[arg-type]
    assert restarted.handle_bytes(requested()) == "ack"
    assert second.seen == ["e1"]


def test_invalid_event_acked_and_audited(rig, caplog):
    caplog.set_level(logging.DEBUG)
    data = b'{"schemaVersion": 1, "id": "' + SECRET_TEXT.encode() + b'", "bogus": 1}'
    assert rig.intake.handle_bytes(data) == "ack"
    assert [a["action"] for a in _audits(caplog)] == ["invalid_event"]
    assert rig.slack.calls == []
    _no_content_logged(caplog, SECRET_TEXT)


def test_unexpected_error_nacks(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    issue = Recorder(error=RuntimeError(SECRET_TEXT))
    i = _stub_intake(tmp_path, issue)

    assert i.handle_bytes(requested("e9")) == "nack"
    errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert any(
        "e9" in m and "issue.triage_requested" in m and "RuntimeError" in m
        for m in errors
    )
    _no_content_logged(caplog, SECRET_TEXT, "Example title")

    # Nothing was recorded: the redelivery runs the handler again.
    issue.error = None
    assert i.handle_bytes(requested("e9")) == "ack"
    assert issue.seen == ["e9", "e9"]


def test_routes_by_type(tmp_path):
    issue, run = Recorder(), Recorder()
    i = _stub_intake(tmp_path, issue, run)
    assert i.handle_bytes(requested("i1")) == "ack"
    assert i.handle_bytes(analysis_started("r1")) == "ack"
    assert issue.seen == ["i1"]
    assert run.seen == ["r1"]


def test_run_event_reaches_run_handler(rig):
    # An unknown run is ignored (audited) by RunEvents and acked.
    assert rig.intake.handle_bytes(analysis_started()) == "ack"
    assert rig.slack.calls == []


def test_same_event_in_flight_is_nacked(tmp_path):
    issue = Recorder()
    i = _stub_intake(tmp_path, issue)
    inner: list = []
    issue.during = lambda: inner.append(i.handle_bytes(requested()))
    assert i.handle_bytes(requested()) == "ack"
    assert inner == ["nack"]
    assert issue.seen == ["e1"]


# --- ordering keys -------------------------------------------------------------


def test_later_event_waits_behind_a_deferred_one(tmp_path):
    log: list = []
    issue = Recorder(error=RetryLater(MAX_RETRY_WAIT))
    i = _stub_intake(tmp_path, issue, sleep=lambda s: log.append(("sleep", s)))
    i.on_message(FakeMessage(requested("e1"), log))  # N: out of retry time
    i.on_message(FakeMessage(state_changed("e2"), log))  # N+1, same key: held
    assert log == [("sleep", MAX_RETRY_WAIT), "nack", "nack"]
    assert issue.seen == ["e1"]

    issue.error = None
    i.on_message(FakeMessage(requested("e1"), log))  # N redelivered
    i.on_message(FakeMessage(state_changed("e2"), log))  # N+1 redelivered
    assert log[3:] == ["ack", "ack"]
    assert issue.seen == ["e1", "e1", "e2"]


def test_rate_limited_event_is_retried_inside_its_callback(rig):
    # The callback has not returned, so Pub/Sub delivers nothing else for the
    # key and the event after it spends no delivery attempt.
    rig.slack.fail_next("post", RateLimited(7))
    rig.deliver(requested("e1"))
    assert rig.log == [("sleep", 7), "ack"]
    assert len(rig.calls("post")) == 2
    rig.deliver(state_changed("e2"))
    assert rig.log[2:] == ["ack"]


def test_retries_stop_after_max_retry_wait_then_nack(tmp_path):
    log: list = []
    issue = Recorder(error=RetryLater(250))
    i = _stub_intake(tmp_path, issue, sleep=lambda s: log.append(("sleep", s)))
    i.on_message(FakeMessage(requested(), log))
    assert log == [("sleep", 250), ("sleep", 250), ("sleep", 100), "nack"]
    assert issue.seen == ["e1", "e1", "e1"]
    assert MAX_RETRY_WAIT == 600


def test_retry_stops_when_the_process_is_stopping(tmp_path):
    stop = threading.Event()
    issue = Recorder(error=RetryLater(5))
    log: list = []
    i = _stub_intake(tmp_path, issue, stop=stop, sleep=lambda s: stop.set())
    i.on_message(FakeMessage(requested(), log))
    assert log == ["nack"] and issue.seen == ["e1"]


def test_other_ordering_key_not_held(rig):
    rig.slack.fail_next("post", RateLimited(MAX_RETRY_WAIT))
    rig.deliver(requested("e1"))
    rig.deliver(requested("e8", number=8), key="issue:example#8")
    assert rig.log == [("sleep", MAX_RETRY_WAIT), "nack", "ack"]
    assert rig.store.get_item("issue:example#8") is not None


def test_failed_event_also_holds_its_key(tmp_path):
    issue = Recorder(error=RuntimeError("x"))
    i = _stub_intake(tmp_path, issue, sleep=lambda s: None)
    assert i.handle_bytes(requested("e1"), ordering_key=KEY7) == "nack"
    assert i.handle_bytes(state_changed("e2"), ordering_key=KEY7) == "nack"
    assert issue.seen == ["e1"]
    issue.error = None
    assert i.handle_bytes(requested("e1"), ordering_key=KEY7) == "ack"
    assert i.handle_bytes(state_changed("e2"), ordering_key=KEY7) == "ack"
    assert issue.seen == ["e1", "e1", "e2"]


def test_message_without_ordering_key_never_held(tmp_path):
    issue = Recorder(error=RuntimeError("x"))
    i = _stub_intake(tmp_path, issue)
    assert i.handle_bytes(requested("e1")) == "nack"
    issue.error = None
    assert i.handle_bytes(state_changed("e2")) == "ack"


def test_block_expires_when_the_blocker_never_returns(tmp_path):
    now = [0.0]
    issue = Recorder(error=RuntimeError("x"))
    i = _stub_intake(tmp_path, issue, clock=lambda: now[0])
    assert i.handle_bytes(requested("e1"), ordering_key=KEY7) == "nack"
    issue.error = None
    now[0] = BLOCK_TIMEOUT - 1
    assert i.handle_bytes(state_changed("e2"), ordering_key=KEY7) == "nack"
    now[0] = BLOCK_TIMEOUT
    assert i.handle_bytes(state_changed("e2"), ordering_key=KEY7) == "ack"


def test_blocker_nacked_again_refreshes_its_hold(tmp_path):
    now = [0.0]
    issue = Recorder(error=RuntimeError("x"))
    i = _stub_intake(tmp_path, issue, clock=lambda: now[0])
    assert i.handle_bytes(requested("e1"), ordering_key=KEY7) == "nack"
    now[0] = BLOCK_TIMEOUT - 1
    # The blocker comes back and fails again: it is still alive.
    assert i.handle_bytes(requested("e1"), ordering_key=KEY7) == "nack"
    issue.error = None
    now[0] = BLOCK_TIMEOUT + 1
    assert i.handle_bytes(state_changed("e2"), ordering_key=KEY7) == "nack"
    # 30 minutes of silence from the blocker since it last failed.
    now[0] = 2 * BLOCK_TIMEOUT - 1
    assert i.handle_bytes(state_changed("e2"), ordering_key=KEY7) == "ack"
    assert issue.seen == ["e1", "e1", "e2"]


def test_held_event_does_not_refresh_the_hold(tmp_path):
    now = [0.0]
    issue = Recorder(error=RuntimeError("x"))
    i = _stub_intake(tmp_path, issue, clock=lambda: now[0])
    assert i.handle_bytes(requested("e1"), ordering_key=KEY7) == "nack"
    issue.error = None
    now[0] = BLOCK_TIMEOUT - 1
    assert i.handle_bytes(state_changed("e2"), ordering_key=KEY7) == "nack"
    now[0] = BLOCK_TIMEOUT
    assert i.handle_bytes(state_changed("e2"), ordering_key=KEY7) == "ack"


def test_duplicate_of_blocker_clears_block(tmp_path):
    """The blocker was handled but its ack was lost; its duplicate unblocks."""
    issue = Recorder(error=RuntimeError("x"))
    i = _stub_intake(tmp_path, issue)
    assert i.handle_bytes(requested("e1"), ordering_key=KEY7) == "nack"
    i._store.claim_event("queue:e1")
    assert i.handle_bytes(requested("e1"), ordering_key=KEY7) == "ack"
    issue.error = None
    assert i.handle_bytes(state_changed("e2"), ordering_key=KEY7) == "ack"


# --- on_message (the Pub/Sub callback) --------------------------------------


def test_on_message_acks_handled_event(rig):
    rig.deliver(requested())
    assert rig.log == ["ack"]


def test_on_message_caps_retry_wait(rig):
    rig.slack.fail_next("post", RateLimited(100_000))
    rig.deliver(requested())
    assert rig.log == [("sleep", MAX_RETRY_WAIT), "nack"]
    assert MAX_RETRY_WAIT == 600


def test_on_message_unexpected_error_backs_off_then_nacks(tmp_path):
    log: list = []
    i = _stub_intake(
        tmp_path,
        Recorder(error=KeyError("x")),
        sleep=lambda s: log.append(("sleep", s)),
    )
    i.on_message(FakeMessage(requested(), log))
    assert log == [("sleep", ERROR_BACKOFF), "nack"]
    assert ERROR_BACKOFF == 30


def test_on_message_store_failure_backs_off_and_nacks(tmp_path):
    log: list = []
    i = _stub_intake(tmp_path, sleep=lambda s: log.append(("sleep", s)))
    i._store.close()  # every store call now raises
    i.on_message(FakeMessage(requested(), log))
    assert log == [("sleep", ERROR_BACKOFF), "nack"]


def test_on_message_poison_message_acked(rig, caplog):
    caplog.set_level(logging.INFO)
    rig.deliver(b"\xff\xfe", message_id="m-poison")
    assert rig.log == ["ack"]
    assert _audits(caplog)[0]["correlation_id"] == "m-poison"


def test_on_message_duplicate_acked_once_handled(rig):
    rig.deliver(requested())
    rig.deliver(requested(), message_id="m2")
    assert rig.log == ["ack", "ack"]
    assert len(rig.calls("post")) == 1


def test_on_message_after_stop_nacks_untouched(tmp_path):
    stop = threading.Event()
    issue = Recorder()
    i = _stub_intake(tmp_path, issue, stop=stop)
    stop.set()
    log: list = []
    i.on_message(FakeMessage(requested(), log))
    assert log == ["nack"] and issue.seen == []


def test_waits_end_when_stopping(tmp_path):
    stop = threading.Event()
    i = _stub_intake(tmp_path, Recorder(error=RuntimeError("x")), stop=stop)
    log: list = []
    worker = threading.Thread(
        target=i.on_message, args=(FakeMessage(requested(), log),)
    )
    started = time.monotonic()
    worker.start()
    time.sleep(0.05)
    assert log == []  # waiting out the backoff
    stop.set()
    worker.join(5)
    assert log == ["nack"]
    assert time.monotonic() - started < 5


def test_handler_lock_held_during_dispatch_not_during_waits(tmp_path):
    lock = threading.Lock()
    seen: list = []
    issue = Recorder()
    issue.during = lambda: seen.append(("dispatch", lock.locked()))
    issue.error = RuntimeError("x")
    i = _stub_intake(
        tmp_path, issue, lock=lock, sleep=lambda s: seen.append(("wait", lock.locked()))
    )
    i.on_message(FakeMessage(requested(), []))
    assert seen == [("dispatch", True), ("wait", False)]


# --- Slack events ------------------------------------------------------------


def _slack(tmp_path, **kwargs):
    store = Store(str(tmp_path / "db.sqlite"), TEAM, "C0000000000")
    requests, reactions = Recorder(), Recorder()
    events = SlackEvents(store, requests, reactions, **kwargs)  # type: ignore[arg-type]
    return store, requests, reactions, events


def test_mention_redelivery_handled_once(tmp_path):
    _, requests, _, events = _slack(tmp_path)
    event = {"type": "app_mention", "user": USER, "channel": CH, "ts": "1.1"}
    body = {"event_id": "Ev0000000001", "event": event}
    events.on_mention(event, body)
    events.on_mention(event, body)
    assert requests.seen == [("mention", "1.1")]


def test_reaction_redelivery_handled_once(tmp_path):
    _, _, reactions, events = _slack(tmp_path)
    event = {"type": "reaction_added", "user": USER, "reaction": "eyes"}
    body = {"event_id": "Ev0000000002", "event": event}
    events.on_reaction_added(event, body)
    events.on_reaction_added(event, body)
    assert reactions.seen == [("reaction", "eyes")]


def test_distinct_slack_events_each_handled(tmp_path):
    _, requests, reactions, events = _slack(tmp_path)
    events.on_mention({"ts": "1.1"}, {"event_id": "Ev1"})
    events.on_mention({"ts": "1.2"}, {"event_id": "Ev2"})
    events.on_reaction_added({"reaction": "x"}, {"event_id": "Ev3"})
    assert requests.seen == [("mention", "1.1"), ("mention", "1.2")]
    assert reactions.seen == [("reaction", "x")]


def test_slack_event_without_id_still_handled(tmp_path):
    _, requests, _, events = _slack(tmp_path)
    events.on_mention({"ts": "1.1"}, {})
    assert requests.seen == [("mention", "1.1")]


def test_slack_and_queue_ids_do_not_collide(tmp_path):
    store, requests, _, events = _slack(tmp_path)
    issue = Recorder()
    i = Intake(store, issue, Recorder())  # type: ignore[arg-type]
    assert i.handle_bytes(requested("Ev1")) == "ack"
    events.on_mention({"ts": "1.1"}, {"event_id": "Ev1"})
    assert issue.seen == ["Ev1"]
    assert requests.seen == [("mention", "1.1")]


def test_slack_store_failure_does_not_raise(tmp_path, caplog):
    store, requests, _, events = _slack(tmp_path)
    store.close()
    events.on_mention({"ts": "1.1", "text": SECRET_TEXT}, {"event_id": "Ev1"})
    assert requests.seen == []
    assert any(r.levelno >= logging.ERROR for r in caplog.records)
    _no_content_logged(caplog, SECRET_TEXT)


def test_slack_handler_exception_swallowed(tmp_path, caplog):
    _, requests, _, events = _slack(tmp_path)
    requests.error = RuntimeError(SECRET_TEXT)
    events.on_mention({"ts": "1.1"}, {"event_id": "Ev1"})
    assert requests.seen == [("mention", "1.1")]
    errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert any("RuntimeError" in m for m in errors)
    _no_content_logged(caplog, SECRET_TEXT)


def test_slack_handler_runs_under_handler_lock(tmp_path):
    lock = threading.Lock()
    _, requests, _, events = _slack(tmp_path, lock=lock)
    held: list = []
    requests.during = lambda: held.append(lock.locked())
    events.on_mention({"ts": "1.1"}, {"event_id": "Ev1"})
    assert held == [True]
    assert not lock.locked()


# --- app: secrets, config, logging, ticker ---------------------------------------


def _env(**overrides: str) -> dict[str, str]:
    env = {
        "SLACK_BOT_TOKEN": "xoxb-placeholder",
        "SLACK_APP_TOKEN": "xapp-placeholder",
        "GITHUB_APP_CLIENT_SECRET": "placeholder-secret",
        "TOKEN_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    }
    env.update(overrides)
    return {k: v for k, v in env.items() if v}


def test_secrets_loaded_from_env():
    env = _env()
    s = app.load_secrets(env)
    assert s.slack_bot_token == "xoxb-placeholder"
    assert s.slack_app_token == "xapp-placeholder"
    assert s.github_client_secret == "placeholder-secret"
    assert s.token_key == env["TOKEN_ENCRYPTION_KEY"].encode()
    assert "placeholder" not in repr(s)


def test_secret_read_from_file(tmp_path):
    path = tmp_path / "app-token"
    path.write_text("xapp-from-file\n")
    s = app.load_secrets(_env(SLACK_APP_TOKEN="", SLACK_APP_TOKEN_FILE=str(path)))
    assert s.slack_app_token == "xapp-from-file"


def test_public_secret_reads_env_then_file(tmp_path):
    path = tmp_path / "bot-token"
    path.write_text("xoxb-from-file\n")
    assert app.secret({"SLACK_BOT_TOKEN": " xoxb-env "}, "SLACK_BOT_TOKEN") == (
        "xoxb-env"
    )
    assert (
        app.secret({"SLACK_BOT_TOKEN_FILE": str(path)}, "SLACK_BOT_TOKEN")
        == "xoxb-from-file"
    )
    with pytest.raises(app.StartupError):
        app.secret({}, "SLACK_BOT_TOKEN")


@pytest.mark.parametrize(
    "name",
    [
        "SLACK_BOT_TOKEN",
        "SLACK_APP_TOKEN",
        "GITHUB_APP_CLIENT_SECRET",
        "TOKEN_ENCRYPTION_KEY",
    ],
)
def test_missing_secret_refuses_to_start(name):
    env = _env(**{name: ""})
    with pytest.raises(app.StartupError) as err:
        app.load_secrets(env)
    assert name in str(err.value)
    for value in env.values():
        assert value not in str(err.value)


def test_unreadable_secret_file_refuses_to_start(tmp_path):
    missing = str(tmp_path / "missing")
    with pytest.raises(app.StartupError, match="SLACK_BOT_TOKEN_FILE"):
        app.load_secrets(_env(SLACK_BOT_TOKEN="", SLACK_BOT_TOKEN_FILE=missing))


def test_invalid_token_key_refuses_to_start():
    with pytest.raises(app.StartupError, match="TOKEN_ENCRYPTION_KEY") as err:
        app.load_secrets(_env(TOKEN_ENCRYPTION_KEY=SECRET_TEXT))
    assert SECRET_TEXT not in str(err.value)
    assert err.value.__cause__ is None and err.value.__context__ is None


def test_main_without_config_exits(monkeypatch):
    monkeypatch.delenv("TRIAGEBOT_CONFIG", raising=False)
    with pytest.raises(SystemExit) as exc:
        app.main()
    assert "TRIAGEBOT_CONFIG" in str(exc.value.code)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (f"team_id: [unclosed {SECRET_TEXT}\n", "config: not valid YAML"),
        (f"{SECRET_TEXT}: 1\n", "config: unknown config key"),
        ("team_id: T0000000000\n", "config: channel_id: required key is missing"),
    ],
)
def test_bad_config_gives_clean_startup_error(tmp_path, text, message):
    path = tmp_path / "config.yaml"
    path.write_text(text)
    with pytest.raises(app.StartupError) as err:
        app._load_config({"TRIAGEBOT_CONFIG": str(path)})
    assert str(err.value).startswith(message)
    assert err.value.__context__ is None
    if "unknown" not in message:
        assert SECRET_TEXT not in str(err.value)


def test_missing_config_file_gives_clean_startup_error(tmp_path):
    with pytest.raises(app.StartupError, match="cannot be read"):
        app._load_config({"TRIAGEBOT_CONFIG": str(tmp_path / "missing.yaml")})


@pytest.fixture
def restore_log_levels():
    names = [*app._LIBRARY_LEVELS, ""]
    saved = {n: logging.getLogger(n).level for n in names}
    yield
    for n, level in saved.items():
        logging.getLogger(n).setLevel(level)


def test_libraries_pinned_above_debug(restore_log_levels):
    logging.getLogger().setLevel(logging.DEBUG)
    app.quiet_libraries()
    for name in ("slack_sdk", "slack_bolt", "google.cloud.pubsub_v1"):
        assert not logging.getLogger(name).isEnabledFor(logging.DEBUG)
        assert logging.getLogger(f"{name}.child").getEffectiveLevel() >= logging.INFO
    for name in ("httpx", "httpcore"):
        assert not logging.getLogger(name).isEnabledFor(logging.INFO)


def test_ticker_calls_until_stopped(caplog):
    calls: list[int] = []
    done = threading.Event()
    stop = threading.Event()

    def tick() -> None:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError(SECRET_TEXT)  # one failure must not end the ticker
        if len(calls) >= 3:
            done.set()

    thread = app.start_ticker(tick, 0.001, stop)
    assert done.wait(5)
    stop.set()
    thread.join(5)
    assert not thread.is_alive()
    _no_content_logged(caplog, SECRET_TEXT)


# --- app: run() wiring with fake clients ------------------------------------------


class FakeWorld:
    def __init__(self, *, auth_error: Exception | None = None):
        self.order: list[str] = []
        self.listeners: dict = {}
        self.signals: dict = {}
        self.subscribed: dict = {}
        self.auth_error = auth_error
        self.pull_error: Exception | None = None
        self.ready = threading.Event()
        self.cancelled = threading.Event()
        self.stop_set_at_cancel: bool | None = None

    def clients(self) -> app.Clients:
        world = self

        class Client:
            def auth_test(self):
                world.order.append("auth_test")
                if world.auth_error is not None:
                    raise world.auth_error
                return {"user_id": USER}

        class App:
            def __init__(self, token):
                world.order.append("app")
                self.client = Client()

            def event(self, name):
                def register(fn):
                    world.listeners[name] = fn
                    return fn

                return register

        class Socket:
            def __init__(self, bolt_app, token):
                assert token == "xapp-placeholder"

            def connect(self):
                world.order.append("socket.connect")

            def close(self):
                world.order.append("socket.close")

        class Pull:
            def result(self):
                if world.pull_error is not None:
                    raise world.pull_error
                assert world.cancelled.wait(5)

            def cancel(self):
                if world.stop_set_at_cancel is None:
                    intake = world.subscribed["callback"].__self__
                    world.stop_set_at_cancel = intake._stop.is_set()
                world.order.append("pull.cancel")
                world.cancelled.set()

        class Subscriber:
            def subscribe(self, subscription, callback, await_callbacks_on_shutdown):
                world.order.append("subscribe")
                world.subscribed = {
                    "subscription": subscription,
                    "callback": callback,
                    "await": await_callbacks_on_shutdown,
                }
                return Pull()

            def close(self):
                world.order.append("subscriber.close")

        def install(signum, handler):
            world.signals[signum] = handler
            if signum == signal.SIGINT:
                world.ready.set()

        return app.Clients(
            app=App,
            socket=Socket,
            subscriber=Subscriber,
            http=object,
            signal=install,
        )


def _secrets() -> app.Secrets:
    return app.load_secrets(_env())


def test_run_wires_and_stops_cleanly_on_sigterm(tmp_path):
    world = FakeWorld()
    cfg = dataclasses.replace(_cfg(), db_path=str(tmp_path / "db.sqlite"))
    result: dict = {}

    def serve() -> None:
        try:
            app.run(cfg, _secrets(), world.clients())
        except SystemExit as exc:
            result["code"] = exc.code

    thread = threading.Thread(target=serve)
    thread.start()
    assert world.ready.wait(5)

    assert set(world.listeners) == {"app_mention", "reaction_added"}
    assert world.listeners["app_mention"].__func__ is SlackEvents.on_mention
    assert world.subscribed["subscription"] == cfg.pubsub_subscription
    assert world.subscribed["await"] is True
    assert world.subscribed["callback"].__func__ is Intake.on_message
    # Slack is connected (and the bot user looked up) before the queue starts.
    assert world.order[:4] == ["app", "auth_test", "socket.connect", "subscribe"]
    # Every audit line from here on names this bot.
    assert audit_module._bot_id == cfg.bot_id

    world.signals[signal.SIGTERM](signal.SIGTERM, None)
    thread.join(5)
    assert not thread.is_alive()
    assert result["code"] == 0
    assert world.order[-3:] == ["pull.cancel", "subscriber.close", "socket.close"]


def test_run_exits_1_when_queue_stream_ends(tmp_path, caplog):
    world = FakeWorld()
    world.pull_error = RuntimeError(SECRET_TEXT)
    cfg = dataclasses.replace(_cfg(), db_path=str(tmp_path / "db.sqlite"))
    with pytest.raises(SystemExit) as exc:
        app.run(cfg, _secrets(), world.clients())
    assert exc.value.code == 1
    assert world.order[-3:] == ["pull.cancel", "subscriber.close", "socket.close"]
    _no_content_logged(caplog, SECRET_TEXT)


def test_run_exits_1_and_wakes_callbacks_when_slack_stays_down(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "SOCKET_CHECK_SECONDS", 0.001)
    monkeypatch.setattr(app, "SOCKET_DOWN_LIMIT_SECONDS", 0)
    world = FakeWorld()  # its socket never reports a pong
    cfg = dataclasses.replace(_cfg(), db_path=str(tmp_path / "db.sqlite"))
    with pytest.raises(SystemExit) as exc:
        app.run(cfg, _secrets(), world.clients())
    assert exc.value.code == 1
    # Callbacks waiting to retry watch the stop event, so it is set first.
    assert world.stop_set_at_cancel is True
    assert world.order[-2:] == ["subscriber.close", "socket.close"]


def test_run_startup_failure_is_content_free(tmp_path, caplog):
    world = FakeWorld(auth_error=RuntimeError(SECRET_TEXT))
    cfg = dataclasses.replace(_cfg(), db_path=str(tmp_path / "db.sqlite"))
    with pytest.raises(SystemExit) as exc:
        app.run(cfg, _secrets(), world.clients())
    assert exc.value.code == "triagebot: startup failed (RuntimeError)"
    assert exc.value.__context__ is None or exc.value.__suppress_context__
    assert "socket.connect" not in world.order
    assert "subscribe" not in world.order
    _no_content_logged(caplog, SECRET_TEXT)
