# SPDX-License-Identifier: Apache-2.0
from types import SimpleNamespace

from slack_sdk.socket_mode.builtin.connection import Connection

from triagebot.app import (
    SOCKET_DOWN_LIMIT_SECONDS,
    SOCKET_STALE_SECONDS,
    SocketWatch,
    socket_last_pong,
)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_a_session_that_keeps_answering_is_never_down():
    clock = Clock()
    watch = SocketWatch(lambda: clock.now - 5, clock, clock)
    clock.now += 10 * SOCKET_DOWN_LIMIT_SECONDS
    assert not watch.down_too_long()


def test_sessions_that_never_answer_are_down_after_the_limit():
    clock = Clock()
    watch = SocketWatch(lambda: None, clock, clock)
    clock.now += SOCKET_DOWN_LIMIT_SECONDS
    assert not watch.down_too_long()
    clock.now += 1
    assert watch.down_too_long()


def test_a_stale_pong_counts_as_down_and_a_fresh_one_recovers():
    clock = Clock()
    pong = [clock.now]
    watch = SocketWatch(lambda: pong[0], clock, clock)
    assert not watch.down_too_long()
    clock.now += SOCKET_STALE_SECONDS + SOCKET_DOWN_LIMIT_SECONDS + 1
    assert watch.down_too_long()
    pong[0] = clock.now
    assert not watch.down_too_long()


def test_last_pong_reads_the_slack_library_session():
    # Guards the attribute names this depends on in slack_sdk.
    session = Connection(url="wss://example.invalid/", logger=None)
    assert session.last_ping_pong_time is None
    session.last_ping_pong_time = 42.0
    socket = SimpleNamespace(client=SimpleNamespace(current_session=session))
    assert socket_last_pong(socket) == 42.0
    assert socket_last_pong(SimpleNamespace(client=None)) is None
