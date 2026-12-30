# SPDX-License-Identifier: Apache-2.0
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.fernet import Fernet

from triagebot.github import AuthExpired, GitHubError, TokenSet
from triagebot.store import Store
from triagebot.tokens import TokenKeyMismatch, Tokens

NOW = datetime(2026, 1, 1, tzinfo=UTC)
KEY = Fernet.generate_key()


class FakeGitHub:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.result: TokenSet | Exception | None = None

    def refresh(self, refresh_token: str) -> TokenSet:
        self.calls.append(refresh_token)
        if isinstance(self.result, Exception):
            raise self.result
        assert self.result is not None
        return self.result


def tokenset(access: str, refresh: str, ttl: int = 28800) -> TokenSet:
    return TokenSet(access, NOW + timedelta(seconds=ttl), refresh)


class Clock:
    def __init__(self) -> None:
        self.t = NOW

    def __call__(self) -> datetime:
        return self.t


@pytest.fixture
def env(tmp_path):
    path = str(tmp_path / "t.db")
    store = Store(path, "T0000000000", "C0000000000")
    gh = FakeGitHub()
    clock = Clock()
    tokens = Tokens(store, gh, KEY, clock)
    return path, store, gh, clock, tokens


def test_save_then_access_token_uses_cache(env):
    _, _, gh, _, tokens = env
    tokens.save("U0000000000", "example-maintainer-1", tokenset("at1", "rt1"))
    assert tokens.access_token("U0000000000") == "at1"
    assert gh.calls == []


def test_access_token_none_without_link(env):
    assert env[4].access_token("U0000000000") is None


def test_forget_deletes_link_and_cached_token(env):
    _, store, _, _, tokens = env
    tokens.save("U0000000000", "maint", tokenset("a1", "r1"))

    assert tokens.forget("U0000000000") is True
    assert store.get_link("U0000000000") is None
    assert tokens.access_token("U0000000000") is None
    assert tokens.forget("U0000000000") is False


def test_tokens_refresh_rotates_stored_refresh_token(env):
    _, store, gh, clock, tokens = env
    tokens.save("U0000000000", "example-maintainer-1", tokenset("at1", "rt1"))
    clock.t = NOW + timedelta(seconds=28800 - 59)
    gh.result = tokenset("at2", "rt2")
    assert tokens.access_token("U0000000000") == "at2"
    assert gh.calls == ["rt1"]
    gh.result = tokenset("at3", "rt3")
    clock.t = NOW + timedelta(seconds=28800 * 2)
    assert tokens.access_token("U0000000000") == "at3"
    assert gh.calls == ["rt1", "rt2"]
    link = store.get_link("U0000000000")
    assert link.github_login == "example-maintainer-1"


def test_cache_lost_on_restart_refreshes_from_store(env):
    _, store, gh, clock, tokens = env
    tokens.save("U0000000000", "example-maintainer-1", tokenset("at1", "rt1"))
    fresh = Tokens(store, gh, KEY, clock)
    gh.result = tokenset("at2", "rt2")
    assert fresh.access_token("U0000000000") == "at2"
    assert gh.calls == ["rt1"]


def test_tokens_bad_refresh_deletes_link_returns_none(env):
    _, store, gh, clock, tokens = env
    tokens.save("U0000000000", "example-maintainer-1", tokenset("at1", "rt1"))
    clock.t = NOW + timedelta(days=1)
    gh.result = AuthExpired()
    assert tokens.access_token("U0000000000") is None
    assert store.get_link("U0000000000") is None
    assert tokens.access_token("U0000000000") is None
    assert gh.calls == ["rt1"]


def test_refresh_token_stored_encrypted(env):
    path, store, _, _, tokens = env
    tokens.save(
        "U0000000000", "example-maintainer-1", tokenset("at-plain", "rt-plain-secret")
    )
    raw = (
        sqlite3.connect(path)
        .execute("SELECT refresh_token_enc FROM links")
        .fetchone()[0]
    )
    assert b"rt-plain-secret" not in bytes(raw)
    assert store.get_link("U0000000000").refresh_token_enc == bytes(raw)
    with open(path, "rb") as f:
        assert b"rt-plain-secret" not in f.read()
    assert b"at-plain" not in bytes(raw)


def test_cached_token_used_with_61_seconds_left(env):
    _, _, gh, clock, tokens = env
    tokens.save("U0000000000", "example-maintainer-1", tokenset("at1", "rt1"))
    clock.t = NOW + timedelta(seconds=28800 - 61)
    assert tokens.access_token("U0000000000") == "at1"
    assert gh.calls == []


def test_undecryptable_refresh_token_keeps_link_and_raises(env):
    _, store, gh, clock, tokens = env
    tokens.save("U0000000000", "example-maintainer-1", tokenset("at1", "rt1"))
    other = Tokens(store, gh, Fernet.generate_key(), clock)
    with pytest.raises(TokenKeyMismatch) as exc:
        other.access_token("U0000000000")
    assert "rt1" not in str(exc.value)
    assert store.get_link("U0000000000") is not None
    assert gh.calls == []


def test_github_error_on_refresh_keeps_link(env):
    _, store, gh, clock, tokens = env
    tokens.save("U0000000000", "example-maintainer-1", tokenset("at1", "rt1"))
    clock.t = NOW + timedelta(days=1)
    gh.result = GitHubError(200)
    with pytest.raises(GitHubError):
        tokens.access_token("U0000000000")
    assert store.get_link("U0000000000") is not None


def test_store_write_failure_keeps_new_access_token_in_memory(env, monkeypatch):
    _, store, gh, clock, tokens = env
    tokens.save("U0000000000", "example-maintainer-1", tokenset("at1", "rt1"))
    clock.t = NOW + timedelta(days=1)
    gh.result = tokenset("at2", "rt2", ttl=200000)
    monkeypatch.setattr(store, "put_link", _boom)
    with pytest.raises(RuntimeError):
        tokens.access_token("U0000000000")
    assert tokens.access_token("U0000000000") == "at2"
    assert gh.calls == ["rt1"]


def _boom(*_a, **_k):
    raise RuntimeError("disk full")
