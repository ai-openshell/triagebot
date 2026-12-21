# SPDX-FileCopyrightText: Copyright (c) 2025-2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Activity log: actions and IDs only, never message text, titles or tokens."""

import json
import logging

_log = logging.getLogger("triagebot.audit")
# This bot's Slack bot ID, from config; set once at startup.
_bot_id = ""


def set_bot_id(bot_id: str) -> None:
    """Record the bot ID that every later audit line carries."""
    global _bot_id
    _bot_id = bot_id


def audit(action: str, *, user: str | None, channel: str, correlation_id: str) -> None:
    _log.info(
        json.dumps(
            {
                "action": action,
                "user": user,
                "bot_id": _bot_id,
                "channel": channel,
                "correlation_id": correlation_id,
            },
            sort_keys=True,
        )
    )
