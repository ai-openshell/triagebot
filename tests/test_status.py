# SPDX-FileCopyrightText: Copyright (c) 2025-2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
from types import MappingProxyType

import pytest

from triagebot.status import (
    BAR_HEX,
    LABEL_ACCEPTED,
    LABEL_TRIAGE_NEEDED,
    TERMINAL,
    issue_bar,
    issue_phase_after_state_change,
    issue_status_line,
    reaction_status,
    run_bar,
)

DEFAULTS = {
    "working": ("eyes",),
    "waiting": ("waiting-for-someone-to-do-something",),
    "rerunning": ("rerunning-once", "repeat_one"),
    "error": ("warning",),
    "first_pass": ("tada",),
    "done": ("white_check_mark",),
    "failed": ("x",),
}


@pytest.mark.parametrize(
    ("state", "labels", "expected"),
    [
        ("closed", [LABEL_ACCEPTED], "grey"),
        ("closed", [], "grey"),
        ("open", [LABEL_ACCEPTED], "green"),
        ("open", [LABEL_TRIAGE_NEEDED], "red"),
        ("open", [], "red"),
    ],
)
def test_issue_bar(state, labels, expected):
    assert issue_bar(state, labels) == expected


@pytest.mark.parametrize(
    ("phase", "state", "labels", "actor", "expected"),
    [
        ("working", "open", [], None, "triage running"),
        ("waiting", "open", [], None, "waiting for a maintainer's decision"),
        (
            "done",
            "open",
            [LABEL_ACCEPTED],
            "example-maintainer-1",
            "accepted by @example-maintainer-1",
        ),
        ("done", "open", [LABEL_ACCEPTED], None, "accepted"),
        ("waiting", "closed", [], None, "closed"),
        ("working", "closed", [LABEL_ACCEPTED], "example-maintainer-1", "closed"),
        ("error", "open", [], None, "triage failed"),
        ("done", "open", [], None, "done"),
    ],
)
def test_issue_status_line(phase, state, labels, actor, expected):
    assert issue_status_line(phase, state, labels, actor) == expected


@pytest.mark.parametrize(
    ("phase", "state", "labels", "expected"),
    [
        ("waiting", "open", [LABEL_ACCEPTED], "done"),
        ("working", "closed", [], "done"),
        ("waiting", "open", [LABEL_TRIAGE_NEEDED], "waiting"),
        ("working", "open", [], "working"),
        ("error", "open", [], "error"),
    ],
)
def test_issue_phase_after_state_change(phase, state, labels, expected):
    assert issue_phase_after_state_change(phase, state, labels) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("repeat_one", "rerunning"),
        ("rerunning-once", "rerunning"),
        ("eyes", "working"),
        ("tada", "first_pass"),
        ("thumbsup", None),
    ],
)
def test_reaction_status(name, expected):
    assert reaction_status(name, DEFAULTS) == expected


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [("failed", "red"), ("rerunning", "amber"), ("passed", "green")],
)
def test_run_bar(outcome, expected):
    assert run_bar(outcome) == expected


def test_constants():
    assert BAR_HEX["amber"] == "#BF8700"
    assert isinstance(BAR_HEX, MappingProxyType)
    assert frozenset({"done", "failed", "first_pass"}) == TERMINAL
    assert LABEL_ACCEPTED == "state:accepted"
    assert LABEL_TRIAGE_NEEDED == "state:triage-needed"
