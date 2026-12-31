# SPDX-License-Identifier: Apache-2.0
"""Pure rules for an item's color bar, status line and phase."""

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Literal

IssuePhase = Literal["working", "waiting", "needs_info", "done", "error"]
RunPhase = Literal["working", "rerunning", "first_pass", "done", "failed", "error"]
Bar = Literal["red", "green", "grey", "amber"]

BAR_HEX: Mapping[Bar, str] = MappingProxyType(
    {"red": "#D1242F", "green": "#1F883D", "grey": "#59636E", "amber": "#BF8700"}
)
TERMINAL: frozenset[str] = frozenset({"done", "failed", "first_pass"})

LABEL_ACCEPTED = "state:accepted"
LABEL_TRIAGE_NEEDED = "state:triage-needed"
LABEL_VALIDATED = "state:validated"
LABEL_NEEDS_INFO = "state:needs-info"
LABEL_READY_FOR_HUMAN = "ready-for:human"

_ISSUE_PHASE_LINES: Mapping[str, str] = {
    "working": "triage running",
    "waiting": "waiting for a maintainer's decision",
    "needs_info": "waiting for the reporter",
    "error": "triage failed",
    "done": "done",
}


def issue_bar(state: str, labels: Sequence[str]) -> Bar:
    # Accepted outranks closed: it is the weightier decision, and closing is
    # trivially reversed.
    if LABEL_ACCEPTED in labels:
        return "green"
    if state == "closed":
        return "grey"
    if LABEL_VALIDATED in labels or LABEL_NEEDS_INFO in labels:
        return "amber"
    return "red"


def issue_status_line(
    phase: IssuePhase, state: str, labels: Sequence[str], actor: str | None
) -> str:
    bar = issue_bar(state, labels)
    if bar == "green":
        return f"accepted by @{actor}" if actor else "accepted"
    if bar == "grey":
        return "closed"
    if bar == "amber":
        if LABEL_VALIDATED in labels:
            by = f" by @{actor}" if actor else ""
            return f"validated{by}; decision pending"
        return f"needs info; asked by @{actor}" if actor else "needs info"
    return _ISSUE_PHASE_LINES[phase]


def issue_phase_after_state_change(
    phase: IssuePhase, state: str, labels: Sequence[str]
) -> IssuePhase:
    bar = issue_bar(state, labels)
    if bar == "red":
        # The reporter is no longer being waited on once the label is gone.
        return "waiting" if phase == "needs_info" else phase
    if bar == "amber" and LABEL_VALIDATED not in labels:
        return "needs_info"
    # Accepted, closed and validated end the item in Slack.
    return "done"


def reaction_status(name: str, reactions: Mapping[str, tuple[str, ...]]) -> str | None:
    for status, names in reactions.items():
        if name in names:
            return status
    return None


def run_bar(outcome: Literal["failed", "rerunning", "passed"]) -> Bar:
    return {"failed": "red", "rerunning": "amber", "passed": "green"}[outcome]
