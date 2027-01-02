# SPDX-License-Identifier: Apache-2.0
"""Process entry point: wires the queue, Slack and the timeout ticker together.

Run exactly one process: Socket Mode holds one connection, Tokens is the only
refresher of maintainers' GitHub tokens, and Intake keeps per-ordering-key
state in memory.

Secrets come from the environment, each either as `NAME` or as `NAME_FILE`
(the path of a file holding it): SLACK_BOT_TOKEN, SLACK_APP_TOKEN,
GITHUB_APP_CLIENT_SECRET and TOKEN_ENCRYPTION_KEY (a Fernet key).
TRIAGEBOT_CONFIG names the YAML config file.

SIGTERM or SIGINT stops new queue messages, lets running handlers finish and
exits 0. The end of the queue stream, or a Slack connection that stays down,
exits 1 so the platform restarts the process.
"""

import logging
import os
import signal
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import yaml
from cryptography.fernet import Fernet

from triagebot import audit, config
from triagebot.config import Config

_log = logging.getLogger(__name__)

TIMEOUT_CHECK_SECONDS = 30
SOCKET_CHECK_SECONDS = 15
SOCKET_STALE_SECONDS = 60  # a pong older than this means the session is dead
SOCKET_DOWN_LIMIT_SECONDS = 180
_GITHUB_TIMEOUT_SECONDS = 10
# Libraries that log request payloads or headers below these levels.
_LIBRARY_LEVELS = {
    "httpx": logging.WARNING,
    "httpcore": logging.WARNING,
    "slack_sdk": logging.INFO,
    "slack_bolt": logging.INFO,
    "google.cloud.pubsub_v1": logging.INFO,
}


class StartupError(Exception):
    """The process cannot start. The text names settings, never their values."""


@dataclass(frozen=True, repr=False)
class Secrets:
    slack_bot_token: str
    slack_app_token: str
    github_client_secret: str
    token_key: bytes

    def __repr__(self) -> str:
        return "Secrets(<redacted>)"


def secret(env: Mapping[str, str], name: str) -> str:
    """The secret `name` from the environment, directly or from `NAME_FILE`."""
    value = env.get(name, "").strip()
    if value:
        return value
    path = env.get(f"{name}_FILE", "")
    if path:
        failed = False
        try:
            with open(path, encoding="utf-8") as f:
                value = f.read().strip()
        except (OSError, UnicodeDecodeError):
            failed = True
        if failed:
            raise StartupError(f"{name}_FILE: the file cannot be read")
        if value:
            return value
    raise StartupError(f"{name} is not set (set {name} or {name}_FILE)")


def load_secrets(env: Mapping[str, str]) -> Secrets:
    key = secret(env, "TOKEN_ENCRYPTION_KEY").encode()
    valid = True
    try:
        Fernet(key)
    except ValueError:
        valid = False
    if not valid:
        raise StartupError("TOKEN_ENCRYPTION_KEY: not a valid Fernet key")
    return Secrets(
        slack_bot_token=secret(env, "SLACK_BOT_TOKEN"),
        slack_app_token=secret(env, "SLACK_APP_TOKEN"),
        github_client_secret=secret(env, "GITHUB_APP_CLIENT_SECRET"),
        token_key=key,
    )


def read_config(path: str, source: str) -> Config:
    """Load the config file; errors name `source` (where the path came from)."""
    problem = ""
    try:
        return config.load(path)
    except ValueError as exc:  # config.py's messages name keys only
        problem = f"config: {exc}"
    except OSError:
        problem = f"{source}: the file cannot be read"
    except yaml.YAMLError:
        problem = "config: not valid YAML"
    raise StartupError(problem)


def _load_config(env: Mapping[str, str]) -> Config:
    path = env.get("TRIAGEBOT_CONFIG", "")
    if not path:
        raise StartupError("TRIAGEBOT_CONFIG is not set")
    return read_config(path, "TRIAGEBOT_CONFIG")


def quiet_libraries() -> None:
    """Keep library loggers above the levels where they log payloads."""
    for name, level in _LIBRARY_LEVELS.items():
        logger = logging.getLogger(name)
        logger.setLevel(max(level, logger.getEffectiveLevel()))


def start_ticker(
    fn: Callable[[], None], interval: float, stop: threading.Event
) -> threading.Thread:
    """Call fn every `interval` seconds on a daemon thread until stop is set."""

    def loop() -> None:
        while not stop.wait(interval):
            try:
                fn()
            except Exception as exc:  # keep ticking
                _log.error("ticker call failed: %s", type(exc).__name__)

    thread = threading.Thread(target=loop, name="triagebot-ticker", daemon=True)
    thread.start()
    return thread


def socket_last_pong(socket: Any) -> float | None:
    """When the current Socket Mode session last received a pong, if it has."""
    session = getattr(getattr(socket, "client", None), "current_session", None)
    return getattr(session, "last_ping_pong_time", None)


class SocketWatch:
    """Tells when the Slack connection has been down too long.

    The Slack library reconnects by itself. This catches the case where every
    reconnect fails while the process stays alive.
    """

    def __init__(
        self,
        last_pong: Callable[[], float | None],
        wall: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._last_pong = last_pong
        self._wall = wall  # the library stamps pongs with wall-clock time
        self._monotonic = monotonic
        self._last_ok = monotonic()

    def down_too_long(self) -> bool:
        pong = self._last_pong()
        if pong is not None and self._wall() - pong < SOCKET_STALE_SECONDS:
            self._last_ok = self._monotonic()
        return self._monotonic() - self._last_ok > SOCKET_DOWN_LIMIT_SECONDS


@dataclass
class Clients:
    """Factories for the networked clients; tests replace them with fakes."""

    app: Callable[[str], Any]  # bot token -> slack_bolt.App
    socket: Callable[[Any, str], Any]  # (app, app token) -> SocketModeHandler
    subscriber: Callable[[], Any]  # -> pubsub_v1.SubscriberClient
    http: Callable[[], Any]  # -> httpx.Client for GitHub
    signal: Callable[[int, Any], Any] = signal.signal


def real_clients() -> Clients:
    import httpx
    from google.cloud import pubsub_v1
    from slack_bolt import App
    from slack_bolt.adapter.socket_mode import SocketModeHandler

    return Clients(
        app=lambda token: App(token=token),
        socket=SocketModeHandler,
        subscriber=pubsub_v1.SubscriberClient,
        http=lambda: httpx.Client(timeout=_GITHUB_TIMEOUT_SECONDS),
    )


def run(cfg: Config, secrets: Secrets, clients: Clients | None = None) -> None:
    """Serve until a signal (exit 0), or exit 1 when the queue stream ends or Slack stays down."""
    from triagebot.github import GitHubClient
    from triagebot.intake import Intake, SlackEvents
    from triagebot.issue_events import IssueEvents
    from triagebot.presenter import Presenter
    from triagebot.reactions import Reactions
    from triagebot.requests import Requests
    from triagebot.run_events import RunEvents
    from triagebot.slack_port import BoltSlack
    from triagebot.store import Store
    from triagebot.tokens import Tokens

    def now() -> datetime:
        return datetime.now(UTC)

    audit.set_bot_id(cfg.bot_id)
    clients = clients or real_clients()
    stop = threading.Event()
    slack_down = threading.Event()
    handler_lock = threading.Lock()
    opened: list[Callable[[], Any]] = []  # cleanups, in opening order
    pull = None
    try:
        store = Store(cfg.db_path, cfg.team_id, cfg.channel_id)

        def close_store() -> None:
            with handler_lock:  # let a running listener or tick finish first
                store.close()

        opened.append(close_store)
        app = clients.app(secrets.slack_bot_token)
        bot_user_id = app.client.auth_test()["user_id"]
        slack = BoltSlack(app.client)
        presenter = Presenter(cfg, store, slack)
        gh = GitHubClient(
            cfg.org, cfg.github_client_id, secrets.github_client_secret, clients.http()
        )
        tokens = Tokens(store, gh, secrets.token_key, now)
        requests = Requests(cfg, store, slack, presenter, gh, tokens, now)
        reactions = Reactions(cfg, store, presenter, bot_user_id)

        slack_events = SlackEvents(store, requests, reactions, lock=handler_lock)
        app.event("app_mention")(slack_events.on_mention)
        app.event("reaction_added")(slack_events.on_reaction_added)
        socket = clients.socket(app, secrets.slack_app_token)
        socket.connect()
        opened.append(socket.close)

        intake = Intake(
            store,
            IssueEvents(cfg, store, presenter, now),
            RunEvents(cfg, store, slack, presenter, now),
            lock=handler_lock,
            stop=stop,
        )
        subscriber = clients.subscriber()
        opened.append(subscriber.close)
        # With message ordering enabled on the subscription, the client hands
        # out one message per ordering key at a time.
        pull = subscriber.subscribe(
            cfg.pubsub_subscription,
            callback=intake.on_message,
            await_callbacks_on_shutdown=True,
        )

        def tick() -> None:
            with handler_lock:
                requests.check_timeouts()
                presenter.settle_owed()

        start_ticker(tick, TIMEOUT_CHECK_SECONDS, stop)

        watch = SocketWatch(lambda: socket_last_pong(socket))

        def check_socket() -> None:
            if watch.down_too_long():
                _log.error(
                    "Slack connection down for over %d seconds; exiting",
                    SOCKET_DOWN_LIMIT_SECONDS,
                )
                slack_down.set()
                stop.set()  # wake queue callbacks that are waiting to retry
                pull.cancel()

        start_ticker(check_socket, SOCKET_CHECK_SECONDS, stop)

        def on_signal(signum: int, frame: Any) -> None:
            stop.set()
            # cancel() can block; keep the signal handler short.
            threading.Thread(target=pull.cancel, daemon=True).start()

        clients.signal(signal.SIGTERM, on_signal)
        clients.signal(signal.SIGINT, on_signal)
    except Exception as exc:
        _close(opened, pull)
        raise SystemExit(f"triagebot: startup failed ({type(exc).__name__})") from None

    _log.info("triagebot started")
    code = 0
    try:
        # Returns after cancel() once running callbacks have finished.
        pull.result()
    except Exception as exc:
        if not stop.is_set():
            _log.error("queue subscription ended: %s", type(exc).__name__)
            code = 1
    if slack_down.is_set() or not stop.is_set():
        code = 1
    stop.set()
    _close(opened, pull)
    _log.info("triagebot stopped")
    raise SystemExit(code)


def _close(opened: list[Callable[[], Any]], pull: Any) -> None:
    if pull is not None:
        try:
            pull.cancel()
        except Exception as exc:
            _log.error("close failed: %s", type(exc).__name__)
    for close in reversed(opened):
        try:
            close()
        except Exception as exc:
            _log.error("close failed: %s", type(exc).__name__)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    quiet_libraries()
    try:
        cfg = _load_config(os.environ)
        secrets = load_secrets(os.environ)
    except StartupError as exc:
        sys.exit(f"triagebot: {exc}")
    run(cfg, secrets)
