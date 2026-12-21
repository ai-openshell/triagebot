# SPDX-FileCopyrightText: Copyright (c) 2025-2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Find a message posted by the bot's own incoming webhook."""

import json

from triagebot.config import Config
from triagebot.slack_port import RateLimited, SlackError, SlackPort

_SCAN = 200


def _is_top_level(message: dict) -> bool:
    thread_ts = message.get("thread_ts")
    return thread_ts is None or thread_ts == message.get("ts")


def _contains(message: dict, key: str) -> bool:
    haystack = json.dumps(
        [
            message.get("text", ""),
            message.get("attachments", []),
            message.get("blocks", []),
        ],
        ensure_ascii=False,
    )
    start = haystack.find(key)
    while start != -1:
        end = start + len(key)
        # The key must not be a prefix of a longer token (".../attempts/1" vs "/10").
        if end == len(haystack) or not (
            haystack[end].isascii() and haystack[end].isalnum()
        ):
            return True
        start = haystack.find(key, start + 1)
    return False


def _ours(
    slack: SlackPort, message: dict, cfg: Config, cache: dict[str, str | None]
) -> bool:
    bot_id = message.get("bot_id")
    if not bot_id:
        return False  # a person (or something we can't attribute)
    if bot_id == cfg.bot_id:
        # The bot's own posts are never the webhook notice, and its cards
        # carry untrusted GitHub text that can contain any key.
        return False
    if bot_id in cfg.webhook_bot_ids:
        return True
    if bot_id not in cache:
        try:
            cache[bot_id] = slack.bot_app_id(bot_id)
        except RateLimited:
            raise
        except SlackError:
            cache[bot_id] = None  # unknown bot: not ours, keep scanning
    return cache[bot_id] == cfg.app_id


def find_message(
    slack: SlackPort,
    channel: str,
    key: str,
    cfg: Config,
    cache: dict[str, str | None],
) -> str | None:
    """Return the ts of the newest top-level webhook message containing `key`.

    The bot's own posts never match.
    """
    for message in slack.history(channel, _SCAN):
        if (
            _is_top_level(message)
            and _contains(message, key)
            and _ours(slack, message, cfg, cache)
        ):
            return message["ts"]
    return None
