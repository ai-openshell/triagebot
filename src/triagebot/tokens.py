# SPDX-License-Identifier: Apache-2.0
"""Per-maintainer GitHub user tokens: refresh tokens encrypted at rest, access tokens in memory."""

import threading
from collections.abc import Callable
from datetime import datetime, timedelta

from cryptography.fernet import Fernet, InvalidToken

from triagebot.github import AuthExpired, GitHubClient, TokenSet
from triagebot.store import Link, Store

_REFRESH_MARGIN = timedelta(seconds=60)


class TokenKeyMismatch(Exception):
    """A stored refresh token cannot be decrypted: the encryption key is wrong."""

    def __init__(self) -> None:
        super().__init__(
            "stored refresh token cannot be decrypted with the configured key"
        )


class Tokens:
    def __init__(
        self, store: Store, gh: GitHubClient, key: bytes, now: Callable[[], datetime]
    ):
        self._store = store
        self._gh = gh
        self._fernet = Fernet(key)
        self._now = now
        self._lock = threading.Lock()
        # Memory only, never persisted.
        self._access: dict[str, tuple[str, datetime]] = {}

    def save(self, slack_user: str, login: str, ts: TokenSet) -> None:
        with self._lock:
            self._store_link(slack_user, login, ts)

    def forget(self, slack_user: str) -> bool:
        """Delete the person's link and token. False when there was none."""
        with self._lock:
            linked = self._store.get_link(slack_user) is not None
            self._store.delete_link(slack_user)
            self._access.pop(slack_user, None)
            return linked

    def access_token(self, slack_user: str) -> str | None:
        with self._lock:
            link = self._store.get_link(slack_user)
            if link is None:
                self._access.pop(slack_user, None)
                return None
            cached = self._access.get(slack_user)
            if cached is not None and cached[1] - self._now() >= _REFRESH_MARGIN:
                return cached[0]
            try:
                refresh_token = self._fernet.decrypt(link.refresh_token_enc).decode()
            except InvalidToken:
                refresh_token = None
            if refresh_token is None:
                raise TokenKeyMismatch()
            try:
                ts = self._gh.refresh(refresh_token)
            except AuthExpired:
                self._store.delete_link(slack_user)
                self._access.pop(slack_user, None)
                return None
            self._store_link(slack_user, link.github_login, ts)
            return ts.access_token

    def _store_link(self, slack_user: str, login: str, ts: TokenSet) -> None:
        # Memory first: if the write fails the user is not stranded for the
        # token's lifetime (the error still propagates).
        self._access[slack_user] = (ts.access_token, ts.expires_at)
        self._store.put_link(
            Link(
                slack_user=slack_user,
                github_login=login,
                refresh_token_enc=self._fernet.encrypt(ts.refresh_token.encode()),
            )
        )
