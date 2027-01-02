# SPDX-License-Identifier: Apache-2.0
"""Pure builders for Slack message payloads. No I/O."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from triagebot.status import BAR_HEX, Bar

_MAX_SECTION = 3000
_MAX_URL = 500
_GITHUB_PREFIX = "https://github.com/"
_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_HEADER = re.compile(r"^#{1,6}[ \t]+(.+?)[ \t]*$", re.MULTILINE)
_UNSAFE_URL = re.compile(r"[\s<>|]")
_PLACEHOLDER = re.compile(r"\x00(\d+)\x00")
_LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?")
_SLACK_USER = re.compile(r"[UW][A-Z0-9]+")


@dataclass(frozen=True)
class Message:
    text: str
    attachments: list[dict]


def _esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _clip(raw: str, budget: int) -> str:
    """Escape raw text, cutting the raw text (never an entity) to fit budget."""
    full = _esc(raw)
    if len(full) <= budget:
        return full
    out: list[str] = []
    used = 0
    for ch in raw:
        piece = _esc(ch)
        if used + len(piece) > budget - 1:
            break
        out.append(piece)
        used += len(piece)
    return "".join(out) + "…"


def _trunc(text: str, limit: int = _MAX_SECTION) -> str:
    # Last-resort backstop; callers clip their raw text so this should not fire.
    return text if len(text) <= limit else text[: limit - 1] + "…"


def link(url: str, text_escaped: str) -> str:
    """Link only clean github.com URLs; anything else renders as plain text.

    A URL over _MAX_URL characters is not linked either, so truncating a
    block can never cut a link in half.
    """
    if (
        len(url) <= _MAX_URL
        and url.startswith(_GITHUB_PREFIX)
        and not _UNSAFE_URL.search(url)
    ):
        return f"<{_esc(url)}|{text_escaped}>"
    return text_escaped


def _mrkdwn(text: str) -> dict:
    # verbatim: Slack links only what the renderer wrote as <url|text> or a
    # mention, never a bare URL or name in contributor text.
    return {"type": "mrkdwn", "text": _trunc(text), "verbatim": True}


def _section(text: str) -> dict:
    return {"type": "section", "text": _mrkdwn(text)}


def _context(text: str) -> dict:
    return {"type": "context", "elements": [_mrkdwn(text)]}


def _attachment(bar: Bar, blocks: list[dict]) -> list[dict]:
    return [{"color": BAR_HEX[bar], "blocks": blocks}]


def _name_actor(status_esc: str, item_data: dict) -> tuple[str, str]:
    """The status line for the message text and for the card.

    The text mentions the actor's Slack account; the card links the GitHub handle.
    """
    login = item_data.get("actor") or ""
    handle = f"@{login}"
    if not _LOGIN.fullmatch(login) or handle not in status_esc:
        return status_esc, status_esc
    card = status_esc.replace(handle, link(f"{_GITHUB_PREFIX}{login}", handle), 1)
    slack = item_data.get("actor_slack") or ""
    if not _SLACK_USER.fullmatch(slack):
        return status_esc, card
    return status_esc.replace(handle, f"<@{slack}>", 1), card


def issue_card(item_data: dict, bar: Bar, status_line: str, minimized: bool) -> Message:
    ref = f"{item_data['repo']}#{item_data['number']}"
    ref_esc = _clip(ref, 200)
    title_esc = _clip(item_data["title"], 1000)
    status_text, status_esc = _name_actor(_clip(status_line, 500), item_data)
    header = f"*{link(item_data['url'], ref_esc)}  {title_esc}*"
    text = f"{ref_esc} {title_esc} — {status_text}"
    if minimized:
        blocks = [_section(f"{header} · {status_esc}")]
        return Message(text, _attachment(bar, blocks))

    parts = [f"Opened by @{_clip(item_data['author'], 200)}"]
    labels = item_data.get("labels") or []
    if labels:
        parts.append(_clip(", ".join(labels), 1000))

    blocks = [_section(header), _context(" · ".join(parts))]
    excerpt = item_data.get("body_excerpt") or ""
    if excerpt.strip():
        budget = _MAX_SECTION - 2 * len(excerpt.splitlines())
        quoted = "\n".join(f"> {line}" for line in _clip(excerpt, budget).splitlines())
        blocks.append(_section(quoted))
    blocks.append(_section(f"Status: {status_esc}"))
    return Message(text, _attachment(bar, blocks))


def run_notice(
    item_data: dict, bar: Bar, mentions: Sequence[str], minimized: bool
) -> Message:
    failed = item_data["outcome"] == "failed"
    emoji = ":x:" if failed else ":white_check_mark:"
    summary = (
        f"OpenShell {_clip(item_data['workflow'], 100)} {_clip(item_data['tag'], 100)} "
        f"{item_data['outcome']} (attempt {item_data['attempt']})"
    )
    first = f"{emoji} {summary} · {link(item_data['url'], 'run')}"
    if minimized:
        return Message(summary, _attachment(bar, [_section(first)]))

    tail = " ".join(mentions) if failed and mentions else ""
    jobs = item_data.get("failed_jobs") or []
    budget = _MAX_SECTION - len(first) - len(tail) - 2 - 40
    lines = [first]
    used = 0
    for i, job in enumerate(jobs):
        line = f"• {_clip(job, 200)}"
        if used + len(line) + 1 > budget:
            lines.append(f"• …and {len(jobs) - i} more")
            break
        lines.append(line)
        used += len(line) + 1
    if tail:
        lines.append(tail)
    return Message(summary, _attachment(bar, [_section("\n".join(lines))]))


def reassessing(item_data: dict) -> str:
    """The notice that an issue's triage runs again with more information."""
    ref_esc = _clip(f"{item_data['repo']}#{item_data['number']}", 200)
    return f"Reassessing {link(item_data['url'], ref_esc)} with more info"


def markdown_reply(title: str, markdown: str) -> str:
    text = _esc(markdown.replace("\x00", ""))
    links: list[str] = []

    def stash(m: re.Match[str]) -> str:
        links.append(f"<{m.group(2).replace('|', '%7C')}|{m.group(1)}>")
        return f"\x00{len(links) - 1}\x00"

    text = _LINK.sub(stash, text)
    text = _HEADER.sub(lambda m: f"*{_BOLD.sub(r'\1', m.group(1))}*", text)
    text = _BOLD.sub(r"*\1*", text)
    text = _PLACEHOLDER.sub(lambda m: links[int(m.group(1))], text)
    return f"*{_esc(title)}*\n{text}"
