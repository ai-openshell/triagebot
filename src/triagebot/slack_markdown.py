# SPDX-License-Identifier: Apache-2.0
"""Turn a Slack message's text into GitHub Markdown. No I/O."""

import re
from collections.abc import Callable

# Slack escapes only these three in message text, and writes every mention,
# channel and link as an <...> token.
_TOKEN = re.compile(r"<([^<>]*)>|&(amp|lt|gt);")
_ENTITIES = {"amp": "&", "lt": "<", "gt": ">"}
# A Slack permalink or deep link names the workspace and channel.
_SLACK_URL = re.compile(
    r"(?:https?://(?:[\w-]+\.)*slack\.com(?!\.?[\w-])|slack://)[^\s`<>)\]]*",
    re.IGNORECASE,
)
_SLACK_LINK = "a Slack link"


def _unescape(text: str) -> str:
    return re.sub(r"&(amp|lt|gt);", lambda m: _ENTITIES[m[1]], text)


def to_github_markdown(text: str, login_for: Callable[[str], str | None]) -> str:
    """`login_for` maps a Slack user ID to its linked GitHub login, if any.

    No Slack user, channel or group ID reaches the result.
    """

    def token(m: re.Match[str]) -> str:
        if m[2]:
            return _ENTITIES[m[2]]
        target, _, label = m[1].partition("|")
        label = _unescape(label)
        if target.startswith("@"):
            login = login_for(target[1:])
            return f"@{login}" if login else "a maintainer"
        if target.startswith("#"):
            return f"#{label}" if label else "a channel"
        if target.startswith("!"):
            if label:
                return label.removeprefix("@")
            word = target[1:].partition("^")[0]
            return "a group" if word == "subteam" else word
        url = _unescape(target)
        named = bool(label) and label != url
        if _SLACK_URL.match(url):
            return label if named else _SLACK_LINK
        return f"[{label}]({url})" if named else url

    # Slack leaves a URL inside code formatting as plain text, not a token.
    return _SLACK_URL.sub(_SLACK_LINK, _TOKEN.sub(token, text))
