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


def audit(
    action: str,
    *,
    user: str | None,
    channel: str,
    correlation_id: str,
    status: int | None = None,
) -> None:
    line: dict = {
        "action": action,
        "user": user,
        "bot_id": _bot_id,
        "channel": channel,
        "correlation_id": correlation_id,
    }
    if status is not None:
        line["status"] = status  # an HTTP status; never a response body
    _log.info(json.dumps(line, sort_keys=True))
