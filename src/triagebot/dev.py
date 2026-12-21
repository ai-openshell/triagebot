# SPDX-FileCopyrightText: Copyright (c) 2025-2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Developer tool: feed sample events to the bot before a real publisher exists.

THIS IS A DEV TOOL. `replay` posts real messages to the real Slack channel in
the config. `publish` sends real messages to a real Pub/Sub topic.

  triagebot-dev replay --config PATH --channel C... [--db PATH] [--id-suffix S] FILE...
  triagebot-dev publish --topic projects/P/topics/T [--id-suffix S] FILE...

`replay` runs each file through the same `Intake` the queue uses (decode, run
the handler, then record the event as done) with no Pub/Sub, against Slack with
SLACK_BOT_TOKEN (or
SLACK_BOT_TOKEN_FILE) from the environment. It refuses a `--channel` that is not
the config's `channel_id`. `publish` uses the developer's own Google credentials.

Without `--db`, replay keeps its state (cards, threads, claims) in memory: each
run posts NEW cards, and related events must be sent in ONE run, in order. A run
event whose card is not known is acked and ignored (the bot audits
`ignored_unknown_item`) and posts nothing. With `--db PATH` the state persists in
that SQLite file between runs, so a later run can follow up on an earlier run's
cards. Use a scratch file, never the bot's own database.

Every file is validated as an event before anything is sent; an invalid file
stops the tool with a non-zero exit. `replay` stops at the first file that is not
acked (the real queue holds later events behind it) and says why.

Secrets are never taken as arguments, printed or logged, and neither are event
contents.
"""

import argparse
import json
import logging
import os
import re
import stat
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import yaml

from triagebot import audit, config
from triagebot.config import Config
from triagebot.events import MAX_BYTES, InvalidEvent, decode
from triagebot.intake import Intake, Outcome
from triagebot.slack_port import SlackPort

BANNER = (
    "*** triagebot-dev: DEV TOOL. This sends REAL messages to a REAL Slack "
    "channel or Pub/Sub topic. ***"
)
_MEMORY_NOTE = (
    "No --db: state is in memory. Each run posts NEW cards; send related events "
    "in this one run, in order."
)
_TOPIC = re.compile(r"projects/[^/\s]+/topics/[^/\s]+")
_INTAKE_LOGGER = "triagebot.intake"


class DevError(Exception):
    """The tool cannot run. The text never includes a secret or event content."""


class Handler(Protocol):
    def handle_bytes(self, data: bytes, *, message_id: str = "") -> Outcome: ...


class Publisher(Protocol):
    def publish(self, topic: str, data: bytes, *, ordering_key: str) -> Any: ...


def with_id_suffix(data: bytes, suffix: str) -> bytes:
    """Return the fixture with `suffix` appended to its event ID."""
    if not suffix:
        return data
    problem = ""
    doc: Any = None
    try:
        doc = json.loads(data)
    except (ValueError, RecursionError):
        problem = "not valid JSON"
    if not problem and not (isinstance(doc, dict) and isinstance(doc.get("id"), str)):
        problem = "no string id"
    if problem:
        raise DevError(f"cannot apply --id-suffix: {problem}")
    doc["id"] = doc["id"] + suffix
    return json.dumps(doc).encode()


def _read_regular_file(path: str) -> bytes:
    problem = ""
    data = b""
    try:
        st = os.stat(path)
        if not stat.S_ISREG(st.st_mode):
            problem = "not a regular file"
        elif st.st_size > MAX_BYTES:
            problem = "too large"
        else:
            with open(path, "rb") as f:
                data = f.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                problem = "too large"
    except OSError:
        problem = "the file cannot be read"
    if problem:
        raise DevError(f"{path}: {problem}")
    return data


def load_fixtures(paths: Sequence[str], suffix: str = "") -> list[tuple[str, bytes]]:
    """Read, suffix and validate every file, in the order given.

    Raises DevError for the first bad file, before the caller sends anything.
    """
    out: list[tuple[str, bytes]] = []
    for path in paths:
        data = _read_regular_file(path)
        try:
            data = with_id_suffix(data, suffix)
        except DevError as exc:
            raise DevError(f"{path}: {exc}") from None
        problem = ""
        try:
            decode(data)
        except InvalidEvent:
            problem = "not a valid event"
        if problem:
            raise DevError(f"{path}: {problem}")
        out.append((path, data))
    return out


def check_channel(cfg: Config, channel: str) -> None:
    if channel != cfg.channel_id:
        raise DevError("--channel is not the channel_id in the config; refusing")


class _Reasons(logging.Handler):
    """Remembers why Intake last deferred or failed an event (no content)."""

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.last = ""

    def emit(self, record: logging.LogRecord) -> None:
        args = record.args if isinstance(record.args, tuple) else ()
        if record.msg.startswith("event deferred") and len(args) == 3:
            self.last = f"deferred (rate limited, retry after {args[2]}s)"
        elif record.msg.startswith("event failed") and len(args) == 3:
            self.last = f"failed ({args[2]})"


@contextmanager
def capture_reasons() -> Iterator[_Reasons]:
    """Listen to Intake's own logger only, at INFO, for the reason of a nack."""
    handler = _Reasons()
    log = logging.getLogger(_INTAKE_LOGGER)
    old_level, old_propagate = log.level, log.propagate
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False  # keep the tool's output free of other log lines
    try:
        yield handler
    finally:
        log.removeHandler(handler)
        log.setLevel(old_level)
        log.propagate = old_propagate


def replay(
    intake: Handler,
    fixtures: Sequence[tuple[str, bytes]],
    reason: Callable[[], str] = lambda: "",
) -> list[Outcome]:
    """Feed fixtures to the intake in order; stop at the first that is not acked."""
    outcomes: list[Outcome] = []
    for path, data in fixtures:
        outcome = intake.handle_bytes(data, message_id=Path(path).name)
        outcomes.append(outcome)
        if outcome == "ack":
            print(f"ack: {path}")
            continue
        why = reason() or "not acked"
        print(f"nack: {path}: {why}")
        print(
            "stopped: later events are not sent, as the real queue would hold "
            "them behind this one"
        )
        break
    return outcomes


def publish(
    publisher: Publisher, topic: str, fixtures: Sequence[tuple[str, bytes]]
) -> int:
    """Publish each fixture with its ordering_key; returns how many were sent.

    Fixtures must already be validated (see `load_fixtures`).
    """
    if not _TOPIC.fullmatch(topic):
        raise DevError("--topic must look like projects/P/topics/T")
    for path, data in fixtures:
        key = decode(data).ordering_key
        publisher.publish(topic, data, ordering_key=key).result()
        print(f"published: {path}")
    return len(fixtures)


def build_intake(
    cfg: Config,
    slack: SlackPort,
    now: Callable[[], datetime],
    db_path: str = ":memory:",
) -> Intake:
    """The bot's real handlers over the given Slack port and SQLite file."""
    from triagebot.issue_events import IssueEvents
    from triagebot.presenter import Presenter
    from triagebot.run_events import RunEvents
    from triagebot.store import Store

    store = Store(db_path, cfg.team_id)
    presenter = Presenter(cfg, store, slack)
    return Intake(
        store,
        IssueEvents(cfg, store, slack, presenter),
        RunEvents(cfg, store, slack, presenter, now),
    )


def _load_config(path: str) -> Config:
    problem = ""
    try:
        return config.load(path)
    except ValueError as exc:  # config.py's messages name keys only
        problem = f"config: {exc}"
    except OSError:
        problem = "--config: the file cannot be read"
    except yaml.YAMLError:
        problem = "config: not valid YAML"
    raise DevError(problem)


def _make_slack(token: str) -> SlackPort:
    """The real Slack port. Any failure is reported by type name only."""
    from slack_bolt import App

    from triagebot.slack_port import BoltSlack

    problem = ""
    try:
        return BoltSlack(App(token=token).client)
    except Exception as exc:
        problem = f"Slack client failed to start ({type(exc).__name__})"
    raise DevError(problem)


def _run_replay(args: argparse.Namespace) -> int:
    from triagebot import app as app_module

    cfg = _load_config(args.config)
    check_channel(cfg, args.channel)
    audit.set_bot_id(cfg.bot_id)
    fixtures = load_fixtures(args.files, args.id_suffix)
    try:
        token = app_module.secret(os.environ, "SLACK_BOT_TOKEN")
    except app_module.StartupError as exc:
        raise DevError(str(exc)) from None
    note = "" if args.db else f"\n{_MEMORY_NOTE}"
    print(
        f"{BANNER}\nPosting to channel {cfg.channel_id}.{note}",
        file=sys.stderr,
    )
    slack = _make_slack(token)
    intake = build_intake(cfg, slack, lambda: datetime.now(UTC), args.db or ":memory:")
    with capture_reasons() as reasons:
        outcomes = replay(intake, fixtures, lambda: reasons.last)
    return 0 if all(o == "ack" for o in outcomes) else 1


def _run_publish(args: argparse.Namespace) -> int:
    from google.cloud import pubsub_v1
    from google.cloud.pubsub_v1.types import PublisherOptions

    if not _TOPIC.fullmatch(args.topic):
        raise DevError("--topic must look like projects/P/topics/T")
    fixtures = load_fixtures(args.files, args.id_suffix)
    print(f"{BANNER}\nPublishing to {args.topic}.", file=sys.stderr)
    client = pubsub_v1.PublisherClient(
        publisher_options=PublisherOptions(enable_message_ordering=True)
    )
    publish(client, args.topic, fixtures)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="triagebot-dev",
        description=(
            "DEV TOOL: sends sample events to a REAL Slack channel or Pub/Sub "
            "topic. Without --db, replay keeps state in memory: each run posts "
            "new cards, so send related events in one run, in order."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--id-suffix",
            default="",
            help="append to each event ID so a fixture can be sent again",
        )
        p.add_argument("files", nargs="+", metavar="FILE")

    rep = sub.add_parser("replay", help="feed fixtures to the handlers, real Slack")
    rep.add_argument("--config", required=True)
    rep.add_argument(
        "--channel", required=True, help="must equal channel_id in the config"
    )
    rep.add_argument(
        "--db",
        metavar="PATH",
        help=(
            "SQLite file keeping cards, threads and claims between runs "
            "(a scratch file, not the bot's database); default is in memory, "
            "so each run posts new cards"
        ),
    )
    common(rep)
    rep.set_defaults(run=_run_replay)

    pub = sub.add_parser("publish", help="publish fixtures to a Pub/Sub topic")
    pub.add_argument("--topic", required=True, help="projects/P/topics/T")
    common(pub)
    pub.set_defaults(run=_run_publish)
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    try:
        code = args.run(args)
    except DevError as exc:
        sys.exit(f"triagebot-dev: {exc}")
    sys.exit(code)
