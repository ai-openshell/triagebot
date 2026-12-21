# SPDX-FileCopyrightText: Copyright (c) 2025-2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Decoding and validation of queue events."""

import re
from datetime import datetime

from google.protobuf import json_format

from triagebot.gen.triagebot.v1 import envelope_pb2

Envelope = envelope_pb2.Envelope

SCHEMA_VERSION = 1
MAX_BYTES = 1024 * 1024
MARKDOWN_CAP = 3000
EXCERPT_CAP = 300
_ELLIPSIS = "…"
_ID = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_RFC3339 = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?(Z|[+-]\d{2}:\d{2})"
)


class InvalidEvent(ValueError):
    """The message is not a valid event. The text never includes content."""


def _is_rfc3339(text: str) -> bool:
    """True for an RFC 3339 date-time with a time zone, e.g. 2026-12-21T12:00:00Z."""
    if _RFC3339.fullmatch(text) is None:
        return False
    try:
        datetime.fromisoformat(text)
    except ValueError:  # e.g. month 13
        return False
    return True


def _truncate(text: str, cap: int) -> str:
    if len(text) <= cap:
        return text
    return text[: cap - 1] + _ELLIPSIS


def decode(data: bytes) -> Envelope:
    """Parse and validate a protobuf-JSON envelope."""
    if len(data) > MAX_BYTES:
        raise InvalidEvent("event too large")

    # Raise after the except block so no exception (whose text can contain
    # message content) is left as __context__ or __cause__.
    problem = ""
    env = Envelope()
    try:
        text = data.decode("utf-8")
        json_format.Parse(text, env, ignore_unknown_fields=False)
    except UnicodeDecodeError:
        problem = "not valid UTF-8"
    except json_format.ParseError:
        problem = "not valid JSON or does not match the envelope schema"
    except RecursionError:
        problem = "nested too deeply"
    if problem:
        raise InvalidEvent(problem)

    if env.schema_version != SCHEMA_VERSION:
        raise InvalidEvent("unsupported schema_version")
    if not env.id:
        raise InvalidEvent("empty id")
    # The id is logged and stored: keep it to a safe character set.
    if _ID.fullmatch(env.id) is None:
        raise InvalidEvent("id has characters or length outside the allowed set")
    if not _is_rfc3339(env.sent_at):
        raise InvalidEvent("sent_at is not an RFC 3339 time")
    kind = env.WhichOneof("payload")
    if kind is None:
        raise InvalidEvent("no payload set")

    payload = getattr(env, kind)
    if kind == "issue_triage_requested":
        payload.body_excerpt = _truncate(payload.body_excerpt, EXCERPT_CAP)
    elif kind in (
        "issue_contributor_context",
        "issue_triage_report",
        "issue_triage_failed",
    ):
        payload.markdown = _truncate(payload.markdown, MARKDOWN_CAP)
    elif kind == "run_analysis_result":
        if payload.verdict == Envelope.AnalysisResult.VERDICT_UNSPECIFIED:
            raise InvalidEvent("verdict unspecified")
        payload.markdown = _truncate(payload.markdown, MARKDOWN_CAP)
    return env


def event_type(env: Envelope) -> str:
    """Dotted event name, e.g. `issue.triage_requested`."""
    kind = env.WhichOneof("payload")
    if kind is None:
        raise InvalidEvent("no payload set")
    return kind.replace("_", ".", 1)
