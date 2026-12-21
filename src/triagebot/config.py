# SPDX-FileCopyrightText: Copyright (c) 2025-2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Reviewed YAML configuration read by every module of the bot."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal, cast

import yaml

_MODES = ("post", "find")

_DEFAULT_REACTIONS: dict[str, tuple[str, ...]] = {
    "working": ("eyes",),
    "waiting": ("waiting-for-someone-to-do-something",),
    "rerunning": ("rerunning-once", "repeat_one"),
    "error": ("warning",),
    "first_pass": ("tada",),
    "done": ("white_check_mark",),
    "failed": ("x",),
}

_REQUIRED = (
    "team_id",
    "channel_id",
    "app_id",
    "bot_id",
    "webhook_bot_ids",
    "org",
    "repos",
    "workflows",
    "github_client_id",
    "db_path",
    "pubsub_subscription",
)
_KNOWN = frozenset(_REQUIRED) | {"reactions"}


@dataclass(frozen=True)
class WorkflowConfig:
    mode: Literal["post", "find"]
    mentions: tuple[str, ...]  # Slack mention strings, e.g. "<!subteam^S123>"


@dataclass(frozen=True)
class Config:
    team_id: str
    channel_id: str
    app_id: str
    bot_id: str
    webhook_bot_ids: tuple[str, ...]
    org: str
    repos: tuple[str, ...]  # short names, first is the default
    workflows: Mapping[str, WorkflowConfig]
    github_client_id: str
    # status -> emoji names; the first is used to add, all are recognized
    reactions: Mapping[str, tuple[str, ...]]
    db_path: str
    pubsub_subscription: str  # projects/<p>/subscriptions/<s>


def configured_repo(cfg: Config, name: str) -> str | None:
    """The config's spelling of repository `name` (any case), or None."""
    folded = name.casefold()
    for repo in cfg.repos:
        if repo.casefold() == folded:
            return repo
    return None


def _string(value: Any, key: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{key}: must be a non-empty string")
    return value


def _strings(value: Any, key: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ValueError(f"{key}: must be a list of non-empty strings")
    return tuple(value)


def _mapping(value: Any, key: str) -> Mapping[str, Any]:
    if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
        raise ValueError(f"{key}: must be a mapping")
    return value


def _workflow(value: Any, key: str) -> WorkflowConfig:
    body = _mapping(value, key)
    unknown = set(body) - {"mode", "mentions"}
    if unknown:
        raise ValueError(f"{key}: unknown key {sorted(unknown)[0]!r}")
    mode = body.get("mode")
    if mode not in _MODES:
        raise ValueError(f"{key}.mode: must be one of {', '.join(_MODES)}")
    mentions = _strings(body.get("mentions", []), f"{key}.mentions")
    return WorkflowConfig(mode=cast(Literal["post", "find"], mode), mentions=mentions)


def load(path: str) -> Config:
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    data = _mapping(raw, "config")

    unknown = set(data) - _KNOWN
    if unknown:
        raise ValueError(f"unknown config key {sorted(unknown)[0]!r}")
    for key in _REQUIRED:
        if key not in data:
            raise ValueError(f"{key}: required key is missing")

    repos = _strings(data["repos"], "repos")
    if not repos:
        raise ValueError("repos: must not be empty")

    workflows = {
        name: _workflow(body, f"workflows.{name}")
        for name, body in _mapping(data["workflows"], "workflows").items()
    }

    reactions = dict(_DEFAULT_REACTIONS)
    overrides = _mapping(data.get("reactions", {}), "reactions")
    for status, names in overrides.items():
        if status not in _DEFAULT_REACTIONS:
            raise ValueError(f"reactions: unknown status {status!r}")
        emoji = _strings(names, f"reactions.{status}")
        if not emoji:
            raise ValueError(f"reactions.{status}: must not be empty")
        reactions[status] = emoji

    return Config(
        team_id=_string(data["team_id"], "team_id"),
        channel_id=_string(data["channel_id"], "channel_id"),
        app_id=_string(data["app_id"], "app_id"),
        bot_id=_string(data["bot_id"], "bot_id"),
        webhook_bot_ids=_strings(data["webhook_bot_ids"], "webhook_bot_ids"),
        org=_string(data["org"], "org"),
        repos=repos,
        workflows=MappingProxyType(workflows),
        github_client_id=_string(data["github_client_id"], "github_client_id"),
        reactions=MappingProxyType(reactions),
        db_path=_string(data["db_path"], "db_path"),
        pubsub_subscription=_string(data["pubsub_subscription"], "pubsub_subscription"),
    )
