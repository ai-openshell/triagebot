# SPDX-License-Identifier: Apache-2.0
"""GitHub REST client: device-flow sign-in, permission checks, issue changes.

Exceptions never carry tokens, device codes or response bodies, and are raised
outside any `except` block so they chain to no httpx exception (its request
headers hold the bearer token).
"""

import contextlib
import re
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import httpx

_API = "https://api.github.com"
_DEVICE_CODE_URL = "https://github.com/login/device/code"
_ACCESS_TOKEN_URL = "https://github.com/login/oauth/access_token"
_DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
_API_VERSION = "2022-11-28"
_MAX_INTERVAL = 60
_TRIAGE_PERMISSIONS = ("triage", "push", "maintain", "admin")
_REPO_RE = re.compile(r"[A-Za-z0-9._-]+")
# Same rule as the approval gate in ai-openshell/openshell
# (tasks/scripts/check_maintainer_approval.py): only a login written as a link
# to a GitHub profile counts, anywhere in the file.
_MAINTAINER_RE = re.compile(
    r"\[@([A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)\]\(https://github\.com/"
)
_NO_EXPIRY_MESSAGE = (
    "token response lacks a refresh token or expiration; "
    "enable user-token expiration on the GitHub App"
)


@dataclass(frozen=True)
class DeviceCode:
    device_code: str = field(repr=False)
    user_code: str
    verification_uri: str
    interval: int
    expires_in: int


@dataclass(frozen=True)
class Issue:
    is_pull_request: bool
    labels: frozenset[str]  # lowercased; GitHub label names ignore case


@dataclass(frozen=True)
class TokenSet:
    access_token: str = field(repr=False)
    expires_at: datetime
    refresh_token: str = field(repr=False)


class AuthExpired(Exception):
    """The user's GitHub authorization is gone (bad refresh token, 401, denied)."""


class GitHubError(Exception):
    def __init__(self, status: int, detail: str | None = None):
        msg = f"GitHub request failed with status {status}"
        super().__init__(f"{msg}: {detail}" if detail else msg)
        self.status = status


class NotFound(GitHubError):
    def __init__(self) -> None:
        super().__init__(404)


class SlowDown(Exception):
    """GitHub asked the device-flow poller to back off.

    `interval` is GitHub's new minimum polling interval in seconds (capped at
    60), or None when the response carried no usable value.
    """

    def __init__(self, interval: int | None):
        super().__init__("GitHub asked to slow down device-flow polling")
        self.interval = interval


def _bounded_interval(value: object) -> int | None:
    if type(value) is not int or value <= 0:
        return None
    return min(value, _MAX_INTERVAL)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _check_repo(repo: str) -> None:
    if (
        not isinstance(repo, str)
        or repo in (".", "..")
        or _REPO_RE.fullmatch(repo) is None
    ):
        raise ValueError("invalid repository name")


def _check_number(number: int) -> None:
    if type(number) is not int or number <= 0:
        raise ValueError("invalid issue number")


def _maintainer_logins(text: str) -> frozenset[str]:
    return frozenset(m.lower() for m in _MAINTAINER_RE.findall(text))


class GitHubClient:
    def __init__(
        self,
        org: str,
        client_id: str,
        client_secret: str,
        http: httpx.Client,
        now: Callable[[], datetime] = _utc_now,
    ):
        self._org = org
        self._client_id = client_id
        self._client_secret = client_secret
        self._http = http
        self._now = now
        self._maint_lock = threading.Lock()
        # repo -> (ETag, logins); used only after GitHub answers 304 to it.
        self._maint: dict[str, tuple[str, frozenset[str]]] = {}

    # --- device flow -------------------------------------------------

    def start_device_flow(self) -> DeviceCode:
        body = self._oauth_post(_DEVICE_CODE_URL, {"client_id": self._client_id})
        try:
            code = DeviceCode(
                device_code=body["device_code"],
                user_code=body["user_code"],
                verification_uri=body["verification_uri"],
                interval=int(body["interval"]),
                expires_in=int(body["expires_in"]),
            )
        except (KeyError, TypeError, ValueError):
            code = None
        if code is None:
            raise GitHubError(0)
        return code

    def poll_device_flow(self, device_code: str) -> TokenSet | None:
        body = self._oauth_post(
            _ACCESS_TOKEN_URL,
            {
                "client_id": self._client_id,
                "device_code": device_code,
                "grant_type": _DEVICE_GRANT,
            },
        )
        error = body.get("error")
        if error == "authorization_pending":
            return None
        if error == "slow_down":
            raise SlowDown(_bounded_interval(body.get("interval")))
        if error in ("expired_token", "access_denied"):
            raise AuthExpired()
        if error is not None:
            raise GitHubError(200, "device flow error")
        return self._token_set(body)

    def refresh(self, refresh_token: str) -> TokenSet:
        body = self._oauth_post(
            _ACCESS_TOKEN_URL,
            {
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
            expire_on_401=True,
        )
        error = body.get("error")
        if error == "bad_refresh_token":
            raise AuthExpired()
        if error is not None:
            # e.g. incorrect_client_credentials: our configuration, not the user's.
            raise GitHubError(200, "token refresh error")
        return self._token_set(body)

    def _send(self, method: str, url: str, **kwargs) -> httpx.Response:
        failed = False
        try:
            resp = self._http.request(method, url, **kwargs)
        except httpx.HTTPError:
            failed = True
        if failed:
            raise GitHubError(0, "transport error")
        return resp

    def _oauth_post(
        self, url: str, data: dict[str, str], *, expire_on_401: bool = False
    ) -> dict:
        resp = self._send(
            "POST", url, data=data, headers={"Accept": "application/json"}
        )
        if resp.status_code == 401 and expire_on_401:
            raise AuthExpired()
        if resp.status_code != 200:
            raise GitHubError(resp.status_code)
        return self._json(resp)

    def _token_set(self, body: dict) -> TokenSet:
        if not all(
            k in body
            for k in ("refresh_token", "expires_in", "refresh_token_expires_in")
        ):
            raise GitHubError(200, _NO_EXPIRY_MESSAGE)
        now = self._now()
        try:
            ts = TokenSet(
                access_token=body["access_token"],
                expires_at=now + timedelta(seconds=int(body["expires_in"])),
                refresh_token=body["refresh_token"],
            )
        except (KeyError, TypeError, ValueError):
            ts = None
        if ts is None:
            raise GitHubError(200, "malformed token response")
        return ts

    # --- REST API ----------------------------------------------------

    def _request(
        self,
        method: str,
        path: str,
        token: str | None,
        *,
        accept: str = "application/vnd.github+json",
        params: dict[str, str] | None = None,
        json: dict | None = None,
    ) -> httpx.Response:
        headers = {"Accept": accept, "X-GitHub-Api-Version": _API_VERSION}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        resp = self._send(
            method, f"{_API}{path}", headers=headers, params=params, json=json
        )
        if resp.status_code == 401 and token is not None:
            raise AuthExpired()
        if not resp.is_success:
            raise GitHubError(resp.status_code)
        return resp

    def _json(self, resp: httpx.Response) -> dict:
        body = None
        with contextlib.suppress(ValueError):
            body = resp.json()
        if not isinstance(body, dict):
            raise GitHubError(resp.status_code)
        return body

    def whoami(self, token: str) -> str:
        login = self._json(self._request("GET", "/user", token)).get("login")
        if not isinstance(login, str):
            raise GitHubError(0)
        return login.lower()

    def can_triage(self, token: str, repo: str) -> bool:
        _check_repo(repo)
        body = self._json(self._request("GET", f"/repos/{self._org}/{repo}", token))
        perms = body.get("permissions") or {}
        return any(perms.get(p) is True for p in _TRIAGE_PERMISSIONS)

    def maintainers(self, repo: str) -> frozenset[str]:
        """The repo's current maintainer logins. Asks GitHub every time; raises
        when GitHub does not answer or the list is empty."""
        _check_repo(repo)
        headers = {
            "Accept": "application/vnd.github.raw+json",
            "X-GitHub-Api-Version": _API_VERSION,
        }
        with self._maint_lock:
            cached = self._maint.get(repo)
            if cached is not None:
                headers["If-None-Match"] = cached[0]
            resp = self._send(
                "GET",
                f"{_API}/repos/{self._org}/{repo}/contents/MAINTAINERS.md",
                headers=headers,
                params={"ref": "main"},
            )
            if resp.status_code == 304 and cached is not None:
                return cached[1]
            self._maint.pop(repo, None)
            if not resp.is_success:
                raise GitHubError(resp.status_code)
            logins = _maintainer_logins(resp.text)
            if not logins:
                raise GitHubError(0, "no maintainers found")
            etag = resp.headers.get("ETag")
            if etag:
                self._maint[repo] = (etag, logins)
            return logins

    def issue(self, token: str, repo: str, number: int) -> Issue:
        _check_repo(repo)
        _check_number(number)
        missing = False
        try:
            resp = self._request(
                "GET", f"/repos/{self._org}/{repo}/issues/{number}", token
            )
        except GitHubError as e:
            if e.status != 404:
                raise
            missing = True
        if missing:
            raise NotFound()
        data = self._json(resp)
        labels = data.get("labels")
        return Issue(
            is_pull_request="pull_request" in data,
            labels=frozenset(
                label["name"].lower()
                for label in (labels if isinstance(labels, list) else [])
                if isinstance(label, dict) and isinstance(label.get("name"), str)
            ),
        )

    def remove_label(self, token: str, repo: str, number: int, label: str) -> None:
        _check_repo(repo)
        _check_number(number)
        path = (
            f"/repos/{self._org}/{repo}/issues/{number}/labels/{quote(label, safe='')}"
        )
        status = None
        try:
            self._request("DELETE", path, token)
        except GitHubError as e:
            status = e.status
        if status is not None and status != 404:
            raise GitHubError(status)

    def add_labels(
        self, token: str, repo: str, number: int, labels: Sequence[str]
    ) -> None:
        _check_repo(repo)
        _check_number(number)
        self._request(
            "POST",
            f"/repos/{self._org}/{repo}/issues/{number}/labels",
            token,
            json={"labels": list(labels)},
        )

    def close_issue(self, token: str, repo: str, number: int) -> None:
        """Close the issue as not planned."""
        _check_repo(repo)
        _check_number(number)
        self._request(
            "PATCH",
            f"/repos/{self._org}/{repo}/issues/{number}",
            token,
            json={"state": "closed", "state_reason": "not_planned"},
        )

    def add_comment(self, token: str, repo: str, number: int, body: str) -> None:
        _check_repo(repo)
        _check_number(number)
        self._request(
            "POST",
            f"/repos/{self._org}/{repo}/issues/{number}/comments",
            token,
            json={"body": body},
        )
