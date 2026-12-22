# SPDX-License-Identifier: Apache-2.0
"""Hands queue events and Slack events to their handlers.

Queue delivery is at least once, and the handlers are replay-safe. An event is
recorded as done only after its handler returns, so a crash or a deploy
re-runs it rather than losing it; a recorded event is acked untouched.

An event that Slack rate-limits, or whose webhook notice is not there yet, is
run again inside its callback for up to MAX_RETRY_WAIT seconds. The Pub/Sub
client hands out one message per ordering key at a time, so later events for
the item stay undelivered and spend no delivery attempts meanwhile. An event
that still cannot finish, or fails unexpectedly, is nacked and redelivered.

Nacking releases the Pub/Sub client's hold on the ordering key, so the next
buffered event for the same item would run before the redelivery. Intake
therefore remembers which event blocks each ordering key and nacks later
events for that key untouched until the blocking event is acked. This relies
on there being exactly one process; after a restart Pub/Sub redelivers a
key's unacked events oldest first. A message that always fails is bounded by
the subscription's retry and dead-letter policies, not here.

Slack events are claimed before their handler runs (at most once): a
redelivered mention must never flip GitHub labels twice.

One handler lock serializes every handler that reads and rewrites items
(queue events, Slack listeners, the timeout ticker). No wait happens while it
is held. Logs carry action names, IDs and exception type names only.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any, Literal, Protocol

from triagebot.audit import audit
from triagebot.events import Envelope, InvalidEvent, decode, event_type
from triagebot.issue_events import IssueEvents
from triagebot.presenter import RetryLater
from triagebot.reactions import Reactions
from triagebot.requests import Requests
from triagebot.run_events import RunEvents
from triagebot.store import Store

_log = logging.getLogger(__name__)

# Longest an event is retried inside its callback before it is nacked. Must
# stay below the subscriber's maximum lease (one hour by default).
MAX_RETRY_WAIT = 600
# Wait before nacking an event whose handler failed unexpectedly.
ERROR_BACKOFF = 30
# Silence from a blocking event (seconds since it was last nacked) after which
# it stops holding back later events with its ordering key: it has most likely
# been dead-lettered and will not come back. Must stay below the
# subscription's dead-letter horizon (max delivery attempts times the retry
# backoff), or events held behind it burn their own delivery attempts.
BLOCK_TIMEOUT = 30 * 60
# Event ID namespaces: queue and Slack IDs share the store's events table.
_QUEUE = "queue:"
_SLACK = "slack:"

Outcome = Literal["ack", "nack"]
_Step = Literal["ack", "nack", "retry"]


class QueueMessage(Protocol):
    """The parts of a Pub/Sub subscriber message that intake uses."""

    data: bytes
    message_id: str
    ordering_key: str

    def ack(self) -> None: ...

    def nack(self) -> None: ...


class Intake:
    def __init__(
        self,
        store: Store,
        issue: IssueEvents,
        run: RunEvents,
        *,
        sleep: Callable[[float], Any] | None = None,
        lock: threading.Lock | None = None,
        stop: threading.Event | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._store = store
        self._issue = issue
        self._run = run
        self._stop = stop or threading.Event()
        # Waits end early when the process is stopping.
        self._sleep = sleep or self._stop.wait
        self._lock = lock or threading.Lock()
        self._clock = clock
        self._state = threading.Lock()  # guards the two collections below
        self._in_flight: set[str] = set()
        # ordering key -> (blocking event ID, when it was last nacked)
        self._blocked: dict[str, tuple[str, float]] = {}

    def handle_bytes(
        self, data: bytes, *, message_id: str = "", ordering_key: str = ""
    ) -> Outcome:
        step = self._handle(data, message_id, ordering_key)[0]
        return "ack" if step == "ack" else "nack"

    def on_message(self, message: QueueMessage) -> None:
        """Pub/Sub callback: always ends in exactly one ack or nack."""
        if self._stop.is_set():
            message.nack()
            return
        waited = 0
        while True:
            try:
                step, wait = self._handle(
                    message.data, message.message_id, message.ordering_key or ""
                )
            except Exception as exc:  # e.g. the store failed; never kill the callback
                _log.error(
                    "event intake failed: message=%s error=%s",
                    message.message_id,
                    type(exc).__name__,
                )
                step, wait = "nack", ERROR_BACKOFF
            if step == "ack":
                message.ack()
                return
            if step == "nack":
                if wait > 0:
                    self._sleep(wait)
                break
            # Retry here rather than nack: the callback keeps the ordering key.
            wait = min(max(wait, 1), MAX_RETRY_WAIT - waited)
            self._sleep(wait)
            waited += wait
            if waited >= MAX_RETRY_WAIT or self._stop.is_set():
                break
        message.nack()

    def _handle(self, data: bytes, message_id: str, key: str) -> tuple[_Step, int]:
        try:
            env = decode(data)
            kind = event_type(env)
        except InvalidEvent:
            # Acked so a poison message cannot loop; no content is logged.
            audit("invalid_event", user=None, channel="", correlation_id=message_id)
            return "ack", 0

        done_id = _QUEUE + env.id
        with self._state:
            blocker = self._blocked.get(key) if key else None
            if blocker is not None and self._clock() - blocker[1] >= BLOCK_TIMEOUT:
                # The blocking event never came back (dead-lettered, say).
                _log.warning("ordering block expired: behind=%s", blocker[0])
                del self._blocked[key]
                blocker = None
            if blocker is not None and blocker[0] != env.id:
                _log.info("event held: id=%s behind=%s", env.id, blocker[0])
                return "nack", 0
            if self._store.has_event(done_id):
                self._unblock(key, env.id)
                _log.debug("duplicate event: id=%s", env.id)
                return "ack", 0
            if done_id in self._in_flight:
                return "nack", 0
            self._in_flight.add(done_id)

        outcome: tuple[_Step, int] = ("nack", ERROR_BACKOFF)
        try:
            with self._lock:
                self._dispatch(env, kind)
                self._store.claim_event(done_id)
        except RetryLater as exc:
            _log.info(
                "event deferred: id=%s type=%s retry_after=%s",
                env.id,
                kind,
                exc.retry_after,
            )
            outcome = ("retry", exc.retry_after)
        except Exception as exc:
            _log.error(
                "event failed: id=%s type=%s error=%s",
                env.id,
                kind,
                type(exc).__name__,
            )
            outcome = ("nack", ERROR_BACKOFF)
        else:
            outcome = ("ack", 0)
        finally:
            with self._state:
                self._in_flight.discard(done_id)
                if outcome[0] == "ack":
                    self._unblock(key, env.id)
                elif key:
                    current = self._blocked.get(key)
                    if current is None or current[0] == env.id:
                        # A new blocker, or the blocker failing again: it is
                        # still alive, so restart its clock.
                        self._blocked[key] = (env.id, self._clock())
        return outcome

    def _unblock(self, key: str, event_id: str) -> None:
        blocker = self._blocked.get(key) if key else None
        if blocker is not None and blocker[0] == event_id:
            del self._blocked[key]

    def _dispatch(self, env: Envelope, kind: str) -> None:
        # decode admits only issue.* and run.* events.
        if kind.startswith("issue."):
            self._issue.handle(env)
        else:
            self._run.handle(env)


class SlackEvents:
    """Bolt listeners that drop Slack's redeliveries before the handlers run."""

    def __init__(
        self,
        store: Store,
        requests: Requests,
        reactions: Reactions,
        *,
        lock: threading.Lock | None = None,
    ):
        self._store = store
        self._requests = requests
        self._reactions = reactions
        self._lock = lock or threading.Lock()

    def on_mention(self, event: dict, body: dict) -> None:
        self._once(body, lambda: self._requests.on_mention(event))

    def on_reaction_added(self, event: dict, body: dict) -> None:
        self._once(body, lambda: self._reactions.on_reaction_added(event))

    def _once(self, body: dict[str, Any], handle: Callable[[], None]) -> None:
        event_id = body.get("event_id")
        try:
            with self._lock:
                if event_id and not self._store.claim_event(_SLACK + str(event_id)):
                    _log.debug("duplicate slack event: id=%s", event_id)
                    return
                handle()
        except Exception as exc:  # runs inside Bolt: never raise
            _log.error(
                "slack event failed: id=%s error=%s", event_id, type(exc).__name__
            )
